"""Windows capture + SendInput backend for PocketWin Next sessions.

Design notes
------------
* Capture reads the game window's client area with Desktop Duplication via
  ``mss``. By default the game stays a normal visible foreground window; with
  ``hide_on_pc=True`` a bound game window is layered to alpha 1 and captured
  with ``PrintWindow(PW_RENDERFULLCONTENT)`` instead, so it is invisible on the
  PC desktop while still rendering and still hit-testable for the shared
  pointer. The original window style is restored on unbind/close.
* The pointer is the real shared system cursor. Phone moves are clamped to
  the game client area and sent as absolute virtual-desktop coordinates, so
  the PC mouse and phone touch drive the same cursor.
* Keyboard events are injected with both virtual-key and scan codes so Unity
  and Raw Input games see them.
* With ``input_lock=True`` (default) the session brings the game window to the
  foreground and clips the real pointer to its client area before every phone
  input, so a hidden game still receives clicks, keys and relative mouse
  deltas. Unlocking releases the clip and returns focus to the window that was
  foreground when the lock was taken (when it is still available); a hidden
  game window is also made click-through (WS_EX_TRANSPARENT) while unlocked so
  desktop clicks underneath it are not intercepted.
* Nothing in this module swaps audio devices or grabs exclusive input.
"""

from __future__ import annotations

import ctypes
import io
import logging
import sys
import threading
import time
from typing import Optional

from .session import CapturedFrame, WindowInfo

log = logging.getLogger("pocketwin.win")

_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

    _user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    _user32.SendInput.restype = wintypes.UINT
    _user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    _user32.MapVirtualKeyW.restype = wintypes.UINT
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _user32.GetClientRect.restype = wintypes.BOOL
    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(_POINT)]
    _user32.ClientToScreen.restype = wintypes.BOOL
    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = wintypes.LONG
    _user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetWindow.restype = wintypes.HWND
    _ENUM_WINDOWS_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_ENUM_WINDOWS_PROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    _user32.SetWindowLongW.restype = wintypes.LONG
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.SetLayeredWindowAttributes.argtypes = [
        wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD,
    ]
    _user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    _user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _user32.PrintWindow.restype = wintypes.BOOL
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL
    _user32.BringWindowToTop.argtypes = [wintypes.HWND]
    _user32.BringWindowToTop.restype = wintypes.BOOL
    _user32.SetFocus.argtypes = [wintypes.HWND]
    _user32.SetFocus.restype = wintypes.HWND
    _user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    _user32.AttachThreadInput.restype = wintypes.BOOL
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.GetClipCursor.argtypes = [ctypes.POINTER(_RECT)]
    _user32.GetClipCursor.restype = wintypes.BOOL
    _user32.ClipCursor.argtypes = [ctypes.POINTER(_RECT)]
    _user32.ClipCursor.restype = wintypes.BOOL
    _user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    _user32.SetCursorPos.restype = wintypes.BOOL
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_void_p]
    _user32.keybd_event.restype = None
    _kernel32.GetCurrentThreadId.argtypes = []
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.GetDIBits.argtypes = [
        wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
    ]
    _gdi32.GetDIBits.restype = ctypes.c_int

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
LWA_ALPHA = 0x00000002
PW_RENDERFULLCONTENT = 0x00000002

_OPENCV_SINGLE_THREAD = False
SW_RESTORE = 9
VK_MENU = 0x12
GW_OWNER = 4

_EXTENDED_KEYS = {
    0xA3,  # VK_RCONTROL
    0xA5,  # VK_RMENU
    0x2D,  # VK_INSERT
    0x2E,  # VK_DELETE
    0x24,  # VK_HOME
    0x23,  # VK_END
    0x21,  # VK_PRIOR
    0x22,  # VK_NEXT
    0x25,  # VK_LEFT
    0x26,  # VK_UP
    0x27,  # VK_RIGHT
    0x28,  # VK_DOWN
    0x90,  # VK_NUMLOCK
    0x6F,  # VK_DIVIDE
    0x2C,  # VK_SNAPSHOT
    0x5B,  # VK_LWIN
    0x5C,  # VK_RWIN
    0x5D,  # VK_APPS
}

_BUTTON_FLAGS = {
    (0, True): MOUSEEVENTF_LEFTDOWN,
    (0, False): MOUSEEVENTF_LEFTUP,
    (1, True): MOUSEEVENTF_RIGHTDOWN,
    (1, False): MOUSEEVENTF_RIGHTUP,
    (2, True): MOUSEEVENTF_MIDDLEDOWN,
    (2, False): MOUSEEVENTF_MIDDLEUP,
}


def fit_size(width: int, height: int, target_width: int, target_height: int) -> tuple[int, int]:
    """Fit a captured client area inside the stream target (never upscale)."""
    width = max(1, int(width))
    height = max(1, int(height))
    scale = min(target_width / width, target_height / height, 1.0)
    if scale >= 1.0:
        return width, height
    return max(2, int(round(width * scale))), max(2, int(round(height * scale)))


def _client_size(hwnd: int) -> tuple[int, int]:
    rect = _RECT()
    if not _user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return 0, 0
    return max(0, rect.right - rect.left), max(0, rect.bottom - rect.top)


def _client_origin(hwnd: int) -> Optional[tuple[int, int]]:
    point = _POINT(0, 0)
    if not _user32.ClientToScreen(hwnd, ctypes.byref(point)):
        return None
    return point.x, point.y


def _window_title(hwnd: int) -> str:
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def _window_class(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buffer, 256)
    return buffer.value


class _WindowsInputSink:
    """Sends validated phone input to Windows through SendInput."""

    def __init__(self, backend: "WindowsBackend") -> None:
        self._backend = backend
        self._lock = threading.Lock()

    def _send(self, inp: _INPUT) -> bool:
        sent = _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        if sent != 1:
            log.warning("SendInput failed (error %s)", ctypes.get_last_error())
            return False
        return True

    def key(self, vk: int, down: bool) -> None:
        with self._lock:
            self._backend.prepare_input()
            inp = _INPUT()
            inp.type = INPUT_KEYBOARD
            flags = 0
            if not down:
                flags |= KEYEVENTF_KEYUP
            if vk in _EXTENDED_KEYS:
                flags |= KEYEVENTF_EXTENDEDKEY
            scan = _user32.MapVirtualKeyW(vk, 0) & 0xFF
            inp.union.ki = _KEYBDINPUT(vk, scan, flags, 0, 0)
            self._send(inp)

    def _mouse_flags_for_button(self, button: Optional[int], down: Optional[bool]) -> int:
        if button is None or down is None:
            return 0
        return _BUTTON_FLAGS.get((button, down), 0)

    def mouse_absolute(
        self, x: float, y: float, button: Optional[int], down: Optional[bool]
    ) -> None:
        with self._lock:
            self._backend.prepare_input()
            hwnd = self._backend.bound_hwnd
            if hwnd:
                width, height = _client_size(hwnd)
                origin = _client_origin(hwnd)
                if width <= 0 or height <= 0 or origin is None:
                    return
                sx = origin[0] + min(width - 1, max(0, int(round(x * (width - 1)))))
                sy = origin[1] + min(height - 1, max(0, int(round(y * (height - 1)))))
            else:
                vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
                vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
                vw = _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
                vh = _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
                sx = vx + int(round(x * max(0, vw - 1)))
                sy = vy + int(round(y * max(0, vh - 1)))

            vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
            vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
            vw = max(1, _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
            vh = max(1, _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
            nx = int(round((sx - vx) * 65535 / max(1, vw - 1)))
            ny = int(round((sy - vy) * 65535 / max(1, vh - 1)))
            nx = min(65535, max(0, nx))
            ny = min(65535, max(0, ny))

            flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
            flags |= self._mouse_flags_for_button(button, down)
            inp = _INPUT()
            inp.type = INPUT_MOUSE
            inp.union.mi = _MOUSEINPUT(nx, ny, 0, flags, 0, 0)
            self._send(inp)

    def mouse_relative(
        self, dx: int, dy: int, button: Optional[int], down: Optional[bool]
    ) -> None:
        with self._lock:
            self._backend.prepare_input()
            flags = MOUSEEVENTF_MOVE
            flags |= self._mouse_flags_for_button(button, down)
            inp = _INPUT()
            inp.type = INPUT_MOUSE
            inp.union.mi = _MOUSEINPUT(int(dx), int(dy), 0, flags, 0, 0)
            self._send(inp)

    def wheel(self, delta: int) -> None:
        with self._lock:
            self._backend.prepare_input()
            inp = _INPUT()
            inp.type = INPUT_MOUSE
            inp.union.mi = _MOUSEINPUT(0, 0, ctypes.c_ulong(int(delta) & 0xFFFFFFFF).value, MOUSEEVENTF_WHEEL, 0, 0)
            self._send(inp)


class WindowsBackend:
    backend_name = "windows-mss"

    def __init__(self, hide_on_pc: bool = False, lock_input: bool = False) -> None:
        if not _IS_WINDOWS:
            raise RuntimeError("WindowsBackend is only available on Windows")
        self._sink = _WindowsInputSink(self)
        self._lock = threading.RLock()
        self._bound_hwnd: Optional[int] = None
        self._hide_on_pc = bool(hide_on_pc)
        # Input lock: bring the bound game to the foreground and clip the real
        # pointer to its client area. The session turns this on/off from the
        # phone's lock button; it is off unless requested so the PC desktop
        # remains untouched for callers that never ask for a lock.
        self._lock_input = bool(lock_input)
        self._return_foreground: Optional[int] = None
        self._clip_active = False
        # hwnd -> original GWL_EXSTYLE. Only windows whose style the bridge
        # changed are recorded, so restore always puts the game back exactly as
        # it was found.
        self._hidden_windows: dict[int, int] = {}
        self._sct = None
        self._capture_lock = threading.RLock()
        self._pw_surface: Optional[dict] = None
        self._closed = False
        try:
            # Per-monitor DPI aware so client rectangles match physical pixels.
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

    @property
    def bound_hwnd(self) -> Optional[int]:
        return self._bound_hwnd

    @property
    def hide_on_pc(self) -> bool:
        return self._hide_on_pc

    @property
    def input_lock_engaged(self) -> bool:
        return self._bound_hwnd is not None and self._clip_active

    def input_sink(self):
        return self._sink

    # --------------------------------------------------------------- input lock
    def _set_foreground(self, hwnd: int) -> bool:
        """Bring ``hwnd`` to the foreground using the AttachThreadInput dance."""
        if not hwnd or not _user32.IsWindow(hwnd):
            return False
        if _user32.GetForegroundWindow() == hwnd:
            return True
        current_tid = _kernel32.GetCurrentThreadId()
        foreground = _user32.GetForegroundWindow()
        foreground_tid = (
            _user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
        )
        target_tid = _user32.GetWindowThreadProcessId(hwnd, None)
        attached: list[int] = []
        for tid in (foreground_tid, target_tid):
            if tid and tid != current_tid and tid not in attached:
                if _user32.AttachThreadInput(current_tid, tid, True):
                    attached.append(tid)
        try:
            if _user32.IsIconic(hwnd):
                _user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                _user32.ShowWindow(hwnd, 5)  # SW_SHOW
            ok = bool(_user32.SetForegroundWindow(hwnd))
            _user32.BringWindowToTop(hwnd)
            _user32.SetFocus(hwnd)
        finally:
            for tid in attached:
                _user32.AttachThreadInput(current_tid, tid, False)
        if not ok and _user32.GetForegroundWindow() != hwnd:
            # Windows can refuse foreground changes from a background process;
            # a synthetic Alt tap clears the foreground lock so the retry works.
            _user32.keybd_event(VK_MENU, 0, 0, None)
            _user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, None)
            ok = bool(_user32.SetForegroundWindow(hwnd))
            _user32.BringWindowToTop(hwnd)
            _user32.SetFocus(hwnd)
        return bool(ok) or _user32.GetForegroundWindow() == hwnd

    def _apply_clip(self, hwnd: int) -> None:
        width, height = _client_size(hwnd)
        origin = _client_origin(hwnd)
        if width <= 0 or height <= 0 or origin is None:
            return
        left, top = origin
        rect = _RECT(left, top, left + width - 1, top + height - 1)
        if _user32.ClipCursor(ctypes.byref(rect)):
            self._clip_active = True

    def _release_clip(self) -> bool:
        was_active = self._clip_active
        if was_active:
            ok = _user32.ClipCursor(None)
            self._clip_active = False
            if self._bound_hwnd is not None:
                # Free the real cursor to wherever it currently sits.
                cursor = _POINT()
                if _user32.GetCursorPos(ctypes.byref(cursor)):
                    _user32.SetCursorPos(cursor.x, cursor.y)
            log.info(
                "Released pointer clip (ClipCursor ok=%s, error=%s)",
                bool(ok),
                ctypes.get_last_error(),
            )
        return was_active

    def _find_other_window(self, exclude_hwnd: int) -> Optional[int]:
        """Find a visible, non-minimized application window other than the game."""
        exclude_pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(exclude_hwnd, ctypes.byref(exclude_pid))
        candidate: Optional[int] = None

        def callback(hwnd, _lparam):
            nonlocal candidate
            try:
                if int(hwnd) == exclude_hwnd or not _user32.IsWindowVisible(hwnd):
                    return True
                if _user32.IsIconic(hwnd):
                    return True
                ex_style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                if ex_style & WS_EX_TOOLWINDOW:
                    return True
                pid = wintypes.DWORD(0)
                _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == exclude_pid.value:
                    return True
                if not _window_title(hwnd):
                    return True
                width, height = _client_size(hwnd)
                if width < 160 or height < 120:
                    return True
                candidate = int(hwnd)
                return False
            except Exception:
                return True

        proc = _ENUM_WINDOWS_PROC(callback)
        _user32.EnumWindows(proc, 0)
        return candidate

    def _restore_foreground(self, exclude_hwnd: Optional[int] = None) -> None:
        game_hwnd = exclude_hwnd or self._bound_hwnd
        previous = self._return_foreground
        self._return_foreground = None
        if previous and previous != game_hwnd:
            if (
                _user32.IsWindow(previous)
                and _user32.IsWindowVisible(previous)
                and not _user32.IsIconic(previous)
            ):
                self._set_foreground(previous)
                return
        if game_hwnd and _user32.IsWindow(game_hwnd):
            if _user32.GetForegroundWindow() == game_hwnd:
                # No saved previous window (the game was already foreground when
                # the lock engaged). Move focus to another visible app so the
                # game stops capturing/clipping the pointer before we release it.
                candidate = self._find_other_window(game_hwnd)
                if candidate is not None:
                    ok = self._set_foreground(candidate)
                    log.info(
                        "Restored focus away from game to hwnd=%s title=%r ok=%s fg=%s",
                        candidate,
                        _window_title(candidate),
                        ok,
                        _user32.GetForegroundWindow(),
                    )
                else:
                    log.info("No other visible window to restore focus to")

    def prepare_input(self) -> None:
        """Re-assert the game foreground and pointer clip before phone input."""
        with self._lock:
            hwnd = self._bound_hwnd
            if not self._lock_input or not hwnd:
                return
            if not _user32.IsWindow(hwnd):
                return
            if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
                self._release_clip()
                return
            if self._return_foreground is None:
                foreground = _user32.GetForegroundWindow()
                if foreground and foreground != hwnd:
                    self._return_foreground = int(foreground)
            self._set_foreground(hwnd)
            self._apply_clip(hwnd)

    def set_input_lock(self, locked: bool) -> None:
        with self._lock:
            self._lock_input = bool(locked)
            log.info("Input lock %s", "on" if self._lock_input else "off")
            hwnd = self._bound_hwnd
            if self._lock_input:
                if hwnd:
                    self._apply_hidden_style(hwnd)
                self.prepare_input()
            else:
                self._restore_foreground()
                self._release_clip()
                if hwnd:
                    self._apply_hidden_style(hwnd)

    # ------------------------------------------------------- hidden on desktop
    def _hide_window(self, hwnd: int) -> bool:
        """Make a game window invisible on the PC desktop without stopping it.

        Setting WS_EX_LAYERED and an alpha of 1/255 leaves the swap chain
        rendering and the window hit-testable (so the shared PC cursor and
        physical hardware mouse still work when moved over where the game is),
        while Desktop Duplication sees only the desktop underneath. Capture
        while hidden uses PrintWindow(PW_RENDERFULLCONTENT) instead of mss.
        """
        if hwnd in self._hidden_windows:
            return True
        ex_style = int(_user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
        if ex_style & WS_EX_LAYERED:
            # Already layered (custom transparency or another tool's overlay):
            # leave its style alone rather than risk corrupting it.
            return False
        updated = int(_user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_LAYERED))
        if not updated and not (ex_style | WS_EX_LAYERED):
            return False
        if not _user32.SetLayeredWindowAttributes(hwnd, 0, 1, LWA_ALPHA):
            # Best effort roll back if the layered attributes could not be set.
            _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style)
            return False
        self._hidden_windows[hwnd] = ex_style
        self._apply_hidden_style(hwnd)
        return True

    def _apply_hidden_style(self, hwnd: int) -> None:
        """Make a hidden game click-through while PC input is unlocked.

        Locked: the alpha-1 window stays hit-testable so the clipped pointer
        clicks the game. Unlocked: WS_EX_TRANSPARENT lets the desktop receive
        clicks even underneath the invisible game rectangle.
        """
        original = self._hidden_windows.get(hwnd)
        if original is None or not _user32.IsWindow(hwnd):
            return
        style = original | WS_EX_LAYERED
        if not self._lock_input:
            style |= WS_EX_TRANSPARENT
        if int(_user32.GetWindowLongW(hwnd, GWL_EXSTYLE)) != style:
            _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
            _user32.SetWindowPos(
                hwnd, None, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )

    def _restore_window(self, hwnd: int) -> None:
        ex_style = self._hidden_windows.pop(hwnd, None)
        if ex_style is None:
            return
        try:
            if _user32.IsWindow(hwnd):
                _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style)
        except Exception:
            log.debug("Could not restore window style", exc_info=True)

    # ------------------------------------------------------------------ window
    def find_window(self, pid: int) -> Optional[WindowInfo]:
        if not _IS_WINDOWS:
            return None
        best: Optional[WindowInfo] = None
        best_area = 0
        target_pid = int(pid)

        def callback(hwnd, _lparam):
            nonlocal best, best_area
            try:
                if not _user32.IsWindowVisible(hwnd):
                    return True
                owner_pid = wintypes.DWORD(0)
                _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
                if owner_pid.value != target_pid:
                    return True
                ex_style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                if ex_style & WS_EX_TOOLWINDOW:
                    return True
                if _user32.GetWindow(hwnd, GW_OWNER) and _window_title(hwnd) == "":
                    return True
                width, height = _client_size(hwnd)
                if width < 160 or height < 120:
                    return True
                area = width * height
                if area > best_area:
                    class_name = _window_class(hwnd).lower()
                    best = WindowInfo(
                        hwnd=int(hwnd),
                        title=_window_title(hwnd),
                        client_width=width,
                        client_height=height,
                        is_unity="unity" in class_name,
                    )
                    best_area = area
            except Exception:
                log.exception("Window enumeration callback failed")
            return True

        proc = _ENUM_WINDOWS_PROC(callback)
        _user32.EnumWindows(proc, 0)
        return best

    def window_valid(self, window: WindowInfo) -> bool:
        if not _IS_WINDOWS:
            return False
        if not _user32.IsWindow(window.hwnd) or not _user32.IsWindowVisible(window.hwnd):
            return False
        width, height = _client_size(window.hwnd)
        return width >= 64 and height >= 64

    def bind(self, window: Optional[WindowInfo]) -> None:
        with self._lock:
            if self._bound_hwnd and (window is None or window.hwnd != self._bound_hwnd):
                self._release_clip()
                self._restore_foreground()
                self._restore_window(self._bound_hwnd)
            self._bound_hwnd = window.hwnd if window is not None else None
            if window is not None:
                if self._hide_on_pc:
                    self._hide_window(window.hwnd)
                if self._lock_input:
                    self.prepare_input()

    def unbind(self) -> None:
        with self._lock:
            bound = self._bound_hwnd
            self._restore_foreground(exclude_hwnd=bound)
            if bound:
                self._restore_window(bound)
            self._release_clip()
            self._bound_hwnd = None

    # ----------------------------------------------------------------- capture
    def _ensure_grabber(self):
        if self._sct is None:
            import mss  # lazy import so non-Windows callers are unaffected

            self._sct = mss.mss()
        return self._sct

    def _release_pw_surface_locked(self) -> None:
        surface = self._pw_surface
        self._pw_surface = None
        if not surface:
            return
        hdc = surface.get("hdc")
        bitmap = surface.get("bitmap")
        old = surface.get("old")
        try:
            if hdc and old:
                _gdi32.SelectObject(hdc, old)
        except Exception:
            pass
        try:
            if bitmap:
                _gdi32.DeleteObject(bitmap)
        except Exception:
            pass
        try:
            if hdc:
                _gdi32.DeleteDC(hdc)
        except Exception:
            pass

    def _pw_surface_for(self, hwnd: int, width: int, height: int) -> Optional[dict]:
        """Keep one persistent 32-bit top-down DIB for PrintWindow.

        The old implementation created a compatible bitmap, a DC and an 8 MB
        Python buffer for every single frame, then copied the pixels twice.
        A persistent DIBSection lets PrintWindow draw straight into memory that
        NumPy/OpenCV can wrap without copying.
        """
        surface = self._pw_surface
        if surface and (
            surface["hwnd"] != hwnd
            or surface["width"] != width
            or surface["height"] != height
        ):
            self._release_pw_surface_locked()
            surface = None
        if surface:
            return surface
        screen_dc = _user32.GetDC(0)
        if not screen_dc:
            return None
        hdc = None
        bitmap = None
        old = None
        try:
            info = _BITMAPINFO()
            info.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            info.bmiHeader.biWidth = width
            info.bmiHeader.biHeight = -height  # top-down DIB
            info.bmiHeader.biPlanes = 1
            info.bmiHeader.biBitCount = 32
            info.bmiHeader.biCompression = 0  # BI_RGB
            bits = ctypes.c_void_p()
            bitmap = _gdi32.CreateDIBSection(
                screen_dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0
            )
            if not bitmap or not bits.value:
                raise RuntimeError("CreateDIBSection failed")
            hdc = _gdi32.CreateCompatibleDC(screen_dc)
            if not hdc:
                raise RuntimeError("CreateCompatibleDC failed")
            old = _gdi32.SelectObject(hdc, bitmap)
            if not old:
                raise RuntimeError("SelectObject failed")
            import numpy as np

            raw = (ctypes.c_ubyte * (width * height * 4)).from_address(bits.value)
            view = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 4)
            surface = {
                "hwnd": int(hwnd),
                "width": int(width),
                "height": int(height),
                "hdc": hdc,
                "bitmap": bitmap,
                "old": old,
                "bits": bits,
                "raw": raw,
                "view": view,
            }
            self._pw_surface = surface
            return surface
        except Exception:
            log.debug("Could not create PrintWindow surface", exc_info=True)
            if hdc and old:
                _gdi32.SelectObject(hdc, old)
            if bitmap:
                _gdi32.DeleteObject(bitmap)
            if hdc:
                _gdi32.DeleteDC(hdc)
            return None
        finally:
            _user32.ReleaseDC(0, screen_dc)

    def _encode_frame(
        self,
        view,
        width: int,
        height: int,
        target_width: int,
        target_height: int,
        quality: int,
    ) -> Optional[bytes]:
        """Resize + JPEG-encode a contiguous BGRA frame as fast as possible.

        OpenCV's C++ resize/encoder takes ~4-8 ms at 1080p -> 720p versus
        ~30-40 ms for Pillow's Python-heavy resize + JPEG path. Pillow stays
        as a fallback when OpenCV is unavailable.
        """
        quality = max(20, min(95, int(quality)))
        out_w, out_h = fit_size(width, height, target_width, target_height)
        try:
            import cv2

            global _OPENCV_SINGLE_THREAD
            if not _OPENCV_SINGLE_THREAD:
                # Encoding one 720p frame is already ~4 ms; extra OpenCV
                # worker threads only add latency and steal CPU from the game.
                try:
                    cv2.setNumThreads(1)
                except Exception:
                    pass
                _OPENCV_SINGLE_THREAD = True
            if (out_w, out_h) != (width, height):
                resized = cv2.resize(view, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
            else:
                resized = view
            bgr = cv2.cvtColor(resized, cv2.COLOR_BGRA2BGR)
            ok, encoded = cv2.imencode(
                ".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality]
            )
            if ok:
                return encoded.tobytes()
        except Exception:
            log.debug("OpenCV frame encode unavailable; falling back to Pillow", exc_info=True)
        try:
            from PIL import Image

            # BGRX/BGRA raw view -> RGB image, then resize + JPEG with Pillow.
            image = Image.frombuffer(
                "RGB", (width, height), view, "raw", "BGRX", 0, 1
            )
            if (out_w, out_h) != (width, height):
                image = image.resize((out_w, out_h), Image.Resampling.BILINEAR)
            buf = io.BytesIO()
            image.save(buf, "JPEG", quality=quality, subsampling=1, optimize=False)
            return buf.getvalue()
        except Exception:
            log.debug("Frame encode failed", exc_info=True)
            return None

    def capture(
        self, window: WindowInfo, target_width: int, target_height: int, quality: int
    ) -> Optional[CapturedFrame]:
        if not _IS_WINDOWS:
            return None
        hwnd = window.hwnd
        if not _user32.IsWindow(hwnd) or not _user32.IsWindowVisible(hwnd):
            return None
        if _user32.IsIconic(hwnd):
            return None
        width, height = _client_size(hwnd)
        origin = _client_origin(hwnd)
        if width <= 0 or height <= 0 or origin is None:
            return None
        started = time.perf_counter()
        with self._lock:
            hidden = hwnd in self._hidden_windows
        # Keep capture off the input lock so phone clicks/keys never wait for
        # a PrintWindow/JPEG encode, and persist the DIB across frames.
        with self._capture_lock:
            if self._closed:
                return None
            try:
                if hidden:
                    # Desktop Duplication only sees the desktop when the game
                    # window is hidden with layered alpha; PrintWindow still
                    # reads the live swap chain from the hidden window.
                    surface = self._pw_surface_for(hwnd, width, height)
                    if surface is None:
                        return None
                    if not _user32.PrintWindow(hwnd, surface["hdc"], PW_RENDERFULLCONTENT):
                        return None
                    view = surface["view"]
                else:
                    grabber = self._ensure_grabber()
                    shot = grabber.grab(
                        {
                            "left": origin[0],
                            "top": origin[1],
                            "width": width,
                            "height": height,
                        }
                    )
                    import numpy as np

                    view = np.asarray(shot)
            except Exception:
                log.debug("Screen grab failed", exc_info=True)
                return None
            jpeg = self._encode_frame(
                view, width, height, target_width, target_height, quality
            )
            if jpeg is None:
                return None
            out_w, out_h = fit_size(width, height, target_width, target_height)
        return CapturedFrame(
            jpeg=jpeg,
            width=out_w,
            height=out_h,
            capture_ms=(time.perf_counter() - started) * 1000.0,
            timestamp_ms=int(time.time() * 1000) & 0xFFFFFFFF,
        )

    def status(self, text: str, width: int, height: int, quality: int) -> CapturedFrame:
        from .status import make_status_frame

        return make_status_frame(text, width, height, quality, subtitle="PocketWin Next")

    def close(self) -> None:
        with self._capture_lock:
            self._closed = True
            self._release_pw_surface_locked()
        with self._lock:
            bound = self._bound_hwnd
            self._restore_foreground(exclude_hwnd=bound)
            if bound:
                self._restore_window(bound)
            for hwnd in list(self._hidden_windows):
                self._restore_window(hwnd)
            self._release_clip()
            self._bound_hwnd = None
            with self._capture_lock:
                if self._sct is not None:
                    try:
                        self._sct.close()
                    except Exception:
                        pass
                    self._sct = None


class _UnavailableSink:
    """Non-Windows placeholder; real input is only injected on the PC."""

    def _raise(self) -> None:
        raise RuntimeError("Input injection is only available on Windows.")

    def key(self, vk: int, down: bool) -> None:
        self._raise()

    def mouse_absolute(self, x, y, button, down) -> None:
        self._raise()

    def mouse_relative(self, dx, dy, button, down) -> None:
        self._raise()

    def wheel(self, delta: int) -> None:
        self._raise()


class UnavailableBackend:
    """Keeps the bridge importable on non-Windows hosts (CI, dev laptops)."""

    backend_name = "unavailable"

    def __init__(self) -> None:
        self._sink = _UnavailableSink()

    def find_window(self, pid: int) -> Optional[WindowInfo]:
        return None

    def window_valid(self, window: WindowInfo) -> bool:
        return False

    def capture(self, window, target_width, target_height, quality):
        raise RuntimeError("Game streaming capture is only available on Windows.")

    def status(self, text, width, height, quality) -> CapturedFrame:
        from .status import make_status_frame

        return make_status_frame(text, width, height, quality, subtitle="PocketWin Next")

    def bind(self, window: Optional[WindowInfo]) -> None:
        return None

    def unbind(self) -> None:
        return None

    def close(self) -> None:
        return None

    def input_sink(self):
        return self._sink

    def set_input_lock(self, locked: bool) -> None:
        return None


def create_backend(hide_on_pc: bool = False, lock_input: bool = False):
    if _IS_WINDOWS:
        return WindowsBackend(hide_on_pc=hide_on_pc, lock_input=lock_input)
    return UnavailableBackend()
