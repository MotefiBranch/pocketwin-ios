from __future__ import annotations

import io

from PIL import Image

from pocketwin_bridge.status import make_status_frame
from pocketwin_bridge.windows_backend import UnavailableBackend, create_backend


def test_status_frame_is_a_jpeg_of_the_requested_size():
    frame = make_status_frame("Launching Post Nut Calamity…", 640, 360, 72, subtitle="PocketWin Next")
    assert frame.width == 640 and frame.height == 360
    assert frame.jpeg.startswith(b"\xff\xd8")
    image = Image.open(io.BytesIO(frame.jpeg))
    assert image.format == "JPEG"
    assert image.size == (640, 360)
    assert frame.capture_ms >= 0


def test_status_frame_handles_long_text_and_small_sizes():
    frame = make_status_frame("Waiting " + "very long status " * 20, 320, 240, 70)
    image = Image.open(io.BytesIO(frame.jpeg))
    assert image.size == (320, 240)


def test_create_backend_returns_usable_placeholder_off_windows():
    assert isinstance(UnavailableBackend().status("hi", 480, 270, 70).jpeg, bytes)
    backend = create_backend()
    assert backend.backend_name
    assert backend.find_window(0) is None
