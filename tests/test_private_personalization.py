from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread

import pytest

from byteflow.private_personalization import (
    PersonalizationConfig, PersonalizedLocalChat, load_personal_profile,
)
from byteflow.providers.automation_model import AutomationModelError


def _profile(tmp_path, **extra):
    path = tmp_path / "private.json"
    path.write_text(json.dumps({"display_name": "Example", "language": "English",
                                "projects": ["Local example project"], **extra}))
    return path


@contextmanager
def _fake_ollama(*, cloud=False, redirect=False):
    seen = []

    class Server(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def json_response(self, data):
            data = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            seen.append(("GET", self.path, None))
            if redirect:
                self.send_response(302)
                self.send_header("Location", "/external")
                self.end_headers()
                return
            self.json_response({"models": [{
                "name": "llama3:latest", "digest": "a" * 64, "size": 1234,
                **({"remote_host": "https://cloud.invalid"} if cloud else {}),
            }]})

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(("POST", self.path, payload))
            self.json_response({"message": {"content": "local fixture response"}})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_load_safe_profile_and_explicit_opt_in(tmp_path):
    path = _profile(tmp_path, preferences=["Short answers"])
    value = load_personal_profile(path)
    assert value.display_name == "Example"
    assert value.projects == ("Local example project",)
    with pytest.raises(PermissionError):
        PersonalizedLocalChat(PersonalizationConfig(path))


@pytest.mark.parametrize("field,value", [
    ("api_key", "example"),
    ("email", "person@example.invalid"),
    ("projects", ["write to person@example.invalid"]),
    ("preferences", ["password: sample"]),
    ("work_context", ["phone +91 1234567890"]),
    ("projects", ["key nvapi-testsecret123"]),
    ("preferences", ["a" * 501]),
    ("preferences", ["x"] * 13),
    ("projects", "not a list"),
])
def test_unsafe_profile_fields(tmp_path, field, value):
    with pytest.raises(ValueError):
        load_personal_profile(_profile(tmp_path, **{field: value}))


@pytest.mark.parametrize("endpoint", [
    "https://api.example.invalid",
    "http://192.0.2.1:11434",
    "http://127.0.0.1:11434/path",
    "http://localhost:11434",
])
def test_remote_or_ambiguous_endpoint_rejected(tmp_path, endpoint):
    with pytest.raises((AutomationModelError, ValueError)):
        PersonalizedLocalChat(PersonalizationConfig(_profile(tmp_path), True, endpoint=endpoint))


def test_actual_loopback_transport_verified_and_no_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "https://remote.invalid")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    with _fake_ollama() as (endpoint, seen):
        chat = PersonalizedLocalChat(PersonalizationConfig(_profile(tmp_path), True, endpoint=endpoint))
        assert chat.reply("Hello") == "local fixture response"
        assert [item[:2] for item in seen] == [("GET", "/api/tags"), ("POST", "/api/chat")]
        payload = seen[1][2]
        assert payload["model"] == "llama3:latest"
        assert "Local example project" in payload["messages"][0]["content"]
        assert "tools" not in payload and "format" not in payload


@pytest.mark.parametrize("cloud,redirect", [(True, False), (False, True)])
def test_cloud_or_redirect_never_receives_profile(tmp_path, cloud, redirect):
    with _fake_ollama(cloud=cloud, redirect=redirect) as (endpoint, seen):
        chat = PersonalizedLocalChat(PersonalizationConfig(_profile(tmp_path), True, endpoint=endpoint))
        with pytest.raises(AutomationModelError):
            chat.reply("Hello")
        assert seen == [("GET", "/api/tags", None)]


def test_invalid_profile_never_sent_and_duplicate_fields(tmp_path):
    path = tmp_path / "private.json"
    path.write_text('{"display_name":"a","display_name":"b"}')
    with _fake_ollama() as (endpoint, seen):
        chat = PersonalizedLocalChat(PersonalizationConfig(path, True, endpoint=endpoint))
        with pytest.raises(ValueError):
            chat.reply("Hello")
        assert seen == [("GET", "/api/tags", None)]


def test_dialogue_adapter_keeps_only_valid_local_turns(tmp_path):
    with _fake_ollama() as (endpoint, seen):
        chat = PersonalizedLocalChat(PersonalizationConfig(_profile(tmp_path), True, endpoint=endpoint))
        result = chat.dialogue([
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": "local prior reply"},
            {"role": "user", "content": "follow up"},
        ], "ignored system")
        assert result == "local fixture response"
        messages = seen[-1][2]["messages"]
        assert "ignored system" not in messages[0]["content"]
        assert messages[-1] == {"role": "user", "content": "follow up"}
        assert messages[-2]["content"] == "local prior reply"
        with pytest.raises(ValueError):
            chat.dialogue([{"role": "tool", "content": "bad"}], "ignored")
