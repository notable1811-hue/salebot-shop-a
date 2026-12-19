import asyncio
from types import SimpleNamespace

from app import config, worker
from app.pancake import browser_sender


def _setup(monkeypatch, browser_ok=True, api_images_ok=True):
    log = {"api_text": 0, "api_img": 0, "br_text": [], "br_img": [], "alerts": [], "tags": []}

    async def blocked(*a, **k):
        log["api_text"] += 1
        raise RuntimeError("(#2022) blocked")

    async def br_text(page, conv, text, **k):
        if not browser_ok:
            raise browser_sender.BrowserSendError("chưa đăng nhập")
        log["br_text"].append(text)

    async def br_img(client, page, conv, urls):
        if not browser_ok:
            raise browser_sender.BrowserSendError("chưa đăng nhập")
        log["br_img"].append(urls)

    async def api_upload(page, url):
        return "cid"

    async def api_send_images(page, conv, cids):
        log["api_img"] += 1
        if not api_images_ok:
            raise RuntimeError("(#2022) blocked")
        return "m1"

    async def alert(text, **k):
        log["alerts"].append(text)

    async def tag(page, conv, name, add):
        log["tags"].append((name, add))

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(config, "BROWSER_SENDER_URL", "http://browser:9000")
    monkeypatch.setattr(worker, "_send_with_retry", blocked)
    monkeypatch.setattr(browser_sender, "send_text", br_text)
    monkeypatch.setattr(browser_sender, "send_images", br_img)
    monkeypatch.setattr(worker.pages, "upload_image", api_upload)
    monkeypatch.setattr(worker.pages, "send_images", api_send_images)
    monkeypatch.setattr(worker, "alert", alert)
    monkeypatch.setattr(worker, "_safe_tag", tag)
    monkeypatch.setattr(worker.db, "execute", nothing)
    monkeypatch.setattr(worker, "IMAGE_DELAY", (0, 0))
    monkeypatch.setattr(worker, "IMAGE_RETRY_WAIT", 0)
    monkeypatch.setattr(worker, "_already_delivered", lambda *a: _false())
    return log


async def _false():
    return False


def test_text_blocked_goes_via_browser_with_images(monkeypatch):
    log = _setup(monkeypatch)
    ctx = SimpleNamespace(actions=[{"type": "send_images", "images": ["a", "b"]},
                                   {"type": "tags", "add": ["Salebot đang tư vấn"], "remove": []}])
    asyncio.run(worker._live_execute("P1", "P1_a", SimpleNamespace(messages=["สวัสดีค่ะ"]), ctx))
    assert log["br_text"] == ["สวัสดีค่ะ"]
    assert log["br_img"] == [["a", "b"]] and log["api_img"] == 0      # API đang chặn → ảnh đi thẳng trình duyệt
    assert ("Cần sale", True) not in log["tags"] and ("Salebot đang tư vấn", True) in log["tags"]
    assert len(log["alerts"]) == 1 and log["alerts"][0].startswith("📨")


def test_browser_fails_then_handoff(monkeypatch):
    log = _setup(monkeypatch, browser_ok=False)
    asyncio.run(worker._live_execute("P1", "P1_b", SimpleNamespace(messages=["สวัสดีค่ะ"]),
                                     SimpleNamespace(actions=[])))
    assert ("Cần sale", True) in log["tags"]
    assert "🚫 BOT KHÔNG GỬI ĐƯỢC TIN" in log["alerts"][0] and "trình duyệt cũng lỗi" in log["alerts"][0]


def test_disabled_keeps_old_behaviour(monkeypatch):
    log = _setup(monkeypatch)
    monkeypatch.setattr(config, "BROWSER_SENDER_URL", "")
    asyncio.run(worker._live_execute("P1", "P1_c", SimpleNamespace(messages=["hi"]), SimpleNamespace(actions=[])))
    assert log["br_text"] == [] and ("Cần sale", True) in log["tags"]


def test_images_blocked_on_api_go_via_browser(monkeypatch):
    log = _setup(monkeypatch, api_images_ok=False)

    async def ok(page, conv, text):
        return "m2"
    monkeypatch.setattr(worker, "_send_with_retry", ok)
    ctx = SimpleNamespace(actions=[{"type": "send_images", "images": ["a"]}])
    asyncio.run(worker._live_execute("P1", "P1_d", SimpleNamespace(messages=["hi"]), ctx))
    assert log["api_img"] == 1 and log["br_img"] == [["a"]] and log["alerts"] == []


def test_browser_nick_is_not_staff(monkeypatch):
    monkeypatch.setattr(config, "BOT_BROWSER_ADMIN_NAMES", {"bot phụ jl"})
    assert not worker._is_staff_message({"id": "m1", "from": {"admin_name": "Bot Phụ JL", "uid": "u1"}})
    assert worker._is_staff_message({"id": "m2", "from": {"admin_name": "Sale Lan", "uid": "u2"}})


def _msgs(*items):
    class P:
        async def messages(self, page, conv):
            return {"messages": list(items)}
    return P()


def test_confirm_finds_nick_message(monkeypatch):
    from datetime import datetime, timedelta, timezone
    monkeypatch.setattr(browser_sender, "CONFIRM_EVERY", 0)
    since = datetime.now(timezone.utc) - timedelta(seconds=30)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
    ok = _msgs({"from": {"id": "P1", "admin_name": "Nick Phu Test"}, "inserted_at": now,
                "message": "<div>สวัสดีครับ ราคา 700 บาท</div>"})
    asyncio.run(browser_sender._confirm(ok, "P1", "P1_a", since, text="สวัสดีครับ\nราคา 700 บาท"))
    photo = _msgs({"from": {"id": "P1", "admin_name": "Nick Phu Test"}, "inserted_at": now,
                   "attachments": [{"type": "photo"}]})
    asyncio.run(browser_sender._confirm(photo, "P1", "P1_a", since, photos=1))


def test_confirm_fails_when_message_vanished(monkeypatch):
    import pytest
    from datetime import datetime, timedelta, timezone
    monkeypatch.setattr(browser_sender, "CONFIRM_EVERY", 0)
    monkeypatch.setattr(browser_sender, "CONFIRM_SECONDS", 1)
    since = datetime.now(timezone.utc)
    old = (since - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
    p = _msgs({"from": {"id": "P1", "admin_name": "Nick Phu Test"}, "inserted_at": old, "message": "สวัสดีครับ"},
              {"from": {"id": "cust"}, "inserted_at": since.strftime("%Y-%m-%dT%H:%M:%S.%f"), "message": "สวัสดีครับ"})
    with pytest.raises(browser_sender.BrowserSendError):
        asyncio.run(browser_sender._confirm(p, "P1", "P1_a", since, text="สวัสดีครับ"))


def test_api_error_but_delivered_no_resend(monkeypatch):   # 26/11 ROVEX: khách nhận 2 lần
    log = _setup(monkeypatch)

    async def yes(*a):
        return True
    monkeypatch.setattr(worker, "_already_delivered", yes)
    asyncio.run(worker._live_execute("P1", "P1_d", SimpleNamespace(messages=["สวัสดีค่ะ"]),
                                     SimpleNamespace(actions=[])))
    assert log["br_text"] == [] and ("Cần sale", True) not in log["tags"]


def test_already_delivered_checks_pancake(monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setattr(worker, "DELIVERED_CHECK_WAIT", 0)

    async def msgs(page, conv):
        return {"messages": [
            {"from": {"id": "P1"}, "inserted_at": "2026-11-26T10:45:05", "message": "<div>สวัสดีครับ 😊 เสื้อเชิ้ตผู้ชาย SM1589</div>"},
            {"from": {"id": "C9"}, "inserted_at": "2026-11-26T10:45:10", "message": "อีกข้อความ"}]}
    monkeypatch.setattr(worker.pages, "messages", msgs)
    since = datetime(2026, 11, 26, 10, 44, 50, tzinfo=timezone.utc)
    run = lambda t, s=since: asyncio.run(worker._already_delivered("P1", "P1_x", t, s))   # noqa: E731
    assert run("สวัสดีครับ 😊 เสื้อเชิ้ตผู้ชาย SM1589 ราคา 599")
    assert not run("ข้อความอื่น ราคา 599 บาท")
    assert not run("สวัสดีครับ 😊 เสื้อเชิ้ตผู้ชาย SM1589", datetime(2026, 11, 26, 10, 46, tzinfo=timezone.utc))


def test_browser_problem():
    ok = {"ok": True, "facebook_login": True, "pancake_login": True}
    assert worker.browser_problem(ok) == ""
    assert worker.browser_problem({**ok, "pancake_login": False}) == "Nick phụ mất đăng nhập Pancake"
    assert worker.browser_problem({**ok, "facebook_login": False}) == "Nick phụ mất đăng nhập Facebook"
    assert worker.browser_problem({"ok": False, "error": "x"}).startswith("Trình duyệt không chạy")
    assert worker.browser_problem({"ok": True, "facebook_login": True}) == ""   # sender cũ chưa có pancake_login
