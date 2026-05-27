#!/usr/bin/env bash
# embedmetal 설치 스크립트 (Pi 측에서 실행).
#
# 사용:
#   curl -fsSL https://raw.githubusercontent.com/thesleff2000/embedmetal/main/install.sh | sudo bash
#
# 동작:
#   1. apt 의존성 설치 (python3-gpiozero, python3-httpx, sqlite3, wget, unzip)
#   2. 최신 코드 zip 다운로드 → ~/Desktop/embedmetal/ 배치
#      (기존 있으면 config/data 보존, 코드만 갱신)
#   3. config 없으면 디폴트 생성
#   4. systemd unit 등록 + 부팅 시 자동시작 + 즉시 시작
#   5. Pi IP + 접속 URL 출력
#
# 멱등 — 재실행해도 안전 (업데이트 용도로도 사용).
set -euo pipefail

REPO_USER="thesleff2000"
REPO_NAME="embedmetal"
BRANCH="main"
TARGET_USER="${SUDO_USER:-${USER:-pi}}"
TARGET_HOME=$(getent passwd "$TARGET_USER" | cut -d: -f6)
TARGET_DIR="$TARGET_HOME/Desktop/embedmetal"
SERVICE_NAME="embedmetal"
TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT

log() { echo -e "\033[1;36m[install]\033[0m $*"; }
warn() { echo -e "\033[1;33m[warn]\033[0m $*" >&2; }
err() { echo -e "\033[1;31m[error]\033[0m $*" >&2; exit 1; }

# 1. 권한 확인
if [[ $EUID -ne 0 ]]; then
    err "sudo 권한 필요. sudo ./install.sh 또는 curl ... | sudo bash"
fi
[[ -n "$TARGET_HOME" && -d "$TARGET_HOME" ]] || err "사용자 홈 못 찾음: $TARGET_USER"

log "대상 사용자: $TARGET_USER (홈: $TARGET_HOME)"
log "설치 위치: $TARGET_DIR"

# 2. apt 의존성
log "apt 의존성 설치..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends \
    python3 python3-gpiozero python3-httpx sqlite3 wget unzip ca-certificates \
    >/dev/null
log "apt 의존성 완료"

# 3. 코드 다운로드
log "코드 다운로드 (GitHub: $REPO_USER/$REPO_NAME @ $BRANCH)..."
ZIP_URL="https://github.com/$REPO_USER/$REPO_NAME/archive/refs/heads/$BRANCH.zip"
ZIP_FILE="$TMP_DIR/repo.zip"
if ! wget -q -O "$ZIP_FILE" "$ZIP_URL"; then
    err "다운로드 실패: $ZIP_URL"
fi
unzip -q "$ZIP_FILE" -d "$TMP_DIR"
SRC_DIR="$TMP_DIR/$REPO_NAME-$BRANCH"
[[ -d "$SRC_DIR" ]] || err "압축 풀기 실패: $SRC_DIR 없음"

# 4. 배치 (config/data 보존)
log "코드 배치: $TARGET_DIR"
mkdir -p "$TARGET_DIR"
# 갱신 대상 (config / data 는 건드림 X)
for item in app.py src systemd install.sh uninstall.sh; do
    if [[ -e "$SRC_DIR/$item" ]]; then
        rm -rf "$TARGET_DIR/$item"
        cp -r "$SRC_DIR/$item" "$TARGET_DIR/$item"
    fi
done
# config 템플릿 — 없으면만 복사
mkdir -p "$TARGET_DIR/config"
if [[ ! -f "$TARGET_DIR/config/embedmetal.json" ]]; then
    if [[ -f "$SRC_DIR/config/embedmetal.json.tmpl" ]]; then
        cp "$SRC_DIR/config/embedmetal.json.tmpl" "$TARGET_DIR/config/embedmetal.json"
        log "디폴트 config 생성"
    fi
else
    log "기존 config 보존 (변경 X)"
fi
# data 디렉토리
mkdir -p "$TARGET_DIR/data/logs"

# 소유권
chown -R "$TARGET_USER:$TARGET_USER" "$TARGET_DIR"

# 5. systemd unit
log "systemd unit 등록..."
SERVICE_SRC="$TARGET_DIR/systemd/embedmetal.service"
SERVICE_DST="/etc/systemd/system/$SERVICE_NAME.service"
[[ -f "$SERVICE_SRC" ]] || err "systemd unit 파일 없음: $SERVICE_SRC"
# unit 안의 사용자/경로 = TARGET_USER 로 치환 (pi 외 사용자도 동작)
sed -e "s|^User=pi|User=$TARGET_USER|" \
    -e "s|^Group=pi|Group=$TARGET_USER|" \
    -e "s|/home/pi/Desktop/embedmetal|$TARGET_DIR|g" \
    "$SERVICE_SRC" > "$SERVICE_DST"
chmod 644 "$SERVICE_DST"

systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null
systemctl restart "$SERVICE_NAME"

sleep 2
if systemctl is-active --quiet "$SERVICE_NAME"; then
    log "서비스 가동중 ✓"
else
    warn "서비스 시작 실패 — 로그: sudo journalctl -u $SERVICE_NAME -n 50"
fi

# 6. 결과 출력
PORT=$(grep -oE '"port"[[:space:]]*:[[:space:]]*[0-9]+' "$TARGET_DIR/config/embedmetal.json" | grep -oE '[0-9]+' || echo 8080)
IP=$(hostname -I | awk '{print $1}')
cat <<EOF

================================================================
  embedmetal 설치 완료
================================================================
  설치 경로 : $TARGET_DIR
  서비스    : $SERVICE_NAME (부팅 시 자동 시작)
  접속 URL  : http://$IP:$PORT
================================================================
  명령 모음
    상태 : sudo systemctl status $SERVICE_NAME
    로그 : sudo journalctl -u $SERVICE_NAME -f
    재시작: sudo systemctl restart $SERVICE_NAME
    중지 : sudo systemctl stop $SERVICE_NAME
    설정 : $TARGET_DIR/config/embedmetal.json
================================================================
EOF
