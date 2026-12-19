#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LABEL="com.local.telegram-keyword-alerts"
LAUNCH_AGENTS_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$LAUNCH_AGENTS_DIR/$LABEL.plist"
PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"
MONITOR_SCRIPT="$PROJECT_DIR/monitor.py"
ENV_FILE="$PROJECT_DIR/.env"
SESSION_FILE="$PROJECT_DIR/telegram_alerts.session"
LOGS_DIR="$PROJECT_DIR/logs"

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "Erro: ambiente virtual não encontrado em $PYTHON_BIN"
  exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Erro: arquivo .env não encontrado em $ENV_FILE"
  echo "Copie .env.example para .env e preencha TELEGRAM_API_ID e TELEGRAM_API_HASH."
  exit 1
fi

if [[ ! -f "$SESSION_FILE" ]]; then
  echo "Erro: sessão do Telegram não encontrada em $SESSION_FILE"
  echo "Execute o login interativo antes de ativar o serviço:"
  echo "  cd \"$PROJECT_DIR\" && ./.venv/bin/python monitor.py --login"
  exit 1
fi

WITH_EMAIL=false
if [[ "${1:-}" == "--with-email" ]]; then
  WITH_EMAIL=true
fi

mkdir -p "$LOGS_DIR" "$LAUNCH_AGENTS_DIR"

EXTRA_ARG_XML=""
if [[ "$WITH_EMAIL" == "false" ]]; then
  EXTRA_ARG_XML="    <string>--no-email</string>"
fi

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON_BIN</string>
    <string>-u</string>
    <string>$MONITOR_SCRIPT</string>
$EXTRA_ARG_XML
  </array>
  <key>WorkingDirectory</key>
  <string>$PROJECT_DIR</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>30</integer>
  <key>LimitLoadToSessionType</key>
  <string>Aqua</string>
  <key>StandardOutPath</key>
  <string>$LOGS_DIR/service.out.log</string>
  <key>StandardErrorPath</key>
  <string>$LOGS_DIR/service.err.log</string>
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
launchctl kickstart -k "$GUI_DOMAIN/$LABEL"

echo "Serviço instalado e iniciado com sucesso: $LABEL"
echo "Plist: $PLIST_PATH"
echo "Logs:"
echo "  - Saída:   $LOGS_DIR/service.out.log"
echo "  - Erros:   $LOGS_DIR/service.err.log"
echo "  - Alertas: $LOGS_DIR/alerts.log"
echo ""
echo "Status atual:"
launchctl print "$GUI_DOMAIN/$LABEL" | head -n 25 || true
