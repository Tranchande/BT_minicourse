"""Tính năng 5: Skill đổi trả. Nạp skills/returns/SKILL.md (progressive disclosure: chỉ nạp
khi intent = return_request) và thực thi các bước 1-5 của workflow bằng code tất định.
Quy tắc tiền bạc do code quyết định, không để LLM tự suy diễn."""
from __future__ import annotations

import re
from functools import lru_cache

from .audit import trace
from .config import ROOT
from .render import STATUS_VI
from .textutil import money
from .tools import call_tool, days_since

SKILL_PATH = ROOT / "skills" / "returns" / "SKILL.md"
CHANGED_MIND_FEE = 0.10


@lru_cache(maxsize=1)
def load_skill() -> dict:
    raw = SKILL_PATH.read_text(encoding="utf-8")
    _, front, body = raw.split("---", 2)
    meta = dict(re.findall(r"^(\w+):\s*(.+)$", front, re.M))
    steps = re.findall(r"^\d+\. \*\*(.+?)\*\*", body, re.M)
    return {"meta": meta, "body": body, "steps": steps}


def evaluate_return(order_id: str | None, phone: str | None, reason: str | None,
                    action: str | None) -> dict:
    """Trả về dict: decision in {ask, reject, propose}, message (có [doc#n]), ..."""
    skill = load_skill()
    trace("skill_loaded", name=skill["meta"]["name"], steps=skill["steps"])
    action = action or "refund"
    # Bước 1: xác minh chủ đơn
    if not order_id or not phone:
        missing = " và ".join(x for x, v in [("mã đơn", order_id), ("số điện thoại đặt hàng", phone)] if not v)
        return {"decision": "ask", "message": f"Để xử lý đổi trả, anh/chị cho em xin {missing} ạ."}
    r = call_tool("get_order", {"order_id": order_id, "phone": phone})
    if not r["ok"]:
        return {"decision": "reject", "message": f"Em chưa xác minh được đơn {order_id}: {r['hint']}"}
    o = r["data"]["order"]
    # Bước 2: trạng thái
    st = o["status"]
    if st in ("refunded", "exchange_pending"):
        return {"decision": "reject", "order": o,
                "message": f"Đơn {order_id} đã được xử lý trước đó ({STATUS_VI[st]}) nên không thể yêu cầu thêm."}
    if st in ("pending", "confirmed", "shipping"):
        return {"decision": "reject", "order": o, "citations": [4],
                "message": (f"Đơn {order_id} đang ở trạng thái {STATUS_VI[st]}, chưa giao nên chưa áp dụng đổi trả. "
                            "Khách được huỷ đơn miễn phí khi đơn chưa chuyển sang trạng thái đang giao [doc#4].")}
    if st != "delivered":
        return {"decision": "reject", "order": o, "message": f"Đơn {order_id} đã huỷ, không áp dụng đổi trả."}
    # Bước 3: loại sản phẩm
    if any(not _returnable(i["product_id"]) for i in o["items"]):
        return {"decision": "reject", "order": o, "citations": [1],
                "message": ("Phần mềm, key bản quyền và thẻ dịch vụ không được đổi trả sau khi đã giao key "
                            f"[doc#1]. Vì vậy đơn {order_id} không áp dụng đổi trả.")}
    # Bước 4: thời hạn
    if reason is None:
        return {"decision": "ask", "order": o,
                "message": "Anh/chị cho em biết sản phẩm bị lỗi hay anh/chị đổi ý không muốn dùng nữa ạ?"}
    d = days_since(o["delivered_date"])
    total = o["total"]
    if reason == "defect":
        if d <= 7:
            amount = total if action == "refund" else 0
            msg = ("Trong 7 ngày kể từ ngày nhận hàng, sản phẩm lỗi do nhà sản xuất được hoàn tiền 100% "
                   "hoặc đổi sản phẩm mới cùng loại [doc#1].")
            return _propose(o, action, amount, 0, d, msg, [1])
        if d <= 30:
            msg = ("Từ ngày thứ 8 đến ngày thứ 30 kể từ ngày nhận hàng, sản phẩm lỗi chỉ được đổi sản phẩm "
                   f"mới cùng loại, không hoàn tiền [doc#1]. Đơn {order_id} đã nhận được {d} ngày nên em "
                   "đề xuất đổi sản phẩm mới.")
            return _propose(o, "exchange", 0, 0, d, msg, [1])
        return {"decision": "reject", "order": o, "citations": [1, 3],
                "message": (f"Đơn {order_id} đã nhận được {d} ngày. Sau 30 ngày, sản phẩm lỗi được xử lý theo "
                            "chính sách bảo hành [doc#1]. Tivi, tủ lạnh, máy giặt và điều hoà được bảo hành "
                            "24 tháng [doc#3].")}
    # changed_mind
    if d <= 7:
        fee = round(total * CHANGED_MIND_FEE)
        msg = ("Khách đổi ý được trả hàng trong 7 ngày kể từ ngày nhận hàng nếu sản phẩm còn nguyên hộp, "
               "nguyên seal và đủ phụ kiện [doc#1]. Trả hàng do đổi ý chịu phí 10% giá trị sản phẩm, "
               "phần còn lại được hoàn tiền [doc#1].")
        return _propose(o, "refund", total - fee, fee, d, msg, [1])
    return {"decision": "reject", "order": o, "citations": [1],
            "message": (f"Đơn {order_id} đã nhận được {d} ngày. Khách đổi ý chỉ được trả hàng trong 7 ngày "
                        "kể từ ngày nhận hàng [doc#1], nên em rất tiếc không thể nhận trả đơn này.")}


def _propose(o: dict, action: str, amount: int, fee: int, days: int, msg: str, cites: list[int]) -> dict:
    return {"decision": "propose", "order": o, "action": action, "amount": amount, "fee": fee,
            "days_since_delivery": days, "citations": cites, "message": msg}


def _returnable(pid: str) -> bool:
    from . import store
    return next((p["returnable"] for p in store.load("products") if p["id"] == pid), True)


def post_write_check(order_id: str, phone: str, action: str, amount: int, approval_id: str) -> tuple[bool, str]:
    """Bước kiểm sau khi ghi: đọc lại đơn và so với số đã duyệt."""
    r = call_tool("get_order", {"order_id": order_id, "phone": phone}, caller="skill_check")
    if not r["ok"]:
        return False, r["hint"]
    o = r["data"]["order"]
    if action == "refund":
        ok = bool(o.get("refund")) and o["refund"]["amount"] == amount and o["refund"]["approval_id"] == approval_id
        detail = f"refund={o.get('refund')}"
    else:
        ok = bool(o.get("exchange")) and o["exchange"]["approval_id"] == approval_id
        detail = f"exchange={o.get('exchange')}"
    trace("skill_post_check", ok=ok, detail=detail)
    return ok, detail


def describe_proposal(p: dict) -> str:
    if p["action"] == "refund":
        s = f"hoàn {money(p['amount'])}"
        if p.get("fee"):
            s += f" (đã trừ phí đổi ý {money(p['fee'])})"
        return s
    return "đổi sản phẩm mới cùng loại"
