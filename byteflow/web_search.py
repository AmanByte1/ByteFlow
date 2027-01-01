"""Bounded web discovery with a no-key HTML adapter and optional SearXNG.

SearXNG must be an operator-configured, trusted instance with JSON enabled.
Search results are untrusted, source-linked excerpts, not verified facts.
Legacy search() returns title/url/snippet or raises WebSearchError.
Use search_report() for structured provider, status, attempts and evidence.
"""
import hashlib
import ipaddress
import json
import math
import os
import re
import time
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timezone
from html.parser import HTMLParser
from html import unescape

SEARCH_URL = "https://html.duckduckgo.com/html/"
MAX_RESPONSE_BYTES = 2_000_000
MAX_QUERY_CHARS = 500
MAX_RESULTS = 30
MAX_TIMEOUT = 30.0

_REQUEST_HEADERS = {
    "User-Agent": "ByteFlow/1.0 web discovery",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}

_BLOCK_PAGE_MARKERS = (
    "anomaly-modal",
    "anomaly.js",
    "unusual traffic",
    "problem-solving",
    "if you are seeing this",
)
_EMPTY_PAGE_MARKERS = ("no results found", "result--no-result", "no-results")
_TRACKING_PARAMETERS = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid"}


class WebSearchError(Exception):
    """Stable machine-readable code, with a human-readable description."""
    def __init__(self, message, code="unavailable", retryable=False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class _ResultParser(HTMLParser):
    """
    Parses html.duckduckgo.com's result markup. In the current markup
    each result title lives in an `<a class="result__a" href="...">`,
    but that class name is not part of any stable contract - DuckDuckGo
    has changed/obfuscated result classes before. To survive that, a
    title link is recognized two ways, either is enough:
      - the classic `class` contains "result__a", OR
      - the href matches DuckDuckGo's redirect-wrapper shape
        ("duckduckgo.com/l/?uddg=..."), which is how DDG wraps every
        real outbound result link regardless of what CSS class it
        currently uses - this is a much more stable signal than a
        class name because it's load-bearing (DDG needs it to track
        clickthroughs), not just presentational.
    The snippet is still matched by class-substring ("result__snippet")
    since there's no similarly stable non-class signal for it; losing
    snippets on a markup change degrades gracefully (empty snippet,
    title/url still present) rather than losing the whole result.
    """

    def __init__(self):
        super().__init__()
        self.results = []
        self._current = None
        self._in_title_link = False
        self._in_snippet = False
        self._snippet_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        classes = attrs_dict.get("class", "")
        href = attrs_dict.get("href", "")

        if tag == "a" and ("result__a" in classes or ("uddg=" in href and not self._in_snippet and "result__snippet" not in classes)):
            self._flush_current()
            self._current = {"title": "", "url": href, "snippet": ""}
            self._in_title_link = True

        elif "result__snippet" in classes:
            self._in_snippet = True
            self._snippet_depth = 1
            if self._current is None:
                self._current = {"title": "", "url": "", "snippet": ""}
        elif self._in_snippet:
            self._snippet_depth += 1

    def handle_endtag(self, tag):
        if tag == "a" and self._in_title_link:
            self._in_title_link = False
        if self._in_snippet:
            self._snippet_depth -= 1
            if self._snippet_depth <= 0:
                self._in_snippet = False
                self._flush_current()

    def _flush_current(self):
        if self._current is not None:
            self.results.append(self._current)
            self._current = None

    def close(self):
        super().close()
        self._flush_current()

    def handle_data(self, data):
        if self._in_title_link and self._current is not None:
            self._current["title"] += data
        elif self._in_snippet and self._current is not None:
            self._current["snippet"] += data


def _clean_ddg_redirect_url(url):
    """
    DuckDuckGo's HTML endpoint wraps result URLs in a redirect like
    '//duckduckgo.com/l/?uddg=<encoded real URL>&...'. Extract and
    decode the real target URL; if it's already a plain URL (no
    redirect wrapper), return it unchanged.
    """
    parsed = urllib.parse.urlsplit(url)
    if parsed.hostname in {"duckduckgo.com", "www.duckduckgo.com", "html.duckduckgo.com"} and parsed.path.rstrip("/") == "/l":
        query = urllib.parse.parse_qs(parsed.query)
        if query.get("uddg"):
            return query["uddg"][0]
    return url


def _looks_like_block_page(html):
    return any(marker in html[:15000].lower() for marker in _BLOCK_PAGE_MARKERS)


def _plain(value, limit=1200):
    if not isinstance(value, str):
        return ""
    # Snippets can contain HTML highlight markup and untrusted controls.
    value = unescape(re.sub(r"<[^>]{1,200}>", " ", value))
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _url_record(url):
    """Return (display URL, stable dedup key), without rewriting functional query values."""
    if not isinstance(url, str) or len(url) > 3000 or any(ord(c) < 32 or c.isspace() for c in url):
        return None
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname
        port = parsed.port
        if parsed.scheme.lower() not in ("http", "https") or not host or parsed.username or parsed.password:
            return None
        if host.lower() == "localhost" or host.endswith(".local"):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            if "." not in host:
                return None
        normalized_host = host.encode("idna").decode("ascii").lower()
        if ":" in normalized_host:
            normalized_host = f"[{normalized_host}]"
        if port and not ((parsed.scheme == "https" and port == 443) or (parsed.scheme == "http" and port == 80)):
            normalized_host += f":{port}"
        path = parsed.path or "/"
        display = urllib.parse.urlunsplit((parsed.scheme.lower(), normalized_host, path, parsed.query, ""))
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        # Only strip documented analytics parameters in the dedup key. Keep
        # functional URL and ordering untouched in the displayed source.
        relevant = [(k, v) for k, v in pairs if not (k.lower().startswith("utm_") or k.lower() in _TRACKING_PARAMETERS)]
        canonical = urllib.parse.urlunsplit((parsed.scheme.lower(), normalized_host, path, urllib.parse.urlencode(relevant), ""))
        return display, canonical
    except (ValueError, UnicodeError):
        return None


def _normalize_rows(rows, limit):
    results, seen = [], set()
    for row in rows:
        title = _plain(row.get("title"), 300)
        snippet = _plain(row.get("snippet"))
        target = _url_record(row.get("url"))
        if not title or not target:
            continue
        url, key = target
        if key in seen:
            continue
        seen.add(key)
        results.append({"title": title, "url": url, "snippet": snippet, "source_id": hashlib.sha256(key.encode()).hexdigest()[:16]})
        if len(results) >= limit:
            break
    return results


def _validate_request(query, max_results, timeout):
    if not isinstance(query, str):
        raise WebSearchError("Search query must be a string.", "invalid_query")
    if len(query) > MAX_QUERY_CHARS or any(ord(c) < 32 and c not in "\t\n" for c in query):
        raise WebSearchError("Search query is too long or contains invalid control characters.", "invalid_query")
    # Catch obvious secret-bearing queries before sending to an external provider.
    if re.search(r"(?i)(-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:api[_ -]?key|password|access[_ -]?token)\s*[:=]\s*\S+|\bbearer\s+[A-Za-z0-9._~-]{12,})", query):
        raise WebSearchError("Search query appears to contain a secret. Remove the credential before searching.", "unsafe_query")
    try:
        limit = max(0, min(MAX_RESULTS, int(max_results)))
        seconds = float(timeout)
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError()
        return " ".join(query.split()), limit, min(seconds, MAX_TIMEOUT)
    except (ValueError, TypeError, OverflowError):
        raise WebSearchError("Invalid search limit or timeout.", "invalid_request") from None


def _searx_endpoint():
    configured = os.environ.get("BYTEFLOW_SEARXNG_URL", "").strip()
    try:
        parsed = urllib.parse.urlsplit(configured)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError()
        _ = parsed.port
        # No implicit public instance discovery; only an explicitly configured
        # service. Plain HTTP is acceptable solely on loopback.
        if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError()
        path = parsed.path.rstrip("/")
        if not path.endswith("/search"):
            path += "/search"
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
    except ValueError:
        raise WebSearchError("Configure BYTEFLOW_SEARXNG_URL as a trusted HTTPS endpoint or loopback HTTP instance.", "configuration") from None


def _fetch(url, headers, timeout):
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise WebSearchError("Search response exceeded the size limit.", "response_too_large")
            return body.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code in (401, 403, 429):
            raise WebSearchError(f"Search provider refused the request (HTTP {code}). No automatic retry.", "rate_limited" if code == 429 else "blocked") from exc
        raise WebSearchError(f"Search request failed with HTTP {code}.", "http_error", code in (502, 503, 504)) from exc
    except urllib.error.URLError as exc:
        raise WebSearchError("Could not reach the search engine. Check your internet connection.", "network_error", True) from exc
    except TimeoutError as exc:
        raise WebSearchError("Search request timed out.", "timeout", True) from exc


def _parse_ddg(body):
    if _looks_like_block_page(body):
        raise WebSearchError("DuckDuckGo returned an access challenge instead of results. No automatic retry.", "blocked")
    parser = _ResultParser()
    try:
        parser.feed(body)
        parser.close()
        rows = []
        for row in parser.results:
            try:
                rows.append({**row, "url": _clean_ddg_redirect_url(row["url"])})
            except ValueError:
                continue
    except Exception as exc:
        raise WebSearchError("Could not parse search results; provider page structure may have changed.", "parse_error") from exc
    if not rows and not any(marker in body.lower() for marker in _EMPTY_PAGE_MARKERS):
        raise WebSearchError("Unrecognized search page; no genuine zero-result response was confirmed.", "parse_error")
    return rows, []


def _parse_searx(body):
    try:
        payload = json.loads(body)
        rows = payload.get("results")
        if not isinstance(rows, list):
            raise ValueError()
        failures = payload.get("unresponsive_engines", [])
        warnings = ["One or more configured search engines did not respond."] if failures else []
        if not rows and failures:
            raise WebSearchError("Search engines failed; zero results not confirmed.", "provider_unavailable")
        return [
            {"title": row.get("title"), "url": row.get("url"), "snippet": row.get("content")}
            for row in rows if isinstance(row, dict)
        ], warnings
    except (ValueError, AttributeError, TypeError) as exc:
        raise WebSearchError("Invalid SearXNG JSON response. Check that JSON output is enabled.", "parse_error") from exc


def search_report(query, max_results=5, timeout=10, *, provider=None):
    """Structured discovery; errors never look like genuine no-results.

    timeout is the total retry budget and per-request socket timeout, capped
    at 30s; urllib/socket timeouts are not a hard wall-clock cancellation.
    At most one retry is permitted for transient network/502/503/504 errors.
    """
    selected = provider if provider is not None else os.environ.get("BYTEFLOW_SEARCH_PROVIDER", "duckduckgo")
    provider = selected.strip().lower() if isinstance(selected, str) else "invalid"
    report = {"provider": provider, "status": "error", "results": [], "attempts": 0,
              "error_code": None, "error": None, "warnings": [],
              "retrieved_at": datetime.now(timezone.utc).isoformat()}
    started = time.monotonic()
    try:
        query, limit, seconds = _validate_request(query, max_results, timeout)
        if not query or not limit:
            report["status"] = "no_results"
            return report
        if provider == "duckduckgo":
            url = f"{SEARCH_URL}?{urllib.parse.urlencode({'q': query})}"
            headers, parser = _REQUEST_HEADERS, _parse_ddg
        elif provider == "searxng":
            url = f"{_searx_endpoint()}?{urllib.parse.urlencode({'q': query, 'format': 'json', 'safesearch': 1})}"
            headers, parser = {**_REQUEST_HEADERS, "Accept": "application/json"}, _parse_searx
        else:
            raise WebSearchError("Unknown search provider. Choose duckduckgo or searxng.", "configuration")
        deadline = started + seconds
        for attempt in range(2):
            report["attempts"] += 1
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WebSearchError("Search request timed out.", "timeout")
            try:
                body = _fetch(url, headers, remaining)
                raw, warnings = parser(body)
                results = _normalize_rows(raw, limit)
                if raw and not results:
                    raise WebSearchError("Search results did not contain usable public source URLs.", "parse_error")
                report.update(status="ok" if results else "no_results", results=results, warnings=warnings)
                break
            except WebSearchError as exc:
                if not exc.retryable or attempt == 1 or deadline - time.monotonic() < .3:
                    raise
                time.sleep(.15)
    except WebSearchError as exc:
        report.update(status="error", error_code=exc.code, error=str(exc))
    finally:
        report["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return report


def search(query, max_results=5, timeout=10):
    """Backwards-compatible list API, raising on blocked/failed discovery."""
    report = search_report(query, max_results=max_results, timeout=timeout)
    if report["status"] == "error":
        raise WebSearchError(report["error"], report["error_code"])
    return [{key: row[key] for key in ("title", "url", "snippet")} for row in report["results"]]


def search_formatted(query, max_results=5, timeout=10):
    """
    Convenience wrapper: search() and format the results as a single
    readable text block, ready to paste into an LLM prompt. Returns a
    clear message (not an exception) if the search fails or finds
    nothing - safe to call directly from prompt-building code.
    """
    try:
        results = search(query, max_results=max_results, timeout=timeout)
    except WebSearchError as e:
        return f"[Web search unavailable: {e}]"

    if not results:
        return f"[No web search results found for: {query}]"

    lines = [f"Web search results for \"{query}\":"]
    for i, r in enumerate(results, start=1):
        lines.append(f"{i}. {r['title']}")
        if r["snippet"]:
            lines.append(f"   {r['snippet']}")
        lines.append(f"   {r['url']}")
    return "\n".join(lines)
