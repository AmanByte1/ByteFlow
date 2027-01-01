"""Manual optional native Qt WebEngine smoke, using only a local synthetic site."""
import sys

import os

if __name__ != "__main__" or (sys.argv[1:] != ["--show-window"] and os.getenv("QT_QPA_PLATFORM") != "offscreen"):
    raise SystemExit("Manual GUI check only. Pass --show-window when a visible window is welcome.")

import http.server
import threading
from PySide6.QtCore import QTimer
from byteflow.embedded_browser import run

class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body=(b"<title>Page Two</title><h1>Embedded browser verified</h1>" if self.path=="/two" else b"<title>Page One</title><h1>Local fixture</h1><a href='/two'>Two</a>")
        self.send_response(200); self.send_header("Content-Type","text/html"); self.end_headers(); self.wfile.write(body)
    def log_message(self,*a): pass

server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Site)
threading.Thread(target=server.serve_forever,daemon=True).start()
base=f"http://127.0.0.1:{server.server_address[1]}"
result=[]
def hook(app,window):
    # Exercise the actual UI and actual Chromium content, no fake page object.
    count=0
    stages=["first","second","back","forward","new","done"]
    def check():
        nonlocal count
        try:
            assert window.profile.isOffTheRecord()
            view=window.active(); title=view.title()
            stage=stages[count]
            if stage=="first" and title=="Page One":
                window.address.setText(base+"/two"); window.navigate(); count+=1
            elif stage=="second" and title=="Page Two":
                window.back(); count+=1
            elif stage=="back" and title=="Page One":
                window.forward(); count+=1
            elif stage=="forward" and title=="Page Two":
                before=view.url().toString()
                window.address.setText("file:///etc/passwd"); window.navigate()
                assert view.url().toString()==before
                window.new_tab(base); count+=1
            elif stage=="new" and title=="Page One":
                assert window.tabs.count()==2
                assert len(window.history)>=2
                window.close_tab(window.tabs.currentIndex())
                assert window.tabs.count()==1
                count+=1
                result.append("PASS actual Chromium two-tab navigation, back/forward, private profile, file URL rejection and session history")
                timer.stop()
                app.quit()
        except Exception as exc:
            result.append("FAIL "+repr(exc)); timer.stop();app.quit()
    timer=QTimer(window);timer.timeout.connect(check);timer.start(75)
    QTimer.singleShot(25000,lambda:(result.append("FAIL timeout"),app.quit()))
try:
    run(base,_test_hook=hook)
finally:
    server.shutdown()
print(*result,flush=True)
assert result and result[0].startswith("PASS"),result
