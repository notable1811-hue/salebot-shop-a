"""Báo cáo chi phí AI mỗi tối qua Telegram.

Hai nguồn số:
- Bot tự đếm (bảng cost_day + cost_extra): có ngay, theo từng page — là ước tính theo bảng giá.
- Anthropic (Usage and Cost Analytics API, cần khóa Admin): số tiền chính xác Anthropic tính, giống trang
  platform.claude.com → Cost, nhưng cập nhật chậm 4–24 giờ, nên hôm nay thường chưa đủ.
Ngày luôn tính theo giờ Thái Lan (Anthropic tính theo giờ UTC → cộng theo từng giờ rồi gom lại).
"""
import asyncio
import calendar
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import anthropic

from app import config
from app.data.sheet_sync import store as sheet_store
from app.store import db

log = logging.getLogger(__name__)
REPORT = "chi_phi"
CHECK_EVERY = 300  # giây
KIND_NAMES = {"dich": "dịch cho sale", "khai_bao": "khai báo sản phẩm"}
_WEEKDAYS = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"]


def _tax(x: float) -> float:
    """Số tiền trong báo cáo đã cộng thuế (COST_TAX_RATE) — đúng số phải trả."""
    return x * (1 + config.COST_TAX_RATE)


def _usd(x: float, tax: bool = True) -> str:
    return f"${_tax(x) if tax else x:,.2f}"


def _vnd(x: float) -> str:
    v = round(_tax(x) * config.USD_VND / 1000) * 1000
    return f"{v:,.0f}đ".replace(",", ".")


def _dm(day: str) -> str:
    return f"{day[8:10]}/{day[5:7]}"


def _page_name(page_id: str) -> str:
    try:
        return (sheet_store.get().page(page_id) or {}).get("ten_page") or page_id
    except Exception:
        return page_id


def bot_day(conn, day: str) -> dict:
    """Số bot tự đếm cho 1 ngày (giờ Thái)."""
    r = db.one(conn, "SELECT usd, turns FROM cost_day WHERE day=?", (day,))
    extra = {k: (u or 0.0, c or 0) for k, u, c in
             db.rows(conn, "SELECT kind, usd, calls FROM cost_extra WHERE day=?", (day,))}
    # drafts.at là giờ UTC → đổi sang ngày Thái
    pages = db.rows(conn, "SELECT page_id, SUM(cost_usd), COUNT(*) FROM drafts WHERE date(at, '+7 hours')=? "
                          "GROUP BY page_id ORDER BY 2 DESC", (day,))
    reply = r[0] if r else 0.0
    return {"reply_usd": reply, "turns": r[1] if r else 0, "extra": extra,
            "total": reply + sum(u for u, _ in extra.values()),
            "pages": [(p, u or 0.0, n) for p, u, n in pages]}


def bot_days(conn, days: list[str]) -> dict[str, float]:
    return {d: bot_day(conn, d)["total"] for d in days}


def _bkk_day_start_utc(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=config.TZ).astimezone(timezone.utc)


async def anthropic_cost(start_day: date, now: datetime) -> dict:
    """Chi phí thật theo từng ngày Thái từ Anthropic. Trả {"days": {ngày: usd}, "refreshed": datetime|None,
    "keys": {tên khóa: usd}}. amount là xu (cent), dạng chuỗi."""
    client = anthropic.AsyncAnthropic(api_key=config.ANTHROPIC_ADMIN_KEY, max_retries=2)
    starting = _bkk_day_start_utc(start_day)
    ending = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    page = await client.beta.organization.analytics.cost.list(
        starting_at=starting, ending_at=ending, time_bucket_width="1h", group_by=["api_key_id"], limit=1000)
    refreshed = page.data_refreshed_at
    days: dict[str, float] = defaultdict(float)
    by_key: dict[str, float] = defaultdict(float)
    async for item in page:
        usd = float(item.cost.amount or 0) / 100
        d = item.starting_at.astimezone(config.TZ).date().isoformat()
        days[d] += usd
        by_key[item.group.api_key_id or "khác"] += usd
    names = {}
    try:
        async for k in client.beta.organization.api_keys.list(limit=100):
            hint = (k.partial_key_hint or "")[-4:]
            mine = hint and config.ANTHROPIC_API_KEY.endswith(hint)
            names[k.id] = f"{k.name}{' (bot)' if mine else ''}"
    except Exception:
        log.warning("Không đọc được danh sách khóa API (chỉ ảnh hưởng tên khóa trong báo cáo)")
    return {"days": dict(days), "refreshed": refreshed,
            "keys": {names.get(k, k): v for k, v in sorted(by_key.items(), key=lambda x: -x[1])}}


async def build(conn, now: datetime | None = None) -> str:
    now = (now or datetime.now(config.TZ)).astimezone(config.TZ)
    today = now.date()
    t = today.isoformat()
    b = bot_day(conn, t)
    lines = [f"📊 CHI PHÍ AI — {_WEEKDAYS[today.weekday()]} {today:%d/%m}",
             f"(Mọi số tiền đã gồm {config.COST_TAX_RATE:.0%} thuế)" if config.COST_TAX_RATE else "", "",
             f"Hôm nay (bot tự đếm, đến {now:%H:%M}): {_usd(b['total'])} ≈ {_vnd(b['total'])}",
             f"• Trả lời khách: {_usd(b['reply_usd'])} · {b['turns']:,} lượt · {len(b['pages'])} page".replace(",", ".")]
    for kind, (usd, calls) in sorted(b["extra"].items()):
        lines.append(f"• {KIND_NAMES.get(kind, kind).capitalize()}: {_usd(usd)} · {calls} lần")
    if b["pages"]:
        top = " · ".join(f"{_page_name(p)} {_usd(u)}" for p, u, _ in b["pages"][:5])
        lines.append(f"• Page tốn nhất: {top}")

    week = [(today - timedelta(days=i)).isoformat() for i in range(7, 0, -1)]   # 7 ngày trước hôm nay
    bot_week = bot_days(conn, week)
    lines += ["", "Số chính xác từ Anthropic (giống trang platform.claude.com):"]
    exact = None
    if not config.ANTHROPIC_ADMIN_KEY:
        lines.append("• Chưa có: cần khóa Admin API (ANTHROPIC_ADMIN_KEY) trên máy chủ.")
    else:
        try:
            month_start = today.replace(day=1)
            exact = await anthropic_cost(min(month_start, today - timedelta(days=7)), now)
        except Exception as e:
            log.exception("Không lấy được chi phí từ Anthropic")
            lines.append(f"• Lỗi khi hỏi Anthropic: {type(e).__name__}: {str(e)[:150]}")
    if exact is not None:
        refreshed = exact["refreshed"].astimezone(config.TZ) if exact["refreshed"] else None
        days = exact["days"]
        for d in week:
            complete = refreshed is not None and refreshed >= datetime.fromisoformat(d).replace(
                tzinfo=config.TZ) + timedelta(days=1)
            mark = "" if complete else " (chưa đủ)"
            lines.append(f"• {_dm(d)}: {_usd(days.get(d, 0.0))} ≈ {_vnd(days.get(d, 0.0))}{mark}"
                         f" — bot đếm {_usd(bot_week[d])}")
        if days.get(t):
            lines.append(f"• Hôm nay đến {refreshed:%H:%M}: {_usd(days[t])}" if refreshed else
                         f"• Hôm nay: {_usd(days[t])}")
        month = sum(v for d, v in days.items() if d >= today.replace(day=1).isoformat())
        lines.append(f"• Tháng {today.month} đến nay: {_usd(month)} ≈ {_vnd(month)}")
        if len(exact["keys"]) > 1:
            lines.append("• Theo khóa API: " + " · ".join(f"{k} {_usd(v)}" for k, v in exact["keys"].items()))
        lines.append(f"(Anthropic cập nhật chậm 4–24 giờ; đã có số đến "
                     f"{refreshed:%H:%M %d/%m})" if refreshed else "(Anthropic chưa có số cho khoảng này)")
        full = [days.get(d, 0.0) for d in week
                if refreshed and refreshed >= datetime.fromisoformat(d).replace(tzinfo=config.TZ) + timedelta(days=1)]
    else:
        full = []
    if not full:
        full = [bot_week[d] for d in week if bot_week[d] > 0]
        src = "bot đếm"
    else:
        src = "Anthropic"
    if full:
        avg = sum(full) / len(full)
        n_days = calendar.monthrange(today.year, today.month)[1]
        lines += ["", f"Trung bình {len(full)} ngày gần nhất ({src}): {_usd(avg)}/ngày ≈ {_vnd(avg)}",
                  f"Dự kiến tháng {today.month}: ~{_usd(avg * n_days)} ≈ {_vnd(avg * n_days)}"]
    lines += ["", f"Giới hạn bot tự dừng {_usd(config.DAILY_COST_LIMIT_USD, tax=False)}/ngày (chưa thuế) — hôm nay đã dùng "
                  f"{b['total'] / config.DAILY_COST_LIMIT_USD:.0%}. Tỷ giá tạm tính {config.USD_VND:,.0f}đ/USD."
                  .replace(",", ".")]
    return "\n".join(lines)


async def send(conn, now: datetime | None = None) -> str:
    from app import worker
    text = await build(conn, now)
    await worker.alert(text, chat_id=config.TELEGRAM_COST_CHAT_ID)
    return text


async def loop(conn) -> None:
    """Mỗi 5 phút: đã qua giờ báo cáo mà hôm nay chưa gửi → gửi (khởi động lại muộn vẫn gửi bù, không gửi 2 lần)."""
    if config.COST_REPORT_HOUR < 0:
        return
    await asyncio.sleep(90)
    while True:
        try:
            now = datetime.now(config.TZ)
            day = now.date().isoformat()
            if now.hour >= config.COST_REPORT_HOUR and not db.report_sent(conn, REPORT, day):
                db.mark_report_sent(conn, REPORT, day)
                await send(conn, now)
                log.info("Đã gửi báo cáo chi phí %s", day)
        except Exception:
            log.exception("Báo cáo chi phí lỗi")
        await asyncio.sleep(CHECK_EVERY)
