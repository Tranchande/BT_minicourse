"""Mẫu câu trả lời dựng từ dữ liệu Tool (dùng cho MockLLM và làm fallback)."""
from __future__ import annotations

from .textutil import money

STATUS_VI = {
    "pending": "chờ xác nhận",
    "confirmed": "đã xác nhận, đang chuẩn bị hàng",
    "shipping": "đang giao",
    "delivered": "đã giao",
    "cancelled": "đã huỷ",
    "refunded": "đã hoàn tiền",
    "exchange_pending": "đang đổi sản phẩm",
}


def order_line(o: dict) -> str:
    items = ", ".join(f"{i['name']} x{i['qty']}" for i in o["items"])
    s = f"Đơn {o['id']} ({items}, tổng {money(o['total'])}): {STATUS_VI.get(o['status'], o['status'])}"
    if o.get("delivered_date"):
        s += f", giao ngày {o['delivered_date']}"
    elif o.get("expected_delivery"):
        s += f", dự kiến giao ngày {o['expected_delivery']}"
    if o.get("refund"):
        s += f"; đã ghi nhận hoàn {money(o['refund']['amount'])}"
    return s + "."


def stock_line(p: dict) -> str:
    st = f"còn {p['stock']} sản phẩm" if p["stock"] > 0 else "tạm hết hàng"
    return f"{p['name']} ({p['id']}) giá {money(p['price'])}, {st}."
