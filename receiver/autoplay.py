"""
YouTube "doomscroll" autopilot.

Watches the kiosk's YouTube TV page over the DevTools port and keeps it playing:

  1. Account chooser  - a fresh YouTube TV load in a signed-out profile stops at a
     "Who's watching? / Watch as guest" screen and the video never starts (this is what
     looked like "it just goes to the home screen"). We press "Watch as guest" for you.
  2. Autoplay safety net - YouTube TV normally counts down "NEXT IN 5..." and plays the next
     video by itself. If the page instead falls back to the home screen right after a video,
     we ask YouTube what it would have autoplayed next and launch that.
  3. SponsorBlock - skips crowdsourced sponsor & self-promo segments on youtube.com/tv
     using privacy-preserving SHA-256 prefix lookups against sponsor.ajay.app.
  4. Skip - `skip()` jumps to the next video on demand.

Disable pieces with BRAVECAST_AUTOPLAY=0 (safety net), BRAVECAST_YT_GUEST=0 (chooser),
or BRAVECAST_SPONSORBLOCK=0 (sponsor skipping; customize categories via
BRAVECAST_SPONSORBLOCK_CATEGORIES, default "sponsor,selfpromo").
"""

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict, deque

try:
    from cdp import CDPClient, list_targets
except ImportError:
    from receiver.cdp import CDPClient, list_targets

VIDEO_ID_RE = re.compile(r"[?&]v=([A-Za-z0-9_-]{11})")
CHOOSER_RE = re.compile(r"watch as guest", re.I)

PROBE_JS = """JSON.stringify((function(){
  var cursorInjected = false;
  try {
    if (!document.getElementById('bc-hide-cursor')) {
      var st = document.createElement('style');
      st.id = 'bc-hide-cursor';
      st.textContent = '*, *::before, *::after, html, body, video, #movie_player { cursor: none !important; }';
      (document.head || document.documentElement).appendChild(st);
      cursorInjected = true;
    }
  } catch (e) {}
  var v = document.querySelector('video');
  var isAd = false;
  try {
    var adPlayer = document.getElementById('movie_player') || document.querySelector('.html5-video-player');
    if (adPlayer && (adPlayer.classList.contains('ad-showing') || adPlayer.classList.contains('ad-interrupting'))) {
      isAd = true;
      var skipBtn = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern, [class*="skip-button"]');
      if (skipBtn && typeof skipBtn.click === 'function') skipBtn.click();
      if (v && isFinite(v.duration) && v.duration > 0) {
        v.muted = true;
        v.currentTime = v.duration;
      }
    }
    var dismissSel = '.ytp-ad-overlay-close-button, ytd-popup-container #dismiss-button button, ytd-popup-container [aria-label="No thanks"], ytd-popup-container [aria-label="Dismiss"]';
    var dismissBtn = document.querySelector(dismissSel);
    if (dismissBtn && typeof dismissBtn.click === 'function') dismissBtn.click();
  } catch (e) {}
  var txt = document.body ? (document.body.innerText || '') : '';
  var vid = null;
  var title = '';
  try {
    var p = document.getElementById('movie_player') || document.querySelector('.html5-video-player');
    if (p && typeof p.getVideoData === 'function') {
      var vd = p.getVideoData();
      if (vd && vd.video_id) vid = vd.video_id;
      if (vd && vd.title) title = vd.title;
    }
  } catch (e) {}
  var hash = location.hash || '';
  if (!vid) {
    var hm = hash.match(/[?&]v=([A-Za-z0-9_-]{11})/);
    if (hm) vid = hm[1];
  }
  if (!vid) {
    try {
      var entries = performance.getEntriesByType('resource');
      for (var i = entries.length - 1; i >= 0; i--) {
        var name = entries[i].name || '';
        if (name.indexOf('/api/stats/playback') !== -1 || name.indexOf('/api/stats/watchtime') !== -1) {
          var dm = name.match(/[?&]docid=([A-Za-z0-9_-]{11})/);
          if (dm) { vid = dm[1]; break; }
        }
      }
    } catch (e) {}
  }
  var onHomeHash = (hash === '#/' || hash.indexOf('#/browse') === 0 || hash.indexOf('#/surface') === 0);
  var searchVid = null;
  var sm = (location.search || '').match(/[?&]v=([A-Za-z0-9_-]{11})/);
  if (sm) searchVid = sm[1];
  if (!vid && !onHomeHash && searchVid) {
    vid = searchVid;
  }
  var vw = 0;
  try { vw = v ? v.getBoundingClientRect().width : 0; } catch (e) {}
  return {
    u: location.href,
    hash: hash,
    vid: vid,
    searchVid: searchVid,
    title: title,
    onHomeHash: onHomeHash,
    ad: isAd,
    cursorInjected: cursorInjected,
    txt: txt.replace(/\\s+/g, ' ').slice(0, 300),
    has: !!v,
    vw: vw,
    t: v ? v.currentTime : 0,
    d: (v && isFinite(v.duration)) ? v.duration : 0,
    e: v ? v.ended : false,
    p: v ? v.paused : true
  };
})())"""

WEB_CINEMA_JS = """JSON.stringify((function(){
  var cursorInjected = false;
  try {
    if (!document.getElementById('bc-hide-cursor')) {
      var st = document.createElement('style');
      st.id = 'bc-hide-cursor';
      st.textContent = '*, *::before, *::after, html, body, video, iframe { cursor: none !important; }';
      (document.head || document.documentElement).appendChild(st);
      cursorInjected = true;
    }
  } catch (e) {}

  var host = (location.hostname || '').toLowerCase();
  var isAmazon = /(?:^|\\.)amazon\\.[a-z.]+$/i.test(host) || /(?:^|\\.)primevideo\\.com$/i.test(host);
  var isManagedApp = isAmazon;
  var amazonPlayer = isAmazon ? document.getElementById('dv-web-player') : null;

  function pickVideo(root) {
    if (!root) return null;
    if (isAmazon) {
      return amazonPlayer ? amazonPlayer.querySelector('video') : null;
    }
    return root.querySelector('video');
  }

  var v = pickVideo(document);
  if (!v && !isManagedApp) {
    try {
      var frames = document.querySelectorAll('iframe');
      for (var i = 0; i < frames.length; i++) {
        try {
          var fv = frames[i].contentDocument && frames[i].contentDocument.querySelector('video');
          if (fv) { v = fv; break; }
        } catch (e) {}
      }
    } catch (e) {}
  }

  var maximizedIframe = false;
  try {
    var iframes = isManagedApp ? [] : Array.from(document.querySelectorAll('iframe')).filter(function(f) {
      var r = f.getBoundingClientRect();
      var src = (f.src || '').toLowerCase();
      if (src.indexOf('doubleclick') !== -1 || src.indexOf('googlesyndication') !== -1 || src.indexOf('ad') === 0) return false;
      if (src.indexOf('youtube-nocookie.com/embed') !== -1 && (src.indexOf('controls=0') !== -1 || src.indexOf('mute=1') !== -1)) return false;
      return (r.width >= 260 && r.height >= 150) || f.allowFullscreen ||
             /embed|player|vid|stream|movie|tv|watch|cloud|flix/i.test(src);
    });
    if (!v && iframes.length > 0) {
      iframes.sort(function(a, b) {
        var ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        return (rb.width * rb.height) - (ra.width * ra.height);
      });
      var mainIframe = iframes[0];
      maximizedIframe = true;
      if (!mainIframe.dataset.bcMax) {
        mainIframe.dataset.bcMax = '1';
        mainIframe.style.setProperty('position', 'fixed', 'important');
        mainIframe.style.setProperty('top', '0', 'important');
        mainIframe.style.setProperty('left', '0', 'important');
        mainIframe.style.setProperty('width', '100vw', 'important');
        mainIframe.style.setProperty('height', '100vh', 'important');
        mainIframe.style.setProperty('z-index', '2147483647', 'important');
        mainIframe.style.setProperty('background', '#000', 'important');
        mainIframe.style.setProperty('border', 'none', 'important');
        document.documentElement.style.setProperty('overflow', 'hidden', 'important');
        if (document.body) document.body.style.setProperty('overflow', 'hidden', 'important');
      }
    } else if (isAmazon && amazonPlayer && !amazonPlayer.dataset.bcMax) {
      // Keep #dv-web-player above Amazon page chrome while preserving ATVWebPlayerSDK overlays/subtitles
      amazonPlayer.dataset.bcMax = '1';
      amazonPlayer.style.setProperty('z-index', '2147483647', 'important');
      document.documentElement.style.setProperty('overflow', 'hidden', 'important');
      if (document.body) document.body.style.setProperty('overflow', 'hidden', 'important');
    } else if (!isManagedApp && v && !v.dataset.bcMax && window === window.top) {
      var vr = v.getBoundingClientRect();
      if (vr.width > 200 && vr.width < window.innerWidth * 0.92) {
        v.dataset.bcMax = '1';
        v.style.setProperty('position', 'fixed', 'important');
        v.style.setProperty('top', '0', 'important');
        v.style.setProperty('left', '0', 'important');
        v.style.setProperty('width', '100vw', 'important');
        v.style.setProperty('height', '100vh', 'important');
        v.style.setProperty('z-index', '2147483647', 'important');
        v.style.setProperty('background', '#000', 'important');
        v.style.setProperty('object-fit', 'contain', 'important');
      }
    }
  } catch (e) {}

  if (!isManagedApp && (!v || (v.paused && (v.currentTime || 0) < 0.5))) {
    try {
      var playBtn = document.querySelector('.vjs-big-play-button, .jw-icon-display, .plyr__control--overlaid, button[aria-label*="Play" i], .play-button');
      if (playBtn && !playBtn.dataset.bcClicked) {
        playBtn.dataset.bcClicked = '1';
        playBtn.click();
      }
    } catch (e) {}
  } else if (isAmazon && amazonPlayer && v && v.paused && (v.currentTime || 0) < 0.5) {
    try {
      var amzPlay = amazonPlayer.querySelector('#atvwebplayersdk-play-pause-button');
      if (amzPlay && !amzPlay.dataset.bcClicked) {
        amzPlay.dataset.bcClicked = '1';
        amzPlay.click();
      }
    } catch (e) {}
  }

  return {
    u: location.href,
    title: document.title || '',
    cursorInjected: cursorInjected,
    has: !!v,
    hasIframe: maximizedIframe,
    t: v ? v.currentTime : 0,
    d: (v && isFinite(v.duration)) ? v.duration : 0,
    e: v ? v.ended : false,
    p: v ? v.paused : true
  };
})())"""


def video_id_of(url):
    m = VIDEO_ID_RE.search(url or "")
    return m.group(1) if m else None


def yt_oembed(video_id):
    """Fetch video title, channel, and thumbnail via YouTube's public oEmbed endpoint (no API key)."""
    if not video_id:
        return {}
    url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.loads(r.read())
        return {
            "title": data.get("title") or f"YouTube ({video_id})",
            "channel": data.get("author_name") or "",
            "thumbnail": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg",
        }
    except Exception:
        return {
            "title": f"YouTube ({video_id})",
            "channel": "",
            "thumbnail": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg",
        }


_CACHED_CLIENT_VER = None
_CACHED_CLIENT_VER_TS = 0.0


def innertube_client_version(force_scrape=False):
    """Return a current YouTube InnerTube WEB clientVersion so requests don't expire over time."""
    global _CACHED_CLIENT_VER, _CACHED_CLIENT_VER_TS
    now = time.time()
    if _CACHED_CLIENT_VER and not force_scrape and (now - _CACHED_CLIENT_VER_TS < 86400):
        return _CACHED_CLIENT_VER
    if force_scrape:
        try:
            req = urllib.request.Request(
                "https://www.youtube.com/",
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"},
            )
            with urllib.request.urlopen(req, timeout=6) as r:
                html = r.read(250000).decode("utf-8", errors="ignore")
            m = re.search(r'"INNERTUBE_CLIENT_VERSION"\s*:\s*"([^"]+)"', html)
            if m:
                _CACHED_CLIENT_VER = m.group(1)
                _CACHED_CLIENT_VER_TS = now
                return _CACHED_CLIENT_VER
        except Exception:
            pass
    _CACHED_CLIENT_VER = f"2.{time.strftime('%Y%m%d')}.00.00"
    _CACHED_CLIENT_VER_TS = now
    return _CACHED_CLIENT_VER


def yt_search(query, limit=6):
    """Search YouTube via InnerTube (no API key required) for the Web Remote Jam search bar."""
    if not query or not query.strip():
        return []
    body = {
        "context": {
            "client": {"clientName": "WEB", "clientVersion": innertube_client_version(), "hl": "en", "gl": "US"}
        },
        "query": query.strip(),
    }
    req = urllib.request.Request(
        "https://www.youtube.com/youtubei/v1/search?prettyPrint=false",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Origin": "https://www.youtube.com",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read())

    results = []
    seen = set()

    def walk(node):
        if len(results) >= limit:
            return
        if isinstance(node, dict):
            vr = node.get("videoRenderer")
            if isinstance(vr, dict) and vr.get("videoId"):
                vid = vr["videoId"]
                if vid not in seen:
                    seen.add(vid)
                    title_runs = vr.get("title", {}).get("runs") or []
                    title = "".join(r.get("text", "") for r in title_runs) or vr.get("title", {}).get("simpleText", "")
                    owner_runs = vr.get("ownerText", {}).get("runs") or vr.get("longBylineText", {}).get("runs") or []
                    channel = "".join(r.get("text", "") for r in owner_runs)
                    dur = vr.get("lengthText", {}).get("simpleText", "")
                    results.append({
                        "videoId": vid,
                        "title": title or f"YouTube ({vid})",
                        "channel": channel,
                        "duration": dur,
                        "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                        "url": f"https://www.youtube.com/tv?v={vid}",
                    })
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return results


def _pick_next_from_response(data, exclude):
    try:
        picked = data["contents"]["twoColumnWatchNextResults"]["autoplay"]["autoplay"]["sets"][0][
            "autoplayVideo"]["watchEndpoint"]["videoId"]
        if picked and picked not in exclude:
            return picked
    except (KeyError, IndexError, TypeError):
        pass

    # Layout changed or TV/MWEB client format: take any other suggested videoId
    for m in re.finditer(r'"(?:videoId|contentId)":\s*"([A-Za-z0-9_-]{11})"', json.dumps(data)):
        if m.group(1) not in exclude:
            return m.group(1)
    return None


def innertube_next(video_id, exclude):
    """Ask YouTube what it would autoplay after `video_id`, with multi-client & search fallback on 403."""
    exclude = set(exclude or ()) | {video_id}
    desktop_ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    tv_ua = "Mozilla/5.0 (SMART-TV; Linux; Tizen 8.0) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/7.0 Chrome/108.0.5359.128 TV Safari/537.36"
    mobile_ua = "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36"

    attempts = [
        ("WEB", innertube_client_version(), desktop_ua),
        ("TVHTML5", "7.20250201.00.00", tv_ua),
        ("MWEB", "2.20250201.00.00", mobile_ua),
    ]

    last_err = None
    scraped_added = False
    idx = 0
    while idx < len(attempts):
        client_name, client_ver, ua = attempts[idx]
        idx += 1
        body = {
            "context": {"client": {"clientName": client_name, "clientVersion": client_ver, "hl": "en", "gl": "US"}},
            "videoId": video_id,
        }
        req = urllib.request.Request(
            "https://www.youtube.com/youtubei/v1/next?prettyPrint=false",
            data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "Origin": "https://www.youtube.com",
                "User-Agent": ua,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as r:
                data = json.loads(r.read())
            picked = _pick_next_from_response(data, exclude)
            if picked:
                return picked
        except Exception as e:
            last_err = e
            if client_name == "WEB" and not scraped_added:
                scraped_added = True
                fresh_ver = innertube_client_version(force_scrape=True)
                if fresh_ver and fresh_ver != client_ver:
                    attempts.insert(1, ("WEB", fresh_ver, desktop_ua))
            continue

    # Last resort if all /youtubei/v1/next clients return 403 (e.g. datacenter IPs): search by video title
    try:
        meta = yt_oembed(video_id)
        title = (meta or {}).get("title") or ""
        if title and not title.startswith("YouTube ("):
            for item in yt_search(title, limit=5):
                vid = item.get("videoId")
                if vid and vid not in exclude:
                    return vid
    except Exception as e:
        last_err = last_err or e

    if last_err is not None:
        raise last_err
    return None


DEFAULT_SPONSORBLOCK_CATEGORIES = ("sponsor", "selfpromo")


def _parse_sponsorblock_categories(raw=None):
    if raw is None:
        raw = os.environ.get("BRAVECAST_SPONSORBLOCK_CATEGORIES", "")
    cats = []
    for part in str(raw).split(","):
        c = part.strip().lower()
        if c and c not in cats and re.fullmatch(r"[a-z0-9_-]+", c):
            cats.append(c)
    return cats or list(DEFAULT_SPONSORBLOCK_CATEGORIES)


def _merge_skip_segments(segments):
    """Sort and merge overlapping or near-adjacent (<=0.5s) SponsorBlock skip segments."""
    cleaned = []
    for item in segments or ():
        if isinstance(item, dict):
            action = item.get("actionType", "skip")
            if action and action != "skip":
                continue
            pair = item.get("segment") or ()
            cat = item.get("category") or "sponsor"
        else:
            pair = item[:2]
            cat = item[2] if len(item) > 2 else "sponsor"
        if len(pair) < 2:
            continue
        try:
            start, end = float(pair[0]), float(pair[1])
        except (TypeError, ValueError):
            continue
        if end > start + 0.4 and start >= 0:
            cleaned.append((start, end, str(cat)))
    cleaned.sort(key=lambda x: x[0])
    merged = []
    for start, end, cat in cleaned:
        if merged and start <= merged[-1][1] + 0.5:
            prev_s, prev_e, prev_c = merged[-1]
            label = prev_c if cat in prev_c else f"{prev_c}+{cat}"
            merged[-1] = (prev_s, max(prev_e, end), label)
        else:
            merged.append((start, end, cat))
    return merged


def fetch_sponsorblock_segments(video_id, categories=None, timeout=6.0):
    """
    Look up SponsorBlock skip segments for `video_id` using the privacy-preserving
    4-hex-char SHA-256 hash-prefix endpoint. Returns a merged list of
    (start_sec, end_sec, category) tuples, [] if none exist, or None on transient failure.
    """
    if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{11}", str(video_id)):
        return []
    cats = list(categories) if categories else _parse_sponsorblock_categories()
    prefix = hashlib.sha256(video_id.encode("utf-8")).hexdigest()[:4]
    qs = urllib.parse.urlencode({"categories": json.dumps(cats)})
    url = f"https://sponsor.ajay.app/api/skipSegments/{prefix}?{qs}"
    req = urllib.request.Request(url, headers={"User-Agent": "BraveCast/2.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []
        print(f"[sponsorblock] HTTP {e.code} for {video_id}")
        return None
    except Exception as e:
        print(f"[sponsorblock] lookup failed for {video_id}: {e}")
        return None

    for entry in payload if isinstance(payload, list) else ():
        if isinstance(entry, dict) and entry.get("videoID") == video_id:
            return _merge_skip_segments(entry.get("segments"))
    return []


class YouTubeAutopilot(threading.Thread):
    MAX_FAILED_ADVANCES = 5   # give up if this many "next" launches in a row never start playing

    def __init__(
        self,
        cdp_port,
        is_youtube_running,
        on_player_state=None,
        pop_jam_next=None,
        has_jam_items=None,
        is_login_mode=None,
        should_allow_autoplay=None,
    ):
        super().__init__(daemon=True)
        self.port = cdp_port
        self.is_youtube_running = is_youtube_running
        self.on_player_state = on_player_state
        self.pop_jam_next = pop_jam_next
        self.has_jam_items = has_jam_items or (lambda: False)
        self.is_login_mode = is_login_mode or (lambda: False)
        self.should_allow_autoplay = should_allow_autoplay or (lambda: True)
        self.enabled = os.environ.get("BRAVECAST_AUTOPLAY") != "0"
        self.auto_guest = os.environ.get("BRAVECAST_YT_GUEST") != "0"
        self.sponsorblock_enabled = os.environ.get("BRAVECAST_SPONSORBLOCK") != "0"
        self.sponsorblock_categories = _parse_sponsorblock_categories()

        self._sb_lock = threading.Lock()
        self._sb_cache = OrderedDict()
        self._sb_inflight = set()
        self._sb_skipped = set()
        self._sb_last_skip = (None, -1.0, 0.0)

        self._cdp = None
        self._target_id = None
        self._state_lock = threading.Lock()
        self._cast_epoch = 0
        self._drop_requested = False
        self._skip = threading.Event()
        self._wake = threading.Event()
        self._next_video_override = None
        self._cmd_queue = deque(maxlen=10)
        self._history = deque(maxlen=40)
        self._current = None
        self._pending_vid = None
        self._played_current = False
        self._max_t = 0.0
        self._ended_since = None
        self._idle_since = None
        self._last_watch = 0.0
        self._last_advance = 0.0
        self._last_chooser = 0.0
        self._chooser_dismissed_at = 0.0
        self._last_unpause = 0.0
        self._failed_advances = 0
        self._last_err_log = 0.0

    # --- public API -----------------------------------------------------------
    def skip(self):
        self._skip.set()
        self._wake.set()

    def prepare_for_cast(self, video_id=None, is_youtube=True):
        """
        Reset autopilot tracking and mark a new cast epoch before bumping or stopping the kiosk
        so stale CDP probes from the previous page can never overwrite the new state.
        """
        with self._state_lock:
            self._cast_epoch += 1
            self._drop_requested = True
            self._skip.clear()
            self._next_video_override = None
            self._cmd_queue.clear()
            self._played_current = False
            self._max_t = 0.0
            self._ended_since = None
            self._idle_since = None
            self._chooser_dismissed_at = 0.0
            self._failed_advances = 0
            self._last_advance = time.time()
            self._sb_skipped.clear()
            if is_youtube and video_id:
                self._current = video_id
                self._pending_vid = video_id
                if video_id not in self._history:
                    self._history.append(video_id)
            else:
                self._current = None
                self._pending_vid = None
        self._wake.set()

    def navigate_video(self, video_id):
        """
        Immediately navigate an existing YouTube TV tab to `video_id` over CDP.
        Returns True if navigation succeeded, or False if caller should relaunch the kiosk.
        """
        if not video_id:
            return False
        self.prepare_for_cast(video_id=video_id, is_youtube=True)
        try:
            targets = [t for t in list_targets(self.port, timeout=1.5) if self._is_youtube_target(t)]
            if not targets or not targets[0].get("webSocketDebuggerUrl"):
                return False
            c = CDPClient(targets[0]["webSocketDebuggerUrl"], timeout=3.0)
            try:
                c.call("Page.navigate", {"url": f"https://www.youtube.com/tv?v={video_id}"}, timeout=3.0)
            finally:
                c.close()
            self._wake.set()
            return True
        except Exception as e:
            print(f"[autoplay] direct CDP bump failed ({e}), will relaunch kiosk")
            return False

    def play_video(self, video_id):
        """Immediately navigate the existing YouTube TV tab to `video_id` without killing Brave."""
        if not video_id:
            return
        self._next_video_override = video_id
        self._skip.set()
        self._wake.set()

    def is_actively_playing(self):
        """True if YouTube TV is open in the kiosk and currently playing or loading a video."""
        now = time.time()
        if not self.page_alive():
            return False
        if self._played_current and (now - self._last_watch < 15.0):
            return True
        if self._pending_vid and (now - self._last_advance < 15.0):
            return True
        return False

    def notify_video(self, video_id):
        """Record a video ID launched externally (e.g. via DIAL cast)."""
        if video_id:
            self._current = video_id
            self._pending_vid = video_id
            self._played_current = False
            self._max_t = 0.0
            self._ended_since = None
            self._idle_since = None
            self._last_advance = time.time()
            if video_id not in self._history:
                self._history.append(video_id)

    def control(self, action, value=None):
        """Queue a playback control command (toggle, play, pause, seek, mute, volume) for YouTube TV."""
        self._cmd_queue.append((action, value))
        self._wake.set()

    def status(self):
        return {
            "enabled": self.enabled,
            "autoGuest": self.auto_guest,
            "sponsorBlock": {
                "enabled": self.sponsorblock_enabled,
                "categories": list(self.sponsorblock_categories),
            },
            "current": self._current,
            "playedCurrent": self._played_current,
            "failedAdvances": self._failed_advances,
        }

    def _ensure_sponsor_segments(self, video_id):
        if not self.sponsorblock_enabled or not video_id:
            return
        with self._sb_lock:
            if video_id in self._sb_cache:
                self._sb_cache.move_to_end(video_id)
                return
            if video_id in self._sb_inflight:
                return
            self._sb_inflight.add(video_id)

        cats = list(self.sponsorblock_categories)

        def _worker():
            segs = fetch_sponsorblock_segments(video_id, categories=cats)
            with self._sb_lock:
                self._sb_inflight.discard(video_id)
                if segs is not None:
                    self._sb_cache[video_id] = segs
                    self._sb_cache.move_to_end(video_id)
                    while len(self._sb_cache) > 128:
                        self._sb_cache.popitem(last=False)

        threading.Thread(target=_worker, daemon=True).start()

    def _maybe_skip_sponsor(self, c, epoch, video_id, t, d):
        if not self.sponsorblock_enabled or not video_id:
            return None
        with self._sb_lock:
            segs = self._sb_cache.get(video_id)
        if not segs:
            return None
        now = time.time()
        for start, end, cat in segs:
            if start <= t < (end - 0.5):
                key = (epoch, video_id, round(start, 1))
                if key in self._sb_skipped:
                    continue
                last_vid, last_start, last_at = self._sb_last_skip
                if last_vid == video_id and abs(last_start - start) < 0.2 and (now - last_at) < 4.0:
                    continue
                target_t = max(0.0, d - 0.15) if (d > 0 and end >= d - 0.3) else end
                if target_t <= t + 0.3:
                    continue
                self._sb_skipped.add(key)
                self._sb_last_skip = (video_id, start, now)
                print(f"[sponsorblock] Skipping {cat} ({start:.1f}s -> {target_t:.1f}s) on {video_id}")
                try:
                    c.evaluate(
                        f"(function(){{ var v = document.querySelector('video'); "
                        f"if (v && !v.ended) v.currentTime = {target_t:.3f}; }})()"
                    )
                    return target_t
                except Exception:
                    return None
        return None

    def page_alive(self):
        """True if a YouTube TV page is currently open in the kiosk."""
        try:
            return any(self._is_youtube_target(t) for t in list_targets(self.port))
        except Exception:
            return False

    # --- loop -----------------------------------------------------------------
    def run(self):
        while True:
            try:
                self._tick()
            except Exception as e:
                self._drop()
                if time.time() - self._last_err_log > 60 and "Connection refused" not in str(e):
                    print(f"[autoplay] {type(e).__name__}: {e}")
                    self._last_err_log = time.time()
                self._wake.wait(1.5)
                self._wake.clear()
                continue
            self._wake.wait(0.8)
            self._wake.clear()

    @staticmethod
    def _is_youtube_target(t):
        return t.get("type") == "page" and "youtube.com/tv" in t.get("url", "")

    @staticmethod
    def _is_web_cinema_target(t):
        if t.get("type") != "page":
            return False
        u = t.get("url", "")
        if not u.startswith(("http://", "https://")):
            return False
        if "youtube.com/tv" in u or "localhost:" in u or "127.0.0.1:" in u:
            return False
        return True

    def web_cinema_alive(self):
        """True if a generic Web Cinema page (e.g. Prime Video, Twitch, Vimeo) is open in the kiosk."""
        try:
            return any(self._is_web_cinema_target(t) for t in list_targets(self.port))
        except Exception:
            return False

    def _drop(self):
        if self._cdp:
            self._cdp.close()
        self._cdp, self._target_id = None, None

    def _connect(self):
        all_targets = list_targets(self.port)
        targets = [t for t in all_targets if self._is_youtube_target(t)]
        if not targets:
            targets = [t for t in all_targets if self._is_web_cinema_target(t)]
        if not targets:
            self._drop()
            return None
        target = targets[0]
        self._target_is_youtube = self._is_youtube_target(target)
        if self._cdp and self._target_id == target["id"]:
            return self._cdp
        self._drop()
        self._cdp = CDPClient(target["webSocketDebuggerUrl"], timeout=8)
        self._target_id = target["id"]
        return self._cdp

    def _press(self, c, key, vk):
        for typ in ("keyDown", "keyUp"):
            c.call("Input.dispatchKeyEvent", {"type": typ, "key": key, "code": key,
                                              "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk})
            time.sleep(0.08)

    _PICK_VIDEO_JS = "(document.querySelector('#dv-web-player video') || document.querySelector('video'))"

    def _run_queued_controls(self, c):
        pv = self._PICK_VIDEO_JS
        while self._cmd_queue:
            action, value = self._cmd_queue.popleft()
            try:
                if action == "toggle":
                    c.evaluate(f"(function(){{ var v = {pv}; if (v) {{ v.paused ? v.play() : v.pause(); }} }})()")
                elif action == "play":
                    c.evaluate(f"(function(){{ var v = {pv}; if (v) v.play(); }})()")
                elif action == "pause":
                    c.evaluate(f"(function(){{ var v = {pv}; if (v) v.pause(); }})()")
                elif action == "seek":
                    if value == "back":
                        c.evaluate(f"(function(){{ var v = {pv}; if (v) v.currentTime = Math.max(0, v.currentTime - 10); }})()")
                    elif value == "fwd":
                        c.evaluate(f"(function(){{ var v = {pv}; if (v) v.currentTime = Math.min(v.duration || v.currentTime + 30, v.currentTime + 30); }})()")
                    elif isinstance(value, (int, float)):
                        c.evaluate(f"(function(){{ var v = {pv}; if (v) v.currentTime = {float(value)}; }})()")
                elif action == "mute":
                    c.evaluate(f"(function(){{ var v = {pv}; if (v) v.muted = !v.muted; }})()")
                elif action == "volume" and isinstance(value, (int, float)):
                    vol = max(0.0, min(1.0, float(value)))
                    c.evaluate(f"(function(){{ var v = {pv}; if (v) {{ v.volume = {vol}; v.muted = ({vol} === 0); }} }})()")
                elif action == "fullscreen":
                    c.evaluate(
                        "(function(){"
                        " var btn = document.querySelector('#atvwebplayersdk-fullscreen-toggle-button');"
                        " if (btn) { btn.click(); return; }"
                        " if (document.fullscreenElement) { document.exitFullscreen().catch(function(){}); return; }"
                        " var target = document.querySelector('#dv-web-player') || document.querySelector('video') || document.documentElement;"
                        " if (target && target.requestFullscreen) target.requestFullscreen().catch(function(){});"
                        "})()"
                    )
                elif action == "next":
                    c.evaluate(
                        "(function(){"
                        " var nxt = document.querySelector('#atvwebplayersdk-next-episode-button');"
                        " if (nxt) nxt.click();"
                        "})()"
                    )
            except Exception as e:
                print(f"[autoplay] control '{action}' failed: {e}")

    def _find_iframe_video_cdp(self):
        """If the main Web Cinema page puts its <video> inside a cross-origin iframe, find that iframe target."""
        try:
            for t in list_targets(self.port):
                if t.get("type") == "iframe" and t.get("webSocketDebuggerUrl"):
                    u = (t.get("url") or "").lower()
                    if any(x in u for x in ("doubleclick", "googlesyndication", "recaptcha", "analytics")):
                        continue
                    ic = CDPClient(t["webSocketDebuggerUrl"], timeout=3)
                    try:
                        raw = ic.evaluate(WEB_CINEMA_JS)
                        if raw:
                            st = json.loads(raw)
                            if st.get("has"):
                                return ic, st
                    except Exception:
                        pass
                    ic.close()
        except Exception:
            pass
        return None, None

    def _tick_web_cinema(self, c, epoch=0):
        """Manage generic web streaming sites (e.g. Prime Video, Twitch, Vimeo) in Brave Kiosk."""
        if self.is_login_mode():
            # Keep cursor visible and page untouched while user signs in inside the windowed Brave-Kiosk profile
            try:
                c.evaluate("(function(){ var st = document.getElementById('bc-hide-cursor'); if (st) st.remove(); })()")
            except Exception:
                pass
            return

        raw = c.evaluate(WEB_CINEMA_JS)
        s = json.loads(raw) if raw else {}
        if s.get("cursorInjected"):
            try:
                c.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 1, "y": 1})
            except Exception:
                pass

        video_cdp = c
        if not s.get("has"):
            ic, iframe_state = self._find_iframe_video_cdp()
            if ic and iframe_state:
                video_cdp = ic
                s_video = iframe_state
            else:
                s_video = s
        else:
            s_video = s

        try:
            if self._cmd_queue:
                if s_video.get("has"):
                    self._run_queued_controls(video_cdp)
                else:
                    # Fallback keyboard media controls for opaque iframe players
                    while self._cmd_queue:
                        action, value = self._cmd_queue.popleft()
                        if action in ("toggle", "play", "pause"):
                            self._press(c, " ", 32)
                        elif action == "seek" and value == "back":
                            self._press(c, "ArrowLeft", 37)
                        elif action == "seek" and value == "fwd":
                            self._press(c, "ArrowRight", 39)
                        elif action == "mute":
                            self._press(c, "m", 77)

            now = time.time()
            has_video = bool(s_video.get("has"))
            d = float(s_video.get("d") or 0.0)
            t = float(s_video.get("t") or 0.0)
            paused = bool(s_video.get("p"))
            ended = bool(s_video.get("e"))

            if has_video and t < 1.0 and paused and (now - self._last_unpause > 3.0) and self.should_allow_autoplay():
                self._last_unpause = now
                video_cdp.evaluate(f"(function(){{ var v = {self._PICK_VIDEO_JS}; if (v && v.paused) {{ v.muted = false; v.play().catch(function(){{}}); }} }})()")

            if has_video and d > 0:
                if t >= 0.5:
                    self._played_current = True
                    self._last_watch = now
                if self.on_player_state and epoch == self._cast_epoch and not self._drop_requested:
                    raw_title = (s.get("title") or s_video.get("title") or "Web Stream").strip()
                    self.on_player_state({
                        "state": "paused" if paused else "playing",
                        "currentTime": t,
                        "duration": d,
                        "youtubeRunning": False,
                        "stream": {
                            "url": s.get("u") or "",
                            "title": raw_title,
                            "source": "webpage",
                        },
                    })

            # If a Web Cinema video finishes and items are waiting in the Jam Queue, advance!
            # Guard against short pre-roll ads (e.g. Amazon free-with-ads 60s ad transitioning into the feature).
            cur_url = (s.get("u") or "").lower()
            is_amazon_url = "amazon." in cur_url or "primevideo." in cur_url
            is_finished = ended or (has_video and d > 30 and (d - t) <= 2.0 and paused)
            if is_finished and (not is_amazon_url or d > 180) and self.should_allow_autoplay():
                if self.has_jam_items() and self.pop_jam_next:
                    jam_item = self.pop_jam_next()
                    if jam_item and not jam_item.get("handled_externally") and jam_item.get("videoId"):
                        c.call("Page.navigate", {"url": f"https://www.youtube.com/tv?v={jam_item['videoId']}"})
        finally:
            if video_cdp is not c:
                video_cdp.close()

    def _tick(self):
        with self._state_lock:
            if self._drop_requested:
                self._drop()
                self._drop_requested = False
            epoch = self._cast_epoch

        c = self._connect()
        if not c:
            return
        if epoch != self._cast_epoch or self._drop_requested:
            return
        if not getattr(self, "_target_is_youtube", True):
            self._tick_web_cinema(c, epoch=epoch)
            return
        self._run_queued_controls(c)
        s = json.loads(c.evaluate(PROBE_JS))
        if epoch != self._cast_epoch or self._drop_requested:
            return
        if s.get("cursorInjected"):
            try:
                c.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 1, "y": 1})
            except Exception:
                pass
        now = time.time()
        on_home_hash = bool(s.get("onHomeHash"))
        search_vid = s.get("searchVid")
        vid = s.get("vid") or (search_vid if not on_home_hash else None)
        on_chooser = bool(CHOOSER_RE.search(s.get("txt", "")))

        d = float(s.get("d") or 0.0)
        t = float(s.get("t") or 0.0)
        ended = bool(s.get("e"))
        paused = bool(s.get("p"))
        vw = float(s.get("vw") or 0.0)
        has_video = bool(s.get("has") and d > 0 and not on_home_hash and (vw > 50 or not paused))

        if search_vid and not self._pending_vid and not has_video:
            self._pending_vid = search_vid
        if vid and self._current is None:
            self._current = vid

        is_old_finished = ended or (paused and d > 5.0 and (d - t) <= 3.0)
        if vid and has_video and not (vid != self._current and is_old_finished and now - self._last_advance < 8.0):
            if vid != self._current:
                self._current = vid
                self._played_current = False
                self._max_t = 0.0
                self._ended_since = None
                self._idle_since = None
            if t >= 0.5:
                self._played_current = True
                self._pending_vid = None
                self._chooser_dismissed_at = 0.0
                if t > self._max_t:
                    self._max_t = t
            if t > 1.5 and not paused:
                self._failed_advances = 0  # something is genuinely playing
            if vid not in self._history:
                self._history.append(vid)

        reached_near_end = has_video and self._played_current and (d <= 5.0 or (d - max(t, self._max_t)) <= 3.0)
        at_end = has_video and (ended or (paused and reached_near_end))

        if has_video and not at_end:
            self._ended_since = None
            self._idle_since = None
            if vid and self.sponsorblock_enabled and not s.get("ad") and (not self._pending_vid or vid == self._pending_vid):
                self._ensure_sponsor_segments(vid)
                if not paused:
                    skipped_to = self._maybe_skip_sponsor(c, epoch, vid, t, d)
                    if skipped_to is not None:
                        t = skipped_to
                        if t > self._max_t:
                            self._max_t = t
            if not paused:
                self._last_watch = now
            elif t < 1.5 and not on_chooser and (now - self._last_advance < 25 or self._pending_vid) and (now - self._last_unpause > 3.0) and self.should_allow_autoplay():
                self._last_unpause = now
                c.evaluate("(function(){ var v = document.querySelector('video'); if (v && v.paused) v.play(); })()")

        if self.on_player_state and has_video and epoch == self._cast_epoch and not self._drop_requested:
            title = (s.get("title") or "").strip()
            display_title = f"YouTube: {title}" if title and not title.lower().startswith("youtube") else (title or "YouTube on TV (Ad-Free)")
            self.on_player_state({
                "state": "paused" if paused else "playing",
                "currentTime": t,
                "duration": d,
                "youtubeRunning": True,
                "stream": {
                    "url": f"https://www.youtube.com/tv?v={self._current or vid}",
                    "title": display_title,
                    "source": "youtube",
                },
            })

        # Direct video bump always preempts account chooser or current playback
        if self._next_video_override and self._skip.is_set():
            self._skip.clear()
            self._advance(c, "skip", s)
            return

        # 1. Account chooser -> "Watch as guest" (it sits below the default "Add account" focus)
        if self.auto_guest and on_chooser:
            if search_vid:
                self._pending_vid = search_vid
            if now - self._last_chooser > 3:
                self._last_chooser = now
                self._chooser_dismissed_at = now
                print("[autoplay] Account chooser detected -> pressing 'Watch as guest'")
                self._press(c, "ArrowDown", 40)
                time.sleep(0.5)
                self._press(c, "Enter", 13)
            return

        # 1b. If clicking "Watch as guest" landed on the home screen instead of starting the requested video, launch it
        if (self._chooser_dismissed_at and self._pending_vid and not on_chooser and not has_video
                and 4.0 < now - self._chooser_dismissed_at < 25.0):
            vid_to_open = self._pending_vid
            self._chooser_dismissed_at = 0.0
            self._last_advance = now
            print(f"[autoplay] Resuming requested video after guest chooser: {vid_to_open}")
            c.call("Page.navigate", {"url": f"https://www.youtube.com/tv?v={vid_to_open}"})
            return

        # 3. Manual skip or direct play_video override
        if self._skip.is_set():
            self._skip.clear()
            self._advance(c, "skip", s)
            return

        # 2. Jam Queue + Autoplay safety net: either the video ended, or the page dropped back to home
        if not self.should_allow_autoplay():
            return
        has_jam = bool(self.has_jam_items())
        if (not self.enabled and not has_jam) or not self._current or now - self._last_advance <= (4 if has_jam else 10):
            return
        if self._failed_advances >= self.MAX_FAILED_ADVANCES and not has_jam:
            return

        if at_end:
            if self._ended_since is None:
                self._ended_since = now
            # If a song is waiting in the Jam Queue, advance after 0.6s (before YouTube TV's 5s random countdown fires!)
            wait_sec = 0.6 if has_jam else 6.0
            if now - self._ended_since >= wait_sec:
                self._advance(c, "jam queue next" if has_jam else "video ended", s)
            return

        if not has_video and not on_chooser and self._played_current and (now - self._last_watch < 60):
            if self._idle_since is None:
                self._idle_since = now
            wait_sec = 1.2 if has_jam else 2.5
            if now - self._idle_since >= wait_sec:
                self._advance(c, "jam queue next" if has_jam else "fell back to the home screen", s)

    def _advance(self, c, reason, probe_state=None):
        nxt = None
        if self._next_video_override:
            nxt = self._next_video_override
            self._next_video_override = None
            self._failed_advances = 0
            reason = "play_video"
        elif self.pop_jam_next:
            try:
                jam_item = self.pop_jam_next()
            except Exception as e:
                print(f"[autoplay] jam pop failed: {e}")
                jam_item = None
            if jam_item:
                if jam_item.get("handled_externally"):
                    self._last_advance = time.time()
                    return
                nxt = jam_item.get("videoId")
                if nxt:
                    self._failed_advances = 0
                    reason = f"jam ({jam_item.get('addedBy', 'Guest')})"

        target_vid = self._current or self._pending_vid
        if not nxt:
            if not self.enabled and reason != "skip":
                return
            if not target_vid and probe_state:
                target_vid = probe_state.get("vid") or probe_state.get("searchVid") or video_id_of(probe_state.get("u"))
            if not target_vid:
                try:
                    s = json.loads(c.evaluate(PROBE_JS))
                    target_vid = s.get("vid") or s.get("searchVid") or video_id_of(s.get("u"))
                except Exception:
                    pass
            if not target_vid:
                return
            try:
                nxt = innertube_next(target_vid, set(self._history) | {target_vid})
            except Exception as e:
                print(f"[autoplay] couldn't look up the next video: {e}")
                self._last_advance = time.time()
                return
            if not nxt:
                print("[autoplay] no next video found")
                self._last_advance = time.time()
                return
        print(f"[autoplay] {reason}: {target_vid} -> {nxt}")
        if nxt not in self._history:
            self._history.append(nxt)
        self._current = nxt
        self._pending_vid = nxt
        self._played_current = False
        self._max_t = 0.0
        self._ended_since = None
        self._idle_since = None
        self._last_watch = self._last_advance = time.time()
        self._failed_advances += 1
        c.call("Page.navigate", {"url": f"https://www.youtube.com/tv?v={nxt}"})
