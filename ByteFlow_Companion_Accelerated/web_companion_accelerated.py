"""Loopback-only local Ollama companion; speedups are not assumed."""
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import sys
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "LocalAI-Accelerator"))
from local_ai_accelerator import ByteFlowConfig, ByteFlowAcceleratorPipeline, BackendError

pipeline = ByteFlowAcceleratorPipeline(ByteFlowConfig(model=os.getenv("BYTEFLOW_OLLAMA_MODEL", "")))
activity_log = deque(maxlen=100)


def dispatch(path, data, engine=pipeline.inference):
    """API logic separated so validation and failure paths are independently testable."""
    if not isinstance(data, dict):
        raise ValueError("JSON object required")
    start = time.monotonic()
    if path == "/api/extract":
        content = data.get("website_content")
        url = data.get("url", "")
        if not isinstance(url, str) or len(url) > 500:
            raise ValueError("Invalid URL label")
        result = engine.extract_business_data(content, data.get("company", ""))
        payload = {"url": url, "company": data.get("company", ""), "data": result["extracted_data"]}
    elif path == "/api/validate":
        business = data.get("data")
        if not isinstance(business, dict) or not business:
            raise ValueError("Nonempty business data required")
        result = engine.validate_lead_quality(business)
        payload = {"quality_score": result["quality_score"] / 10,
                   "analysis": result["analysis"], "status": "model_assessment",
                   "refined_data": business}
    elif path == "/api/refine":
        business = data.get("data")
        if not isinstance(business, dict) or not business:
            raise ValueError("Nonempty business data required")
        result = engine.iterative_refinement(business, data.get("iterations", 1))
        payload = {"original": business, "refined": result["refined_data"],
                   "iterations": len(result["refinement_history"]), "quality_improvement": None}
    else:
        raise ValueError("Unknown API route")
    payload.update(accelerated=False, time=round(time.monotonic() - start, 3),
                   backend="ollama", verified_facts=False)
    activity_log.append({"action": path.rsplit("/", 1)[-1], "time": datetime.now().isoformat()})
    return payload


class Handler(BaseHTTPRequestHandler):
    def _allowed(self):
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        port = self.server.server_port
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        return host in hosts and (origin is None or origin == "http://" + host)

    def _send(self, code, data, kind="application/json"):
        body = json.dumps(data).encode() if kind == "application/json" else data
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._allowed():
            return self._send(403, {"error": "Loopback same-origin access only"})
        if self.path == "/":
            return self._send(200, (ROOT / "companion_accelerated.html").read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/status":
            return self._send(200, {"status": "running", "mode": "local_ollama",
                                    "model": pipeline.inference.config.model or None,
                                    "speedup": "not measured", "activities": len(activity_log)})
        if self.path == "/api/activity":
            return self._send(200, {"activities": list(activity_log), "accelerated_mode": False})
        return self._send(404, {"error": "Not found"})

    def do_POST(self):
        if not self._allowed():
            return self._send(403, {"error": "Loopback same-origin access only"})
        if self.path not in {"/api/extract", "/api/validate", "/api/refine"}:
            return self._send(404, {"error": "Not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json" or not 0 < length <= 65536:
                raise ValueError("JSON payload required (up to 64 KB)")
            data = json.loads(self.rfile.read(length))
            return self._send(200, dispatch(self.path, data))
        except (ValueError, TypeError) as exc:
            return self._send(400, {"error": str(exc)})
        except BackendError as exc:
            return self._send(503, {"error": str(exc)})
        except Exception:
            return self._send(500, {"error": "Unexpected local server error"})


if __name__ == "__main__":
    print("ByteFlow local companion: http://127.0.0.1:5000")
    print("Set BYTEFLOW_OLLAMA_MODEL to an installed Ollama model; acceleration is not measured.")
    ThreadingHTTPServer(("127.0.0.1", 5000), Handler).serve_forever()
