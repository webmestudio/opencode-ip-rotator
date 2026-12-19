import asyncio
import json
import logging
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any, Dict
from urllib.request import Request as URLRequest, urlopen

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from core.config import WARP_ROTATOR_URL
from core.db import get_recent_ips, load_all_usage
from core.metrics import STARTUP_TIME, metrics
from core.settings import (
    VALID_EGRESS_MODES,
    get_egress_mode,
    is_warp_enabled,
    set_egress_mode,
)
import rotator
from rotator import get_egress_ip, get_ip_location, get_public_ip_via_proxy
from services.discovery import get_default_model, get_discovered_models
from services.proxy_pool import list_managed_proxies, proxy_pool_size

log = logging.getLogger("routes.system")
router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))

# The live dashboard stream polls every second. Probing the egress IP and the
# location API on every tick would be slow and hammer those services, so cache
# the result briefly. The cache is invalidated as soon as the rotator reports a
# new verified IP.
_ip_cache_lock = threading.Lock()
_ip_cache: Dict[str, Any] = {"ip": None, "loc": {}, "ts": 0.0}
_IP_CACHE_TTL = float(os.environ.get("DASHBOARD_IP_CACHE_TTL", "15"))
_DASHBOARD_STREAM_INTERVAL = max(
    0.25, float(os.environ.get("DASHBOARD_STREAM_INTERVAL", "1"))
)


def get_lan_ip() -> str:
    """Detect the machine's LAN IP address.

    Opens a UDP connection to a public DNS server (no packets actually sent)
    so the local socket binds to the interface used for outbound traffic.
    Falls back to 127.0.0.1 if detection fails.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


class SettingsPayload(BaseModel):
    egress_mode: str


def _invalidate_ip_cache() -> None:
    with _ip_cache_lock:
        _ip_cache.update({"ip": None, "loc": {}, "ts": 0.0})


def _settings_response() -> Dict[str, Any]:
    mode = get_egress_mode()
    return {
        "egress_mode": mode,
        "warp_enabled": mode == "auto",
        "available_modes": list(VALID_EGRESS_MODES),
    }


def _configured_probe_proxy() -> Dict[str, str] | None:
    """Return a configured outbound proxy dict to probe public IP, if any."""
    if get_egress_mode() == "direct":
        return None
    managed = list_managed_proxies()
    if managed:
        url = managed[0]
        return {"http": url, "https": url}
    env_proxies = [
        p.strip() for p in os.environ.get("PROXY_LIST", "").split(",") if p.strip()
    ]
    if env_proxies:
        url = env_proxies[0]
        if "://" not in url:
            url = f"http://{url}"
        return {"http": url, "https": url}
    custom_proxy = os.environ.get("CUSTOM_OUTBOUND_PROXY", "").strip()
    if custom_proxy:
        if "://" not in custom_proxy:
            custom_proxy = f"http://{custom_proxy}"
        return {"http": custom_proxy, "https": custom_proxy}
    return None


def _get_ip_and_location():
    """Blocking external lookups; always call via asyncio.to_thread."""
    now = time.time()
    probe_proxy = _configured_probe_proxy()
    rotator_ip = (
        getattr(rotator, "_current_ip", None)
        if (is_warp_enabled() and probe_proxy is None)
        else None
    )
    with _ip_cache_lock:
        cached_ip = _ip_cache["ip"]
        fresh = now - _ip_cache["ts"] < _IP_CACHE_TTL
        if fresh and (not rotator_ip or rotator_ip == cached_ip):
            return cached_ip, _ip_cache["loc"]

    # When an outbound proxy is configured, probe through it so the dashboard
    # shows the real egress IP used by upstream requests.
    if probe_proxy is not None:
        ip = get_public_ip_via_proxy(probe_proxy) or cached_ip or get_egress_ip()
    elif rotator_ip and rotator_ip != cached_ip:
        ip = rotator_ip
    else:
        ip = get_egress_ip() or rotator_ip
    loc = get_ip_location(ip) if ip and ip != "Unknown" else {}
    with _ip_cache_lock:
        _ip_cache.update({"ip": ip, "loc": loc, "ts": now})
    return ip, loc


def _get_warp_status() -> Dict[str, Any] | None:
    """Fetch rotator status, trying the configured URL then localhost.

    Native runs start the rotator HTTP listener on 127.0.0.1:8001, while
    WARP_ROTATOR_URL defaults to the Docker service name (warp-rotator),
    which does not resolve outside Docker. Without this fallback the
    dashboard reports rotation_count=null even though rotations are running.
    """
    bases = []
    for base in (WARP_ROTATOR_URL, "http://127.0.0.1:8001"):
        if not base:
            continue
        normalized = base.rstrip("/")
        if normalized not in bases:
            bases.append(normalized)
    for base in bases:
        try:
            request = URLRequest(
                f"{base}/status",
                headers={"Accept": "application/json"},
            )
            with urlopen(request, timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if isinstance(payload, dict):
            return payload
    return None


def _fast_warp_status() -> Dict[str, Any] | None:
    """Rotator status without the HTTP round-trip when it runs in-process.

    Native runs (``main.py``) start the rotator listener inside this same
    process, so reading its globals is instant. Only Docker/proxy-only setups
    need the HTTP probe, which can block for seconds on DNS timeouts.
    """
    if getattr(rotator, "_http_server_started", False):
        return {
            "status": "healthy",
            "current_ip": getattr(rotator, "_current_ip", None),
            "rotations": rotator.rotation_count,
        }
    return _get_warp_status()


@router.get("/health")
@router.get("/status")
async def health_check():
    models = get_discovered_models()
    return {
        "status": "healthy",
        "timestamp": int(time.time()),
        "uptime_seconds": int(time.time() - STARTUP_TIME),
        "discovered_models_count": len(models),
    }


@router.get("/discovery")
async def discovery():
    """Return client connection info for automatic setup.

    Used by setup-client.bat so users don't have to type the server IP
    manually on every client machine.
    """
    lan_ip = await asyncio.to_thread(get_lan_ip)
    port = int(os.environ.get("PORT", "8000"))
    base_url = f"http://{lan_ip}:{port}/v1"
    return {
        "base_url": base_url,
        "api_key": "sk-local",
        "default_model": get_default_model(),
        "dashboard_url": f"http://{lan_ip}:{port}/dashboard",
        "port": port,
        "lan_ip": lan_ip,
    }


@router.get("/settings")
async def get_settings():
    return _settings_response()


@router.put("/settings")
async def update_settings(payload: SettingsPayload):
    previous_mode = get_egress_mode()
    try:
        new_mode = set_egress_mode(payload.egress_mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if new_mode != previous_mode:
        _invalidate_ip_cache()
        if new_mode == "auto" and getattr(rotator, "_http_server_started", False):
            threading.Thread(
                target=rotator.ensure_warp_connected,
                daemon=True,
                name="warp-mode-reconnect",
            ).start()
    return _settings_response()


@router.get("/metrics")
async def get_metrics(request: Request):
    accept = request.headers.get("accept", "")
    if "text/plain" in accept or "openmetrics" in accept:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    # JSON metrics for test.py and dashboard. External IP lookups can take
    # seconds; keep them off the event loop.
    ip, loc = await asyncio.to_thread(_get_ip_and_location)
    warp_enabled = is_warp_enabled()
    warp_status = await asyncio.to_thread(_get_warp_status) if warp_enabled else None
    warp_rotations = warp_status.get("rotations") if warp_status else None
    models = get_discovered_models()
    return {
        "total_requests": metrics["total_requests"],
        "successful_requests": metrics["successful_requests"],
        "rate_limited_requests": metrics["rate_limited_requests"],
        "failed_requests": metrics["failed_requests"],
        "rotation_count": warp_rotations if isinstance(warp_rotations, int) else rotator.rotation_count,
        "outbound_proxy_count": proxy_pool_size(),
        "egress_mode": get_egress_mode(),
        "warp_enabled": warp_enabled,
        "verified_public_ip": ip,
        "ip_probe_scope": "outbound_proxy" if _configured_probe_proxy() is not None else "proxy_server_default_route",
        "warp_reported_ip": warp_status.get("current_ip") if warp_status else None,
        "location": loc,
        "uptime_seconds": int(time.time() - STARTUP_TIME),
        "discovered_models": [m["id"] for m in models],
    }


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request):
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {},
    )


async def _dashboard_payload() -> Dict[str, Any]:
    egress_mode = get_egress_mode()
    warp_enabled = egress_mode == "auto"
    ip, loc = await asyncio.to_thread(_get_ip_and_location)
    models = get_discovered_models()
    warp_status = await asyncio.to_thread(_fast_warp_status) if warp_enabled else None
    rotation_count = warp_status.get("rotations") if warp_status else None
    if not isinstance(rotation_count, int) or isinstance(rotation_count, bool):
        rotation_count = None
    # Native runs (main.py) host the rotator in this same process, so its
    # in-memory counter is authoritative even if the HTTP status probe fails.
    in_process_rotations = rotator.rotation_count
    in_process_rotator = bool(getattr(rotator, "_http_server_started", False))
    if warp_enabled and rotation_count is None and (in_process_rotator or in_process_rotations > 0):
        rotation_count = in_process_rotations
    if not warp_enabled:
        rotator_status = "disabled"
    elif warp_status is not None or in_process_rotator or in_process_rotations > 0:
        rotator_status = "online"
    else:
        rotator_status = "unavailable"
    return {
        "verified_ip": ip,
        "ip_probe_scope": "outbound_proxy" if _configured_probe_proxy() is not None else "proxy_server_default_route",
        "warp_reported_ip": warp_status.get("current_ip") if warp_status else None,
        "location": loc,
        "egress_mode": egress_mode,
        "warp_enabled": warp_enabled,
        "total_requests": metrics["total_requests"],
        "successful_requests": metrics["successful_requests"],
        "rate_limited_requests": metrics["rate_limited_requests"],
        "rotation_count": rotation_count,
        "rotator_status": rotator_status,
        "uptime_seconds": int(time.time() - STARTUP_TIME),
        "active_models_count": len(models),
        "default_model": get_default_model(),
        "models": models,
        "model_usage": await asyncio.to_thread(load_all_usage),
        "recent_ips": await asyncio.to_thread(get_recent_ips, 10),
    }


@router.get("/dashboard/stats")
async def dashboard_stats():
    return await _dashboard_payload()


@router.get("/dashboard/events")
async def dashboard_events(request: Request):
    """Server-Sent Events stream so the dashboard updates without refreshing.

    Emits one JSON snapshot per tick (``DASHBOARD_STREAM_INTERVAL``, default
    1s). The browser falls back to polling if SSE is unavailable.
    """

    async def event_stream():
        while True:
            if await request.is_disconnected():
                break
            try:
                payload = await _dashboard_payload()
            except Exception:  # pragma: no cover - defensive
                log.exception("Failed to build dashboard payload for live stream")
                payload = {"error": "stats unavailable"}
            yield f"data: {json.dumps(payload, default=str)}\n\n"
            await asyncio.sleep(_DASHBOARD_STREAM_INTERVAL)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
