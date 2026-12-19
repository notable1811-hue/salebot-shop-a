"""Bot trả lời BÌNH LUẬN (chủ shop duyệt cách B, 23/11).

Khách bình luận dưới bài viết/quảng cáo của page bật cột PAGES.binh_luan:
1. Chờ COMMENT_DELAY giây (để Botcake / sale làm trước, gom các bình luận liền nhau).
2. Bỏ qua nếu: page đã trả lời bình luận, bình luận đã được nhắn riêng, có thẻ dừng (SALE n / Cần sale),
   bình luận quá cũ, hoặc đã xử lý rồi.
3. AI soạn 1 tin nhắn riêng (Facebook chỉ cho 1 tin chữ trước khi khách trả lời): chào tên, trả lời câu hỏi,
   giá, màu, hỏi chiều cao/cân nặng. Chỉ được dùng tool ĐỌC + chuyển sale.
4. Gửi tin nhắn riêng → trả lời công khai ngắn dưới bình luận ("đã nhắn tin cho bạn").
   Khách chê / khiếu nại → không trả lời công khai, gắn "Cần sale" + báo Telegram.
Khách trả lời trong Messenger → hội thoại tin nhắn bình thường, bot tiếp tục như mọi khách khác.
"""
import asyncio
import json
import logging
import random
import re
from datetime import datetime, timedelta, timezone

from app import browser_report, config, worker
from app.agent import output_filter, prompt, runner
from app.agent.tools import ToolContext, chest_first, dumps, run_tool
from app.data.catalog import Catalog
from app.data.sheet_sync import _truthy
from app.data.sheet_sync import store as sheet_store
from app.logic import rules
from app.pancake import browser_sender
from app.pancake.pages_api import clean_text
from app.store import db

log = logging.getLogger(__name__)

COMMENT_DELAY = 60          # giây chờ trước khi xử lý bình luận
MAX_AGE = timedelta(hours=24)   # bình luận cũ hơn thì để sale lo
READ_TOOLS = {"find_product", "get_product", "check_stock", "faster_options", "recommend_size", "size_chart",
              "quote_price", "handoff_to_sale"}
_timers: dict[str, asyncio.Task] = {}

PUBLIC_REPLIES = {
    "nu": ["แอดมินส่งรายละเอียดให้ทางแชทแล้วนะคะ 💌", "ทักแชทไปแล้วนะคะ รบกวนเช็คข้อความด้วยค่ะ 💕",
           "ส่งราคาและรายละเอียดให้ทางข้อความแล้วค่ะ 😊"],
    "nam": ["แอดมินส่งรายละเอียดให้ทางแชทแล้วนะครับ 💌", "ทักแชทไปแล้วนะครับ รบกวนเช็คข้อความด้วยครับ 🙏",
            "ส่งราคาและรายละเอียดให้ทางข้อความแล้วครับ 😊"],
}

# Nhắn riêng bị Facebook chặn (#2022…) → mời khách nhắn tin cho page ngay dưới bình luận (anh duyệt 1/12)
INVITE_REPLIES = {
    "nu": ["สนใจสอบถามราคาและรายละเอียด ทักแชทเพจได้เลยนะคะ แอดมินตอบไวค่ะ 💌",
           "รบกวนคุณลูกค้าทักแชทเพจมานะคะ แอดมินจะส่งราคาและรายละเอียดให้ค่ะ 😊"],
    "nam": ["สนใจสอบถามราคาและรายละเอียด ทักแชทเพจได้เลยนะครับ แอดมินตอบไวครับ 💌",
            "รบกวนคุณลูกค้าทักแชทเพจมานะครับ แอดมินจะส่งราคาและรายละเอียดให้ครับ 😊"],
}

INSTRUCTION = """This customer wrote a PUBLIC COMMENT under the shop's Facebook post (shown in <comment>).
Write the ONE private Messenger message the shop sends back to this comment.
Facebook rules for this message: only ONE text message is allowed until the customer replies, and NO photos can
be sent now. So:
- Greet the customer by name, then answer what the comment asks (use the tools: get_product, recommend_size …).
- Give the price of 1 piece and the combo promotions, the colors, and ask height + weight (and the color they like)
  so you can recommend a size. PANTS (product type "quan"): ask the waist in inches instead of height + weight.
  WOMEN'S TOPS (size_ask_chest_first = true in the context, owner 14/12): ask ONLY the chest in inches (e.g.
  "รอบอกกี่นิ้วคะ"), never height or weight. Keep it short: at most 7 short lines, emojis ok, no Markdown.
- Never mention photos, pictures or the size-chart image, and never say you sent anything.
- Use the product of this post (product_of_this_post). If it is null and the page sells several products,
  briefly introduce the page products and ask which one they like.
- If the comment is a complaint (wrong item, not as pictured, scam, late or missing parcel, refund, bad quality,
  "fabric is a different world" / ผ้าคนละโลก, slang or swear words) or rude, call handoff_to_sale with the concrete reason and write nothing.
- Praise, emoji or spam ("สวยจ้า", "สวยมาก", only tagging friends): never hand off; thank them in a few words and still send a short friendly intro of the product + price.
Return only the message text."""


# Review 4/12 (anh duyệt mục 4): "ผ้าคนละโลกเลยเยดเข้" (chê + chửi) bị bot trả lời công khai "đã nhắn tin".
# Bình luận có từ chê / chửi thề → chuyển sale ngay, không để AI quyết.
_COMPLAINT = re.compile(r"ไม่ตรงปก|คนละโลก|คนละเรื่อง|หลอก(?!ไหม|มั้ย|มั๊ย|รึเปล่า|หรือเปล่า)|โกง|มิจฉา|ห่วย|ขยะ|ไม่คุ้ม|เสียดายเงิน|อย่าซื้อ|คืนเงิน|ส่งผิด"
                        r"|ยังไม่ได้(?:รับ)?ของ|ไม่ได้รับของ|ของไม่มา|ผ้าไม่ดี|ของไม่ดี|ไม่เหมือนรูป|ไม่เหมือนในรูป"
                        r"|เย็?ด|เหี้ย|สัส|สัด(?!ส่วน)|ควย|แม่ง|ระยำ|ชิบหาย|ฉิบหาย|เฮงซวย|กาก(?!ี)"
                        # Review 16/12 (anh duyệt mục 4.4, S Zone): "เสื้อไม่มีจริง… เอาสีอื่นส่งมาแทน", "วอก", "ตอแหล"
                        r"|ไม่มีจริง(?!ๆ|หรอ|เหรอ|หรือ|ไหม|มั้ย)|ส่ง(?:มา)?แทน(?![^|]{0,6}(?:ได้|ไหม|มั้ย|มัย))|(?:สี|ตัว|แบบ)อื่น[^|]{0,12}?แทน(?![^|]{0,6}(?:ได้|ไหม|มั้ย|มัย))|วอก|ตอแหล|ขี้โม้|โกหก")


def complaint_comment(texts: list[str]) -> str | None:
    """Bình luận chê / khiếu nại / chửi thề → trích đoạn khớp, không thì None."""
    m = _COMPLAINT.search(re.sub(r"\s+", "", " ".join(texts or [])))
    return m.group(0) if m else None


def enabled(data, page_id: str) -> bool:
    p = data.page(page_id) or {}
    return data.page_active(page_id)[0] and _truthy(p.get("binh_luan"))


def on_comment_webhook(body: dict) -> None:
    """Gọi từ worker.on_webhook với sự kiện messaging của hội thoại COMMENT. Không chặn."""
    page_id = str(body.get("page_id") or "")
    data = body.get("data") or {}
    conv_id = (data.get("conversation") or {}).get("id")
    msg = data.get("message") or {}
    if not conv_id or str((msg.get("from") or {}).get("id") or "") in ("", page_id):
        return
    try:
        if not enabled(sheet_store.get(), page_id):
            return
    except Exception:
        return
    schedule(page_id, conv_id)


def schedule(page_id: str, conv_id: str, delay: float = COMMENT_DELAY) -> None:
    old = _timers.get(conv_id)
    if old and not old.done():
        old.cancel()
    _timers[conv_id] = asyncio.get_running_loop().create_task(_delayed(page_id, conv_id, delay))


async def _delayed(page_id: str, conv_id: str, delay: float) -> None:
    try:
        await asyncio.sleep(delay)
        await worker.wait_ready()
        lock = worker._locks.setdefault(conv_id, asyncio.Lock())
        async with lock:
            await handle(page_id, conv_id)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.exception("Xử lý bình luận %s lỗi", conv_id)
        await worker.alert(f"⚠️ Salebot lỗi khi trả lời bình luận {conv_id}: {type(e).__name__}: {e}")


def _already_done(conv_id: str) -> bool:
    return bool(db.one(worker._conn, "SELECT 1 FROM drafts WHERE conv_id=? AND note LIKE 'bình luận%'", (conv_id,)))


def skip_reason(msgs: list[dict], page_id: str, tag_names: set[str], now: datetime) -> str | None:
    """Lý do KHÔNG xử lý bình luận này (None = xử lý)."""
    cust = [m for m in msgs if str((m.get("from") or {}).get("id")) != page_id]
    if not cust:
        return "không có bình luận của khách"
    if any(str((m.get("from") or {}).get("id")) == page_id for m in msgs):
        return "page đã trả lời bình luận"
    if any(m.get("private_reply_conversation") for m in cust):
        return "đã nhắn riêng cho khách"
    if not any(m.get("can_reply_privately") for m in cust):
        return "Facebook không cho nhắn riêng"
    if any(m.get("is_removed") for m in cust[-1:]):
        return "bình luận đã bị xóa"
    stop = rules.stop_reason(tag_names)
    if stop:
        return stop
    try:
        if now - rules.parse_ts(cust[-1].get("inserted_at", "")) > MAX_AGE:
            return "bình luận quá cũ"
    except Exception:
        pass
    return None


async def _chatting_in_inbox(page_id: str, customer_id: str) -> bool:
    """Page (sale/bot) đã nhắn khách này trong Messenger 24 giờ qua → không nhắn riêng thêm (tránh trùng).
    Hội thoại tin nhắn của khách có mã "{page_id}_{mã khách}"."""
    if not customer_id:
        return False
    try:
        d = await worker.pages.messages(page_id, f"{page_id}_{customer_id}")
    except Exception:
        return False
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    for m in d.get("messages") or []:
        if str((m.get("from") or {}).get("id")) != page_id or str(m.get("id") or "").startswith("ad-"):
            continue
        if not clean_text(m.get("message")) and not m.get("attachments"):
            continue
        try:
            if rules.parse_ts(m.get("inserted_at", "")) >= cutoff:
                return True
        except Exception:
            continue
    return False


def _post_ids(d: dict, conv: dict | None) -> tuple[str, list[str]]:
    """(post_id đầy đủ để nhắn riêng, các mã bài viết/reel để tìm sản phẩm)."""
    post = d.get("post") or {}
    full = str(post.get("id") or (conv or {}).get("post_id") or "")
    ids = set()
    if full:
        ids |= {full, full.split("_")[-1]}
    att = post.get("attachments") or {}
    for x in [*(att.get("ids") or []), (att.get("target") or {}).get("id")]:
        if x:
            ids.add(str(x).split("_")[-1])
    for pid in list(ids):
        r = db.one(worker._conn, "SELECT target_id FROM post_map WHERE post_id=?", (pid,))
        if r:
            ids.add(r[0])
    return full, sorted(ids)


def _record(page_id, conv_id, mode, text, reply, actions, calls, cost, note) -> None:
    db.execute(worker._conn, "INSERT INTO drafts (at, page_id, conv_id, mode, customer_text, reply, actions, "
                             "tool_calls, cost_usd, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
               (db.now_iso(), page_id, conv_id, mode, text, reply, dumps(actions), dumps(calls), cost, note))


async def handle(page_id: str, conv_id: str, dry_run: bool = False) -> dict:
    """Xử lý 1 hội thoại bình luận. dry_run=True: chỉ soạn, không gửi, không ghi DB (để thử)."""
    if config.BOT_KILL_SWITCH:
        return {"skip": "kill switch"}
    data = sheet_store.get()
    if not dry_run and not enabled(data, page_id):
        return {"skip": "page chưa bật trả lời bình luận"}
    if not dry_run and _already_done(conv_id):
        return {"skip": "đã xử lý"}
    mode = data.page_active(page_id)[1]
    d = await worker.pages.messages(page_id, conv_id)
    msgs = sorted(d.get("messages", []), key=lambda m: m.get("inserted_at", ""))
    row = db.one(worker._conn, "SELECT tag_ids FROM conv_tags WHERE conv_id=?", (conv_id,))
    by_id = {v: k for k, v in (await worker.pages.tag_ids(page_id)).items()}
    tag_names = {by_id[t] for t in (json.loads(row[0]) if row else []) if t in by_id}
    why = skip_reason(msgs, page_id, tag_names, datetime.now(timezone.utc))
    if why:
        return {"skip": why}

    cust = [m for m in msgs if str((m.get("from") or {}).get("id")) != page_id]
    last = cust[-1]
    customer = last.get("from") or {}
    if not dry_run and await _chatting_in_inbox(page_id, str(customer.get("id") or "")):
        return {"skip": "khách đang nhắn tin với page"}
    texts = [clean_text(m.get("message")) for m in cust if clean_text(m.get("message"))]
    bad = complaint_comment(texts)
    if bad:
        reason = f"Bình luận chê / khiếu nại (\"{bad}\") → sale trả lời"
        out = {"comment": "\n".join(texts), "product": None, "reply": "", "handoff": reason, "cost": 0, "error": None}
        if dry_run:
            return out
        _record(page_id, conv_id, mode, "\n".join(texts), "[NO_REPLY]", [], [], 0, "bình luận → chuyển sale (chê)")
        if mode == "live":
            worker._customer_names[conv_id] = customer.get("name") or "?"
            await worker._safe_tag(page_id, conv_id, "Cần sale", True)
            await worker._safe_unread(page_id, conv_id)
            await worker.sale_alert(page_id, conv_id, "🙋 BÌNH LUẬN CẦN SALE XỬ LÝ", reason,
                                    extra=f"Bình luận: {' '.join(texts)[:200]}")
        return out
    full_post, post_ids = _post_ids(d, None)
    page = data.page(page_id) or {}
    gender = str(page.get("xung_ho_mac_dinh", "nu")).strip().lower() or "nu"
    main_codes = [c for c in re.split(r"[,\s;]+", str(page.get("ma_sp_ban") or "")) if c]
    extra_codes = [c for c in re.split(r"[,\s;]+", str(page.get("ma_sp_goi_y") or "")) if c]
    catalog = Catalog(data, main_codes + extra_codes if main_codes else [], page_id)
    catalog.use_post_photos([], post_ids)   # bài viết có bộ ảnh riêng (tab BO_ANH)
    found = catalog.identify(texts, [], post_ids)
    main_set = {re.sub(r"[\s-]", "", c).upper() for c in main_codes}
    mains = [p for p in catalog.products if not main_set or p.short in main_set or p.ma_sp in main_set]
    product = found[0] if found else (mains[0] if len(mains) == 1 else None)

    ctx = ToolContext(page_id=page_id, conv_id=conv_id, customer_type="moi", catalog=catalog, pos=worker.pos,
                      mode="shadow")
    context = {
        "page": page.get("ten_page"), "page_default_gender": gender,
        "customer_name": customer.get("name"),
        "product_of_this_post": product.short if product else None,
        "size_ask_chest_first": (bool(product) and chest_first(product)) or None,
        "page_products": [{"code": p.short, "name": p.ten_thai} for p in mains][:10],
        "collection_sold_together": await worker.collection_context(ctx, product),
        "post_text": clean_text((d.get("post") or {}).get("message"))[:300],
        "today_bangkok": datetime.now(config.TZ).strftime("%Y-%m-%d %H:%M"),
    }
    comment = "\n".join(f"[{worker._fmt_time(m.get('inserted_at', ''))}] {clean_text(m.get('message'))}"
                        + (" [รูปภาพ/สติกเกอร์]" if m.get("attachments") else "") for m in cust[-5:])
    content = [{"type": "text", "text": f"<context>\n{dumps(context)}\n</context>\n\n<comment>\n{comment}\n"
                                         f"</comment>\n\n{INSTRUCTION}"}]
    result = await runner.run_agent(prompt.build_system(data, gender), content, ctx, only_tools=READ_TOOLS,
                                    allow_english=output_filter.is_english(" ".join(texts)))
    result.messages = await worker.with_shipping(ctx, result, product)
    text = worker.without_photo_claims("\n".join(result.messages)) if result.messages else ""
    text = worker.fix_particles(text, gender).strip()
    if not dry_run:
        db.add_cost(worker._conn, worker.today(), result.cost_usd)
    handoff = next((a for a in ctx.actions if a["type"] == "handoff"), None)
    out = {"comment": comment, "product": product.short if product else None, "reply": text,
           "handoff": handoff["reason"] if handoff else None, "cost": result.cost_usd, "error": result.error}
    if dry_run:
        return out

    customer_text = "\n".join(texts)
    if handoff or not text:
        reason = handoff["reason"] if handoff else f"Bot không soạn được tin trả lời bình luận ({result.error or 'trống'})"
        _record(page_id, conv_id, mode, customer_text, "[NO_REPLY]", ctx.actions, result.tool_calls,
                result.cost_usd, "bình luận → chuyển sale")
        if mode == "live":
            worker._customer_names[conv_id] = customer.get("name") or "?"
            await worker._safe_tag(page_id, conv_id, "Cần sale", True)
            await worker._safe_unread(page_id, conv_id)
            await worker.sale_alert(page_id, conv_id, "🙋 BÌNH LUẬN CẦN SALE XỬ LÝ", reason,
                                    extra=f"Bình luận: {customer_text[:200]}")
        return out

    public = random.choice(PUBLIC_REPLIES["nam" if gender == "nam" else "nu"])
    note = "bình luận"
    if mode == "live":
        try:
            mid = await worker.pages.private_reply(page_id, conv_id, full_post, str(last.get("id")),
                                                   str(customer.get("id")), text)
            if mid:
                db.execute(worker._conn, "INSERT OR IGNORE INTO bot_messages VALUES (?, ?, ?)",
                           (mid, conv_id, db.now_iso()))
        except Exception as e:
            log.warning("Nhắn riêng từ bình luận %s lỗi: %s", conv_id, e)
            invite = random.choice(INVITE_REPLIES["nam" if gender == "nam" else "nu"])
            try:
                mid = await worker.pages.reply_comment(page_id, conv_id, str(last.get("id")), invite)
                if mid:
                    db.execute(worker._conn, "INSERT OR IGNORE INTO bot_messages VALUES (?, ?, ?)",
                               (mid, conv_id, db.now_iso()))
                _record(page_id, conv_id, mode, customer_text, f"[công khai] {invite}", ctx.actions,
                        result.tool_calls, result.cost_usd,
                        f"bình luận: nhắn riêng lỗi ({str(e)[:80]}) → trả lời công khai mời nhắn tin")
                return {**out, "public": invite, "error": str(e)}
            except Exception as e2:
                log.warning("Trả lời công khai bình luận %s cũng lỗi: %s", conv_id, e2)
            _record(page_id, conv_id, mode, customer_text, text, ctx.actions, result.tool_calls, result.cost_usd,
                    "bình luận: nhắn riêng lỗi → chuyển sale")
            worker._customer_names[conv_id] = customer.get("name") or "?"
            await worker._safe_tag(page_id, conv_id, "Cần sale", True)
            await worker._safe_unread(page_id, conv_id)
            await worker.sale_alert(page_id, conv_id, "🚫 BOT KHÔNG NHẮN RIÊNG ĐƯỢC KHÁCH BÌNH LUẬN",
                                    worker._why(e), thai=text[:600])
            return {**out, "error": str(e)}
        await asyncio.sleep(random.uniform(2, 4))
        try:
            mid = await worker.pages.reply_comment(page_id, conv_id, str(last.get("id")), public)
            if mid:
                db.execute(worker._conn, "INSERT OR IGNORE INTO bot_messages VALUES (?, ?, ?)",
                           (mid, conv_id, db.now_iso()))
        except Exception as e:   # tin riêng đã tới khách → chỉ ghi lại, không chuyển sale
            log.warning("Trả lời công khai bình luận %s lỗi: %s", conv_id, e)
            note += f"; trả lời công khai lỗi: {str(e)[:120]}"
    _record(page_id, conv_id, mode, customer_text, f"{text}\n---\n[công khai] {public}", ctx.actions,
            result.tool_calls, result.cost_usd, note)
    if mode == "live" and product and customer.get("id") and browser_sender.enabled():
        asyncio.get_running_loop().create_task(
            photos_via_browser(ctx, product, page_id, f"{page_id}_{customer['id']}"))
    return {**out, "public": public}


PHOTO_DELAY = 20   # chờ hội thoại Messenger (tạo từ tin nhắn riêng) có trên Pancake rồi mới mở bằng nick phụ


async def comment_photos(ctx: ToolContext, product) -> list[str]:
    """Ảnh báo giá của sản phẩm (giống lúc bot báo giá trong Messenger: mỗi màu 1 ảnh / ảnh tổng hợp)."""
    saved = ctx.actions
    ctx.actions = []
    try:
        await run_tool(ctx, "send_images", {"code": product.short, "kind": "product", "color": None})
        return [u for a in ctx.actions if a.get("type") == "send_images" for u in a.get("images") or []]
    finally:
        ctx.actions = saved


async def photos_via_browser(ctx: ToolContext, product, page_id: str, inbox_id: str) -> bool:
    """Chủ shop yêu cầu 15/12: khách bình luận → sau tin nhắn riêng, nick phụ gửi ảnh sản phẩm vào Messenger.
    (Facebook chỉ cho page gửi 1 tin chữ qua API; ảnh gửi qua trình duyệt.) Lỗi thì chỉ ghi lại, không báo sale."""
    try:
        images = await comment_photos(ctx, product)
        if not images:
            return False
        await asyncio.sleep(PHOTO_DELAY)
        await browser_sender.send_images(worker.pages, page_id, inbox_id, images)
        log.info("Bình luận: nick phụ đã gửi %d ảnh vào %s", len(images), inbox_id)
        browser_report.record(worker._conn, page_id, inbox_id, "binh_luan_anh", True)
        return True
    except Exception as e:
        log.warning("Bình luận: nick phụ gửi ảnh vào %s lỗi: %s", inbox_id, e)
        browser_report.record(worker._conn, page_id, inbox_id, "binh_luan_anh", False, str(e))
        return False


async def recover(hours: int = 6) -> list[str]:
    """Khi khởi động lại: bình luận trong N giờ qua (theo webhook đã lưu) chưa xử lý → hẹn xử lý lại."""
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    first_id = db.first_raw_id_since(worker._conn, since)
    with db._lock:
        rows = worker._conn.execute("SELECT body FROM raw_webhooks WHERE id>=? AND body LIKE '%\"COMMENT\"%'",
                                    (first_id,)).fetchall()
    data = sheet_store.get()
    todo: dict[str, str] = {}
    for (raw,) in rows:
        try:
            b = json.loads(raw)
        except Exception:
            continue
        if b.get("event_type") != "messaging":
            continue
        page_id = str(b.get("page_id") or "")
        conv = (b.get("data") or {}).get("conversation") or {}
        sender = str((((b.get("data") or {}).get("message") or {}).get("from") or {}).get("id") or "")
        if conv.get("type") == "COMMENT" and conv.get("id") and sender != page_id and enabled(data, page_id):
            todo[conv["id"]] = page_id
    for i, (cid, pid) in enumerate(todo.items()):
        if not _already_done(cid):
            schedule(pid, cid, delay=5 + 2 * i)
    return list(todo)
