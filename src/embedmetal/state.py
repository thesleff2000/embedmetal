"""state — 런타임 가변 상태 (thread-safe).

processor 가 DetectionEvent 가공 시 mode/product_id 등 스냅샷 가져옴.
UI / config reload 가 setter 호출해 변경.

필드:
    mode               — 시편 mode (PRODUCT / TEST_*)
    product_id         — SHAI 페이로드용 제품 ID (예: P001)
    product_name       — UI 표시용 제품명 (예: "설탕"). SHAI 송신 X.
    running            — 측정 활성 여부. False 면 processor 가 record drop.
    counter_reset_at   — UI 의 정상/불량 카운터 기준 시각. UI 의 '리셋' 버튼이 갱신.

기본값:
    mode = PRODUCT, product_id = "", product_name = ""
    running = True, counter_reset_at = 시작 시각

영속화:
    재시작 시 default 값 사용. last 값 기억 X (안전 우선).
    필요하면 config 파일 또는 DB 에 별도 저장.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime

from .record import Mode


logger = logging.getLogger(__name__)


DEFAULT_MODE: Mode = Mode.PRODUCT
DEFAULT_PRODUCT_ID: str = ""
DEFAULT_PRODUCT_NAME: str = ""
DEFAULT_RUNNING: bool = True


@dataclass(frozen=True)
class StateSnapshot:
    """RuntimeState 의 한 시점 캡처. processor 가 atomic 으로 받아 사용."""
    mode: Mode
    product_id: str
    product_name: str
    running: bool
    counter_reset_at: datetime


class RuntimeState:
    """thread-safe 런타임 상태.

    모든 getter/setter = Lock. snapshot() = atomic 다중 필드 캡처.
    """

    def __init__(
        self,
        *,
        initial_mode: Mode = DEFAULT_MODE,
        initial_product_id: str = DEFAULT_PRODUCT_ID,
        initial_product_name: str = DEFAULT_PRODUCT_NAME,
        initial_running: bool = DEFAULT_RUNNING,
    ) -> None:
        self._lock = threading.RLock()
        self._mode = initial_mode
        self._product_id = initial_product_id
        self._product_name = initial_product_name
        self._running = initial_running
        self._counter_reset_at = datetime.now()
        logger.info(
            "RuntimeState 초기화 mode=%s product_id=%r product_name=%r running=%s",
            initial_mode.value, initial_product_id, initial_product_name,
            initial_running,
        )

    # ── mode ──────────────────────────────────────────────
    @property
    def mode(self) -> Mode:
        with self._lock:
            return self._mode

    @mode.setter
    def mode(self, value: Mode) -> None:
        if not isinstance(value, Mode):
            raise TypeError(f"mode 는 Mode enum 이어야 함, 받음: {type(value).__name__}")
        with self._lock:
            old = self._mode
            self._mode = value
        if old != value:
            logger.info("mode 변경: %s → %s", old.value, value.value)

    # ── product_id ────────────────────────────────────────
    @property
    def product_id(self) -> str:
        with self._lock:
            return self._product_id

    @product_id.setter
    def product_id(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError(f"product_id 는 str, 받음: {type(value).__name__}")
        with self._lock:
            old = self._product_id
            self._product_id = value
        if old != value:
            logger.info("product_id 변경: %r → %r", old, value)

    # ── product_name (UI 표시용) ──────────────────────────
    @property
    def product_name(self) -> str:
        with self._lock:
            return self._product_name

    @product_name.setter
    def product_name(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError(f"product_name 는 str, 받음: {type(value).__name__}")
        with self._lock:
            old = self._product_name
            self._product_name = value
        if old != value:
            logger.info("product_name 변경: %r → %r", old, value)

    # ── running (측정 활성/정지) ──────────────────────────
    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    @running.setter
    def running(self, value: bool) -> None:
        with self._lock:
            old = self._running
            self._running = bool(value)
        if old != bool(value):
            logger.info("running 변경: %s → %s", old, bool(value))

    # ── counter_reset_at ──────────────────────────────────
    @property
    def counter_reset_at(self) -> datetime:
        with self._lock:
            return self._counter_reset_at

    def reset_counters(self) -> datetime:
        """카운터 기준점 = 지금. UI 의 '리셋' 버튼이 호출."""
        with self._lock:
            self._counter_reset_at = datetime.now()
            ts = self._counter_reset_at
        logger.info("counter_reset_at = %s", ts.isoformat(timespec="seconds"))
        return ts

    # ── atomic snapshot ───────────────────────────────────
    def snapshot(self) -> StateSnapshot:
        """모든 필드 동시 캡처 — 변환 도중 race 회피."""
        with self._lock:
            return StateSnapshot(
                mode=self._mode,
                product_id=self._product_id,
                product_name=self._product_name,
                running=self._running,
                counter_reset_at=self._counter_reset_at,
            )
