"""Register (or remove) the PocketWin Next on-demand bridge and wake tasks.

Tasks created:

* ``PocketWinNextBridge`` - no trigger; runs ``pythonw -m pocketwin_bridge
  serve ...`` in the signed-in desktop session when asked by the wake helper.
* ``PocketWinNextWake`` - starts at logon; runs the tiny ``pocketwin_bridge
  wake`` HTTP listener that the iPhone calls when Play cannot reach the main
  bridge, then launches the bridge task above.

Usage (from the bridge directory)::

    python tools\\install_wake_tasks.py --root "G:\\XLibrary"
    python tools\\install_wake_tasks.py --uninstall

Registration uses ``schtasks.exe /create /xml`` so the tasks behave like the
existing PocketWin scheduled tasks (interactive user, no execution limit).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

BRIDGE_TASK = "PocketWinNextBridge"
WAKE_TASK = "PocketWinNextWake"
STATE_NAME = "wake_tasks.json"


def _data_dir() -> Path:
    override = os.environ.get("POCKETWIN_DATA_DIR")
    if override:
        return Path(override).expanduser()
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "PocketWin"
    return Path.home() / ".pocketwin"


def _pythonw(explicit: Optional[str]) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    exe = Path(sys.executable).resolve()
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def _current_sid() -> str:
    completed = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        text=True,
        timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    text = (completed.stdout or "").strip()
    if completed.returncode != 0 or not text:
        raise RuntimeError("Could not determine the current Windows user SID.")
    # "DOMAIN\user","S-1-5-21-..."
    parts = [p.strip().strip('"') for p in text.split(",")]
    sid = parts[-1]
    if not sid.upper().startswith("S-"):
        raise RuntimeError("whoami returned an unexpected SID.")
    return sid


def _quote_arg(value: str) -> str:
    # Task Scheduler has no argv splitting on quotes beyond Windows rules; keep
    # simple quoted arguments for paths with spaces.
    if not value or any(ch.isspace() for ch in value) or '"' in value:
        return '"' + value.replace('"', '\\"') + '"'
    return value


def _task_xml(
    *,
    description: str,
    sid: str,
    command: str,
    arguments: str,
    working_dir: str,
    logon_trigger: bool,
) -> str:
    trigger = ""
    if logon_trigger:
        trigger = (
            "<Triggers><LogonTrigger><Enabled>true</Enabled>"
            f"<UserId>{escape(sid)}</UserId><Delay>PT5S</Delay>"
            "</LogonTrigger></Triggers>"
        )
    else:
        trigger = "<Triggers />"
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{escape(description)}</Description>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(sid)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
  </Settings>
  {trigger}
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(working_dir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _run(args: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _register(task_name: str, xml: str) -> tuple[bool, str]:
    handle, path = tempfile.mkstemp(prefix="pw-task-", suffix=".xml")
    os.close(handle)
    try:
        Path(path).write_text(xml, encoding="utf-16")
        completed = _run(["schtasks.exe", "/create", "/tn", task_name, "/xml", path, "/f"])
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    detail = (completed.stderr or completed.stdout or "").strip()
    return completed.returncode == 0, detail


def _unregister(task_name: str) -> None:
    _run(["schtasks.exe", "/end", "/tn", task_name])
    completed = _run(["schtasks.exe", "/delete", "/tn", task_name, "/f"])
    detail = (completed.stderr or completed.stdout or "").strip()
    if completed.returncode == 0:
        print(f"Removed {task_name}")
    elif "cannot find" in detail.lower() or "does not exist" in detail.lower():
        print(f"{task_name} was not registered")
    else:
        print(f"Could not remove {task_name}: {detail}")


def _start(task_name: str) -> bool:
    completed = _run(["schtasks.exe", "/run", "/tn", task_name])
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        print(f"Could not start {task_name}: {detail}")
        return False
    return True


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", action="append", default=[], help="Game library root passed to `serve --root`")
    parser.add_argument("--config", default=None, help="bridge.json passed to `serve --config`")
    parser.add_argument("--bridge-port", type=int, default=9780)
    parser.add_argument("--wake-port", type=int, default=9781)
    parser.add_argument("--python", default=None, help="Path to pythonw.exe (defaults to current interpreter)")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--no-start", action="store_true", help="Register tasks but do not start the wake helper now")
    args = parser.parse_args(argv)

    if args.uninstall:
        _unregister(WAKE_TASK)
        _unregister(BRIDGE_TASK)
        return 0

    bridge_dir = Path(__file__).resolve().parent.parent
    data_dir = Path(args.data_dir).expanduser() if args.data_dir else _data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    state_path = data_dir / STATE_NAME
    state: dict = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}

    roots = [str(Path(r).expanduser().resolve()) for r in args.root] or list(state.get("roots") or [])
    config = str(Path(args.config).expanduser().resolve()) if args.config else state.get("config")
    if not roots and not config:
        print(
            "No library root configured yet. Re-run with --root \"G:\\XLibrary\" "
            "(the same --root/--config you use for `pocketwin_bridge serve`).",
            file=sys.stderr,
        )
        return 2

    pythonw = _pythonw(args.python)
    sid = _current_sid()
    log_dir = data_dir

    serve_parts = [_quote_arg(str(pythonw)), "-X", "utf8", "-m", "pocketwin_bridge", "serve"]
    if config:
        serve_parts += ["--config", _quote_arg(str(Path(config).expanduser()))]
    for root in roots:
        serve_parts += ["--root", _quote_arg(root)]
    if args.bridge_port:
        serve_parts += ["--api-port", str(args.bridge_port)]
    serve_parts += ["--log-file", _quote_arg(str(log_dir / "bridge.log"))]
    bridge_args = " ".join(serve_parts[1:])

    wake_parts = [
        _quote_arg(str(pythonw)),
        "-X",
        "utf8",
        "-m",
        "pocketwin_bridge",
        "wake",
    ]
    if config:
        wake_parts += ["--config", _quote_arg(config)]
    wake_parts += [
        "--port",
        str(args.wake_port),
        "--bridge-port",
        str(args.bridge_port),
        "--bridge-task",
        BRIDGE_TASK,
        "--log-file",
        _quote_arg(str(log_dir / "wake.log")),
    ]
    wake_args = " ".join(wake_parts[1:])

    ok_bridge, detail_bridge = _register(
        BRIDGE_TASK,
        _task_xml(
            description="On-demand PocketWin Next bridge (started by the PocketWinNextWake helper)",
            sid=sid,
            command=str(pythonw),
            arguments=bridge_args,
            working_dir=str(bridge_dir),
            logon_trigger=False,
        ),
    )
    if not ok_bridge:
        print(f"Could not register {BRIDGE_TASK}: {detail_bridge}", file=sys.stderr)
        return 1
    print(f"Registered {BRIDGE_TASK}")

    ok_wake, detail_wake = _register(
        WAKE_TASK,
        _task_xml(
            description="PocketWin Next wake helper (starts the bridge when the iPhone asks)",
            sid=sid,
            command=str(pythonw),
            arguments=wake_args,
            working_dir=str(bridge_dir),
            logon_trigger=True,
        ),
    )
    if not ok_wake:
        print(f"Could not register {WAKE_TASK}: {detail_wake}", file=sys.stderr)
        return 1
    print(f"Registered {WAKE_TASK}")

    state.update(
        {
            "roots": roots,
            "config": config,
            "bridgePort": args.bridge_port,
            "wakePort": args.wake_port,
            "pythonw": str(pythonw),
            "bridgeDir": str(bridge_dir),
        }
    )
    state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")

    if not args.no_start:
        # Restart the helper so a changed port/token/path takes effect at once.
        _run(["schtasks.exe", "/end", "/tn", WAKE_TASK])
        if not _start(WAKE_TASK):
            return 1
        print(f"Started {WAKE_TASK} on port {args.wake_port}")
    print("Done. Press Play in PocketWin even when the main bridge is not running.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
