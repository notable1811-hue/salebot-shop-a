"""Review 12/12 — chủ shop duyệt mục 1–5."""
import pytest

from app import worker
from app.agent.tools import (ToolContext, _matches_staff_price, must_offer_discount, price_objection, quantity_to_confirm,
                             reply_problem)
from tests.fixtures import FakePos, catalog


def _ctx(**k):
    return ToolContext(page_id="p", conv_id="c", customer_type="cu", catalog=catalog(), pos=FakePos(), **k)


# ---- Mục 1: tổng số áo rồi chia màu ----
def test_quantity_total_then_colors():
    chat = [("khach", "รับ size S จำนวน 2 ตัว สีขาว 1 ตัว สีฟ้าอมเทา 1 ตัว")]
    assert quantity_to_confirm(chat, 2) is None
    assert quantity_to_confirm([("khach", "สีขาว 1 ตัว สีดำ 1 ตัว")], 1) == 2
    assert quantity_to_confirm([("khach", "เอา 2 ตัว")], 1) == 2


# ---- Mục 2: giá sale báo chưa gồm ship ----
def test_staff_price_without_shipping():
    assert _matches_staff_price(900, [850, 1650], 50) and _matches_staff_price(699, [649, 1200], 50)
    assert not _matches_staff_price(900, [850], 0) and not _matches_staff_price(1200, [1150], 0)
    assert _matches_staff_price(1200, [1150, 50])


# ---- Mục 3: hỏi số nhà 1 lần ----
def test_house_number_asked_once():
    ask = "รบกวนพิมพ์เลขที่บ้านเพิ่มหน่อยนะครับ"
    c = _ctx(chat=[("page", "ในรูปมีแค่ห้อง 13 ยังไม่เห็นเลขที่บ้าน รบกวนพิมพ์เลขที่บ้านให้ด้วยนะครับ"), ("khach", "มันเป็นรีสร็อด")],
             latest_texts=["มันเป็นรีสร็อด"])
    assert "house number" in reply_problem(c, ask, [], 0)
    first = _ctx(chat=[("page", "รบกวนส่ง ชื่อ-นามสกุล เบอร์โทร และที่อยู่ (บ้านเลขที่ ตำบล อำเภอ จังหวัด) ครับ")],
                 latest_texts=["ส่งที่รีสอร์ท ห้อง 13"])
    assert reply_problem(first, ask, [], 0) is None


# ---- Mục 4: câu chê giá còn sót ----
@pytest.mark.parametrize("t", ["ยังไม่รับค่ะรู้สึกว่าราคาจะสูงไปหน่อยนะคะ", "สวยอยู่ครับแต่ราคาผมมองว่ายังสูงนิดนึง", "รายได้น้อยค่ะ",
                               "งบยังมีไม่พอครับผม..", "ตัวละ 500 สนใจครับ ราคามากกว่านี้ไม่เอาครับ"])
def test_price_phrases(t):
    assert price_objection([t])
    assert worker.price_decline([t]) or not worker.clear_decline([t])
    if "ยังไม่" not in t:   # "ยังไม่รับ…ราคาสูง": không ép ưu đãi (anh duyệt 25/11), chỉ không gắn thẻ
        assert must_offer_discount(_ctx(latest_texts=[t]))


@pytest.mark.parametrize("t", ["ราคาเท่าไหร่", "ขอดูราคา 2 ตัว", "ราคานี้รวมส่งไหม"])
def test_not_price_phrases(t):
    assert not price_objection([t])


def test_offer_named_price_new_customer():
    c = _ctx(latest_texts=["ตัวละ 500 สนใจครับ ราคามากกว่านี้ไม่เอาครับ"])
    c.customer_type = "moi"
    assert must_offer_discount(c)


# ---- Mục 5: đòi đừng nhắn nữa (kể cả khi chửi / chuyển sale) ----
def test_stop_request():
    assert worker.asks_stop(["ฟักยูแล้วยุดส่งมาสักที่คับรำคาร"]) and worker.clear_decline(["ฟักยูแล้วยุดส่งมาสักที่คับรำคาร"])
    assert worker.asks_stop(["หยุดส่งข้อความมาได้แล้ว"]) and not worker.asks_stop(["ส่งมาเลยครับ"])
    assert not worker.asks_stop(["หยุดส่งของก่อนนะ"]) and not worker.asks_stop(["น้องค่ะ ของยังไม่ต้องส่งมานะคะ"])
