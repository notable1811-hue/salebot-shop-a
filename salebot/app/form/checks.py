"""Kiểm tra một lần khai báo sản phẩm của nhân viên trước khi chờ duyệt (logic thuần, không gọi mạng).

Lỗi (errors) = không cho gửi. Cảnh báo (warnings) = cho gửi nếu nhân viên xác nhận, chủ shop thấy khi duyệt.
"""
import re

from app.agent.tools import COLOR_ALIASES
from app.data.catalog import TYPE_TO_LOAI, Catalog, short_code, _FULL

SIZE_COLS = ["size", "chieu_cao_min", "chieu_cao_max", "can_nang_min", "can_nang_max", "vong_nguc", "vong_eo",
             "vong_hong", "dai_ao", "rong_vai", "dai_tay", "dai_quan", "rong_ong_quan", "dai_vay"]
SIZE_ORDER = ["XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL", "5XL", "6XL", "7XL"]
MIN_POS_NOTE = 40   # mô tả POS ngắn hơn chừng này ký tự coi như chưa có

_PFBID = re.compile(r"pfbid", re.IGNORECASE)
_POST_PATTERNS = [
    re.compile(r"facebook\.com/(?:reel|videos|posts)/(\d{8,})"),
    re.compile(r"facebook\.com/[^/\s?]+/(?:posts|videos|reels?)/(\d{8,})"),
    re.compile(r"[?&](?:story_fbid|fbid|v)=(\d{8,})"),
    re.compile(r"/permalink/(\d{8,})"),
]


def parse_post_ids(text: str) -> tuple[list[str], list[str]]:
    """Mỗi dòng 1 link bài viết / reel hoặc 1 ID. Trả (các ID, các dòng không đọc được)."""
    ids, bad = [], []
    for line in re.split(r"[\n,; ]+", str(text or "")):
        line = line.strip()
        if not line:
            continue
        found = None
        if re.fullmatch(r"\d{8,}(?:_\d{8,})?", line):
            found = line.split("_")[-1]
        elif not _PFBID.search(line):
            for pat in _POST_PATTERNS:
                m = pat.search(line)
                if m:
                    found = m.group(1)
                    break
        if found:
            if found not in ids:
                ids.append(found)
        else:
            bad.append(line)
    return ids, bad


def thai_color(code: str, names: dict | None = None) -> str:
    code = code.upper()
    name = (names or {}).get(code) or (COLOR_ALIASES.get(code) or [""])[0]
    return name.removeprefix("สี") if name else ""


def build_mo_ta_anh(combined: bool, colors: list[str], names: dict | None = None) -> str:
    """Mô tả ảnh theo đúng thứ tự link_anh: ảnh tổng hợp (nếu có) rồi từng ảnh màu — bot đọc mã màu trong ngoặc."""
    segs, i = [], 1
    uniq = list(dict.fromkeys(c.upper() for c in colors))
    if combined:
        segs.append(f"ภาพ{i}: รวม {len(uniq)} สี (" + " / ".join(f"{c} สี{thai_color(c, names)}" for c in uniq) + ")")
        i += 1
    for c in colors:
        segs.append(f"ภาพ{i}: สี{thai_color(c, names)} ({c.upper()})")
        i += 1
    return " | ".join(segs)


def num_ok(v) -> bool:
    """Ô bảng size: trống, 1 số ("20,1") hoặc 1 khoảng ("34–36")."""
    t = str(v or "").strip().replace(",", ".").replace("–", "-")
    if not t:
        return True
    return bool(re.fullmatch(r"\d+(\.\d+)?(\s*-\s*\d+(\.\d+)?)?", t))


def clean_size_rows(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows or []:
        row = {c: str(r.get(c, "") or "").strip() for c in SIZE_COLS}
        row["size"] = row["size"].upper().replace(" ", "")
        if not any(row[c] for c in SIZE_COLS):
            continue
        for c in SIZE_COLS[1:]:   # Sheet dùng dấu phẩy thập phân, khoảng dùng "–"
            row[c] = re.sub(r"\s*-\s*", "–", row[c].replace(".", ","))
        out.append(row)
    return out


def loai_of(ma_sp: str) -> str:
    m = _FULL.match(ma_sp)
    return TYPE_TO_LOAI.get(m.group(2), "ao") if m else "ao"


PHOTO_COLS = ("link_bang_size", "anh_mat_sau", "mo_ta_mat_sau", "anh_feedback")


def page_photos(cat: Catalog, p) -> dict:
    """Ảnh bảng size / mặt sau / feedback page này đã khai cho mã ở các dòng BO_ANH trước (bài viết khác).
    Dòng "*" (bộ ảnh mặc định của page) được ưu tiên, rồi tới dòng khai gần nhất. Bộ ảnh của bài mới để trống
    ô nào thì chép ô đó từ đây (apply.py) — bot không tự lấy ảnh của bài khác."""
    out = dict.fromkeys(PHOTO_COLS, "")
    if not p or not cat.page_id:
        return out
    rows = [r for r in cat.data.rows("BO_ANH")
            if cat.get(r.get("ma_sp")) is p and str(r.get("page_id") or "").strip() == cat.page_id]
    star = [r for r in rows if _is_star(r)]
    for r in star + [r for r in reversed(rows) if r not in star]:
        new_back = not out["anh_mat_sau"]   # mô tả mặt sau đi cùng ảnh mặt sau của đúng dòng đó
        for col in PHOTO_COLS:
            if not out[col] and (col != "mo_ta_mat_sau" or new_back):
                out[col] = str(r.get(col) or "").strip()
    return out


def _is_star(r: dict) -> bool:
    return "*" in re.split(r"[,;\s]+", f"{r.get('post_ids') or ''},{r.get('ad_ids') or ''}")


def have_info(cat: Catalog, p) -> dict:
    """Phần nào của mã bot đã có sẵn để dùng trên page này → nhân viên không cần khai lại."""
    if not p:
        return {}
    own = page_photos(cat, p)
    # page có bộ ảnh mặc định riêng thì ô trống nghĩa là page không có, không tính ảnh chung của mã
    star = any(_is_star(r) and cat.get(r.get("ma_sp")) is p and str(r.get("page_id") or "").strip() == cat.page_id
               for r in cat.data.rows("BO_ANH"))

    def has(col, common):
        return bool(own[col] or (common and not star))
    return {"size": bool(cat.size_rows(p)), "size_send": has("link_bang_size", p.link_bang_size),
            "back": has("anh_mat_sau", p.anh_mat_sau), "feedback": has("anh_feedback", p.anh_feedback),
            "best": bool(p.mau_ban_chay)}


def validate(sub: dict, pos: dict | None, catalog_all: Catalog, page: dict | None) -> tuple[list[str], list[str]]:
    """sub: dữ liệu nhân viên gửi (đã gom). pos: sản phẩm POS khớp mã (find_products). catalog_all: cả danh mục Sheet.
    page: dòng PAGES của page được chọn."""
    errors, warns = [], []
    if not page:
        errors.append("Page chưa có trong Sheet (tab PAGES) — báo chủ shop thêm page trước.")
    if not pos:
        errors.append("Không tìm thấy mã này trên POS (shop chính). Kiểm tra lại mã.")
        return errors, warns
    ma = pos["ma_sp"]
    existing = catalog_all.get(ma)
    is_new = existing is None
    if is_new and len(re.sub(r"\s+", " ", pos.get("note") or "")) < MIN_POS_NOTE:
        errors.append("Mã mới nhưng trên POS chưa có MÔ TẢ SẢN PHẨM. Bổ sung mô tả trên POS trước rồi gửi lại.")

    try:
        price = float(str(sub.get("price", "")).replace(",", "."))
    except ValueError:
        price = 0
    if not 50 <= price <= 20000:
        errors.append("Giá bán (baht) chưa đúng.")
    elif pos.get("price") and abs(price - pos["price"]) >= 1:
        warns.append(f"Giá khai {price:g} baht khác giá POS {pos['price']:g} baht — bot sẽ báo và lên đơn theo "
                     f"giá {price:g} cho page này.")

    imgs = sub.get("images") or {}
    post_ids, bad = parse_post_ids(sub.get("posts", ""))
    ad_ids = [x for x in re.split(r"[\s,;]+", str(sub.get("ads", "") or "")) if x]
    for line in bad:
        errors.append(f"Không đọc được link bài viết: {line[:80]} — dán link có số (…/posts/123…, /reel/123…) "
                      "hoặc ID bài viết.")
    for a in ad_ids:
        if not re.fullmatch(r"\d{8,}", a):
            errors.append(f"ID quảng cáo phải là dãy số: {a[:40]}")
    if not post_ids and not ad_ids:
        errors.append("Cần ít nhất 1 link bài viết hoặc ID quảng cáo để bot biết khách đến từ bài nào.")
    for p in catalog_all.products:   # bài viết đã gắn với mã khác
        if p.ma_sp != ma and set(post_ids + ad_ids) & set(p.post_ids + p.ad_ids):
            errors.append(f"Bài viết / quảng cáo này đang gắn với mã {p.short} — kiểm tra lại link.")

    colors = [c for c in (imgs.get("colors") or []) if str(c.get("url", "")).strip()]
    if not colors:
        errors.append("Cần ít nhất 1 ảnh màu.")
    pos_colors = [c.upper() for c in pos.get("colors") or []]
    for i, c in enumerate(colors, 1):
        col = str(c.get("color", "")).upper()
        if not col:
            errors.append(f"Ảnh màu {i}: chưa chọn màu.")
        elif col not in pos_colors:
            errors.append(f"Ảnh màu {i}: màu {col} không có trên POS của mã này.")
    with_photo = {str(c.get("color", "")).upper() for c in colors}
    missing = [c for c in pos_colors if c not in with_photo]
    if missing and colors:
        warns.append(f"Màu {', '.join(missing)} có trên POS nhưng chưa có ảnh → bot không bán màu này"
                     + (" ở bài viết này." if not is_new else "."))

    if is_new:
        for key, label in (("size_info", "Ảnh bảng size lấy thông tin"), ("size_send", "Ảnh bảng size gửi khách")):
            if not str(imgs.get(key, "")).strip():
                errors.append(f"{label}: bắt buộc với mã mới.")
    have = have_info(catalog_all, existing)
    if not is_new and not have["size_send"] and not str(imgs.get("size_send", "")).strip():
        warns.append("Chưa có ảnh bảng size gửi khách.")
    if not have.get("back") and not str(imgs.get("back", "")).strip():
        warns.append("Chưa có ảnh mặt sau — khách hỏi mặt sau thì bot chuyển sale.")
    if not str(imgs.get("combined", "")).strip() and len(with_photo) != 1:
        warns.append("Chưa có ảnh tổng hợp các màu — agent sẽ trả lại để bổ sung.")
    if not have.get("feedback") and not [u for u in imgs.get("feedback") or [] if str(u).strip()]:
        warns.append("Chưa có ảnh feedback.")

    rows = clean_size_rows(sub.get("size_rows") or [])
    if is_new and not rows:
        errors.append("Chưa có bảng size (bấm 'Đọc bảng size' rồi kiểm tra lại các số).")
    if rows:
        sizes = [r["size"] for r in rows]
        if len(set(sizes)) != len(sizes) or not all(sizes):
            errors.append("Bảng size: mỗi dòng phải có tên size và không trùng nhau.")
        for r in rows:
            bad_cols = [c for c in SIZE_COLS[1:] if not num_ok(r[c])]
            if bad_cols:
                errors.append(f"Bảng size, size {r['size']}: ô {', '.join(bad_cols)} phải là số hoặc khoảng (34–36).")
        loai = existing.loai if existing else loai_of(ma)
        need = {"quan": ["vong_eo"]}.get(loai, ["can_nang_min", "can_nang_max"])
        if not any(all(r[c] for c in need) for r in rows) and not (loai != "quan" and all(r["vong_nguc"] for r in rows)):
            errors.append("Bảng size thiếu thông số chính để chọn size ("
                          + ("vòng eo" if loai == "quan" else "cân nặng hoặc vòng ngực") + ").")
        off = [s for s in sizes if pos.get("sizes") and s not in [x.upper() for x in pos["sizes"]]]
        if off:
            warns.append(f"Size {', '.join(off)} có trong bảng nhưng shop chính trên POS không có → bot không bán size này.")
        if not is_new:
            warns.append("Bảng size mới chỉ dùng cho page này (thay bảng size riêng cũ của page này nếu có; page khác giữ nguyên).")
    if str(sub.get("size_unit", "inch")) not in ("inch", "cm"):
        errors.append("Đơn vị bảng size phải là inch hoặc cm.")
    return errors, warns


def summary_codes(ma_sp: str) -> str:
    return short_code(ma_sp) or ma_sp
