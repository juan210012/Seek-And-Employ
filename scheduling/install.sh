#!/bin/bash
# Installs (or reinstalls) the daily 7:00 run as a launchd agent for this user (macOS).
# Uninstall: launchctl bootout gui/$(id -u)/com.seekandemploy.daily
set -euo pipefail

PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="$HOME/Library/LaunchAgents/com.seekandemploy.daily.plist"

mkdir -p "$PROJECT/logs" "$HOME/Library/LaunchAgents"
sed "s|__PROJECT__|$PROJECT|g" "$PROJECT/scheduling/com.seekandemploy.daily.plist" > "$TARGET"

launchctl bootout "gui/$(id -u)/com.seekandemploy.daily" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$TARGET"
echo "Installed: runs daily at 7:00. Logs in $PROJECT/logs/"
echo "Run it now with: launchctl kickstart gui/$(id -u)/com.seekandemploy.daily"
