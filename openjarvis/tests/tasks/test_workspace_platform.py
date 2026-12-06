"""Unsupported project-file platforms fail before touching data or imports."""

from __future__ import annotations

import pytest

from openjarvis.tasks import dev_capability, workspace_bridge
from openjarvis.tasks.dev_capability import CapabilityError
from openjarvis.tasks.workspace_snapshot import snapshot_files


def test_windows_snapshot_aliases_are_rejected_before_native_read(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from openjarvis.tasks import workspace_snapshot

    monkeypatch.setattr(workspace_snapshot, "sys", SimpleNamespace(platform="win32"))
    with pytest.raises(CapabilityError, match="INVALID_SNAPSHOT"):
        snapshot_files(str(tmp_path), ["source.py", "SOURCE.py"])


@pytest.mark.parametrize("filesystem", ["ReFS", "FAT32"])
def test_windows_journal_refuses_unsupported_file_identity_scope(filesystem):
    from types import SimpleNamespace

    from openjarvis.tasks.windows_workspace_io import _require_ntfs

    def volume(
        anchor, volume_name, volume_size, serial, maximum, flags, output, length
    ):
        output.value = filesystem
        return True

    api = SimpleNamespace(
        kernel=SimpleNamespace(GetVolumeInformationW=volume),
        _require=lambda result: None,
    )
    with pytest.raises(CapabilityError, match="WORKSPACE_FILESYSTEM_UNSUPPORTED"):
        _require_ntfs(api, "C:\\")


@pytest.mark.parametrize(
    "operation", ["canonical", "snapshot", "artifact", "replace", "verify", "lock"]
)
def test_unsupported_workspace_operations_deny_before_filesystem_access(
    tmp_path,
    monkeypatch,
    operation,
):
    monkeypatch.setattr(dev_capability, "workspace_io_supported", lambda: False)
    root = tmp_path / "untouched"
    with pytest.raises(CapabilityError) as denied:
        if operation == "canonical":
            dev_capability.canonical_workspace(str(root))
        elif operation == "snapshot":
            snapshot_files(str(root), ["source.py"])
        elif operation == "artifact":
            dev_capability._read_regular_file_nofollow(str(root), "source.py", 100)
        elif operation == "replace":
            workspace_bridge._atomic_replace(str(root), "source.py", b"old", b"new")
        elif operation == "verify":
            workspace_bridge._verify_current(str(root), "source.py", b"old")
        else:
            with workspace_bridge._exclusive_patch_import(str(root / "db"), "a" * 32):
                pytest.fail("unsupported platform acquired a project patch lock")
    assert denied.value.code == "WORKSPACE_PLATFORM_UNSUPPORTED"
    assert not root.exists()
