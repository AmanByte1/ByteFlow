"""Optional ByteFlow browser shell, running a native embedded Chromium engine."""
from __future__ import annotations

import os
import sys
from .embedded_browser_policy import web_url, safe_runtime, MAX_TABS, MAX_HISTORY


def run(initial_url=None, *, _test_hook=None):
    if not safe_runtime(os.environ):
        raise RuntimeError("Unset Qt WebEngine remote-debugging and Chromium override environment variables.")
    try:
        from PySide6.QtCore import QUrl, Qt
        from PySide6.QtGui import QAction, QKeySequence
        from PySide6.QtWidgets import (
            QApplication, QDialog, QHBoxLayout, QLabel, QLineEdit,
            QMainWindow, QPushButton, QTabWidget, QToolBar, QListWidget,
            QVBoxLayout, QWidget, QMessageBox
        )
        from PySide6.QtWebEngineCore import (
            QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInterceptor
        )
        from PySide6.QtWebEngineWidgets import QWebEngineView
    except ImportError as exc:
        raise RuntimeError('Install optional browser: python -m pip install ".[embedded-browser]"') from exc

    class NetworkPolicy(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):
            url = info.requestUrl()
            if url.scheme() not in {"http", "https", "data", "blob", "about"}:
                info.block(True)
            elif url.scheme() == "about" and url.toString() != "about:blank":
                info.block(True)

    class WebPage(QWebEnginePage):
        def __init__(self, profile, owner, parent):
            super().__init__(profile, parent)
            self.owner = owner
            settings = self.settings()
            for attr in (
                "JavascriptCanOpenWindows", "JavascriptCanAccessClipboard",
                "JavascriptCanPaste", "LocalContentCanAccessRemoteUrls",
                "LocalContentCanAccessFileUrls", "LocalStorageEnabled",
                "PluginsEnabled", "FullScreenSupportEnabled", "ScreenCaptureEnabled",
                "AllowRunningInsecureContent", "WebRTCPublicInterfacesOnly",
            ):
                option = getattr(QWebEngineSettings.WebAttribute, attr, None)
                if option is not None:
                    settings.setAttribute(option, attr == "WebRTCPublicInterfacesOnly")
            settings.setUnknownUrlSchemePolicy(QWebEngineSettings.UnknownUrlSchemePolicy.DisallowUnknownUrlSchemes)
            self.permissionRequested.connect(lambda permission: permission.deny())
            self.certificateError.connect(lambda error: error.rejectCertificate())
            self.selectClientCertificate.connect(lambda selection: selection.selectNone())
            self.fileSystemAccessRequested.connect(lambda request: request.reject())
            self.authenticationRequired.connect(lambda _url, auth: auth.setUser(""))
            # New windows and file pickers are never automatically authorized.
        def acceptNavigationRequest(self, url, _kind, main):
            return bool(web_url(url.toString())) or (not main and url.scheme() in {"data", "blob"}) or url.toString() == "about:blank"
        def createWindow(self, _type):
            self.owner.statusBar().showMessage("Popup blocked; open a tab manually.", 4000)
            return None
        def chooseFiles(self, *_args):
            self.owner.statusBar().showMessage("File upload is not supported in this preview.", 5000)
            return []

    class BrowserWindow(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("ByteFlow Browser · Private preview")
            self.resize(1200, 820)
            self.history = []
            self.profile = QWebEngineProfile(self)  # unnamed = off-the-record
            if not self.profile.isOffTheRecord():
                raise RuntimeError("Could not initialize the isolated browser profile.")
            self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
            self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
            self.network_policy = NetworkPolicy(self.profile)
            self.profile.setUrlRequestInterceptor(self.network_policy)
            self.profile.downloadRequested.connect(self._deny_download)
            self.tabs = QTabWidget()
            self.tabs.setTabsClosable(True)
            self.tabs.setMovable(True)
            self.tabs.tabCloseRequested.connect(self.close_tab)
            self.tabs.currentChanged.connect(self.sync)
            self.setCentralWidget(self.tabs)
            self.toolbar = QToolBar("Browser controls")
            self.toolbar.setMovable(False)
            self.addToolBar(self.toolbar)
            for label, callback in (("←",self.back),("→",self.forward),("↻",self.reload),("+",self.new_tab),("History",self.show_history)):
                action = QAction(label, self)
                action.triggered.connect(lambda _checked=False, fn=callback: fn())
                self.toolbar.addAction(action)
            self.address = QLineEdit()
            self.address.setAccessibleName("Address")
            self.address.setPlaceholderText("Enter a website address")
            self.address.returnPressed.connect(self.navigate)
            self.toolbar.addWidget(self.address)
            self.toolbar.addWidget(QLabel("  PRIVATE SESSION  "))
            for shortcut, callback in (("Ctrl+T",self.new_tab),("Ctrl+W",lambda: self.close_tab(self.tabs.currentIndex())),("Ctrl+L",lambda: self.address.selectAll()),("Ctrl+R",self.reload)):
                action = QAction(self)
                action.setShortcut(QKeySequence(shortcut))
                action.triggered.connect(callback)
                self.addAction(action)
            self.new_tab(initial_url)
            self.statusBar().showMessage("Embedded Chromium · private session · permissions, popups and downloads blocked")
        def _deny_download(self, request):
            request.cancel()
            self.statusBar().showMessage("Download blocked in this preview.", 4000)
        def active(self):
            page = self.tabs.currentWidget()
            return page if isinstance(page,QWebEngineView) else None
        def new_tab(self, url=None):
            if self.tabs.count() >= MAX_TABS:
                self.statusBar().showMessage("Tab limit reached.", 4000)
                return
            view = QWebEngineView()
            view.setPage(WebPage(self.profile, self, view))
            view.titleChanged.connect(lambda title, v=view: self.update_title(v,title))
            view.urlChanged.connect(lambda _url, v=view: self.on_url(v))
            view.loadFinished.connect(lambda ok: self.statusBar().showMessage("Ready" if ok else "Page load failed", 3000))
            self.tabs.setCurrentIndex(self.tabs.addTab(view, "New tab"))
            if url:
                self.address.setText(url)
                self.navigate()
            else:
                self.address.clear()
                self.address.setFocus()
        def update_title(self, view, title):
            index=self.tabs.indexOf(view)
            if index >= 0:
                self.tabs.setTabText(index,(title or "New tab")[:32])
        def on_url(self, view):
            url=view.url().toString()
            if web_url(url):
                if not self.history or self.history[-1] != url:
                    self.history.append(url)
                    self.history[:] = self.history[-MAX_HISTORY:]
            if view is self.active():
                self.sync()
        def sync(self, *_):
            view=self.active()
            if view:
                url=view.url().toString()
                self.address.setText(url if web_url(url) else "")
        def navigate(self):
            value=web_url(self.address.text(),user_entry=True)
            if not value:
                self.statusBar().showMessage("Enter an HTTP(S) website address; local files and other schemes are blocked.",5000)
                return
            view=self.active()
            if view:
                view.setUrl(QUrl(value))
        def back(self):
            if self.active(): self.active().back()
        def forward(self):
            if self.active(): self.active().forward()
        def reload(self):
            if self.active(): self.active().reload()
        def close_tab(self,index):
            if index < 0:
                return
            view=self.tabs.widget(index)
            self.tabs.removeTab(index)
            view.deleteLater()
            if not self.tabs.count():
                self.new_tab()
        def show_history(self):
            dialog=QDialog(self)
            dialog.setWindowTitle("Session history (not saved)")
            dialog.resize(720,440)
            layout=QVBoxLayout(dialog)
            items=QListWidget()
            items.addItems(list(reversed(self.history)))
            layout.addWidget(items)
            def open_item():
                item=items.currentItem()
                if item:
                    self.address.setText(item.text())
                    self.navigate()
                    dialog.accept()
            items.itemDoubleClicked.connect(lambda _:open_item())
            button=QPushButton("Open selected address")
            button.clicked.connect(open_item)
            layout.addWidget(button)
            dialog.exec()
        def closeEvent(self,event):
            while self.tabs.count():
                view=self.tabs.widget(0)
                self.tabs.removeTab(0)
                view.deleteLater()
            super().closeEvent(event)

    app=QApplication.instance() or QApplication(["ByteFlow Browser"])
    app.setApplicationName("ByteFlow Browser")
    window=BrowserWindow()
    window.show()
    if _test_hook is not None:
        _test_hook(app, window)
    return app.exec()


def main():
    import argparse
    parser=argparse.ArgumentParser(description="ByteFlow embedded Chromium browser (private preview)")
    parser.add_argument("url",nargs="?",help="Optional HTTP(S) site to open")
    args=parser.parse_args()
    try:
        return run(args.url)
    except RuntimeError as exc:
        parser.exit(1,f"ByteFlow Browser: {exc}\n")


if __name__=="__main__":
    sys.exit(main())
