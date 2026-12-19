"""Chủ shop 14/12: áo nữ hỏi vòng ngực trước, tư vấn sát 0,5 inch; ngực và cân nặng ra 2 size → size lớn hơn."""
from types import SimpleNamespace

from app.agent.tools import asks_height_weight, chest_first
from app.logic.sizing import recommend

# Bảng ghi ngực ÁO (giống SM1130)
GARMENT = [{"size": s, "vong_nguc": c, "can_nang_min": lo, "can_nang_max": hi}
           for s, c, lo, hi in [("M", "39,4", 48, 55), ("L", "40,9", 54, 62), ("XL", "42,5", 60, 69),
                                ("2XL", "44,1", 67, 77)]]
# Bảng ghi khoảng ngực NGƯỜI MẶC (giống SM2452)
BODY = [{"size": s, "vong_nguc": c, "can_nang_min": lo, "can_nang_max": hi}
        for s, c, lo, hi in [("M", "34–36", 45, 54), ("L", "37–39", 52, 62), ("XL", "40–42", 60, 70)]]


def test_women_garment_chest_tight():
    assert recommend(GARMENT, "ao", chest=40, tight=True).size == "L"       # 40,9 ≥ 40,5
    assert recommend(GARMENT, "ao", chest=40.4, tight=True).size == "L"
    assert recommend(GARMENT, "ao", chest=40.5, tight=True).size == "XL"    # 40,9 < 41
    assert recommend(GARMENT, "ao", chest=102, tight=True).size == "L"      # 102 cm = 40,2 inch


def test_men_unchanged():
    assert recommend(GARMENT, "ao", chest=40).size == "XL"


def test_body_range_unchanged():
    assert recommend(BODY, "ao", chest=39, tight=True).size == "L"
    assert recommend(BODY, "ao", chest=39.5, tight=True).size == "XL"


def test_chest_and_weight_take_larger():
    r = recommend(GARMENT, "ao", chest=40, weight=65, tight=True)     # ngực → L, cân nặng → XL
    assert r.size == "XL"
    assert recommend(GARMENT, "ao", chest=42, weight=50, tight=True).size == "XL"   # ngực lớn hơn → theo ngực


def test_weight_only_and_need_info():
    assert recommend(GARMENT, "ao", weight=58, height=160, tight=True).size == "L"
    r = recommend(GARMENT, "ao", tight=True)
    assert r.status == "need_info" and r.reasons == ["need_chest_inches"]


def test_chest_first_only_women_tops():
    assert chest_first(SimpleNamespace(gioi_tinh="nu", loai="ao"))
    assert not chest_first(SimpleNamespace(gioi_tinh="nam", loai="ao"))
    assert not chest_first(SimpleNamespace(gioi_tinh="nu", loai="quan"))
    assert not chest_first(SimpleNamespace(gioi_tinh="nu", loai="vay"))


def test_chest_question_counts_as_measurement_ask():
    assert asks_height_weight("รบกวนบอกรอบอกกี่นิ้วคะ")
    assert asks_height_weight("รอบอกกี่นิ้วคะ")


# Review 14/12 (anh duyệt mục 1–4 lúc tối)
def test_half_width_chest_asks_again():
    r = recommend(GARMENT, "ao", chest=21, tight=True)
    assert r.status == "need_info" and r.size is None
    assert recommend(GARMENT, "ao", chest=21).status == "need_info"


def test_men_weight_much_larger_wins():
    # ngực 90 cm (35,4") → M, cân nặng 70 → 2XL: lớn hơn 2 size → lấy theo cân nặng
    assert recommend(GARMENT, "ao", chest=90, weight=70).size == "2XL"
    # lệch 1 size → vẫn theo ngực như cũ (ngực 39 → L, cân nặng 65 → XL)
    assert recommend(GARMENT, "ao", chest=39, weight=65).size == "L"


def test_latin_name_or_measure_after_thai_stays_thai():
    from app.agent.output_filter import customer_speaks_english as en
    assert not en(["มีตารางไซส์ไหม"], ["156cms79kgs"])
    assert not en(["สีขาว กับสีนำตาล", "สูง 185 นำ้หนัก 96"], ["Somchai Test"])
    assert en(["มีตารางไซส์ไหม"], ["How much is this shirt for two pieces?"])
    assert en([], ["Good morning"])


def test_comment_context_has_chest_first():
    import inspect
    from app import comments
    src = inspect.getsource(comments)
    assert "size_ask_chest_first" in src and "รอบอกกี่นิ้ว" in src
