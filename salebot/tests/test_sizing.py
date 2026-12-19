

def test_vong_eo_range_is_body_waist():
    """Bảng ghi vong_eo dạng khoảng (26–27) = eo người mặc → eo khách ≤ cận trên (khai báo QA296 4/12)."""
    from app.logic.sizing import recommend
    rows = [{"size": s, "vong_eo": e} for s, e in [("S", "26–27"), ("M", "28–30"), ("L", "31–33")]]
    assert recommend(rows, "quan", waist=29).size == "M"
    assert recommend(rows, "quan", waist=31).size == "L"
