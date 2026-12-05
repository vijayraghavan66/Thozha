"""Disposable database fixtures; no real customers, approvals or financial claims."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import json
import uuid

import pytest
from pydantic import ValidationError

from openjarvis.revenue.execution import RevenueExecution
from openjarvis.revenue.models import CommercialReview, DeliveryInput, LedgerInput, ProposalInput
from openjarvis.revenue.store import RevenueConflict, RevenueError, RevenueNotFound, RevenueStore, digest
from openjarvis.tasks.supervisor import SupervisorStore, operation_digest

OWNER = "device:" + "a" * 32
OTHER = "device:" + "b" * 32


def key():
    return uuid.uuid4().hex


@pytest.fixture
def revenue(tmp_path):
    supervisor = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    store = RevenueStore(supervisor)
    yield store
    supervisor.close()


def opportunity(store, *, owner=OWNER, mode="test", **changes):
    customer = store.create_customer(owner, key(), {"name": "Simulated customer", "contact": "test-customer.invalid",
                                                    "record_mode": mode})
    body = {"customer_id": customer["id"], "title": "Disposable Python API fix", "description": "Fix a reproducible response calculation.",
            "source_ref": "test-" + key(), "currency": "INR", "budget_minor": 100_000, "estimated_expenses_minor": 10_000,
            "expense_budget_minor": 20_000, "estimated_minutes": 90,
            "deadline_at": (datetime.now(timezone.utc) + timedelta(days=3)).isoformat(), "language": "python",
            "dependencies": [], "file_count": 3, "total_bytes": 4096, "expected_test_count": 2,
            "rights_confirmed": True, "confidentiality_confirmed": True, "record_mode": mode}
    body.update(changes)
    return store.create_opportunity(owner, key(), body)


def proposal_body(opportunity):
    return {"recipient": "test-customer.invalid", "job_reference": opportunity["source_ref"], "scope": "Fix the bounded API response calculation.",
            "deliverables": ["Reviewed Python patch", "Independent test evidence"], "amount_minor": 90_000, "currency": "INR",
            "deadline_at": opportunity["deadline_at"], "milestones": [{"name": "Verified patch", "amount_minor": 90_000}],
            "application_cost_minor": 0, "estimated_expenses_minor": 10_000, "expense_budget_minor": 20_000,
            "assumptions": ["The supplied two acceptance tests reproduce the issue."], "exclusions": ["Production deployment"],
            "acceptance_criteria": ["Both immutable acceptance tests pass."], "expected_test_count": 2, "attachments": [],
            "outgoing_message": "I will deliver the reviewed fix and its test evidence for the quoted amount."}


def proposal(store, *, owner=OWNER, mode="test"):
    opp = opportunity(store, owner=owner, mode=mode)
    return store.create_proposal(owner, key(), opp["id"], proposal_body(opp))


def approve(store, prop, *, owner=OWNER):
    requested = store.request_approval(owner, key(), "proposal", prop["id"], prop["revision"], prop["payload_digest"])
    approval = requested["approval"]
    result = store.decide_review(owner, approval["id"], task_id=approval["task_id"], expected_digest=approval["operation_digest"],
                                 decision="approve", nonce=key())
    assert result["executed"] is False
    return store.get(owner, "proposal", prop["id"]), approval


def job(store, *, owner=OWNER, mode="test"):
    prop, _ = approve(store, proposal(store, owner=owner, mode=mode), owner=owner)
    return store.create_job(owner, key(), prop["id"], {"reference": "simulated-acceptance-" + key(), "sha256": "c" * 64,
                            "owner_verified": True, "accepted_payload_digest": prop["payload_digest"]})


def ledger_body(job, *, kind="customer_payment", mode=None, amount=90_000, **changes):
    value = {"job_id": job["id"], "kind": kind, "amount_minor": amount, "currency": "INR", "status": "confirmed",
             "occurred_at": datetime.now(timezone.utc).isoformat(), "evidence_reference": "simulated-transaction-" + key(),
             "evidence_sha256": "d" * 64, "note": "Disposable test fixture evidence.", "record_mode": mode or job["record_mode"],
             "owner_verified": True}
    value.update(changes)
    return value


def test_empty_dashboard_never_seeds_revenue(revenue):
    metrics = revenue.metrics(OWNER)
    assert metrics["weekly_profit_minor"] == metrics["monthly_revenue_minor"] == 0
    assert metrics["available_funds_minor"] is None
    assert revenue.list(OWNER, "opportunity") == []


def test_create_retry_is_exact_and_conflicting_key_cannot_mutate(revenue):
    request_key = key()
    body = {"name": "Simulated customer", "contact": "test.invalid", "record_mode": "test"}
    first = revenue.create_customer(OWNER, request_key, body)
    assert revenue.create_customer(OWNER, request_key, body) == first
    with pytest.raises(RevenueConflict):
        revenue.create_customer(OWNER, request_key, dict(body, name="Different"))
    assert len(revenue.list(OWNER, "customer")) == 1


def test_foreign_owner_reads_and_mutations_do_not_reveal_records(revenue):
    prop = proposal(revenue)
    with pytest.raises(RevenueNotFound):
        revenue.get(OTHER, "proposal", prop["id"])
    with pytest.raises(RevenueNotFound):
        revenue.request_approval(OTHER, key(), "proposal", prop["id"], 1, prop["payload_digest"])
    assert revenue.list(OTHER, "proposal") == []


@pytest.mark.parametrize("changes", [
    {"language": "javascript"}, {"dependencies": ["requests"]}, {"file_count": 25}, {"total_bytes": 262145},
    {"rights_confirmed": False}, {"confidentiality_confirmed": False}, {"budget_minor": 30_000},
    {"estimated_minutes": 121}, {"estimated_expenses_minor": 30_000},
    {"deadline_at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()},
])
def test_unsupported_opportunities_are_visible_but_cannot_be_proposed(revenue, changes):
    opp = opportunity(revenue, **changes)
    assert not opp["assessment"]["eligible"]
    with pytest.raises((RevenueConflict, ValidationError)):
        revenue.create_proposal(OWNER, key(), opp["id"], proposal_body(opp))


def test_opportunity_reference_deduplicates_without_overwriting(revenue):
    opp = opportunity(revenue)
    body = {name: opp[name] for name in (
        "customer_id", "title", "description", "source", "source_ref", "currency", "budget_minor", "estimated_expenses_minor",
        "expense_budget_minor", "estimated_minutes", "deadline_at", "language", "dependencies", "file_count", "total_bytes",
        "expected_test_count", "rights_confirmed", "confidentiality_confirmed", "record_mode")}
    assert revenue.create_opportunity(OWNER, key(), body)["id"] == opp["id"]
    with pytest.raises(RevenueConflict):
        revenue.create_opportunity(OWNER, key(), dict(body, budget_minor=110_000))


def test_approval_binds_complete_long_unicode_message_and_has_no_executor(revenue):
    opp = opportunity(revenue)
    body = proposal_body(opp)
    body["outgoing_message"] = "வணக்கம் — exact customer scope. " * 60
    prop = revenue.create_proposal(OWNER, key(), opp["id"], body)
    approved, approval = approve(revenue, prop)
    details = revenue.approval_details(approval["id"])
    assert details["review"]["outgoing_message"] == body["outgoing_message"]
    assert digest(details["review"]) == prop["payload_digest"]
    meta = {name: details[name] for name in ("kind", "entity_id", "revision", "record_mode", "payload_digest")}
    assert operation_digest("revenue:proposal", prop["recipient"], {"revenue": meta, "review": details["review"]}) == approval["operation_digest"]
    assert approved["status"] == "approved"
    assert revenue.supervisor.link_task_run(approval["task_id"]) is None
    assert revenue.supervisor.get_task(approval["task_id"])["capabilities_json"] == "[]"


def test_exact_outgoing_messages_reject_blank_text_without_stripping_content(revenue):
    body = proposal_body(opportunity(revenue))
    for blank in (" ", "\n\t", "\u2003"):
        with pytest.raises(ValidationError):
            ProposalInput.model_validate(dict(body, outgoing_message=blank))
        with pytest.raises(ValidationError):
            DeliveryInput.model_validate({"recipient": "test.invalid", "outgoing_message": blank})
    message = "\nவணக்கம் — exact message. \n"
    assert ProposalInput.model_validate(dict(body, outgoing_message=message)).outgoing_message == message


def test_material_change_invalidates_previous_approval_and_rejects_stale_decision(revenue):
    opp = opportunity(revenue)
    prop = revenue.create_proposal(OWNER, key(), opp["id"], proposal_body(opp))
    requested = revenue.request_approval(OWNER, key(), "proposal", prop["id"], 1, prop["payload_digest"])
    changed = revenue.revise_proposal(OWNER, key(), prop["id"], 1, prop["payload_digest"], dict(proposal_body(opp), outgoing_message="A materially changed outgoing message."))
    approval = requested["approval"]
    assert changed["revision"] == 2 and changed["payload_digest"] != prop["payload_digest"]
    assert revenue.supervisor.approval(approval["id"])["status"] == "EXPIRED"
    with pytest.raises(RevenueConflict):
        revenue.decide_review(OWNER, approval["id"], task_id=approval["task_id"], expected_digest=approval["operation_digest"], decision="approve", nonce=key())


def test_cross_device_approval_denied_even_with_exact_digest(revenue):
    prop = proposal(revenue)
    approval = revenue.request_approval(OWNER, key(), "proposal", prop["id"], 1, prop["payload_digest"])["approval"]
    with pytest.raises(RevenueNotFound):
        revenue.decide_review(OTHER, approval["id"], task_id=approval["task_id"], expected_digest=approval["operation_digest"], decision="approve", nonce=key())


def test_expiry_and_restart_reconciliation_preserve_real_decision(revenue):
    prop = proposal(revenue)
    approval = revenue.request_approval(OWNER, key(), "proposal", prop["id"], 1, prop["payload_digest"])["approval"]
    assert revenue.supervisor.decide_approval(approval["id"], decision="approve", expected_digest=approval["operation_digest"],
        task_id=approval["task_id"], actor=OWNER, nonce=key())
    revenue.reconcile_reviews(OWNER)
    assert revenue.get(OWNER, "proposal", prop["id"])["status"] == "approved"
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    with revenue.supervisor._tx() as db:
        db.execute("UPDATE revenue_reviews SET expires_at=? WHERE approval_id=?", (past, approval["id"]))
        db.execute("UPDATE operation_approvals SET expires_at=? WHERE id=?", (past, approval["id"]))
    revenue.reconcile_reviews(OWNER)
    assert revenue.get(OWNER, "proposal", prop["id"])["status"] == "expired"
    assert revenue.supervisor.approval(approval["id"])["status"] == "EXPIRED"


def test_accepted_job_freezes_quote_and_records_value_not_income(revenue):
    created = job(revenue)
    prop = revenue.get(OWNER, "proposal", created["proposal_id"])
    with pytest.raises(RevenueConflict):
        revenue.request_changes(OWNER, key(), "proposal", prop["id"], prop["revision"], prop["payload_digest"], "Change the accepted scope")
    assert revenue.list(OWNER, "ledger")[0]["kind"] == "agreed_value"
    assert revenue.metrics(OWNER)["weekly_revenue_minor"] == 0


def test_unknown_submission_requires_reconciliation_and_retains_receipt_history(revenue):
    prop, approval = approve(revenue, proposal(revenue))
    body = {"expected_payload_digest": prop["payload_digest"], "outcome": "unknown", "provider": "manual-test",
            "reference": "simulated-provider-receipt", "evidence_sha256": "a" * 64, "owner_verified": True}
    unknown = revenue.record_receipt(OWNER, key(), "proposal", prop["id"], body)
    assert unknown["status"] == "submission_unknown"
    with pytest.raises(RevenueConflict):
        revenue.request_approval(OWNER, key(), "proposal", prop["id"], 1, prop["payload_digest"])
    with pytest.raises(RevenueConflict):
        revenue.request_changes(OWNER, key(), "proposal", prop["id"], 1, prop["payload_digest"], "Retry now")
    confirmed = revenue.record_receipt(OWNER, key(), "proposal", prop["id"], dict(body, outcome="confirmed", evidence_sha256="b" * 64))
    assert confirmed["status"] == "submitted"
    assert revenue._db.execute("SELECT COUNT(*) FROM revenue_receipts").fetchone()[0] == 2
    assert revenue.supervisor.approval(approval["id"])["status"] == "CONSUMED"


def test_confirmed_not_sent_requires_fresh_authorization(revenue):
    prop, old_approval = approve(revenue, proposal(revenue))
    body = {"expected_payload_digest": prop["payload_digest"], "outcome": "confirmed_not_sent", "provider": "manual-test",
            "reference": "simulated-no-submission", "evidence_sha256": "a" * 64, "owner_verified": True}
    draft = revenue.record_receipt(OWNER, key(), "proposal", prop["id"], body)
    assert draft["status"] == "draft"
    prop, new_approval = approve(revenue, draft)
    assert new_approval["id"] != old_approval["id"]
    final = revenue.record_receipt(OWNER, key(), "proposal", prop["id"], dict(body, outcome="confirmed", reference="simulated-sent-later"))
    assert final["status"] == "submitted"


def test_test_payments_never_enter_actual_metrics(revenue):
    created = job(revenue)
    revenue.create_ledger_entry(OWNER, key(), ledger_body(created))
    revenue.create_ledger_entry(OWNER, key(), ledger_body(created, kind="platform_fee", amount=10_000))
    metrics = revenue.metrics(OWNER)
    assert metrics["weekly_revenue_minor"] == metrics["weekly_expenses_minor"] == metrics["weekly_profit_minor"] == 0
    assert metrics["test_record_count"] > 0


def test_confirmed_cash_profit_does_not_double_count_transfers_or_quotes(revenue):
    created = job(revenue, mode="live")
    for kind, amount in (("customer_payment", 90_000), ("platform_fee", 10_000), ("refund", 5_000),
                         ("infrastructure_expense", 1_000), ("proposal_expense", 2_000),
                         ("withdrawal", 72_000), ("settlement", 72_000), ("bank_credit", 72_000)):
        revenue.create_ledger_entry(OWNER, key(), ledger_body(created, kind=kind, amount=amount))
    metrics = revenue.metrics(OWNER)
    assert metrics["weekly_revenue_minor"] == 85_000
    assert metrics["weekly_expenses_minor"] == 13_000
    assert metrics["weekly_profit_minor"] == 72_000
    assert metrics["confirmed_bank_credits_minor"] == 72_000
    assert metrics["available_funds_minor"] is None


def test_unverified_payment_excluded_and_duplicate_transaction_rejected(revenue):
    created = job(revenue, mode="live")
    body = ledger_body(created, status="unverified", owner_verified=False)
    first = revenue.create_ledger_entry(OWNER, key(), body)
    assert revenue.create_ledger_entry(OWNER, key(), body)["id"] == first["id"]
    assert revenue.metrics(OWNER)["weekly_revenue_minor"] == 0
    with pytest.raises(RevenueConflict):
        revenue.create_ledger_entry(OWNER, key(), dict(body, amount_minor=99_000))


def test_confirmation_preserves_amount_and_counts_income_once(revenue):
    created = job(revenue, mode="live")
    body = ledger_body(created, status="unverified", owner_verified=False)
    first = revenue.create_ledger_entry(OWNER, key(), body)
    request_key = key()
    arguments = {"revision": first["revision"], "payload_digest": first["payload_digest"],
                 "evidence_reference": body["evidence_reference"], "evidence_sha256": body["evidence_sha256"], "owner_verified": True}
    confirmed = revenue.confirm_ledger_entry(OWNER, request_key, first["id"], **arguments)
    assert confirmed["amount_minor"] == first["amount_minor"]
    assert confirmed["revision"] == 2 and confirmed["status"] == "confirmed"
    assert revenue.confirm_ledger_entry(OWNER, request_key, first["id"], **arguments) == confirmed
    assert revenue.metrics(OWNER)["weekly_revenue_minor"] == 90_000
    assert revenue._db.execute("SELECT COUNT(*) FROM revenue_ledger_confirmations").fetchone()[0] == 1
    with pytest.raises(RevenueConflict):
        revenue.confirm_ledger_entry(OWNER, key(), first["id"], **arguments)


def test_no_job_unverified_expense_can_be_confirmed_without_inventing_a_job(revenue):
    body = {"kind": "infrastructure_expense", "amount_minor": 1000, "occurred_at": datetime.now(timezone.utc).isoformat(),
            "record_mode": "test"}
    first = revenue.create_ledger_entry(OWNER, key(), body)
    assert first["job_id"] is None and first["evidence_sha256"] is None
    confirmed = revenue.confirm_ledger_entry(OWNER, key(), first["id"], revision=first["revision"],
        payload_digest=first["payload_digest"], evidence_reference="simulated-host-invoice", evidence_sha256="1" * 64, owner_verified=True)
    assert confirmed["job_id"] is None and confirmed["status"] == "confirmed"


def test_same_cash_transaction_cannot_be_counted_in_two_expense_categories(revenue):
    created = job(revenue, mode="live")
    body = ledger_body(created, kind="platform_fee", amount=10_000)
    revenue.create_ledger_entry(OWNER, key(), body)
    with pytest.raises(RevenueConflict):
        revenue.create_ledger_entry(OWNER, key(), dict(body, kind="infrastructure_expense"))
    assert revenue.metrics(OWNER)["weekly_expenses_minor"] == 10_000


@pytest.mark.parametrize("acknowledgment", [1, "true", False, None])
def test_paid_operation_review_requires_actual_boolean_acknowledgments(acknowledgment):
    value = {name: True for name in CommercialReview.model_fields}
    value["employment_review_confirmed"] = acknowledgment
    with pytest.raises(ValidationError):
        CommercialReview.model_validate(value)


def test_overdue_deadline_observation_is_durable_and_not_repeated(revenue):
    created = job(revenue)
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    revenue.checkpoint_job(OWNER, created["id"], status="accepted", fields={"deadline_at": past}, event="fixture_deadline")
    revenue.observe_deadlines(OWNER)
    revenue.observe_deadlines(OWNER)
    current = revenue.get(OWNER, "job", created["id"])
    assert current["deadline_overdue"] is True and current["status"] == "needs_review"
    assert revenue._db.execute("SELECT COUNT(*) FROM revenue_activity WHERE event='deadline_overdue'").fetchone()[0] == 1


def test_balance_is_latest_verified_observation_not_sum(revenue):
    created = job(revenue, mode="live")
    before = datetime.now(timezone.utc) - timedelta(minutes=1)
    revenue.create_ledger_entry(OWNER, key(), ledger_body(created, kind="available_funds", amount=50_000, occurred_at=before.isoformat()))
    revenue.create_ledger_entry(OWNER, key(), ledger_body(created, kind="available_funds", amount=20_000))
    assert revenue.metrics(OWNER)["available_funds_minor"] == 20_000
    assert revenue.metrics(OWNER)["weekly_revenue_minor"] == 0


def test_mixed_modes_and_foreign_jobs_rejected(revenue):
    created = job(revenue)
    with pytest.raises(RevenueConflict):
        revenue.create_ledger_entry(OWNER, key(), ledger_body(created, mode="live"))
    with pytest.raises(RevenueNotFound):
        revenue.create_ledger_entry(OTHER, key(), ledger_body(created))


@pytest.mark.parametrize("amount", [1.5, "100", True, -1])
def test_financial_amounts_require_exact_nonnegative_integer_minor_units(revenue, amount):
    with pytest.raises(ValidationError):
        LedgerInput.model_validate({"kind": "bank_credit", "amount_minor": amount, "occurred_at": datetime.now(timezone.utc).isoformat(), "record_mode": "test"})


def test_financial_confirmation_requires_evidence_and_expenses_do_not_disappear(revenue):
    created = job(revenue, mode="live")
    with pytest.raises(ValidationError):
        revenue.create_ledger_entry(OWNER, key(), ledger_body(created, evidence_reference=""))
    revenue.create_ledger_entry(OWNER, key(), ledger_body(created, kind="infrastructure_expense", amount=25_000))
    assert revenue.get(OWNER, "job", created["id"])["status"] == "needs_review"
    assert revenue.metrics(OWNER)["weekly_profit_minor"] == -25_000


def test_live_job_requires_explicit_commercial_review_and_real_runtime(revenue, monkeypatch):
    created = job(revenue, mode="live")
    with pytest.raises(RevenueConflict, match="employment"):
        revenue.assert_startable(OWNER, created["id"], created["proposal_digest"])
    revenue.record_policy(OWNER, key(), {name: True for name in CommercialReview.model_fields})
    revenue.assert_startable(OWNER, created["id"], created["proposal_digest"])
    monkeypatch.delenv("JARVIS_DEV_WORKER_CONFIG", raising=False)
    app = SimpleNamespace(state=SimpleNamespace())
    execution = RevenueExecution(app, revenue, None)
    with pytest.raises(RevenueConflict, match="no host fallback"):
        execution.start(OWNER, key(), created["id"], preset_id="test", proposal_digest=created["proposal_digest"])
    assert revenue.get(OWNER, "job", created["id"])["attempts"] == 0


def test_client_cannot_supply_success_to_prepare_delivery(revenue):
    created = job(revenue)
    execution = RevenueExecution(SimpleNamespace(state=SimpleNamespace()), revenue, None)
    with pytest.raises(RevenueConflict, match="No completed"):
        execution.prepare_delivery(OWNER, key(), created["id"], {"recipient": "test-customer.invalid", "outgoing_message": "Done"})
    assert revenue.list(OWNER, "delivery") == []


def test_sql_roundtrip_preserves_review_and_financial_records(revenue):
    created = job(revenue)
    revenue.create_ledger_entry(OWNER, key(), ledger_body(created))
    reopened = RevenueStore(revenue.supervisor)
    assert reopened.get(OWNER, "job", created["id"])["acceptance_evidence"] == created["acceptance_evidence"]
    assert reopened._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert json.loads(reopened._db.execute("SELECT payload_json FROM revenue_entities WHERE id=?", (created["id"],)).fetchone()[0])["proposal_digest"] == created["proposal_digest"]
