from __future__ import annotations

import json
from dataclasses import dataclass, field

import pytest
import requests

from pocketwin_bridge.apollo import (
    APOLLO_PERM_ALL,
    APOLLO_PERM_INPUTS,
    APOLLO_PERM_LAUNCH,
    ApolloCatalogSync,
    ApolloClient,
    ApolloError,
    StreamTarget,
    app_uuid_for_game,
)
from pocketwin_bridge.config import BridgeConfig


@dataclass
class FakeApollo:
    apps: dict = field(default_factory=dict)
    current_app: str = ""
    clients: list = field(default_factory=list)
    pins: list = field(default_factory=list)
    deletes: list = field(default_factory=list)
    saves: list = field(default_factory=list)
    updates: list = field(default_factory=list)
    fail_get: str = ""
    fail_delete: str = ""
    auto_add_client: bool = True

    def __post_init__(self) -> None:
        self.apps.setdefault(
            "MANUAL-UUID",
            {"uuid": "MANUAL-UUID", "name": "Desktop", "cmd": "desktop.exe"},
        )

    def get_apps(self):
        if self.fail_get:
            raise ApolloError(self.fail_get)
        return {"apps": [dict(a) for a in self.apps.values()], "current_app": self.current_app}

    def save_app(self, app):
        self.saves.append(dict(app))
        self.apps[app["uuid"]] = dict(app)

    def delete_app(self, app_uuid):
        if self.fail_delete:
            raise ApolloError(self.fail_delete)
        self.deletes.append(app_uuid)
        self.apps.pop(app_uuid, None)

    def list_clients(self):
        return [dict(c) for c in self.clients]

    def update_client(self, client, perm):
        self.updates.append((client["uuid"], perm))
        for existing in self.clients:
            if existing["uuid"] == client["uuid"]:
                existing["perm"] = perm

    def submit_pin(self, pin, retry_timeout=3.0):
        self.pins.append(pin)
        if self.auto_add_client:
            self.clients.append(
                {
                    "uuid": "client-new",
                    "name": "PocketWin",
                    "perm": 0x03000000,
                    "display_mode": "",
                    "enable_legacy_ordering": True,
                    "allow_client_commands": False,
                    "always_use_virtual_display": False,
                }
            )
        return True


def make_config(tmp_path):
    config = BridgeConfig()
    config.data_dir = tmp_path / "data"
    config.apollo_url = "https://127.0.0.1:47990"
    return config


def make_game(tmp_path, game_id, title="Game", exe="game.exe", folder="Folder"):
    from pocketwin_bridge.catalog import CatalogGame

    return CatalogGame(
        id=game_id,
        title=title,
        folder_name=folder,
        executable=tmp_path / folder / exe,
        engine="unity",
    )


def make_sync(tmp_path, fake, audio_isolator_factory=None):
    config = make_config(tmp_path)
    return (
        ApolloCatalogSync(
            config,
            client_factory=lambda: fake,
            audio_isolator_factory=audio_isolator_factory,
        ),
        config,
    )


def test_sync_adds_updates_and_deletes_only_managed_apps(tmp_path):
    fake = FakeApollo()
    sync, config = make_sync(tmp_path, fake)
    game_a = make_game(tmp_path, "game-a", "Alpha", folder="Alpha")
    game_b = make_game(tmp_path, "game-b", "Beta", folder="Beta")

    first = sync.reconcile([game_a, game_b])
    assert first["status"] == "ok"
    assert sorted(first["added"]) == ["game-a", "game-b"]
    assert first["deleted"] == []
    assert "MANUAL-UUID" in fake.apps
    assert app_uuid_for_game("game-a") in fake.apps
    assert fake.apps[app_uuid_for_game("game-a")]["name"] == "Alpha"
    assert fake.apps[app_uuid_for_game("game-a")]["virtual-display"] is True
    assert fake.apps[app_uuid_for_game("game-a")]["terminate-on-pause"] is True

    # Entries synced before the virtual-display/terminate-on-pause flags
    # existed get upgraded on the next sync.
    fake.apps[app_uuid_for_game("game-a")].pop("virtual-display", None)
    fake.apps[app_uuid_for_game("game-a")].pop("terminate-on-pause", None)
    upgraded = sync.reconcile([game_a, game_b])
    assert upgraded["updated"] == ["game-a"]
    assert fake.apps[app_uuid_for_game("game-a")]["virtual-display"] is True
    assert fake.apps[app_uuid_for_game("game-a")]["terminate-on-pause"] is True

    # Rename/move game-b by using a different title and folder.
    renamed = make_game(tmp_path, "game-b", "Beta Remastered", folder="BetaMoved")
    second = sync.reconcile([game_a, renamed])
    assert second["updated"] == ["game-b"]
    assert fake.apps[app_uuid_for_game("game-b")]["name"] == "Beta Remastered"
    assert fake.apps[app_uuid_for_game("game-b")]["working-dir"].endswith("BetaMoved")

    # Removing game-b from the PocketWin catalog deletes its Apollo entry.
    third = sync.reconcile([game_a])
    assert third["deleted"] == ["game-b"]
    assert app_uuid_for_game("game-b") not in fake.apps
    assert fake.deletes == [app_uuid_for_game("game-b")]
    # Unmanaged apps are never touched.
    assert "MANUAL-UUID" in fake.apps

    # The ledger persists across a bridge restart.
    reloaded = ApolloCatalogSync(config, client_factory=lambda: fake)
    assert app_uuid_for_game("game-a") in reloaded._state["managed"]
    fourth = reloaded.reconcile([])
    assert fourth["deleted"] == ["game-a"]
    assert "MANUAL-UUID" in fake.apps
    assert list(fake.apps) == ["MANUAL-UUID"]


def test_sync_defers_delete_of_running_app_and_retries_later(tmp_path):
    fake = FakeApollo()
    sync, config = make_sync(tmp_path, fake)
    game_a = make_game(tmp_path, "game-a", folder="Alpha")
    game_b = make_game(tmp_path, "game-b", folder="Beta")
    sync.reconcile([game_a, game_b])

    fake.current_app = app_uuid_for_game("game-b")
    result = sync.reconcile([game_a])
    assert result["deferred"] == ["game-b"]
    assert result["deleted"] == []
    assert app_uuid_for_game("game-b") in fake.apps
    assert config.apollo_sync_path.exists()
    state = json.loads(config.apollo_sync_path.read_text(encoding="utf-8"))
    assert state["pending_delete"] == [app_uuid_for_game("game-b")]

    # A new sync instance still remembers the pending delete.
    fake.current_app = ""
    restarted = ApolloCatalogSync(config, client_factory=lambda: fake)
    retry = restarted.reconcile([game_a])
    assert retry["deleted"] == ["game-b"]
    assert app_uuid_for_game("game-b") not in fake.apps
    state = json.loads(config.apollo_sync_path.read_text(encoding="utf-8"))
    assert state["pending_delete"] == []


def test_failed_delete_is_retried_and_never_raises(tmp_path):
    fake = FakeApollo()
    sync, config = make_sync(tmp_path, fake)
    game_a = make_game(tmp_path, "game-a", folder="Alpha")
    game_b = make_game(tmp_path, "game-b", folder="Beta")
    sync.reconcile([game_a, game_b])

    # Apollo starts failing right when the catalog removal is processed.
    fake.fail_delete = "Apollo unavailable"
    failed = sync.reconcile([game_a])
    assert failed["status"] == "error"
    assert "Apollo unavailable" in failed["error"]
    assert app_uuid_for_game("game-b") in fake.apps
    # The managed entry is still tracked so a restart retries the delete.
    reloaded = ApolloCatalogSync(config, client_factory=lambda: fake)
    assert app_uuid_for_game("game-b") in reloaded._state["managed"]

    # On the next successful reconcile the queued delete goes through.
    fake.fail_delete = ""
    retry = reloaded.reconcile([game_a])
    assert retry["deleted"] == ["game-b"]
    assert app_uuid_for_game("game-b") not in fake.apps
    assert "MANUAL-UUID" in fake.apps


def test_sync_reports_apollo_down_without_crashing(tmp_path):
    fake = FakeApollo()
    sync, _ = make_sync(tmp_path, fake)
    game = make_game(tmp_path, "game-a", folder="Alpha")
    fake.fail_get = "connection refused"
    result = sync.reconcile([game])
    assert result["status"] == "error"
    assert "connection refused" in result["error"]
    assert sync.last_error == "connection refused"

    fake.fail_get = ""
    ok = sync.reconcile([game])
    assert ok["status"] == "ok"
    assert ok["added"] == ["game-a"]


def test_sync_if_due_throttles_only_while_apollo_is_failing(tmp_path):
    fake = FakeApollo()
    sync, _ = make_sync(tmp_path, fake)
    game = make_game(tmp_path, "game-a", folder="Alpha")

    # Healthy syncs always run, so new games appear on the next poll.
    first = sync.sync_if_due([game])
    assert first["added"] == ["game-a"]
    second_game = make_game(tmp_path, "game-b", folder="Beta")
    second = sync.sync_if_due([game, second_game])
    assert second["added"] == ["game-b"]

    # Failing syncs are coalesced for a short cooldown to keep polling fast.
    fake.fail_get = "Apollo is down"
    first_error = sync.sync_if_due([game, second_game])
    assert first_error["status"] == "error"
    calls_before = len(fake.saves)
    cached = sync.sync_if_due([game, second_game])
    assert cached is first_error
    assert len(fake.saves) == calls_before
    fake.fail_get = ""
    forced = sync.sync_if_due([game, second_game], force=True)
    assert forced["status"] == "ok"


def test_prepare_stream_registers_game_and_returns_client_target(tmp_path):
    fake = FakeApollo()
    sync, config = make_sync(tmp_path, fake)
    config.apollo_http_port = 47989
    config.apollo_https_port = 47984
    game = make_game(tmp_path, "game-a", "Alpha", exe="My Game.exe", folder="Alpha")

    target = sync.prepare_stream(game, request_host="192.168.1.50")
    assert isinstance(target, StreamTarget)
    assert target.host == "192.168.1.50"
    assert target.http_port == 47989
    assert target.https_port == 47984
    assert target.app_uuid == app_uuid_for_game("game-a")
    assert target.app_name == "Alpha"
    assert target.already_running is False
    saved = fake.apps[target.app_uuid]
    assert saved["cmd"].startswith('"') and saved["cmd"].endswith('"')
    public = target.to_public()
    assert public["game_id"] == "game-a"
    assert public["already_running"] is False

    fake.current_app = target.app_uuid
    again = sync.prepare_stream(game, request_host="192.168.1.50")
    assert again.already_running is True

    # Launching never closes/apollo-stops anything.
    assert fake.deletes == []


def test_prepare_stream_switches_host_audio_isolation_to_the_launched_game(tmp_path):
    fake = FakeApollo()
    started = []

    class FakeIsolator:
        def __init__(self, game):
            self.game = game
            self.started = False
            self.stopped = False

        def start(self):
            self.started = True
            started.append(self)

        def stop(self):
            self.stopped = True

        def describe(self):
            return {"game": self.game.id, "started": self.started, "stopped": self.stopped}

    def factory(game):
        return FakeIsolator(game)

    sync, _ = make_sync(tmp_path, fake, audio_isolator_factory=factory)
    first = make_game(tmp_path, "game-a", "Alpha", exe="Alpha.exe", folder="Alpha")
    second = make_game(tmp_path, "game-b", "Beta", exe="Beta.exe", folder="Beta")

    sync.prepare_stream(first)
    assert len(started) == 1 and started[0].started is True
    assert sync.audio_isolation_status()["game"] == "game-a"

    sync.prepare_stream(second)
    assert started[0].stopped is True
    assert started[1].started is True and started[1].game.id == "game-b"

    sync.shutdown()
    assert started[1].stopped is True


def test_approve_pairing_submits_pin_and_grants_launch_and_input_permissions(tmp_path):
    fake = FakeApollo()
    sync, _ = make_sync(tmp_path, fake)
    # An existing unrelated client stays untouched; the newly paired client
    # (added by Apollo after the PIN is accepted) gets launch + input rights.
    fake.clients.append({"uuid": "client-existing", "name": "Other", "perm": 0})

    result = sync.approve_pairing("1234", client_timeout=0.3)
    assert result["status"] is True
    assert result["pending"] is False
    assert result["client_permissions_granted"] is True
    assert fake.pins == ["1234"]
    assert fake.updates
    client_uuid, perm = fake.updates[-1]
    assert client_uuid == "client-new"
    assert perm & APOLLO_PERM_LAUNCH
    assert (perm & APOLLO_PERM_INPUTS) == APOLLO_PERM_INPUTS
    assert perm == 0x03000000 | APOLLO_PERM_ALL
    assert fake.clients[0]["perm"] == 0

    with pytest.raises(ApolloError):
        sync.approve_pairing("12")
    with pytest.raises(ApolloError):
        sync.approve_pairing("abcd")


def test_approve_pairing_can_return_before_client_is_registered(tmp_path):
    fake = FakeApollo()
    sync, _ = make_sync(tmp_path, fake)
    fake.auto_add_client = False

    # Phase 1: submit the PIN immediately so Apollo can accept the phone's
    # blocking pair request; do not wait for the client entry yet.
    result = sync.approve_pairing("1234", wait_for_client=False)
    assert result["status"] is True
    assert result["pending"] is True
    assert result["client_permissions_granted"] is False
    assert fake.pins == ["1234"]
    assert fake.updates == []

    # Phase 2: the phone's pairing handshake completed and Apollo now lists
    # the new client; grant it permissions.
    fake.clients.append({"uuid": "client-new", "name": "PocketWin", "perm": 0x03000000})
    assert sync.ensure_client_permissions(timeout=0.1) is True
    assert fake.updates == [("client-new", 0x03000000 | APOLLO_PERM_ALL)]


def test_approve_pairing_falls_back_to_named_client_when_uuid_was_known(tmp_path):
    fake = FakeApollo()
    sync, _ = make_sync(tmp_path, fake)
    fake.auto_add_client = False
    # Same client UUID as before pairing (re-pairing the same certificate).
    fake.clients.append({"uuid": "client-1", "name": "PocketWin", "perm": 0x03000000})
    result = sync.approve_pairing("4321", client_timeout=0.05)
    # The fallback pass grants the known PocketWin client.
    assert result["status"] is True
    assert result["client_permissions_granted"] is True
    assert any(uuid == "client-1" for uuid, _ in fake.updates)


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text="", cookies=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")
        self.cookies = cookies or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.verify = True

    def post(self, url, json=None, timeout=None, verify=None):
        self.calls.append(("POST", url, json))
        return self.responses.pop(0)

    def request(self, method, url, json=None, timeout=None, verify=None):
        self.calls.append((method, url, json))
        return self.responses.pop(0)

    def close(self):
        pass


def test_apollo_client_logs_in_posts_pin_and_deletes():
    session = _FakeSession(
        [
            _FakeResponse(200, {"status": True}),  # login
            _FakeResponse(200, {"status": True}),  # pin
            _FakeResponse(200, {"status": True}),  # delete
        ]
    )
    client = ApolloClient(
        "https://127.0.0.1:47990/", "admin", "secret", session_factory=lambda: session
    )
    client.submit_pin("4321")
    client.delete_app("APP-UUID")
    assert session.calls[0] == (
        "POST",
        "https://127.0.0.1:47990/api/login",
        {"username": "admin", "password": "secret"},
    )
    assert session.calls[1][1] == "https://127.0.0.1:47990/api/pin"
    assert session.calls[1][2]["pin"] == "4321"
    assert session.calls[2][1] == "https://127.0.0.1:47990/api/apps/delete"
    assert session.calls[2][2] == {"uuid": "APP-UUID"}


def test_apollo_client_retries_pin_until_pairing_session_exists(monkeypatch):
    monkeypatch.setattr("pocketwin_bridge.apollo.time.sleep", lambda _seconds: None)
    session = _FakeSession(
        [
            _FakeResponse(200, {"status": True}),   # login
            _FakeResponse(200, {"status": False}),  # pair request not registered yet
            _FakeResponse(200, {"status": False}),
            _FakeResponse(200, {"status": True}),   # pairing session exists
        ]
    )
    client = ApolloClient(
        "https://127.0.0.1:47990", "admin", "secret", session_factory=lambda: session
    )
    client.submit_pin("4321", retry_timeout=1.0)
    pin_calls = [c for c in session.calls if c[1].endswith("/api/pin")]
    assert len(pin_calls) == 3
    assert all(c[2]["pin"] == "4321" for c in pin_calls)


def test_apollo_client_gives_up_when_pin_is_never_accepted():
    session = _FakeSession(
        [
            _FakeResponse(200, {"status": True}),
            _FakeResponse(200, {"status": False}),
        ]
    )
    client = ApolloClient(
        "https://127.0.0.1:47990", "admin", "secret", session_factory=lambda: session
    )
    with pytest.raises(ApolloError) as exc:
        client.submit_pin("4321", retry_timeout=0.0)
    assert "did not accept" in str(exc.value).lower()


def test_apollo_client_rejects_bad_login():
    session = _FakeSession([_FakeResponse(401, {"status": False})])
    client = ApolloClient(
        "https://127.0.0.1:47990", "admin", "wrong", session_factory=lambda: session
    )
    with pytest.raises(ApolloError) as exc:
        client.get_apps()
    assert "rejected" in str(exc.value).lower()


def test_apollo_client_accepts_empty_login_body_with_session_cookie():
    session = _FakeSession(
        [
            _FakeResponse(200, None, "", cookies={"auth": "cookie"}),
            _FakeResponse(200, {"apps": []}),
        ]
    )
    client = ApolloClient(
        "https://127.0.0.1:47990", "apollo", "apollo", session_factory=lambda: session
    )
    assert client.get_apps() == {"apps": []}
    assert session.calls[0][1].endswith("/api/login")
    assert session.calls[1][1].endswith("/api/apps")


def test_apollo_client_rejects_empty_login_body_without_cookie():
    session = _FakeSession([_FakeResponse(200, None, "")])
    client = ApolloClient(
        "https://127.0.0.1:47990", "apollo", "apollo", session_factory=lambda: session
    )
    with pytest.raises(ApolloError) as exc:
        client.get_apps()
    assert "invalid login response" in str(exc.value).lower()


def test_credentials_vault_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("POCKETWIN_INSECURE_PLAIN", "1")
    config = make_config(tmp_path)
    sync = ApolloCatalogSync(config)
    assert sync.credentials() is None
    assert sync.available() is False
    sync.save_credentials("  admin  ", "s3cret-password")
    assert sync.credentials() == ("admin", "s3cret-password")
    assert sync.available() is True
    # The password is never stored in plaintext on disk when DPAPI is present.
    raw = config.apollo_credentials_path.read_bytes()
    if not raw.startswith(b"PLAIN1"):
        assert b"admin" not in raw
        assert b"s3cret-password" not in raw
    reloaded = ApolloCatalogSync(config)
    assert reloaded.credentials() == ("admin", "s3cret-password")
    assert reloaded.available() is True
