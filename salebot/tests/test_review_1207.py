"""Review 7/12 (LuxeMan เฮียฮัว สอง): khách viết size bằng chữ Thái ("เบอร์แอว" = L) ở tin trước, gửi ảnh địa chỉ +
số điện thoại sau → bot vẫn hỏi chiều cao cân nặng."""
from app import worker
from app.agent import prompt


def test_thai_spelled_sizes():
    cases = {"สีฟ้ากับสีเทาคับเบอร์แอว": ["L"], "เอาไซส์เอ็มคับ": ["M"], "แอล": ["L"], "ไซส์เอสครับ": ["S"],
             "2เอ็กแอล": ["2XL"], "ไซส์ 2 เอ็กซ์แอล": ["2XL"], "เบอร์ 0920000002": [], "แอลกอฮอล์": [],
             "สีแอลมอนด์": [], "เอาสีเทา": [], "ขอ L": ["L"]}
    for text, want in cases.items():
        assert worker.stated_sizes([text]) == want, text


def m(who, minute, text):
    return {"from": {"id": who}, "message": text, "inserted_at": f"2026-12-07T03:{minute:02d}:00", "attachments": []}


def test_size_from_earlier_message_is_kept():
    msgs = [m("c", 4, "SM2202"), m("p", 5, "ราคา"), m("c", 8, "เอา2ตัวคับ"), m("p", 9, "สีไหน"),
            m("c", 10, "สีฟ้ากับสีเทาคับเบอร์แอว"), m("p", 11, "ใช่ไหมครับ"), m("c", 11, "เก็บปลายทาง"),
            m("c", 12, "092_0000002")]
    latest = ["เก็บปลายทาง", "092_0000002"]
    earlier = worker.earlier_customer_texts(msgs, "p", latest)
    assert "เก็บปลายทาง" not in earlier and worker.stated_sizes(earlier) == ["L"]
    assert worker.stated_sizes(latest) == []
    old = [{**m("c", 1, "ไซส์ XL"), "inserted_at": "2026-12-05T03:01:00"}] + msgs
    assert "ไซส์ XL" not in worker.earlier_customer_texts(old, "p", latest)


def test_prompt_rule():
    text = open(prompt.__file__, encoding="utf8").read()
    assert "customer_stated_sizes_earlier_24h" in text and "เบอร์แอล/แอว" in text


def test_order_without_house_number_is_refused():
    import asyncio
    from app.agent.tools import ToolContext, run_tool
    from tests.fixtures import FakePos, catalog
    args = {"customer_name": "สมหมาย ทดสอบ", "phone": "0920000002", "address_detail": "ซ.ไอซีดี ถ.เจ้าคุณทหาร",
            "subdistrict": "คลองสามประเวศ", "district": "ลาดกระบัง", "province": "กรุงเทพมหานคร", "postcode": "10520",
            "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 1}], "discount_level": 0}

    def go(**kw):
        pos = FakePos()
        c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=pos, mode="live")
        return asyncio.run(run_tool(c, "create_order", {**args, **kw})), pos
    out, pos = go()
    assert "missing_house_number" in out["errors"] and not pos.orders
    for kw in ({"address_detail": "3 ซ.ไอซีดี ถ.เจ้าคุณทหาร"}, {"address_detail": "ไม่มีเลขที่ ซ.ไอซีดี"}):
        out, pos = go(**kw)
        assert out["ok"] and pos.orders, kw
    text = open(prompt.__file__, encoding="utf8").read()
    assert "HOUSE NUMBER" in text and "missing_house_number" in text
