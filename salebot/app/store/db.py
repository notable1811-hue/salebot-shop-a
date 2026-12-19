"""SQLite: payload webhook thô + trạng thái bot (tin bot gửi, lượt/ngày, chi phí, bản nháp)."""
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_webhooks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT NOT NULL,
    page_id     TEXT,
    method      TEXT NOT NULL,
    query       TEXT,
    headers     TEXT,
    body        TEXT
);
CREATE TABLE IF NOT EXISTS bot_messages (msg_id TEXT PRIMARY KEY, conv_id TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS conv_day (
    conv_id TEXT, day TEXT, turns INTEGER DEFAULT 0, started INTEGER DEFAULT 0, handed_off INTEGER DEFAULT 0,
    PRIMARY KEY (conv_id, day)
);
CREATE TABLE IF NOT EXISTS orders (conv_id TEXT, at TEXT, total REAL, mode TEXT);
CREATE TABLE IF NOT EXISTS cost_day (day TEXT PRIMARY KEY, usd REAL DEFAULT 0, turns INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS cost_extra (day TEXT, kind TEXT, usd REAL DEFAULT 0, calls INTEGER DEFAULT 0,
    PRIMARY KEY (day, kind));
CREATE TABLE IF NOT EXISTS report_sent (name TEXT, day TEXT, at TEXT, PRIMARY KEY (name, day));
CREATE TABLE IF NOT EXISTS conv_tags (conv_id TEXT PRIMARY KEY, tag_ids TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS post_map (post_id TEXT PRIMARY KEY, target_id TEXT);
CREATE TABLE IF NOT EXISTS cod_watch (pos_id TEXT, cod REAL, at TEXT, PRIMARY KEY (pos_id, cod));
CREATE TABLE IF NOT EXISTS khong_mua (conv_id TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS browser_log (at TEXT, page_id TEXT, conv_id TEXT, kind TEXT, ok INTEGER,
    detail TEXT);
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, page_id TEXT, conv_id TEXT, mode TEXT,
    customer_text TEXT, reply TEXT, actions TEXT, tool_calls TEXT, cost_usd REAL, note TEXT
);
"""

_lock = threading.Lock()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(data_dir / "salebot.db", check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    for sql in ("ALTER TABLE orders ADD COLUMN items TEXT", "ALTER TABLE conv_day ADD COLUMN handed_at TEXT",
                "ALTER TABLE orders ADD COLUMN pos_id TEXT", "ALTER TABLE orders ADD COLUMN delivery TEXT"):
        try:  # nâng cấp bảng cũ
            conn.execute(sql)
        except sqlite3.OperationalError:
            pass
    return conn


def save_raw_webhook(conn, data_dir: Path, page_id, method, query, headers, body: str) -> int:
    received_at = now_iso()
    with _lock:
        cur = conn.execute(
            "INSERT INTO raw_webhooks (received_at, page_id, method, query, headers, body) VALUES (?, ?, ?, ?, ?, ?)",
            (received_at, page_id, method, json.dumps(query), json.dumps(headers), body),
        )
        conn.commit()
    # Thêm một bản JSONL để dễ tải về đọc bằng tay
    with open(data_dir / "raw_webhooks.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": cur.lastrowid, "received_at": received_at, "page_id": page_id,
                            "method": method, "query": query, "headers": headers, "body": body},
                           ensure_ascii=False) + "\n")
    return cur.lastrowid


def first_raw_id_since(conn, since_iso: str) -> int:
    """id webhook đầu tiên nhận từ since_iso trở đi (tìm nhị phân theo id — id tăng cùng thời gian).

    Bảng raw_webhooks không có chỉ mục theo received_at; lọc thẳng "received_at>=?" phải đọc cả bảng
    (4,6 GB lúc 8/12) → các bước khôi phục khi khởi động mất 20-40 giây mỗi bước.
    """
    with _lock:
        # 2 câu riêng theo khóa chính: gộp MIN+MAX vào 1 câu thì SQLite đọc cả bảng (chặn 38 giây lúc triển khai 8/12)
        first = conn.execute("SELECT id FROM raw_webhooks ORDER BY id LIMIT 1").fetchone()
        last = conn.execute("SELECT id FROM raw_webhooks ORDER BY id DESC LIMIT 1").fetchone()
        lo, hi = (first[0], last[0]) if first else (0, 0)
        hi += 1                       # mọi webhook đều cũ hơn → id sau cùng + 1 (không lấy dòng nào)
        while lo < hi:
            mid = (lo + hi) // 2
            row = conn.execute("SELECT received_at FROM raw_webhooks WHERE id>=? ORDER BY id LIMIT 1",
                               (mid,)).fetchone()
            if row is None or row[0] >= since_iso:
                hi = mid
            else:
                lo = mid + 1
        return lo


def prune_raw_webhooks(conn, before_iso: str, batch: int = 2000, pause: float = 0.2) -> int:
    """Xóa webhook thô nhận trước before_iso, từng lô nhỏ theo id; nhả khóa giữa các lô
    để webhook mới vẫn được lưu ngay (không làm Pancake chờ)."""
    import time
    total = 0
    while True:
        with _lock:
            cur = conn.execute(
                "DELETE FROM raw_webhooks WHERE id IN (SELECT id FROM raw_webhooks ORDER BY id LIMIT ?)"
                " AND received_at<?", (batch, before_iso))
            conn.commit()
        total += cur.rowcount
        if cur.rowcount < batch:
            return total
        time.sleep(pause)


def execute(conn, sql: str, params=()) -> None:
    with _lock:
        conn.execute(sql, params)
        conn.commit()


def one(conn, sql: str, params=()):
    with _lock:
        return conn.execute(sql, params).fetchone()


def rows(conn, sql: str, params=()) -> list:
    with _lock:
        return conn.execute(sql, params).fetchall()


def is_bot_message(conn, msg_id: str) -> bool:
    return one(conn, "SELECT 1 FROM bot_messages WHERE msg_id=?", (msg_id,)) is not None


def conv_day(conn, conv_id: str, day: str) -> dict:
    execute(conn, "INSERT OR IGNORE INTO conv_day (conv_id, day) VALUES (?, ?)", (conv_id, day))
    r = one(conn, "SELECT turns, started, handed_off, handed_at FROM conv_day WHERE conv_id=? AND day=?",
            (conv_id, day))
    return {"turns": r[0], "started": r[1], "handed_off": r[2], "handed_at": r[3]}


def add_cost(conn, day: str, usd: float) -> float:
    execute(conn, "INSERT INTO cost_day (day, usd, turns) VALUES (?, ?, 1) "
                  "ON CONFLICT(day) DO UPDATE SET usd = usd + excluded.usd, turns = turns + 1", (day, usd))
    return one(conn, "SELECT usd FROM cost_day WHERE day=?", (day,))[0]


def add_extra_cost(conn, day: str, kind: str, usd: float) -> None:
    """Chi phí AI ngoài lượt trả lời khách (dịch cho sale, khai báo sản phẩm). Không tính là 1 lượt."""
    execute(conn, "INSERT INTO cost_extra (day, kind, usd, calls) VALUES (?, ?, ?, 1) ON CONFLICT(day, kind) "
                  "DO UPDATE SET usd = usd + excluded.usd, calls = calls + 1", (day, kind, usd))


def cost_today(conn, day: str) -> float:
    r = one(conn, "SELECT usd FROM cost_day WHERE day=?", (day,))
    e = one(conn, "SELECT SUM(usd) FROM cost_extra WHERE day=?", (day,))
    return (r[0] if r else 0.0) + ((e[0] or 0.0) if e else 0.0)


def report_sent(conn, name: str, day: str) -> bool:
    return one(conn, "SELECT 1 FROM report_sent WHERE name=? AND day=?", (name, day)) is not None


def mark_report_sent(conn, name: str, day: str) -> None:
    execute(conn, "INSERT OR IGNORE INTO report_sent (name, day, at) VALUES (?, ?, ?)", (name, day, now_iso()))
