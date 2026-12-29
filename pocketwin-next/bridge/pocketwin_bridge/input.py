"""Platform-neutral phone input validation, state tracking and routing.

The phone only describes intent (key, absolute pointer position, relative
look delta, wheel). This module validates those messages, keeps track of what
is currently held down so every teardown path can release it, and forwards
the result to an ``InputSink``. The Windows SendInput implementation lives in
``windows_backend.py`` so the state machine can be tested on any OS.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Protocol


class InputError(ValueError):
    """Raised when a phone input message is malformed."""


@dataclass(frozen=True)
class InputEvent:
    kind: str  # key | move_absolute | button_absolute | move_relative | button_relative | wheel
    vk: int = 0
    down: Optional[bool] = None
    x: float = 0.0
    y: float = 0.0
    dx: int = 0
    dy: int = 0
    button: Optional[int] = None
    wheel: int = 0


class InputSink(Protocol):
    def key(self, vk: int, down: bool) -> None: ...

    def mouse_absolute(
        self, x: float, y: float, button: Optional[int], down: Optional[bool]
    ) -> None: ...

    def mouse_relative(
        self, dx: int, dy: int, button: Optional[int], down: Optional[bool]
    ) -> None: ...

    def wheel(self, delta: int) -> None: ...


def _as_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{name} must be a number")
    if isinstance(value, float) and not value.is_integer():
        raise InputError(f"{name} must be a whole number")
    return int(value)


def _as_float01(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{name} must be a number between 0 and 1")
    number = float(value)
    if not 0.0 <= number <= 1.0:
        raise InputError(f"{name} must be between 0 and 1")
    return number


def _valid_button(raw: Any) -> int:
    button = _as_int(raw, "button")
    if button not in (0, 1, 2):
        raise InputError("button must be 0 (left), 1 (right) or 2 (middle)")
    return button


class InputTracker:
    """Tracks held keys/buttons and turns phone messages into InputEvents."""

    def __init__(self) -> None:
        # Multiple touch controls can hold the same key at once: a D-pad or
        # joystick holding W plus a Shift+W chord (dash) also emitting W.
        # Count holders so releasing the chord does not lift W while the
        # direction control is still held.
        self._key_counts: dict[int, int] = {}
        self._held_buttons: set[int] = set()
        self._cursor: tuple[float, float] = (0.5, 0.5)
        self._relative = False

    @property
    def held_keys(self) -> frozenset[int]:
        return frozenset(self._key_counts)

    @property
    def held_buttons(self) -> frozenset[int]:
        return frozenset(self._held_buttons)

    @property
    def cursor(self) -> tuple[float, float]:
        return self._cursor

    @property
    def relative(self) -> bool:
        return self._relative

    # ------------------------------------------------------------------ keys
    def key_message(self, payload: dict[str, Any]) -> Optional[InputEvent]:
        vk = _as_int(payload.get("vk"), "vk")
        if not 1 <= vk <= 254:
            raise InputError("vk is out of range")
        down = payload.get("down")
        if not isinstance(down, bool):
            raise InputError("down must be true or false")
        if down:
            self._key_counts[vk] = self._key_counts.get(vk, 0) + 1
            return InputEvent("key", vk=vk, down=True)
        count = self._key_counts.get(vk, 0)
        if count > 1:
            self._key_counts[vk] = count - 1
            return None
        self._key_counts.pop(vk, None)
        return InputEvent("key", vk=vk, down=False)

    # ---------------------------------------------------------------- mouse
    def mouse_message(self, payload: dict[str, Any]) -> InputEvent:
        if "wheel" in payload:
            delta = _as_int(payload.get("wheel"), "wheel")
            if delta == 0 or abs(delta) > 1200:
                raise InputError("wheel delta must be between -1200 and 1200 and non-zero")
            return InputEvent("wheel", wheel=delta)

        relative = payload.get("relative", False)
        if not isinstance(relative, bool):
            raise InputError("relative must be true or false")

        raw_button = payload.get("button")
        button: Optional[int] = None
        if raw_button is not None:
            button = _valid_button(raw_button)

        down: Optional[bool] = None
        if button is not None:
            raw_down = payload.get("down")
            if not isinstance(raw_down, bool):
                raise InputError("down must be true or false for a mouse button event")
            down = raw_down
            if down:
                self._held_buttons.add(button)
            else:
                self._held_buttons.discard(button)

        if relative:
            dx = _as_int(payload.get("dx", 0), "dx")
            dy = _as_int(payload.get("dy", 0), "dy")
            if abs(dx) > 10000 or abs(dy) > 10000:
                raise InputError("relative movement is too large")
            self._relative = True
            if button is None:
                return InputEvent("move_relative", dx=dx, dy=dy)
            return InputEvent("button_relative", dx=dx, dy=dy, button=button, down=down)

        x = _as_float01(payload.get("x"), "x")
        y = _as_float01(payload.get("y"), "y")
        self._cursor = (x, y)
        self._relative = False
        if button is None:
            return InputEvent("move_absolute", x=x, y=y)
        return InputEvent("button_absolute", x=x, y=y, button=button, down=down)

    # --------------------------------------------------------------- release
    def release_all(self) -> list[InputEvent]:
        """Return key-up / button-up events for everything still held."""
        events: list[InputEvent] = []
        for vk in sorted(self._key_counts):
            events.append(InputEvent("key", vk=vk, down=False))
        x, y = self._cursor
        for button in sorted(self._held_buttons):
            if self._relative:
                events.append(
                    InputEvent("button_relative", dx=0, dy=0, button=button, down=False)
                )
            else:
                events.append(
                    InputEvent("button_absolute", x=x, y=y, button=button, down=False)
                )
        self._key_counts.clear()
        self._held_buttons.clear()
        return events


def dispatch(sink: InputSink, event: InputEvent) -> None:
    if event.kind == "key":
        sink.key(event.vk, bool(event.down))
    elif event.kind == "move_absolute":
        sink.mouse_absolute(event.x, event.y, None, None)
    elif event.kind == "button_absolute":
        sink.mouse_absolute(event.x, event.y, event.button, event.down)
    elif event.kind == "move_relative":
        sink.mouse_relative(event.dx, event.dy, None, None)
    elif event.kind == "button_relative":
        sink.mouse_relative(event.dx, event.dy, event.button, event.down)
    elif event.kind == "wheel":
        sink.wheel(event.wheel)
    else:  # pragma: no cover - defensive
        raise InputError(f"unknown input event {event.kind!r}")


class InputRouter:
    """Applies phone input messages to a sink while tracking held state."""

    def __init__(self, sink: InputSink) -> None:
        self.sink = sink
        self.tracker = InputTracker()

    def handle_key(self, payload: dict[str, Any]) -> None:
        event = self.tracker.key_message(payload)
        if event is not None:
            dispatch(self.sink, event)

    def handle_mouse(self, payload: dict[str, Any]) -> None:
        dispatch(self.sink, self.tracker.mouse_message(payload))

    def release_all(self) -> list[InputEvent]:
        events = self.tracker.release_all()
        for event in events:
            dispatch(self.sink, event)
        return events
