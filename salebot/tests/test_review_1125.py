"""Review 25/11 (chủ shop duyệt 1–8): Bangkok, khách cũ trả giá, lý do chuyển sale, địa chỉ chưa ai trả lời, phí ship, size."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from app import worker
from app.agent import runner
from app.agent.tools import ToolContext, _vague_reason, must_offer_discount, reply_problem, run_tool
from app.pancake.pos_api import _province
from tests.fixtures import FakePos, catalog


def ctx(latest, ctype="cu", **k):
    return ToolContext(page_id="p", conv_id="c", customer_type=ctype, catalog=catalog(), pos=FakePos(), mode="live",
                       latest_texts=latest, customer_texts=latest, **k)


@pytest.mark.parametrize("t", ["กรุงเทพฯ", "กทม", "กทม.", "กรุงเทพ", "จ.กรุงเทพฯ", "จังหวัดกรุงเทพมหานคร", "Bangkok", "BKK",
                               "กทม 10240"])
def test_bangkok(t):
    assert _province(t) == "กรุงเทพมหานคร"


def test_other_province_unchanged():
    assert _province("จ.ร้อยเอ็ด") == "จ.ร้อยเอ็ด" and _province("จันทบุรี") == "จันทบุรี"


@pytest.mark.parametrize("t", ["4 ตัว 2600 ได้ไหม", "ขอราตา2600 คะ\n4 สีเลยคะ", "ลดได้ไหม", "ขอส่วนลด\nค่าส่ง", "ลดได้อีกไหมคะ"])
def test_bargain(t):
    assert must_offer_discount(ctx([t])) and not must_offer_discount(ctx([t], ctype="moi"))


@pytest.mark.parametrize("t", ["แพงไหมคะ", "ราคาเท่าไหร่", "ราคาสูงมาก ยังไม่รับ", "0812345678", "ขอราคา 2 ตัว", "ติดต่อได้ที่ร้าน",
                               "ขอทราบส่วนลดของวันนี้", "ลดราคาได้ไหม ไว้ก่อนนะ"])
def test_not_bargain(t):
    assert not must_offer_discount(ctx([t]))


def quote(c, level, offer=None):
    return asyncio.run(run_tool(c, "quote_price", {"items": [{"code": "PL727", "qty": 2}], "discount_level": level,
                                                   "customer_offer_baht": offer}))


def test_system_applies_discount():
    out = quote(ctx(["ขอราตา850 คะ"]), 0, 850)
    assert out["total_baht"] == 880 and "discount_applied_by_system" in out
    g = [{"discount_level": 1, "lines": [], "total": 880}]
    assert quote(ctx(["850 ได้ไหม"], granted_discounts=g), 0, 850)["total_baht"] == 850
    g2 = [{"discount_level": 2, "lines": [], "total": 825}]
    assert not must_offer_discount(ctx(["ลดได้อีกไหม"], granted_discounts=g2))
    assert quote(ctx(["ลดได้ไหม"], ctype="moi"), 0)["total_baht"] == 1100
    assert quote(ctx(["แพงจัง"]), 0)["total_baht"] == 880   # khách cũ chê đắt → giảm luôn (chủ shop 9/12, sửa 10/12)


def test_reply_problem():
    c = ctx(["ลดได้ไหม"])
    assert "objects to the price" in reply_problem(c, "ลดไม่ได้ครับ", [], 0)
    assert reply_problem(c, "เหลือ 880", [{"tool": "quote_price", "output": {"discount_baht": 220}}], 0) is None
    n = ctx(["วงเมทัล"], ctype="moi")
    ask = "รบกวนบอกส่วนสูงกับน้ำหนักครับ"
    assert reply_problem(n, ask, [], 2) and reply_problem(n, ask, [], 1) is None
    assert reply_problem(n, "สูง 170 ใส่ L ครับ", [], 2) is None
    n.handed_off = True
    assert reply_problem(n, ask, [], 2) is None


def test_runner_rechecks_once(monkeypatch):
    calls = []

    class Msgs:
        async def create(self, **k):
            calls.append(list(k["messages"]))
            return NS(stop_reason="end_turn",
                      content=[NS(type="text", text="ไม่ได้ครับ" if len(calls) == 1 else "ได้ครับ")],
                      usage=NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0))
    monkeypatch.setattr(runner, "_client", NS(messages=Msgs()))
    c = ctx(["x"])
    c.final_check = lambda text, done: "FIX"
    r = asyncio.run(runner.run_agent("s", [{"type": "text", "text": "hi"}], c))
    assert r.messages == ["ได้ครับ"] and len(calls) == 2 and calls[1][-1]["content"] == "FIX"


@pytest.mark.parametrize("t", ["ไม่ต้องใช้", "ไม่ต้องใช้ — ยังรอชื่อ", "ไม่จำเป็น", "no need", "ไม่มี"])
def test_vague_thai(t):
    assert _vague_reason(t)


def test_concrete_reason():
    assert not _vague_reason("ไม่มีในแคตตาล็อก ลูกค้าส่งรูป") and not _vague_reason("ลูกค้าขอคืนสินค้า")


def msg(mine, text, t, admin=None, mid="m"):
    f = {"id": "P" if mine else "C"}
    if admin:
        f["admin_name"] = admin
    return {"id": mid + t, "from": f, "message": text, "inserted_at": f"2026-11-24T15:{t}"}


def test_system_line_is_not_a_reply():
    ms = [msg(True, "ชอบสีไหน", "06:00", "x (Public API)"), msg(False, "เปลี่ยนเป็นสีดำ", "09:19"),
          msg(True, "Đã thêm nhãn tự động: Đã đánh dấu…", "09:23")]
    assert worker.build_transcript(ms, "P")[2] == ["เปลี่ยนเป็นสีดำ"]
    assert worker.page_streak(ms, "P") == 0


def test_unanswered_address(monkeypatch):
    monkeypatch.setattr(worker, "_conn", None)
    a = msg(False, "สมพร เลขที่ 3 080 000 0005", "07:34")
    sysl = msg(True, "Đã thêm nhãn tự động: x", "09:23")
    assert worker.unanswered_address([a, msg(False, "เปลี่ยนสี", "09:19"), sysl], "P") is a
    assert worker.unanswered_address([a, msg(True, "รับทราบ", "08:00", "Sale A")], "P") is None
    assert not worker.has_phone("2 ตัว 1000") and worker.has_phone("+66800000005") and worker.has_phone("080-000-0005")


def test_address_alert(monkeypatch, tmp_path):
    from app.store import db
    sent = []

    async def fake_alert(*a, **k):
        sent.append(a)

    async def messages(*a):
        return {"messages": [msg(False, "ชื่อ 0800000005", "07:34")]}

    async def tag_ids(*a):
        return {"Cần sale": 1}
    monkeypatch.setattr(worker, "_conn", db.connect(tmp_path))
    monkeypatch.setattr(worker, "sale_alert", fake_alert)
    monkeypatch.setattr(worker, "pages", NS(messages=messages, tag_ids=tag_ids))
    monkeypatch.setattr(worker, "pos", FakePos())
    monkeypatch.setattr(worker.sheet_store, "get", lambda: NS(page_active=lambda p: (True, "live")))
    asyncio.run(worker._address_check("P", "c", 0))
    assert len(sent) == 1

    class Ordered(FakePos):
        async def undelivered_orders(self, phone, days=90):
            return [{"at": "2026-11-24T15:08:00"}] if phone == "0800000005" else []
    monkeypatch.setattr(worker, "pos", Ordered())
    asyncio.run(worker._address_check("P", "c", 0))
    assert len(sent) == 1


@pytest.mark.parametrize("t,out", [
    ("ราคา 1 ตัว 590 บาท หรือ 2 ตัว 1,100 บาท ส่งฟรี",
     "ราคา 1 ตัว 590 บาท (+ ค่าส่ง 50 บาท รวม 640 บาท) หรือ 2 ตัว 1,100 บาท ส่งฟรี"),
    ("ราคา 590 บาทต่อตัวค่ะ", "ราคา 590 บาทต่อตัว (+ ค่าส่ง 50 บาท รวม 640 บาท)ค่ะ"),
    ("2 ตัว ตัวละ 590 บาท", None), ("1 ตัว 590 บาท ค่าส่ง 50 บาท", None), ("590 บาท (+ค่าส่ง 50 บาท)", None),
    ("590 บาท ค่ะ (ส่งเพิ่ม 50 บาท)", None), ("ถ้าเป็นงบประมาณ 590 บาท ทางร้าน", None),
    ("590 บาทต่อ 1 ตัวค่ะ", "590 บาทต่อ 1 ตัว (+ ค่าส่ง 50 บาท รวม 640 บาท)ค่ะ"),
    ("590 + 50 = 640 บาท", None), ("ราคา 1,590 บาท", None), ("สวัสดีครับ", None)])
def test_add_shipping(t, out):
    assert worker.add_shipping(t, 590, 50) == (out or t)


def test_with_shipping():
    r = NS(messages=["1 ตัว 590 บาท"], tool_calls=[{"tool": "get_product", "input": {"code": "PL727"}, "output": {}}])
    assert "รวม 640" in asyncio.run(worker.with_shipping(ctx(["x"]), r))[0]
    r.tool_calls.append({"tool": "quote_price", "input": {"items": []}, "output": {"discount_baht": 9}})
    assert asyncio.run(worker.with_shipping(ctx(["x"]), r)) == ["1 ตัว 590 บาท"]


def test_all_sizes():
    out = asyncio.run(run_tool(ctx(["x"]), "faster_options", {"code": "PL727", "size": None}))
    assert out["all_sizes_for_sale"] == ["S", "M", "L", "XL", "2XL", "3XL", "4XL"]


def test_height_weight_asks():
    ask = "รบกวนบอกส่วนสูงกับน้ำหนักครับ"
    ms = [msg(True, "ราคา 590", "01:00", "x"), msg(True, ask, "02:00", "x"), msg(False, "เสื้อวง", "03:00"),
          msg(True, ask, "04:00", "x"), msg(False, "วงเมทัล", "05:00")]
    assert worker.height_weight_asks(ms, "P") == 2 and worker.height_weight_asks(ms[:3], "P") == 1


def test_order_keeps_system_discount():
    from tests.test_review_1124c import ORDER
    c = ctx(["850 ได้ไหม"])
    out = quote(c, 0, 850)
    assert out["discount_level_applied"] == 1
    assert asyncio.run(run_tool(c, "create_order", dict(ORDER)))["total_baht"] == out["total_baht"]
    g = [{"discount_level": 1, "lines": out["lines"], "total": 880}]
    c = ctx(["ชื่อ ที่อยู่"], granted_discounts=g)
    assert asyncio.run(run_tool(c, "create_order", dict(ORDER)))["total_baht"] == 880
    c = ctx(["ชื่อ ที่อยู่"], granted_discounts=g)
    assert asyncio.run(run_tool(c, "create_order", {**ORDER, "items": [{**ORDER["items"][0], "qty": 1}]}))["total_baht"] == 640
