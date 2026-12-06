"""Native acceptance for parent-relative creation during junction conversion.

These tests touch only pytest-owned temporary directories. They deliberately
use the raw filesystem control to simulate the boundary race; no shell, driver,
elevation, live application, or interactive desktop is involved. Linux skips
are not evidence of Windows acceptance.
"""

from __future__ import annotations

import ctypes
import struct
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from openjarvis.security.private_files import _Windows, ensure_private_directory

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="actual Windows handle and reparse semantics"
)

_MOUNT_POINT_TAG = 0xA0000003
_SET_REPARSE_POINT = 0x000900A4
_DELETE_REPARSE_POINT = 0x000900AC


def _control(api: _Windows, handle, code: int, data: bytes) -> None:
    function = api.kernel.DeviceIoControl
    function.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    function.restype = ctypes.c_int
    buffer, received = ctypes.create_string_buffer(data), ctypes.c_uint32()
    api._require(
        function(handle, code, buffer, len(data), None, 0, ctypes.byref(received), None)
    )


@contextmanager
def _junction(api: _Windows, source: Path, destination: Path):
    """Convert one owned empty directory, then undo the tag by the same handle."""
    # FILE_WRITE_ATTRIBUTES intentionally tests the metadata-only open that
    # does not participate in ordinary read/write/delete sharing checks.
    handle = api.kernel.CreateFileW(
        str(source), 0x100, 7, None, 3, 0x00200000 | 0x02000000, None
    )
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    converted = False
    try:
        substitute = ("\\??\\" + str(destination)).encode("utf-16-le")
        printable = str(destination).encode("utf-16-le")
        names = substitute + b"\0\0" + printable + b"\0\0"
        mount = struct.pack(
            "<HHHH", 0, len(substitute), len(substitute) + 2, len(printable)
        )
        payload = struct.pack("<IHH", _MOUNT_POINT_TAG, len(mount) + len(names), 0)
        _control(api, handle, _SET_REPARSE_POINT, payload + mount + names)
        converted = True
        yield
    finally:
        try:
            if converted:
                _control(
                    api,
                    handle,
                    _DELETE_REPARSE_POINT,
                    struct.pack("<IHH", _MOUNT_POINT_TAG, 0, 0),
                )
        finally:
            api.kernel.CloseHandle(handle)


def _create_empty(api: _Windows, parent, name: str, *, directory: bool):
    with api.creation_attributes(directory=directory) as attributes:
        return api.open_relative(
            parent,
            name,
            directory=directory,
            write=not directory,
            attributes=attributes,
            disposition=2,
        )


@pytest.mark.parametrize("directory", [False, True], ids=["file", "directory"])
@pytest.mark.parametrize(
    "parent_share", [1, 3], ids=["read-sharing", "journal-sharing"]
)
def test_converting_held_empty_parent_never_redirects_relative_creation(
    tmp_path, directory, parent_share, record_property
):
    api = _Windows()
    parent, outside, control = (
        tmp_path / name for name in ("parent", "outside", "control")
    )
    for path in (parent, outside, control):
        ensure_private_directory(path)

    # A failed raw fixture operation must not masquerade as a safe boundary.
    # Junctions do not require the symbolic-link creation privilege.
    with _junction(api, control, outside):
        assert control.is_dir()

    name = "child" if directory else "child.bin"
    with api.parents(parent / name, share=parent_share) as held:
        initial = api.info(held, directory=True)
        # The identical relative CREATE must work before conversion; an adapter
        # which merely rejects every create cannot pass the race assertion.
        probe = _create_empty(api, held, "probe", directory=directory)
        api.kernel.CloseHandle(probe)
        if directory:
            (parent / "probe").rmdir()
        else:
            (parent / "probe").unlink()

        created = None
        conversion_started = False
        try:
            try:
                with _junction(api, parent, outside):
                    conversion_started = True
                    record_property("held_parent_conversion", "performed")
                    try:
                        created = _create_empty(api, held, name, directory=directory)
                    except OSError:
                        # DONT_REPARSE, invalid root state, or filesystem refusal
                        # are all safe completed refusals. There is no retry.
                        pass
                    assert not (outside / name).exists()
            except OSError as exc:
                if conversion_started or getattr(exc, "winerror", None) not in {5, 32}:
                    raise
                # A filesystem may forbid the conversion while the directory
                # is held; that is a stronger boundary, not a skipped test.
                record_property("held_parent_conversion", "denied_by_filesystem")

            # The tag is now removed through its original mutation handle.
            # If relative creation succeeded, it must belong to the original
            # directory object, never the junction destination.
            assert not (outside / name).exists()
            current = api.info(held, directory=True)
            assert (current.volume, current.index_high, current.index_low) == (
                initial.volume,
                initial.index_high,
                initial.index_low,
            )
            if created is not None:
                assert (parent / name).exists()
                actual = api.info(created, directory=directory)
                reopened = api.open_relative(held, name, directory=directory, share=7)
                try:
                    expected = api.info(reopened, directory=directory)
                    assert (actual.volume, actual.index_high, actual.index_low) == (
                        expected.volume,
                        expected.index_high,
                        expected.index_low,
                    )
                finally:
                    api.kernel.CloseHandle(reopened)
            else:
                assert not (parent / name).exists()

            after = _create_empty(api, held, "after", directory=directory)
            api.kernel.CloseHandle(after)
        finally:
            if created is not None:
                api.kernel.CloseHandle(created)


def test_relative_parent_chain_holds_each_ancestor_against_name_replacement(tmp_path):
    api = _Windows()
    parent = tmp_path / "workspace"
    child = parent / "nested"
    ensure_private_directory(child, parents=True)
    with api.parents(child / "file.bin", share=3) as held:
        for path in (parent, child):
            with pytest.raises(OSError):
                path.rename(path.with_name(path.name + "-moved"))
        handle = _create_empty(api, held, "file.bin", directory=False)
        try:
            assert (child / "file.bin").is_file()
        finally:
            api.kernel.CloseHandle(handle)
    parent.rename(tmp_path / "released")
    assert (tmp_path / "released" / "nested" / "file.bin").is_file()
