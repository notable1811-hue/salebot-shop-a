"""Review 11/12 — chủ shop duyệt mục 1–5."""
import asyncio

import pytest

from app import worker
from app.agent import output_filter
from app.agent.tools import ToolContext, asks_to_hold, ensure_hold, must_offer_discount, price_objection, run_tool
from tests.fixtures import FakePos, catalog


# ---- Mục 1: bộ lọc câu nhắc ảnh ----
@pytest.mark.parametrize("t", [
    "รบกวนส่งรูปหรือรหัสสินค้าที่สนใจมาให้แอดมินหน่อยนะครับ เดี๋ยวแอดมินแจ้งราคาให้ครับ",
    "สนใจแบบไหนคะ หรือส่งรูปที่ลูกค้าเห็นมาให้แอดมินดูได้เลยค่ะ",
    "รบกวนส่งรูปหรือรหัสสินค้าที่คุณลูกค้าสนใจให้แอดมินดูหน่อยนะคะ",
    "รูปที่ส่งมาเป็นสีเขียวทหารใช่ไหมครับ ถ้าใช่ แจ้งที่อยู่ได้เลยครับ", "ถ้าได้รับแล้วไม่ตรงตามรูป แจ้งแอดมินได้เลย"])
def test_customer_photo_sentences_kept(t):
    assert worker.strip_photo_claims(t) == t


@pytest.mark.parametrize("t", ["ราคา 599 บาทค่ะ ดูรูปรวมสีที่ส่งมาให้ได้เลยค่ะ", "ราคา 599 บาทค่ะ แอดมินส่งรูปมาให้แล้วค่ะ",
                               "ราคา 599 บาทค่ะ ดูรูปสีดำด้านบนได้เลยค่ะ"])
def test_shop_photo_claims_still_removed(t):
    assert "รูป" not in worker.strip_photo_claims(t) and "599" in worker.strip_photo_claims(t)


def test_hollow_reply_rewritten_then_kept():
    t = "ส่งรูปเสื้อให้แล้วนะครับ 🤘"
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=FakePos())
    assert worker.hollow_after_strip(t) and worker.photo_claim_problem(c, t) and worker.without_photo_claims(t) == t
    ok = "ราคา 599 บาท + ค่าส่ง 50 บาท รวม 649 บาทค่ะ ส่งรูปให้แล้วนะคะ"
    assert not worker.photo_claim_problem(c, ok) and "รูป" not in worker.without_photo_claims(ok)
    assert not worker.hollow_after_strip("ได้ค่ะ 😊")


# ---- Mục 2: hoãn giao ----
@pytest.mark.parametrize("t", ["น้องค่ะ ของยังไม่ต้องส่งมานะคะ", "อย่าเพิ่งส่งนะครับ", "ขอเลื่อนส่ง", "ส่งของต้นเดือนหน้านะ"])
def test_hold(t):
    assert asks_to_hold([t])


@pytest.mark.parametrize("t", ["ไม่ต้องรีบส่ง", "ไม่ต้องส่งข้อความมาอีก", "เดี๋ยวค่อยส่งที่อยู่ให้", "ส่งวันเสาร์อาทิตย์นะคะ", "ยังไม่ส่งมาเลย",
                               "ส่งยัง", "บ้านเลขที่ไม่ต้อง ส่งที่ป้อมยามเลย"])
def test_not_hold(t):
    assert not asks_to_hold([t])


class NotePos(FakePos):
    noted = None

    async def add_order_note(self, oid, text):
        self.noted = (oid, text)


def _ctx(**k):
    return ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=NotePos(), mode="live", **k)


def test_hold_note_also_tells_sale():
    c = _ctx(bot_order_ids=[594519], latest_texts=["ของยังไม่ต้องส่งมานะคะ"])
    out = asyncio.run(run_tool(c, "add_order_note", {"note": "ลูกค้าไปต่างจังหวัด"}))
    asyncio.run(ensure_hold(c))
    hands = [a for a in c.actions if a["type"] == "handoff"]
    assert out["ok"] and c.pos.noted[0] == 594519 and c.handed_off and len(hands) == 1 and "594519" in hands[0]["reason"]


def test_hold_enforced_when_ai_forgets():
    c = _ctx(bot_order_ids=[1], latest_texts=["อย่าเพิ่งส่งนะคะ"])
    asyncio.run(ensure_hold(c))
    assert c.handed_off and c.pos.noted and sum(a["type"] == "handoff" for a in c.actions) == 1
    c = _ctx(latest_texts=["อย่าเพิ่งส่งนะคะ"])          # chưa có đơn bot
    asyncio.run(ensure_hold(c))
    assert not c.handed_off
    c = _ctx(bot_order_ids=[1], latest_texts=["ฝากไว้ข้างบ้านได้ค่ะ"])
    asyncio.run(run_tool(c, "add_order_note", {"note": "ฝากไว้ข้างบ้าน"}))
    asyncio.run(ensure_hold(c))
    assert not c.handed_off


# ---- Mục 3: thẻ "không mua" ----
@pytest.mark.parametrize("t", ["ยังไม่ตัดสินใจซื้อครับ", "ยังไม่พอสั่ง", "ยังไมารับค่า", "ยังไม่สั่งค่ะ ขอโทษด้วย",
                               "พี่ครับ ผมก็พึ่งจะบอกไปยังไม่กี่ชั่วโมงเองน่ะครับ", "เคยสั่งไ มาตรงปกค่ะ"])
def test_tag_kept(t):
    assert not worker.wants_to_buy([t])


@pytest.mark.parametrize("t", ["ซื้อ1ตัวคับ", "มีกี่สีคะ", "พร้อมสั่งแล้วค่ะ", "เคยสั่งแล้ว ของยังไม่มาเลย", "ไม่เอาสีดำ เอาสีขาว"])
def test_tag_removed(t):
    assert worker.wants_to_buy([t])


def test_price_decline():
    assert worker.price_decline(["ผมชอบครับแต่ราคามันสูงผมเลยไม่เอาครับ"]) and worker.price_decline(["ไม่เอา มันแพงเอาไม่ได้"])
    assert worker.price_decline(["ไม่เอา"], ["ไหัฟรีหือ", "ไห้ฟรีเอาคับ"])
    assert not worker.price_decline(["ไม่เอา"], ["ราคาเท่าไร"])
    assert not worker.price_decline(["อย่าส่งข้อความมาอีก"], ["แพงไปค่ะ"])
    assert not worker.clear_decline(["ไม่เอาที่อยู่ติ"]) and worker.clear_decline(["ไม่เอาครับ"])


# ---- Mục 4: ưu đãi ----
@pytest.mark.parametrize("t", ["ไห้ฟรีเอาคับ", "ผมชอบครับแต่ราคามันสูงผมเลยไม่เอาครับ", "ไม่เอา มันแพงเอาไม่ได้"])
@pytest.mark.parametrize("who", ["moi", "cu"])
def test_offer(t, who):
    c = _ctx(latest_texts=[t])
    c.customer_type = who
    assert price_objection([t]) and must_offer_discount(c)


@pytest.mark.parametrize("t", ["ไม่เอาค่ะ", "ไม่สนใจค่ะราคาสูง", "ยังไม่รับครับ เงินไม่พอ", "2 ตัวส่งฟรีเอาสีดำ",
                               "ทางร้านมีบริการจัดส่งให้ฟรีมั้ยคะ?"])
def test_no_offer(t):
    assert not must_offer_discount(_ctx(latest_texts=[t]))


# ---- Mục 5: nút "Call me in Messenger" ----
def test_call_button():
    assert worker._MISSED_CALL.search("Call me in Messenger") and not output_filter.is_english("Call me in Messenger")
    assert not output_filter.customer_speaks_english(["ราคาเท่าไร", "Call me in Messenger"], ["Call me in Messenger"])
    assert not worker._MISSED_CALL.search("please call me in messenger when it ships")
