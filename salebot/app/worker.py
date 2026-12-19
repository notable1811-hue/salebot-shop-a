"""Nhận sự kiện webhook → gom tin 15 giây → chạy AI → shadow: ghi nháp / live: gửi thật.

Luồng (kế hoạch mục 3, 8, 10):
1. Tin KHÁCH đến → hẹn xử lý sau DEBOUNCE_SECONDS (tin mới đến thì hẹn lại).
2. Mỗi hội thoại có khóa riêng, không chạy 2 lượt cùng lúc.
3. Kiểm tra: công tắc khẩn cấp, page đang chạy, thẻ dừng, nhân viên vừa nhắn, giới hạn lượt/chi phí.
4. Đọc lại hội thoại từ Pancake, dựng ngữ cảnh, chạy AI.
5. shadow → ghi SHADOW_LOG; live → gửi tin, ảnh, thẻ (đơn đã tạo ngay trong tool).
"""
import asyncio
import base64
import difflib
import io
from html import escape as _esc
import json
import logging
import random
import re
from datetime import datetime, timedelta, timezone

import httpx

import anthropic
from PIL import Image, ImageOps

from app import config
from app.agent import output_filter, prompt, runner
from app.agent.tools import (VOUCHER_DAYS, VOUCHER_NOTE, ToolContext, _photos, asks_height_weight, chest_first, dumps,
                             appointment_note, ensure_hold,
                             is_voucher_message, mentions_voucher, must_offer_discount, price_objection, price_reason,
                             reply_problem, run_tool, wants_each_design)
from app.data.catalog import Catalog
from app.data.sheet_sync import _truthy
from app.data.sheet_sync import store as sheet_store
from app.logic import pricing, rules
from app import browser_report, speech
from app.pancake import browser_sender
from app.pancake.pages_api import PagesClient, clean_text
from app.pancake.pos_api import PosClient
from app.store import db

log = logging.getLogger(__name__)

pages = PagesClient()
pos = PosClient()
_conn = None
_timers: dict[str, asyncio.Task] = {}
# main.py đặt khi khởi động; set() khi đã tải xong Google Sheet. Máy chủ mở cổng nhận webhook ngay,
# tin khách đến sớm chờ ở đây tới khi có dữ liệu Sheet (8/12: trước đây cổng đóng ~100 giây mỗi lần khởi động)
ready: asyncio.Event | None = None
READY_WAIT = 180  # giây; quá hạn vẫn xử lý như trước (Sheet tự tải khi cần)
_locks: dict[str, asyncio.Lock] = {}
# conv_id → lượt đang lên đơn POS. Review 10/12 (anh duyệt mục 1): khách nhắn thêm lúc này thì lượt bị huỷ giữa chừng,
# đơn đã vào POS mà bot "quên" → lượt này không được huỷ, tin mới chờ lượt sau.
_ordering: dict[str, asyncio.Task] = {}
_last_staff_at: dict[str, datetime] = {}
_bot_sending_until: dict[str, datetime] = {}   # tin page đến trong lúc bot đang gửi = tin của bot
STAFF_QUIET = timedelta(hours=12)   # nhân viên nhắn trong 12 giờ qua → bot không chen vào (live)
IMAGE_TRIES = 3
IMAGE_RETRY_WAIT = 5  # Pancake: "Cannot upload content to Facebook" → tải lại lấy content_id mới rồi gửi lại ngay
TEXT_TRIES = 2  # #2022: thử lại 1 lần rồi chuyển sale (sale dùng Pancake v2 vẫn gửi được)
MAX_IMAGES_PER_MESSAGE = 30  # Facebook cho tối đa 30 ảnh / tin
IMAGE_DELAY = (4, 6)  # giây chờ giữa tin chữ và tin ảnh (giống người gửi, đỡ bị Meta coi là spam)
MAX_PAGE_STREAK_FOR_IMAGES = 2  # page đã gửi ≥2 tin liên tiếp mà khách chưa trả lời → lượt này không gửi ảnh
RETRY_WAIT = 20  # giây chờ giữa các lần thử gửi lại khi Facebook từ chối tạm
RESEND_WINDOW = timedelta(minutes=10)  # ảnh đã gửi cho khách trong 10 phút qua → không gửi lại (chủ shop duyệt 23/11)
_sent_images: dict[str, dict[str, datetime]] = {}
HISTORY = 16


async def wait_ready() -> None:
    if ready is not None and not ready.is_set():
        try:
            await asyncio.wait_for(ready.wait(), READY_WAIT)
        except asyncio.TimeoutError:
            log.warning("Chưa tải xong Google Sheet sau %ss khởi động — vẫn xử lý tiếp", READY_WAIT)


def init(conn) -> None:
    global _conn
    _conn = conn
    runner.cost_sink = lambda kind, usd: db.add_extra_cost(conn, today(), kind, usd)


def today() -> str:
    return datetime.now(config.TZ).date().isoformat()


async def alert(text: str, html: bool = False, buttons: list | None = None, chat_id: str = "") -> None:
    """Gửi Telegram. html=True: text đã escape, dùng <code> để bấm là copy. buttons: hàng nút inline."""
    chat_id = chat_id or config.TELEGRAM_CHAT_ID
    if not (config.TELEGRAM_BOT_TOKEN and chat_id):
        return
    body = {"chat_id": chat_id, "text": text[:3500]}
    if html:
        body["parse_mode"] = "HTML"
    if buttons:
        body["reply_markup"] = {"inline_keyboard": [[b] for b in buttons]}
    try:
        async with httpx.AsyncClient(timeout=15) as h:
            r = await h.post(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage", json=body)
            if r.status_code != 200 and (html or buttons):   # lỗi định dạng → gửi lại chữ thường
                log.warning("Telegram từ chối tin định dạng: %s", r.text[:200])
                plain = re.sub(r"</?code>", "", text).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
                await h.post(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
                             json={"chat_id": chat_id, "text": plain[:3500]})
    except Exception:
        log.exception("Gửi Telegram lỗi")


def pancake_link(page_id: str, conv_id: str) -> str:
    return f"https://pancake.vn/{page_id}?c_id={conv_id}"


_customer_names: dict[str, str] = {}   # conv_id → tên khách (để báo Telegram)
_handled_upto: dict = {}               # conv_id → giờ tin khách mới nhất bot đã đọc ở lượt trước
_handled_prev: dict = {}               # conv_id → mốc cũ, trả lại nếu lượt này bị huỷ trước khi gửi
_THAI = re.compile(r"[฀-๿]")


def _why(e) -> str:
    """Lý do Facebook/Pancake không gửi được, viết dễ hiểu cho sale."""
    s = str(e)
    if "2022" in s or "Cannot upload" in s:
        return ("Facebook chặn tin của bot vì page đã nhắn nhiều tin liền mà khách chưa trả lời. "
                "Sale nhắn tay trên Pancake vẫn gửi được.")
    if "24" in s and ("window" in s or "giờ" in s or "hour" in s):
        return "Đã quá 24 giờ từ tin cuối của khách nên Facebook không cho gửi."
    return f"Lỗi khi gửi: {s[:150]}"


async def _vi(text: str) -> str:
    """Có chữ Thái → dịch sang tiếng Việt; không thì giữ nguyên."""
    return await runner.translate_vi(text) if _THAI.search(text or "") else text


async def sale_alert(page_id: str, conv_id: str, title: str, reason: str, thai: str = "", extra: str = "") -> None:
    """Báo Telegram cho sale: page (tên + id), khách, lý do (tiếng Việt), câu cần gửi 1 dòng + nghĩa tiếng Việt."""
    try:
        page = (sheet_store.get().page(page_id) or {}).get("ten_page") or "?"
    except Exception:
        page = "?"
    thai = " ".join((thai or "").split())
    reason_vi, meaning = await asyncio.gather(_vi(reason), runner.translate_vi(thai) if thai else _noop())
    def e(s): return _esc(str(s), quote=False)
    lines = [e(title),
             f"📄 Page: {e(page)} (ID {page_id})",
             f"👤 Khách: <code>{e(_customer_names.get(conv_id, '?'))}</code>",
             f"❗ Lý do: {e(reason_vi or reason)}"]
    if thai:
        lines += ["💬 Câu cần gửi (bấm vào câu dưới là copy):", f"<code>{e(thai)}</code>",
                  f"🇻🇳 Nghĩa: {e(meaning or '(chưa dịch được)')}"]
    if extra:
        lines.append(e(extra))
    lines.append(f"🔗 Hội thoại: {conv_id}")
    buttons = []
    if thai and len(thai) <= 256:          # Telegram giới hạn nút copy 256 ký tự
        buttons.append({"text": "📋 Copy câu tiếng Thái", "copy_text": {"text": thai}})
    buttons.append({"text": "💬 Mở hội thoại trên Pancake", "url": pancake_link(page_id, conv_id)})
    await alert("\n".join(lines), html=True, buttons=buttons)


async def _noop() -> str:
    return ""


# ---------------- Nhận webhook ----------------
async def icon_handoff(page_id: str, conv_id: str, mode: str, reason: str) -> None:
    """Khách chỉ thả icon/like/sticker → gắn "Cần sale" + báo sale (bot không trả lời)."""
    db.execute(_conn, "INSERT INTO drafts (at, page_id, conv_id, mode, customer_text, reply, actions, tool_calls, "
                      "cost_usd, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
               (db.now_iso(), page_id, conv_id, mode, reason, "[NO_REPLY]", "[]", "[]", 0,
                "khách chỉ thả icon/like → chuyển sale"))
    if mode == "live":
        await _live_handoff(page_id, conv_id, reason)


def on_webhook(body: dict) -> None:
    """Gọi từ endpoint webhook (đã lưu bản thô). Không chặn: chỉ hẹn giờ xử lý."""
    et, page_id = body.get("event_type"), str(body.get("page_id") or "")
    data = body.get("data") or {}
    conv = data.get("conversation") or {}
    conv_id = conv.get("id")
    if conv_id and "tags" in conv:
        db.execute(_conn, "INSERT OR REPLACE INTO conv_tags (conv_id, tag_ids, updated) VALUES (?, ?, ?)",
                   (conv_id, json.dumps(conv.get("tags") or []), db.now_iso()))
    if et == "post":
        post = data.get("post") or {}
        target = ((post.get("attachments") or {}).get("target") or {}).get("id")
        if post.get("id") and target:
            db.execute(_conn, "INSERT OR REPLACE INTO post_map (post_id, target_id) VALUES (?, ?)",
                       (str(post["id"]), str(target)))
        return
    if et == "messaging" and conv_id and conv.get("type") == "COMMENT":
        from app import comments   # tránh import vòng
        comments.on_comment_webhook(body)
        return
    if et != "messaging" or not conv_id or conv.get("type", "INBOX") != "INBOX":
        return
    msg = data.get("message") or {}
    sender = str((msg.get("from") or {}).get("id") or "")
    reaction = next((a for a in msg.get("attachments") or [] if a.get("type") == "reaction"), None)
    if sender == page_id and reaction:
        # Cảm xúc khách thả vào tin của page: Pancake không gửi sự kiện này (review 2/12) → anh duyệt bỏ, chỉ bỏ qua
        return
    if sender == page_id:
        sending = _bot_sending_until.get(conv_id)
        if sending and datetime.now(config.TZ) < sending:
            return
        if not db.is_bot_message(_conn, str(msg.get("id"))) and _is_staff_message(msg):
            _last_staff_at[conv_id] = datetime.now(config.TZ)
        return
    if has_phone(clean_text(msg.get("message"))):
        watch_address(page_id, conv_id)
    old = _timers.get(conv_id)
    if old and not old.done() and _ordering.get(conv_id) is not old:   # đang lên đơn POS thì để làm xong
        old.cancel()
    _timers[conv_id] = asyncio.get_running_loop().create_task(_debounced(page_id, conv_id))


# ---- Khách gửi số điện thoại / địa chỉ mà 10 phút chưa ai trả lời → báo Telegram (review 25/11, Mango) ----
ADDRESS_WAIT = 600
_address_watch: dict[str, asyncio.Task] = {}
_PHONE = re.compile(r"(?<!\d)(?:0|\+?66)[\s\-]?\d(?:[\s\-]?\d){7,8}(?!\d)")
_SYSTEM_LINE = re.compile(r"^Đã thêm nhãn tự động")   # dòng hệ thống Pancake, không phải tin page gửi khách
# Review 5/12 (chủ shop duyệt): tin tự động sau khi khách bấm quảng cáo ("… đã trả lời một quảng cáo", lời chào
# có nút "กรุณาคลิกที่ปุ่มด้านล่าง…") không phải là trả lời khách → bot chờ GREETING_WAIT giây rồi tự báo giá nếu
# chưa ai trả lời.
_AUTO_GREETING = re.compile(r"đã trả lời một quảng cáo|คลิกที่ปุ่มด้านล่าง")
GREETING_WAIT = 60


def fb_system_line(m: dict) -> bool:
    """Dòng hệ thống Facebook/Messenger ghi dưới tên page ("This message was automatically moved to spam.",
    "Đã tự động chuyển tin nhắn này vào thư mục spam.", "Messenger automatically created a transfer request…").
    Review 9/12 (Rubiee, chủ shop duyệt): không phải page trả lời khách → bot vẫn tư vấn."""
    atts = m.get("attachments") or []
    return bool(atts) and all(a.get("type") == "system_message" for a in atts)


def auto_page_line(m: dict) -> bool:
    """Tin page do hệ thống / lời chào tự động gửi (không tính là page đã trả lời khách)."""
    if fb_system_line(m):
        return True
    text = clean_text(m.get("message"))
    if _SYSTEM_LINE.match(text) or _AUTO_GREETING.search(text):
        return True
    atts = m.get("attachments") or []
    return not text.strip() and bool(atts) and all(a.get("type") == "ad_click" for a in atts)


def greeting_wait(msgs: list[dict], page_id: str, now: datetime | None = None) -> float:
    """Số giây còn phải chờ: sau tin khách mới nhất page CHỈ gửi tin tự động → chờ đủ GREETING_WAIT kể từ tin khách
    (khách bấm nút / chatbot page / sale gửi ảnh giá trước thì bot không báo giá lặp)."""
    last_c, auto = None, False
    for m in msgs:
        if fb_system_line(m):
            continue   # dòng hệ thống Facebook: không phải lời chào, không phải trả lời → không chờ
        if str((m.get("from") or {}).get("id")) == page_id:
            if auto_page_line(m):
                auto = auto or last_c is not None
            else:
                auto = False
        else:
            last_c, auto = _ts(m), False
    if not auto or not last_c:
        return 0.0
    now = now or datetime.now(timezone.utc)
    return max(0.0, GREETING_WAIT - (now - last_c).total_seconds())

# ---- Khách chỉ thả icon / like / cảm xúc → gắn "Cần sale" để sale xử lý (chủ shop yêu cầu 2/12) ----
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2190-\u21FF\u2300-\u27BF\u2B00-\u2BFF\u3030\u303D\u3297\u3299]")
_EMOJI_FILLER = re.compile(r"[\s\uFE0E\uFE0F\u200D\u20E3.,!~:;\-]+")
_ICON_ATTACH = {"sticker", "animated_image_share"}


def icon_only_message(m: dict) -> str | None:
    """Tin chỉ có sticker / like / emoji (không chữ, không ảnh) → mô tả ngắn ("like", "sticker", "😍"), còn lại None."""
    text = clean_text(m.get("message"))
    types = [a.get("type") for a in m.get("attachments") or [] if a.get("type") != "replied_message"]
    if any(t not in _ICON_ATTACH for t in types):
        return None
    rest = _EMOJI_FILLER.sub("", _EMOJI.sub("", text))
    if rest:
        return None   # có chữ / số → tin bình thường
    if _EMOJI.search(text):
        return text.strip()[:20]
    if types:
        like = any(str(a.get("id")) in LIKE_STICKERS for a in m.get("attachments") or [])
        return "like 👍" if like else "sticker"
    return None


# ---- Tin thoại của khách → chữ (chủ shop yêu cầu 7/12: gửi voice, bot im lặng) ----
VOICE_LABEL = "[ข้อความเสียงของลูกค้า แปลงเป็นตัวอักษรอัตโนมัติ]"
VOICE_FAILED = "[ลูกค้าส่งข้อความเสียง แต่ระบบฟังไม่ออก]"
MAX_VOICES = 5


async def add_voice_text(msgs: list[dict], page_id: str, transcribe=None) -> int:
    """Tin thoại khách trong 24 giờ qua (tối đa 5 tin mới nhất) → gắn chữ đã nghe vào tin, bot đọc như tin chữ.
    Nghe không ra → gắn VOICE_FAILED (bot xin khách nhắn chữ). Trả số tin thoại đã xử lý."""
    transcribe = transcribe or speech.transcribe
    times = [t for t in (_ts(m) for m in msgs) if t]
    if not times:
        return 0
    since = max(times) - timedelta(hours=24)
    voices = [m for m in msgs if str((m.get("from") or {}).get("id")) != page_id and _ts(m) and _ts(m) >= since
              and any(speech.audio_url(a) for a in m.get("attachments") or [])]
    for m in voices[-MAX_VOICES:]:
        parts = []
        for a in m.get("attachments") or []:
            u = speech.audio_url(a)
            if u:
                text = await transcribe(u)
                parts.append(f"{VOICE_LABEL}: {text}" if text else VOICE_FAILED)
        m["message"] = " ".join(x for x in [clean_text(m.get("message")).strip(), *parts] if x)
    return len(voices[-MAX_VOICES:])


LIKE_STICKERS = {"369239263222822", "369239343222814", "369239383222810"}   # nút like Messenger (3 cỡ)


def icon_only_batch(msgs: list[dict], page_id: str, handled_upto=None) -> list[str]:
    """Cụm tin khách mới nhất chỉ gồm icon / like / sticker → danh sách mô tả; có tin khác thì []."""
    new = []
    for m in msgs:
        is_page = str((m.get("from") or {}).get("id")) == page_id
        if is_page:
            if not _SYSTEM_LINE.match(clean_text(m.get("message"))):
                new = [x for x in new if handled_upto is not None and (_ts(x) or handled_upto) > handled_upto]
            continue
        if handled_upto is not None and _ts(m) and _ts(m) <= handled_upto:
            continue
        new.append(m)
    icons = [icon_only_message(m) for m in new]
    return icons if icons and all(icons) else []


_MISSED_CALL = re.compile(r"bỏ lỡ cuộc gọi|^\s*call me in messenger\s*[.!]?\s*$|missed (?:a |your )?call|คุณสามารถโทรหา.*ในช่วง\s*7\s*วัน|ไม่ได้รับสาย", re.I)
_LINK_ONLY = re.compile(r"\s*(?:(?:https?://|www\.)\S+\s*)+")


def link_spam(msgs: list[dict], page_id: str) -> bool:
    """Khách gửi liên tiếp ≥ 2 tin chỉ có link (tin mới nhất cũng là link) và page đã trả lời sau 1 link trong đó."""
    n, page_after, replied = 0, False, False
    for m in reversed(msgs):
        if str((m.get("from") or {}).get("id")) == page_id:
            page_after = page_after or (n >= 1 and bool(clean_text(m.get("message"))))
            continue
        t = clean_text(m.get("message"))
        if not t:
            continue
        if not _LINK_ONLY.fullmatch(t):
            break
        n += 1
        replied = replied or page_after   # page đã trả lời sau link này
    last = next((clean_text(m.get("message")) for m in reversed(msgs)
                 if str((m.get("from") or {}).get("id")) != page_id and clean_text(m.get("message"))), "")
    return n >= 2 and replied and bool(_LINK_ONLY.fullmatch(last))


def has_phone(text: str) -> bool:
    return bool(_PHONE.search(text or ""))


def watch_address(page_id: str, conv_id: str, wait: float = ADDRESS_WAIT) -> None:
    old = _address_watch.get(conv_id)
    if old and not old.done():
        old.cancel()
    _address_watch[conv_id] = asyncio.get_running_loop().create_task(_address_check(page_id, conv_id, wait))


def unanswered_address(msgs: list[dict], page_id: str) -> dict | None:
    """Tin khách mới nhất có số điện thoại mà sau đó chưa có tin nào của bot / sale (tin tự động không tính)."""
    found = None
    for m in msgs:
        text = clean_text(m.get("message"))
        if str((m.get("from") or {}).get("id")) != page_id:
            if has_phone(text):
                found = m
        elif _SYSTEM_LINE.match(text):
            continue
        elif (m.get("from") or {}).get("admin_name") or (m.get("from") or {}).get("uid") or (
                _conn is not None and db.is_bot_message(_conn, str(m.get("id")))):
            found = None
    return found


async def _address_check(page_id: str, conv_id: str, wait: float) -> None:
    try:
        await asyncio.sleep(wait)
        active, mode = sheet_store.get().page_active(page_id)
        if config.BOT_KILL_SWITCH or not active or mode != "live":
            return
        msgs = sorted((await pages.messages(page_id, conv_id)).get("messages", []),
                      key=lambda m: m.get("inserted_at", ""))
        m = unanswered_address(msgs, page_id)
        if not m:
            return
        text = clean_text(m.get("message"))
        digits = re.sub(r"\D", "", _PHONE.search(text).group())
        try:   # sale đã lên đơn mà không nhắn lại → không báo
            at = str(m.get("inserted_at"))[:19]
            if any(o["at"] >= at for o in await pos.undelivered_orders("0" + digits[-9:])):
                return
        except Exception as e:
            log.warning("Không tra được đơn POS khi kiểm tra địa chỉ: %s", type(e).__name__)
        row = db.one(_conn, "SELECT tag_ids FROM conv_tags WHERE conv_id=?", (conv_id,))
        by_id = {v: k for k, v in (await pages.tag_ids(page_id)).items()}
        tags = [by_id[t] for t in (json.loads(row[0]) if row else []) if t in by_id]
        if any(t.strip().lower() in ("mã test", "chặn") for t in tags):
            return
        _customer_names[conv_id] = (m.get("from") or {}).get("name") or _customer_names.get(conv_id, "?")
        await sale_alert(page_id, conv_id, "⏰ KHÁCH GỬI ĐỊA CHỈ, 10 PHÚT CHƯA AI TRẢ LỜI", text[:400],
                         extra=f"Thẻ đang có: {', '.join(tags) or 'không có'}")
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("Kiểm tra địa chỉ chưa trả lời lỗi ở %s", conv_id)


def recover_address_watch() -> int:
    """Khởi động lại: hẹn lại các tin có số điện thoại trong 10 phút qua."""
    now = datetime.now(timezone.utc)
    first_id = db.first_raw_id_since(_conn, (now - timedelta(seconds=ADDRESS_WAIT)).isoformat())
    with db._lock:
        rows = _conn.execute("SELECT received_at, body FROM raw_webhooks WHERE id>=? ORDER BY id",
                             (first_id,)).fetchall()
    n = 0
    for at, raw in rows:
        try:
            b = json.loads(raw)
            data = b.get("data") or {}
            conv, msg, page_id = data.get("conversation") or {}, data.get("message") or {}, str(b.get("page_id") or "")
            if (b.get("event_type") != "messaging" or not conv.get("id") or conv.get("type", "INBOX") != "INBOX"
                    or str((msg.get("from") or {}).get("id") or "") == page_id
                    or not has_phone(clean_text(msg.get("message")))):
                continue
            passed = (now - datetime.fromisoformat(at)).total_seconds()
        except Exception:
            continue
        watch_address(page_id, conv["id"], max(5.0, ADDRESS_WAIT - passed))
        n += 1
    return n


def recover_pending(minutes: int = 30) -> list[str]:
    """Khi khởi động lại: hội thoại có tin khách cuối cùng trong N phút qua mà page chưa trả lời
    (tin đang chờ bị mất lúc khởi động lại) → hẹn xử lý lại. process() tự bỏ qua nếu đã có trả lời."""
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    first_id = db.first_raw_id_since(_conn, since)
    with db._lock:
        rows = _conn.execute("SELECT body FROM raw_webhooks WHERE id>=? ORDER BY id", (first_id,)).fetchall()
    last: dict[str, tuple[str, bool]] = {}
    for (raw,) in rows:
        try:
            b = json.loads(raw)
        except Exception:
            continue
        data = b.get("data") or {}
        conv, msg = data.get("conversation") or {}, data.get("message") or {}
        page_id = str(b.get("page_id") or "")
        if b.get("event_type") != "messaging" or not conv.get("id") or conv.get("type", "INBOX") != "INBOX":
            continue
        last[conv["id"]] = (page_id, str((msg.get("from") or {}).get("id") or "") != page_id)
    todo = [c for c, (_, from_customer) in last.items() if from_customer]
    loop = asyncio.get_running_loop()
    for c in todo:
        t = _timers.get(c)
        if t and not t.done():   # tin mới đã vào sau khi mở cổng → đã hẹn xử lý, không hẹn trùng
            continue
        _timers[c] = loop.create_task(_debounced(last[c][0], c))
    return todo


async def recover_from_pancake(minutes: int = 30) -> list[str]:
    """Khi khởi động lại: hỏi thẳng Pancake (không chỉ webhook đã lưu) hội thoại nào trong N phút qua
    có tin cuối là của khách → hẹn xử lý lại. Bắt cả tin khách gửi đúng lúc máy chủ đang tắt."""
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    data = sheet_store.get()
    todo = []
    for p in data.rows("PAGES"):
        page_id = str(p.get("page_id") or "").strip()
        if not page_id or not data.page_active(page_id)[0]:
            continue
        try:
            convs = await pages.recent_conversations(page_id)
        except Exception as e:
            log.warning("Không đọc được hội thoại gần đây của page %s: %s", page_id, e)
            continue
        for c in convs:
            if c.get("type", "INBOX") != "INBOX" or not c.get("id"):
                continue
            try:
                ts = rules.parse_ts(c.get("updated_at", ""))
            except Exception:
                continue
            if ts < since or str((c.get("last_sent_by") or {}).get("id") or "") == page_id:
                continue
            t = _timers.get(c["id"])
            if t and not t.done():
                continue
            _timers[c["id"]] = asyncio.get_running_loop().create_task(_debounced(page_id, c["id"]))
            todo.append(c["id"])
    return todo


# Tin chỉ là cảm ơn / ok / emoji → bot im lặng được. Còn lại (hỏi, muốn mua…) thì phải có người trả lời.
_ACK_ONLY = re.compile(r"(?:ok(?:ay)?|โอเค\S?|ขอบคุณ\S*?|ขอบใจ|ยินดี|ครับ|คับ|ค่ะ|คะ|ค่า|จ้า|จ้ะ|นะ|รับทราบ|เรียบร้อย"
                       r"|5{2,}|[^\w])*", re.I)


def needs_reply(texts: list[str]) -> bool:
    """Tin khách có nội dung cần người trả lời (không chỉ là cảm ơn / ok / sticker)."""
    joined = re.sub(r"\s+", "", " ".join(texts or []))
    return bool(joined) and (len(joined) > 40 or not _ACK_ONLY.fullmatch(joined))


# Khách nói tiếng Anh "đừng nhắn nữa" (chữ đã bỏ khoảng trắng: "Please stop sending me messages" → "stopsending")
_EN_STOP = (r"(?i:stop(?:sending|messaging|texting|contacting|spamming)|(?:don['’]?t|donot)(?:send|message|text|contact)me"
            r"|unsubscribe|leavemealone|nomoremessages)")
# Review 7/12 (Aura Femme): "รบกวนอย่าส่งข้อความมาอีกนะ ไม่งั้นจะบล็อค" = đừng nhắn nữa, không thì chặn
_TH_STOP = (r"(?:หยุด|ยุด|เลิก)ส่ง(?:ข้อความ|แชท|มา)|อย่าส่ง(?:ข้อความ|แชท|มา)|ไม่ต้องส่ง(?:ข้อความ|แชท|มา)|อย่าทัก|(?:จะ|ขอ)บล็อ[คก]|บล็อ[คก](?:นะ|เลย|แล้ว)"
            # Review 17/12 (anh duyệt mục 4.5, Daisy / Nva): "ส่งข้อความมาคุกคาม", "รบกวนเรามากไปไหม"
            r"|คุกคาม|ส่ง(?:ข้อความ|แชท)?มา(?:ทำไม|บ่อย)|ทัก(?:มา)?บ่อย|รบกวน(?:เรา|ฉัน|ผม|หนู)?มาก(?:ไป|เกิน)")


# Khách từ chối / tạm biệt (review 30/11: "ขอยกเลิกก่อนนะคะ รายจ่ายไม่พอ" → bot chào nhưng gửi kèm 4 ảnh áo)
_DECLINE = re.compile(r"ไม่เอา(?!สี|ไซ|ไซซ์|ตัวนี้|แบบนี้|ลาย|ทรง)|ยกเลิก|คิดดู(?:ก่อน)?|ไว้ก่อน|ไว้(?:โอกาส|คราว)หน้า"
                      r"|ไม่สนใจ|ยังไม่(?:เอา|สั่ง|ซื้อ|สะดวก|พร้อม|รับ)|ไม่ดีกว่า|ไม่(?:ค่ะ|คะ|ครับ|คับ|จ้า)ขอบคุณ"
                      r"|บ๊?าย|ลาก่อน|ไม่มีเงิน|เงินไม่พอ|รายจ่ายไม่พอ|ไม่มีงบ|(?:อย่า|ยา|ไม่ต้อง)รบกวน|อย่าเสียเวลา"
                      r"|(?i:notinterested)|" + _TH_STOP + "|" + _EN_STOP)


# Khách từ chối RÕ RÀNG → gắn thẻ "không mua" để sale dừng nhắn chăm sóc (chủ shop duyệt 2/12). Không tính:
# "ไม่เอาสีดำ" (đổi màu), "ไม่เอา 2 ตัว" (đổi số lượng), "ขอคิดดูก่อน" / "ยังไม่พร้อม" / chê đắt (còn có thể mua).
_CLEAR_DECLINE = re.compile(r"(?:ไม่|มัย|ไม)(?:เอา|รับ)(?!สี|ไซ|ตัวนี้|แบบนี้|ลาย|ทรง|\d|ตัว|สาย|ของ|เงิน|โอน|ที่อยู่)"
                            r"|ขอผ่าน|ผ่านก่อน|ไม่สนใจ|ไม่ต้องทัก|ไม่ต้องส่ง(?:ข้อความ|แชท|มา)|อย่าทัก|ไม่ซื้อ"
                            r"|ไว้(?:โอกาส|คราว)หน้า|ไม่(?:ค่ะ|คะ|ครับ|คับ|จ้า)ขอบคุณ"
                            # Review 3/12: "ไมชอบคับ" (không thích, cả câu) và "โอกาสหน้านะคะ" (thiếu ไว้);
                            # "ไม่ชอบสีดำ" (chê màu) không tính
                            r"|ไม่?ชอบ(?=ค่ะ|คะ|ครับ|คับ|จ้า|เลย|นะ|$)|โอกาสหน้า"
                            # Review 4/12: "อย่ารบกวน" / "ยารบกวนได้ไหม" / "อย่าเสียเวลาเลย" = đừng làm phiền nữa
                            r"|(?:อย่า|ยา|ไม่ต้อง)รบกวน|อย่าเสียเวลา|(?:หยุด|เลิก)ทัก"
                            # Review 5/12 (ROVEX): "Please stop sending me messages" → sale vẫn nhắn chăm sóc
                            r"|(?i:notinterested)|" + _TH_STOP + "|" + _EN_STOP)
# Review 4/12: "ไซm คนไทยไม่เอาmฝรั่ง", "ไซส์เล็กผมไม่เอานะครับ" = chê size, không phải từ chối mua
_SIZE_COLOR_TALK = re.compile(r"ไซ|size|(?<!เ)สี(?!ย)|(?:ไม่|มัย|ไม)(?:เอา|รับ)[a-z]", re.I)
_STOP_BOTHER = re.compile(r"(?:อย่า|ยา|ไม่ต้อง)รบกวน|อย่าเสียเวลา|(?:หยุด|เลิก)ทัก|" + _TH_STOP + "|" + _EN_STOP)
# Review 7/12 (Chamy): "ถ้าไม่ตรงปก ขออนุญาตไม่รับได้ไหมคะ" = hỏi điều kiện trả hàng, không phải từ chối mua
_DECLINE_QUESTION = re.compile(r"(?:ไม่|มัย|ไม)(?:เอา|รับ)[^|\s]{0,8}?ได้(?:ไหม|มั้ย|มัย|ไม|ป่าว|หรือเปล่า|รึเปล่า)"
                               r"|ถ้า[^|\s]{0,40}?(?:ไม่|มัย|ไม)(?:เอา|รับ)")


# Câu bot vừa hứa ngừng nhắn / xin lỗi đã làm phiền (sau câu này khách thả like = đồng ý, không cần sale)
_BOT_GOODBYE = re.compile(r"(?i)won'?t (?:send you any more|message you|bother you|disturb you)|no more messages"
                          r"|จะไม่(?:ส่งข้อความ|ทัก|รบกวน)|ขอ(?:โทษ|อภัย)ที่รบกวน")


# Review 8/12 (Everyday): câu mẫu quảng cáo "…ได้หรือไม่" + tin sau "สนใจสีดำค่ะ" → dính thành "ไม่สนใจ".
# Đuôi câu hỏi "หรือไม่ / รึไม่ / ไหม" không phải từ chối; mỗi tin ngăn bằng "|" để chữ hai tin không dính nhau.
_QUESTION_TAIL = re.compile(r"(?:หรือ|รึ)ไม่(?!(?:เอา|รับ|ซื้อ|สนใจ)(?:แล้ว|ค่ะ|คะ|ครับ|คับ|จ้า|นะ|$))")


_INVISIBLE = re.compile(r"[\s\u200b-\u200f\u2060\ufeff]+")   # khoảng trắng + ký tự ẩn khách gõ lẫn ("ไม่\u200bสนใจ")


def asks_stop(texts: list[str]) -> bool:
    joined = _INVISIBLE.sub("", "|".join(texts or []))
    return bool(_STOP_BOTHER.search(joined)) and not re.search(r"ยังไม่ต้องส่ง(?:ของ|สินค้า)?มา", joined)   # = hoãn giao


def price_decline(texts: list[str], earlier: list[str] | None = None) -> bool:
    """Từ chối vì giá / phí ship ("มีค่าส่งไม่เอาครับ", "ไม่เอาค่ะราคาสูง") → còn bán được, không gắn "không mua"
    (chủ shop 10/12). Khách bảo đừng nhắn nữa / không quan tâm thì vẫn gắn."""
    joined = _INVISIBLE.sub("", "|".join(texts or []))
    # Review 11/12: "ไห้ฟรีเอา" rồi "ไม่เอา" ở tin sau, vẫn là vì giá → xét cả 2 tin khách ngay trước
    return (price_reason(texts) or any(price_reason([t]) for t in (earlier or [])[-2:])) and not _STOP_BOTHER.search(joined) and "ไม่สนใจ" not in joined


# Review 10/12 (anh duyệt mục 3): chỉ gỡ thẻ "không mua" khi khách hỏi mua thật. Trước đó "ลำคาน" (phiền quá),
# "ไม่สั่งแล้วเบื่อ" cũng làm bot gỡ thẻ rồi gửi báo giá.
_ANNOYED = re.compile(r"ลำคาน|รำคาญ|เบื่อ|น่ารำ|กวนใจ|รบกวน(?:ทำไม|อยู่ได้|เก่ง)|ทัก(?:ทำไม|มาทำไม)")
_NEGATED = re.compile(r"(?:ยัง)?(?:ไม่|มัย|ไม)(?:ได้|ขอ|อยาก|ต้องการ|คิดจะ|กล้า|ตัดสินใจ(?:จะ)?|พร้อม(?:จะ)?|พอ(?:จะ)?|จะ|า)?"
                      r"(?:เอา|รับ|สั่ง|ซื้อ|สนใจ|ต้องการ|ส่ง)"
                      # Review 11/12: "ยังไม่กี่ชั่วโมง" (mới vài giờ), "เคยสั่งมาตรงปก" (từng mua) không phải hỏi mua
                      r"|ไม่กี่|เคย(?:สั่ง|ซื้อ|รับ|เอา)")
_WANTS = re.compile(r"สนใจ|สั่ง|ซื้อ|(?<!ค)รับ(?!ทราบ|ผม)|เอา(?!ไว้)|ต้องการ|อยากได้|ราคา|เท่า(?:ไ|ใ)|กี่|บาท|ตัวละ|ขอดู|ดูแบบ"
                    r"|ไซ|สี(?!ย)|โปร(?!ด)|ลด|งบ|ปลายทาง|โอน|บัญชี|ที่อยู่|พัสดุ|ออเดอร์|ของ(?:ถึง|ยัง|ไม่|มา)|ได้ของ|เปลี่ยน|คืน"
                    r"|ไหม|มั้ย|มั๊ย|ยังไง|หรือเปล่า|รึเปล่า|เมื่อไ|วันไหน|[A-Za-z]{2}\d{3}|\d{9,10}|price|size|how|want|buy|order", re.I)


def wants_to_buy(texts: list[str]) -> bool:
    """Khách đã từ chối nay hỏi mua / hỏi thông tin / hỏi đơn hàng thật sự."""
    parts = [_NEGATED.sub("", _INVISIBLE.sub("", t or "")) for t in texts or []]
    joined = "|".join(p for p in parts if p)
    return bool(_WANTS.search(joined)) and not _ANNOYED.search(joined)


def new_photo(msgs: list[dict], page_id: str, after) -> bool:
    """Khách vừa gửi ảnh (sau mốc đã trả lời)."""
    return any(a.get("type") == "photo" for m in msgs if str((m.get("from") or {}).get("id")) != page_id
               and (not after or ((t := _ts(m)) and t > after)) for a in m.get("attachments") or [])


# Review 16/12 (anh duyệt mục 4.1, Nva): "ยังไม่รับคะรอเงินเดือนออกก่อน" = hoãn vì chờ lương / đi xa, còn mua được
# → không gắn "không mua" (bot hẹn ngày giao theo luật đơn hẹn giao).
_POSTPONE = re.compile(r"เงินเดือน|บำนาญ|เบี้ย(?:ผู้สูงอายุ|คนชรา)|รอ(?:เงิน|ตัง|ตังค์)|เงินยังไม่(?:ออก|เข้า)|เงินออก|เงินเข้า|ช็อต|ชอต|สิ้นเดือน|ต้นเดือน"
                       r"|เดือนหน้า|อาทิตย์หน้า|สัปดาห์หน้า|ไปเที่ยว|ไม่อยู่บ้าน|ต่างจังหวัด|อยู่ต่างประเทศ|กลับ(?:มา|บ้าน)?(?:ก่อน|วันที่|ถึง)"
                       r"|ไว้(?:ค่อย|รอ)|ค่อย(?:สั่ง|เอา|รับ)")


def clear_decline(texts: list[str]) -> bool:
    joined = "|".join(x for x in (_QUESTION_TAIL.sub("", _INVISIBLE.sub("", t or "")) for t in texts or []) if x)
    if not joined or not _CLEAR_DECLINE.search(joined):
        return False
    if _STOP_BOTHER.search(joined):
        return True
    if _POSTPONE.search(joined) and not re.search(r"ไม่สนใจ|ขอผ่าน|notinterested", joined, re.I):
        return False
    return not _DECLINE_QUESTION.search(joined) and not _SIZE_COLOR_TALK.search(joined)


KHONG_MUA = "không mua"


_PUNCT_ONLY = re.compile(r"[.,?!…~\-_:;。？]+")


_PRICE_SENT = re.compile(r"\d\s*(?:บาท|฿)")


def short_first_quote(page_id: str, chat: list[tuple[str, str]]) -> bool:
    """Thử nghiệm Master Sale #3: page trong danh sách thử và page chưa báo giá lần nào trong hội thoại."""
    return page_id in config.SHORT_QUOTE_TEST_PAGES and not any(
        who == "page" and _PRICE_SENT.search(text or "") for who, text in chat or [])


def no_photo_turn(texts: list[str]) -> bool:
    """Khách từ chối, chê đắt, chào tạm biệt hoặc chỉ cảm ơn → lượt này không gửi ảnh sản phẩm (anh duyệt 1/12)."""
    joined = re.sub(r"\s+", "", " ".join(texts or []))
    if not joined or _PUNCT_ONLY.fullmatch(joined):
        # "." / "?" sau khi bấm quảng cáo = khách hỏi mẫu, không phải "cảm ơn/ok" (review 2/12, Suri)
        return False
    return bool(price_objection(texts) or _DECLINE.search(joined) or not needs_reply(texts))


def _is_staff_message(msg: dict) -> bool:
    """Tin từ phía page nhưng không phải tin tự động (lượt bấm quảng cáo, câu chào quảng cáo)."""
    mid = str(msg.get("id") or "")
    if mid.startswith("ad-"):
        return False
    frm = msg.get("from") or {}
    admin = str(frm.get("admin_name") or "")
    if admin or frm.get("uid"):
        # Có tên nhân viên Pancake: là người thật, trừ khi là tin bot gửi qua Public API
        # hoặc qua trình duyệt dự phòng (nick phụ)
        return "(Public API)" not in admin and admin.strip().lower() not in config.BOT_BROWSER_ADMIN_NAMES
    # Không có tên nhân viên = tin tự động (câu chào quảng cáo, trả lời tự động) → không phải nhân viên
    return False


def _staff_in_history(msgs: list[dict], page_id: str) -> bool:
    cutoff = datetime.now(config.TZ) - STAFF_QUIET
    for m in msgs:
        if str((m.get("from") or {}).get("id")) != page_id or not _is_staff_message(m):
            continue
        if db.is_bot_message(_conn, str(m.get("id"))):
            continue
        try:
            if rules.parse_ts(m.get("inserted_at", "")) >= cutoff:
                return True
        except Exception:
            continue
    return False


async def _debounced(page_id: str, conv_id: str) -> None:
    try:
        await asyncio.sleep(config.DEBOUNCE_SECONDS)
        await wait_ready()
        lock = _locks.setdefault(conv_id, asyncio.Lock())
        async with lock:
            await process(page_id, conv_id)
    except asyncio.CancelledError:
        if _ordering.get(conv_id) in (None, asyncio.current_task()):   # lượt khác đang lên đơn → giữ mốc của lượt đó
            _restore_handled(conv_id)   # khách nhắn thêm lúc bot đang soạn → lượt sau đọc lại cả cụm tin
    except Exception as e:
        _handled_prev.pop(conv_id, None)
        log.exception("Xử lý hội thoại %s lỗi", conv_id)
        await alert(f"⚠️ Salebot lỗi ở hội thoại {conv_id}: {type(e).__name__}: {e}")
    finally:
        if _ordering.get(conv_id) is asyncio.current_task():
            _ordering.pop(conv_id, None)


def _restore_handled(conv_id: str) -> None:
    if conv_id in _handled_prev:
        prev = _handled_prev.pop(conv_id)
        if prev is None:
            _handled_upto.pop(conv_id, None)
        else:
            _handled_upto[conv_id] = prev


def last_bot_text(msgs: list[dict], page_id: str, is_bot=None) -> tuple:
    """(giờ, chữ) của tin chữ gần nhất bot đã gửi trong hội thoại, không có thì (None, "")."""
    is_bot = is_bot or (lambda mid: db.is_bot_message(_conn, mid))
    for m in reversed(msgs):
        if (str((m.get("from") or {}).get("id")) == page_id and clean_text(m.get("message")).strip()
                and is_bot(str(m.get("id")))):
            return _ts(m), clean_text(m.get("message"))
    return None, ""


def _plain(t: str) -> str:
    return re.sub(r"[^0-9A-Za-z฀-๿]", "", t or "")


_SIZE_TOKEN = re.compile(r"(?<![A-Za-z0-9])(?:\d?X{1,5}L|XS|S|M|L|F(?:REE)?SIZE)(?![A-Za-z])", re.I)
_COLOR_WORDS = re.compile(r"ดำ|ขาว|เทา|เขียว|น้ำตาล|ฟ้า|น้ำเงิน|กรม|ชมพู|เหลือง|แดง|ม่วง|เบจ|ส้ม|ครีม|กากี")


def _details(t: str) -> set[str]:
    """Số, size, màu trong câu (để biết câu mới có thông tin mới không)."""
    t = t or ""
    return (set(re.findall(r"\d+", t.replace(",", ""))) | {s.upper() for s in _SIZE_TOKEN.findall(t)}
            | set(_COLOR_WORDS.findall(t)))


def _similar(a: str, b: str, ratio: float) -> bool:
    a, b = _plain(a), _plain(b)
    return bool(a and b) and (a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= ratio)


def customer_texts_before(msgs: list[dict], page_id: str, upto) -> list[str]:
    """Các tin chữ của khách ngay trước mốc upto (sau tin gần nhất của page trước mốc đó)."""
    out: list[str] = []
    for m in msgs:
        t = _ts(m)
        if not t or not upto or t >= upto:
            continue
        if str((m.get("from") or {}).get("id")) == page_id:
            out = []
        elif clean_text(m.get("message")).strip():
            out.append(clean_text(m.get("message")))
    return out


def repeats_last_reply(new: list[str], last: str, secs: float | None, window: int = 180,
                       customer_now: list[str] | None = None, customer_before: list[str] | None = None) -> bool:
    """Câu vừa soạn gần trùng câu bot gửi cách đây < 3 phút (review 26/11: khách nhắn 2 tin cách nhau vài chục
    giây → bot báo giá 2 lần, chào tạm biệt 2 lần). Chủ shop duyệt: không gửi lại (trong 3 phút).
    Review 1/12 (anh duyệt): chặn nhầm làm khách hỏi "มี 4XL ไหม" / gửi tên + số điện thoại bị bỏ lơ → vẫn gửi khi câu
    soạn có số/size/màu mới, hoặc khách vừa nhắn điều mới (không phải nhắc lại câu đã được trả lời)."""
    if secs is None or secs > window or not last or not new:
        return False
    a, b = _plain("\n".join(new)), _plain(last)
    if not a or not b:
        return False
    if not (a in b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.8):
        return False
    if _details("\n".join(new)) - _details(last):
        return False   # có số / size / màu mới → không phải câu lặp
    if customer_now is not None and needs_reply(customer_now):   # khách chỉ cảm ơn / ok → vẫn không gửi lại
        now = "\n".join(customer_now)
        if re.search(r"0\d{8,9}|\d{3}[- ]\d{3}[- ]\d{3,4}", now.replace(" ", "")):
            return False   # khách vừa gửi số điện thoại
        if not customer_before or not _similar(now, "\n".join(customer_before), 0.6):
            return False   # khách hỏi điều mới
    return True


def new_customer_message_since(msgs: list[dict], page_id: str, upto) -> bool:
    """Có tin khách mới hơn mốc upto (khách nhắn thêm trong lúc bot đang soạn)."""
    return any(str((m.get("from") or {}).get("id")) != page_id and (_ts(m) and upto and _ts(m) > upto)
               for m in msgs)


# ---------------- Dựng ngữ cảnh ----------------
def _fmt_time(s: str) -> str:
    try:
        return rules.parse_ts(s).astimezone(config.TZ).strftime("%d/%m %H:%M")
    except Exception:
        return ""


def _ts(m: dict):
    try:
        return rules.parse_ts(m.get("inserted_at", ""))
    except Exception:
        return None


def build_transcript(msgs: list[dict], page_id: str, handled_upto=None) -> tuple[str, list[str], list[str]]:
    """(transcript, ảnh trong cụm tin khách mới nhất, chữ của cụm tin khách mới nhất).
    handled_upto: giờ tin khách mới nhất bot đã đọc ở lượt trước. Tin khách sau mốc đó là tin mới, kể cả khi nó
    nằm trước câu trả lời của bot (khách gửi ảnh/địa chỉ đúng lúc bot đang soạn)."""
    lines, last_imgs, last_texts = [], [], []
    late_imgs, late_texts = [], []
    for m in msgs[-HISTORY:]:
        is_page = str((m.get("from") or {}).get("id")) == page_id
        who = "ร้าน" if is_page else "ลูกค้า"
        text = clean_text(m.get("message"))
        if is_page and (_SYSTEM_LINE.match(text) or _AUTO_GREETING.search(text) or fb_system_line(m)):
            continue   # không tính là page đã trả lời
        extras, imgs = [], []
        for a in m.get("attachments") or []:
            t = a.get("type")
            if t == "ad_click":
                desc = " ".join(str(p.get("description") or "") for p in a.get("post_attachments") or [])
                extras.append(f"[ลูกค้าคลิกโฆษณา: {desc[:300]}]")
            elif t == "photo" and a.get("url"):
                imgs.append(a["url"])
                extras.append("[รูปภาพ]")
            elif t in ("sticker", "animated_image_share"):
                extras.append("[สติกเกอร์]")
            elif t:
                extras.append(f"[{t}]")
        body = " ".join(x for x in [text, *extras] if x)
        if body:
            lines.append(f"[{who} {_fmt_time(m.get('inserted_at', ''))}] {body}")
        if is_page:
            if not auto_page_line(m):   # dòng bấm quảng cáo: giữ trong ngữ cảnh nhưng không phải trả lời khách
                last_imgs, last_texts = [], []
        elif handled_upto is not None and (_ts(m) or handled_upto) > handled_upto:
            late_imgs += imgs                 # khách gửi sau mốc bot đã đọc → luôn tính là tin mới
            if text:
                late_texts.append(text)
        else:
            last_imgs += imgs
            if text:
                last_texts.append(text)
    if late_imgs or late_texts:
        return "\n".join(lines), late_imgs[-3:], late_texts
    return "\n".join(lines), last_imgs[-3:], last_texts


MAX_EARLIER_IMAGES = 4
MAX_IMAGE_SIDE = 1568   # AI tự thu nhỏ ảnh lớn hơn cỡ này


async def image_block(url: str) -> dict | None:
    """Ảnh khách → khối ảnh cho AI. Bot tự tải, không đưa link: link Facebook hay bị từ chối ("disallowed by
    robots.txt") làm cả lượt lỗi, khách bị bỏ sót (review 24/11, Wanwan เพ็ญศิริ). Không mở được → None."""
    try:
        r = await pages.http.get(url, timeout=20)
        r.raise_for_status()
        data = await asyncio.to_thread(_to_jpeg, r.content)
    except Exception as e:
        log.warning("Không mở được ảnh khách: %s: %s", type(e).__name__, str(e)[:150])
        return None
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(data).decode()}}


_POSTCODE_ASK = re.compile(r"(จังหวัด)[ \t]*(?:[,/·•]|และ|พร้อม)?[ \t]*รหัสไปรษณีย์(?!\s*[:：]?\s*\d)")


def drop_postcode_request(text: str) -> str:
    """Xin địa chỉ "(ตำบล อำเภอ จังหวัด รหัสไปรษณีย์)" → bỏ mã bưu điện: bot tự tra."""
    return _POSTCODE_ASK.sub(r"\1", text or "")


_shop_photo_cache: dict[str, dict] = {}


async def shop_color_photo(p) -> list[dict]:
    """Ảnh tổng hợp các màu của shop, cho AI so với ảnh màu khách gửi (review 24/11: LuxeMan, ROVEX — khách gửi ảnh chọn
    màu mà bot hỏi lại màu nhiều lần). Không có / lỗi → thôi."""
    url = next((u for u, _, over in _photos(p) if over), None) if p else None
    if not url:
        return []
    try:
        if url not in _shop_photo_cache:
            raw, _ = await pages.fetch_image(url)
            data = await asyncio.to_thread(_to_jpeg, raw)
            _shop_photo_cache[url] = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                                  "data": base64.b64encode(data).decode()}}
    except Exception as e:
        log.warning("Không mở được ảnh màu của shop: %s: %s", type(e).__name__, str(e)[:150])
        return []
    return [{"type": "text", "text": f"SHOP photo of {p.short}, NOT from the customer, only to match the colors in the "
                                     f"customer's photos. Photos: {p.mo_ta_anh[:600]}"}, _shop_photo_cache[url]]


_SHOP_ORDER = re.compile(r"รับออเดอร์เรียบร้อย|คำสั่งซื้อของคุณ|สินค้าจะถูกจัดส่งภายใน")


def has_shop_order(msgs: list[dict], page_id: str, conv_id: str) -> bool:
    """Khách đã có đơn ở shop mình (bot lên, hoặc page từng nhắn tin chốt đơn / giao hàng). Chủ shop 10/12: khách sợ
    không đúng hình mà chưa có đơn ở shop → trấn an, không chuyển sale."""
    if db.one(_conn, "SELECT 1 FROM orders WHERE conv_id=? AND mode='live' LIMIT 1", (conv_id,)):
        return True
    return any(str((m.get("from") or {}).get("id")) == page_id and _SHOP_ORDER.search(clean_text(m.get("message")))
               for m in msgs)


def subdistrict_asked(conv_id: str, days: int = 3) -> bool:
    """Bot đã hỏi lại tên ตำบล ở hội thoại này (chỉ hỏi 1 lần, chủ shop 10/12)."""
    return any("ask_subdistrict_once" in (calls or "") and "bỏ, soạn lại" not in (note or "")
               for calls, note in _drafts(conv_id, days, "tool_calls, note"))


def _drafts(conv_id: str, days: int, cols: str) -> list[tuple]:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with db._lock:
        return _conn.execute(f"SELECT {cols} FROM drafts WHERE conv_id=? AND at>=? AND mode='live' ORDER BY id DESC",
                             (conv_id, since)).fetchall()


def granted_discounts(conv_id: str, days: int = 7) -> list[dict]:
    """Giảm giá bot đã báo khách: quote_price có giảm và đúng tổng tiền đó nằm trong câu đã gửi. Mới nhất trước."""
    out = []
    for reply, calls, note in _drafts(conv_id, days, "reply, tool_calls, note"):
        if "bỏ, soạn lại" in (note or ""):
            continue
        said = set(re.findall(r"\d+", (reply or "").replace(",", "")))
        for c in json.loads(calls or "[]"):
            o = c.get("output") or {}
            if (c.get("tool") == "quote_price" and (o.get("discount_baht") or o.get("new_customer_perk_baht"))
                    and f"{o.get('total_baht', 0):.0f}" in said):
                out.append({"discount_level": o.get("discount_level_applied", c["input"].get("discount_level")), "lines": o.get("lines"),
                            "total": o["total_baht"], "by_offer": "price_the_customer_proposed" in (o.get("notes") or []),
                            "voucher": VOUCHER_NOTE in (o.get("notes") or [])})
    return out


def buy_later_noted(conv_id: str, days: int = 20) -> bool:
    """Đã ghi "hẹn mua" ở lượt trước (Butterfly 17/12: khách đáp "ครับ", bot ghi + báo Telegram lần 2)."""
    return any('"buy_later"' in (acts or "") for (acts,) in _drafts(conv_id, days, "actions"))


def earlier_handoffs(conv_id: str, days: int = 3) -> list[str]:
    return [a.get("reason") or "" for (acts,) in _drafts(conv_id, days, "actions")
            for a in json.loads(acts or "[]") if a.get("type") == "handoff"]


# "100%" không phải giá (review 9/12 Chamy: sale nhắn "สินค้าเหมือนภาพ 100%" → bot không lên đơn 1.400฿)
_PRICE_NUM = re.compile(r"(?<![\d.,])(\d{1,2},\d{3}|\d{3,4})(?![\d,]|\s*(?:%|％|เปอร์|percent))", re.I)


def staff_prices(msgs: list[dict], page_id: str, conv_id: str) -> list[int]:
    """Giá nhân viên nhắn khách SAU lần bot chuyển sale gần nhất (24 giờ), vd "1150 + freeship" → [1150].
    Review 4/12 (anh duyệt mục 5): sale báo 1150 miễn ship mà bot vẫn lên đơn 1200."""
    acts = [(at, json.loads(a or "[]")) for at, a in _drafts(conv_id, 1, "at, actions")]
    handed = [at for at, a in acts if any(x.get("type") == "handoff" for x in a)]
    if not handed:
        return []
    since = max(rules.parse_ts(at) for at in handed)
    for m in reversed(msgs):
        if str((m.get("from") or {}).get("id")) != page_id or not _is_staff_message(m):
            continue
        if not _ts(m) or _ts(m) < since:
            break
        nums = [int(x.replace(",", "")) for x in _PRICE_NUM.findall(clean_text(m.get("message")))]
        nums = [n for n in nums if 100 <= n <= 20000]
        if nums:
            return nums
    return []


def _to_jpeg(content: bytes) -> bytes:
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(content)))
    img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
    if img.mode in ("RGBA", "LA", "P"):   # nền trong suốt → nền trắng
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, "white")
        bg.paste(img, mask=img.getchannel("A"))
        img = bg
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=88)
    return out.getvalue()


async def image_blocks(urls: list[str]) -> list[dict | None]:
    return list(await asyncio.gather(*(image_block(u) for u in urls)))


def earlier_customer_images(msgs: list[dict], page_id: str, current: list[str], hours: int = 24) -> list[str]:
    """Ảnh khách gửi trước cụm tin này trong 24 giờ (review 24/11: địa chỉ nằm trong ảnh gửi 2 phút trước, lượt
    sau bot không còn thấy ảnh → xin lại địa chỉ). Cũ → mới, tối đa 4."""
    times = [t for t in (_ts(m) for m in msgs) if t]
    if not times:
        return []
    since = max(times) - timedelta(hours=hours)
    out: list[str] = []
    for m in msgs:
        t = _ts(m)
        if str((m.get("from") or {}).get("id")) == page_id or not t or t < since:
            continue
        for a in m.get("attachments") or []:
            u = a.get("url")
            if a.get("type") == "photo" and u and u not in current and u not in out:
                out.append(u)
    return out[-MAX_EARLIER_IMAGES:]


def voucher_applies(msgs: list[dict], page_id: str, now=None) -> bool:
    """Sale gửi tin "giảm 30 baht + miễn ship" trong 3 ngày qua và khách nhắc tới ưu đãi SAU tin đó (chủ shop 25/11).
    Câu bot tự gửi nhắc lại ưu đãi không tính (không tự gia hạn)."""
    since = (now or datetime.now(timezone.utc)) - timedelta(days=VOUCHER_DAYS)
    sent = False
    for m in sorted((m for m in msgs if _ts(m)), key=_ts):
        f, text = m.get("from") or {}, clean_text(m.get("message"))
        if str(f.get("id")) == page_id:
            admin = str(f.get("admin_name") or "")
            if (_ts(m) >= since and is_voucher_message(text) and "(Public API)" not in admin
                    and admin.strip().lower() not in config.BOT_BROWSER_ADMIN_NAMES):
                sent = True
        elif sent and mentions_voucher([text]):
            return True
    return False


def page_streak(msgs: list[dict], page_id: str) -> int:
    """Số tin page đã thực sự gửi cho khách kể từ tin cuối của khách (tin chào tự động, sale, bot).
    Bỏ qua dòng hệ thống của Pancake (lượt bấm quảng cáo, thông báo "đã trả lời…")."""
    n = 0
    for m in reversed(msgs):
        if str((m.get("from") or {}).get("id")) != page_id:
            break
        text = clean_text(m.get("message"))
        sent = [a for a in m.get("attachments") or [] if a.get("type") in ("photo", "video", "file", "image")]
        if (str(m.get("id") or "").startswith("ad-") or "đã trả lời" in text or _SYSTEM_LINE.match(text)
                or fb_system_line(m)):
            continue
        if text or sent:
            n += 1
    return n


def height_weight_asks(msgs: list[dict], page_id: str) -> int:
    """Số tin liền nhau gần nhất của page có hỏi chiều cao cân nặng."""
    n = 0
    for m in reversed(msgs):
        text = clean_text(m.get("message"))
        if (str((m.get("from") or {}).get("id")) != page_id or not text or _SYSTEM_LINE.match(text)
                or not (m.get("from") or {}).get("admin_name")):
            continue
        if not asks_height_weight(text):
            break
        n += 1
    return n


_QTY_BEFORE = re.compile(r"(\d+)\s*(?:ตัว|ชิ้น|เซ็ต|ชุด)")


def add_shipping(text: str, price: float, ship: float) -> str:
    """Báo giá 1 cái mà quên phí ship → chèn "+ ค่าส่ง 50 บาท รวม 649 บาท" ngay sau giá (review 25/11)."""
    if not text or not ship or not price:
        return text
    total = price + ship

    def num(v):
        return r"(?<![\d,])" + f"{v:,.0f}".replace(",", ",?") + r"(?![\d,]*\d)"
    if (re.search(num(total), text) or re.search(rf"ส่ง\D{{0,12}}{num(ship)}|\+\s*{num(ship)}", text)
            or re.search(r"รวม(?:ค่า)?ส่ง", text)):
        return text
    for m in re.finditer(num(price) + r"\s*(?:บาท|฿)(?:\s*(?:ต่อ|/)\s*(?:1\s*)?(?:ตัว|ชิ้น))?", text):
        before = _QTY_BEFORE.findall(text[text.rfind("\n", 0, m.start()) + 1:m.start()])
        if (before and before[-1] != "1") or re.search(r"งบ\S*\s*$", text[:m.start()]) or re.match(r"\s*[x×*]", text[m.end():]):
            continue
        return f"{text[:m.end()]} (+ ค่าส่ง {ship:,.0f} บาท รวม {total:,.0f} บาท){text[m.end():]}"
    return text


async def collection_context(ctx: ToolContext, p, introduce: bool = True) -> dict | None:
    """Bộ sưu tập của mã khách đang hỏi: các mã bán kèm + giá, để bot tư vấn cùng lúc. Lỗi → thôi, bot tư vấn như cũ."""
    others = ctx.catalog.collection(p)
    if not others:
        return None
    try:
        prices, designs = {}, []
        for x in [p, *others]:
            vs = await ctx.pos.variants(x.ma_sp)
            prices[x.ma_sp] = pricing.single_price(ctx.catalog, x, vs[0].price if vs else None, ctx.customer_type)
            if not prices[x.ma_sp]:
                continue
            q = pricing.quote(ctx.catalog, [{"ma_sp": x.ma_sp, "qty": 1}], prices, ctx.customer_type)
            designs.append({"code": x.short, "name": x.ten_thai, "price_1_piece_baht": q.subtotal,
                            "shipping_1_piece_baht": q.ship_fee,
                            "colors_for_sale": sorted({v.color for v in vs if not x.mau_ban or v.color in x.mau_ban}),
                            "customer_is_asking_about_this": x is p})
        if len(designs) < 2:
            return None
        pair = pricing.quote(ctx.catalog, [{"ma_sp": m, "qty": 1} for m, v in prices.items() if v][:2], prices,
                             ctx.customer_type)
        said = " ".join(t for who, t in ctx.chat or [] if who == "page").upper()
        known = any(x.short.upper() in said for x in others)
        return {"designs": designs, "any_2_pieces_mixed_free_shipping": pair.ship_fee == 0,
                "introduce_now": introduce and not known}
    except Exception:
        log.exception("Không lấy được bộ sưu tập của %s", p.ma_sp)
        return None


def _other_designs(collection: dict | None) -> list[dict]:
    return [d for d in (collection or {}).get("designs", []) if not d["customer_is_asking_about_this"]]


def collection_problem(ctx: ToolContext, collection: dict | None, text: str) -> str | None:
    """Báo giá lần đầu mà AI quên giới thiệu các mẫu cùng bộ → soạn lại 1 lần."""
    if not collection or not collection["introduce_now"] or ctx.handed_off or ctx.order_done:
        return None
    miss = [d for d in collection["designs"] if d["code"].upper() not in text.upper()]
    if not _PRICE.search(text) or not miss:
        return None
    return ("STOP: the shop sells these designs as one set and has not introduced them yet. Write the same reply again and "
            "add one short line for each of these designs (code, sleeve/cut, 1-piece price, shipping): "
            + json.dumps(miss, ensure_ascii=False)
            + (". Then one line: any 2 pieces mixed ship free." if collection["any_2_pieces_mixed_free_shipping"] else ""))


async def add_collection_photo(ctx: ToolContext, collection: dict | None, messages: list[str]) -> bool:
    """Câu trả lời vừa giới thiệu cả bộ → gửi kèm ảnh tổng hợp các mẫu."""
    text = " ".join(messages or []).upper()
    if (not collection or not collection["introduce_now"] or ctx.handed_off or ctx.order_done
            or not any(d["code"].upper() in text for d in _other_designs(collection))):
        return False
    cur = next(d["code"] for d in collection["designs"] if d["customer_is_asking_about_this"])
    p = ctx.catalog.get(cur)
    over = next((u for u, _, is_over in _photos(p) if is_over), None)
    sent = {u for a in ctx.actions if a["type"] == "send_images" for u in a["images"]}
    # ảnh tổng hợp của mã khác trong bộ (cùng một ảnh, khác file) đã có trong lượt này thì thôi
    overs = {u for d in collection["designs"] for u, _, is_over in _photos(ctx.catalog.get(d["code"])) if is_over}
    if not over or sent & overs:
        return False
    ctx.actions.append({"type": "send_images", "images": [over]})
    return True


async def with_shipping(ctx: ToolContext, result, fallback=None) -> list[str]:
    """Áp add_shipping cho mỗi mã vừa tra / báo giá (không có thì mã đang nói). Lỗi → giữ nguyên câu."""
    msgs = result.messages or []
    try:
        if not msgs or ctx.order_done or ctx.handed_off or ctx.voucher or any(
                (c.get("output") or {}).get("discount_baht") or (c.get("output") or {}).get("new_customer_perk_baht")
                for c in result.tool_calls):
            return msgs
        codes = []
        for c in result.tool_calls:
            if c["tool"] == "get_product":
                codes.append(c["input"].get("code"))
            elif c["tool"] == "quote_price":
                codes += [i.get("code") for i in c["input"].get("items") or []]
        found = {p.ma_sp: p for p in (ctx.catalog.get(c) for c in codes if c) if p}
        for p in found.values() or ([fallback] if fallback else []):
            vs = await ctx.pos.variants(p.ma_sp)
            price = pricing.single_price(ctx.catalog, p, vs[0].price if vs else None, ctx.customer_type)
            if not price:
                continue
            q = pricing.quote(ctx.catalog, [{"ma_sp": p.ma_sp, "qty": 1}], {p.ma_sp: price}, ctx.customer_type)
            msgs = [add_shipping(m, q.subtotal, q.ship_fee) for m in msgs]
    except Exception:
        log.exception("Thêm phí ship lỗi")
        return result.messages or []
    return msgs


_PRICE = re.compile(r"\d[\d,.]*\s*(?:บาท|฿)|฿\s*\d")
_ALL_COLORS = re.compile(r"อย่างละ|ทุกสี|สีละ")


def photo_to_add(ctx: ToolContext, result, msgs: list[dict], page_id: str):
    """Sản phẩm cần tự thêm ảnh, hoặc None. Báo giá 1 mã mà AI quên gửi ảnh, khách chưa thấy ảnh nào và chưa chọn đủ
    màu + size (review 24/11, GAM: khoảng 12% lượt báo giá đầu không có ảnh; chủ shop duyệt)."""
    if result.no_reply or not _PRICE.search(" ".join(result.messages or [])):
        return None
    if ctx.handed_off or ctx.order_done or any(a["type"] in ("send_images", "handoff", "create_order")
                                               for a in ctx.actions):
        return None
    codes = set()
    for c in result.tool_calls:
        if c["tool"] == "get_product":
            codes.add(c["input"].get("code"))
        elif c["tool"] == "quote_price":
            codes |= {i.get("code") for i in c["input"].get("items") or []}
    found = {p.ma_sp: p for p in (ctx.catalog.get(c) for c in codes if c) if p}
    if len(found) != 1:
        return None
    p = next(iter(found.values()))
    # Chỉ xét 24 giờ qua; ảnh gửi trước lần khách bấm quảng cáo gần nhất không tính là đã xem (review 24/11, K-Son
    # นวพล: sale gửi ảnh 2 ngày trước, khách bấm quảng cáo lại hỏi giá → vẫn phải có ảnh)
    times = [t for t in (_ts(m) for m in msgs) if t]
    since = max(times) - timedelta(hours=24) if times else None
    last_click = max((t for m in msgs if any(a.get("type") == "ad_click" for a in m.get("attachments") or [])
                      and (t := _ts(m))), default=None)
    texts = []
    for m in msgs:
        t = _ts(m)
        if t and since and t < since:
            continue
        if str((m.get("from") or {}).get("id")) != page_id:
            texts.append(clean_text(m.get("message")))
        elif any(a.get("type") == "photo" for a in m.get("attachments") or []) and not (t and last_click
                                                                                        and t < last_click):
            return None   # khách vừa được gửi ảnh
    if stated_sizes(texts) and (named_colors(texts, p) or color_labels(texts, p)
                                or _ALL_COLORS.search(" ".join(texts))):
        return None
    return p


async def add_forgotten_photo(ctx: ToolContext, result, msgs: list[dict], page_id: str) -> bool:
    """Tự thêm ảnh vào lượt này. Lỗi hoặc không có ảnh → thôi, câu trả lời vẫn gửi bình thường."""
    try:
        p = photo_to_add(ctx, result, msgs, page_id)
        if not p:
            return False
        for kind in ("colors_overview", "product"):   # ảnh tổng hợp các màu; chưa có thì ảnh sản phẩm
            await run_tool(ctx, "send_images", {"code": p.ma_sp, "kind": kind})
            if ctx.actions and ctx.actions[-1]["type"] == "send_images":
                if ctx.actions[-1]["images"]:
                    return True
                ctx.actions.pop()
    except Exception:
        log.exception("Tự thêm ảnh lỗi")
    return False


def _save_order(conv_id: str, mode: str, o: dict) -> None:
    db.execute(_conn, "INSERT INTO orders (conv_id, at, total, mode, items, pos_id, delivery) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?)",
               (conv_id, db.now_iso(), o["total_baht"], mode, json.dumps(o["signature"]),
                str((o.get("pos_result") or {}).get("id") or "") or None, json.dumps(o.get("delivery") or {})))


async def _load_messages(page_id: str, conv_id: str) -> dict:
    d = await pages.messages(page_id, conv_id)
    return d


def _ad_click_times(d: dict) -> list[str]:
    """Mọi lần khách bấm quảng cáo (Pancake ghi ở khách hàng và ở tin ad_click)."""
    return ([x["inserted_at"] for c in d.get("customers") or [] for x in c.get("ad_clicks") or []
             if x.get("inserted_at")]
            + [m["inserted_at"] for m in d.get("messages") or [] if m.get("inserted_at")
               and any(a.get("type") == "ad_click" for a in m.get("attachments") or [])])


def _first_customer_time(d: dict, page_id: str) -> str | None:
    times = [m.get("inserted_at") for m in d.get("messages", [])
             if str((m.get("from") or {}).get("id")) != page_id and m.get("inserted_at")]
    for c in d.get("customers") or []:  # lượt bấm quảng cáo đầu tiên cũng tính là lần đầu khách đến
        times += [x.get("inserted_at") for x in c.get("ad_clicks") or [] if x.get("inserted_at")]
    return min(times) if times else None


_CODE_LIKE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,5}-?\d{2,6})(?![A-Za-z0-9])")
_URL = re.compile(r"(?:https?://|www\.)\S+")


def unknown_codes(texts: list[str], full_catalog) -> list[str]:
    """Chuỗi trông như mã sản phẩm (chữ + số, vd TEST01) trong tin khách mà KHÔNG có trong Sheet SAN_PHAM."""
    out = []
    for t in texts:
        for m in _CODE_LIKE.finditer(_URL.sub(" ", t or "")):
            code = m.group(1).replace("-", "").upper()
            # "JLSM2202" / "JL-SM2202": mã đội (2–3 chữ) dính trước mã ngắn → vẫn là mã đã biết
            known = any(full_catalog.get(code[i:]) for i in (0, 2, 3))
            if not known and code not in out:
                out.append(code)
    return out


# Review 8/12 (anh duyệt mục 5, Daisy): có mã lạ mà AI viết "ที่ส่งมาไม่ใช่สินค้าของทางร้านนะคะ แต่…" (không nhắc mã)
_NOT_OURS = re.compile(r"(?:ที่(?:คุณ)?(?:ลูกค้า)?ส่งมา|รหัส(?:นี้)?|สินค้า(?:นี้)?|ตัวนี้|อันนี้|แบบนี้)?\s*"
                       r"(?:ยัง)?ไม่(?:ใช่|ได้เป็น)สินค้า(?:ของ)?(?:ทาง)?(?:ร้าน|เพจ)[^\s]*\s*(?:แต่\s*)?")


def drop_not_ours(text: str) -> str:
    """Bỏ câu nói "không phải hàng của shop" khi hội thoại có mã lạ (khách không sai, mã do câu chào quảng cáo)."""
    if not text or not _NOT_OURS.search(text):
        return text
    out = re.sub(r"[ \t]{2,}", " ", _NOT_OURS.sub("", text))
    return "\n".join(line.strip() for line in out.split("\n")).strip()


def drop_unknown_codes(text: str, codes: list[str]) -> str:
    """Review 5/12 (anh duyệt mục 3): bỏ mã lạ (vd TEST01 trong câu chào quảng cáo) khỏi câu bot, kể cả đoạn
    "รหัส TEST01 ไม่ใช่สินค้าของทางร้านนะคะ แต่…" — khách không cần biết mã đó."""
    if not codes or not text:
        return text
    alt = "|".join(re.escape(c) for c in sorted(codes, key=len, reverse=True))
    code = rf"(?<![A-Za-z0-9])(?:{alt})(?![A-Za-z0-9])"
    out = re.sub(rf"\(?(?:รหัส(?:สินค้า)?\s*)?{code}\)?\s*"
                 r"(?:(?:ไม่ใช่|ไม่มี|ไม่ได้|ไม่พบ|ไม่ตรง)\S*\s*(?:แต่\s*)?)?", "", text, flags=re.I)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return "\n".join(line.strip() for line in out.split("\n")).strip()


# Size chữ khách tự nói, kể cả gõ sai / dính chữ Thái (review 23/11: "สีน้ำตาลไชs1ตัว" = nâu, size S, 1 cái).
# Chữ size đi liền số chỉ tính khi số đó là số lượng ("s1ตัว"); "M1", "M.2" trơn là nhãn màu trên ảnh → bỏ qua.
_SIZE_TOKEN = re.compile(r"(?<![A-Za-z0-9])(XXXL|XXL|XS|XL|[2-6]XL|[2-6]X|S|M|L)"
                         r"(?![A-Za-z])(?![\s.\-]*[0-9]+(?![0-9])(?!\s*(?:ตัว|ชิ้น|ตว)))", re.IGNORECASE)
_SIZE_WORD = re.compile(r"size|sz", re.IGNORECASE)   # "sizeM" / "szL" → tách chữ size ra
_SIZE_NORMAL = {"XXL": "2XL", "XXXL": "3XL"}
# Size viết bằng chữ Thái (review 7/12, LuxeMan เฮียฮัว: "สีฟ้ากับสีเทาคับเบอร์แอว" = size L, bot vẫn hỏi chiều cao
# cân nặng). Chỉ tính khi đứng sau "เบอร์ / ไซส์ / size" hoặc cả tin chỉ là size, để không bắt nhầm chữ khác.
_TH_SIZE = r"(?:([2-6])\s*)?(เอ็?[กค]ซ?์?\s*แอ[่้]?[ลว]|แอ[่้]?[ลว]|เอ็?ม|เอ[สซ])"
_TH_SIZE_RE = re.compile(rf"(?:(?:เบอร์|ไซส์|ไซซ์|ไซ้|ไซ|size|sz)\s*{_TH_SIZE}"
                         rf"|^\s*{_TH_SIZE}\s*(?:ครับ|คับ|ค่ะ|คะ|นะ|จ้า)?\s*$)", re.IGNORECASE)


def _th_size(m: re.Match) -> str:
    num, word = (m.group(1), m.group(2)) if m.group(2) else (m.group(3), m.group(4))
    word = re.sub(r"\s", "", word)
    s = ("XL" if word.startswith("เอ") and word[-1] in "ลว" else "L" if word[-1] in "ลว"
         else "M" if word.endswith("ม") else "S")
    return f" {num + s if num and s == 'XL' else s} "


def earlier_customer_texts(msgs: list[dict], page_id: str, latest: list[str], hours: int = 24) -> list[str]:
    """Tin chữ của khách trong 24 giờ qua, trừ cụm tin mới nhất (để biết khách đã nói size ở tin trước)."""
    times = [t for t in (_ts(m) for m in msgs) if t]
    if not times:
        return []
    since = max(times) - timedelta(hours=hours)
    out = [clean_text(m.get("message")) for m in msgs
           if str((m.get("from") or {}).get("id")) != page_id and _ts(m) and _ts(m) >= since]
    return [t for t in out if t and t not in (latest or [])]


# Review 16/12 (chủ shop duyệt): "ไซร์44" / "size 44" = vòng ngực (áo) hoặc vòng eo (quần) 44 inch
_SIZE_INCH = re.compile(r"(?:ไซ[สซร]์?|ไซ้|ไซ|size|sz|เบอร์)\s*(\d{2})(?![\d.,]|\s*(?:kg|กก|กิโล|โล|ซม|cm))", re.IGNORECASE)


def size_inches(texts: list[str]) -> list[int]:
    """Số 28–60 khách ghi sau chữ size/ไซส์/เบอร์ (người Thái ghi size theo vòng ngực/eo bằng inch)."""
    out = []
    for t in texts or []:
        for m in _SIZE_INCH.finditer(_URL.sub(" ", t or "")):
            n = int(m.group(1))
            if 28 <= n <= 60 and n not in out:
                out.append(n)
    return out


def recommended_size_24h(conv_id: str, hours: int = 24) -> dict | None:
    """Size bot đã chốt (recommend_size trả size) ở hội thoại này trong 24 giờ, mới nhất. Review 16/12 (
    anh duyệt): khách nhắn vụn nhiều tin → tin "อก46" và câu chốt 3XL trôi khỏi 16 tin gần nhất → bot hỏi ngực lại."""
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    for (raw,) in db.rows(_conn, "SELECT tool_calls FROM drafts WHERE conv_id=? AND at>=? AND tool_calls LIKE "
                                 "'%recommend_size%' ORDER BY at DESC LIMIT 5", (conv_id, since)):
        try:
            calls = json.loads(raw or "[]")
        except Exception:
            continue
        for c in reversed(calls):
            out = c.get("output") or {}
            if c.get("tool") == "recommend_size" and out.get("status") == "ok" and out.get("size"):
                inp = {k: v for k, v in (c.get("input") or {}).items() if v not in (None, False, "")}
                return {"code": inp.pop("code", None), "size": out["size"], "from_measurements": inp}
    return None


def stated_sizes(texts: list[str]) -> list[str]:
    """Các size chữ (S, M, L, XL, 2XL…) có trong tin mới nhất của khách, theo thứ tự, không trùng."""
    out = []
    for t in texts or []:
        t = _TH_SIZE_RE.sub(_th_size, _URL.sub(" ", t or ""))
        for m in _SIZE_TOKEN.finditer(_SIZE_WORD.sub(" ", t)):
            s = m.group(1).upper()
            s = _SIZE_NORMAL.get(s, s[0] + "XL" if re.fullmatch(r"[2-6]X", s) else s)
            if s not in out:
                out.append(s)
    return out


# Nhãn màu in trên ảnh, vd tên màu "น้ำตาล (M1)" → khách gõ "M1.M.2" = nâu + navy (review 23/11, ROVEX4MEN)
_LABEL_IN_NAME = re.compile(r"\(\s*([A-Za-z])\s*\.?\s*([0-9]{1,2})\s*\)")
_QTY_AFTER = re.compile(r"\s*(?:ตัว|ชิ้น|ตว)")


def _color_names_of(p) -> dict[str, list[str]]:
    """{mã màu: [các tên Thai/Anh để dò]} của sản phẩm: tên riêng trong Sheet (bỏ nhãn "(M1)") + bảng chung."""
    from app.agent.tools import COLOR_ALIASES   # tránh import vòng
    codes = list(p.mau_ban) or list(p.ten_mau) or list(COLOR_ALIASES)
    out = {}
    for c in codes:
        own = _LABEL_IN_NAME.sub("", p.ten_mau.get(c, "")).replace("สี", "").strip()
        out[c] = [n for n in [own, *COLOR_ALIASES.get(c, [])] if n]
    return out


def color_labels(texts: list[str], p) -> list[dict]:
    """Nhãn màu (M1, M.2, m 3…) khách gõ, đổi ra màu theo tên màu của sản phẩm. "M 1 ตัว" = size M, 1 cái → bỏ."""
    if p is None:
        return []
    labels = {}
    for code, name in p.ten_mau.items():
        m = _LABEL_IN_NAME.search(name or "")
        if m:
            labels[(m.group(1).upper(), int(m.group(2)))] = {
                "label": f"{m.group(1).upper()}{int(m.group(2))}", "color": code,
                "name": _LABEL_IN_NAME.sub("", name).strip()}
    if not labels:
        return []
    letters = "".join(sorted({k[0] for k in labels}))
    tok = re.compile(rf"(?<![A-Za-z0-9])([{letters}])[\s.\-]*([0-9]{{1,2}})(?![0-9])", re.IGNORECASE)
    out = []
    for t in texts or []:
        for m in tok.finditer(_URL.sub(" ", t or "")):
            if _QTY_AFTER.match(t, m.end()):
                continue
            hit = labels.get((m.group(1).upper(), int(m.group(2))))
            if hit and hit not in out:
                out.append(hit)
    return out


def named_colors(texts: list[str], p) -> list[str]:
    """Mã màu khách gọi tên trong tin mới nhất ("ขาว.ดำ" → [WH, BL]), theo thứ tự khách gõ."""
    if p is None:
        return []
    text = _URL.sub(" ", " ".join(texts or [])).lower()
    found = []
    for code, names in _color_names_of(p).items():
        pos = []
        for n in names:
            n = n.lower()
            if re.fullmatch(r"[a-z ]+", n):
                m = re.search(rf"\b{re.escape(n)}\b", text) if len(n) >= 3 else None
                if m:
                    pos.append(m.start())
            elif n in text:
                pos.append(text.index(n))
        if pos:
            found.append((min(pos), code))
    return [c for _, c in sorted(found)]


_FB_COMMENT_CHAT = re.compile(r"Facebook สร้างแชทนี้ขึ้นเนื่องจาก|created this chat because .* commented", re.I)


def comment_created_chat(msgs: list[dict], page_id: str) -> bool:
    """Chat Facebook tự tạo khi khách bình luận ("Facebook สร้างแชทนี้ขึ้นเนื่องจาก… แสดงความคิดเห็น…"),
    page chưa nhắn gì: Facebook chỉ cho page mở chat này bằng "nhắn riêng từ bình luận"."""
    if any(str((m.get("from") or {}).get("id")) == page_id and clean_text(m.get("message")) for m in msgs):
        return False
    return any(_FB_COMMENT_CHAT.search(clean_text(m.get("message"))) for m in msgs)


# Khách hỏi hàng của đơn đã đặt tới chưa (review 23/11: "มายังครับ", "ถึงวันไหนครับ", "เสื้อได้วันไหนครับ")
_ORDER_STATUS = re.compile(r"มายัง|มาถึงยัง|ถึงยัง|ถึงวันไหน|ถึงเมื่อไหร่|ได้วันไหน|ได้ของวันไหน|ได้ของยัง|ได้รับยัง"
                           r"|ส่งยัง|ส่งของยัง|ส่งหรือยัง|จัดส่งยัง|ยังไม่ได้(?:รับ)?(?:ของ|สินค้า|เสื้อ)|ยังไม่ถึง"
                           r"|ของยังไม่มา|เมื่อไหร่จะ(?:ได้|ถึง|มา)|เลขพัสดุ|เลขแทร็?ค|ติดตามพัสดุ|สั่งไปแล้ว|สั่งแล้ว")
# Dấu hiệu khách đã có đơn: tin POS báo đã giao cho hãng vận chuyển, hoặc tin xác nhận đơn của bot / sale
_SHIPPED = re.compile(r"คำสั่งซื้อของคุณถูกส่ง")
_ORDER_CONFIRMED = re.compile(r"รับออเดอร์เรียบร้อย|ได้รับการยืนยันการสั่งซื้อ|สั่งซื้อสำเร็จ|ยืนยันออเดอร์แล้ว")
# Mẫu tóm tắt đơn của sale ("ไซซ์: SIZE M / ราคา 1150 บาท / … กรุณายืนยันการสั่งซื้อ") — tin khuyến mãi hàng loạt
# cũng có "ยืนยันการสั่งซื้อ" nhưng không có size → phải có đủ size + giá
_ORDER_SUMMARY = re.compile(r"(?=[\s\S]*ยืนยันการสั่งซื้อ)(?=[\s\S]*(?:ไซซ์|ไซส์|size))(?=[\s\S]*บาท)", re.IGNORECASE)
EARLIER_ORDER_AGE = timedelta(hours=24)   # đơn mới tạo trong 24 giờ: bot tự trả lời ngày nhận (đã có trong xác nhận)


# Review 17/12 (anh duyệt mục 4.4, Aura): khách đã nhận hàng chê "ของไม่ตรงปกเลย" → bot hỏi "không giống chỗ nào"
# rồi mới chuyển sale. Hàng ĐÃ NHẬN bị chê → chuyển sale ngay. Câu lo trước ("กลัวไม่ตรงปก", "ถ้าไม่ตรงปก…") không tính.
_RECEIVED_BAD = re.compile(r"ไม่ตรงปก|ไม่เหมือน(?:ใน)?รูป|ส่ง(?:ของ|สินค้า|เสื้อ)?ผิด(?:สี|ไซ|ตัว|แบบ|ของ|มา)|ผิดสี|ผิดไซ|ผิดแบบ|คนละ(?:แบบ|สี|ตัว)|ของเสีย|ชำรุด|ขาดแล้ว"
                           r"|(?<!ไม่)เสียใจมาก|สั่งสี[^|]{1,15}?(?:ส่ง|ได้)(?:มา)?สี")
_WORRY = re.compile(r"กลัว|ถ้า|หาก|ไหม|มั้ย|มั๊ย|มัย|หรือเปล่า|รึเปล่า|ป่าว|ป่ะ|ขอให้|ต้องตรงปก|เคย(?:สั่ง|เจอ|โดน)|ร้านอื่น|เจ้าอื่น")
_GOT_IT = re.compile(r"สั่งสี[^|]{1,15}?(?:ส่ง|ได้)(?:มา)?สี|ได้รับ(?:ของ|สินค้า|แล้ว)?|ได้ของ|ของมา(?:ถึง)?|ส่งมา|ที่สั่ง(?:ไป|มา)|มาแล้ว|ถึงแล้ว")


def received_complaint(texts: list[str], had_order: bool) -> bool:
    joined = re.sub(r"\s+", "", " ".join(texts or []))
    if not _RECEIVED_BAD.search(joined) or _WORRY.search(joined):
        return False
    return had_order or bool(_GOT_IT.search(joined))


def asks_order_status(texts: list[str]) -> bool:
    return bool(_ORDER_STATUS.search(re.sub(r"\s+", "", " ".join(texts or []))))


def has_earlier_order(msgs: list[dict], page_id: str, conv_id: str) -> bool:
    """Khách đã có đơn: POS đã báo giao vận chuyển, hoặc có đơn / tin xác nhận đơn cũ hơn 24 giờ."""
    cutoff = datetime.now(timezone.utc) - EARLIER_ORDER_AGE
    for m in msgs:
        if str((m.get("from") or {}).get("id")) != page_id:
            continue
        text = clean_text(m.get("message"))
        if _SHIPPED.search(text):
            return True
        if (_ORDER_CONFIRMED.search(text) or _ORDER_SUMMARY.match(text)) and (_ts(m) or cutoff) < cutoff:
            return True
    if _conn is not None:
        row = db.one(_conn, "SELECT 1 FROM orders WHERE conv_id=? AND mode='live' AND at<?",
                     (conv_id, cutoff.isoformat()))
        if row:
            return True
    return False


def page_cfg(data, page_id: str) -> dict:
    return data.page(page_id) or {}


_POST_LINK = re.compile(r"facebook\.com/(?:reel|videos|posts|watch/\?v=|[^/\s'\"]+/(?:posts|videos))/?(\d{8,})")


def _ids(d: dict, conv_tags: list) -> tuple[list[str], list[str]]:
    ad_ids, post_ids = set(), set()
    # Chỉ lần bấm quảng cáo MỚI NHẤT (review 7/12, Araxys: bấm quảng cáo AK278 chưa khai báo, nhưng lần
    # bấm 14/05 là bài của AK274 → bot báo giá nhầm AK274). Lần bấm cũ không còn là sản phẩm khách đang hỏi.
    clicks = [x for c in d.get("customers") or [] for x in c.get("ad_clicks") or []]
    if clicks:
        newest = max(str(x.get("inserted_at") or "") for x in clicks)
        clicks = [x for x in clicks if str(x.get("inserted_at") or "") == newest]
    for c in [{"ad_clicks": clicks}]:
        for x in c.get("ad_clicks") or []:
            if x.get("ad_id"):
                ad_ids.add(str(x["ad_id"]))
            if x.get("post_id"):
                post_ids.add(str(x["post_id"]))
                post_ids.add(str(x["post_id"]).split("_")[-1])
    # Khách vào từ BÌNH LUẬN bài viết (không bấm quảng cáo): mã bài nằm ở "activities" và link trong tin hệ thống
    for act in d.get("activities") or []:
        att = act.get("attachments") or {}
        for pid in [*(att.get("ids") or []), (att.get("target") or {}).get("id")]:
            if pid:
                post_ids.add(str(pid).split("_")[-1])
        if act.get("post_id"):
            post_ids.add(str(act["post_id"]).split("_")[-1])
    for m in d.get("messages") or []:
        links = [str(m.get("message") or "")] + [str(t.get("link") or "") for t in m.get("message_tags") or []]
        for s in links:
            post_ids.update(_POST_LINK.findall(s))
    for pid in list(post_ids):
        r = db.one(_conn, "SELECT target_id FROM post_map WHERE post_id=?", (pid,))
        if r:
            post_ids.add(r[0])
    return sorted(ad_ids), sorted(post_ids)


def bot_order_info(row) -> dict:
    """Một đơn bot đã tạo ở hội thoại này (24 giờ) cho AI: khách hỏi "bao giờ nhận" thì trả lời theo ngày dự kiến lúc
    lên đơn, không chuyển sale (chủ shop duyệt 2/12). row = (at, total, items, pos_id, delivery)."""
    info = {"total_baht": row[1], "items": json.loads(row[2] or "[]")}
    try:
        info["ordered_at_bangkok"] = rules.parse_ts(row[0]).astimezone(config.TZ).strftime("%d/%m %H:%M")
    except Exception:
        pass
    d = json.loads(row[4] or "{}") if len(row) > 4 else {}
    if d.get("days_min") is not None:
        info["delivery_days_from_order_day"] = f"{d['days_min']}–{d['days_max']}"
        if d.get("arrive_earliest"):
            info["expected_arrival"] = f"{d['arrive_earliest']}–{d['arrive_latest']}"
    return info


# ---------------- Xử lý một lượt ----------------
async def process(page_id: str, conv_id: str) -> None:
    if config.BOT_KILL_SWITCH:
        return
    data = sheet_store.get()
    active, mode = data.page_active(page_id)
    if not active:
        return
    test_conv = conv_id in config.LIVE_TEST_CONVS
    if test_conv:
        mode = "live"
    day = today()
    state = db.conv_day(_conn, conv_id, day)
    notes = []

    # Thẻ dừng
    row = db.one(_conn, "SELECT tag_ids, updated FROM conv_tags WHERE conv_id=?", (conv_id,))
    tag_ids = set(json.loads(row[0])) if row else set()
    by_id = {v: k for k, v in (await pages.tag_ids(page_id)).items()}
    tag_names = {by_id[t] for t in tag_ids if t in by_id}
    stop = rules.stop_reason(tag_names)
    # Bot chỉ dừng theo THẺ (sale n / Cần sale / …). Sale nhắn tay mà không gắn thẻ → bot vẫn chăm khách.
    # Đã chuyển sale trong ngày nhưng sau đó thẻ được cập nhật mà không còn thẻ dừng (sale gỡ "Cần sale") → bot làm tiếp.
    handed = state["handed_off"] and not (row and state.get("handed_at") and row[1] > state["handed_at"])
    # Thẻ "không mua" do BOT gắn (khách từ chối): khách nhắn lại hỏi mua → bot gỡ thẻ và trả lời tiếp;
    # thẻ do sale gắn tay → vẫn dừng như cũ.
    bot_khong_mua = False
    if db.one(_conn, "SELECT 1 FROM khong_mua WHERE conv_id=?", (conv_id,)):
        has_tag = any(n.strip().lower() == KHONG_MUA for n in tag_names)
        if has_tag and not rules.stop_reason({n for n in tag_names if n.strip().lower() != KHONG_MUA}):
            bot_khong_mua, stop = True, None
        elif not has_tag:
            db.execute(_conn, "DELETE FROM khong_mua WHERE conv_id=?", (conv_id,))
    if mode == "live":
        if stop or handed:
            return
        if state["turns"] >= config.MAX_BOT_TURNS_PER_DAY:
            return
    elif stop:  # shadow: vẫn soạn nháp để chấm, nhưng ghi lý do lẽ ra bot phải dừng
        notes.append(f"lẽ ra dừng: {stop}")

    if db.cost_today(_conn, day) >= config.DAILY_COST_LIMIT_USD:
        if mode == "live":
            await _live_handoff(page_id, conv_id, "vượt giới hạn chi phí ngày")
        notes.append("vượt giới hạn chi phí ngày")
        return

    d = await _load_messages(page_id, conv_id)
    msgs = sorted(d.get("messages", []), key=lambda m: m.get("inserted_at", ""))
    wait = greeting_wait(msgs, page_id)
    if wait > 0:   # mới chỉ có lời chào tự động → chờ rồi đọc lại (sale / chatbot page trả lời trước thì bot im)
        await asyncio.sleep(wait)
        d = await _load_messages(page_id, conv_id)
        msgs = sorted(d.get("messages", []), key=lambda m: m.get("inserted_at", ""))
    if await add_voice_text(msgs, page_id):
        notes.append("khách gửi tin thoại → đã chuyển thành chữ")
    streak = page_streak(msgs, page_id)
    for m in msgs:
        f = m.get("from") or {}
        if f.get("id") != page_id and f.get("name"):
            _customer_names[conv_id] = f["name"]
            break
    icons = icon_only_batch(msgs, page_id, _handled_upto.get(conv_id))
    if bot_khong_mua:
        _, _, new_texts = build_transcript(msgs, page_id, _handled_upto.get(conv_id))
        if icons or not needs_reply(new_texts) or clear_decline(new_texts) or not (
                wants_to_buy(new_texts) or (new_photo(msgs, page_id, _handled_upto.get(conv_id))
                                             and not _DECLINE.search("".join(new_texts).replace(" ", "")))):
            return   # khách đã từ chối, chưa hỏi mua lại (chào / thả icon / than phiền…) → im lặng, giữ thẻ
        if mode == "live":
            await _safe_tag(page_id, conv_id, KHONG_MUA, False)
            db.execute(_conn, "DELETE FROM khong_mua WHERE conv_id=?", (conv_id,))
        notes.append("khách nhắn lại sau khi từ chối → gỡ thẻ không mua")
    if icons:
        # Review 4/12 (anh duyệt mục 1): đã có đơn bot trong 24 giờ → sticker/icon là cảm ơn, im lặng, không "Cần sale"
        since_o = (datetime.now(config.TZ) - timedelta(hours=24)).astimezone(timezone.utc).isoformat()
        ordered = db.one(_conn, "SELECT 1 FROM orders WHERE conv_id=? AND at>=? AND mode='live'", (conv_id, since_o))
        # Review 5/12 (anh duyệt mục 2): bot vừa xin lỗi / hứa ngừng nhắn mà khách thả like → im lặng, không "Cần sale"
        said_bye = bool(_BOT_GOODBYE.search(last_bot_text(msgs, page_id)[1]))
        if not ordered and not said_bye:
            # Khách hay thả sticker rồi gửi tiếp địa chỉ (Don uni วันวิสา): chờ thêm, tin mới đến sẽ huỷ lượt này
            # (_debounced bị huỷ) và lượt sau đọc cả cụm
            await asyncio.sleep(config.ICON_WAIT_SECONDS)
        cust_ts = [x for x in (_ts(m) for m in msgs if str((m.get("from") or {}).get("id")) != page_id) if x]
        if cust_ts:
            _handled_upto[conv_id] = max(cust_ts)
        if ordered or said_bye:
            db.execute(_conn, "INSERT INTO drafts (at, page_id, conv_id, mode, customer_text, reply, actions, "
                              "tool_calls, cost_usd, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (db.now_iso(), page_id, conv_id, mode, " ".join(icons), "[NO_REPLY]", "[]", "[]", 0,
                        "đã lên đơn, khách thả icon → im lặng" if ordered
                        else "bot vừa xin lỗi/ngừng nhắn, khách thả icon → im lặng"))
            return
        await icon_handoff(page_id, conv_id, mode, "Khách chỉ thả icon/like: " + " ".join(icons))
        return
    transcript, imgs, last_texts = build_transcript(msgs, page_id, _handled_upto.get(conv_id))
    if not last_texts and not imgs:
        return
    if not imgs and last_texts and all(_MISSED_CALL.search(t) for t in last_texts):
        # Review 4/12: tin hệ thống "Bạn đã bỏ lỡ cuộc gọi…" → bot không trả lời, sale gọi lại / nhắn khách
        cust_ts = [x for x in (_ts(m) for m in msgs if str((m.get("from") or {}).get("id")) != page_id) if x]
        if cust_ts:
            _handled_upto[conv_id] = max(cust_ts)
        await icon_handoff(page_id, conv_id, mode, "Khách gọi điện cho page (cuộc gọi nhỡ) → sale gọi lại hoặc nhắn khách")
        return
    if not imgs and link_spam(msgs, page_id):
        # Review 4/12: khách gửi liên tục link YouTube → bot đã trả lời 1 lần, các link sau im lặng
        cust_ts = [x for x in (_ts(m) for m in msgs if str((m.get("from") or {}).get("id")) != page_id) if x]
        if cust_ts:
            _handled_upto[conv_id] = max(cust_ts)
        db.execute(_conn, "INSERT INTO drafts (at, page_id, conv_id, mode, customer_text, reply, actions, tool_calls, "
                          "cost_usd, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (db.now_iso(), page_id, conv_id, mode, "\n".join(last_texts), "[NO_REPLY]", "[]", "[]", 0,
                    "khách gửi link liên tục → im lặng"))
        return
    bot_at, bot_text = last_bot_text(msgs, page_id)
    bot_secs = (datetime.now(timezone.utc) - bot_at).total_seconds() if bot_at else None
    if comment_created_chat(msgs, page_id) and _truthy(page_cfg(data, page_id).get("binh_luan")):
        return   # chat Facebook tự tạo từ bình luận: page chưa nhắn được → phần trả lời bình luận nhắn riêng
    cust_ts = [x for x in (_ts(m) for m in msgs if str((m.get("from") or {}).get("id")) != page_id) if x]
    if cust_ts:
        _handled_prev[conv_id] = _handled_upto.get(conv_id)
        _handled_upto[conv_id] = max(cust_ts)
    ctype = rules.customer_type(_first_customer_time(d, page_id))
    page = data.page(page_id) or {}
    main_codes = [c for c in re.split(r"[,\s;]+", str(page.get("ma_sp_ban") or "")) if c]
    # ma_sp_goi_y: mẫu khác chỉ giới thiệu khi khách hỏi "có mẫu khác không" (vd AP1068 ↔ AP1087)
    extra_codes = [c for c in re.split(r"[,\s;]+", str(page.get("ma_sp_goi_y") or "")) if c]
    catalog = Catalog(data, main_codes + extra_codes if main_codes else [], page_id)  # chỉ mã page này bán / gợi ý
    main_set = {re.sub(r"[\s-]", "", c).upper() for c in main_codes}
    main_products = [p for p in catalog.products if not main_set or p.short in main_set or p.ma_sp in main_set]
    extra_products = [p for p in catalog.products if p not in main_products]
    ad_ids, post_ids = _ids(d, list(tag_ids))
    catalog.use_post_photos(ad_ids, post_ids)   # bài viết có bộ ảnh riêng (tab BO_ANH)
    products = catalog.identify([clean_text(m.get("message")) for m in msgs], ad_ids, post_ids)
    from_link = catalog.identify([], ad_ids, post_ids)   # sản phẩm của bài viết / quảng cáo khách bấm vào
    default_gender = str(page.get("xung_ho_mac_dinh", "nu")).strip().lower() or "nu"
    # Mã lạ (vd "TEST01" do câu nhắn mẫu của quảng cáo): đến từ bài viết/quảng cáo đã khai báo → bot dùng sản phẩm
    # của bài đó và không nhắc mã; không rõ từ bài nào → chuyển sale (chủ shop duyệt 22/11)
    full_catalog = Catalog(data)
    unknown = unknown_codes(last_texts, full_catalog)
    # mã lạ ở bất kỳ tin nào (cả câu chào tự động của quảng cáo "สนใจรหัส TEST01") → không để bot nhắc lại
    chat_unknown = unknown_codes([clean_text(m.get("message")) for m in msgs], full_catalog)
    pre = None
    if unknown and not from_link:
        pre = (f"Khách gửi mã {', '.join(unknown)} không có trong Sheet, không đến từ bài viết/quảng cáo "
               "đã khai báo → sale xem khách hỏi mẫu nào", "mã lạ → chuyển sale")
    elif rules.is_rude(last_texts):
        # Review 26/11 (Don uni): khách chửi mà bot vẫn mời mua → không nhắn gì, sale xử lý (chủ shop duyệt)
        pre = ("Khách nói thô / chửi, bot không nhắn gì thêm → sale xem: " + " / ".join(last_texts)[:200],
               "khách chửi → chuyển sale, không trả lời")
    elif asks_order_status(last_texts) and has_earlier_order(msgs, page_id, conv_id):
        # Khách đã có đơn từ trước hỏi hàng tới chưa → sale tra đơn (bot không biết tình trạng giao) — review 23/11
        pre = ("Khách đã có đơn từ trước, hỏi tình trạng giao hàng: " + " / ".join(last_texts)[:200],
               "khách cũ hỏi đơn → chuyển sale")
    if not pre and received_complaint(last_texts, has_earlier_order(msgs, page_id, conv_id)):
        pre = ("Khách phàn nàn hàng đã nhận: " + " / ".join(last_texts)[:200], "khách chê hàng đã nhận → chuyển sale")
    if pre:
        act = {"type": "handoff", "reason": pre[0], "add": rules.tags_for("handoff", ctype)[0]}
        if asks_stop(last_texts) and not has_shop_order(msgs, page_id, conv_id):
            # Review 12/12 (Butterfly): khách chửi + đòi đừng nhắn nữa → gắn "không mua" để sale dừng gửi tin chăm sóc
            act["add"] = act["add"] + [KHONG_MUA]
            if mode == "live":
                db.execute(_conn, "INSERT OR REPLACE INTO khong_mua (conv_id, at) VALUES (?, ?)", (conv_id, db.now_iso()))
        db.execute(_conn, "INSERT INTO drafts (at, page_id, conv_id, mode, customer_text, reply, actions, tool_calls, "
                          "cost_usd, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (db.now_iso(), page_id, conv_id, mode, "\n".join(last_texts), "[NO_REPLY]", dumps([act]), "[]", 0,
                    pre[1]))
        if mode == "live":
            await _live_handoff(page_id, conv_id, pre[0])
        return

    since = (datetime.now(config.TZ) - timedelta(hours=24)).astimezone(timezone.utc).isoformat()
    with db._lock:
        prev = _conn.execute("SELECT at, total, items, pos_id, delivery FROM orders WHERE conv_id=? AND at>=? "
                             "AND mode='live' ORDER BY at", (conv_id, since)).fetchall()
    prev_orders = [json.loads(r[2]) for r in prev if r[2]]
    ctx = ToolContext(page_id=page_id, conv_id=conv_id, customer_type=ctype, catalog=catalog, pos=pos, mode=mode,
                      previous_orders=prev_orders, must_reply=needs_reply(last_texts), latest_texts=last_texts,
                      customer_texts=[clean_text(m.get("message")) for m in msgs
                                      if str((m.get("from") or {}).get("id")) != page_id],
                      granted_discounts=granted_discounts(conv_id), earlier_handoffs=earlier_handoffs(conv_id),
                      buy_later_noted=buy_later_noted(conv_id),
                      voucher=voucher_applies(msgs, page_id), facebook_name=_customer_names.get(conv_id) or "",
                      chat=[("page" if str((m.get("from") or {}).get("id")) == page_id else "khach",
                             clean_text(m.get("message"))) for m in msgs[-30:] if clean_text(m.get("message"))],
                      bot_order_ids=[r[3] for r in prev if r[3]],
                      staff_prices=staff_prices(msgs, page_id, conv_id), subdistrict_asked=subdistrict_asked(conv_id),
                      order_tag=rules.order_tag(_first_customer_time(d, page_id), _ad_click_times(d)))
    task = asyncio.current_task()
    ctx.on_order_start = lambda: _ordering.__setitem__(conv_id, task)
    ctx.save_order = lambda o: _save_order(conv_id, mode, o)   # ghi ngay khi POS nhận đơn, lượt lỗi sau đó vẫn nhớ đơn
    hw_asked = height_weight_asks(msgs, page_id)
    ctx.final_check = lambda text, calls: (reply_problem(ctx, text, calls, hw_asked)
                                           or collection_problem(ctx, collection, text)
                                           or photo_claim_problem(ctx, text))
    if not state["started"]:
        add, remove = rules.tags_for("start", ctype)
        ctx.actions.append({"type": "tags", "add": add, "remove": remove})

    current = products[0] if products else None
    if not current and main_products and len(catalog.collection(main_products[0])) + 1 == len(main_products):
        current = main_products[0]   # chưa rõ mã nào nhưng cả page chỉ bán một bộ sưu tập
    collection = await collection_context(ctx, current, introduce=not prev and not no_photo_turn(last_texts)
                                          and not price_objection(last_texts))
    context = {
        "page": page.get("ten_page"), "page_default_gender": default_gender,
        "short_first_quote_test": short_first_quote(page_id, ctx.chat) or None,
        "customer_type": ctype, "current_tags": sorted(tag_names),
        "customer_facebook_name": _customer_names.get(conv_id),
        "current_product": (products[0].short if products else None),
        "size_ask_chest_first": (bool(products) and chest_first(products[0])) or None,
        "product_from_ad_or_post_link": (from_link[0].short if from_link else None),
        "unknown_codes_in_customer_message_ignore": unknown or chat_unknown or None,
        "customer_stated_size_in_latest_message": stated_sizes(last_texts) or None,
        "customer_stated_sizes_earlier_24h": stated_sizes(earlier_customer_texts(msgs, page_id, last_texts)) or None,
        "customer_size_number_inches": size_inches(earlier_customer_texts(msgs, page_id, last_texts)
                                                   + list(last_texts or [])) or None,
        "size_already_recommended_24h": recommended_size_24h(conv_id),
        "customer_color_labels_in_latest_message": color_labels(last_texts, products[0] if products else None) or None,
        "customer_named_colors_in_latest_message": named_colors(last_texts, products[0] if products else None) or None,
        "orders_already_created_by_bot_last_24h": [bot_order_info(r) for r in prev],
        "customer_has_order_with_this_shop": has_shop_order(msgs, page_id, conv_id),
        "products_detected_in_this_conversation": [
            {"code": p.short, "name": p.ten_thai, "gender": p.gioi_tinh} for p in products[:3]],
        "page_products": sorted({p.short for p in main_products})[:10],
        "other_designs_only_if_asked": [{"code": p.short, "name": p.ten_thai} for p in extra_products][:5],
        "collection_sold_together": collection,
        "today_bangkok": datetime.now(config.TZ).strftime("%Y-%m-%d %H:%M"),
        "price_objection_in_latest_message": price_objection(last_texts),
        "offer_discount_now": must_offer_discount(ctx) or None,
        "staff_offer_30_baht_and_free_shipping_applies": ctx.voucher or None,
        "shop_asked_height_weight_in_a_row": hw_asked,
        "customer_wants_one_piece_of_each_design": wants_each_design(last_texts) or None,
        "photos_allowed_this_turn": streak < MAX_PAGE_STREAK_FOR_IMAGES and not no_photo_turn(last_texts),
        "reply_in_english": output_filter.customer_speaks_english(ctx.customer_texts, last_texts) or None,
        "seconds_since_your_last_message": int(bot_secs) if bot_secs is not None and bot_secs < 300 else None,
    }
    content = [{"type": "text", "text": f"<context>\n{dumps(context)}\n</context>\n\n<conversation>\n{transcript}\n"
                                         "</conversation>\n\nReply to the customer's latest message(s)."}]
    blocks = await image_blocks(imgs)
    if None in blocks:   # ảnh trong tin mới mà không xem được thì không đoán → sale xem
        reason = "Bot không mở được ảnh khách vừa gửi → sale xem ảnh và trả lời: " + " / ".join(last_texts)[:200]
        db.execute(_conn, "INSERT INTO drafts (at, page_id, conv_id, mode, customer_text, reply, actions, tool_calls, "
                          "cost_usd, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (db.now_iso(), page_id, conv_id, mode, "\n".join(last_texts), "[NO_REPLY]", "[]", "[]", 0,
                    "không mở được ảnh khách → chuyển sale"))
        if mode == "live":
            await _live_handoff(page_id, conv_id, reason)
        return
    content += blocks
    earlier = [] if prev else earlier_customer_images(msgs, page_id, imgs)   # đã lên đơn thì không cần ảnh cũ
    base_content = list(content)
    earlier_blocks = [b for b in await image_blocks(earlier) if b]
    if earlier_blocks:
        content.append({"type": "text", "text": "EARLIER photos from this customer (last 24h, not new messages; use "
                                                "them for the name, phone, address, colors already given):"})
        content += earlier_blocks
    if (imgs or earlier_blocks) and not prev:
        shop = await shop_color_photo(products[0] if products else main_products[0] if len(main_products) == 1 else None)
        content += shop
        base_content += shop

    system = prompt.build_system(data, default_gender)
    english = output_filter.customer_speaks_english(ctx.customer_texts, last_texts)
    try:
        try:
            result = await runner.run_agent(system, content, ctx, allow_english=english)
        except anthropic.BadRequestError:
            if not earlier_blocks or ctx.order_done or ctx.handed_off:
                raise
            log.warning("Ảnh cũ ở %s không đọc được → soạn lại không kèm ảnh cũ", conv_id)
            result = await runner.run_agent(system, base_content, ctx, allow_english=english)
    except anthropic.BadRequestError as e:   # AI từ chối cả lượt: không để khách bị bỏ sót
        if mode != "live":
            raise
        log.exception("AI từ chối lượt ở %s → chuyển sale", conv_id)
        await _live_handoff(page_id, conv_id, "Bot lỗi khi đọc tin khách, chưa trả lời"
                            + (" (ĐƠN ĐÃ TẠO trên POS, kiểm tra trước khi lên đơn lại)" if ctx.order_done else "")
                            + ": " + " / ".join(last_texts)[:200] + f" [{str(e)[:120]}]")
        return
    await ensure_hold(ctx)
    if result.error == "no_thai_reply":
        notes.append("AI chỉ viết ghi chú/tiếng Anh, không có câu tiếng Thái → không gửi")
    result.messages = [fix_particles(m, default_gender) for m in (result.messages or [])]
    if chat_unknown and any(re.search(re.escape(c), m, re.I) for c in chat_unknown for m in result.messages):
        result.messages = [x for x in (drop_unknown_codes(m, chat_unknown) for m in result.messages) if x]
        notes.append("bỏ mã lạ " + ", ".join(chat_unknown) + " khỏi câu trả lời")
    if chat_unknown and any(_NOT_OURS.search(m) for m in result.messages):
        result.messages = [x for x in (drop_not_ours(m) for m in result.messages) if x]
        notes.append("bỏ câu 'không phải hàng của shop' (có mã lạ)")
    if not any("several_postcodes" in str(c.get("output")) for c in result.tool_calls or []):
        result.messages = [drop_postcode_request(m) for m in result.messages]
    result.messages = await with_shipping(ctx, result, products[0] if products else None)
    if ctx.order_done:
        result.messages = with_delivery_line(ctx, result.messages, default_gender, english)
    duplicate = (not ctx.order_done and not ctx.handed_off and not result.no_reply
                 and repeats_last_reply(result.messages, bot_text, bot_secs, customer_now=last_texts,
                                        customer_before=customer_texts_before(msgs, page_id, bot_at)))
    if duplicate:
        notes.append("câu soạn gần trùng câu bot vừa gửi → không gửi lại")
        result.messages, result.no_reply = [], True
        ctx.actions = [a for a in ctx.actions if a["type"] != "send_images"]
    if no_photo_turn(last_texts) and any(a["type"] == "send_images" for a in ctx.actions):
        # Review 30/11 + 1/12 (anh duyệt mục 8): khách từ chối / chê đắt / chào → không gửi kèm ảnh sản phẩm
        ctx.actions = [a for a in ctx.actions if a["type"] != "send_images"]
        notes.append("khách từ chối/chê đắt → bỏ ảnh")
    if clear_decline(last_texts) and not price_decline(
            last_texts, ctx.customer_texts[:-len(last_texts)]) and not prev_orders and not ctx.order_done and (
            not ctx.handed_off or asks_stop(last_texts)):   # đòi đừng nhắn nữa: gắn thẻ cả khi chuyển sale (12/12)
        ctx.actions.append({"type": "tags", "add": [KHONG_MUA], "remove": []})
        notes.append("khách từ chối rõ → gắn thẻ không mua (sale dừng nhắn)")
        if mode == "live":
            db.execute(_conn, "INSERT OR REPLACE INTO khong_mua (conv_id, at) VALUES (?, ?)", (conv_id, db.now_iso()))
    total_cost = db.add_cost(_conn, day, result.cost_usd)
    if total_cost >= config.DAILY_COST_LIMIT_USD:
        await alert(f"⚠️ Salebot đã dùng {total_cost:.2f} USD hôm nay (giới hạn {config.DAILY_COST_LIMIT_USD}).")
    if result.error:
        notes.append(f"lỗi AI: {result.error}")
    db.execute(_conn, "UPDATE conv_day SET turns = turns + 1, started = 1, handed_off = MAX(handed_off, ?) "
                      "WHERE conv_id=? AND day=?", (1 if ctx.handed_off else 0, conv_id, day))
    if ctx.handed_off:
        db.execute(_conn, "UPDATE conv_day SET handed_at=? WHERE conv_id=? AND day=?", (db.now_iso(), conv_id, day))
    if ctx.order_done:
        o = next(a for a in ctx.actions if a["type"] == "create_order")
        if str(o.get("pos_tag") or "").startswith("loi"):
            log.warning("Đơn %s chưa gắn được thẻ %s: %s", (o.get("pos_result") or {}).get("id"), ctx.order_tag,
                        o["pos_tag"])
        if o.get("total_warning"):
            await sale_alert(page_id, conv_id, "💰 COD TRÊN POS LỆCH GIÁ ĐÃ BÁO", o["total_warning"])
        if mode == "live" and o.get("appointment"):
            await report_appointment(page_id, conv_id, o)
        if mode == "live" and o.get("old_undelivered"):
            oid = (o.get("pos_result") or {}).get("id") or ""
            await _safe_note(page_id, conv_id, f"Đơn {oid}: khách còn đơn chưa nhận {o['old_undelivered']}")
            await sale_alert(page_id, conv_id, "📦 KHÁCH CÒN ĐƠN CŨ CHƯA NHẬN – BOT ĐÃ LÊN ĐƠN MỚI (MÓN KHÁC)",
                             f"Đơn mới {oid} – COD {o.get('total_baht', 0):.0f}฿. Đơn cũ: {o['old_undelivered']}. "
                             "Sale kiểm tra: gộp giao chung hoặc xác nhận khách nhận cả 2 đơn.")
    if mode == "live" and not ctx.handed_off:
        for a in ctx.actions:
            if a["type"] == "buy_later":
                await report_buy_later(page_id, conv_id, a)

    if (not prev and streak < MAX_PAGE_STREAK_FOR_IMAGES and not no_photo_turn(last_texts)
            and await add_forgotten_photo(ctx, result, msgs, page_id)):
        notes.append("AI quên ảnh khi báo giá → hệ thống tự thêm ảnh")
    if (not result.no_reply and streak < MAX_PAGE_STREAK_FOR_IMAGES
            and await add_collection_photo(ctx, collection, result.messages)):
        notes.append("giới thiệu bộ sưu tập → gửi kèm ảnh tổng hợp")
    reply = "\n---\n".join(result.messages) if not result.no_reply else "[NO_REPLY]"
    silent_on_question = result.no_reply and not ctx.handed_off and (needs_reply(last_texts)
                                                                     or result.error == "no_thai_reply")
    if silent_on_question:   # cả khi bị chặn câu trùng: khách đang hỏi thì không im lặng (anh duyệt 1/12)
        notes.append("bot im lặng với tin cần trả lời → chuyển sale")
    db.execute(_conn, "INSERT INTO drafts (at, page_id, conv_id, mode, customer_text, reply, actions, tool_calls, "
                      "cost_usd, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
               (db.now_iso(), page_id, conv_id, mode, "\n".join(last_texts), reply, dumps(ctx.actions),
                dumps(result.tool_calls), result.cost_usd, "; ".join(notes)))

    if mode == "live" and not ctx.order_done and not ctx.handed_off and cust_ts:   # đã chuyển sale thì phải báo sale
        # Khách nhắn thêm trong lúc AI soạn (review 23/11: "สีดำ" rồi "ขาว.ดำ" sau 23 giây → bot trả lời mỗi
        # "สีดำ" rồi lại hỏi ngược) → bỏ câu đã soạn, soạn lại với cả cụm tin
        try:
            fresh = (await _load_messages(page_id, conv_id)).get("messages", [])
        except Exception:
            fresh = []
        if new_customer_message_since(fresh, page_id, max(cust_ts)):
            _restore_handled(conv_id)
            db.execute(_conn, "UPDATE drafts SET note = TRIM(note || '; khách nhắn thêm lúc bot soạn → bỏ, soạn lại', '; ') "
                              "WHERE id = (SELECT MAX(id) FROM drafts WHERE conv_id=?)", (conv_id,))
            old = _timers.get(conv_id)
            if not old or old.done() or old is asyncio.current_task():
                _timers[conv_id] = asyncio.get_running_loop().create_task(_debounced(page_id, conv_id))
            return
    _handled_prev.pop(conv_id, None)
    if mode == "shadow":
        await asyncio.to_thread(_shadow_log, page_id, conv_id, last_texts, imgs, reply, ctx, result, notes, ctype)
    else:
        await _live_execute(page_id, conv_id, result, ctx, streak)
        if silent_on_question:   # bot im lặng mà khách đang hỏi / muốn mua → không bỏ khách, chuyển sale
            await _live_handoff(page_id, conv_id, "Bot không trả lời được tin khách (cần sale xem): "
                                + " / ".join(last_texts)[:200])
        if test_conv:  # vẫn ghi vào SHADOW_LOG để chủ shop xem lại
            await asyncio.to_thread(_shadow_log, page_id, conv_id, last_texts, imgs, reply, ctx, result,
                                    notes + ["ĐÃ GỬI THẬT (hội thoại thử)"], ctype)


def _dm(iso: str | None) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%d/%m") if iso else "chưa rõ"
    except ValueError:
        return iso or "chưa rõ"


async def report_appointment(page_id: str, conv_id: str, o: dict) -> None:
    """Chủ shop 16/12: đơn khách hẹn (chờ lương / đi xa về) → báo nhóm Telegram + ghi chú khách trên Pancake."""
    ap = o["appointment"]
    oid = (o.get("pos_result") or {}).get("id") or ""
    note = appointment_note(ap)
    title = ("📅 ĐƠN HẸN GIAO – GIỮ ĐƠN, CHƯA GỬI NGAY" if ap.get("hold") else "📅 ĐƠN HẸN GIAO – GỬI NGAY LÀ KỊP")
    status = ("Đơn đang để trạng thái MỚI: sale xác nhận đơn vào ngày gửi." if o.get("pos_status") == "moi_hen_giao"
              else "")
    await _safe_note(page_id, conv_id, f"Đơn {oid}: {note}")
    await sale_alert(page_id, conv_id, title,
                     f"Đơn {oid} – COD {o.get('total_baht', 0):.0f}฿. {note}. {status}".strip())


async def report_buy_later(page_id: str, conv_id: str, a: dict) -> None:
    """Khách hẹn mua sau mà không cho thông tin đơn → ghi chú + thẻ "HẸN MUA" (nếu page có thẻ) + báo nhóm Telegram."""
    text = (f"HẸN MUA ngày {_dm(a.get('date'))} – lý do: {a.get('reason') or '?'}"
            + (f" – khách muốn: {a['wanted']}" if a.get("wanted") else ""))
    await _safe_note(page_id, conv_id, text)
    try:
        if await pages.resolve_tag(page_id, BUY_LATER_TAG) is not None:
            await pages.set_tag(page_id, conv_id, BUY_LATER_TAG, True)
    except Exception as e:
        log.warning("Không gắn được thẻ %s ở %s: %s", BUY_LATER_TAG, conv_id, e)
    await sale_alert(page_id, conv_id, "📅 KHÁCH HẸN MUA SAU – CHƯA CHO THÔNG TIN ĐƠN",
                     text + ". Facebook chỉ cho nhắn khách trong 24 giờ sau tin cuối của khách: sale chăm lại khi "
                            "khách nhắn tới, hoặc nhắn sớm nếu còn trong 24 giờ.")


BUY_LATER_TAG = "HẸN MUA"


def _summarize_actions(actions: list[dict]) -> tuple[str, str]:
    tags, other = [], []
    for a in actions:
        if a["type"] == "tags":
            tags += [f"+{t}" for t in a["add"]] + [f"-{t}" for t in a["remove"]]
        elif a["type"] == "handoff":
            tags += [f"+{t}" for t in a["add"]]
            other.append(f"CHUYỂN SALE: {a['reason']}")
        elif a["type"] == "create_order":
            tags += [f"+{t}" for t in a["add"]]
            p = a["payload"]
            other.append(f"TẠO ĐƠN {a['total_baht']:.0f}฿: {p['bill_full_name']} {p['bill_phone_number']} "
                         f"{len(p['items'])} dòng hàng"
                         + (f" | {appointment_note(a['appointment'])}" if a.get("appointment") else ""))
        elif a["type"] == "buy_later":
            other.append(f"HẸN MUA ngày {_dm(a.get('date'))}: {a.get('reason')}")
        elif a["type"] == "send_images":
            other.append(f"GỬI {len(a['images'])} ẢNH")
        elif a["type"] == "order_note":
            other.append(f"GHI CHÚ ĐƠN {a.get('order_id') or ''}: {a['text']}")
    return " ".join(tags), " | ".join(other)


def _shadow_log(page_id, conv_id, last_texts, imgs, reply, ctx, result, notes, ctype) -> None:
    tags, other = _summarize_actions(ctx.actions)
    tools_used = ", ".join(c["tool"] for c in result.tool_calls)
    extra = [x for x in [other, f"khách {'cũ' if ctype == 'cu' else 'mới'}", f"tool: {tools_used}" if tools_used else "",
                         f"chi phí ${result.cost_usd:.4f}", *notes] if x]
    customer = "\n".join(last_texts) + ("\n[ảnh] " + " ".join(imgs) if imgs else "")
    row = [datetime.now(config.TZ).strftime("%Y-%m-%d %H:%M:%S"), page_id, conv_id, customer, reply, tags,
           " | ".join(extra)]
    try:
        sheet_store.append_shadow(row)
    except Exception:
        log.exception("Ghi SHADOW_LOG lỗi (đã lưu trong DB)")


# ---------------- Chạy thật ----------------
async def _safe_note(page_id: str, conv_id: str, text: str) -> None:
    """Ghi chú vào khách trên Pancake (lỗi thì bỏ qua: Telegram vẫn có đủ nội dung)."""
    try:
        cust = (await pages.messages(page_id, conv_id)).get("customers") or []
        await pages.add_note(page_id, cust[0]["id"], text)
    except Exception as e:
        log.warning("Không ghi chú được ở %s: %s", conv_id, e)


async def _live_execute(page_id: str, conv_id: str, result, ctx: ToolContext, streak: int = 0) -> None:
    if any(a["type"] == "handoff" for a in ctx.actions):
        # Chuyển sale: KHÔNG nhắn khách (để tin khách vẫn là tin cuối, chưa trả lời → sale thấy ngay),
        # chỉ gắn thẻ và báo Telegram
        draft = "\n\n".join(result.messages)
        if draft and any(a.get("notify_customer") for a in ctx.actions if a["type"] == "handoff"):
            # Địa chỉ không khớp POS: khách đã gửi đủ → báo khách "đã nhận, admin đang lên đơn" (review 24/11)
            try:
                mid = await _send_with_retry(page_id, conv_id, draft)
                if mid:
                    db.execute(_conn, "INSERT OR IGNORE INTO bot_messages VALUES (?, ?, ?)",
                               (mid, conv_id, db.now_iso()))
            except Exception as e:
                log.warning("Không báo được khách ở %s: %s", conv_id, e)
        for a in ctx.actions:
            for t in a.get("add", []):
                await _safe_tag(page_id, conv_id, t, True)
            for t in a.get("remove", []):
                await _safe_tag(page_id, conv_id, t, False)
            if a["type"] == "handoff":
                if a.get("note"):
                    await _safe_note(page_id, conv_id, a["note"])
                await sale_alert(page_id, conv_id, a.get("title") or "📦 KHÁCH CÒN ĐƠN CHƯA NHẬN – SALE XÁC NHẬN"
                                 if a.get("note") else "🙋 CẦN SALE TRẢ LỜI", a["reason"], draft[:600])
        await _safe_unread(page_id, conv_id)
        return
    _bot_sending_until[conv_id] = datetime.now(config.TZ) + timedelta(seconds=180)
    # 1) CHỮ TRƯỚC (1 tin/lượt): câu trả lời chính phải tới khách trước; nếu Facebook chặn tin sau thì chỉ mất ảnh
    joined = without_photo_claims("\n\n".join(result.messages)) if result.messages else ""
    via_browser = False  # API đã bị chặn lượt này → ảnh cũng gửi thẳng qua trình duyệt
    for text in ([joined] if joined else []):
        send_from = datetime.now(timezone.utc) - timedelta(seconds=15)
        try:
            mid = await _send_with_retry(page_id, conv_id, text)
        except Exception as e:
            # API báo lỗi nhưng tin vẫn tới khách (26/11 ROVEX: khách nhận 2 lần) → không gửi lại
            if await _already_delivered(page_id, conv_id, text, send_from):
                log.info("API báo lỗi nhưng tin đã tới khách ở %s → không gửi lại qua trình duyệt", conv_id)
                browser_report.record(_conn, page_id, conv_id, "trung", True)
                continue
            # Facebook chặn (#2022…): gửi qua trình duyệt (nick phụ + Pancake v2) như sale gửi tay
            reason = _why(e)
            if browser_sender.enabled():
                try:
                    await browser_sender.send_text(page_id, conv_id, text, pages_client=pages)
                    via_browser = True
                    browser_report.record(_conn, page_id, conv_id, "text", True)
                    log.info("API bị chặn ở %s → đã gửi chữ qua trình duyệt", conv_id)
                    await alert(f"📨 API bị chặn, bot đã tự gửi qua trình duyệt (nick phụ). Hội thoại {conv_id}")
                    continue
                except Exception as be:
                    log.warning("Gửi qua trình duyệt cũng lỗi ở %s: %s", conv_id, be)
                    browser_report.record(_conn, page_id, conv_id, "text", False, str(be))
                    reason += f" Gửi qua trình duyệt cũng lỗi: {str(be)[:200]}"
            # Không gửi được cả 2 đường → chuyển sale kèm câu bot đã soạn
            await _live_handoff(page_id, conv_id, reason, thai=text[:600],
                                title="🚫 BOT KHÔNG GỬI ĐƯỢC TIN – SALE GỬI GIÚP")
            return
        if mid:
            db.execute(_conn, "INSERT OR IGNORE INTO bot_messages VALUES (?, ?, ?)", (mid, conv_id, db.now_iso()))
    # 2) ẢNH SAU — bỏ nếu page đã gửi dồn nhiều tin mà khách chưa trả lời (Meta chặn tin liên tiếp)
    sent_count = streak + (1 if result.messages else 0)
    # Gộp MỌI ảnh của lượt này (nhiều màu, bảng size…) vào 1 tin: ít tin liên tiếp hơn → ít bị Meta chặn
    images: list[str] = []
    for a in ctx.actions:
        if a["type"] == "send_images":
            images += [u for u in a["images"] if u not in images]
    images = images[:MAX_IMAGES_PER_MESSAGE]
    recent = recently_sent_images(conv_id)
    if any(u in recent for u in images):
        log.info("Bỏ ảnh đã gửi trong %d phút qua ở %s: %s", RESEND_WINDOW.seconds // 60, conv_id,
                 [u for u in images if u in recent])
        images = [u for u in images if u not in recent]
    if images and sent_count >= MAX_PAGE_STREAK_FOR_IMAGES + 1:
        log.info("Bỏ gửi ảnh ở %s: page đã gửi %d tin liên tiếp", conv_id, sent_count)
        images = []
    if images and result.messages:
        await asyncio.sleep(random.uniform(*IMAGE_DELAY))
    if images and via_browser:
        if await _images_via_browser(page_id, conv_id, images, "API đang bị Facebook chặn."):
            remember_sent_images(conv_id, images)
    for attempt in range(IMAGE_TRIES if images and not via_browser else 0):
        try:
            cids = [await pages.upload_image(page_id, u) for u in images]
            mid = await pages.send_images(page_id, conv_id, cids)
            if mid:
                db.execute(_conn, "INSERT OR IGNORE INTO bot_messages VALUES (?, ?, ?)",
                           (mid, conv_id, db.now_iso()))
            remember_sent_images(conv_id, images)
            break
        except Exception as e:
            log.warning("Gửi ảnh lỗi (lần %d): %s", attempt + 1, e)
            blocked = "2022" in str(e)  # Meta chặn: thử lại vô ích
            if not blocked and attempt + 1 < IMAGE_TRIES:
                await asyncio.sleep(IMAGE_RETRY_WAIT)
                continue
            if browser_sender.enabled():
                if await _images_via_browser(page_id, conv_id, images, _why(e)):
                    remember_sent_images(conv_id, images)
            else:
                await sale_alert(page_id, conv_id, "🖼️ BOT KHÔNG GỬI ĐƯỢC ẢNH – SALE GỬI GIÚP", _why(e),
                                 extra="Ảnh cần gửi:\n" + "\n".join(images))
            break
    for a in ctx.actions:
        for t in a.get("add", []):
            await _safe_tag(page_id, conv_id, t, True)
        for t in a.get("remove", []):
            await _safe_tag(page_id, conv_id, t, False)


def recently_sent_images(conv_id: str) -> set[str]:
    """Ảnh bot đã gửi cho hội thoại này trong RESEND_WINDOW (review 23/11: cùng 1 ảnh gửi 2–3 lần liền)."""
    now = datetime.now(timezone.utc)
    sent = {u: t for u, t in _sent_images.get(conv_id, {}).items() if now - t < RESEND_WINDOW}
    _sent_images[conv_id] = sent
    return set(sent)


def remember_sent_images(conv_id: str, images: list[str]) -> None:
    now = datetime.now(timezone.utc)
    _sent_images.setdefault(conv_id, {}).update({u: now for u in images})


async def _images_via_browser(page_id: str, conv_id: str, images: list[str], reason: str) -> bool:
    """Gửi ảnh qua trình duyệt; lỗi thì báo sale gửi giúp. Trả True nếu gửi được."""
    try:
        await browser_sender.send_images(pages, page_id, conv_id, images)
        log.info("Đã gửi %d ảnh qua trình duyệt ở %s", len(images), conv_id)
        browser_report.record(_conn, page_id, conv_id, "images", True)
        return True
    except Exception as be:
        log.warning("Gửi ảnh qua trình duyệt lỗi ở %s: %s", conv_id, be)
        browser_report.record(_conn, page_id, conv_id, "images", False, str(be))
        await sale_alert(page_id, conv_id, "🖼️ BOT KHÔNG GỬI ĐƯỢC ẢNH – SALE GỬI GIÚP",
                         f"{reason} Gửi qua trình duyệt cũng lỗi: {str(be)[:200]}",
                         extra="Ảnh cần gửi:\n" + "\n".join(images))
        return False


# Câu nói "đã gửi ảnh / xem ảnh" — ảnh có thể bị Facebook chặn nên bot không được hứa (khách mất lòng tin)
_ALWAYS_CLAIM = re.compile(r"ส่ง(?:รูป|ภาพ|ตาราง)\S*ให้|(?:ตาม|ดู)(?:จาก)?(?:รูป|ภาพ)|ดูจากตาราง"
                           r"|(?:รูป|ภาพ|ตาราง)\S*?(?:ด้านบน|ข้างบน|ที่ส่ง)|(?:รูป|ภาพ)บน")
# "ส่งรูปเต็มตัว สีขาว ให้แล้วนะคะ": cụm nói đã gửi ảnh có khoảng trắng ở giữa → bỏ cả cụm
# Chủ ngữ đứng trước ("แอดมินส่งรูป…", "ทางร้านได้ส่ง…") bỏ cùng, không để sót "แอดมิน" lơ lửng (review 22/11)
_SPAN_CLAIM = re.compile(r"(?:(?:แอดมิน|ทางร้าน|ร้าน)\s*(?:ได้)?\s*)?"
                         r"ส่ง(?:รูป|ภาพ|ตาราง)[^\n]{0,60}?(?:ให้|ไป)(?:ดู)?แล้ว\S*")
_SENT = re.compile(r"ส่ง(?:ให้|ไป)(?:ดู)?แล้ว")
_MEDIA = re.compile(r"รูป|ภาพ|ตาราง")
# Review 11/12 (anh duyệt mục 1): xin / nói về ảnh CỦA KHÁCH thì giữ ("รบกวนส่งรูปหรือรหัสสินค้ามาให้แอดมิน",
# "รูปที่ส่งมาเป็นสีฟ้าใช่ไหมครับ"); "ดูรูปรวมสีที่ส่งมาให้" là ảnh shop → vẫn bỏ
_CUSTOMER_MEDIA = re.compile(r"(?:ส่ง|ขอ)(?:รูป|ภาพ)\S*?(?:มา(?!ให้(?!แอดมิน|ทางร้าน))|ให้(?:แอดมิน|ทางร้าน))"
                             r"|(?<!ดู)(?<!ดูจาก)(?<!ดูใน)(?:รูป|ภาพ)\S*?(?:ลูกค้า|พี่|ที่)ส่งมา(?!ให้)"
                             r"|ไม่ตรงตาม(?:รูป|ภาพ)|อยากดู(?:รูป|ภาพ)")


_BOTH_PARTICLES = re.compile(r"(ค่ะ|คะ|ครับ)\s*/\s*(ค่ะ|คะ|ครับ)")


_HAS_DAYS = re.compile(r"\d+\s*[-–~]\s*\d+\s*(?:วัน|days?)", re.I)


def with_delivery_line(ctx, msgs: list[str], gender: str, english: bool = False) -> list[str]:
    """Chủ shop yêu cầu 5/12: tin chốt đơn luôn kèm 1 dòng dự kiến giao bao nhiêu ngày (số ngày theo kho lúc lên đơn).
    Câu AI đã có "x–y วัน" thì không thêm lần nữa."""
    o = next((a for a in ctx.actions if a["type"] == "create_order"), None)
    d = (o or {}).get("delivery") or {}
    ap = (o or {}).get("appointment")
    if msgs and ap:   # đơn hẹn giao (anh duyệt 16/12): báo ngày khách nhận, không báo số ngày giao
        day = _dm(ap["receive"])
        line = (f"🚚 We will deliver so it arrives around {day}; you pay on delivery." if english
                else fix_particles(f"🚚 ร้านจะจัดส่งให้ได้รับประมาณวันที่ {day} ชำระเงินตอนรับสินค้าค่ะ/ครับ", gender))
        return msgs[:-1] + [msgs[-1].rstrip() + "\n" + line]
    if not msgs or d.get("days_min") is None or any(_HAS_DAYS.search(m) for m in msgs):
        return msgs
    lo, hi = d["days_min"], d["days_max"]
    days = f"{lo}–{hi}" if lo != hi else f"{lo}"
    line = (f"🚚 Estimated delivery: about {days} days." if english
            else fix_particles(f"🚚 คาดว่าจะได้รับสินค้าภายใน {days} วันค่ะ/ครับ", gender))
    return msgs[:-1] + [msgs[-1].rstrip() + "\n" + line]


def fix_particles(text: str, gender: str) -> str:
    """'ค่ะ/ครับ' ghi nguyên văn → chỉ giữ từ đúng giọng của page."""
    def pick(m):
        a, b = m.group(1), m.group(2)
        if gender == "nam":
            return "ครับ"
        return a if a != "ครับ" else b
    return _BOTH_PARTICLES.sub(pick, text)


def strip_photo_claims(text: str) -> str:
    """Bỏ cụm (ngăn bởi khoảng trắng/xuống dòng) nói đã gửi ảnh/bảng size hoặc bảo khách xem ảnh."""
    lines = []
    for line in _SPAN_CLAIM.sub("", text).split("\n"):
        chunks = [c for c in line.split(" ")
                  if _CUSTOMER_MEDIA.search(c) or not (_ALWAYS_CLAIM.search(c) or (_SENT.search(c) and _MEDIA.search(line)))]
        kept = re.sub(r" {2,}", " ", " ".join(chunks)).strip()
        if kept or not line.strip():
            lines.append(kept)
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return out


def hollow_after_strip(text: str) -> bool:
    """Bỏ câu nhắc ảnh xong chỉ còn icon / vài chữ vô nghĩa ("🤘", "รูปสีทั้ง 2 👕") — review 11/12."""
    def letters(t):
        return len(re.findall(r"[^\W_]", t))
    left = letters(strip_photo_claims(text or ""))
    return left < 15 and letters(text or "") - left >= 8


def without_photo_claims(text: str) -> str:
    """Câu gửi khách: bỏ phần nhắc ảnh; nếu bỏ xong không còn gì ra nghĩa thì giữ nguyên câu."""
    return text if hollow_after_strip(text) else strip_photo_claims(text)


def photo_claim_problem(ctx, text: str) -> str | None:
    if ctx.handed_off or ctx.order_done or not hollow_after_strip(text):
        return None
    return ("STOP: your message is only about photos being sent, so nothing useful would reach the customer. Write it "
            "again WITHOUT mentioning any photo or chart: answer the customer's question itself (the price with "
            "shipping from the tools, the size, the colors…) and add the next step.")


DELIVERED_CHECK_WAIT = 4


async def _already_delivered(page_id: str, conv_id: str, text: str, since: datetime) -> bool:
    """Hỏi Pancake: sau `since` page đã có tin chứa đầu câu này chưa (API báo lỗi nhưng thật ra đã gửi)."""
    want = " ".join(clean_text(text).split())[:25]
    if not want:
        return False
    try:
        await asyncio.sleep(DELIVERED_CHECK_WAIT)
        msgs = (await pages.messages(page_id, conv_id)).get("messages") or []
        for m in msgs:
            if str((m.get("from") or {}).get("id")) != page_id:
                continue
            if rules.parse_ts(m.get("inserted_at", "")) >= since and want in " ".join(
                    clean_text(m.get("message")).split()):
                return True
    except Exception as e:
        log.warning("Không kiểm tra được tin đã tới khách chưa ở %s: %s", conv_id, e)
    return False


BROWSER_WATCH_EVERY = 30 * 60


def browser_problem(h: dict) -> str:
    """Kết quả /health của trình duyệt → mô tả lỗi, hoặc "" nếu bình thường."""
    if not h.get("ok"):
        return f"Trình duyệt không chạy: {h.get('error') or ''}".strip()
    if not h.get("facebook_login"):
        return "Nick phụ mất đăng nhập Facebook"
    if h.get("pancake_login") is False:
        return "Nick phụ mất đăng nhập Pancake"
    return ""


async def browser_watch() -> None:
    """Mỗi 30 phút kiểm tra nick phụ còn đăng nhập. Hỏng → báo Telegram 1 lần; khỏi → báo lại."""
    last = ""
    await asyncio.sleep(60)
    while True:
        if browser_sender.enabled():
            try:
                problem = browser_problem(await browser_sender.health())
            except Exception as e:
                problem = f"Không gọi được trình duyệt: {str(e)[:150]}"
            if problem and problem != last:
                await alert(f"⚠️ {problem} → bot không gửi dự phòng được (API bị chặn sẽ chuyển sale). "
                            f"Cần vào noVNC đăng nhập lại bằng {config.BROWSER_NICK_NAME}.")
            elif last and not problem:
                await alert("✅ Nick phụ đã đăng nhập lại, gửi dự phòng qua trình duyệt hoạt động trở lại.")
            last = problem
        await asyncio.sleep(BROWSER_WATCH_EVERY)


async def _send_with_retry(page_id: str, conv_id: str, text: str) -> str:
    """Facebook đôi khi chặn tạm (#2022): thử lại 1 lần sau 20 giây."""
    for attempt in range(TEXT_TRIES):
        try:
            return await pages.send_text(page_id, conv_id, text)
        except Exception as e:
            if "2022" not in str(e) or attempt == TEXT_TRIES - 1:
                raise
            log.warning("Facebook chặn tạm (#2022), thử lại lần %d", attempt + 1)
            await asyncio.sleep(RETRY_WAIT)
    return ""


async def _safe_unread(page_id, conv_id):
    """Chuyển sale: để hội thoại ở trạng thái CHƯA ĐỌC (sáng) trong Pancake."""
    try:
        await pages.mark_unread(page_id, conv_id)
    except Exception:
        log.exception("Đánh dấu chưa đọc lỗi ở %s", conv_id)


async def _safe_tag(page_id, conv_id, name, add):
    try:
        await pages.set_tag(page_id, conv_id, name, add)
    except Exception:
        log.exception("Gắn thẻ %s lỗi", name)


async def _live_handoff(page_id: str, conv_id: str, reason: str, thai: str = "",
                        title: str = "🙋 CẦN SALE TRẢ LỜI") -> None:
    await _safe_tag(page_id, conv_id, "Cần sale", True)
    await _safe_unread(page_id, conv_id)
    db.execute(_conn, "UPDATE conv_day SET handed_off = 1, handed_at = ? WHERE conv_id=? AND day=?",
               (db.now_iso(), conv_id, today()))
    await sale_alert(page_id, conv_id, title, reason, thai)
