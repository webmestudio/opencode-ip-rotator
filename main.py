# /// script
# dependencies = [
#   "fastapi>=0.100.0",
#   "uvicorn[standard]>=0.20.0",
#   "pydantic>=2.0.0",
#   "curl_cffi>=0.7.0",
#   "jinja2>=3.0.0",
#   "prometheus-client>=0.19.0",
# ]
# requires-python = ">=3.10"
# ///

"""OpenCode IP Rotator & Proxy Server — unified entry point.

Run everything with a single command:

    uv run --no-project main.py

This starts, in one process:

* the FastAPI proxy server (``server.py``) on ``$PORT`` (default ``8000``),
* the Cloudflare WARP IP rotator — health checks, periodic rotation, and the
  remote rotate HTTP endpoint on port 8001,
* an OpenCode free-tier limit watchdog that logs new usage-limit hits.

OpenCode enforces its free tier per public IP. When upstream returns a
``FreeUsageLimitError`` / HTTP 429, the proxy increments
``metrics["rate_limited_requests"]`` and ``services.upstream`` rotates the
egress IP once (cooldown: ``ROTATE_ON_429_COOLDOWN``). The watchdog only
observes the metric; it must not rotate again, or every 429 would trigger a
second disconnect/reconnect cycle within seconds.
"""

import logging
import os
import signal
import threading

import uvicorn

from server import app
from rotator import (
    get_egress_ip,
    load_proxy_list,
    health_check_loop,
    periodic_rotation_loop,
    start_rotator_http_server,
    ensure_warp_connected,
    request_shutdown,
    _cleanup_warp,
    CHECK_ENDPOINT,
    CHECK_INTERVAL,
    PERIODIC_ROTATION_INTERVAL,
    INITIAL_RETRY_DELAY,
    MAX_RETRIES,
)
from core.metrics import metrics
from core.settings import get_egress_mode, is_warp_enabled

log = logging.getLogger("opencode-ip-rotator")

PORT = int(os.environ.get("PORT", "8000"))
WATCHDOG_INTERVAL = float(os.environ.get("LIMIT_WATCHDOG_INTERVAL", "3"))

_last_rate_limited = 0
_limit_state_lock = threading.Lock()


def _record_limit_baseline() -> None:
    """Snapshot the rate-limit counter so only *new* limit hits are reported."""
    global _last_rate_limited
    with _limit_state_lock:
        _last_rate_limited = int(metrics.get("rate_limited_requests", 0))


def check_opencode_limit_and_rotate() -> None:
    """Report new OpenCode free-tier limit hits without rotating.

    Rotation on a 429 is handled once by ``services.upstream.trigger_ip_rotation``
    (throttled by ``ROTATE_ON_429_COOLDOWN``). Rotating here as well made every
    429 trigger a second disconnect/reconnect cycle seconds after the first,
    and it ignored ``ROTATE_ON_429=0``.
    """
    global _last_rate_limited
    with _limit_state_lock:
        current = int(metrics.get("rate_limited_requests", 0))
        if current <= _last_rate_limited:
            return
        _last_rate_limited = current

    log.warning(
        "OpenCode free-tier usage limit detected "
        "(rate_limited_requests=%d); rotation is handled by the upstream 429 "
        "path (ROTATE_ON_429 / ROTATE_ON_429_COOLDOWN).",
        current,
    )


def limit_watchdog(stop_event: threading.Event) -> None:
    """Background loop: log new OpenCode limit hits (no rotation)."""
    _record_limit_baseline()
    log.info(
        "OpenCode limit watchdog started (interval=%.fs, observation only).",
        WATCHDOG_INTERVAL,
    )
    while not stop_event.is_set():
        if stop_event.wait(WATCHDOG_INTERVAL):
            break
        check_opencode_limit_and_rotate()


_proxy_server = None
_proxy_server_lock = threading.Lock()
_shutdown_requested = False


def run_proxy_server() -> None:
    global _proxy_server
    log.info("Starting FastAPI proxy server on 0.0.0.0:%d", PORT)
    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=PORT,
        log_level="warning",
        # Give in-flight requests (dashboard polling, streams) time to finish
        # before the event loop and its default executor are torn down.
        timeout_graceful_shutdown=10,
    )
    server = uvicorn.Server(config)
    with _proxy_server_lock:
        _proxy_server = server
        if _shutdown_requested:
            server.should_exit = True
    server.run()


def _stop_proxy_server() -> None:
    global _shutdown_requested
    with _proxy_server_lock:
        _shutdown_requested = True
        server = _proxy_server
    if server is not None:
        server.should_exit = True


def warp_startup_connect() -> None:
    """Reconnect WARP before requests are routed through its SOCKS proxy."""
    if not is_warp_enabled():
        log.info(
            "WARP disabled (egress_mode=%s); running without WARP.",
            get_egress_mode(),
        )
        return
    try:
        if ensure_warp_connected():
            log.info("WARP tunnel ready for egress.")
        else:
            log.warning(
                "WARP tunnel not ready at startup; proxy selection will bypass "
                "it until a rotation reconnects it."
            )
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("Startup WARP connect failed: %s", exc)


def main() -> None:
    load_proxy_list()
    mode = get_egress_mode()
    ip = get_egress_ip()
    log.info(
        "Starting OpenCode IP Rotator & Proxy Server (egress_mode: %s | initial public IP: %s)",
        mode,
        ip,
    )

    stop_event = threading.Event()

    def _handle_signal(signum, frame):
        # Never call sys.exit() here: uvicorn runs in its own thread and must
        # be allowed to drain in-flight requests. sys.exit() from the signal
        # handler started interpreter shutdown, which killed the default
        # executor while asyncio.to_thread() calls were still pending
        # ("cannot schedule new futures after shutdown").
        log.warning("Received signal %s, shutting down...", signum)
        stop_event.set()
        _stop_proxy_server()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    proxy_thread = threading.Thread(
        target=run_proxy_server,
        daemon=True,
        name="fastapi-proxy",
    )
    threads = [
        threading.Thread(
            target=warp_startup_connect,
            daemon=True,
            name="warp-startup-connect",
        ),
        threading.Thread(
            target=health_check_loop,
            args=(CHECK_ENDPOINT, CHECK_INTERVAL, INITIAL_RETRY_DELAY, MAX_RETRIES, stop_event),
            daemon=True,
            name="warp-health-check",
        ),
        threading.Thread(
            target=periodic_rotation_loop,
            args=(PERIODIC_ROTATION_INTERVAL, stop_event),
            daemon=True,
            name="warp-periodic-rotation",
        ),
        threading.Thread(
            target=start_rotator_http_server,
            daemon=True,
            name="warp-rotator-http",
        ),
        threading.Thread(
            target=limit_watchdog,
            args=(stop_event,),
            daemon=True,
            name="opencode-limit-watchdog",
        ),
    ]

    for thread in threads:
        thread.start()
    proxy_thread.start()

    try:
        while not stop_event.wait(0.5):
            pass
    except KeyboardInterrupt:
        log.info("Shutting down OpenCode IP Rotator & Proxy Server...")
        stop_event.set()
    finally:
        stop_event.set()
        request_shutdown()
        _stop_proxy_server()
        # Wait for uvicorn to finish in-flight work before the interpreter
        # shuts down the executor used by asyncio.to_thread().
        if proxy_thread.is_alive():
            proxy_thread.join(timeout=15)
        for thread in threads:
            thread.join(timeout=2)
        # WARP is disconnected only after requests have drained, so active
        # streams are not cut off mid-response.
        _cleanup_warp()


if __name__ == "__main__":
    main()
