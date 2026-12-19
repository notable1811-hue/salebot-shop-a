"""Chủ shop 4/12: lên đơn mỗi cái 1 dòng (A x2 → A x1, A x1), như sale lên đơn tay."""
from app.pancake.pos_api import build_order_payload, spread_discount

GEO = {"province_id": "p", "district_id": "d", "commune_id": "c", "postcode": "10110"}


def _payload(lines):
    return build_order_payload(name="A", phone="0812345678", address="x", geo=GEO, lines=lines, ship_fee=0,
                               discount=0, note="", page_id="PG", conversation_id="PG_c")


def test_same_color_qty_split_into_lines():
    items = _payload([{"pos_id": "v1", "qty": 3}])["items"]
    assert items == [{"variation_id": "v1", "quantity": 1}] * 3


def test_mixed_lines_keep_order():
    items = _payload([{"pos_id": "v1", "qty": 2}, {"pos_id": "v2", "qty": 1}])["items"]
    assert [i["variation_id"] for i in items] == ["v1", "v1", "v2"] and all(i["quantity"] == 1 for i in items)


def test_cod_fix_works_on_single_lines():
    # 3 dòng x1 giá 699, POS thu 2097 mà báo khách 1800 → trừ 297 vào các dòng, tổng đúng
    items = [{"id": k, "variation_id": "v1", "quantity": 1, "variation_info": {"retail_price": 69900}} for k in range(3)]
    out = spread_discount(items, 29700)
    assert out and sum(i["total_discount"] for i in out) == 29700
