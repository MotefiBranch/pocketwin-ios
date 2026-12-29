"""Game metadata orchestration, merging and cache.

Source precedence for text: F95 first, LewdCorner fills gaps.
Source precedence for images: LewdCorner first (no credentials needed), F95
adds anything missing. A confirmed manual match always wins.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .config import BridgeConfig
from .http_client import RateLimitedSession
from .images import ImageError, ImageService
from .matching import normalize_title
from .sources.base import RawThread, Resolution
from .sources.xenforo import F95Source, LewdCornerSource

_PUBLIC_STATUSES = {"pending", "ready", "partial", "unmatched", "error"}


def _iso(timestamp: float) -> str:
    return (
        datetime.fromtimestamp(timestamp, tz=timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _dedupe(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = (value or "").strip()
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


class MetadataService:
    def __init__(
        self,
        config: BridgeConfig,
        catalog: Any,
        f95: F95Source,
        lewdcorner: LewdCornerSource,
        images: ImageService,
        *,
        http_for_source: Optional[dict[str, RateLimitedSession]] = None,
        db_path: Optional[Path | str] = None,
        executor: Optional[ThreadPoolExecutor] = None,
        now: Optional[Any] = None,
    ) -> None:
        self.config = config
        self.catalog = catalog
        self.f95 = f95
        self.lewdcorner = lewdcorner
        self.images = images
        self._http = http_for_source or {
            "f95": f95.http,
            "lewdcorner": lewdcorner.http,
        }
        self._now = now or time.time
        self._owns_executor = executor is None
        self._executor = executor or ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="pocketwin-metadata"
        )
        self._db_lock = threading.RLock()
        self._game_locks_guard = threading.Lock()
        self._game_locks: dict[str, threading.Lock] = {}
        self._state = threading.Condition()
        self._inflight: set[str] = set()
        self._pending_rerun: dict[str, Any] = {}

        if str(db_path) != ":memory:" and db_path is not None:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(
            str(db_path) if db_path is not None else str(config.metadata_db_path),
            check_same_thread=False,
        )
        self._db.row_factory = sqlite3.Row
        with self._db_lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS records (
                    game_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS overrides (
                    game_id TEXT PRIMARY KEY,
                    f95_url TEXT,
                    lewdcorner_url TEXT,
                    title TEXT,
                    developer TEXT,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._db.commit()

    # ------------------------------------------------------------------ storage
    def _lock_for(self, game_id: str) -> threading.Lock:
        with self._game_locks_guard:
            return self._game_locks.setdefault(game_id, threading.Lock())

    def _load_row(self, game_id: str) -> Optional[sqlite3.Row]:
        with self._db_lock:
            return self._db.execute(
                "SELECT payload, updated_at, expires_at FROM records WHERE game_id = ?",
                (game_id,),
            ).fetchone()

    def _save_record(self, game_id: str, payload: dict, *, now: float, ttl: float) -> None:
        with self._db_lock:
            self._db.execute(
                """
                INSERT INTO records (game_id, payload, updated_at, expires_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(game_id) DO UPDATE SET
                    payload = excluded.payload,
                    updated_at = excluded.updated_at,
                    expires_at = excluded.expires_at
                """,
                (game_id, json.dumps(payload, ensure_ascii=False), now, now + ttl),
            )
            self._db.commit()

    def _load_override(self, game_id: str) -> Optional[dict]:
        with self._db_lock:
            row = self._db.execute(
                "SELECT f95_url, lewdcorner_url, title, developer FROM overrides WHERE game_id = ?",
                (game_id,),
            ).fetchone()
        return dict(row) if row else None

    def set_override(
        self,
        game_id: str,
        *,
        f95_url: Optional[str] = None,
        lewdcorner_url: Optional[str] = None,
        title: Optional[str] = None,
        developer: Optional[str] = None,
    ) -> dict:
        """Replace the manual matching override for a game.

        Empty strings clear a value. Supplied thread URLs are validated against
        the two supported hosts, so this endpoint cannot be used as an open
        redirect or arbitrary-URL fetcher.
        """
        clean_f95 = (f95_url or "").strip() or None
        clean_lc = (lewdcorner_url or "").strip() or None
        clean_title = (title or "").strip() or None
        clean_dev = (developer or "").strip() or None
        if clean_f95:
            canonical = self.f95.validate_thread_url(clean_f95)
            if not canonical:
                raise ValueError("f95Url must be an https://f95zone.to/threads/... URL")
            clean_f95 = canonical
        if clean_lc:
            canonical = self.lewdcorner.validate_thread_url(clean_lc)
            if not canonical:
                raise ValueError(
                    "lewdcornerUrl must be an https://lewdcorner.com/threads/... URL"
                )
            clean_lc = canonical

        now = self._now()
        with self._db_lock:
            if any((clean_f95, clean_lc, clean_title, clean_dev)):
                self._db.execute(
                    """
                    INSERT INTO overrides
                        (game_id, f95_url, lewdcorner_url, title, developer, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(game_id) DO UPDATE SET
                        f95_url = excluded.f95_url,
                        lewdcorner_url = excluded.lewdcorner_url,
                        title = excluded.title,
                        developer = excluded.developer,
                        updated_at = excluded.updated_at
                    """,
                    (game_id, clean_f95, clean_lc, clean_title, clean_dev, now),
                )
            else:
                self._db.execute("DELETE FROM overrides WHERE game_id = ?", (game_id,))
            # Make the next read refresh while still showing the old content.
            self._db.execute(
                "UPDATE records SET expires_at = 0 WHERE game_id = ?", (game_id,)
            )
            self._db.commit()
        return {
            "gameId": game_id,
            "f95Url": clean_f95,
            "lewdcornerUrl": clean_lc,
            "title": clean_title,
            "developer": clean_dev,
        }

    def _get_game(self, game_id: str):
        getter = getattr(self.catalog, "get", None)
        if getter is None:
            getter = getattr(self.catalog, "get_game", None)
        return getter(game_id) if getter else None

    # ------------------------------------------------------------- public reads
    def describe(self, game: Any) -> dict:
        """Return the freshest available record, scheduling a refresh if stale.

        This never blocks on the network. The client gets cached content
        immediately (or a ``pending`` placeholder) and polls while
        ``refreshing`` is true.
        """
        now = self._now()
        row = self._load_row(game.id)
        if row is not None:
            expires_at = float(row["expires_at"])
            payload = json.loads(row["payload"])
            payload["cacheHit"] = True
            if expires_at > now:
                payload["stale"] = False
                payload["refreshing"] = self._is_refreshing(game.id)
                return self._public(payload)
            scheduled = self.schedule_refresh(game)
            payload["stale"] = True
            payload["refreshing"] = scheduled or self._is_refreshing(game.id)
            return self._public(payload)

        scheduled = self.schedule_refresh(game)
        placeholder = self._placeholder(game)
        placeholder["refreshing"] = scheduled or self._is_refreshing(game.id)
        return self._public(placeholder)

    def get_record(self, game_id: str) -> Optional[dict]:
        row = self._load_row(game_id)
        return json.loads(row["payload"]) if row else None

    # --------------------------------------------------------------- scheduling
    def _is_refreshing(self, game_id: str) -> bool:
        with self._state:
            return game_id in self._inflight

    def is_refreshing(self, game_id: str) -> bool:
        return self._is_refreshing(game_id)

    def schedule_refresh(self, game: Any, *, rerun: bool = False) -> bool:
        """Start a background refresh, or join one that is already running.

        With ``rerun=True`` (used after changing a manual match) a refresh is
        queued to run immediately *after* the current one so a worker that
        started with the old override cannot leave stale content behind.
        """
        with self._state:
            if game.id in self._inflight:
                if rerun:
                    self._pending_rerun[game.id] = game
                return False
            self._inflight.add(game.id)
        try:
            self._executor.submit(self._run_scheduled, game)
            return True
        except RuntimeError:
            with self._state:
                self._inflight.discard(game.id)
                self._state.notify_all()
            return False

    def _run_scheduled(self, game: Any) -> None:
        try:
            self.refresh(game)
        except Exception:
            # refresh() records errors itself; never let a worker die silently
            # without clearing the in-flight marker.
            pass
        finally:
            pending = None
            with self._state:
                self._inflight.discard(game.id)
                pending = self._pending_rerun.pop(game.id, None)
                if pending is not None:
                    # Keep the in-flight marker so waiters never observe a gap
                    # between the old refresh and its queued replacement.
                    self._inflight.add(game.id)
                self._state.notify_all()
            if pending is not None:
                try:
                    self._executor.submit(self._run_scheduled, pending)
                except RuntimeError:
                    with self._state:
                        self._inflight.discard(game.id)
                        self._state.notify_all()

    def wait_for_idle(self, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._state:
            while self._inflight:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._state.wait(remaining)
        return True

    def shutdown(self) -> None:
        if self._owns_executor:
            self._executor.shutdown(wait=False, cancel_futures=True)
        with self._db_lock:
            try:
                self._db.close()
            except sqlite3.Error:
                pass

    # ------------------------------------------------------------------ refresh
    def refresh(self, game: Any, *, force: bool = True) -> dict:
        """Synchronously rebuild metadata for one game and return public JSON."""
        with self._lock_for(game.id):
            now = self._now()
            previous = self.get_record(game.id)
            override = self._load_override(game.id) or {}

            query_title = override.get("title") or getattr(game, "title", "")
            developer_hint = override.get("developer") or ""
            f95_url = override.get("f95_url") or None
            lc_url = override.get("lewdcorner_url") or None

            # 1. F95 is primary for editorial details. When there is no saved
            # session the adapter returns immediately with needs_auth.
            f95_res = self.f95.resolve(
                query_title, preferred_url=f95_url, developer=developer_hint
            )
            f95_thread: Optional[RawThread] = (
                f95_res.thread if f95_res.matched else None
            )

            # 2. Cross-reference on LewdCorner using the matched F95 title when
            # available, otherwise the catalog title.
            lc_title = (f95_thread.title if f95_thread and f95_thread.title else query_title)
            lc_dev = (f95_thread.developer if f95_thread else developer_hint)
            lc_res = self.lewdcorner.resolve(
                lc_title, preferred_url=lc_url, developer=lc_dev
            )
            if (
                not lc_res.matched
                and not lc_url
                and f95_thread is not None
                and normalize_title(lc_title) != normalize_title(query_title)
            ):
                retry = self.lewdcorner.resolve(
                    query_title, developer=developer_hint
                )
                if retry.matched or (
                    not lc_res.alternatives and retry.alternatives
                ):
                    lc_res = retry
            lc_thread: Optional[RawThread] = (
                lc_res.thread if lc_res.matched else None
            )

            if f95_thread is None and lc_thread is None:
                return self._handle_no_match(
                    game.id, previous, f95_res, lc_res, now=now
                )

            # 3. Merge text fields. F95 wins; LewdCorner fills blanks.
            title = (
                (f95_thread.title if f95_thread else "")
                or (lc_thread.title if lc_thread else "")
                or getattr(game, "title", "")
            )
            developer = (
                (f95_thread.developer if f95_thread else "")
                or (lc_thread.developer if lc_thread else "")
            )
            version = (
                (f95_thread.version if f95_thread else "")
                or (lc_thread.version if lc_thread else "")
            )
            updated = (
                (f95_thread.updated if f95_thread else "")
                or (lc_thread.updated if lc_thread else "")
            )
            description = (
                (f95_thread.description if f95_thread else "")
                or (lc_thread.description if lc_thread else "")
            )
            tags = _dedupe(
                (f95_thread.tags if f95_thread else [])
                + (lc_thread.tags if lc_thread else [])
            )
            genres = _dedupe(
                (f95_thread.genres if f95_thread else [])
                + (lc_thread.genres if lc_thread else [])
            )

            # 4. Images: LewdCorner first (no credentials), then F95 extras.
            warnings: list[str] = []
            if not f95_res.matched:
                warnings.append(_source_warning("F95", f95_res))
            if not lc_res.matched:
                warnings.append(_source_warning("LewdCorner", lc_res))
            for thread in (f95_thread, lc_thread):
                if thread:
                    warnings.extend(thread.warnings)

            image_candidates: list[tuple[str, str]] = []
            if lc_thread:
                image_candidates.extend((url, "lewdcorner") for url in lc_thread.images)
            if f95_thread:
                image_candidates.extend((url, "f95") for url in f95_thread.images)
            seen_urls: set[str] = set()
            unique_candidates: list[tuple[str, str]] = []
            for url, source in image_candidates:
                if url not in seen_urls:
                    seen_urls.add(url)
                    unique_candidates.append((url, source))

            assets: list[dict] = []
            attempted = 0
            for url, source in unique_candidates:
                if len(assets) >= self.config.max_gallery_images:
                    break
                # Allow a few failures without walking an unbounded gallery.
                if attempted >= self.config.max_gallery_images + 4:
                    break
                attempted += 1
                http = self._http.get(source) or self.lewdcorner.http
                referer = ""
                if source == "f95" and f95_thread:
                    referer = f95_thread.url
                elif source == "lewdcorner" and lc_thread:
                    referer = lc_thread.url
                try:
                    asset = self.images.ensure_image(url, http=http, referer=referer)
                except (ImageError, Exception) as exc:
                    # Image failures are non-fatal; keep the rest of the page.
                    warnings.append(f"Image skipped ({source}): {exc.__class__.__name__}")
                    continue
                assets.append(
                    {
                        "id": asset.id,
                        "source": source,
                        "sourceUrl": url,
                        "width": asset.width,
                        "height": asset.height,
                    }
                )
            if not assets:
                warnings.append("No preview images could be loaded yet.")

            status = "ready" if (description or assets) and assets else "partial"
            if not description:
                status = "partial"

            payload = {
                "gameId": game.id,
                "status": status,
                "title": title,
                "developer": developer,
                "version": version,
                "updated": updated,
                "description": description,
                "tags": tags,
                "genres": genres,
                "images": assets,
                "sources": {
                    "f95": _source_public(f95_res),
                    "lewdcorner": _source_public(lc_res),
                },
                "warnings": _dedupe(warnings),
                "fetchedAt": _iso(now),
                "lastAttemptAt": _iso(now),
                "stale": False,
                "refreshing": False,
                "cacheHit": False,
            }
            self._save_record(
                game.id, payload, now=now, ttl=float(self.config.metadata_ttl_seconds)
            )
            return self._public(payload)

    def _handle_no_match(
        self,
        game_id: str,
        previous: Optional[dict],
        f95_res: Resolution,
        lc_res: Resolution,
        *,
        now: float,
    ) -> dict:
        warnings: list[str] = []
        if f95_res.error:
            warnings.append(_source_warning("F95", f95_res))
        if lc_res.error:
            warnings.append(_source_warning("LewdCorner", lc_res))
        if not warnings:
            warnings.append("No matching thread was found on F95 or LewdCorner yet.")
        warnings = _dedupe(warnings)

        if previous and previous.get("status") in {"ready", "partial"}:
            # Keep the last good page; report the failed attempt without wiping
            # a description or gallery the user already has.
            preserved = dict(previous)
            preserved["warnings"] = warnings
            preserved["sources"] = _preserved_sources(
                previous.get("sources", {}), f95_res, lc_res
            )
            preserved["lastAttemptAt"] = _iso(now)
            preserved["stale"] = True
            preserved["refreshing"] = False
            retry_ttl = min(float(self.config.metadata_ttl_seconds), 3600.0)
            # Keep fetchedAt from the previous good snapshot; expires_at is
            # based on now so the failed refresh is not retried in a tight loop.
            self._save_record(game_id, preserved, now=now, ttl=retry_ttl)
            return self._public(preserved)

        # "blocked" is honest about a source we could not search (sign-in or a
        # browser challenge blocking automated access), unlike "unmatched",
        # which means both sources were actually searched.
        status = "blocked" if (f95_res.needs_auth or lc_res.needs_auth) else "unmatched"
        payload = {
            "gameId": game_id,
            "status": status,
            "title": "",
            "developer": "",
            "version": "",
            "updated": "",
            "description": "",
            "tags": [],
            "genres": [],
            "images": [],
            "sources": {
                "f95": _source_public(f95_res),
                "lewdcorner": _source_public(lc_res),
            },
            "warnings": warnings,
            "fetchedAt": _iso(now),
            "lastAttemptAt": _iso(now),
            "stale": False,
            "refreshing": False,
            "cacheHit": False,
        }
        retry_ttl = min(float(self.config.metadata_ttl_seconds), 3600.0)
        self._save_record(game_id, payload, now=now, ttl=retry_ttl)
        return self._public(payload)

    # ------------------------------------------------------------- presentation
    def _placeholder(self, game: Any) -> dict:
        return {
            "gameId": game.id,
            "status": "pending",
            "title": getattr(game, "title", ""),
            "developer": "",
            "version": "",
            "updated": "",
            "description": "",
            "tags": [],
            "genres": [],
            "images": [],
            "sources": {},
            "warnings": [],
            "fetchedAt": "",
            "lastAttemptAt": "",
            "stale": False,
            "refreshing": True,
            "cacheHit": False,
        }

    def _public(self, payload: dict) -> dict:
        result = dict(payload)
        result["cacheHit"] = bool(payload.get("cacheHit", False))
        images = []
        for image in payload.get("images", []):
            image_id = image.get("id", "")
            images.append(
                {
                    "id": image_id,
                    "source": image.get("source", ""),
                    "width": image.get("width", 0),
                    "height": image.get("height", 0),
                    "thumbPath": f"/api/v1/images/{image_id}?size=thumb",
                    "displayPath": f"/api/v1/images/{image_id}?size=display",
                }
            )
        result["images"] = images
        if not payload.get("sources"):
            result.pop("sources", None)
        return result


def _source_public(res: Resolution) -> dict:
    return {
        "matched": bool(res.matched),
        "url": res.url or "",
        "confidence": round(float(res.confidence), 3),
        "alternatives": res.alternatives[:8],
        "error": res.error or "",
        "needsAuth": bool(res.needs_auth),
    }


def _preserved_sources(
    previous_sources: dict, f95_res: Resolution, lc_res: Resolution
) -> dict:
    """Keep the last matched thread links when a refresh temporarily fails.

    The description and gallery we display still came from those threads, so
    wiping their links just because the site timed out would be misleading.
    """
    out: dict[str, dict] = {}
    for key, res in (("f95", f95_res), ("lewdcorner", lc_res)):
        current = _source_public(res)
        old = previous_sources.get(key) or {}
        if old.get("matched") and not current["matched"]:
            merged = dict(old)
            merged["error"] = current["error"] or (
                "Refresh did not find an exact match; showing the last matched thread."
            )
            merged["needsAuth"] = current["needsAuth"]
            if current.get("alternatives"):
                merged["alternatives"] = current["alternatives"]
            out[key] = merged
        else:
            out[key] = current
    return out


def _source_warning(name: str, res: Resolution) -> str:
    if res.needs_auth and res.error:
        return f"{name}: {res.error}"
    if res.error:
        return f"{name}: {res.error}"
    return f"{name}: no exact match found."
