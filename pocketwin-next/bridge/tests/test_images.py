from __future__ import annotations

import io

import pytest
from PIL import Image

from conftest import FakeHttp, png_bytes

from pocketwin_bridge.config import BridgeConfig
from pocketwin_bridge.images import ImageError, ImageService
from pocketwin_bridge.http_client import (
    FetchError,
    HttpResponse,
    _PublicRedirectSession,
    _validate_public_url,
)


def make_images(tmp_path, **overrides):
    config = BridgeConfig()
    config.data_dir = tmp_path
    for key, value in overrides.items():
        setattr(config, key, value)
    return ImageService(config, url_validator=lambda _url: None)


def test_image_is_resized_reencoded_and_cached(tmp_path):
    service = make_images(tmp_path, image_display_max_px=1600, image_thumb_max_px=640)
    http = FakeHttp()
    url = "https://media.example.test/preview.png"
    http.add_bytes(url, png_bytes((2000, 1000)))

    asset = service.ensure_image(url, http=http, referer="https://forum.test/threads/1/")
    assert (asset.width, asset.height) == (1600, 800)
    assert (asset.thumb_width, asset.thumb_height) == (640, 320)
    display = service.get_jpeg(asset.id, "display")
    thumb = service.get_jpeg(asset.id, "thumb")
    assert display[:2] == b"\xff\xd8" and thumb[:2] == b"\xff\xd8"
    with Image.open(io.BytesIO(thumb)) as decoded:
        assert decoded.size == (640, 320)
        assert decoded.format == "JPEG"
    # Cached: a second request must not download again.
    first_count = len(http.calls)
    again = service.ensure_image(url, http=http)
    assert again.id == asset.id
    assert len(http.calls) == first_count
    assert http.calls[0][2]["Referer"] == "https://forum.test/threads/1/"


def test_exif_and_original_payload_do_not_survive_reencoding(tmp_path):
    service = make_images(tmp_path)
    http = FakeHttp()
    buffer = io.BytesIO()
    exif = Image.Exif()
    exif[0x010F] = "SecretCameraMaker"
    Image.new("RGB", (900, 600), (40, 120, 200)).save(
        buffer, format="JPEG", quality=95, exif=exif
    )
    raw = buffer.getvalue()
    assert b"SecretCameraMaker" in raw
    url = "https://media.example.test/camera.jpg"
    http.add_bytes(url, raw, content_type="image/jpeg")
    asset = service.ensure_image(url, http=http)
    stored = service.get_jpeg(asset.id, "display")
    assert b"SecretCameraMaker" not in stored
    assert stored[:2] == b"\xff\xd8"
    assert raw not in stored


def test_transparent_image_is_flattened_to_rgb_jpeg(tmp_path):
    service = make_images(tmp_path)
    http = FakeHttp()
    buffer = io.BytesIO()
    Image.new("RGBA", (500, 300), (255, 0, 0, 0)).save(buffer, format="PNG")
    url = "https://media.example.test/clear.png"
    http.add_bytes(url, buffer.getvalue())
    asset = service.ensure_image(url, http=http)
    with Image.open(io.BytesIO(service.get_jpeg(asset.id, "display"))) as decoded:
        assert decoded.mode == "RGB"
        assert decoded.size == (500, 300)


def test_non_images_html_svg_and_bad_status_are_rejected(tmp_path):
    service = make_images(tmp_path)
    http = FakeHttp()
    http.add_text("https://media.example.test/page.jpg", "<html>nope</html>", content_type="text/html")
    http.add_text("https://media.example.test/vector.svg", "<svg xmlns='http://www.w3.org/2000/svg'/>", content_type="image/svg+xml")
    http.add_text("https://media.example.test/missing.jpg", "gone", status=404, content_type="image/jpeg")
    http.add_bytes("https://media.example.test/fake.jpg", b"<html>not an image</html>", content_type="image/jpeg")
    for url in (
        "https://media.example.test/page.jpg",
        "https://media.example.test/vector.svg",
        "https://media.example.test/missing.jpg",
        "https://media.example.test/fake.jpg",
    ):
        with pytest.raises(ImageError):
            service.ensure_image(url, http=http)
    assert not any(service.directory.glob("*/display.jpg"))


def test_tiny_and_oversized_images_and_payloads_are_rejected(tmp_path):
    service = make_images(tmp_path, image_max_bytes=20_000, image_display_max_px=500)
    http = FakeHttp()
    http.add_bytes("https://media.example.test/tiny.png", png_bytes((32, 32)))
    http.add_bytes("https://media.example.test/huge.png", png_bytes((6100, 80)))
    http.add_bytes("https://media.example.test/bomb.png", b"\x89PNG" + b"0" * 20_001)
    for url in (
        "https://media.example.test/tiny.png",
        "https://media.example.test/huge.png",
        "https://media.example.test/bomb.png",
    ):
        with pytest.raises(ImageError):
            service.ensure_image(url, http=http)


def test_image_ids_are_validated_before_touching_disk(tmp_path):
    service = make_images(tmp_path)
    for bad in ("../../secret", "abc", "ABCDEF" + "0" * 18, ""):
        with pytest.raises(ImageError):
            service.get_jpeg(bad)
    with pytest.raises(ImageError):
        service.get_jpeg("f" * 24, "../display")


def test_url_guard_blocks_private_and_local_targets_before_fetch(tmp_path):
    config = BridgeConfig()
    config.data_dir = tmp_path
    service = ImageService(config)  # default public-URL validator
    http = FakeHttp()
    http.add_bytes("http://127.0.0.1/admin.png", png_bytes())
    with pytest.raises(FetchError):
        service.ensure_image("http://127.0.0.1/admin.png", http=http)
    assert http.calls == []
    for blocked in (
        "http://localhost/x.png",
        "http://10.0.0.5/x.png",
        "http://192.168.1.20/x.png",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/x.png",
        "file:///C:/Windows/win.ini",
        "ftp://example.com/x.png",
    ):
        with pytest.raises(FetchError):
            _validate_public_url(blocked)


def test_redirects_to_private_addresses_are_blocked_before_following():
    import requests

    session = _PublicRedirectSession()

    def redirect_response(location: str) -> requests.Response:
        response = requests.Response()
        response.status_code = 302
        response.url = "https://93.184.216.34/image.png"
        response.headers["Location"] = location
        return response

    with pytest.raises(FetchError):
        session.get_redirect_target(redirect_response("http://127.0.0.1:9780/api/v1/catalog"))
    with pytest.raises(FetchError):
        session.get_redirect_target(redirect_response("http://169.254.169.254/latest/meta-data"))
    # A normal same-host redirect is allowed to proceed (and is still checked
    # again when the next URL is requested).
    assert (
        session.get_redirect_target(redirect_response("/attachments/123/preview.jpg"))
        == "/attachments/123/preview.jpg"
    )


def test_corrupt_cache_entry_is_rebuilt(tmp_path):
    service = make_images(tmp_path)
    http = FakeHttp()
    url = "https://media.example.test/preview.png"
    http.add_bytes(url, png_bytes((800, 600)))
    asset = service.ensure_image(url, http=http)
    (service.directory / asset.id / "display.jpg").write_bytes(b"corrupt")
    first_count = len(http.calls)
    rebuilt = service.ensure_image(url, http=http)
    assert rebuilt.id == asset.id
    assert len(http.calls) == first_count + 1
    assert service.get_jpeg(asset.id, "display")[:2] == b"\xff\xd8"
