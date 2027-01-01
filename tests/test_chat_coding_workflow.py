"""End-to-end local chat planning/journal gates with real fixture execution."""
import json
from pathlib import Path
import tempfile
import unittest
from byteflow.conversation import CompanionRoute,Conversation,ReviewCard
from byteflow.coding_workflow import CodingJournal
from byteflow.providers.automation_model import AutomationModel
from byteflow.task_agent import TaskStore

class TestCodingChatWorkflow(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.folder=Path(self.temp.name)
        self.project=self.folder/"project"
        self.project.mkdir()
        (self.project/"app.py").write_text("VALUE = 1\n")
        tests=self.project/"tests";tests.mkdir()
        (tests/"test_app.py").write_text("import unittest\nfrom app import VALUE\nclass Test(unittest.TestCase):\n    def test_value(self): self.assertEqual(VALUE,2)\n")
        self.model=AutomationModel("ollama","llama3")
        self.model.prepare=lambda:self.model
        self.model.generate=lambda *a,**k:json.dumps({"steps":[{"action":"propose_change","path":"app.py","rationale":"Correct the value"}]})
        self.model.choose=lambda *a:json.dumps({"replacement":"VALUE = 2\n"})
        self.journal=CodingJournal(self.folder/"journal.sqlite3")
        self.route=CompanionRoute(Conversation(self.model),lambda:TaskStore(self.folder/"tasks.db"),journal_factory=lambda:self.journal)
    def tearDown(self):
        self.temp.cleanup()
    def accept(self,card):
        self.assertIsInstance(card,ReviewCard)
        return self.route.handle("approve",review_token=card.token)
    def finish(self):
        self.route._run_thread.join(10)
        self.assertFalse(self.route._run_thread.is_alive())
        return self.route.poll()
    def test_plan_failed_test_repair_edit_build(self):
        card=self.route.handle(f'plan coding in folder "{self.project}" to fix the value',spoken=True)
        self.assertIsInstance(card,ReviewCard)
        self.assertIn("Type",self.route.handle("approve",spoken=True))
        self.assertIn("reading bounded",self.accept(card))
        planned=self.finish()
        self.assertIn("planned",planned)
        task=self.route._workflow.active.task_id
        self.assertEqual(self.journal.get(task)["phase"],"planned")
        build=self.route.handle(f'run python-unittest in "{self.project}"')
        self.assertIn("journal receipt",build)
        self.accept(build)
        failed=self.finish()
        self.assertIn("repair_required",failed)
        self.assertEqual(self.journal.get(task)["phase"],"repair_required")
        repair=self.route.handle("repair coding task")
        self.accept(repair)
        self.assertIn("planned",self.finish())
        self.assertEqual(self.journal.get(task)["repairs"],1)
        draft=self.route.handle(f"/edit {self.project} | app.py | fix value")
        self.accept(draft)
        edit=self.finish()
        self.assertIn("journal receipt",edit)
        self.assertEqual((self.project/"app.py").read_text(),"VALUE = 1\n")
        self.assertIn("edit_verified",self.accept(edit))
        build=self.route.handle(f'run python-unittest in "{self.project}"')
        self.accept(build)
        result=self.finish()
        self.assertIn('"returncode": 0',result)
        self.assertIn("· verified",result)
        self.assertEqual(self.journal.get(task)["phase"],"verified")
        self.assertIn("verified",self.route.handle(f"coding status {task}"))
        events=self.journal.events(task)
        self.assertTrue(any(e["kind"]=="build_not_verified" for e in events))
        self.assertTrue(any(e["kind"]=="edit_matched" for e in events))
    def test_scaffold_records_manual_plan_and_verified_manifest(self):
        folder=self.folder/"new";folder.mkdir()
        card=self.route.handle(f"/scaffold {folder} | "+json.dumps({"index.html":"<p>Example</p>"}))
        self.assertIn("edit_verified",self.accept(card))
        self.assertEqual(self.journal.get(self.route._workflow.active.task_id)["phase"],"edit_verified")
        self.assertEqual((folder/"index.html").read_text(),"<p>Example</p>")

class TestSnapshotApproval(unittest.TestCase):
    def test_snapshot_replacement_requires_fresh_review(self):
        import sqlite3
        from contextlib import closing
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "inventory.sqlite"
            def populate(target, name):
                with closing(sqlite3.connect(target)) as db, db:
                    db.execute("CREATE TABLE products(name TEXT)")
                    db.execute("INSERT INTO products VALUES (?)", (name,))
            populate(path, "pear")
            route = CompanionRoute(Conversation(AutomationModel("ollama", "llama3")),
                                   lambda: TaskStore(Path(folder) / "tasks.db"))
            request = '/db-select ' + str(path) + ' | {"table":"products","columns":["name"]}'
            def approve(card):
                route.handle("approve", review_token=card.token)
                route._run_thread.join(5)
                self.assertFalse(route._run_thread.is_alive())
                return str(route.poll())
            before = path.read_bytes()
            self.assertIn("pear", approve(route.handle(request)))
            self.assertEqual(before, path.read_bytes())
            pending = route.handle(request)
            replacement = path.with_name("other.sqlite")
            populate(replacement, "plum")
            replacement.replace(path)
            self.assertIn("refused", approve(pending))
            self.assertIn("plum", approve(route.handle(request)))
