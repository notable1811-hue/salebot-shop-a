"""Bộ sưu tập bán kèm (PAGES.bo_suu_tap): khách hỏi 1 mã, bot tư vấn luôn các mã còn lại (chủ shop 11/12)."""
import asyncio
from types import SimpleNamespace as NS

from app import worker
from app.data.catalog import Catalog
from app.data.sheet_sync import SheetData
from app.form import agent

P = "340597809135752"
CODES = ("AP809", "AN115", "AP813", "AP999")


def _cat(bo="AP809, AN115, AP813"):
    km = [{"ma_sp": c, "so_luong": "1", "gia_combo": g, "freeship": f, "ap_dung_cho": "tat_ca", "page_id": P}
          for c, g, f in (("4W25JLAP809", "569", ""), ("4W25JLAN115", "790", "TRUE"), ("4W25JLAP813", "550", ""))]
    km.append({"ma_sp": "4W25JLAP809,4W25JLAN115,4W25JLAP813", "so_luong": "2", "freeship": "TRUE",
               "ap_dung_cho": "tat_ca", "page_id": P})
    return Catalog(SheetData({"PAGES": [{"page_id": P, "bo_suu_tap": bo}], "KHUYEN_MAI": km,
                              "SAN_PHAM": [{"ma_sp": "4W25JL" + c, "phi_ship": "50"} for c in CODES]}), None, P)


def _ctx(cat, chat=()):
    async def variants(ma):
        return [NS(price=600, color="BL")]
    return NS(catalog=cat, pos=NS(variants=variants), customer_type="moi", chat=list(chat))


def _run(code, chat=(), bo="AP809, AN115, AP813"):
    cat = _cat(bo)
    return asyncio.run(worker.collection_context(_ctx(cat, chat), cat.get(code)))


def test_any_code_brings_the_whole_set():
    for code in ("AP809", "AN115", "AP813"):
        c = _run(code)
        assert {d["code"]: (d["price_1_piece_baht"], d["shipping_1_piece_baht"]) for d in c["designs"]} == \
            {"AP809": (569, 50), "AN115": (790, 0), "AP813": (550, 50)}
        assert [d["code"] for d in c["designs"] if d["customer_is_asking_about_this"]] == [code]
        assert all(d["colors_for_sale"] == ["BL"] for d in c["designs"])
        assert c["any_2_pieces_mixed_free_shipping"] and c["introduce_now"]


def test_only_introduced_once():
    assert not _run("AN115", [("page", "แขนสั้น AP809 569 บาท")])["introduce_now"]
    assert _run("AN115", [("khach", "AP809"), ("page", "AN115 790 บาท")])["introduce_now"]


def test_no_set_for_other_codes_and_pages():
    assert _run("AP999") is None and _run("AP809", bo="") is None
    cat = _cat("AP999,AP813; AP809,AN115")
    assert [p.short for p in cat.collection(cat.get("AN115"))] == ["AP809"]
    assert cat.collection(None) == []


def test_agent_is_told_about_the_set(monkeypatch):
    sent = []

    async def ask(content, schema, max_tokens=0):
        sent.append(content[-1]["text"])
        return {}
    monkeypatch.setattr(agent.ai, "_ask", ask)

    def look(ma):
        d = {"files": {}, "pos": {"colors": [], "note": "", "price": 569}, "price": 519.0}
        sub = {"ma_sp": "4W25JL" + ma, "is_new": False, "page_id": P, "data": d}
        asyncio.run(agent.look(sub, _cat().data))
        return sent[-1], agent.rule_check(sub, _cat().data).chu
    text, notes = look("AP809")
    assert "AN115, AP813" in text and "519 baht" in text
    assert "Duyệt sẽ ĐỔI GIÁ page này từ 569 thành 519 baht." in notes
    assert "BỘ SƯU TẬP" not in look("AP999")[0]


def test_reply_must_introduce_the_set_and_send_combined_photo():
    cat = _cat()
    for c in ("AP809", "AN115"):
        p = cat.get(c)
        p.mo_ta_anh, p.link_anh = "ภาพ1: สีดำ (BL) | ภาพ2: ภาพรวม 3 แบบ", [c + "1.jpg", c + "_all.jpg"]
    ctx = _ctx(cat)
    ctx.handed_off = ctx.order_done = False
    ctx.actions = [{"type": "send_images", "images": ["AN1151.jpg"]}]
    col = asyncio.run(worker.collection_context(ctx, cat.get("AN115")))
    why = worker.collection_problem(ctx, col, "AN115 ราคา 790 บาท ส่งฟรี")
    assert "AP809" in why and "AP813" in why and "AN115" not in why
    full = "AN115 790 บาท / AP809 569 บาท / AP813 550 บาท"
    assert worker.collection_problem(ctx, col, full) is None
    assert worker.collection_problem(ctx, col, "ขอส่วนสูงกับน้ำหนักค่ะ") is None      # chưa báo giá
    assert worker.collection_problem(ctx, {**col, "introduce_now": False}, "790 บาท") is None
    assert worker.collection_problem(ctx, None, "790 บาท") is None
    assert not asyncio.run(worker.add_collection_photo(ctx, col, ["AN115 790 บาท"]))
    assert asyncio.run(worker.add_collection_photo(ctx, col, [full])) and ctx.actions[-1]["images"] == ["AN115_all.jpg"]
    assert not asyncio.run(worker.add_collection_photo(ctx, col, [full]))            # không gửi hai lần
