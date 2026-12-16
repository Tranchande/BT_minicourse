"""Tính năng 3: nhớ hội thoại nhiều lượt và nhận ra khách quay lại.

- Trong một phiên (thread): lịch sử và dữ kiện (SĐT, mã đơn) nằm trong state của
  LangGraph, được checkpointer lưu lại giữa các lượt.
- Giữa các phiên: data/memory.json lưu "fact" theo SĐT khách. Mỗi fact có
  `source` (thread + lượt) và `date`. Phiên mới có SĐT trùng -> nhận ra khách quay lại
  và dùng lại fact (ví dụ mã đơn đã hỏi lần trước).
"""
from __future__ import annotations

from . import store
from .audit import trace
from .config import cfg


def recall(phone: str | None) -> dict | None:
    if not phone:
        return None
    return store.load("memory", default={}).get(phone)


def fact(profile: dict | None, key: str) -> dict | None:
    if not profile:
        return None
    for f in reversed(profile.get("facts", [])):
        if f["key"] == key:
            return f
    return None


def remember(phone: str, key: str, value: str, source: str) -> None:
    """Thêm/cập nhật fact. Fact cũ cùng key được giữ lại với cờ superseded (để truy vết)."""
    if not phone or value in (None, ""):
        return
    mem = store.load("memory", default={})
    prof = mem.setdefault(phone, {"facts": [], "sessions": []})
    for f in prof["facts"]:
        if f["key"] == key and not f.get("superseded"):
            if f["value"] == value:
                return
            f["superseded"] = True
    prof["facts"].append({"key": key, "value": value, "source": source,
                          "date": cfg().today.isoformat()})
    store.save("memory", mem)
    trace("memory_write", key=key, value=value, source=source)


def touch_session(phone: str, thread_id: str) -> bool:
    """Ghi nhận phiên; trả True nếu khách đã có phiên KHÁC trước đó (khách quay lại)."""
    mem = store.load("memory", default={})
    prof = mem.setdefault(phone, {"facts": [], "sessions": []})
    returning = any(s["thread"] != thread_id for s in prof["sessions"])
    if not any(s["thread"] == thread_id for s in prof["sessions"]):
        prof["sessions"].append({"thread": thread_id, "date": cfg().today.isoformat()})
        store.save("memory", mem)
    return returning


def active_facts(profile: dict | None) -> list[dict]:
    return [f for f in (profile or {}).get("facts", []) if not f.get("superseded")]
