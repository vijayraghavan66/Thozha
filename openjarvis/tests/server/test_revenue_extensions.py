"""Authenticated ASGI contracts with disposable records, never live acceptance."""
import base64
import hashlib

from openjarvis.revenue import attachments as attachment_module
from openjarvis.revenue.attachments import ProposalAttachments
from openjarvis.revenue.retention import RevenueRetention
from openjarvis.revenue.store import RevenueConflict
from tests.server.test_revenue_routes import api as api, headers, mutation
from tests.test_revenue_store import OWNER, OTHER, approve, job, key, opportunity, proposal_body


def test_import_list_download_are_customer_bound_private_and_exact_on_both_surfaces(api):
    client, store, tokens, _app = api
    opp = opportunity(store)
    content = b"Disposable exact scope; never sent to a customer.\n"
    body = mutation(customer_id=opp["customer_id"], record_mode="test", filename="scope.txt",
        content_base64=base64.b64encode(content).decode(), sha256=hashlib.sha256(content).hexdigest(), retention_hours=12)
    imported = client.post("/v1/jarvis/revenue/attachments", headers=headers(tokens), json=body)
    assert imported.status_code == 200, imported.text
    artifact = imported.json()
    for prefix, auth in (("/v1/jarvis/revenue", headers(tokens)), ("/v1/web/revenue", {})):
        listed = client.get(prefix + f"/customers/{opp['customer_id']}/attachments", params={"requester_device_id": OWNER[7:]}, headers=auth)
        assert listed.json() == {"attachments": [artifact]}
        downloaded = client.get(prefix + f"/attachments/{artifact['artifact_id']}/download",
            params={"requester_device_id": OWNER[7:]}, headers=auth)
        assert downloaded.content == content
        assert downloaded.headers["content-type"] == "application/octet-stream"
        assert downloaded.headers["content-disposition"] == 'attachment; filename="scope.txt"'
        assert downloaded.headers["x-content-type-options"] == "nosniff"
        assert downloaded.headers["cache-control"] == "no-store"
    denied = client.get(f"/v1/jarvis/revenue/attachments/{artifact['artifact_id']}/download",
        params={"requester_device_id": OTHER[7:]}, headers=headers(tokens, OTHER))
    assert denied.status_code == 404 and content.decode().strip() not in denied.text
    assert client.post("/v1/jarvis/revenue/attachments", headers=headers(tokens), json=body).json() == artifact


def test_customer_policy_is_exact_and_approved_snapshot_does_not_follow_later_edits(api):
    client, store, tokens, _app = api
    opp = opportunity(store)
    url = f"/v1/jarvis/revenue/customers/{opp['customer_id']}/retention"
    original = client.get(url, params={"requester_device_id": OWNER[7:]}, headers=headers(tokens)).json()
    request = mutation(source_retention_days=1, expected_revision=original["revision"], expected_policy_digest=original["policy_digest"])
    changed = client.post(url, headers=headers(tokens), json=request)
    assert changed.status_code == 200
    assert client.post(url, headers=headers(tokens), json=request).json() == changed.json()
    assert client.post(url, headers=headers(tokens), json=mutation(source_retention_days=7,
        expected_revision=original["revision"], expected_policy_digest=original["policy_digest"])).status_code == 409
    prop = store.create_proposal(OWNER, key(), opp["id"], proposal_body(opp))
    assert prop["source_retention_policy"]["source_retention_days"] == 1
    current = changed.json()
    assert client.post(url, headers=headers(tokens), json=mutation(source_retention_days=7,
        expected_revision=current["revision"], expected_policy_digest=current["policy_digest"])).status_code == 200
    prop, _approval = approve(store, prop)
    accepted = store.create_job(OWNER, key(), prop["id"], {"reference": "TEST fixture acceptance", "sha256": "1" * 64,
        "owner_verified": True, "accepted_payload_digest": prop["payload_digest"]})
    status = client.get(f"/v1/jarvis/revenue/jobs/{accepted['id']}/retention",
        params={"requester_device_id": OWNER[7:]}, headers=headers(tokens)).json()
    assert status["policy"]["source_retention_days"] == 1
    assert status["policy_digest"] == prop["source_retention_policy"]["policy_digest"]
    assert status["source_started_at"] is None and status["cleanup_complete"] is False


def test_job_auxiliary_reads_are_owner_bound_and_research_cannot_fake_readiness(api):
    client, store, tokens, _app = api
    created = job(store)
    for action in ("research", "retention"):
        url = f"/v1/jarvis/revenue/jobs/{created['id']}/{action}"
        assert client.get(url, params={"requester_device_id": OWNER[7:]}, headers=headers(tokens)).status_code == 200
        assert client.get(url, params={"requester_device_id": OTHER[7:]}, headers=headers(tokens, OTHER)).status_code == 404
    tasks_before = store._db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    response = client.post(f"/v1/jarvis/revenue/jobs/{created['id']}/research", headers=headers(tokens), json=mutation(
        expected_proposal_digest=created["proposal_digest"], repositories=["https://github.com/python/cpython"], question="Explain unittest discovery."))
    assert response.status_code == 409 and "authenticated Codex" in response.text
    assert store._db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == tasks_before
    assert store._db.execute("SELECT COUNT(*) FROM revenue_research_runs").fetchone()[0] == 0


def test_cleanup_intent_is_bound_and_reports_only_actual_registered_scope(api):
    client, store, tokens, app = api
    created = job(store)
    status = RevenueRetention(store.supervisor, app.state.revenue_artifact_store).status(OWNER, created["id"])
    url = f"/v1/jarvis/revenue/jobs/{created['id']}/cleanup-source"
    assert client.post(url, headers=headers(tokens), json=mutation(expected_policy_digest="0" * 64)).status_code == 409
    assert client.post(url, headers=headers(tokens), json=mutation(
        expected_policy_digest=status["policy_digest"], cleanup_complete=True)).status_code == 422
    assert client.post(f"/v1/jarvis/revenue/jobs/{created['id']}/cancel", headers=headers(tokens), json=mutation()).status_code == 200
    response = client.post(url, headers=headers(tokens), json=mutation(expected_policy_digest=status["policy_digest"]))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["cleanup_complete"] is True and result["execution_allowed"] is False
    assert result["scope"] == "registered_execution_source_copies_and_task_archives"
    assert "customer_originals" in result["preserved"]
    assert store.metrics(OWNER)["weekly_profit_minor"] == 0


def test_pending_upload_key_conflict_cannot_cancel_any_task(api, monkeypatch):
    client, store, tokens, _app = api
    created = job(store)
    request_key = key()
    def fail(*_args, **_kwargs):
        raise OSError("Disposable interrupted upload fixture")
    monkeypatch.setattr(attachment_module, "write_private_bytes", fail)
    try:
        ProposalAttachments(store).import_file(OWNER, request_key, {
            "customer_id": created["customer_id"], "record_mode": "test", "filename": "scope.txt",
            "sha256": hashlib.sha256(b"x").hexdigest(), "content_base64": "eA=="})
    except RevenueConflict:
        pass
    assert store._db.execute("SELECT status FROM revenue_attachments").fetchone()[0] == "importing"
    calls = []
    monkeypatch.setattr(store.supervisor, "cancel_link_task", lambda *_args, **_kwargs: calls.append("called"))
    response = client.post(f"/v1/jarvis/revenue/jobs/{created['id']}/cancel", headers=headers(tokens), json={
        "requester_device_id": OWNER[7:], "idempotency_key": request_key})
    assert response.status_code == 409 and calls == []
    assert store.get(OWNER, "job", created["id"])["status"] == "accepted"
