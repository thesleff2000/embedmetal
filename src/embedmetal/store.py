"""store — SQLite 영속화 (3번 레이어).

설계 (testversion db.py 패턴 차용):
    - 1 DB 파일, WAL 모드 (동시 read/write lock contention 최소화)
    - 1 connection 재사용 (sqlite3 = thread-safe with check_same_thread=False)
    - 모든 쓰기/읽기 = Lock 으로 직렬화 (sqlite3 connection 동시 사용 안전성)
    - prepared statement = sqlite3 자동 (? 플레이스홀더)

테이블 1개 (`records`):
    record_id TEXT PK
    infra_id, category, anomaly_kind, mode, product_id
    msrmt_vl, ccp_type_cd, limit_crtr_artcl_cd, prdct_yn, check_type
    photo_started_at, photo_ended_at, photo_duration_ms
    siren_started_at, match_delay_ms
    should_send_shai (0/1)
    shai_status (pending / sent / failed / skipped)
    shai_code, shai_response, shai_data_no, procs_data_no, sent_at
    created_at

인덱스:
    idx_records_created_at — 시간순 조회
    idx_records_shai_status — upload worker 의 'pending' polling
    idx_records_category — UI 통계

shai_status 초기값:
    should_send_shai=True  → 'pending'
    should_send_shai=False → 'skipped' (ANOMALY 등)
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .record import Mode, Record, RecordCategory


logger = logging.getLogger(__name__)


CREATE_SQL = """
CREATE TABLE IF NOT EXISTS records (
    record_id TEXT PRIMARY KEY,
    infra_id TEXT NOT NULL,
    category TEXT NOT NULL,
    anomaly_kind TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL,
    product_id TEXT NOT NULL DEFAULT '',
    msrmt_vl TEXT NOT NULL DEFAULT '',
    ccp_type_cd TEXT NOT NULL,
    limit_crtr_artcl_cd TEXT NOT NULL,
    prdct_yn TEXT NOT NULL,
    check_type TEXT NOT NULL,
    photo_started_at TEXT NOT NULL,
    photo_ended_at TEXT NOT NULL,
    photo_duration_ms REAL NOT NULL,
    siren_started_at TEXT,
    match_delay_ms REAL NOT NULL DEFAULT 0,
    should_send_shai INTEGER NOT NULL DEFAULT 1,
    shai_status TEXT NOT NULL DEFAULT 'pending',
    shai_code INTEGER,
    shai_response TEXT,
    shai_data_no TEXT,
    procs_data_no TEXT,
    sent_at TEXT,
    created_at TEXT NOT NULL
);
"""

INDEX_SQLS = [
    "CREATE INDEX IF NOT EXISTS idx_records_created_at ON records(created_at);",
    "CREATE INDEX IF NOT EXISTS idx_records_shai_status ON records(shai_status);",
    "CREATE INDEX IF NOT EXISTS idx_records_category ON records(category);",
]


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="microseconds") if dt is not None else None


class SqliteStore:
    """thread-safe SQLite wrapper.

    Args:
        db_path: DB 파일 경로. 부모 디렉토리 자동 생성.
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            str(self._db_path),
            check_same_thread=False,
            isolation_level=None,  # autocommit; 명시 BEGIN/COMMIT 사용
        )
        self._conn.row_factory = sqlite3.Row
        # WAL + 일반 pragmas
        cur = self._conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")  # WAL 에서 안전 + 성능
        cur.execute("PRAGMA temp_store=MEMORY;")
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.execute(CREATE_SQL)
        for sql in INDEX_SQLS:
            cur.execute(sql)
        cur.close()
        logger.info("SqliteStore 시작 path=%s", self._db_path)

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                logger.exception("SqliteStore close 예외")

    # ── 쓰기 ──────────────────────────────────────────────
    def insert(self, record: Record) -> None:
        """Record 1개 insert.

        shai_status 초기값:
            should_send_shai=True  → 'pending'
            should_send_shai=False → 'skipped'
        """
        initial_status = "pending" if record.should_send_shai else "skipped"
        sql = """
        INSERT INTO records (
            record_id, infra_id, category, anomaly_kind, mode, product_id,
            msrmt_vl, ccp_type_cd, limit_crtr_artcl_cd, prdct_yn, check_type,
            photo_started_at, photo_ended_at, photo_duration_ms,
            siren_started_at, match_delay_ms,
            should_send_shai, shai_status, created_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?,
            ?, ?, ?
        );
        """
        params = (
            record.record_id,
            record.infra_id,
            record.category.value,
            record.anomaly_kind,
            record.mode.value,
            record.product_id,
            record.msrmt_vl,
            record.ccp_type_cd,
            record.limit_crtr_artcl_cd,
            record.prdct_yn,
            record.check_type,
            _iso(record.photo_started_at),
            _iso(record.photo_ended_at),
            record.photo_duration_ms,
            _iso(record.siren_started_at),
            record.match_delay_ms,
            1 if record.should_send_shai else 0,
            initial_status,
            _iso(record.created_at or datetime.now()),
        )
        with self._lock:
            self._conn.execute(sql, params)

    def update_shai_result(
        self,
        record_id: str,
        *,
        status: str,
        code: int | None = None,
        response: str | None = None,
        shai_data_no: str | None = None,
        procs_data_no: str | None = None,
        sent_at: datetime | None = None,
    ) -> None:
        """SHAI 송신 결과 update (upload worker 가 호출)."""
        sql = """
        UPDATE records SET
            shai_status = ?,
            shai_code = ?,
            shai_response = ?,
            shai_data_no = ?,
            procs_data_no = ?,
            sent_at = ?
        WHERE record_id = ?;
        """
        with self._lock:
            self._conn.execute(sql, (
                status, code, response, shai_data_no, procs_data_no,
                _iso(sent_at), record_id,
            ))

    # ── 조회 ──────────────────────────────────────────────
    def list_recent(self, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        sql = """
        SELECT * FROM records
        ORDER BY created_at DESC, rowid DESC
        LIMIT ? OFFSET ?;
        """
        with self._lock:
            rows = self._conn.execute(sql, (int(limit), int(offset))).fetchall()
        return [dict(r) for r in rows]

    def list_pending(self, limit: int = 100, *, test_only: bool = False) -> list[dict[str, Any]]:
        """SHAI 미송신 (재시도 큐). upload worker 가 polling."""
        mode_filter = "AND mode <> ?" if test_only else ""
        params = (Mode.PRODUCT.value, int(limit)) if test_only else (int(limit),)
        sql = f"""
        SELECT * FROM records
        WHERE shai_status = 'pending' AND should_send_shai = 1
        {mode_filter}
        ORDER BY created_at ASC
        LIMIT ?;
        """
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def count_by_category(
        self, *, after: datetime | None = None, mode: str | None = None,
    ) -> dict[str, int]:
        """category 별 row 수.

        after: created_at >= after 만 (UI 리셋 기준).
        mode: 정확히 그 mode 만 (예: 'PRODUCT' = 운영 카운터).
              None = 전체.
        """
        conds: list[str] = []
        params: list = []
        if after is not None:
            conds.append("created_at >= ?")
            params.append(_iso(after))
        if mode is not None:
            conds.append("mode = ?")
            params.append(mode)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        sql = f"SELECT category, COUNT(*) AS n FROM records{where} GROUP BY category;"
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        result = {c.value: 0 for c in RecordCategory}
        for r in rows:
            result[r["category"]] = r["n"]
        return result

    def count_test_by_mode(
        self, *, after: datetime | None = None,
    ) -> dict[str, dict[str, int]]:
        """TEST_* mode 별 category 집계. 시편검사 카운터용.

        반환: {mode: {DETECT: n, NO_DETECT: n, ANOMALY: n}}
              after 주어지면 created_at >= after 만 (시편검사 세션 리셋 기준).
        """
        conds = ["mode LIKE 'TEST%'"]
        params: list = []
        if after is not None:
            conds.append("created_at >= ?")
            params.append(_iso(after))
        where = " WHERE " + " AND ".join(conds)
        sql = (
            f"SELECT mode, category, COUNT(*) AS n FROM records{where} "
            "GROUP BY mode, category;"
        )
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        result: dict[str, dict[str, int]] = {}
        for r in rows:
            m = r["mode"]
            result.setdefault(m, {c.value: 0 for c in RecordCategory})
            result[m][r["category"]] = r["n"]
        return result

    def count_by_shai_status(self) -> dict[str, int]:
        sql = """
        SELECT shai_status, COUNT(*) AS n FROM records GROUP BY shai_status;
        """
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return {r["shai_status"]: r["n"] for r in rows}
