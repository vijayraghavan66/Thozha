from __future__ import annotations

import shutil
import stat

import pytest

from openjarvis import mac_desktop_mcp


def test_control_tool_schema_has_unique_names(monkeypatch):
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    names = [tool["name"] for tool in mac_desktop_mcp.tool_list()]

    assert len(names) == len(set(names))
    assert names.count("safari_public_research") == 1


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
