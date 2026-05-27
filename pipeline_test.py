"""pipeline_test.py — 전체 파이프라인 (1+2+3 레이어) 통합 검증 CLI.

조립:
    GPIO → acquire (EdgeAcquirer × 2) → PulseEvent
        → matcher (Matcher) → DetectionEvent
        → processor (Processor) → Record
        → store (SqliteStore) → SQLite insert

mode 는 RuntimeState 로 보유. 기본 = PRODUCT.
CLI 인자 `--mode` 로 시작 시 mode 지정 가능.
실행 중 stdin 으로 mode 변경 (수동 테스트용): 'p'/'fe'/'sus'/'pfe'/'psus' + Enter.

종료: Ctrl+C → store 통계 출력.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE / "src"))

from embedmetal.acquire import (  # noqa: E402
    DEFAULT_BOUNCE_MS,
    DEFAULT_MAX_DURATION_MS,
    DEFAULT_MIN_DURATION_MS,
    EdgeAcquirer,
)
from embedmetal.matcher import (  # noqa: E402
    DEFAULT_PENDING_TIMEOUT_SEC,
    DEFAULT_POST_SIREN_IGNORE_SEC,
    Matcher,
)
from embedmetal.config import ConfigManager  # noqa: E402
from embedmetal.processor import Processor  # noqa: E402
from embedmetal.record import Mode, Record  # noqa: E402
from embedmetal.state import RuntimeState  # noqa: E402
from embedmetal.store import SqliteStore  # noqa: E402


MODE_ALIASES: dict[str, Mode] = {
    "p": Mode.PRODUCT, "product": Mode.PRODUCT,
    "fe": Mode.TEST_FE, "test_fe": Mode.TEST_FE,
    "sus": Mode.TEST_SUS, "test_sus": Mode.TEST_SUS,
    "pfe": Mode.TEST_PRODUCT_FE, "test_product_fe": Mode.TEST_PRODUCT_FE,
    "psus": Mode.TEST_PRODUCT_SUS, "test_product_sus": Mode.TEST_PRODUCT_SUS,
}


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _stdin_mode_loop(state: RuntimeState, stop: threading.Event) -> None:
    """수동 mode 변경. stdin 한 줄 = alias → Mode 변환 후 적용.

    UI 가 구현될 때까지의 임시 입력.
    """
    print(
        "[stdin] mode 변경: 'p'/'fe'/'sus'/'pfe'/'psus' + Enter. 'q' 또는 Ctrl+C 종료."
    )
    try:
        while not stop.is_set():
            line = sys.stdin.readline()
            if not line:
                return
            cmd = line.strip().lower()
            if cmd in ("q", "quit", "exit"):
                stop.set()
                return
            if cmd in MODE_ALIASES:
                state.mode = MODE_ALIASES[cmd]
                print(f"[stdin] mode={state.mode.value}")
            elif cmd.startswith("pid="):
                state.product_id = cmd[4:]
                print(f"[stdin] product_id={state.product_id!r}")
            elif cmd:
                print(
                    f"[stdin] 모름: {cmd!r} — 사용 가능: "
                    f"{list(MODE_ALIASES)} 또는 pid=P001"
                )
    except (KeyboardInterrupt, OSError):
        return


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="pipeline_test",
        description="acquire + matcher + processor + store 통합 검증",
    )
    p.add_argument("--photo-pin", type=int, default=6)
    p.add_argument("--siren-pin", type=int, default=7)
    # 현장 표준값 — CP-IO13-4C + 느린 벨트 환경.
    p.add_argument("--pull", choices=["up", "down", "none"], default="down")
    p.add_argument("--active", choices=["low", "high"], default="low")
    p.add_argument("--bounce-ms", type=float, default=DEFAULT_BOUNCE_MS)
    p.add_argument("--min-ms", type=float, default=DEFAULT_MIN_DURATION_MS)
    p.add_argument("--max-ms", type=float, default=30000.0,
                   help="이보다 긴 photo duration = stuck (기본 30000ms = 30초)")
    p.add_argument("--pending-timeout", type=float, default=DEFAULT_PENDING_TIMEOUT_SEC,
                   help=f"보류→NO_DETECT 확정 대기 (기본 {DEFAULT_PENDING_TIMEOUT_SEC}s)")
    p.add_argument("--ignore-sec", type=float, default=DEFAULT_POST_SIREN_IGNORE_SEC,
                   help=f"사이렌 후 photo 무시 시간 (기본 {DEFAULT_POST_SIREN_IGNORE_SEC}s)")
    p.add_argument("--max-pending", type=int, default=100)
    p.add_argument("--infra-id", type=str, default=None,
                   help="검출기 식별자 4글자 (미지정시 config.json 값. 기본 CD01)")
    p.add_argument("--config", type=str, default=str(_HERE / "config"),
                   help="config 디렉토리 (embedmetal.json 위치)")
    p.add_argument("--mode", type=str, default="product",
                   choices=list(MODE_ALIASES),
                   help="시작 시 mode 별칭 (기본 product)")
    p.add_argument("--product-id", type=str, default="",
                   help="현재 운영 중 제품 ID (예: P001)")
    p.add_argument("--db", type=str, default=str(_HERE / "data" / "metal.db"),
                   help="SQLite DB 경로 (기본 ./data/metal.db)")
    p.add_argument("--no-stdin", action="store_true",
                   help="stdin mode 변경 루프 비활성 (백그라운드 실행 시)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    _setup_logging(args.verbose)

    if args.pull == "up":
        pull_up: bool | None = True
        active_state: bool | None = None
    elif args.pull == "down":
        pull_up = False
        active_state = None
    else:
        pull_up = None
        active_state = (args.active == "high")

    # config 로드 (없으면 디폴트 생성) — infra_id 등 system 설정 보유
    cfg_mgr = ConfigManager(config_dir=args.config)
    cfg = cfg_mgr.get()
    # CLI --infra-id 우선, 없으면 config 값
    effective_infra_id = args.infra_id or cfg.infra_id

    # 컴포넌트 조립
    state = RuntimeState(
        initial_mode=MODE_ALIASES[args.mode],
        initial_product_id=args.product_id,
    )
    store = SqliteStore(args.db)

    def on_record(r: Record) -> None:
        store.insert(r)
        siren_part = (
            f" delay={r.match_delay_ms:5.1f}ms"
            if r.siren_started_at is not None else ""
        )
        anomaly_part = f" anomaly={r.anomaly_kind}" if r.anomaly_kind else ""
        print(
            f"[{r.photo_ended_at.isoformat(timespec='milliseconds')}] "
            f"{r.category.value:>9} mode={r.mode.value:>16} "
            f"cd={r.limit_crtr_artcl_cd} msrmt={r.msrmt_vl or '-'} "
            f"dur={r.photo_duration_ms:6.1f}ms{siren_part}{anomaly_part}",
            flush=True,
        )

    processor = Processor(state=state, infra_id=effective_infra_id, handler=on_record)

    # ConfigManager → Processor 의 infra_id hot-reload
    def _on_system_change(app_cfg) -> None:
        processor.set_infra_id(app_cfg.infra_id)

    cfg_mgr.add_system_listener(_on_system_change)
    matcher = Matcher(
        handler=processor.on_detection,
        pending_timeout_sec=args.pending_timeout,
        post_siren_ignore_sec=args.ignore_sec,
        max_pending=args.max_pending,
    )
    photo = EdgeAcquirer(
        source="photo", pin=args.photo_pin, handler=matcher.on_photo,
        pull_up=pull_up, active_state=active_state,
        bounce_ms=args.bounce_ms,
        min_duration_ms=args.min_ms, max_duration_ms=args.max_ms,
    )
    # 사이렌은 latch 모드 = ↑ 즉시 emit + ↓ 까지 추가 ↑ 무시.
    # 검출 시 길게 ON 유지되는 회로 (벨트 정지 후 운영자 응답까지) 에 맞음.
    siren = EdgeAcquirer(
        source="siren", pin=args.siren_pin, handler=matcher.on_siren,
        pull_up=pull_up, active_state=active_state,
        bounce_ms=args.bounce_ms,
        latch_mode=True,
    )

    print(
        f"pipeline_test 시작 — infra_id={args.infra_id} "
        f"photo=GPIO{args.photo_pin} siren=GPIO{args.siren_pin} "
        f"pending_timeout={args.pending_timeout}s ignore={args.ignore_sec}s "
        f"mode={state.mode.value} db={args.db}"
    )
    print(
        f"초기 GPIO: photo.is_active={photo.is_active} "
        f"siren.is_active={siren.is_active}"
    )
    print("-" * 90)

    stop_event = threading.Event()

    def _on_signal(signum, _frame) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _on_signal)
    try:
        signal.signal(signal.SIGTERM, _on_signal)
    except (AttributeError, ValueError):
        pass

    stdin_thread: threading.Thread | None = None
    if not args.no_stdin and sys.stdin.isatty():
        stdin_thread = threading.Thread(
            target=_stdin_mode_loop, args=(state, stop_event),
            name="pipeline-stdin", daemon=True,
        )
        stdin_thread.start()

    try:
        stop_event.wait()
    finally:
        photo.close()
        siren.close()
        matcher.close()
        # processor 자체 자원 X
        # store close 직전 통계 dump
        print()
        print("-" * 90)
        print("DB 통계:")
        try:
            cats = store.count_by_category()
            shais = store.count_by_shai_status()
            print(f"  category : {cats}")
            print(f"  shai     : {shais}")
        except Exception:
            logging.exception("통계 조회 실패")
        store.close()
        print(f"DB: {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
