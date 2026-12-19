"""Persistent runtime settings for egress/WARP mode selection."""

import json
import logging
import os
import threading
from pathlib import Path
from typing import Optional

from core.config import SETTINGS_FILE

log = logging.getLogger("core.settings")

VALID_EGRESS_MODES = ("auto", "no-warp", "direct")
_FALSY_VALUES = {"0", "false", "no", "off"}
_TRUTHY_VALUES = {"1", "true", "yes", "on"}

_lock = threading.Lock()
_runtime_mode: Optional[str] = None
_cached_file_path: Optional[Path] = None
_cached_file_mtime: Optional[float] = None
_cached_file_mode: Optional[str] = None


def normalize_egress_mode(value: str) -> str:
    """Validate and normalize an egress mode string."""
    if not isinstance(value, str):
        raise ValueError("egress_mode must be a string.")
    normalized = value.strip().lower().replace("_", "-")
    if normalized not in VALID_EGRESS_MODES:
        allowed = ", ".join(VALID_EGRESS_MODES)
        raise ValueError(f"Invalid egress_mode '{value}'. Choose one of: {allowed}.")
    return normalized


def _mode_from_env() -> Optional[str]:
    env_mode = os.environ.get("EGRESS_MODE", "").strip()
    if env_mode:
        try:
            return normalize_egress_mode(env_mode)
        except ValueError:
            log.warning("Ignoring invalid EGRESS_MODE=%r; using default.", env_mode)

    warp_env = os.environ.get("WARP_ENABLED", "").strip().lower()
    if warp_env in _FALSY_VALUES:
        return "no-warp"
    if warp_env in _TRUTHY_VALUES:
        return "auto"
    return None


def _read_mode_from_file() -> Optional[str]:
    global _cached_file_path, _cached_file_mtime, _cached_file_mode
    path = Path(SETTINGS_FILE)
    if not path.exists():
        _cached_file_path = path
        _cached_file_mtime = None
        _cached_file_mode = None
        return None
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    if _cached_file_path == path and _cached_file_mtime == mtime:
        return _cached_file_mode
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw_mode = data.get("egress_mode") if isinstance(data, dict) else None
        mode = normalize_egress_mode(raw_mode) if isinstance(raw_mode, str) else None
    except (OSError, UnicodeDecodeError, ValueError):
        mode = None
    _cached_file_path = path
    _cached_file_mtime = mtime
    _cached_file_mode = mode
    return mode


def get_egress_mode() -> str:
    """Return the active egress mode: 'auto', 'no-warp', or 'direct'.

    Precedence:
    1. In-process override set via ``set_egress_mode`` (dashboard/API).
    2. Explicit env var (``EGRESS_MODE`` or ``WARP_ENABLED``).
    3. Saved value in ``SETTINGS_FILE`` (``data/settings.json``).
    4. Default ``"auto"``.
    """
    with _lock:
        if _runtime_mode is not None:
            return _runtime_mode
        env_mode = _mode_from_env()
        if env_mode is not None:
            return env_mode
        file_mode = _read_mode_from_file()
        if file_mode is not None:
            return file_mode
        return "auto"


def set_egress_mode(mode: str, persist: bool = True) -> str:
    """Set the active egress mode and optionally persist it to disk."""
    global _runtime_mode, _cached_file_path, _cached_file_mtime, _cached_file_mode
    normalized = normalize_egress_mode(mode)
    path = Path(SETTINGS_FILE)

    with _lock:
        if persist:
            path.parent.mkdir(parents=True, exist_ok=True)
            existing = {}
            if path.exists():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except (OSError, UnicodeDecodeError, ValueError):
                    existing = {}
            existing["egress_mode"] = normalized
            tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                tmp_path.write_text(
                    json.dumps(existing, indent=2) + "\n", encoding="utf-8"
                )
                os.replace(tmp_path, path)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
            try:
                _cached_file_mtime = path.stat().st_mtime
            except OSError:
                _cached_file_mtime = None
            _cached_file_path = path
            _cached_file_mode = normalized

        _runtime_mode = normalized
    log.info("Egress mode set to '%s'.", normalized)
    return normalized


def reset_runtime_mode() -> None:
    """Clear the in-process override and file cache (used in tests)."""
    global _runtime_mode, _cached_file_path, _cached_file_mtime, _cached_file_mode
    with _lock:
        _runtime_mode = None
        _cached_file_path = None
        _cached_file_mtime = None
        _cached_file_mode = None


def is_warp_enabled() -> bool:
    return get_egress_mode() == "auto"


def is_proxy_pool_enabled() -> bool:
    return get_egress_mode() in ("auto", "no-warp")
