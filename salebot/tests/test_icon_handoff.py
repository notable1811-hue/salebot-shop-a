"""Khách chỉ thả icon / like / sticker → gắn "Cần sale" để sale xử lý (chủ shop yêu cầu 2/12; bỏ phần cảm xúc 2/12)."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from app import worker
from app.store import db

LIKE = {"type": "sticker", "id": "369239263222822", "url": "https://fb/like.png"}
STICKER = {"type": "sticker", "id": "2142281693077479", "url": "https://fb/s.webp"}


def msg(i, frm, text="", atts=None, at="2026-12-02T03:00:00"):
    return {"id": str(i), "from": {"id": frm}, "message": f"<div>{text}</div>", "attachments": atts or [],
            "inserted_at": at}


@pytest.mark.parametrize("m, want", [
    (msg(1, "c", atts=[LIKE]), "like 👍"),
    (msg(1, "c", atts=[STICKER]), "sticker"),
    (msg(1, "c", "👍"), "👍"),
    (msg(1, "c", "❤️❤️"), "❤️❤️"),
    (msg(1, "c", "🥰 🙏"), "🥰 🙏"),
])
def test_icon_messages(m, want):
    assert worker.icon_only_message(m) == want


@pytest.mark.parametrize("m", [
    msg(1, "c", "สวยค่ะ 😍"), msg(1, "c", "2 ตัว 👍"), msg(1, "c", "?"), msg(1, "c", "."),
    msg(1, "c", "", [{"type": "photo", "url": "https://fb/x.jpg"}]), msg(1, "c", "👍", [{"type": "photo", "url": "u"}]),
    msg(1, "c", "L"),
])
def test_not_icon(m):
    assert worker.icon_only_message(m) is None


def test_batch_only_icons():
    msgs = [msg(1, "c", "ราคา", at="2026-12-02T02:00:00"), msg(2, "P", "599 บาท", at="2026-12-02T02:01:00"),
            msg(3, "c", atts=[LIKE], at="2026-12-02T02:05:00")]
    assert worker.icon_only_batch(msgs, "P") == ["like 👍"]
    msgs.append(msg(4, "c", "สีดำ", at="2026-12-02T02:06:00"))
    assert worker.icon_only_batch(msgs, "P") == []      # có chữ kèm theo → bot trả lời bình thường
    assert worker.icon_only_batch(msgs[:2], "P") == []  # không có tin khách mới


def _process(monkeypatch, messages_list, tags=None):
    out = {"handoff": [], "agent": 0}

    async def messages(page, conv):
        return {"messages": messages_list}

    async def tag_ids(page):
        return {"Cần sale": 2, "SALE 1": 1}

    async def run_agent(*a, **k):
        out["agent"] += 1
        return NS(messages=[], no_reply=True, cost_usd=0, tool_calls=[], error=None)

    async def handoff(page, conv, reason, **k):
        out["handoff"].append(reason)
    monkeypatch.setattr(worker.sheet_store, "get", lambda: NS(
        page_active=lambda p: (True, "live"), page=lambda p: {"xung_ho_mac_dinh": "nu"}, rows=lambda t: [],
        policies=lambda: [], discount_rule=lambda t: {}))
    monkeypatch.setattr(worker.pages, "messages", messages)
    monkeypatch.setattr(worker.pages, "tag_ids", tag_ids)
    monkeypatch.setattr(worker.runner, "run_agent", run_agent)
    monkeypatch.setattr(worker, "_live_handoff", handoff)
    monkeypatch.setattr(worker, "_handled_upto", {})
    monkeypatch.setattr(worker.config, "ICON_WAIT_SECONDS", 0)
    monkeypatch.setattr(db, "execute", lambda *a, **k: None)
    monkeypatch.setattr(db, "one", lambda *a, **k: (f"[{','.join(map(str, tags or []))}]", "x") if tags else None)
    monkeypatch.setattr(db, "cost_today", lambda *a: 0)
    monkeypatch.setattr(db, "conv_day", lambda *a: {"handed_off": 0, "turns": 0, "started": 1})
    return out


def test_like_goes_to_sale(monkeypatch):
    out = _process(monkeypatch, [msg(1, "c", "ราคา", at="2026-12-02T02:00:00"),
                                 msg(2, "PG", "599 บาท", at="2026-12-02T02:01:00"),
                                 msg(3, "c", atts=[LIKE], at="2026-12-02T02:05:00")])
    asyncio.run(worker.process("PG", "PG_c"))
    assert out["handoff"] == ["Khách chỉ thả icon/like: like 👍"] and out["agent"] == 0


def test_emoji_goes_to_sale(monkeypatch):
    out = _process(monkeypatch, [msg(1, "c", "😍😍", at="2026-12-02T02:05:00")])
    asyncio.run(worker.process("PG", "PG_c"))
    assert out["handoff"] == ["Khách chỉ thả icon/like: 😍😍"]


def test_sale_tag_no_double_handoff(monkeypatch):
    out = _process(monkeypatch, [msg(1, "c", atts=[LIKE])], tags=[1])
    asyncio.run(worker.process("PG", "PG_c"))
    assert out["handoff"] == []


def test_reaction_webhook_ignored(monkeypatch):
    # Pancake không gửi sự kiện cảm xúc thật; nếu có tin page kèm cảm xúc thì bỏ qua, không chuyển sale (anh duyệt 2/12)
    calls = []
    monkeypatch.setattr(worker, "icon_handoff", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(db, "execute", lambda *a, **k: None)
    body = {"event_type": "messaging", "page_id": "PG",
            "data": {"conversation": {"id": "PG_c", "type": "INBOX"},
                     "message": {"id": "m1", "from": {"id": "PG"}, "message": "<div>599 บาท</div>",
                                 "attachments": [{"emoji": "👍", "reaction": "like", "type": "reaction"}]}}}

    async def run():
        worker.on_webhook(body)
        await asyncio.sleep(0)
    asyncio.run(run())
    assert calls == [] and not hasattr(worker, "on_reaction")
