"""Ưu đãi trong tin sale 25/11 (chủ shop chốt 1A 2A 3B 4A): giảm 30 baht mỗi đơn + miễn ship."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app import worker
from app.agent.tools import (VOUCHER_NOTE, is_voucher_message, mentions_voucher, must_offer_discount, price_objection,
                             reply_problem, run_tool)
from tests.test_review_1124c import ORDER
from tests.test_review_1125 import ctx

PROMO = "💸ส่วนลดพิเศษเฉพาะวันนี้ ส่วนลด 30 บาท ส่งฟรี เฉพาะลูกค้าที่ได้รับข้อความเท่านั้น❤️"
NOW = datetime(2026, 11, 25, 12, tzinfo=timezone.utc)


def quote(c, qty, level=0):
    return asyncio.run(run_tool(c, "quote_price", {"items": [{"code": "PL727", "qty": qty}], "discount_level": level,
                                                   "customer_offer_baht": None}))


def order(c, qty, **k):
    return asyncio.run(run_tool(c, "create_order", {**ORDER, "items": [{**ORDER["items"][0], "qty": qty}], **k}))


@pytest.mark.parametrize("t", [PROMO, "🎁 ลดทันที 30 บาทต่อออเดอร์ ✅ รับประกัน 🚚 ส่งฟรีทั่วประเทศไทย",
                               "ถ้าสั่งตอนนี้หนูจะมอบบัตรส่วนลด 30 บาท + ส่งฟรีด้วยนะคะ"])
def test_promo_text(t):
    assert is_voucher_message(t)


@pytest.mark.parametrize("t", ["2 ตัว 1,100 บาท ส่งฟรี", "ลด 300 บาท ส่งฟรี", "ลด 130 บาท ส่งฟรี", "ค่าส่ง 30 บาท"])
def test_not_promo(t):
    assert not is_voucher_message(t)


@pytest.mark.parametrize("t,yes", [("โปรโมชั่นที่ส่งให้ผมว่าให้ส่วนลด 30 บาท", 1), ("ส่งฟรีไหม", 1), ("ลด 30 ใช่ไหม", 1),
                                   ("ใช้ส่วนลด", 1), ("ราคาเท่าไหร่", 0), ("โปรดส่งด่วน", 0), ("1,130 บาท", 0), ("แพงจัง", 0)])
def test_mention(t, yes):
    assert mentions_voucher([t]) == bool(yes)


def m(page, text, ago_h, admin="Sale A"):
    f = {"id": "P", "admin_name": admin} if page else {"id": "C"}
    return {"id": str(ago_h), "from": f, "message": text,
            "inserted_at": (NOW - timedelta(hours=ago_h)).strftime("%Y-%m-%dT%H:%M:%S")}


def test_applies():
    def a(*ms):
        return worker.voucher_applies(list(ms), "P", NOW)
    assert a(m(True, PROMO, 5), m(False, "ขอใช้ส่วนลด", 4), m(False, "ไซส์ L", 1))
    assert a(m(True, PROMO, 71), m(False, "ส่งฟรีไหม", 1))
    assert not a(m(True, PROMO, 73), m(False, "ส่งฟรีไหม", 1))       # quá 3 ngày
    assert not a(m(True, PROMO, 5), m(False, "เอาสีดำ L", 1))         # không nhắc
    assert not a(m(False, "ส่งฟรีไหม", 6), m(True, PROMO, 5))         # nhắc trước khi nhận tin
    assert not a(m(False, "ส่วนลด 30 บาท ส่งฟรี", 1))                  # khách tự viết
    assert not a(m(True, PROMO, 5, "x (Public API)"), m(False, "ส่งฟรีไหม", 1))


def test_prices():
    for t in ("moi", "cu"):
        q = quote(ctx(["ส่วนลด 30 บาท"], ctype=t, voucher=True), 1)
        assert (q["total_baht"], q["ship_fee_baht"], q["discount_baht"]) == (560, 0, 30) and VOUCHER_NOTE in q["notes"]
    assert quote(ctx(["ส่วนลด 30 บาท"], voucher=True), 2)["total_baht"] == 1070
    assert quote(ctx(["x"]), 1)["total_baht"] == 640
    q = quote(ctx(["แพงไป ลดได้ไหม"], voucher=True), 2)               # 20% lợi hơn, không cộng
    assert q["total_baht"] == 880 and VOUCHER_NOTE not in q["notes"]


def test_mention_is_not_bargaining():
    for t in ("ส่วนลด 30 บาท ใช้ได้ไหม", "ขอส่วนลด 30 บาทครับ"):
        assert not price_objection([t]) and not must_offer_discount(ctx([t]))
    assert must_offer_discount(ctx(["ส่วนลด 30 บาท ลดได้อีกไหม"]))


def test_order():
    for n, total in ((1, 560), (2, 1070)):
        c = ctx(["ที่อยู่"], ctype="moi", voucher=True)
        assert order(c, n)["total_baht"] == total
        assert "ưu đãi tin sale" in str(c.actions[-1]["payload"])
        assert c.actions[-1]["payload"]["shipping_fee"] == 0
    g = [{"discount_level": 0, "lines": [{"ma_sp": quote(ctx(["x"]), 1)["lines"][0]["ma_sp"], "qty": 1}], "total": 560,
          "voucher": True}]
    assert order(ctx(["ที่อยู่"], ctype="moi", granted_discounts=g), 1)["total_baht"] == 560   # đã báo thì giữ
    assert order(ctx(["ที่อยู่"], ctype="moi"), 1)["total_baht"] == 640


def test_reply_check_and_product():
    c = ctx(["ส่วนลด 30 บาท"], ctype="moi", voucher=True)
    assert reply_problem(c, "590 บาท", [], 0) and reply_problem(c, "ชอบสีไหน", [], 0) is None
    assert reply_problem(c, "560 บาท", [{"tool": "quote_price", "output": {}}], 0) is None
    assert asyncio.run(run_tool(c, "get_product", {"code": "PL727"}))["shipping_fee_baht"] == 0


def test_pos_price_zero_goes_to_sale():
    from types import SimpleNamespace
    c = ctx(["ที่อยู่"], ctype="moi")
    real = c.pos.variants

    async def zero(code):
        return [SimpleNamespace(**{**vars(v), "price": 0}) for v in await real(code)]
    c.pos.variants = zero
    r = order(c, 1)
    assert r["error"] == "handed_to_sale" and not c.pos.orders and "0920000003" in c.actions[-1]["note"]
