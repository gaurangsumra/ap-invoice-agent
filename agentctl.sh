#!/bin/bash
# Run the AP Agent as a background service on this Mac (macOS launchd). No Terminal window needed.
#
#   ./agentctl.sh install     set it up: starts now and at every login, restarts itself if it crashes
#   ./agentctl.sh status      is it running?
#   ./agentctl.sh log         the last lines of its log (Ctrl+C to stop following)
#   ./agentctl.sh restart     after a code change
#   ./agentctl.sh stop        stop until the next start or login
#   ./agentctl.sh start
#   ./agentctl.sh uninstall   remove the service completely
#
# The Mac must be awake. Keys stay in ~/.ap-agent/.env. The log is ~/.ap-agent/agent.log.
set -euo pipefail

LABEL="local.ap-agent"
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="$HOME/.ap-agent/venv/bin/python"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/.ap-agent/agent.log"
DOMAIN="gui/$(id -u)"

write_plist() {
  mkdir -p "$HOME/Library/LaunchAgents"
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string>
    <string>-u</string>
    <string>$HERE/slack_app.py</string>
  </array>
  <key>WorkingDirectory</key><string>$HERE</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF
}

loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

case "${1:-status}" in
  install)
    [ -x "$PY" ] || { echo "Python not found at $PY"; exit 1; }
    loaded && launchctl bootout "$DOMAIN/$LABEL" || true
    write_plist
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "Installed. The AP Agent runs now and at every login. Check: ./agentctl.sh status"
    ;;
  start)
    loaded || launchctl bootstrap "$DOMAIN" "$PLIST"
    launchctl kickstart "$DOMAIN/$LABEL"
    echo "Started."
    ;;
  restart)
    launchctl kickstart -k "$DOMAIN/$LABEL"
    echo "Restarted."
    ;;
  stop)
    loaded && launchctl bootout "$DOMAIN/$LABEL" || true
    echo "Stopped. ./agentctl.sh start runs it again (it also starts at the next login)."
    ;;
  status)
    if loaded; then
      pid=$(launchctl print "$DOMAIN/$LABEL" | awk '/pid =/ {print $3; exit}')
      if [ -n "${pid:-}" ]; then echo "Running (process $pid)."; else echo "Installed but not running. See ./agentctl.sh log"; fi
    else
      echo "Not running."
    fi
    ;;
  log)
    tail -n 40 -f "$LOG"
    ;;
  uninstall)
    loaded && launchctl bootout "$DOMAIN/$LABEL" || true
    rm -f "$PLIST"
    echo "Removed. Nothing runs in the background now."
    ;;
  *)
    sed -n '2,12p' "$0"
    ;;
esac
