import asyncio
import sqlite3
from unittest.mock import patch

import httpx
from byteflow import api_server, task_dashboard
from byteflow.task_agent import TaskStore
from byteflow_frontend import server


def request(app, path, client="127.0.0.1", host="localhost", **kwargs):
    async def go():
        transport = httpx.ASGITransport(app=app, client=(client, 1234))
        async with httpx.AsyncClient(transport=transport, base_url="http://" + host) as c:
            return await c.get(path, **kwargs)
    return asyncio.run(go())


def test_absent_store_not_created(tmp_path):
    path = tmp_path / "absent" / "tasks.sqlite3"
    assert task_dashboard.snapshot(path) == {"database":"not_initialized","tasks":[],"counts":{},"total":0}
    assert not path.parent.exists()


def test_snapshot_actual_records_and_metadata_only(tmp_path):
    path = tmp_path / "tasks.sqlite3"
    store = TaskStore(path)
    t = store.create("Check <img src=x onerror=alert(1)>", "https://example.com/private", "private token", readonly=True, budget=4)
    store.claim(t["id"])
    store.event(t["id"], "navigate", "executed", count=True)
    store.finish(t["id"], "verified", "private note")
    store.create("another", "https://example.com", budget=3)
    before = path.read_bytes()
    result = task_dashboard.snapshot(path)
    assert result["counts"] == {"queued":1,"verified":1}
    assert result["total"] == 2 and path.read_bytes() == before
    item = next(t for t in result["tasks"] if t["status"] == "verified")
    assert item["steps"] == 1 and item["budget"] == 4 and item["readonly"] is True
    assert set(item) == {"id","goal","steps","budget","updated","kind","status","readonly"}


def test_old_database_untouched(tmp_path):
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE tasks (id,goal,status,steps,budget,updated,readonly)")
        db.execute("INSERT INTO tasks VALUES ('abc','old','queued',0,4,'2027',1)")
    assert task_dashboard.snapshot(path)["tasks"][0]["kind"] == "browser"
    with sqlite3.connect(path) as db:
        assert "kind" not in {r[1] for r in db.execute("PRAGMA table_info(tasks)")}


def test_core_metadata_local_only_and_corruption(tmp_path):
    path = tmp_path / "broken.sqlite3"
    path.write_bytes(b"not sqlite")
    with patch.object(task_dashboard, "DEFAULT_DB", path):
        result = request(api_server.app,"/dashboard/tasks")
        assert result.status_code == 503 and result.headers["cache-control"] == "no-store"
        assert str(path) not in result.text
    with patch.object(task_dashboard,"DEFAULT_DB",tmp_path/"absent"):
        result = request(api_server.app,"/dashboard/tasks")
        assert result.status_code == 200 and result.json()["database"] == "not_initialized"
        assert result.json()["provider"] == api_server._provider
        assert "api_key" not in result.text
        assert request(api_server.app,"/dashboard/tasks",client="192.168.1.2").status_code == 403
        assert request(api_server.app,"/dashboard/tasks",host="attacker.example").status_code == 403


def test_frontend_refuses_lan_and_local_lan_mode():
    import base64
    headers = {"Authorization":"Basic "+base64.b64encode(b"byteflow:test").decode()}
    with patch.object(server,"_access_token","test"):
        for client,host in [("192.168.1.2","192.168.1.3"),("127.0.0.1","localhost")]:
            for path in ["/dashboard","/api/dashboard/tasks"]:
                assert request(server.app,path,client=client,host=host,headers=headers).status_code == 403
    with patch.object(server,"_access_token",None):
        assert request(server.app,"/dashboard").status_code == 200
        assert request(server.app,"/dashboard",client="192.168.1.2").status_code == 401
