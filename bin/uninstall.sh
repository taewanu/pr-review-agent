#!/usr/bin/env bash
# Keep daemon state so a reinstall can resume where it left off.

set -euo pipefail

PLIST_NAME="com.user.pr-review"
PLIST_DST="$HOME/Library/LaunchAgents/${PLIST_NAME}.plist"

if [[ ! -r "$PLIST_DST" ]]; then
  echo "No plist at $PLIST_DST — already uninstalled"
  exit 0
fi

# bootout sends SIGTERM so the loop releases its pidfile through cleanup.
launchctl bootout "gui/$(id -u)/${PLIST_NAME}" 2>/dev/null || true
rm "$PLIST_DST"
echo "Uninstalled $PLIST_DST"
