"""Windows handle-based reads and interprocess workspace serialization.

Project files need not have a private evidence-file DACL. Their existing ACLs
are respected; paths must be on a fixed local ACL-capable volume, with every
ancestor pinned and every reparse point/hardlinked file rejected. This module
uses a documented two-rename journal protocol instead of path-based overwrite.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import re
import sys
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

from openjarvis.security.private_files import (
    _IoStatus,
    _path,
    _Windows,
    ensure_private_directory,
    write_private_bytes,
)
from openjarvis.tasks.dev_capability import CapabilityError, _check_relative


class _Overlapped(ctypes.Structure):
    _fields_ = [
        ("internal", ctypes.c_void_p),
        ("internal_high", ctypes.c_void_p),
        ("offset", ctypes.c_uint32),
        ("offset_high", ctypes.c_uint32),
        ("event", ctypes.c_void_p),
    ]


def _api() -> _Windows:
    if sys.platform != "win32":
        raise CapabilityError(
            "WORKSPACE_PLATFORM_UNSUPPORTED", "Windows workspace I/O requires Windows"
        )
    return _Windows()


def _denial(error: OSError) -> CapabilityError:
    code = "NOT_FOUND" if getattr(error, "winerror", None) in {2, 3} else "PATH_DENIED"
    return CapabilityError(
        code, "workspace path cannot be opened through the guarded Windows boundary"
    )


def _require_ntfs(api: _Windows, anchor: str) -> None:
    filesystem = ctypes.create_unicode_buffer(32)
    api._require(
        api.kernel.GetVolumeInformationW(
            anchor,
            None,
            0,
            None,
            None,
            None,
            filesystem,
            len(filesystem),
        )
    )
    if filesystem.value.upper() != "NTFS":
        # The 64-bit BY_HANDLE_FILE_INFORMATION index is not guaranteed unique
        # on ReFS. Do not claim cross-filesystem journal identity safety.
        raise CapabilityError(
            "WORKSPACE_FILESYSTEM_UNSUPPORTED",
            "guarded Windows workspaces currently require local NTFS",
        )


def canonical_workspace(value: str) -> str:
    """Canonicalize only after opening and validating the complete ancestor chain."""
    try:
        root = _path(Path(value).expanduser())
        api = _api()
        _require_ntfs(api, root.anchor)
        function = api.kernel.GetFinalPathNameByHandleW
        function.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        function.restype = ctypes.c_uint32
        with api.parents(root):
            handle = api.open(root, directory=True)
            try:
                buffer = ctypes.create_unicode_buffer(32768)
                length = function(handle, buffer, len(buffer), 0)
                if not length or length >= len(buffer):
                    raise PermissionError(
                        "canonical Windows directory identity is unavailable"
                    )
                canonical = buffer.value
                if canonical.startswith("\\\\?\\"):
                    canonical = canonical[4:]
                return str(_path(Path(canonical)))
            finally:
                api.kernel.CloseHandle(handle)
    except OSError as exc:
        raise _denial(exc) from exc


def _read_handle(api: _Windows, handle, max_bytes: int, limit_code: str) -> bytes:
    before = api.info(handle, directory=False)
    if (before.size_high << 32 | before.size_low) > max_bytes:
        raise CapabilityError(
            limit_code, "workspace file exceeds the approved read limit"
        )
    chunks: list[bytes] = []
    remaining = max_bytes + 1
    while remaining:
        size = min(remaining, 65536)
        buffer, received = ctypes.create_string_buffer(size), ctypes.c_uint32()
        api._require(
            api.kernel.ReadFile(handle, buffer, size, ctypes.byref(received), None)
        )
        if not received.value:
            break
        chunks.append(buffer.raw[: received.value])
        remaining -= received.value
    after = api.info(handle, directory=False)
    fields = (
        "volume",
        "index_low",
        "index_high",
        "size_low",
        "size_high",
        "write_low",
        "write_high",
        "creation_low",
        "creation_high",
        "links",
    )
    if any(getattr(before, field) != getattr(after, field) for field in fields):
        raise CapabilityError(
            "SNAPSHOT_CHANGED", "workspace file changed during its handle read"
        )
    data = b"".join(chunks)
    if len(data) > max_bytes:
        raise CapabilityError(
            limit_code, "workspace file exceeds the approved read limit"
        )
    if len(data) != (before.size_high << 32 | before.size_low):
        raise CapabilityError(
            "SNAPSHOT_CHANGED", "workspace file changed during its handle read"
        )
    return data


def read_file(
    root: str, relative: str, max_bytes: int, *, limit_code="QUOTA_FILE_SIZE"
) -> bytes:
    if not isinstance(max_bytes, int) or not 0 <= max_bytes <= 4 * 1024 * 1024:
        raise CapabilityError("QUOTA_FILE_SIZE", "workspace read limit is invalid")
    parts = _check_relative(relative)
    root = canonical_workspace(root)
    try:
        target = _path(Path(root).joinpath(*parts))
        api = _api()
        # Each component opens relative to its held parent with mandatory
        # DONT_REPARSE. Participating directory handles deny deletion sharing.
        with api.parents(target):
            handle = api.open(target, directory=False)
            try:
                return _read_handle(api, handle, max_bytes, limit_code)
            finally:
                api.kernel.CloseHandle(handle)
    except OSError as exc:
        raise _denial(exc) from exc


@contextmanager
def exclusive_lock(path: str, *, parents_share=1):
    """Lock one private regular lockfile across processes and threads."""
    try:
        target = _path(Path(path))
        api = _api()
        for name, arguments in (
            (
                "LockFileEx",
                [
                    ctypes.c_void_p,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_void_p,
                ],
            ),
            (
                "UnlockFileEx",
                [
                    ctypes.c_void_p,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_void_p,
                ],
            ),
        ):
            function = getattr(api.kernel, name)
            function.argtypes, function.restype = arguments, ctypes.c_int
        with (
            api.parents(target, share=parents_share) as parent,
            api.creation_attributes(directory=False) as attributes,
        ):
            # OPEN_ALWAYS never truncates an existing lock. Allow other callers
            # to open it while LockFileEx serializes entry; never share deletion.
            handle = api.open_relative(
                parent,
                target.name,
                access=0xC0020080,
                share=3,
                attributes=attributes,
                disposition=3,
            )
            acquired = False
            overlapped = _Overlapped()
            try:
                info = api.info(handle, directory=False)
                api.check_acl(handle)
                if info.size_high or info.size_low > 1:
                    raise PermissionError(
                        "workspace lock is not an empty private lockfile"
                    )
                api._require(
                    api.kernel.LockFileEx(handle, 2, 0, 1, 0, ctypes.byref(overlapped))
                )
                acquired = True
                yield
            finally:
                try:
                    if acquired:
                        api._require(
                            api.kernel.UnlockFileEx(
                                handle, 0, 1, 0, ctypes.byref(overlapped)
                            )
                        )
                finally:
                    api.kernel.CloseHandle(handle)
    except OSError as exc:
        raise _denial(exc) from exc


_MAX_BYTES = 4 * 1024 * 1024
_MAX_JOURNAL = 256 * 1024


class _RenameInfo(ctypes.Structure):
    _fields_ = [
        ("replace", ctypes.c_ubyte),
        ("parent", ctypes.c_void_p),
        ("length", ctypes.c_uint32),
        ("name", ctypes.c_uint16 * 1),
    ]


class _BasicInfo(ctypes.Structure):
    _fields_ = [
        ("creation", ctypes.c_int64),
        ("access", ctypes.c_int64),
        ("write", ctypes.c_int64),
        ("change", ctypes.c_int64),
        ("attributes", ctypes.c_uint32),
    ]


def _checkpoint(name: str) -> None:
    """A deterministic crash/interference boundary for native acceptance tests."""


def _identity(info) -> list[int]:
    return [info.volume, info.index_high, info.index_low]


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _Journal:
    """One pinned, serialized per-file journal; never overwrites a name.

    All target/stage/backup handles request DELETE but share only reads. Opening
    fails when a writer is already active. Both renames use held file and parent
    handles, with ReplaceIfExists=False. The immutable journal predates either
    rename and is retained until the supervisor's database commits or recovery
    restores the original object. A crash is inferred from IDs, never a guessed
    mutable phase field.
    """

    def __init__(
        self, root: str, relative: str, patch_id: str, before: bytes, after: bytes
    ):
        if not re.fullmatch(r"[0-9a-f]{32}", patch_id or ""):
            raise CapabilityError(
                "PATCH_INVALID", "native import needs a persisted patch identity"
            )
        if (
            not isinstance(before, bytes)
            or not isinstance(after, bytes)
            or max(len(before), len(after)) > _MAX_BYTES
        ):
            raise CapabilityError(
                "PATCH_LIMIT", "patch bytes exceed the bounded import limit"
            )
        self.root = canonical_workspace(root)
        self.relative = "/".join(_check_relative(relative))
        self.target = _path(Path(self.root).joinpath(*self.relative.split("/")))
        self.directory = self.target.parent / (
            ".thozha-journal-" + _hash(self.target.name.casefold().encode())[:32]
        )
        self.before, self.after, self.patch_id = before, after, patch_id
        self.api = _api()
        self.stack = ExitStack()
        self.record = None
        self.record_handle = None
        p, u = ctypes.c_void_p, ctypes.c_uint32
        for name, arguments, result in (
            ("SetFileInformationByHandle", [p, ctypes.c_int, p, u], ctypes.c_int),
            ("GetFileInformationByHandleEx", [p, ctypes.c_int, p, u], ctypes.c_int),
            ("SetFilePointerEx", [p, ctypes.c_int64, p, u], ctypes.c_int),
        ):
            fn = getattr(self.api.kernel, name)
            fn.argtypes, fn.restype = arguments, result
        self.api.security.SetSecurityInfo.argtypes = [p, u, u, p, p, p, p]
        self.api.security.SetSecurityInfo.restype = u

    def __enter__(self):
        try:
            ensure_private_directory(self.directory)
            self.parent = self.stack.enter_context(
                self.api.parents(self.target, share=3)
            )
            self.journal_parent = self.stack.enter_context(
                self.api.parents(self.directory / "lock", share=3)
            )
            self.api.check_acl(self.journal_parent)
            self.stack.enter_context(
                exclusive_lock(str(self.directory / "lock"), parents_share=3)
            )
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *exc):
        return self.stack.__exit__(*exc)

    def open(self, path: Path, *, create=False, write=False, inspect=False):
        access = 0x80020080 | (0 if inspect else 0x00010000)
        if write:
            access |= 0x40040100  # GENERIC_WRITE, WRITE_DAC, WRITE_ATTRIBUTES
        path = _path(path)
        if path.parent == self.target.parent:
            parent = self.parent
        elif path.parent == self.directory:
            parent = self.journal_parent
        else:
            raise CapabilityError(
                "PATCH_INVALID", "native journal path escaped its bound parents"
            )
        try:
            with self.api.creation_attributes(directory=False) as attributes:
                handle = self.api.open_relative(
                    parent,
                    path.name,
                    access=access,
                    share=7 if inspect else 1,
                    attributes=attributes if create else None,
                    disposition=2 if create else 1,
                )
        except OSError as exc:
            if not create and getattr(exc, "winerror", None) in {2, 3}:
                return None
            raise
        self.stack.callback(self.api.kernel.CloseHandle, handle)
        self.api.info(handle, directory=False)
        return handle

    def read(self, handle, maximum=_MAX_BYTES) -> bytes:
        self.api._require(self.api.kernel.SetFilePointerEx(handle, 0, None, 0))
        return _read_handle(self.api, handle, maximum, "PATCH_LIMIT")

    def write(self, handle, data: bytes) -> None:
        position = 0
        while position < len(data):
            chunk = data[position : position + 65536]
            buffer, written = ctypes.create_string_buffer(chunk), ctypes.c_uint32()
            self.api._require(
                self.api.kernel.WriteFile(
                    handle, buffer, len(chunk), ctypes.byref(written), None
                )
            )
            if not written.value:
                raise OSError("journal write made no progress")
            position += written.value
        self.api._require(self.api.kernel.FlushFileBuffers(handle))

    @staticmethod
    def acl_bytes(pointer) -> bytes:
        if not pointer:
            return b""
        header = ctypes.string_at(pointer, 8)
        length = int.from_bytes(header[2:4], "little")
        if not 8 <= length <= 65535:
            raise PermissionError("unsupported file security descriptor")
        return ctypes.string_at(pointer, length)

    def security(self, handle) -> dict:
        owner, dacl, label, descriptor = (ctypes.c_void_p() for _ in range(4))
        error = self.api.security.GetSecurityInfo(
            handle,
            1,
            0x15,
            ctypes.byref(owner),
            None,
            ctypes.byref(dacl),
            ctypes.byref(label),
            ctypes.byref(descriptor),
        )
        if error:
            raise ctypes.WinError(error)
        try:
            control, revision = ctypes.c_uint16(), ctypes.c_uint32()
            self.api._require(
                self.api.security.GetSecurityDescriptorControl(
                    descriptor, ctypes.byref(control), ctypes.byref(revision)
                )
            )
            identity = self.api._sid_text(owner)
            if identity != self.api.sid or not dacl:
                raise PermissionError(
                    "journaled import requires a current-owner file "
                    "with an explicit DACL"
                )
            return {
                "owner": identity,
                "dacl": base64.b64encode(self.acl_bytes(dacl)).decode(),
                "protected": bool(control.value & 0x1000),
                "label": base64.b64encode(self.acl_bytes(label)).decode(),
            }
        finally:
            self.api.kernel.LocalFree(descriptor)

    def copy_security(self, handle, expected: dict) -> None:
        acl = ctypes.create_string_buffer(
            base64.b64decode(expected["dacl"], validate=True)
        )
        flags = 4 | (0x80000000 if expected["protected"] else 0x20000000)
        error = self.api.security.SetSecurityInfo(
            handle, 1, flags, None, None, acl, None
        )
        if error:
            raise ctypes.WinError(error)
        if self.security(handle) != expected:
            raise CapabilityError(
                "PATCH_ACL_UNSUPPORTED",
                "the exact original access policy could not be preserved",
            )

    def ordinary_file(self, handle):
        info = self.api.info(handle, directory=False)
        if info.attributes & ~(0x20 | 0x80 | 0x2000):
            raise CapabilityError(
                "PATCH_METADATA_UNSUPPORTED",
                "special file attributes are outside journaled import",
            )
        # FileStreamInfo is queried through the same handle. Never discard an
        # alternate data stream while replacing the default stream.
        buffer = ctypes.create_string_buffer(65536)
        self.api._require(
            self.api.kernel.GetFileInformationByHandleEx(handle, 7, buffer, len(buffer))
        )
        offset = 0
        while True:
            next_offset = int.from_bytes(buffer.raw[offset : offset + 4], "little")
            length = int.from_bytes(buffer.raw[offset + 4 : offset + 8], "little")
            if length > 512 or offset + 24 + length > len(buffer):
                raise CapabilityError(
                    "PATCH_METADATA_UNSUPPORTED", "file stream inventory is invalid"
                )
            name = buffer.raw[offset + 24 : offset + 24 + length].decode("utf-16-le")
            if name != "::$DATA":
                raise CapabilityError(
                    "PATCH_METADATA_UNSUPPORTED",
                    "alternate data streams are preserved by refusing this import",
                )
            if not next_offset:
                break
            if next_offset < 24 or offset + next_offset >= len(buffer):
                raise CapabilityError(
                    "PATCH_METADATA_UNSUPPORTED",
                    "file stream inventory exceeds its bound",
                )
            offset += next_offset
        return info

    def rename(self, handle, parent, name: str) -> None:
        if not name or "/" in name or "\\" in name or ":" in name:
            raise CapabilityError(
                "PATCH_INVALID", "rename target must be one literal basename"
            )
        encoded = name.encode("utf-16-le")
        # Resolve the name relative to the held parent handle. The Win32
        # SetFileInformationByHandle wrapper rejects a non-null RootDirectory;
        # the native call is required to preserve this race-free boundary.
        buffer = ctypes.create_string_buffer(_RenameInfo.name.offset + len(encoded))
        info = _RenameInfo.from_buffer(buffer)
        info.replace, info.parent, info.length = 0, parent, len(encoded)
        ctypes.memmove(
            ctypes.addressof(buffer) + _RenameInfo.name.offset, encoded, len(encoded)
        )
        io_status = _IoStatus()
        status = self.api.native.NtSetInformationFile(
            handle,
            ctypes.byref(io_status),
            buffer,
            len(buffer),
            10,  # FileRenameInformation
        )
        if status != 0:
            error = self.api.native.RtlNtStatusToDosError(status)
            raise ctypes.WinError(error)

    def delete(self, handle) -> None:
        self.api.info(handle, directory=False)
        disposition = ctypes.c_ubyte(1)
        self.api._require(
            self.api.kernel.SetFileInformationByHandle(
                handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition)
            )
        )

    def base(self) -> dict:
        return {
            "version": 1,
            "patch_id": self.patch_id,
            "root": self.root.casefold(),
            "relative": self.relative.casefold(),
            "parent_id": _identity(self.api.info(self.parent, directory=True)),
            "before_sha256": _hash(self.before),
            "after_sha256": _hash(self.after),
            "before_size": len(self.before),
            "after_size": len(self.after),
        }

    def load(self) -> bool:
        self.record_handle = self.open(self.directory / "pending.json")
        if self.record_handle is None:
            return False
        self.api.check_acl(self.record_handle)
        try:
            self.record = json.loads(self.read(self.record_handle, _MAX_JOURNAL))
            if not isinstance(self.record, dict) or any(
                self.record.get(key) != value for key, value in self.base().items()
            ):
                raise ValueError("journal context mismatch")
            for key in ("before_id", "after_id"):
                value = self.record[key]
                if (
                    not isinstance(value, list)
                    or len(value) != 3
                    or any(
                        type(x) is not int or not 0 <= x <= 0xFFFFFFFF for x in value
                    )
                ):
                    raise ValueError("invalid file identity")
            for key in ("stage", "backup"):
                if not re.fullmatch(key + r"-[0-9a-f]{32}\.bin", self.record[key]):
                    raise ValueError("invalid journal basename")
            if self.record["stage"] == self.record["backup"]:
                raise ValueError("overlapping journal names")
            if self.record["security"]["owner"] != self.api.sid:
                raise ValueError("journal owner mismatch")
        except (KeyError, TypeError, ValueError, UnicodeError) as exc:
            raise CapabilityError(
                "PATCH_RECOVERY_CONFLICT",
                "native import journal does not match this operation",
            ) from exc
        return True

    def verify(self, handle, kind: str, *, security=False) -> None:
        if (
            handle is None
            or _identity(self.api.info(handle, directory=False))
            != self.record[f"{kind}_id"]
        ):
            raise CapabilityError(
                "PATCH_RECOVERY_CONFLICT", "journaled file identity changed"
            )
        try:
            self.ordinary_file(handle)
        except CapabilityError as exc:
            raise CapabilityError(
                "PATCH_RECOVERY_CONFLICT",
                "journaled file metadata or alternate streams changed",
            ) from exc
        data = self.read(handle)
        if (
            len(data) != self.record[f"{kind}_size"]
            or _hash(data) != self.record[f"{kind}_sha256"]
        ):
            raise CapabilityError(
                "PATCH_RECOVERY_CONFLICT", "journaled file bytes changed"
            )
        if security and self.security(handle) != self.record["security"]:
            raise CapabilityError(
                "PATCH_RECOVERY_CONFLICT", "journaled original access policy changed"
            )

    def check_backup_security(self, handle) -> None:
        """Keep the recovery object private while it resides in the journal."""
        self.api.check_acl(handle)

    def inspect_recovery(self):
        target = self.open(self.target, write=True)
        backup = self.open(self.directory / self.record["backup"], write=True)
        stage = self.open(self.directory / self.record["stage"])
        if backup is not None:
            self.verify(backup, "before")
            self.check_backup_security(backup)
        if stage is not None:
            self.verify(stage, "after")
        if target is None:
            kind = "missing"
        elif (
            _identity(self.api.info(target, directory=False))
            == self.record["before_id"]
        ):
            self.verify(target, "before")
            if self.security(target) == self.record["security"]:
                kind = "before"
            else:
                self.api.check_acl(target)
                kind = "before_hardened"
        elif (
            _identity(self.api.info(target, directory=False)) == self.record["after_id"]
        ):
            self.verify(target, "after")
            kind = "after"
        else:
            raise CapabilityError(
                "PATCH_RECOVERY_CONFLICT",
                "a concurrent target is preserved for owner review",
            )
        if kind not in {"before", "before_hardened"} and backup is None:
            raise CapabilityError(
                "PATCH_RECOVERY_CONFLICT", "original recovery object is unavailable"
            )
        if kind == "after" and stage is not None:
            raise CapabilityError(
                "PATCH_RECOVERY_CONFLICT",
                "both staged and installed objects are present",
            )
        return kind, target, backup, stage


def _native_call(operation):
    try:
        return operation()
    except OSError as exc:
        raise CapabilityError(
            "PATCH_PATH_DENIED",
            "native file operation was refused; recovery objects are retained",
        ) from exc


def replace_file(
    root: str, relative: str, expected_old: bytes, new: bytes, *, patch_id: str
) -> None:
    """Journaled two-rename import; the target name is briefly absent.

    A preflight rename uses an empty disposable object while all guarded
    directories are held. Unsupported handle-relative/sharing semantics fail
    before moving the user's file. No path-based or overwrite fallback exists.
    """

    def perform():
        with _Journal(root, relative, patch_id, expected_old, new) as journal:
            if journal.load():
                raise CapabilityError(
                    "PATCH_RECOVERY_PENDING",
                    "an earlier native operation needs recovery",
                )
            original = journal.open(journal.target, write=True)
            if original is None or journal.read(original) != expected_old:
                raise CapabilityError(
                    "PATCH_STALE", "workspace file changed before import"
                )
            original_info = journal.ordinary_file(original)
            policy = journal.security(original)
            probe = journal.open(
                journal.directory / ("probe-" + uuid.uuid4().hex + ".bin"),
                create=True,
                write=True,
            )
            try:
                journal.rename(
                    probe, journal.parent, ".thozha-probe-" + uuid.uuid4().hex
                )
                journal.rename(
                    probe, journal.journal_parent, "probe-" + uuid.uuid4().hex + ".bin"
                )
            finally:
                journal.delete(probe)
            stage_name, backup_name = (
                "stage-" + uuid.uuid4().hex + ".bin",
                "backup-" + uuid.uuid4().hex + ".bin",
            )
            stage = journal.open(
                journal.directory / stage_name, create=True, write=True
            )
            try:
                journal.write(stage, new)
                if journal.security(stage)["label"] != policy["label"]:
                    raise CapabilityError(
                        "PATCH_ACL_UNSUPPORTED",
                        "the original integrity label requires "
                        "a different native policy",
                    )
                basic = _BasicInfo(
                    creation=(original_info.creation_high << 32)
                    | original_info.creation_low,
                    attributes=original_info.attributes,
                )
                journal.api._require(
                    journal.api.kernel.SetFileInformationByHandle(
                        stage, 0, ctypes.byref(basic), ctypes.sizeof(basic)
                    )
                )
                journal.record = {
                    **journal.base(),
                    "before_id": _identity(original_info),
                    "after_id": _identity(journal.api.info(stage, directory=False)),
                    "stage": stage_name,
                    "backup": backup_name,
                    "security": policy,
                }
                encoded = json.dumps(
                    journal.record, sort_keys=True, separators=(",", ":")
                ).encode()
                if len(encoded) > _MAX_JOURNAL:
                    raise CapabilityError(
                        "PATCH_LIMIT", "native journal exceeds its limit"
                    )
                write_private_bytes(journal.directory / "pending.json", encoded)
            except Exception:
                # The original has not moved. Delete only this held stage;
                # unknown siblings and partial journals are never scavenged.
                journal.delete(stage)
                raise
            journal.verify(original, "before", security=True)
            journal.api.protect_file_acl(original)
            _checkpoint("after_original_acl_hardening")
            _checkpoint("before_original_rename")
            journal.rename(original, journal.journal_parent, backup_name)
            _checkpoint("after_original_rename")
            journal.verify(original, "before")
            journal.check_backup_security(original)
            _checkpoint("before_stage_rename")
            journal.rename(stage, journal.parent, journal.target.name)
            _checkpoint("after_stage_rename")
            journal.copy_security(stage, policy)
            journal.api._require(journal.api.kernel.FlushFileBuffers(stage))
            journal.verify(stage, "after", security=True)
            journal.verify(original, "before")
            journal.check_backup_security(original)
            observed = journal.open(journal.target, inspect=True)
            journal.verify(observed, "after", security=True)

    _native_call(perform)


def recover_file(
    root: str,
    relative: str,
    before: bytes,
    after: bytes,
    *,
    patch_id: str,
    check_only=False,
) -> None:
    """Restore the exact original object or leave all bytes for owner review."""

    def perform():
        with _Journal(root, relative, patch_id, before, after) as journal:
            if not journal.load():
                current = journal.open(journal.target)
                if current is None or journal.read(current) != before:
                    raise CapabilityError(
                        "PATCH_RECOVERY_CONFLICT",
                        "missing native journal cannot authorize replacement",
                    )
                return
            kind, target, backup, stage = journal.inspect_recovery()
            if check_only:
                return
            if kind == "before_hardened":
                journal.copy_security(target, journal.record["security"])
                journal.verify(target, "before", security=True)
                kind = "before"
            if kind == "after":
                _checkpoint("before_rollback_stage_rename")
                journal.rename(target, journal.journal_parent, journal.record["stage"])
                stage = target
                _checkpoint("after_rollback_stage_rename")
            if kind != "before":
                _checkpoint("before_restore_original")
                journal.rename(backup, journal.parent, journal.target.name)
                journal.copy_security(backup, journal.record["security"])
                _checkpoint("after_restore_original")
                journal.verify(backup, "before", security=True)
                observed = journal.open(journal.target, inspect=True)
                journal.verify(observed, "before", security=True)
            if stage is not None:
                journal.verify(stage, "after")
                journal.delete(stage)
            journal.api.check_acl(journal.record_handle)
            journal.delete(journal.record_handle)

    _native_call(perform)


def finalize_file(
    root: str, relative: str, before: bytes, after: bytes, *, patch_id: str
) -> None:
    """Discard only verified recovery objects after the supervisor DB commits.

    Never open or change the live target: the owner may already have edited it
    after the successful import. A changed backup or stage is retained.
    """

    def perform():
        with _Journal(root, relative, patch_id, before, after) as journal:
            if not journal.load():
                return
            backup = journal.open(journal.directory / journal.record["backup"])
            stage = journal.open(journal.directory / journal.record["stage"])
            if backup is not None:
                journal.verify(backup, "before")
                journal.check_backup_security(backup)
            if stage is not None:
                # A completed import cannot still have an uninstalled stage.
                raise CapabilityError(
                    "PATCH_RECOVERY_CONFLICT",
                    "committed import still has a staged object",
                )
            if backup is not None:
                journal.delete(backup)
            journal.api.check_acl(journal.record_handle)
            journal.delete(journal.record_handle)

    _native_call(perform)
