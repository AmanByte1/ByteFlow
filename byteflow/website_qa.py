"""Read-only local project webpage QA with exact plan review and screenshot evidence."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

from .code_review import CodeProject, _identity, _is_link, SENSITIVE_TEXT
from .workspace_tools import WorkspaceError

DEFAULT_VIEWPORTS=((390,844),(1280,800))
MAX_SCREENSHOT=8*1024*1024
SELECTOR=re.compile(r'(?:#[A-Za-z][A-Za-z0-9_-]{0,63}|\[data-testid="[A-Za-z][A-Za-z0-9_-]{0,63}"\])\Z')


def _local_origin(url):
    if not isinstance(url,str) or len(url)>512 or any(ord(c)<33 or c=="\\" for c in url):
        raise WorkspaceError("Provide an explicit local HTTP project URL.")
    try:
        value=urlsplit(url)
        if (value.scheme!="http" or value.hostname not in {"127.0.0.1","::1"}
                or value.username is not None or value.password is not None
                or value.port is None or value.port < 1024 or value.query or value.fragment):
            raise ValueError
        host="[::1]" if value.hostname=="::1" else "127.0.0.1"
        if value.netloc != f"{host}:{value.port}": raise ValueError
        return f"http://{host}:{value.port}"
    except ValueError:
        raise WorkspaceError("Use an isolated project HTTP URL on 127.0.0.1 or [::1], explicit port 1024–65535, no credentials/query/fragment.") from None


@dataclass(frozen=True)
class TextCheck:
    selector:str
    expected:str


@dataclass(frozen=True)
class WebsiteQAPlan:
    url:str
    viewports:tuple[tuple[int,int],...]
    checks:tuple[TextCheck,...]
    evidence_dir:str
    evidence_identity:tuple[int,int]
    approval_sha256:str


def _hash(plan):
    raw=json.dumps([plan.url,plan.viewports,[(c.selector,c.expected) for c in plan.checks],
                    plan.evidence_dir,plan.evidence_identity],ensure_ascii=False,separators=(",",":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _validated(url,viewports,checks):
    _local_origin(url)
    if not isinstance(viewports,(tuple,list)) or not 1<=len(viewports)<=4:
        raise WorkspaceError("Select one to four viewports.")
    result=[]
    for item in viewports:
        if not isinstance(item,(tuple,list)) or len(item)!=2 or any(type(v) is not int or not 240<=v<=1920 for v in item):
            raise WorkspaceError("Each viewport dimension must be 240–1920 pixels.")
        result.append(tuple(item))
    if len(set(result))!=len(result):
        raise WorkspaceError("Viewport list contains duplicates.")
    if not isinstance(checks,(tuple,list)) or len(checks)>12:
        raise WorkspaceError("At most twelve exact text checks.")
    for check in checks:
        if (not isinstance(check,TextCheck) or not isinstance(check.selector,str)
                or not SELECTOR.fullmatch(check.selector) or not isinstance(check.expected,str)
                or not check.expected or len(check.expected)>250
                or any(ord(c)<32 for c in check.expected) or SENSITIVE_TEXT.search(check.expected)):
            raise WorkspaceError("Use a simple #id or data-testid selector and a bounded literal expected text.")
    return tuple(result),tuple(checks)


def plan_website_qa(url,evidence_dir,viewports=DEFAULT_VIEWPORTS,checks=()):
    viewports,checks=_validated(url,viewports,checks)
    scope=CodeProject(evidence_dir)
    if any(scope.root.iterdir()):
        raise WorkspaceError("Select an empty screenshot evidence directory.")
    draft=WebsiteQAPlan(url,viewports,checks,str(scope.root),scope._root_id,"")
    return WebsiteQAPlan(draft.url,draft.viewports,draft.checks,draft.evidence_dir,
                         draft.evidence_identity,_hash(draft))


def _save(scope,name,raw):
    if not isinstance(raw,bytes) or len(raw)>MAX_SCREENSHOT or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise WorkspaceError("Screenshot is too large or not a valid PNG.")
    if not re.fullmatch(r"website-qa-[a-f0-9]{12}-\d+x\d+\.png",name):
        raise WorkspaceError("Unexpected evidence filename.")
    if _identity(scope.root.lstat())!=scope._root_id or _is_link(scope.root.lstat()):
        raise WorkspaceError("Evidence directory changed.")
    fd=scope._parent_fd(name)
    try:
        flags=os.O_WRONLY|os.O_EXCL|os.O_CREAT|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0)
        path=scope.root/name
        output=os.open(name,flags,0o600,dir_fd=fd) if fd is not None else os.open(path,flags,0o600)
        with os.fdopen(output,"wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        flags=os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0)
        source=os.open(name,flags,dir_fd=fd) if fd is not None else os.open(path,flags)
        with os.fdopen(source,"rb") as handle:
            result=handle.read(MAX_SCREENSHOT+1)
        if result!=raw:
            raise WorkspaceError("Screenshot verification failed; inspect the evidence folder.")
        return {"path":str(path),"sha256":hashlib.sha256(result).hexdigest(),"bytes":len(result)}
    finally:
        if fd is not None:os.close(fd)


def _launch_browser(chromium, launch):
    return chromium.launch(**launch)


def run_website_qa(plan,approved_sha256):
    """Run approved navigational/read-only checks; never accept arbitrary scripts."""
    if not isinstance(plan,WebsiteQAPlan):
        raise WorkspaceError("Expected a website QA plan.")
    _validated(plan.url,plan.viewports,plan.checks)
    if _hash(plan)!=plan.approval_sha256 or approved_sha256!=plan.approval_sha256:
        raise WorkspaceError("Approve the exact website QA plan hash.")
    evidence=CodeProject(plan.evidence_dir)
    if evidence._root_id!=plan.evidence_identity or any(evidence.root.iterdir()):
        raise WorkspaceError("Evidence directory changed or is not empty.")
    allowed=_local_origin(plan.url)
    try:
        from playwright.sync_api import sync_playwright,Error as PlaywrightError
    except ImportError:
        raise WorkspaceError("Playwright Chromium is required; install it explicitly before running QA.") from None
    results=[]
    try:
        with sync_playwright() as pw:
            launch={"headless":True,"args":["--disable-background-networking","--disable-quic",
                    "--no-proxy-server","--host-resolver-rules=MAP * ~NOTFOUND",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]}
            browser=_launch_browser(pw.chromium,launch)
            try:
                for width,height in plan.viewports:
                    row={"viewport":[width,height],"http_status":None,"http_errors":0,
                         "console_errors":0,"page_errors":0,"blocked_requests":0,
                         "horizontal_overflow":None,"text_checks":[],"screenshot":None}
                    context=browser.new_context(viewport={"width":width,"height":height},
                                                accept_downloads=False,service_workers="block")
                    try:
                        def route_request(route):
                            try:
                                same=_local_origin(route.request.url)==allowed
                            except (WorkspaceError,ValueError):
                                same=False
                            if same and route.request.method in {"GET","HEAD"}:
                                # Never follow an approved origin's redirects to another host.
                                try:
                                    fetched=route.fetch(max_redirects=0,timeout=10000)
                                    try:
                                        if 300<=fetched.status<400:
                                            row["blocked_requests"]+=1;route.abort()
                                        else:
                                            route.fulfill(response=fetched)
                                    finally:
                                        fetched.dispose()
                                except PlaywrightError:
                                    row["blocked_requests"]+=1;route.abort()
                            else:
                                row["blocked_requests"]+=1;route.abort()
                        context.route("**/*",route_request)
                        if not hasattr(context,"route_web_socket"):
                            raise WorkspaceError("Playwright version must support blocking WebSockets.")
                        def block_socket(ws):
                            row["blocked_requests"]+=1;ws.close()
                        context.route_web_socket("**/*",block_socket)
                        page=context.new_page()
                        page.set_default_timeout(5000)
                        def console(msg):
                            if msg.type=="error":row["console_errors"]+=1
                        def page_error(_):row["page_errors"]+=1
                        def response(resp):
                            if resp.status>=400:row["http_errors"]+=1
                        page.on("console",console);page.on("pageerror",page_error);page.on("response",response)
                        page.on("popup",lambda popup:popup.close())
                        page.on("dialog",lambda dialog:dialog.dismiss())
                        nav=page.goto(plan.url,wait_until="load",timeout=15000)
                        if nav is None or _local_origin(page.url)!=allowed:
                            raise WorkspaceError("Website did not remain on the approved local project origin.")
                        row["http_status"]=nav.status
                        # Fixed read-only DOM expressions, not model-provided JavaScript.
                        sensitive=page.locator('iframe,input[type="password"],input[type="file"],input[autocomplete*="cc-"],input[autocomplete="one-time-code"]').count()
                        visible=page.locator("body").inner_text(timeout=5000)[:50000]
                        if sensitive or SENSITIVE_TEXT.search(visible):
                            raise WorkspaceError("Potential credential screen refused; no screenshot saved.")
                        row["horizontal_overflow"]=page.evaluate("Math.max(document.documentElement.scrollWidth,document.body.scrollWidth)>window.innerWidth+1")
                        for check in plan.checks:
                            locator=page.locator(check.selector)
                            matched=(locator.count()==1 and locator.is_visible()
                                     and locator.inner_text(timeout=3000).strip()==check.expected)
                            row["text_checks"].append({"selector":check.selector,"matched":matched})
                        if _local_origin(page.url)!=allowed:
                            raise WorkspaceError("Page changed origin during checks; no screenshot saved.")
                        screenshot=page.screenshot(full_page=False,animations="disabled",timeout=5000)
                        if _local_origin(page.url)!=allowed:
                            raise WorkspaceError("Page changed origin during capture; no screenshot saved.")
                        row["screenshot"]=_save(evidence,f"website-qa-{plan.approval_sha256[:12]}-{width}x{height}.png",screenshot)
                        row["passed"]=(200<=row["http_status"]<400 and not row["http_errors"]
                                       and not row["console_errors"] and not row["page_errors"]
                                       and not row["blocked_requests"] and not row["horizontal_overflow"]
                                       and all(check["matched"] for check in row["text_checks"]))
                        results.append(row)
                    finally:
                        context.close()
            finally:
                browser.close()
    except PlaywrightError:
        raise WorkspaceError("Browser QA could not complete. Inspect any saved screenshots; no successful result is claimed.") from None
    return {"ok":all(r["passed"] for r in results),"url":plan.url,"viewports":results,
            "scope":"Technical checks only; no visual design quality or live-device claim."}


def main(argv=None):
    import argparse
    parser=argparse.ArgumentParser(description="Review technical QA of an isolated local project website.")
    parser.add_argument("url",help="Loopback project HTTP URL with explicit port")
    parser.add_argument("evidence_dir",help="Explicitly selected empty screenshot directory")
    parser.add_argument("--viewport",action="append",help="WIDTHxHEIGHT; repeat up to four times")
    parser.add_argument("--text",nargs=2,action="append",metavar=("SELECTOR","EXPECTED"),default=[],
                        help="Optional #id or data-testid and exact expected visible text")
    args=parser.parse_args(argv)
    try:
        viewports=tuple(tuple(map(int,size.lower().split("x"))) for size in args.viewport) if args.viewport else DEFAULT_VIEWPORTS
        checks=tuple(TextCheck(*row) for row in args.text)
        plan=plan_website_qa(args.url,args.evidence_dir,viewports,checks)
        print(json.dumps({"url":plan.url,"viewports":plan.viewports,"checks":[vars(c) for c in plan.checks],
                          "evidence_directory":plan.evidence_dir,"review_sha256":plan.approval_sha256},indent=2))
        approval=input("Enter exact review SHA-256 to approve, or press Enter to cancel: ").strip()
        if not approval:
            print("Cancelled. No browser opened or screenshots saved.")
            return 0
        result=run_website_qa(plan,approval)
        print(json.dumps(result,indent=2))
        return 0 if result["ok"] else 1
    except (WorkspaceError,ValueError,OSError,EOFError,KeyboardInterrupt) as error:
        print("Website QA stopped:",str(error))
        return 1

if __name__=="__main__":
    raise SystemExit(main())
