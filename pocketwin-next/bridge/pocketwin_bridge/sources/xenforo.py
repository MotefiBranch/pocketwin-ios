"""XenForo thread parsing and source adapters.

F95zone and LewdCorner both run XenForo, but with different themes and thread
conventions. The parser relies on the long-lived XenForo classes first and
falls back to broad semantic selectors, so a theme tweak does not take the
whole metadata page down.
"""

from __future__ import annotations

import re
from typing import Callable, Iterable, Optional
from urllib.parse import quote_plus, urljoin, urlparse

from bs4 import BeautifulSoup

from ..http_client import (
    FetchError,
    RateLimitedSession,
    SourceChallengeError,
    is_anti_bot_challenge,
)
from ..matching import Candidate, pick_match
from .base import RawThread, Resolution

_THREAD_PATH = re.compile(r"/threads/(?:[^/]+\.)?(\d+)/?")
_DOWNLOAD_HINTS = (
    "mega.nz",
    "mediafire",
    "drive.google",
    "pixeldrain",
    "gofile",
    "workupload",
    "mixdrop",
    "k2s",
    "keep2share",
    "rapidgator",
    "download",
    "mirror",
    "torrent",
    ".zip",
    ".rar",
    ".7z",
)
_IMAGE_SKIP_HINTS = (
    "/styles/",
    "/data/avatars/",
    "avatar",
    "smilie",
    "emoji",
    "reaction",
    "spinner",
    "logo",
)
_FIELD_PATTERNS = {
    "developer": re.compile(
        r"(?im)^\s*(?:developer|dev|created\s+by)\s*[:\-–]\s*(.{1,150}?)\s*$"
    ),
    "version": re.compile(r"(?im)^\s*(?:version|current\s+version)\s*[:\-–]\s*(.{1,80}?)\s*$"),
    "updated": re.compile(
        r"(?im)^\s*(?:updated|updated\s+on|last\s+updated|release\s+date)\s*[:\-–]\s*(.{1,80}?)\s*$"
    ),
    "genre": re.compile(r"(?im)^\s*genres?\s*[:\-–]\s*(.{1,200}?)\s*$"),
    "tags": re.compile(r"(?im)^\s*tags?\s*[:\-–]\s*(.{1,240}?)\s*$"),
}
_ENGINE_PREFIX_WORDS = {
    "ren'py",
    "renpy",
    "unity",
    "rpgm",
    "rpg maker",
    "html",
    "flash",
    "unreal engine",
    "adobe flash",
    "completed",
    "in development",
    "on hold",
    "abandoned",
    "tutorial",
    "translation",
    "mod",
    "tool",
}


def _clean_text(text: str) -> str:
    text = text.replace("\xa0", " ").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    lines = [line for line in lines if line]
    return "\n".join(lines)


def _dedupe(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = re.sub(r"\s+", " ", (value or "")).strip(" ,;|\u2022")
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def _canonical_thread_url(url: str) -> Optional[str]:
    """Normalise a thread URL and reject anything outside /threads/."""
    full = urljoin("https://example.invalid/", url)
    parsed = urlparse(full)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    match = _THREAD_PATH.search(parsed.path)
    if not match:
        return None
    # Canonical form without page/query fragments. /threads/<id>/ redirects to
    # the slug URL on XenForo and stays valid if a thread is renamed.
    return f"{parsed.scheme}://{parsed.netloc}/threads/{match.group(1)}/"


def _parse_title(html_soup: BeautifulSoup) -> str:
    heading = html_soup.select_one("h1.p-title-value")
    if heading is not None:
        clone = BeautifulSoup(str(heading), "lxml")
        for unwanted in clone.select("span.label, span.labelLink, a.labelLink"):
            unwanted.decompose()
        title = _clean_text(clone.get_text(" ", strip=True))
        if title:
            return title
    og = html_soup.find("meta", attrs={"property": "og:title"})
    if og and og.get("content"):
        return re.sub(r"\s*[|\-–]\s*[^|\-–]+$", "", str(og["content"])).strip()
    if html_soup.title:
        return re.sub(r"\s*[|\-–]\s*[^|\-–]+$", "", html_soup.title.get_text()).strip()
    return ""


def _select_content(soup: BeautifulSoup):
    selectors = (
        ".message--first .bbWrapper",
        "article.message:first-of-type .bbWrapper",
        ".p-body-pageContent .bbWrapper",
        ".p-body-content .bbWrapper",
        ".bbWrapper",
    )
    for selector in selectors:
        node = soup.select_one(selector)
        if node is not None:
            return node
    return None


def _split_labels(value: str) -> list[str]:
    return _dedupe(re.split(r"[,/;|]+", value))


def parse_thread_html(
    html: str,
    url: str,
    source_name: str,
    *,
    max_images: int = 24,
) -> RawThread:
    """Parse a XenForo thread page into a RawThread.

    Download links and spoiler blocks are deliberately excluded. The bridge
    collects presentation metadata and preview images, not game downloads.
    """
    soup = BeautifulSoup(html or "", "lxml")
    title = _parse_title(soup)
    warnings: list[str] = []

    first = _select_content(soup)
    description = ""
    images: list[str] = []
    fields: dict[str, str] = {}
    tags: list[str] = []
    genres: list[str] = []

    if first is None:
        warnings.append("Could not find the first post on the thread page.")
    else:
        fragment = BeautifulSoup(str(first), "lxml")
        # Extract images before removing spoilers/downloads? Gallery images
        # usually live in the visible post, so remove spoilers first.
        for bad in fragment.select(
            "script, style, noscript, iframe, .bbCodeSpoiler, "
            ".bbCodeSpoilerContainer, [data-xf-init='spoiler']"
        ):
            bad.decompose()

        for img in fragment.find_all("img"):
            src = ""
            for attr in ("data-src", "data-url", "src"):
                value = img.get(attr)
                if value:
                    src = str(value).strip()
                    break
            if not src:
                continue
            lower = src.lower()
            if lower.startswith("data:") or lower.endswith(".svg"):
                continue
            if any(hint in lower for hint in _IMAGE_SKIP_HINTS):
                continue
            resolved = urljoin(url, src)
            if urlparse(resolved).scheme not in {"http", "https"}:
                continue
            if resolved not in images:
                images.append(resolved)

        # Remove download/mirror anchors entirely; unwrap other links so plain
        # descriptions do not fill up with raw URLs.
        for anchor in list(fragment.find_all("a")):
            href = str(anchor.get("href") or "")
            text = anchor.get_text(" ", strip=True)
            haystack = f"{href} {text}".casefold()
            if any(hint in haystack for hint in _DOWNLOAD_HINTS):
                anchor.decompose()
            else:
                anchor.unwrap()

        raw_text = fragment.get_text("\n", strip=True)
        description = _clean_text(raw_text)[:14000]
        images = images[:max_images]

        for field, pattern in _FIELD_PATTERNS.items():
            match = pattern.search(description)
            if match:
                fields[field] = match.group(1).strip()

        if fields.get("genre"):
            genres.extend(_split_labels(fields["genre"]))
        if fields.get("tags"):
            tags.extend(_split_labels(fields["tags"]))

        # Thread prefixes (Ren'Py, Unity, Completed...) are labels, not genres.
        for label in soup.select("a.labelLink, .p-prefix a, .p-title .label"):
            text = _clean_text(label.get_text(" ", strip=True))
            if text and text.casefold() not in _ENGINE_PREFIX_WORDS:
                genres.append(text)

    # Tag links can appear below the post or in the thread header.
    for anchor in soup.select('a[href*="/tags/"], a[href*="/tag/"].tagItem, a.tagItem'):
        text = _clean_text(anchor.get_text(" ", strip=True))
        if text and len(text) <= 60:
            tags.append(text)

    description = _trim_around_download_sections(description)
    tags = _dedupe(tags)[:30]
    genres = _dedupe(genres)[:20]

    return RawThread(
        source=source_name,
        url=url,
        title=title,
        developer=fields.get("developer", ""),
        version=fields.get("version", ""),
        updated=fields.get("updated", ""),
        description=description,
        tags=tags,
        genres=genres,
        images=images,
        warnings=warnings,
    )


def _trim_around_download_sections(description: str) -> str:
    """Drop the update/download tail that often follows the overview."""
    lines = description.split("\n")
    cut = len(lines)
    for index, line in enumerate(lines):
        low = line.strip().casefold()
        if low in {"downloads", "download", "download links", "changelog", "change log"}:
            if index >= 2:
                cut = min(cut, index)
                break
    return "\n".join(lines[:cut]).strip()[:10000]


def parse_search_results(html: str, base_url: str, source_name: str) -> list[Candidate]:
    soup = BeautifulSoup(html or "", "lxml")
    candidates: list[Candidate] = []

    selected = soup.select(
        ".contentRow-title a, .contentRow .title a, li.block-row .title a, "
        ".search-result .title a"
    )
    if not selected:
        selected = [
            a
            for a in soup.select('a[href*="/threads/"]')
            if len(a.get_text(" ", strip=True)) >= 4
        ]

    seen: set[str] = set()
    for anchor in selected:
        href = str(anchor.get("href") or "")
        if not href:
            continue
        full = urljoin(base_url, href)
        canonical = _canonical_thread_url(full)
        if not canonical:
            continue
        if canonical in seen:
            continue
        title = _clean_text(anchor.get_text(" ", strip=True))
        if not title or title.casefold() in {"go to first unread", "jump to latest"}:
            continue
        seen.add(canonical)
        candidates.append(Candidate(title=title, url=canonical, source=source_name))
        if len(candidates) >= 10:
            break
    return candidates


_LOGIN_WALL_MARKERS = (
    "you must be logged in",
    "you must be logged-in",
    "you must login",
    "must be logged in to",
    "must be a registered member",
    "please log in to view",
    "please log in or sign up to",
    "log in or sign up to view",
)


def _looks_like_login_wall(response) -> bool:
    """Detect an expired session being answered with a login page (HTTP 200)."""
    path = (urlparse(response.url or "").path or "").lower()
    if "/login" in path:
        return True
    text = (response.text or "")[:20000].casefold()
    return any(marker in text for marker in _LOGIN_WALL_MARKERS)


class XenForoSource:
    """Base adapter for a XenForo forum."""

    name = "forum"
    allowed_hosts: tuple[str, ...] = ()

    def __init__(
        self,
        base_url: str,
        http: RateLimitedSession,
        *,
        name: Optional[str] = None,
        allowed_hosts: tuple[str, ...] = (),
        max_images: int = 24,
        available: Optional[Callable[[], bool]] = None,
        unavailable_message: str = "",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = http
        self.name = name or self.name
        self.display_name = {
            "f95": "F95zone",
            "lewdcorner": "LewdCorner",
        }.get(self.name, self.name)
        self.allowed_hosts = allowed_hosts or (urlparse(self.base_url).hostname or "",)
        self.max_images = max_images
        self._available = available
        self._unavailable_message = unavailable_message

    def validate_thread_url(self, url: str) -> Optional[str]:
        try:
            parsed = urlparse(url)
        except ValueError:
            return None
        if parsed.scheme != "https":
            return None
        host = (parsed.hostname or "").lower()
        if host not in self.allowed_hosts:
            return None
        match = _THREAD_PATH.search(parsed.path)
        if not match:
            return None
        return f"{parsed.scheme}://{parsed.netloc}/threads/{match.group(1)}/"

    def search_url(self, title: str) -> str:
        return f"{self.base_url}/search/?q={quote_plus(title)}&t=post&o=relevance"

    def _check_blocked(self, response, what: str) -> None:
        if is_anti_bot_challenge(response):
            raise SourceChallengeError(
                f"{self.display_name} blocked automated access with a browser/Cloudflare "
                f"challenge while loading {what}. Open the site in a normal browser on "
                "this PC, pass the check, then export cookies.txt and import it with "
                f"`import-cookies <file> --source {self.name}`."
            )
        if _looks_like_login_wall(response):
            raise SourceChallengeError(
                f"{self.display_name} needs a signed-in browser session to load {what}. "
                f"Sign in again on this PC (or refresh cookies.txt) and run "
                f"`import-cookies <file> --source {self.name}`."
            )
        if not response.ok:
            raise FetchError(f"{self.display_name} {what} returned HTTP {response.status}")

    def search(self, title: str) -> list[Candidate]:
        if not title.strip():
            return []
        response = self.http.get(self.search_url(title))
        self._check_blocked(response, "search")
        return parse_search_results(response.text, self.base_url, self.name)

    def fetch_thread(self, url: str) -> RawThread:
        canonical = self.validate_thread_url(url)
        if not canonical:
            raise FetchError("Not an allowed thread URL")
        response = self.http.get(canonical)
        self._check_blocked(response, "thread")
        if not response.text.strip():
            raise FetchError("Thread page was empty")
        return parse_thread_html(
            response.text, canonical, self.name, max_images=self.max_images
        )

    def resolve(
        self,
        title: str,
        *,
        preferred_url: Optional[str] = None,
        developer: str = "",
    ) -> Resolution:
        if self._available is not None and not self._available():
            return Resolution(
                self.name,
                needs_auth=True,
                error=self._unavailable_message
                or "This source needs you to sign in on the PC first.",
            )
        try:
            candidates: list[Candidate] = []
            if preferred_url:
                canonical = self.validate_thread_url(preferred_url)
                if not canonical:
                    return Resolution(
                        self.name, error="The supplied thread URL is not valid for this source."
                    )
                candidates = [Candidate(title=title, url=canonical, source=self.name)]
            else:
                candidates = self.search(title)
            match = pick_match(title, candidates, preferred_url=preferred_url)
            alternatives = [
                {"title": c.title, "url": c.url} for c in match.alternatives
            ]
            if not match.accepted or match.best is None:
                message = None
                if not candidates:
                    message = "No matching thread was found in site search."
                return Resolution(
                    self.name,
                    matched=False,
                    confidence=match.confidence,
                    alternatives=alternatives,
                    error=message,
                )
            thread = self.fetch_thread(match.best.url)
            if preferred_url and not thread.title:
                thread.title = title
            return Resolution(
                self.name,
                matched=True,
                url=match.best.url,
                confidence=match.confidence,
                thread=thread,
                alternatives=alternatives,
            )
        except SourceChallengeError as exc:
            return Resolution(self.name, error=str(exc), needs_auth=True)
        except FetchError as exc:
            message = str(exc)
            return Resolution(self.name, error=message)
        except Exception as exc:  # parser errors must not take down the bridge
            return Resolution(self.name, error=f"Source parsing failed: {exc.__class__.__name__}")


class F95Source(XenForoSource):
    name = "f95"
    allowed_hosts = ("f95zone.to", "www.f95zone.to")


class LewdCornerSource(XenForoSource):
    name = "lewdcorner"
    allowed_hosts = ("lewdcorner.com", "www.lewdcorner.com")
