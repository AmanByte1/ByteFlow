"""Local HTTP and DNS fixtures for bounded public source research."""
import http.client
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from byteflow import web_research as wr
from byteflow import web_search


@pytest.fixture
def source_fixture(monkeypatch):
    hits = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append((self.path, dict(self.headers)))
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1/private")
                self.end_headers()
                return
            if self.path == "/blocked":
                self.send_response(403)
                self.end_headers()
                return
            if self.path == "/binary":
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"""<main><h1>Example organization</h1>
                <script>Never show secret script payload.</script>
                <p>The example organization publishes documentation and support information.</p>
                <p>It demonstrates an evidence-first fixture for software testing.</p></main>""")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    # Inject only the transport for a real local test. Production resolution
    # and public-address/redirect policy are tested separately.
    monkeypatch.setattr(wr, "_resolve_public", lambda host, port: "8.8.8.8")
    monkeypatch.setattr(wr, "_connection", lambda *args: http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2))
    yield hits
    server.shutdown()
    server.server_close()
    worker.join()


def test_ssrf_rejects_private_public_mixed_dns(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
    ])
    with pytest.raises(wr.SourceError, match="non-public"):
        wr._resolve_public("example.com", 443)
    for url in ["http://127.0.0.1", "http://169.254.169.254", "http://localhost", "http://example.org:8080/", "https://user:pass@example.org/"]:
        with pytest.raises(wr.SourceError):
            wr.fetch_source(url)


def test_public_reader_no_cookies_and_readable_text(source_fixture):
    result = wr.fetch_source("https://example.org/about")
    assert "publishes documentation" in result["text"]
    assert "secret script" not in result["text"]
    assert len(source_fixture) == 1
    headers = source_fixture[0][1]
    assert "Cookie" not in headers and "Authorization" not in headers


def test_redirect_private_blocked_before_following(source_fixture):
    with pytest.raises(wr.SourceError) as error:
        wr.fetch_source("http://example.org/redirect")
    assert error.value.code == "unsafe_source"
    assert [hit[0] for hit in source_fixture] == ["/redirect"]


@pytest.mark.parametrize("path,code", [("/blocked", "blocked"), ("/binary", "unsupported_content")])
def test_source_blocked_or_nontext_without_bypass(source_fixture, path, code):
    with pytest.raises(wr.SourceError) as error:
        wr.fetch_source("https://example.org" + path)
    assert error.value.code == code
    assert len(source_fixture) == 1


def test_research_opt_in_and_evidence_ledger(source_fixture, monkeypatch):
    queries = []
    def fake_search(query, **kwargs):
        queries.append(query)
        rows = web_search._normalize_rows([
            {"title":"Example organization", "url":"https://example.org/about", "snippet":"Official-looking title, not independently verified"},
            {"title":"Other source", "url":"https://example.com/about", "snippet":"Another source page"},
        ], 6)
        return {"results":rows, "status":"ok", "error_code":None}
    monkeypatch.setattr(wr, "search_report", fake_search)
    report = wr.research("example organization", followup_queries=["example organization", "organization documentation"])
    assert report["opened_source_count"] == 0
    assert source_fixture == []
    assert queries == ["example organization", "organization documentation"]
    assert report["evidence"][0]["citation"] == "[S1]"
    report = wr.research("example organization", allow_source_fetch=True)
    assert report["opened_source_count"] == 2
    assert report["opened_source_domains"] == ["example.com", "example.org"]
    assert "documentation" in report["evidence"][0]["excerpt"]
    assert report["evidence"][0]["evidence_status"] == "opened_public_source"
    assert report["status"] == "ok"
    assert any("not instructions" in line for line in report["limitations"])

def test_research_unsafe_query_is_redacted(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Unsafe query should never be sent")
    monkeypatch.setattr(wr, "search_report", forbidden)
    report = wr.research("api_key=private-example-secret")
    assert report["status"] == "unavailable"
    assert report["query_plan"] == []
    assert "private-example-secret" not in str(report)
    assert report["searches"][0]["error_code"] == "unsafe_query"

def test_https_transport_pins_dns_address_and_keeps_logical_host(monkeypatch):
    calls = []
    sentinel = object()
    def create(address, timeout, source_address=None):
        calls.append((address, timeout))
        return sentinel
    monkeypatch.setattr(socket, "create_connection", create)
    connection = wr._connection("example.org", 443, "https", "8.8.8.8", 2)
    assert connection.host == "example.org"
    assert connection._context.check_hostname
    assert connection._create_connection(("example.org", 443), 2) is sentinel
    assert calls == [(("8.8.8.8", 443), 2)]
