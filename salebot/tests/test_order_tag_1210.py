"""Thẻ "Đơn Mới" / "đơn cũ" trên đơn POS (chủ shop 10/12)."""
import asyncio
from datetime import datetime

import pytest

from app import config, worker
from app.agent.tools import ToolContext, run_tool
from app.logic import rules
from app.pancake.pos_api import PosClient
from tests.fixtures import SM, FakePos, catalog

NOW = datetime(2026, 12, 10, 15, 0, tzinfo=config.TZ)   # 15h giờ Thái; Pancake trả giờ UTC
TODAY, YDAY, EARLY = "2026-12-10T03:00:00", "2026-12-09T10:00:00", "2026-12-09T17:30:00"   # EARLY = 0h30 hôm nay

ARGS = {"items": [{"code": SM, "color": "GN", "size": "L", "qty": 1}], "customer_name": "สมชาย", "phone": "0812345678",
        "address_detail": "12 หมู่ 3", "subdistrict": "ก", "district": "ข", "province": "กรุงเทพมหานคร",
        "postcode": "10100", "discount_level": 0}


@pytest.mark.parametrize("first, clicks, tag", [
    (TODAY, [], "Đơn Mới"), (TODAY, [TODAY], "Đơn Mới"), (None, [], "Đơn Mới"), (EARLY, [], "Đơn Mới"),
    (YDAY, [YDAY, TODAY], "Đơn Mới"),   # khách cũ bấm lại quảng cáo hôm nay (dù đã được chăm sóc lại)
    (YDAY, [YDAY], "đơn cũ"), (YDAY, [], "đơn cũ"), ("2025-12-13T13:35:50.000000", ["2025-12-13T13:35:50"], "đơn cũ")])
def test_order_tag(first, clicks, tag):
    assert rules.order_tag(first, clicks, NOW) == tag


def test_ad_click_times_from_customer_and_message():
    d = {"customers": [{"ad_clicks": [{"inserted_at": YDAY}, {}]}],
         "messages": [{"inserted_at": TODAY, "attachments": [{"type": "ad_click"}]}, {"inserted_at": "x"}]}
    assert worker._ad_click_times(d) == [YDAY, TODAY] and worker._ad_click_times({}) == []


def order(pos, tag="đơn cũ", mode="live"):
    c = ToolContext(page_id="p", conv_id="c", customer_type="cu", catalog=catalog(), pos=pos, mode=mode, order_tag=tag)
    out = asyncio.run(run_tool(c, "create_order", ARGS))
    return out, next(a for a in c.actions if a["type"] == "create_order")


def test_create_order_tags_order():
    pos = FakePos()
    out, act = order(pos)
    assert out["ok"] and pos.tags == [(1, "đơn cũ")] and act["pos_tag"] == "đơn cũ"
    shadow = FakePos()
    assert order(shadow, mode="shadow")[0]["ok"] and not hasattr(shadow, "tags")


def test_tag_error_keeps_order():
    class Bad(FakePos):
        async def add_order_tag(self, order_id, name):
            raise RuntimeError("x")
    out, act = order(Bad())
    assert out["ok"] and act["pos_tag"] == "loi: RuntimeError" and act["pos_status"]


class Http:
    def __init__(self, tags):
        self.tags, self.sent = tags, []

    async def put(self, url, params=None, json=None):
        self.sent.append(json)
        return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: {"success": True}})()


def client(order_tags):
    c = PosClient.__new__(PosClient)
    c.http = Http(order_tags)

    async def _get(*a):
        return {"data": [{"id": 41, "name": "Đơn Mới"}, {"id": 30, "name": "đơn cũ"}]}

    async def get_order(oid):
        return {"tags": order_tags}
    c._get, c.get_order = _get, get_order
    return c


def test_add_order_tag_keeps_other_tags():
    c = client([{"id": 43, "name": "đơn Test"}])
    asyncio.run(c.add_order_tag(1, "đơn mới"))
    assert c.http.sent == [{"tags": [43, 41]}]          # chỉ gửi trường tags
    c = client([{"id": 30, "name": "đơn cũ"}])
    asyncio.run(c.add_order_tag(1, "đơn cũ"))
    assert c.http.sent == []
    with pytest.raises(RuntimeError):
        asyncio.run(c.add_order_tag(1, "không có"))
