"""Dọn webhook thô cũ mỗi đêm (chủ shop duyệt 8/12).

Mỗi ngày Pancake gửi 100-200 nghìn webhook; trước đây lưu mãi mãi → salebot.db 4,6 GB + raw_webhooks.jsonl 3,5 GB.
Bot chỉ đọc lại webhook vài giờ gần nhất (khôi phục khi khởi động) → giữ KEEP_DAYS ngày là đủ.
- Bảng raw_webhooks: xóa dòng cũ hơn KEEP_DAYS ngày, từng lô nhỏ (webhook mới vẫn lưu được ngay).
- File raw_webhooks.jsonl: mỗi đêm đổi tên thành .1 (.1 → .2 …), giữ KEEP_DAYS file.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app import config
from app.store import db

log = logging.getLogger(__name__)
KEEP_DAYS = 7
HOUR = 3   # giờ VN, lúc ít khách


def rotate_jsonl(data_dir, keep: int = KEEP_DAYS) -> None:
    base = data_dir / "raw_webhooks.jsonl"
    oldest = data_dir / f"raw_webhooks.jsonl.{keep}"
    if oldest.exists():
        oldest.unlink()
    for i in range(keep - 1, 0, -1):
        f = data_dir / f"raw_webhooks.jsonl.{i}"
        if f.exists():
            f.rename(data_dir / f"raw_webhooks.jsonl.{i + 1}")
    if base.exists():
        base.rename(data_dir / "raw_webhooks.jsonl.1")   # lần ghi sau tự tạo file mới


def run_once(conn, data_dir) -> int:
    before = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).isoformat()
    n = db.prune_raw_webhooks(conn, before)
    try:
        rotate_jsonl(data_dir)
    except OSError as e:
        log.warning("Không đổi tên được raw_webhooks.jsonl: %s", e)
    return n


def _seconds_to_next_run() -> float:
    now = datetime.now(config.TZ)
    nxt = now.replace(hour=HOUR, minute=0, second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    return (nxt - now).total_seconds()


async def loop(conn) -> None:
    while True:
        await asyncio.sleep(_seconds_to_next_run())
        try:
            n = await asyncio.to_thread(run_once, conn, config.DATA_DIR)
            log.info("Đã dọn %d webhook thô cũ hơn %d ngày", n, KEEP_DAYS)
        except Exception:
            log.exception("Dọn webhook thô lỗi")
        await asyncio.sleep(60)
