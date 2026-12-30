"""Apollo (Sunshine-compatible) host integration.

The PocketWin bridge stays the source of truth for the game catalog while
Apollo provides the actual Moonlight stream host. This module keeps Apollo's
app list in sync with the PocketWin library and lets VoidLink pair without the
user ever seeing a PIN prompt:

* Every PocketWin game is mirrored as an Apollo app entry with a deterministic
  UUID, so the phone can launch it through Apollo without ever showing Apollo's
  own app library.
* Catalog removals delete only PocketWin-managed entries. Deletion is deferred
  while that app is the one Apollo is currently streaming; a retry happens on
  the next sync after the session ends.
* Apollo's local admin credentials live in the bridge's DPAPI vault.
* VoidLink's generated pairing PIN is submitted automatically, and the newly
  paired client is granted launch + input permissions (Apollo otherwise only
  grants list/view to newly paired clients).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urlparse

import requests

try:  # Apollo's local web UI uses a self-signed certificate.
    import urllib3

    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:  # pragma: no cover
    pass

from .catalog import CatalogGame
from .config import BridgeConfig
from .secret_vault import SecretVault

log = logging.getLogger("pocketwin.apollo")

# Namespace for deterministic Apollo app UUIDs. Changing this orphans entries
# previously created by the bridge (they would no longer be tracked).
_APP_NAMESPACE = uuid.UUID("7a1d3f80-5cf4-4b2a-9d93-2a0c6e4f5b71")

# Apollo crypto::PERM::_all = all inputs + all operations + list/view/launch.
# Newly paired clients otherwise receive only list|view (launch is denied).
APOLLO_PERM_ALL = 0x071F1F00
APOLLO_PERM_LAUNCH = 0x04000000  # 1 << 26
APOLLO_PERM_INPUTS = 0x00001F00
CLIENT_NAME = "PocketWin"
MAX_APOLLO_APPS = 120
_SYNC_COOLDOWN_SECONDS = 5.0


class ApolloError(RuntimeError):
    pass


class ApolloNotConfigured(ApolloError):
    pass


def app_uuid_for_game(game_id: str) -> str:
    """Stable Apollo app UUID for a PocketWin catalog game id."""
    return str(uuid.uuid5(_APP_NAMESPACE, f"pocketwin:{game_id}")).upper()


def _app_payload(game: CatalogGame) -> dict[str, Any]:
    exe = str(game.executable)
    cmd = f'"{exe}"' if (" " in exe or "\t" in exe) else exe
    return {
        "name": game.title,
        "uuid": app_uuid_for_game(game.id),
        "cmd": cmd,
        "working-dir": str(game.executable.parent),
        "elevated": False,
        "exclude-global-prep-cmd": True,
        "exclude-global-state-cmd": True,
        # Create/use Apollo's SudoVDA virtual display for every PocketWin game
        # so streams never capture or spawn on the PC's physical monitors.
        "virtual-display": True,
        # When the phone disconnects, Apollo must terminate the game instead of
        # leaving it paused on the invisible virtual display (which would keep
        # the virtual display primary and trap the PC mouse on it).
        "terminate-on-pause": True,
    }


@dataclass
class StreamTarget:
    host: str
    http_port: int
    https_port: int
    app_uuid: str
    app_name: str
    game_id: str
    title: str
    already_running: bool = False

    def to_public(self) -> dict[str, Any]:
        return {
            "game_id": self.game_id,
            "title": self.title,
            "host": self.host,
            "http_port": self.http_port,
            "https_port": self.https_port,
            "app_uuid": self.app_uuid,
            "app_name": self.app_name,
            "already_running": self.already_running,
        }


class ApolloClient:
    """Synchronous client for Apollo's local web API (default :47990)."""

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        timeout: float = 8.0,
        session_factory: Callable[[], requests.Session] = requests.Session,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self._session_factory = session_factory
        self._session: Optional[requests.Session] = None
        self._lock = threading.Lock()

    def _new_session(self) -> requests.Session:
        session = self._session_factory()
        session.verify = False
        return session

    def _ensure_session(self) -> requests.Session:
        if self._session is not None:
            return self._session
        session = self._new_session()
        try:
            resp = session.post(
                f"{self.base_url}/api/login",
                json={"username": self.username, "password": self.password},
                timeout=self.timeout,
                verify=False,
            )
        except requests.RequestException as exc:
            raise ApolloError(f"Apollo web API is unreachable at {self.base_url}: {exc}") from exc
        if resp.status_code != 200:
            raise ApolloError(
                "Apollo rejected the saved admin credentials. "
                "Run `python -m pocketwin_bridge configure-apollo` to update them."
            )
        # Apollo/Sunshine answer a successful login with HTTP 200, an empty
        # body and an `auth` session cookie. Older builds may return JSON.
        raw = (resp.text or "").strip()
        if raw:
            try:
                body = resp.json()
            except ValueError as exc:
                raise ApolloError("Apollo returned an invalid login response.") from exc
            if isinstance(body, dict) and body.get("status") is False:
                raise ApolloError("Apollo rejected the saved admin credentials.")
        elif not getattr(resp, "cookies", None):
            raise ApolloError("Apollo returned an invalid login response.")
        self._session = session
        return session

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[dict] = None,
        refuse_is_error: bool = True,
    ) -> dict:
        with self._lock:
            session = self._ensure_session()
            try:
                resp = session.request(
                    method,
                    f"{self.base_url}{path}",
                    json=payload,
                    timeout=self.timeout,
                    verify=False,
                )
            except requests.RequestException as exc:
                self._session = None
                raise ApolloError(f"Apollo request failed: {path}: {exc}") from exc
            if resp.status_code == 401:
                # Session cookies can expire; retry once with a fresh login.
                self._session = None
                session = self._ensure_session()
                try:
                    resp = session.request(
                        method,
                        f"{self.base_url}{path}",
                        json=payload,
                        timeout=self.timeout,
                        verify=False,
                    )
                except requests.RequestException as exc:
                    self._session = None
                    raise ApolloError(f"Apollo request failed: {path}: {exc}") from exc
            if resp.status_code >= 400:
                raise ApolloError(f"Apollo returned HTTP {resp.status_code} for {path}.")
            try:
                data = resp.json()
            except ValueError as exc:
                raise ApolloError(f"Apollo returned invalid JSON for {path}.") from exc
            if not isinstance(data, dict):
                raise ApolloError(f"Apollo returned an unexpected response for {path}.")
            if refuse_is_error and data.get("status") is False:
                raise ApolloError(f"Apollo refused the request: {path}")
            return data

    def get_apps(self) -> dict:
        return self._request("GET", "/api/apps")

    def save_app(self, app: dict) -> None:
        self._request("POST", "/api/apps", app)

    def delete_app(self, app_uuid: str) -> None:
        self._request("POST", "/api/apps/delete", {"uuid": app_uuid})

    def list_clients(self) -> list[dict]:
        data = self._request("GET", "/api/clients/list")
        clients = data.get("named_certs") or []
        return [c for c in clients if isinstance(c, dict)]

    def update_client(self, client: dict, perm: int) -> None:
        payload = {
            "uuid": client.get("uuid", ""),
            "name": client.get("name", ""),
            "display_mode": client.get("display_mode", ""),
            "perm": perm,
            "enable_legacy_ordering": client.get("enable_legacy_ordering", True),
            "allow_client_commands": client.get("allow_client_commands", False),
            "always_use_virtual_display": client.get("always_use_virtual_display", False),
        }
        for key in ("do", "undo"):
            if client.get(key):
                payload[key] = client[key]
        self._request("POST", "/api/clients/update", payload)

    def submit_pin(self, pin: str, retry_timeout: float = 3.0) -> bool:
        """Submit the pairing PIN, retrying briefly while no session exists.

        Apollo's ``/api/pin`` returns ``{"status": false}`` until the client's
        ``/pair?phrase=getservercert`` request has registered a pairing
        session. The phone starts that blocking request right before asking the
        bridge to approve the PIN, so retry a false status briefly to cover the
        race while the pair request is still reaching Apollo.
        """
        deadline = time.monotonic() + max(0.0, retry_timeout)
        while True:
            data = self._request(
                "POST",
                "/api/pin",
                {"pin": pin, "name": CLIENT_NAME},
                refuse_is_error=False,
            )
            if data.get("status"):
                return True
            if time.monotonic() >= deadline:
                raise ApolloError("Apollo did not accept the pairing PIN.")
            time.sleep(0.15)


class ApolloCredentialStore:
    """Apollo admin credentials encrypted with the bridge's DPAPI vault."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._vault = SecretVault(path)

    def save(self, username: str, password: str) -> None:
        payload = json.dumps({"username": username, "password": password}).encode("utf-8")
        self._vault.save(payload)

    def load(self) -> Optional[tuple[str, str]]:
        if not self.path.exists():
            return None
        try:
            data = json.loads(self._vault.load().decode("utf-8"))
        except Exception as exc:
            log.warning("Stored Apollo credentials could not be read: %s", exc)
            return None
        username = str(data.get("username") or "")
        password = str(data.get("password") or "")
        if not username or not password:
            return None
        return username, password

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class ApolloCatalogSync:
    """Mirrors PocketWin games into Apollo's app list and handles pairing."""

    def __init__(
        self,
        config: BridgeConfig,
        client_factory: Optional[Callable[[], Optional[ApolloClient]]] = None,
        audio_isolator_factory: Optional[Callable[[CatalogGame], Any]] = None,
    ) -> None:
        self.config = config
        self._client_factory = client_factory
        self._audio_isolator_factory = audio_isolator_factory
        self._audio_isolator: Any = None
        self._lock = threading.Lock()
        self._state_path = config.apollo_sync_path
        self._credential_store = ApolloCredentialStore(config.apollo_credentials_path)
        self._state = self._load_state()
        self.last_error: Optional[str] = None
        self.last_sync: Optional[float] = None
        self._last_attempt: float = 0.0
        self._last_summary: Optional[dict[str, Any]] = None

    # ----- persistence -----

    def _load_state(self) -> dict:
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                managed = raw.get("managed")
                if isinstance(managed, dict):
                    return {
                        "managed": managed,
                        "pending_delete": [str(u) for u in (raw.get("pending_delete") or [])],
                    }
        except (FileNotFoundError, ValueError, OSError):
            pass
        return {"managed": {}, "pending_delete": []}

    def _save_state(self) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self._state_path)

    # ----- credentials -----

    def credentials(self) -> Optional[tuple[str, str]]:
        env_user = os.environ.get("POCKETWIN_APOLLO_USERNAME", "").strip()
        env_pass = os.environ.get("POCKETWIN_APOLLO_PASSWORD", "")
        if env_user and env_pass:
            return env_user, env_pass
        stored = self._credential_store.load()
        if stored:
            return stored
        configured_user = (self.config.apollo_username or "").strip()
        if configured_user and env_pass:
            return configured_user, env_pass
        return None

    def save_credentials(self, username: str, password: str) -> None:
        username = username.strip()
        if not username or not password:
            raise ApolloError("Apollo username and password are both required.")
        self._credential_store.save(username, password)
        self.config.apollo_username = username

    def available(self) -> bool:
        if self._client_factory is not None:
            return True
        if not self.config.apollo_enabled:
            return False
        return self.credentials() is not None

    def _make_client(self) -> Optional[ApolloClient]:
        if self._client_factory is not None:
            client = self._client_factory()
            if client is None:
                raise ApolloError(
                    "Apollo admin credentials are not configured. Run "
                    "`python -m pocketwin_bridge configure-apollo` on the PC."
                )
            return client
        if not self.config.apollo_enabled:
            return None
        creds = self.credentials()
        if not creds:
            raise ApolloError(
                "Apollo admin credentials are not configured. Run "
                "`python -m pocketwin_bridge configure-apollo` on the PC."
            )
        return ApolloClient(
            self.config.apollo_url,
            creds[0],
            creds[1],
            timeout=self.config.apollo_timeout_seconds,
        )

    # ----- sync -----

    def reconcile(self, games: Iterable[CatalogGame]) -> dict:
        """Add/update catalog games in Apollo and remove catalog-deleted ones.

        Never raises for an Apollo outage or configuration problem: the
        returned summary records the error and the next reconcile retries.
        Only entries this bridge created/tracked are ever modified or deleted.
        """
        games = list(games)
        with self._lock:
            self._last_attempt = time.monotonic()
            summary: dict[str, Any] = {
                "status": "ok",
                "configured": self.available(),
                "added": [],
                "updated": [],
                "deleted": [],
                "deferred": [],
                "error": None,
            }
            if not self.config.apollo_enabled:
                summary["status"] = "disabled"
                self._last_summary = summary
                return summary
            changed = False
            try:
                client = self._make_client()
                if client is None:
                    summary["status"] = "disabled"
                    self._last_summary = summary
                    return summary
                if len(games) > MAX_APOLLO_APPS:
                    raise ApolloError(
                        f"Too many games to sync ({len(games)} > {MAX_APOLLO_APPS})."
                    )
                data = client.get_apps()
                existing = {
                    str(app.get("uuid") or "").upper(): app
                    for app in (data.get("apps") or [])
                    if isinstance(app, dict) and app.get("uuid")
                }
                current_app = str(data.get("current_app") or "").upper()
                desired: dict[str, CatalogGame] = {
                    app_uuid_for_game(game.id): game for game in games
                }

                for app_uuid, game in desired.items():
                    payload = _app_payload(game)
                    before = existing.get(app_uuid)
                    if before is None:
                        client.save_app(payload)
                        summary["added"].append(game.id)
                    elif _needs_update(before, payload):
                        merged = dict(before)
                        merged.update(payload)
                        client.save_app(merged)
                        summary["updated"].append(game.id)
                    meta = {"game_id": game.id, "title": game.title}
                    if self._state["managed"].get(app_uuid) != meta:
                        self._state["managed"][app_uuid] = meta
                        changed = True
                    if app_uuid in self._state["pending_delete"]:
                        self._state["pending_delete"].remove(app_uuid)
                        changed = True

                tracked = set(self._state["managed"].keys())
                tracked.update(self._state["pending_delete"])
                for app_uuid in sorted(tracked - set(desired)):
                    meta = self._state["managed"].get(app_uuid) or {}
                    if app_uuid not in existing:
                        # Already gone (manual delete or previous partial run).
                        if self._state["managed"].pop(app_uuid, None) is not None:
                            changed = True
                        if app_uuid in self._state["pending_delete"]:
                            self._state["pending_delete"].remove(app_uuid)
                            changed = True
                        continue
                    if current_app and app_uuid == current_app:
                        # Never yank the entry under an active stream. Retry on
                        # the next reconcile once Apollo reports it idle.
                        summary["deferred"].append(meta.get("game_id", app_uuid))
                        if app_uuid not in self._state["pending_delete"]:
                            self._state["pending_delete"].append(app_uuid)
                            changed = True
                        continue
                    client.delete_app(app_uuid)
                    self._state["managed"].pop(app_uuid, None)
                    if app_uuid in self._state["pending_delete"]:
                        self._state["pending_delete"].remove(app_uuid)
                    summary["deleted"].append(meta.get("game_id", app_uuid))
                    changed = True

                if changed:
                    self._save_state()
                self.last_error = None
                self.last_sync = time.time()
                if summary["deferred"]:
                    log.info(
                        "Apollo sync deferred %d delete(s) for a running app",
                        len(summary["deferred"]),
                    )
            except (ApolloError, OSError, ValueError) as exc:
                if changed:
                    try:
                        self._save_state()
                    except OSError:
                        pass
                self.last_error = str(exc)
                summary["status"] = "error"
                summary["error"] = str(exc)
                log.warning("Apollo sync failed: %s", exc)
            self._last_summary = summary
            return summary

    def sync_if_due(
        self, games: Iterable[CatalogGame], force: bool = False,
        min_interval: float = _SYNC_COOLDOWN_SECONDS,
    ) -> Optional[dict]:
        """Reconcile, but skip rapid-fire retries unless forced.

        Keeps catalog requests fast when Apollo is down (the admin API would
        otherwise time out on every poll) while still retrying periodically.
        """
        with self._lock:
            if (
                not force
                and self._last_summary is not None
                and self._last_summary.get("status") == "error"
                and (time.monotonic() - self._last_attempt) < min_interval
            ):
                return self._last_summary
        return self.reconcile(games)

    # ----- launch / pairing -----

    def _stop_audio_isolation(self) -> None:
        isolator, self._audio_isolator = self._audio_isolator, None
        if isolator is None:
            return
        try:
            isolator.stop()
        except Exception:
            log.exception("Could not stop host audio isolation")

    def _start_audio_isolation(self, game: CatalogGame) -> None:
        self._stop_audio_isolation()
        if self._audio_isolator_factory is None:
            return
        try:
            isolator = self._audio_isolator_factory(game)
            if isolator is None:
                return
            isolator.start()
            self._audio_isolator = isolator
            log.info("Host audio isolation requested for %s", game.executable)
        except Exception:
            log.exception("Could not start host audio isolation for %s", game.id)

    def audio_isolation_status(self) -> Optional[dict]:
        with self._lock:
            isolator = self._audio_isolator
            describe = getattr(isolator, "describe", None) if isolator is not None else None
            return describe() if callable(describe) else None

    def shutdown(self) -> None:
        with self._lock:
            self._stop_audio_isolation()

    def prepare_stream(self, game: CatalogGame, request_host: str = "") -> StreamTarget:
        """Ensure one game is in Apollo and return where VoidLink connects."""
        with self._lock:
            client = self._make_client()
            if client is None:
                raise ApolloError("Apollo integration is disabled in the bridge config.")
            payload = _app_payload(game)
            data = client.get_apps()
            existing = {
                str(app.get("uuid") or "").upper(): app
                for app in (data.get("apps") or [])
                if isinstance(app, dict) and app.get("uuid")
            }
            before = existing.get(payload["uuid"])
            if before is None:
                client.save_app(payload)
            elif _needs_update(before, payload):
                merged = dict(before)
                merged.update(payload)
                client.save_app(merged)
            self._state["managed"][payload["uuid"]] = {
                "game_id": game.id,
                "title": game.title,
            }
            if payload["uuid"] in self._state["pending_delete"]:
                self._state["pending_delete"].remove(payload["uuid"])
            self._save_state()
            self._start_audio_isolation(game)
            current_app = str(data.get("current_app") or "").upper()
            host = (self.config.apollo_public_host or "").strip() or request_host
            if not host or host in {"0.0.0.0", "::", "localhost", "127.0.0.1", "::1"}:
                host = urlparse(self.config.apollo_url).hostname or "127.0.0.1"
            target = StreamTarget(
                host=host,
                http_port=int(self.config.apollo_http_port),
                https_port=int(self.config.apollo_https_port),
                app_uuid=payload["uuid"],
                app_name=game.title,
                game_id=game.id,
                title=game.title,
                already_running=bool(current_app and current_app == payload["uuid"]),
            )
            return target

    def approve_pairing(
        self,
        pin: str,
        wait_for_client: bool = True,
        client_timeout: float = 6.0,
        pin_retry_timeout: float = 4.0,
    ) -> dict:
        """Submit VoidLink's generated PIN and grant the new client full perms.

        Pairing runs in two phases from the phone's point of view: this call
        returns as soon as Apollo has accepted the PIN (``wait_for_client``
        false), while the phone's Moonlight pairing handshake is still in
        flight. The phone then calls :meth:`ensure_client_permissions` after
        its handshake completes. With the default ``wait_for_client`` the call
        blocks until the new client appears and grants it in one step.

        Apollo only accepts ``/api/pin`` once the client's ``getservercert``
        request has registered a pairing session, and that request can take a
        moment to reach Apollo after the phone starts it. Retry briefly while
        Apollo answers ``status: false`` instead of failing the launch.
        """
        pin = str(pin).strip()
        if not re.fullmatch(r"\d{4}", pin):
            raise ApolloError("Pairing PIN must be four digits.")
        with self._lock:
            client = self._make_client()
            if client is None:
                raise ApolloError("Apollo integration is disabled in the bridge config.")
            if not wait_for_client:
                known = {
                    str(c.get("uuid") or "")
                    for c in client.list_clients()
                    if c.get("uuid")
                }
                self._state["pairing_known_clients"] = sorted(known)
                self._save_state()
                client.submit_pin(pin, retry_timeout=pin_retry_timeout)
                return {
                    "status": True,
                    "client_permissions_granted": False,
                    "pending": True,
                }
            known = {str(c.get("uuid") or "") for c in client.list_clients()}
            client.submit_pin(pin, retry_timeout=pin_retry_timeout)
            granted = _grant_client_permissions(
                client, client_timeout, new_client_uuids=known
            )
            return {
                "status": True,
                "client_permissions_granted": bool(granted),
                "pending": False,
            }

    def ensure_client_permissions(self, timeout: float = 4.0) -> bool:
        with self._lock:
            client = self._make_client()
            if client is None:
                raise ApolloError("Apollo integration is disabled in the bridge config.")
            baseline = self._state.pop("pairing_known_clients", None)
            try:
                known = (
                    {str(value) for value in baseline if value}
                    if isinstance(baseline, list)
                    else None
                )
                return _grant_client_permissions(
                    client,
                    timeout,
                    new_client_uuids=known,
                )
            finally:
                self._save_state()

    def status(self) -> dict:
        with self._lock:
            return {
                "enabled": bool(self.config.apollo_enabled),
                "configured": self.available(),
                "url": self.config.apollo_url,
                "managed_apps": len(self._state["managed"]),
                "pending_deletes": list(self._state["pending_delete"]),
                "last_error": self.last_error,
                "last_sync": self.last_sync,
            }


def _needs_update(before: dict, desired: dict) -> bool:
    for key, value in desired.items():
        current = before.get(key)
        if isinstance(value, bool):
            if bool(current) != value:
                return True
        elif str(current or "") != str(value or ""):
            return True
    return False


def _client_has_full_permissions(client: dict) -> bool:
    try:
        perm = int(client.get("perm") or 0)
    except (TypeError, ValueError):
        return False
    return bool(perm & APOLLO_PERM_LAUNCH) and (perm & APOLLO_PERM_INPUTS) == APOLLO_PERM_INPUTS


def _is_pocketwin_client(client: dict) -> bool:
    name = str(client.get("name") or "").strip()
    return name == CLIENT_NAME or name.startswith(CLIENT_NAME) or name.startswith("VoidLink")


def _grant_client_permissions(
    client: ApolloClient,
    timeout: float,
    new_client_uuids: Optional[set] = None,
) -> bool:
    """Give paired PocketWin/VoidLink clients launch + input permissions.

    When ``new_client_uuids`` is provided, only clients whose UUID was not in
    that set (the client that just paired) are granted permissions. Otherwise
    every client named like PocketWin/VoidLink is updated. Returns True once a
    target client has full permissions.
    """
    deadline = time.monotonic() + max(0.0, timeout)
    updated = False
    while True:
        clients = client.list_clients()
        if new_client_uuids is not None:
            targets = [
                c for c in clients if str(c.get("uuid") or "") not in new_client_uuids
            ]
        else:
            targets = [c for c in clients if _is_pocketwin_client(c)]
        changed = False
        for entry in targets:
            if _client_has_full_permissions(entry):
                continue
            try:
                perm = int(entry.get("perm") or 0)
            except (TypeError, ValueError):
                perm = 0
            client.update_client(entry, perm | APOLLO_PERM_ALL)
            changed = True
            updated = True
        if targets and not changed:
            return True
        if time.monotonic() >= deadline:
            if updated:
                return True
            if new_client_uuids is not None:
                # The client may have been paired before (same cert), or
                # Apollo named it differently; fall back to known PocketWin
                # clients once before giving up.
                return _grant_client_permissions(client, 0.0)
            return False
        time.sleep(0.2)
