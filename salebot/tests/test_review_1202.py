"""Review 2/12 (chủ shop duyệt): đơn bot vừa tạo → bot tự trả lời ngày nhận + ghi lời dặn giao hàng vào đơn;
khách từ chối rõ → gắn thẻ "không mua" (khách nhắn lại hỏi mua thì bot gỡ thẻ); shop chỉ nhận COD."""
import asyncio
import json

import pytest

from app import worker
from app.agent import prompt
from app.agent.tools import TOOLS, run_tool
from tests.fixtures import FakePos
from tests.test_review_1124c import ORDER
from tests.test_review_1125 import ctx


class NotePos(FakePos):
    def __init__(self):
        super().__init__()
        self.notes = []

    async def add_order_note(self, order_id, text):
        self.notes.append((order_id, text))
        return {"ok": True}


# ---- 1. Ngày nhận + ghi chú đơn ----
def test_order_action_keeps_delivery_dates():
    c = ctx(["ที่อยู่"], ctype="moi")
    r = asyncio.run(run_tool(c, "create_order", ORDER))
    assert r["ok"]
    d = next(a for a in c.actions if a["type"] == "create_order")["delivery"]
    assert d["days_min"] <= d["days_max"] and d["arrive_earliest"] and d["arrive_latest"]
    assert "stock_location" not in d   # không lộ kho


def test_note_on_order_created_this_turn():
    c = ctx(["ที่อยู่"], ctype="moi")
    c.pos = NotePos()
    asyncio.run(run_tool(c, "create_order", ORDER))
    r = asyncio.run(run_tool(c, "add_order_note", {"note": "ส่งวันเสาร์-อาทิตย์"}))
    assert r["ok"] and c.pos.notes == [(1, "Khách dặn: ส่งวันเสาร์-อาทิตย์")]
    assert not c.handed_off


def test_note_on_earlier_bot_order():
    c = ctx(["ถ้าเสาร์อาทิตย์อยู่บ้านทั้งวัน"], ctype="moi", bot_order_ids=["579882"])
    c.pos = NotePos()
    r = asyncio.run(run_tool(c, "add_order_note", {"note": "อยู่บ้านเสาร์-อาทิตย์และวันหยุด"}))
    assert r["ok"] and c.pos.notes == [("579882", "Khách dặn: อยู่บ้านเสาร์-อาทิตย์และวันหยุด")]
    assert any(a["type"] == "order_note" and "note" not in a for a in c.actions)


def test_note_without_bot_order_asks_handoff():
    c = ctx(["ส่งเสาร์นะ"], ctype="moi")
    c.pos = NotePos()
    r = asyncio.run(run_tool(c, "add_order_note", {"note": "ส่งวันเสาร์"}))
    assert not r["ok"] and "handoff_to_sale" in r["instruction"] and not c.pos.notes


def test_handoff_still_works_after_note():
    c = ctx(["x"], ctype="moi", bot_order_ids=["1"])
    c.pos = NotePos()
    asyncio.run(run_tool(c, "add_order_note", {"note": "โทรก่อนส่ง"}))
    asyncio.run(run_tool(c, "handoff_to_sale", {"reason": "ลูกค้าขอเปลี่ยนไซส์เป็น XL"}))
    assert c.handed_off   # ghi chú không bị hiểu nhầm là "create_order đã chuyển sale"


def test_bot_order_info_for_ai():
    row = ("2026-12-02T05:23:00+00:00", 640.0, json.dumps(["4S26JLAP1068-BL-Lx1"]), "579882",
           json.dumps({"days_min": 7, "days_max": 10, "arrive_earliest": "09/12", "arrive_latest": "12/12"}))
    info = worker.bot_order_info(row)
    assert info["expected_arrival"] == "09/12–12/12" and info["delivery_days_from_order_day"] == "7–10"
    assert info["ordered_at_bangkok"] == "02/12 12:23"
    old = worker.bot_order_info(("2026-12-02T05:23:00+00:00", 640.0, "[]", None, None))
    assert "expected_arrival" not in old


def test_prompt_and_tool():
    assert "add_order_note" in prompt.BASE and "expected_arrival" in prompt.BASE
    assert any(t["name"] == "add_order_note" for t in TOOLS)


# ---- 3. Thẻ "không mua" ----
@pytest.mark.parametrize("t", ["ไม่เอาคะแพงเกินไป", "ไม่รับค่ะ", "ขอผ่าน", "ไม่ต้องทักมามั่ว สนใจเดียวสั่งเอง",
                               "เดียวยังมัยเอาครับ", "ไว้โอกาสหน้านะคะ", "ไม่ค่ะ ขอบคุณนะคะ", "ไม่สนใจค่ะ",
                               "ไมชอบคับ", "ไม่ชอบค่ะ", "ไม่ชอบ", "ยังไม่ตัดสินใจซื้อก่อนค่ะ โอกาสหน้านะคะ"])
def test_clear_decline(t):
    assert worker.clear_decline([t])


@pytest.mark.parametrize("t", ["ไม่เอาสีดำ เอาสีขาว", "ไม่เอา 2 ตัว เอา 1", "ขอคิดดูก่อน", "ยังไม่พร้อมค่ะ", "ราคาแพงไป",
                               "เอาค่ะ", "ไม่รับสายเลย", "ไม่รับของ", "ok", ".",
                               "ไม่ชอบสีดำ เอาสีขาว", "ชอบค่ะ", "ไม่ชอบแขนยาว มีแขนสั้นไหม"])
def test_not_clear_decline(t):
    assert not worker.clear_decline([t])


def test_khong_mua_is_stop_tag():
    from app.logic import rules
    assert rules.stop_reason({"không mua"}) and worker.KHONG_MUA == "không mua"


# ---- 5. Chỉ COD ----
def test_cod_only_rule():
    assert "only takes cash on delivery" in prompt.BASE


# ---- Luồng xử lý thật (process) ----
from types import SimpleNamespace as NS  # noqa: E402

from app.store import db  # noqa: E402


def msg(i, frm, text, at):
    return {"id": str(i), "from": {"id": frm}, "message": f"<div>{text}</div>", "attachments": [], "inserted_at": at}


def _flow(monkeypatch, tmp_path, messages_list, tags=None, bot_tagged=False):
    out = {"acts": [], "agent": 0, "tag_calls": []}
    conn = db.connect(tmp_path)
    if tags:
        conn.execute("INSERT INTO conv_tags VALUES (?, ?, ?)", ("PG_c", json.dumps(tags), "2026-12-02T00:00:00"))
    if bot_tagged:
        conn.execute("INSERT INTO khong_mua VALUES (?, ?)", ("PG_c", "2026-12-01T00:00:00"))
    out["conn"] = conn

    async def messages(page, conv):
        return {"messages": messages_list}

    async def tag_ids(page):
        return {"Cần sale": 2, "không mua": 7, "Salebot phm": 3}

    async def run_agent(*a, **k):
        out["agent"] += 1
        return NS(messages=["ได้เลยครับ"], no_reply=False, cost_usd=0, tool_calls=[], error=None)

    async def live_execute(page, conv, result, c, streak=0):
        out["acts"] += c.actions

    async def safe_tag(page, conv, name, add):
        out["tag_calls"].append((name, add))
    monkeypatch.setattr(worker.sheet_store, "get", lambda: NS(
        page_active=lambda p: (True, "live"), page=lambda p: {"xung_ho_mac_dinh": "nam"}, rows=lambda t: [],
        policies=lambda: [], discount_rule=lambda t: {}))
    monkeypatch.setattr(worker.pages, "messages", messages)
    monkeypatch.setattr(worker.pages, "tag_ids", tag_ids)
    monkeypatch.setattr(worker.runner, "run_agent", run_agent)
    monkeypatch.setattr(worker, "_live_execute", live_execute)
    monkeypatch.setattr(worker, "_safe_tag", safe_tag)
    monkeypatch.setattr(worker, "_handled_upto", {})
    monkeypatch.setattr(worker, "_conn", conn)
    return out


def _khong_mua_rows(out):
    return out["conn"].execute("SELECT COUNT(*) FROM khong_mua").fetchone()[0]


def test_decline_adds_khong_mua(monkeypatch, tmp_path):
    out = _flow(monkeypatch, tmp_path, [msg(1, "PG", "ราคา 590 บาท", "2026-12-02T02:00:00"),
                              msg(2, "c", "ไม่เอาครับ", "2026-12-02T02:05:00")])
    asyncio.run(worker.process("PG", "PG_c"))
    assert any(a["type"] == "tags" and a["add"] == ["không mua"] for a in out["acts"])
    assert _khong_mua_rows(out) == 1


def test_question_no_khong_mua(monkeypatch, tmp_path):
    out = _flow(monkeypatch, tmp_path, [msg(1, "c", "ราคาเท่าไหร่", "2026-12-02T02:05:00")])
    asyncio.run(worker.process("PG", "PG_c"))
    assert out["agent"] == 1 and not any("không mua" in a.get("add", []) for a in out["acts"])


def test_bot_tag_lifted_when_customer_returns(monkeypatch, tmp_path):
    out = _flow(monkeypatch, tmp_path, [msg(1, "c", "ไม่เอาครับ", "2026-12-01T02:05:00"),
                              msg(2, "PG", "ได้เลยครับ", "2026-12-01T02:06:00"),
                              msg(3, "c", "ยังมีไซส์ XL ไหมครับ", "2026-12-02T02:05:00")], tags=[7], bot_tagged=True)
    asyncio.run(worker.process("PG", "PG_c"))
    assert ("không mua", False) in out["tag_calls"] and out["agent"] == 1 and _khong_mua_rows(out) == 0


def test_bot_tag_kept_on_goodbye(monkeypatch, tmp_path):
    out = _flow(monkeypatch, tmp_path, [msg(1, "c", "ไม่เอาครับ", "2026-12-02T02:05:00"),
                              msg(2, "PG", "ได้เลยครับ", "2026-12-02T02:06:00"),
                              msg(3, "c", "ครับ", "2026-12-02T02:07:00")], tags=[7], bot_tagged=True)
    asyncio.run(worker.process("PG", "PG_c"))
    assert out["tag_calls"] == [] and out["agent"] == 0


def test_staff_tag_still_stops(monkeypatch, tmp_path):
    out = _flow(monkeypatch, tmp_path, [msg(1, "c", "ยังมีไซส์ XL ไหมครับ", "2026-12-02T02:05:00")], tags=[7], bot_tagged=False)
    asyncio.run(worker.process("PG", "PG_c"))
    assert out["agent"] == 0 and out["tag_calls"] == []


# ---- 3/12: đơn chưa nhận kho khác JL không chặn lên đơn ----
from app.pancake.pos_api import is_own_warehouse  # noqa: E402
from tests import test_review_1124b as t24  # noqa: E402

JL_WH = "f4984d4c-d101-46ca-a994-ff6c2bb5526d"


@pytest.mark.parametrize("order,codes,want", [
    ({"warehouse_id": JL_WH}, ["4W26APAN435-BL-L"], True),
    ({"warehouse_info": {"name": "JYLY"}}, [], True),
    ({"warehouse_id": "other", "warehouse_info": {"name": "SPT"}}, ["4S26JLSM1589-BR-L"], True),
    ({"warehouse_id": "other", "warehouse_info": {"name": "BIG BOOM"}}, ["4W26APAN435-BL-L"], False),
    ({"warehouse_id": "other", "warehouse_info": {"name": "SPT"}}, ["4S26PTQA330-WH-M", "4S26FLX1-BL-M"], False),
    ({}, ["?"], True),   # không rõ kho → an toàn, coi như JL
])
def test_is_own_warehouse(order, codes, want):
    assert is_own_warehouse(order, codes) is want


class OtherWh(t24.Open):
    jl = False

    async def undelivered_orders(self, phone, days=90):
        return [{**o, "jl": self.jl} for o in await super().undelivered_orders(phone, days)]


def test_other_warehouse_unreceived_creates_order():
    pos = OtherWh()
    c = t24.ctx(pos)
    assert asyncio.run(run_tool(c, "create_order", t24.ARGS))["ok"] and pos.orders and not c.handed_off


def test_jl_warehouse_unreceived_still_hands_off():
    pos = OtherWh()
    pos.jl = True
    c = t24.ctx(pos)
    out = asyncio.run(run_tool(c, "create_order", t24.ARGS))
    assert not out["ok"] and not pos.orders and c.handed_off and "CHƯA NHẬN" in c.actions[-1]["note"]


# ---- 3/12: khách phàn nàn hàng đã nhận → chuyển sale; chủ shop 10/12: chỉ khi là đơn của shop mình ----
def test_prompt_past_order_complaint_handoff():
    assert "khách phàn nàn hàng đã nhận" in prompt.BASE and "customer_has_order_with_this_shop" in prompt.BASE
