"""Offline regression tests; no Ollama/NVIDIA live access required."""
import base64
import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from byteflow.providers.nvidia_provider import NVIDIAProvider, NVIDIAProviderError, NVIDIA_CHAT_URL
from byteflow.providers.factory import create_provider


class TestNVIDIA(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"NVIDIA_API_KEY": "fake-unit-test-only", "NVIDIA_MODEL": "test/model"}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_http_shape_and_response(self):
        def transport(req, timeout):
            self.assertEqual(req.full_url, NVIDIA_CHAT_URL)
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.get_header("Authorization"), "Bearer fake-unit-test-only")
            self.assertEqual(timeout, 12)
            self.assertEqual(json.loads(req.data), {
                "model": "test/model", "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 2048, "stream": False})
            return io.BytesIO(b'{"choices":[{"message":{"content":"hello"}}]}')
        p = NVIDIAProvider(timeout=12, transport=transport)
        self.assertEqual(p.generate("hi"), "hello")
        self.assertNotIn("fake-unit-test-only", repr(p))

    def test_missing_key(self):
        os.environ.pop("NVIDIA_API_KEY")
        with self.assertRaisesRegex(NVIDIAProviderError, "Set NVIDIA_API_KEY"):
            NVIDIAProvider()

    def test_missing_model(self):
        os.environ.pop("NVIDIA_MODEL")
        with self.assertRaisesRegex(NVIDIAProviderError, "Specify an NVIDIA model"):
            NVIDIAProvider()

    def test_explicit_model_and_configuration_only(self):
        p = create_provider("nvidia", "explicit/model")
        self.assertEqual(p.model, "explicit/model")

    def test_status_errors_do_not_leak_body(self):
        for code, expected in [(401, "authentication failed"), (403, "access denied"),
                               (404, "not found"), (429, "rate limit"), (500, "HTTP 500"),
                               (302, "HTTP 302")]:
            with self.subTest(code=code):
                def transport(req, timeout):
                    raise HTTPError(req.full_url, code, "fake-unit-test-only", {}, io.BytesIO(b"fake-unit-test-only"))
                with self.assertRaisesRegex(NVIDIAProviderError, expected) as e:
                    NVIDIAProvider(transport=transport).generate("hi")
                self.assertNotIn("fake-unit-test-only", str(e.exception))

    def test_timeout(self):
        def transport(*args, **kwargs): raise URLError(TimeoutError("fake-unit-test-only"))
        with self.assertRaisesRegex(NVIDIAProviderError, "timed out") as e:
            NVIDIAProvider(transport=transport).generate("hi")
        self.assertNotIn("fake-unit-test-only", str(e.exception))

    def test_bad_json(self):
        with self.assertRaisesRegex(NVIDIAProviderError, "invalid response"):
            NVIDIAProvider(transport=lambda *a, **k: io.BytesIO(b"malformed")).generate("hi")

    def test_key_echo_redaction(self):
        raw=b'{"choices":[{"message":{"content":"fake-unit-test-only"}}]}'
        self.assertEqual(NVIDIAProvider(transport=lambda *a, **k: io.BytesIO(raw)).generate("hi"), "[REDACTED]")

    def test_redirect_disallowed(self):
        from byteflow.providers.nvidia_provider import _NoRedirect
        self.assertIsNone(_NoRedirect().redirect_request(None,None,302,None,None,"https://evil.example"))


class TestEntryPoints(unittest.TestCase):
    def test_cli_remote_chat_no_disk_memory(self):
        from click.testing import CliRunner
        from byteflow.cli import cli
        self.assertEqual(CliRunner().invoke(cli, ["chat", "--help"]).exit_code, 0)
        class Fake:
            def __init__(self): self.calls=[]
            def generate(self, prompt): self.calls.append(prompt); return "mocked answer"
        f=Fake()
        with patch("byteflow.cli.create_provider",return_value=f) as factory:
            r=CliRunner().invoke(cli, ["chat","hello","--provider","nvidia","--model","test/model","--memory-path","none"])
        self.assertEqual(r.exit_code,0,r.output)
        self.assertIn("mocked answer",r.output)
        self.assertEqual(len(f.calls),1)
        factory.assert_called_once_with("nvidia","test/model")

    def test_remote_run_does_not_dispatch_system_actions(self):
        from click.testing import CliRunner
        from byteflow.cli import cli
        with patch("byteflow.cli.create_provider") as provider:
            provider.return_value.generate.return_value="answer only"
            r=CliRunner().invoke(cli, ["run","do something","--provider","nvidia","--model","test/model","--memory-path","none"])
            self.assertEqual(r.exit_code,0,r.output)
            self.assertIn("answer only",r.output)

    def test_remote_code_refuses_execution(self):
        from click.testing import CliRunner
        from byteflow.cli import cli
        r=CliRunner().invoke(cli, ["code","hello","--provider","nvidia","--execute","--memory-path","none"])
        self.assertNotEqual(r.exit_code,0)
        self.assertIn("Execution of NVIDIA-generated code is disabled",r.output)

    def test_ollama_default_unchanged(self):
        with patch("byteflow.providers.factory.OllamaProvider") as local:
            create_provider()
            local.assert_called_once_with(model="llama3")

    def test_core_routes_registered(self):
        from byteflow.api_server import app
        routes={r.path for r in app.routes}
        for name in ["/status","/chat","/plugins","/terminal","/history","/workflows","/kb/ask"]:
            self.assertIn(name,routes)

    def test_frontend_auth_and_origin(self):
        from byteflow_frontend import server
        with patch.object(server,"_access_token","unit-test-token"):
            self.assertFalse(server._auth_ok({"host":"127.0.0.1"},"127.0.0.1"))
            encoded=base64.b64encode(b"byteflow:unit-test-token").decode()
            self.assertTrue(server._auth_ok({"host":"192.168.1.1:7860","authorization":"Basic "+encoded},"192.168.1.10"))
            self.assertFalse(server._auth_ok({"host":"192.168.1.1:7860","authorization":"Basic "+encoded,"origin":"https://evil.example"},"192.168.1.10"))
        with patch.object(server,"_access_token",""):
            self.assertTrue(server._auth_ok({"host":"localhost:7860"},"127.0.0.1"))
            self.assertFalse(server._auth_ok({"host":"evil.example"},"127.0.0.1"))

    def test_core_http_boundary(self):
        from fastapi.testclient import TestClient
        from byteflow import api_server
        with TestClient(api_server.app,base_url="http://127.0.0.1",client=("127.0.0.1",12345)) as c:
            self.assertEqual(c.get("/health").status_code,200)
            self.assertEqual(c.get("/health",headers={"Origin":"https://evil.example"}).status_code,403)
            self.assertEqual(c.get("/health",headers={"Host":"evil.example"}).status_code,403)
            with patch.object(api_server,"_provider","nvidia"):
                self.assertEqual(c.post("/kb/ask",json={"question":"hello"}).status_code,403)
                self.assertEqual(c.post("/automate/nl",json={"goal":"hello"}).status_code,403)
                self.assertEqual(c.post("/settings/shortcuts/abc/run").status_code,403)
                from unittest.mock import Mock
                fake=Mock()
                fake.chat.return_value="mocked cloud reply"
                with patch.object(api_server,"get_agent",return_value=fake), patch.object(api_server,"get_kb",side_effect=AssertionError("KB must not load")), patch.object(api_server,"get_history",side_effect=AssertionError("History must not load")):
                    result=c.post("/chat",json={"message":"explicit question","mode":"run"})
                    self.assertEqual(result.status_code,200)
                    self.assertEqual(result.json()["response"],"mocked cloud reply")
                    self.assertIsNone(result.json()["session_id"])
                    fake.chat.assert_called_once_with("explicit question")
                    fake.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
