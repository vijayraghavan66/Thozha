"""Bounded headless Chrome workflows for the Supervisor's task browser.

The caller owns task authorization. This module accepts only the fixed local
diagnostic and a single public YouTube search. It never attaches to a running
browser or exposes a debugger, JavaScript execution, or general navigation.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
import socket
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from types import MappingProxyType
from typing import Any
from urllib.parse import parse_qs, urlsplit
from urllib.request import getproxies

from openjarvis.tasks.task_workspace import TaskWorkspace

FIXTURE_FILES = MappingProxyType(
    {
        "index.html": (
            "<!doctype html>\n"
            '<html><head><meta charset="utf-8">'
            "<title>Thozha Disposable DevTools Fixture</title>\n"
            '<meta http-equiv="Content-Security-Policy" content="'
            "default-src 'none'; script-src 'self' file:; "
            "connect-src http://127.0.0.1:1; img-src http://127.0.0.1:1; "
            "object-src 'none'; base-uri 'none'; form-action 'none';"
            '"></head>\n'
            "<body><h1>Disposable local JavaScript fixture</h1>"
            '<img src="http://127.0.0.1:1/thozha-fixture-missing.png">'
            '<script src="app.js"></script></body></html>\n'
        ),
        "app.js": """function triggerFixtureError() {
  return missingFixtureVariable.toLowerCase();
}
triggerFixtureError();
""",
    }
)
# This origin is fulfilled in the browser interceptor. Nothing listens there.
_FIXTURE_ORIGIN = "http://thozha-fixture.invalid"
_FIXTURE_PAGE = _FIXTURE_ORIGIN + "/index.html"
_FIXTURE_SCRIPT = _FIXTURE_ORIGIN + "/app.js"
_FAILED_REQUEST = "http://127.0.0.1:1/thozha-fixture-missing.png"

_YOUTUBE_HOST = "www.youtube.com"
_YOUTUBE_ORIGIN = f"https://{_YOUTUBE_HOST}"
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
_TIMEOUT = 38
_REQUEST_MAX = 180
_CONNECTION_MAX = 24
_BYTE_MAX = 48 * 1024 * 1024
_CHROME_FLAGS = [
    "--disable-background-networking",
    "--disable-quic",
    "--disable-sync",
    "--host-resolver-rules=MAP * ~NOTFOUND",
    "--mute-audio",
    "--no-pings",
    "--proxy-bypass-list=<-loopback>",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
]


class _BrowserFailure(RuntimeError):
    pass


def _is_global_address(value: str) -> bool:
    ip = ipaddress.ip_address(value)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


async def _public_addresses() -> list[str]:
    rows = await asyncio.get_running_loop().getaddrinfo(
        _YOUTUBE_HOST, 443, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM
    )
    addresses = list(dict.fromkeys(row[4][0] for row in rows))
    if not addresses or not all(_is_global_address(value) for value in addresses):
        raise _BrowserFailure("BROWSER_PUBLIC_DNS_REJECTED")
    return addresses


def _configured_proxy() -> tuple[str, int] | None:
    """Honor the service's configured HTTPS proxy instead of routing around it."""
    proxy = getproxies().get("https")
    if proxy is None:
        return None
    try:
        parsed = urlsplit(proxy)
        if (
            parsed.scheme == "http"
            and parsed.hostname
            and parsed.port
            and parsed.username is None
            and parsed.password is None
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
        ):
            return parsed.hostname, parsed.port
    except (TypeError, ValueError):
        pass
    raise _BrowserFailure("BROWSER_UPSTREAM_PROXY_UNSUPPORTED")


@asynccontextmanager
async def _egress_proxy(
    addresses: list[str], upstream_proxy: tuple[str, int] | None = None
):
    """Permit one public authority, preserving a configured upstream proxy."""
    active: set[asyncio.Task] = set()
    remaining = _BYTE_MAX

    async def transport(reader, writer):
        nonlocal remaining
        while data := await asyncio.wait_for(reader.read(65_536), timeout=15):
            if len(data) > remaining:
                raise _BrowserFailure("BROWSER_BYTE_BUDGET_EXCEEDED")
            remaining -= len(data)
            writer.write(data)
            await writer.drain()

    async def connect_youtube():
        if upstream_proxy:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(*upstream_proxy, limit=8192), 3
            )
            try:
                writer.write(
                    b"CONNECT www.youtube.com:443 HTTP/1.1\r\n"
                    b"Host: www.youtube.com:443\r\n\r\n"
                )
                await writer.drain()
                reply = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 6)
                status = reply.split(b"\r\n", 1)[0].split()
                if len(status) < 2 or status[1] != b"200":
                    raise _BrowserFailure("BROWSER_UPSTREAM_PROXY_REFUSED")
                return reader, writer
            except BaseException:
                writer.close()
                raise
        for address in addresses[:6]:
            try:
                return await asyncio.wait_for(asyncio.open_connection(address, 443), 2)
            except (OSError, TimeoutError):
                continue
        raise _BrowserFailure("BROWSER_PUBLIC_CONNECT_FAILED")

    async def handle(reader, writer):
        task = asyncio.current_task()
        upstream = None
        pumps = set()
        if len(active) >= _CONNECTION_MAX:
            writer.close()
            return
        active.add(task)
        try:
            headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
            first_line = headers.split(b"\r\n", 1)[0].split()
            if (
                not addresses
                or len(first_line) != 3
                or first_line[:2] != [b"CONNECT", b"www.youtube.com:443"]
                or first_line[2] not in (b"HTTP/1.0", b"HTTP/1.1")
            ):
                writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return
            upstream_reader, upstream = await connect_youtube()
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            pumps = {
                asyncio.create_task(transport(reader, upstream)),
                asyncio.create_task(transport(upstream_reader, writer)),
            }
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        except (
            OSError,
            TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
            _BrowserFailure,
        ):
            pass
        finally:
            for pump in pumps:
                pump.cancel()
            if upstream is not None:
                upstream.close()
            writer.close()
            await asyncio.gather(*pumps, return_exceptions=True)
            active.discard(task)

    server = await asyncio.start_server(handle, host="127.0.0.1", port=0, limit=8192)
    try:
        port = server.sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.close()
        handlers = set(active)
        for task in handlers:
            task.cancel()
        await asyncio.gather(*handlers, return_exceptions=True)
        await server.wait_closed()


def _chrome_environment() -> dict[str, str]:
    # Playwright's fresh profile does not require credentials or proxy passwords.
    return {
        name: os.environ[name]
        for name in ("HOME", "PATH", "TMPDIR", "LANG")
        if name in os.environ
    }


def _exception_details(payload: dict) -> dict[str, Any] | None:
    details = payload.get("exceptionDetails", {})
    if not isinstance(details, dict):
        return None
    stack = details.get("stackTrace", {})
    frames = stack.get("callFrames", []) if isinstance(stack, dict) else []
    frame = frames[0] if frames and isinstance(frames[0], dict) else {}
    source = details.get("url") or frame.get("url")
    line = details.get("lineNumber", frame.get("lineNumber"))
    column = details.get("columnNumber", frame.get("columnNumber"))
    exception = details.get("exception", {})
    if not isinstance(exception, dict):
        return None
    description = str(exception.get("description") or details.get("text") or "")
    if source != _FIXTURE_SCRIPT or line != 1 or type(line) is not int:
        return None
    message = description.split("\n", 1)[0]
    if "ReferenceError" not in message or "missingFixtureVariable" not in message:
        return None
    return {
        "message": message[:250],
        "source_url": source,
        "line": line + 1,
        "column": column + 1 if type(column) is int and column >= 0 else None,
    }


async def _diagnose(context, page) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    exception = loop.create_future()
    failure = loop.create_future()
    matching_request_ids: set[str] = set()
    session = await context.new_cdp_session(page)

    def on_exception(event):
        observed = _exception_details(event)
        if observed and not exception.done():
            exception.set_result(observed)

    def on_request(event):
        request = event.get("request", {})
        if (
            event.get("documentURL") == _FIXTURE_PAGE
            and request.get("url") == _FAILED_REQUEST
            and isinstance(event.get("requestId"), str)
            and len(matching_request_ids) < 5
        ):
            matching_request_ids.add(event["requestId"])

    def on_failure(event):
        if event.get("requestId") in matching_request_ids and not failure.done():
            error = event.get("errorText")
            if isinstance(error, str) and re.fullmatch(
                r"net::ERR_[A-Z0-9_]{1,50}", error
            ):
                failure.set_result({"url": _FAILED_REQUEST, "error": error})

    async def fixture_handler(route):
        request = route.request
        if request.method == "GET":
            if request.url == _FIXTURE_PAGE:
                await route.fulfill(
                    status=200,
                    content_type="text/html; charset=utf-8",
                    body=FIXTURE_FILES["index.html"],
                )
                return
            if request.url == _FIXTURE_SCRIPT:
                await route.fulfill(
                    status=200,
                    content_type="text/javascript; charset=utf-8",
                    body=FIXTURE_FILES["app.js"],
                )
                return
            if request.url == _FAILED_REQUEST:
                # Let Chrome report the failure. There is no permitted upstream
                # and the explicit port is blocked by Chrome's port policy.
                await route.continue_()
                return
        await route.abort()

    session.on("Runtime.exceptionThrown", on_exception)
    session.on("Network.requestWillBeSent", on_request)
    session.on("Network.loadingFailed", on_failure)
    try:
        await session.send("Runtime.enable")
        await session.send("Network.enable")
        await context.route("**/*", fixture_handler)
        response = await page.goto(_FIXTURE_PAGE, wait_until="load", timeout=8000)
        if response is None or response.status != 200 or page.url != _FIXTURE_PAGE:
            raise _BrowserFailure("BROWSER_FIXTURE_NOT_LOADED")
        await asyncio.wait({exception, failure}, timeout=3)
        result = {
            "page_url": page.url,
            "fixture_sha256": {
                name: hashlib.sha256(source.encode()).hexdigest()
                for name, source in FIXTURE_FILES.items()
            },
            "javascript_exception": exception.result() if exception.done() else None,
            "failed_request": failure.result() if failure.done() else None,
        }
        result["verified"] = bool(
            result["javascript_exception"] and result["failed_request"]
        )
        if not result["verified"]:
            result["error_code"] = "BROWSER_FIXTURE_EVIDENCE_INCOMPLETE"
        return result
    finally:
        for pending in (exception, failure):
            if not pending.done():
                pending.cancel()
        await asyncio.wait_for(session.detach(), 3)


def _youtube_navigation_allowed(url: str, query: str) -> bool:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != _YOUTUBE_HOST or parsed.fragment:
        return False
    if parsed.path == "/":
        return not parsed.query
    if parsed.path == "/results":
        args = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=8)
        return args.get("search_query") == [query] and set(args) <= {
            "search_query",
            "sp",
        }
    return False


def _youtube_request_allowed(request, query: str) -> bool:
    try:
        parsed = urlsplit(request.url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != _YOUTUBE_HOST
            or parsed.fragment
        ):
            return False
        if request.resource_type == "document":
            return request.method == "GET" and _youtube_navigation_allowed(
                request.url, query
            )
        if request.method == "POST":
            if parsed.path != "/youtubei/v1/search":
                return False
            raw_body = request.post_data
            if not raw_body or len(raw_body) > 32_768:
                return False
            body = json.loads(raw_body)
            return isinstance(body, dict) and body.get("query") == query
        return (
            request.method == "GET"
            and request.resource_type in {"stylesheet", "script"}
            and parsed.path.startswith(("/s/", "/yts/", "/youtubei/"))
        )
    except (TypeError, ValueError):
        return False


def _youtube_results(rows: list, *, limit: int = 8) -> list[dict[str, str]]:
    results = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        href, title = row.get("href"), row.get("title")
        if not isinstance(href, str) or not isinstance(title, str) or len(href) > 4096:
            continue
        parsed = urlsplit(href)
        if parsed.scheme or parsed.netloc or parsed.path != "/watch":
            continue
        video = parse_qs(parsed.query).get("v", [""])
        if len(video) != 1 or not _VIDEO_ID.fullmatch(video[0]) or video[0] in seen:
            continue
        title = " ".join(title.split())[:250]
        if title:
            seen.add(video[0])
            results.append(
                {"title": title, "url": f"{_YOUTUBE_ORIGIN}/watch?v={video[0]}"}
            )
        if len(results) >= limit:
            break
    return results


async def _search(context, page, query: str) -> dict[str, Any]:
    request_count = 0

    async def youtube_handler(route):
        nonlocal request_count
        request_count += 1
        if request_count > _REQUEST_MAX or not _youtube_request_allowed(
            route.request, query
        ):
            await route.abort()
            return
        # Continue would allow Chromium to redirect a request without passing
        # through the routing callback again. Fetch with redirects disabled.
        response = None
        try:
            response = await route.fetch(max_redirects=0, timeout=7500)
            if 300 <= response.status < 400:
                await route.abort()
            else:
                await route.fulfill(response=response)
        except Exception:
            await route.abort()
        finally:
            if response is not None:
                await response.dispose()

    await context.route("**/*", youtube_handler)

    response = await page.goto(
        _YOUTUBE_ORIGIN + "/", wait_until="domcontentloaded", timeout=12_000
    )
    if response is None or response.status != 200 or page.url != _YOUTUBE_ORIGIN + "/":
        raise _BrowserFailure("YOUTUBE_HOME_NOT_VERIFIED")
    field = page.locator("input[name=search_query]")
    try:
        await field.wait_for(state="visible", timeout=7500)
    except Exception:
        raise _BrowserFailure("YOUTUBE_SEARCH_FIELD_NOT_FOUND") from None
    await field.fill(query, timeout=4000)
    if await field.input_value(timeout=2500) != query:
        raise _BrowserFailure("YOUTUBE_QUERY_INPUT_MISMATCH")
    await field.press("Enter", timeout=5000)
    await page.wait_for_url(
        lambda url: (
            _youtube_navigation_allowed(url, query) and urlsplit(url).path == "/results"
        ),
        timeout=9500,
    )
    videos = page.locator("ytd-video-renderer a#video-title[href^='/watch?']")
    try:
        await videos.first.wait_for(state="visible", timeout=8000)
    except Exception:
        raise _BrowserFailure("YOUTUBE_RESULTS_NOT_OBSERVED") from None
    observed = await videos.evaluate_all(
        """nodes => nodes.slice(0, 32).filter(node => node.getClientRects().length)
          .map(node => ({href: node.getAttribute('href'), title: node.innerText}))"""
    )
    results = _youtube_results(observed)
    if not results or not _youtube_navigation_allowed(page.url, query):
        raise _BrowserFailure("YOUTUBE_RESULTS_NOT_VERIFIED")
    return {
        "verified": True,
        "page_url": page.url,
        "query_sha256": hashlib.sha256(query.encode()).hexdigest(),
        "result_count": len(results),
        "results": results,
    }


async def _run(
    task_id: str,
    operation: str,
    workflow: Callable[[Any, Any], Awaitable[dict]],
    cancelled: Callable[[], bool] | None,
    *,
    public: bool = False,
) -> dict[str, Any]:
    workspace = TaskWorkspace(task_id)
    started = time.monotonic()
    cleanup_verified = True

    async def execute() -> dict:
        nonlocal cleanup_verified
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            raise _BrowserFailure("BROWSER_DEPENDENCY_MISSING") from None
        addresses = await asyncio.wait_for(_public_addresses(), 5) if public else []
        upstream_proxy = _configured_proxy() if public else None
        async with _egress_proxy(addresses, upstream_proxy) as proxy:
            # Playwright uses a disposable process profile and pipe transport.
            # Neither a persistent context nor a listening debugger is created.
            cleanup_verified = False
            async with async_playwright() as playwright:
                browser = None
                context = None
                try:
                    browser = await playwright.chromium.launch(
                        channel="chrome",
                        headless=True,
                        chromium_sandbox=True,
                        timeout=10_000,
                        proxy={"server": proxy},
                        args=_CHROME_FLAGS,
                        env=_chrome_environment(),
                    )
                    context = await browser.new_context(
                        accept_downloads=False,
                        service_workers="block",
                        proxy={"server": proxy},
                        viewport={"width": 1280, "height": 720},
                    )
                    page = await context.new_page()
                    if hasattr(context, "route_web_socket"):
                        await context.route_web_socket(
                            "**/*", lambda route: route.close()
                        )
                    result = await workflow(context, page)
                finally:
                    try:
                        if context is not None:
                            await asyncio.wait_for(context.close(), 3)
                    finally:
                        if browser is not None:
                            await asyncio.wait_for(browser.close(), 4)
                            if browser.is_connected():
                                raise _BrowserFailure("BROWSER_CLEANUP_UNVERIFIED")
                        cleanup_verified = True
        return result

    job = asyncio.create_task(execute(), name=f"thozha-{workspace.browser_session_id}")
    try:
        deadline = started + _TIMEOUT
        while not job.done():
            if cancelled is not None and cancelled():
                raise _BrowserFailure("BROWSER_CANCELLED")
            if time.monotonic() >= deadline:
                raise _BrowserFailure("BROWSER_TIMEOUT")
            await asyncio.wait({job}, timeout=0.2)
        if cancelled is not None and cancelled():
            raise _BrowserFailure("BROWSER_CANCELLED")
        result = job.result()
    except _BrowserFailure as exc:
        result = {"verified": False, "error_code": str(exc)}
    except TimeoutError:
        result = {"verified": False, "error_code": "BROWSER_TIMEOUT"}
    except Exception as exc:
        # Browser exceptions can contain URLs, output, or local paths.
        result = {
            "verified": False,
            "error_code": "BROWSER_EXECUTION_FAILED",
            "error_type": type(exc).__name__,
        }
    finally:
        if not job.done():
            job.cancel()
        await asyncio.gather(job, return_exceptions=True)
    if not cleanup_verified:
        result = {"verified": False, "error_code": "BROWSER_CLEANUP_UNVERIFIED"}
    return {
        **result,
        "operation": operation,
        "headless": True,
        "browser_session_id": workspace.browser_session_id,
        "workspace_id": workspace.workspace_id,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "cleanup_verified": cleanup_verified,
    }


async def diagnose_browser_fixture(
    *,
    task_id: str,
    cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    return await _run(task_id, "diagnose_fixture", _diagnose, cancelled)


async def search_youtube(
    *,
    task_id: str,
    query: str,
    cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    if (
        not isinstance(query, str)
        or not 1 <= len(query) <= 200
        or not query.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in query)
    ):
        raise ValueError("expected a bounded YouTube search query")

    async def workflow(context, page):
        return await _search(context, page, query)

    return await _run(task_id, "youtube_search", workflow, cancelled, public=True)
