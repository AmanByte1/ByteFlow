import json
from dataclasses import replace
import pytest

from byteflow.project_generation import ProjectGenerator, ProjectGenerationError, WEB_FILES, PREDICT_TOKENS
from byteflow.project_scaffold import NewProject
from byteflow.providers.automation_model import AutomationModel, AutomationModelError
from byteflow.workspace_tools import WorkspaceError


SITE = {
    "index.html": '<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width"><title>Fixture</title><link rel="stylesheet" href="styles.css"></head><body><main><button id="test">Test</button></main><script src="app.js" defer></script></body></html>',
    "styles.css": 'body{margin:0;display:grid;place-items:center}@media(max-width:600px){main{width:95%}}',
    "app.js": 'document.querySelector("#test").addEventListener("click", e => {e.target.textContent="Ready";});',
}


class Response:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()
    def read(self, size=-1):
        return self.body[:size] if size >= 0 else self.body
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False


@pytest.fixture
def fixture_model(monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    calls = []
    state = {"sources": SITE.copy(), "reason": "stop", "invalid": None, "installed": True}
    def transport(req, timeout):
        assert req.full_url.startswith("http://127.0.0.1:11434/api/")
        if req.full_url.endswith("/tags"):
            calls.append(("tags", None))
            return Response({"models": [{"name":"fixture:latest", "digest":"test", "size":1}] if state["installed"] else []})
        data = json.loads(req.data)
        assert data["stream"] is False
        assert "tools" not in data
        assert data["options"]["num_predict"] == PREDICT_TOKENS > 256
        prompt = json.loads(data["messages"][1]["content"])
        calls.append(("file", prompt))
        raw = json.dumps({"content": state["sources"][prompt["target_path"]]})
        if state["invalid"] is not None:
            raw = state["invalid"]
        return Response({"done":True,"done_reason":state["reason"],"message":{"content":raw}})
    return AutomationModel(model="fixture", transport=transport), calls, state


def test_staged_generation_and_exact_scaffold_approval(tmp_path, fixture_model):
    model, calls, _ = fixture_model
    scope = NewProject(tmp_path)
    review = ProjectGenerator(model).propose(scope, "Generate responsive offline website.")
    assert list(tmp_path.iterdir()) == []
    assert {item.path:item.text for item in review.files} == SITE
    assert calls[0][0] == "tags"
    assert [x[1]["target_path"] for x in calls[1:]] == list(WEB_FILES)
    assert calls[-1][1]["source_context"]["styles.css"] == SITE["styles.css"]
    assert str(tmp_path) not in json.dumps(calls)
    with pytest.raises(WorkspaceError):
        scope.apply(review, "wrong")
    assert list(tmp_path.iterdir()) == []
    assert scope.apply(review, review.approval_sha256)["verified"]
    for name, content in SITE.items():
        assert (tmp_path/name).read_text() == content


@pytest.mark.parametrize("invalid", ['{"path":"../outside", "content":"x"}', '{"content":"x","content":"other"}', '{"content":123}', 'not json', '{"content":"fetch(\\"https://example.com\\")"}'])
def test_model_bad_response_never_produces_review(tmp_path, fixture_model, invalid):
    model, _, state = fixture_model
    state["invalid"] = invalid
    with pytest.raises(WorkspaceError):
        ProjectGenerator(model).propose(NewProject(tmp_path), "Create offline site")
    assert list(tmp_path.iterdir()) == []


def test_truncation_and_uninstalled_fail_closed(tmp_path, fixture_model):
    model, calls, state = fixture_model
    generator = ProjectGenerator(model)
    scope = NewProject(tmp_path)
    state["reason"] = "length"
    with pytest.raises(ProjectGenerationError, match="complete response"):
        generator.propose(scope, "Create site")
    assert len(calls) == 2
    state["installed"] = False
    with pytest.raises(ProjectGenerationError, match="locally installed"):
        generator.propose(scope, "Create site")
    assert list(tmp_path.iterdir()) == []


def test_repair_new_exact_hash_no_new_paths(tmp_path, fixture_model):
    model, calls, state = fixture_model
    generator = ProjectGenerator(model)
    scope = NewProject(tmp_path)
    original = generator.propose(scope, "Create responsive website")
    with pytest.raises(ProjectGenerationError, match="Repair paths"):
        generator.repair(scope, original, "Create responsive website", "Fix contrast", selected_paths=["../extra.js"])
    state["sources"]["styles.css"] = SITE["styles.css"] + "\nbutton{background:#222;color:white}"
    repaired = generator.repair(scope, original, "Create responsive website", "Fix contrast", selected_paths=["styles.css"])
    assert repaired.approval_sha256 != original.approval_sha256
    assert list(tmp_path.iterdir()) == []
    assert calls[-1][1]["operator_test_feedback"] == "Fix contrast"
    with pytest.raises(WorkspaceError):
        scope.apply(repaired, original.approval_sha256)
    assert scope.apply(repaired, repaired.approval_sha256)["verified"]
    assert "background:#222" in (tmp_path/"styles.css").read_text()


def test_manifest_validated_before_model_calls(tmp_path, fixture_model):
    model, calls, _ = fixture_model
    with pytest.raises(WorkspaceError):
        ProjectGenerator(model).propose(NewProject(tmp_path), "Create site", paths=["../escape.js"])
    assert calls == []


def test_remote_endpoint_rejected(fixture_model):
    model, calls, _ = fixture_model
    model.base = "https://ollama.com"
    with pytest.raises(AutomationModelError, match="endpoint"):
        ProjectGenerator(model)
    assert calls == []

def test_secret_brief_and_tampered_review_refused(tmp_path, fixture_model):
    model, calls, _ = fixture_model
    generator = ProjectGenerator(model)
    scope = NewProject(tmp_path)
    with pytest.raises(WorkspaceError, match="credential"):
        generator.propose(scope, "api_key=abcdefghijklmnopqrstuv")
    assert calls == []
    review = generator.propose(scope, "Create site")
    before = len(calls)
    with pytest.raises(ProjectGenerationError, match="Prior review"):
        generator.repair(scope, replace(review, approval_sha256="bad"), "Create site", "Fix it", selected_paths=["app.js"])
    assert len(calls) == before
    assert list(tmp_path.iterdir()) == []

@pytest.mark.parametrize("path", ["styles.css", "app.js"])
@pytest.mark.parametrize("markup", ["<!DOCTYPE html><html></html>", "  <HTML lang='en'>", "<!-- sample --><body>"])
def test_wrong_asset_type_refused_before_review(tmp_path, fixture_model, path, markup):
    model, _, state = fixture_model
    state["sources"][path] = markup
    with pytest.raises(ProjectGenerationError, match="standalone source"):
        ProjectGenerator(model).propose(NewProject(tmp_path), "Offline task tracker")
    assert not list(tmp_path.iterdir())
