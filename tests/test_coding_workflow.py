import sqlite3
from concurrent.futures import ThreadPoolExecutor
import pytest
from byteflow.coding_workflow import BuildObservation,CodingJournal,WorkflowError,sha256

def d(s):return sha256(s.encode())

def planned(j, budget=2):
    row=j.create(d("trusted workspace"),repair_budget=budget)
    return j.plan(row["id"],d("specific plan"))["id"]

def approve_claim(j,row):
    j.approve(row["id"],row["review"],operator_approved=True)
    j.claim(row["id"],row["review"])
    return row["review"]

def edit(j,id):
    row=j.propose_edit(id,d("patch"))
    token=approve_claim(j,row)
    assert j.observe_edit(id,token,d("patch"),verified_by_adapter=True)["phase"]=="edit_verified"

def build(j,id,kind="tests"):
    row=j.propose_build(id,d("recipe"),kind)
    return approve_claim(j,row)

def observed(status="completed",rc=0,tests=1,artifact=None):
    return BuildObservation(d("recipe"),status,rc,d("actual execution record"),tests,artifact)

def test_edit_build_verify_persists(tmp_path):
    path=tmp_path/"journal.sqlite3"
    j=CodingJournal(path);id=planned(j)
    edit(j,id);receipt=build(j,id)
    row=j.observe_build(id,receipt,observed(),verified_by_adapter=True)
    assert row["phase"]=="verified"
    reopened=CodingJournal(path)
    assert reopened.get(id)["phase"]=="verified"
    assert reopened.events(id)[-1]["kind"]=="build_verified"

def test_exact_operator_approval_and_single_claim(tmp_path):
    j=CodingJournal(tmp_path/"j");id=planned(j)
    row=j.propose_edit(id,d("patch"))
    with pytest.raises(WorkflowError): j.approve(id,row["review"])
    with pytest.raises(WorkflowError): j.approve(id,d("wrong"),operator_approved=True)
    j.approve(id,row["review"],operator_approved=True)
    def claim():
        try:j.claim(id,row["review"]);return True
        except WorkflowError:return False
    with ThreadPoolExecutor(max_workers=2) as ex:
        outcomes=list(ex.map(lambda _:claim(),range(2)))
    assert outcomes.count(True)==1
    with pytest.raises(WorkflowError):j.observe_edit(id,row["review"],d("patch"))
    assert j.observe_edit(id,row["review"],d("other patch"),verified_by_adapter=True)["phase"]=="repair_required"

def test_failed_build_repair_budget_and_stale_receipt(tmp_path):
    j=CodingJournal(tmp_path/"j");id=planned(j,1)
    first=build(j,id)
    assert j.observe_build(id,first,observed("failed",1,0),verified_by_adapter=True)["phase"]=="repair_required"
    with pytest.raises(WorkflowError):j.repair(id,d("repair"))
    j.repair(id,d("repair"),operator_approved=True)
    second=build(j,id)
    assert first!=second
    with pytest.raises(WorkflowError):j.observe_build(id,first,observed(),verified_by_adapter=True)
    assert j.observe_build(id,second,observed("failed",1,0),verified_by_adapter=True)["phase"]=="exhausted"

@pytest.mark.parametrize("kind,observation",[
    ("tests",observed(tests=0)),("artifact",observed()),("process",observed(rc=1)),
    ("process",observed(rc=None)),("artifact",observed("artifact_unverified",0,0))])
def test_no_actual_evidence_no_verified_success(tmp_path,kind,observation):
    j=CodingJournal(tmp_path/"j");id=planned(j,0)
    receipt=build(j,id,kind)
    assert j.observe_build(id,receipt,observation,verified_by_adapter=True)["phase"]=="exhausted"

def test_fresh_artifact_digest_recorded(tmp_path):
    j=CodingJournal(tmp_path/"j");id=planned(j)
    receipt=build(j,id,"artifact")
    evidence=observed(tests=0,artifact=d("actual artifact bytes"))
    assert j.observe_build(id,receipt,evidence,verified_by_adapter=True)["phase"]=="verified"
    assert j.events(id)[-1]["evidence"]==d("actual artifact bytes")

def test_interruption_is_not_replay_and_restart_needs_reconciliation(tmp_path):
    path=tmp_path/"j";j=CodingJournal(path);id=planned(j)
    receipt=build(j,id)
    next_j=CodingJournal(path)
    assert next_j.get(id)["phase"]=="build_running"
    next_j.recover(id,operator_approved=True)
    with pytest.raises(WorkflowError):next_j.claim(id,receipt)
    with pytest.raises(WorkflowError):next_j.restart(id,d("new plan"),operator_approved=True)
    next_j.restart(id,d("new plan"),operator_approved=True,workspace_reconciled=True)
    assert next_j.get(id)["repairs"]==1
    assert build(next_j,id)!=receipt

def test_cancel_is_request_not_confirmation(tmp_path):
    j=CodingJournal(tmp_path/"j");id=planned(j)
    receipt=build(j,id)
    assert j.cancel(id,operator_approved=True)["phase"]=="cancel_pending"
    assert j.observe_build(id,receipt,observed("cleanup_unverified",0),verified_by_adapter=True)["phase"]=="interrupted"
    with pytest.raises(WorkflowError):j.claim(id,receipt)
    assert j.restart(id,d("reconcile"),operator_approved=True,workspace_reconciled=True)["phase"]=="cancelled"

def test_dependencies_require_separate_scope_receipt_and_evidence(tmp_path):
    j=CodingJournal(tmp_path/"j");id=planned(j)
    receipt=build(j,id)
    assert j.observe_build(id,receipt,observed("blocked_dependencies",None,0),verified_by_adapter=True)["phase"]=="blocked_dependencies"
    with pytest.raises(WorkflowError):j.propose_build(id,d("same recipe"),"tests")
    dep=j.propose_dependencies(id,d("reviewed dependency scope"))
    depreceipt=approve_claim(j,dep)
    with pytest.raises(WorkflowError):j.dependency_ready(id,depreceipt,d("real evidence"))
    assert j.dependency_ready(id,depreceipt,d("real evidence"),verified_by_adapter=True)["phase"]=="dependencies_ready"
    assert build(j,id)!=receipt

def test_metadata_only_and_no_untrusted_result(tmp_path):
    path=tmp_path/"j";j=CodingJournal(path);id=planned(j)
    receipt=build(j,id)
    with pytest.raises(WorkflowError):j.observe_build(id,receipt,observed(),verified_by_adapter=False)
    with pytest.raises(WorkflowError):j.observe_build(id,receipt,{"status":"completed"},verified_by_adapter=True)
    with pytest.raises(WorkflowError):j.observe_build(id,receipt,BuildObservation(d("recipe"),"my-api-secret",0,d("out")),verified_by_adapter=True)
    assert b"my-api-secret" not in path.read_bytes()
    with sqlite3.connect(path) as db:
        columns={x[1] for x in db.execute("PRAGMA table_info(coding_tasks)")}
        assert not columns.intersection({"goal","path","command","log","api_key","patch_contents"})
