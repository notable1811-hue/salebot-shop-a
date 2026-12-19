"""Bộ ảnh riêng theo bài viết (tab BO_ANH) và giá lẻ riêng theo page (KHUYEN_MAI.page_id) — khai báo qua /khai-bao."""
from app.data.catalog import Catalog
from app.data.sheet_sync import SheetData
from app.logic import pricing

PAGE, OTHER = "1468921382965269", "999"


def _data(extra_promo=(), bo_anh=()):
    return SheetData({
        "SAN_PHAM": [{"ma_sp": "3W26JLSM2377", "post_ids": "111", "link_anh": "may_chu:a/tong.jpg,may_chu:a/wh.jpg",
                      "mo_ta_anh": "ภาพ1: รวม 2 สี (WH / BL) | ภาพ2: สีขาว (WH) | กฎของร้าน: ไซส์ M–5XL",
                      "link_bang_size": "may_chu:a/size.jpg", "anh_bao_gia": "tong_hop", "phi_ship": "50"}],
        "KHUYEN_MAI": [{"ma_sp": "3W26JLSM2377", "so_luong": "1", "gia_combo": "649"},
                       {"ma_sp": "3W26JLSM2377", "so_luong": "2", "gia_combo": "1199", "freeship": "TRUE"},
                       *extra_promo],
        "BO_ANH": list(bo_anh),
    })


def test_page_price_overrides_shared_single_price_only_on_that_page():
    data = _data([{"ma_sp": "3W26JLSM2377", "so_luong": "1", "gia_combo": "599", "page_id": PAGE}])
    cat = Catalog(data, ["SM2377"], PAGE)
    p = cat.get("SM2377")
    assert pricing.single_price(cat, p, 699) == 599
    q = pricing.quote(cat, [{"ma_sp": p.ma_sp, "qty": 1}], {p.ma_sp: 699}, "moi")
    assert q.lines[0]["unit_baht"] == 599
    # combo chung vẫn áp dụng
    q2 = pricing.quote(cat, [{"ma_sp": p.ma_sp, "qty": 2}], {p.ma_sp: 699}, "moi")
    assert q2.subtotal == 1198   # 2 × 599 rẻ hơn combo 1199
    other = Catalog(data, ["SM2377"], OTHER)
    assert pricing.single_price(other, other.get("SM2377"), 699) == 649
    assert pricing.single_price(Catalog(data), Catalog(data).get("SM2377"), 699) == 649


def test_post_photo_set_used_only_for_its_post():
    row = {"ma_sp": "3W26JLSM2377", "page_id": PAGE, "post_ids": "222", "ad_ids": "",
           "link_anh": "may_chu:b/wh.jpg,may_chu:b/bl.jpg", "mo_ta_anh": "ภาพ1: สีขาว (WH) | ภาพ2: สีดำ (BL)",
           "link_bang_size": "may_chu:b/size.jpg", "anh_feedback": "may_chu:b/fb1.jpg"}
    data = _data(bo_anh=[row])
    cat = Catalog(data, ["SM2377"], PAGE)
    p = cat.get("SM2377")
    assert "222" in p.post_ids and cat.identify([], [], ["222"]) == [p]
    assert cat.use_post_photos([], ["111"]) == []          # bài cũ → bộ ảnh chung
    assert p.link_anh[0] == "may_chu:a/tong.jpg"
    assert cat.use_post_photos([], ["222"]) == ["3W26JLSM2377"]
    assert p.link_anh == ["may_chu:b/wh.jpg", "may_chu:b/bl.jpg"]
    assert p.mo_ta_anh.startswith("ภาพ1: สีขาว (WH)") and "กฎของร้าน" in p.mo_ta_anh and "รวม 2 สี" not in p.mo_ta_anh
    assert p.link_bang_size == "may_chu:b/size.jpg" and p.anh_feedback == ["may_chu:b/fb1.jpg"]
    assert p.anh_bao_gia == ""   # bộ ảnh mới không có ảnh tổng hợp → báo giá từng màu


def test_post_photo_set_of_other_page_ignored():
    row = {"ma_sp": "3W26JLSM2377", "page_id": OTHER, "post_ids": "222", "link_anh": "may_chu:b/wh.jpg"}
    cat = Catalog(_data(bo_anh=[row]), ["SM2377"], PAGE)
    assert cat.use_post_photos([], ["222"]) == [] and "222" not in cat.get("SM2377").post_ids


def test_page_combo_price_overrides_shared_combo_same_qty():
    # 1 mã bán ở 2 page: page này 2 cái 1100 (chung 1199) — phải ra 1100 dù dòng chung đứng trước hay sau
    for order in (1, -1):
        extra = [{"ma_sp": "3W26JLSM2377", "so_luong": "2", "gia_combo": "1100", "freeship": "TRUE", "page_id": PAGE}]
        data = _data(extra)
        data.tabs["KHUYEN_MAI"] = data.tabs["KHUYEN_MAI"][::order]
        cat = Catalog(data, ["SM2377"], PAGE)
        p = cat.get("SM2377")
        assert pricing.quote(cat, [{"ma_sp": p.ma_sp, "qty": 2}], {p.ma_sp: 699}, "moi").total == 1100
        assert pricing.single_price(cat, p, 699) == 649   # giá lẻ chung vẫn dùng
        other = Catalog(data, ["SM2377"], OTHER)
        assert pricing.quote(other, [{"ma_sp": p.ma_sp, "qty": 2}], {p.ma_sp: 699}, "moi").total == 1199


def test_page_default_photo_set_replaces_everything_for_that_page():
    row = {"ma_sp": "3W26JLSM2377", "page_id": PAGE, "post_ids": "*,333", "link_anh": "may_chu:c/tong.jpg",
           "mo_ta_anh": "ภาพ1: รวม (page C) | กฎของร้าน: page C", "link_bang_size": "may_chu:c/size.jpg",
           "anh_bao_gia": "tong_hop"}
    data = _data(bo_anh=[row])
    cat = Catalog(data, ["SM2377"], PAGE)
    p = cat.get("SM2377")
    assert "*" not in p.post_ids and cat.identify([], [], ["333"]) == [p]
    assert cat.use_post_photos([], []) == ["3W26JLSM2377"]     # khách không qua bài nào vẫn dùng bộ của page
    assert p.link_anh == ["may_chu:c/tong.jpg"] and p.mo_ta_anh == "ภาพ1: รวม (page C) | กฎของร้าน: page C"
    assert p.link_bang_size == "may_chu:c/size.jpg" and p.anh_mat_sau == "" and p.anh_bao_gia == "tong_hop"
    other = Catalog(data, ["SM2377"], OTHER)
    assert other.use_post_photos([], []) == [] and other.get("SM2377").link_anh[0] == "may_chu:a/tong.jpg"


def test_page_default_set_via_its_post_does_not_merge_shared_rules():
    # khách đến từ bài ghi trong dòng "*" của page: vẫn chỉ quy tắc của page, không gộp "กฎ" của SAN_PHAM chung
    row = {"ma_sp": "3W26JLSM2377", "page_id": PAGE, "post_ids": "*,333", "link_anh": "may_chu:c/tong.jpg",
           "mo_ta_anh": "ภาพ1: รวม (page C) | กฎของร้าน: ไซส์ S–5XL"}
    cat = Catalog(_data(bo_anh=[row]), ["SM2377"], PAGE)
    assert cat.use_post_photos([], ["333"]) == ["3W26JLSM2377"]
    assert cat.get("SM2377").mo_ta_anh == "ภาพ1: รวม (page C) | กฎของร้าน: ไซส์ S–5XL"


def test_page_size_rows_override():
    data = _data()
    data.tabs["BANG_SIZE"] = [{"ma_sp_hoac_nhom": "3W26JLSM2377", "size": "M", "dai_ao": "21"},
                              {"ma_sp_hoac_nhom": "3W26JLSM2377", "size": "M", "dai_ao": "24", "page_id": PAGE}]
    assert [r["dai_ao"] for r in Catalog(data, ["SM2377"], PAGE).size_rows(Catalog(data).get("SM2377"))] == ["24"]
    other = Catalog(data, ["SM2377"], OTHER)
    assert [r["dai_ao"] for r in other.size_rows(other.get("SM2377"))] == ["21"]
