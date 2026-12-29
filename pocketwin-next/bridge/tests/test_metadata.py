from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from conftest import (
    F95_BASE,
    F95_SEARCH_URL,
    F95_THREAD_URL,
    LC_BASE,
    LC_IMAGE_URLS,
    LC_SEARCH_URL,
    LC_THREAD_URL,
    StubCatalog,
    challenge_page,
    fixture_text,
)

from pocketwin_bridge.config import BridgeConfig
from pocketwin_bridge.images import ImageService
from pocketwin_bridge.metadata_service import MetadataService
from pocketwin_bridge.sources import F95Source, LewdCornerSource

GAME = SimpleNamespace(id="g_test01", title="Post Nut Calamity")


def make_service(
    tmp_path,
    http,
    *,
    f95_available=True,
    config: BridgeConfig | None = None,
    max_gallery: int = 12,
):
    config = config or BridgeConfig()
    config.data_dir = tmp_path
    config.ensure_dirs()
    config.max_gallery_images = max_gallery
    config.request_interval_seconds = 0
    images = ImageService(config, url_validator=lambda _url: None)
    catalog = StubCatalog({GAME.id: GAME})
    f95 = F95Source(
        config.f95_base_url,
        http,
        max_images=24,
        available=lambda: f95_available,
        unavailable_message="Sign in to F95 on the PC first.",
    )
    lewdcorner = LewdCornerSource(config.lewdcorner_base_url, http, max_images=24)
    service = MetadataService(
        config,
        catalog,
        f95,
        lewdcorner,
        images,
        http_for_source={"f95": http, "lewdcorner": http},
        db_path=":memory:",
    )
    return service, config, images


def test_refresh_merges_f95_text_with_lewdcorner_images_first(tmp_path, forum_http):
    service, _config, images = make_service(tmp_path, forum_http)
    record = service.refresh(GAME)

    assert record["status"] == "ready"
    assert record["title"] == "Post Nut Calamity"
    assert record["developer"] == "Neat Games"
    assert record["version"] == "0.4.2"
    assert record["updated"] == "2026-12-01"
    # F95 copy wins over LewdCorner's fallback description.
    assert "chaotic apartment" in record["description"]
    assert "LewdCorner's backup thread" not in record["description"]
    # Tags and genres combine both sites without duplicates.
    assert "Female Protagonist" in record["tags"] and "3DCG" in record["tags"]
    assert record["genres"][:2] == ["3DCG", "Adventure"]
    assert record["sources"]["f95"]["matched"] is True
    assert record["sources"]["f95"]["url"] == F95_THREAD_URL
    assert record["sources"]["lewdcorner"]["matched"] is True
    assert record["sources"]["lewdcorner"]["url"] == LC_THREAD_URL

    # Images are LewdCorner first, then F95 extras, all served from local cache.
    assert [img["source"] for img in record["images"]] == [
        "lewdcorner",
        "lewdcorner",
        "lewdcorner",
        "f95",
        "f95",
    ]
    for image in record["images"]:
        assert image["thumbPath"] == f"/api/v1/images/{image['id']}?size=thumb"
        assert images.has_image(image["id"])
        assert images.get_jpeg(image["id"], "thumb")[:2] == b"\xff\xd8"
        assert images.get_jpeg(image["id"], "display")[:2] == b"\xff\xd8"
    assert "sourceUrl" not in record["images"][0]
    service.shutdown()


def test_f95_unavailable_falls_back_to_lewdcorner_without_touching_f95(
    tmp_path, forum_http
):
    service, _config, _images = make_service(tmp_path, forum_http, f95_available=False)
    record = service.refresh(GAME)

    assert record["status"] == "ready"
    assert "balancing act" in record["description"]
    assert "Neat Games" not in record["developer"]  # LC fixture has no dev field
    assert record["sources"]["f95"]["matched"] is False
    assert record["sources"]["f95"]["needsAuth"] is True
    assert any("F95" in warning and "Sign in" in warning for warning in record["warnings"])
    assert record["sources"]["lewdcorner"]["matched"] is True
    assert all(img["source"] == "lewdcorner" for img in record["images"])
    f95_calls = [url for _method, url, _headers in forum_http.calls if "f95zone" in url]
    assert f95_calls == []
    service.shutdown()


def test_lewdcorner_missing_keeps_f95_metadata(tmp_path, forum_http):
    # Make every LewdCorner request fail while F95 stays healthy.
    forum_http.add_text(LC_SEARCH_URL, "down", status=503)
    service, _config, _images = make_service(tmp_path, forum_http)
    record = service.refresh(GAME)
    assert record["status"] == "ready"
    assert record["description"]
    assert record["sources"]["f95"]["matched"] is True
    assert record["sources"]["lewdcorner"]["matched"] is False
    assert record["sources"]["lewdcorner"]["error"]
    assert all(img["source"] == "f95" for img in record["images"])
    assert any("LewdCorner" in warning for warning in record["warnings"])
    service.shutdown()


def test_manual_override_bypasses_search_and_validates_urls(tmp_path, forum_http):
    service, _config, _images = make_service(tmp_path, forum_http)
    with pytest.raises(ValueError):
        service.set_override(GAME.id, f95_url="https://evil.example/threads/1/")
    with pytest.raises(ValueError):
        service.set_override(GAME.id, lewdcorner_url="https://f95zone.to/threads/1/")

    result = service.set_override(
        GAME.id,
        f95_url=f"{F95_BASE}/threads/post-nut-calamity.12345/page-3",
        lewdcorner_url=f"{LC_BASE}/threads/whatever.12345/",
    )
    assert result["f95Url"] == F95_THREAD_URL
    assert result["lewdcornerUrl"] == LC_THREAD_URL

    forum_http.calls.clear()
    record = service.refresh(GAME)
    assert record["status"] == "ready"
    called_urls = [url for _method, url, _headers in forum_http.calls]
    assert F95_SEARCH_URL not in called_urls
    assert LC_SEARCH_URL not in called_urls
    assert F95_THREAD_URL in called_urls
    assert LC_THREAD_URL in called_urls

    cleared = service.set_override(GAME.id)
    assert cleared == {
        "gameId": GAME.id,
        "f95Url": None,
        "lewdcornerUrl": None,
        "title": None,
        "developer": None,
    }
    service.shutdown()


def test_no_match_returns_unmatched_placeholder(tmp_path, forum_http):
    for url in list(forum_http.routes):
        if "/search/" in url:
            forum_http.add_text(url, fixture_text("search_no_results.html"))
    service, _config, _images = make_service(tmp_path, forum_http)
    record = service.refresh(GAME)
    assert record["status"] == "unmatched"
    assert record["description"] == ""
    assert record["images"] == []
    assert record["sources"]["f95"]["matched"] is False
    assert record["sources"]["lewdcorner"]["matched"] is False
    assert record["warnings"]
    service.shutdown()


def test_challenged_sources_are_blocked_not_unmatched(tmp_path, forum_http):
    for url in (F95_SEARCH_URL, LC_SEARCH_URL):
        forum_http.add_text(url, challenge_page(), status=403)
    service, _config, _images = make_service(tmp_path, forum_http)
    record = service.refresh(GAME)
    assert record["status"] == "blocked"
    assert record["description"] == ""
    assert record["sources"]["f95"]["needsAuth"] is True
    assert record["sources"]["lewdcorner"]["needsAuth"] is True
    assert all("Cloudflare" in warning for warning in record["warnings"])
    assert not any("no exact match" in warning.casefold() for warning in record["warnings"])
    service.shutdown()


def test_f95_missing_plus_lewdcorner_challenge_is_blocked_not_unmatched(
    tmp_path, forum_http
):
    forum_http.add_text(LC_SEARCH_URL, challenge_page(), status=403)
    service, _config, _images = make_service(tmp_path, forum_http, f95_available=False)
    record = service.refresh(GAME)
    assert record["status"] == "blocked"
    assert record["sources"]["f95"]["needsAuth"] is True
    assert record["sources"]["lewdcorner"]["needsAuth"] is True
    service.shutdown()


def test_failed_refresh_preserves_last_good_page_and_sources(tmp_path, forum_http):
    service, _config, _images = make_service(tmp_path, forum_http)
    clock = [1_800_000_000.0]
    service._now = lambda: clock[0]  # noqa: SLF001 - deterministic timestamps in tests
    first = service.refresh(GAME)
    assert first["status"] == "ready"
    first_fetched = first["fetchedAt"]

    # Every site request now fails a few minutes later.
    clock[0] += 300
    forum_http.routes.clear()
    second = service.refresh(GAME)
    assert second["status"] == "ready"
    assert second["stale"] is True
    assert second["description"] == first["description"]
    assert second["images"] == first["images"]
    assert second["fetchedAt"] == first_fetched
    assert second["lastAttemptAt"] != first["lastAttemptAt"]
    assert second["warnings"]
    # The page still came from these threads, so their links stay visible.
    assert second["sources"]["f95"]["url"] == F95_THREAD_URL
    assert second["sources"]["f95"]["matched"] is True
    assert second["sources"]["f95"]["error"]
    assert second["sources"]["lewdcorner"]["url"] == LC_THREAD_URL
    service.shutdown()


def test_image_failures_are_skipped_not_fatal(tmp_path, forum_http):
    forum_http.add_text(LC_IMAGE_URLS[0], "<html>login wall</html>", content_type="text/html")
    service, _config, _images = make_service(tmp_path, forum_http)
    record = service.refresh(GAME)
    assert record["status"] == "ready"
    assert len(record["images"]) == 4
    assert any("Image skipped" in warning for warning in record["warnings"])
    service.shutdown()


def test_describe_is_non_blocking_and_schedules_refresh(tmp_path, forum_http):
    service, _config, _images = make_service(tmp_path, forum_http)
    described = service.describe(GAME)
    assert described["status"] == "pending"
    assert described["refreshing"] is True
    assert service.wait_for_idle(10)
    final = service.describe(GAME)
    assert final["status"] == "ready"
    assert final["refreshing"] is False
    assert final["stale"] is False
    service.shutdown()


def test_cache_ttl_controls_refresh(tmp_path, forum_http):
    clock = [1_000_000.0]
    service, config, _images = make_service(tmp_path, forum_http)
    service._now = lambda: clock[0]  # noqa: SLF001 - deterministic clock in tests
    config.metadata_ttl_seconds = 100

    service.refresh(GAME)
    forum_http.calls.clear()
    cached = service.describe(GAME)
    assert cached["status"] == "ready"
    assert cached["stale"] is False
    assert forum_http.calls == []

    clock[0] += 101
    stale = service.describe(GAME)
    assert stale["stale"] is True
    assert stale["refreshing"] is True
    assert service.wait_for_idle(10)
    fresh = service.describe(GAME)
    assert fresh["stale"] is False
    assert fresh["refreshing"] is False
    assert len(forum_http.calls) > 0
    service.shutdown()


def test_match_change_during_inflight_refresh_queues_a_second_refresh(
    tmp_path, forum_http
):
    service, _config, _images = make_service(tmp_path, forum_http)
    started = threading.Event()
    release = threading.Event()
    calls: list[float] = []

    def fake_refresh(game, *, force=True):
        calls.append(1.0)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        return {"gameId": game.id}

    service.refresh = fake_refresh  # type: ignore[method-assign]
    try:
        assert service.schedule_refresh(GAME) is True
        assert started.wait(5)
        # A manual match change arrives while the old refresh is still running.
        assert service.schedule_refresh(GAME, rerun=True) is False
        assert service.schedule_refresh(GAME, rerun=True) is False  # coalesced
        assert service.is_refreshing(GAME.id)
        release.set()
        assert service.wait_for_idle(5)
        assert len(calls) == 2
        assert not service.is_refreshing(GAME.id)
    finally:
        release.set()
        service.shutdown()


def test_gallery_is_capped(tmp_path, forum_http):
    service, _config, _images = make_service(tmp_path, forum_http, max_gallery=2)
    record = service.refresh(GAME)
    assert len(record["images"]) == 2
    assert all(image["source"] == "lewdcorner" for image in record["images"])
    service.shutdown()
