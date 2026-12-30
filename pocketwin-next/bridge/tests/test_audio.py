from __future__ import annotations

import os
import sys
import threading
import time
import types

import pytest

from pocketwin_bridge import audio
from pocketwin_bridge.audio import (
    ALL_ROLES,
    BoundedChunkQueue,
    CaptureDevice,
    PcmChunker,
    ProcessTreeAudioRouter,
    VirtualCableAudioCapture,
    create_audio_factory,
    packed_device_id,
    resolve_capture_device,
)


def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class FakePolicy:
    def __init__(self, hr_for=None, default_hr=0):
        self.hr_for = hr_for or {}
        self.default_hr = default_hr
        self.calls = []
        self.closed = False

    def set_route(self, pid, role, packed):
        self.calls.append((pid, role, packed))
        fn = self.hr_for.get(pid)
        if callable(fn):
            return fn(role, packed)
        if fn is not None:
            return fn
        return self.default_hr

    def close(self):
        self.closed = True


class FakeRegistry:
    def __init__(self, snapshots=None):
        self.snapshots = snapshots or {}
        self.snapshot_calls = []
        self.restore_calls = []

    def snapshot(self, exe):
        self.snapshot_calls.append(exe)
        return self.snapshots.get(exe, {"values": {}})

    def restore(self, exe, snapshot):
        self.restore_calls.append((exe, snapshot))


class FakeFallback:
    def __init__(self, engage_result=True):
        self.engage_result = engage_result
        self.engage_calls = 0
        self.restore_calls = 0

    def engage(self):
        self.engage_calls += 1
        return self.engage_result

    def restore(self):
        self.restore_calls += 1


def test_registry_path_matching_tolerates_volume_renumbering(monkeypatch):
    class Key:
        def __init__(self, values):
            self.values = values

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    entries = {
        "aaa_0": r"\Device\HarddiskVolume6\Games\Other\other.exe",
        "d203833a_0": r"\Device\HarddiskVolume9\XLibrary\Post Nut Calamity\v0.4.2\Post Nut Calamity.exe",
    }

    def open_key(hive, path, *args):
        if path == audio.WindowsRouteRegistry.ROOT:
            return Key(entries)
        name = path.rsplit("\\", 1)[-1]
        if name in entries:
            return Key(entries[name])
        raise FileNotFoundError(path)

    winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER=0,
        KEY_READ=1,
        OpenKey=open_key,
        QueryInfoKey=lambda key: (len(key.values), 0, 0),
        EnumKey=lambda key, index: list(key.values)[index],
        QueryValueEx=lambda key, name: (key.values, 1),
    )
    monkeypatch.setitem(sys.modules, "winreg", winreg)
    registry = audio.WindowsRouteRegistry()
    # Current boot maps G: to volume 10 while the stored key says volume 9.
    found = registry._find_subkey(
        r"\Device\HarddiskVolume10\XLibrary\Post Nut Calamity\v0.4.2\Post Nut Calamity.exe"
    )
    assert found == "d203833a_0"
    assert registry._find_subkey(r"\Device\HarddiskVolume10\Nope\nope.exe") is None


def test_registry_restore_drops_duplicate_key_made_on_renumbered_volume(monkeypatch):
    exe = r"\Device\HarddiskVolume10\XLibrary\Post Nut Calamity\v0.4.2\Post Nut Calamity.exe"
    old_path = r"\Device\HarddiskVolume9\XLibrary\Post Nut Calamity\v0.4.2\Post Nut Calamity.exe"
    keys = {
        "d203833a_0": {"": (old_path, 1), "0": (1, "old")},
        "b29c72c2_0": {"": (exe, 1), "0": (1, "new")},
    }

    class Key:
        def __init__(self, values=None, names=None):
            self.values = values
            self.names = names

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def open_key(hive, path, *args):
        if path == audio.WindowsRouteRegistry.ROOT:
            return Key(names=sorted(keys))
        name = path.rsplit("\\", 1)[-1]
        if name not in keys:
            raise FileNotFoundError(path)
        return Key(values=keys[name])

    def delete_key(hive, path):
        name = path.rsplit("\\", 1)[-1]
        if name not in keys:
            raise FileNotFoundError(path)
        del keys[name]

    def enum_value(key, index):
        names = list(key.values)
        if index >= len(names):
            raise OSError
        name = names[index]
        kind, value = key.values[name]
        return name, value, kind

    winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER=0,
        KEY_READ=1,
        KEY_ALL_ACCESS=2,
        OpenKey=open_key,
        QueryInfoKey=lambda key: (
            len(key.names or ()), len(key.values or {})
        ),
        EnumKey=lambda key, index: key.names[index],
        QueryValueEx=lambda key, name: key.values[name],
        EnumValue=enum_value,
        DeleteValue=lambda key, name: key.values.pop(name),
        SetValueEx=lambda key, name, reserved, kind, value: key.values.__setitem__(
            name, (kind, value)
        ),
        DeleteKey=delete_key,
    )
    monkeypatch.setitem(sys.modules, "winreg", winreg)
    monkeypatch.setattr(audio, "os", types.SimpleNamespace(name="nt"))
    registry = audio.WindowsRouteRegistry()
    monkeypatch.setattr(registry, "_nt_path", lambda path: exe)
    snapshot = {
        "subkey": "d203833a_0",
        "subkeys": ["d203833a_0"],
        "values": {"0": (1, "old")},
    }
    registry.restore(exe, snapshot)
    assert "b29c72c2_0" not in keys
    assert keys["d203833a_0"]["0"] == (1, "old")
    assert keys["d203833a_0"][""] == (old_path, 1)


def make_router(**overrides):
    root_pid = overrides.pop("root_pid", 10)
    policy = overrides.pop("policy", FakePolicy())
    registry = overrides.pop("registry", FakeRegistry())
    tree = overrides.pop("process_tree", lambda pid: [10])
    exes = overrides.pop("exes", {10: r"C:\Games\One\game.exe"})
    render = overrides.pop("render_lookup", lambda name: "{0.0.0.00000000}.{device}")
    kwargs = dict(
        route_device_name="CABLE-B Input",
        policy=policy,
        registry=registry,
        process_tree=lambda pid: list(tree(pid)) if callable(tree) else list(tree),
        exe_lookup=lambda pid: exes.get(pid),
        render_lookup=render,
        poll_interval=0.01,
        fallback_grace_seconds=0.0,
    )
    kwargs.update(overrides)
    router = ProcessTreeAudioRouter(root_pid, **kwargs)
    return router, policy, registry


def test_packed_device_id_matches_windows_policy_format():
    assert (
        packed_device_id("{0.0.0.00000000}.{abc}")
        == r"\\?\SWD#MMDEVAPI#{0.0.0.00000000}.{abc}#{e6327cad-dcec-4949-ae8a-991e976a79d2}"
    )


def test_router_routes_whole_tree_and_restores_everything_on_stop():
    state = {"pids": [10, 11]}
    router, policy, registry = make_router(process_tree=lambda root: state["pids"])

    router._tick()
    assert router._routed == {10, 11}
    for pid in (10, 11):
        routed = [(role, packed) for p, role, packed in policy.calls if p == pid]
        assert [role for role, _ in routed] == list(ALL_ROLES)
        assert all(packed is not None and "CABLE" not in packed for _, packed in routed)
    assert registry.snapshot_calls == [r"C:\Games\One\game.exe"]

    router._tick()
    # Already-routed PIDs are not re-sent every tick.
    assert len(policy.calls) == 6

    state["pids"] = [10]
    router._tick()
    cleared = [(pid, role, packed) for pid, role, packed in policy.calls if packed is None]
    assert (11, 0, None) in cleared
    assert 11 not in router._routed

    router.stop()
    cleared_pids = {pid for pid, role, packed in policy.calls if packed is None}
    assert cleared_pids == {10, 11}
    assert registry.restore_calls == [(r"C:\Games\One\game.exe", {"values": {}})]


def test_router_reasserts_route_for_existing_stream_after_interval():
    clock = {"now": 0.0}
    router, policy, _ = make_router(clock=lambda: clock["now"])
    router._tick()
    assert len(policy.calls) == 3  # one PID, three roles

    # Within the interval nothing is re-sent.
    clock["now"] = 0.5
    router._tick()
    assert len(policy.calls) == 3

    # After the interval the route is re-asserted so a stream that opened on
    # the old default endpoint is moved to the cable.
    clock["now"] = 1.1
    router._tick()
    assert len(policy.calls) == 6
    assert [role for _, role, packed in policy.calls[3:]] == list(ALL_ROLES)
    assert all(packed is not None for _, _, packed in policy.calls[3:])

    # The next window stays quiet again until another interval passes.
    clock["now"] = 1.5
    router._tick()
    assert len(policy.calls) == 6
    clock["now"] = 2.2
    router._tick()
    assert len(policy.calls) == 9
    router.stop()


def test_router_waits_for_audio_session_then_routes():
    # E_INVALIDARG until the process owns a live audio session.
    failures = {"left": 2}

    def hr(role, packed):
        if packed is not None and failures["left"] > 0:
            failures["left"] -= 1
            return 0x80070057
        return 0

    policy = FakePolicy(hr_for={10: hr})
    router, policy, _ = make_router(policy=policy)
    router._tick()
    assert router._routed == set()
    # A partially accepted route is tracked so cleanup still clears it.
    assert router._touched == {10}
    router._tick()
    assert router._routed == {10}
    router.stop()


def test_router_tracks_new_children_and_uses_exe_paths():
    state = {"pids": [20]}
    exes = {20: r"C:\Games\One\game.exe", 21: r"C:\Games\One\child.exe"}
    router, policy, registry = make_router(
        root_pid=20, process_tree=lambda root: state["pids"], exes=exes
    )
    router._tick()
    assert router._routed == {20}
    state["pids"] = [20, 21]
    router._tick()
    assert router._routed == {20, 21}
    assert set(registry.snapshot_calls) == {exes[20], exes[21]}
    router.stop()
    assert {pid for pid, _, packed in policy.calls if packed is None} == {20, 21}
    assert {exe for exe, _ in registry.restore_calls} == set(exes.values())


def test_router_without_policy_does_not_touch_registry():
    state = {"pids": [30]}
    registry = FakeRegistry()
    router, _, registry = make_router(
        policy=None, registry=registry, process_tree=lambda root: state["pids"], allow_default_swap=False
    )
    router._tick()
    assert router._routed == set()
    assert registry.snapshot_calls == []
    router.stop()


def test_default_swap_is_never_used_unless_enabled():
    router, policy, _ = make_router(
        policy=FakePolicy(default_hr=0x80070057), fallback_swap=None, allow_default_swap=False
    )
    router._tick()
    assert router._routed == set()
    router.stop()

    # Even with a swap object available, explicit fallback is gated by the flag.
    swap = FakeFallback()
    router2, _, _ = make_router(
        policy=FakePolicy(default_hr=0x80070057), fallback_swap=swap, allow_default_swap=False
    )
    router2._tick()
    assert swap.engage_calls == 0
    router2.stop()


def test_default_swap_engages_after_grace_and_restores():
    clock = {"now": 0.0}
    swap = FakeFallback(True)
    router, _, _ = make_router(
        policy=FakePolicy(default_hr=0x80070057),
        fallback_swap=swap,
        allow_default_swap=True,
        fallback_grace_seconds=2.0,
        clock=lambda: clock["now"],
    )
    router._tick()
    assert swap.engage_calls == 0
    clock["now"] = 1.0
    router._tick()
    assert swap.engage_calls == 0
    clock["now"] = 2.5
    router._tick()
    assert swap.engage_calls == 1
    router._tick()
    assert swap.engage_calls == 1  # only once
    router.stop()
    assert swap.restore_calls == 1


def test_default_swap_skipped_when_per_app_route_works():
    clock = {"now": 0.0}
    swap = FakeFallback(True)
    router, _, _ = make_router(
        fallback_swap=swap,
        allow_default_swap=True,
        fallback_grace_seconds=1.0,
        clock=lambda: clock["now"],
    )
    clock["now"] = 5.0
    router._tick()
    assert router._routed == {10}
    assert swap.engage_calls == 0
    router.stop()
    assert swap.restore_calls == 0


def test_router_start_and_stop_are_thread_safe():
    started = threading.Event()
    policy = FakePolicy()
    original = policy.set_route

    def recording(pid, role, packed):
        started.set()
        return original(pid, role, packed)

    policy.set_route = recording
    router, _, registry = make_router(policy=policy)
    router.start()
    assert started.wait(2.0)
    assert wait_until(lambda: 10 in router._routed)
    router.stop()
    assert router.policy is None  # owned policy released with the worker
    assert registry.restore_calls


def test_chunker_aligns_across_arbitrary_blocks():
    chunker = PcmChunker(frame_bytes=4, frames_per_chunk=3)
    assert chunker.chunk_bytes == 12
    assert chunker.feed(b"\x01" * 5) == []
    assert chunker.feed(b"\x02" * 8) == [b"\x01" * 5 + b"\x02" * 7]
    # One leftover 0x02 byte stays buffered across later feeds.
    assert chunker.feed(b"\x03" * 4) == []
    assert chunker.feed(b"\x03" * 7) == [b"\x02" + b"\x03" * 11]


def test_bounded_queue_drops_oldest_and_tracks_drops():
    queue = BoundedChunkQueue(2)
    queue.push(b"one")
    queue.push(b"two")
    queue.push(b"three")
    assert queue.dropped == 1
    assert queue.pop(0.01) == b"two"
    assert queue.pop(0.01) == b"three"
    assert queue.pop(0.01) is None
    queue.close()


class FakeStream:
    def __init__(self, on_block=None):
        self.on_block = on_block
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class FakeCaptureRouter:
    def __init__(self):
        self.starts = 0
        self.stops = 0
        self.started = threading.Event()
        self.stopped = threading.Event()

    def start(self):
        self.starts += 1
        self.started.set()

    def stop(self):
        self.stops += 1
        self.stopped.set()


def test_virtual_cable_capture_streams_aligned_20ms_chunks_and_tears_down():
    device = CaptureDevice(
        index=5, name="CABLE-B Output (VB-Audio Cable B)", host_api="Windows WASAPI",
        sample_rate=48000, channels=2,
    )
    stream = FakeStream()
    chunk_sizes = [1000, 2000, 1920, 500]

    def stream_factory(dev, callback):
        assert dev is device
        stream.callback = callback
        return stream

    router = FakeCaptureRouter()
    capture = VirtualCableAudioCapture(
        4242,
        device_resolver=lambda name: device,
        stream_factory=stream_factory,
        router_factory=lambda pid: router if pid == 4242 else None,
        jitter_chunks=8,
    )
    emitted = []
    stop_event = threading.Event()
    started = threading.Event()

    def on_chunk(rate, channels, pcm):
        emitted.append((rate, channels, pcm))
        started.set()

    thread = threading.Thread(target=capture.start, args=(on_chunk, stop_event))
    thread.start()
    assert wait_until(lambda: hasattr(stream, "callback"))
    assert wait_until(router.started.is_set)
    payload = b"".join(bytes([i % 251]) for i in range(5000))
    # Feed odd-sized blocks to exercise the chunker and bounded queue.
    for start in range(0, len(payload), 500):
        stream.callback(payload[start : start + 500], 500, None, None)
    assert started.wait(2.0)
    stop_event.set()
    thread.join(timeout=3.0)
    assert not thread.is_alive()
    assert emitted
    assert all(rate == 48000 and channels == 2 for rate, channels, _ in emitted)
    assert all(len(pcm) == 3840 for _, _, pcm in emitted)
    assert stream.started and stream.stopped and stream.closed
    assert router.starts == 1 and router.stops == 1


def test_virtual_cable_capture_stops_via_stop_method():
    device = CaptureDevice(index=5, name="CABLE-B Output", host_api="Windows WASAPI", sample_rate=44100, channels=2)
    stream = FakeStream()
    capture = VirtualCableAudioCapture(
        1,
        device_resolver=lambda name: device,
        stream_factory=lambda dev, cb: stream,
        router_factory=lambda pid: FakeCaptureRouter(),
    )
    stop_event = threading.Event()
    thread = threading.Thread(target=capture.start, args=(lambda *a: None, stop_event))
    thread.start()
    assert wait_until(lambda: stream.started)
    capture.stop()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert stream.stopped and stream.closed


def test_virtual_cable_capture_reports_missing_device_honestly():
    calls = []
    capture = VirtualCableAudioCapture(
        1,
        device_resolver=lambda name: None,
        stream_factory=lambda dev, cb: calls.append("stream"),
    )
    capture.start(lambda *a: None, threading.Event())
    assert calls == []


def test_resolve_capture_device_prefers_wasapi_and_skips_outputs(monkeypatch):
    fake_sd = types.SimpleNamespace(
        query_hostapis=lambda: [
            {"name": "MME"},
            {"name": "Windows DirectSound"},
            {"name": "Windows WASAPI"},
        ],
        query_devices=lambda: [
            {"name": "CABLE-B Output (MME)", "hostapi": 0, "max_input_channels": 8, "default_samplerate": 44100.0},
            {"name": "CABLE-B Input (WASAPI)", "hostapi": 2, "max_input_channels": 0, "default_samplerate": 48000.0},
            {"name": "CABLE-B Output (WASAPI)", "hostapi": 2, "max_input_channels": 2, "default_samplerate": 48000.0},
            {"name": "Speakers (Realtek)", "hostapi": 2, "max_input_channels": 0, "default_samplerate": 48000.0},
        ],
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
    device = resolve_capture_device("CABLE-B Output")
    assert device is not None
    assert device.index == 2
    assert device.host_api == "Windows WASAPI"
    assert device.sample_rate == 48000
    assert device.channels == 2
    assert resolve_capture_device("No Such Device") is None


def test_audio_factory_respects_config_flag():
    config = types.SimpleNamespace(
        audio_enabled=False,
        audio_capture_device="CABLE-B Output",
        audio_playback_device="CABLE-B Input",
        audio_allow_default_swap=False,
        audio_jitter_chunks=8,
        audio_fallback_grace_seconds=2.0,
    )
    assert create_audio_factory(config) is None
    if os.name == "nt":
        config.audio_enabled = True
        factory = create_audio_factory(config)
        assert callable(factory)
        capture = factory(1234)
        assert isinstance(capture, VirtualCableAudioCapture)
        assert capture.game_pid == 1234
        assert capture.allow_default_swap is False
    else:
        config.audio_enabled = True
        assert create_audio_factory(config) is None


def make_host_isolator(policy, registry, *, game_pids, session_pids, exes, **overrides):
    render = overrides.pop(
        "render",
        lambda name: "CABLE-ID" if "cable" in name.lower() else "PHYS-ID",
    )
    kwargs = dict(
        route_device_name="CABLE-B Input",
        policy=policy,
        registry=registry,
        game_pids=lambda exe: list(game_pids()),
        session_pids=lambda: set(session_pids()),
        exe_lookup=lambda pid: exes.get(pid),
        render_lookup=render,
        default_ids=lambda: {0: "CABLE-ID"},
        physical_lookup=lambda name, exclude: "PHYS-ID",
        pid_alive=overrides.pop("pid_alive", lambda pid: True),
        poll_interval=0.005,
        reassert_interval=10.0,
        launch_grace_seconds=100.0,
    )
    kwargs.update(overrides)
    return audio.HostAudioIsolator(r"C:\Games\Game\game.exe", **kwargs)


def test_host_isolation_moves_other_apps_to_physical_output_and_restores():
    policy = FakePolicy()
    registry = FakeRegistry()
    game_pids = lambda: [1001]
    session_pids = lambda: {1001, 1002, 2001, 2002}
    exes = {
        1001: r"C:\Games\Game\game.exe",
        1002: r"C:\Games\Game\game.exe",
        2001: r"C:\Apps\zen.exe",
        2002: r"C:\Apps\discord.exe",
    }
    isolator = make_host_isolator(
        policy, registry, game_pids=game_pids, session_pids=session_pids, exes=exes
    )
    isolator.start()
    assert wait_until(lambda: {2001, 2002} <= isolator._routed)

    # Game PIDs (tree or same executable) are pinned to the cable; every
    # other audio session goes to the physical output.
    cable = packed_device_id("CABLE-ID")
    assert isolator._game_routed == {1001, 1002}
    for pid in (1001, 1002):
        routed = [(role, packed) for p, role, packed in policy.calls if p == pid]
        assert [role for role, _ in routed] == list(ALL_ROLES)
        assert all(packed == cable for _, packed in routed)
    target = packed_device_id("PHYS-ID")
    for pid in (2001, 2002):
        routed = [(role, packed) for p, role, packed in policy.calls if p == pid]
        assert [role for role, _ in routed] == list(ALL_ROLES)
        assert all(packed == target for _, packed in routed)
    assert sorted(registry.snapshot_calls) == [r"C:\Apps\discord.exe", r"C:\Apps\zen.exe"]

    isolator.stop()
    for pid in (1001, 1002, 2001, 2002):
        cleared = [(role, packed) for p, role, packed in policy.calls if p == pid and packed is None]
        assert [role for role, _ in cleared] == list(ALL_ROLES)
    assert isolator._game_routed == set()
    assert registry.restore_calls
    assert isolator._routed == set()


def test_host_isolation_clears_route_when_non_game_session_ends():
    policy = FakePolicy()
    registry = FakeRegistry()
    state = {"sessions": {2001}, "alive": True}
    isolator = make_host_isolator(
        policy,
        registry,
        game_pids=lambda: [1001],
        session_pids=lambda: set(state["sessions"]),
        exes={2001: r"C:\Apps\zen.exe"},
        pid_alive=lambda pid: state["alive"],
        default_ids=lambda: {0: "PHYS-ID"},  # target_device_name is not set: ignore cable default
    )
    isolator.start()
    assert wait_until(lambda: 2001 in isolator._routed)

    state["sessions"] = set()
    state["alive"] = False
    assert wait_until(lambda: 2001 not in isolator._routed)
    assert any(pid == 2001 and packed is None for pid, _role, packed in policy.calls)
    isolator.stop()


def test_host_isolation_skips_when_disabled_or_non_windows(monkeypatch):
    game = types.SimpleNamespace(executable=r"C:\Games\Game\game.exe")
    config = types.SimpleNamespace(
        audio_enabled=True,
        audio_isolate_host=False,
        audio_playback_device="CABLE-B Input",
        audio_host_device="",
    )
    assert audio.create_host_audio_isolator(config, game) is None
    if os.name != "nt":
        config.audio_isolate_host = True
        assert audio.create_host_audio_isolator(config, game) is None
