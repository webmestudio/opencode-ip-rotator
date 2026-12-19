import asyncio
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services import proxy_pool

log = logging.getLogger("routes.proxies")
router = APIRouter()


class ProxyPayload(BaseModel):
    proxy: str


class ProxyImportPayload(BaseModel):
    text: Optional[str] = None
    proxies: Optional[List[str]] = None


def _state_payload(extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    entries = [
        {"index": index, "url": url}
        for index, url in enumerate(proxy_pool.list_managed_proxies())
    ]
    payload: Dict[str, Any] = {
        "proxies": entries,
        "managed_count": len(entries),
        "env_count": proxy_pool.env_proxy_count(),
        "pool_size": proxy_pool.proxy_pool_size(),
    }
    if extra:
        payload.update(extra)
    return payload


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, proxy_pool.ProxyNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, proxy_pool.DuplicateProxyError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, proxy_pool.ProxyValidationError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, OSError):
        return HTTPException(status_code=500, detail=f"Failed to write proxy list: {exc}")
    return HTTPException(status_code=500, detail=str(exc))


@router.get("/proxies")
async def list_proxies():
    return _state_payload()


@router.post("/proxies/import")
async def import_proxies(payload: ProxyImportPayload):
    if not (payload.text and payload.text.strip()) and not payload.proxies:
        raise HTTPException(
            status_code=400, detail="Provide 'text' or 'proxies' to import."
        )
    try:
        result = await asyncio.to_thread(
            proxy_pool.import_proxies, payload.text, payload.proxies
        )
    except Exception as exc:
        raise _http_error(exc) from exc
    return _state_payload(result)


@router.post("/proxies", status_code=201)
async def add_proxy(payload: ProxyPayload):
    try:
        proxy, index = await asyncio.to_thread(proxy_pool.add_proxy, payload.proxy)
    except Exception as exc:
        raise _http_error(exc) from exc
    return _state_payload({"added": {"index": index, "url": proxy}})


@router.put("/proxies/{index}")
async def update_proxy(index: int, payload: ProxyPayload):
    try:
        proxy = await asyncio.to_thread(proxy_pool.update_proxy, index, payload.proxy)
    except Exception as exc:
        raise _http_error(exc) from exc
    return _state_payload({"updated": {"index": index, "url": proxy}})


@router.delete("/proxies/{index}")
async def delete_proxy(index: int):
    try:
        removed = await asyncio.to_thread(proxy_pool.delete_proxy, index)
    except Exception as exc:
        raise _http_error(exc) from exc
    return _state_payload({"removed": {"index": index, "url": removed}})
