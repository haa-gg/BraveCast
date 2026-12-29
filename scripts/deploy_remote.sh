#!/usr/bin/env bash
# Sync receiver/ to a remote macOS receiver over SSH and reload its LaunchAgents.
# Usage:
#   bash scripts/deploy_remote.sh user@host [remote_dir]
#   BRAVECAST_REMOTE_HOST=user@host bash scripts/deploy_remote.sh
set -euo pipefail

LOCAL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE_HOST="${1:-${BRAVECAST_REMOTE_HOST:-}}"
REMOTE_DIR="${2:-${BRAVECAST_REMOTE_DIR:-Library/Application Support/BraveCast/receiver}}"

if [ -z "$REMOTE_HOST" ]; then
  echo "Usage: bash scripts/deploy_remote.sh user@host [remote_dir]"
  echo "   or: BRAVECAST_REMOTE_HOST=user@host bash scripts/deploy_remote.sh"
  exit 1
fi

echo "Checking SSH connection to $REMOTE_HOST..."
if ! ssh -o ConnectTimeout=3 -o BatchMode=yes "$REMOTE_HOST" "echo 'Connected!'" 2>/dev/null; then
  echo "Remote host $REMOTE_HOST is asleep or unreachable."
  exit 1
fi

echo "Syncing BraveCast receiver to $REMOTE_HOST:$REMOTE_DIR..."
RESOLVED_DIR="$(ssh -o BatchMode=yes "$REMOTE_HOST" "d=\"$REMOTE_DIR\"; d=\"\${d/#\\~/\$HOME}\"; mkdir -p \"\$d\" ~/Library/LaunchAgents && cd \"\$d\" && pwd")"
ESCAPED_DIR="${RESOLVED_DIR// /\\ }"
rsync -avz --exclude='.version' --exclude='__pycache__/' "$LOCAL_DIR/receiver/" "$REMOTE_HOST:$ESCAPED_DIR/"

HEAD_SHA="$(git -C "$LOCAL_DIR" rev-parse HEAD 2>/dev/null || true)"
if [ -n "$HEAD_SHA" ]; then
  SHORT_SHA="${HEAD_SHA:0:7}"
  NOW_TS="$(date +%s)"
  ssh -o BatchMode=yes "$REMOTE_HOST" "printf '{\"sha\": \"%s\", \"shortSha\": \"%s\", \"message\": \"dev-deploy\", \"updatedAt\": %s}' '$HEAD_SHA' '$SHORT_SHA' '$NOW_TS' > \"$RESOLVED_DIR/.version\""
fi

echo "Reloading LaunchAgents on $REMOTE_HOST..."
ssh -o BatchMode=yes "$REMOTE_HOST" '
  for plist in com.bravecast.receiver.plist com.bravecast.librespot.plist com.glen.bravecast.plist com.glen.librespot.plist; do
    if [ -f "$HOME/Library/LaunchAgents/$plist" ]; then
      launchctl unload "$HOME/Library/LaunchAgents/$plist" 2>/dev/null || true
      launchctl load -w "$HOME/Library/LaunchAgents/$plist"
    fi
  done
'

sleep 2
ssh -o BatchMode=yes "$REMOTE_HOST" 'curl -fsS http://localhost:8099/api/ping'
echo
echo "Deployed and verified on $REMOTE_HOST"
