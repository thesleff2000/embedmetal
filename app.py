"""app.py — 단일 프로세스 통합 진입점.

GPIO acquire + matcher + processor + store + upload + web 를 1 프로세스에서 조립.
RuntimeState 1개 = mode / running / infra_id 가 전 레이어 공유 =
    Web UI 에서 mode 바꾸면 실 GPIO record 도 그 mode 로 즉시 기록 (TEST 모드 작동).

기존 web_demo.py (web+upload) + pipeline_test.py (gpio+matcher+processor) 통합.

실행:
    python3 app.py
    python3 app.py --config config --db data/metal.db --port 8080

설정:
    config/embedmetal.json 에서 infra_id / 핀 / pull / matcher / shai 등 로드.
    핀 번호·pull 변경 = 재시작 필요. infra_id / shai / mode 등 = 런타임 반영.
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import signal
import sys
import threading
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE / "src"))

from embedmetal.acquire import EdgeAcquirer  # noqa: E402
from embedmetal.cfnet import CfdiInputs  # noqa: E402
from embedmetal.config import ConfigManager  # noqa: E402
from embedmetal.matcher import Matcher  # noqa: E402
from embedmetal.processor import Processor  # noqa: E402
from embedmetal.record import Mode, Record  # noqa: E402
from embedmetal.shai import ShaiClient  # noqa: E402
from embedmetal.state import RuntimeState  # noqa: E402
from embedmetal.store import SqliteStore  # noqa: E402
from embedmetal.upload import UploadWorker  # noqa: E402
from embedmetal.web import WebServer  # noqa: E402


def _setup_logging(log_path: str | None, verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)
    if log_path:
        p = Path(log_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            p, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8",
        )
        fh.setFormatter(fmt)
        root.addHandler(fh)


def _pull_args(pull: str, active: str):
    if pull == "up":
        return True, None
    if pull == "down":
        return False, None
    return None, (active == "high")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="app",
        description="embedmetal 통합 — GPIO + matcher + store + upload + web (1 프로세스)",
    )
    p.add_argument("--config", default=str(_HERE / "config"),
                   help="config 디렉토리 (embedmetal.json)")
    p.add_argument("--db", default=None, help="SQLite 경로 (미지정 시 config.db_path)")
    p.add_argument("--host", default=None, help="web bind host (미지정 시 config)")
    p.add_argument("--port", type=int, default=None, help="web port (미지정 시 config)")
    p.add_argument("--no-inject", action="store_true",
                   help="DEMO 가짜 주입 버튼 비활성 (실 GPIO 운영)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    cfg_mgr = ConfigManager(config_dir=args.config)
    cfg = cfg_mgr.get()

    db_path = args.db or cfg.db_path
    host = args.host or cfg.web.host
    port = args.port if args.port is not None else cfg.web.port

    _setup_logging(cfg.log_path, args.verbose)
    log = logging.getLogger("app")

    # ── 공유 컴포넌트 ──────────────────────────────────────
    state = RuntimeState(initial_mode=Mode.PRODUCT)
    store = SqliteStore(db_path)

    shai_client = ShaiClient(
        base_url=cfg.shai.base_url, timeout_sec=cfg.shai.timeout_sec,
    )
    upload_worker = UploadWorker(
        store=store, client=shai_client,
        state=state,
        lcpmt_no=cfg.shai.lcpmt_no, apiky_nm=cfg.shai.apiky_nm,
        enabled=cfg.shai.enabled,
        poll_interval_sec=cfg.shai.poll_interval_sec,
        batch_size=cfg.shai.batch_size,
        max_record_age_sec=cfg.shai.max_record_age_sec,
    )

    def on_record(r: Record) -> None:
        store.insert(r)
        siren_part = (
            f" delay={r.match_delay_ms:5.1f}ms"
            if r.siren_started_at is not None else ""
        )
        anomaly_part = f" anomaly={r.anomaly_kind}" if r.anomaly_kind else ""
        log.info(
            "[%s] %s mode=%s cd=%s msrmt=%s dur=%.0fms%s%s",
            r.infra_id, r.category.value, r.mode.value,
            r.limit_crtr_artcl_cd, r.msrmt_vl or "-",
            r.photo_duration_ms, siren_part, anomaly_part,
        )

    processor = Processor(
        state=state, infra_id=cfg.infra_id, handler=on_record,
    )
    matcher = Matcher(
        handler=processor.on_detection,
        pending_timeout_sec=cfg.pending_timeout_sec,
        post_siren_ignore_sec=cfg.post_siren_ignore_sec,
        max_pending=cfg.max_pending,
        mode_provider=lambda: state.mode,  # photo↓ 시점 mode 캡처 (느린 벨트 대응)
    )

    if cfg.input_backend not in ("gpio", "cfnet"):
        raise ValueError(f"Unknown input backend: {cfg.input_backend}")
    cfdi = None
    if cfg.input_backend == "cfnet":
        cfdi = CfdiInputs(cfg.cfnet_address, cfg.cfnet_photo_channel,
                          cfg.cfnet_siren_channel, cfg.bounce_ms)
    pull_up, active_state = _pull_args(cfg.pull, cfg.active)
    photo = EdgeAcquirer(
        source="photo", pin=cfg.cfnet_photo_channel if cfdi else cfg.photo_pin,
        handler=matcher.on_photo,
        pull_up=pull_up, active_state=active_state,
        bounce_ms=cfg.bounce_ms,
        min_duration_ms=cfg.min_duration_ms,
        max_duration_ms=cfg.max_duration_ms,
        button=cfdi.photo if cfdi else None,
    )
    siren = EdgeAcquirer(
        source="siren", pin=cfg.cfnet_siren_channel if cfdi else cfg.siren_pin,
        handler=matcher.on_siren,
        pull_up=pull_up, active_state=active_state,
        bounce_ms=cfg.bounce_ms,
        latch_mode=True,
        button=cfdi.siren if cfdi else None,
    )
    if cfdi:
        cfdi.start()

    stop_event = threading.Event()
    restart_event = threading.Event()

    def request_restart() -> None:
        restart_event.set()
        stop_event.set()

    web = WebServer(
        state=state, store=store, infra_id=cfg.infra_id,
        host=host, port=port,
        show_inject=not args.no_inject,
        config_mgr=cfg_mgr, upload_worker=upload_worker,
        comm_credential_file=Path(args.config) / "comm-password.hash",
        on_restart=request_restart,
    )

    # ── config 변경 listener (단일 프로세스 = 즉시 반영) ──
    _client_ref = {"c": shai_client}

    def _on_shai_change(s) -> None:
        old = _client_ref["c"]
        if s.base_url != old._base_url:
            nc = ShaiClient(base_url=s.base_url, timeout_sec=s.timeout_sec)
            upload_worker._client = nc
            _client_ref["c"] = nc
            try:
                old.close()
            except Exception:
                pass
        upload_worker.reconfigure(
            enabled=s.enabled, lcpmt_no=s.lcpmt_no, apiky_nm=s.apiky_nm,
            poll_interval_sec=s.poll_interval_sec, batch_size=s.batch_size,
            max_record_age_sec=s.max_record_age_sec,
        )

    def _on_system_change(c) -> None:
        processor.set_infra_id(c.infra_id)
        web._server.deps["infra_id"] = c.infra_id  # type: ignore[attr-defined]

    cfg_mgr.add_shai_listener(_on_shai_change)
    cfg_mgr.add_system_listener(_on_system_change)

    # ── 시작 ──────────────────────────────────────────────
    upload_worker.start()
    web.start()

    print(f"embedmetal app 시작 — http://{host}:{port}")
    print(f"  config={args.config}/embedmetal.json  db={db_path}")
    if cfdi:
        print(f"  infra_id={cfg.infra_id} CFNET address={cfg.cfnet_address} "
              f"photo={cfg.cfnet_photo_channel} siren={cfg.cfnet_siren_channel}")
    else:
        print(f"  infra_id={cfg.infra_id} photo=GPIO{cfg.photo_pin} "
              f"siren=GPIO{cfg.siren_pin} pull={cfg.pull}")
    print(f"  matcher pending_timeout={cfg.pending_timeout_sec}s "
          f"ignore={cfg.post_siren_ignore_sec}s")
    print(f"  SHAI enabled={cfg.shai.enabled} base={cfg.shai.base_url}")
    print("Ctrl+C 종료.")

    def _on_signal(signum, _frame) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _on_signal)
    try:
        signal.signal(signal.SIGTERM, _on_signal)
    except (AttributeError, ValueError):
        pass

    try:
        while not stop_event.wait(0.1):
            if cfdi and cfdi.error is not None:
                raise RuntimeError("CFNET input read failed") from cfdi.error
    finally:
        log.info("종료 중...")
        if cfdi:
            cfdi.close()
        photo.close()
        siren.close()
        matcher.close()
        upload_worker.stop()
        web.stop()
        _client_ref["c"].close()
        store.close()
        log.info("종료 완료")
    return 1 if restart_event.is_set() else 0


if __name__ == "__main__":
    raise SystemExit(main())
