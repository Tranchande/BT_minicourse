"""Tiện ích xử lý tiếng Việt: bỏ dấu, tách từ, chuẩn hoá mã đơn / số điện thoại."""
from __future__ import annotations

import re
import unicodedata

ORDER_RE = re.compile(r"\b[dD][mM][\s\-]?(\d{4})\b")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.\-]?\d){9}(?!\d)")


def unaccent(text: str) -> str:
    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return text.replace("đ", "d").replace("Đ", "D")


def norm(text: str) -> str:
    """Chữ thường, bỏ dấu, gộp khoảng trắng – dùng để so khớp từ khoá."""
    return re.sub(r"\s+", " ", unaccent(text.lower())).strip()


def tokens(text: str) -> list[str]:
    """Tách âm tiết; giữ cả dạng có dấu và không dấu để khách gõ không dấu vẫn tìm được."""
    text = unicodedata.normalize("NFC", text.lower())
    raw = re.findall(r"[0-9a-zA-ZÀ-ỹđĐ]+", text)
    out: list[str] = []
    for t in raw:
        out.append(t)
        u = unaccent(t)
        if u != t:
            out.append(u)
    return out


def find_order_id(text: str) -> str | None:
    m = ORDER_RE.search(text)
    return f"DM{m.group(1)}" if m else None


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("84") and len(digits) == 11:
        digits = "0" + digits[2:]
    return digits


def find_phone(text: str) -> str | None:
    m = PHONE_RE.search(text)
    return normalize_phone(m.group(0)) if m else None


def money(v: int | float) -> str:
    return f"{int(v):,}".replace(",", ".") + "đ"
