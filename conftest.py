"""Regression tests use fake desktop devices and loopback servers only.

This fixture is a tripwire for accidental Python side effects, not an OS sandbox.
Keep physical-device checks in explicitly invoked, separate smoke scripts.
"""
import ipaddress
import os
from pathlib import Path
import socket
import subprocess
import sys
import webbrowser

import pytest


def _local(host):
    if isinstance(host, bytes):
        host = host.decode("ascii")
    if host in ("localhost", None):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def isolated_regression(monkeypatch):
    attempts = []

    def deny(operation):
        attempts.append(operation)
        raise AssertionError("Unexpected test side effect: " + operation)

    def desktop(*args, **kwargs):
        deny("desktop launch")

    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", desktop)
    for name in ("open", "open_new", "open_new_tab"):
        monkeypatch.setattr(webbrowser, name, desktop)
    for name in ("pyttsx3", "sounddevice", "pyperclip"):
        monkeypatch.setitem(sys.modules, name, None)

    original_init = subprocess.Popen.__init__

    def checked_init(self, args, *rest, **kwargs):
        argv = args if isinstance(args, (list, tuple)) else [args]
        if argv:
            program = Path(os.fsdecode(argv[0])).stem.lower()
            if program in {"open", "xdg-open", "explorer", "notify-send", "osascript",
                           "msedge", "chrome", "firefox", "notepad", "code"} or "byteflow.embedded_browser" in argv:
                deny("desktop subprocess")
        return original_init(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", checked_init)
    resolve = socket.getaddrinfo

    def local_resolution(host, *args, **kwargs):
        if not _local(host):
            deny("external name resolution")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", local_resolution)

    def guard(method):
        def connect(sock, address, *args, **kwargs):
            if sock.family in (socket.AF_INET, socket.AF_INET6) and not _local(address[0]):
                deny("external socket")
            return method(sock, address, *args, **kwargs)
        return connect

    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, guard(getattr(socket.socket, name)))
    yield
    assert not attempts, attempts
