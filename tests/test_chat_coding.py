"""Single-chat coding gates: actual temp-file edits and a fixed test subprocess."""
import json
import pytest
from byteflow.conversation import CompanionRoute,Conversation,ConversationError,ReviewCard
from byteflow.providers.automation_model import AutomationModel
from byteflow.task_agent import TaskStore

def route(tmp_path,monkeypatch):
    model=AutomationModel("ollama","llama3")
    monkeypatch.setattr(model,"prepare",lambda:model)
    return CompanionRoute(Conversation(model),lambda:TaskStore(tmp_path/"tasks.db"))

def test_edit_first_draft_then_exact_card(tmp_path,monkeypatch):
    project=tmp_path/"project";project.mkdir()
    source=project/"app.py";source.write_text("VALUE = 1\n")
    r=route(tmp_path,monkeypatch)
    monkeypatch.setattr(r.conversation.model,"choose",lambda *args:json.dumps({"replacement":"VALUE = 2\n"}))
    card=r.handle(f'edit file "app.py" in project "{project}" to fix value')
    assert isinstance(card,ReviewCard) and "no write yet" in card
    assert source.read_text()=="VALUE = 1\n"
    assert "Drafting" in r.handle("approve",review_token=card.token)
    r._run_thread.join(3)
    edit=r.poll()
    assert isinstance(edit,ReviewCard) and "VALUE = 2" in edit
    assert source.read_text()=="VALUE = 1\n"
    assert "exact" in r.handle("approve").lower()
    assert "no longer current" in r.handle("approve",review_token=card.token)
    assert "verified" in r.handle("approve",review_token=edit.token)
    assert source.read_text()=="VALUE = 2\n"

def test_source_changed_before_approved_draft(tmp_path,monkeypatch):
    project=tmp_path/"project";project.mkdir()
    source=project/"app.py";source.write_text("VALUE = 1\n")
    r=route(tmp_path,monkeypatch)
    monkeypatch.setattr(r.conversation.model,"choose",lambda *args:pytest.fail("stale source sent to model"))
    card=r.handle(f"/edit {project} | app.py | fix value")
    source.write_text("VALUE = 3\n")
    r.handle("approve",review_token=card.token)
    r._run_thread.join(3)
    assert "failed" in r.poll() and source.read_text()=="VALUE = 3\n"

def test_scaffold_only_exact_review_and_real_readback(tmp_path,monkeypatch):
    folder=tmp_path/"new";folder.mkdir()
    r=route(tmp_path,monkeypatch)
    card=r.handle(f"/scaffold {folder} | "+json.dumps({"index.html":"<!doctype html><p>Hello</p>","style.css":"p { color: black; }"}))
    assert isinstance(card,ReviewCard) and not list(folder.iterdir())
    assert "exact" in r.handle("approve").lower()
    assert not list(folder.iterdir())
    text=r.handle("approve",review_token=card.token)
    assert "verified" in text and "<p>Hello</p>" in (folder/"index.html").read_text()

def test_fixed_build_recipe_real_exit_and_no_auto_install(tmp_path,monkeypatch):
    project=tmp_path/"project";project.mkdir()
    tests=project/"tests";tests.mkdir()
    (tests/"test_dummy.py").write_text("import unittest\nclass Test(unittest.TestCase):\n    def test_ok(self): self.assertEqual(1,1)\n")
    r=route(tmp_path,monkeypatch)
    card=r.handle(f'run python-unittest in "{project}"')
    assert isinstance(card,ReviewCard) and "not a sandbox" in card
    assert "exact" in r.handle("approve").lower()
    assert "Executing" in r.handle("approve",review_token=card.token)
    r._run_thread.join(8)
    output=r.poll()
    assert '"status": "completed"' in output and '"returncode": 0' in output and "Ran 1 test" in output
    with pytest.raises(ConversationError):
        r.handle(f"/build {project} | android-release-aab")
    with pytest.raises(ConversationError):
        r.handle(f"/build {project} | npm install")

def test_no_remote_code_or_registration(tmp_path,monkeypatch):
    r=route(tmp_path,monkeypatch)
    r.conversation.model.provider="openai"
    with pytest.raises(ConversationError):
        r.handle("/edit missing | test.py | fix")
    assert "Type" in r.handle("/edit missing | test.py | fix",spoken=True)
