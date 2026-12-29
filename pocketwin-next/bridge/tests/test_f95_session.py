from __future__ import annotations

import pytest

from conftest import F95_BASE, FakeHttp, fixture_text

from pocketwin_bridge.f95_session import (
    LEWDCORNER_ALLOWED_COOKIE_DOMAINS,
    F95LoginError,
    F95SessionManager,
    ForumSessionManager,
)
from pocketwin_bridge.http_client import HttpResponse
from pocketwin_bridge.secret_vault import SecretVault


def _login_routes(http: FakeHttp, success: bool = True):
    http.add_text(f"{F95_BASE}/login/", fixture_text("login_form.html"))

    def handle_login(url, headers, data):
        if success:
            http.cookies.set("xf_user", "session-secret-value", domain="f95zone.to", path="/")
            http.cookies.set("xf_csrf", "csrf-value", domain="f95zone.to", path="/")
            return HttpResponse(status=200, url=f"{F95_BASE}/", text="<html>Welcome back</html>")
        return HttpResponse(status=200, url=f"{F95_BASE}/login/", text=fixture_text("login_challenge.html"))

    http.add_handler(f"{F95_BASE}/login/login", handle_login)


def test_successful_login_stores_encrypted_cookies_and_reloads(tmp_path):
    vault = SecretVault(tmp_path / "f95_session.bin")
    if not vault.available():
        pytest.skip("Encrypted secret storage is not available on this platform")
    http = FakeHttp()
    _login_routes(http, success=True)
    manager = F95SessionManager(http, F95_BASE, vault)
    manager.login("demo-user", "demo-password")
    assert manager.has_session()
    assert vault.exists()
    raw_file = vault.path.read_bytes()
    assert b"session-secret-value" not in raw_file
    assert b"xf_user" not in raw_file

    second_http = FakeHttp()
    second = F95SessionManager(second_http, F95_BASE, vault)
    assert second.load() is True
    assert second.has_session()
    assert second_http.cookies.get("xf_user") == "session-secret-value"
    second.clear()
    assert not vault.exists()
    assert not second.has_session()


def test_login_challenge_fails_closed_without_saving(tmp_path):
    vault = SecretVault(tmp_path / "f95_session.bin")
    http = FakeHttp()
    _login_routes(http, success=False)
    manager = F95SessionManager(http, F95_BASE, vault)
    with pytest.raises(F95LoginError) as excinfo:
        manager.login("demo-user", "demo-password")
    assert "captcha" in str(excinfo.value).casefold()
    assert not vault.exists()
    assert not manager.has_session()


def test_import_netscape_cookies_keeps_only_f95_domain(tmp_path):
    vault = SecretVault(tmp_path / "f95_session.bin")
    if not vault.available():
        pytest.skip("Encrypted secret storage is not available on this platform")
    cookies_path = tmp_path / "cookies.txt"
    cookies_path.write_text(
        "# Netscape HTTP Cookie File\n"
        ".f95zone.to\tTRUE\t/\tTRUE\t2147483647\txf_user\tsession-secret-value\n"
        ".example.com\tTRUE\t/\tFALSE\t2147483647\txf_user\tevilevil\n",
        encoding="utf-8",
    )
    http = FakeHttp()
    manager = F95SessionManager(http, F95_BASE, vault)
    assert manager.import_netscape_cookies(cookies_path) == 1
    assert manager.has_session()
    assert vault.exists()
    cookies_by_domain = {}
    for cookie in http.cookies:
        cookies_by_domain.setdefault(cookie.domain.lstrip("."), []).append(cookie)
    assert "example.com" not in cookies_by_domain
    assert [c.value for c in cookies_by_domain["f95zone.to"]] == ["session-secret-value"]


def test_import_rejects_file_without_f95_session(tmp_path):
    vault = SecretVault(tmp_path / "f95_session.bin")
    cookies_path = tmp_path / "cookies.txt"
    cookies_path.write_text(
        "# Netscape HTTP Cookie File\n"
        ".example.com\tTRUE\t/\tFALSE\t2147483647\txf_user\tevilevil\n",
        encoding="utf-8",
    )
    manager = F95SessionManager(FakeHttp(), F95_BASE, vault)
    with pytest.raises(F95LoginError):
        manager.import_netscape_cookies(cookies_path)
    assert not vault.exists()


def test_lewdcorner_cookies_import_without_account_or_xf_user(tmp_path):
    vault = SecretVault(tmp_path / "lewdcorner_session.bin")
    if not vault.available():
        pytest.skip("Encrypted secret storage is not available on this platform")
    cookies_path = tmp_path / "cookies.txt"
    cookies_path.write_text(
        "# Netscape HTTP Cookie File\n"
        ".lewdcorner.com\tTRUE\t/\tTRUE\t2147483647\tcf_clearance\tclearance-value\n"
        ".f95zone.to\tTRUE\t/\tTRUE\t2147483647\txf_user\twrong-site-value\n",
        encoding="utf-8",
    )
    manager = ForumSessionManager(
        FakeHttp(),
        "https://lewdcorner.com",
        vault,
        domains=LEWDCORNER_ALLOWED_COOKIE_DOMAINS,
        required_cookie=None,
        label="LewdCorner",
    )
    # cf_clearance is a browser-clearance cookie, not an account credential.
    assert manager.import_netscape_cookies(cookies_path) == 1
    assert manager.has_session() is True
    assert manager.http.cookies.get("cf_clearance", domain=".lewdcorner.com") == "clearance-value"
    reloaded = ForumSessionManager(
        FakeHttp(),
        "https://lewdcorner.com",
        vault,
        domains=LEWDCORNER_ALLOWED_COOKIE_DOMAINS,
        required_cookie=None,
        label="LewdCorner",
    )
    assert reloaded.load() is True
    assert reloaded.http.cookies.get("cf_clearance", domain=".lewdcorner.com") == "clearance-value"
    assert reloaded.http.cookies.get("xf_user", domain=".f95zone.to") is None
