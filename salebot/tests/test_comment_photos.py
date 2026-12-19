"""Chủ shop 15/12: khách bình luận → sau tin nhắn riêng, nick phụ gửi ảnh sản phẩm vào Messenger."""
import asyncio

from app import comments
from tests.test_tools import ctx


def test_comment_photos_uses_quote_photos_and_keeps_actions():
    c = ctx()
    c.actions.append({"type": "tags"})
    p = c.catalog.get("SM1896")
    imgs = asyncio.run(comments.comment_photos(c, p))
    assert imgs and all(isinstance(u, str) for u in imgs)
    assert c.actions == [{"type": "tags"}]   # không lẫn vào hành động của lượt bình luận


def test_photos_via_browser_sends_to_inbox(monkeypatch):
    sent = {}

    async def fake_send(pages, page_id, conv_id, urls):
        sent.update(page=page_id, conv=conv_id, urls=urls)

    monkeypatch.setattr(comments, "PHOTO_DELAY", 0)
    monkeypatch.setattr(comments.browser_sender, "send_images", fake_send)
    monkeypatch.setattr(comments.browser_report, "record", lambda *a, **k: None)
    c = ctx()
    ok = asyncio.run(comments.photos_via_browser(c, c.catalog.get("SM1896"), "p1", "p1_cust"))
    assert ok and sent["conv"] == "p1_cust" and sent["urls"]


def test_photos_via_browser_failure_is_quiet(monkeypatch):
    async def boom(*a):
        raise RuntimeError("Tin bị báo đỏ")

    monkeypatch.setattr(comments, "PHOTO_DELAY", 0)
    monkeypatch.setattr(comments.browser_sender, "send_images", boom)
    monkeypatch.setattr(comments.browser_report, "record", lambda *a, **k: None)
    c = ctx()
    assert asyncio.run(comments.photos_via_browser(c, c.catalog.get("SM1896"), "p1", "p1_cust")) is False
