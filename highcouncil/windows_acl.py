"""NTFS ACLs for local debate files.

Used only on Windows. The DACL is protected, so nothing is inherited from the
parent, and it grants full control to the current user alone. SYSTEM and
Administrators are omitted on purpose: a queue or debate file is private to
the account that created it, and any other principal fails closed.

Symlinks and other reparse points are refused before the ACL is touched.
"""

from __future__ import annotations

import ctypes
import stat
from ctypes import POINTER, byref, c_void_p, wintypes
from pathlib import Path

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x1
_DACL_SECURITY_INFORMATION = 0x4
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_ACL_REVISION = 2
_FILE_ALL_ACCESS = 0x001F01FF
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_ACCESS_ALLOWED_ACE_TYPE = 0
_INHERITED_ACE = 0x10
_OBJECT_INHERIT_ACE = 0x1
_CONTAINER_INHERIT_ACE = 0x2
_SE_DACL_PRESENT = 0x4
_SE_DACL_PROTECTED = 0x1000
_ACL_SIZE_INFORMATION = 2

_HANDLE = wintypes.HANDLE
_DWORD = wintypes.DWORD
_BOOL = wintypes.BOOL
_WORD = wintypes.WORD
_LPVOID = wintypes.LPVOID
_LPCWSTR = wintypes.LPCWSTR


class _AclSizeInformation(ctypes.Structure):
    _fields_ = [
        ("AceCount", _DWORD),
        ("AclBytesInUse", _DWORD),
        ("AclBytesFree", _DWORD),
    ]


class _AceHeader(ctypes.Structure):
    _fields_ = [
        ("AceType", ctypes.c_ubyte),
        ("AceFlags", ctypes.c_ubyte),
        ("AceSize", _WORD),
    ]


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", c_void_p), ("Attributes", _DWORD)]


def _bind() -> None:
    _kernel32.GetCurrentProcess.restype = _HANDLE
    _kernel32.CloseHandle.argtypes = [_HANDLE]
    _kernel32.CloseHandle.restype = _BOOL
    _kernel32.LocalFree.argtypes = [c_void_p]
    _kernel32.LocalFree.restype = c_void_p
    _advapi32.OpenProcessToken.argtypes = [_HANDLE, _DWORD, POINTER(_HANDLE)]
    _advapi32.OpenProcessToken.restype = _BOOL
    _advapi32.GetTokenInformation.argtypes = [
        _HANDLE,
        ctypes.c_int,
        _LPVOID,
        _DWORD,
        POINTER(_DWORD),
    ]
    _advapi32.GetTokenInformation.restype = _BOOL
    _advapi32.GetLengthSid.argtypes = [c_void_p]
    _advapi32.GetLengthSid.restype = _DWORD
    _advapi32.CopySid.argtypes = [_DWORD, c_void_p, c_void_p]
    _advapi32.CopySid.restype = _BOOL
    _advapi32.EqualSid.argtypes = [c_void_p, c_void_p]
    _advapi32.EqualSid.restype = _BOOL
    _advapi32.InitializeAcl.argtypes = [c_void_p, _DWORD, _DWORD]
    _advapi32.InitializeAcl.restype = _BOOL
    _advapi32.AddAccessAllowedAceEx.argtypes = [c_void_p, _DWORD, _DWORD, _DWORD, c_void_p]
    _advapi32.AddAccessAllowedAceEx.restype = _BOOL
    _advapi32.SetNamedSecurityInfoW.argtypes = [
        _LPCWSTR,
        ctypes.c_int,
        _DWORD,
        c_void_p,
        c_void_p,
        c_void_p,
        c_void_p,
    ]
    _advapi32.SetNamedSecurityInfoW.restype = _DWORD
    _advapi32.GetNamedSecurityInfoW.argtypes = [
        _LPCWSTR,
        ctypes.c_int,
        _DWORD,
        POINTER(c_void_p),
        POINTER(c_void_p),
        POINTER(c_void_p),
        POINTER(c_void_p),
        POINTER(c_void_p),
    ]
    _advapi32.GetNamedSecurityInfoW.restype = _DWORD
    _advapi32.GetSecurityDescriptorControl.argtypes = [
        c_void_p,
        POINTER(_WORD),
        POINTER(_DWORD),
    ]
    _advapi32.GetSecurityDescriptorControl.restype = _BOOL
    _advapi32.GetAclInformation.argtypes = [c_void_p, c_void_p, _DWORD, ctypes.c_int]
    _advapi32.GetAclInformation.restype = _BOOL
    _advapi32.GetAce.argtypes = [c_void_p, _DWORD, POINTER(c_void_p)]
    _advapi32.GetAce.restype = _BOOL
    _advapi32.ConvertSidToStringSidW.argtypes = [c_void_p, POINTER(c_void_p)]
    _advapi32.ConvertSidToStringSidW.restype = _BOOL
    _advapi32.ConvertStringSidToSidW.argtypes = [_LPCWSTR, POINTER(c_void_p)]
    _advapi32.ConvertStringSidToSidW.restype = _BOOL


_bind()


def is_reparse_point(path: Path) -> bool:
    """True for a symlink, junction, or any other reparse point. Missing paths are false."""

    try:
        info = path.lstat()
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0) or 0
    if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    return stat.S_ISLNK(info.st_mode)


def make_private(path: Path, *, is_dir: bool) -> None:
    """Replace the DACL with one private to the current user, then read it back."""

    if is_reparse_point(path):
        raise OSError(f"refusing to change a symlink or reparse point: {path}")
    user = _current_user_sid()
    _apply(path, [user], is_dir=is_dir)
    try:
        assert_private(path, is_dir=is_dir)
    except OSError:
        _apply(path, [user], is_dir=is_dir)
        assert_private(path, is_dir=is_dir)


def grant_extra_allow(path: Path, sid_text: str, *, is_dir: bool) -> None:
    """Add another full-control principal. Tests use this to prove the next open tightens it."""

    if is_reparse_point(path):
        raise OSError(f"refusing to change a symlink or reparse point: {path}")
    _apply(path, [_current_user_sid(), _sid_from_string(sid_text)], is_dir=is_dir)


def allow_sid_strings(path: Path) -> list[str]:
    """String SIDs on each allow ACE. A missing DACL is reported as NULL-DACL."""

    _owner, dacl, security = _read_security(path)
    try:
        if not dacl:
            return ["NULL-DACL"]
        return [_sid_to_string(ace["sid"]) for ace in _read_aces(dacl)]
    finally:
        _kernel32.LocalFree(security)


def assert_private(path: Path, *, is_dir: bool) -> None:
    """Raise unless the owner is the current user and the DACL grants only that user."""

    if is_reparse_point(path):
        raise OSError(f"refusing to open a symlink or reparse point: {path}")
    user = _current_user_sid()
    owner, dacl, security = _read_security(path)
    try:
        control = _WORD()
        revision = _DWORD()
        if not _advapi32.GetSecurityDescriptorControl(security, byref(control), byref(revision)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not control.value & _SE_DACL_PRESENT or not dacl:
            raise OSError(f"{path} has no DACL, so it is not private")
        if not control.value & _SE_DACL_PROTECTED:
            raise OSError(f"{path} inherits ACEs from its parent")
        if not _advapi32.EqualSid(owner, user):
            raise OSError(f"{path} is not owned by the current user")
        aces = _read_aces(dacl)
        if len(aces) != 1:
            raise OSError(f"{path} grants access to more than the current user")
        ace = aces[0]
        if ace["type"] != _ACCESS_ALLOWED_ACE_TYPE or ace["flags"] & _INHERITED_ACE:
            raise OSError(f"{path} has an ACE that is not an explicit allow for the current user")
        expected_flags = _OBJECT_INHERIT_ACE | _CONTAINER_INHERIT_ACE if is_dir else 0
        if ace["flags"] != expected_flags or ace["mask"] != _FILE_ALL_ACCESS:
            raise OSError(f"{path} does not grant only full control to the current user")
        if not _advapi32.EqualSid(ace["sid"], user):
            raise OSError(f"{path} grants access to another principal")
    finally:
        _kernel32.LocalFree(security)


def _apply(path: Path, sids: list[ctypes.Array], *, is_dir: bool) -> None:
    acl = _acl_for(sids, is_dir=is_dir)
    owner_info = (
        _OWNER_SECURITY_INFORMATION
        | _DACL_SECURITY_INFORMATION
        | _PROTECTED_DACL_SECURITY_INFORMATION
    )
    status = _advapi32.SetNamedSecurityInfoW(
        str(path),
        _SE_FILE_OBJECT,
        owner_info,
        sids[0],
        None,
        acl,
        None,
    )
    if status != 0:
        dacl_info = _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION
        status = _advapi32.SetNamedSecurityInfoW(
            str(path),
            _SE_FILE_OBJECT,
            dacl_info,
            None,
            None,
            acl,
            None,
        )
    if status != 0:
        raise OSError(f"could not set a private ACL on {path} (winerror {status})")


def _acl_for(sids: list[ctypes.Array], *, is_dir: bool) -> ctypes.Array:
    total = 8
    for sid in sids:
        sid_len = _advapi32.GetLengthSid(sid)
        total += (8 + sid_len + 3) & ~3
    total += 64
    buffer = ctypes.create_string_buffer(total)
    if not _advapi32.InitializeAcl(buffer, total, _ACL_REVISION):
        raise ctypes.WinError(ctypes.get_last_error())
    flags = _OBJECT_INHERIT_ACE | _CONTAINER_INHERIT_ACE if is_dir else 0
    for sid in sids:
        if not _advapi32.AddAccessAllowedAceEx(buffer, _ACL_REVISION, flags, _FILE_ALL_ACCESS, sid):
            raise ctypes.WinError(ctypes.get_last_error())
    return buffer


def _read_security(path: Path) -> tuple[c_void_p, c_void_p, c_void_p]:
    owner = c_void_p()
    dacl = c_void_p()
    security = c_void_p()
    status = _advapi32.GetNamedSecurityInfoW(
        str(path),
        _SE_FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
        byref(owner),
        None,
        byref(dacl),
        None,
        byref(security),
    )
    if status != 0:
        raise OSError(f"could not read the ACL on {path} (winerror {status})")
    return owner, dacl, security


def _read_aces(dacl: c_void_p) -> list[dict[str, object]]:
    info = _AclSizeInformation()
    if not _advapi32.GetAclInformation(
        dacl, byref(info), ctypes.sizeof(info), _ACL_SIZE_INFORMATION
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    aces: list[dict[str, object]] = []
    for index in range(info.AceCount):
        ace = c_void_p()
        if not _advapi32.GetAce(dacl, index, byref(ace)):
            raise ctypes.WinError(ctypes.get_last_error())
        header = _AceHeader.from_address(ace.value)
        mask = ctypes.c_uint32.from_address(ace.value + 4).value
        aces.append(
            {
                "type": header.AceType,
                "flags": header.AceFlags,
                "mask": mask,
                "sid": c_void_p(ace.value + 8),
            }
        )
    return aces


def _current_user_sid() -> ctypes.Array:
    token = _HANDLE()
    if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), _TOKEN_QUERY, byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        needed = _DWORD(0)
        _advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, byref(needed))
        buffer = ctypes.create_string_buffer(needed.value)
        if not _advapi32.GetTokenInformation(token, _TOKEN_USER, buffer, needed, byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = _SidAndAttributes.from_buffer(buffer).Sid
        return _copy_sid(sid)
    finally:
        _kernel32.CloseHandle(token)


def _sid_from_string(value: str) -> ctypes.Array:
    pointer = c_void_p()
    if not _advapi32.ConvertStringSidToSidW(value, byref(pointer)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return _copy_sid(pointer)
    finally:
        _kernel32.LocalFree(pointer)


def _copy_sid(sid: c_void_p) -> ctypes.Array:
    length = _advapi32.GetLengthSid(sid)
    if length == 0:
        raise ctypes.WinError(ctypes.get_last_error())
    copy = ctypes.create_string_buffer(length)
    if not _advapi32.CopySid(length, copy, sid):
        raise ctypes.WinError(ctypes.get_last_error())
    return copy


def _sid_to_string(sid: c_void_p) -> str:
    raw = c_void_p()
    if not _advapi32.ConvertSidToStringSidW(sid, byref(raw)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.wstring_at(raw)
    finally:
        _kernel32.LocalFree(raw)
