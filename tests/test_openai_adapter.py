"""Kiểm lớp OpenAILLM với client giả (không gọi mạng): đúng tham số gửi đi, parse tool_calls."""
import json
from types import SimpleNamespace as NS

from helpdesk import llm as llm_mod
from helpdesk.llm import OpenAILLM


class FakeCompletions:
    def __init__(self, replies):
        self.replies, self.sent = list(replies), []

    def create(self, **kw):
        self.sent.append(kw)
        return NS(choices=[NS(message=self.replies.pop(0))])


def make(replies):
    o = OpenAILLM.__new__(OpenAILLM)
    o.model, o.client = "fake-model", NS(chat=NS(completions=FakeCompletions(replies)))
    return o


def test_openai_classify_and_tool_loop(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    fake = make([
        NS(content=json.dumps({"intent": "order_status", "order_id": "dm1002", "phone": "0901 000 001",
                               "confidence": 0.9}), tool_calls=None),
        NS(content=None, tool_calls=[NS(id="c1", function=NS(
            name="get_order", arguments='{"order_id": "DM1002", "phone": "0901000001"}'))]),
        NS(content="Đơn DM1002 đang giao, dự kiến 2026-12-17.", tool_calls=None),
    ])
    llm_mod.set_llm(fake)
    from helpdesk.graph import build_graph, run_turn
    r = run_turn(build_graph(), "t", "Đơn dm1002 giao chưa? sđt 0901 000 001")
    sent = fake.client.chat.completions.sent
    assert sent[0]["response_format"] == {"type": "json_object"}
    assert sent[1]["tools"][0]["function"]["name"] == "get_order"
    tool_msg = sent[2]["messages"][-1]
    assert tool_msg["role"] == "tool" and json.loads(tool_msg["content"])["ok"] is True
    assert r["reply"] == "Đơn DM1002 đang giao, dự kiến 2026-12-17."
