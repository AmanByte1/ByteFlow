"""Actual Chromium smoke test for a generated static website fixture."""
import tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright
from byteflow.project_scaffold import NewProject

with tempfile.TemporaryDirectory() as folder:
    root=Path(folder)/"site";root.mkdir()
    scope=NewProject(root)
    review=scope.propose({
        "index.html":"<!doctype html><html><head><meta name='viewport' content='width=device-width,initial-scale=1'><title>ByteFlow fixture</title><link rel='stylesheet' href='src/site.css'></head><body><h1>Project fixture</h1><button>Test</button><output>Ready</output><script src='src/site.js'></script></body></html>",
        "src/site.css":"body { font: 20px sans-serif; max-width:640px; margin:1rem; color:#123; }",
        "src/site.js":"document.querySelector('button').addEventListener('click',()=>document.querySelector('output').textContent='Verified fixture');",
    })
    assert scope.apply(review,review.approval_sha256)["verified"]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path="/tmp/chromium",headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
        page=browser.new_page(viewport={"width":390,"height":844})
        page.route("**/*",lambda route: route.continue_() if route.request.url.startswith("file://") else route.abort())
        page.goto((root/"index.html").as_uri())
        page.get_by_role("button",name="Test").click()
        page.get_by_text("Verified fixture",exact=True).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()
        print("PASS: reviewed scaffold exact source readback then real Chromium rendered offline and click handler verified; no model inference or app build.")
