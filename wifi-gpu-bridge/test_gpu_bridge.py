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
