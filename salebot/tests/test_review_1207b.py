"""Review 7/12 (Wanwan Style): ngực 44, cao 155, nặng 67 → bot ra 4XL (cho người 84–96kg)."""
from app.agent import prompt
from app.logic.sizing import recommend

ROWS = [
    {"size": "M", "chieu_cao_min": "150", "chieu_cao_max": "158", "can_nang_min": "48", "can_nang_max": "55", "vong_nguc": "39,4"},
    {"size": "L", "chieu_cao_min": "154", "chieu_cao_max": "162", "can_nang_min": "54", "can_nang_max": "62", "vong_nguc": "40,9"},
    {"size": "XL", "chieu_cao_min": "158", "chieu_cao_max": "165", "can_nang_min": "60", "can_nang_max": "69", "vong_nguc": "42,5"},
    {"size": "2XL", "chieu_cao_min": "160", "chieu_cao_max": "168", "can_nang_min": "67", "can_nang_max": "77", "vong_nguc": "44,1"},
    {"size": "3XL", "chieu_cao_min": "162", "chieu_cao_max": "170", "can_nang_min": "75", "can_nang_max": "86", "vong_nguc": "45,7"},
    {"size": "4XL", "chieu_cao_min": "163", "chieu_cao_max": "172", "can_nang_min": "84", "can_nang_max": "96", "vong_nguc": "47,2"},
    {"size": "5XL", "chieu_cao_min": "165", "chieu_cao_max": "174", "can_nang_min": "94", "can_nang_max": "107", "vong_nguc": "48,8"},
]


def test_sudjai_gets_3xl_not_4xl():
    r = recommend(ROWS, "ao", height=155, weight=67, chest=44)
    assert r.size == "3XL"
    assert "may_be_long" in r.warnings   # 3XL dành cho người cao từ 162cm


def test_chest_slack_half_inch():
    assert recommend(ROWS, "ao", chest=44).size == "3XL"      # 45,7 ≥ 46 − 0,5
    assert recommend(ROWS, "ao", chest=43.6).size == "3XL"    # 45,7 vs 45,6
    assert recommend(ROWS, "ao", chest=44.3).size == "4XL"    # 45,7 thiếu 0,6 → lên 4XL


def test_chest_capped_one_size_above_weight():
    r = recommend(ROWS, "ao", weight=50, chest=44)   # cân nặng → M, ngực → 3XL
    assert r.size == "L" and "capped_by_weight" in r.reasons
    # không có cân nặng → giữ theo ngực
    assert recommend(ROWS, "ao", chest=44).size == "3XL"


def test_no_long_warning_when_height_fits():
    r = recommend(ROWS, "ao", height=165, weight=80, chest=44)
    assert r.size == "3XL" and "may_be_long" not in r.warnings


def test_prompt_has_long_rule():
    assert "may_be_long" in prompt.BASE
