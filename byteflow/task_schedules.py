"""Local, explicit, bounded scheduling for read-only browser checks.

No background service, remote API use, or external write permission is added.
An invocation claims one due check atomically; interrupted checks require
operator recovery rather than being automatically replayed.
"""
from __future__ import annotations

import time
import uuid

from .task_agent import TaskStore, TaskError, plain_url, MAX_STEPS
from .providers.automation_model import AutomationModel, model_id


class ScheduleStore:
    def __init__(self, tasks: TaskStore):
        self.tasks = tasks
        with tasks.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS task_schedules (
              id TEXT PRIMARY KEY, url TEXT NOT NULL, goal TEXT NOT NULL,
              expected TEXT NOT NULL, model TEXT NOT NULL, interval INTEGER NOT NULL,
              next_due INTEGER NOT NULL, max_runs INTEGER NOT NULL, runs INTEGER NOT NULL DEFAULT 0,
              budget INTEGER NOT NULL, stop_when_verified INTEGER NOT NULL,
              status TEXT NOT NULL DEFAULT 'active', last_task TEXT, last_result TEXT
            )""")

    def get(self, identifier):
        with self.tasks.connect() as db:
            row=db.execute("SELECT * FROM task_schedules WHERE id=?", (identifier,)).fetchone()
        if row is None: raise TaskError("Unknown schedule ID.")
        return dict(row)

    def list(self):
        with self.tasks.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM task_schedules ORDER BY next_due,id LIMIT 100")]

    def create(self, url, goal, expected, model, interval=3600, max_runs=12,
               budget=16, stop_when_verified=True, now=None):
        plain_url(url)
        if not isinstance(goal,str) or not goal.strip() or len(goal)>1500:
            raise TaskError("Enter a goal of 1–1500 characters.")
        if not isinstance(expected,str) or not expected.strip() or len(expected)>300:
            raise TaskError("Scheduled checks require exact expected visible text (1–300 characters).")
        if type(interval) is not int or not 300<=interval<=604800:
            raise TaskError("Interval must be 300–604800 seconds.")
        if type(max_runs) is not int or not 1<=max_runs<=100:
            raise TaskError("Choose 1–100 maximum checks.")
        if type(budget) is not int or not 1<=budget<=MAX_STEPS:
            raise TaskError("Invalid step budget.")
        model=model_id(model)
        sid=uuid.uuid4().hex[:16]
        with self.tasks.connect() as db:
            db.execute("""INSERT INTO task_schedules
             (id,url,goal,expected,model,interval,next_due,max_runs,budget,stop_when_verified)
             VALUES (?,?,?,?,?,?,?,?,?,?)""",
             (sid,url,goal,expected,model,interval,int(time.time() if now is None else now),max_runs,budget,int(bool(stop_when_verified))))
        return self.get(sid)

    def claim_due(self, now=None):
        now=int(time.time() if now is None else now)
        with self.tasks.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT * FROM task_schedules WHERE status='active'
                              AND next_due<=? AND runs<max_runs ORDER BY next_due,id LIMIT 1""",(now,)).fetchone()
            if row is None: return None
            sid=row["id"];tid=uuid.uuid4().hex[:16]
            # A separate, fresh read-only task for every occurrence. No replay.
            db.execute("""INSERT INTO tasks(id,goal,url,expected,readonly,budget)
                          VALUES(?,?,?,?,1,?)""",(tid,row["goal"],row["url"],row["expected"],row["budget"]))
            db.execute("""UPDATE task_schedules SET status='running',runs=runs+1,
                          last_task=?,last_result=NULL WHERE id=?""",(tid,sid))
        return self.get(sid)

    def complete(self, sid, tid, now=None):
        now=int(time.time() if now is None else now)
        with self.tasks.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT * FROM task_schedules WHERE id=?",(sid,)).fetchone()
            if not row or row["status"]!="running" or row["last_task"]!=tid:
                raise TaskError("Schedule does not own this running check.")
            task=db.execute("SELECT status FROM tasks WHERE id=? AND readonly=1 AND kind='browser'",(tid,)).fetchone()
            if not task or task["status"] in {"queued","running"}:
                raise TaskError("Check has not reached a known outcome.")
            task_status=task["status"]
            if row["runs"]>=row["max_runs"] or (task_status=="verified" and row["stop_when_verified"]):
                status="finished"
            elif task_status in {"blocked","paused","cancelled"}:
                status="paused"
            else:
                status="active"
            # Skip missed ticks rather than catch up in a burst.
            db.execute("""UPDATE task_schedules SET status=?,last_result=?,next_due=?
                          WHERE id=?""",(status,task_status,now+row["interval"],sid))
        return self.get(sid)

    def pause(self, sid):
        with self.tasks.connect() as db:
            n=db.execute("UPDATE task_schedules SET status='paused' WHERE id=? AND status='active'",(sid,)).rowcount
            if n!=1: raise TaskError("Only active idle schedules can be paused.")
        return self.get(sid)

    def resume(self, sid, now=None):
        with self.tasks.connect() as db:
            n=db.execute("""UPDATE task_schedules SET status='active',next_due=?
                          WHERE id=? AND status='paused' AND runs<max_runs""",
                          (int(time.time() if now is None else now),sid)).rowcount
            if n!=1: raise TaskError("Only paused schedules with runs remaining can resume.")
        return self.get(sid)

    def recover(self, sid, now=None):
        """Only after the operator verifies the previous process is stopped."""
        row=self.get(sid)
        if row["status"]!="running": raise TaskError("Schedule is not interrupted.")
        task=self.tasks.get(row["last_task"])
        if task["status"]=="running":
            self.tasks.recover(task["id"])
        elif task["status"]=="queued":
            self.tasks.cancel(task["id"])
        return self.complete(sid, task["id"], now)


async def run_one_due(schedules, runner, now=None):
    """Runner receives the claimed schedule and fresh task. It cannot choose a new URL."""
    row=schedules.claim_due(now)
    if row is None: return None
    tid=row["last_task"]
    try:
        await runner(row, tid)
    except Exception:
        task=schedules.tasks.get(tid)
        if task["status"]=="queued":
            schedules.tasks.claim(tid)
            schedules.tasks.finish(tid,"blocked","Scheduled runtime unavailable; inspect local configuration.")
        elif task["status"]=="running":
            schedules.tasks.finish(tid,"blocked","Scheduled check interrupted; no action will be replayed.")
    return schedules.complete(row["id"],tid,now)

class LazyLocalPlanner:
    """If the exact condition is visible immediately, no inference is needed."""
    supports_choice=True
    def __init__(self, model, factory=AutomationModel):
        self.model=model_id(model)
        self.factory=factory
        self._brain=None

    def _ready(self):
        if self._brain is None:
            self._brain=self.factory("ollama",self.model).prepare()
        return self._brain

    def choose(self,prompt,schema):
        return self._ready().choose(prompt,schema)

    def generate(self,prompt):
        return self._ready().generate(prompt)
