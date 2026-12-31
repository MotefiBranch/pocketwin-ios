"""Command line entry point for the PocketWin Next bridge."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import socket
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import SERVICE_NAME, __version__
from .api import BridgeApp, create_server
from .apollo import ApolloCatalogSync, ApolloClient, ApolloError
from .audio import create_audio_factory, create_host_audio_isolator
from .catalog import GameCatalog
from .config import BridgeConfig, load_config
from .f95_session import (
    LEWDCORNER_ALLOWED_COOKIE_DOMAINS,
    F95LoginError,
    ForumSessionManager,
)
from .http_client import RateLimitedSession
from .images import ImageService
from .metadata_service import MetadataService
from .secret_vault import SecretVault
from .session import SessionManager
from .sources import F95Source, LewdCornerSource
from .stream_server import create_stream_server
from .windows_backend import create_backend

log = logging.getLogger("pocketwin")


@dataclass
class Stack:
    config: BridgeConfig
    catalog: GameCatalog
    metadata: MetadataService
    images: ImageService
    f95_session: ForumSessionManager
    lewdcorner_session: ForumSessionManager
    f95: F95Source
    lewdcorner: LewdCornerSource
    sessions: SessionManager
    token: str


def _new_http(config: BridgeConfig) -> RateLimitedSession:
    return RateLimitedSession(
        minimum_interval=config.request_interval_seconds,
        timeout=config.http_timeout_seconds,
        max_bytes=config.image_max_bytes,
    )


def build_stack(config: BridgeConfig, token: Optional[str] = None) -> Stack:
    config.ensure_dirs()
    pairing_token = token or config.load_or_create_token()
    f95_http = _new_http(config)
    lc_http = _new_http(config)
    session = ForumSessionManager(
        f95_http,
        config.f95_base_url,
        SecretVault(config.f95_session_path),
        domains=("f95zone.to",),
        required_cookie="xf_user",
        label="F95",
    )
    loaded = False
    try:
        loaded = session.load()
    except Exception:
        loaded = False

    # LewdCorner needs no account, but Cloudflare can still ask this machine to
    # prove it is a browser. Imported browser cookies (if any) are loaded here;
    # when absent we still try the request and surface a challenge honestly.
    lc_session = ForumSessionManager(
        lc_http,
        config.lewdcorner_base_url,
        SecretVault(config.lewdcorner_session_path),
        domains=LEWDCORNER_ALLOWED_COOKIE_DOMAINS,
        required_cookie=None,
        label="LewdCorner",
    )
    try:
        lc_session.load()
    except Exception:
        pass

    # Optional unattended login for a PC that is started by a scheduled task.
    # Passwords are never logged or written to disk.
    env_user = os.environ.get("POCKETWIN_F95_USERNAME") or os.environ.get("F95_USERNAME")
    env_pass = os.environ.get("POCKETWIN_F95_PASSWORD") or os.environ.get("F95_PASSWORD")
    if env_user and env_pass and not session.has_session():
        try:
            session.login(env_user, env_pass)
            log.info("Signed in to F95 using environment credentials.")
        except F95LoginError as exc:
            log.warning("Automatic F95 sign-in failed: %s", exc)
    elif not loaded and not env_user:
        log.info(
            "No saved F95 session. LewdCorner is tried as the account-free fallback; "
            "run `login-f95` or `import-cookies <file> --source f95` to add F95 descriptions and tags."
        )

    f95_source = F95Source(
        config.f95_base_url,
        f95_http,
        max_images=24,
        available=session.has_session,
        unavailable_message=(
            "Sign in to F95 on the PC (`login-f95`) or import browser cookies with "
            "`import-cookies`. LewdCorner is used as the fallback."
        ),
    )
    lc_source = LewdCornerSource(config.lewdcorner_base_url, lc_http, max_images=24)

    images = ImageService(config)
    catalog = GameCatalog(config)
    catalog.refresh()
    metadata = MetadataService(
        config,
        catalog,
        f95_source,
        lc_source,
        images,
        http_for_source={"f95": f95_http, "lewdcorner": lc_http},
    )
    return Stack(
        config=config,
        catalog=catalog,
        metadata=metadata,
        images=images,
        f95_session=session,
        lewdcorner_session=lc_session,
        f95=f95_source,
        lewdcorner=lc_source,
        sessions=SessionManager(
            catalog=catalog,
            backend_factory=lambda: create_backend(hide_on_pc=config.hide_game_on_pc),
            audio_factory=create_audio_factory(config),
        ),
        token=pairing_token,
    )


def _configure_file_logging(path: Path) -> None:
    """Attach a UTF-8 log file (used when the bridge runs hidden via Task Scheduler)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
    except OSError as exc:
        log.warning("Could not open log file %s: %s", path, exc)
        return
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.addHandler(handler)
    if root.level > logging.INFO:
        root.setLevel(logging.INFO)


def _lan_addresses() -> list[str]:
    addresses: set[str] = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            addresses.add(info[4][0])
    except OSError:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        addresses.add(probe.getsockname()[0])
        probe.close()
    except OSError:
        pass
    return sorted(a for a in addresses if not a.startswith("127."))


def cmd_serve(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.root:
        config.library_roots.extend(Path(r).expanduser() for r in args.root)
    if args.game:
        config.extra_games.extend(Path(g).expanduser() for g in args.game)
    if args.data_dir:
        config.data_dir = Path(args.data_dir).expanduser()
    if args.host:
        config.host = args.host
    if args.api_port is not None:
        config.api_port = args.api_port
    if getattr(args, "log_file", None):
        _configure_file_logging(Path(args.log_file).expanduser())

    stack = build_stack(config)
    apollo = ApolloCatalogSync(
        config,
        audio_isolator_factory=lambda game: create_host_audio_isolator(config, game),
    )
    if apollo.available():
        # Do not hold up bridge startup on Apollo: reconcile in the background
        # and let the sync endpoint / first launch retry if Apollo is busy.
        def _startup_apollo_sync() -> None:
            try:
                apollo.reconcile(stack.catalog.list_games())
            except Exception:
                log.exception("Startup Apollo catalog sync failed; will retry on the next sync.")

        threading.Thread(
            target=_startup_apollo_sync,
            name="apollo-startup-sync",
            daemon=True,
        ).start()
    app = BridgeApp(
        config=config,
        catalog=stack.catalog,
        metadata=stack.metadata,
        images=stack.images,
        pairing_token=stack.token,
        sessions=stack.sessions,
        apollo=apollo,
    )
    server = create_server(app)
    server.start_background()
    stream_server = None
    try:
        stream_server = create_stream_server(
            host=config.host,
            port=config.stream_port,
            pairing_token=stack.token,
            manager=stack.sessions,
        )
        stream_server.start_background()
    except OSError as exc:
        log.warning(
            "Stream port %s could not be opened (%s). Library and metadata stay up, "
            "but game streaming is unavailable until the port is free.",
            config.stream_port,
            exc,
        )
        stream_server = None
    print()
    print("PocketWin Next bridge is running")
    print(f"  API          http://{server.server_address[0]}:{server.server_address[1]}/api/v1")
    stream_note = (
        f"port {stream_server.port}" if stream_server is not None else "UNAVAILABLE (port busy)"
    )
    print(f"  Stream       PWG2 on {stream_note}")
    for address in _lan_addresses():
        print(f"  LAN          http://{address}:{server.server_address[1]}/api/v1")
    print(f"  Pairing token {stack.token}")
    print("  Enter the LAN address and token in PocketWin > Settings > PC Bridge.")
    print(f"  Library roots: {[str(p) for p in config.library_roots] or '(none configured)'}")
    print(f"  Games found:   {len(stack.catalog.list_games())}")
    apollo_note = "ready" if apollo.available() else "NOT CONFIGURED (run `configure-apollo`)"
    print(f"  Apollo:        {apollo_note} at {config.apollo_url}")
    print("  Press Ctrl+C to stop.")
    print(flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping PocketWin Next bridge...", flush=True)
    finally:
        if stream_server is not None:
            stream_server.stop()
        apollo.shutdown()
        stack.sessions.shutdown()
        server.stop()
        stack.metadata.shutdown()
    return 0


def cmd_wake(args: argparse.Namespace) -> int:
    """Run the tiny always-on helper that starts the bridge task on demand."""
    from .wake import WakeService, create_wake_server

    config = load_config(getattr(args, "config", None))
    if getattr(args, "data_dir", None):
        config.data_dir = Path(args.data_dir).expanduser()
    config.ensure_dirs()
    if getattr(args, "log_file", None):
        _configure_file_logging(Path(args.log_file).expanduser())
    pairing_token = config.load_or_create_token()
    bridge_port = args.bridge_port if args.bridge_port is not None else config.api_port
    service = WakeService(
        pairing_token,
        host=args.host,
        port=args.port,
        bridge_api_port=bridge_port,
        task_name=args.bridge_task,
        wait_seconds=args.wait_seconds,
    )
    server = create_wake_server(service)
    server.start_background()
    log.info(
        "PocketWin Next wake helper listening on %s:%s (task %s, bridge port %s)",
        args.host,
        server.server_address[1],
        args.bridge_task,
        bridge_port,
    )
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


def cmd_login_f95(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.data_dir:
        config.data_dir = Path(args.data_dir).expanduser()
    config.ensure_dirs()
    http = _new_http(config)
    manager = ForumSessionManager(
        http,
        config.f95_base_url,
        SecretVault(config.f95_session_path),
        domains=("f95zone.to",),
        required_cookie="xf_user",
        label="F95",
    )
    username = args.username or os.environ.get("POCKETWIN_F95_USERNAME") or input("F95 username: ").strip()
    password = os.environ.get("POCKETWIN_F95_PASSWORD") or getpass.getpass("F95 password: ")
    try:
        manager.login(username, password)
    except F95LoginError as exc:
        print(f"Sign-in failed: {exc}", file=sys.stderr)
        print(
            "If the site showed a captcha, two-step check or Cloudflare challenge, finish signing in "
            "in your browser, export a Netscape cookies.txt, then run "
            "`import-cookies <file> --source f95`.",
            file=sys.stderr,
        )
        return 1
    print("Signed in to F95. The session was stored with Windows DPAPI protection.")
    return 0


def cmd_import_cookies(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.data_dir:
        config.data_dir = Path(args.data_dir).expanduser()
    config.ensure_dirs()
    http = _new_http(config)
    if args.source == "lewdcorner":
        manager = ForumSessionManager(
            http,
            config.lewdcorner_base_url,
            SecretVault(config.lewdcorner_session_path),
            domains=LEWDCORNER_ALLOWED_COOKIE_DOMAINS,
            required_cookie=None,
            label="LewdCorner",
        )
    else:
        manager = ForumSessionManager(
            http,
            config.f95_base_url,
            SecretVault(config.f95_session_path),
            domains=("f95zone.to",),
            required_cookie="xf_user",
            label="F95",
        )
    try:
        count = manager.import_netscape_cookies(Path(args.path).expanduser())
    except F95LoginError as exc:
        print(f"Cookie import failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"Imported {count} {manager.label} cookie(s). "
        "The session was stored with DPAPI protection."
    )
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.root:
        config.library_roots.extend(Path(r).expanduser() for r in args.root)
    if args.game:
        config.extra_games.extend(Path(g).expanduser() for g in args.game)
    if args.data_dir:
        config.data_dir = Path(args.data_dir).expanduser()
    catalog = GameCatalog(config)
    games = catalog.refresh()
    for game in games:
        print(f"{game.id}  {game.title}  [{game.engine}]  {game.executable}")
    if not games:
        print("No games found. Pass --root <folder-of-games> or --game <path-to-exe>.")
    return 0


def cmd_refresh(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.root:
        config.library_roots.extend(Path(r).expanduser() for r in args.root)
    if args.game:
        config.extra_games.extend(Path(g).expanduser() for g in args.game)
    if args.data_dir:
        config.data_dir = Path(args.data_dir).expanduser()
    stack = build_stack(config)
    target = args.game_id
    game = stack.catalog.get(target)
    if game is None:
        matches = [
            g
            for g in stack.catalog.list_games()
            if args.game_id.casefold() in g.title.casefold()
        ]
        if len(matches) == 1:
            game = matches[0]
    if game is None:
        print("Game not found. Run the `list` command to see game IDs.", file=sys.stderr)
        stack.metadata.shutdown()
        return 1
    try:
        record = stack.metadata.refresh(game)
    finally:
        stack.metadata.shutdown()
    print(json.dumps(record, indent=2, ensure_ascii=False))
    return 0 if record.get("status") != "error" else 2


def cmd_configure_apollo(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.data_dir:
        config.data_dir = Path(args.data_dir).expanduser()
    if getattr(args, "apollo_url", None):
        config.apollo_url = args.apollo_url
    config.ensure_dirs()
    username = (
        args.username
        or os.environ.get("POCKETWIN_APOLLO_USERNAME")
        or input("Apollo web admin username: ").strip()
    )
    password = os.environ.get("POCKETWIN_APOLLO_PASSWORD") or getpass.getpass(
        "Apollo web admin password: "
    )
    if not username.strip() or not password:
        print("Apollo username and password are both required.", file=sys.stderr)
        return 1
    client = ApolloClient(config.apollo_url, username.strip(), password)
    try:
        client.get_apps()
    except ApolloError as exc:
        print(f"Could not sign in to Apollo: {exc}", file=sys.stderr)
        return 1
    sync = ApolloCatalogSync(config)
    try:
        sync.save_credentials(username.strip(), password)
    except Exception as exc:
        print(f"Could not store Apollo credentials securely: {exc}", file=sys.stderr)
        return 1
    print("Saved Apollo admin credentials with Windows DPAPI protection.")
    if not args.no_sync:
        catalog = GameCatalog(config)
        games = catalog.refresh()
        summary = sync.reconcile(games)
        if summary.get("status") == "ok":
            print(
                f"Synced {len(games)} game(s) to Apollo: "
                f"{len(summary['added'])} added, {len(summary['updated'])} updated, "
                f"{len(summary['deleted'])} deleted."
            )
        else:
            print(f"Apollo sync failed: {summary.get('error')}", file=sys.stderr)
            return 2
    return 0


def cmd_sync_apollo(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.root:
        config.library_roots.extend(Path(r).expanduser() for r in args.root)
    if args.game:
        config.extra_games.extend(Path(g).expanduser() for g in args.game)
    if args.data_dir:
        config.data_dir = Path(args.data_dir).expanduser()
    config.ensure_dirs()
    catalog = GameCatalog(config)
    games = catalog.refresh()
    sync = ApolloCatalogSync(config)
    summary = sync.reconcile(games)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if summary.get("status") == "ok" else 2


def _add_library_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default=None, help="Path to bridge.json")
    parser.add_argument("--data-dir", default=None, help="Override the data directory")
    parser.add_argument("--root", action="append", default=[], help="Folder containing one subfolder per game")
    parser.add_argument("--game", action="append", default=[], help="Path to a specific game executable")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pocketwin-next",
        description="PocketWin Next PC companion: game catalog, metadata and bridge API.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Run the bridge API and metadata service")
    _add_library_args(serve)
    serve.add_argument("--host", default=None)
    serve.add_argument("--api-port", type=int, default=None)
    serve.add_argument("--stream-port", type=int, default=None)
    serve.add_argument("--log-file", default=None, help="Also write logs to this file")
    serve.set_defaults(func=cmd_serve)

    wake = sub.add_parser(
        "wake",
        help="Run the tiny always-on helper that starts the bridge task when the phone asks",
    )
    wake.add_argument("--host", default="0.0.0.0")
    wake.add_argument("--config", default=None, help="bridge.json (used for dataDir and the bridge API port)")
    wake.add_argument("--port", type=int, default=9781)
    wake.add_argument("--bridge-port", type=int, default=None, help="Main bridge API port to wait for (default: config apiPort or 9780)")
    wake.add_argument("--bridge-task", default="PocketWinNextBridge", help="Scheduled task that starts the bridge")
    wake.add_argument("--wait-seconds", type=float, default=20.0)
    wake.add_argument("--data-dir", default=None)
    wake.add_argument("--log-file", default=None, help="Also write logs to this file")
    wake.set_defaults(func=cmd_wake)

    login = sub.add_parser("login-f95", help="Sign in to F95 and save an encrypted session")
    login.add_argument("--config", default=None)
    login.add_argument("--data-dir", default=None)
    login.add_argument("--username", default=None)
    login.set_defaults(func=cmd_login_f95)

    cookies = sub.add_parser(
        "import-cookies",
        help="Import browser-exported cookies.txt for F95 or LewdCorner",
    )
    cookies.add_argument("path")
    cookies.add_argument("--source", choices=("f95", "lewdcorner"), default="f95")
    cookies.add_argument("--config", default=None)
    cookies.add_argument("--data-dir", default=None)
    cookies.set_defaults(func=cmd_import_cookies)

    listing = sub.add_parser("list", help="List games found in the library")
    _add_library_args(listing)
    listing.set_defaults(func=cmd_list)

    refresh = sub.add_parser("refresh", help="Synchronously fetch metadata for one game")
    _add_library_args(refresh)
    refresh.add_argument("game_id")
    refresh.set_defaults(func=cmd_refresh)

    apollo = sub.add_parser(
        "configure-apollo",
        help="Store Apollo web admin credentials securely and sync the game catalog",
    )
    apollo.add_argument("--config", default=None)
    apollo.add_argument("--data-dir", default=None)
    apollo.add_argument("--username", default=None)
    apollo.add_argument("--apollo-url", default=None, help="Override the Apollo web URL")
    apollo.add_argument("--no-sync", action="store_true", help="Only verify/save credentials")
    apollo.set_defaults(func=cmd_configure_apollo)

    sync = sub.add_parser("sync-apollo", help="Reconcile the catalog into Apollo now")
    _add_library_args(sync)
    sync.set_defaults(func=cmd_sync_apollo)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO,
        format="[%(levelname)s] %(name)s: %(message)s",
    )
    # Keep requests/urllib3 connection chatter out of normal output.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
