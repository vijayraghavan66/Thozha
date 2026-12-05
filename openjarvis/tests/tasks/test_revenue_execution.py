"""Revenue pipeline contract tests with an explicitly fake remote transport.

The Supervisor, child grants, quotas, source sealing, approval store and archive
publication are real code. Test receipts below are fixtures, NOT live authenticated
model, isolated-worker or business acceptance evidence.
"""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from openjarvis.core.paths import get_config_dir
from openjarvis.revenue.execution import RevenueExecution, validate_revenue_capability
from openjarvis.revenue import execution as execution_module
from openjarvis.revenue.store import RevenueConflict, RevenueStore
from openjarvis.server import routes
from openjarvis.tasks.artifact_store import ArtifactStore
from openjarvis.tasks.dev_capability import CapabilityError
from openjarvis.tasks.dev_capability_adapter import DevelopmentCapabilityMCPAdapter
from openjarvis.tasks.remote_dev_worker import worker_profile_fingerprint
from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
from tests.tasks.test_development_children import (
    OWNER, FIXED, FakeRemote, claim, finish, pair, receipt, world as world,
)
from tests.test_revenue_store import approve, key, opportunity, proposal_body


@pytest.fixture
def business(world, monkeypatch):
    revenue = RevenueStore(world["store"])
    opp = opportunity(revenue, owner=OWNER, expected_test_count=1)
    body = dict(proposal_body(opp), expected_test_count=1, acceptance_criteria=["The original addition regression passes."])
    prop, _ = approve(revenue, revenue.create_proposal(OWNER, key(), opp["id"], body), owner=OWNER)
    created = revenue.create_job(OWNER, key(), prop["id"], {"reference": "SIMULATED contract fixture", "sha256": "a" * 64,
                                "owner_verified": True, "accepted_payload_digest": prop["payload_digest"]})
    # Exercise actual private staging and retention publication. Only runtime
    # readiness/transport are fixtures: no model, SSH or project code runs here.
    world["root"].chmod(0o700)
    monkeypatch.setattr(execution_module, "execution_health", lambda _app: {
        "worker": {"status": "configured_unverified"}, "execution": {"status": "configured_unverified"}})
    monkeypatch.setattr(routes, "_engine_key_for_model", lambda *_args: "codex_sdk")
    monkeypatch.setattr(execution_module, "presets_for_owner", lambda _owner: {"fixture": {
        "root": str(world["root"]), "paths": ["calc.py", "tests/test_calc.py"],
        "customer_id": created["customer_id"], "record_mode": "test"}})
    app = SimpleNamespace(state=SimpleNamespace(engine=object(), model="fixture", link_task_runner=SimpleNamespace(wake=lambda: None)))
    created = RevenueExecution(app, revenue, None).start(OWNER, key(), created["id"],
        preset_id="fixture", proposal_digest=created["proposal_digest"])
    parent = created["task_id"]
    root = get_config_dir() / "revenue_workspaces" / created["id"] / created["attempt_id"]
    registry = WorkspaceRegistry(world["store"])
    workspace, files, _manifest = registry.snapshot_for_task(parent, OWNER)
    registry.bind_worker_profile(parent, OWNER, worker_profile_fingerprint(world["worker_config"]))
    registry.mark_staged(parent, workspace)
    claim(world["store"], parent)
    adapter = DevelopmentCapabilityMCPAdapter(world["store"], world["capabilities"], task_id=parent,
        user_id=OWNER, workspace_root=str(root))
    authorization = adapter.authorize_task_scoped_plan({
        "plan_id": "revenue-fixture-plan-01", "allowed_ops": ["write_file", "run_tests", "artifact_export"],
        "allowed_paths": ["calc.py", "tests/test_calc.py"], "max_file_bytes": 4096,
        "max_total_bytes": 16384, "max_writes": 4, "max_test_runs": 3, "max_repairs": 1,
    })
    assert authorization is not None
    return {**world, "parent": parent, "root": root, "capability": authorization.capability_id,
            "adapter": adapter, "revenue": revenue, "job": created, "files": files}


def complete_receipt(source_digest, **changes):
    value = dict(receipt(source_digest), skipped=0, expected_failures=0, unexpected_successes=0)
    value.update(changes)
    return value


def reproduce(business, **changes):
    coder, verifier = pair(business)
    claim(business["store"], coder)
    worker = FakeRemote(business["files"])
    worker.receipt = complete_receipt(business["job"]["input_revision"], passed=False, returncode=1, failures=1, **changes)
    business["broker"].run_tests(coder, worker)
    return coder, verifier, worker


def verified_fixture(business):
    coder, verifier, worker = reproduce(business)
    broker, supervisor = business["broker"], business["store"]
    broker.write_file(coder, "calc.py", FIXED, worker)
    sealed = broker.seal_candidate(coder, worker)
    finish(supervisor, coder)
    claim(supervisor, verifier)
    read_only = FakeRemote(worker.files)
    read_only.receipt = complete_receipt(sealed["candidate_sha256"])
    broker.run_tests(verifier, read_only)
    assert broker.completion_missing(verifier) == []
    finish(supervisor, verifier)
    supervisor.transition(business["parent"], "VERIFYING")
    delivered = broker.deliver(business["parent"])
    assert delivered["verified"] is True, delivered
    supervisor.finish_link_task(business["parent"], result_text="DISPOSABLE TEST-DOUBLE RESULT, not live acceptance")
    supervisor.transition(business["parent"], "COMPLETED")
    return coder, verifier, delivered


def test_revenue_coder_cannot_write_before_original_failure_is_reproduced(business):
    coder, _ = pair(business)
    claim(business["store"], coder)
    worker = FakeRemote(business["files"])
    with pytest.raises(CapabilityError, match="REPRODUCTION_REQUIRED"):
        business["broker"].write_file(coder, "calc.py", FIXED, worker)
    assert worker.write_calls == 0


def test_delivery_expiry_is_capped_by_source_lifetime_and_cleanup_intent_blocks_approval(business):
    from openjarvis.revenue.retention import RevenueRetention
    verified_fixture(business)
    revenue, supervisor, created = business["revenue"], business["store"], business["job"]
    artifacts = ArtifactStore()
    try:
        execution = RevenueExecution(SimpleNamespace(), revenue, artifacts)
        execution.reconcile(OWNER)
        soon = (datetime.now(timezone.utc) + timedelta(minutes=4)).isoformat()
        with supervisor._tx() as db:
            db.execute("UPDATE revenue_job_retention SET source_expires_at=? WHERE job_id=?", (soon, created["id"]))
        delivery = execution.prepare_delivery(OWNER, key(), created["id"], {
            "recipient": "test-customer.invalid", "outgoing_message": "Disposable test delivery only."})
        assert delivery["artifact_expires_at"] == soon
        review = revenue.request_approval(OWNER, key(), "delivery", delivery["id"], delivery["revision"], delivery["payload_digest"])["approval"]
        assert review["expires_at"] == soon
        retention = RevenueRetention(supervisor, artifacts)
        status = retention.status(OWNER, created["id"])
        retention._request(OWNER, created["id"], status["policy_digest"], requested=True, key=key())
        with pytest.raises(RevenueConflict, match="retention"):
            revenue.decide_review(OWNER, review["id"], task_id=review["task_id"],
                expected_digest=review["operation_digest"], decision="approve", nonce=key())
        rejected = revenue.decide_review(OWNER, review["id"], task_id=review["task_id"],
            expected_digest=review["operation_digest"], decision="reject", nonce=key())
        assert rejected["executed"] is False
    finally:
        artifacts.close()


@pytest.mark.parametrize("surface", ["jarvis", "web"])
@pytest.mark.parametrize("stopped_by", ["expiry", "cleanup_intent"])
def test_artifact_http_reads_stop_before_physical_cleanup(business, monkeypatch, surface, stopped_by):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openjarvis.revenue.retention import RevenueRetention
    from openjarvis.server import supervisor_routes, thozha_web_supervisor
    from openjarvis.server.thozha_web_auth import WebPrincipal

    verified_fixture(business)
    supervisor, task_id = business["store"], business["parent"]
    device_id = OWNER.removeprefix("device:")
    artifacts = ArtifactStore()
    monkeypatch.setattr(supervisor_routes, "get_supervisor_store", lambda: supervisor)
    monkeypatch.setattr(supervisor_routes, "_device_actor", lambda _request: device_id)
    monkeypatch.setattr(supervisor_routes, "_artifact_store", lambda: artifacts)
    monkeypatch.setattr(thozha_web_supervisor, "_artifact_store", lambda: artifacts)
    # Explicit test authentication dependency; real stores, guards and bytes.
    principal = WebPrincipal("disposable-web-owner", "fixture-session", 2_000_000_000)
    monkeypatch.setattr(thozha_web_supervisor, "resolve_web_device_ids", lambda *_args: frozenset({device_id}))
    app = FastAPI()
    app.state.supervisor_store = supervisor
    app.state.thozha_web_auth = SimpleNamespace(config=SimpleNamespace(owner_id=principal.user_id))
    app.include_router(supervisor_routes.router)
    app.include_router(thozha_web_supervisor.create_web_supervisor_router(lambda: principal))
    try:
        artifact = artifacts.list_for_task(task_id, device_id)[0]
        listing = f"/v1/{surface}/tasks/{task_id}/artifacts"
        download = listing + f"/{artifact.artifact_id}/download"
        with TestClient(app) as client:
            assert client.get(listing).status_code == 200
            assert client.get(download).status_code == 200
            retention = RevenueRetention(supervisor, artifacts)
            if stopped_by == "expiry":
                expired = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
                with supervisor._tx() as db:
                    db.execute("UPDATE revenue_job_retention SET source_expires_at=? WHERE job_id=?", (expired, business["job"]["id"]))
            else:
                status = retention.status(OWNER, business["job"]["id"])
                retention._request(OWNER, business["job"]["id"], status["policy_digest"], requested=True, key=key())
            # The generic store's TTL has not expired and no cleanup has run.
            assert artifacts.download(task_id, device_id, artifact.artifact_id)[1]
            assert client.get(listing).status_code == 409
            denied = client.get(download)
            assert denied.status_code == 409
            assert denied.headers.get("content-type") != "application/zip"
    finally:
        artifacts.close()


@pytest.mark.parametrize("field,value", [
    ("tests_ran", 0), ("tests_ran", 2), ("returncode", 0), ("returncode", False),
    ("timed_out", True), ("runner_completed", False), ("errors", 1),
    ("task_namespace_isolated", False), ("proc_access_denied", False),
    ("skipped", 1), ("expected_failures", 1), ("unexpected_successes", 1),
])
def test_untrusted_baseline_does_not_grant_write_authority(business, field, value):
    coder, _ = pair(business)
    claim(business["store"], coder)
    worker = FakeRemote(business["files"])
    worker.receipt = complete_receipt(business["job"]["input_revision"], passed=False, returncode=1, failures=1)
    worker.receipt[field] = value
    with pytest.raises(CapabilityError, match="REPRODUCTION_UNVERIFIED"):
        business["broker"].run_tests(coder, worker)
    with pytest.raises(CapabilityError, match="REPRODUCTION_REQUIRED"):
        business["broker"].write_file(coder, "calc.py", FIXED, worker)


def test_baseline_source_modification_is_detected(business):
    coder, _ = pair(business)
    claim(business["store"], coder)
    worker = FakeRemote(business["files"])
    def altered_run():
        worker.files["tests/test_calc.py"] = b"pass\n"
        return complete_receipt(business["job"]["input_revision"], passed=False, returncode=1, failures=1)
    worker.run_tests = altered_run
    with pytest.raises(CapabilityError, match="REPRODUCTION_UNVERIFIED"):
        business["broker"].run_tests(coder, worker)


def test_independent_candidate_artifact_and_test_finance_contract(business):
    coder, verifier, delivered = verified_fixture(business)
    root = get_config_dir()
    with ArtifactStore(root / "artifacts", root / "artifact_store.sqlite3") as artifacts:
        execution = RevenueExecution(SimpleNamespace(state=SimpleNamespace()), business["revenue"], artifacts)
        evidence = execution.verified_evidence(OWNER, business["job"]["id"])
        assert evidence["verification"]["coding_task_id"] == coder
        assert evidence["verification"]["verification_task_id"] == verifier
        assert evidence["verification"]["expected_test_count"] == 1
        assert evidence["attachments"][0]["sha256"] == delivered["artifact"]["archive_sha256"]
        delivery = execution.prepare_delivery(OWNER, key(), business["job"]["id"], {
            "recipient": "test-customer.invalid", "outgoing_message": "SIMULATED fixture delivery; no customer contact.",
            "limitations": ["The worker and model were test doubles; this is not business acceptance evidence."]})
        assert delivery["record_mode"] == "test" and delivery["status"] == "draft"
        assert business["revenue"].metrics(OWNER)["weekly_profit_minor"] == 0


@pytest.mark.parametrize("field,value", [("tests_ran", 2), ("returncode", 9), ("timed_out", True),
    ("skipped", 1), ("runner_completed", False), ("source_read_only", False), ("source_digest_after", "0" * 64)])
def test_saved_verification_mismatch_blocks_delivery_even_if_parent_says_completed(business, field, value):
    _, verifier, _ = verified_fixture(business)
    with business["store"]._tx() as db:
        row = db.execute("SELECT verification_json FROM development_child_grants WHERE task_id=?", (verifier,)).fetchone()
        verification = json.loads(row[0])
        verification[field] = value
        db.execute("UPDATE development_child_grants SET verification_json=? WHERE task_id=?", (json.dumps(verification), verifier))
    with ArtifactStore(get_config_dir() / "artifacts", get_config_dir() / "artifact_store.sqlite3") as artifacts:
        execution = RevenueExecution(SimpleNamespace(state=SimpleNamespace()), business["revenue"], artifacts)
        with pytest.raises(RevenueConflict, match="verification failed"):
            execution.verified_evidence(OWNER, business["job"]["id"])
        execution.reconcile(OWNER)
        assert business["revenue"].get(OWNER, "job", business["job"]["id"])["status"] == "needs_review"


def test_job_cumulative_budget_cannot_be_reset_by_new_child_grant(business):
    coder, _, worker = reproduce(business)
    with business["store"]._tx() as db:
        db.execute("UPDATE revenue_execution_usage SET repairs=2 WHERE job_id=?", (business["job"]["id"],))
    with pytest.raises(CapabilityError, match="REVENUE_BUDGET_EXCEEDED"):
        business["broker"].write_file(coder, "calc.py", FIXED, worker)
    assert worker.write_calls == 0


def test_excessive_plan_quota_rejected_for_revenue_only(business):
    with business["capabilities"]._lock:
        spec, *_ = business["capabilities"]._load(business["capability"])
    spec["max_test_runs"] = 5
    with pytest.raises(CapabilityError, match="REVENUE_BUDGET_EXCEEDED"):
        validate_revenue_capability(business["store"], business["parent"], OWNER, spec)


def test_cancelled_job_revokes_child_work_even_when_task_lease_exists(business):
    coder, _, worker = reproduce(business)
    business["revenue"].checkpoint_job(OWNER, business["job"]["id"], status="cancelled", fields={}, event="fixture_cancel")
    with pytest.raises(CapabilityError, match="REVENUE_JOB_INACTIVE"):
        business["broker"].write_file(coder, "calc.py", FIXED, worker)


def test_foreign_owner_cannot_read_verification_receipts(business):
    verified_fixture(business)
    execution = RevenueExecution(SimpleNamespace(state=SimpleNamespace()), business["revenue"], None)
    from openjarvis.revenue.store import RevenueNotFound
    with pytest.raises(RevenueNotFound):
        execution.verified_evidence("device:" + "f" * 32, business["job"]["id"])


@pytest.mark.parametrize("new_state", ["cancelled", "needs_review"])
def test_verification_observation_cannot_overwrite_intervening_stop(business, monkeypatch, new_state):
    verified_fixture(business)
    with ArtifactStore(get_config_dir() / "artifacts", get_config_dir() / "artifact_store.sqlite3") as artifacts:
        execution = RevenueExecution(SimpleNamespace(state=SimpleNamespace()), business["revenue"], artifacts)
        original = execution.verified_evidence
        def race(owner, job_id):
            evidence = original(owner, job_id)
            business["revenue"].checkpoint_job(owner, job_id, status=new_state,
                fields={"blockers": ["Intervening owner stop or expense-budget boundary."]}, event="fixture_race")
            return evidence
        monkeypatch.setattr(execution, "verified_evidence", race)
        execution.reconcile(OWNER)
        current = business["revenue"].get(OWNER, "job", business["job"]["id"])
        assert current["status"] == new_state
        assert current["blockers"] == ["Intervening owner stop or expense-budget boundary."]


def test_delivery_review_cannot_outlive_exact_artifact(business, monkeypatch):
    verified_fixture(business)
    with ArtifactStore(get_config_dir() / "artifacts", get_config_dir() / "artifact_store.sqlite3") as artifacts:
        execution = RevenueExecution(SimpleNamespace(state=SimpleNamespace()), business["revenue"], artifacts)
        execution.reconcile(OWNER)
        evidence = execution.verified_evidence(OWNER, business["job"]["id"])
        # Test only the review's lifetime boundary with an earlier archive expiry.
        # This is private fixture data, not a caller-supplied execution endpoint.
        expires = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
        evidence["artifact_expires_at"] = expires
        delivery = business["revenue"].prepare_delivery(OWNER, key(), business["job"]["id"], {
            "recipient": "test-customer.invalid", "outgoing_message": "SIMULATED delivery fixture."
        }, evidence=evidence)
        review = business["revenue"].request_approval(OWNER, key(), "delivery", delivery["id"],
            delivery["revision"], delivery["payload_digest"])["approval"]
        assert review["expires_at"] == expires
        after_expiry = (datetime.fromisoformat(expires) + timedelta(seconds=1)).isoformat()
        monkeypatch.setattr("openjarvis.revenue.store.utc_now", lambda: after_expiry)
        with pytest.raises(RevenueConflict, match="artifact has expired"):
            business["revenue"].request_approval(OWNER, key(), "delivery", delivery["id"],
                delivery["revision"], delivery["payload_digest"])


def test_unknown_delivery_can_reconcile_truth_after_artifact_expiry(business, monkeypatch):
    verified_fixture(business)
    revenue = business["revenue"]
    with ArtifactStore(get_config_dir() / "artifacts", get_config_dir() / "artifact_store.sqlite3") as artifacts:
        execution = RevenueExecution(SimpleNamespace(state=SimpleNamespace()), revenue, artifacts)
        delivery = execution.prepare_delivery(OWNER, key(), business["job"]["id"], {
            "recipient": "test-customer.invalid", "outgoing_message": "SIMULATED delivery fixture."
        })
        approval = revenue.request_approval(OWNER, key(), "delivery", delivery["id"],
            delivery["revision"], delivery["payload_digest"])["approval"]
        revenue.decide_review(OWNER, approval["id"], task_id=approval["task_id"],
            expected_digest=approval["operation_digest"], decision="approve", nonce=key())
        receipt_body = {"expected_payload_digest": delivery["payload_digest"], "outcome": "unknown",
            "provider": "simulated-manual", "reference": "test-receipt", "evidence_sha256": "a" * 64,
            "owner_verified": True}
        revenue.record_receipt(OWNER, key(), "delivery", delivery["id"], receipt_body)
        after_expiry = (datetime.fromisoformat(delivery["artifact_expires_at"]) + timedelta(seconds=1)).isoformat()
        monkeypatch.setattr("openjarvis.revenue.store.utc_now", lambda: after_expiry)
        revenue.checkpoint_job(OWNER, business["job"]["id"], status="needs_review", fields={}, event="fixture_deadline")
        result = revenue.record_receipt(OWNER, key(), "delivery", delivery["id"],
            dict(receipt_body, outcome="confirmed", evidence_sha256="b" * 64))
        assert result["status"] == "submitted"
        assert revenue.get(OWNER, "job", business["job"]["id"])["status"] == "delivered"
        assert revenue.metrics(OWNER)["weekly_revenue_minor"] == 0
