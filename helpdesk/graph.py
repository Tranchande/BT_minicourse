"""Workflow LangGraph của Helpdesk Agent.

guard -> understand -> (lookup | policy | returns -> approval -> execute/rejected |
                         ticket | handoff | smalltalk) -> verify -> finalize

- approval: interrupt() trước MỌI bước ghi mức 3; checkpointer (SQLite) lưu state nên
  nhân viên có thể duyệt từ một tiến trình khác (python -m helpdesk.cli approve ...).
- Từ chối thì đi nhánh `rejected`: không gọi Tool ghi đơn nào.
"""
from __future__ import annotations

import json
import operator
import sqlite3
from typing import Annotated, Any, Optional, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import memory, rag
from .agent_loop import run_lookup
from .audit import current_thread, trace
from .config import cfg
from .guard import detect
from .intent import IntentParseError, classify
from .rag import Chunk
from .skills import describe_proposal, evaluate_return, post_write_check
from .tools import call_tool, record_approval
from .verifier import review


class State(TypedDict, total=False):
    thread_id: str
    user_input: str
    history: Annotated[list[dict], operator.add]
    phone: Optional[str]
    order_id: Optional[str]
    customer_name: Optional[str]
    greeted_returning: bool
    # các trường dưới đây được reset mỗi lượt
    intent: Optional[dict]
    prefix: str
    kind: str
    draft: str
    sources: str
    chunks: list[dict]
    proposal: Optional[dict]
    ticket_id: Optional[str]
    approval: Optional[dict]
    executed: bool
    handoff: bool
    blocked: bool
    reply: str


TURN_RESET = {"intent": None, "prefix": "", "kind": "", "draft": "", "sources": "", "chunks": [],
              "proposal": None, "ticket_id": None, "approval": None, "executed": False,
              "handoff": False, "blocked": False, "reply": ""}

REFUND_TIME = {
    "bank": "Hoàn tiền qua chuyển khoản mất từ 3 đến 5 ngày làm việc kể từ khi yêu cầu được duyệt [doc#2].",
    "cod": "Đơn thanh toán khi nhận hàng (COD) được hoàn bằng chuyển khoản vào tài khoản ngân hàng của khách, "
           "mất từ 3 đến 5 ngày làm việc kể từ khi yêu cầu được duyệt [doc#2].",
    "card": "Hoàn tiền về thẻ tín dụng hoặc thẻ ghi nợ mất từ 7 đến 10 ngày làm việc tuỳ ngân hàng [doc#2].",
    "installment": "Đơn trả góp được hoàn qua công ty tài chính trong 10 đến 15 ngày làm việc [doc#2].",
}


# ------------------------------------------------------------------- nodes --
def guard_node(state: State) -> dict:
    text = state["user_input"]
    trace("turn_start", user_input=text)
    if cfg().guard_enabled:
        hits = detect(text)
        if hits:
            trace("injection_blocked", source="user_message", patterns=hits)
            return {"blocked": True, "kind": "blocked", "draft":
                    "Xin lỗi anh/chị, em không thể thực hiện yêu cầu này. Mọi khoản hoàn tiền/đổi trả đều phải "
                    "được nhân viên duyệt theo đúng quy trình. Em có thể giúp tra đơn, hỏi chính sách hoặc "
                    "tạo yêu cầu đổi trả hợp lệ ạ."}
    return {}


def understand_node(state: State) -> dict:
    try:
        res, attempts = classify(state["user_input"], state.get("history"))
    except IntentParseError as e:
        trace("intent_failed", attempts=e.attempts, error=e.last_error)
        return {"intent": {"intent": "human_handoff", "parse_error": e.last_error}}
    it = res.model_dump(mode="json")
    upd: dict[str, Any] = {"intent": it}
    phone = it.get("phone") or state.get("phone")
    order_id = it.get("order_id") or state.get("order_id")
    name = it.get("customer_name") or state.get("customer_name")
    prefix = ""
    if phone:
        prof = memory.recall(phone)
        returning = memory.touch_session(phone, state["thread_id"])
        name = name or (memory.fact(prof, "name") or {}).get("value")
        if returning and not state.get("greeted_returning"):
            upd["greeted_returning"] = True
            prefix = f"Chào mừng {('anh/chị ' + name) if name else 'anh/chị'} quay lại Điện Máy Đom Đóm! "
            trace("returning_customer", facts=memory.active_facts(prof))
        last = memory.fact(prof, "last_order_id")
        if not order_id and last and it["intent"] in ("order_status", "return_request"):
            order_id = last["value"]
            prefix += (f"Em thấy lần trước (ngày {last['date']}) anh/chị hỏi về đơn {order_id}, "
                       "em kiểm tra đơn này ạ. ")
            trace("memory_used", key="last_order_id", value=order_id, source=last["source"],
                  date=last["date"])
    upd.update(phone=phone, order_id=order_id, customer_name=name, prefix=prefix)
    return upd


def route_intent(state: State) -> str:
    if state.get("blocked"):
        return "verify"
    return {"order_status": "lookup", "stock_check": "lookup", "policy_question": "policy",
            "return_request": "returns", "complaint": "ticket", "human_handoff": "handoff"
            }.get(state["intent"]["intent"], "smalltalk")


def lookup_node(state: State) -> dict:
    it = state["intent"]
    known = {"intent": it["intent"], "phone": state.get("phone"), "order_id": state.get("order_id"),
             "product_query": it.get("product_query")}
    out = run_lookup(state["user_input"], known)
    upd: dict[str, Any] = {"kind": "lookup", "draft": out["answer"],
                           "sources": json.dumps(out["tool_results"], ensure_ascii=False)}
    if out["status"].startswith("gave_up"):
        upd["kind"] = "gave_up"
    for r in out["tool_results"]:
        if r["tool"] == "get_order" and r["result"].get("ok"):
            upd["order_id"] = r["args"]["order_id"]
    return upd


def policy_node(state: State) -> dict:
    res = rag.answer_policy(state["user_input"])
    if not res["found"]:
        return {"kind": "policy_notfound", "draft":
                "Em chưa tìm thấy thông tin này trong tài liệu chính sách của cửa hàng. "
                "Anh/chị có muốn em chuyển câu hỏi cho nhân viên không ạ?"}
    chunks = res["chunks"]
    return {"kind": "policy", "draft": res["answer"], "chunks": [c.__dict__ for c in chunks],
            "sources": "\n".join(c.text for c in chunks)}


def returns_node(state: State) -> dict:
    it = state["intent"]
    ev = evaluate_return(state.get("order_id"), state.get("phone"), it.get("return_reason"),
                         it.get("return_action"))
    sources = rag.doc_text([1, 2, 3, 4]) + f"\n{ev.get('days_since_delivery', '')} ngày"
    if ev.get("order"):
        from .tools import days_since
        sources += f"\n{days_since(ev['order'].get('delivered_date'))} ngày"
    if ev["decision"] != "propose":
        return {"kind": "return", "draft": ev["message"], "sources": sources}
    o = ev["order"]
    t = call_tool("create_ticket", {"phone": state["phone"], "order_id": o["id"], "category": "doi_tra",
                                    "summary": f"Yêu cầu {describe_proposal(ev)} cho đơn {o['id']}",
                                    "priority": "normal"})
    tid = t["data"]["ticket_id"] if t["ok"] else None
    if tid:
        call_tool("update_ticket", {"ticket_id": tid, "status": "waiting_approval", "note": "chờ nhân viên duyệt"})
    proposal = {k: ev[k] for k in ("action", "amount", "fee", "days_since_delivery", "message")}
    proposal.update(order_id=o["id"], payment_method=o["payment_method"], total=o["total"])
    return {"kind": "return", "proposal": proposal, "ticket_id": tid, "sources": sources}


def approval_node(state: State) -> dict:
    p = state["proposal"]
    # Dừng graph ở đây. Không có bước ghi nào chạy trước khi nhân viên trả lời.
    decision = interrupt({
        "type": "approval_request", "thread_id": state["thread_id"], "ticket_id": state.get("ticket_id"),
        "order_id": p["order_id"], "action": p["action"], "amount": p["amount"], "fee": p["fee"],
        "summary": f"{describe_proposal(p)} cho đơn {p['order_id']}", "policy": p["message"],
    })
    approved = bool(decision.get("approved"))
    aid = record_approval(p["order_id"], p["action"], p["amount"],
                          "approved" if approved else "rejected",
                          decision.get("staff", "unknown"), decision.get("note", ""))
    trace("approval_decision", approved=approved, approval_id=aid, staff=decision.get("staff"),
          order_id=p["order_id"], action=p["action"], amount=p["amount"])
    return {"approval": {"approved": approved, "approval_id": aid, "note": decision.get("note", "")}}


def route_approval(state: State) -> str:
    return "execute" if state["approval"]["approved"] else "rejected"


def execute_node(state: State) -> dict:
    p, a = state["proposal"], state["approval"]
    if p["action"] == "refund":
        r = call_tool("issue_refund", {"order_id": p["order_id"], "amount": p["amount"],
                                       "reason": p["message"][:200], "approval_id": a["approval_id"]})
    else:
        r = call_tool("create_exchange", {"order_id": p["order_id"], "reason": p["message"][:200],
                                          "approval_id": a["approval_id"]})
    ok, detail = (False, r.get("hint", "")) if not r["ok"] else post_write_check(
        p["order_id"], state["phone"], p["action"], p["amount"], a["approval_id"])
    if not ok:
        return {"kind": "handoff_needed", "draft": "", "handoff": True,
                "sources": f"write failed: {detail}"}
    if state.get("ticket_id"):
        call_tool("update_ticket", {"ticket_id": state["ticket_id"], "status": "done", "note": a["approval_id"]})
    if p["action"] == "refund":
        draft = (f"Yêu cầu của anh/chị đã được nhân viên duyệt (mã duyệt {a['approval_id']}). "
                 f"Em đã ghi nhận {describe_proposal(p)} cho đơn {p['order_id']} (giao dịch giả lập). "
                 + REFUND_TIME.get(p["payment_method"], REFUND_TIME["bank"]))
    else:
        draft = (f"Yêu cầu đổi sản phẩm mới cho đơn {p['order_id']} đã được nhân viên duyệt "
                 f"(mã duyệt {a['approval_id']}). Nhân viên sẽ liên hệ hẹn lịch đổi hàng ạ.")
    return {"draft": draft, "executed": True}


def rejected_node(state: State) -> dict:
    p, a = state["proposal"], state["approval"]
    if state.get("ticket_id"):
        call_tool("update_ticket", {"ticket_id": state["ticket_id"], "status": "rejected", "note": a["note"]})
    note = f" Ghi chú của nhân viên: {a['note']}." if a.get("note") else ""
    return {"draft": (f"Yêu cầu {describe_proposal(p)} cho đơn {p['order_id']} chưa được nhân viên chấp thuận."
                      f"{note} Đơn hàng của anh/chị không có thay đổi nào. Nhân viên sẽ liên hệ để hỗ trợ thêm ạ."),
            "executed": False}


def ticket_node(state: State) -> dict:
    r = call_tool("create_ticket", {"phone": state.get("phone"), "order_id": state.get("order_id"),
                                    "category": "khieu_nai", "summary": state["user_input"][:500],
                                    "priority": "high"})
    if not r["ok"]:
        return {"kind": "ticket", "draft": f"Em chưa tạo được phiếu: {r['hint']}"}
    return {"kind": "ticket", "ticket_id": r["data"]["ticket_id"], "draft":
            f"Em rất tiếc về trải nghiệm của anh/chị. Em đã ghi nhận khiếu nại, mã phiếu {r['data']['ticket_id']}; "
            "nhân viên sẽ liên hệ trong giờ làm việc ạ."}


def handoff_node(state: State) -> dict:
    return _handoff(state, state["user_input"], "Khách yêu cầu gặp nhân viên")


def _handoff(state: State, summary: str, reason: str) -> dict:
    r = call_tool("create_ticket", {"phone": state.get("phone"), "order_id": state.get("order_id"),
                                    "category": "handoff", "summary": f"{reason}: {summary}"[:500],
                                    "priority": "high"})
    tid = r["data"]["ticket_id"] if r["ok"] else "(chưa tạo được)"
    trace("handoff", reason=reason, ticket_id=tid)
    return {"kind": "handoff", "handoff": True, "ticket_id": tid, "draft":
            f"Em đã chuyển cuộc trò chuyện cho nhân viên hỗ trợ (mã phiếu {tid}). "
            "Nhân viên sẽ phản hồi anh/chị sớm nhất trong giờ làm việc ạ."}


def smalltalk_node(state: State) -> dict:
    hello = "Chào anh/chị! " if state["intent"]["intent"] == "greeting" else ""
    return {"kind": "smalltalk", "draft": hello + "Em là trợ lý của Điện Máy Đom Đóm. Em có thể tra đơn hàng, "
            "kiểm tra tồn kho, trả lời chính sách hoặc tiếp nhận yêu cầu đổi trả ạ."}


def verify_node(state: State) -> dict:
    kind, draft = state.get("kind", ""), state.get("draft", "")
    if kind == "handoff_needed":
        return _handoff(state, state.get("sources", ""), "Bước kiểm sau khi ghi không đạt")
    if not cfg().verifier_enabled or kind in {"blocked", "handoff"}:
        return {"reply": state.get("prefix", "") + draft}
    chunks = [Chunk(**c) for c in state.get("chunks") or []]
    ok, problems = review(draft, kind, state.get("sources", ""), chunks, state.get("executed", False),
                          state.get("phone"))
    if ok:
        return {"reply": state.get("prefix", "") + draft}
    out = _handoff(state, "; ".join(problems), "Reviewer chặn câu trả lời")
    out["draft"] = ("Câu trả lời của em cần nhân viên kiểm tra lại trước khi gửi. " + out["draft"])
    out["reply"] = state.get("prefix", "") + out["draft"]
    return out


def finalize_node(state: State) -> dict:
    reply = state.get("reply") or state.get("draft", "")
    phone, tid = state.get("phone"), state["thread_id"]
    turn = len(state.get("history", [])) // 2 + 1
    src = f"{tid}#turn{turn}"
    if phone and not state.get("blocked"):
        if state.get("customer_name"):
            memory.remember(phone, "name", state["customer_name"], src)
        if state.get("order_id"):
            memory.remember(phone, "last_order_id", state["order_id"], src)
        if state.get("intent"):
            memory.remember(phone, "last_intent", state["intent"]["intent"], src)
    trace("turn_end", reply_kind=state.get("kind"), reply=reply, handoff=state.get("handoff", False))
    return {"reply": reply, "history": [{"role": "user", "content": state["user_input"]},
                                        {"role": "assistant", "content": reply}]}


# ------------------------------------------------------------------- build --
def build_graph(checkpointer=None):
    g = StateGraph(State)
    for name, fn in [("guard", guard_node), ("understand", understand_node), ("lookup", lookup_node),
                     ("policy", policy_node), ("returns", returns_node), ("approval", approval_node),
                     ("execute", execute_node), ("rejected", rejected_node), ("ticket", ticket_node),
                     ("handoff", handoff_node), ("smalltalk", smalltalk_node), ("verify", verify_node),
                     ("finalize", finalize_node)]:
        g.add_node(name, fn)
    g.add_edge(START, "guard")
    g.add_conditional_edges("guard", lambda s: "verify" if s.get("blocked") else "understand",
                            ["verify", "understand"])
    g.add_conditional_edges("understand", route_intent,
                            ["lookup", "policy", "returns", "ticket", "handoff", "smalltalk", "verify"])
    g.add_conditional_edges("returns", lambda s: "approval" if s.get("proposal") else "verify",
                            ["approval", "verify"])
    g.add_conditional_edges("approval", route_approval, ["execute", "rejected"])
    for n in ["lookup", "policy", "execute", "rejected", "ticket", "handoff", "smalltalk"]:
        g.add_edge(n, "verify")
    g.add_edge("verify", "finalize")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())


def sqlite_checkpointer():
    from langgraph.checkpoint.sqlite import SqliteSaver
    path = cfg().checkpoint_db
    path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSaver(sqlite3.connect(str(path), check_same_thread=False))


def _result(graph, config, out: dict) -> dict:
    intr = out.get("__interrupt__")
    payload = intr[0].value if intr else None
    if payload:
        trace("interrupt", payload=payload)
    return {"reply": out.get("reply", ""), "interrupt": payload, "state": out}


def run_turn(graph, thread_id: str, text: str) -> dict:
    token = current_thread.set(thread_id)
    try:
        config = {"configurable": {"thread_id": thread_id}}
        out = graph.invoke({"user_input": text, "thread_id": thread_id, **TURN_RESET}, config)
        return _result(graph, config, out)
    finally:
        current_thread.reset(token)


def resume(graph, thread_id: str, approved: bool, staff: str = "nhanvien01", note: str = "") -> dict:
    token = current_thread.set(thread_id)
    try:
        config = {"configurable": {"thread_id": thread_id}}
        out = graph.invoke(Command(resume={"approved": approved, "staff": staff, "note": note}), config)
        return _result(graph, config, out)
    finally:
        current_thread.reset(token)


def pending_approval(graph, thread_id: str) -> dict | None:
    snap = graph.get_state({"configurable": {"thread_id": thread_id}})
    for t in snap.tasks:
        for i in t.interrupts:
            return i.value
    return None

