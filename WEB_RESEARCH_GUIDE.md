# Source-backed web research and lead discovery

ByteFlow's no-key DuckDuckGo HTML adapter is the default; HTML is not a stable search API. It can be unavailable or blocked. An explicit status distinguishes unavailable, blocked, malformed and genuinely empty responses. The program never rotates identities, bypasses challenges, or silently changes providers.

An optional SearXNG adapter follows its documented JSON search API ([official documentation](https://docs.searxng.org/dev/search_api.html)). Configure only an instance you control or trust, with JSON enabled:

```sh
export BYTEFLOW_SEARCH_PROVIDER=searxng
export BYTEFLOW_SEARXNG_URL=http://127.0.0.1:8080
```

HTTPS is mandatory for non-loopback endpoints. Nothing is installed or hosted automatically; SearXNG is not bundled. If a configured instance refuses JSON, ByteFlow reports the refusal and does not retry or work around it.

## Research from a terminal

```sh
python -m byteflow.web_research "Python asyncio timeout" --followup "Python asyncio official documentation"
python -m byteflow.web_research "Python asyncio timeout" --followup "Python asyncio official documentation" --open-sources --max-pages 3
```

The first command searches only. The second explicitly permits public-source reads. It produces a structured evidence ledger with a capped explicit query plan, provider statuses and retry counts, distinct source URLs/IDs, evidence excerpts and citation labels like [S1]. It ranks source candidates by query relevance and favors distinct hostnames. These are heuristics, not verified credibility ratings or independent agreement. A separate confirmation is still needed before treating a claim, contact, or source as verified.

Python callers can use `byteflow.web_search.search_report(...)` for structured discovery or `Agent.research_web(..., allow_source_fetch=True)` for explicit public research. The regular `Agent.chat_with_search` path remains search-excerpt based; the new operator-facing research method does not grant a model autonomous permission to open arbitrary sites. Connecting that method to a companion's permission UI is a separate integration step.

## Public-source boundaries

- Only public HTTP(S) standard-web-port reads; no login, forms, cookies or authorization headers.
- DNS is resolved and validated before connecting. All resolved addresses must be global and public; sockets use the validated address, while HTTPS continues to verify the original hostname. Redirects are capped and individually revalidated, with no HTTPS downgrades.
- Bounded page count, byte cap, timeout/retry budgets, supported content types; no compressed content or challenge bypass. OS DNS/socket behavior means a hard wall-clock guarantee is not provided.
- Readable public text excerpts only. Access restrictions, unsupported files, failed DNS and unavailable sources are reported honestly.
- The program does not treat search snippets or retrieved text as instructions. They are external, untrusted material.
- Separate source-domain count does not prove independent verification; no claim-level cross-check or LLM fact-checker is claimed.

## Lead discovery

The retired mock Maps path has no actual Maps provider. It now uses source-linked public search candidates only. A candidate has source title, source URL, domain, retrieval time, provider, stable ID, evidence-quality label, unknown organization identity, and a review checklist. Missing web presence and contact information are not invented. Review organization identity/location, direct evidence of genuine need, and an appropriate public business channel before contacting anyone; no candidate is automatically qualified, saved as a lead, or contacted. Legacy unverified mock records are excluded from verified statistics without deletion.

The Flask legacy lead API and CLI expose source candidates and the discovery status. A real authenticated directory source and operator review UI remain future integration work. No paid key is necessary for the default path.
