from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Optional


def jpeg_bytes(tag: bytes = b"fake") -> bytes:
    return b"\xff\xd8\xff\xe0" + tag + b"\xff\xd9"


class FakeProc:
    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self.alive = True
        self.terminated = False
        self.killed = False

    def poll(self):
        return None if self.alive else 0

    def terminate(self) -> None:
        self.terminated = True
        self.alive = False

    def kill(self) -> None:
        self.killed = True
        self.alive = False

    def wait(self, timeout=None):
        return 0


@dataclass
class FakeGame:
    id: str
    title: str


class FakeCatalog:
    def __init__(self) -> None:
        self.games = {"g_game": FakeGame("g_game", "Test Game")}
        self.proc = FakeProc()
        self.launches = 0
        self.stops = 0

    def get(self, game_id):
        return self.games.get(game_id)

    def launch(self, game_id, extra_args=None):
        if game_id not in self.games:
            raise AssertionError("launch called for unknown game")
        self.launches += 1
        self.proc.alive = True
        return {"ok": True, "gameId": game_id, "pid": self.proc.pid, "alreadyRunning": False}

    def running_process(self, game_id):
        return self.proc if self.proc.alive else None

    def stop(self, game_id) -> bool:
        self.stops += 1
        was_alive = self.proc.alive
        self.proc.terminate()
        return was_alive


class FakeSink:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls: list[tuple] = []
        self.event = threading.Event()

    def _record(self, *call) -> None:
        with self.lock:
            self.calls.append(call)
            self.event.set()

    def key(self, vk, down):
        self._record("key", vk, down)

    def mouse_absolute(self, x, y, button, down):
        self._record("abs", round(x, 4), round(y, 4), button, down)

    def mouse_relative(self, dx, dy, button, down):
        self._record("rel", dx, dy, button, down)

    def wheel(self, delta):
        self._record("wheel", delta)

    def snapshot(self):
        with self.lock:
            return list(self.calls)

    def wait_for(self, predicate, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate(self.snapshot()):
                return True
            time.sleep(0.01)
        return predicate(self.snapshot())


class FakeBackend:
    def __init__(self) -> None:
        self.backend_name = "fake"
        self.sink = FakeSink()
        self.window_after = 0  # number of find_window calls before a window appears
        self.find_calls = 0
        self.window_present = True
        self.windows = []
        self.bindings = []
        self.input_lock_calls: list[bool] = []
        self.unbinds = 0
        self.closed = False
        self.capture_calls = []
        self.status_calls = []
        self.capture_error: Optional[Exception] = None
        self.frames_ready = threading.Event()

    def find_window(self, pid):
        self.find_calls += 1
        if not self.window_present or self.find_calls <= self.window_after:
            return None
        from pocketwin_bridge.session import WindowInfo

        window = WindowInfo(hwnd=1001, title="Test Game", client_width=1600, client_height=900, is_unity=True)
        self.windows.append(window)
        return window

    def window_valid(self, window):
        return self.window_present

    def capture(self, window, target_width, target_height, quality):
        self.capture_calls.append((window, target_width, target_height, quality))
        if self.capture_error is not None:
            error = self.capture_error
            self.capture_error = None
            raise error
        from pocketwin_bridge.session import CapturedFrame

        self.frames_ready.set()
        return CapturedFrame(
            jpeg=jpeg_bytes(bytes([len(self.capture_calls) % 250])),
            width=1600,
            height=900,
            capture_ms=4.5,
            timestamp_ms=1000 + len(self.capture_calls),
        )

    def status(self, text, width, height, quality):
        self.status_calls.append((text, width, height, quality))
        from pocketwin_bridge.session import CapturedFrame

        return CapturedFrame(
            jpeg=jpeg_bytes(b"status"),
            width=width,
            height=height,
            capture_ms=1.0,
            timestamp_ms=1,
        )

    def bind(self, window):
        self.bindings.append(window)

    def unbind(self):
        self.unbinds += 1

    def input_sink(self):
        return self.sink

    def set_input_lock(self, locked):
        self.input_lock_calls.append(bool(locked))

    def close(self):
        self.closed = True


class FakeClient:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.frames = []
        self.audio = []
        self.statuses = []
        self.event = threading.Event()

    def offer_frame(self, frame):
        with self.lock:
            self.frames.append(frame)
            self.event.set()

    def offer_audio(self, sample_rate, channels, pcm):
        with self.lock:
            self.audio.append((sample_rate, channels, pcm))
            self.event.set()

    def offer_status(self, status):
        with self.lock:
            self.statuses.append(status)
            self.event.set()

    def snapshot(self):
        with self.lock:
            return (list(self.frames), list(self.audio), list(self.statuses))

    def wait_for(self, predicate, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate(*self.snapshot()):
                return True
            time.sleep(0.01)
        return predicate(*self.snapshot())


class FakeAudioCapture:
    def __init__(self) -> None:
        self.started = False
        self.stopped = threading.Event()
        self.chunks_sent = 0

    def start(self, on_chunk, stop_event):
        self.started = True
        while not stop_event.is_set():
            on_chunk(44100, 2, b"\x01\x00" * 64)
            self.chunks_sent += 1
            time.sleep(0.01)

    def stop(self):
        self.stopped.set()


def wait_until(predicate, timeout=3.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()
