"""Private task files with explicit POSIX or Windows security checks.

Windows descendants are opened relative to held parent handles with mandatory
OBJ_DONT_REPARSE. Directory handles request FILE_TRAVERSE and deny deletion
sharing; metadata-only opens are not treated as rename pins. A protected DACL
must grant access only to the current process user SID. Existing permissions
are checked, never silently repaired. New Windows objects receive their owner
and DACL at creation; chmod is not treated as an NTFS security boundary.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path


def _windows() -> bool:
    return sys.platform == "win32"


def _path(value: Path) -> Path:
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise PermissionError("private storage requires an absolute local path")
    if _windows():
        # Refuse UNC/device namespaces, alternate streams, and Win32 aliases.
        if len(path.drive) != 2 or path.drive[1] != ":" or path.root != "\\":
            raise PermissionError("private Windows storage requires a local drive")
        for part in path.parts[1:]:
            base = part.split(".", 1)[0].upper()
            if (
                ":" in part
                or part.endswith((".", " "))
                or base in {"CON", "PRN", "AUX", "NUL"}
                or base
                in {
                    f"{prefix}{number}"
                    for prefix in ("COM", "LPT")
                    for number in range(1, 10)
                }
            ):
                raise PermissionError("private Windows storage path uses an alias")
    return path


def _check_posix(info: os.stat_result, *, directory: bool) -> None:
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise PermissionError("private storage is not the required regular object")
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise PermissionError("private storage must be owned only by the current user")
    if not directory and info.st_nlink != 1:
        raise PermissionError("private files must not have additional hard links")


@contextmanager
def _posix_parent(path: Path, *, create: bool = False, expected_ancestor=None):
    """Bind each ancestor by descriptor; never resolve an ancestor symlink."""
    handles = []
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        handles.append(os.open(path.anchor, flags))
        current = Path(path.anchor)
        if expected_ancestor and current == expected_ancestor[0]:
            info = os.fstat(handles[-1])
            _check_posix(info, directory=True)
            if (info.st_dev, info.st_ino) != expected_ancestor[1]:
                raise PermissionError("registered private ancestor identity changed")
        for part in path.parts[1:-1]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=handles[-1])
                except FileExistsError:
                    pass
            handles.append(os.open(part, flags, dir_fd=handles[-1]))
            current = current / part
            if expected_ancestor and current == expected_ancestor[0]:
                info = os.fstat(handles[-1])
                _check_posix(info, directory=True)
                if (info.st_dev, info.st_ino) != expected_ancestor[1]:
                    raise PermissionError(
                        "registered private ancestor identity changed"
                    )
        yield handles[-1]
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise PermissionError("private storage refuses symlink ancestors") from exc
        raise
    finally:
        for handle in reversed(handles):
            os.close(handle)


class _FileInfo(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_uint32)
        for name in (
            "attributes",
            "creation_low",
            "creation_high",
            "access_low",
            "access_high",
            "write_low",
            "write_high",
            "volume",
            "size_high",
            "size_low",
            "links",
            "index_high",
            "index_low",
        )
    ]


class _FileIdInfo(ctypes.Structure):
    _fields_ = [("volume", ctypes.c_uint64), ("identifier", ctypes.c_ubyte * 16)]


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint32),
        ("descriptor", ctypes.c_void_p),
        ("inherit", ctypes.c_int),
    ]


class _AclSize(ctypes.Structure):
    _fields_ = [
        ("count", ctypes.c_uint32),
        ("used", ctypes.c_uint32),
        ("free", ctypes.c_uint32),
    ]


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint16),
        ("maximum", ctypes.c_uint16),
        ("buffer", ctypes.c_void_p),
    ]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint32),
        ("root", ctypes.c_void_p),
        ("name", ctypes.c_void_p),
        ("attributes", ctypes.c_uint32),
        ("security", ctypes.c_void_p),
        ("quality", ctypes.c_void_p),
    ]


class _IoStatus(ctypes.Structure):
    _fields_ = [("status", ctypes.c_void_p), ("information", ctypes.c_size_t)]


class _Windows:
    """Small, lazy Win32 binding; importing this module is portable."""

    def __init__(self) -> None:
        if not _windows():
            raise PermissionError(
                "Windows private storage is unavailable on this platform"
            )
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.security = ctypes.WinDLL("advapi32", use_last_error=True)
        self.native = ctypes.WinDLL("ntdll", use_last_error=True)
        p, u, b = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
        bindings = (
            (self.kernel, "CreateFileW", [ctypes.c_wchar_p, u, u, p, u, u, p], p),
            (self.kernel, "CreateDirectoryW", [ctypes.c_wchar_p, p], b),
            (self.kernel, "CloseHandle", [p], b),
            (self.kernel, "GetCurrentProcess", [], p),
            (self.kernel, "GetDriveTypeW", [ctypes.c_wchar_p], u),
            (
                self.kernel,
                "GetVolumeInformationW",
                [ctypes.c_wchar_p, p, u, p, p, p, p, u],
                b,
            ),
            (self.kernel, "GetFileInformationByHandle", [p, p], b),
            (self.kernel, "GetFileInformationByHandleEx", [p, ctypes.c_int, p, u], b),
            (self.kernel, "SetFileInformationByHandle", [p, ctypes.c_int, p, u], b),
            (self.kernel, "GetFileType", [p], u),
            (self.kernel, "GetFinalPathNameByHandleW", [p, ctypes.c_wchar_p, u, u], u),
            (self.kernel, "ReadFile", [p, p, u, p, p], b),
            (self.kernel, "WriteFile", [p, p, u, p, p], b),
            (self.kernel, "FlushFileBuffers", [p], b),
            (self.kernel, "LocalFree", [p], p),
            (self.security, "OpenProcessToken", [p, u, p], b),
            (self.security, "GetTokenInformation", [p, u, p, u, p], b),
            (self.security, "ConvertSidToStringSidW", [p, p], b),
            (
                self.security,
                "ConvertStringSecurityDescriptorToSecurityDescriptorW",
                [ctypes.c_wchar_p, u, p, p],
                b,
            ),
            (self.security, "GetSecurityInfo", [p, u, u, p, p, p, p, p], u),
            (self.security, "SetSecurityInfo", [p, u, u, p, p, p, p], u),
            (self.security, "GetSecurityDescriptorControl", [p, p, p], b),
            (self.security, "GetSecurityDescriptorDacl", [p, p, p, p], b),
            (self.security, "GetAclInformation", [p, p, u, u], b),
            (self.security, "GetAce", [p, u, p], b),
            (
                self.native,
                "NtCreateFile",
                [p, u, p, p, p, u, u, u, u, p, u],
                ctypes.c_int32,
            ),
            (
                self.native,
                "NtSetInformationFile",
                [p, p, p, u, ctypes.c_int],
                ctypes.c_int32,
            ),
            (self.native, "RtlNtStatusToDosError", [ctypes.c_int32], u),
        )
        for library, name, arguments, result in bindings:
            function = getattr(library, name)
            function.argtypes, function.restype = arguments, result
        self.sid = self._user_sid()

    @staticmethod
    def _require(result) -> None:
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())

    def _sid_text(self, sid) -> str:
        text = ctypes.c_void_p()
        self._require(self.security.ConvertSidToStringSidW(sid, ctypes.byref(text)))
        try:
            return ctypes.wstring_at(text)
        finally:
            self.kernel.LocalFree(text)

    def _user_sid(self) -> str:
        token = ctypes.c_void_p()
        self._require(
            self.security.OpenProcessToken(
                self.kernel.GetCurrentProcess(),
                0x0008,
                ctypes.byref(token),
            )
        )
        try:
            size = ctypes.c_uint32()
            self.security.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
            if not size.value:
                raise PermissionError("current Windows user identity is unavailable")
            buffer = ctypes.create_string_buffer(size.value)
            self._require(
                self.security.GetTokenInformation(
                    token,
                    1,
                    buffer,
                    size,
                    ctypes.byref(size),
                )
            )
            # TOKEN_USER starts with SID_AND_ATTRIBUTES, whose first field is PSID.
            return self._sid_text(ctypes.c_void_p.from_buffer(buffer).value)
        finally:
            self.kernel.CloseHandle(token)

    @contextmanager
    def creation_attributes(self, *, directory: bool):
        inheritance = "OICI" if directory else ""
        sddl = f"O:{self.sid}D:P(A;{inheritance};FA;;;{self.sid})"
        descriptor = ctypes.c_void_p()
        self._require(
            self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl,
                1,
                ctypes.byref(descriptor),
                None,
            )
        )
        try:
            attributes = _SecurityAttributes(
                ctypes.sizeof(_SecurityAttributes), descriptor, 0
            )
            yield ctypes.byref(attributes)
        finally:
            self.kernel.LocalFree(descriptor)

    def open(
        self, path: Path, *, directory: bool, write: bool = False, attributes=None
    ):
        path = _path(path)
        if path == Path(path.anchor):
            if write or not directory:
                raise PermissionError("a volume root cannot be created as a file")
            return self._root(path)
        with self.parents(path) as parent:
            return self.open_relative(
                parent,
                path.name,
                directory=directory,
                write=write,
                attributes=attributes,
            )

    def open_relative(
        self,
        parent,
        name: str,
        *,
        directory=False,
        write=False,
        attributes=None,
        access=None,
        share=1,
        disposition=None,
    ):
        """One component under an existing handle; no absolute-name reparse race.

        OBJ_DONT_REPARSE is mandatory. Old Windows versions/filesystems that
        reject it fail closed; there is no retry with a weaker flag set.
        """
        if (
            not name
            or name in {".", ".."}
            or any(c in name for c in "\\/\0:")
            or len(name.encode("utf-16-le")) > 240
        ):
            raise PermissionError(
                "native child name must be one bounded literal component"
            )
        if access is None:
            access = 0x00020000 | 0x00000080
            access |= 0x20 if directory else 0x80000000
            if write:
                access |= 0x40000000
        access |= 0x00100000  # SYNCHRONIZE for synchronous I/O
        disposition = (2 if write else 1) if disposition is None else disposition
        if disposition not in {1, 2, 3}:
            raise PermissionError("native child opens never truncate existing files")
        text = ctypes.create_unicode_buffer(name)
        encoded_length = len(name.encode("utf-16-le"))
        string = _UnicodeString(
            encoded_length, encoded_length + 2, ctypes.cast(text, ctypes.c_void_p)
        )
        descriptor = (
            ctypes.cast(
                attributes, ctypes.POINTER(_SecurityAttributes)
            ).contents.descriptor
            if attributes
            else None
        )
        objects = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes),
            parent,
            ctypes.cast(ctypes.pointer(string), ctypes.c_void_p),
            0x1040,
            descriptor,
            None,  # DONT_REPARSE | CASE_INSENSITIVE
        )
        handle, result = ctypes.c_void_p(), _IoStatus()
        # Directory operations rely on DONT_REPARSE, not an undocumented
        # DIRECTORY_FILE + OPEN_REPARSE_POINT option combination.
        options = 0x20 | (0x1 if directory else 0x00200000 | 0x40)
        status = self.native.NtCreateFile(
            ctypes.byref(handle),
            access,
            ctypes.byref(objects),
            ctypes.byref(result),
            None,
            0x80,
            share,
            disposition,
            options,
            None,
            0,
        )
        if status != 0:
            if handle.value and handle.value != ctypes.c_void_p(-1).value:
                self.kernel.CloseHandle(handle)
            error = self.native.RtlNtStatusToDosError(status)
            if status & 0xFFFFFFFF == 0xC000050B:
                raise PermissionError("native private storage refuses reparse points")
            if error in {80, 183}:
                raise FileExistsError(name)
            raise ctypes.WinError(error)
        expected = {1} if disposition == 1 else {2} if disposition == 2 else {1, 2}
        try:
            if result.status or result.information not in expected or not handle.value:
                raise PermissionError("native child open did not complete as requested")
            self.info(handle.value, directory=directory)
            return handle.value
        except BaseException:
            self.kernel.CloseHandle(handle)
            raise

    def _root(self, path: Path):
        access = 0x00020000 | 0x00000080
        access |= 0x20  # FILE_TRAVERSE participates in deletion-sharing checks
        handle = self.kernel.CreateFileW(
            str(path),
            access,
            3,  # Directory writes are allowed; deleting the root is never shared.
            None,
            3,
            0x00200000 | 0x02000000,
            None,
        )
        if handle == ctypes.c_void_p(-1).value:
            error = ctypes.get_last_error()
            raise ctypes.WinError(error)
        try:
            self.info(handle, directory=True)
            canonical = ctypes.create_unicode_buffer(32768)
            length = self.kernel.GetFinalPathNameByHandleW(
                handle, canonical, len(canonical), 0
            )
            if (
                not length
                or length >= len(canonical)
                or canonical.value.casefold() != ("\\\\?\\" + str(path)).casefold()
            ):
                raise PermissionError("mapped or redirected drive roots are refused")
        except BaseException:
            self.kernel.CloseHandle(handle)
            raise
        return handle

    def info(self, handle, *, directory: bool) -> _FileInfo:
        info = _FileInfo()
        self._require(
            self.kernel.GetFileInformationByHandle(handle, ctypes.byref(info))
        )
        if self.kernel.GetFileType(handle) != 1 or info.attributes & 0x400:
            raise PermissionError("reparse points and non-disk objects are refused")
        if bool(info.attributes & 0x10) != directory:
            raise PermissionError("private storage has an unexpected object type")
        if not directory and info.links != 1:
            raise PermissionError("private files must not have additional hard links")
        return info

    def directory_identity(self, handle) -> tuple[int, int]:
        self.info(handle, directory=True)
        value = _FileIdInfo()
        self._require(
            self.kernel.GetFileInformationByHandleEx(
                handle, 18, ctypes.byref(value), ctypes.sizeof(value)
            )
        )  # FileIdInfo: full 128-bit identity, including on ReFS.
        return value.volume, int.from_bytes(bytes(value.identifier), "little")

    def require_default_stream(self, handle) -> None:
        """Do not erase unaccounted NTFS streams during private-file cleanup."""
        buffer = ctypes.create_string_buffer(65536)
        self._require(
            self.kernel.GetFileInformationByHandleEx(handle, 7, buffer, len(buffer))
        )
        raw, offset = buffer.raw, 0
        while True:
            if offset + 24 > len(raw):
                raise PermissionError("private file stream inventory is invalid")
            following = int.from_bytes(raw[offset : offset + 4], "little")
            length = int.from_bytes(raw[offset + 4 : offset + 8], "little")
            if (
                not length
                or length % 2
                or length > 512
                or offset + 24 + length > len(raw)
            ):
                raise PermissionError("private file stream inventory is invalid")
            try:
                name = raw[offset + 24 : offset + 24 + length].decode("utf-16-le")
            except UnicodeDecodeError as exc:
                raise PermissionError(
                    "private file stream inventory is invalid"
                ) from exc
            if name != "::$DATA":
                raise PermissionError(
                    "private cleanup preserves alternate data streams"
                )
            if not following:
                return
            if (
                following < 24 + length
                or following % 8
                or offset + following >= len(raw)
            ):
                raise PermissionError("private file stream inventory exceeds its bound")
            offset += following

    def mark_deleted(self, handle) -> None:
        # FILE_DISPOSITION_INFO contains a BOOLEAN, not a four-byte BOOL.
        disposition = ctypes.c_ubyte(1)
        self._require(
            self.kernel.SetFileInformationByHandle(
                handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition)
            )
        )

    def check_acl(self, handle) -> None:
        owner, acl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        error = self.security.GetSecurityInfo(
            handle,
            1,
            0x00000005,
            ctypes.byref(owner),
            None,
            ctypes.byref(acl),
            None,
            ctypes.byref(descriptor),
        )
        if error:
            raise ctypes.WinError(error)
        try:
            control, revision = ctypes.c_uint16(), ctypes.c_uint32()
            self._require(
                self.security.GetSecurityDescriptorControl(
                    descriptor,
                    ctypes.byref(control),
                    ctypes.byref(revision),
                )
            )
            if (
                self._sid_text(owner) != self.sid
                or not acl
                or not control.value & 0x1000
            ):
                raise PermissionError(
                    "private storage needs its owner's protected DACL"
                )
            size = _AclSize()
            self._require(
                self.security.GetAclInformation(
                    acl, ctypes.byref(size), ctypes.sizeof(size), 2
                )
            )
            if size.count != 1:
                raise PermissionError(
                    "private storage must grant access only to its owner"
                )
            ace = ctypes.c_void_p()
            self._require(self.security.GetAce(acl, 0, ctypes.byref(ace)))
            header = ctypes.string_at(ace, 4)
            # Only an ordinary effective ACCESS_ALLOWED_ACE for the owner SID.
            if (
                header[0] != 0
                or header[1] & 0x08
                or int.from_bytes(header[2:], "little") < 16
            ):
                raise PermissionError("unsupported private storage access rule")
            if self._sid_text(ace.value + 8) != self.sid:
                raise PermissionError("private storage allows another identity")
        finally:
            self.kernel.LocalFree(descriptor)

    def protect_file_acl(self, handle) -> None:
        """Apply this user's protected DACL to an existing owned regular file."""
        owner, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
        error = self.security.GetSecurityInfo(
            handle,
            1,
            0x00000001,
            ctypes.byref(owner),
            None,
            None,
            None,
            ctypes.byref(descriptor),
        )
        if error:
            raise ctypes.WinError(error)
        try:
            if self._sid_text(owner) != self.sid:
                raise PermissionError("private storage file is not owner-owned")
            with self.creation_attributes(directory=False) as attributes:
                present, acl, defaulted = ctypes.c_int(), ctypes.c_void_p(), ctypes.c_int()
                self._require(
                    self.security.GetSecurityDescriptorDacl(
                        ctypes.cast(
                            attributes, ctypes.POINTER(_SecurityAttributes)
                        ).contents.descriptor,
                        ctypes.byref(present),
                        ctypes.byref(acl),
                        ctypes.byref(defaulted),
                    )
                )
                if not present.value or not acl:
                    raise PermissionError("private storage DACL is unavailable")
                error = self.security.SetSecurityInfo(
                    handle,
                    1,
                    0x80000004,
                    None,
                    None,
                    acl,
                    None,
                )
                if error:
                    raise ctypes.WinError(error)
        finally:
            self.kernel.LocalFree(descriptor)
        self.check_acl(handle)

    @contextmanager
    def parents(self, path: Path, *, share=1, expected_ancestor=None):
        handles = []
        try:
            if self.kernel.GetDriveTypeW(path.anchor) != 3:  # DRIVE_FIXED
                raise PermissionError(
                    "private storage requires a fixed local Windows volume"
                )
            flags = ctypes.c_uint32()
            self._require(
                self.kernel.GetVolumeInformationW(
                    path.anchor,
                    None,
                    0,
                    None,
                    None,
                    ctypes.byref(flags),
                    None,
                    0,
                )
            )
            if not flags.value & 0x00000008:  # FILE_PERSISTENT_ACLS
                raise PermissionError(
                    "private storage requires persistent filesystem ACLs"
                )
            handles.append(self._root(Path(path.anchor)))
            current = Path(path.anchor)
            if expected_ancestor and current == expected_ancestor[0]:
                self.check_acl(handles[-1])
                if self.directory_identity(handles[-1]) != expected_ancestor[1]:
                    raise PermissionError(
                        "registered private ancestor identity changed"
                    )
            for part in path.parts[1:-1]:
                handles.append(
                    self.open_relative(handles[-1], part, directory=True, share=share)
                )
                current = current / part
                if expected_ancestor and current == expected_ancestor[0]:
                    self.check_acl(handles[-1])
                    if self.directory_identity(handles[-1]) != expected_ancestor[1]:
                        raise PermissionError(
                            "registered private ancestor identity changed"
                        )
            yield handles[-1]
        finally:
            for handle in reversed(handles):
                self.kernel.CloseHandle(handle)


def ensure_private_directory(path: Path, *, parents: bool = False) -> None:
    path = _path(path)
    if not _windows():
        with _posix_parent(path, create=parents) as parent:
            try:
                os.mkdir(path.name, mode=0o700, dir_fd=parent)
            except FileExistsError:
                pass
            handle = os.open(
                path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
            )
            try:
                _check_posix(os.fstat(handle), directory=True)
            finally:
                os.close(handle)
        return
    api = _Windows()
    if parents and not path.parent.exists():
        ensure_private_directory(path.parent, parents=True)
    with api.parents(path) as parent:
        try:
            with api.creation_attributes(directory=True) as attributes:
                handle = api.open_relative(
                    parent,
                    path.name,
                    directory=True,
                    attributes=attributes,
                    disposition=2,
                )
        except FileExistsError:
            handle = api.open_relative(parent, path.name, directory=True)
        try:
            api.check_acl(handle)
        finally:
            api.kernel.CloseHandle(handle)


def _check(path: Path, *, directory: bool, shared_write: bool = False) -> None:
    path = _path(path)
    if not _windows():
        with _posix_parent(path) as parent:
            handle = os.open(
                path.name,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | (os.O_DIRECTORY if directory else 0),
                dir_fd=parent,
            )
            try:
                _check_posix(os.fstat(handle), directory=directory)
            finally:
                os.close(handle)
        return
    api = _Windows()
    with api.parents(path) as parent:
        handle = api.open_relative(
            parent, path.name, directory=directory, share=3 if shared_write else 1
        )
        try:
            api.check_acl(handle)
        finally:
            api.kernel.CloseHandle(handle)


def check_private_directory(path: Path) -> None:
    _check(path, directory=True)


def check_private_file(path: Path, *, shared_write: bool = False) -> None:
    """Inspect ownership/type; mutable SQLite files may explicitly share writes.

    This checks metadata only. It does not grant a stable-content read or allow
    deletion sharing. Immutable evidence readers use ``read_private_bytes``.
    """
    _check(path, directory=False, shared_write=shared_write)


def protect_private_file(path: Path) -> None:
    """Protect an existing owner-owned regular file with the current user's DACL.

    Intended for files such as SQLite databases that were created by libraries
    which inherit a private parent DACL without setting the DACL_PROTECTED bit.
    The path is opened relative to its verified parent with reparse protection;
    foreign-owned, linked, or non-regular objects fail closed.
    """
    path = _path(path)
    if not _windows():
        check_private_file(path)
        return
    api = _Windows()
    with api.parents(path) as parent:
        handle = api.open_relative(
            parent,
            path.name,
            directory=False,
            access=0x00020000 | 0x00000080 | 0x00040000,
        )
        try:
            api.info(handle, directory=False)
            api.protect_file_acl(handle)
        finally:
            api.kernel.CloseHandle(handle)


def read_private_bytes(path: Path, *, max_bytes: int) -> bytes:
    path = _path(path)
    if not isinstance(max_bytes, int) or max_bytes < 0:
        raise ValueError("a bounded private read is required")
    if not _windows():
        with _posix_parent(path) as parent:
            fd = os.open(
                path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
            )
            try:
                _check_posix(os.fstat(fd), directory=False)
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    data = stream.read(max_bytes + 1)
            finally:
                os.close(fd)
    else:
        api = _Windows()
        with api.parents(path) as parent:
            handle = api.open_relative(parent, path.name, directory=False)
            try:
                api.check_acl(handle)
                before = api.info(handle, directory=False)
                if (before.size_high << 32 | before.size_low) > max_bytes:
                    raise PermissionError("private file exceeds its read limit")
                chunks, remaining = [], max_bytes + 1
                while remaining:
                    size = min(remaining, 65536)
                    buffer, received = (
                        ctypes.create_string_buffer(size),
                        ctypes.c_uint32(),
                    )
                    api._require(
                        api.kernel.ReadFile(
                            handle, buffer, size, ctypes.byref(received), None
                        )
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
                    "links",
                )
                if any(
                    getattr(before, field) != getattr(after, field) for field in fields
                ):
                    raise PermissionError("private file changed during read")
                data = b"".join(chunks)
            finally:
                api.kernel.CloseHandle(handle)
    if len(data) > max_bytes:
        raise PermissionError("private file exceeds its read limit")
    return data


def write_private_bytes(path: Path, data: bytes, *, exclusive: bool = True) -> None:
    """Create a new private file; existing data is never truncated or replaced."""
    path = _path(path)
    if not exclusive or not isinstance(data, bytes):
        raise ValueError("private writes require new-file creation and bytes")
    check_private_directory(path.parent)
    if not _windows():
        with _posix_parent(path) as parent:
            _check_posix(os.fstat(parent), directory=True)
            fd = os.open(
                path.name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=parent,
            )
            try:
                with os.fdopen(fd, "wb", closefd=False) as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.fsync(parent)
            except BaseException:
                # Remove only the object created by this call. A different
                # same-user object at the name is preserved for review.
                try:
                    current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                    held = os.fstat(fd)
                    if (current.st_dev, current.st_ino) == (held.st_dev, held.st_ino):
                        _check_posix(held, directory=False)
                        os.unlink(path.name, dir_fd=parent)
                except OSError:
                    pass
                raise
            finally:
                os.close(fd)
        return
    api = _Windows()
    with (
        api.parents(path) as parent,
        api.creation_attributes(directory=False) as attributes,
    ):
        api.check_acl(parent)
        handle = api.open_relative(
            parent,
            path.name,
            directory=False,
            write=True,
            attributes=attributes,
            access=0xC0030080,  # READ | WRITE | DELETE | READ_CONTROL | READ_ATTRIBUTES
        )
        try:
            api.check_acl(handle)
            position = 0
            while position < len(data):
                chunk = data[position : position + 65536]
                buffer, written = ctypes.create_string_buffer(chunk), ctypes.c_uint32()
                api._require(
                    api.kernel.WriteFile(
                        handle, buffer, len(chunk), ctypes.byref(written), None
                    )
                )
                if not written.value:
                    raise OSError("private file write made no progress")
                position += written.value
            api._require(api.kernel.FlushFileBuffers(handle))
        except BaseException:
            try:
                api.info(handle, directory=False)
                api.require_default_stream(handle)
                api.mark_deleted(handle)
            except OSError:
                pass
            raise
        finally:
            api.kernel.CloseHandle(handle)


def private_directory_identity(path: Path) -> tuple[int, int]:
    """Read a private directory's identity through its no-follow handle chain."""
    path = _path(path)
    if not _windows():
        with _posix_parent(path) as parent:
            handle = os.open(
                path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
            )
            try:
                info = os.fstat(handle)
                _check_posix(info, directory=True)
                return info.st_dev, info.st_ino
            finally:
                os.close(handle)
    api = _Windows()
    with api.parents(path) as parent:
        handle = api.open_relative(parent, path.name, directory=True)
        try:
            api.check_acl(handle)
            return api.directory_identity(handle)
        finally:
            api.kernel.CloseHandle(handle)


def delete_private_file(
    path: Path,
    *,
    expected_sha256: str,
    max_bytes: int,
    expected_ancestor: tuple[Path, tuple[int, int]] | None = None,
) -> bool:
    """Delete one private file only while its bounded bytes match the receipt.

    Missing files return False. Unsafe paths, changed content, hard links, and
    alternate Windows streams are preserved. Windows deletes through the held
    handle; POSIX checks the name against its pinned descriptor before unlink.
    An optional registered ancestor is compared while its traversal handle is
    pinned, before any descendant file is opened or deleted.
    """
    path = _path(path)
    if (
        not isinstance(expected_sha256, str)
        or len(expected_sha256) != 64
        or any(char not in "0123456789abcdef" for char in expected_sha256)
        or not isinstance(max_bytes, int)
        or max_bytes < 0
    ):
        raise ValueError("private cleanup requires a digest and a read bound")
    if expected_ancestor is not None:
        if not isinstance(expected_ancestor, tuple) or len(expected_ancestor) != 2:
            raise ValueError("private cleanup ancestor binding is invalid")
        ancestor, identity = expected_ancestor
        ancestor = _path(ancestor)
        if (
            ancestor not in path.parents
            or not isinstance(identity, tuple)
            or len(identity) != 2
            or any(type(value) is not int or value < 0 for value in identity)
        ):
            raise ValueError("private cleanup ancestor binding is invalid")
        expected_ancestor = (ancestor, identity)
    try:
        if not _windows():
            with _posix_parent(path, expected_ancestor=expected_ancestor) as parent:
                _check_posix(os.fstat(parent), directory=True)
                fd = os.open(
                    path.name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=parent,
                )
                try:
                    before = os.fstat(fd)
                    _check_posix(before, directory=False)
                    with os.fdopen(fd, "rb", closefd=False) as stream:
                        data = stream.read(max_bytes + 1)
                    after = os.fstat(fd)
                    _check_posix(after, directory=False)
                    named = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                    if (
                        len(data) > max_bytes
                        or hashlib.sha256(data).hexdigest() != expected_sha256
                        or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                        != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                        or (named.st_dev, named.st_ino) != (after.st_dev, after.st_ino)
                    ):
                        raise PermissionError(
                            "private cleanup content or identity changed"
                        )
                    os.unlink(path.name, dir_fd=parent)
                    os.fsync(parent)
                finally:
                    os.close(fd)
            return True
        api = _Windows()
        with api.parents(path, expected_ancestor=expected_ancestor) as parent:
            api.check_acl(parent)
            handle = api.open_relative(
                parent, path.name, access=0x80030080, share=0
            )  # READ | DELETE | READ_CONTROL | READ_ATTRIBUTES; no concurrent writes
            try:
                api.check_acl(handle)
                before = api.info(handle, directory=False)
                if (before.size_high << 32 | before.size_low) > max_bytes:
                    raise PermissionError("private cleanup file exceeds its read bound")
                api.require_default_stream(handle)
                digest, remaining = hashlib.sha256(), max_bytes + 1
                while remaining:
                    size = min(remaining, 65536)
                    buffer, received = (
                        ctypes.create_string_buffer(size),
                        ctypes.c_uint32(),
                    )
                    api._require(
                        api.kernel.ReadFile(
                            handle, buffer, size, ctypes.byref(received), None
                        )
                    )
                    if not received.value:
                        break
                    digest.update(buffer.raw[: received.value])
                    remaining -= received.value
                after = api.info(handle, directory=False)
                if (
                    not remaining
                    or digest.hexdigest() != expected_sha256
                    or any(
                        getattr(before, key) != getattr(after, key)
                        for key in (
                            "volume",
                            "index_low",
                            "index_high",
                            "size_low",
                            "size_high",
                            "write_low",
                            "write_high",
                            "links",
                        )
                    )
                ):
                    raise PermissionError("private cleanup content or identity changed")
                api.require_default_stream(handle)
                api.mark_deleted(handle)
            finally:
                api.kernel.CloseHandle(handle)
        return True
    except FileNotFoundError:
        return False
