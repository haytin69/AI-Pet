#!/usr/bin/env bash
# OPE-193: Uninstall the AI Pet server launchd service.
#
# Run ON THE MAC MINI from the AI Pet folder:
#   bash uninstall_service.sh

set -euo pipefail

PLIST_NAME="com.aipet.server.plist"
DEST="$HOME/Library/LaunchAgents/$PLIST_NAME"

if [ -f "$DEST" ]; then
  echo "== Unloading and removing $DEST =="
  launchctl unload "$DEST" 2>/dev/null || true
  rm "$DEST"
  echo "Uninstalled. Run 'python server.py' manually if you still want it running."
else
  echo "No installed service found at $DEST — nothing to do."
fi
