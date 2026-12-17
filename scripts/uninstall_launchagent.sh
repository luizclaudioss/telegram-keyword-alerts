#!/usr/bin/env bash
set -euo pipefail

LABEL="com.local.telegram-keyword-alerts"
PLIST_PATH="$HOME/Library/LaunchAgents/$LABEL.plist"
GUI_DOMAIN="gui/$(id -u)"

launchctl bootout "$GUI_DOMAIN/$LABEL" 2>/dev/null || true

if [[ -f "$PLIST_PATH" ]]; then
  rm -f "$PLIST_PATH"
  echo "Serviço removido: $PLIST_PATH"
else
  echo "Serviço não estava instalado ($PLIST_PATH não existe)."
fi
