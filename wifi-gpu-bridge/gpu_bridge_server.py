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
                if rect[2] - rect[0] > 100 and rect[3] - rect[1] > 100:
                    found.append((hwnd, rect))
            return True

        win32gui.EnumWindows(cb, None)
        return found[0] if found else None
    except Exception:
        return None


def find_game_window_rect(pid: Optional[int]) -> Optional[tuple[int, int, int, int]]:
    win = find_game_window(pid)
    return win[1] if win else None


def cloak_game_window(hwnd: int) -> bool:
    """Hide game window from the PC desktop while keeping GPU rendering active.

    Uses WS_EX_TOOLWINDOW (no taskbar/Alt+Tab), WS_EX_NOACTIVATE (no focus steal),
    WS_EX_TRANSPARENT (click-through on PC), WS_EX_LAYERED alpha=1 (keeps DWM
    compositing live for PrintWindow), and HWND_BOTTOM ordering.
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
        desired = ex_style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED | WS_EX_TRANSPARENT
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


def inject_key(vk_code: int, down: bool, hwnd: Optional[int] = None) -> None:
    try:
        user32 = ctypes.windll.user32
        scancode = user32.MapVirtualKeyW(vk_code, 0) & 0xFF
        if hwnd:
            WM_KEYDOWN = 0x0100
            WM_KEYUP = 0x0101
            # Full lParam with repeat count + hardware scan code so Unity/DirectInput accept it.
            lparam = 1 | (scancode << 16)
            if not down:
                lparam |= (1 << 30) | (1 << 31)
            user32.PostMessageW(hwnd, WM_KEYDOWN if down else WM_KEYUP, vk_code, lparam)
            if down and vk_code in (0x0D, 0x20):
                WM_CHAR = 0x0102
                user32.PostMessageW(hwnd, WM_CHAR, vk_code, lparam)
            return
        flags = 0 if down else 0x0002  # KEYEVENTF_KEYUP
        user32.keybd_event(vk_code, scancode, flags, 0)
    except Exception:
        pass


def inject_mouse(
    norm_x: float,
    norm_y: float,
    button: int,
    down: Optional[bool],
    region: Optional[tuple[int, int, int, int]],
    hwnd: Optional[int] = None,
) -> None:
    try:
        user32 = ctypes.windll.user32
        nx = max(0.0, min(1.0, norm_x))
        ny = max(0.0, min(1.0, norm_y))
        if hwnd:
            try:
                import win32gui  # type: ignore

                _, _, cw, ch = win32gui.GetClientRect(hwnd)
                cx = int(nx * max(1, cw - 1))
                cy = int(ny * max(1, ch - 1))
            except Exception:
                if region:
                    l, t, r, b = region
                    cx = int(nx * max(1, r - l - 1))
                    cy = int(ny * max(1, b - t - 1))
                else:
                    cx, cy = 0, 0
            lparam = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
            WM_MOUSEMOVE = 0x0200
            move_wparam = 0x0001 if (down and button == 0) else (0x0002 if (down and button == 1) else 0)
            user32.PostMessageW(hwnd, WM_MOUSEMOVE, move_wparam, lparam)
            if down is not None:
                if button == 1:
                    msg = 0x0204 if down else 0x0205  # WM_RBUTTONDOWN / UP
                    wparam = 0x0002 if down else 0
                else:
                    msg = 0x0201 if down else 0x0202  # WM_LBUTTONDOWN / UP
                    wparam = 0x0001 if down else 0
                user32.PostMessageW(hwnd, msg, wparam, lparam)
            return
        if region:
            l, t, r, b = region
            x = int(l + nx * (r - l))
            y = int(t + ny * (b - t))
        else:
            w = user32.GetSystemMetrics(0)
            h = user32.GetSystemMetrics(1)
            x = int(nx * w)
            y = int(ny * h)
        user32.SetCursorPos(x, y)
        if down is not None:
            if button == 1:
                flag = 0x0008 if down else 0x0010  # RIGHTDOWN / RIGHTUP
            else:
                flag = 0x0002 if down else 0x0004  # LEFTDOWN / LEFTUP
            user32.mouse_event(flag, 0, 0, 0, 0)
    except Exception:
        pass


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
        """Poll briefly during game startup to cloak the window immediately on creation."""
        deadline = time.time() + 15.0
        while self._running and self._game_proc and self._game_proc.pid == pid and time.time() < deadline:
            win = find_game_window(pid)
            if win:
                hwnd, _ = win
                if hwnd not in self._cloaked_hwnds and cloak_game_window(hwnd):
                    self._cloaked_hwnds.add(hwnd)
                    print(f"[GPUBridge] Cloaked game window hwnd={hwnd} (phone-only mode).")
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

        stream_thread = threading.Thread(target=frame_loop, daemon=True)
        stream_thread.start()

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
                    hwnd = win[0] if (win and self.hidden_window) else None
                    vk = int(req.get("vk", 0))
                    down = bool(req.get("down", False))
                    print(f"[GPUBridge] Key vk=0x{vk:02X} down={down} hwnd={hwnd}")
                    inject_key(vk, down, hwnd=hwnd)
                elif msg_type == MSG_INPUT_MOUSE:
                    req = json.loads(payload.decode("utf-8"))
                    win = find_game_window(self._game_proc.pid if self._game_proc else None)
                    rect = win[1] if win else None
                    hwnd = win[0] if (win and self.hidden_window) else None
                    if req.get("down") is not None:
                        print(
                            f"[GPUBridge] Mouse ({req.get('x', 0.5):.2f}, {req.get('y', 0.5):.2f}) "
                            f"btn={req.get('button', 0)} down={req.get('down')} hwnd={hwnd}"
                        )
                    inject_mouse(
                        float(req.get("x", 0.5)),
                        float(req.get("y", 0.5)),
                        int(req.get("button", 0)),
                        req.get("down"),
                        rect,
                        hwnd=hwnd,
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
