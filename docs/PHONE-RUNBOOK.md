# PocketWin on iPhone — runbook

Target device: iPhone on iOS 17.4+ (StikDebug requirement) with Developer Mode enabled. Verified
against iOS 18.6.2.

## What you need

| Item | Where |
| --- | --- |
| Unsigned IPA, ~44 MB | `artifacts/PocketWin-unsigned.ipa` (or the `PocketWin-unsigned-ipa` CI artifact) |
| Windows base image, ~5.8 GB | `H:\pw-build\vhdx5\pocketwin-base.qcow2` |
| a game folder, optional | `H:\pw-build\shared\Games\NetoriPhone` (imported size 514 MB) |
| iLoader | PC, signed in with your Apple ID |
| StikDebug | App Store, on the phone |

Free Apple IDs sign for 7 days and allow a limited number of sideloaded apps; an Apple Developer
account removes the expiry.

## 1. Sign and install

1. Open iLoader, drag `artifacts/PocketWin-unsigned.ipa` in.
2. Sign it with your Apple ID (iLoader handles the certificate/profile).
3. Install to the connected device over USB, then trust the developer profile on the phone under
   Settings > General > VPN & Device Management.

## 2. Get the Windows image onto the phone

The IPA deliberately does **not** bundle Windows — the image is big and environment-specific. Choose
one path:

- **Files app over SMB** (fastest): on the PC share `H:\pw-build\vhdx5` with Windows file sharing;
  on the phone open Files > Browse > Connect to Server > `smb://<pc-ip>`, sign in, then copy
  `pocketwin-base.qcow2` into `On My iPhone > PocketWin > System`.
- **Apple Devices / iTunes file sharing**: select the device > File Sharing > PocketWin, add
  `pocketwin-base.qcow2`, then move it into `System` there (or import it in-app, next step).

The app looks for exactly `Documents/System/pocketwin-base.qcow2`.

## 3. Confirm the image

Open PocketWin > Setup. It should read **"pocketwin-base.qcow2 Installed"**. If it says "Base Image
Not Found", use **Import** and pick the file from wherever you copied it — the app copies it into
`System` for you.

## 4. Add a game (optional)

Copy a game folder into `On My iPhone > PocketWin > Games`. The library rescans that directory and
detects the executable, so no manifest editing is needed on the phone. Removing a game folder removes
its entry on the next scan.

## 5. Enable JIT — required

The VM refuses to start without an active JIT (`VMPreflight` returns `blockedJIT`). The app drives
this for you: tap **Enable JIT**, which opens

```
stikjit://enable-jit?bundle-id=com.pocketwin.app
```

StikDebug attaches as a debugger and hands over the JIT entitlement. Accept the prompt, wait for
StikDebug to report success, then return to PocketWin. JIT must be re-enabled **every** time the app
is relaunched — iOS does not persist it.

## 6. Boot the VM

From the library, launch the game entry. The guest boots its Windows desktop and `PocketWinShell`
starts the game you selected. First boot on the phone is expected to take several minutes; later
boots are faster.

## 7. Expect this, for now

Verified gaps, so they are not mistaken for failures:

- **No touch input yet.** `PocketWinQEMUHost.m` only calls `qemu_init` / `qemu_main_loop`; nothing
  forwards taps or swipes into the guest. Video renders, input does not. Wiring touch to QEMU's
  input API is the next piece of work.
- **The guest is 1024x768 landscape**, so a portrait phone game letterboxes. The device build should
  set the guest display to the phone's aspect so games fill the screen.
- **No phone-side WebDAV share**, so games are imported by copying files rather than streaming from
  a host share.
- **Software rendering only.** No GPU passthrough path exists, so Unity renders through WARP. On the
  PC that measured **217 fps** at 1024x768 (`tools/warp_bench.exe`); the phone's number has not been
  measured yet — run the same binary inside the guest to get it.
