"""Test logic bằng code: giá, size, thẻ, khách mới/cũ, nhận diện sản phẩm."""
from datetime import date, datetime

import pytest

from app import config
from app.logic import pricing, rules, sizing
from tests.fixtures import PL, SM, catalog

TODAY = date(2026, 11, 18)


# ---------------- Giá (nghiệm thu: đúng 100%) ----------------
@pytest.mark.parametrize("qty, ship, total", [
    (1, 50, 640),      # 590 + 50 ship
    (2, 0, 1100),      # combo 2 freeship
    (3, 0, 1490),      # combo 3 freeship
    (4, 0, 2080),      # 3 (1490) + 1 (590), freeship
    (5, 0, 2590),      # 3 + 2 = 1490 + 1100
])
def test_price_pl727_new_customer(qty, ship, total):
    q = pricing.quote(catalog(), [{"ma_sp": PL, "qty": qty}], {PL: 590.0}, "moi", 0, TODAY)
    assert q.ship_fee == ship and q.total == total and q.discount == 0


def test_price_sm1896():
    cat = catalog()
    assert pricing.quote(cat, [{"ma_sp": SM, "qty": 1}], {SM: 699.0}, "moi", 0, TODAY).total == 749
    assert pricing.quote(cat, [{"ma_sp": SM, "qty": 2}], {SM: 699.0}, "moi", 0, TODAY).total == 1299
    assert pricing.quote(cat, [{"ma_sp": SM, "qty": 3}], {SM: 699.0}, "moi", 0, TODAY).total == 1800


def test_new_customer_never_gets_percent():
    # chủ shop 9/12: khách mới chê giá → giá đã miễn ship thì giảm 50 baht, không giảm %
    q = pricing.quote(catalog(), [{"ma_sp": PL, "qty": 2}], {PL: 590.0}, "moi", 2, TODAY)
    assert q.discount_pct == 0 and q.discount == 50 and q.total == 1050 and "new_customer_no_percent_discount" in q.notes


def test_returning_customer_discount_stacks_with_combo_and_freeship():
    q1 = pricing.quote(catalog(), [{"ma_sp": PL, "qty": 2}], {PL: 590.0}, "cu", 1, TODAY)
    assert (q1.discount_pct, q1.discount, q1.ship_fee, q1.total) == (20, 220, 0, 880)
    q2 = pricing.quote(catalog(), [{"ma_sp": PL, "qty": 1}], {PL: 590.0}, "cu", 2, TODAY)
    assert (q2.discount_pct, q2.discount, q2.ship_fee, q2.total) == (25, 148, 50, 492)


def test_mixed_cart_ship_once():
    q = pricing.quote(catalog(), [{"ma_sp": PL, "qty": 1}, {"ma_sp": SM, "qty": 1}],
                      {PL: 590.0, SM: 699.0}, "moi", 0, TODAY)
    assert q.ship_fee == 50 and q.total == 590 + 699 + 50


def test_expired_promo_ignored():
    cat = catalog()
    cat.data.tabs["KHUYEN_MAI"].append({"ma_sp": PL, "so_luong": "2", "gia_combo": "900", "freeship": "TRUE",
                                        "hieu_luc_den": "2026-11-01"})
    assert pricing.quote(cat, [{"ma_sp": PL, "qty": 2}], {PL: 590.0}, "moi", 0, TODAY).total == 1100


# ---------------- Size: 6 ví dụ đã duyệt + quần ----------------
@pytest.mark.parametrize("kw, expected", [
    ({"height": 168, "weight": 65}, "L"),
    ({"height": 172, "weight": 60}, "L"),     # mốc giữa M/L → lớn hơn
    ({"height": 178, "weight": 55}, "L"),     # cao hơn mức của M ≥5cm → lên size
    ({"height": 182, "weight": 72}, "XL"),
    ({"chest": 42}, "2XL"),                   # 42 + 2 = 44 → 2XL (44.9)
    ({"chest": 106.7}, "2XL"),                # cùng số đo nhưng tính bằng cm
    ({"height": 185, "weight": 110}, None),   # ngoài bảng → chuyển sale
    ({"weight": 65, "loose": True}, "XL"),
])
def test_size_polo(kw, expected):
    cat = catalog()
    res = sizing.recommend(cat.size_rows(cat.get("PL727")), "ao", **kw)
    assert res.size == expected
    if expected is None:
        assert res.status == "out_of_chart"


def test_size_need_info():
    cat = catalog()
    assert sizing.recommend(cat.size_rows(cat.get("PL727")), "ao", height=170).status == "need_info"


JEANS = [{"size": s, "chieu_cao_min": h0, "chieu_cao_max": h1, "can_nang_min": w0, "can_nang_max": w1,
          "vong_eo": e, "vong_hong": hip}
         for s, h0, h1, w0, w1, e, hip in [
             ("M", 165, 172, 57, 66, 30.7, 40.9), ("L", 170, 176, 64, 73, 32.3, 42.5),
             ("XL", 172, 179, 72, 82, 33.9, 44.1), ("2XL", 174, 181, 80, 90, 35.4, 45.7),
             ("3XL", 176, 183, 89, 100, 37.0, 47.2), ("4XL", 178, 185, 98, 110, 38.6, 48.8)]]


@pytest.mark.parametrize("kw, expected, warn", [
    ({"waist": 32}, "L", False),
    ({"waist": 34}, "2XL", False),
    ({"height": 170, "weight": 65}, "L", False),
    ({"height": 186, "weight": 85}, "2XL", True),
    ({"waist": 32, "hip": 42}, "XL", False),   # hông 42+2 > 42.5 → lên 1 size
])
def test_size_jeans(kw, expected, warn):
    res = sizing.recommend(JEANS, "quan", **kw)
    assert res.size == expected and ("may_be_short" in res.warnings) == warn


# Quần co giãn: cột eo_vua (eo người mặc) thắng eo quần
STRETCH = [{**r, "eo_vua": f} for r, f in zip(JEANS, ["29–31", "32–33", "34–35", "36", "37–38", "39–41"])]


@pytest.mark.parametrize("waist, expected", [(31, "M"), (32, "L"), (35, "XL"), (36, "2XL"), (40, "4XL"), (42, None)])
def test_size_stretch_fit_waist(waist, expected):
    assert sizing.recommend(STRETCH, "quan", waist=waist).size == expected


# ---------------- Khách mới / cũ, thẻ ----------------
def test_customer_type_bangkok_day():
    now = datetime(2026, 11, 18, 9, 0, tzinfo=config.TZ)
    assert rules.customer_type("2026-11-18T01:00:00", now) == "moi"   # 08:00 Bangkok hôm nay
    assert rules.customer_type("2026-11-17T17:00:00", now) == "moi"   # 00:00 ngày 18 Bangkok
    assert rules.customer_type("2026-11-17T16:59:00", now) == "cu"    # 23:59 ngày 17 Bangkok
    assert rules.customer_type(None, now) == "moi"


def test_tags_and_stop():
    assert rules.tags_for("start", "moi") == (["Salebot phm"], [])
    assert rules.tags_for("info", "cu") == (["Salebot tvc"], ["Salebot phm", "Salebot tvm"])
    assert rules.tags_for("order", "moi") == (["Salebot chốt", "POS"], [])
    assert rules.stop_reason({"sale 1", "Salebot phm"}) == "tag:sale 1"
    assert rules.stop_reason({"MÃ TEST"}) == "tag:MÃ TEST"
    assert rules.stop_reason({"Salebot phm", "comment dạo"}) is None


def test_delivery():
    assert rules.delivery(1, 0)["days_min"] == 5
    assert rules.delivery(0, 3) == {"stock_location": "vn", "days_min": 7, "days_max": 10}
    assert rules.delivery(0, 0)["days_max"] == 15


# ---------------- Nhận diện sản phẩm ----------------
def test_ma_ngan_alias_for_odd_pos_code():
    from app.data.catalog import Catalog
    from app.data.sheet_sync import SheetData
    data = SheetData({"SAN_PHAM": [{"ma_sp": "4W26JL284", "ma_ngan": "AK-284"}]})
    cat = Catalog(data, ["AK284"])
    p = cat.get("ak284")
    assert p and p.ma_sp == "4W26JL284" and p.short == "AK284" and p.loai == "ao"
    assert [x.ma_sp for x in cat.identify(["สนใจรหัส AK284 ค่ะ"])] == ["4W26JL284"]


def test_identify_from_ad_greeting_and_codes():
    cat = catalog()
    assert [p.ma_sp for p in cat.identify(["สวัสดี ฉันเห็นว่าคุณสนใจรหัส PL727 ของฉัน"])] == [PL]
    assert [p.ma_sp for p in cat.identify(["- ข้อมูลผลิตภัณฑ์ pl 727 ?"])] == [PL]
    assert [p.ma_sp for p in cat.identify(["อยากได้ 3W26JLSM1896 ค่ะ"])] == [SM]
    assert [p.ma_sp for p in cat.identify([], post_ids=["1643268807338785"])] == [SM]
    assert cat.identify(["PL7270 hello"]) == []
    assert cat.get("VD-JEAN01") is None   # dòng ví dụ bị bỏ qua


def test_short_code():
    from app.data.catalog import short_code
    assert short_code("4S26JLPL727") == "PL727"
    assert short_code("4W26HNTAP1345") == "AP1345"
    assert short_code("4W26APAP1343") == "AP1343"


def test_stop_tags_case_insensitive_and_sale_n():
    assert rules.stop_reason({"SALE 1"}) == "tag:SALE 1"
    assert rules.stop_reason({"SALE 7 CHỐT"}) == "tag:SALE 7 CHỐT"
    assert rules.stop_reason({"SALE 2 PH Mới"}) == "tag:SALE 2 PH Mới"
    assert rules.stop_reason({"mã test"}) == "tag:mã test"
    assert rules.stop_reason({"BIG SIZE", "MÀU", "POS", "chăm lại"}) is None


def test_size_chest_range_body():
    rows = [{"size": "M", "can_nang_min": 52, "can_nang_max": 62, "vong_nguc": "38-40"},
            {"size": "L", "can_nang_min": 63, "can_nang_max": 72, "vong_nguc": "41–43"},
            {"size": "XL", "can_nang_min": 73, "can_nang_max": 82, "vong_nguc": "44-46"}]
    assert sizing.recommend(rows, "ao", chest=40).size == "M"
    assert sizing.recommend(rows, "ao", chest=42).size == "L"
    assert sizing.recommend(rows, "ao", chest=47).status == "out_of_chart"


def test_size_chest_fit_override():
    # SM2453: ngực áo 5XL 48.8 nhưng chủ shop cho khách ngực 50–51 mặc 5XL
    rows = [{"size": "4XL", "vong_nguc": "47,2"}, {"size": "5XL", "vong_nguc": "48,8", "nguc_vua": "50–51"}]
    assert sizing.recommend(rows, "ao", chest=45).size == "4XL"
    assert sizing.recommend(rows, "ao", chest=46).size == "5XL"
    assert sizing.recommend(rows, "ao", chest=51).size == "5XL"
    assert sizing.recommend(rows, "ao", chest=52).status == "out_of_chart"


def test_group_combo_two_different_designs():
    import copy
    from app.data.catalog import Catalog
    from app.data.sheet_sync import SheetData
    from tests.fixtures import SHEET, PL, SM
    s = copy.deepcopy(SHEET)
    s["KHUYEN_MAI"].append({"ma_sp": f"{PL},{SM}", "so_luong": "2", "gia_combo": "1100", "freeship": "TRUE",
                            "ap_dung_cho": "tat_ca"})
    cat = Catalog(SheetData(s))
    q = pricing.quote(cat, [{"ma_sp": PL, "qty": 1}, {"ma_sp": SM, "qty": 1}], {}, "moi", 0, TODAY)
    assert q.total == 1100 and q.ship_fee == 0 and sum(l["line_baht"] for l in q.lines) == 1100
    # không có dòng nhóm → tính lẻ từng mẫu như cũ
    q2 = pricing.quote(Catalog(SheetData(SHEET)), [{"ma_sp": PL, "qty": 1}, {"ma_sp": SM, "qty": 1}], {}, "moi", 0, TODAY)
    assert q2.total == 590 + 699 + q2.ship_fee
