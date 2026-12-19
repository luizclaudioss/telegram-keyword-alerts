#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LABEL="com.local.telegram-keyword-alerts-sync"
LAUNCH_AGENTS_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$LAUNCH_AGENTS_DIR/$LABEL.plist"
SYNC_SCRIPT="$PROJECT_DIR/scripts/sync_to_nas.sh"
LOG_DIR="$PROJECT_DIR/logs"

if [[ ! -x "$SYNC_SCRIPT" ]]; then
  echo "Erro: script não encontrado ou não executável em $SYNC_SCRIPT"
  exit 1
fi

mkdir -p "$LOG_DIR" "$LAUNCH_AGENTS_DIR"

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$SYNC_SCRIPT</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$PROJECT_DIR</string>
  <key>WatchPaths</key>
  <array>
    <string>$PROJECT_DIR</string>
    <string>$PROJECT_DIR/config.json</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>2</integer>
  <key>StandardOutPath</key>
  <string>$LOG_DIR/nas-sync.out.log</string>
  <key>StandardErrorPath</key>
  <string>$LOG_DIR/nas-sync.err.log</string>
</dict>
</plist>
EOF

GUI_DOMAIN="gui/$(id -u)"
if launchctl print "$GUI_DOMAIN/$LABEL" >/dev/null 2>&1; then
  launchctl bootout "$GUI_DOMAIN/$LABEL" 2>/dev/null || true
  for _ in $(seq 1 30); do
    if ! launchctl print "$GUI_DOMAIN/$LABEL" >/dev/null 2>&1; then
      break
    fi
    sleep 0.2
  done
  sleep 0.3
fi

if ! launchctl bootstrap "$GUI_DOMAIN" "$PLIST_PATH"; then
  sleep 1
  launchctl bootstrap "$GUI_DOMAIN" "$PLIST_PATH"
fi

echo "Sincronização automática instalada com sucesso: $LABEL"
echo "Plist: $PLIST_PATH"
echo "Log:   $LOG_DIR/nas-sync.log"
