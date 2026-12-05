"""Offline transport/profile contracts; no live marketplace acceptance claim."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from openjarvis.revenue import providers
from openjarvis.security.private_files import write_private_bytes

OWNER = "device:" + "a" * 32
TOKEN = "fixture-upwork-token-not-live-123456"
NOW = datetime.now(timezone.utc)


@pytest.fixture
def profile(tmp_path):
    path = tmp_path / "upwork-profile.json"
    value = {
        "version": 1,
        "provider": "upwork_graphql",
        "enabled": True,
        "owner_actor": OWNER,
        "approved_use": "owner_directed_job_search",
        "application_use_approved": True,
        "permissions": [providers.UPWORK_SEARCH_PERMISSION],
        "policy_review_confirmed": True,
        "policy_version": providers.UPWORK_POLICY_VERSION,
        "access_token": TOKEN,
        "access_token_expires_at": (NOW + timedelta(hours=1)).isoformat(),
    }
    write_private_bytes(path, json.dumps(value).encode())
    return path, value


def _node(**changes):
    return {
        "id": "1234",
        "title": "Python fixture correction",
        "description": "Repair a bounded unittest fixture.",
        "ciphertext": "~fixture",
        "amount": {"displayValue": "25.00", "currency": "USD"},
        **changes,
    }


def _reply(nodes=None, **extra):
    return {
        "data": {
            "marketplaceJobPostingsSearch": {
                "edges": [
                    {"node": node}
                    for node in (nodes if nodes is not None else [_node()])
                ]
            }
        },
        **extra,
    }


class FixtureTransport:
    def __init__(self, payload=None, *, status=200, headers=None, body=None):
        self.calls = []
        self.response = providers.ProviderHttpResponse(
            status,
            headers or {},
            body if body is not None else json.dumps(payload or _reply()).encode(),
        )

    async def post(self, **request):
        self.calls.append(request)
        return self.response


def _search(profile, transport, **kwargs):
    return asyncio.run(
        providers.search_upwork_jobs(
            profile_path=profile[0],
            owner_actor=OWNER,
            search_expression="python unittest",
            owner_initiated=True,
            transport=transport,
            now=NOW,
            limiter=providers.UpworkRequestLimiter(),
            **kwargs,
        )
    )


def test_explicit_search_uses_fixed_official_request_and_returns_only_transient_fields(
    profile,
):
    transport = FixtureTransport(_reply([_node(private_field="never projected")]))
    before = {
        path: path.read_bytes()
        for path in profile[0].parent.iterdir()
        if path.is_file()
    }
    result = _search(profile, transport)
    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["url"] == "https://api.upwork.com/graphql"
    assert call["headers"]["Authorization"] == "Bearer " + TOKEN
    assert call["body"]["query"] == providers._SEARCH_QUERY
    assert call["body"]["variables"] == {
        "filter": {
            "searchExpression_eq": "python unittest",
            "pagination_eq": {"after": "0", "first": 5},
        }
    }
    assert result["items"] == [_node()]
    assert result["persisted"] is False and result["ranked"] is False
    assert result["sort_order"] == "RECENCY"
    assert result["source_attribution"] == "Upwork official GraphQL API"
    assert TOKEN not in str(result)
    assert before == {
        path: path.read_bytes()
        for path in profile[0].parent.iterdir()
        if path.is_file()
    }
    assert TOKEN not in repr(providers.load_upwork_profile(profile[0], OWNER, now=NOW))


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("enabled", False, "upwork_disabled"),
        ("owner_actor", "device:" + "b" * 32, "upwork_owner_refused"),
        ("application_use_approved", False, "upwork_setup_review_required"),
        ("permissions", [], "upwork_setup_review_required"),
        ("policy_review_confirmed", False, "upwork_setup_review_required"),
        ("policy_version", "older-policy", "upwork_setup_review_required"),
        ("approved_use", "autonomous_ranking", "upwork_setup_review_required"),
        pytest.param(
            "access_token_expires_at",
            (NOW - timedelta(seconds=1)).isoformat(),
            "upwork_auth_expired",
            id="expired-access-token",
        ),
        ("endpoint", "https://attacker.invalid/graphql", "upwork_profile_invalid"),
        ("access_token", "secret\r\nHeader: injected", "upwork_profile_invalid"),
        ("version", True, "upwork_profile_invalid"),
    ],
)
def test_profile_gates_fail_before_any_request(profile, field, value, reason):
    path, fields = profile
    fields[field] = value
    path.unlink()
    write_private_bytes(path, json.dumps(fields).encode())
    transport = FixtureTransport()
    with pytest.raises(providers.ProviderError, match=reason) as caught:
        _search(profile, transport)
    assert TOKEN not in str(caught.value)
    assert transport.calls == []


def test_missing_config_or_non_owner_trigger_is_disabled(profile):
    with pytest.raises(providers.ProviderError, match="upwork_not_configured"):
        providers.load_upwork_profile(None, OWNER)
    transport = FixtureTransport()
    with pytest.raises(
        providers.ProviderError, match="upwork_explicit_owner_search_required"
    ):
        asyncio.run(
            providers.search_upwork_jobs(
                profile_path=profile[0],
                owner_actor=OWNER,
                search_expression="python",
                transport=transport,
            )
        )
    assert transport.calls == []


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX file-mode/symlink boundary; Windows helper tested separately",
)
def test_profile_refuses_insecure_permissions_and_symlinks(profile):
    path, _ = profile
    path.chmod(0o644)
    with pytest.raises(providers.ProviderError, match="upwork_profile_invalid"):
        providers.load_upwork_profile(path, OWNER)
    path.chmod(0o600)
    linked = path.with_name("linked-profile.json")
    linked.symlink_to(path)
    with pytest.raises(providers.ProviderError, match="upwork_profile_invalid"):
        providers.load_upwork_profile(linked, OWNER)


def test_duplicate_profile_fields_are_refused(profile):
    path, value = profile
    raw = json.dumps(value).removesuffix("}") + ', "enabled": true}'
    path.unlink()
    write_private_bytes(path, raw.encode())
    with pytest.raises(providers.ProviderError, match="upwork_profile_invalid"):
        providers.load_upwork_profile(path, OWNER)


@pytest.mark.parametrize(
    "payload,reason",
    [
        (_reply(errors=[{"message": TOKEN}]), "upwork_graphql_error"),
        (_reply([_node()] * 6), "upwork_malformed_response"),
        (_reply([_node(title=TOKEN)]), "upwork_malformed_response"),
        (_reply([_node(description="x" * 20_001)]), "upwork_malformed_response"),
        ({"data": None}, "upwork_malformed_response"),
    ],
)
def test_failed_graphql_or_unbounded_data_never_becomes_a_success(
    profile, payload, reason
):
    transport = FixtureTransport(payload)
    with pytest.raises(providers.ProviderError, match=reason) as caught:
        _search(profile, transport)
    assert TOKEN not in str(caught.value)
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "status,reason",
    [
        (302, "upwork_request_failed"),
        (401, "upwork_auth_or_scope_refused"),
        (403, "upwork_auth_or_scope_refused"),
        (500, "upwork_request_failed"),
    ],
)
def test_error_status_does_not_follow_retry_refresh_or_expose_body(
    profile, status, reason
):
    transport = FixtureTransport(
        status=status,
        headers={"location": "https://attacker.invalid/"},
        body=TOKEN.encode(),
    )
    with pytest.raises(providers.ProviderError, match=reason) as caught:
        _search(profile, transport)
    assert len(transport.calls) == 1
    assert TOKEN not in str(caught.value)


def test_owner_concurrency_and_429_share_cooldown_without_replay(profile):
    clock = [10.0]
    gate = providers.UpworkRequestLimiter(clock=lambda: clock[0])
    transport = FixtureTransport(status=429, headers={"retry-after": "120"})

    async def run():
        async def search():
            return await providers.search_upwork_jobs(
                profile_path=profile[0],
                owner_actor=OWNER,
                search_expression="python",
                owner_initiated=True,
                transport=transport,
                limiter=gate,
                now=NOW,
            )

        results = await asyncio.gather(search(), search(), return_exceptions=True)
        assert {result.code for result in results} == {
            "upwork_rate_limited",
            "upwork_local_rate_limited",
        }
        assert len(transport.calls) == 1
        clock[0] += 61
        with pytest.raises(providers.ProviderError) as caught:
            await search()
        assert caught.value.code == "upwork_local_rate_limited"
        assert caught.value.retry_after_seconds == 59
        assert len(transport.calls) == 1

    asyncio.run(run())


def test_httpx_transport_rejects_redirect_without_contacting_target():
    calls = []

    def handle(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://attacker.invalid/"})

    transport = providers.HttpxUpworkTransport(transport=httpx.MockTransport(handle))
    result = asyncio.run(
        transport.post(url=providers.UPWORK_GRAPHQL_URL, headers={}, body={})
    )
    assert result.status_code == 302
    assert calls == [providers.UPWORK_GRAPHQL_URL]
    with pytest.raises(providers.ProviderError, match="upwork_endpoint_refused"):
        asyncio.run(
            transport.post(
                url="https://api.upwork.com.attacker.invalid/graphql",
                headers={},
                body={},
            )
        )
    assert len(calls) == 1


@pytest.mark.parametrize(
    "headers,body,reason",
    [
        ({"content-type": "text/html"}, b"not-json", "upwork_response_refused"),
        (
            {"content-type": "application/json", "content-encoding": "gzip"},
            b"",
            "upwork_response_refused",
        ),
        (
            {"content-type": "application/json"},
            b"x" * (providers.MAX_RESPONSE_BYTES + 1),
            "upwork_response_too_large",
        ),
    ],
)
def test_httpx_transport_enforces_media_encoding_and_size(headers, body, reason):
    transport = providers.HttpxUpworkTransport(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, headers=headers, content=body)
        )
    )
    with pytest.raises(providers.ProviderError, match=reason):
        asyncio.run(
            transport.post(url=providers.UPWORK_GRAPHQL_URL, headers={}, body={})
        )


def test_timeout_cancels_transport_and_never_retries(profile, monkeypatch):
    calls = []
    cancelled = []

    class SlowTransport:
        async def post(self, **kwargs):
            calls.append(True)
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)

    monkeypatch.setattr(providers, "REQUEST_TIMEOUT_SECONDS", 0.01)
    with pytest.raises(providers.ProviderError, match="upwork_request_timeout"):
        _search(profile, SlowTransport())
    assert calls == [True] and cancelled == [True]


@pytest.mark.parametrize(
    "expression", ["", " ", "x" * 513, "python\nmutation", "\ud800"]
)
def test_invalid_search_never_reaches_transport(profile, expression):
    transport = FixtureTransport()
    with pytest.raises(providers.ProviderError, match="upwork_search_invalid"):
        asyncio.run(
            providers.search_upwork_jobs(
                profile_path=profile[0],
                owner_actor=OWNER,
                search_expression=expression,
                owner_initiated=True,
                transport=transport,
                limiter=providers.UpworkRequestLimiter(),
            )
        )
    assert transport.calls == []


def test_search_text_is_only_a_variable_and_empty_results_are_truthful(profile):
    expression = 'python"}) { mutation: sendMessage }'
    transport = FixtureTransport(_reply([]))
    result = asyncio.run(
        providers.search_upwork_jobs(
            profile_path=profile[0],
            owner_actor=OWNER,
            search_expression=expression,
            owner_initiated=True,
            transport=transport,
            limiter=providers.UpworkRequestLimiter(),
        )
    )
    assert transport.calls[0]["body"]["query"] == providers._SEARCH_QUERY
    assert (
        transport.calls[0]["body"]["variables"]["filter"]["searchExpression_eq"]
        == expression
    )
    assert result["items"] == []


def test_httpx_disables_ambient_proxies_and_preserves_tls_defaults(
    profile, monkeypatch
):
    created = []
    original_client = httpx.AsyncClient

    def client(**kwargs):
        created.append(kwargs)
        return original_client(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setenv("HTTPS_PROXY", "https://attacker.invalid:3128")
    transport = providers.HttpxUpworkTransport(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json=_reply())
        )
    )
    result = _search(profile, transport)
    assert result["items"] == [_node()]
    assert created[0]["trust_env"] is False
    assert created[0]["follow_redirects"] is False
    assert created[0].get("verify", True) is True


def test_httpx_bounds_chunked_response_without_content_length():
    class OversizeStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * 200_000
            yield b"x" * 100_000

    transport = providers.HttpxUpworkTransport(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                headers={"content-type": "application/json"},
                stream=OversizeStream(),
            )
        )
    )
    with pytest.raises(providers.ProviderError, match="upwork_response_too_large"):
        asyncio.run(
            transport.post(url=providers.UPWORK_GRAPHQL_URL, headers={}, body={})
        )
