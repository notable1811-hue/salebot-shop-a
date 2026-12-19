"""Review tối 16/12 (chủ shop duyệt mục 4.1–4.6)."""
import asyncio

from app import comments, worker
from app.agent.tools import ToolContext, price_objection, price_reason, reply_problem, run_tool
from tests.fixtures import SM, FakePos, catalog
from tests.test_review_1012 import Geo


def ctx(latest, ctype="cu", **k):
    return ToolContext(page_id="p", conv_id="c", customer_type=ctype, catalog=catalog(), pos=FakePos(), mode="live",
                       latest_texts=latest, customer_texts=latest, **k)


# ---- 4.1: hoãn vì chờ lương / đi xa không gắn "không mua" ----
def test_postpone_not_decline():
    assert not worker.clear_decline(["ยังไม่รับคะรอเงินเดือนออกก่อน"])
    assert not worker.clear_decline(["ไม่เอาตอนนี้ค่ะ ไปเที่ยวอยู่"])
    assert worker.clear_decline(["ไม่เอาค่ะ"])
    assert worker.clear_decline(["ไม่สนใจ รอเงินเดือนก็ไม่เอา"])
    assert worker.clear_decline(["ไม่ต้องทักมาอีก"])


# ---- 4.2: các cách chê giá mới ----
def test_new_objections():
    for t in ["สูงไปนิด", "ราคาสุงไม่คอ่ยมีเงินชื้อ", "ขาดทุนทรัพย์ค่ะไม่พอ"]:
        assert price_objection([t]) and price_reason([t]), t
    for t in ["ผมสูงไปนิด", "ส่วนสูงไปทาง 170", "สูง 160 หนัก 55"]:
        assert not price_reason([t]), t


# ---- 4.3: giữ giá đã chốt; tin xác nhận đúng tổng đơn ----
def quote(c, level, offer=None):
    return asyncio.run(run_tool(c, "quote_price", {"items": [{"code": "PL727", "qty": 2}], "discount_level": level,
                                                   "customer_offer_baht": offer}))


def test_agreed_price_kept():
    first = quote(ctx(["2 ตัว 850 ได้ไหม"]), 1, 850)
    g = [{"discount_level": first["discount_level_applied"], "lines": first["lines"], "total": first["total_baht"],
          "by_offer": "price_the_customer_proposed" in first["notes"]}]
    later = quote(ctx(["XL นะคะ"], granted_discounts=g), 0)
    assert later["total_baht"] == first["total_baht"]
    other = quote(ctx(["XL นะคะ"], granted_discounts=[{**g[0], "lines": [{"ma_sp": "X", "qty": 1}]}]), 0)
    assert other["total_baht"] > first["total_baht"]   # giỏ hàng khác: không tự giảm


def test_confirmation_total_must_match_order():
    c = ctx(["ชื่อ ที่อยู่"])
    c.order_done = True
    c.actions.append({"type": "create_order", "total_baht": 1500})
    assert "1,500" in reply_problem(c, "รับออเดอร์แล้วค่ะ 💰 ยอดรวม 1,698 บาท (ส่งฟรี)", [], 0)
    assert reply_problem(c, "รับออเดอร์แล้วค่ะ 💰 ยอดรวม 1,500 บาท (ส่งฟรี)", [], 0) is None
    assert reply_problem(c, "รับออเดอร์แล้วค่ะ ตัวละ 599 บาท", [], 0) is None


# ---- 4.4: bình luận chê ----
def test_comment_complaints():
    for t in ["เสื้อไม่มีจริง เอาสีอื่นส่งมาแทน", "วอกแตก", "ตอแหล"]:
        assert comments.complaint_comment([t]), t
    for t in ["ถ้าไม่มีดำ เอาสีอื่นแทนได้ไหม", "ไม่มีจริงๆหรอคะ", "สวยจ้า", "ราคาเท่าไหร่"]:
        assert comments.complaint_comment([t]) is None, t


# ---- 4.5: thiếu อำเภอ → tự tra ----
def test_district_lookup_from_subdistrict_postcode():
    r = asyncio.run(Geo().resolve_address("ยะลา", "", "สะเตง", "95000"))
    assert r["ok"] and r["matched"]["district"].startswith("เมืองยะลา")
    assert not asyncio.run(Geo().resolve_address("ยะลา", "", "สะเตง", ""))["ok"]   # không mã bưu điện: không đoán
    assert not asyncio.run(Geo().resolve_address("ยะลา", "", "ไม่มีจริง", "95000"))["ok"]


def test_create_order_without_district():
    args = {"items": [{"code": SM, "color": "GN", "size": "L", "qty": 1}], "customer_name": "สมชาย",
            "phone": "0812345678", "address_detail": "12 หมู่ 3", "subdistrict": "ก", "district": "",
            "province": "กรุงเทพมหานคร", "postcode": "10100", "discount_level": 0}
    c = ctx(["12 หมู่ 3 ก กรุงเทพ 10100"], ctype="moi")
    out = asyncio.run(run_tool(c, "create_order", args))
    assert out["ok"], out
    out2 = asyncio.run(run_tool(ctx(["x"], ctype="moi"), "create_order", {**args, "postcode": ""}))
    assert "missing_district" in str(out2.get("errors"))


# ---- 4.6: không tự nói ngày giao ----
def test_unasked_delivery_days():
    c = ctx(["XL ค่ะ"], ctype="moi")
    assert "did not ask about delivery" in reply_problem(c, "ไซส์ XL ต้องผลิตก่อน 10–15 วันค่ะ รับสีไหนคะ", [], 0)
    assert reply_problem(c, "ไซส์ XL ค่ะ รับสีไหนคะ", [], 0) is None
    a = ctx(["XL ค่ะ กี่วันได้ของคะ"], ctype="moi")
    assert reply_problem(a, "สีดำต้องผลิต 10–15 วันค่ะ", [], 0) is None
