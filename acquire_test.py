"""acquire_test.py — EdgeAcquirer 1차 검증용 CLI.

probe.py 와 비슷하지만 raw edge X. ↑↓ 짝 완성된 PulseEvent 만 출력.
duration 검사 + stuck 경고 함께 확인.

배치: C:\\embedmetal\\acquire_test.py (또는 라즈베리파이의 ~/Desktop/).
실행:
    python3 acquire_test.py --photo-pin 6 --siren-pin 7
    python3 acquire_test.py --photo-pin 6 --siren-pin 7 --min-ms 20 --max-ms 3000

종료: Ctrl+C. 종료 시 source 별 누적 통계 출력.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from collections import defaultdict
from pathlib import Path

# src/embedmetal 임포트 경로
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE / "src"))

from embedmetal.acquire import (  # noqa: E402
    DEFAULT_BOUNCE_MS,
    DEFAULT_MAX_DURATION_MS,
    DEFAULT_MIN_DURATION_MS,
    EdgeAcquirer,
    PulseEvent,
)


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="acquire_test",
        description="EdgeAcquirer 검증 — ↑↓ 짝 완성된 PulseEvent 출력",
    )
    p.add_argument("--photo-pin", type=int, default=6, help="포토센서 BCM 핀 (기본 6)")
    p.add_argument("--siren-pin", type=int, default=7, help="사이렌 relay BCM 핀 (기본 7)")
    p.add_argument(
        "--pull",
        choices=["up", "down", "none"],
        default="up",
        help="내부 풀저항 (NPN/dry-contact=up, PNP=down, none=외부)",
    )
    p.add_argument(
        "--active",
        choices=["low", "high"],
        default="low",
        help="활성 레벨 — pull=none 일 때만 효과. NPN/dry-contact=low",
    )
    p.add_argument("--bounce-ms", type=float, default=DEFAULT_BOUNCE_MS)
    p.add_argument("--min-ms", type=float, default=DEFAULT_MIN_DURATION_MS,
                   help=f"PulseEvent 최소 duration (기본 {DEFAULT_MIN_DURATION_MS}ms 미만 = noise drop)")
    p.add_argument("--max-ms", type=float, default=DEFAULT_MAX_DURATION_MS,
                   help=f"PulseEvent 최대 duration (기본 {DEFAULT_MAX_DURATION_MS}ms 초과 = stuck=True)")
    p.add_argument("-v", "--verbose", action="store_true", help="debug 로그 (raw edge 도 표시)")
    args = p.parse_args(argv)

    _setup_logging(args.verbose)

    # pull → gpiozero 인자 매핑
    if args.pull == "up":
        pull_up: bool | None = True
        active_state: bool | None = None
    elif args.pull == "down":
        pull_up = False
        active_state = None
    else:  # none
        pull_up = None
        active_state = (args.active == "high")

    # 통계
    counts: dict[str, int] = defaultdict(int)
    stuck_counts: dict[str, int] = defaultdict(int)
    total_ms: dict[str, float] = defaultdict(float)
    stats_lock = threading.Lock()

    def on_pulse(e: PulseEvent) -> None:
        with stats_lock:
            counts[e.source] += 1
            total_ms[e.source] += e.duration_ms
            if e.stuck:
                stuck_counts[e.source] += 1
        flag = " STUCK" if e.stuck else ""
        print(
            f"[{e.ended_at.isoformat(timespec='milliseconds')}] "
            f"{e.source:>5} ↑↓ dur={e.duration_ms:7.1f}ms{flag}",
            flush=True,
        )

    print(
        f"acquire_test 시작 — photo=GPIO{args.photo_pin} siren=GPIO{args.siren_pin} "
        f"pull={args.pull} active={args.active} "
        f"bounce={args.bounce_ms}ms min={args.min_ms}ms max={args.max_ms}ms"
    )
    print("물체 통과 / 사이렌 동작 시키며 PulseEvent 관찰. Ctrl+C 종료.")
    print("-" * 70)

    photo = EdgeAcquirer(
        source="photo",
        pin=args.photo_pin,
        handler=on_pulse,
        pull_up=pull_up,
        active_state=active_state,
        bounce_ms=args.bounce_ms,
        min_duration_ms=args.min_ms,
        max_duration_ms=args.max_ms,
    )
    siren = EdgeAcquirer(
        source="siren",
        pin=args.siren_pin,
        handler=on_pulse,
        pull_up=pull_up,
        active_state=active_state,
        bounce_ms=args.bounce_ms,
        min_duration_ms=args.min_ms,
        max_duration_ms=args.max_ms,
    )

    print(
        f"초기 상태: photo.is_active={photo.is_active} "
        f"siren.is_active={siren.is_active}"
    )

    stop_event = threading.Event()

    def _on_signal(signum, _frame) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _on_signal)
    try:
        signal.signal(signal.SIGTERM, _on_signal)
    except (AttributeError, ValueError):
        pass

    try:
        stop_event.wait()
    finally:
        photo.close()
        siren.close()
        print()
        print("-" * 70)
        print("누적 통계:")
        with stats_lock:
            for src in sorted(counts):
                n = counts[src]
                avg = total_ms[src] / n if n else 0.0
                stuck = stuck_counts[src]
                print(
                    f"  {src:>5}: pulse {n:4d}개 평균 {avg:7.1f}ms "
                    f"stuck {stuck}개"
                )
            if not counts:
                print("  (수신된 PulseEvent 없음)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
