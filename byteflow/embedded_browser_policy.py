"""Pure policies shared by the optional embedded browser and unit tests."""
from urllib.parse import urlsplit
import re

MAX_TABS = 12
MAX_HISTORY = 100

def web_url(text: str, *, user_entry: bool = False) -> str | None:
    """Explicit web URLs/hostnames only. Never launch external/file protocols."""
    if not isinstance(text, str):
        return None
    value = text.strip()
    if not value or len(value) > 2048 or any(ord(c) < 33 or c == "\\" for c in value):
        return None
    if user_entry and not re.match(r"^[a-z][a-z0-9+.-]*:", value, re.I):
        value = "https://" + value
    try:
        p = urlsplit(value)
        _ = p.port
        if p.scheme.lower() not in {"http", "https"} or not p.hostname or p.username is not None or p.password is not None:
            return None
        host = p.hostname.encode("idna").decode()
        if not re.fullmatch(r"[a-zA-Z0-9.:-]+", host) or "%" in host:
            return None
        return value
    except (ValueError, UnicodeError):
        return None


def safe_runtime(env: dict) -> bool:
    """Do not permit remote debugging or Chromium sandbox override."""
    return not (env.get("QTWEBENGINE_REMOTE_DEBUGGING") or
                env.get("QTWEBENGINE_DISABLE_SANDBOX") or
                env.get("QTWEBENGINE_CHROMIUM_FLAGS"))
