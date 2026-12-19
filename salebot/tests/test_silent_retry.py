"""Review 24/11 (GAM, khách hỏi giá SM1551): bot gửi ảnh rồi im → bắt AI viết câu trả lời 1 lần."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from app.agent import runner
from app.agent.tools import ToolContext

THAI = "ราคา 649 บาทค่ะ"


def _text(t):
    return NS(type="text", text=t)


def _run(monkeypatch, replies, handoff=False, must_reply=True):
    calls = []

    class Msgs:
        async def create(self, **k):
            calls.append({**k, "messages": list(k["messages"])})
            r = replies[len(calls) - 1]
            if isinstance(r, Exception):
                raise r
            stop, content = r
            return NS(stop_reason=stop, content=content,
                      usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                               cache_creation_input_tokens=0))

    async def tool(ctx, name, inp):
        ctx.handed_off = ctx.handed_off or handoff
        return {"sent": True}
    monkeypatch.setattr(runner, "_client", NS(messages=Msgs()))
    monkeypatch.setattr(runner, "run_tool", tool)
    ctx = ToolContext(page_id="P", conv_id="C", customer_type="moi", catalog=None, pos=None, must_reply=must_reply)
    return asyncio.run(runner.run_agent("sys", [_text("hi")], ctx)), calls


TOOL = ("tool_use", [_text(THAI), NS(type="tool_use", id="t1", name="send_images", input={})])


@pytest.mark.parametrize("final", [[], [_text("")], [_text("[NO_REPLY]")]])
def test_asks_again_after_images_without_text(monkeypatch, final):
    r, calls = _run(monkeypatch, [TOOL, ("end_turn", final), ("end_turn", [_text(THAI)])])
    assert r.messages == [THAI] and not r.no_reply
    assert len(calls) == 3 and calls[2]["tool_choice"] == {"type": "none"}
    assert calls[2]["messages"][-1]["content"] == runner.NUDGE
    for m in calls[2]["messages"]:   # không có tin / khối chữ rỗng (API từ chối)
        assert m["content"] and all(getattr(b, "text", "x") for b in m["content"])
    assert r.usage["input"] == 30


@pytest.mark.parametrize("second", [("end_turn", [_text("[NO_REPLY]")]), ("end_turn", []), RuntimeError("mạng")])
def test_still_silent_stays_no_reply(monkeypatch, second):
    r, calls = _run(monkeypatch, [("end_turn", []), second])
    assert r.no_reply and r.messages == [] and len(calls) == 2


def test_no_retry_when_reply_not_needed(monkeypatch):
    r, calls = _run(monkeypatch, [("end_turn", [_text("[NO_REPLY]")])], must_reply=False)
    assert r.no_reply and len(calls) == 1


def test_no_retry_after_handoff(monkeypatch):
    r, calls = _run(monkeypatch, [TOOL, ("end_turn", [])], handoff=True)
    assert r.no_reply and len(calls) == 2


def test_english_after_retry_not_sent(monkeypatch):
    r, calls = _run(monkeypatch, [("end_turn", []), ("end_turn", [_text("Already answered above.")])])
    assert r.no_reply and r.error == "no_thai_reply" and len(calls) == 2
