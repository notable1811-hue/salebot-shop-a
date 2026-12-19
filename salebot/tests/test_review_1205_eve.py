"""Review 5/12 20h — chủ shop duyệt mục 2, 3, 4."""
import asyncio

import pytest

from app import worker
from app.agent import prompt
from app.store import db
from tests.test_icon_handoff import STICKER, _process, msg


# ---- Mục 2: khách tiếng Anh xin ngừng nhắn → thẻ "không mua"; like sau câu xin lỗi → im lặng ----
@pytest.mark.parametrize("texts", [["Please stop sending me messages."],
                                   ["I thought that we agreed that you would stop sending me messages"],
                                   ["Don't message me again"], ["don’t text me"], ["Not interested, thanks"],
                                   ["leave me alone"]])
def test_english_stop_is_decline(texts):
    assert worker.clear_decline(texts)


@pytest.mark.parametrize("texts", [["how much for this jacket"], ["Do you have size XL?"],
                                   ["stop by tomorrow to pay?"]])
def test_english_normal_not_decline(texts):
    assert not worker.clear_decline(texts)


def test_like_after_bot_goodbye_is_silent(monkeypatch):
    out = _process(monkeypatch, [
        msg(1, "c", "Please stop sending me messages.", at="2026-12-05T04:55:00"),
        msg(2, "PG", "Sorry about that. We won't send you any more messages.", at="2026-12-05T04:56:00"),
        msg(3, "c", atts=[STICKER], at="2026-12-05T04:57:00")])
    monkeypatch.setattr(db, "is_bot_message", lambda conn, mid: mid == "2")
    asyncio.run(worker.process("PG", "PG_c"))
    assert out["handoff"] == [] and out["agent"] == 0


def test_like_after_normal_bot_reply_still_handoff(monkeypatch):
    out = _process(monkeypatch, [
        msg(1, "c", "ราคา", at="2026-12-05T04:55:00"),
        msg(2, "PG", "ราคา 599 บาทค่ะ", at="2026-12-05T04:56:00"),
        msg(3, "c", atts=[STICKER], at="2026-12-05T04:57:00")])
    monkeypatch.setattr(db, "is_bot_message", lambda conn, mid: mid == "2")
    asyncio.run(worker.process("PG", "PG_c"))
    assert out["handoff"] == ["Khách chỉ thả icon/like: sticker"]


# ---- Mục 3: không nhắc mã lạ (TEST01) với khách ----
@pytest.mark.parametrize("before, after", [
    ("สวัสดีค่ะ 😊 รหัส TEST01 ไม่ใช่สินค้าของทางร้านนะคะ แอดมินขอแนะนำเสื้อแขนสั้นแต่งมุก คอกลม (SM2452) ที่ลูกค้ากดดูในโฆษณาแทนนะคะ",
     "สวัสดีค่ะ 😊 แอดมินขอแนะนำเสื้อแขนสั้นแต่งมุก คอกลม (SM2452) ที่ลูกค้ากดดูในโฆษณาแทนนะคะ"),
    ("สวัสดีค่ะ 😊 รหัส TEST01 ไม่ใช่สินค้าของทางร้านนะคะ แต่แอดมินเห็นว่าคุณลูกค้าสนใจเสื้อเบลาส์ SM2414 ใช่ไหมคะ",
     "สวัสดีค่ะ 😊 แอดมินเห็นว่าคุณลูกค้าสนใจเสื้อเบลาส์ SM2414 ใช่ไหมคะ"),
    ("สวัสดีค่ะ 😊 รหัส TEST01 ไม่ใช่สินค้าของทางร้าน ที่คุณลูกค้าสนใจน่าจะเป็นเสื้อเบลาส์ รหัส SM2414 ค่ะ",
     "สวัสดีค่ะ 😊 ที่คุณลูกค้าสนใจน่าจะเป็นเสื้อเบลาส์ รหัส SM2414 ค่ะ"),
    ("ราคา 599 บาทค่ะ", "ราคา 599 บาทค่ะ"),
])
def test_drop_unknown_codes(before, after):
    assert worker.drop_unknown_codes(before, ["TEST01"]) == after


def test_drop_unknown_codes_keeps_text_without_codes():
    assert worker.drop_unknown_codes("รหัส SM2414 ค่ะ", []) == "รหัส SM2414 ค่ะ"


# ---- Mục 4: hỏi hãng vận chuyển → Flash Express ----
def test_carrier_rule_in_prompt():
    src = open(prompt.__file__, encoding="utf-8").read()
    assert "Flash Express" in src and "ใช้ขนส่งอะไร" in src


# ---- Chủ shop 5/12: tin chốt đơn kèm dòng dự kiến giao ----
class _Ctx:
    def __init__(self, lo=3, hi=5):
        self.actions = [{"type": "create_order", "delivery": {"days_min": lo, "days_max": hi}}]


def test_delivery_line_added_female():
    out = worker.with_delivery_line(_Ctx(), ["รับออเดอร์เรียบร้อยแล้วค่ะ\nยอดรวม 599 บาท"], "nu")
    assert out == ["รับออเดอร์เรียบร้อยแล้วค่ะ\nยอดรวม 599 บาท\n🚚 คาดว่าจะได้รับสินค้าภายใน 3–5 วันค่ะ"]


def test_delivery_line_male_and_last_message_only():
    out = worker.with_delivery_line(_Ctx(7, 10), ["a", "รับออเดอร์แล้วครับ"], "nam")
    assert out[0] == "a" and out[1].endswith("ภายใน 7–10 วันครับ")


def test_delivery_line_not_duplicated():
    msgs = ["รับออเดอร์แล้วค่ะ ได้รับภายใน 3-5 วันค่ะ"]
    assert worker.with_delivery_line(_Ctx(), msgs, "nu") == msgs


def test_delivery_line_english():
    assert worker.with_delivery_line(_Ctx(), ["Order placed."], "nu", english=True)[0].endswith(
        "about 3–5 days.")
