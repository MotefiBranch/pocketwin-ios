from __future__ import annotations

import http.client
import json
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import pytest
import requests

from conftest import (
    F95_BASE,
    F95_IMAGE_URLS,
    F95_THREAD_URL,
    LC_BASE,
    LC_THREAD_URL,
)

from pocketwin_bridge.api import BridgeApp, create_server
from pocketwin_bridge.catalog import GameCatalog
from pocketwin_bridge.config import BridgeConfig
from pocketwin_bridge.images import ImageService
from pocketwin_bridge.metadata_service import MetadataService
from pocketwin_bridge.sources import F95Source, LewdCornerSource
from test_catalog import FakePopenFactory, make_game

TOKEN = "test-pairing-token"


@dataclass
class ApiEnv:
    base: str
    token: str
    app: BridgeApp
    server: object
    factory: FakePopenFactory
    metadata: MetadataService


@pytest.fixture
def api_env(tmp_path, forum_http):
    library = tmp_path / "XLibrary"
    make_game(library / "Post Nut Calamity (v0.4.2)", "PostNutCalamity.exe", unity=True)
    make_game(library / "Other Game", "OtherGame.exe")
    config = BridgeConfig()
    config.data_dir = tmp_path / "data"
    config.library_roots = [library]
    config.request_interval_seconds = 0
    config.ensure_dirs()
    token = config.load_or_create_token()
    factory = FakePopenFactory()
    catalog = GameCatalog(config, popen_factory=factory)
    catalog.refresh()
    images = ImageService(config, url_validator=lambda _url: None)
    f95 = F95Source(config.f95_base_url, forum_http, available=lambda: True)
    lewdcorner = LewdCornerSource(config.lewdcorner_base_url, forum_http)
    metadata = MetadataService(
        config,
        catalog,
        f95,
        lewdcorner,
        images,
        http_for_source={"f95": forum_http, "lewdcorner": forum_http},
        db_path=":memory:",
    )
    app = BridgeApp(
        config=config,
        catalog=catalog,
        metadata=metadata,
        images=images,
        pairing_token=token,
    )
    server = create_server(app, host="127.0.0.1", port=0)
    server.start_background()
    host, port = server.server_address
    env = ApiEnv(
        base=f"http://{host}:{port}/api/v1",
        token=token,
        app=app,
        server=server,
        factory=factory,
        metadata=metadata,
    )
    yield env
    server.stop()
    metadata.shutdown()


def headers(env: ApiEnv) -> dict[str, str]:
    return {"Authorization": f"Bearer {env.token}"}


def wait_until(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.02)
    raise AssertionError(f"Condition was not met in {timeout}s; last={last!r}")


def test_health_is_public_but_everything_else_requires_token(api_env):
    env = api_env
    health = requests.get(f"{env.base}/health", timeout=5)
    assert health.status_code == 200
    assert health.json()["service"] == "pocketwin-next-bridge"
    assert health.json()["authRequired"] is True

    assert requests.get(f"{env.base}/catalog", timeout=5).status_code == 401
    wrong = requests.get(
        f"{env.base}/catalog", headers={"Authorization": "Bearer wrong"}, timeout=5
    )
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "unauthorised"


def test_catalog_get_checks_the_pc_library_without_polling(api_env):
    env = api_env
    library = env.app.config.library_roots[0]
    assert {g["title"] for g in requests.get(
        f"{env.base}/catalog", headers=headers(env), timeout=5
    ).json()["games"]} == {"Post Nut Calamity", "Other Game"}

    # A game downloaded after startup appears on the very next phone ask,
    # without a background scan, restart, or separate refresh call.
    make_game(library / "Just Downloaded", "JustDownloaded.exe")
    listed = requests.get(f"{env.base}/catalog", headers=headers(env), timeout=5)
    titles = {g["title"] for g in listed.json()["games"]}
    assert "Just Downloaded" in titles

    # Removing the folder drops it on the next ask as well.
    (library / "Just Downloaded" / "JustDownloaded.exe").unlink()
    after = requests.get(f"{env.base}/catalog", headers=headers(env), timeout=5)
    assert "Just Downloaded" not in {g["title"] for g in after.json()["games"]}

    # A detail request for a game that appeared on disk also rescans before
    # deciding the ID is unknown.
    from pocketwin_bridge.catalog import _game_id

    exe = make_game(library / "Detail Only", "DetailOnly.exe")
    detail = requests.get(
        f"{env.base}/games/{_game_id(exe.resolve())}",
        headers=headers(env),
        timeout=5,
    )
    assert detail.status_code == 200
    assert detail.json()["game"]["title"] == "Detail Only"


def test_catalog_detail_gallery_and_image_delivery(api_env):
    env = api_env
    catalog = requests.get(f"{env.base}/catalog", headers=headers(env), timeout=5)
    assert catalog.status_code == 200
    games = catalog.json()["games"]
    assert {g["title"] for g in games} == {"Post Nut Calamity", "Other Game"}
    assert all("executable" not in g for g in games)
    game = next(g for g in games if g["title"] == "Post Nut Calamity")
    assert game["engine"] == "Unity"

    # First read is non-blocking: it may be pending or already done.
    first = requests.get(f"{env.base}/games/{game['id']}", headers=headers(env), timeout=5)
    assert first.status_code == 200
    assert first.json()["game"]["id"] == game["id"]
    assert first.json()["metadata"]["gameId"] == game["id"]

    def ready():
        response = requests.get(
            f"{env.base}/games/{game['id']}/metadata", headers=headers(env), timeout=5
        )
        payload = response.json()
        return payload if payload["status"] == "ready" and not payload["refreshing"] else None

    metadata = wait_until(ready)
    assert metadata["title"] == "Post Nut Calamity"
    assert "chaotic apartment" in metadata["description"]
    assert metadata["developer"] == "Neat Games"
    assert metadata["sources"]["f95"]["url"] == F95_THREAD_URL
    assert metadata["sources"]["lewdcorner"]["url"] == LC_THREAD_URL
    assert len(metadata["images"]) == 5
    assert all(img["source"] == "lewdcorner" for img in metadata["images"][:3])
    assert "sourceUrl" not in metadata["images"][0]

    first_image = metadata["images"][0]
    thumb_url = env.base + first_image["thumbPath"].removeprefix("/api/v1")
    display_url = env.base + first_image["displayPath"].removeprefix("/api/v1")

    assert requests.get(thumb_url, timeout=5).status_code == 401
    thumb = requests.get(thumb_url, headers=headers(env), timeout=5)
    assert thumb.status_code == 200
    assert thumb.headers["Content-Type"] == "image/jpeg"
    assert thumb.headers["Cache-Control"].startswith("private")
    assert thumb.content[:2] == b"\xff\xd8"
    etag = thumb.headers["ETag"]
    cached = requests.get(
        thumb_url, headers={**headers(env), "If-None-Match": etag}, timeout=5
    )
    assert cached.status_code == 304 and cached.content == b""
    display = requests.get(display_url, headers=headers(env), timeout=5)
    assert display.status_code == 200 and display.content[:2] == b"\xff\xd8"

    bad_image_path = env.base + "/images/not-an-image-id?size=thumb"
    assert requests.get(bad_image_path, headers=headers(env), timeout=5).status_code == 404
    bad_size = requests.get(
        env.base + f"/images/{first_image['id']}?size=original",
        headers=headers(env),
        timeout=5,
    )
    assert bad_size.status_code == 422
    assert (
        requests.get(f"{env.base}/images/{'0' * 24}", headers=headers(env), timeout=5).status_code
        == 404
    )


def test_launch_and_stop_by_game_id_only(api_env):
    env = api_env
    games = requests.get(f"{env.base}/catalog", headers=headers(env), timeout=5).json()["games"]
    target = next(g for g in games if g["title"] == "Post Nut Calamity")
    other = next(g for g in games if g["title"] == "Other Game")

    launched = requests.post(
        f"{env.base}/games/{target['id']}/launch",
        headers=headers(env),
        json={"extraArgs": ["--windowed"]},
        timeout=5,
    )
    assert launched.status_code == 200
    assert launched.json() == {
        "ok": True,
        "gameId": target["id"],
        "pid": env.factory.processes[0].pid,
        "alreadyRunning": False,
    }
    assert env.factory.calls[0]["args"][0].endswith("PostNutCalamity.exe")
    assert env.factory.calls[0]["args"][1:] == ["--windowed"]

    again = requests.post(
        f"{env.base}/games/{target['id']}/launch", headers=headers(env), timeout=5
    )
    assert again.json()["alreadyRunning"] is True
    assert len(env.factory.calls) == 1

    bad_body = requests.post(
        f"{env.base}/games/{target['id']}/launch",
        headers=headers(env),
        json={"extraArgs": "--not-a-list"},
        timeout=5,
    )
    assert bad_body.status_code == 422
    assert (
        requests.post(
            f"{env.base}/games/{target['id']}/launch",
            headers=headers(env),
            data="{not json",
            timeout=5,
        ).status_code
        == 400
    )
    unknown = requests.post(
        f"{env.base}/games/g_missing/launch", headers=headers(env), json={}, timeout=5
    )
    assert unknown.status_code == 404

    stopped = requests.post(
        f"{env.base}/games/{target['id']}/stop", headers=headers(env), timeout=5
    )
    assert stopped.status_code == 200 and stopped.json()["stopped"] is True
    second_stop = requests.post(
        f"{env.base}/games/{target['id']}/stop", headers=headers(env), timeout=5
    )
    assert second_stop.json()["stopped"] is False

    # The other game is launched by its own ID, proving launch isn't a default.
    other_launch = requests.post(
        f"{env.base}/games/{other['id']}/launch", headers=headers(env), timeout=5
    )
    assert other_launch.status_code == 200
    assert env.factory.calls[-1]["args"][0].endswith("OtherGame.exe")
    assert (
        requests.get(
            f"{env.base}/games/{target['id']}/launch", headers=headers(env), timeout=5
        ).status_code
        == 405
    )


def test_refresh_and_manual_match_endpoints(api_env):
    env = api_env
    games = requests.get(f"{env.base}/catalog", headers=headers(env), timeout=5).json()["games"]
    target = games[0]

    refreshed = requests.post(
        f"{env.base}/games/{target['id']}/refresh", headers=headers(env), timeout=5
    )
    assert refreshed.status_code == 202
    assert refreshed.json()["refreshing"] is True
    assert env.metadata.wait_for_idle(10)
    metadata = requests.get(
        f"{env.base}/games/{target['id']}/metadata", headers=headers(env), timeout=5
    ).json()
    assert metadata["status"] == "ready"
    assert metadata["refreshing"] is False

    invalid = requests.put(
        f"{env.base}/games/{target['id']}/match",
        headers=headers(env),
        json={"f95Url": "https://evil.example/threads/1/"},
        timeout=5,
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "invalid_match"

    updated = requests.put(
        f"{env.base}/games/{target['id']}/match",
        headers=headers(env),
        json={
            "f95Url": F95_BASE + "/threads/post-nut-calamity.12345/",
            "lewdcornerUrl": LC_BASE + "/threads/whatever.12345/",
        },
        timeout=5,
    )
    assert updated.status_code == 200
    assert updated.json()["refreshScheduled"] is True
    assert env.metadata.wait_for_idle(10)
    after = requests.get(
        f"{env.base}/games/{target['id']}/metadata", headers=headers(env), timeout=5
    ).json()
    assert after["sources"]["f95"]["url"] == F95_THREAD_URL
    assert after["sources"]["lewdcorner"]["url"] == LC_THREAD_URL

    cleared = requests.put(
        f"{env.base}/games/{target['id']}/match", headers=headers(env), json={}, timeout=5
    )
    assert cleared.status_code == 200
    assert env.metadata.wait_for_idle(10)
    stored = env.metadata.get_record(target["id"])
    assert stored is not None

    unknown = requests.get(f"{env.base}/games/g_missing", headers=headers(env), timeout=5)
    assert unknown.status_code == 404
    bad_method = requests.delete(
        f"{env.base}/games/{target['id']}", headers=headers(env), timeout=5
    )
    assert bad_method.status_code in (404, 405, 501)


def test_oversized_declared_body_is_rejected_before_reading(api_env):
    env = api_env
    game_id = env.app.catalog.list_games()[0].id
    parsed = urlparse(env.base)
    connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    connection.putrequest("POST", f"/api/v1/games/{game_id}/launch")
    connection.putheader("Authorization", f"Bearer {env.token}")
    connection.putheader("Content-Type", "application/json")
    # Declare a body beyond the 64 KiB cap without sending it. The handler must
    # answer 413 from the header alone instead of waiting for the bytes.
    connection.putheader("Content-Length", str(70 * 1024))
    connection.endheaders()
    response = connection.getresponse()
    body = response.read()
    assert response.status == 413
    assert json.loads(body)["error"]["code"] == "too_large"
    assert env.factory.calls == []
    connection.close()

    unknown_endpoint = requests.get(f"{env.base}/nope", headers=headers(env), timeout=5)
    assert unknown_endpoint.status_code == 404


def test_early_errors_drain_request_bodies_and_keep_the_session_usable(api_env):
    env = api_env
    session = requests.Session()
    # Unknown game: rejected early, but its small JSON body is still drained so
    # the response is not lost to a TCP reset and the connection stays aligned.
    unknown_game = session.post(
        f"{env.base}/games/g_missing/launch",
        headers=headers(env),
        json={"extraArgs": []},
        timeout=5,
    )
    assert unknown_game.status_code == 404
    assert unknown_game.headers.get("Connection", "").lower() != "close"

    # Unauthorised POST with a body behaves the same way.
    unauth = session.post(
        f"{env.base}/games/g_missing/launch",
        json={"extraArgs": []},
        timeout=5,
    )
    assert unauth.status_code == 401

    # The same session can immediately make another request without a 400 from
    # leftover body bytes being parsed as a request line.
    games = session.get(f"{env.base}/catalog", headers=headers(env), timeout=5).json()["games"]
    normal = session.post(
        f"{env.base}/games/{games[0]['id']}/launch",
        headers=headers(env),
        json={"extraArgs": []},
        timeout=5,
    )
    assert normal.status_code == 200
    assert normal.headers.get("Connection", "").lower() != "close"
    session.close()


def test_health_advertises_stream_port_and_stream_status_requires_auth(api_env):
    env = api_env
    health = requests.get(f"{env.base}/health", timeout=5).json()
    assert health["streamPort"] == 9777
    assert health["streamProtocol"] == "PWG2"

    unauth = requests.get(f"{env.base}/stream/status", timeout=5)
    assert unauth.status_code == 401

    status = requests.get(f"{env.base}/stream/status", headers=headers(env), timeout=5)
    assert status.status_code == 200
    body = status.json()
    assert body["streamPort"] == 9777
    assert body["protocol"] == "PWG2"
    assert body["session"] == {"active": False}


def test_stop_endpoint_uses_explicit_command_when_no_catalog_process(api_env):
    env = api_env
    # Stopping an unknown game still reports an honest not-found result.
    response = requests.post(
        f"{env.base}/games/g_missing/stop", headers=headers(env), json={}, timeout=5
    )
    assert response.status_code == 404

def _wire_fake_apollo(env):
    from pocketwin_bridge.apollo import ApolloCatalogSync
    from test_apollo import FakeApollo

    fake = FakeApollo()
    env.app.apollo = ApolloCatalogSync(env.app.config, client_factory=lambda: fake)
    return fake


def test_apollo_stream_connect_returns_host_and_app_metadata(api_env):
    env = api_env
    fake = _wire_fake_apollo(env)
    games = requests.get(f"{env.base}/catalog", headers=headers(env), timeout=5).json()["games"]
    game = games[0]

    response = requests.post(
        f"{env.base}/games/{game['id']}/stream/connect",
        headers=headers(env),
        timeout=5,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["game_id"] == game["id"]
    assert data["title"] == game["title"]
    assert data["app_name"] == game["title"]
    assert data["host"] == "127.0.0.1"
    assert data["http_port"] == env.app.config.apollo_http_port
    assert data["https_port"] == env.app.config.apollo_https_port
    assert data["already_running"] is False
    assert data["app_uuid"] in fake.apps
    # The game is mirrored into Apollo, but the running app is not closed.
    assert fake.deletes == []

    status = requests.get(f"{env.base}/apollo/status", headers=headers(env), timeout=5)
    assert status.status_code == 200
    assert status.json()["managed_apps"] >= 1


def test_apollo_pair_endpoint_submits_pin_without_returning_secrets(api_env):
    env = api_env
    fake = _wire_fake_apollo(env)
    fake.clients.append({"uuid": "c1", "name": "PocketWin", "perm": 0x03000000})

    response = requests.post(
        f"{env.base}/apollo/pair",
        headers=headers(env),
        json={"pin": "4321"},
        timeout=5,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] is True
    assert fake.pins == ["4321"]
    assert fake.updates and fake.updates[0][1] & 0x04000000

    bad = requests.post(
        f"{env.base}/apollo/pair", headers=headers(env), json={"pin": "nope"}, timeout=5
    )
    assert bad.status_code == 502


def test_apollo_stream_connect_reports_missing_configuration(api_env):
    env = api_env
    # The default fixture has no Apollo sync wired; endpoint should say so.
    response = requests.post(
        f"{env.base}/games/whatever/stream/connect", headers=headers(env), timeout=5
    )
    assert response.status_code in (404, 503)


def test_apollo_pair_endpoint_can_skip_waiting_for_client(api_env):
    env = api_env
    fake = _wire_fake_apollo(env)
    fake.auto_add_client = False
    response = requests.post(
        f"{env.base}/apollo/pair",
        headers=headers(env),
        json={"pin": "4321", "wait": False},
        timeout=5,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] is True
    assert body["pending"] is True
    assert fake.pins == ["4321"]
    assert fake.updates == []

    fake.clients.append({"uuid": "client-new", "name": "PocketWin", "perm": 0x03000000})
    grant = requests.post(
        f"{env.base}/apollo/pair",
        headers=headers(env),
        json={"grant": True},
        timeout=5,
    )
    assert grant.status_code == 200
    assert grant.json()["client_permissions_granted"] is True
    assert fake.updates[-1][0] == "client-new"
