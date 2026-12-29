"""PocketWin Wi-Fi GPU Bridge Server (PWG1 binary TCP protocol).

Runs on a Windows PC with a discrete GPU (e.g. RTX 2060), accepts connections
from the PocketWin iOS app over Wi-Fi/Tailscale, launches the target Unity/Win32
game on the host GPU, captures the game window/screen (dxcam/mss + OpenCV JPEG),
streams frames to the iPhone, and relays keyboard/mouse input back.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import socket
import struct
import subprocess
import threading
import time
from typing import Optional

import cv2
import mss
import numpy as np

MAGIC = b"PWG1"
HEADER_FMT = "!4sBI"  # magic (4), msg_type (1), length (4)
HEADER_SIZE = struct.calcsize(HEADER_FMT)

MSG_HELLO = 0x01
MSG_PING = 0x02
MSG_PONG = 0x03
MSG_LAUNCH_GAME = 0x10
MSG_STOP_GAME = 0x11
MSG_STATUS = 0x12
MSG_FRAME = 0x20
MSG_AUDIO = 0x21
MSG_INPUT_KEY = 0x30
MSG_INPUT_MOUSE = 0x31
MSG_GPU_CMD_BATCH = 0x40
MSG_ERROR = 0x7F


def pack_packet(msg_type: int, payload: bytes = b"") -> bytes:
    return struct.pack(HEADER_FMT, MAGIC, msg_type, len(payload)) + payload


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Socket closed while reading packet")
        buf.extend(chunk)
    return bytes(buf)


def recv_packet(sock: socket.socket) -> tuple[int, bytes]:
    hdr = recv_exact(sock, HEADER_SIZE)
    magic, msg_type, length = struct.unpack(HEADER_FMT, hdr)
    if magic != MAGIC:
        raise ValueError(f"Invalid PWG1 magic: {magic!r}")
    if length > 32 * 1024 * 1024:
        raise ValueError(f"Packet too large: {length}")
    payload = recv_exact(sock, length) if length else b""
    return msg_type, payload


def detect_gpu_info() -> dict:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            text=True,
            timeout=3,
        ).strip()
        if out:
            name, mem = [x.strip() for x in out.splitlines()[0].split(",", 1)]
            return {"gpuName": name, "vramMB": int(mem)}
    except Exception:
        pass
    return {"gpuName": "Host GPU (DXGI)", "vramMB": 0}


def get_host_ips() -> dict:
    ips = {"lanIP": "127.0.0.1", "tailscaleIP": ""}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips["lanIP"] = s.getsockname()[0]
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            if addr.startswith("100."):
                ips["tailscaleIP"] = addr
            elif addr.startswith(("192.168.", "10.", "172.")) and ips["lanIP"] == "127.0.0.1":
                ips["lanIP"] = addr
    except Exception:
        pass
    return ips


class FrameCapturer:
    """Captures host GPU output via dxcam when available, falling back to mss."""

    def __init__(self, target_width: int = 1280, target_height: int = 720, quality: int = 70):
        self.target_width = target_width
        self.target_height = target_height
        self.quality = quality
        self.backend = "mss"
        self._dxcam = None
        self._sct = None
        self._region: Optional[tuple[int, int, int, int]] = None

        try:
            import dxcam  # type: ignore

            cam = dxcam.create(output_color="BGR")
            if cam is not None:
                self._dxcam = cam
                self.backend = "dxcam"
        except Exception:
            self._dxcam = None

    def set_window_region(self, region: Optional[tuple[int, int, int, int]]) -> None:
        self._region = region

    def grab_jpeg(self) -> tuple[bytes, float]:
        t0 = time.perf_counter()
        frame = None
        if self._dxcam is not None:
            try:
                frame = self._dxcam.grab(region=self._region)
            except Exception:
                frame = None

        if frame is None:
            if self._sct is None:
                self._sct = mss.mss()
            if self._region:
                l, t, r, b = self._region
                mon = {"left": l, "top": t, "width": max(1, r - l), "height": max(1, b - t)}
            else:
                mon = self._sct.monitors[1]
            shot = np.array(self._sct.grab(mon))
            frame = cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)

        if frame.shape[1] != self.target_width or frame.shape[0] != self.target_height:
            frame = cv2.resize(frame, (self.target_width, self.target_height), interpolation=cv2.INTER_LINEAR)

        ok, enc = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(self.quality)])
        if not ok:
            raise RuntimeError("JPEG encode failed")
        gpu_ms = (time.perf_counter() - t0) * 1000.0
        return enc.tobytes(), gpu_ms


def find_game_window(pid: Optional[int]) -> Optional[tuple[int, tuple[int, int, int, int]]]:
    if not pid:
        return None
    try:
        import win32gui  # type: ignore
        import win32process  # type: ignore

        found = []

        def cb(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return True
            _, win_pid = win32process.GetWindowThreadProcessId(hwnd)
            if win_pid == pid:
                rect = win32gui.GetWindowRect(hwnd)
                w = rect[2] - rect[0]
                h = rect[3] - rect[1]
                if w > 100 and h > 100:
                    cls = win32gui.GetClassName(hwnd)
                    is_unity = 1 if cls == "UnityWndClass" else 0
                    found.append((is_unity, w * h, hwnd, rect))
            return True

        win32gui.EnumWindows(cb, None)
        if not found:
            return None
        found.sort(key=lambda item: (item[0], item[1]), reverse=True)
        _, _, hwnd, rect = found[0]
        return hwnd, rect
    except Exception:
        return None


def find_game_window_rect(pid: Optional[int]) -> Optional[tuple[int, int, int, int]]:
    win = find_game_window(pid)
    return win[1] if win else None


def cloak_game_window(hwnd: int) -> bool:
    """Hide game window from the PC desktop while keeping GPU rendering and input active.

    Uses WS_EX_TOOLWINDOW (no taskbar/Alt+Tab) and WS_EX_LAYERED alpha=1 (0.4% opacity,
    visually invisible on monitor while keeping DWM compositing live for PrintWindow),
    pushed to HWND_BOTTOM initially. Omits WS_EX_NOACTIVATE / WS_EX_TRANSPARENT so
    Unity.InputSystem can receive focus and real SendInput clicks/keys.
    """
    try:
        user32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        LWA_ALPHA = 0x00000002
        HWND_BOTTOM = 1
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040

        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        desired = (ex_style | WS_EX_TOOLWINDOW | WS_EX_LAYERED) & ~(WS_EX_NOACTIVATE | WS_EX_TRANSPARENT)
        if desired != ex_style:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, desired)
        user32.SetLayeredWindowAttributes(hwnd, 0, 1, LWA_ALPHA)
        user32.SetWindowPos(
            hwnd,
            HWND_BOTTOM,
            0,
            0,
            0,
            0,
            SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
        return True
    except Exception:
        return False


def capture_window_printwindow(hwnd: int) -> Optional[np.ndarray]:
    """Capture a window's full GPU-rendered content even when cloaked behind desktop."""
    try:
        import win32gui  # type: ignore
        import win32ui  # type: ignore

        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width = right - left
        height = bottom - top
        if width <= 0 or height <= 0:
            return None

        hwnd_dc = win32gui.GetWindowDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(bitmap)
        try:
            PW_RENDERFULLCONTENT = 2
            ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), PW_RENDERFULLCONTENT)
            if not ok:
                return None
            bmp_bits = bitmap.GetBitmapBits(True)
            img = np.frombuffer(bmp_bits, dtype=np.uint8).reshape((height, width, 4))
            return cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
        finally:
            win32gui.DeleteObject(bitmap.GetHandle())
            save_dc.DeleteDC()
            mfc_dc.DeleteDC()
            win32gui.ReleaseDC(hwnd, hwnd_dc)
    except Exception:
        return None


def make_status_frame(width: int, height: int, text: str, quality: int = 70) -> tuple[bytes, float]:
    t0 = time.perf_counter()
    canvas = np.zeros((height, width, 3), dtype=np.uint8)
    canvas[:] = (18, 20, 28)
    cv2.putText(canvas, text, (max(20, width // 10), height // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (220, 230, 255), 2)
    ok, enc = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("Status frame JPEG encode failed")
    return enc.tobytes(), (time.perf_counter() - t0) * 1000.0


# Win32 SendInput structs (x64 sizeof(INPUT) == 40)
_ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_ulong),
        ("wParamL", ctypes.c_ushort),
        ("wParamH", ctypes.c_ushort),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_ulong),
        ("union", _INPUT_UNION),
    ]


def focus_game_window(hwnd: int) -> bool:
    """Focus the (still alpha=1 invisible) game window so Unity.InputSystem accepts input."""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        if user32.GetForegroundWindow() == hwnd:
            return True
        fg = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        target_tid = user32.GetWindowThreadProcessId(hwnd, None)
        attached_fg = False
        attached_tg = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if target_tid and target_tid != cur_tid:
                attached_tg = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.SetFocus(hwnd)
        finally:
            if attached_tg:
                user32.AttachThreadInput(cur_tid, target_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        return user32.GetForegroundWindow() == hwnd
    except Exception:
        return False


def _send_input_key(vk_code: int, down: bool) -> bool:
    user32 = ctypes.windll.user32
    scancode = user32.MapVirtualKeyW(vk_code, 0) & 0xFFFF
    flags = 0x0008  # KEYEVENTF_SCANCODE
    if not down:
        flags |= 0x0002  # KEYEVENTF_KEYUP
    inp = _INPUT(
        type=1,  # INPUT_KEYBOARD
        union=_INPUT_UNION(
            ki=_KEYBDINPUT(wVk=vk_code, wScan=scancode, dwFlags=flags, time=0, dwExtraInfo=0)
        ),
    )
    return user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) == 1


def _send_input_mouse_relative(dx: int, dy: int, button: int, down: Optional[bool]) -> bool:
    """Send pure relative mouse motion/clicks (no SetCursorPos, no clamping) for 360 look."""
    user32 = ctypes.windll.user32
    flags = 0x0001  # MOUSEEVENTF_MOVE (relative when MOUSEEVENTF_ABSOLUTE is omitted)
    if down is not None:
        if button == 1:
            flags |= 0x0008 if down else 0x0010  # RIGHTDOWN / UP
        else:
            flags |= 0x0002 if down else 0x0004  # LEFTDOWN / UP
    inp = _INPUT(
        type=0,  # INPUT_MOUSE
        union=_INPUT_UNION(
            mi=_MOUSEINPUT(dx=int(dx), dy=int(dy), mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
        ),
    )
    return user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) == 1


def inject_mouse_relative(
    dx: int,
    dy: int,
    button: int,
    down: Optional[bool],
    hwnd: Optional[int] = None,
) -> bool:
    try:
        focused = False
        if hwnd:
            focused = focus_game_window(hwnd)
        _send_input_mouse_relative(dx, dy, button, down)
        return focused
    except Exception:
        return False


def mute_process_audio(pid: Optional[int], muted: bool = True) -> bool:
    """Mute or unmute a specific game PID via Windows Core Audio (pycaw)."""
    if not pid:
        return False
    try:
        import comtypes  # type: ignore
        from pycaw.pycaw import AudioUtilities  # type: ignore

        comtypes.CoInitialize()
        try:
            sessions = AudioUtilities.GetAllSessions()
            changed = False
            for sess in sessions:
                proc = sess.Process
                if proc is not None and proc.pid == pid:
                    sess.SimpleAudioVolume.SetMute(1 if muted else 0, None)
                    changed = True
            return changed
        finally:
            comtypes.CoUninitialize()
    except Exception:
        return False


def find_virtual_audio_input(preferred: str = "CABLE-B Output") -> Optional[int]:
    """Locate a virtual cable capture device so game audio streams to phone without headphones."""
    try:
        import sounddevice as sd  # type: ignore

        for idx, dev in enumerate(sd.query_devices()):
            if dev["max_input_channels"] >= 2 and preferred.lower() in dev["name"].lower():
                return idx
    except Exception:
        pass
    return None


def _send_input_mouse(screen_x: int, screen_y: int, button: int, down: Optional[bool]) -> bool:
    user32 = ctypes.windll.user32
    SM_CXVIRTUALSCREEN = 78
    SM_CYVIRTUALSCREEN = 79
    SM_XVIRTUALSCREEN = 76
    SM_YVIRTUALSCREEN = 77
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN) - 1)
    vh = max(1, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN) - 1)
    abs_x = int(max(0, min(65535, ((screen_x - vx) * 65535) // vw)))
    abs_y = int(max(0, min(65535, ((screen_y - vy) * 65535) // vh)))

    flags = 0x0001 | 0x8000 | 0x4000  # MOVE | ABSOLUTE | VIRTUALDESK
    if down is not None:
        if button == 1:
            flags |= 0x0008 if down else 0x0010  # RIGHTDOWN / UP
        else:
            flags |= 0x0002 if down else 0x0004  # LEFTDOWN / UP

    user32.SetCursorPos(screen_x, screen_y)
    inp = _INPUT(
        type=0,  # INPUT_MOUSE
        union=_INPUT_UNION(
            mi=_MOUSEINPUT(dx=abs_x, dy=abs_y, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
        ),
    )
    return user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) == 1


def inject_key(vk_code: int, down: bool, hwnd: Optional[int] = None, use_send_input: bool = True) -> bool:
    try:
        user32 = ctypes.windll.user32
        scancode = user32.MapVirtualKeyW(vk_code, 0) & 0xFF
        focused = False
        if hwnd and use_send_input:
            focused = focus_game_window(hwnd)
            _send_input_key(vk_code, down)
            return focused
        if hwnd:
            WM_KEYDOWN = 0x0100
            WM_KEYUP = 0x0101
            lparam = 1 | (scancode << 16)
            if not down:
                lparam |= (1 << 30) | (1 << 31)
            user32.PostMessageW(hwnd, WM_KEYDOWN if down else WM_KEYUP, vk_code, lparam)
            if down and vk_code in (0x0D, 0x20):
                WM_CHAR = 0x0102
                user32.PostMessageW(hwnd, WM_CHAR, vk_code, lparam)
            return False
        _send_input_key(vk_code, down)
        return True
    except Exception:
        return False


def inject_mouse(
    norm_x: float,
    norm_y: float,
    button: int,
    down: Optional[bool],
    region: Optional[tuple[int, int, int, int]],
    hwnd: Optional[int] = None,
    use_send_input: bool = True,
) -> bool:
    try:
        user32 = ctypes.windll.user32
        nx = max(0.0, min(1.0, norm_x))
        ny = max(0.0, min(1.0, norm_y))

        # Compute exact client-area origin and size in screen coordinates.
        screen_x: Optional[int] = None
        screen_y: Optional[int] = None
        cx = 0
        cy = 0
        if hwnd:
            try:
                import win32gui  # type: ignore

                _, _, cw, ch = win32gui.GetClientRect(hwnd)
                cx = int(nx * max(1, cw - 1))
                cy = int(ny * max(1, ch - 1))
                ox, oy = win32gui.ClientToScreen(hwnd, (0, 0))
                screen_x = ox + cx
                screen_y = oy + cy
            except Exception:
                pass

        if screen_x is None or screen_y is None:
            if region:
                l, t, r, b = region
                screen_x = int(l + nx * (r - l))
                screen_y = int(t + ny * (b - t))
                cx = screen_x - l
                cy = screen_y - t
            else:
                w = user32.GetSystemMetrics(0)
                h = user32.GetSystemMetrics(1)
                screen_x = int(nx * w)
                screen_y = int(ny * h)

        if hwnd and use_send_input:
            HWND_BOTTOM = 1
            HWND_NOTOPMOST = -2
            HWND_TOPMOST = -1
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            SWP_SHOWWINDOW = 0x0040
            SWP_NOACTIVATE = 0x0010
            # Briefly raise the invisible (alpha=1) game window above desktop windows so
            # real SendInput hits Unity.InputSystem instead of whatever PC app sits beneath it.
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
            focused = focus_game_window(hwnd)
            _send_input_mouse(screen_x, screen_y, button, down)
            if down is False:
                user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
                user32.SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            return focused

        if hwnd:
            lparam = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
            WM_MOUSEMOVE = 0x0200
            move_wparam = 0x0001 if (down and button == 0) else (0x0002 if (down and button == 1) else 0)
            user32.PostMessageW(hwnd, WM_MOUSEMOVE, move_wparam, lparam)
            if down is not None:
                if button == 1:
                    msg = 0x0204 if down else 0x0205
                    wparam = 0x0002 if down else 0
                else:
                    msg = 0x0201 if down else 0x0202
                    wparam = 0x0001 if down else 0
                user32.PostMessageW(hwnd, msg, wparam, lparam)
            return False

        _send_input_mouse(screen_x, screen_y, button, down)
        return True
    except Exception:
        return False


class GPUBridgeServer:
    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 9777,
        default_game: Optional[str] = None,
        fps: int = 30,
        width: int = 1280,
        height: int = 720,
        quality: int = 70,
        capture_enabled: bool = True,
        hidden_window: bool = True,
        exit_on_disconnect: bool = False,
        disconnect_grace_seconds: float = 2.0,
        audio_enabled: bool = True,
        audio_device: str = "CABLE-B Output",
        mute_pc_game: bool = False,
    ):
        self.host = host
        self.port = port
        self.default_game = default_game
        self.fps = max(1, min(60, fps))
        self.width = width
        self.height = height
        self.quality = quality
        self.capture_enabled = capture_enabled
        self.hidden_window = hidden_window
        self.exit_on_disconnect = exit_on_disconnect
        self.disconnect_grace_seconds = max(0.1, disconnect_grace_seconds)
        self.audio_enabled = audio_enabled
        self.audio_device = audio_device
        self.mute_pc_game = mute_pc_game
        self.gpu_info = detect_gpu_info()
        self.ips = get_host_ips()
        self._sock: Optional[socket.socket] = None
        self._running = False
        self._shutdown_event = threading.Event()
        self._active_clients = 0
        self._shutdown_timer: Optional[threading.Timer] = None
        self._game_proc: Optional[subprocess.Popen] = None
        self._cloaked_hwnds: set[int] = set()
        self._lock = threading.Lock()

    def start_background(self) -> threading.Thread:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.host, self.port))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(4)
        self._sock.settimeout(0.5)
        self._running = True
        thread = threading.Thread(target=self._accept_loop, daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._running = False
        with self._lock:
            if self._shutdown_timer is not None:
                self._shutdown_timer.cancel()
                self._shutdown_timer = None
        self._shutdown_event.set()
        self.stop_game()
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass

    def _on_client_connected(self) -> None:
        with self._lock:
            self._active_clients += 1
            if self._shutdown_timer is not None:
                self._shutdown_timer.cancel()
                self._shutdown_timer = None

    def _on_client_disconnected(self) -> None:
        with self._lock:
            self._active_clients = max(0, self._active_clients - 1)
            should_schedule = self.exit_on_disconnect and self._active_clients == 0 and self._running
            if should_schedule:
                if self._shutdown_timer is not None:
                    self._shutdown_timer.cancel()
                timer = threading.Timer(self.disconnect_grace_seconds, self._auto_shutdown_if_idle)
                timer.daemon = True
                self._shutdown_timer = timer
                timer.start()

    def _auto_shutdown_if_idle(self) -> None:
        with self._lock:
            if self._active_clients > 0 or not self._running:
                return
            print("[GPUBridge] Phone disconnected; shutting down bridge cleanly (--exit-on-disconnect).", flush=True)
        self.stop()

    def launch_game(self, exe_path: Optional[str], extra_args: str = "") -> dict:
        target = exe_path or self.default_game
        if not target or not os.path.isfile(target):
            return {"ok": False, "error": f"Executable not found: {target}"}
        self.stop_game()
        args = [
            target,
            "-popupwindow",
            "-screen-fullscreen", "0",
            "-screen-width", str(self.width),
            "-screen-height", str(self.height),
        ]
        if extra_args.strip():
            args.extend(extra_args.strip().split())
        cwd = os.path.dirname(target)
        startupinfo = None
        if self.hidden_window and os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 4  # SW_SHOWNOACTIVATE
        self._cloaked_hwnds.clear()
        self._game_proc = subprocess.Popen(args, cwd=cwd, startupinfo=startupinfo)
        if self.hidden_window and os.name == "nt":
            threading.Thread(
                target=self._cloak_watcher,
                args=(self._game_proc.pid,),
                daemon=True,
            ).start()
        return {"ok": True, "pid": self._game_proc.pid, "exe": target, "hidden": self.hidden_window}

    def _cloak_watcher(self, pid: int) -> None:
        """Poll briefly during game startup to cloak the window (and mute PC audio if requested)."""
        deadline = time.time() + 15.0
        muted = False
        while self._running and self._game_proc and self._game_proc.pid == pid and time.time() < deadline:
            win = find_game_window(pid)
            if win:
                hwnd, _ = win
                if hwnd not in self._cloaked_hwnds and cloak_game_window(hwnd):
                    self._cloaked_hwnds.add(hwnd)
                    print(f"[GPUBridge] Cloaked game window hwnd={hwnd} (phone-only mode).", flush=True)
            if self.mute_pc_game and not muted:
                if mute_process_audio(pid, True):
                    muted = True
                    print(f"[GPUBridge] Muted game PID {pid} on PC headphones.", flush=True)
            time.sleep(0.05)

    def stop_game(self) -> None:
        if self._game_proc and self._game_proc.poll() is None:
            try:
                self._game_proc.terminate()
                self._game_proc.wait(timeout=3)
            except Exception:
                self._game_proc.kill()
        self._game_proc = None

    def _accept_loop(self) -> None:
        while self._running:
            try:
                conn, addr = self._sock.accept()  # type: ignore[union-attr]
            except socket.timeout:
                continue
            except OSError:
                break
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            t = threading.Thread(target=self._handle_client, args=(conn, addr), daemon=True)
            t.start()

    def _handle_client(self, conn: socket.socket, addr) -> None:
        self._on_client_connected()
        print(f"[GPUBridge] Client connected: {addr}", flush=True)
        capturer = FrameCapturer(self.width, self.height, self.quality)
        send_lock = threading.Lock()
        streaming = threading.Event()
        alive = threading.Event()
        alive.set()

        def safe_send(msg_type: int, payload: bytes) -> bool:
            with send_lock:
                try:
                    conn.sendall(pack_packet(msg_type, payload))
                    return True
                except OSError:
                    return False

        def frame_loop() -> None:
            interval = 1.0 / self.fps
            while alive.is_set() and self._running:
                if not streaming.is_set():
                    time.sleep(0.05)
                    continue
                t_start = time.perf_counter()
                try:
                    pid = self._game_proc.pid if self._game_proc else None
                    win = find_game_window(pid)
                    if self.hidden_window:
                        if win:
                            hwnd, _ = win
                            if hwnd not in self._cloaked_hwnds and cloak_game_window(hwnd):
                                self._cloaked_hwnds.add(hwnd)
                            frame = capture_window_printwindow(hwnd)
                            if frame is not None:
                                if frame.shape[1] != capturer.target_width or frame.shape[0] != capturer.target_height:
                                    frame = cv2.resize(
                                        frame,
                                        (capturer.target_width, capturer.target_height),
                                        interpolation=cv2.INTER_LINEAR,
                                    )
                                ok, enc = cv2.imencode(
                                    ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(capturer.quality)]
                                )
                                if not ok:
                                    raise RuntimeError("JPEG encode failed")
                                jpeg = enc.tobytes()
                                gpu_ms = (time.perf_counter() - t_start) * 1000.0
                            else:
                                jpeg, gpu_ms = make_status_frame(
                                    capturer.target_width,
                                    capturer.target_height,
                                    "Waiting for game frame...",
                                    capturer.quality,
                                )
                        else:
                            jpeg, gpu_ms = make_status_frame(
                                capturer.target_width,
                                capturer.target_height,
                                "Launching game on RTX 2060...",
                                capturer.quality,
                            )
                    else:
                        capturer.set_window_region(win[1] if win else None)
                        jpeg, gpu_ms = capturer.grab_jpeg()
                    meta = struct.pack("!If", int(time.time() * 1000) & 0xFFFFFFFF, gpu_ms)
                    if not safe_send(MSG_FRAME, meta + jpeg):
                        break
                except Exception as exc:
                    safe_send(MSG_ERROR, json.dumps({"error": str(exc)}).encode("utf-8"))
                    time.sleep(0.25)
                elapsed = time.perf_counter() - t_start
                if elapsed < interval:
                    time.sleep(interval - elapsed)

        def audio_loop() -> None:
            if not (self.capture_enabled and self.audio_enabled):
                return
            sample_rate = 48000
            channels = 2
            blocksize = 960  # 20ms chunks
            try:
                import sounddevice as sd  # type: ignore

                dev_idx = find_virtual_audio_input(self.audio_device)
                if dev_idx is None:
                    print(f"[GPUBridge] Audio device '{self.audio_device}' not found; skipping virtual cable stream.", flush=True)
                    return

                print(f"[GPUBridge] Streaming audio from device #{dev_idx} ({self.audio_device}) @ {sample_rate}Hz stereo", flush=True)
                with sd.InputStream(
                    device=dev_idx,
                    samplerate=sample_rate,
                    channels=channels,
                    dtype="int16",
                    blocksize=blocksize,
                ) as stream:
                    while alive.is_set() and self._running:
                        if not streaming.is_set():
                            time.sleep(0.05)
                            continue
                        pcm, _ = stream.read(blocksize)
                        hdr = struct.pack("!IH", sample_rate, channels)
                        if not safe_send(MSG_AUDIO, hdr + pcm.tobytes()):
                            break
            except Exception as exc:
                print(f"[GPUBridge] Audio stream stopped: {exc}", flush=True)

        stream_thread = threading.Thread(target=frame_loop, daemon=True)
        stream_thread.start()
        audio_thread = threading.Thread(target=audio_loop, daemon=True)
        audio_thread.start()

        try:
            while self._running:
                msg_type, payload = recv_packet(conn)
                if msg_type == MSG_HELLO:
                    req = json.loads(payload.decode("utf-8")) if payload else {}
                    if "width" in req and "height" in req:
                        capturer.target_width = max(320, min(1920, int(req["width"])))
                        capturer.target_height = max(240, min(1080, int(req["height"])))
                    if "quality" in req:
                        capturer.quality = max(20, min(95, int(req["quality"])))
                    if req.get("stream", False) and self.capture_enabled:
                        streaming.set()
                    reply = {
                        "protocol": "PWG1",
                        **self.gpu_info,
                        "captureBackend": capturer.backend,
                        "fps": self.fps,
                        "width": capturer.target_width,
                        "height": capturer.target_height,
                        **self.ips,
                        "defaultGame": self.default_game or "",
                    }
                    safe_send(MSG_HELLO, json.dumps(reply).encode("utf-8"))
                elif msg_type == MSG_PING:
                    safe_send(MSG_PONG, payload)
                elif msg_type == MSG_LAUNCH_GAME:
                    req = json.loads(payload.decode("utf-8")) if payload else {}
                    res = self.launch_game(req.get("exePath"), req.get("args", ""))
                    if res.get("ok") and self.capture_enabled:
                        streaming.set()
                    safe_send(MSG_STATUS, json.dumps(res).encode("utf-8"))
                elif msg_type == MSG_STOP_GAME:
                    streaming.clear()
                    self.stop_game()
                    safe_send(MSG_STATUS, json.dumps({"ok": True, "stopped": True}).encode("utf-8"))
                elif msg_type == MSG_INPUT_KEY:
                    req = json.loads(payload.decode("utf-8"))
                    win = find_game_window(self._game_proc.pid if self._game_proc else None)
                    hwnd = win[0] if win else None
                    vk = int(req.get("vk", 0))
                    down = bool(req.get("down", False))
                    focused = inject_key(vk, down, hwnd=hwnd, use_send_input=True)
                    print(f"[GPUBridge] SendInput Key vk=0x{vk:02X} down={down} hwnd={hwnd} focused={focused}", flush=True)
                elif msg_type == MSG_INPUT_MOUSE:
                    req = json.loads(payload.decode("utf-8"))
                    win = find_game_window(self._game_proc.pid if self._game_proc else None)
                    rect = win[1] if win else None
                    hwnd = win[0] if win else None
                    if req.get("relative"):
                        dx = int(req.get("dx", 0))
                        dy = int(req.get("dy", 0))
                        focused = inject_mouse_relative(
                            dx,
                            dy,
                            int(req.get("button", 0)),
                            req.get("down"),
                            hwnd=hwnd,
                        )
                        if req.get("down") is not None:
                            print(
                                f"[GPUBridge] RelMouse btn={req.get('button', 0)} down={req.get('down')} "
                                f"hwnd={hwnd} focused={focused}",
                                flush=True,
                            )
                    else:
                        focused = inject_mouse(
                            float(req.get("x", 0.5)),
                            float(req.get("y", 0.5)),
                            int(req.get("button", 0)),
                            req.get("down"),
                            rect,
                            hwnd=hwnd,
                            use_send_input=True,
                        )
                        if req.get("down") is not None:
                            print(
                                f"[GPUBridge] SendInput Mouse ({req.get('x', 0.5):.2f}, {req.get('y', 0.5):.2f}) "
                                f"btn={req.get('button', 0)} down={req.get('down')} hwnd={hwnd} focused={focused}",
                                flush=True,
                            )
                elif msg_type == MSG_GPU_CMD_BATCH:
                    t0 = time.perf_counter()
                    req = json.loads(payload.decode("utf-8")) if payload else {}
                    w = max(64, min(1920, int(req.get("width", 640))))
                    h = max(64, min(1080, int(req.get("height", 360))))
                    # Synthetic raster test on host to measure round-trip command latency
                    canvas = np.zeros((h, w, 3), dtype=np.uint8)
                    cv2.rectangle(canvas, (w // 4, h // 4), (3 * w // 4, 3 * h // 4), (255, 120, 40), -1)
                    cv2.putText(canvas, f"PWG1 {self.gpu_info['gpuName']}", (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
                    _, jpg = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
                    gpu_ms = (time.perf_counter() - t0) * 1000.0
                    meta = struct.pack("!If", int(time.time() * 1000) & 0xFFFFFFFF, gpu_ms)
                    safe_send(MSG_FRAME, meta + jpg.tobytes())
        except (ConnectionError, ValueError, OSError):
            pass
        finally:
            alive.clear()
            streaming.clear()
            try:
                conn.close()
            except Exception:
                pass
            print(f"[GPUBridge] Client disconnected: {addr}", flush=True)
            self._on_client_disconnected()


def main() -> None:
    parser = argparse.ArgumentParser(description="PocketWin Wi-Fi GPU Bridge Server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9777)
    parser.add_argument("--game", default=None, help="Default Windows/Unity game.exe to launch on request")
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--quality", type=int, default=70)
    parser.add_argument("--visible", action="store_true", help="Show the game window visibly on the PC desktop instead of cloaking it")
    parser.add_argument("--exit-on-disconnect", action="store_true", help="Stop the game and shut down the bridge automatically after the phone disconnects")
    parser.add_argument("--audio-device", default="CABLE-B Output", help="Virtual cable input device to stream game audio to the phone")
    parser.add_argument("--no-audio", action="store_true", help="Disable audio streaming")
    parser.add_argument("--mute-pc-game", action="store_true", help="Mute the game process in Windows Core Audio (headphones)")
    args = parser.parse_args()

    srv = GPUBridgeServer(
        host=args.host,
        port=args.port,
        default_game=args.game,
        fps=args.fps,
        width=args.width,
        height=args.height,
        quality=args.quality,
        hidden_window=not args.visible,
        exit_on_disconnect=args.exit_on_disconnect,
        audio_enabled=not args.no_audio,
        audio_device=args.audio_device,
        mute_pc_game=args.mute_pc_game,
    )
    srv.start_background()
    print(f"[GPUBridge] Listening on {srv.ips['lanIP']}:{srv.port} (Tailscale: {srv.ips['tailscaleIP'] or 'n/a'})", flush=True)
    print(f"[GPUBridge] GPU: {srv.gpu_info['gpuName']} ({srv.gpu_info['vramMB']} MB)", flush=True)
    print(f"[GPUBridge] Display mode: {'PC visible (--visible)' if args.visible else 'Phone-only (cloaked on PC)'}", flush=True)
    if args.exit_on_disconnect:
        print("[GPUBridge] Auto-exit on disconnect: enabled", flush=True)
    if args.game:
        print(f"[GPUBridge] Default game: {args.game}", flush=True)
    try:
        while not srv._shutdown_event.is_set():
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[GPUBridge] Shutting down.", flush=True)
        srv.stop()


if __name__ == "__main__":
    main()
