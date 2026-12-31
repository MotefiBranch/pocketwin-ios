from __future__ import annotations

import contextlib
import http.client
import json
import threading

from pocketwin_bridge.wake import WakeService, create_wake_server

TOKEN = "wake-test-token"


@contextlib.contextmanager
def wake_env(service: WakeService):
    server = create_wake_server(service)
    server.start_background()
    try:
        yield server.server_address[1]
    finally:
        server.stop()


def request(port: int, method: str, path: str, *, token: str | None = None, body: bytes | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=body, headers=headers)
    response = conn.getresponse()
    payload = response.read()
    conn.close()
    return response.status, json.loads(payload.decode("utf-8"))


def test_health_is_public_and_reports_bridge_state():
    state = {"running": False}
    service = WakeService(TOKEN, host="127.0.0.1", port=0, probe=lambda: state["running"])
    with wake_env(service) as port:
        status, payload = request(port, "GET", "/health")
        assert status == 200
        assert payload == {"ok": True, "service": "pocketwin-next-wake", "bridge_running": False}
        state["running"] = True
        status, payload = request(port, "GET", "/api/v1/health")
        assert status == 200
        assert payload["bridge_running"] is True


def test_wake_requires_pairing_token():
    calls = []
    service = WakeService(TOKEN, host="127.0.0.1", port=0, runner=lambda task: calls.append(task) or True, probe=lambda: False)
    with wake_env(service) as port:
        status, payload = request(port, "POST", "/wake", body=b"{}")
        assert status == 401
        assert payload["error"]["code"] == "unauthorised"
        status, payload = request(port, "POST", "/wake", token="wrong", body=b"{}")
        assert status == 401
        assert calls == []


def test_wake_starts_task_and_waits_until_bridge_is_healthy():
    state = {"running": False}
    calls = []

    def runner(task: str) -> bool:
        calls.append(task)
        # The real bridge task comes up asynchronously; emulate that.
        threading.Timer(0.05, lambda: state.__setitem__("running", True)).start()
        return True

    service = WakeService(
        TOKEN,
        host="127.0.0.1",
        port=0,
        task_name="PocketWinNextBridge",
        wait_seconds=2.0,
        poll_interval=0.01,
        runner=runner,
        probe=lambda: state["running"],
    )
    with wake_env(service) as port:
        status, payload = request(port, "POST", "/wake", token=TOKEN, body=b"{}")
        assert status == 200
        assert payload == {"ok": True, "already_running": False, "started": True}
        assert calls == ["PocketWinNextBridge"]


def test_wake_returns_immediately_when_bridge_is_already_running():
    calls = []
    service = WakeService(TOKEN, host="127.0.0.1", port=0, runner=lambda task: calls.append(task) or True, probe=lambda: True)
    with wake_env(service) as port:
        status, payload = request(port, "POST", "/wake", token=TOKEN)
        assert status == 200
        assert payload == {"ok": True, "already_running": True, "started": False}
        assert calls == []


def test_wake_reports_task_launch_failure():
    service = WakeService(TOKEN, host="127.0.0.1", port=0, runner=lambda task: False, probe=lambda: False)
    with wake_env(service) as port:
        status, payload = request(port, "POST", "/wake", token=TOKEN)
        assert status == 503
        assert payload["ok"] is False
        assert payload["error"]["code"] == "wake_failed"
        assert "PocketWinNextBridge" in payload["error"]["message"]


def test_wake_times_out_when_bridge_never_comes_online():
    service = WakeService(
        TOKEN,
        host="127.0.0.1",
        port=0,
        wait_seconds=0.15,
        poll_interval=0.01,
        runner=lambda task: True,
        probe=lambda: False,
    )
    with wake_env(service) as port:
        status, payload = request(port, "POST", "/wake", token=TOKEN)
        assert status == 504
        assert payload["error"]["code"] == "bridge_timeout"


def test_unknown_routes_and_methods_do_not_wake():
    calls = []
    service = WakeService(TOKEN, host="127.0.0.1", port=0, runner=lambda task: calls.append(task) or True, probe=lambda: False)
    with wake_env(service) as port:
        status, payload = request(port, "POST", "/other", token=TOKEN)
        assert status == 404
        status, payload = request(port, "GET", "/wake")
        assert status == 404
        assert calls == []
