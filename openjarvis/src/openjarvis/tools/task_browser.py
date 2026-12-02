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
import zlib
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from types import MappingProxyType
from typing import Any
from urllib.parse import parse_qs, urlsplit
from urllib.request import getproxies

import httpx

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
_RESPONSE_BYTE_MAX = 8 * 1024 * 1024
_SCRIPT_RESPONSE_BYTE_MAX = 16 * 1024 * 1024
_SEARCH_BODY_MAX = 32_768
_REQUEST_HEADERS = frozenset(
    {
        "accept",
        "accept-language",
        "content-type",
        "origin",
        "referer",
        "user-agent",
        "x-goog-visitor-id",
        "x-youtube-client-name",
        "x-youtube-client-version",
    }
)
_RESPONSE_HEADERS = frozenset(
    {
        "content-security-policy",
        "content-type",
        "cross-origin-embedder-policy",
        "cross-origin-opener-policy",
        "cross-origin-resource-policy",
        "referrer-policy",
        "x-content-type-options",
    }
)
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
    def __init__(self, code: str, *, error_stage: str | None = None, **details):
        super().__init__(code)
        self.details = details
        if error_stage is not None:
            self.details["error_stage"] = error_stage


def _safe_error(error: Exception) -> dict[str, str]:
    """Do not persist upstream messages, URLs, headers or traceback text."""
    detail = {"error_type": type(error).__name__}
    message = str(error)
    browser_code = re.search(r"\bnet::ERR_[A-Z0-9_]{1,60}\b", message)
    if browser_code:
        detail["browser_error"] = browser_code.group()
    if "CERTIFICATE_VERIFY_FAILED" in message:
        detail["upstream_error"] = "TLS_CERTIFICATE_VERIFICATION_FAILED"
    elif "Header overflow" in message:
        detail["upstream_error"] = "HTTP_HEADER_OVERFLOW"
    return detail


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


def _youtube_search_body(request, query: str) -> bytes | None:
    raw = request.post_data_buffer
    if not raw or len(raw) > _SEARCH_BODY_MAX:
        return None
    try:
        encoding = request.headers.get("content-encoding", "identity").lower()
        if encoding == "gzip":
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            raw = decoder.decompress(raw, _SEARCH_BODY_MAX + 1)
            if not decoder.eof or decoder.unused_data or len(raw) > _SEARCH_BODY_MAX:
                return None
        elif encoding != "identity":
            return None
        body = json.loads(raw)
        if isinstance(body, dict) and body.get("query") == query:
            canonical = json.dumps(body, separators=(",", ":")).encode()
            return canonical if len(canonical) <= _SEARCH_BODY_MAX else None
    except (ValueError, RecursionError, zlib.error):
        pass
    return None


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
            return (
                parsed.path == "/youtubei/v1/search"
                and request.resource_type in {"xhr", "fetch"}
                and _youtube_search_body(request, query) is not None
            )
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


async def _youtube_response(
    client: httpx.AsyncClient, request, query: str = ""
) -> tuple[int, dict[str, str], bytes]:
    # Playwright Route.fetch uses Node's smaller HTTP response header limit.
    # An ordinary YouTube homepage can exceed it with CSP and other headers.
    headers = {
        key: value
        for key, value in request.headers.items()
        if key.lower() in _REQUEST_HEADERS and len(value) <= 2048
    }
    headers["accept-encoding"] = "gzip"
    content = None
    if request.method == "POST":
        content = _youtube_search_body(request, query)
        if content is None:
            raise _BrowserFailure("YOUTUBE_SEARCH_REQUEST_REJECTED")
        headers["content-type"] = "application/json"
    async with client.stream(
        request.method,
        request.url,
        headers=headers,
        content=content,
    ) as response:
        if 300 <= response.status_code < 400:
            raise _BrowserFailure(
                "YOUTUBE_REDIRECT_BLOCKED", upstream_status=response.status_code
            )
        encoding = response.headers.get("content-encoding", "identity").lower()
        if encoding not in {"identity", "gzip"}:
            raise _BrowserFailure("YOUTUBE_RESPONSE_ENCODING_UNSUPPORTED")
        content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
        byte_limit = (
            _SCRIPT_RESPONSE_BYTE_MAX
            if request.resource_type == "script"
            and content_type in {"application/javascript", "text/javascript"}
            else _RESPONSE_BYTE_MAX
        )
        decoder = (
            zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
        )
        body = bytearray()
        async for chunk in response.aiter_raw():
            if decoder is not None:
                chunk = decoder.decompress(chunk, byte_limit - len(body) + 1)
            if len(body) + len(chunk) > byte_limit:
                raise _BrowserFailure("YOUTUBE_RESPONSE_BUDGET_EXCEEDED")
            body.extend(chunk)
        if decoder is not None and (not decoder.eof or decoder.unused_data):
            raise _BrowserFailure("YOUTUBE_RESPONSE_ENCODING_INVALID")
        forwarded = {
            key: value
            for key, value in response.headers.items()
            if key in _RESPONSE_HEADERS and len(value) <= 32768
        }
        return response.status_code, forwarded, bytes(body)


async def _search(
    context, page, query: str, client: httpx.AsyncClient
) -> dict[str, Any]:
    request_count = 0
    navigation_failures: dict[str, _BrowserFailure] = {}

    async def youtube_handler(route):
        nonlocal request_count
        request_count += 1
        if request_count > _REQUEST_MAX or not _youtube_request_allowed(
            route.request, query
        ):
            await route.abort()
            return
        request = route.request
        try:
            status, headers, body = await _youtube_response(client, request, query)
            await route.fulfill(status=status, headers=headers, body=body)
        except Exception as error:
            if request.resource_type == "document":
                details = _safe_error(error)
                if isinstance(error, _BrowserFailure):
                    details.update(error.details)
                stage = (
                    "youtube_home_navigation"
                    if request.url == _YOUTUBE_ORIGIN + "/"
                    else "youtube_results_navigation"
                )
                code = (
                    str(error)
                    if isinstance(error, _BrowserFailure)
                    else ("YOUTUBE_UPSTREAM_REQUEST_FAILED")
                )
                navigation_failures[stage] = _BrowserFailure(
                    code, error_stage=stage, **details
                )
            await route.abort()

    await context.route("**/*", youtube_handler)

    try:
        response = await page.goto(
            _YOUTUBE_ORIGIN + "/", wait_until="commit", timeout=12_000
        )
    except Exception as error:
        raise navigation_failures.get("youtube_home_navigation") or _BrowserFailure(
            "YOUTUBE_HOME_NAVIGATION_FAILED",
            error_stage="youtube_home_navigation",
            **_safe_error(error),
        ) from None
    if response is None or response.status != 200 or page.url != _YOUTUBE_ORIGIN + "/":
        raise _BrowserFailure(
            "YOUTUBE_HOME_NOT_VERIFIED",
            error_stage="youtube_home_navigation",
            upstream_status=response.status if response is not None else None,
        )
    field = page.locator("input[name=search_query]")
    try:
        await field.wait_for(state="visible", timeout=15_000)
    except Exception as error:
        raise _BrowserFailure(
            "YOUTUBE_SEARCH_FIELD_NOT_FOUND",
            error_stage="youtube_search_field",
            **_safe_error(error),
        ) from None
    await field.fill(query, timeout=4000)
    if await field.input_value(timeout=2500) != query:
        raise _BrowserFailure("YOUTUBE_QUERY_INPUT_MISMATCH")
    await field.press("Enter", timeout=5000)
    try:
        await page.wait_for_url(
            lambda url: (
                _youtube_navigation_allowed(url, query)
                and urlsplit(url).path == "/results"
            ),
            timeout=9500,
        )
    except Exception as error:
        raise navigation_failures.get("youtube_results_navigation") or _BrowserFailure(
            "YOUTUBE_RESULTS_NAVIGATION_FAILED",
            error_stage="youtube_results_navigation",
            **_safe_error(error),
        ) from None
    videos = page.locator("ytd-video-renderer a#video-title[href^='/watch?']")
    try:
        await videos.first.wait_for(state="visible", timeout=8000)
    except Exception as error:
        raise _BrowserFailure(
            "YOUTUBE_RESULTS_NOT_OBSERVED",
            error_stage="youtube_results_observation",
            **_safe_error(error),
        ) from None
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
    workflow: Callable[..., Awaitable[dict]],
    cancelled: Callable[[], bool] | None,
    *,
    public: bool = False,
) -> dict[str, Any]:
    workspace = TaskWorkspace(task_id)
    started = time.monotonic()
    cleanup_verified = True
    stage = "browser_preflight"

    async def execute() -> dict:
        nonlocal cleanup_verified, stage
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            raise _BrowserFailure("BROWSER_DEPENDENCY_MISSING") from None
        addresses = await asyncio.wait_for(_public_addresses(), 5) if public else []
        upstream_proxy = _configured_proxy() if public else None
        async with AsyncExitStack() as resources:
            deny_proxy = await resources.enter_async_context(_egress_proxy([]))
            public_client = None
            if public:
                proxy = await resources.enter_async_context(
                    _egress_proxy(addresses, upstream_proxy)
                )
                public_client = await resources.enter_async_context(
                    httpx.AsyncClient(
                        proxy=proxy,
                        timeout=httpx.Timeout(8.0),
                        follow_redirects=False,
                        trust_env=False,
                        limits=httpx.Limits(max_connections=8),
                    )
                )
            # Playwright uses a disposable process profile and pipe transport.
            # Neither a persistent context nor a listening debugger is created.
            cleanup_verified = False
            stage = "chrome_launch"
            async with async_playwright() as playwright:
                browser = None
                context = None
                try:
                    browser = await playwright.chromium.launch(
                        channel="chrome",
                        headless=True,
                        chromium_sandbox=True,
                        timeout=10_000,
                        proxy={"server": deny_proxy},
                        args=_CHROME_FLAGS,
                        env=_chrome_environment(),
                    )
                    stage = "chrome_context"
                    context = await browser.new_context(
                        accept_downloads=False,
                        service_workers="block",
                        proxy={"server": deny_proxy},
                        viewport={"width": 1280, "height": 720},
                    )
                    if hasattr(context, "route_web_socket"):
                        await context.route_web_socket(
                            "**/*", lambda route: route.close()
                        )
                    page = await context.new_page()
                    stage = "browser_workflow"
                    if public_client is None:
                        result = await workflow(context, page)
                    else:
                        result = await workflow(context, page, public_client)
                finally:
                    try:
                        if context is not None:
                            try:
                                if hasattr(context, "unroute_all"):
                                    await asyncio.wait_for(
                                        context.unroute_all(behavior="ignoreErrors"), 2
                                    )
                            finally:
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
        result = {
            "verified": False,
            "error_code": str(exc),
            "error_stage": stage,
            **exc.details,
        }
    except TimeoutError:
        result = {
            "verified": False,
            "error_code": "BROWSER_TIMEOUT",
            "error_stage": stage,
        }
    except Exception as exc:
        # Browser exceptions can contain URLs, output, or local paths.
        result = {
            "verified": False,
            "error_code": "BROWSER_EXECUTION_FAILED",
            "error_stage": stage,
            **_safe_error(exc),
        }
    finally:
        if not job.done():
            job.cancel()
        await asyncio.gather(job, return_exceptions=True)
    if not cleanup_verified:
        result = {
            "verified": False,
            "error_code": "BROWSER_CLEANUP_UNVERIFIED",
            "error_stage": "browser_cleanup",
        }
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

    async def workflow(context, page, client):
        return await _search(context, page, query, client)

    return await _run(task_id, "youtube_search", workflow, cancelled, public=True)
