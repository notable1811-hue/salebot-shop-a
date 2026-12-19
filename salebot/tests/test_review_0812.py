"""Review 8/12 20h — chủ shop duyệt mục 1, 3, 4, 5."""
import asyncio
import json
import sqlite3

import pytest

from app import cod_watch, worker
from app.agent import output_filter as of
from app.store import db


# Mục 3: "…ได้หรือไม่" (câu hỏi khách dán) + "สนใจ…" ở tin sau không phải là từ chối
def test_question_tail_joined_with_interest_not_decline():
    assert not worker.clear_decline(["ฉันสามารถแนะนำคุณเกี่ยวกับราคาของผลิตภัณฑ์ SM1858 ได้หรือไม่", "สนใจสีดำค่ะ"])


@pytest.mark.parametrize("texts", [["ไม่สนใจค่ะ"], ["ไม่รับค่ะ"], ["ไม่เอาแล้วค่ะ"]])
def test_plain_decline_still_true(texts):
    assert worker.clear_decline(texts)


# Mục 5: có mã lạ → bỏ câu "ไม่ใช่สินค้าของทางร้าน"
def test_drop_not_ours():
    s = "สวัสดีค่ะ ยินดีต้อนรับค่ะ 😊 ที่ส่งมาไม่ใช่สินค้าของทางร้านนะคะ แต่เสื้อในโฆษณาคือ SM2452"
    assert worker.drop_not_ours(s) == "สวัสดีค่ะ ยินดีต้อนรับค่ะ 😊 เสื้อในโฆษณาคือ SM2452"


def test_drop_not_ours_keeps_normal_text():
    s = "เสื้อในโฆษณาคือ SM2452 ค่ะ ราคา 399 บาท"
    assert worker.drop_not_ours(s) == s


# Mục 4: câu tiếng Anh đuôi Thái → bắt viết lại
@pytest.mark.parametrize("s", ["Sizes available for SM1858: M, L, XL, 2XL, 3XL, and 4XL, ค่ะ 😊",
                               "From a 34-inch waist, size XL fits well for QA446 ครับ 👖"])
def test_english_with_thai_particle(s):
    assert of.english_sentence(s)


@pytest.mark.parametrize("s", ["ส่งด้วย Flash Express ค่ะ เก็บเงินปลายทาง 🚚",
                               "รุ่น Oversize Cotton สีดำ ไซซ์ XL ราคา 399 บาทค่ะ",
                               "สนใจรับไซซ์ไหนดีคะ M L XL 2XL"])
def test_thai_reply_not_english(s):
    assert not of.english_sentence(s)


def test_fb_button_not_english():
    assert not of.is_english("Get offers")


# Mục 1: soát COD đơn bot
def _conn():
    c = sqlite3.connect(":memory:")
    c.executescript(db.SCHEMA)
    for sql in ("ALTER TABLE orders ADD COLUMN items TEXT", "ALTER TABLE orders ADD COLUMN pos_id TEXT",
                "ALTER TABLE orders ADD COLUMN delivery TEXT"):
        c.execute(sql)
    return c


class FakePos:
    def __init__(self, orders):
        self.orders = orders

    async def get_order(self, oid):
        return self.orders[oid]


def _run(conn, orders):
    sent = []

    async def alert(page_id, conv_id, title, reason):
        sent.append((page_id, conv_id, reason))

    async def go():
        cod_watch.PAUSE = 0
        return await cod_watch.run_once(conn, FakePos(orders), alert)
    asyncio.run(go())
    return sent


def _order(conn, pos_id, total=649, items=("SZ1-BK-Lx1",)):
    conn.execute("INSERT INTO orders (conv_id, at, total, mode, items, pos_id) VALUES (?,?,?,?,?,?)",
                 ("c" + pos_id, db.now_iso(), total, "live", json.dumps(list(items)), pos_id))
    conn.execute("INSERT INTO drafts (at, page_id, conv_id) VALUES (?,?,?)", (db.now_iso(), "P1", "c" + pos_id))


def test_cod_changed_alerts_once():
    c = _conn()
    _order(c, "588729")
    orders = {"588729": {"status": 1, "cod": 74900, "items": [{"quantity": 1}]}}
    sent = _run(c, orders)
    assert len(sent) == 1 and sent[0][0] == "P1" and "749" in sent[0][2] and "649" in sent[0][2]
    assert _run(c, orders) == []          # cùng mức lệch: không báo lại
    orders["588729"]["cod"] = 79900
    assert len(_run(c, orders)) == 1      # lệch mức mới: báo tiếp


@pytest.mark.parametrize("o", [{"status": 1, "cod": 64900, "items": [{"quantity": 1}]},   # đúng giá
                               {"status": 2, "cod": 74900, "items": [{"quantity": 1}]},   # đã giao đi
                               {"status": 1, "cod": 129800, "items": [{"quantity": 2}]}])  # khách đổi số lượng
def test_cod_no_alert(o):
    c = _conn()
    _order(c, "1")
    assert _run(c, {"1": o}) == []
