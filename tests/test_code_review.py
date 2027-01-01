from dataclasses import replace
from pathlib import Path
import os

import pytest

from byteflow.code_review import CodeProject, digest, MAX_BYTES
from byteflow.workspace_tools import WorkspaceError


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "app.py").write_bytes(b"def add(a, b):\r\n    return a - b\r\n")
    return root, CodeProject(root)


def test_review_and_apply_actual_file(project):
    root, scope = project
    original = (root/"app.py").read_bytes()
    after = "def add(a, b):\r\n    return a + b\r\n"
    assert scope.read_source("app.py")["sha256"] == digest(original)
    review = scope.propose("app.py", after)
    assert (root/"app.py").read_bytes() == original
    assert "-    return a - b" in review.diff and "+    return a + b" in review.diff
    with pytest.raises(WorkspaceError):
        scope.apply(review, "wrong approval")
    assert (root/"app.py").read_bytes() == original
    result = scope.apply(review, review.approval_sha256)
    assert result["verified"] and result["sha256"] == digest(after.encode())
    assert (root/"app.py").read_bytes() == after.encode()
    assert list(root.glob("byteflow-edit-*")) == []
    with pytest.raises(WorkspaceError):
        scope.apply(review, review.approval_sha256)


def test_tampered_or_stale_review_rejected(project):
    root, scope = project
    review = scope.propose("app.py", "return 1\n")
    with pytest.raises(WorkspaceError):
        scope.apply(replace(review, after="return 2\n"), review.approval_sha256)
    (root/"app.py").write_text("user edit")
    with pytest.raises(WorkspaceError):
        scope.apply(review, review.approval_sha256)
    assert (root/"app.py").read_text() == "user edit"


@pytest.mark.parametrize("relative", ["../outside.py", "/app.py", "a/../app.py", ".git/config",
                                      ".env", "secret.py", "credentials.py", "app.py:ads",
                                      "CON.py", "folder//app.py","./app.py","app.py ",
                                      "a\\app.py", "node_modules/lib.py"])
def test_invalid_paths_rejected(project, relative):
    _, scope = project
    with pytest.raises(WorkspaceError):
        scope.read_source(relative)


def test_links_and_protected_content(project, tmp_path):
    root, scope = project
    outside = tmp_path/"outside.py"
    outside.write_text("outside")
    try:
        (root/"alias.py").symlink_to(outside)
        (root/"aliasdir").symlink_to(tmp_path, target_is_directory=True)
        os.link(outside, root/"hardlink.py")
    except OSError:
        pytest.skip("Links unavailable.")
    for relative in ["alias.py","aliasdir/outside.py","hardlink.py"]:
        with pytest.raises(WorkspaceError):
            scope.read_source(relative)
    assert outside.read_text() == "outside"
    (root/"config.py").write_text('api_key = "aaaaaaaaaaaaaaaaaaa"')
    with pytest.raises(WorkspaceError):
        scope.read_source("config.py")
    with pytest.raises(WorkspaceError):
        scope.propose("app.py",'password = "aaaaaaaaaaaaa"')


def test_bounded_utf8_and_missing_file(project):
    root, scope = project
    for name, content in [("big.py", b"x"*(MAX_BYTES+1)),("bad.py",b"\xff"),("binary.py",b"\0")]:
        (root/name).write_bytes(content)
        with pytest.raises(WorkspaceError):
            scope.read_source(name)
    with pytest.raises(WorkspaceError):
        scope.propose("new.py", "print(1)")
    with pytest.raises(WorkspaceError):
        scope.propose("app.py", "x"*(MAX_BYTES+1))


def test_parent_replaced_between_review_and_apply(project,tmp_path):
    root, scope = project
    sub = root/"sub"
    sub.mkdir()
    (sub/"app.py").write_text("before")
    review = scope.propose("sub/app.py","after")
    sub.rename(root/"previous")
    sub.mkdir()
    (sub/"app.py").write_text("before")
    with pytest.raises(WorkspaceError):
        scope.apply(review, review.approval_sha256)
    assert (sub/"app.py").read_text() == "before"


def test_different_project_approval_rejected(project,tmp_path):
    root, scope = project
    another = tmp_path/"another"
    another.mkdir()
    (another/"app.py").write_bytes((root/"app.py").read_bytes())
    review = scope.propose("app.py","changed")
    with pytest.raises(WorkspaceError):
        CodeProject(another).apply(review,review.approval_sha256)


def test_model_proposes_only_no_write_and_rejects_remote(project):
    from unittest.mock import patch
    from byteflow.code_review import propose_from_local_model
    from byteflow.providers.automation_model import AutomationModel
    root, scope = project
    original = (root/"app.py").read_bytes()
    model = AutomationModel("ollama","fixture")
    with patch.object(model,"prepare",return_value=model), patch.object(
        model,"choose",return_value='{"replacement":"return a + b\\n"}'
    ) as choose:
        result = propose_from_local_model(scope,"app.py","Fix add",model)
        assert result.after == "return a + b\n"
        assert (root/"app.py").read_bytes() == original
        assert "def add" in choose.call_args.args[0]
    model.provider = "openai"
    with pytest.raises(WorkspaceError):
        propose_from_local_model(scope,"app.py","Fix",model)


def test_model_stale_file_refused(project):
    from unittest.mock import patch
    from byteflow.code_review import propose_from_local_model
    from byteflow.providers.automation_model import AutomationModel
    root, scope = project
    model = AutomationModel("ollama","fixture")
    def edit(*args):
        (root/"app.py").write_text("new user change")
        return '{"replacement":"old data"}'
    with patch.object(model,"prepare",return_value=model), patch.object(model,"choose",side_effect=edit):
        with pytest.raises(WorkspaceError):
            propose_from_local_model(scope,"app.py","Fix",model)
    assert (root/"app.py").read_text() == "new user change"
