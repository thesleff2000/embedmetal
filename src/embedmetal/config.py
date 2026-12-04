"""config — JSON 설정 로드/저장 + dataclass.

파일: <config_dir>/embedmetal.json
없으면 디폴트 dict 로 새로 생성. Web UI 가 통신 설정 변경 시 save() 호출.

영속화 정책:
    Web UI 변경 = 즉시 save = 재시작 후 동일.
    민감 정보 (apiky_nm) 평문 저장 — 운영 시 파일 권한 600 권장.
    DB 같은 폴더가 아니라 별 디렉토리 권장 (백업 시 분리).
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path


logger = logging.getLogger(__name__)


DEFAULT_FILENAME: str = "embedmetal.json"
DEFAULT_MAX_RECORD_AGE_SEC: float = 10.0


@dataclass
class ShaiConfig:
    enabled: bool = False
    base_url: str = "https://www.haccp.or.kr/haccpapi/rest"
    lcpmt_no: str = ""
    apiky_nm: str = ""
    timeout_sec: float = 5.0
    poll_interval_sec: float = 0.5      # SHAI 5초 윈도 빠듯 = 자주 polling
    batch_size: int = 10
    max_record_age_sec: float = DEFAULT_MAX_RECORD_AGE_SEC  # 측정 후 송신 기한. 0=제한 없음


@dataclass
class WebConfig:
    host: str = "0.0.0.0"
    port: int = 8080
    show_inject: bool = True


@dataclass
class AppConfig:
    infra_id: str = "CD01"
    input_backend: str = "gpio"
    cfnet_address: int = 0
    cfnet_photo_channel: int = 1
    cfnet_siren_channel: int = 0
    photo_pin: int = 6
    siren_pin: int = 7
    pull: str = "down"        # up / down / none (현장 CP-IO13-4C = down)
    active: str = "low"       # low / high (pull=none 일 때만)
    bounce_ms: float = 5.0
    min_duration_ms: float = 10.0
    max_duration_ms: float = 30000.0   # 느린 벨트 = 30초 까지 정상
    # matcher v2 (belt-stop)
    pending_timeout_sec: float = 2.0       # 보류 → NO_DETECT 확정 대기
    post_siren_ignore_sec: float = 5.0     # 사이렌 후 photo 무시 (물품 제거 보호)
    window_sec: float = 0.8                # deprecated (v1 잔재, 미사용)
    max_pending: int = 100
    db_path: str = "data/metal.db"
    log_path: str = "data/logs/embedmetal.log"
    shai: ShaiConfig = field(default_factory=ShaiConfig)
    web: WebConfig = field(default_factory=WebConfig)


def _merge(base: dict, override: dict) -> dict:
    """깊은 병합. override 의 None / 누락 = base 유지."""
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _config_path(config_dir: str | Path) -> Path:
    return Path(config_dir) / DEFAULT_FILENAME


def load(config_dir: str | Path) -> AppConfig:
    """config_dir/embedmetal.json 로드. 없으면 디폴트 + 즉시 save."""
    path = _config_path(config_dir)
    default = asdict(AppConfig())
    if not path.exists():
        logger.info("config 파일 없음 → 디폴트 생성: %s", path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as f:
            json.dump(default, f, ensure_ascii=False, indent=2)
        return AppConfig()

    try:
        with path.open("r", encoding="utf-8") as f:
            raw = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        logger.error("config 로드 실패 (%s) — 디폴트 사용", exc)
        return AppConfig()

    merged = _merge(default, raw)
    return _dict_to_appconfig(merged)


def _dict_to_appconfig(d: dict) -> AppConfig:
    """dict → AppConfig (중첩 dataclass 도 처리)."""
    shai = ShaiConfig(**d.get("shai", {}))
    web = WebConfig(**d.get("web", {}))
    top = {k: v for k, v in d.items() if k not in ("shai", "web")}
    return AppConfig(shai=shai, web=web, **top)


def save(cfg: AppConfig, config_dir: str | Path) -> None:
    """AppConfig → JSON 쓰기. atomic (temp → rename)."""
    path = _config_path(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    data = asdict(cfg)
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp.replace(path)
    logger.info("config 저장: %s", path)


class ConfigManager:
    """thread-safe AppConfig 보유 + 디스크 저장 + 변경 콜백.

    Web UI 가 update_shai() / update_system() 호출 → save() → on_change 콜백들.
    """

    def __init__(self, *, config_dir: str | Path) -> None:
        self._dir = Path(config_dir)
        self._lock = threading.RLock()
        self._shai_update_lock = threading.Lock()
        self._cfg = load(self._dir)
        self._on_shai_change: list = []
        self._on_system_change: list = []

    def get(self) -> AppConfig:
        with self._lock:
            return self._cfg

    def add_shai_listener(self, callback) -> None:
        """ShaiConfig 변경 시 호출될 콜백 등록. signature: (ShaiConfig) -> None."""
        self._on_shai_change.append(callback)

    def add_system_listener(self, callback) -> None:
        """top-level system 필드 (infra_id 등) 변경 시 콜백. signature: (AppConfig) -> None."""
        self._on_system_change.append(callback)

    def update_shai(
        self,
        *,
        enabled: bool | None = None,
        base_url: str | None = None,
        lcpmt_no: str | None = None,
        apiky_nm: str | None = None,
        timeout_sec: float | None = None,
        poll_interval_sec: float | None = None,
        batch_size: int | None = None,
        max_record_age_sec: float | None = None,
    ) -> ShaiConfig:
        with self._shai_update_lock:
            with self._lock:
                s = self._cfg.shai
                if enabled is not None:
                    s.enabled = bool(enabled)
                if base_url is not None:
                    s.base_url = base_url
                if lcpmt_no is not None:
                    s.lcpmt_no = lcpmt_no
                if apiky_nm is not None:
                    s.apiky_nm = apiky_nm
                if timeout_sec is not None:
                    s.timeout_sec = float(timeout_sec)
                if poll_interval_sec is not None:
                    s.poll_interval_sec = float(poll_interval_sec)
                if batch_size is not None:
                    s.batch_size = int(batch_size)
                if max_record_age_sec is not None:
                    s.max_record_age_sec = float(max_record_age_sec)
                save(self._cfg, self._dir)
                snapshot = ShaiConfig(**asdict(s))
            # Notify outside the config lock, while preserving update order.
            for cb in list(self._on_shai_change):
                try:
                    cb(snapshot)
                except Exception:
                    logger.exception("shai change 콜백 예외")
            return snapshot

    def update_system(
        self,
        *,
        infra_id: str | None = None,
        input_backend: str | None = None,
        photo_pin: int | None = None,
        siren_pin: int | None = None,
        pull: str | None = None,
        active: str | None = None,
        bounce_ms: float | None = None,
        min_duration_ms: float | None = None,
        max_duration_ms: float | None = None,
        window_sec: float | None = None,
        max_pending: int | None = None,
    ) -> AppConfig:
        """top-level (시스템) 필드 갱신. listener 들에 통보.

        주의 — 일부 필드 (핀 번호, pull 등) 는 runtime hot-reload 시
        EdgeAcquirer/Matcher 재생성 필요. 현 시점 pipeline_test 는 시작 시 1회 read.
        infra_id 만 Processor 가 listener 로 hot-reload 가능.
        """
        if input_backend is not None and input_backend not in ("gpio", "cfnet"):
            raise ValueError("입력 방식은 GPIO 또는 CFNET이어야 합니다")
        with self._lock:
            c = self._cfg
            if input_backend is not None:
                c.input_backend = input_backend
            if infra_id is not None:
                v = infra_id.strip()
                if not v:
                    raise ValueError("infra_id 빈값 불가")
                c.infra_id = v
            if photo_pin is not None:
                c.photo_pin = int(photo_pin)
            if siren_pin is not None:
                c.siren_pin = int(siren_pin)
            if pull is not None:
                if pull not in ("up", "down", "none"):
                    raise ValueError(f"pull 값 잘못: {pull}")
                c.pull = pull
            if active is not None:
                if active not in ("low", "high"):
                    raise ValueError(f"active 값 잘못: {active}")
                c.active = active
            if bounce_ms is not None:
                c.bounce_ms = float(bounce_ms)
            if min_duration_ms is not None:
                c.min_duration_ms = float(min_duration_ms)
            if max_duration_ms is not None:
                c.max_duration_ms = float(max_duration_ms)
            if window_sec is not None:
                c.window_sec = float(window_sec)
            if max_pending is not None:
                c.max_pending = int(max_pending)
            save(self._cfg, self._dir)
            # snapshot copy
            snapshot = _dict_to_appconfig(asdict(self._cfg))
        for cb in list(self._on_system_change):
            try:
                cb(snapshot)
            except Exception:
                logger.exception("system change 콜백 예외")
        return snapshot
