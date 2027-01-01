"""Narrow read-only connector capability descriptors and public GitHub evidence.

Not registered as agent tools; a trusted controller must authorize a call.
No credentials, private repository access, or external writes are supported.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Callable
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.error import URLError

_MAX_RESPONSE = 64 * 1024
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})\Z")
_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")


@dataclass(frozen=True)
class ConnectorCapability:
    id: str
    provider: str
    access: str
    network: bool
    requires_user_authorization: bool
    credential_requirement: str


GITHUB_PUBLIC_REPO = ConnectorCapability(
    id="github.public_repository",
    provider="GitHub",
    access="read_only",
    network=True,
    requires_user_authorization=True,
    credential_requirement="none",
)


def capabilities() -> tuple[ConnectorCapability, ...]:
    return (GITHUB_PUBLIC_REPO,)


@dataclass(frozen=True)
class RepositoryEvidence:
    full_name: str
    html_url: str
    default_branch: str
    archived: bool
    source_url: str


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A renamed or moved repository needs a fresh explicit configuration.
        return None


def _fetch(url: str) -> bytes:
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "ByteFlow-Public-Repository/1",
        "X-GitHub-Api-Version": "2022-11-28",
    }, method="GET")
    try:
        with build_opener(_NoRedirect()).open(request, timeout=10) as response:
            return response.read(_MAX_RESPONSE + 1)
    except (OSError, URLError) as exc:
        # Do not print response bodies, headers, or other private diagnostics.
        raise RuntimeError("GitHub public repository lookup failed") from exc


def public_repository_evidence(
    *,
    owner: str,
    repository: str,
    authorized: bool = False,
    fetch: Callable[[str], bytes] = _fetch,
) -> RepositoryEvidence:
    """Read a user-selected public repo's metadata, not its arbitrary content.

    `authorized` is an explicit trusted-controller gate (not model authority).
    `fetch` is injectable solely for deterministic tests/local fixtures.
    """
    if authorized is not True:
        raise PermissionError("explicit user authorization required for connector network access")
    if (
        not isinstance(owner, str)
        or not isinstance(repository, str)
        or not _OWNER.fullmatch(owner)
        or not _REPO.fullmatch(repository)
        or repository in (".", "..")
    ):
        raise ValueError("expected a GitHub owner and repository name")
    url = f"https://api.github.com/repos/{owner}/{repository}"
    data = fetch(url)
    if not isinstance(data, bytes) or len(data) > _MAX_RESPONSE:
        raise ValueError("invalid or oversized GitHub response")
    try:
        payload = json.loads(data)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid GitHub response") from exc
    if not isinstance(payload, dict):
        raise ValueError("invalid GitHub response")
    expected = f"{owner}/{repository}"
    full_name = payload.get("full_name")
    default_branch = payload.get("default_branch")
    archived = payload.get("archived")
    if (
        not isinstance(full_name, str)
        or full_name.casefold() != expected.casefold()
        or payload.get("private") is not False
        or not isinstance(default_branch, str)
        or not 1 <= len(default_branch) <= 255
        or any(ord(c) < 32 or ord(c) == 127 for c in default_branch)
        or type(archived) is not bool
    ):
        raise ValueError("unexpected or non-public GitHub repository metadata")
    # Build the known URL from validated configuration rather than trusting
    # arbitrary links or instructions in the remote payload.
    return RepositoryEvidence(full_name, f"https://github.com/{owner}/{repository}",
                              default_branch, archived, url)
