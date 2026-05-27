# embedmetal

구식 (디지털 회로식) 금속검출기를 라즈베리파이 + 광전 센서 + 사이렌 분기 릴레이로
네트워크화 — SmartHACCP HACCP 지원시스템 REST API 실시간 송신.

## 빠른 설치 (Pi 에서, 인터넷 필수)

```bash
curl -fsSL https://raw.githubusercontent.com/thesleff2000/embedmetal/main/install.sh | sudo bash
```

설치 후:
- 코드 위치: `~/Desktop/embedmetal/`
- 자동 시작: `systemctl enable embedmetal` (부팅 시 자동)
- Web UI: `http://<Pi_IP>:8080`

## 사용

1. 브라우저로 `http://<Pi_IP>:8080` 접속
2. **[통신]** 페이지 → SHAI 인증 (lcpmt_no, apiky_nm) 입력 + 송신 활성
3. **[시편검사]** 페이지 → mode 전환 가능 (운영 ↔ TEST 5종)
4. SmartHACCP 사이트에서 해당 검출기 **공정 시작** 수동 실행

## 하드웨어

| 부품 | 모델 | 연결 |
|---|---|---|
| 광전 센서 | Autonics BEN5M-MDT (retroreflective) | 24 VDC → CP-IO13-4C 단자 6 (GPIO 6) |
| 금속검출기 사이렌 | 기존 검출기 회로 → Omron MY2N 릴레이 (AC 220V 격리) | dry contact → CP-IO13-4C 단자 7 (GPIO 7) |
| 컨트롤러 | Comfile CPi-C070WR4C (Raspberry Pi CM4) | Pi OS Bullseye/Bookworm |

## 운영 명령

```bash
sudo systemctl status embedmetal     # 상태
sudo systemctl restart embedmetal    # 재시작
sudo systemctl stop embedmetal       # 중지
sudo journalctl -u embedmetal -f     # 실시간 로그
```

## 업데이트

같은 install 명령 재실행:
```bash
curl -fsSL https://raw.githubusercontent.com/thesleff2000/embedmetal/main/install.sh | sudo bash
```
= 코드 갱신 + config/DB 보존.

## 제거

```bash
curl -fsSL https://raw.githubusercontent.com/thesleff2000/embedmetal/main/uninstall.sh | sudo bash
# 또는 ~/Desktop/embedmetal/uninstall.sh
# 전체 삭제 (config/data 포함):
sudo ./uninstall.sh --purge
```

## 라이선스

내부 사용. 추후 명시 예정.
