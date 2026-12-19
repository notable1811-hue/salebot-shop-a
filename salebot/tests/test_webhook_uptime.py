"""8/12: Pancake cảnh báo tỉ lệ lỗi webhook cao — mở cổng ngay khi khởi động, Sheet tải nền, dọn webhook cũ."""
import asyncio
import json
import threading
import time
from datetime import datetime, timedelta, timezone

from app import retention, worker
from app.data import sheet_sync
from app.store import db


def _insert(conn, at: datetime, n=1):
    for _ in range(n):
        conn.execute("INSERT INTO raw_webhooks (received_at, method, body) VALUES (?, 'POST', '{}')", (at.isoformat(),))
    conn.commit()


def test_first_raw_id_since(tmp_path):
    conn = db.connect(tmp_path)
    assert db.first_raw_id_since(conn, "2026-01-01") == 0      # bảng rỗng → không lỗi
    t0 = datetime(2026, 12, 8, tzinfo=timezone.utc)
    for i in range(50):
        _insert(conn, t0 + timedelta(minutes=i))
    conn.execute("DELETE FROM raw_webhooks WHERE id BETWEEN 10 AND 20")   # id bị hổng (đã dọn)
    conn.commit()
    since = (t0 + timedelta(minutes=30)).isoformat()
    first = db.first_raw_id_since(conn, since)
    old = conn.execute("SELECT id FROM raw_webhooks WHERE received_at>=? ORDER BY id", (since,)).fetchall()
    new = conn.execute("SELECT id FROM raw_webhooks WHERE id>=? ORDER BY id", (first,)).fetchall()
    assert old == new and len(new) == 20
    assert conn.execute("SELECT 1 FROM raw_webhooks WHERE id>=?",
                        (db.first_raw_id_since(conn, "2027-01-01"),)).fetchone() is None
    assert db.first_raw_id_since(conn, "2020-01-01") <= 1


def test_prune_keeps_recent(tmp_path):
    conn = db.connect(tmp_path)
    now = datetime.now(timezone.utc)
    _insert(conn, now - timedelta(days=10), 25)
    _insert(conn, now - timedelta(days=1), 7)
    n = db.prune_raw_webhooks(conn, (now - timedelta(days=7)).isoformat(), batch=4, pause=0)
    assert n == 25
    assert conn.execute("SELECT COUNT(*) FROM raw_webhooks").fetchone()[0] == 7


def test_rotate_jsonl_keeps_7(tmp_path):
    for day in range(10):
        (tmp_path / "raw_webhooks.jsonl").write_text(f"day{day}\n")
        retention.rotate_jsonl(tmp_path)
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == [f"raw_webhooks.jsonl.{i}" for i in range(1, 8)]
    assert (tmp_path / "raw_webhooks.jsonl.1").read_text() == "day9\n"
    retention.rotate_jsonl(tmp_path)      # không có file mới → không lỗi


def test_recover_pending_uses_recent_rows_only(tmp_path, monkeypatch):
    conn = db.connect(tmp_path)
    worker.init(conn)
    body = lambda conv: json.dumps({"event_type": "messaging", "page_id": "P1", "data": {
        "conversation": {"id": conv, "type": "INBOX"}, "message": {"from": {"id": "cust"}}}})
    conn.execute("INSERT INTO raw_webhooks (received_at, method, body) VALUES (?, 'POST', ?)",
                 ((datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(), body("P1_old")))
    conn.commit()
    db.save_raw_webhook(conn, tmp_path, "P1", "POST", {}, {}, body("P1_new"))
    seen = []

    async def fake(page_id, conv_id):
        seen.append(conv_id)
    monkeypatch.setattr(worker, "_debounced", fake)

    async def go():
        todo = worker.recover_pending()
        await asyncio.sleep(0)
        return todo
    assert asyncio.run(go()) == ["P1_new"] and seen == ["P1_new"]


def test_recover_pending_skips_conv_already_scheduled(tmp_path, monkeypatch):
    conn = db.connect(tmp_path)
    worker.init(conn)
    db.save_raw_webhook(conn, tmp_path, "P1", "POST", {}, {}, json.dumps({"event_type": "messaging", "page_id": "P1",
                        "data": {"conversation": {"id": "P1_a", "type": "INBOX"}, "message": {"from": {"id": "c"}}}}))
    calls = []

    async def fake(page_id, conv_id):
        calls.append(conv_id)
        await asyncio.sleep(0.05)
    monkeypatch.setattr(worker, "_debounced", fake)

    async def go():
        worker._timers["P1_a"] = asyncio.get_running_loop().create_task(fake("P1", "P1_a"))  # webhook mới đã hẹn
        worker.recover_pending()
        await asyncio.sleep(0.1)
    asyncio.run(go())
    worker._timers.pop("P1_a", None)
    assert calls == ["P1_a"]


def test_sheet_get_refreshes_in_background(monkeypatch):
    store = sheet_sync.SheetStore()
    store._data = sheet_sync.SheetData({"PAGES": [{"page_id": "1"}]})
    store._data.loaded_at = 0          # đã cũ
    started, release = threading.Event(), threading.Event()

    def slow_refresh():
        started.set()
        release.wait(5)
    monkeypatch.setattr(store, "refresh", slow_refresh)
    t = time.time()
    data = store.get()
    assert time.time() - t < 0.5 and data.rows("PAGES")      # trả ngay dữ liệu đang có
    assert started.wait(2)
    store.get()                                               # đang tải → không tải chồng
    release.set()


def test_wait_ready_blocks_until_sheet_loaded(monkeypatch):
    order = []

    async def go():
        worker.ready = asyncio.Event()
        task = asyncio.create_task(worker.wait_ready())
        await asyncio.sleep(0.05)
        order.append("chưa" if not task.done() else "xong sớm")
        worker.ready.set()
        await asyncio.wait_for(task, 1)
        order.append("xong")
    try:
        asyncio.run(go())
    finally:
        worker.ready = None
    assert order == ["chưa", "xong"]
