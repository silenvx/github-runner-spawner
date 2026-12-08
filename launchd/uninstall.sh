#!/bin/bash
# Unloads the LaunchAgent that launchd/install.sh registered and removes its plist.
#
# launchd sends SIGTERM: the dispatcher stops waiting runners and lets running jobs finish,
# for up to the ExitTimeOut in the plist, before launchd kills it.
set -euo pipefail

LABEL="local.github-runner-spawner"
plist="$HOME/Library/LaunchAgents/$LABEL.plist"
domain="gui/$(id -u)"

if launchctl print "$domain/$LABEL" >/dev/null 2>&1; then
    launchctl bootout "$domain/$LABEL"
    echo "Unloaded $LABEL"
fi
rm -f "$plist"
