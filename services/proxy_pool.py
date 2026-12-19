import logging
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from core.config import PROXY_LIST_FILE
from core.settings import get_egress_mode, is_warp_enabled

log = logging.getLogger("services.proxy_pool")
_proxy_pool: List[str] = []
_proxy_index = 0
_proxy_lock = threading.Lock()
_last_proxy_mtimes: Dict[Path, float] = {}
_proxy_list_loaded = False


def _normalize_proxy(line: str) -> str:
    line = line.strip()
    if line and "://" not in line:
        return f"http://{line}"
    return line


def load_proxy_list(force: bool = False) -> None:
    global _proxy_pool, _last_proxy_mtimes, _proxy_list_loaded
    with _proxy_lock:
        files_to_check = [PROXY_LIST_FILE]
        root_file = Path(__file__).resolve().parent.parent / "proxies.txt"
        if root_file != PROXY_LIST_FILE and root_file.exists():
            files_to_check.append(root_file)

        # Per-file mtime tracking: a single shared mtime made the cache
        # miss the second file and miss env-only changes on every call.
        changed = force or not _proxy_list_loaded
        current_mtimes: Dict[Path, float] = {}
        for p_file in files_to_check:
            if p_file.exists():
                try:
                    mtime = p_file.stat().st_mtime
                except OSError:
                    continue
                current_mtimes[p_file] = mtime
                if _last_proxy_mtimes.get(p_file) != mtime:
                    changed = True
        if not changed:
            return

        proxies = []
        for p_file in files_to_check:
            if p_file.exists():
                try:
                    with open(p_file, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if line and not line.startswith("#"):
                                proxies.append(_normalize_proxy(line))
                except Exception as e:
                    log.error("Error reading proxy file %s: %s", p_file, e)

        env_proxies = os.environ.get("PROXY_LIST", "").strip()
        if env_proxies:
            for p in env_proxies.split(","):
                p = p.strip()
                if p:
                    proxies.append(_normalize_proxy(p))

        _last_proxy_mtimes = current_mtimes
        _proxy_list_loaded = True
        _proxy_pool = list(dict.fromkeys(proxies))
        if _proxy_pool:
            log.info("Loaded %d proxies into outbound pool.", len(_proxy_pool))


def proxy_pool_size() -> int:
    load_proxy_list()
    with _proxy_lock:
        return len(_proxy_pool)


def _warp_proxy_port() -> int:
    try:
        return int(os.environ.get("WARP_PROXY_PORT", "40000"))
    except ValueError:
        return 40000


def _warp_proxy_usable(port: int) -> bool:
    """Delegate to the rotator's tunnel check (port open is not enough).

    Lazy import: ``rotator`` configures logging and signal handlers at import
    time, and importing it at module load would create a needless cycle.
    """
    try:
        from rotator import warp_proxy_usable
    except Exception:
        return True  # Cannot verify; keep the previous behavior.
    try:
        return warp_proxy_usable(port)
    except Exception:
        return True


_warn_lock = threading.Lock()
_last_warn_at = 0.0


def _warn_throttled(message: str, *args) -> None:
    global _last_warn_at
    now = time.monotonic()
    with _warn_lock:
        if now - _last_warn_at < 60:
            return
        _last_warn_at = now
    log.warning(message, *args)


def get_next_outbound_proxy() -> Optional[Dict[str, str]]:
    global _proxy_index
    mode = get_egress_mode()
    if mode == "direct":
        return None

    load_proxy_list()
    with _proxy_lock:
        if _proxy_pool:
            proxy_url = _proxy_pool[_proxy_index % len(_proxy_pool)]
            _proxy_index += 1
            return {"http": proxy_url, "https": proxy_url}

    custom_proxy = os.environ.get("CUSTOM_OUTBOUND_PROXY", "").strip()
    if custom_proxy:
        return {"http": custom_proxy, "https": custom_proxy}

    if is_warp_enabled() and not Path("/.dockerenv").exists():
        port = _warp_proxy_port()
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                listening = s.connect_ex(("127.0.0.1", port)) == 0
        except OSError:
            listening = False
        if listening:
            if _warp_proxy_usable(port):
                url = f"socks5://127.0.0.1:{port}"
                return {"http": url, "https": url}
            # WARP keeps the SOCKS port open while unregistered/reconnecting.
            # Routing through it fails every request with curl (97) / SOCKS5
            # reply 4, so fall through to a direct connection instead.
            _warn_throttled(
                "WARP SOCKS proxy on 127.0.0.1:%d is listening but its tunnel "
                "is not connected; bypassing it to avoid SOCKS5 failures.",
                port,
            )
            return None

    if mode == "no-warp":
        return None

    _warn_throttled(
        "No outbound proxy configured; upstream request will egress via the "
        "host IP directly. Set proxies.txt / PROXY_LIST / "
        "CUSTOM_OUTBOUND_PROXY, or REQUIRE_OUTBOUND_PROXY=1 to fail closed."
    )
    return None


# ---------------------------------------------------------------------------
# Proxy list management (CRUD + bulk import)
# ---------------------------------------------------------------------------
_PROXY_SCHEMES = {"http", "https", "socks4", "socks4a", "socks5", "socks5h"}
_file_lock = threading.Lock()


class ProxyValidationError(ValueError):
    """Raised when a proxy URL is malformed or uses an unsupported scheme."""


class DuplicateProxyError(ValueError):
    """Raised when a proxy already exists in the managed list."""


class ProxyNotFoundError(LookupError):
    """Raised when a managed proxy index does not exist."""


def validate_proxy_url(raw: str) -> str:
    """Normalize and validate one proxy URL.

    Accepts ``http(s)://`` and ``socks4/4a/5/5h://`` URLs with an optional
    ``user:password@`` part. A missing scheme defaults to ``http://``.
    """
    if not isinstance(raw, str):
        raise ProxyValidationError("Proxy must be a string.")
    value = raw.strip()
    if not value:
        raise ProxyValidationError("Proxy cannot be empty.")
    if any(ch.isspace() for ch in value):
        raise ProxyValidationError("Proxy cannot contain whitespace.")
    if "://" not in value:
        value = f"http://{value}"
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise ProxyValidationError(f"Invalid proxy URL: {exc}") from exc
    scheme = (parsed.scheme or "").lower()
    if scheme not in _PROXY_SCHEMES:
        supported = ", ".join(sorted(_PROXY_SCHEMES))
        raise ProxyValidationError(
            f"Unsupported proxy scheme '{scheme}'. Use one of: {supported}."
        )
    try:
        _ = parsed.port  # access validates the port range
    except ValueError as exc:
        raise ProxyValidationError(f"Invalid proxy port: {exc}") from exc
    if not parsed.hostname:
        raise ProxyValidationError("Proxy must include a host.")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ProxyValidationError(
            "Proxy URL must not include a path, query, or fragment."
        )
    rest = value.split("://", 1)[1]
    return f"{scheme}://{rest}"


def _read_proxy_lines() -> List[str]:
    path = Path(PROXY_LIST_FILE)
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8") as handle:
        return [line.rstrip("\r\n") for line in handle]


def _write_proxy_lines(lines: List[str]) -> None:
    path = Path(PROXY_LIST_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
            for line in lines:
                handle.write(line + "\n")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _is_proxy_entry_line(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith("#")


def list_managed_proxies() -> List[str]:
    """Return proxies stored in the managed ``PROXY_LIST_FILE`` in order."""
    with _file_lock:
        lines = _read_proxy_lines()
    return [_normalize_proxy(line) for line in lines if _is_proxy_entry_line(line)]


def env_proxy_count() -> int:
    """Number of unique proxies supplied through the ``PROXY_LIST`` env var."""
    entries = {
        _normalize_proxy(part)
        for part in os.environ.get("PROXY_LIST", "").split(",")
        if part.strip()
    }
    return len(entries)


def add_proxy(raw: str) -> tuple[str, int]:
    """Add one proxy to the managed file and reload the pool.

    Returns ``(normalized_proxy, index)``.
    """
    proxy = validate_proxy_url(raw)
    with _file_lock:
        lines = _read_proxy_lines()
        entries = [_normalize_proxy(line) for line in lines if _is_proxy_entry_line(line)]
        if proxy in entries:
            raise DuplicateProxyError(f"Proxy already exists: {proxy}")
        lines.append(proxy)
        _write_proxy_lines(lines)
        index = len(entries)
    log.info("Added managed proxy at index %d.", index)
    load_proxy_list(force=True)
    return proxy, index


def update_proxy(index: int, raw: str) -> str:
    """Replace the managed proxy at ``index``; returns the normalized URL."""
    proxy = validate_proxy_url(raw)
    with _file_lock:
        lines = _read_proxy_lines()
        positions = [i for i, line in enumerate(lines) if _is_proxy_entry_line(line)]
        if index < 0 or index >= len(positions):
            raise ProxyNotFoundError(f"No proxy at index {index}.")
        target = positions[index]
        for pos in positions:
            if pos != target and _normalize_proxy(lines[pos]) == proxy:
                raise DuplicateProxyError(f"Proxy already exists: {proxy}")
        lines[target] = proxy
        _write_proxy_lines(lines)
    log.info("Updated managed proxy at index %d.", index)
    load_proxy_list(force=True)
    return proxy


def delete_proxy(index: int) -> str:
    """Delete and return the managed proxy at ``index``."""
    with _file_lock:
        lines = _read_proxy_lines()
        positions = [i for i, line in enumerate(lines) if _is_proxy_entry_line(line)]
        if index < 0 or index >= len(positions):
            raise ProxyNotFoundError(f"No proxy at index {index}.")
        removed = _normalize_proxy(lines.pop(positions[index]))
        _write_proxy_lines(lines)
    log.info("Deleted managed proxy at index %d.", index)
    load_proxy_list(force=True)
    return removed


def import_proxies(
    text: Optional[str] = None,
    proxies: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """Bulk-import proxies from raw text and/or a list.

    Lines are one proxy per line; blank lines and ``#`` comments are ignored.
    Invalid and duplicate entries are skipped and reported in the result.
    """
    raw_values: List[str] = []
    if text:
        raw_values.extend(text.splitlines())
    if proxies:
        for item in proxies:
            if isinstance(item, str):
                raw_values.extend(item.splitlines())
            else:
                raw_values.append(str(item))

    added: List[str] = []
    duplicates: List[str] = []
    invalid: List[Dict[str, str]] = []
    with _file_lock:
        lines = _read_proxy_lines()
        existing = {
            _normalize_proxy(line) for line in lines if _is_proxy_entry_line(line)
        }
        for raw in raw_values:
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            try:
                proxy = validate_proxy_url(stripped)
            except ProxyValidationError as exc:
                invalid.append({"value": stripped, "error": str(exc)})
                continue
            if proxy in existing:
                duplicates.append(proxy)
                continue
            existing.add(proxy)
            added.append(proxy)
            lines.append(proxy)
        if added:
            _write_proxy_lines(lines)
    if added:
        log.info("Imported %d managed proxies.", len(added))
        load_proxy_list(force=True)
    return {
        "added": added,
        "duplicate_count": len(duplicates),
        "duplicates": duplicates,
        "invalid": invalid,
    }
