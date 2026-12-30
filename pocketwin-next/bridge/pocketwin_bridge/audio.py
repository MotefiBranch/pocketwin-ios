"""Per-game audio isolation and virtual-cable capture.

The bridge keeps the PC's default playback device untouched unless the user
explicitly enables the fallback. In normal operation it asks Windows to route
only the game's process tree to the virtual cable's playback endpoint
(``CABLE-B Input``), then captures the cable's recording endpoint
(``CABLE-B Output``) at its native WASAPI sample rate and streams 20 ms PCM
chunks to the phone.

Windows detail: ``SetPersistedDefaultAudioEndpoint`` only accepts a process
after it owns a live audio session. The router therefore polls the game's
process tree until Windows accepts the route. DirectSound streams move over
immediately; WASAPI streams opened after the route is accepted pick up the
cable. Every route is cleared and the previous per-app routes are restored
when the session closes.

This module only imports Windows/audio dependencies lazily so the rest of the
bridge stays importable and unit-testable on Linux CI.
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional, Protocol

log = logging.getLogger("pocketwin.audio")

MMDEVAPI_TOKEN = r"\\?\SWD#MMDEVAPI#"
DEVINTERFACE_AUDIO_RENDER = "#{e6327cad-dcec-4949-ae8a-991e976a79d2}"
POLICY_CLASS_ID = "Windows.Media.Internal.AudioPolicyConfig"
POLICY_IIDS = (
    "2a59116d-6c4f-45e0-a74f-707e3fef9258",  # Windows 10 pre-21H2 (19045)
    "ab3d4648-e242-459f-b02f-541c70306324",  # Windows 11 / 21H2+
    "32aa8e18-6496-4e24-9f94-b800e7eccc45",  # Windows 10 16299
)
ALL_ROLES = (0, 1, 2)  # eConsole, eMultimedia, eCommunications
S_OK = 0


def packed_device_id(device_id: str) -> str:
    """Build the device-interface string used by the audio policy API."""
    return f"{MMDEVAPI_TOKEN}{device_id}{DEVINTERFACE_AUDIO_RENDER}"


# --------------------------------------------------------------------- Policy
class _GUID(ctypes.Structure):
    _fields_ = [
        ("d1", ctypes.c_uint32),
        ("d2", ctypes.c_uint16),
        ("d3", ctypes.c_uint16),
        ("d4", ctypes.c_ubyte * 8),
    ]


def _guid(value: str) -> _GUID:
    out = _GUID()
    ctypes.memmove(ctypes.byref(out), uuid.UUID(value).bytes_le, 16)
    return out


class WindowsAudioPolicy:
    """Thin wrapper over the undocumented WinRT ``AudioPolicyConfig`` factory.

    ``set_route(pid, role, packed)`` maps to vtable slot 25
    (``SetPersistedDefaultAudioEndpoint``); passing ``None`` clears the route
    for that process/role. Returns a Win32 HRESULT.
    """

    def __init__(self) -> None:
        if os.name != "nt":
            raise RuntimeError("Windows audio policy is only available on Windows.")
        import comtypes

        comtypes.CoInitialize()
        self._com_initialized = True
        self._cb = ctypes.WinDLL("combase")
        self._cb.WindowsCreateString.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._cb.WindowsCreateString.restype = ctypes.c_long
        self._cb.WindowsDeleteString.argtypes = [ctypes.c_void_p]
        self._cb.WindowsDeleteString.restype = ctypes.c_long
        self._cb.RoGetActivationFactory.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._cb.RoGetActivationFactory.restype = ctypes.c_long
        self._class_name = ctypes.c_void_p()
        hr = self._cb.WindowsCreateString(
            POLICY_CLASS_ID, len(POLICY_CLASS_ID), ctypes.byref(self._class_name)
        )
        if hr < 0:
            self._close_com()
            raise OSError(f"WindowsCreateString failed: {hr & 0xFFFFFFFF:#x}")
        self._ptr = ctypes.c_void_p()
        for iid in POLICY_IIDS:
            guid = _guid(iid)
            hr = self._cb.RoGetActivationFactory(
                self._class_name, ctypes.byref(guid), ctypes.byref(self._ptr)
            )
            if hr >= 0 and self._ptr.value:
                self.iid = iid
                break
        if not self._ptr.value:
            self.close()
            raise OSError("AudioPolicyConfig activation failed")
        self._vtable = ctypes.cast(
            self._ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
        ).contents

    def _hstring(self, value: Optional[str]) -> ctypes.c_void_p:
        if value is None:
            return ctypes.c_void_p()
        handle = ctypes.c_void_p()
        hr = self._cb.WindowsCreateString(value, len(value), ctypes.byref(handle))
        if hr < 0:
            raise OSError(f"WindowsCreateString failed: {hr & 0xFFFFFFFF:#x}")
        return handle

    def set_route(self, pid: int, role: int, packed: Optional[str]) -> int:
        if not self._ptr.value:
            return 0x80004005  # E_FAIL
        handle = self._hstring(packed)
        try:
            fn = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
            )(self._vtable[25])
            return int(fn(self._ptr, int(pid), 0, int(role), handle)) & 0xFFFFFFFF
        finally:
            if handle.value:
                self._cb.WindowsDeleteString(handle)

    def set_roles(self, pid: int, packed: Optional[str]) -> list[int]:
        return [self.set_route(pid, role, packed) for role in ALL_ROLES]

    def close(self) -> None:
        if getattr(self, "_ptr", None) and self._ptr.value:
            try:
                release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(self._vtable[2])
                release(self._ptr)
            except Exception:
                pass
            self._ptr = ctypes.c_void_p()
        if getattr(self, "_class_name", None) and self._class_name.value:
            try:
                self._cb.WindowsDeleteString(self._class_name)
            except Exception:
                pass
            self._class_name = ctypes.c_void_p()
        self._close_com()

    def _close_com(self) -> None:
        if getattr(self, "_com_initialized", False):
            self._com_initialized = False
            try:
                import comtypes

                comtypes.CoUninitialize()
            except Exception:
                pass


# ------------------------------------------------------------------- Registry
class WindowsRouteRegistry:
    """Snapshot/restore per-app routes stored under the user's audio policy.

    Windows persists ``SetPersistedDefaultAudioEndpoint`` entries in
    ``HKCU\\Software\\Microsoft\\Multimedia\\Audio\\DefaultEndpoint``. Clearing
    through the policy API while the process is alive removes them, but a
    crashed/exited process leaves a stale route behind; this restores the exact
    previous values (or removes our injected values when there were none).
    """

    ROOT = r"Software\Microsoft\Multimedia\Audio\DefaultEndpoint"

    def _nt_path(self, exe_path: str) -> Optional[str]:
        if os.name != "nt":
            return None
        drive, rest = os.path.splitdrive(os.path.abspath(exe_path))
        if not drive:
            return None
        buf = ctypes.create_unicode_buffer(1024)
        if not ctypes.windll.kernel32.QueryDosDeviceW(drive, buf, 1024):
            return None
        return buf.value + rest

    _DEVICE_PREFIX = re.compile(r"^\\device\\harddiskvolume\d+", re.IGNORECASE)

    @classmethod
    def _path_key(cls, path: str, *, strip_device: bool) -> str:
        value = str(path).replace("/", "\\").lower()
        if strip_device:
            value = cls._DEVICE_PREFIX.sub("", value)
        return value

    def _find_subkeys(self, nt_path: str) -> list[str]:
        import winreg

        exact = self._path_key(nt_path, strip_device=False)
        stem = self._path_key(nt_path, strip_device=True)
        exact_matches: list[str] = []
        fallback_matches: list[str] = []
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.ROOT) as root:
                count = winreg.QueryInfoKey(root)[0]
                for index in range(count):
                    name = winreg.EnumKey(root, index)
                    try:
                        with winreg.OpenKey(root, name) as key:
                            default = winreg.QueryValueEx(key, "")[0]
                    except OSError:
                        continue
                    candidate = self._path_key(default, strip_device=False)
                    if candidate == exact:
                        exact_matches.append(name)
                    # Windows may keep an older \Device\HarddiskVolumeN prefix
                    # after enumeration order changes between boots.
                    elif self._path_key(default, strip_device=True) == stem:
                        fallback_matches.append(name)
        except FileNotFoundError:
            return []
        return exact_matches + fallback_matches

    def _find_subkey(self, nt_path: str) -> Optional[str]:
        matches = self._find_subkeys(nt_path)
        return matches[0] if matches else None

    def snapshot(self, exe_path: str) -> Optional[dict[str, Any]]:
        if os.name != "nt":
            return None
        import winreg

        nt_path = self._nt_path(exe_path)
        if nt_path is None:
            return None
        matches = self._find_subkeys(nt_path)
        if not matches:
            return None
        subkey = matches[0]
        values: dict[str, tuple[int, Any]] = {}
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, f"{self.ROOT}\\{subkey}", 0, winreg.KEY_READ
            ) as key:
                for index in range(winreg.QueryInfoKey(key)[1]):
                    name, value, kind = winreg.EnumValue(key, index)
                    if not name:
                        continue
                    values[name] = (kind, value)
        except OSError:
            return None
        return {
            "subkey": subkey,
            "subkeys": matches,
            "nt_path": nt_path,
            "values": values,
        }

    def _clear_values(self, winreg, subkey: str) -> None:
        path = f"{self.ROOT}\\{subkey}"
        try:
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_ALL_ACCESS
            )
        except FileNotFoundError:
            return
        with key:
            existing: list[str] = []
            index = 0
            while True:
                try:
                    name, _value, _kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                if name:
                    existing.append(name)
                index += 1
            for name in existing:
                try:
                    winreg.DeleteValue(key, name)
                except OSError:
                    pass

    def restore(self, exe_path: str, snapshot: Optional[dict[str, Any]]) -> None:
        if os.name != "nt":
            return
        import winreg

        nt_path = self._nt_path(exe_path)
        if nt_path is None:
            return
        matches = self._find_subkeys(nt_path)
        if snapshot:
            primary = snapshot.get("subkey")
            known = set(snapshot.get("subkeys") or ([primary] if primary else []))
        else:
            primary = matches[0] if matches else None
            known = set()
        # Routing under a renumbered volume can create a second key for the
        # same executable; drop keys that did not exist before we routed.
        for name in matches:
            if name in known:
                continue
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, f"{self.ROOT}\\{name}")
            except OSError:
                self._clear_values(winreg, name)
        if primary is None:
            primary = matches[0] if matches else None
        if primary is None:
            return
        self._clear_values(winreg, primary)
        path = f"{self.ROOT}\\{primary}"
        values = (snapshot or {}).get("values", {})
        if not values:
            return
        try:
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_ALL_ACCESS
            )
        except FileNotFoundError:
            return
        with key:
            for name, (kind, value) in values.items():
                try:
                    winreg.SetValueEx(key, name, 0, int(kind), value)
                except OSError:
                    log.exception("Could not restore audio route value %s", name)



# -------------------------------------------------------------- Default swap
class WindowsDefaultDeviceSwap:
    """Explicit opt-in fallback: temporarily make the cable the system default."""

    def __init__(self, target_device_name: str) -> None:
        self.target_device_name = target_device_name
        self._previous: dict[int, str] = {}
        self.engaged = False

    def _policy_config(self):
        import comtypes
        from pycaw.api.policyconfig import IPolicyConfig
        from pycaw.constants import CLSID_CPolicyConfigClient

        return comtypes.CoCreateInstance(
            CLSID_CPolicyConfigClient, IPolicyConfig, comtypes.CLSCTX_ALL
        )

    def _default_ids(self) -> dict[int, str]:
        return current_default_playback_ids()

    def engage(self) -> bool:
        import comtypes

        target = default_render_device_lookup(self.target_device_name)
        if not target:
            return False
        comtypes.CoInitialize()
        try:
            previous = self._default_ids()
            config = self._policy_config()
            configured = False
            for role in ALL_ROLES:
                try:
                    config.SetDefaultEndpoint(target, role)
                    configured = True
                except Exception:
                    log.exception("Default-device swap failed for role %s", role)
            if configured:
                self._previous = previous
                self.engaged = True
            return configured
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass

    def restore(self) -> None:
        if not self.engaged:
            return
        previous, self._previous = self._previous, {}
        self.engaged = False
        if not previous:
            return
        import comtypes

        comtypes.CoInitialize()
        try:
            config = self._policy_config()
            for role, device_id in previous.items():
                try:
                    config.SetDefaultEndpoint(device_id, role)
                except Exception:
                    log.exception("Could not restore default playback device for role %s", role)
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def current_default_playback_ids() -> dict[int, str]:
    """Return the current default render endpoint id for each role."""
    if os.name != "nt":
        return {}
    import comtypes
    from pycaw.constants import EDataFlow
    from pycaw.pycaw import AudioUtilities

    comtypes.CoInitialize()
    try:
        enumerator = AudioUtilities.GetDeviceEnumerator()
        ids: dict[int, str] = {}
        for role in ALL_ROLES:
            try:
                device = enumerator.GetDefaultAudioEndpoint(EDataFlow.eRender.value, role)
                ids[role] = AudioUtilities.CreateDevice(device).id
            except Exception:
                continue
        return ids
    finally:
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass


def default_render_device_lookup(name_substring: str) -> Optional[str]:
    """Return the active render endpoint id whose friendly name contains ``name_substring``."""
    if os.name != "nt":
        return None
    import comtypes
    from pycaw.constants import DEVICE_STATE, EDataFlow
    from pycaw.pycaw import AudioUtilities

    comtypes.CoInitialize()
    try:
        wanted = name_substring.lower()
        devices = AudioUtilities.GetAllDevices(
            data_flow=EDataFlow.eRender.value,
            device_state=DEVICE_STATE.ACTIVE.value,
        )
        for device in devices:
            if wanted in (device.FriendlyName or "").lower():
                return device.id
    finally:
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass
    return None


def preferred_physical_render_device_id(
    exclude_name: str = "", exclude_id: str = ""
) -> Optional[str]:
    """Best-effort physical output when the system default is the virtual cable."""
    if os.name != "nt":
        return None
    import comtypes
    from pycaw.constants import DEVICE_STATE, EDataFlow
    from pycaw.pycaw import AudioUtilities

    virtual_tokens = ("cable", "vb-audio", "steam streaming", "voicemeeter", "virtual")
    excluded = exclude_name.lower()
    preferred: list[str] = []
    others: list[str] = []
    comtypes.CoInitialize()
    try:
        devices = AudioUtilities.GetAllDevices(
            data_flow=EDataFlow.eRender.value,
            device_state=DEVICE_STATE.ACTIVE.value,
        )
        for device in devices:
            name = (device.FriendlyName or "").strip()
            lowered = name.lower()
            device_id = str(device.id or "")
            if not device_id.startswith("{0.0.0") or device_id == exclude_id:
                continue
            if (excluded and excluded in lowered) or any(tok in lowered for tok in virtual_tokens):
                continue
            if "headphone" in lowered or "speaker" in lowered:
                preferred.append(device_id)
            else:
                others.append(device_id)
        return (preferred or others or [None])[0]
    finally:
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass


# ----------------------------------------------------------- Process helpers
def default_process_tree(root_pid: int) -> list[int]:
    if os.name != "nt":
        return [int(root_pid)]
    import psutil

    try:
        root = psutil.Process(root_pid)
    except Exception:
        return []
    pids = [int(root_pid)]
    try:
        pids.extend(int(child.pid) for child in root.children(recursive=True))
    except Exception:
        pass
    return pids


def default_exe_lookup(pid: int) -> Optional[str]:
    if os.name != "nt":
        return None
    import psutil

    try:
        return psutil.Process(pid).exe()
    except Exception:
        return None


# -------------------------------------------------------------------- Routing
class ProcessTreeAudioRouter:
    """Route a game's process tree to the virtual cable while a session lives."""

    def __init__(
        self,
        root_pid: int,
        *,
        route_device_name: str = "CABLE-B Input",
        policy: Any = None,
        registry: Any = None,
        process_tree: Optional[Callable[[int], list[int]]] = None,
        exe_lookup: Optional[Callable[[int], Optional[str]]] = None,
        render_lookup: Optional[Callable[[str], Optional[str]]] = None,
        fallback_swap: Any = None,
        allow_default_swap: bool = False,
        poll_interval: float = 0.25,
        fallback_grace_seconds: float = 2.5,
        reassert_interval: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.root_pid = int(root_pid)
        self.route_device_name = route_device_name
        self.policy = policy
        self.registry = registry
        self.process_tree = process_tree or default_process_tree
        self.exe_lookup = exe_lookup or default_exe_lookup
        self.render_lookup = render_lookup or default_render_device_lookup
        self.fallback_swap = fallback_swap
        self.allow_default_swap = allow_default_swap
        self.poll_interval = poll_interval
        self.fallback_grace_seconds = fallback_grace_seconds
        self.reassert_interval = max(0.0, float(reassert_interval))
        self._clock = clock

        if self.registry is None and os.name == "nt":
            self.registry = WindowsRouteRegistry()
        if allow_default_swap and fallback_swap is None and os.name == "nt":
            self.fallback_swap = WindowsDefaultDeviceSwap(route_device_name)

        self._owns_policy = policy is None
        self._stop = threading.Event()
        self._state_lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._started_at: Optional[float] = None
        self._target_packed: Optional[str] = None
        self._target_missing = False
        self._routed: set[int] = set()
        self._touched: set[int] = set()
        self._last_asserted: dict[int, float] = {}
        self._backups: dict[str, Optional[dict[str, Any]]] = {}
        self._fallback_engaged = False
        self._fallback_failed = False
        self._cleaned = False

    # -------------------------------------------------------------- lifecycle
    def start(self) -> None:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._cleaned = False
            self._last_asserted.clear()
            self._started_at = self._clock()
            self._thread = threading.Thread(target=self._run, name="pw-audio-route", daemon=True)
            self._thread.start()

    def _ensure_policy(self) -> None:
        if self.policy is not None or not self._owns_policy or os.name != "nt":
            return
        try:
            self.policy = WindowsAudioPolicy()
        except Exception:
            log.warning("Per-app audio routing is unavailable on this machine", exc_info=True)
            self.policy = None

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if thread is None or not thread.is_alive():
            with self._state_lock:
                self._thread = None
        self._cleanup()

    def _run(self) -> None:
        # COM objects are apartment-bound; create, use and release the policy
        # on this one worker thread so it never crosses apartments.
        self._ensure_policy()
        try:
            while not self._stop.is_set():
                try:
                    self._tick()
                except Exception:
                    log.exception("Audio route tick failed")
                self._stop.wait(self.poll_interval)
        finally:
            self._cleanup()

    # ---------------------------------------------------------------- helpers
    def _resolve_target(self) -> None:
        try:
            device_id = self.render_lookup(self.route_device_name)
        except Exception:
            log.warning("Could not enumerate render endpoints", exc_info=True)
            device_id = None
        if device_id:
            self._target_packed = packed_device_id(device_id)
        else:
            self._target_missing = True
            log.warning("Virtual cable playback device %r was not found.", self.route_device_name)

    def _snapshot_exe(self, exe: str) -> None:
        if exe in self._backups:
            return
        try:
            self._backups[exe] = self.registry.snapshot(exe) if self.registry is not None else None
        except Exception:
            log.exception("Could not snapshot persisted audio route for %s", exe)
            self._backups[exe] = None

    def _clear_pid(self, pid: int) -> None:
        if self.policy is None:
            return
        for role in ALL_ROLES:
            try:
                self.policy.set_route(pid, role, None)
            except Exception:
                log.debug("Could not clear audio route for pid %s role %s", pid, role, exc_info=True)

    def _tick(self) -> None:
        if self._target_packed is None and not self._target_missing:
            self._resolve_target()

        tree = [int(pid) for pid in (self.process_tree(self.root_pid) or [])]
        if self.policy is not None and self._target_packed:
            for pid in tree:
                if pid in self._routed:
                    continue
                exe = self.exe_lookup(pid)
                if exe:
                    self._snapshot_exe(exe)
                try:
                    results = [self.policy.set_route(pid, role, self._target_packed) for role in ALL_ROLES]
                except Exception:
                    log.exception("set_route failed for pid %s", pid)
                    results = []
                    # A role may already have been applied before the error.
                    self._touched.add(pid)
                if any(result == S_OK for result in results):
                    self._touched.add(pid)
                if results and all(result == S_OK for result in results):
                    self._routed.add(pid)
                    self._last_asserted[pid] = self._clock()
                    log.info("Routed audio for pid %s to %s", pid, self.route_device_name)

            # Windows may accept (and persist) the per-app route before the game
            # opens its audio stream, then keep that existing stream on the old
            # default endpoint (often headphones) once the game starts playing.
            # Re-asserting the route after the stream exists moves it onto the
            # cable. This is harmless when the stream is already on the cable.
            if self._routed:
                now = self._clock()
                for pid in list(self._routed):
                    if pid not in tree:
                        continue
                    last = self._last_asserted.get(pid, float("-inf"))
                    if now - last < self.reassert_interval:
                        continue
                    try:
                        results = [
                            self.policy.set_route(pid, role, self._target_packed)
                            for role in ALL_ROLES
                        ]
                    except Exception:
                        log.debug("Could not re-assert audio route for pid %s", pid, exc_info=True)
                        continue
                    self._last_asserted[pid] = now
                    if not all(result == S_OK for result in results):
                        log.debug("Audio route re-assert for pid %s returned %r", pid, results)

        if self._routed or self._touched:
            alive = set(tree)
            for pid in list(self._routed | self._touched):
                if pid not in alive:
                    self._clear_pid(pid)
                    self._routed.discard(pid)
                    self._touched.discard(pid)
                    self._last_asserted.pop(pid, None)

        self._tick_fallback()

    def describe(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "rootPid": self.root_pid,
                "routed": sorted(self._routed),
                "touched": sorted(self._touched),
                "targetPacked": self._target_packed,
                "targetMissing": self._target_missing,
                "fallbackEngaged": self._fallback_engaged,
                "fallbackFailed": self._fallback_failed,
                "cleaned": self._cleaned,
            }

    def _tick_fallback(self) -> None:
        if not self.allow_default_swap:
            return
        if self.fallback_swap is None or self._fallback_engaged or self._fallback_failed:
            return
        if self._started_at is None:
            self._started_at = self._clock()
        if self._clock() - self._started_at < self.fallback_grace_seconds:
            return
        # If the per-app route already works there is no need to touch the
        # system default device.
        if self._routed:
            return
        try:
            self._fallback_engaged = bool(self.fallback_swap.engage())
        except Exception:
            log.exception("Default-device fallback failed")
            self._fallback_engaged = False
        if self._fallback_engaged:
            log.warning(
                "Per-app routing did not take effect; using opt-in default-device swap to %r.",
                self.route_device_name,
            )
        elif self.fallback_swap is not None and not self._target_packed:
            # Nothing to swap to; retrying will not help.
            self._fallback_failed = True

    def _cleanup(self) -> None:
        with self._state_lock:
            if self._cleaned:
                return
            self._cleaned = True
            for pid in list(self._routed | self._touched):
                self._clear_pid(pid)
            self._routed.clear()
            self._touched.clear()
            self._last_asserted.clear()
            if self.registry is not None:
                for exe, snapshot in list(self._backups.items()):
                    try:
                        self.registry.restore(exe, snapshot)
                    except Exception:
                        log.exception("Could not restore persisted audio route for %s", exe)
            self._backups.clear()
            if self._fallback_engaged and self.fallback_swap is not None:
                try:
                    self.fallback_swap.restore()
                except Exception:
                    log.exception("Could not restore default playback device")
            self._fallback_engaged = False
            policy, self.policy = self.policy, None
            owned, self._owns_policy = self._owns_policy, False
        if owned and policy is not None:
            try:
                policy.close()
            except Exception:
                log.debug("Failed to close audio policy", exc_info=True)


# --------------------------------------------------- Host isolation (Apollo)
def _normalized_exe(path: Any) -> str:
    try:
        return os.path.normcase(os.path.abspath(os.fspath(path)))
    except Exception:
        return os.path.normcase(str(path))


def default_game_pids(executable: Any) -> list[int]:
    """Return ``executable``'s live PIDs and their descendant processes."""
    if os.name != "nt":
        return []
    import psutil

    target = _normalized_exe(executable)
    roots: list[int] = []
    for proc in psutil.process_iter(["pid", "exe"]):
        try:
            exe = proc.info.get("exe")
            if not exe:
                exe = proc.exe()
            if exe and _normalized_exe(exe) == target:
                roots.append(int(proc.info["pid"]))
        except Exception:
            continue
    pids: set[int] = set(roots)
    for pid in roots:
        try:
            pids.update(int(child.pid) for child in psutil.Process(pid).children(recursive=True))
        except Exception:
            pass
    return sorted(pids)


class WindowsAudioSessionIndex:
    """Caches active render endpoints and enumerates their audio session PIDs.

    Creating pycaw ``AudioUtilities`` device wrappers reads every property on
    every endpoint and takes hundreds of milliseconds. The isolator only needs
    session process IDs, so it activates ``IAudioSessionManager2`` directly on
    an endpoint list that is refreshed every few seconds. Call from one COM
    apartment/thread.
    """

    def __init__(
        self,
        refresh_interval: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if os.name != "nt":
            raise RuntimeError("Windows audio sessions are only available on Windows.")
        self.refresh_interval = refresh_interval
        self._clock = clock
        self._managers: list[Any] = []
        self._refreshed_at = float("-inf")
        self._closed = False
        import comtypes

        comtypes.CoInitialize()
        self._com_initialized = True

    def _refresh(self) -> None:
        import comtypes
        from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
        from pycaw.constants import CLSID_MMDeviceEnumerator, DEVICE_STATE, EDataFlow
        from pycaw.pycaw import IAudioSessionManager2

        self._managers = []
        enumerator = comtypes.CoCreateInstance(
            CLSID_MMDeviceEnumerator,
            IMMDeviceEnumerator,
            comtypes.CLSCTX_INPROC_SERVER,
        )
        collection = enumerator.EnumAudioEndpoints(
            EDataFlow.eRender.value, DEVICE_STATE.ACTIVE.value
        )
        managers: list[Any] = []
        for index in range(collection.GetCount()):
            try:
                device = collection.Item(index)
                interface = device.Activate(
                    IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None
                )
                managers.append(interface.QueryInterface(IAudioSessionManager2))
            except Exception:
                continue
        self._managers = managers
        self._refreshed_at = self._clock()

    def pids(self) -> set[int]:
        if self._closed:
            return set()
        from pycaw.pycaw import IAudioSessionControl2

        if (
            not self._managers
            or self._clock() - self._refreshed_at >= self.refresh_interval
        ):
            self._refresh()
        pids: set[int] = set()
        for manager in self._managers:
            try:
                sessions = manager.GetSessionEnumerator()
                for index in range(sessions.GetCount()):
                    try:
                        control = sessions.GetSession(index)
                        if control is None:
                            continue
                        control2 = control.QueryInterface(IAudioSessionControl2)
                        pid = int(control2.GetProcessId())
                        if pid > 0:
                            pids.add(pid)
                    except Exception:
                        continue
            except Exception:
                continue
        return pids

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._managers = []
        if getattr(self, "_com_initialized", False):
            self._com_initialized = False
            try:
                import comtypes

                comtypes.CoUninitialize()
            except Exception:
                pass


def default_render_audio_session_pids() -> set[int]:
    """PIDs that currently own an audio session on any active render endpoint."""
    if os.name != "nt":
        return set()
    index = None
    try:
        index = WindowsAudioSessionIndex()
        return index.pids()
    except Exception:
        log.debug("Could not enumerate Windows audio sessions", exc_info=True)
        return set()
    finally:
        if index is not None:
            index.close()


class HostAudioIsolator:
    """Keep non-game PC audio off Apollo's temporary default audio sink.

    Apollo captures its system default loopback and, for the duration of a
    stream, makes its configured ``virtual_sink`` (the PocketWin cable) the
    default render device. Windows keeps existing streams on their old
    endpoint, but anything that starts playing while the stream is live lands
    in the cable as well. This worker pins every other audio-owning process to
    the physical playback device the user had before the stream started, so
    the phone only receives the launched game.
    """

    def __init__(
        self,
        game_executable: Any,
        *,
        route_device_name: str = "CABLE-B Input",
        target_device_name: str = "",
        policy: Any = None,
        registry: Any = None,
        game_pids: Optional[Callable[[Any], Iterable[int]]] = None,
        session_pids: Optional[Callable[[], Iterable[int]]] = None,
        exe_lookup: Optional[Callable[[int], Optional[str]]] = None,
        render_lookup: Optional[Callable[[str], Optional[str]]] = None,
        default_ids: Optional[Callable[[], dict[int, str]]] = None,
        physical_lookup: Optional[Callable[[str, str], Optional[str]]] = None,
        pid_alive: Optional[Callable[[int], bool]] = None,
        poll_interval: float = 0.25,
        reassert_interval: float = 1.0,
        launch_grace_seconds: float = 45.0,
        missing_game_grace_seconds: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.game_executable = os.fspath(game_executable)
        self.route_device_name = route_device_name
        self.target_device_name = target_device_name
        self.policy = policy
        self.registry = registry
        self._game_pids = game_pids or default_game_pids
        self._session_pids = session_pids
        self._session_index: Optional[WindowsAudioSessionIndex] = None
        self._exe_lookup = exe_lookup or default_exe_lookup
        self._render_lookup = render_lookup or default_render_device_lookup
        self._default_ids = default_ids or current_default_playback_ids
        self._physical_lookup = physical_lookup or preferred_physical_render_device_id
        if pid_alive is None:
            if os.name == "nt":
                def pid_alive(pid: int) -> bool:
                    import psutil

                    try:
                        return psutil.pid_exists(int(pid))
                    except Exception:
                        return False
            else:
                pid_alive = lambda pid: True  # noqa: E731
        self._pid_alive = pid_alive
        self.poll_interval = poll_interval
        self.reassert_interval = reassert_interval
        self.launch_grace_seconds = launch_grace_seconds
        self.missing_game_grace_seconds = missing_game_grace_seconds
        self._clock = clock

        self._owns_policy = policy is None
        self._stop = threading.Event()
        self._state_lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._started_at: Optional[float] = None
        self._target_packed: Optional[str] = None
        self._target_missing = False
        self._target_label = "physical playback device"
        self._game_target_packed: Optional[str] = None
        self._routed: set[int] = set()
        self._touched: set[int] = set()
        self._last_asserted: dict[int, float] = {}
        self._game_routed: set[int] = set()
        self._game_touched: set[int] = set()
        self._game_last_asserted: dict[int, float] = {}
        self._backups: dict[str, Optional[dict[str, Any]]] = {}
        self._seen_game = False
        self._game_missing_since: Optional[float] = None
        self._cleaned = False

    def start(self) -> None:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._cleaned = False
            self._last_asserted.clear()
            self._game_last_asserted.clear()
            self._started_at = self._clock()
            self._thread = threading.Thread(target=self._run, name="pw-host-audio-isolator", daemon=True)
            self._thread.start()

    def _ensure_policy(self) -> None:
        if self.policy is not None or not self._owns_policy or os.name != "nt":
            return
        try:
            self.policy = WindowsAudioPolicy()
        except Exception:
            log.warning("Host audio isolation is unavailable on this machine", exc_info=True)
            self.policy = None

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if thread is None or not thread.is_alive():
            with self._state_lock:
                self._thread = None
        self._cleanup()

    def _ensure_session_index(self) -> None:
        if self._session_pids is not None or self._session_index is not None or os.name != "nt":
            return
        try:
            self._session_index = WindowsAudioSessionIndex()
        except Exception:
            log.warning("Host audio session enumeration is unavailable on this machine", exc_info=True)
            self._session_index = None

    def _run(self) -> None:
        # COM objects must be used from the thread that created them.
        self._ensure_policy()
        self._ensure_session_index()
        try:
            while not self._stop.is_set():
                try:
                    self._tick()
                except Exception:
                    log.exception("Host audio isolation tick failed")
                self._stop.wait(self.poll_interval)
        finally:
            self._cleanup()

    # ---------------------------------------------------------------- helpers
    def _resolve_target(self) -> None:
        cable_id: Optional[str] = None
        try:
            cable_id = self._render_lookup(self.route_device_name)
        except Exception:
            log.warning("Could not resolve the game audio cable %r", self.route_device_name, exc_info=True)
        if cable_id:
            self._game_target_packed = packed_device_id(str(cable_id))
            # The game's persisted policy route is keyed to the cable, so its
            # audio moves to the cable even if it opened a stream before Apollo
            # switched the system default.
        device_id: Optional[str] = None
        try:
            if self.target_device_name:
                device_id = self._render_lookup(self.target_device_name)
            else:
                ids = self._default_ids() or {}
                candidates = [str(dev) for dev in ids.values() if dev and dev != cable_id]
                device_id = candidates[0] if candidates else None
                if not device_id:
                    device_id = self._physical_lookup(self.route_device_name, str(cable_id or ""))
        except Exception:
            log.warning("Could not resolve the physical playback device", exc_info=True)
            device_id = None
        if device_id:
            self._target_packed = packed_device_id(str(device_id))
            self._target_label = str(device_id)
        else:
            self._target_missing = True
            log.warning(
                "No physical playback device distinct from %r was found; host audio isolation is limited.",
                self.route_device_name,
            )

    def _game_pid_set(self) -> set[int]:
        try:
            return {int(pid) for pid in (self._game_pids(self.game_executable) or []) if int(pid) > 0}
        except Exception:
            log.debug("Could not enumerate game processes", exc_info=True)
            return set()

    def _session_pid_set(self) -> set[int]:
        try:
            if self._session_pids is not None:
                raw = self._session_pids()
            elif self._session_index is not None:
                raw = self._session_index.pids()
            else:
                raw = default_render_audio_session_pids()
            return {int(pid) for pid in (raw or []) if int(pid) > 0}
        except Exception:
            log.warning("Could not enumerate audio sessions", exc_info=True)
            return set()

    def _snapshot_exe(self, exe: str) -> None:
        if exe in self._backups:
            return
        try:
            self._backups[exe] = self.registry.snapshot(exe) if self.registry is not None else None
        except Exception:
            log.exception("Could not snapshot persisted audio route for %s", exe)
            self._backups[exe] = None

    def _clear_pid(self, pid: int) -> None:
        if self.policy is None:
            return
        for role in ALL_ROLES:
            try:
                self.policy.set_route(pid, role, None)
            except Exception:
                log.debug("Could not clear audio route for pid %s role %s", pid, role, exc_info=True)

    def _route_pid(self, pid: int, packed: str) -> bool:
        results: list[int] = []
        try:
            results = [self.policy.set_route(pid, role, packed) for role in ALL_ROLES]
        except Exception:
            log.exception("set_route failed for pid %s", pid)
            self._touched.add(pid)
            return False
        if any(result == S_OK for result in results):
            self._touched.add(pid)
        return bool(results) and all(result == S_OK for result in results)

    def _route_game_pid(self, pid: int, packed: str) -> bool:
        results: list[int] = []
        try:
            results = [self.policy.set_route(pid, role, packed) for role in ALL_ROLES]
        except Exception:
            log.exception("Game set_route failed for pid %s", pid)
            self._game_touched.add(pid)
            return False
        if any(result == S_OK for result in results):
            self._game_touched.add(pid)
        return bool(results) and all(result == S_OK for result in results)

    def _clear_game_pid(self, pid: int) -> None:
        if self.policy is None:
            return
        for role in ALL_ROLES:
            try:
                self.policy.set_route(pid, role, None)
            except Exception:
                log.debug("Could not clear game audio route for pid %s role %s", pid, role, exc_info=True)

    def _tick(self) -> None:
        now = self._clock()
        if self._target_packed is None and not self._target_missing:
            self._resolve_target()

        game_tree = self._game_pid_set()
        if game_tree:
            self._seen_game = True
            self._game_missing_since = None
        elif self._seen_game:
            if self._game_missing_since is None:
                self._game_missing_since = now
            elif now - self._game_missing_since >= self.missing_game_grace_seconds:
                self._stop.set()
                return
        elif self._started_at is not None and now - self._started_at >= self.launch_grace_seconds:
            log.info("Game %s never started; stopping host audio isolation.", self.game_executable)
            self._stop.set()
            return

        game_exe = _normalized_exe(self.game_executable)
        session_pids = self._session_pid_set()
        if self.policy is not None:
            # 1. Pin the game (and any launcher/child that plays its audio) to
            #    the cable explicitly; this also rescues streams opened before
            #    Apollo switched the default device.
            if self._game_target_packed:
                candidates = set(game_tree)
                for pid in session_pids:
                    if pid in candidates:
                        continue
                    exe = self._exe_lookup(pid)
                    if exe and _normalized_exe(exe) == game_exe:
                        candidates.add(pid)
                for pid in sorted(candidates):
                    if pid in self._game_routed:
                        last = self._game_last_asserted.get(pid, float("-inf"))
                        if now - last >= self.reassert_interval:
                            self._route_game_pid(pid, self._game_target_packed)
                            self._game_last_asserted[pid] = now
                        continue
                    if self._route_game_pid(pid, self._game_target_packed):
                        self._game_routed.add(pid)
                        self._game_last_asserted[pid] = now
                for pid in list(self._game_routed | self._game_touched):
                    if pid in candidates:
                        continue
                    if not self._pid_alive(pid):
                        self._clear_game_pid(pid)
                        self._game_routed.discard(pid)
                        self._game_touched.discard(pid)
                        self._game_last_asserted.pop(pid, None)

            # 2. Pin every other audio-owning process to the physical output.
            if self._target_packed:
                for pid in sorted(session_pids):
                    if pid in game_tree or pid in self._game_routed:
                        continue
                    exe = self._exe_lookup(pid)
                    if exe and _normalized_exe(exe) == game_exe:
                        continue
                    if pid in self._routed:
                        last = self._last_asserted.get(pid, float("-inf"))
                        if now - last >= self.reassert_interval:
                            self._route_pid(pid, self._target_packed)
                            self._last_asserted[pid] = now
                        continue
                    if exe:
                        self._snapshot_exe(exe)
                    if self._route_pid(pid, self._target_packed):
                        self._routed.add(pid)
                        self._last_asserted[pid] = now
                        log.info(
                            "Isolated non-game audio for pid %s (%s) -> %s",
                            pid,
                            exe or "unknown",
                            self._target_label,
                        )

                for pid in list(self._routed | self._touched):
                    if pid in session_pids:
                        continue
                    if not self._pid_alive(pid):
                        self._clear_pid(pid)
                        self._routed.discard(pid)
                        self._touched.discard(pid)
                        self._last_asserted.pop(pid, None)
                        # _clear_pid may have re-added the PID to _touched; forget it.
                        self._touched.discard(pid)

    def _cleanup(self) -> None:
        with self._state_lock:
            if self._cleaned:
                return
            self._cleaned = True
            if self.policy is not None:
                for pid in list(self._routed | self._touched):
                    self._clear_pid(pid)
                for pid in list(self._game_routed | self._game_touched):
                    self._clear_game_pid(pid)
            self._routed.clear()
            self._touched.clear()
            self._last_asserted.clear()
            self._game_routed.clear()
            self._game_touched.clear()
            self._game_last_asserted.clear()
            if self.registry is not None:
                for exe, snapshot in list(self._backups.items()):
                    try:
                        self.registry.restore(exe, snapshot)
                    except Exception:
                        log.exception("Could not restore persisted audio route for %s", exe)
            self._backups.clear()
            index, self._session_index = self._session_index, None
            policy, self.policy = self.policy, None
            owned, self._owns_policy = self._owns_policy, False
        if index is not None:
            try:
                index.close()
            except Exception:
                log.debug("Failed to close audio session index", exc_info=True)
        if owned and policy is not None:
            try:
                policy.close()
            except Exception:
                log.debug("Failed to close audio policy", exc_info=True)

    def describe(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "gameExecutable": self.game_executable,
                "seenGame": self._seen_game,
                "routed": sorted(self._routed),
                "touched": sorted(self._touched),
                "gameRouted": sorted(self._game_routed),
                "gameTouched": sorted(self._game_touched),
                "targetPacked": self._target_packed,
                "gameTargetPacked": self._game_target_packed,
                "targetMissing": self._target_missing,
                "cleaned": self._cleaned,
            }


# -------------------------------------------------------------------- Capture
@dataclass(frozen=True)
class CaptureDevice:
    index: int
    name: str
    host_api: str
    sample_rate: int
    channels: int


def resolve_capture_device(name_substring: str) -> Optional[CaptureDevice]:
    """Find a recording endpoint by name, preferring WASAPI for native format."""
    import sounddevice as sd

    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    wanted = name_substring.lower()
    matches: list[tuple[int, int, Any, str]] = []
    for index, info in enumerate(devices):
        if int(info.get("max_input_channels", 0)) < 1:
            continue
        if wanted not in str(info.get("name", "")).lower():
            continue
        api_name = ""
        try:
            api_name = str(hostapis[int(info["hostapi"])]["name"])
        except Exception:
            pass
        matches.append((0 if "wasapi" in api_name.lower() else 1, index, info, api_name))
    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1]))
    _rank, index, info, api_name = matches[0]
    channels = max(1, min(2, int(info["max_input_channels"])))
    sample_rate = int(round(float(info["default_samplerate"])))
    return CaptureDevice(
        index=index,
        name=str(info["name"]),
        host_api=api_name,
        sample_rate=sample_rate,
        channels=channels,
    )


def default_stream_factory(device: CaptureDevice, callback):
    import sounddevice as sd

    return sd.InputStream(
        device=device.index,
        channels=device.channels,
        samplerate=device.sample_rate,
        dtype="int16",
        blocksize=max(1, device.sample_rate // 50),
        callback=callback,
    )


class PcmChunker:
    """Split arbitrary PCM blocks into fixed-size aligned s16le frames."""

    def __init__(self, frame_bytes: int, frames_per_chunk: int) -> None:
        if frame_bytes < 1 or frames_per_chunk < 1:
            raise ValueError("frame_bytes and frames_per_chunk must be positive")
        self.chunk_bytes = frame_bytes * frames_per_chunk
        self._buffer = bytearray()

    def feed(self, pcm: bytes) -> list[bytes]:
        self._buffer.extend(pcm)
        out: list[bytes] = []
        while len(self._buffer) >= self.chunk_bytes:
            out.append(bytes(self._buffer[: self.chunk_bytes]))
            del self._buffer[: self.chunk_bytes]
        return out


class BoundedChunkQueue:
    """Small thread-safe queue that drops the oldest chunk when full."""

    def __init__(self, max_chunks: int) -> None:
        self.max_chunks = max(1, int(max_chunks))
        self.dropped = 0
        self._items: deque[bytes] = deque()
        self._condition = threading.Condition()

    def push(self, chunk: bytes) -> None:
        with self._condition:
            if len(self._items) >= self.max_chunks:
                self._items.popleft()
                self.dropped += 1
            self._items.append(chunk)
            self._condition.notify()

    def pop(self, timeout: float) -> Optional[bytes]:
        with self._condition:
            if not self._items:
                self._condition.wait(timeout)
            if self._items:
                return self._items.popleft()
            return None

    def close(self) -> None:
        with self._condition:
            self._items.clear()
            self._condition.notify_all()


class _NullRouter:
    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


class VirtualCableAudioCapture:
    """Capture a virtual cable endpoint and route the game tree into it."""

    def __init__(
        self,
        game_pid: int,
        *,
        capture_device_name: str = "CABLE-B Output",
        playback_device_name: str = "CABLE-B Input",
        allow_default_swap: bool = False,
        jitter_chunks: int = 8,
        fallback_grace_seconds: float = 2.5,
        device_resolver: Optional[Callable[[str], Optional[CaptureDevice]]] = None,
        stream_factory: Optional[Callable[[CaptureDevice, Any], Any]] = None,
        router_factory: Optional[Callable[[int], Any]] = None,
    ) -> None:
        self.game_pid = int(game_pid)
        self.capture_device_name = capture_device_name
        self.playback_device_name = playback_device_name
        self.allow_default_swap = allow_default_swap
        self.jitter_chunks = max(1, int(jitter_chunks))
        self.fallback_grace_seconds = fallback_grace_seconds
        self.device: Optional[CaptureDevice] = None
        self.dropped_chunks = 0
        self._stop = threading.Event()
        self._router: Any = None
        self._lock = threading.Lock()
        self._device_resolver = device_resolver or resolve_capture_device
        self._stream_factory = stream_factory or default_stream_factory
        self._router_factory = router_factory

    def describe(self) -> dict[str, Any]:
        with self._lock:
            router = self._router
        device = self.device
        return {
            "device": device.__dict__.copy() if device is not None else None,
            "droppedChunks": self.dropped_chunks,
            "router": (
                router.describe()
                if router is not None and hasattr(router, "describe")
                else None
            ),
        }

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            router = self._router
        if router is not None:
            try:
                router.stop()
            except Exception:
                log.exception("Failed to stop audio router")

    def _make_router(self) -> Any:
        if self._router_factory is not None:
            router = self._router_factory(self.game_pid)
            return router if router is not None else _NullRouter()
        if os.name != "nt":
            return _NullRouter()
        return ProcessTreeAudioRouter(
            self.game_pid,
            route_device_name=self.playback_device_name,
            allow_default_swap=self.allow_default_swap,
            fallback_grace_seconds=self.fallback_grace_seconds,
        )

    def start(self, on_chunk: Callable[[int, int, bytes], None], stop_event: threading.Event) -> None:
        if stop_event.is_set() or self._stop.is_set():
            return
        com_initialized = False
        if os.name == "nt":
            # PortAudio's WASAPI backend needs COM initialized on the calling
            # thread; a fresh worker thread otherwise fails to start streams.
            try:
                import comtypes

                comtypes.CoInitialize()
                com_initialized = True
            except Exception:
                log.exception("Could not initialize COM for audio capture thread")
        try:
            self._start_stream(on_chunk, stop_event)
        finally:
            if com_initialized:
                try:
                    import comtypes

                    comtypes.CoUninitialize()
                except Exception:
                    pass

    def _start_stream(
        self, on_chunk: Callable[[int, int, bytes], None], stop_event: threading.Event
    ) -> None:
        try:
            device = self._device_resolver(self.capture_device_name)
        except Exception:
            log.exception("Could not resolve capture device %r", self.capture_device_name)
            device = None
        if device is None:
            log.warning("Audio capture device %r was not found.", self.capture_device_name)
            return
        self.device = device
        if self._stop.is_set():
            return

        queue = BoundedChunkQueue(self.jitter_chunks)
        chunker = PcmChunker(device.channels * 2, max(1, device.sample_rate // 50))
        callback_error_logged = False

        def callback(indata, frames, time_info, status) -> None:
            nonlocal callback_error_logged
            if self._stop.is_set():
                return
            try:
                data = indata if isinstance(indata, (bytes, bytearray)) else indata.tobytes()
                queue.push(bytes(data))
            except Exception:
                if not callback_error_logged:
                    callback_error_logged = True
                    log.exception("Audio capture callback failed")

        stream = None
        router = None
        try:
            stream = self._stream_factory(device, callback)
            stream.start()
            router = self._make_router()
            with self._lock:
                self._router = router
            router.start()
            while not self._stop.is_set() and not stop_event.is_set():
                chunk = queue.pop(0.1)
                if chunk is None:
                    continue
                for pcm in chunker.feed(chunk):
                    if self._stop.is_set() or stop_event.is_set():
                        break
                    on_chunk(device.sample_rate, device.channels, pcm)
        finally:
            self._stop.set()
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            if router is not None:
                try:
                    router.stop()
                except Exception:
                    log.exception("Failed to stop audio router")
            with self._lock:
                self._router = None
            queue.close()


def create_audio_factory(config: Any) -> Optional[Callable[[int], VirtualCableAudioCapture]]:
    """Build a per-session audio capture factory for the bridge stack."""
    if os.name != "nt" or not bool(getattr(config, "audio_enabled", True)):
        return None

    def factory(pid: int) -> VirtualCableAudioCapture:
        return VirtualCableAudioCapture(
            pid,
            capture_device_name=config.audio_capture_device,
            playback_device_name=config.audio_playback_device,
            allow_default_swap=config.audio_allow_default_swap,
            jitter_chunks=config.audio_jitter_chunks,
            fallback_grace_seconds=config.audio_fallback_grace_seconds,
        )

    return factory


def create_host_audio_isolator(config: Any, game: Any) -> Optional[HostAudioIsolator]:
    """Build the non-game audio isolator for an Apollo-streamed catalog game."""
    if os.name != "nt" or not bool(getattr(config, "audio_enabled", True)):
        return None
    if not bool(getattr(config, "audio_isolate_host", True)):
        return None
    executable = getattr(game, "executable", None)
    if executable is None:
        return None
    return HostAudioIsolator(
        executable,
        route_device_name=config.audio_playback_device,
        target_device_name=str(getattr(config, "audio_host_device", "") or ""),
    )
