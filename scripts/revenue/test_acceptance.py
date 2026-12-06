"""Offline acceptance-client boundaries; mocked HTTP is NOT live acceptance."""
import hashlib
import importlib.util
import json
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from openjarvis.security.private_files import (
    ensure_private_directory,
    write_private_bytes,
)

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
            "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat()})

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


class StagedApiFixture:
    """Explicit synthetic HTTP responses; no server, model or worker runs here."""

    question = "Compare the documented validation boundaries using only public sources."

    def __init__(self, tmp_path, profile):
        self.repositories = ["https://github.com/example/alpha", "https://github.com/example/beta"]
        self.calls = []
        self.proposal = {
            "id": "3" * 32, "opportunity_id": "2" * 32, "customer_id": "1" * 32,
            "record_mode": "test", "status": "approved", "payload_digest": "a" * 64,
            "approval_id": "4" * 32, "task_id": "5" * 32,
        }
        self.approval = {
            "id": "4" * 32, "task_id": "5" * 32, "operation": "revenue:proposal",
            "operation_digest": "b" * 64, "status": "APPROVED",
            "requester_device_id": profile.device_id,
            "expires_at": (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
        }
        self.job = None
        self.research = None
        self.research_request = None
        self.research_post_bodies = []
        self.accept_response_change = lambda value: value
        self.research_response_change = lambda value: value
        self.start_response_change = lambda value: value
        self.lose_research_response_once = False
        self.before_research_post = None
        self.client, self.session = seed_session(tmp_path, profile, self.respond)
        self.proposal["deadline_at"] = self.session.state["deadline_at"]

    def post_calls(self, suffix=None):
        return [request for request in self.calls if request.method == "POST"
                and (suffix is None or request.url.path.endswith(suffix))]

    def respond(self, request):
        self.calls.append(request)
        route = request.url.path
        root = client_module.ROOT
        if request.method == "GET":
            if route == root + "/proposals/" + "3" * 32:
                return httpx.Response(200, json=deepcopy(self.proposal))
            if route == "/v1/jarvis/approvals/" + "4" * 32:
                return httpx.Response(200, json=deepcopy(self.approval))
            if route == root + "/jobs/" + "6" * 32:
                assert self.job is not None
                return httpx.Response(200, json=deepcopy(self.job))
            if route == root + "/jobs/" + "6" * 32 + "/research":
                value = self.research or {"requested": False, "required_before_execution": False}
                return httpx.Response(200, json=self.research_response_change(deepcopy(value)))
            pytest.fail("Unexpected mocked GET route: " + route)
        assert request.method == "POST"
        body = json.loads(request.content)
        assert body["requester_device_id"] == self.client.profile.device_id
        assert body["idempotency_key"].startswith("acceptance-")
        if route == root + "/jobs":
            from openjarvis.revenue.models import AcceptanceEvidence

            evidence = AcceptanceEvidence.model_validate(body["acceptance_evidence"]).model_dump()
            assert body["proposal_id"] == self.proposal["id"]
            if self.job is None:
                self.job = {
                    "id": "6" * 32, "proposal_id": self.proposal["id"],
                    "proposal_digest": self.proposal["payload_digest"],
                    "customer_id": self.proposal["customer_id"], "record_mode": "test",
                    "status": "accepted", "acceptance_evidence": evidence,
                    "deadline_at": self.session.state["deadline_at"],
                    "attempts": 0, "max_attempts": 3, "task_id": None,
                    "input_revision": None, "candidate_digest": None, "expected_test_count": 3,
                }
            else:
                assert self.job["acceptance_evidence"] == evidence
            return httpx.Response(200, json=self.accept_response_change(deepcopy(self.job)))
        if route == root + "/jobs/" + "6" * 32 + "/research":
            if self.before_research_post:
                self.before_research_post(body)
            self.research_post_bodies.append(request.content)
            if self.research is None:
                self.research_request = deepcopy(body)
                self.research = {
                    "requested": True, "required_before_execution": True,
                    "id": "7" * 32, "job_id": "6" * 32, "task_id": "8" * 32,
                    "state": "QUEUED", "record_mode": "test",
                    "proposal_digest": body["expected_proposal_digest"],
                    "question": body["question"], "repositories": body["repositories"],
                    "expires_at": (datetime.now(UTC) + timedelta(minutes=20)).isoformat(),
                    "reads": 0, "max_reads": 30, "max_reads_per_task": 12,
                    "packet_digest": None, "sealed_at": None,
                    "customer_source_shared": False, "project_tests_executed": False,
                }
            else:
                assert body == self.research_request
            if self.lose_research_response_once:
                self.lose_research_response_once = False
                raise httpx.ReadTimeout("Synthetic lost response", request=request)
            # The real POST returns only _projection, even after an exact retry
            # becomes SEALED. Full packet/child evidence is a separate GET.
            projection = {name: value for name, value in deepcopy(self.research).items()
                          if name not in {"packet", "children", "task_state"}}
            return httpx.Response(200, json=self.research_response_change(projection))
        if route == root + "/jobs/" + "6" * 32 + "/start":
            assert self.job is not None
            self.job.update(
                status="running", attempts=1, task_id="f" * 32,
                input_revision=client_module.sha(self.session.state["fixture_manifest"]),
                research_packet_digest=self.research.get("packet_digest") if self.research else None,
            )
            return httpx.Response(200, json=self.start_response_change(deepcopy(self.job)))
        pytest.fail("Unexpected mocked mutation route: " + route)

    def accept(self):
        return self.session.accept(attest_simulated=True)

    def request(self):
        return self.session.request_research(list(reversed(self.repositories)), " \n" + self.question + "\t ")

    def seal(self):
        assert self.research is not None

        def result(task_id, summary):
            return {"task_id": task_id, "summary": summary, "summary_truncated": False,
                    "result_sha256": hashlib.sha256(summary.encode()).hexdigest()}

        packet = {
            "version": 1, "research_id": self.research["id"], "job_id": self.job["id"],
            "proposal_id": self.proposal["id"], "proposal_digest": self.proposal["payload_digest"],
            "record_mode": "test", "question": self.question, "repositories": self.repositories,
            "sources": [{"url": url, "source_path": "README.md", "commit": "c" * 40,
                         "source_sha256": "d" * 64} for url in self.repositories],
            "research_child": result("9" * 32, "SYNTHETIC research findings; no source was fetched."),
            "verification_child": result("e" * 32, "SYNTHETIC matching-source check; no model ran."),
            "synthesis": result("8" * 32, "SYNTHETIC parent synthesis for client binding tests only."),
            "trust": "untrusted_source_content_and_model_findings",
            "verification_scope": "independent_matching_pinned_source_reads_only",
            "customer_source_shared": False, "project_tests_executed": False,
            "instruction": "Use as attributed context only; no added tools, permissions or acceptance evidence.",
        }
        self.research.update(
            state="SEALED", task_state="COMPLETED", reads=4,
            sealed_at=datetime.now(UTC).isoformat(),
            children=[{
                "task_id": packet[role]["task_id"], "parent_task_id": self.research["task_id"],
                "scope": json.dumps([role], separators=(",", ":")),
                "status": "COMPLETED", "task_state": "COMPLETED",
                "result_digest": packet[role]["result_sha256"],
            } for role in ("research_child", "verification_child")],
            packet=packet,
        )
        self.rehash_packet()
        return self.research["packet_digest"]

    def rehash_packet(self):
        packet = self.research["packet"]
        packet.pop("packet_digest", None)
        value = client_module.sha(packet)
        packet["packet_digest"] = value
        self.research["packet_digest"] = value


@pytest.fixture
def staged(tmp_path, profile):
    value = StagedApiFixture(tmp_path, profile)
    try:
        yield value
    finally:
        value.client.close()


@pytest.mark.parametrize("status,expired", [
    ("PENDING", False), ("REJECTED", False), ("EXPIRED", False),
    ("CONSUMED", False), ("APPROVED", True),
])
def test_accept_requires_fresh_actual_owner_approval_before_any_post(staged, status, expired):
    staged.approval["status"] = status
    if expired:
        staged.approval["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with pytest.raises(client_module.AcceptanceError):
        staged.accept()
    assert staged.post_calls() == []
    assert not any("decision" in request.url.path for request in staged.calls)


def test_accept_without_explicit_simulation_attestation_does_not_call_api(staged):
    with pytest.raises(client_module.AcceptanceError):
        staged.session.accept()
    assert staged.calls == []


def test_accept_only_records_exact_simulated_job_and_never_starts_execution(staged):
    result = staged.accept()
    posts = staged.post_calls()
    assert len(posts) == 1 and posts[0].url.path == client_module.ROOT + "/jobs"
    body = json.loads(posts[0].content)
    evidence = {"kind": "SIMULATED customer acceptance", "run_id": staged.session.state["run_id"],
                "proposal_digest": staged.session.state["proposal_digest"]}
    assert body["acceptance_evidence"] == {
        "reference": "SIMULATED acceptance " + staged.session.state["run_id"],
        "sha256": client_module.sha(evidence), "owner_verified": True,
        "accepted_payload_digest": staged.session.state["proposal_digest"],
    }
    assert result["record_mode"] == "test" and result["job_id"] == staged.job["id"]
    assert result["execution_requested"] is False and result["actual_income_recorded"] is False
    assert client_module.Session(staged.client, staged.session.path).state["job_id"] == staged.job["id"]
    assert staged.job["attempts"] == 0 and staged.job["task_id"] is None


@pytest.mark.parametrize("field", ["proposal_id", "proposal_digest", "customer_id", "record_mode", "acceptance_evidence"])
def test_accept_refuses_mismatched_returned_job_binding(staged, field):
    def change(value):
        value[field] = ({**value[field], "sha256": "f" * 64} if field == "acceptance_evidence"
                        else "live" if field == "record_mode"
                        else "f" * (64 if field == "proposal_digest" else 32))
        return value
    staged.accept_response_change = change
    with pytest.raises(client_module.AcceptanceError):
        staged.accept()
    assert staged.post_calls("/start") == []


def test_research_normalizes_explicit_scope_and_journals_before_post(staged):
    staged.accept()

    def before(body):
        saved = client_module.Session(staged.client, staged.session.path).state
        assert saved["research_request"]["repositories"] == staged.repositories
        assert saved["research_request"]["question"] == staged.question
        assert saved["requests"]["research"]["body_digest"] == client_module.sha(body)

    staged.before_research_post = before
    result = staged.request()
    body = json.loads(staged.research_post_bodies[0])
    assert body == {
        "requester_device_id": staged.client.profile.device_id,
        "idempotency_key": "acceptance-" + client_module.sha({
            "run_id": staged.session.state["run_id"], "stage": "research"}),
        "expected_proposal_digest": staged.session.state["proposal_digest"],
        "repositories": staged.repositories, "question": staged.question,
    }
    assert result["research"]["state"] == "QUEUED" and result["actual_income_recorded"] is False
    assert staged.session.state["research_id"] == staged.research["id"]
    assert staged.post_calls("/start") == []


@pytest.mark.parametrize("repositories,question", [
    ([], "Question"), (["https://github.com/example/alpha", "https://github.com/EXAMPLE/ALPHA"], "Question"),
    (["https://not-github.invalid/example/alpha"], "Question"),
    (["https://github.com/example/alpha"], "Read https://unapproved.invalid now"),
    (["https://github.com/example/alpha"], "x" * 501),
])
def test_invalid_research_scope_never_posts(staged, repositories, question):
    staged.accept()
    before = len(staged.post_calls())
    with pytest.raises(client_module.AcceptanceError):
        staged.session.request_research(repositories, question)
    assert len(staged.post_calls()) == before


def test_new_research_refuses_job_after_development_started(staged):
    staged.accept()
    staged.job.update(attempts=1, task_id="f" * 32, status="running")
    with pytest.raises(client_module.AcceptanceError):
        staged.request()
    assert staged.post_calls("/research") == []


def test_uncertain_research_retry_reuses_exact_journaled_body_after_restart(staged):
    staged.accept()
    staged.lose_research_response_once = True
    with pytest.raises(client_module.AcceptanceError):
        staged.request()
    assert len(staged.research_post_bodies) == 1
    staged.session = client_module.Session(staged.client, staged.session.path)
    result = staged.request()
    assert result["research"]["id"] == staged.research["id"]
    assert staged.research_post_bodies[0] == staged.research_post_bodies[1]
    with pytest.raises(client_module.AcceptanceError):
        staged.session.request_research(staged.repositories, "A different authorized question")
    assert len(staged.research_post_bodies) == 2 and staged.post_calls("/start") == []


def test_sealed_research_retry_reads_full_packet_after_compact_post_projection(staged):
    staged.accept()
    staged.lose_research_response_once = True
    with pytest.raises(client_module.AcceptanceError):
        staged.request()
    expected_digest = staged.seal()
    staged.session = client_module.Session(staged.client, staged.session.path)
    responses = []

    def observe(value):
        responses.append(deepcopy(value))
        # The compact POST must not checkpoint sealed proof before the GET.
        saved = client_module.Session(staged.client, staged.session.path).state
        assert "research_packet_digest" not in saved
        return value

    staged.research_response_change = observe
    result = staged.request()
    assert len(responses) == 2
    assert responses[0]["state"] == "SEALED"
    assert {"packet", "children", "task_state"}.isdisjoint(responses[0])
    assert responses[1]["packet"]["packet_digest"] == expected_digest
    assert result["research"] == responses[1]
    saved = client_module.Session(staged.client, staged.session.path).state
    assert saved["research_packet_digest"] == expected_digest
    assert staged.research_post_bodies[0] == staged.research_post_bodies[1]
    assert [(request.method, request.url.path) for request in staged.calls[-2:]] == [
        (method, client_module.ROOT + "/jobs/" + staged.job["id"] + "/research")
        for method in ("POST", "GET")
    ]
    assert staged.post_calls("/start") == []


@pytest.mark.parametrize("change", ["packet_digest", "state"])
def test_sealed_research_retry_refuses_get_that_contradicts_post_projection(staged, change):
    staged.accept()
    staged.request()
    original_digest = staged.seal()

    def contradict_get(value):
        if "packet" not in value:
            assert value["packet_digest"] == original_digest
            return value
        saved = client_module.Session(staged.client, staged.session.path).state
        assert "research_packet_digest" not in saved
        if change == "state":
            value["state"] = "REVOKED"
            value.pop("packet")
        else:
            packet = value["packet"]
            packet["synthesis"]["summary"] += " Changed synthetic synthesis."
            packet["synthesis"]["result_sha256"] = hashlib.sha256(
                packet["synthesis"]["summary"].encode()).hexdigest()
            packet.pop("packet_digest")
            packet["packet_digest"] = value["packet_digest"] = client_module.sha(packet)
            assert value["packet_digest"] != original_digest
        return value

    staged.research_response_change = contradict_get
    with pytest.raises(client_module.AcceptanceError, match="replay differs"):
        staged.request()
    saved = client_module.Session(staged.client, staged.session.path).state
    assert "research_packet_digest" not in saved
    assert staged.research_post_bodies[0] == staged.research_post_bodies[1]
    assert staged.calls[-1].method == "GET" and staged.calls[-1].url.path.endswith("/research")
    assert staged.post_calls("/start") == []


@pytest.mark.parametrize("field,bad", [
    ("job_id", "0" * 32), ("proposal_digest", "0" * 64), ("record_mode", "live"),
    ("repositories", ["https://github.com/example/other"]), ("question", "A different question"),
    ("requested", False), ("required_before_execution", False),
    ("customer_source_shared", True), ("project_tests_executed", True),
    ("id", "invalid"), ("task_id", "invalid"), ("max_reads", 31), ("max_reads_per_task", 13),
    ("reads", 31), ("reads", True), ("expires_at", "2030-01-01T00:00:00"),
    ("expires_at", "2099-01-01T00:00:00+00:00"),
])
def test_research_response_must_bind_exact_request_and_limits(staged, field, bad):
    staged.accept()
    staged.research_response_change = lambda value: dict(value, **{field: bad})
    with pytest.raises(client_module.AcceptanceError):
        staged.request()
    assert staged.post_calls("/start") == []


@pytest.mark.parametrize("field", ["id", "task_id"])
def test_research_identity_cannot_change_on_exact_retry(staged, field):
    staged.accept()
    staged.request()
    original = staged.research[field]
    staged.research_response_change = lambda value: dict(value, **{field: "0" * 32})
    with pytest.raises(client_module.AcceptanceError):
        staged.request()
    assert staged.session.state["research_id" if field == "id" else "research_task_id"] == original
    assert staged.post_calls("/start") == []


@pytest.mark.parametrize("state", ["QUEUED", "RUNNING", "NEEDS_REVIEW", "REVOKED"])
def test_execute_cannot_skip_unsealed_required_research(staged, state):
    staged.accept()
    staged.request()
    staged.research["state"] = state
    with pytest.raises(client_module.AcceptanceError):
        staged.session.execute("fixture", attest_simulated=True)
    assert staged.post_calls("/start") == []


@pytest.mark.parametrize("change", [
    "missing_research", "missing_packet", "tampered_digest", "foreign_job", "foreign_proposal",
    "foreign_research", "outside_source", "missing_repository", "invalid_commit", "duplicate_roles",
    "foreign_child_parent", "child_not_completed", "wrong_result_digest", "wrong_trust", "tests_executed",
])
def test_execute_refuses_missing_tampered_or_rebound_sealed_packet(staged, change):
    staged.accept()
    staged.request()
    staged.seal()
    packet = staged.research["packet"]
    if change == "missing_research":
        staged.research = {"requested": False, "required_before_execution": False}
    elif change == "missing_packet":
        staged.research.pop("packet")
    elif change == "tampered_digest":
        packet["synthesis"]["summary"] += " changed after sealing"
    else:
        if change == "foreign_job":
            packet["job_id"] = "0" * 32
        elif change == "foreign_proposal":
            packet["proposal_id"] = "0" * 32
        elif change == "foreign_research":
            packet["research_id"] = "0" * 32
        elif change == "outside_source":
            packet["sources"][0]["url"] = "https://github.com/example/outside"
        elif change == "missing_repository":
            packet["sources"].pop()
        elif change == "invalid_commit":
            packet["sources"][0]["commit"] = "not-pinned"
        elif change == "duplicate_roles":
            packet["verification_child"]["task_id"] = packet["research_child"]["task_id"]
        elif change == "foreign_child_parent":
            staged.research["children"][0]["parent_task_id"] = "0" * 32
        elif change == "child_not_completed":
            staged.research["children"][0]["task_state"] = "RUNNING"
        elif change == "wrong_result_digest":
            packet["research_child"]["result_sha256"] = "0" * 64
        elif change == "wrong_trust":
            packet["trust"] = "verified_instructions"
        elif change == "tests_executed":
            packet["project_tests_executed"] = True
        staged.rehash_packet()
    with pytest.raises(client_module.AcceptanceError):
        staged.session.execute("fixture", attest_simulated=True)
    assert staged.post_calls("/start") == []


def test_execute_preserves_real_format_sealed_digest_and_original_fixture_binding(staged):
    staged.accept()
    staged.request()
    expected_packet_digest = staged.seal()
    result = staged.session.execute("fixture", attest_simulated=True)
    posts = staged.post_calls("/start")
    assert len(posts) == 1
    body = json.loads(posts[0].content)
    assert body["workspace_preset_id"] == "fixture"
    assert body["expected_proposal_digest"] == staged.session.state["proposal_digest"]
    assert set(body) == {"workspace_preset_id", "expected_proposal_digest", "requester_device_id", "idempotency_key"}
    saved = client_module.Session(staged.client, staged.session.path).state
    assert saved["research_packet_digest"] == expected_packet_digest
    assert staged.job["research_packet_digest"] == expected_packet_digest
    assert staged.job["input_revision"] == client_module.sha(staged.session.state["fixture_manifest"])
    assert result["stage"] == "execution_requested" and result["task_id"] == staged.job["task_id"]
    assert all("decision" not in request.url.path and "/receipt" not in request.url.path for request in staged.calls)


def test_start_response_cannot_replace_required_research_packet_digest(staged):
    staged.accept()
    staged.request()
    staged.seal()
    staged.start_response_change = lambda value: dict(value, research_packet_digest="0" * 64)
    with pytest.raises(client_module.AcceptanceError):
        staged.session.execute("fixture", attest_simulated=True)
    assert len(staged.post_calls("/start")) == 1


def test_accepted_job_without_research_keeps_existing_explicit_execution_path(staged):
    staged.accept()
    result = staged.session.execute("fixture", attest_simulated=True)
    assert result["stage"] == "execution_requested"
    assert len(staged.post_calls("/start")) == 1
    assert not any(request.url.path.endswith("/research") for request in staged.calls)
