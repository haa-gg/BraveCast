# BraveCast — Ad-Free YouTube Cast Receiver & DIY Chromecast Alternative

[![Release](https://img.shields.io/github/v/release/haa-gg/BraveCast?style=flat-square&color=f97316)](https://github.com/haa-gg/BraveCast/releases/latest)
[![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20%7C%20Linux%20%7C%20Raspberry%20Pi-38bdf8?style=flat-square)](#quickstart-guide)
[![License: MIT](https://img.shields.io/badge/license-MIT-4ade80?style=flat-square)](LICENSE)

> **Turn any old laptop, Mac mini, Windows PC, Linux box, or Raspberry Pi plugged into a TV into an ad-free YouTube & Spotify Cast receiver.** Plug it into your TV over HDMI, run the installer once, and anyone on your Wi-Fi can tap the regular **Cast** button in YouTube to watch without ads.

![BraveCast Demo — casting from Chrome straight to an ad-free Brave Kiosk TV](docs/bravecast-demo.gif)

---

## What It Does (In Plain English)

* **Cast from the regular YouTube app with no ads:** Tap **Cast** on iPhone, Android, or Chrome and pick **`BraveCast`** (e.g. `BraveCast (Mac)` / `BraveCast (PC)` / `BraveCast (Pi)`). BraveCast opens YouTube's full-screen TV mode inside Brave with built-in ad blocking.
* **No annoying queues — casting bumps the TV immediately:** Anyone on your Wi-Fi can cast from YouTube or open the **Web Remote** (`http://<ip>:8099/`) to search YouTube / Prime Video and take over playback.
* **Stops automatically when you switch TV inputs:** If you flip your TV over to a game console or cable box, BraveCast notices the HDMI audio drop and stops playback so your laptop doesn't keep blasting audio out of its own speakers.
* **Zero babysitting:** Wakes the TV/screen on cast, skips the signed-out **"Watch as guest"** prompt, autoplays the next video, and starts automatically when the computer reboots.
* **Also works with Spotify:** Optionally integrates with `librespot` so your TV-connected computer shows up as a Spotify Connect speaker.

---

## Quickstart Guide

### Option A: Double-Click Install (No Terminal Needed)

Download [**`BraveCast-Installer.zip`**](https://github.com/haa-gg/BraveCast/releases/latest), unzip it, and double-click:

* **On a Mac:** Double-click **`Install BraveCast.app`** (or **`Install BraveCast (Mac).command`**).
  * *(If macOS warns about an unidentified developer, **Right-Click → Open → Open**.)*
  * Installs Python 3 & Brave Browser if missing, copies the receiver into `~/Library/Application Support/BraveCast`, and registers a LaunchAgent.

![macOS Double-Click Install Guide](docs/install-macos.gif)

* **On Windows 10 / 11:** Double-click **`Install BraveCast (Windows).bat`**.
  * Installs Python 3.12 and Brave Browser automatically (via `winget` or direct installer), switches your network profile to Private so phones can discover the PC, opens TCP `8099` and UDP `1900` in the firewall, and registers a logon Scheduled Task.

![Windows Double-Click Install Guide](docs/install-windows.gif)

### Option B: 1-Line Terminal Install (macOS / Linux / Raspberry Pi)

```bash
git clone https://github.com/haa-gg/BraveCast.git && cd BraveCast && bash install.sh
```

![1-Line Terminal Install Guide](docs/install-terminal.gif)

<details>
<summary>Manual / OS-Specific Setup & Options</summary>

* **macOS CLI:** `bash macos/install.sh --name "BraveCast (Mac)"` *(pass `--no-install-brave` to skip Brave install; remove with `bash macos/uninstall.sh`)*.
* **Windows Administrator PowerShell:** `powershell -ExecutionPolicy Bypass -File windows\install.ps1` *(opt in to `-KeepAwakeOnBattery` to also keep the laptop awake with the lid closed while unplugged—off by default; remove with `windows\uninstall.ps1`)*.
* **Linux / Raspberry Pi (64-bit OS recommended):**
  ```bash
  bash linux/install.sh --autologin
  ```
  Installs `python3`, `curl`, `cec-utils`, `v4l-utils` (`cec-ctl`), `pulseaudio-utils`, `x11-xserver-utils`, `xdotool`, `wlr-randr`, and Brave (via `dl.brave.com/install.sh` on 64-bit unless `--no-install-brave`), opens `ufw` if active, and registers a `bravecast` `systemd --user` service (`journalctl --user -u bravecast -f`).
* **Run directly without installing:**
  ```bash
  python3 receiver/server.py
  ```
  Check runtime health anytime with `python3 receiver/doctor.py` or `http://localhost:8099/api/doctor`.

</details>

---

## How to Use

### Casting YouTube from iOS, Android, or Chrome
1. Connect your phone or laptop to the same Wi-Fi network as the receiver machine.
2. Open **YouTube**, tap the **Cast** button, and pick **`BraveCast`**.
3. The receiver wakes the display, opens Brave in fullscreen kiosk mode with YouTube TV, and plays ad-free.

### Web Remote (`http://<receiver-ip>:8099/`)
* Search **YouTube** or **Prime Video** and tap **Cast** / **Bump Now** to immediately take over the TV.
* Control playback (Play/Pause, ±10s/30s seek, Skip, Volume/Mute, Fullscreen, Stop).
* For Prime Video titles requiring sign-in, tap **Prime Sign-In (Windowed)** in the Web Remote to sign into your persistent `Brave-Kiosk` profile once with a visible cursor, then tap **Done Signing In**.

### Optional: Spotify Connect & Browser Extension
* **Spotify Connect:** Install `librespot` (macOS/Linux/Windows) with `--onevent` pointing at `receiver/on_spotify_event.sh` (or `.ps1` on Windows).
* **BraveCast Extension (`extension/`):** Load unpacked in `brave://extensions` to cast detected `.m3u8`/`.mp4` streams or Prime Video tabs directly from your desktop browser. *(Defaults to `http://localhost:8099` and can be pointed at any LAN/Tailscale IP via its ⚙️ settings; if your receiver swaps off `8099`, it automatically probes `8099–8105`.)*

---

## TV Hardware Tips

* **Vizio TVs:** Set **System → Power Mode** to **Quick Start** and enable **CEC**.
* **Samsung TVs:** Enable **Anynet+ (HDMI-CEC)** and **Auto Power Link**.
* **LG TVs:** Enable **Simplink (HDMI-CEC)** and **Auto Power Sync**.
* **Sony TVs:** Enable **BRAVIA Sync** and **Auto Devices Power On**.

---

## Technical Details & Architecture

1. **DIAL & SSDP Discovery:** Implements native YouTube **DIAL** discovery (`UDP :1900` `M-SEARCH` + `/dd.xml` + `/apps/YouTube`) with zero external Python dependencies.
2. **Headless CDP Autopilot (`autoplay.py`):** Steers `youtube.com/tv` over Chrome DevTools Protocol (`127.0.0.1:9223+`) to auto-dismiss the signed-out **"Watch as guest"** screen and advance to the next related video via InnerTube (with multi-client + search fallback) when playback ends.
3. **TV Input-Swap Audio Guard (`TvSwapGuard`):** Monitors OS audio output and external display state across **macOS** (CoreAudio / CoreGraphics), **Windows** (`winmm` / `GetSystemMetrics`), and **Linux** (`pactl` / WirePlumber `wpctl` / DRM sysfs) to halt playback if HDMI audio falls back to built-in speakers.
4. **Automatic TV Wake & HDMI-CEC Sync:** Uses `caffeinate` / `m1ddc` on macOS, `SetThreadExecutionState` + monitor power on Windows, and `cec-client` / `cec-ctl` / `wlr-randr` / `xrandr` / `xset` on Linux & Raspberry Pi.
5. **Self-Healing Runtime (`doctor.py`):** Automatically downloads Brave if missing, swaps HTTP/CDP ports (`8099+` / `9223+`) if busy, rotates Smart-TV User-Agents, opts into Widevine DRM, hides browser update prompts, and cleans stale Chromium `SingletonLock` files.

```text
 ┌────────────────┐          SSDP / HTTP (DIAL)
 │  YouTube App   │ ──────────────────────────────────────┐
 └────────────────┘                                       │
                                                          ▼
 ┌────────────────┐          Spotify Connect (mDNS)   ┌───────────────────┐
 │  Spotify App   │ ────────────────────────────────► │  BraveCast Daemon │  (LaunchAgent / Task / systemd)
 └────────────────┘                                   └─────────┬─────────┘
                                                                │
 ┌────────────────┐          REST API / SSE                     │
 │  Web Remote /  │ ────────────────────────────────────────────┤
 │  Extension     │                                             │
 └────────────────┘                                             ▼
                                      ┌───────────────────────────────────────────────────┐
                                      │ 1. Wake Display / Send HDMI-CEC Active Source     │
                                      │ 2. Launch Dedicated Brave Kiosk Window:           │
                                      │    --kiosk --user-data-dir=...                    │
                                      │    --user-agent="Smart TV Leanback"               │
                                      │    https://www.youtube.com/tv (Ad-Free)           │
                                      └─────────────────────────┬─────────────────────────┘
                                                                │  HDMI Output
                                                                ▼
                                              ┌───────────────────────────────────┐
                                              │         BraveCast TV Display        │
                                              │    (Auto-Wakes & Plays Stream)    │
                                              └───────────────────────────────────┘
```

<details>
<summary>Repository Structure</summary>

```text
BraveCast/
├── Install BraveCast.app          # Double-click macOS GUI Installer
├── Install BraveCast (Mac).command # Double-click macOS Finder Installer
├── Install BraveCast (Windows).bat # Double-click Windows GUI Installer
├── install.sh                    # Universal 1-command installer (macOS / Linux / Pi)
├── receiver/                     # Runs on the TV-connected machine
│   ├── server.py                 # HTTP, SSDP DIAL, CORS/PIN guard, & TVSwap daemon
│   ├── autoplay.py               # Headless CDP YouTube TV & Prime Video autopilot
│   ├── cdp.py                    # Minimal stdlib Chrome DevTools Protocol client
│   ├── doctor.py                 # Self-healing runtime diagnostics & health check
│   ├── updater.py                # Zero-dependency GitHub OTA updater
│   ├── platform_support.py       # macOS / Windows / Linux wake, CEC, audio & display guards
│   ├── receiver.html             # Ambient standby screen + HLS/MP4 video player
│   ├── remote.html               # Mobile & desktop Web Remote
│   ├── hls.min.js                # Bundled HLS player library
│   ├── com.bravecast.receiver.plist
│   ├── com.bravecast.librespot.plist
│   ├── on_spotify_event.sh       # Spotify playback event hook (macOS / Linux)
│   └── on_spotify_event.ps1      # Spotify playback event hook (Windows)
├── macos/                        # Automated macOS LaunchAgent installer & uninstaller
├── linux/                        # Automated Linux / Raspberry Pi systemd installer & uninstaller
├── windows/                      # Automated Windows Scheduled Task installer & uninstaller
├── extension/                    # Optional Stream Caster MV3 extension (HLS/MP4 & Prime Video)
├── scripts/
│   ├── deploy_remote.sh          # Helper to sync receiver/ to a remote macOS box over SSH
│   └── qa_pi_docker.sh           # ARM64 Debian Bookworm Docker E2E QA runner
├── tests/test_bravecast_qa.py    # Cross-platform messy-device QA unit/integration suite
├── SECURITY.md                   # LAN trust model, SSRF guard, CORS & optional PIN auth
├── CONTRIBUTING.md               # Running tests, doctor.py, and submitting PRs
└── README.md
```

</details>

---

## Configuration, Security & Updates

* **LAN Trust & Optional PIN (`BRAVECAST_PIN`):** BraveCast is designed for trusted home LANs / Tailscale networks. `/api/proxy` blocks private/loopback/metadata IP ranges (SSRF protection) and CORS rejects public web origins. To require a PIN on all cast/control/update endpoints, set `BRAVECAST_PIN=1234` before starting `server.py` (the Web Remote and extension will prompt for it). See [SECURITY.md](SECURITY.md).
* **Windows Sleep & Closed-Lid Mode (Opt-In on Battery):** By default, `windows\install.ps1` prevents sleep, hibernation, and lid-close suspend only when plugged into AC power so unplugged laptops don't drain their battery. To keep a Windows laptop awake enough to catch casts with the lid closed while unplugged, pass **`-KeepAwakeOnBattery`** to `windows\install.ps1` (disables DC standby/hibernate/lid-close sleep; **off by default**).
* **Updates (Notify-Only by Default):** The background loop checks GitHub `main` for updates and logs a notice when one is available. It will **not** auto-apply updates unless you click **Check for Updates** in the Web Remote or set `BRAVECAST_AUTO_UPDATE=1`.
* **Environment Variables:**
  * `BRAVECAST_NAME` — Friendly TV name advertised over DIAL
  * `BRAVECAST_PORT` / `BRAVECAST_PORT_STRICT=1` — Preferred HTTP port (default `8099`; auto-swaps `8099–8114` if busy unless strict)
  * `BRAVECAST_CDP_PORT` — Preferred DevTools port (default `9223`; auto-swaps if busy)
  * `BRAVECAST_PIN` — Optional PIN required for API mutations
  * `BRAVECAST_AUTOPLAY=0` / `BRAVECAST_YT_GUEST=0` — Disable YouTube autoplay safety net or guest chooser auto-dismiss
  * `BRAVECAST_TV_AUDIO_GUARD=0` — Disable automatic stop when TV audio falls back to built-in speakers
  * `BRAVECAST_CEC=0` — Disable HDMI-CEC commands on Linux/Pi
  * `BRAVECAST_AUTO_INSTALL_BROWSER=0` — Disable automatic Brave download if missing

---

## Known Limitations

* **YouTube TV (`youtube.com/tv`) changes:** BraveCast uses a Smart-TV User-Agent and DOM/CDP hooks. If YouTube updates its Leanback layout or retires a User-Agent, run `python3 receiver/doctor.py` to diagnose; `doctor.py` automatically falls forward through ranked Smart-TV User-Agents.
* **Prime Video / DRM sites:** Widevine DRM requires a headed Brave window and an initial sign-in via **Prime Sign-In (Windowed)**. Arbitrary third-party websites with custom anti-bot walls or non-standard players are not guaranteed to work.
* **Unsigned installers:** `Install BraveCast.app` and `Install BraveCast (Windows).bat` are not notarized/EV-signed, so macOS Gatekeeper or Windows SmartScreen may show a first-run warning.

---

## License

[MIT License](LICENSE)
