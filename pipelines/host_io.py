"""Native local-file operations. Windows support is for offline tests on NTFS."""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import tempfile


def private_fd(fd, path):
    if os.name != "nt":
        os.fchmod(fd, 0o600)
        return
    # Reopen the same kernel file object with WRITE_DAC, without resolving
    # a path a second time or relying on fstat inode support on Windows.
    import ctypes as c
    import msvcrt
    kernel = c.WinDLL("kernel32", use_last_error=True)
    reopen = kernel.ReOpenFile
    reopen.restype = c.c_void_p
    handle = reopen(c.c_void_p(msvcrt.get_osfhandle(fd)), 0x60000, 7, 0)
    if handle == c.c_void_p(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        _windows_acl(path, handle=c.c_void_p(handle))
    finally:
        kernel.CloseHandle(c.c_void_p(handle))


def verify_windows_private(path):
    _windows_acl(path, handle=None)


def _windows_acl(path, *, handle):
    """Protected DACL granting full file access to OWNER RIGHTS only."""
    import ctypes as c
    from ctypes import wintypes as w

    api = c.WinDLL("advapi32", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)
    expected = c.c_void_p()
    security = 4  # DACL_SECURITY_INFORMATION
    name = c.c_wchar_p(str(path))

    def check(result):
        if not result:
            raise c.WinError(c.get_last_error())

    def acl(sd):
        present, defaulted, pointer = w.BOOL(), w.BOOL(), c.c_void_p()
        check(api.GetSecurityDescriptorDacl(sd, c.byref(present), c.byref(pointer), c.byref(defaulted)))
        if not present.value or not pointer.value:
            raise PermissionError("PRIVATE_DACL_REQUIRED")
        return pointer

    def acl_bytes(sd):
        pointer = acl(sd)
        return c.string_at(pointer, w.WORD.from_address(pointer.value + 2).value)

    check(api.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        c.c_wchar_p("D:P(A;;FA;;;OW)"), 1, c.byref(expected), None))
    try:
        if handle is not None:
            error = api.SetSecurityInfo(handle, 1, w.DWORD(security | 0x80000000),
                                        None, None, acl(expected), None)
            if error:
                raise c.WinError(error)
        needed = w.DWORD()
        api.GetFileSecurityW(name, security, None, 0, c.byref(needed))
        if not needed.value:
            raise c.WinError(c.get_last_error())
        actual = c.create_string_buffer(needed.value)
        check(api.GetFileSecurityW(name, security, actual, needed, c.byref(needed)))
        control, revision = w.WORD(), w.DWORD()
        check(api.GetSecurityDescriptorControl(actual, c.byref(control), c.byref(revision)))
        if not control.value & 0x1000 or acl_bytes(actual) != acl_bytes(expected):
            raise PermissionError("PRIVATE_DACL_MISMATCH")
    finally:
        kernel.LocalFree(expected)


@contextlib.contextmanager
def exclusive(fd, *, wait):
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        # LK_LOCK has a bounded wait. Never proceed on timeout.
        msvcrt.locking(fd, msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)


def publish_hold(path, body):
    """Publish once, never replace an earlier review hold."""
    if os.name == "nt":
        import ctypes as c
        move = c.WinDLL("kernel32", use_last_error=True).MoveFileExW
        fd, filename = tempfile.mkstemp(dir=path.parent)
        tmp = Path(filename)
        try:
            with os.fdopen(fd, "wb") as stream:
                private_fd(stream.fileno(), tmp)
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            if not move(c.c_wchar_p(str(tmp)), c.c_wchar_p(str(path)), 8):  # WRITE_THROUGH
                raise c.WinError(c.get_last_error())
        finally:
            tmp.unlink(missing_ok=True)
        return
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
