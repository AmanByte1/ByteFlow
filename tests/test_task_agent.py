import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,AsyncMock

from byteflow.task_agent import TaskStore,TaskError,run_task,readonly_action
from byteflow.browser_control import BrowserSession,BrowserControlError

URL="https://example.test/"
def snapshot(text="Start",revision=1,controls=None,url=URL):
    return {"url":url,"title":"Test","text":text,"revision":revision,"controls":controls or []}

def link(url="https://example.test/docs",label="Documentation"):
    return {"ref":"e1","tag":"a","href":url,"label":label,"disabled":False,"sensitive":False}

class TestStore(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"tasks.db"
        self.store=TaskStore(self.path)
    def tearDown(self): self.tmp.cleanup()
    def test_create_reopen(self):
        row=self.store.create("Read docs",URL,"Version 2",True,12)
        self.assertEqual(TaskStore(self.path).get(row["id"]),row)
        self.assertEqual(self.store.list()[0]["status"],"queued")
    def test_claim_atomic(self):
        row=self.store.create("Read",URL)
        self.store.claim(row["id"])
        with self.assertRaises(TaskError): TaskStore(self.path).claim(row["id"])
    def test_recovery_and_no_replay(self):
        row=self.store.create("Read",URL)
        i=row["id"]; self.store.claim(i); self.store.event(i,"click","proposed",count=True)
        self.store.recover(i)
        self.assertEqual(self.store.claim(i)["steps"],1)
        self.assertEqual(self.store.get(i)["events"],[{"kind":"click","outcome":"proposed"}])
    def test_validate(self):
        for url in ("https://example.test/?token=abc","https://example.test/#abc","file:///a"):
            with self.subTest(url=url),self.assertRaises((TaskError,BrowserControlError)): self.store.create("Read",url)
        for goal,budget in (("",5),("Read",0),("Read",41)):
            with self.assertRaises(TaskError): self.store.create(goal,URL,budget=budget)
    def test_cancelled_terminal(self):
        i=self.store.create("Read",URL)["id"]
        self.assertEqual(self.store.cancel(i)["status"],"cancelled")
        with self.assertRaises(TaskError): self.store.claim(i)
    def test_no_uncontrolled_event(self):
        i=self.store.create("Read",URL)["id"];self.store.claim(i)
        with self.assertRaises(TaskError): self.store.event(i,"Secret password","executed")
    def test_readonly_policy(self):
        s=snapshot(controls=[link()])
        self.assertTrue(readonly_action({"action":"navigate","url":"https://example.test/docs"},s,"https://example.test"))
        self.assertFalse(readonly_action({"action":"navigate","url":"https://example.test/unknown"},s,"https://example.test"))
        self.assertFalse(readonly_action({"action":"navigate","url":"https://example.test/docs?token=x"},s,"https://example.test"))
        self.assertFalse(readonly_action({"action":"click","ref":"e1"},s,"https://example.test"))
        self.assertFalse(readonly_action({"action":"navigate","url":"https://example.test/delete"},snapshot(controls=[link("https://example.test/delete","Delete")]),"https://example.test"))
        self.assertFalse(readonly_action({"action":"navigate","url":"https://foreign.test/docs"},snapshot(controls=[link("https://foreign.test/docs")]),"https://example.test"))

class TestAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=TaskStore(Path(self.tmp.name)/"tasks.db")
        self.browser=Mock()
        self.browser.open=AsyncMock(return_value=snapshot())
        self.browser.close=AsyncMock()
        self.browser.perform=AsyncMock()
        self.provider=Mock()
        self.approve=Mock(return_value=True)
    async def asyncTearDown(self): self.tmp.cleanup()
    async def test_multistep_verifies(self):
        i=self.store.create("Find code",URL,"Result 42")["id"]
        self.provider.generate.side_effect=['{"action":"fill","ref":"e1","text":"42"}','{"action":"click","ref":"e2"}']
        self.browser.perform.side_effect=[snapshot("Pending",2),snapshot("Result 42",3)]
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"verified");self.assertEqual(row["steps"],2)
        self.assertEqual(self.approve.call_count,2)
        self.assertEqual(self.browser.perform.call_args_list[1].args[1],2)
        self.assertNotIn("42",json.dumps(row["events"]))
        self.browser.close.assert_awaited_once()
    async def test_model_claim_not_verified(self):
        i=self.store.create("Do work",URL,"Actually done")["id"]
        self.provider.generate.return_value='{"action":"done","answer":"Completed!"}'
        row,answer=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"needs_review");self.assertEqual(answer,"Completed!")
        self.browser.perform.assert_not_called()
    async def test_approval_pause_then_resume(self):
        i=self.store.create("Read",URL,"Done")["id"]
        self.provider.generate.return_value='{"action":"click","ref":"e1"}'
        self.approve.return_value=False
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"paused");self.browser.perform.assert_not_called()
        self.approve.return_value=True
        self.browser.perform.return_value=snapshot("Done",2)
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"verified");self.assertEqual(self.browser.open.await_count,2)
    async def test_invalid_retry_and_budget(self):
        i=self.store.create("Read",URL,budget=2)["id"]
        self.provider.generate.return_value="invalid"
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"exhausted")
        self.assertEqual(self.provider.generate.call_count,2)
        self.browser.perform.assert_not_called()
    async def test_invalid_then_correct(self):
        i=self.store.create("Read",URL,"Found")["id"]
        self.provider.generate.side_effect=["invalid",'{"action":"scroll","direction":"down"}']
        self.browser.perform.return_value=snapshot("Found",2)
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"verified")
        self.assertIn("Previous response was invalid",self.provider.generate.call_args.args[0])
    async def test_unknown_outcome_never_retries(self):
        i=self.store.create("Read",URL)["id"]
        self.provider.generate.return_value='{"action":"click","ref":"e1"}'
        self.browser.perform.side_effect=BrowserControlError("timeout")
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"blocked")
        self.assertEqual(self.browser.perform.await_count,1)
        self.assertEqual(row["events"][-1]["outcome"],"uncertain")
    async def test_readonly_observed_navigation(self):
        i=self.store.create("Read",URL,"Found",True)["id"]
        self.browser.open.return_value=snapshot(controls=[link()])
        self.provider.generate.return_value='{"action":"navigate","url":"https://example.test/docs"}'
        self.browser.perform.return_value=snapshot("Found",2)
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"verified");self.approve.assert_not_called()
    async def test_readonly_anchor_click_translated_to_navigation(self):
        i=self.store.create("Read",URL,"Found",True)["id"]
        self.browser.open.return_value=snapshot(controls=[link()])
        self.provider.generate.return_value='{"action":"click","ref":"e1"}'
        self.browser.perform.return_value=snapshot("Found",2)
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"verified")
        self.assertEqual(self.browser.perform.call_args.args[0],{"action":"navigate","url":"https://example.test/docs"})

    async def test_structured_current_choice_not_stale_url(self):
        i=self.store.create("Read",URL,"Found",True)["id"]
        self.browser.open.return_value=snapshot(controls=[link()])
        self.provider.supports_choice=True
        self.provider.choose.side_effect=['{"choice":1}', '{"choice":1}']
        self.browser.perform.side_effect=[snapshot("Docs",2,[link("https://example.test/answer","Answer")],url="https://example.test/docs"),snapshot("Found",3)]
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"verified")
        self.assertEqual(self.browser.perform.call_args_list[1].args[0]["url"],"https://example.test/answer")

    async def test_readonly_rejects_click(self):
        i=self.store.create("Read",URL,readonly=True)["id"]
        self.provider.generate.return_value='{"action":"click","ref":"e1"}'
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"blocked");self.browser.perform.assert_not_called()
    async def test_provider_failure_preserves_task(self):
        i=self.store.create("Read",URL)["id"]
        self.provider.generate.side_effect=RuntimeError("provider failed")
        row,_=await run_task(self.store,i,self.provider,self.browser,self.approve)
        self.assertEqual(row["status"],"blocked");self.assertEqual(row["steps"],0)
    async def test_readonly_network_blocks_post(self):
        b=BrowserSession(read_only=True);b.origins={"https://example.test"}
        route=Mock();route.request.url=URL;route.request.method="POST";route.abort=AsyncMock();route.continue_=AsyncMock()
        await b._route(route);route.abort.assert_awaited_once();route.continue_.assert_not_called()
    async def test_readonly_network_allows_get(self):
        b=BrowserSession(read_only=True);b.origins={"https://example.test"}
        route=Mock();route.request.url=URL;route.request.method="GET";route.abort=AsyncMock();route.continue_=AsyncMock()
        await b._route(route);route.continue_.assert_awaited_once();route.abort.assert_not_called()

class TestCLI(unittest.TestCase):
    def test_create_show_list_cancel(self):
        from click.testing import CliRunner
        from byteflow.cli import cli
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/"tasks.sqlite")
            runner=CliRunner()
            r=runner.invoke(cli,["task","create",URL,"Read docs","--expect","Found","--db",path])
            self.assertEqual(r.exit_code,0,r.output);i=json.loads(r.output)["id"]
            for cmd in (["task","show",i],["task","list"],["task","cancel",i]):
                result=runner.invoke(cli,[*cmd,"--db",path])
                self.assertEqual(result.exit_code,0,result.output)

@unittest.skipUnless(__import__("os").environ.get("BYTEFLOW_BROWSER_E2E")=="1","Enable actual Chromium fixture.")
class TestActualTask(unittest.IsolatedAsyncioTestCase):
    async def test_live_multistep_navigation(self):
        import os,threading
        from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                pages={"/":'<h1>Welcome</h1><a href="/docs">Docs</a>',
                       "/docs":'<h1>Documentation</h1><a href="/answer">Answer</a>',
                       "/answer":'<h1>Verified result 42</h1>'}
                self.send_response(200); self.send_header("Content-Type","text/html");self.end_headers()
                self.wfile.write(("<html><body>"+pages.get(self.path,"Unknown")+"</body></html>").encode())
            def log_message(self,*args): pass
        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        root=f"http://127.0.0.1:{server.server_port}"
        browser=BrowserSession(headless=True,read_only=True,channel=os.environ.get("BYTEFLOW_BROWSER_CHANNEL") or None)
        try:
            with tempfile.TemporaryDirectory() as d:
                store=TaskStore(Path(d)/"tasks.db")
                task=store.create("Find the documented answer",root+"/","Verified result 42",True)
                provider=Mock()
                provider.generate.side_effect=[json.dumps({"action":"navigate","url":root+"/docs"}),
                                              json.dumps({"action":"navigate","url":root+"/answer"})]
                approve=Mock(return_value=False)
                state,_=await run_task(store,task["id"],provider,browser,approve)
                self.assertEqual(state["status"],"verified");self.assertEqual(state["steps"],2)
                self.assertEqual(TaskStore(store.path).get(task["id"])["status"],"verified")
                approve.assert_not_called()
        finally:
            await browser.close()
            server.shutdown();server.server_close();worker.join(timeout=3)
