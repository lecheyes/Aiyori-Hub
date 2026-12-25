"""Ponto de entrada Sidecar do Aiyori Hub para integração com Tauri v2.

Uso:
    python -m hub.sidecar [--host 127.0.0.1] [--port 0] [--parent-pid PID] [--log-file PATH]

Quando o servidor conclui o startup/lifespan, emite uma única linha JSON prefixada
em ``stdout`` (com ``flush=True``):

    AIYORI_SIDECAR_READY {"host": "127.0.0.1", "port": 18770, "version": "1.0.0"}
"""
from __future__ import annotations

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import signal
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import uvicorn

from . import __version__
from . import config as cfgmod
from . import paths as pathmod
from . import platform_os

READY_PREFIX = "AIYORI_SIDECAR_READY"
SHUTDOWN_COMMAND = "AIYORI_SIDECAR_SHUTDOWN"
DEFAULT_WATCHDOG_INTERVAL = 1.0
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 3
_HANDLER_ATTR = "_aiyori_sidecar_handler"

_log = logging.getLogger("aiyori.sidecar")


def pick_free_port(host: str = "127.0.0.1") -> int:
    """Reserva e devolve uma porta TCP livre em ``host``."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def resolve_port(port: int | None, host: str = "127.0.0.1", default_port: int | None = None) -> int:
    """Resolve a porta efetiva (``0`` seleciona porta efêmera livre; ``None`` usa env/config)."""
    if port is None:
        if default_port is not None:
            return int(default_port)
        env_port = (os.environ.get("AIYORI_HUB_PORT") or "").strip()
        if env_port.isdigit():
            val = int(env_port)
            if 1 <= val <= 65535:
                return val
        return int(cfgmod.load_config().get("port") or cfgmod.HUB_PORT)
    value = int(port)
    if value == 0:
        return pick_free_port(host)
    if value < 0 or value > 65535:
        raise ValueError(f"porta inválida: {value}")
    return value


def format_ready_line(host: str, port: int, version: str = __version__) -> str:
    """Monta a linha estruturada de prontidão consumida pelo processo pai (Tauri v2)."""
    payload = {"host": str(host), "port": int(port), "version": str(version)}
    return f"{READY_PREFIX} {json.dumps(payload, ensure_ascii=False)}"


def emit_ready(host: str, port: int, version: str = __version__, *, stream=None) -> str:
    """Emite a linha ``AIYORI_SIDECAR_READY`` com flush imediato."""
    line = format_ready_line(host, port, version)
    out = sys.stdout if stream is None else stream
    if out is not None:
        out.write(line + "\n")
        out.flush()
    return line


class _LogStream:
    """Stream seguro para processos sem console: evita ``None`` e responde ``isatty() == False``."""

    encoding = "utf-8"

    def __init__(self, logger: logging.Logger, level: int) -> None:
        self._logger = logger
        self._level = level

    def write(self, msg: str) -> int:
        if not msg:
            return 0
        for raw_line in str(msg).splitlines():
            line = raw_line.strip()
            if line:
                self._logger.log(self._level, line)
        return len(msg)

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False


def configure_sidecar_logging(
    log_file: Path | None = None,
    *,
    log_dir: Path | None = None,
    redirect_stdio: bool | None = None,
) -> Path:
    """Configura log rotativo em ``data/logs/hub.log`` e redireciona stdio nulo (``stdout=None``/``stderr=None``)."""
    if log_file is not None:
        target_file = Path(log_file)
        target_file.parent.mkdir(parents=True, exist_ok=True)
    else:
        target_dir = Path(log_dir) if log_dir is not None else (pathmod.user_data_dir() / "logs")
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = target_dir / "hub.log"

    root = logging.getLogger()
    for existing in list(root.handlers):
        if getattr(existing, _HANDLER_ATTR, False):
            root.removeHandler(existing)
            try:
                existing.close()
            except OSError:
                pass

    handler = RotatingFileHandler(
        target_file,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    setattr(handler, _HANDLER_ATTR, True)
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)

    stdio_logger = logging.getLogger("aiyori.stdio")
    if redirect_stdio is True or (redirect_stdio is None and sys.stdout is None):
        sys.stdout = _LogStream(stdio_logger, logging.INFO)  # type: ignore[assignment]
    if redirect_stdio is True or (redirect_stdio is None and sys.stderr is None):
        sys.stderr = _LogStream(stdio_logger, logging.ERROR)  # type: ignore[assignment]
    return target_file


def start_parent_watchdog(
    parent_pid: int,
    on_parent_dead: Callable[[], None],
    *,
    interval: float = DEFAULT_WATCHDOG_INTERVAL,
    stop_event: threading.Event | None = None,
    is_alive_fn: Callable[[int], bool] | None = None,
) -> tuple[threading.Thread, threading.Event]:
    """Inicia thread daemon leve que dispara ``on_parent_dead`` se ``parent_pid`` encerrar."""
    if not isinstance(parent_pid, int) or isinstance(parent_pid, bool) or parent_pid <= 0:
        raise ValueError(f"parent_pid inválido: {parent_pid!r}")

    stop = stop_event if stop_event is not None else threading.Event()
    alive = is_alive_fn if is_alive_fn is not None else platform_os.is_pid_alive
    poll = max(0.02, float(interval))

    def _watch() -> None:
        while not stop.is_set():
            if not alive(parent_pid):
                _log.info("Processo pai (%s) encerrou; finalizando sidecar.", parent_pid)
                on_parent_dead()
                return
            stop.wait(poll)

    thread = threading.Thread(target=_watch, name="aiyori-parent-watchdog", daemon=True)
    thread.start()
    return thread, stop


def start_stdin_shutdown_listener(
    on_shutdown: Callable[[], None],
    *,
    stream=None,
) -> threading.Thread | None:
    """Inicia listener daemon em ``stdin`` para encerramento gracioso via ``AIYORI_SIDECAR_SHUTDOWN``."""
    inp = sys.stdin if stream is None else stream
    if inp is None:
        return None
    try:
        if inp.isatty():
            return None
    except Exception:  # noqa: BLE001
        return None

    def _listen() -> None:
        try:
            for raw in inp:
                if str(raw).strip() == SHUTDOWN_COMMAND:
                    _log.info("Comando de encerramento recebido via stdin; finalizando sidecar.")
                    on_shutdown()
                    return
        except (OSError, ValueError):
            return

    thread = threading.Thread(target=_listen, name="aiyori-stdin-shutdown", daemon=True)
    thread.start()
    return thread


class _SidecarServer(uvicorn.Server):
    """Subclasse mínima do Uvicorn que sinaliza prontidão imediatamente após o startup/lifespan."""

    def __init__(self, config: uvicorn.Config, on_ready: Callable[[], None] | None = None) -> None:
        super().__init__(config)
        self._on_ready = on_ready

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self.started and self._on_ready is not None:
            self._on_ready()


def run_sidecar(
    *,
    host: str = "127.0.0.1",
    port: int | None = None,
    parent_pid: int | None = None,
    log_file: Path | None = None,
    watchdog_interval: float = DEFAULT_WATCHDOG_INTERVAL,
) -> int:
    """Inicia o servidor FastAPI em modo sidecar com linha de prontidão e watchdog opcional."""
    configure_sidecar_logging(log_file)
    actual_port = resolve_port(port, host)
    if parent_pid is not None and (not isinstance(parent_pid, int) or isinstance(parent_pid, bool) or parent_pid <= 0):
        raise ValueError(f"parent_pid inválido: {parent_pid!r}")

    from .server import create_app

    app = create_app()
    app.state.bind_host = host
    app.state.port = actual_port

    config = uvicorn.Config(
        app,
        host=host,
        port=actual_port,
        log_level="warning",
        log_config=None,
    )
    server = _SidecarServer(config, on_ready=lambda: emit_ready(host, actual_port, __version__))
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    stop_event = threading.Event()
    watchdog_thread: threading.Thread | None = None
    prev_handlers: dict[int, object] = {}

    if threading.current_thread() is threading.main_thread():
        def _handle_signal(_signum, _frame) -> None:
            server.should_exit = True
            stop_event.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                prev_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _handle_signal)
            except (OSError, ValueError):
                pass

    if parent_pid is not None:
        watchdog_thread, _ = start_parent_watchdog(
            parent_pid,
            on_parent_dead=lambda: setattr(server, "should_exit", True),
            interval=watchdog_interval,
            stop_event=stop_event,
        )

    start_stdin_shutdown_listener(
        lambda: (setattr(server, "should_exit", True), stop_event.set())
    )

    try:
        server.run()
    finally:
        stop_event.set()
        if watchdog_thread is not None and watchdog_thread.is_alive():
            watchdog_thread.join(timeout=2.0)
        for sig, prev in prev_handlers.items():
            try:
                signal.signal(sig, prev)  # type: ignore[arg-type]
            except (OSError, ValueError):
                pass

    if not server.started and not server.should_exit:
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    default_host = (os.environ.get("AIYORI_HUB_HOST") or "").strip() or "127.0.0.1"
    ap = argparse.ArgumentParser(description="Aiyori Hub (Sidecar)")
    ap.add_argument("--host", default=default_host, help="Endereço de bind (padrão: 127.0.0.1)")
    ap.add_argument("--port", type=int, default=None, help="Porta HTTP (0 = porta efêmera livre)")
    ap.add_argument("--parent-pid", type=int, default=None, help="PID do processo pai para watchdog")
    ap.add_argument("--log-file", default=None, help="Caminho explícito do arquivo de log")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    log_path = Path(args.log_file) if args.log_file else None
    return run_sidecar(
        host=args.host,
        port=args.port,
        parent_pid=args.parent_pid,
        log_file=log_path,
    )


if __name__ == "__main__":
    raise SystemExit(main())
