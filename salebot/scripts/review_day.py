"""Gom hội thoại bot đã xử lý trong N giờ qua thành 1 file Markdown để review.

Chạy trong container:  python -m scripts.review_day [số_giờ=24]
Ghi ra data/reviews/<thời điểm>.md và in đường dẫn. Chỉ ĐỌC, không gửi gì cho khách.
"""
import asyncio
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from app import config
from app.pancake.pages_api import PagesClient, clean_text
from app.store import db


def _load_page_names() -> dict:
    """Tên page để báo cáo dễ đọc: file <DATA_DIR>/page_names.json dạng {"<page_id>": "Tên page"}.
    Không có file → báo cáo dùng page_id."""
    f = config.DATA_DIR / "page_names.json"
    try:
        return {str(k): str(v) for k, v in json.loads(f.read_text(encoding="utf-8")).items()}
    except Exception:
        return {}


PAGE_NAMES = _load_page_names()


def _bkk(ts: str) -> str:
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "")[:26])
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(config.TZ).strftime("%d/%m %H:%M")
    except Exception:
        return str(ts)[:16]


def _who(m: dict, page_id: str, bot_ids: set) -> str:
    frm = m.get("from") or {}
    if str(frm.get("id")) != page_id:
        return "KHÁCH"
    if str(m.get("id")) in bot_ids or "(Public API)" in str(frm.get("admin_name") or ""):
        return "BOT"
    if frm.get("admin_name"):
        return f"SALE {frm.get('admin_name')}"
    return "TỰ ĐỘNG"


async def main(hours: int) -> str:
    conn = db.connect(config.DATA_DIR)
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    rows = conn.execute("SELECT at, page_id, conv_id, mode, customer_text, reply, actions, tool_calls, cost_usd, note "
                        "FROM drafts WHERE at>=? ORDER BY id", (since,)).fetchall()
    bot_ids = {r[0] for r in conn.execute("SELECT msg_id FROM bot_messages WHERE at>=?", (since,))}
    orders = conn.execute("SELECT conv_id, at, total, mode, items FROM orders WHERE at>=?", (since,)).fetchall()
    cost = conn.execute("SELECT day, usd, turns FROM cost_day ORDER BY day DESC LIMIT 2").fetchall()

    by_conv: dict[tuple, list] = defaultdict(list)
    for r in rows:
        by_conv[(r[1], r[2])].append(r)

    out = [f"# Review bot {hours}h — tạo lúc {datetime.now(config.TZ):%d/%m/%Y %H:%M}", "",
           f"- Hội thoại bot xử lý: {len(by_conv)} | lượt trả lời: {len(rows)} | đơn: {len(orders)}",
           f"- Chi phí theo ngày: {cost}", ""]
    stats = defaultdict(lambda: defaultdict(int))
    for (pid, cid), turns in by_conv.items():
        s = stats[PAGE_NAMES.get(pid, pid)]
        s["hoi_thoai"] += 1
        s["luot"] += len(turns)
        s["chuyen_sale"] += any('"handoff"' in (t[6] or "") for t in turns)
        s["chot_don"] += any('"create_order"' in (t[6] or "") for t in turns)
    out.append("| Page | Hội thoại | Lượt | Chuyển sale | Chốt đơn |")
    out.append("|---|---|---|---|---|")
    for name, s in stats.items():
        out.append(f"| {name} | {s['hoi_thoai']} | {s['luot']} | {s['chuyen_sale']} | {s['chot_don']} |")
    out.append("")

    pages = PagesClient()
    for (pid, cid), turns in by_conv.items():
        out.append(f"## {PAGE_NAMES.get(pid, pid)} — {cid} ({turns[0][3]})")
        try:
            d = await pages.messages(pid, cid)
            msgs = sorted(d.get("messages", []), key=lambda m: m.get("inserted_at", ""))
            for m in msgs[-60:]:
                text = clean_text(m.get("message"))
                att = [a.get("type") for a in m.get("attachments") or []]
                if not text and not att:
                    continue
                out.append(f"- `{_bkk(m.get('inserted_at'))}` **{_who(m, pid, bot_ids)}**: {text[:400]}"
                           + (f" [{', '.join(map(str, att))}]" if att else ""))
        except Exception as e:
            out.append(f"- (không đọc được hội thoại: {e})")
        out.append("")
        out.append("<details><summary>Công cụ bot đã gọi</summary>")
        out.append("")
        for t in turns:
            calls = json.loads(t[7] or "[]")
            acts = json.loads(t[6] or "[]")
            out.append(f"- `{_bkk(t[0])}` ${t[8] or 0:.4f} {t[9] or ''}")
            for c in calls:
                out.append(f"  - {c.get('tool')} {json.dumps(c.get('input'), ensure_ascii=False)[:200]} → "
                           f"{json.dumps(c.get('output'), ensure_ascii=False)[:300]}")
            for a in acts:
                a = {k: v for k, v in a.items() if k != "payload"}
                out.append(f"  - HÀNH ĐỘNG {json.dumps(a, ensure_ascii=False)[:300]}")
        out.append("</details>")
        out.append("")
        await asyncio.sleep(0.3)  # giới hạn 5 yêu cầu/giây/page

    path = config.DATA_DIR / "reviews" / f"{datetime.now(config.TZ):%Y%m%d-%H%M}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out), encoding="utf-8")
    return str(path)


if __name__ == "__main__":
    print(asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 24)))
