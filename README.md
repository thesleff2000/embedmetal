# embedmetal

## 설치

인터넷에 연결된 Raspberry Pi OS에서 실행합니다.

**GPIO 설비**

```bash
curl -fsSL https://raw.githubusercontent.com/thesleff2000/embedmetal/main/install.sh | sudo bash
```

**Modular Pi + CFDI-16B 설비**

```bash
curl -fsSL https://raw.githubusercontent.com/thesleff2000/embedmetal/main/install.sh | sudo bash -s -- --cfnet
```

설치 전 CFDI-16B를 연결하고 전원을 켭니다. 기본값은 모듈 주소 0, 포토센서 1번, 사이렌 0번입니다. 설치 명령이 재부팅을 안내하면 재부팅 후 같은 명령을 다시 실행합니다.

프로그램은 `~/Desktop/embedmetal/`에 설치되고 부팅 시 자동으로 시작합니다.
통신 창 비밀번호가 등록되지 않은 설비는 설치 중 터미널에서 비밀번호를 지정합니다.
비대화형 설치는 비밀번호가 담긴 파일의 경로를 `EMBEDMETAL_COMM_PASSWORD_FILE`로 전달할 수 있습니다.

## 실행

설치 직후 자동 가동. 브라우저:

```
http://<Pi_IP>:8080
```

## CFDI-16B 입력

통신 화면에서 입력 방식을 선택할 수 있습니다. 기본값과 다른 CFDI 배선은 `config/embedmetal.json`에서 아래 항목을 수정합니다.

```json
{
  "input_backend": "cfnet",
  "cfnet_address": 0,
  "cfnet_photo_channel": 1,
  "cfnet_siren_channel": 0
}
```

모듈 주소와 입력 번호를 실제 배선에 맞춘 후 서비스를 재시작합니다. 짧은 센서 신호의 검출 여부는 현장에서 확인합니다.

신규 설치의 SHAI 송신은 꺼져 있습니다. 사용하려면 웹의 **통신** 화면에서 설비별 인허가번호와 통합 API 키를 설정합니다.

## 운영 명령

```bash
sudo systemctl status embedmetal     # 상태
sudo systemctl restart embedmetal    # 재시작
sudo systemctl stop embedmetal       # 중지
sudo journalctl -u embedmetal -f     # 로그
```

## 업데이트

아래 명령은 기존 입력 방식, 통신 비밀번호와 기록 DB를 보존합니다.
기존 송신 기한이 5초인 설비는 한 번만 10초로 갱신합니다. 그 외 송신 설정은 유지합니다.

```bash
curl -fsSL https://raw.githubusercontent.com/thesleff2000/embedmetal/main/install.sh | sudo bash
```

## 제거

```bash
sudo bash ~/Desktop/embedmetal/uninstall.sh          # 코드만 (config/data 보존)
sudo bash ~/Desktop/embedmetal/uninstall.sh --purge  # 전체
```
