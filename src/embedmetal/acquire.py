"""acquire — GPIO edge 감지 → PulseEvent.

2가지 모드:

  모드 1: paired (기본, photo 용)
    - ↑ + ↓ 짝이 완성된 후 PulseEvent 1개 발행.
    - duration_ms < min_duration_ms = noise (chatter) → drop.
    - duration_ms > max_duration_ms = stuck (물건 끼임) → event 발행 + stuck=True.

  모드 2: latch (사이렌 용 — latch_mode=True)
    - ↑ 발생 즉시 PulseEvent 발행 (started_at=ended_at=now, duration_ms=0).
    - 그 후 ↓ 가 올 때까지 추가 ↑ 무시 (래치 상태).
    - ↓ 발생 = 재무장 (다음 ↑ 부터 다시 받음).
    - 용도: 사이렌이 검출 시 즉시 ON + 운영자 응답까지 길게 유지 + 끝나면 OFF
            → ↑ 즉시 검출 신호 + ↓ 까지 다음 검출 잠금.

동작 흐름 (paired):
    ↑ → _start_ts 기록
    ↓ → end_ts 계산, duration 검사 → emit (조건부)

동작 흐름 (latch):
    ↑ + armed=True  → emit (PulseEvent dur=0) + armed=False
    ↑ + armed=False → 무시 (LATCHED 중)
    ↓               → armed=True (재무장)

순서 이상 (↓ 인데 ↑ 기록 없음 — paired 모드):
    프로그램 시작 직후 signal 이 이미 활성화 상태였거나, callback 누락 시.
    drop + warn log. 다음 ↑↓ 짝 부터 정상 작동.

thread 안전성:
    gpiozero callback = 내부 thread 에서 호출. _start_ts 접근 = Lock 으로 보호.
    핀당 인스턴스 1개 가정 (여러 EdgeAcquirer 가 같은 핀 공유 X).

사용 예:
    def on_pulse(e: PulseEvent) -> None:
        print(f"{e.source} dur={e.duration_ms:.1f}ms stuck={e.stuck}")

    photo = EdgeAcquirer(source="photo", pin=6, handler=on_pulse)
    siren = EdgeAcquirer(source="siren", pin=7, handler=on_pulse)
    # ...
    photo.close(); siren.close()
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from gpiozero import Button


logger = logging.getLogger(__name__)


# 기본 임계값. 운영 환경 측정 후 config 로 조정 권장.
DEFAULT_BOUNCE_MS: float = 5.0      # gpiozero 내부 debounce
DEFAULT_MIN_DURATION_MS: float = 10.0   # 이보다 짧으면 noise
DEFAULT_MAX_DURATION_MS: float = 5000.0  # 이보다 길면 stuck


@dataclass(frozen=True)
class PulseEvent:
    """완결된 1 신호 (↑↓ 짝).

    Attributes:
        source: "photo" | "siren" 등 어떤 센서인지 식별.
        started_at: ↑ edge 발생 시각 (활성화 시작).
        ended_at: ↓ edge 발생 시각 (비활성화 = 신호 종료).
        duration_ms: ended_at - started_at, 밀리초.
        stuck: max_duration_ms 초과 여부. detect 레이어가 처리 정책 결정.
    """
    source: str
    started_at: datetime
    ended_at: datetime
    duration_ms: float
    stuck: bool = False


PulseHandler = Callable[[PulseEvent], None]


class EdgeAcquirer:
    """1 GPIO 입력핀 = 1 EdgeAcquirer.

    gpiozero.Button 을 thin wrapper.

    paired 모드 (기본, photo 용):
        ↑↓ 짝 완성 시 handler 호출 (PulseEvent duration 포함).

    latch 모드 (latch_mode=True, 사이렌 용):
        ↑ 즉시 emit (duration=0) + ↓ 까지 추가 ↑ 무시. ↓ = 재무장.

    handler 예외는 잡아서 log — acquire 가 죽지 않게.

    Args:
        source: 식별자 ("photo", "siren" 등).
        pin: BCM GPIO 번호.
        handler: PulseEvent 받을 콜백. gpiozero callback thread 에서 호출됨.
        pull_up: True (NPN/dry-contact 기본) | False (PNP) | None (외부 풀저항).
        active_state: pull_up=None 일 때만 사용 (True=active high, False=active low).
        bounce_ms: gpiozero 내부 debounce 시간 (밀리초).
        min_duration_ms: paired 모드 — 이보다 짧은 PulseEvent = noise drop. latch 모드 무시.
        max_duration_ms: paired 모드 — 이보다 긴 PulseEvent = stuck=True. latch 모드 무시.
        latch_mode: True 면 ↑ 즉시 emit + ↓ 까지 추가 ↑ 무시 모드. 사이렌 (검출 시 길게 ON) 용.
    """

    def __init__(
        self,
        *,
        source: str,
        pin: int,
        handler: PulseHandler,
        pull_up: bool | None = True,
        active_state: bool | None = None,
        bounce_ms: float = DEFAULT_BOUNCE_MS,
        min_duration_ms: float = DEFAULT_MIN_DURATION_MS,
        max_duration_ms: float = DEFAULT_MAX_DURATION_MS,
        latch_mode: bool = False,
        button=None,
    ) -> None:
        if not latch_mode:
            if min_duration_ms < 0 or max_duration_ms <= min_duration_ms:
                raise ValueError(
                    f"잘못된 duration 범위: min={min_duration_ms} max={max_duration_ms}"
                )
        self._source = source
        self._pin = pin
        self._handler = handler
        self._min_ms = float(min_duration_ms)
        self._max_ms = float(max_duration_ms)
        self._latch_mode = bool(latch_mode)
        self._start_ts: datetime | None = None
        self._armed: bool = True  # latch 모드 — True 면 ↑ 받음
        self._lock = threading.Lock()
        self._closed = False

        # gpiozero 규칙: pull_up 이 True/False 면 active_state 는 None 이어야 함.
        # pull_up=None 만 active_state 명시 가능.
        bounce_s = bounce_ms / 1000.0
        if button is not None:
            self._button = button
        elif pull_up is None:
            self._button = Button(
                pin,
                pull_up=None,
                active_state=active_state,
                bounce_time=bounce_s,
            )
        else:
            if active_state is not None:
                raise ValueError(
                    "pull_up 이 True/False 면 active_state 는 None 이어야 함 "
                    "(gpiozero PinInvalidState 회피)"
                )
            self._button = Button(pin, pull_up=pull_up, bounce_time=bounce_s)

        self._button.when_activated = self._on_up
        self._button.when_deactivated = self._on_down
        if button is not None:
            logger.info("[%s] EdgeAcquirer 시작 CFNET channel=%d latch=%s bounce=%.1fms",
                        source, pin, self._latch_mode, bounce_ms)
        elif self._latch_mode:
            logger.info(
                "[%s] EdgeAcquirer (latch) 시작 pin=GPIO%d pull_up=%s bounce=%.1fms",
                source, pin, pull_up, bounce_ms,
            )
        else:
            logger.info(
                "[%s] EdgeAcquirer (paired) 시작 pin=GPIO%d pull_up=%s bounce=%.1fms "
                "min=%.1fms max=%.1fms",
                source, pin, pull_up, bounce_ms, min_duration_ms, max_duration_ms,
            )

    @property
    def source(self) -> str:
        return self._source

    @property
    def pin(self) -> int:
        return self._pin

    @property
    def is_active(self) -> bool:
        """현재 신호 활성 상태 (gpiozero Button.is_active 그대로)."""
        return bool(self._button.is_active)

    def _on_up(self) -> None:
        """↑ edge — paired: 시작 시각 기록 / latch: armed 면 즉시 emit + disarm."""
        now = datetime.now()
        if self._latch_mode:
            emit_event: PulseEvent | None = None
            with self._lock:
                if self._armed:
                    self._armed = False
                    emit_event = PulseEvent(
                        source=self._source,
                        started_at=now,
                        ended_at=now,
                        duration_ms=0.0,
                        stuck=False,
                    )
            if emit_event is not None:
                logger.debug(
                    "[%s] latch ↑ emit at %s",
                    self._source, now.isoformat(timespec="milliseconds"),
                )
                try:
                    self._handler(emit_event)
                except Exception:
                    logger.exception("[%s] handler 예외 (latch emit)", self._source)
            else:
                logger.debug(
                    "[%s] latch ↑ 무시 (LATCHED 상태 — ↓ 대기 중)",
                    self._source,
                )
            return

        # paired 모드
        with self._lock:
            if self._start_ts is not None:
                logger.warning(
                    "[%s] ↑ 인데 이전 ↑ 의 ↓ 미수신 — start_ts 덮어씀",
                    self._source,
                )
            self._start_ts = now
        logger.debug("[%s] ↑ start at %s", self._source, now.isoformat(timespec="milliseconds"))

    def _on_down(self) -> None:
        """↓ edge — paired: 짝 완성 emit / latch: 재무장 (emit X)."""
        if self._latch_mode:
            with self._lock:
                was_latched = not self._armed
                self._armed = True
            if was_latched:
                logger.debug("[%s] latch ↓ 재무장", self._source)
            else:
                # 시작 시 이미 활성 상태였거나 chatter 잔재
                logger.debug("[%s] latch ↓ 인데 이미 armed — 무시", self._source)
            return

        # paired 모드
        end = datetime.now()
        with self._lock:
            start = self._start_ts
            self._start_ts = None
        if start is None:
            logger.warning(
                "[%s] ↓ 인데 ↑ 기록 없음 (시작 시 이미 활성? callback 누락?) — drop",
                self._source,
            )
            return
        dur_ms = (end - start).total_seconds() * 1000.0
        if dur_ms < self._min_ms:
            logger.debug(
                "[%s] noise drop dur=%.1fms < min=%.1fms",
                self._source, dur_ms, self._min_ms,
            )
            return
        stuck = dur_ms > self._max_ms
        if stuck:
            logger.warning(
                "[%s] stuck? dur=%.1fms > max=%.1fms — event 발행 (stuck=True)",
                self._source, dur_ms, self._max_ms,
            )
        event = PulseEvent(
            source=self._source,
            started_at=start,
            ended_at=end,
            duration_ms=dur_ms,
            stuck=stuck,
        )
        try:
            self._handler(event)
        except Exception:
            logger.exception("[%s] handler 예외 — event drop", self._source)

    def close(self) -> None:
        """GPIO 핀 해제. 중복 호출 안전."""
        if self._closed:
            return
        self._closed = True
        try:
            self._button.close()
        except Exception:
            logger.exception("[%s] gpiozero close 실패", self._source)
        logger.info("[%s] EdgeAcquirer 종료", self._source)

    def __enter__(self) -> "EdgeAcquirer":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
