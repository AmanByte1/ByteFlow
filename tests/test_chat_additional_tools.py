"""Single-chat gates for staged generation, local website QA, SQLite snapshot."""
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from byteflow.conversation import CompanionRoute,Conversation,ReviewCard
from byteflow.coding_workflow import CodingJournal
from byteflow.providers.automation_model import AutomationModel
from byteflow.task_agent import TaskStore

class TestAdditionalChatTools(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.model=AutomationModel("ollama","llama3")
        self.model.prepare=lambda:self.model
        self.route=CompanionRoute(Conversation(self.model),lambda:TaskStore(self.root/"tasks"),journal_factory=lambda:CodingJournal(self.root/"journal"))
    def tearDown(self):
        self.temp.cleanup()
    def approve(self,card):
        self.assertIsInstance(card,ReviewCard)
        return self.route.handle("approve",review_token=card.token)
    def finish(self):
        self.route._run_thread.join(10)
        self.assertFalse(self.route._run_thread.is_alive())
        return self.route.poll()
    def test_generate_website_staged_exact_approval(self):
        folder=self.root/"website";folder.mkdir()
        calls=[]
        def request(path,payload):
            context=json.loads(payload["messages"][1]["content"])
            name=context["target_path"]
            calls.append(name)
            contents={"index.html":"<!doctype html><p>Example</p>","styles.css":"p { color: black; }","app.js":"const ready = true;"}
            return {"done":True,"done_reason":"stop","message":{"content":json.dumps({"content":contents[name]})}}
        self.model._request=request
        card=self.route.handle(f'generate website in folder "{folder}" for offline simple page',spoken=True)
        self.assertIsInstance(card,ReviewCard)
        self.assertFalse(calls)
        self.approve(card)
        proposal=self.finish()
        self.assertIsInstance(proposal,ReviewCard)
        self.assertEqual(calls,["index.html","styles.css","app.js"])
        self.assertEqual(list(folder.iterdir()),[])
        self.assertIn("edit_verified",self.approve(proposal))
        self.assertEqual((folder/"index.html").read_text(),"<!doctype html><p>Example</p>")
    def test_db_read_only_actual_sqlite_no_model(self):
        path=self.root/"inventory.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE products (name TEXT, price INTEGER)")
            db.execute("INSERT INTO products VALUES ('Pencil',3)")
        before=path.read_bytes()
        card=self.route.handle(f"/db-schema {path}")
        self.approve(card)
        self.assertIn("products",self.finish())
        card=self.route.handle(f"/db-select {path} | "+json.dumps({"table":"products","columns":["name","price"],"equals":{"price":3},"limit":5}))
        self.approve(card)
        self.assertIn("Pencil",self.finish())
        self.assertEqual(path.read_bytes(),before)
        self.assertFalse(Path(str(path)+"-wal").exists())
    def test_website_qa_reviewed_exact_scope(self):
        folder=self.root/"evidence";folder.mkdir()
        card=self.route.handle(f"/website-qa http://127.0.0.1:8080/ | {folder} | "+json.dumps({"#title":"Example"}))
        with patch("byteflow.website_qa.run_website_qa",return_value={"ok":False,"viewports":[],"scope":"fixture adapter"}) as mocked:
            self.assertIn("exact",self.route.handle("approve").lower())
            mocked.assert_not_called()
            self.approve(card)
            self.assertIn('"ok": false',self.finish())
            self.assertEqual(mocked.call_count,1)
