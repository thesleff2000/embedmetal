"""shai — SHAI HACCP REST 클라이언트 + Record → multipart payload 빌더.

엔드포인트: POST /infra/receive  (multipart/form-data; charset=UTF-8)
응답:
    {"code": 200, "infra_data_no": "...", "procs_data_no": "..."}  성공
    {"code": 500, "error": "..."}                                  실패

운영 정책 (testversion 동일):
    - check_type=D 자동매칭만 사용. /process/start /process/end 호출 X.
    - 운영자가 SHAI 사이트 (haccp.or.kr) 에서 공정 시작/종료.

testversion 과 차이:
    - testversion = MetalEvent (hex 파싱) 받음, specimen+mode 로 매핑 결정.
    - 우리 = Record 받음. mode 기반 매핑 결과가 이미 Record 에 채워져 있음.
      → payload 빌더는 1:1 추출만 하면 됨.

httpx 사용 (connection pooling). pip install httpx 필요.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime

import httpx

from .record import Record


logger = logging.getLogger(__name__)


# URL
DEFAULT_BASE_URL: str = "https://www.haccp.or.kr/haccpapi/rest"
DEV_BASE_URL: str = "http://220.90.239.209:7005/ihapi"   # 인증원 송신 전 테스트용
INFRA_RECEIVE_PATH: str = "/infra/receive"
DEFAULT_TIMEOUT_SEC: float = 5.0


@dataclass()
class ShaiResult:
    """SHAI 응답."""
    status: str          # "success" / "failed"
    code: int            # 200 / 500 / -1=네트워크오류
    response_text: str
    infra_data_no: str = ""
    procs_data_no: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "success"


class ShaiClient:
    """httpx.Client 1개 유지. thread-safe."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout_sec,
            headers={"Accept": "application/json"},
        )
        self._base_url = base_url
        logger.info("ShaiClient base=%s timeout=%.1fs", base_url, timeout_sec)

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

    def __enter__(self) -> "ShaiClient":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def send_infra_receive(self, payload: dict[str, str]) -> ShaiResult:
        """POST /infra/receive."""
        files = {k: (None, v) for k, v in payload.items()}
        try:
            response = self._client.post(INFRA_RECEIVE_PATH, files=files)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.HTTPError) as exc:
            return ShaiResult(
                status="failed", code=-1,
                response_text=f"network error: {exc}",
            )
        return _parse_response(response)


def _parse_response(response: httpx.Response) -> ShaiResult:
    text = response.text or ""
    try:
        body = response.json()
    except (json.JSONDecodeError, ValueError):
        return ShaiResult(
            status="failed",
            code=response.status_code,
            response_text=f"non-JSON: {text[:200]}",
        )
    code = int(body.get("code", response.status_code))
    if code == 200:
        return ShaiResult(
            status="success", code=200, response_text=text,
            infra_data_no=str(body.get("infra_data_no", "")),
            procs_data_no=str(body.get("procs_data_no", "")),
        )
    error_msg = str(body.get("error", "")) or text
    return ShaiResult(status="failed", code=code, response_text=error_msg)


# ── form-data payload 빌더 ────────────────────────────────
def build_receive_payload(
    record: Record,
    *,
    lcpmt_no: str,
    apiky_nm: str,
) -> dict[str, str]:
    """Record → /infra/receive form-data dict.

    Record 가 SHAI 필드 (limit_crtr_artcl_cd, prdct_yn, msrmt_vl 등) 이미 보유 = 1:1 추출.
    시각: msrmt_ymd (YYYYMMDD) + msrmt_tm (HHMMSS) 분리 (testversion 동일).

    Raises:
        ValueError: lcpmt_no / apiky_nm 누락 또는 msrmt_vl 빈값 (ANOMALY).
    """
    if not lcpmt_no or not apiky_nm:
        raise ValueError("lcpmt_no / apiky_nm 필수")
    if not record.msrmt_vl:
        raise ValueError(f"msrmt_vl 빈값 = SHAI 송신 불가 (category={record.category.value})")

    ts = record.photo_ended_at
    payload: dict[str, str] = {
        "lcpmt_no": lcpmt_no,
        "apiky_nm": apiky_nm,
        "ccp_type_cd": record.ccp_type_cd,
        "check_type": record.check_type,
        "infra_id": record.infra_id,
        "limit_crtr_artcl_cd": record.limit_crtr_artcl_cd,
        "msrmt_vl": record.msrmt_vl,
        "prdct_yn": record.prdct_yn,
        "msrmt_ymd": ts.strftime("%Y%m%d"),
        "msrmt_tm": ts.strftime("%H%M%S"),
    }
    if record.product_id:
        payload["prdct_id"] = record.product_id
    return payload


# DB row (dict) 직접 받아 payload 만드는 헬퍼 — upload worker 가 사용.
def build_payload_from_row(
    row: dict,
    *,
    lcpmt_no: str,
    apiky_nm: str,
) -> dict[str, str]:
    """SQLite Row dict → payload. Record 재조립 없이 직접 추출 (upload worker 용)."""
    if not lcpmt_no or not apiky_nm:
        raise ValueError("lcpmt_no / apiky_nm 필수")
    msrmt_vl = row.get("msrmt_vl") or ""
    if not msrmt_vl:
        raise ValueError(f"msrmt_vl 빈값 = SHAI 송신 불가 (category={row.get('category')})")

    # photo_ended_at = ISO 문자열, datetime 으로 변환해 시각 추출
    iso = row.get("photo_ended_at") or ""
    try:
        dt = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        dt = datetime.now()

    payload: dict[str, str] = {
        "lcpmt_no": lcpmt_no,
        "apiky_nm": apiky_nm,
        "ccp_type_cd": row["ccp_type_cd"],
        "check_type": row["check_type"],
        "infra_id": row["infra_id"],
        "limit_crtr_artcl_cd": row["limit_crtr_artcl_cd"],
        "msrmt_vl": msrmt_vl,
        "prdct_yn": row["prdct_yn"],
        "msrmt_ymd": dt.strftime("%Y%m%d"),
        "msrmt_tm": dt.strftime("%H%M%S"),
    }
    pid = row.get("product_id") or ""
    if pid:
        payload["prdct_id"] = pid
    return payload
