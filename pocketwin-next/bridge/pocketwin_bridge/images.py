"""Secure, bounded image cache for scraped preview images.

Images come from untrusted forum posts. They are fetched through the site's
client, re-encoded locally into thumbnail and display JPEGs, and only the
locally generated files are served to the phone. No remote URL is ever proxied
straight through to the client.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import BridgeConfig
from .http_client import FetchError, HttpResponse, RateLimitedSession, _validate_public_url

Image.MAX_IMAGE_PIXELS = 40_000_000

_ID_RE = re.compile(r"^[0-9a-f]{24}$")
_ALLOWED_CONTENT_TYPES = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/gif",
    "image/bmp",
}


class ImageError(RuntimeError):
    pass


@dataclass(frozen=True)
class ImageAsset:
    id: str
    source_url: str
    width: int
    height: int
    thumb_width: int
    thumb_height: int


class ImageService:
    def __init__(
        self,
        config: BridgeConfig,
        *,
        http_get: Optional[Callable[..., HttpResponse]] = None,
        url_validator: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.config = config
        self.directory = config.images_dir
        self.directory.mkdir(parents=True, exist_ok=True)
        self._url_validator = url_validator or _validate_public_url
        self._http_get = http_get
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    @staticmethod
    def image_id(source_url: str) -> str:
        return hashlib.sha256(source_url.encode("utf-8")).hexdigest()[:24]

    def _asset_dir(self, image_id: str) -> Path:
        if not _ID_RE.match(image_id):
            raise ImageError("Invalid image id")
        return self.directory / image_id

    def _paths(self, image_id: str) -> tuple[Path, Path]:
        base = self._asset_dir(image_id)
        return base / "display.jpg", base / "thumb.jpg"

    def _lock_for(self, image_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(image_id, threading.Lock())

    def ensure_image(
        self,
        url: str,
        *,
        http: RateLimitedSession,
        referer: str = "",
    ) -> ImageAsset:
        """Download (if needed) and return a locally cached image asset."""
        image_id = self.image_id(url)
        display_path, thumb_path = self._paths(image_id)
        with self._lock_for(image_id):
            if display_path.exists() and thumb_path.exists():
                try:
                    with Image.open(thumb_path) as thumb:
                        tw, th = thumb.size
                    with Image.open(display_path) as display:
                        w, h = display.size
                    return ImageAsset(image_id, url, w, h, tw, th)
                except OSError:
                    # Corrupt cache entry: drop and refetch.
                    display_path.unlink(missing_ok=True)
                    thumb_path.unlink(missing_ok=True)

            self._url_validator(url)
            response = http.get(
                url,
                headers={"Referer": referer} if referer else None,
                stream=True,
            )
            asset = self._store_response(image_id, url, response)
            return asset

    def _store_response(
        self, image_id: str, source_url: str, response: HttpResponse
    ) -> ImageAsset:
        if not response.ok:
            raise ImageError(f"Image request returned HTTP {response.status}")
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type and content_type not in _ALLOWED_CONTENT_TYPES:
            raise ImageError("Remote file is not an allowed image type")
        data = response.content
        if not data:
            raise ImageError("Image response was empty")
        if len(data) > self.config.image_max_bytes:
            raise ImageError("Image exceeds the size limit")
        if data[:512].lstrip().startswith(b"<"):
            raise ImageError("Remote file looks like a web page, not an image")

        try:
            with Image.open(io.BytesIO(data)) as source:
                source.seek(0)  # first frame of animated images only
                source.load()
                try:
                    source = ImageOps.exif_transpose(source)
                except Exception:
                    pass
                if source.mode in ("RGBA", "LA") or (
                    source.mode == "P" and "transparency" in source.info
                ):
                    rgba = source.convert("RGBA")
                    background = Image.new("RGB", rgba.size, (18, 18, 22))
                    background.paste(rgba, mask=rgba.getchannel("A"))
                    rgb = background
                else:
                    rgb = source.convert("RGB")

                max_side = max(rgb.size)
                if max_side < 64:
                    raise ImageError("Image is too small to be a preview")
                if max_side > 6000:
                    raise ImageError("Image dimensions are too large")

                display = self._resize(rgb, self.config.image_display_max_px)
                thumb = self._resize(display, self.config.image_thumb_max_px)

                display_path, thumb_path = self._paths(image_id)
                display_path.parent.mkdir(parents=True, exist_ok=True)
                self._atomic_save_jpeg(display, display_path, quality=86)
                self._atomic_save_jpeg(thumb, thumb_path, quality=80)
                return ImageAsset(
                    image_id,
                    source_url,
                    display.width,
                    display.height,
                    thumb.width,
                    thumb.height,
                )
        except ImageError:
            raise
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise ImageError("Image could not be decoded") from exc

    @staticmethod
    def _resize(image: Image.Image, max_px: int) -> Image.Image:
        if max(image.size) <= max_px:
            return image.copy()
        resized = image.copy()
        resized.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
        return resized

    @staticmethod
    def _atomic_save_jpeg(image: Image.Image, path: Path, *, quality: int) -> None:
        tmp = path.with_suffix(".tmp")
        image.save(tmp, format="JPEG", quality=quality, optimize=True, progressive=True)
        os.replace(tmp, path)

    def get_jpeg(self, image_id: str, size: str = "display") -> bytes:
        if size not in {"thumb", "display"}:
            raise ImageError("Image size must be 'thumb' or 'display'")
        display_path, thumb_path = self._paths(image_id)
        path = thumb_path if size == "thumb" else display_path
        if not path.exists():
            raise FileNotFoundError(image_id)
        return path.read_bytes()

    def has_image(self, image_id: str) -> bool:
        try:
            display_path, _ = self._paths(image_id)
        except ImageError:
            return False
        return display_path.exists()
