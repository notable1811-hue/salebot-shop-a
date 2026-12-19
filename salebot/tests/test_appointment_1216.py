"""Khách hẹn chờ lương / đi xa về → bot lên đơn hẹn giao, báo nhóm Telegram (chủ shop duyệt 16/12)."""
import asyncio
from datetime import date, datetime, timedelta

from app import config, worker
from app.agent import prompt
from app.agent.tools import (MAX_APPOINTMENT_DAYS, TOOLS, ToolContext, appointment_note, ensure_hold,
                             parse_receive_date, run_tool)
from tests.fixtures import SM, FakePos, catalog

ARGS = {"items": [{"code": SM, "color": "GN", "size": "L", "qty": 1}], "customer_name": "สมชาย", "phone": "0812345678",
        "address_detail": "12 หมู่ 3", "subdistrict": "ก", "district": "ข", "province": "กรุงเทพมหานคร",
        "postcode": "10100", "discount_level": 0}


def today():
    return datetime.now(config.TZ).date()


def run(args, pos=None, mode="live", texts=None):
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=pos or FakePos(), mode=mode,
                    latest_texts=texts)
    out = asyncio.run(run_tool(c, "create_order", args))
    return c, out


def test_parse_receive_date():
    t = date(2026, 12, 16)
    assert parse_receive_date("2026-12-25", t) == date(2026, 12, 25)
    assert parse_receive_date("2569-12-25", t) == date(2026, 12, 25)   # năm Phật lịch
    assert parse_receive_date("25/12", t) == date(2026, 12, 25)
    assert parse_receive_date("05/01", t) == date(2027, 1, 5)
    assert parse_receive_date("hôm nào", t) is None and parse_receive_date("31/02", t) is None


def test_schema_has_fields_and_tool():
    co = next(t for t in TOOLS if t["name"] == "create_order")["input_schema"]["properties"]
    assert "receive_date" in co and "postpone_reason" in co
    assert any(t["name"] == "note_buy_later" for t in TOOLS)


def test_scheduled_order_holds_and_notes():
    pos = FakePos()
    rec = today() + timedelta(days=12)
    c, out = run({**ARGS, "receive_date": rec.isoformat(), "postpone_reason": "รอเงินเดือน"}, pos)
    act = next(a for a in c.actions if a["type"] == "create_order")
    ap = act["appointment"]
    assert out["ok"] and ap["receive"] == rec.isoformat() and "arrive around " + rec.strftime("%d/%m") in out["note"]
    assert act["payload"]["note"].startswith("HẸN GIAO: khách nhận ngày " + rec.strftime("%d/%m"))
    assert "รอเงินเดือน" in act["payload"]["note"]
    if ap["hold"]:   # kho đủ hàng → để trạng thái Mới (không xác nhận cho kho gửi ngay)
        assert act["pos_status"] in ("moi_hen_giao", "cho_hang")
        assert not getattr(pos, "statuses", []) or act["pos_status"] == "cho_hang"
    assert not c.handed_off


def test_too_far_not_created():
    pos = FakePos()
    c, out = run({**ARGS, "receive_date": (today() + timedelta(days=MAX_APPOINTMENT_DAYS + 1)).isoformat()}, pos)
    assert not out["ok"] and out["error"] == "appointment_too_far" and "KHÁCH HẸN XA" in out["instruction"]
    assert not any(a["type"] == "create_order" for a in c.actions)


def test_past_or_today_is_normal_order():
    c, out = run({**ARGS, "receive_date": today().isoformat()})
    act = next(a for a in c.actions if a["type"] == "create_order")
    assert out["ok"] and "appointment" not in act and not act["payload"]["note"].startswith("HẸN")


def test_unreadable_date_asks_again():
    _, out = run({**ARGS, "receive_date": "สิ้นเดือน"})
    assert not out["ok"] and out["error"] == "receive_date_unreadable"


def test_hold_words_do_not_hand_off_scheduled_order():
    rec = (today() + timedelta(days=14)).isoformat()
    c, out = run({**ARGS, "receive_date": rec, "postpone_reason": "รอเงินเดือน"},
                 texts=["ส่งต้นเดือนนะคะ รอเงินเดือนออก"])
    asyncio.run(ensure_hold(c))
    assert out["ok"] and not c.handed_off and not any(a["type"] == "handoff" for a in c.actions)


def test_normal_order_with_hold_words_still_hands_off():
    c, out = run(ARGS, texts=["ยังไม่ต้องส่งนะคะ"])
    asyncio.run(ensure_hold(c))
    assert out["ok"] and c.handed_off


def test_note_text():
    ap = {"receive": "2026-12-25", "ship_by": "2026-12-20", "hold": True, "reason": "รอเงินเดือน",
          "days_min": 3, "days_max": 5}
    assert appointment_note(ap) == ("HẸN GIAO: khách nhận ngày 25/12 – lý do: รอเงินเดือน – GIỮ ĐƠN, kho gửi khoảng "
                                    "ngày 20/12 (hàng đi 3–5 ngày)")
    assert "gửi ngay là kịp" in appointment_note({**ap, "hold": False, "reason": ""})


class _Ctx:
    def __init__(self, ap):
        self.actions = [{"type": "create_order", "delivery": {"days_min": 3, "days_max": 5}, "appointment": ap}]


def test_delivery_line_uses_receive_date():
    ap = {"receive": "2026-12-25"}
    out = worker.with_delivery_line(_Ctx(ap), ["รับออเดอร์เรียบร้อยแล้วค่ะ"], "nu")
    assert out[0].endswith("🚚 ร้านจะจัดส่งให้ได้รับประมาณวันที่ 25/12 ชำระเงินตอนรับสินค้าค่ะ")
    assert "25/12" in worker.with_delivery_line(_Ctx(ap), ["Order placed."], "nu", english=True)[0]


def test_buy_later_tool_records_once():
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=FakePos(), mode="live")
    args = {"date": "2026-12-25", "reason": "รอเงินเดือน", "wanted": "SM สีเขียว L"}
    asyncio.run(run_tool(c, "note_buy_later", args))
    asyncio.run(run_tool(c, "note_buy_later", args))
    acts = [a for a in c.actions if a["type"] == "buy_later"]
    assert len(acts) == 1 and acts[0]["date"] == "2026-12-25" and not c.handed_off
    _, other = worker._summarize_actions(c.actions)
    assert "HẸN MUA ngày 25/12" in other


def test_report_buy_later_and_appointment(monkeypatch):
    sent, notes, tags = [], [], []

    async def fake_alert(page_id, conv_id, title, reason, thai="", extra=""):
        sent.append((title, reason))

    async def fake_note(page_id, conv_id, text):
        notes.append(text)

    class Pages:
        async def resolve_tag(self, page_id, name):
            return None   # page chưa có thẻ "HẸN MUA" → không gắn, không lỗi

        async def set_tag(self, *a):
            tags.append(a)
    monkeypatch.setattr(worker, "sale_alert", fake_alert)
    monkeypatch.setattr(worker, "_safe_note", fake_note)
    monkeypatch.setattr(worker, "pages", Pages())
    asyncio.run(worker.report_buy_later("p", "c", {"date": "2026-12-25", "reason": "รอเงินเดือน", "wanted": ""}))
    assert sent[0][0].startswith("📅 KHÁCH HẸN MUA") and "25/12" in notes[0] and not tags
    o = {"pos_result": {"id": 77}, "total_baht": 599, "pos_status": "moi_hen_giao",
         "appointment": {"receive": "2026-12-25", "ship_by": "2026-12-20", "hold": True, "reason": "x",
                         "days_min": 3, "days_max": 5}}
    asyncio.run(worker.report_appointment("p", "c", o))
    assert "GIỮ ĐƠN" in sent[1][0] and "Đơn 77" in sent[1][1] and "trạng thái MỚI" in sent[1][1]


def test_prompt_has_rule():
    text = open(prompt.__file__, encoding="utf-8").read()
    assert "note_buy_later" in text and "receive_date" in text
