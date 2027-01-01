"""Durable local coding-workflow controller; no shell, model or file-edit execution.

Only a trusted UI/orchestrator may call operator and observer methods.
Receipts bind exact reviewed content digests; they are not authentication.
"""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import re
import secrets
import sqlite3
from pathlib import Path

DEFAULT_DB = Path.home()/".byteflow"/"coding_workflows.sqlite3"
MAX_REPAIRS = 5
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
BUILD_KINDS = {"tests","artifact","process"}
BUILD_RESULTS = {"completed","failed","timed_out","cancelled","test_unverified",
                 "artifact_unverified","artifact_verification_failed","cleanup_unverified","blocked_dependencies"}
FINAL = {"verified","exhausted","cancelled"}
RUNNING = {"edit_running","build_running","dependency_running","interrupted","cancel_pending"}


class WorkflowError(ValueError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest(value):
    if not isinstance(value,str) or not DIGEST.fullmatch(value):
        raise WorkflowError("Expected an exact SHA-256 receipt.")
    return value


def _operator(value):
    if value is not True:
        raise WorkflowError("Explicit trusted operator approval required.")


@dataclasses.dataclass(frozen=True)
class BuildObservation:
    recipe_receipt: str
    status: str
    returncode: int | None
    observation_digest: str  # digest computed by trusted execution adapter, not model
    tests_passed: int = 0
    artifact_digest: str | None = None


class CodingJournal:
    """SQLite records only bounded enums, counters, timestamps and SHA-256 digests.

    Never stores file paths, task descriptions, patch contents, commands, raw
    output, credentials or arbitrary text. The caller owns local review artifacts.
    """
    def __init__(self,path=DEFAULT_DB):
        self.path=Path(path)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS coding_tasks (
                id TEXT PRIMARY KEY, scope TEXT NOT NULL, plan TEXT,
                phase TEXT NOT NULL, revision INTEGER NOT NULL,
                repairs INTEGER NOT NULL, repair_budget INTEGER NOT NULL,
                proposal TEXT, review TEXT, expected TEXT,
                action TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0,
                updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("""CREATE TABLE IF NOT EXISTS coding_events (
                task_id TEXT NOT NULL, revision INTEGER NOT NULL,
                phase TEXT NOT NULL, kind TEXT NOT NULL, evidence TEXT,
                returncode INTEGER, count INTEGER,
                updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(task_id,revision))""")

    @contextlib.contextmanager
    def _transaction(self):
        db=sqlite3.connect(str(self.path),timeout=5)
        db.row_factory=sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _row(self, db, task_id):
        row=db.execute("SELECT * FROM coding_tasks WHERE id=?",(task_id,)).fetchone()
        if row is None:
            raise WorkflowError("Unknown coding task.")
        return dict(row)

    def _advance(self, db, row, phase, kind, *, evidence=None, returncode=None, count=None, **updates):
        revision=row["revision"]+1
        allowed={"plan","repairs","proposal","review","expected","action","cancel_requested"}
        if not set(updates)<=allowed:
            raise RuntimeError("Unknown internal field.")
        patch={"phase":phase,"revision":revision,**updates}
        db.execute("UPDATE coding_tasks SET "+",".join(k+"=?" for k in patch)+
                   ",updated=CURRENT_TIMESTAMP WHERE id=?",(*patch.values(),row["id"]))
        db.execute("INSERT INTO coding_events(task_id,revision,phase,kind,evidence,returncode,count) VALUES(?,?,?,?,?,?,?)",
                   (row["id"],revision,phase,kind,evidence,returncode,count))
        return self._row(db,row["id"])

    def create(self, scope_digest, *, repair_budget=2):
        _digest(scope_digest)
        if type(repair_budget) is not int or not 0<=repair_budget<=MAX_REPAIRS:
            raise WorkflowError("Repair budget out of bounds.")
        task_id=secrets.token_hex(16)
        with self._transaction() as db:
            db.execute("INSERT INTO coding_tasks(id,scope,phase,revision,repairs,repair_budget) VALUES(?,?,'planning',0,0,?)",
                       (task_id,scope_digest,repair_budget))
            db.execute("INSERT INTO coding_events(task_id,revision,phase,kind) VALUES(?,0,'planning','created')",(task_id,))
            return self._row(db,task_id)

    def get(self, task_id):
        with self._transaction() as db:
            return self._row(db,task_id)

    def list(self):
        """Recent receipt-only tasks; no raw workspace scope or source is stored."""
        with self._transaction() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,phase,repairs,repair_budget,updated FROM coding_tasks ORDER BY updated DESC,id LIMIT 30")]

    def events(self, task_id):
        with self._transaction() as db:
            self._row(db,task_id)
            return [dict(x) for x in db.execute("SELECT * FROM coding_events WHERE task_id=? ORDER BY revision",(task_id,))]

    def _require(self,row,*phases):
        if row["phase"] not in phases:
            raise WorkflowError(f"Cannot perform this transition from {row['phase']}.")

    def plan(self, task_id, plan_digest):
        _digest(plan_digest)
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"planning")
            return self._advance(db,row,"planned","plan_recorded",evidence=plan_digest,plan=plan_digest)

    def _propose(self,db,row,action,payload,expected=None):
        _digest(payload)
        # Revision and unique per-task nonce ensure stale or cross-task approvals fail.
        receipt=sha256(json.dumps([row["id"],row["scope"],row["plan"],row["revision"]+1,action,payload,expected],
                                  separators=(",",":")).encode())
        return self._advance(db,row,action+"_review","review_requested",evidence=payload,
                             proposal=payload,review=receipt,expected=expected,action=action)

    def propose_edit(self,task_id,patch_digest):
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"planned")
            return self._propose(db,row,"edit",patch_digest)

    def propose_build(self,task_id,recipe_receipt,expected):
        if expected not in BUILD_KINDS:
            raise WorkflowError("Build verification criterion must be tests, artifact or process.")
        with self._transaction() as db:
            row=self._row(db,task_id)
            # No mutation is permitted between edit verification and build review by this controller.
            self._require(row,"planned","edit_verified","dependencies_ready")
            return self._propose(db,row,"build",recipe_receipt,expected)

    def approve(self, task_id,review_receipt,*,operator_approved=False):
        _operator(operator_approved)
        _digest(review_receipt)
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"edit_review","build_review","dependency_review")
            if not secrets.compare_digest(row["review"],review_receipt):
                raise WorkflowError("Review receipt does not match the current proposal.")
            return self._advance(db,row,row["action"]+"_approved","review_approved",evidence=review_receipt)

    def claim(self,task_id,action_receipt):
        """Atomic, single-use handoff to a trusted executor; never execute here."""
        _digest(action_receipt)
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"edit_approved","build_approved","dependency_approved")
            if not secrets.compare_digest(row["review"],action_receipt):
                raise WorkflowError("Action receipt does not match approved review.")
            return self._advance(db,row,row["action"]+"_running","action_claimed",evidence=action_receipt)

    def _match(self,row,receipt,action):
        _digest(receipt)
        if row["action"]!=action or not secrets.compare_digest(row["review"] or "",receipt):
            raise WorkflowError("Observation does not match claimed action.")

    def observe_edit(self,task_id,action_receipt,actual_patch_digest,*,verified_by_adapter=False):
        """Adapter verifies the actual workspace patch exactly matches the review."""
        if verified_by_adapter is not True:
            raise WorkflowError("Trusted workspace verification is required.")
        _digest(actual_patch_digest)
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"edit_running","cancel_pending")
            self._match(row,action_receipt,"edit")
            if row["phase"]=="cancel_pending":
                return self._advance(db,row,"cancelled","cancel_confirmed",evidence=actual_patch_digest)
            matched=secrets.compare_digest(row["proposal"],actual_patch_digest)
            return self._advance(db,row,"edit_verified" if matched else "repair_required",
                                 "edit_matched" if matched else "edit_mismatch",evidence=actual_patch_digest)

    def observe_build(self,task_id,action_receipt,observation,*,verified_by_adapter=False):
        if verified_by_adapter is not True or type(observation) is not BuildObservation:
            raise WorkflowError("Trusted typed build observation required.")
        _digest(observation.recipe_receipt);_digest(observation.observation_digest)
        if observation.status not in BUILD_RESULTS or (observation.returncode is not None and
              (type(observation.returncode) is not int or not -2**31<=observation.returncode<2**31)):
            raise WorkflowError("Invalid build result.")
        if type(observation.tests_passed) is not int or not 0<=observation.tests_passed<=1_000_000:
            raise WorkflowError("Invalid test count.")
        if observation.artifact_digest is not None:_digest(observation.artifact_digest)
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"build_running","cancel_pending")
            self._match(row,action_receipt,"build")
            if not secrets.compare_digest(row["proposal"],observation.recipe_receipt):
                raise WorkflowError("Observed recipe differs from the reviewed recipe.")
            if row["phase"]=="cancel_pending":
                # Cancellation is a request, not confirmation. Adapter must observe termination.
                if observation.status not in {"cancelled","completed","failed","timed_out","test_unverified",
                                              "artifact_unverified","artifact_verification_failed","cleanup_unverified"}:
                    raise WorkflowError("Cancellation requires an observed executor outcome.")
                phase,kind=("interrupted","cleanup_unverified") if observation.status=="cleanup_unverified" else ("cancelled","cancel_confirmed")
            elif observation.status=="blocked_dependencies":
                phase,kind="blocked_dependencies","dependencies_blocked"
            elif observation.status=="cancelled":
                phase,kind="cancelled","executor_cancelled"
            elif observation.status=="cleanup_unverified":
                phase,kind="interrupted","cleanup_unverified"
            else:
                proof=(row["expected"]=="process" or
                       row["expected"]=="tests" and observation.tests_passed>0 or
                       row["expected"]=="artifact" and observation.artifact_digest is not None)
                success=observation.status=="completed" and observation.returncode==0 and proof
                phase="verified" if success else ("repair_required" if row["repairs"]<row["repair_budget"] else "exhausted")
                kind="build_verified" if success else "build_not_verified"
            result=self._advance(db,row,phase,kind,evidence=observation.observation_digest,
                                 returncode=observation.returncode,count=observation.tests_passed)
            if observation.artifact_digest:
                result=self._advance(db,result,phase,"artifact_observed",evidence=observation.artifact_digest)
            return result

    def repair(self,task_id,new_plan_digest,*,operator_approved=False):
        """Consumes bounded repair budget; edit/build proposals require new exact reviews."""
        _operator(operator_approved);_digest(new_plan_digest)
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"repair_required")
            if row["repairs"]>=row["repair_budget"]:
                return self._advance(db,row,"exhausted","repair_budget_exhausted")
            return self._advance(db,row,"planned","repair_started",evidence=new_plan_digest,
                                 repairs=row["repairs"]+1,plan=new_plan_digest,proposal=None,review=None,expected=None,action=None)

    def propose_dependencies(self,task_id,scope_digest):
        """Review external dependency preparation scope; this journal never installs anything."""
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"blocked_dependencies")
            return self._propose(db,row,"dependency",scope_digest)

    def dependency_ready(self,task_id,review_receipt,evidence_digest,*,verified_by_adapter=False):
        if verified_by_adapter is not True:
            raise WorkflowError("Actual dependency evidence required.")
        _digest(evidence_digest)
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"dependency_running","cancel_pending")
            self._match(row,review_receipt,"dependency")
            if row["phase"]=="cancel_pending":
                return self._advance(db,row,"cancelled","cancel_confirmed",evidence=evidence_digest)
            # Count dependency retries against the same finite retry budget.
            if row["repairs"]>=row["repair_budget"]:
                return self._advance(db,row,"exhausted","repair_budget_exhausted")
            return self._advance(db,row,"dependencies_ready","dependencies_verified",evidence=evidence_digest,
                                 repairs=row["repairs"]+1,proposal=None,review=None,expected=None,action=None)

    def cancel(self, task_id, *,operator_approved=False):
        _operator(operator_approved)
        with self._transaction() as db:
            row=self._row(db,task_id)
            if row["phase"] in FINAL:
                raise WorkflowError("Task is already terminal.")
            if row["phase"]=="cancel_pending" or (row["phase"]=="interrupted" and row["cancel_requested"]):return row
            if row["phase"] in RUNNING:
                return self._advance(db,row,"cancel_pending","cancel_requested",cancel_requested=1)
            return self._advance(db,row,"cancelled","cancelled_without_action",cancel_requested=1)

    def recover(self,task_id,*,operator_approved=False):
        """After interruption, mark unknown observations. Never replay or resume automatically."""
        _operator(operator_approved)
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"edit_running","build_running","dependency_running","cancel_pending")
            return self._advance(db,row,"interrupted","outcome_unknown",cancel_requested=row["cancel_requested"])

    def restart(self,task_id,new_plan_digest,*,operator_approved=False,workspace_reconciled=False):
        _operator(operator_approved);_digest(new_plan_digest)
        if workspace_reconciled is not True:
            raise WorkflowError("Reconcile workspace and running processes before restarting.")
        with self._transaction() as db:
            row=self._row(db,task_id)
            self._require(row,"interrupted")
            if row["cancel_requested"]:
                return self._advance(db,row,"cancelled","cancel_reconciled")
            if row["repairs"]>=row["repair_budget"]:
                return self._advance(db,row,"exhausted","repair_budget_exhausted")
            return self._advance(db,row,"planned","interruption_reconciled",evidence=new_plan_digest,
                                 repairs=row["repairs"]+1,plan=new_plan_digest,proposal=None,review=None,expected=None,action=None)
