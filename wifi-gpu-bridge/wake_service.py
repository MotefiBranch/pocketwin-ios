"""PocketWin Wake Service (PWK1 lightweight token-authenticated launcher).

Runs invisibly in the background (via Windows Task Scheduler, NOT the Startup
folder) on port 9778 with zero GPU usage. When the PocketWin iOS app finds the
main GPU bridge (port 9777) offline, it sends a single token-authenticated wake
request here; this service triggers the on-demand interactive scheduled task
`PocketWinBridge` (which launches gpu_bridge_server.py in the user's logged-on
RTX 2060 desktop session with --exit-on-disconnect) and waits until port 9777
is listening before replying.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional


DEFAULT_TOKEN_PATH = Path(__file__).with_name("wake_token.txt")
DEFAULT_TASK_NAME = "PocketWinBridge"


def load_or_create_token(path: Path = DEFAULT_TOKEN_PATH) -> str:
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    token = secrets.token_hex(16)
    path.write_text(token + "\n", encoding="utf-8")
    return token


def is_tcp_port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def trigger_scheduled_task(task_name: str = DEFAULT_TASK_NAME) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["schtasks", "/run", "/tn", task_name],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            return True, (proc.stdout or "").strip() or f"Triggered task {task_name}"
        err = (proc.stderr or proc.stdout or "").strip()
        return False, f"schtasks failed ({proc.returncode}): {err}"
    except Exception as exc:
        return False, str(exc)


class WakeService:
    """Minimal newline-delimited JSON TCP wake listener."""

    def __init__(
        self,
        token: str,
        host: str = "0.0.0.0",
        port: int = 9778,
        bridge_host: str = "127.0.0.1",
        bridge_port: int = 9777,
        task_name: str = DEFAULT_TASK_NAME,
        wait_timeout: float = 12.0,
        launcher: Optional[Callable[[], tuple[bool, str]]] = None,
    ):
        self.token = token.strip()
        self.host = host
        self.port = port
        self.bridge_host = bridge_host
        self.bridge_port = bridge_port
        self.task_name = task_name
        self.wait_timeout = wait_timeout
        self._launcher = launcher or (lambda: trigger_scheduled_task(self.task_name))
        self._sock: Optional[socket.socket] = None
        self._running = False
        self._wake_lock = threading.Lock()

    def start_background(self) -> threading.Thread:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.host, self.port))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(8)
        self._sock.settimeout(0.5)
        self._running = True
        thread = threading.Thread(target=self._accept_loop, daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass

    def _accept_loop(self) -> None:
        while self._running:
            try:
                conn, addr = self._sock.accept()  # type: ignore[union-attr]
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_client, args=(conn, addr), daemon=True)
            t.start()

    def _verify_token(self, candidate: str) -> bool:
        if not self.token or not isinstance(candidate, str):
            return False
        return hmac.compare_digest(candidate.strip().encode("utf-8"), self.token.encode("utf-8"))

    def _handle_client(self, conn: socket.socket, _addr) -> None:
        try:
            conn.settimeout(5.0)
            raw = b""
            while b"\n" not in raw and len(raw) < 4096:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                raw += chunk
            line = raw.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
            if not line:
                return
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                self._send_json(conn, {"ok": False, "error": "Invalid JSON request"})
                return

            if not self._verify_token(str(req.get("token", ""))):
                self._send_json(conn, {"ok": False, "error": "Unauthorized: invalid wake token"})
                return

            cmd = str(req.get("cmd", "")).lower()
            if cmd == "status":
                running = is_tcp_port_open(self.bridge_host, self.bridge_port)
                self._send_json(conn, {"ok": True, "bridgeRunning": running, "port": self.bridge_port})
                return

            if cmd == "wake":
                resp = self._handle_wake()
                self._send_json(conn, resp)
                return

            self._send_json(conn, {"ok": False, "error": f"Unknown command: {cmd}"})
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _handle_wake(self) -> dict:
        with self._wake_lock:
            if is_tcp_port_open(self.bridge_host, self.bridge_port):
                return {"ok": True, "alreadyRunning": True, "port": self.bridge_port}

            ok, detail = self._launcher()
            if not ok:
                return {"ok": False, "error": detail}

            deadline = time.monotonic() + self.wait_timeout
            while time.monotonic() < deadline:
                if is_tcp_port_open(self.bridge_host, self.bridge_port):
                    return {"ok": True, "started": True, "port": self.bridge_port}
                time.sleep(0.25)

            return {
                "ok": False,
                "error": f"Triggered {self.task_name}, but port {self.bridge_port} did not open within {self.wait_timeout:.0f}s",
            }

    @staticmethod
    def _send_json(conn: socket.socket, obj: dict) -> None:
        data = (json.dumps(obj) + "\n").encode("utf-8")
        conn.sendall(data)


def main() -> None:
    parser = argparse.ArgumentParser(description="PocketWin Wake Service")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9778)
    parser.add_argument("--bridge-port", type=int, default=9777)
    parser.add_argument("--task-name", default=DEFAULT_TASK_NAME)
    parser.add_argument("--token-file", default=str(DEFAULT_TOKEN_PATH))
    parser.add_argument("--log-file", default=None)
    args = parser.parse_args()

    token = load_or_create_token(Path(args.token_file))
    srv = WakeService(
        token=token,
        host=args.host,
        port=args.port,
        bridge_port=args.bridge_port,
        task_name=args.task_name,
    )
    srv.start_background()
    msg = (
        f"[PocketWinWake] Listening on {args.host}:{srv.port} -> "
        f"task '{args.task_name}' (bridge port {args.bridge_port})"
    )
    if args.log_file:
        with open(args.log_file, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    elif os.isatty(1):
        print(msg, flush=True)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()


if __name__ == "__main__":
    main()
