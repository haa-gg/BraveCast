# Security Policy & Trust Model

## Network Trust Model

BraveCast is designed to run on a **trusted home LAN or private Tailscale tailnet** (not exposed directly to the public internet). By default, anyone on the same network can cast videos and control playback on the receiver.

### Built-in Protections
1. **Optional PIN Authentication (`BRAVECAST_PIN`):** Set `BRAVECAST_PIN` in the receiver environment to require an `X-BraveCast-Pin` (or `Authorization: Bearer`) header on all state-changing `/api/*` endpoints (`/api/cast`, `/api/control`, `/api/youtube`, `/api/amazon`, `/api/update`, `/api/wake`).
2. **Origin / CORS Restriction:** `Access-Control-Allow-Origin: *` is not used. Browser origins are restricted to browser extensions, `localhost` / `127.0.0.1`, `.local`, and private/Tailscale IP ranges; disallowed cross-origin `POST` requests are rejected with `403`.
3. **SSRF Protection on `/api/proxy`:** The HLS CORS/Referer proxy only allows `http://` and `https://` URLs and resolves target hostnames via `socket.getaddrinfo`, blocking loopback, private (`RFC 1918` / `ULA`), link-local / cloud metadata (`169.254.0.0/16`), multicast, and reserved IP addresses.
4. **Update Safety:** Background self-updates from GitHub `main` are **notify-only by default** (`BRAVECAST_AUTO_UPDATE=1` must be set explicitly to auto-apply, or triggered manually from the Web Remote). Downloaded Python files are compiled/syntax-checked before replacing files on disk.
5. **Isolated Kiosk Profile:** Brave Kiosk uses its own dedicated profile directory (`Brave-Kiosk`) and never shares cookies, history, or extensions with your personal browser profile.

## Reporting a Vulnerability

Please open a private security advisory on GitHub (`https://github.com/haa-gg/BraveCast/security/advisories/new`) or a GitHub Issue if the issue does not expose active credentials or hosts.
