import json

import pytest

from byteflow.connectors import capabilities, public_repository_evidence


def fixture(**overrides):
    response = {
        "full_name": "ExampleOrg/example-repo", "private": False,
        "default_branch": "main", "archived": False,
        "description": "Untrusted arbitrary external text",
        "html_url": "https://untrusted.invalid",
    }
    response.update(overrides)
    return json.dumps(response).encode()


def test_registry_and_explicit_permission():
    assert len(capabilities()) == 1
    capability = capabilities()[0]
    assert capability.access == "read_only"
    assert capability.network and capability.requires_user_authorization
    assert capability.credential_requirement == "none"
    def should_not_fetch(url):
        pytest.fail("network was attempted")
    with pytest.raises(PermissionError):
        public_repository_evidence(owner="ExampleOrg", repository="example-repo",
                                   fetch=should_not_fetch)


def test_public_repository_fixture_evidence_only():
    seen = []
    def transport(url):
        seen.append(url)
        return fixture()
    result = public_repository_evidence(owner="ExampleOrg", repository="example-repo",
                                       authorized=True, fetch=transport)
    assert seen == ["https://api.github.com/repos/ExampleOrg/example-repo"]
    assert result.source_url == seen[0]
    assert result.full_name == "ExampleOrg/example-repo"
    assert result.html_url == "https://github.com/ExampleOrg/example-repo"
    assert result.default_branch == "main" and result.archived is False
    assert not hasattr(result, "description")


@pytest.mark.parametrize("owner,repo", [
    ("https://evil.invalid", "repo"), ("x", "../repo"),
    ("x", ".."), ("x", "repo?token=test"), ("x", "repo#x"),
])
def test_invalid_config_never_fetch(owner, repo):
    with pytest.raises(ValueError):
        public_repository_evidence(owner=owner, repository=repo, authorized=True,
                                   fetch=lambda _: pytest.fail("network attempted"))


@pytest.mark.parametrize("body", [
    fixture(private=True), fixture(full_name="Different/repo"),
    fixture(default_branch="\ninvalid"), fixture(archived=1),
    b"x" * 65537, b"{ broken", b"[]",
], ids=["private", "repo-mismatch", "invalid-branch", "invalid-archived", "oversized-body", "malformed-json", "non-object"])
def test_reject_unexpected_evidence(body):
    with pytest.raises(ValueError):
        public_repository_evidence(owner="ExampleOrg", repository="example-repo",
                                   authorized=True, fetch=lambda _: body)
