# PocketWin Next

A clean, GPU-only rendition of PocketWin. The Windows PC keeps the games, GPU,
F95/LewdCorner sessions, image cache and metadata. The iPhone is the screen:
a calm cover library, a real detail page, and Play launches the exact PC game
you tapped.

**The original `ios/` and `wifi-gpu-bridge/` projects are not modified by
anything in this folder.** This is a side-by-side build so both can be compared
and run independently.

## What exists today

| Area | Status |
| --- | --- |
| PC catalog: scan folders, stable IDs, titles/engine, launch and stop by ID | Done |
| Authenticated bridge API with a pairing token | Done |
| F95 adapter: search, thread parsing, encrypted session, cookie import | Done |
| LewdCorner adapter: account-free search, thread parsing, gallery fallback, Cloudflare-challenge handling and browser-cookie import | Done |
| Text precedence: F95 first, LewdCorner fills gaps | Done |
| Image pipeline: bounded download, EXIF strip, resize to JPEG thumb/display, local cache | Done |
| Manual match overrides, alternative candidates, validation | Done |
| Non-blocking metadata for the phone, stale-while-refresh, last-good-page retention | Done |
| Fresh iOS app: setup, cover library, detail page, description Read more, genres/tags, gallery viewer, sources, manual match, settings | Done |
| PWG2 game stream: launch-by-ID session, client-area capture, phone stream screen, pause/stop | Backend smoke-tested on Windows with *Post Nut Calamity* (1280×720, 30 fps, disconnect keeps game, Stop Game stops it); real-phone test pending |
| Phone input: pointer, click, wheel, look trackpad, keyboard text, lock mouse/keyboard to the game, release on every exit path | Done in code and accepted by a live Windows session; physical PC mouse/keyboard + phone-IPC gate test pending |
| Audio: per-game process-tree routing to a virtual cable, native-format WASAPI capture, PWG2 PCM chunks, bounded phone jitter buffer (max 350 ms lead) | Verified on Windows with *Post Nut Calamity* via `windows_gate.py --audio` (44.1 kHz stereo, route and defaults restored); real-phone test pending |
| Custom touch layouts: per-game profiles stored separately from the library, key/chord/mouse/wheel/D-pad/joystick/trackpad widgets, live layout editor with move/resize/opacity/undo/presets/export/import, and a *Post Nut Calamity* preset | Implemented; simulator/device test pending |
| Hide the game on the PC while streaming: layered alpha-1 window + `PrintWindow` capture, restored on disconnect/close | Verified on Windows with *Post Nut Calamity* via `windows_gate.py --hide-on-pc` (streaming frames live, invisible on desktop, hit-testable, style restored); real-phone test pending |
| Lock mouse & keyboard to the game: foreground + `ClipCursor` to the game client on phone input, toggle from the stream top bar; leave focus and clip on unlock/disconnect | Verified on Windows via `windows_gate.py --input-lock` combined with `--hide-on-pc --audio` (clicks/keys reach hidden game, unlock restores focus/clip, disconnect releases); real-phone test pending |
| Attach to a game already running on the PC (manually started or surviving a bridge restart) instead of spawning a duplicate hidden window | Verified on Windows: launch reported the existing PID and streamed its visible window; 137 bridge tests pass |

The iOS target contains no QEMU, CocoaSpice, JIT/StikDebug, base image, or
WebDAV code. It only knows the PocketWin Next bridge API.

## Layout

```
pocketwin-next/
├── bridge/                     # Python PC companion
│   ├── pocketwin_bridge/
│   │   ├── api.py              # HTTP API + bearer-token auth
│   │   ├── catalog.py          # find games, launch/attach by opaque ID
│   │   ├── processes.py        # find an existing game process to attach to
│   │   ├── metadata_service.py # precedence, overrides, SQLite cache
│   │   ├── sources/xenforo.py  # F95 + LewdCorner parsers/adapters
│   │   ├── images.py           # safe image fetch + JPEG re-encode + cache
│   │   ├── f95_session.py      # F95 login + F95/LewdCorner browser-cookie import (PC only)
│   │   ├── secret_vault.py     # Windows DPAPI-protected session blob
│   │   ├── protocol.py         # PWG2 packet/frame/audio wire format
│   │   ├── audio.py            # Per-app audio routing, virtual-cable capture, PCM chunking
│   │   ├── input.py            # Phone input validation + held-state tracking
│   │   ├── session.py          # Streaming session, capture loop, teardown
│   │   ├── stream_server.py    # Authenticated PWG2 TCP server + bounded queues
│   │   ├── windows_backend.py  # Windows window discovery, capture/encode, SendInput
│   │   ├── status.py           # Launch/waiting status frames
│   │   └── main.py             # `serve`, `login-f95`, `import-cookies`, `list`, `refresh`
│   ├── tests/                  # 146 fixture-backed tests
│   ├── bridge.example.json
│   ├── start_bridge.bat
│   └── requirements.txt
└── ios/PocketWinNext/          # New iOS app (XcodeGen)
    ├── project.yml
    ├── PocketWinNext/          # SwiftUI sources
    └── PocketWinNextTests/
```

## 1. Run the PC bridge

Requires Python 3.11+ on Windows. `requirements.txt` includes OpenCV
(`opencv-python-headless`) for fast frame resizing/JPEG encoding; the bridge
falls back to Pillow if it is not installed.

```powershell
cd pocketwin-next\bridge
python -m pip install -r requirements.txt
copy bridge.example.json bridge.json
# Edit bridge.json: set libraryRoots to your folder-of-games folder(s)
python -m pocketwin_bridge serve --config bridge.json
```

Or pass folders directly without a config file:

```powershell
python -m pocketwin_bridge serve --root "G:\XLibrary"
# Single executable instead of a folder:
python -m pocketwin_bridge serve --game "G:\XLibrary\Some Game\Game.exe"
```

On start the bridge prints its LAN addresses and pairing token, for example:

```
PocketWin Next bridge is running
  API          http://0.0.0.0:9780/api/v1
  LAN          http://192.168.0.11:9780/api/v1
  Game stream  PWG2 on TCP port 9777
  Pairing token <random token>
```

Enter the **LAN address** and **token** in the iPhone app. Use the Tailscale
address instead if the PC is reached over Tailscale. Keep `bridge.json` and
the token private.

`libraryRoots` is a folder that contains one subfolder per game. Each game
folder can be a Unity build (direct or nested in a subfolder) or any folder
with a primary `.exe`. Crash handlers, uninstallers, redistributables and
`_CommonRedist` are skipped. `games` adds individual executables. Game IDs are
stable hashes of the executable path; the phone never sends file paths.

### Useful bridge commands

```powershell
python -m pocketwin_bridge list --root "G:\XLibrary"
python -m pocketwin_bridge refresh --root "G:\XLibrary" "Post Nut Calamity"
```

## 2. F95 sign-in (stays on the PC)

LewdCorner works with **no credentials**. F95 usually needs a session, so the
bridge does not claim F95 content until you sign in there.

Preferred: interactive login.

```powershell
python -m pocketwin_bridge login-f95
```

The username/password are submitted to the normal F95 login form, and only the
resulting `f95zone.to` cookies are saved, protected with Windows DPAPI. The
password is never stored. If F95 responds with a captcha, two-step check or
other challenge, the command fails closed and saves nothing.

For sites/challenges that block automated form login, sign in normally in a
browser on the PC, export a **Netscape `cookies.txt`** for `f95zone.to`, and
run:

```powershell
python -m pocketwin_bridge import-cookies C:\path\to\cookies.txt --source f95
```

Only F95-domain cookies are kept; everything else in the file is discarded.
Delete `%LOCALAPPDATA%\PocketWin\f95_session.bin` (or run login again) to
reset the session.

Unattended setups can set `POCKETWIN_F95_USERNAME` and
`POCKETWIN_F95_PASSWORD` for the process environment only; they are never
written to logs or config.

Without a session, games still get LewdCorner descriptions and galleries when
LewdCorner is reachable; the detail page reports that F95 is waiting for
sign-in.

### LewdCorner and Cloudflare

LewdCorner needs **no account**, but it is behind Cloudflare. On some
networks, automated requests (and even headless browsers) receive a
"Just a moment…" browser challenge instead of the page. The bridge detects
that challenge and reports **"blocked"** with an explanation — it never calls
a blocked page "no match".

If your PC gets that challenge:

1. Open `lewdcorner.com` in a normal browser on the PC and let the check finish.
2. Export a Netscape `cookies.txt` for the site (including its
   `cf_clearance` cookie).
3. Run:

```powershell
python -m pocketwin_bridge import-cookies C:\path\to\cookies.txt --source lewdcorner
```

Those browser cookies are kept only for `lewdcorner.com` and stored with
DPAPI. The bridge sends them back on LewdCorner requests, which normally
clears the challenge until the cookie expires. No credentials are involved.

It is also fine to skip this: F95 content still works when signed in, and you
can paste a LewdCorner thread URL directly in **Change match**.

## 3. Metadata behaviour

- **F95 is primary for text**: title, developer, version, updated date,
  description, tags and genres.
- **LewdCorner fills gaps** and is the account-free fallback (browser clearance
  cookies may still be needed on some networks; see above).
- **Images prefer LewdCorner** first (no sign-in), then F95 extras. The
  gallery is capped (default 12) and de-duplicated.
- Each game is fetched **on demand**, cached in SQLite (default 7 days), and
  refreshed in the background. The phone never blocks waiting for a forum.
- If a refresh temporarily fails, the **last good page is kept** with its
  original matched source links and a "stale" marker rather than being wiped.
- A failed image is skipped; the rest of the page still loads.
- **Blocked is not unmatched.** If a source needs sign-in or answers with an
  anti-bot challenge, it is marked `needsAuth`; if neither source could
  actually be searched, the status is `blocked` rather than `unmatched`.
  Cached pages are refreshed through the same check and keep their last good
  content (with their original matched source links) if a refresh is blocked.
- **Matching is conservative**: normalised titles must match nearly exactly.
  Close-but-not-exact matches are suggested in **Change match** for a human to
  choose. You can also paste a thread URL or a search title/developer. Override
  URLs are validated against `f95zone.to` / `lewdcorner.com` only.
- Scraped pages exclude spoilers and download/mirror links. The bridge gathers
  presentation metadata, not game downloads.

## 4. API summary

All endpoints except `GET /api/v1/health` require
`Authorization: Bearer <pairing-token>`.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Service name/version and whether auth is required |
| GET | `/catalog?q=` | List games (no executable paths) |
| POST | `/catalog/refresh` | Rescan PC library roots |
| GET | `/games/{id}` | Catalog game + non-blocking metadata |
| GET | `/games/{id}/metadata` | Metadata only (cached or pending) |
| POST | `/games/{id}/refresh` | Schedule a refresh; returns current/pending metadata |
| PUT | `/games/{id}/match` | Set/clear `f95Url`, `lewdcornerUrl`, `title`, `developer` |
| POST | `/games/{id}/launch` | Launch that exact game, or attach to its existing process; optional `{"extraArgs":[]}` |
| POST | `/games/{id}/stop` | Stop a game launched or attached by this bridge process |
| GET | `/images/{imageId}?size=thumb\|display` | Locally cached JPEG; ETag/304 supported |

Metadata responses include `status` (`pending`, `ready`, `partial`,
`unmatched`, `blocked`), `refreshing`, `stale`, `warnings`, per-source match state and
rate-limited `images` descriptors. Requests are paced per host (default 2.5 s).
Image URLs are validated to be public HTTP(S) targets before fetching, and
remote content is re-encoded locally before it is served to the phone.

### Security notes

- The bridge is for your LAN/Tailscale. The token is printed locally and
  stored on the phone in the Keychain. Traffic is plain HTTP unless you put
  HTTPS/TLS or Tailscale in front; do not expose port 9780 to the internet.
- F95 cookies never leave the PC and are stored with DPAPI.
- `/games/{id}/launch` only launches executables already in the PC catalog.
- CORS is intentionally not enabled; this is not a browser API.

## 5. Build the iOS app

Requirements: macOS with Xcode 15.4+ and [XcodeGen](https://github.com/yonaskolb/XcodeGen).

```bash
cd pocketwin-next/ios/PocketWinNext
xcodegen generate
open PocketWinNext.xcodeproj
```

Select your development team/signing in Xcode (or set `DEVELOPMENT_TEAM` in
`project.yml`) and run on an iPhone or simulator. For a device, allow Local
Network access when prompted.

The app flow:

1. **Setup** asks for the PC bridge address (`http://<pc-ip>:9780`) and the
   pairing token; it verifies the token against `/catalog` before saving.
2. **Library** shows a cover grid with a small PC connection pill, search,
   pull-to-refresh and a single Settings gear. Every phone catalog request
   doubles as a PC library check: `GET /catalog` rescans the library roots
   before answering (coalesced by `catalogRefreshMinSeconds`, default 0 =
   always fresh), as does a missing-game detail request and stream launch, so
   new downloads appear on the next ask without background polling, a bridge
   restart, or a separate refresh call. Pull-to-refresh calls
   `POST /catalog/refresh` explicitly.
3. Tapping a game opens its **detail page**: hero art, title, developer,
   version, updated date, Play, sections for description (with Read more),
   genres/tags, horizontal gallery with a full-screen viewer, and source rows
   for F95zone and LewdCorner.
4. **Change match** shows alternatives, lets you paste validated thread URLs
   or a cleaner title, and saves; metadata refreshes immediately.
5. Offline, the cached catalog, descriptions, tags and cached images remain
   browsable; Play reports that the PC is offline.

The old app's JIT button, base image picker, WebDAV server, RAM limit,
resolution settings and emulator flags are absent from this target.

## 6. Tests

```powershell
cd pocketwin-next\bridge
python -m pytest
```

The tests cover title matching, XenForo parsing, precedence/fallback,
last-good-page retention, manual overrides, image resizing/EXIF stripping,
private-address rejection, DPAPI session round-trip (where available), catalog
identity, launch-by-ID, attaching to an already-running game process, API auth
and the end-to-end HTTP metadata/image flow.
Streaming tests cover the PWG2 wire format, hello/auth rejection, frame and
audio delivery, input validation, held-key release on disconnect/stop/exit,
single-session exclusivity and the Linux/macOS-safe fallback backend. Audio
tests cover process-tree routing, persisted-route snapshot/restore (including
volume-prefix renumbering), the opt-in default-device fallback, PCM framing,
the bounded queue and capture lifecycle with mocked devices.

The real Windows gate smoke test is run manually with a live game:

```powershell
cd pocketwin-next\bridge
python tools\windows_gate.py --game "Post Nut Calamity"
python tools\windows_gate.py --game "Post Nut Calamity" --audio
python tools\windows_gate.py --game "Post Nut Calamity" --hide-on-pc
python tools\windows_gate.py --game "Post Nut Calamity" --hide-on-pc --input-lock
```

It launches through the real catalog/session path, waits for the game window,
checks status/frame delivery at the game's actual client size, injects pointer,
click, key, wheel and release-all packets, with `--hide-on-pc` verifies the
layered hidden window stays live/hit-testable and is restored on disconnect,
with `--input-lock` verifies the game is foreground and the pointer is clipped
to its client area, and that unlocking/disconnecting releases the clip and
returns focus, then disconnects and confirms the game
keeps running for PC play, then reconnects and stops it with `STOP_GAME`.

With `--audio` it also verifies HELLO advertises `audio: true`, AUDIO chunks
arrive aligned in the game's native format with non-silent RMS, the game
process was routed to `CABLE-B Input`, the route was persisted while streaming,
`CABLE-B Output` was captured at its native format, and both the prior
per-app route and the PC's default playback devices are restored afterwards.

A `--audio` gate pass with *Post Nut Calamity* (Unity) captured 150 chunks
(about 3 seconds of 44.1 kHz stereo PCM) with non-silent RMS, while the game
stayed responsive to input, survived phone disconnect and stopped on
`STOP_GAME`.

Windows audio implementation notes:

- Per-app routing uses the undocumented `AudioPolicyConfig`
  `SetPersistedDefaultAudioEndpoint` COM call. Windows only accepts a route
  once the game owns a live audio session, so the router polls the game's
  process tree while the session runs.
- Windows can accept the persisted route before the game opens its audio
  stream, then keep that stream on the old default endpoint (e.g. headphones)
  even though `GetPersistedDefaultAudioEndpoint` reports the cable. The router
  therefore re-asserts the route about once a second while a session is live;
  re-applying it moves the active stream onto the cable as well.
- The audio capture thread initializes COM (`CoInitializeEx`) before opening
  the PortAudio WASAPI input stream. Without it, WASAPI capture on a freshly
  spawned thread fails with `WdmSyncIoctl` / `PaErrorCode -9999`.
- Routes are restored by matching the executable path while ignoring the
  `\Device\HarddiskVolumeN` prefix, because Windows may renumber volumes between
  boots and leave an older volume prefix in the persisted registry key. If
  routing creates a second key under the new volume number, restore writes the
  old values back to the original key and deletes the duplicate.
- The default playback device is never changed unless `audioAllowDefaultSwap`
  is explicitly enabled; when enabled it is restored on session close.
- `hideGameOnPc` (default `true`) hides the game window from the PC desktop
  while a phone is watching. The bridge adds `WS_EX_LAYERED` with alpha 1/255
  and captures the window with `PrintWindow(PW_RENDERFULLCONTENT)` instead of
  Desktop Duplication (`mss`); the game keeps rendering and remains
  hit-testable when mouse/keyboard are locked to the game, and click-through
  (`WS_EX_TRANSPARENT`) when unlocked so desktop clicks underneath it work.
  The original window style is restored on disconnect, Stop Game, session
  close and bridge shutdown. Windows that are already layered are left
  untouched (and stay visible) to avoid corrupting overlay/mod styles.
  Set `"hideGameOnPc": false` in `bridge.json` to always show the game on PC.
- Frame capture is built for the 30 fps stream target: hidden-window capture
  reuses one persistent 32-bit DIB section per game window instead of
  allocating a DC/bitmap/8 MB buffer every frame, and frames are resized +
  JPEG-encoded with OpenCV in C++ (Pillow remains the fallback). On a 1920x1080
  *Vampi Flasher* window this cut the full hidden capture path from ~60-90 ms
  (~11-18 fps, the old Pillow encode path) to ~25 ms (~30 fps). Capture runs
  outside the input lock so phone clicks never wait on a frame, and the loop
  paces with `time.sleep` (Python's high-resolution Windows timer) instead of
  `threading.Event.wait`, which rounded short waits up to the ~15.6 ms system
  tick and held a 30 fps target near 25 fps.
- The phone's stream top bar has a lock button (`lock.fill`) between the
  keyboard and layout-editor buttons; it replaces the old pointer/look toggle
  (background touches are always absolute pointer input, while layout
  Trackpad widgets handle relative look). The lock is **on by default** and
  the icon is purple when locked, white when unlocked. While locked, the
  bridge brings the game to the foreground and clips the real PC pointer to
  the game's client area before every phone input (`INPUT_LOCK` 0x33), so
  taps, keys and hidden-window clicks always reach the game instead of the
  topmost desktop app. Unlocking sends `{"locked": false}`, releases the clip
  and returns focus to the previously foreground window (or another visible
  app when the game was foreground at lock time). While unlocked, a hidden
  game window also gets `WS_EX_TRANSPARENT`, so clicks pass through its
  invisible rectangle to the desktop underneath; locking removes it so the
  hidden window is hit-testable again. The PC mouse/keyboard are never
  disabled: they keep working, and unlocking hands the desktop back. The
  clip and focus are also released on disconnect, Stop Game, session close
  and bridge shutdown.

First passing run on this Windows build (Post Nut Calamity, Unity):

- 1280×720 client area, JPEG frames at 1280×720, 30 fps target, ~25 ms capture;
- a phone move to (0.65, 0.60) landed on the exact expected screen pixel
  (0 px error) inside the game's client rectangle;
- the Windows clip-cursor rectangle stayed the full virtual desktop before and
  after, so the PC mouse is neither confined nor locked out;
- disconnecting the phone left the game running and cleared the active session;
- reconnecting attached to the same game and `STOP_GAME` stopped it.

## Touch controls

Every game gets its own touch layout, stored separately from the library in
`Application Support/PocketWinNext/Profiles/<game id>.json` (the library
catalog is untouched). Opening a stream loads the saved layout, or the game
preset when none exists (`Post Nut Calamity` gets its preset, other games get
`Standard`).

Tap the sliders button in the stream's top bar to open the layout editor:

- Tap a widget to select it; drag it to move it and drag the purple corner
  handle to resize it. Geometry is clamped to the screen.
- Use **Add** to place Key, Chord, Mouse button, Wheel, D-pad, Joystick or
  Trackpad widgets. A Key holds one key, a Chord holds up to four keys together,
  a D-pad or Joystick holds four directional keys (up, left, down, right), and
  a Trackpad drags the mouse relatively and clicks on a quick tap.
- D-pad and Joystick input follows the finger's **current position** anywhere
  inside the widget rather than the press point: slide or roll a finger from W
  to A to S to D (or around the stick) without lifting, and diagonal positions
  press both adjacent keys. The Joystick adds a centred deadzone and a visual
  knob, and releases everything on lift or cancel.
- The inspector changes the label, key/chord/D-pad/Joystick mapping, switches
  a directional widget between **D-pad** and **Joystick** in one tap (keeping
  its keys, position and size), and changes left/right button, wheel direction
  and opacity. Keys accept letters, digits, `Space`, `Shift`, `Ctrl`, `Alt`,
  `Tab`, `Esc`, `Enter`, `Backspace`, arrows, `F1`-`F12` or a numeric
  virtual-key code.
- **Undo** steps back through edits. **Save Preset** prompts for a name and
  stores a snapshot of the current layout under App Support
  `PocketWinNext/Presets/<id>.json`; saving under an existing name updates
  that preset. **Presets** lists **My Presets** (custom saved layouts, reusable
  on any game, with a delete submenu) before the built-in *Post Nut Calamity*,
  *Standard* and game-default layouts; the menu can also save the current
  layout or clear all widgets.
- **Export** writes the profile as JSON through the system share sheet;
  **Import** reads a profile JSON from Files. Imported profiles are sanitised
  (clamped geometry, duplicate IDs replaced, at most 80 widgets).
- **Done** saves the profile and returns to play mode; leaving the editor via
  Back also saves it. The bottom inspector's **Touch Surface** picker chooses
  one of the three touch-surface modes below. Widgets never swallow touches
  outside their own bounds,
  so the rest of the screen remains the pointer surface and PC keyboard/mouse
  stay untouched.
- Touches are mapped against the exact aspect-fit **video rectangle** (the
  same `VideoFit` geometry used to draw the game frame), not the whole screen.
  Letterbox bars are ignored for taps, so clicks land on the intended game
  pixel instead of being shifted toward the centre on wider iPhones. Each
  touch profile has a **Touch Surface** mode (picked in the editor's bottom
  inspector, saved/exported with the profile; older profiles default to
  Touchpad), modelled on VoidLink's **Touchpad** (formerly Relative Touch)
  mode:
  - **Touchpad** (default, `trackpad`; titled "Touchpad" in the UI): a
    one-finger drag anywhere on the screen (including the black letterbox
    bars) moves the pointer by relative deltas with VoidLink's iPhone gain of
    4.3605, so the cursor reaches every part of the game without absolute
    warps and look never snaps. A clean tap moves the cursor to the finger
    and left-clicks there, so items can be tapped directly anywhere on the
    picture; double-tap (within 0.2 s and 300 pt) and drag holds left from
    the finger (tap-drag) until lift; two-finger tap moves to the fingers'
    midpoint and right-clicks there; two-finger drag holds right and moves
    the pointer relatively (spin character / rotate camera); three or more
    fingers are ignored. Letterbox touches are accepted in this mode because
    movement is relative (taps clamp to the nearest game edge).
  - **Touchscreen + look** (`hybrid`): a **tap** is a left click at the
    finger's game pixel; a **long press** (0.35 s without moving) holds the
    left button there; a one-finger **drag** holds left and moves relatively
    from the pointer's previous position instead of warping to the finger,
    so look does not snap at touch-down. Two fingers held and dragged press
    the **right** mouse button and move relatively from the current pointer
    position, releasing when either finger lifts. Short chord windows keep
    two fingers landing together from sending a stray left click. Touches
    in the letterbox bars are ignored because they have no game pixel.
  - **Direct touchscreen** (`direct`): every touch warps to the finger and
    drags with the left button held (no relative look; use the LOOK touchpad
    or a RIGHT button widget for camera rotation). Letterbox touches are
    ignored.
  A cancelled touch never clicks or leaves a button held.

  Why relative modes do not jump: a physical PC mouse only reports deltas,
  so the game never sees the pointer teleport. Sending an absolute position
  (as our old touch-down alignment and VoidLink's "Single Point" mode do)
  makes the game see one huge mouse delta from the old pointer to the finger;
  that is the snap. Touchpad/hybrid drags send only relative movement, and
  the hybrid long-press absolute hold is delayed to 0.35 s so ordinary
  taps/drags never warp first.
- Tap the **eye-slash** button in the stream top bar to hide all on-screen UI
  (top bar, touch widgets, keyboard) while keeping the game touch surface
  live. A small **eye** button appears in a letterbox bar (off the game image
  when one exists) to bring the UI back; held inputs are released on hiding.

iOS unit tests (`PocketWinNextTests`) cover endpoint normalisation, metadata
decoding/fallback rules, Keychain round-trip, virtual-key/chord parsing,
widget clamping, D-pad/Joystick finger-position directions, the *Post Nut
Calamity* preset, profile store/export/import round-trip, custom preset
store save/update/delete and editor mutations/undo. They need macOS/Xcode to run and are
wired into the `PocketWinNext` scheme. GitHub Actions workflow
`.github/workflows/build-pocketwin-next.yml` runs the bridge tests, the
simulator XCTests and builds `PocketWinNext-unsigned.ipa`.

## Next milestones

Delivered and verified on Windows: the **GPU-only shell and detail-page
milestone**, the **PWG2 streaming session** (window discovery, mss client-area
capture, SendInput pointer/keyboard pass-through, disconnect/stop behaviour),
**per-game audio routing/capture** to the phone with bounded playback and route
restoration, hide-game-on-PC capture, lock-mouse-&-keyboard-to-game, and
**customisable touch controls** (per-game profiles, key/chord/mouse/wheel/
D-pad/Joystick/trackpad widgets, live editor). Still to do, in order:

1. Real-device validation on the iPhone: slide-aware D-pad/Joystick, hidden
   game streaming, lock/unlock clicks and focus hand-back, audio playback.
2. Remaining real-world validation: F95 cookie login, a live game over Wi-Fi,
   physical PC mouse/keyboard alongside phone input, screen lock, disconnect
   and bridge kill.
