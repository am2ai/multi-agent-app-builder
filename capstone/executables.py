"""Trust only system-installed tools, never the caller's executable search path."""

import os
import stat
import sys
from pathlib import Path


def github_cli() -> Path:
    if os.name != "nt":
        return Path("/usr/bin/gh")

    import ctypes as c

    # CSIDL_PROGRAM_FILES, default system location. Ignore environment overrides.
    folder = c.create_unicode_buffer(260)
    if c.windll.shell32.SHGetFolderPathW(None, 0x26, None, 1, folder) != 0:
        raise PermissionError("Cannot establish the system installation directory.")
    base = Path(folder.value)
    if not base.is_absolute() or c.windll.kernel32.GetDriveTypeW(base.anchor) != 3:  # DRIVE_FIXED
        raise PermissionError("Expected a fixed local installation.")
    return base / "GitHub CLI" / "gh.exe"


def _windows_protected(path: Path) -> bool:
    """Reject even partial write grants to anyone except the OS and administrators."""
    import ctypes as c

    api = c.windll.advapi32
    trusted = {
        "S-1-5-18",  # Local System
        "S-1-5-32-544",  # Administrators
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",  # TrustedInstaller
    }

    def principal(sid):
        text = c.c_wchar_p()
        if not sid or not api.ConvertSidToStringSidW(sid, c.byref(text)):
            raise PermissionError("Cannot verify installation permissions.")
        try:
            return text.value
        finally:
            c.windll.kernel32.LocalFree(text)

    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    owner, acl, descriptor = c.c_void_p(), c.c_void_p(), c.c_void_p()
    if api.GetNamedSecurityInfoW(str(path), 1, 5, c.byref(owner), None, c.byref(acl),
                                 None, c.byref(descriptor)):
        return False
    try:
        if principal(owner) not in trusted or not acl or not api.IsValidAcl(acl):
            return False
        # Generic write/all, owner, DACL, delete and delete-child. At the drive
        # root, creating unrelated siblings cannot replace existing Program Files.
        forbidden = 0x500D0040
        if path.parent != path:
            forbidden |= 0x116  # write/append data, extended attributes and attributes
        count = c.c_ushort.from_address(acl.value + 4).value  # ACL.AceCount
        for index in range(count):
            ace = c.c_void_p()
            if not api.GetAce(acl, index, c.byref(ace)):
                return False
            kind, flags = (c.c_ubyte * 2).from_address(ace.value)
            if flags & 0x08 or kind == 1:  # inherit-only or deny
                continue
            if kind != 0:  # Only ordinary ACCESS_ALLOWED_ACE grants are understood.
                return False
            mask = c.c_uint32.from_address(ace.value + 4).value
            if mask & forbidden and principal(c.c_void_p(ace.value + 8)) not in trusted:
                return False
        return True
    finally:
        c.windll.kernel32.LocalFree(descriptor)


# Linux statfs(2) identifiers for local ext2/3/4, XFS and Btrfs.
_LOCAL_FILESYSTEMS = {0xEF53, 0x58465342, 0x9123683E}


def _linux_filesystem(path: Path) -> int:
    import ctypes as c

    # Only f_type (the first word) is needed. Reserve space for the entire
    # structure without imposing an architecture-specific layout on its tail.
    result = (c.c_ulong * 128)()
    if c.CDLL(None).statfs(os.fsencode(path), c.byref(result)) != 0:
        raise PermissionError("Cannot determine the installation filesystem.")
    return result[0]


def _plain_unix_permissions(path: Path) -> bool:
    # A mode like 0755 alone cannot rule out named grants on every filesystem.
    if sys.platform != "linux":
        return False
    try:
        return (_linux_filesystem(path) in _LOCAL_FILESYSTEMS
                and not any("acl" in name.lower() for name in os.listxattr(path, follow_symlinks=False)))
    except (AttributeError, OSError, NotImplementedError):
        return False


def _protected(path: Path, info: os.stat_result) -> bool:
    if os.name == "nt":
        return not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT and _windows_protected(path)
    return info.st_uid == 0 and not info.st_mode & 0o022 and _plain_unix_permissions(path)


def trusted_tool(path: Path) -> Path:
    """Check from the root down so an unprivileged writer cannot swap a checked entry."""
    if not path.is_absolute() or ".." in path.parts or path.drive.startswith("\\"):
        raise PermissionError("Expected a local system path.")
    for parent in reversed(path.parents):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or not _protected(parent, info):
            raise PermissionError("Untrusted tool directory.")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not _protected(path, info)
            or not os.access(path, os.X_OK) or not os.path.samestat(info, path.lstat())):
        raise PermissionError("Untrusted executable.")
    return path
