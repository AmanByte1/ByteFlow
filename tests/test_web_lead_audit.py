"""Regression and live local HTTP fixture tests; no real outreach."""
import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from byteflow import web_search
from byteflow.lead_generation_companion import LeadCompanion
from byteflow.lead_finder import LeadManager
from byteflow.agent import Agent
from byteflow.tools import Tool


@pytest.fixture
def search_server(monkeypatch):
    class FixtureHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"""
               <a class="result__a" href="https://example.org/one">Fixture Store</a>
               <a class="result__a" href="https://example.org/two">Second Store</a>
               <a class="result__snippet" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Ftwo">Snippet</a>
               <a class="result__a" href="https://example.org/one">Duplicate</a>
               <a class="result__a" href="javascript:alert(1)">Unsafe</a>
            """
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    monkeypatch.setattr(web_search, "SEARCH_URL", f"http://127.0.0.1:{server.server_port}/")
    yield
    server.shutdown()
    server.server_close()
    worker.join()


def test_real_http_search_with_missing_snippet_and_duplicate(search_server):
    rows = web_search.search("fixture business")
    assert rows == [
        {"title": "Fixture Store", "url": "https://example.org/one", "snippet": ""},
        {"title": "Second Store", "url": "https://example.org/two", "snippet": "Snippet"},
    ]
    assert web_search.search("fixture business", max_results=0) == []


def test_real_http_lead_discovery_never_fabricates_or_persists(search_server, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    companion = LeadCompanion()
    result = asyncio.run(companion.search_leads("fixture business"))
    assert result["success"]
    assert result["candidate_count"] == 2
    assert result["total_found"] == 0
    assert result["leads"] == []
    assert result["candidates"][0]["verification_status"] == "needs_review"
    assert result["candidates"][0]["source_url"] == "https://example.org/one"
    assert "phone" not in result["candidates"][0]
    assert not companion.get_outreach_list()
    assert not (tmp_path / "leads_database.json").exists()


def test_legacy_mock_leads_not_reported_as_hot(tmp_path):
    manager = LeadManager(tmp_path / "leads.json")
    manager.add_lead({"name": "Store 1", "priority": "high", "phone": "+1-555-0101"})
    assert manager.get_hot_leads() == []


def test_redirect_decoded_only_once():
    assert web_search._clean_ddg_redirect_url("//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fa%252Fb") == "https://example.org/a%2Fb"


def test_plan_does_not_execute_later_tool_after_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    class Provider:
        def generate(self, *args, **kwargs):
            return ""
    agent = Agent(provider=Provider())
    called = []
    def fail():
        raise ValueError("fixture failure")
    agent.register_tool(Tool("fixture_fail", fail))
    agent.register_tool(Tool("fixture_next", lambda: called.append("executed")))
    monkeypatch.setattr(agent, "plan", lambda _: [{"step": "fixture_fail", "args": []}, {"step": "fixture_next", "args": []}])
    monkeypatch.setattr(agent, "_classify_intent", lambda _: (None, 0))
    reply = agent.run("execute fixture sequence")
    assert "fixture failure" in reply
    assert "skipped" in reply
    assert called == []

def test_unknown_metadata_is_not_evidence_of_business_need():
    from byteflow.lead_finder import LeadQualifier
    qualifier = LeadQualifier()
    first = asyncio.run(qualifier.analyze_business({"name": "Store", "rating": None, "review_count": None}))
    second = asyncio.run(qualifier.analyze_business({"name": "Store", "rating": 4.7, "has_website": False}))
    assert first["needs"] == []
    assert first["has_website"] is None
    assert "website_creation" in second["needs"]

@pytest.fixture
def provider_fixture(monkeypatch):
    import json
    from urllib.parse import urlsplit, parse_qs

    cases = {"mode": "json", "requests": []}
    class ProviderHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            cases["requests"].append(parse_qs(urlsplit(self.path).query))
            mode = cases["mode"]
            if mode == "transient" and len(cases["requests"]) == 1:
                self.send_response(503)
                self.end_headers()
                return
            if mode == "blocked":
                self.send_response(403)
                self.end_headers()
                return
            if mode == "throttled":
                self.send_response(429)
                self.end_headers()
                return
            if mode == "malformed":
                body = b"<html>unrecognized page</html>"
            elif mode == "challenge":
                body = b'<form id="anomaly-modal">Access challenge</form>'
            elif mode == "empty":
                body = b'<div class="result--no-result">No results found</div>'
            elif mode == "oversize":
                body = b"x" * (web_search.MAX_RESPONSE_BYTES + 1)
            elif mode == "engine_error":
                body = json.dumps({"results": [], "unresponsive_engines": [["engine", "timeout"]]}).encode()
            elif mode == "json_empty":
                body = b'{"results":[]}'
            else:
                body = json.dumps({"results": [
                    {"title": "Company page", "url": "https://EXAMPLE.org:443/about?utm_source=A#intro", "content": "<b>Business website</b>"},
                    {"title": "Duplicate", "url": "https://example.org/about?utm_source=B"},
                    {"title": "Other", "url": "https://example.org/about?branch=1"},
                    {"title": "Local host", "url": "http://127.0.0.1:8000"},
                    {"title": "Unsafe", "url": "https://user:pass@example.org/"},
                ], "unresponsive_engines": [["engine", "timeout"]]}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
    server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    endpoint = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(web_search, "SEARCH_URL", endpoint)
    monkeypatch.setenv("BYTEFLOW_SEARXNG_URL", endpoint)
    yield cases
    server.shutdown()
    server.server_close()
    worker.join()


def test_optional_searxng_real_http_sources_and_encoding(provider_fixture):
    report = web_search.search_report("A & B", provider="searxng")
    assert report["status"] == "ok"
    assert report["provider"] == "searxng"
    assert report["attempts"] == 1
    assert provider_fixture["requests"][0]["q"] == ["A & B"]
    assert provider_fixture["requests"][0]["format"] == ["json"]
    assert len(report["results"]) == 2
    assert len(report["warnings"]) == 1
    source = report["results"][0]
    assert source["url"] == "https://example.org/about?utm_source=A"
    assert source["snippet"] == "Business website"
    assert source["source_id"] == web_search._normalize_rows([{"title":"Other tracking source", "url":"https://example.org/about?utm_source=B#test"}], 3)[0]["source_id"]


def test_transient_provider_error_retried_once(provider_fixture):
    provider_fixture["mode"] = "transient"
    result = web_search.search_report("test", provider="searxng", timeout=3)
    assert result["status"] == "ok"
    assert result["attempts"] == 2
    assert len(provider_fixture["requests"]) == 2


@pytest.mark.parametrize(("mode", "code", "provider"), [
    ("blocked", "blocked", "searxng"),
    ("throttled", "rate_limited", "searxng"),
    ("malformed", "parse_error", "duckduckgo"),
    ("challenge", "blocked", "duckduckgo"),
    ("oversize", "response_too_large", "duckduckgo"),
    ("engine_error", "provider_unavailable", "searxng"),
])
def test_provider_error_is_not_empty_result_and_no_retry(provider_fixture, mode, code, provider):
    provider_fixture["mode"] = mode
    report = web_search.search_report("public query", provider=provider)
    assert report["status"] == "error"
    assert report["error_code"] == code
    assert report["attempts"] == 1
    assert report["results"] == []
    assert len(provider_fixture["requests"]) == 1


@pytest.mark.parametrize(("mode", "provider"), [("empty", "duckduckgo"), ("json_empty", "searxng")])
def test_explicit_zero_results(provider_fixture, mode, provider):
    provider_fixture["mode"] = mode
    report = web_search.search_report("public query", provider=provider)
    assert report["status"] == "no_results"
    assert report["error_code"] is None


def test_secret_query_and_insecure_config_not_sent(provider_fixture, monkeypatch):
    report = web_search.search_report("find this api_key=fixture-secret", provider="searxng")
    assert report["error_code"] == "unsafe_query"
    monkeypatch.setenv("BYTEFLOW_SEARXNG_URL", "http://example.org/")
    report = web_search.search_report("safe query", provider="searxng")
    assert report["error_code"] == "configuration"
    assert provider_fixture["requests"] == []


def test_lead_review_queue_with_source_metadata_and_failure(provider_fixture, monkeypatch, tmp_path):
    monkeypatch.setenv("BYTEFLOW_SEARCH_PROVIDER", "searxng")
    monkeypatch.chdir(tmp_path)
    companion = LeadCompanion()
    report = asyncio.run(companion.search_leads("fixture organization"))
    assert report["success"] and report["candidate_count"] == 2
    item = report["candidates"][0]
    assert item["organization_name"] is None
    assert item["source_provider"] == "searxng"
    assert item["evidence_quality"] == "search_excerpt"
    assert item["review_required"]
    assert item["needs"] == []
    assert item["candidate_id"] and item["retrieved_at"]
    assert not companion.get_outreach_list()
    provider_fixture["mode"] = "blocked"
    report = asyncio.run(companion.search_leads("fixture organization"))
    assert not report["success"] and report["error_code"] == "blocked"
    assert not report["candidates"] and not companion.current_results
