from __future__ import annotations

import hashlib
import shutil
import json
import stat
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from openjarvis import mac_desktop_mcp


def test_control_tool_schema_has_unique_names(monkeypatch):
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    names = [tool["name"] for tool in mac_desktop_mcp.tool_list()]

    assert len(names) == len(set(names))
    assert names.count("safari_public_research") == 1
    assert names.count("intellij_inspect_project") == 1
    assert names.count("computer_use_observe") == 1
    assert names.count("computer_use_action") == 1
    assert names.count("computer_use_create_fixture") == 1
    assert not {"click", "type_text", "press_key", "scroll"}.intersection(names)

    monkeypatch.setattr(mac_desktop_mcp, "MODE", "read")
    read_names = {tool["name"] for tool in mac_desktop_mcp.tool_list()}
    assert "computer_use_create_fixture" not in read_names


@pytest.mark.parametrize("legacy", ["click", "type_text", "press_key", "scroll"])
def test_legacy_unscoped_global_input_is_disabled(legacy):
    result = mac_desktop_mcp.call_tool(legacy, {})
    assert result["isError"] is True
    assert "Legacy global input is disabled" in result["content"][0]["text"]


def test_computer_use_observation_is_task_bound_private_and_one_shot(tmp_path, monkeypatch):
    from openjarvis.tasks.task_workspace import TaskWorkspace

    task_id = "a" * 32
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", task_id)
    monkeypatch.setattr(TaskWorkspace, "ensure_computer_use_dir", lambda _self: tmp_path)
    picture = {
        "windowId": 17,
        "windowTitle": "Google",
        "displayId": 1,
        "width": 1000,
        "height": 700,
        "scale": 1.0,
    }
    observation_id = mac_desktop_mcp._store_computer_use_observation(
        "agent-browser", 123, picture
    )
    path = tmp_path / f"{observation_id}.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    record = mac_desktop_mcp._consume_computer_use_observation(
        observation_id, "agent-browser"
    )
    assert record["task_id"] == task_id
    assert record["pid"] == 123
    assert record["window_id"] == 17
    assert not path.exists()
    with pytest.raises(FileNotFoundError):
        mac_desktop_mcp._consume_computer_use_observation(
            observation_id, "agent-browser"
        )


def test_computer_use_screenshot_evidence_is_private_and_digest_named(tmp_path, monkeypatch):
    from openjarvis.tasks.task_workspace import TaskWorkspace

    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", "c" * 32)
    monkeypatch.setattr(TaskWorkspace, "ensure_computer_use_dir", lambda _self, base_dir=None: tmp_path)
    artifact, digest = mac_desktop_mcp._store_computer_use_screenshot(b"png fixture", phase="before")
    path = Path(artifact)
    assert path.parent.name == "Evidence"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert digest[:24] in path.name
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


def test_devtools_fixture_writer_creates_only_fixed_private_files(tmp_path, monkeypatch):
    from openjarvis.tasks.supervisor import SupervisorStore
    from openjarvis.tasks.task_workspace import TaskWorkspace

    task_id = "b" * 32
    objective = "Open Chrome DevTools and investigate a JavaScript error in a disposable local webpage."
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    task_ref = store.create_link_task(
        objective,
        capability_scope=["assistant"],
        idempotency_key="fixture-write-test-0001",
        owner_actor="device:" + "c" * 32,
    )
    task_id = task_ref["task_id"]
    store.start_link_task(
        task_id,
        objective_digest=task_ref["objective_digest"],
        objective_text_digest=task_ref["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=task_ref["idempotency_key"],
    )
    fixture_root = tmp_path / "Application Support" / "BrowserFixtures"
    fixture_root.mkdir(parents=True, mode=0o700)
    events = []
    decision = type("Decision", (), {"outcome": "ALLOWED_WITH_TASK_SCOPE", "reason": "task fixture"})()
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", task_id)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_SOURCE", "jarvis_link")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_SCOPE", "assistant")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_AUTO_AUTHORIZED", True)
    monkeypatch.setattr(mac_desktop_mcp, "_supervisor_store", lambda: store)
    monkeypatch.setattr(mac_desktop_mcp, "_authorization_decision", lambda *_a, **_k: decision)
    monkeypatch.setattr(mac_desktop_mcp, "_record_desktop_event", lambda *a, **k: events.append((a, k)) or True)
    monkeypatch.setattr(TaskWorkspace, "ensure_browser_fixture_dir", lambda _self, base_dir=None: fixture_root)
    monkeypatch.setattr(TaskWorkspace, "browser_fixture_dir", lambda _self, base_dir=None: fixture_root)

    result = mac_desktop_mcp.call_tool("computer_use_create_fixture", {})
    assert result["isError"] is not True
    fixture = json.loads(result["content"][0]["text"])
    page_url = mac_desktop_mcp._scoped_browser_fixture_url(fixture["page_url"])
    page = Path(unquote(urlsplit(page_url).path))
    source = Path(fixture["source_file"])
    assert page.name == "index.html"
    page_text = page.read_text(encoding="utf-8")
    assert "Content-Security-Policy" in page_text
    assert "127.0.0.1:1/thozha-fixture-missing.png" in page_text
    assert "connect-src http://127.0.0.1:1" in page_text
    assert "https://" not in page_text
    assert "missingFixtureVariable" in source.read_text(encoding="utf-8")
    assert stat.S_IMODE(page.stat().st_mode) == 0o600
    assert stat.S_IMODE(source.stat().st_mode) == 0o600
    assert page_url == fixture["page_url"]
    assert events and events[-1][0][0] == "computer_use_fixture_created"
    store.close()


def test_supervisor_bound_finder_listing_records_execution_evidence(
    tmp_path, monkeypatch
):
    root = tmp_path / "authorized"
    root.mkdir(mode=0o700)
    (root / "notes.txt").write_text("test file", encoding="utf-8")
    events = []
    store = type(
        "Store",
        (),
        {"record_event": lambda _self, *args: events.append(args)},
    )()
    decision = type(
        "Decision", (), {"outcome": "ALLOWED_AUTOMATICALLY", "reason": "scoped"}
    )()
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", "a" * 32)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_AUTO_AUTHORIZED", True)
    monkeypatch.setattr(mac_desktop_mcp, "_supervisor_store", lambda: store)
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_finder_task_scope",
        lambda: {"directories": [str(root)], "max_depth": 3},
    )
    monkeypatch.setattr(
        mac_desktop_mcp, "_authorization_decision", lambda *_args, **_kwargs: decision
    )

    result = mac_desktop_mcp.call_tool(
        "finder_list_directory", {"directory": str(root)}
    )

    assert result["isError"] is not True
    assert "notes.txt" in result["content"][0]["text"]
    assert [event[1] for event in events] == [
        "mac.finder.list_started",
        "mac.finder.list_completed",
    ]


def test_finder_list_and_find_skip_hidden_and_symlink_entries(tmp_path, monkeypatch):
    root = tmp_path / "authorized"
    root.mkdir(mode=0o700)
    (root / "README.txt").write_text("Disposable test file", encoding="utf-8")
    (root / ".private.txt").write_text("Must not be listed", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("Must not be followed", encoding="utf-8")
    (root / "linked.txt").symlink_to(outside)
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_finder_task_scope",
        lambda: {
            "directories": [str(root)],
            "operations": ["list", "find"],
            "max_depth": 3,
        },
    )
    monkeypatch.setattr(
        mac_desktop_mcp, "_record_desktop_event", lambda *_args, **_kwargs: True
    )

    listing = mac_desktop_mcp._finder_list_directory({"directory": str(root)})
    found = mac_desktop_mcp._finder_find_files(
        {"directory": str(root), "extension": "txt"}
    )

    assert [item["name"] for item in listing["items"]] == ["README.txt"]
    assert [item["name"] for item in found["files"]] == ["README.txt"]
    assert found["files"][0]["path"] == str(root / "README.txt")


def test_native_finder_paths_normalize_only_the_system_private_temp_alias():
    assert (
        mac_desktop_mcp._native_canonical_finder_path(
            "/private/tmp/thozha-fixture/README.txt"
        )
        == "/tmp/thozha-fixture/README.txt"
    )
    assert (
        mac_desktop_mcp._native_canonical_finder_path("/Users/test/README.txt")
        == "/Users/test/README.txt"
    )


def test_finder_reveal_requires_exact_accessibility_selected_state(tmp_path):
    target = tmp_path / "README.txt"

    assert mac_desktop_mcp._finder_selected_file_evidence(
        target,
        [
            {"role": "AXRow", "title": "other.txt", "selected": True},
            {"role": "AXRow", "title": "README.txt", "selected": True},
        ],
    ) == {"verified": True, "selected_node_count": 1}
    assert mac_desktop_mcp._finder_selected_file_evidence(
        target, [{"role": "AXRow", "title": "README.txt", "selected": False}]
    ) == {"verified": False, "selected_node_count": 0}


def test_finder_path_rejects_scope_escape_symlink_and_sensitive_files(tmp_path):
    root = tmp_path / "authorized"
    root.mkdir(mode=0o700)
    secret = root / "private.pem"
    secret.write_text("test-only", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = root / "linked"
    link.symlink_to(outside)
    scope = {"directories": [str(root)]}

    assert mac_desktop_mcp._finder_path(str(root), directory=True, scope=scope) == root
    with pytest.raises(PermissionError, match="FINDER_PATH_OUT_OF_SCOPE"):
        mac_desktop_mcp._finder_path(str(outside), directory=True, scope=scope)
    with pytest.raises(PermissionError, match="SYMLINK_REJECTED"):
        mac_desktop_mcp._finder_path(str(link), directory=True, scope=scope)
    with pytest.raises(PermissionError, match="SENSITIVE_FILE_BLOCKED"):
        mac_desktop_mcp._finder_path(str(secret), directory=False, scope=scope)


def test_finder_summary_write_is_atomic_scoped_and_never_overwrites(
    tmp_path, monkeypatch
):
    root = tmp_path / "authorized"
    root.mkdir(mode=0o700)
    events = []
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", "a" * 32)
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_finder_task_scope",
        lambda: {"directories": [str(root)], "operations": ["write_summary"]},
    )
    fake_store = type(
        "Store",
        (),
        {
            "record_event": lambda *args: events.append(args),
            "events": lambda *args: [],
        },
    )()
    monkeypatch.setattr(mac_desktop_mcp, "_supervisor_store", lambda: fake_store)

    result = mac_desktop_mcp._write_finder_task_summary(
        {"directory": str(root), "content": "# Verified sources\n\nA short result."}
    )

    summary = root / "Thozha-Research.md"
    assert (
        summary.read_text(encoding="utf-8") == "# Verified sources\n\nA short result.\n"
    )
    assert result["readback_verified"] is True
    assert stat.S_IMODE(summary.stat().st_mode) == 0o600
    assert len(events) == 1
    with pytest.raises(FileExistsError, match="FINDER_SUMMARY_ALREADY_EXISTS"):
        mac_desktop_mcp._write_finder_task_summary(
            {"directory": str(root), "content": "overwrite"}
        )


def test_intellij_inspection_lists_only_bounded_safe_project_paths(
    tmp_path, monkeypatch
):
    project = tmp_path / "intellij-fixture"
    project.mkdir(mode=0o700)
    (project / "src").mkdir()
    (project / "src" / "Broken.java").write_text(
        "class Broken { void run() { int value = ; } }\n", encoding="utf-8"
    )
    (project / ".idea").mkdir()
    (project / ".idea" / "workspace.xml").write_text("private", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("not followed", encoding="utf-8")
    (project / "linked.txt").symlink_to(outside)
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_intellij_project_directory",
        lambda _path: (project, {"projects": [str(project)], "max_depth": 3}),
    )

    result = mac_desktop_mcp._intellij_inspect_project(
        {"project_dir": str(project)}
    )

    paths = {item["path"] for item in result["items"]}
    assert "src/Broken.java" in paths
    assert ".idea/workspace.xml" not in paths
    assert "linked.txt" not in paths
    assert result["contents_read"] is False
    assert result["java_file_count"] == 1


def test_intellij_window_verification_retries_a_transient_no_window(
    monkeypatch,
):
    responses = [
        RuntimeError("NO_WINDOW: IntelliJ is still starting"),
        {"windows": [{"title": "java-project — IntelliJ IDEA"}]},
    ]

    def observe(*_args, **_kwargs):
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(
        mac_desktop_mcp,
        "_run_opencomputer",
        observe,
    )
    monkeypatch.setattr(mac_desktop_mcp.time, "sleep", lambda _seconds: None)

    result = mac_desktop_mcp._verify_window_contains(
        "com.jetbrains.intellij", "java-project", retries=3
    )

    assert result["verified"] is True
    assert result["window_title_match"] is True
    assert result["window_count"] == 1


def test_intellij_java_diagnostic_reports_real_compiler_line_in_scoped_project(
    tmp_path,
):
    javac = shutil.which("javac")
    if not javac:
        pytest.skip("A Java compiler is not installed in this test environment")
    project = tmp_path / "intellij-fixture"
    source = project / "src" / "main" / "java" / "Hello.java"
    source.parent.mkdir(parents=True)
    source.write_text(
        """public class Hello {
    public static void main(String[] args) {
        System.out.println("hello")
    }
}
""",
        encoding="utf-8",
    )

    result = mac_desktop_mcp._run_intellij_java_diagnostics(project)

    assert result["success"] is False
    assert result["compiled_files"] == 1
    assert result["diagnostic_count"] >= 1
    assert result["diagnostics"][0]["file"] == "src/main/java/Hello.java"
    assert result["diagnostics"][0]["line"] == 3
    assert "';' expected" in result["diagnostics"][0]["message"]
    assert "System.out.println" not in result["diagnostics"][0]["message"]
