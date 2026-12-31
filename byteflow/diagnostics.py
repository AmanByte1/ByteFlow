"""Fast, local-only onboarding checks; no downloads, inference or key output."""
from __future__ import annotations
import importlib
import importlib.util
import json
import os
from urllib.parse import urlsplit
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler
from .model_registry import resolve_model


def installed_model(requested: str, available: list[str]) -> str | None:
    """Match a precise model or alias, never another model merely containing its name."""
    requested = resolve_model(requested)
    if requested in available:
        return requested
    if ":" not in requested.rsplit("/", 1)[-1] and requested + ":latest" in available:
        return requested + ":latest"
    return None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def probe_ollama_models(timeout=2):
    """Read Ollama's documented /api/tags endpoint on loopback only."""
    value = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    value = value if "://" in value else "http://" + value
    url = urlsplit(value)
    if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or url.username or url.password or url.query or url.fragment or url.path not in {"", "/"}):
        raise ValueError("OLLAMA_HOST is not a supported loopback HTTP origin; doctor will not contact a remote server.")
    host = f"[{url.hostname}]" if url.hostname == "::1" else url.hostname
    endpoint = f"http://{host}:{url.port or 11434}/api/tags"
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    with opener.open(endpoint, timeout=timeout) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Model list response is too large.")
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise ValueError("Ollama did not return a model list.")
    return sorted({item.get("model") or item.get("name") for item in data["models"]
                   if isinstance(item, dict) and isinstance(item.get("model") or item.get("name"), str)})


def check_ollama_client():
    """Detect missing SDK vs. installed-but-unusable SDK without inference."""
    if importlib.util.find_spec("ollama") is None:
        return False, 'Install: python -m pip install -e ".[ollama]"'
    try:
        importlib.import_module("ollama")
    except (ImportError, ValueError, OSError):
        return False, 'Ollama client is installed but cannot initialize. Reinstall the ollama extra and check HTTP proxy settings (SOCKS proxies may need httpx[socks]).'
    return True, "Installed and importable"


def check_setup(provider="ollama", model=None, ui=False):
    """Return only actionable status; never expose credential values."""
    checks = []
    def add(name, ok, detail):
        checks.append({"name": name, "ok": ok, "detail": detail})
    selected = model or (os.environ.get("NVIDIA_MODEL") if provider == "nvidia" else "llama3")
    if provider == "nvidia":
        add("NVIDIA API key", bool(os.environ.get("NVIDIA_API_KEY", "").strip()),
            "Configured (not displayed or tested)" if os.environ.get("NVIDIA_API_KEY", "").strip()
            else "Set NVIDIA_API_KEY securely in your environment.")
        add("NVIDIA model", bool(selected and selected.strip()), "Configured (not tested)" if selected and selected.strip()
            else "Set NVIDIA_MODEL or pass --model using a model ID from your account.")
    else:
        sdk, detail = check_ollama_client()
        add("Ollama Python client", sdk, detail)
        try:
            available = probe_ollama_models()
            add("Ollama server", True, "Local server responded")
            matched = installed_model(selected, available)
            add("Requested Ollama model", matched is not None, f"Ready: {matched}" if matched else
                f"Not installed: {resolve_model(selected)}. Install it with ollama pull {resolve_model(selected)} or choose --model from installed models.")
            if available:
                add("Installed models", True, ", ".join(available))
        except (ValueError, OSError, TimeoutError):
            add("Ollama server", False, "Cannot verify the loopback Ollama server. Check OLLAMA_HOST, install Ollama and run ollama serve, then retry.")
    if ui:
        missing = [name for name in ("fastapi", "uvicorn", "httpx", "pydantic") if importlib.util.find_spec(name) is None]
        add("Web interface dependencies", not missing, "Installed" if not missing else
            'Install: python -m pip install -e ".[server]" (missing: ' + ", ".join(missing) + ")")
    return {"ok": all(c["ok"] for c in checks), "provider": provider, "ui": ui, "checks": checks}
