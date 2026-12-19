"""Tính giá bằng code — AI không bao giờ tự tính tiền.

Quy tắc (kế hoạch mục 7.2 + chủ dự án):
- Combo theo số lượng lấy từ tab KHUYEN_MAI; chọn cách ghép combo rẻ nhất cho khách.
- Freeship khi số lượng đạt mức combo có freeship (của mã đó hoặc dòng "*").
- Khách MỚI (nhắn trong ngày): không giảm %. Chê đắt / đòi miễn ship (chủ shop 9/12) → ưu đãi 1 lần: đơn còn
  phí ship thì miễn ship; giá đã miễn ship thì giảm 50 baht. Mức 2 không thêm gì.
- Khách CŨ (nhắn từ ngày trước): mức 1 / mức 2 theo tab GIAM_GIA (chủ shop 9/12: 15% rồi 20%),
  giảm trên giá sau combo, vẫn giữ freeship.
- Ưu đãi trong tin sale (voucher): giảm 30 baht mỗi đơn + miễn ship, không cộng với giảm %, lấy mức lợi hơn cho khách.
- Tiền làm tròn tới 1 baht (chưa chốt làm tròn 10 baht).
"""
from dataclasses import dataclass, field
from datetime import date

from app.data.catalog import Catalog


def _f(v, default=None):
    try:
        s = str(v).replace(",", ".").strip()
        return float(s) if s else default
    except (TypeError, ValueError):
        return default


def _active(row: dict, customer_type: str, today: date) -> bool:
    ap = str(row.get("ap_dung_cho", "tat_ca")).strip() or "tat_ca"
    if ap not in ("tat_ca", customer_type):
        return False
    for key, cmp in (("hieu_luc_tu", lambda d: d <= today), ("hieu_luc_den", lambda d: d >= today)):
        s = str(row.get(key, "")).strip()
        if s:
            try:
                if not cmp(date.fromisoformat(s[:10])):
                    return False
            except ValueError:
                pass
    return True


VOUCHER_BAHT = 30
NEW_CUSTOMER_OFF_BAHT = 50   # khách mới chê giá mà đơn đã miễn ship


@dataclass
class Quote:
    lines: list[dict] = field(default_factory=list)
    subtotal: float = 0          # sau combo, trước giảm %
    discount_pct: int = 0
    discount: float = 0
    ship_fee: float = 0
    total: float = 0
    perk: float = 0              # phí ship được miễn nhờ ưu đãi khách mới
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"lines": self.lines, "subtotal_baht": self.subtotal, "discount_pct": self.discount_pct,
                "discount_baht": self.discount, "ship_fee_baht": self.ship_fee, "total_baht": self.total,
                "new_customer_perk_baht": self.perk, "notes": self.notes}


def best_combo_price(qty: int, unit_price: float, combos: dict[int, float]) -> float:
    """Giá thấp nhất cho `qty` cái khi ghép các combo {số_lượng: giá}; lẻ tính giá đơn."""
    best = [0.0] + [float("inf")] * qty
    options = {1: unit_price, **combos}
    for n in range(1, qty + 1):
        for k, price in options.items():
            if k <= n and best[n - k] + price < best[n]:
                best[n] = best[n - k] + price
    return best[qty]


def single_price(catalog: Catalog, p, pos_price, customer_type: str = "moi", today: date | None = None):
    """Giá 1 cái khách phải trả: dòng KHUYEN_MAI số lượng 1 của mã (đội chủ động chỉnh) được ưu tiên hơn giá POS."""
    today = today or date.today()
    for r in catalog.promo_rows(p):
        if str(r.get("ma_sp", "")).strip() != "*" and _active(r, customer_type, today):
            if int(_f(r.get("so_luong"), 0) or 0) == 1 and _f(r.get("gia_combo")):
                return _f(r.get("gia_combo"))
    return pos_price


def quote(catalog: Catalog, items: list[dict], unit_prices: dict[str, float], customer_type: str,
          discount_level: int = 0, today: date | None = None, customer_offer: float | None = None,
          voucher: bool = False) -> Quote:
    """items: [{ma_sp, qty}] ; unit_prices: {ma_sp: giá lẻ từ POS (baht)}.
    customer_offer: tổng tiền khách tự đề nghị; cao hơn giá sau giảm % thì chốt đúng giá khách nêu (chủ shop 24/11)."""
    today = today or date.today()
    q = Quote()
    free_ship = False
    ship_fees = []
    total_qty = sum(int(i["qty"]) for i in items)
    global_free_at = None

    for it in items:
        p = catalog.get(it["ma_sp"])
        if not p:
            raise ValueError(f"unknown_product:{it['ma_sp']}")
        qty = int(it["qty"])
        rows = [r for r in catalog.promo_rows(p) if _active(r, customer_type, today)]
        own = [r for r in rows if str(r.get("ma_sp", "")).strip() != "*"]
        combos: dict[int, float] = {}
        unit = unit_prices.get(p.ma_sp)
        for r in own:
            n, price = int(_f(r.get("so_luong"), 0) or 0), _f(r.get("gia_combo"))
            if n == 1 and price:
                unit = price  # giá lẻ theo Sheet được ưu tiên (đội chủ động chỉnh)
            elif n > 1 and price:
                combos[n] = price
        if unit is None:
            raise ValueError(f"no_price:{p.ma_sp}")
        line_total = best_combo_price(qty, unit, combos)
        q.lines.append({"ma_sp": p.ma_sp, "qty": qty, "unit_baht": unit, "line_baht": line_total})
        q.subtotal += line_total
        ship_fees.append(p.phi_ship)
        for r in rows:
            n = int(_f(r.get("so_luong"), 0) or 0)
            if str(r.get("freeship", "")).strip().upper() == "TRUE" and n:
                if str(r.get("ma_sp", "")).strip() == "*":
                    global_free_at = n if global_free_at is None else min(global_free_at, n)
                elif qty >= n:
                    free_ship = True

    # Combo nhóm: dòng KHUYEN_MAI có nhiều mã (vd "4S26JLAP1068,4W26JLAP1087") → cộng chung số lượng các mã đó
    groups: dict[frozenset, list[dict]] = {}
    for r in catalog.data.rows("KHUYEN_MAI"):
        codes = frozenset(c.strip().upper() for c in str(r.get("ma_sp", "")).split(",") if c.strip())
        if len(codes) > 1 and _active(r, customer_type, today) and catalog.for_page(r):
            groups.setdefault(codes, []).append(r)
    for codes, rows in groups.items():
        idx = [i for i, ln in enumerate(q.lines)
               if ln["ma_sp"] in codes or (catalog.get(ln["ma_sp"]) and catalog.get(ln["ma_sp"]).short in codes)]
        qty = sum(q.lines[i]["qty"] for i in idx)
        if qty < 2:
            continue
        combos = {int(_f(r.get("so_luong"), 0) or 0): _f(r.get("gia_combo")) for r in rows}
        combos = {n: p for n, p in combos.items() if n > 1 and p}
        unit = max(q.lines[i]["unit_baht"] for i in idx)
        pooled = best_combo_price(qty, unit, combos)
        current = sum(q.lines[i]["line_baht"] for i in idx)
        if pooled < current:
            left = pooled
            for k, i in enumerate(idx):  # chia lại tiền theo tỉ lệ để tổng dòng đúng bằng giá combo
                share = left if k == len(idx) - 1 else round(pooled * q.lines[i]["line_baht"] / current)
                q.lines[i]["line_baht"] = share
                left -= share
            q.subtotal += pooled - current
        if any(str(r.get("freeship", "")).strip().upper() == "TRUE" and qty >= int(_f(r.get("so_luong"), 0) or 0) > 0
               for r in rows):
            free_ship = True

    if global_free_at is not None and total_qty >= global_free_at:
        free_ship = True
    q.ship_fee = 0 if free_ship else (max(ship_fees) if ship_fees else 0)
    if free_ship:
        q.notes.append("free_shipping")

    if customer_type == "cu" and discount_level > 0:
        rule = catalog.data.discount_rule("cu")
        lvl1, lvl_max = int(_f(rule.get("muc_1"), 0) or 0), int(_f(rule.get("muc_toi_da"), 0) or 0)
        q.discount_pct = lvl1 if discount_level == 1 else lvl_max
    q.discount = round(q.subtotal * q.discount_pct / 100)
    if customer_type != "cu" and discount_level > 0:
        q.notes.append("new_customer_no_percent_discount")
        if q.ship_fee:
            q.perk, q.ship_fee = q.ship_fee, 0
            q.notes += ["free_shipping", "new_customer_offer_free_shipping"]
        else:
            q.discount = min(NEW_CUSTOMER_OFF_BAHT, q.subtotal)
            q.notes.append("new_customer_offer_50_baht_off")
    q.subtotal = round(q.subtotal)
    q.total = q.subtotal - q.discount + q.ship_fee
    full = q.subtotal + q.ship_fee
    if q.discount and customer_offer and q.total < customer_offer < full:
        q.total = round(customer_offer)
        q.discount = full - q.total
        q.discount_pct = round(q.discount * 100 / q.subtotal) if q.subtotal else 0
        q.notes.append("price_the_customer_proposed")
    if voucher and q.subtotal - VOUCHER_BAHT <= q.total:
        q.discount_pct, q.discount, q.ship_fee, q.perk = 0, VOUCHER_BAHT, 0, 0
        q.total = q.subtotal - VOUCHER_BAHT
        q.notes = [n for n in q.notes if n not in ("price_the_customer_proposed", "free_shipping",
                                                   "new_customer_offer_free_shipping", "new_customer_offer_50_baht_off")]
        q.notes += ["free_shipping", "voucher_30_baht_and_free_shipping"]
    return q
