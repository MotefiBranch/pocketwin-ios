import glob
import os
import shutil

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
    # usb-1.0.0 / usbredirhost / usbredirparser must NOT be skipped: spice-client-glib-2.0.8 links
    # all three, and dyld aborts at launch with "Library not loaded: @rpath/usbredirparser.1.framework"
    # before main() runs. Stripping USB redirection requires rebuilding spice-client-glib, not
    # deleting the frameworks it depends on.
    "JailbreakInterposer.framework",
    "Hypervisor.framework",
    "dxmt-native.framework",
    "vulkan_kosmickrisp.framework",
}
# Frameworks directly referenced at link time by CocoaSpiceNoUsb / GStreamer plugins;
# all other kept Sysroot frameworks (including GLESv2/EGL/qemu-x86_64-softmmu) are embedded only (link: false).
DIRECT_LINK_FRAMEWORKS = {
    "glib-2.0.0.framework",
    "gio-2.0.0.framework",
    "gobject-2.0.0.framework",
    "gmodule-2.0.0.framework",
    "gthread-2.0.0.framework",
    "intl.8.framework",
    "iconv.2.framework",
    "ffi.8.framework",
    "json-glib-1.0.0.framework",
    "spice-client-glib-2.0.8.framework",
    "spice-server.1.framework",
    "pixman-1.0.framework",
    "jpeg.62.framework",
    "png16.16.framework",
    "zstd.1.framework",
    "opus.0.framework",
    "ssl.1.1.framework",
    "crypto.1.1.framework",
    "gpg-error.0.framework",
    "gcrypt.20.framework",
    "slirp.0.framework",
    "phodav-3.0.0.framework",
    "soup-3.0.0.framework",
    "gstreamer-1.0.0.framework",
    "gstapp-1.0.0.framework",
    "gstaudio-1.0.0.framework",
    "gstbase-1.0.0.framework",
    "gstcontroller-1.0.0.framework",
    "gstfft-1.0.0.framework",
    "gstnet-1.0.0.framework",
    "gstpbutils-1.0.0.framework",
    "gstriff-1.0.0.framework",
    "gstrtp-1.0.0.framework",
    "gstsdp-1.0.0.framework",
    "gsttag-1.0.0.framework",
    "gstvideo-1.0.0.framework",
    "gstrtsp-1.0.0.framework",
    "gstallocators-1.0.0.framework",
    "gstcheck-1.0.0.framework",
}
# GStreamer plugin static archives (not the core libraries which are linked as .frameworks above)
GST_PLUGIN_NAMES = {
    "libgstautodetect.a",
    "libgstaudiotestsrc.a",
    "libgstvideoconvert.a",
    "libgstaudioconvert.a",
    "libgstvideoscale.a",
    "libgstvolume.a",
    "libgstcoreelements.a",
    "libgstvideorate.a",
    "libgstjpeg.a",
    "libgstaudioresample.a",
    "libgstplayback.a",
    "libgstadder.a",
    "libgstaudiorate.a",
    "libgstvideofilter.a",
    "libgstapp.a",
    "libgstgio.a",
    "libgsttypefindfunctions.a",
    "libgstvideotestsrc.a",
    "libgstosxaudio.a",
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
    dep_lines = []
    for fw in frameworks:
        dep_lines.append(f"      - framework: Sysroot/Frameworks/{fw}")
        dep_lines.append("        embed: true")
        if fw not in DIRECT_LINK_FRAMEWORKS:
            dep_lines.append("        link: false")

    gst_libs = []
    for dirpath, _, filenames in os.walk(LIB_DIR):
        for fn in filenames:
            if fn in GST_PLUGIN_NAMES:
                gst_libs.append(os.path.join(dirpath, fn))
    gst_libs.sort()
    if not gst_libs:
        raise RuntimeError(f"Expected GStreamer plugin archives under {LIB_DIR}, found none!")

    ld_lines = []
    for lib_path in gst_libs:
        rel = os.path.relpath(lib_path, ROOT).replace("\\", "/")
        ld_lines.append(f'          - "$(PROJECT_DIR)/{rel}"')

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
