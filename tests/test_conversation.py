import json
import threading
from click.testing import CliRunner
import pytest

from byteflow.conversation import Conversation, ConversationError, CompanionRoute
from byteflow.providers.automation_model import AutomationModel, AutomationModelError
from byteflow.companion import CompanionController
from byteflow.task_agent import TaskStore
from byteflow.cli import cli


class Dialogue:
    def __init__(self):
        self.calls=[]
        self.ready=threading.Event()
        self.ready.set()
        self.fail=False
    def dialogue(self,messages,system):
        self.calls.append(messages)
        self.ready.wait(3)
        if self.fail: raise RuntimeError("secret api key")
        return "Answer "+messages[-1]["content"]


def test_context_bounded_reset_and_error():
    provider=Dialogue()
    session=Conversation(provider,max_pairs=2)
    for word in ("one","two","three"):
        session.submit(word)
        assert session.wait(3).text=="Answer "+word
    assert [x["content"] for x in provider.calls[-1]]==["two","Answer two","three"]
    before=session.history
    provider.fail=True
    session.submit("error")
    result=session.wait(3)
    assert result.error and "secret" not in result.text
    assert session.history==before
    session.reset()
    assert session.history==[]


def test_interrupt_discard_late_result():
    provider=Dialogue()
    provider.ready.clear()
    session=Conversation(provider)
    session.submit("first")
    assert session.cancel()
    with pytest.raises(ConversationError): session.submit("next")
    provider.ready.set()
    assert session.wait(3) is None and session.history==[]
    session.submit("next")
    assert session.wait(3).text=="Answer next"


def test_actual_confirmation_route_and_voice(tmp_path):
    db=tmp_path/"task.sqlite"
    store=lambda: TaskStore(db)
    route=CompanionRoute(Conversation(Dialogue()),store)
    assert "Type" in route.handle("/task https://example.com | Read page | Example Domain",spoken=True)
    assert not db.exists()
    assert "Read-only" in route.handle("/task https://example.com | Read page | Example Domain")
    assert "Type" in route.handle("/confirm",spoken=True)
    assert not db.exists()
    assert "queued" in route.handle("/confirm")
    tasks=store().list()
    assert len(tasks)==1 and store().get(tasks[0]["id"])["readonly"] and tasks[0]["status"]=="queued"
    assert "No task" in route.handle("/confirm")
    assert "Local workspace" in route.handle(f"/workspace {tmp_path} | Review project | report.md")
    assert "queued" in route.handle("/confirm")
    assert len(store().list())==2 and not (tmp_path/"report.md").exists()


def test_controller_never_calls_legacy_agent_or_executes_model_reply(tmp_path):
    class EvilDialogue:
        def dialogue(self,*args): return "/confirm"
    class Agent:
        def run(self,*args): pytest.fail("legacy tool execution")
    db=tmp_path/"task.sqlite"
    route=CompanionRoute(Conversation(EvilDialogue()),lambda:TaskStore(db))
    c=CompanionController(Agent(),conversation_route=route)
    c.send("normal chat",spoken=True)
    route.conversation._thread.join(3)
    assert c.poll_reply()=="/confirm"
    assert not db.exists()
    c.send("/task https://example.com | read | Example")
    assert "Read-only" in c.poll_reply()
    c.send("/cancel",spoken=True)
    assert "canceled" in c.poll_reply()
    assert not db.exists()


@pytest.mark.parametrize("provider,env,response,path",[
    ("ollama",None,{"message":{"content":"Hi"}},"/api/chat"),
    ("openai","OPENAI_API_KEY",{"choices":[{"message":{"content":"Hi"}}]},"/chat/completions"),
    ("anthropic","ANTHROPIC_API_KEY",{"content":[{"type":"text","text":"Hi"}]},"/messages"),
])
def test_dialogue_transport(provider,env,response,path,monkeypatch):
    if env: monkeypatch.setenv(env,"test-secret")
    model=AutomationModel(provider,"model",allow_remote=bool(env))
    captured=[]
    def request(p,payload):
        captured.append((p,payload))
        return response
    monkeypatch.setattr(model,"_request",request)
    history=[{"role":"user","content":"hello"},{"role":"assistant","content":"hi"},{"role":"user","content":"follow up"}]
    assert model.dialogue(history,"You are helpful")=="Hi"
    p, payload=captured[0]
    assert p==path and "format" not in payload and "tools" not in payload
    assert payload["messages"][-3:]==history
    if provider=="anthropic": assert payload["system"]=="You are helpful"
    else: assert payload["messages"][0]["role"]=="system"


def test_real_cli_entry_routes_permissioned_mode(monkeypatch):
    import byteflow.companion
    seen={}
    monkeypatch.setattr(AutomationModel,"prepare",lambda self:self)
    monkeypatch.setattr(byteflow.companion,"run_companion",lambda **kwargs:seen.update(kwargs))
    result=CliRunner().invoke(cli,["companion","--safe-chat","--model","llama3"])
    assert result.exit_code==0,result.output
    assert isinstance(seen["conversation_route"],CompanionRoute)
    assert seen["agent"].provider.provider=="ollama"
    result=CliRunner().invoke(cli,["companion","--safe-chat","--provider","openai","--model","test"])
    assert result.exit_code!=0 and "--allow-remote-content" in result.output


def test_natural_browser_review_runs_actual_task_engine(tmp_path,monkeypatch):
    from unittest.mock import Mock,AsyncMock
    from byteflow.conversation import local_task_runner
    import byteflow.browser_control
    provider=Mock()
    provider.provider="ollama"
    browser=Mock()
    browser.open=AsyncMock(return_value={"url":"https://example.com","title":"Example","text":"Example Domain","revision":1,"controls":[]})
    browser.close=AsyncMock()
    browser.perform=AsyncMock()
    monkeypatch.setattr(byteflow.browser_control,"BrowserSession",lambda **kw:browser)
    store=lambda: TaskStore(tmp_path/"db")
    route=CompanionRoute(Conversation(provider),store,runner=local_task_runner(provider,store))
    assert "Read-only" in route.handle("check https://example.com for Example Domain",spoken=True)
    assert not (tmp_path/"db").exists()
    assert "Type" in route.handle("approve",spoken=True)
    assert "Starting" in route.handle("approve")
    route._run_thread.join(3)
    assert "verified" in route.poll()
    assert store().list()[0]["status"]=="verified"
    provider.generate.assert_not_called()
    browser.close.assert_awaited_once()
    assert "verified" in route.handle("show my tasks")


def test_natural_workspace_requires_two_approvals(tmp_path):
    from unittest.mock import Mock
    from byteflow.conversation import local_task_runner
    import time
    project=tmp_path/"project"
    project.mkdir()
    (project/"README.md").write_text("Release 2.0")
    provider=Mock()
    provider.provider="ollama"
    provider.generate.side_effect=['{"action":"read_text","path":"README.md"}','{"action":"write_draft","path":"report.md","text":"Release 2.0"}']
    store=lambda:TaskStore(tmp_path/"db")
    route=CompanionRoute(Conversation(provider),store,runner=local_task_runner(provider,store))
    assert "Local workspace" in route.handle(f'review folder "{project}" and save "report.md"')
    assert "Starting" in route.handle("approve")
    deadline=time.monotonic()+3
    result=None
    while time.monotonic()<deadline and not result:
        result=route.poll()
        time.sleep(.01)
    assert result and "Draft review" in result
    assert not (project/"report.md").exists()
    assert "Type" in route.handle("approve",spoken=True)
    assert not (project/"report.md").exists()
    assert "Exact draft approved" in route.handle("approve")
    route._run_thread.join(3)
    assert "verified" in route.poll()
    assert (project/"report.md").read_text()=="Release 2.0"


def test_manual_browser_requires_typed_approval_and_never_executes_shell(tmp_path):
    launched=[]
    route=CompanionRoute(Conversation(Dialogue()),lambda:TaskStore(tmp_path/"db"),browser_launcher=lambda url:launched.append(url) or "Launch requested")
    assert "manual browsing" in route.handle("open browser https://example.com")
    assert not launched
    assert "Type" in route.handle("approve",spoken=True)
    assert not launched
    assert route.handle("approve")=="Launch requested"
    assert launched==["https://example.com"]
    assert "No task" in route.handle("approve")
    assert not (tmp_path/"db").exists()
    assert "Type" in route.handle("/browser https://example.com",spoken=True)
    assert launched==["https://example.com"]


def test_remote_chat_cannot_send_task_data(tmp_path):
    from unittest.mock import Mock
    from byteflow.conversation import local_task_runner
    provider=Mock()
    provider.provider="openai"
    store=lambda:TaskStore(tmp_path/"db")
    route=CompanionRoute(Conversation(provider),store,runner=local_task_runner(provider,store))
    route.handle("check https://example.com for Example")
    result=route.handle("approve")
    assert "No task data was sent" in result
    assert route._run_thread is None
    provider.generate.assert_not_called()
    assert store().list()[0]["status"]=="queued"


def test_stale_review_identity_cannot_approve_new_scope(tmp_path):
    from byteflow.conversation import ReviewCard
    route=CompanionRoute(Conversation(Dialogue()),lambda:TaskStore(tmp_path/"db"))
    first=route.handle("check https://example.com for Example Domain")
    second=route.handle("check https://example.org for Other")
    assert isinstance(first,ReviewCard) and first.token is not second.token
    assert "no longer current" in route.handle("approve",review_token=first.token)
    assert not (tmp_path/"db").exists()
    assert "queued" in route.handle("approve",review_token=second.token)


def test_schedule_natural_intent_review_and_status(tmp_path):
    from unittest.mock import Mock
    provider=Mock()
    provider.provider="ollama"
    provider.model="qwen"
    schedules=Mock()
    schedules.create.return_value={"id":"test-schedule"}
    schedules.list.return_value=[{"id":"test-schedule","status":"active","runs":0,"max_runs":12,"goal":"verify example"}]
    route=CompanionRoute(Conversation(provider),lambda:TaskStore(tmp_path/"db"),schedule_factory=lambda:schedules)
    result=route.handle("monitor https://example.com for Example Domain every 5 MINUTES")
    assert "maximum 12" in result and "scheduler tick" in result
    schedules.create.assert_not_called()
    assert "Type" in route.handle("approve",spoken=True)
    assert "schedule" in route.handle("approve",review_token=result.token).lower()
    schedules.create.assert_called_once_with("https://example.com","Check page for: Example Domain","Example Domain","qwen",interval=300,max_runs=12,stop_when_verified=True)
    assert "test-schedule" in route.handle("show schedules")


def test_source_linked_web_search_and_lead_candidates(tmp_path):
    from unittest.mock import Mock
    search=Mock(return_value=[{"title":"Example","url":"https://example.com","snippet":"Snippet"}])
    route=CompanionRoute(Conversation(Dialogue()),lambda:TaskStore(tmp_path/"db"),searcher=search)
    card=route.handle("search the web for Python tutorials")
    assert "public search service" in card
    search.assert_not_called()
    assert "Type" in route.handle("approve",spoken=True)
    assert "Searching" in route.handle("approve",review_token=card.token)
    route._run_thread.join(3)
    result=route.poll()
    assert "https://example.com" in result and "not visited sources" in result
    search.assert_called_once_with("Python tutorials",max_results=5)
    card=route.handle("find leads in Ahmedabad")
    route.handle("approve",review_token=card.token)
    route._run_thread.join(3)
    result=route.poll()
    assert "needs_review" in result and "No contact made" in result
    assert not (tmp_path/"db").exists()


def test_live_local_model_switch_alias_preserves_history_rebinds_runner(tmp_path,monkeypatch):
    import byteflow.conversation as module
    old=Dialogue()
    old.provider="ollama";old.model="llama3"
    new=Dialogue()
    new.provider="ollama";new.model="qwen2.5-coder:1.5b"
    session=Conversation(old)
    session.submit("remember dialogue context")
    session.wait(3)
    history=session.history
    seen=[]
    def factory(provider,name):
        seen.append((provider,name))
        return new
    new_runner=lambda *args:("new runner", "")
    monkeypatch.setattr(module,"local_task_runner",lambda prepared,store:new_runner if prepared is new else None)
    route=CompanionRoute(session,lambda:TaskStore(tmp_path/"db"),runner=lambda *args:None,model_factory=factory)
    assert "Checking" in route.handle("q1",spoken=True)
    route._run_thread.join(3)
    assert "Local model verified" in route.poll()
    assert seen==[("ollama","qwen2.5-coder:1.5b")]
    assert session.history==history and route.runner is new_runner and session.model is new
    assert "qwen2.5-coder:1.5b" in route.handle("current model")
    session.submit("follow up")
    session.wait(3)
    assert new.calls[0][0]["content"]=="remember dialogue context"


def test_live_remote_switch_requires_typed_card_and_clears_context(tmp_path):
    old=Dialogue();old.provider="ollama";old.model="llama3"
    new=Dialogue();new.provider="nvidia";new.model="new-model"
    session=Conversation(old)
    session.submit("private previous conversation")
    session.wait(3)
    history=session.history
    calls=[]
    route=CompanionRoute(session,lambda:TaskStore(tmp_path/"db"),model_factory=lambda provider,name:calls.append((provider,name)) or new)
    assert "Type" in route.handle("switch provider nvidia model new-model",spoken=True)
    review=route.handle("switch provider nvidia model new-model")
    assert "history will be cleared" in review and not calls and session.history==history
    assert "Type" in route.handle("approve",spoken=True)
    route.handle("approve",review_token=review.token)
    route._run_thread.join(2)
    assert "API connection not yet tested" in route.poll()
    assert calls==[("nvidia","new-model")] and not session.history
    session.submit("only new content")
    session.wait(2)
    assert new.calls==[[{"role":"user","content":"only new content"}]]


def test_switch_failure_cancel_and_busy_keep_old_model(tmp_path):
    old=Dialogue();old.provider="ollama";old.model="old"
    session=Conversation(old)
    def fail(*args): raise RuntimeError("private API key")
    route=CompanionRoute(session,lambda:TaskStore(tmp_path/"db"),model_factory=fail)
    assert "Checking" in route.handle("switch model missing")
    route._run_thread.join(3)
    output=route.poll()
    assert "failed" in output and "private API" not in output and session.model is old
    old.ready.clear()
    session.submit("busy")
    assert "Wait" in route.handle("switch model llama3")
    old.ready.set()
    session.wait(3)
    new=Dialogue();new.provider="ollama";new.model="llama3"
    started=threading.Event();finish=threading.Event()
    def delayed(*args):
        started.set();finish.wait(3)
        return new
    route.model_factory=delayed
    route.handle("switch model llama3")
    assert started.wait(2)
    route.handle("stop")
    finish.set();route._run_thread.join(3)
    assert session.model is old and route.poll() is None
