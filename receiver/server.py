#!/usr/bin/env python3
"""
BraveCast Receiver & DIAL Server
Multi-threaded Python 3 HTTP Server with Dedicated Brave Kiosk Window, DIAL, and Remote Control
"""

import hmac
import ipaddress
import os
import re
import sys
import json
import time
import queue
import socket
import struct
import threading
import uuid
import platform
import subprocess
import platform_support as ps
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote, urljoin, quote, urlencode, urlunparse
import urllib.request
try:
    from autoplay import YouTubeAutopilot, yt_oembed, yt_search
    import doctor
    import updater
except ImportError:
    from receiver.autoplay import YouTubeAutopilot, yt_oembed, yt_search
    from receiver import doctor
    from receiver import updater

DIR_PATH = os.path.dirname(os.path.abspath(__file__))

if sys.stdout is None or sys.stderr is None:
    try:
        _log_fh = open(os.path.join(DIR_PATH, "bravecast.log"), "a", encoding="utf-8", errors="replace", buffering=1)
    except Exception:
        _log_fh = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stdout is None:
        sys.stdout = _log_fh
    if sys.stderr is None:
        sys.stderr = _log_fh

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(line_buffering=True, encoding="utf-8", errors="replace")
    except Exception:
        pass

PORT = int(os.environ.get("BRAVECAST_PORT", 8099))
HOST = "0.0.0.0"
_MAC_HEX = f"{uuid.getnode():012x}"
MAC_ADDR = ":".join(_MAC_HEX[i:i + 2] for i in range(0, 12, 2))
DEVICE_UUID = os.environ.get("BRAVECAST_UUID") or f"{_MAC_HEX[:8]}-{_MAC_HEX[8:]}-4000-8000-000000000000"
FRIENDLY_NAME = os.environ.get("BRAVECAST_NAME") or f"BraveCast ({ps.default_device_label()})"
SMART_TV_UA = "Mozilla/5.0 (SMART-TV; Linux; Tizen 5.0) AppleWebKit/538.1 (KHTML, like Gecko) Version/5.0 Native TV /0.0.1 TV Safari/538.1"
KIOSK_DIR = ps.kiosk_profile_dir()
CDP_PORT = int(os.environ.get("BRAVECAST_CDP_PORT", 9223))  # localhost-only DevTools port used to steer the kiosk (autoplay)
API_PIN = os.environ.get("BRAVECAST_PIN", "").strip()


_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


_DIAL_YOUTUBE_ORIGINS = frozenset({
    "https://www.youtube.com",
    "https://m.youtube.com",
    "https://music.youtube.com",
})


def is_allowed_origin(origin, path=""):
    """Allow browser extensions, loopback, .local, and private/Tailscale LAN origins; allow YouTube DIAL origins on /apps/YouTube."""
    if not origin:
        return True
    low = origin.strip().lower().rstrip("/")
    if path.startswith("/apps/YouTube") and low in _DIAL_YOUTUBE_ORIGINS:
        return True
    if low.startswith(("chrome-extension://", "moz-extension://", "safari-web-extension://")):
        return True
    try:
        host = (urlparse(low).hostname or "").strip("[]")
    except Exception:
        return False
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or (ip in _TAILSCALE_NET)
    except ValueError:
        return False


def is_safe_proxy_url(target_url):
    """Prevent SSRF in /api/proxy by blocking loopback, private, link-local, and metadata IP ranges."""
    try:
        parsed = urlparse(target_url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").strip("[]")
        if not host:
            return False
        if host.lower() in ("localhost", "localhost.localdomain") or host.lower().endswith(".local"):
            return False
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        if not infos:
            return False
        for _, _, _, _, sockaddr in infos:
            ip_str = sockaddr[0].split("%")[0]
            ip = ipaddress.ip_address(ip_str)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                return False
        return True
    except Exception:
        return False

def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))  # UDP connect sends nothing; it just selects the outbound interface
        ip = s.getsockname()[0]
    except Exception:
        try:
            ip = socket.gethostbyname(socket.gethostname())
        except Exception:
            ip = "127.0.0.1"
    finally:
        s.close()
    return ip

LOCAL_IP = get_local_ip()

# Global State
class ReceiverState:
    def __init__(self):
        self.lock = threading.Lock()
        self.status = {
            "state": "idle",
            "stream": None,
            "currentTime": 0,
            "duration": 0,
            "volume": 1.0,
            "muted": False,
            "lastUpdate": time.time(),
            "youtubeRunning": False,
            "loginMode": False,
            "audioGuard": {"blocked": False, "reason": ""},
        }
        self.sse_queues = []
        self.receiver_sse_queues = []
        self.history = []
        self.jam_queue = []
        self.user_last_played_seq = {}
        self._seq_counter = 0
        self._priority_counter = 0

    def clear_jam(self):
        with self.lock:
            self.jam_queue = []

    def _next_seq_locked(self):
        self._seq_counter += 1
        return self._seq_counter

    def record_user_played(self, added_by):
        user_key = (added_by or "Guest").strip().lower() or "guest"
        with self.lock:
            self.user_last_played_seq[user_key] = self._next_seq_locked()

    def _sort_jam_locked(self):
        if len(self.jam_queue) <= 1:
            return
        pinned = [it for it in self.jam_queue if it.get("priority", 0) > 0]
        pinned.sort(key=lambda it: (-it.get("priority", 0), it.get("seq", 0)))

        standard = [it for it in self.jam_queue if it.get("priority", 0) == 0]
        by_user = {}
        user_first_seq = {}
        for it in standard:
            uk = (it.get("addedBy") or "Guest").strip().lower() or "guest"
            by_user.setdefault(uk, []).append(it)
            if uk not in user_first_seq or it["seq"] < user_first_seq[uk]:
                user_first_seq[uk] = it["seq"]

        round_map = {}
        for uk, items in by_user.items():
            items.sort(key=lambda x: (-x.get("votes", 0), x.get("seq", 0)))
            for r_idx, it in enumerate(items):
                round_map[it["id"]] = (
                    r_idx,
                    self.user_last_played_seq.get(uk, 0),
                    user_first_seq[uk],
                )

        standard.sort(
            key=lambda it: (
                -it.get("votes", 0),
                round_map[it["id"]][0],
                round_map[it["id"]][1],
                round_map[it["id"]][2],
                it.get("seq", 0),
            )
        )
        self.jam_queue = pinned + standard

    def has_jam_items(self):
        with self.lock:
            return len(self.jam_queue) > 0

    def get_jam_queue(self):
        with self.lock:
            return [dict(it) for it in self.jam_queue]

    def add_to_jam(self, item, play_next=False, voter_id=None):
        with self.lock:
            # Deduplicate if the exact videoId or URL is already waiting in the queue
            vid = item.get("videoId")
            url = item.get("url")
            for idx, existing in enumerate(self.jam_queue):
                if (vid and existing.get("videoId") == vid) or (url and existing.get("url") == url):
                    voter = voter_id or item.get("addedBy") or "anon"
                    voters = list(existing.get("voters") or [])
                    if voter not in voters:
                        voters.append(voter)
                        existing["voters"] = voters
                        existing["votes"] = len(voters)
                    if play_next:
                        self._priority_counter += 1
                        existing["priority"] = self._priority_counter
                    self._sort_jam_locked()
                    pos = next((i + 1 for i, x in enumerate(self.jam_queue) if x["id"] == existing["id"]), idx + 1)
                    return dict(existing), pos

            new_item = dict(item)
            new_item["id"] = uuid.uuid4().hex[:8]
            new_item["seq"] = self._next_seq_locked()
            new_item["addedAt"] = int(time.time())
            new_item["addedBy"] = (item.get("addedBy") or "Guest").strip() or "Guest"
            new_item["voters"] = []
            new_item["votes"] = 0
            if play_next:
                self._priority_counter += 1
                new_item["priority"] = self._priority_counter
            else:
                new_item["priority"] = 0

            self.jam_queue.append(new_item)
            self._sort_jam_locked()
            pos = next((i + 1 for i, x in enumerate(self.jam_queue) if x["id"] == new_item["id"]), len(self.jam_queue))
            return dict(new_item), pos

    def pop_next_jam(self):
        with self.lock:
            if not self.jam_queue:
                return None
            item = self.jam_queue.pop(0)
            uk = (item.get("addedBy") or "Guest").strip().lower() or "guest"
            self.user_last_played_seq[uk] = self._next_seq_locked()
            self._sort_jam_locked()
            return dict(item)

    def jam_action(self, action, item_id=None, client_id=None):
        with self.lock:
            if action == "clear":
                self.jam_queue = []
                return None
            target = next((it for it in self.jam_queue if it.get("id") == item_id), None)
            if not target:
                return None
            if action == "remove":
                self.jam_queue = [it for it in self.jam_queue if it.get("id") != item_id]
                self._sort_jam_locked()
                return dict(target)
            if action == "play_now":
                self.jam_queue = [it for it in self.jam_queue if it.get("id") != item_id]
                uk = (target.get("addedBy") or "Guest").strip().lower() or "guest"
                self.user_last_played_seq[uk] = self._next_seq_locked()
                self._sort_jam_locked()
                return dict(target)
            if action == "play_next":
                self._priority_counter += 1
                target["priority"] = self._priority_counter
                self._sort_jam_locked()
                return dict(target)
            if action == "vote":
                voter = (client_id or "anon").strip() or "anon"
                voters = list(target.get("voters") or [])
                if voter in voters:
                    voters.remove(voter)
                else:
                    voters.append(voter)
                target["voters"] = voters
                target["votes"] = len(voters)
                self._sort_jam_locked()
                return dict(target)
            return None

    def update_status(self, data):
        with self.lock:
            for k in ("state", "currentTime", "duration", "volume", "muted", "youtubeRunning", "loginMode", "audioGuard"):
                if k in data:
                    self.status[k] = data[k]
            if "stream" in data:
                new_stream = data["stream"]
                old_stream = self.status.get("stream")
                if isinstance(new_stream, dict) and isinstance(old_stream, dict):
                    # Preserve metadata (addedBy, channel, thumbnail) when autopilot updates progress on the same item
                    if old_stream.get("url") == new_stream.get("url"):
                        for meta_k in ("addedBy", "channel", "thumbnail", "videoId"):
                            if meta_k in old_stream and meta_k not in new_stream:
                                new_stream[meta_k] = old_stream[meta_k]
                self.status["stream"] = new_stream
            self.status["lastUpdate"] = time.time()

    def get_status(self):
        with self.lock:
            return dict(self.status)

    def add_history(self, stream):
        with self.lock:
            if not self.history or self.history[0].get("url") != stream.get("url"):
                self.history.insert(0, stream)
                if len(self.history) > 20:
                    self.history.pop()

    def get_history(self):
        with self.lock:
            return list(self.history)

    def register_sse(self, is_receiver=False):
        q = queue.Queue(maxsize=100)
        with self.lock:
            self.sse_queues.append(q)
            if is_receiver:
                self.receiver_sse_queues.append(q)
        return q

    def unregister_sse(self, q):
        with self.lock:
            if q in self.sse_queues:
                self.sse_queues.remove(q)
            if q in self.receiver_sse_queues:
                self.receiver_sse_queues.remove(q)

    def broadcast(self, event_type, payload, receivers_only=False):
        msg = f"event: {event_type}\ndata: {json.dumps(payload)}\n\n"
        with self.lock:
            targets = self.receiver_sse_queues if receivers_only else self.sse_queues
            dead_queues = []
            for q in targets:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    dead_queues.append(q)
            for dq in dead_queues:
                if dq in self.sse_queues:
                    self.sse_queues.remove(dq)
                if dq in self.receiver_sse_queues:
                    self.receiver_sse_queues.remove(dq)

state_mgr = ReceiverState()

YT_URL_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?.*?\bv=|tv\?.*?\bv=|shorts/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)
DIRECT_MEDIA_RE = re.compile(
    r"\.(m3u8|mp4|webm|mkv|mpd|m4v|mov)(\?|$)|/(hls|m3u8|manifest\.mpd|master\.txt|playlist\.txt|index\.txt)\b",
    re.I,
)
M3U8_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')


def rewrite_m3u8_manifest(manifest_text, base_url, referer=""):
    """Rewrite relative and absolute URLs inside an HLS .m3u8 playlist to route through /api/proxy."""
    ref_param = f"&referer={quote(referer, safe='')}" if referer else ""

    def _wrap(target_url):
        resolved = urljoin(base_url, target_url.strip())
        return f"/api/proxy?url={quote(resolved, safe='')}{ref_param}"

    out_lines = []
    for raw_line in manifest_text.splitlines():
        line = raw_line.strip()
        if not line:
            out_lines.append(raw_line)
            continue
        if line.startswith("#"):
            if 'URI="' in line:
                line = M3U8_URI_ATTR_RE.sub(lambda m: f'URI="{_wrap(m.group(1))}"', line)
            out_lines.append(line)
        else:
            out_lines.append(_wrap(line))
    return "\n".join(out_lines)


def wake_tv_and_screen():
    ps.wake_display()


def ensure_widevine_opted_in(profile_dir):
    """Ensure Brave Kiosk's Local State opts into Widevine DRM so Prime Video plays without a hidden prompt."""
    if not profile_dir:
        return
    try:
        os.makedirs(profile_dir, exist_ok=True)
        local_state_path = os.path.join(profile_dir, "Local State")
        data = {}
        if os.path.exists(local_state_path):
            try:
                with open(local_state_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
            if not isinstance(data, dict):
                data = {}
        brave_cfg = data.get("brave")
        if not isinstance(brave_cfg, dict):
            brave_cfg = {}
            data["brave"] = brave_cfg
        if brave_cfg.get("widevine_opted_in") is True:
            return
        brave_cfg["widevine_opted_in"] = True
        tmp_path = local_state_path + ".bc.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp_path, local_state_path)
    except Exception as e:
        print(f"[widevine] could not update Local State: {e}")


_kiosk_lock = threading.RLock()
_cast_generation = 0
_last_cast_at = 0.0
_last_wake_at = 0.0
_tv_guard_blocked = False


def find_free_port(preferred_port, host="127.0.0.1", span=15):
    """Return `preferred_port` if free, else probe subsequent ports, falling back to an ephemeral port."""
    for candidate in range(int(preferred_port), int(preferred_port) + span + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, candidate))
                return candidate
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def bind_http_server(host, preferred_port, handler_cls, strict=False, span=15):
    """Bind `ThreadingHTTPServer` on `preferred_port`, dynamically swapping ports if already in use."""
    ThreadingHTTPServer.allow_reuse_address = True
    candidates = [int(preferred_port)]
    if not strict:
        candidates.extend(range(int(preferred_port) + 1, int(preferred_port) + span + 1))
        candidates.append(0)

    last_err = None
    for port in candidates:
        try:
            server = ThreadingHTTPServer((host, port), handler_cls)
            actual_port = server.server_address[1]
            if actual_port != int(preferred_port):
                print(f"[server] Port {preferred_port} in use — dynamically swapped to port {actual_port}")
            return server, actual_port
        except OSError as e:
            last_err = e
    raise last_err


def launch_brave_kiosk(url, is_youtube=True, kiosk=True, wake=True):
    """Launch Brave in dedicated fullscreen kiosk mode (or normal windowed mode when kiosk=False for sign-in)."""
    global _last_wake_at, CDP_PORT
    with _kiosk_lock:
        ps.ensure_display_env()
        if wake:
            _last_wake_at = time.time()
            wake_tv_and_screen()
        try:
            # 1. Terminate any previous Kiosk instance (and wait for helpers to die) so flags apply fresh
            ps.kill_kiosk(KIOSK_DIR)
            ensure_widevine_opted_in(KIOSK_DIR)

            brave_bin = ps.ensure_browser()
            chosen_cdp = find_free_port(CDP_PORT, host="127.0.0.1")
            if chosen_cdp != CDP_PORT:
                print(f"[kiosk] CDP port {CDP_PORT} in use — swapped to {chosen_cdp}")
                CDP_PORT = chosen_cdp
                autopilot.port = chosen_cdp

            cmd = [
                brave_bin,
                f"--user-data-dir={KIOSK_DIR}",
                *(["--kiosk", "--start-fullscreen"] if kiosk else ["--start-maximized"]),
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-infobars",
                "--disable-session-crashed-bubble",
                "--hide-crash-restore-bubble",
                "--autoplay-policy=no-user-gesture-required",
                "--disable-features=Translate",
                "--overscroll-history-navigation=0",
                "--check-for-update-interval=31536000",
                "--simulate-outdated-no-au=Tue, 31 Dec 2099 23:59:59 GMT",
                "--disable-notifications",
                "--deny-permission-prompts",
                *ps.extra_browser_flags(),
                f"--remote-debugging-port={CDP_PORT}",
                "--remote-debugging-address=127.0.0.1",
                "--remote-allow-origins=*",
                f"--app={url}" if kiosk else url
            ]
            if is_youtube:
                cmd.append(f"--user-agent={SMART_TV_UA}")

            subprocess.Popen(cmd)

            def activate_window():
                time.sleep(0.6)
                ps.activate_kiosk(KIOSK_DIR, kiosk=kiosk)

            threading.Thread(target=activate_window, daemon=True).start()
        except Exception as e:
            print(f"Error launching Brave Kiosk: {e}")


AMAZON_HOST_RE = re.compile(r"^(?:[\w-]+\.)?(?:amazon\.[a-z.]+|primevideo\.com)$", re.I)
AMAZON_DETAIL_PATH_RE = re.compile(r"^(?:/[a-z]{2}(?:-[a-z]{2})?)?(?:/gp/video)?/detail/([A-Z0-9]{10,})(?:/.*)?$", re.I)
AMAZON_SEARCH_LINK_RE = re.compile(r'href="(/gp/video/detail/([A-Z0-9]{10,})[^"]*)"[^>]*?(?:aria-label="([^"]+)"|title="([^"]+)")?', re.I)


def normalize_amazon_url(url):
    """Ensure Amazon / Prime Video detail URLs include ?autoplay=1 so Brave Kiosk opens the player directly."""
    if not url:
        return url
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not AMAZON_HOST_RE.match(host):
            return url
        if not AMAZON_DETAIL_PATH_RE.match(parsed.path or ""):
            return url
        qs = parse_qs(parsed.query, keep_blank_values=True)
        if "autoplay" not in qs:
            qs["autoplay"] = ["1"]
        new_query = urlencode(qs, doseq=True)
        scheme = "https" if parsed.scheme in ("http", "https", "") else parsed.scheme
        return urlunparse((scheme, parsed.netloc, parsed.path, parsed.params, new_query, ""))
    except Exception:
        return url


def amazon_search(query, limit=8):
    """
    Search Amazon Prime Video catalog when HTML results are available,
    falling back to a direct Prime Video TV search link if bot-gated.
    """
    q = (query or "").strip()
    if not q:
        return []
    search_url = f"https://www.amazon.com/gp/video/search?ie=UTF8&phrase={quote(q)}"
    results = []
    try:
        req = urllib.request.Request(
            search_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urllib.request.urlopen(req, timeout=8) as r:
            html = r.read(350000).decode("utf-8", errors="ignore")
        seen = set()
        for m in AMAZON_SEARCH_LINK_RE.finditer(html):
            asin = m.group(2)
            if asin in seen:
                continue
            title = (m.group(3) or m.group(4) or "").strip()
            if not title or len(title) < 2:
                continue
            seen.add(asin)
            results.append({
                "id": asin,
                "title": title,
                "subtitle": "Prime Video • Autoplay",
                "thumbnail": "",
                "url": f"https://www.amazon.com/gp/video/detail/{asin}?autoplay=1",
                "source": "webpage",
            })
            if len(results) >= limit:
                break
    except Exception:
        pass

    if not results:
        results.append({
            "id": "",
            "title": f"Search Prime Video on TV: {q}",
            "subtitle": "Opens Prime Video search results in Brave Kiosk",
            "thumbnail": "",
            "url": search_url,
            "source": "webpage",
        })
    return results


def build_stream_item(data):
    url = (data.get("url") or "").strip()
    vid = (data.get("videoId") or "").strip()
    if not vid and url:
        yt_match = YT_URL_RE.search(url)
        if yt_match:
            vid = yt_match.group(1)

    added_by = (data.get("addedBy") or "Guest").strip() or "Guest"
    if vid:
        yt_url = f"https://www.youtube.com/tv?v={vid}"
        title = (data.get("title") or "").strip()
        channel = (data.get("channel") or "").strip()
        thumbnail = (data.get("thumbnail") or "").strip()
        if not title or title.startswith("YouTube ("):
            meta = yt_oembed(vid)
            title = meta.get("title") or title or f"YouTube ({vid})"
            channel = channel or meta.get("channel") or ""
            thumbnail = thumbnail or meta.get("thumbnail") or ""
        if not thumbnail:
            thumbnail = f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"
        return {
            "url": yt_url,
            "videoId": vid,
            "title": title,
            "channel": channel,
            "thumbnail": thumbnail,
            "pageUrl": data.get("pageUrl") or url or yt_url,
            "source": "youtube",
            "addedBy": added_by,
            "timestamp": int(time.time()),
        }

    referer = (data.get("referer") or data.get("pageUrl") or "").strip()
    stream_type = (data.get("streamType") or "").strip()
    explicit_source = (data.get("source") or "").strip().lower()

    is_direct_stream = (
        explicit_source == "stream"
        or bool(stream_type)
        or bool(DIRECT_MEDIA_RE.search(url))
    )
    source = "stream" if (is_direct_stream and explicit_source != "webpage") else "webpage"
    if source == "webpage":
        url = normalize_amazon_url(url)

    title = (data.get("title") or "").strip()
    if not title:
        parsed_u = urlparse(url)
        host_label = (parsed_u.netloc or "").replace("www.", "")
        tail = parsed_u.path.rstrip("/").split("/")[-1] if parsed_u.path else ""
        if source == "webpage" and host_label:
            title = f"{host_label} • {tail}" if tail else host_label
        else:
            title = tail or "Video Stream"

    proxy_url = ""
    if source == "stream" and url:
        ref_q = f"&referer={quote(referer, safe='')}" if referer else ""
        proxy_url = f"/api/proxy?url={quote(url, safe='')}{ref_q}"

    return {
        "url": url,
        "proxyUrl": proxy_url,
        "referer": referer,
        "streamType": stream_type,
        "videoId": None,
        "title": title,
        "channel": (data.get("channel") or "").strip(),
        "thumbnail": (data.get("thumbnail") or "").strip(),
        "pageUrl": data.get("pageUrl", ""),
        "source": source,
        "addedBy": added_by,
        "timestamp": int(time.time()),
    }


def play_stream_item(stream_info):
    """
    Aggressively bump whatever is currently on the TV (Prime Video, YouTube,
    HLS stream, Spotify, or windowed sign-in) straight to `stream_info`.
    """
    global _cast_generation, _last_cast_at, _last_wake_at, _tv_guard_blocked
    with _kiosk_lock:
        _cast_generation += 1
        _last_cast_at = time.time()
        _last_wake_at = _last_cast_at
        _tv_guard_blocked = False

        state_mgr.clear_jam()
        state_mgr.record_user_played(stream_info.get("addedBy"))
        state_mgr.add_history(stream_info)
        if (state_mgr.get_status().get("stream") or {}).get("url") == "spotify":
            ps.stop_spotify_if_active()

        if stream_info.get("source") == "youtube" or stream_info.get("videoId"):
            vid = stream_info["videoId"]
            yt_url = f"https://www.youtube.com/tv?v={vid}"
            was_login_mode = state_mgr.get_status().get("loginMode", False)
            autopilot.prepare_for_cast(video_id=vid, is_youtube=True)
            state_mgr.update_status({
                "state": "playing",
                "youtubeRunning": True,
                "loginMode": False,
                "stream": stream_info,
                "currentTime": 0,
                "audioGuard": {"blocked": False, "reason": ""},
            })
            if autopilot.page_alive() and not was_login_mode:
                wake_tv_and_screen()
                ps.activate_kiosk(KIOSK_DIR)
                if not autopilot.navigate_video(vid):
                    launch_brave_kiosk(yt_url, is_youtube=True)
            else:
                launch_brave_kiosk(yt_url, is_youtube=True)
        elif stream_info.get("source") == "webpage":
            # Open the streaming site directly in Brave Kiosk (kills YouTube/Prime cleanly first)
            autopilot.prepare_for_cast(video_id=None, is_youtube=False)
            state_mgr.update_status({
                "state": "playing",
                "youtubeRunning": False,
                "loginMode": False,
                "stream": stream_info,
                "currentTime": 0,
                "audioGuard": {"blocked": False, "reason": ""},
            })
            launch_brave_kiosk(stream_info["url"], is_youtube=False)
        else:
            was_login_mode = state_mgr.get_status().get("loginMode", False)
            autopilot.prepare_for_cast(video_id=None, is_youtube=False)
            state_mgr.update_status({
                "state": "playing",
                "youtubeRunning": False,
                "loginMode": False,
                "stream": stream_info,
                "currentTime": 0,
                "audioGuard": {"blocked": False, "reason": ""},
            })
            has_active_receiver = (
                not was_login_mode
                and len(state_mgr.receiver_sse_queues) > 0
                and not autopilot.page_alive()
                and not autopilot.web_cinema_alive()
            )
            if not has_active_receiver:
                launch_brave_kiosk(f"http://localhost:{PORT}/receiver", is_youtube=False)
            else:
                wake_tv_and_screen()
                ps.activate_kiosk(KIOSK_DIR)
            state_mgr.broadcast("LOAD", stream_info, receivers_only=True)

        state_mgr.broadcast("JAM_UPDATE", state_mgr.get_jam_queue())


def is_anything_playing():
    st = state_mgr.get_status()
    if st.get("loginMode"):
        return False
    if autopilot.is_actively_playing() or autopilot.web_cinema_alive():
        return True
    if (
        st.get("state") == "playing"
        and not st.get("youtubeRunning")
        and len(state_mgr.receiver_sse_queues) > 0
        and (time.time() - st.get("lastUpdate", 0) < 15.0)
    ):
        return True
    if st.get("state") == "playing" and (st.get("stream") or {}).get("url") == "spotify" and ps.is_spotify_running():
        return True
    return False


def stop_playback_quietly(reason="TV input swapped"):
    """
    Silence Brave Kiosk and Spotify Connect without waking the display or stealing the TV input back.
    """
    global _tv_guard_blocked
    with _kiosk_lock:
        _tv_guard_blocked = True
        print(f"[tv-guard] Stopping playback quietly: {reason}")
        autopilot.prepare_for_cast(video_id=None, is_youtube=False)
        state_mgr.broadcast("CONTROL", {"action": "stop", "value": None}, receivers_only=True)
        ps.kill_kiosk(KIOSK_DIR)
        ps.stop_spotify_if_active()
        state_mgr.update_status({
            "state": "idle",
            "youtubeRunning": False,
            "loginMode": False,
            "stream": None,
            "currentTime": 0,
            "duration": 0,
            "audioGuard": {"blocked": True, "reason": reason},
        })


class TvSwapGuard:
    """
    Stateful detector for TV input swaps and HDMI audio disconnects so the laptop
    never keeps playing audio out of built-in speakers after the TV switches away.
    Debounces transient blips (such as macOS clamshell lid-close display/audio
    reconfiguration) across `confirm_polls` consecutive checks before halting.
    """

    def __init__(self, confirm_polls=3):
        self.confirm_polls = max(1, int(confirm_polls))
        self.saw_external_audio = False
        self.saw_external_awake = False
        self.saw_external_present = False
        self._fault_streak = 0

    def evaluate(self, audio, disp, media_active, login_mode, within_wake_grace):
        audio_ok = bool(audio.get("supported"))
        disp_ok = bool(disp.get("supported"))

        cur_is_builtin = bool(audio.get("isBuiltinSpeaker")) if audio_ok else False
        cur_external_audio = bool(audio_ok and not cur_is_builtin)
        cur_ext_present = bool(disp_ok and disp.get("externalCount", 0) > 0)
        cur_ext_awake = bool(disp_ok and disp.get("externalAwake"))

        clear_block = False
        if cur_external_audio:
            self.saw_external_audio = True
            clear_block = True
        if cur_ext_present:
            self.saw_external_present = True
        if cur_ext_awake:
            self.saw_external_awake = True

        candidate_reason = None
        if media_active and not login_mode:
            if audio_ok and cur_is_builtin and self.saw_external_audio:
                candidate_reason = f"Audio output fell back to {audio.get('name') or 'built-in speakers'}"
            elif disp_ok and not within_wake_grace:
                if self.saw_external_awake and not cur_ext_awake:
                    candidate_reason = "External TV display went asleep or disconnected"
                elif self.saw_external_present and not cur_ext_present:
                    candidate_reason = "External TV display disconnected"
                elif cur_ext_present and not cur_ext_awake:
                    candidate_reason = "External TV display is asleep"

        if candidate_reason:
            self._fault_streak += 1
            if self._fault_streak >= self.confirm_polls:
                self._fault_streak = 0
                return candidate_reason, clear_block
            return None, clear_block

        self._fault_streak = 0
        if not media_active and not cur_external_audio and not cur_ext_present:
            self.saw_external_audio = False
            self.saw_external_awake = False
            self.saw_external_present = False
        return None, clear_block


_tv_guard = TvSwapGuard()


def _tv_swap_guard_loop():
    """Poll audio output & external display state and stop playback quietly on TV input swap."""
    global _tv_guard_blocked
    if os.environ.get("BRAVECAST_TV_AUDIO_GUARD") == "0":
        return

    while True:
        try:
            audio = ps.get_audio_output_info()
            disp = ps.get_display_state()
            media_active = (
                is_anything_playing()
                or autopilot.page_alive()
                or autopilot.web_cinema_alive()
            )
            within_wake_grace = (time.time() - max(_last_cast_at, _last_wake_at)) < 12.0
            login_mode = bool(state_mgr.get_status().get("loginMode"))

            stop_reason, clear_block = _tv_guard.evaluate(
                audio, disp, media_active=media_active, login_mode=login_mode, within_wake_grace=within_wake_grace
            )
            if clear_block and _tv_guard_blocked:
                _tv_guard_blocked = False
                state_mgr.update_status({"audioGuard": {"blocked": False, "reason": ""}})
            if stop_reason:
                stop_playback_quietly(stop_reason)
        except Exception as e:
            print(f"[tv-guard] warning: {e}")

        time.sleep(1.5)


def handle_autopilot_jam_pop():
    item = state_mgr.pop_next_jam()
    if not item:
        return None
    state_mgr.add_history(item)
    state_mgr.broadcast("JAM_UPDATE", state_mgr.get_jam_queue())
    if item.get("videoId"):
        state_mgr.update_status({
            "state": "playing",
            "youtubeRunning": True,
            "stream": item,
            "currentTime": 0,
        })
        return item
    play_stream_item(item)
    return {"handled_externally": True}


autopilot = YouTubeAutopilot(
    CDP_PORT,
    is_youtube_running=lambda: state_mgr.get_status().get("youtubeRunning", False),
    on_player_state=state_mgr.update_status,
    pop_jam_next=handle_autopilot_jam_pop,
    has_jam_items=state_mgr.has_jam_items,
    is_login_mode=lambda: state_mgr.get_status().get("loginMode", False),
    should_allow_autoplay=lambda: not _tv_guard_blocked,
)


def start_caffeinate():
    keep_awake = ps.KeepAwake()
    keep_awake.start()
    return keep_awake


# --- DIAL SSDP SERVER ---
class DialSsdpServer(threading.Thread):
    def __init__(self, local_ip, port):
        super().__init__(daemon=True)
        self.local_ip = local_ip
        self.port = port
        self.mcast_group = "239.255.255.250"
        self.mcast_port = 1900

    def _notify_loop(self):
        """Broadcast periodic ssdp:alive NOTIFY packets so Chrome/DIAL clients discover us even if OS SSDPSRV shares port 1900."""
        location = f"http://{self.local_ip}:{self.port}/dd.xml"
        notify_msg = (
            "NOTIFY * HTTP/1.1\r\n"
            f"HOST: {self.mcast_group}:{self.mcast_port}\r\n"
            "CACHE-CONTROL: max-age=1800\r\n"
            f"LOCATION: {location}\r\n"
            "NT: urn:dial-multiscreen-org:service:dial:1\r\n"
            "NTS: ssdp:alive\r\n"
            f"SERVER: {platform.system()}/{platform.release()} UPnP/1.1 BraveCast/2.0\r\n"
            f"USN: uuid:{DEVICE_UUID}::urn:dial-multiscreen-org:service:dial:1\r\n"
            "\r\n"
        ).encode("utf-8")
        while True:
            try:
                nsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                nsock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 4)
                try:
                    nsock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.local_ip))
                except OSError:
                    pass
                nsock.sendto(notify_msg, (self.mcast_group, self.mcast_port))
                nsock.close()
            except Exception:
                pass
            time.sleep(15)

    def _refresh_multicast_membership(self, sock):
        """Leave & rejoin 239.255.255.250 so Wi-Fi routers with aggressive IGMP snooping keep forwarding M-SEARCH."""
        for iface in (self.local_ip, "0.0.0.0"):
            try:
                mreq = struct.pack("4s4s", socket.inet_aton(self.mcast_group), socket.inet_aton(iface))
                try:
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_DROP_MEMBERSHIP, mreq)
                except OSError:
                    pass
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                return
            except OSError:
                continue

    def run(self):
        print(f"[dial] SSDP Responder listening on {self.mcast_group}:{self.mcast_port}...")
        threading.Thread(target=self._notify_loop, daemon=True).start()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except AttributeError:
                pass

            # Always bind INADDR_ANY ("") so multicast 239.255.255.250 packets are received on all OSes
            # (binding a unicast local_ip on Windows drops multicast destination packets).
            sock.bind(("", self.mcast_port))
            sock.settimeout(45.0)
            self._refresh_multicast_membership(sock)
        except Exception as e:
            print(f"[dial] Could not bind SSDP port 1900: {e}")
            return

        last_igmp_refresh = time.time()
        while True:
            try:
                data, addr = sock.recvfrom(2048)
                msg = data.decode("utf-8", errors="ignore")
                if "M-SEARCH" in msg and ("urn:dial-multiscreen-org:service:dial:1" in msg or "ssdp:all" in msg):
                    location = f"http://{self.local_ip}:{self.port}/dd.xml"
                    response = (
                        "HTTP/1.1 200 OK\r\n"
                        f"LOCATION: {location}\r\n"
                        "CACHE-CONTROL: max-age=1800\r\n"
                        "EXT:\r\n"
                        "BOOTID.UPNP.ORG: 1\r\n"
                        f"SERVER: {platform.system()}/{platform.release()} UPnP/1.1 BraveCast/2.0\r\n"
                        "ST: urn:dial-multiscreen-org:service:dial:1\r\n"
                        f"USN: uuid:{DEVICE_UUID}::urn:dial-multiscreen-org:service:dial:1\r\n"
                        f"WAKEUP: MAC={MAC_ADDR};Timeout=10\r\n"
                        "\r\n"
                    )
                    sock.sendto(response.encode("utf-8"), addr)
            except socket.timeout:
                self._refresh_multicast_membership(sock)
                last_igmp_refresh = time.time()
                continue
            except Exception as e:
                time.sleep(1)
            if time.time() - last_igmp_refresh >= 45.0:
                self._refresh_multicast_membership(sock)
                last_igmp_refresh = time.time()


# --- HTTP HANDLER ---
class BraveCastHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def send_cors_headers(self):
        origin = self.headers.get("Origin", "").strip()
        path = urlparse(self.path).path
        if origin and is_allowed_origin(origin, path):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-BraveCast-Pin")

    def _reject_disallowed_origin(self):
        origin = self.headers.get("Origin", "").strip()
        path = urlparse(self.path).path
        if path.startswith("/apps/"):
            return False
        if origin and not is_allowed_origin(origin, path):
            print(f"[security] Blocked disallowed Origin {origin!r} on {path}")
            self.close_connection = True
            self.send_json({"error": "Origin not allowed"}, 403)
            return True
        return False

    def _check_pin(self, parsed_query=""):
        if not API_PIN:
            return True
        provided = (self.headers.get("X-BraveCast-Pin") or "").strip()
        if not provided:
            auth = (self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
        if not provided and parsed_query:
            provided = (parse_qs(parsed_query).get("pin") or [""])[0].strip()
        if provided and hmac.compare_digest(provided, API_PIN):
            return True
        self.close_connection = True
        self.send_json({"error": "Unauthorized: invalid or missing PIN", "pinRequired": True}, 401)
        return False

    def do_OPTIONS(self):
        if self._reject_disallowed_origin():
            return
        self.send_response(204)
        self.send_cors_headers()
        self.end_headers()

    def read_body(self):
        content_len = int(self.headers.get("Content-Length", 0))
        if content_len == 0:
            return ""
        return self.rfile.read(content_len).decode("utf-8", errors="ignore")

    def read_json_body(self):
        body = self.read_body()
        try:
            return json.loads(body)
        except Exception:
            return {}

    def send_json(self, data, status_code=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status_code)
        self.send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_xml(self, xml_str, status_code=200, extra_headers=None):
        body = xml_str.encode("utf-8")
        self.send_response(status_code)
        self.send_cors_headers()
        self.send_header("Content-Type", "application/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def serve_file(self, filepath, content_type):
        if not os.path.exists(filepath):
            self.send_response(404)
            self.send_cors_headers()
            self.end_headers()
            self.wfile.write(b"File not found")
            return

        with open(filepath, "rb") as f:
            content = f.read()

        self.send_response(200)
        self.send_cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/dd.xml":
            app_url = f"http://{LOCAL_IP}:{PORT}/apps/"
            xml = f"""<?xml version="1.0" encoding="utf-8"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <specVersion><major>1</major><minor>0</minor></specVersion>
  <device>
    <deviceType>urn:schemas-upnp-org:device:tvdevice:1</deviceType>
    <friendlyName>{FRIENDLY_NAME}</friendlyName>
    <manufacturer>Google</manufacturer>
    <modelName>BraveCast</modelName>
    <UDN>uuid:{DEVICE_UUID}</UDN>
    <serviceList>
      <service>
        <serviceType>urn:dial-multiscreen-org:service:dial:1</serviceType>
        <serviceId>urn:dial-multiscreen-org:serviceId:dial</serviceId>
        <controlURL>/apps</controlURL>
        <eventSubURL></eventSubURL>
        <SCPDURL></SCPDURL>
      </service>
    </serviceList>
  </device>
</root>"""
            self.send_xml(xml, extra_headers={"Application-URL": app_url})
            return

        if path in ("/apps/YouTube", "/apps/YouTube/"):
            st = state_mgr.get_status()
            yt_running = st.get("youtubeRunning", False)
            state_val = "running" if yt_running else "stopped"
            link_tag = '<link rel="run" href="run"/>' if yt_running else ""

            xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<service xmlns="urn:dial-multiscreen-org:schemas:dial" dialVer="2.1">
  <name>YouTube</name>
  <options allowStop="true"/>
  <state>{state_val}</state>
  {link_tag}
</service>"""
            self.send_xml(xml)
            return

        if path == "/api/ping":
            self.send_json({
                "status": "ok",
                "device": socket.gethostname(),
                "name": FRIENDLY_NAME,
                "version": "2.0",
                "localIp": LOCAL_IP,
                "port": PORT,
                "pinRequired": bool(API_PIN),
                "dial": "active",
                "spotify": "active",
                "receiverUrl": f"http://localhost:{PORT}/receiver"
            })
            return

        if path == "/api/status":
            st = state_mgr.get_status()
            st["history"] = state_mgr.get_history()
            st["jamQueue"] = state_mgr.get_jam_queue()
            st["autoplay"] = autopilot.status()
            st["codeVersion"] = updater.get_local_version()
            st["localIp"] = LOCAL_IP
            st["port"] = PORT
            st["pinRequired"] = bool(API_PIN)
            self.send_json(st)
            return

        if path == "/api/update":
            self.send_json(updater.check_for_update())
            return

        if path == "/api/autostart":
            self.send_json(ps.get_autostart_enabled())
            return

        if path == "/api/doctor":
            params = parse_qs(parsed.query)
            run_cdp = (params.get("cdp") or ["0"])[0] == "1"
            self.send_json(doctor.run_all_checks(include_headless_cdp=run_cdp))
            return

        if path == "/api/proxy":
            params = parse_qs(parsed.query)
            target_url = (params.get("url") or [""])[0].strip()
            referer = (params.get("referer") or [""])[0].strip()
            if not target_url.startswith(("http://", "https://")) or not is_safe_proxy_url(target_url):
                self.send_json({"error": "Invalid or disallowed proxy target URL"}, 400)
                return

            parsed_target = urlparse(target_url)
            parsed_ref = urlparse(referer) if referer else parsed_target
            origin = f"{parsed_ref.scheme}://{parsed_ref.netloc}" if parsed_ref.netloc else ""
            req_headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept": "*/*",
            }
            if referer:
                req_headers["Referer"] = referer
            elif origin:
                req_headers["Referer"] = origin + "/"
            if origin:
                req_headers["Origin"] = origin
            if "Range" in self.headers:
                req_headers["Range"] = self.headers["Range"]

            try:
                req = urllib.request.Request(target_url, headers=req_headers)
                with urllib.request.urlopen(req, timeout=15) as up:
                    status_code = getattr(up, "status", 200)
                    final_url = up.geturl() or target_url
                    ct = (up.headers.get("Content-Type") or "application/octet-stream").lower()
                    is_m3u8_hint = (
                        "mpegurl" in ct
                        or ".m3u8" in final_url.lower()
                        or final_url.lower().endswith(("/master.txt", "/playlist.txt", "/index.txt"))
                    )
                    first_chunk = up.read(65536)
                    if is_m3u8_hint or first_chunk.lstrip().startswith(b"#EXTM3U"):
                        raw_bytes = first_chunk + up.read()
                        text = raw_bytes.decode("utf-8", errors="replace")
                        rewritten = rewrite_m3u8_manifest(text, final_url, referer=referer).encode("utf-8")
                        self.send_response(200)
                        self.send_cors_headers()
                        self.send_header("Content-Type", "application/vnd.apple.mpegurl; charset=utf-8")
                        self.send_header("Content-Length", str(len(rewritten)))
                        self.end_headers()
                        self.wfile.write(rewritten)
                        return

                    self.send_response(status_code)
                    self.send_cors_headers()
                    self.send_header("Content-Type", up.headers.get("Content-Type") or "application/octet-stream")
                    for h_name in ("Content-Length", "Content-Range", "Accept-Ranges"):
                        if up.headers.get(h_name):
                            self.send_header(h_name, up.headers.get(h_name))
                    self.end_headers()
                    if first_chunk:
                        self.wfile.write(first_chunk)
                    while True:
                        buf = up.read(65536)
                        if not buf:
                            break
                        self.wfile.write(buf)
            except (ConnectionResetError, BrokenPipeError):
                pass
            except Exception as e:
                self.send_json({"error": f"Proxy fetch failed: {e}"}, 502)
            return

        if path == "/api/youtube/search":
            params = parse_qs(parsed.query)
            q = (params.get("q") or [""])[0].strip()
            if not q:
                self.send_json({"results": []})
                return
            try:
                results = yt_search(q, limit=6)
                self.send_json({"results": results})
            except Exception as e:
                self.send_json({"error": str(e), "results": []}, 500)
            return

        if path == "/api/amazon/search":
            params = parse_qs(parsed.query)
            q = (params.get("q") or [""])[0].strip()
            if not q:
                self.send_json({"results": []})
                return
            try:
                results = amazon_search(q, limit=8)
                self.send_json({"results": results})
            except Exception as e:
                self.send_json({"error": str(e), "results": []}, 500)
            return

        if path == "/api/events":
            params = parse_qs(parsed.query)
            is_receiver = (params.get("role") or [""])[0] == "receiver"
            self.send_response(200)
            self.send_cors_headers()
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            q = state_mgr.register_sse(is_receiver=is_receiver)
            init_msg = f"event: INIT\ndata: {json.dumps(state_mgr.get_status())}\n\n"
            try:
                self.wfile.write(init_msg.encode("utf-8"))
                self.wfile.flush()
                while True:
                    try:
                        msg = q.get(timeout=15.0)
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
            except (ConnectionResetError, BrokenPipeError):
                pass
            finally:
                state_mgr.unregister_sse(q)
            return

        if path in ("/", "/receiver"):
            self.serve_file(os.path.join(DIR_PATH, "receiver.html"), "text/html; charset=utf-8")
            return

        if path == "/hls.min.js":
            self.serve_file(os.path.join(DIR_PATH, "hls.min.js"), "application/javascript")
            return

        self.send_response(404)
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(b"Not Found")

    def do_POST(self):
        global _last_cast_at, _last_wake_at, _tv_guard_blocked
        if self._reject_disallowed_origin():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/") and path != "/api/receiver/status":
            if not self._check_pin(parsed.query):
                return

        if path in ("/apps/YouTube", "/apps/YouTube/"):
            raw_body = self.read_body()
            yt_url = "https://www.youtube.com/tv"
            params = parse_qs(raw_body)
            if not params:
                params = parse_qs(parsed.query)

            query_parts = []
            if "pairingCode" in params:
                query_parts.append(f"pairingCode={params['pairingCode'][0]}")
            if "v" in params:
                query_parts.append(f"v={params['v'][0]}")
            if "t" in params:
                query_parts.append(f"t={params['t'][0]}")

            if query_parts:
                yt_url = f"https://www.youtube.com/tv?{'&'.join(query_parts)}"

            dial_vid = params["v"][0] if "v" in params else None
            if dial_vid:
                item = build_stream_item({"videoId": dial_vid, "addedBy": "Phone (Cast)"})
                play_stream_item(item)
            elif not autopilot.page_alive() or state_mgr.get_status().get("loginMode") or "pairingCode" in params:
                with _kiosk_lock:
                    _last_cast_at = time.time()
                    _last_wake_at = _last_cast_at
                    _tv_guard_blocked = False
                    state_mgr.clear_jam()
                    ps.stop_spotify_if_active()
                    autopilot.prepare_for_cast(video_id=None, is_youtube=True)
                    state_mgr.update_status({
                        "state": "playing",
                        "youtubeRunning": True,
                        "loginMode": False,
                        "stream": {"url": yt_url, "title": "YouTube on TV (Ad-Free)", "source": "dial"},
                        "audioGuard": {"blocked": False, "reason": ""},
                    })
                    launch_brave_kiosk(yt_url, is_youtube=True)

            self.send_response(201)
            self.send_cors_headers()
            self.send_header("Location", f"http://{LOCAL_IP}:{PORT}/apps/YouTube/run")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/api/youtube":
            url = "https://www.youtube.com/tv"
            with _kiosk_lock:
                _last_cast_at = time.time()
                _last_wake_at = _last_cast_at
                _tv_guard_blocked = False
                state_mgr.clear_jam()
                ps.stop_spotify_if_active()
                was_login = state_mgr.get_status().get("loginMode", False)
                if not autopilot.page_alive() or was_login:
                    autopilot.prepare_for_cast(video_id=None, is_youtube=True)
                    launch_brave_kiosk(url, is_youtube=True)
                else:
                    wake_tv_and_screen()
                    ps.activate_kiosk(KIOSK_DIR)
                state_mgr.update_status({
                    "state": "playing",
                    "youtubeRunning": True,
                    "loginMode": False,
                    "stream": {"url": url, "title": "YouTube on TV (Ad-Free)", "source": "youtube"},
                    "audioGuard": {"blocked": False, "reason": ""},
                })
            self.send_json({"success": True, "message": "YouTube TV opened in Brave Kiosk"})
            return

        if path == "/api/amazon":
            data = self.read_json_body()
            raw_url = (data.get("url") or "https://www.amazon.com/gp/video/storefront").strip()
            url = normalize_amazon_url(raw_url) or "https://www.amazon.com/gp/video/storefront"
            item = build_stream_item({
                "url": url,
                "title": (data.get("title") or "Amazon Prime Video").strip(),
                "source": "webpage",
                "addedBy": data.get("addedBy") or "Remote",
            })
            play_stream_item(item)
            self.send_json({"success": True, "message": "Prime Video opened in Brave Kiosk"})
            return

        if path in ("/api/amazon/login", "/api/kiosk/login"):
            data = self.read_json_body()
            raw_url = (data.get("url") or "https://www.amazon.com/gp/video/storefront").strip()
            url = raw_url if raw_url.startswith(("http://", "https://")) else "https://www.amazon.com/gp/video/storefront"
            with _kiosk_lock:
                _last_wake_at = time.time()
                _tv_guard_blocked = False
                ps.stop_spotify_if_active()
                autopilot.prepare_for_cast(video_id=None, is_youtube=False)
                launch_brave_kiosk(url, is_youtube=False, kiosk=False)
                state_mgr.update_status({
                    "state": "playing",
                    "youtubeRunning": False,
                    "loginMode": True,
                    "stream": {"url": url, "title": "Prime Video (Windowed Sign-In)", "source": "webpage"},
                    "audioGuard": {"blocked": False, "reason": ""},
                })
            self.send_json({"success": True, "loginMode": True, "message": "Windowed Brave sign-in opened on TV"})
            return

        if path == "/api/kiosk/exit-login":
            with _kiosk_lock:
                autopilot.prepare_for_cast(video_id=None, is_youtube=False)
                launch_brave_kiosk(f"http://localhost:{PORT}/receiver", is_youtube=False, kiosk=True)
                state_mgr.update_status({
                    "state": "idle",
                    "youtubeRunning": False,
                    "loginMode": False,
                    "stream": None
                })
            self.send_json({"success": True, "loginMode": False, "message": "Returned to BraveCast Kiosk"})
            return

        if path in ("/api/cast", "/api/jam/add"):
            data = self.read_json_body()
            url = (data.get("url") or "").strip()
            vid = (data.get("videoId") or "").strip()
            if not url and not vid:
                self.send_json({"error": "No url or videoId provided"}, 400)
                return

            stream_info = build_stream_item(data)
            play_stream_item(stream_info)
            self.send_json({
                "success": True,
                "queued": False,
                "message": f"Playing '{stream_info['title']}' on {FRIENDLY_NAME}",
                "stream": stream_info,
                "jamQueue": [],
            })
            return

        if path == "/api/jam/action":
            data = self.read_json_body()
            action = (data.get("action") or "").strip()
            item_id = (data.get("id") or "").strip()
            client_id = (data.get("clientId") or "").strip()
            if not action:
                self.send_json({"error": "No action provided"}, 400)
                return

            target = state_mgr.jam_action(action, item_id=item_id, client_id=client_id)
            if action == "play_now" and target:
                play_stream_item(target)
            else:
                state_mgr.broadcast("JAM_UPDATE", state_mgr.get_jam_queue())
            self.send_json({
                "success": True,
                "action": action,
                "target": target,
                "jamQueue": state_mgr.get_jam_queue(),
            })
            return

        if path == "/api/control":
            data = self.read_json_body()
            action = data.get("action")
            value = data.get("value")

            if not action:
                self.send_json({"error": "No action provided"}, 400)
                return

            if action in ("play", "toggle"):
                ps.wake_display()

            if action in ("skip", "next"):
                if autopilot.page_alive():
                    autopilot.skip()
                elif state_mgr.has_jam_items():
                    nxt = state_mgr.pop_next_jam()
                    if nxt:
                        play_stream_item(nxt)
                elif autopilot.web_cinema_alive():
                    autopilot.control("next", None)
                else:
                    state_mgr.broadcast("CONTROL", {"action": "next", "value": None})
                self.send_json({"success": True, "action": action, "jamQueue": state_mgr.get_jam_queue()})
                return

            if action == "toggle_autoplay":
                autopilot.enabled = not autopilot.enabled
                self.send_json({"success": True, "action": action, "autoplay": autopilot.status()})
                return

            if action == "stop":
                with _kiosk_lock:
                    autopilot.prepare_for_cast(video_id=None, is_youtube=False)
                    ps.stop_spotify_if_active()
                    if autopilot.page_alive() or autopilot.web_cinema_alive() or state_mgr.get_status().get("loginMode"):
                        launch_brave_kiosk(f"http://localhost:{PORT}/receiver", is_youtube=False, wake=False)
                    state_mgr.update_status({"state": "idle", "youtubeRunning": False, "loginMode": False, "stream": None})

            if action in ("toggle", "play", "pause", "seek", "mute", "volume", "fullscreen"):
                autopilot.control(action, value)

            state_mgr.broadcast("CONTROL", {"action": action, "value": value}, receivers_only=True)
            self.send_json({"success": True, "action": action, "value": value})
            return

        if path == "/api/wake":
            _last_wake_at = time.time()
            _tv_guard_blocked = False
            ps.wake_display()
            self.send_json({"success": True})
            return

        if path == "/api/autostart":
            data = self.read_json_body()
            if "enabled" not in data:
                self.send_json({"ok": False, "error": "Missing 'enabled' boolean"}, 400)
                return
            res = ps.set_autostart_enabled(bool(data["enabled"]))
            self.send_json(res, 200 if res.get("ok") else 500)
            return

        if path == "/api/update":
            data = self.read_json_body()
            force = bool(data.get("force", True))
            res = updater.apply_update(force=force)
            self.send_json(res)
            if res.get("updated"):
                _schedule_restart(1.0)
            return

        if path == "/api/receiver/status":
            data = self.read_json_body()
            if data.get("state") == "ended" and state_mgr.has_jam_items():
                nxt = state_mgr.pop_next_jam()
                if nxt:
                    play_stream_item(nxt)
                    self.send_json({"success": True, "advanced": True})
                    return
                data["state"] = "idle"
            state_mgr.update_status(data)
            self.send_json({"success": True})
            return

        self.send_response(404)
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(b"Endpoint not found")

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/apps/YouTube/run", "/apps/YouTube/run/"):
            state_mgr.update_status({"youtubeRunning": False, "state": "idle"})
            self.send_response(200)
            self.send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        self.send_response(404)
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(b"Not found")

    def log_message(self, format, *args):
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {args[0]} {args[1]}\n")


_HTTP_SERVER = None


def _schedule_restart(delay=1.0):
    """Gracefully replace the running daemon process with the newly updated code."""
    def _do_restart():
        time.sleep(delay)
        print("[ota] Restarting BraveCast daemon with updated code...")
        try:
            if _HTTP_SERVER:
                _HTTP_SERVER.socket.close()
        except Exception:
            pass
        os.execv(sys.executable, [sys.executable] + sys.argv)

    threading.Thread(target=_do_restart, daemon=True).start()


def _maintenance_loop():
    """
    Background self-maintenance:
      1. Keep SMART_TV_UA and InnerTube client version fresh when idle.
      2. Check GitHub `main` for updates (notify-only by default; set BRAVECAST_AUTO_UPDATE=1 to auto-apply).
    """
    global SMART_TV_UA
    time.sleep(20)  # Let startup settle before first check
    while True:
        sleep_sec = 6 * 3600
        try:
            if not is_anything_playing():
                SMART_TV_UA = doctor.resolve_smart_tv_ua()
                if os.environ.get("BRAVECAST_AUTO_UPDATE") == "1":
                    res = updater.apply_update(force=False)
                    if res.get("updated"):
                        _schedule_restart(1.0)
                        return
                else:
                    info = updater.check_for_update()
                    if info.get("updateAvailable"):
                        print(f"[ota] Update available on GitHub: {info.get('remote', {}).get('shortSha')} (set BRAVECAST_AUTO_UPDATE=1 to auto-apply)")
            else:
                # Playback is active right now; check again in 30 minutes when TV may be idle
                sleep_sec = 1800
        except Exception as e:
            print(f"[maintenance] check warning: {e}")
        time.sleep(sleep_sec)


def main():
    global _HTTP_SERVER, PORT
    strict_port = os.environ.get("BRAVECAST_PORT_STRICT") == "1"
    server, PORT = bind_http_server(HOST, PORT, BraveCastHandler, strict=strict_port)
    server.daemon_threads = True
    _HTTP_SERVER = server

    try:
        with open(os.path.join(DIR_PATH, ".port"), "w", encoding="utf-8") as f:
            f.write(str(PORT))
    except OSError:
        pass

    print(f"[server] Starting BraveCast Receiver & DIAL Server on port {PORT}...")
    print(f"[server] Local IP: {LOCAL_IP}")
    caffeinate_proc = start_caffeinate()

    threading.Thread(target=_maintenance_loop, daemon=True).start()
    threading.Thread(target=_tv_swap_guard_loop, daemon=True).start()
    autopilot.start()

    ssdp_server = DialSsdpServer(LOCAL_IP, PORT)
    ssdp_server.start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
    finally:
        server.server_close()
        if caffeinate_proc:
            caffeinate_proc.stop()


if __name__ == "__main__":
    main()
