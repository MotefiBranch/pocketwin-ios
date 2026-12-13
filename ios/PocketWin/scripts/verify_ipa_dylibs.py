#!/usr/bin/env python3
"""Fail the build when an embedded binary links a framework the app does not ship.

dyld resolves @rpath dependencies before main() runs, so a single missing framework turns the app
into a tap-and-instantly-exit icon with no crash dialog and no log the user can act on. The macOS
crash report names it plainly:

    termination: {namespace: DYLD, indicator: "Library missing",
                  reasons: ["Library not loaded: @rpath/usbredirparser.1.framework/usbredirparser.1"]}

That is exactly what happened when prepare_qemu_project.py pruned usb-1.0.0, usbredirhost.1 and
usbredirparser.1 while keeping spice-client-glib-2.0.8, which links all three. This check reads the
Mach-O load commands directly (LC_LOAD_DYLIB and friends) instead of grepping strings, so it reports
real dependencies and nothing else.

Usage:
    python3 verify_ipa_dylibs.py <path to PocketWin.app or to an extracted Payload/PocketWin.app>
"""

import os
import struct
import sys

LC_REQ_DYLD = 0x80000000
LOAD_COMMANDS = {
    0x0C: "LC_LOAD_DYLIB",
    0x18 | LC_REQ_DYLD: "LC_LOAD_WEAK_DYLIB",
    0x1F | LC_REQ_DYLD: "LC_REEXPORT_DYLIB",
    0x23 | LC_REQ_DYLD: "LC_LOAD_UPWARD_DYLIB",
}
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
MH_MAGIC_64 = 0xFEEDFACF
MH_CIGAM_64 = 0xCFFAEDFE
MH_MAGIC = 0xFEEDFACE

# Resolved by the OS, not by the app bundle.
SYSTEM_PREFIXES = ("/usr/lib/", "/System/")


def read_dylibs(data):
    """Return every dylib path this Mach-O (or fat Mach-O) requests."""
    if len(data) < 8:
        return []
    magic_be = struct.unpack(">I", data[:4])[0]
    offsets = [(0, len(data))]
    if magic_be in (FAT_MAGIC, FAT_MAGIC_64):
        nfat = struct.unpack(">I", data[4:8])[0]
        offsets = []
        wide = magic_be == FAT_MAGIC_64
        entry = 32 if wide else 20
        for i in range(nfat):
            base = 8 + i * entry
            if base + entry > len(data):
                break
            if wide:
                _, _, off, size, _, _ = struct.unpack(">iiQQII", data[base:base + entry])
            else:
                _, _, off, size, _ = struct.unpack(">iiIII", data[base:base + entry])
            offsets.append((off, size))

    out = []
    for off, size in offsets:
        chunk = data[off:off + size]
        if len(chunk) < 32:
            continue
        magic = struct.unpack("<I", chunk[:4])[0]
        if magic not in (MH_MAGIC_64, MH_MAGIC):
            magic = struct.unpack(">I", chunk[:4])[0]
            if magic not in (MH_MAGIC_64, MH_MAGIC):
                continue
        is64 = magic == MH_MAGIC_64
        header = 32 if is64 else 28
        ncmds = struct.unpack("<I", chunk[16:20])[0]
        p = header
        for _ in range(ncmds):
            if p + 8 > len(chunk):
                break
            cmd, cmdsize = struct.unpack("<II", chunk[p:p + 8])
            if cmdsize < 8:
                break
            if cmd in LOAD_COMMANDS:
                str_off = struct.unpack("<I", chunk[p + 8:p + 12])[0]
                start = p + str_off
                end = chunk.find(b"\x00", start)
                if end == -1:
                    end = p + cmdsize
                out.append(chunk[start:end].decode("utf-8", "replace"))
            p += cmdsize
    return out


def macho_files(app):
    """The main executable plus every Mach-O under Frameworks/."""
    names = []
    exe = os.path.join(app, infer_exe(app))
    if os.path.isfile(exe):
        names.append(exe)
    fw = os.path.join(app, "Frameworks")
    if os.path.isdir(fw):
        for entry in sorted(os.listdir(fw)):
            path = os.path.join(fw, entry)
            if entry.endswith(".framework"):
                stem = entry[: -len(".framework")]
                cand = os.path.join(path, stem)
                if os.path.isfile(cand):
                    names.append(cand)
            elif os.path.isfile(path) and (entry.endswith(".dylib") or "." in entry):
                names.append(path)
    return names


def infer_exe(app):
    base = os.path.basename(app.rstrip("/\\"))
    return base[: -len(".app")] if base.endswith(".app") else base


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    app = argv[1].rstrip("/\\")
    if not os.path.isdir(app):
        print(f"FAIL: not a directory: {app}")
        return 2

    root_frameworks = os.path.join(app, "Frameworks")
    missing = []
    checked = 0
    for binary in macho_files(app):
        try:
            data = open(binary, "rb").read()
        except OSError as exc:
            print(f"skip (unreadable): {binary}: {exc}")
            continue
        for dep in read_dylibs(data):
            checked += 1
            if dep.startswith(SYSTEM_PREFIXES):
                continue
            if dep.startswith("@rpath/"):
                rel = dep[len("@rpath/"):]
            elif dep.startswith("@executable_path/"):
                rel = dep[len("@executable_path/"):]
            elif dep.startswith("@loader_path/"):
                rel = os.path.relpath(
                    os.path.join(os.path.dirname(binary), dep[len("@loader_path/"):]), app
                )
            elif dep.startswith("/"):
                # An absolute path outside the system is a hard failure on device.
                missing.append((binary, dep, "absolute path"))
                continue
            else:
                continue
            target = os.path.join(root_frameworks, rel)
            if not os.path.exists(target) and not os.path.exists(os.path.join(app, rel)):
                missing.append((binary, dep, target))

    print(f"checked {checked} load commands across {len(macho_files(app))} binaries")
    if missing:
        print(f"\nFAIL: {len(missing)} unresolved dependencies")
        for binary, dep, why in missing:
            print(f"  {os.path.basename(binary)} needs {dep}")
            print(f"      not found at {why}")
        return 1
    print("OK: every embedded @rpath dependency resolves inside the bundle")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
