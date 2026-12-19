import io

from PIL import Image

from app import worker
from app.pancake.pages_api import MAX_UPLOAD


def test_strip_claim_that_photos_were_sent():
    t = "รูปของสีขาวและสีดำส่งให้แล้วนะคะ 😊 รบกวนบอกส่วนสูงกับน้ำหนักด้วยค่ะ"
    out = worker.strip_photo_claims(t)
    assert "ส่งให้แล้ว" not in out and "รบกวนบอกส่วนสูงกับน้ำหนักด้วยค่ะ" in out


def test_strip_other_photo_phrases_keep_normal_text():
    t = ("สีดำตามรูปเลยค่ะ ใส่สบาย\n"
         "ตารางไซส์ส่งไปแล้วนะคะ\n"
         "สินค้าส่งไปแล้วค่ะ จะถึงภายใน 3 วัน\n"
         "ราคา 799 บาทค่ะ")
    out = worker.strip_photo_claims(t)
    assert "ตามรูป" not in out and "ตารางไซส์" not in out
    assert "สินค้าส่งไปแล้วค่ะ" in out  # đơn đã gửi đi: giữ nguyên
    assert "ใส่สบาย" in out and "ราคา 799 บาทค่ะ" in out


def test_image_sent_as_original_not_recreated(tmp_path, monkeypatch):
    import asyncio

    from app import config
    from app.pancake.pages_api import PagesClient
    img = Image.new("RGB", (1000, 1200), (200, 30, 30))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    (tmp_path / "a.jpg").write_bytes(buf.getvalue())
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    content, _ = asyncio.run(PagesClient().fetch_image("may_chu:a.jpg"))
    assert content == buf.getvalue() and len(content) <= MAX_UPLOAD   # đúng ảnh gốc, không tạo ảnh mới


def test_strip_size_chart_sent_claims():
    from app.worker import strip_photo_claims
    assert strip_photo_claims("ส่งตารางไซส์ให้แล้วนะครับ 📏 ไซส์ M–4XL มีให้เลือก") == "📏 ไซส์ M–4XL มีให้เลือก"
    out = strip_photo_claims("มีตารางไซส์ค่ะ ส่งให้แล้วนะคะ 📏 รุ่นนี้มีไซส์ M ถึง 5XL ค่ะ")
    assert "ส่งให้แล้ว" not in out and "รุ่นนี้มีไซส์ M ถึง 5XL ค่ะ" in out
    assert strip_photo_claims("ส่งให้แล้วค่ะ ขอบคุณค่ะ") == "ส่งให้แล้วค่ะ ขอบคุณค่ะ"   # không nói về ảnh → giữ


def test_fix_particles_keeps_page_voice():
    from app.worker import fix_particles
    assert fix_particles("มีไซส์ M ถึง 4XL ค่ะ/ครับ", "nu") == "มีไซส์ M ถึง 4XL ค่ะ"
    assert fix_particles("มีไซส์ M ถึง 4XL ค่ะ/ครับ", "nam") == "มีไซส์ M ถึง 4XL ครับ"
    assert fix_particles("สนใจสีไหน ครับ / คะ", "nu") == "สนใจสีไหน คะ"
    assert fix_particles("ราคา 650 บาทครับ", "nam") == "ราคา 650 บาทครับ"


def test_strip_photo_claims_with_spaces_and_above():
    from app.worker import strip_photo_claims
    out = strip_photo_claims("ส่งรูปเต็มตัว สีขาว ให้แล้วนะคะ ผ้านุ่มใส่สบายค่ะ")
    assert "ส่งรูป" not in out and "ให้แล้ว" not in out and "ผ้านุ่มใส่สบายค่ะ" in out
    assert "ด้านบน" not in strip_photo_claims("ราคา 640 บาทครับ ตารางไซส์ด้านบนครับ")
    out = strip_photo_claims("แนะนำไซส์ L ค่ะ ไซส์อื่นดูจากตารางที่ส่งให้นะคะ")
    assert "ตาราง" not in out and "แนะนำไซส์ L ค่ะ" in out
    assert strip_photo_claims("สินค้าส่งไปแล้วค่ะ") == "สินค้าส่งไปแล้วค่ะ"


def test_strip_photo_claims_removes_subject_too():
    """Review 22/11: 'แอดมินส่งรูป…ให้ดูแล้ว' từng để sót chữ 'แอดมิน' lơ lửng."""
    from app.worker import strip_photo_claims
    out = strip_photo_claims("แอดมินส่งรูปเสื้อแขนสั้นแต่งมุก คอกลม ให้ดูแล้วนะคะ 😊 รุ่นนี้มีให้เลือก 4 สี")
    assert out == "😊 รุ่นนี้มีให้เลือก 4 สี"
    out = strip_photo_claims("ส่วนลายอีกแบบ (AP1068) แอดมินส่งรูปให้ดูแล้วครับ สนใจลายไหนบอกได้เลยครับ")
    assert "แอดมิน" not in out and out == "ส่วนลายอีกแบบ (AP1068) สนใจลายไหนบอกได้เลยครับ"
    assert strip_photo_claims("แอดมินแนะนำไซส์ XL ครับ") == "แอดมินแนะนำไซส์ XL ครับ"


def test_unknown_codes():
    from app.data.catalog import Catalog
    from app.worker import unknown_codes
    from tests.fixtures import catalog
    cat = catalog()
    assert unknown_codes(["TEST01"], cat) == ["TEST01"]
    assert unknown_codes(["สนใจ SM1896 ค่ะ", "ไซส์ 2XL อก 40"], cat) == []
    assert unknown_codes(["JLSM1896", "JL-SM1896", "sm1896"], cat) == []
    assert unknown_codes(["https://www.facebook.com/share/p/pfbid02abc123"], cat) == []
    assert isinstance(cat, Catalog)


def test_needs_reply_only_for_real_questions():
    from app.worker import needs_reply
    assert needs_reply(["รับ 1 ตัว"]) and needs_reply(["ขอดูไซส์คะ"]) and needs_reply(["ราคาเท่าไหร่"])
    assert not needs_reply(["ขอบคุณค่ะ"]) and not needs_reply(["ok ครับ 👍"]) and not needs_reply([])
    assert not needs_reply(["5555"]) and not needs_reply(["โอเคค่ะ"])
