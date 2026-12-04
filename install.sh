#!/usr/bin/env bash
# embedmetal 설치 스크립트 (Pi 측에서 실행).
#
# 사용:
#   curl -fsSL https://raw.githubusercontent.com/thesleff2000/embedmetal/main/install.sh | sudo bash
#
# 동작:
#   1. apt 의존성 설치
#   2. 최신 코드 zip 다운로드 → ~/Desktop/embedmetal/ 배치
#      (기존 설정과 기록 보존, 이전 송신 기한 기본값 갱신)
#   3. config 없으면 디폴트 생성
#   4. systemd unit 등록 + 부팅 시 자동시작 + 즉시 시작
#   5. Pi IP + 접속 URL 출력
#
# 멱등 — 재실행해도 안전 (업데이트 용도로도 사용).
set -euo pipefail

case "$#:${1:-}" in
    0:) CFNET_REQUESTED=false ;;
    1:--cfnet) CFNET_REQUESTED=true ;;
    *) echo "사용법: sudo bash install.sh [--cfnet]" >&2; exit 2 ;;
esac

REPO_USER="thesleff2000"
REPO_NAME="embedmetal"
BRANCH="main"
TARGET_USER="${SUDO_USER:-${USER:-pi}}"
TARGET_HOME=$(getent passwd "$TARGET_USER" | cut -d: -f6)
TARGET_DIR="$TARGET_HOME/Desktop/embedmetal"
CONFIG_FILE="$TARGET_DIR/config/embedmetal.json"
COMM_CREDENTIAL_FILE="$TARGET_DIR/config/comm-password.hash"
DEADLINE_MIGRATION="$TARGET_DIR/config/.deadline-10-migrated"
SERVICE_NAME="embedmetal"
TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT

log() { echo -e "\033[1;36m[install]\033[0m $*"; }
err() { echo -e "\033[1;31m[error]\033[0m $*" >&2; exit 1; }

# 1. 권한 확인
if [[ $EUID -ne 0 ]]; then
    err "sudo 권한 필요. sudo ./install.sh 또는 curl ... | sudo bash"
fi
[[ -n "$TARGET_HOME" && -d "$TARGET_HOME" ]] || err "사용자 홈 못 찾음: $TARGET_USER"
TARGET_GROUP=$(id -gn "$TARGET_USER")

log "대상 사용자: $TARGET_USER (홈: $TARGET_HOME)"
log "설치 위치: $TARGET_DIR"

# 2. apt 의존성
log "apt 의존성 설치..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends \
    python3 python3-gpiozero python3-lgpio python3-smbus python3-httpx \
    sqlite3 curl wget unzip ca-certificates \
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
[[ -f "$SRC_DIR/app.py" && -f "$SRC_DIR/systemd/embedmetal.service" &&
   -f "$SRC_DIR/src/embedmetal/cfnet.py" && -f "$SRC_DIR/config/embedmetal.json.tmpl" ]] ||
    err "설치 파일이 불완전합니다."

INPUT_CONFIG="$SRC_DIR/config/embedmetal.json.tmpl"
[[ ! -f "$CONFIG_FILE" ]] || INPUT_CONFIG="$CONFIG_FILE"
read -r BACKEND ADDRESS < <(python3 -c '
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    data = json.load(f)
print(data.get("input_backend", "gpio"), data.get("cfnet_address", 0))
' "$INPUT_CONFIG") || err "설정을 읽지 못했습니다: $INPUT_CONFIG"
[[ "$CFNET_REQUESTED" == false ]] || BACKEND=cfnet

if [[ "$BACKEND" == cfnet ]]; then
    [[ "$ADDRESS" =~ ^[0-7]$ ]] || err "CFNET 모듈 주소는 0~7이어야 합니다."
    BOOT_CONFIG="/boot/firmware/config.txt"
    OVERLAY="i2c1-pi5,pins_2_3,baudrate=1000000"
    [[ -f "$BOOT_CONFIG" && -f /boot/firmware/overlays/i2c1-pi5.dtbo ]] ||
        err "CFNET 설치에는 Raspberry Pi 5용 Modular Pi 환경이 필요합니다."
    if ! grep -Fxq "dtoverlay=$OVERLAY" "$BOOT_CONFIG"; then
        cp -n "$BOOT_CONFIG" "$BOOT_CONFIG.before-embedmetal"
        printf '\n[pi5]\ndtoverlay=%s\n[all]\n' "$OVERLAY" >> "$BOOT_CONFIG"
    fi
    if [[ ! -c /dev/i2c-1 ]]; then
        modprobe i2c-dev
        if [[ ! -c /dev/i2c-1 ]]; then
            dtoverlay i2c1-pi5 pins_2_3 baudrate=1000000 ||
                err "CFNET 설정을 저장했습니다. 재부팅 후 설치 명령을 다시 실행하세요."
            udevadm settle --timeout=5
        fi
    fi
    [[ -c /dev/i2c-1 ]] ||
        err "CFNET 설정을 저장했습니다. 재부팅 후 설치 명령을 다시 실행하세요."
    if ! python3 - "$ADDRESS" <<'PY'
import sys
from smbus import SMBus

bus = SMBus(1)
try:
    bus.read_i2c_block_data(0x20 + int(sys.argv[1]), 0xff, 2)
except OSError:
    sys.exit(1)
finally:
    bus.close()
PY
    then
        err "CFDI-16B 응답 없음: 전원, 연결, 모듈 주소 $ADDRESS 확인."
    fi
elif [[ "$BACKEND" != gpio ]]; then
    err "지원하지 않는 입력 방식: $BACKEND"
fi

# 설치 파이프의 표준 입력은 스크립트이므로 비밀번호는 터미널에서 직접 받는다.
if [[ ! -f "$COMM_CREDENTIAL_FILE" ]]; then
    if [[ -n "${EMBEDMETAL_COMM_PASSWORD_FILE:-}" ]]; then
        [[ -f "$EMBEDMETAL_COMM_PASSWORD_FILE" && -r "$EMBEDMETAL_COMM_PASSWORD_FILE" ]] ||
            err "통신 비밀번호 파일을 읽을 수 없습니다."
        COMM_PASSWORD=$(<"$EMBEDMETAL_COMM_PASSWORD_FILE")
    else
        if ! { exec 3<>/dev/tty; } 2>/dev/null; then
            err "통신 비밀번호 등록에는 터미널 또는 EMBEDMETAL_COMM_PASSWORD_FILE이 필요합니다."
        fi
        IFS= read -r -s -p "통신 창 비밀번호: " COMM_PASSWORD <&3 ||
            err "통신 비밀번호 입력이 취소되었습니다."
        printf '\n' >&3
        IFS= read -r -s -p "비밀번호 확인: " COMM_PASSWORD_CONFIRM <&3 ||
            err "통신 비밀번호 입력이 취소되었습니다."
        printf '\n' >&3
        exec 3>&-
        [[ "$COMM_PASSWORD" == "$COMM_PASSWORD_CONFIRM" ]] || err "비밀번호가 일치하지 않습니다."
        unset COMM_PASSWORD_CONFIRM
    fi
    [[ -n "$COMM_PASSWORD" ]] || err "통신 비밀번호를 입력해야 합니다."
    (
        umask 077
        printf '%s' "$COMM_PASSWORD" | python3 -c '
import sys

sys.path.insert(0, sys.argv[1])
from embedmetal.web import make_comm_credential

print(make_comm_credential(sys.stdin.buffer.read()))
' "$SRC_DIR/src" > "$TMP_DIR/comm-password.hash"
    )
    unset COMM_PASSWORD
fi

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
if [[ ! -f "$CONFIG_FILE" ]]; then
    install -m 600 "$SRC_DIR/config/embedmetal.json.tmpl" "$CONFIG_FILE"
    log "기본 설정 생성"
else
    log "기존 설정 유지"
fi
if [[ -f "$TMP_DIR/comm-password.hash" ]]; then
    install -m 600 "$TMP_DIR/comm-password.hash" "$COMM_CREDENTIAL_FILE"
fi
chmod 600 "$COMM_CREDENTIAL_FILE"
# data 디렉토리
mkdir -p "$TARGET_DIR/data/logs"

# 소유권
chown -R "$TARGET_USER:$TARGET_GROUP" "$TARGET_DIR"
if [[ "$CFNET_REQUESTED" == true || ! -f "$DEADLINE_MIGRATION" ]]; then
    runuser -u "$TARGET_USER" -- python3 - "$CONFIG_FILE" "$CFNET_REQUESTED" "$DEADLINE_MIGRATION" <<'PY'
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]).parents[1] / "src"))
from embedmetal.config import DEFAULT_MAX_RECORD_AGE_SEC, load, save

os.umask(0o077)
directory = Path(sys.argv[1]).parent
config = load(directory)
migration = Path(sys.argv[3])
changed = False
if sys.argv[2] == "true" and config.input_backend != "cfnet":
    config.input_backend = "cfnet"
    changed = True
# Only the first upgrade can treat 5 seconds as the old default.
if not migration.exists() and config.shai.max_record_age_sec == 5.0:
    config.shai.max_record_age_sec = DEFAULT_MAX_RECORD_AGE_SEC
    changed = True
if changed:
    save(config, directory)
migration.touch(exist_ok=True)
PY
    chmod 600 "$CONFIG_FILE"
fi

# 5. systemd unit
log "systemd unit 등록..."
SERVICE_SRC="$TARGET_DIR/systemd/embedmetal.service"
SERVICE_DST="/etc/systemd/system/$SERVICE_NAME.service"
[[ -f "$SERVICE_SRC" ]] || err "systemd unit 파일 없음: $SERVICE_SRC"
# unit 안의 사용자/경로 = TARGET_USER 로 치환 (pi 외 사용자도 동작)
sed -e "s|^User=pi|User=$TARGET_USER|" \
    -e "s|^Group=pi|Group=$TARGET_GROUP|" \
    -e "s|/home/pi/Desktop/embedmetal|$TARGET_DIR|g" \
    "$SERVICE_SRC" > "$SERVICE_DST"
chmod 644 "$SERVICE_DST"

systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null
systemctl restart "$SERVICE_NAME"

read -r WEB_HOST PORT < <(python3 -c '
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    web = json.load(f).get("web", {})
print(web.get("host") or "0.0.0.0", web.get("port", 8080))
' "$CONFIG_FILE") || err "웹 설정을 읽지 못했습니다."
PROBE_HOST="$WEB_HOST"
[[ "$PROBE_HOST" != 0.0.0.0 ]] || PROBE_HOST=127.0.0.1
for attempt in {1..30}; do
    if systemctl is-active --quiet "$SERVICE_NAME" &&
        curl --noproxy '*' -fsS --max-time 1 "http://$PROBE_HOST:$PORT/api/state" >/dev/null 2>&1; then
        break
    fi
    [[ "$attempt" -lt 30 ]] || err "서비스 시작 실패 — sudo journalctl -u $SERVICE_NAME -n 50"
    sleep 1
done
log "서비스 가동 중"

# 6. 결과 출력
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
