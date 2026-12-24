#!/bin/sh
# Existing shortcut: start the normal incoming service if it was stopped.
set -eu
domain="gui/$(id -u)"
name=ge.stella.voice
if ! launchctl print "$domain/$name" >/dev/null 2>&1; then
    launchctl bootstrap "$domain" "$HOME/Library/LaunchAgents/$name.plist"
fi
launchctl print "$domain/$name" | grep 'state = ' | head -1
tail -n 6 "$HOME/Library/Application Support/StellaVoice/phone.log"
