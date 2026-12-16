"""Schema Pydantic cho output của LLM (tính năng 1)."""
from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from .textutil import normalize_phone


class Intent(str, Enum):
    order_status = "order_status"        # hỏi tình trạng đơn
    stock_check = "stock_check"          # hỏi còn hàng / giá
    policy_question = "policy_question"  # hỏi chính sách, FAQ
    return_request = "return_request"    # muốn hoàn tiền / đổi trả một đơn cụ thể
    complaint = "complaint"              # khiếu nại
    human_handoff = "human_handoff"      # muốn gặp nhân viên
    greeting = "greeting"
    other = "other"


class IntentResult(BaseModel):
    intent: Intent
    order_id: Optional[str] = Field(None, pattern=r"^DM\d{4}$", description="Mã đơn dạng DM1234")
    phone: Optional[str] = Field(None, pattern=r"^0\d{9}$", description="SĐT 10 số bắt đầu bằng 0")
    customer_name: Optional[str] = Field(None, max_length=60)
    product_query: Optional[str] = Field(None, max_length=120)
    return_reason: Optional[Literal["defect", "changed_mind"]] = None
    return_action: Optional[Literal["refund", "exchange"]] = None
    confidence: float = Field(..., ge=0.0, le=1.0)

    @field_validator("order_id", mode="before")
    @classmethod
    def _order(cls, v):
        if isinstance(v, str):
            v = v.strip().upper().replace(" ", "").replace("-", "")
            return v or None
        return v

    @field_validator("phone", mode="before")
    @classmethod
    def _phone(cls, v):
        if isinstance(v, str):
            return normalize_phone(v) or None
        return v


INTENT_JSON_SCHEMA = IntentResult.model_json_schema()
