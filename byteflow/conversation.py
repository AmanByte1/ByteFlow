"""Local-first, bounded conversational sessions. Chat output is never executed."""
from dataclasses import dataclass
from threading import Event, Lock, Thread
from queue import Queue, Empty
import asyncio
import json
import re

SYSTEM = ("You are ByteFlow, a helpful conversational assistant. Respond naturally in the "
          "user's language and retain relevant context. Ask when a request is unclear. "
          "You cannot execute tools or see files, websites, microphones or schedules in this chat. "
          "Never claim that an action was performed. For browser research, ask the user for a URL and goal; "
          "for workspace research, ask for a specific folder, goal and new report filename. Do not claim any action was queued or performed.")

class ConversationError(RuntimeError):
    pass

@dataclass(frozen=True)
class TurnResult:
    text: str
    error: bool = False

class Conversation:
    """One physical request at a time; cancellation invalidates any late reply.

    No session or transcript is written to disk, and no tool is available to the model.
    """
    def __init__(self, model, *, max_pairs=8, max_chars=24000, personalization_path=None):
        if not 1 <= max_pairs <= 20 or not 3000 <= max_chars <= 24000:
            raise ValueError("Invalid context limit.")
        self.model = model
        self.personalization_path = personalization_path
        self.max_pairs = max_pairs
        self.max_chars = max_chars
        self._lock = Lock()
        self._history = []
        self._thread = None
        self._generation = 0
        self._active = False
        self._result = None

    @property
    def busy(self):
        with self._lock:
            return bool(self._thread and self._thread.is_alive())

    def switch_model(self,model,*,clear=False):
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise ConversationError("Wait until the current model request finishes.")
            self._generation+=1
            self._active=False
            self._result=None
            if clear or (self.personalization_path and (getattr(self.model,"provider",None)!="ollama" or getattr(model,"provider",None)!="ollama")):
                self._history=[]
            self.model=model

    @property
    def history(self):
        with self._lock:
            return [dict(turn) for turn in self._history]

    def submit(self, text: str):
        if not isinstance(text, str) or not text.strip() or len(text) > 3000:
            raise ConversationError("Enter a message of 1–3000 characters.")
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise ConversationError("A model request is still finishing. Use /cancel to discard it; retry after it finishes.")
            self._generation += 1
            generation = self._generation
            self._active = True
            self._result = None
            messages = [dict(turn) for turn in self._history]
            current = {"role": "user", "content": text.strip()}
            while messages and (len(messages) >= 2*self.max_pairs or sum(len(t["content"].encode("utf-8")) for t in messages)+len(current["content"].encode("utf-8")) > self.max_chars):
                del messages[:2]
            messages.append(current)
            self._thread = Thread(target=self._complete,args=(generation,messages),daemon=True)
            self._thread.start()

    def _complete(self, generation, messages):
        try:
            if self.personalization_path and getattr(self.model,"provider",None)=="ollama":
                from .private_personalization import PersonalizationConfig,PersonalizedLocalChat
                # This dedicated plain-chat adapter never becomes a task runner or tool provider.
                local=PersonalizedLocalChat(PersonalizationConfig(self.personalization_path,enabled=True,
                    model=self.model.model,endpoint=self.model.base))
                answer=local.dialogue(messages,SYSTEM)
            else:
                answer = self.model.dialogue(messages,SYSTEM)
            if not isinstance(answer,str) or not answer.strip() or len(answer)>6000:
                raise ConversationError("No usable reply.")
            result = TurnResult(answer)
        except Exception:
            # Do not reveal provider keys or unexpected raw errors.
            result = TurnResult("Model request failed; check provider configuration and retry.",True)
        with self._lock:
            if generation != self._generation:
                return
            if not result.error:
                self._history = messages + [{"role":"assistant","content":result.text}]
                while len(self._history)>2*self.max_pairs or (len(self._history)>2 and sum(len(t["content"].encode("utf-8")) for t in self._history)>self.max_chars):
                    del self._history[:2]
            self._result = result
            self._active = False

    def wait(self, timeout=None):
        with self._lock:
            thread = self._thread
        if thread:
            thread.join(timeout)
        with self._lock:
            if self._active:
                return None
            result,self._result = self._result,None
            return result

    def cancel(self):
        with self._lock:
            canceled = self._active
            self._generation += 1
            self._active = False
            self._result = None
            return canceled

    def reset(self):
        with self._lock:
            self._generation += 1
            self._active = False
            self._history = []
            self._result = None



class ReviewCard(str):
    """Trusted, in-process review identity; never generated by the model."""
    def __new__(cls,text,token):
        value=super().__new__(cls,text)
        value.token=token
        return value


class CompanionRoute:
    """One input gate: deterministic requests, human approval and results.

    Model replies are output only, never parsed as commands.
    """
    def __init__(self, conversation, store_factory, *, runner=None, browser_launcher=None, schedule_factory=None, searcher=None, memory_factory=None, repository_reader=None, researcher=None, model_factory=None, journal_factory=None):
        self.conversation = conversation
        self.store_factory = store_factory
        self.runner = runner
        self.browser_launcher = browser_launcher
        self.schedule_factory = schedule_factory
        self.searcher = searcher
        self.memory_factory = memory_factory
        self.repository_reader = repository_reader
        self.researcher = researcher
        self.model_factory = model_factory
        self.journal_factory=journal_factory
        self._workflow=None
        self._switching=False
        self._coding_running=False
        self._workflow_executing=False
        self.pending = None
        self._events = Queue()
        self._run_thread = None
        self._cancel = Event()
        self._draft_ready = Event()
        self._draft_result = False
        self._lock = Lock()
        self._draft = None
        self.review_token=None

    def poll(self):
        try:
            return self._events.get_nowait()
        except Empty:
            return None

    @property
    def review_pending(self):
        with self._lock:
            return self.pending is not None or self._draft is not None

    def _draft_approve(self, proposal, scope):
        with self._lock:
            if self._cancel.is_set():
                return False
            self._draft = (proposal, scope)
            self._draft_ready.clear()
            self._draft_result = False
            self.review_token=object()
            self._events.put(ReviewCard(f"Draft review (not written)\n{scope.output}\n\n{proposal['text']}\n\nApprove this exact draft or reject it.",self.review_token))
        while not self._draft_ready.wait(.1):
            if self._cancel.is_set():
                break
        with self._lock:
            approved = self._draft_result and not self._cancel.is_set()
            self._draft = None
            self.review_token=None
        return approved

    def _start(self, result):
        if not self.runner:
            return f"Task {result['id']} queued. It has not run. Start it using byteflow {'task' if result['kind']=='browser' else 'workspace'} run {result['id']}."
        if getattr(self.conversation.model,"provider",None)!="ollama":
            return f"Task {result['id']} queued. It has not run: choose a local Ollama model before execution. No task data was sent to the remote chat model."
        self._cancel.clear()
        def work():
            try:
                state, answer = self.runner(result, self._cancel, self._draft_approve)
                msg = f"Task {state['id']}: {state['status']}. {state.get('note','')}"
                if answer:
                    msg += "\nModel answer (requires review): " + answer
                self._events.put(msg)
            except Exception:
                self._events.put(f"Task {result['id']} could not finish. Check saved task status. Nothing was automatically retried.")
        self._run_thread = Thread(target=work, daemon=True)
        self._run_thread.start()
        return f"Task {result['id']} approved. Starting the scoped local task."

    def _switch_model(self,provider,name):
        if not self.model_factory:
            return "Model switching is unavailable in this build."
        if self.conversation.busy or (self._run_thread and self._run_thread.is_alive()):
            return "Wait for the current request or task to finish before switching models."
        self._cancel.clear()
        self._switching=True
        old=getattr(self.conversation.model,"provider","ollama")
        def work():
            try:
                prepared=self.model_factory(provider,name)
                with self._lock:
                    if self._cancel.is_set():
                        return
                    clear=old!="ollama" or provider!="ollama"
                    new_runner=local_task_runner(prepared,self.store_factory) if self.runner is not None else None
                    self.conversation.switch_model(prepared,clear=clear)
                    # Never retain a stale task runner bound to the former model.
                    self.runner=new_runner
                    ready="Local model verified" if provider=="ollama" else "Remote model configured (API connection not yet tested)"
                    self._events.put(f"{ready}: {prepared.provider} / {prepared.model}. "+("Previous chat context cleared; new messages only." if clear else "Local chat context preserved."))
            except Exception:
                if not self._cancel.is_set():
                    self._events.put("Model switch failed. Check its installed model name, endpoint or API configuration. Previous model is still selected.")
            finally:
                self._switching=False
        self._run_thread=Thread(target=work,daemon=True)
        self._run_thread.start()
        return f"Checking {provider} model {name}; current model remains selected until verification succeeds."

    def _search(self,query,lead=False):
        if not self.searcher:
            return "Web search is unavailable in this build."
        self._cancel.clear()
        def work():
            try:
                rows=self.searcher(query, max_results=5)
                if self._cancel.is_set():
                    return
                if not rows:
                    msg="No search results returned."
                else:
                    title="Potential leads (needs_review; no business or need verified)" if lead else "Search results (snippets, not visited sources)"
                    msg=title+"\n"+"\n\n".join(f"{r['title']}\n{r['url']}\n{r.get('snippet','')}" for r in rows[:5])
                    if lead:
                        msg+="\nNo contact made and no outreach sent."
                self._events.put(msg)
            except Exception:
                if not self._cancel.is_set():
                    self._events.put("Web search failed or was blocked; no results verified. Try again later.")
        self._run_thread=Thread(target=work,daemon=True)
        self._run_thread.start()
        return "Searching public results. I’ll return source links; no outreach will be sent."

    def _research(self, queries):
        if not self.researcher:
            return "Public-source research is unavailable in this build."
        if self._run_thread and self._run_thread.is_alive():
            return "One task is still running. Wait or stop it first."
        self._cancel.clear()
        def work():
            try:
                report=self.researcher(queries[0],followup_queries=queries[1:],allow_source_fetch=True)
                lines=[f"Public research: {report['status']} · {report['opened_source_count']} sources opened"]
                for row in report["evidence"]:
                    lines.append(f"{row['citation']} {row['title']} · {row['evidence_status']}\n{row.get('opened_url',row['url'])}\n{row.get('excerpt',row.get('snippet',''))[:900]}")
                lines.extend(report.get("limitations",[]))
                if not self._cancel.is_set():
                    self._events.put("\n".join(lines))
            except Exception:
                if not self._cancel.is_set():
                    self._events.put("Research failed; no factual cross-check was verified.")
        self._run_thread=Thread(target=work,daemon=True)
        self._run_thread.start()
        return "Searching and opening approved public sources. Evidence and limitations will appear here."

    def _coding_journal(self):
        if self._workflow is None:
            if not self.journal_factory:
                raise ConversationError("Coding workflow journal is unavailable in this build.")
            from .coding_orchestration import CodingRun
            self._workflow=CodingRun(self.journal_factory())
        return self._workflow

    def _start_coding_plan(self,project,goal,repair=False):
        workflow=self._coding_journal()
        if repair:
            row=workflow.require_repair()
        else:
            row=workflow.begin(project,goal)
        provider=self.conversation.model
        self._cancel.clear()
        self._coding_running=True
        self._workflow_executing=True
        def work():
            try:
                result=workflow.make_plan(provider,repair=repair,cancel=self._cancel)
                if result is not None and not self._cancel.is_set():
                    self._events.put(result)
            except Exception:
                if not self._cancel.is_set():
                    self._events.put(f"Coding task {row['id']}: local plan could not be verified. No source was changed. Check its status before trying again.")
            finally:
                self._coding_running=False
                self._workflow_executing=False
        self._run_thread=Thread(target=work,daemon=True)
        self._run_thread.start()
        return f"Coding task {row['id']}: reading bounded repository metadata and requesting a local plan. No file edits or commands."

    def _generate_project(self,scope,brief):
        from .project_generation import ProjectGenerator
        from .code_review import _display_safe
        provider=self.conversation.model
        self._cancel.clear()
        self._coding_running=True
        def work():
            try:
                review=ProjectGenerator(provider).propose(scope,brief)
                if self._cancel.is_set():
                    return
                contents="\n\n".join(f"{f.path} · SHA256 {f.sha256}\n"+_display_safe(f.text) for f in review.files)
                card=self._code_card("scaffold_apply",[scope,review],f"Generated local project proposal — not written\nEmpty folder: {review.root}\nExact review: {review.approval_sha256}\n\n{contents}\nReview every file before approving. No tests, browser QA, install or deployment performed.",check_cancel=True)
                if card is not None:
                    self._events.put(card)
            except Exception:
                if not self._cancel.is_set():
                    self._events.put("Local model could not produce a complete valid manifest. No files were written.")
            finally:
                self._coding_running=False
        self._run_thread=Thread(target=work,daemon=True)
        self._run_thread.start()
        return "Generating staged local source files in memory. Exact manifest review required before any write."

    def _read_database(self,db,query=None):
        from dataclasses import asdict
        self._cancel.clear()
        self._coding_running=True
        def work():
            try:
                if query is None:
                    payload=[asdict(table) for table in db.schema()]
                else:
                    payload=asdict(db.select(query["table"],query["columns"],equals=query.get("equals"),limit=query.get("limit",20)))
                if not self._cancel.is_set():
                    self._events.put("Local read-only SQLite snapshot observation (not sent to a model):\n"+json.dumps(payload,ensure_ascii=False))
            except Exception:
                if not self._cancel.is_set():
                    self._events.put("Read-only SQLite request refused or blocked. No database write performed.")
            finally:
                self._coding_running=False
        self._run_thread=Thread(target=work,daemon=True)
        self._run_thread.start()
        return "Reading the explicitly approved closed SQLite snapshot. Results stay in this local chat."

    def _run_website_qa(self,plan):
        from .website_qa import run_website_qa
        self._coding_running=True
        self._cancel.clear()
        def work():
            try:
                result=run_website_qa(plan,plan.approval_sha256)
                if not self._cancel.is_set():
                    self._events.put("Website technical QA observation (not design or physical phone certification):\n"+json.dumps(result,ensure_ascii=False))
                else:
                    self._events.put("Website QA stop requested; the browser operation finished. Inspect any local screenshot evidence. No success claim.")
            except Exception:
                self._events.put("Website QA blocked or failed. Inspect any saved local evidence; no successful check claimed.")
            finally:
                self._coding_running=False
        self._run_thread=Thread(target=work,daemon=True)
        self._run_thread.start()
        return "Running approved loopback-only browser checks and screenshot capture. No external sends."

    def _coding_available(self):
        if getattr(self.conversation.model,"provider",None)!="ollama":
            raise ConversationError("Coding tasks are local-only. Switch to a verified local Ollama model.")
        if self.conversation.busy or (self._run_thread and self._run_thread.is_alive()):
            raise ConversationError("Wait for the current request or task to finish.")
        if self.review_pending:
            raise ConversationError("Review or reject the pending action first.")

    def _code_card(self,kind,parts,text,*,check_cancel=False):
        with self._lock:
            if check_cancel and self._cancel.is_set():
                return None
            self.pending=(kind,parts)
            self.review_token=object()
            return ReviewCard(text,self.review_token)

    def _draft_code(self,project,path,goal,approved_source):
        from .code_review import propose_from_local_model,_display_safe
        provider=self.conversation.model
        attached=bool(self._workflow and self._workflow.attached(project.root))
        self._cancel.clear()
        self._coding_running=True
        self._workflow_executing=attached
        def work():
            try:
                if project.read_source(path)["sha256"]!=approved_source:
                    raise ConversationError("Source changed after review.")
                edit=propose_from_local_model(project,path,goal,provider)
                if edit.old_sha256!=approved_source:
                    raise ConversationError("Source changed after review.")
                if self._cancel.is_set():
                    return
                binding=self._workflow.propose_edit(project.root,edit.new_sha256) if self._workflow else None
                suffix=f"\nCoding task {binding[0]} · journal receipt {binding[1]}" if binding else ""
                card=self._code_card("code_apply",[project,edit,binding],
                    f"Code edit review — not written\nProject: {edit.root}\nFile: {edit.path}\nOld SHA256: {edit.old_sha256}\nNew SHA256: {edit.new_sha256}\nExact review: {edit.approval_sha256}\n\n"+_display_safe(edit.diff)+"\nApprove this exact edit, or reject. No tests have run."+suffix,check_cancel=True)
                if card is not None:
                    self._events.put(card)
            except Exception:
                if not self._cancel.is_set():
                    self._events.put("Code draft failed or the source changed. No file was written; inspect the selected source and local model.")
            finally:
                self._coding_running=False
                self._workflow_executing=False
        self._run_thread=Thread(target=work,daemon=True)
        self._run_thread.start()
        return "Drafting only with the local model. I’ll show the exact diff before any file change."

    def _apply_code(self,project,edit,binding=None):
        if binding:self._workflow.claim(binding)
        result=project.apply(edit,edit.approval_sha256)
        suffix=self._workflow.observe_edit(binding,result) if binding else ""
        return "Exact source edit applied and read-back verified. No tests or builds have run.\n"+json.dumps(result,ensure_ascii=False)+suffix

    def _apply_scaffold(self,project,review):
        binding=None
        if self.journal_factory:
            workflow=self._coding_journal()
            binding=workflow.reviewed_scaffold(project,review)
            workflow.claim(binding)
        result=project.apply(review,review.approval_sha256)
        suffix=self._workflow.observe_scaffold(binding,result) if binding else ""
        return "Exact new project files created and read-back verified. No dependencies installed or tests run.\n"+json.dumps(result,ensure_ascii=False)+suffix

    def _run_recipe(self,recipe,binding=None):
        from .project_runner import execute
        if binding:self._workflow.claim(binding)
        self._cancel.clear()
        self._coding_running=True
        self._workflow_executing=bool(binding)
        def work():
            try:
                result=execute(recipe,approval=recipe.approval,trusted_project=True,cancel=self._cancel)
                logs=result.get("log","")
                meta={k:v for k,v in result.items() if k!="log"}
                suffix=self._workflow.observe_build(binding,recipe,result) if binding else ""
                self._events.put("Build/test process ended. Actual outcome (not app certification):\n"+json.dumps(meta,ensure_ascii=False)+"\n\nLocal log tail:\n"+logs+suffix)
            except Exception:
                self._events.put("Reviewed build/test could not run or its configuration changed. No retry or installation attempted.")
            finally:
                self._coding_running=False
                self._workflow_executing=False
        self._run_thread=Thread(target=work,daemon=True)
        self._run_thread.start()
        return "Executing the exact approved local recipe. Waiting for its real exit status."

    def _review(self, kind, parts):
        location, goal, output = parts
        if not goal or len(goal)>1500:
            raise ConversationError("Choose an explicit task goal, up to 1500 characters.")
        if self._run_thread and self._run_thread.is_alive():
            return "One task is already running. Ask for its status or wait before preparing another task."
        if kind=="browser":
            from .task_agent import plain_url
            plain_url(location)
            if output and len(output)>300:
                raise ConversationError("Expected text is too long.")
            review=f"Read-only browser task\nURL: {location}\nGoal: {goal}\nVerify: {output or 'No exact text specified; answer requires review'}"
        else:
            from .workspace_tools import Workspace
            scope=Workspace(location,output)
            if scope.output.exists():
                raise ConversationError("Proposed output already exists; choose a new name.")
            parts[0]=str(scope.root)
            review=f"Local workspace research and reviewed draft\nFolder: {parts[0]}\nGoal: {goal}\nNew output: {output}"
        with self._lock:
            self.pending=(kind,parts)
            self.review_token=object()
            return ReviewCard(review+"\nApprove this task to start, or reject it. No action is taken until you approve.",self.review_token)

    @staticmethod
    def parse_request(message):
        """Narrow natural-language routing; ambiguous requests stay chat."""
        browser=re.fullmatch(r'(?:please\s+)?(?:check|verify|look at)\s+(https?://\S+)\s+for\s+(.+?)(?:\s+please)?',message,re.I)
        if browser:
            url,expected=browser.groups()
            expected=expected.strip().strip('"\'')
            return "browser",[url,"Check the page for: "+expected,expected]
        browser=re.fullmatch(r'(?:please\s+)?(?:open|browse|research|read|visit|check)\s+(https?://\S+)(?:\s+(?:and|to)\s+(.+))?',message,re.I)
        if browser:
            url,goal=browser.groups()
            return "browser",[url,goal or "Read the page and describe what is visible.",None]
        folder=re.fullmatch(r'(?:please\s+)?(?:review|research|analyze|analyse)\s+(?:folder|workspace|project)\s+"([^"\n]+)"\s+and\s+(?:write|save|create)\s+"([^"\n]+)"(?:\s+(?:about|with)\s+(.+))?',message,re.I)
        if folder:
            root,output,goal=folder.groups()
            return "workspace",[root,goal or "Review this project and write a useful summary.",output]
        return None

    def _memory(self, text):
        from .memory_commands import dispatch_user_memory_command
        try:
            result=dispatch_user_memory_command(text,self.memory_factory())
        except Exception:
            return "Saved memory operation failed locally; nothing was sent to a model."
        if result is None:
            return "Use remember key = value, remember project Name: key = value, or show saved memory."
        if result.action=="forget":
            return "Memory removed locally." if result.deleted else "No such saved memory."
        if result.action=="remember":
            return "Saved locally. This memory is not sent to an AI provider."
        return "\n".join(f"{r.id} · {r.scope} · {r.key}: {r.value}" for r in result.records[:50]) or "No saved memory yet."

    def _repository(self, owner, repo):
        try:
            result=self.repository_reader(owner=owner,repository=repo,authorized=True)
        except Exception:
            return "Public repository lookup failed. No result was verified."
        return (f"{result.full_name} · default branch {result.default_branch} · "
                f"{'archived' if result.archived else 'not archived'}\n"
                f"Repository: {result.html_url}\nSource: {result.source_url}")

    def handle(self, message, *, spoken=False, review_token=None):
        message=message.strip()
        command,_,spec=message.partition(" ")
        low=message.casefold()
        if command in {"/cancel","/reset"} or low in {"cancel","reject","stop","no thanks","stop this task","reset chat"}:
            if self._workflow and (self._workflow_executing or (self.pending and self.pending[0] in {"code_draft","code_apply","scaffold_apply","build_recipe","coding_repair"}) or low=="stop this task"):
                self._workflow.cancel()
            with self._lock:
                self.pending=None
                self.review_token=None
                self._draft_result=False
                self._draft_ready.set()
                self._cancel.set()
            if command=="/reset" or low=="reset chat":
                self.conversation.reset()
                return "Conversation cleared. Any running task has been asked to stop."
            self.conversation.cancel()
            return "Request canceled; late replies will be discarded. Any queued task is unchanged."
        exact_approval=re.fullmatch(r"approve ([0-9a-f]{64})",message,re.I)
        if command=="/confirm" or low in {"approve","approve task","yes, approve","confirm"} or exact_approval:
            if spoken:
                return "Type approve or click the review approval to confirm the displayed task."
            with self._lock:
                if review_token is not None and review_token is not self.review_token:
                    return "That review is no longer current. Review the latest card before approving."
                if self._draft is not None:
                    self.review_token=None
                    self._draft_result=True
                    self._draft_ready.set()
                    return "Exact draft approved; waiting for the write and read-back check."
                if not self.pending:
                    return "No task is awaiting approval."
                kind,parts=self.pending
                if kind in {"code_apply","scaffold_apply","build_recipe","website_qa"}:
                    receipt=parts[0].approval_sha256 if kind=="website_qa" else parts[1].approval_sha256 if kind!="build_recipe" else parts[0].approval
                    if review_token is None and (not exact_approval or exact_approval.group(1).lower()!=receipt):
                        return "Approve the exact displayed card or type approve followed by its full SHA256 receipt."
                self.pending=None
                self.review_token=None
            if kind=="project_generate":
                return self._generate_project(*parts)
            if kind=="database_read":
                return self._read_database(*parts)
            if kind=="website_qa":
                return self._run_website_qa(*parts)
            if kind=="coding_plan":
                return self._start_coding_plan(*parts)
            if kind=="coding_repair":
                return self._start_coding_plan(None,None,repair=True)
            if kind=="code_draft":
                return self._draft_code(*parts)
            if kind=="code_apply":
                return self._apply_code(*parts)
            if kind=="scaffold_apply":
                return self._apply_scaffold(*parts)
            if kind=="build_recipe":
                return self._run_recipe(*parts)
            if kind=="model_switch":
                return self._switch_model(*parts)
            if kind=="memory":
                return self._memory(parts[0])
            if kind=="research":
                return self._research(parts)
            if kind=="repository":
                return self._repository(*parts)
            if kind in {"search","lead"}:
                return self._search(parts[0],lead=kind=="lead")
            if kind=="manual_browser":
                if not self.browser_launcher:
                    return "The embedded browser is not available in this build."
                return self.browser_launcher(parts[0])
            if kind=="schedule":
                url,goal,expected,interval=parts
                try:
                    schedule=self.schedule_factory().create(url,goal,expected,self.conversation.model.model,interval=interval,max_runs=12,stop_when_verified=True)
                except ImportError:
                    return "Scheduled checks are not available in this build."
                return f"Schedule {schedule['id']} saved: {interval//60} minutes, up to 12 read-only checks, stop on match. No background service is installed; use the existing scheduler tick to run due checks."
            store=self.store_factory()
            if kind=="browser":
                url,goal,expected=parts
                result=store.create(goal,url,expected,readonly=True)
            else:
                root,goal,output=parts
                result=store.create_workspace(goal,root,output)
            return self._start(result)
        if low in {"show coding tasks","list coding tasks"}:
            return self._coding_journal().recent()
        status_req=re.fullmatch(r"(?:show\s+)?coding\s+(?:task|status)(?:\s+([0-9a-f]{32}))?",message,re.I)
        if status_req:
            return self._coding_journal().status(status_req.group(1))
        if low in {"repair coding task","repair current coding task"}:
            self._coding_available()
            workflow=self._coding_journal()
            row=workflow.require_repair()
            return self._code_card("coding_repair",[],f"Review bounded repair for task {row['id']}\nProject: {workflow.active.root}\nPrevious result: {workflow.active.failure}\nRepair {row['repairs']+1}/{row['repair_budget']}. Only a new local plan; no edit or build yet.")
        with self._lock:
            coding_review=bool(self.pending and self.pending[0] in {"code_draft","code_apply","scaffold_apply","build_recipe","coding_plan","coding_repair","website_qa","project_generate","database_read"})
        if coding_review:
            return "Review or reject the pending coding action before starting another request."
        if self._coding_running:
            return "A local coding or build task is active. Wait or say stop."
        if self._switching:
            return "A model switch is being checked. Wait or say stop."
        if low in {"current model","which model","show model","/model"}:
            current=self.conversation.model
            return f"Current model: {getattr(current,'provider','ollama')} / {getattr(current,'model','unknown')}"
        remote=re.fullmatch(r"(?:switch|change)\s+provider\s+(openai|nvidia|gemini|anthropic|compatible|ollama)\s+model\s+([a-zA-Z0-9][a-zA-Z0-9_./:@+-]{0,199})",message,re.I)
        if remote:
            provider,name=remote.groups()
            provider=provider.lower()
            if spoken and provider!="ollama":
                return "Type the provider and model explicitly before reviewing remote data transfer."
            if self.conversation.busy or (self._run_thread and self._run_thread.is_alive()):
                return "Wait for the current request or task to finish before switching models."
            if self.review_pending:
                return "Review or reject the pending action before switching models."
            if provider=="ollama":
                from .model_registry import resolve_model
                return self._switch_model("ollama",resolve_model(name))
            with self._lock:
                self.pending=("model_switch",[provider,name])
                self.review_token=object()
                return ReviewCard(f"Switch to remote provider {provider}, model {name}.\nCurrent conversation history will be cleared. Only new chat messages go to the selected API. Local tasks remain local-only; API key must already exist in your environment.\nApprove this provider switch or reject it.",self.review_token)
        from .model_registry import ALIASES,resolve_model
        # Explicit model request or established exact alias. Do not parse prose.
        local=re.fullmatch(r"(?:/model|switch(?:\s+model)?(?:\s+to)?|change\s+model(?:\s+to)?|use\s+model)\s+([a-zA-Z0-9][a-zA-Z0-9_./:@+-]{0,199})",message,re.I)
        alias_request=re.fullmatch(r"use\s+([a-zA-Z0-9-]+)",message,re.I)
        candidate=local.group(1) if local else low if low in ALIASES else alias_request.group(1) if alias_request and alias_request.group(1).lower() in ALIASES else None
        if candidate and self.model_factory:
            if self.review_pending:
                return "Review or reject the pending action before switching models."
            return self._switch_model("ollama",resolve_model(candidate))
        generate_request=re.fullmatch(r'(?:please\s+)?(?:generate|create|build)\s+(?:a\s+)?(?:local\s+)?website\s+in\s+(?:folder\s+|project\s+)?"([^"\n]+)"\s+(?:for|with)\s+(.+)',message,re.I)
        if command=="/generate" or generate_request:
            self._coding_available()
            if generate_request:
                root,brief=generate_request.groups()
            else:
                fields=[x.strip() for x in spec.split("|",1)]
                if len(fields)!=2 or not all(fields):
                    raise ConversationError("Use /generate empty_folder | website brief.")
                root,brief=fields
            from .project_scaffold import NewProject
            if not 1<=len(brief.encode("utf-8"))<=4000:
                raise ConversationError("Provide an explicit brief of up to 4000 UTF-8 bytes.")
            scope=NewProject(root)
            if self._workflow:self._workflow.attached(scope.root)
            return self._code_card("project_generate",[scope,brief],f"Local staged website source proposal\nEmpty folder: {scope.root}\nBrief: {brief}\nFixed files: index.html, styles.css, app.js. Verified local model only. Approve to draft in memory; exact manifest approval separately before writing.")
        schema_request=re.fullmatch(r'(?:please\s+)?show\s+(?:the\s+)?schema\s+of\s+(?:database\s+)?"([^"\n]+)"',message,re.I)
        if command in {"/db-schema","/db-select"} or schema_request:
            if self.conversation.busy or (self._run_thread and self._run_thread.is_alive()) or self.review_pending:
                return "Finish or reject the current task before reading the snapshot."
            from .database_readonly import ReadonlySQLite
            query=None
            if command=="/db-select":
                fields=[x.strip() for x in spec.split("|",1)]
                if len(fields)!=2 or len(fields[1].encode("utf-8"))>8192:
                    raise ConversationError('Use /db-select snapshot.sqlite | {"table":"products","columns":["name"],"limit":10}')
                path=fields[0]
                try:
                    query=json.loads(fields[1])
                    if not isinstance(query,dict) or not {"table","columns"}<=set(query) or set(query)-{"table","columns","equals","limit"}:
                        raise ValueError
                except ValueError:
                    raise ConversationError("Provide typed table, explicit columns, optional equality filters and row limit; raw SQL is not supported.") from None
            else:
                path=schema_request.group(1) if schema_request else spec.strip()
            db=ReadonlySQLite(path)
            return self._code_card("database_read",[db,query],f"Read-only closed SQLite snapshot\nPath: {db.path}\n"+("Schema only" if query is None else "Projection and filters: "+json.dumps(query,ensure_ascii=False))+"\nEnsure no live writer or sensitive data. No model or network transfer, no arbitrary SQL, no writes. Approve the displayed scope.")
        if command=="/website-qa":
            if spoken:
                return "Type the exact local URL and empty screenshot evidence folder."
            if self.conversation.busy or (self._run_thread and self._run_thread.is_alive()) or self.review_pending:
                return "Finish or reject the current task before website QA."
            fields=[part.strip() for part in spec.split("|",2)]
            if len(fields) not in {2,3} or not all(fields):
                raise ConversationError('Use /website-qa http://127.0.0.1:PORT/ | empty_evidence_folder | optional JSON {"#id":"Expected text"}')
            from .website_qa import plan_website_qa,TextCheck
            checks=()
            if len(fields)==3:
                try:
                    text=json.loads(fields[2])
                    if not isinstance(text,dict):raise ValueError
                    checks=tuple(TextCheck(k,v) for k,v in text.items())
                except ValueError:
                    raise ConversationError("Provide a JSON object of literal text checks.") from None
            plan=plan_website_qa(fields[0],fields[1],checks=checks)
            return self._code_card("website_qa",[plan],f"Local developer-owned website QA\nURL: {plan.url}\nViewport dimensions: {plan.viewports}\nLiteral checks: {[(c.selector,c.expected) for c in plan.checks]}\nEmpty evidence directory: {plan.evidence_dir}\nExact receipt: {plan.approval_sha256}\nRead-only loopback GET/HEAD only, local screenshots, no account data or production dashboards. Browser check is technical, not visual design certification. Approve exact card.")
        plan_request=re.fullmatch(r'(?:please\s+)?plan\s+(?:a\s+)?(?:coding\s+(?:task\s+)?)?(?:in\s+|for\s+)?(?:project\s+|folder\s+)?(?:"([^"\n]+)"|(\S+))\s+(?:to|for)\s+(.+)',message,re.I)
        if command=="/plan" or plan_request:
            self._coding_available()
            from .code_review import CodeProject
            if plan_request:
                quoted,plain,goal=plan_request.groups()
                root=quoted or plain
            else:
                parts=[p.strip() for p in spec.split("|",1)]
                if len(parts)!=2 or not all(parts):
                    raise ConversationError("Use /plan project_folder | coding goal.")
                root,goal=parts
            if not goal.strip() or len(goal)>1400:
                raise ConversationError("Provide a specific coding goal of up to 1400 characters.")
            project=CodeProject(root)
            return self._code_card("coding_plan",[project,goal],f"Read-only local coding plan\nProject: {project.root}\nGoal: {goal}\nBounded repository metadata only, via local verified model. Approve to propose next steps; no writes or commands.")
        edit_request=re.fullmatch(r'(?:please\s+)?(?:edit|fix|improve)\s+(?:file\s+)?"([^"\n]+)"\s+in\s+(?:project\s+)?"([^"\n]+)"\s+(?:to|and)\s+(.+)',message,re.I)
        build_request=re.fullmatch(r'(?:please\s+)?run\s+(python-unittest|npm-test|npm-build)\s+in\s+(?:project\s+)?"([^"\n]+)"',message,re.I)
        if command in {"/edit","/scaffold","/build"} or edit_request or build_request:
            if spoken:
                return "Type the exact local project path and scope before reviewing a code or build action."
            self._coding_available()
            from .code_review import CodeProject,_display_safe
            if command=="/edit" or edit_request:
                if edit_request:
                    path,root,goal=edit_request.groups()
                else:
                    fields=[x.strip() for x in spec.split("|",2)]
                    if len(fields)!=3 or not all(fields):
                        raise ConversationError("Use /edit project_folder | relative_source_file | goal.")
                    root,path,goal=fields
                project=CodeProject(root)
                if self._workflow:self._workflow.attached(project.root)
                source=project.read_source(path)
                return self._code_card("code_draft",[project,path,goal,source["sha256"]],f"Draft a local code edit (no write yet)\nProject: {project.root}\nFile: {path}\nGoal: {goal}\nSource SHA256: {source['sha256']}\nOnly the verified local model receives this source. Approve to draft an exact diff.")
            if command=="/scaffold":
                from .project_scaffold import NewProject
                fields=[x.strip() for x in spec.split("|",1)]
                if len(fields)!=2:
                    raise ConversationError('Use /scaffold empty_project_folder | {"index.html":"exact source"}')
                root,manifest=fields
                if len(manifest.encode("utf-8"))>16384:
                    raise ConversationError("Chat scaffold manifests are limited to 16 KiB.")
                try:
                    files=json.loads(manifest)
                except ValueError:
                    raise ConversationError("Supply a JSON object of relative paths and exact source text.") from None
                if not isinstance(files,dict) or len(files)>8:
                    raise ConversationError("Chat scaffold supports up to eight reviewed new files.")
                project=NewProject(root)
                if self._workflow:self._workflow.attached(project.root)
                review=project.propose(files)
                contents="\n\n".join(f"{f.path} · SHA256 {f.sha256}\n"+_display_safe(f.text) for f in review.files)
                return self._code_card("scaffold_apply",[project,review],f"New project scaffold (not written)\nEmpty folder: {review.root}\nExact review: {review.approval_sha256}\n\n{contents}\nApprove exact files or reject. No install or build.")
            from .project_runner import prepare,ProjectRunnerError
            if build_request:
                recipe_name,root=build_request.groups()
            else:
                fields=[x.strip() for x in spec.split("|",1)]
                if len(fields)!=2:
                    raise ConversationError("Use /build project_folder | python-unittest, npm-test, or npm-build.")
                root,recipe_name=fields
            if recipe_name not in {"python-unittest","npm-test","npm-build"}:
                raise ConversationError("Chat runner accepts python-unittest, npm-test and npm-build only. Android builds need extra network/signing review in the dedicated CLI.")
            try:
                recipe=prepare(root,recipe_name)
            except (ProjectRunnerError,ValueError,OSError) as exc:
                raise ConversationError("Selected recipe is unavailable; verify the trusted project and installed tools.") from None
            binding=self._workflow.propose_build(recipe) if self._workflow else None
            suffix=f"\nCoding task {binding[0]} · journal receipt {binding[1]} · verification criterion: {'tests observed' if recipe.name=='python-unittest' else 'process exit only'}" if binding else ""
            return self._code_card("build_recipe",[recipe,binding],f"Execute reviewed fixed local recipe\nTrusted project: {recipe.root}\nCommand arguments: {json.dumps(recipe.argv)}\nTimeout: {recipe.timeout_seconds}s\nConfiguration hashes: {json.dumps(recipe.markers)}\nExact review: {recipe.approval}\nProject code can access your files, launch processes and use network; this is not a sandbox. Only approve a trusted project. No automatic installs, signing or uploading."+suffix)
        if self.memory_factory and (low=="show saved memory" or re.fullmatch(r"forget memory [1-9][0-9]*",message,re.I) or (low.startswith("remember ") and "=" in message)):
            # Explicit user message only. The result never enters model history.
            if low=="show saved memory":
                return self._memory(message)
            if spoken:
                with self._lock:
                    self.pending=("memory",[message])
                    self.review_token=object()
                    return ReviewCard("Save or remove this local memory?\n"+message+"\nType approve or use the approval control.",self.review_token)
            return self._memory(message)
        repo_req=re.fullmatch(r"(?:please\s+)?(?:check|look up)\s+(?:public\s+)?github repository\s+([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)",message,re.I)
        if repo_req and self.repository_reader:
            with self._lock:
                self.pending=("repository",list(repo_req.groups()))
                self.review_token=object()
                return ReviewCard("Read public GitHub repository metadata (no sign-in or changes).\n"+"/".join(repo_req.groups())+"\nApprove to check.",self.review_token)
        if low in {"show my tasks","show tasks","task status","what are you working on","/tasks"}:
            rows=self.store_factory().list()
            return "\n".join(f"{r['id']} · {r['kind']} · {r['status']} · {r['goal']}" for r in rows[:10]) or "No saved tasks yet."
        research_request=re.fullmatch(r"(?:please\s+)?research (?:the web )?for (.+)",message,re.I)
        if research_request and self.researcher:
            if self._run_thread and self._run_thread.is_alive():
                return "One task is still running. Review or finish it first."
            queries=[q.strip() for q in research_request.group(1).split("|")]
            if not 1<=len(queries)<=3 or any(not 1<=len(q)<=500 for q in queries):
                raise ConversationError("Provide one to three public search queries separated by |, each 1–500 characters.")
            with self._lock:
                self.pending=("research",queries)
                self.review_token=object()
                return ReviewCard("Read-only public research (up to three source pages).\nQueries sent to configured search service: "+ " | ".join(queries)+"\nNo account access, contact, or submission. Type approve to proceed.",self.review_token)
        web=re.fullmatch(r"(?:please\s+)?(?:search(?:\s+the\s+web)?\s+for|look\s+up)\s+(.+)",message,re.I)
        lead=re.fullmatch(r"(?:please\s+)?(?:find|discover|search for)\s+(?:potential\s+)?(?:leads|clients|customers)\s+(?:for|in|near)\s+(.+)",message,re.I)
        if web or lead:
            if self._run_thread and self._run_thread.is_alive():
                return "One task is still running. Review or finish it first."
            query=(lead or web).group(1).strip()
            if not 1<=len(query)<=500:
                raise ConversationError("Search query must contain 1–500 characters.")
            with self._lock:
                self.pending=("lead" if lead else "search",[query])
                self.review_token=object()
                purpose="Lead discovery (unverified candidates)" if lead else "Web search"
                return ReviewCard(f"{purpose}\nQuery sent to public search service: {query}\nNo outreach, account changes or submissions. Approve to search or reject.",self.review_token)
        if low in {"show schedules","schedule status","/schedules"}:
            if not self.schedule_factory:
                return "Scheduled checks are not available in this build."
            try:
                rows=self.schedule_factory().list()
            except ImportError:
                return "Scheduled checks are not available in this build."
            return "\n".join(f"{r['id']} · {r['status']} · {r['runs']}/{r['max_runs']} checks · {r['goal']}" for r in rows[:10]) or "No saved schedules."
        recurring=re.fullmatch(r"(?:please\s+)?(?:monitor|check)\s+(https?://\S+)\s+for\s+(.+)\s+every\s+(\d+)\s+(minute|minutes|hour|hours|day|days)",message,re.I)
        if recurring:
            if self._run_thread and self._run_thread.is_alive():
                return "One task is still running. Review or finish it first."
            if not self.schedule_factory:
                return "Scheduled checks are not available in this build."
            if getattr(self.conversation.model,"provider",None)!="ollama":
                return "Scheduled checks require a verified local Ollama model."
            url,expected,amount,unit=recurring.groups()
            from .task_agent import plain_url
            plain_url(url)
            if len(amount)>6 or len(expected)>300:
                raise ConversationError("Scheduled condition or interval exceeds limits.")
            interval=int(amount)*({"minute":60,"hour":3600,"day":86400}[unit.lower().rstrip("s")])
            if not 300<=interval<=604800:
                raise ConversationError("Scheduled checks must be between 5 minutes and 7 days apart.")
            with self._lock:
                self.pending=("schedule",[url,"Check page for: "+expected,expected,interval])
                self.review_token=object()
                return ReviewCard(f"Scheduled read-only check\nURL: {url}\nExpected: {expected}\nEvery {interval//60} minutes, maximum 12 checks, stop when verified.\nApprove to save; due checks require the local scheduler tick.",self.review_token)
        browser_request=re.fullmatch(r"(?:please\s+)?open\s+(?:the\s+)?browser\s+(https?://\S+)",message,re.I)
        if command=="/browser" or browser_request:
            if self._run_thread and self._run_thread.is_alive():
                return "One task is still running. Review or finish it first."
            if spoken:
                return "Type the full browser URL so you can review the exact destination."
            from .task_agent import plain_url
            url=browser_request.group(1) if browser_request else spec.strip()
            plain_url(url)
            with self._lock:
                self.pending=("manual_browser",[url])
                self.review_token=object()
                return ReviewCard(f"Open embedded Chromium window\nURL: {url}\nThis is manual browsing, not autonomous control of that window. Approve to open or reject.",self.review_token)
        if command in {"/task","/workspace"}:
            if spoken:
                return "Type the explicit task command or speak a natural request with a complete URL."
            parts=[p.strip() for p in spec.split("|",2)]
            if len(parts)!=3 or not all(parts):
                raise ConversationError("Provide three fields separated by |.")
            return self._review("browser" if command=="/task" else "workspace",parts)
        parsed=self.parse_request(message)
        if parsed:
            return self._review(*parsed)
        if command.startswith("/"):
            return "Ask naturally, for example: check https://example.com for Example Domain. You can also say show my tasks, approve, reject, stop, or reset chat."
        with self._lock:
            self.pending=None
            if self._draft is None:
                self.review_token=None
        self.conversation.submit(message)
        return None


def local_task_runner(provider,store_factory):
    """Use existing bounded task engines; no automatic external writes."""
    def run(info,cancel,draft_approve):
        if provider.provider!="ollama":
            return info,"Use a local Ollama model for task execution. No task data was sent to the remote chat model."
        async def execute():
            store=store_factory()
            if cancel.is_set():
                return store.get(info["id"]),"Canceled before start."
            if info["kind"]=="browser":
                from .task_agent import run_task
                from .browser_control import BrowserSession
                result=run_task(store,info["id"],provider,BrowserSession(headless=True,read_only=True),lambda *_:False)
            else:
                from .workspace_agent import run_workspace
                result=run_workspace(store,info["id"],provider,draft_approve)
            running=asyncio.create_task(result)
            while not running.done():
                if cancel.is_set():
                    running.cancel()
                    try:
                        await running
                    except asyncio.CancelledError:
                        pass
                    return store.get(info["id"]),"Canceled by you."
                await asyncio.wait({running},timeout=.15)
            return await running
        return asyncio.run(execute())
    return run


def launch_embedded_browser(url):
    """Launch only the known module with a human-reviewed HTTP(S) URL."""
    import importlib.util
    import subprocess
    import sys
    from .task_agent import plain_url
    plain_url(url)
    if importlib.util.find_spec("byteflow.embedded_browser") is None or importlib.util.find_spec("PySide6") is None:
        return "Embedded Chromium isn't available in this build; install the optional browser package when it is available."
    subprocess.Popen([sys.executable,"-m","byteflow.embedded_browser",url],shell=False)
    return "Embedded Chromium launch requested. This is a manual browser window; autonomous tasks use the separate read-only Playwright engine."


def schedule_store(store_factory):
    from .task_schedules import ScheduleStore
    return ScheduleStore(store_factory())


def public_search(query,**kwargs):
    from .web_search import search
    return search(query,**kwargs)


def prepare_chat_model(provider,name):
    from .providers.automation_model import AutomationModel
    return AutomationModel(provider,name,allow_remote=provider!="ollama").prepare()
