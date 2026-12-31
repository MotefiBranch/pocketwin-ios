# PocketWin Next

PocketWin Next is a GPU-only PC game streamer for iPhone. The Windows PC keeps
the games, GPU, F95/LewdCorner sessions, image cache and metadata. The iPhone
is the screen and touch controller, while the PC keyboard and mouse remain
first-class input devices.

The iOS app is a **GPL-3.0 fork of VoidLink** (`pocketwin-next/voidlink/`) with
VoidLink's in-game UI, touch controls, input and streaming stack intact. On top
of it sits PocketWin's SwiftUI library and setup flow. The PC bridge keeps the
PocketWin catalog and mirrors it into **Apollo** (the Sunshine-compatible
stream host); VoidLink launches games through Apollo and the bridge removes
Apollo's manual PIN prompt without patching Apollo.

**The original `ios/` and `wifi-gpu-bridge/` projects are not modified by
anything in this folder.** This side-by-side build keeps them independent.

## Architecture

| Piece | Role |
| --- | --- |
| `bridge/` (Python) | Catalog, F95/LewdCorner metadata, image cache, launch/stop, Apollo app sync and pairing approval, plus audio/control helpers from the earlier bridge |
| `voidlink/` (Objective-C/Swift, GPL-3.0 fork) | VoidLink's app shell, stream view, in-game UI, touch controls and input stack |
| `voidlink/VoidLink/PocketWin/` (SwiftUI) | PocketWin setup, cover library, game detail, match editor and gallery |
| Apollo (installed separately on the PC) | Moonlight-compatible streaming host, encoder and input injection |

### How a launch works

1. The bridge scans `libraryRoots` and assigns each executable a stable game ID.
2. The bridge reconciles that catalog into Apollo's app list (`POST /api/apps`)
   with deterministic UUIDs derived from the PocketWin game ID. Only apps the
   bridge created are tracked and ever deleted; manually added Apollo apps are
   left alone. Deletion is deferred while that app is currently running, and
   game files on disk are never deleted.
3. On the phone, tapping **Play** calls
   `POST /api/v1/games/<id>/stream/connect`. The bridge prepares the game's
   Apollo entry and returns the Apollo host/ports and app UUID.
4. VoidLink's own `StreamFrameViewController` opens the stream. If this iPhone
   has not paired with Apollo yet, VoidLink starts its normal pairing request.
   The bridge receives VoidLink's generated PIN through
   `POST /api/v1/apollo/pair` while the pairing request is in flight, submits
   that PIN to Apollo's local admin API (`POST /api/pin`), and afterward grants
   the newly paired client launch + input permissions (`PERM::_all`). No PIN
   dialog is shown.
5. Once paired, later launches reuse the saved certificate and permissions.

Apollo must be installed and running on the PC. PocketWin does not bundle
Apollo.

## Repository layout

```
pocketwin-next/
├── bridge/
│   ├── pocketwin_bridge/
│   │   ├── apollo.py            # Apollo client, catalog sync, pairing approval
│   │   ├── api.py               # Bridge HTTP API + bearer-token auth
│   │   ├── catalog.py           # Game scan and stable IDs
│   │   ├── metadata_service.py  # F95 first, LewdCorner fallback, SQLite cache
│   │   ├── sources/             # F95 + LewdCorner forum adapters
│   │   ├── images.py            # Bounded image fetch, re-encode, cache
│   │   ├── f95_session.py       # F95 login / cookie import, DPAPI vault
│   │   ├── audio.py             # Per-game audio routing helpers
│   │   ├── session.py           # Companion session / launch / stop state
│   │   ├── main.py              # CLI: serve, configure-apollo, login-f95, ...
│   │   └── config.py            # bridge.json + environment settings
│   ├── tests/                   # Pytest suite
│   └── bridge.example.json
└── voidlink/                    # Vendored VoidLink fork (GPL-3.0)
    └── VoidLink/
        ├── PocketWin/           # PocketWin SwiftUI library/setup/detail views
        ├── ViewControllers/     # VoidLink controllers + PocketWin launch hooks
        └── Network/             # PairManager/HttpManager with auto-PIN hook
```

## 1. Run the PC bridge

Requires Python 3.11+ on Windows. Install dependencies and start the bridge:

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
python -m pocketwin_bridge serve --game "G:\XLibrary\Some Game\Game.exe"
```

On start the bridge prints its LAN address and pairing token. Enter the **LAN
address** and **token** in PocketWin's setup screen. Keep `bridge.json`,
`pairing_token.txt` and the Apollo credentials private.

`libraryRoots` is a folder that contains one subfolder per game. Each game
folder can be a Unity build (direct or nested in a subfolder) or any folder
with a primary `.exe`. Crash handlers, uninstallers, redistributables and
`_CommonRedist` are skipped. `games` adds individual executables. Game IDs are
stable hashes of the executable path; the phone never sends file paths.

### Start the bridge from the phone (Play while the bridge is off)

The phone can start the main bridge when the PC is on but the bridge is not
running. Register a small always-on wake helper (port `9781`, no GPU use and no
catalog scan) and an on-demand bridge task once:

```powershell
cd pocketwin-next\bridge
python tools\install_wake_tasks.py --root "G:\XLibrary"
# or, if you use bridge.json:
python tools\install_wake_tasks.py --config bridge.json
```

The helper starts at Windows logon (`PocketWinNextWake` task). Tapping **Play**
in PocketWin tries the main bridge first; if nothing is listening, the phone
calls the wake helper with the pairing token, which starts the hidden
`PocketWinNextBridge` task and waits for the bridge API before the phone
retries the launch. This requires the PC to be powered on and the Windows user
signed in; sleeping PCs and fresh boots before sign-in are not woken. The wake
helper shares the bridge's pairing token, so no extra token is needed. Remove
both tasks with `python tools\install_wake_tasks.py --uninstall`.

### Configure Apollo (one-time, on the PC)

Apollo's web admin username/password are needed so the bridge can sync the app
list and approve PINs. They are verified against Apollo, then encrypted with
Windows DPAPI (or the configured vault) in `apollo_credentials.bin`. They are
**never** stored in `bridge.json` or sent to the phone.

```powershell
python -m pocketwin_bridge configure-apollo --config bridge.json
# or non-interactively:
python -m pocketwin_bridge configure-apollo --config bridge.json --username admin
```

The command prompts for the password (or reads `POCKETWIN_APOLLO_PASSWORD` from
the environment), checks the login against `apolloUrl` (default
`https://127.0.0.1:47990`), saves the credentials, refreshes the catalog, and
runs the first sync into Apollo.

Other Apollo commands:

```powershell
python -m pocketwin_bridge sync-apollo --config bridge.json
```

Apollo-related settings in `bridge.json`:

| Key | Default | Meaning |
| --- | --- | --- |
| `apolloEnabled` | `true` | Enable Apollo integration in the bridge |
| `apolloUrl` | `https://127.0.0.1:47990` | Apollo local web/admin API |
| `apolloUsername` | `""` | Optional default admin username (password still lives in the vault) |
| `apolloHttpPort` | `47989` | Apollo HTTP port advertised to the phone |
| `apolloHttpsPort` | `47984` | Apollo HTTPS port advertised to the phone |
| `apolloPublicHost` | `""` | Host/IP to advertise; empty means the request's LAN address |

Environment overrides: `POCKETWIN_APOLLO_URL`, `POCKETWIN_APOLLO_USERNAME`,
`POCKETWIN_APOLLO_PASSWORD`, `POCKETWIN_APOLLO_PUBLIC_HOST`.

### Apollo audio isolation (game-only sound on the phone)

Apollo streams loopback audio from the endpoint it switches to for a session.
Set these keys in Apollo's `sunshine.conf` (or via **Configuration > Audio**
in Apollo's web UI):

| Apollo key | Value |
| --- | --- |
| `audio_sink` | the `CABLE-B Input` render endpoint (device ID or exact friendly name) |
| `virtual_sink` | the same `CABLE-B Input` endpoint |
| `keep_sink_default` | `disabled` |
| `auto_capture_sink` | `disabled` |

For the PC used with `G:\XLibrary`, `audio_sink`/`virtual_sink` are set to
`{0.0.0.00000000}.{ec861c09-cecd-4fa9-ac83-1de7e8db593f}` (CABLE-B Input).
Apollo switches the system default to this cable only while a stream is
active and restores the previous default when the stream stops.

While a game is being launched, the bridge's **host audio isolator**
(`audioIsolateHost`, default `true`) pins every *other* Windows process that
starts playing audio to the physical playback device (`audioHostDevice`;
empty means "the device that was default before Apollo switched"). Only the
launched game's process tree plays into `CABLE-B Input`, so other PC apps
(Zen, Steam, notifications, etc.) stay on the PC speakers/headphones while the
phone hears only the game. All routes are cleared and the previous per-app
routes restored when the game exits or the bridge stops. `audioHostDevice`
can be set to a device friendly-name substring or endpoint ID to force a
specific physical output.

Relevant raw audio settings (defaults shown): `audioCaptureDevice`
(`CABLE-B Output`), `audioPlaybackDevice` (`CABLE-B Input`), `audioEnabled`
(`true`), `audioIsolateHost` (`true`), `audioHostDevice` (`""`).

## 2. F95 sign-in (stays on the PC)

LewdCorner works with **no credentials**. F95 usually needs a session; until
you sign in, the bridge leaves F95 content marked as waiting for sign-in and
still fills what it can from LewdCorner.

Interactive login:

```powershell
python -m pocketwin_bridge login-f95
```

Only the resulting `f95zone.to` cookies are saved, protected with Windows
DPAPI; the password is never stored. If F95 shows a captcha or challenge, the
command saves nothing. As a fallback, export a Netscape `cookies.txt` from a
signed-in browser and run:

```powershell
python -m pocketwin_bridge import-cookies C:\path\to\cookies.txt --source f95
```

LewdCorner may present a Cloudflare challenge on some networks. Open
`lewdcorner.com` in a browser on the PC, export its `cookies.txt` (including
`cf_clearance`), then:

```powershell
python -m pocketwin_bridge import-cookies C:\path\to\cookies.txt --source lewdcorner
```

Only cookies for the selected site's domains are kept. Sessions live under
`%LOCALAPPDATA%\PocketWin\` (or the configured `dataDir`).

## 3. Metadata behaviour

- **F95 is primary for text**; LewdCorner fills gaps and is the account-free
  fallback.
- **Images prefer LewdCorner first**, then F95 extras. The gallery is capped
  (default 12) and de-duplicated; remote images are re-encoded locally before
  being served to the phone.
- Requests are paced per host (default 2.5 s). Metadata is cached in SQLite
  (default 7 days) and refreshed without blocking the phone.
- If a refresh fails, the **last good page is kept** with a stale marker.
- **Blocked is not unmatched**: a sign-in or anti-bot challenge is reported as
  blocked/needs-auth rather than "no match".
- **Matching is conservative**: close matches are offered in **Change match**
  for a human to confirm. Override URLs are validated against
  `f95zone.to` / `lewdcorner.com` only.
- Scraped pages exclude spoilers and download/mirror links; the bridge gathers
  presentation metadata, not game downloads.

## 4. API summary

All endpoints except `GET /api/v1/health` require
`Authorization: Bearer <pairing-token>`.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Service name/version, stream port and auth requirement |
| GET | `/catalog?q=` | List games (no executable paths); triggers a due Apollo sync |
| POST | `/catalog/refresh` | Rescan PC library roots and sync Apollo |
| GET | `/games/{id}` | Catalog game + non-blocking metadata |
| GET | `/games/{id}/metadata` | Metadata only (cached or pending) |
| POST | `/games/{id}/refresh` | Schedule a metadata refresh |
| PUT | `/games/{id}/match` | Set/clear `f95Url`, `lewdcornerUrl`, `title`, `developer` |
| POST | `/games/{id}/launch` | Launch that exact game, or attach to its existing process |
| POST | `/games/{id}/stop` | Stop a game launched or attached by this bridge |
| POST | `/games/{id}/stream/connect` | Sync the game into Apollo and return host/ports/app UUID for VoidLink |
| GET | `/apollo/status` | Apollo sync state and whether admin credentials are configured |
| POST | `/apollo/sync` | Force a catalog → Apollo reconcile |
| POST | `/apollo/pair` | Submit VoidLink's pairing PIN (`{"pin":"1234"}`), optionally `wait`, or `{"grant":true}` to grant permissions |
| GET | `/images/{imageId}?size=thumb\|display` | Locally cached JPEG; ETag/304 supported |

`POST /apollo/pair` with `pin` submits the four-digit PIN to Apollo (retrying
briefly if the phone's pairing request has not registered yet) and returns
`{"status":true,"pending":true,...}`. After VoidLink's pairing handshake
finishes, the phone calls it again with `{"grant":true}` to give the new client
launch + input permissions. Neither response contains admin credentials or the
pairing token.

### Security notes

- The bridge binds `0.0.0.0` by default so the phone on the LAN can reach it.
  Use firewall rules/VPN and keep the pairing token secret.
- Apollo admin credentials and forum sessions are encrypted at rest with
  Windows DPAPI; they are never logged or returned by the API.
- Apollo's web API uses a self-signed certificate on localhost; the bridge
  talks to it over HTTPS with certificate verification disabled only for that
  localhost admin connection.

## 5. Build the iOS app

The iOS project is the vendored VoidLink Xcode project with PocketWin sources
in `pocketwin-next/voidlink/VoidLink/PocketWin/` (attached through a
synchronized group to the `VoidLink` target). Deployment target is iOS 16.0.

Open `pocketwin-next/voidlink/VoidLink.xcodeproj` in Xcode on a Mac, choose the
`VoidLink` scheme and run on a device with your signing team.

CI (`.github/workflows/build-pocketwin-next.yml`) runs the bridge pytest suite
and builds an unsigned IPA on a macOS runner with code signing disabled. The
artifact is uploaded as **PocketWinNext-unsigned-ipa**
(`PocketWinNext-unsigned.ipa`), suitable for sideloading tools that re-sign it.

## 6. Tests

```powershell
cd pocketwin-next\bridge
python -m pip install -r requirements.txt
python -m pytest
```

The suite covers catalog scanning, forum parsing, session/security handling,
the API, audio/input helpers, and Apollo sync/pairing (using a fake Apollo
client, so no live Apollo is needed for tests).

## Licensing and upstream notices

PocketWin Next's iOS client is a GPL-3.0 fork of **VoidLink** (previously a
fork of moonlight-iOS), whose original license and notices are preserved in
`pocketwin-next/voidlink/LICENSE.txt` and `pocketwin-next/voidlink/README.md`.
The fork's source is available in this repository under `pocketwin-next/`.
PocketWin's bridge and SwiftUI sources are distributed under the same GPL-3.0
terms; see the repository root `LICENSE` (copied from VoidLink's GPL-3.0 text).

VoidLink and Apollo are separate upstream projects and are not endorsed by
their authors. PocketWin does not bundle Apollo.

## Current status / known limits

- Automated bridge tests cover catalog, metadata, API, audio/input, and Apollo
  sync/pairing logic with fakes.
- End-to-end validation on a real iPhone against a live Apollo host still needs
  a physical device. Apollo's admin credentials must be configured on the PC
  first (`configure-apollo`).
- F95 live metadata depends on a valid F95 session/credentials; LewdCorner
  works without an account.
