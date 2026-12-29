import json
import socket
import struct
import time

from gpu_bridge_server import (
    GPUBridgeServer,
    MSG_FRAME,
    MSG_GPU_CMD_BATCH,
    MSG_HELLO,
    MSG_PING,
    MSG_PONG,
    pack_packet,
    recv_packet,
)
from wake_service import WakeService


def test_handshake_ping_and_gpu_batch():
    srv = GPUBridgeServer(host="127.0.0.1", port=0, capture_enabled=False)
    srv.start_background()
    try:
        with socket.create_connection(("127.0.0.1", srv.port), timeout=5) as s:
            s.sendall(pack_packet(MSG_HELLO, json.dumps({"width": 640, "height": 360}).encode("utf-8")))
            t, payload = recv_packet(s)
            assert t == MSG_HELLO
            info = json.loads(payload.decode("utf-8"))
            assert info["protocol"] == "PWG1"
            assert info["width"] == 640
            assert info["height"] == 360
            assert "gpuName" in info

            t0 = time.perf_counter()
            nonce = struct.pack("!Q", 123456789)
            s.sendall(pack_packet(MSG_PING, nonce))
            t, payload = recv_packet(s)
            rtt_ms = (time.perf_counter() - t0) * 1000.0
            assert t == MSG_PONG
            assert payload == nonce
            assert rtt_ms < 250.0

            s.sendall(pack_packet(MSG_GPU_CMD_BATCH, json.dumps({"width": 320, "height": 180}).encode("utf-8")))
            t, payload = recv_packet(s)
            assert t == MSG_FRAME
            ts_ms, gpu_ms = struct.unpack("!If", payload[:8])
            jpg = payload[8:]
            assert jpg[:2] == b"\xff\xd8"  # Valid JPEG header
            assert gpu_ms >= 0.0
            assert ts_ms > 0
    finally:
        srv.stop()


def test_bridge_exit_on_disconnect():
    srv = GPUBridgeServer(
        host="127.0.0.1",
        port=0,
        capture_enabled=False,
        exit_on_disconnect=True,
        disconnect_grace_seconds=0.25,
    )
    srv.start_background()
    try:
        with socket.create_connection(("127.0.0.1", srv.port), timeout=5) as s:
            s.sendall(pack_packet(MSG_HELLO, json.dumps({"width": 320, "height": 180}).encode("utf-8")))
            t, _ = recv_packet(s)
            assert t == MSG_HELLO
        assert srv._shutdown_event.wait(timeout=3.0)
    finally:
        srv.stop()


def _wake_request(port: int, payload: dict) -> dict:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        data = b""
        while b"\n" not in data:
            chunk = s.recv(1024)
            if not chunk:
                break
            data += chunk
    return json.loads(data.decode("utf-8"))


def test_wake_service_auth_and_on_demand_launch():
    launched = []
    bridge = GPUBridgeServer(host="127.0.0.1", port=0, capture_enabled=False)

    # Reserve a free port for the mock wake target first
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        target_port = probe.getsockname()[1]

    def mock_launcher():
        launched.append(True)
        bridge.port = target_port
        bridge.start_background()
        return True, "started"

    wake = WakeService(
        token="secret-token-123",
        host="127.0.0.1",
        port=0,
        bridge_host="127.0.0.1",
        bridge_port=target_port,
        wait_timeout=5.0,
        launcher=mock_launcher,
    )
    wake.start_background()
    try:
        # Bad token must be rejected without launching
        bad = _wake_request(wake.port, {"cmd": "wake", "token": "wrong"})
        assert bad["ok"] is False
        assert launched == []

        # Valid wake triggers launcher and waits until bridge port opens
        ok = _wake_request(wake.port, {"cmd": "wake", "token": "secret-token-123"})
        assert ok["ok"] is True
        assert ok["started"] is True
        assert len(launched) == 1

        # Second wake sees port already open and does not re-launch
        again = _wake_request(wake.port, {"cmd": "wake", "token": "secret-token-123"})
        assert again["ok"] is True
        assert again["alreadyRunning"] is True
        assert len(launched) == 1
    finally:
        wake.stop()
        bridge.stop()
