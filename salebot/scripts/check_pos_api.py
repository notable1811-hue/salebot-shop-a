"""Kiểm chứng Pancake POS API — CHỈ ĐỌC, cho cả 2 shop.

Chạy:  python scripts/check_pos_api.py
Cần:   POS_VN_API_KEY, POS_VN_SHOP_ID, POS_TH_API_KEY, POS_TH_SHOP_ID trong .env

Đọc: thông tin shop (tiền tệ), danh sách kho, mẫu sản phẩm + tồn kho, địa chỉ Thái (mã 66),
và so khớp mã biến thể giữa 2 shop (để bot ghép tồn kho Thái với sản phẩm bên shop VN).
Lưu ý: tiền THB trong POS được lưu x100 (850 baht = 85000).
"""
import os

from dotenv import load_dotenv

from _http import get, save

BASE = "https://pos.pages.fm/api/v1"
THAILAND = "66"


def all_variations(shop_id: str, key: str, max_pages: int = 50) -> list[dict]:
    """Đọc toàn bộ biến thể (phân trang)."""
    out, page = [], 1
    while page <= max_pages:
        d = get(f"{BASE}/shops/{shop_id}/products/variations",
                {"api_key": key, "page_size": 100, "page_number": page})
        out.extend(d.get("data", []))
        if page >= (d.get("total_pages") or 1):
            break
        page += 1
    return out


def var_code(v: dict) -> str | None:
    """Mã nhận diện biến thể dùng để so khớp giữa 2 shop."""
    return v.get("display_id") or v.get("custom_id") or v.get("barcode")


def check_shop(label: str, shop_id: str, key: str) -> list[dict]:
    print(f"\n===== SHOP {label} (id {shop_id}) =====")
    shop = get(f"{BASE}/shops/{shop_id}", {"api_key": key})
    save(f"pos_{label}_shop", shop)
    s = shop.get("shop") or shop.get("data") or {}
    print(f"Tên: {s.get('name')}  Tiền tệ: {s.get('currency')}")

    wh = get(f"{BASE}/shops/{shop_id}/warehouses", {"api_key": key})
    save(f"pos_{label}_warehouses", wh)
    for w in wh.get("data", []):
        print(f"  Kho: {w.get('name')!r} id={w.get('id')} quốc gia={w.get('country_code')} "
              f"cho_lên_đơn={w.get('allow_create_order')}")

    variations = all_variations(shop_id, key)
    save(f"pos_{label}_variations", variations)
    print(f"Tổng số biến thể: {len(variations)}. 5 mẫu đầu:")
    for v in variations[:5]:
        stock = {x.get("warehouse_id", "")[:8]: x.get("remain_quantity")
                 for x in v.get("variations_warehouses") or []}
        fields = {f.get("name"): f.get("value") for f in v.get("fields") or []}
        price = v.get("retail_price")
        print(f"  mã={var_code(v)} sp={(v.get('product') or {}).get('name')!r} thuộc_tính={fields} "
              f"giá_lưu={price} (≈{price / 100 if isinstance(price, (int, float)) else '?'} nếu THB) tồn={stock}")
    if variations:
        print(f"  Các khóa của 1 biến thể: {sorted(variations[0].keys())}")
    return variations


def check_geo(shop_id: str, key: str) -> None:
    print("\n===== ĐỊA CHỈ THÁI LAN =====")
    prov = get(f"{BASE}/geo/provinces", {"api_key": key, "country_code": THAILAND})
    save("pos_geo_th_provinces", prov)
    provinces = prov.get("data", [])
    print(f"Số tỉnh (จังหวัด): {len(provinces)}  mẫu: {provinces[:2]}")
    if not provinces:
        return
    p = provinces[0]
    dist = get(f"{BASE}/geo/districts", {"api_key": key, "province_id": p["id"]})
    districts = dist.get("data", [])
    print(f"Huyện (อำเภอ) của {p.get('name')}: {len(districts)}  mẫu: {districts[:2]}")
    if districts:
        com = get(f"{BASE}/geo/communes",
                  {"api_key": key, "province_id": p["id"], "district_id": districts[0]["id"]})
        communes = com.get("data", [])
        save("pos_geo_th_communes_sample", communes)
        print(f"Xã (ตำบล) mẫu: {communes[:2]}")
        print(f"  → Có mã bưu điện (postcode) không: {any(c.get('postcode') for c in communes)}")


if __name__ == "__main__":
    load_dotenv()
    vn = check_shop("VN", os.environ["POS_VN_SHOP_ID"], os.environ["POS_VN_API_KEY"])
    th = check_shop("TH", os.environ["POS_TH_SHOP_ID"], os.environ["POS_TH_API_KEY"])
    check_geo(os.environ["POS_VN_SHOP_ID"], os.environ["POS_VN_API_KEY"])

    vn_codes = {var_code(v) for v in vn if var_code(v)}
    th_codes = {var_code(v) for v in th if var_code(v)}
    both = vn_codes & th_codes
    print("\n===== SO KHỚP MÃ GIỮA 2 SHOP =====")
    print(f"Mã ở shop VN: {len(vn_codes)} · ở shop Thái: {len(th_codes)} · trùng nhau: {len(both)}")
    print(f"Mã chỉ có ở shop Thái (bot sẽ không ghép được): {sorted(th_codes - vn_codes)[:20]}")
    print("\nĐã lưu dữ liệu thô vào data/api_checks/")
