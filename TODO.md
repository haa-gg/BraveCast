# BraveCast To-Do List

## Streamable Apps & Sites

- [x] **Amazon Video (`amazon.com` / Prime Video) Support**
  - **How Amazon Video works**: Renders directly in the main `amazon.com` DOM (no `<iframe>`) inside `div#dv-web-player.dv-player-fullscreen` (`ATVWebPlayerSDK`). Streams **Widevine DRM-encrypted MPEG-DASH** (`_corrected.mpd` + separated `*_video_*.mp4` / `*_audio_*.mp4` chunks via `GetVodPlaybackResources` / `GetWidevineLicense`) into a `blob:` MSE `<video>`. Free-with-ads titles (60s pre-roll ad) and `?autoplay=trailer` play signed-out; Prime-only titles require signing in once inside the persistent `Brave-Kiosk` profile. Detail pages `/gp/video/detail/<ID>?autoplay=1` auto-launch playback.
  - **Implemented in BraveCast**:
    - Added `ensure_widevine_opted_in()` in `receiver/server.py` to set `brave.widevine_opted_in = true` in `Brave-Kiosk/Local State` before launching Brave Kiosk so Widevine DRM works without a hidden kiosk prompt.
    - Added windowed **Prime Sign-In Mode** (`/api/amazon/login`, `/api/kiosk/exit-login`, `loginMode` state) with cursor visibility preserved in `receiver/autoplay.py` and a Web Remote banner/toggle in `receiver/remote.html` so users can sign into Prime once in a normal Brave window and return to fullscreen Kiosk.
    - Added `normalize_amazon_url()` in `receiver/server.py` to append `?autoplay=1` to `amazon.*` / `primevideo.com` detail URLs, plus `amazon_search()`, `GET /api/amazon/search`, and `POST /api/amazon`.
    - Added **Prime Video** (`📦 Prime Video`) to Streamable Apps and the Search Source toggle in `receiver/remote.html`.
    - Updated `autoplay.py` to target `#dv-web-player video`, preserve `ATVWebPlayerSDK` overlay/subtitles, wire `#atvwebplayersdk-fullscreen-toggle-button` / `#atvwebplayersdk-next-episode-button`, and guard against short `< 180s` pre-roll ads on Amazon.
    - Updated the BraveCast Chrome extension (`extension/background.js`, `extension/popup.js`) to skip Widevine-encrypted Amazon DASH `.mpd` / `_video_*.mp4` / `_audio_*.mp4` chunks and prompt 1-click **Cast Prime Video Page to TV** instead.
