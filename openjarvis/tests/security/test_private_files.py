from __future__ import annotations

import os
import stat
import subprocess
import sys

import pytest

from openjarvis.security.private_files import (
    check_private_directory,
    check_private_file,
    ensure_private_directory,
    read_private_bytes,
    write_private_bytes,
)


def test_new_private_objects_and_bounded_read(tmp_path):
    root = tmp_path / "private"
    ensure_private_directory(root)
    check_private_directory(root)
    target = root / "evidence.bin"
    write_private_bytes(target, b"bounded evidence")
    check_private_file(target)
    assert read_private_bytes(target, max_bytes=100) == b"bounded evidence"
    with pytest.raises(PermissionError):
        read_private_bytes(target, max_bytes=3)
    with pytest.raises(FileExistsError):
        write_private_bytes(target, b"must not replace")
    assert target.read_bytes() == b"bounded evidence"
    if sys.platform != "win32":
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_private_file_rejects_hardlinks_without_reading_them(tmp_path):
    root = tmp_path / "private"
    ensure_private_directory(root)
    target = root / "evidence.bin"
    write_private_bytes(target, b"private")
    os.link(target, root / "alias")
    with pytest.raises(PermissionError):
        read_private_bytes(target, max_bytes=100)
    with pytest.raises(PermissionError):
        check_private_file(root / "alias")


def test_private_directory_rejects_symlink(tmp_path):
    real = tmp_path / "real"
    ensure_private_directory(real)
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(real, target_is_directory=True)
    except OSError as exc:
        if sys.platform == "win32" and exc.winerror == 1314:
            pytest.skip("this Windows account cannot create symbolic links")
        raise
    with pytest.raises(PermissionError):
        ensure_private_directory(alias)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ancestor descriptor checks")
def test_posix_ancestor_symlink_cannot_redirect_private_operations(tmp_path):
    real = tmp_path / "real"
    ensure_private_directory(real)
    write_private_bytes(real / "secret", b"protected")
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    for operation in (
        lambda: ensure_private_directory(alias / "new", parents=True),
        lambda: check_private_file(alias / "secret"),
        lambda: read_private_bytes(alias / "secret", max_bytes=100),
        lambda: write_private_bytes(alias / "new-file", b"forbidden"),
    ):
        with pytest.raises(PermissionError):
            operation()
    assert not (real / "new").exists()
    assert not (real / "new-file").exists()
    assert (real / "secret").read_bytes() == b"protected"


@pytest.mark.skipif(
    sys.platform != "win32", reason="actual Windows directory share pin"
)
def test_windows_held_parent_cannot_be_renamed(tmp_path):
    from openjarvis.security.private_files import _Windows

    parent = tmp_path / "pinned"
    ensure_private_directory(parent)
    api = _Windows()
    with api.parents(parent / "future-file"):
        with pytest.raises(OSError):
            parent.rename(tmp_path / "redirected")
        assert parent.is_dir()
    parent.rename(tmp_path / "released")
    assert (tmp_path / "released").is_dir()


@pytest.mark.skipif(sys.platform != "win32", reason="actual Windows junction semantics")
def test_windows_reparse_ancestor_is_rejected_before_creating_evidence(tmp_path):
    real = tmp_path / "real"
    ensure_private_directory(real)
    alias = tmp_path / "junction"
    subprocess.run(
        ["cmd", "/d", "/c", "mklink", "/J", str(alias), str(real)],
        check=True,
        capture_output=True,
    )
    try:
        with pytest.raises(PermissionError):
            ensure_private_directory(alias / "evidence")
        assert not (real / "evidence").exists()
    finally:
        alias.rmdir()


def test_existing_private_permissions_are_never_silently_repaired(tmp_path):
    root = tmp_path / "private"
    ensure_private_directory(root)
    if sys.platform == "win32":
        # Give Everyone read access to a disposable directory, then prove that
        # the real DACL checker rejects it without changing that ACL.
        subprocess.run(
            ["icacls", str(root), "/grant", "*S-1-1-0:(R)"],
            check=True,
            capture_output=True,
        )
    else:
        root.chmod(0o755)
    with pytest.raises(PermissionError):
        ensure_private_directory(root)
    with pytest.raises(PermissionError):
        check_private_directory(root)
    if sys.platform != "win32":
        assert stat.S_IMODE(root.stat().st_mode) == 0o755


def test_task_default_uses_explicit_platform_state_root(tmp_path, monkeypatch):
    from openjarvis.tasks.task_workspace import TaskWorkspace

    root = tmp_path / "state"
    monkeypatch.setenv("OPENJARVIS_HOME", str(root))
    profile = TaskWorkspace("state-test").browser_profile_path()
    assert profile.parent.parent == root / "TaskWorkspaces"
    analysis = TaskWorkspace("state-test").ensure_agent_analysis_dir()
    check_private_directory(analysis)
    assert analysis.parent.parent.parent == root / "TaskWorkspaces"
