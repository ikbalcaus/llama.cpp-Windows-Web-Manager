from __future__ import annotations

import atexit
import csv
import io
import ipaddress
import json
import logging
import logging.handlers
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import psutil
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template, request, url_for
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from web_search import (
    DEFAULT_AGENTIC_MAX_TURNS,
    DEFAULT_FETCH_MAX_CHARS,
    DEFAULT_MAX_RESULTS,
    DEFAULT_TIMEOUT_SECONDS,
    build_web_search_arguments,
    validate_web_search_configuration,
)


PROJECT_DIR = Path(__file__).resolve().parent
load_dotenv(PROJECT_DIR / ".env")

LOG_FILE: Path | None = None
try:
    LOG_DIR = PROJECT_DIR / "logs"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    LOG_FILE = LOG_DIR / "manager.log"
except OSError:
    LOG_FILE = None

LOGGER = logging.getLogger("llama-manager")
LOGGER.setLevel(logging.INFO)
LOGGER.propagate = False
if LOG_FILE is not None and not LOGGER.handlers:
    try:
        _log_handler = logging.handlers.RotatingFileHandler(
            LOG_FILE,
            maxBytes=2_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        _log_handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s [%(threadName)s] %(message)s"
            )
        )
        LOGGER.addHandler(_log_handler)
    except OSError:
        pass

if LOG_FILE is not None and (sys.stdout is None or sys.stderr is None):
    try:
        _log_stream = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = _log_stream
        if sys.stderr is None:
            sys.stderr = _log_stream
    except OSError:
        pass


def _log_uncaught_exception(
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_traceback: Any,
) -> None:
    LOGGER.error(
        "Uncaught exception",
        exc_info=(exc_type, exc_value, exc_traceback),
    )
    if sys.stderr is not None:
        traceback.print_exception(exc_type, exc_value, exc_traceback)


def _log_uncaught_thread_exception(args: Any) -> None:
    LOGGER.error(
        "Uncaught exception in thread %s",
        getattr(args.thread, "name", "?"),
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


sys.excepthook = _log_uncaught_exception
if hasattr(threading, "excepthook"):
    threading.excepthook = _log_uncaught_thread_exception

FRONTEND_DIR = Path(
    os.environ.get("FRONTEND_DIR", str(PROJECT_DIR / "frontend"))
).expanduser().resolve()
MODELS_DIR = Path(
    os.environ.get("MODELS_DIR", str(PROJECT_DIR / "models"))
).expanduser().resolve()
LLAMA_SERVER_PATH = Path(
    os.environ.get("LLAMA_SERVER_PATH", str(PROJECT_DIR / "llama-server.exe"))
).expanduser().resolve()
CADDY_PATH = Path(
    os.environ.get("CADDY_PATH", str(PROJECT_DIR / "caddy.exe"))
).expanduser().resolve()
CADDYFILE_PATH = Path(
    os.environ.get("CADDYFILE_PATH", str(PROJECT_DIR / "Caddyfile"))
).expanduser().resolve()
LLAMA_HOST = os.environ["LLAMA_HOST"]
LLAMA_PORT = int(os.environ["LLAMA_PORT"])
FLASK_HOST = os.environ["FLASK_HOST"]
FLASK_PORT = int(os.environ["FLASK_PORT"])
CADDY_PORT = int(os.environ["CADDY_PORT"])
ENABLE_TAILSCALE = os.environ.get(
    "ENABLE_TAILSCALE", "false"
).strip().lower() in {"1", "true", "yes", "on"}
TAILSCALE_MODE = os.environ.get("TAILSCALE_MODE", "serve").strip().lower()
TAILSCALE_HTTPS_PORT = int(os.environ.get("TAILSCALE_HTTPS_PORT", "443"))
TAILSCALE_FUNNEL_PORTS = frozenset({443, 8443, 10000})
LLAMA_DEFAULT_CONTEXT_SIZE = int(os.environ["LLAMA_DEFAULT_CONTEXT_SIZE"])
LLAMA_MIN_CONTEXT_SIZE = int(os.environ.get("LLAMA_MIN_CONTEXT_SIZE", "16384"))
LLAMA_MAX_CONTEXT_SIZE = int(os.environ.get("LLAMA_MAX_CONTEXT_SIZE", "131072"))
LLAMA_ALIAS = os.environ["LLAMA_ALIAS"]
LLAMA_MTP_SPEC_TYPE = os.environ["LLAMA_MTP_SPEC_TYPE"]
LLAMA_MTP_DRAFT_N_MAX = int(os.environ["LLAMA_MTP_DRAFT_N_MAX"])
LLAMA_NO_MMPROJ_OFFLOAD = (
    os.environ["LLAMA_NO_MMPROJ_OFFLOAD"].strip().lower() in {"1", "true", "yes", "on"}
)
LLAMA_CACHE_REUSE = int(os.environ.get("LLAMA_CACHE_REUSE", "0"))
if LLAMA_CACHE_REUSE < 0:
    raise ValueError("LLAMA_CACHE_REUSE must be zero or a positive integer")
_LLAMA_GPU_LAYERS_RAW = os.environ.get("LLAMA_GPU_LAYERS", "auto").strip().lower()
if _LLAMA_GPU_LAYERS_RAW in {"", "auto"}:
    LLAMA_GPU_LAYERS: int | str | None = None
elif _LLAMA_GPU_LAYERS_RAW == "all":
    LLAMA_GPU_LAYERS = "all"
elif _LLAMA_GPU_LAYERS_RAW.isascii() and _LLAMA_GPU_LAYERS_RAW.isdecimal():
    LLAMA_GPU_LAYERS = int(_LLAMA_GPU_LAYERS_RAW)
    if not 0 <= LLAMA_GPU_LAYERS <= 999:
        raise ValueError("LLAMA_GPU_LAYERS must be between 0 and 999")
else:
    raise ValueError(
        "LLAMA_GPU_LAYERS must be 'auto', 'all', or an integer between 0 and 999"
    )
LLAMA_BATCH_SIZE = int(os.environ.get("LLAMA_BATCH_SIZE", "0"))
if LLAMA_BATCH_SIZE < 0:
    raise ValueError("LLAMA_BATCH_SIZE must be zero or a positive integer")
LLAMA_UBATCH_SIZE = int(os.environ.get("LLAMA_UBATCH_SIZE", "0"))
if LLAMA_UBATCH_SIZE < 0:
    raise ValueError("LLAMA_UBATCH_SIZE must be zero or a positive integer")
LLAMA_PARALLEL = int(os.environ.get("LLAMA_PARALLEL", "0"))
if not 0 <= LLAMA_PARALLEL <= 8192:
    raise ValueError("LLAMA_PARALLEL must be between 0 and 8192")
LLAMA_CORS_ORIGINS = os.environ.get("LLAMA_CORS_ORIGINS", "").strip()
LLAMA_ALLOW_UNAUTHENTICATED_TOOLS = (
    os.environ.get("LLAMA_ALLOW_UNAUTHENTICATED_TOOLS", "true").strip().lower()
    in {"1", "true", "yes", "on"}
)
LLAMA_FLASH_ATTN = (
    os.environ.get("LLAMA_FLASH_ATTN", "false").strip().lower()
    in {"1", "true", "yes", "on"}
)
LLAMA_KV_CACHE_TYPES = {"4": "q4_0", "8": "q8_0", "off": None}
LLAMA_KV_CACHE_TYPE_K = os.environ.get("LLAMA_KV_CACHE_TYPE_K", "off").strip().lower()
LLAMA_KV_CACHE_TYPE_V = os.environ.get("LLAMA_KV_CACHE_TYPE_V", "off").strip().lower()
for _kv_name, _kv_value in (
    ("LLAMA_KV_CACHE_TYPE_K", LLAMA_KV_CACHE_TYPE_K),
    ("LLAMA_KV_CACHE_TYPE_V", LLAMA_KV_CACHE_TYPE_V),
):
    if _kv_value not in LLAMA_KV_CACHE_TYPES:
        raise ValueError(f"{_kv_name} must be one of: 4, 8, off")
WEB_LOG_LINES = int(os.environ["WEB_LOG_LINES"])
TRAY_ENABLED = os.environ["TRAY_ENABLED"].strip().lower() in {"1", "true", "yes", "on"}
LLAMA_LOAD_MMPROJ_BY_DEFAULT = (
    os.environ.get("LLAMA_LOAD_MMPROJ_BY_DEFAULT", "true").strip().lower()
    in {"1", "true", "yes", "on"}
)
LLAMA_WEB_SEARCH_BY_DEFAULT = (
    os.environ.get("LLAMA_WEB_SEARCH_BY_DEFAULT", "true").strip().lower()
    in {"1", "true", "yes", "on"}
)
LLAMA_MTP_BY_DEFAULT = (
    os.environ.get("LLAMA_MTP_BY_DEFAULT", "true").strip().lower()
    in {"1", "true", "yes", "on"}
)
QUANTIZATION_RE = re.compile(r"(?i)^q[0-9]+$")
ACTIVE_PARAM_RE = re.compile(r"(?i)^[ae][0-9]+b$")
PARAM_SIZE_RE = re.compile(r"(?i)^[0-9]+(?:\.[0-9]+)?b$")
SPLIT_STANDARD_RE = re.compile(
    r"(?i)^(?P<base>.+)-(?P<index>[0-9]{5})-of-(?P<total>[0-9]{5})$"
)
SPLIT_PART_RE = re.compile(
    r"(?i)^(?P<base>.+?)[-_. ]?part[-_. ]?(?P<index>[0-9]+)$"
)
SPLIT_ALIAS_DIR = ".split-aliases"
TRAY_TOOLTIP = os.environ["TRAY_TOOLTIP"].strip()
WEB_SEARCH_MAX_RESULTS = int(
    os.environ.get("WEB_SEARCH_MAX_RESULTS", str(DEFAULT_MAX_RESULTS))
)
WEB_SEARCH_TIMEOUT = int(
    os.environ.get("WEB_SEARCH_TIMEOUT", str(DEFAULT_TIMEOUT_SECONDS))
)
WEB_FETCH_MAX_CHARS = int(
    os.environ.get("WEB_FETCH_MAX_CHARS", str(DEFAULT_FETCH_MAX_CHARS))
)
WEB_SEARCH_MAX_TURNS = int(
    os.environ.get("WEB_SEARCH_MAX_TURNS", str(DEFAULT_AGENTIC_MAX_TURNS))
)
LOAD_COMFY_UI = os.environ.get(
    "LOAD_COMFY_UI", "false"
).strip().lower() in {"1", "true", "yes", "on"}
DEFAULT_COMFY_UI_DIR = (
    Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    / "Comfy-Desktop"
    / "ComfyUI-Installs"
    / "ComfyUI"
    / "ComfyUI"
)
COMFY_UI_DIR = Path(
    os.environ.get("COMFY_UI_DIR", str(DEFAULT_COMFY_UI_DIR))
).expanduser().resolve()
COMFY_UI_PYTHON = Path(
    os.environ.get(
        "COMFY_UI_PYTHON", str(COMFY_UI_DIR / ".venv" / "Scripts" / "python.exe")
    )
).expanduser().resolve()
COMFY_UI_MAIN = Path(
    os.environ.get("COMFY_UI_MAIN", str(COMFY_UI_DIR / "main.py"))
).expanduser().resolve()
COMFY_UI_HOST = os.environ.get("COMFY_UI_HOST", "0.0.0.0").strip() or "0.0.0.0"
COMFY_UI_PORT = int(os.environ.get("COMFY_UI_PORT", "8188"))
COMFY_UI_ENABLE_MANAGER = os.environ.get(
    "COMFY_UI_ENABLE_MANAGER", "true"
).strip().lower() in {"1", "true", "yes", "on"}
COMFY_UI_EXTRA_MODEL_PATHS_CONFIG = os.environ.get(
    "COMFY_UI_EXTRA_MODEL_PATHS_CONFIG", ""
).strip()
COMFY_UI_INPUT_DIRECTORY = os.environ.get(
    "COMFY_UI_INPUT_DIRECTORY", ""
).strip()
COMFY_UI_OUTPUT_DIRECTORY = os.environ.get(
    "COMFY_UI_OUTPUT_DIRECTORY", ""
).strip()

DEFAULT_WHISPER_DIR = Path(r"C:\whisper.cpp")
WHISPER_DIR = Path(
    os.environ.get("WHISPER_DIR", str(DEFAULT_WHISPER_DIR))
).expanduser().resolve()
WHISPER_SERVER_PATH = Path(
    os.environ.get(
        "WHISPER_SERVER_PATH", str(WHISPER_DIR / "whisper-server.exe")
    )
).expanduser().resolve()
WHISPER_MODELS_DIR = Path(
    os.environ.get("WHISPER_MODELS_DIR", str(WHISPER_DIR / "models"))
).expanduser().resolve()
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "").strip()
WHISPER_HOST = os.environ.get("WHISPER_HOST", "0.0.0.0").strip() or "0.0.0.0"
WHISPER_PORT = int(os.environ.get("WHISPER_PORT", "8189"))
WHISPER_LANGUAGE = os.environ.get("WHISPER_LANGUAGE", "").strip()


ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class EventLog:
    """Bounded in-memory console shared by every managed process."""

    def __init__(self, max_lines: int) -> None:
        self._entries: deque[dict[str, str]] = deque(maxlen=max_lines)
        self._lock = threading.Lock()

    def append(self, source: str, message: str) -> None:
        cleaned = ANSI_ESCAPE_RE.sub("", message).rstrip("\r\n")
        if not cleaned:
            return
        with self._lock:
            self._entries.append(
                {"timestamp": utc_now(), "source": source, "message": cleaned}
            )
        if source != "comfy-ui":
            LOGGER.info("[%s] %s", source, cleaned)

    def entries(self, limit: int) -> list[dict[str, str]]:
        with self._lock:
            return list(self._entries)[-limit:]

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


EVENT_LOG = EventLog(WEB_LOG_LINES)


def generate_power_of_two_sizes(min_size: int, max_size: int) -> tuple[int, ...]:
    if min_size <= 0:
        raise ValueError("min_size must be a positive integer")
    if max_size < min_size:
        raise ValueError("max_size must be >= min_size")
    sizes: list[int] = []
    value = min_size
    while value < max_size:
        sizes.append(value)
        value *= 2
    sizes.append(max_size)
    return tuple(sizes)


ALLOWED_CONTEXT_SIZES = generate_power_of_two_sizes(
    LLAMA_MIN_CONTEXT_SIZE, LLAMA_MAX_CONTEXT_SIZE
)
LLAMA_MIN_REASONING_BUDGET = int(
    os.environ.get("LLAMA_MIN_REASONING_BUDGET", "1024")
)
LLAMA_MAX_REASONING_BUDGET = int(
    os.environ.get("LLAMA_MAX_REASONING_BUDGET", "16384")
)
LLAMA_DEFAULT_REASONING_BUDGET = int(
    os.environ.get("LLAMA_DEFAULT_REASONING_BUDGET", "8192")
)
ALLOWED_REASONING_BUDGETS = generate_power_of_two_sizes(
    LLAMA_MIN_REASONING_BUDGET, LLAMA_MAX_REASONING_BUDGET
)
if LLAMA_DEFAULT_REASONING_BUDGET not in ALLOWED_REASONING_BUDGETS:
    raise ValueError(
        "LLAMA_DEFAULT_REASONING_BUDGET must be one of: "
        + ", ".join(str(size) for size in ALLOWED_REASONING_BUDGETS)
    )
class ForwardedPrefixMiddleware:
    """Apply Caddy's trusted prefix so Flask generates prefix-aware URLs."""

    def __init__(self, app: Any) -> None:
        self.app = app

    def __call__(self, environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
        prefix = environ.get("HTTP_X_FORWARDED_PREFIX", "")
        if prefix:
            normalized = "/" + prefix.strip("/")
            environ["SCRIPT_NAME"] = normalized
        return self.app(environ, start_response)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalized_path(path: str | Path) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def validate_context_size(value: Any) -> int:
    if value is None:
        value = LLAMA_DEFAULT_CONTEXT_SIZE
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("context_size must be an integer")
    if value not in ALLOWED_CONTEXT_SIZES:
        allowed = ", ".join(str(size) for size in ALLOWED_CONTEXT_SIZES)
        raise ValueError(f"context_size must be one of: {allowed}")
    return value


def validate_load_mmproj(value: Any) -> bool:
    if value is None:
        return LLAMA_LOAD_MMPROJ_BY_DEFAULT
    if not isinstance(value, bool):
        raise ValueError("load_mmproj must be a boolean")
    return value


def validate_web_search(value: Any) -> bool:
    if value is None:
        return LLAMA_WEB_SEARCH_BY_DEFAULT
    if not isinstance(value, bool):
        raise ValueError("web_search must be a boolean")
    return value


def validate_use_mtp(value: Any) -> bool:
    if value is None:
        return LLAMA_MTP_BY_DEFAULT
    if not isinstance(value, bool):
        raise ValueError("use_mtp must be a boolean")
    return value


def validate_reasoning_budget(value: Any) -> int:
    if value is None:
        value = LLAMA_DEFAULT_REASONING_BUDGET
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("reasoning_budget must be an integer")
    if value not in ALLOWED_REASONING_BUDGETS:
        allowed = ", ".join(str(budget) for budget in ALLOWED_REASONING_BUDGETS)
        raise ValueError(f"reasoning_budget must be one of: {allowed}")
    return value


class LlamaServerManager:
    def __init__(self, executable: Path, models_dir: Path) -> None:
        self.executable = executable
        self.models_dir = models_dir
        self._process: subprocess.Popen[str] | None = None
        self._selected_model: str | None = None
        self._context_size: int | None = None
        self._load_mmproj: bool | None = None
        self._web_search: bool | None = None
        self._use_mtp: bool | None = None
        self._reasoning_budget: int | None = None
        self._started_at: str | None = None
        self._lock = threading.RLock()

    @staticmethod
    def _extract_quantization(stem: str) -> str | None:
        for token in reversed(stem.split("-")):
            if QUANTIZATION_RE.fullmatch(token):
                return token
        return None

    @staticmethod
    def _mmproj_stem(stem: str) -> str:
        quantization = LlamaServerManager._extract_quantization(stem)
        if quantization is None:
            return stem
        return "-".join(
            token
            for token in stem.split("-")
            if token.lower() != quantization.lower()
        )

    @classmethod
    def _mmproj_candidates(cls, model_path: Path) -> tuple[Path, Path]:
        return (
            model_path.with_name(
                f"{cls._mmproj_stem(model_path.stem)}-mmproj.gguf"
            ),
            model_path.with_name(f"{model_path.stem}-mmproj.gguf"),
        )

    @classmethod
    def _find_mmproj_path(cls, model_path: Path) -> Path | None:
        for candidate in cls._mmproj_candidates(model_path):
            if candidate.is_file():
                return candidate
        return None

    @classmethod
    def _mtp_candidates(cls, model_path: Path) -> tuple[Path, Path]:
        return (
            model_path.with_name(f"{cls._mmproj_stem(model_path.stem)}-mtp.gguf"),
            model_path.with_name(f"{model_path.stem}-mtp.gguf"),
        )

    @classmethod
    def _mtp_draft_path_for(cls, model_path: Path) -> Path | None:
        if "mtp" in model_path.name.lower():
            return None
        for candidate in cls._mtp_candidates(model_path):
            if candidate.is_file():
                return candidate
        return None

    @classmethod
    def _display_name(cls, stem: str, quantization: str | None) -> str:
        parts = []
        for token in stem.split("-"):
            if token.lower() == "mtp":
                continue
            if quantization is not None and token.lower() == quantization.lower():
                continue
            if ACTIVE_PARAM_RE.fullmatch(token):
                token = token.upper()
            elif PARAM_SIZE_RE.fullmatch(token):
                token = token[:-1] + "B"
            parts.append(token)
        name = " ".join(parts)
        return name[:1].upper() + name[1:]

    def _split_alias_paths(self, base: str, parts: list[Path]) -> list[Path]:
        alias_dir = self.models_dir / SPLIT_ALIAS_DIR
        total = len(parts)
        return [
            alias_dir / f"{base}-{index + 1:05d}-of-{total:05d}.gguf"
            for index in range(total)
        ]

    @staticmethod
    def _ensure_hardlink(source: Path, alias: Path) -> None:
        if alias.exists():
            try:
                source_stat = source.stat()
                alias_stat = alias.stat()
                if (
                    source_stat.st_size == alias_stat.st_size
                    and source_stat.st_mtime_ns == alias_stat.st_mtime_ns
                    and source_stat.st_ino == alias_stat.st_ino
                ):
                    return
            except OSError:
                pass
            try:
                alias.unlink()
            except OSError:
                pass
        try:
            os.link(source, alias)
        except OSError as link_error:
            try:
                alias.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                os.symlink(source, alias)
            except OSError as symlink_error:
                raise RuntimeError(
                    f"could not link split model part {source.name}: "
                    f"hardlink failed ({link_error}); "
                    f"symlink failed ({symlink_error})"
                ) from symlink_error

    @classmethod
    def _split_base_and_index(cls, path: Path) -> tuple[str, int, int] | None:
        standard = SPLIT_STANDARD_RE.fullmatch(path.stem)
        if standard is not None:
            total = int(standard.group("total"))
            if total > 1:
                return standard.group("base"), int(standard.group("index")), total
        part = SPLIT_PART_RE.fullmatch(path.stem)
        if part is not None:
            return part.group("base"), int(part.group("index")), 0
        return None

    def scan_models(self) -> list[dict[str, Any]]:
        self.models_dir.mkdir(parents=True, exist_ok=True)
        models: list[dict[str, Any]] = []
        paths = [p for p in self.models_dir.glob("*.gguf") if p.is_file()]
        draft_names: set[str] = set()
        for path in paths:
            name_lower = path.name.lower()
            if "mmproj" in name_lower or "mtp" in name_lower:
                continue
            parsed = self._split_base_and_index(path)
            base_stem = parsed[0] if parsed is not None else path.stem
            representative = self.models_dir / f"{base_stem}.gguf"
            for draft in self._mtp_candidates(representative):
                draft_names.add(draft.name)
        candidates = [
            path
            for path in sorted(paths, key=lambda item: item.name.lower())
            if "mmproj" not in path.name.lower() and path.name not in draft_names
        ]

        split_groups: dict[str, dict[str, Any]] = {}
        standard_groups: dict[str, dict[int, Path]] = {}
        plain: list[Path] = []
        for path in candidates:
            parsed = self._split_base_and_index(path)
            if parsed is None:
                plain.append(path)
                continue
            base, index, total = parsed
            if total > 1:
                standard_groups.setdefault(base.casefold(), {})[index] = path
            else:
                split_groups.setdefault(base.casefold(), {"base": base, "parts": []})
                split_groups[base.casefold()]["parts"].append((index, path))

        groups: list[dict[str, Any]] = []
        for parts_by_index in standard_groups.values():
            ordered = [parts_by_index[index] for index in sorted(parts_by_index)]
            first = ordered[0]
            base = SPLIT_STANDARD_RE.fullmatch(first.stem).group("base")
            groups.append(
                {
                    "base": base,
                    "parts": ordered,
                    "alias": False,
                }
            )
        for group in split_groups.values():
            parts = group["parts"]
            if len(parts) < 2:
                plain.extend(path for _, path in parts)
                continue
            parts.sort(key=lambda item: item[0])
            ordered = [path for _, path in parts]
            groups.append(
                {
                    "base": group["base"],
                    "parts": ordered,
                    "alias": True,
                }
            )

        for group in groups:
            base = group["base"]
            parts = group["parts"]
            representative = self.models_dir / f"{base}.gguf"
            quantization = self._extract_quantization(base)
            display_name = self._display_name(base, quantization)
            mmproj_path = self._find_mmproj_path(representative)
            mtp_draft = self._mtp_draft_path_for(representative)
            aliases = self._split_alias_paths(base, parts)
            models.append(
                {
                    "name": display_name,
                    "filename": parts[0].name,
                    "size_bytes": sum(part.stat().st_size for part in parts),
                    "quantization": quantization,
                    "has_mmproj": mmproj_path is not None,
                    "uses_mtp": "mtp" in base.lower() or mtp_draft is not None,
                    "mtp_draft": mtp_draft.name if mtp_draft else None,
                    "_load_path": str(aliases[0]),
                    "_source_path": str(parts[0].resolve()),
                    "_split_base": base,
                    "_split_sources": [str(part.resolve()) for part in parts]
                    if group["alias"]
                    else [],
                    "_split_count": len(parts),
                }
            )

        for path in plain:
            quantization = self._extract_quantization(path.stem)
            display_name = self._display_name(path.stem, quantization)
            mmproj_path = self._find_mmproj_path(path)
            mtp_draft = self._mtp_draft_path_for(path)
            models.append(
                {
                    "name": display_name,
                    "filename": path.name,
                    "size_bytes": path.stat().st_size,
                    "quantization": quantization,
                    "has_mmproj": mmproj_path is not None,
                    "uses_mtp": "mtp" in path.name.lower() or mtp_draft is not None,
                    "mtp_draft": mtp_draft.name if mtp_draft else None,
                    "_load_path": str(path.resolve()),
                    "_source_path": str(path.resolve()),
                    "_split_base": path.stem,
                    "_split_sources": [],
                    "_split_count": 1,
                }
            )

        models.sort(key=lambda item: item["filename"].lower())
        return models

    def _validated_model_path(self, filename: Any) -> tuple[Path, Path]:
        if not isinstance(filename, str) or not filename or len(filename) > 255:
            raise ValueError("model must be a non-empty GGUF filename")
        if Path(filename).name != filename or not filename.lower().endswith(".gguf"):
            raise ValueError("model must be a filename from the models folder")
        available = {item["filename"]: item for item in self.scan_models()}
        if filename not in available:
            raise ValueError("selected model is not available")
        entry = available[filename]
        split_sources = [
            Path(source) for source in entry.get("_split_sources") or []
        ]
        if split_sources:
            base = str(entry.get("_split_base") or "")
            aliases = self._split_alias_paths(base, split_sources)
            alias_dir = aliases[0].parent
            alias_dir.mkdir(parents=True, exist_ok=True)
            for source, alias in zip(split_sources, aliases):
                if not source.is_file():
                    raise ValueError(
                        f"split model part is missing: {source.name}"
                    )
                self._ensure_hardlink(source, alias)
            load_path = aliases[0].resolve()
            companion_path = (self.models_dir / f"{base}.gguf").resolve()
        else:
            load_path = Path(entry["_load_path"]).resolve()
            if int(entry.get("_split_count") or 1) > 1:
                base = str(entry.get("_split_base") or "")
                companion_path = (self.models_dir / f"{base}.gguf").resolve()
            else:
                companion_path = load_path
        models_root = self.models_dir.resolve()
        for path in (load_path, companion_path):
            try:
                path.relative_to(models_root)
            except ValueError:
                raise ValueError("invalid model path") from None
        if not load_path.is_file():
            raise ValueError("selected model file is missing")
        return load_path, companion_path

    def build_command(
        self,
        filename: Any,
        context_size: Any = None,
        load_mmproj: Any = None,
        web_search: Any = None,
        use_mtp: Any = None,
        reasoning_budget: Any = None,
    ) -> list[str]:
        load_path, companion_path = self._validated_model_path(filename)
        selected_context_size = validate_context_size(context_size)
        selected_reasoning_budget = validate_reasoning_budget(reasoning_budget)
        should_load_mmproj = validate_load_mmproj(load_mmproj)
        should_enable_web_search = validate_web_search(web_search)
        should_use_mtp = validate_use_mtp(use_mtp)
        if not self.executable.is_file():
            raise FileNotFoundError(f"llama-server executable not found: {self.executable}")
        command = [
            str(self.executable),
            "-m",
            str(load_path),
        ]
        mmproj_path = self._find_mmproj_path(companion_path)
        if should_load_mmproj and mmproj_path is not None:
            command.extend(["--mmproj", str(mmproj_path)])
            if LLAMA_NO_MMPROJ_OFFLOAD:
                command.append("--no-mmproj-offload")
        command.extend(
            [
                "-c",
                str(selected_context_size),
            ]
        )
        if LLAMA_FLASH_ATTN:
            command.extend(["--flash-attn", "on"])
        if LLAMA_GPU_LAYERS is not None:
            command.extend(["-ngl", str(LLAMA_GPU_LAYERS)])
        kv_cache_type_k = LLAMA_KV_CACHE_TYPES[LLAMA_KV_CACHE_TYPE_K]
        kv_cache_type_v = LLAMA_KV_CACHE_TYPES[LLAMA_KV_CACHE_TYPE_V]
        if kv_cache_type_k is not None:
            command.extend(["--cache-type-k", kv_cache_type_k])
        if kv_cache_type_v is not None:
            command.extend(["--cache-type-v", kv_cache_type_v])
        command.extend(["--reasoning-budget", str(selected_reasoning_budget)])
        if LLAMA_BATCH_SIZE > 0:
            command.extend(["-b", str(LLAMA_BATCH_SIZE)])
        if LLAMA_UBATCH_SIZE > 0:
            command.extend(["-ub", str(LLAMA_UBATCH_SIZE)])
        if LLAMA_PARALLEL > 0:
            command.extend(["-np", str(LLAMA_PARALLEL)])
        if LLAMA_CACHE_REUSE > 0:
            command.extend(["--cache-reuse", str(LLAMA_CACHE_REUSE)])
        command.extend(["--alias", LLAMA_ALIAS])
        if LLAMA_CORS_ORIGINS:
            command.extend(["--cors-origins", LLAMA_CORS_ORIGINS])
        command.extend(["--host", LLAMA_HOST, "--port", str(LLAMA_PORT)])
        mtp_draft_path = self._mtp_draft_path_for(companion_path)
        if should_use_mtp:
            if mtp_draft_path is not None:
                command.extend(["--model-draft", str(mtp_draft_path)])
            if "mtp" in companion_path.name.lower() or mtp_draft_path is not None:
                command.extend(
                    [
                        "--spec-type",
                        LLAMA_MTP_SPEC_TYPE,
                        "--spec-draft-n-max",
                        str(LLAMA_MTP_DRAFT_N_MAX),
                    ]
                )
        web_search_arguments = build_web_search_arguments(
            should_enable_web_search,
            WEB_SEARCH_MAX_RESULTS,
            WEB_SEARCH_TIMEOUT,
            WEB_FETCH_MAX_CHARS,
            WEB_SEARCH_MAX_TURNS,
        )
        if "--jinja" in command and web_search_arguments[:1] == ["--jinja"]:
            web_search_arguments = web_search_arguments[1:]
        command.extend(web_search_arguments)
        if should_enable_web_search and LLAMA_ALLOW_UNAUTHENTICATED_TOOLS:
            command.append("--allow-unauthenticated-tools")
        return command

    def _matching_processes(self) -> list[psutil.Process]:
        expected = normalized_path(self.executable)
        matches: list[psutil.Process] = []
        for process in psutil.process_iter(["pid", "exe"]):
            try:
                executable = process.info.get("exe")
                if executable and normalized_path(executable) == expected and process.is_running():
                    matches.append(process)
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                continue
        return matches

    def _model_from_process(self, process: psutil.Process) -> str | None:
        try:
            arguments = process.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            return None
        for index, argument in enumerate(arguments[:-1]):
            if argument in {"--model", "-m"}:
                candidate = Path(arguments[index + 1])
                if candidate.suffix.lower() != ".gguf":
                    continue
                try:
                    for model in self.scan_models():
                        if (
                            Path(model.get("_load_path", "")).name.casefold()
                            == candidate.name.casefold()
                        ):
                            return model["filename"]
                except OSError:
                    pass
                return candidate.name
        return None

    def _context_size_from_process(self, process: psutil.Process) -> int | None:
        try:
            arguments = process.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            return None
        for index, argument in enumerate(arguments[:-1]):
            if argument not in {"-c", "--ctx-size"}:
                continue
            raw_context_size = arguments[index + 1]
            if raw_context_size.isascii() and raw_context_size.isdecimal():
                return int(raw_context_size)
        return None

    def _load_mmproj_from_process(self, process: psutil.Process) -> bool | None:
        try:
            arguments = process.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            return None
        return "--mmproj" in arguments

    def _web_search_from_process(self, process: psutil.Process) -> bool | None:
        try:
            arguments = process.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            return None
        return "--mcp-servers-json" in arguments

    def _use_mtp_from_process(self, process: psutil.Process) -> bool | None:
        try:
            arguments = process.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            return None
        return "--model-draft" in arguments or "--spec-type" in arguments

    def _reasoning_budget_from_process(self, process: psutil.Process) -> int | None:
        try:
            arguments = process.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            return None
        for index, argument in enumerate(arguments[:-1]):
            if argument not in {"--reasoning-budget"}:
                continue
            raw_budget = arguments[index + 1]
            if raw_budget.isascii() and raw_budget.isdecimal():
                return int(raw_budget)
        return None

    def _append_log(self, source: str, message: str) -> None:
        EVENT_LOG.append(source, message)

    def _capture_output(self, process: subprocess.Popen[str]) -> None:
        if process.stdout is None:
            return
        try:
            for line in iter(process.stdout.readline, ""):
                self._append_log("llama-server", line)
        except (OSError, ValueError):
            pass
        finally:
            try:
                process.stdout.close()
            except OSError:
                pass
            return_code = process.poll()
            if return_code is not None:
                self._append_log(
                    "manager", f"llama-server exited with code {return_code}"
                )

    def status(self) -> dict[str, Any]:
        with self._lock:
            matches = self._matching_processes()
            process = matches[0] if matches else None
            if process is None:
                self._process = None
                self._context_size = None
                self._load_mmproj = None
                self._web_search = None
                self._use_mtp = None
                self._reasoning_budget = None
                return {
                    "running": False,
                    "pid": None,
                    "selected_model": self._selected_model,
                    "context_size": None,
                    "load_mmproj": None,
                    "web_search": None,
                    "use_mtp": None,
                    "reasoning_budget": None,
                    "started_at": self._started_at,
                    "process_count": 0,
                    "owned": False,
                }
            owned = self._process is not None and self._process.pid == process.pid
            selected = self._selected_model or self._model_from_process(process)
            context_size = (
                self._context_size
                if owned
                else self._context_size_from_process(process)
            )
            load_mmproj = (
                self._load_mmproj
                if owned
                else self._load_mmproj_from_process(process)
            )
            web_search = (
                self._web_search
                if owned
                else self._web_search_from_process(process)
            )
            use_mtp = (
                self._use_mtp
                if owned
                else self._use_mtp_from_process(process)
            )
            reasoning_budget = (
                self._reasoning_budget
                if owned
                else self._reasoning_budget_from_process(process)
            )
            return {
                "running": True,
                "pid": process.pid,
                "selected_model": selected,
                "context_size": context_size,
                "load_mmproj": load_mmproj,
                "web_search": web_search,
                "use_mtp": use_mtp,
                "reasoning_budget": reasoning_budget,
                "started_at": self._started_at if owned else None,
                "process_count": len(matches),
                "owned": owned,
            }

    def start(
        self,
        filename: Any,
        context_size: Any = None,
        load_mmproj: Any = None,
        web_search: Any = None,
        use_mtp: Any = None,
        reasoning_budget: Any = None,
    ) -> dict[str, Any]:
        with self._lock:
            selected_context_size = validate_context_size(context_size)
            selected_load_mmproj = validate_load_mmproj(load_mmproj)
            selected_web_search = validate_web_search(web_search)
            selected_use_mtp = validate_use_mtp(use_mtp)
            selected_reasoning_budget = validate_reasoning_budget(reasoning_budget)
            command = self.build_command(
                filename,
                selected_context_size,
                selected_load_mmproj,
                selected_web_search,
                selected_use_mtp,
                selected_reasoning_budget,
            )
            matches = self._matching_processes()
            if matches:
                self.stop()

            command_message = subprocess.list2cmdline(command)
            self._append_log("manager", command_message)

            creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            try:
                process = subprocess.Popen(
                    command,
                    cwd=str(PROJECT_DIR),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    shell=False,
                    creationflags=creation_flags,
                )
            except OSError as exc:
                raise RuntimeError(f"could not start llama-server: {exc}") from exc

            self._process = process
            self._selected_model = Path(str(filename)).name
            self._context_size = selected_context_size
            self._load_mmproj = selected_load_mmproj
            self._web_search = selected_web_search
            self._use_mtp = selected_use_mtp
            self._reasoning_budget = selected_reasoning_budget
            self._started_at = utc_now()
            threading.Thread(
                target=self._capture_output,
                args=(process,),
                name="llama-output-reader",
                daemon=True,
            ).start()
            return self.status()

    @staticmethod
    def _terminate_process_tree(process: psutil.Process, timeout: float = 8.0) -> None:
        try:
            children = process.children(recursive=True)
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            children = []
        targets = [process] + children
        for target in reversed(targets):
            try:
                target.terminate()
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                continue
        _, alive = psutil.wait_procs(targets, timeout=timeout)
        for target in alive:
            try:
                target.kill()
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                continue
        if alive:
            psutil.wait_procs(alive, timeout=2.0)

    def stop(self) -> dict[str, Any]:
        with self._lock:
            matches = self._matching_processes()
            if not matches:
                self._process = None
                self._selected_model = None
                self._context_size = None
                self._load_mmproj = None
                self._web_search = None
                self._use_mtp = None
                self._reasoning_budget = None
                self._started_at = None
                return self.status()
            for process in matches:
                self._terminate_process_tree(process)
            self._process = None
            self._selected_model = None
            self._context_size = None
            self._load_mmproj = None
            self._web_search = None
            self._use_mtp = None
            self._reasoning_budget = None
            self._started_at = None
            return self.status()

    def restart(
        self,
        filename: Any | None,
        context_size: Any = None,
        load_mmproj: Any = None,
        web_search: Any = None,
        use_mtp: Any = None,
        reasoning_budget: Any = None,
    ) -> dict[str, Any]:
        with self._lock:
            selected = filename or self.status().get("selected_model")
            if not selected:
                raise ValueError("select a model before restarting")
            self._validated_model_path(selected)
            self.stop()
            return self.start(
                selected,
                context_size,
                load_mmproj,
                web_search,
                use_mtp,
                reasoning_budget,
            )

    def command_preview(
        self,
        filename: Any,
        context_size: Any = None,
        load_mmproj: Any = None,
        web_search: Any = None,
        use_mtp: Any = None,
        reasoning_budget: Any = None,
    ) -> str:
        return subprocess.list2cmdline(
            self.build_command(
                filename,
                context_size,
                load_mmproj,
                web_search,
                use_mtp,
                reasoning_budget,
            )
        )

    def logs(self, limit: int = 120) -> list[dict[str, str]]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= WEB_LOG_LINES:
            raise ValueError(f"limit must be between 1 and {WEB_LOG_LINES}")
        with self._lock:
            return EVENT_LOG.entries(limit)

    def clear_logs(self) -> None:
        with self._lock:
            EVENT_LOG.clear()

    def shutdown(self) -> None:
        with self._lock:
            if self._process is None or self._process.poll() is not None:
                return
        try:
            self.stop()
        except Exception:
            pass


class ComfyUIServerManager:
    """Run and track the ComfyUI web server."""

    def __init__(
        self,
        directory: Path,
        python: Path,
        main: Path,
        host: str,
        port: int,
    ) -> None:
        self.directory = directory
        self.python = python
        self.main = main
        self.host = host
        self.port = port
        self._process: subprocess.Popen[str] | None = None
        self._started_at: str | None = None
        self._lock = threading.RLock()

    def build_command(self) -> list[str]:
        command = [
            str(self.python),
            "-s",
            str(self.main),
            "--listen",
            self.host,
            "--port",
            str(self.port),
        ]
        if COMFY_UI_ENABLE_MANAGER:
            command.append("--enable-manager")
        if COMFY_UI_EXTRA_MODEL_PATHS_CONFIG:
            command.extend(
                ["--extra-model-paths-config", COMFY_UI_EXTRA_MODEL_PATHS_CONFIG]
            )
        if COMFY_UI_INPUT_DIRECTORY:
            command.extend(["--input-directory", COMFY_UI_INPUT_DIRECTORY])
        if COMFY_UI_OUTPUT_DIRECTORY:
            command.extend(["--output-directory", COMFY_UI_OUTPUT_DIRECTORY])
        return command

    def _matching_processes(self) -> list[psutil.Process]:
        expected = normalized_path(self.python)
        matches: list[psutil.Process] = []
        for process in psutil.process_iter(["pid", "exe"]):
            try:
                executable = process.info.get("exe")
                if (
                    not executable
                    or normalized_path(executable) != expected
                    or not process.is_running()
                ):
                    continue
                arguments = process.cmdline()
                if not any(
                    Path(argument).name.lower() == "main.py"
                    for argument in arguments
                ):
                    continue
                matches.append(process)
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                continue
        return matches

    def _capture_output(self, process: subprocess.Popen[str]) -> None:
        if process.stdout is None:
            return
        try:
            for line in iter(process.stdout.readline, ""):
                EVENT_LOG.append("comfy-ui", line)
        except (OSError, ValueError):
            pass
        finally:
            try:
                process.stdout.close()
            except OSError:
                pass
            return_code = process.poll()
            if return_code is not None:
                EVENT_LOG.append(
                    "manager", f"ComfyUI exited with code {return_code}"
                )

    def status(self) -> dict[str, Any]:
        with self._lock:
            matches = self._matching_processes()
            process = matches[0] if matches else None
            if process is None:
                self._process = None
                self._started_at = None
                return {
                    "enabled": LOAD_COMFY_UI,
                    "running": False,
                    "pid": None,
                    "host": self.host,
                    "port": self.port,
                    "started_at": None,
                    "process_count": 0,
                    "owned": False,
                    "directory": str(self.directory),
                }
            owned = self._process is not None and self._process.pid == process.pid
            return {
                "enabled": LOAD_COMFY_UI,
                "running": True,
                "pid": process.pid,
                "host": self.host,
                "port": self.port,
                "started_at": self._started_at if owned else None,
                "process_count": len(matches),
                "owned": owned,
                "directory": str(self.directory),
            }

    def start(self) -> dict[str, Any]:
        with self._lock:
            if not LOAD_COMFY_UI:
                raise ValueError(
                    "ComfyUI integration is disabled; set LOAD_COMFY_UI=true"
                )
            if not self.directory.is_dir():
                raise FileNotFoundError(
                    f"ComfyUI directory not found: {self.directory}"
                )
            if not self.python.is_file():
                raise FileNotFoundError(
                    f"ComfyUI Python executable not found: {self.python}"
                )
            if not self.main.is_file():
                raise FileNotFoundError(f"ComfyUI main.py not found: {self.main}")

            if self._matching_processes():
                self.stop()

            command = self.build_command()
            EVENT_LOG.append("manager", subprocess.list2cmdline(command))

            environment = os.environ.copy()
            environment.setdefault("PYTHONUNBUFFERED", "1")
            environment.setdefault("PYTHONIOENCODING", "utf-8")
            creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            try:
                process = subprocess.Popen(
                    command,
                    cwd=str(self.directory),
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    shell=False,
                    creationflags=creation_flags,
                )
            except OSError as exc:
                raise RuntimeError(f"could not start ComfyUI: {exc}") from exc

            self._process = process
            self._started_at = utc_now()
            threading.Thread(
                target=self._capture_output,
                args=(process,),
                name="comfyui-output-reader",
                daemon=True,
            ).start()
            return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            for process in self._matching_processes():
                terminate_process_tree(process)
            self._process = None
            self._started_at = None
            return self.status()

    def unload_models(self, timeout: float = 10.0) -> bool:
        """Ask a running ComfyUI instance to free its loaded models."""
        with self._lock:
            if not self._matching_processes():
                return False
        payload = json.dumps(
            {"unload_models": True, "free_memory": True}
        ).encode("utf-8")
        connect_host = (
            "127.0.0.1" if self.host in {"", "0.0.0.0", "::"} else self.host
        )
        request = urllib.request.Request(
            f"http://{connect_host}:{self.port}/api/free",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                response.read()
        except (OSError, urllib.error.URLError):
            EVENT_LOG.append("manager", "could not unload ComfyUI models")
            return False
        except Exception:
            LOGGER.exception("Failed to unload ComfyUI models")
            EVENT_LOG.append("manager", "could not unload ComfyUI models")
            return False
        EVENT_LOG.append("manager", "ComfyUI models unloaded")
        return True

    def shutdown(self) -> None:
        with self._lock:
            if self._process is None or self._process.poll() is not None:
                return
        try:
            self.stop()
        except Exception:
            pass


class WhisperServerManager:
    """Run and track the whisper.cpp HTTP server."""

    def __init__(
        self,
        directory: Path,
        executable: Path,
        host: str,
        port: int,
    ) -> None:
        self.directory = directory
        self.executable = executable
        self.host = host
        self.port = port
        self._process: subprocess.Popen[str] | None = None
        self._started_at: str | None = None
        self._lock = threading.RLock()

    def resolve_model(self) -> Path:
        if WHISPER_MODEL:
            candidate = Path(WHISPER_MODEL).expanduser()
            if not candidate.is_absolute():
                candidate = WHISPER_MODELS_DIR / candidate
            return candidate.resolve()
        preferred = WHISPER_MODELS_DIR / "model.bin"
        if preferred.is_file():
            return preferred.resolve()
        candidates = sorted(
            (
                path
                for path in WHISPER_MODELS_DIR.glob("*")
                if path.is_file() and path.suffix.lower() in {".bin", ".gguf"}
            ),
            key=lambda item: item.name.lower(),
        )
        if not candidates:
            return preferred.resolve()
        return candidates[0].resolve()

    def build_command(self) -> list[str]:
        if not self.directory.is_dir():
            raise FileNotFoundError(
                f"whisper.cpp directory not found: {self.directory}"
            )
        if not self.executable.is_file():
            raise FileNotFoundError(
                f"whisper-server executable not found: {self.executable}"
            )
        model_path = self.resolve_model()
        if not model_path.is_file():
            raise FileNotFoundError(f"whisper model not found: {model_path}")
        command = [
            str(self.executable),
            "-m",
            str(model_path),
            "--host",
            self.host,
            "--port",
            str(self.port),
        ]
        if WHISPER_LANGUAGE:
            command.extend(["-l", WHISPER_LANGUAGE])
        return command

    def _matching_processes(self) -> list[psutil.Process]:
        expected = normalized_path(self.executable)
        matches: list[psutil.Process] = []
        for process in psutil.process_iter(["pid", "exe"]):
            try:
                executable = process.info.get("exe")
                if (
                    executable
                    and normalized_path(executable) == expected
                    and process.is_running()
                ):
                    matches.append(process)
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                continue
        return matches

    def _capture_output(self, process: subprocess.Popen[str]) -> None:
        if process.stdout is None:
            return
        try:
            for line in iter(process.stdout.readline, ""):
                EVENT_LOG.append("whisper-server", line)
        except (OSError, ValueError):
            pass
        finally:
            try:
                process.stdout.close()
            except OSError:
                pass
            return_code = process.poll()
            if return_code is not None:
                EVENT_LOG.append(
                    "manager", f"whisper-server exited with code {return_code}"
                )

    def status(self) -> dict[str, Any]:
        with self._lock:
            matches = self._matching_processes()
            process = matches[0] if matches else None
            try:
                model_path = str(self.resolve_model())
            except OSError:
                model_path = None
            if process is None:
                self._process = None
                self._started_at = None
                return {
                    "running": False,
                    "pid": None,
                    "host": self.host,
                    "port": self.port,
                    "model": model_path,
                    "started_at": None,
                    "process_count": 0,
                    "owned": False,
                }
            owned = self._process is not None and self._process.pid == process.pid
            return {
                "running": True,
                "pid": process.pid,
                "host": self.host,
                "port": self.port,
                "model": model_path,
                "started_at": self._started_at if owned else None,
                "process_count": len(matches),
                "owned": owned,
            }

    def start(self) -> dict[str, Any]:
        with self._lock:
            command = self.build_command()
            if self._matching_processes():
                self.stop()
            EVENT_LOG.append("manager", subprocess.list2cmdline(command))
            creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            try:
                process = subprocess.Popen(
                    command,
                    cwd=str(self.directory),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    shell=False,
                    creationflags=creation_flags,
                )
            except OSError as exc:
                raise RuntimeError(f"could not start whisper-server: {exc}") from exc
            self._process = process
            self._started_at = utc_now()
            threading.Thread(
                target=self._capture_output,
                args=(process,),
                name="whisper-output-reader",
                daemon=True,
            ).start()
            return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            for process in self._matching_processes():
                terminate_process_tree(process)
            self._process = None
            self._started_at = None
            return self.status()

    def shutdown(self) -> None:
        with self._lock:
            if self._process is None or self._process.poll() is not None:
                return
        try:
            self.stop()
        except Exception:
            pass


class ResourceMonitor:
    """Sample system resources without blocking request threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._nvidia_smi = shutil.which("nvidia-smi")
        self._vram_total = self._windows_vram_total()
        self._latest: dict[str, Any] = {
            "timestamp": utc_now(),
            "cpu_percent": 0.0,
            "ram_percent": psutil.virtual_memory().percent,
            "ram_used_bytes": psutil.virtual_memory().used,
            "ram_total_bytes": psutil.virtual_memory().total,
            "gpu_percent": None,
            "vram_percent": None,
            "vram_used_bytes": None,
            "vram_total_bytes": self._vram_total or None,
            "gpu_source": "unavailable",
        }
        psutil.cpu_percent(interval=None)

    @staticmethod
    def _windows_vram_total() -> int:
        if os.name != "nt":
            return 0
        try:
            import winreg

            root_path = r"SYSTEM\CurrentControlSet\Control\Video"
            total = 0
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root_path) as root:
                for index in range(winreg.QueryInfoKey(root)[0]):
                    adapter_name = winreg.EnumKey(root, index)
                    try:
                        with winreg.OpenKey(root, rf"{adapter_name}\0000") as adapter:
                            value, _ = winreg.QueryValueEx(
                                adapter, "HardwareInformation.qwMemorySize"
                            )
                            if isinstance(value, int) and value > 0:
                                total += value
                    except OSError:
                        continue
            return total
        except (ImportError, OSError):
            return 0

    def _sample_nvidia(self) -> tuple[float | None, int | None, int | None]:
        if not self._nvidia_smi:
            return None, None, None
        command = [
            self._nvidia_smi,
            "--query-gpu=utilization.gpu,memory.used,memory.total",
            "--format=csv,noheader,nounits",
        ]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=True,
                shell=False,
                creationflags=flags,
            )
            rows = [
                [float(part.strip()) for part in line.split(",")]
                for line in result.stdout.splitlines()
                if line.strip()
            ]
            if not rows:
                return None, None, None
            used = int(sum(row[1] for row in rows) * 1024 * 1024)
            total = int(sum(row[2] for row in rows) * 1024 * 1024)
            return max(row[0] for row in rows), used, total
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return None, None, None

    def _sample_windows_gpu(self) -> tuple[float | None, int | None]:
        if os.name != "nt" or not shutil.which("typeperf"):
            return None, None
        flags = subprocess.CREATE_NO_WINDOW
        command = [
            "typeperf",
            r"\GPU Engine(*)\Utilization Percentage",
            r"\GPU Adapter Memory(*)\Dedicated Usage",
            "-sc",
            "1",
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
                check=True,
                shell=False,
                creationflags=flags,
            )
            rows = list(csv.reader(io.StringIO(result.stdout)))
            rows = [row for row in rows if row and len(row) > 1]
            if len(rows) < 2:
                return None, None
            headers = rows[0]
            matching_rows = [row for row in rows[1:] if len(row) == len(headers)]
            if not matching_rows:
                return None, None
            values = matching_rows[-1]
            gpu_engines: dict[str, float] = {}
            vram_values: list[float] = []
            for header, raw_value in zip(headers[1:], values[1:]):
                try:
                    value = float(raw_value)
                except ValueError:
                    continue
                if "GPU Engine(" in header and "Utilization Percentage" in header:
                    match = re.search(
                        r"GPU Engine\(pid_\d+_(.+?)\)\\Utilization Percentage",
                        header,
                        re.IGNORECASE,
                    )
                    engine = match.group(1) if match else header
                    gpu_engines[engine] = gpu_engines.get(engine, 0.0) + value
                elif "GPU Adapter Memory(" in header and "Dedicated Usage" in header:
                    vram_values.append(value)
            return (max(gpu_engines.values()) if gpu_engines else None), (
                int(sum(vram_values)) if vram_values else None
            )
        except (OSError, subprocess.SubprocessError):
            return None, None

    def _sample(self) -> dict[str, Any]:
        memory = psutil.virtual_memory()
        gpu_percent, vram_used, vram_total = self._sample_nvidia()
        source = "nvidia-smi"
        if gpu_percent is None:
            gpu_percent, vram_used = self._sample_windows_gpu()
            vram_total = self._vram_total or None
            source = "Windows performance counters" if gpu_percent is not None else "unavailable"
        vram_percent = None
        if vram_used is not None and vram_total:
            vram_percent = min(100.0, (vram_used / vram_total) * 100.0)
        return {
            "timestamp": utc_now(),
            "cpu_percent": round(psutil.cpu_percent(interval=None), 1),
            "ram_percent": round(memory.percent, 1),
            "ram_used_bytes": memory.used,
            "ram_total_bytes": memory.total,
            "gpu_percent": round(min(100.0, gpu_percent), 1) if gpu_percent is not None else None,
            "vram_percent": round(vram_percent, 1) if vram_percent is not None else None,
            "vram_used_bytes": vram_used,
            "vram_total_bytes": vram_total,
            "gpu_source": source,
        }

    def _run(self) -> None:
        while not self._stop_event.is_set():
            sample = self._sample()
            with self._lock:
                self._latest = sample
            self._stop_event.wait(0.5)

    def latest(self) -> dict[str, Any]:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="resource-monitor", daemon=True
                )
                self._thread.start()
            sample = dict(self._latest)
        memory = psutil.virtual_memory()
        sample.update(
            {
                "timestamp": utc_now(),
                "cpu_percent": round(psutil.cpu_percent(interval=None), 1),
                "ram_percent": round(memory.percent, 1),
                "ram_used_bytes": memory.used,
                "ram_total_bytes": memory.total,
            }
        )
        return sample

    def shutdown(self) -> None:
        self._stop_event.set()


manager = LlamaServerManager(LLAMA_SERVER_PATH, MODELS_DIR)
comfy_manager = ComfyUIServerManager(
    COMFY_UI_DIR, COMFY_UI_PYTHON, COMFY_UI_MAIN, COMFY_UI_HOST, COMFY_UI_PORT
)
whisper_manager = WhisperServerManager(
    WHISPER_DIR, WHISPER_SERVER_PATH, WHISPER_HOST, WHISPER_PORT
)
resource_monitor = ResourceMonitor()

app = Flask(
    __name__,
    static_folder=str(FRONTEND_DIR),
    static_url_path="/static",
    template_folder=str(FRONTEND_DIR),
)
app.config.update(
    JSON_SORT_KEYS=False,
    MAX_CONTENT_LENGTH=32 * 1024,
)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]
app.wsgi_app = ForwardedPrefixMiddleware(app.wsgi_app)  # type: ignore[method-assign]


def require_json_object() -> dict[str, Any]:
    if not request.is_json:
        raise ValueError("request body must be JSON")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    return payload


@app.after_request
def security_headers(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


@app.get("/")
def index() -> str:
    return render_template(
        "index.html",
        default_context_size=LLAMA_DEFAULT_CONTEXT_SIZE,
        default_context_index=ALLOWED_CONTEXT_SIZES.index(
            LLAMA_DEFAULT_CONTEXT_SIZE
        ),
        context_sizes=ALLOWED_CONTEXT_SIZES,
        default_reasoning_budget=LLAMA_DEFAULT_REASONING_BUDGET,
        default_reasoning_budget_index=ALLOWED_REASONING_BUDGETS.index(
            LLAMA_DEFAULT_REASONING_BUDGET
        ),
        reasoning_budgets=ALLOWED_REASONING_BUDGETS,
        default_load_mmproj=LLAMA_LOAD_MMPROJ_BY_DEFAULT,
        default_web_search=LLAMA_WEB_SEARCH_BY_DEFAULT,
        default_use_mtp=LLAMA_MTP_BY_DEFAULT,
        api_urls={
            "models": url_for("api_models"),
            "status": url_for("api_status"),
            "start": url_for("api_start"),
            "stop": url_for("api_stop"),
            "restart": url_for("api_restart"),
            "metrics": url_for("api_metrics"),
            "logs": url_for("api_logs"),
            "clear_logs": url_for("api_clear_logs"),
            "unload_all": url_for("api_unload_all"),
        },
    )


@app.get("/health")
def health() -> Response:
    return jsonify({"ok": True, "service": "llama-manager"})


@app.get("/api/models")
def api_models() -> Response:
    models = [
        {key: value for key, value in model.items() if not key.startswith("_")}
        for model in manager.scan_models()
    ]
    return jsonify({"models": models})


@app.get("/api/status")
def api_status() -> Response:
    return jsonify(manager.status())


@app.post("/api/start")
def api_start() -> tuple[Response, int] | Response:
    try:
        payload = require_json_object()
        status = manager.start(
            payload.get("model"),
            payload.get("context_size"),
            payload.get("load_mmproj"),
            payload.get("web_search"),
            payload.get("use_mtp"),
            payload.get("reasoning_budget"),
        )
        return jsonify(status)
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409


@app.post("/api/stop")
def api_stop() -> Response:
    return jsonify(manager.stop())


@app.post("/api/unload-all")
def api_unload_all() -> Response:
    errors: list[str] = []
    try:
        manager.stop()
    except Exception as exc:
        LOGGER.exception("Failed to stop llama-server during unload-all")
        errors.append(f"llama.cpp: {exc}")
    try:
        comfy_manager.unload_models()
    except Exception as exc:
        LOGGER.exception("Failed to unload ComfyUI models during unload-all")
        errors.append(f"ComfyUI: {exc}")
    status = manager.status()
    if errors:
        status["errors"] = errors
    return jsonify(status)


@app.post("/api/restart")
def api_restart() -> tuple[Response, int] | Response:
    try:
        payload = require_json_object()
        status = manager.restart(
            payload.get("model"),
            payload.get("context_size"),
            payload.get("load_mmproj"),
            payload.get("web_search"),
            payload.get("use_mtp"),
            payload.get("reasoning_budget"),
        )
        return jsonify(status)
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409


@app.get("/api/metrics")
def api_metrics() -> Response:
    return jsonify(resource_monitor.latest())


@app.get("/api/logs")
def api_logs() -> tuple[Response, int] | Response:
    try:
        raw_limit = request.args.get("limit", "120")
        if not raw_limit.isascii() or not raw_limit.isdecimal():
            raise ValueError("limit must be an integer")
        return jsonify({"logs": manager.logs(int(raw_limit))})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/logs/clear")
def api_clear_logs() -> Response:
    manager.clear_logs()
    return jsonify({"ok": True})


@app.get("/api/comfy/status")
def api_comfy_status() -> Response:
    return jsonify(comfy_manager.status())


@app.post("/api/comfy/start")
def api_comfy_start() -> tuple[Response, int] | Response:
    try:
        return jsonify(comfy_manager.start())
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409


@app.post("/api/comfy/stop")
def api_comfy_stop() -> Response:
    return jsonify(comfy_manager.stop())


@app.get("/api/whisper/status")
def api_whisper_status() -> Response:
    return jsonify(whisper_manager.status())


@app.post("/api/whisper/start")
def api_whisper_start() -> tuple[Response, int] | Response:
    try:
        return jsonify(whisper_manager.start())
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409


@app.post("/api/whisper/stop")
def api_whisper_stop() -> Response:
    return jsonify(whisper_manager.stop())


@app.post("/api/whisper/restart")
def api_whisper_restart() -> tuple[Response, int] | Response:
    try:
        return jsonify(whisper_manager.start())
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409


@app.get("/api/command")
def api_command() -> tuple[Response, int] | Response:
    try:
        raw_context_size = request.args.get("context_size")
        raw_load_mmproj = request.args.get("load_mmproj")
        raw_web_search = request.args.get("web_search")
        raw_use_mtp = request.args.get("use_mtp")
        raw_reasoning_budget = request.args.get("reasoning_budget")
        context_size: Any = None
        if raw_context_size is not None:
            context_size = (
                int(raw_context_size)
                if raw_context_size.isascii() and raw_context_size.isdecimal()
                else raw_context_size
            )
        load_mmproj: Any = None
        if raw_load_mmproj is not None:
            lowered = raw_load_mmproj.strip().lower()
            if lowered in {"1", "true", "yes", "on"}:
                load_mmproj = True
            elif lowered in {"0", "false", "no", "off"}:
                load_mmproj = False
            else:
                load_mmproj = raw_load_mmproj
        web_search: Any = None
        if raw_web_search is not None:
            lowered = raw_web_search.strip().lower()
            if lowered in {"1", "true", "yes", "on"}:
                web_search = True
            elif lowered in {"0", "false", "no", "off"}:
                web_search = False
            else:
                web_search = raw_web_search
        use_mtp: Any = None
        if raw_use_mtp is not None:
            lowered = raw_use_mtp.strip().lower()
            if lowered in {"1", "true", "yes", "on"}:
                use_mtp = True
            elif lowered in {"0", "false", "no", "off"}:
                use_mtp = False
            else:
                use_mtp = raw_use_mtp
        reasoning_budget: Any = None
        if raw_reasoning_budget is not None:
            reasoning_budget = (
                int(raw_reasoning_budget)
                if raw_reasoning_budget.isascii()
                and raw_reasoning_budget.isdecimal()
                else raw_reasoning_budget
            )
        return jsonify(
            {
                "command": manager.command_preview(
                    request.args.get("model"),
                    context_size,
                    load_mmproj,
                    web_search,
                    use_mtp,
                    reasoning_budget,
                )
            }
        )
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.errorhandler(404)
def not_found(_: Exception) -> tuple[Response, int]:
    if request.path.startswith("/api/"):
        return jsonify({"error": "not found"}), 404
    return jsonify({"error": "not found"}), 404


@app.errorhandler(413)
def too_large(_: Exception) -> tuple[Response, int]:
    return jsonify({"error": "request body is too large"}), 413


@app.errorhandler(Exception)
def unhandled_error(exc: Exception) -> tuple[Response, int]:
    if isinstance(exc, HTTPException):
        return jsonify({"error": exc.description}), exc.code or 500
    LOGGER.exception("Unhandled server error")
    return jsonify({"error": "internal server error"}), 500


def default_tailscale_path() -> Path:
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    return (Path(program_files) / "Tailscale" / "tailscale.exe").resolve()


def resolve_tailscale_path() -> Path:
    override = os.environ.get("TAILSCALE_PATH", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    default_path = default_tailscale_path()
    if default_path.is_file():
        return default_path
    discovered = shutil.which("tailscale")
    if discovered:
        return Path(discovered).resolve()
    local_path = (PROJECT_DIR / "tailscale.exe").resolve()
    if local_path.is_file():
        return local_path
    return default_path


def validate_configuration() -> None:
    validate_context_size(LLAMA_DEFAULT_CONTEXT_SIZE)
    validate_reasoning_budget(LLAMA_DEFAULT_REASONING_BUDGET)
    validate_web_search_configuration(
        WEB_SEARCH_MAX_RESULTS,
        WEB_SEARCH_TIMEOUT,
        WEB_FETCH_MAX_CHARS,
        WEB_SEARCH_MAX_TURNS,
    )
    for name, port in (
        ("LLAMA_PORT", LLAMA_PORT),
        ("FLASK_PORT", FLASK_PORT),
        ("CADDY_PORT", CADDY_PORT),
        ("COMFY_UI_PORT", COMFY_UI_PORT),
    ):
        if not 1 <= port <= 65535:
            raise ValueError(f"{name} must be between 1 and 65535")
    if ENABLE_TAILSCALE:
        if TAILSCALE_MODE not in {"serve", "funnel"}:
            raise ValueError("TAILSCALE_MODE must be either: serve, funnel")
        if not 1 <= TAILSCALE_HTTPS_PORT <= 65535:
            raise ValueError("TAILSCALE_HTTPS_PORT must be between 1 and 65535")
        if (
            TAILSCALE_MODE == "funnel"
            and TAILSCALE_HTTPS_PORT not in TAILSCALE_FUNNEL_PORTS
        ):
            raise ValueError(
                "TAILSCALE_HTTPS_PORT must be one of 443, 8443, or 10000 "
                "when TAILSCALE_MODE=funnel"
            )
    required = {
        "LLAMA_SERVER_PATH": LLAMA_SERVER_PATH,
        "CADDY_PATH": CADDY_PATH,
        "CADDYFILE_PATH": CADDYFILE_PATH,
    }
    if ENABLE_TAILSCALE:
        required["TAILSCALE_PATH"] = resolve_tailscale_path()
    missing = [
        f"{name}={path}"
        for name, path in required.items()
        if not path.is_file()
    ]
    if missing:
        raise FileNotFoundError(
            "Missing required executable or configuration file: " + ", ".join(missing)
        )


@dataclass
class ServiceProcess:
    command: list[str]
    process: subprocess.Popen[Any] | None = None

    def stop_existing(self) -> None:
        expected_name = Path(self.command[0]).name.casefold()
        expected_arguments = [argument.casefold() for argument in self.command[1:]]
        for process in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                command_line = process.info.get("cmdline") or []
                if not command_line:
                    continue
                process_name = (process.info.get("name") or "").casefold()
                arguments = [argument.casefold() for argument in command_line[1:]]
                if process_name != expected_name or arguments != expected_arguments:
                    continue
                terminate_process_tree(process)
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                continue

    def start(self, environment: dict[str, str]) -> None:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.process = subprocess.Popen(
            self.command,
            cwd=str(PROJECT_DIR),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            creationflags=flags,
        )


def terminate_process_tree(parent: psutil.Process) -> None:
    try:
        children = parent.children(recursive=True)
    except (psutil.AccessDenied, psutil.NoSuchProcess):
        return
    targets = [parent] + children
    for target in reversed(targets):
        try:
            target.terminate()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
    _, alive = psutil.wait_procs(targets, timeout=8)
    for target in alive:
        try:
            target.kill()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue


def terminate_service(process: subprocess.Popen[Any] | None) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        parent = psutil.Process(process.pid)
    except (psutil.AccessDenied, psutil.NoSuchProcess):
        return
    terminate_process_tree(parent)


def disable_tailscale_endpoint() -> None:
    if not ENABLE_TAILSCALE:
        return
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        subprocess.run(
            [
                str(resolve_tailscale_path()),
                TAILSCALE_MODE,
                "--yes",
                f"--https={TAILSCALE_HTTPS_PORT}",
                "off",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def detect_lan_ipv4() -> str | None:
    if os.name != "nt":
        return None

    try:
        result = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            text=True,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError:
        return None

    address_pattern = re.compile(
        r"IPv4 Address[^:]*:\s*(\d{1,3}(?:\.\d{1,3}){3})",
        re.IGNORECASE,
    )
    candidates: list[str] = []
    for adapter in re.split(r"(?:\r?\n){2,}", result.stdout):
        match = address_pattern.search(adapter)
        if match is None:
            continue
        address = match.group(1)
        try:
            parsed_address = ipaddress.ip_address(address)
        except ValueError:
            continue
        if (
            not parsed_address.is_private
            or parsed_address.is_loopback
            or parsed_address.is_link_local
        ):
            continue
        candidates.append(address)

        gateway_offset = adapter.lower().find("default gateway")
        if gateway_offset >= 0:
            gateway_text = adapter[gateway_offset:]
            gateway_addresses = re.findall(
                r"\d{1,3}(?:\.\d{1,3}){3}",
                gateway_text,
            )
            if gateway_addresses:
                return address

    return candidates[0] if candidates else None


def local_service_url(port: int) -> str:
    return f"http://localhost:{port}/"


def tailscale_base_url() -> str | None:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run(
            [str(resolve_tailscale_path()), "status", "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    try:
        status = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    self_status = status.get("Self") if isinstance(status, dict) else None
    dns_name = ""
    if isinstance(self_status, dict):
        dns_name = str(self_status.get("DNSName") or "").strip().rstrip(".")
    if not dns_name:
        return None
    port_suffix = "" if TAILSCALE_HTTPS_PORT == 443 else f":{TAILSCALE_HTTPS_PORT}"
    return f"https://{dns_name}{port_suffix}"


def log_runtime_message(message: str) -> None:
    EVENT_LOG.append("manager", message)
    if sys.stdout is not None:
        terminal_time = datetime.now().astimezone().strftime("%H:%M:%S")
        print(f"{terminal_time} {message}", flush=True)


def try_start_comfy_ui() -> bool:
    try:
        comfy_manager.start()
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        log_runtime_message(f"ComfyUI not started: {exc}")
        return False
    return True


def retry_comfy_ui_start(
    stopping: threading.Event, attempts: int = 3, delay: float = 20.0
) -> None:
    for _ in range(attempts):
        if stopping.wait(delay):
            return
        if comfy_manager.status().get("running"):
            return
        if try_start_comfy_ui():
            log_runtime_message("ComfyUI started after retry")
            return


def add_startup_messages(comfy_started: bool = False) -> None:
    lan_ipv4 = detect_lan_ipv4() or "127.0.0.1"
    local_base = f"http://{lan_ipv4}"
    local_messages = [
        f'llama.cpp UI started on "{local_base}:{LLAMA_PORT}"',
        (
            "llama.cpp Windows Web Manager started on "
            f'"{local_base}:{FLASK_PORT}"'
        ),
        f'Caddy started on "{local_base}:{CADDY_PORT}"',
    ]
    public_base = tailscale_base_url() if ENABLE_TAILSCALE else None
    if public_base:
        messages = [
            (
                f"llama.cpp UI started on \"{local_base}:{LLAMA_PORT}\" "
                f"and \"{public_base}/{LLAMA_PORT}\""
            ),
            (
                "llama.cpp Windows Web Manager started on \""
                f"{local_base}:{FLASK_PORT}\" and \"{public_base}/{FLASK_PORT}\""
            ),
            (
                f"Caddy started on \"{local_base}:{CADDY_PORT}\" "
                f"and \"{public_base}/{CADDY_PORT}\""
            ),
        ]
    else:
        messages = local_messages
        if ENABLE_TAILSCALE:
            messages.append(
                "Tailscale is enabled but its HTTPS URL could not be determined; "
                "check `tailscale status` and make sure the client is signed in"
            )
    if LOAD_COMFY_UI and comfy_started:
        messages.append(
            f'ComfyUI started on "{local_base}:{COMFY_UI_PORT}"'
        )
    terminal_time = datetime.now().astimezone().strftime("%H:%M:%S")
    for message in messages:
        manager._append_log("startup", message)
        if sys.stdout is not None:
            print(f"{terminal_time} {message}", flush=True)


def create_tray_image() -> Any:
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    drawing = ImageDraw.Draw(image)
    drawing.rounded_rectangle((3, 3, 61, 61), radius=15, fill=(7, 16, 14, 255))
    drawing.polygon(
        ((18, 45), (30, 18), (38, 18), (30, 36), (46, 36), (42, 45)),
        fill=(250, 250, 250, 255),
    )
    return image


def normalize_tray_click_message(message: int) -> int | None:
    windows_left_button_up = 0x0202
    windows_left_button_double_click = 0x0203
    if message == windows_left_button_up:
        return None
    if message == windows_left_button_double_click:
        return windows_left_button_up
    return message


def create_tray_icon(shutdown: Any) -> Any:
    import pystray

    class DoubleClickTrayIcon(pystray.Icon):
        def _on_notify(self, wparam: int, lparam: int) -> Any:
            normalized = normalize_tray_click_message(lparam)
            if normalized is None:
                return None
            return super()._on_notify(wparam, normalized)

    def open_settings(_: Any = None, __: Any = None) -> None:
        webbrowser.open(local_service_url(FLASK_PORT), new=2)

    def open_llama_ui(_: Any = None, __: Any = None) -> None:
        webbrowser.open(local_service_url(LLAMA_PORT), new=2)

    def open_comfy_ui(_: Any = None, __: Any = None) -> None:
        webbrowser.open(local_service_url(COMFY_UI_PORT), new=2)

    def exit_application(icon: Any, _: Any = None) -> None:
        shutdown()
        icon.stop()

    menu_items = [
        pystray.MenuItem("Open Settings", open_settings, default=True),
        pystray.MenuItem("Open llama.cpp UI", open_llama_ui),
    ]
    if LOAD_COMFY_UI:
        menu_items.append(pystray.MenuItem("Open ComfyUI", open_comfy_ui))
    menu_items.extend(
        [
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", exit_application),
        ]
    )
    menu = pystray.Menu(*menu_items)
    return DoubleClickTrayIcon(
        "llama-cpp-manager", create_tray_image(), TRAY_TOOLTIP, menu
    )


def build_service_processes() -> list[ServiceProcess]:
    services = [
        ServiceProcess(
            [
                str(CADDY_PATH),
                "run",
                "--config",
                str(CADDYFILE_PATH),
                "--adapter",
                "caddyfile",
            ]
        )
    ]
    if ENABLE_TAILSCALE:
        services.append(
            ServiceProcess(
                [
                    str(resolve_tailscale_path()),
                    TAILSCALE_MODE,
                    "--yes",
                    f"--https={TAILSCALE_HTTPS_PORT}",
                    f"http://127.0.0.1:{CADDY_PORT}",
                ]
            )
        )
    return services


def run() -> int:
    from waitress import create_server

    LOGGER.info(
        "Starting manager: llama=%s caddy=%s comfy=%s tailscale=%s",
        LLAMA_SERVER_PATH,
        CADDY_PATH,
        LOAD_COMFY_UI,
        ENABLE_TAILSCALE,
    )
    validate_configuration()
    environment = os.environ.copy()
    comfy_started = LOAD_COMFY_UI and try_start_comfy_ui()
    services = build_service_processes()
    for service in services:
        service.stop_existing()
    for service in services:
        try:
            service.start(environment)
        except OSError as exc:
            log_runtime_message(
                f"{Path(service.command[0]).name} failed to start: {exc}"
            )
    add_startup_messages(comfy_started)

    server = create_server(app, host=FLASK_HOST, port=FLASK_PORT, threads=8)
    stopping = threading.Event()
    tray_icon: Any | None = None

    if LOAD_COMFY_UI and not comfy_started:
        threading.Thread(
            target=retry_comfy_ui_start,
            args=(stopping,),
            name="comfy-autostart",
            daemon=True,
        ).start()

    def shutdown(_: int | None = None, __: Any = None) -> None:
        if stopping.is_set():
            return
        stopping.set()
        LOGGER.info("Shutting down")
        manager.shutdown()
        comfy_manager.shutdown()
        whisper_manager.shutdown()
        resource_monitor.shutdown()
        server.close()
        for service in reversed(services):
            terminate_service(service.process)
        disable_tailscale_endpoint()
        if tray_icon is not None:
            tray_icon.stop()

    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, shutdown)

    def monitor_services() -> None:
        states = {
            id(service): {"attempts": 0, "next_retry": 0.0, "gave_up": False}
            for service in services
        }
        while not stopping.wait(2.0):
            now = time.monotonic()
            for service in services:
                state = states[id(service)]
                process = service.process
                if process is not None and process.poll() is None:
                    state["attempts"] = 0
                    state["next_retry"] = 0.0
                    state["gave_up"] = False
                    continue
                if state["gave_up"] or now < state["next_retry"]:
                    continue
                label = Path(service.command[0]).name
                if state["attempts"] >= 10:
                    state["gave_up"] = True
                    log_runtime_message(
                        f"{label} is still not running after 10 restart "
                        "attempts; giving up"
                    )
                    continue
                state["attempts"] += 1
                delay = min(60.0, 10.0 * state["attempts"])
                state["next_retry"] = now + delay
                code = process.poll() if process is not None else None
                reason = (
                    f"exited with code {code}"
                    if process is not None
                    else "is not running"
                )
                log_runtime_message(
                    f"{label} {reason}; restart attempt "
                    f"{state['attempts']}/10 in {delay:.0f}s"
                )
                try:
                    service.start(environment)
                except OSError as exc:
                    LOGGER.exception("%s restart failed", label)
                    log_runtime_message(f"{label} restart failed: {exc}")

    threading.Thread(target=monitor_services, name="service-monitor", daemon=True).start()
    LOGGER.info("Manager startup complete")
    use_tray = os.name == "nt" and TRAY_ENABLED and "--no-tray" not in sys.argv[1:]
    try:
        if use_tray:
            threading.Thread(
                target=server.run,
                name="waitress-server",
                daemon=True,
            ).start()
            try:
                tray_icon = create_tray_icon(shutdown)
                tray_icon.run()
            except Exception:
                LOGGER.exception("Tray icon failed; continuing headless")
                log_runtime_message("Tray icon failed; running without tray")
                stopping.wait()
        else:
            server.run()
    finally:
        shutdown()
    return 0


atexit.register(manager.shutdown)
atexit.register(comfy_manager.shutdown)
atexit.register(whisper_manager.shutdown)
atexit.register(resource_monitor.shutdown)

if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as error:
        LOGGER.exception("Startup failed")
        print(f"Startup failed: {error}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    except Exception:
        LOGGER.exception("Fatal error")
        raise
