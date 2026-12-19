#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
NAS_DIR="/Volumes/public/Docker/telegram-keyword-alerts"
LOG_DIR="$PROJECT_DIR/logs"
LOG_FILE="$LOG_DIR/nas-sync.log"

mkdir -p "$LOG_DIR"

log_msg() {
  local line
  line="[$(date '+%Y-%m-%d %H:%M:%S')] $1"
  printf '%s\n' "$line" >> "$LOG_FILE"
  printf '%s\n' "$line"
}

if [[ ! -d "$NAS_DIR" ]]; then
  log_msg "NAS não montado em $NAS_DIR; sincronização adiada."
  exit 0
fi

if ! ls "$NAS_DIR" >/dev/null 2>&1; then
  log_msg "Sem permissão do macOS (Volumes de Rede / Acesso Total ao Disco) para acessar $NAS_DIR."
  exit 0
fi

PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="/usr/bin/python3"
fi

sync_file() {
  local file_name="$1"
  local extra_note="${2:-}"
  local src_file="$PROJECT_DIR/$file_name"
  local dst_file="$NAS_DIR/$file_name"

  if [[ ! -f "$src_file" ]]; then
    return 0
  fi

  if [[ -f "$dst_file" ]] && cmp -s "$src_file" "$dst_file"; then
    return 0
  fi

  if ! cat "$src_file" > "$dst_file" 2>/dev/null; then
    log_msg "Sem permissão do macOS para gravar $dst_file (libere /bin/bash em Acesso Total ao Disco)."
    exit 0
  fi

  if [[ -n "$extra_note" ]]; then
    log_msg "Sincronizado: $file_name -> $dst_file ($extra_note)"
  else
    log_msg "Sincronizado: $file_name -> $dst_file"
  fi
}

# Sincroniza config.json somente se for um JSON válido
SRC_CONFIG="$PROJECT_DIR/config.json"
if [[ -f "$SRC_CONFIG" ]]; then
  if "$PYTHON_BIN" -m json.tool "$SRC_CONFIG" >/dev/null 2>&1; then
    sync_file "config.json"
  else
    log_msg "AVISO: config.json contém JSON inválido; cópia para o NAS ignorada até correção."
  fi
fi

# Sincroniza monitor.py e requirements.txt (alterações em monitor.py exigem restart no Portainer)
sync_file "monitor.py" "reinicie o container no Portainer para aplicar"
sync_file "requirements.txt"
