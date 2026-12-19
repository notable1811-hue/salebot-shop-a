"""Tư vấn size theo quy tắc đã duyệt (docs/2026-11-17-quy-tac-tu-van-size.md).

Số trong BANG_SIZE là số đo SẢN PHẨM. Áo/váy/bộ: chọn theo cân nặng (hoặc vòng ngực nếu khách
đưa). Quần: chọn theo vòng eo (hoặc cân nặng nếu khách không đưa eo).
"""
from dataclasses import dataclass, field

CM_PER_INCH = 2.54
CHEST_EASE = 2.0   # ngực áo ≥ ngực khách + 2 inch
CHEST_SLACK = 0.5  # Review 7/12 (Wanwan Style): áo thiếu < 0,5 inch so với mức +2 vẫn tính là vừa (45,7 cho ngực 44)
LONG_MARGIN = 5    # khách thấp hơn chiều cao tối thiểu của size từ 5cm → cảnh báo áo có thể dài
HIP_EASE = 2.0
TALL_MARGIN = 5    # cao hơn mức tối đa của size từ 5cm
TIGHT_EASE = 0.5   # Chủ shop 14/12: áo NỮ tư vấn sát, ngực áo ≥ ngực khách + 0,5 inch
MIN_CHEST = 26     # Review 14/12 (Girl203 "อก 21 นิ้ว"): ngực < 26 inch thường là nửa vòng (áo trải phẳng) → hỏi lại


def _f(v):
    try:
        s = str(v).replace(",", ".").strip()
        return float(s) if s else None
    except (TypeError, ValueError):
        return None


def _range(v):
    """'38-40' / '38–40' → (38.0, 40.0); số đơn → None."""
    t = str(v or "").replace("–", "-").replace(",", ".").strip()
    if "-" in t:
        a, _, b = t.partition("-")
        try:
            return float(a), float(b)
        except ValueError:
            return None
    return None


def fit_waist_max(row: dict, col: str = "eo_vua") -> float | None:
    """Cột eo_vua / nguc_vua ('32–33' hoặc '36'): số đo khách lớn nhất mặc vừa size này."""
    v = row.get(col)
    rg = _range(v)
    return rg[1] if rg else _f(v)


SMALL_MARGIN_KG = 5   # khách nhẹ hơn size nhỏ nhất tối đa chừng này → vẫn gợi ý size nhỏ nhất


def to_inch(v: float | None) -> float | None:
    """Khách hay đưa số đo vòng bằng cm (≥ 60 chắc chắn là cm)."""
    if v is None:
        return None
    return round(v / CM_PER_INCH, 1) if v >= 60 else v


@dataclass
class SizeResult:
    size: str | None
    status: str                 # ok | need_info | out_of_chart | no_chart
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"size": self.size, "status": self.status, "reasons": self.reasons, "warnings": self.warnings}


def _by_weight(rows: list[dict], weight: float) -> int | None:
    """Chỉ số size theo cân nặng; chồng nhau / đúng mốc / rơi vào khe giữa 2 size → size lớn hơn."""
    hits = []
    for i, r in enumerate(rows):
        lo, hi = _f(r.get("can_nang_min")), _f(r.get("can_nang_max"))
        if lo is None and hi is None:
            continue
        if (lo is None or weight >= lo) and (hi is None or weight <= hi):
            hits.append(i)
    if hits:
        return max(hits)
    # khe giữa 2 size (ví dụ S ≤49, M từ 50; khách 49.5) → size lớn hơn
    for i in range(len(rows) - 1):
        hi, lo_next = _f(rows[i].get("can_nang_max")), _f(rows[i + 1].get("can_nang_min"))
        if hi is not None and lo_next is not None and hi < weight < lo_next:
            return i + 1
    return None


def recommend(rows: list[dict], loai: str, *, height=None, weight=None, chest=None, waist=None, hip=None,
              loose: bool = False, tight: bool = False) -> SizeResult:
    """tight = áo nữ (chủ shop 14/12): ngực áo ≥ ngực khách + 0,5 inch; có cả ngực và cân nặng mà ra 2 size khác
    nhau → lấy size lớn hơn."""
    if not rows:
        return SizeResult(None, "no_chart", ["no_size_chart"])
    height, weight = _f(height), _f(weight)
    chest, waist, hip = to_inch(_f(chest)), to_inch(_f(waist)), to_inch(_f(hip))
    res = SizeResult(None, "ok")
    idx = None

    if loai == "quan":
        if waist is not None:
            fit = any(fit_waist_max(r) is not None for r in rows)
            for i, r in enumerate(rows):
                # cột eo_vua = eo NGƯỜI MẶC vừa (quần co giãn) → eo khách ≤ cận trên; không có → eo QUẦN ≥ eo khách.
                # vong_eo ghi dạng khoảng (26–27) = eo NGƯỜI MẶC như eo_vua → lấy cận trên
                if fit:
                    w = fit_waist_max(r)
                else:
                    rg = _range(r.get("vong_eo"))
                    w = rg[1] if rg else _f(r.get("vong_eo"))
                if w is not None and w >= waist:
                    idx = i
                    break
            res.reasons.append("by_waist")
        elif weight is not None:
            idx = _by_weight(rows, weight)
            res.reasons.append("by_weight")
        else:
            return SizeResult(None, "need_info", ["need_waist_or_weight"])
        if idx is not None and hip is not None:
            h = _f(rows[idx].get("vong_hong"))
            if h is not None and h < hip + HIP_EASE:
                idx += 1
                res.reasons.append("hip_size_up")
        if idx is not None and height is not None and idx < len(rows):
            hmax = _f(rows[idx].get("chieu_cao_max"))
            if hmax is not None and height >= hmax + TALL_MARGIN:
                res.warnings.append("may_be_short")
    else:  # ao / vay / bo
        if chest is not None and chest < MIN_CHEST:
            return SizeResult(None, "need_info", ["chest_under_26_inch_maybe_half_width_ask_full_chest"])
        if chest is not None:
            for i, r in enumerate(rows):
                fit = fit_waist_max(r, "nguc_vua")   # chủ shop ghi riêng: ngực khách tối đa mặc vừa size này
                if fit is not None and chest <= fit:
                    idx = i
                    break
                rg = _range(r.get("vong_nguc"))
                if rg:  # bảng ghi khoảng vòng ngực NGƯỜI MẶC (ví dụ 38–40): ngực khách ≤ cận trên
                    if chest <= rg[1]:
                        idx = i
                        break
                    continue
                c = _f(r.get("vong_nguc"))  # số đơn = ngực ÁO → cần rộng hơn ngực khách 2 inch
                if c is not None and (c >= chest + TIGHT_EASE if tight else c + CHEST_SLACK > chest + CHEST_EASE):
                    idx = i
                    break
            res.reasons.append("by_chest")
            # Review 7/12 (khách 155cm/67kg/ngực 44 → 4XL cho người 84–96kg): có cả cân nặng thì size theo ngực
            # không lớn hơn size theo cân nặng quá 1 size
            w_idx = _by_weight(rows, weight) if weight is not None else None
            if tight and idx is not None and w_idx is not None and w_idx > idx:
                idx = w_idx
                res.reasons.append("weight_size_larger")
            elif not tight and idx is not None and w_idx is not None and idx > w_idx + 1:
                idx = w_idx + 1
                res.reasons.append("capped_by_weight")
            elif idx is not None and w_idx is not None and w_idx >= idx + 2:
                # Review 14/12 (M-Wear: "อก 90" + 95 kg → S): size theo cân nặng lớn hơn từ 2 size → theo cân nặng
                idx = w_idx
                res.reasons.append("weight_size_much_larger")
        elif weight is not None:
            idx = _by_weight(rows, weight)
            res.reasons.append("by_weight")
            if idx is not None and height is not None:
                hmax = _f(rows[idx].get("chieu_cao_max"))
                if hmax is not None and height >= hmax + TALL_MARGIN:
                    idx += 1
                    res.reasons.append("tall_size_up")
        else:
            return SizeResult(None, "need_info", ["need_chest_inches"] if tight else ["need_height_weight"])

    if idx is None and weight is not None and "by_weight" in res.reasons:
        # Review 4/12 (anh duyệt mục 8): nhẹ hơn size nhỏ nhất ≤ 5kg (vd 51kg, S từ 55kg) → gợi ý size nhỏ nhất
        lo0 = _f(rows[0].get("can_nang_min"))
        if lo0 is not None and 0 < lo0 - weight <= SMALL_MARGIN_KG:
            idx = 0
            res.warnings.append("below_smallest_size_may_be_a_bit_loose")
    if idx is not None and loose:
        idx += 1
        res.reasons.append("loose_size_up")
    if idx is None or idx >= len(rows):
        return SizeResult(None, "out_of_chart", res.reasons + ["out_of_chart"], res.warnings)
    if loai != "quan" and height is not None:
        hmin = _f(rows[idx].get("chieu_cao_min"))
        if hmin is not None and height <= hmin - LONG_MARGIN:
            res.warnings.append("may_be_long")
    res.size = str(rows[idx].get("size")).strip().upper()
    return res
