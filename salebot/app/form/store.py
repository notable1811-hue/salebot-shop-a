"""Lưu các lần khai báo (SQLite) và ảnh nhân viên gửi (tải về máy chủ ngay khi gửi, link Pancake có thể hết hạn)."""
import io
import json
import re
import uuid

import httpx
from PIL import Image

from app import config
from app.store import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS khai_bao (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, staff TEXT, page_id TEXT, ma_sp TEXT, is_new INTEGER,
    data TEXT, status TEXT, note TEXT, reviewed_at TEXT
);
"""
MAX_BYTES = 15_000_000
ROOT = "khai_bao"    # data/khai_bao/<thư mục>/<ảnh>


def init(conn) -> None:
    conn.executescript(SCHEMA)


def insert(conn, staff: str, page_id: str, ma_sp: str, is_new: bool, data: dict) -> int:
    with db._lock:
        cur = conn.execute("INSERT INTO khai_bao (at, staff, page_id, ma_sp, is_new, data, status) "
                           "VALUES (?, ?, ?, ?, ?, ?, 'cho_duyet')",
                           (db.now_iso(), staff, page_id, ma_sp, int(is_new), json.dumps(data, ensure_ascii=False)))
        conn.commit()
        return cur.lastrowid


def get(conn, sub_id: int) -> dict | None:
    r = db.one(conn, "SELECT id, at, staff, page_id, ma_sp, is_new, data, status, note, reviewed_at "
                     "FROM khai_bao WHERE id=?", (sub_id,))
    if not r:
        return None
    return {"id": r[0], "at": r[1], "staff": r[2], "page_id": r[3], "ma_sp": r[4], "is_new": bool(r[5]),
            "data": json.loads(r[6] or "{}"), "status": r[7], "note": r[8] or "", "reviewed_at": r[9]}


def update(conn, sub_id: int, data: dict | None = None, status: str | None = None, note: str | None = None):
    sets, params = [], []
    if data is not None:
        sets.append("data=?"), params.append(json.dumps(data, ensure_ascii=False))
    if status is not None:
        sets += ["status=?", "reviewed_at=?"]
        params += [status, db.now_iso()]
    if note is not None:
        sets.append("note=?"), params.append(note)
    db.execute(conn, f"UPDATE khai_bao SET {', '.join(sets)} WHERE id=?", (*params, sub_id))


def recent(conn, limit: int = 30) -> list[dict]:
    with db._lock:
        rows = conn.execute("SELECT id, at, staff, page_id, ma_sp, is_new, status, note FROM khai_bao "
                            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{"id": r[0], "at": r[1], "staff": r[2], "page_id": r[3], "ma_sp": r[4], "is_new": bool(r[5]),
             "status": r[6], "note": r[7] or ""} for r in rows]


def by_status(conn, status: str) -> list:
    return db.rows(conn, "SELECT id FROM khai_bao WHERE status=? ORDER BY id", (status,))


def new_folder() -> str:
    return uuid.uuid4().hex[:16]


async def download(url: str) -> bytes:
    """Tải 1 ảnh và kiểm tra đúng là ảnh. Lỗi → ValueError có câu báo cho nhân viên."""
    url = str(url or "").strip()
    if not re.match(r"https?://", url):
        raise ValueError("không phải link ảnh (phải bắt đầu bằng https://)")
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as h:
            r = await h.get(url)
    except httpx.HTTPError:
        raise ValueError("không tải được ảnh") from None
    if r.status_code != 200:
        raise ValueError(f"không tải được ảnh (lỗi {r.status_code})")
    if len(r.content) > MAX_BYTES:
        raise ValueError("ảnh quá lớn (trên 15MB)")
    try:
        Image.open(io.BytesIO(r.content)).verify()
    except Exception:
        raise ValueError("link không phải ảnh") from None
    return r.content


def save_image(folder: str, name: str, content: bytes) -> str:
    """Lưu ảnh dạng JPEG/PNG (đuôi khớp nội dung, bot gửi ảnh theo đuôi file). Trả đường dẫn trong data/."""
    img = Image.open(io.BytesIO(content))
    if img.format in ("JPEG", "PNG"):
        ext, data = img.format.lower().replace("jpeg", "jpg"), content
    else:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "JPEG", quality=92)
        ext, data = "jpg", buf.getvalue()
    rel = f"{ROOT}/{folder}/{name}.{ext}"
    path = config.DATA_DIR / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return rel
