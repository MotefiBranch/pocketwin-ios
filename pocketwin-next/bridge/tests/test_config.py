from __future__ import annotations

import json
import os
from pathlib import Path

from pocketwin_bridge.config import BridgeConfig


def test_camel_case_config_keys_are_parsed(tmp_path):
    config_file = tmp_path / "bridge.json"
    config_file.write_text(
        json.dumps(
            {
                "libraryRoots": [str(tmp_path / "Games"), "relative/games"],
                "games": [str(tmp_path / "One" / "game.exe")],
                "dataDir": str(tmp_path / "data"),
                "host": "127.0.0.1",
                "apiPort": 9999,
                "requestIntervalSeconds": 1.25,
                "metadataTtlSeconds": 3600,
                "maxGalleryImages": 4,
                "f95BaseUrl": "https://f95zone.to",
                "lewdcornerBaseUrl": "https://lewdcorner.com",
            }
        ),
        encoding="utf-8",
    )
    config = BridgeConfig.from_file(config_file)
    assert config.library_roots == [tmp_path / "Games", (tmp_path / "relative/games").resolve()]
    assert config.extra_games == [tmp_path / "One" / "game.exe"]
    assert config.data_dir == tmp_path / "data"
    assert config.host == "127.0.0.1"
    assert config.api_port == 9999
    assert config.request_interval_seconds == 1.25
    assert config.metadata_ttl_seconds == 3600
    assert config.max_gallery_images == 4
    assert config.token_path == tmp_path / "data" / "pairing_token.txt"
    assert config.f95_session_path.name == "f95_session.bin"
    assert config.lewdcorner_session_path.name == "lewdcorner_session.bin"


def test_environment_variables_expand_in_config_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("POCKETWIN_TEST_LIB", str(tmp_path / "Expanded"))
    config_file = tmp_path / "bridge.json"
    config_file.write_text(
        json.dumps({"libraryRoots": ["%POCKETWIN_TEST_LIB%"]}), encoding="utf-8"
    )
    config = BridgeConfig.from_file(config_file)
    assert config.library_roots == [tmp_path / "Expanded"]


def test_pairing_token_is_stable_and_private(tmp_path):
    config = BridgeConfig()
    config.data_dir = tmp_path / "data"
    first = config.load_or_create_token()
    second = config.load_or_create_token()
    assert first == second
    assert len(first) >= 24
    assert config.token_path.read_text(encoding="utf-8").strip() == first
    if os.name != "nt":
        assert (config.token_path.stat().st_mode & 0o077) == 0


def test_example_config_is_valid_json_and_has_expected_shape():
    example = Path(__file__).resolve().parents[1] / "bridge.example.json"
    raw = json.loads(example.read_text(encoding="utf-8"))
    assert isinstance(raw["libraryRoots"], list)
    assert raw["apiPort"] == 9780
    for key in ("requestIntervalSeconds", "metadataTtlSeconds", "maxGalleryImages"):
        assert key in raw
    assert raw["hideGameOnPc"] is True


def test_hide_game_on_pc_defaults_on_and_parses(tmp_path):
    assert BridgeConfig().hide_game_on_pc is True

    config_file = tmp_path / "bridge.json"
    config_file.write_text(json.dumps({"hideGameOnPc": False}), encoding="utf-8")
    config = BridgeConfig.from_file(config_file)
    assert config.hide_game_on_pc is False
