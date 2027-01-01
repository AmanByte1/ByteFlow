import socket, tempfile, threading, time, pathlib
import uvicorn, httpx
from unittest.mock import Mock, patch
from playwright.sync_api import sync_playwright
from byteflow import api_server as core
from byteflow_frontend import server as frontend

def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0)); return s.getsockname()[1]
def serve(app,p):
    uv=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=p,log_level="error"))
    threading.Thread(target=uv.run,daemon=True).start()
    return uv

with tempfile.TemporaryDirectory() as temp:
    fixture=pathlib.Path(temp)/"phone.txt"
    fixture.write_text("fixture file read through real HTTP proxy")
    cp,fp=port(),port()
    fake=Mock()
    fake.run.return_value="Fixture reply: It's <img src=x onerror=alert(1)> not HTML."
    fake.chat.return_value=fake.run.return_value
    fake_history=Mock()
    fake_history.active.session_id="fixture"
    url=f"http://127.0.0.1:{fp}"
    with patch.object(frontend,"CORE_URL",f"http://127.0.0.1:{cp}"),patch.object(frontend,"_access_token","local-fixture"),patch.object(core,"get_agent",return_value=fake),patch.object(core,"get_history",return_value=fake_history),patch.object(core,"get_kb",return_value=None):
        c,f=serve(core.app,cp),serve(frontend.app,fp)
        for i in range(100):
            if c.started and f.started: break
            time.sleep(.1)
        try:
            with httpx.Client(trust_env=False,auth=("byteflow","local-fixture")) as h:
                assert httpx.get(url,trust_env=False).status_code==401
                assert h.get(url+"/status").status_code==200
                data=h.post(url+"/automate",json={"task":"read_file","args":[str(fixture)]})
                assert data.status_code==200 and data.json()["result"]==fixture.read_text()
                assert h.post(url+"/automate",json={"task":"not_real"}).status_code==404
            with sync_playwright() as pl:
                browser=pl.chromium.launch(executable_path="/tmp/chromium",headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
                page=browser.new_page(viewport={"width":390,"height":844},is_mobile=True,has_touch=True,device_scale_factor=1,http_credentials={"username":"byteflow","password":"local-fixture"})
                errors=[]; dialogs=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                page.on("dialog",lambda d:(dialogs.append(d.message),d.dismiss()))
                page.route("**/*",lambda route: route.continue_() if route.request.url.startswith(url+"/") else route.abort())
                page.goto(url)
                page.wait_for_function("document.getElementById('status-dot').classList.contains('online')")
                page.locator("#msg-input").fill("Test phone chat")
                page.locator("#send-btn").tap()
                page.get_by_text(fake.run.return_value,exact=True).wait_for()
                assert page.locator(".bubble img").count()==0
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                screenshot=str(pathlib.Path.cwd()/"ByteFlow-phone-fixture.png")
                page.screenshot(path=screenshot)
                assert not dialogs and not errors,(dialogs,errors)
                page.set_viewport_size({"width":320,"height":640})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                browser.close()
                print("PASS authenticated mobile Chromium 390x844 and 320x640, status, chat, literal output, no JS errors; real core+proxy fixture read and 404 failure. Model is mocked, no physical phone.")
        finally:
            f.should_exit=c.should_exit=True
