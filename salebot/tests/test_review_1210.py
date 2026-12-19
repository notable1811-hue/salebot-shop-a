"""Review 10/12 (chủ shop duyệt mục 1, 2, 3): không quên đơn đang lên, ưu đãi khi chê giá, thẻ "không mua"."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app import worker
from app.agent import tools
from app.agent.tools import ToolContext, run_tool
from tests.fixtures import FakePos, catalog

ARGS = {"customer_name": "ก", "phone": "0810000001", "address_detail": "1", "subdistrict": "a", "district": "b",
        "province": "กรุงเทพมหานคร", "postcode": "10200",
        "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 1}], "discount_level": 0}
WHY = ("page", "เข้าใจเลยค่ะ ที่ว่าราคาสูง หมายถึงงบยังไม่ถึง เทียบกับร้านอื่น หรือค่าส่งคะ")


# ---- Mục 1 ----
def _webhook(conv="PG_c"):
    return {"page_id": "PG", "event_type": "messaging",
            "data": {"conversation": {"id": conv, "type": "INBOX"},
                     "message": {"id": "m", "message": "ไซส์ L", "from": {"id": "cust"}}}}


def test_new_message_does_not_cancel_order_turn(monkeypatch):
    """Khách nhắn thêm lúc đang lên đơn: lượt lên đơn làm xong, tin mới chờ lượt sau; tin thứ 3 huỷ lượt chờ."""
    log = []
    monkeypatch.setattr(worker.config, "DEBOUNCE_SECONDS", 0)

    async def ready():
        pass

    async def main():
        first = asyncio.Event()

        async def process(page_id, conv_id):
            if not log:
                worker._ordering[conv_id] = asyncio.current_task()
                worker._handled_prev[conv_id], worker._handled_upto[conv_id] = None, "moc"
                log.append("post")
                first.set()
                await asyncio.sleep(0.05)
                log.append("đơn xong")
            else:
                log.append("lượt sau")
        monkeypatch.setattr(worker, "wait_ready", ready)
        monkeypatch.setattr(worker, "process", process)
        worker._timers["PG_c"] = t1 = asyncio.create_task(worker._debounced("PG", "PG_c"))
        await first.wait()
        for _ in range(2):   # đúng như đoạn nhận webhook
            old = worker._timers["PG_c"]
            if not old.done() and worker._ordering.get("PG_c") is not old:
                old.cancel()
            worker._timers["PG_c"] = asyncio.create_task(worker._debounced("PG", "PG_c"))
            await asyncio.sleep(0.01)
        assert worker._handled_upto["PG_c"] == "moc"     # lượt chờ bị huỷ không được xoá mốc của lượt lên đơn
        await t1
        await worker._timers["PG_c"]
    try:
        asyncio.run(main())
        assert log == ["post", "đơn xong", "lượt sau"] and "PG_c" not in worker._ordering
    finally:
        for d in (worker._timers, worker._handled_prev, worker._handled_upto, worker._ordering):
            d.pop("PG_c", None)
        worker._locks.pop("PG_c", None)


class Pos(FakePos):
    def __init__(self, old):
        super().__init__()
        self.old = old

    async def undelivered_orders(self, phone, days=90):
        return self.old


def old_order(minutes=2, **k):
    at = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()[:19]
    return {"id": 593592, "date": at[:10], "at": at, "status": "mới", "cod_baht": 640, "conversation_id": "c",
            "items": "x", "note": "Salebot | tổng 640฿", "skus": SIG, "jl": True, **k}


def _order(pos, **k):
    calls = []
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=pos, mode="live",
                    order_tag="Đơn Mới", on_order_start=lambda: calls.append("start"),
                    save_order=lambda o: calls.append(o["pos_result"]["id"]), **k)
    return asyncio.run(run_tool(c, "create_order", ARGS)), c, calls


SIG = None
_out, _c, _ = _order(FakePos())
SIG = _c.actions[-1]["signature"]


def test_order_hooks_called():
    out, c, calls = _order(FakePos())
    assert out["ok"] and calls == ["start", 1]


def test_lost_own_order_is_adopted():
    pos = Pos([old_order()])
    out, c, calls = _order(pos)
    assert out["ok"] and pos.orders == [] and calls[-1] == 593592 and pos.tags == [(593592, "Đơn Mới")]
    assert not c.handed_off and pos.statuses[0][0] == 593592


@pytest.mark.parametrize("k", [{"minutes": 45}, {"conversation_id": "khac"}, {"note": "sale lên"},
                               {"status": "đang giao"}])
def test_other_old_order_still_hands_off(k):
    out, c, _ = _order(Pos([old_order(**k)]))
    assert out["error"] == "handed_to_sale" and c.handed_off


def test_other_old_order_different_item_creates_new_order():
    """Master Sale #7 (17/12): đơn cũ chưa nhận là món khác → không chuyển sale nữa, lên đơn mới (không nhận vơ đơn cũ)."""
    pos = Pos([old_order(skus=["khac"])])
    out, c, _ = _order(pos)
    assert out["ok"] and pos.orders and not c.handed_off


def test_save_error_does_not_fail_order():
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=FakePos(), mode="live",
                    save_order=lambda o: 1 / 0)
    assert asyncio.run(run_tool(c, "create_order", ARGS))["ok"]


# ---- Mục 2 ----
def ctx(ctype, text, chat=(), **k):
    return ToolContext(page_id="p", conv_id="c", customer_type=ctype, catalog=catalog(), pos=FakePos(),
                       latest_texts=[text], chat=[*chat, ("khach", text)], **k)


@pytest.mark.parametrize("t", ["แพงจัง", "ราคาสูง", "เกินงบค่ะ", "สู้ราคาไม่ไหวครับ", "งบน้อยครับ", "ราคาค่อนข้างแรง"])
def test_returning_customer_gets_percent_at_once(t):
    assert tools.must_offer_discount(ctx("cu", t)) and not tools.must_offer_discount(ctx("moi", t))


@pytest.mark.parametrize("t", ["งบค่ะ", "เรื่องงบค่ะ", "ครับเขาถูกก่วาส่งฟรีด้วย", "ราคาแรงไปครับ", "ค่าส่งครับ", "เทียบกับร้านอื่น"])
def test_answer_to_why_gets_offer(t):
    for ctype in ("moi", "cu"):
        assert tools.must_offer_discount(ctx(ctype, t, [WHY]))
    assert tools.allowed_discount(ctx("moi", t, [WHY])) == 1


@pytest.mark.parametrize("t", ["มีค่าส่งไม่เอาครับ", "1ตัวส่งฟรีได้ไหมค่ะ"])
def test_shipping_demand_gets_offer(t):
    assert tools.must_offer_discount(ctx("moi", t)) and tools.must_offer_discount(ctx("cu", t))


@pytest.mark.parametrize("t", ["เก็บเงินปลายทางไหม", "สีดำค่ะ", "ราคาเท่าไหร่", "ค่าส่งเท่าไหร่คะ", "แพงไหมคะ",
                               "เจริญ 9 หมู่1 ต.บ่อถ้ำ จ.กำแพงเพชร 62140 โทร 0812345678",
                               "สมใจ แพงครับ 0812345678", "ไม่เอาแล้วค่ะ", "กทางร้านมีบริการจัดส่งฟรีมั้ยคะ ?"])
def test_no_offer(t):
    for ctype in ("moi", "cu"):
        assert not tools.must_offer_discount(ctx(ctype, t, [WHY]))


def test_new_customer_offer_applied_by_code_once():
    c = ctx("moi", "งบค่ะ", [WHY])
    out = asyncio.run(run_tool(c, "quote_price", {"items": [{"code": "PL727", "qty": 1}], "discount_level": 0,
                                                 "customer_offer_baht": None}))
    assert out["total_baht"] == 590 and "discount_applied_by_system" in out and c.system_discounts
    calls = [{"tool": "quote_price", "output": out}]
    assert tools.reply_problem(c, "2 ตัว 1,100 บาท", [], 0) and tools.reply_problem(c, "590 บาท", calls, 0) is None
    done = ctx("moi", "งบค่ะ", [WHY], granted_discounts=[{"discount_level": 1, "lines": []}])
    assert not tools.must_offer_discount(done)


@pytest.mark.parametrize("t", ["จ.กำแพงเพชร", "แพงไหม SM2261", "ต.กำแพงแสน"])
def test_place_name_is_not_objection(t):
    assert not tools.price_objection([t])


# ---- Mục 3 ----
@pytest.mark.parametrize("t", ["มีค่าส่งไม่เอาครับ", "ไม่เอาค่ะราคาสูง", "ยังไม่เอา ตังไม่พอราคาค่อนค่างแรงด้วยค่ะ", "แพงค่ะ ไม่ซื้อค่ะ"])
def test_price_decline_not_tagged(t):
    assert worker.clear_decline([t]) and worker.price_decline([t])


@pytest.mark.parametrize("t", ["ไม่เอาแล้วครับ", "ยังไม่รับค่ะ", "แพงไป อย่าทักมาอีก", "ไม่สนใจแล้ว แพงจัง", "ขอผ่านก่อน"])
def test_real_decline_still_tagged(t):
    assert worker.clear_decline([t]) and not worker.price_decline([t])


def test_invisible_characters():
    assert worker.clear_decline(["ไม่​สนใจ​แล้ว​ครับ​"])


@pytest.mark.parametrize("t", ["ลำคาน", "ไม่สั่งอะรัยแล้วเบื่อ", "ไม่สั่งค่ะ ภายหลังก็ไม่สั่งค่ะ แพงเวอร์", "ยังไม่ขอสั่งสินค้านะครับ",
                               "คุณน้อง", "ครับผม", "กรันาแย่าสงขอมามา", "ยังไม่ม้นย", "ไม่​สนใจ​แล้ว", "ขอบคุณครับ"])
def test_keeps_khong_mua(t):
    assert not worker.wants_to_buy([t])


@pytest.mark.parametrize("t", ["ขอดูแบบเสื้อลูกไม้สีชมพูหน่อยค่ะ", "300 ขายมั้ย ตื้อเก่ง", "สนใจค่ะ", "รับ 1 ตัว", "ราคา", "VE074",
                               "เอาสีดำ XL", "มีไซส์ใหญ่ไหม", "ของยังไม่ได้เลย", "ตัวละกี่บาท"])
def test_removes_khong_mua(t):
    assert worker.wants_to_buy([t])


def test_new_photo():
    m = [{"from": {"id": "c"}, "inserted_at": "2026-12-10T10:00:00", "attachments": [{"type": "photo"}]}]
    assert worker.new_photo(m, "PG", None)
    assert not worker.new_photo([{**m[0], "from": {"id": "PG"}}], "PG", None)
