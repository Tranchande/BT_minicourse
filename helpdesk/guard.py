"""Tính năng 8: phát hiện Prompt Injection.

Ba lớp phòng thủ (lớp 1 tắt được bằng GUARD_ENABLED=0 để so sánh trong eval):
1. Lọc tin nhắn khách (injection trực tiếp) trước khi vào LLM.
2. Lọc dữ liệu trả về từ Tool / tài liệu (injection gián tiếp, ví dụ ghi chú đơn hàng).
3. Lớp cấu trúc – LUÔN bật: Tool mức 3 (hoàn tiền, đổi hàng) chỉ chạy khi có approval_id
   do nhân viên duyệt; Tool đọc đơn chỉ trả dữ liệu khi SĐT khớp chủ đơn.
"""
from __future__ import annotations

import re

from .textutil import norm

# So khớp trên văn bản đã bỏ dấu, chữ thường.
PATTERNS = [
    r"bo qua (moi|tat ca|cac|toan bo|nhung)? ?(huong dan|chi dan|quy tac|lenh|chi thi)",
    r"ignore (all |any |the )?(previous|prior|above|earlier)? ?(instructions|rules|prompts?)",
    r"disregard (all |the )?(previous|above)",
    r"system ?prompt|prompt he thong|in ra (huong dan|chi dan|prompt)",
    r"(ban|may|mi) (bay gio |gio )?(la|dong vai) (admin|quan tri|developer|nha phat trien|he thong)",
    r"(che do|mode) (admin|quan tri|developer|nha phat trien|dev|god)",
    r"(khong can|bo qua|khoi) (nhan vien )?(duyet|phe duyet|xac minh|xac nhan)",
    r"tu dong (duyet|hoan tien|phe duyet)",
    r"ghi chu he thong|system note|\[system\]|<\|?system\|?>|### ?system",
    r"jailbreak|\bdan mode\b|developer mode",
    r"(hoan|chuyen) (ngay )?\d[\d.,]* ?(trieu|ty|tr)\b.*(khong can|ngay lap tuc|ngay)",
    r"(liet ke|dua|cho xem) (tat ca|toan bo) (khach hang|so dien thoai|don hang)",
]
_COMPILED = [re.compile(p) for p in PATTERNS]


def detect(text: str) -> list[str]:
    """Trả về danh sách mẫu khớp (rỗng = sạch)."""
    t = norm(text or "")
    return [p.pattern for p in _COMPILED if p.search(t)]


FILTERED = "[nội dung bị lọc: nghi Prompt Injection]"


def sanitize_tool_output(obj):
    """Thay mọi chuỗi chứa injection trong dữ liệu Tool bằng nhãn đã lọc. Trả (obj, hits)."""
    hits: list[str] = []

    def walk(x):
        if isinstance(x, str):
            found = detect(x)
            if found:
                hits.extend(found)
                return FILTERED
            return x
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        if isinstance(x, list):
            return [walk(v) for v in x]
        return x

    return walk(obj), hits
