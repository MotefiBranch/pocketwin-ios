#!/usr/bin/env python3
"""Interactive QMP control for a headless PocketWin VM: screenshot, press keys, type text.

The scheduled `vm_driver.py --send/--type` is good for a known timeline, but OOBE, bugchecks and
game windows need look-then-act. QMP allows only one client at a time, so when using this the QEMU
process must be started directly (run-qemu.ps1) rather than under vm_driver.py.

Examples:
  python tools/qmp_ctl.py --shot shots/a.png
  python tools/qmp_ctl.py --key ret --shot shots/b.png
  python tools/qmp_ctl.py --key shift+f10 --type "type C:\\Windows\\Panther\\setuperr.log" --key ret
"""
import argparse
import sys
import time

import qcode
from vm_driver import QMP


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=4444)
    ap.add_argument("--shot", help="write a screendump to this path (performed last)")
    ap.add_argument("--key", action="append", default=[], help="chord, e.g. ret or shift+f10 (repeatable)")
    ap.add_argument("--type", action="append", default=[], help="text to type (repeatable)")
    ap.add_argument(
        "--script",
        help="ordered actions separated by ';' - e.g. \"key:esc; key:meta_l+r; sleep:2; type:cmd; key:ret\"",
    )
    ap.add_argument("--wait", type=float, default=0.0, help="seconds to sleep before acting")
    ap.add_argument("--move", help="absolute pointer move to X,Y (needs usb-tablet in the VM)")
    ap.add_argument("--click", help="absolute left click at X,Y (needs usb-tablet in the VM)")
    ap.add_argument("--drag", help="press-drag-release from x1,y1 to x2,y2 (touch-style swipe)")
    ap.add_argument("--screen", default="1024x768", help="guest resolution for pointer scaling")
    ap.add_argument("--delay", type=float, default=0.8, help="seconds between actions")
    ap.add_argument("--status", action="store_true", help="print guest run state")
    args = ap.parse_args()

    if not (args.key or args.type or args.shot or args.status or args.script
            or args.move or args.click):
        ap.error("nothing to do: pass --shot, --key, --type, --script, --move, --click or --status")

    try:
        q = QMP(args.port)
    except OSError as exc:
        print(f"[qmp] cannot connect on {args.port}: {exc}", file=sys.stderr)
        return 1

    if args.wait:
        print(f"[qmp] waiting {args.wait}s")
        time.sleep(args.wait)

    if args.status:
        print(f"[qmp] status={q.cmd('query-status')}")

    if args.script:
        for raw in [s.strip() for s in args.script.split(";") if s.strip()]:
            kind, _, value = raw.partition(":")
            kind = kind.strip().lower()
            if kind == "key":
                qcode.send_chord(q, value.strip())
                print(f"[qmp] key {value.strip()}")
            elif kind == "type":
                n = qcode.type_text(q, value)
                print(f"[qmp] typed {n} chars")
            elif kind == "sleep":
                secs = float(value.strip() or 1)
                print(f"[qmp] sleep {secs}s")
                time.sleep(secs)
                continue
            else:
                raise SystemExit(f"unknown script action {kind!r} (use key:/type:/sleep:)")
            time.sleep(args.delay)

    for chord in args.key:
        qcode.send_chord(q, chord)
        print(f"[qmp] key {chord}")
        time.sleep(args.delay)

    if args.move or args.click or args.drag:
        try:
            width, height = (int(v) for v in args.screen.lower().split("x"))
        except ValueError:
            raise SystemExit("--screen must look like 1024x768")

        def pointer_to(target):
            x, y = (int(v) for v in target.split(","))
            # usb-tablet reports absolute coordinates on a 0..32767 scale across the screen.
            ax = int(round(x * 32767 / max(1, width - 1)))
            ay = int(round(y * 32767 / max(1, height - 1)))
            q.cmd("input-send-event", events=[
                {"type": "abs", "data": {"axis": "x", "value": ax}},
                {"type": "abs", "data": {"axis": "y", "value": ay}},
            ])
            print(f"[qmp] pointer -> {x},{y}")

        if args.move:
            pointer_to(args.move)
            time.sleep(args.delay)
        if args.click:
            pointer_to(args.click)
            time.sleep(0.3)
            # Press and release must be separate events with a real hold between them. Batched
            # together, Windows sees the pair as a hover and the button never fires.
            q.cmd("input-send-event", events=[
                {"type": "btn", "data": {"down": True, "button": "left"}},
            ])
            time.sleep(0.15)
            q.cmd("input-send-event", events=[
                {"type": "btn", "data": {"down": False, "button": "left"}},
            ])
            print(f"[qmp] click {args.click}")
            time.sleep(args.delay)

        if args.drag:
            parts = args.drag.replace(" ", "").split(",")
            if len(parts) != 4:
                raise SystemExit("--drag must be x1,y1,x2,y2")
            x1, y1, x2, y2 = (int(v) for v in parts)

            def send_abs(x, y):
                ax = int(round(x * 32767 / max(1, width - 1)))
                ay = int(round(y * 32767 / max(1, height - 1)))
                q.cmd("input-send-event", events=[
                    {"type": "abs", "data": {"axis": "x", "value": ax}},
                    {"type": "abs", "data": {"axis": "y", "value": ay}},
                ])

            # A swipe has to look like a held drag: move to the start, press, walk across in
            # steps (games sample intermediate positions for gesture recognition), then release.
            send_abs(x1, y1)
            time.sleep(0.3)
            q.cmd("input-send-event", events=[
                {"type": "btn", "data": {"down": True, "button": "left"}},
            ])
            steps = 12
            for i in range(1, steps + 1):
                send_abs(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps)
                time.sleep(0.04)
            time.sleep(0.1)
            q.cmd("input-send-event", events=[
                {"type": "btn", "data": {"down": False, "button": "left"}},
            ])
            print(f"[qmp] drag {x1},{y1} -> {x2},{y2}")
            time.sleep(args.delay)

    for text in args.type:
        n = qcode.type_text(q, text)
        print(f"[qmp] typed {n} chars")
        time.sleep(args.delay)

    if args.shot:
        # format=png matters: QEMU's default screendump is uncompressed PPM, which is a multi-MB
        # file with a .png name that vision tools refuse to read.
        q.cmd("screendump", filename=args.shot, format="png")
        print(f"[qmp] shot -> {args.shot}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
