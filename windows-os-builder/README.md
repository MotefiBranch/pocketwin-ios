# PocketWin Windows Guest OS Builder

This directory builds the ultra-barebones Windows guest image (`pocketwin-base.qcow2`) that runs inside PocketWin's embedded QEMU engine on iOS.

## What Gets Stripped vs. Preserved
- **Stripped**: `explorer.exe` desktop shell, Start Menu, Search, Edge, Defender, Windows Update, Store/Appx, OneDrive, Cortana, Telemetry, Print Spooler, Themes/Aero, Recovery partition.
- **Preserved**: Win32 GUI/Windowing (`win32k`), DirectX 9/10/11, OpenGL, WASAPI/DirectSound Audio, WoW64 (32-bit + 64-bit Unity support), `WebClient` (for mounting PocketWin's shared folder as `Z:\`).
- **Shell Replacement**: `HKLM\...\Winlogon\Shell` is set to `C:\PocketWin\PocketWinShell.exe`, which waits for `Z:\_launch.json` from the iOS app and executes `game.exe` directly.

## Build Steps (On Windows PC)
1. **Compile `PocketWinShell.exe`** (or download from GitHub Actions `build-win-shell`):
   ```bat
   vcvars64.bat
   cl /std:c++17 /EHsc /O2 /Fe:windows-os-builder\shell\PocketWinShell.exe windows-os-builder\shell\PocketWinShell.cpp windows-os-builder\shell\LaunchManifest.cpp user32.lib advapi32.lib
   ```
2. *(Optional)* Place offline installers inside `windows-os-builder\runtimes\`:
   - `VC_redist.x64.exe` & `VC_redist.x86.exe`
   - Extracted DirectX June 2010 runtime (`DXSETUP.exe` + `.cab` files)
   - `spice-guest-tools.exe`
3. **Strip your Tiny10 x64 or Windows 10 IoT LTSC x64 ISO**:
   ```powershell
   .\windows-os-builder\scripts\strip-offline-wim.ps1 -IsoPath "C:\ISOs\tiny10_x64.iso"
   ```
   *(You can also load `presets\ntlite-pocketwin-preset.xml` in NTLite for deeper component removal.)*
4. **Install into a compact QCOW2**:
   - Create a 20 GB dynamic disk: `qemu-img create -f qcow2 pocketwin-base.qcow2 20G`
   - Boot the stripped ISO + `autounattend.xml` once in QEMU on PC; after `post-strip.ps1` finishes, reboot once to confirm `PocketWinShell.exe` launches directly with no desktop.
   - Shut down cleanly, optionally shrink with `qemu-img convert -O qcow2 -c pocketwin-base.qcow2 pocketwin-base-compressed.qcow2`.
   - Transfer `pocketwin-base.qcow2` to your iPhone inside `On My iPhone > PocketWin > System > pocketwin-base.qcow2`.
