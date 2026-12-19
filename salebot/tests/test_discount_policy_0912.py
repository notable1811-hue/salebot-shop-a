"""Chính sách giảm giá chủ shop chốt 9/12.

Khách MỚI (nhắn trong ngày) chê đắt / đòi miễn ship → 1 ưu đãi duy nhất: còn phí ship thì miễn ship,
giá đã miễn ship thì giảm 50 baht; không giảm %, không có mức 2.
Khách CŨ: không có bước miễn ship / 50 baht; giảm % (Sheet GIAM_GIA: 15% rồi 20%) cộng dồn combo + freeship.
"""
import asyncio

import pytest

from app.agent import tools
from app.agent.tools import ToolContext, run_tool
from app.logic import pricing
from tests.fixtures import PL, FakePos, catalog
from datetime import date

TODAY = date(2026, 11, 18)


def test_new_customer_free_shipping_when_fee():
    q = pricing.quote(catalog(), [{"ma_sp": PL, "qty": 1}], {PL: 590.0}, "moi", 1, TODAY)
    assert (q.ship_fee, q.perk, q.discount, q.total) == (0, 50, 0, 590)
    assert "new_customer_offer_free_shipping" in q.notes and "free_shipping" in q.notes


def test_new_customer_50_off_when_already_free_shipping():
    q = pricing.quote(catalog(), [{"ma_sp": PL, "qty": 2}], {PL: 590.0}, "moi", 1, TODAY)
    assert (q.ship_fee, q.discount, q.total) == (0, 50, 1050)
    assert "new_customer_offer_50_baht_off" in q.notes


def test_new_customer_level_0_unchanged():
    q = pricing.quote(catalog(), [{"ma_sp": PL, "qty": 1}], {PL: 590.0}, "moi", 0, TODAY)
    assert (q.ship_fee, q.perk, q.total) == (50, 0, 640)


def test_returning_customer_no_shipping_perk():
    q = pricing.quote(catalog(), [{"ma_sp": PL, "qty": 1}], {PL: 590.0}, "cu", 1, TODAY)
    assert q.perk == 0 and q.ship_fee == 50 and q.discount_pct > 0


def test_voucher_replaces_perk():
    q = pricing.quote(catalog(), [{"ma_sp": PL, "qty": 1}], {PL: 590.0}, "moi", 1, TODAY, voucher=True)
    assert q.total == 560 and q.perk == 0 and "new_customer_offer_free_shipping" not in q.notes


def _ctx(ctype, texts, granted=()):
    return ToolContext(page_id="p", conv_id="c", customer_type=ctype, catalog=catalog(), pos=FakePos(),
                       latest_texts=list(texts), granted_discounts=list(granted))


@pytest.mark.parametrize("t", ["ส่งฟรีได้ไหมคะ", "ขอฟรีค่าส่งหน่อย", "ค่าส่งแพงจัง", "ขอส่งฟรีนะคะ",
                               "ไม่อยากเสียค่าส่งค่ะ", "แพงจัง"])
def test_free_shipping_request_is_objection(t):
    assert tools.price_objection([t])


@pytest.mark.parametrize("t", ["ส่งฟรีค่ะ", "เก็บเงินปลายทางไหม", "ค่าส่งเท่าไหร่", "กทางร้านมีบริการจัดส่งฟรีมั้ยคะ ?",
                               "มีส่งฟรีไหมคะ", "แจ้งหลังสุดฟรีค่าส่งไม่ใช่หรือครับ"])
def test_not_objection(t):
    assert not tools.price_objection([t])


def test_new_customer_max_level_1():
    assert tools.allowed_discount(_ctx("moi", ["แพงจัง"])) == 1
    assert tools.allowed_discount(_ctx("moi", ["ยังแพงอยู่"], [{"discount_level": 1, "lines": []}])) == 1
    assert tools.allowed_discount(_ctx("moi", ["สีดำค่ะ"])) == 0
    assert tools.allowed_discount(_ctx("cu", ["ยังแพงอยู่"], [{"discount_level": 1, "lines": []}])) == 2


def test_quote_tool_gives_new_customer_free_shipping_only_on_objection():
    c = _ctx("moi", ["ส่งฟรีได้ไหม"])
    out = asyncio.run(run_tool(c, "quote_price", {"items": [{"code": "PL727", "qty": 1}], "discount_level": 1,
                                                 "customer_offer_baht": None}))
    assert out["total_baht"] == 590 and out["new_customer_perk_baht"] == 50
    c = _ctx("moi", ["สีดำค่ะ"])
    out = asyncio.run(run_tool(c, "quote_price", {"items": [{"code": "PL727", "qty": 1}], "discount_level": 1,
                                                 "customer_offer_baht": None}))
    assert out["total_baht"] == 640 and "discount_refused" in out


ARGS = {"customer_name": "ก", "phone": "0810000001", "address_detail": "1", "subdistrict": "a", "district": "b",
        "province": "กรุงเทพมหานคร", "postcode": "10200",
        "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 1}], "discount_level": 1}


def test_create_order_new_customer_free_shipping():
    c = _ctx("moi", ["ส่งฟรีได้ไหม ชื่อ ก 0810000001"])
    asyncio.run(run_tool(c, "create_order", ARGS))
    o = c.actions[-1]
    assert o["type"] == "create_order" and o["total_baht"] == 590


def test_create_order_new_customer_offer_kept_from_earlier_quote():
    g = [{"discount_level": 1, "lines": [{"ma_sp": catalog().get("PL727").ma_sp, "qty": 1}], "total": 590}]
    c = _ctx("moi", ["ชื่อ ก 0810000001"], g)
    args = {**ARGS, "discount_level": 0}
    asyncio.run(run_tool(c, "create_order", args))
    assert c.actions[-1]["total_baht"] == 590


def test_create_order_new_customer_offer_refused_without_objection():
    c = _ctx("moi", ["ชื่อ ก 0810000001"])
    out = asyncio.run(run_tool(c, "create_order", ARGS))
    assert "discount_not_allowed" in str(out)
