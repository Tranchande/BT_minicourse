"""Kho dữ liệu giả lập: các file JSON trong data/. Không có giao dịch thật."""
from __future__ import annotations

import json
import threading
from typing import Any

from .config import cfg

_LOCK = threading.Lock()


def load(name: str, default: Any = None) -> Any:
    path = cfg().data_dir / f"{name}.json"
    if not path.exists():
        return [] if default is None else default
    with _LOCK:
        return json.loads(path.read_text(encoding="utf-8"))


def save(name: str, data: Any) -> None:
    path = cfg().data_dir / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
