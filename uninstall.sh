#!/usr/bin/env bash
# embedmetal 제거 (코드 + systemd unit).
# data/ 와 config/ 는 안전상 기본 보존. --purge 옵션 시 함께 삭제.
set -euo pipefail

PURGE=0
[[ "${1:-}" == "--purge" ]] && PURGE=1

TARGET_USER="${SUDO_USER:-${USER:-pi}}"
TARGET_HOME=$(getent passwd "$TARGET_USER" | cut -d: -f6)
TARGET_DIR="$TARGET_HOME/Desktop/embedmetal"
SERVICE_NAME="embedmetal"
SERVICE_FILE="/etc/systemd/system/$SERVICE_NAME.service"

log() { echo -e "\033[1;36m[uninstall]\033[0m $*"; }

[[ $EUID -eq 0 ]] || { echo "sudo 필요"; exit 1; }

log "서비스 중지·비활성..."
systemctl stop "$SERVICE_NAME" 2>/dev/null || true
systemctl disable "$SERVICE_NAME" 2>/dev/null || true
rm -f "$SERVICE_FILE"
systemctl daemon-reload

if [[ $PURGE -eq 1 ]]; then
    log "전체 삭제 (--purge): $TARGET_DIR"
    rm -rf "$TARGET_DIR"
else
    log "코드만 삭제 — data/ + config/ 보존"
    for item in app.py src systemd install.sh uninstall.sh; do
        rm -rf "$TARGET_DIR/$item"
    done
    log "보존됨: $TARGET_DIR/config/  $TARGET_DIR/data/"
fi

log "완료"
