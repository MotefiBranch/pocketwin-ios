"""Configuration and pairing-token helpers for the next-generation bridge."""

from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


def _default_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / "PocketWin"
    return Path.home() / ".pocketwin"


@dataclass
class BridgeConfig:
    """Persistent bridge configuration.

    Only library locations and service settings live here. Secrets (the F95
    session and the pairing token) are stored separately.
    """

    library_roots: list[Path] = field(default_factory=list)
    extra_games: list[Path] = field(default_factory=list)
    data_dir: Path = field(default_factory=_default_data_dir)
    host: str = "0.0.0.0"
    api_port: int = 9780
    stream_port: int = 9777
    metadata_ttl_seconds: int = 7 * 24 * 3600
    request_interval_seconds: float = 2.5
    max_gallery_images: int = 12
    image_max_bytes: int = 12 * 1024 * 1024
    image_display_max_px: int = 1600
    image_thumb_max_px: int = 640
    http_timeout_seconds: float = 20.0
    f95_base_url: str = "https://f95zone.to"
    lewdcorner_base_url: str = "https://lewdcorner.com"
    audio_enabled: bool = True
    hide_game_on_pc: bool = True
    audio_capture_device: str = "CABLE-B Output"
    audio_playback_device: str = "CABLE-B Input"
    audio_isolate_host: bool = True
    audio_host_device: str = ""
    audio_allow_default_swap: bool = False
    audio_jitter_chunks: int = 8
    audio_fallback_grace_seconds: float = 2.0
    catalog_refresh_min_seconds: float = 0.0

    # Apollo (Sunshine-compatible) streaming host. VoidLink's in-game UI is
    # the iOS client; the bridge owns the catalog, syncs its games into
    # Apollo, and auto-approves VoidLink's pairing PIN through Apollo's local
    # web API. Credentials live in the DPAPI vault, not in this file.
    apollo_enabled: bool = True
    apollo_url: str = "https://127.0.0.1:47990"
    apollo_username: str = ""
    apollo_http_port: int = 47989
    apollo_https_port: int = 47984
    apollo_public_host: str = ""
    apollo_timeout_seconds: float = 15.0

    @property
    def token_path(self) -> Path:
        return self.data_dir / "pairing_token.txt"

    @property
    def apollo_credentials_path(self) -> Path:
        return self.data_dir / "apollo_credentials.bin"

    @property
    def apollo_sync_path(self) -> Path:
        return self.data_dir / "apollo_sync.json"

    @property
    def catalog_state_path(self) -> Path:
        return self.data_dir / "catalog.json"

    @property
    def metadata_db_path(self) -> Path:
        return self.data_dir / "metadata.sqlite3"

    @property
    def images_dir(self) -> Path:
        return self.data_dir / "images"

    @property
    def f95_session_path(self) -> Path:
        return self.data_dir / "f95_session.bin"

    @property
    def lewdcorner_session_path(self) -> Path:
        return self.data_dir / "lewdcorner_session.bin"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)

    def load_or_create_token(self) -> str:
        self.ensure_dirs()
        if self.token_path.exists():
            token = self.token_path.read_text(encoding="utf-8").strip()
            if token:
                return token
        token = secrets.token_urlsafe(24)
        self.token_path.write_text(token + "\n", encoding="utf-8")
        try:
            os.chmod(self.token_path, 0o600)
        except OSError:
            pass
        return token

    @classmethod
    def from_file(cls, path: Path | str) -> "BridgeConfig":
        raw: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
        base_dir = Path(path).resolve().parent
        config = cls()
        config.library_roots = [
            _resolve_path(p, base_dir) for p in raw.get("libraryRoots", [])
        ]
        config.extra_games = [_resolve_path(p, base_dir) for p in raw.get("games", [])]
        if "dataDir" in raw:
            config.data_dir = _resolve_path(raw["dataDir"], base_dir)
        key_map = {
            "host": "host",
            "apiPort": "api_port",
            "streamPort": "stream_port",
            "metadataTtlSeconds": "metadata_ttl_seconds",
            "requestIntervalSeconds": "request_interval_seconds",
            "maxGalleryImages": "max_gallery_images",
            "imageMaxBytes": "image_max_bytes",
            "imageDisplayMaxPx": "image_display_max_px",
            "imageThumbMaxPx": "image_thumb_max_px",
            "httpTimeoutSeconds": "http_timeout_seconds",
            "f95BaseUrl": "f95_base_url",
            "lewdcornerBaseUrl": "lewdcorner_base_url",
            "audioEnabled": "audio_enabled",
            "hideGameOnPc": "hide_game_on_pc",
            "audioCaptureDevice": "audio_capture_device",
            "audioPlaybackDevice": "audio_playback_device",
            "audioIsolateHost": "audio_isolate_host",
            "audioHostDevice": "audio_host_device",
            "audioAllowDefaultSwap": "audio_allow_default_swap",
            "audioJitterChunks": "audio_jitter_chunks",
            "audioFallbackGraceSeconds": "audio_fallback_grace_seconds",
            "catalogRefreshMinSeconds": "catalog_refresh_min_seconds",
            "apolloEnabled": "apollo_enabled",
            "apolloUrl": "apollo_url",
            "apolloUsername": "apollo_username",
            "apolloHttpPort": "apollo_http_port",
            "apolloHttpsPort": "apollo_https_port",
            "apolloPublicHost": "apollo_public_host",
        }
        for json_key, attr in key_map.items():
            if json_key in raw:
                setattr(config, attr, raw[json_key])
        config._apply_environment()
        return config

    def _apply_environment(self) -> None:
        """Environment overrides are useful for CI, tests and dev machines."""
        env_map = {
            "POCKETWIN_DATA_DIR": "data_dir",
            "POCKETWIN_F95_BASE_URL": "f95_base_url",
            "POCKETWIN_LEWDCORNER_BASE_URL": "lewdcorner_base_url",
            "POCKETWIN_APOLLO_URL": "apollo_url",
            "POCKETWIN_APOLLO_USERNAME": "apollo_username",
            "POCKETWIN_APOLLO_PUBLIC_HOST": "apollo_public_host",
        }
        for env_key, attr in env_map.items():
            value = os.environ.get(env_key)
            if value:
                setattr(self, attr, Path(value) if attr == "data_dir" else value)
        port = os.environ.get("POCKETWIN_API_PORT")
        if port:
            self.api_port = int(port)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "libraryRoots": [str(p) for p in self.library_roots],
            "apiPort": self.api_port,
            "streamPort": self.stream_port,
            "metadataTtlSeconds": self.metadata_ttl_seconds,
            "maxGalleryImages": self.max_gallery_images,
        }


def _expand_windows_vars(value: str) -> str:
    """Expand %NAME% references on every OS, then let the host expand $NAME / ~."""
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        return os.environ.get(name, match.group(0))

    return os.path.expandvars(re.sub(r"%([^%]+)%", replace, value))


def _resolve_path(value: str, base_dir: Path) -> Path:
    p = Path(_expand_windows_vars(value)).expanduser()
    if not p.is_absolute():
        p = (base_dir / p).resolve()
    return p


def load_config(path: Optional[Path | str]) -> BridgeConfig:
    if path:
        return BridgeConfig.from_file(path)
    env_path = os.environ.get("POCKETWIN_CONFIG")
    if env_path:
        return BridgeConfig.from_file(env_path)
    return BridgeConfig()
