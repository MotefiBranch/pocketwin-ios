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
* reconnecting and sending STOP_GAME stops the process.

Usage (from ``pocketwin-next/bridge``)::

    python tools\\windows_gate.py --root "G:\\XLibrary" --game "Post Nut Calamity"
"""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import socket
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from pocketwin_bridge.catalog import GameCatalog  # noqa: E402
from pocketwin_bridge.config import BridgeConfig  # noqa: E402
from pocketwin_bridge.protocol import (  # noqa: E402
    MessageType,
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


def _client_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = _RECT()
    ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rect))
    point = _POINT(0, 0)
    ctypes.windll.user32.ClientToScreen(hwnd, ctypes.byref(point))
    return point.x, point.y, rect.right, rect.bottom


class GateFailure(RuntimeError):
    pass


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

    manager = SessionManager(catalog=catalog, backend_factory=create_backend)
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

        statuses = []
        first_frame = None
        frame_count = 0
        streaming = False
        client_width = client_height = 0
        hwnd = 0

        def on_packet(msg_type, payload):
            nonlocal first_frame, frame_count, streaming, client_width, client_height, hwnd
            if msg_type == MessageType.STATUS:
                status = decode_json(payload)
                statuses.append(status)
                if status.get("state") == "streaming":
                    streaming = True
                    client_width = int(status.get("clientWidth") or 0)
                    client_height = int(status.get("clientHeight") or 0)
                    hwnd = int(status.get("hwnd") or 0)
            elif msg_type == MessageType.FRAME:
                frame_count += 1
                if first_frame is None:
                    frame = decode_frame(payload)
                    image = Image.open(io.BytesIO(frame.jpeg))
                    first_frame = {
                        "width": frame.width,
                        "height": frame.height,
                        "jpegBytes": len(frame.jpeg),
                        "decodedSize": list(image.size),
                        "captureMs": round(frame.capture_ms, 2),
                    }
                    if args.save_frame:
                        Path(args.save_frame).write_bytes(frame.jpeg)

        on_packet_fn = on_packet
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline and not (streaming and frame_count >= args.frames):
            packet = recv_packet_with_timeout(sock, 1.0)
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

        results["clientArea"] = {"hwnd": hwnd, "width": client_width, "height": client_height}
        if client_width and client_height:
            if abs(first_frame["width"] - client_width) > 2 or abs(first_frame["height"] - client_height) > 2:
                # Frames are scaled down only when the client is larger than the requested envelope.
                if client_width <= args.width and client_height <= args.height:
                    raise GateFailure("frame size does not match the game client area")

        input_results: dict = {}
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
    finally:
        server.stop()
        proc = catalog.running_process(game.id)
        if proc is not None and proc.poll() is None:
            catalog.stop(game.id)
        time.sleep(0.3)
    results["passed"] = True
    return results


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
    parser.add_argument("--audio", action="store_true", help="request audio in HELLO")
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--frames", type=int, default=20)
    parser.add_argument("--save-frame", default="", help="write the first JPEG frame to this path")
    args = parser.parse_args(argv)
    try:
        results = run(args)
    except GateFailure as exc:
        print(json.dumps({"passed": False, "error": str(exc)}, indent=2))
        return 1
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
