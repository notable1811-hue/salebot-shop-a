"""Lọc câu AI soạn trước khi gửi khách (review 23/11, chủ shop duyệt mục 1 và 4).

- Dòng ghi chú nội bộ bằng tiếng Anh ("Here is the reply…", "I made an error…") → bỏ.
- Cụm nhắc kho / hàng từ Việt Nam ("พร้อมส่งจากโกดังเวียดนาม") → bỏ.
Nếu sau khi lọc không còn chữ Thái, runner cho AI viết lại 1 lần; vẫn hỏng → không gửi, chuyển sale.
"""
import re

_THAI = re.compile(r"[฀-๿]")
_WORD = re.compile(r"[A-Za-z]*[a-z][A-Za-z]*")   # từ tiếng Anh có chữ thường (mã SP, size XL… không tính)
_VIETNAM = re.compile(r"เวียดนาม|vietnam|việt\s*nam", re.IGNORECASE)


def has_thai(text: str) -> bool:
    return bool(_THAI.search(text or ""))


_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)


# Chữ trên nút bấm sẵn của Facebook/Messenger, không phải khách gõ tiếng Anh (review 8/12 S Zone: "Get offers")
_FB_BUTTONS = re.compile(r"^\s*(?:get offers?|get started|learn more|send message|shop now|see more|view more|"
                         r"order now|book now|contact us|sign up|call me in messenger)\s*[.!]?\s*$", re.I)


def is_english(text: str) -> bool:
    """Tin của khách toàn tiếng Anh (không có chữ Thái) → bot được trả lời tiếng Anh.
    Đường link không tính (review 4/12: khách chỉ gửi link YouTube → bot trả lời tiếng Anh)."""
    text = _URL.sub(" ", text or "")
    text = "\n".join(line for line in text.split("\n") if not _FB_BUTTONS.match(line))
    return not has_thai(text) and len(_WORD.findall(text)) >= 2


def customer_speaks_english(history: list[str], latest: list[str]) -> bool:
    """Khách nói tiếng Anh cả cuộc chat (review 26/11 M-Wear: khách chào "Good morning", sau gõ "Paint" 1 chữ thì bot
    đổi sang tiếng Thái). Tin mới có chữ Thái → tiếng Thái. Khách từng nhắn tiếng Thái gần đây → chỉ tiếng Anh khi
    tin mới rõ là câu tiếng Anh."""
    latest = [t for t in latest or [] if (t or "").strip()]
    if any(has_thai(t) for t in latest):
        return False
    recent = [t for t in (history or [])[-10:] if (t or "").strip()]
    if any(has_thai(t) for t in recent):
        # Review 14/12 (Pine "156cms79kgs", One kulumzia, tên Facebook tiếng Anh): khách vừa nhắn tiếng Thái mà tin mới chỉ là
        # tên / số đo chữ La-tinh → vẫn tiếng Thái; chỉ đổi khi tin mới là câu tiếng Anh thật
        joined = " ".join(latest)
        return is_english(joined) and bool(english_sentence(joined))
    if is_english(" ".join(latest)):
        return True
    return any(is_english(t) for t in recent)   # tin mới chỉ 1 chữ / số điện thoại / ảnh → giữ tiếng Anh


def _meta_line(line: str) -> bool:
    words = [w for w in _WORD.findall(line) if len(w) >= 2]
    return not has_thai(line) and len(words) >= 2


_RUN = re.compile(r"[A-Za-z][A-Za-z'’]*(?:[\s,;:.!?…\-–—()]+[A-Za-z][A-Za-z'’]*){3,}")
_FUNCTION = {"the", "you", "your", "is", "are", "was", "we", "i", "for", "and", "to", "from", "with", "this", "it", "in",
             "of", "on", "so", "that", "have", "has", "will", "can", "customer", "let", "now", "they", "not", "what", "how"}


_FUNCTION_EXTRA = {"from", "an", "be", "available", "fits", "please", "here", "our", "size", "price", "per", "piece",
                   "total", "shipping", "would", "like", "thank", "thanks", "sorry", "which", "do", "does", "if"}


def english_sentence(text: str) -> bool:
    """Có cả câu tiếng Anh (≥ 4 từ liền, ≥ 2 từ chức năng), kể cả lẫn chữ Thái (review 24/11: "From your height and
    weight, size L fits well for you"). Địa chỉ / tên riêng tiếng Anh không tính."""
    if any(len({w.lower() for w in re.findall(r"[A-Za-z]+", m.group())} & _FUNCTION) >= 2
           for m in _RUN.finditer(text or "")):
        return True
    # Review 8/12: câu tiếng Anh xen mã SP / số rồi thêm "ค่ะ/ครับ" ("Sizes available for SM1858: M, L…, ค่ะ",
    # "From a 34-inch waist, size XL fits well for QA446 ครับ") → mỗi dòng: ≥ 4 từ tiếng Anh thường và có từ chức năng
    for line in (text or "").split("\n"):
        words = [w.lower() for w in _WORD.findall(_URL.sub(" ", line)) if len(w) >= 2]
        if len(words) >= 4 and set(words) & (_FUNCTION | _FUNCTION_EXTRA):
            return True
    return False


def clean(text: str, allow_english: bool = False) -> str:
    lines = []
    for line in (text or "").split("\n"):
        if line.strip() != "---" and not allow_english and _meta_line(line):
            continue
        if _VIETNAM.search(line):
            line = re.sub(r" {2,}", " ", " ".join(c for c in line.split(" ") if not _VIETNAM.search(c))).strip()
            if not line:
                continue
        lines.append(line)
    out = "\n".join(lines)
    out = re.sub(r"^(?:\s*---\s*\n)+|(?:\n\s*---\s*)+$", "", out.strip())
    return re.sub(r"\n{3,}", "\n\n", out).strip()
