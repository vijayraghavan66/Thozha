from __future__ import annotations

import asyncio
import gzip
import hashlib
import sys
from types import ModuleType, SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest

from openjarvis.tools import task_browser as browser


def test_fixture_is_byte_identical_to_existing_devtools_fixture():
    assert {
        name: hashlib.sha256(text.encode()).hexdigest()
        for name, text in browser.FIXTURE_FILES.items()
    } == {
        "index.html": (
            "28456ef3ccaae8936c77383b9d97f30569ddb001951d4897e59e3ea2155ae111"
        ),
        "app.js": "5972ce0c3f4b965d12d935be314f492ad80c513321d92681ab09f3c05b5712db",
    }


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "::ffff:127.0.0.1", "10.1.2.3", "::1", "224.0.0.1"]
)
def test_public_dns_validation_rejects_private_or_nonunicast_address(address):
    assert not browser._is_global_address(address)


def test_youtube_routes_are_bound_to_exact_owner_query_and_public_origin():
    query = "Avengers Doomsday trailer"
    base = "https://www.youtube.com"
    allowed = f"{base}/results?search_query=Avengers+Doomsday+trailer"
    assert browser._youtube_navigation_allowed(allowed, query)
    for url in (
        f"{base}/results?search_query=other",
        f"{base}/results?search_query=other&search_query=Avengers+Doomsday+trailer",
        f"{base}/account",
        "https://www.youtube.com.evil.invalid/",
        "https://www.youtube.com@127.0.0.1/",
        "http://www.youtube.com/",
        "file:///tmp/private.txt",
        "https://127.0.0.1/",
    ):
        assert not browser._youtube_navigation_allowed(url, query)

    search = {
        "url": f"{base}/youtubei/v1/search",
        "method": "POST",
        "resource_type": "xhr",
        "post_data_buffer": b'{"query":"Avengers Doomsday trailer"}',
        "headers": {},
    }
    assert browser._youtube_request_allowed(SimpleNamespace(**search), query)
    for change in (
        {"post_data_buffer": b'{"query":"different"}'},
        {"post_data_buffer": b"not-json"},
        {"url": f"{base}/youtubei/v1/subscribe"},
        {"url": "https://127.0.0.1/youtubei/v1/search"},
        {"url": f"{base}/s/upload.js", "method": "PUT"},
    ):
        assert not browser._youtube_request_allowed(
            SimpleNamespace(**{**search, **change}), query
        )


def test_search_relay_accepts_bounded_gzip_with_exact_query():
    query = "Avengers Doomsday trailer"
    raw = b'{"query":"Avengers Doomsday trailer"}'
    request = SimpleNamespace(
        url="https://www.youtube.com/youtubei/v1/search",
        method="POST",
        resource_type="fetch",
        post_data_buffer=gzip.compress(raw),
        headers={"content-encoding": "gzip"},
    )
    assert browser._youtube_search_body(request, query) == raw
    assert not browser._youtube_request_allowed(request, "a different query")
    assert browser._youtube_request_allowed(request, query)
    request.post_data_buffer = gzip.compress(raw + b" " * 32_768)
    assert not browser._youtube_request_allowed(request, query)
    request.post_data_buffer = gzip.compress(raw)[:-1]
    assert not browser._youtube_request_allowed(request, query)


def test_results_come_from_observed_links_and_are_scoped_and_deduplicated():
    rows = [
        {"href": "/watch?v=A1234567890&feature=tracking", "title": "Test title"},
        {"href": "/watch?v=A1234567890", "title": "Duplicate"},
        {"href": "//other.example/watch?v=A1234567890", "title": "Untrusted origin"},
        {"href": "/watch?v=malformed", "title": "Invalid ID"},
        {"href": "/signin", "title": "Out of scope navigation"},
    ]
    assert browser._youtube_results(rows) == [
        {"title": "Test title", "url": "https://www.youtube.com/watch?v=A1234567890"}
    ]


@pytest.mark.asyncio
async def test_fixture_proxy_denies_all_egress():
    async with browser._egress_proxy([]) as origin:
        address = urlsplit(origin)
        for authority in ("127.0.0.1:1", "www.youtube.com:443", "private.example:443"):
            reader, writer = await asyncio.open_connection(
                address.hostname, address.port
            )
            try:
                writer.write(f"CONNECT {authority} HTTP/1.1\r\n\r\n".encode())
                await writer.drain()
                assert (await asyncio.wait_for(reader.readline(), 2)).startswith(
                    b"HTTP/1.1 403"
                )
            finally:
                writer.close()
                await writer.wait_closed()


def exception_event(source=browser._FIXTURE_SCRIPT, line=1):
    return {
        "exceptionDetails": {
            "exception": {
                "description": (
                    "ReferenceError: missingFixtureVariable is not defined\nstack"
                ),
            },
            "lineNumber": line,
            "columnNumber": 2,
            "url": source,
        }
    }


def test_exception_is_attributed_to_exact_fixture_source_and_converted_to_one_based():
    assert browser._exception_details(exception_event()) == {
        "message": "ReferenceError: missingFixtureVariable is not defined",
        "source_url": browser._FIXTURE_SCRIPT,
        "line": 2,
        "column": 3,
    }
    assert (
        browser._exception_details(
            exception_event(source="https://other.invalid/app.js")
        )
        is None
    )
    assert browser._exception_details(exception_event(line=2)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("correct_doc", [True, False])
async def test_diagnostic_requires_same_document_request_and_browser_error(
    correct_doc, monkeypatch
):
    events = {}
    lifecycle = []

    class Session:
        def on(self, name, callback):
            events[name] = callback

        async def send(self, method):
            lifecycle.append(method)

        async def detach(self):
            lifecycle.append("detached")

    class Context:
        async def new_cdp_session(self, page):
            return Session()

        async def route(self, route_pattern, handler):
            assert route_pattern == "**/*"

    class Page:
        url = browser._FIXTURE_PAGE

        async def goto(self, url, **kwargs):
            assert url == browser._FIXTURE_PAGE
            events["Runtime.exceptionThrown"](exception_event())
            events["Network.requestWillBeSent"](
                {
                    "requestId": "7.12",
                    "documentURL": browser._FIXTURE_PAGE
                    if correct_doc
                    else "https://other.example/",
                    "request": {"url": browser._FAILED_REQUEST},
                }
            )
            events["Network.loadingFailed"](
                {"requestId": "7.12", "errorText": "net::ERR_UNSAFE_PORT"}
            )
            return SimpleNamespace(status=200)

    real_wait = asyncio.wait

    async def short_wait(*args, **kwargs):
        return await real_wait(*args, **{**kwargs, "timeout": 0.001})

    monkeypatch.setattr(browser.asyncio, "wait", short_wait)
    result = await browser._diagnose(Context(), Page())
    assert result["javascript_exception"]["line"] == 2
    assert result["verified"] is correct_doc
    if correct_doc:
        assert result["failed_request"] == {
            "url": browser._FAILED_REQUEST,
            "error": "net::ERR_UNSAFE_PORT",
        }
    else:
        assert result["failed_request"] is None
        assert result["error_code"] == "BROWSER_FIXTURE_EVIDENCE_INCOMPLETE"
    assert lifecycle == ["Runtime.enable", "Network.enable", "detached"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_at_launch", [True, False])
async def test_browser_cancellation_drains_owned_context_and_driver(
    monkeypatch, cancel_at_launch
):
    cancelled = False
    lifecycle = []

    class FakeContext:
        async def new_page(self):
            return object()

        async def close(self):
            lifecycle.append("context_closed")

    class FakeBrowser:
        async def new_context(self, **kwargs):
            assert kwargs["service_workers"] == "block"
            assert kwargs["accept_downloads"] is False
            return FakeContext()

        async def close(self):
            lifecycle.append("browser_closed")

        def is_connected(self):
            return "browser_closed" not in lifecycle

    class FakePlaywright:
        async def __aenter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(launch=self.launch))

        async def __aexit__(self, *_args):
            lifecycle.append("driver_closed")

        async def launch(self, **kwargs):
            nonlocal cancelled
            assert kwargs["headless"] is True
            assert kwargs["chromium_sandbox"] is True
            assert "--mute-audio" in kwargs["args"]
            assert kwargs["proxy"]["server"].startswith("http://127.0.0.1:")
            if cancel_at_launch:
                cancelled = True
                await asyncio.Event().wait()
            return FakeBrowser()

    fake_api = ModuleType("playwright.async_api")
    fake_api.async_playwright = FakePlaywright
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_api)

    async def workflow(_context, _page):
        nonlocal cancelled
        cancelled = True
        await asyncio.Event().wait()

    result = await asyncio.wait_for(
        browser._run("test-task", "test", workflow, lambda: cancelled), 2
    )
    assert not result["verified"]
    assert result["error_code"] == "BROWSER_CANCELLED"
    assert result["cleanup_verified"]
    assert lifecycle == (
        ["driver_closed"]
        if cancel_at_launch
        else ["context_closed", "browser_closed", "driver_closed"]
    )


class _TestResponseStream(httpx.AsyncByteStream):
    def __init__(self, body=b"response body"):
        self.body = body

    async def __aiter__(self):
        midpoint = len(self.body) // 2
        yield self.body[:midpoint]
        yield self.body[midpoint:]


@pytest.mark.asyncio
async def test_relay_accepts_large_headers_and_excludes_credentials_and_redirects():
    seen = []

    async def transport(request):
        seen.append(request)
        return httpx.Response(
            status_code=302 if len(seen) == 2 else 200,
            headers={
                "Location": "https://other.invalid/",
                "Content-Security-Policy": "script-src " + "x" * 18_000,
                "Set-Cookie": "guest=private",
                "Content-Type": "text/html",
            },
            stream=_TestResponseStream(),
        )

    request = SimpleNamespace(
        url="https://www.youtube.com/",
        method="GET",
        resource_type="document",
        headers={
            "authorization": "private",
            "cookie": "private",
            "accept": "text/html",
        },
        post_data=None,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(transport),
        follow_redirects=False,
    ) as client:
        status, headers, body = await browser._youtube_response(client, request)
        assert status == 200
        assert body == b"response body"
        assert len(headers["content-security-policy"]) > 16_384
        assert "set-cookie" not in headers and "location" not in headers
        assert (
            "authorization" not in seen[0].headers and "cookie" not in seen[0].headers
        )
        with pytest.raises(browser._BrowserFailure, match="YOUTUBE_REDIRECT_BLOCKED"):
            await browser._youtube_response(client, request)
    assert len(seen) == 2
    assert all(item.url.host == "www.youtube.com" for item in seen)


@pytest.mark.asyncio
async def test_relay_refuses_response_exceeding_budget(monkeypatch):
    monkeypatch.setattr(browser, "_RESPONSE_BYTE_MAX", 4)
    request = SimpleNamespace(
        url="https://www.youtube.com/",
        method="GET",
        resource_type="document",
        headers={},
        post_data=None,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, stream=_TestResponseStream())
        ),
    ) as client:
        with pytest.raises(browser._BrowserFailure, match="YOUTUBE_RESPONSE_BUDGET"):
            await browser._youtube_response(client, request)


def test_browser_error_diagnostics_do_not_include_upstream_text():
    error = RuntimeError("net::ERR_FAILED secret=abc https://private.invalid/path")
    assert browser._safe_error(error) == {
        "error_type": "RuntimeError",
        "browser_error": "net::ERR_FAILED",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("byte_limit", [12, 13])
async def test_relay_applies_budget_to_decompressed_gzip(monkeypatch, byte_limit):
    monkeypatch.setattr(browser, "_RESPONSE_BYTE_MAX", byte_limit)
    request = SimpleNamespace(
        url="https://www.youtube.com/",
        method="GET",
        resource_type="document",
        headers={},
        post_data=None,
    )
    response = httpx.Response(
        200,
        headers={"Content-Encoding": "gzip"},
        stream=_TestResponseStream(gzip.compress(b"response body")),
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response)
    ) as client:
        if byte_limit == 12:
            with pytest.raises(
                browser._BrowserFailure, match="YOUTUBE_RESPONSE_BUDGET"
            ):
                await browser._youtube_response(client, request)
        else:
            status, headers, body = await browser._youtube_response(client, request)
            assert status == 200 and body == b"response body"
            assert "content-encoding" not in headers
