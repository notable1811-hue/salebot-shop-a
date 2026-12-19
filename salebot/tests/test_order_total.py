"""24/11 đơn 570173: POS bỏ qua total_discount → COD phải được đọc lại và sửa đúng giá đã báo khách."""
import asyncio
import json

import httpx

from app.agent.tools import ToolContext, run_tool
from app.pancake import pos_api
from app.pancake.pos_api import PosClient, spread_discount
from tests.fixtures import FakePos, catalog


pos_api._TOTAL_WAIT = 0


def item(i, qty, price, disc=0):
    return {"id": i, "variation_id": f"v{i}", "product_id": "p", "quantity": qty, "total_discount": disc,
            "variation_info": {"retail_price": price}}


def client(items, ignore_put=False):
    puts = []

    def h(req):
        if req.method == "PUT":
            b = json.loads(req.content)
            puts.append(b)
            if not ignore_put:
                for x, y in zip(items, b["items"]):
                    x["total_discount"] = y["total_discount"]
        cod = sum(x["quantity"] * x["variation_info"]["retail_price"] - x["total_discount"] for x in items)
        return httpx.Response(200, json={"data": {"cod": cod, "items": items}})
    return PosClient(httpx.AsyncClient(transport=httpx.MockTransport(h))), puts


def test_fix_total_case():
    p, puts = client([item(k, 1, 70000) for k in range(4)])
    assert asyncio.run(p.fix_total(1, 2700)) == {"ok": True, "cod_baht": 2700.0, "fixed": True}
    assert [x["total_discount"] for x in puts[0]["items"]] == [2500] * 4


def test_already_right_or_lower_is_not_touched():
    p, puts = client([item(1, 2, 59000, 8000)])
    assert asyncio.run(p.fix_total(1, 1100))["ok"] and not puts
    p, puts = client([item(1, 1, 59000)])
    assert not asyncio.run(p.fix_total(1, 640))["ok"] and not puts


def test_still_wrong_is_reported():
    p, _ = client([item(1, 1, 59000), item(2, 1, 59000)], ignore_put=True)
    assert asyncio.run(p.fix_total(1, 1100)) == {"ok": False, "cod_baht": 1180.0, "fixed": True}


def test_spread_keeps_existing_discount_and_exact_sum():
    out = spread_discount([item(1, 2, 59000, 8000), item(2, 1, 59000)], 10000)
    assert sum(x["total_discount"] for x in out) == 18000 and out[0]["total_discount"] >= 8000
    assert spread_discount([item(1, 3, 59000)], 10000) is None
    assert spread_discount([item(1, 1, 5000)], 10000) is None


ARGS = {"customer_name": "ก", "phone": "0810000001", "address_detail": "1", "subdistrict": "a", "district": "b",
        "province": "กรุงเทพมหานคร", "postcode": "10200",
        "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 1}], "discount_level": 0}


def order(pos):
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=pos, mode="live")
    return asyncio.run(run_tool(c, "create_order", ARGS)), c.actions[-1]


def test_create_order_warns_but_order_still_ok():
    class Off(FakePos):
        async def fix_total(self, *a):
            return {"ok": False, "cod_baht": 999.0, "fixed": True}

    class Boom(FakePos):
        async def fix_total(self, *a):
            raise RuntimeError

    for pos in (Off(), Boom()):
        out, a = order(pos)
        assert out["ok"] and "COD" in a["total_warning"] and len(pos.orders) == 1 and pos.statuses
    assert "total_warning" not in order(FakePos())[1]
