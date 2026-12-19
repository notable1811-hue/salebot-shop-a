"""Review 7/12 20h — chủ shop duyệt mục 1."""
import pytest

from app import worker


@pytest.mark.parametrize("texts", [["รบกวนอย่าส่งข้อความมาอีกนะนะ", "ไม่งั้นจะบล็อคนะคะ"],
                                   ["ไม่รับค่ะ", "ทักมาอีกบล็อคนะคะ"], ["อย่าส่งมาอีก"], ["ไม่ต้องส่งข้อความมาแล้ว"],
                                   ["อย่าทักมาอีกนะ"], ["ส่งมาอีกจะบล็อกแล้วนะ"]])
def test_thai_stop_is_decline(texts):
    assert worker.clear_decline(texts)


@pytest.mark.parametrize("texts", [["ถ้าไม่ตรงปก ขออนุญาตไม่รับได้ไหมคะ กลัวที่สุด"], ["ไม่รับได้มั้ยถ้าใส่ไม่ได้"],
                                   ["ถ้าของไม่สวยไม่รับนะคะ"]])
def test_conditional_question_not_decline(texts):
    assert not worker.clear_decline(texts)


@pytest.mark.parametrize("texts", [["ไม่รับค่ะ"], ["ยังไม่รับคะขอบคุณ"], ["ยารบกวนได้ไหม"],
                                   ["ไม่รับนะครับขอบคุณมากครับถ้าสนใจเดี๋ยวทักไปครับ"]])
def test_plain_decline_still_works(texts):
    assert worker.clear_decline(texts)
