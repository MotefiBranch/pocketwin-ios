from __future__ import annotations

import time

import pytest

from pocketwin_bridge.input import InputError
from pocketwin_bridge.protocol import HelloRequest, MessageType, encode_json
from pocketwin_bridge.session import SessionError, SessionManager

from stream_fakes import (
    FakeAudioCapture,
    FakeBackend,
    FakeCatalog,
    FakeClient,
    FakeSink,
    jpeg_bytes,
    wait_until,
)


def make_hello(**overrides) -> HelloRequest:
    values = dict(token="secret", game_id="g_game", fps=60, width=1280, height=720)
    values.update(overrides)
    return HelloRequest(**values)


def make_manager(backends=None, audio_factory=None):
    catalog = FakeCatalog()
    created = []

    def factory():
        backend = FakeBackend()
        created.append(backend)
        if backends is not None:
            backends.append(backend)
        return backend

    manager = SessionManager(
        catalog=catalog, backend_factory=factory, audio_factory=audio_factory
    )
    return manager, catalog, created


def test_session_streams_actual_frame_dimensions_and_closes_cleanly():
    manager, catalog, backends = make_manager()
    client = FakeClient()
    session = manager.open(make_hello(), client)

    assert catalog.launches == 1
    assert manager.describe()["active"] is True
    assert client.wait_for(lambda frames, audio, statuses: len(frames) >= 2)

    frames, _, statuses = client.snapshot()
    assert frames[0].width == 1600 and frames[0].height == 900
    assert frames[0].jpeg.startswith(b"\xff\xd8")
    assert any(status.get("state") == "streaming" for status in statuses)
    streaming_status = next(s for s in statuses if s.get("state") == "streaming")
    assert streaming_status["clientWidth"] == 1600
    assert streaming_status["targetWidth"] == 1280
    assert streaming_status["captureBackend"] == "fake"

    backend = backends[0]
    assert len(backend.bindings) == 1
    assert backend.bindings[0].hwnd == 1001

    # Route real input packets through the session, then close with keys held.
    session.handle_input(MessageType.INPUT_KEY, encode_json({"vk": 0x57, "down": True}))
    session.handle_input(
        MessageType.INPUT_MOUSE,
        encode_json({"x": 0.3, "y": 0.8, "button": 0, "down": True}),
    )
    assert backend.sink.snapshot() == [
        ("key", 0x57, True),
        ("abs", 0.3, 0.8, 0, True),
    ]

    session.close("test done")
    assert session.closed is True
    assert manager.describe() == {"active": False}
    assert backend.unbinds == 1
    assert backend.closed is True
    # Closing must release every held key and button.
    calls = backend.sink.snapshot()
    assert ("key", 0x57, False) in calls
    assert ("abs", 0.3, 0.8, 0, False) in calls
    # Closing twice is harmless and does not duplicate releases.
    session.close("again")
    assert backend.sink.snapshot() == calls
    assert any(s.get("state") == "stopped" for s in client.snapshot()[2])
    # The game itself keeps running for PC keyboard/mouse play.
    assert catalog.proc.alive is True


def test_session_sends_status_frames_until_window_appears():
    manager, _, backends = make_manager()
    original_factory = manager.backend_factory

    def delayed_factory():
        backend = original_factory()
        backend.window_after = 10**9  # no window yet while the game starts
        return backend

    manager.backend_factory = delayed_factory
    client = FakeClient()
    session = manager.open(make_hello(fps=30), client)
    backend = backends[-1]
    assert client.wait_for(lambda frames, audio, statuses: len(frames) >= 2)
    frames, _, statuses = client.snapshot()
    assert all(f.width == 1280 and f.height == 720 for f in frames)
    assert any("Launching Test Game" in s[0] for s in backend.status_calls)
    assert backend.bindings == []

    backend.window_after = 0
    assert client.wait_for(lambda frames, audio, statuses: any(f.width == 1600 for f in frames))
    assert len(backend.bindings) == 1
    session.close("done")


def test_session_closes_when_game_exits_and_notifies_manager():
    manager, catalog, backends = make_manager()
    client = FakeClient()
    session = manager.open(make_hello(), client)
    assert client.wait_for(lambda frames, audio, statuses: len(frames) >= 1)
    catalog.proc.alive = False
    assert wait_until(lambda: session.closed)
    assert manager.describe() == {"active": False}
    assert any(s.get("state") == "game_exited" for s in client.snapshot()[2])
    assert backends[0].unbinds == 1


def test_only_one_session_can_be_active_and_sessions_can_reopen_after_close():
    manager, catalog, _ = make_manager()
    first = manager.open(make_hello(), FakeClient())
    with pytest.raises(SessionError):
        manager.open(make_hello(), FakeClient())
    assert catalog.launches == 1

    manager.stop_game("g_game")
    assert first.closed is True
    assert catalog.stops == 1
    assert catalog.proc.alive is False

    second = manager.open(make_hello(), FakeClient())
    assert second.closed is False
    assert catalog.launches == 2
    second.close("done")


def test_unknown_game_fails_without_launching():
    manager, catalog, _ = make_manager()
    with pytest.raises(SessionError):
        manager.open(make_hello(game_id="g_missing"), FakeClient())
    assert catalog.launches == 0
    assert manager.describe() == {"active": False}


def test_invalid_input_is_rejected_and_not_forwarded():
    manager, _, backends = make_manager()
    session = manager.open(make_hello(), FakeClient())
    backend = backends[0]
    with pytest.raises(InputError):
        session.handle_input(MessageType.INPUT_KEY, encode_json({"vk": 999, "down": True}))
    with pytest.raises(InputError):
        session.handle_input(MessageType.INPUT_MOUSE, b"not json")
    with pytest.raises(InputError):
        session.handle_input(MessageType.INPUT_MOUSE, encode_json({"x": 2, "y": 0.5}))
    assert backend.sink.snapshot() == []

    session.handle_input(MessageType.INPUT_KEY, encode_json({"vk": 0x41, "down": True}))
    session.handle_input(MessageType.RELEASE_ALL, b"{}")
    assert backend.sink.snapshot() == [("key", 0x41, True), ("key", 0x41, False)]
    session.close("done")


def test_capture_errors_do_not_kill_the_session():
    manager, _, backends = make_manager()
    client = FakeClient()
    session = manager.open(make_hello(), client)
    backend = backends[0]
    assert client.wait_for(lambda frames, audio, statuses: len(frames) >= 1)
    backend.capture_error = RuntimeError("transient capture failure")
    assert client.wait_for(
        lambda frames, audio, statuses: any(s.get("state") == "error" for s in statuses)
    )
    assert session.closed is False
    before = len(backend.capture_calls)
    assert wait_until(lambda: len(backend.capture_calls) > before + 1)
    session.close("done")


def test_audio_chunks_flow_only_when_requested():
    audio = FakeAudioCapture()
    manager, _, _ = make_manager(audio_factory=lambda pid: audio)
    client = FakeClient()
    session = manager.open(make_hello(audio=True), client)
    assert client.wait_for(lambda frames, audio_chunks, statuses: len(audio_chunks) >= 2)
    assert all(chunk[:2] == (44100, 2) for chunk in client.snapshot()[1])
    session.close("done")
    assert audio.stopped.is_set()

    client2 = FakeClient()
    session2 = manager.open(make_hello(audio=False), client2)
    assert client2.wait_for(lambda frames, audio_chunks, statuses: len(frames) >= 1)
    assert client2.snapshot()[1] == []
    session2.close("done")
