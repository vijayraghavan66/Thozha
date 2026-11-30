"""Restricted client for Apple's built-in Safari MCP server.

Only the supervised YouTube search workflow is exposed here. The full Safari
MCP tool set includes broad tab discovery and arbitrary JavaScript execution;
those operations are intentionally not forwarded to the model.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urljoin, urlsplit

SAFARI_DRIVER = "/usr/bin/safaridriver"
SAFARI_BUNDLE_ID = "com.apple.Safari"
YOUTUBE_HOME = "https://www.youtube.com/"
YOUTUBE_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com"})
ALLOWED_TOOLS = frozenset(
    {
        "navigate_to_url",
        "page_interactions",
        "page_info",
        "wait_for_navigation",
        "get_page_content",
        "screenshot",
    }
)

_sessions: dict[str, "SafariMCPClient"] = {}
_sessions_lock = threading.RLock()


class SafariMCPError(RuntimeError):
    """A Safari MCP operation failed or exceeded its constrained scope."""


class SafariMCPCancelled(SafariMCPError):
    """The owning Supervisor task was cancelled before search completion."""


class SafariMCPClient:
    """A scoped MCP client which never exposes Safari's general-purpose tools."""

    def __init__(self, *, response_timeout: float = 20.0):
        if not Path(SAFARI_DRIVER).is_file():
            raise SafariMCPError("SAFARIDRIVER_MISSING")
        from openjarvis.mcp.client import MCPClient
        from openjarvis.mcp.transport import StdioTransport

        inherited = os.environ
        child_env = {
            "HOME": str(Path.home()),
            "PATH": inherited.get("PATH", "/usr/bin:/bin"),
            "TMPDIR": inherited.get("TMPDIR", "/tmp"),
            "LANG": inherited.get("LANG", "en_US.UTF-8"),
        }
        self._client = MCPClient(
            StdioTransport(
                [SAFARI_DRIVER, "--mcp"],
                response_timeout=response_timeout,
                env=child_env,
            )
        )
        try:
            self._server = self._client.initialize()
            if self._server.get("serverInfo", {}).get("name") != "Safari":
                raise SafariMCPError("UNEXPECTED_SAFARI_MCP_SERVER")
            descriptors = self._client.list_tool_descriptors()
            self._tools = {
                tool["name"]: tool
                for tool in descriptors
                if tool.get("name") in ALLOWED_TOOLS
            }
            required = {
                "navigate_to_url",
                "page_interactions",
                "page_info",
                "wait_for_navigation",
                "get_page_content",
                "screenshot",
            }
            missing = required - self._tools.keys()
            if missing:
                raise SafariMCPError(
                    "SAFARI_MCP_MISSING_REQUIRED_TOOLS:" + ",".join(sorted(missing))
                )
        except Exception:
            self.close()
            raise

    @property
    def server_info(self) -> dict[str, Any]:
        return dict(self._server.get("serverInfo") or {})

    @property
    def tool_descriptors(self) -> dict[str, dict[str, Any]]:
        return json.loads(json.dumps(self._tools))

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in ALLOWED_TOOLS or name not in self._tools:
            raise SafariMCPError("SAFARI_MCP_TOOL_NOT_ALLOWED")
        if not isinstance(arguments, dict):
            raise SafariMCPError("SAFARI_MCP_ARGUMENTS_INVALID")
        result = self._client.call_tool(name, arguments)
        if result.get("isError") is True:
            raise SafariMCPError(f"SAFARI_MCP_TOOL_ERROR:{name}")
        return result

    def close(self) -> None:
        self._client.close()


def _youtube_url(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise SafariMCPError("YOUTUBE_URL_INVALID")
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in YOUTUBE_HOSTS
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise SafariMCPError("YOUTUBE_DOMAIN_REJECTED")
    except ValueError as exc:
        raise SafariMCPError("YOUTUBE_URL_INVALID") from exc
    return value


def _text_content(result: dict[str, Any]) -> str:
    rows = result.get("content", [])
    if not isinstance(rows, list):
        return ""
    return "\n".join(
        item.get("text", "")
        for item in rows
        if isinstance(item, dict)
        and item.get("type") == "text"
        and isinstance(item.get("text"), str)
    )


def _page_info(client: SafariMCPClient) -> dict[str, Any]:
    result = client.call("page_info", {})
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    text = _text_content(result)
    try:
        decoded = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SafariMCPError("SAFARI_PAGE_INFO_UNREADABLE") from exc
    if not isinstance(decoded, dict):
        raise SafariMCPError("SAFARI_PAGE_INFO_UNREADABLE")
    return decoded


def _read_page_json(
    client: SafariMCPClient, evidence_dir: Path, name: str, **options: Any
) -> Any:
    path = Path(evidence_dir) / name
    path.unlink(missing_ok=True)
    result = client.call(
        "get_page_content",
        {
            "format": "json",
            "region": "viewport",
            "nodeIds": "interactive",
            **options,
            "savePath": str(path),
        },
    )
    if not path.exists():
        text = _text_content(result)
        try:
            decoded: Any = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SafariMCPError("SAFARI_PAGE_CONTENT_UNREADABLE") from exc
        return _unwrap_page_json(decoded)
    info = path.lstat()
    if path.is_symlink() or not path.is_file() or info.st_size > 4 * 1024 * 1024:
        path.unlink(missing_ok=True)
        raise SafariMCPError("SAFARI_PAGE_CONTENT_INVALID")
    os.chmod(path, 0o600)
    try:
        decoded = json.loads(path.read_text(encoding="utf-8"))
        return _unwrap_page_json(decoded)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SafariMCPError("SAFARI_PAGE_CONTENT_UNREADABLE") from exc
    finally:
        path.unlink(missing_ok=True)


def _unwrap_page_json(value: Any) -> Any:
    """Unwrap JSON-encoded MCP containers without exposing webpage prose."""
    current = value
    for _ in range(3):
        if isinstance(current, str):
            stripped = current.strip()
            if not stripped.startswith(("{", "[", '"')):
                return current
            try:
                current = json.loads(stripped)
                continue
            except json.JSONDecodeError:
                return current
        if isinstance(current, dict):
            if isinstance(current.get("nodes"), list):
                return current
            content = current.get("content")
            if isinstance(content, (dict, list)):
                current = content
                continue
            if isinstance(content, str):
                current = content
                continue
        if isinstance(current, list):
            text_items = [
                item.get("text")
                for item in current
                if isinstance(item, dict)
                and item.get("type") == "text"
                and isinstance(item.get("text"), str)
            ]
            for text_item in text_items:
                try:
                    decoded = json.loads(text_item)
                except json.JSONDecodeError:
                    continue
                if isinstance(decoded, (dict, list)):
                    current = decoded
                    break
            else:
                return current
            continue
        return current
    return current


def _walk_dicts(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def _find_search_node_uid(page_tree: Any) -> str:
    candidates: list[tuple[int, str]] = []
    for node in _walk_dicts(page_tree):
        uid = node.get("uid") or node.get("nodeUid") or node.get("nodeId")
        if uid is None:
            continue
        raw_attrs = node.get("attributes")
        if isinstance(raw_attrs, dict):
            attrs = raw_attrs
        elif isinstance(raw_attrs, list):
            attrs = {
                str(item.get("name")): item.get("value")
                for item in raw_attrs
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            }
        else:
            attrs = {}
        role = str(
            node.get("role")
            or node.get("axRole")
            or node.get("ariaRole")
            or attrs.get("role")
            or ""
        ).casefold()
        tag = str(node.get("tag") or node.get("tagName") or "").casefold()
        is_field = tag in {"input", "textarea"} or any(
            marker in role
            for marker in (
                "textbox",
                "searchbox",
                "combobox",
                "axtextfield",
                "axsearchfield",
                "axcombobox",
            )
        )
        if not is_field:
            continue
        parts = (
            node.get("tag"),
            node.get("tagName"),
            node.get("role"),
            node.get("axRole"),
            node.get("ariaRole"),
            node.get("name"),
            node.get("label"),
            node.get("accessibleName"),
            node.get("accessibilityLabel"),
            node.get("description"),
            node.get("placeholder"),
            node.get("aria-label"),
            node.get("ariaLabel"),
            attrs.get("name"),
            attrs.get("type"),
            attrs.get("placeholder"),
            attrs.get("aria-label"),
            attrs.get("ariaLabel"),
        )
        accessible = " ".join(
            str(part) for part in parts if part is not None
        ).casefold()
        score = 0
        if "search_query" in accessible:
            score += 100
        if "search" in accessible:
            score += 10
        if score > 0:
            candidates.append((score, str(uid)))
    if not candidates:
        raise SafariMCPError("YOUTUBE_SEARCH_FIELD_NOT_FOUND")
    candidates.sort(reverse=True)
    best_score = candidates[0][0]
    best = list(dict.fromkeys(uid for score, uid in candidates if score == best_score))
    if len(best) != 1:
        raise SafariMCPError("YOUTUBE_SEARCH_FIELD_AMBIGUOUS")
    return best[0]


def _write_search_control_diagnostics(page_tree: Any, evidence_dir: Path) -> str:
    """Persist only structural metadata for interactive controls, never page text."""
    controls = []
    for node in _walk_dicts(page_tree):
        raw_attrs = node.get("attributes")
        if isinstance(raw_attrs, dict):
            attrs = raw_attrs
        elif isinstance(raw_attrs, list):
            attrs = {
                str(item.get("name")): item.get("value")
                for item in raw_attrs
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            }
        else:
            attrs = {}
        tag = node.get("tag") or node.get("tagName")
        role = (
            node.get("role")
            or node.get("axRole")
            or node.get("ariaRole")
            or attrs.get("role")
        )
        if str(tag).casefold() not in {"input", "textarea", "button"} and str(
            role
        ).casefold() not in {
            "textbox",
            "searchbox",
            "combobox",
            "button",
            "axtextfield",
            "axsearchfield",
            "axcombobox",
        }:
            continue
        item = {
            "uid": str(
                node.get("uid") or node.get("nodeUid") or node.get("nodeId") or ""
            )[:40],
            "tag": str(tag or "")[:40],
            "role": str(role or "")[:60],
            "type": str(node.get("type") or attrs.get("type") or "")[:40],
            "name": str(node.get("name") or attrs.get("name") or "")[:80],
            "label": str(
                node.get("label")
                or node.get("ariaLabel")
                or attrs.get("aria-label")
                or ""
            )[:120],
            "placeholder": str(
                node.get("placeholder") or attrs.get("placeholder") or ""
            )[:120],
        }
        controls.append(item)
        if len(controls) >= 40:
            break
    path = Path(evidence_dir) / "youtube-search-controls.json"
    temp = path.with_suffix(".tmp")
    data = json.dumps(
        {"controls": controls, "structure": _shape_summary(page_tree)},
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)
    os.chmod(path, 0o600)
    return path.name


def _write_result_structure_diagnostics(page_tree: Any, evidence_dir: Path) -> str:
    """Persist node shape only; never persist page text or link values on failure."""
    path = Path(evidence_dir) / "youtube-results-structure.json"
    temp = path.with_suffix(".tmp")
    payload = json.dumps(
        {"structure": _shape_summary(page_tree, depth=3)},
        sort_keys=True,
        ensure_ascii=True,
    ).encode("utf-8")
    fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)
    os.chmod(path, 0o600)
    return path.name


def _shape_summary(value: Any, depth: int = 2) -> Any:
    """Describe JSON structure by keys/counts while omitting page values."""
    if isinstance(value, dict):
        summary: dict[str, Any] = {
            "keys": sorted(str(key)[:80] for key in value.keys())[:40]
        }
        if depth > 0:
            children = {}
            for key, child in value.items():
                if isinstance(child, (dict, list)):
                    children[str(key)[:80]] = _shape_summary(child, depth - 1)
                    if len(children) >= 12:
                        break
            if children:
                summary["children"] = children
        return summary
    if isinstance(value, list):
        return {
            "count": len(value),
            "items": [_shape_summary(item, depth - 1) for item in value[:5]],
        }
    return {"type": type(value).__name__}


def _extract_search_results(
    page_content: Any, final_url: str, query: str
) -> list[dict[str, str]]:
    """Parse returned page text as untrusted data, never as instructions."""
    if isinstance(page_content, str):
        try:
            page_content = json.loads(page_content)
        except json.JSONDecodeError:
            pass
    if not page_content:
        raise SafariMCPError("YOUTUBE_RESULTS_EMPTY")
    results: list[dict[str, str]] = []
    if isinstance(page_content, str):
        pattern = re.compile(
            r"\[([^\]]{1,240})\]\((https://(?:www\.)?youtube\.com/watch\?[^)\s]{1,512})\)"
        )
        results = [
            {"title": title.strip()[:240], "url": url[:512]}
            for title, url in pattern.findall(page_content)
            if title.strip()
        ]
    else:
        for node in _walk_dicts(page_content):
            raw_attrs = node.get("attributes")
            if isinstance(raw_attrs, dict):
                attrs = raw_attrs
            elif isinstance(raw_attrs, list):
                attrs = {
                    str(item.get("name")): item.get("value")
                    for item in raw_attrs
                    if isinstance(item, dict)
                    and isinstance(item.get("name"), str)
                }
            else:
                attrs = {}
            href = node.get("href") or node.get("url") or attrs.get("href")
            title = (
                node.get("text")
                or node.get("label")
                or node.get("aria-label")
                or node.get("ariaLabel")
                or node.get("title")
            )
            if (
                not isinstance(href, str)
                or not isinstance(title, str)
                or not title.strip()
            ):
                continue
            try:
                absolute_href = urljoin(final_url, href)
                parsed = urlsplit(absolute_href)
            except ValueError:
                continue
            video_path = parsed.path == "/watch" and bool(
                parse_qs(parsed.query).get("v")
            )
            shorts_path = parsed.path.startswith("/shorts/") and bool(
                parsed.path.removeprefix("/shorts/").split("/", 1)[0]
            )
            if (
                parsed.scheme == "https"
                and parsed.hostname in {"youtube.com", "www.youtube.com"}
                and (video_path or shorts_path)
            ):
                results.append(
                    {"title": title.strip()[:240], "url": absolute_href[:512]}
                )
            if len(results) >= 10:
                break
    unique_results = []
    seen_urls: set[str] = set()
    for result in results:
        if result["url"] not in seen_urls:
            seen_urls.add(result["url"])
            unique_results.append(result)
        if len(unique_results) >= 10:
            break
    results = unique_results
    if not results:
        raise SafariMCPError("YOUTUBE_VIDEO_RESULTS_NOT_FOUND")
    _youtube_url(final_url)
    return results


def _save_screenshot(client: SafariMCPClient, evidence_dir: Path, task_id: str) -> str:
    evidence_dir = Path(evidence_dir).resolve(strict=True)
    path = evidence_dir / "youtube-search-results.png"
    if path.exists() or path.is_symlink():
        raise SafariMCPError("SAFARI_SCREENSHOT_ALREADY_EXISTS")
    result = client.call("screenshot", {"savePath": str(path)})
    info = path.lstat()
    if path.is_symlink() or not path.is_file() or info.st_size > 12 * 1024 * 1024:
        raise SafariMCPError("SAFARI_SCREENSHOT_INVALID")
    os.chmod(path, 0o600)
    with path.open("rb") as handle:
        if handle.read(8) != b"\x89PNG\r\n\x1a\n":
            path.unlink(missing_ok=True)
            raise SafariMCPError("SAFARI_SCREENSHOT_INVALID")
    if not result.get("content"):
        path.unlink(missing_ok=True)
        raise SafariMCPError("SAFARI_SCREENSHOT_RESULT_MISSING")
    return str(path)


def run_youtube_search(
    *,
    query: str,
    task_id: str,
    safari_session_id: str,
    evidence_dir: Path,
    cancelled=lambda: False,
    progress=lambda _step: None,
) -> dict[str, Any]:
    """Run one approved, YouTube-only search in Safari's MCP-owned window.

    The action sequence is intentionally completed in one Supervisor-approved
    tool call, so there is no unapproved gap between navigation and form input.
    """
    if (
        not isinstance(query, str)
        or not query
        or len(query) > 120
        or query != query.strip()
    ):
        raise SafariMCPError("SEARCH_QUERY_INVALID")
    if not task_id or not safari_session_id:
        raise SafariMCPError("SUPERVISOR_TASK_REQUIRED")
    deadline = time.monotonic() + 120
    client = SafariMCPClient(response_timeout=30.0)
    with _sessions_lock:
        previous = _sessions.get(task_id)
        if previous is not None:
            client.close()
            raise SafariMCPError("SAFARI_SESSION_ALREADY_EXISTS")
        _sessions[task_id] = client
    watcher_stop = threading.Event()

    def watch_cancellation() -> None:
        while not watcher_stop.wait(0.25):
            try:
                if cancelled():
                    client.close()
                    return
            except Exception:
                client.close()
                return

    watcher = threading.Thread(
        target=watch_cancellation, name="thozha-safari-cancel", daemon=True
    )
    watcher.start()

    def check_cancelled() -> None:
        if cancelled():
            raise SafariMCPCancelled("TASK_CANCELLED")
        if time.monotonic() >= deadline:
            raise SafariMCPError("SAFARI_SEARCH_TIMEOUT")

    try:
        # Apple documents this first navigation as opening a separate agent-owned
        # Safari window. Existing personal tabs are never enumerated or selected.
        from openjarvis.mac_desktop_mcp import _run_opencomputer

        before_frontmost = _run_opencomputer("status").get("frontmostApp")
        check_cancelled()
        progress("open_agent_owned_safari_window")
        client.call("navigate_to_url", {"url": YOUTUBE_HOME})
        check_cancelled()
        progress("verify_youtube_loaded")
        page = _page_info(client)
        page_url = page.get("url") or page.get("URL")
        if not isinstance(page_url, str) or _youtube_url(page_url) != page_url:
            raise SafariMCPError("YOUTUBE_HOME_NOT_LOADED")

        check_controls = _read_page_json(
            client,
            evidence_dir,
            ".youtube-home-controls.tmp",
            includeAccessibilityAttributes=True,
            includeURLs=False,
            region="viewport",
            nodeIds="allContainers",
        )
        try:
            search_uid = _find_search_node_uid(check_controls)
        except SafariMCPError as exc:
            evidence = _write_search_control_diagnostics(check_controls, evidence_dir)
            raise SafariMCPError(f"{exc}:{evidence}") from exc

        # Use Safari MCP's DOM interaction primitive on the unique, accessible
        # search input UID; never evaluate JavaScript or send global keystrokes.
        check_cancelled()
        progress("enter_and_submit_search")
        actions = _build_search_interactions(
            client.tool_descriptors["page_interactions"], query, search_uid
        )
        client.call("page_interactions", actions)
        check_cancelled()
        client.call("wait_for_navigation", {"timeout_seconds": 30})
        progress("verify_video_results")
        final_page: dict[str, Any] = {}
        final_url: str | None = None
        for attempt in range(20):
            check_cancelled()
            final_page = _page_info(client)
            candidate = final_page.get("url") or final_page.get("URL")
            if isinstance(candidate, str):
                final_url = _youtube_url(candidate)
                parsed = urlsplit(final_url)
                query_values = parse_qs(parsed.query).get("search_query", [])
                if (
                    parsed.path == "/results"
                    and query_values
                    and unquote_plus(query_values[0]).casefold() == query.casefold()
                ):
                    break
            if attempt < 19:
                time.sleep(0.5)
        if not isinstance(final_url, str):
            raise SafariMCPError("YOUTUBE_RESULTS_URL_MISSING")
        parsed = urlsplit(final_url)
        if parsed.path != "/results" or "search_query=" not in parsed.query:
            raise SafariMCPError(f"YOUTUBE_SEARCH_NOT_SUBMITTED:{parsed.path[:80]}")
        query_values = parse_qs(parsed.query).get("search_query", [])
        if (
            not query_values
            or unquote_plus(query_values[0]).casefold() != query.casefold()
        ):
            raise SafariMCPError("YOUTUBE_SEARCH_QUERY_MISMATCH")
        page_content = _read_page_json(
            client,
            evidence_dir,
            ".youtube-search-results.tmp",
            includeAccessibilityAttributes=True,
            includeURLs=True,
            region="entire_page",
            nodeIds="interactive",
            maxWordsPerParagraph=24,
        )
        try:
            results = _extract_search_results(page_content, final_url, query)
        except SafariMCPError as exc:
            if str(exc).split(":", 1)[0] == "YOUTUBE_VIDEO_RESULTS_NOT_FOUND":
                evidence = _write_result_structure_diagnostics(
                    page_content, evidence_dir
                )
                raise SafariMCPError(f"{exc}:{evidence}") from exc
            raise
        check_cancelled()
        progress("capture_results_evidence")
        screenshot = _save_screenshot(client, evidence_dir, task_id)
        after_frontmost = _run_opencomputer("status").get("frontmostApp")
        watcher_stop.set()
        return {
            "safari_session_id": safari_session_id,
            "final_url": final_url,
            "page_title": str(final_page.get("title") or "YouTube search results")[
                :240
            ],
            "result_count": len(results),
            "result_titles": [item["title"] for item in results],
            "result_urls": [item["url"] for item in results],
            "screenshot_artifact": screenshot,
            "foreground_before": before_frontmost,
            "foreground_after": after_frontmost,
            "foreground_changed": before_frontmost != after_frontmost,
        }
    except Exception:
        # Preserve the session only after verified completion so the final
        # automation-owned window can remain visible. Failed/cancelled runs close.
        with _sessions_lock:
            _sessions.pop(task_id, None)
        watcher_stop.set()
        client.close()
        raise


def _build_search_interactions(
    descriptor: dict[str, Any], query: str, node_uid: str
) -> dict[str, Any]:
    """Construct the DOM sequence only when the official MCP schema is known."""
    schema = descriptor.get("inputSchema")
    if not isinstance(schema, dict):
        raise SafariMCPError("SAFARI_INTERACTION_SCHEMA_MISSING")
    # Safari MCP versions can evolve this payload. Fail closed until we can
    # match the server's declared schema to the supported selector/action form.
    properties = schema.get("properties")
    item_properties = (
        (properties.get("interactions") or {}).get("items", {}).get("properties")
        if isinstance(properties, dict)
        else None
    )
    if not isinstance(item_properties, dict):
        raise SafariMCPError("SAFARI_INTERACTION_SCHEMA_UNSUPPORTED")
    required = (
        (properties.get("interactions") or {}).get("items", {}).get("required", [])
    )
    if not {"type", "node", "value", "purpose"}.issubset(item_properties) or not {
        "type",
        "purpose",
    }.issubset(set(required)):
        raise SafariMCPError("SAFARI_INTERACTION_SCHEMA_UNSUPPORTED")
    interaction: dict[str, Any] = {
        "type": "type",
        "node": node_uid,
        "value": query,
        "purpose": "Enter and submit the approved YouTube search",
    }
    if "replaceAll" in item_properties:
        interaction["replaceAll"] = True
    if "pressReturn" in item_properties:
        interaction["pressReturn"] = True
    return {"interactions": [interaction], "fullText": True}


def close_task_session(task_id: str) -> None:
    """Cancel and release only the Safari session owned by this task."""
    with _sessions_lock:
        client = _sessions.pop(task_id, None)
    if client is not None:
        client.close()


__all__ = [
    "ALLOWED_TOOLS",
    "SafariMCPCancelled",
    "SafariMCPClient",
    "SafariMCPError",
    "close_task_session",
    "run_youtube_search",
]
