"""Authenticated HTTP API for the PocketWin Next iOS client.

The metadata and catalog surface is deliberately plain JSON over HTTP/1.1 so
the phone needs no third-party packages. Everything except the minimal health
probe requires the pairing token printed by the bridge on first run.
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

from . import SERVICE_NAME, __version__
from .apollo import ApolloCatalogSync, ApolloError, ApolloNotConfigured
from .catalog import CatalogError, GameCatalog
from .images import ImageError, ImageService
from .metadata_service import MetadataService

log = logging.getLogger("pocketwin.api")

_MAX_BODY = 64 * 1024
_GAME_PATH = re.compile(r"^/api/v1/games/([A-Za-z0-9_\-]+)(?:/(metadata|refresh|match|launch|stop|stream/connect))?/?$")
_IMAGE_PATH = re.compile(r"^/api/v1/images/([0-9a-f]{24})/?$")


class BridgeApp:
    def __init__(
        self,
        *,
        config,
        catalog: GameCatalog,
        metadata: MetadataService,
        images: ImageService,
        pairing_token: str,
        sessions: Any = None,
        apollo: Optional[ApolloCatalogSync] = None,
    ) -> None:
        self.config = config
        self.catalog = catalog
        self.metadata = metadata
        self.images = images
        self.pairing_token = pairing_token
        self.sessions = sessions
        self.apollo = apollo

    def sync_apollo(self, force: bool = False) -> Optional[dict]:
        """Mirror the current catalog into Apollo, if Apollo is wired up."""
        if self.apollo is None:
            return None
        return self.apollo.sync_if_due(self.catalog.list_games(), force=force)

    @property
    def stream_port(self) -> int:
        return int(getattr(self.config, "stream_port", 9777))

    def check_token(self, header_value: Optional[str]) -> bool:
        if not header_value or not header_value.startswith("Bearer "):
            return False
        supplied = header_value[len("Bearer ") :].strip()
        return hmac.compare_digest(supplied.encode("utf-8"), self.pairing_token.encode("utf-8"))


class ApiHandler(BaseHTTPRequestHandler):
    server_version = "PocketWinNext/1"
    protocol_version = "HTTP/1.1"
    # A stalled phone connection must not pin a handler thread forever.
    timeout = 15

    @property
    def app(self) -> BridgeApp:
        return self.server.app  # type: ignore[attr-defined]

    # --------------------------------------------------------------- utilities
    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _needs_close_for_unread_body(self) -> bool:
        """Avoid keep-alive desync when a request body was never consumed.

        Early errors (401, 404, 413) must not leave an unread POST body in the
        socket for the next request on the same connection. Request bodies are
        JSON only and should never be chunked.
        """
        if getattr(self, "_body_consumed", True):
            return False
        if self.headers.get("Transfer-Encoding"):
            return True
        raw = self.headers.get("Content-Length")
        if raw is None:
            return False
        try:
            return int(raw) != 0
        except ValueError:
            return True

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        close = self._needs_close_for_unread_body()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_error(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"error": {"code": code, "message": message}})

    def _preload_body(self) -> Optional[tuple[int, str, str]]:
        """Drain a small request body before routing.

        Draining up front means early errors (401, 404, invalid JSON) do not
        leave unread bytes in the socket, which on Windows can turn a clean
        close into a TCP reset before the client reads the error response.
        Returns ``None`` on success or an ``(status, code, message)`` error.
        """
        if self.headers.get("Transfer-Encoding"):
            return (422, "bad_body", "Chunked request bodies are not supported.")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._raw_body = b""
            self._body_consumed = True
            return None
        try:
            length = int(raw_length)
        except ValueError:
            return (400, "bad_request", "Invalid Content-Length.")
        if length < 0 or length > _MAX_BODY:
            return (413, "too_large", "Request body is too large.")
        if length:
            body = self.rfile.read(length)
            if len(body) != length:
                return (400, "bad_request", "Request body ended early.")
            self._raw_body = body
        else:
            self._raw_body = b""
        self._body_consumed = True
        return None

    def _read_json(self) -> Optional[dict]:
        raw = getattr(self, "_raw_body", b"") or b""
        if not raw:
            return {}
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send_error(400, "bad_json", "Request body must be valid JSON.")
            return None
        if not isinstance(value, dict):
            self._send_error(400, "bad_json", "Request body must be a JSON object.")
            return None
        return value

    def _authorised(self) -> bool:
        if self.app.check_token(self.headers.get("Authorization")):
            return True
        self._send_error(401, "unauthorised", "A valid pairing token is required.")
        return False

    # --------------------------------------------------------------- dispatchers
    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def _dispatch(self, method: str) -> None:
        self._body_consumed = False
        self._raw_body = b""
        try:
            body_error = self._preload_body()
            if body_error is not None:
                self._send_error(*body_error)
                return
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            app = self.app

            if path in {"/api/v1/health", "/api/v1/health/"} and method == "GET":
                self._send_json(
                    200,
                    {
                        "service": SERVICE_NAME,
                        "version": __version__,
                        "apiVersion": 1,
                        "authRequired": True,
                        "streamPort": app.stream_port,
                        "streamProtocol": "PWG2",
                    },
                )
                return

            if not self._authorised():
                return

            if path in {"/api/v1/stream/status", "/api/v1/stream/status/"} and method == "GET":
                described = app.sessions.describe() if app.sessions is not None else {"active": False}
                self._send_json(
                    200,
                    {
                        "streamPort": app.stream_port,
                        "protocol": "PWG2",
                        "session": described,
                    },
                )
                return

            if path in {"/api/v1/catalog", "/api/v1/catalog/"} and method == "GET":
                q = (query.get("q") or [""])[0]
                # Every phone catalog request is also a PC library check, so
                # downloads appear without background polling or a restart.
                app.catalog.refresh_if_stale(
                    getattr(app.config, "catalog_refresh_min_seconds", 0.0)
                )
                app.sync_apollo()
                self._send_json(200, {"games": [g.to_public() for g in app.catalog.list_games(q)]})
                return

            if path in {"/api/v1/catalog/refresh", "/api/v1/catalog/refresh/"} and method == "POST":
                games = app.catalog.refresh()
                app.sync_apollo(force=True)
                self._send_json(200, {"games": [g.to_public() for g in games]})
                return

            if path in {"/api/v1/apollo/status", "/api/v1/apollo/status/"} and method == "GET":
                if app.apollo is None:
                    self._send_error(503, "apollo_disabled", "Apollo integration is not enabled.")
                    return
                self._send_json(200, app.apollo.status())
                return

            if path in {"/api/v1/apollo/sync", "/api/v1/apollo/sync/"} and method == "POST":
                if app.apollo is None:
                    self._send_error(503, "apollo_disabled", "Apollo integration is not enabled.")
                    return
                app.catalog.refresh_if_stale(
                    getattr(app.config, "catalog_refresh_min_seconds", 0.0)
                )
                summary = app.apollo.reconcile(app.catalog.list_games())
                self._send_json(200, summary)
                return

            if path in {"/api/v1/apollo/pair", "/api/v1/apollo/pair/"} and method == "POST":
                if app.apollo is None:
                    self._send_error(503, "apollo_disabled", "Apollo integration is not enabled.")
                    return
                body = self._read_json()
                if body is None:
                    return
                try:
                    if body.get("grant") and not body.get("pin"):
                        granted = app.apollo.ensure_client_permissions()
                        result = {
                            "status": True,
                            "client_permissions_granted": bool(granted),
                            "pending": False,
                        }
                    else:
                        result = app.apollo.approve_pairing(
                            str(body.get("pin") or ""),
                            wait_for_client=bool(body.get("wait", True)),
                        )
                except ApolloNotConfigured as exc:
                    self._send_error(503, "apollo_not_configured", str(exc))
                    return
                except ApolloError as exc:
                    self._send_error(502, "apollo_error", str(exc))
                    return
                self._send_json(200, result)
                return

            image_match = _IMAGE_PATH.match(path)
            if image_match and method == "GET":
                self._serve_image(image_match.group(1), (query.get("size") or ["display"])[0])
                return

            game_match = _GAME_PATH.match(path)
            if game_match:
                self._dispatch_game(method, game_match.group(1), game_match.group(2), query)
                return

            self._send_error(404, "not_found", "Unknown endpoint.")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            log.exception("Unhandled API error for %s %s", method, self.path)
            try:
                self._send_error(500, "internal_error", "The bridge could not complete that request.")
            except Exception:
                pass

    def _dispatch_game(self, method: str, game_id: str, action: Optional[str], query: dict) -> None:
        app = self.app
        game = app.catalog.get(game_id)
        if game is None:
            # The phone may be asking about a game the catalog has not seen
            # yet (or whose folder just came back), so rescan once before 404.
            app.catalog.refresh_if_stale(0.0)
            game = app.catalog.get(game_id)
        if game is None:
            self._send_error(404, "game_not_found", "That game is not in the PC catalog.")
            return

        if action is None and method == "GET":
            self._send_json(
                200,
                {"game": game.to_public(), "metadata": app.metadata.describe(game)},
            )
            return

        if action == "metadata" and method == "GET":
            self._send_json(200, app.metadata.describe(game))
            return

        if action in {"refresh", "metadata"} and method == "POST":
            scheduled = app.metadata.schedule_refresh(game)
            described = app.metadata.describe(game)
            described["refreshScheduled"] = scheduled or described.get("refreshing", False)
            self._send_json(202, described)
            return

        if action == "match" and method == "PUT":
            body = self._read_json()
            if body is None:
                return
            try:
                app.metadata.set_override(
                    game_id,
                    f95_url=body.get("f95Url"),
                    lewdcorner_url=body.get("lewdcornerUrl"),
                    title=body.get("title"),
                    developer=body.get("developer"),
                )
            except ValueError as exc:
                self._send_error(422, "invalid_match", str(exc))
                return
            scheduled = app.metadata.schedule_refresh(game, rerun=True)
            described = app.metadata.describe(game)
            described["refreshScheduled"] = scheduled or described.get("refreshing", False)
            self._send_json(200, described)
            return

        if action == "stream/connect" and method == "POST":
            if app.apollo is None:
                self._send_error(503, "apollo_disabled", "Apollo streaming is not enabled on this bridge.")
                return
            request_host = ""
            raw_host = self.headers.get("Host") or ""
            if raw_host:
                request_host = urlparse("//" + raw_host).hostname or ""
            try:
                target = app.apollo.prepare_stream(game, request_host=request_host)
                info = target.to_public()
            except ApolloNotConfigured as exc:
                self._send_error(503, "apollo_not_configured", str(exc))
                return
            except ApolloError as exc:
                self._send_error(502, "apollo_error", str(exc))
                return
            self._send_json(200, info)
            return

        if action == "launch" and method == "POST":
            body = self._read_json()
            if body is None:
                return
            extra_args = body.get("extraArgs") or []
            if not isinstance(extra_args, list):
                self._send_error(422, "bad_arguments", "extraArgs must be a list of strings.")
                return
            try:
                result = app.catalog.launch(game_id, extra_args)
            except CatalogError as exc:
                self._send_error(409, "launch_failed", str(exc))
                return
            self._send_json(200, result)
            return

        if action == "stop" and method == "POST":
            if app.sessions is not None:
                stopped = app.sessions.stop_game(game_id)
            else:
                stopped = app.catalog.stop(game_id)
            self._send_json(200, {"ok": True, "stopped": stopped})
            return

        self._send_error(405, "method_not_allowed", "That method is not supported for this endpoint.")

    def _serve_image(self, image_id: str, size: str) -> None:
        if size not in {"thumb", "display"}:
            self._send_error(422, "invalid_size", "Image size must be 'thumb' or 'display'.")
            return
        try:
            data = self.app.images.get_jpeg(image_id, size)
        except (FileNotFoundError, ImageError):
            self._send_error(404, "image_not_found", "That cached image is not available.")
            return
        etag = f'"{image_id}-{size}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.send_header("ETag", etag)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass


class ApiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], app: BridgeApp) -> None:
        self.app = app
        super().__init__(server_address, ApiHandler)
        self._thread: Optional[threading.Thread] = None

    def start_background(self) -> threading.Thread:
        self._thread = threading.Thread(target=self.serve_forever, name="pocketwin-api", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


def create_server(app: BridgeApp, host: Optional[str] = None, port: Optional[int] = None) -> ApiServer:
    bind_host = host if host is not None else app.config.host
    bind_port = port if port is not None else app.config.api_port
    return ApiServer((bind_host, bind_port), app)
