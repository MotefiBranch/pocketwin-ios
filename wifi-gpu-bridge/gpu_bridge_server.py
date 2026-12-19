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


def find_game_window_rect(pid: Optional[int]) -> Optional[tuple[int, int, int, int]]:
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
                    found.append(rect)
            return True

        win32gui.EnumWindows(cb, None)
        return found[0] if found else None
    except Exception:
        return None


def inject_key(vk_code: int, down: bool) -> None:
    try:
        flags = 0 if down else 0x0002  # KEYEVENTF_KEYUP
        ctypes.windll.user32.keybd_event(vk_code, 0, flags, 0)
    except Exception:
        pass


def inject_mouse(norm_x: float, norm_y: float, button: int, down: Optional[bool], region: Optional[tuple[int, int, int, int]]) -> None:
    try:
        user32 = ctypes.windll.user32
        if region:
            l, t, r, b = region
            x = int(l + max(0.0, min(1.0, norm_x)) * (r - l))
            y = int(t + max(0.0, min(1.0, norm_y)) * (b - t))
        else:
            w = user32.GetSystemMetrics(0)
            h = user32.GetSystemMetrics(1)
            x = int(max(0.0, min(1.0, norm_x)) * w)
            y = int(max(0.0, min(1.0, norm_y)) * h)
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
    ):
        self.host = host
        self.port = port
        self.default_game = default_game
        self.fps = max(1, min(60, fps))
        self.width = width
        self.height = height
        self.quality = quality
        self.capture_enabled = capture_enabled
        self.gpu_info = detect_gpu_info()
        self.ips = get_host_ips()
        self._sock: Optional[socket.socket] = None
        self._running = False
        self._game_proc: Optional[subprocess.Popen] = None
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
        self.stop_game()
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass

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
        self._game_proc = subprocess.Popen(args, cwd=cwd)
        return {"ok": True, "pid": self._game_proc.pid, "exe": target}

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
        print(f"[GPUBridge] Client connected: {addr}")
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
                    rect = find_game_window_rect(self._game_proc.pid if self._game_proc else None)
                    capturer.set_window_region(rect)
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
                    inject_key(int(req.get("vk", 0)), bool(req.get("down", False)))
                elif msg_type == MSG_INPUT_MOUSE:
                    req = json.loads(payload.decode("utf-8"))
                    rect = find_game_window_rect(self._game_proc.pid if self._game_proc else None)
                    inject_mouse(
                        float(req.get("x", 0.5)),
                        float(req.get("y", 0.5)),
                        int(req.get("button", 0)),
                        req.get("down"),
                        rect,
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
            print(f"[GPUBridge] Client disconnected: {addr}")


def main() -> None:
    parser = argparse.ArgumentParser(description="PocketWin Wi-Fi GPU Bridge Server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9777)
    parser.add_argument("--game", default=None, help="Default Windows/Unity game.exe to launch on request")
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--quality", type=int, default=70)
    args = parser.parse_args()

    srv = GPUBridgeServer(
        host=args.host,
        port=args.port,
        default_game=args.game,
        fps=args.fps,
        width=args.width,
        height=args.height,
        quality=args.quality,
    )
    srv.start_background()
    print(f"[GPUBridge] Listening on {srv.ips['lanIP']}:{srv.port} (Tailscale: {srv.ips['tailscaleIP'] or 'n/a'})")
    print(f"[GPUBridge] GPU: {srv.gpu_info['gpuName']} ({srv.gpu_info['vramMB']} MB)")
    if args.game:
        print(f"[GPUBridge] Default game: {args.game}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[GPUBridge] Shutting down.")
        srv.stop()


if __name__ == "__main__":
    main()
