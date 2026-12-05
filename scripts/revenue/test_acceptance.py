"""Offline acceptance-client boundaries; mocked HTTP is NOT live acceptance."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import sys

import httpx
import pytest

from openjarvis.security.private_files import ensure_private_directory, write_private_bytes

_spec = importlib.util.spec_from_file_location("revenue_acceptance_client", Path(__file__).with_name("acceptance.py"))
client_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = client_module
_spec.loader.exec_module(client_module)


@pytest.fixture
def profile():
    return client_module.Profile("https://thozha-fixture.invalid", "a" * 32, "ojd_disposable_test_token")


@pytest.mark.parametrize("url", [
    "http://thozha-fixture.invalid", "http://localhost:8000", "ftp://127.0.0.1",
    "https://user:password@thozha-fixture.invalid", "https://thozha-fixture.invalid/path",
    "https://thozha-fixture.invalid?token=private", "https://thozha-fixture.invalid#fragment",
    "https://thozha-fixture.invalid:99999", "https://thozha-fixture.invalid\\other", "https:// bad.invalid",
])
def test_non_origin_or_insecure_url_rejected(url):
    with pytest.raises(client_module.AcceptanceError):
        client_module.validate_base_url(url)


@pytest.mark.parametrize("url", ["https://thozha-fixture.invalid", "http://127.0.0.1:8000", "http://[::1]:8000"])
def test_https_or_literal_loopback_origin(url):
    assert client_module.validate_base_url(url) == url


@pytest.mark.parametrize("method,path", [
    ("POST", "/v1/jarvis/approvals/" + "a" * 32 + "/decision"),
    ("POST", "/v1/jarvis/revenue/proposals/" + "a" * 32 + "/receipt"),
    ("POST", "/v1/jarvis/revenue/policy/review"),
    ("POST", "/v1/jarvis/revenue/providers/upwork/search"),
    ("GET", "https://api.upwork.com/graphql"), ("DELETE", "/v1/jarvis/revenue/jobs"),
    ("POST", "/v1/jarvis/revenue/jobs/../../approvals/decision"),
])
def test_approval_external_send_and_arbitrary_routes_not_available(profile, method, path):
    calls = []
    client = client_module.Client(profile, transport=httpx.MockTransport(lambda request: calls.append(request)))
    try:
        with pytest.raises(client_module.AcceptanceError):
            client.request(method, path)
        assert calls == []
    finally:
        client.close()


def test_real_private_profile_and_immutable_journal_roundtrip(tmp_path, profile):
    root = tmp_path / "private"
    ensure_private_directory(root)
    token = root / "token.txt"
    config = root / "profile.json"
    write_private_bytes(token, profile.token.encode())
    write_private_bytes(config, json.dumps({"version": 1, "base_url": profile.base_url,
        "device_id": profile.device_id, "bearer_token_file": str(token)}).encode())
    loaded = client_module.load_profile(config)
    assert loaded == profile and profile.token not in repr(loaded)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"observed": True})

    client = client_module.Client(loaded, transport=httpx.MockTransport(respond))
    try:
        path = root / "journal"
        first = client_module.Session(client, path, create=True)
        first.post("fixture", client_module.ROOT + "/customers", {"record_mode": "test"})
        assert sorted(p.name for p in path.iterdir()) == ["00000000.json", "00000001.json"]
        again = client_module.Session(client, path)
        again.post("fixture", client_module.ROOT + "/customers", {"record_mode": "test"})
        assert len(list(path.iterdir())) == 2
        assert requests[0].content == requests[1].content
        assert requests[0].headers["authorization"] == "Bearer " + profile.token
        with pytest.raises(client_module.AcceptanceError):
            again.post("fixture", client_module.ROOT + "/customers", {"record_mode": "live"})
        assert len(requests) == 2
        # Deliberate fixture corruption must be detected before another request.
        (path / "00000000.json").write_bytes(b"{}")
        with pytest.raises(client_module.AcceptanceError):
            client_module.Session(client, path)
        assert len(requests) == 2
    finally:
        client.close()


@pytest.mark.parametrize("response", [
    httpx.Response(302, headers={"location": "https://unrelated.invalid/"}),
    httpx.Response(200, headers={"content-type": "text/plain"}, text="unexpected"),
    httpx.Response(200, json={"reflected": "ojd_disposable_test_token"}),
])
def test_redirect_format_or_token_reflection_stops_without_retry(profile, response):
    requests = []

    def respond(request):
        requests.append(request)
        return response

    client = client_module.Client(profile, transport=httpx.MockTransport(respond))
    try:
        with pytest.raises(client_module.AcceptanceError) as error:
            client.request("GET", client_module.ROOT + "/dashboard")
        assert profile.token not in str(error.value) and len(requests) == 1
    finally:
        client.close()


def seed_session(tmp_path, profile, handler):
    client = client_module.Client(profile, transport=httpx.MockTransport(handler))
    session = client_module.Session(client, tmp_path / "journal", create=True)
    session.state.update(customer_id="1" * 32, opportunity_id="2" * 32, proposal_id="3" * 32,
        proposal_digest="a" * 64, proposal_approval={"id": "4" * 32, "task_id": "5" * 32,
            "operation_digest": "b" * 64, "record_mode": "test", "entity_id": "3" * 32})
    session.save()
    return client, session


@pytest.mark.parametrize("status", ["PENDING", "REJECTED", "EXPIRED", "CONSUMED"])
def test_execute_stops_for_actual_owner_approval_before_any_post(tmp_path, profile, status):
    requests = []

    def respond(request):
        requests.append(request)
        if "/proposals/" in request.url.path:
            return httpx.Response(200, json={"id": "3" * 32, "opportunity_id": "2" * 32,
                "record_mode": "test", "status": "approved", "payload_digest": "a" * 64,
                "approval_id": "4" * 32, "task_id": "5" * 32})
        return httpx.Response(200, json={"id": "4" * 32, "task_id": "5" * 32, "operation": "revenue:proposal",
            "operation_digest": "b" * 64, "status": status,
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()})

    client, session = seed_session(tmp_path, profile, respond)
    try:
        with pytest.raises(client_module.AcceptanceError, match="owner approval"):
            session.execute("fixture", attest_simulated=True)
        assert len(requests) == 2 and all(request.method == "GET" for request in requests)
        assert not any("decision" in str(request.url) for request in requests)
    finally:
        client.close()


def test_no_client_success_or_wrong_fixture_can_prepare_delivery(tmp_path, profile):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"id": "6" * 32, "proposal_id": "3" * 32,
            "record_mode": "test", "status": "running", "input_revision": client_module.sha(client_module.fixture_manifest())})

    client, session = seed_session(tmp_path, profile, respond)
    session.state["job_id"] = "6" * 32
    session.save()
    try:
        with pytest.raises(client_module.AcceptanceError, match="not independently verified"):
            session.prepare_delivery()
        assert len(requests) == 1 and requests[0].method == "GET"
        with pytest.raises(client_module.AcceptanceError, match="source does not match"):
            session.check_fixture_input({"input_revision": "f" * 64}, required=True)
    finally:
        client.close()


def test_fixture_copy_only_creates_exact_source_and_tests(tmp_path):
    result = client_module.prepare_fixture(tmp_path / "fixture")
    assert result["tests_executed"] is False and result["expected_discovered_tests"] == 3
    assert result["manifest"] == client_module.fixture_manifest()
    with pytest.raises(client_module.AcceptanceError, match="never overwritten"):
        client_module.prepare_fixture(tmp_path / "fixture")


def test_prepare_uses_real_input_models_and_stops_at_pending_review(tmp_path, profile):
    from openjarvis.revenue.models import CustomerInput, OpportunityInput, ProposalInput

    requests, records = [], {}
    reference = {"id": "4" * 32, "task_id": "5" * 32, "operation_digest": "b" * 64,
        "kind": "proposal", "entity_id": "3" * 32, "revision": 1, "status": "PENDING", "record_mode": "test"}

    def respond(request):
        requests.append(request)
        route = request.url.path.removeprefix(client_module.ROOT)
        if request.method == "GET":
            assert request.url.path == "/v1/jarvis/approvals/" + reference["id"]
            return httpx.Response(200, json={**reference, "operation": "revenue:proposal"})
        body = json.loads(request.content)
        assert body.pop("requester_device_id") == profile.device_id
        assert body.pop("idempotency_key").startswith("acceptance-")
        if route == "/customers":
            value = CustomerInput.model_validate(body).model_dump()
            result = dict(value, id="1" * 32)
        elif route == "/opportunities":
            value = OpportunityInput.model_validate(body).model_dump()
            result = dict(value, id="2" * 32)
        elif route == "/proposals":
            opportunity = body.pop("opportunity_id")
            value = ProposalInput.model_validate(body).model_dump()
            result = dict(value, opportunity_id=opportunity, id="3" * 32, record_mode="test",
                          revision=1, payload_digest=client_module.sha(value))
        else:
            assert route == "/proposals/" + "3" * 32 + "/request-approval"
            assert body == {"expected_revision": 1, "expected_payload_digest": records["/proposals"]["payload_digest"]}
            result = {"entity": records["/proposals"], "approval": reference}
        records[route] = result
        return httpx.Response(200, json=result)

    client = client_module.Client(profile, transport=httpx.MockTransport(respond))
    try:
        session = client_module.Session(client, tmp_path / "journal", create=True)
        result = session.prepare()
        assert result["approval"]["status"] == "PENDING"
        assert result["record_mode"] == "test" and result["external_submission_executed"] is False
        assert [request.method for request in requests] == ["POST", "POST", "POST", "POST", "GET"]
        assert all("decision" not in str(request.url) and "/jobs" not in str(request.url) for request in requests)
        assert client_module.Session(client, session.path).state["proposal_approval"] == reference
    finally:
        client.close()


@pytest.mark.parametrize("changed", ["candidate_digest", "source_digest", "source_digest_before", "source_digest_after", "manifest_hash"])
def test_delivery_local_check_binds_all_source_receipts_to_candidate(tmp_path, profile, changed):
    client, session = seed_session(tmp_path, profile, lambda request: pytest.fail("No HTTP expected"))
    original = session.state["fixture_manifest"]
    candidate = dict(original, **{"api_logic.py": "c" * 64})
    candidate_digest = client_module.sha(candidate)
    receipt = {name: 0 for name in ("returncode", "skipped", "failures", "errors", "expected_failures", "unexpected_successes")}
    receipt.update(passed=True, runner_completed=True, runner_protocol="unittest-v1", verification_profile=True,
        source_read_only=True, source_unchanged=True, task_namespace_isolated=True, proc_access_denied=True,
        timed_out=False, tests_ran=3, source_digest=candidate_digest, source_digest_before=candidate_digest,
        source_digest_after=candidate_digest, baseline={"reproduced": True, "input_revision": client_module.sha(original),
            "source_digest_before": client_module.sha(original), "source_digest_after": client_module.sha(original),
            "tests_ran": 3, "failures": 2, "errors": 0})
    delivery = {"input_revision": client_module.sha(original), "candidate_digest": candidate_digest,
        "candidate_manifest": candidate, "acceptance_test_manifest": {name: value for name, value in original.items() if name.startswith("tests/")},
        "verification": receipt}
    try:
        session.check_delivery(delivery)
        if changed == "candidate_digest":
            delivery["candidate_digest"] = "d" * 64
        elif changed == "manifest_hash":
            candidate["api_logic.py"] = "not-a-hash"
        else:
            receipt[changed] = "d" * 64
        with pytest.raises(client_module.AcceptanceError, match="receipt"):
            session.check_delivery(delivery)
    finally:
        client.close()
