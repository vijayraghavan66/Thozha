"""Restricted client for Apple's built-in Safari MCP server.

Only the supervised YouTube search workflow is exposed here. The full Safari
MCP tool set includes broad tab discovery and arbitrary JavaScript execution;
those operations are intentionally not forwarded to the model.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import (
    parse_qs,
    parse_qsl,
    unquote_plus,
    urlencode,
    urljoin,
    urlsplit,
    urlunsplit,
)

SAFARI_DRIVER = "/usr/bin/safaridriver"
SAFARI_BUNDLE_ID = "com.apple.Safari"
YOUTUBE_HOME = "https://www.youtube.com/"
PUBLIC_SEARCH_HOME = "https://www.google.com/"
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


def _node_attributes(node: dict[str, Any]) -> dict[str, Any]:
    raw = node.get("attributes")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        return {
            str(item.get("name")): item.get("value")
            for item in raw
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }
    return {}


_RESEARCH_ENGINES = frozenset(
    {
        "google.com",
        "www.google.com",
        "bing.com",
        "www.bing.com",
        "duckduckgo.com",
        "www.duckduckgo.com",
    }
)
_AUTH_OR_PAYMENT_HOSTS = frozenset(
    {
        "accounts.google.com",
        "login.microsoftonline.com",
        "paypal.com",
        "www.paypal.com",
        "checkout.stripe.com",
        "accounts.apple.com",
    }
)
_GOOGLE_SEARCH_TRACKING_KEYS = frozenset(
    {"sei", "ved", "ei", "sclient", "oq", "source", "gs_lcp", "sca_esv", "iflsig"}
)


def _public_research_url(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise SafariMCPError("PUBLIC_URL_INVALID")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 443}
            or host.endswith(".local")
            or host in _AUTH_OR_PAYMENT_HOSTS
            or any(
                part in {"login", "signin", "sign-in", "checkout", "payment", "oauth"}
                for part in parsed.path.lower().split("/")
            )
        ):
            raise SafariMCPError("PUBLIC_URL_REJECTED")
        query_items = parse_qsl(parsed.query, keep_blank_values=True)
        tracking_keys = {"gclid", "fbclid", "ref_src"}
        tracking_keys.update(
            key.lower() for key, _value in query_items if key.lower().startswith("utm_")
        )
        if host in {"google.com", "www.google.com"} and parsed.path == "/search":
            tracking_keys.update(_GOOGLE_SEARCH_TRACKING_KEYS)
        query_items = [
            (key, item)
            for key, item in query_items
            if key.lower() not in tracking_keys
        ]
        if any(
            re.search(
                r"token|secret|password|passwd|credential|auth|session|signature|api[_-]?key|access[_-]?key|ticket",
                key,
                re.I,
            )
            or len(value) > 160
            or re.fullmatch(r"[A-Za-z0-9_=-]{48,}", value)
            for key, value in query_items
        ):
            raise SafariMCPError("PUBLIC_URL_QUERY_REJECTED")
        try:
            ip = ipaddress.ip_address(host)
            if not ip.is_global:
                raise SafariMCPError("PUBLIC_URL_REJECTED")
        except ValueError:
            if "." not in host or host in {"localhost", "example.invalid"}:
                raise SafariMCPError("PUBLIC_URL_REJECTED")
    except ValueError as exc:
        raise SafariMCPError("PUBLIC_URL_INVALID") from exc
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(query_items), "")
    )


def _extract_public_search_results(
    page_tree: Any, *, limit: int
) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    seen_hosts: set[str] = set()
    for node in _walk_dicts(page_tree):
        attrs = _node_attributes(node)
        raw_url = node.get("url") or node.get("href") or attrs.get("href")
        title = (
            node.get("title")
            or node.get("text")
            or node.get("aria-label")
            or node.get("label")
        )
        if (
            not isinstance(raw_url, str)
            or not isinstance(title, str)
            or not title.strip()
        ):
            continue
        try:
            candidate = urljoin("https://www.google.com/", raw_url)
            parsed = urlsplit(candidate)
            if (
                parsed.hostname
                and parsed.hostname.lower().endswith("google.com")
                and parsed.path == "/url"
            ):
                query = parse_qs(parsed.query)
                candidate = str((query.get("q") or query.get("url") or [""])[0])
            safe_url = _public_research_url(candidate)
            host = (urlsplit(safe_url).hostname or "").lower()
        except (ValueError, SafariMCPError):
            continue
        if host in _RESEARCH_ENGINES or any(
            host == engine or host.endswith("." + engine)
            for engine in _RESEARCH_ENGINES
        ):
            continue
        if host in seen_hosts:
            continue
        seen_hosts.add(host)
        node_uid = node.get("uid") or node.get("nodeUid") or node.get("nodeId")
        results.append(
            {
                "title": re.sub(r"\s+", " ", title).strip()[:240],
                "url": safe_url[:2048],
                "uid": str(node_uid or "")[:80],
            }
        )
        if len(results) >= limit:
            break
    return results


def _extract_public_page_excerpt(page_tree: Any, *, limit: int = 2400) -> str:
    """Extract visible page text as untrusted research data, omitting form values."""
    chunks: list[str] = []
    seen: set[str] = set()
    total = 0
    for node in _walk_dicts(page_tree):
        role = str(
            node.get("role") or node.get("axRole") or node.get("ariaRole") or ""
        ).casefold()
        if role in {
            "textbox",
            "searchbox",
            "combobox",
            "axtextfield",
            "axsecuretextfield",
            "axsearchfield",
        }:
            continue
        value = (
            node.get("text")
            or node.get("title")
            or node.get("label")
            or node.get("aria-label")
            or node.get("ariaLabel")
            or node.get("description")
        )
        if not isinstance(value, str):
            continue
        cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", value)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if len(cleaned) < 24 or cleaned in seen:
            continue
        seen.add(cleaned)
        piece = cleaned[:500]
        if total + len(piece) > limit:
            piece = piece[: max(0, limit - total)]
        if piece:
            chunks.append(piece)
            total += len(piece)
        if total >= limit:
            break
    return "\n".join(chunks)


def _build_click_interaction(
    descriptor: dict[str, Any], node_uid: str, purpose: str
) -> dict[str, Any]:
    schema = descriptor.get("inputSchema")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    item = (
        properties.get("interactions", {}).get("items", {})
        if isinstance(properties, dict)
        else {}
    )
    item_properties = item.get("properties") if isinstance(item, dict) else None
    if not isinstance(item_properties, dict) or not {
        "type",
        "node",
        "purpose",
    }.issubset(item_properties):
        raise SafariMCPError("SAFARI_CLICK_SCHEMA_UNSUPPORTED")
    return {
        "interactions": [{"type": "click", "node": node_uid, "purpose": purpose}],
        "fullText": True,
    }


def _history_target_matches(actual: str, expected: str) -> bool:
    try:
        actual_parts = urlsplit(_public_research_url(actual))
        expected_parts = urlsplit(_public_research_url(expected))
    except SafariMCPError:
        return False
    if (
        actual_parts.hostname != expected_parts.hostname
        or actual_parts.path != expected_parts.path
    ):
        return False
    expected_query = parse_qs(expected_parts.query)
    actual_query = parse_qs(actual_parts.query)
    return all(
        actual_query.get(key) == values for key, values in expected_query.items()
    )


def _navigate_research_history(
    client: SafariMCPClient,
    *,
    direction: str,
    expected_url: str,
) -> str:
    """Use Safari history, restoring only a previously observed URL as fallback."""
    if direction not in {"back", "forward"}:
        raise SafariMCPError("SAFARI_HISTORY_DIRECTION_INVALID")
    key = "Meta+ArrowLeft" if direction == "back" else "Meta+ArrowRight"
    try:
        client.call(
            "page_interactions",
            {
                "interactions": [
                    {
                        "type": "keyPress",
                        "value": key,
                        "purpose": (
                            f"Navigate {direction} within the task-owned "
                            "Safari research history"
                        ),
                    }
                ],
                "fullText": False,
            },
        )
        client.call("wait_for_navigation", {"timeout_seconds": 15})
        actual = _page_info(client).get("url")
        if isinstance(actual, str) and _history_target_matches(actual, expected_url):
            return "page_history_key"
    except SafariMCPError:
        pass
    # Safari MCP exposes no dedicated back/forward call. If the page-level
    # shortcut is unsupported or intercepted, navigate only to a URL observed in
    # this task's own research history.
    client.call("navigate_to_url", {"url": expected_url})
    client.call("wait_for_navigation", {"timeout_seconds": 20})
    actual = _page_info(client).get("url")
    if not isinstance(actual, str) or not _history_target_matches(actual, expected_url):
        raise SafariMCPError("SAFARI_HISTORY_RESTORE_UNVERIFIED")
    return "scoped_url_restore"


def _search_result_uid(page_tree: Any, target_url: str) -> str | None:
    canonical = _public_research_url(target_url)
    target_host = (urlsplit(canonical).hostname or "").lower()
    target_path = urlsplit(canonical).path
    for node in _walk_dicts(page_tree):
        attrs = _node_attributes(node)
        raw_url = node.get("url") or node.get("href") or attrs.get("href")
        if not isinstance(raw_url, str):
            continue
        candidate = urljoin("https://www.google.com/", raw_url)
        try:
            parsed = urlsplit(candidate)
            if (
                parsed.hostname
                and parsed.hostname.lower().endswith("google.com")
                and parsed.path == "/url"
            ):
                params = parse_qs(parsed.query)
                candidate = str((params.get("q") or params.get("url") or [""])[0])
            safe = _public_research_url(candidate)
            parsed_safe = urlsplit(safe)
        except (ValueError, SafariMCPError):
            continue
        if (
            parsed_safe.hostname or ""
        ).lower() != target_host or parsed_safe.path != target_path:
            continue
        uid = node.get("uid") or node.get("nodeUid") or node.get("nodeId")
        return str(uid) if isinstance(uid, (str, int)) else None
    return None


def _registered_domain_host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def run_public_research(
    *,
    query: str,
    source_limit: int,
    task_id: str,
    safari_session_id: str,
    evidence_dir: Path,
    cancelled=lambda: False,
    progress=lambda _step: None,
) -> dict[str, Any]:
    """Search public pages in an agent-owned Safari window for bounded excerpts."""
    if (
        not isinstance(query, str)
        or not 4 <= len(query) <= 180
        or query != query.strip()
    ):
        raise SafariMCPError("RESEARCH_QUERY_INVALID")
    if (
        not isinstance(source_limit, int)
        or isinstance(source_limit, bool)
        or not 2 <= source_limit <= 5
    ):
        raise SafariMCPError("RESEARCH_SOURCE_LIMIT_INVALID")
    if not task_id or not safari_session_id:
        raise SafariMCPError("SUPERVISOR_TASK_REQUIRED")
    deadline = time.monotonic() + 180
    client = SafariMCPClient(response_timeout=30.0)
    with _sessions_lock:
        if task_id in _sessions:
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
        target=watch_cancellation, name="thozha-safari-research-cancel", daemon=True
    )
    watcher.start()

    def check_cancelled() -> None:
        if cancelled():
            raise SafariMCPCancelled("TASK_CANCELLED")
        if time.monotonic() >= deadline:
            raise SafariMCPError("SAFARI_RESEARCH_TIMEOUT")

    try:
        check_cancelled()
        from openjarvis.mac_desktop_mcp import _run_opencomputer

        before_frontmost = _run_opencomputer("status").get("frontmostApp")
        check_cancelled()
        progress("open_agent_owned_safari_window")
        client.call("navigate_to_url", {"url": PUBLIC_SEARCH_HOME})
        home = _page_info(client)
        home_url = home.get("url") or home.get("URL")
        if not isinstance(home_url, str) or urlsplit(
            _public_research_url(home_url)
        ).hostname not in {"google.com", "www.google.com"}:
            raise SafariMCPError("PUBLIC_SEARCH_HOME_NOT_LOADED")
        controls = _read_page_json(
            client,
            evidence_dir,
            ".public-search-controls.tmp",
            includeAccessibilityAttributes=True,
            includeURLs=False,
            region="viewport",
            nodeIds="allContainers",
        )
        search_uid = _find_search_node_uid(controls)
        check_cancelled()
        progress("enter_and_submit_public_search")
        actions = _build_search_interactions(
            client.tool_descriptors["page_interactions"], query, search_uid
        )
        client.call("page_interactions", actions)
        client.call("wait_for_navigation", {"timeout_seconds": 30})
        search_page: dict[str, Any] = {}
        search_url: str | None = None
        for attempt in range(20):
            check_cancelled()
            search_page = _page_info(client)
            candidate = search_page.get("url") or search_page.get("URL")
            if isinstance(candidate, str):
                checked = _public_research_url(candidate)
                parsed = urlsplit(checked)
                query_value = parse_qs(parsed.query).get("q", [])
                if (
                    parsed.hostname in {"google.com", "www.google.com"}
                    and parsed.path == "/search"
                    and query_value
                    and query_value[0].casefold() == query.casefold()
                ):
                    search_url = checked
                    break
            if attempt < 19:
                time.sleep(0.5)
        if not search_url:
            raise SafariMCPError("PUBLIC_SEARCH_NOT_SUBMITTED")
        progress("read_public_search_results")
        results_tree = _read_page_json(
            client,
            evidence_dir,
            ".public-search-results.tmp",
            includeAccessibilityAttributes=True,
            includeURLs=True,
            region="entire_page",
            nodeIds="interactive",
            maxWordsPerParagraph=24,
        )
        candidates = _extract_public_search_results(
            results_tree, limit=source_limit * 4
        )
        if len(candidates) < source_limit:
            raise SafariMCPError("PUBLIC_SEARCH_SOURCES_INSUFFICIENT")
        progress("capture_public_search_results")
        screenshot = _save_screenshot(
            client,
            evidence_dir,
            task_id,
            filename="public-research-results.png",
        )
        sources: list[dict[str, str]] = []
        visited_hosts: set[str] = set()
        history_actions: list[str] = []
        for index, source in enumerate(candidates, 1):
            if len(sources) >= source_limit:
                break
            check_cancelled()
            source_url = _public_research_url(source["url"])
            source_host = _registered_domain_host(source_url)
            if source_host in visited_hosts:
                continue
            progress(f"open_public_source_{len(sources) + 1}")
            current_results_tree = (
                results_tree
                if not visited_hosts
                else _read_page_json(
                    client,
                    evidence_dir,
                    ".public-search-results.tmp",
                    includeAccessibilityAttributes=True,
                    includeURLs=True,
                    region="entire_page",
                    nodeIds="interactive",
                    maxWordsPerParagraph=24,
                )
            )
            result_uid = _search_result_uid(current_results_tree, source_url)
            if result_uid:
                interaction = _build_click_interaction(
                    client.tool_descriptors["page_interactions"],
                    result_uid,
                    "Open the public search result selected for this research task",
                )
                client.call("page_interactions", interaction)
                client.call("wait_for_navigation", {"timeout_seconds": 30})
            else:
                client.call("navigate_to_url", {"url": source_url})
                client.call("wait_for_navigation", {"timeout_seconds": 30})
            page = _page_info(client)
            final_url = page.get("url") or page.get("URL")
            if not isinstance(final_url, str):
                raise SafariMCPError("PUBLIC_SOURCE_URL_MISSING")
            final_url = _public_research_url(final_url)
            if _registered_domain_host(final_url) in _RESEARCH_ENGINES:
                client.call("navigate_to_url", {"url": source_url})
                client.call("wait_for_navigation", {"timeout_seconds": 30})
                page = _page_info(client)
                final_url = page.get("url") or page.get("URL")
                if not isinstance(final_url, str):
                    raise SafariMCPError("PUBLIC_SOURCE_URL_MISSING")
                final_url = _public_research_url(final_url)
            if _registered_domain_host(final_url) != source_host:
                raise SafariMCPError("PUBLIC_SOURCE_REDIRECT_REJECTED")
            page_tree = _read_page_json(
                client,
                evidence_dir,
                ".public-source-content.tmp",
                includeAccessibilityAttributes=True,
                includeURLs=False,
                region="entire_page",
                nodeIds="allContainers",
                maxWordsPerParagraph=60,
            )
            excerpt = _extract_public_page_excerpt(page_tree)
            progress(f"scroll_public_source_{len(sources) + 1}")
            client.call(
                "page_interactions",
                {
                    "interactions": [
                        {
                            "type": "scroll",
                            "scrollDelta": {"x": 0, "y": 640},
                            "purpose": "Read more of this public research source",
                        }
                    ],
                    "fullText": False,
                },
            )
            scrolled_page = _page_info(client)
            scrolled_url = scrolled_page.get("url") or scrolled_page.get("URL")
            if (
                not isinstance(scrolled_url, str)
                or _registered_domain_host(_public_research_url(scrolled_url))
                != source_host
            ):
                raise SafariMCPError("PUBLIC_SOURCE_CHANGED_DURING_SCROLL")
            lower_excerpt = _extract_public_page_excerpt(
                _read_page_json(
                    client,
                    evidence_dir,
                    ".public-source-viewport.tmp",
                    includeAccessibilityAttributes=True,
                    includeURLs=False,
                    region="viewport",
                    nodeIds="allContainers",
                    maxWordsPerParagraph=60,
                )
            )
            if lower_excerpt and lower_excerpt not in excerpt:
                excerpt = (excerpt + "\n" + lower_excerpt)[:2400]
            if len(excerpt) < 80:
                visited_hosts.add(source_host)
                history_actions.append(
                    _navigate_research_history(
                        client, direction="back", expected_url=search_url
                    )
                )
                results_tree = _read_page_json(
                    client,
                    evidence_dir,
                    ".public-search-results.tmp",
                    includeAccessibilityAttributes=True,
                    includeURLs=True,
                    region="entire_page",
                    nodeIds="interactive",
                    maxWordsPerParagraph=24,
                )
                continue
            sources.append(
                {
                    "title": str(page.get("title") or source["title"])[:240],
                    "url": final_url[:2048],
                    "excerpt": excerpt,
                }
            )
            visited_hosts.add(source_host)
            history_actions.append(
                _navigate_research_history(
                    client, direction="back", expected_url=search_url
                )
            )
            if len(sources) < source_limit:
                results_tree = _read_page_json(
                    client,
                    evidence_dir,
                    ".public-search-results.tmp",
                    includeAccessibilityAttributes=True,
                    includeURLs=True,
                    region="entire_page",
                    nodeIds="interactive",
                    maxWordsPerParagraph=24,
                )
        if len(sources) < source_limit:
            raise SafariMCPError("PUBLIC_SOURCES_INSUFFICIENT")
        history_actions.append(
            _navigate_research_history(
                client, direction="forward", expected_url=sources[-1]["url"]
            )
        )
        history_actions.append(
            _navigate_research_history(
                client, direction="back", expected_url=search_url
            )
        )
        check_cancelled()
        progress("return_to_public_results")
        final_page = _page_info(client)
        final_url = final_page.get("url") or final_page.get("URL")
        if (
            not isinstance(final_url, str)
            or urlsplit(_public_research_url(final_url)).path != "/search"
        ):
            progress("return_to_public_results")
            client.call("navigate_to_url", {"url": search_url})
            client.call("wait_for_navigation", {"timeout_seconds": 30})
            final_page = _page_info(client)
            final_url = final_page.get("url") or final_page.get("URL")
        final_url = _public_research_url(final_url)
        after_frontmost = _run_opencomputer("status").get("frontmostApp")
        watcher_stop.set()
        return {
            "safari_session_id": safari_session_id,
            "query": query,
            "source_count": len(sources),
            "sources": sources,
            "history_actions": history_actions,
            "search_url": final_url,
            "screenshot_artifact": screenshot,
            "foreground_before": before_frontmost,
            "foreground_after": after_frontmost,
            "foreground_changed": before_frontmost != after_frontmost,
        }
    except Exception:
        with _sessions_lock:
            _sessions.pop(task_id, None)
        watcher_stop.set()
        client.close()
        raise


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
                    if isinstance(item, dict) and isinstance(item.get("name"), str)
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


def _save_screenshot(
    client: SafariMCPClient,
    evidence_dir: Path,
    task_id: str,
    *,
    filename: str = "youtube-search-results.png",
) -> str:
    evidence_dir = Path(evidence_dir).resolve(strict=True)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}\.png", filename):
        raise SafariMCPError("SAFARI_SCREENSHOT_FILENAME_INVALID")
    path = evidence_dir / filename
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
        check_cancelled()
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
