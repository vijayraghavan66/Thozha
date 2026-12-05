"""Source provenance stays bounded through policy, synthesis, and Web activity."""

from __future__ import annotations

from contextlib import closing

import pytest

from openjarvis.security.authorization_policy import classify_mac_operation
from openjarvis.server.thozha_web_supervisor import _safe_event
from openjarvis.tasks.research_evidence import repository_source_evidence
from openjarvis.tasks.supervisor import SupervisorStore

URL = "https://github.com/example/project"
SOURCE = {
    "url": URL,
    "source_kind": "file",
    "source_path": "src/main.py",
    "source_sha256": "b" * 64,
    "commit": "c" * 40,
}


@pytest.fixture
def research_task(tmp_path):
    with closing(SupervisorStore(str(tmp_path / "research.db"))) as store:
        created = store.create_link_task(
            f"Research the architecture of {URL}",
            capability_scope=["read_only"],
            idempotency_key="source-policy-task-0001",
            owner_actor="device:" + "a" * 32,
        )
        store.start_link_task(
            created["task_id"],
            objective_digest=created["objective_digest"],
            objective_text_digest=created["objective_digest"],
            capability_scope=["read_only_research"],
            idempotency_key=created["idempotency_key"],
        )
        yield store.get_task(created["task_id"])


@pytest.mark.parametrize("path", ["README.md", "docs/design.md", "src/main.py"])
def test_owner_named_repository_allows_bounded_relative_source(research_task, path):
    decision = classify_mac_operation(
        research_task,
        tool="background_research_read_repository",
        arguments={"url": URL, "path": path},
        allowlisted_apps=frozenset(),
    )
    assert decision.outcome == "ALLOWED_AUTOMATICALLY"


@pytest.mark.parametrize(
    "arguments",
    [
        {"url": "https://github.com/example/unrelated", "path": "src/main.py"},
        {"url": URL, "path": "src/main.py", "ref": "main"},
        *[
            {"url": URL, "path": path}
            for path in (
                "../secret.py",
                "/secret.py",
                ".github/workflows/ci.yml",
                "a\\b.py",
                "a.py?ref=main",
                "%2e%2e/x.py",
                "a" * 513,
                42,
                None,
            )
        ],
    ],
)
def test_source_selection_never_expands_repository_or_path_scope(
    research_task, arguments
):
    assert (
        classify_mac_operation(
            research_task,
            tool="background_research_read_repository",
            arguments=arguments,
            allowlisted_apps=frozenset(),
        ).outcome
        == "DENIED"
    )


def test_pinned_provenance_retains_identity_without_source_contents():
    assert (
        repository_source_evidence(
            {**SOURCE, "source_excerpt": "private-looking code", "token": "never copy"},
            projects={URL},
        )
        == SOURCE
    )
    assert repository_source_evidence(SOURCE, projects={URL + "-other"}) is None
    legacy = {"url": URL, "readme_sha256": "d" * 64}
    assert repository_source_evidence(legacy, projects={URL}) == legacy
    assert "commit" not in repository_source_evidence(legacy)


@pytest.mark.parametrize("key", ["source_path", "source_sha256", "commit"])
def test_file_receipt_requires_complete_pinned_provenance(key):
    invalid = {**SOURCE, "readme_sha256": "d" * 64}
    invalid.pop(key)
    assert repository_source_evidence(invalid, projects={URL}) is None


def test_readme_fallback_is_explicitly_unpinned():
    fallback = {
        "url": URL, "readme_sha256": "d" * 64, "source_kind": "readme",
        "source_pinned": False, "source_representation": "rendered_html_text",
    }
    assert repository_source_evidence(fallback, projects={URL}) == fallback
    assert repository_source_evidence({**fallback, "source_pinned": True}) is None
    assert repository_source_evidence({**SOURCE, "source_pinned": False}) is None


def test_web_activity_only_exposes_validated_repository_identity():
    event = {
        "event_type": "research.repository_read",
        "payload": {
            **SOURCE,
            "source_excerpt": "content is not activity",
            "token": "secret",
        },
    }
    projected = _safe_event(event, task_id="a" * 32)
    assert projected["payload"] == {
        key: value for key, value in SOURCE.items() if key != "url"
    }
    event["payload"].update(
        source_path="../../secret.txt", source_sha256="not a hash", commit="main"
    )
    assert _safe_event(event, task_id="a" * 32)["payload"] == {"source_kind": "file"}
    event["event_type"] = "unrelated.event"
    assert _safe_event(event, task_id="a" * 32)["payload"] == {}
