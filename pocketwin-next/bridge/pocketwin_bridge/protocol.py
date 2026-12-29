"""PWG2 wire protocol for the PocketWin Next game stream.

Transport is a plain TCP socket on the configured ``streamPort``. Every packet
is a 9-byte header followed by the payload::

    "PWG2" | type (uint8) | payload length (uint32, big endian) | payload

The first packet from the phone must be ``HELLO`` containing the pairing
token and the catalog game ID. The token is never logged and never echoed
back. Frames are JPEG images with their actual pixel dimensions in the packet
so the client never has to guess the aspect ratio of the game window.
"""

from __future__ import annotations

import json
import socket
import struct
from dataclasses import dataclass
from enum import IntEnum
from typing import Any, Optional

MAGIC = b"PWG2"
HEADER_FMT = "!4sBI"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MAX_PAYLOAD = 32 * 1024 * 1024
FRAME_HEADER_FMT = "!IfHH"
FRAME_HEADER_SIZE = struct.calcsize(FRAME_HEADER_FMT)
AUDIO_HEADER_FMT = "!IH"
AUDIO_HEADER_SIZE = struct.calcsize(AUDIO_HEADER_FMT)


class MessageType(IntEnum):
    HELLO = 0x01
    PING = 0x02
    PONG = 0x03
    STOP_GAME = 0x11
    STATUS = 0x12
    FRAME = 0x20
    AUDIO = 0x21
    INPUT_KEY = 0x30
    INPUT_MOUSE = 0x31
    RELEASE_ALL = 0x32
    INPUT_LOCK = 0x33
    ERROR = 0x7F


class ProtocolError(ValueError):
    """Raised for malformed or out-of-range protocol data."""


@dataclass(frozen=True)
class Frame:
    timestamp_ms: int
    capture_ms: float
    width: int
    height: int
    jpeg: bytes


@dataclass(frozen=True)
class AudioChunk:
    sample_rate: int
    channels: int
    pcm: bytes


@dataclass(frozen=True)
class HelloRequest:
    token: str
    game_id: str
    width: int = 1280
    height: int = 720
    fps: int = 30
    quality: int = 70
    audio: bool = True


def pack(msg_type: int | MessageType, payload: bytes = b"") -> bytes:
    if not isinstance(payload, (bytes, bytearray)):
        raise TypeError("payload must be bytes")
    body = bytes(payload)
    if len(body) > MAX_PAYLOAD:
        raise ProtocolError("payload is too large")
    return struct.pack(HEADER_FMT, MAGIC, int(msg_type), len(body)) + body


def parse_header(header: bytes) -> tuple[int, int]:
    if len(header) != HEADER_SIZE:
        raise ProtocolError("short header")
    magic, msg_type, length = struct.unpack(HEADER_FMT, header)
    if magic != MAGIC:
        raise ProtocolError("invalid magic")
    if length > MAX_PAYLOAD:
        raise ProtocolError("packet is too large")
    return msg_type, length


def encode_json(value: Any) -> bytes:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def decode_json(payload: bytes) -> dict[str, Any]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProtocolError("invalid JSON payload") from exc
    if not isinstance(value, dict):
        raise ProtocolError("JSON payload must be an object")
    return value


def _clamped_int(value: Any, name: str, minimum: int, maximum: int, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError(f"{name} must be a number")
    number = int(value)
    if number < minimum or number > maximum:
        raise ProtocolError(f"{name} must be between {minimum} and {maximum}")
    return number


def parse_hello(payload: bytes) -> HelloRequest:
    raw = decode_json(payload)
    token = raw.get("token")
    game_id = raw.get("gameId")
    if not isinstance(token, str) or not token:
        raise ProtocolError("HELLO is missing the pairing token")
    if not isinstance(game_id, str) or not game_id or len(game_id) > 64:
        raise ProtocolError("HELLO is missing a valid gameId")
    if not all(ch.isalnum() or ch in "_-" for ch in game_id):
        raise ProtocolError("HELLO gameId has invalid characters")
    audio = raw.get("audio", True)
    if not isinstance(audio, bool):
        raise ProtocolError("audio must be a boolean")
    return HelloRequest(
        token=token,
        game_id=game_id,
        width=_clamped_int(raw.get("width"), "width", 320, 3840, 1280),
        height=_clamped_int(raw.get("height"), "height", 240, 2160, 720),
        fps=_clamped_int(raw.get("fps"), "fps", 1, 60, 30),
        quality=_clamped_int(raw.get("quality"), "quality", 20, 95, 70),
        audio=audio,
    )


def encode_frame(timestamp_ms: int, capture_ms: float, width: int, height: int, jpeg: bytes) -> bytes:
    if width < 1 or height < 1 or width > 65535 or height > 65535:
        raise ProtocolError("frame dimensions are out of range")
    if not jpeg:
        raise ProtocolError("frame has no JPEG data")
    header = struct.pack(
        FRAME_HEADER_FMT,
        int(timestamp_ms) & 0xFFFFFFFF,
        max(0.0, float(capture_ms)),
        width,
        height,
    )
    return header + jpeg


def decode_frame(payload: bytes) -> Frame:
    if len(payload) <= FRAME_HEADER_SIZE:
        raise ProtocolError("frame payload is too short")
    timestamp_ms, capture_ms, width, height = struct.unpack(
        FRAME_HEADER_FMT, payload[:FRAME_HEADER_SIZE]
    )
    jpeg = payload[FRAME_HEADER_SIZE:]
    if width == 0 or height == 0:
        raise ProtocolError("frame dimensions are invalid")
    if not jpeg.startswith(b"\xff\xd8"):
        raise ProtocolError("frame is not a JPEG")
    return Frame(timestamp_ms, capture_ms, width, height, jpeg)


def encode_audio(sample_rate: int, channels: int, pcm: bytes) -> bytes:
    if sample_rate < 8000 or sample_rate > 192000:
        raise ProtocolError("audio sample rate is out of range")
    if channels < 1 or channels > 2:
        raise ProtocolError("audio channel count is out of range")
    return struct.pack(AUDIO_HEADER_FMT, int(sample_rate), int(channels)) + pcm


def decode_audio(payload: bytes) -> AudioChunk:
    if len(payload) <= AUDIO_HEADER_SIZE:
        raise ProtocolError("audio payload is too short")
    sample_rate, channels = struct.unpack(AUDIO_HEADER_FMT, payload[:AUDIO_HEADER_SIZE])
    if sample_rate < 8000 or sample_rate > 192000:
        raise ProtocolError("audio sample rate is out of range")
    if channels < 1 or channels > 2:
        raise ProtocolError("audio channel count is out of range")
    return AudioChunk(sample_rate, channels, payload[AUDIO_HEADER_SIZE:])


def pop_packet(buffer: bytearray) -> Optional[tuple[int, bytes]]:
    """Remove and return one complete packet from a non-blocking read buffer.

    Returns None when the buffer does not yet hold a full header/payload and
    raises ProtocolError as soon as enough bytes exist to know the header is
    invalid (instead of waiting for a payload that will never make sense).
    """
    if len(buffer) < HEADER_SIZE:
        return None
    msg_type, length = parse_header(bytes(buffer[:HEADER_SIZE]))
    total = HEADER_SIZE + length
    if len(buffer) < total:
        return None
    payload = bytes(buffer[HEADER_SIZE:total])
    del buffer[:total]
    return msg_type, payload


def recv_exact(sock: socket.socket, count: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        chunk = sock.recv(count - len(chunks))
        if not chunk:
            raise ConnectionError("socket closed")
        chunks.extend(chunk)
    return bytes(chunks)


def recv_packet(sock: socket.socket) -> tuple[int, bytes]:
    header = recv_exact(sock, HEADER_SIZE)
    msg_type, length = parse_header(header)
    payload = recv_exact(sock, length) if length else b""
    return msg_type, payload


def recv_packet_with_timeout(sock: socket.socket, timeout: float) -> Optional[tuple[int, bytes]]:
    """Receive one packet, returning None when the socket times out or closes."""
    previous = sock.gettimeout()
    sock.settimeout(timeout)
    try:
        return recv_packet(sock)
    except (socket.timeout, TimeoutError, ConnectionError, OSError):
        return None
    finally:
        try:
            sock.settimeout(previous)
        except OSError:
            pass
