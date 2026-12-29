from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlencode

import pytest
import requests
from PIL import Image

BRIDGE_DIR = Path(__file__).resolve().parents[1]
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

from pocketwin_bridge.http_client import HttpResponse  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def challenge_page() -> str:
    return (
        "<!doctype html><html><head><title>Just a moment...</title></head>"
        "<body><div id='challenge-platform'>Checking your browser before accessing "
        "the site. Enable JavaScript and cookies to continue.</div></body></html>"
    )


def png_bytes(
    size: tuple[int, int] = (800, 600),
    color: tuple[int, int, int] = (180, 90, 40),
) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


class FakeHttp:
    """Small deterministic stand-in for RateLimitedSession in tests."""

    def __init__(self) -> None:
        self.routes: dict[str, Any] = {}
        self.calls: list[tuple[str, str, dict]] = []
        self.cookies = requests.cookies.RequestsCookieJar()

    def add_text(
        self,
        url: str,
        text: str,
        *,
        status: int = 200,
        headers: Optional[dict[str, str]] = None,
        content_type: str = "text/html; charset=utf-8",
    ) -> None:
        self.routes[url] = lambda *_args, **_kwargs: HttpResponse(
            status=status,
            url=url,
            text=text,
            headers={"content-type": content_type, **(headers or {})},
        )

    def add_bytes(
        self,
        url: str,
        content: bytes,
        *,
        status: int = 200,
        content_type: str = "image/png",
    ) -> None:
        self.routes[url] = lambda *_args, **_kwargs: HttpResponse(
            status=status,
            url=url,
            headers={"content-type": content_type},
            content=content,
        )

    def add_handler(self, url: str, handler: Callable[..., HttpResponse]) -> None:
        self.routes[url] = handler

    def _lookup(self, url: str, headers: Optional[dict], stream: bool) -> HttpResponse:
        self.calls.append(("GET" if not stream else "GET_STREAM", url, dict(headers or {})))
        handler = self.routes.get(url)
        if handler is None:
            return HttpResponse(status=404, url=url, text="not found")
        result = handler(url, headers or {}, stream)
        if isinstance(result, HttpResponse):
            return result
        raise TypeError("Fake route handlers must return HttpResponse")

    def get(self, url: str, *, params=None, headers=None, stream: bool = False, **kwargs):
        if params:
            url = url + ("&" if "?" in url else "?") + urlencode(params)
        return self._lookup(url, headers, stream)

    def post(self, url: str, *, data=None, headers=None, **kwargs):
        self.calls.append(("POST", url, dict(headers or {})))
        handler = self.routes.get(url)
        if handler is None:
            return HttpResponse(status=404, url=url, text="not found")
        return handler(url, headers or {}, data)


class StubCatalog:
    def __init__(self, games: dict[str, Any]) -> None:
        self.games = games

    def get(self, game_id: str):
        return self.games.get(game_id)

    def list_games(self, query: str = ""):
        return list(self.games.values())


F95_BASE = "https://f95zone.to"
LC_BASE = "https://lewdcorner.com"
F95_SEARCH_URL = f"{F95_BASE}/search/?q=Post+Nut+Calamity&t=post&o=relevance"
LC_SEARCH_URL = f"{LC_BASE}/search/?q=Post+Nut+Calamity&t=post&o=relevance"
F95_THREAD_URL = f"{F95_BASE}/threads/12345/"
LC_THREAD_URL = f"{LC_BASE}/threads/12345/"
F95_IMAGE_URLS = [
    "https://cdn.f95zone.to/attachments/one.jpg",
    f"{F95_BASE}/threads/12345/attachments/two-png.102/",
]
LC_IMAGE_URLS = [
    "https://media.lewdcorner.test/gallery/one.png",
    "https://media.lewdcorner.test/gallery/two.png",
    "https://media.lewdcorner.test/gallery/three.png",
]


@pytest.fixture
def forum_http() -> FakeHttp:
    """A fake web preloaded with both forum threads, searches and images."""
    http = FakeHttp()
    search_html = fixture_text("search_results.html")
    http.add_text(F95_SEARCH_URL, search_html)
    http.add_text(LC_SEARCH_URL, search_html)
    http.add_text(F95_THREAD_URL, fixture_text("f95_thread.html"))
    http.add_text(LC_THREAD_URL, fixture_text("lewdcorner_thread.html"))
    http.add_bytes(F95_IMAGE_URLS[0], png_bytes(color=(200, 80, 80)))
    http.add_bytes(F95_IMAGE_URLS[1], png_bytes(color=(80, 200, 80)))
    for index, url in enumerate(LC_IMAGE_URLS):
        http.add_bytes(url, png_bytes(color=(60 + index * 30, 80, 200)))
    return http
