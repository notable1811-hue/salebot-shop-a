"""Link khai báo sản phẩm /khai-bao: kiểm tra tự động, gửi → chờ duyệt → duyệt ghi Sheet."""
import io

import gspread
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app import config, worker
from app.agent.tools import Product, _photos
from app.data.catalog import Catalog
from app.data.sheet_sync import SheetData
from app.form import agent, ai, apply, checks, routes, store
from app.store import db

PAGE = "1468921382965269"
POS_NEW = {"ma_sp": "3W26JLSM2500", "note": "MÔ TẢ SẢN PHẨM : SM2500 áo sơ mi nữ, vải cotton, cổ bẻ, tay dài. " * 2,
           "colors": ["WH", "BL", "PK"], "sizes": ["M", "L", "XL"], "price": 699}
POS_OLD = {**POS_NEW, "ma_sp": "3W26JLSM2377"}
SIZE_ROWS = [{"size": "M", "can_nang_min": "45", "can_nang_max": "54", "vong_nguc": "34-36", "dai_ao": "22.5"},
             {"size": "L", "can_nang_min": "52", "can_nang_max": "62", "vong_nguc": "37-39", "dai_ao": "23"}]


def _sheet():
    return SheetData({
        "PAGES": [{"page_id": PAGE, "ten_page": "โรงงาน Kanyarat", "ma_sp_ban": "SM2377"}],
        "SAN_PHAM": [{"ma_sp": "3W26JLSM2377", "post_ids": "1689561279372950", "ten_mau": "WH=ขาว"}],
        "KHUYEN_MAI": [{"ma_sp": "3W26JLSM2377", "so_luong": "1", "gia_combo": "649"}],
    })


# ---------------- logic kiểm tra ----------------
def test_parse_post_ids():
    ids, bad = checks.parse_post_ids("https://www.facebook.com/reel/1234567890123\n"
                                     "https://www.facebook.com/kanyarat/posts/9876543210987\n"
                                     "https://www.facebook.com/permalink.php?story_fbid=5555555555&id=1\n"
                                     "1468921382965269_7777777777777\n"
                                     "https://www.facebook.com/kanyarat/posts/pfbid02abcXYZ")
    assert ids == ["1234567890123", "9876543210987", "5555555555", "7777777777777"]
    assert bad == ["https://www.facebook.com/kanyarat/posts/pfbid02abcXYZ"]


def test_mo_ta_anh_readable_by_bot():
    desc = checks.build_mo_ta_anh(True, ["WH", "BL"], {"WH": "ขาว"})
    assert desc == "ภาพ1: รวม 2 สี (WH สีขาว / BL สีดำ) | ภาพ2: สีขาว (WH) | ภาพ3: สีดำ (BL)"
    p = Product(ma_sp="X", mo_ta_anh=desc, link_anh=["a", "b", "c"])
    assert _photos(p) == [("a", {"WH", "BL"}, True), ("b", {"WH"}, False), ("c", {"BL"}, False)]


def _sub(**kw):
    s = {"page_id": PAGE, "code": "SM2500", "price": "649", "posts": "https://www.facebook.com/reel/1234567890123",
         "size_unit": "inch", "size_rows": SIZE_ROWS, "quote_combined": True,
         "images": {"size_info": "https://x/si.jpg", "size_send": "https://x/ss.jpg", "back": "https://x/b.jpg",
                    "combined": "https://x/c.jpg", "feedback": ["https://x/f.jpg"],
                    "colors": [{"url": "https://x/wh.jpg", "color": "WH"}, {"url": "https://x/bl.jpg", "color": "BL"},
                               {"url": "https://x/pk.jpg", "color": "PK"}]}}
    s.update(kw)
    return s


def test_validate_new_code_ok_with_price_warning():
    data = _sheet()
    errors, warns = checks.validate(_sub(), POS_NEW, Catalog(data, None, PAGE), data.page(PAGE))
    assert errors == []
    assert any("khác giá POS" in w for w in warns)


def test_validate_blocks_new_code_without_pos_description():
    data = _sheet()
    errors, _ = checks.validate(_sub(), {**POS_NEW, "note": " "}, Catalog(data, None, PAGE), data.page(PAGE))
    assert any("chưa có MÔ TẢ SẢN PHẨM" in e for e in errors)


def test_validate_errors():
    data = _sheet()
    sub = _sub(price="abc", posts="https://www.facebook.com/x/posts/1689561279372950",
               images={"colors": [{"url": "https://x/a.jpg", "color": "RE"}, {"url": "https://x/b.jpg", "color": ""}]},
               size_rows=[{"size": "M", "dai_ao": "22cm"}])
    errors, warns = checks.validate(sub, POS_NEW, Catalog(data, None, PAGE), data.page(PAGE))
    text = " | ".join(errors)
    for part in ("Giá bán", "đang gắn với mã SM2377", "màu RE không có trên POS", "Ảnh màu 2: chưa chọn màu",
                 "Ảnh bảng size gửi khách", "ô dai_ao", "thiếu thông số chính"):
        assert part in text, part
    assert any("PK" in w and "chưa có ảnh" in w for w in warns)


def test_validate_old_code_needs_no_size_chart():
    data = _sheet()
    sub = _sub(code="SM2377", size_rows=[], images={"colors": [{"url": "https://x/wh.jpg", "color": "WH"}]})
    errors, warns = checks.validate(sub, POS_OLD, Catalog(data, None, PAGE), data.page(PAGE))
    assert errors == []
    assert any("mặt sau" in w for w in warns)


def test_clean_size_rows_uses_sheet_format():
    rows = checks.clean_size_rows([{"size": " xl ", "dai_ao": "22.5", "vong_nguc": "40 - 42"}, {"size": ""}])
    assert rows == [{**{c: "" for c in checks.SIZE_COLS}, "size": "XL", "dai_ao": "22,5", "vong_nguc": "40–42"}]


# ---------------- gửi → duyệt (API) ----------------
class FakeWS:
    def __init__(self, rows):
        self.rows = [list(r) for r in rows]

    @property
    def col_count(self):
        return max((len(r) for r in self.rows), default=0)

    def add_cols(self, n):
        pass

    def row_values(self, i):
        return list(self.rows[i - 1]) if len(self.rows) >= i else []

    def get_all_values(self):
        return [list(r) for r in self.rows]

    @property
    def row_count(self):
        return len(self.rows) + 100

    def add_rows(self, n):
        pass

    def update(self, values, rng, value_input_option=None):
        import re
        start = int(re.match(r"[A-Z]+(\d+)", rng).group(1))
        while len(self.rows) < start - 1 + len(values):
            self.rows.append([])
        self.rows[start - 1:start - 1 + len(values)] = [list(v) for v in values]

    def update_cell(self, r, c, v):
        while len(self.rows) < r:
            self.rows.append([])
        row = self.rows[r - 1]
        row += [""] * (c - len(row))
        row[c - 1] = v

    def append_rows(self, rows, value_input_option=None):
        raise AssertionError("không dùng append_rows: Google ghi lệch cột")

    def delete_rows(self, i):
        del self.rows[i - 1]

    def records(self):
        head = self.rows[0]
        return [dict(zip(head, r + [""] * (len(head) - len(r)))) for r in self.rows[1:]]


class FakeBook:
    def __init__(self, tabs):
        self.tabs = tabs

    def worksheet(self, name):
        if name not in self.tabs:
            raise gspread.WorksheetNotFound(name)
        return self.tabs[name]

    def add_worksheet(self, name, rows, cols):
        self.tabs[name] = FakeWS([])
        return self.tabs[name]


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "FORM_ADMIN_PASSWORD", "admin-test")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "PUBLIC_URL", "https://bot.test")
    conn = db.connect(tmp_path)
    store.init(conn)
    monkeypatch.setattr(worker, "_conn", conn)
    data = {"v": _sheet()}
    monkeypatch.setattr(routes.sheet_store, "get", lambda: data["v"])
    pos = {"SM2500": POS_NEW, "SM2377": POS_OLD}

    async def find_products(code):
        return [pos[c] for c in pos if c in code]
    monkeypatch.setattr(worker.pos, "find_products", find_products, raising=False)

    async def download(url):
        if "hong" in url:
            raise ValueError("không tải được ảnh (lỗi 404)")
        return _png()
    monkeypatch.setattr(store, "download", download)
    alerts = []

    async def alert(text, html=False, buttons=None, chat_id=""):
        assert chat_id == config.TELEGRAM_FORM_CHAT_ID
        alerts.append((text, buttons))
    monkeypatch.setattr(worker, "alert", alert)
    monkeypatch.setattr(config, "TELEGRAM_FORM_CHAT_ID", "-100form")

    async def thai_info(ma, loai, colors, note):
        return {"ten_thai": "เสื้อเชิ้ต", "gioi_tinh": "nu", "loai": "ao", "chat_lieu_thai": "คอตตอน",
                "diem_ban_thai": "ใส่สบาย", "mo_ta_mat_sau": "", "luu_y_tu_van": "",
                "ten_mau": [{"ma": c, "ten_thai": "สี" + c} for c in colors]}
    monkeypatch.setattr(ai, "thai_info", thai_info)

    async def to_owner(sub, data):   # mặc định: agent chuyển chủ shop duyệt tay (các test duyệt cũ)
        return agent.Result(chu=["kiểm tra tay"])
    monkeypatch.setattr(agent, "review", to_owner)
    book = FakeBook({
        "PAGES": FakeWS([["page_id", "ten_page", "ma_sp_ban"], [PAGE, "Kanyarat", "SM2377"]]),
        "SAN_PHAM": FakeWS([["ma_sp", "ten_thai", "gioi_tinh", "loai", "chat_lieu_thai", "diem_ban_thai", "phi_ship",
                             "ad_ids", "post_ids", "mo_ta_anh", "link_anh", "link_bang_size", "mau_ban_chay",
                             "anh_mat_sau", "mo_ta_mat_sau", "mau_ban", "anh_bao_gia", "ten_mau", "anh_feedback"],
                            ["3W26JLSM2377", "x"]]),
        "BANG_SIZE": FakeWS([["ma_sp_hoac_nhom", "size", "can_nang_min", "can_nang_max", "vong_nguc", "dai_ao", "don_vi",
                              "page_id"],
                             ["3W26JLSM2377", "M", "45", "54", "34–36", "22", "inch"],
                             ["4W26JLAN281", "M", "50", "60", "", "", "inch"],
                             ["3W26JLSM2377", "L", "52", "62", "37–39", "22,6", "inch"],
                             ["3W26JLSM2377", "S", "40", "44", "", "", "inch", PAGE],
                             ["3W26JLSM2377", "S", "40", "44", "", "", "inch", "999"]]),
        "KHUYEN_MAI": FakeWS([["ma_sp", "so_luong", "gia_combo", "freeship", "ap_dung_cho"],
                              ["3W26JLSM2377", "1", "649", "FALSE", "tat_ca"]]),
    })
    monkeypatch.setattr(apply.sheet_store, "_open", lambda: book)
    monkeypatch.setattr(apply.sheet_store, "refresh", lambda: data["v"])
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app), alerts, book


def _login(c):
    assert c.post("/khai-bao/api/dang-nhap", json={"name": " "}).status_code == 400
    t = c.post("/khai-bao/api/dang-nhap", json={"name": " Lan "}).json()["token"]
    a = c.post("/khai-bao/api/admin", json={"password": "admin-test"}).json()["token"]
    return {"X-Token": t}, {"X-Token": a}


def test_form_disabled_without_password(env, monkeypatch):
    c, _, _ = env
    monkeypatch.setattr(config, "FORM_ADMIN_PASSWORD", "")
    assert c.get("/khai-bao").status_code == 404


def test_new_code_submit_and_approve(env):
    c, alerts, book = env
    staff, admin = _login(c)
    assert c.get("/khai-bao/api/pages", headers={"X-Token": "x.y"}).status_code == 401
    info = c.get(f"/khai-bao/api/ma?page_id={PAGE}&code=sm2500", headers=staff).json()
    assert info["is_new"] and info["note_ok"] and info["colors"] == ["WH", "BL", "PK"]

    bad = c.post("/khai-bao/api/gui", headers=staff,
                 json=_sub(images={**_sub()["images"], "back": "https://x/hong.jpg"})).json()
    assert not bad["ok"] and any("Ảnh mặt sau: không tải được" in e for e in bad["errors"])

    first = c.post("/khai-bao/api/gui", headers=staff, json=_sub()).json()
    assert first == {"ok": False, "need_confirm": True, "errors": [], "warnings": first["warnings"]}
    ok = c.post("/khai-bao/api/gui", headers=staff, json=_sub(confirm=True)).json()
    assert ok["ok"]
    text, buttons = alerts[-1]
    assert "MÃ MỚI" in text and buttons[0]["url"] == f"https://bot.test/khai-bao/duyet/{ok['id']}"
    sub = c.get(f"/khai-bao/api/duyet/{ok['id']}", headers=admin).json()
    assert sub["data"]["thai"]["ten_thai"] == "เสื้อเชิ้ต" and sub["data"]["ten_mau"]["PK"] == "สีPK"
    assert c.get(f"/khai-bao/api/duyet/{ok['id']}", headers=staff).status_code == 401   # nhân viên không duyệt được
    f = sub["data"]["files"]
    assert c.get("/khai-bao/anh/" + "/".join(f["back"].split("/")[1:]) + "?k=" + admin["X-Token"]).status_code == 200

    r = c.post(f"/khai-bao/api/duyet/{ok['id']}", headers=admin,
               json={"action": "approve", "thai": {**sub["data"]["thai"], "ten_thai": "เสื้อเชิ้ตลายทาง"},
                     "ten_mau": {"WH": "ขาว", "BL": "ดำ", "PK": "ชมพู"}}).json()
    assert r["status"] == "da_duyet"
    row = book.tabs["SAN_PHAM"].records()[-1]
    assert row["ma_sp"] == "3W26JLSM2500" and row["ten_thai"] == "เสื้อเชิ้ตลายทาง"
    assert row["post_ids"] == "1234567890123" and row["mau_ban"] == "WH,BL,PK" and row["anh_bao_gia"] == "tong_hop"
    assert row["mo_ta_anh"].startswith("ภาพ1: รวม 3 สี (WH สีขาว / BL สีดำ / PK สีชมพู) | ภาพ2: สีขาว (WH)")
    assert row["link_anh"].count("may_chu:khai_bao/") == 4 and row["ten_mau"] == "WH=ขาว, BL=ดำ, PK=ชมพู"
    sizes = [x for x in book.tabs["BANG_SIZE"].records() if x["ma_sp_hoac_nhom"] == "3W26JLSM2500"]
    assert [x["size"] for x in sizes] == ["M", "L"] and sizes[0]["dai_ao"] == "22,5" and sizes[0]["vong_nguc"] == "34–36"
    km = book.tabs["KHUYEN_MAI"].records()
    assert km[-1] == {"ma_sp": "3W26JLSM2500", "so_luong": "1", "gia_combo": "649", "freeship": "FALSE",
                      "ap_dung_cho": "tat_ca", "page_id": PAGE}
    assert book.tabs["PAGES"].rows[1][2] == "SM2377,SM2500"
    assert c.post(f"/khai-bao/api/duyet/{ok['id']}", headers=admin, json={"action": "reject"}).status_code == 409
    assert "Đã duyệt" in alerts[-1][0] or "✅" in alerts[-1][0]


def test_old_code_new_post_goes_to_bo_anh(env):
    c, alerts, book = env
    staff, admin = _login(c)
    sub = _sub(code="SM2377", price="599", posts="https://www.facebook.com/reel/2222222222222",
               size_rows=SIZE_ROWS[:1], confirm=True,
               images={"colors": [{"url": "https://x/wh.jpg", "color": "WH"}], "size_send": "https://x/ss.jpg"})
    ok = c.post("/khai-bao/api/gui", headers=staff, json=sub).json()
    assert ok["ok"]
    r = c.post(f"/khai-bao/api/duyet/{ok['id']}", headers=admin, json={"action": "approve"}).json()
    assert r["status"] == "da_duyet"
    bo = book.tabs["BO_ANH"].records()
    assert bo[0]["ma_sp"] == "3W26JLSM2377" and bo[0]["page_id"] == PAGE and bo[0]["post_ids"] == "2222222222222"
    assert bo[0]["mo_ta_anh"] == "ภาพ1: สีขาว (WH)" and bo[0]["link_bang_size"].startswith("may_chu:khai_bao/")
    assert bo[0]["nguoi_khai"] == "Lan"
    sizes = book.tabs["BANG_SIZE"].records()
    # mã đã có: bảng chung giữ nguyên, bảng mới là bảng riêng của page này
    assert [(x["ma_sp_hoac_nhom"], x["size"], x.get("page_id", "")) for x in sizes] ==         [("3W26JLSM2377", "M", ""), ("4W26JLAN281", "M", ""), ("3W26JLSM2377", "L", ""),
         ("3W26JLSM2377", "S", "999"), ("3W26JLSM2377", "M", PAGE)]
    km = book.tabs["KHUYEN_MAI"].records()
    assert km[0]["gia_combo"] == "649" and km[1]["gia_combo"] == "599" and km[1]["page_id"] == PAGE
    assert book.tabs["PAGES"].rows[1][2] == "SM2377"   # đã bán trên page, không đổi
    assert len(book.tabs["SAN_PHAM"].rows) == 2


def test_reject_shows_reason(env):
    c, alerts, _ = env
    staff, admin = _login(c)
    ok = c.post("/khai-bao/api/gui", headers=staff, json=_sub(confirm=True)).json()
    c.post(f"/khai-bao/api/duyet/{ok['id']}", headers=admin, json={"action": "reject", "reason": "Ảnh màu PK sai"})
    rows = c.get("/khai-bao/api/gan-day", headers=staff).json()
    assert rows[0]["status"] == "tu_choi" and rows[0]["note"] == "Ảnh màu PK sai"
    assert "Ảnh màu PK sai" in alerts[-1][0]


def test_staff_pause_and_resume_bot(env, monkeypatch):
    from app.data.sheet_sync import SheetData
    c, alerts, book = env
    staff, _ = _login(c)
    pages = c.get("/khai-bao/api/bot", headers=staff).json()
    assert pages[0]["page_id"] == PAGE and not pages[0]["owner_on"]   # PAGES trong _sheet() không có dang_chay
    assert c.post("/khai-bao/api/bot", json={"page_id": PAGE, "on": False}, headers=staff).status_code == 409

    on = SheetData({"PAGES": [{"page_id": PAGE, "ten_page": "Kanyarat", "dang_chay": "TRUE", "che_do": "live"}]})
    monkeypatch.setattr(routes.sheet_store, "get", lambda: on)
    r = c.post("/khai-bao/api/bot", json={"page_id": PAGE, "on": False}, headers=staff).json()
    assert r["ok"] and not r["running"] and "Tắt bởi Lan" in r["note"]
    head = book.tabs["PAGES"].rows[0]
    row = dict(zip(head, book.tabs["PAGES"].rows[1]))
    assert row["tam_dung"] == "TRUE" and row["tam_dung_ghi_chu"].startswith("Tắt bởi Lan")
    assert "TẮT bot ở page Kanyarat — Lan" in alerts[-1][0]

    on.rows("PAGES")[0]["tam_dung"] = "TRUE"   # bot đã tải lại Sheet
    assert c.get("/khai-bao/api/bot", headers=staff).json()[0]["running"] is False
    r = c.post("/khai-bao/api/bot", json={"page_id": PAGE, "on": True}, headers=staff).json()
    assert r["running"] and dict(zip(head, book.tabs["PAGES"].rows[1]))["tam_dung"] == "FALSE"
    assert c.post("/khai-bao/api/bot", json={"page_id": PAGE, "on": True}).status_code == 401


def test_paused_page_is_not_active():
    from app.data.sheet_sync import SheetData
    d = SheetData({"PAGES": [{"page_id": "1", "dang_chay": "TRUE", "che_do": "live", "tam_dung": "TRUE"},
                             {"page_id": "2", "dang_chay": "TRUE", "che_do": "live", "tam_dung": "FALSE"},
                             {"page_id": "3", "dang_chay": "FALSE", "tam_dung": ""}]})
    assert d.page_active("1") == (False, "live")
    assert d.page_active("2") == (True, "live")
    assert d.page_active("3")[0] is False


# ---------------- agent kiểm duyệt ----------------
FULL_ROWS = [{"size": "M", "chieu_cao_min": "150", "chieu_cao_max": "160", "can_nang_min": "45", "can_nang_max": "54",
              "vong_nguc": "34–36", "rong_vai": "15", "dai_ao": "22,5", "dai_tay": "20"}]
REAL_REVIEW = agent.review


def _rec(**kw):
    d = {"price": 699.0, "post_ids": ["77777777"], "ad_ids": [], "size_rows": FULL_ROWS, "warnings": [],
         "files": {"combined": "x.jpg", "colors": []}, "pos": {"price": 699, "colors": [], "note": ""}, "thai": {}}
    d.update(kw)
    return {"id": 1, "page_id": PAGE, "ma_sp": "3W26JLSM2377", "is_new": False, "data": d}


def test_agent_rules():
    def loi(**kw):
        return agent.rule_check(_rec(**kw), _sheet()).loi
    assert loi() == []
    for price in (648.0, 698.0, 749.0):                               # giá khác POS → chủ shop duyệt, không bắt sửa
        res = agent.rule_check(_rec(price=price), _sheet())
        assert res.loi == [] and "KHÁC giá POS 699" in res.chu[0] and "từ 649 thành" in res.chu[1]
    assert agent.rule_check(_rec(), _sheet()).ok                      # đúng giá POS → tự duyệt được
    assert loi(files={"colors": []}) == ["Thiếu ảnh tổng hợp các màu."]
    assert loi(files={"colors": [{"color": "BL"}]}) == []             # 1 màu: không cần ảnh tổng hợp
    assert "Chưa có bảng size" in loi(size_rows=[])[0]                # mã chưa có bảng size nào
    miss = loi(size_rows=SIZE_ROWS)                                   # thiếu chiều cao, rộng vai, dài tay
    assert len(miss) == 3 and "chiều cao (tất cả các size)" in miss[0]
    notes = agent.rule_check(_rec(warnings=["Chưa có ảnh feedback.", "Giá khai x"]), _sheet())
    assert notes.ok and notes.ghi_chu == ["Duyệt sẽ ĐỔI GIÁ page này từ 649 thành 699 baht.", "Chưa có ảnh feedback."]


def test_agent_size_standard():
    quan = {"size": "M", "chieu_cao_min": "150", "can_nang_max": "54", "vong_eo": "26–27", "dai_quan": "39"}
    assert agent.size_errors([quan], "quan") == ["Bảng size thiếu rộng ống quần (tất cả các size)."]
    no_sleeve = [{**FULL_ROWS[0], "dai_tay": ""}]
    assert agent.size_errors(no_sleeve, "ao") and not agent.size_errors(no_sleeve, "ao", sleeveless=True)
    assert "lớn hơn max" in agent.size_errors([{**FULL_ROWS[0], "can_nang_min": "60"}], "ao")[0]


def test_agent_dress_needs_sleeve():
    vay = {"size": "M", "chieu_cao_min": "150", "can_nang_max": "54", "vong_nguc": "36", "dai_vay": "40"}
    assert agent.size_errors([vay], "vay") == ["Bảng size thiếu dài tay (tất cả các size)."]
    assert agent.size_errors([vay], "vay", sleeveless=True) == []


def _sheet_with(bo_anh=(), **sp):
    return SheetData({"PAGES": [{"page_id": PAGE, "ten_page": "K", "ma_sp_ban": "SM2377"}],
                      "SAN_PHAM": [{"ma_sp": "3W26JLSM2377", **sp}],
                      "BANG_SIZE": [{"ma_sp_hoac_nhom": "SM2377", "size": "M"}], "BO_ANH": list(bo_anh)})


def test_parts_the_page_already_has_are_optional():
    old = {"ma_sp": "SM2377", "page_id": PAGE, "post_ids": "1", "anh_mat_sau": "back.jpg", "mo_ta_mat_sau": "หลัง",
           "anh_feedback": "fb.jpg", "link_bang_size": "size.jpg"}

    def have(sh):
        cat = Catalog(sh, None, PAGE)
        return checks.have_info(cat, cat.get("SM2377"))
    full = {"size": True, "size_send": True, "back": True, "feedback": True, "best": True}
    assert have(_sheet_with([old], mau_ban_chay="WH")) == full
    assert have(_sheet_with([], mau_ban_chay="WH", anh_mat_sau="b", anh_feedback="f", link_bang_size="s")) == full
    assert not have(_sheet_with([{**old, "page_id": "999"}]))["back"]             # page khác có, page này chưa
    star = {"ma_sp": "SM2377", "page_id": PAGE, "post_ids": "*"}                  # page cố ý để trống
    assert not have(_sheet_with([star], anh_mat_sau="b"))["back"]

    images = {"colors": [{"url": "x", "color": c} for c in ("WH", "BL", "PK")], "combined": "x"}
    sub = {"price": 699, "posts": "99999999", "images": images}

    def warns(sh):
        cat = Catalog(sh, None, PAGE)
        return checks.validate(sub, POS_OLD, cat, {"page_id": PAGE})
    assert warns(_sheet_with([old])) == ([], [])
    assert len(warns(_sheet_with())[1]) == 3     # chưa có: bảng size gửi khách, mặt sau, feedback


def test_new_post_reuses_photos_of_same_page(env, monkeypatch):
    c, _, book = env
    sh = _sheet_with([{"ma_sp": "SM2377", "page_id": PAGE, "post_ids": "1", "anh_mat_sau": "back.jpg",
                       "mo_ta_mat_sau": "หลัง", "anh_feedback": "fb.jpg", "link_bang_size": "size.jpg"}])
    monkeypatch.setattr(routes.sheet_store, "get", lambda: sh)
    monkeypatch.setattr(routes.sheet_store, "refresh", lambda: sh)
    _use_agent(monkeypatch)
    staff, _ = _login(c)
    assert c.get(f"/khai-bao/api/ma?page_id={PAGE}&code=sm2377", headers=staff).json()["have"]["back"]
    sub = _sub(code="SM2377", price="699", posts="2222222222222", size_rows=[], best_colors=["BL"], confirm=True,
               images={"colors": [{"url": "https://x/wh.jpg", "color": "WH"}], "combined": "https://x/c.jpg"})
    i = c.post("/khai-bao/api/gui", headers=staff, json=sub).json()["id"]
    assert _status(c, staff, i)["status"] == "da_duyet" and _status(c, staff, i)["ten_page"] == "K"
    row = book.tabs["BO_ANH"].records()[-1]
    assert (row["anh_mat_sau"], row["mo_ta_mat_sau"], row["anh_feedback"], row["link_bang_size"]) == \
        ("back.jpg", "หลัง", "fb.jpg", "size.jpg")
    assert book.tabs["SAN_PHAM"].records()[0]["mau_ban_chay"] == "BL"


def test_agent_blocks_post_already_declared():
    def loi(ma, page):
        sh = _sheet()
        sh.tabs["BO_ANH"] = [{"ma_sp": ma, "page_id": page, "post_ids": "77777777"}]
        return agent.rule_check(_rec(), sh).loi
    assert "đã khai cho mã 4W26JLAK275" in loi("4W26JLAK275", "999")[0]
    assert "đã khai cho mã này rồi" in loi("SM2377", PAGE)[0]
    assert loi("3W26JLSM2377", "999") == []


def _use_agent(monkeypatch, seen=None, error=None):
    sent = []

    async def ask(content, schema, max_tokens=0):
        sent.append(content)
        if error:
            raise error
        return {"loi": [], "loi_tieng_thai": [], "khong_tay": False, "ghi_chu": [], **(seen or {})}
    monkeypatch.setattr(agent, "review", REAL_REVIEW)
    monkeypatch.setattr(ai, "_ask", ask)
    return sent


def _post(c, staff, **kw):
    r = c.post("/khai-bao/api/gui", headers=staff, json=_sub(confirm=True, size_rows=FULL_ROWS, price="699", **kw))
    return r.json()["id"]


def _status(c, staff, i):
    return next(r for r in c.get("/khai-bao/api/gan-day", headers=staff).json() if r["id"] == i)


def test_agent_auto_approves(env, monkeypatch):
    c, alerts, book = env
    sent = _use_agent(monkeypatch)
    staff, _ = _login(c)
    i = _post(c, staff)
    assert _status(c, staff, i)["status"] == "da_duyet"
    assert book.tabs["SAN_PHAM"].records()[-1]["ma_sp"] == "3W26JLSM2500"
    assert len(alerts) == 1 and "Agent đã tự duyệt" in alerts[0][0]
    labels = [x["text"] for x in sent[0] if x["type"] == "text"]
    assert "[Ô ảnh màu WH]" in labels and "[Ô ảnh bảng size gửi khách]" in labels and "เสื้อเชิ้ต" in labels[-1]


def test_agent_returns_to_staff_then_fixed(env, monkeypatch):
    c, alerts, book = env
    _use_agent(monkeypatch, {"loi": [{"o": "Ảnh màu PK", "van_de": "ảnh <xanh>", "cach_sua": "đổi ảnh"}]})
    staff, _ = _login(c)
    i = _post(c, staff)
    st = _status(c, staff, i)
    assert st["status"] == "can_sua" and st["note"] == "Ảnh màu PK: ảnh <xanh> → đổi ảnh"
    assert len(book.tabs["SAN_PHAM"].rows) == 2   # chưa ghi gì
    text, buttons = alerts[-1]
    assert "CẦN SỬA" in text and "&lt;xanh&gt;" in text
    assert [b["url"] for b in buttons] == [f"https://bot.test/khai-bao?sua={i}", f"https://bot.test/khai-bao?dung={i}"]
    pre = c.get(f"/khai-bao/api/sua/{i}", headers=staff).json()
    assert pre["images"]["colors"][2] == {"url": "https://x/pk.jpg", "color": "PK"} and pre["loi"]

    _use_agent(monkeypatch)
    j = _post(c, staff, replaces=i)
    assert _status(c, staff, j)["status"] == "da_duyet" and _status(c, staff, i)["status"] == "thay_the"


def test_agent_dispute_goes_to_owner(env, monkeypatch):
    c, alerts, _ = env
    _use_agent(monkeypatch, {"loi": [{"o": "Ảnh", "van_de": "sai", "cach_sua": ""}]})
    staff, admin = _login(c)
    i = _post(c, staff)
    assert c.post(f"/khai-bao/api/khieu-nai/{i}", headers=staff, json={"reason": " "}).status_code == 400
    assert c.post(f"/khai-bao/api/khieu-nai/{i}", headers=staff, json={"reason": "ảnh đúng màu hồng"}).json()["ok"]
    assert _status(c, staff, i)["status"] == "cho_duyet"
    assert "ảnh đúng màu hồng" in alerts[-1][0] and "Agent báo: Ảnh: sai" in alerts[-1][0]
    assert alerts[-1][1][0]["text"] == "Xem & duyệt"
    thai = c.get(f"/khai-bao/api/duyet/{i}", headers=admin).json()["data"]["thai"]
    r = c.post(f"/khai-bao/api/duyet/{i}", headers=admin, json={"action": "approve", "thai": thai}).json()
    assert r["status"] == "da_duyet"


def test_agent_never_approves_when_unsure(env, monkeypatch):
    c, alerts, book = env
    staff, _ = _login(c)
    _use_agent(monkeypatch, error=RuntimeError("hết tiền"))
    assert _status(c, staff, _post(c, staff))["status"] == "cho_duyet"
    _use_agent(monkeypatch, {"loi_tieng_thai": ["chất liệu sai"]})
    assert _status(c, staff, _post(c, staff))["status"] == "cho_duyet" and "chất liệu sai" in alerts[-1][0]
    _use_agent(monkeypatch)

    def broken(sub):
        raise RuntimeError("Google lỗi")
    monkeypatch.setattr(apply, "apply", broken)
    assert _status(c, staff, _post(c, staff))["status"] == "cho_duyet" and "Google lỗi" in alerts[-1][0]
    assert len(book.tabs["SAN_PHAM"].rows) == 2


def test_agent_price_differs_goes_to_owner(env, monkeypatch):
    c, alerts, book = env
    _use_agent(monkeypatch)
    staff, _ = _login(c)
    i = c.post("/khai-bao/api/gui", headers=staff, json=_sub(confirm=True, size_rows=FULL_ROWS, price="689")).json()["id"]
    assert _status(c, staff, i)["status"] == "cho_duyet" and len(book.tabs["SAN_PHAM"].rows) == 2
    assert "Giá khai 689 baht KHÁC giá POS 699 baht" in alerts[-1][0] and alerts[-1][1][0]["text"] == "Xem & duyệt"


def test_agent_recovers_after_restart(env, monkeypatch):
    import asyncio
    c, alerts, _ = env
    staff, _ = _login(c)
    i, j = _post(c, staff), _post(c, staff)
    store.update(worker._conn, i, status="dang_kiem")
    store.update(worker._conn, j, status="dang_ghi")
    _use_agent(monkeypatch)
    assert asyncio.run(routes.recover()) == [i]
    assert _status(c, staff, i)["status"] == "da_duyet" and _status(c, staff, j)["status"] == "cho_duyet"
