"""Công cụ (tool) cho AI. Mọi con số (giá, tồn kho, size, ngày giao) đều do code tính.

Chế độ shadow: công cụ ĐỌC chạy thật; công cụ GHI (gắn thẻ, gửi ảnh, tạo đơn, chuyển sale)
chỉ được GHI LẠI vào ctx.actions để sale chấm, không làm gì trên Pancake/POS.
"""
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from app import config
from app.data.catalog import Catalog, Product
from app.logic import pricing, rules, sizing
from app.pancake.pos_api import STATUS_CONFIRMED, STATUS_RESTOCKING, PosClient, build_order_payload

log = logging.getLogger(__name__)


def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


_STR = {"type": "string"}
_NUM = {"type": ["number", "null"]}

TOOLS = [
    {"name": "find_product", "description": "Find catalog products from a code (e.g. PL727), words, or a description "
     "of a customer photo. Returns up to 3 candidates.",
     "input_schema": _schema({"query": _STR}, ["query"])},
    {"name": "get_product", "description": "Full info of one product: Thai name, gender, type, material, selling "
     "points, colors, best-selling colors, sizes that can be sold, retail price, combo promotions, photo descriptions.",
     "input_schema": _schema({"code": _STR}, ["code"])},
    {"name": "check_stock", "description": "Stock and delivery days for one color + size of a product.",
     "input_schema": _schema({"code": _STR, "color": _STR, "size": _STR}, ["code", "color", "size"])},
    {"name": "faster_options", "description": "In-stock color/size options of a product with delivery days and "
     "arrival dates, fastest first. Use when the customer has a deadline the chosen item cannot meet, or asks the "
     "delivery time before choosing a color. size optional.",
     "input_schema": _schema({"code": _STR, "size": {"type": ["string", "null"]}}, ["code", "size"])},
    {"name": "recommend_size", "description": "Recommend a size from the product size chart. Pass every measurement "
     "the customer gave (null if unknown). chest/waist/hip may be inches or cm. prefers_loose = customer has a belly "
     "or likes a loose fit. Also returns the garment measurements of the recommended size.",
     "input_schema": _schema({"code": _STR, "height_cm": _NUM, "weight_kg": _NUM, "chest": _NUM, "waist": _NUM,
                              "hip": _NUM, "prefers_loose": {"type": "boolean"}},
                             ["code", "height_cm", "weight_kg", "chest", "waist", "hip", "prefers_loose"])},
    {"name": "size_chart", "description": "All rows of the product size chart (garment measurements) to answer "
     "questions like sleeve length, shoulder, length, leg opening.",
     "input_schema": _schema({"code": _STR}, ["code"])},
    {"name": "quote_price", "description": "Price for a cart. discount_level: 0 none, 1 first discount, 2 maximum "
     "discount (returning customers: percentage; new customers: level 1 = free shipping or 50 baht off, no level 2; "
     "only after the customer objected to the price or asked for free shipping; use 0 for every normal quote). customer_offer_baht: the total price the customer proposed themselves for this cart, else null. "
     "Returns combo price, shipping fee, discount and total in baht.",
     "input_schema": _schema({"items": {"type": "array", "items": _schema({"code": _STR, "qty": {"type": "integer"}},
                                                                        ["code", "qty"])},
                              "discount_level": {"type": "integer", "enum": [0, 1, 2]}, "customer_offer_baht": _NUM},
                             ["items", "discount_level", "customer_offer_baht"])},
    {"name": "send_images", "description": "Send photos. kind=product: one photo per color (no combined photo); "
     "with color = only that color's photo. kind=colors_overview: the single combined photo of all colors (use when "
     "asking which color the customer likes). kind=size_chart: size-chart image. kind=back: back of the product.",
     "input_schema": _schema({"code": _STR, "kind": {"type": "string",
                                                     "enum": ["product", "colors_overview", "size_chart", "back",
                                                              "reviews"]},
                              "color": {"type": ["string", "null"]}}, ["code", "kind", "color"])},
    {"name": "mark_stage", "description": "Record a conversation stage for the shop's tags: 'info' when the customer "
     "gave color/size/measurements, 'objection' when the customer says it is expensive or bargains.",
     "input_schema": _schema({"stage": {"type": "string", "enum": ["info", "objection"]}}, ["stage"])},
    {"name": "create_order", "description": "Create the COD order as soon as product, color, size, quantity, name, "
     "phone and full address are all known (no need to wait for the customer's yes).",
     "input_schema": _schema({
         "customer_name": _STR, "phone": _STR, "address_detail": _STR, "subdistrict": _STR, "district": _STR,
         "province": _STR, "postcode": {"type": ["string", "null"], "description": "Only the postcode the customer "
                                        "wrote; null if they did not (it is looked up). Never guess it."},
         "delivery_note": {"type": ["string", "null"], "description": "Landmark / note for the courier written by "
                           "the customer, e.g. บ้านสีชมพู, ใกล้วัด…; null if none."},
         "items": {"type": "array", "items": _schema({"code": _STR, "color": _STR, "size": _STR,
                                                       "qty": {"type": "integer"}}, ["code", "color", "size", "qty"])},
         "discount_level": {"type": "integer", "enum": [0, 1, 2]}, "customer_offer_baht": _NUM,
         "receive_date": {"type": ["string", "null"], "description": "ONLY when the customer postpones because of "
                          "money/salary, a trip or being away from home: the date (YYYY-MM-DD) they want to RECEIVE "
                          "the parcel. null otherwise."},
         "postpone_reason": {"type": ["string", "null"], "description": "Why they postpone, short (e.g. รอเงินเดือน, "
                             "ไปเที่ยว กลับวันที่ 20). null when receive_date is null."}},
         ["customer_name", "phone", "address_detail", "subdistrict", "district", "province", "postcode", "items",
          "discount_level", "customer_offer_baht"])},
    {"name": "note_buy_later", "description": "The customer promised to buy later (waiting for salary/money, a trip, "
     "away from home) and still does not want to give name/phone/address after you asked once. Records the promise "
     "for a salesperson to follow up on that date. Does not stop the bot.",
     "input_schema": _schema({"date": {"type": ["string", "null"], "description": "Date they said they will buy / "
                                       "want it (YYYY-MM-DD), null if unknown."},
                              "reason": _STR,
                              "wanted": {"type": "string", "description": "Product code, color, size, quantity known "
                                         "so far (empty if none)."}}, ["date", "reason", "wanted"])},
    {"name": "add_order_note", "description": "After YOU created the order in this chat (it is in "
     "orders_already_created_by_bot_last_24h or you created it this turn): write the customer's delivery wish "
     "(when to deliver, days/times they are home, call before delivery, leave with a neighbour…) into the order "
     "note for the courier. Not for changing size/color/address/quantity/cancel (those → handoff_to_sale).",
     "input_schema": _schema({"note": {"type": "string", "description": "The customer's wish in short Thai, "
                                        "e.g. ส่งวันเสาร์-อาทิตย์หรือวันหยุด (อยู่บ้านทั้งวัน)"}}, ["note"])},
    {"name": "handoff_to_sale", "description": "Stop the bot and hand the conversation to a human salesperson.",
     "input_schema": _schema({"reason": _STR}, ["reason"])},
]


def normalize_phone(raw: str) -> str | None:
    d = re.sub(r"\D", "", raw or "")
    if d.startswith("66") and len(d) == 11:
        d = "0" + d[2:]
    return d if re.fullmatch(r"0\d{9}", d) else None


@dataclass
class ToolContext:
    page_id: str
    conv_id: str
    customer_type: str
    catalog: Catalog
    pos: PosClient
    mode: str = "shadow"
    actions: list[dict] = field(default_factory=list)   # việc GHI (thẻ, ảnh, đơn, chuyển sale)
    order_done: bool = False
    order_failures: int = 0
    previous_orders: list[list[str]] = field(default_factory=list)  # đơn bot đã tạo trong 24 giờ (danh sách sku×sl)
    handed_off: bool = False
    must_reply: bool = False   # tin khách cần trả lời → AI im lặng thì bắt viết lại 1 lần
    latest_texts: list[str] | None = None   # tin mới nhất của khách (None = không xét điều kiện giảm giá)
    customer_texts: list[str] = field(default_factory=list)   # mọi tin khách (kiểm tra giá khách tự nêu)
    granted_discounts: list[dict] = field(default_factory=list)   # giảm giá bot ĐÃ báo khách (7 ngày), mới nhất trước
    earlier_handoffs: list[str] = field(default_factory=list)   # lý do chuyển sale trước đó (3 ngày)
    buy_later_noted: bool = False   # đã ghi "hẹn mua" ở lượt trước (review 17/12 mục 4.3: không báo lại)
    system_discounts: list[dict] = field(default_factory=list)   # mức giảm code tự áp trong lượt này
    final_check: Callable | None = None   # (câu trả lời, tool đã gọi) → yêu cầu AI sửa lại (1 lần), hoặc None
    voucher: bool = False   # sale đã gửi tin "giảm 30 + miễn ship" (3 ngày) và khách có nhắc tới
    address_failed: bool = False   # POS không khớp địa chỉ → chuyển sale nhưng vẫn báo khách "đã nhận"
    chat: list[tuple[str, str]] = field(default_factory=list)   # 30 tin gần nhất (người gửi "khach"/"page", chữ)
    bot_order_ids: list = field(default_factory=list)   # mã đơn POS bot đã tạo ở hội thoại này (24 giờ), cũ → mới
    on_order_start: Callable | None = None   # gọi ngay trước khi gửi đơn lên POS (lượt này không được huỷ nữa)
    save_order: Callable | None = None   # ghi đơn vào DB ngay khi POS nhận
    order_tag: str | None = None   # thẻ gắn vào đơn POS: "Đơn Mới" / "đơn cũ" (rules.order_tag)
    subdistrict_asked: bool = False   # đã hỏi lại khách tên ตำบล 1 lần rồi
    facebook_name: str = ""   # tên Facebook của khách: dùng làm tên người nhận khi khách không ghi tên (review 16/12)
    staff_prices: list = field(default_factory=list)   # giá sale nhắn khách sau lần chuyển sale gần nhất (24 giờ)


# Tên màu khách/AI hay dùng → mã màu POS
COLOR_ALIASES = {
    "BL": ["ดำ", "black", "đen"], "WH": ["ขาว", "white", "trắng"], "GR": ["เทา", "grey", "gray", "xám"],
    "GN": ["เขียว", "เขียวขี้ม้า", "มะกอก", "โอลีฟ", "olive", "green", "xanh rêu"],
    "BR": ["น้ำตาล", "กากี", "khaki", "brown", "nâu"], "BU": ["ฟ้า", "น้ำเงิน", "blue", "xanh dương"],
    "NV": ["กรม", "กรมท่า", "navy"], "PK": ["ชมพู", "pink", "hồng"], "YL": ["เหลือง", "yellow", "vàng"],
    "RE": ["แดง", "red", "đỏ"], "VI": ["ม่วง", "purple", "violet", "tím"], "BE": ["เบจ", "beige", "be"], "OR": ["ส้ม", "orange", "cam"],
}


def normalize_color(raw: str, available: list[str], names: dict[str, str] | None = None) -> str:
    """'สีดำ' / 'black' / 'bl' → 'BL' (chỉ trả mã có trong danh sách màu của sản phẩm nếu khớp).
    names: tên màu riêng của sản phẩm (vd SM2469 dùng mã GR cho màu xanh lá) — xét trước bảng chung."""
    t = str(raw or "").strip()
    up = t.upper()
    if up in available:
        return up
    low = t.lower().replace("สี", "").strip()
    for code, name in (names or {}).items():
        n = name.lower().replace("สี", "").strip()
        if n and (n in low or low in n) and (not available or code in available):
            return code
    for code, names in COLOR_ALIASES.items():
        if any(n in low for n in names) and (not available or code in available):
            return code
    return up


def _photos(p: Product) -> list[tuple[str, set, bool]]:
    """[(link ảnh, {mã màu trong ảnh}, là ảnh tổng hợp nhiều màu)] theo mo_ta_anh "ภาพ1: รวม 3 สี (BU …) | ภาพ2: สีฟ้า (BU)"."""
    info = {}
    for seg in p.mo_ta_anh.split("|"):
        m = re.match(r"\s*ภาพ(\d+)\s*:?(.*)", seg)
        if m:
            cols = set(re.findall(r"(?<![A-Za-z])([A-Z]{2})(?![A-Za-z])", m.group(2)))
            info[int(m.group(1))] = (cols, "รวม" in m.group(2) or len(cols) > 1)
    out = []
    for i, url in enumerate(p.link_anh, start=1):
        cols, over = info.get(i, (set(), False))
        out.append((url, cols, over))
    return out


async def _variants(ctx: ToolContext, p: Product):
    vs = await ctx.pos.variants(p.ma_sp)
    return [v for v in vs if v.color in p.mau_ban] if p.mau_ban else vs


def _sellable_sizes(ctx: ToolContext, p: Product, variants) -> list[str]:
    chart = [str(r.get("size")).strip().upper() for r in ctx.catalog.size_rows(p)]
    have = {v.size for v in variants}
    return [s for s in chart if s in have] if chart else sorted(have)


async def run_tool(ctx: ToolContext, name: str, args: dict) -> dict:
    cat = ctx.catalog

    def product(code):
        p = cat.get(code)
        if not p:
            raise ToolError("product_not_in_catalog")
        return p

    if name == "find_product":
        q = args["query"]
        hits = cat.identify([q])
        if not hits:
            words = [w for w in re.split(r"\W+", q.lower()) if len(w) > 2]
            scored = sorted(cat.products, key=lambda p: -sum(w in (p.mo_ta_anh + p.ten_thai).lower() for w in words))
            hits = [p for p in scored[:3] if any(w in (p.mo_ta_anh + p.ten_thai).lower() for w in words)]
        return {"candidates": [{"code": p.short, "name": p.ten_thai, "type": p.loai} for p in hits[:3]]}

    if name == "get_product":
        p = product(args["code"])
        vs = await _variants(ctx, p)
        colors = sorted({v.color for v in vs})
        # Giá 1 cái: theo Sheet KHUYEN_MAI (nếu có) — không đưa giá POS khác giá Sheet để bot khỏi báo 2 giá
        promos = [{"qty": r.get("so_luong"), "price_baht": r.get("gia_combo"), "free_shipping": r.get("freeship")}
                  for r in cat.promo_rows(p) if str(r.get("ma_sp")).strip() != "*"
                  and str(r.get("so_luong")).strip() not in ("1", "1.0")]
        retail = pricing.single_price(cat, p, vs[0].price if vs else None, ctx.customer_type)
        return {"code": p.short, "name": p.ten_thai, "gender": p.gioi_tinh, "type": p.loai,
                "material": p.chat_lieu_thai, "selling_points": p.diem_ban_thai,
                "price_for_1_piece_baht": retail, "shipping_fee_baht": 0 if ctx.voucher else p.phi_ship,
                "sizes_for_sale": _sellable_sizes(ctx, p, vs), "colors": colors,
                "color_names_thai": {c: p.ten_mau.get(c) or (COLOR_ALIASES.get(c) or [c])[0] for c in colors},
                "best_selling_colors": p.mau_ban_chay,
                "back_of_product": p.mo_ta_mat_sau or None, "has_back_photo": bool(p.anh_mat_sau),
                "has_customer_review_photos": bool(p.anh_feedback),
                "combo_promotions": promos, "photo_descriptions": p.mo_ta_anh,
                "note": "Every color/size can be ordered; delivery time comes from check_stock."}

    if name == "check_stock":
        p = product(args["code"])
        vs = await _variants(ctx, p)
        color = normalize_color(args["color"], sorted({x.color for x in vs}), p.ten_mau)
        size = args["size"].strip().upper()
        v = next((x for x in vs if x.color == color and x.size == size), None)
        if not v or size not in _sellable_sizes(ctx, p, vs):
            return {"exists": False, "colors": sorted({x.color for x in vs}),
                    "sizes_for_sale": _sellable_sizes(ctx, p, vs)}
        return {"exists": True, "in_stock": v.stock_th + v.stock_vn > 0,
                **_with_dates(rules.delivery(v.stock_th, v.stock_vn))}

    if name == "faster_options":
        p = product(args["code"])
        vs = await _variants(ctx, p)
        sellable = _sellable_sizes(ctx, p, vs)
        size = (args.get("size") or "").strip().upper()
        if not size:
            # Review 9/12 (PHD): khách hỏi màu đen khi chưa có size → bot báo 7–10 ngày, size S lại phải 10–15 ngày
            days: dict[str, set] = {}
            for v in vs:
                if v.size in sellable:
                    d = rules.delivery(v.stock_th, v.stock_vn)
                    days.setdefault(v.color, set()).add((d["days_min"], d["days_max"]))
            if any(len(x) > 1 for x in days.values()):
                return {"days_depend_on_size": True,
                        "days_by_color_same_for_all_sizes": {c: "{}–{}".format(*next(iter(x)))
                                                             for c, x in sorted(days.items()) if len(x) == 1},
                        "colors_where_days_depend_on_size": sorted(c for c, x in days.items() if len(x) > 1),
                        "all_sizes_for_sale": sellable,
                        "note": "For colors_where_days_depend_on_size do NOT state any number of days, date or "
                                "พร้อมส่ง yet: say in one short sentence that the delivery time depends on the size "
                                "and ask for the size (or height and weight). Then call check_stock."}
        opts = [{"color": v.color, "size": v.size, **_with_dates(rules.delivery(v.stock_th, v.stock_vn))}
                for v in vs if v.size in sellable and v.stock_th + v.stock_vn > 0 and (not size or v.size == size)]
        opts.sort(key=lambda o: (o["days_max"], o["color"], sellable.index(o["size"])))
        return {"options": opts[:8], "none_in_stock": not opts, "all_sizes_for_sale": sellable,
                "note": "options = fastest delivery only. Every size in all_sizes_for_sale can be ordered: when you "
                        "list the sizes, list ALL of them."}

    if name == "recommend_size":
        p = product(args["code"])
        rows = cat.size_rows(p)
        vs = await _variants(ctx, p)
        sellable = set(_sellable_sizes(ctx, p, vs))
        rows = [r for r in rows if str(r.get("size")).strip().upper() in sellable] or rows
        res = sizing.recommend(rows, p.loai, height=args.get("height_cm"), weight=args.get("weight_kg"),
                               chest=args.get("chest"), waist=args.get("waist"), hip=args.get("hip"),
                               loose=bool(args.get("prefers_loose")), tight=chest_first(p))
        out = res.as_dict()
        if res.size:
            row = next(r for r in rows if str(r.get("size")).strip().upper() == res.size)
            out["garment_measurements"] = _measures(row)
        return out

    if name == "size_chart":
        p = product(args["code"])
        rows = cat.size_rows(p)
        body = any(sizing._range(r.get("vong_nguc")) for r in rows)
        out = {"rows": [{"size": r.get("size"), **_measures(r)} for r in rows],
               "vong_nguc_is": "the WEARER's chest; the garment's own chest width is NOT in this chart" if body
               else "the garment's chest"}
        if any(sizing.fit_waist_max(r) is not None for r in rows):
            out["waist_note"] = ("vong_eo = the pants' own waist (as printed on the size-chart image); "
                                 "fits_customer_waist = customer waist that fits this size (stretch fabric)")
        if any(str(r.get("nguc_vua", "")).strip() for r in rows):
            out["chest_note"] = ("vong_nguc = the garment's own chest; fits_customer_chest = customer chest the shop "
                                 "says still fits this size (loose cut)")
        return out

    if name == "quote_price":
        items = [{"ma_sp": product(i["code"]).ma_sp, "qty": int(i["qty"])} for i in args["items"]]
        prices = {}
        for it in items:
            vs = await _variants(ctx, cat.get(it["ma_sp"]))
            if vs:
                prices[it["ma_sp"]] = vs[0].price
        want = int(args.get("discount_level") or 0)
        # Review 16/12 (anh duyệt mục 4.3, Pretty Mood): đã chốt "3 ตัว 1500" mà lượt sau AI gọi mức 0 → báo lại 1,698
        # rồi rút lời. Giá đã báo cho ĐÚNG giỏ hàng này thì giữ (như create_order).
        cart = sorted((i["ma_sp"], i["qty"]) for i in items)
        kept = max([0] + [int(g.get("discount_level") or 0) for g in ctx.system_discounts + ctx.granted_discounts
                          if sorted((x["ma_sp"], int(x["qty"])) for x in g.get("lines") or []) == cart])
        want = max(want, kept)
        level = max(min(want, allowed_discount(ctx)), kept)
        if must_offer_discount(ctx):   # khách chê giá: code áp mức được phép, AI không được từ chối khi chưa thử
            level = max(level, allowed_discount(ctx))
        offer = _customer_offer(ctx, items, args.get("customer_offer_baht"))
        if not offer and level <= kept:
            offer = _told_total(ctx, items)   # review 17/12 mục 4.1: giữ đúng số tiền đã báo
        q = pricing.quote(cat, items, prices, ctx.customer_type, level, customer_offer=offer, voucher=ctx.voucher)
        by_voucher = VOUCHER_NOTE in q.notes
        if by_voucher:
            level = 0   # giá này là ưu đãi 30 baht, chưa phải mức giảm % nào
        out = {**q.as_dict(), "discount_level_applied": level}
        if (q.discount or q.perk) and level > want:
            ctx.system_discounts.append({"discount_level": level, "lines": q.lines})
        if level > want and (q.discount or q.perk):
            out["discount_applied_by_system"] = ("This customer objects to the price: offer exactly this total now. "
                                                 "Do not say the price cannot be reduced.")
        if want > level and not by_voucher:
            out["discount_refused"] = ("The customer's latest message does not object to the price: this is the price "
                                       "to quote. Do not mention any discount.")
        return out

    if name == "send_images":
        p = product(args["code"])
        if args["kind"] == "size_chart":
            if not p.link_bang_size:
                return {"sent": False, "reason": "no_size_chart_image"}
            ctx.actions.append({"type": "send_images", "images": [p.link_bang_size]})
            return {"sent": True, "count": 1}
        if args["kind"] == "reviews":
            if not p.anh_feedback:
                return {"sent": False, "reason": "no_customer_review_photos"}
            ctx.actions.append({"type": "send_images", "images": p.anh_feedback[:3]})
            return {"sent": True, "count": len(p.anh_feedback[:3])}
        if args["kind"] == "back":
            if not p.anh_mat_sau:
                return {"sent": False, "reason": "no_back_photo"}
            ctx.actions.append({"type": "send_images", "images": [p.anh_mat_sau]})
            return {"sent": True, "count": 1}
        photos = _photos(p)
        if args["kind"] == "colors_overview":
            over = [u for u, cols, is_over in photos if is_over]
            if not over:
                return {"sent": False, "reason": "no_combined_photo"}
            ctx.actions.append({"type": "send_images", "images": over[:1]})
            return {"sent": True, "count": 1}
        singles = [(u, cols) for u, cols, is_over in photos if not is_over and cols]
        if not args.get("color") and p.anh_bao_gia == "tong_hop":   # chủ shop chọn báo giá bằng ảnh tổng hợp
            over = [u for u, cols, is_over in photos if is_over]
            if over:
                ctx.actions.append({"type": "send_images", "images": over[:1]})
                return {"sent": True, "count": 1, "note": "combined_photo_of_all_colors"}
        if args.get("color"):
            col = normalize_color(args["color"], [], p.ten_mau)
            match = [u for u, cols in singles if col in cols]
            if not match:
                return {"sent": False, "reason": "no_photo_for_this_color"}
            imgs = match[:1]
        else:
            # Báo giá: mỗi màu đang bán 1 ảnh riêng, không gửi ảnh tổng hợp
            allowed = set(p.mau_ban) if p.mau_ban else None
            imgs = [u for u, cols in singles if not allowed or cols & allowed]
            if not imgs:  # chưa mô tả ảnh theo màu → gửi các ảnh có sẵn
                imgs = [u for u, _, is_over in photos if not is_over] or p.link_anh[:1]
        imgs = imgs[:4]
        ctx.actions.append({"type": "send_images", "images": imgs})
        return {"sent": True, "count": len(imgs)}

    if name == "mark_stage":
        event = "info" if args["stage"] == "info" else "objection"
        add, remove = rules.tags_for(event, ctx.customer_type)
        ctx.actions.append({"type": "tags", "add": add, "remove": remove})
        return {"ok": True}

    if name == "create_order":
        return await _create_order(ctx, args)

    if name == "add_order_note":
        return await _add_order_note(ctx, str(args.get("note") or "").strip())

    if name == "note_buy_later":
        if ctx.buy_later_noted or any(a["type"] == "buy_later" for a in ctx.actions):
            return {"ok": True, "instruction": "Already recorded."}
        d = parse_receive_date(args.get("date"))
        ctx.actions.append({"type": "buy_later", "date": d.isoformat() if d else None,
                            "reason": str(args.get("reason") or "").strip()[:200],
                            "wanted": str(args.get("wanted") or "").strip()[:200]})
        return {"ok": True, "instruction": "Recorded for a salesperson. Reply in one short friendly sentence that the "
                                           "customer can message any time when ready; do not ask for the details "
                                           "again and do not mention a salesperson."}

    if name == "handoff_to_sale":
        if _vague_reason(args.get("reason")):   # review 22/11: chuyển sale lý do "placeholder" → khách mất câu báo giá
            return {"ok": False, "error": "handoff_needs_a_concrete_reason",
                    "instruction": "No handoff was made. If a real handoff case applies, call handoff_to_sale again "
                                   "with the concrete reason; otherwise answer the customer yourself now."}
        if any(x.get("note") for x in ctx.actions):   # create_order đã chuyển sale rồi, không báo 2 lần
            return {"ok": True, "instruction": "Already handed to a salesperson; just send the short sentence."}
        ctx.handed_off = True
        add, _ = rules.tags_for("handoff", ctx.customer_type)
        ctx.actions.append({"type": "handoff", "reason": args["reason"], "add": add,
                            "notify_customer": ctx.address_failed})
        if ctx.address_failed:
            return {"ok": True, "instruction": "Tell the customer in one short sentence that you received all the "
                                               "details and the admin is placing the order now."}
        return {"ok": True, "instruction": "Send one short polite sentence that a staff member will help soon."}

    raise ToolError(f"unknown_tool:{name}")


_VAGUE = re.compile(r"^(placeholder|ignore|none needed|skip|todo|test|none|null|n/?a|reason|handoff|not used|unused"
                    r"|dummy|\.+|-+|<.*>|\{.*\})$"
                    r"|^(?:ไม่ต้องใช้|(?:ยัง)?ไม่จำเป็น|(?:ยัง)?ไม่ต้อง(?:ส่งต่อ|เรียก|ทำ)|ไม่มี$|ไม่มีเหตุผล|no need"
                    r"|not (?:needed|necessary|required)|không cần)", re.I)


def _vague_reason(reason) -> bool:
    """Lý do chuyển sale rỗng / giữ chỗ ("placeholder", "<reason>"…) → không phải lý do thật."""
    r = str(reason or "").strip()
    return len(r) < 4 or bool(_VAGUE.match(r))


def _measures(row: dict) -> dict:
    keys = ["chieu_cao_min", "chieu_cao_max", "can_nang_min", "can_nang_max", "vong_nguc", "vong_eo", "vong_hong",
            "dai_ao", "rong_vai", "dai_tay", "dai_quan", "rong_ong_quan", "dai_vay", "don_vi"]
    out = {k: row.get(k) for k in keys if str(row.get(k, "")).strip() != ""}
    if str(row.get("eo_vua", "")).strip():
        # vong_eo = eo của QUẦN (đúng số trên ảnh bảng size); eo khách mặc vừa (vải co giãn) để riêng
        out["fits_customer_waist"] = row.get("eo_vua")
    if str(row.get("nguc_vua", "")).strip():
        # vong_nguc = ngực ÁO; chủ shop cho phép khách ngực tới mức này vẫn mặc vừa size
        out["fits_customer_chest"] = row.get("nguc_vua")
    return out


def _with_dates(d: dict) -> dict:
    """Thêm ngày nhận dự kiến (giờ Bangkok, dd/mm) để AI so với hạn khách cần — không tự cộng ngày."""
    from datetime import datetime, timedelta
    now = datetime.now(config.TZ).date()
    # Không cho AI biết hàng ở kho nào (review 23/11: bot nói "พร้อมส่งจากโกดังเวียดนาม") — chỉ số ngày giao
    d = {k: v for k, v in d.items() if k != "stock_location"}
    if "days_min" in d and "days_max" in d:
        d = {**d, "arrive_earliest": (now + timedelta(days=int(d["days_min"]))).strftime("%d/%m"),
             "arrive_latest": (now + timedelta(days=int(d["days_max"]))).strftime("%d/%m")}
    return d


async def _add_order_note(ctx: ToolContext, note: str) -> dict:
    """Ghi lời dặn giao hàng của khách vào ghi chú đơn POS bot vừa tạo (review 2/12: khách "chỉ ở nhà cuối tuần")."""
    made = [a for a in ctx.actions if a["type"] == "create_order"]
    oid = ((made[-1].get("pos_result") or {}).get("id") if made else None) or         (ctx.bot_order_ids[-1] if ctx.bot_order_ids else None)
    if not note:
        return {"ok": False, "error": "empty_note"}
    if not oid and not (made and ctx.mode != "live"):
        return {"ok": False, "error": "no_order_created_by_bot_in_this_chat",
                "instruction": "Call handoff_to_sale with the customer's wish so a salesperson notes it."}
    action = {"type": "order_note", "order_id": oid, "text": note}   # không dùng khóa "note" (handoff_to_sale dò khóa đó)
    if ctx.mode == "live":
        try:
            await ctx.pos.add_order_note(oid, f"Khách dặn: {note}")
        except Exception as e:
            return {"ok": False, "error": f"pos_error:{type(e).__name__}",
                    "instruction": "Call handoff_to_sale with the customer's wish so a salesperson notes it."}
    ctx.actions.append(action)
    if asks_to_hold([note, *(ctx.latest_texts or [])]) and not _appointment_this_turn(ctx):
        hold_handoff(ctx, oid, note)
        return {"ok": True, "instruction": "The note was saved and a salesperson was told to hold the order. Do not "
                                           "promise that the courier already knows; do not call handoff_to_sale again."}
    return {"ok": True, "instruction": "Tell the customer in one short sentence that you noted it for the courier."}


# Khách xin hoãn giao / chưa giao vội. Review 11/12 (Nva, đơn 594519): bot chỉ ghi chú vào đơn rồi hứa "đã báo vận
# chuyển", sale không biết → phải chuyển sale giữ đơn (anh duyệt mục 2). "ไม่ต้องรีบส่ง" (không cần gấp) không tính.
_HOLD = re.compile(r"(?:ไม่ต้อง|อย่า(?:เพิ่ง|พึ่ง|เพิ่|พิ่ง))(?:จัด|ให้)?ส่ง(?!ข้อความ|แชท|รูป|ภาพ|โปร|ลิง|ที่|เบอร์|ชื่อ)"
                   r"|ยังไม่(?:ให้)?(?:จัด)?ส่ง(?:ได้)?(?:นะ|ก่อน)|เลื่อน(?:วัน|การ|ไป)?(?:จัด)?(?:ส่ง|รับ)|ชะลอ(?:การ)?(?:จัด)?ส่ง"
                   r"|ค่อย(?:จัด)?ส่ง(?!ที่อยู่|เบอร์|รูป|ชื่อ|ให้)|ส่ง(?:ของ|มา|ให้)*ทีหลัง|พัก(?:ออเดอร์|ออร์เดอร์)"
                   r"|ส่ง(?:ของ|มา|ให้|ได้)*(?:หลังวันที่|หลังปีใหม่|ต้นเดือน|สิ้นเดือน|เดือนหน้า|อาทิตย์หน้า|สัปดาห์หน้า)")


# Chủ shop 16/12: khách hẹn chờ lương / đi xa về → bot lên đơn ngay, ghi ngày khách muốn NHẬN, báo nhóm Telegram,
# sale giữ đơn và cho kho gửi sớm vài ngày để hàng tới đúng ngày. Hẹn xa hơn 15 ngày → không lên đơn, chuyển sale.
MAX_APPOINTMENT_DAYS = 15


def parse_receive_date(raw, today=None):
    """'2026-12-25' hoặc '25/12' → date (giờ Bangkok). Không đọc được → None."""
    from datetime import date, datetime
    s = str(raw or "").strip()
    today = today or datetime.now(config.TZ).date()
    try:
        if m := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s):
            y, mo, d = map(int, m.groups())
            return date(y - 543 if y > 2400 else y, mo, d)   # năm Phật lịch 2569 → 2026
        if m := re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})", s):
            d, mo = map(int, m.groups())
            out = date(today.year, mo, d)
            return out if out >= today else date(today.year + 1, mo, d)
    except ValueError:
        return None
    return None


def appointment_note(ap: dict) -> str:
    """Ghi chú đơn POS / Pancake cho đơn hẹn giao (tiếng Việt cho sale)."""
    from datetime import date
    def dm(s): return date.fromisoformat(s).strftime("%d/%m")
    why = f" – lý do: {ap['reason']}" if ap.get("reason") else ""
    if ap.get("hold"):
        when = f"GIỮ ĐƠN, kho gửi khoảng ngày {dm(ap['ship_by'])} (hàng đi {ap['days_min']}–{ap['days_max']} ngày)"
    else:
        when = f"gửi ngay là kịp (hàng đi {ap['days_min']}–{ap['days_max']} ngày)"
    return f"HẸN GIAO: khách nhận ngày {dm(ap['receive'])}{why} – {when}"


def _appointment_this_turn(ctx: ToolContext) -> bool:
    return any(a["type"] == "create_order" and a.get("appointment") for a in ctx.actions)


def asks_to_hold(texts: list[str]) -> bool:
    return any(_HOLD.search(re.sub(r"\s+", "", t or "")) for t in texts or [])


def hold_handoff(ctx: ToolContext, oid, wish: str) -> None:
    """Báo sale giữ đơn. Đơn vừa tạo trong lượt này thì vẫn gửi khách tin xác nhận đơn."""
    if ctx.handed_off:
        return
    ctx.handed_off = True
    ctx.actions.append({"type": "handoff", "add": rules.tags_for("handoff", ctx.customer_type)[0],
                        "notify_customer": ctx.order_done,
                        "reason": f"KHÁCH DẶN HOÃN GIAO đơn {oid or ''} → sale giữ đơn trên POS, chưa cho kho gửi, và "
                                  f"hỏi khách ngày giao lại. Khách dặn: {wish[:200]}"})


async def ensure_hold(ctx: ToolContext) -> None:
    """Khách (có đơn bot tạo) xin hoãn giao mà AI không báo sale → code tự ghi chú đơn + chuyển sale."""
    made = any(a["type"] == "create_order" for a in ctx.actions)
    if ctx.handed_off or not (made or ctx.bot_order_ids) or not asks_to_hold(ctx.latest_texts):
        return
    if _appointment_this_turn(ctx):   # đơn hẹn giao vừa tạo: đã ghi ngày + báo Telegram, bot vẫn nói chuyện tiếp
        return
    wish = " / ".join(ctx.latest_texts)[:200]
    if not any(a["type"] == "order_note" for a in ctx.actions):
        await _add_order_note(ctx, wish)
    hold_handoff(ctx, (ctx.bot_order_ids or [None])[-1], wish)


async def _create_order(ctx: ToolContext, a: dict) -> dict:
    if ctx.order_done:
        return {"ok": False, "error": "order_already_created_in_this_conversation"}
    if ctx.handed_off:
        return {"ok": False, "error": "already_handed_to_sale", "instruction": "Do not create the order."}
    from datetime import datetime, timedelta
    today = datetime.now(config.TZ).date()
    receive = parse_receive_date(a.get("receive_date"), today) if a.get("receive_date") else None
    if a.get("receive_date") and not receive:
        return {"ok": False, "error": "receive_date_unreadable",
                "instruction": "Call create_order again with receive_date as YYYY-MM-DD (from today_bangkok)."}
    if receive and receive <= today:
        receive = None   # hôm nay / đã qua → đơn thường
    if receive and (receive - today).days > MAX_APPOINTMENT_DAYS:
        return {"ok": False, "error": "appointment_too_far",
                "instruction": f"The order is NOT created: the shop only schedules up to {MAX_APPOINTMENT_DAYS} days "
                               "ahead. Call handoff_to_sale with a reason that starts with 'KHÁCH HẸN XA' and contains "
                               f"the date they want ({receive.strftime('%d/%m')}), why, the items and any name/phone/"
                               "address they gave; then tell the customer in one short sentence that you noted it "
                               "and the admin will arrange the delivery date with them."}
    errors = []
    # Lên đơn ngay không chờ khách "đồng ý" → phải chắc địa chỉ đủ phần
    for f in ("address_detail", "subdistrict", "district", "province"):
        if not str(a.get(f, "")).strip():
            if f == "district" and _district_lookup_ok(a):
                continue   # thiếu อำเภอ: tra theo ตำบล + จังหวัด + mã bưu điện ở dưới (review 16/12 mục 4.5)
            errors.append(f"missing_{f}")
    if not a.get("items"):
        errors.append("missing_items")
    detail = f"{a.get('address_detail') or ''} {a.get('delivery_note') or ''}"
    # Review 12/12 Master Sale #1 (One kulumzia): địa chỉ là tên khách sạn + đường, không số → bot đòi số nhà sau khi
    # khách đã "ยืนยัน", khách im. Tên tòa nhà / khách sạn / resort / condo / công ty... là đủ (đúng quy tắc trong prompt).
    if str(a.get("address_detail", "")).strip() and not re.search(r"\d|ไม่มีเลข", detail) and not _BUILDING.search(detail):
        # Review 7/12 (LuxeMan เฮียฮัว): ảnh ghi "3 ซ.ไอซีดี ถ.เจ้าคุณทหาร", bot đọc lại thiếu số nhà "3"
        errors.append("missing_house_number")
    phone = normalize_phone(a.get("phone", ""))
    if not phone:
        errors.append("invalid_phone")
    if not real_name(a.get("customer_name")) and real_name(ctx.facebook_name) and re.search(r"\w{2}", ctx.facebook_name):
        a["customer_name"] = ctx.facebook_name.strip()   # Review 16/12 (chủ shop duyệt): không hỏi tên → tên Facebook
    if not real_name(a.get("customer_name")):
        errors.append("missing_name")
    postcode = str(a.get("postcode") or "").strip()
    if not re.fullmatch(r"\d{5}", postcode):
        postcode = ""   # khách không ghi → tra theo ตำบล/อำเภอ (review 24/11: hỏi mã bưu điện 2–3 lần, khách bỏ)
    want = int(a.get("discount_level") or 0)
    if want > allowed_discount(ctx):
        errors.append("discount_not_allowed: this customer was not given this discount and is not objecting to the "
                      "price now. If the normal price was quoted, call again with discount_level 0; if a staff member "
                      "promised a special price, call handoff_to_sale")
    lines = []
    for it in a.get("items", []):
        p = ctx.catalog.get(it["code"])
        if not p:
            errors.append(f"unknown_product:{it['code']}")
            continue
        vs = await _variants(ctx, p)
        col = normalize_color(it["color"], sorted({x.color for x in vs}), p.ten_mau)
        v = next((x for x in vs if x.color == col and x.size == it["size"].strip().upper()), None)
        if not v or v.size not in _sellable_sizes(ctx, p, vs):
            errors.append(f"variant_not_found:{p.short}-{it['color']}-{it['size']}")
            continue
        lines.append({"ma_sp": p.ma_sp, "sku": v.sku, "pos_id": v.pos_id, "qty": int(it["qty"]),
                      "kho_vn_du": v.stock_vn >= int(it["qty"]),  # kho lên đơn (shop VN) đủ hàng trước khi tạo
                      "days": rules.delivery(v.stock_th, v.stock_vn)})
    if errors:
        return {"ok": False, "errors": errors}
    signature = sorted(f"{ln['sku']}x{ln['qty']}" for ln in lines)
    if signature in ctx.previous_orders:
        return {"ok": False, "error": "same_order_already_created_within_24h",
                "instruction": "Tell the customer this order is already placed; do not create it again."}
    if (ctx.latest_texts is not None and wants_each_design(ctx.customer_texts[-8:])
            and len({i["code"] for i in a["items"]}) < 2):
        return {"ok": False, "error": "customer_wants_several_designs",
                "instruction": "The customer asked for one piece of EACH design but the order has only one design. Do "
                               "not order a part: call handoff_to_sale with all the details."}
    if any(_DESIGN_HANDOFF.search(r) for r in ctx.earlier_handoffs):
        return _handoff_design(ctx, a, phone)
    said = quantity_to_confirm(ctx.chat, sum(int(it.get("qty") or 0) for it in a["items"]))
    if said:
        return {"ok": False, "error": "quantity_to_confirm",
                "instruction": f"Earlier the customer mentioned {said} pieces but this order has fewer. Do not create "
                               "the order yet: ask in one short sentence how many pieces they want (e.g. \"รับ 1 ตัว "
                               f"หรือ {said} ตัวคะ\"), keeping color and size. Create the order after they answer."}
    no_district = not str(a.get("district") or "").strip()
    geo = await ctx.pos.resolve_address(a["province"], a.get("district") or "", a["subdistrict"], postcode)
    if no_district:
        if not geo.get("ok"):
            return {"ok": False, "errors": ["missing_district"],
                    "instruction": "Ask the customer in one short sentence only for their อำเภอ/เขต (everything else is "
                                   "received). Do not hand off and do not say the order is placed."}
        a = {**a, "district": str((geo.get("matched") or {}).get("district") or "").split("/")[0].strip()}
    if geo.get("error") == "several_subdistricts":
        return {"ok": False, "errors": ["several_subdistricts"], "possible_subdistricts": geo["options"],
                "instruction": "The ตำบล/แขวง the customer wrote matches several places. Ask only which one is theirs, "
                               "in one short sentence listing these names. Do not ask for anything else."}
    if geo.get("error") == "several_postcodes":
        return {"ok": False, "errors": ["several_postcodes"], "possible_postcodes": geo["expected"],
                "instruction": "Ask only which of these postcodes is theirs, in one short sentence."}
    if geo.get("error") == "subdistrict_not_found" and not ctx.subdistrict_asked:
        # Chủ shop 10/12: không chắc ตำบล thì hỏi lại khách đúng 1 lần, lần sau vẫn không khớp mới chuyển sale
        return {"ok": False, "errors": ["address:subdistrict_not_found"], "next_step": "ask_subdistrict_once",
                "instruction": "The order is NOT created yet. Do not hand off and do not guess a ตำบล. Ask the customer "
                               "in one short sentence only for the name of their ตำบล/แขวง (everything else is "
                               "received). Do not say the order is placed."}
    if not geo.get("ok"):
        # Review 24/11: khách đã gửi đủ địa chỉ (ảnh) mà bot bắt gõ lại → khách bỏ. Sale lên đơn tay.
        ctx.address_failed = True
        return {"ok": False, "errors": [f"address:{geo.get('error')}"], "detail": geo,
                "instruction": "Do NOT ask the customer to retype or correct the address. Call handoff_to_sale with "
                               "a reason that starts with 'ĐƠN CHƯA TẠO' (the order was NOT created) and contains the "
                               "full name, phone, full address and items you read, then "
                               "tell the customer in one short sentence that you received all the details and the "
                               "admin is placing the order now (no mention of an error)."}
    if geo.get("postcode_corrected"):
        a = {**a, "postcode": geo["postcode"]}   # ghi mã đúng vào tin chuyển sale / ghi chú
    adopt = await _own_lost_order(ctx, phone, signature) if ctx.mode == "live" else None
    old = [] if adopt else await _undelivered(ctx, phone)
    if old and old_order_blocks(old, signature):
        return _handoff_undelivered(ctx, a, phone, old)
    # Đã báo giá giảm cho đúng giỏ hàng này mà AI quên → vẫn lên đơn đúng giá đã báo
    cart = sorted((c, sum(ln["qty"] for ln in lines if ln["ma_sp"] == c)) for c in {ln["ma_sp"] for ln in lines})
    same_cart = [g for g in ctx.granted_discounts
                 if sorted((x["ma_sp"], int(x["qty"])) for x in g.get("lines") or []) == cart]
    voucher = ctx.voucher or any(g.get("voucher") for g in same_cart)   # đã báo giá ưu đãi thì giữ, dù vừa hết hạn
    kept = max([0] + [int(g.get("discount_level") or 0) for g in ctx.system_discounts + ctx.granted_discounts
                      if sorted((x["ma_sp"], int(x["qty"])) for x in g.get("lines") or []) == cart])
    asked = want
    want = max(want, kept)
    prices = {}
    for ln in lines:
        vs = await ctx.pos.variants(ln["ma_sp"])
        prices[ln["ma_sp"]] = vs[0].price
    if min(prices.values()) <= 0:   # POS chưa có giá (vd AK275): lên đơn sẽ ra COD 0 → sale lên tay
        return _handoff_no_price(ctx, a, phone, [k for k, v in prices.items() if v <= 0])
    merged = {}
    for ln in lines:
        merged[ln["ma_sp"]] = merged.get(ln["ma_sp"], 0) + ln["qty"]
    cart_items = [{"ma_sp": k, "qty": v} for k, v in merged.items()]
    offer = _customer_offer(ctx, cart_items, a.get("customer_offer_baht"))
    if not offer and asked <= kept:
        offer = _told_total(ctx, cart_items)   # review 17/12 mục 4.1: giữ đúng số tiền đã báo
    q = pricing.quote(ctx.catalog, cart_items, prices, ctx.customer_type, want, customer_offer=offer, voucher=voucher)
    if ctx.staff_prices and not _matches_staff_price(q.total, ctx.staff_prices, q.ship_fee):
        return _handoff_staff_price(ctx, a, phone, q.total)
    # Giảm combo + giảm % gộp vào total_discount để tổng đơn POS đúng bằng giá đã báo
    list_total = sum(prices[ln["ma_sp"]] * ln["qty"] for ln in lines)
    total_discount = list_total - (q.subtotal - q.discount)
    address = a["address_detail"].strip()
    landmark = str(a.get("delivery_note") or "").strip()
    if landmark and landmark not in address:
        address += f" ({landmark})"   # ghi chú cho shipper, vd "บ้านสีชมพู"
    days_min = max(ln["days"]["days_min"] for ln in lines)
    days_max = max(ln["days"]["days_max"] for ln in lines)
    appointment = None
    if receive:
        ship_by = receive - timedelta(days=days_max)
        appointment = {"receive": receive.isoformat(), "ship_by": max(ship_by, today).isoformat(),
                       "hold": ship_by > today, "reason": str(a.get("postpone_reason") or "").strip()[:150],
                       "days_min": days_min, "days_max": days_max}
    payload = build_order_payload(
        name=a["customer_name"].strip(), phone=phone, address=address, geo=geo, lines=lines,
        ship_fee=q.ship_fee, discount=total_discount, page_id=ctx.page_id, conversation_id=ctx.conv_id,
        note=("ĐƠN THỬ - KHÔNG GIAO, HỦY ĐƠN | " if ctx.conv_id in config.LIVE_TEST_CONVS else "")
        + (appointment_note(appointment) + " | " if appointment else "")
        + f"Salebot | combo+giảm {total_discount:.0f}฿ | giảm {q.discount_pct}% | "
        + ("ưu đãi tin sale 30฿ + miễn ship | " if VOUCHER_NOTE in q.notes else "")
        + f"tổng {q.total:.0f}฿"
        + (f" | KHÁCH CÒN ĐƠN CHƯA NHẬN: {_old_summary(old)}" if old else ""))
    add, _ = rules.tags_for("order", ctx.customer_type)
    action = {"type": "create_order", "payload": payload, "total_baht": q.total, "add": add, "signature": signature,
              # ngày nhận dự kiến lúc lên đơn: khách hỏi "bao giờ nhận" sau đó thì bot tự trả lời (anh duyệt 2/12)
              "delivery": _with_dates({"days_min": days_min, "days_max": days_max})}
    if appointment:
        action["appointment"] = appointment
    if old:   # Master Sale #7: món khác đơn cũ → vẫn lên đơn, báo nhóm Telegram cho sale kiểm
        action["old_undelivered"] = _old_summary(old)
    if ctx.mode == "live":  # tạo đơn thật ngay trong tool để AI biết kết quả
        try:
            if ctx.on_order_start:
                ctx.on_order_start()
            res = adopt or await ctx.pos.create_order(payload)
            action["pos_result"] = {"id": (res.get("data") or {}).get("id"), "success": res.get("success")}
            # Như bấm "Xác nhận" trên POS: kho đủ hàng → Đã xác nhận, thiếu → Chờ hàng. Lỗi ở bước này không hủy đơn.
            oid = action["pos_result"]["id"]
            if oid:
                try:  # COD trên POS phải đúng giá đã báo khách (POS bỏ qua total_discount)
                    chk = await ctx.pos.fix_total(oid, q.total)
                    action["pos_total"] = chk
                    if not chk["ok"]:
                        action["total_warning"] = (f"Đơn {oid}: COD trên POS {chk['cod_baht']:g}฿, bot báo khách "
                                                   f"{q.total:g}฿. Sửa lại COD trước khi giao.")
                except Exception as e:
                    action["total_warning"] = (f"Đơn {oid}: không kiểm tra được COD ({type(e).__name__}), bot báo "
                                               f"khách {q.total:g}฿. Xem lại COD trước khi giao.")
                status = STATUS_CONFIRMED if all(ln["kho_vn_du"] for ln in lines) else STATUS_RESTOCKING
                if appointment and appointment["hold"] and status == STATUS_CONFIRMED:
                    action["pos_status"] = "moi_hen_giao"   # đơn hẹn: để trạng thái Mới, sale xác nhận đúng ngày gửi
                else:
                    try:
                        await ctx.pos.set_order_status(oid, status)
                        action["pos_status"] = "da_xac_nhan" if status == STATUS_CONFIRMED else "cho_hang"
                    except Exception as e:
                        action["pos_status"] = f"loi: {type(e).__name__}"
                if ctx.order_tag:   # lỗi gắn thẻ không hủy đơn
                    try:
                        await ctx.pos.add_order_tag(oid, ctx.order_tag)
                        action["pos_tag"] = ctx.order_tag
                    except Exception as e:
                        action["pos_tag"] = f"loi: {type(e).__name__}"
        except Exception as e:
            ctx.order_failures += 1
            return {"ok": False, "errors": [f"pos_error:{type(e).__name__}"],
                    "instruction": "If this failed twice, call handoff_to_sale."}
    ctx.actions.append(action)
    ctx.order_done = True
    if ctx.save_order:
        try:
            ctx.save_order(action)
        except Exception:
            log.exception("Ghi đơn vào DB lỗi")   # đơn đã có trên POS, không báo AI lỗi (AI sẽ lên đơn lần nữa)
    out = {"ok": True, "total_baht": q.total, "mode": ctx.mode, "address_matched": geo.get("matched"),
           "note": "Order recorded. Use address_matched spellings (อำเภอ/ตำบล) in the summary. Thank the customer (give the delivery time only if the customer asked)."}
    if appointment:
        out["note"] = ("Scheduled order recorded. Use address_matched spellings (อำเภอ/ตำบล) in the summary. Do not "
                       "write delivery days or dates: the system adds one line saying the parcel will arrive around "
                       f"{receive.strftime('%d/%m')} and they pay on receipt. Thank the customer.")
    if geo.get("postcode_corrected"):
        fix = geo["postcode_corrected"]
        out["postcode_corrected"] = fix
        out["note"] += (f" The customer wrote postcode {fix['from']} but the correct postcode for this ตำบล/อำเภอ is "
                        f"{fix['to']}; the order uses {fix['to']}. Write {fix['to']} in the summary and add one short "
                        f"clause that the postcode was corrected to {fix['to']}.")
    return out


_FAKE_NAME = re.compile(r"(?:null|none|nil|n/?a|undefined|unknown|-+|\.+|\?+|ลูกค้า|คุณลูกค้า|ไม่ระบุ|ไม่มี|khách"
                        r"|customer|name|ชื่อ)", re.I)


def real_name(name) -> bool:
    """Tên người nhận dùng được (review: đơn lên với tên "null")."""
    n = str(name or "").strip()
    return bool(n) and not _FAKE_NAME.fullmatch(n.replace(" ", ""))


_THAI_NUM = {"หนึ่ง": 1, "สอง": 2, "สาม": 3, "สี่": 4, "ห้า": 5}
_QTY = re.compile(r"(?<![\d.,])(\d{1,2}|หนึ่ง|สอง|สาม|สี่|ห้า)\s*(?:ตัว|ชิ้น|ชุด)|(ตัวเดียว|ชิ้นเดียว)")
_ASK_QTY = re.compile(r"กี่ตัว|กี่ชิ้น|จำนวนกี่|\d\s*ตัว\s*(?:หรือ|ใช่ไหม|ใช่มั้ย|ใช่ไหม)|(?:ตัวเดียว|1\s*ตัว)\s*หรือ|หรือ\s*\d\s*ตัว")


def _qty_in(text: str) -> list[int]:
    out = []
    for n, one in _QTY.findall(text or ""):
        out.append(1 if one else _THAI_NUM.get(n) or int(n))
    return out


def _total_qty(nums: list[int]) -> int:
    """Số áo khách nói trong 1 tin. "2 ตัว สีขาว 1 ตัว สีฟ้า 1 ตัว" = 2 (tổng rồi chia màu), không phải 4
    (review 12/12, One kulumzia: bot hỏi "2 hay 4 cái" mãi không lên đơn)."""
    if len(nums) > 2 and max(nums) * 2 == sum(nums):
        return max(nums)
    return nums[0] if len(nums) == 1 else sum(nums)


def quantity_to_confirm(chat: list[tuple[str, str]], order_qty: int) -> int | None:
    """Khách từng nói 2+ áo mà đơn ít hơn → số khách đã nói (hỏi lại 1 lần trước khi lên đơn). None = không cần hỏi.
    Review 28/11 (anh duyệt 1/12): khách muốn 2 áo, bot lên đơn 1 áo, sale phải sửa."""
    last = None
    for i, (who, text) in enumerate(chat):
        if who == "khach" and _qty_in(text):
            last = (i, _total_qty(_qty_in(text)))
    if not last or last[1] < 2 or order_qty >= last[1]:
        return None
    after = chat[last[0] + 1:]
    asked = [k for k, (who, text) in enumerate(after) if who == "page" and _ASK_QTY.search(text)]
    if asked and any(who == "khach" for who, _ in after[asked[0] + 1:]):
        return None   # đã hỏi lại và khách đã trả lời
    return last[1]


# "ให้ฟรี…" (kể cả gõ sai ไห้ / ไหั), "ฟรีก็เอา", "ถ้าส่งฟรีเอา" = chỉ mua khi được miễn ship
_FREE_IF = r"(?<!ส่ง)(?:ให้|ไห้|ไหั|ไห)ฟรี|(?<!ส่ง)ฟรี(?:จะ|ก็)?(?:เอา|รับ|สั่ง|ซื้อ)|ถ้าส่งฟรี(?:จะ|ก็)?(?:เอา|รับ|สั่ง|ซื้อ)"
# Review 12/12 (anh duyệt mục 4): "ราคาจะสูงไปหน่อย", "ราคาผมมองว่ายังสูง", "รายได้น้อย", "งบยังมีไม่พอ",
# "ราคามากกว่านี้ไม่เอา" (khách tự nêu giá)
_PRICE_MORE = (r"ราคา[^\d|]{0,14}?(?:สูง|สุง|แรง|โหด)(?!\d|สุด)|รายได้น้อย|งบ(?:ยัง)?(?:มี)?ไม่(?:พอ|ถึง)"
               r"|(?:ราคา)?(?:มากกว่า|เกิน|แพงกว่า|สูงกว่า)นี้(?:ก็)?ไม่"
               # Review 16/12 (anh duyệt mục 4.2): "สูงไปนิด" (Nva), "ราคาสุงไม่คอ่ยมีเงินชื้อ" (M-Wear, gõ sai),
               # "ขาดทุนทรัพย์ค่ะไม่พอ" (Lilia)
               r"|(?<!ส่วน)(?<!ตัว)(?<!ผม)(?<!หนู)สูงไป(?:นิด|หน่อย|นะ|ค่ะ|คะ|ครับ|คับ|อ่ะ|อะ|มาก|$)"
               r"|ไม่ค(?:่อ|อ่)ยมีเงิน|ไม่ค(?:่อ|อ่)ยมีตัง|ทุนทรัพย์")
# Review 17/12 (anh duyệt mục 4.2, Girl203): "ตัวเดียวไงเอาค่าส่งตั้ง 50บาท ปรกติเค้าส่งฟรี", "ถ้าตัวเดียวไม่บวกจะสั่ง"
_SHIP_COMPLAIN = (r"ค่า(?:จัด)?ส่งตั้ง|ไม่บวก(?:ค่า(?:จัด)?ส่ง)?(?:จะ|ก็|เอา|สั่ง|ได้|นะ|ค่ะ|คะ|ครับ|$)"
                  r"|(?:ที่อื่น|ร้านอื่น|เค้า|เขา|ปกติ|ปรกติ)[^|]{0,8}?ส่งฟรี")
# Khách chê giá / trả giá trong tin mới nhất (đã bỏ dấu cách)
_OBJECTION = re.compile(r"(?<!ไม่)แพง|ลด|ราคา(?:สูง|แรง|โหด|ลึก)|เกินงบ|งบ(?:ที่|ไม่|น้อย|มี|แค่|ประมาณ|หมด)|เงินไม่พอ"
                        r"|ไม่มีเงิน|ตังค์?ไม่|ตังไม่|สู้(?:ราคา)?ไม่|ไม่สู้ราคา|เรื่องงบ|ราคาค่อน(?:ข้าง|ค่าง)(?:สูง|แรง)"
                        r"|(?:มี|เสีย)ค่า(?:จัด)?ส่ง(?:ไม่เอา|ไม่รับ|ไม่ซื้อ)|ขอรา[คต]า\d{3,4}(?!\d)|(?<!ติด)ต่อ(?:ราคา|รอง|ได้)|ถูก(?:กว่า|ลง|หน่อย)|ร้านอื่น"
                        r"|\d{3,4}(?:บาท|฿)?(?:(?:ฟรีปลายทาง|ส่งฟรี)?ได้(?:ไหม|มั้ย|มั๊ย|มัย|ไม|ป่ะ|ปะ|เปล่า|บ่)|โอเคไหม)"
                        r"|expensive|discount|cheaper"
                        # đòi miễn ship (chủ shop 9/12): "ส่งฟรีได้ไหม", "ฟรีค่าส่งหน่อย", "ขอส่งฟรี", "ค่าส่งแพง"
                        r"|ส่งฟรี(?:ได้|ไหม|มั้ย|มั๊ย|มัย|ไม(?!่)|ป่ะ|ปะ|หน่อย|ให้|เลย|นะ|บ่)|ขอ(?:ส่ง)?ฟรี"
                        r"|ฟรี(?:ค่า)?(?:จัด)?ส่ง(?:ได้|ไหม|มั้ย|มั๊ย|มัย|ไม(?!่)|ป่ะ|ปะ|หน่อย|ให้|เลย|นะ|บ่)"
                        r"|ค่า(?:จัด)?ส่ง(?:แพง|เยอะ|แรง|ไม่ไหว)|ไม่(?:อยาก)?(?:จ่าย|เสีย)ค่า(?:จัด)?ส่ง"
                        # Review 11/12 (anh duyệt mục 4): "ไห้ฟรีเอาคับ" (free thì lấy), "ราคามันสูง"
                        r"|" + _FREE_IF + r"|ราคามัน(?:ค่อนข้าง)?(?:สูง|แรง)|" + _PRICE_MORE + "|" + _SHIP_COMPLAIN, re.I)


VOUCHER_NOTE = "voucher_30_baht_and_free_shipping"
VOUCHER_DAYS = 3
_VOUCHER_SENT = re.compile(r"ลด[^\d]{0,12}30(?:บาท|฿)")
_VOUCHER_MENTION = re.compile(r"(?<![\d.,])30(?:บาท|฿)|ลด(?:ราคา)?30(?![\d%]|เปอร์)|ส่วนลด|โปร(?!ด|ไฟล์|แกรม)|คูปอง|บัตรลด"
                              r"|ส่งฟรี|ฟรี(?:ค่า)?(?:จัด)?ส่ง|สิทธิ์")


def is_voucher_message(text: str) -> bool:
    """Tin sale hứa giảm 30 baht + miễn ship (chủ shop 25/11: có áp dụng thật)."""
    t = re.sub(r"\s+", "", text or "")
    return bool(_VOUCHER_SENT.search(t)) and "ส่งฟรี" in t


def mentions_voucher(texts: list[str]) -> bool:
    return any(_VOUCHER_MENTION.search(re.sub(r"\s+", "", t or "")) for t in texts or [])


def _no_voucher_words(texts: list[str]) -> str:
    """Bỏ "ส่วนลด 30 บาท": khách nhắc ưu đãi trong tin sale, không phải đang xin giảm %."""
    joined = re.sub(r"\s+", "", " ".join(texts or [])).replace(",", "")
    return re.sub(r"(?:ขอ)?(?:ส่วน)?ลด(?:ราคา|ให้|ทันที)?30(?:บาท|฿)", "", joined)


# Câu hỏi có sẵn trên nút quảng cáo FB ("ทางร้านมีบริการจัดส่งฟรีมั้ยคะ ?"): hỏi thông tin, không phải đòi miễn ship
_FREE_SHIP_INFO = re.compile(r"มี(?:บริการ|การ)?(?:จัด)?ส่งฟรี(?:มั้ย|ไหม|มั๊ย|มัย|ไม|หรือ(?:ไม่|เปล่า))")


# Không phải chê đắt: "จ.กำแพงเพชร", "ต.กำแพงแสน" (địa danh), "แพงไหมคะ" (hỏi giá)
_NOT_EXPENSIVE = re.compile(r"กำแพง|แพง(?:ไหม|มั้ย|มั๊ย|มัย|ไม(?!่)|หรือเปล่า|รึเปล่า|ป่าว)")


def price_objection(texts: list[str]) -> bool:
    joined = _NOT_EXPENSIVE.sub("", _FREE_SHIP_INFO.sub("", _no_voucher_words(texts)))
    return bool(_OBJECTION.search(joined))


# Chê giá / đòi miễn ship RÕ RÀNG (đủ chắc để code tự áp ưu đãi)
_SHIP_REFUSE = re.compile(r"(?:มี|ถ้ามี|เสีย)ค่า(?:จัด)?ส่ง(?:ไม่เอา|ไม่รับ|ไม่ซื้อ)")
_SHIP_DEMAND = re.compile(_SHIP_COMPLAIN + r"|ส่งฟรี(?:ได้|หน่อย|ให้)|ขอ(?:ส่ง)?ฟรี|ฟรี(?:ค่า)?(?:จัด)?ส่ง(?:ได้|หน่อย|ให้)|ค่า(?:จัด)?ส่ง(?:แพง|แรง|ไม่ไหว)"
                          r"|ไม่(?:อยาก)?(?:จ่าย|เสีย)ค่า(?:จัด)?ส่ง|" + _FREE_IF + "|" + _SHIP_REFUSE.pattern)
_COMPLAINT = re.compile(r"(?<!ไม่)แพง(?=จัง|ไป|มาก|เอา|ค่[ะา]|คะ|ครับ|คับ|อ่ะ|อะ|เกิน|อยู่|เลย|นะ|พอ|เวอร์|หน่อย|ด้วย|$)|ทำไม(?:มัน)?แพง"
                        r"|ราคา(?:มัน)?(?:ค่อน(?:ข้าง|ค่าง))?(?:สูง|แรง|โหด)(?!\d)|เกินงบ|เรื่องงบ|งบ(?:ค่ะ|คะ|ครับ|คับ|น้อย|ไม่|หมด|จำกัด|$)"
                        r"|สู้(?:ราคา)?ไม่|ไม่สู้ราคา|(?:เงิน|ตังค์|ตัง)ไม่(?:พอ|ถึง)|" + _PRICE_MORE)
# Câu bot hỏi "chê đắt vì đâu" và câu khách đáp ("งบค่ะ", "เรื่องค่าส่ง", "ร้านอื่นถูกกว่า") — review 10/12 (anh duyệt
# mục 2): khách đáp "งบค่ะ" mà bot chỉ mời mua 2 cái, không đưa ưu đãi
_ASK_WHY = re.compile(r"(?:แพง|สูง|แรง|กังวล|ลังเล|รู้สึก|ติดใจ)[^\n]{0,140}(?:งบ|ร้านอื่น|ค่าส่ง)")
_WHY_ANSWER = re.compile(r"งบ|ค่า(?:จัด)?ส่ง(?!เท่า|กี่)|ร้านอื่น|เทียบ|ถูก(?:กว่า|ก่วา)|ราคา(?!เท่า|กี่)|แพง|ทั้งหมด|ทุกอย่าง|(?<!เก็บ)เงิน(?!ปลายทาง)|ตัง")


def _asked_why(ctx: ToolContext, recent: bool) -> bool:
    chat = list(ctx.chat)
    while chat and chat[-1][0] == "khach":
        chat.pop()
    pages = [t for who, t in chat if who == "page"]
    return any(_ASK_WHY.search(t) for t in (pages[-3:] if recent else pages))


def price_reason(texts: list[str]) -> bool:
    """Khách chê giá hoặc phí ship rõ ràng."""
    joined = _NOT_EXPENSIVE.sub("", _no_voucher_words(texts))
    if re.search(r"\d{9,10}", joined):   # tin đặt hàng có số điện thoại: tên / địa chỉ có thể chứa "แพง"
        return False
    return bool(_COMPLAINT.search(joined) or _SHIP_DEMAND.search(joined))


def answers_why(ctx: ToolContext) -> bool:
    """Bot vừa hỏi chê đắt vì đâu, khách đáp ngắn là do ngân sách / ship / chỗ khác rẻ hơn = vẫn chê giá."""
    joined = _NOT_EXPENSIVE.sub("", _no_voucher_words(ctx.latest_texts or []))
    return (0 < len(joined) <= 45 and not re.search(r"\d{9,10}", joined) and bool(_WHY_ANSWER.search(joined))
            and _asked_why(ctx, recent=True))


def objecting(ctx: ToolContext) -> bool:
    return price_objection(ctx.latest_texts or []) or answers_why(ctx)


# Khách trả giá rõ ràng: xin giảm hoặc nêu giá (khác với chỉ than đắt)
_BARGAIN = re.compile(r"(?<!ไม่)ลด(?:ได้|หน่อย|ให้|อีก|มั|ราคา|เหลือ|ไหม)|ขอ(?:ส่วน)?ลด|ขอรา[คต]า\d{3,4}(?!\d)"
                      r"|(?<!ติด)ต่อ(?:ราคา|รอง)|ถูก(?:กว่านี้|ลง|หน่อย)"
                      r"|(?<!\d)\d{3,4}(?:บาท|฿)?(?:ฟรีปลายทาง|ส่งฟรี)?ได้(?:ไหม|มั้ย|มั๊ย|มัย|ไม|ป่ะ|ปะ|เปล่า|บ่)")
_DECLINE = re.compile(r"ยังไม่(?:พร้อม|รับ|เอา)|ไม่เอา|ไม่รับ|ไว้ก่อน|ไม่มีเงิน|ไม่ซื้อ")


# Bỏ đi chỉ vì giá ("ชอบแต่ราคามันสูงเลยไม่เอา", "ไม่เอา มันแพง") → đưa ưu đãi ngay (review 11/12, anh duyệt mục 4).
# Hết tiền / để sau / không quan tâm thì không ép.
_NOT_NOW = re.compile(r"ไว้ก่อน|ไม่มีเงิน|(?:เงิน|ตังค์|ตัง)ไม่|ไม่สนใจ|ยังไม่|ไว้(?:โอกาส|คราว)หน้า|รบกวน|อย่าทัก|หยุด|บล็อ[คก]")


def leaves_over_price(texts: list[str]) -> bool:
    joined = _no_voucher_words(texts)
    return bool(_DECLINE.search(joined)) and price_reason(texts) and not _NOT_NOW.search(joined)


def must_offer_discount(ctx: ToolContext) -> bool:
    """Phải đưa ưu đãi ngay lượt này (còn mức chưa báo). Khách CŨ: trả giá hoặc chê đắt → giảm % luôn (9/12).
    Khách MỚI: đòi miễn ship, hoặc đã được hỏi lý do mà vẫn chê → ưu đãi miễn ship / 50 baht."""
    if ctx.latest_texts is None:
        return False
    texts = ctx.latest_texts
    joined = _no_voucher_words(texts)
    granted = max((int(g.get("discount_level") or 0) for g in ctx.granted_discounts), default=0)
    leaving = leaves_over_price(texts)
    if (_DECLINE.search(_SHIP_REFUSE.sub("", joined)) and not leaving) or allowed_discount(ctx) <= granted:
        return False
    if leaving:
        return True
    if ctx.customer_type == "cu":
        return bool(_BARGAIN.search(joined)) or price_reason(texts) or answers_why(ctx)
    return (answers_why(ctx) or (price_reason(texts) and (bool(_SHIP_DEMAND.search(joined))
                                                          or _asked_why(ctx, recent=False))))


# Hỏi số đo: chiều cao / cân nặng (áo) hoặc vòng eo (quần)
# Địa chỉ có tên nơi chốn (khách sạn, resort, condo, ký túc, công ty, cửa hàng, trường, bệnh viện, chợ, chùa...) thì
# không cần số nhà
_BUILDING = re.compile(r"โรงแรม|ร(?:ี|ิ)สอร์?ท|คอนโด|หอพัก|อพาร์?ท|แมนชั่น|อาคาร|ตึก|ห้อง|บริษัท|หจก|ร้าน"
                       r"|โรงเรียน|มหาวิทยาลัย|วิทยาลัย|โรงพยาบาล|รพ\.|ตลาด|วัด|โรงงาน|สำนักงาน|ที่ว่าการ|สถานี|ค่าย"
                       r"|hotel|resort|condo|apartment|mansion|tower|building", re.I)

# Bot hỏi số nhà (review 12/12 Don uni: khách ở resort "ห้อง 13", bot hỏi số nhà 4 lần, khách hủy)
_HOUSE_ASK = re.compile(r"^(?![\s\S]*(?:ตำบล|อำเภอ|จังหวัด|เบอร์|ชื่อ-|ชื่อ\s*นามสกุล))[\s\S]*(?:เลขที่|บ้านเลข)")
_ASK_HW = re.compile(r"(?:บอก|แจ้ง|ขอ|ทราบ|รบกวน)[^\n]{0,40}(?:ส่วนสูง|น้ำหนัก|เอว|รอบอก)"
                     r"|(?:เอว|รอบอก|อก)\s*(?:กี่|ประมาณ|เท่า)")
MAX_HW_ASKS = 2


def chest_first(p) -> bool:
    """Chủ shop 14/12: mọi áo NỮ hỏi vòng ngực trước, tư vấn sát (ngực áo ≥ ngực khách + 0,5 inch)."""
    return (str(getattr(p, "gioi_tinh", "") or "").strip().lower() == "nu"
            and str(getattr(p, "loai", "") or "").strip().lower() == "ao")


def asks_height_weight(text: str) -> bool:
    return bool(_ASK_HW.search(text or ""))


def _district_lookup_ok(a: dict) -> bool:
    """Thiếu อำเภอ nhưng có ตำบล + จังหวัด + mã bưu điện 5 số → thử tự tra."""
    return bool(str(a.get("subdistrict") or "").strip() and str(a.get("province") or "").strip()
                and re.fullmatch(r"\d{5}", str(a.get("postcode") or "").strip()))


# Review 16/12 (anh duyệt mục 4.6): khách chỉ chọn size, bot nói thêm "ต้องผลิตก่อน 10–15 วัน" (luật 23/11: chỉ nói
# ngày giao khi khách hỏi)
_UNASKED_DAYS = re.compile(r"ต้องผลิต|ผลิต(?:ก่อน|ใหม่|เพิ่ม)|\d+\s*[-–~]\s*\d+\s*วัน|พร้อมส่ง")
_ASKS_DELIVERY = re.compile(r"กี่วัน|เมื่อไ|วันไหน|ทัน|ด่วน|ถึง(?:ไหม|มั้ย|มั๊ย|กี่|เมื่อ|วัน|ช้า)|นาน|ส่ง(?:ได้)?(?:วัน|เมื่อ|เลย|ไว|เร็ว)"
                            r"|ได้รับ|ได้ของ|ของถึง|(?<!ไ)รอ|ช้า|เร็ว|ไว|พร้อมส่ง|ผลิต|สต[็ๆ]?อก|มี(?:ของ|สินค้า)?(?:ไหม|มั้ย|มั๊ย|มัย|ไม(?!่))"
                            r"|หมด|ก่อนวัน|ภายในวัน|ตอนไหน|จะได้|ถึง|วัน(?:ได้|ถึง)|มี[^|]{0,24}?(?:ไหม|มั้ย|มั๊ย|มัย|ไม(?!่))"
                            r"|days?|when|deliver|arrive|ship|stock|urgent", re.I)


_CONFIRM_TOTAL = re.compile(r"(?:ยอด|รวม|total)[^\d\n]{0,20}?(\d{1,2},\d{3}|\d{3,5})\s*(?:บาท|฿|baht)", re.I)


def reply_problem(ctx: ToolContext, text: str, calls: list[dict], hw_asked: int) -> str | None:
    """Câu trả lời cần AI soạn lại (1 lần): khách cũ trả giá mà chưa tính giá giảm; hỏi chiều cao cân nặng lần thứ 3."""
    if ctx.order_done:
        # Review 16/12 (anh duyệt mục 4.3): đơn POS 1,500 mà tin xác nhận ghi "ยอดรวม 1,698" → tổng phải đúng tổng đơn
        total = next((a.get("total_baht") for a in reversed(ctx.actions) if a.get("type") == "create_order"), None)
        said = [int(x.replace(",", "")) for x in _CONFIRM_TOTAL.findall(text or "")]
        if total and said and all(x != round(float(total)) for x in said):
            return (f"STOP: the order was created with a total of {float(total):,.0f} baht (create_order total_baht). "
                    "Rewrite the confirmation with exactly that total and do not mention any other total or price.")
        return None
    if ctx.handed_off:
        return None
    if must_offer_discount(ctx) and not any(c["tool"] == "quote_price" and (
            (c["output"] or {}).get("discount_baht") or (c["output"] or {}).get("new_customer_perk_baht")) for c in calls):
        return ("STOP: this customer objects to the price and the shop's special offer is allowed now. Call quote_price for the cart "
                "they mean (1 piece if no quantity was given) with customer_offer_baht if they named a price, then "
                "write the reply offering exactly that total. Do not refuse and do not ask what feels expensive.")
    if (ctx.voucher and mentions_voucher(ctx.latest_texts) and re.search(r"\d\s*(?:บาท|฿)", text)
            and not any(c["tool"] == "quote_price" for c in calls)):
        return ("STOP: the staff's 30-baht + free-shipping offer applies to this customer. Call quote_price for the cart "
                "they mean (1 piece if no quantity was given) and write the reply with exactly that total.")
    if _HOUSE_ASK.search(text or "") and any(_HOUSE_ASK.search(t) for who, t in (ctx.chat or [])[-12:] if who == "page"):
        return ("STOP: you already asked for the house number once. Do not ask again. A room number (ห้อง 13), a resort, "
                "condo, company, shop or village name in the address is enough. Call create_order now with the address "
                "exactly as the customer gave it (if there is really no number, address_detail starts with "
                "\"ไม่มีเลขที่\" followed by what they wrote).")
    if (hw_asked >= MAX_HW_ASKS and asks_height_weight(text)
            and not re.search(r"\d{2,3}", " ".join(ctx.latest_texts or []))):
        return ("STOP: you already asked for measurements (height/weight/waist) twice without an answer. Write the reply "
                "again without asking for height, weight, waist or size: answer the customer's message, give the price (with shipping) from the tools "
                "and one other concrete next step (the color, or how many pieces).")
    if (ctx.latest_texts is not None and _UNASKED_DAYS.search(text or "")
            and not any(_ASKS_DELIVERY.search(re.sub(r"\s+", "", t or "")) for t in ctx.customer_texts[-8:])):
        return ("STOP: the customer did not ask about delivery time, stock or a deadline. Rewrite the reply without "
                "any delivery days, dates, \"ต้องผลิต\" or \"พร้อมส่ง\"; keep everything else.")
    return None


def allowed_discount(ctx: ToolContext) -> int:
    """Mức giảm cao nhất lượt này. Chủ shop 24/11: chỉ giảm khi khách chê giá ở tin mới nhất (trước đó bot tự lấy mức
    giảm cả khi khách mới hỏi giá); mức đã báo khách thì giữ. Không nhảy thẳng lên mức 2.
    Khách mới chỉ có mức 1 (miễn ship / giảm 50 baht, chủ shop 9/12)."""
    top = 2 if ctx.customer_type == "cu" else 1
    if ctx.latest_texts is None:
        return top
    granted = max((int(g.get("discount_level") or 0) for g in ctx.granted_discounts), default=0)
    return min(top, granted + 1) if objecting(ctx) else min(top, granted)


def _told_total(ctx: ToolContext, items: list[dict]) -> float | None:
    """Số tiền bot đã báo khách cho ĐÚNG giỏ hàng này (mới nhất). Review 17/12 (anh duyệt mục 4.1, RING NU): hôm qua
    khách mới được báo 2 cái 1,049; hôm nay hệ thống tính là khách cũ → mức giảm thành 15% → đơn lên 934."""
    cart = sorted((i["ma_sp"], int(i["qty"])) for i in items)
    for g in ctx.granted_discounts:
        if g.get("total") and sorted((ln["ma_sp"], int(ln["qty"])) for ln in g.get("lines") or []) == cart:
            return float(g["total"])
    return None


def _customer_offer(ctx: ToolContext, items: list[dict], raw) -> float | None:
    """Giá khách tự nêu: con số phải có thật trong tin khách. AI quên thì lấy lại giá đã chốt cho đúng giỏ hàng này."""
    try:
        offer = float(raw or 0)
    except (TypeError, ValueError):
        offer = 0
    text = " ".join(ctx.customer_texts).replace(",", "")
    if offer > 0 and re.search(rf"(?<!\d){offer:.0f}(?!\d)", text):
        return offer
    cart = sorted((i["ma_sp"], int(i["qty"])) for i in items)
    for g in ctx.granted_discounts:
        if sorted((ln["ma_sp"], int(ln["qty"])) for ln in g.get("lines") or []) == cart:
            return float(g["total"]) if g.get("by_offer") else None
    # AI quên giá khách nêu từ hôm trước (ROVEX 24/11: "2 ตัว 1000", hôm sau bot giảm còn 879) → tự tìm "n ตัว giá"
    qty = sum(int(i["qty"]) for i in items)
    for t in reversed(ctx.customer_texts):
        t = re.sub(r"(?<=\d),(?=\d{3})", "", t or "")
        for pat in (r"(?<!\d)(\d)\s*(?:ตัว|ชิ้น)\D{0,12}?(\d{3,4})(?!\d)", r"(?<!\d)(?P<p>\d{3,4})\s+(?P<n>\d)\s*(?:ตัว|ชิ้น)"):
            for m in re.finditer(pat, t):
                n, price = (m.group("n"), m.group("p")) if "p" in m.groupdict() else m.groups()
                if int(n) == qty:
                    return float(price)
    return None


_EACH_DESIGN = re.compile(r"(?:ลาย|แบบ|รุ่น)ละ\d?\s*(?:1|หนึ่ง|อัน|ตัว)|อย่างละ(?:ลาย|แบบ)")


def wants_each_design(texts: list[str]) -> bool:
    """"ลายละ 1 ตัว": khách mua nhiều MẪU, mỗi mẫu 1 cái (Don uni 24/11: bot hiểu thành 1 áo)."""
    return bool(_EACH_DESIGN.search(re.sub(r"\s+", "", " ".join(texts or []))))


# Đã chuyển sale vì khách muốn mẫu khác / nhiều mẫu / đổi số lượng → sau đó bot không tự lên đơn thiếu (Don uni 24/11)
_DESIGN_HANDOFF = re.compile(r"mẫu chưa có|Khách gửi mã (?!TEST)|ลายละ|แบบละ|เปลี่ยนจำนวน|ไม่พบ(?:ใน|แบบ|สินค้า)|แคตตาล็อก"
                             r"|ไม่ตรงกับ(?:สินค้า|แบบ|ลาย|SM|AP|AK|AN|PL)|(?:แบบ|ลาย|สินค้า)ที่?(?:ยัง)?ไม่มีใน(?:ระบบ|รายการ)")


def _handoff_design(ctx: ToolContext, a: dict, phone: str) -> dict:
    why = next(r for r in ctx.earlier_handoffs if _DESIGN_HANDOFF.search(r))
    new = ", ".join(f"{i['code']} {i['color']} {i['size']} x{i['qty']}" for i in a["items"])
    note = (f"Salebot: trước đó đã chuyển sale vì mẫu/số lượng ({why[:150]}). Bot chưa lên đơn, sale xác nhận đủ mẫu rồi "
            f"lên: {new} | {a['customer_name']} {phone}, {a['address_detail']} {a.get('delivery_note') or ''} "
            f"ต.{a['subdistrict']} อ.{a['district']} จ.{a['province']} {a.get('postcode') or ''}")
    ctx.handed_off = True
    add, _ = rules.tags_for("handoff", ctx.customer_type)
    ctx.actions.append({"type": "handoff", "reason": note, "add": add, "notify_customer": True, "note": note,
                        "title": "👕 KHÁCH ĐẶT NHIỀU MẪU – SALE LÊN ĐƠN"})
    return {"ok": False, "error": "handed_to_sale",
            "instruction": "The order was NOT created; it was handed to a salesperson. Tell the customer in one short "
                           "sentence that you received all the details and the admin will check and confirm the "
                           "order. Do NOT say the order is placed. Call no more tools."}


ADOPT_MINUTES = 30


async def _own_lost_order(ctx: ToolContext, phone: str, signature: list[str]) -> dict | None:
    """Đơn chính bot vừa tạo trong hội thoại này mà chưa ghi nhận được (POS trả lời chậm, máy chủ khởi động lại):
    đúng hội thoại, đúng hàng, trong 30 phút → dùng lại đơn đó, không lên đơn lần 2, không coi là đơn cũ (10/12)."""
    from datetime import datetime, timedelta, timezone
    try:
        old = await ctx.pos.undelivered_orders(phone)
    except Exception:
        return None
    since = (datetime.now(timezone.utc) - timedelta(minutes=ADOPT_MINUTES)).isoformat()[:19]
    known = {str(i) for i in ctx.bot_order_ids}
    for o in old:
        if (o.get("conversation_id") == ctx.conv_id and str(o["id"]) not in known and o["at"] >= since
                and str(o.get("note") or "").startswith("Salebot |") and o.get("skus") == signature
                and o.get("status") in ("mới", "đã xác nhận", "chờ hàng")):
            return {"success": True, "data": {"id": o["id"]}}
    return None


async def _undelivered(ctx: ToolContext, phone: str) -> list[dict]:
    """Đơn cũ khách chưa nhận. Bỏ qua đơn chính bot vừa tạo trong hội thoại này (khách mua thêm). POS lỗi → không chặn."""
    from datetime import datetime, timedelta, timezone
    try:
        old = await ctx.pos.undelivered_orders(phone)
    except Exception:
        return []
    day_ago = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()[:19]
    old = [o for o in old if o.get("jl", True)]   # 3/12: đơn chưa nhận ở kho khác (không phải JL) không chặn
    return [o for o in old if not (ctx.previous_orders and o["conversation_id"] == ctx.conv_id and o["at"] >= day_ago)]


_RETURNED = ("đang hoàn", "đã hoàn")


def old_order_blocks(old: list[dict], signature: list[str]) -> bool:
    """Khách còn đơn chưa nhận: có phải chuyển sale không (chủ shop 24/11, nới lỏng 17/12 – Master Sale #7)?
    Chuyển sale khi: từng hoàn hàng (đang/đã hoàn), còn từ 2 đơn chưa nhận, không rõ món đơn cũ, hoặc trùng món
    (cùng mã-màu-size). Còn lại (1 đơn đang xử lý, món khác) → bot vẫn lên đơn mới và báo Telegram."""
    if len(old) >= 2 or any(o.get("status") in _RETURNED or not o.get("skus") for o in old):
        return True
    new = {x.rsplit("x", 1)[0] for x in signature}
    return any(x.rsplit("x", 1)[0] in new for o in old for x in o["skus"])


def _old_summary(old: list[dict]) -> str:
    return "; ".join(f"#{o['id']} ({o['date']}, {o['status']}, {o['cod_baht']:g}฿, {o['items']})" for o in old[:6])


def _handoff_undelivered(ctx: ToolContext, a: dict, phone: str, old: list[dict]) -> dict:
    """Chủ shop 24/11: khách còn đơn chưa nhận → bot không tự lên đơn, ghi chú hội thoại và chuyển sale."""
    olds = _old_summary(old)
    new = ", ".join(f"{i['code']} {i['color']} {i['size']} x{i['qty']}" for i in a["items"])
    note = (f"Salebot: khách {phone} còn {len(old)} đơn CHƯA NHẬN: {olds}. Đơn mới chưa lên: {new} | "
            f"{a['customer_name']} {phone}, {a['address_detail']} {a.get('delivery_note') or ''} ต.{a['subdistrict']} "
            f"อ.{a['district']} จ.{a['province']} {a.get('postcode') or ''}")
    ctx.handed_off = True
    add, _ = rules.tags_for("handoff", ctx.customer_type)
    ctx.actions.append({"type": "handoff", "reason": note, "add": add, "notify_customer": True, "note": note})
    return {"ok": False, "error": "handed_to_sale",
            "instruction": "The order was NOT created; it was handed to a salesperson. Tell the customer in one short "
                           "sentence that you received all the details and the admin will check and confirm the "
                           "order. Do NOT say the order is placed. Do NOT mention earlier orders. Call no more tools."}


def _handoff_no_price(ctx: ToolContext, a: dict, phone: str, codes: list[str]) -> dict:
    new = ", ".join(f"{i['code']} {i['color']} {i['size']} x{i['qty']}" for i in a["items"])
    note = (f"Salebot: ĐƠN CHƯA TẠO vì POS đang để giá 0 cho {', '.join(codes)} (sửa giá bán trên POS). Đơn cần lên: {new} | "
            f"{a['customer_name']} {phone}, {a['address_detail']} {a.get('delivery_note') or ''} ต.{a['subdistrict']} "
            f"อ.{a['district']} จ.{a['province']} {a.get('postcode') or ''}")
    ctx.handed_off = True
    add, _ = rules.tags_for("handoff", ctx.customer_type)
    ctx.actions.append({"type": "handoff", "reason": note, "add": add, "notify_customer": True, "note": note,
                        "title": "💰 POS CHƯA CÓ GIÁ – SALE LÊN ĐƠN"})
    return {"ok": False, "error": "handed_to_sale",
            "instruction": "The order was NOT created; it was handed to a salesperson. Tell the customer in one short "
                           "sentence that you received all the details and the admin will check and confirm the "
                           "order. Do NOT say the order is placed. Call no more tools."}


def _matches_staff_price(total: float, nums: list[int], ship_fee: float = 0) -> bool:
    """Tổng bot tính khớp giá sale đã nhắn: bằng 1 số, tổng các số ("1150 + 50"), hoặc giá sale báo CHƯA gồm ship
    + phí ship (review 12/12: sale báo 850, bot tính 850 + 50 = 900 rồi không lên đơn)."""
    return (any(abs(total - n) < 1 or abs(total - n - (ship_fee or 0)) < 1 for n in nums)
            or abs(total - sum(nums)) < 1)


def _handoff_staff_price(ctx: ToolContext, a: dict, phone: str, total: float) -> dict:
    new = ", ".join(f"{i['code']} {i['color']} {i['size']} x{i['qty']}" for i in a["items"])
    staff = " / ".join(f"{n:g}" for n in ctx.staff_prices)
    note = (f"Salebot: ĐƠN CHƯA TẠO vì sale đã báo khách giá {staff}฿, bot tính {total:g}฿ → sale lên đơn đúng giá "
            f"đã báo. Đơn cần lên: {new} | {a['customer_name']} {phone}, {a['address_detail']} "
            f"{a.get('delivery_note') or ''} ต.{a['subdistrict']} อ.{a['district']} จ.{a['province']} "
            f"{a.get('postcode') or ''}")
    ctx.handed_off = True
    add, _ = rules.tags_for("handoff", ctx.customer_type)
    ctx.actions.append({"type": "handoff", "reason": note, "add": add, "notify_customer": True, "note": note,
                        "title": "💰 SALE ĐÃ BÁO GIÁ KHÁC – SALE LÊN ĐƠN"})
    return {"ok": False, "error": "handed_to_sale",
            "instruction": "The order was NOT created; it was handed to a salesperson. Tell the customer in one short "
                           "sentence that you received all the details and the admin will check and confirm the "
                           "order. Do NOT say the order is placed and do not mention any price. Call no more tools."}


class ToolError(Exception):
    pass


def dumps(d) -> str:
    return json.dumps(d, ensure_ascii=False, default=str)
