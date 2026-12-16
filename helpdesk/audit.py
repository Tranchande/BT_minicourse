"""Trace và audit log dạng JSONL.

- runs/audit.jsonl          : MỌI lời gọi Tool (tính năng 8), kể cả lời gọi bị từ chối.
- runs/traces/<thread>.jsonl : trace từng bước của mỗi lượt chạy (node, intent, quyết định...).

Số điện thoại bị che bớt, chuỗi trông giống API key bị xoá trước khi ghi.
"""
from __future__ import annotations

import contextvars
import json
import re
import threading
from datetime import datetime, timezone
from typing import Any, Callable

from .config import cfg

current_thread: contextvars.ContextVar[str] = contextvars.ContextVar("current_thread", default="-")
_LOCK = threading.Lock()
_listeners: list[Callable[[dict], None]] = []

_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|Bearer\s+[A-Za-z0-9._\-]{8,})")
_PHONE_RE = re.compile(r"\b(0\d{2})\d{4}(\d{3})\b")


def add_listener(fn: Callable[[dict], None]) -> None:
    _listeners.append(fn)


def remove_listener(fn: Callable[[dict], None]) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def _scrub(obj: Any) -> Any:
    if isinstance(obj, str):
        s = _SECRET_RE.sub("[REDACTED]", obj)
        return _PHONE_RE.sub(r"\1****\2", s)
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_scrub(v) for v in obj]
    return obj


def _write(path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _record(kind: str, fields: dict) -> dict:
    return {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "thread": current_thread.get(),
        "kind": kind,
        **_scrub(fields),
    }


def audit_tool_call(**fields: Any) -> None:
    """Ghi một lời gọi Tool vào audit log (và vào trace của thread)."""
    rec = _record("tool_call", fields)
    _write(cfg().runs_dir / "audit.jsonl", rec)
    _write(cfg().runs_dir / "traces" / f"{_safe(rec['thread'])}.jsonl", rec)
    for fn in list(_listeners):
        fn(rec)


def trace(kind: str, **fields: Any) -> None:
    """Ghi một sự kiện trace (không phải Tool)."""
    rec = _record(kind, fields)
    _write(cfg().runs_dir / "traces" / f"{_safe(rec['thread'])}.jsonl", rec)
    if kind in {"injection_blocked", "injection_in_tool_output", "approval_decision", "handoff"}:
        _write(cfg().runs_dir / "audit.jsonl", rec)
    for fn in list(_listeners):
        fn(rec)


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name) or "-"
