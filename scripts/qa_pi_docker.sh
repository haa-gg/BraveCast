#!/usr/bin/env bash
# BraveCast - ARM64 Debian Bookworm (Raspberry Pi OS 64-bit equivalent) E2E QA runner.
# Runs `linux/install.sh --autologin` inside a fresh linux/arm64 debian:bookworm container,
# boots receiver/server.py against Xvfb :0 (testing lazy DISPLAY discovery, real ARM64 Brave
# install, DIAL XML/SSDP, POST /apps/YouTube kiosk launch, CDP :9223, and CEC spy calls).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="${BRAVECAST_PI_QA_IMAGE:-debian:bookworm}"
NO_BRAVE="${BRAVECAST_PI_QA_NO_BRAVE:-0}"

command -v docker >/dev/null 2>&1 || { echo "docker is required."; exit 1; }

echo "==> Starting ARM64 Pi QA in $IMAGE (NO_BRAVE=$NO_BRAVE)"

docker run --rm -i --platform linux/arm64 \
  --security-opt seccomp=unconfined \
  -v "$REPO:/src:ro" \
  -e "NO_BRAVE=$NO_BRAVE" \
  "$IMAGE" bash -s << 'INNER'
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq sudo ca-certificates xvfb procps >/dev/null

useradd -m -s /bin/bash pi
echo "pi ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/pi
chmod 440 /etc/sudoers.d/pi

cp -a /src /home/pi/BraveCast
chown -R pi:pi /home/pi/BraveCast

# Mock raspi-config & spy wrappers for CEC / loginctl (containers lack real /dev/cec0 & systemd PID 1)
mkdir -p /usr/local/bin
: > /tmp/pi_spy.log
chmod 666 /tmp/pi_spy.log

cat > /usr/local/bin/raspi-config << 'SH'
#!/usr/bin/env bash
echo "raspi-config $*" >> /tmp/pi_spy.log
exit 0
SH
cat > /usr/local/bin/loginctl << 'SH'
#!/usr/bin/env bash
echo "loginctl $*" >> /tmp/pi_spy.log
exit 0
SH
chmod +x /usr/local/bin/raspi-config /usr/local/bin/loginctl

su - pi -c '
set -euo pipefail
cd ~/BraveCast
INSTALL_ARGS="--autologin"
if [ "'"$NO_BRAVE"'" = "1" ]; then
  INSTALL_ARGS="--autologin --no-install-brave"
fi

echo "==> [pi] Running bash linux/install.sh $INSTALL_ARGS"
bash linux/install.sh $INSTALL_ARGS

echo "==> [pi] Checking systemd user unit and wants symlink"
test -f "$HOME/.config/systemd/user/bravecast.service"
test -L "$HOME/.config/systemd/user/default.target.wants/bravecast.service"
grep -q "Environment=PYTHONUNBUFFERED=1" "$HOME/.config/systemd/user/bravecast.service"

echo "==> [pi] Installing CEC spy shims ahead of /usr/bin in PATH"
mkdir -p "$HOME/spybin"
cat > "$HOME/spybin/cec-client" << SH
#!/usr/bin/env bash
cat > /tmp/cec_stdin.tmp
echo "cec-client \$* :: \$(tr "\n" ";" < /tmp/cec_stdin.tmp)" >> /tmp/pi_spy.log
exit 0
SH
cat > "$HOME/spybin/cec-ctl" << SH
#!/usr/bin/env bash
echo "cec-ctl \$*" >> /tmp/pi_spy.log
exit 0
SH
chmod +x "$HOME/spybin/cec-client" "$HOME/spybin/cec-ctl"

export PATH="$HOME/spybin:$PATH"

echo "==> [pi] Starting Xvfb :0"
Xvfb :0 -screen 0 1280x720x24 >/tmp/xvfb.log 2>&1 &
XVFB_PID=$!
trap "kill $XVFB_PID 2>/dev/null || true" EXIT
for _ in $(seq 1 20); do
  [ -S /tmp/.X11-unix/X0 ] && break
  sleep 0.2
done
test -S /tmp/.X11-unix/X0

echo "==> [pi] Launching receiver/server.py WITHOUT DISPLAY set (testing lazy discovery)"
unset DISPLAY WAYLAND_DISPLAY || true
export BRAVECAST_PORT=8099
export BRAVECAST_CDP_PORT=9223
export BRAVECAST_AUTOPLAY=0
export BRAVECAST_AUTO_INSTALL_BROWSER=0
if [ "'"$NO_BRAVE"'" = "1" ]; then
  # Fake headless browser stub when testing without Brave download
  cat > "$HOME/spybin/brave-browser" << SH
#!/usr/bin/env python3
import http.server, json, sys, signal
open("/tmp/browser_cmd.txt", "w").write(json.dumps(sys.argv[1:]))
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Type","application/json"); self.end_headers()
        self.wfile.write(json.dumps([{"type":"page","url":"https://www.youtube.com/tv"}]).encode())
    def log_message(self, *a): pass
signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
http.server.HTTPServer(("127.0.0.1", 9223), H).serve_forever()
SH
  chmod +x "$HOME/spybin/brave-browser"
fi

python3 ~/BraveCast/receiver/server.py >/tmp/bravecast_srv.log 2>&1 &
SRV_PID=$!
trap "kill $SRV_PID $XVFB_PID 2>/dev/null || true" EXIT

python3 - << "PY"
import json, socket, time, urllib.request, urllib.error

base = "http://127.0.0.1:8099"
for _ in range(30):
    try:
        with urllib.request.urlopen(base + "/api/ping", timeout=2) as r:
            if r.status == 200:
                ping = json.loads(r.read())
                print("PING OK:", ping)
                break
    except Exception:
        time.sleep(0.25)
else:
    raise SystemExit("Server failed to respond on /api/ping")

# 1. DIAL Device XML (/dd.xml)
with urllib.request.urlopen(base + "/dd.xml", timeout=3) as r:
    xml = r.read().decode()
    assert r.headers.get("Application-URL"), f"Missing Application-URL header: {dict(r.headers)}"
    assert "<friendlyName>" in xml
    print("DIAL XML (/dd.xml) OK:", r.headers.get("Application-URL"))

# 2. Doctor health endpoint
with urllib.request.urlopen(base + "/api/doctor", timeout=5) as r:
    doc = json.loads(r.read())
    print("DOCTOR:", json.dumps({k: doc.get(k) for k in ("ok", "browser", "server")}))
    assert doc.get("ok") and doc.get("browser", {}).get("ok"), f"Doctor unhealthy: {doc}"

# 3. SSDP M-SEARCH DIAL discovery check
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
sock.settimeout(3.0)
msearch = (
    "M-SEARCH * HTTP/1.1\r\n"
    "HOST: 239.255.255.250:1900\r\n"
    "MAN: \"ssdp:discover\"\r\n"
    "MX: 1\r\n"
    "ST: urn:dial-multiscreen-org:service:dial:1\r\n\r\n"
).encode()
sock.sendto(msearch, ("239.255.255.250", 1900))
ssdp_resp, _ = sock.recvfrom(4096)
ssdp_txt = ssdp_resp.decode(errors="replace")
assert "dd.xml" in ssdp_txt and "urn:dial-multiscreen-org:service:dial:1" in ssdp_txt, ssdp_txt
print("SSDP M-SEARCH OK")

# 3. Cast YouTube video via DIAL POST /apps/YouTube
req = urllib.request.Request(
    base + "/apps/YouTube",
    data=b"v=dQw4w9WgXcQ",
    headers={"Content-Type": "text/plain"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=10) as r:
    assert r.status == 201
    print("CAST POST /apps/YouTube -> 201 Created")

# 4. Wait for browser CDP port 9223 to respond
cdp_ok = False
for _ in range(40):
    try:
        with urllib.request.urlopen("http://127.0.0.1:9223/json", timeout=2) as r:
            tabs = json.loads(r.read())
            if tabs:
                print("CDP :9223 LIVE TARGETS:", [t.get("url") for t in tabs])
                cdp_ok = True
                break
    except Exception:
        time.sleep(0.5)
assert cdp_ok, "Browser failed to expose CDP on 9223!"

# 6. Stop cast cleanly via DIAL DELETE /apps/YouTube/run
req_stop = urllib.request.Request(base + "/apps/YouTube/run", method="DELETE")
with urllib.request.urlopen(req_stop, timeout=5) as r:
    assert r.status in (200, 204)
print("STOP (DELETE /apps/YouTube/run) OK")
PY

echo "==> [pi] Spy log:"
cat /tmp/pi_spy.log
grep -q "raspi-config nonint do_blanking 1" /tmp/pi_spy.log
grep -q "raspi-config nonint do_boot_behaviour B4" /tmp/pi_spy.log
grep -q "cec-client" /tmp/pi_spy.log
grep -q "cec-ctl" /tmp/pi_spy.log
echo "==> ALL ARM64 PI QA CHECKS PASSED!"
'
INNER
