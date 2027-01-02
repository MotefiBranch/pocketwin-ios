"""Always-on wake helper that starts the main bridge on demand.

The iPhone can only reach the PC while something on the PC is listening. This
tiny HTTP listener stays running at logon (no GPU, no catalog scan, no Apollo
connection) and, on a token-authenticated POST /wake, starts the main bridge
through its on-demand Windows scheduled task and waits until the bridge API
answers. It is intentionally separate from the main bridge so it keeps working
when the user stopped the bridge or the bridge crashed.
"""

from __future__ import annotations

import hmac
import json
import logging
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional

log = logging.getLogger("pocketwin.wake")

SERVICE_NAME = "pocketwin-next-wake"
DEFAULT_WAKE_PORT = 9781
DEFAULT_BRIDGE_API_PORT = 9780
DEFAULT_BRIDGE_TASK = "PocketWinNextBridge"
_MAX_BODY = 4096


def _run_scheduled_task(task_name: str) -> bool:
    """Ask Task Scheduler to run the on-demand bridge task in the user session."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            ["schtasks.exe", "/run", "/tn", task_name],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=creationflags,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Could not run scheduled task %s: %s", task_name, exc)
        return False
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        log.warning(
            "Scheduled task %s did not start (exit %s): %s",
            task_name,
            completed.returncode,
            detail[:200],
        )
        return False
    return True


def _probe_local_bridge(port: int) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/v1/health", timeout=1.0
        ) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError, ValueError):
        return False


class WakeService:
    """Starts the scheduled bridge task and waits for the bridge API to answer."""

    def __init__(
        self,
        pairing_token: str,
        *,
        host: str = "0.0.0.0",
        port: int = DEFAULT_WAKE_PORT,
        bridge_api_port: int = DEFAULT_BRIDGE_API_PORT,
        task_name: str = DEFAULT_BRIDGE_TASK,
        wait_seconds: float = 20.0,
        poll_interval: float = 0.25,
        runner: Optional[Callable[[str], bool]] = None,
        probe: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.pairing_token = pairing_token
        self.host = host
        self.port = port
        self.bridge_api_port = bridge_api_port
        self.task_name = task_name
        self.wait_seconds = wait_seconds
        self.poll_interval = poll_interval
        self._runner = runner or _run_scheduled_task
        self._probe = probe or (lambda: _probe_local_bridge(self.bridge_api_port))
        self._wake_lock = threading.Lock()

    def check_token(self, header_value: Optional[str]) -> bool:
        if not header_value or not header_value.startswith("Bearer "):
            return False
        supplied = header_value[len("Bearer ") :].strip()
        return hmac.compare_digest(
            supplied.encode("utf-8"), self.pairing_token.encode("utf-8")
        )

    def bridge_running(self) -> bool:
        try:
            return bool(self._probe())
        except Exception:  # pragma: no cover - defensive against odd probes
            return False

    def wake(self) -> tuple[int, dict[str, Any]]:
        """Ensure the bridge is running; returns ``(http_status, payload)``."""
        # Serialise wake attempts: two phones tapping Play at once should not
        # trigger the task twice or race the readiness probe.
        with self._wake_lock:
            if self.bridge_running():
                log.info("Wake request: main bridge is already running")
                return 200, {"ok": True, "already_running": True, "started": False}
            log.info("Wake request: starting scheduled task %s", self.task_name)
            try:
                started = bool(self._runner(self.task_name))
            except Exception as exc:
                log.warning("Scheduled task runner failed: %s", exc)
                started = False
            if not started:
                return 503, {
                    "ok": False,
                    "error": {
                        "code": "wake_failed",
                        "message": (
                            f"Could not start the PC task '{self.task_name}'. "
                            "Register or repair the PocketWin Next wake tasks on the PC."
                        ),
                    },
                }
            started_at = time.monotonic()
            deadline = started_at + self.wait_seconds
            while time.monotonic() < deadline:
                if self.bridge_running():
                    log.info(
                        "Wake request: main bridge is healthy after %.1fs",
                        time.monotonic() - started_at,
                    )
                    return 200, {"ok": True, "already_running": False, "started": True}
                time.sleep(self.poll_interval)
            log.warning(
                "Wake request: main bridge did not answer within %.1fs",
                self.wait_seconds,
            )
            return 504, {
                "ok": False,
                "error": {
                    "code": "bridge_timeout",
                    "message": "The PC started the bridge task but the bridge did not come online in time.",
                },
            }


class WakeHandler(BaseHTTPRequestHandler):
    server_version = "PocketWinNextWake/1"
    protocol_version = "HTTP/1.1"
    timeout = 15

    @property
    def service(self) -> WakeService:
        return self.server.service  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _drain_body(self) -> None:
        raw_length = self.headers.get("Content-Length")
        if not raw_length:
            return
        try:
            length = int(raw_length)
        except ValueError:
            return
        if 0 < length <= _MAX_BODY:
            try:
                self.rfile.read(length)
            except OSError:
                pass
        elif length > _MAX_BODY:
            self.close_connection = True

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in {"/health", "/api/v1/health", "/"}:
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": SERVICE_NAME,
                    "bridge_running": self.service.bridge_running(),
                },
            )
            return
        self._send_json(
            404, {"ok": False, "error": {"code": "not_found", "message": "Not found."}}
        )

    def do_POST(self) -> None:  # noqa: N802
        self._drain_body()
        path = self.path.split("?", 1)[0]
        if path not in {"/wake", "/api/v1/wake"}:
            self._send_json(
                404,
                {"ok": False, "error": {"code": "not_found", "message": "Not found."}},
            )
            return
        if not self.service.check_token(self.headers.get("Authorization")):
            self._send_json(
                401,
                {
                    "ok": False,
                    "error": {
                        "code": "unauthorised",
                        "message": "A valid pairing token is required.",
                    },
                },
            )
            return
        status, payload = self.service.wake()
        self._send_json(status, payload)


class WakeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], service: WakeService) -> None:
        self.service = service
        super().__init__(server_address, WakeHandler)
        self._thread: Optional[threading.Thread] = None

    def start_background(self) -> threading.Thread:
        self._thread = threading.Thread(
            target=self.serve_forever, name="pocketwin-wake", daemon=True
        )
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


def create_wake_server(service: WakeService) -> WakeServer:
    server = WakeServer((service.host, service.port), service)
    # With port 0 the OS picked an ephemeral port; expose it on the service.
    service.port = server.server_address[1]
    return server
