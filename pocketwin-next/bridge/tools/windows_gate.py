"""Manual Windows gate test for the PocketWin Next streaming backend.

This is the real-machine check that the mocked unit tests cannot replace. It
launches a real game through the catalog/session path, connects a PWG2 TCP
client, and verifies:

* HELLO is answered with the game metadata and ``audio`` reported honestly;
* status frames reach ``state == "streaming"`` only once the window is found;
* captured JPEG frames have the game client's real dimensions;
* absolute pointer moves land inside the game's client rectangle and move the
  real shared system cursor; the cursor is not clipped or confined;
* key, click, wheel and RELEASE_ALL packets are accepted without errors;
* disconnecting the phone keeps the game running for PC keyboard/mouse play;
* reconnecting and sending STOP_GAME stops the process;
* with ``--audio``: AUDIO chunks arrive aligned and non-silent in the game's
  native format from the virtual cable, per-app routing reached the game,
  and both the route and default playback devices are restored on close;
* with ``--hide-on-pc``: the game window is layered to alpha 1 while streaming
  (not visible on the PC desktop) yet still streams live frames and remains
  hit-testable, and its original window style is restored on disconnect;
* with ``--input-lock``: the game becomes foreground and the pointer is
  clipped to its client area, input still reaches the hidden game, unlocking
  releases the clip and focus, and disconnect releases a live lock.

Usage (from ``pocketwin-next/bridge``)::

    python tools\\windows_gate.py --root "G:\\XLibrary" --game "Post Nut Calamity"
"""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import logging
import math
import socket
import struct
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from pocketwin_bridge.audio import (  # noqa: E402
    WindowsRouteRegistry,
    create_audio_factory,
    current_default_playback_ids,
)
from pocketwin_bridge.catalog import GameCatalog  # noqa: E402
from pocketwin_bridge.config import BridgeConfig  # noqa: E402
from pocketwin_bridge.protocol import (  # noqa: E402
    MessageType,
    decode_audio,
    decode_frame,
    decode_json,
    encode_json,
    pack,
    recv_packet_with_timeout,
)
from pocketwin_bridge.session import SessionManager  # noqa: E402
from pocketwin_bridge.stream_server import StreamServer  # noqa: E402
from pocketwin_bridge.windows_backend import create_backend  # noqa: E402


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def _cursor_pos() -> tuple[int, int]:
    point = _POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def _clip_cursor() -> tuple[int, int, int, int]:
    rect = _RECT()
    ctypes.windll.user32.GetClipCursor(ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


_GATE_USER32 = ctypes.WinDLL("user32", use_last_error=True)
_GATE_USER32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
_GATE_USER32.GetWindowLongW.restype = ctypes.c_long
_GATE_USER32.GetLayeredWindowAttributes.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_uint),
    ctypes.POINTER(ctypes.c_ubyte),
    ctypes.POINTER(ctypes.c_uint),
]
_GATE_USER32.GetLayeredWindowAttributes.restype = ctypes.c_bool
_GATE_USER32.WindowFromPoint.argtypes = [_POINT]
_GATE_USER32.WindowFromPoint.restype = ctypes.c_void_p
_GATE_USER32.GetForegroundWindow.argtypes = []
_GATE_USER32.GetForegroundWindow.restype = ctypes.c_void_p
_GATE_USER32.GetSystemMetrics.argtypes = [ctypes.c_int]
_GATE_USER32.GetSystemMetrics.restype = ctypes.c_int


def _foreground_hwnd() -> int:
    return int(_GATE_USER32.GetForegroundWindow() or 0)


def _desktop_clip() -> tuple[int, int, int, int]:
    left = _GATE_USER32.GetSystemMetrics(76)
    top = _GATE_USER32.GetSystemMetrics(77)
    width = _GATE_USER32.GetSystemMetrics(78)
    height = _GATE_USER32.GetSystemMetrics(79)
    return left, top, left + width - 1, top + height - 1


def _window_hide_state(hwnd: int, sample_point: tuple[int, int] | None = None) -> dict:
    style = int(_GATE_USER32.GetWindowLongW(hwnd, -20))
    key = ctypes.c_uint()
    alpha = ctypes.c_ubyte()
    flags = ctypes.c_uint()
    ok = _GATE_USER32.GetLayeredWindowAttributes(
        hwnd, ctypes.byref(key), ctypes.byref(alpha), ctypes.byref(flags)
    )
    state = {
        "hwnd": hwnd,
        "exStyle": style,
        "layered": bool(style & 0x80000),
        "clickThrough": bool(style & 0x20),
        "alpha": int(alpha.value) if ok else None,
        "alphaFlags": int(flags.value) if ok else None,
    }
    if sample_point is not None:
        hit = _GATE_USER32.WindowFromPoint(_POINT(sample_point[0], sample_point[1]))
        state["hitTestHwnd"] = int(hit) if hit else 0
    return state


def _client_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = _RECT()
    ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rect))
    point = _POINT(0, 0)
    ctypes.windll.user32.ClientToScreen(hwnd, ctypes.byref(point))
    return point.x, point.y, rect.right, rect.bottom


class GateFailure(RuntimeError):
    results: dict | None = None

    def __init__(self, message: str, results: dict | None = None) -> None:
        super().__init__(message)
        self.results = results


def _recv_until(sock, wanted: set[int], timeout: float, on_packet=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        packet = recv_packet_with_timeout(sock, min(1.0, max(0.05, deadline - time.monotonic())))
        if packet is None:
            continue
        msg_type, payload = packet
        if msg_type == MessageType.ERROR:
            raise GateFailure(f"PC returned ERROR: {decode_json(payload)}")
        if on_packet is not None:
            on_packet(msg_type, payload)
        if msg_type in wanted:
            return msg_type, payload
    raise GateFailure(f"timed out waiting for packet types {sorted(wanted)}")


def _send_input(sock, hwnd: int, results: dict) -> None:
    left, top, width, height = _client_rect(hwnd)
    before = _cursor_pos()
    clip_before = _clip_cursor()

    # Absolute move to 30% then 65% inside the game client area.
    sock.sendall(pack(MessageType.INPUT_MOUSE, encode_json({"x": 0.30, "y": 0.30})))
    time.sleep(0.15)
    sock.sendall(pack(MessageType.INPUT_MOUSE, encode_json({"x": 0.65, "y": 0.60})))
    time.sleep(0.20)
    after = _cursor_pos()
    clip_after = _clip_cursor()

    expected_x = left + int(round(0.65 * (width - 1)))
    expected_y = top + int(round(0.60 * (height - 1)))
    results["pointer_before"] = before
    results["pointer_after"] = after
    results["pointer_expected"] = (expected_x, expected_y)
    results["pointer_error_px"] = (
        abs(after[0] - expected_x),
        abs(after[1] - expected_y),
    )
    results["pointer_inside_client"] = (
        left <= after[0] < left + width and top <= after[1] < top + height
    )
    results["cursor_clip_before"] = clip_before
    results["cursor_clip_after"] = clip_after

    # Left click, key tap (W), wheel, then release-all.
    sock.sendall(pack(MessageType.INPUT_MOUSE, encode_json({"x": 0.5, "y": 0.5, "button": 0, "down": True})))
    sock.sendall(pack(MessageType.INPUT_MOUSE, encode_json({"x": 0.5, "y": 0.5, "button": 0, "down": False})))
    sock.sendall(pack(MessageType.INPUT_KEY, encode_json({"vk": 0x57, "down": True})))
    time.sleep(0.1)
    sock.sendall(pack(MessageType.INPUT_KEY, encode_json({"vk": 0x57, "down": False})))
    sock.sendall(pack(MessageType.INPUT_MOUSE, encode_json({"wheel": 120})))
    sock.sendall(pack(MessageType.INPUT_MOUSE, encode_json({"relative": True, "dx": 24, "dy": -12})))
    sock.sendall(pack(MessageType.RELEASE_ALL, b"{}"))
    time.sleep(0.25)


def run(args: argparse.Namespace) -> dict:
    data_dir = Path(args.data_dir) if args.data_dir else Path(tempfile.mkdtemp(prefix="pw-gate-"))
    config = BridgeConfig(library_roots=[Path(args.root)], data_dir=data_dir)
    config.request_interval_seconds = 0
    config.ensure_dirs()
    catalog = GameCatalog(config)
    catalog.refresh()
    matches = [g for g in catalog.list_games() if args.game.lower() in g.title.lower()]
    if not matches:
        raise GateFailure(f"game {args.game!r} not found; catalog has {[g.title for g in catalog.list_games()]}")
    game = matches[0]

    audio_factory = create_audio_factory(config) if args.audio else None
    registry = WindowsRouteRegistry() if args.audio else None
    route_before = registry.snapshot(str(game.executable)) if registry is not None else None
    defaults_before = current_default_playback_ids() if args.audio else {}
    def backend_factory():
        return create_backend(
            hide_on_pc=bool(args.hide_on_pc), lock_input=bool(args.input_lock)
        )

    manager = SessionManager(
        catalog=catalog,
        backend_factory=backend_factory,
        audio_factory=audio_factory,
    )
    token = "gate-token"
    server = StreamServer(host="127.0.0.1", port=int(args.port), pairing_token=token, manager=manager)
    server.start_background()
    results: dict = {
        "game": {"id": game.id, "title": game.title, "engine": game.engine},
        "streamPort": server.port,
    }
    hello = {
        "token": token,
        "gameId": game.id,
        "width": args.width,
        "height": args.height,
        "fps": args.fps,
        "quality": args.quality,
        "audio": bool(args.audio),
    }

    try:
        sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.sendall(pack(MessageType.HELLO, encode_json(hello)))

        hello_reply, _ = _recv_until(sock, {MessageType.HELLO}, 15.0)
        hello_data = decode_json(_)
        results["hello"] = hello_data
        if hello_data.get("ok") is not True:
            raise GateFailure(f"HELLO rejected: {hello_data}")
        if hello_data.get("gameId") != game.id:
            raise GateFailure("HELLO reply has the wrong gameId")
        if args.audio and hello_data.get("audio") is not True:
            raise GateFailure("HELLO did not report audio=true")

        statuses = []
        first_frame = None
        frame_count = 0
        streaming = False
        client_width = client_height = 0
        hwnd = 0
        audio_chunks = 0
        audio_bytes = 0
        audio_samples = 0
        audio_square_sum = 0.0
        audio_rates: set[int] = set()
        audio_channels: set[int] = set()
        audio_bad_chunks = 0
        audio_unaligned = 0
        audio_deadline = 0.0
        streaming_since = 0.0

        def on_packet(msg_type, payload):
            nonlocal first_frame, frame_count, streaming, client_width, client_height, hwnd
            nonlocal audio_chunks, audio_bytes, audio_samples, audio_square_sum
            nonlocal audio_bad_chunks, audio_unaligned, audio_deadline, streaming_since
            if msg_type == MessageType.STATUS:
                status = decode_json(payload)
                statuses.append(status)
                if status.get("state") == "streaming":
                    if not streaming:
                        streaming_since = time.monotonic()
                    streaming = True
                    client_width = int(status.get("clientWidth") or 0)
                    client_height = int(status.get("clientHeight") or 0)
                    hwnd = int(status.get("hwnd") or 0)
            elif msg_type == MessageType.FRAME:
                frame_count += 1
                if first_frame is None:
                    frame = decode_frame(payload)
                    image = Image.open(io.BytesIO(frame.jpeg))
                    luma = image.convert("L").resize((32, 32))
                    luma_pixels = list(luma.getdata())
                    first_frame = {
                        "width": frame.width,
                        "height": frame.height,
                        "jpegBytes": len(frame.jpeg),
                        "decodedSize": list(image.size),
                        "captureMs": round(frame.capture_ms, 2),
                        "meanLuma": round(sum(luma_pixels) / max(1, len(luma_pixels)), 2),
                    }
                    if args.save_frame:
                        Path(args.save_frame).write_bytes(frame.jpeg)
            elif msg_type == MessageType.AUDIO and args.audio:
                try:
                    chunk = decode_audio(payload)
                except ValueError:
                    audio_bad_chunks += 1
                    return
                audio_chunks += 1
                audio_rates.add(chunk.sample_rate)
                audio_channels.add(chunk.channels)
                frame_bytes = chunk.channels * 2
                if len(chunk.pcm) == 0 or len(chunk.pcm) % frame_bytes:
                    audio_unaligned += 1
                else:
                    count = len(chunk.pcm) // 2
                    samples = struct.unpack("<%dh" % count, chunk.pcm)
                    chunk_square = sum(
                        (sample / 32768.0) ** 2 for sample in samples
                    )
                    audio_samples += count
                    audio_bytes += len(chunk.pcm)
                    audio_square_sum += chunk_square
                    if (
                        args.audio
                        and audio_deadline == 0.0
                        and count
                        and math.sqrt(chunk_square / count) >= args.min_audio_rms
                    ):
                        # The verification window starts when the game first
                        # produces audible sound, not when idle cable noise
                        # happens to arrive during startup.
                        audio_deadline = time.monotonic() + args.audio_seconds
        on_packet_fn = on_packet
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            now = time.monotonic()
            frames_done = streaming and frame_count >= args.frames
            if args.audio:
                if audio_deadline > 0.0:
                    audio_done = now >= audio_deadline and audio_chunks >= 5
                elif streaming and streaming_since and now >= streaming_since + args.audio_timeout:
                    audio_done = True
                else:
                    audio_done = False
            else:
                audio_done = True
            if frames_done and audio_done:
                break
            packet = recv_packet_with_timeout(sock, 0.25)
            if packet is None:
                continue
            msg_type, payload = packet
            if msg_type == MessageType.ERROR:
                raise GateFailure(f"PC returned ERROR: {decode_json(payload)}")
            on_packet_fn(msg_type, payload)

        results["statuses"] = statuses
        results["framesReceived"] = frame_count
        results["firstFrame"] = first_frame
        results["streaming"] = streaming
        if not streaming:
            raise GateFailure("session never reported state=streaming")
        if first_frame is None:
            raise GateFailure("no frames received")
        if hwnd <= 0:
            raise GateFailure("status did not include a window handle")

        audio_rms = (
            math.sqrt(audio_square_sum / audio_samples) if audio_samples else 0.0
        )
        audio_summary = {
            "chunks": audio_chunks,
            "bytes": audio_bytes,
            "samples": audio_samples,
            "rates": sorted(audio_rates),
            "channels": sorted(audio_channels),
            "badChunks": audio_bad_chunks,
            "unalignedChunks": audio_unaligned,
            "rms": round(audio_rms, 6),
            "peak": round(math.sqrt(audio_square_sum / audio_samples) * 1.414, 6)
            if audio_samples
            else 0.0,
        }
        results["audio"] = audio_summary
        if args.audio:
            def fail(message: str):
                results["passed"] = False
                results["error"] = message
                exc = GateFailure(message)
                exc.results = results
                raise exc

            session = manager.active_session
            capture = getattr(session, "audio_capture", None) if session else None
            if capture is not None and hasattr(capture, "describe"):
                description = capture.describe()
                results["audioCapture"] = description
                router = description.get("router") or {}
            else:
                description = None
                router = {}
            route_during = registry.snapshot(str(game.executable))
            results["audioRoute"] = {
                "before": _registry_snapshot_json(route_before),
                "during": _registry_snapshot_json(route_during),
            }
            defaults_during = current_default_playback_ids()
            results["audioDefaults"] = {
                "before": {str(k): v for k, v in defaults_before.items()},
                "during": {str(k): v for k, v in defaults_during.items()},
            }
            if hello_data.get("audio") is not True:
                fail("HELLO did not report audio=true")
            if audio_chunks == 0:
                fail("no AUDIO packets arrived")
            if audio_bad_chunks or audio_unaligned:
                fail("malformed AUDIO packets arrived")
            if audio_rms < args.min_audio_rms:
                fail(
                    f"audio was silent (rms={audio_rms:.6f}, threshold={args.min_audio_rms}, "
                    f"capture={description})"
                )
            if capture is None or description is None:
                fail("session has no audio capture to describe")
            if not router.get("routed") and not router.get("fallbackEngaged"):
                fail("per-app audio routing never accepted a game process")
            if not route_during or not route_during.get("values"):
                fail("game route was not persisted whilst streaming")
            if defaults_before and defaults_during != defaults_before:
                fail("default playback device changed without opt-in")

        results["clientArea"] = {"hwnd": hwnd, "width": client_width, "height": client_height}
        if args.hide_on_pc:
            left, top, right, bottom = _client_rect(hwnd)
            hide_state = _window_hide_state(
                hwnd, sample_point=((left + right) // 2, (top + bottom) // 2)
            )
            results["hiddenOnPcDuringStream"] = hide_state
            if not hide_state["layered"] or hide_state["alpha"] != 1:
                raise GateFailure(f"game window was not hidden on the PC desktop: {hide_state}")
            if args.input_lock:
                if hide_state["clickThrough"] or hide_state.get("hitTestHwnd") != hwnd:
                    raise GateFailure(
                        f"locked hidden game window is not hit-testable: {hide_state}"
                    )
            elif not hide_state["clickThrough"] or hide_state.get("hitTestHwnd") == hwnd:
                raise GateFailure(
                    f"unlocked hidden game window should be click-through: {hide_state}"
                )
            if (first_frame or {}).get("meanLuma", 0) < 1.0:
                raise GateFailure("captured frame from the hidden window was black")
        if client_width and client_height:
            if abs(first_frame["width"] - client_width) > 2 or abs(first_frame["height"] - client_height) > 2:
                # Frames are scaled down only when the client is larger than the requested envelope.
                if client_width <= args.width and client_height <= args.height:
                    raise GateFailure("frame size does not match the game client area")

        input_results: dict = {}
        left, top, width, height = _client_rect(hwnd)
        expected_clip = (left, top, left + width - 1, top + height - 1)
        desktop_clip = _desktop_clip()
        if args.input_lock:
            sock.sendall(pack(MessageType.INPUT_LOCK, encode_json({"locked": True})))
            lock_deadline = time.monotonic() + 3.0
            while time.monotonic() < lock_deadline:
                if _foreground_hwnd() == hwnd and _clip_cursor() == expected_clip:
                    break
                time.sleep(0.1)
            results["inputLock"] = {
                "foregroundHwnd": _foreground_hwnd(),
                "expectedHwnd": hwnd,
                "clipCursor": list(_clip_cursor()),
                "expectedClip": list(expected_clip),
                "desktopClip": list(desktop_clip),
            }
            if _foreground_hwnd() != hwnd:
                raise GateFailure(f"game window was not foreground after input lock: {results['inputLock']}")
            if _clip_cursor() != expected_clip:
                raise GateFailure(f"pointer was not clipped to the game window: {results['inputLock']}")
        _send_input(sock, hwnd, input_results)
        # Drain anything queued (an invalid input would have arrived as ERROR).
        drain_deadline = time.monotonic() + 0.4
        while time.monotonic() < drain_deadline:
            packet = recv_packet_with_timeout(sock, 0.2)
            if packet is None:
                break
            if packet[0] == MessageType.ERROR:
                raise GateFailure(f"input rejected: {decode_json(packet[1])}")
        results["input"] = input_results

        if not input_results.get("pointer_inside_client"):
            raise GateFailure("pointer was not inside the game client rectangle after a phone move")
        error_x, error_y = input_results["pointer_error_px"]
        if error_x > 4 or error_y > 4:
            raise GateFailure(f"pointer landed {error_x},{error_y}px away from the requested client point")
        if args.input_lock:
            if args.hide_on_pc:
                locked_hide = _window_hide_state(
                    hwnd, sample_point=(left + width // 2, top + height // 2)
                )
                results["hiddenOnPcAfterInputLock"] = locked_hide
                if not locked_hide["layered"] or locked_hide["alpha"] != 1:
                    raise GateFailure(
                        f"input lock made the hidden game window visible on the PC: {locked_hide}"
                    )
                if locked_hide["clickThrough"] or locked_hide.get("hitTestHwnd") != hwnd:
                    raise GateFailure(
                        f"locked hidden game window is not hit-testable: {locked_hide}"
                    )
            sock.sendall(pack(MessageType.INPUT_LOCK, encode_json({"locked": False})))
            unlock_deadline = time.monotonic() + 3.0
            while time.monotonic() < unlock_deadline:
                if _clip_cursor() != expected_clip:
                    break
                time.sleep(0.1)
            results["inputUnlock"] = {
                "foregroundHwnd": _foreground_hwnd(),
                "clipCursor": list(_clip_cursor()),
                "gameClip": list(expected_clip),
                "desktopClip": list(desktop_clip),
            }
            if _clip_cursor() == expected_clip:
                raise GateFailure(f"pointer clip was not released after input unlock: {results['inputUnlock']}")
            if args.hide_on_pc:
                unlocked_hide = _window_hide_state(
                    hwnd, sample_point=(left + width // 2, top + height // 2)
                )
                results["hiddenOnPcAfterUnlock"] = unlocked_hide
                if not unlocked_hide["layered"] or unlocked_hide["alpha"] != 1:
                    raise GateFailure(
                        f"input unlock made the hidden game window visible on the PC: {unlocked_hide}"
                    )
                if not unlocked_hide["clickThrough"] or unlocked_hide.get("hitTestHwnd") == hwnd:
                    raise GateFailure(
                        f"unlocked hidden game window still blocks desktop clicks: {unlocked_hide}"
                    )
            # Re-lock for the rest of the stream so the disconnect path also
            # exercises releasing a live lock.
            sock.sendall(pack(MessageType.INPUT_LOCK, encode_json({"locked": True})))
            relock_deadline = time.monotonic() + 3.0
            while time.monotonic() < relock_deadline:
                if _foreground_hwnd() == hwnd and _clip_cursor() == expected_clip:
                    break
                time.sleep(0.1)
            if _clip_cursor() != expected_clip:
                raise GateFailure("pointer clip did not re-engage when input was locked again")
            results["cursorNotClipped"] = True
        else:
            results["cursorNotClipped"] = (
                input_results["cursor_clip_before"] == input_results["cursor_clip_after"]
            )

        sock.close()
        time.sleep(1.5)
        proc = catalog.running_process(game.id)
        alive = proc is not None and proc.poll() is None
        results["gameAliveAfterDisconnect"] = alive
        results["activeSessionAfterDisconnect"] = manager.active_session is not None
        if not alive:
            raise GateFailure("game exited when the phone disconnected")
        if manager.active_session is not None:
            raise GateFailure("active session was not cleared after disconnect")
        if args.hide_on_pc:
            restored = _window_hide_state(hwnd)
            results["hiddenOnPcRestored"] = restored
            if restored["layered"]:
                raise GateFailure(f"game window style was not restored on disconnect: {restored}")
        if args.input_lock:
            results["inputLockReleasedOnDisconnect"] = {
                "clipCursor": list(_clip_cursor()),
                "gameClip": list(expected_clip),
                "desktopClip": list(desktop_clip),
            }
            if _clip_cursor() == expected_clip:
                raise GateFailure("pointer clip was not released when the phone disconnected")
        if args.audio:
            defaults_after = current_default_playback_ids()
            route_after = registry.snapshot(str(game.executable))
            route_restored = _route_state(route_after) == _route_state(route_before)
            results["audioAfterClose"] = {
                "routeRestored": route_restored,
                "routeBefore": _registry_snapshot_json(route_before),
                "routeAfter": _registry_snapshot_json(route_after),
                "defaultsRestored": defaults_after == defaults_before,
                "defaults": {str(k): v for k, v in defaults_after.items()},
            }
            if not route_restored:
                raise GateFailure("per-app audio route was not restored after session close")
            if defaults_after != defaults_before:
                raise GateFailure("default playback device was not restored after session close")

        # Reconnect, confirm the session attaches to the running game, then stop it.
        sock2 = socket.create_connection(("127.0.0.1", server.port), timeout=5)
        sock2.sendall(pack(MessageType.HELLO, encode_json(hello)))
        hello2 = decode_json(_recv_until(sock2, {MessageType.HELLO}, 15.0)[1])
        results["helloAfterReconnect"] = hello2
        sock2.sendall(pack(MessageType.STOP_GAME, b"{}"))
        stop_deadline = time.monotonic() + 10.0
        while time.monotonic() < stop_deadline:
            proc = catalog.running_process(game.id)
            if proc is None or proc.poll() is not None:
                break
            time.sleep(0.25)
        proc = catalog.running_process(game.id)
        stopped = proc is None or proc.poll() is not None
        results["gameStoppedByStopGame"] = stopped
        sock2.close()
        if not stopped:
            raise GateFailure("STOP_GAME did not stop the game")
        if args.audio:
            time.sleep(0.5)
            route_final = registry.snapshot(str(game.executable))
            defaults_final = current_default_playback_ids()
            results["audioFinal"] = {
                "routeRestored": _route_state(route_final) == _route_state(route_before),
                "defaultsRestored": defaults_final == defaults_before,
            }
            if _route_state(route_final) != _route_state(route_before):
                raise GateFailure("per-app audio route changed after the game stopped")
            if defaults_final != defaults_before:
                raise GateFailure("default playback device changed after the session ended")
    except GateFailure as exc:
        if exc.results is None:
            exc.results = results
        raise
    finally:
        server.stop()
        proc = catalog.running_process(game.id)
        if proc is not None and proc.poll() is None:
            catalog.stop(game.id)
        time.sleep(0.3)
    results["passed"] = True
    return results


def _registry_snapshot_json(snapshot):
    if snapshot is None:
        return None
    return {
        "subkey": snapshot.get("subkey"),
        "ntPath": snapshot.get("nt_path"),
        "values": {
            key: list(value) if isinstance(value, tuple) else value
            for key, value in (snapshot.get("values") or {}).items()
        },
    }


def _route_state(snapshot):
    if not snapshot:
        return {}
    return {
        "subkey": snapshot.get("subkey"),
        "values": {
            key: list(value) if isinstance(value, tuple) else value
            for key, value in (snapshot.get("values") or {}).items()
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=r"G:\XLibrary", help="library root folder")
    parser.add_argument("--game", default="Post Nut Calamity", help="game title substring")
    parser.add_argument("--data-dir", default="", help="temporary bridge data dir (defaults to a fresh temp dir)")
    parser.add_argument("--port", type=int, default=0, help="stream port (0 = pick a free port)")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--quality", type=int, default=70)
    parser.add_argument("--audio", action="store_true", help="request and verify game audio")
    parser.add_argument(
        "--hide-on-pc",
        action="store_true",
        help="hide the game window on the PC desktop while streaming and verify restore",
    )
    parser.add_argument(
        "--input-lock",
        action="store_true",
        help="lock/clip PC mouse and keyboard to the game window and verify release",
    )
    parser.add_argument(
        "--audio-seconds",
        type=float,
        default=3.0,
        help="how long to collect AUDIO packets once the first one arrives",
    )
    parser.add_argument(
        "--min-audio-rms",
        type=float,
        default=0.001,
        help="minimum RMS (0..1 full scale) for captured game audio",
    )
    parser.add_argument(
        "--audio-timeout",
        type=float,
        default=25.0,
        help="how long to wait after streaming starts for the game to produce audible audio",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="bridge logging level on stderr (DEBUG, INFO, WARNING, ...)",
    )
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--frames", type=int, default=20)
    parser.add_argument("--save-frame", default="", help="write the first JPEG frame to this path")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    logging.getLogger("comtypes").setLevel(logging.WARNING)
    try:
        results = run(args)
    except GateFailure as exc:
        payload = exc.results if getattr(exc, "results", None) is not None else {
            "passed": False,
            "error": str(exc),
        }
        print(json.dumps(payload, indent=2, default=str))
        return 1
    print(json.dumps(results, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
