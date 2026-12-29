"""Forum sign-in and cookie persistence (F95 and LewdCorner).

This is intentionally conservative: it performs a normal XenForo login form
submission for F95 and stops if the site asks for a captcha, two-step check or
Cloudflare challenge. When that happens, finish signing in in a normal browser
and import a Netscape ``cookies.txt`` export. Only cookies for the one allowed
forum domain are kept, and they are stored through the secret vault.

The same class handles LewdCorner's browser cookies (including Cloudflare
clearance) even though public LewdCorner threads need no account.
"""

from __future__ import annotations

import http.cookiejar
import json
import time
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup

from .http_client import FetchError, RateLimitedSession, is_anti_bot_challenge
from .secret_vault import SecretVault, SecretVaultError

F95_ALLOWED_COOKIE_DOMAINS = ("f95zone.to",)
LEWDCORNER_ALLOWED_COOKIE_DOMAINS = ("lewdcorner.com",)


class F95LoginError(RuntimeError):
    pass


class ForumSessionManager:
    def __init__(
        self,
        http: RateLimitedSession,
        base_url: str,
        vault: SecretVault,
        *,
        domains: Optional[tuple[str, ...]] = None,
        required_cookie: Optional[str] = "xf_user",
        label: str = "F95",
    ) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")
        self.vault = vault
        self.domains = tuple(d.strip(".").lower() for d in (domains or F95_ALLOWED_COOKIE_DOMAINS))
        self.required_cookie = required_cookie
        self.label = label
        self.last_error: Optional[str] = None

    def _domain_allowed(self, raw_domain: str) -> bool:
        domain = (raw_domain or "").lstrip(".").lower()
        return any(domain == allowed or domain.endswith("." + allowed) for allowed in self.domains)

    def _save_cookies(self) -> None:
        records: list[dict] = []
        for cookie in self.http.cookies:
            if not self._domain_allowed(cookie.domain or ""):
                continue
            records.append(
                {
                    "name": cookie.name,
                    "value": cookie.value,
                    "domain": cookie.domain,
                    "path": cookie.path or "/",
                    "secure": bool(cookie.secure),
                    "expires": cookie.expires,
                    "rest": (
                        {"HttpOnly": True}
                        if cookie.has_nonstandard_attr("HttpOnly")
                        else {}
                    ),
                }
            )
        if not records:
            raise F95LoginError(f"Sign-in did not produce any {self.label} session cookies.")
        blob = json.dumps(records).encode("utf-8")
        self.vault.save(blob)

    def load(self) -> bool:
        """Load a previously saved session. Returns True if cookies exist."""
        if not self.vault.exists():
            return False
        try:
            raw = json.loads(self.vault.load().decode("utf-8"))
        except (SecretVaultError, ValueError, OSError) as exc:
            self.last_error = f"Saved {self.label} session could not be loaded: {exc}"
            return False
        count = 0
        for record in raw:
            domain = str(record.get("domain", ""))
            if not self._domain_allowed(domain):
                continue
            self.http.cookies.set(
                str(record.get("name", "")),
                str(record.get("value", "")),
                domain=domain or self.domains[0],
                path=record.get("path") or "/",
                secure=bool(record.get("secure")),
                expires=record.get("expires"),
            )
            count += 1
        return count > 0

    def has_session(self) -> bool:
        for cookie in self.http.cookies:
            if not self._domain_allowed(cookie.domain or ""):
                continue
            if self.required_cookie is None or cookie.name == self.required_cookie:
                return True
        return False

    def login(self, username: str, password: str, *, remember: bool = True) -> None:
        if not username or not password:
            raise F95LoginError("Username and password are required.")
        self.last_error = None
        try:
            self.http.cookies.clear()
            login_page = self.http.get(f"{self.base_url}/login/")
            if is_anti_bot_challenge(login_page):
                raise F95LoginError(
                    f"{self.label} blocked automated sign-in with a browser/Cloudflare challenge. "
                    "Sign in in a normal browser, export cookies.txt, then run "
                    "`import-cookies <file> --source f95`."
                )
            if not login_page.ok:
                raise F95LoginError(
                    f"{self.label} login page returned HTTP {login_page.status}. "
                    "A challenge may be blocking automated sign-in."
                )
            soup = BeautifulSoup(login_page.text, "lxml")
            token_input = soup.find("input", attrs={"name": "_xfToken"})
            token = str(token_input.get("value", "")) if token_input else ""
            if not token:
                raise F95LoginError(
                    f"{self.label} login form was not found. Sign in through a browser and import cookies instead."
                )
            response = self.http.post(
                f"{self.base_url}/login/login",
                data={
                    "login": username,
                    "password": password,
                    "_xfToken": token,
                    "remember": "1" if remember else "0",
                    "redirect": self.base_url + "/",
                },
                headers={
                    "Referer": f"{self.base_url}/login/",
                    "Origin": self.base_url,
                },
            )
            if self.has_session():
                self._save_cookies()
                return
            detail = _extract_login_error(response.text)
            self.last_error = detail or (
                "The site did not accept the sign-in; it may require a captcha or two-step check."
            )
            raise F95LoginError(self.last_error)
        except FetchError as exc:
            self.last_error = f"Could not reach {self.label}: {exc}"
            raise F95LoginError(self.last_error) from exc

    def import_netscape_cookies(self, path: Path | str) -> int:
        """Import browser-exported cookies.txt for this forum only."""
        jar = http.cookiejar.MozillaCookieJar(str(path))
        try:
            jar.load(ignore_discard=True, ignore_expires=False)
        except (OSError, http.cookiejar.LoadError) as exc:
            raise F95LoginError(f"Could not read cookies.txt: {exc}") from exc
        count = 0
        for cookie in jar:
            if not self._domain_allowed(cookie.domain or ""):
                continue
            self.http.cookies.set(
                cookie.name,
                cookie.value,
                domain=cookie.domain,
                path=cookie.path or "/",
                secure=bool(cookie.secure),
                expires=cookie.expires,
            )
            count += 1
        if not self.has_session():
            if self.required_cookie:
                message = (
                    f"cookies.txt did not contain a logged-in {self.label} session "
                    f"({self.required_cookie})."
                )
            else:
                message = f"cookies.txt did not contain any {self.domains[0]} cookies."
            raise F95LoginError(message)
        self._save_cookies()
        return count

    def clear(self) -> None:
        self.http.cookies.clear()
        try:
            self.vault.path.unlink(missing_ok=True)
        except OSError:
            pass


# Backwards-compatible name for the F95-specific default configuration.
F95SessionManager = ForumSessionManager


def _extract_login_error(html: str) -> str:
    soup = BeautifulSoup(html or "", "lxml")
    node = soup.select_one(".blockMessage--error, .error, .formRow--error, .alert--error")
    if node:
        text = " ".join(node.get_text(" ", strip=True).split())
        return text[:300]
    return ""
