#!/usr/bin/env bash
# OPE-193: Install the AI Pet server as an always-on launchd LaunchAgent.
#
# Copies com.aipet.server.plist into ~/Library/LaunchAgents and loads it, so
# the server starts automatically at login and stays running (auto-restart
# on crash) with models resident in memory.
#
# Run ON THE MAC MINI from the AI Pet folder:
#   bash install_service.sh

set -euo pipefail

PLIST_NAME="com.aipet.server.plist"
SRC="$(cd "$(dirname "$0")" && pwd)/$PLIST_NAME"
DEST_DIR="$HOME/Library/LaunchAgents"
DEST="$DEST_DIR/$PLIST_NAME"

if [ ! -f "$SRC" ]; then
  echo "ERROR: $PLIST_NAME not found next to this script."
  exit 1
fi

mkdir -p "$DEST_DIR"
mkdir -p "$(dirname "$0")/logs"

echo "== Installing $PLIST_NAME to $DEST_DIR =="
cp "$SRC" "$DEST"

# Unload first in case it's already loaded from a previous install (avoids
# a "service already loaded" error on reinstall).
launchctl unload "$DEST" 2>/dev/null || true

echo "== Loading service via launchctl =="
launchctl load "$DEST"

echo "== Done. Checking status =="
sleep 2
launchctl list | grep com.aipet.server || echo "WARNING: service not showing in launchctl list — check logs/server.err.log"

echo ""
echo "The server will now start automatically at login and restart if it crashes."
echo "Logs: logs/server.out.log and logs/server.err.log"
echo "To check it's actually up (models can take ~5-10s to load): curl http://localhost:8765/health"
echo "To uninstall: bash uninstall_service.sh"
echo ""
# OPE-206: launchd restarts the server if the *process* crashes, but does
# nothing if the whole Mac goes to sleep — a sleeping Mac drops off the LAN
# entirely (no mDNS response, no reachable socket), which the Wear OS app
# will now correctly show as "Reconnecting..." and retry through once the
# Mac wakes back up, rather than hanging silently. But for a server that's
# meant to be always-on, avoiding the sleep in the first place is better
# than just recovering gracefully from it:
echo "NOTE: this only restarts the server on a crash — it doesn't stop the Mac"
echo "itself from sleeping, which drops the watch's connection until it wakes."
echo "To keep this Mac mini always reachable: System Settings > Battery >"
echo "Options... > \"Prevent automatic sleeping when the display is off\","
echo "or from the command line: sudo pmset -a disablesleep 1"
