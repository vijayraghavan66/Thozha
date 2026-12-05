"""Revenue pipeline contract tests with an explicitly fake remote transport.

The Supervisor, child grants, quotas, source sealing, approval store and archive
publication are real code. Test receipts below are fixtures, NOT live authenticated
model, isolated-worker or business acceptance evidence.
"""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import uuid

import pytest

from openjarvis.core.paths import get_config_dir
from openjarvis.revenue.execution import RevenueExecution, validate_revenue_capability
from openjarvis.revenue.store import RevenueConflict, RevenueStore, digest
from openjarvis.tasks.artifact_store import ArtifactStore
from openjarvis.tasks.dev_capability import CapabilityError
from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
from tests.tasks.test_development_children import (
    OWNER, FIXED, SOURCE, TEST, FakeRemote, claim, finish, pair, receipt, world,
)
from tests.test_revenue_store import approve, key, opportunity, proposal_body


@pytest.fixture
def business(world):
    revenue = RevenueStore(world["store"])
    opp = opportunity(revenue, owner=OWNER, expected_test_count=1)
    body = dict(proposal_body(opp), expected_test_count=1, acceptance_criteria=["The original addition regression passes."])
    prop, _ = approve(revenue, revenue.create_proposal(OWNER, key(), opp["id"], body), owner=OWNER)
    created = revenue.create_job(OWNER, key(), prop["id"], {"reference": "SIMULATED contract fixture", "sha256": "a" * 64,
                                "owner_verified": True, "accepted_payload_digest": prop["payload_digest"]})
    _workspace, files, manifest = WorkspaceRegistry(world["store"]).snapshot_for_task(world["parent"], OWNER, require_staged=True)
    tests = {name: sha for name, sha in manifest.items() if name.startswith("tests/")}
    attempt_id = uuid.uuid4().hex
    task_key = f"revenue-{created['id']}-1"
    with world["store"]._tx() as db:
        task = db.execute("SELECT recovery_json FROM tasks WHERE id=?", (world["parent"],)).fetchone()
        metadata = json.loads(task[0])
        metadata["idempotency_key"] = task_key
        db.execute("UPDATE tasks SET recovery_json=? WHERE id=?", (json.dumps(metadata), world["parent"]))
        db.execute("UPDATE link_task_runs SET idempotency_key=? WHERE task_id=?", (task_key, world["parent"]))
        db.execute("INSERT INTO revenue_attempts VALUES(?,?,?,?,?,?,?,NULL,'RUNNING',?,?)", (
            attempt_id, OWNER, created["id"], world["parent"], digest(manifest), json.dumps(manifest),
            json.dumps(tests), key(), datetime.now(timezone.utc).isoformat()))
        db.execute("INSERT INTO revenue_execution_usage(job_id) VALUES(?)", (created["id"],))
    created = revenue.checkpoint_job(OWNER, created["id"], status="running", fields={"task_id": world["parent"],
        "input_revision": digest(manifest), "attempts": 1, "attempt_id": attempt_id,
        "task_idempotency_key": task_key}, event="fixture_binding")
    return {**world, "revenue": revenue, "job": created, "files": files}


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
