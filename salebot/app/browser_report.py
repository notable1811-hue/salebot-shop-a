"""Báo cáo công việc của nick phụ (gửi dự phòng qua trình duyệt) mỗi tối qua Telegram (chủ shop yêu cầu 5/12).

Nguồn số: bảng browser_log, worker ghi mỗi lần nhờ nick phụ gửi (chữ / ảnh) và mỗi lần bỏ gửi lại vì tin đã tới.
Khoảng báo cáo: 24 giờ tính đến lúc gửi (giờ Thái Lan = giờ Việt Nam).
"""
import asyncio
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from app import config
from app.data.sheet_sync import store as sheet_store
from app.pancake import browser_sender
from app.store import db

log = logging.getLogger(__name__)
REPORT = "nick_phu"
CHECK_EVERY = 300  # giây
MAX_FAIL_LINES = 12
_WEEKDAYS = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"]

# Lý do lỗi → nhóm dễ hiểu (thứ tự quan trọng: khớp nhóm đầu tiên)
REASONS = [
    (r"#551", "Khách không nhận tin (#551, thường do khách đã chặn page)"),
    (r"kiểm soát đoạn chat|controls? (?:the|this) (?:chat|conversation)",
     "Khách đang trong phần hỏi-đáp tự động của Messenger (#10)"),
    (r"outside of (?:the )?allowed window|ngoài khung", "Quá 24 giờ kể từ tin cuối của khách (#10)"),
    (r"#10\b", "Facebook không cho gửi lúc này (#10)"),
    (r"đăng xuất|chưa đăng nhập", "Nick phụ mất đăng nhập Pancake/Facebook"),
    (r"gói cước", "Pancake báo hết gói cước của page"),
    (r"không thấy ô soạn tin", "Không mở được hội thoại (nick chưa có trong page / Pancake lỗi)"),
    (r"không tới khách|Facebook từ chối", "Bấm gửi được nhưng Facebook từ chối, tin không tới"),
    (r"Không gọi được trình duyệt", "Trình duyệt không chạy"),
]


def reason_group(detail: str) -> str:
    for pat, name in REASONS:
        if re.search(pat, detail or "", re.I):
            return name
    return "Lỗi khác"


def _page_name(page_id: str) -> str:
    try:
        return (sheet_store.get().page(page_id) or {}).get("ten_page") or page_id
    except Exception:
        return page_id


def record(conn, page_id: str, conv_id: str, kind: str, ok: bool, detail: str = "") -> None:
    """kind: text / images / trung (API báo lỗi nhưng tin đã tới → không nhờ nick phụ). Lỗi ghi không chặn gửi."""
    try:
        db.execute(conn, "INSERT INTO browser_log (at, page_id, conv_id, kind, ok, detail) VALUES (?,?,?,?,?,?)",
                   (db.now_iso(), page_id, conv_id, kind, 1 if ok else 0, (detail or "")[:500]))
    except Exception:
        log.exception("Không ghi được nhật ký nick phụ")


async def build(conn, now: datetime | None = None, status: dict | None = None) -> str:
    now = (now or datetime.now(config.TZ)).astimezone(config.TZ)
    since = now - timedelta(hours=24)
    rows = db.rows(conn, "SELECT at, page_id, conv_id, kind, ok, detail FROM browser_log WHERE at >= ? ORDER BY at",
                   (since.astimezone(timezone.utc).isoformat(),))
    lines = [f"📨 NICK PHỤ — {_WEEKDAYS[now.weekday()]} {now:%d/%m}",
             f"(từ {since:%H:%M %d/%m} đến {now:%H:%M %d/%m})", ""]

    if status is None:
        try:
            status = await browser_sender.health()
        except Exception as e:
            status = {"ok": False, "error": str(e)[:100]}
    from app.worker import browser_problem
    problem = browser_problem(status)
    lines.append(f"Tình trạng lúc này: {'⚠️ ' + problem if problem else '✅ Đăng nhập Facebook + Pancake bình thường'}")

    sends = [r for r in rows if r[3] in ("text", "images")]
    dup = [r for r in rows if r[3] == "trung"]
    if not sends and not dup:
        lines += ["", "Hôm nay API không bị Facebook chặn lần nào → nick phụ không phải gửi thay tin nào."]
        return "\n".join(lines)

    def count(kind):
        k = [r for r in sends if r[3] == kind]
        return sum(r[4] for r in k), len(k)
    t_ok, t_all = count("text")
    i_ok, i_all = count("images")
    convs = {r[2] for r in sends}
    lines += ["", f"Được gọi {len(sends)} lần ở {len(convs)} hội thoại (chỉ khi API bị Facebook chặn):",
              f"• Tin chữ: {t_ok}/{t_all} tới khách",
              f"• Tin ảnh: {i_ok}/{i_all} tới khách"]
    if dup:
        lines.append(f"• Tránh gửi trùng: {len(dup)} lần (API báo lỗi nhưng tin đã tới khách → không gửi lại)")

    by_page: dict[str, list] = defaultdict(lambda: [0, 0])
    for r in sends:
        by_page[r[1]][0] += r[4]
        by_page[r[1]][1] += 1
    lines += ["", "Theo page (tới khách / số lần):"]
    for p, (ok, n) in sorted(by_page.items(), key=lambda x: -x[1][1]):
        lines.append(f"• {_page_name(p)}: {ok}/{n}")

    fails = [r for r in sends if not r[4]]
    if fails:
        groups = Counter(reason_group(r[5]) for r in fails)
        lines += ["", f"Lỗi {len(fails)} lần (đã chuyển sale / báo sale gửi giúp):"]
        lines += [f"• {name}: {n}" for name, n in groups.most_common()]
        lines += ["", "Chi tiết lỗi:"]
        for at, p, conv, kind, _, detail in fails[-MAX_FAIL_LINES:]:
            t = datetime.fromisoformat(at).astimezone(config.TZ)
            lines.append(f"• {t:%H:%M} {_page_name(p)} ({'chữ' if kind == 'text' else 'ảnh'}) — "
                         f"{reason_group(detail)}\n  https://pancake.vn/{p}?c_id={conv}")
        if len(fails) > MAX_FAIL_LINES:
            lines.append(f"… và {len(fails) - MAX_FAIL_LINES} lần lỗi trước đó")
    else:
        lines += ["", "Không có lần gửi nào bị lỗi 👍"]
    return "\n".join(lines)


async def send(conn, now: datetime | None = None) -> str:
    from app import worker
    text = await build(conn, now)
    await worker.alert(text)
    return text


async def loop(conn) -> None:
    """Mỗi 5 phút: đã qua giờ báo cáo mà hôm nay chưa gửi → gửi (khởi động lại muộn vẫn gửi bù, không gửi 2 lần)."""
    if config.BROWSER_REPORT_HOUR < 0:
        return
    await asyncio.sleep(120)
    while True:
        try:
            now = datetime.now(config.TZ)
            day = now.date().isoformat()
            if (browser_sender.enabled() and now.hour >= config.BROWSER_REPORT_HOUR
                    and not db.report_sent(conn, REPORT, day)):
                db.mark_report_sent(conn, REPORT, day)
                await send(conn, now)
                log.info("Đã gửi báo cáo nick phụ %s", day)
        except Exception:
            log.exception("Báo cáo nick phụ lỗi")
        await asyncio.sleep(CHECK_EVERY)
