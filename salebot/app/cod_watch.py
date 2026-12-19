"""Mỗi giờ soát COD các đơn bot lên trong 3 ngày (chủ shop duyệt 8/12).

Đơn S Zone 588729 / 589345: nhân viên sửa đơn trên POS làm mất phần giảm 100฿ bot đã hứa → COD 649 thành 749.
Đơn chưa giao mà COD khác giá bot đã báo khách → báo Telegram để sale sửa trước khi giao.
Bỏ qua đơn khách đổi số lượng (giá đổi là đúng). Mỗi mức COD lệch chỉ báo 1 lần.
"""
import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from app.pancake.pos_api import THB_FACTOR
from app.store import db

log = logging.getLogger(__name__)
CHECK_EVERY = 3600     # giây
DAYS = 3
PAUSE = 1           # giây nghỉ giữa 2 lần đọc POS
# Trạng thái POS chưa giao đi: mới, đã xác nhận, đóng hàng, chờ chuyển, chờ hàng, ...
NOT_SHIPPED = {0, 1, 8, 9, 11, 12, 13, 17, 20}
TITLE = "💰 COD ĐƠN BOT BỊ ĐỔI – KIỂM TRA TRƯỚC KHI GIAO"


def bot_qty(items_json: str) -> int:
    """Tổng số món trong chữ ký đơn bot, vd ["4W26JLPL857-GR-Lx1", "...x2"] → 3."""
    import json
    try:
        sig = json.loads(items_json or "[]")
    except Exception:
        return 0
    return sum(int(m.group(1)) for s in sig if (m := re.search(r"x(\d+)$", str(s))))


def pos_qty(order: dict) -> int:
    return sum(int(i.get("quantity") or 0) for i in order.get("items") or [])


def check(order: dict, total: float, items_json: str) -> float | None:
    """COD mới (฿) nếu đơn chưa giao, cùng số lượng mà COD lệch giá bot báo; không thì None."""
    try:
        status = int(order.get("status"))
    except (TypeError, ValueError):
        return None
    if status not in NOT_SHIPPED:
        return None
    want = bot_qty(items_json)
    if want and pos_qty(order) != want:
        return None
    cod = (order.get("cod") or 0) / THB_FACTOR
    return cod if abs(cod - (total or 0)) >= 0.5 else None


async def run_once(conn, pos, alert) -> int:
    """Soát 1 lượt; trả số cảnh báo đã gửi. alert(page_id, conv_id, title, reason)."""
    sent = 0
    since = (datetime.now(timezone.utc) - timedelta(days=DAYS)).isoformat()
    for conv_id, total, items, pos_id in db.rows(
            conn, "SELECT conv_id, total, items, pos_id FROM orders WHERE mode='live' AND pos_id IS NOT NULL "
                  "AND pos_id<>'' AND at>=?", (since,)):
        try:
            order = await pos.get_order(pos_id)
        except Exception:
            log.warning("Soát COD: không đọc được đơn %s", pos_id)
            continue
        await asyncio.sleep(PAUSE)
        cod = check(order, total, items)
        if cod is None or db.one(conn, "SELECT 1 FROM cod_watch WHERE pos_id=? AND cod=?", (pos_id, cod)):
            continue
        db.execute(conn, "INSERT OR IGNORE INTO cod_watch (pos_id, cod, at) VALUES (?, ?, ?)",
                   (pos_id, cod, db.now_iso()))
        page = db.one(conn, "SELECT page_id FROM drafts WHERE conv_id=? ORDER BY id DESC LIMIT 1", (conv_id,))
        await alert(page[0] if page else "?", conv_id, TITLE,
                    f"Đơn POS {pos_id}: bot đã báo khách {total:,.0f}฿ nhưng COD trên POS hiện là {cod:,.0f}฿ "
                    f"(có thể do sửa đơn làm mất giảm giá). Sửa lại COD trước khi giao hàng.")
        sent += 1
    return sent


async def loop(conn) -> None:
    from app import worker
    await asyncio.sleep(300)
    while True:
        try:
            n = await run_once(conn, worker.pos, worker.sale_alert)
            if n:
                log.info("Soát COD: %d cảnh báo", n)
        except Exception:
            log.exception("Soát COD lỗi")
        await asyncio.sleep(CHECK_EVERY)
