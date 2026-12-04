"""matcher — PulseEvent 짝짓기 → DetectionEvent.

정책 v2 (belt-stop 활용 — 벨트 정지 특성 기반):

    photo ↓
        → pending 추가 (보류)

    pending 항목이 pending_timeout_sec 경과 + 사이렌 X
        → NO_DETECT 확정 + 제거 (벨트 계속 = 정상 통과)

    siren ↑ (latch 모드 = 검출 즉시 1회)
        → pending 비어있음 = 사이렌 단독 = 비정상 = drop (DETECT X)
        → pending 있음 = DETECT 1건 emit + pending 전체 삭제
        → 어느 경우든 post_siren_ignore_sec 동안 photo 무시
          (운영자가 레일 위 물품 치우는 동작 = photo 트리거 카운트 방지)

    ignore 기간 (siren 후 N초):
        photo ↓ 무시 (보류 추가 X). 기간 끝나면 정상 재개.

v1 (window FIFO) 폐기 이유:
    느린 벨트 = photo↓ → 검출기 도달 → siren↑ 지연이 큼 + 가변.
    window 로 추측 불가. belt-stop = 동기화 신호 = 타이밍 추측 불필요.

DETECT 시각:
    photo 상관 폐기 (보류 전체 삭제) = DetectionEvent 의 photo 시각 = siren↑ 시각 사용.
    1 siren = 1 DETECT. per-item 상관 X (운영자 mode/product 선언 방식이라 무관).

thread:
    on_photo / on_siren = acquire callback thread.
    sweeper thread 1개 = 50ms 주기 pending timeout 검사.
    모든 상태 접근 = Lock.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .acquire import PulseEvent


logger = logging.getLogger(__name__)


DEFAULT_PENDING_TIMEOUT_SEC: float = 2.0    # 보류 → NO_DETECT 확정 대기
DEFAULT_POST_SIREN_IGNORE_SEC: float = 5.0  # 사이렌 후 photo 무시 (물품 제거 보호)
SWEEPER_INTERVAL_SEC: float = 0.05


class DetectionKind(Enum):
    DETECT = "DETECT"           # 사이렌 검출 = 금속
    NO_DETECT = "NO_DETECT"     # photo 단독, 2초 경과 = 정상 통과
    STUCK = "STUCK"             # photo duration 너무 김 (acquire stuck=True)


@dataclass(frozen=True)
class DetectionEvent:
    """matcher 출력. processor/store/upload 입력.

    DETECT: siren↑ 시각 = photo_started_at = photo_ended_at, duration=0,
            siren_started_at = siren↑ 시각.
    NO_DETECT: photo 의 실제 ↑↓ 시각 + duration.
    STUCK: photo 의 ↑↓ 시각 + duration (>max).
    """
    kind: DetectionKind
    photo_started_at: datetime
    photo_ended_at: datetime
    photo_duration_ms: float
    siren_started_at: datetime | None = None
    match_delay_ms: float = 0.0
    # photo 통과 시점에 캡처한 mode 토큰 (느린 벨트 = 사이렌 시점 mode 와 다를 수 있음).
    # processor 가 None 이 아니면 이걸 mode 로 사용.
    mode_token: Any = None


@dataclass()
class _Pending:
    """보류 중 photo 항목."""
    photo: PulseEvent
    deadline: datetime  # photo.ended_at + pending_timeout
    mode_token: Any = None  # photo↓ 시점 mode 스냅샷


DetectionHandler = Callable[[DetectionEvent], None]


class Matcher:
    """photo + siren PulseEvent 받아 DetectionEvent 발행 (belt-stop 모델).

    사용:
        m = Matcher(handler=on_detection,
                    pending_timeout_sec=2.0, post_siren_ignore_sec=5.0)
        photo_acq = EdgeAcquirer(source="photo", pin=6, handler=m.on_photo, ...)
        siren_acq = EdgeAcquirer(source="siren", pin=7, handler=m.on_siren,
                                 latch_mode=True, ...)
        ...
        m.close(); photo_acq.close(); siren_acq.close()

    Args:
        handler: DetectionEvent 콜백. sweeper 또는 callback thread 에서 호출.
        pending_timeout_sec: photo↓ 후 이 시간 사이렌 없으면 NO_DETECT (기본 2s).
        post_siren_ignore_sec: 사이렌 후 photo 무시 시간 (기본 5s).
        max_pending: 보류 큐 한도 (기본 100). 초과 시 oldest 강제 NO_DETECT.
    """

    def __init__(
        self,
        *,
        handler: DetectionHandler,
        pending_timeout_sec: float = DEFAULT_PENDING_TIMEOUT_SEC,
        post_siren_ignore_sec: float = DEFAULT_POST_SIREN_IGNORE_SEC,
        max_pending: int = 100,
        mode_provider: Callable[[], Any] | None = None,
    ) -> None:
        if pending_timeout_sec <= 0:
            raise ValueError(f"pending_timeout_sec > 0 필요, 받음: {pending_timeout_sec}")
        if post_siren_ignore_sec < 0:
            raise ValueError(f"post_siren_ignore_sec >= 0 필요, 받음: {post_siren_ignore_sec}")
        if max_pending < 1:
            raise ValueError(f"max_pending >= 1 필요, 받음: {max_pending}")
        self._handler = handler
        # photo↓ 시점 mode 캡처용 (느린 벨트 = 사이렌 시점과 다름). None 이면 캡처 X.
        self._mode_provider = mode_provider
        self._pending_timeout = timedelta(seconds=pending_timeout_sec)
        self._ignore_delta = timedelta(seconds=post_siren_ignore_sec)
        self._max_pending = max_pending
        self._pending: deque[_Pending] = deque()
        self._ignore_until: datetime | None = None  # 이 시각 전까지 photo 무시
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._sweeper = threading.Thread(
            target=self._run_sweeper, name="matcher-sweeper", daemon=True,
        )
        self._sweeper.start()
        logger.info(
            "Matcher(v2 belt-stop) 시작 pending_timeout=%.2fs ignore=%.2fs max_pending=%d",
            pending_timeout_sec, post_siren_ignore_sec, max_pending,
        )

    # ── EdgeAcquirer handler ──────────────────────────────
    def on_photo(self, e: PulseEvent) -> None:
        """photo PulseEvent. ignore 기간이면 무시. stuck 이면 STUCK."""
        if e.source != "photo":
            logger.debug("on_photo 에 source=%s — 그대로 처리", e.source)

        if e.stuck:
            self._emit(DetectionEvent(
                kind=DetectionKind.STUCK,
                photo_started_at=e.started_at,
                photo_ended_at=e.ended_at,
                photo_duration_ms=e.duration_ms,
            ))
            return

        now = datetime.now()
        # photo↓ 시점 mode 캡처 (느린 벨트 = 사이렌 시점엔 mode 가 바뀌었을 수 있음)
        token = None
        if self._mode_provider is not None:
            try:
                token = self._mode_provider()
            except Exception:
                logger.exception("mode_provider 예외 — token=None")
        item = _Pending(
            photo=e, deadline=e.ended_at + self._pending_timeout, mode_token=token,
        )
        evicted: _Pending | None = None
        with self._lock:
            if self._ignore_until is not None and now < self._ignore_until:
                logger.debug(
                    "[matcher] photo 무시 (siren 후 ignore 중, %s 까지)",
                    self._ignore_until.isoformat(timespec="milliseconds"),
                )
                return
            if len(self._pending) >= self._max_pending:
                evicted = self._pending.popleft()
                logger.warning(
                    "보류 큐 가득 (depth=%d) — oldest 강제 NO_DETECT",
                    self._max_pending,
                )
            self._pending.append(item)
        if evicted is not None:
            self._emit_no_detect(evicted)

    def on_siren(self, e: PulseEvent) -> None:
        """siren PulseEvent (latch 모드 = 검출 즉시 1회).

        보류 있음 = DETECT 1 + 보류 전체 삭제.
        보류 없음 = 사이렌 단독 = 비정상 = drop (DETECT X).
        어느 경우든 post_siren_ignore 적용 (운영자 물품 제거 photo 보호).
        """
        if e.source != "siren":
            logger.debug("on_siren 에 source=%s — 그대로 처리", e.source)
        ts = e.started_at
        now = datetime.now()

        with self._lock:
            had_pending = len(self._pending) > 0
            cleared = len(self._pending)
            # oldest 보류 = FIFO = 검출 시편일 가능성 큼. 그 시점 mode 사용.
            oldest_token = self._pending[0].mode_token if had_pending else None
            self._pending.clear()
            self._ignore_until = now + self._ignore_delta

        if not had_pending:
            logger.warning(
                "siren ↑ %s — 보류 없음 = 사이렌 단독 (비정상) drop. "
                "photo %s 까지 무시.",
                ts.isoformat(timespec="milliseconds"),
                (now + self._ignore_delta).isoformat(timespec="milliseconds"),
            )
            return

        logger.info(
            "siren ↑ %s — DETECT 1건 (보류 %d개 삭제). photo %s 까지 무시.",
            ts.isoformat(timespec="milliseconds"), cleared,
            (now + self._ignore_delta).isoformat(timespec="milliseconds"),
        )
        self._emit(DetectionEvent(
            kind=DetectionKind.DETECT,
            photo_started_at=ts,
            photo_ended_at=ts,
            photo_duration_ms=0.0,
            siren_started_at=ts,
            match_delay_ms=0.0,
            mode_token=oldest_token,
        ))

    # ── 내부 ──────────────────────────────────────────────
    def _emit(self, ev: DetectionEvent) -> None:
        try:
            self._handler(ev)
        except Exception:
            logger.exception("handler 예외 — %s drop", ev.kind.value)

    def _emit_no_detect(self, p: _Pending) -> None:
        self._emit(DetectionEvent(
            kind=DetectionKind.NO_DETECT,
            photo_started_at=p.photo.started_at,
            photo_ended_at=p.photo.ended_at,
            photo_duration_ms=p.photo.duration_ms,
            mode_token=p.mode_token,
        ))

    def _run_sweeper(self) -> None:
        """pending timeout 검사 → NO_DETECT 발행."""
        while not self._stop.is_set():
            now = datetime.now()
            expired: list[_Pending] = []
            with self._lock:
                while self._pending and self._pending[0].deadline <= now:
                    expired.append(self._pending.popleft())
            for p in expired:
                self._emit_no_detect(p)
            self._stop.wait(SWEEPER_INTERVAL_SEC)

    def close(self) -> None:
        """sweeper 종료 + 보류 잔여 강제 NO_DETECT (데이터 누락 X)."""
        if self._stop.is_set():
            return
        self._stop.set()
        self._sweeper.join(timeout=2.0)
        with self._lock:
            remaining = list(self._pending)
            self._pending.clear()
        for p in remaining:
            self._emit_no_detect(p)
        logger.info("Matcher 종료 (잔여 %d개 강제 NO_DETECT)", len(remaining))

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    @property
    def ignoring(self) -> bool:
        with self._lock:
            return (
                self._ignore_until is not None
                and datetime.now() < self._ignore_until
            )

    def __enter__(self) -> "Matcher":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
