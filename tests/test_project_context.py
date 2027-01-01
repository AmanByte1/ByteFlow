import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from byteflow.project_context import (
    ProjectContextError, build_repository_map, plan_project, MAX_MAP_CHARS,
    MAX_SELECTED_FILES, MAX_ENTRIES,
)
from byteflow.providers.automation_model import AutomationModel, AutomationModelError


class Reply:
    def __init__(self, obj):
        self.raw = json.dumps(obj).encode()
    def read(self, n):
        return self.raw[:n]
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass


class Fixture:
    def __init__(self, content, installed=True):
        self.content = content
        self.installed = installed
        self.calls = []
    def __call__(self, request, timeout):
        self.calls.append(request)
        if request.full_url.endswith("/api/tags"):
            return Reply({"models": [{"name":"fixture:latest","digest":"abc","size":20}] if self.installed else []})
        return Reply({"message": {"content": self.content}})


class TestProjectContext(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "app"
        self.root.mkdir()
        self.write("src/core.py", '''
def MovieSearch(query="TOP_SECRET_LITERAL"):
    """PRIVATE_DOCSTRING"""
    return "PRIVATE_BODY"
class Catalog:
    def SearchMovies(self): pass
    def password_getter(self): pass
''')
        self.write("src/other.js", "const private = 'JS_SECRET';")
        self.write("package.json", '{"key": "MANIFEST_SECRET"}')
        self.write("README.md", "README_SECRET")
        self.write(".env", "ENV_SECRET")
        self.write(".git/config", "GIT_SECRET")
        self.write("config/inside.py", "def hidden(): pass")
        self.write("credentials.py", "def hidden(): pass")
        self.write("node_modules/pkg/dependency.js", "foo")
        self.write("src/broken.py", "def !!!")
        self.write("src/large.py", "#" * 100_000)
        self.write("src/invalid.py", "\x00")

    def write(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def fixture_model(self, content, installed=True):
        fixture = Fixture(content, installed)
        with patch.dict(os.environ, {"OLLAMA_HOST":"127.0.0.1:11434"}, clear=True):
            brain = AutomationModel("ollama", "fixture", transport=fixture)
        return brain, fixture

    def good(self, path="src/core.py"):
        return json.dumps({"steps": [{"action":"inspect","path":path,"rationale":"Review declarations"}]})

    def test_map_only_metadata(self):
        repo = build_repository_map(self.root, "Movie search")
        self.assertEqual(repo.files[0].path, "src/core.py")
        raw = json.dumps(repo.prompt_data())
        self.assertIn("function MovieSearch", raw)
        self.assertIn("method Catalog.SearchMovies", raw)
        self.assertIn("package.json", raw)
        self.assertIn("src/other.js", raw)
        for forbidden in ("TOP_SECRET_LITERAL", "PRIVATE_DOCSTRING", "PRIVATE_BODY", "JS_SECRET",
                          "MANIFEST_SECRET", "README_SECRET", "ENV_SECRET", ".git", "credentials.py",
                          "node_modules", "config/inside.py", "password_getter", str(self.root)):
            self.assertNotIn(forbidden, raw)

    def test_deterministic_and_bounded(self):
        for idx in range(55):
            self.write(f"src/t{idx:03}.py", "def interesting(): pass")
        first = build_repository_map(self.root, "Movie search")
        self.assertEqual(first, build_repository_map(self.root, "Movie search"))
        self.assertLessEqual(len(first.files), MAX_SELECTED_FILES)
        self.assertLessEqual(len(json.dumps(first.prompt_data(), ensure_ascii=True)), MAX_MAP_CHARS)
        self.assertLessEqual(first.scanned_entries, MAX_ENTRIES)
        self.assertTrue(first.truncated)

    def test_oversized_directory_not_sampled_randomly(self):
        for idx in range(201):
            self.write(f"huge/{idx:03}.py", "def secret(): pass")
        repo = build_repository_map(self.root, "search")
        self.assertTrue(repo.truncated)
        self.assertFalse(any(item.path.startswith("huge/") for item in repo.files))

    def test_symlink_escape_and_hardlink(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "danger.py").write_text("def ForbiddenOutside(): pass")
        try:
            (self.root / "link.py").symlink_to(outside / "danger.py")
            (self.root / "linkdir").symlink_to(outside, target_is_directory=True)
            os.link(outside / "danger.py", self.root / "hard.py")
        except OSError:
            self.skipTest("Filesystem does not support links")
        raw = json.dumps(build_repository_map(self.root, "search").prompt_data())
        self.assertNotIn("link.py", raw)
        self.assertNotIn("linkdir", raw)
        self.assertNotIn("hard.py", raw)
        self.assertNotIn("ForbiddenOutside", raw)
        with self.assertRaises(ProjectContextError):
            build_repository_map(self.root / "linkdir", "search")

    def test_reject_home_or_disk(self):
        for path in (Path.home(), Path.cwd().anchor):
            with self.assertRaises(ProjectContextError):
                build_repository_map(path, "test")

    def test_plan_local_with_schema(self):
        brain, fixture = self.fixture_model(self.good())
        plan = plan_project(self.root, "Movie search", brain, approved_capabilities=("inspect",))
        self.assertEqual(plan.steps[0].path, "src/core.py")
        self.assertEqual(plan.status, "proposal_only")
        self.assertFalse(plan.can_execute(plan.steps[0]))
        self.assertEqual(plan.approved_capabilities, ("inspect",))
        self.assertEqual(len(fixture.calls), 2)
        payload = json.loads(fixture.calls[1].data)
        self.assertIn("src/core.py", payload["format"]["properties"]["steps"]["items"]["properties"]["path"]["enum"])
        self.assertNotIn("TOP_SECRET_LITERAL", payload["messages"][0]["content"])
        self.assertNotIn(str(self.root), payload["messages"][0]["content"])

    def test_not_installed(self):
        brain, fixture = self.fixture_model(self.good(), installed=False)
        with self.assertRaises(AutomationModelError):
            plan_project(self.root, "test", brain)
        self.assertEqual(len(fixture.calls), 1)

    def test_model_cannot_grant_permissions(self):
        bad = {"steps":[{"action":"inspect","path":"src/core.py","rationale":"Read"}], "approved_capabilities":["inspect"]}
        brain, _ = self.fixture_model(json.dumps(bad))
        with self.assertRaises(ProjectContextError):
            plan_project(self.root, "test", brain)
        brain, _ = self.fixture_model(self.good())
        with self.assertRaises(ProjectContextError):
            plan_project(self.root, "test", brain, approved_capabilities=("shell",))

    def test_unobserved_path_and_traversal(self):
        for path in ("notseen.py", "../outside.py", "/etc/passwd", ".env", "C:\\secret"):
            brain, _ = self.fixture_model(self.good(path))
            with self.assertRaises(ProjectContextError):
                plan_project(self.root, "test", brain)

    def test_arbitrary_action_and_field_rejected(self):
        for action in ("execute", "write", "delete", "shell"):
            bad = {"steps":[{"action":action,"path":"src/core.py","rationale":"Run"}]}
            brain, _ = self.fixture_model(json.dumps(bad))
            with self.assertRaises(ProjectContextError):
                plan_project(self.root, "test", brain)
        brain, _ = self.fixture_model('{"steps":[],"steps":[{"action":"inspect","path":"src/core.py","rationale":"Read"}]}')
        with self.assertRaises(ProjectContextError):
            plan_project(self.root, "test", brain)

    def test_remote_rejected(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY":"fixture"}, clear=True):
            brain = AutomationModel("openai", "model", allow_remote=True, transport=Fixture(self.good()))
        with self.assertRaises(ProjectContextError):
            plan_project(self.root, "test", brain)
        brain, fixture = self.fixture_model(self.good())
        brain.base = "https://example.com"
        with self.assertRaises(AutomationModelError):
            plan_project(self.root, "test", brain)
        self.assertFalse(fixture.calls)

    def test_non_executable_even_with_grants(self):
        raw = json.dumps({"steps":[{"action":"propose_change","path":"src/core.py","rationale":"Review possible change"}]})
        brain, _ = self.fixture_model(raw)
        before = (self.root / "src/core.py").read_bytes()
        plan = plan_project(self.root, "test", brain, approved_capabilities=("propose_change",))
        self.assertFalse(plan.can_execute(plan.steps[0]))
        self.assertEqual((self.root / "src/core.py").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()


def test_regular_file_included_and_hardlinks_excluded(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "normal.py").write_text("def normal(): pass")
    original = tmp_path / "outside.py"
    original.write_text("def outside(): pass")
    try:
        os.link(original, root / "alias.py")
    except OSError:
        raise unittest.SkipTest("Hard links unavailable")
    paths = [item.path for item in build_repository_map(root, "normal").files]
    assert paths == ["normal.py"]
