"""Ghi một lần khai báo ĐÃ DUYỆT vào Google Sheet BOT_DATA (chạy trong thread, gspread là thư viện đồng bộ).

- Mã mới: thêm dòng SAN_PHAM + các dòng BANG_SIZE.
- Mã đã có: thêm dòng BO_ANH (bộ ảnh riêng cho bài viết mới); có bảng size mới thì ghi bảng size RIÊNG của page này
  (BANG_SIZE.page_id) — bảng chung và bảng của page khác giữ nguyên.
- Giá: dòng KHUYEN_MAI số lượng 1 có page_id (giá lẻ riêng của page).
- PAGES.ma_sp_ban của page: thêm mã nếu chưa có.
"""
import logging
from datetime import datetime

from app import config
from app.data.sheet_sync import store as sheet_store
from app.data.catalog import Catalog
from app.form.checks import SIZE_COLS, build_mo_ta_anh, page_photos, summary_codes

log = logging.getLogger(__name__)

BO_ANH_HEADERS = ["ma_sp", "page_id", "post_ids", "ad_ids", "link_anh", "mo_ta_anh", "link_bang_size", "anh_mat_sau",
                  "mo_ta_mat_sau", "anh_feedback", "anh_bao_gia", "nguoi_khai", "ngay_duyet"]


def _mc(rel: str | None) -> str:
    return f"may_chu:{rel}" if rel else ""


def _sheet(name: str, headers: list[str]):
    import gspread
    sh = sheet_store._open()
    try:
        ws = sh.worksheet(name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(name, rows=200, cols=len(headers))
        ws.update([headers], "A1", value_input_option="RAW")
    head = ws.row_values(1)
    missing = [h for h in headers if h not in head]
    if missing:
        if ws.col_count < len(head) + len(missing):
            ws.add_cols(len(head) + len(missing) - ws.col_count)
        for i, h in enumerate(missing):
            ws.update_cell(1, len(head) + i + 1, h)
        head = head + missing
    return ws, head


def _append(ws, head: list[str], rows: list[dict]) -> None:
    """Ghi thêm dòng ngay sau dòng cuối, bắt đầu từ cột A. Không dùng append_rows: Google tự đoán vùng bảng
    và đã ghi lệch sang phải 8–15 cột (24/11, 04/12) làm bot không đọc được cả tab."""
    from gspread.utils import rowcol_to_a1
    values = [[str(r.get(h, "")) for h in head] for r in rows]
    if not values:
        return
    start = len(ws.get_all_values()) + 1
    end = start + len(values) - 1
    if end > ws.row_count:
        ws.add_rows(end - ws.row_count)
    ws.update(values, f"A{start}:{rowcol_to_a1(end, len(head))}", value_input_option="RAW")


def set_paused(page_id: str, paused: bool, note: str) -> None:
    """Ghi PAGES.tam_dung (TRUE = bot dừng ở page này) + ghi chú ai bấm lúc nào, rồi tải lại Sheet ngay."""
    ws, head = _sheet("PAGES", ["page_id", "tam_dung", "tam_dung_ghi_chu"])
    values = ws.get_all_values()
    pi = head.index("page_id")
    row = next((i + 1 for i, r in enumerate(values) if i and len(r) > pi and r[pi].strip() == page_id), None)
    if not row:
        raise ValueError(f"không thấy page {page_id} trong tab PAGES")
    ws.update_cell(row, head.index("tam_dung") + 1, "TRUE" if paused else "FALSE")
    ws.update_cell(row, head.index("tam_dung_ghi_chu") + 1, note)
    sheet_store.refresh()


def photo_fields(d: dict) -> dict:
    """link_anh / mo_ta_anh / … từ ảnh đã lưu (ảnh tổng hợp trước, rồi từng ảnh màu)."""
    f = d["files"]
    names = d.get("ten_mau") or {}
    colors = [c["color"] for c in f.get("colors", [])]
    links = ([_mc(f["combined"])] if f.get("combined") else []) + [_mc(c["file"]) for c in f.get("colors", [])]
    return {
        "link_anh": ",".join(links),
        "mo_ta_anh": build_mo_ta_anh(bool(f.get("combined")), colors, names),
        "link_bang_size": _mc(f.get("size_send")),
        "anh_mat_sau": _mc(f.get("back")),
        "anh_feedback": ",".join(_mc(x) for x in f.get("feedback", [])),
        "anh_bao_gia": "tong_hop" if f.get("combined") and d.get("quote_combined") else "",
        "mau_ban": ",".join(dict.fromkeys(colors)),
    }


def apply(sub: dict) -> list[str]:
    """Ghi vào Sheet. Trả các dòng mô tả việc đã làm (để báo lại chủ shop)."""
    d, page_id, ma = sub["data"], sub["page_id"], sub["ma_sp"]
    short = summary_codes(ma)
    done = []
    ph = photo_fields(d)
    thai = d.get("thai") or {}
    today = datetime.now(config.TZ).strftime("%Y-%m-%d")

    if sub["is_new"]:
        ws, head = _sheet("SAN_PHAM", ["ma_sp"])
        mo_ta = ph["mo_ta_anh"]
        if thai.get("luu_y_tu_van"):
            mo_ta += f" | กฎของร้าน: {thai['luu_y_tu_van']}"
        _append(ws, head, [{
            "ma_sp": ma, "ten_thai": thai.get("ten_thai", ""), "gioi_tinh": thai.get("gioi_tinh", "nu"),
            "loai": thai.get("loai", ""), "chat_lieu_thai": thai.get("chat_lieu_thai", ""),
            "diem_ban_thai": thai.get("diem_ban_thai", ""), "phi_ship": "50",
            "ad_ids": ",".join(d.get("ad_ids", [])), "post_ids": ",".join(d.get("post_ids", [])),
            "mo_ta_anh": mo_ta, "link_anh": ph["link_anh"], "link_bang_size": ph["link_bang_size"],
            "mau_ban_chay": ",".join(d.get("best_colors", [])), "anh_mat_sau": ph["anh_mat_sau"],
            "mo_ta_mat_sau": thai.get("mo_ta_mat_sau", ""), "mau_ban": ph["mau_ban"], "anh_bao_gia": ph["anh_bao_gia"],
            "ten_mau": ", ".join(f"{k}={v}" for k, v in (d.get("ten_mau") or {}).items()),
            "anh_feedback": ph["anh_feedback"],
        }])
        done.append(f"SAN_PHAM: thêm mã {ma}")
    else:
        cat = Catalog(sheet_store.get(), None, page_id)
        p = cat.get(ma)
        old = page_photos(cat, p)
        ws, head = _sheet("BO_ANH", BO_ANH_HEADERS)
        _append(ws, head, [{
            "mo_ta_mat_sau": old["mo_ta_mat_sau"] if not ph["anh_mat_sau"] else "",
            "ma_sp": ma, "page_id": page_id, "post_ids": ",".join(d.get("post_ids", [])),
            "ad_ids": ",".join(d.get("ad_ids", [])), **{k: ph[k] or old.get(k, "") for k in ("link_anh", "mo_ta_anh", "link_bang_size",
                                                                          "anh_mat_sau", "anh_feedback", "anh_bao_gia")},
            "nguoi_khai": sub["staff"], "ngay_duyet": today,
        }])
        if d.get("best_colors") and p and not p.mau_ban_chay:   # mã chưa có màu bán chạy → ghi thêm
            sp, sp_head = _sheet("SAN_PHAM", ["ma_sp", "mau_ban_chay"])
            mi = sp_head.index("ma_sp")
            row = next((i + 1 for i, r in enumerate(sp.get_all_values())
                        if i and len(r) > mi and r[mi].strip().upper() in (ma, short)), None)
            if row:
                sp.update_cell(row, sp_head.index("mau_ban_chay") + 1, ",".join(d["best_colors"]))
                done.append("SAN_PHAM: thêm màu bán chạy")
        done.append(f"BO_ANH: bộ ảnh riêng cho bài {', '.join(d.get('post_ids', []) + d.get('ad_ids', []))}")

    rows = d.get("size_rows") or []
    if rows:
        ws, head = _sheet("BANG_SIZE", ["ma_sp_hoac_nhom", *SIZE_COLS, "don_vi", "page_id"])
        own_page = "" if sub["is_new"] else page_id
        if own_page:
            # mã đã có: chỉ thay bảng riêng của page này, không đụng bảng chung / bảng của page khác
            values = ws.get_all_values()
            col, pcol = head.index("ma_sp_hoac_nhom"), head.index("page_id")
            old = [i + 1 for i, r in enumerate(values)
                   if i and len(r) > col and r[col].strip().upper() in (ma, short)
                   and len(r) > pcol and r[pcol].strip() == own_page]
            for i in reversed(old):
                ws.delete_rows(i)
            if old:
                done.append(f"BANG_SIZE: xóa {len(old)} dòng cũ của page này")
        _append(ws, head, [{"ma_sp_hoac_nhom": ma, **r, "don_vi": d.get("size_unit", "inch"), "page_id": own_page}
                           for r in rows])
        done.append(f"BANG_SIZE: thêm {len(rows)} size" + (" (riêng page này)" if own_page else ""))

    ws, head = _sheet("KHUYEN_MAI", ["ma_sp", "so_luong", "gia_combo", "freeship", "ap_dung_cho", "page_id"])
    values = ws.get_all_values()
    ci = {h: head.index(h) for h in ("ma_sp", "so_luong", "gia_combo", "page_id")}

    def cell(r, h):
        return r[ci[h]].strip() if len(r) > ci[h] else ""

    price = f"{float(d['price']):g}"
    hit = next((i + 1 for i, r in enumerate(values) if i and cell(r, "ma_sp").upper() in (ma, short)
                and cell(r, "so_luong") in ("1", "1.0", "1,0") and cell(r, "page_id") == page_id), None)
    if hit:
        ws.update_cell(hit, ci["gia_combo"] + 1, price)
    else:
        _append(ws, head, [{"ma_sp": ma, "so_luong": "1", "gia_combo": price, "freeship": "FALSE",
                            "ap_dung_cho": "tat_ca", "page_id": page_id}])
    done.append(f"KHUYEN_MAI: giá 1 cái {price} baht cho page này")

    ws, head = _sheet("PAGES", ["page_id", "ma_sp_ban"])
    values = ws.get_all_values()
    pi, mi = head.index("page_id"), head.index("ma_sp_ban")
    row = next((i + 1 for i, r in enumerate(values) if i and len(r) > pi and r[pi].strip() == page_id), None)
    if row:
        cur = values[row - 1][mi].strip() if len(values[row - 1]) > mi else ""
        codes = [c for c in cur.replace(";", ",").replace(" ", ",").split(",") if c]
        if not codes:
            done.append("PAGES: page đang bán mọi mã (ma_sp_ban trống) — không đổi")
        elif not {c.upper() for c in codes} & {ma, short}:
            ws.update_cell(row, mi + 1, ",".join(codes + [short]))
            done.append(f"PAGES: thêm {short} vào mã page bán")

    sheet_store.refresh()
    done.append("Bot đã tải lại Sheet")
    return done
