"""Review 24/11 (Wanwan เพ็ญศิริ): link ảnh Facebook bị AI từ chối → bot tự tải ảnh; vẫn lỗi → chuyển sale."""
import asyncio
import base64
import io
from types import SimpleNamespace as NS

import anthropic
import httpx
import pytest
from PIL import Image

from app import worker


def _png(size=(3000, 1000), mode="RGBA"):
    b = io.BytesIO()
    Image.new(mode, size).save(b, "PNG")
    return b.getvalue()


def _http(monkeypatch, handler):
    monkeypatch.setattr(worker.pages, "http", httpx.AsyncClient(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("mode", ["RGBA", "RGB", "P", "L"])
def test_image_sent_as_small_jpeg(monkeypatch, mode):
    _http(monkeypatch, lambda r: httpx.Response(200, content=_png(mode=mode)))
    src = asyncio.run(worker.image_block("https://x/a"))["source"]
    img = Image.open(io.BytesIO(base64.b64decode(src["data"])))
    assert src["type"] == "base64" and src["media_type"] == "image/jpeg"
    assert img.format == "JPEG" and max(img.size) == worker.MAX_IMAGE_SIDE


@pytest.mark.parametrize("resp", [httpx.Response(403), httpx.Response(200, content=b"<html>")])
def test_unreadable_image_is_none(monkeypatch, resp):
    _http(monkeypatch, lambda r: resp)
    assert asyncio.run(worker.image_block("https://x/a")) is None


def _process(monkeypatch, img_ok, agent):
    out = {"handoff": [], "content": None, "sent": 0}
    _http(monkeypatch, lambda r: httpx.Response(200, content=_png()) if img_ok else httpx.Response(403))

    async def messages(page, conv):
        return {"messages": [{"id": "1", "from": {"id": "c"}, "inserted_at": "2026-11-24T12:56:56", "message": "แบบนี้",
                              "attachments": [{"type": "photo", "url": "https://fb/x.jpg"}]}]}

    async def tag_ids(page):
        return {}

    async def run_agent(system, content, ctx, **k):
        out["content"] = content
        return agent()

    async def handoff(page, conv, reason, **k):
        out["handoff"].append(reason)

    async def execute(*a, **k):
        out["sent"] += 1
    from app.store import db
    monkeypatch.setattr(worker.sheet_store, "get", lambda: NS(
        page_active=lambda p: (True, "live"), page=lambda p: {"xung_ho_mac_dinh": "nu"}, rows=lambda t: [],
        policies=lambda: [], discount_rule=lambda t: {}))
    monkeypatch.setattr(worker.pages, "messages", messages)
    monkeypatch.setattr(worker.pages, "tag_ids", tag_ids)
    monkeypatch.setattr(worker.runner, "run_agent", run_agent)
    monkeypatch.setattr(worker.prompt, "build_system", lambda *a: "sys")
    monkeypatch.setattr(worker, "_live_handoff", handoff)
    monkeypatch.setattr(worker, "_live_execute", execute)
    monkeypatch.setattr(worker, "_handled_upto", {})
    monkeypatch.setattr(db, "execute", lambda *a, **k: None)
    monkeypatch.setattr(db, "one", lambda *a, **k: None)
    monkeypatch.setattr(db, "cost_today", lambda *a: 0)
    monkeypatch.setattr(db, "add_cost", lambda *a: 0)
    monkeypatch.setattr(db, "conv_day", lambda *a: {"handed_off": 0, "turns": 0, "started": 1})
    monkeypatch.setattr(worker, "_conn", NS(execute=lambda *a: NS(fetchall=lambda: [])))
    asyncio.run(worker.process("PG", "PG_c"))
    return out


def _ok():
    return NS(messages=["สวัสดีค่ะ"], no_reply=False, error=None, cost_usd=0, tool_calls=[], usage={})


def _bad():
    req = httpx.Request("POST", "https://x")
    raise anthropic.BadRequestError("lỗi", response=httpx.Response(400, request=req), body=None)


def test_image_given_to_ai(monkeypatch):
    out = _process(monkeypatch, True, _ok)
    assert [b["source"]["type"] for b in out["content"] if b["type"] == "image"] == ["base64"]
    assert out["sent"] == 1 and not out["handoff"]


def test_unreadable_image_goes_to_sale(monkeypatch):
    out = _process(monkeypatch, False, _ok)
    assert out["content"] is None and out["sent"] == 0
    assert len(out["handoff"]) == 1 and "không mở được ảnh" in out["handoff"][0]


def test_ai_rejects_turn_goes_to_sale(monkeypatch):
    out = _process(monkeypatch, True, _bad)
    assert out["sent"] == 0 and len(out["handoff"]) == 1 and "แบบนี้" in out["handoff"][0]
