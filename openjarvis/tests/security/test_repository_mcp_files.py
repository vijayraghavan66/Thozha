from __future__ import annotations

import json

import pytest

from openjarvis import mac_desktop_mcp
from openjarvis.security.authorization_policy import PolicyDecision
from openjarvis.tasks.supervisor import SupervisorStore
from openjarvis.tools import repository_research


@pytest.mark.parametrize(
    ("path", "pinned"), [(None, True), ("src/example.py", True), (None, False)]
)
def test_repository_reader_forwards_optional_path_and_records_provenance(
    monkeypatch, tmp_path, path, pinned
):
    url = "https://github.com/example/project"
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    task = store.create_link_task(
        f"Research {url} and inspect its implementation.",
        capability_scope=["assistant"],
        idempotency_key="repository-file-provenance",
        owner_actor="device:" + "c" * 32,
    )
    store.start_link_task(
        task["task_id"],
        objective_digest=task["objective_digest"],
        objective_text_digest=task["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=task["idempotency_key"],
    )
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_STORE", store)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", task["task_id"])
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_AUTO_AUTHORIZED", True)
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_authorization_decision",
        lambda *_args, **_kwargs: PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "test"),
    )
    calls = []

    def reader(requested_url, **kwargs):
        calls.append((requested_url, kwargs))
        return {
            "url": requested_url,
            **(
                {"commit": "a" * 40, "source_path": path or "README.md"}
                if pinned
                else {}
            ),
            "source_sha256": "b" * 64,
            "source_excerpt": "bounded source content",
            "source_pinned": pinned,
            "source_representation": "git_blob_utf8"
            if pinned
            else "rendered_html_text",
            **({"readme_sha256": "b" * 64} if path is None else {}),
        }

    monkeypatch.setattr(repository_research, "read_public_repository", reader)
    arguments = {"url": url, **({"path": path} if path is not None else {})}
    try:
        response = mac_desktop_mcp.call_tool(
            "background_research_read_repository", arguments
        )
        assert response["isError"] is False, response
        assert calls == [(url, {"path": path} if path is not None else {})]
        result = json.loads(response["content"][0]["text"])
        assert result.get("source_path") == ((path or "README.md") if pinned else None)
        event = next(
            item
            for item in store.events(task["task_id"])
            if item["event_type"] == "research.repository_read"
        )["payload"]
        assert event["source_kind"] == ("file" if path is not None else "readme")
        if pinned:
            assert event["source_path"] == result["source_path"]
            assert event["commit"] == "a" * 40
        else:
            assert "source_path" not in event and "commit" not in event
        assert event["source_pinned"] is pinned
        assert event["source_representation"] == result["source_representation"]
        assert event["source_sha256"] == "b" * 64
        assert ("readme_sha256" in event) is (path is None)
        assert "source_excerpt" not in event
    finally:
        store.close()


@pytest.mark.parametrize("mode", ["research", "verification", "control"])
def test_repository_reader_schema_has_only_optional_repository_relative_path(
    monkeypatch, mode
):
    monkeypatch.setattr(mac_desktop_mcp, "MODE", mode)
    tool = next(
        item
        for item in mac_desktop_mcp.tool_list()
        if item["name"] == "background_research_read_repository"
    )
    assert set(tool["inputSchema"]["properties"]) == {"url", "path"}
    assert tool["inputSchema"]["required"] == ["url"]
    assert tool["inputSchema"]["additionalProperties"] is False
    assert tool["inputSchema"]["properties"]["path"]["maxLength"] == 512
    if mode in {"research", "verification"}:
        assert len(mac_desktop_mcp.tool_list()) == 1
