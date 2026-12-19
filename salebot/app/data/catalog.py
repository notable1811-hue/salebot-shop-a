"""Sản phẩm từ tab SAN_PHAM + nhận diện sản phẩm trong hội thoại.

Mã POS có dạng 4S26 + JL + PL + 727: mùa/năm, mã kho/đội (2–3 chữ), kiểu dáng, số mẫu.
Khách và quảng cáo thường chỉ ghi phần ngắn "PL727".
"""
import re
from dataclasses import dataclass, field

from app.data.sheet_sync import SheetData

TYPES = "PL|AP|SM|VA|AK|QA|QS|AN|VE|BO"
TYPE_TO_LOAI = {"PL": "ao", "AP": "ao", "SM": "ao", "AN": "ao", "AK": "ao", "VE": "ao",
                "VA": "vay", "QA": "quan", "QS": "quan", "BO": "bo"}
_FULL = re.compile(rf"^\d[A-Z]\d\d([A-Z]{{2,3}}?)({TYPES})(\d+)$")
_SHORT_IN_TEXT = re.compile(rf"(?<![A-Z0-9])({TYPES})\s?-?\s?(\d{{2,5}})(?!\d)", re.IGNORECASE)
_FULL_IN_TEXT = re.compile(rf"\d[A-Z]\d\d[A-Z]{{2,3}}?({TYPES})(\d+)", re.IGNORECASE)


def short_code(ma_sp: str) -> str | None:
    """'4S26JLPL727' -> 'PL727'."""
    m = _FULL.match(ma_sp.strip().upper())
    return f"{m.group(2)}{m.group(3)}" if m else None


def _split(v) -> list[str]:
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def _color_names(v) -> dict[str, str]:
    """"GR=เขียว; PK=ชมพู" → {"GR": "เขียว", "PK": "ชมพู"} (mã màu POS của sản phẩm này mang tên khác thường lệ)."""
    out = {}
    for part in str(v or "").replace(";", ",").split(","):
        if "=" in part:
            k, name = part.split("=", 1)
            if k.strip() and name.strip():
                out[k.strip().upper()] = name.strip()
    return out


def _num(v, default=0.0) -> float:
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return default


@dataclass
class Product:
    ma_sp: str
    ten_thai: str = ""
    gioi_tinh: str = "nu"
    loai: str = "ao"
    chat_lieu_thai: str = ""
    diem_ban_thai: str = ""
    phi_ship: float = 50
    ad_ids: list[str] = field(default_factory=list)
    post_ids: list[str] = field(default_factory=list)
    mo_ta_anh: str = ""
    link_anh: list[str] = field(default_factory=list)
    link_bang_size: str = ""
    mau_ban_chay: list[str] = field(default_factory=list)
    mau_ban: list[str] = field(default_factory=list)   # trống = bán mọi màu có trong POS
    anh_mat_sau: str = ""
    mo_ta_mat_sau: str = ""
    ten_mau: dict[str, str] = field(default_factory=dict)   # tên màu riêng của mã này, vd {"GR": "เขียว"}
    anh_bao_gia: str = ""   # "tong_hop" = báo giá bằng 1 ảnh tổng hợp các màu thay vì từng ảnh màu
    anh_feedback: list[str] = field(default_factory=list)   # ảnh feedback/review của khách đã nhận hàng
    ma_ngan: str = ""   # mã khách/quảng cáo dùng khi mã POS sai mẫu (vd POS "4W26JL284" = "AK284")

    @property
    def short(self) -> str:
        return self.ma_ngan or short_code(self.ma_sp) or self.ma_sp

    @classmethod
    def from_row(cls, r: dict) -> "Product":
        ma = str(r.get("ma_sp", "")).strip().upper()
        ma_ngan = re.sub(r"[\s-]", "", str(r.get("ma_ngan", "") or "")).upper()
        loai = str(r.get("loai", "")).strip().lower()
        if not loai:
            m = _FULL.match(ma) or _FULL.match(f"0X00XX{ma_ngan}")
            loai = TYPE_TO_LOAI.get(m.group(2), "ao") if m else "ao"
        return cls(
            ma_sp=ma, ten_thai=str(r.get("ten_thai", "")), gioi_tinh=str(r.get("gioi_tinh", "nu")).strip().lower(),
            loai=loai, chat_lieu_thai=str(r.get("chat_lieu_thai", "")), diem_ban_thai=str(r.get("diem_ban_thai", "")),
            phi_ship=_num(r.get("phi_ship"), 50), ad_ids=_split(r.get("ad_ids")), post_ids=_split(r.get("post_ids")),
            mo_ta_anh=str(r.get("mo_ta_anh", "")), link_anh=_split(r.get("link_anh")),
            link_bang_size=str(r.get("link_bang_size", "")).strip(),
            mau_ban_chay=[x.upper() for x in _split(r.get("mau_ban_chay"))],
            mau_ban=[x.upper() for x in _split(r.get("mau_ban"))],
            anh_mat_sau=str(r.get("anh_mat_sau", "")).strip(), mo_ta_mat_sau=str(r.get("mo_ta_mat_sau", "")).strip(),
            anh_bao_gia=str(r.get("anh_bao_gia", "")).strip().lower(),
            ten_mau=_color_names(r.get("ten_mau")),
            anh_feedback=_split(r.get("anh_feedback")), ma_ngan=ma_ngan,
        )


class Catalog:
    def __init__(self, data: SheetData, allowed: list[str] | None = None, page_id: str = ""):
        """allowed: mã page này được bán (cột ma_sp_ban trong PAGES). Rỗng/None = cả danh mục.
        page_id: page đang tư vấn — dùng giá riêng của page (KHUYEN_MAI.page_id) và bộ ảnh riêng (BO_ANH.page_id)."""
        self.data = data
        self.page_id = str(page_id or "").strip()
        self.products = [Product.from_row(r) for r in data.rows("SAN_PHAM") if str(r.get("ma_sp", "")).strip()]
        ok = {re.sub(r"[\s-]", "", str(a)).upper() for a in (allowed or []) if str(a).strip()}
        if ok:
            self.products = [p for p in self.products if p.ma_sp in ok or p.short in ok]
        self._by_code = {}
        for p in self.products:
            self._by_code[p.ma_sp] = p
            self._by_code[p.short] = p
        # Bộ ảnh riêng theo bài viết (tab BO_ANH): bài/quảng cáo của bộ ảnh cũng dẫn tới mã đó
        self._post_sets: list[tuple[Product, set, dict]] = []
        # Dòng BO_ANH có page_id + "*" trong post_ids/ad_ids = bộ ảnh mặc định của page đó (mọi hội thoại),
        # dùng khi 1 mã bán ở nhiều page với ảnh / quy tắc / giá khác nhau
        self._page_sets: list[tuple[Product, dict]] = []
        for r in data.rows("BO_ANH"):
            p = self.get(r.get("ma_sp"))
            if not p or not self.for_page(r):
                continue
            ads, posts = _split(r.get("ad_ids")), _split(r.get("post_ids"))
            page_set = "*" in ads + posts and bool(str(r.get("page_id", "") or "").strip())
            if page_set:
                self._page_sets.append((p, r))
            ads, posts = [x for x in ads if x != "*"], [x for x in posts if x != "*"]
            p.ad_ids += [x for x in ads if x not in p.ad_ids]
            p.post_ids += [x for x in posts if x not in p.post_ids]
            # dòng bộ ảnh của page ("*"): bài ghi kèm chỉ để nhận mã, ảnh + quy tắc áp theo kiểu page
            # (thay toàn bộ) — không gộp quy tắc của dòng SAN_PHAM chung (có thể là của page khác)
            if (ads or posts) and not page_set:
                self._post_sets.append((p, set(ads) | set(posts), r))

    def for_page(self, row: dict) -> bool:
        """Dòng có cột page_id chỉ dùng cho đúng page đó; để trống = mọi page."""
        rp = str(row.get("page_id", "") or "").strip()
        return not rp or rp == self.page_id

    def use_post_photos(self, ad_ids=(), post_ids=()) -> list[str]:
        """Khách đến từ bài viết / quảng cáo có bộ ảnh riêng → sản phẩm dùng bộ ảnh đó thay bộ ảnh chung.
        Trả các mã đã đổi ảnh."""
        ids = {str(x) for x in ad_ids} | {str(x) for x in post_ids}
        done = []
        for p, set_ids, r in self._post_sets:
            if p.ma_sp in done or not ids & set_ids:
                continue
            done.append(p.ma_sp)
            photos = _split(r.get("link_anh"))
            if photos:
                p.link_anh = photos
                # giữ các ghi chú không phải mô tả ảnh (vd "กฎของร้าน: ...") của dòng SAN_PHAM
                rules = [seg for seg in p.mo_ta_anh.split("|")
                         if seg.strip() and not re.match(r"\s*(ภาพ\d+|ทุกรูป)", seg)]
                p.mo_ta_anh = " | ".join([str(r.get("mo_ta_anh", "")).strip(), *[x.strip() for x in rules]]).strip(" |")
            for col in ("link_bang_size", "anh_mat_sau", "mo_ta_mat_sau"):
                if str(r.get(col, "")).strip():
                    setattr(p, col, str(r.get(col)).strip())
            if _split(r.get("anh_feedback")):
                p.anh_feedback = _split(r.get("anh_feedback"))
            if str(r.get("anh_bao_gia", "")).strip():
                p.anh_bao_gia = str(r.get("anh_bao_gia")).strip().lower()
            elif photos:
                p.anh_bao_gia = ""
        for p, r in self._page_sets:
            if p.ma_sp in done:
                continue
            done.append(p.ma_sp)
            # bộ ảnh của page thay TOÀN BỘ phần ảnh + quy tắc của dòng SAN_PHAM (ô trống = page này không có)
            p.link_anh = _split(r.get("link_anh")) or p.link_anh
            p.mo_ta_anh = str(r.get("mo_ta_anh", "")).strip() or p.mo_ta_anh
            for col in ("link_bang_size", "anh_mat_sau", "mo_ta_mat_sau"):
                setattr(p, col, str(r.get(col, "") or "").strip())
            p.anh_feedback = _split(r.get("anh_feedback"))
            p.anh_bao_gia = str(r.get("anh_bao_gia", "") or "").strip().lower()
        return done

    def get(self, code: str) -> Product | None:
        code = re.sub(r"[\s-]", "", str(code or "")).upper()
        return self._by_code.get(code) or self._by_code.get(short_code(code) or "")

    def collection(self, p: Product | None) -> list[Product]:
        """Các mã KHÁC cùng bộ sưu tập với p trên page này. PAGES.bo_suu_tap: "AP809, AN115, AP813"; nhiều bộ cách
        nhau dấu ";". Bán kèm: khách hỏi 1 mã thì bot giới thiệu luôn các mã còn lại (chủ shop 11/12)."""
        page = self.data.page(self.page_id) if p and self.page_id else None
        for group in str((page or {}).get("bo_suu_tap") or "").split(";"):
            items = [x for x in (self.get(c) for c in _split(group)) if x]
            if p in items:
                return [self.get(m) for m in dict.fromkeys(x.ma_sp for x in items if x is not p)]
        return []

    def size_rows(self, p: Product) -> list[dict]:
        """Dòng BANG_SIZE của mã. Có dòng ghi page_id của page này → chỉ dùng bảng riêng đó."""
        rows = [r for r in self.data.rows("BANG_SIZE")
                if str(r.get("ma_sp_hoac_nhom", "")).strip().upper() in (p.ma_sp, p.short) and self.for_page(r)]
        own = [r for r in rows if str(r.get("page_id", "") or "").strip()]
        return own if self.page_id and own else rows

    def promo_rows(self, p: Product) -> list[dict]:
        """Dòng KHUYEN_MAI của mã (+ dòng "*"). Page có giá riêng cho số lượng nào (dòng ghi page_id)
        → bỏ dòng giá chung cùng số lượng đó."""
        rows = [r for r in self.data.rows("KHUYEN_MAI")
                if str(r.get("ma_sp", "")).strip().upper() in (p.ma_sp, p.short, "*") and self.for_page(r)]

        def mine(r):
            return str(r.get("ma_sp", "")).strip() != "*"

        def has_page(r):
            return bool(str(r.get("page_id", "") or "").strip())

        page_qty = {_num(r.get("so_luong")) for r in rows if mine(r) and has_page(r)}
        if self.page_id and page_qty:
            rows = [r for r in rows if not mine(r) or has_page(r) or _num(r.get("so_luong")) not in page_qty]
        return rows

    def identify(self, texts: list[str], ad_ids: list[str] = (), post_ids: list[str] = ()) -> list[Product]:
        """Ưu tiên: mã quảng cáo / bài viết → mã sản phẩm xuất hiện trong tin (câu chào quảng cáo
        thường có sẵn mã). Trả về danh sách không trùng, mới nhất trước."""
        found: list[Product] = []

        def add(p):
            if p and p not in found:
                found.append(p)

        ids = {str(x) for x in ad_ids} | {str(x) for x in post_ids}
        for p in self.products:
            if ids & (set(p.ad_ids) | set(p.post_ids)):
                add(p)
        for t in reversed(texts):
            for pattern in (_FULL_IN_TEXT, _SHORT_IN_TEXT):
                for m in pattern.finditer(t or ""):
                    add(self.get(f"{m.group(1)}{m.group(2)}"))
        return found
