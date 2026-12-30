"""Game streaming session: window discovery, frame capture and input routing.

A session exists for one game while a phone is watching. It launches (or
attaches to) the catalog process, waits for the game's main window, captures
its client area and hands frames to the connected client. On every exit path
it releases all injected keys/buttons, drops any pointer confinement and
stops its threads. The game itself keeps running so PC keyboard and mouse
remain first-class inputs until the player stops it.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

from .catalog import CatalogError, GameCatalog
from .input import InputError, InputRouter, InputSink
from .protocol import Frame, HelloRequest, MessageType, decode_json

log = logging.getLogger("pocketwin.session")


class SessionError(RuntimeError):
    """Raised when a stream session cannot be started."""


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    client_width: int
    client_height: int
    is_unity: bool = False


@dataclass(frozen=True)
class CapturedFrame:
    jpeg: bytes
    width: int
    height: int
    capture_ms: float
    timestamp_ms: int


class SessionBackend(Protocol):
    """Platform services needed by a streaming session."""

    backend_name: str

    def find_window(self, pid: int) -> Optional[WindowInfo]: ...

    def capture(
        self, window: WindowInfo, target_width: int, target_height: int, quality: int
    ) -> Optional[CapturedFrame]: ...

    def status(
        self, text: str, width: int, height: int, quality: int
    ) -> CapturedFrame: ...

    def bind(self, window: Optional[WindowInfo]) -> None: ...

    def unbind(self) -> None: ...

    def input_sink(self) -> InputSink: ...

    def set_input_lock(self, locked: bool) -> None: ...

    def close(self) -> None: ...


class StreamClient(Protocol):
    """Sink for packets produced by a session."""

    def offer_frame(self, frame: Frame) -> None: ...

    def offer_audio(self, sample_rate: int, channels: int, pcm: bytes) -> None: ...

    def offer_status(self, status: dict[str, Any]) -> None: ...


class AudioCapture(Protocol):
    def start(self, on_chunk: Callable[[int, int, bytes], None], stop_event: threading.Event) -> None: ...

    def stop(self) -> None: ...


class StreamSession:
    def __init__(
        self,
        *,
        game_id: str,
        game_title: str,
        pid: int,
        hello: HelloRequest,
        backend: SessionBackend,
        is_process_alive: Callable[[], bool],
        audio_capture: Optional[AudioCapture] = None,
    ) -> None:
        self.game_id = game_id
        self.game_title = game_title
        self.pid = pid
        self.hello = hello
        self.backend = backend
        self.is_process_alive = is_process_alive
        self.audio_capture = audio_capture

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._closed = False
        self._window: Optional[WindowInfo] = None
        self._client: Optional[StreamClient] = None
        self._router = InputRouter(backend.input_sink())
        self._threads: list[threading.Thread] = []
        self._on_closed: Optional[Callable[["StreamSession"], None]] = None
        self._window_announced = False

    # ------------------------------------------------------------- lifecycle
    def set_on_closed(self, callback: Callable[["StreamSession"], None]) -> None:
        self._on_closed = callback

    def start(self, client: StreamClient) -> None:
        with self._lock:
            if self._closed:
                raise SessionError("The stream session is already closed.")
            self._client = client
            self._threads = [
                threading.Thread(target=self._capture_loop, name="pw-capture", daemon=True)
            ]
            if self.audio_capture is not None and self.hello.audio:
                self._threads.append(
                    threading.Thread(target=self._audio_thread, name="pw-audio", daemon=True)
                )
            for thread in self._threads:
                thread.start()

    def close(self, reason: str = "closed") -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
            client = self._client
            self._client = None
            window = self._window
            self._window = None

        # Release injected state first so the desktop is never left with a
        # stuck key or button, even if a backend call below misbehaves.
        try:
            self._router.release_all()
        except Exception:
            log.exception("Failed to release held inputs while closing session")
        if self.audio_capture is not None:
            try:
                self.audio_capture.stop()
            except Exception:
                log.exception("Failed to stop audio capture")
        try:
            self.backend.unbind()
        except Exception:
            log.exception("Failed to release window binding")
        try:
            self.backend.close()
        except Exception:
            log.exception("Failed to close capture backend")

        current = threading.current_thread()
        for thread in self._threads:
            if thread is not current:
                thread.join(timeout=2.0)

        if client is not None:
            try:
                client.offer_status({"state": "stopped", "reason": reason})
            except Exception:
                pass
        if self._on_closed is not None:
            try:
                self._on_closed(self)
            except Exception:
                log.exception("Session close callback failed")

        if window is not None:
            log.info("Stream session for %s closed (%s)", self.game_title, reason)

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def window(self) -> Optional[WindowInfo]:
        with self._lock:
            return self._window

    # ---------------------------------------------------------------- capture
    def _capture_loop(self) -> None:
        interval = 1.0 / max(1, self.hello.fps)
        status_interval = 0.35
        last_status = 0.0
        last_window: Optional[WindowInfo] = None

        while not self._stop.is_set():
            started = time.perf_counter()
            try:
                if not self.is_process_alive():
                    client = self._client
                    if client is not None:
                        client.offer_status({"state": "game_exited"})
                    self._stop.set()
                    self.close("game exited")
                    break

                window = self._window
                if window is None or not self._window_still_valid(window):
                    window = self.backend.find_window(self.pid)
                    with self._lock:
                        self._window = window
                    if window is None:
                        last_window = None
                        if started - last_status >= status_interval:
                            last_status = started
                            frame = self.backend.status(
                                f"Launching {self.game_title}…",
                                self.hello.width,
                                self.hello.height,
                                self.hello.quality,
                            )
                            self._offer_captured(frame)
                        self._stop.wait(0.1)
                        continue
                    if window != last_window:
                        try:
                            self.backend.bind(window)
                        except Exception:
                            log.exception("Failed to bind game window")
                        last_window = window

                if not self._window_announced:
                    self._window_announced = True
                    self._send_status(
                        {
                            "state": "streaming",
                            "gameId": self.game_id,
                            "title": self.game_title,
                            "hwnd": window.hwnd,
                            "windowTitle": window.title,
                            "clientWidth": window.client_width,
                            "clientHeight": window.client_height,
                            "targetWidth": self.hello.width,
                            "targetHeight": self.hello.height,
                            "fps": self.hello.fps,
                            "captureBackend": self.backend.backend_name,
                        }
                    )

                frame = self.backend.capture(
                    window,
                    self.hello.width,
                    self.hello.height,
                    self.hello.quality,
                )
                if frame is None:
                    if started - last_status >= status_interval:
                        last_status = started
                        frame = self.backend.status(
                            f"Waiting for {self.game_title}…",
                            self.hello.width,
                            self.hello.height,
                            self.hello.quality,
                        )
                        self._offer_captured(frame)
                else:
                    self._offer_captured(frame)
            except Exception as exc:  # keep streaming through transient errors
                log.exception("Capture loop error")
                self._send_status({"state": "error", "message": str(exc)})
                self._stop.wait(0.25)

            elapsed = time.perf_counter() - started
            if elapsed < interval:
                # time.sleep uses Python's high-resolution Windows timer while
                # threading.Event.wait rounds sub-ms timeouts up to the ~15.6 ms
                # system tick. Waiting on the event here capped a 30 fps loop at
                # ~25 fps whenever capture finished a few ms early.
                time.sleep(interval - elapsed)

    def _window_still_valid(self, window: WindowInfo) -> bool:
        # The backend returns None from find_window once the window is gone;
        # a cheap validity check is delegated through an optional attribute.
        checker = getattr(self.backend, "window_valid", None)
        if checker is None:
            return True
        try:
            return bool(checker(window))
        except Exception:
            return False

    def _offer_captured(self, frame: CapturedFrame) -> None:
        client = self._client
        if client is None:
            return
        client.offer_frame(
            Frame(
                timestamp_ms=frame.timestamp_ms,
                capture_ms=frame.capture_ms,
                width=frame.width,
                height=frame.height,
                jpeg=frame.jpeg,
            )
        )

    def _send_status(self, status: dict[str, Any]) -> None:
        client = self._client
        if client is not None:
            client.offer_status(status)

    # ------------------------------------------------------------------ audio
    def _audio_thread(self) -> None:
        assert self.audio_capture is not None

        def on_chunk(sample_rate: int, channels: int, pcm: bytes) -> None:
            client = self._client
            if client is not None and not self._stop.is_set():
                client.offer_audio(sample_rate, channels, pcm)

        try:
            self.audio_capture.start(on_chunk, self._stop)
        except Exception:
            log.exception("Audio capture failed")

    # ------------------------------------------------------------------ input
    def handle_input(self, msg_type: int, payload: bytes) -> None:
        """Apply one input packet from the phone. Raises InputError if invalid."""
        if self._closed:
            return
        try:
            data = decode_json(payload) if payload else {}
            if msg_type == MessageType.INPUT_KEY:
                self._router.handle_key(data)
            elif msg_type == MessageType.INPUT_MOUSE:
                self._router.handle_mouse(data)
            elif msg_type == MessageType.RELEASE_ALL:
                self._router.release_all()
            elif msg_type == MessageType.INPUT_LOCK:
                locked = data.get("locked")
                if not isinstance(locked, bool):
                    raise InputError("locked must be a boolean")
                self.set_input_lock(locked)
            else:
                raise InputError("unsupported input packet")
        except InputError:
            raise
        except ValueError as exc:
            raise InputError(str(exc)) from exc

    def release_all_inputs(self) -> None:
        self._router.release_all()

    def set_input_lock(self, locked: bool) -> None:
        """Focus and clip the PC pointer to this game, or release it."""
        if self._closed:
            return
        self.backend.set_input_lock(bool(locked))


class SessionManager:
    """Owns the single active streaming session for the bridge."""

    def __init__(
        self,
        *,
        catalog: GameCatalog,
        backend_factory: Callable[[], SessionBackend],
        audio_factory: Optional[Callable[[int], Optional[AudioCapture]]] = None,
    ) -> None:
        self.catalog = catalog
        self.backend_factory = backend_factory
        self.audio_factory = audio_factory
        self._lock = threading.RLock()
        self._session: Optional[StreamSession] = None

    @property
    def active_session(self) -> Optional[StreamSession]:
        with self._lock:
            return self._session

    def describe(self) -> dict[str, Any]:
        session = self.active_session
        if session is None or session.closed:
            return {"active": False}
        return {
            "active": True,
            "gameId": session.game_id,
            "title": session.game_title,
            "pid": session.pid,
            "hasWindow": session.window is not None,
        }

    def open(self, hello: HelloRequest, client: StreamClient) -> StreamSession:
        with self._lock:
            if self._session is not None and not self._session.closed:
                raise SessionError("A game stream is already active. Close it on the other device first.")
            game = self.catalog.get(hello.game_id)
            if game is None:
                # Phone asks double as PC checks: a game downloaded since the
                # last scan can still be launched by its stable ID.
                try:
                    self.catalog.refresh_if_stale(0.0)
                except Exception:
                    log.exception("Could not rescan the library before launch")
                game = self.catalog.get(hello.game_id)
            if game is None:
                raise SessionError("That game is not in the PC catalog.")
            try:
                launched = self.catalog.launch(hello.game_id)
            except CatalogError as exc:
                raise SessionError(str(exc)) from exc
            pid = int(launched["pid"])
            backend = self.backend_factory()
            audio: Optional[AudioCapture] = None
            if self.audio_factory is not None:
                try:
                    audio = self.audio_factory(pid)
                except Exception:
                    log.exception("Could not create audio capture for pid %s", pid)
                    audio = None
            proc = self.catalog.running_process(hello.game_id)
            session = StreamSession(
                game_id=hello.game_id,
                game_title=game.title,
                pid=pid,
                hello=hello,
                backend=backend,
                is_process_alive=lambda: proc is not None and proc.poll() is None,
                audio_capture=audio if hello.audio else None,
            )
            session.set_on_closed(self._forget)
            self._session = session
            try:
                session.start(client)
            except Exception:
                session.close("start failed")
                raise
            return session

    def _forget(self, session: StreamSession) -> None:
        with self._lock:
            if self._session is session:
                self._session = None

    def close_active(self, reason: str = "bridge stopping") -> None:
        session = self.active_session
        if session is not None:
            session.close(reason)

    def stop_game(self, game_id: str) -> bool:
        session = self.active_session
        if session is not None and session.game_id == game_id:
            session.close("stopped by phone")
        return self.catalog.stop(game_id)

    def shutdown(self) -> None:
        self.close_active("bridge stopping")
