"""web_demo.py — Web UI 시연 launcher (GPIO 안 씀).

용도:
    Pi 또는 Windows PC 에서 브라우저 UI 테스트.
    state + store + web + (옵션) upload worker 조립. acquire/matcher/processor 미사용.
    mode 토글 / product_id 변경 / DEMO record 주입 / SHAI 통신 설정 동작 확인.

실행:
    python web_demo.py                           # 디폴트
    python web_demo.py --port 9000 --db data/demo.db
    python web_demo.py --config config           # config 디렉토리 지정

브라우저:
    Windows: http://127.0.0.1:8080
    Pi:     http://<Pi_IP>:8080  (또는 폰)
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

from embedmetal.config import ConfigManager  # noqa: E402
from embedmetal.record import Mode  # noqa: E402
from embedmetal.shai import ShaiClient  # noqa: E402
from embedmetal.state import RuntimeState  # noqa: E402
from embedmetal.store import SqliteStore  # noqa: E402
from embedmetal.upload import UploadWorker  # noqa: E402
from embedmetal.web import WebServer  # noqa: E402


MODE_ALIASES = {m.value.lower(): m for m in Mode}


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="web_demo",
        description="Web UI 시연 — GPIO 없이 mode 토글 + DEMO 주입 + SHAI 통신",
    )
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--db", default=str(_HERE / "data" / "demo.db"))
    p.add_argument("--config", default=str(_HERE / "config"),
                   help="config 디렉토리 (embedmetal.json 위치)")
    p.add_argument("--infra-id", default=None,
                   help="미지정 시 config.json 값 사용 (기본 CD01)")
    p.add_argument("--mode", default="product",
                   help="시작 mode")
    p.add_argument("--product-id", default="")
    p.add_argument("--no-inject", action="store_true",
                   help="DEMO 주입 버튼 비활성화 (실 GPIO 운영 시)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    _setup_logging(args.verbose)

    mode_key = args.mode.lower()
    if mode_key not in MODE_ALIASES:
        print(f"잘못된 mode: {args.mode}. 가능: {list(MODE_ALIASES)}", file=sys.stderr)
        return 2

    # config 로드 (없으면 디폴트 생성)
    cfg_mgr = ConfigManager(config_dir=args.config)
    cfg = cfg_mgr.get()

    state = RuntimeState(
        initial_mode=MODE_ALIASES[mode_key],
        initial_product_id=args.product_id,
    )
    store = SqliteStore(args.db)

    # SHAI 클라이언트 + upload worker
    shai_client = ShaiClient(
        base_url=cfg.shai.base_url, timeout_sec=cfg.shai.timeout_sec,
    )
    upload_worker = UploadWorker(
        store=store,
        client=shai_client,
        state=state,
        lcpmt_no=cfg.shai.lcpmt_no,
        apiky_nm=cfg.shai.apiky_nm,
        enabled=cfg.shai.enabled,
        poll_interval_sec=cfg.shai.poll_interval_sec,
        batch_size=cfg.shai.batch_size,
        max_record_age_sec=cfg.shai.max_record_age_sec,
    )
    upload_worker.start()

    # config 변경 시 worker 즉시 반영 + client base_url 변경 시 재생성
    _client_ref = {"c": shai_client}

    def _on_shai_change(shai_cfg) -> None:
        # base_url 또는 timeout 변경 = client 재생성
        old_client = _client_ref["c"]
        if (shai_cfg.base_url != old_client._base_url
                or abs(shai_cfg.timeout_sec - old_client._client.timeout.read) > 0.01):
            new_client = ShaiClient(
                base_url=shai_cfg.base_url, timeout_sec=shai_cfg.timeout_sec,
            )
            upload_worker._client = new_client  # 단순 swap (실 환경엔 메서드 추가 권장)
            _client_ref["c"] = new_client
            try:
                old_client.close()
            except Exception:
                pass
        upload_worker.reconfigure(
            enabled=shai_cfg.enabled,
            lcpmt_no=shai_cfg.lcpmt_no,
            apiky_nm=shai_cfg.apiky_nm,
            poll_interval_sec=shai_cfg.poll_interval_sec,
            batch_size=shai_cfg.batch_size,
            max_record_age_sec=shai_cfg.max_record_age_sec,
        )

    cfg_mgr.add_shai_listener(_on_shai_change)

    # infra_id = CLI 우선, 없으면 config 값
    effective_infra_id = args.infra_id or cfg.infra_id

    web = WebServer(
        state=state,
        store=store,
        infra_id=effective_infra_id,
        host=args.host,
        port=args.port,
        show_inject=not args.no_inject,
        config_mgr=cfg_mgr,
        upload_worker=upload_worker,
    )
    web.start()

    # config 시스템 필드 변경 시 WebServer 의 DEMO inject 용 infra_id 도 즉시 반영
    def _on_system_change(app_cfg) -> None:
        web._server.deps["infra_id"] = app_cfg.infra_id  # type: ignore[attr-defined]

    cfg_mgr.add_system_listener(_on_system_change)

    print(f"web_demo 시작 — http://{args.host}:{args.port}")
    print(f"DB: {args.db}")
    print(f"config: {args.config}/embedmetal.json")
    print(f"infra_id={effective_infra_id} mode={state.mode.value} pid={state.product_id!r}")
    print(f"SHAI enabled={cfg.shai.enabled} base={cfg.shai.base_url}")
    print("Ctrl+C 종료.")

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
        upload_worker.stop()
        web.stop()
        _client_ref["c"].close()
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
