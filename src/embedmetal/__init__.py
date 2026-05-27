"""embedmetal — 디지털 회로식 구식 금속검출기를 라즈베리파이로 네트워크화.

레이어:
    0. config   — 설정 dataclass + JSON 로드/저장
    1. acquire  — GPIO edge → 검증된 PulseEvent (↑↓ 짝)
    2. detect   — photo+siren PulseEvent → MetalEvent (DETECTED/NONE)
    3. store    — MetalEvent → SQLite
    4. upload   — pending → SHAI/relay POST → 결과 update
    5. web      — FastAPI UI

현재 구현 단계: 1 (acquire) 만.
"""

__version__ = "0.0.1"
