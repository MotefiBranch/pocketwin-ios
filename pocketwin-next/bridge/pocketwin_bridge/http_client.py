"""Polite, host-aware HTTP client used by the metadata collectors."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import urlparse

from urllib.parse import urljoin

import requests

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


@dataclass
class HttpResponse:
    status: int
    url: str
    text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    content: bytes = b""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 400


class FetchError(RuntimeError):
    pass


class _PublicRedirectSession(requests.Session):
    """Requests session that validates every redirect target before following.

    Checking the final ``response.url`` after the fact is too late for SSRF:
    a forum-hosted image URL could redirect requests to localhost or the LAN.
    """

    def get_redirect_target(self, resp):  # type: ignore[override]
        target = super().get_redirect_target(resp)
        if target:
            _validate_public_url(urljoin(resp.url, target))
        return target


class SourceChallengeError(FetchError):
    """The site answered with an anti-bot challenge instead of content."""


_CHALLENGE_MARKERS = (
    "just a moment...",
    "just a moment…",
    "cf-chl",
    "challenge-platform",
    "__cf_chl",
    "cf_chl_opt",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "attention required! | cloudflare",
    "ddos-guard",
)


def is_anti_bot_challenge(response: HttpResponse) -> bool:
    """Return True when a response is a challenge/interstitial page.

    Cloudflare challenges commonly use HTTP 403 or 503, but some return 200
    with the JS challenge body, so the markers are checked for any non-success
    or suspiciously challenge-shaped page.
    """
    if response.ok and "cf-mitigated" not in {k.lower() for k in response.headers}:
        # A normal 200 can still be a challenge page on some setups.
        if "just a moment" not in response.text[:6000].casefold():
            return False
    text = response.text[:20000].casefold()
    if response.headers.get("cf-mitigated", "").casefold() == "challenge":
        return True
    return any(marker in text for marker in _CHALLENGE_MARKERS)


class RateLimitedSession:
    """A requests session with a per-host minimum interval.

    The interval is deliberately global per host rather than per thread so
    image downloads and search requests cannot combine into a burst.
    """

    def __init__(
        self,
        *,
        minimum_interval: float = 2.5,
        timeout: float = 20.0,
        session: Optional[requests.Session] = None,
        user_agent: str = DEFAULT_USER_AGENT,
        max_bytes: int = 12 * 1024 * 1024,
    ) -> None:
        self.minimum_interval = max(0.0, minimum_interval)
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.session = session or _PublicRedirectSession()
        self.session.headers.update({"User-Agent": user_agent})
        self._host_locks: dict[str, threading.Lock] = {}
        self._last_request: dict[str, float] = {}
        self._guard = threading.Lock()

    @property
    def cookies(self):
        return self.session.cookies

    def _host_lock(self, host: str) -> threading.Lock:
        with self._guard:
            lock = self._host_locks.setdefault(host, threading.Lock())
        return lock

    def _respect_interval(self, host: str) -> None:
        if self.minimum_interval <= 0:
            return
        last = self._last_request.get(host)
        if last is not None:
            wait = self.minimum_interval - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        data: Optional[dict[str, Any]] = None,
        headers: Optional[dict[str, str]] = None,
        stream: bool = False,
    ) -> HttpResponse:
        _validate_public_url(url)
        host = (urlparse(url).hostname or "").lower()
        lock = self._host_lock(host)
        with lock:
            self._respect_interval(host)
            try:
                response = self.session.request(
                    method,
                    url,
                    params=params,
                    data=data,
                    headers=headers,
                    timeout=self.timeout,
                    stream=stream,
                    allow_redirects=True,
                )
            except requests.RequestException as exc:
                raise FetchError(f"Request failed: {exc.__class__.__name__}") from exc
            finally:
                self._last_request[host] = time.monotonic()

            try:
                # Redirects must also remain on the public internet.
                _validate_public_url(response.url or url)
                if stream:
                    chunks: list[bytes] = []
                    size = 0
                    for chunk in response.iter_content(64 * 1024):
                        if not chunk:
                            continue
                        size += len(chunk)
                        if size > self.max_bytes:
                            raise FetchError("Response exceeded the image size limit")
                        chunks.append(chunk)
                    content = b"".join(chunks)
                    text = ""
                else:
                    content = response.content
                    text = response.text
            except FetchError:
                response.close()
                raise
            finally:
                if not stream:
                    response.close()
                else:
                    response.close()

        return HttpResponse(
            status=response.status_code,
            url=response.url or url,
            text=text,
            headers={k.lower(): v for k, v in response.headers.items()},
            content=content,
        )

    def get(self, url: str, **kwargs: Any) -> HttpResponse:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> HttpResponse:
        return self.request("POST", url, **kwargs)


def _is_public_host(hostname: Optional[str]) -> bool:
    """Reject loopback/private/link-local targets before fetching.

    Metadata image URLs come from forum posts, which are untrusted input. This
    guard prevents the bridge from being used to probe the LAN or localhost.
    """
    if not hostname:
        return False
    import ipaddress
    import socket

    host = hostname.strip("[]").lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
        ):
            return False
    return True


def _validate_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise FetchError("Only http(s) URLs can be fetched")
    if not parsed.hostname:
        raise FetchError("URL has no hostname")
    if not _is_public_host(parsed.hostname):
        raise FetchError("URL points to a non-public address")

    # requests resolves the hostname again; pinning the IP is out of scope here
    # but the bridge is a personal-LAN service and this blocks obvious probing.
