"""Read-only public GitHub research and task-owned reports."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from collections import deque
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

import httpx

from openjarvis.tasks.task_workspace import TaskWorkspace

_PROJECT = re.compile(
    r"https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9_.-]{1,100})\Z"
)
_MAX_BODY = 160_000
_MAX_SOURCE_BYTES = 128_000
_MAX_SOURCE_CHARS = 32_000
_MAX_TREE_REQUESTS = 8
_MAX_TREE_ENTRIES = 200
_OBJECT_ID = re.compile(r"[0-9a-f]{40}\Z")
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,99}\Z")
_TEXT_SUFFIXES = frozenset(
    {
        ".py",
        ".pyi",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".java",
        ".go",
        ".rs",
        ".swift",
        ".cs",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".kt",
        ".kts",
        ".m",
        ".mm",
        ".sh",
        ".bash",
        ".ps1",
        ".bat",
        ".cmd",
        ".md",
        ".markdown",
        ".rst",
        ".txt",
        ".adoc",
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".xml",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".sass",
        ".less",
        ".sql",
        ".proto",
        ".vue",
        ".svelte",
        ".gradle",
        ".groovy",
        ".ini",
        ".cfg",
        ".conf",
        ".properties",
        ".mod",
        ".sum",
        ".lock",
        ".cmake",
        ".rb",
        ".php",
        ".ex",
        ".exs",
        ".erl",
        ".hrl",
        ".hs",
        ".lua",
        ".r",
        ".scala",
        ".clj",
        ".cljs",
        ".dart",
        ".pl",
    }
)
_TEXT_NAMES = frozenset(
    {
        "readme",
        "license",
        "licence",
        "copying",
        "notice",
        "authors",
        "changelog",
        "makefile",
        "dockerfile",
        "gemfile",
        "rakefile",
        "justfile",
    }
)


def validate_repository_path(value: Any) -> str:
    """Validate one relative source/document path without accepting a ref or URL."""
    if not isinstance(value, str) or not 1 <= len(value) <= 512:
        raise ValueError("repository source path must be 1–512 characters")
    parts = value.split("/")
    if len(parts) > 12 or any(not _PATH_SEGMENT.fullmatch(part) for part in parts):
        raise ValueError(
            "repository path must be relative, non-hidden and traversal-free"
        )
    name = parts[-1].casefold()
    if PurePosixPath(name).suffix not in _TEXT_SUFFIXES and name not in _TEXT_NAMES:
        raise ValueError(
            "repository path must select a supported source or document file"
        )
    return value


def _get(
    client: httpx.Client,
    route: str,
    media_type: str,
    *,
    max_bytes: int = _MAX_BODY,
) -> bytes:
    with client.stream("GET", route, headers={"Accept": media_type}) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes(chunk_size=8192):
            body.extend(chunk)
            if len(body) > max_bytes:
                raise ValueError("repository response exceeded the byte limit")
        return bytes(body)


def _object(
    client: httpx.Client, route: str, *, max_bytes: int = _MAX_BODY
) -> dict[str, Any]:
    value = json.loads(
        _get(client, route, "application/vnd.github+json", max_bytes=max_bytes)
    )
    if not isinstance(value, dict):
        raise ValueError("GitHub response must be an object")
    return value


def _object_id(value: Any) -> str:
    if not isinstance(value, str) or not _OBJECT_ID.fullmatch(value):
        raise ValueError("GitHub response lacks an immutable object identifier")
    return value


def _default_commit(client: httpx.Client, route: str, branch: Any) -> tuple[str, str]:
    if (
        not isinstance(branch, str)
        or not 1 <= len(branch) <= 255
        or any(ord(char) < 0x21 or ord(char) == 0x7F for char in branch)
        or any(part in {"", ".", ".."} for part in branch.split("/"))
    ):
        raise ValueError("public repository has no valid default branch")
    reference = _object(client, f"{route}/git/ref/heads/{quote(branch, safe='/')}")
    target = reference.get("object")
    if (
        reference.get("ref") != f"refs/heads/{branch}"
        or not isinstance(target, dict)
        or target.get("type") != "commit"
    ):
        raise ValueError("default branch did not resolve to its exact commit")
    commit = _object_id(target.get("sha"))
    data = _object(client, f"{route}/git/commits/{commit}")
    tree = data.get("tree")
    if data.get("sha") != commit or not isinstance(tree, dict):
        raise ValueError("GitHub returned a different commit")
    return commit, _object_id(tree.get("sha"))


def _tree(
    client: httpx.Client,
    route: str,
    sha: str,
    cache: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    if sha not in cache:
        value = _object(client, f"{route}/git/trees/{_object_id(sha)}")
        entries = value.get("tree")
        if (
            value.get("sha") != sha
            or value.get("truncated") is not False
            or not isinstance(entries, list)
            or len(entries) > 2000
            or any(not isinstance(entry, dict) for entry in entries)
        ):
            raise ValueError("repository tree is incomplete or malformed")
        names = [entry.get("path") for entry in entries]
        if any(not isinstance(name, str) for name in names) or len(set(names)) != len(
            names
        ):
            raise ValueError("repository tree contains ambiguous paths")
        cache[sha] = entries
    return cache[sha]


def _file_entry(
    client: httpx.Client,
    route: str,
    tree_sha: str,
    path: str,
    cache: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    parts = validate_repository_path(path).split("/")
    for index, part in enumerate(parts):
        entry = next(
            (
                item
                for item in _tree(client, route, tree_sha, cache)
                if item.get("path") == part
            ),
            None,
        )
        if entry is None:
            raise ValueError("selected source path does not exist at the pinned commit")
        if index < len(parts) - 1:
            if entry.get("type") != "tree" or entry.get("mode") != "040000":
                raise ValueError(
                    "source path crosses a symlink, submodule or non-directory"
                )
            tree_sha = _object_id(entry.get("sha"))
        elif entry.get("type") == "blob" and entry.get("mode") in {"100644", "100755"}:
            _object_id(entry.get("sha"))
            if (
                type(entry.get("size")) is not int
                or not 0 <= entry["size"] <= _MAX_SOURCE_BYTES
            ):
                raise ValueError("selected source exceeds the bounded file size")
            return entry
        else:
            raise ValueError(
                "source must be a regular file, not a symlink or submodule"
            )
    raise ValueError("source path did not select a file")


def _blob(client: httpx.Client, route: str, entry: dict[str, Any]) -> bytes:
    sha = entry["sha"]
    value = _object(client, f"{route}/git/blobs/{sha}", max_bytes=256_000)
    if (
        value.get("sha") != sha
        or value.get("encoding") != "base64"
        or type(value.get("size")) is not int
        or value["size"] != entry["size"]
        or not isinstance(value.get("content"), str)
    ):
        raise ValueError("repository blob differs from its pinned tree entry")
    try:
        raw = base64.b64decode("".join(value["content"].split()), validate=True)
    except ValueError as exc:
        raise ValueError("repository blob has invalid base64 content") from exc
    if (
        len(raw) != value["size"]
        or len(raw) > _MAX_SOURCE_BYTES
        or hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() != sha
    ):
        raise ValueError("repository blob content failed its object hash check")
    raw.decode("utf-8", "strict")
    if b"\0" in raw:
        raise ValueError("repository source must be UTF-8 text without NUL bytes")
    return raw


def _discover_tree(
    client: httpx.Client,
    route: str,
    root_sha: str,
    cache: dict[str, list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], bool]:
    """Return a bounded breadth-first view; never follow a symlink or submodule."""
    pending = deque([("", root_sha)])
    result: list[dict[str, Any]] = []
    reads = 0
    while pending and reads < _MAX_TREE_REQUESTS:
        prefix, sha = pending.popleft()
        entries = _tree(client, route, sha, cache)
        reads += 1
        for entry in sorted(entries, key=lambda item: item["path"]):
            name = entry["path"]
            if not _PATH_SEGMENT.fullmatch(name):
                continue
            path = f"{prefix}/{name}" if prefix else name
            if len(path) > 512 or len(path.split("/")) > 12:
                continue
            if entry.get("type") == "tree" and entry.get("mode") == "040000":
                result.append({"path": path, "type": "directory"})
                pending.append((path, _object_id(entry.get("sha"))))
            elif entry.get("type") == "blob" and entry.get("mode") in {
                "100644",
                "100755",
            }:
                try:
                    validate_repository_path(path)
                except ValueError:
                    continue
                size = entry.get("size")
                if type(size) is not int or size < 0:
                    raise ValueError("repository file size is invalid")
                result.append(
                    {
                        "path": path,
                        "type": "file",
                        "bytes": size,
                        "within_read_limit": size <= _MAX_SOURCE_BYTES,
                    }
                )
            if len(result) >= _MAX_TREE_ENTRIES:
                return result, True
    return result, bool(pending)


def read_public_repository(url: str, path: str | None = None) -> dict[str, Any]:
    """Read an explicitly scoped public repository at its resolved default commit.

    Selected file requests use Git tree modes and blob hashes, not download URLs
    or the contents API's symlink-following behavior. No repository content is
    imported, evaluated or written locally.
    """
    if not isinstance(url, str):
        raise ValueError("expected a canonical GitHub project URL")
    match = _PROJECT.fullmatch(url)
    if match is None or match[2] in {".", ".."}:
        raise ValueError("expected a canonical GitHub project URL")
    name = f"{match[1]}/{match[2]}"
    route = f"/repos/{name}"
    if path is not None:
        validate_repository_path(path)
    try:
        with httpx.Client(
            base_url="https://api.github.com",
            timeout=7.0,
            follow_redirects=False,
            headers={"User-Agent": "Thozha-public-repository-research"},
        ) as client:
            data = _object(client, route)
            if (
                data.get("private") is not False
                or str(data.get("full_name", "")).casefold() != name.casefold()
            ):
                raise ValueError("GitHub returned a different or non-public repository")
            branch = data.get("default_branch")
            commit, root_sha = _default_commit(client, route, branch)
            cache: dict[str, list[dict[str, Any]]] = {}
            if path is None:
                readme_info = _object(
                    client, f"{route}/readme?ref={commit}", max_bytes=256_000
                )
                source_path = validate_repository_path(readme_info.get("path"))
            else:
                source_path = path
            entry = _file_entry(client, route, root_sha, source_path, cache)
            source = _blob(client, route, entry)
            tree, tree_truncated = [], False
            if path is None:
                try:
                    tree, tree_truncated = _discover_tree(
                        client, route, root_sha, cache
                    )
                except (httpx.HTTPError, ValueError):
                    # The fetched source remains pinned even if discovery fails.
                    tree_truncated = True
            description = str(data.get("description") or "")[:500]
            language = str(data.get("language") or "")[:80]
            license_data = data.get("license")
            license_id = (
                str(license_data.get("spdx_id") or "")[:80]
                if isinstance(license_data, dict)
                else ""
            )
            archived = data.get("archived") is True
    except httpx.HTTPStatusError as exc:
        response = exc.response
        if (
            path is not None
            or response.status_code != 403
            or response.headers.get("x-ratelimit-remaining") != "0"
        ):
            raise RuntimeError("public GitHub repository request failed") from exc
        try:
            description, language, license_id, archived, branch, readme = (
                _read_public_html_repository(name)
            )
        except httpx.HTTPError as fallback_exc:
            raise RuntimeError(
                "public GitHub repository fallback failed"
            ) from fallback_exc
        result = {
            "url": url,
            "description": description,
            "language": language,
            "spdx_id": license_id,
            "archived": archived,
            "readme_excerpt": readme.decode("utf-8", errors="replace")[:8500],
            "readme_sha256": hashlib.sha256(readme).hexdigest(),
            "source_mode": "github_public_html_fallback",
            "default_branch": branch,
            "source_kind": "readme",
            "source_pinned": False,
            "source_representation": "rendered_html_text",
            "source_url": url,
            "source_excerpt": readme.decode("utf-8", errors="strict")[
                :_MAX_SOURCE_CHARS
            ],
            "source_sha256": hashlib.sha256(readme).hexdigest(),
            "source_bytes": len(readme),
            "source_truncated": len(readme.decode("utf-8")) > _MAX_SOURCE_CHARS,
            "tree": [],
            "tree_truncated": True,
        }
        return result
    except httpx.HTTPError as exc:
        raise RuntimeError("public GitHub repository request failed") from exc
    text = source.decode("utf-8", "strict")
    source_hash = hashlib.sha256(source).hexdigest()
    result = {
        "url": url,
        "description": description,
        "language": language,
        "spdx_id": license_id,
        "archived": archived,
        "source_mode": "github_rest_api",
        "source_kind": "readme" if path is None else "file",
        "source_pinned": True,
        "source_representation": "git_blob_utf8",
        "commit": commit,
        "default_branch": branch,
        "source_path": source_path,
        "source_url": f"{url}/blob/{commit}/{quote(source_path, safe='/')}",
        "source_excerpt": text[:_MAX_SOURCE_CHARS],
        "source_truncated": len(text) > _MAX_SOURCE_CHARS,
        "source_bytes": len(source),
        "source_sha256": source_hash,
    }
    if path is None:
        result.update(
            readme_excerpt=text[:8500],
            readme_sha256=source_hash,
            tree=tree,
            tree_truncated=tree_truncated,
            tree_omits_hidden_and_nontext=True,
        )
    return result


class _EmbeddedRepositoryParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._in_payload = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if (
            tag == "script"
            and dict(attrs).get("data-target") == "react-app.embeddedData"
        ):
            self._in_payload = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_payload:
            self._in_payload = False

    def handle_data(self, data: str) -> None:
        if self._in_payload:
            self.parts.append(data)


class _ReadmeTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"p", "br", "h1", "h2", "h3", "li", "pre", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _read_public_html_repository(
    name: str,
) -> tuple[str, str, str, bool, str, bytes]:
    with httpx.Client(
        base_url="https://github.com",
        timeout=10.0,
        follow_redirects=False,
        headers={"User-Agent": "Thozha-public-repository-research"},
    ) as client:
        html = _get(client, f"/{name}", "text/html; charset=utf-8", max_bytes=4_000_000)
    parser = _EmbeddedRepositoryParser()
    parser.feed(html.decode("utf-8", errors="replace"))
    if not parser.parts:
        raise ValueError("public GitHub repository metadata was not present")
    payload = json.loads("".join(parser.parts)).get("payload", {})
    repo = payload.get("codeViewLayoutRoute", {}).get("repo", {})
    owner = str(repo.get("ownerLogin") or "")
    repository = str(repo.get("name") or "")
    branch = str(repo.get("defaultBranch") or "")
    if (
        repo.get("public") is not True
        or repo.get("private") is not False
        or f"{owner}/{repository}".casefold() != name.casefold()
        or not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", branch)
        or ".." in branch.split("/")
    ):
        raise ValueError("GitHub returned a different or non-public repository")
    about = payload.get("codeViewRepoRoute", {}).get("overview", {})
    sidebar = about.get("sidebarAboutData", {})
    license_info = sidebar.get("repo", {}).get("license") or {}
    readme_entry = next(
        (
            item
            for item in about.get("overviewFiles", [])
            if isinstance(item, dict)
            and str(item.get("path", "")).casefold() == "readme.md"
        ),
        None,
    )
    if not isinstance(readme_entry, dict) or not isinstance(
        readme_entry.get("richText"), str
    ):
        raise ValueError("public GitHub repository page did not include its README")
    readme_parser = _ReadmeTextParser()
    readme_parser.feed(readme_entry["richText"])
    readme = " ".join(" ".join(readme_parser.parts).split()).encode("utf-8")
    language = ""
    return (
        str(sidebar.get("description") or "")[:500],
        language,
        str(license_info.get("spdxId") or "")[:80],
        repo.get("isArchived") is True,
        branch,
        readme,
    )


def write_report(task_id: str, markdown: str, *, base_dir: Path) -> dict[str, Any]:
    payload = markdown.encode("utf-8")
    if not 1 <= len(payload) <= 24_000:
        raise ValueError("report exceeds the workspace limit")
    workspace = TaskWorkspace(task_id)
    report_dir = workspace.browser_profile_path(base_dir).parent
    base_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    workspace._check_private_directory(base_dir)
    report_dir.mkdir(mode=0o700, exist_ok=True)
    workspace._check_private_directory(report_dir)
    destination = report_dir / "research-report.md"
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w+b") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
            output.seek(0)
            if output.read(len(payload) + 1) != payload:
                raise OSError("report readback did not match")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return {
        "artifact": str(destination),
        "filename": destination.name,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "bytes": len(payload),
    }
