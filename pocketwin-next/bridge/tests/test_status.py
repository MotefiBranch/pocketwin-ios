from __future__ import annotations

import io
import sys

import pytest
from PIL import Image

from pocketwin_bridge.status import make_status_frame
from pocketwin_bridge.windows_backend import (
    UnavailableBackend,
    create_backend,
    fit_size,
)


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


def test_fit_size_preserves_aspect_and_never_upscales():
    assert fit_size(1920, 1080, 1280, 720) == (1280, 720)
    assert fit_size(2560, 1080, 1280, 720) == (1280, 540)
    assert fit_size(3840, 2160, 1280, 720) == (1280, 720)
    assert fit_size(800, 600, 1280, 720) == (800, 600)
    assert fit_size(1080, 1920, 1280, 720) == (405, 720)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows capture backend")
def test_encode_frame_uses_opencv_and_falls_back_to_pillow(monkeypatch):
    np = pytest.importorskip("numpy")
    from pocketwin_bridge.windows_backend import WindowsBackend

    frame = np.zeros((90, 160, 4), dtype=np.uint8)
    frame[:, :, 0] = 30   # B
    frame[:, :, 1] = 60   # G
    frame[:, :, 2] = 200  # R
    frame[:, :, 3] = 255

    backend = WindowsBackend()
    try:
        jpeg = backend._encode_frame(frame, 160, 90, 80, 45, 75)
        image = Image.open(io.BytesIO(jpeg))
        assert image.format == "JPEG"
        assert image.size == (80, 45)
        r, g, b = image.convert("RGB").getpixel((40, 20))
        assert r > 170 and 35 < g < 90 and b < 60

        # Without OpenCV the Pillow path must produce the same geometry and
        # channel order.
        monkeypatch.setitem(sys.modules, "cv2", None)
        fallback = backend._encode_frame(frame, 160, 90, 80, 45, 75)
        image = Image.open(io.BytesIO(fallback))
        assert image.size == (80, 45)
        r, g, b = image.convert("RGB").getpixel((40, 20))
        assert r > 170 and 35 < g < 90 and b < 60
    finally:
        backend.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows capture backend")
def test_printwindow_surface_is_reused_and_resized():
    from pocketwin_bridge.windows_backend import WindowsBackend

    backend = WindowsBackend(hide_on_pc=True)
    try:
        first = backend._pw_surface_for(1234, 64, 32)
        assert first is not None
        assert first["view"].shape == (32, 64, 4)
        assert backend._pw_surface_for(1234, 64, 32) is first
        resized = backend._pw_surface_for(1234, 80, 32)
        assert resized is not first
        assert backend._pw_surface_for(1234, 80, 32) is resized
        other = backend._pw_surface_for(9999, 80, 32)
        assert other is not resized
    finally:
        backend.close()
    assert backend._pw_surface is None
