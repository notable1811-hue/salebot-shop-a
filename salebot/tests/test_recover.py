import asyncio
import json

from app import worker
from app.store import db


def _hook(conn, tmp, conv, sender, page="P1"):
    body = {"event_type": "messaging", "page_id": page,
            "data": {"conversation": {"id": conv, "type": "INBOX"}, "message": {"from": {"id": sender}}}}
    db.save_raw_webhook(conn, tmp, page, "POST", {}, {}, json.dumps(body))


def test_recover_only_unanswered(tmp_path, monkeypatch):
    conn = db.connect(tmp_path)
    worker.init(conn)
    _hook(conn, tmp_path, "P1_a", "cust")            # khách nhắn, chưa ai trả lời → xử lý lại
    _hook(conn, tmp_path, "P1_b", "cust")
    _hook(conn, tmp_path, "P1_b", "P1")              # page đã trả lời → bỏ qua
    seen = []

    async def fake(page_id, conv_id):
        seen.append((page_id, conv_id))
    monkeypatch.setattr(worker, "_debounced", fake)

    async def go():
        todo = worker.recover_pending()
        await asyncio.sleep(0)
        return todo
    assert asyncio.run(go()) == ["P1_a"]
    assert seen == [("P1", "P1_a")]


def test_handoff_sends_nothing_to_customer(monkeypatch):
    from types import SimpleNamespace
    sent, tags, alerts, kws = [], [], [], []

    async def no_send(*a, **k):
        sent.append(a)

    async def tag(page, conv, name, add):
        tags.append((name, add))

    async def alert(text, **k):
        alerts.append(text)
        kws.append(k)
    monkeypatch.setattr(worker, "_send_with_retry", no_send)
    monkeypatch.setattr(worker.pages, "send_images", no_send)
    monkeypatch.setattr(worker, "_safe_tag", tag)
    monkeypatch.setattr(worker, "alert", alert)
    unread = []

    async def mark_unread(page, conv):
        unread.append(conv)
    monkeypatch.setattr(worker.pages, "mark_unread", mark_unread)
    ctx = SimpleNamespace(actions=[{"type": "send_images", "images": ["x"]},
                                   {"type": "handoff", "reason": "không có ảnh mặt sau", "add": ["Cần sale"]}])
    result = SimpleNamespace(messages=["ขอโทษค่ะ เดี๋ยวเจ้าหน้าที่ดูแลต่อ"])
    asyncio.run(worker._live_execute("P1", "P1_a", result, ctx))
    assert sent == [] and tags == [("Cần sale", True)] and unread == ["P1_a"]   # để hội thoại CHƯA ĐỌC
    a = alerts[0].split("\n")
    assert a[0] == "🙋 CẦN SALE TRẢ LỜI" and a[1].startswith("📄 Page:") and "(ID P1)" in a[1]
    assert a[2].startswith("👤 Khách:") and a[3] == "❗ Lý do: không có ảnh mặt sau"
    assert a[5] == "<code>ขอโทษค่ะ เดี๋ยวเจ้าหน้าที่ดูแลต่อ</code>"   # bấm vào là copy
    b = kws[0]["buttons"]
    assert kws[0]["html"] and b[0]["copy_text"]["text"] == "ขอโทษค่ะ เดี๋ยวเจ้าหน้าที่ดูแลต่อ"
    assert b[1]["url"] == "https://pancake.vn/P1?c_id=P1_a"
    assert a[6] == "🇻🇳 Nghĩa: VI(ขอโทษค่ะ เดี๋ยวเจ้าหน้าที่ดูแลต่อ)"


def test_send_blocked_alert_explains_in_vietnamese(monkeypatch):
    from types import SimpleNamespace
    alerts, kws = [], []

    async def blocked(*a, **k):
        raise RuntimeError("(#2022) This message is sent outside of allowed window")

    async def alert(text, **k):
        alerts.append(text)
        kws.append(k)

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(worker, "_send_with_retry", blocked)
    monkeypatch.setattr(worker, "alert", alert)
    monkeypatch.setattr(worker, "_safe_tag", nothing)
    monkeypatch.setattr(worker.db, "execute", nothing)
    worker._customer_names["P1_z"] = "Somying Test"
    asyncio.run(worker._live_execute("P1", "P1_z", SimpleNamespace(messages=["สวัสดีค่ะ\nราคา 699 บาท"]),
                                     SimpleNamespace(actions=[])))
    t = alerts[0]
    assert "👤 Khách: <code>Somying Test</code>" in t and "Facebook chặn tin" in t
    assert "\n<code>สวัสดีค่ะ ราคา 699 บาท</code>\n" in t                   # gộp về 1 dòng


def test_image_send_retried_then_text_sent(monkeypatch):
    from types import SimpleNamespace
    calls, texts, alerts, kws = [], [], [], []
    monkeypatch.setattr(worker, "IMAGE_DELAY", (0, 0))

    async def upload(page, url):
        return "cid"

    async def send_images(page, conv, cids):
        calls.append(1)
        if len(calls) < 2:
            raise RuntimeError("Cannot upload content to Facebook")
        return "m1"

    async def send_text(page, conv, text):
        texts.append(text)
        return "m2"

    async def alert(text, **k):
        alerts.append(text)
        kws.append(k)
    monkeypatch.setattr(worker, "IMAGE_RETRY_WAIT", 0)
    monkeypatch.setattr(worker.pages, "upload_image", upload)
    monkeypatch.setattr(worker.pages, "send_images", send_images)
    monkeypatch.setattr(worker, "_send_with_retry", send_text)
    monkeypatch.setattr(worker, "alert", alert)
    ctx = SimpleNamespace(actions=[{"type": "send_images", "images": ["x"]}])
    asyncio.run(worker._live_execute("P1", "P1_a", SimpleNamespace(messages=["hi"]), ctx))
    assert len(calls) == 2 and texts == ["hi"] and alerts == []    # lần 2 thành công, không báo lỗi


def _fake_send(monkeypatch):
    from types import SimpleNamespace  # noqa: F401
    order = []

    async def upload(page, url):
        return "cid"

    async def send_images(page, conv, cids):
        order.append("img")
        return "m1"

    async def send_text(page, conv, text):
        order.append("text")
        return "m2"

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(worker.pages, "upload_image", upload)
    monkeypatch.setattr(worker.pages, "send_images", send_images)
    monkeypatch.setattr(worker, "_send_with_retry", send_text)
    monkeypatch.setattr(worker, "alert", nothing)
    monkeypatch.setattr(worker, "_safe_tag", nothing)
    monkeypatch.setattr(worker, "IMAGE_DELAY", (0, 0))
    return order


def test_text_first_then_images(monkeypatch):
    from types import SimpleNamespace
    order = _fake_send(monkeypatch)
    ctx = SimpleNamespace(actions=[{"type": "send_images", "images": ["x"]}])
    asyncio.run(worker._live_execute("P1", "P1_a", SimpleNamespace(messages=["hi"]), ctx, 0))
    assert order == ["text", "img"]


def test_images_wait_a_few_seconds_after_text(monkeypatch):
    from types import SimpleNamespace
    order = _fake_send(monkeypatch)
    monkeypatch.setattr(worker, "IMAGE_DELAY", (4, 6))
    waits = []

    async def fake_sleep(s):
        waits.append(s)
        order.append("wait")
    monkeypatch.setattr(worker.asyncio, "sleep", fake_sleep)
    ctx = SimpleNamespace(actions=[{"type": "send_images", "images": ["x"]}])
    asyncio.run(worker._live_execute("P1", "P1_a", SimpleNamespace(messages=["hi"]), ctx, 0))
    assert order == ["text", "wait", "img"] and 4 <= waits[0] <= 6


def test_photos_of_several_colors_go_in_one_message(monkeypatch):
    from types import SimpleNamespace
    sent = []

    async def upload(page, url):
        return "cid-" + url

    async def send_images(page, conv, cids):
        sent.append(cids)
        return "m1"
    _fake_send(monkeypatch)
    monkeypatch.setattr(worker.pages, "upload_image", upload)
    monkeypatch.setattr(worker.pages, "send_images", send_images)
    ctx = SimpleNamespace(actions=[{"type": "send_images", "images": ["white"]},
                                   {"type": "send_images", "images": ["black", "white"]}])
    asyncio.run(worker._live_execute("P1", "P1_a", SimpleNamespace(messages=["hi"]), ctx, 0))
    assert sent == [["cid-white", "cid-black"]]  # 1 tin, không trùng ảnh


def test_images_skipped_when_page_already_sent_many(monkeypatch):
    from types import SimpleNamespace
    order = _fake_send(monkeypatch)
    ctx = SimpleNamespace(actions=[{"type": "send_images", "images": ["x"]}])
    asyncio.run(worker._live_execute("P1", "P1_a", SimpleNamespace(messages=["hi"]), ctx, 2))
    assert order == ["text"]


def test_page_streak_counts_real_page_messages():
    msgs = [{"from": {"id": "c"}, "message": "สนใจ"},
            {"from": {"id": "P1"}, "id": "ad-1", "message": "", "attachments": [{"type": "ad_click"}]},
            {"from": {"id": "P1"}, "message": "<div>X đã trả lời một quảng cáo.</div>"},
            {"from": {"id": "P1"}, "message": "สวัสดีค่ะ"},
            {"from": {"id": "P1"}, "message": "", "attachments": [{"type": "photo"}]}]
    assert worker.page_streak(msgs, "P1") == 2
    assert worker.page_streak(msgs[:1], "P1") == 0


def test_catalog_limited_to_page_products():
    from tests.fixtures import SHEET
    from app.data.catalog import Catalog
    from app.data.sheet_sync import SheetData
    all_codes = {p.short for p in Catalog(SheetData(SHEET)).products}
    one = sorted(all_codes)[0]
    c = Catalog(SheetData(SHEET), [one, ""])
    assert {p.short for p in c.products} == {one}
    assert c.get(one) is not None and all(c.get(x) is None for x in all_codes - {one})
    assert {p.short for p in Catalog(SheetData(SHEET), [""]).products} == all_codes   # cột trống = cả danh mục


def test_page_voice_in_prompt():
    from tests.fixtures import SHEET
    from app.agent import prompt
    from app.data.sheet_sync import SheetData
    assert "always end with ครับ" in prompt.build_system(SheetData(SHEET), "nam")
    assert "never ครับ" in prompt.build_system(SheetData(SHEET), "nu")


def test_photo_sent_while_bot_was_replying_is_not_lost():
    from datetime import datetime, timezone
    msgs = [{"from": {"id": "c"}, "message": "เก็บปลายทางเหรอครับ", "inserted_at": "2026-11-19T13:10:39"},
            {"from": {"id": "c"}, "message": "", "inserted_at": "2026-11-19T13:11:06",
             "attachments": [{"type": "photo", "url": "addr.jpg"}]},
            {"from": {"id": "P1"}, "message": "ใช่ครับ", "inserted_at": "2026-11-19T13:11:08.312"},
            {"from": {"id": "c"}, "message": "", "inserted_at": "2026-11-19T13:11:19",
             "attachments": [{"type": "sticker"}]}]
    _, imgs, texts = worker.build_transcript(msgs, "P1")
    assert imgs == [] and texts == []                       # cách cũ: mất ảnh địa chỉ
    seen = datetime(2026, 11, 19, 13, 10, 39, tzinfo=timezone.utc)
    _, imgs, texts = worker.build_transcript(msgs, "P1", seen)
    assert imgs == ["addr.jpg"]


def test_other_designs_only_if_asked_in_prompt():
    from tests.fixtures import SHEET
    from app.agent import prompt
    from app.data.sheet_sync import SheetData
    s = prompt.build_system(SheetData(SHEET), "nam")
    assert "other_designs_only_if_asked" in s and "Never mention them on your" in s


def test_recover_from_pancake_finds_unanswered(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    recent, old = (now - timedelta(minutes=5)).isoformat(), (now - timedelta(hours=2)).isoformat()
    convs = [{"id": "P1_new", "type": "INBOX", "updated_at": recent, "last_sent_by": {"id": "cust"}},
             {"id": "P1_done", "type": "INBOX", "updated_at": recent, "last_sent_by": {"id": "P1"}},
             {"id": "P1_old", "type": "INBOX", "updated_at": old, "last_sent_by": {"id": "cust"}},
             {"id": "P1_cmt", "type": "COMMENT", "updated_at": recent, "last_sent_by": {"id": "cust"}}]

    async def recent_conversations(page_id):
        return convs
    data = SimpleNamespace(rows=lambda tab: [{"page_id": "P1"}, {"page_id": "P2"}],
                           page_active=lambda pid: (pid == "P1", "live"))
    monkeypatch.setattr(worker.sheet_store, "get", lambda: data)
    monkeypatch.setattr(worker.pages, "recent_conversations", recent_conversations)
    seen = []

    async def fake(page_id, conv_id):
        seen.append(conv_id)
    monkeypatch.setattr(worker, "_debounced", fake)

    async def go():
        todo = await worker.recover_from_pancake()
        await asyncio.sleep(0)
        return todo
    assert asyncio.run(go()) == ["P1_new"] and seen == ["P1_new"]


def test_pancake_get_retries_on_500(monkeypatch):
    import httpx
    from app.pancake import pages_api
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(500 if len(calls) < 3 else 200, json={"messages": []})
    monkeypatch.setattr(pages_api, "RETRY_WAITS", (0, 0, 0))
    monkeypatch.setattr(pages_api.config, "page_token", lambda pid: "t")
    c = pages_api.PagesClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert asyncio.run(c.messages("P1", "P1_a")) == {"messages": []} and len(calls) == 3


def test_tag_and_unread_retry_on_429(monkeypatch):
    """Review 22/11: Pancake báo 429 (quá tải) khi gắn thẻ → thử lại, không mất thẻ 'Cần sale'."""
    import httpx
    from app.pancake import pages_api
    calls = {"tags": 0, "unread": 0}

    def handler(request):
        path = request.url.path
        if path.endswith("/tags") and request.method == "GET":
            return httpx.Response(200, json={"tags": [{"text": "Cần sale", "id": 7}]})
        key = "tags" if path.endswith("/tags") else "unread"
        calls[key] += 1
        return httpx.Response(429 if calls[key] < 2 else 200, json={"success": True})
    monkeypatch.setattr(pages_api, "RETRY_WAITS", (0, 0, 0))
    monkeypatch.setattr(pages_api.config, "page_token", lambda pid: "t")
    c = pages_api.PagesClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    asyncio.run(c.set_tag("P1", "P1_a", "Cần sale", True))
    asyncio.run(c.mark_unread("P1", "P1_a"))
    assert calls == {"tags": 2, "unread": 2}
