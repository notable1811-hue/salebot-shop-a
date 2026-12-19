"""Sửa theo review 23/11: chặn ghi chú tiếng Anh, không nhắc Việt Nam, khách cũ hỏi đơn → sale, không gửi lại ảnh."""
from datetime import datetime, timedelta, timezone

from app import worker
from app.agent import output_filter as f


def test_strip_english_preamble():
    text = ("I made an error: I recorded the customer's stage as \"info\" even though they only asked the price.\n"
            "That tag was set in error and I can't undo it from here.\n\nHere is the reply to the customer:\n\n"
            "สวัสดีครับ ราคาตัวละ 700 บาทครับ (ค่าส่ง 50 บาท)\nสนใจสีไหนเป็นพิเศษครับ")
    assert f.clean(text) == "สวัสดีครับ ราคาตัวละ 700 บาทครับ (ค่าส่ง 50 บาท)\nสนใจสีไหนเป็นพิเศษครับ"


def test_meta_only_has_no_thai():
    text = "Ask which color (one question) — this was already in my message, so the reply above stands."
    assert not f.has_thai(f.clean(text))
    assert not f.has_thai(f.clean("Brown isn't one of the colors for this shirt. Which color do you like?"))


def test_keep_codes_sizes_and_english_when_allowed():
    text = "SM1130 สีดำ ไซส์ XL\nXL / 2XL\n💕"
    assert f.clean(text) == text
    en = "Hello! The price is 590 baht."
    assert f.clean(en, allow_english=True) == en
    assert f.is_english("How much is this shirt?") and not f.is_english("ราคาเท่าไร") and not f.is_english("XL")


def test_comment_preamble():
    text = "Thank you-type reply, single message, no markdown:\n\nรับทราบค่ะ ขอบคุณที่ชมนะคะ 😊"
    assert f.clean(text) == "รับทราบค่ะ ขอบคุณที่ชมนะคะ 😊"


def test_no_vietnam():
    out = f.clean("สีดำ ไซส์ XL พร้อมส่งจากโกดังเวียดนาม ได้รับภายใน 30/11–03/12 ครับ 🚚")
    assert "เวียดนาม" not in out and out.startswith("สีดำ ไซส์ XL ได้รับภายใน")


def _m(frm, text, hours_ago):
    at = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"from": {"id": frm}, "message": text, "inserted_at": at}


def test_old_order_status():
    pid = "P"
    shipped = [_m(pid, "สวัสดี คุณ A คำสั่งซื้อของคุณถูกส่งไปยังบริษัทขนส่งแล้ว", 70), _m("C", "ถึงวันไหนครับ", 0)]
    assert worker.asks_order_status(["ถึงวันไหนครับ"]) and worker.asks_order_status(["มายังครับ"])
    assert worker.has_earlier_order(shipped, pid, "x")
    summary = [_m(pid, "ไซซ์: SIZE M\n💸 ราคา 1150 บาท\nกรุณายืนยันการสั่งซื้อของคุณอีกครั้ง", 200)]
    assert worker.has_earlier_order(summary, pid, "x")
    promo = [_m(pid, "สินค้าราคา 12.12 มีจำนวนจำกัด โปรดยืนยันการสั่งซื้อ ลด 200 บาท", 200)]
    assert not worker.has_earlier_order(promo, pid, "x")
    fresh = [_m(pid, "รับออเดอร์เรียบร้อยแล้วครับ ✅", 1)]   # bot vừa chốt đơn hôm nay → bot tự trả lời
    assert not worker.has_earlier_order(fresh, pid, "x")
    assert not worker.asks_order_status(["ราคาเท่าไหร่ครับ", "ส่งกี่วันครับ"])


def test_no_resend_recent_images():
    worker._sent_images.clear()
    worker.remember_sent_images("c1", ["a.jpg"])
    assert worker.recently_sent_images("c1") == {"a.jpg"}
    worker._sent_images["c1"]["a.jpg"] -= timedelta(minutes=11)
    assert worker.recently_sent_images("c1") == set()


def _fake_client(monkeypatch, replies):
    import asyncio  # noqa: F401
    from types import SimpleNamespace as NS
    from app.agent import runner
    calls = []

    class Msgs:
        async def create(self, **kw):
            calls.append(kw)
            text = replies[len(calls) - 1]
            return NS(stop_reason="end_turn", content=[NS(type="text", text=text)],
                      usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                               cache_creation_input_tokens=0))
    monkeypatch.setattr(runner, "_client", NS(messages=Msgs()))
    return calls


def _run(ctx_kw=None, **kw):
    import asyncio
    from app.agent import runner
    from app.agent.tools import ToolContext
    ctx = ToolContext(page_id="P", conv_id="C", customer_type="moi", catalog=None, pos=None)
    return asyncio.run(runner.run_agent("sys", [{"type": "text", "text": "hi"}], ctx, **kw))


def test_rewrite_when_only_english(monkeypatch):
    calls = _fake_client(monkeypatch, ["Ask which color (one question) — already in my message.",
                                       "ชอบสีไหนคะ มีดำ ม่วง และขาวค่ะ"])
    r = _run()
    assert r.messages == ["ชอบสีไหนคะ มีดำ ม่วง และขาวค่ะ"] and len(calls) == 2
    assert calls[1]["tool_choice"] == {"type": "none"}


def test_give_up_after_second_english(monkeypatch):
    _fake_client(monkeypatch, ["Our assistant reply is above.", "Sorry, here it is again in English."])
    r = _run()
    assert r.no_reply and r.error == "no_thai_reply"


def test_english_customer_keeps_english(monkeypatch):
    calls = _fake_client(monkeypatch, ["Hello! The price is 590 baht plus 50 baht shipping."])
    r = _run(allow_english=True)
    assert r.messages == ["Hello! The price is 590 baht plus 50 baht shipping."] and len(calls) == 1


def test_stated_sizes_typos():
    ss = worker.stated_sizes
    assert ss(["สีน้ำตาลไชs1ตัว"]) == ["S"]          # hội thoại ROVEX4MEN 23/11
    assert ss(["ไซส์ M ค่ะ"]) == ["M"]
    assert ss(["เอาไซm"]) == ["M"]
    assert ss(["sizeL 2 ตัว"]) == ["L"]
    assert ss(["sz xl"]) == ["XL"]
    assert ss(["xxl"]) == ["2XL"] and ss(["3x"]) == ["3XL"] and ss(["4XL สีดำ"]) == ["4XL"]
    assert ss(["M 1 ตัว L 1 ตัว"]) == ["M", "L"]
    assert ss(["xs"]) == ["XS"]


def test_stated_sizes_no_false_positive():
    ss = worker.stated_sizes
    assert ss(["เอาสี M1 ค่ะ"]) == []                  # M1–M4 = nhãn màu trên ảnh
    assert ss(["M12"]) == [] and ss(["M12ตัว"]) == ["M"]
    assert ss(["SM1589 ราคาเท่าไร"]) == []
    assert ss(["ok ครับ", "สีดำ", "สูง 170 หนัก 65"]) == []
    assert ss(["https://m.facebook.com/l.php?u=x"]) == []
    assert ss(["ไซส์ 44"]) == []


def _sm1589():
    from app.data.catalog import Product
    return Product(ma_sp="4S26JLSM1589",
                   ten_mau={"BR": "น้ำตาล (M1)", "NV": "กรมท่า (M2)", "WH": "ขาว (M3)", "BL": "ดำ (M4)"})


def test_color_labels_le_nya():
    p = _sm1589()
    assert [x["color"] for x in worker.color_labels(["M1.M.2"], p)] == ["BR", "NV"]   # hội thoại เล ญา 23/11
    assert [x["color"] for x in worker.color_labels(["เอา m3 กับ M-4"], p)] == ["WH", "BL"]
    assert worker.color_labels(["M 1 ตัว"], p) == []          # size M, 1 cái
    assert worker.color_labels(["M1"], None) == []
    from app.data.catalog import Product
    assert worker.color_labels(["M1"], Product(ma_sp="X", ten_mau={})) == []   # sản phẩm không có nhãn
    assert worker.stated_sizes(["M1.M.2"]) == [] and worker.stated_sizes(["M 1 ตัว"]) == ["M"]


def test_named_colors():
    p = _sm1589()
    assert worker.named_colors(["ขาว.ดำ"], p) == ["WH", "BL"]
    assert worker.named_colors(["สีดำ"], p) == ["BL"]
    assert worker.named_colors(["black and white"], p) == ["BL", "WH"]
    assert worker.named_colors(["2.สีครับ", "S.ครับ"], p) == []
    assert worker.named_colors(["best ok"], p) == []


def test_new_customer_message_since():
    pid = "P"
    now = datetime.now(timezone.utc)
    msgs = [_m("C", "สีดำ", 0.01), _m("C", "ขาว.ดำ", 0.001)]
    first = worker._ts(msgs[0])
    assert worker.new_customer_message_since(msgs, pid, first)
    assert not worker.new_customer_message_since(msgs, pid, worker._ts(msgs[1]))
    assert not worker.new_customer_message_since([_m(pid, "ร้านตอบ", 0)], pid, now - timedelta(hours=1))


def test_prompt_rules_1123b():
    from app.agent import prompt
    s = prompt.SYSTEM if hasattr(prompt, "SYSTEM") else open(prompt.__file__, encoding="utf-8").read()
    assert "customer_color_labels_in_latest_message" in s and "แอดมินยังไม่แน่ใจ" in s
    assert "NEVER mention delivery days" in s
