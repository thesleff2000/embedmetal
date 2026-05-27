"""matcher_test.py — Matcher 통합 검증 CLI.

acquire (EdgeAcquirer photo+siren) + matcher (Matcher) 조립.
DetectionEvent 만 줄별 출력. acquire_test.py 의 후속.

배치: C:\\embedmetal\\matcher_test.py → Pi 의 ~/Desktop/embedmetal/.
실행:
    python3 matcher_test.py --photo-pin 6 --siren-pin 7
    python3 matcher_test.py --photo-pin 6 --siren-pin 7 --window 1.2 --min-ms 20

종료: Ctrl+C. 종료 시 종류별 누적 통계 출력.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from collections import defaultdict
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
    DetectionEvent,
    DetectionKind,
    Matcher,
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
        prog="matcher_test",
        description="acquire + matcher 통합 검증 — DetectionEvent 출력",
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
        help="활성 레벨 — pull=none 일 때만 효과",
    )
    p.add_argument("--bounce-ms", type=float, default=DEFAULT_BOUNCE_MS)
    p.add_argument("--min-ms", type=float, default=DEFAULT_MIN_DURATION_MS,
                   help=f"PulseEvent 최소 duration (기본 {DEFAULT_MIN_DURATION_MS}ms 미만 noise drop)")
    p.add_argument("--max-ms", type=float, default=DEFAULT_MAX_DURATION_MS,
                   help=f"PulseEvent 최대 duration (기본 {DEFAULT_MAX_DURATION_MS}ms 초과 stuck=True)")
    p.add_argument("--pending-timeout", type=float, default=DEFAULT_PENDING_TIMEOUT_SEC,
                   help=f"보류→NO_DETECT 대기 (기본 {DEFAULT_PENDING_TIMEOUT_SEC}s)")
    p.add_argument("--ignore-sec", type=float, default=DEFAULT_POST_SIREN_IGNORE_SEC,
                   help=f"사이렌 후 photo 무시 (기본 {DEFAULT_POST_SIREN_IGNORE_SEC}s)")
    p.add_argument("--max-pending", type=int, default=100)
    p.add_argument("-v", "--verbose", action="store_true", help="debug 로그")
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

    # 통계
    counts: dict[str, int] = defaultdict(int)
    delays_ms: list[float] = []
    stats_lock = threading.Lock()

    def on_detection(ev: DetectionEvent) -> None:
        with stats_lock:
            counts[ev.kind.value] += 1
            if ev.kind == DetectionKind.DETECT:
                delays_ms.append(ev.match_delay_ms)
        ts = ev.photo_ended_at.isoformat(timespec='milliseconds')
        if ev.kind == DetectionKind.DETECT:
            print(
                f"[{ts}] DETECT      photo_dur={ev.photo_duration_ms:6.1f}ms "
                f"siren_delay={ev.match_delay_ms:6.1f}ms",
                flush=True,
            )
        elif ev.kind == DetectionKind.NO_DETECT:
            print(
                f"[{ts}] NO_DETECT   photo_dur={ev.photo_duration_ms:6.1f}ms",
                flush=True,
            )
        else:  # STUCK
            print(
                f"[{ts}] STUCK       photo_dur={ev.photo_duration_ms:6.1f}ms (>max)",
                flush=True,
            )

    matcher = Matcher(
        handler=on_detection,
        pending_timeout_sec=args.pending_timeout,
        post_siren_ignore_sec=args.ignore_sec,
        max_pending=args.max_pending,
    )

    photo = EdgeAcquirer(
        source="photo",
        pin=args.photo_pin,
        handler=matcher.on_photo,
        pull_up=pull_up,
        active_state=active_state,
        bounce_ms=args.bounce_ms,
        min_duration_ms=args.min_ms,
        max_duration_ms=args.max_ms,
    )
    # 사이렌 = latch 모드 (↑ 즉시 emit + ↓ 까지 추가 ↑ 무시).
    siren = EdgeAcquirer(
        source="siren",
        pin=args.siren_pin,
        handler=matcher.on_siren,
        pull_up=pull_up,
        active_state=active_state,
        bounce_ms=args.bounce_ms,
        latch_mode=True,
    )

    print(
        f"matcher_test 시작 — photo=GPIO{args.photo_pin} siren=GPIO{args.siren_pin} "
        f"pending_timeout={args.pending_timeout}s ignore={args.ignore_sec}s "
        f"min={args.min_ms}ms max={args.max_ms}ms"
    )
    print(
        f"초기 상태: photo.is_active={photo.is_active} "
        f"siren.is_active={siren.is_active}"
    )
    print("물체 통과 / 사이렌 동작 시키며 DetectionEvent 관찰. Ctrl+C 종료.")
    print("-" * 70)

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
        matcher.close()  # 잔여 pending 강제 NO_DETECT
        print()
        print("-" * 70)
        print("누적 통계:")
        with stats_lock:
            total = sum(counts.values())
            if not total:
                print("  (수신된 DetectionEvent 없음)")
            else:
                for kind in ("DETECT", "NO_DETECT", "STUCK"):
                    n = counts.get(kind, 0)
                    pct = (n / total * 100.0) if total else 0.0
                    print(f"  {kind:>9}: {n:4d}개 ({pct:5.1f}%)")
                if delays_ms:
                    avg = sum(delays_ms) / len(delays_ms)
                    mn = min(delays_ms)
                    mx = max(delays_ms)
                    print(
                        f"  DETECT siren_delay (photo↓ → siren↑): "
                        f"avg={avg:.1f}ms min={mn:.1f}ms max={mx:.1f}ms"
                    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
