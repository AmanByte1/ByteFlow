import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock,Mock

from byteflow.task_agent import TaskError,TaskStore,run_task
from byteflow.task_schedules import ScheduleStore,run_one_due,LazyLocalPlanner
from byteflow.providers.automation_model import AutomationModelError

URL="https://example.test/docs"
class TestSchedules(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.tasks=TaskStore(Path(self.tmp.name)/"tasks.db")
        self.schedules=ScheduleStore(self.tasks)
    def tearDown(self): self.tmp.cleanup()
    def create(self,**kw):
        return self.schedules.create(URL,"Check update","Version 2","qwen2.5-coder:1.5b",now=1000,**kw)
    def finish(self,job,status,now=1001):
        tid=job["last_task"]
        self.tasks.claim(tid);self.tasks.finish(tid,status,"fixture")
        return self.schedules.complete(job["id"],tid,now)
    def test_create_and_claim_once(self):
        row=self.create();self.assertIsNone(self.schedules.claim_due(999))
        job=self.schedules.claim_due(1000)
        self.assertEqual(job["id"],row["id"])
        self.assertEqual(self.tasks.get(job["last_task"])["readonly"],1)
        self.assertIsNone(ScheduleStore(self.tasks).claim_due(1000))
        self.assertEqual(job["runs"],1)
    def test_verified_stops_by_default(self):
        self.create()
        r=self.finish(self.schedules.claim_due(1000),"verified")
        self.assertEqual(r["status"],"finished")
        self.assertIsNone(self.schedules.claim_due(999999))
    def test_keep_checking_and_fresh_task(self):
        self.create(interval=300,max_runs=2,stop_when_verified=False)
        a=self.schedules.claim_due(1000)
        r=self.finish(a,"verified",3000)
        self.assertEqual(r["next_due"],3300)
        self.assertIsNone(self.schedules.claim_due(3299))
        b=self.schedules.claim_due(3300)
        self.assertNotEqual(a["last_task"],b["last_task"])
        self.assertEqual(self.tasks.get(b["last_task"])["steps"],0)
        self.assertEqual(self.finish(b,"needs_review")["status"],"finished")
    def test_blocked_pauses_and_requires_resume(self):
        row=self.create()
        r=self.finish(self.schedules.claim_due(1000),"blocked")
        self.assertEqual(r["status"],"paused")
        self.assertIsNone(self.schedules.claim_due(9000))
        self.schedules.resume(row["id"],9001)
        self.assertEqual(self.schedules.claim_due(9001)["runs"],2)
    def test_pause_resume_and_validation(self):
        row=self.create();self.schedules.pause(row["id"])
        self.assertIsNone(self.schedules.claim_due(1000))
        self.schedules.resume(row["id"],1100)
        self.assertIsNotNone(self.schedules.claim_due(1100))
        for opts in ({"interval":0},{"max_runs":101},{"budget":41}):
            with self.subTest(opts=opts),self.assertRaises(TaskError): self.create(**opts)
        with self.assertRaises(AutomationModelError):
            self.schedules.create(URL,"Check","Version 2","invalid model",now=1000)
    def test_crash_recovery_no_replay(self):
        row=self.create();j=self.schedules.claim_due(1000);tid=j["last_task"]
        self.tasks.claim(tid);self.tasks.event(tid,"navigate","proposed",count=True)
        self.assertEqual(self.schedules.recover(row["id"],1002)["status"],"paused")
        self.assertEqual(self.tasks.get(tid)["steps"],1)
        self.schedules.resume(row["id"],1003)
        self.assertNotEqual(self.schedules.claim_due(1003)["last_task"],tid)
    def test_wrong_task_or_unfinished_rejected(self):
        self.create();r=self.schedules.claim_due(1000)
        for tid in ("bogus",r["last_task"]):
            with self.assertRaises(TaskError):self.schedules.complete(r["id"],tid)
    async def test_runtime_failure_becomes_blocked(self):
        self.create()
        async def fail(*_):raise RuntimeError("private details should not persist")
        r=await run_one_due(self.schedules,fail,now=1000)
        self.assertEqual(r["status"],"paused")
        self.assertEqual(self.tasks.get(r["last_task"])["status"],"blocked")
        self.assertNotIn("private details",self.tasks.get(r["last_task"])["note"])
    async def test_end_to_end_task_runtime(self):
        self.create()
        browser=AsyncMock()
        browser.open.return_value={"text":"Current Version 2","url":URL,"controls":[],"revision":1,"title":"Docs"}
        async def runner(row,tid):
            await run_task(self.tasks,tid,None,browser,lambda *_:False)
        r=await run_one_due(self.schedules,runner,now=1000)
        self.assertEqual(r["status"],"finished")
        self.assertEqual(r["last_result"],"verified")
        browser.perform.assert_not_called()
        browser.close.assert_awaited_once()
        self.assertIsNone(await run_one_due(self.schedules,runner,now=2000))

class TestLazyPlanner(unittest.IsolatedAsyncioTestCase):
    async def test_visible_condition_does_not_call_model(self):
        with tempfile.TemporaryDirectory() as root:
            tasks=TaskStore(Path(root)/"db");row=tasks.create("Check",URL,"Ready",True)
            browser=AsyncMock()
            browser.open.return_value={"text":"Ready","url":URL,"controls":[],"revision":1,"title":"Demo"}
            factory=Mock(side_effect=RuntimeError("model must not be accessed"))
            result,_=await run_task(tasks,row["id"],LazyLocalPlanner("llama3",factory),browser,lambda *_:False)
            self.assertEqual(result["status"],"verified")
            factory.assert_not_called()
    def test_model_initializes_once(self):
        factory=Mock();brain=factory.return_value.prepare.return_value
        planner=LazyLocalPlanner("llama3",factory)
        planner.choose("x",{});planner.generate("y")
        factory.assert_called_once_with("ollama","llama3")
        brain.choose.assert_called_once_with("x",{})
        brain.generate.assert_called_once_with("y")
