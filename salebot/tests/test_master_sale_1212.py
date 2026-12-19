"""Master Sale 12/12 #1 (anh duyệt): địa chỉ là tên khách sạn / resort / condo... không có số nhà → vẫn lên đơn,
không đòi số nhà sau khi khách đã xác nhận (One kulumzia)."""
import asyncio

from app.agent.tools import ToolContext, run_tool
from tests.fixtures import FakePos, catalog

ARGS = {"customer_name": "สมศักดิ์ ทดสอบ", "phone": "0920000002", "address_detail": "ซ.ไอซีดี ถ.เจ้าคุณทหาร",
        "subdistrict": "คลองสามประเวศ", "district": "ลาดกระบัง", "province": "กรุงเทพมหานคร", "postcode": "10520",
        "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 1}], "discount_level": 0}


def go(**kw):
    pos = FakePos()
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=pos, mode="live")
    return asyncio.run(run_tool(c, "create_order", {**ARGS, **kw})), pos


def test_building_name_is_enough():
    for addr in ("โรงแรมสยามซิตี้ ถ.ศรีอยุธยา", "รีสอร์ทบ้านสวน ถ.เจ้าคุณทหาร", "คอนโดลุมพินี ถ.พระราม 9 ห้อง",
                 "หอพักสุขใจ ซ.ไอซีดี", "บริษัท เอบีซี จำกัด ถ.เจ้าคุณทหาร", "Grand Hotel, Chaokhun Thahan Rd"):
        out, pos = go(address_detail=addr)
        assert out["ok"] and pos.orders, addr


def test_plain_street_still_needs_house_number():
    out, pos = go(address_detail="ซ.หอมสุข ถ.เจ้าคุณทหาร")
    assert "missing_house_number" in out["errors"] and not pos.orders


def test_short_first_quote_flag():
    from app import config, worker
    from app.agent import prompt
    pine = "486371767897150"
    assert not config.SHORT_QUOTE_TEST_PAGES   # #3 đã dừng 17/12
    config.SHORT_QUOTE_TEST_PAGES = {pine}
    greet = [("page", "สวัสดี !! ฉันเห็นว่าคุณสนใจรหัส PL749"), ("khach", "ราคา")]
    assert worker.short_first_quote(pine, greet)
    assert not worker.short_first_quote(pine, greet + [("page", "PL749 ราคา 549 บาท + ค่าส่ง 50 บาท")])
    assert not worker.short_first_quote("109748808706735", greet)   # Ozetti không nằm trong thử nghiệm
    config.SHORT_QUOTE_TEST_PAGES = set()
    rule = open(prompt.__file__, encoding="utf8").read()
    assert "short_first_quote_test" in rule and "price for 2 pieces" in rule and "quote_price qty 2" in rule
