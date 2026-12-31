"""Optional NVIDIA-hosted chat completion provider for ByteFlow's sync Agent.

The key is read from the environment, never from a command-line flag.
No request is made until generate() is called.
"""
from __future__ import annotations

import json
import os
import socket
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler

NVIDIA_CHAT_URL = "https://integrate.api.nvidia.com/v1/chat/completions"


class NVIDIAProviderError(RuntimeError):
    """Safe, user-facing provider error; never contains upstream bodies."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Do not send API credentials to a redirected host.


class NVIDIAProvider:
    def __init__(self, model=None, num_predict=2048, timeout=60, *, transport=None):
        self.model = model or os.environ.get("NVIDIA_MODEL")
        self.num_predict = num_predict
        self.timeout = timeout
        self._key = os.environ.get("NVIDIA_API_KEY", "").strip()
        if not self._key:
            raise NVIDIAProviderError("Set NVIDIA_API_KEY in your local environment.")
        if any(c in self._key for c in "\r\n"):
            raise NVIDIAProviderError("NVIDIA_API_KEY is invalid.")
        if not isinstance(self.model, str) or not self.model.strip():
            raise NVIDIAProviderError("Specify an NVIDIA model with --model or NVIDIA_MODEL.")
        self.model = self.model.strip()
        if not isinstance(num_predict, int) or not 1 <= num_predict <= 32768:
            raise ValueError("num_predict must be between 1 and 32768")
        if not 1 <= timeout <= 300:
            raise ValueError("timeout must be between 1 and 300 seconds")
        self._transport = transport or build_opener(_NoRedirect()).open

    def generate(self, prompt: str) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("A nonempty prompt is required")
        payload = {"model": self.model, "messages": [{"role": "user", "content": prompt}],
                   "max_tokens": self.num_predict, "stream": False}
        req = Request(NVIDIA_CHAT_URL, data=json.dumps(payload).encode("utf-8"),
                      headers={"Authorization": f"Bearer {self._key}",
                               "Content-Type": "application/json", "Accept": "application/json"},
                      method="POST")
        try:
            with self._transport(req, timeout=self.timeout) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise NVIDIAProviderError("NVIDIA returned an oversized response.")
            data = json.loads(raw)
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise NVIDIAProviderError("NVIDIA returned no text response.")
            # If an upstream proxy accidentally echoes credentials, redact them.
            return content.replace(self._key, "[REDACTED]")
        except HTTPError as exc:
            messages = {401: "NVIDIA authentication failed. Check your API key.",
                        403: "NVIDIA access denied. Check your key and model access.",
                        404: "NVIDIA model or endpoint was not found.",
                        429: "NVIDIA rate limit reached. Try again later."}
            raise NVIDIAProviderError(messages.get(exc.code, f"NVIDIA request failed (HTTP {exc.code}).")) from None
        except (TimeoutError, socket.timeout):
            raise NVIDIAProviderError("NVIDIA request timed out.") from None
        except URLError as exc:
            msg = "NVIDIA request timed out." if isinstance(exc.reason, (TimeoutError, socket.timeout)) else "Cannot connect to NVIDIA."
            raise NVIDIAProviderError(msg) from None
        except (ValueError, KeyError, IndexError, TypeError):
            raise NVIDIAProviderError("NVIDIA returned an invalid response.") from None

    def __repr__(self):
        return f"NVIDIAProvider(model={self.model!r})"
