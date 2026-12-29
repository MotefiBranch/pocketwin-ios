from __future__ import annotations

import pytest

from pocketwin_bridge.input import InputError, InputRouter, InputTracker


class RecordingSink:
    def __init__(self):
        self.calls = []

    def key(self, vk, down):
        self.calls.append(("key", vk, down))

    def mouse_absolute(self, x, y, button, down):
        self.calls.append(("abs", round(x, 4), round(y, 4), button, down))

    def mouse_relative(self, dx, dy, button, down):
        self.calls.append(("rel", dx, dy, button, down))

    def wheel(self, delta):
        self.calls.append(("wheel", delta))


def test_key_tracking_and_release_all():
    tracker = InputTracker()
    assert tracker.key_message({"vk": 0x57, "down": True}).kind == "key"
    tracker.key_message({"vk": 0x20, "down": True})
    assert tracker.held_keys == {0x57, 0x20}
    tracker.key_message({"vk": 0x57, "down": False})
    assert tracker.held_keys == {0x20}

    events = tracker.release_all()
    assert [(e.kind, e.vk, e.down) for e in events] == [("key", 0x20, False)]
    assert tracker.held_keys == frozenset()
    assert tracker.release_all() == []


def test_duplicate_key_holds_are_reference_counted():
    tracker = InputTracker()
    # D-pad holds W, then a Shift+W dash chord also presses W.
    assert tracker.key_message({"vk": 0x57, "down": True}).down is True
    assert tracker.key_message({"vk": 0x10, "down": True}).down is True
    assert tracker.key_message({"vk": 0x57, "down": True}).down is True
    assert tracker.held_keys == {0x10, 0x57}

    # Dash releases: Shift goes up, but W stays down for the D-pad.
    assert tracker.key_message({"vk": 0x10, "down": False}).vk == 0x10
    assert tracker.key_message({"vk": 0x57, "down": False}) is None
    assert tracker.held_keys == {0x57}

    # Lifting the D-pad now emits the real W key-up.
    release = tracker.key_message({"vk": 0x57, "down": False})
    assert (release.vk, release.down) == (0x57, False)
    assert tracker.held_keys == frozenset()


def test_router_suppresses_overlapping_key_release_until_last_holder():
    sink = RecordingSink()
    router = InputRouter(sink)
    router.handle_key({"vk": 0x57, "down": True})
    router.handle_key({"vk": 0x10, "down": True})
    router.handle_key({"vk": 0x57, "down": True})
    router.handle_key({"vk": 0x10, "down": False})
    # The chord's W release must not reach the game while the direction holds W.
    router.handle_key({"vk": 0x57, "down": False})
    router.handle_key({"vk": 0x57, "down": False})
    assert sink.calls == [
        ("key", 0x57, True),
        ("key", 0x10, True),
        ("key", 0x57, True),
        ("key", 0x10, False),
        ("key", 0x57, False),
    ]


def test_release_all_clears_duplicate_key_holds_once():
    tracker = InputTracker()
    tracker.key_message({"vk": 0x57, "down": True})
    tracker.key_message({"vk": 0x57, "down": True})
    events = tracker.release_all()
    assert [(e.vk, e.down) for e in events] == [(0x57, False)]
    assert tracker.held_keys == frozenset()
    assert tracker.release_all() == []


@pytest.mark.parametrize(
    "payload",
    [
        {"vk": 0, "down": True},
        {"vk": 255, "down": True},
        {"vk": "65", "down": True},
        {"vk": 65, "down": 1},
        {"vk": 65},
    ],
)
def test_invalid_key_messages_are_rejected(payload):
    with pytest.raises(InputError):
        InputTracker().key_message(payload)


def test_absolute_mouse_move_and_button_release_at_last_cursor():
    tracker = InputTracker()
    move = tracker.mouse_message({"x": 0.25, "y": 0.75})
    assert (move.kind, move.x, move.y, move.button) == ("move_absolute", 0.25, 0.75, None)
    assert tracker.cursor == (0.25, 0.75)

    down = tracker.mouse_message({"x": 0.25, "y": 0.75, "button": 0, "down": True})
    assert (down.kind, down.button, down.down) == ("button_absolute", 0, True)
    assert tracker.held_buttons == {0}

    tracker.mouse_message({"x": 0.6, "y": 0.4})
    events = tracker.release_all()
    assert len(events) == 1
    release = events[0]
    assert (release.kind, release.x, release.y, release.button, release.down) == (
        "button_absolute",
        0.6,
        0.4,
        0,
        False,
    )
    assert tracker.held_buttons == frozenset()


def test_relative_mouse_mode_and_button_release():
    tracker = InputTracker()
    move = tracker.mouse_message({"relative": True, "dx": 12, "dy": -7})
    assert (move.kind, move.dx, move.dy) == ("move_relative", 12, -7)
    assert tracker.relative is True
    assert InputTracker().relative is False

    down = tracker.mouse_message({"relative": True, "dx": 0, "dy": 0, "button": 1, "down": True})
    assert (down.kind, down.button, down.down) == ("button_relative", 1, True)
    assert tracker.held_buttons == {1}

    release = tracker.release_all()[0]
    assert (release.kind, release.dx, release.dy, release.button, release.down) == (
        "button_relative",
        0,
        0,
        1,
        False,
    )

    # Returning to absolute mode releases later buttons at the absolute cursor.
    tracker.mouse_message({"x": 0.5, "y": 0.5})
    assert tracker.relative is False
    tracker.mouse_message({"x": 0.5, "y": 0.5, "button": 2, "down": True})
    release = tracker.release_all()[0]
    assert (release.kind, release.button, release.down) == ("button_absolute", 2, False)


@pytest.mark.parametrize(
    "payload",
    [
        {"x": 1.5, "y": 0.5},
        {"x": -0.1, "y": 0.5},
        {"x": 0.5},
        {"x": 0.5, "y": 0.5, "button": 5, "down": True},
        {"x": 0.5, "y": 0.5, "button": 0, "down": "yes"},
        {"relative": True, "dx": 10001, "dy": 0},
        {"relative": True, "dx": 1.5, "dy": 0},
        {"relative": "yes", "dx": 1, "dy": 1},
        {"wheel": 0},
        {"wheel": 5000},
        {"wheel": True},
    ],
)
def test_invalid_mouse_messages_are_rejected(payload):
    with pytest.raises(InputError):
        InputTracker().mouse_message(payload)


def test_wheel_message_is_stateless_and_does_not_move_cursor():
    tracker = InputTracker()
    event = tracker.mouse_message({"wheel": -120})
    assert (event.kind, event.wheel) == ("wheel", -120)
    assert tracker.cursor == (0.5, 0.5)
    assert tracker.release_all() == []


def test_router_dispatches_events_to_sink_and_releases_everything():
    sink = RecordingSink()
    router = InputRouter(sink)
    router.handle_key({"vk": 0x41, "down": True})
    router.handle_mouse({"x": 0.1, "y": 0.2})
    router.handle_mouse({"x": 0.1, "y": 0.2, "button": 0, "down": True})
    router.handle_mouse({"relative": True, "dx": 5, "dy": 6})
    router.handle_mouse({"wheel": 120})

    events = router.release_all()
    assert len(events) == 2
    assert sink.calls == [
        ("key", 0x41, True),
        ("abs", 0.1, 0.2, None, None),
        ("abs", 0.1, 0.2, 0, True),
        ("rel", 5, 6, None, None),
        ("wheel", 120),
        # The last movement was relative, so the held button releases in the
        # same mode without teleporting the cursor.
        ("key", 0x41, False),
        ("rel", 0, 0, 0, False),
    ]
    # Releasing twice must not duplicate events.
    assert router.release_all() == []
    assert len(sink.calls) == 7
