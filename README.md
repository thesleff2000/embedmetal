# embedmetal

## 설치

Pi 에서 (인터넷 필요):

```bash
curl -fsSL https://raw.githubusercontent.com/thesleff2000/embedmetal/main/install.sh | sudo bash
```

= apt 의존성 + 코드 배치 (`~/Desktop/embedmetal/`) + 부팅 시 자동 시작 등록 + 즉시 가동.

## 실행

설치 직후 자동 가동. 브라우저:

```
http://<Pi_IP>:8080
```

## 운영 명령

```bash
sudo systemctl status embedmetal     # 상태
sudo systemctl restart embedmetal    # 재시작
sudo systemctl stop embedmetal       # 중지
sudo journalctl -u embedmetal -f     # 로그
```

## 업데이트

같은 설치 명령 재실행 (config·DB 보존):

```bash
curl -fsSL https://raw.githubusercontent.com/thesleff2000/embedmetal/main/install.sh | sudo bash
```

## 제거

```bash
sudo ~/Desktop/embedmetal/uninstall.sh          # 코드만 (config/data 보존)
sudo ~/Desktop/embedmetal/uninstall.sh --purge  # 전체
```
