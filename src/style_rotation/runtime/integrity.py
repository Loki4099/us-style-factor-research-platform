"""Bounded verification of immutable files, with change detection and periodic audit."""

import hashlib
import os
import stat as stat_module
import time
from collections import OrderedDict
from pathlib import Path
from threading import RLock

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _BasicInfo(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_longlong) for name in ("creation", "access", "write", "change")
        ] + [("attributes", wintypes.DWORD)]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _open = _kernel.CreateFileW
    _open.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _open.restype = wintypes.HANDLE
    _info = _kernel.GetFileInformationByHandleEx
    _info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _info.restype = wintypes.BOOL
    _close = _kernel.CloseHandle
    _close.argtypes = [wintypes.HANDLE]
    _close.restype = wintypes.BOOL


def _change_time(path, stat):
    if os.name != "nt":
        return stat.st_ctime_ns
    handle = _open(str(path), 0x80, 7, None, 3, 0x02000000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = _BasicInfo()
        if not _info(handle, 0, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.change
    finally:
        _close(handle)


def file_identity(path, *, _stat=None):
    stat = path.stat() if _stat is None else _stat
    if not stat_module.S_ISREG(stat.st_mode):
        raise ValueError("evidence_object_not_file")
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, _change_time(path, stat))


def confined(root, relative):
    root = Path(root).resolve()
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("evidence_path_not_relative")
    target = (root / path).resolve()
    if not target.is_relative_to(root):
        raise ValueError("evidence_path_escapes_root")
    return target


def confined_inventory(root, relatives):
    """Resolve each shared parent once; still check every leaf/reparse and ChangeTime."""
    root = Path(root).resolve()
    parents, result = {}, {}
    for value in dict.fromkeys(relatives):
        relative = Path(value)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("evidence_path_not_relative")
        parent_key = str(relative.parent)
        if parent_key not in parents:
            parent = (root / relative.parent).resolve()
            if not parent.is_relative_to(root):
                raise ValueError("evidence_path_escapes_root")
            parents[parent_key] = parent
        path = parents[parent_key] / relative.name
        info = path.lstat()
        if stat_module.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            path = path.resolve()
            if not path.is_relative_to(root):
                raise ValueError("evidence_path_escapes_root")
            info = path.stat()
        result[value] = (path, file_identity(path, _stat=info))
    return result


class FileVerifier:
    def __init__(self, maximum_entries=32768, audit_seconds=3600):
        self.maximum_entries = maximum_entries
        self.audit_seconds = audit_seconds
        self._cache = OrderedDict()
        self._lock = RLock()
        self.hashed_bytes = 0
        self.hits = 0

    def verify(self, path, digest, *, size=None, force=False):
        path = Path(path).resolve()
        identity = file_identity(path)
        if size is not None and identity[2] != size:
            raise ValueError("evidence_object_size_differs")
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("evidence_hash_invalid")
        key = (str(path), digest)
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
            if (
                not force
                and cached
                and cached[0] == identity
                and now - cached[1] < self.audit_seconds
            ):
                self._cache.move_to_end(key)
                self.hits += 1
                return
            actual = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    self.hashed_bytes += len(chunk)
                    actual.update(chunk)
            if file_identity(path) != identity:
                raise ValueError("evidence_object_changed_during_read")
            if actual.hexdigest() != digest:
                self._cache.pop(key, None)
                raise ValueError("evidence_hash_differs")
            self._cache[key] = (identity, now)
            self._cache.move_to_end(key)
            while len(self._cache) > self.maximum_entries:
                self._cache.popitem(last=False)


FILES = FileVerifier()
