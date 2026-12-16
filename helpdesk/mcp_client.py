"""Client MCP: agent gọi Tool đơn hàng qua MCP Server (stdio) thay vì import trực tiếp.

Đơn giản hoá: mỗi lời gọi mở một phiên stdio mới (chậm hơn nhưng dễ hiểu, không cần
quản lý event loop nền). Biến môi trường (thư mục dữ liệu...) được truyền cho server.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from .config import ROOT


def _params() -> StdioServerParameters:
    return StdioServerParameters(command=sys.executable, args=["-m", "helpdesk.mcp_server"],
                                 env=dict(os.environ), cwd=str(ROOT))


async def _call(name: str, args: dict) -> dict:
    async with stdio_client(_params()) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            res = await session.call_tool(name, args)
            text = "".join(getattr(c, "text", "") for c in res.content)
            if res.isError:
                return {"ok": False, "error": "mcp_error", "hint": text[:300]}
            return json.loads(text)


async def _list() -> list[str]:
    async with stdio_client(_params()) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return [t.name for t in (await session.list_tools()).tools]


def call_mcp_tool(name: str, args: dict) -> dict:
    try:
        return asyncio.run(_call(name, args))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": "mcp_unavailable", "hint": f"{type(e).__name__}: {e}"}


def list_mcp_tools() -> list[str]:
    return asyncio.run(_list())
