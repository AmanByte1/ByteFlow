"""Trusted chat adapter for local project planning and durable coding evidence.

No model executes a plan. Scope and actual review objects stay in memory; the
journal stores only receipts and typed observations.
"""
from dataclasses import asdict, dataclass
import json
import re
from .coding_workflow import BuildObservation, FINAL, WorkflowError, sha256
from .code_review import CodeProject
from .project_context import plan_project


def digest_record(value):
    return sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode("utf-8"))


@dataclass
class ActiveCoding:
    task_id: str
    root: str
    root_identity: tuple
    goal: str
    failure: str = ""


class CodingRun:
    def __init__(self,journal):
        self.journal=journal
        self.active=None

    def begin(self,project,goal):
        if self.active and self.journal.get(self.active.task_id)["phase"] not in FINAL:
            raise WorkflowError("Finish or cancel the existing coding workflow before selecting a new scope.")
        scope=digest_record([str(project.root),list(project._root_id)])
        row=self.journal.create(scope,repair_budget=2)
        self.active=ActiveCoding(row["id"],str(project.root),project._root_id,goal)
        return row

    def make_plan(self,provider,*,repair=False,cancel=None):
        a=self.active
        if not a:
            raise WorkflowError("No active coding workflow.")
        project=CodeProject(a.root)
        if project._root_id!=a.root_identity:
            raise WorkflowError("Project directory identity changed.")
        goal=a.goal if not repair else a.goal+" (Previous reviewed build result: "+a.failure[:150]+". Propose a small repair.)"
        goal=goal[:1500]
        plan=plan_project(a.root,goal,provider,approved_capabilities=("inspect",))
        if cancel is not None and cancel.is_set():
            return None
        digest=digest_record(asdict(plan))
        row=(self.journal.repair(a.task_id,digest,operator_approved=True) if repair
             else self.journal.plan(a.task_id,digest))
        steps="\n".join(f"{i}. {step.action} · {step.path} — {step.rationale}" for i,step in enumerate(plan.steps,1))
        next_step=plan.steps[0]
        return (f"Coding task {a.task_id} · {row['phase']}\nScope: {a.root}\nGoal: {a.goal}\n"
                f"{steps}\n\nFirst suggested step: {next_step.action} {next_step.path}. "
                "Proposal only. Ask for a scoped edit or fixed build recipe to review next. "
                f"Repair budget: {row['repairs']}/{row['repair_budget']} used. No files changed.")

    def status(self,task_id=None):
        if not task_id and not self.active:
            return "No active coding workflow. Start with a reviewed project plan."
        task_id=task_id or self.active.task_id
        row=self.journal.get(task_id)
        events=self.journal.events(task_id)
        last=events[-1]
        return (f"Coding task {task_id} · {row['phase']}\nRepair budget: {row['repairs']}/{row['repair_budget']} used. "
                f"Last recorded evidence: {last['kind']}. "
                + (f"Observed exit: {last['returncode']}. " if last.get("returncode") is not None else "")
                + (f"Observed count: {last['count']}." if last.get("count") is not None else ""))

    def recent(self):
        rows=self.journal.list()
        return "\n".join(f"{r['id']} · {r['phase']} · repair {r['repairs']}/{r['repair_budget']}" for r in rows) or "No saved coding tasks."

    def require_repair(self):
        if not self.active:
            raise WorkflowError("Select a coding workflow in this session first.")
        row=self.journal.get(self.active.task_id)
        if row["phase"]!="repair_required":
            raise WorkflowError("Repair requires a failed or unverified build observation.")
        return row

    def attached(self,root):
        if not self.active:
            return False
        row=self.journal.get(self.active.task_id)
        if row["phase"] in FINAL:
            return False
        project=CodeProject(root)
        if str(project.root)!=self.active.root or project._root_id!=self.active.root_identity:
            raise WorkflowError("This action is outside the active coding workflow scope. Cancel it or use its reviewed folder.")
        return True

    def propose_edit(self,root,new_sha):
        if not self.attached(root):
            return None
        a=self.active
        row=self.journal.propose_edit(a.task_id,new_sha)
        return (a.task_id,row["review"])

    def reviewed_scaffold(self,project,review):
        """A user-supplied manifest is a concrete plan, not model inference."""
        if not self.attached(project.root):
            self.begin(project.scope,"Create explicitly reviewed source manifest")
            self.journal.plan(self.active.task_id,digest_record([review.approval_sha256,"manual_manifest"]))
        digest=digest_record(sorted((f.path,f.sha256) for f in review.files))
        return self.propose_edit(project.root,digest)

    def observe_scaffold(self,binding,result):
        if not binding:return ""
        if result.get("verified") is not True:
            raise WorkflowError("Scaffold adapter did not verify actual files.")
        digest=digest_record(sorted((f["path"],f["sha256"]) for f in result["files"]))
        row=self.journal.observe_edit(*binding,digest,verified_by_adapter=True)
        return f"\nCoding task {row['id']} · {row['phase']}. Next: review a fixed build/test recipe."

    def propose_build(self,recipe):
        if not self.attached(recipe.root):
            return None
        expected="tests" if recipe.name=="python-unittest" else "process"
        row=self.journal.propose_build(self.active.task_id,recipe.approval,expected)
        return (self.active.task_id,row["review"])

    def claim(self,binding):
        if not binding:return
        task,receipt=binding
        self.journal.approve(task,receipt,operator_approved=True)
        self.journal.claim(task,receipt)

    def observe_edit(self,binding,result):
        if not binding:return ""
        if result.get("verified") is not True:
            raise WorkflowError("Edit adapter did not verify the actual source.")
        row=self.journal.observe_edit(*binding,result["sha256"],verified_by_adapter=True)
        return f"\nCoding task {row['id']} · {row['phase']}. Next: review a fixed build/test recipe."

    def observe_build(self,binding,recipe,result):
        if not binding:return ""
        tests=0
        if recipe.name=="python-unittest" and result.get("status")=="completed" and result.get("returncode")==0:
            matches=re.findall(r"^Ran (\d+) tests? in ",result.get("log",""),re.MULTILINE)
            if matches and int(matches[-1])>0:
                tests=int(matches[-1])
        status=result["status"]
        observed=BuildObservation(recipe.approval,status,result.get("returncode"),digest_record(result),tests)
        row=self.journal.observe_build(*binding,observed,verified_by_adapter=True)
        if self.active and row["phase"]=="repair_required":
            self.active.failure=f"{recipe.name}: {status}; exit {result.get('returncode')}"
        note=" Ask for a repair coding task to review a new bounded plan." if row["phase"]=="repair_required" else ""
        return f"\nCoding task {row['id']} · {row['phase']}."+note

    def cancel(self):
        if not self.active:return
        row=self.journal.get(self.active.task_id)
        if row["phase"] not in FINAL:
            self.journal.cancel(self.active.task_id,operator_approved=True)
