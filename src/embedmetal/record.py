"""record — Record + Mode + RecordCategory + mode→SHAI 코드 매핑.

testversion shai.py 의 시편 코드 매핑을 가져왔지만, 패킷 hex 자동분류 X.
운영자가 mode 를 명시 선택 (UI 또는 config) → mode 1개 = SHAI 코드 1세트 1:1.

CD003 미사용:
    SHAI 가 "TEST 작업중-제품" 으로 분류해 자동 종료 트리거 위험 (testversion 정책 동일).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class Mode(Enum):
    """운영 모드 = 현재 통과 중인 시편 종류.

    운영자가 명시 선택. UI 토글 또는 config 파일.
    SHAI 매핑은 MODE_MAPPING 에 1:1 정의 (limit_crtr_artcl_cd + prdct_yn).
    """
    PRODUCT = "PRODUCT"                    # 운영 — 정상 제품 통과
    TEST_FE = "TEST_FE"                    # TEST — Fe(철) 시편 단독
    TEST_SUS = "TEST_SUS"                  # TEST — SUS(비자성) 시편 단독
    TEST_PRODUCT = "TEST_PRODUCT"          # TEST — 제품 단독 (CD003)
    TEST_PRODUCT_FE = "TEST_PRODUCT_FE"    # TEST — 제품 + Fe 시편
    TEST_PRODUCT_SUS = "TEST_PRODUCT_SUS"  # TEST — 제품 + SUS 시편


class RecordCategory(Enum):
    """Record 분류 — DB 기록 + SHAI 송신 여부 결정."""
    DETECT = "DETECT"          # 금속 검출 (msrmt_vl=1)
    NO_DETECT = "NO_DETECT"    # 정상 통과 (msrmt_vl=0)
    ANOMALY = "ANOMALY"        # 논외 (STUCK/ORPHAN/OVERFLOW) — SHAI 송신 X


# Anomaly 세부 종류 — Record.anomaly_kind 에 저장.
class AnomalyKind:
    NONE = ""
    STUCK = "STUCK"              # photo duration > max
    ORPHAN_SIREN = "ORPHAN"      # siren 단독 (현재 rule v1 에서는 drop, 추후 정책 변경 시)
    QUEUE_OVERFLOW = "OVERFLOW"  # matcher 큐 가득 = oldest 강제 NO_DETECT


@dataclass(frozen=True)
class _ModeMapping:
    """1 mode 에 대응하는 SHAI 페이로드 필드."""
    limit_crtr_artcl_cd: str  # CD000~CD005 (CD003 제외)
    prdct_yn: str             # "Y" (제품) | "N" (TEST 시편)


# mode → SHAI 코드 1:1 매핑. testversion shai.py 의 _FIXED_CODES + _PRODUCT_CODE_BY_MODE 통합.
# CD003 = "TEST 일지 - 제품" (testversion 은 자동 종료 위험으로 회피했으나, 운영자 명시 선택 시 사용).
MODE_MAPPING: dict[Mode, _ModeMapping] = {
    Mode.PRODUCT:          _ModeMapping("CD000", "Y"),
    Mode.TEST_FE:          _ModeMapping("CD001", "N"),
    Mode.TEST_SUS:         _ModeMapping("CD002", "N"),
    Mode.TEST_PRODUCT:     _ModeMapping("CD003", "Y"),
    Mode.TEST_PRODUCT_FE:  _ModeMapping("CD004", "N"),
    Mode.TEST_PRODUCT_SUS: _ModeMapping("CD005", "N"),
}


# SHAI 페이로드 고정값
CCP_TYPE_CD: str = "C0030"   # 금속 (testversion 동일)
CHECK_TYPE: str = "D"        # 자동매칭 (운영자가 SHAI 사이트에서 공정 시작/종료)


@dataclass(frozen=True)
class Record:
    """processor 출력 = store/upload 입력. SHAI 페이로드 필요 정보 전부 포함.

    중복 송신 방지: record_id (UUID). store 는 PK.
    upload 는 read 후 multipart 만들어 POST → 결과로 status 업데이트.
    """
    record_id: str                            # UUID
    infra_id: str                             # CD01 등 (4글자)
    category: RecordCategory
    anomaly_kind: str                         # ANOMALY 시 세부, 그 외 ""
    mode: Mode                                # 가공 시점 mode 스냅샷
    product_id: str                           # 가공 시점 product_id 스냅샷

    # SHAI 페이로드 핵심
    msrmt_vl: str                             # "1" (DETECT) | "0" (NO_DETECT) | "" (ANOMALY)
    ccp_type_cd: str                          # "C0030" 고정
    limit_crtr_artcl_cd: str                  # mode 기반 (CD000 등)
    prdct_yn: str                             # mode 기반 ("Y"/"N")
    check_type: str                           # "D" 고정

    # 신호 메타
    photo_started_at: datetime
    photo_ended_at: datetime
    photo_duration_ms: float
    siren_started_at: datetime | None = None
    match_delay_ms: float = 0.0

    # 송신 정책
    should_send_shai: bool = True

    # 가공 시각 — store insert 의 created_at 으로도 사용
    created_at: datetime = None  # type: ignore[assignment]
