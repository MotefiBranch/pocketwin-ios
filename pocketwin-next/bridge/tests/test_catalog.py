from __future__ import annotations

import time

import pytest

from pocketwin_bridge.catalog import (
    CatalogError,
    GameCatalog,
    clean_game_title,
    detect_primary_executable,
)
from pocketwin_bridge.config import BridgeConfig


def make_game(folder, exe_name, *, unity=False, build_subdir="", crash_handler=True):
    target = folder / build_subdir if build_subdir else folder
    target.mkdir(parents=True, exist_ok=True)
    exe = target / exe_name
    exe.write_bytes(b"MZ fake exe")
    if unity:
        (target / "UnityPlayer.dll").write_bytes(b"dll")
        (target / f"{exe.stem}_Data").mkdir(exist_ok=True)
    if crash_handler:
        (target / "UnityCrashHandler64.exe").write_bytes(b"MZ")
    return exe


class FakeProcess:
    next_pid = 5000

    def __init__(self, *, exit_on_terminate=True):
        FakeProcess.next_pid += 1
        self.pid = FakeProcess.next_pid
        self.alive = True
        self.exit_on_terminate = exit_on_terminate
        self.terminated = False
        self.killed = False

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.terminated = True
        if self.exit_on_terminate:
            self.alive = False

    def wait(self, timeout=None):
        return 0 if not self.alive else 1

    def kill(self):
        self.killed = True
        self.alive = False


class FakePopenFactory:
    def __init__(self):
        self.calls = []
        self.processes = []

    def __call__(self, args, cwd, shell):
        self.calls.append({"args": list(args), "cwd": cwd, "shell": shell})
        proc = FakeProcess()
        self.processes.append(proc)
        return proc


def make_config(tmp_path, roots=(), games=()):
    config = BridgeConfig()
    config.library_roots = list(roots)
    config.extra_games = list(games)
    config.data_dir = tmp_path / "data"
    return config


def test_clean_game_title_removes_version_annotations():
    assert clean_game_title("Post Nut Calamity (v0.4.2)") == "Post Nut Calamity"
    assert clean_game_title("Post_Nut_Calamity") == "Post Nut Calamity"
    assert clean_game_title("Some Game - v1.2.3") == "Some Game"
    assert clean_game_title("Some Game [1.0]") == "Some Game"
    assert clean_game_title("Plain Title") == "Plain Title"
    assert clean_game_title("(v0.1)") == "(v0.1)"


def test_detect_primary_executable_prefers_unity_and_skips_helpers(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    make_game(game_dir, "Launcher.exe", crash_handler=True)
    (game_dir / "UnityPlayer.dll").write_bytes(b"dll")
    (game_dir / "Actual.exe").write_bytes(b"MZ")
    (game_dir / "Actual_Data").mkdir()
    redist = game_dir / "_CommonRedist" / "DirectX"
    make_game(redist, "DXSETUP.exe", crash_handler=False)

    detected = detect_primary_executable(game_dir)
    assert detected is not None
    assert detected.exe == (game_dir / "Actual.exe").resolve()
    assert detected.engine == "Unity"


def test_detect_primary_executable_finds_nested_build_and_ignores_non_games(tmp_path):
    game_dir = tmp_path / "Nested"
    make_game(game_dir, "NestedGame.exe", unity=True, build_subdir="Build")
    assert detect_primary_executable(game_dir).exe.name == "NestedGame.exe"
    assert detect_primary_executable(game_dir).engine == "Unity"

    empty = tmp_path / "Utilities"
    only_helper = empty / "OnlyHelper"
    make_game(only_helper, "UnityCrashHandler64.exe", crash_handler=False)
    assert detect_primary_executable(empty) is None
    assert detect_primary_executable(tmp_path / "missing") is None


def test_catalog_refresh_builds_stable_ids_and_titles(tmp_path):
    library = tmp_path / "XLibrary"
    exe_a = make_game(library / "Post Nut Calamity (v0.4.2)", "PostNutCalamity.exe", unity=True)
    exe_b = make_game(library / "Other Game", "OtherGame.exe")
    notes = library / "Not A Game"
    notes.mkdir(parents=True)
    (notes / "readme.txt").write_text("hello", encoding="utf-8")
    extra = make_game(tmp_path / "Standalone", "Standalone.exe")

    config = make_config(tmp_path, roots=[library], games=[extra])
    catalog = GameCatalog(config)
    games = catalog.refresh()
    by_title = {g.title: g for g in games}

    assert set(by_title) == {"Post Nut Calamity", "Other Game", "Standalone"}
    assert by_title["Post Nut Calamity"].engine == "Unity"
    assert by_title["Post Nut Calamity"].executable == exe_a.resolve()
    assert by_title["Other Game"].engine == "Win32"
    assert by_title["Other Game"].executable == exe_b.resolve()
    assert all(g.id.startswith("g_") and len(g.id) == 18 for g in games)
    assert all("executable" not in g.to_public() for g in games)
    assert {g.title: g.id for g in games} == {
        g.title: g.id for g in GameCatalog(config).refresh()
    }

    # Search is case-insensitive across multiple words.
    assert [g.title for g in catalog.list_games("nut calamity")] == ["Post Nut Calamity"]
    assert catalog.list_games("no-such-game") == []


def test_auto_refresh_finds_games_downloaded_after_startup(tmp_path):
    library = tmp_path / "XLibrary"
    make_game(library / "First Game", "First.exe")
    catalog = GameCatalog(make_config(tmp_path, roots=[library]))
    assert [g.title for g in catalog.refresh()] == ["First Game"]

    catalog.start_auto_refresh(0.02)
    try:
        # A download completes into a new folder while the bridge keeps running.
        make_game(library / "Downloaded Game", "Downloaded.exe", unity=True)
        deadline = time.monotonic() + 3.0
        titles = []
        while time.monotonic() < deadline:
            titles = [g.title for g in catalog.list_games()]
            if "Downloaded Game" in titles:
                break
            time.sleep(0.02)
        assert sorted(titles) == ["Downloaded Game", "First Game"]

        # A removed game disappears on a later scan too.
        (library / "First Game" / "First.exe").unlink()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if [g.title for g in catalog.list_games()] == ["Downloaded Game"]:
                break
            time.sleep(0.02)
        assert [g.title for g in catalog.list_games()] == ["Downloaded Game"]
    finally:
        catalog.stop_auto_refresh()


def test_auto_refresh_can_be_disabled(tmp_path):
    catalog = GameCatalog(make_config(tmp_path, roots=[tmp_path / "XLibrary"]))
    catalog.start_auto_refresh(0)
    assert catalog._watch_thread is None


def test_catalog_launches_the_tapped_game_by_id(tmp_path):
    library = tmp_path / "XLibrary"
    exe_a = make_game(library / "Post Nut Calamity", "PostNutCalamity.exe", unity=True)
    make_game(library / "Second Game", "SecondGame.exe")
    factory = FakePopenFactory()
    catalog = GameCatalog(make_config(tmp_path, roots=[library]), popen_factory=factory)
    games = {g.title: g for g in catalog.refresh()}

    result = catalog.launch(games["Post Nut Calamity"].id, ["--windowed"])
    assert result["ok"] is True and result["alreadyRunning"] is False
    assert len(factory.calls) == 1
    call = factory.calls[0]
    assert call["args"] == [str(exe_a.resolve()), "--windowed"]
    assert call["cwd"] == str(exe_a.resolve().parent)
    assert call["shell"] is False

    again = catalog.launch(games["Post Nut Calamity"].id)
    assert again["alreadyRunning"] is True
    assert len(factory.calls) == 1
    assert catalog.running_ids() == [games["Post Nut Calamity"].id]

    assert catalog.stop(games["Post Nut Calamity"].id) is True
    assert factory.processes[0].terminated is True
    assert catalog.running_ids() == []
    assert catalog.stop(games["Post Nut Calamity"].id) is False
    assert catalog.launch(games["Second Game"].id)["ok"] is True
    assert len(factory.calls) == 2


def test_catalog_attaches_to_an_existing_game_process(tmp_path):
    library = tmp_path / "XLibrary"
    exe = make_game(library / "Post Nut Calamity", "PostNutCalamity.exe", unity=True)
    factory = FakePopenFactory()
    existing = FakeProcess()
    probed = []

    def probe(path):
        probed.append(path)
        return existing

    config = make_config(tmp_path, roots=[library])
    catalog = GameCatalog(
        config, popen_factory=factory, process_probe=probe
    )
    game = catalog.refresh()[0]

    launched = catalog.launch(game.id)
    assert launched == {
        "ok": True,
        "gameId": game.id,
        "pid": existing.pid,
        "alreadyRunning": True,
    }
    assert probed == [exe.resolve()]
    assert factory.calls == []
    assert catalog.running_process(game.id) is existing
    assert catalog.running_ids() == [game.id]

    # Once attached, later launches reuse the tracked handle without probing.
    again = catalog.launch(game.id)
    assert again["pid"] == existing.pid and again["alreadyRunning"] is True
    assert len(probed) == 1
    assert factory.calls == []

    # Stop works for an attached process too.
    assert catalog.stop(game.id) is True
    assert existing.terminated is True
    assert factory.calls == []

    # A new launch after that process exits spawns a fresh instance.
    spawned = catalog.launch(game.id)
    assert spawned["alreadyRunning"] is False
    assert len(factory.calls) == 1


def test_launch_ignores_dead_or_failing_existing_process_probes(tmp_path):
    library = tmp_path / "XLibrary"
    make_game(library / "Game", "Game.exe")
    factory = FakePopenFactory()
    dead = FakeProcess()
    dead.alive = False
    probes = [dead]

    def probe(path):
        result = probes.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    catalog = GameCatalog(
        make_config(tmp_path, roots=[library]),
        popen_factory=factory,
        process_probe=probe,
    )
    game = catalog.refresh()[0]

    assert catalog.launch(game.id)["alreadyRunning"] is False
    assert len(factory.calls) == 1

    catalog._running.clear()
    probes.append(RuntimeError("enumeration failed"))
    assert catalog.launch(game.id)["alreadyRunning"] is False
    assert len(factory.calls) == 2


def test_launch_rejects_unknown_game_and_bad_arguments(tmp_path):
    library = tmp_path / "XLibrary"
    make_game(library / "Game", "Game.exe")
    factory = FakePopenFactory()
    catalog = GameCatalog(make_config(tmp_path, roots=[library]), popen_factory=factory)
    game = catalog.refresh()[0]

    with pytest.raises(CatalogError):
        catalog.launch("g_doesnotexist")
    with pytest.raises(CatalogError):
        catalog.launch(game.id, ["--ok", 3])  # type: ignore[list-item]
    with pytest.raises(CatalogError):
        catalog.launch(game.id, ["bad\x00arg"])
    with pytest.raises(CatalogError):
        catalog.launch(game.id, [str(i) for i in range(30)])
    assert factory.calls == []

    # A vanished executable is not launched and no longer resolves.
    game.executable.unlink()
    with pytest.raises(CatalogError):
        catalog.launch(game.id)
    assert catalog.get(game.id) is None


def test_last_played_persists_across_catalog_restarts(tmp_path):
    library = tmp_path / "XLibrary"
    make_game(library / "First Game", "First.exe")
    make_game(library / "Second Game", "Second.exe")
    config = make_config(tmp_path, roots=[library])
    factory = FakePopenFactory()
    catalog = GameCatalog(config, popen_factory=factory)
    games = {g.title: g for g in catalog.refresh()}
    catalog.launch(games["Second Game"].id)

    restarted = GameCatalog(config, popen_factory=factory).refresh()
    by_title = {g.title: g for g in restarted}
    assert by_title["Second Game"].last_played
    assert by_title["First Game"].last_played is None
    # Most recently played sorts first.
    assert restarted[0].title == "Second Game"


def test_missing_library_root_is_not_an_error(tmp_path):
    config = make_config(tmp_path, roots=[tmp_path / "does-not-exist"])
    catalog = GameCatalog(config)
    assert catalog.refresh() == []
