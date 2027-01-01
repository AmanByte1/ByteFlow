from dataclasses import replace
from pathlib import Path
import pytest
from byteflow.project_scaffold import NewProject
from byteflow.workspace_tools import WorkspaceError


def test_web_scaffold_review_approval_and_real_readback(tmp_path):
    root=tmp_path/"site"
    root.mkdir()
    scope=NewProject(root)
    files={"index.html":"<!doctype html><title>Fixture</title><link rel='stylesheet' href='src/style.css'><script src='src/app.js' defer></script>",
           "src/style.css":"body { background: #fff; }",
           "src/app.js":"document.body.dataset.ready = 'yes';"}
    review=scope.propose(files)
    assert list(root.iterdir())==[]
    with pytest.raises(WorkspaceError):
        scope.apply(review,"bad")
    assert list(root.iterdir())==[]
    result=scope.apply(review,review.approval_sha256)
    assert result["verified"] and len(result["files"])==3
    for path,value in files.items():
        assert (root/path).read_bytes()==value.encode()
    with pytest.raises(WorkspaceError):
        scope.apply(review,review.approval_sha256)


def test_android_scaffold_sources_only(tmp_path):
    root=tmp_path/"android"
    root.mkdir()
    scope=NewProject(root)
    files={"settings.gradle":"rootProject.name = 'Fixture'",
           "app/build.gradle":"// fixture placeholder, not a build",
           "app/src/main/AndroidManifest.xml":"<manifest/>",
           "app/src/main/Main.kt":"fun main() = println(\"fixture\")"}
    review=scope.propose(files)
    assert scope.apply(review,review.approval_sha256)["verified"]
    assert not list(root.rglob("*.aab"))  # actual build is a separate approved workflow


@pytest.mark.parametrize("files", [
    {"../evil.py":"x"},
    {"/outside.py":"x"},
    {".git/config":"x"},
    {".env":"x"},
    {"credentials.py":"x"},
    {"secret_key.py":"x"},
    {"folder\\file.py":"x"},
    {"a.py":"a","A.py":"b"},
    {"src/App.py":"a","Src/Other.py":"b"},
    {"a.py":"a","a.py/b.py":"b"},
    {"main.sh":"echo test"},
    {"file.png":"fake binary"},
    {"x.py":"password = 'abcdefghijklmnop'"},
    {f"f{i}.py":"x" for i in range(25)},
])
def test_unsafe_manifest_rejected(tmp_path,files):
    scope=NewProject(tmp_path)
    with pytest.raises(WorkspaceError):
        scope.propose(files)
    assert list(tmp_path.iterdir())==[]


def test_nonempty_or_tampered_project_rejected(tmp_path):
    scope=NewProject(tmp_path)
    review=scope.propose({"main.py":"print('hello')"})
    bad=replace(review.files[0],text="tampered")
    with pytest.raises(WorkspaceError):
        scope.apply(replace(review,files=(bad,)),review.approval_sha256)
    assert list(tmp_path.iterdir())==[]
    (tmp_path/"main.py").write_text("user source")
    with pytest.raises(WorkspaceError):
        scope.apply(review,review.approval_sha256)
    assert (tmp_path/"main.py").read_text()=="user source"


def test_symlink_after_review_refused(tmp_path):
    root=tmp_path/"project"
    root.mkdir()
    outside=tmp_path/"outside"
    outside.mkdir()
    scope=NewProject(root)
    review=scope.propose({"src/app.py":"fixture"})
    try:
        (root/"src").symlink_to(outside,target_is_directory=True)
    except OSError:
        pytest.skip("Symlink unavailable.")
    with pytest.raises(WorkspaceError):
        scope.apply(review,review.approval_sha256)
    assert list(outside.iterdir())==[]
