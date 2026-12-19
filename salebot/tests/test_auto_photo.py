"""Review 24/11 (GAM): AI báo giá mà quên ảnh → hệ thống tự thêm ảnh tổng hợp."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from app import worker
from app.agent.tools import ToolContext

PRICE = "ราคา 649 บาท ค่าส่ง 40 บาทค่ะ ชอบสีไหนคะ"
P = NS(ma_sp="3S26JLSM1551", short="SM1551", ten_mau={"BL": "ดำ", "WH": "ขาว"}, mau_ban=[])
Q = NS(ma_sp="X2", short="X2", ten_mau={}, mau_ban=[])


def cust(t):
    return {"from": {"id": "c"}, "message": t}


def page(t="", photo=False):
    return {"from": {"id": "PG"}, "message": t, "attachments": [{"type": "photo"}] if photo else []}


def _ctx(**kw):
    cat = NS(get={"SM1551": P, P.ma_sp: P, "X2": Q}.get)
    return ToolContext(page_id="PG", conv_id="C", customer_type="moi", catalog=cat, pos=None, **kw)


def _res(text=PRICE, codes=("SM1551",)):
    return NS(no_reply=not text, messages=[text] if text else [],
              tool_calls=[{"tool": "get_product", "input": {"code": c}, "output": {}} for c in codes])


def _add(monkeypatch, ctx=None, res=None, msgs=None, sent=("colors_overview",), boom=False, empty=False):
    ctx = ctx or _ctx()

    async def tool(ctx, name, args):
        if boom:
            raise RuntimeError("lỗi")
        if args["kind"] not in sent:
            return {"sent": False}
        ctx.actions.append({"type": "send_images", "images": [] if empty else [args["kind"]]})
        return {"sent": True}
    monkeypatch.setattr(worker, "run_tool", tool)
    ok = asyncio.run(worker.add_forgotten_photo(ctx, res or _res(), msgs or [cust("ราคาเท่าไรคะมีไซส์อะไรคะ")], "PG"))
    return ok, [a["images"] for a in ctx.actions if a["type"] == "send_images"]


def test_adds_combined_photo(monkeypatch):
    assert _add(monkeypatch) == (True, [["colors_overview"]])


def test_falls_back_to_product_photo(monkeypatch):
    assert _add(monkeypatch, sent=("product",)) == (True, [["product"]])


@pytest.mark.parametrize("kw", [
    {"sent": ()}, {"boom": True}, {"empty": True},                       # không có ảnh / lỗi: vẫn gửi chữ
    {"res": _res("ชอบสีไหนคะ")}, {"res": _res("")},                       # không báo giá / im lặng
    {"res": _res(codes=())}, {"res": _res(codes=("SM1551", "X2"))},      # không rõ / nhiều mã
    {"msgs": [cust("ราคา"), page(photo=True), cust("ราคาเท่าไร")]},       # đã có ảnh
    {"msgs": [cust("เอาสีดำ"), page("ไซส์อะไรคะ"), cust("ไซส์ L ราคา")]},  # đã chọn màu + size
    {"msgs": [cust("อย่างละตัว ไซส์ M")]},
])
def test_not_added(monkeypatch, kw):
    assert _add(monkeypatch, **kw) == (False, [])


@pytest.mark.parametrize("kw", [{"handed_off": True}, {"order_done": True}, {"actions": [{"type": "handoff"}]}])
def test_not_added_after_handoff_or_order(monkeypatch, kw):
    assert _add(monkeypatch, ctx=_ctx(**kw)) == (False, [])


def test_ai_already_sent_photo(monkeypatch):
    ctx = _ctx(actions=[{"type": "send_images", "images": ["a"]}])
    assert _add(monkeypatch, ctx=ctx) == (False, [["a"]])


def test_color_only_still_gets_photo(monkeypatch):
    assert _add(monkeypatch, msgs=[cust("สีดำราคาเท่าไร")])[0]


def _at(m, ts):
    return {**m, "inserted_at": ts}


CLICK = {"from": {"id": "PG"}, "message": "", "attachments": [{"type": "ad_click"}]}


def test_old_photo_does_not_block(monkeypatch):   # K-Son นวพล 24/11
    ms = [_at(page(photo=True), "2026-11-22T12:43:52"), _at(cust("สีดำ ไซส์ L"), "2026-11-22T12:44:00"),
          _at(CLICK, "2026-11-24T15:07:40"), _at(cust("ราคา"), "2026-11-24T15:07:44")]
    assert _add(monkeypatch, msgs=ms)[0]


def test_photo_before_new_ad_click_does_not_block(monkeypatch):
    ms = [_at(page(photo=True), "2026-11-24T09:00:00"), _at(CLICK, "2026-11-24T15:07:40"),
          _at(cust("ราคา"), "2026-11-24T15:07:44")]
    assert _add(monkeypatch, msgs=ms)[0]


@pytest.mark.parametrize("first", [CLICK, cust("สวัสดี")])
def test_recent_photo_blocks(monkeypatch, first):
    ms = [_at(first, "2026-11-24T15:00:00"), _at(page(photo=True), "2026-11-24T15:01:00"),
          _at(cust("ราคา"), "2026-11-24T15:07:44")]
    assert not _add(monkeypatch, msgs=ms)[0]
