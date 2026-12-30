"""On-demand CPU and working-set estimates for the service and its media workers.

Called on the tray thread. No background poller, persistent process handles,
command lines or machine-wide usage counters. Count zero means unavailable.
"""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import os
import time


# The app starts the venv redirector, its interpreter and the media tools
# directly. Any other image cuts off that whole branch, including a browser's
# own media helpers. Only integer IDs survive the Toolhelp enumeration.
_WORKERS = frozenset(("python.exe", "pythonw.exe", "ffmpeg.exe", "ffprobe.exe"))
_UNAVAILABLE = (None, None, 0)
_EPOCH_TICKS = 116444736000000000  # FILETIME ticks at the Unix epoch


class _Entry(ct.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ct.c_size_t), ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG), ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


class _Memory(ct.Structure):
    _fields_ = [
        ("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ct.c_size_t), ("WorkingSetSize", ct.c_size_t),
        ("QuotaPeakPagedPoolUsage", ct.c_size_t), ("QuotaPagedPoolUsage", ct.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ct.c_size_t), ("QuotaNonPagedPoolUsage", ct.c_size_t),
        ("PagefileUsage", ct.c_size_t), ("PeakPagefileUsage", ct.c_size_t),
    ]


def _ticks(ft):
    return ft.dwHighDateTime << 32 | ft.dwLowDateTime


def _function(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = args
    return fn


class _Windows:
    def __init__(self):
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        handle, dword, boolean = wt.HANDLE, wt.DWORD, wt.BOOL
        self._snapshot = _function(kernel, "CreateToolhelp32Snapshot", handle, dword, dword)
        self._first = _function(kernel, "Process32FirstW", boolean, handle, ct.POINTER(_Entry))
        self._next = _function(kernel, "Process32NextW", boolean, handle, ct.POINTER(_Entry))
        self._open = _function(kernel, "OpenProcess", handle, dword, boolean, dword)
        self._close = _function(kernel, "CloseHandle", boolean, handle)
        self._exit = _function(kernel, "GetExitCodeProcess", boolean, handle, ct.POINTER(dword))
        self._times = _function(kernel, "GetProcessTimes", boolean, handle,
                                *([ct.POINTER(wt.FILETIME)] * 4))
        self._memory = _function(kernel, "K32GetProcessMemoryInfo", boolean, handle,
                                 ct.POINTER(_Memory), dword)
        # Include logical processors in every group, even on machines with >64.
        self.cpus = _function(kernel, "GetActiveProcessorCount", dword, wt.WORD)(0xffff)

    def children(self):
        handle = self._snapshot(0x02, 0)  # TH32CS_SNAPPROCESS
        if not handle or handle == ct.c_void_p(-1).value:
            raise ct.WinError(ct.get_last_error())
        try:
            by_parent = {}
            entry = _Entry(dwSize=ct.sizeof(_Entry))
            more = self._first(handle, ct.byref(entry))
            while more:
                if entry.szExeFile.casefold() in _WORKERS:
                    by_parent.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
                more = self._next(handle, ct.byref(entry))
            error = ct.get_last_error()
            if error != 18:  # ERROR_NO_MORE_FILES
                raise ct.WinError(error)
            return by_parent
        finally:
            self._close(handle)

    def read(self, pid):
        handle = self._open(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            error = ct.get_last_error()
            if error == 87:  # PID no longer exists
                return None
            raise ct.WinError(error)
        try:
            born, exited, kernel, user = (wt.FILETIME() for _ in range(4))
            if not self._times(handle, ct.byref(born), ct.byref(exited),
                               ct.byref(kernel), ct.byref(user)):
                raise ct.WinError(ct.get_last_error())
            mem = _Memory(cb=ct.sizeof(_Memory))
            resident = mem.WorkingSetSize if self._memory(handle, ct.byref(mem), mem.cb) else None
            code = wt.DWORD()
            if not self._exit(handle, ct.byref(code)):
                raise ct.WinError(ct.get_last_error())
            if code.value != 259:  # STILL_ACTIVE
                return None
            return _ticks(born), _ticks(kernel) + _ticks(user), resident
        finally:
            self._close(handle)


def _tree(api, root, cutoff):
    children = api.children()
    pending = [(root, 0)]
    seen, counters = set(), {}
    resident = 0
    while pending:
        pid, parent_birth = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        data = api.read(pid)
        if data is None:
            continue
        born, ticks, size = data
        # Reject a stale parent ID and a PID recycled after the snapshot began.
        if not born or born < parent_birth or born > cutoff:
            continue
        counters[pid, born] = ticks
        resident = None if resident is None or size is None else resident + size
        pending.extend((child, born) for child in children.get(pid, ()))
    return counters, resident


def _percent(previous, stamp, counters, cpus):
    if not previous or not cpus:
        return None
    before, cutoff, old = previous
    elapsed = stamp - before
    if elapsed <= 0:
        return None
    used = 0
    for identity, total in counters.items():
        # A new worker born during the interval started at zero. Do not
        # subtract a vanished worker's total or reuse a former PID's history.
        prior = old.get(identity, 0 if identity[1] > cutoff else total)
        if total < prior:
            return None
        used += total - prior
    # 100 ns per process tick, 100 percent across all logical processors.
    return min(100.0, used * 10000 / (elapsed * cpus))


class UsageSampler:
    """sample() returns (machine-relative CPU %, summed working-set bytes, live count)."""

    def __init__(self):
        self._previous = None
        self._api = None
        if os.name == "nt":
            try:
                self._api = _Windows()
            except (AttributeError, OSError):
                pass

    def sample(self) -> tuple[float | None, int | None, int]:
        if self._api is None:
            return _UNAVAILABLE
        stamp = time.monotonic_ns()
        cutoff = time.time_ns() // 100 + _EPOCH_TICKS
        try:
            counters, resident = _tree(self._api, os.getpid(), cutoff)
        except OSError:
            # A failed snapshot or denied process query cannot yield a total.
            counters = {}
        if not counters:
            self._previous = None
            return _UNAVAILABLE
        cpu = _percent(self._previous, stamp, counters, self._api.cpus)
        self._previous = stamp, cutoff, counters
        return cpu, resident, len(counters)
