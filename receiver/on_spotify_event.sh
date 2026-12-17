#!/usr/bin/env bash
# Wake TV/display when Spotify starts playing, and clear status when stopped/paused.
# Waking goes through the receiver's /api/wake so this hook works on macOS and Linux alike.
if [ "$PLAYER_EVENT" = "start" ] || [ "$PLAYER_EVENT" = "play" ] || [ "$PLAYER_EVENT" = "playing" ]; then
    /usr/bin/curl -s -X POST http://localhost:8099/api/wake >/dev/null 2>&1 &
    /usr/bin/curl -s -X POST http://localhost:8099/api/receiver/status \
        -H "Content-Type: application/json" \
        -d "{\"state\": \"playing\", \"stream\": {\"title\": \"Spotify: Playing Music\", \"url\": \"spotify\"}}" >/dev/null 2>&1 || true
elif [ "$PLAYER_EVENT" = "pause" ] || [ "$PLAYER_EVENT" = "paused" ]; then
    /usr/bin/curl -s -X POST http://localhost:8099/api/receiver/status \
        -H "Content-Type: application/json" \
        -d "{\"state\": \"paused\"}" >/dev/null 2>&1 || true
elif [ "$PLAYER_EVENT" = "stop" ] || [ "$PLAYER_EVENT" = "stopped" ]; then
    /usr/bin/curl -s -X POST http://localhost:8099/api/receiver/status \
        -H "Content-Type: application/json" \
        -d "{\"state\": \"idle\", \"stream\": null}" >/dev/null 2>&1 || true
fi
