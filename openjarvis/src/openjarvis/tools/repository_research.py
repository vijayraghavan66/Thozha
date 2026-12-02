"""Read-only public GitHub research and task-owned reports."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

from openjarvis.tasks.task_workspace import TaskWorkspace

_PROJECT = re.compile(r"https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9_.-]{1,100})\Z")
_MAX_BODY = 160_000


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


def read_public_repository(url: str) -> dict[str, Any]:
    match = _PROJECT.fullmatch(url)
    if match is None or match[2] in {".", ".."}:
        raise ValueError("expected a canonical GitHub project URL")
    name = f"{match[1]}/{match[2]}"
    route = f"/repos/{name}"
    try:
        with httpx.Client(
            base_url="https://api.github.com", timeout=7.0, follow_redirects=False,
            headers={"User-Agent": "Thozha-public-repository-research"},
        ) as client:
            data = json.loads(_get(client, route, "application/vnd.github+json"))
            if (
                data.get("private") is not False
                or str(data.get("full_name", "")).casefold() != name.casefold()
            ):
                raise ValueError("GitHub returned a different or non-public repository")
            readme = _get(client, f"{route}/readme", "application/vnd.github.raw+json")
            description = str(data.get("description") or "")[:500]
            language = str(data.get("language") or "")[:80]
            license_id = str((data.get("license") or {}).get("spdx_id") or "")[:80]
            archived = data.get("archived") is True
    except httpx.HTTPStatusError as exc:
        response = exc.response
        if (
            response.status_code != 403
            or response.headers.get("x-ratelimit-remaining") != "0"
        ):
            raise RuntimeError("public GitHub repository request failed") from exc
        try:
            description, language, license_id, archived, branch, readme = _read_public_html_repository(name)
        except httpx.HTTPError as fallback_exc:
            raise RuntimeError("public GitHub repository fallback failed") from fallback_exc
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
        }
        return result
    except httpx.HTTPError as exc:
        raise RuntimeError("public GitHub repository request failed") from exc
    return {
        "url": url,
        "description": description,
        "language": language,
        "spdx_id": license_id,
        "archived": archived,
        "readme_excerpt": readme.decode("utf-8", errors="replace")[:8500],
        "readme_sha256": hashlib.sha256(readme).hexdigest(),
        "source_mode": "github_rest_api",
    }


class _EmbeddedRepositoryParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._in_payload = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and dict(attrs).get("data-target") == "react-app.embeddedData":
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
        base_url="https://github.com", timeout=10.0, follow_redirects=False,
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
        repo.get("public") is not True or repo.get("private") is not False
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
            item for item in about.get("overviewFiles", [])
            if isinstance(item, dict) and str(item.get("path", "")).casefold() == "readme.md"
        ),
        None,
    )
    if not isinstance(readme_entry, dict) or not isinstance(readme_entry.get("richText"), str):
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
        "artifact": str(destination), "filename": destination.name,
        "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload),
    }
