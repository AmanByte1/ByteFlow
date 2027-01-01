import base64
import json
from unittest.mock import Mock, patch
from fastapi.testclient import TestClient
from byteflow import api_server as core
from byteflow_frontend import server as frontend


def test_mobile_aliases_require_auth_and_forward_status():
    auth = base64.b64encode(b"byteflow:test-token").decode()
    with patch.object(frontend, "_access_token", "test-token"), TestClient(
        frontend.app, base_url="http://192.168.1.1:7860", client=("192.168.1.2",12345)
    ) as c:
        headers = {"Authorization":"Basic "+auth}
        assert c.get("/").status_code == 401
        assert c.get("/",headers=headers).status_code == 200
        assert c.get("/",headers={**headers,"Origin":"https://outside.test"}).status_code == 401
        with patch.object(frontend,"_core_get",return_value={"status":"online"}):
            assert c.get("/status",headers=headers).json()["status"] == "online"
        with patch.object(frontend,"_core_post",return_value=({"ok":False,"error":"fixture"},422)) as call:
            for route in ("/chat","/api/chat"):
                assert c.post(route,headers=headers,json={"message":"hello"}).status_code == 422
            assert call.call_count == 2
        assert c.get("/browser",headers=headers).status_code == 403


def test_real_direct_readonly_task_and_truthful_failure(tmp_path):
    fixture = tmp_path / "fixture.txt"
    fixture.write_text("phone fixture check")
    with TestClient(core.app,base_url="http://127.0.0.1",client=("127.0.0.1",12345)) as c:
        assert c.get("/health").status_code == 200
        result = c.post("/automate", json={"task":"read_file","args":[str(fixture)]})
        assert result.status_code == 200
        assert result.json()["result"] == "phone fixture check"
        missing = c.post("/automate",json={"task":"read_file","args":[str(tmp_path/"absent.txt")]})
        assert missing.status_code == 422
        assert missing.json()["ok"] is False
        assert c.post("/automate",json={"task":"nonexistent"}).status_code == 404


def test_nl_planner_may_read_fixture_but_not_run_commands(tmp_path):
    fixture = tmp_path / "fixture.txt"
    fixture.write_text("read-only result")
    fake = Mock()
    fake.chat.return_value = json.dumps({"task":"read_file","args":[str(fixture)]})
    with patch.object(core,"get_agent",return_value=fake), TestClient(
        core.app,base_url="http://127.0.0.1",client=("127.0.0.1",12345)
    ) as c:
        result = c.post("/automate/nl",json={"goal":"Read test fixture"})
        assert result.status_code == 200
        assert result.json()["result"] == "read-only result"
        for task in ("run_command","run_script","confirm_file_op","kill_process","set_env"):
            fake.chat.return_value = json.dumps({"task":task,"args":[]})
            assert c.post("/automate/nl",json={"goal":"fixture"}).status_code == 403
        fake.chat.return_value = '{"task":null}'
        assert c.post("/automate/nl",json={"goal":"fixture"}).status_code == 422
        fake.run.assert_not_called()
