"""GPIO 신호 검증 도구 — photo sensor + siren relay 입력 edge 관찰.

대상: Comfile CPi-C070WR4C (CM4 + Raspberry Pi OS).

설치 (Pi 위):
    sudo apt update
    sudo apt install -y python3-gpiozero python3-lgpio
    # 또는 venv:
    # python3 -m venv .venv && . .venv/bin/activate
    # pip install gpiozero lgpio

실행:
    python3 probe.py
    python3 probe.py --photo-pin 17 --siren-pin 27 --pull up --active low

출력:
    [t=1.234s Δ=0.521s] PHOTO  ↓ count=3
    [t=1.789s Δ=0.555s] SIREN  ↓ count=1
    ...
    Ctrl+C 종료시 통계 요약.

active level 의미:
    --active low  → 입력핀이 GND 떨어질 때 = trigger (NPN 출력 / dry contact + pull-up)
    --active high → 입력핀이 VCC 올라갈 때 = trigger (PNP 출력 / push-pull 3.3V)

BEN5M-MDT (NPN) + dry-contact relay → 둘 다 active low, pull-up 사용 기본값.
하지만 opto-coupler 거치면 출력이 반전될 수도 있음 — 실제 회로 확인 후 조정.
"""
from __future__ import annotations

import argparse
import signal
import sys
import time
from dataclasses import dataclass, field


@dataclass
class ChannelStats:
    name: str
    pin: int
    rising: int = 0
    falling: int = 0
    last_ts: float = 0.0
    deltas: list[float] = field(default_factory=list)

    def record(self, edge: str, now: float) -> float:
        delta = now - self.last_ts if self.last_ts > 0 else 0.0
        self.last_ts = now
        if delta > 0:
            self.deltas.append(delta)
        if edge == "rising":
            self.rising += 1
        else:
            self.falling += 1
        return delta


def main() -> int:
    ap = argparse.ArgumentParser(description="GPIO 입력 edge 검증")
    ap.add_argument("--photo-pin", type=int, default=17, help="포토센서 BCM 핀 (기본 17)")
    ap.add_argument("--siren-pin", type=int, default=27, help="사이렌 relay BCM 핀 (기본 27)")
    ap.add_argument(
        "--pull", choices=["up", "down", "none"], default="up",
        help="내부 풀저항 (NPN/dry-contact = up, PNP = down)",
    )
    ap.add_argument(
        "--active", choices=["low", "high"], default="low",
        help="active level — trigger 방향 (NPN/dry-contact = low)",
    )
    ap.add_argument(
        "--bounce-ms", type=int, default=5,
        help="debounce ms (mechanical bounce 필터, 기본 5ms)",
    )
    args = ap.parse_args()

    try:
        from gpiozero import Button
    except ImportError:
        print("gpiozero 미설치 — 'sudo apt install python3-gpiozero python3-lgpio' 후 재실행", file=sys.stderr)
        return 1

    pull_up = True if args.pull == "up" else False if args.pull == "down" else None
    # gpiozero 규칙: pull_up=True/False 면 active_state 는 None 이어야 함.
    # pull_up=None (외부 풀) 일 때만 active_state 명시 가능.
    if pull_up is None:
        active_state = True if args.active == "high" else False
    else:
        active_state = None
    bounce = max(0, args.bounce_ms) / 1000.0 if args.bounce_ms > 0 else None

    photo_kw = dict(pull_up=pull_up, bounce_time=bounce)
    siren_kw = dict(pull_up=pull_up, bounce_time=bounce)
    if pull_up is None:
        photo_kw["active_state"] = active_state
        siren_kw["active_state"] = active_state

    photo = Button(args.photo_pin, **photo_kw)
    siren = Button(args.siren_pin, **siren_kw)

    photo_stats = ChannelStats("PHOTO", args.photo_pin)
    siren_stats = ChannelStats("SIREN", args.siren_pin)

    t0 = time.monotonic()

    def log(stats: ChannelStats, edge: str) -> None:
        now = time.monotonic()
        delta = stats.record(edge, now)
        arrow = "↑" if edge == "rising" else "↓"
        rel = now - t0
        delta_str = f"{delta:6.3f}s" if delta > 0 else "  -    "
        total = stats.rising + stats.falling
        print(f"[t={rel:8.3f}s Δ={delta_str}] {stats.name:5s} {arrow} pin={stats.pin:2d} count={total}")

    # 의미 edge 결정: activation = "↑" 가 rising 인지 falling 인지.
    #   pull_up=True  → active LOW → activation = falling
    #   pull_up=False → active HIGH → activation = rising
    #   pull_up=None  → active_state 따라
    if pull_up is True:
        active_rising = False
    elif pull_up is False:
        active_rising = True
    else:
        active_rising = bool(active_state)

    photo.when_activated = lambda: log(photo_stats, "rising" if active_rising else "falling")
    photo.when_deactivated = lambda: log(photo_stats, "falling" if active_rising else "rising")
    siren.when_activated = lambda: log(siren_stats, "rising" if active_rising else "falling")
    siren.when_deactivated = lambda: log(siren_stats, "falling" if active_rising else "rising")

    print(
        f"probe start — photo=GPIO{args.photo_pin} siren=GPIO{args.siren_pin} "
        f"pull={args.pull} active={args.active} bounce={args.bounce_ms}ms"
    )
    print(f"초기 입력 상태: photo.is_active={photo.is_active} siren.is_active={siren.is_active}")
    print("물건 통과시켜 edge 관찰. Ctrl+C 종료.")
    print("-" * 70)

    stop = False

    def handler(_signum, _frame) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)

    while not stop:
        time.sleep(0.5)

    print("-" * 70)
    elapsed = time.monotonic() - t0
    for s in (photo_stats, siren_stats):
        total = s.rising + s.falling
        avg = sum(s.deltas) / len(s.deltas) if s.deltas else 0.0
        print(
            f"{s.name:5s} pin={s.pin:2d}  total={total:4d}  ↑={s.rising:4d}  ↓={s.falling:4d}  "
            f"avg_interval={avg:.3f}s"
        )
    print(f"총 경과: {elapsed:.1f}s")

    photo.close()
    siren.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
