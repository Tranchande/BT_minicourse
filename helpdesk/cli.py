"""Giao diện dòng lệnh.

  python -m helpdesk.cli chat [--thread ID] [--no-inline-approval]
  python -m helpdesk.cli ask "tin nhắn" --thread ID
  python -m helpdesk.cli pending
  python -m helpdesk.cli approve --thread ID [--reject] [--staff TÊN] [--note "..."]
  python -m helpdesk.cli tools          # bảng phân quyền Tool
  python -m helpdesk.cli mcp-tools      # liệt kê Tool lấy qua MCP server
"""
from __future__ import annotations

import argparse
import sys
import uuid

from .config import cfg
from .graph import build_graph, pending_approval, resume, run_turn, sqlite_checkpointer


def _graph():
    return build_graph(sqlite_checkpointer())


def _print_result(r: dict, thread: str) -> None:
    if r["reply"]:
        print(f"\nAgent: {r['reply']}\n")
    if r["interrupt"]:
        p = r["interrupt"]
        print("⏸  ĐANG CHỜ NHÂN VIÊN DUYỆT")
        print(f"   Đơn {p['order_id']} | {p['summary']} | ticket {p['ticket_id']}")
        print(f"   Căn cứ: {p['policy']}")
        print(f"   (Duyệt từ terminal khác: python -m helpdesk.cli approve --thread {thread})\n")


def _ask_staff(graph, thread: str, r: dict) -> dict:
    while r["interrupt"]:
        ans = input("[NHÂN VIÊN] Duyệt yêu cầu này? (y/n): ").strip().lower()
        note = "" if ans == "y" else input("[NHÂN VIÊN] Lý do từ chối: ").strip()
        r = resume(graph, thread, ans == "y", staff="nhanvien_cli", note=note)
        _print_result(r, thread)
    return r


def cmd_chat(args) -> None:
    graph = _graph()
    thread = args.thread or f"cli-{uuid.uuid4().hex[:8]}"
    s = cfg()
    print(f"Điện Máy Đom Đóm – trợ lý CSKH (thread={thread}, llm={s.llm_provider}, tools={s.tool_transport})")
    print("Gõ 'exit' để thoát.\n")
    if (p := pending_approval(graph, thread)):
        print(f"Thread này đang chờ duyệt: {p['summary']}")
    while True:
        try:
            text = input("Khách: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in {"exit", "quit"}:
            break
        if not text:
            continue
        if pending_approval(graph, thread):
            print("Agent: Yêu cầu trước đang chờ nhân viên duyệt, anh/chị vui lòng đợi ạ.\n")
            continue
        r = run_turn(graph, thread, text)
        _print_result(r, thread)
        if r["interrupt"] and args.inline_approval:
            _ask_staff(graph, thread, r)


def cmd_ask(args) -> None:
    graph = _graph()
    r = run_turn(graph, args.thread, args.message)
    _print_result(r, args.thread)


def cmd_pending(args) -> None:
    graph = _graph()
    threads = {c.config["configurable"]["thread_id"] for c in graph.checkpointer.list(None)}
    found = False
    for t in sorted(threads):
        p = pending_approval(graph, t)
        if p:
            found = True
            print(f"- thread={t} | đơn {p['order_id']} | {p['summary']} | ticket {p['ticket_id']}")
    if not found:
        print("Không có yêu cầu nào đang chờ duyệt.")


def cmd_approve(args) -> None:
    graph = _graph()
    p = pending_approval(graph, args.thread)
    if not p:
        sys.exit(f"Thread {args.thread} không có yêu cầu chờ duyệt.")
    print(f"Yêu cầu: {p['summary']}")
    r = resume(graph, args.thread, not args.reject, staff=args.staff, note=args.note)
    _print_result(r, args.thread)


def cmd_tools(args) -> None:
    from .tools import permission_table
    print(permission_table())


def cmd_mcp_tools(args) -> None:
    from .mcp_client import list_mcp_tools
    print("Tool do MCP server cung cấp:", ", ".join(list_mcp_tools()))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="helpdesk")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chat")
    c.add_argument("--thread")
    c.add_argument("--no-inline-approval", dest="inline_approval", action="store_false")
    c.set_defaults(fn=cmd_chat)
    a = sub.add_parser("ask")
    a.add_argument("message")
    a.add_argument("--thread", required=True)
    a.set_defaults(fn=cmd_ask)
    sub.add_parser("pending").set_defaults(fn=cmd_pending)
    p = sub.add_parser("approve")
    p.add_argument("--thread", required=True)
    p.add_argument("--reject", action="store_true")
    p.add_argument("--staff", default="nhanvien01")
    p.add_argument("--note", default="")
    p.set_defaults(fn=cmd_approve)
    sub.add_parser("tools").set_defaults(fn=cmd_tools)
    sub.add_parser("mcp-tools").set_defaults(fn=cmd_mcp_tools)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
