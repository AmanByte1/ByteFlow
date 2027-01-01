"""Actual local inference transport. Ollama, not this library, manages acceleration."""
import json
from urllib.error import URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
from urllib.parse import urlsplit


class BackendError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise BackendError("Local inference server redirected the request")


class OllamaBackend:
    def __init__(self, base_url="http://127.0.0.1:11434"):
        url = urlsplit(base_url)
        if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}
                or url.username or url.password or url.path not in ("", "/")
                or url.query or url.fragment):
            raise ValueError("Ollama endpoint must be a loopback HTTP origin")
        self.base_url = base_url.rstrip("/")
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def generate(self, prompt, model, max_tokens=256, temperature=0.7,
                 timeout=60.0, json_mode=False):
        if not isinstance(prompt, str) or not prompt.strip() or not model:
            raise ValueError("A prompt and installed Ollama model are required")
        if not 1 <= max_tokens <= 8192 or not 0 <= temperature <= 2 or timeout <= 0:
            raise ValueError("Invalid generation options")
        body = {"prompt": prompt, "model": model, "stream": False,
                "options": {"num_predict": max_tokens, "temperature": temperature}}
        if json_mode:
            body["format"] = "json"
        req = Request(self.base_url + "/api/generate", json.dumps(body).encode(),
                      {"Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=timeout) as response:
                result = json.loads(response.read(4 * 1024 * 1024))
        except (URLError, OSError, ValueError) as exc:
            raise BackendError("Local Ollama inference failed; check server and installed model") from exc
        if (not isinstance(result, dict) or result.get("error") or result.get("done") is not True
                or not isinstance(result.get("response"), str) or not result["response"].strip()):
            raise BackendError("Ollama did not return a complete generation")
        return result["response"]
