from __future__ import annotations

import socket
import struct

import pytest

from pocketwin_bridge import protocol as p


def test_packet_round_trip_over_socketpair():
    a, b = socket.socketpair()
    try:
        a.sendall(p.pack(p.MessageType.PING, b"hello"))
        msg_type, payload = p.recv_packet(b)
        assert msg_type == p.MessageType.PING
        assert payload == b"hello"

        a.sendall(p.pack(p.MessageType.RELEASE_ALL, b""))
        msg_type, payload = p.recv_packet(b)
        assert msg_type == p.MessageType.RELEASE_ALL
        assert payload == b""
    finally:
        a.close()
        b.close()


def test_pop_packet_handles_partial_and_coalesced_buffers():
    first = p.pack(p.MessageType.PING, b"one")
    second = p.pack(p.MessageType.RELEASE_ALL, b"")
    buf = bytearray()
    for byte in first:
        buf.append(byte)
        packet = p.pop_packet(buf)
        if len(buf) == p.HEADER_SIZE - 1:
            assert packet is None
    assert packet == (p.MessageType.PING, b"one")
    assert buf == bytearray()
    buf.extend(first + second)
    assert p.pop_packet(buf) == (p.MessageType.PING, b"one")
    assert p.pop_packet(buf) == (p.MessageType.RELEASE_ALL, b"")
    assert p.pop_packet(buf) is None
    bad = bytearray(struct.pack("!4sBI", b"PWG1", 1, 0))
    with pytest.raises(p.ProtocolError):
        p.pop_packet(bad)


def test_parse_header_rejects_bad_magic_and_oversized_length():
    with pytest.raises(p.ProtocolError):
        p.parse_header(struct.pack("!4sBI", b"PWG1", 1, 0))
    with pytest.raises(p.ProtocolError):
        p.parse_header(struct.pack("!4sBI", b"PWG2", 1, p.MAX_PAYLOAD + 1))
    with pytest.raises(p.ProtocolError):
        p.parse_header(b"short")


def test_hello_defaults_and_validation():
    hello = p.parse_hello(p.encode_json({"token": "secret", "gameId": "g_abc-1"}))
    assert hello.token == "secret"
    assert hello.game_id == "g_abc-1"
    assert (hello.width, hello.height, hello.fps, hello.quality, hello.audio) == (
        1280,
        720,
        30,
        70,
        True,
    )
    assert hello.token == "secret"

    custom = p.parse_hello(
        p.encode_json(
            {
                "token": "t",
                "gameId": "g1",
                "width": 1920,
                "height": 1080,
                "fps": 60,
                "quality": 82,
                "audio": False,
            }
        )
    )
    assert (custom.width, custom.height, custom.fps, custom.quality, custom.audio) == (
        1920,
        1080,
        60,
        82,
        False,
    )

    for bad in (
        {"gameId": "g1"},
        {"token": "t"},
        {"token": "t", "gameId": "../evil"},
        {"token": "t", "gameId": "g1", "fps": 500},
        {"token": "t", "gameId": "g1", "quality": 5},
        {"token": "t", "gameId": "g1", "audio": "yes"},
        {"token": "t", "gameId": "g1", "width": True},
    ):
        with pytest.raises(p.ProtocolError):
            p.parse_hello(p.encode_json(bad))


def test_frame_round_trip_reports_actual_dimensions():
    jpeg = b"\xff\xd8\xff\xe0" + b"x" * 20 + b"\xff\xd9"
    encoded = p.encode_frame(1234, 12.5, 1600, 900, jpeg)
    frame = p.decode_frame(encoded)
    assert frame.timestamp_ms == 1234
    assert frame.capture_ms == pytest.approx(12.5, abs=0.01)
    assert frame.width == 1600
    assert frame.height == 900
    assert frame.jpeg == jpeg


def test_frame_rejects_missing_jpeg_and_bad_dimensions():
    with pytest.raises(p.ProtocolError):
        p.encode_frame(1, 1.0, 0, 10, b"\xff\xd8")
    with pytest.raises(p.ProtocolError):
        p.encode_frame(1, 1.0, 10, 10, b"")
    with pytest.raises(p.ProtocolError):
        p.decode_frame(b"\x00" * (p.FRAME_HEADER_SIZE + 4))
    with pytest.raises(p.ProtocolError):
        p.decode_frame(b"short")


def test_audio_round_trip_and_limits():
    pcm = b"\x01\x02" * 960
    chunk = p.decode_audio(p.encode_audio(44100, 2, pcm))
    assert (chunk.sample_rate, chunk.channels, chunk.pcm) == (44100, 2, pcm)
    with pytest.raises(p.ProtocolError):
        p.encode_audio(100, 2, pcm)
    with pytest.raises(p.ProtocolError):
        p.encode_audio(48000, 3, pcm)
    with pytest.raises(p.ProtocolError):
        p.decode_audio(struct.pack("!IH", 48000, 2))


def test_json_helpers_reject_non_objects():
    assert p.decode_json(p.encode_json({"a": 1})) == {"a": 1}
    with pytest.raises(p.ProtocolError):
        p.decode_json(b"[1,2]")
    with pytest.raises(p.ProtocolError):
        p.decode_json(b"not json")
