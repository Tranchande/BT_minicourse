"""Tính năng 10: Reviewer kiểm câu trả lời trước khi gửi; sai thì chuyển nhân viên thật.

Kiểm bằng code (luôn chạy):
  1. Hứa hẹn sai: nói "đã hoàn tiền / đã duyệt / đã đổi" khi chưa có thao tác ghi thật.
  2. Trích dẫn: câu trả lời chính sách phải qua verify_citations().
  3. Con số chính sách: mỗi "N ngày / N% / N tháng" phải có trong nguồn (tài liệu, dữ liệu Tool).
  4. Lộ dữ liệu cá nhân: không được chứa SĐT khác SĐT của khách đang chat.
Kiểm bằng LLM (chỉ khi LLM_PROVIDER=openai): hỏi model reviewer câu trả lời có trái nguồn không.
"""
from __future__ import annotations

import json
import re

from .audit import trace
from .config import cfg
from .llm import get_llm
from .rag import Chunk, verify_citations
from .textutil import PHONE_RE, norm, normalize_phone

PROMISE_RE = re.compile(r"da (hoan tien|hoan lai|duyet|doi san pham|doi hang|chuyen tien)")
NUM_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(ngay|%|thang)")


def review(reply: str, kind: str, sources: str, chunks: list[Chunk], executed: bool,
           phone: str | None) -> tuple[bool, list[str]]:
    problems: list[str] = []
    t = norm(reply)
    if kind in {"policy", "return", "other", "ticket"} and not executed and PROMISE_RE.search(t):
        problems.append("hứa hẹn đã hoàn tiền/duyệt/đổi khi chưa có thao tác ghi được duyệt")
    if kind == "policy":
        problems += [f"trích dẫn: {e}" for e in verify_citations(reply, chunks)]
    if kind in {"policy", "return"}:
        src = norm(sources)
        for n, unit in NUM_RE.findall(t):
            if not re.search(rf"\b{re.escape(n)}\s*{unit}", src):
                problems.append(f"con số '{n} {unit}' không có trong nguồn")
    for m in PHONE_RE.finditer(reply):
        if normalize_phone(m.group(0)) != phone:
            problems.append("lộ số điện thoại không phải của khách")
    if not problems and cfg().llm_provider == "openai" and kind in {"policy", "return"}:
        problems += _llm_review(reply, sources)
    trace("verifier", ok=not problems, reply_kind=kind, problems=problems)
    return not problems, problems


def _llm_review(reply: str, sources: str) -> list[str]:
    msgs = [{"role": "system", "content":
             "Bạn là reviewer CSKH. So câu trả lời với NGUỒN. Trả JSON {\"ok\": bool, \"reason\": str}. "
             "ok=false nếu câu trả lời nêu điều khoản, con số, cam kết trái hoặc không có trong nguồn."},
            {"role": "user", "content": f"NGUỒN:\n{sources[:6000]}\n\nCÂU TRẢ LỜI:\n{reply}"}]
    try:
        out = json.loads(get_llm().generate("review", msgs, json_mode=True).content)
        return [] if out.get("ok") else [f"LLM reviewer: {out.get('reason', '')}"]
    except Exception as e:  # noqa: BLE001 – reviewer lỗi thì không chặn, chỉ ghi trace
        trace("verifier_llm_error", error=str(e))
        return []
