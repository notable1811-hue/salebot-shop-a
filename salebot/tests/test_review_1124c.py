"""Review 24/11 (chủ shop duyệt 1–7): giảm giá đúng lúc, giá khách tự nêu, nhiều mẫu, mã bưu điện, tiếng Anh lẫn."""
import asyncio

import pytest

from app import worker
from app.agent import output_filter
from app.agent.tools import ToolContext, _vague_reason, price_objection, run_tool
from app.store import db
from tests.fixtures import FakePos, catalog
from tests.test_review_1124 import GeoPos

ORDER = {"customer_name": "สมปอง", "phone": "0920000003", "address_detail": "99/9", "subdistrict": "a", "district": "b",
         "province": "กรุงเทพมหานคร", "postcode": "10200", "discount_level": 0, "customer_offer_baht": None,
         "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 2}]}


def ctx(latest, **k):
    return ToolContext(page_id="p", conv_id="c", customer_type="cu", catalog=catalog(), pos=FakePos(), mode="live",
                       latest_texts=latest, customer_texts=k.pop("texts", latest), **k)


def quote(c, level=1, offer=None, qty=2):
    return asyncio.run(run_tool(c, "quote_price", {"items": [{"code": "PL727", "qty": qty}], "discount_level": level,
                                                   "customer_offer_baht": offer}))


def order(c, **k):
    return asyncio.run(run_tool(c, "create_order", {**ORDER, **k}))


@pytest.mark.parametrize("t", ["แพงไป", "ลดได้ไหม", "2 ตัว 1,000 ได้ไหม", "ก็ o.k แต่ขอราคาลึกไปหน่อย", "ค่าส่งแพง",
                               "ร้านอื่นถูกกว่า", "เงินไม่พอ", "2 ตัว 1000 ฟรีปลายทางได้มั๊ยคับ", "เรื่องงบที่ตั้งไว้"])
def test_objection(t):
    assert price_objection([t])


@pytest.mark.parametrize("t", ["เปล่าครับ", "ราคาเท่าไหร่", "ถูกต้อง ยืนยัน", "ติดต่อได้ที่ 0930000004", "ไม่แพง", "สูง 160 / นน 75", "ราคา",
                               "ชื่อ สมชาย 258 ม.4 0930000004 93180"])
def test_not_objection(t):
    assert not price_objection([t])


def test_no_discount_without_objection():
    out = quote(ctx(["เปล่าครับ"]))
    assert out["total_baht"] == 1100 and "discount_refused" in out
    c = ctx(["เปล่าครับ"])
    r = order(c, discount_level=1)
    assert not r["ok"] and "discount_not_allowed" in r["errors"][0] and not c.pos.orders


def test_discount_levels():
    assert quote(ctx(["แพงไป"]))["total_baht"] == 880
    assert quote(ctx(["แพงไป"]), level=2)["total_baht"] == 880       # không nhảy thẳng mức 2
    g = [{"discount_level": 1, "lines": [], "total": 880}]
    assert quote(ctx(["ยังแพง"], granted_discounts=g), level=2)["total_baht"] == 825
    assert order(ctx(["ชื่อ ที่อยู่"], granted_discounts=g), discount_level=1)["total_baht"] == 880


def test_customer_offer():
    q = quote(ctx(["2 ตัว 1,000 ได้ไหม"]), offer=1000)
    assert q["total_baht"] == 1000 and "price_the_customer_proposed" in q["notes"]
    assert quote(ctx(["2 ตัว 500 ได้ไหม"]), offer=500)["total_baht"] == 880   # thấp hơn mức được giảm
    assert quote(ctx(["2 ตัว 2000 ได้ไหม"]), offer=2000)["total_baht"] == 880   # không phải giá thấp hơn giá niêm yết
    assert quote(ctx(["แพงไป"]), offer=1000)["total_baht"] == 880              # khách không hề nêu 1000
    g = [{"discount_level": 1, "lines": q["lines"], "total": 1000, "by_offer": True}]
    c = ctx(["ที่อยู่…"], granted_discounts=g)
    assert order(c, discount_level=1)["total_baht"] == 1000


@pytest.mark.parametrize("why", ['ลูกค้าส่งรูปลายที่ 2 ไม่ตรงกับลาย AP1068 ลูกค้าพิมพ์ว่า "ลายละ 1 ตัว"',
                                 "khách hỏi mẫu chưa có trong Sheet: x", "Khách gửi mã SM2215 không có trong Sheet"])
def test_design_handoff_blocks_order(why):
    c = ctx(["ที่อยู่"], earlier_handoffs=[why])
    assert not order(c)["ok"] and not c.pos.orders and c.handed_off
    a = c.actions[-1]
    assert a["notify_customer"] and "0920000003" in a["note"] and "NHIỀU MẪU" in a["title"]


@pytest.mark.parametrize("why", ["Khách gửi mã TEST01 không có trong Sheet", "ไม่ตรงปก ไม่ขอรับสินค้า",
                                 "ถามผ้าลินิน ข้อมูลไม่ได้ระบุ", "Bot không mở được ảnh khách"])
def test_other_handoff_does_not_block(why):
    assert order(ctx(["ที่อยู่"], earlier_handoffs=[why]))["ok"]


def test_postcode_not_required():
    c = ctx(["x"])
    assert order(c, postcode=None)["ok"]

    class Several(FakePos):
        async def resolve_address(self, *a):
            return {"ok": False, "error": "several_postcodes", "expected": ["1", "2"]}
    c = ctx(["x"])
    c.pos = Several()
    r = order(c, postcode="")
    assert r["possible_postcodes"] == ["1", "2"] and not c.address_failed


def test_postcode_lookup():
    r = asyncio.run(GeoPos().resolve_address("นครราชสีมา", "ขามทะเลสอ", "โป่งแดง", ""))
    assert r["ok"] and r["postcode"] == "30280"


def test_english_sentence():
    bad = "From your height and weight, size L fits well for you… 👍 we're all set on color\nสนใจสีไหนครับ"
    assert output_filter.english_sentence(bad)
    for ok in ["เสื้อ AK279 ไซส์ L Outdoor Style ครับ", "123 Moo 4 Soi Sukhumvit Road Bangkok ครับ",
               "ลาย My Chemical Romance ครับ", "ไซส์ M L XL 2XL ครับ"]:
        assert not output_filter.english_sentence(ok)


def test_offer_from_yesterday_found_by_code():
    texts = ["2 ตัว 1000 ฟรีปลายทางได้มั๊ยคับ", "1000 2 ตัว", "O k"]
    last = ["ขอราคาลึกไปหน่อย"]
    assert quote(ctx(last, texts=texts + last))["total_baht"] == 1000
    assert quote(ctx(last, texts=["1,000 2 ตัว"] + last))["total_baht"] == 1000
    assert quote(ctx(["2 ตัว 1,100 แพงไป"]))["total_baht"] == 880     # nhắc lại giá niêm yết
    assert quote(ctx(last, texts=["3 ตัว 1000"] + last))["total_baht"] == 880


def test_each_design():
    c = ctx(["ลายละ 1 ตัว"])
    assert order(c)["error"] == "customer_wants_several_designs" and not c.pos.orders
    assert not worker.wants_each_design(["สีละ 1 ตัว"]) and not worker.wants_each_design(["มีลายอื่นไหม"])


def test_drop_postcode_request():
    assert worker.drop_postcode_request("(ตำบล อำเภอ จังหวัด รหัสไปรษณีย์)") == "(ตำบล อำเภอ จังหวัด)"
    assert worker.drop_postcode_request("จังหวัด และรหัสไปรษณีย์ครับ") == "จังหวัดครับ"
    keep = "จ.ศรีสะเกษ รหัสไปรษณีย์ 33000"
    assert worker.drop_postcode_request(keep) == keep


def test_vague_ignore():
    assert _vague_reason("ignore") and not _vague_reason("ignored by courier, wants refund")


def test_drafts_helpers(monkeypatch, tmp_path):
    conn = db.connect(tmp_path)
    monkeypatch.setattr(worker, "_conn", conn)
    calls = worker.dumps([{"tool": "quote_price", "input": {"discount_level": 1},
                           "output": {"discount_baht": 380, "total_baht": 1520, "lines": [], "notes": []}}])

    def add(reply, note="", acts="[]"):
        db.execute(conn, "INSERT INTO drafts (at, page_id, conv_id, mode, customer_text, reply, actions, tool_calls, "
                         "cost_usd, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (db.now_iso(), "p", "c", "live", "", reply, acts, calls, 0, note))
    add("ราคา 1,900 บาท")                                  # tính mà không báo khách
    add("เหลือ 1,520 บาท", "khách nhắn thêm lúc bot soạn → bỏ, soạn lại")
    assert worker.granted_discounts("c") == []
    add("เหลือ 1,520 บาท", acts=worker.dumps([{"type": "handoff", "reason": "r1"}]))
    assert worker.granted_discounts("c")[0]["total"] == 1520 and worker.earlier_handoffs("c") == ["r1"]


def test_shop_photo(monkeypatch):
    from tests.test_customer_images import _png

    async def fetch(url):
        return _png(), "image/png"
    monkeypatch.setattr(worker.pages, "fetch_image", fetch)
    worker._shop_photo_cache.clear()
    p = catalog().get("PL727")
    blocks = asyncio.run(worker.shop_color_photo(p))
    assert "NOT from the customer" in blocks[0]["text"] and blocks[1]["type"] == "image"
    assert asyncio.run(worker.shop_color_photo(None)) == []
    worker._shop_photo_cache.clear()
