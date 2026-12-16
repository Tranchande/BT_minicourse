"""Tính năng 9: expose API đơn hàng qua MCP Server (stdio).

Chạy thử:  python -m helpdesk.mcp_server
Agent dùng khi TOOL_TRANSPORT=mcp: helpdesk/mcp_client.py khởi động server này qua stdio
và gọi Tool theo tên, thay vì import hàm trực tiếp.
"""
from __future__ import annotations

import json

from mcp.server.fastmcp import FastMCP

from .tools import REGISTRY, execute_local

mcp = FastMCP("dom-dom-orders", log_level="WARNING")


def _run(name: str, **args) -> str:
    args = {k: v for k, v in args.items() if v is not None}
    return json.dumps(execute_local(name, args), ensure_ascii=False)


@mcp.tool(description=REGISTRY["get_order"].purpose)
def get_order(order_id: str, phone: str) -> str:
    return _run("get_order", order_id=order_id, phone=phone)


@mcp.tool(description=REGISTRY["list_orders"].purpose)
def list_orders(phone: str) -> str:
    return _run("list_orders", phone=phone)


@mcp.tool(description=REGISTRY["check_stock"].purpose)
def check_stock(query: str) -> str:
    return _run("check_stock", query=query)


@mcp.tool(description=REGISTRY["create_ticket"].purpose)
def create_ticket(category: str, summary: str, phone: str | None = None,
                  order_id: str | None = None, priority: str = "normal") -> str:
    return _run("create_ticket", category=category, summary=summary, phone=phone,
                order_id=order_id, priority=priority)


@mcp.tool(description=REGISTRY["update_ticket"].purpose)
def update_ticket(ticket_id: str, status: str, note: str = "") -> str:
    return _run("update_ticket", ticket_id=ticket_id, status=status, note=note)


@mcp.tool(description=REGISTRY["issue_refund"].purpose)
def issue_refund(order_id: str, amount: int, reason: str, approval_id: str) -> str:
    return _run("issue_refund", order_id=order_id, amount=amount, reason=reason,
                approval_id=approval_id)


@mcp.tool(description=REGISTRY["create_exchange"].purpose)
def create_exchange(order_id: str, reason: str, approval_id: str) -> str:
    return _run("create_exchange", order_id=order_id, reason=reason, approval_id=approval_id)


if __name__ == "__main__":
    mcp.run()
