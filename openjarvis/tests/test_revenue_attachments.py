"""Disposable attachment/approval fixtures; no actual user approval or submission."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib

import pytest
from pydantic import ValidationError

from openjarvis.revenue import attachments as module
from openjarvis.revenue.attachments import ProposalAttachments
from openjarvis.revenue.store import RevenueConflict, RevenueError, RevenueNotFound, RevenueStore
from openjarvis.tasks.supervisor import SupervisorStore
from tests.test_revenue_store import OWNER, OTHER, key, opportunity, proposal_body


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "private"))
    supervisor = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    yield RevenueStore(supervisor)
    supervisor.close()


def upload_body(opp, data=b"Exact test proposal attachment.\n", **changes):
    return {"customer_id": opp["customer_id"], "record_mode": opp["record_mode"], "filename": "scope.txt",
            "sha256": hashlib.sha256(data).hexdigest(), "content_base64": base64.b64encode(data).decode("ascii"), **changes}


def attach(store, opp, **changes):
    metadata = ProposalAttachments(store).import_file(OWNER, key(), upload_body(opp, **changes))
    descriptor = {name: metadata[name] for name in ("artifact_id", "filename", "sha256")}
    return metadata, descriptor


def test_exact_upload_retry_is_one_private_file_with_no_model_or_provider_task(store):
    opp = opportunity(store)
    files = ProposalAttachments(store)
    request_key, body = key(), upload_body(opp)
    first = files.import_file(OWNER, request_key, body)
    assert files.import_file(OWNER, request_key, body) == first
    metadata, data = files.download(OWNER, first["artifact_id"])
    assert hashlib.sha256(data).hexdigest() == metadata["sha256"]
    assert files.list(OWNER, opp["customer_id"]) == [first]
    assert len(list(files.root.iterdir())) == 1
    assert store._db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    assert "content_base64" not in str(dict(store._db.execute("SELECT * FROM revenue_attachments").fetchone()))
    assert data.decode().strip() not in store._db.execute("SELECT response_json FROM revenue_requests WHERE request_key=?", (request_key,)).fetchone()[0]
    with pytest.raises(RevenueConflict):
        files.import_file(OWNER, request_key, upload_body(opp, data=b"Changed bytes"))


def test_attachment_binding_rejects_foreign_owner_customer_mode_name_and_hash(store):
    opp = opportunity(store)
    metadata, descriptor = attach(store, opp)
    files = ProposalAttachments(store)
    with pytest.raises(RevenueNotFound):
        files.download(OTHER, metadata["artifact_id"])
    with pytest.raises(RevenueNotFound):
        files.list(OTHER, opp["customer_id"])
    with pytest.raises(RevenueConflict):
        files.import_file(OWNER, key(), upload_body(opp, record_mode="live"))
    another = opportunity(store)
    for other_opp, attachment in (
        (another, descriptor), (opp, dict(descriptor, filename="renamed.txt")),
        (opp, dict(descriptor, sha256="0" * 64)),
    ):
        with pytest.raises(RevenueConflict):
            store.create_proposal(OWNER, key(), other_opp["id"], dict(proposal_body(other_opp), attachments=[attachment]))
    with pytest.raises(RevenueError):
        store.create_proposal(OWNER, key(), opp["id"], dict(proposal_body(opp), attachments=[{
            "filename": "not-imported.txt", "sha256": "1" * 64,
        }]))


@pytest.mark.parametrize("changes", [
    {"filename": "../scope.txt"}, {"filename": "scope.html"}, {"filename": "archive.zip"},
    {"sha256": "0" * 64}, {"content_base64": "Zh==", "sha256": hashlib.sha256(b"f").hexdigest()},
    {"retention_hours": True}, {"retention_hours": 169},
])
def test_unsupported_ambiguous_and_unbounded_uploads_fail_before_storage(store, changes):
    opp = opportunity(store)
    with pytest.raises((RevenueError, ValidationError)):
        ProposalAttachments(store).import_file(OWNER, key(), upload_body(opp, **changes))
    assert store._db.execute("SELECT COUNT(*) FROM revenue_attachments").fetchone()[0] == 0


def test_file_limit_is_enforced_on_decoded_bytes(store):
    opp = opportunity(store)
    with pytest.raises((RevenueError, ValidationError)):
        ProposalAttachments(store).import_file(OWNER, key(), upload_body(opp, data=b"x" * 32769))


def test_interrupted_import_remains_quota_counted_and_retries_exactly(store, monkeypatch):
    opp = opportunity(store)
    files = ProposalAttachments(store)
    request_key, body = key(), upload_body(opp)
    real_write = module.write_private_bytes
    def fail(*_args, **_kwargs):
        raise OSError("fixture unavailable storage")
    monkeypatch.setattr(module, "write_private_bytes", fail)
    with pytest.raises(RevenueConflict):
        files.import_file(OWNER, request_key, body)
    reserved = dict(store._db.execute("SELECT * FROM revenue_attachments").fetchone())
    assert reserved["status"] == "importing"
    assert files.list(OWNER, opp["customer_id"]) == []
    with pytest.raises(RevenueConflict):
        store.create_customer(OWNER, request_key, {"name": "Fixture", "contact": "test.invalid", "record_mode": "test"})
    monkeypatch.setattr(module, "write_private_bytes", real_write)
    completed = files.import_file(OWNER, request_key, body)
    assert completed["artifact_id"] == reserved["artifact_id"]
    assert completed["expires_at"] == reserved["expires_at"]
    assert completed["status"] == "available"
    assert store._db.execute("SELECT COUNT(*) FROM revenue_attachments").fetchone()[0] == 1


def test_private_file_substitution_blocks_download_and_pending_approval(store):
    opp = opportunity(store)
    metadata, descriptor = attach(store, opp)
    prop = store.create_proposal(OWNER, key(), opp["id"], dict(proposal_body(opp), attachments=[descriptor]))
    approval = store.request_approval(OWNER, key(), "proposal", prop["id"], prop["revision"], prop["payload_digest"])["approval"]
    details = store.approval_details(approval["id"])
    assert details["review"]["attachments"] == [descriptor]
    file = ProposalAttachments(store)._path(metadata["artifact_id"])
    file.write_bytes(b"Changed after human review was prepared.")
    with pytest.raises(RevenueConflict):
        ProposalAttachments(store).download(OWNER, metadata["artifact_id"])
    with pytest.raises(RevenueConflict):
        store.decide_review(OWNER, approval["id"], task_id=approval["task_id"], expected_digest=approval["operation_digest"],
                            decision="approve", nonce=key())
    assert store.supervisor.approval(approval["id"])["status"] == "PENDING"
    # Missing or altered data does not stop the owner from rejecting a review.
    rejected = store.decide_review(OWNER, approval["id"], task_id=approval["task_id"], expected_digest=approval["operation_digest"],
                                  decision="reject", nonce=key())
    assert rejected["executed"] is False


def test_review_expiry_never_outlives_its_attachment_and_cleanup_keeps_hash_receipt(store):
    opp = opportunity(store)
    metadata, descriptor = attach(store, opp)
    soon = (datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat()
    with store.supervisor._tx() as db:
        db.execute("UPDATE revenue_attachments SET expires_at=? WHERE artifact_id=?", (soon, metadata["artifact_id"]))
    prop = store.create_proposal(OWNER, key(), opp["id"], dict(proposal_body(opp), attachments=[descriptor]))
    approval = store.request_approval(OWNER, key(), "proposal", prop["id"], prop["revision"], prop["payload_digest"])["approval"]
    assert approval["expires_at"] == soon
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    with store.supervisor._tx() as db:
        db.execute("UPDATE revenue_attachments SET expires_at=? WHERE artifact_id=?", (past, metadata["artifact_id"]))
    files = ProposalAttachments(store)
    assert files.cleanup_expired() == {"removed": 1, "pending": 0}
    assert not files._path(metadata["artifact_id"]).exists()
    receipt = store._db.execute("SELECT status,sha256 FROM revenue_attachments WHERE artifact_id=?", (metadata["artifact_id"],)).fetchone()
    assert tuple(receipt) == ("expired", metadata["sha256"])
    assert store.approval_details(approval["id"])["review"]["attachments"] == [descriptor]
    assert files.cleanup_expired() == {"removed": 0, "pending": 0}


def test_cleanup_refuses_symlink_and_changed_bytes_and_does_not_delete_target(store, tmp_path):
    opp = opportunity(store)
    one, _ = attach(store, opp)
    two, _ = attach(store, opp)
    files = ProposalAttachments(store)
    target = tmp_path / "untouched.txt"
    target.write_bytes(b"Original customer source must stay untouched.")
    path = files._path(one["artifact_id"])
    path.unlink()
    path.symlink_to(target)
    files._path(two["artifact_id"]).write_bytes(b"Unexpected replacement")
    with store.supervisor._tx() as db:
        db.execute("UPDATE revenue_attachments SET expires_at=?", ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),))
    assert files.cleanup_expired() == {"removed": 0, "pending": 2}
    assert target.read_bytes() == b"Original customer source must stay untouched."
    assert path.is_symlink()


def test_import_quota_counts_unfinished_uploads_and_never_changes_existing_review(store, monkeypatch):
    opp = opportunity(store)
    metadata, descriptor = attach(store, opp)
    prop = store.create_proposal(OWNER, key(), opp["id"], dict(proposal_body(opp), attachments=[descriptor]))
    monkeypatch.setattr(module, "MAX_CUSTOMER_FILES", 1)
    with pytest.raises(RevenueConflict):
        attach(store, opp)
    assert store.get(OWNER, "proposal", prop["id"])["payload_digest"] == prop["payload_digest"]
    assert ProposalAttachments(store).download(OWNER, metadata["artifact_id"])[0]["sha256"] == descriptor["sha256"]
