"""Windows identity evidence for a legacy Bounce worker's exact redirected log."""
import ctypes
from ctypes import wintypes as win
from datetime import datetime
import os
from pathlib import Path

_EPOCH_FILETIME = 116444736000000000


class ProcessIdentity(ctypes.Structure):
    _fields_ = [("pid", win.DWORD), ("started", win.FILETIME)]


class ResourceUser(ctypes.Structure):
    _fields_ = [("process", ProcessIdentity), ("app", win.WCHAR * 256), ("service", win.WCHAR * 64),
                ("kind", win.DWORD), ("status", win.DWORD), ("session", win.DWORD), ("restartable", win.BOOL)]


def _filetime(value):
    return (value.dwHighDateTime << 32) | value.dwLowDateTime


def log_users(path):
    """Read Resource Manager's PID and creation time for this one exact file."""
    api = ctypes.WinDLL("rstrtmgr")
    session, key = win.DWORD(), ctypes.create_unicode_buffer(33)
    error = api.RmStartSession(ctypes.byref(session), 0, key)
    if error:
        raise OSError("Cannot inspect the Bounce log ownership", error)
    try:
        paths = (win.LPCWSTR * 1)(str(path.resolve()))
        error = api.RmRegisterResources(session, 1, paths, 0, None, 0, None)
        if error:
            raise OSError("Cannot register the exact Bounce log for inspection", error)
        count, needed, reasons = win.UINT(), win.UINT(), win.DWORD()
        entries = None
        for _ in range(3):
            error = api.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), entries, ctypes.byref(reasons))
            if not error:
                return [(e.process.pid, _filetime(e.process.started)) for e in (entries or ())[:count.value]]
            if error != 234 or not 0 < needed.value <= 32:
                break
            count.value = needed.value
            entries = (ResourceUser * count.value)()
        raise OSError("Bounce log ownership could not be determined", error)
    finally:
        api.RmEndSession(session)


def _argument_list(handle):
    """Get process arguments without inspecting or persisting its environment."""
    class UnicodeString(ctypes.Structure):
        _fields_ = [("length", win.USHORT), ("capacity", win.USHORT), ("value", ctypes.c_void_p)]

    query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    query.argtypes = (win.HANDLE, win.ULONG, ctypes.c_void_p, win.ULONG, ctypes.POINTER(win.ULONG))
    size = win.ULONG()
    query(handle, 60, None, 0, ctypes.byref(size))
    if not ctypes.sizeof(UnicodeString) <= size.value <= 65536:
        raise OSError("Cannot read the legacy worker command")
    buffer = ctypes.create_string_buffer(size.value)
    if query(handle, 60, buffer, size, ctypes.byref(size)):
        raise OSError("Cannot read the legacy worker command")
    value = UnicodeString.from_buffer(buffer)
    if not value.length or value.length % 2 or not (
            ctypes.addressof(buffer) <= value.value <= ctypes.addressof(buffer) + len(buffer) - value.length):
        raise OSError("Legacy worker command is incomplete")
    command = ctypes.wstring_at(value.value, value.length // 2)
    shell = ctypes.WinDLL("shell32")
    shell.CommandLineToArgvW.argtypes = (win.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    shell.CommandLineToArgvW.restype = ctypes.POINTER(win.LPWSTR)
    count = ctypes.c_int()
    argv = shell.CommandLineToArgvW(command, ctypes.byref(count))
    if not argv:
        raise OSError("Cannot parse the legacy worker command")
    try:
        return [argv[i] for i in range(count.value)]
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = (ctypes.c_void_p,)
        free.restype = ctypes.c_void_p
        free(argv)


def _worker_process(pid, created, executable, worker, *, stop):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (win.DWORD, win.BOOL, win.DWORD)
    kernel.OpenProcess.restype = win.HANDLE
    kernel.CloseHandle.argtypes = (win.HANDLE,)
    kernel.GetProcessTimes.argtypes = (win.HANDLE,) + (ctypes.POINTER(win.FILETIME),) * 4
    kernel.QueryFullProcessImageNameW.argtypes = (win.HANDLE, win.DWORD, win.LPWSTR, ctypes.POINTER(win.DWORD))
    kernel.TerminateProcess.argtypes = (win.HANDLE, win.UINT)
    kernel.WaitForSingleObject.argtypes = (win.HANDLE, win.DWORD)
    handle = kernel.OpenProcess(0x1000 | 0x100000 | (1 if stop else 0), False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return False
        raise OSError("Cannot verify the legacy worker process")
    try:
        times = [win.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            raise OSError("Cannot verify legacy worker creation time")
        if _filetime(times[0]) != created or kernel.WaitForSingleObject(handle, 0) == 0:
            return False
        image = ctypes.create_unicode_buffer(32768)
        length = win.DWORD(len(image))
        if not kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(length)):
            raise OSError("Cannot verify legacy worker executable")
        if Path(image.value).resolve() != executable.resolve():
            return False
        argv = _argument_list(handle)
        if len(argv) != 3 or argv[1] != "-u" or Path(argv[2]).resolve() != worker.resolve():
            return False
        if stop:
            if not kernel.TerminateProcess(handle, 1) and kernel.WaitForSingleObject(handle, 0) != 0:
                raise OSError("Verified legacy worker could not be stopped")
            if kernel.WaitForSingleObject(handle, 5000) != 0:
                raise OSError("Verified legacy worker exit is pending")
        return True
    finally:
        kernel.CloseHandle(handle)


def legacy_worker(path, started_at, executable, worker, *, stop=False):
    """Match launch time, exact redirected session log, binary and worker script.

    Termination uses a handle whose creation identity is rechecked, never a PID
    looked up after validation. Return the verified identity or no matching user.
    """
    if not path.exists():
        return None
    if os.name != "nt" or not path.is_file() or path.is_symlink():
        raise OSError("Legacy worker ownership could not be verified")
    earliest = datetime.fromisoformat(started_at).timestamp()
    owners = log_users(path)
    candidates = [(pid, created) for pid, created in owners
                  if -1 <= (created - _EPOCH_FILETIME) / 10_000_000 - earliest <= 10]
    verified = [(pid, created) for pid, created in candidates if _worker_process(pid, created, executable, worker, stop=False)]
    if len(verified) > 1:
        raise OSError("More than one process matches the legacy session log")
    if not verified:
        if owners:
            raise OSError("The legacy log has live holders but no verified worker")
        return None
    pid, created = verified[0]
    if stop and (pid, created) in log_users(path):
        _worker_process(pid, created, executable, worker, stop=True)
    elif stop and _worker_process(pid, created, executable, worker, stop=False):
        raise OSError("Legacy worker lost its session ownership evidence")
    return pid, created
