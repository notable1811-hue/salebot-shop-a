"""Review 9/12 — chủ shop duyệt mục 1, 3, 4, 7 (10/12)."""
import asyncio
import sqlite3

import pytest

from app import worker
from app.agent.tools import ToolContext, run_tool
from app.pancake.pos_api import PosClient, Variant, _misspelled, _thai_numbers
from app.store import db
from tests.fixtures import SM, FakePos, catalog


# ---- Mục 1: "100%" không phải giá ----
@pytest.mark.parametrize("text, nums", [("สินค้าเหมือนภาพ 100%", []), ("ตรงปก 100 % ค่ะ", []), ("แท้ 100เปอร์เซ็นต์", []),
                                        ("1000%", []), ("1150 + freeship", ["1150"]), ("2 ตัว 1,400 บาท", ["1,400"]),
                                        ("ตรงปก 100% ราคา 799", ["799"])])
def test_percent_is_not_a_price(text, nums):
    assert worker._PRICE_NUM.findall(text) == nums


# ---- Mục 3: khách đã có đơn ở shop mình hay chưa ----
def test_has_shop_order(monkeypatch):
    c = sqlite3.connect(":memory:")
    c.executescript(db.SCHEMA)
    monkeypatch.setattr(worker, "_conn", c)
    page = [{"from": {"id": "PG"}, "message": "<div>รับออเดอร์เรียบร้อยแล้วค่ะ ✅</div>"}]
    other = [{"from": {"id": "c"}, "message": "คำสั่งซื้อของคุณ"}, {"from": {"id": "PG"}, "message": "สวัสดีค่ะ"}]
    assert worker.has_shop_order(page, "PG", "x") and not worker.has_shop_order(other, "PG", "x")
    c.execute("INSERT INTO orders (conv_id, at, total, mode) VALUES ('x', '2026-12-01', 1, 'live')")
    assert worker.has_shop_order(other, "PG", "x")


# ---- Mục 4: ตำบล ----
YALA = ["ตาเซะ/ Tase", "ท่าสาป/ Tha Sap", "บุดี/ Budi", "เปาะเส้ง/ Po Seng", "ยะลา/ Yala", "ลำใหม่/ Lam Mai",
        "สะเตง/ Sateng", "สะเตงนอก/ Sateng Nok", "หน้าถ้ำ/ Na Tham"]


class Geo(PosClient):
    def __init__(self):
        pass

    async def _geo_list(self, path, params):
        if path == "provinces":
            return [{"id": "y", "name": "ยะลา/ Yala"}, {"id": "b", "name": "กรุงเทพมหานคร/ Bangkok"}]
        if path == "districts":
            return {"y": [{"id": "my", "name": "เมืองยะลา/ Mueang Yala"}], "b": [{"id": "nj", "name": "หนองจอก"}]}[
                params["province_id"]]
        return {"my": [{"id": f"c{i}", "name": n, "postcode": [95000]} for i, n in enumerate(YALA)],
                "nj": [{"id": "k10", "name": "คลองสิบ", "postcode": [10530]},
                       {"id": "k12", "name": "คลองสิบสอง", "postcode": [10530]}]}[params["district_id"]]


def resolve(*a):
    return asyncio.run(Geo().resolve_address(*a))


def test_misspelled_subdistrict():
    r = resolve("ยะลา", "เมือง", "สะแคง", "95000")
    assert r["ok"] and r["matched"]["subdistrict"].startswith("สะเตง/")
    assert not resolve("ยะลา", "เมือง", "สะแคง", "95110")["ok"]      # sai mã bưu điện → không đoán
    assert not resolve("ยะลา", "เมือง", "สะแคง", "")["ok"]
    assert not resolve("ยะลา", "เมือง", "สถานี", "95000")["ok"]


def test_two_similar_subdistricts_not_guessed():
    items = [{"name": "บางแค", "postcode": [1]}, {"name": "บางแก", "postcode": [1]}]
    assert _misspelled(items, "บางแด", "1", {}) == []


def test_number_subdistrict():
    assert resolve("กรุงเทพ", "หนองจอก", "คลอง12", "10530")["commune_id"] == "k12"
    assert resolve("กรุงเทพ", "หนองจอก", "คลอง 10", "10530")["commune_id"] == "k10"
    assert _thai_numbers("คลอง11") == "คลองสิบเอ็ด" and _thai_numbers("คลอง2") == "คลองสอง"


class NoTambon(FakePos):
    async def resolve_address(self, *a):
        return {"ok": False, "error": "subdistrict_not_found"}


ARGS = {"customer_name": "ก ข", "phone": "0810000001", "address_detail": "1", "subdistrict": "สถานี", "district": "b",
        "province": "ยะลา", "postcode": "95000", "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 1}],
        "discount_level": 0}


def test_ask_subdistrict_once_then_handoff():
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=NoTambon(), mode="live")
    out = asyncio.run(run_tool(c, "create_order", ARGS))
    assert out["next_step"] == "ask_subdistrict_once" and not c.address_failed
    c.subdistrict_asked = True
    out = asyncio.run(run_tool(c, "create_order", ARGS))
    assert "handoff_to_sale" in out["instruction"] and c.address_failed


def test_subdistrict_asked_from_drafts(monkeypatch):
    rows = [('[{"output": {"next_step": "ask_subdistrict_once"}}]', "khách nhắn thêm lúc bot soạn → bỏ, soạn lại")]
    monkeypatch.setattr(worker, "_drafts", lambda *a: rows)
    assert not worker.subdistrict_asked("c")      # câu chưa gửi khách thì chưa tính là đã hỏi
    rows[0] = (rows[0][0], "")
    assert worker.subdistrict_asked("c")


# ---- Mục 7: ngày giao khi chưa biết size ----
def _faster(size, stock):
    class P(FakePos):
        async def variants(self, ma_sp):
            return [Variant(f"{SM}-{c}-{s}", "i", c, s, 699.0, 0, n) for (c, s), n in stock.items()]
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=P())
    return asyncio.run(run_tool(c, "faster_options", {"code": SM, "size": size}))


MIXED = {("GN", "M"): 2, ("GN", "L"): 0, ("BL", "M"): 0, ("BL", "L"): 0}


def test_days_not_stated_before_size():
    out = _faster(None, MIXED)
    assert out["days_depend_on_size"] and out["colors_where_days_depend_on_size"] == ["GN"]
    assert out["days_by_color_same_for_all_sizes"] == {"BL": "10–15"} and "options" not in out


def test_days_stated_when_size_known_or_same():
    assert _faster("M", MIXED)["options"][0]["color"] == "GN"
    same = {("GN", "M"): 2, ("GN", "L"): 1}
    assert len(_faster(None, same)["options"]) == 2
