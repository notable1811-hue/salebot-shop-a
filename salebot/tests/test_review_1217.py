"""Review 17/12 (chủ shop duyệt mục 4.1–4.6)."""
import asyncio

from app import worker
from app.agent import prompt
from app.agent.tools import ToolContext, must_offer_discount, price_objection, run_tool
from tests.fixtures import FakePos, catalog


def ctx(latest, ctype="cu", **k):
    return ToolContext(page_id="p", conv_id="c", customer_type=ctype, catalog=catalog(), pos=FakePos(), mode="live",
                       latest_texts=latest, customer_texts=latest, **k)


def quote(c, level, offer=None):
    return asyncio.run(run_tool(c, "quote_price", {"items": [{"code": "PL727", "qty": 2}], "discount_level": level,
                                                   "customer_offer_baht": offer}))


# ---- 4.1: giữ đúng số tiền đã báo khi khách mới thành khách cũ ----
def test_told_total_kept_when_customer_type_changes():
    told = quote(ctx(["ส่งฟรีได้ไหม"], ctype="moi"), 1)
    assert told["new_customer_perk_baht"] or told["discount_baht"]
    g = [{"discount_level": told["discount_level_applied"], "lines": told["lines"], "total": told["total_baht"]}]
    later = quote(ctx(["XL ค่ะ"], ctype="cu", granted_discounts=g), 0)
    assert later["total_baht"] == told["total_baht"]
    # khách chê giá tiếp → vẫn được mức cao hơn (không bị giữ ở giá cũ)
    more = quote(ctx(["แพงจัง"], ctype="cu", granted_discounts=g), 0)
    assert more["total_baht"] < told["total_baht"]


# ---- 4.2: phàn nàn phí ship ----
def test_ship_fee_complaints():
    for t in ["ตัวเดียวไงเอาค่าส่งตั้ง 50บาทปรกติเค้าส่งฟรีจ้า", "ถ้าตัวเดียวไม่บวกจะสั่งจ้า"]:
        assert price_objection([t]), t
        assert must_offer_discount(ctx([t], ctype="moi")), t
    assert not price_objection(["มีส่งฟรีไหมคะ"])


# ---- 4.3: hẹn mua chỉ ghi 1 lần ----
def test_buy_later_once():
    c = ctx(["ครับ"], ctype="moi", buy_later_noted=True)
    out = asyncio.run(run_tool(c, "note_buy_later", {"date": "2027-01-10", "reason": "รอเงินออก", "wanted": "QA482"}))
    assert "Already" in out["instruction"] and not any(a["type"] == "buy_later" for a in c.actions)


# ---- 4.4: chê hàng đã nhận → chuyển sale ngay ----
def test_received_complaint():
    assert worker.received_complaint(["ของไม่ตรงปกเลย"], True)
    assert worker.received_complaint(["ขอบคุณครับ..ได้รับแล้ว..แต่...เสียใจมากครับไม่ตรงปกเลย"], False)
    assert worker.received_complaint(["สั่งสีฟ้าอมเทาส่งสีดำมา"], False)
    assert worker.received_complaint(["ส่งผิดไซส์มาค่ะ"], True)
    for t in ["กลัวไม่ตรงปก เจอมาหลายรายแล้ว", "ถ้าไม่ตรงปกขอคืนได้ไหม", "ตรงปกไหมครับ", "เคยสั่งร้านอื่นไม่ตรงปก",
              "รับรองไม่ผิดหวังค่ะ ได้ของแล้ว", "ส่งผิดครับ",
              "ผิดหวังมาแล้วติดต่อกลับไม่ได้สั่งแล้วจะมีปัญหาเรื่องไซส์"]:
        assert not worker.received_complaint([t], True), t
    assert not worker.received_complaint(["ของไม่ตรงปกเลย"], False)   # chưa rõ đã nhận hàng


# ---- 4.5: khách thấy bị làm phiền → "không mua" ----
def test_harassment_is_stop():
    for t in ["ทำไมต้องส่งข้อความมาคุกคามลูกค้าจังคะ", "ไม่รับนะคะคุณรบกวนเรามากไปใหม"]:
        assert worker.asks_stop([t]) and worker.clear_decline([t]), t
    assert not worker.clear_decline(["รอบำนาญออกค่ะ ยังไม่รับ"])   # chờ lương hưu = hoãn


# ---- 4.6: xem ngày giao trước khi hứa ----
def test_prompt_date_rule():
    assert "earlier than arrive_earliest, never say" in prompt.BASE
