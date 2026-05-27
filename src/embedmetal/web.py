"""web — 패널 스타일 Web UI (모든다해 사 검출기 터치 패널 참고).

페이지 구성:
    GET  /                — 메인 (제품 정보 + 모드 hero + 카운터 + 시편 모드 선택 + DEMO)
    GET  /records         — 조회 (최근 20건 + SHAI 통계)
    GET  /time            — 시간 (현재 / 카운터 기준 / 상태)
    POST /mode            — 시편 mode 변경
    POST /product         — product_id + product_name 변경
    POST /run             — running=True (측정 활성)
    POST /halt            — running=False (측정 정지)
    POST /reset_counters  — 카운터 리셋 (counter_reset_at = now)
    POST /inject          — DEMO 가짜 record 주입 (show_inject=True 일 때만)
    GET  /api/state       — JSON
    GET  /api/records     — JSON

설계 원칙:
    - stdlib 만. JS 없음. 폼 POST + 페이지 redirect + 일반 링크 네비.
    - 5 사이드바 버튼 = 모든 페이지 공통. 현재 페이지 active 강조.
    - 모바일 = 사이드바 하단 sticky 가로 바.
"""

from __future__ import annotations

import html
import json
import logging
import threading
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

from .config import ConfigManager
from .record import (
    CCP_TYPE_CD,
    CHECK_TYPE,
    MODE_MAPPING,
    AnomalyKind,
    Mode,
    Record,
    RecordCategory,
)
from .state import RuntimeState, StateSnapshot
from .store import SqliteStore
from .upload import UploadWorker


logger = logging.getLogger(__name__)


# mode 한글 라벨 — UI 표시용. enum 값은 영문 그대로 (SHAI 송신용).
# Fe = 철 (자성체) / SUS = 스테인레스 (비자성체). 검출기 업계 표준 약어 사용.
MODE_LABELS: dict[Mode, str] = {
    Mode.PRODUCT:          "운영 · 제품",
    Mode.TEST_FE:          "TEST · Fe",
    Mode.TEST_SUS:         "TEST · SUS",
    Mode.TEST_PRODUCT:     "TEST · 제품",
    Mode.TEST_PRODUCT_FE:  "TEST · 제품 + Fe",
    Mode.TEST_PRODUCT_SUS: "TEST · 제품 + SUS",
}


# ──────────────────────────────────────────────────────────
# CSS — 모바일 우선. 사이드바 = 항상 position: fixed.
#   기본 (좁은 폭): 화면 하단 가로 바.
#   넓은 폭 (>= 900px): 화면 오른쪽 세로 바.
# ──────────────────────────────────────────────────────────
_PAGE_CSS = """
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Malgun Gothic", "Apple SD Gothic Neo", sans-serif;
  background: #1f2733; color: #1a1a1a;
  min-height: 100vh;
  /* 모바일 기본: 하단 sticky 사이드바 공간 */
  padding-bottom: 76px;
}
.layout {
  max-width: 900px; margin: 0 auto; padding: 1rem;
}
@media (min-width: 900px) {
  body { padding-bottom: 0; padding-right: 180px; }
}

/* 헤더 */
.header {
  background: #2c3a4d; color: #fff; border-radius: 10px;
  padding: .9rem 1.2rem;
  display: flex; flex-wrap: wrap; align-items: center; gap: 1rem;
}
.header .field { display: flex; align-items: center; gap: .5rem; }
.header .field label { font-size: .85rem; color: #aab; }
.header .field input {
  font-size: 1rem; padding: .35rem .6rem; border: 0; border-radius: 5px;
  width: 130px; background: #fff;
}
.header .field input:focus { outline: 2px solid #4a90e2; }
.header .save-btn {
  font-size: .85rem; padding: .35rem .8rem; border: 0;
  background: #4a90e2; color: #fff; border-radius: 5px; cursor: pointer;
}
.header .save-btn:hover { background: #357abd; }
.status-pill {
  margin-left: auto;
  padding: .35rem .8rem; border-radius: 999px;
  font-size: .85rem; font-weight: 600;
}
.status-pill.run { background: #2ecc71; color: #fff; }
.status-pill.halt { background: #e74c3c; color: #fff; }

/* 메인 그리드 */
.main { display: grid; gap: 1rem; }

/* 모드 hero */
.mode-hero {
  background: #fff; border-radius: 10px; padding: 1.5rem;
  text-align: center; border: 1px solid #d8dde6;
}
.mode-hero .label { font-size: .9rem; color: #888; }
.mode-hero .value {
  font-size: 2.4rem; font-weight: 700; color: #2c3a4d; margin: .3rem 0;
  word-break: keep-all;
}
.mode-hero .ccp {
  font-size: .85rem; color: #4a90e2; font-family: monospace;
}

/* 카운터 */
.counters { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }
.counter-card {
  background: #fff; border-radius: 10px; padding: 1.1rem;
  text-align: center; border: 1px solid #d8dde6; position: relative;
}
.counter-card .label { font-size: .9rem; color: #666; }
.counter-card .num {
  font-size: 2.8rem; font-weight: 700; line-height: 1; margin: .4rem 0;
}
.counter-card.good .num { color: #27ae60; }
.counter-card.bad .num { color: #c0392b; }
.counter-card .reset-form {
  position: absolute; top: .6rem; right: .6rem;
}
.counter-card .reset-btn {
  font-size: .75rem; padding: .2rem .5rem;
  border: 1px solid #ccc; background: #f5f5f5;
  cursor: pointer; border-radius: 4px;
}
.counter-card .reset-btn:hover { background: #e8e8e8; }
.counter-card .since {
  font-size: .7rem; color: #999; margin-top: .3rem;
}

/* 사이드바 — 항상 position: fixed.
   기본 = 하단 가로. 넓은 폭 = 우측 세로. */
.sidebar {
  position: fixed; bottom: 0; left: 0; right: 0;
  display: flex; flex-direction: row;
  background: #1f2733; padding: .4rem; gap: .3rem;
  border-top: 2px solid #444; z-index: 100;
}
.sidebar form { display: contents; }
.panel-btn {
  flex: 1;
  display: flex; align-items: center; justify-content: center;
  text-decoration: none; color: #fff; background: #4a90e2;
  font-size: .8rem; font-weight: 700;
  padding: .55rem .15rem; border-radius: 6px; border: 0;
  cursor: pointer; min-height: 52px;
  box-shadow: 0 2px 5px rgba(0,0,0,.25);
  transition: transform .05s, background .1s;
}
.panel-btn:hover { background: #357abd; }
.panel-btn:active { transform: translateY(1px); }
.panel-btn.run { background: #27ae60; }
.panel-btn.run:hover { background: #1f8b4d; }
.panel-btn.halt { background: #c0392b; }
.panel-btn.halt:hover { background: #962d22; }
.panel-btn.active {
  background: #fff; color: #2c3a4d;
  outline: 3px solid #4a90e2; outline-offset: -3px;
}
@media (min-width: 900px) {
  .sidebar {
    top: 0; bottom: 0; left: auto; right: 0;
    width: 170px;
    flex-direction: column;
    padding: 1rem .6rem;
    border-top: 0; border-left: 2px solid #444;
    justify-content: flex-start; gap: .55rem;
  }
  .panel-btn {
    min-height: 64px;
    font-size: 1.05rem;
    padding: 1rem .3rem;
    border-radius: 8px;
  }
}

/* 섹션 카드 */
.section {
  background: #fff; border-radius: 10px; padding: 1.2rem;
  border: 1px solid #d8dde6;
}
.section h2 {
  margin: 0 0 .8rem; font-size: 1.05rem; color: #2c3a4d;
  padding-bottom: .4rem; border-bottom: 2px solid #eef;
}

/* mode 선택 그리드 */
.mode-grid {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: .5rem;
}
.mode-btn {
  font-size: .95rem; padding: 1rem .4rem; border: 2px solid #d0d6e0;
  background: #fff; cursor: pointer; border-radius: 8px;
  font-weight: 600; transition: .1s; color: #2c3a4d;
}
.mode-btn:hover { background: #eef3fb; }
.mode-btn.active {
  background: #4a90e2; color: #fff; border-color: #4a90e2;
}

/* records 표 */
table { width: 100%; border-collapse: collapse; font-size: .85rem; }
th {
  background: #f1f4f9; padding: .4rem .5rem;
  text-align: left; border-bottom: 2px solid #d8dde6; font-weight: 600;
}
td { padding: .35rem .5rem; border-bottom: 1px solid #eef; }
tr.detect td:nth-child(2) { color: #c0392b; font-weight: 600; }
tr.no-detect td:nth-child(2) { color: #27ae60; }
tr.anomaly td:nth-child(2) { color: #e67e22; font-weight: 600; }
.empty-row td { text-align: center; color: #999; padding: 1rem; }
.shai-stats {
  display: flex; flex-wrap: wrap; gap: .4rem;
  margin-top: .8rem; font-size: .85rem;
}
.shai-stats > span {
  background: #f1f4f9; padding: .3rem .6rem; border-radius: 4px;
}

/* 시간 페이지 */
.time-grid {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: .8rem;
}
.time-card {
  background: #f7f9fc; padding: 1rem; border-radius: 8px;
}
.time-card .label { font-size: .85rem; color: #666; }
.time-card .value {
  font-size: 1.4rem; font-weight: 700; color: #2c3a4d;
  margin-top: .3rem; font-family: monospace;
}

/* DEMO inject */
.demo-row { display: flex; flex-wrap: wrap; gap: .5rem; }
.demo-row button {
  padding: .6rem 1rem; cursor: pointer; border-radius: 6px;
  border: 1px solid #aaa; background: #fff; font-size: .9rem;
}
.demo-row button:hover { background: #f0f0f0; }

.footer { text-align: center; color: #99a; font-size: .8rem; margin-top: 1.5rem; }
"""


# ──────────────────────────────────────────────────────────
# 공통 레이아웃 (헤더 + 본문 + 사이드바)
# ──────────────────────────────────────────────────────────
def _render_header(snap: StateSnapshot) -> str:
    """헤더 — 제품 정보 + 측정 상태 pill. 모든 페이지 공통."""
    status_cls = "run" if snap.running else "halt"
    status_text = "가동중" if snap.running else "정지"
    return f"""
<form class="header" method="post" action="/product">
  <div class="field">
    <label>제품번호</label>
    <input name="product_id" value="{html.escape(snap.product_id)}" placeholder="P001" autocomplete="off">
  </div>
  <div class="field">
    <label>제품명</label>
    <input name="product_name" value="{html.escape(snap.product_name)}" placeholder="설탕 등" autocomplete="off">
  </div>
  <button class="save-btn" type="submit">저장</button>
  <span class="status-pill {status_cls}" id="status-pill">{status_text}</span>
</form>"""


def _render_sidebar(active: str) -> str:
    """사이드바 — 6 액션 버튼. active = 현재 페이지 (main/records/comm/time)."""
    def cls(name: str, extra: str = "") -> str:
        c = "panel-btn"
        if extra:
            c += f" {extra}"
        if name == active:
            c += " active"
        return c
    return f"""
<div class="sidebar">
  <form method="post" action="/run"><button class="{cls('run', 'run')}" type="submit">가동</button></form>
  <a class="{cls('records')}" href="/records">조회</a>
  <a class="{cls('test')}" href="/test">시편검사</a>
  <a class="{cls('comm')}" href="/comm">통신</a>
  <a class="{cls('time')}" href="/time">시간</a>
  <form method="post" action="/halt"><button class="{cls('halt', 'halt')}" type="submit">해제</button></form>
</div>"""


def _render_layout(
    *, title: str, content: str, snap: StateSnapshot, active: str,
) -> str:
    """페이지 외각 = 헤더 + 본문 + (외부) 사이드바.

    사이드바는 .layout 밖에 둠 — position: fixed 동작 보장 + 항상 viewport 기준.
    """
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>{_PAGE_CSS}</style>
</head>
<body>
<div class="layout">
  <div class="main">
    {_render_header(snap)}
    {content}
    <p class="footer">embedmetal · 새로고침 = 최신 상태</p>
  </div>
</div>
{_render_sidebar(active)}
</body>
</html>
"""


# ──────────────────────────────────────────────────────────
# 페이지별 본문
# ──────────────────────────────────────────────────────────
def _render_main(
    state: RuntimeState, store: SqliteStore, *, show_inject: bool,
) -> str:
    """메인 — 운영(PRODUCT) 전용. 정상/불량 = mode='PRODUCT' 만 집계.

    TEST 모드면 자동으로 /test 안내 (메인은 운영 화면 고정).
    """
    snap = state.snapshot()
    reset_at = snap.counter_reset_at
    cats = store.count_by_category(after=reset_at, mode="PRODUCT")
    in_test = snap.mode != Mode.PRODUCT
    reset_str = reset_at.strftime("%Y-%m-%d %H:%M:%S")

    inject_html = ""
    if show_inject:
        inject_html = (
            '<div class="section" id="demo">'
            '<h2>DEMO 가짜 record 주입 '
            '<small style="font-weight:normal;color:#999">'
            '(GPIO 없는 환경 시연용 · 현재 mode 로 주입)</small></h2>'
            '<div class="demo-row">'
            '<form method="post" action="/inject">'
            '<input type="hidden" name="kind" value="DETECT">'
            '<button type="submit">DETECT 1개</button></form>'
            '<form method="post" action="/inject">'
            '<input type="hidden" name="kind" value="NO_DETECT">'
            '<button type="submit">NO_DETECT 1개</button></form>'
            '<form method="post" action="/inject">'
            '<input type="hidden" name="kind" value="STUCK">'
            '<button type="submit">STUCK 1개</button></form>'
            '</div></div>'
        )

    test_banner = ""
    if in_test:
        test_banner = (
            '<div class="section" style="border:2px solid #e67e22;background:#fff7ef">'
            f'<h2 style="color:#e67e22">⚠ 현재 시편검사 모드: '
            f'{html.escape(MODE_LABELS[snap.mode])}</h2>'
            '<p style="margin:.3rem 0 .8rem">메인 카운터는 운영(제품) 전용. '
            '시편검사 진행/종료는 시편검사 화면에서.</p>'
            '<a class="panel-btn" style="display:inline-flex;max-width:240px" '
            'href="/test">시편검사 화면으로</a>'
            '</div>'
        )

    return f"""
<!-- 운영 헤더 + test 토글 -->
<div class="section" style="display:flex;align-items:center;justify-content:space-between;gap:1rem;flex-wrap:wrap">
  <div>
    <div class="label" style="color:#888;font-size:.9rem">현재</div>
    <div style="font-size:1.6rem;font-weight:700;color:#2c3a4d">검출 (운영) 모드</div>
    <div class="ccp" style="font-size:.8rem;color:#4a90e2;font-family:monospace">CCP {html.escape(CCP_TYPE_CD)} · CD000 · prdct_yn=Y</div>
  </div>
  <a class="panel-btn" style="max-width:200px;background:#e67e22" href="/test">test 모드</a>
</div>

{test_banner}

<!-- 운영 카운터 (PRODUCT 만) -->
<div class="counters">
  <div class="counter-card good">
    <form class="reset-form" method="post" action="/reset_counters">
      <button class="reset-btn" type="submit">리셋</button>
    </form>
    <div class="label">정상수량 (운영)</div>
    <div class="num" id="count-good">{cats.get("NO_DETECT", 0)}</div>
    <div class="since">기준 {html.escape(reset_str)}</div>
  </div>
  <div class="counter-card bad">
    <form class="reset-form" method="post" action="/reset_counters">
      <button class="reset-btn" type="submit">리셋</button>
    </form>
    <div class="label">불량수량 (운영·검출)</div>
    <div class="num" id="count-bad">{cats.get("DETECT", 0)}</div>
    <div class="since">기준 {html.escape(reset_str)}</div>
  </div>
</div>

<script>
async function refreshState() {{
  try {{
    const r = await fetch('/api/state', {{cache: 'no-store'}});
    if (!r.ok) return;
    const s = await r.json();
    const c = s.product_counts_since_reset || {{}};
    const cg = document.getElementById('count-good');
    const cb = document.getElementById('count-bad');
    const sp = document.getElementById('status-pill');
    if (cg) cg.textContent = c.NO_DETECT || 0;
    if (cb) cb.textContent = c.DETECT || 0;
    if (sp) {{
      sp.textContent = s.running ? '가동중' : '정지';
      sp.className = 'status-pill ' + (s.running ? 'run' : 'halt');
    }}
  }} catch (e) {{}}
}}
setInterval(refreshState, 2000);
</script>

{inject_html}
"""


# 시편별 정상 판정: True = 검출이 정상 / False = 비검출이 정상 (제품).
_TEST_DETECT_IS_PASS: dict[Mode, bool] = {
    Mode.TEST_FE: True,
    Mode.TEST_SUS: True,
    Mode.TEST_PRODUCT: False,        # 순수 제품 = 금속 없어야 정상. 검출=에러
    Mode.TEST_PRODUCT_FE: True,
    Mode.TEST_PRODUCT_SUS: True,
}


def _render_test_page(state: RuntimeState, store: SqliteStore) -> str:
    """시편검사 페이지 — 5 시편 버튼 + 시편별 검출/비검출 + 정상/에러 판정."""
    snap = state.snapshot()
    cur = snap.mode
    reset_at = snap.counter_reset_at
    test_counts = store.count_test_by_mode(after=reset_at)
    in_test = cur != Mode.PRODUCT

    # 5 시편 버튼
    btns = []
    for m, det_pass in _TEST_DETECT_IS_PASS.items():
        active = " active" if m == cur else ""
        cd = MODE_MAPPING[m].limit_crtr_artcl_cd
        rule = "검출=정상" if det_pass else "비검출=정상 (검출=에러)"
        btns.append(
            f'<form method="post" action="/mode" style="display:contents">'
            f'<input type="hidden" name="mode" value="{html.escape(m.value)}">'
            f'<button class="mode-btn{active}" type="submit">'
            f'{html.escape(MODE_LABELS[m])}<br>'
            f'<small style="font-weight:normal">{html.escape(cd)} · {rule}</small>'
            f'</button></form>'
        )

    # 시편별 카운터 박스
    boxes = []
    for m, det_pass in _TEST_DETECT_IS_PASS.items():
        c = test_counts.get(m.value, {})
        det = c.get("DETECT", 0)
        nod = c.get("NO_DETECT", 0)
        if det_pass:
            pass_n, pass_lbl = det, "검출(정상)"
            fail_n, fail_lbl = nod, "비검출(검출기 이상)"
        else:
            pass_n, pass_lbl = nod, "비검출(정상)"
            fail_n, fail_lbl = det, "검출(에러)"
        hi = " style=\"outline:3px solid #4a90e2\"" if m == cur else ""
        boxes.append(
            f'<div class="counter-card"{hi}>'
            f'<div class="label">{html.escape(MODE_LABELS[m])} · {MODE_MAPPING[m].limit_crtr_artcl_cd}</div>'
            f'<div style="display:flex;gap:1rem;justify-content:center;margin:.5rem 0">'
            f'<div><div style="font-size:1.8rem;font-weight:700;color:#27ae60">{pass_n}</div>'
            f'<div style="font-size:.75rem;color:#666">{pass_lbl}</div></div>'
            f'<div><div style="font-size:1.8rem;font-weight:700;color:#c0392b">{fail_n}</div>'
            f'<div style="font-size:.75rem;color:#666">{fail_lbl}</div></div>'
            f'</div></div>'
        )

    toggle_btn = (
        '<form method="post" action="/mode">'
        '<input type="hidden" name="mode" value="PRODUCT">'
        '<button class="panel-btn run" style="max-width:240px" type="submit">검출 모드</button>'
        '</form>'
        if in_test else
        '<a class="panel-btn" style="max-width:240px;background:#888" href="/">메인 (운영)</a>'
    )

    cur_label = MODE_LABELS[cur] if in_test else "운영 중 (시편 미선택)"

    return f"""
<div class="section" style="display:flex;align-items:center;justify-content:space-between;gap:1rem;flex-wrap:wrap">
  <div>
    <div class="label" style="color:#888;font-size:.9rem">현재 시편검사</div>
    <div style="font-size:1.5rem;font-weight:700;color:#e67e22">{html.escape(cur_label)}</div>
  </div>
  {toggle_btn}
</div>

<div class="section">
  <h2>시편 선택 (버튼 누른 후 시편 통과)</h2>
  <div class="mode-grid">{''.join(btns)}</div>
  <p style="margin-top:.8rem;font-size:.8rem;color:#999">
    공정 시작/종료 = SmartHACCP 사이트에서 운영자 직접. 시편 통과분은 해당 코드로 SHAI 송신.
  </p>
</div>

<div class="section">
  <h2>시편별 카운터</h2>
  <div class="counters" style="grid-template-columns:repeat(auto-fit,minmax(200px,1fr))">
    {''.join(boxes)}
  </div>
  <form class="reset-form" method="post" action="/reset_counters" style="position:static;margin-top:.8rem">
    <button class="reset-btn" type="submit">시편 카운터 리셋</button>
  </form>
</div>

<script>
setInterval(function(){{ location.reload(); }}, 3000);
</script>
"""


def _render_records_page(state: RuntimeState, store: SqliteStore) -> str:
    """조회 페이지 — 최근 20건 + SHAI 통계."""
    snap = state.snapshot()
    recent = store.list_recent(limit=20)
    shai = store.count_by_shai_status()
    cats_total = store.count_by_category()

    rows = []
    for r in recent:
        cat = r["category"]
        row_cls = {
            "DETECT": "detect", "NO_DETECT": "no-detect", "ANOMALY": "anomaly",
        }.get(cat, "")
        siren_part = (
            f"{r['match_delay_ms']:.0f}ms"
            if r.get("siren_started_at") else "-"
        )
        anomaly_part = f" ({r['anomaly_kind']})" if r.get("anomaly_kind") else ""
        rows.append(
            f'<tr class="{row_cls}">'
            f'<td>{html.escape(r["created_at"][11:23])}</td>'
            f'<td>{html.escape(cat)}{html.escape(anomaly_part)}</td>'
            f'<td>{html.escape(r["mode"])}</td>'
            f'<td>{html.escape(r["limit_crtr_artcl_cd"])}</td>'
            f'<td>{html.escape(r["msrmt_vl"] or "-")}</td>'
            f'<td>{r["photo_duration_ms"]:.0f}</td>'
            f'<td>{html.escape(siren_part)}</td>'
            f'<td>{html.escape(r["shai_status"])}</td>'
            f'</tr>'
        )
    rows_html = "\n".join(rows) if rows else (
        '<tr class="empty-row"><td colspan="8">아직 record 없음</td></tr>'
    )

    return f"""
<div class="section">
  <h2>조회 · 최근 20건</h2>
  <table>
    <thead><tr>
      <th>시각</th><th>category</th><th>mode</th><th>cd</th>
      <th>msrmt</th><th>dur(ms)</th><th>delay</th><th>shai</th>
    </tr></thead>
    <tbody>{rows_html}</tbody>
  </table>
  <div class="shai-stats">
    <span>SHAI 대기 <strong>{shai.get("pending", 0)}</strong></span>
    <span>송신 <strong>{shai.get("sent", 0)}</strong></span>
    <span>실패 <strong>{shai.get("failed", 0)}</strong></span>
    <span>제외 <strong>{shai.get("skipped", 0)}</strong></span>
    <span>전체 DETECT <strong>{cats_total.get("DETECT", 0)}</strong></span>
    <span>전체 NO_DETECT <strong>{cats_total.get("NO_DETECT", 0)}</strong></span>
    <span>전체 ANOMALY <strong>{cats_total.get("ANOMALY", 0)}</strong></span>
  </div>
</div>
"""


def _render_time_page(state: RuntimeState, store: SqliteStore) -> str:
    """시간 페이지 — 현재 시각, 카운터 기준, 측정 상태, 최근 record 시각."""
    snap = state.snapshot()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    reset_str = snap.counter_reset_at.strftime("%Y-%m-%d %H:%M:%S")
    status_text = "가동중" if snap.running else "정지"

    recent = store.list_recent(limit=1)
    last_str = recent[0]["created_at"][:19].replace("T", " ") if recent else "(없음)"

    return f"""
<div class="section">
  <h2>시간 정보</h2>
  <div class="time-grid">
    <div class="time-card">
      <div class="label">현재 시각</div>
      <div class="value">{html.escape(now_str)}</div>
    </div>
    <div class="time-card">
      <div class="label">카운터 기준 시각</div>
      <div class="value">{html.escape(reset_str)}</div>
    </div>
    <div class="time-card">
      <div class="label">측정 상태</div>
      <div class="value">{html.escape(status_text)}</div>
    </div>
    <div class="time-card">
      <div class="label">마지막 record</div>
      <div class="value">{html.escape(last_str)}</div>
    </div>
  </div>
</div>
"""


def _render_comm_page(
    config_mgr: ConfigManager,
    upload_worker: UploadWorker | None,
) -> str:
    """통신 페이지 — 시스템 (infra_id 등) + SHAI 인증 설정 + worker 상태.

    저장 = config.json 갱신 + listener 호출 (worker reconfigure, processor.set_infra_id 등).
    apiky_nm 평문 표시 X (마스킹). 변경하려면 새 값 입력.
    """
    app_cfg = config_mgr.get()
    cfg = app_cfg.shai
    masked_apiky = ""
    if cfg.apiky_nm:
        if len(cfg.apiky_nm) > 8:
            masked_apiky = cfg.apiky_nm[:4] + "..." + cfg.apiky_nm[-4:]
        else:
            masked_apiky = "•" * len(cfg.apiky_nm)

    enabled_checked = "checked" if cfg.enabled else ""

    worker_status_html = ""
    if upload_worker is not None:
        st = upload_worker.status()
        running_color = "#27ae60" if st["running"] else "#c0392b"
        last_err = html.escape(str(st.get("last_error") or "(없음)"))
        worker_status_html = f"""
<div class="section">
  <h2>송신 worker 상태</h2>
  <div class="time-grid">
    <div class="time-card"><div class="label">worker thread</div>
      <div class="value" style="color:{running_color}">{'실행 중' if st['running'] else '정지'}</div></div>
    <div class="time-card"><div class="label">활성 (enabled)</div>
      <div class="value">{'ON' if st['enabled'] else 'OFF'}</div></div>
    <div class="time-card"><div class="label">SHAI 송신 성공</div>
      <div class="value" style="color:#27ae60">{st['sent_count']}</div></div>
    <div class="time-card"><div class="label">실패</div>
      <div class="value" style="color:#c0392b">{st['failed_count']}</div></div>
    <div class="time-card"><div class="label">stale skip</div>
      <div class="value" style="color:#e67e22">{st.get('skipped_stale', 0)}</div></div>
  </div>
  <p style="margin-top:.8rem;font-size:.85rem;color:#666">
    polling {st['poll_interval_sec']}s · batch {st['batch_size']} ·
    신선도 한계 {st.get('max_record_age_sec', '?')}s · 최근 에러: {last_err}
  </p>
</div>
"""

    system_html = f"""
<div class="section">
  <h2>시스템 설정</h2>
  <p style="font-size:.85rem;color:#666;margin:.3rem 0 1rem">
    공정 번호 (infra_id) 등 검출기 식별값. 변경 즉시 적용.
  </p>
  <form method="post" action="/system">
    <div style="display:grid;grid-template-columns:160px 1fr;gap:.6rem;align-items:center">
      <label>공정 번호 (infra_id)</label>
      <input name="infra_id" value="{html.escape(app_cfg.infra_id)}" placeholder="CD01" style="padding:.4rem;border:1px solid #ccc;border-radius:4px;width:160px">
      <div></div>
      <div>
        <button type="submit" style="padding:.7rem 1.5rem;font-size:1rem;background:#4a90e2;color:#fff;border:0;border-radius:6px;cursor:pointer;font-weight:700">저장 + 적용</button>
      </div>
    </div>
  </form>
  <p style="margin-top:.8rem;font-size:.8rem;color:#999">
    참고 — config.json 에 저장됨. <strong>pipeline_test 가 별 프로세스로 실행 중이면 측정 재시작 필요</strong>.
    pin 번호 / pull 등 GPIO 설정은 CLI 인자로만 수정 (추후 UI 확장 예정).
  </p>
</div>
"""

    return system_html + f"""
<div class="section">
  <h2>SHAI HACCP 통신 설정</h2>
  <p style="font-size:.85rem;color:#666;margin:.3rem 0 1rem">
    인증 정보 = 운영자 SHAI 발급. 빈 값으로 두면 송신 자동 비활성.
  </p>
  <form method="post" action="/comm">
    <div style="display:grid;grid-template-columns:160px 1fr;gap:.6rem;align-items:center">

      <label>송신 활성</label>
      <div><input type="checkbox" name="enabled" value="1" {enabled_checked}> ON 이면 worker 가 pending row 송신</div>

      <label>base URL</label>
      <input name="base_url" value="{html.escape(cfg.base_url)}" placeholder="https://www.haccp.or.kr/haccpapi/rest" style="padding:.4rem;border:1px solid #ccc;border-radius:4px">

      <label>lcpmt_no</label>
      <input name="lcpmt_no" value="{html.escape(cfg.lcpmt_no)}" placeholder="SHAI 발급 lcpmt_no" style="padding:.4rem;border:1px solid #ccc;border-radius:4px">

      <label>apiky_nm</label>
      <input name="apiky_nm" placeholder="{html.escape('변경 안 함 — 현재: ' + (masked_apiky or '(빈 값)'))}" style="padding:.4rem;border:1px solid #ccc;border-radius:4px" autocomplete="off">

      <label>timeout (초)</label>
      <input name="timeout_sec" value="{cfg.timeout_sec}" type="number" step="0.5" min="1" max="60" style="padding:.4rem;border:1px solid #ccc;border-radius:4px;width:120px">

      <label>polling 간격 (초)</label>
      <input name="poll_interval_sec" value="{cfg.poll_interval_sec}" type="number" step="0.5" min="0.5" max="60" style="padding:.4rem;border:1px solid #ccc;border-radius:4px;width:120px">

      <label>batch 크기</label>
      <input name="batch_size" value="{cfg.batch_size}" type="number" step="1" min="1" max="100" style="padding:.4rem;border:1px solid #ccc;border-radius:4px;width:120px">

      <label>신선도 한계 (초)</label>
      <input name="max_record_age_sec" value="{cfg.max_record_age_sec}" type="number" step="0.5" min="0" max="300" style="padding:.4rem;border:1px solid #ccc;border-radius:4px;width:120px"> 측정 후 이보다 오래 = 송신 X (skip). SHAI 공정시각 ±5초 권장. 0=비활성

      <div></div>
      <div>
        <button type="submit" style="padding:.7rem 1.5rem;font-size:1rem;background:#4a90e2;color:#fff;border:0;border-radius:6px;cursor:pointer;font-weight:700">저장 + 적용</button>
      </div>
    </div>
  </form>
  <p style="margin-top:1rem;font-size:.8rem;color:#999">
    apiky_nm 빈칸 = 기존 값 유지. 변경하려면 새 값 입력. 저장 후 즉시 worker 에 반영.
  </p>
</div>

{worker_status_html}
"""


# ──────────────────────────────────────────────────────────
# DEMO 가짜 record 생성
# ──────────────────────────────────────────────────────────
def _make_demo_record(state: RuntimeState, infra_id: str, kind: str) -> Record:
    """GPIO 없는 환경에서 시연용 가짜 Record 생성."""
    snap = state.snapshot()
    mode = snap.mode
    product_id = snap.product_id
    mapping = MODE_MAPPING[mode]
    now = datetime.now()

    if kind == "DETECT":
        category = RecordCategory.DETECT
        anomaly = AnomalyKind.NONE
        msrmt = "1"
        send = True
        siren_at = now
        delay = 350.0
        dur = 400.0
    elif kind == "NO_DETECT":
        category = RecordCategory.NO_DETECT
        anomaly = AnomalyKind.NONE
        msrmt = "0"
        send = True
        siren_at = None
        delay = 0.0
        dur = 420.0
    else:  # STUCK
        category = RecordCategory.ANOMALY
        anomaly = AnomalyKind.STUCK
        msrmt = ""
        send = False
        siren_at = None
        delay = 0.0
        dur = 6500.0

    return Record(
        record_id=str(uuid.uuid4()),
        infra_id=infra_id,
        category=category,
        anomaly_kind=anomaly,
        mode=mode,
        product_id=product_id,
        msrmt_vl=msrmt,
        ccp_type_cd=CCP_TYPE_CD,
        limit_crtr_artcl_cd=mapping.limit_crtr_artcl_cd,
        prdct_yn=mapping.prdct_yn,
        check_type=CHECK_TYPE,
        photo_started_at=now,
        photo_ended_at=now,
        photo_duration_ms=dur,
        siren_started_at=siren_at,
        match_delay_ms=delay,
        should_send_shai=send,
        created_at=now,
    )


# ──────────────────────────────────────────────────────────
# HTTP 핸들러
# ──────────────────────────────────────────────────────────
class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args) -> None:
        logger.debug("%s - %s", self.address_string(), format % args)

    def _send_html(self, body: str, code: int = 200) -> None:
        encoded = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def _send_json(self, payload: dict[str, Any], code: int = 200) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def _send_redirect(self, location: str = "/") -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def _read_form(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length).decode("utf-8") if length > 0 else ""
        parsed = parse_qs(body, keep_blank_values=True)
        return {k: v[0] for k, v in parsed.items()}

    # ── GET ────────────────────────────────────────────
    def do_GET(self) -> None:
        deps = self.server.deps  # type: ignore[attr-defined]
        path = self.path.split("?", 1)[0]
        state: RuntimeState = deps["state"]
        store: SqliteStore = deps["store"]
        snap = state.snapshot()

        if path == "/":
            content = _render_main(state, store, show_inject=deps["show_inject"])
            self._send_html(_render_layout(
                title=f"embedmetal · {MODE_LABELS[snap.mode]}",
                content=content, snap=snap, active="main",
            ))
            return

        if path == "/test":
            content = _render_test_page(state, store)
            self._send_html(_render_layout(
                title="embedmetal · 시편검사",
                content=content, snap=snap, active="test",
            ))
            return

        if path == "/records":
            content = _render_records_page(state, store)
            self._send_html(_render_layout(
                title="embedmetal · 조회",
                content=content, snap=snap, active="records",
            ))
            return

        if path == "/time":
            content = _render_time_page(state, store)
            self._send_html(_render_layout(
                title="embedmetal · 시간",
                content=content, snap=snap, active="time",
            ))
            return

        if path == "/comm":
            cfg_mgr = deps.get("config_mgr")
            worker = deps.get("upload_worker")
            if cfg_mgr is None:
                self._send_json({"error": "config_mgr 미주입 — comm 페이지 사용 불가"}, code=500)
                return
            content = _render_comm_page(cfg_mgr, worker)
            self._send_html(_render_layout(
                title="embedmetal · 통신",
                content=content, snap=snap, active="comm",
            ))
            return

        if path == "/api/state":
            self._send_json({
                "mode": snap.mode.value,
                "mode_label": MODE_LABELS[snap.mode],
                "product_id": snap.product_id,
                "product_name": snap.product_name,
                "running": snap.running,
                "counter_reset_at": snap.counter_reset_at.isoformat(),
                "product_counts_since_reset": store.count_by_category(
                    after=snap.counter_reset_at, mode="PRODUCT"),
                "category_counts_since_reset": store.count_by_category(
                    after=snap.counter_reset_at),
                "category_counts_total": store.count_by_category(),
                "test_counts_since_reset": store.count_test_by_mode(
                    after=snap.counter_reset_at),
                "shai_status_counts": store.count_by_shai_status(),
            })
            return

        if path == "/api/records":
            qs = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            limit = int(qs.get("limit", ["20"])[0])
            rows = store.list_recent(limit=limit)
            self._send_json({"records": rows})
            return

        self._send_json({"error": "not found"}, code=404)

    # ── POST ───────────────────────────────────────────
    def do_POST(self) -> None:
        deps = self.server.deps  # type: ignore[attr-defined]
        path = self.path.split("?", 1)[0]
        form = self._read_form()

        if path == "/mode":
            value = form.get("mode", "")
            try:
                new_mode = Mode(value)
                deps["state"].mode = new_mode
            except ValueError:
                self._send_json({"error": f"invalid mode: {value}"}, code=400)
                return
            self._send_redirect("/" if new_mode == Mode.PRODUCT else "/test")
            return

        if path == "/product":
            if "product_id" in form:
                deps["state"].product_id = form.get("product_id", "")
            if "product_name" in form:
                deps["state"].product_name = form.get("product_name", "")
            self._send_redirect("/")
            return

        if path == "/run":
            deps["state"].running = True
            self._send_redirect("/")
            return

        if path == "/halt":
            deps["state"].running = False
            self._send_redirect("/")
            return

        if path == "/reset_counters":
            deps["state"].reset_counters()
            self._send_redirect("/")
            return

        if path == "/inject":
            if not deps["show_inject"]:
                self._send_json({"error": "inject disabled"}, code=403)
                return
            kind = form.get("kind", "DETECT")
            if kind not in ("DETECT", "NO_DETECT", "STUCK"):
                self._send_json({"error": f"invalid kind: {kind}"}, code=400)
                return
            rec = _make_demo_record(deps["state"], deps["infra_id"], kind)
            deps["store"].insert(rec)
            logger.info("DEMO inject: %s record_id=%s mode=%s",
                        kind, rec.record_id, rec.mode.value)
            self._send_redirect("/records")
            return

        if path == "/system":
            cfg_mgr = deps.get("config_mgr")
            if cfg_mgr is None:
                self._send_json({"error": "config_mgr 미주입"}, code=500)
                return
            kwargs: dict = {}
            if "infra_id" in form and form["infra_id"].strip():
                kwargs["infra_id"] = form["infra_id"].strip()
            if kwargs:
                try:
                    cfg_mgr.update_system(**kwargs)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, code=400)
                    return
            self._send_redirect("/comm")
            return

        if path == "/comm":
            cfg_mgr = deps.get("config_mgr")
            if cfg_mgr is None:
                self._send_json({"error": "config_mgr 미주입"}, code=500)
                return
            # form 처리 — checkbox 미체크 시 키 자체가 form 에 없음
            enabled = form.get("enabled") == "1"
            kwargs: dict = {"enabled": enabled}
            for k in ("base_url", "lcpmt_no"):
                if k in form:
                    kwargs[k] = form[k]
            # apiky_nm 빈값 = 변경 안 함 (기존 유지)
            new_apiky = form.get("apiky_nm", "").strip()
            if new_apiky:
                kwargs["apiky_nm"] = new_apiky
            # 숫자 필드 — float/int 변환
            try:
                if "timeout_sec" in form and form["timeout_sec"]:
                    kwargs["timeout_sec"] = float(form["timeout_sec"])
                if "poll_interval_sec" in form and form["poll_interval_sec"]:
                    kwargs["poll_interval_sec"] = float(form["poll_interval_sec"])
                if "batch_size" in form and form["batch_size"]:
                    kwargs["batch_size"] = int(form["batch_size"])
                if "max_record_age_sec" in form and form["max_record_age_sec"] != "":
                    kwargs["max_record_age_sec"] = float(form["max_record_age_sec"])
            except (ValueError, TypeError) as exc:
                self._send_json({"error": f"숫자 변환 실패: {exc}"}, code=400)
                return
            cfg_mgr.update_shai(**kwargs)
            self._send_redirect("/comm")
            return

        self._send_json({"error": "not found"}, code=404)


# ──────────────────────────────────────────────────────────
# 서버 wrapper
# ──────────────────────────────────────────────────────────
class WebServer:
    """ThreadingHTTPServer 래퍼. start() = 별도 thread, stop() = 종료."""

    def __init__(
        self,
        *,
        state: RuntimeState,
        store: SqliteStore,
        infra_id: str = "CD01",
        host: str = "0.0.0.0",
        port: int = 8080,
        show_inject: bool = True,
        config_mgr: ConfigManager | None = None,
        upload_worker: UploadWorker | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._server = ThreadingHTTPServer((host, port), _Handler)
        self._server.deps = {  # type: ignore[attr-defined]
            "state": state,
            "store": store,
            "infra_id": infra_id,
            "show_inject": show_inject,
            "config_mgr": config_mgr,
            "upload_worker": upload_worker,
        }
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="embedmetal-web",
            daemon=True,
        )
        self._thread.start()
        logger.info("WebServer listening on http://%s:%d", self._host, self._port)

    def stop(self, timeout: float = 3.0) -> None:
        try:
            self._server.shutdown()
            self._server.server_close()
        except Exception:
            logger.exception("WebServer shutdown 예외")
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        logger.info("WebServer 종료")

    @property
    def url(self) -> str:
        host = self._host if self._host not in ("0.0.0.0", "") else "<this-pc>"
        return f"http://{host}:{self._port}"
