"""Test công cụ AI với POS giả: shadow không ghi gì thật, đơn được kiểm tra kỹ."""
import asyncio

from app.agent.tools import ToolContext, normalize_phone, run_tool
from app.pancake.pages_api import clean_text
from tests.fixtures import PL, SM, FakePos, catalog


def ctx(mode="shadow", ctype="moi"):
    return ToolContext(page_id="p", conv_id="c", customer_type=ctype, catalog=catalog(), pos=FakePos(), mode=mode)


def run(c, name, args):
    return asyncio.run(run_tool(c, name, args))


def test_get_product_sizes_follow_chart_and_pos():
    out = run(ctx(), "get_product", {"code": "SM1896"})
    assert out["sizes_for_sale"] == ["M", "L", "XL", "2XL", "3XL", "4XL", "5XL"]   # không có S
    out = run(ctx(), "get_product", {"code": "PL727"})
    assert "5XL" not in out["sizes_for_sale"] and out["price_for_1_piece_baht"] == 590.0


def test_get_product_single_price_follows_sheet_not_pos():
    """POS ghi 599 nhưng Sheet KHUYEN_MAI 1 cái = 699 → bot chỉ thấy 1 giá 699 (review 22/11 SM1858)."""
    class Pos599(FakePos):
        async def variants(self, ma_sp):
            vs = await super().variants(ma_sp)
            for v in vs:
                v.price = 599.0
            return vs
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=Pos599(), mode="shadow")
    out = run(c, "get_product", {"code": "SM1896"})
    assert out["price_for_1_piece_baht"] == 699.0
    assert all(str(p["qty"]) != "1" for p in out["combo_promotions"])
    assert "599" not in str(out)


def test_check_stock_and_delivery():
    c = ctx()
    assert run(c, "check_stock", {"code": "PL727", "color": "bu", "size": "L"})["days_max"] == 8   # kho Thái 5–8 ngày
    assert run(c, "check_stock", {"code": "PL727", "color": "YL", "size": "M"})["days_min"] == 7
    wh = run(c, "check_stock", {"code": "PL727", "color": "WH", "size": "M"})
    assert wh["in_stock"] is False and wh["days_max"] == 15        # hết hàng vẫn bán, 10–15 ngày
    assert run(c, "check_stock", {"code": "PL727", "color": "BU", "size": "5XL"})["exists"] is False


def test_recommend_size_tool_returns_measurements():
    out = run(ctx(), "recommend_size", {"code": "PL727", "height_cm": 168, "weight_kg": 65, "chest": None,
                                        "waist": None, "hip": None, "prefers_loose": False})
    assert out["size"] == "L" and out["garment_measurements"]["dai_ao"] == 27.6


def test_quote_tool():
    out = run(ctx(), "quote_price", {"items": [{"code": "PL727", "qty": 2}], "discount_level": 0})
    assert out["total_baht"] == 1100 and out["ship_fee_baht"] == 0


def test_shadow_order_records_but_does_not_call_pos():
    c = ctx()
    args = {"customer_name": "สมชาย ใจดี", "phone": "+66 81 234 5678", "address_detail": "99/1 ถนนสุขุมวิท",
            "subdistrict": "คลองเตย", "district": "คลองเตย", "province": "กรุงเทพมหานคร", "postcode": "10110",
            "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 2}], "discount_level": 0,
            "customer_confirmed_summary": True}
    out = run(c, "create_order", args)
    assert out["ok"] and out["total_baht"] == 1100
    assert c.pos.orders == []                                    # shadow: không tạo đơn thật
    action = c.actions[-1]
    p = action["payload"]
    assert p["bill_phone_number"] == "0812345678"
    assert p["shipping_fee"] == 0 and p["total_discount"] == 8000   # 2×590 − 1100 = 80฿ → ×100
    assert p["warehouse_id"] == "f4984d4c-d101-46ca-a994-ff6c2bb5526d"
    assert action["add"] == ["Salebot chốt", "POS"]
    assert run(c, "create_order", args)["error"] == "order_already_created_in_this_conversation"


def test_live_order_calls_pos():
    c = ctx(mode="live", ctype="cu")
    args = {"customer_name": "A", "phone": "0812345678", "address_detail": "1 x", "subdistrict": "s", "district": "d",
            "province": "กรุงเทพมหานคร", "postcode": "10110",
            "items": [{"code": "SM1896", "color": "GN", "size": "L", "qty": 1}], "discount_level": 1,
            "customer_confirmed_summary": True}
    out = run(c, "create_order", args)
    assert out["ok"] and len(c.pos.orders) == 1
    assert c.actions[-1]["add"] == ["Salebot cs", "POS"]
    # khách cũ giảm 20%: 699 → 559 (giảm 140), + ship 50
    assert out["total_baht"] == 699 - 140 + 50
    assert c.pos.statuses == [(1, 1)] and c.actions[-1]["pos_status"] == "da_xac_nhan"  # kho VN đủ → Đã xác nhận


def test_live_order_without_stock_goes_to_restocking():
    c = ctx(mode="live")
    args = {"customer_name": "A", "phone": "0812345678", "address_detail": "1 x", "subdistrict": "s", "district": "d",
            "province": "กรุงเทพมหานคร", "postcode": "10110",
            "items": [{"code": "PL727", "color": "WH", "size": "M", "qty": 1}], "discount_level": 0}
    assert run(c, "create_order", args)["ok"]
    assert c.pos.statuses == [(1, 11)] and c.actions[-1]["pos_status"] == "cho_hang"  # WH hết → Chờ hàng


def test_order_validation():
    c = ctx()
    bad = {"customer_name": "", "phone": "12345", "address_detail": "x", "subdistrict": "s", "district": "d",
           "province": "กรุงเทพมหานคร", "postcode": "101",
           "items": [{"code": "SM1896", "color": "GN", "size": "S", "qty": 1}], "discount_level": 0,
           "customer_confirmed_summary": True}
    errs = run(c, "create_order", bad)["errors"]
    assert {"invalid_phone", "missing_name"} <= set(errs)
    assert any(e.startswith("variant_not_found") for e in errs)    # SM1896 không bán size S
    no_addr = run(c, "create_order", {**bad, "address_detail": "", "district": " "})["errors"]
    assert {"missing_address_detail", "missing_district"} <= set(no_addr)


def test_write_tools_only_record_actions():
    c = ctx()
    run(c, "mark_stage", {"stage": "objection"})
    run(c, "send_images", {"code": "PL727", "kind": "product", "color": "YL"})
    run(c, "handoff_to_sale", {"reason": "khiếu nại"})
    assert [a["type"] for a in c.actions] == ["tags", "send_images", "handoff"]
    assert c.actions[1]["images"] == ["u3"]          # ảnh màu vàng = ảnh 3
    assert c.handed_off


def test_helpers():
    assert normalize_phone("081-234-5678") == "0812345678"
    assert normalize_phone("66812345678") == "0812345678"
    assert normalize_phone("812345678") is None
    assert clean_text("<div>สวัสดี<br>ค่ะ</div>") == "สวัสดี\nค่ะ"


def test_staff_detection():
    from app.worker import _is_staff_message
    bot = {"id": "m1", "from": {"id": "p", "admin_name": "Bot Test (Public API)", "uid": "u"},
           "message": "<div>hi</div>"}
    staff = {"id": "m2", "from": {"id": "p", "admin_name": "Sale Test", "uid": "x"}, "message": "<div>hi</div>"}
    auto = {"id": "m3", "from": {"id": "p", "name": "Sears Store"}, "message": "<div>สวัสดี ฉันเห็นว่าคุณสนใจ</div>"}
    adclick = {"id": "ad-123", "from": {"id": "p"}, "message": "<div></div>"}
    assert not _is_staff_message(bot) and _is_staff_message(staff)
    assert not _is_staff_message(auto) and not _is_staff_message(adclick)


def test_allowed_colors_filter():
    c = ctx()
    c.catalog.get("PL727").mau_ban = ["BU"]
    out = run(c, "get_product", {"code": "PL727"})
    assert out["colors"] == ["BU"]
    assert run(c, "check_stock", {"code": "PL727", "color": "WH", "size": "M"})["exists"] is False


def test_clean_text_br_with_attributes():
    assert clean_text("<div>a<br key='n_0' />b</div>") == "a\nb"


def test_sheet_comma_decimals_parsed():
    from app.logic import sizing
    rows = [{"size": "M", "can_nang_min": "50", "can_nang_max": "60", "vong_nguc": "40,2"},
            {"size": "2XL", "can_nang_min": "80", "can_nang_max": "87,5", "vong_nguc": "44,9"}]
    assert sizing.recommend(rows, "ao", chest=38).size == "M"
    assert sizing.recommend(rows, "ao", weight=88).status == "out_of_chart"


def test_thai_color_names():
    from app.agent.tools import normalize_color
    assert normalize_color("สีดำ", ["BL", "GN"]) == "BL"
    assert normalize_color("เขียวมะกอก", ["BL", "GN"]) == "GN"
    assert normalize_color("bu", ["BU"]) == "BU"
    assert normalize_color("สีม่วง", ["BL", "VI", "WH"]) == "VI"
    out = run(ctx(), "check_stock", {"code": "PL727", "color": "สีฟ้า", "size": "L"})
    assert out["exists"] and out["days_max"] == 8 and "stock_location" not in out   # AI không biết kho nào


def test_duplicate_order_blocked_across_turns():
    c = ctx()
    c.previous_orders = [[f"4S26JLPL727-BU-Lx2"]]
    args = {"customer_name": "A", "phone": "0812345678", "address_detail": "1 x", "subdistrict": "s", "district": "d",
            "province": "กรุงเทพมหานคร", "postcode": "10110",
            "items": [{"code": "PL727", "color": "ฟ้า", "size": "L", "qty": 2}], "discount_level": 0,
            "customer_confirmed_summary": True}
    assert run(c, "create_order", args)["error"] == "same_order_already_created_within_24h"
    args["items"][0]["qty"] = 1
    assert run(c, "create_order", args)["ok"]


def test_shrink_image_under_limit():
    from pathlib import Path
    from app.pancake.pages_api import MAX_UPLOAD, shrink_image
    import io
    from PIL import Image
    img = Image.effect_noise((2400, 1600), 100).convert("RGB")
    buf = io.BytesIO(); img.save(buf, "PNG")
    assert len(buf.getvalue()) > MAX_UPLOAD
    out = shrink_image(buf.getvalue())
    assert len(out) <= MAX_UPLOAD and out[:2] == b"\xff\xd8"


def test_faster_options_urgent():
    out = run(ctx(), "faster_options", {"code": "PL727", "size": "M"})
    assert out["options"] and all(o["size"] == "M" for o in out["options"])
    assert all(o["days_max"] < 15 for o in out["options"])   # chỉ hàng còn trong kho
    days = [o["days_max"] for o in out["options"]]
    assert days == sorted(days)                                    # nhanh nhất trước
    assert "WH" not in {o["color"] for o in out["options"]}        # WH-M hết hàng


def test_delivery_has_arrival_dates():
    from datetime import datetime, timedelta
    from app import config
    o = run(ctx(), "faster_options", {"code": "PL727", "size": "M"})["options"][0]
    today = datetime.now(config.TZ).date()
    assert o["arrive_latest"] == (today + timedelta(days=o["days_max"])).strftime("%d/%m")
    assert o["arrive_earliest"] == (today + timedelta(days=o["days_min"])).strftime("%d/%m")
    s = run(ctx(), "check_stock", {"code": "PL727", "color": "BU", "size": "M"})
    assert "arrive_latest" in s


def test_send_photo_of_chosen_color():
    c = ctx()
    assert run(c, "send_images", {"code": "PL727", "kind": "product", "color": "สีขาว"})["sent"]
    assert c.actions[-1]["images"] == ["u4"]                       # ảnh riêng màu trắng
    out = run(c, "send_images", {"code": "PL727", "kind": "product", "color": "NV"})
    assert out["sent"] is False and len(c.actions) == 1            # không có ảnh màu này → không gửi cả bộ


def test_photos_by_step():
    c = ctx()
    run(c, "send_images", {"code": "PL727", "kind": "product", "color": None})
    assert "u1" not in c.actions[-1]["images"] and c.actions[-1]["images"]       # báo giá: không có ảnh tổng hợp
    run(c, "send_images", {"code": "PL727", "kind": "colors_overview", "color": None})
    assert c.actions[-1]["images"] == ["u1"]                                      # hỏi màu: ảnh tổng hợp
    run(c, "send_images", {"code": "PL727", "kind": "product", "color": "BU"})
    assert c.actions[-1]["images"] == ["u2"]                                      # khách chốt màu


def test_quote_with_combined_photo_when_shop_chooses_it():
    c = ctx()
    p = c.catalog.get("PL727")
    p.anh_bao_gia = "tong_hop"
    out = run(c, "send_images", {"code": "PL727", "kind": "product", "color": None})
    assert out["count"] == 1 and c.actions[-1]["images"] == ["u1"]               # 1 ảnh tổng hợp các màu
    run(c, "send_images", {"code": "PL727", "kind": "product", "color": "BU"})
    assert c.actions[-1]["images"] == ["u2"]                                      # khách chọn màu: vẫn ảnh riêng


def test_product_specific_color_name():
    from app.agent.tools import normalize_color
    names = {"GR": "เขียว"}
    assert normalize_color("สีเขียว", ["BL", "BU", "GR", "PK"], names) == "GR"     # SM2469: GR là xanh lá
    assert normalize_color("เขียว", [], names) == "GR"
    assert normalize_color("สีเทา", ["BL", "GR"]) == "GR"                          # mã khác: GR vẫn là xám
    from app.data.catalog import _color_names
    assert _color_names("GR=เขียว; PK = ชมพู") == {"GR": "เขียว", "PK": "ชมพู"}


def test_handoff_rejects_placeholder_reason():
    """Review 22/11: chuyển sale lý do 'placeholder' làm khách mất câu báo giá → không nhận lý do rỗng."""
    c = ctx(mode="live")
    for bad in ("placeholder", "", "  ", "<reason>", "n/a"):
        out = run(c, "handoff_to_sale", {"reason": bad})
        assert out["ok"] is False and not c.handed_off
    assert not any(a["type"] == "handoff" for a in c.actions)
    out = run(c, "handoff_to_sale", {"reason": "khách hỏi mẫu chưa có trong Sheet: áo hoa"})
    assert out["ok"] is True and c.handed_off


def test_review_photos():
    """Ảnh feedback khách (cột anh_feedback): gửi khi khách nghi ngờ; mã không có ảnh thì báo không có."""
    c = ctx()
    assert run(c, "get_product", {"code": "PL727"})["has_customer_review_photos"] is True
    assert run(c, "send_images", {"code": "PL727", "kind": "reviews", "color": None}) == {"sent": True, "count": 2}
    assert c.actions[-1]["images"] == ["may_chu:fb1.jpg", "may_chu:fb2.jpg"]
    assert run(c, "get_product", {"code": "SM1896"})["has_customer_review_photos"] is False
    assert run(c, "send_images", {"code": "SM1896", "kind": "reviews", "color": None})["sent"] is False
