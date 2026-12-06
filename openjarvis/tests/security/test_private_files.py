from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys

import pytest

from openjarvis.security.private_files import (
    check_private_directory,
    check_private_file,
    delete_private_file,
    ensure_private_directory,
    private_directory_identity,
    read_private_bytes,
    write_private_bytes,
)


def test_registered_ancestor_identity_is_checked_inside_delete_traversal(tmp_path):
    root = tmp_path / "registered"
    ensure_private_directory(root)
    identity = private_directory_identity(root)
    assert len(identity) == 2 and all(type(value) is int for value in identity)
    original = b"same bytes cannot authorize an unrelated replacement directory"
    write_private_bytes(root / "file.bin", original)
    saved = root.with_name("registered-saved")
    root.rename(saved)
    ensure_private_directory(root)
    write_private_bytes(root / "file.bin", original)
    with pytest.raises(PermissionError, match="ancestor identity"):
        delete_private_file(
            root / "file.bin",
            expected_sha256=hashlib.sha256(original).hexdigest(),
            max_bytes=1024,
            expected_ancestor=(root, identity),
        )
    assert (root / "file.bin").read_bytes() == original
    assert (saved / "file.bin").read_bytes() == original


def test_registered_ancestor_allows_only_its_exact_descendant(tmp_path):
    root = tmp_path / "registered"
    ensure_private_directory(root)
    ensure_private_directory(root / "nested")
    target = root / "nested" / "file.bin"
    write_private_bytes(target, b"private")
    assert delete_private_file(
        target,
        expected_sha256=hashlib.sha256(b"private").hexdigest(),
        max_bytes=100,
        expected_ancestor=(root, private_directory_identity(root)),
    )
    other = tmp_path / "other"
    ensure_private_directory(other)
    write_private_bytes(other / "file.bin", b"private")
    with pytest.raises(ValueError, match="ancestor binding"):
        delete_private_file(
            other / "file.bin",
            expected_sha256=hashlib.sha256(b"private").hexdigest(),
            max_bytes=100,
            expected_ancestor=(root, private_directory_identity(root)),
        )
    assert (other / "file.bin").exists()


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


def test_private_cleanup_requires_exact_bounded_content(tmp_path):
    root = tmp_path / "private"
    ensure_private_directory(root)
    target = root / "cleanup.bin"
    data = b"delete only these recorded bytes"
    write_private_bytes(target, data)
    digest = hashlib.sha256(data).hexdigest()
    with pytest.raises(PermissionError):
        delete_private_file(target, expected_sha256="0" * 64, max_bytes=100)
    with pytest.raises(PermissionError):
        delete_private_file(target, expected_sha256=digest, max_bytes=3)
    assert target.read_bytes() == data
    assert delete_private_file(target, expected_sha256=digest, max_bytes=100)
    assert not target.exists()
    assert not delete_private_file(target, expected_sha256=digest, max_bytes=100)


def test_private_cleanup_preserves_hardlinks(tmp_path):
    root = tmp_path / "private"
    ensure_private_directory(root)
    target = root / "cleanup.bin"
    write_private_bytes(target, b"preserve both links")
    alias = root / "alias.bin"
    os.link(target, alias)
    with pytest.raises(PermissionError):
        delete_private_file(
            target,
            expected_sha256=hashlib.sha256(b"preserve both links").hexdigest(),
            max_bytes=100,
        )
    assert target.read_bytes() == alias.read_bytes() == b"preserve both links"


def test_failed_private_flush_removes_only_new_partial_file(tmp_path, monkeypatch):
    from openjarvis.security import private_files

    root = tmp_path / "private"
    ensure_private_directory(root)
    target = root / "incomplete.bin"
    if sys.platform == "win32":
        api = private_files._Windows()
        kernel = api.kernel

        class FailedFlush:
            def __getattr__(self, name):
                return getattr(kernel, name)

            def FlushFileBuffers(self, handle):
                raise OSError("injected flush failure")

        api.kernel = FailedFlush()
        monkeypatch.setattr(private_files, "_Windows", lambda: api)
    else:

        def failed_flush(fd):
            raise OSError("injected flush failure")

        monkeypatch.setattr(private_files.os, "fsync", failed_flush)
    with pytest.raises(OSError, match="injected flush failure"):
        write_private_bytes(target, b"not durable")
    assert not target.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX descriptor/name race")
def test_private_failed_write_preserves_replacement_at_same_name(tmp_path, monkeypatch):
    from openjarvis.security import private_files

    root = tmp_path / "private"
    ensure_private_directory(root)
    target = root / "incomplete.bin"
    replacement = root / "replacement.bin"
    write_private_bytes(replacement, b"another file")

    def replace_then_fail(fd):
        os.replace(replacement, target)
        raise OSError("injected name replacement")

    monkeypatch.setattr(private_files.os, "fsync", replace_then_fail)
    with pytest.raises(OSError, match="injected name replacement"):
        write_private_bytes(target, b"not durable")
    assert target.read_bytes() == b"another file"


@pytest.mark.skipif(sys.platform != "win32", reason="actual Windows sharing rejection")
def test_windows_private_cleanup_retries_after_read_handle_is_released(tmp_path):
    from openjarvis.security.private_files import _Windows

    root = tmp_path / "private"
    ensure_private_directory(root)
    target = root / "cleanup.bin"
    data = b"held by a reader"
    write_private_bytes(target, data)
    digest = hashlib.sha256(data).hexdigest()
    api = _Windows()
    handle = api.open(target, directory=False)
    try:
        with pytest.raises(OSError):
            delete_private_file(target, expected_sha256=digest, max_bytes=100)
        assert target.is_file()
    finally:
        api.kernel.CloseHandle(handle)
    assert delete_private_file(target, expected_sha256=digest, max_bytes=100)


@pytest.mark.skipif(sys.platform != "win32", reason="actual NTFS stream inventory")
def test_windows_private_cleanup_preserves_alternate_streams(tmp_path):
    root = tmp_path / "private"
    ensure_private_directory(root)
    target = root / "cleanup.bin"
    write_private_bytes(target, b"recorded")
    with open(str(target) + ":notes", "wb") as stream:
        stream.write(b"unaccounted data")
    with pytest.raises(PermissionError, match="alternate data streams"):
        delete_private_file(
            target,
            expected_sha256=hashlib.sha256(b"recorded").hexdigest(),
            max_bytes=100,
        )
    assert target.read_bytes() == b"recorded"
    with open(str(target) + ":notes", "rb") as stream:
        assert stream.read() == b"unaccounted data"
