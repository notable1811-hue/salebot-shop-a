"""Master Sale #7 (anh duyệt 17/12): khách còn 1 đơn cũ chưa nhận mà mua MÓN KHÁC → bot vẫn lên đơn mới, ghi chú đơn
và báo Telegram. Vẫn chuyển sale khi: trùng món, từng hoàn hàng, còn từ 2 đơn chưa nhận, hoặc không rõ món đơn cũ."""
import asyncio
from datetime import datetime, timezone

from app.agent.tools import ToolContext, old_order_blocks, run_tool
from tests.fixtures import FakePos, catalog

NOW = datetime.now(timezone.utc).isoformat()[:19]
ARGS = {"customer_name": "สมปอง ใจดี", "phone": "092-000-0003", "address_detail": "99/9", "subdistrict": "a",
        "district": "b", "province": "กรุงเทพมหานคร", "postcode": "10200",
        "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 1}], "discount_level": 0}


def old(sku="OTHER-SKU", status="đang giao", **kw):
    return {"id": 456125, "date": "2026-12-15", "at": NOW, "status": status, "cod_baht": 649.0,
            "conversation_id": "other", "items": "X", "skus": [f"{sku}x1"], **kw}


class Pos(FakePos):
    def __init__(self, olds):
        super().__init__()
        self.olds = olds

    async def undelivered_orders(self, phone, days=90):
        return self.olds


def run(olds):
    pos = Pos(olds)
    c = ToolContext(page_id="p", conv_id="c", customer_type="cu", catalog=catalog(), pos=pos, mode="live")
    return asyncio.run(run_tool(c, "create_order", ARGS)), pos, c


def new_sku():
    out, pos, c = run([])
    assert out["ok"]
    return c.actions[-1]["signature"][0].rsplit("x", 1)[0]


def test_different_item_creates_order_and_flags_it():
    out, pos, c = run([old()])
    assert out["ok"] and pos.orders and not c.handed_off
    o = next(a for a in c.actions if a["type"] == "create_order")
    assert "456125" in o["old_undelivered"] and "KHÁCH CÒN ĐƠN CHƯA NHẬN" in o["payload"]["note"]


def test_risky_cases_still_hand_off():
    sku = new_sku()
    for olds in ([old(sku=sku)],                       # trùng món
                 [old(status="đã hoàn")], [old(status="đang hoàn")],   # từng hoàn hàng
                 [old(), {**old(), "id": 2}],           # 2 đơn chưa nhận
                 [{**old(), "skus": []}]):              # không rõ món
        out, pos, c = run(olds)
        assert not out["ok"] and not pos.orders and c.handed_off, olds


def test_rule_unit():
    assert not old_order_blocks([old()], ["NEWx2"])
    assert old_order_blocks([old(sku="NEW")], ["NEWx2"])
