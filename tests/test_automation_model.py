import json
import os
import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
from byteflow.providers.automation_model import AutomationModel,AutomationModelError,validated_base

class Response:
    def __init__(self,obj): self.raw=json.dumps(obj).encode()
    def read(self,n): return self.raw[:n]
    def __enter__(self):return self
    def __exit__(self,*args):pass

class FakeTransport:
    def __init__(self,responses):self.responses=iter(responses);self.calls=[]
    def __call__(self,req,timeout):
        self.calls.append((req,timeout))
        return Response(next(self.responses))

class TestModelAdapter(unittest.TestCase):
    def test_ollama_prepares_local_model_and_json(self):
        transport=FakeTransport([{"models":[{"name":"llama3:latest","digest":"abc","size":100}]},{"message":{"content":'{"action":"done","answer":"ok"}'}}])
        with patch.dict(os.environ,{"OLLAMA_HOST":"127.0.0.1:11434"},clear=True):
            brain=AutomationModel("ollama","llama3",transport=transport).prepare()
            self.assertEqual(brain.model,"llama3:latest")
            self.assertIn('"done"',brain.generate("Read"))
        self.assertEqual(transport.calls[0][0].full_url,"http://127.0.0.1:11434/api/tags")
        req=transport.calls[1][0]
        self.assertEqual(req.full_url,"http://127.0.0.1:11434/api/chat")
        self.assertEqual(json.loads(req.data)["format"],"json")
        self.assertIsNone(req.get_header("Authorization"))
    def test_ollama_blocks_cloud_and_unknown(self):
        for record in [{"name":"llama3:latest","digest":"abc","size":100,"remote_host":"ollama.com"},
                       {"name":"llama3:latest","digest":"abc","size":0},
                       {"name":"other","digest":"abc","size":100}]:
            with patch.dict(os.environ,{},clear=True):
                with self.assertRaises(AutomationModelError):
                    AutomationModel("ollama","llama3",transport=FakeTransport([{"models":[record]}])).prepare()
    def test_openai_compatible_presets(self):
        for provider,key,url in [("openai","OPENAI_API_KEY","https://api.openai.com/v1/chat/completions"),
                                 ("nvidia","NVIDIA_API_KEY","https://integrate.api.nvidia.com/v1/chat/completions"),
                                 ("gemini","GEMINI_API_KEY","https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"),
                                 ("compatible","BYTEFLOW_API_KEY","https://models.example/v1/chat/completions")]:
            with self.subTest(provider=provider),patch.dict(os.environ,{key:"unit-test-key"},clear=True):
                f=FakeTransport([{"choices":[{"message":{"content":"answer unit-test-key"}}]}])
                b=AutomationModel(provider,"example-model",base_url="https://models.example/v1" if provider=="compatible" else None,allow_remote=True,transport=f)
                self.assertEqual(b.generate("test"),"answer [REDACTED]")
                req=f.calls[0][0]
                self.assertEqual(req.full_url,url)
                self.assertEqual(req.get_header("Authorization"),"Bearer unit-test-key")
                self.assertNotIn("unit-test-key",repr(b))
                self.assertNotIn(b"unit-test-key",req.data)
    def test_anthropic_native(self):
        f=FakeTransport([{"content":[{"type":"text","text":"answer"}]}])
        with patch.dict(os.environ,{"ANTHROPIC_API_KEY":"unit-test-key"},clear=True):
            b=AutomationModel("anthropic","claude-example",allow_remote=True,transport=f)
            self.assertEqual(b.generate("test"),"answer")
        req=f.calls[0][0]
        self.assertEqual(req.full_url,"https://api.anthropic.com/v1/messages")
        self.assertEqual(req.get_header("X-api-key"),"unit-test-key")
    def test_remote_gate_and_endpoint(self):
        with self.assertRaises(AutomationModelError): AutomationModel("openai","model")
        for url in ("http://public.example/v1","https://u:p@example/v1","https://example/v1?q=k","https://x/v1/../api","file:///v1"):
            with self.subTest(url=url),self.assertRaises(AutomationModelError):validated_base(url)
        with self.assertRaises(AutomationModelError):validated_base("https://example",local=True)
    def test_missing_keys_rejected(self):
        with patch.dict(os.environ,{},clear=True),self.assertRaises(AutomationModelError):
            AutomationModel("nvidia","model",allow_remote=True)
    def test_bad_response(self):
        with patch.dict(os.environ,{"OPENAI_API_KEY":"x-secret"},clear=True):
            b=AutomationModel("openai","model",allow_remote=True,transport=FakeTransport([{"choices":[]}]))
            with self.assertRaises(AutomationModelError):b.generate("test")
    def test_public_origin(self):
        from byteflow.task_agent import public_task_url
        for url in ("http://localhost/","http://127.0.0.1/","http://10.0.0.1/","http://[::1]/","http://database.internal/"):
            self.assertFalse(public_task_url(url))
        self.assertTrue(public_task_url("https://example.com"))

    def test_cli_remote_gate(self):
        from click.testing import CliRunner
        from byteflow.cli import cli
        from byteflow.task_agent import TaskStore
        with TemporaryDirectory() as d:
            db=str(Path(d)/"db")
            i=TaskStore(db).create("Read","https://example.com")["id"]
            result=CliRunner().invoke(cli,["task","run",i,"--provider","openai","--allow-remote-content","--db",db])
            self.assertIn("restricted",result.output)
            i=TaskStore(db).create("Read","https://example.com",readonly=True)["id"]
            result=CliRunner().invoke(cli,["task","run",i,"--provider","openai","--db",db])
            self.assertIn("--allow-remote-content",result.output)
