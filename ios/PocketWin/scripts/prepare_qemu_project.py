import glob
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SYSROOT = os.path.join(ROOT, "Sysroot")
FRAMEWORKS_DIR = os.path.join(SYSROOT, "Frameworks")
LIB_DIR = os.path.join(SYSROOT, "lib")
TEMPLATE = os.path.join(ROOT, "project-qemu.template.yml")
OUT_SPEC = os.path.join(ROOT, "project-qemu.yml")

KEEP_QEMU_FRAMEWORKS = {
    "qemu-x86_64-softmmu.framework",
    "qemu-img.framework",
}
SKIP_FRAMEWORKS = {
    "usb-1.0.0.framework",
    "usbredirhost.1.framework",
    "usbredirparser.1.framework",
    "JailbreakInterposer.framework",
    "Hypervisor.framework",
    "dxmt-native.framework",
    "vulkan_kosmickrisp.framework",
}

def prune_sysroot():
    if not os.path.isdir(FRAMEWORKS_DIR):
        raise RuntimeError(f"Missing Sysroot Frameworks directory: {FRAMEWORKS_DIR}")
    for name in sorted(os.listdir(FRAMEWORKS_DIR)):
        full = os.path.join(FRAMEWORKS_DIR, name)
        if not name.endswith(".framework"):
            continue
        if name.startswith("qemu-") and name not in KEEP_QEMU_FRAMEWORKS:
            shutil.rmtree(full, ignore_errors=True)
            continue
        if name in SKIP_FRAMEWORKS:
            shutil.rmtree(full, ignore_errors=True)

def generate_spec():
    frameworks = sorted(
        f for f in os.listdir(FRAMEWORKS_DIR)
        if f.endswith(".framework") and os.path.isdir(os.path.join(FRAMEWORKS_DIR, f))
    )
    # qemu-x86_64-softmmu is loaded dynamically via dlopen at runtime, so embed it without direct link errors if static/bundle
    dep_lines = []
    for fw in frameworks:
        is_dlopen_only = fw in KEEP_QEMU_FRAMEWORKS
        dep_lines.append(f"      - framework: Sysroot/Frameworks/{fw}")
        dep_lines.append("        embed: true")
        if is_dlopen_only:
            dep_lines.append("        link: false")

    gst_libs = sorted(glob.glob(os.path.join(LIB_DIR, "libgst*.a")))
    ld_lines = []
    for lib_path in gst_libs:
        lib_file = os.path.basename(lib_path)
        ld_lines.append(f'          - "$(PROJECT_DIR)/Sysroot/lib/{lib_file}"')

    with open(TEMPLATE, "r", encoding="utf-8") as f:
        text = f.read()

    text = text.replace("      # __SYSROOT_DEPS__", "\n".join(dep_lines))
    text = text.replace("          # __SYSROOT_LDFLAGS__", "\n".join(ld_lines) if ld_lines else "")

    with open(OUT_SPEC, "w", encoding="utf-8") as f:
        f.write(text)

    print(f"Generated {OUT_SPEC} with {len(frameworks)} frameworks and {len(gst_libs)} GStreamer static plugins.")

if __name__ == "__main__":
    prune_sysroot()
    generate_spec()
