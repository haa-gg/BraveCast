#!/usr/bin/env python3
"""
Cross-platform QA suite simulating messy user devices for BraveCast:
- Port collisions (dynamic HTTP port & CDP port swapping)
- Missing / corrupt Brave-Kiosk Local State & stale Chromium SingletonLocks
- Missing Brave Browser auto-install & override resolution
- Multi-command HDMI-CEC wake fallback (cec-client + cec-ctl)
- TV input swap / built-in speaker audio guard (TvSwapGuard)
- Aggressive cross-platform bump transitions & phone SSE isolation
- OTA updater resilience against corrupt archives & broken Python syntax
"""

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RECEIVER_DIR = os.path.join(REPO_ROOT, "receiver")
if RECEIVER_DIR not in sys.path:
    sys.path.insert(0, RECEIVER_DIR)

import platform_support as ps
import server as srv
import updater


class TestDynamicPorts(unittest.TestCase):
    def test_find_free_port_skips_busy_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            busy_port = busy.getsockname()[1]
            chosen = srv.find_free_port(busy_port, host="127.0.0.1", span=10)
            self.assertNotEqual(chosen, busy_port)
            self.assertGreater(chosen, 0)

    def test_bind_http_server_swaps_when_busy(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            busy_port = busy.getsockname()[1]

            with self.assertRaises(OSError):
                srv.bind_http_server("127.0.0.1", busy_port, srv.BraveCastHandler, strict=True)

            httpd, actual_port = srv.bind_http_server("127.0.0.1", busy_port, srv.BraveCastHandler, strict=False, span=10)
            try:
                self.assertNotEqual(actual_port, busy_port)
                self.assertEqual(httpd.server_address[1], actual_port)
            finally:
                httpd.server_close()


class TestMessyProfilesAndBrowser(unittest.TestCase):
    def test_ensure_widevine_opted_in_handles_corrupt_local_state(self):
        tmp = tempfile.mkdtemp(prefix="bc_widevine_")
        try:
            ls_path = os.path.join(tmp, "Local State")
            with open(ls_path, "w", encoding="utf-8") as f:
                f.write("{corrupt json!!!")
            srv.ensure_widevine_opted_in(tmp)
            with open(ls_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertTrue(data["brave"]["widevine_opted_in"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_kill_kiosk_removes_stale_locks_and_reaps_posix_process(self):
        tmp = tempfile.mkdtemp(prefix="bc_locks_")
        try:
            for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
                with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                    f.write("stale")

            if not ps.IS_WINDOWS:
                proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", tmp])
                time.sleep(0.15)
                self.assertIsNone(proc.poll())
                ps.kill_kiosk(tmp)
                self.assertIsNotNone(proc.poll())
            else:
                with mock.patch.object(ps, "_ps"):
                    ps.kill_kiosk(tmp)

            for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
                self.assertFalse(os.path.exists(os.path.join(tmp, name)))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ensure_browser_respects_override_and_install_fallback(self):
        tmp = tempfile.mkdtemp(prefix="bc_browser_")
        try:
            fake_bin = os.path.join(tmp, "brave-test")
            with open(fake_bin, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n")
            with mock.patch.dict(os.environ, {"BRAVECAST_BROWSER": fake_bin}):
                self.assertTrue(ps.browser_exists())
                self.assertEqual(ps.ensure_browser(auto_install=True), fake_bin)

            missing_bin = os.path.join(tmp, "missing-brave")
            with mock.patch.dict(os.environ, {"BRAVECAST_BROWSER": missing_bin}):
                self.assertFalse(ps.browser_exists(missing_bin))
                self.assertEqual(ps.ensure_browser(auto_install=False), missing_bin)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestMultiCecAndTvGuard(unittest.TestCase):
    def test_cec_wake_tv_tries_cec_client_and_cec_ctl(self):
        ps._cec_last = 0.0
        calls = []

        def fake_which(name):
            if name in ("cec-client", "cec-ctl"):
                return f"/usr/bin/{name}"
            return None

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs.get("input")))
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(shutil, "which", side_effect=fake_which), \
             mock.patch.object(ps, "_run", side_effect=fake_run), \
             mock.patch.dict(os.environ, {"BRAVECAST_CEC": "1"}):
            ps.cec_wake_tv()

        cec_client_seqs = [inp for cmd, inp in calls if cmd[0].endswith("cec-client")]
        cec_ctl_cmds = [cmd for cmd, _ in calls if cmd[0].endswith("cec-ctl")]
        self.assertGreaterEqual(len(cec_client_seqs), 2)
        self.assertGreaterEqual(len(cec_ctl_cmds), 3)

    def test_tv_swap_guard_state_machine(self):
        hdmi = {"supported": True, "isBuiltinSpeaker": False, "name": "TV HDMI", "transport": "hdmi"}
        builtin = {"supported": True, "isBuiltinSpeaker": True, "name": "Built-in Speakers", "transport": "bltn"}
        headphones = {"supported": True, "isBuiltinSpeaker": False, "name": "Headphones", "transport": "bltn"}
        tv_awake = {"supported": True, "externalCount": 1, "externalAwake": True}
        tv_asleep = {"supported": True, "externalCount": 1, "externalAwake": False}
        no_tv = {"supported": True, "externalCount": 0, "externalAwake": False}

        # Transient 1-2 poll blip (e.g. closing laptop lid into clamshell mode) must NOT stop playback
        g = srv.TvSwapGuard(confirm_polls=3)
        reason, clr = g.evaluate(hdmi, tv_awake, media_active=True, login_mode=False, within_wake_grace=False)
        self.assertIsNone(reason)
        self.assertTrue(clr)
        for _ in range(2):
            reason, _ = g.evaluate(builtin, tv_awake, media_active=True, login_mode=False, within_wake_grace=True)
            self.assertIsNone(reason)
        # HDMI recovers on poll 3 -> streak resets, sustained fallback still takes 3 full polls
        reason, clr = g.evaluate(hdmi, tv_awake, media_active=True, login_mode=False, within_wake_grace=False)
        self.assertIsNone(reason)
        self.assertTrue(clr)
        self.assertIsNone(g.evaluate(builtin, tv_awake, media_active=True, login_mode=False, within_wake_grace=True)[0])
        self.assertIsNone(g.evaluate(builtin, tv_awake, media_active=True, login_mode=False, within_wake_grace=True)[0])
        reason, _ = g.evaluate(builtin, tv_awake, media_active=True, login_mode=False, within_wake_grace=True)
        self.assertIsNotNone(reason)
        self.assertIn("fell back", reason)

        # Sustained display sleep stops playback after confirm_polls
        g2 = srv.TvSwapGuard(confirm_polls=3)
        g2.evaluate(hdmi, tv_awake, media_active=True, login_mode=False, within_wake_grace=False)
        self.assertIsNone(g2.evaluate(hdmi, tv_asleep, media_active=True, login_mode=False, within_wake_grace=False)[0])
        self.assertIsNone(g2.evaluate(hdmi, tv_asleep, media_active=True, login_mode=False, within_wake_grace=False)[0])
        reason, _ = g2.evaluate(hdmi, tv_asleep, media_active=True, login_mode=False, within_wake_grace=False)
        self.assertIsNotNone(reason)
        self.assertIn("asleep", reason)

        g3 = srv.TvSwapGuard()
        reason, _ = g3.evaluate(headphones, no_tv, media_active=True, login_mode=False, within_wake_grace=False)
        self.assertIsNone(reason)

        g4 = srv.TvSwapGuard()
        reason, _ = g4.evaluate(builtin, no_tv, media_active=True, login_mode=False, within_wake_grace=False)
        self.assertIsNone(reason)


class TestBumpAndServerEndpoints(unittest.TestCase):
    def test_aggressive_bump_and_sse_isolation(self):
        launched = []
        wakes = []
        kiosk_kills = []
        spotify_stops = []
        cinema_alive = [False]
        yt_alive = [False]
        navigated = []

        def fake_launch(url, is_youtube=True, kiosk=True, wake=True):
            if wake:
                srv._last_wake_at = time.time()
                wakes.append(time.time())
            kiosk_kills.append(srv.KIOSK_DIR)
            launched.append({"url": url, "is_youtube": is_youtube, "kiosk": kiosk, "wake": wake})

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.BraveCastHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{port}"

        def post(path, body, is_json=True):
            raw = json.dumps(body).encode() if is_json else body.encode()
            headers = {"Content-Type": "application/json"} if is_json else {"Content-Type": "application/x-www-form-urlencoded"}
            req = urllib.request.Request(base + path, data=raw, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read().decode("utf-8", "replace")

        def get_json(path):
            with urllib.request.urlopen(base + path, timeout=5) as r:
                return json.loads(r.read().decode("utf-8"))

        try:
            with mock.patch.object(srv, "launch_brave_kiosk", side_effect=fake_launch), \
                 mock.patch.object(srv, "wake_tv_and_screen", side_effect=lambda: wakes.append(time.time())), \
                 mock.patch.object(ps, "activate_kiosk", lambda d=None: None), \
                 mock.patch.object(ps, "kill_kiosk", side_effect=lambda d: kiosk_kills.append(d)), \
                 mock.patch.object(ps, "stop_spotify_if_active", side_effect=lambda: (spotify_stops.append(time.time()) or True)), \
                 mock.patch.object(srv.autopilot, "web_cinema_alive", side_effect=lambda: cinema_alive[0]), \
                 mock.patch.object(srv.autopilot, "page_alive", side_effect=lambda: yt_alive[0]), \
                 mock.patch.object(srv.autopilot, "navigate_video", side_effect=lambda vid: (navigated.append(vid) or True)):

                # Prime Video -> YouTube bump even if legacy mode='queue'
                cinema_alive[0] = True
                post("/api/amazon", {"url": "https://www.amazon.com/gp/video/detail/B001234567"})
                _, body = post("/api/cast", {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "mode": "queue"})
                res = json.loads(body)
                self.assertFalse(res["queued"])
                self.assertEqual(launched[-1]["url"], "https://www.youtube.com/tv?v=dQw4w9WgXcQ")
                self.assertTrue(launched[-1]["is_youtube"])

                # YouTube -> Phone DIAL video bump
                yt_alive[0] = True
                cinema_alive[0] = False
                code, _ = post("/apps/YouTube", "v=jNQXAC9IVRw", is_json=False)
                self.assertEqual(code, 201)
                self.assertEqual(navigated[-1], "jNQXAC9IVRw")

                # Prime Video -> Phone DIAL pairingCode bump
                yt_alive[0] = False
                cinema_alive[0] = True
                before = len(launched)
                code, _ = post("/apps/YouTube", "pairingCode=99887766", is_json=False)
                self.assertEqual(code, 201)
                self.assertEqual(len(launched), before + 1)
                self.assertIn("pairingCode=99887766", launched[-1]["url"])

                # Phone SSE clients don't spoof active /receiver
                q_phone = srv.state_mgr.register_sse(is_receiver=False)
                try:
                    cinema_alive[0] = False
                    before = len(launched)
                    post("/api/cast", {"url": "https://cdn.example.com/live.m3u8", "title": "HLS"})
                    self.assertEqual(len(launched), before + 1)
                    self.assertTrue(launched[-1]["url"].endswith("/receiver"))
                finally:
                    srv.state_mgr.unregister_sse(q_phone)

                # Quiet stop does NOT wake TV
                wakes_before = len(wakes)
                srv.stop_playback_quietly("HDMI audio dropped")
                self.assertEqual(len(wakes), wakes_before)
                st = get_json("/api/status")
                self.assertEqual(st["state"], "idle")
                self.assertTrue(st["audioGuard"]["blocked"])
                self.assertFalse(srv.autopilot.should_allow_autoplay())
        finally:
            httpd.shutdown()
            httpd.server_close()


class TestUpdaterResilience(unittest.TestCase):
    def test_apply_update_rejects_broken_python_syntax(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            bad_py = b"def broken(:\n    pass\n"
            info = tarfile.TarInfo("BraveCast-main/receiver/server.py")
            info.size = len(bad_py)
            tf.addfile(info, io.BytesIO(bad_py))
        tar_bytes = buf.getvalue()

        class FakeResp:
            def __init__(self, data):
                self._data = data
            def read(self):
                return self._data
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        fake_status = {
            "ok": True,
            "updateAvailable": True,
            "local": {"sha": "111", "shortSha": "111"},
            "remote": {"sha": "222", "shortSha": "222", "message": "test"},
        }
        with mock.patch.object(updater, "check_for_update", return_value=fake_status), \
             mock.patch.object(updater, "_is_git_dirty", return_value=False), \
             mock.patch.object(urllib.request, "urlopen", return_value=FakeResp(tar_bytes)):
            res = updater.apply_update(force=False)
        self.assertFalse(res.get("updated"))
        self.assertIn("error", res)


class TestSecurityAndCrossPlatformGuards(unittest.TestCase):
    def test_origin_and_proxy_ssrf_guards(self):
        self.assertTrue(srv.is_allowed_origin(""))
        self.assertTrue(srv.is_allowed_origin("chrome-extension://abcdefghijklmnop"))
        self.assertTrue(srv.is_allowed_origin("http://localhost:8099"))
        self.assertTrue(srv.is_allowed_origin("http://192.168.1.50:8099"))
        self.assertTrue(srv.is_allowed_origin("http://100.64.0.1:8099"))
        self.assertFalse(srv.is_allowed_origin("https://evil.example.com"))

        self.assertFalse(srv.is_safe_proxy_url("http://127.0.0.1:8099/api/status"))
        self.assertFalse(srv.is_safe_proxy_url("http://169.254.169.254/latest/meta-data/"))
        self.assertFalse(srv.is_safe_proxy_url("http://192.168.1.1/admin"))
        self.assertFalse(srv.is_safe_proxy_url("file:///etc/passwd"))
        with mock.patch.object(
            socket,
            "getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        ):
            self.assertTrue(srv.is_safe_proxy_url("https://cdn.example.com/live.m3u8"))

    def test_pin_and_disallowed_origin_enforcement(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.BraveCastHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{port}"
        try:
            with mock.patch.object(srv, "API_PIN", "4321"):
                # Public origin blocked with 403
                req_bad_origin = urllib.request.Request(
                    base + "/api/wake",
                    data=b"{}",
                    headers={"Content-Type": "application/json", "Origin": "https://evil.example.com"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_bad_origin, timeout=5)
                self.assertEqual(ctx.exception.code, 403)

                # Missing PIN blocked with 401
                req_no_pin = urllib.request.Request(
                    base + "/api/wake",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx2:
                    urllib.request.urlopen(req_no_pin, timeout=5)
                self.assertEqual(ctx2.exception.code, 401)

                # Valid PIN succeeds with 200
                with mock.patch.object(ps, "wake_display"):
                    req_ok = urllib.request.Request(
                        base + "/api/wake",
                        data=b"{}",
                        headers={"Content-Type": "application/json", "X-BraveCast-Pin": "4321"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_ok, timeout=5) as r:
                        self.assertEqual(r.status, 200)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_linux_pactl_audio_output_parsing(self):
        sinks = (
            "Sink #0\n"
            "\tName: alsa_output.pci-0000_00_1f.3.analog-stereo\n"
            "\tActive Port: analog-output-speaker\n"
            "Sink #1\n"
            "\tName: alsa_output.pci-0000_00_1f.3.hdmi-stereo\n"
            "\tActive Port: hdmi-output-0\n"
        )
        with mock.patch.object(shutil, "which", return_value="/usr/bin/pactl"), \
             mock.patch.object(
                 ps,
                 "_run",
                 side_effect=[
                     subprocess.CompletedProcess(["pactl"], 0, stdout="alsa_output.pci-0000_00_1f.3.analog-stereo\n"),
                     subprocess.CompletedProcess(["pactl"], 0, stdout=sinks),
                 ],
             ):
            info = ps._get_linux_audio_output_info()
        self.assertTrue(info["supported"])
        self.assertTrue(info["isBuiltinSpeaker"])
        self.assertTrue(info["hasExternalAudio"])

    def test_mac_autostart_plist_toggle(self):
        import plistlib
        with tempfile.TemporaryDirectory() as tmp:
            plist_path = os.path.join(tmp, "com.bravecast.receiver.plist")
            with open(plist_path, "wb") as f:
                plistlib.dump({"Label": "com.bravecast.receiver", "RunAtLoad": True}, f)
            with mock.patch.object(ps, "IS_MAC", True), \
                 mock.patch.object(ps, "IS_WINDOWS", False), \
                 mock.patch.object(ps, "IS_LINUX", False):
                self.assertTrue(ps.get_autostart_enabled(plist_path=plist_path)["enabled"])
                res_off = ps.set_autostart_enabled(False, plist_path=plist_path)
                self.assertTrue(res_off["ok"])
                self.assertFalse(ps.get_autostart_enabled(plist_path=plist_path)["enabled"])
                res_on = ps.set_autostart_enabled(True, plist_path=plist_path)
                self.assertTrue(res_on["ok"])
                self.assertTrue(ps.get_autostart_enabled(plist_path=plist_path)["enabled"])

    def test_windows_taskbar_hide_and_restore(self):
        calls = []

        class FakeUser32:
            def FindWindowExW(self, parent, after, cls, title):
                if after == 0 and cls in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
                    return 101 if cls == "Shell_TrayWnd" else 202
                return 0

            def ShowWindow(self, hwnd, cmd):
                calls.append((hwnd, cmd))
                return 1

        fake_ctypes = type("FakeCtypes", (), {"windll": type("FakeWindll", (), {"user32": FakeUser32()})()})()
        with mock.patch.object(ps, "IS_WINDOWS", True), \
             mock.patch.dict("sys.modules", {"ctypes": fake_ctypes}):
            ps.set_windows_taskbar_visible(False)
            ps.set_windows_taskbar_visible(True)
        self.assertEqual(calls, [(101, 0), (202, 0), (101, 5), (202, 5)])

    def test_linux_wpctl_fallback_and_autostart_capture(self):
        wpctl_out = (
            "Audio\n"
            " ├─ Sinks:\n"
            " │  *   42. Built-in Audio Analog Stereo [vol: 0.70]\n"
            " │      43. vc4-hdmi-0 Digital Stereo [vol: 1.00]\n"
            " └─ Sources:\n"
        )
        with mock.patch.object(ps, "IS_LINUX", True), \
             mock.patch.object(ps, "ensure_display_env"), \
             mock.patch.object(shutil, "which", side_effect=lambda cmd: "/usr/bin/wpctl" if cmd == "wpctl" else None), \
             mock.patch.object(ps, "_run", return_value=subprocess.CompletedProcess(["wpctl"], 0, stdout=wpctl_out)):
            info = ps._get_linux_audio_output_info()
        self.assertTrue(info["supported"])
        self.assertTrue(info["isBuiltinSpeaker"])
        self.assertTrue(info["hasExternalAudio"])

        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return subprocess.CompletedProcess(cmd, 0, stdout="enabled\n", stderr="")

        with mock.patch.object(ps, "IS_MAC", False), \
             mock.patch.object(ps, "IS_WINDOWS", False), \
             mock.patch.object(ps, "IS_LINUX", True), \
             mock.patch.object(shutil, "which", return_value="/usr/bin/systemctl"), \
             mock.patch.object(ps, "_run", side_effect=fake_run):
            st = ps.get_autostart_enabled()
            tog = ps.set_autostart_enabled(True)
        self.assertTrue(st["enabled"])
        self.assertTrue(tog["ok"])
        self.assertTrue(all(kw.get("capture_output") is True for _, kw in calls))

    def test_innertube_next_falls_back_on_403(self):
        import autoplay

        class FakeResp:
            def __init__(self, payload):
                self._payload = payload
            def read(self):
                return json.dumps(self._payload).encode()
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        seen_clients = []

        def fake_urlopen(req, timeout=10):
            url = getattr(req, "full_url", str(req))
            if "youtubei/v1/next" in url:
                body = json.loads(req.data.decode())
                cname = body["context"]["client"]["clientName"]
                seen_clients.append(cname)
                if cname == "WEB":
                    raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
                return FakeResp({"related": {"videoId": "abcdefghijk"}})
            return FakeResp({})

        with mock.patch.object(autoplay, "innertube_client_version", return_value="2.20261222.00.00"), \
             mock.patch.object(autoplay.urllib.request, "urlopen", side_effect=fake_urlopen):
            nxt = autoplay.innertube_next("dQw4w9WgXcQ", {"dQw4w9WgXcQ"})
        self.assertEqual(nxt, "abcdefghijk")
        self.assertIn("WEB", seen_clients)
        self.assertIn("TVHTML5", seen_clients)

        # If all /next clients return 403, fall back to oembed + yt_search
        def all_403(req, timeout=10):
            url = getattr(req, "full_url", str(req))
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)

        with mock.patch.object(autoplay, "innertube_client_version", return_value="2.20261222.00.00"), \
             mock.patch.object(autoplay.urllib.request, "urlopen", side_effect=all_403), \
             mock.patch.object(autoplay, "yt_oembed", return_value={"title": "Rick Astley"}), \
             mock.patch.object(autoplay, "yt_search", return_value=[{"videoId": "dQw4w9WgXcQ"}, {"videoId": "fallback1234"}]):
            nxt2 = autoplay.innertube_next("dQw4w9WgXcQ", {"dQw4w9WgXcQ"})
        self.assertEqual(nxt2, "fallback1234")

    def test_sponsorblock_hash_prefix_fetch_merge_and_skip(self):
        import hashlib
        import autoplay

        vid = "dQw4w9WgXcQ"
        prefix = hashlib.sha256(vid.encode("utf-8")).hexdigest()[:4]

        class FakeResp:
            def __init__(self, payload):
                self._payload = payload
            def read(self):
                return json.dumps(self._payload).encode()
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        seen_urls = []

        def fake_urlopen(req, timeout=6.0):
            url = getattr(req, "full_url", str(req))
            seen_urls.append(url)
            return FakeResp([
                {"videoID": "other123456", "segments": [{"category": "sponsor", "actionType": "skip", "segment": [1, 5]}]},
                {
                    "videoID": vid,
                    "segments": [
                        {"category": "sponsor", "actionType": "skip", "segment": [10.0, 22.0]},
                        {"category": "selfpromo", "actionType": "skip", "segment": [22.2, 28.0]},
                        {"category": "sponsor", "actionType": "mute", "segment": [30.0, 35.0]},
                        {"category": "sponsor", "actionType": "skip", "segment": [175.0, 180.0]},
                    ],
                },
            ])

        with mock.patch.object(autoplay.urllib.request, "urlopen", side_effect=fake_urlopen):
            segs = autoplay.fetch_sponsorblock_segments(vid, categories=["sponsor", "selfpromo"])
        self.assertTrue(any(f"/api/skipSegments/{prefix}?" in u for u in seen_urls))
        # Adjacent [10,22] + [22.2,28] merge cleanly; mute actionType is ignored
        self.assertEqual(len(segs), 2)
        self.assertEqual((segs[0][0], segs[0][1]), (10.0, 28.0))
        self.assertEqual(segs[1], (175.0, 180.0, "sponsor"))

        # 404 from SponsorBlock means "no segments for prefix" -> []
        def raise_404(req, timeout=6.0):
            raise urllib.error.HTTPError(getattr(req, "full_url", str(req)), 404, "Not Found", {}, None)

        with mock.patch.object(autoplay.urllib.request, "urlopen", side_effect=raise_404):
            self.assertEqual(autoplay.fetch_sponsorblock_segments(vid), [])

        # Autopilot skips sponsor via CDP, clamps near-end segments, and doesn't fight manual rewind
        evals = []

        class FakeCDP:
            def evaluate(self, js):
                evals.append(js)
                return "true"

        ap = autoplay.YouTubeAutopilot(9223, lambda: True)
        ap._sb_cache[vid] = segs
        self.assertEqual(ap._maybe_skip_sponsor(FakeCDP(), 1, vid, 12.0, 180.0), 28.0)
        self.assertIsNone(ap._maybe_skip_sponsor(FakeCDP(), 1, vid, 15.0, 180.0))  # same epoch+start skipped once
        self.assertEqual(ap._maybe_skip_sponsor(FakeCDP(), 1, vid, 176.0, 180.0), 179.85)
        self.assertEqual(len(evals), 2)
        self.assertIn("v.currentTime = 28.000", evals[0])
        self.assertIn("v.currentTime = 179.850", evals[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
