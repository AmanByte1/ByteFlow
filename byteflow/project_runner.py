"""Explicitly reviewed, local project recipes. Not an operating-system sandbox."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from threading import Event, Lock, Thread

MAX_LOG = 65536
MAX_ARTIFACTS = 100
MAX_SCAN = 2000
MAX_ARTIFACT_BYTES = 512 * 1024 * 1024
MAX_TIMEOUT = 1800


class ProjectRunnerError(ValueError):
    pass


@dataclasses.dataclass(frozen=True)
class Recipe:
    root: str
    name: str
    argv: tuple[str, ...]
    timeout_seconds: int
    markers: tuple[tuple[str, str], ...]
    release_signing_reviewed: bool = False
    network_reviewed: bool = False
    artifact_dir: str = ""
    extension: str = ""
    platform: str = ""
    windows_cmdline: str = ""
    windows_cmd_executable: str = ""
    windows_taskkill: str = ""

    @property
    def approval(self) -> str:
        """Exact receipt for this project and recipe; not an authorization token server."""
        data = json.dumps(dataclasses.asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(data.encode()).hexdigest()


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _marker(root: Path, name: str) -> tuple[str, str]:
    p = root / name
    if not p.is_file() or p.is_symlink() or p.resolve() != p or p.stat().st_size > 8 * 1024 * 1024:
        raise ProjectRunnerError(f"Required local project file is missing or unsafe: {name}")
    return name, _digest(p)


def _environment() -> dict:
    # Do not blindly pass API keys, tokens, proxy or user-configured Python injection.
    allowed = {"PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR",
               "JAVA_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT", "GRADLE_USER_HOME",
               "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATHEXT"}
    env = {k: v for k, v in os.environ.items() if k in allowed}
    env["CI"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _windows_safe_path(value: str) -> None:
    # Batch/cmd expansion is intentionally restricted to ordinary absolute local drive paths.
    if not re.fullmatch(r"[A-Za-z]:\\[^%!?&|<>^()\"\r\n*]*", value):
        raise ProjectRunnerError("Windows batch recipe needs an ordinary local path without shell metacharacters.")


def _windows_batch_command(argv: tuple[str, ...], cmd: str) -> str:
    _windows_safe_path(argv[0])
    _windows_safe_path(cmd)
    if not argv[0].lower().endswith((".bat", ".cmd")):
        raise ProjectRunnerError("Expected a fixed Windows batch wrapper.")
    # Arguments come only from known recipes; reject any expansion or quoting characters.
    if any(not re.fullmatch(r"[A-Za-z0-9:_-]+", arg) for arg in argv[1:]):
        raise ProjectRunnerError("Unsafe Windows batch argument.")
    # /S removes outer quotes after /C; inner executable quotes preserve spaces.
    return f'"{cmd}" /D /V:OFF /S /C ""{argv[0]}" {" ".join(argv[1:])}"'


def _windows_system_tool(name: str) -> str:
    root = Path(os.environ.get("SYSTEMROOT", "C:\\Windows"))
    target = (root/"System32"/name).resolve()
    if not target.is_file():
        raise ProjectRunnerError(f"Required Windows system tool unavailable: {name}")
    _windows_safe_path(str(target))
    return str(target)


def prepare(root, name: str, timeout_seconds: int = 300, *,
            release_signing_reviewed: bool = False, network_reviewed: bool = False) -> Recipe:
    """Prepare fixed argv, no execution; operator must review exact receipt separately."""
    if os.name not in {"posix", "nt"}:
        raise ProjectRunnerError("Unsupported platform.")
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= MAX_TIMEOUT:
        raise ProjectRunnerError(f"Timeout must be 1–{MAX_TIMEOUT} seconds.")
    if type(release_signing_reviewed) is not bool or type(network_reviewed) is not bool:
        raise ProjectRunnerError("Review flags must be true/false.")
    root = Path(root).expanduser().resolve()
    if not root.is_dir() or root in {Path(root.anchor), Path.home().resolve()}:
        raise ProjectRunnerError("Select a specific trusted project directory.")
    if os.name == "nt":
        _windows_safe_path(str(root))
    artifact_dir = extension = ""
    if name == "python-unittest":
        if not (root / "tests").is_dir() or (root / "tests").is_symlink():
            raise ProjectRunnerError("Python project must contain a local tests directory.")
        # A test directory is a scoped selection, not executable trust verification.
        argv = (str(Path(sys.executable).resolve()), "-m", "unittest", "discover", "-s", "tests")
        markers = tuple(_marker(root, p) for p in ("pyproject.toml", "setup.cfg", "requirements.txt")
                        if (root / p).exists())
    elif name in {"npm-test", "npm-build"}:
        markers = (_marker(root, "package.json"),)
        data = json.loads((root / "package.json").read_text(encoding="utf-8"))
        action = name.split("-")[1]
        if not isinstance(data, dict) or not isinstance(data.get("scripts"), dict) or not isinstance(data["scripts"].get(action), str):
            raise ProjectRunnerError(f"package.json does not declare a {action} script.")
        # The explicit script may still execute arbitrary project code (including network).
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if not npm:
            raise ProjectRunnerError("npm is unavailable; no dependency installation attempted.")
        if not (root / "node_modules").is_dir():
            raise ProjectRunnerError("node_modules is missing; dependency installation requires separate review.")
        argv = (str(Path(npm).resolve()), "--offline", "--ignore-scripts", "run", action)
        markers += tuple(_marker(root, p) for p in ("package-lock.json", "npm-shrinkwrap.json")
                         if (root / p).exists())
    elif name in {"android-debug-apk", "android-release-aab"}:
        # Wrapper bootstrap can download Gradle despite --offline; explicitly review potential network scope.
        if not network_reviewed:
            raise ProjectRunnerError("Gradle wrapper bootstrap may access the network; separate explicit network review required.")
        if name == "android-release-aab" and not release_signing_reviewed:
            raise ProjectRunnerError("Release Gradle task may use configured signing keys; separate explicit signing review required.")
        wrapper_name = "gradlew.bat" if os.name == "nt" else "gradlew"
        marker_names = (wrapper_name, "gradle/wrapper/gradle-wrapper.properties", "gradle/wrapper/gradle-wrapper.jar")
        markers = tuple(_marker(root, p) for p in marker_names)
        for names in (("settings.gradle", "settings.gradle.kts"), ("app/build.gradle", "app/build.gradle.kts")):
            selected = next((p for p in names if (root/p).is_file()), None)
            if not selected:
                raise ProjectRunnerError("Expected a Gradle project with an app module.")
            markers += (_marker(root, selected),)
        if os.name == "posix" and not os.access(root/wrapper_name, os.X_OK):
            raise ProjectRunnerError("Gradle wrapper is not executable; no permissions changed.")
        task = ":app:assembleDebug" if name == "android-debug-apk" else ":app:bundleRelease"
        argv = (str(root/wrapper_name), "--offline", "--no-daemon", task)
        artifact_dir = "app/build/outputs/apk" if name == "android-debug-apk" else "app/build/outputs/bundle"
        extension = ".apk" if name == "android-debug-apk" else ".aab"
    else:
        raise ProjectRunnerError("Unknown recipe; free-form shell commands are not accepted.")
    cmdline = cmd = taskkill = ""
    if os.name == "nt":
        taskkill = _windows_system_tool("taskkill.exe")
        if argv[0].lower().endswith((".cmd", ".bat")):
            cmd = _windows_system_tool("cmd.exe")
            cmdline = _windows_batch_command(argv, cmd)
    return Recipe(str(root), name, argv, timeout_seconds, markers, release_signing_reviewed,
                  network_reviewed, artifact_dir, extension, os.name, cmdline, cmd, taskkill)


def _artifact_snapshot(recipe: Recipe) -> dict:
    """Only visit declared output directory; never follow link paths or hash unbounded files."""
    if not recipe.artifact_dir:
        return {}
    root = Path(recipe.root)
    base = root / recipe.artifact_dir
    if not base.exists():
        return {}
    if base.resolve() != base or not base.is_dir():
        raise ProjectRunnerError("Artifact directory is unsafe.")
    result = {}
    scanned = 0
    for folder, dirs, files in os.walk(base, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(folder)/d).is_symlink()]
        scanned += len(files) + len(dirs)
        if scanned > MAX_SCAN:
            raise ProjectRunnerError("Artifact directory exceeds scan budget.")
        for name in files:
            p = Path(folder)/name
            if p.suffix.lower() != recipe.extension or p.is_symlink():
                continue
            before = p.stat()
            if p.resolve() != p or not stat.S_ISREG(before.st_mode) or before.st_size > MAX_ARTIFACT_BYTES:
                continue
            if len(result) >= MAX_ARTIFACTS:
                raise ProjectRunnerError("Artifact count exceeds verification budget.")
            # Hash claims bytes only, not archive authenticity/signature.
            digest = _digest(p)
            after = p.stat()
            stamp = (before.st_ino, before.st_size, before.st_mtime_ns)
            if stamp != (after.st_ino, after.st_size, after.st_mtime_ns):
                raise ProjectRunnerError("Artifact changed while reading; retry verification later.")
            valid = False
            if zipfile.is_zipfile(p):
                with zipfile.ZipFile(p) as z:
                    names = set(z.namelist())
                    required = {"AndroidManifest.xml"} if recipe.extension == ".apk" else {"BundleConfig.pb", "base/manifest/AndroidManifest.xml"}
                    valid = required.issubset(names)
            result[str(p.relative_to(root))] = (stamp, digest, valid)
    return result


def _kill_group(proc: subprocess.Popen):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    # Give direct child chance to exit, then kill remaining group members.
    try:
        proc.wait(timeout=.5)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _windows_run(recipe: Recipe, cancel: Event | None, started: float, environment):
    """Windows candidate: fixed taskkill only for our live direct child PID.

    taskkill is a fallback, not a Windows Job Object; detached processes and
    a tree whose parent has already exited are not certified clean.
    """
    taskkill = recipe.windows_taskkill
    argv = recipe.argv
    launch = {}
    if recipe.windows_cmdline:
        launch["executable"] = recipe.windows_cmd_executable
        argv = recipe.windows_cmdline
    proc = subprocess.Popen(argv, cwd=recipe.root, env=environment, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=False,
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, **launch)
    assert proc.stdout is not None
    lock = Lock()
    log = bytearray()
    truncated = False
    reader_error = False
    def drain():
        nonlocal truncated, reader_error
        try:
            while chunk := proc.stdout.read(8192):
                with lock:
                    log.extend(chunk)
                    if len(log) > MAX_LOG:
                        truncated = True
                        del log[:-MAX_LOG]
        except OSError:
            reader_error = True
        finally:
            proc.stdout.close()
    reader = Thread(target=drain, daemon=True)
    reader.start()
    reason = None
    cleanup_observed = False
    def terminate_tree():
        # Never use broad image names or kill paths: only the still-live Popen PID.
        if proc.poll() is not None:
            return False
        try:
            killed = subprocess.run([taskkill, "/PID", str(proc.pid), "/T", "/F"],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    shell=False, timeout=5, env=_environment())
            successful = killed.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            successful = False
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=2)
        return successful

    try:
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                reason = "cancelled"
                break
            if time.monotonic() - started >= recipe.timeout_seconds:
                reason = "timed_out"
                break
            time.sleep(.05)
        if reason:
            cleanup_observed = terminate_tree()
        else:
            # The direct child exited normally; closed stdout is our bounded observation,
            # not evidence that no detached or silent descendants survived.
            cleanup_observed = True
        rc = proc.wait(timeout=2)
    except BaseException:
        terminate_tree()
        raise
    reader.join(timeout=.75)
    if reader.is_alive() or reader_error:
        cleanup_observed = False
    if not cleanup_observed and reason is None:
        reason = "cleanup_unverified"
    with lock:
        return rc, reason, bytes(log), truncated, cleanup_observed


def execute(recipe: Recipe, *, approval: str, trusted_project: bool, cancel: Event | None = None) -> dict:
    """Run one fixed, reviewed recipe; no retries or new scope without caller review."""
    if trusted_project is not True or approval != recipe.approval:
        raise ProjectRunnerError("Explicit trusted-project and exact recipe approval required.")
    current = prepare(recipe.root, recipe.name, recipe.timeout_seconds,
                      release_signing_reviewed=recipe.release_signing_reviewed, network_reviewed=recipe.network_reviewed)
    if current != recipe:
        raise ProjectRunnerError("Recipe or project configuration changed since review; prepare again.")
    if cancel is not None and cancel.is_set():
        return {"status":"cancelled","returncode":None,"log":"","log_truncated":False,"artifacts":[]}
    environment = _environment()
    if recipe.name == "python-unittest":
        # Avoid stale timestamp-based .pyc after equal-size edits in a fast repair loop.
        # Do not delete or overwrite the user's existing project caches.
        with tempfile.TemporaryDirectory(prefix="byteflow-pycache-") as fresh:
            environment["PYTHONPYCACHEPREFIX"] = fresh
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            return _execute_reviewed(recipe, cancel, environment)
    return _execute_reviewed(recipe, cancel, environment)


def _execute_reviewed(recipe, cancel, environment):
    before = _artifact_snapshot(recipe)
    started_ns = time.time_ns()
    started = time.monotonic()
    if recipe.platform == "nt":
        rc, reason, log, truncated, cleanup_observed = _windows_run(recipe, cancel, started, environment)
    else:
        cleanup_observed = True
        log = bytearray()
        truncated = False
        reason = None
        proc = subprocess.Popen(recipe.argv, cwd=recipe.root, env=environment, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=False, start_new_session=True)
        assert proc.stdout is not None
        selector = selectors.DefaultSelector()
        selector.register(proc.stdout, selectors.EVENT_READ)
        try:
            while selector.get_map() or proc.poll() is None:
                if cancel is not None and cancel.is_set():
                    reason = "cancelled"
                    break
                if time.monotonic() - started >= recipe.timeout_seconds:
                    reason = "timed_out"
                    break
                for key, _ in selector.select(.1):
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                    else:
                        log.extend(chunk)
                        if len(log)>MAX_LOG:
                            truncated = True
                            del log[:-MAX_LOG]
            if reason:
                _kill_group(proc)
            rc = proc.wait(timeout=2)
        except BaseException:
            _kill_group(proc)
            proc.wait(timeout=2)
            raise
        finally:
            selector.close()
            proc.stdout.close()
            # Also clean up any descendants left behind by a nominally finished command.
            _kill_group(proc)
    status = reason or ("completed" if rc == 0 else "failed")
    artifacts = []
    output = log.decode("utf-8","replace")
    if status == "completed" and recipe.name == "python-unittest":
        matches = re.findall(r"^Ran (\d+) tests? in ", output, re.MULTILINE)
        if not matches or int(matches[-1]) == 0:
            status = "test_unverified"
    if status == "completed" and recipe.artifact_dir:
        try:
            for path, (stamp, digest, valid) in _artifact_snapshot(recipe).items():
                if valid and stamp[2] >= started_ns and (path not in before or before[path] != (stamp, digest, valid)):
                    artifacts.append({"path":path,"bytes":stamp[1],"sha256":digest,"format_markers_present":True})
        except (OSError, ValueError, zipfile.BadZipFile):
            artifacts = []
            status = "artifact_verification_failed"
        if status == "completed" and not artifacts:
            status = "artifact_unverified"
    return {"status":status,"returncode":rc,"duration_seconds":round(time.monotonic()-started,3),
            "log":output,"log_truncated":truncated,"artifacts":artifacts,
            "cleanup_observed":cleanup_observed, "platform":recipe.platform,
            "cleanup_scope":"Windows direct-child exit / taskkill observation only" if recipe.platform=="nt" else "POSIX process group only"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--recipe", required=True)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--review-network", action="store_true")
    parser.add_argument("--review-release-signing", action="store_true")
    opts=parser.parse_args()
    try:
        recipe=prepare(opts.project,opts.recipe,opts.timeout,release_signing_reviewed=opts.review_release_signing,network_reviewed=opts.review_network)
        print(json.dumps(dataclasses.asdict(recipe),indent=2))
        print("Trusted project code may access or modify files, use credentials on disk, and access the network. No OS isolation.")
        if input("Type TRUST PROJECT to accept arbitrary project code execution: ")!="TRUST PROJECT":
            raise ProjectRunnerError("Project not approved.")
        if input(f"Type this exact recipe hash to run: {recipe.approval}\n> ")!=recipe.approval:
            raise ProjectRunnerError("Recipe not approved.")
        result=execute(recipe,approval=recipe.approval,trusted_project=True)
        print(json.dumps(result,indent=2))
        return 0 if result["status"]=="completed" else 1
    except (ProjectRunnerError,OSError,ValueError,KeyboardInterrupt) as e:
        print(f"Not completed: {e}",file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
