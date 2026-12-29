"""Windows capture + SendInput backend for PocketWin Next sessions.

Design notes
------------
* Capture reads the game window's client area with Desktop Duplication via
  ``mss``. The game stays a normal visible foreground window; nothing is
  cloaked, moved or resized.
* The pointer is the real shared system cursor. Phone moves are clamped to
  the game client area and sent as absolute virtual-desktop coordinates, so
  the PC mouse and phone touch drive the same cursor.
* Keyboard events are injected with both virtual-key and scan codes so Unity
  and Raw Input games see them.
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
            flags = MOUSEEVENTF_MOVE
            flags |= self._mouse_flags_for_button(button, down)
            inp = _INPUT()
            inp.type = INPUT_MOUSE
            inp.union.mi = _MOUSEINPUT(int(dx), int(dy), 0, flags, 0, 0)
            self._send(inp)

    def wheel(self, delta: int) -> None:
        with self._lock:
            inp = _INPUT()
            inp.type = INPUT_MOUSE
            inp.union.mi = _MOUSEINPUT(0, 0, ctypes.c_ulong(int(delta) & 0xFFFFFFFF).value, MOUSEEVENTF_WHEEL, 0, 0)
            self._send(inp)


class WindowsBackend:
    backend_name = "windows-mss"

    def __init__(self) -> None:
        if not _IS_WINDOWS:
            raise RuntimeError("WindowsBackend is only available on Windows")
        self._sink = _WindowsInputSink(self)
        self._lock = threading.RLock()
        self._bound_hwnd: Optional[int] = None
        self._sct = None
        try:
            # Per-monitor DPI aware so client rectangles match physical pixels.
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

    @property
    def bound_hwnd(self) -> Optional[int]:
        return self._bound_hwnd

    def input_sink(self):
        return self._sink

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
            self._bound_hwnd = window.hwnd if window is not None else None

    def unbind(self) -> None:
        with self._lock:
            self._bound_hwnd = None

    # ----------------------------------------------------------------- capture
    def _ensure_grabber(self):
        if self._sct is None:
            import mss  # lazy import so non-Windows callers are unaffected

            self._sct = mss.mss()
        return self._sct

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
            try:
                grabber = self._ensure_grabber()
                shot = grabber.grab(
                    {
                        "left": origin[0],
                        "top": origin[1],
                        "width": width,
                        "height": height,
                    }
                )
            except Exception:
                log.debug("Screen grab failed", exc_info=True)
                return None
            try:
                from PIL import Image

                image = Image.frombytes("RGB", shot.size, shot.rgb)
                scale = min(target_width / width, target_height / height, 1.0)
                if scale < 1.0:
                    out_w = max(2, int(round(width * scale)))
                    out_h = max(2, int(round(height * scale)))
                    image = image.resize((out_w, out_h), Image.Resampling.BILINEAR)
                else:
                    out_w, out_h = width, height
                buf = io.BytesIO()
                image.save(
                    buf,
                    "JPEG",
                    quality=max(20, min(95, int(quality))),
                    subsampling=1,
                    optimize=False,
                )
            except Exception:
                log.debug("Frame encode failed", exc_info=True)
                return None
        return CapturedFrame(
            jpeg=buf.getvalue(),
            width=out_w,
            height=out_h,
            capture_ms=(time.perf_counter() - started) * 1000.0,
            timestamp_ms=int(time.time() * 1000) & 0xFFFFFFFF,
        )

    def status(self, text: str, width: int, height: int, quality: int) -> CapturedFrame:
        from .status import make_status_frame

        return make_status_frame(text, width, height, quality, subtitle="PocketWin Next")

    def close(self) -> None:
        with self._lock:
            self._bound_hwnd = None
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


def create_backend():
    if _IS_WINDOWS:
        return WindowsBackend()
    return UnavailableBackend()
