"""Review 26/11 (chủ shop duyệt 1 2 3 4): tự sửa mã bưu điện, giữ tiếng Anh, khách chửi → sale, không lặp câu vừa gửi."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app import worker
from app.agent.output_filter import customer_speaks_english
from app.agent.tools import run_tool
from app.logic.rules import is_rude
from app.pancake.pos_api import PosClient
from tests.fixtures import FakePos
from tests.test_review_1124 import GeoPos, resolve, ssk
from tests.test_review_1124c import ORDER
from tests.test_review_1125 import ctx

# ---- 1. Mã bưu điện gõ sai (Mango: ต.? อ.พนมไพร จ.ร้อยเอ็ด, khách gõ 41540, đúng 45140) ----
RE_PROV = [{"id": "re", "name": "ร้อยเอ็ด/ Roi Et"}]
RE_DIST = [{"id": "pp", "name": "พนมไพร/ Phanom Phrai", "postcode": ["45140"]},
           {"id": "nk", "name": "หนองฮี", "postcode": ["45140"]}]
RE_COMM = {"pp": [{"id": "c1", "name": "พนมไพร", "postcode": ["45140"]},
                  {"id": "c2", "name": "สระแก้ว", "postcode": ["45140"]}],
           "nk": [{"id": "c3", "name": "สาวแห", "postcode": ["45140"]}]}


class RoiEt(PosClient):
    def __init__(self):
        pass

    async def _geo_list(self, path, params):
        if path == "provinces":
            return RE_PROV
        if path == "districts":
            return RE_DIST
        return RE_COMM[params["district_id"]]


def roiet(*a):
    return asyncio.run(RoiEt().resolve_address(*a))


def test_typo_postcode_corrected():
    r = roiet("ร้อยเอ็ด", "พนมไพร", "พนมไพร", "41540")
    assert r["ok"] and r["postcode"] == "45140" and r["postcode_corrected"] == {"from": "41540", "to": "45140"}
    assert r["commune_id"] == "c1"


def test_correct_postcode_untouched():
    r = roiet("ร้อยเอ็ด", "พนมไพร", "พนมไพร", "45140")
    assert r["ok"] and "postcode_corrected" not in r


def test_postcode_not_guessed_when_unsure():
    assert roiet("ร้อยเอ็ด", "พนมไพร", "พนมไพร", "10200")["error"] == "postcode_mismatch"   # sai quá 2 chữ số
    assert ssk("นครราชสีมา", "เมือง", "ในเมือง", "40000")["error"] == "postcode_mismatch"   # xã có ở 2 huyện
    r = resolve("นครราชสีมา", "ขามทะเลสอ", "โปงแดง", "30180")   # tên xã gõ sai → không tự sửa mã
    assert not r["ok"]


class FixPos(FakePos):
    async def resolve_address(self, province, district, commune, postcode):
        return {"ok": True, "province_id": "p", "district_id": "d", "commune_id": "c", "postcode": "45140",
                "postcode_corrected": {"from": postcode, "to": "45140"},
                "matched": {"district": "พนมไพร", "subdistrict": "พนมไพร"}}


def test_order_created_with_corrected_postcode():
    c = ctx(["ที่อยู่"], ctype="moi")
    c.pos = FixPos()
    r = asyncio.run(run_tool(c, "create_order", {**ORDER, "postcode": "41540"}))
    assert r["ok"] and r["postcode_corrected"]["to"] == "45140" and "45140" in r["note"]
    assert c.pos.orders[0]["shipping_address"]["post_code"] == "45140"


# ---- 2. Khách nói tiếng Anh (M-Wear: "Good morning" … "Paint") ----
def test_english_kept_for_one_word():
    hist = ["Good morning", "Ok thanks", "Paint"]
    assert customer_speaks_english(hist, ["Paint"])
    assert customer_speaks_english(hist + ["0812345678"], ["0812345678"])
    assert customer_speaks_english(["Next week I inform you"], ["Next week I inform you"])


def test_thai_customer_stays_thai():
    assert not customer_speaks_english(["ราคาเท่าไหร่", "ok"], ["ok"])
    assert not customer_speaks_english(["Good morning", "ราคาเท่าไหร่ครับ"], ["ราคาเท่าไหร่ครับ"])
    assert not customer_speaks_english(["L"], ["L"])
    assert not customer_speaks_english(["TEST01"], ["TEST01"])


# ---- 3. Khách chửi (Don uni) ----
@pytest.mark.parametrize("t", ["ค**", "ทักมาหาแม่มึงทำไมวะ", "ไอ้ สัส", "เหี้ยไรเนี่ย", "fuck you"])
def test_rude(t):
    assert is_rude([t])


@pytest.mark.parametrize("t", ["กูเอาไซส์ L", "แม่งสวยมาก", "สีดำ 2 ตัว", "ราคา 1,200**", "ส่งถึงไหนแล้วครับ"])
def test_not_rude(t):
    assert not is_rude([t])


# ---- 4. Không lặp câu vừa gửi ----
PRICE = "เสื้อแจ็คเก็ตทหาร AK275 ราคา 1 ตัว 1,150 บาท + ค่าส่ง 50 บาท รวมทั้งหมด 1,200 บาทครับ 🎁"


def test_repeat_blocked():
    assert worker.repeats_last_reply([PRICE.replace("รวมทั้งหมด", "รวมเป็น")], PRICE, 40)
    bye = "ไม่เป็นไรเลยครับ ขอบคุณที่แวะเข้ามาดูนะครับ ถ้าสนใจเมื่อไหร่ทักแชทมาได้ตลอดเลยครับ 🙏"
    assert worker.repeats_last_reply(["ไม่เป็นไรเลยครับ ขอบคุณที่แวะเข้ามาดูนะครับ 🙏 ถ้าสนใจเมื่อไหร่ทักแชทมาได้ตลอดเลยครับ"],
                                     bye, 60)


def test_new_content_not_blocked():
    assert not worker.repeats_last_reply(["ส่วนสูง 158 ซม. น้ำหนัก 51 กก. แอดมินแนะนำไซส์ S ครับ ชอบสีไหนดีครับ"],
                                         "รับทราบครับ ส่วนสูง 158 ซม. ✅ รบกวนบอกน้ำหนักเพิ่มอีกนิดนะครับ", 20)
    assert not worker.repeats_last_reply([PRICE], PRICE, 600)   # quá 3 phút
    assert not worker.repeats_last_reply([PRICE], "", None)


def test_last_bot_text():
    now = datetime.now(timezone.utc)

    def m(i, frm, text, ago):
        return {"id": i, "from": {"id": frm}, "message": text,
                "inserted_at": (now - timedelta(seconds=ago)).strftime("%Y-%m-%dT%H:%M:%S")}
    msgs = [m("1", "P", "sale broadcast", 100), m("2", "P", "bot price", 50), m("3", "C", "ราคา", 10)]
    at, text = worker.last_bot_text(msgs, "P", is_bot=lambda mid: mid == "2")
    assert text == "bot price" and 45 <= (now - at).total_seconds() <= 55
    assert worker.last_bot_text(msgs, "P", is_bot=lambda mid: False) == (None, "")
