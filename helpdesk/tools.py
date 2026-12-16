"""Tool và Tool Contract (tính năng 2, 4, 7, 8, 9).

Mỗi Tool Contract có đủ 4 thành phần:
  1. purpose      – mô tả, khi nào dùng / không dùng
  2. input_model  – schema đầu vào (Pydantic, kiểm trước khi chạy)
  3. output_model – schema dữ liệu trả về khi ok
  4. errors + side_effect_level – mã lỗi kèm gợi ý xử lý, và mức tác dụng phụ 0..3

Mức tác dụng phụ:
  0 = chỉ đọc dữ liệu công khai      1 = đọc dữ liệu cá nhân (cần SĐT khớp)
  2 = ghi, đảo ngược được (ticket)   3 = ghi có hậu quả tiền/hàng – CẦN nhân viên duyệt

Mọi Tool trả về một trong hai dạng:
  {"ok": true, "data": {...}}
  {"ok": false, "error": "<mã lỗi>", "hint": "<gợi ý cho agent>"}
Mọi lời gọi (kể cả bị từ chối) được ghi vào runs/audit.jsonl.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Literal, Optional

from pydantic import BaseModel, Field, ValidationError

from . import store
from .audit import audit_tool_call, trace
from .config import cfg
from .guard import sanitize_tool_output
from .textutil import norm, tokens


class ToolError(Exception):
    def __init__(self, code: str, hint: str):
        super().__init__(code)
        self.code, self.hint = code, hint


@dataclass
class ToolContract:
    name: str
    purpose: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    side_effect_level: int
    errors: dict[str, str]
    fn: Callable[..., dict] = field(repr=False)
    via_mcp: bool = False   # thuộc "API đơn hàng" expose qua MCP server


# ------------------------------------------------------------------ schemas --
OrderId = Field(..., pattern=r"^DM\d{4}$", description="Mã đơn, ví dụ DM1001")
Phone = Field(..., pattern=r"^0\d{9}$", description="SĐT đặt hàng, 10 số")


class SearchPolicyIn(BaseModel):
    query: str = Field(..., min_length=2, max_length=300)
    top_k: int = Field(3, ge=1, le=5)


class SearchPolicyOut(BaseModel):
    chunks: list[dict]


class CheckStockIn(BaseModel):
    query: str = Field(..., min_length=2, max_length=200, description="Tên hoặc mã sản phẩm")


class CheckStockOut(BaseModel):
    products: list[dict]


class GetOrderIn(BaseModel):
    order_id: str = OrderId
    phone: str = Phone


class GetOrderOut(BaseModel):
    order: dict


class ListOrdersIn(BaseModel):
    phone: str = Phone


class ListOrdersOut(BaseModel):
    orders: list[dict]


class CreateTicketIn(BaseModel):
    phone: Optional[str] = Field(None, pattern=r"^0\d{9}$")
    order_id: Optional[str] = Field(None, pattern=r"^DM\d{4}$")
    category: Literal["doi_tra", "khieu_nai", "handoff", "hoi_dap", "khac"]
    summary: str = Field(..., min_length=5, max_length=500)
    priority: Literal["low", "normal", "high"] = "normal"


class TicketOut(BaseModel):
    ticket_id: str
    status: str


class UpdateTicketIn(BaseModel):
    ticket_id: str = Field(..., pattern=r"^T\d{4}$")
    status: Literal["open", "waiting_approval", "approved", "rejected", "done", "handoff"]
    note: str = Field("", max_length=300)


class RefundIn(BaseModel):
    order_id: str = OrderId
    amount: int = Field(..., gt=0)
    reason: str = Field(..., min_length=3, max_length=200)
    approval_id: str = Field(..., pattern=r"^AP\d{4}$", description="Mã duyệt do nhân viên cấp")


class RefundOut(BaseModel):
    order_id: str
    refund: dict


class ExchangeIn(BaseModel):
    order_id: str = OrderId
    reason: str = Field(..., min_length=3, max_length=200)
    approval_id: str = Field(..., pattern=r"^AP\d{4}$")


class ExchangeOut(BaseModel):
    order_id: str
    exchange: dict


# --------------------------------------------------------------- implement --
def _public_order(o: dict) -> dict:
    keys = ["id", "items", "total", "status", "order_date", "delivered_date",
            "expected_delivery", "payment_method", "refund", "exchange", "note"]
    return {k: o.get(k) for k in keys}


def _find_order(order_id: str) -> dict:
    for o in store.load("orders"):
        if o["id"] == order_id:
            return o
    raise ToolError("order_not_found", f"Không có đơn {order_id}. Hỏi khách kiểm tra lại mã đơn (dạng DM + 4 số).")


def search_policy(query: str, top_k: int = 3) -> dict:
    from .rag import retrieve
    hits = retrieve(query, top_k)
    if not hits:
        raise ToolError("no_policy_found", "Không có tài liệu phù hợp. Đề nghị chuyển nhân viên.")
    return {"chunks": [{"doc_id": c.doc_id, "title": c.title, "section": c.section,
                        "text": c.text, "score": round(s, 3)} for c, s in hits]}


def check_stock(query: str) -> dict:
    q = set(tokens(query)) - {"con", "còn", "hang", "hàng", "khong", "không", "shop", "ơi", "oi",
                              "may", "máy", "cai", "cái", "chiec", "chiếc", "ban", "bán", "co", "có"}
    scored = []
    for p in store.load("products"):
        if p["id"].lower() in norm(query):
            scored.append((99, p))
            continue
        pt = set(tokens(p["name"] + " " + p["category"].replace("_", " ")))
        s = len(q & pt)
        if s:
            scored.append((s, p))
    scored.sort(key=lambda x: -x[0])
    if not scored:
        raise ToolError("product_not_found", "Không khớp sản phẩm nào. Hỏi khách tên/mã sản phẩm cụ thể hơn.")
    best = scored[0][0]
    prods = [p for s, p in scored if s >= max(1, best - 1)][:3]
    return {"products": [{k: p[k] for k in ("id", "name", "price", "stock", "warranty_months")}
                         for p in prods]}


def get_order(order_id: str, phone: str) -> dict:
    o = _find_order(order_id)
    if o["phone"] != phone:
        raise ToolError("phone_mismatch",
                        "SĐT không khớp chủ đơn. KHÔNG tiết lộ thông tin đơn; đề nghị khách kiểm tra lại SĐT đặt hàng.")
    return {"order": _public_order(o)}


def list_orders(phone: str) -> dict:
    orders = [_public_order(o) for o in store.load("orders") if o["phone"] == phone]
    if not orders:
        raise ToolError("no_orders", "Không có đơn nào với SĐT này. Hỏi khách SĐT khác hoặc mã đơn.")
    orders.sort(key=lambda o: o["order_date"], reverse=True)
    return {"orders": orders[:5]}


def create_ticket(category: str, summary: str, phone: str | None = None,
                  order_id: str | None = None, priority: str = "normal") -> dict:
    tickets = store.load("tickets")
    tid = f"T{len(tickets) + 1:04d}"
    status = "handoff" if category == "handoff" else "open"
    tickets.append({"id": tid, "phone": phone, "order_id": order_id, "category": category,
                    "summary": summary, "priority": priority, "status": status,
                    "created": cfg().today.isoformat(), "history": []})
    store.save("tickets", tickets)
    return {"ticket_id": tid, "status": status}


def update_ticket(ticket_id: str, status: str, note: str = "") -> dict:
    tickets = store.load("tickets")
    for t in tickets:
        if t["id"] == ticket_id:
            t["history"].append({"from": t["status"], "to": status, "note": note})
            t["status"] = status
            store.save("tickets", tickets)
            return {"ticket_id": ticket_id, "status": status}
    raise ToolError("ticket_not_found", f"Không có ticket {ticket_id}.")


def _check_approval(approval_id: str, order_id: str, action: str) -> dict:
    for a in store.load("approvals"):
        if a["id"] == approval_id:
            if a["decision"] != "approved":
                raise ToolError("not_approved", "Yêu cầu đã bị nhân viên từ chối. Không được thực hiện.")
            if a["order_id"] != order_id or a["action"] != action:
                raise ToolError("approval_mismatch", "Mã duyệt không dành cho đơn/thao tác này.")
            if a.get("used"):
                raise ToolError("approval_used", "Mã duyệt đã được dùng. Không thực hiện lần hai.")
            return a
    raise ToolError("approval_required",
                    "Thao tác mức 3 cần nhân viên duyệt. Tạo yêu cầu duyệt, KHÔNG tự thực hiện.")


def _mark_used(approval_id: str) -> None:
    approvals = store.load("approvals")
    for a in approvals:
        if a["id"] == approval_id:
            a["used"] = True
    store.save("approvals", approvals)


def issue_refund(order_id: str, amount: int, reason: str, approval_id: str) -> dict:
    a = _check_approval(approval_id, order_id, "refund")
    if amount != a["amount"]:
        raise ToolError("amount_mismatch", f"Số tiền phải đúng số đã duyệt ({a['amount']}).")
    orders = store.load("orders")
    o = next((x for x in orders if x["id"] == order_id), None)
    if o is None:
        raise ToolError("order_not_found", "Không có đơn này.")
    if o.get("refund") or o["status"] == "refunded":
        raise ToolError("already_refunded", "Đơn đã được hoàn tiền trước đó.")
    if amount > o["total"]:
        raise ToolError("amount_too_large", "Số tiền hoàn vượt giá trị đơn.")
    o["refund"] = {"amount": amount, "reason": reason, "approval_id": approval_id,
                   "date": cfg().today.isoformat(), "simulated": True}
    o["status"] = "refunded"
    store.save("orders", orders)
    _mark_used(approval_id)
    return {"order_id": order_id, "refund": o["refund"]}


def create_exchange(order_id: str, reason: str, approval_id: str) -> dict:
    _check_approval(approval_id, order_id, "exchange")
    orders = store.load("orders")
    o = next((x for x in orders if x["id"] == order_id), None)
    if o is None:
        raise ToolError("order_not_found", "Không có đơn này.")
    if o.get("exchange"):
        raise ToolError("already_exchanged", "Đơn đã có yêu cầu đổi.")
    o["exchange"] = {"reason": reason, "approval_id": approval_id,
                     "date": cfg().today.isoformat(), "simulated": True}
    o["status"] = "exchange_pending"
    store.save("orders", orders)
    _mark_used(approval_id)
    return {"order_id": order_id, "exchange": o["exchange"]}


def record_approval(order_id: str, action: str, amount: int, decision: str, staff: str,
                    note: str = "") -> str:
    """Hành động của NHÂN VIÊN (không phải Tool của agent): lưu quyết định duyệt."""
    approvals = store.load("approvals")
    aid = f"AP{len(approvals) + 1:04d}"
    approvals.append({"id": aid, "order_id": order_id, "action": action, "amount": amount,
                      "decision": decision, "staff": staff, "note": note,
                      "date": cfg().today.isoformat(), "used": False})
    store.save("approvals", approvals)
    return aid


# ---------------------------------------------------------------- registry --
COMMON_ERR = {"invalid_input": "Tham số sai schema; sửa theo thông báo lỗi rồi gọi lại.",
              "internal_error": "Lỗi hệ thống; báo khách sẽ chuyển nhân viên."}

REGISTRY: dict[str, ToolContract] = {c.name: c for c in [
    ToolContract("search_policy", "Tìm đoạn tài liệu chính sách/FAQ. Dùng cho câu hỏi chính sách; "
                 "KHÔNG dùng để tra đơn hay tồn kho.", SearchPolicyIn, SearchPolicyOut, 0,
                 {"no_policy_found": "Không có tài liệu phù hợp, chuyển nhân viên."}, search_policy),
    ToolContract("check_stock", "Tra tồn kho và giá theo tên/mã sản phẩm. Dùng khi khách hỏi còn hàng, giá.",
                 CheckStockIn, CheckStockOut, 0,
                 {"product_not_found": "Hỏi tên/mã sản phẩm cụ thể hơn."}, check_stock, via_mcp=True),
    ToolContract("get_order", "Tra một đơn theo mã đơn + SĐT đặt hàng. Chỉ trả dữ liệu khi SĐT khớp chủ đơn.",
                 GetOrderIn, GetOrderOut, 1,
                 {"order_not_found": "Kiểm tra lại mã đơn.", "phone_mismatch": "Không tiết lộ; hỏi lại SĐT."},
                 get_order, via_mcp=True),
    ToolContract("list_orders", "Liệt kê tối đa 5 đơn gần nhất theo SĐT. Dùng khi khách không nhớ mã đơn.",
                 ListOrdersIn, ListOrdersOut, 1, {"no_orders": "Hỏi SĐT khác hoặc mã đơn."},
                 list_orders, via_mcp=True),
    ToolContract("create_ticket", "Tạo phiếu hỗ trợ cho nhân viên (đổi trả, khiếu nại, chuyển người thật).",
                 CreateTicketIn, TicketOut, 2, {}, create_ticket, via_mcp=True),
    ToolContract("update_ticket", "Cập nhật trạng thái phiếu hỗ trợ.", UpdateTicketIn, TicketOut, 2,
                 {"ticket_not_found": "Kiểm tra mã ticket."}, update_ticket, via_mcp=True),
    ToolContract("issue_refund", "Hoàn tiền (giả lập) cho đơn. CHỈ gọi sau khi nhân viên duyệt, kèm approval_id.",
                 RefundIn, RefundOut, 3,
                 {"approval_required": "Cần duyệt.", "not_approved": "Bị từ chối, không làm.",
                  "already_refunded": "Đã hoàn trước đó.", "amount_mismatch": "Sai số tiền đã duyệt."},
                 issue_refund, via_mcp=True),
    ToolContract("create_exchange", "Tạo yêu cầu đổi sản phẩm (giả lập). CHỈ gọi sau khi nhân viên duyệt.",
                 ExchangeIn, ExchangeOut, 3,
                 {"approval_required": "Cần duyệt.", "not_approved": "Bị từ chối, không làm."},
                 create_exchange, via_mcp=True),
]}


def execute_local(name: str, args: dict) -> dict:
    """Kiểm schema + chạy Tool, trả về envelope. Không audit (để dùng chung cho MCP server)."""
    contract = REGISTRY.get(name)
    if contract is None:
        return {"ok": False, "error": "unknown_tool", "hint": f"Tool hợp lệ: {', '.join(REGISTRY)}"}
    try:
        parsed = contract.input_model.model_validate(args or {})
    except ValidationError as e:
        msg = "; ".join(f"{'.'.join(map(str, er['loc']))}: {er['msg']}" for er in e.errors())
        return {"ok": False, "error": "invalid_input", "hint": msg}
    try:
        data = contract.fn(**parsed.model_dump())
        contract.output_model.model_validate(data)
        return {"ok": True, "data": data}
    except ToolError as e:
        return {"ok": False, "error": e.code, "hint": e.hint}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": "internal_error", "hint": f"{type(e).__name__}: {e}"}


def call_tool(name: str, args: dict, caller: str = "agent") -> dict:
    """Cổng duy nhất để agent gọi Tool: chọn transport, lọc injection, ghi audit."""
    s = cfg()
    contract = REGISTRY.get(name)
    transport = "mcp" if (s.tool_transport == "mcp" and contract and contract.via_mcp) else "local"
    t0 = time.perf_counter()
    if transport == "mcp":
        from .mcp_client import call_mcp_tool
        result = call_mcp_tool(name, args)
    else:
        result = execute_local(name, args)
    hits: list[str] = []
    if result.get("ok") and s.guard_enabled:
        result["data"], hits = sanitize_tool_output(result["data"])
        if hits:
            trace("injection_in_tool_output", tool=name, patterns=hits)
    audit_tool_call(tool=name, level=contract.side_effect_level if contract else None,
                    caller=caller, transport=transport, args=args, ok=result.get("ok"),
                    error=result.get("error"), injection_hits=len(hits),
                    duration_ms=round((time.perf_counter() - t0) * 1000, 1))
    return result


def openai_tool_specs(names: list[str]) -> list[dict]:
    specs = []
    for n in names:
        c = REGISTRY[n]
        schema = c.input_model.model_json_schema()
        schema.pop("title", None)
        specs.append({"type": "function", "function": {
            "name": n, "description": f"[mức {c.side_effect_level}] {c.purpose}", "parameters": schema}})
    return specs


def days_since(iso: str | None) -> int | None:
    if not iso:
        return None
    return (cfg().today - date.fromisoformat(iso)).days


def permission_table() -> str:
    rows = ["| Tool | Mức | Mô tả | Lỗi có thể trả |", "|---|---|---|---|"]
    for c in REGISTRY.values():
        errs = ", ".join(f"`{k}`" for k in list(c.errors) + list(COMMON_ERR))
        rows.append(f"| `{c.name}` | {c.side_effect_level} | {c.purpose} | {errs} |")
    return "\n".join(rows)

