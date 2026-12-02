"""upload — 4번 레이어. pending row → SHAI POST → store update.

설계:
    - DB 자체가 큐 (shai_status='pending'). worker thread 1개가 polling.
    - 재시작 후 미송신 데이터 자동 재시도 (재시도 횟수 제한 없음 = pending 으로 영원히 보존).
    - 운영 중 ShaiConfig (enabled/lcpmt_no/apiky_nm) 변경 = reconfigure() 로 즉시 반영.

송신 흐름 (1 batch):
    1. store.list_pending(limit=batch_size) 호출 → row dict 리스트.
    2. 각 row 에 대해 build_payload_from_row → ShaiClient.send_infra_receive → ShaiResult.
    3. result.ok → store.update_shai_result(status='sent', ...).
       result.ok=False → store.update_shai_result(status='failed', ...). 다음 polling 에서 재시도 X.

재시도 정책:
    failed = 영구. 운영자가 UI 에서 '재전송' 버튼 누르면 status='pending' 로 복귀 (별 기능).
    pending = 일시적 (네트워크 끊김 등) — 자동 재시도.
    skipped = should_send_shai=False (ANOMALY) — 영구. 재시도 X.

thread:
    1 worker thread = 큐 polling. 송신 비활성이어도 시편검사 중 시편 기록은 송신.
    stop() = stop_event set + thread.join.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime

from .record import Mode
from .shai import ShaiClient, build_payload_from_row
from .state import RuntimeState
from .store import SqliteStore


logger = logging.getLogger(__name__)


DEFAULT_POLL_INTERVAL_SEC: float = 2.0
DEFAULT_BATCH_SIZE: int = 10
DEFAULT_MAX_RECORD_AGE_SEC: float = 5.0   # 측정 시각이 이보다 오래되면 SHAI 송신 X (skip)
                                          # SHAI = 공정시각 ±5초 벗어나면 거절. 0 = 게이트 비활성


class UploadWorker:
    """pending row → SHAI POST worker thread.

    Args:
        store: SqliteStore 인스턴스.
        client: ShaiClient 인스턴스 (외부에서 lifecycle 관리).
        lcpmt_no, apiky_nm: SHAI 인증.
        enabled: 운영 송신 설정.
        state: 시편검사 중 송신 허용 여부를 판단하는 현재 상태.
        poll_interval_sec: 다음 batch 까지 대기 시간.
        batch_size: 1 batch 당 최대 송신 row 수.
    """

    def __init__(
        self,
        *,
        store: SqliteStore,
        client: ShaiClient,
        lcpmt_no: str = "",
        apiky_nm: str = "",
        enabled: bool = False,
        poll_interval_sec: float = DEFAULT_POLL_INTERVAL_SEC,
        batch_size: int = DEFAULT_BATCH_SIZE,
        max_record_age_sec: float = DEFAULT_MAX_RECORD_AGE_SEC,
        state: RuntimeState | None = None,
    ) -> None:
        self._store = store
        self._client = client
        self._state = state
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._lcpmt_no = lcpmt_no
        self._apiky_nm = apiky_nm
        self._enabled = enabled
        self._poll = poll_interval_sec
        self._batch = batch_size
        self._max_age = float(max_record_age_sec)
        self._skipped_stale = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # 통계 (UI 표시용)
        self._sent_count = 0
        self._failed_count = 0
        self._last_error = ""

    # ── lifecycle ─────────────────────────────────────────
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="upload-worker", daemon=True,
        )
        self._thread.start()
        logger.info(
            "UploadWorker 시작 enabled=%s poll=%.1fs batch=%d",
            self._enabled, self._poll, self._batch,
        )

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        logger.info("UploadWorker 종료 sent=%d failed=%d",
                    self._sent_count, self._failed_count)

    def reconfigure(
        self,
        *,
        enabled: bool | None = None,
        lcpmt_no: str | None = None,
        apiky_nm: str | None = None,
        poll_interval_sec: float | None = None,
        batch_size: int | None = None,
        max_record_age_sec: float | None = None,
    ) -> None:
        with self._lock:
            if enabled is not None:
                self._enabled = bool(enabled)
            if lcpmt_no is not None:
                self._lcpmt_no = lcpmt_no
            if apiky_nm is not None:
                self._apiky_nm = apiky_nm
            if poll_interval_sec is not None:
                self._poll = float(poll_interval_sec)
            if batch_size is not None:
                self._batch = int(batch_size)
            if max_record_age_sec is not None:
                self._max_age = float(max_record_age_sec)
        if enabled is False:
            # Wait for any in-flight send before reporting the disabled state.
            with self._send_lock:
                pass
        logger.info(
            "UploadWorker reconfigure enabled=%s lcpmt_no=%s apiky_nm=%s",
            self._enabled,
            "(set)" if self._lcpmt_no else "(empty)",
            "(set)" if self._apiky_nm else "(empty)",
        )

    # ── 상태 조회 (UI) ────────────────────────────────────
    def _in_test_mode(self) -> bool:
        return self._state is not None and self._state.mode is not Mode.PRODUCT

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "enabled": self._enabled or self._in_test_mode(),
                "lcpmt_no_set": bool(self._lcpmt_no),
                "apiky_nm_set": bool(self._apiky_nm),
                "poll_interval_sec": self._poll,
                "batch_size": self._batch,
                "max_record_age_sec": self._max_age,
                "sent_count": self._sent_count,
                "failed_count": self._failed_count,
                "skipped_stale": self._skipped_stale,
                "last_error": self._last_error,
                "running": (self._thread is not None and self._thread.is_alive()),
            }

    # ── worker loop ───────────────────────────────────────
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                logger.exception("upload tick 예외")
            self._stop.wait(self._poll)

    def _tick(self) -> None:
        with self._lock:
            enabled = self._enabled
            lcpmt = self._lcpmt_no
            apiky = self._apiky_nm
            batch = self._batch

        if not enabled and not self._in_test_mode():
            return
        if not lcpmt or not apiky:
            return

        pending = self._store.list_pending(limit=batch, test_only=not enabled)
        if not pending:
            return

        for row in pending:
            if self._stop.is_set():
                break
            with self._send_lock:
                with self._lock:
                    if not self._enabled:
                        if not self._in_test_mode():
                            break
                        if row["mode"] == Mode.PRODUCT.value:
                            continue
                self._dispatch(row, lcpmt, apiky)

    def _dispatch(self, row: dict, lcpmt: str, apiky: str) -> None:
        rid = row["record_id"]

        # ── 신선도 게이트 ──
        # SHAI = 공정시각 ±5초 벗어나면 거절. 묵은 record (네트워크 끊김/공정 시작 전
        # 측정 등) 는 POST 무의미 + 거절 폭주 → 송신 안 하고 skip.
        if self._max_age > 0:
            ts_iso = row.get("photo_ended_at") or row.get("created_at") or ""
            try:
                rec_ts = datetime.fromisoformat(ts_iso)
                age = (datetime.now() - rec_ts).total_seconds()
            except (TypeError, ValueError):
                age = None
            if age is not None and age > self._max_age:
                self._store.update_shai_result(
                    rid, status="skipped",
                    response=f"stale: age={age:.1f}s > max={self._max_age:.1f}s",
                    sent_at=datetime.now(),
                )
                with self._lock:
                    self._skipped_stale += 1
                logger.info(
                    "SHAI skip(stale) rid=%s age=%.1fs > %.1fs",
                    rid, age, self._max_age,
                )
                return

        try:
            payload = build_payload_from_row(row, lcpmt_no=lcpmt, apiky_nm=apiky)
        except ValueError as exc:
            # msrmt_vl 빈값 등 — 영구 skipped 처리
            self._store.update_shai_result(
                rid, status="skipped", response=f"payload error: {exc}",
                sent_at=datetime.now(),
            )
            return

        result = self._client.send_infra_receive(payload)

        # apiky_nm 평문 저장 회피 — 마스킹
        masked = {**payload}
        if "apiky_nm" in masked and len(masked["apiky_nm"]) > 12:
            v = masked["apiky_nm"]
            masked["apiky_nm"] = v[:6] + "..." + v[-4:]

        self._store.update_shai_result(
            rid,
            status="sent" if result.ok else "failed",
            code=result.code,
            response=result.response_text[:500],
            shai_data_no=result.infra_data_no,
            procs_data_no=result.procs_data_no,
            sent_at=datetime.now(),
        )

        with self._lock:
            if result.ok:
                self._sent_count += 1
                self._last_error = ""
            else:
                self._failed_count += 1
                self._last_error = f"code={result.code}: {result.response_text[:200]}"

        if result.ok:
            logger.info(
                "SHAI 200 rid=%s data_no=%s procs=%s",
                rid, result.infra_data_no, result.procs_data_no,
            )
        else:
            logger.warning(
                "SHAI 실패 rid=%s code=%s: %s",
                rid, result.code, result.response_text[:200],
            )
