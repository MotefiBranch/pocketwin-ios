"""PC game catalog: discovery, stable identity and launch-by-ID.

The phone never sends executable paths. It lists the catalog published by the
PC and launches one of its opaque game IDs, so the bridge cannot be talked into
running an arbitrary file.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .config import BridgeConfig
from .processes import find_running_process

log = logging.getLogger("pocketwin.catalog")

_IGNORED_DIRS = {
    "_commonredist",
    "commonredist",
    "redist",
    "monobleedingedge",
    "engine",
    "node_modules",
    ".git",
    "__pycache__",
    "logs",
    "_logs",
}
_IGNORED_EXES = {
    "unitycrashhandler64.exe",
    "unitycrashhandler32.exe",
    "crashreport.exe",
    "crashhandler.exe",
    "unins000.exe",
    "unins001.exe",
    "dxsetup.exe",
    "dxwebsetup.exe",
    "vcredist_x64.exe",
    "vcredist_x86.exe",
    "ue4prereqsetup_x64.exe",
    "ue4prereqsetup_x86.exe",
    "ueprereqsetup_x64.exe",
    "notification_helper.exe",
    "createdump.exe",
    "easyanticheat_setup.exe",
    "eac_setup.exe",
}
_MAX_EXE_DEPTH = 4


class CatalogError(RuntimeError):
    pass


@dataclass
class CatalogGame:
    id: str
    title: str
    folder_name: str
    executable: Path
    engine: str
    last_played: Optional[str] = None

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "folderName": self.folder_name,
            "engine": self.engine,
            "lastPlayedAt": self.last_played or "",
        }


@dataclass
class DiscoveredBinary:
    exe: Path
    engine: str


def _iso(timestamp: float) -> str:
    return (
        datetime.fromtimestamp(timestamp, tz=timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _looks_like_helper(name: str) -> bool:
    low = name.casefold()
    if low in _IGNORED_EXES:
        return True
    help_markers = (
        "crashhandler",
        "crashreport",
        "unins",
        "vcredist",
        "dxsetup",
        "dxwebsetup",
        "prereq",
        "installer",
        "setup",
    )
    return any(marker in low for marker in help_markers)


def detect_primary_executable(folder: Path) -> Optional[DiscoveredBinary]:
    """Find the most likely game executable inside one game folder."""
    candidates: list[tuple[bool, int, Path]] = []
    has_unity_player = False
    root = folder.resolve()
    if not root.is_dir():
        return None

    root_depth = len(root.parts)
    for current, dirs, files in os.walk(root):
        current_path = Path(current)
        depth = len(current_path.parts) - root_depth
        dirs[:] = [
            d
            for d in dirs
            if d.casefold() not in _IGNORED_DIRS and not d.startswith(".")
        ]
        if depth >= _MAX_EXE_DEPTH:
            dirs[:] = []
        lower_files = {f.casefold(): f for f in files}
        if "unityplayer.dll" in lower_files:
            has_unity_player = True
        for name in files:
            low = name.casefold()
            if not low.endswith(".exe") or _looks_like_helper(low):
                continue
            exe = current_path / name
            stem = exe.stem
            data_dir = current_path / f"{stem}_Data"
            # Unity mono builds have <Stem>_Data; IL2CPP builds use GameAssembly.dll.
            is_unity_peer = data_dir.is_dir() or (
                (current_path / "GameAssembly.dll").is_file()
                and (depth == 0 or "unity" in str(exe).casefold())
            )
            candidates.append((is_unity_peer, depth, exe))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (not item[0], item[1], str(item[2]).casefold()))
    best_is_unity_peer, _, best = candidates[0]
    engine = "Unity" if (has_unity_player or best_is_unity_peer) else "Win32"
    return DiscoveredBinary(exe=best, engine=engine)


def clean_game_title(folder_name: str) -> str:
    title = folder_name.replace("_", " ").strip()
    # Remove trailing release/version annotations such as "(v0.4.2)" or "- v1.0".
    title = re.sub(
        r"\s*[\[\(]\s*(?:v(?:er)?\.?\s*)?\d[\w.\-]*\s*[\]\)]\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()
    title = re.sub(
        r"\s*[-–]?\s*v(?:er(?:sion)?)?\.?\s*\d[\w.\-]*\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()
    return title or folder_name.strip() or "Untitled game"


def _game_id(executable: Path) -> str:
    key = os.path.normcase(str(executable.resolve()))
    return "g_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


class GameCatalog:
    def __init__(
        self,
        config: BridgeConfig,
        *,
        popen_factory: Optional[Callable[..., Any]] = None,
        clock: Optional[Callable[[], float]] = None,
        process_probe: Optional[Callable[[Path], Any]] = None,
    ) -> None:
        self.config = config
        self._popen_factory = popen_factory or subprocess.Popen
        self._clock = clock or time.time
        self._process_probe = process_probe or find_running_process
        self._lock = threading.RLock()
        self._scan_lock = threading.Lock()
        self._games: dict[str, CatalogGame] = {}
        self._running: dict[str, Any] = {}
        self._state: dict[str, dict] = {}
        self._loaded = False
        self._watch_stop = threading.Event()
        self._watch_thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------- state
    def _load_state(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = json.loads(self.config.catalog_state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._state = raw
        except (OSError, ValueError):
            self._state = {}

    def _save_state(self) -> None:
        self.config.ensure_dirs()
        tmp = self.config.catalog_state_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self._state, indent=2), encoding="utf-8")
            os.replace(tmp, self.config.catalog_state_path)
        except OSError:
            pass

    # ---------------------------------------------------------------- scanning
    def refresh(self) -> list[CatalogGame]:
        """Rescan configured library roots. Existing games keep their IDs."""
        with self._scan_lock:
            discovered: dict[str, CatalogGame] = {}
            for root in self.config.library_roots:
                for folder, forced_exe in self._iter_game_folders(root):
                    binary: Optional[DiscoveredBinary] = None
                    if forced_exe is not None and forced_exe.is_file():
                        binary = self._describe_forced_exe(forced_exe)
                    else:
                        binary = detect_primary_executable(folder)
                    if binary is None:
                        continue
                    game_id = _game_id(binary.exe)
                    if game_id in discovered:
                        continue
                    discovered[game_id] = CatalogGame(
                        id=game_id,
                        title=clean_game_title(folder.name),
                        folder_name=folder.name,
                        executable=binary.exe,
                        engine=binary.engine,
                    )
            for exe in self.config.extra_games:
                if not exe.is_file() or exe.suffix.casefold() != ".exe":
                    continue
                binary = self._describe_forced_exe(exe)
                game_id = _game_id(binary.exe)
                discovered.setdefault(
                    game_id,
                    CatalogGame(
                        id=game_id,
                        title=clean_game_title(exe.parent.name),
                        folder_name=exe.parent.name,
                        executable=binary.exe,
                        engine=binary.engine,
                    ),
                )

            with self._lock:
                self._load_state()
                for game_id, game in discovered.items():
                    saved = self._state.get(game_id) or {}
                    game.last_played = saved.get("lastPlayedAt") or None
                    # Preserve a user-stored title override without mutating the
                    # folder scan if the folder is renamed later.
                    if saved.get("title"):
                        game.title = str(saved["title"])
                self._games = discovered
        return self.list_games()

    def start_auto_refresh(self, interval_seconds: float = 15.0) -> None:
        """Rescan library roots in the background so new downloads appear.

        A zero or negative interval disables automatic scanning.
        """
        interval = float(interval_seconds)
        if interval <= 0:
            return
        with self._lock:
            if self._watch_thread is not None and self._watch_thread.is_alive():
                return
            self._watch_stop.clear()
            self._watch_thread = threading.Thread(
                target=self._auto_refresh_loop,
                args=(interval,),
                name="pw-catalog-watch",
                daemon=True,
            )
            self._watch_thread.start()

    def stop_auto_refresh(self) -> None:
        self._watch_stop.set()
        with self._lock:
            thread = self._watch_thread
            self._watch_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _auto_refresh_loop(self, interval: float) -> None:
        known = {game.id for game in self.list_games()}
        while not self._watch_stop.wait(interval):
            try:
                games = self.refresh()
            except Exception:
                log.exception("Automatic catalog scan failed")
                continue
            current = {game.id for game in games}
            added = current - known
            removed = known - current
            if added:
                titles = ", ".join(sorted(game.title for game in games if game.id in added))
                log.info("Library scan found new game(s): %s", titles)
            if removed:
                log.info("Library scan removed %d game(s).", len(removed))
            known = current

    def _iter_game_folders(self, root: Path):
        """Yield (game folder, forced executable) for one configured root.

        Library roots are folders-of-games (e.g. G:\\XLibrary). If the root
        itself contains an executable it is treated as a single game folder.
        """
        root = Path(root)
        if not root.exists():
            return
        if root.is_file():
            if root.suffix.casefold() == ".exe":
                yield root.parent, root
            return
        try:
            direct_exes = [
                p
                for p in root.iterdir()
                if p.is_file()
                and p.suffix.casefold() == ".exe"
                and not _looks_like_helper(p.name)
            ]
        except OSError:
            return
        if direct_exes:
            # The root itself is a game folder, not a folder of games.
            yield root, None
            return
        try:
            children = sorted(root.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            return
        for child in children:
            if not child.is_dir() or child.name.startswith("."):
                continue
            yield child, None

    def _describe_forced_exe(self, exe: Path) -> DiscoveredBinary:
        folder = exe.parent
        engine = "Unity" if (
            (folder / "UnityPlayer.dll").is_file()
            or (folder / f"{exe.stem}_Data").is_dir()
            or (folder / "GameAssembly.dll").is_file()
        ) else "Win32"
        return DiscoveredBinary(exe=exe.resolve(), engine=engine)

    # ----------------------------------------------------------------- queries
    def list_games(self, query: str = "") -> list[CatalogGame]:
        with self._lock:
            games = list(self._games.values())
        terms = [t for t in re.split(r"\s+", (query or "").strip().casefold()) if t]
        if terms:
            games = [
                game
                for game in games
                if all(term in (game.title + " " + game.folder_name).casefold() for term in terms)
            ]
        games.sort(key=lambda g: ((g.last_played or ""), g.title.casefold()), reverse=True)
        return games

    def get(self, game_id: str) -> Optional[CatalogGame]:
        with self._lock:
            game = self._games.get(game_id)
            if game is not None and not game.executable.is_file():
                return None
            return game

    # ------------------------------------------------------------------ launch
    def launch(self, game_id: str, extra_args: Optional[list[str]] = None) -> dict:
        with self._lock:
            game = self._games.get(game_id)
            if game is None or not game.executable.is_file():
                raise CatalogError("That game is no longer in the PC library.")
            proc = self._running.get(game_id)
            if proc is not None and proc.poll() is None:
                return {"ok": True, "gameId": game_id, "pid": proc.pid, "alreadyRunning": True}

            # A game may still be running from a previous bridge process or
            # started directly on the PC. Attach to that instance instead of
            # spawning a duplicate (single-instance games hide the duplicate's
            # window, leaving the phone stuck on "Launching..." forever).
            existing = None
            try:
                existing = self._process_probe(game.executable)
            except Exception:
                existing = None
            if existing is not None and existing.poll() is None:
                self._running[game_id] = existing
                return {
                    "ok": True,
                    "gameId": game_id,
                    "pid": int(existing.pid),
                    "alreadyRunning": True,
                }

            args = [str(game.executable)]
            for raw in extra_args or []:
                if not isinstance(raw, str) or len(raw) > 500 or "\x00" in raw:
                    raise CatalogError("Invalid extra argument.")
                args.append(raw)
            if len(args) > 24:
                raise CatalogError("Too many extra arguments.")
            try:
                proc = self._popen_factory(
                    args,
                    cwd=str(game.executable.parent),
                    shell=False,
                )
            except OSError as exc:
                raise CatalogError(f"Windows could not start the game: {exc}") from exc
            self._running[game_id] = proc
            now = self._clock()
            game.last_played = _iso(now)
            self._load_state()
            self._state.setdefault(game_id, {})["lastPlayedAt"] = game.last_played
            self._save_state()
            return {"ok": True, "gameId": game_id, "pid": proc.pid, "alreadyRunning": False}

    def stop(self, game_id: str) -> bool:
        with self._lock:
            proc = self._running.get(game_id)
            if proc is None or proc.poll() is not None:
                return False
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.kill()
            except OSError:
                return False
            return True

    def running_ids(self) -> list[str]:
        with self._lock:
            return [gid for gid, proc in self._running.items() if proc.poll() is None]

    def running_process(self, game_id: str):
        """Return the live Popen for a game launched by this catalog, if any."""
        with self._lock:
            proc = self._running.get(game_id)
            if proc is None or proc.poll() is not None:
                return None
            return proc
