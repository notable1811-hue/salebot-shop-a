"""Review 4/12 — chủ shop duyệt 5/12 các mục 1 2 3 4 5 6 8."""
import asyncio

import pytest

from app import comments, worker
from app.agent import output_filter, prompt
from app.agent.tools import _matches_staff_price, _vague_reason
from app.logic import sizing
from app.store import db
from tests.test_icon_handoff import STICKER, _process, msg


# ---- Mục 1: sticker ----
def test_sticker_after_order_is_silent(monkeypatch):
    out = _process(monkeypatch, [msg(1, "c", "ราคา", at="2026-12-04T02:00:00"),
                                 msg(2, "PG", "รับออเดอร์เรียบร้อยแล้วครับ", at="2026-12-04T02:01:00"),
                                 msg(3, "c", atts=[STICKER], at="2026-12-04T02:05:00")])
    monkeypatch.setattr(db, "one", lambda conn, sql, *a: (1,) if "FROM orders" in sql else None)
    asyncio.run(worker.process("PG", "PG_c"))
    assert out["handoff"] == [] and out["agent"] == 0


def test_sticker_waits_before_handoff(monkeypatch):
    out = _process(monkeypatch, [msg(1, "c", atts=[STICKER], at="2026-12-04T02:05:00")])
    waited = []
    real_sleep = asyncio.sleep

    async def fake_sleep(sec, *a):
        waited.append(sec)
        await real_sleep(0)
    monkeypatch.setattr(worker.config, "ICON_WAIT_SECONDS", 45)
    monkeypatch.setattr(worker.asyncio, "sleep", fake_sleep)
    asyncio.run(worker.process("PG", "PG_c"))
    assert 45 in waited and out["handoff"] == ["Khách chỉ thả icon/like: sticker"]


# ---- Mục 2: từ chối ----
@pytest.mark.parametrize("texts", [["ไซm คนไทยไม่เอาmฝรั่ง"], ["ไซส์เล็กผมไม่เอานะครับ"], ["ไม่เอาสีดำ"]])
def test_size_talk_not_decline(texts):
    assert not worker.clear_decline(texts)


@pytest.mark.parametrize("texts", [["ยารบกวนได้ไหม"], ["ไม่มีเงินซื้อ อย่าเสียเวลาเลย"], ["หยุดทักได้แล้ว"],
                                   ["ไม่เอาครับ"], ["ไม่สนใจครับ"]])
def test_stop_bother_is_decline(texts):
    assert worker.clear_decline(texts)


def test_decline_prompt_rules():
    src = open(prompt.__file__, encoding="utf-8").read()
    assert "A decline is NOT a reason for handoff_to_sale" in src and "ยารบกวนได้ไหม" in src


@pytest.mark.parametrize("r", ["not used", "Not Used", "unused", "dummy"])
def test_junk_handoff_reason(r):
    assert _vague_reason(r)


# ---- Mục 4: bình luận chê ----
@pytest.mark.parametrize("t", ["ผ้าคนละโลกเลยเยดเข้", "ของไม่ตรงปก", "โดนหลอก", "ร้านโกง", "ห่วยมาก"])
def test_comment_complaint(t):
    assert comments.complaint_comment([t])


@pytest.mark.parametrize("t", ["สวยมาก", "ราคาเท่าไหร่", "ของจริงหลอกไหม", "มีสีกากีไหม", "สัดส่วนเท่าไหร่"])
def test_comment_not_complaint(t):
    assert comments.complaint_comment([t]) is None


# ---- Mục 5: giá sale đã báo ----
def test_staff_price_match():
    assert _matches_staff_price(1150, [1150])
    assert _matches_staff_price(1200, [1150, 50])      # "1150 + ค่าส่ง 50"
    assert not _matches_staff_price(1200, [1150])


def _staff(text, at):
    return {"id": "s" + at, "from": {"id": "PG", "admin_name": "Sale B"}, "message": text, "attachments": [],
            "inserted_at": at}


def test_staff_prices_after_handoff(monkeypatch):
    monkeypatch.setattr(worker, "_drafts", lambda conv, days, cols: [
        ("2026-12-04T01:30:00+00:00", '[{"type": "handoff", "reason": "x"}]')])
    msgs = [_staff("โปร 2 ตัว 1999", "2026-12-04T01:00:00"),       # trước lúc chuyển sale → không tính
            msg(1, "c", "ส่งภาพ", at="2026-12-04T01:29:00"),
            _staff("1150 + freeship", "2026-12-04T01:33:00"),
            _staff("รบกวนขอชื่อ ที่อยู่ค่ะ", "2026-12-04T01:34:00"),
            msg(2, "c", "สมบัติ 0850000006", at="2026-12-04T01:38:00")]
    assert worker.staff_prices(msgs, "PG", "PG_c") == [1150]


def test_no_staff_prices_without_handoff(monkeypatch):
    monkeypatch.setattr(worker, "_drafts", lambda conv, days, cols: [])
    assert worker.staff_prices([_staff("1150 + freeship", "2026-12-04T01:33:00")], "PG", "PG_c") == []


def test_staff_phone_not_price(monkeypatch):
    monkeypatch.setattr(worker, "_drafts", lambda conv, days, cols: [
        ("2026-12-04T01:30:00+00:00", '[{"type": "handoff"}]')])
    assert worker.staff_prices([_staff("โทร 0850000006 รหัส 40150", "2026-12-04T01:33:00")], "PG", "PG_c") == []


# ---- Mục 6: ảnh ----
def test_photo_rules_in_prompt():
    src = open(prompt.__file__, encoding="utf-8").read()
    assert "ไม่ใช่สินค้าของทางร้าน" in src and "ภาพตัวอย่าง" in src


# ---- Mục 8: lỗi nhỏ ----
def test_links_not_english():
    assert not output_filter.is_english("https://youtube.com/shorts/76dtMobvBek?si=eyn-QfFNLyoM5l67")
    assert output_filter.is_english("Hello how much")


def _link(i, at):
    return msg(i, "c", f"https://youtube.com/shorts/x{i}", at=at)


def test_link_spam():
    m = [_link(1, "2026-12-04T05:43:00"), msg(2, "PG", "ขออภัยครับ เปิดลิงก์ไม่ได้", at="2026-12-04T05:44:00"),
         _link(3, "2026-12-04T05:45:00")]
    assert worker.link_spam(m, "PG")
    assert not worker.link_spam(m[:1], "PG")                       # link đầu tiên → bot trả lời
    two_unanswered = [msg(0, "PG", "สวัสดีครับ", at="2026-12-04T05:40:00"), _link(1, "2026-12-04T05:43:00"),
                      _link(3, "2026-12-04T05:43:10")]
    assert not worker.link_spam(two_unanswered, "PG")              # chưa trả lời link nào → trả lời
    assert not worker.link_spam(m + [msg(4, "c", "สีดำครับ", at="2026-12-04T05:50:00")], "PG")


def test_missed_call_message():
    assert worker._MISSED_CALL.search("Bạn đã bỏ lỡ cuộc gọi của นันทศักดิ์.")
    assert worker._MISSED_CALL.search("คุณสามารถโทรหา นันทศักดิ์ โสติยาตะการ ในช่วง 7 วันข้างหน้า")
    assert not worker._MISSED_CALL.search("โทรมาได้ไหมครับ")


ROWS = [{"size": "S", "can_nang_min": 55, "can_nang_max": 60}, {"size": "M", "can_nang_min": 61, "can_nang_max": 68}]


def test_slightly_below_smallest_size():
    r = sizing.recommend(ROWS, "ao", height=165, weight=51)
    assert r.size == "S" and "below_smallest_size_may_be_a_bit_loose" in r.warnings
    assert sizing.recommend(ROWS, "ao", height=160, weight=48).status == "out_of_chart"   # nhẹ hơn quá 5kg


def test_price_restate_rule():
    src = open(prompt.__file__, encoding="utf-8").read()
    assert "ราคาตามที่แจ้งไว้ด้านบน" in src
