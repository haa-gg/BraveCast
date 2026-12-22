#!/usr/bin/env bash
# Build BraveCast-Installer.zip from HEAD with an App-Translocation-safe macOS bundle payload.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-/tmp/BraveCast-Installer.zip}"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

git -C "$REPO" archive --format=tar --prefix=BraveCast/ --worktree-attributes HEAD | tar -xf - -C "$STAGE"

PAYLOAD="$STAGE/BraveCast/Install BraveCast.app/Contents/Resources/payload"
mkdir -p "$PAYLOAD/macos" "$PAYLOAD/receiver"
cp "$STAGE/BraveCast/macos/install.sh" "$PAYLOAD/macos/install.sh"
cp -R "$STAGE/BraveCast/receiver/"* "$PAYLOAD/receiver/"
chmod +x "$PAYLOAD/macos/install.sh"

rm -f "$OUT"
(cd "$STAGE" && ditto -c -k --sequesterRsrc --keepParent BraveCast "$OUT")
ls -lh "$OUT"
