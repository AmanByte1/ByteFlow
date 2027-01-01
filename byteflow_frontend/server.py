"""
ByteFlow Frontend Server  (v2 — zero ByteFlow imports)
=======================================================
Thin HTTP proxy + phone UI. Does NOT import byteflow or byteflow_automator.
Instead it talks to them over HTTP.

Architecture:
  Phone browser  ──►  byteflow_frontend (this file, port 7860)
                            │
                            ▼  HTTP
                       byteflow_core API  (port 7861)
                            │
                            ├── ByteFlow Agent (brain)
                            └── byteflow_automator

byteflow_frontend is intentionally tiny: serve HTML, proxy requests,
hold WebSocket connections. That's it. ByteFlow stays lightweight.

Run both:
    python -m byteflow_frontend        # starts frontend on :7860
    python -m byteflow.api_server      # starts core API on :7861
Or together:
    python -m byteflow_frontend --with-core
"""

from __future__ import annotations
import asyncio
import json
import os
import platform
import base64
import hmac
import secrets
from pathlib import Path
from datetime import datetime
from typing import Optional

try:
    from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import HTMLResponse, JSONResponse
    from pydantic import BaseModel
    import uvicorn
    import httpx
except ImportError:
    import sys
    print(
        "\n[ByteFlow Frontend] Missing dependencies.\n"
        "Run: pip install fastapi uvicorn[standard] httpx pydantic\n"
    )
    sys.exit(1)

# ── Config ────────────────────────────────────────────────────────────────────
HERE   = Path(__file__).parent
STATIC = HERE / "static"

CORE_URL = os.environ.get("BYTEFLOW_CORE_URL", "http://localhost:7861")

# ── App ───────────────────────────────────────────────────────────────────────
app = FastAPI(title="ByteFlow Frontend", version="2.0.0", docs_url=None)

# Protect the LAN UI, which can control the user's files and terminal.
# When launching on LAN a random passphrase is printed to the local console.
_access_token = os.environ.get("BYTEFLOW_ACCESS_TOKEN", "")
_loopback_host = {"127.0.0.1", "::1", "localhost"}


def _auth_ok(headers, client_host):
    host = headers.get("host", "").lower()
    origin = headers.get("origin")
    from urllib.parse import urlsplit
    try:
        hostname = urlsplit("//" + host).hostname
    except ValueError:
        return False
    if not hostname or (origin and origin not in {f"http://{host}", f"https://{host}"}):
        return False
    if not _access_token:
        return hostname in _loopback_host and client_host in _loopback_host
    auth = headers.get("authorization", "")
    if not auth.startswith("Basic "):
        return False
    try:
        user, password = base64.b64decode(auth[6:], validate=True).decode("utf-8").split(":", 1)
        return user == "byteflow" and hmac.compare_digest(password.encode(), _access_token.encode())
    except (ValueError, UnicodeError):
        return False


@app.middleware("http")
async def protect_frontend(request: Request, call_next):
    if not _auth_ok(request.headers, request.client.host if request.client else ""):
        return JSONResponse({"ok": False, "error": "ByteFlow access requires authentication."}, 401,
                            headers={"WWW-Authenticate": 'Basic realm="ByteFlow"'})
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response

if STATIC.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

_connections: list[WebSocket] = []


# ── Request models ────────────────────────────────────────────────────────────
class ChatRequest(BaseModel):
    message: str
    mode: str = "run"

class AutomateRequest(BaseModel):
    task: str
    args: list = []
    kwargs: dict = {}

class NLAutomateRequest(BaseModel):
    goal: str


# ── Broadcast helpers ─────────────────────────────────────────────────────────
async def broadcast(event: str, data: dict):
    dead = []
    payload = {"event": event, "data": data, "ts": datetime.now().isoformat()}
    for ws in _connections:
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _connections.remove(ws)


# ── Core proxy helpers ────────────────────────────────────────────────────────
async def _core_get(path: str, **kwargs):
    async with httpx.AsyncClient(trust_env=False, timeout=120) as client:
        r = await client.get(f"{CORE_URL}{path}", **kwargs)
        return r.json()

async def _core_post(path: str, body: dict, *, with_status=False):
    async with httpx.AsyncClient(trust_env=False, timeout=120) as client:
        r = await client.post(f"{CORE_URL}{path}", json=body)
        data = r.json()
        return (data, r.status_code) if with_status else data


# ── Routes ────────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def index():
    html = STATIC / "index.html"
    return HTMLResponse(html.read_text(encoding="utf-8") if html.exists() else "<h1>ByteFlow</h1>")


@app.get("/status")
@app.get("/api/status")
async def status():
    try:
        core = await _core_get("/status")
        core["frontend"] = "online"
        core["core_url"] = CORE_URL
        return core
    except Exception:
        return {
            "frontend": "online",
            "core": "offline",
            "core_url": CORE_URL,
            "hint": f"Start ByteFlow core: python -m byteflow.api_server",
        }


@app.post("/chat")
@app.post("/api/chat")
async def chat(req: ChatRequest):
    await broadcast("thinking", {"message": req.message})
    try:
        data, status_code = await _core_post("/chat", {"message": req.message, "mode": req.mode}, with_status=True)
        await broadcast("response", data)
        return JSONResponse(data, status_code=status_code)
    except Exception as e:
        await broadcast("error", {"message": str(e)})
        return JSONResponse({"error": str(e), "hint": "Is ByteFlow core running?"}, 503)


@app.post("/automate")
@app.post("/api/automate")
async def automate(req: AutomateRequest):
    await broadcast("automating", {"task": req.task})
    try:
        data, status_code = await _core_post("/automate", {"task": req.task, "args": req.args, "kwargs": req.kwargs}, with_status=True)
        await broadcast("automate_result", data)
        return JSONResponse(data, status_code=status_code)
    except Exception as e:
        return JSONResponse({"error": str(e)}, 503)


@app.post("/automate/nl")
@app.post("/api/automate/nl")
async def automate_nl(req: NLAutomateRequest):
    await broadcast("automating", {"goal": req.goal})
    try:
        data, status_code = await _core_post("/automate/nl", {"goal": req.goal}, with_status=True)
        await broadcast("automate_result", data)
        return JSONResponse(data, status_code=status_code)
    except Exception as e:
        return JSONResponse({"error": str(e)}, 503)


@app.get("/tasks")
@app.get("/api/tasks")
async def tasks(category: Optional[str] = None):
    try:
        params = {"category": category} if category else {}
        return await _core_get("/tasks", params=params)
    except Exception:
        return {"tasks": [], "total": 0}


@app.get("/api/memory")
async def memory(n: int = 20):
    try:
        return await _core_get("/memory", params={"n": n})
    except Exception:
        return {"history": []}


@app.get("/api/profile")
async def profile():
    try:
        return await _core_get("/profile")
    except Exception:
        return {"facts": []}


# The dashboard contains private goals; disable it entirely while LAN sharing is active.
@app.get("/dashboard", response_class=HTMLResponse)
async def task_dashboard_page(request: Request):
    if request.client is None or request.client.host not in _loopback_host or _access_token:
        return HTMLResponse("The task dashboard is local-only.", status_code=403)
    return HTMLResponse((STATIC / "dashboard.html").read_text(encoding="utf-8"))


@app.get("/api/dashboard/tasks")
async def task_dashboard_proxy(request: Request):
    if request.client is None or request.client.host not in _loopback_host or _access_token:
        return JSONResponse({"ok": False, "error": "The task dashboard is local-only."}, 403)
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            result = await client.get(f"{CORE_URL}/dashboard/tasks")
            result.raise_for_status()
            return result.json()
    except (httpx.HTTPError, ValueError):
        return JSONResponse({"ok": False, "error": "Task history is unavailable."}, 503)


# Browser Lab: local-only even if other ByteFlow features are available over LAN.
@app.get("/browser",response_class=HTMLResponse)
async def browser_lab(request: Request):
    if request.client is None or request.client.host not in _loopback_host or _access_token:
        return HTMLResponse("Browser Lab is only available on the local computer.",status_code=403)
    return HTMLResponse((STATIC/"browser.html").read_text(encoding="utf-8"))

@app.get("/api/browser/status")
async def browser_status_proxy(request: Request):
    if request.client is None or request.client.host not in _loopback_host or _access_token:
        return JSONResponse({"ok":False,"error":"Browser Lab is local-only."},403)
    return await _get("/browser/status")

@app.post("/api/browser/{operation}")
async def browser_proxy(operation: str,request: Request):
    if request.client is None or request.client.host not in _loopback_host or _access_token:
        return JSONResponse({"ok":False,"error":"Browser Lab is local-only."},403)
    if operation not in {"open","snapshot","screenshot","propose","action","close"}:
        return JSONResponse({"ok":False,"error":"Unknown browser operation."},404)
    return await _post("/browser/"+operation,await request.json())


# ── WebSocket ─────────────────────────────────────────────────────────────────
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not _auth_ok(ws.headers, ws.client.host if ws.client else ""):
        await ws.close(code=1008)
        return
    await ws.accept()
    _connections.append(ws)
    await ws.send_json({"event": "connected", "data": {}, "ts": datetime.now().isoformat()})
    try:
        while True:
            data = await ws.receive_json()
            event = data.get("event")
            if event == "chat":
                body = data.get("data", {})
                await broadcast("thinking", {"message": body.get("message", "")})
                try:
                    result = await _core_post("/chat", body)
                    await ws.send_json({"event": "response", "data": result, "ts": datetime.now().isoformat()})
                except Exception as e:
                    await ws.send_json({"event": "error", "data": {"message": str(e)}, "ts": datetime.now().isoformat()})
            elif event == "ping":
                await ws.send_json({"event": "pong", "data": {}, "ts": datetime.now().isoformat()})
    except WebSocketDisconnect:
        if ws in _connections:
            _connections.remove(ws)


# ── Launcher ──────────────────────────────────────────────────────────────────
def get_local_ip() -> str:
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]; s.close(); return ip
    except Exception:
        return "127.0.0.1"


def print_qr(url: str):
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except ImportError:
        print("  (pip install qrcode to get a QR code here)")


def start_server(host="127.0.0.1", port=7860, core_url="http://localhost:7861",
                 open_browser=False, with_core=False, model=None, provider="ollama", enable_browser=False):
    global CORE_URL, _access_token
    from urllib.parse import urlsplit
    target = urlsplit(core_url)
    if target.scheme != "http" or target.hostname not in _loopback_host or target.username or target.password or target.query or target.fragment or target.path not in {"", "/"}:
        raise ValueError("Core URL must be a local HTTP origin.")
    if enable_browser and (host not in _loopback_host or provider != "ollama"):
        raise ValueError("Browser Lab is local-only and requires Ollama.")
    CORE_URL = core_url.rstrip("/")
    if host not in _loopback_host and not _access_token:
        _access_token = secrets.token_urlsafe(24)
        print("\nLAN login: byteflow / " + _access_token)
        print("Use only on a trusted private network; plain HTTP is not encrypted.\n")

    ip = get_local_ip() if host not in _loopback_host else "127.0.0.1"
    phone_url = f"http://{ip}:{port}"

    print("\n" + "=" * 52)
    print("  ByteFlow Frontend  (lightweight proxy)")
    print("=" * 52)
    if host not in _loopback_host:
        print(f"  Phone URL : {phone_url}")
    print(f"  Local     : http://localhost:{port}")
    print(f"  Core API  : {core_url}")
    print("=" * 52)
    print()

    child = None
    try:
        if with_core:
            import subprocess, sys, socket, time
            core_port = target.port or 80
            # Do not attach to or stop a pre-existing process.
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.5)
                if probe.connect_ex(("127.0.0.1", core_port)) == 0:
                    raise RuntimeError(f"Core port {core_port} is already in use. Choose another --core-port.")
            child = subprocess.Popen(
                [sys.executable, "-m", "byteflow.api_server", "--port", str(core_port),
                 "--provider", provider] + (["--model", model] if model else []) + (["--browser"] if enable_browser else []),
            )
            deadline = time.monotonic() + 20
            with httpx.Client(trust_env=False, timeout=1) as client:
                while time.monotonic() < deadline:
                    if child.poll() is not None:
                        raise RuntimeError("ByteFlow core exited before it was ready. Run byteflow doctor.")
                    try:
                        response = client.get(f"{CORE_URL}/health")
                        if response.status_code == 200 and response.json().get("ok") is True:
                            break
                    except (httpx.HTTPError, ValueError):
                        pass
                    time.sleep(0.2)
                else:
                    raise RuntimeError("ByteFlow core did not become ready within 20 seconds. Run byteflow doctor.")
            print(f"  Core ready: {core_url}")

        if host not in _loopback_host:
            print("  Scan with your phone:\n")
            print_qr(phone_url)
            print()
        if open_browser:
            import webbrowser
            webbrowser.open(f"http://localhost:{port}")

        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


# ══════════════════════════════════════════════════════════════════════════════
# PROXY ROUTES — Phase 3 & 4 features
# All these forward to the core API
# ══════════════════════════════════════════════════════════════════════════════

# Voice
@app.post("/voice")
async def voice(request: Request):
    body = await request.json()
    return await _post("/voice", body)

# Files
@app.post("/files")
async def files(request: Request):
    body = await request.json()
    return await _post("/files", body)

@app.get("/files/browse")
async def files_browse(path: str = "~"):
    from urllib.parse import urlencode
    return await _get("/files/browse?" + urlencode({"path": path}))

# Code assistant
@app.post("/code")
async def code(request: Request):
    body = await request.json()
    return await _post("/code", body)

# Scheduler
@app.post("/schedule")
async def schedule(request: Request):
    body = await request.json()
    return await _post("/schedule", body)

@app.get("/schedule")
async def schedule_list():
    return await _get("/schedule")

@app.get("/schedule/{task_id}")
async def schedule_get(task_id: str):
    return await _get(f"/schedule/{task_id}")

@app.delete("/schedule/{task_id}")
async def schedule_delete(task_id: str):
    async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
        r = await c.delete(f"{CORE_URL}/schedule/{task_id}")
        return r.json()

# Plugin marketplace
@app.get("/plugins")
async def plugins(q: str = "", tag: str = ""):
    return await _get(f"/plugins?q={q}&tag={tag}")

@app.get("/plugins/installed")
async def plugins_installed():
    return await _get("/plugins/installed")

@app.post("/plugins/install")
async def plugin_install(request: Request):
    body = await request.json()
    return await _post("/plugins/install", body)

@app.post("/plugins/uninstall")
async def plugin_uninstall(request: Request):
    body = await request.json()
    return await _post("/plugins/uninstall", body)

@app.post("/plugins/toggle")
async def plugin_toggle(request: Request):
    body = await request.json()
    return await _post("/plugins/toggle", body)

@app.post("/plugins/create")
async def plugin_create(request: Request):
    body = await request.json()
    return await _post("/plugins/create", body)

# Devices
@app.get("/devices")
async def devices():
    return await _get("/devices")

@app.post("/devices/register")
async def device_register(request: Request):
    body = await request.json()
    return await _post("/devices/register", body)

@app.post("/devices/heartbeat")
async def device_heartbeat(request: Request):
    body = await request.json()
    return await _post("/devices/heartbeat", body)

@app.get("/devices/url")
async def device_url():
    return await _get("/devices/url")

@app.get("/devices/count")
async def device_count():
    return await _get("/devices/count")

# Memory
@app.get("/memory")
async def memory_get():
    return await _get("/memory")

@app.post("/memory")
async def memory_post(request: Request):
    body = await request.json()
    return await _post("/memory", body)

@app.delete("/memory")
async def memory_delete():
    async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
        r = await c.delete(f"{CORE_URL}/memory")
        return r.json()

# Models
@app.get("/models")
async def models_list():
    return await _get("/models")


async def _get(path: str):
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=30) as c:
            r = await c.get(f"{CORE_URL}{path}")
            return r.json()
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, 503)


async def _post(path: str, body: dict):
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=120) as c:
            r = await c.post(f"{CORE_URL}{path}", json=body)
            return r.json()
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, 503)



# Phase 1 proxy routes
@app.get("/settings")
async def settings_get(): return await _get("/settings")

@app.post("/settings")
async def settings_post(request: Request):
    return await _post("/settings", await request.json())

@app.post("/settings/reset")
async def settings_reset(request: Request):
    return await _post("/settings/reset", await request.json())

@app.get("/settings/shortcuts")
async def shortcuts_get(): return await _get("/settings/shortcuts")

@app.post("/settings/shortcuts")
async def shortcuts_post(request: Request):
    return await _post("/settings/shortcuts", await request.json())

@app.delete("/settings/shortcuts/{sid}")
async def shortcut_del(sid: str):
    async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
        r = await c.delete(f"{CORE_URL}/settings/shortcuts/{sid}")
        return r.json()

@app.post("/settings/shortcuts/{sid}/run")
async def shortcut_run(sid: str):
    return await _post(f"/settings/shortcuts/{sid}/run", {})

@app.get("/history")
async def history_list(): return await _get("/history")

@app.get("/history/active")
async def history_active(): return await _get("/history/active")

@app.post("/history/new")
async def history_new(): return await _post("/history/new", {})

@app.post("/history/search")
async def history_search(request: Request):
    return await _post("/history/search", await request.json())

@app.get("/history/{sid}")
async def history_get(sid: str): return await _get(f"/history/{sid}")

@app.post("/history/{sid}/switch")
async def history_switch(sid: str): return await _post(f"/history/{sid}/switch", {})

@app.post("/history/{sid}/rename")
async def history_rename(sid: str, request: Request):
    return await _post(f"/history/{sid}/rename", await request.json())

@app.post("/history/{sid}/pin")
async def history_pin(sid: str): return await _post(f"/history/{sid}/pin", {})

@app.delete("/history/{sid}")
async def history_del(sid: str):
    async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
        r = await c.delete(f"{CORE_URL}/history/{sid}")
        return r.json()

@app.delete("/history")
async def history_clear():
    async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
        r = await c.delete(f"{CORE_URL}/history")
        return r.json()

# Phase 2 proxy routes
@app.get("/watch/alerts")
async def p2_watch_alerts(unread_only: bool = False, limit: int = 50):
    return await _get(f"/watch/alerts?unread_only={unread_only}&limit={limit}")

@app.post("/watch/alerts/read")
async def p2_watch_read(request: Request):
    return await _post("/watch/alerts/read", await request.json())

@app.delete("/watch/alerts")
async def p2_watch_clear():
    async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
        r = await c.delete(f"{CORE_URL}/watch/alerts")
        return r.json()

@app.get("/watch/rules")
async def p2_watch_rules(): return await _get("/watch/rules")

@app.post("/watch/rules")
async def p2_watch_add(request: Request):
    return await _post("/watch/rules", await request.json())

@app.delete("/watch/rules/{rule_id}")
async def p2_watch_del(rule_id: str):
    async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
        r = await c.delete(f"{CORE_URL}/watch/rules/{rule_id}")
        return r.json()

@app.post("/watch/rules/{rule_id}/toggle")
async def p2_watch_toggle(rule_id: str):
    return await _post(f"/watch/rules/{rule_id}/toggle", {})

@app.post("/watch/rules/{rule_id}/trigger")
async def p2_watch_trigger(rule_id: str):
    return await _post(f"/watch/rules/{rule_id}/trigger", {})

@app.post("/terminal")
async def p2_terminal(request: Request):
    return await _post("/terminal", await request.json())

@app.get("/terminal/cwd")
async def p2_terminal_cwd(): return await _get("/terminal/cwd")

# Phase 3 proxy routes - Integrations, KB, Workflows
@app.get("/integrations")
async def p3_ig(): return await _get("/integrations")

@app.post("/integrations/email/send")
async def p3_email(request: Request): return await _post("/integrations/email/send", await request.json())

@app.get("/integrations/email/inbox")
async def p3_inbox(n: int = 10): return await _get(f"/integrations/email/inbox?n={n}")

@app.post("/integrations/telegram/send")
async def p3_tg(request: Request): return await _post("/integrations/telegram/send", await request.json())

@app.get("/integrations/telegram/updates")
async def p3_tg_upd(limit: int = 10): return await _get(f"/integrations/telegram/updates?limit={limit}")

@app.post("/integrations/slack/send")
async def p3_slack(request: Request): return await _post("/integrations/slack/send", await request.json())

@app.post("/integrations/whatsapp/send")
async def p3_wa(request: Request): return await _post("/integrations/whatsapp/send", await request.json())

@app.get("/kb")
async def p3_kb(): return await _get("/kb")

@app.post("/kb/add")
async def p3_kb_add(request: Request): return await _post("/kb/add", await request.json())

@app.post("/kb/search")
async def p3_kb_search(request: Request): return await _post("/kb/search", await request.json())

@app.post("/kb/ask")
async def p3_kb_ask(request: Request): return await _post("/kb/ask", await request.json())

@app.delete("/kb/source")
async def p3_kb_rm(request: Request):
    async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
        r = await c.delete(f"{CORE_URL}/kb/source", json=await request.json())
        return r.json()

@app.delete("/kb")
async def p3_kb_clear():
    async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
        r = await c.delete(f"{CORE_URL}/kb")
        return r.json()

@app.get("/workflows")
async def p3_wf(): return await _get("/workflows")

@app.post("/workflows")
async def p3_wf_create(request: Request): return await _post("/workflows", await request.json())

@app.get("/workflows/{wid}")
async def p3_wf_get(wid: str): return await _get(f"/workflows/{wid}")

@app.delete("/workflows/{wid}")
async def p3_wf_del(wid: str):
    async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
        r = await c.delete(f"{CORE_URL}/workflows/{wid}")
        return r.json()

@app.post("/workflows/{wid}/toggle")
async def p3_wf_toggle(wid: str): return await _post(f"/workflows/{wid}/toggle", {})

@app.post("/workflows/{wid}/run")
async def p3_wf_run(wid: str): return await _post(f"/workflows/{wid}/run", {})
