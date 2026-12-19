"""Dữ liệu mẫu giống Sheet thật (PL727 của Sears Store, SM1896 của Ozetti Rawnie)."""
from app.data.catalog import Catalog
from app.data.sheet_sync import SheetData
from app.pancake.pos_api import Variant

PL = "4S26JLPL727"
SM = "3W26JLSM1896"

SHEET = {
    "PAGES": [
        {"page_id": "236949259503288", "ten_page": "Sears Store", "dang_chay": "TRUE", "che_do": "shadow",
         "xung_ho_mac_dinh": "nam"},
    ],
    "SAN_PHAM": [
        {"ma_sp": "VD-JEAN01", "ten_thai": "ví dụ"},
        {"ma_sp": PL, "ten_thai": "เสื้อโปโลชาย", "gioi_tinh": "nam", "loai": "ao", "phi_ship": "50",
         "post_ids": "957217817051256", "anh_feedback": "may_chu:fb1.jpg,may_chu:fb2.jpg", "mo_ta_anh": "ภาพ1: รวม 3 สี | ภาพ2: สีฟ้า (BU) | ภาพ3: สีเหลือง (YL) | ภาพ4: สีขาว (WH)",
         "link_anh": "u1,u2,u3,u4", "link_bang_size": "may_chu:assets/size/4S26JLPL727.png"},
        {"ma_sp": SM, "ten_thai": "เสื้อผู้หญิง คอกลม", "gioi_tinh": "nu", "loai": "ao", "phi_ship": "50",
         "post_ids": "1643268807338785", "link_anh": "a,b"},
    ],
    "BANG_SIZE": [
        {"ma_sp_hoac_nhom": PL, "size": s, "chieu_cao_min": h0, "chieu_cao_max": h1, "can_nang_min": w0,
         "can_nang_max": w1, "vong_nguc": c, "dai_ao": l, "don_vi": "inch"}
        for s, h0, h1, w0, w1, c, l in [
            ("S", 155, 165, 43, 50, 38.6, 26.0), ("M", 160, 170, 50, 60, 40.2, 26.8),
            ("L", 165, 175, 60, 70, 41.7, 27.6), ("XL", 170, 180, 70, 80, 43.3, 28.3),
            ("2XL", 175, 185, 80, 87.5, 44.9, 28.9), ("3XL", 180, 190, 87.5, 95, 46.5, 29.5),
            ("4XL", 180, 190, 95, 105, 48.0, 30.1)]
    ] + [
        {"ma_sp_hoac_nhom": SM, "size": s, "chieu_cao_min": h0, "chieu_cao_max": h1, "can_nang_min": w0,
         "can_nang_max": w1, "vong_nguc": c}
        for s, h0, h1, w0, w1, c in [
            ("M", 150, 158, 46, 53, 40.2), ("L", 153, 161, 51, 58, 41.7), ("XL", 155, 163, 56, 63, 43.3),
            ("2XL", 156, 165, 61, 68, 44.9), ("3XL", 157, 166, 66, 73, 46.5), ("4XL", 158, 168, 71, 78, 48.0),
            ("5XL", 159, 170, 76, 83, 49.6)]
    ],
    "KHUYEN_MAI": [
        {"ma_sp": "VD-JEAN01", "so_luong": "1", "gia_combo": "850"},
        {"ma_sp": PL, "so_luong": "1", "gia_combo": "590", "freeship": "FALSE", "ap_dung_cho": "tat_ca"},
        {"ma_sp": PL, "so_luong": "2", "gia_combo": "1100", "freeship": "TRUE", "ap_dung_cho": "tat_ca"},
        {"ma_sp": PL, "so_luong": "3", "gia_combo": "1490", "freeship": "TRUE", "ap_dung_cho": "tat_ca"},
        {"ma_sp": SM, "so_luong": "1", "gia_combo": "699", "freeship": "FALSE", "ap_dung_cho": "tat_ca"},
        {"ma_sp": SM, "so_luong": "2", "gia_combo": "1299", "freeship": "TRUE", "ap_dung_cho": "tat_ca"},
        {"ma_sp": SM, "so_luong": "3", "gia_combo": "1800", "freeship": "TRUE", "ap_dung_cho": "tat_ca"},
    ],
    "GIAM_GIA": [
        {"loai_khach": "cu", "muc_1": "20", "muc_toi_da": "25"},
        {"loai_khach": "moi", "muc_1": "0", "muc_toi_da": "0"},
    ],
    "CHINH_SACH": [
        {"chu_de": "thanh_toan", "noi_dung_thai": "COD", "da_xac_nhan": "TRUE"},
        {"chu_de": "doi_size", "noi_dung_thai": "เปลี่ยนไซส์ฟรี", "da_xac_nhan": "FALSE"},
    ],
}


def catalog() -> Catalog:
    return Catalog(SheetData(SHEET))


class FakePos:
    """POS giả: PL727 có BU/YL/WH × S–5XL (WH hết hàng); SM1896 có M–5XL (không có S)."""

    def __init__(self):
        self.orders = []

    async def variants(self, ma_sp):
        if ma_sp == PL:
            out = []
            for c in ("BU", "YL", "WH"):
                for s in ("S", "M", "L", "XL", "2XL", "3XL", "4XL", "5XL"):
                    out.append(Variant(f"{PL}-{c}-{s}", f"id-{c}-{s}", c, s, 590.0,
                                       0 if c == "WH" else 3, 2 if c == "BU" and s == "L" else 0))
            return out
        if ma_sp == SM:
            return [Variant(f"{SM}-GN-{s}", f"sm-{s}", "GN", s, 699.0, 1, 0)
                    for s in ("M", "L", "XL", "2XL", "3XL", "4XL", "5XL")]
        return []

    async def resolve_address(self, province, district, commune, postcode):
        if province == "กรุงเทพมหานคร":
            return {"ok": True, "province_id": "p", "district_id": "d", "commune_id": "c", "postcode": postcode}
        return {"ok": False, "error": "province_not_found"}

    async def create_order(self, payload):
        self.orders.append(payload)
        return {"success": True, "data": {"id": len(self.orders)}}

    async def undelivered_orders(self, phone, days=90):
        return []

    async def fix_total(self, order_id, total_baht):
        return {"ok": True, "cod_baht": total_baht, "fixed": False}

    async def add_order_tag(self, order_id, name):
        self.tags = getattr(self, "tags", []) + [(order_id, name)]
        return {"ok": True}

    async def set_order_status(self, order_id, status):
        self.statuses = getattr(self, "statuses", []) + [(order_id, status)]
        return {"success": True}
