from __future__ import annotations

import stat

import pytest

from openjarvis.tasks.task_workspace import TaskWorkspace


def test_task_workspace_ids_are_stable_scoped_and_distinct():
    first = TaskWorkspace("task_A-1")
    resumed = TaskWorkspace("task_A-1")
    other = TaskWorkspace("task_B-2")

    assert first.workspace_id == resumed.workspace_id
    assert first.workspace_id != other.workspace_id
    assert first.safari_session_id == resumed.safari_session_id
    assert first.safari_session_id != other.safari_session_id
    assert first.native_session_id("com.thozha.fixture", "Counter") == resumed.native_session_id(
        "com.thozha.fixture", "Counter"
    )
    assert first.native_session_id("com.thozha.fixture", "Counter") != other.native_session_id(
        "com.thozha.fixture", "Counter"
    )


@pytest.mark.parametrize("task_id", ["", "../outside", "/tmp/task", "a/b", "x" * 129])
def test_task_workspace_rejects_untrusted_task_path_segments(task_id):
    with pytest.raises(ValueError):
        TaskWorkspace(task_id)


def test_browser_profiles_are_private_and_separate_per_task(tmp_path):
    first = TaskWorkspace("task-one").ensure_browser_profile(tmp_path)
    second = TaskWorkspace("task-two").ensure_browser_profile(tmp_path)

    assert first != second
    assert first.is_dir() and second.is_dir()
    assert stat.S_IMODE(first.stat().st_mode) == 0o700
    assert stat.S_IMODE(first.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(first.parent.parent.stat().st_mode) == 0o700


def test_browser_profile_refuses_symlinked_task_directory(tmp_path):
    task = TaskWorkspace("task-one")
    root = task.browser_profile_path(tmp_path).parent.parent
    root.mkdir(parents=True, exist_ok=True)
    external = tmp_path / "external"
    external.mkdir(mode=0o700)
    task_root = root / task.workspace_id
    task_root.symlink_to(external, target_is_directory=True)

    with pytest.raises(PermissionError):
        task.ensure_browser_profile(tmp_path)


def test_safari_evidence_is_private_and_separate_per_task(tmp_path):
    first = TaskWorkspace("task-one").ensure_safari_evidence_dir(tmp_path)
    second = TaskWorkspace("task-two").ensure_safari_evidence_dir(tmp_path)

    assert first != second
    assert first.name == "SafariEvidence"
    assert stat.S_IMODE(first.stat().st_mode) == 0o700
    assert stat.S_IMODE(first.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(first.parent.parent.stat().st_mode) == 0o700


def test_computer_use_observations_are_private_and_separate_per_task(tmp_path):
    first = TaskWorkspace("task-one").ensure_computer_use_dir(tmp_path)
    second = TaskWorkspace("task-two").ensure_computer_use_dir(tmp_path)

    assert first != second
    assert first.name == "ComputerUse"
    assert stat.S_IMODE(first.stat().st_mode) == 0o700
    assert stat.S_IMODE(first.parent.stat().st_mode) == 0o700


def test_context_only_child_workspace_is_empty_private_and_task_scoped(tmp_path):
    first = TaskWorkspace("child-one").ensure_agent_analysis_dir(tmp_path)
    second = TaskWorkspace("child-two").ensure_agent_analysis_dir(tmp_path)

    assert first != second
    assert first.name == "AgentAnalysis"
    assert list(first.iterdir()) == []
    assert stat.S_IMODE(first.stat().st_mode) == 0o700
    assert stat.S_IMODE(first.parent.stat().st_mode) == 0o700


def test_context_only_child_workspace_refuses_symlinked_task_root(tmp_path):
    task = TaskWorkspace("child-one")
    task_root = task.browser_profile_path(tmp_path).parent
    task_root.parent.mkdir(parents=True, exist_ok=True)
    external = tmp_path / "external"
    external.mkdir(mode=0o700)
    task_root.symlink_to(external, target_is_directory=True)

    with pytest.raises(PermissionError):
        task.ensure_agent_analysis_dir(tmp_path)
