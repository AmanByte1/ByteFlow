import dataclasses
import hashlib
import os
import sys
import threading
import time
import zipfile

import pytest

from byteflow.project_runner import MAX_LOG, ProjectRunnerError, execute, prepare, _windows_batch_command

pytestmark = pytest.mark.skipif(os.name not in {"posix","nt"}, reason="Unsupported platform")


def python_project(tmp_path, source):
    tests = tmp_path/"tests"
    tests.mkdir()
    (tests/"test_fixture.py").write_text(source)
    return prepare(tmp_path,"python-unittest",5)


def run(recipe, **kw):
    return execute(recipe, approval=recipe.approval, trusted_project=True, **kw)


def test_actual_success_and_failure(tmp_path):
    recipe = python_project(tmp_path,"import unittest\nclass T(unittest.TestCase):\n def test_ok(self): self.assertEqual(1,1)\n")
    result = run(recipe)
    assert result["status"] == "completed" and result["returncode"] == 0
    assert "Ran 1 test" in result["log"]
    (tmp_path/"tests/test_fixture.py").write_text("import unittest\nclass T(unittest.TestCase):\n def test_bad(self): self.fail('fixture failure')\n")
    result = run(recipe)
    assert result["status"] == "failed" and result["returncode"] != 0
    assert "fixture failure" in result["log"]


def test_approval_no_spawn_or_arbitrary_argv(tmp_path):
    recipe = python_project(tmp_path,"raise RuntimeError('should not run')")
    with pytest.raises(ProjectRunnerError): execute(recipe,approval="wrong",trusted_project=True)
    with pytest.raises(ProjectRunnerError): execute(recipe,approval=recipe.approval,trusted_project=False)
    with pytest.raises(ProjectRunnerError): run(dataclasses.replace(recipe,argv=("/bin/sh","-c","echo nope")))
    with pytest.raises(ProjectRunnerError): prepare(tmp_path,"arbitrary-shell")


def test_changed_manifest_requires_review(tmp_path):
    recipe=python_project(tmp_path,"")
    (tmp_path/"pyproject.toml").write_text("[project]\nname='fixture'\n")
    with pytest.raises(ProjectRunnerError,match="changed"):
        run(recipe)


def test_timeout_and_bounded_output(tmp_path):
    recipe=python_project(tmp_path,"import unittest,time\nclass T(unittest.TestCase):\n def test_wait(self):\n  print('x'*150000,flush=True)\n  time.sleep(30)\n")
    recipe=prepare(tmp_path,"python-unittest",1)
    start=time.monotonic()
    result=run(recipe)
    assert result["status"]=="timed_out" and time.monotonic()-start<10
    assert result["log_truncated"] and len(result["log"].encode())<=MAX_LOG


def test_cancel_while_running(tmp_path):
    recipe=python_project(tmp_path,"import unittest,time\nclass T(unittest.TestCase):\n def test_wait(self):time.sleep(30)\n")
    cancel=threading.Event()
    trigger=threading.Timer(.3,cancel.set)
    trigger.start()
    try:
        result=run(recipe,cancel=cancel)
        assert result["status"]=="cancelled" and result["returncode"] != 0
    finally:
        trigger.cancel()


def gradle_fixture(root, source):
    wrapper=root/"gradlew"
    wrapper.write_text(f"#!{sys.executable}\n"+source)
    wrapper.chmod(0o700)
    (root/"gradle/wrapper").mkdir(parents=True)
    (root/"gradle/wrapper/gradle-wrapper.jar").write_bytes(b"fixture")
    (root/"gradle/wrapper/gradle-wrapper.properties").write_text("fixture")
    (root/"settings.gradle").write_text("fixture")
    (root/"app").mkdir()
    (root/"app/build.gradle").write_text("fixture")


@pytest.mark.skipif(os.name != "posix", reason="Synthetic POSIX wrapper fixture only")
def test_gradle_does_not_claim_old_or_missing_artifact(tmp_path):
    gradle_fixture(tmp_path,"print('fixture: no build')\n")
    with pytest.raises(ProjectRunnerError,match="network"): prepare(tmp_path,"android-debug-apk")
    recipe=prepare(tmp_path,"android-debug-apk",network_reviewed=True)
    assert run(recipe)["status"]=="artifact_unverified"
    with pytest.raises(ProjectRunnerError,match="signing"):prepare(tmp_path,"android-release-aab",network_reviewed=True)
    old=tmp_path/"app/build/outputs/apk/debug/app.apk"
    old.parent.mkdir(parents=True)
    with zipfile.ZipFile(old,"w") as z:z.writestr("AndroidManifest.xml","fixture")
    assert run(recipe)["status"]=="artifact_unverified"


@pytest.mark.skipif(os.name != "posix", reason="Synthetic POSIX wrapper fixture only")
def test_gradle_fixture_new_artifact_hash(tmp_path):
    gradle_fixture(tmp_path,"from pathlib import Path\nimport zipfile\np=Path('app/build/outputs/apk/debug/app.apk')\np.parent.mkdir(parents=True,exist_ok=True)\nwith zipfile.ZipFile(p,'w') as z:z.writestr('AndroidManifest.xml','fixture only')\n")
    recipe=prepare(tmp_path,"android-debug-apk",network_reviewed=True)
    result=run(recipe)
    assert result["status"]=="completed" and len(result["artifacts"])==1
    artifact=result["artifacts"][0]
    assert artifact["sha256"]==hashlib.sha256((tmp_path/artifact["path"]).read_bytes()).hexdigest()
    assert artifact["format_markers_present"] is True


def test_no_tests_is_not_verified(tmp_path):
    recipe=python_project(tmp_path,"")
    result=run(recipe)
    assert result["status"] in {"test_unverified","failed"}


@pytest.mark.skipif(os.name != "posix", reason="POSIX process group fixture only")
def test_timeout_cleans_same_group_descendant(tmp_path):
    recipe=python_project(tmp_path, "import unittest,subprocess,sys,time\nclass T(unittest.TestCase):\n def test_wait(self):\n  subprocess.Popen([sys.executable,'-c',\"import time;from pathlib import Path;time.sleep(1.7);Path('descendant_wrote').touch()\"])\n  time.sleep(30)\n")
    recipe=prepare(tmp_path,"python-unittest",1)
    result=run(recipe)
    assert result["status"]=="timed_out"
    time.sleep(1)
    assert not (tmp_path/"descendant_wrote").exists()


def test_windows_batch_quoting_and_rejection():
    cmd = r"C:\Windows\System32\cmd.exe"
    wrapper = r"C:\My Project\gradlew.bat"
    actual = _windows_batch_command((wrapper,"--offline","--no-daemon",":app:assembleDebug"),cmd)
    assert actual == f'"{cmd}" /D /V:OFF /S /C ""{wrapper}" --offline --no-daemon :app:assembleDebug"'
    for bad in (r"C:\My%PATH%\gradlew.bat", r"C:\Bad&Path\gradlew.bat", r"\\host\share\gradlew.bat",r"C:\Bad!Path\gradlew.bat"):
        with pytest.raises(ProjectRunnerError): _windows_batch_command((bad,"--offline"),cmd)
    for arg in ("&whoami","x%PATH%","a b","foo|bar"):
        with pytest.raises(ProjectRunnerError): _windows_batch_command((wrapper,arg),cmd)

def test_same_size_same_timestamp_repair_is_not_stale(tmp_path):
    recipe=python_project(tmp_path,"import unittest\nclass T(unittest.TestCase):\n def test_repair(self): self.assertEqual(1,2)\n")
    source=tmp_path/"tests/test_fixture.py"
    original=source.stat()
    # Seed stale bytecode in the normal cache location (from the old source).
    import py_compile
    py_compile.compile(str(source))
    assert run(recipe)["status"]=="failed"
    source.write_bytes(source.read_bytes().replace(b"1,2",b"1,1"))
    os.utime(source,ns=(original.st_atime_ns,original.st_mtime_ns))
    assert run(recipe)["status"]=="completed"
