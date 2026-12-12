# PocketWin

**PocketWin** is a Spark / RPGMPlayer-style iOS game library and QEMU emulator frontend paired with an ultra-stripped Windows guest OS kit (`Tiny10` / `Windows 10 IoT LTSC`) that replaces `explorer.exe` with a barebones launcher (`PocketWinShell.exe`) to run `game.exe` directly—built especially for Unity and indie Windows games.

## Key Features
- **Barebones Windows Shell Replacement (`windows-os-builder/`)**: Strips bloat (`explorer.exe`, Edge, Defender, Update, Store, Telemetry) while keeping Win32 GUI, DirectX 9/11, OpenGL, Audio, WoW64, and WebDAV (`Z:\`).
- **Library-First iOS UI (`ios/PocketWin/`)**: Import `.zip` archives or folders into persistent storage (`Files > On My iPhone > PocketWin > Games`), configure per-game Unity flags (`-force-d3d11`, `-force-glcore`, custom CLI args, resolution, RAM), and launch with one tap.
- **Persistent Shared Folder (`Z:\`)**: Built-in `Network.framework` WebDAV bridge exposing `Documents/Shared` and `Documents/Games` to both iOS Files and the Windows guest.
- **StikDebug JIT Integration**: Uses `csops(CS_DEBUGGED)` detection and `stikdebug://enable-jit?bundle-id=...` deep-link activation for non-jailbroken iOS 17.4–26+.
- **GitHub Actions CI (`.github/workflows/`)**: Builds `PocketWin-unsigned.ipa` on `macos-latest` for SideStore/AltStore sideloading (preserving `get-task-allow`) and compiles/tests `PocketWinShell.exe` on `windows-latest`.
