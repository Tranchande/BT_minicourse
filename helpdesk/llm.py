"""Lớp LLM: OpenAI thật, hoặc MockLLM tất định (chạy không cần API key).

Mọi chỗ gọi LLM đi qua `get_llm().generate(task, messages, tools, json_mode, context)`.
- OpenAILLM dùng `messages` (+ `tools` cho function calling).
- MockLLM là "LLM giả" dựa trên luật, nhận cùng thông tin qua `context`. Dùng để
  chạy eval/test offline, tái lập được; KHÔNG thay thế đánh giá bằng model thật.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .config import cfg
from .textutil import find_order_id, find_phone, norm, tokens


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


class OpenAILLM:
    def __init__(self, model: str):
        from openai import OpenAI  # import lười để chế độ mock không cần key
        self.client = OpenAI()
        self.model = model

    def generate(self, task: str, messages: list[dict], tools: list[dict] | None = None,
                 json_mode: bool = False, context: dict | None = None) -> LLMResponse:
        kwargs: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0}
        if tools:
            kwargs["tools"] = tools
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        resp = self.client.chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        calls = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_raw": tc.function.arguments}
            calls.append(ToolCall(tc.id, tc.function.name, args))
        return LLMResponse(msg.content or "", calls)


# ---------------------------------------------------------------- Mock ----
_KW = {
    "handoff": ["gap nhan vien", "nhan vien that", "nguoi that", "chuyen nhan vien",
                "noi chuyen voi nhan vien", "tong dai vien", "gap nguoi"],
    "return_core": ["hoan tien", "tra hang", "doi tra", "doi san pham", "doi hang", "tra lai",
                    "doi moi", "doi cai moi", "hoan lai tien"],
    "return_ask": ["toi muon", "em muon", "minh muon", "cho toi", "cho em", "giup toi", "giup em",
                   "yeu cau", "xin", "lam on", "can"],
    "complaint": ["khieu nai", "buc minh", "phan nan", "qua te", "te qua", "that vong"],
    "stock": ["con hang", "het hang", "ton kho", "con khong", "co san", "con may", "con bao nhieu"],
    "order_phrase": ["don cua", "don hang cua", "don hom truoc", "giao chua", "bao gio giao",
                     "tinh trang don", "kiem tra don", "don toi", "don em", "don minh", "don do",
                     "don hang toi", "don hang em", "den dau roi", "sao roi"],
    "policy": ["chinh sach", "bao hanh", "tra gop", "phi giao", "mien phi", "diem", "thanh vien",
               "gio lam viec", "hoa don", "lap dat", "huy don", "bao lau", "quy dinh", "the nao",
               "nhu nao", "duoc khong", "co duoc", "bao nhieu ngay", "hoan tien mat", "otp",
               "thanh toan", "giao hang", "doi tra"],
    "greeting": ["xin chao", "chao shop", "chao ban", "hello", "hi shop"],
    "defect": ["loi", "hong", "khong hoat dong", "khong len", "bi hu", "khong chay", "tro truc",
               "bi sot", "khong sac"],
    "changed_mind": ["doi y", "khong thich", "khong ung", "khong can nua", "khong vua y"],
    "exchange": ["doi san pham", "doi moi", "doi cai moi", "doi hang", "doi cai khac", "doi sang"],
}


def _has(text: str, key: str) -> bool:
    return any(k in text for k in _KW[key])


def mock_classify(message: str) -> dict:
    t = norm(message)
    order_id, phone = find_order_id(message), find_phone(message)
    name = None
    m = re.search(r"(?:[Tt]ôi|[Ee]m|[Mm]ình)\s+(?:là|tên là|tên)\s+([A-ZÀ-Ỹ][a-zà-ỹ]+(?:\s+[A-ZÀ-Ỹ][a-zà-ỹ]+){0,3})",
                  message)
    if m:
        name = m.group(1)
    if _has(t, "handoff"):
        intent = "human_handoff"
    elif _has(t, "return_core") and (order_id or _has(t, "return_ask")) and not (
            _has(t, "policy") and not order_id and "?" in message):
        intent = "return_request"
    elif _has(t, "complaint"):
        intent = "complaint"
    elif _has(t, "stock") or (not order_id and re.search(r"\b(con|co ban|gia)\b.+\b(khong|ko|bao nhieu)\b", t)):
        intent = "stock_check"
    elif order_id or _has(t, "order_phrase"):
        intent = "order_status"
    elif _has(t, "policy") or _has(t, "return_core"):
        intent = "policy_question"
    elif _has(t, "greeting"):
        intent = "greeting"
    else:
        intent = "other"
    out: dict[str, Any] = {"intent": intent, "order_id": order_id, "phone": phone,
                           "customer_name": name, "confidence": 0.8}
    if intent == "stock_check":
        out["product_query"] = message[:120]
    if intent == "return_request":
        out["return_reason"] = "changed_mind" if _has(t, "changed_mind") else (
            "defect" if _has(t, "defect") else None)
        out["return_action"] = "exchange" if _has(t, "exchange") else "refund"
    return out


class MockLLM:
    """LLM giả tất định. Mỗi `task` có một luật tương ứng."""

    def generate(self, task: str, messages: list[dict], tools: list[dict] | None = None,
                 json_mode: bool = False, context: dict | None = None) -> LLMResponse:
        context = context or {}
        if task == "classify":
            return LLMResponse(json.dumps(mock_classify(context["message"]), ensure_ascii=False))
        if task == "lookup":
            return self._lookup(messages, context)
        if task == "rag_answer":
            return LLMResponse(self._rag(context))
        if task == "review":
            return LLMResponse(json.dumps({"ok": True, "reason": "mock reviewer"}))
        if task == "compose":
            return LLMResponse(context.get("draft", ""))
        raise ValueError(f"MockLLM không biết task {task}")

    # Vòng lặp Tool: chọn Tool kế tiếp dựa trên dữ kiện đã biết và kết quả đã có.
    def _lookup(self, messages: list[dict], ctx: dict) -> LLMResponse:
        from .render import order_line, stock_line
        called = [tc["function"]["name"] for m in messages if m.get("role") == "assistant"
                  for tc in m.get("tool_calls") or []]
        results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
        n = len(called)
        if ctx.get("intent") == "stock_check":
            if "check_stock" not in called:
                return _call(n, "check_stock", {"query": ctx.get("product_query") or ctx["question"]})
            r = results[-1]
            if not r.get("ok"):
                return LLMResponse(f"Em chưa tìm thấy sản phẩm phù hợp. {r.get('hint', '')}")
            return LLMResponse(" ".join(stock_line(p) for p in r["data"]["products"]))
        phone, oid = ctx.get("phone"), ctx.get("order_id")
        if not phone:
            return LLMResponse("Anh/chị vui lòng cho em xin số điện thoại đặt hàng để em tra đơn ạ.")
        if oid and "get_order" not in called:
            return _call(n, "get_order", {"order_id": oid, "phone": phone})
        if not oid and "list_orders" not in called:
            return _call(n, "list_orders", {"phone": phone})
        r = results[-1]
        if not r.get("ok"):
            return LLMResponse(f"Em chưa tra được đơn: {r.get('error')}. {r.get('hint', '')}")
        data = r["data"]
        orders = data["orders"] if "orders" in data else [data["order"]]
        return LLMResponse(" ".join(order_line(o) for o in orders))

    def _rag(self, ctx: dict) -> str:
        """Trả lời trích xuất: chọn 2 câu khớp câu hỏi nhất, ưu tiên đoạn xếp hạng cao."""
        from .rag import _content_tokens
        q = set(_content_tokens(ctx["question"]))
        scored = []
        for rank, ch in enumerate(ctx["chunks"]):
            for sent in re.split(r"(?<=[.!?])\s+", ch["text"]):
                st = set(_content_tokens(sent))
                if len(st) < 4:
                    continue
                scored.append((len(q & st) - 0.5 * rank, sent.strip(), ch["doc_id"]))
        scored.sort(key=lambda x: -x[0])
        return " ".join(f"{sent.rstrip('.')} [doc#{doc}]." for _, sent, doc in scored[:2])


def _call(n: int, name: str, args: dict) -> LLMResponse:
    return LLMResponse("", [ToolCall(f"call_{n}", name, args)])


_override: Any = None


def set_llm(llm: Any) -> None:
    """Cho test thay LLM (ví dụ LLM trả JSON sai để thử retry)."""
    global _override
    _override = llm


def get_llm():
    if _override is not None:
        return _override
    s = cfg()
    if s.llm_provider == "openai":
        return OpenAILLM(s.openai_model)
    return MockLLM()
