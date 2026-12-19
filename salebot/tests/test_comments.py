"""Bot trả lời bình luận (cách B, 23/11): nhắn riêng 1 tin + trả lời công khai ngắn; khiếu nại → chuyển sale."""
import asyncio
import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import comments, worker
from app.data.sheet_sync import SheetData
from app.store import db
from tests.fixtures import SHEET, FakePos

PID = "236949259503288"
CONV = "1222_333"
NOW = datetime.now(timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000000")


def _comment(text="ราคาเท่าไหร่คะ", **kw):
    return {"id": CONV, "message": f"<div>{text}</div>", "type": "COMMENT", "from": {"id": "cust1", "name": "Nok"},
            "inserted_at": _iso(NOW - timedelta(minutes=2)), "can_reply_privately": True,
            "private_reply_conversation": None, "attachments": [], **kw}


@pytest.fixture
def env(tmp_path, monkeypatch):
    sheet = copy.deepcopy(SHEET)
    sheet["PAGES"][0].update({"che_do": "live", "binh_luan": "TRUE", "ma_sp_ban": "PL727"})
    monkeypatch.setattr(comments.sheet_store, "get", lambda: SheetData(sheet))
    conn = db.connect(tmp_path)
    worker.init(conn)
    monkeypatch.setattr(worker, "pos", FakePos())
    sent = {"private": [], "public": [], "tags": [], "alerts": [], "unread": []}
    state = {"msgs": [_comment()], "reply": "สวัสดีค่ะคุณ Nok ราคา 590 บาทค่ะ", "handoff": None}

    async def messages(page_id, conv_id):
        if conv_id == f"{PID}_cust1":          # hội thoại tin nhắn của khách
            return {"messages": state.get("inbox", [])}
        return {"messages": state["msgs"], "post": {"id": f"{PID}_957217817051256", "message": "โปโล"}}

    async def tag_ids(page_id):
        return {"SALE 1": 1, "Cần sale": 2}

    async def private_reply(page_id, conv_id, post_id, comment_id, from_id, text):
        sent["private"].append((post_id, comment_id, from_id, text))
        return "m1"

    async def reply_comment(page_id, conv_id, comment_id, text):
        sent["public"].append((comment_id, text))
        return "c1"

    async def run_agent(system, content, ctx, only_tools=None, allow_english=False):
        assert "send_images" not in only_tools and "create_order" not in only_tools
        state["context"] = content[0]["text"]
        if state["handoff"]:
            ctx.actions.append({"type": "handoff", "reason": state["handoff"], "add": ["Cần sale"]})
            return SimpleNamespace(messages=[], no_reply=True, cost_usd=0.001, tool_calls=[], error=None)
        return SimpleNamespace(messages=[state["reply"]], no_reply=False, cost_usd=0.001, tool_calls=[], error=None)

    async def tag(page, conv, name, add):
        sent["tags"].append((conv, name, add))

    async def unread(page, conv):
        sent["unread"].append(conv)

    async def alert(page_id, conv_id, title, reason, thai="", extra=""):
        sent["alerts"].append((title, reason))

    async def no_sleep(*a):
        return None
    monkeypatch.setattr(worker.pages, "messages", messages)
    monkeypatch.setattr(worker.pages, "tag_ids", tag_ids)
    monkeypatch.setattr(worker.pages, "private_reply", private_reply)
    monkeypatch.setattr(worker.pages, "reply_comment", reply_comment)
    monkeypatch.setattr(comments.runner, "run_agent", run_agent)
    monkeypatch.setattr(worker, "_safe_tag", tag)
    monkeypatch.setattr(worker, "_safe_unread", unread)
    monkeypatch.setattr(worker, "sale_alert", alert)
    monkeypatch.setattr(comments.random, "uniform", lambda a, b: 0)
    return SimpleNamespace(sent=sent, state=state, conn=conn)


def test_private_reply_then_public_reply(env):
    out = asyncio.run(comments.handle(PID, CONV))
    assert env.sent["private"] == [(f"{PID}_957217817051256", CONV, "cust1", "สวัสดีค่ะคุณ Nok ราคา 590 บาท (+ ค่าส่ง 50 บาท รวม 640 บาท)ค่ะ")]
    assert len(env.sent["public"]) == 1 and env.sent["public"][0][1] in comments.PUBLIC_REPLIES["nam"]
    assert out["product"] == "PL727" and '"product_of_this_post": "PL727"' in env.state["context"]
    assert asyncio.run(comments.handle(PID, CONV)) == {"skip": "đã xử lý"}      # không nhắn 2 lần
    assert len(env.sent["private"]) == 1


def test_complaint_goes_to_sale_without_public_reply(env):
    env.state["msgs"] = [_comment("ได้มาแล้วไม่ตรงปก หลอกลวง")]
    env.state["handoff"] = "khách chê hàng không giống hình"
    asyncio.run(comments.handle(PID, CONV))
    assert env.sent["private"] == [] and env.sent["public"] == []
    assert env.sent["tags"] == [(CONV, "Cần sale", True)] and env.sent["unread"] == [CONV]
    assert env.sent["alerts"][0][0] == "🙋 BÌNH LUẬN CẦN SALE XỬ LÝ"


@pytest.mark.parametrize("msgs,why", [
    ([_comment(), {"id": "x", "message": "สวัสดีค่ะ", "from": {"id": PID}}], "page đã trả lời bình luận"),
    ([_comment(private_reply_conversation={"id": "m_1"})], "đã nhắn riêng cho khách"),
    ([_comment(can_reply_privately=False)], "Facebook không cho nhắn riêng"),
    ([_comment(inserted_at=_iso(NOW - timedelta(days=2)))], "bình luận quá cũ"),
])
def test_skip_cases(env, msgs, why):
    env.state["msgs"] = msgs
    assert asyncio.run(comments.handle(PID, CONV)) == {"skip": why}
    assert env.sent["private"] == [] and env.sent["public"] == []


def test_skip_when_already_chatting_in_inbox(env):
    env.state["inbox"] = [{"id": "m9", "message": "ราคา 590 ค่ะ", "from": {"id": PID, "admin_name": "Sale C"},
                           "inserted_at": _iso(NOW - timedelta(hours=3))}]
    assert asyncio.run(comments.handle(PID, CONV)) == {"skip": "khách đang nhắn tin với page"}
    env.state["inbox"][0]["inserted_at"] = _iso(NOW - timedelta(days=3))   # nhắn từ lâu → vẫn trả lời bình luận
    asyncio.run(comments.handle(PID, CONV))
    assert len(env.sent["private"]) == 1


def test_skip_when_sale_tag(env):
    db.execute(env.conn, "INSERT INTO conv_tags VALUES (?, ?, ?)", (CONV, "[1]", db.now_iso()))
    assert asyncio.run(comments.handle(PID, CONV)) == {"skip": "tag:SALE 1"}


def test_page_not_enabled(env, monkeypatch):
    sheet = copy.deepcopy(SHEET)
    sheet["PAGES"][0].update({"che_do": "live"})
    monkeypatch.setattr(comments.sheet_store, "get", lambda: SheetData(sheet))
    assert asyncio.run(comments.handle(PID, CONV)) == {"skip": "page chưa bật trả lời bình luận"}


def test_shadow_page_only_drafts(env, monkeypatch):
    sheet = copy.deepcopy(SHEET)
    sheet["PAGES"][0].update({"che_do": "shadow", "binh_luan": "TRUE"})
    monkeypatch.setattr(comments.sheet_store, "get", lambda: SheetData(sheet))
    asyncio.run(comments.handle(PID, CONV))
    assert env.sent["private"] == [] and env.sent["public"] == []
    assert db.one(env.conn, "SELECT note FROM drafts WHERE conv_id=?", (CONV,))[0] == "bình luận"


def test_comment_created_chat_detected():
    msgs = [{"message": "Facebook สร้างแชทนี้ขึ้นเนื่องจาก แก้วใจ แสดงความคิดเห็นต่อโพสต์ของคุณ", "from": {"id": "c"}},
            {"message": "สนใจ", "from": {"id": "c"}}]
    assert worker.comment_created_chat(msgs, "P")
    assert not worker.comment_created_chat(msgs + [{"message": "สวัสดีค่ะ", "from": {"id": "P"}}], "P")
    assert not worker.comment_created_chat([{"message": "สนใจ", "from": {"id": "c"}}], "P")
