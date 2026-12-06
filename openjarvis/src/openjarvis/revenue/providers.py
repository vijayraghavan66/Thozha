"""Explicit owner-directed reads from the official Upwork GraphQL API.

This module has no scheduler, persistence, model tools, ranking, token refresh,
or write operation. Private-profile declarations are operator assertions, not
proof that Upwork approved an application. Live acceptance requires the owner's
real approved application and token; cloud tests use an injected transport only.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Mapping, Protocol

from openjarvis.security.private_files import read_private_bytes

UPWORK_GRAPHQL_URL = "https://api.upwork.com/graphql"
UPWORK_POLICY_VERSION = "6aee3ae4b081bf43cecf8f43"
UPWORK_SEARCH_PERMISSION = "Read marketplace Job Postings"
MAX_RESPONSE_BYTES = 262_144
REQUEST_TIMEOUT_SECONDS = 20
MAX_RESULTS = 5
# Documented query/fields/filter names, not model-supplied GraphQL:
# Official source: Upwork developer GraphQL API documentation, search query.
_SEARCH_QUERY = """query ThozhaSearch($filter: MarketplaceJobPostingsSearchFilter) {
  marketplaceJobPostingsSearch(marketPlaceJobFilter: $filter,
    searchType: USER_JOBS_SEARCH, sortAttributes: [{field: RECENCY}]) {
    edges { node { id title description ciphertext amount { displayValue currency } } }
  }
}"""
_PROFILE_FIELDS = frozenset(
    {
        "version",
        "provider",
        "enabled",
        "owner_actor",
        "approved_use",
        "application_use_approved",
        "permissions",
        "policy_review_confirmed",
        "policy_version",
        "access_token",
        "access_token_expires_at",
    }
)


class ProviderError(RuntimeError):
    """Safe public reason code; never include credentials or upstream content."""

    def __init__(self, code: str, *, retry_after_seconds: int | None = None):
        self.code = code
        self.retry_after_seconds = retry_after_seconds
        super().__init__(code)


@dataclass(frozen=True)
class UpworkProfile:
    owner_actor: str
    access_token: str = field(repr=False)
    access_token_expires_at: datetime


@dataclass(frozen=True)
class ProviderHttpResponse:
    status_code: int
    headers: Mapping[str, str] = field(repr=False)
    body: bytes = field(repr=False)


class UpworkTransport(Protocol):
    async def post(
        self, *, url: str, headers: Mapping[str, str], body: dict
    ) -> ProviderHttpResponse: ...


class HttpxUpworkTransport:
    """One TLS-verified request, no environment proxy, redirect, or retry."""

    def __init__(self, *, transport=None):
        # Injection is for trusted tests; it is not an HTTP/model parameter.
        self._transport = transport

    async def post(
        self, *, url: str, headers: Mapping[str, str], body: dict
    ) -> ProviderHttpResponse:
        if url != UPWORK_GRAPHQL_URL:
            raise ProviderError("upwork_endpoint_refused")
        import httpx

        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(10.0, connect=5.0),
            ) as client:
                async with client.stream(
                    "POST", url, headers=dict(headers), json=body
                ) as response:
                    # Do not read or expose error bodies, which may echo secrets.
                    if response.status_code != 200:
                        return ProviderHttpResponse(
                            response.status_code, dict(response.headers), b""
                        )
                    encoding = (
                        response.headers.get("content-encoding", "identity")
                        .strip()
                        .lower()
                    )
                    media_type = (
                        response.headers.get("content-type", "")
                        .split(";", 1)[0]
                        .strip()
                        .lower()
                    )
                    if encoding not in {"", "identity"} or media_type not in {
                        "application/json",
                        "application/graphql-response+json",
                    }:
                        raise ProviderError("upwork_response_refused")
                    length = response.headers.get("content-length")
                    if length is not None and (
                        not length.isdigit() or int(length) > MAX_RESPONSE_BYTES
                    ):
                        raise ProviderError("upwork_response_too_large")
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        chunks.extend(chunk)
                        if len(chunks) > MAX_RESPONSE_BYTES:
                            raise ProviderError("upwork_response_too_large")
                    return ProviderHttpResponse(
                        response.status_code, dict(response.headers), bytes(chunks)
                    )
        except ProviderError:
            raise
        except Exception:
            raise ProviderError("upwork_request_failed") from None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("timestamp required")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timezone required")
    return parsed.astimezone(timezone.utc)


def load_upwork_profile(
    path: Path | None, owner_actor: str, *, now: datetime | None = None
) -> UpworkProfile:
    if path is None:
        raise ProviderError("upwork_not_configured")
    if not isinstance(owner_actor, str) or not re.fullmatch(
        r"device:[0-9a-f]{32}", owner_actor
    ):
        raise ProviderError("upwork_owner_refused")
    try:
        value = json.loads(
            read_private_bytes(Path(path), max_bytes=16_384),
            object_pairs_hook=_unique_object,
        )
        if not isinstance(value, dict) or set(value) != _PROFILE_FIELDS:
            raise ValueError("profile fields invalid")
        if (
            type(value["version"]) is not int
            or value["version"] != 1
            or value["provider"] != "upwork_graphql"
        ):
            raise ValueError("profile version/provider invalid")
        if value["enabled"] is not True:
            raise ProviderError("upwork_disabled")
        if value["owner_actor"] != owner_actor:
            raise ProviderError("upwork_owner_refused")
        if (
            value["approved_use"] != "owner_directed_job_search"
            or value["application_use_approved"] is not True
            or value["permissions"] != [UPWORK_SEARCH_PERMISSION]
            or value["policy_review_confirmed"] is not True
            or value["policy_version"] != UPWORK_POLICY_VERSION
        ):
            raise ProviderError("upwork_setup_review_required")
        token = value["access_token"]
        if not isinstance(token, str) or not re.fullmatch(
            r"[A-Za-z0-9._~+/-]{16,8192}={0,2}", token
        ):
            raise ValueError("token invalid")
        expires = _timestamp(value["access_token_expires_at"])
        current = now or _utc_now()
        if current.tzinfo is None or expires <= current:
            raise ProviderError("upwork_auth_expired")
        return UpworkProfile(owner_actor, token, expires)
    except ProviderError:
        raise
    except Exception:
        raise ProviderError("upwork_profile_invalid") from None


class UpworkRequestLimiter:
    """Content-free, per-process owner gate: one request/minute, shared cooldown.

    This conservative application limit also serializes concurrent owner taps.
    It is not a claim to observe other apps or Upwork's account-wide counters.
    """

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._next_allowed: dict[str, float] = {}

    def reserve(self, owner_actor: str) -> None:
        with self._lock:
            now = self._clock()
            self._next_allowed = {
                key: value for key, value in self._next_allowed.items() if value > now
            }
            remaining = self._next_allowed.get(owner_actor, now) - now
            if remaining > 0:
                raise ProviderError(
                    "upwork_local_rate_limited",
                    retry_after_seconds=max(1, math.ceil(remaining)),
                )
            if len(self._next_allowed) >= 128:
                raise ProviderError("upwork_local_rate_limited", retry_after_seconds=60)
            self._next_allowed[owner_actor] = now + 60

    def defer(self, owner_actor: str, seconds: int) -> None:
        with self._lock:
            self._next_allowed[owner_actor] = max(
                self._next_allowed.get(owner_actor, 0), self._clock() + seconds
            )


_REQUEST_LIMITER = UpworkRequestLimiter()


def _retry_after(headers: Mapping[str, str], now: datetime) -> int:
    value = next(
        (value for key, value in headers.items() if key.lower() == "retry-after"), ""
    )
    try:
        if len(value) > 128:
            raise ValueError("unbounded retry header")
        delay = (
            int(value)
            if value.isdigit()
            else math.ceil((parsedate_to_datetime(value) - now).total_seconds())
        )
        if not 0 <= delay <= 31_536_000:
            raise ValueError("invalid retry delay")
        return max(60, delay)
    except (TypeError, ValueError, OverflowError):
        return 3600  # Missing/invalid advice never creates an immediate retry.


def _provider_text(value, *, maximum: int, token: str, nullable: bool = False):
    if value is None and nullable:
        return None
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value.encode("utf-8")) > maximum
        or token in value
        or any(ord(char) < 32 and char not in "\n\r\t" for char in value)
    ):
        raise ProviderError("upwork_malformed_response")
    return value


async def search_upwork_jobs(
    *,
    profile_path: Path | None,
    owner_actor: str,
    search_expression: str,
    owner_initiated: bool = False,
    transport: UpworkTransport | None = None,
    now: datetime | None = None,
    limiter: UpworkRequestLimiter | None = None,
) -> dict:
    """One explicitly requested search; return attributed transient source data.

    The authenticated route must establish the owner and contemporaneous request.
    This function cannot establish human intent from a model-generated string.
    It must never be exposed as an autonomous model/scheduler tool.
    """
    if owner_initiated is not True:
        raise ProviderError("upwork_explicit_owner_search_required")
    try:
        expression_bytes = (
            search_expression.encode("utf-8")
            if isinstance(search_expression, str)
            else b""
        )
    except UnicodeError:
        raise ProviderError("upwork_search_invalid") from None
    if (
        not isinstance(search_expression, str)
        or not search_expression.strip()
        or len(expression_bytes) > 512
        or any(ord(char) < 32 for char in search_expression)
    ):
        raise ProviderError("upwork_search_invalid")
    current = now or _utc_now()
    profile = load_upwork_profile(profile_path, owner_actor, now=current)
    gate = limiter if limiter is not None else _REQUEST_LIMITER
    gate.reserve(owner_actor)
    headers = {
        "Authorization": "Bearer " + profile.access_token,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
    }
    body = {
        "query": _SEARCH_QUERY,
        "variables": {
            "filter": {
                "searchExpression_eq": search_expression,
                "pagination_eq": {"after": "0", "first": MAX_RESULTS},
            }
        },
    }
    try:
        response = await asyncio.wait_for(
            (transport or HttpxUpworkTransport()).post(
                url=UPWORK_GRAPHQL_URL, headers=headers, body=body
            ),
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise ProviderError("upwork_request_timeout") from None
    except ProviderError:
        raise
    except Exception:
        raise ProviderError("upwork_request_failed") from None
    if response.status_code == 429:
        delay = _retry_after(response.headers, current)
        gate.defer(owner_actor, delay)
        raise ProviderError("upwork_rate_limited", retry_after_seconds=delay)
    if response.status_code in {401, 403}:
        raise ProviderError("upwork_auth_or_scope_refused")
    if response.status_code != 200:
        raise ProviderError("upwork_request_failed")
    try:
        if (
            not isinstance(response.body, bytes)
            or len(response.body) > MAX_RESPONSE_BYTES
        ):
            raise ProviderError("upwork_response_too_large")
        data = json.loads(response.body, object_pairs_hook=_unique_object)
        if not isinstance(data, dict):
            raise ProviderError("upwork_malformed_response")
        if data.get("errors"):
            raise ProviderError("upwork_graphql_error")
        edges = data["data"]["marketplaceJobPostingsSearch"]["edges"]
        if not isinstance(edges, list) or len(edges) > MAX_RESULTS:
            raise ProviderError("upwork_malformed_response")
        items = []
        for edge in edges:
            node = edge["node"]
            item = {
                key: _provider_text(
                    node.get(key),
                    maximum=cap,
                    token=profile.access_token,
                    nullable=key in {"description", "ciphertext"},
                )
                for key, cap in (
                    ("id", 128),
                    ("title", 500),
                    ("description", 20_000),
                    ("ciphertext", 128),
                )
            }
            amount = node.get("amount")
            item["amount"] = (
                None
                if amount is None
                else {
                    key: _provider_text(
                        amount.get(key), maximum=cap, token=profile.access_token
                    )
                    for key, cap in (("displayValue", 80), ("currency", 3))
                }
            )
            items.append(item)
    except ProviderError:
        raise
    except Exception:
        raise ProviderError("upwork_malformed_response") from None
    return {
        "provider": "upwork_graphql",
        "source_attribution": "Upwork official GraphQL API",
        "source_endpoint": UPWORK_GRAPHQL_URL,
        "retrieved_at": _utc_now().isoformat(),
        "search_expression": search_expression,
        "sort_order": "RECENCY",
        "max_results": MAX_RESULTS,
        "items": items,
        "persisted": False,
        "ranked": False,
    }
