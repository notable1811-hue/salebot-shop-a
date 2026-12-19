"""Review 1/12 (chủ shop duyệt cả 8 mục): chặn câu trùng khôn hơn, tên "null", ảnh chuyển khoản, size nhỏ hơn đề xuất,
phường không rõ, hỏi lại số lượng, nhắn riêng lỗi → trả lời công khai, không gửi ảnh khi khách từ chối / chê đắt."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app import comments, worker
from app.agent import prompt
from app.agent.tools import quantity_to_confirm, real_name, run_tool
from app.pancake.pos_api import PosClient
from tests.test_comments import CONV, PID, env  # noqa: F401  (fixture)
from tests.test_review_1124c import ORDER
from tests.test_review_1125 import ctx

# ---- 1. Chặn câu trùng ----
RECO = ("แนะนำไซส์ 3XL ครับ ใส่พอดีตัว สบายไม่อึดอัด เลือกสีน้ำตาล 1 ตัว ราคา 599 บาท + ค่าส่ง 50 บาท รวม 649 บาทครับ "
        "รบกวนขอชื่อ-นามสกุล เบอร์โทร และที่อยู่เต็ม ด้วยนะครับ")
PRICE = "ราคาเสื้อ SM2452 ตัวละ 649 บาท + ค่าส่ง 50 บาท รวม 699 บาทค่ะ ถ้าซื้อ 2 ตัว ราคา 1,200 บาท ส่งฟรีค่ะ"


def test_new_size_in_draft_is_sent():
    # ROVEX 1/12: "มี 4XL ไหม" → câu trả lời có 4XL (mới) → phải gửi
    draft = RECO.replace("แนะนำไซส์ 3XL ครับ", "มีไซส์ 4XL ครับ")
    assert not worker.repeats_last_reply([draft], RECO, 60, customer_now=["มี 4XL ไหม"],
                                         customer_before=["สูง 176 หนัก 110 กก"])


def test_customer_sent_name_phone_is_answered():
    # ROVEX 30/11: khách gửi tên + số điện thoại sau câu báo giá → không được im lặng
    assert not worker.repeats_last_reply([RECO], RECO, 40, customer_now=["1ตัวราคาเท่าไหร่ครับ", "สมชาย ใจดี",
                                                                         "086-123-4567"], customer_before=["เบอร์XL"])


def test_new_question_is_answered():
    assert not worker.repeats_last_reply([PRICE], PRICE, 40, customer_now=["มีสีอื่นไหม"],
                                         customer_before=["ราคาเท่าไร"])


def test_same_question_again_still_blocked():
    # Daisy 1/12: "ราคาเท่าไร" 2 lần trong 1 phút → vẫn chặn (sau đó chuyển sale, không im lặng)
    assert worker.repeats_last_reply([PRICE], PRICE, 40, customer_now=["ราคาเท่าไร"], customer_before=["ราคาเท่าไร"])


def test_thanks_only_still_blocked():
    bye = "ได้เลยครับ ไม่เป็นไรเลยครับ ไว้คุณลูกค้าพร้อมเมื่อไหร่ทักแชทมาได้ทุกเวลาเลยนะครับ 🙏"
    assert worker.repeats_last_reply([bye], bye, 60, customer_now=["ยินดีครับ", "ขอบคุณ"],
                                     customer_before=["ยังไม่อยากสั่งอะไร"])


def test_customer_texts_before():
    now = datetime.now(timezone.utc)

    def m(i, frm, text, ago):
        return {"id": i, "from": {"id": frm}, "message": text,
                "inserted_at": (now - timedelta(seconds=ago)).strftime("%Y-%m-%dT%H:%M:%S")}
    msgs = [m("1", "C", "สวัสดี", 300), m("2", "P", "สวัสดีค่ะ", 250), m("3", "C", "ราคา", 120),
            m("4", "C", "เท่าไร", 110), m("5", "P", "bot price", 100), m("6", "C", "ราคาเท่าไร", 10)]
    at = worker._ts(msgs[4])
    assert worker.customer_texts_before(msgs, "P", at) == ["ราคา", "เท่าไร"]


# ---- 2. Tên "null" ----
@pytest.mark.parametrize("n", ["null", "None", "", "  ", "-", "ลูกค้า", "N/A"])
def test_fake_names(n):
    assert not real_name(n)


def test_real_names():
    assert real_name("ดวงใจ เนินนอก") and real_name("คุณโต้ง") and real_name("Nok")


def test_order_with_null_name_not_created():
    c = ctx(["ที่อยู่"], ctype="moi")
    r = asyncio.run(run_tool(c, "create_order", {**ORDER, "customer_name": "null"}))
    assert not r["ok"] and "missing_name" in r["errors"] and not c.pos.orders


# ---- 3 + 4. Ảnh chuyển khoản, size nhỏ hơn đề xuất: quy tắc cho AI ----
def test_prompt_rules():
    assert "Payment slip" in prompt.BASE and "never say there is no order" in prompt.BASE
    assert "SMALLER size than the size you recommended" in prompt.BASE


# ---- 5. Phường không rõ ----
BK_PROV = [{"id": "bk", "name": "กรุงเทพมหานคร/ Bangkok"}]
BK_DIST = [{"id": "bn", "name": "บางนา/ Bang Na", "postcode": ["10260"]}]
BK_COMM = {"bn": [{"id": "n1", "name": "บางนาเหนือ/ Bang Na Nuea", "postcode": ["10260"]},
                  {"id": "n2", "name": "บางนาใต้/ Bang Na Tai", "postcode": ["10260"]}]}


class Bangkok(PosClient):
    def __init__(self):
        pass

    async def _geo_list(self, path, params):
        return {"provinces": BK_PROV, "districts": BK_DIST}.get(path) or BK_COMM[params["district_id"]]


def test_ambiguous_subdistrict_asks():
    r = asyncio.run(Bangkok().resolve_address("กทม", "บางนา", "บางนา", "10260"))
    assert r == {"ok": False, "error": "several_subdistricts", "options": ["บางนาเหนือ", "บางนาใต้"]}


def test_exact_subdistrict_ok():
    r = asyncio.run(Bangkok().resolve_address("กทม", "บางนา", "บางนาใต้", ""))
    assert r["ok"] and r["commune_id"] == "n2"


class AmbiguousPos:
    async def resolve_address(self, *a):
        return {"ok": False, "error": "several_subdistricts", "options": ["บางนาเหนือ", "บางนาใต้"]}


def test_order_asks_which_subdistrict():
    c = ctx(["ที่อยู่"], ctype="moi")
    real = c.pos
    c.pos = AmbiguousPos()
    c.pos.variants = real.variants
    r = asyncio.run(run_tool(c, "create_order", ORDER))
    assert not r["ok"] and r["possible_subdistricts"] == ["บางนาเหนือ", "บางนาใต้"]


# ---- 6. Hỏi lại số lượng ----
def test_quantity_mentioned_two_order_one():
    chat = [("khach", "เอา 2 ตัวค่ะ สีดำ"), ("page", "ไซส์อะไรคะ"), ("khach", "XL ชื่อ ... ที่อยู่ ...")]
    assert quantity_to_confirm(chat, 1) == 2
    assert quantity_to_confirm(chat, 2) is None


def test_quantity_changed_by_customer():
    assert quantity_to_confirm([("khach", "2 ตัวลดไหม"), ("page", "..."), ("khach", "เอาตัวเดียวพอ")], 1) is None
    assert quantity_to_confirm([("khach", "ดำ 1 ตัว ขาว 1 ตัว")], 2) is None


def test_quantity_asked_once_then_follow():
    chat = [("khach", "เอา 2 ตัว"), ("page", "รับ 1 ตัว หรือ 2 ตัวคะ"), ("khach", "ตัวเดียวค่ะ")]
    assert quantity_to_confirm(chat, 1) is None
    chat = [("khach", "เอา 2 ตัว"), ("page", "รับ 1 ตัว หรือ 2 ตัวคะ"), ("khach", "ค่ะ")]
    assert quantity_to_confirm(chat, 1) is None   # đã hỏi 1 lần → không hỏi mãi


def test_size_not_quantity():
    assert quantity_to_confirm([("khach", "เอา 2XL สีดำ")], 1) is None


def test_order_asks_quantity():
    c = ctx(["ที่อยู่"], ctype="moi", chat=[("khach", "เอา 2 ตัว")])
    r = asyncio.run(run_tool(c, "create_order", {**ORDER, "items": [{**ORDER["items"][0], "qty": 1}]}))
    assert not r["ok"] and r["error"] == "quantity_to_confirm" and not c.pos.orders


# ---- 7. Nhắn riêng lỗi → trả lời công khai ----
def test_private_blocked_public_invite(env):  # noqa: F811
    async def blocked(*a):
        raise RuntimeError("#2022 blocked")
    env.sent["private"] = None
    worker.pages.private_reply = blocked
    out = asyncio.run(comments.handle(PID, CONV))
    assert len(env.sent["public"]) == 1 and env.sent["public"][0][1] in comments.INVITE_REPLIES["nam"]
    assert out["public"] in comments.INVITE_REPLIES["nam"]
    assert env.sent["tags"] == [] and env.sent["alerts"] == []   # khách đã được mời nhắn tin → không làm phiền sale


def test_private_and_public_both_fail_goes_to_sale(env):  # noqa: F811
    async def blocked(*a):
        raise RuntimeError("#2022 blocked")
    worker.pages.private_reply = blocked
    worker.pages.reply_comment = blocked
    asyncio.run(comments.handle(PID, CONV))
    assert (CONV, "Cần sale", True) in env.sent["tags"] and env.sent["alerts"]


# ---- 8. Không gửi ảnh khi khách từ chối / chê đắt / chào ----
@pytest.mark.parametrize("t", ["ขอยกเลิกก่อนนะคะรายจ่ายไม่พอ", "ไม่เอาคะแพงเกินไป", "ขอคิดดูก่อนนะคะ", "ราคาแพงไป",
                               "ไม่ค่ะ ขอบคุณนะคะ", "ขอบคุณค่ะ", "ไว้ก่อนนะ", "ok", "👍", "ขอบคุณค่ะ."])
def test_no_photo_turn(t):
    assert worker.no_photo_turn([t])


@pytest.mark.parametrize("t", ["ราคาเท่าไร", "สนใจ", "ไม่เอาสีดำ เอาสีขาว", "ขอดูรูปสีขาว", "มี 4XL ไหม",
                               ".", "..", "?", " . "])
def test_photo_turn_ok(t):
    assert not worker.no_photo_turn([t])
