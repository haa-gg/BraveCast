# BraveCast — Ad-Free YouTube Cast Receiver & DIY Chromecast Alternative

[![Release](https://img.shields.io/github/v/release/haa-gg/BraveCast?style=flat-square&color=f97316)](https://github.com/haa-gg/BraveCast/releases/latest)
[![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20%7C%20Linux%20%7C%20Raspberry%20Pi-38bdf8?style=flat-square)](#quickstart-guide)
[![License: MIT](https://img.shields.io/badge/license-MIT-4ade80?style=flat-square)](LICENSE)

> **Turn any old laptop, Mac mini, Windows PC, Linux box, or Raspberry Pi plugged into a TV into an ad-free YouTube & Spotify Cast receiver.** Powered by **Brave Browser** and zero-dependency Python 3, BraveCast implements native YouTube **DIAL** discovery so anyone on your Wi-Fi can tap the regular **Cast** button in the YouTube app and watch `youtube.com/tv` with Brave Shields blocking ads.

![BraveCast Demo — casting from Chrome straight to an ad-free Brave Kiosk TV](docs/bravecast-demo.gif)

---

## Why BraveCast? (Overview)

1. **Native YouTube Casting Without Ads (DIAL Protocol):** Tap the regular **Cast** button in the official YouTube app on iOS or Android and pick your TV. BraveCast launches 10-foot **YouTube Leanback (`youtube.com/tv`)** in Brave Kiosk mode with Brave Shields blocking pre-roll and mid-roll ads.
2. **Direct Bump Casting & Mobile Web Remote (`http://<ip>:8099/`):** Anyone on your Wi-Fi can cast from the YouTube app or open the Web Remote to search YouTube, launch YouTube TV / Prime Video, or control playback (play/pause, seek, volume, skip, stop). Casting immediately **bumps** the TV to the new video—no queue management required.
3. **Headless CDP Autopilot (`autoplay.py`):** Steers `youtube.com/tv` over Chrome DevTools Protocol (`127.0.0.1:9223+`) to auto-dismiss the signed-out **"Watch as guest"** screen and advance to the next related video via InnerTube when playback ends.
4. **Native Spotify Connect Receiver:** Integrates with `librespot` so your TV-connected machine appears as a Spotify Connect speaker.
5. **TV Input-Swap Audio Guard (`TvSwapGuard`):** Monitors OS audio output and external display state across **macOS** (CoreAudio / CoreGraphics), **Windows** (`winmm` / `GetSystemMetrics`), and **Linux** (`pactl` / DRM sysfs) so the laptop stops playback quietly if your TV switches inputs and audio falls back to built-in laptop speakers.
6. **Automatic TV Wake & HDMI-CEC Sync:** Wakes displays on cast (`caffeinate` on macOS, `SetThreadExecutionState` + monitor power on Windows, `cec-client` / `cec-ctl` / `wlr-randr` / `xrandr` / `xset` on Linux & Raspberry Pi).
7. **Self-Healing Runtime (`doctor.py`) & Auto-Setup:** Automatically downloads Brave if missing, swaps HTTP/CDP ports (`8099+` / `9223+`) if another service already binds them, rotates Smart-TV User-Agents, and cleans stale Chromium `SingletonLock` files.

---

## Architecture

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
                                              │           Living Room TV          │
                                              │    (Auto-Wakes & Plays Stream)    │
                                              └───────────────────────────────────┘
```

---

## Repository Structure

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
├── scripts/deploy_remote.sh      # Helper to sync receiver/ to a remote macOS box over SSH
├── tests/test_bravecast_qa.py    # Cross-platform messy-device QA unit/integration suite
├── SECURITY.md                   # LAN trust model, SSRF guard, CORS & optional PIN auth
├── CONTRIBUTING.md               # Running tests, doctor.py, and submitting PRs
└── README.md
```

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

* **macOS CLI:** `bash macos/install.sh --name "Living Room TV"` *(pass `--no-install-brave` to skip Brave install; remove with `bash macos/uninstall.sh`)*.
* **Windows Administrator PowerShell:** `powershell -ExecutionPolicy Bypass -File windows\install.ps1` *(opt in to `-KeepAwakeOnBattery` to also keep the laptop awake with the lid closed while unplugged—off by default; remove with `windows\uninstall.ps1`)*.
* **Linux / Raspberry Pi (64-bit OS recommended):**
  ```bash
  bash linux/install.sh --autologin
  ```
  Installs `python3`, `curl`, `cec-utils`, `v4l-utils` (`cec-ctl`), `x11-xserver-utils`, `xdotool`, `wlr-randr`, and Brave (via `dl.brave.com/install.sh` on 64-bit unless `--no-install-brave`), opens `ufw` if active, and registers a `bravecast` `systemd --user` service (`journalctl --user -u bravecast -f`).
* **Run directly without installing:**
  ```bash
  python3 receiver/server.py
  ```
  Check runtime health anytime with `python3 receiver/doctor.py` or `http://localhost:8099/api/doctor`.

</details>

---

## How to Use

### Casting YouTube from iOS or Android
1. Connect your phone to the same Wi-Fi network as the receiver machine.
2. Open the regular **YouTube** app, tap the **Cast** button, and pick **`Living Room TV`**.
3. The receiver wakes the display, opens Brave in fullscreen kiosk mode with YouTube TV, and plays ad-free.

### Web Remote (`http://<receiver-ip>:8099/`)
* Search **YouTube** or **Prime Video** and tap **Cast** / **Bump Now** to immediately take over the TV.
* Control playback (Play/Pause, ±10s/30s seek, Skip, Volume/Mute, Fullscreen, Stop).
* For Prime Video titles requiring sign-in, tap **Prime Sign-In (Windowed)** in the Web Remote to sign into your persistent `Brave-Kiosk` profile once with a visible cursor, then tap **Done Signing In**.

### Optional: Spotify Connect & Browser Extension
* **Spotify Connect:** Install `librespot` (macOS/Linux/Windows) with `--onevent` pointing at `receiver/on_spotify_event.sh` (or `.ps1` on Windows).
* **BraveCast Extension (`extension/`):** Load unpacked in `brave://extensions` to cast detected `.m3u8`/`.mp4` streams or Prime Video tabs directly from your desktop browser. *(Note: the extension defaults to `http://localhost:8099` and can be pointed at any LAN/Tailscale IP via its ⚙️ settings; if your receiver swaps off `8099`, it automatically probes `8099–8105`.)*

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

## TV Hardware Tips

* **Vizio TVs:** Set **System → Power Mode** to **Quick Start** and enable **CEC**.
* **Samsung TVs:** Enable **Anynet+ (HDMI-CEC)** and **Auto Power Link**.
* **LG TVs:** Enable **Simplink (HDMI-CEC)** and **Auto Power Sync**.
* **Sony TVs:** Enable **BRAVIA Sync** and **Auto Devices Power On**.

---

## License

[MIT License](LICENSE)
