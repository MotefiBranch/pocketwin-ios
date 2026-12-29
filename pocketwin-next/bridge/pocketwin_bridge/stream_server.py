"""PWG2 TCP stream server for PocketWin Next.

Accepts authenticated phone connections, hands them to the session manager
and runs a bounded outbound queue. Video frames are latest-wins (a slow phone
simply skips frames), audio is capped at a small number of chunks so it can
never fall seconds behind the video, and control messages are never dropped.
"""

from __future__ import annotations

import hmac
import json
import logging
import select
import socket
import threading
import time
from collections import deque
from typing import Any, Optional

from .input import InputError
from .protocol import (
    MessageType,
    ProtocolError,
    decode_json,
    encode_audio,
    encode_frame,
    encode_json,
    pack,
    parse_hello,
    pop_packet,
    recv_packet,
)
from .session import SessionError, SessionManager, StreamClient

log = logging.getLogger("pocketwin.stream")


class OutboundSender:
    """Serialises packets to one client with bounded, lossy media queues."""

    AUDIO_QUEUE_LIMIT = 8
    # A client that accepts no bytes at all for this long is considered gone.
    # Brief Wi-Fi stalls (a few seconds) must not tear down the stream, and a
    # socket timeout must never interrupt sendall halfway through a packet.
    SEND_TIMEOUT = 10.0

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._condition = threading.Condition()
        self._frame: Optional[bytes] = None
        self._control: deque[bytes] = deque()
        self._audio: deque[bytes] = deque(maxlen=self.AUDIO_QUEUE_LIMIT)
        self._stopping = False
        self._draining = False
        self._dead = False
        self.dropped_frames = 0
        self.dropped_audio = 0
        self._thread = threading.Thread(target=self._run, name="pw-send", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------- producers
    def offer_frame(self, frame_payload: bytes) -> None:
        with self._condition:
            if self._stopping or self._dead:
                return
            if self._frame is not None:
                self.dropped_frames += 1
            self._frame = frame_payload
            self._condition.notify()

    def offer_audio(self, payload: bytes) -> None:
        with self._condition:
            if self._stopping or self._dead:
                return
            if len(self._audio) == self.AUDIO_QUEUE_LIMIT:
                self.dropped_audio += 1
            self._audio.append(pack(MessageType.AUDIO, payload))
            self._condition.notify()

    def offer_control(self, msg_type: int, payload: bytes) -> None:
        with self._condition:
            if self._dead:
                return
            self._control.append(pack(msg_type, payload))
            self._condition.notify()

    def send_status(self, status: dict[str, Any]) -> None:
        self.offer_control(MessageType.STATUS, encode_json(status))

    def send_error(self, message: str, code: str = "error") -> None:
        self.offer_control(MessageType.ERROR, encode_json({"code": code, "message": message}))

    # ---------------------------------------------------------------- closing
    def finish(self) -> None:
        """Stop accepting media, flush control messages, then stop."""
        with self._condition:
            self._draining = True
            self._condition.notify()

    def abort(self) -> None:
        with self._condition:
            self._stopping = True
            self._condition.notify()

    def wait_closed(self, timeout: float = 1.0) -> None:
        self._thread.join(timeout=timeout)
        if self._thread.is_alive():
            self.abort()
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._thread.join(timeout=0.5)

    @property
    def dead(self) -> bool:
        return self._dead

    # ------------------------------------------------------------------ loop
    def _send_all(self, packet: bytes) -> None:
        """Send every byte on a non-blocking socket without a partial timeout.

        ``socket.sendall`` on a socket with a timeout can raise after sending
        part of a packet, which corrupts the PWG2 framing. We instead keep a
        per-packet deadline and feed the remainder as the OS accepts it, so
        short phone stalls just apply backpressure without dropping the stream.
        """
        view = memoryview(packet)
        deadline = time.monotonic() + self.SEND_TIMEOUT
        while view:
            with self._condition:
                if self._stopping:
                    raise ConnectionError("sender stopped")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("phone stopped reading")
            try:
                _, writable, _ = select.select(
                    [], [self._sock], [], min(0.5, remaining)
                )
            except (OSError, ValueError) as exc:
                raise ConnectionError(str(exc)) from exc
            if not writable:
                continue
            try:
                sent = self._sock.send(view)
            except BlockingIOError:
                continue
            except InterruptedError:
                continue
            if sent <= 0:
                raise ConnectionError("socket closed while sending")
            view = view[sent:]

    def _run(self) -> None:
        try:
            while True:
                with self._condition:
                    while True:
                        if self._dead:
                            return
                        has_frame = self._frame is not None
                        has_control = bool(self._control)
                        has_audio = bool(self._audio)
                        if self._draining:
                            if has_control or has_frame or has_audio:
                                break
                            return
                        if self._stopping:
                            return
                        if has_frame or has_control or has_audio:
                            break
                        self._condition.wait(timeout=0.5)
                    if self._control:
                        packet = self._control.popleft()
                    elif self._frame is not None:
                        packet = pack(MessageType.FRAME, self._frame)
                        self._frame = None
                    elif self._audio:
                        packet = self._audio.popleft()
                    else:  # pragma: no cover - defensive
                        continue
                self._send_all(packet)
        except OSError as exc:
            if not self._stopping:
                log.info("Stream sender closed: %s", exc)
            with self._condition:
                self._dead = True
                self._stopping = True
                self._condition.notify_all()
        except Exception:  # pragma: no cover - defensive
            log.exception("Outbound sender crashed")
            with self._condition:
                self._dead = True
                self._stopping = True
                self._condition.notify_all()


class ClientLink(StreamClient):
    def __init__(self, sender: OutboundSender) -> None:
        self.sender = sender

    def offer_frame(self, frame) -> None:
        try:
            payload = encode_frame(
                frame.timestamp_ms, frame.capture_ms, frame.width, frame.height, frame.jpeg
            )
        except ProtocolError:
            return
        self.sender.offer_frame(payload)

    def offer_audio(self, sample_rate: int, channels: int, pcm: bytes) -> None:
        try:
            payload = encode_audio(sample_rate, channels, pcm)
        except ProtocolError:
            return
        self.sender.offer_audio(payload)

    def offer_status(self, status: dict[str, Any]) -> None:
        self.sender.send_status(status)


class StreamServer:
    """Threaded TCP server implementing the PWG2 handshake and packet loop."""

    HANDSHAKE_TIMEOUT = 10.0
    POLL_INTERVAL = 0.25

    def __init__(
        self,
        *,
        host: str,
        port: int,
        pairing_token: str,
        manager: SessionManager,
    ) -> None:
        self.host = host
        self.port = port
        self._token = pairing_token
        self.manager = manager
        self._sock: Optional[socket.socket] = None
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._clients: set[socket.socket] = set()
        self._clients_lock = threading.Lock()

    # ------------------------------------------------------------- lifecycle
    def start_background(self) -> threading.Thread:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.port))
        sock.listen(4)
        sock.settimeout(0.5)
        self._sock = sock
        self.port = sock.getsockname()[1]
        self._running = True
        self._thread = threading.Thread(target=self._accept_loop, name="pw-stream-accept", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._running = False
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        with self._clients_lock:
            clients = list(self._clients)
        for conn in clients:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        self.manager.shutdown()
        if self._thread is not None:
            self._thread.join(timeout=1.5)

    # ---------------------------------------------------------------- accept
    def _accept_loop(self) -> None:
        while self._running:
            try:
                conn, addr = self._sock.accept()  # type: ignore[union-attr]
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            with self._clients_lock:
                self._clients.add(conn)
            threading.Thread(
                target=self._handle_client, args=(conn, addr), name="pw-stream-client", daemon=True
            ).start()

    # ---------------------------------------------------------------- client
    def _check_token(self, supplied: str) -> bool:
        return hmac.compare_digest(supplied.encode("utf-8"), self._token.encode("utf-8"))

    def _handle_client(self, conn: socket.socket, addr: Any) -> None:
        sender: Optional[OutboundSender] = None
        session = None
        hello = None
        try:
            conn.settimeout(self.HANDSHAKE_TIMEOUT)
            try:
                msg_type, payload = recv_packet(conn)
                if msg_type != MessageType.HELLO:
                    self._reject(conn, "expected HELLO as the first packet", "bad_hello")
                    return
                hello = parse_hello(payload)
            except (ProtocolError, ConnectionError, OSError) as exc:
                self._reject(conn, str(exc) or "invalid handshake", "bad_hello")
                return

            if not self._check_token(hello.token):
                self._reject(conn, "A valid pairing token is required.", "unauthorised")
                return

            # From here on the socket is shared by the non-blocking receiver
            # loop and the OutboundSender thread. Never leave a socket timeout
            # active: it would turn a short phone stall into a failed sendall
            # that tears down the stream mid-packet.
            conn.setblocking(False)
            sender = OutboundSender(conn)
            try:
                session = self.manager.open(hello, ClientLink(sender))
            except SessionError as exc:
                sender.send_error(str(exc), "session_unavailable")
                sender.finish()
                sender.wait_closed(timeout=2.0)
                return

            sender.offer_control(
                MessageType.HELLO,
                encode_json(
                    {
                        "ok": True,
                        "protocol": "PWG2",
                        "gameId": session.game_id,
                        "title": session.game_title,
                        "width": hello.width,
                        "height": hello.height,
                        "fps": hello.fps,
                        "quality": hello.quality,
                        "audio": hello.audio and session.audio_capture is not None,
                    }
                ),
            )

            incoming = bytearray()
            stop_reading = False
            while (
                self._running
                and not session.closed
                and not sender.dead
                and not stop_reading
            ):
                try:
                    readable, _, _ = select.select(
                        [conn], [], [], self.POLL_INTERVAL
                    )
                except (OSError, ValueError):
                    break
                if not readable:
                    continue
                while True:
                    try:
                        chunk = conn.recv(65536)
                    except BlockingIOError:
                        break
                    except InterruptedError:
                        continue
                    except (ConnectionError, OSError):
                        stop_reading = True
                        break
                    if not chunk:
                        stop_reading = True
                        break
                    incoming.extend(chunk)
                while not stop_reading:
                    try:
                        packet = pop_packet(incoming)
                    except ProtocolError as exc:
                        sender.send_error(str(exc), "bad_packet")
                        stop_reading = True
                        break
                    if packet is None:
                        break
                    msg_type, payload = packet
                    self._handle_packet(session, sender, msg_type, payload)
                    if msg_type == MessageType.STOP_GAME:
                        stop_reading = True
                        break
        except Exception:
            log.exception("Stream client handler failed")
        finally:
            if session is not None:
                session.close("client disconnected")
            if sender is not None:
                sender.finish()
                sender.wait_closed(timeout=1.5)
            with self._clients_lock:
                self._clients.discard(conn)
            try:
                conn.close()
            except OSError:
                pass

    def _handle_packet(
        self, session, sender: OutboundSender, msg_type: int, payload: bytes
    ) -> None:
        try:
            if msg_type == MessageType.STOP_GAME:
                self.manager.stop_game(session.game_id)
                return
            if msg_type == MessageType.PING:
                sender.offer_control(MessageType.PONG, payload)
                return
            if msg_type in {
                MessageType.INPUT_KEY,
                MessageType.INPUT_MOUSE,
                MessageType.RELEASE_ALL,
                MessageType.INPUT_LOCK,
            }:
                session.handle_input(msg_type, payload)
                return
            sender.send_error("Unsupported packet type.", "bad_packet")
        except InputError as exc:
            sender.send_error(str(exc), "bad_input")
        except ValueError as exc:
            sender.send_error(str(exc), "bad_input")

    def _reject(self, conn: socket.socket, message: str, code: str) -> None:
        packet = pack(
            MessageType.ERROR,
            encode_json({"code": code, "message": message}),
        )
        try:
            conn.sendall(packet)
        except OSError:
            pass


def create_stream_server(
    *,
    host: str,
    port: int,
    pairing_token: str,
    manager: SessionManager,
) -> StreamServer:
    return StreamServer(host=host, port=port, pairing_token=pairing_token, manager=manager)
