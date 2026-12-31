"""Product onboarding and failure-reporting tests (offline)."""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from click.testing import CliRunner
from byteflow.cli import cli
from byteflow.diagnostics import check_setup, installed_model, probe_ollama_models
from byteflow.memory import Memory
from byteflow.providers.ollama_provider import OllamaProvider, OllamaProviderError
from byteflow import workflows


class TestOnboarding(unittest.TestCase):
    def test_exact_model_and_alias(self):
        names=["llama3.2:latest","llama3:latest","qwen2.5-coder:7b","qwen2.5-coder:1.5b"]
        self.assertEqual(installed_model("llama3", names),"llama3:latest")
        self.assertEqual(installed_model("q1", names),"qwen2.5-coder:1.5b")
        self.assertIsNone(installed_model("qwen2.5-coder:8b", names))
        self.assertIsNone(installed_model("llama3", ["llama3.2:latest"]))

    def test_documented_local_http_model_list(self):
        paths=[]
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"models":[{"model":"llama3:latest"}]}')
            def log_message(self,*args):pass
        server=HTTPServer(("127.0.0.1",0),Handler)
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            with patch.dict(os.environ,{"OLLAMA_HOST":f"127.0.0.1:{server.server_port}","HTTP_PROXY":"http://invalid.invalid:1"}):
                self.assertEqual(probe_ollama_models(),["llama3:latest"])
            self.assertEqual(paths,["/api/tags"])
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)

    def test_doctor_never_contact_remote_host(self):
        with patch.dict(os.environ,{"OLLAMA_HOST":"https://example.invalid"}):
            with self.assertRaisesRegex(ValueError,"loopback"):
                probe_ollama_models()

    def test_nvidia_doctor_does_not_test_key_or_infer(self):
        with patch.dict(os.environ,{"NVIDIA_API_KEY":"fake-key-do-not-display","NVIDIA_MODEL":"fake/model"}), patch("byteflow.diagnostics.probe_ollama_models",side_effect=AssertionError("network forbidden")):
            result=CliRunner().invoke(cli,["doctor","--provider","nvidia","--json"])
            self.assertEqual(result.exit_code,0,result.output)
            self.assertTrue(json.loads(result.output)["ok"])
            self.assertNotIn("fake-key-do-not-display",result.output)
            self.assertNotIn("fake/model",result.output)

    def test_doctor_missing_key_gives_nonzero_and_instruction(self):
        with patch.dict(os.environ,{"NVIDIA_API_KEY":"","NVIDIA_MODEL":""}):
            result=CliRunner().invoke(cli,["doctor","--provider","nvidia"])
            self.assertEqual(result.exit_code,1)
            self.assertIn("Set NVIDIA_API_KEY",result.output)
            self.assertIn("NVIDIA_MODEL",result.output)

    def test_installed_but_broken_ollama_sdk_is_detected(self):
        from byteflow.diagnostics import check_ollama_client
        with patch("byteflow.diagnostics.importlib.util.find_spec",return_value=object()),patch("byteflow.diagnostics.importlib.import_module",side_effect=ImportError("private proxy detail")):
            ok,detail=check_ollama_client()
            self.assertFalse(ok)
            self.assertIn("proxy settings",detail)
            self.assertNotIn("private proxy detail",detail)

    def test_ollama_doctor_reports_missing_model(self):
        with patch("byteflow.diagnostics.check_ollama_client",return_value=(True,"installed")), patch("byteflow.diagnostics.probe_ollama_models",return_value=["llama3.2:latest"]):
            report=check_setup("ollama","llama3")
            self.assertFalse(report["ok"])
            self.assertIn("ollama pull llama3",str(report))

    def test_start_checks_first_and_does_not_launch_if_missing(self):
        with patch("byteflow.diagnostics.check_setup",return_value={"ok":False,"checks":[{"name":"model","ok":False,"detail":"missing"}]}), patch("byteflow_frontend.server.start_server") as start:
            result=CliRunner().invoke(cli,["start"])
            self.assertNotEqual(result.exit_code,0)
            self.assertIn("Fix these setup checks",result.output)
            start.assert_not_called()

    def test_start_defaults_to_local_and_preserves_specified_options(self):
        with patch("byteflow.diagnostics.check_setup",return_value={"ok":True,"checks":[]}), patch("byteflow_frontend.server.start_server") as start:
            result=CliRunner().invoke(cli,["start"])
            self.assertEqual(result.exit_code,0,result.output)
            self.assertEqual(start.call_args.kwargs["host"],"127.0.0.1")
            self.assertTrue(start.call_args.kwargs["with_core"])
            result=CliRunner().invoke(cli,["start","--lan","--provider","nvidia","--model","demo/model","--core-port","8182"])
            self.assertEqual(result.exit_code,0,result.output)
            self.assertEqual(start.call_args.kwargs["host"],"0.0.0.0")
            self.assertEqual(start.call_args.kwargs["core_url"],"http://127.0.0.1:8182")
            self.assertEqual(start.call_args.kwargs["model"],"demo/model")

    def test_start_rejects_duplicate_ports(self):
        result=CliRunner().invoke(cli,["start","--port","7861"])
        self.assertNotEqual(result.exit_code,0)
        self.assertIn("different ports",result.output)

    def test_local_model_connection_failure_is_actionable(self):
        client=Mock()
        client.chat.side_effect=ConnectionError("private upstream error")
        with patch.dict(sys.modules,{"ollama":client}):
            agent=OllamaProvider("q1")
            with self.assertRaisesRegex(OllamaProviderError,"ollama serve") as e:
                agent.generate("hello")
            self.assertNotIn("private upstream",str(e.exception))
            self.assertEqual(agent.model,"qwen2.5-coder:1.5b")

    def test_local_cli_actionable_provider_error(self):
        provider=Mock()
        provider.generate.side_effect=OllamaProviderError("Cannot reach Ollama. Run byteflow doctor.")
        with patch("byteflow.cli.create_provider",return_value=provider):
            result=CliRunner().invoke(cli,["chat","hello","--memory-path","none"])
            self.assertEqual(result.exit_code,1,result.output)
            self.assertIn("byteflow doctor",result.output)
            self.assertNotIn("Traceback",result.output)


class TestMemoryReliability(unittest.TestCase):
    def test_zero_and_negative_memory_limits(self):
        memory=Memory()
        memory.add("user","something")
        self.assertEqual(memory.get_recent(0),[])
        self.assertEqual(memory.get_recent(-5),[])
        self.assertEqual(memory.search("something",top_k=0),[])
        self.assertEqual(memory.search("something",top_k=-1),[])
        self.assertTrue(memory.clear())

    def test_valid_json_malformed_entries_recovered(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"memory.json"
            path.write_text(json.dumps([{"role":"user","content":"hello"},None,{"role":"user"}, {"role":"assistant","content":4}]))
            memory=Memory(str(path))
            self.assertEqual(len(memory.get_recent()),1)
            self.assertEqual(memory.search("hello")[0][0]["content"],"hello")
            self.assertTrue(memory.clear())
            self.assertEqual(json.loads(path.read_text()),[])

    def test_zero_capacity_does_not_retain_data(self):
        memory=Memory(max_history=0)
        memory.add("user","hello")
        self.assertEqual(memory.get_recent(),[])

    def test_memory_clear_failure_is_not_reported_as_success(self):
        with patch.object(Memory,"_save",return_value=False):
            result=CliRunner().invoke(cli,["memory","--clear","--memory-path","fake-memory.json"])
            self.assertNotEqual(result.exit_code,0)
            self.assertIn("could not be cleared",result.output)


class TestWorkflowFeedback(unittest.TestCase):
    def test_shell_failure_not_reported_as_success(self):
        completed=SimpleNamespace(returncode=7,stdout="oops",stderr="")
        with patch("byteflow.workflows.subprocess.run",return_value=completed),patch.object(workflows.WorkflowEngine,"_load"),patch.object(workflows.WorkflowEngine,"_save"):
            eng=workflows.WorkflowEngine()
            eng.add("test","Test",{"kind":"interval"},[{"kind":"shell","command":"synthetic"}])
            result=eng.trigger_now("test")
            self.assertFalse(result["ok"])
            self.assertIn("[exit 7]",result["results"][0])
            self.assertFalse(eng.get("test")["runs"][0]["ok"])

    def test_successful_action_keeps_public_message(self):
        completed=SimpleNamespace(returncode=0,stdout="done",stderr="")
        with patch("byteflow.workflows.subprocess.run",return_value=completed):
            self.assertEqual(workflows.run_action({"kind":"shell","command":"synthetic"}),"done")

    def test_unknown_action_fails_and_empty_process_is_guarded(self):
        self.assertFalse(workflows._action_result({"kind":"unknown"})[0])
        self.assertFalse(workflows._action_result({"kind":"kill_process","process":""})[0])

    def test_failed_notification_not_announced_sent(self):
        completed=SimpleNamespace(returncode=1,stdout="",stderr="error")
        with patch("byteflow.workflows.subprocess.run",return_value=completed):
            ok,message=workflows._action_result({"kind":"notify","title":"synthetic"})
            self.assertFalse(ok)
            self.assertNotIn("sent",message)


if __name__ == "__main__":
    unittest.main()
