"""Review 5/12 (chủ shop duyệt): lời chào tự động sau khi bấm quảng cáo không tính là page đã trả lời khách;
bot chờ 60 giây, chưa ai trả lời thì tự báo giá."""
import asyncio
from datetime import datetime, timedelta, timezone

from app import worker
from app.store import db

NOW = datetime(2026, 12, 5, 9, 24, 15, tzinfo=timezone.utc)
P = "page"


def m(who, sec, text="", *att, mid=""):
    return {"id": mid, "from": {"id": who}, "message": text,
            "inserted_at": (datetime(2026, 12, 5, 9, 23, 56) + timedelta(seconds=sec)).strftime("%Y-%m-%dT%H:%M:%S"),
            "attachments": [{"type": a} for a in att]}


CONV = [m(P, 0, "", "ad_click"),
        m("c", 2, "- คุณสามารถแนะนำฉันเกี่ยวกับราคาของผลิตภัณฑ์ SM1640 ได้หรือไม่?"),
        m(P, 3, "Somsak Test đã trả lời một quảng cáo."),
        m(P, 4, "สวัสดี !! ฉันเห็นว่าคุณสนใจรหัส SM1640 ของฉันใช่ไหม กรุณาคลิกที่ปุ่มด้านล่างเพื่อให้ฉันสามารถให้คำแนะนำ")]


def test_auto_greeting_is_not_an_answer():
    tr, _, texts = worker.build_transcript(CONV, P)
    assert texts and "SM1640" in texts[0] and "คลิกโฆษณา" in tr and "ปุ่ม" not in tr
    late_click = [CONV[1], m(P, 5, "", "ad_click")]
    assert worker.build_transcript(late_click, P)[2] and worker.greeting_wait(late_click, P, NOW) > 0


def test_waits_60s_from_customer_message():
    assert worker.greeting_wait(CONV, P, NOW) == 60 - 17
    assert worker.greeting_wait(CONV, P, NOW + timedelta(minutes=5)) == 0


def test_no_wait_when_someone_really_answered_or_no_greeting():
    sale = CONV + [m(P, 30, "💥 2 ตัว เพียง 1000 บาท ส่งฟรี!")]
    assert worker.greeting_wait(sale, P, NOW) == 0
    assert worker.build_transcript(sale, P)[2] == []
    assert worker.greeting_wait(CONV[:2], P, NOW) == 0            # chưa có lời chào → không chờ thêm
    assert worker.greeting_wait(CONV + [m("c", 10, "ราคา")], P, NOW) == 0   # khách nhắn tiếp sau lời chào
    assert worker.greeting_wait([CONV[0], CONV[2]], P, NOW) == 0  # chưa có tin khách


def test_process_rereads_after_wait(monkeypatch, tmp_path):
    loads, slept = [], []

    async def load(page_id, conv_id):
        loads.append(1)
        raise RuntimeError("stop")   # chỉ cần biết đã đọc lại sau khi chờ

    async def sleep(s):
        slept.append(s)

    msgs = {"messages": CONV}
    calls = iter([msgs])

    async def load_first(page_id, conv_id):
        try:
            return next(calls)
        except StopIteration:
            return await load(page_id, conv_id)

    class Data:
        def page_active(self, p):
            return True, "live"

    async def tag_ids(p):
        return {}

    monkeypatch.setattr(worker, "_conn", db.connect(tmp_path))
    monkeypatch.setattr(worker.sheet_store, "get", lambda: Data())
    monkeypatch.setattr(worker.pages, "tag_ids", tag_ids)
    monkeypatch.setattr(worker, "_load_messages", load_first)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    monkeypatch.setattr(worker, "GREETING_WAIT", 10 ** 9)
    try:
        asyncio.run(worker.process(P, "conv-greet"))
    except RuntimeError:
        pass
    assert slept and loads
