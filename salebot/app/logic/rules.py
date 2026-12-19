"""Thời gian giao, khách mới/cũ, thẻ, điều kiện dừng — logic bằng code (kế hoạch mục 5)."""
import re
from datetime import datetime, timezone

from app import config

# ---- Thời gian giao (kế hoạch mục 2) ----
DELIVERY = {"th": (5, 8), "vn": (7, 10), "none": (10, 15)}


def delivery(stock_th: int, stock_vn: int) -> dict:
    where = "th" if stock_th > 0 else "vn" if stock_vn > 0 else "none"
    lo, hi = DELIVERY[where]
    return {"stock_location": where, "days_min": lo, "days_max": hi}


# ---- Khách mới / cũ: theo ngày lịch Bangkok của tin đầu tiên ----
def parse_ts(s: str) -> datetime:
    """Pancake trả giờ UTC không kèm múi giờ."""
    dt = datetime.fromisoformat(str(s).replace("Z", "")[:26])
    return dt.replace(tzinfo=timezone.utc)


def customer_type(first_customer_msg_at: str | None, now: datetime | None = None) -> str:
    if not first_customer_msg_at:
        return "moi"
    now = now or datetime.now(config.TZ)
    first_day = parse_ts(first_customer_msg_at).astimezone(config.TZ).date()
    return "cu" if first_day < now.astimezone(config.TZ).date() else "moi"


# ---- Thẻ trên đơn POS (chủ shop 10/12) ----
ORDER_TAG_NEW, ORDER_TAG_OLD = "Đơn Mới", "đơn cũ"


def order_tag(first_customer_msg_at: str | None, ad_clicks: list[str] = (), now: datetime | None = None) -> str:
    """"Đơn Mới": khách nhắn lần đầu hôm nay, hoặc khách từ hôm trước bấm quảng cáo hôm nay (kể cả đã được chăm sóc
    lại). Còn lại (được chăm sóc lại, tự quay lại) → "đơn cũ". Chỉ để đếm đơn, không đổi mức giảm giá."""
    now = now or datetime.now(config.TZ)
    if any(customer_type(t, now) == "moi" for t in ad_clicks if t):
        return ORDER_TAG_NEW
    return ORDER_TAG_NEW if customer_type(first_customer_msg_at, now) == "moi" else ORDER_TAG_OLD


# ---- Thẻ ----
STOP_TAGS = {"Cần sale", "sale 1", "sale 2", "sale 3", "sale 1 chốt", "sale 2 chốt", "sale 3 chốt",
             "MÃ TEST", "không mua"}
BOT_TAGS = {"Salebot phm", "Salebot tvm", "Salebot chốt", "Salebot phc", "Salebot tvc", "Salebot cs",
            "POS", "đắt", "Cần sale"}


_STOP_LOWER = {t.lower() for t in STOP_TAGS} | {"chặn"}
_SALE_TAG = re.compile(r"^sale\s*\d+(\s|$)", re.IGNORECASE)


def stop_reason(tag_names: set[str]) -> str | None:
    """Thẻ dừng, không phân biệt hoa/thường. Mọi thẻ dạng "SALE n …" (sale đang chăm) cũng dừng."""
    for t in sorted(tag_names):
        name = t.strip()
        if name.lower() in _STOP_LOWER or _SALE_TAG.match(name):
            return f"tag:{name}"
    return None


def tags_for(event: str, ctype: str) -> tuple[list[str], list[str]]:
    """(thêm, gỡ) theo sự kiện. event: start | info | order | objection | handoff."""
    new = ctype == "moi"
    table = {
        "start": (["Salebot phm"], []) if new else (["Salebot phc"], ["Salebot phm", "Salebot tvm"]),
        "info": (["Salebot tvm"], []) if new else (["Salebot tvc"], ["Salebot phm", "Salebot tvm"]),
        "order": (["Salebot chốt", "POS"], []) if new else (["Salebot cs", "POS"], []),
        "objection": (["đắt"], []),
        "handoff": (["Cần sale"], []),
    }
    add, remove = table[event]
    assert set(add) <= BOT_TAGS and set(remove) <= BOT_TAGS
    return add, remove


# Khách chửi / nói thô (review 26/11 Don uni: khách gửi "ค**" rồi "ทักมาหาแม่มึงทำไมวะ" mà bot vẫn mời mua).
# Chủ shop duyệt: không mời mua, không nhắn gì thêm, chuyển sale. "กู", "แม่ง" không tính (nhiều khách mua hàng
# vẫn nói vậy, vd "แม่งสวย").
_RUDE = re.compile(r"มึง|ควย|เหี้ย|สัส|ไอ้สัตว์|อีสัตว์|เย็ด|ระยำ|จัญไร|ชาติหมา|ส้นตีน|ไอ้เวร|อีเวร|ไอ้ควาย"
                   r"|อีควาย|หน้าหี|แตด|พ่องตาย|ห่าราก|โคตรพ่อ|โคตรแม่|[ก-ฮ]\*{2,}"
                   r"|fuck|f\*ck|shit|bitch|asshole", re.I)


def is_rude(texts: list[str]) -> bool:
    return any(_RUDE.search(re.sub(r"\s+", "", t or "")) for t in texts or [])
