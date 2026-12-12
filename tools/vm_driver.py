#!/usr/bin/env python3
"""Headless QEMU driver for the PocketWin guest: drive installs/runs and capture screendumps.

Why this exists: the guest runs on a machine with no visible display for the agent, so progress has
to be observable. QMP gives us status, screendump gives us pixels, and a tiny pure-stdlib PPM->PNG
converter makes those pixels inspectable.

Usage:
  python tools/vm_driver.py --mode install --minutes 45
  python tools/vm_driver.py --mode run --minutes 10 --press-key-after 0
"""
import argparse
import json
import pathlib
import socket
import struct
import subprocess
import sys
import time
import zlib

import qcode

REPO = pathlib.Path(__file__).resolve().parent.parent
RUNNER = REPO / "windows-os-builder" / "scripts" / "run-qemu.ps1"
SHOTS = pathlib.Path("H:/pw-build/shots")


class QMP:
    def __init__(self, port: int, timeout: float = 30.0):
        deadline = time.time() + timeout
        while True:
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
                break
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(0.5)
        self.fh = self.sock.makefile("rwb")
        self._read()  # QMP greeting
        self.cmd("qmp_capabilities")

    def _read(self):
        line = self.fh.readline()
        if not line:
            raise EOFError("QMP connection closed")
        return json.loads(line)

    def cmd(self, name: str, **arguments):
        message = {"execute": name}
        if arguments:
            message["arguments"] = arguments
        self.fh.write((json.dumps(message) + "\n").encode())
        self.fh.flush()
        while True:
            reply = self._read()
            if "event" in reply:
                continue
            if "error" in reply:
                raise RuntimeError(reply["error"])
            return reply.get("return")

    def close(self):
        try:
            self.fh.close()
            self.sock.close()
        except OSError:
            pass


def ppm_to_png(ppm_path: pathlib.Path, png_path: pathlib.Path) -> None:
    data = ppm_path.read_bytes()
    if not data.startswith(b"P6"):
        raise ValueError(f"{ppm_path} is not a binary PPM")
    tokens, offset = [], 2
    while len(tokens) < 3:
        while data[offset : offset + 1].isspace():
            offset += 1
        if data[offset : offset + 1] == b"#":
            offset = data.index(b"\n", offset) + 1
            continue
        start = offset
        while not data[offset : offset + 1].isspace():
            offset += 1
        tokens.append(int(data[start:offset]))
    offset += 1  # single whitespace after maxval
    width, height, _maxval = tokens
    pixels = data[offset : offset + width * height * 3]
    raw = b"".join(
        b"\x00" + pixels[y * width * 3 : (y + 1) * width * 3] for y in range(height)
    )

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 6))
    png += chunk(b"IEND", b"")
    png_path.write_bytes(png)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["install", "run"], default="run")
    ap.add_argument("--disk", default="H:\\pw-build\\pocketwin-base.qcow2")
    ap.add_argument("--iso", default="H:\\pw-build\\pocketwin-stripped.iso")
    ap.add_argument("--iso2", default="", help="extra CD-ROM (answer-file media)")
    ap.add_argument("--memory", type=int, default=4096)
    ap.add_argument("--cpus", type=int, default=4)
    ap.add_argument("--accel", default="whpx")
    ap.add_argument("--machine", default="q35", choices=["pc", "q35"])
    ap.add_argument("--vga", default="std", choices=["std", "qxl", "virtio", "none"])
    ap.add_argument("--no-nic", action="store_true")
    ap.add_argument("--qmp-port", type=int, default=4444)
    ap.add_argument("--minutes", type=float, default=30)
    ap.add_argument("--shot-interval", type=float, default=30)
    ap.add_argument("--press-key-after", type=float, default=-1,
                    help="seconds after QMP connect to send Space (accepts the CD boot prompt)")
    ap.add_argument("--send", action="append", default=[], metavar="SECS:CHORD",
                    help="press a chord at this elapsed time, e.g. 150:shift+f10 (repeatable)")
    ap.add_argument("--type", action="append", default=[], metavar="SECS:TEXT",
                    help="type text into the guest at this elapsed time (repeatable)")
    args = ap.parse_args()

    SHOTS.mkdir(parents=True, exist_ok=True)
    ps = [
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(RUNNER),
        "-Mode", args.mode, "-Disk", args.disk, "-Iso", args.iso,
        "-MemoryMB", str(args.memory), "-Cpus", str(args.cpus), "-Accel", args.accel,
        "-Machine", args.machine, "-Vga", args.vga,
        "-Display", "none", "-QmpPort", str(args.qmp_port),
    ]
    if args.no_nic:
        ps.append("-NoNic")
    if args.iso2:
        ps += ["-Iso2", args.iso2]
    print("[driver] launching:", " ".join(ps), flush=True)
    proc = subprocess.Popen(ps, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    qmp = None
    try:
        qmp = QMP(args.qmp_port)
        print("[driver] QMP connected", flush=True)
    except Exception as exc:
        print(f"[driver] QMP unavailable ({exc}); watching process only", flush=True)

    started = time.time()
    deadline = started + args.minutes * 60
    key_sent = args.press_key_after < 0
    shot_index = 0
    last_shot = 0.0

    def parse_schedule(values):
        """'SECS:payload' -> list of (seconds, payload) sorted by time."""
        out = []
        for raw in values:
            secs, _, payload = raw.partition(":")
            out.append((float(secs), payload))
        return sorted(out)

    sends = parse_schedule(args.send)
    types = parse_schedule(args.type)

    while time.time() < deadline:
        if proc.poll() is not None:
            print(f"[driver] qemu exited with code {proc.returncode}", flush=True)
            break
        elapsed = time.time() - started

        if not key_sent and elapsed >= args.press_key_after and qmp:
            try:
                qmp.cmd("send-key", keys=[{"type": "qcode", "data": "spc"}])
                print(f"[driver] t={elapsed:.0f}s sent SPACE (accept CD boot prompt)", flush=True)
            except Exception as exc:
                print(f"[driver] send-key failed: {exc}", flush=True)
            key_sent = True

        if qmp:
            while sends and elapsed >= sends[0][0]:
                _, chord = sends.pop(0)
                try:
                    qcode.send_chord(qmp, chord)
                    print(f"[driver] t={elapsed:.0f}s sent chord {chord}", flush=True)
                except Exception as exc:
                    print(f"[driver] send_chord {chord} failed: {exc}", flush=True)
            while types and elapsed >= types[0][0]:
                _, text = types.pop(0)
                try:
                    n = qcode.type_text(qmp, text)
                    print(f"[driver] t={elapsed:.0f}s typed {n} chars", flush=True)
                except Exception as exc:
                    print(f"[driver] type failed: {exc}", flush=True)

        if qmp and elapsed - last_shot >= args.shot_interval:
            last_shot = elapsed
            shot_index += 1
            ppm = SHOTS / f"shot-{shot_index:03d}.ppm"
            png = SHOTS / f"shot-{shot_index:03d}.png"
            try:
                status = qmp.cmd("query-status")
                qmp.cmd("screendump", filename=str(ppm).replace("\\", "/"))
                ppm_to_png(ppm, png)
                ppm.unlink(missing_ok=True)
                size_mb = pathlib.Path(args.disk).stat().st_size / (1024 * 1024)
                print(
                    f"[driver] t={elapsed:5.0f}s status={status.get('status')} "
                    f"disk={size_mb:.0f}MB shot={png.name}",
                    flush=True,
                )
            except Exception as exc:
                print(f"[driver] screendump failed: {exc}", flush=True)

        time.sleep(2)

    if qmp:
        try:
            qmp.cmd("quit")
        except Exception:
            pass
        qmp.close()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.terminate()
    tail = (proc.stdout.read() or "") if proc.stdout else ""
    if tail.strip():
        print("[driver] qemu output:\n" + tail[-2000:], flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
