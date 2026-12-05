"""Pinned public-source reading with httpx fixtures; no live network calls."""

from __future__ import annotations

import base64
import hashlib
from types import SimpleNamespace

import httpx
import pytest

from openjarvis.tools import repository_research as research

URL = "https://github.com/example/project"
ROOT = "/repos/example/project"
COMMIT = "a" * 40
TREE = "b" * 40
SOURCE_TREE = "c" * 40
DOC_TREE = "d" * 40


def _blob(data):
    sha = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    return sha, {
        "sha": sha,
        "size": len(data),
        "encoding": "base64",
        "content": base64.b64encode(data).decode() + "\n",
    }


def _file(name, data, *, mode="100644"):
    sha, blob = _blob(data)
    return {
        "path": name,
        "type": "blob",
        "mode": mode,
        "size": len(data),
        "sha": sha,
    }, blob


@pytest.fixture
def github(monkeypatch):
    readme = b"# Fixture\nRead the source before claiming implementation.\n"
    source = b"def add(a, b):\n    return a + b\n"
    readme_entry, readme_blob = _file("README.md", readme)
    source_entry, source_blob = _file("main.py", source)
    docs_entry, docs_blob = _file("design.md", b"Bounded design notes.\n")
    linked, link_blob = _file("link.py", b"src/main.py", mode="120000")
    routes = {
        ROOT: {
            "full_name": "example/project",
            "private": False,
            "default_branch": "main",
            "description": "Public fixture",
            "language": "Python",
            "license": {"spdx_id": "MIT"},
            "archived": False,
        },
        ROOT + "/git/ref/heads/main": {
            "ref": "refs/heads/main",
            "object": {"type": "commit", "sha": COMMIT},
        },
        ROOT + "/git/commits/" + COMMIT: {
            "sha": COMMIT,
            "tree": {"sha": TREE},
        },
        ROOT + "/readme": {
            "path": "README.md",
            "download_url": "https://unrelated.invalid/never-follow-this",
        },
        ROOT + "/git/trees/" + TREE: {
            "sha": TREE,
            "truncated": False,
            "tree": [
                readme_entry,
                {"path": "src", "type": "tree", "mode": "040000", "sha": SOURCE_TREE},
                {"path": "docs", "type": "tree", "mode": "040000", "sha": DOC_TREE},
                linked,
                {"path": "vendor", "type": "commit", "mode": "160000", "sha": "e" * 40},
                {
                    "path": ".private.py",
                    "type": "blob",
                    "mode": "100644",
                    "sha": "f" * 40,
                    "size": 1,
                },
                {
                    "path": "image.png",
                    "type": "blob",
                    "mode": "100644",
                    "sha": "f" * 40,
                    "size": 1,
                },
            ],
        },
        ROOT + "/git/trees/" + SOURCE_TREE: {
            "sha": SOURCE_TREE,
            "truncated": False,
            "tree": [source_entry],
        },
        ROOT + "/git/trees/" + DOC_TREE: {
            "sha": DOC_TREE,
            "truncated": False,
            "tree": [docs_entry],
        },
    }
    for blob in (readme_blob, source_blob, docs_blob, link_blob):
        routes[ROOT + "/git/blobs/" + blob["sha"]] = blob
    requests = []

    def handle(request):
        requests.append(request)
        assert request.url.host == "api.github.com"
        assert request.method == "GET"
        assert "authorization" not in request.headers
        assert request.url.path in routes, request.url
        if request.url.path == ROOT + "/readme":
            assert dict(request.url.params) == {"ref": COMMIT}
        response = routes[request.url.path]
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response)

    original = httpx.Client
    monkeypatch.setattr(
        research.httpx,
        "Client",
        lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs),
    )
    return SimpleNamespace(
        routes=routes,
        requests=requests,
        readme=readme,
        source=source,
        source_entry=source_entry,
        source_blob=source_blob,
    )


def test_readme_discovery_keeps_legacy_keys_and_commit_pinned_provenance(github):
    result = research.read_public_repository(URL)
    assert result["url"] == URL and result["commit"] == COMMIT
    assert result["default_branch"] == "main"
    assert result["source_kind"] == "readme" and result["source_pinned"] is True
    assert result["source_path"] == "README.md"
    assert result["source_url"] == f"{URL}/blob/{COMMIT}/README.md"
    assert result["source_sha256"] == hashlib.sha256(github.readme).hexdigest()
    assert result["readme_sha256"] == result["source_sha256"]
    assert result["readme_excerpt"] == github.readme.decode()
    assert result["source_bytes"] == len(github.readme)
    assert result["source_truncated"] is False
    assert result["tree_truncated"] is False
    assert {entry["path"] for entry in result["tree"]} == {
        "README.md",
        "docs",
        "src",
        "docs/design.md",
        "src/main.py",
    }


def test_selected_source_uses_git_tree_and_blob_not_readme_or_download_urls(github):
    result = research.read_public_repository(URL, path="src/main.py")
    assert result["source_kind"] == "file"
    assert result["source_excerpt"] == github.source.decode()
    assert result["source_path"] == "src/main.py"
    assert result["source_url"] == f"{URL}/blob/{COMMIT}/src/main.py"
    assert result["source_sha256"] == hashlib.sha256(github.source).hexdigest()
    assert "readme_excerpt" not in result and "tree" not in result
    assert not any(request.url.path.endswith("/readme") for request in github.requests)
    assert not any(DOC_TREE in request.url.path for request in github.requests)


@pytest.mark.parametrize(
    "path",
    [
        "../main.py",
        "/etc/passwd",
        "src/../main.py",
        ".github/workflows/test.yml",
        "src/.private.py",
        "src//main.py",
        "src\\main.py",
        "main.py?ref=other",
        "main.py#other",
        "main%2epy",
        "https://example.org/main.py",
        "main.py\n",
        "image.png",
        "secret.pem",
        "id_rsa",
        "a" * 513,
        "/".join(["a"] * 13) + ".py",
        1,
        {},
    ],
)
def test_unsafe_or_non_source_path_is_rejected_before_any_http_client(
    monkeypatch, path
):
    monkeypatch.setattr(
        research.httpx,
        "Client",
        lambda **kwargs: pytest.fail("invalid path must not start a network request"),
    )
    with pytest.raises(ValueError):
        research.read_public_repository(URL, path=path)


@pytest.mark.parametrize(
    "change",
    [
        {"private": True},
        {"private": None},
        {"full_name": "other/project"},
    ],
)
def test_repository_identity_and_public_visibility_are_checked_first(github, change):
    github.routes[ROOT].update(change)
    with pytest.raises(ValueError, match="different or non-public"):
        research.read_public_repository(URL, path="src/main.py")
    assert len(github.requests) == 1


@pytest.mark.parametrize("path", ["link.py", "link.py/other.py", "vendor/main.py"])
def test_symlink_and_submodule_modes_are_never_followed(github, path):
    with pytest.raises(ValueError, match="symlink|submodule"):
        research.read_public_repository(URL, path=path)
    assert not any("/git/blobs/" in request.url.path for request in github.requests)


def test_file_size_bound_is_enforced_before_blob_download(github):
    github.source_entry["size"] = research._MAX_SOURCE_BYTES + 1
    with pytest.raises(ValueError, match="bounded file size"):
        research.read_public_repository(URL, path="src/main.py")
    assert not any("/git/blobs/" in request.url.path for request in github.requests)


@pytest.mark.parametrize(
    "change",
    [
        {"sha": "f" * 40},
        {"size": False},
        {"encoding": "utf-8"},
        {"content": "not-base64!"},
        {"content": base64.b64encode(b"untrusted replacement").decode()},
    ],
)
def test_blob_identity_encoding_and_hash_must_match_pinned_entry(github, change):
    github.source_blob.update(change)
    with pytest.raises(ValueError):
        research.read_public_repository(URL, path="src/main.py")


@pytest.mark.parametrize("data", [b"\xff\xfe", b"code\0payload"])
def test_invalid_utf8_or_nul_data_cannot_be_returned_as_source(github, data):
    entry, blob = _file("main.py", data)
    github.routes[ROOT + "/git/trees/" + SOURCE_TREE]["tree"] = [entry]
    github.routes[ROOT + "/git/blobs/" + blob["sha"]] = blob
    with pytest.raises(ValueError):
        research.read_public_repository(URL, path="src/main.py")


@pytest.mark.parametrize(
    "where,change",
    [
        ("/git/ref/heads/main", {"ref": "refs/heads/other"}),
        ("/git/ref/heads/main", {"object": {"sha": COMMIT, "type": "tag"}}),
        ("/git/commits/" + COMMIT, {"sha": "f" * 40}),
        ("/git/trees/" + TREE, {"sha": "f" * 40}),
        ("/git/trees/" + TREE, {"truncated": True}),
    ],
)
def test_reference_commit_and_tree_integrity_fail_closed(github, where, change):
    github.routes[ROOT + where].update(change)
    with pytest.raises(ValueError):
        research.read_public_repository(URL, path="src/main.py")


def test_large_source_excerpt_is_explicitly_truncated_but_hash_covers_full_blob(github):
    data = b"# comment\n" * 6000
    entry, blob = _file("main.py", data)
    github.routes[ROOT + "/git/trees/" + SOURCE_TREE]["tree"] = [entry]
    github.routes[ROOT + "/git/blobs/" + blob["sha"]] = blob
    result = research.read_public_repository(URL, path="src/main.py")
    assert len(result["source_excerpt"]) == research._MAX_SOURCE_CHARS
    assert result["source_truncated"] is True
    assert result["source_bytes"] == len(data)
    assert result["source_sha256"] == hashlib.sha256(data).hexdigest()


def test_discovery_budget_is_explicit_and_source_remains_pinned(github, monkeypatch):
    monkeypatch.setattr(research, "_MAX_TREE_REQUESTS", 1)
    result = research.read_public_repository(URL)
    assert result["tree_truncated"] is True and result["source_pinned"] is True
    assert {item["path"] for item in result["tree"]} == {"README.md", "docs", "src"}
    assert sum("/git/trees/" in item.url.path for item in github.requests) == 1


def test_source_remains_pinned_when_optional_discovery_is_rate_limited(github):
    github.routes[ROOT + "/git/trees/" + DOC_TREE] = httpx.Response(
        403, headers={"x-ratelimit-remaining": "0"}
    )
    result = research.read_public_repository(URL)
    assert result["source_pinned"] is True and result["commit"] == COMMIT
    assert result["tree_truncated"] is True


def test_redirects_never_change_the_approved_host_or_repository(github):
    github.routes[ROOT] = httpx.Response(
        302, headers={"Location": "http://127.0.0.1/private"}
    )
    with pytest.raises(RuntimeError, match="request failed"):
        research.read_public_repository(URL)
    assert len(github.requests) == 1


def test_selected_file_rate_limit_never_falls_back_to_unpinned_readme(
    github, monkeypatch
):
    github.routes[ROOT] = httpx.Response(403, headers={"x-ratelimit-remaining": "0"})
    monkeypatch.setattr(
        research,
        "_read_public_html_repository",
        lambda *a: pytest.fail("file reading cannot use unpinned HTML fallback"),
    )
    with pytest.raises(RuntimeError, match="request failed"):
        research.read_public_repository(URL, path="src/main.py")


def test_legacy_readme_fallback_is_labelled_rendered_and_unpinned(github, monkeypatch):
    github.routes[ROOT] = httpx.Response(403, headers={"x-ratelimit-remaining": "0"})
    monkeypatch.setattr(
        research,
        "_read_public_html_repository",
        lambda name: ("Fixture", "", "MIT", False, "main", b"Rendered README"),
    )
    result = research.read_public_repository(URL)
    assert result["readme_excerpt"] == "Rendered README"
    assert result["source_pinned"] is False
    assert result["source_representation"] == "rendered_html_text"
    assert result["source_url"] == URL
    assert result["source_kind"] == "readme" and "commit" not in result
    assert "source_path" not in result


def test_http_body_bound_refuses_oversized_json_before_decoding(github):
    sha = github.source_blob["sha"]
    github.routes[ROOT + "/git/blobs/" + sha] = httpx.Response(
        200, content=b" " * 256_001
    )
    with pytest.raises(ValueError, match="byte limit"):
        research.read_public_repository(URL, path="src/main.py")
