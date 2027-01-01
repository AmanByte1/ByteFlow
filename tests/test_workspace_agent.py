import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from byteflow.task_agent import TaskStore,TaskError
from byteflow.workspace_tools import Workspace,WorkspaceError
from byteflow.workspace_agent import run_workspace

class TestWorkspaceTools(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)/"project"
        self.root.mkdir()
        (self.root/"README.md").write_text("Release 2.0\nFeature: local automation",encoding="utf-8")
        (self.root/".env").write_text("PRIVATE")
        (self.root/"api_key.txt").write_text("PRIVATE")
        (Path(self.tmp.name)/"outside.txt").write_text("OUTSIDE")
        self.ws=Workspace(self.root,"report.md")
    def tearDown(self):self.tmp.cleanup()
    def test_read_search_and_list(self):
        self.assertIn("Release 2.0",self.ws.read_text("README.md")["text"])
        self.assertEqual(self.ws.search_text("feature")[0]["line"],2)
        self.assertEqual(self.ws.list_files(),[{"path":"README.md","directory":False}])
    def test_path_scope(self):
        for name in ("../outside.txt","/etc/passwd",".env","api_key.txt","a/../README.md"):
            with self.subTest(name=name),self.assertRaises(WorkspaceError):self.ws.read_text(name)
    def test_output_no_overwrite(self):
        with self.assertRaises(WorkspaceError):self.ws.write_draft("another.md","test")
        self.assertTrue(self.ws.write_draft("report.md","approved")["written"])
        with self.assertRaises(WorkspaceError):self.ws.write_draft("report.md","overwrite")
        self.assertEqual((self.root/"report.md").read_text(),"approved")
    def test_symlink_refused(self):
        try:(self.root/"link.txt").symlink_to(Path(self.tmp.name)/"outside.txt")
        except OSError:self.skipTest("Symlink creation unavailable.")
        with self.assertRaises(WorkspaceError):self.ws.read_text("link.txt")
    def test_home_root_denied(self):
        with self.assertRaises(WorkspaceError):Workspace(Path.home(),"report.md")

class TestWorkspaceAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)/"project";self.root.mkdir()
        (self.root/"README.md").write_text("Release 2.0")
        self.db=TaskStore(Path(self.tmp.name)/"tasks.db")
        self.i=self.db.create_workspace("Research release and write report",self.root,"report.md")["id"]
        self.provider=Mock();self.provider.provider="ollama"
        self.approve=Mock(return_value=True)
    async def asyncTearDown(self):self.tmp.cleanup()
    async def test_agent_reads_and_creates_verified_draft(self):
        self.provider.generate.side_effect=[
            '{"action":"list_files","path":"."}',
            '{"action":"read_text","path":"README.md"}',
            '{"action":"write_draft","path":"report.md","text":"Release 2.0; source README.md."}']
        state,_=await run_workspace(self.db,self.i,self.provider,self.approve)
        self.assertEqual(state["status"],"verified");self.assertEqual(state["steps"],3)
        self.assertEqual((self.root/"report.md").read_text(),"Release 2.0; source README.md.")
        self.assertIn("Release 2.0",self.provider.generate.call_args.args[0])
        self.approve.assert_called_once()
    async def test_draft_declined(self):
        self.provider.generate.return_value='{"action":"write_draft","path":"report.md","text":"draft"}'
        self.approve.return_value=False
        state,_=await run_workspace(self.db,self.i,self.provider,self.approve)
        self.assertEqual(state["status"],"paused"); self.assertFalse((self.root/"report.md").exists())
    async def test_remote_blocked(self):
        self.provider.provider="openai"
        with self.assertRaises(TaskError):await run_workspace(self.db,self.i,self.provider,self.approve)
        self.provider.generate.assert_not_called()
    async def test_no_overwrite_previous(self):
        (self.root/"report.md").write_text("Prior output")
        state,_=await run_workspace(self.db,self.i,self.provider,self.approve)
        self.assertEqual(state["status"],"blocked");self.provider.generate.assert_not_called()
    async def test_different_output_rejected(self):
        self.provider.generate.return_value='{"action":"write_draft","path":"README.md","text":"bad"}'
        state,_=await run_workspace(self.db,self.i,self.provider,self.approve)
        self.assertEqual(state["status"],"blocked");self.assertEqual((self.root/"README.md").read_text(),"Release 2.0")

class TestWorkspaceCLI(unittest.TestCase):
    def test_create_and_list(self):
        from click.testing import CliRunner
        from byteflow.cli import cli
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"project";root.mkdir();db=str(Path(d)/"db")
            result=CliRunner().invoke(cli,["workspace","create",str(root),"Research","--output","report.md","--db",db])
            self.assertEqual(result.exit_code,0,result.output)
            self.assertEqual(json.loads(result.output)["kind"],"workspace")
