from conftest import (
    F95_BASE,
    F95_IMAGE_URLS,
    F95_SEARCH_URL,
    F95_THREAD_URL,
    LC_BASE,
    LC_IMAGE_URLS,
    LC_SEARCH_URL,
    LC_THREAD_URL,
    FakeHttp,
    challenge_page,
    fixture_text,
)

from pocketwin_bridge.sources import (
    F95Source,
    LewdCornerSource,
    parse_search_results,
    parse_thread_html,
)


def test_f95_thread_parse_extracts_only_safe_description_metadata():
    thread = parse_thread_html(fixture_text("f95_thread.html"), F95_THREAD_URL, "f95")
    assert thread.title == "Post Nut Calamity"
    assert thread.developer == "Neat Games"
    assert thread.version == "0.4.2"
    assert thread.updated == "2026-12-01"
    assert thread.genres[:2] == ["3DCG", "Adventure"]
    for expected in ("corruption", "dating sim", "Female Protagonist", "Comedy"):
        assert expected in thread.tags
    assert "Every choice changes who trusts you." in thread.description
    # Site chrome, spoilers, download links and the download tail are excluded.
    assert "Navigation that must never" not in thread.description
    assert "Footer boilerplate" not in thread.description
    assert "secret-download.invalid" not in thread.description
    assert "mega.nz" not in thread.description.casefold()
    assert "pixeldrain" not in thread.description.casefold()
    assert "trailing download section" not in thread.description
    assert thread.images == F95_IMAGE_URLS
    assert all("smilies" not in url for url in thread.images)


def test_lewdcorner_thread_parse_keeps_gallery_and_tags():
    thread = parse_thread_html(
        fixture_text("lewdcorner_thread.html"), LC_THREAD_URL, "lewdcorner"
    )
    assert thread.title == "Post Nut Calamity [v0.4.2]"
    assert "apartment dating sim" in thread.description
    assert thread.images == LC_IMAGE_URLS
    assert thread.tags == ["3DCG", "Sandbox"]
    assert "workupload" not in thread.description.casefold()


def test_search_parser_canonicalises_and_deduplicates_threads():
    html = fixture_text("search_results.html")
    candidates = parse_search_results(html, F95_BASE, "f95")
    urls = [c.url for c in candidates]
    assert urls == [
        "https://f95zone.to/threads/12345/",
        "https://f95zone.to/threads/55555/",
        "https://f95zone.to/threads/99999/",
    ]
    again = parse_search_results(html + html, LC_BASE, "lewdcorner")
    assert len(again) == 3
    assert again[0].url == "https://lewdcorner.com/threads/12345/"


def test_source_rejects_urls_outside_its_own_threads():
    source = F95Source(F95_BASE, FakeHttp())
    assert source.validate_thread_url("https://f95zone.to/threads/post.12345/") == F95_THREAD_URL
    assert source.validate_thread_url("http://f95zone.to/threads/12345/") is None
    assert source.validate_thread_url("https://evil.example/threads/12345/") is None
    assert source.validate_thread_url("https://f95zone.to/members/12345/") is None
    assert source.validate_thread_url("https://f95zone.to.evil.example/threads/12345/") is None

    lc = LewdCornerSource(LC_BASE, FakeHttp())
    assert lc.validate_thread_url(F95_THREAD_URL) is None
    assert lc.validate_thread_url(LC_THREAD_URL) == LC_THREAD_URL


def test_source_resolves_search_and_fetches_thread(forum_http):
    source = F95Source(F95_BASE, forum_http)
    resolution = source.resolve("Post Nut Calamity", developer="Neat Games")
    assert resolution.matched is True
    assert resolution.source == "f95"
    assert source.display_name == "F95zone"
    assert resolution.url == F95_THREAD_URL
    assert resolution.thread is not None
    assert resolution.thread.developer == "Neat Games"
    assert len(resolution.alternatives) == 3
    assert any(call[1] == F95_SEARCH_URL for call in forum_http.calls)
    assert any(call[1] == F95_THREAD_URL for call in forum_http.calls)


def test_unavailable_source_returns_needs_auth_without_network():
    http = FakeHttp()
    source = F95Source(
        F95_BASE,
        http,
        available=lambda: False,
        unavailable_message="Sign in first.",
    )
    resolution = source.resolve("Post Nut Calamity")
    assert resolution.matched is False
    assert resolution.needs_auth is True
    assert resolution.error == "Sign in first."
    assert http.calls == []


def test_source_reports_no_match_and_http_errors(forum_http):
    source = F95Source(F95_BASE, forum_http)
    forum_http.add_text(
        F95_BASE + "/search/?q=Completely+Different+Name&t=post&o=relevance",
        fixture_text("search_results.html"),
    )
    no_match = source.resolve("Completely Different Name")
    assert no_match.matched is False
    assert no_match.error is None
    assert len(no_match.alternatives) == 3

    broken = FakeHttp()
    broken.add_text(
        F95_BASE + "/search/?q=Post+Nut+Calamity&t=post&o=relevance",
        fixture_text("search_results.html"),
    )
    broken.add_text(F95_THREAD_URL, "server exploded", status=503)
    failure = F95Source(F95_BASE, broken).resolve("Post Nut Calamity")
    assert failure.matched is False
    assert "HTTP 503" in (failure.error or "")


def test_cloudflare_challenge_is_reported_honestly_not_as_no_match():
    http = FakeHttp()
    http.add_text(LC_SEARCH_URL, challenge_page(), status=403)
    source = LewdCornerSource(LC_BASE, http)
    resolution = source.resolve("Post Nut Calamity")
    assert resolution.matched is False
    assert resolution.needs_auth is True
    # This is a browser challenge, not proof that no thread exists.
    assert resolution.error is not None
    assert "Cloudflare" in resolution.error
    assert "import-cookies" in resolution.error
    assert len(http.calls) == 1

    # A 200 status carrying the same challenge must be caught too.
    http2 = FakeHttp()
    http2.add_text(LC_SEARCH_URL, challenge_page(), status=200)
    resolution2 = LewdCornerSource(LC_BASE, http2).resolve("Post Nut Calamity")
    assert resolution2.needs_auth is True
    assert resolution2.matched is False


def test_challenge_on_thread_page_is_not_reported_as_http_error(forum_http):
    forum_http.add_text(F95_THREAD_URL, challenge_page(), status=403)
    resolution = F95Source(F95_BASE, forum_http).resolve("Post Nut Calamity")
    assert resolution.matched is False
    assert resolution.needs_auth is True
    assert "Cloudflare" in (resolution.error or "")


def test_expired_session_login_wall_is_reported_as_needs_auth():
    http = FakeHttp()
    http.add_text(
        F95_SEARCH_URL,
        "<html><body><h1>Log in</h1><p>You must be logged in to do that.</p></body></html>",
        status=200,
    )
    source = F95Source(F95_BASE, http)
    resolution = source.resolve("Post Nut Calamity")
    assert resolution.matched is False
    assert resolution.needs_auth is True
    assert "signed-in" in (resolution.error or "")
    assert "import-cookies" in (resolution.error or "")


def test_lewdcorner_resolves_without_credentials(forum_http):
    source = LewdCornerSource(LC_BASE, forum_http)
    resolution = source.resolve("Post Nut Calamity")
    assert resolution.matched is True
    assert resolution.source == "lewdcorner"
    assert source.display_name == "LewdCorner"
    assert resolution.url == LC_THREAD_URL
    assert resolution.thread is not None
    assert resolution.thread.images == LC_IMAGE_URLS
    urls = [c[1] for c in forum_http.calls]
    assert LC_SEARCH_URL in urls and LC_THREAD_URL in urls
