from __future__ import annotations

import json
import socket
import time

import pytest

from pocketwin_bridge.protocol import (
    MessageType,
    decode_frame,
    decode_json,
    encode_json,
    pack,
    pop_packet,
    recv_packet,
)
from pocketwin_bridge.session import SessionManager
from pocketwin_bridge.stream_server import OutboundSender, StreamServer

from stream_fakes import FakeBackend, FakeCatalog, wait_until

TOKEN = "test-pairing-token"


@pytest.fixture()
def server_env():
    catalog = FakeCatalog()
    backends: list[FakeBackend] = []

    def factory():
        backend = FakeBackend()
        backends.append(backend)
        return backend

    manager = SessionManager(catalog=catalog, backend_factory=factory)
    server = StreamServer(host="127.0.0.1", port=0, pairing_token=TOKEN, manager=manager)
    server.start_background()
    try:
        yield server, manager, catalog, backends
    finally:
        server.stop()


def connect(server: StreamServer) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
    sock.settimeout(5)
    return sock


def hello_payload(**overrides) -> bytes:
    values = {
        "token": TOKEN,
        "gameId": "g_game",
        "width": 640,
        "height": 360,
        "fps": 60,
        "quality": 70,
        "audio": False,
    }
    values.update(overrides)
    return encode_json(values)


def recv_until(sock: socket.socket, wanted: int, timeout: float = 5.0):
    """Read packets until one of ``wanted`` type arrives; return it and others."""
    deadline = time.time() + timeout
    others = []
    while time.time() < deadline:
        msg_type, payload = recv_packet(sock)
        if msg_type == wanted:
            return payload, others
        others.append((msg_type, payload))
    raise AssertionError(f"did not receive packet type {wanted}")


def recv_error(sock: socket.socket) -> dict:
    msg_type, payload = recv_packet(sock)
    assert msg_type == MessageType.ERROR
    error = decode_json(payload)
    assert "message" in error and error["message"]
    return error


def test_wrong_token_is_rejected_before_anything_is_launched(server_env):
    server, manager, catalog, _ = server_env
    sock = connect(server)
    try:
        sock.sendall(pack(MessageType.HELLO, hello_payload(token="wrong")))
        error = recv_error(sock)
        assert error["code"] == "unauthorised"
        # Server closes the connection after rejecting.
        assert sock.recv(1) == b""
    finally:
        sock.close()
    assert catalog.launches == 0
    assert manager.describe() == {"active": False}


def test_non_hello_first_packet_is_rejected(server_env):
    server, _, catalog, _ = server_env
    sock = connect(server)
    try:
        sock.sendall(pack(MessageType.PING, b"hi"))
        error = recv_error(sock)
        assert error["code"] == "bad_hello"
    finally:
        sock.close()
    assert catalog.launches == 0


def test_invalid_hello_json_is_rejected(server_env):
    server, _, _, _ = server_env
    sock = connect(server)
    try:
        sock.sendall(pack(MessageType.HELLO, b"{not json"))
        assert recv_error(sock)["code"] == "bad_hello"
    finally:
        sock.close()


def test_unknown_game_returns_session_error(server_env):
    server, manager, catalog, _ = server_env
    sock = connect(server)
    try:
        sock.sendall(pack(MessageType.HELLO, hello_payload(gameId="g_missing")))
        error = recv_error(sock)
        assert error["code"] == "session_unavailable"
        assert "not in the PC catalog" in error["message"]
    finally:
        sock.close()
    assert catalog.launches == 0
    assert manager.describe() == {"active": False}


def test_valid_handshake_streams_frames_routes_input_and_releases_on_disconnect(server_env):
    server, manager, catalog, backends = server_env
    sock = connect(server)
    try:
        sock.sendall(pack(MessageType.HELLO, hello_payload()))
        hello_raw, others = recv_until(sock, MessageType.HELLO)
        hello = decode_json(hello_raw)
        assert hello["ok"] is True
        assert hello["protocol"] == "PWG2"
        assert hello["gameId"] == "g_game"
        assert hello["audio"] is False
        assert catalog.launches == 1
        assert manager.describe()["active"] is True

        payload, _ = recv_until(sock, MessageType.FRAME)
        frame = decode_frame(payload)
        assert (frame.width, frame.height) == (1600, 900)
        assert frame.jpeg.startswith(b"\xff\xd8")

        sock.sendall(pack(MessageType.PING, b"ping-data"))
        pong, _ = recv_until(sock, MessageType.PONG)
        assert pong == b"ping-data"

        backend = backends[0]
        sock.sendall(pack(MessageType.INPUT_KEY, encode_json({"vk": 0x57, "down": True})))
        sock.sendall(
            pack(
                MessageType.INPUT_MOUSE,
                encode_json({"x": 0.25, "y": 0.75, "button": 0, "down": True}),
            )
        )
        assert backend.sink.wait_for(
            lambda calls: ("key", 0x57, True) in calls and ("abs", 0.25, 0.75, 0, True) in calls
        )

        # The phone asks the bridge to lock PC input to the game, then releases it.
        sock.sendall(pack(MessageType.INPUT_LOCK, encode_json({"locked": True})))
        assert wait_until(lambda: backend.input_lock_calls == [True])
        sock.sendall(pack(MessageType.INPUT_LOCK, encode_json({"locked": False})))
        assert wait_until(lambda: backend.input_lock_calls == [True, False])

        # Invalid input gets an error packet but does not kill the stream.
        sock.sendall(pack(MessageType.INPUT_KEY, encode_json({"vk": 999, "down": True})))
        error, _ = recv_until(sock, MessageType.ERROR)
        assert decode_json(error)["code"] == "bad_input"
        payload, _ = recv_until(sock, MessageType.FRAME)
        assert decode_frame(payload).width == 1600

        # A second phone cannot take over the active session.
        second = connect(server)
        try:
            second.sendall(pack(MessageType.HELLO, hello_payload()))
            second_error = recv_error(second)
            assert second_error["code"] == "session_unavailable"
            assert "already active" in second_error["message"]
        finally:
            second.close()
    finally:
        sock.close()

    # Disconnect tears the session down and releases every held input.
    backend = backends[0]
    assert backend.sink.wait_for(
        lambda calls: ("key", 0x57, False) in calls and ("abs", 0.25, 0.75, 0, False) in calls
    )
    assert wait_until(lambda: manager.describe() == {"active": False})
    assert backend.closed is True
    assert backend.unbinds == 1
    assert catalog.proc.alive is True


def test_outbound_sender_survives_a_temporary_reader_stall():
    left, right = socket.socketpair()
    left.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    right.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    left.setblocking(False)
    sender = OutboundSender(left)
    payload = b"x" * (256 * 1024)
    try:
        sender.offer_frame(payload)
        # The peer does not read while the frame backs up in the kernel.
        time.sleep(0.6)
        assert sender.dead is False
        sender.finish()
        right.settimeout(2.0)
        received = bytearray()
        packet = None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                chunk = right.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            received.extend(chunk)
            packet = pop_packet(received)
            if packet is not None:
                break
        sender.wait_closed(timeout=3.0)
        assert sender.dead is False
        msg_type, body = packet
        assert msg_type == MessageType.FRAME
        assert body == payload
    finally:
        left.close()
        right.close()


def test_input_lock_requires_a_boolean(server_env):
    server, _, _, _ = server_env
    sock = connect(server)
    try:
        sock.sendall(pack(MessageType.HELLO, hello_payload()))
        recv_until(sock, MessageType.HELLO)
        sock.sendall(pack(MessageType.INPUT_LOCK, encode_json({"locked": "yes"})))
        payload, _ = recv_until(sock, MessageType.ERROR)
        assert decode_json(payload)["code"] == "bad_input"
    finally:
        sock.close()


def test_stop_game_ends_stream_and_stops_process(server_env):
    server, manager, catalog, backends = server_env
    sock = connect(server)
    try:
        sock.sendall(pack(MessageType.HELLO, hello_payload()))
        recv_until(sock, MessageType.HELLO)
        sock.sendall(pack(MessageType.INPUT_KEY, encode_json({"vk": 0x41, "down": True})))
        assert backends[0].sink.wait_for(lambda calls: ("key", 0x41, True) in calls)

        sock.sendall(pack(MessageType.STOP_GAME, b"{}"))
        assert wait_until(lambda: catalog.stops == 1)
        assert wait_until(lambda: manager.describe() == {"active": False})
        assert backends[0].sink.wait_for(lambda calls: ("key", 0x41, False) in calls)
        # The server closes the stream connection after stopping the game.
        deadline = time.time() + 3
        closed = False
        while time.time() < deadline:
            try:
                msg_type, payload = recv_packet(sock)
                if msg_type == MessageType.ERROR:
                    continue
            except (ConnectionError, OSError):
                closed = True
                break
        assert closed
    finally:
        sock.close()
    assert catalog.proc.alive is False


def test_audio_packets_reach_the_client_when_requested(server_env):
    from stream_fakes import FakeAudioCapture

    server, manager, _, _ = server_env
    audio = FakeAudioCapture()
    manager.audio_factory = lambda pid: audio
    sock = connect(server)
    try:
        sock.sendall(pack(MessageType.HELLO, hello_payload(audio=True)))
        hello = decode_json(recv_until(sock, MessageType.HELLO)[0])
        assert hello["audio"] is True
        payload, _ = recv_until(sock, MessageType.AUDIO)
        from pocketwin_bridge.protocol import decode_audio

        chunk = decode_audio(payload)
        assert (chunk.sample_rate, chunk.channels) == (44100, 2)
        assert chunk.pcm
        assert audio.started is True
    finally:
        sock.close()
    assert wait_until(lambda: manager.describe() == {"active": False})


def test_service_settings_survive_round_trip():
    # Guard against accidentally changing the wire constants the iOS client
    # will depend on.
    assert MessageType.HELLO == 0x01
    assert MessageType.FRAME == 0x20
    assert MessageType.AUDIO == 0x21
    assert MessageType.INPUT_KEY == 0x30
    assert MessageType.INPUT_MOUSE == 0x31
    assert MessageType.RELEASE_ALL == 0x32
    assert MessageType.INPUT_LOCK == 0x33
    assert MessageType.ERROR == 0x7F
    assert json.loads(encode_json({"ok": True})) == {"ok": True}
