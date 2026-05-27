"""recorder.py — photo + siren 신호 측정/기록 도구.

목적: 현장에서 photo·siren 트리거 + 지속시간 + 상호 지연을 raw 로 수집.
      수집된 데이터로 acquire 의 min/max ms, matcher 의 window_sec 튜닝 근거 마련.

설계:
    - acquire.EdgeAcquirer 안 씀 (필터링 X — raw 그대로 필요).
    - gpiozero.Button 직접 사용. when_activated / when_deactivated 콜백 = raw ↑/↓.
    - 매 edge 마다 CSV 1행 append + 콘솔 1줄 출력.
    - photo ↓ 와 siren ↑ 시각차도 콘솔에 함께 표시 (window 값 가늠 용).
    - 즉시 flush = 종료 시 데이터 누락 X.

CSV 형식:
    timestamp_iso,source,edge,duration_ms,delay_from_photo_down_ms
    2026-05-13T10:42:01.234,photo,UP,,
    2026-05-13T10:42:01.789,photo,DOWN,555.0,
    2026-05-13T10:42:02.100,siren,UP,,311.0
    2026-05-13T10:42:02.450,siren,DOWN,350.0,

    - duration_ms = 같은 source 의 ↑↓ 짝 완성 시 채움. ↑ 행은 빈칸.
    - delay_from_photo_down_ms = siren ↑ 시점에 가장 최근 photo ↓ 와 시간차. 없으면 빈칸.

종료: Ctrl+C → 누적 통계 콘솔 출력.
        - photo / siren 각 duration 평균·min·max
        - photo↓ → siren↑ delay 분포
"""

from __future__ import annotations

import argparse
import csv
import logging
import signal
import sys
import threading
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import TextIO

from gpiozero import Button


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )


class Recorder:
    """photo + siren raw edge 기록.

    thread 안전성: gpiozero callback = 여러 thread. CSV writer + 상태변수 = Lock.
    """

    def __init__(
        self,
        *,
        photo_pin: int,
        siren_pin: int,
        pull_up: bool | None,
        active_state: bool | None,
        bounce_ms: float,
        out_path: Path,
    ) -> None:
        self._out_path = out_path
        self._fh: TextIO = out_path.open("w", encoding="utf-8", newline="")
        self._csv = csv.writer(self._fh)
        self._csv.writerow([
            "timestamp_iso", "source", "edge", "duration_ms",
            "delay_from_photo_down_ms",
        ])
        self._fh.flush()

        self._lock = threading.Lock()
        # source → 마지막 ↑ 시각 (duration 계산용)
        self._last_up: dict[str, datetime] = {}
        # 마지막 photo ↓ 시각 (siren ↑ delay 계산용)
        self._last_photo_down: datetime | None = None

        # 통계
        self._durations: dict[str, list[float]] = defaultdict(list)
        self._photo_down_to_siren_up_ms: list[float] = []
        self._edge_counts: dict[tuple[str, str], int] = defaultdict(int)

        # gpiozero Button
        bounce_s = bounce_ms / 1000.0
        if pull_up is None:
            self._photo = Button(
                photo_pin, pull_up=None, active_state=active_state, bounce_time=bounce_s,
            )
            self._siren = Button(
                siren_pin, pull_up=None, active_state=active_state, bounce_time=bounce_s,
            )
        else:
            self._photo = Button(photo_pin, pull_up=pull_up, bounce_time=bounce_s)
            self._siren = Button(siren_pin, pull_up=pull_up, bounce_time=bounce_s)

        self._photo.when_activated = lambda: self._on_edge("photo", "UP")
        self._photo.when_deactivated = lambda: self._on_edge("photo", "DOWN")
        self._siren.when_activated = lambda: self._on_edge("siren", "UP")
        self._siren.when_deactivated = lambda: self._on_edge("siren", "DOWN")

        print(f"기록 파일: {out_path}")
        print(
            f"recorder 시작 — photo=GPIO{photo_pin} siren=GPIO{siren_pin} "
            f"pull_up={pull_up} active_state={active_state} bounce={bounce_ms}ms"
        )
        print(
            f"초기 상태: photo.is_active={self._photo.is_active} "
            f"siren.is_active={self._siren.is_active}"
        )
        print("물체 통과 / 사이렌 동작 시키며 기록. Ctrl+C 종료.")
        print("-" * 75)

    def _on_edge(self, source: str, edge: str) -> None:
        now = datetime.now()
        dur_ms: float | None = None
        delay_ms: float | None = None

        with self._lock:
            self._edge_counts[(source, edge)] += 1

            if edge == "UP":
                self._last_up[source] = now
                if source == "siren" and self._last_photo_down is not None:
                    delay_ms = (now - self._last_photo_down).total_seconds() * 1000.0
                    self._photo_down_to_siren_up_ms.append(delay_ms)
            else:  # DOWN
                up_ts = self._last_up.pop(source, None)
                if up_ts is not None:
                    dur_ms = (now - up_ts).total_seconds() * 1000.0
                    self._durations[source].append(dur_ms)
                if source == "photo":
                    self._last_photo_down = now

            # CSV row
            self._csv.writerow([
                now.isoformat(timespec="microseconds"),
                source,
                edge,
                f"{dur_ms:.3f}" if dur_ms is not None else "",
                f"{delay_ms:.3f}" if delay_ms is not None else "",
            ])
            self._fh.flush()

        # 콘솔 (lock 밖)
        arrow = "↑" if edge == "UP" else "↓"
        ts_str = now.isoformat(timespec="milliseconds").split("T")[1]
        extras: list[str] = []
        if dur_ms is not None:
            extras.append(f"dur={dur_ms:7.1f}ms")
        if delay_ms is not None:
            extras.append(f"after photo↓: +{delay_ms:7.1f}ms")
        extras_str = ("  " + "  ".join(extras)) if extras else ""
        print(f"[{ts_str}] {source:>5} {arrow}{extras_str}", flush=True)

    def close(self) -> None:
        try:
            self._photo.close()
        except Exception:
            pass
        try:
            self._siren.close()
        except Exception:
            pass
        try:
            self._fh.flush()
            self._fh.close()
        except Exception:
            pass

    def print_summary(self) -> None:
        print()
        print("-" * 75)
        print(f"기록 파일: {self._out_path}")
        print()
        print("edge 카운트:")
        for (src, edge), n in sorted(self._edge_counts.items()):
            print(f"  {src:>5} {edge:>4}: {n}")

        for src in ("photo", "siren"):
            ds = self._durations.get(src, [])
            if not ds:
                continue
            avg = sum(ds) / len(ds)
            print(
                f"\n{src} duration (↑↓): "
                f"n={len(ds)} avg={avg:.1f}ms "
                f"min={min(ds):.1f}ms max={max(ds):.1f}ms"
            )

        delays = self._photo_down_to_siren_up_ms
        if delays:
            avg = sum(delays) / len(delays)
            print(
                f"\nphoto↓ → siren↑ delay: "
                f"n={len(delays)} avg={avg:.1f}ms "
                f"min={min(delays):.1f}ms max={max(delays):.1f}ms"
            )
            print(
                "  → matcher 의 window_sec 권장값 = "
                f"{(max(delays) + 200) / 1000.0:.2f}s "
                "(max delay + 200ms 안전마진)"
            )
        else:
            print("\nphoto↓ → siren↑ delay: (siren ↑ 없음 또는 photo ↓ 선행 없음)")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="recorder",
        description="photo + siren raw edge 측정/기록 (튜닝 데이터 수집용)",
    )
    p.add_argument("--photo-pin", type=int, default=6)
    p.add_argument("--siren-pin", type=int, default=7)
    p.add_argument(
        "--pull", choices=["up", "down", "none"], default="up",
    )
    p.add_argument("--active", choices=["low", "high"], default="low")
    p.add_argument("--bounce-ms", type=float, default=1.0,
                   help="gpiozero 내부 debounce ms (측정용 = 작게, 기본 1ms)")
    p.add_argument("-o", "--output", type=str, default=None,
                   help="CSV 파일 경로 (기본 = record_YYYYmmdd_HHMMSS.csv)")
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

    if args.output:
        out_path = Path(args.output)
    else:
        out_path = Path.cwd() / f"record_{datetime.now():%Y%m%d_%H%M%S}.csv"

    rec = Recorder(
        photo_pin=args.photo_pin,
        siren_pin=args.siren_pin,
        pull_up=pull_up,
        active_state=active_state,
        bounce_ms=args.bounce_ms,
        out_path=out_path,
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
        rec.close()
        rec.print_summary()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
