"""Pancake POS: biến thể + tồn kho (cả 2 shop), địa chỉ Thái, tạo đơn.

Lưu ý: POS lưu tiền THB nhân 100 (850 baht = 85000). Mọi hàm ở đây trả/nhận BAHT thường,
việc nhân/chia 100 chỉ nằm trong file này.
"""
import asyncio
import difflib
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from app import config

THB_FACTOR = 100
_TOTAL_WAIT = 2
_CACHE_TTL = 120


@dataclass
class Variant:
    sku: str             # 4S26JLPL727-BU-M
    pos_id: str          # id biến thể bên shop chính POS_VN (dùng khi tạo đơn)
    color: str
    size: str
    price: float         # baht
    stock_vn: int        # tổng tồn dương ở mọi kho shop chính POS_VN (kho Việt)
    stock_th: int        # tổng tồn dương ở mọi kho shop kho Thái POS_TH


def _positive_stock(v: dict) -> int:
    whs = v.get("variations_warehouses") or []
    if whs:
        return sum(max(int(w.get("remain_quantity") or 0), 0) for w in whs)
    return max(int(v.get("remain_quantity") or 0), 0)


def _fields(v: dict) -> dict:
    return {str(f.get("name", "")).upper(): str(f.get("value", "")) for f in v.get("fields") or []}


def _color_size(v: dict) -> tuple[str, str]:
    f = _fields(v)
    color = f.get("MÀU") or f.get("MAU") or f.get("COLOR") or ""
    size = f.get("SIZE") or ""
    if not (color and size):  # dự phòng: đọc từ mã 4S26JLPL727-BU-M
        parts = str(v.get("display_id", "")).split("-")
        if len(parts) >= 3:
            color, size = color or parts[-2], size or parts[-1]
    return color.upper(), size.upper()


# Chỉ đơn chưa nhận của kho mình mới chặn lên đơn mới; đơn kho khác → bot lên đơn luôn. Cấu hình trong .env.
from app.config import OWN_BRAND, OWN_WAREHOUSE_ID as OWN_WAREHOUSE, OWN_WAREHOUSE_NAME
_BRAND = re.compile(r"^\d[A-Z]\d{2}([A-Z]{2})")         # 4S26JLSM1589-BR-L → JL


def is_own_warehouse(order: dict, codes: list[str]) -> bool:
    """Đơn thuộc kho mình: id/tên kho khớp cấu hình, hoặc mã hàng mang mã OWN_BRAND. Không rõ gì → coi là kho mình (an toàn: chuyển sale)."""
    wh = str(order.get("warehouse_id") or "")
    name = str((order.get("warehouse_info") or {}).get("name") or "").upper()
    if (OWN_WAREHOUSE and wh == OWN_WAREHOUSE) or (OWN_WAREHOUSE_NAME and name == OWN_WAREHOUSE_NAME):
        return True
    brands = {m.group(1) for c in codes if (m := _BRAND.match(c))}
    if brands and OWN_BRAND:
        return OWN_BRAND in brands
    return not (wh or name)


class PosClient:
    def __init__(self, http: httpx.AsyncClient | None = None):
        self.http = http or httpx.AsyncClient(timeout=30)
        self._cache: dict[str, tuple[float, list[Variant]]] = {}
        self._geo: dict[str, tuple[float, list]] = {}

    async def _get(self, shop_id: str, key: str, path: str, params: dict) -> dict:
        r = await self.http.get(f"{config.POS_BASE}/shops/{shop_id}{path}", params={"api_key": key, **params})
        r.raise_for_status()
        return r.json()

    async def _search(self, shop_id: str, key: str, ma_sp: str) -> list[dict]:
        d = await self._get(shop_id, key, "/products/variations", {"search": ma_sp, "page_size": 200})
        prefix = ma_sp.upper() + "-"
        return [v for v in d.get("data", []) if str(v.get("display_id", "")).upper().startswith(prefix)]

    async def variants(self, ma_sp: str) -> list[Variant]:
        """Biến thể bán được (có ở shop chính POS_VN), kèm tồn kho Việt + Thái. Cache 2 phút."""
        hit = self._cache.get(ma_sp)
        if hit and time.time() - hit[0] < _CACHE_TTL:
            return hit[1]
        vn = await self._search(config.POS_VN_SHOP_ID, config.POS_VN_API_KEY, ma_sp)
        th = await self._search(config.POS_TH_SHOP_ID, config.POS_TH_API_KEY, ma_sp)
        th_stock = {str(v.get("display_id", "")).upper(): _positive_stock(v) for v in th}
        out = []
        for v in vn:
            sku = str(v.get("display_id", "")).upper()
            color, size = _color_size(v)
            out.append(Variant(sku=sku, pos_id=str(v.get("id")), color=color, size=size,
                               price=(v.get("retail_price") or 0) / THB_FACTOR,
                               stock_vn=_positive_stock(v), stock_th=th_stock.get(sku, 0)))
        self._cache[ma_sp] = (time.time(), out)
        return out

    async def find_products(self, code: str) -> list[dict]:
        """Sản phẩm shop chính POS_VN khớp mã khách gõ (đầy đủ "3W26JLSM2377" hoặc ngắn "SM2377"), cho trang khai báo:
        [{ma_sp, note, colors, sizes, price}] — note là "mô tả sản phẩm" (note_product) trên POS."""
        code = re.sub(r"[\s-]", "", str(code or "")).upper()
        d = await self._get(config.POS_VN_SHOP_ID, config.POS_VN_API_KEY, "/products/variations",
                            {"search": code, "page_size": 200})
        out: dict[str, dict] = {}
        for v in d.get("data", []):
            prod = v.get("product") or {}
            sku = str(v.get("display_id", "")).upper()
            ma = str(prod.get("display_id") or prod.get("custom_id") or sku.split("-")[0]).upper()
            if not ma or not sku.startswith(ma + "-"):
                continue
            e = out.setdefault(ma, {"ma_sp": ma, "note": str(prod.get("note_product") or "").strip(),
                                    "colors": [], "sizes": [], "price": (v.get("retail_price") or 0) / THB_FACTOR})
            color, size = _color_size(v)
            if color and color not in e["colors"]:
                e["colors"].append(color)
            if size and size not in e["sizes"]:
                e["sizes"].append(size)
        return list(out.values())

    # ---- Địa chỉ Thái (geo) ----
    async def _geo_list(self, path: str, params: dict) -> list:
        k = path + str(sorted(params.items()))
        hit = self._geo.get(k)
        if hit and time.time() - hit[0] < 86400:
            return hit[1]
        r = await self.http.get(f"{config.POS_BASE}/geo/{path}", params={"api_key": config.POS_VN_API_KEY, **params})
        r.raise_for_status()
        data = r.json().get("data", [])
        self._geo[k] = (time.time(), data)
        return data

    async def resolve_address(self, province: str, district: str, commune: str, postcode: str) -> dict:
        """Khớp จังหวัด/อำเภอ/ตำบล với dữ liệu POS. Trả ids + lỗi (nếu có).
        Tên อำเภอ/ตำบล đọc sai 1–2 chữ từ ảnh (review 24/11: "ชามทะเลสอ" thay vì "ขามทะเลสอ") → chọn tên gần
        giống nhất, nhưng CHỈ khi xã + mã bưu điện khớp đúng (để không khớp nhầm). Khách không ghi mã bưu điện: tự lấy mã
        của xã (xã có nhiều mã → several_postcodes); tên xã sai 1 chữ chỉ nhận khi huyện khớp đúng và chỉ 1 xã gần giống."""
        commune = _thai_numbers(commune)
        prov = _match(await self._geo_list("provinces", {"country_code": "66"}), _province(province))
        if not prov:
            return {"ok": False, "error": "province_not_found"}
        districts = await self._geo_list("districts", {"province_id": prov["id"]})

        async def communes(d):
            return await self._geo_list("communes", {"province_id": prov["id"], "district_id": d["id"]})

        cands = _district_candidates(districts, district, prov)
        if cands:
            # Tên khớp nhiều huyện (review 24/11: "เมือง" → เมืองจันทร์ thay vì เมืองศรีสะเกษ): lấy huyện có đúng
            # xã + đúng mã bưu điện; không có thì huyện đầu tiên có xã đó (mã bưu điện báo lỗi ở dưới).
            hits, unsure = [], []
            for d in cands:
                coms = _match_all(await communes(d), commune)
                if len(coms) > 1 and _norm(commune) not in {x for c in coms for x in _names(c)}:
                    # Review 28/11: "บางนา" khớp cả บางนาเหนือ và บางนาใต้ → không đoán (anh duyệt 1/12: hỏi lại khách)
                    sure = [c for c in coms if postcode and str(postcode) in _codes(c, d)]
                    if len(sure) != 1:
                        unsure += [str(c.get("name", "")).split("/")[0].strip() for c in coms]
                        continue
                    coms = sure
                com = (coms[0] if coms else None) or _close_with_postcode(await communes(d), commune, postcode, d)
                if com:
                    hits.append((d, com))
            if not hits and not unsure:
                # Chủ shop 10/12: ตำบล sai chính tả 1–2 chữ ("สะแคง" → สะเตง), đúng huyện + đúng mã bưu điện
                near = [(d, c) for d in cands for c in _misspelled(await communes(d), commune, postcode, d)]
                hits = near if len(near) == 1 else []
            if not hits and unsure:
                return {"ok": False, "error": "several_subdistricts", "options": list(dict.fromkeys(unsure))[:6]}
            if not hits:
                one = [(d, c) for d in cands for c in _only_close(await communes(d), commune)] if not postcode else []
                if len(one) != 1:
                    return {"ok": False, "error": "subdistrict_not_found"}
                hits = one
            dist, com = next(((d, c) for d, c in hits if postcode and str(postcode) in _codes(c, d)), hits[0])
        else:
            found = []
            # Review 16/12 (anh duyệt mục 4.5, Lilia): "หนองไฮ มหาสารคาม 44120" không ghi อำเภอ → xét mọi huyện của
            # tỉnh, chỉ nhận khi đúng 1 xã khớp ĐÚNG tên + đúng mã bưu điện
            blank = not _norm(district or "")
            for d in (districts if blank and postcode else _closest(districts, district)):
                if blank:
                    com = _match(await communes(d), commune)
                else:
                    com = _match(await communes(d), commune) or _close_with_postcode(await communes(d), commune,
                                                                                     postcode, d)
                if com and postcode and str(postcode) in _codes(com, d):
                    found.append((d, com))
            if len(found) != 1:
                return {"ok": False, "error": "district_not_found", "province_id": prov["id"]}
            dist, com = found[0]
        codes = _codes(com, dist)
        if not postcode and not codes:
            return {"ok": False, "error": "postcode_unknown"}
        if not postcode and len(codes) > 1:
            return {"ok": False, "error": "several_postcodes", "expected": codes}
        corrected = None
        if postcode and codes and str(postcode) not in codes:
            # Review 26/11 (Mango): khách gõ 41540, xã/huyện/tỉnh đúng → chỉ 1 mã 45140. Chủ duyệt: tự dùng mã đúng
            # khi xã khớp đúng tên, chỉ 1 huyện có xã đó, xã chỉ có 1 mã và mã khách gõ sai tối đa 2 chữ số.
            if (cands and len(hits) == 1 and len(codes) == 1 and _norm(commune) in _names(com)
                    and sum(x != y for x, y in zip(str(postcode), codes[0])) <= 2):
                corrected = {"from": str(postcode), "to": codes[0]}
                postcode = codes[0]
            else:
                return {"ok": False, "error": "postcode_mismatch", "expected": codes}
        out = {"ok": True, "province_id": prov["id"], "district_id": dist["id"], "commune_id": com["id"],
               "postcode": str(postcode or (codes[0] if codes else "")),
               "matched": {"district": dist.get("name"), "subdistrict": com.get("name")}}
        if corrected:
            out["postcode_corrected"] = corrected
        return out

    async def create_order(self, payload: dict) -> dict:
        r = await self.http.post(f"{config.POS_BASE}/shops/{config.POS_VN_SHOP_ID}/orders",
                                 params={"api_key": config.POS_VN_API_KEY}, json=payload)
        r.raise_for_status()
        return r.json()

    async def undelivered_orders(self, phone: str, days: int = 90) -> list[dict]:
        """Đơn của số điện thoại (0xxxxxxxxx) khách CHƯA NHẬN trong `days` ngày (gồm đơn đang hoàn / đã hoàn)."""
        nine = phone[-9:]
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()[:19]
        found = {}
        for q in ("0" + nine, "+66" + nine):
            r = await self.http.get(f"{config.POS_BASE}/shops/{config.POS_VN_SHOP_ID}/orders",
                                    params={"api_key": config.POS_VN_API_KEY, "search": q, "page_size": 30})
            r.raise_for_status()
            for o in r.json().get("data") or []:
                digits = "".join(c for c in str(o.get("bill_phone_number") or "") if c.isdigit())
                if digits[-9:] == nine and o.get("status") in UNDELIVERED and str(o.get("inserted_at")) >= since:
                    codes = [str((i.get("variation_info") or {}).get("display_id") or "?") for i in o.get("items") or []]
                    found[o["id"]] = {"id": o["id"], "date": str(o["inserted_at"])[:10], "at": str(o["inserted_at"]),
                                      "status": UNDELIVERED[o["status"]], "cod_baht": (o.get("cod") or 0) / THB_FACTOR,
                                      "conversation_id": o.get("conversation_id"),
                                      "note": o.get("note"),
                                      "skus": sorted(f"{c}x{int(i.get('quantity') or 0)}"
                                                     for c, i in zip(codes, o.get("items") or [])),
                                      "items": ", ".join(codes), "jl": is_own_warehouse(o, codes)}
        return sorted(found.values(), key=lambda o: o["at"], reverse=True)

    async def get_order(self, order_id) -> dict:
        r = await self.http.get(f"{config.POS_BASE}/shops/{config.POS_VN_SHOP_ID}/orders/{order_id}",
                                params={"api_key": config.POS_VN_API_KEY})
        r.raise_for_status()
        d = r.json()
        return d.get("data") or d

    async def fix_total(self, order_id, total_baht: float) -> dict:
        """POS bỏ qua total_discount của đơn (24/11, đơn 570173 COD 2.800 thay vì 2.700): đọc lại COD, cao hơn giá
        đã báo thì trừ phần lệch vào từng dòng hàng. Trả {"ok", "cod_baht", "fixed"}. COD thấp hơn: không tự sửa."""
        await asyncio.sleep(_TOTAL_WAIT)  # chờ POS áp khuyến mãi riêng của nó, tránh trừ hai lần
        want = round(total_baht * THB_FACTOR)
        o = await self.get_order(order_id)
        cod = int(o["cod"])
        if cod <= want:
            return {"ok": cod == want, "cod_baht": cod / THB_FACTOR, "fixed": False}
        items = spread_discount(o.get("items") or [], cod - want)
        if items is None:
            return {"ok": False, "cod_baht": cod / THB_FACTOR, "fixed": False}
        r = await self.http.put(f"{config.POS_BASE}/shops/{config.POS_VN_SHOP_ID}/orders/{order_id}",
                                params={"api_key": config.POS_VN_API_KEY}, json={"items": items})
        r.raise_for_status()
        cod = int((await self.get_order(order_id))["cod"])
        return {"ok": cod == want, "cod_baht": cod / THB_FACTOR, "fixed": True}

    async def add_order_note(self, order_id, text: str) -> dict:
        """Thêm một dòng vào ghi chú đơn (giữ ghi chú cũ). Chỉ gửi trường note, như set_order_status chỉ gửi status."""
        o = await self.get_order(order_id)
        old = str(o.get("note") or "").strip()
        if text in old:
            return {"ok": True, "unchanged": True}
        r = await self.http.put(f"{config.POS_BASE}/shops/{config.POS_VN_SHOP_ID}/orders/{order_id}",
                                params={"api_key": config.POS_VN_API_KEY},
                                json={"note": f"{old} | {text}" if old else text})
        r.raise_for_status()
        d = r.json()
        if d.get("success") is False:
            raise RuntimeError(f"Ghi chú đơn lỗi: {str(d)[:200]}")
        return {"ok": True}

    async def add_order_tag(self, order_id, name: str) -> dict:
        """Gắn thẻ POS vào đơn theo tên (không phân biệt hoa/thường), giữ các thẻ đang có."""
        if not getattr(self, "_order_tags", None):
            d = await self._get(config.POS_VN_SHOP_ID, config.POS_VN_API_KEY, "/orders/tags", {})
            self._order_tags = {str(t.get("name") or "").strip().lower(): t["id"] for t in d.get("data") or [] if t}
        tag_id = self._order_tags.get(name.lower())
        if tag_id is None:
            self._order_tags = None   # thẻ vừa được tạo trên POS → lần sau đọc lại
            raise RuntimeError(f"POS không có thẻ '{name}'")
        ids = [t["id"] for t in (await self.get_order(order_id)).get("tags") or []]
        if tag_id in ids:
            return {"ok": True, "unchanged": True}
        r = await self.http.put(f"{config.POS_BASE}/shops/{config.POS_VN_SHOP_ID}/orders/{order_id}",
                                params={"api_key": config.POS_VN_API_KEY}, json={"tags": ids + [tag_id]})
        r.raise_for_status()
        d = r.json()
        if d.get("success") is False:
            raise RuntimeError(f"Gắn thẻ đơn lỗi: {str(d)[:200]}")
        return {"ok": True}

    async def set_order_status(self, order_id, status: int) -> dict:
        """Đổi trạng thái đơn (như bấm nút trên POS): 1 = Đã xác nhận, 11 = Chờ hàng."""
        r = await self.http.put(f"{config.POS_BASE}/shops/{config.POS_VN_SHOP_ID}/orders/{order_id}",
                                params={"api_key": config.POS_VN_API_KEY}, json={"status": status})
        r.raise_for_status()
        d = r.json()
        if d.get("success") is False:
            raise RuntimeError(f"Đổi trạng thái đơn lỗi: {str(d)[:200]}")
        return d


STATUS_CONFIRMED, STATUS_RESTOCKING = 1, 11
# Trạng thái POS mà khách chưa nhận hàng (3 = đã nhận, 6 = hủy, 7 = xóa thì không tính)
UNDELIVERED = {0: "mới", 1: "đã xác nhận", 2: "đang giao", 4: "đang hoàn", 5: "đã hoàn", 8: "đang đóng hàng",
               9: "chờ chuyển hàng", 11: "chờ hàng", 12: "chờ in", 13: "đã in", 17: "chờ xác nhận", 20: "đã đặt hàng"}


def spread_discount(items: list[dict], extra: int) -> list[dict] | None:
    """Chia thêm `extra` (đơn vị POS ×100) tiền giảm vào các dòng theo số cái; tiền lẻ dồn vào dòng chia hết được.
    None nếu không chia đúng được (vd 1 dòng 3 cái giảm 100฿) hoặc giảm quá giá hàng."""
    qty = [int(i["quantity"]) for i in items]
    if not qty or min(qty) < 1:
        return None
    each = [extra // sum(qty)] * len(qty)
    rest = extra - sum(e * q for e, q in zip(each, qty))
    for k in sorted(range(len(qty)), key=lambda k: qty[k]):
        if rest % qty[k] == 0:
            each[k] += rest // qty[k]
            rest = 0
            break
    if rest:
        return None
    out = []
    for i, q, e in zip(items, qty, each):
        disc = int(i.get("total_discount") or 0) + e * q
        price = int((i.get("variation_info") or {}).get("retail_price") or 0)
        if disc > price * q or disc % q:
            return None
        out.append({"id": i["id"], "variation_id": i["variation_id"], "product_id": i.get("product_id"), "quantity": q,
                    "discount_each_product": disc // q, "is_discount_percent": False, "total_discount": disc})
    return out


def _norm(s) -> str:
    return "".join(str(s or "").lower().split())


_BANGKOK = re.compile(r"กรุงเทพ.*|กทม\d*|bangkok.*|bkk\d*|krungthep.*")


def _province(name) -> str:
    """Mọi cách viết Bangkok ("กรุงเทพฯ", "กทม.", "Bangkok") → tên đầy đủ (review 25/11: 2 đơn phải lên tay)."""
    n = re.sub(r"^(?:จังหวัด|จ(?=กรุงเทพ|กทม))", "", re.sub(r"[ฯ.,()]", "", _norm(name)))
    return "กรุงเทพมหานคร" if _BANGKOK.fullmatch(n) else str(name or "")


def _names(it: dict) -> list[str]:
    return [x for x in [_norm(x) for x in str(it.get("name", "")).split("/")] + [_norm(it.get("name_en", ""))] if x]


def _match(items: list, name: str):
    """Khớp đúng tên trước, không có mới nhận tên chứa nhau (từ 3 ký tự)."""
    hits = _match_all(items, name)
    return hits[0] if hits else None


def _match_all(items: list, name: str) -> list:
    n = _norm(name)
    if not n:
        return []
    exact = [it for it in items if n in _names(it)]
    return exact or [it for it in items if len(n) >= 3 and any(n in x or x in n for x in _names(it))]


_PLAIN_MUEANG = {"เมือง", "อำเภอเมือง", "อ.เมือง", "อเมือง", "mueang", "muang"}


def _district_candidates(districts: list, name: str, prov: dict) -> list:
    """Các huyện có thể là huyện khách ghi, hợp nhất trước. "อำเภอเมือง" không kèm tên = huyện trung tâm tỉnh
    (เมือง + tên tỉnh) — không nhận tên chỉ chứa "เมือง" ở giữa (คูเมือง, ดอนเมือง)."""
    if _norm(name) not in _PLAIN_MUEANG:
        return _match_all(districts, name)
    capital = {"เมือง" + x for x in _names(prov)}
    muang = [d for d in districts if any(x.startswith("เมือง") for x in _names(d))]
    return sorted(muang, key=lambda d: not capital & set(_names(d)))


def _ratio(n: str, it: dict) -> float:
    return max((difflib.SequenceMatcher(None, n, x).ratio() for x in _names(it)), default=0.0)


def _closest(items: list, name: str, cutoff: float = 0.75) -> list:
    """Các mục có tên gần giống (đọc sai 1–2 chữ), gần nhất trước."""
    n = _norm(name)
    if len(n) < 3:
        return []
    scored = sorted(((_ratio(n, it), i) for i, it in enumerate(items)), reverse=True)
    return [items[i] for r, i in scored if r >= cutoff]


def _codes(com: dict, dist: dict) -> list[str]:
    return [str(x) for x in (com.get("postcode") or dist.get("postcode") or [])]


def _only_close(items: list, name: str) -> list:
    """Xã gần giống duy nhất (≥ 0.85 và cách xã giống thứ nhì ≥ 0.1), không cần mã bưu điện."""
    n = _norm(name)
    scored = sorted(((_ratio(n, it), i) for i, it in enumerate(items)), reverse=True)
    if len(n) < 4 or not scored or scored[0][0] < 0.85 or (len(scored) > 1 and scored[0][0] - scored[1][0] < 0.1):
        return []
    return [items[scored[0][1]]]


_TH_NUM = ["", "หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก", "เจ็ด", "แปด", "เก้า"]


def _thai_numbers(name: str) -> str:
    """"คลอง12" → "คลองสิบสอง": POS ghi số bằng chữ (review 9/12 S Zone, แขวงคลองสิบสอง หนองจอก)."""
    def word(m):
        n = int(m.group())
        if not 1 <= n <= 19:
            return m.group()
        return _TH_NUM[n] if n < 10 else "สิบ" + ("เอ็ด" if n == 11 else _TH_NUM[n - 10])
    return re.sub(r"(?<=[ก-๛])\s*\d+", lambda m: word(re.search(r"\d+", m.group())), str(name or ""))


def _distance(a: str, b: str) -> int:
    """Số chữ khác nhau giữa 2 tên (thêm / bớt / thay)."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1]


def _misspelled(items: list, name: str, postcode: str, dist: dict) -> list:
    """Xã mang đúng mã bưu điện, tên lệch tối đa 2 chữ (tên dưới 5 chữ: 1) và không có xã nào khác gần bằng."""
    n = _norm(name)
    if not postcode or len(n) < 4:
        return []
    scored = sorted(((min(_distance(n, x) for x in _names(it)), i) for i, it in enumerate(items)
                     if _names(it) and str(postcode) in _codes(it, dist)))
    if not scored or scored[0][0] > (2 if len(n) >= 5 else 1) or (len(scored) > 1 and scored[1][0] - scored[0][0] < 2):
        return []
    return [items[scored[0][1]]]


def _close_with_postcode(items: list, name: str, postcode: str, dist: dict):
    """ตำบล đọc sai 1–2 chữ: chỉ nhận khi có đúng 1 tên gần giống mang mã bưu điện khách ghi."""
    hits = [it for it in _closest(items, name) if postcode and str(postcode) in _codes(it, dist)]
    return hits[0] if len(hits) == 1 else None


def build_order_payload(*, name: str, phone: str, address: str, geo: dict, lines: list[dict],
                        ship_fee: float, discount: float, note: str, page_id: str, conversation_id: str) -> dict:
    """lines: [{pos_id, qty}] ; tiền là baht thường, đổi sang ×100 ở đây.
    Chủ shop 4/12: mỗi cái 1 dòng (A x2 → A x1, A x1), như sale lên đơn tay."""
    return {
        "bill_full_name": name,
        "bill_phone_number": phone,
        "items": [{"variation_id": ln["pos_id"], "quantity": 1} for ln in lines for _ in range(int(ln["qty"]))],
        "shipping_address": {
            "full_name": name, "phone_number": phone, "address": address, "country_code": 66,
            "province_id": geo["province_id"], "district_id": geo["district_id"],
            "commune_id": geo["commune_id"], "post_code": geo["postcode"],
        },
        "shipping_fee": round(ship_fee * THB_FACTOR),
        "is_free_shipping": ship_fee == 0,
        "total_discount": round(discount * THB_FACTOR),
        "note": note,
        "warehouse_id": config.ORDER_WAREHOUSE_ID,
        "page_id": page_id,
        "conversation_id": conversation_id,
    }
