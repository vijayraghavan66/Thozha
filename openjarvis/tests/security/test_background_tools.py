from __future__ import annotations

import json

import pytest

from openjarvis import mac_desktop_mcp as mcp
from openjarvis.security.authorization_policy import classify_mac_operation
from openjarvis.server.goal_routes import _missing_supervisor_tool_evidence
from openjarvis.tasks.supervisor import SupervisorStore


@pytest.fixture
def task_store(tmp_path, monkeypatch):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "agent-browser")
    monkeypatch.setenv("THOZHA_BACKGROUND_ONLY", "1")
    store = SupervisorStore(tmp_path / "supervisor.db")
    monkeypatch.setattr(mcp, "_supervisor_store", lambda: store)
    monkeypatch.setattr(mcp, "MODE", "control")
    monkeypatch.setattr(mcp, "_SUPERVISOR_AUTO_AUTHORIZED", True)
    yield store
    store.close()


def start(store, monkeypatch, objective):
    task = store.create_link_task(
        objective, capability_scope=["assistant"],
        idempotency_key="background-tool-test-0001", owner_actor="device:" + "b" * 32,
    )
    task_id = task["task_id"]
    store.start_link_task(
        task_id, objective_digest=task["objective_digest"],
        objective_text_digest=task["objective_digest"],
        capability_scope=["assistant"], idempotency_key=task["idempotency_key"],
    )
    monkeypatch.setattr(mcp, "_SUPERVISOR_TASK_ID", task_id)
    return task_id


def test_office_mode_denies_even_preapproved_native_dispatch(task_store, monkeypatch):
    task_id = start(task_store, monkeypatch, "Open Safari and capture a screenshot")
    monkeypatch.setattr(mcp, "_SUPERVISOR_APPROVAL_CONSUMED", True)
    monkeypatch.setattr(mcp, "_run_opencomputer", lambda *a: pytest.fail("native call"))
    result = mcp.call_tool("capture_screen", {})
    assert result["isError"] is True
    assert "INTERACTIVE_REQUIRED" in result["content"][0]["text"]
    assert task_store.events(task_id)[-1]["payload"]["decision"] == "DENIED"
    assert _missing_supervisor_tool_evidence(task_store, task_id, task_store.get_task(task_id)) == [
        "interactive desktop session",
    ]


def test_headless_fixture_requires_verified_cleanup_and_diagnostic_evidence(task_store, monkeypatch):
    from openjarvis.tools import task_browser

    task_id = start(task_store, monkeypatch, "Inspect Chrome DevTools JavaScript error in a local webpage")
    sample = {
        "headless": True, "verified": True,
        "page_url": "http://thozha-fixture.invalid/index.html",
        "javascript_exception": {"source_url": "http://thozha-fixture.invalid/app.js", "line": 2},
        "failed_request": {"url": "http://127.0.0.1:1/thozha-fixture-missing.png", "error": "net::ERR_UNSAFE_PORT"},
        "cleanup_verified": False,
    }

    async def diagnose(*, task_id, cancelled):
        assert not cancelled()
        return sample

    monkeypatch.setattr(task_browser, "diagnose_browser_fixture", diagnose)
    assert mcp.call_tool("background_browser_diagnose_fixture", {})["isError"]
    assert _missing_supervisor_tool_evidence(task_store, task_id, task_store.get_task(task_id))
    sample["cleanup_verified"] = True
    assert not mcp.call_tool("background_browser_diagnose_fixture", {})["isError"]
    assert not _missing_supervisor_tool_evidence(task_store, task_id, task_store.get_task(task_id))


def test_headless_youtube_is_exact_and_safari_is_interactive(task_store, monkeypatch):
    task_id = start(task_store, monkeypatch, "Search YouTube for Avengers Doomsday trailer and show the results.")
    task = task_store.get_task(task_id)
    classify = lambda **args: classify_mac_operation(task, allowlisted_apps=frozenset({"agent-browser"}), **args)
    tool = "background_browser_youtube_search"
    exact = {"query": "Avengers Doomsday trailer"}
    assert classify(tool=tool, arguments=exact).outcome == "ALLOWED_WITH_TASK_SCOPE"
    for arguments in ({**exact, "url": "http://localhost"}, {"query": "different query"}):
        assert classify(tool=tool, arguments=arguments).outcome == "DENIED"
    assert classify(tool="safari_youtube_search", arguments=exact).outcome == "DENIED"


def test_report_requires_source_reads_and_saves_one_private_artifact(task_store, monkeypatch, tmp_path):
    from openjarvis.tools import repository_research
    from openjarvis.server import supervisor_routes
    from openjarvis.tasks.artifact_store import ArtifactStore

    urls = ["https://github.com/example/a", "https://github.com/example/b"]
    task_id = start(task_store, monkeypatch, f"Research {' and '.join(urls)} and create a comparison report.")
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    artifacts = ArtifactStore(tmp_path / "artifacts", tmp_path / "artifacts.db")
    monkeypatch.setattr(supervisor_routes, "_ARTIFACT_STORE", artifacts)
    monkeypatch.setattr(repository_research, "read_public_repository", lambda url: {"url": url, "readme_sha256": "a" * 64})
    report = {"markdown": "\n".join(urls)}
    assert mcp.call_tool("background_research_save_report", report)["isError"]
    assert mcp.call_tool("background_research_read_repository", {"url": "https://github.com/unrelated/c"})["isError"]
    for url in urls:
        assert not mcp.call_tool("background_research_read_repository", {"url": url})["isError"]
    result = mcp.call_tool("background_research_save_report", report)
    assert not result["isError"]
    artifact_id = json.loads(result["content"][0]["text"])["artifact_id"]
    listed = artifacts.list_for_task(task_id, "b" * 32)
    assert len(listed) == 1 and listed[0].artifact_id == artifact_id
    _, archive = artifacts.download(task_id, "b" * 32, artifact_id)
    assert b"research-report.md" in archive
    assert not _missing_supervisor_tool_evidence(task_store, task_id, task_store.get_task(task_id))
    assert mcp.call_tool("background_research_save_report", report)["isError"]
    artifacts.close()


def test_public_html_fallback_extracts_repository_identity_and_readme(monkeypatch):
    from openjarvis.tools import repository_research

    embedded = {
        "payload": {
            "codeViewLayoutRoute": {
                "repo": {
                    "ownerLogin": "example",
                    "name": "repo",
                    "defaultBranch": "main",
                    "public": True,
                    "private": False,
                    "isArchived": False,
                }
            },
            "codeViewRepoRoute": {
                "overview": {
                    "sidebarAboutData": {
                        "description": "A public test project",
                        "repo": {"license": {"spdxId": "MIT"}},
                    },
                    "overviewFiles": [{
                        "path": "README.md",
                        "richText": "<article><h1>Fixture project</h1><p>Read only controls.</p></article>",
                    }],
                }
            },
        }
    }
    html = (
        '<script data-target="react-app.embeddedData">'
        + json.dumps(embedded)
        + "</script>"
    ).encode()

    class Response:
        status_code = 200
        headers = {}

        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self, chunk_size):
            yield self.body

    class Client:
        def __init__(self, *, base_url, **_kwargs):
            assert base_url == "https://github.com"

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def stream(self, method, route, **_kwargs):
            assert method == "GET"
            assert route == "/example/repo"
            return Response(html)

    monkeypatch.setattr(repository_research.httpx, "Client", Client)
    result = repository_research._read_public_html_repository("example/repo")
    assert result[:5] == ("A public test project", "", "MIT", False, "main")
    assert result[5].decode() == "Fixture project Read only controls."
