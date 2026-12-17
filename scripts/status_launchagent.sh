#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LABEL="com.local.telegram-keyword-alerts"
GUI_DOMAIN="gui/$(id -u)"
LOGS_DIR="$PROJECT_DIR/logs"

echo "=== Status launchd ($LABEL) ==="
if ! launchctl print "$GUI_DOMAIN/$LABEL" 2>/dev/null; then
  echo "Serviço não está carregado no launchd."
fi

for log_file in "$LOGS_DIR/service.out.log" "$LOGS_DIR/service.err.log" "$LOGS_DIR/alerts.log"; do
  echo ""
  echo "=== Últimas 20 linhas: $log_file ==="
  if [[ -f "$log_file" ]]; then
    tail -n 20 "$log_file"
  else
    echo "(arquivo ainda não existe)"
  fi
done
