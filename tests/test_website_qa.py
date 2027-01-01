from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import shutil
import os
import threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import pytest
from byteflow.website_qa import TextCheck, plan_website_qa,run_website_qa
from byteflow.workspace_tools import WorkspaceError


@pytest.mark.parametrize("url", ["https://127.0.0.1:8000/","http://localhost:8000/",
 "http://example.com:8000/", "http://127.0.0.1/", "http://127.0.0.1:8000/?token=test",
 "http://user:pw@127.0.0.1:8000/", "file:///tmp/test", "http://127.0.0.1:80/",
 "http://127.0.0.1:8000/#test", "http://127.0.0.2:8000/"])
def test_url_guard(tmp_path,url):
    with pytest.raises(WorkspaceError):
        plan_website_qa(url,tmp_path)


def test_approval_path_and_selector_guard(tmp_path):
    plan=plan_website_qa("http://127.0.0.1:8080/",tmp_path)
    with pytest.raises(WorkspaceError):
        run_website_qa(plan,"wrong")
    with pytest.raises(WorkspaceError):
        run_website_qa(replace(plan,url="http://127.0.0.1:8081/"),plan.approval_sha256)
    with pytest.raises(WorkspaceError):
        plan_website_qa(plan.url,tmp_path,checks=(TextCheck("text=bad","bad"),))
    with pytest.raises(WorkspaceError):
        plan_website_qa(plan.url,tmp_path,viewports=((1,844),))
    (tmp_path/"already.png").write_bytes(b"existing")
    with pytest.raises(WorkspaceError):
        run_website_qa(plan,plan.approval_sha256)
    assert (tmp_path/"already.png").read_bytes()==b"existing"


class Handler(BaseHTTPRequestHandler):
    external_hits=0
    def do_GET(self):
        status=200
        if self.path=="/bad":
            body='<html><body><div style="width:5000px">wide</div><script>console.error("fixture");throw Error("fixture")</script><h1 id="title">Different</h1></body></html>'
        elif self.path=="/login":
            body='<html><body><input type="password"></body></html>'
        elif self.path=="/not-found":
            body='<html><body>Missing fixture</body></html>';status=404
        elif self.path=="/blocked":
            body='<html><body><img src="http://192.0.2.1:8000/nope.png"><h1 id="title">Fixture</h1></body></html>'
        elif self.path=="/favicon.ico":
            body="";status=204
        else:
            body='<html><head><meta name="viewport" content="width=device-width"></head><body style="margin:1em"><h1 id="title">Fixture</h1><button data-testid="action">Try</button><script>document.querySelector("button").onclick=()=>document.querySelector("h1").innerText="Changed";</script></body></html>'
        self.send_response(status)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())
    def log_message(self,*args):pass

@pytest.fixture(scope="module")
def local_fixture():
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown();server.server_close();thread.join(timeout=3)

@pytest.fixture
def chromium(monkeypatch):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright,Error
    from byteflow import website_qa
    executable=os.environ.get("BYTEFLOW_TEST_CHROMIUM")
    # Test-only executable override; production API has no arbitrary launcher.
    try:
        with sync_playwright() as pw:
            options={"headless":True}
            if executable: options["executable_path"]=executable
            browser=pw.chromium.launch(**options)
            browser.close()
    except Error:
        pytest.skip("Working Chromium unavailable.")
    if executable:
        monkeypatch.setattr(website_qa,"_launch_browser",
                            lambda engine,launch:engine.launch(executable_path=executable,**launch))


def test_actual_browser_qa_and_evidence(tmp_path,local_fixture,chromium):
    plan=plan_website_qa(local_fixture+"/",tmp_path,checks=(TextCheck("#title","Fixture"),TextCheck('[data-testid="action"]',"Try")))
    result=run_website_qa(plan,plan.approval_sha256)
    assert result["ok"],result
    for viewport in result["viewports"]:
        assert viewport["http_status"]==200 and not viewport["horizontal_overflow"]
        shot=viewport["screenshot"]
        assert Path(shot["path"]).parent==tmp_path
        assert sha256(Path(shot["path"]).read_bytes()).hexdigest()==shot["sha256"]


@pytest.mark.parametrize("path,field", [("/bad","page_errors"),("/not-found","http_errors"),("/blocked","blocked_requests")])
def test_actual_failure_not_marked_success(tmp_path,local_fixture,chromium,path,field):
    plan=plan_website_qa(local_fixture+path,tmp_path,viewports=((390,844),),checks=(TextCheck("#title","Fixture"),))
    result=run_website_qa(plan,plan.approval_sha256)
    assert not result["ok"]
    row=result["viewports"][0]
    assert row[field]>0
    if path=="/bad":assert row["horizontal_overflow"] and row["console_errors"]>0 and not row["text_checks"][0]["matched"]


def test_actual_sensitive_screen_no_capture(tmp_path,local_fixture,chromium):
    plan=plan_website_qa(local_fixture+"/login",tmp_path,viewports=((390,844),))
    with pytest.raises(WorkspaceError):
        run_website_qa(plan,plan.approval_sha256)
    assert list(tmp_path.iterdir())==[]
