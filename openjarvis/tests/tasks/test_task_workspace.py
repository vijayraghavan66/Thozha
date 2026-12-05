from __future__ import annotations

import stat
import sys

import pytest

from openjarvis.security.private_files import (
    check_private_directory,
    ensure_private_directory,
)
from openjarvis.tasks.task_workspace import TaskWorkspace


@pytest.fixture
def private_root(tmp_path):
    root = tmp_path / "workspaces"
    ensure_private_directory(root)
    return root


def assert_private(path):
    check_private_directory(path)
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o700


def directory_symlink(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if sys.platform == "win32" and exc.winerror == 1314:
            pytest.skip("this Windows account cannot create symbolic links")
        raise


def test_task_workspace_ids_are_stable_scoped_and_distinct():
    first = TaskWorkspace("task_A-1")
    resumed = TaskWorkspace("task_A-1")
    other = TaskWorkspace("task_B-2")

    assert first.workspace_id == resumed.workspace_id
    assert first.workspace_id != other.workspace_id
    assert first.safari_session_id == resumed.safari_session_id
    assert first.safari_session_id != other.safari_session_id
    assert first.native_session_id(
        "com.thozha.fixture", "Counter"
    ) == resumed.native_session_id("com.thozha.fixture", "Counter")
    assert first.native_session_id(
        "com.thozha.fixture", "Counter"
    ) != other.native_session_id("com.thozha.fixture", "Counter")


@pytest.mark.parametrize("task_id", ["", "../outside", "/tmp/task", "a/b", "x" * 129])
def test_task_workspace_rejects_untrusted_task_path_segments(task_id):
    with pytest.raises(ValueError):
        TaskWorkspace(task_id)


def test_browser_profiles_are_private_and_separate_per_task(private_root):
    first = TaskWorkspace("task-one").ensure_browser_profile(private_root)
    second = TaskWorkspace("task-two").ensure_browser_profile(private_root)

    assert first != second
    assert first.is_dir() and second.is_dir()
    assert_private(first)
    assert_private(first.parent)
    assert_private(first.parent.parent)


def test_browser_profile_refuses_symlinked_task_directory(tmp_path, private_root):
    task = TaskWorkspace("task-one")
    root = task.browser_profile_path(private_root).parent.parent
    root.mkdir(parents=True, exist_ok=True)
    external = tmp_path / "external"
    external.mkdir(mode=0o700)
    task_root = root / task.workspace_id
    directory_symlink(task_root, external)

    with pytest.raises(PermissionError):
        task.ensure_browser_profile(private_root)


def test_safari_evidence_is_private_and_separate_per_task(private_root):
    first = TaskWorkspace("task-one").ensure_safari_evidence_dir(private_root)
    second = TaskWorkspace("task-two").ensure_safari_evidence_dir(private_root)

    assert first != second
    assert first.name == "SafariEvidence"
    assert_private(first)
    assert_private(first.parent)
    assert_private(first.parent.parent)


def test_computer_use_observations_are_private_and_separate_per_task(private_root):
    first = TaskWorkspace("task-one").ensure_computer_use_dir(private_root)
    second = TaskWorkspace("task-two").ensure_computer_use_dir(private_root)

    assert first != second
    assert first.name == "ComputerUse"
    assert_private(first)
    assert_private(first.parent)


def test_context_only_child_workspace_is_empty_private_and_task_scoped(private_root):
    first = TaskWorkspace("child-one").ensure_agent_analysis_dir(private_root)
    second = TaskWorkspace("child-two").ensure_agent_analysis_dir(private_root)

    assert first != second
    assert first.name == "AgentAnalysis"
    assert list(first.iterdir()) == []
    assert_private(first)
    assert_private(first.parent)


def test_context_only_child_workspace_refuses_symlinked_task_root(
    tmp_path, private_root
):
    task = TaskWorkspace("child-one")
    task_root = task.browser_profile_path(private_root).parent
    task_root.parent.mkdir(parents=True, exist_ok=True)
    external = tmp_path / "external"
    external.mkdir(mode=0o700)
    directory_symlink(task_root, external)

    with pytest.raises(PermissionError):
        task.ensure_agent_analysis_dir(private_root)
