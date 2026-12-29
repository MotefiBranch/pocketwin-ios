"""Locate and control game processes the bridge did not launch itself.

Unity and many other PC games keep running when a stream session ends, and a
player may also start a game directly on the PC. A bridge restart then has no
``Popen`` record for that game. Launching again would either start a duplicate
window or, for single-instance games, a second process whose window stays
hidden while the phone waits forever for a visible window. This module finds
the existing process by executable path so a session can attach to it.

Everything here is best-effort and Windows-only; on other platforms (CI) the
lookup simply returns ``None``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable, Optional, Sequence

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _ENUM_WINDOWS_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_ENUM_WINDOWS_PROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD


def _normalized_path(value: str) -> str:
    return os.path.normcase(os.path.abspath(value))


def choose_existing_process(
    candidates: Sequence[tuple[int, Optional[float]]],
    has_window: Callable[[int], bool],
) -> Optional[int]:
    """Pick the best existing game process from ``(pid, create_time)`` pairs.

    Prefer a process with a visible top-level window, because single-instance
    games can leave a hidden duplicate process behind. Among equally visible
    candidates, prefer the oldest process (the original game instance).
    """
    if not candidates:
        return None

    def rank(item: tuple[int, Optional[float]]):
        pid, created = item
        return (
            0 if has_window(pid) else 1,
            created if created is not None else float("inf"),
            pid,
        )

    return min(candidates, key=rank)[0]


def _has_visible_window(pid: int) -> bool:
    if sys.platform != "win32":
        return False
    found = False

    def callback(hwnd, _lparam):
        nonlocal found
        try:
            if not _user32.IsWindowVisible(hwnd):
                return True
            owner = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == int(pid):
                found = True
                return False
        except Exception:
            return True
        return True

    proc = _ENUM_WINDOWS_PROC(callback)
    _user32.EnumWindows(proc, 0)
    return found


class AttachedProcess:
    """Popen-like handle for a process found by executable instead of spawned."""

    def __init__(self, pid: int) -> None:
        import psutil

        self._psutil = psutil
        self.pid = int(pid)
        self._proc = psutil.Process(self.pid)

    def poll(self):
        try:
            if not self._proc.is_running():
                return 0
            if self._proc.status() == self._psutil.STATUS_ZOMBIE:
                return 0
        except self._psutil.NoSuchProcess:
            return 0
        except Exception:
            # AccessDenied or a transient query error: do not claim the game
            # exited while the process handle is still present.
            return None
        return None

    def terminate(self) -> None:
        try:
            self._proc.terminate()
        except Exception:
            pass

    def kill(self) -> None:
        try:
            self._proc.kill()
        except Exception:
            pass

    def wait(self, timeout=None):
        try:
            return self._proc.wait(timeout=timeout)
        except Exception:
            return None


def find_running_process(executable: Path):
    """Return an AttachedProcess for an existing same-exe process, if any."""
    if sys.platform != "win32":
        return None
    try:
        import psutil
    except ImportError:
        return None

    target = _normalized_path(str(executable))
    current_pid = os.getpid()
    candidates: list[tuple[int, Optional[float]]] = []
    try:
        iterator = psutil.process_iter(["pid", "exe", "create_time"])
    except Exception:
        return None
    for info in iterator:
        try:
            pid = int(info.info.get("pid") or 0)
            exe = info.info.get("exe")
            if not pid or pid == current_pid or not exe:
                continue
            if _normalized_path(str(exe)) != target:
                continue
            created = info.info.get("create_time")
            candidates.append((pid, float(created) if created is not None else None))
        except Exception:
            continue

    pid = choose_existing_process(candidates, _has_visible_window)
    if pid is None:
        return None
    try:
        proc = AttachedProcess(pid)
    except Exception:
        return None
    return proc if proc.poll() is None else None
