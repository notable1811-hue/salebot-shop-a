"""Review 24/11 (K-Son): địa chỉ trong ảnh lượt trước; khách còn đơn chưa nhận → ghi chú + chuyển sale."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx

from app import worker
from app.agent import prompt
from app.agent.tools import ToolContext, run_tool
from app.pancake.pos_api import PosClient
from tests.fixtures import FakePos, catalog

NOW = datetime.now(timezone.utc)


def msg(who, minutes_ago, *urls):
    return {"from": {"id": who}, "inserted_at": (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S"),
            "attachments": [{"type": "photo", "url": u} for u in urls]}


def test_earlier_images_only_customer_24h_not_current():
    ms = [msg("c", 60 * 30, "old"), msg("p", 10, "shop"), msg("c", 5, "bl", "gn"), msg("c", 4, "addr"), msg("c", 0, "new")]
    assert worker.earlier_customer_images(ms, "p", ["new"]) == ["bl", "gn", "addr"]
    many = [msg("c", 9 - i, f"u{i}") for i in range(9)]
    assert worker.earlier_customer_images(many, "p", []) == ["u5", "u6", "u7", "u8"]
    assert worker.earlier_customer_images([], "p", []) == []


def test_undelivered_orders_filters():
    def o(i, st, phone, days=1):
        return {"id": i, "status": st, "bill_phone_number": phone, "cod": 120000, "conversation_id": "x", "items": [],
                "inserted_at": (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.%f")}
    data = [o(1, 2, "0920000003", 60), o(2, 3, "0920000003"), o(3, 6, "0920000003"), o(4, 11, "+66920000003"),
            o(5, 11, "0111111111"), o(6, 5, "0920000003", 200), o(7, 5, "0920000003", 3)]
    p = PosClient(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": data}))))
    out = asyncio.run(p.undelivered_orders("0920000003"))
    assert [x["id"] for x in out] == [4, 7, 1] and out[0]["cod_baht"] == 1200


ARGS = {"customer_name": "สมปอง", "phone": "092-000-0003", "address_detail": "99/9", "subdistrict": "a", "district": "b",
        "province": "กรุงเทพมหานคร", "postcode": "10200",
        "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 1}], "discount_level": 0}


class Open(FakePos):
    conv = "other"

    async def undelivered_orders(self, phone, days=90):
        assert phone == "0920000003"
        return [{"id": 456125, "date": "2026-09-17", "at": NOW.isoformat()[:19], "status": "đang giao",
                 "cod_baht": 1599.0, "conversation_id": self.conv, "items": "X"}]


def ctx(pos, prev=()):
    return ToolContext(page_id="p", conv_id="c", customer_type="cu", catalog=catalog(), pos=pos, mode="live",
                       previous_orders=list(prev))


def test_undelivered_order_hands_off_with_note():
    pos = Open()
    c = ctx(pos)
    out = asyncio.run(run_tool(c, "create_order", ARGS))
    assert not out["ok"] and not pos.orders and c.handed_off
    a = c.actions[-1]
    assert a["type"] == "handoff" and a["notify_customer"] and "456125" in a["note"] and "99/9" in a["note"]
    asyncio.run(run_tool(c, "create_order", ARGS))
    asyncio.run(run_tool(c, "handoff_to_sale", {"reason": "khách còn đơn cũ"}))
    assert not pos.orders and len([x for x in c.actions if x["type"] == "handoff"]) == 1


def test_own_order_just_created_does_not_block_add_on():
    pos = Open()
    pos.conv = "c"
    assert asyncio.run(run_tool(ctx(pos, [["OTHERx1"]]), "create_order", ARGS))["ok"]
    assert not asyncio.run(run_tool(ctx(pos), "create_order", ARGS))["ok"]


def test_pos_lookup_error_does_not_block():
    class Boom(FakePos):
        async def undelivered_orders(self, *a, **k):
            raise httpx.ConnectError("x")
    assert asyncio.run(run_tool(ctx(Boom()), "create_order", ARGS))["ok"]


def test_live_execute_writes_note(monkeypatch):
    seen = {"notes": [], "alerts": [], "sent": []}

    async def messages(page, conv):
        return {"customers": [{"id": "cust1"}]}

    async def add_note(page, cust, text):
        seen["notes"].append((cust, text))

    async def sale_alert(page, conv, title, reason, *a, **k):
        seen["alerts"].append(title)

    async def send(page, conv, text):
        seen["sent"].append(text)

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(worker.pages, "messages", messages)
    monkeypatch.setattr(worker.pages, "add_note", add_note)
    monkeypatch.setattr(worker, "sale_alert", sale_alert)
    monkeypatch.setattr(worker, "_send_with_retry", send)
    monkeypatch.setattr(worker, "_safe_tag", noop)
    monkeypatch.setattr(worker, "_safe_unread", noop)
    c = ctx(Open())
    asyncio.run(run_tool(c, "create_order", ARGS))

    class R:
        messages = ["ได้รับข้อมูลครบแล้วครับ"]
    asyncio.run(worker._live_execute("p", "c", R(), c))
    assert seen["notes"][0][0] == "cust1" and "456125" in seen["notes"][0][1]
    assert "CHƯA NHẬN" in seen["alerts"][0] and len(seen["sent"]) == 1


def test_prompt_rules():
    text = open(prompt.__file__, encoding="utf8").read()
    assert "พร้อมโอน" in text and "EARLIER" in text
