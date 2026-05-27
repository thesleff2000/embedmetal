"""processor — DetectionEvent → Record 변환기 (2번 레이어).

책임 (단일):
    1. DetectionEvent 받음
    2. RuntimeState 에서 현재 mode + product_id 스냅샷 캡처
    3. category 분류 (DETECT / NO_DETECT / ANOMALY)
    4. mode 기반 SHAI 코드 매핑 (MODE_MAPPING)
    5. Record 1개 생성 → handler 호출

stateless 변환기 — 자체 상태 X. mode/product_id 는 외부 (RuntimeState) 참조.

thread:
    matcher (sweeper thread 또는 gpiozero callback thread) 가 on_detection 호출.
    handler 도 동일 thread 에서 호출됨 (store insert).
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime
from typing import Callable

from .matcher import DetectionEvent, DetectionKind
from .record import (
    CCP_TYPE_CD,
    CHECK_TYPE,
    MODE_MAPPING,
    AnomalyKind,
    Mode,
    Record,
    RecordCategory,
)
from .state import RuntimeState


logger = logging.getLogger(__name__)


RecordHandler = Callable[[Record], None]


class Processor:
    """DetectionEvent → Record 변환 + handler 호출.

    Args:
        state: RuntimeState — 가공 시점 mode/product_id 캡처.
        infra_id: 검출기 식별자 (CD01 등). config 로 주입 예정.
        handler: Record 콜백 (store.insert 등).
    """

    def __init__(
        self,
        *,
        state: RuntimeState,
        infra_id: str,
        handler: RecordHandler,
    ) -> None:
        if not infra_id:
            raise ValueError("infra_id 필수")
        self._state = state
        self._infra_id = infra_id
        self._handler = handler
        self._lock = threading.Lock()
        logger.info("Processor 시작 infra_id=%s", infra_id)

    @property
    def infra_id(self) -> str:
        with self._lock:
            return self._infra_id

    def set_infra_id(self, value: str) -> None:
        """런타임 infra_id 변경 (UI 변경 시 호출됨)."""
        v = (value or "").strip()
        if not v:
            raise ValueError("infra_id 빈값 불가")
        with self._lock:
            old = self._infra_id
            self._infra_id = v
        if old != v:
            logger.info("Processor infra_id 변경: %s → %s", old, v)

    def on_detection(self, ev: DetectionEvent) -> None:
        """matcher 의 DetectionHandler 로 등록되는 진입점.

        running=False 면 record 발행 안 함 (UI '해제' 로 측정 일시 정지 상태).
        """
        snap = self._state.snapshot()
        with self._lock:
            infra_id = self._infra_id
        if not snap.running:
            logger.debug(
                "[%s] running=False — DetectionEvent drop kind=%s",
                infra_id, ev.kind.value,
            )
            return
        # mode = photo↓ 시점 캡처 토큰 우선 (느린 벨트 = 사이렌 시점 mode 와 다름).
        # matcher 가 mode_provider 로 photo 통과 시 mode 를 박아둠.
        tok = getattr(ev, "mode_token", None)
        mode = tok if isinstance(tok, Mode) else snap.mode
        product_id = snap.product_id

        # category 분류
        if ev.kind == DetectionKind.DETECT:
            category = RecordCategory.DETECT
            anomaly_kind = AnomalyKind.NONE
            msrmt_vl = "1"
            should_send = True
        elif ev.kind == DetectionKind.NO_DETECT:
            category = RecordCategory.NO_DETECT
            anomaly_kind = AnomalyKind.NONE
            msrmt_vl = "0"
            should_send = True
        elif ev.kind == DetectionKind.STUCK:
            category = RecordCategory.ANOMALY
            anomaly_kind = AnomalyKind.STUCK
            msrmt_vl = ""
            should_send = False
        else:
            # 미래에 다른 DetectionKind 추가될 수도 — 안전 fallback
            category = RecordCategory.ANOMALY
            anomaly_kind = "UNKNOWN"
            msrmt_vl = ""
            should_send = False
            logger.warning("미지의 DetectionKind: %s", ev.kind)

        # mode → SHAI 코드 매핑 (ANOMALY 도 매핑 채워둠 — DB 일관성)
        mapping = MODE_MAPPING[mode]

        record = Record(
            record_id=str(uuid.uuid4()),
            infra_id=infra_id,
            category=category,
            anomaly_kind=anomaly_kind,
            mode=mode,
            product_id=product_id,
            msrmt_vl=msrmt_vl,
            ccp_type_cd=CCP_TYPE_CD,
            limit_crtr_artcl_cd=mapping.limit_crtr_artcl_cd,
            prdct_yn=mapping.prdct_yn,
            check_type=CHECK_TYPE,
            photo_started_at=ev.photo_started_at,
            photo_ended_at=ev.photo_ended_at,
            photo_duration_ms=ev.photo_duration_ms,
            siren_started_at=ev.siren_started_at,
            match_delay_ms=ev.match_delay_ms,
            should_send_shai=should_send,
            created_at=datetime.now(),
        )

        try:
            self._handler(record)
        except Exception:
            logger.exception(
                "[%s] record handler 예외 (record_id=%s category=%s)",
                infra_id, record.record_id, category.value,
            )
