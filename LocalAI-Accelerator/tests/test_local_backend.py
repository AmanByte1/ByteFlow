import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from local_ai_accelerator import OllamaBackend, BackendError, ByteFlowConfig, ByteFlowAcceleratorPipeline


class Fixture(BaseHTTPRequestHandler):
    reply = {"response": '{"industry":"software"}', "done": True}
    calls = []

    def do_POST(self):
        Fixture.calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        data = json.dumps(Fixture.reply).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.backend = OllamaBackend("http://127.0.0.1:" + str(cls.server.server_port))
        cls.engine = ByteFlowAcceleratorPipeline(ByteFlowConfig(model="fixture"), cls.backend).inference
        path = Path(__file__).resolve().parents[2] / "ByteFlow_Companion_Accelerated" / "web_companion_accelerated.py"
        spec = importlib.util.spec_from_file_location("web_companion", path)
        cls.web = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.web)
        cls.web.server = ThreadingHTTPServer(("127.0.0.1", 0), cls.web.Handler)
        threading.Thread(target=cls.web.server.serve_forever, daemon=True).start()
        cls.origin = "http://127.0.0.1:" + str(cls.web.server.server_port)

    @classmethod
    def tearDownClass(cls):
        for server in (cls.server, cls.web.server):
            server.shutdown()
            server.server_close()

    def setUp(self):
        Fixture.reply = {"response": '{"industry":"software"}', "done": True}
        Fixture.calls.clear()

    def test_real_http_payload(self):
        self.assertEqual(self.backend.generate("hello", "fixture"), '{"industry":"software"}')
        self.assertEqual(Fixture.calls[-1]["model"], "fixture")
        self.assertFalse(Fixture.calls[-1]["stream"])

    def test_no_remote_endpoint(self):
        for url in ("https://example.com", "http://localhost@example.com", "http://localhost/api"):
            with self.assertRaises(ValueError):
                OllamaBackend(url)

    def test_incomplete_response(self):
        Fixture.reply["done"] = False
        with self.assertRaises(BackendError):
            self.backend.generate("hello", "fixture")

    def test_empty_response(self):
        Fixture.reply["response"] = ""
        with self.assertRaises(BackendError):
            self.backend.generate("hello", "fixture")

    def test_extraction_requires_evidence(self):
        with self.assertRaises(ValueError):
            self.engine.extract_business_data("", "Company")
        self.assertFalse(Fixture.calls)

    def test_extract_fixture(self):
        data = self.web.dispatch("/api/extract", {"website_content":"We make software", "company":"Fixture"}, self.engine)
        self.assertEqual(data["data"], {"industry":"software"})
        self.assertFalse(data["accelerated"])
        self.assertFalse(data["verified_facts"])
        self.assertEqual(Fixture.calls[-1]["format"], "json")

    def test_bad_json_rejected(self):
        Fixture.reply["response"] = "not-json"
        with self.assertRaises(BackendError):
            self.engine.extract_business_data("source", "Fixture")

    def test_validate_fixture(self):
        Fixture.reply["response"] = '{"quality_score": 4,"analysis":"missing fields"}'
        data = self.web.dispatch("/api/validate", {"data":{"company":"Fixture"}}, self.engine)
        self.assertEqual(data["quality_score"], 0.4)

    def test_bad_score_rejected(self):
        Fixture.reply["response"] = '{"quality_score": 12, "analysis":"fake"}'
        with self.assertRaises(BackendError):
            self.engine.validate_lead_quality({"company":"Fixture"})

    def test_refinement_passes(self):
        data = self.web.dispatch("/api/refine", {"data":{"industry":"software"}, "iterations":2}, self.engine)
        self.assertEqual(len(Fixture.calls), 2)
        self.assertIsNone(data["quality_improvement"])

    def test_bad_iterations(self):
        for count in (0, 4, True, "1"):
            with self.assertRaises(ValueError):
                self.engine.iterative_refinement({"name":"x"}, count)

    def test_homepage_status(self):
        with urlopen(self.origin + "/") as response:
            body = response.read().decode()
            self.assertIn("websiteText", body)
            self.assertNotIn("5.2x Faster", body)
        with urlopen(self.origin + "/api/status") as response:
            self.assertEqual(json.load(response)["speedup"], "not measured")

    def test_cross_origin_rejected(self):
        with self.assertRaises(HTTPError) as exc:
            urlopen(Request(self.origin + "/", headers={"Origin":"https://example.com"}))
        self.assertEqual(exc.exception.code, 403)

    def test_missing_model_http_failure(self):
        req = Request(self.origin + "/api/extract", json.dumps({"website_content":"fixture"}).encode(),
                      {"Content-Type":"application/json"})
        with self.assertRaises(HTTPError) as exc:
            urlopen(req)
        self.assertEqual(exc.exception.code, 503)


if __name__ == "__main__":
    unittest.main()
