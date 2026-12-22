"""
Cross-platform helpers for BraveCast (macOS, Windows, Linux / Raspberry Pi).

Everything OS-specific lives here so server.py stays platform-neutral:
  - locating the Brave binary and the dedicated kiosk profile directory
  - waking the display (which wakes the TV over HDMI), plus HDMI-CEC where available
  - keeping the machine awake
  - killing / focusing the kiosk window
"""

import os
import shutil
import signal
import subprocess
import sys
import threading
import time

IS_WINDOWS = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

# Don't flash a console window for helper commands on Windows
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def _run(cmd, **kwargs):
    kwargs.setdefault("check", False)
    if IS_WINDOWS:
        kwargs.setdefault("creationflags", _NO_WINDOW)
    return subprocess.run(cmd, **kwargs)


def _ps(script):
    """Run a PowerShell snippet (Windows only)."""
    return _run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


# --- Identity ----------------------------------------------------------------

def is_raspberry_pi():
    try:
        with open("/proc/device-tree/model", "rb") as f:
            return b"Raspberry Pi" in f.read()
    except OSError:
        return False


def default_device_label():
    """Suffix for the default cast-target name, e.g. 'BraveCast (Pi)'."""
    if IS_MAC:
        return "Mac"
    if IS_WINDOWS:
        return "PC"
    return "Pi" if is_raspberry_pi() else "Linux"


# --- Paths -------------------------------------------------------------------

def kiosk_profile_dir():
    """Dedicated Brave profile so kiosk flags never collide with the user's normal browser."""
    override = os.environ.get("BRAVECAST_PROFILE_DIR")
    if override:
        return override
    if IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
        return os.path.join(base, "BraveSoftware", "Brave-Kiosk")
    if IS_MAC:
        return os.path.expanduser("~/Library/Application Support/BraveSoftware/Brave-Kiosk")
    return os.path.expanduser("~/.config/BraveSoftware/Brave-Kiosk")


_warned_chromium = False


def find_browser():
    """Return the path to the Brave executable (override with BRAVECAST_BROWSER)."""
    global _warned_chromium
    override = os.environ.get("BRAVECAST_BROWSER")
    if override:
        return override

    candidates = []
    if IS_MAC:
        candidates.append("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser")
        candidates.append(os.path.expanduser("~/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"))
    elif IS_WINDOWS:
        for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                candidates.append(
                    os.path.join(base, "BraveSoftware", "Brave-Browser", "Application", "brave.exe")
                )
    else:
        for name in ("brave-browser", "brave", "brave-browser-stable"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
        candidates.append("/opt/brave.com/brave/brave-browser")

    for path in candidates:
        if os.path.exists(path):
            return path

    if IS_LINUX:
        # 32-bit Raspberry Pi OS has no Brave build. Chromium works, but without Brave Shields ad blocking.
        for name in ("chromium-browser", "chromium"):
            found = shutil.which(name)
            if found:
                if not _warned_chromium:
                    print("[browser] Brave not found - falling back to Chromium (no Brave Shields ad blocking).")
                    _warned_chromium = True
                return found

    return candidates[0] if candidates else "brave"


def browser_exists(path=None):
    """Return True if `path` (or `find_browser()`) resolves to an installed executable."""
    target = path or find_browser()
    return bool(target and (os.path.exists(target) or shutil.which(target)))


_browser_install_lock = threading.Lock()


def ensure_browser(auto_install=None):
    """
    Ensure Brave Browser (or Linux Chromium fallback) is installed, downloading Brave
    automatically if missing (disable with BRAVECAST_AUTO_INSTALL_BROWSER=0).
    """
    if auto_install is None:
        auto_install = os.environ.get("BRAVECAST_AUTO_INSTALL_BROWSER") != "0"

    path = find_browser()
    if browser_exists(path) or not auto_install:
        return path

    with _browser_install_lock:
        path = find_browser()
        if browser_exists(path):
            return path

        import tempfile
        import urllib.request

        print("[browser] Brave Browser not detected — downloading & installing Brave automatically...")
        try:
            if IS_MAC:
                tmp_dmg = os.path.join(tempfile.gettempdir(), f"bravecast_brave_{os.getpid()}.dmg")
                mount_dir = ""
                try:
                    urllib.request.urlretrieve("https://laptop-updates.brave.com/latest/osx", tmp_dmg)
                    attach = subprocess.run(
                        ["hdiutil", "attach", tmp_dmg, "-nobrowse", "-readonly"],
                        capture_output=True,
                        text=True,
                        timeout=120,
                    )
                    for line in (attach.stdout or "").splitlines():
                        parts = line.split("\t")
                        if parts and os.path.isdir(parts[-1].strip()):
                            mount_dir = parts[-1].strip()
                    src_app = os.path.join(mount_dir, "Brave Browser.app") if mount_dir else ""
                    if src_app and os.path.isdir(src_app):
                        for dest_root in ("/Applications", os.path.expanduser("~/Applications")):
                            try:
                                os.makedirs(dest_root, exist_ok=True)
                                dest_app = os.path.join(dest_root, "Brave Browser.app")
                                if os.path.exists(dest_app):
                                    shutil.rmtree(dest_app, ignore_errors=True)
                                shutil.copytree(src_app, dest_app, symlinks=True)
                                print(f"[browser] Installed Brave Browser to {dest_app}")
                                break
                            except OSError:
                                continue
                finally:
                    if mount_dir:
                        _run(["hdiutil", "detach", mount_dir, "-quiet"])
                    if os.path.exists(tmp_dmg):
                        try:
                            os.unlink(tmp_dmg)
                        except OSError:
                            pass

            elif IS_WINDOWS:
                installed = False
                if shutil.which("winget"):
                    res = _run([
                        "winget", "install", "--id", "Brave.Brave", "-e",
                        "--accept-package-agreements", "--accept-source-agreements", "--silent",
                    ])
                    installed = (res.returncode == 0)
                if not installed:
                    import platform as _plat
                    arch = (_plat.machine() or "").lower()
                    url = "https://laptop-updates.brave.com/latest/winarm64" if "arm" in arch else "https://laptop-updates.brave.com/latest/winx64"
                    tmp_exe = os.path.join(tempfile.gettempdir(), f"bravecast_brave_{os.getpid()}.exe")
                    try:
                        urllib.request.urlretrieve(url, tmp_exe)
                        _run([tmp_exe, "/silent", "/install"])
                    finally:
                        if os.path.exists(tmp_exe):
                            try:
                                os.unlink(tmp_exe)
                            except OSError:
                                pass

            elif IS_LINUX:
                import platform as _plat
                arch = (_plat.machine() or "").lower()
                if arch not in ("armv7l", "armv6l", "i386", "i686") and shutil.which("curl"):
                    can_sudo = (os.geteuid() == 0) or (_run(["sudo", "-n", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0)
                    if can_sudo:
                        subprocess.run(
                            ["sh", "-c", "curl -fsS https://dl.brave.com/install.sh | sh"],
                            check=False,
                            timeout=180,
                        )
        except Exception as e:
            print(f"[browser] Auto-install of Brave Browser failed: {e}")

    return find_browser()


def extra_browser_flags():
    """Platform-specific Brave flags appended to the kiosk command line."""
    if IS_LINUX:
        return [
            "--ozone-platform-hint=auto",   # native Wayland on Raspberry Pi OS Bookworm, X11 otherwise
            "--password-store=basic",       # never pop up a keyring unlock prompt on a headless box
        ]
    return []


# --- Linux session environment -----------------------------------------------

def ensure_display_env():
    """
    When started from systemd at boot, the process has no DISPLAY / WAYLAND_DISPLAY.
    Find the desktop session's sockets lazily (they only exist after auto-login finishes).
    """
    if not IS_LINUX:
        return
    runtime = os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    if not os.environ.get("WAYLAND_DISPLAY"):
        for name in ("wayland-0", "wayland-1"):
            if os.path.exists(os.path.join(runtime, name)):
                os.environ["WAYLAND_DISPLAY"] = name
                break
    if not os.environ.get("DISPLAY") and os.path.exists("/tmp/.X11-unix/X0"):
        os.environ["DISPLAY"] = ":0"


# --- HDMI-CEC (Raspberry Pi / any Linux box with a CEC adapter) ---------------

_cec_lock = threading.Lock()
_cec_last = 0.0


def cec_wake_tv():
    """
    Power the TV on and claim the active source using multiple HDMI-CEC tools/commands
    (`cec-client`, `cec-ctl`), since different TVs and Pi OS versions respond to different sequences.
    Disable with BRAVECAST_CEC=0.
    """
    global _cec_last
    if os.environ.get("BRAVECAST_CEC") == "0":
        return
    cec = shutil.which("cec-client")
    cec_ctl = shutil.which("cec-ctl")
    if not cec and not cec_ctl:
        return
    with _cec_lock:
        if time.time() - _cec_last < 60:  # wake_display() is called on every play/pause; don't spam the bus
            return
        _cec_last = time.time()
        try:
            if cec:
                for seq in (b"on 0\nas\n", b"tx 4F:82:10:00\n"):
                    _run([cec, "-s", "-d", "1"], input=seq,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            if cec_ctl:
                for cmd in (
                    [cec_ctl, "--playback", "-S"],
                    [cec_ctl, "--to", "0", "--image-view-on"],
                    [cec_ctl, "--to", "0", "--active-source", "phys-addr=1.0.0.0"],
                ):
                    _run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except Exception as e:
            print(f"CEC wake failed: {e}")


# --- Display / power ---------------------------------------------------------

def wake_display():
    """
    Wake the display and try multiple input-swap / display-wake commands so the TV
    switches to or wakes on this machine's port across macOS, Windows, and Linux/Pi.
    """
    try:
        if IS_MAC:
            _run(["caffeinate", "-u", "-t", "4"])
            m1ddc = shutil.which("m1ddc")
            if m1ddc:
                _run([m1ddc, "set", "power", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif IS_WINDOWS:
            import ctypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint]
            kernel32.SetThreadExecutionState.restype = ctypes.c_uint
            ES_SYSTEM_REQUIRED = 0x00000001
            ES_DISPLAY_REQUIRED = 0x00000002
            kernel32.SetThreadExecutionState(ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)

            # Ask Windows to power on connected monitors (HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, -1)
            try:
                user32.SendMessageW(0xFFFF, 0x0112, 0xF170, -1)
            except Exception:
                pass

            # A synthetic 1px wiggle is what actually brings a blanked display back
            MOUSEEVENTF_MOVE = 0x0001
            user32.mouse_event(MOUSEEVENTF_MOVE, 1, 0, 0, 0)
            user32.mouse_event(MOUSEEVENTF_MOVE, -1, 0, 0, 0)
        elif IS_LINUX:
            ensure_display_env()
            # CEC can take several seconds, so never block the cast request on it
            threading.Thread(target=cec_wake_tv, daemon=True).start()

            if shutil.which("vcgencmd"):
                _run(["vcgencmd", "display_power", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wlr-randr"):
                out = _run(["wlr-randr"], capture_output=True, text=True).stdout or ""
                for line in out.splitlines():
                    if line and not line[0].isspace():  # output names are the unindented lines
                        _run(["wlr-randr", "--output", line.split()[0], "--on"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if os.environ.get("DISPLAY"):
                if shutil.which("xrandr"):
                    out = _run(["xrandr", "--query"], capture_output=True, text=True).stdout or ""
                    for line in out.splitlines():
                        if " connected" in line:
                            _run(["xrandr", "--output", line.split()[0], "--auto"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if shutil.which("xset"):
                    _run(["xset", "dpms", "force", "on"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    _run(["xset", "s", "reset"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print(f"Error waking display: {e}")


class KeepAwake:
    """Prevent system and display sleep for as long as the receiver is running."""

    def __init__(self):
        self._proc = None
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        try:
            if IS_MAC:
                self._proc = subprocess.Popen(["caffeinate", "-d", "-i"])
            elif IS_WINDOWS:
                self._thread = threading.Thread(target=self._windows_loop, daemon=True)
                self._thread.start()
            elif IS_LINUX and shutil.which("systemd-inhibit"):
                self._proc = self._linux_inhibit()
        except Exception as e:
            print(f"Could not start keep-awake: {e}")

    @staticmethod
    def _linux_inhibit():
        # Hold a systemd inhibitor lock; also ignore the lid switch where polkit allows it
        for what in ("idle:sleep:handle-lid-switch", "idle:sleep"):
            proc = subprocess.Popen(
                ["systemd-inhibit", f"--what={what}", "--who=BraveCast", "--why=Media receiver",
                 "--mode=block", "sleep", "infinity"],
                start_new_session=True,
            )
            time.sleep(0.5)
            if proc.poll() is None:
                return proc
        return None

    def _windows_loop(self):
        import ctypes

        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        ES_DISPLAY_REQUIRED = 0x00000002
        ES_AWAYMODE_REQUIRED = 0x00000040
        kernel32 = ctypes.windll.kernel32
        kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint]
        kernel32.SetThreadExecutionState.restype = ctypes.c_uint
        flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
        if os.environ.get("BRAVECAST_KEEP_DISPLAY", "1") != "0":
            flags |= ES_DISPLAY_REQUIRED
        # Refresh execution state periodically on this thread so the laptop never sleeps or drops Wi-Fi
        while not self._stop.is_set():
            kernel32.SetThreadExecutionState(flags)
            if self._stop.wait(60):
                break
        kernel32.SetThreadExecutionState(ES_CONTINUOUS)

    def stop(self):
        if self._proc:
            if IS_LINUX:
                try:  # systemd-inhibit forks the child; kill the whole group so `sleep infinity` doesn't leak
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
                except Exception:
                    self._proc.terminate()
            else:
                self._proc.terminate()
        self._stop.set()


# --- Kiosk window management -------------------------------------------------

def _collect_pids_for_marker(marker):
    """Return all PIDs matching `marker` plus their descendant child PIDs (POSIX)."""
    try:
        out = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,command="],
            capture_output=True,
            text=True,
            timeout=2,
        ).stdout or ""
    except Exception:
        return []

    children = {}
    roots = []
    self_pid = os.getpid()
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        if pid == self_pid:
            continue
        children.setdefault(ppid, []).append(pid)
        if marker in parts[2]:
            roots.append(pid)

    seen = set()
    stack = list(roots)
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(children.get(cur, []))
    return sorted(seen)


def set_windows_taskbar_visible(visible):
    """Hide or restore Windows primary and secondary taskbars during fullscreen kiosk playback."""
    if not IS_WINDOWS:
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        cmd = 5 if visible else 0  # SW_SHOW=5, SW_HIDE=0
        for cls_name in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            hwnd = 0
            while True:
                hwnd = user32.FindWindowExW(0, hwnd, cls_name, None)
                if not hwnd:
                    break
                user32.ShowWindow(hwnd, cmd)
    except Exception:
        pass


_taskbar_restore_registered = False


def kill_kiosk(profile_dir):
    """Terminate only the dedicated kiosk Brave instance (and its helpers), never the user's normal browser."""
    if IS_WINDOWS:
        marker = os.path.basename(profile_dir.rstrip("\\/")).replace("'", "''")
        _ps(
            "Get-CimInstance Win32_Process -Filter \"Name='brave.exe'\" | "
            f"Where-Object {{ $_.CommandLine -like '*{marker}*' }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        set_windows_taskbar_visible(True)
        time.sleep(0.3)
    else:
        pids = _collect_pids_for_marker(profile_dir)
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        _run(["pkill", "-9", "-f", profile_dir])

        # Wait for all Brave / Widevine CDM / audio helper processes to fully exit
        # so no audio lingers and SingletonLock is never contested by a dying process.
        deadline = time.time() + 1.5
        while time.time() < deadline:
            remaining = _collect_pids_for_marker(profile_dir)
            if not remaining:
                break
            for pid in remaining:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            time.sleep(0.05)

    # Remove stale Chromium singleton locks left behind by `pkill -9` or background browser updates
    for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        lock_path = os.path.join(profile_dir, lock_name)
        try:
            if os.path.lexists(lock_path):
                os.unlink(lock_path)
        except OSError:
            pass


# --- Audio & Display TV-Swap Detection ---------------------------------------

_MAC_FRAMEWORKS = None


def _get_mac_frameworks():
    global _MAC_FRAMEWORKS
    if _MAC_FRAMEWORKS is not None:
        return _MAC_FRAMEWORKS
    if not IS_MAC:
        _MAC_FRAMEWORKS = False
        return False
    try:
        import ctypes
        import struct

        ca = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")

        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]

        cg.CGGetOnlineDisplayList.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        cg.CGGetOnlineDisplayList.restype = ctypes.c_int32
        cg.CGDisplayIsBuiltin.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIsBuiltin.restype = ctypes.c_uint32
        cg.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIsAsleep.restype = ctypes.c_uint32
        cg.CGDisplayIsActive.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIsActive.restype = ctypes.c_uint32

        class AudioObjectPropertyAddress(ctypes.Structure):
            _fields_ = [
                ("mSelector", ctypes.c_uint32),
                ("mScope", ctypes.c_uint32),
                ("mElement", ctypes.c_uint32),
            ]

        def fourcc(s):
            return struct.unpack(">I", s.encode("ascii"))[0]

        _MAC_FRAMEWORKS = (ctypes, struct, ca, cf, cg, AudioObjectPropertyAddress, fourcc)
    except Exception:
        _MAC_FRAMEWORKS = False
    return _MAC_FRAMEWORKS


def _get_windows_audio_output_info():
    """Inspect default Windows audio output via winmm WAVEOUTCAPSW (zero-subprocess)."""
    try:
        import ctypes

        class WAVEOUTCAPSW(ctypes.Structure):
            _fields_ = [
                ("wMid", ctypes.c_uint16),
                ("wPid", ctypes.c_uint16),
                ("vDriverVersion", ctypes.c_uint32),
                ("szPname", ctypes.c_wchar * 32),
                ("dwFormats", ctypes.c_uint32),
                ("wChannels", ctypes.c_uint16),
                ("wReserved1", ctypes.c_uint16),
                ("dwSupport", ctypes.c_uint32),
            ]

        winmm = ctypes.windll.winmm
        num_devs = int(winmm.waveOutGetNumDevs())
        if num_devs <= 0:
            return {"supported": False}

        caps = WAVEOUTCAPSW()
        # WAVE_MAPPER (0xFFFFFFFF) resolves the current default output device
        if winmm.waveOutGetDevCapsW(ctypes.c_uint32(0xFFFFFFFF), ctypes.byref(caps), ctypes.sizeof(caps)) != 0:
            if winmm.waveOutGetDevCapsW(0, ctypes.byref(caps), ctypes.sizeof(caps)) != 0:
                return {"supported": False}

        name = (caps.szPname or "").strip()
        low = name.lower()
        is_hdmi = any(k in low for k in ("hdmi", "display", "nvidia", "amd high", "tv"))
        is_headphones = any(k in low for k in ("headphone", "headset", "earphone", "bluetooth", "airpods"))
        is_builtin_speaker = (not is_hdmi and not is_headphones and any(k in low for k in ("speaker", "realtek", "internal", "audio")))

        has_external = is_hdmi
        if not has_external and num_devs > 1:
            for idx in range(min(num_devs, 8)):
                c2 = WAVEOUTCAPSW()
                if winmm.waveOutGetDevCapsW(idx, ctypes.byref(c2), ctypes.sizeof(c2)) == 0:
                    n2 = (c2.szPname or "").lower()
                    if any(k in n2 for k in ("hdmi", "display", "tv")):
                        has_external = True
                        break

        return {
            "supported": True,
            "name": name,
            "transport": "hdmi" if is_hdmi else "bltn",
            "isBuiltinSpeaker": is_builtin_speaker,
            "hasExternalAudio": has_external,
        }
    except Exception:
        return {"supported": False}


def _get_linux_audio_output_info():
    """Inspect default Linux audio sink via pactl (PulseAudio / PipeWire) or wpctl (WirePlumber)."""
    ensure_display_env()
    pactl = shutil.which("pactl")
    if pactl:
        try:
            sink = (_run([pactl, "get-default-sink"], capture_output=True, text=True, timeout=2).stdout or "").strip()
            if not sink:
                return {"supported": False}
            sinks_out = (_run([pactl, "list", "sinks"], capture_output=True, text=True, timeout=2).stdout or "")
            block = ""
            for chunk in sinks_out.split("Sink #"):
                if f"Name: {sink}" in chunk:
                    block = chunk
                    break
            combined = (sink + "\n" + block).lower()
            is_hdmi = any(k in combined for k in ("hdmi", "displayport", "iec958"))
            is_headphones = any(k in combined for k in ("headphone", "headset", "bluez", "bluetooth"))
            is_builtin_speaker = (not is_hdmi and not is_headphones and any(k in combined for k in ("speaker", "analog-output", "built-in", "internal")))
            has_external = ("hdmi" in sinks_out.lower()) or ("displayport" in sinks_out.lower())
            return {
                "supported": True,
                "name": sink,
                "transport": "hdmi" if is_hdmi else "bltn",
                "isBuiltinSpeaker": is_builtin_speaker,
                "hasExternalAudio": has_external,
            }
        except Exception:
            return {"supported": False}

    wpctl = shutil.which("wpctl")
    if wpctl:
        try:
            status = (_run([wpctl, "status"], capture_output=True, text=True, timeout=2).stdout or "")
            in_sinks = False
            default_line = ""
            all_sinks = []
            for raw_line in status.splitlines():
                stripped = raw_line.strip()
                if "Sinks:" in stripped:
                    in_sinks = True
                    continue
                if in_sinks:
                    if not stripped or stripped.endswith(":") or "Sources:" in stripped or "Filters:" in stripped:
                        if all_sinks:
                            break
                        continue
                    all_sinks.append(stripped)
                    if "*" in stripped:
                        default_line = stripped
            if not default_line:
                return {"supported": False}
            combined = default_line.lower()
            all_text = "\n".join(all_sinks).lower()
            is_hdmi = any(k in combined for k in ("hdmi", "displayport", "iec958"))
            is_headphones = any(k in combined for k in ("headphone", "headset", "bluez", "bluetooth"))
            is_builtin_speaker = (not is_hdmi and not is_headphones and any(k in combined for k in ("speaker", "analog", "built-in", "internal", "bcm2835")))
            has_external = ("hdmi" in all_text) or ("displayport" in all_text)
            return {
                "supported": True,
                "name": default_line,
                "transport": "hdmi" if is_hdmi else "bltn",
                "isBuiltinSpeaker": is_builtin_speaker,
                "hasExternalAudio": has_external,
            }
        except Exception:
            return {"supported": False}
    return {"supported": False}


def get_audio_output_info():
    """
    Inspect the OS default audio output device (macOS CoreAudio, Windows winmm, Linux pactl).
    Detects when audio falls back to built-in laptop speakers after TV HDMI disconnects.
    """
    if IS_WINDOWS:
        return _get_windows_audio_output_info()
    if IS_LINUX:
        return _get_linux_audio_output_info()

    fw = _get_mac_frameworks()
    if not fw:
        return {"supported": False}

    ctypes, struct, ca, cf, _, Addr, fourcc = fw
    try:
        kSystem = 1
        kGlobal = fourcc("glob")
        kOutput = fourcc("outp")
        kMain = 0

        dev_id = ctypes.c_uint32(0)
        sz = ctypes.c_uint32(ctypes.sizeof(dev_id))
        err = ca.AudioObjectGetPropertyData(
            kSystem, ctypes.byref(Addr(fourcc("dOut"), kGlobal, kMain)), 0, None, ctypes.byref(sz), ctypes.byref(dev_id)
        )
        if err != 0 or dev_id.value == 0:
            return {"supported": False}

        def _fourcc_prop(obj_id, sel, scope):
            val = ctypes.c_uint32(0)
            s = ctypes.c_uint32(ctypes.sizeof(val))
            e = ca.AudioObjectGetPropertyData(obj_id, ctypes.byref(Addr(fourcc(sel), scope, kMain)), 0, None, ctypes.byref(s), ctypes.byref(val))
            if e != 0:
                return ""
            return struct.pack(">I", val.value).decode("ascii", errors="replace")

        transport = _fourcc_prop(dev_id.value, "tran", kGlobal)
        data_source = _fourcc_prop(dev_id.value, "ssrc", kOutput)

        name = ""
        name_ref = ctypes.c_void_p()
        sz_name = ctypes.c_uint32(ctypes.sizeof(name_ref))
        if ca.AudioObjectGetPropertyData(
            dev_id.value, ctypes.byref(Addr(fourcc("lnam"), kGlobal, kMain)), 0, None, ctypes.byref(sz_name), ctypes.byref(name_ref)
        ) == 0 and name_ref.value:
            buf = ctypes.create_string_buffer(256)
            if cf.CFStringGetCString(name_ref, buf, 256, 0x08000100):
                name = buf.value.decode("utf-8", errors="replace")
            cf.CFRelease(name_ref)

        # Check whether any non-builtin audio output device (e.g. HDMI/DisplayPort/Bluetooth/USB) is present
        has_external_audio = False
        sz_devs = ctypes.c_uint32(0)
        addr_devs = Addr(fourcc("dev#"), kGlobal, kMain)
        if ca.AudioObjectGetPropertyDataSize(kSystem, ctypes.byref(addr_devs), 0, None, ctypes.byref(sz_devs)) == 0 and sz_devs.value >= 4:
            n = sz_devs.value // 4
            devs = (ctypes.c_uint32 * n)()
            if ca.AudioObjectGetPropertyData(kSystem, ctypes.byref(addr_devs), 0, None, ctypes.byref(sz_devs), devs) == 0:
                for d in devs:
                    sz_stm = ctypes.c_uint32(0)
                    ca.AudioObjectGetPropertyDataSize(d, ctypes.byref(Addr(fourcc("stm#"), kOutput, kMain)), 0, None, ctypes.byref(sz_stm))
                    if sz_stm.value // 4 > 0:
                        tr = _fourcc_prop(d, "tran", kGlobal)
                        if tr and tr != "bltn":
                            has_external_audio = True
                            break

        # Built-in speakers: transport == 'bltn' and dataSource != 'hdpn' (headphones)
        is_builtin_speaker = (transport == "bltn" and data_source != "hdpn")
        return {
            "supported": True,
            "deviceId": int(dev_id.value),
            "name": name,
            "transport": transport,
            "dataSource": data_source,
            "isBuiltinSpeaker": is_builtin_speaker,
            "hasExternalAudio": has_external_audio,
        }
    except Exception:
        return {"supported": False}


def get_display_state():
    """Inspect online external displays across macOS, Windows, and Linux to detect TV disconnect or sleep."""
    if IS_WINDOWS:
        try:
            import ctypes
            monitors = int(ctypes.windll.user32.GetSystemMetrics(80))  # SM_CMONITORS
            ext_count = max(0, monitors - 1) if monitors > 1 else 0
            return {
                "supported": True,
                "externalCount": ext_count,
                "externalAwake": ext_count > 0,
            }
        except Exception:
            return {"supported": False}

    if IS_LINUX:
        try:
            import glob
            ext_count = 0
            for status_path in glob.glob("/sys/class/drm/card*-*/status"):
                conn = os.path.basename(os.path.dirname(status_path)).upper()
                if "HDMI" in conn or "-DP-" in conn:
                    try:
                        with open(status_path, "r", encoding="utf-8") as f:
                            if f.read().strip().lower() == "connected":
                                ext_count += 1
                    except OSError:
                        pass
            return {
                "supported": True,
                "externalCount": ext_count,
                "externalAwake": ext_count > 0,
            }
        except Exception:
            return {"supported": False}

    fw = _get_mac_frameworks()
    if not fw:
        return {"supported": False}

    ctypes, _, _, _, cg, _, _ = fw
    try:
        displays = (ctypes.c_uint32 * 16)()
        count = ctypes.c_uint32(0)
        if cg.CGGetOnlineDisplayList(16, displays, ctypes.byref(count)) != 0:
            return {"supported": False}
        ext_ids = []
        ext_awake = False
        for i in range(count.value):
            d = displays[i]
            if cg.CGDisplayIsBuiltin(d) == 0:
                ext_ids.append(int(d))
                if cg.CGDisplayIsAsleep(d) == 0 and cg.CGDisplayIsActive(d) != 0:
                    ext_awake = True
        return {
            "supported": True,
            "externalCount": len(ext_ids),
            "externalAwake": ext_awake,
            "externalIds": ext_ids,
        }
    except Exception:
        return {"supported": False}


def is_spotify_running():
    """Return True if a librespot daemon process is currently running."""
    if IS_WINDOWS:
        return False
    try:
        res = subprocess.run(["pgrep", "-x", "librespot"], capture_output=True, timeout=1.5)
        return res.returncode == 0
    except Exception:
        return False


def stop_spotify_if_active():
    """
    If managed librespot (Spotify Connect) is running, restart it cleanly so any active
    playback session disconnects immediately without permanently killing the background daemon.
    """
    if IS_MAC:
        if not is_spotify_running():
            return False
        for label in ("com.bravecast.librespot", "com.glen.librespot"):
            chk = _run(["launchctl", "list", label], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if chk.returncode == 0:
                _run(["pkill", "-TERM", "-x", "librespot"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
    elif IS_LINUX:
        if not is_spotify_running():
            return False
        for svc in (["systemctl", "--user", "restart", "raspotify"], ["systemctl", "--user", "restart", "librespot"]):
            res = _run(svc, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if res.returncode == 0:
                return True
    return False


def park_cursor():
    """
    Move the OS mouse pointer to the bottom-right edge of the screen so it never sits
    in the middle of a video on the TV (complementing CSS `cursor: none` inside the kiosk).
    Disable with BRAVECAST_PARK_CURSOR=0.
    """
    if os.environ.get("BRAVECAST_PARK_CURSOR") == "0":
        return
    try:
        if IS_MAC:
            import ctypes

            class _CGPoint(ctypes.Structure):
                _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

            cg = ctypes.cdll.LoadLibrary(
                "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
            )
            cg.CGMainDisplayID.argtypes = []
            cg.CGMainDisplayID.restype = ctypes.c_uint32
            cg.CGDisplayPixelsWide.argtypes = [ctypes.c_uint32]
            cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
            cg.CGDisplayPixelsHigh.argtypes = [ctypes.c_uint32]
            cg.CGDisplayPixelsHigh.restype = ctypes.c_size_t
            cg.CGWarpMouseCursorPosition.argtypes = [_CGPoint]
            cg.CGWarpMouseCursorPosition.restype = ctypes.c_int32
            cg.CGAssociateMouseAndMouseCursorPosition.argtypes = [ctypes.c_int32]
            cg.CGAssociateMouseAndMouseCursorPosition.restype = ctypes.c_int32

            main_id = cg.CGMainDisplayID()
            w = int(cg.CGDisplayPixelsWide(main_id) or 1920)
            h = int(cg.CGDisplayPixelsHigh(main_id) or 1080)
            cg.CGWarpMouseCursorPosition(_CGPoint(float(max(0, w - 2)), float(max(0, h - 2))))
            cg.CGAssociateMouseAndMouseCursorPosition(1)
        elif IS_WINDOWS:
            import ctypes

            user32 = ctypes.windll.user32
            w = int(user32.GetSystemMetrics(0) or 1920)
            # Park along the right edge well above the bottom-right Show Desktop / taskbar hotspot
            user32.SetCursorPos(max(0, w - 2), 100)
        elif IS_LINUX:
            ensure_display_env()
            if os.environ.get("DISPLAY") and shutil.which("xdotool"):
                _run(["xdotool", "mousemove", "99999", "99999"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _activate_windows_kiosk(profile_dir, kiosk=True, wait_secs=4.0):
    """Wait briefly for Brave-Kiosk's window on Windows, raise it (topmost in kiosk mode), and hide taskbars."""
    import ctypes
    import ctypes.wintypes as wt

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    marker = os.path.basename((profile_dir or kiosk_profile_dir()).rstrip("\\/")).replace("'", "''")
    deadline = time.time() + wait_secs

    def _find_brave_pids():
        res = _ps(
            "Get-CimInstance Win32_Process -Filter \"Name='brave.exe'\" | "
            f"Where-Object {{ $_.CommandLine -like '*{marker}*' -and $_.CommandLine -notlike '*--type=*' }} | "
            "ForEach-Object { $_.ProcessId }"
        )
        pids = set()
        for line in ((res.stdout if res else "") or "").splitlines():
            line = line.strip()
            if line.isdigit():
                pids.add(int(line))
        return pids

    pids = set()
    target_hwnd = 0
    cmp_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    while time.time() < deadline:
        if not pids:
            pids = _find_brave_pids()
        if pids:
            found = []

            def _enum_cb(hwnd, _):
                if user32.IsWindowVisible(hwnd):
                    pid = wt.DWORD(0)
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value in pids and user32.GetWindowTextLengthW(hwnd) > 0:
                        found.append(hwnd)
                        return False
                return True

            user32.EnumWindows(cmp_type(_enum_cb), 0)
            if found:
                target_hwnd = found[0]
                break
        time.sleep(0.25)

    if kiosk and os.environ.get("BRAVECAST_HIDE_TASKBAR", "1") != "0":
        set_windows_taskbar_visible(False)

    if target_hwnd:
        fg_hwnd = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        cur_tid = kernel32.GetCurrentThreadId()
        attached = bool(fg_tid and fg_tid != cur_tid and user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE if minimized
            user32.BringWindowToTop(target_hwnd)
            if kiosk:
                # HWND_TOPMOST (-1), SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW (0x0043)
                user32.SetWindowPos(target_hwnd, -1, 0, 0, 0, 0, 0x0043)
            user32.SetForegroundWindow(target_hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)


def activate_kiosk(profile_dir=None, kiosk=True):
    """Bring the kiosk window to the front, hide the Windows taskbar in kiosk mode, and park the cursor."""
    global _taskbar_restore_registered
    park_cursor()
    if IS_MAC:
        _run(["osascript", "-e", 'tell application "Brave Browser" to activate'])
    elif IS_WINDOWS:
        if kiosk and os.environ.get("BRAVECAST_HIDE_TASKBAR", "1") != "0":
            if not _taskbar_restore_registered:
                import atexit
                atexit.register(lambda: set_windows_taskbar_visible(True))
                _taskbar_restore_registered = True
        try:
            _activate_windows_kiosk(profile_dir, kiosk=kiosk)
        except Exception:
            pass
    elif IS_LINUX:
        ensure_display_env()
        # Wayland compositors give a fresh fullscreen window focus on their own; X11 may need a nudge
        if os.environ.get("DISPLAY") and shutil.which("xdotool"):
            _run(["xdotool", "search", "--onlyvisible", "--class", "brave", "windowactivate"],
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# --- Autostart (Launch on Reboot / Login) ------------------------------------

def _mac_launch_agent_path(plist_path=None):
    if plist_path:
        return plist_path
    launch_agents = os.path.expanduser("~/Library/LaunchAgents")
    for name in ("com.bravecast.receiver.plist", "com.glen.bravecast.plist"):
        candidate = os.path.join(launch_agents, name)
        if os.path.exists(candidate):
            return candidate
    return None


def get_autostart_enabled(plist_path=None):
    """Return dict describing whether BraveCast is configured to start automatically on reboot/login."""
    if IS_MAC:
        import plistlib
        p = _mac_launch_agent_path(plist_path)
        if not p or not os.path.exists(p):
            return {"supported": True, "enabled": False, "platform": "macos", "configured": False}
        try:
            with open(p, "rb") as f:
                data = plistlib.load(f)
            return {
                "supported": True,
                "enabled": bool(data.get("RunAtLoad", False)),
                "platform": "macos",
                "configured": True,
                "label": data.get("Label", "com.bravecast.receiver"),
            }
        except Exception as e:
            return {"supported": True, "enabled": False, "platform": "macos", "configured": True, "error": str(e)}

    if IS_WINDOWS:
        res = _ps(
            "$t = Get-ScheduledTask -TaskName 'BraveCast' -ErrorAction SilentlyContinue; "
            "if (-not $t) { 'MISSING' } elseif ($t.Settings.Enabled) { 'ENABLED' } else { 'DISABLED' }"
        )
        out = ((res.stdout if res else "") or "").strip().upper()
        if "MISSING" in out or not out:
            return {"supported": True, "enabled": False, "platform": "windows", "configured": False}
        return {"supported": True, "enabled": "ENABLED" in out, "platform": "windows", "configured": True}

    if IS_LINUX:
        if not shutil.which("systemctl"):
            return {"supported": False, "enabled": False, "platform": "linux", "configured": False}
        res = _run(["systemctl", "--user", "is-enabled", "bravecast.service"], capture_output=True, text=True)
        out = ((res.stdout if res else "") or "").strip().lower()
        return {
            "supported": True,
            "enabled": out == "enabled",
            "platform": "linux",
            "configured": out in ("enabled", "disabled", "static", "indirect"),
        }

    return {"supported": False, "enabled": False, "platform": sys.platform, "configured": False}


def set_autostart_enabled(enabled, plist_path=None):
    """Enable or disable automatic startup on reboot/login without stopping the current session."""
    enabled = bool(enabled)
    if IS_MAC:
        import plistlib
        p = _mac_launch_agent_path(plist_path)
        if not p or not os.path.exists(p):
            return {"ok": False, "error": "LaunchAgent plist not found. Re-run macos/install.sh first.", "enabled": False}
        try:
            with open(p, "rb") as f:
                data = plistlib.load(f)
            data["RunAtLoad"] = enabled
            tmp = p + ".bc.tmp"
            with open(tmp, "wb") as f:
                plistlib.dump(data, f)
            os.replace(tmp, p)
            if not plist_path:
                label = data.get("Label", "com.bravecast.receiver")
                domain = f"gui/{os.getuid()}/{label}"
                _run(["launchctl", "enable" if enabled else "disable", domain])
            return {"ok": True, "enabled": enabled, "platform": "macos"}
        except Exception as e:
            return {"ok": False, "error": str(e), "enabled": not enabled}

    if IS_WINDOWS:
        cmd = "Enable-ScheduledTask" if enabled else "Disable-ScheduledTask"
        res = _ps(f"{cmd} -TaskName 'BraveCast' -ErrorAction Stop | Out-Null; 'OK'")
        if res and res.returncode == 0:
            return {"ok": True, "enabled": enabled, "platform": "windows"}
        err = ((res.stderr if res else "") or "").strip() or "Could not update BraveCast Scheduled Task"
        return {"ok": False, "error": err, "enabled": not enabled}

    if IS_LINUX:
        if not shutil.which("systemctl"):
            return {"ok": False, "error": "systemctl not found", "enabled": False}
        action = "enable" if enabled else "disable"
        res = _run(["systemctl", "--user", action, "bravecast.service"], capture_output=True, text=True)
        if res and res.returncode == 0:
            return {"ok": True, "enabled": enabled, "platform": "linux"}
        err = ((res.stderr if res else "") or "").strip() or f"systemctl {action} failed"
        return {"ok": False, "error": err, "enabled": not enabled}

    return {"ok": False, "error": "Unsupported platform", "enabled": False}
