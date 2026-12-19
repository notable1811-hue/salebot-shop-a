"""Review 24/11 (Wanwan Style): địa chỉ đọc sai 1 chữ từ ảnh, không bắt khách gõ lại, ghi chú giao hàng."""
import asyncio

from app.agent.tools import ToolContext, run_tool
from app.pancake.pos_api import PosClient
from tests.fixtures import FakePos, catalog

PROV = [{"id": "66_R1908790", "name": "นครราชสีมา/Nakhon Ratchasima"}, {"id": "p2", "name": "ขอนแก่น"}]
DIST = [{"id": "66_R125", "name": "ขามทะเลสอ/Kham Thale So", "postcode": ["30280"]},
        {"id": "66_R126", "name": "ขามสะแกแสง", "postcode": ["30290"]},
        {"id": "66_R127", "name": "โชคชัย", "postcode": ["30190"]}]
COMM = {"66_R125": [{"id": "c1", "name": "โป่งแดง", "postcode": ["30280"]}, {"id": "c2", "name": "ขามทะเลสอ"}],
        "66_R126": [{"id": "c3", "name": "โนนเมือง"}], "66_R127": [{"id": "c4", "name": "โชคชัย"}]}


class GeoPos(PosClient):
    def __init__(self):
        pass

    async def _geo_list(self, path, params):
        if path == "provinces":
            return PROV
        if path == "districts":
            return DIST if params["province_id"] == "66_R1908790" else []
        return COMM.get(params["district_id"], [])


def resolve(*a):
    return asyncio.run(GeoPos().resolve_address(*a))


def test_exact_address_still_ok():
    r = resolve("นครราชสีมา", "ขามทะเลสอ", "โป่งแดง", "30280")
    assert r["ok"] and r["district_id"] == "66_R125" and r["commune_id"] == "c1"


def test_misread_district_fixed_by_subdistrict_and_postcode():
    r = resolve("นครราชสีมา", "ชามทะเลสอ", "โป่งแดง", "30280")    # ข đọc thành ช
    assert r["ok"] and r["district_id"] == "66_R125" and r["matched"]["district"].startswith("ขามทะเลสอ")


def test_misread_subdistrict_without_postcode_only_if_unique():
    assert resolve("นครราชสีมา", "ขามทะเลสอ", "โปงแดง", "30280")["ok"]
    r = resolve("นครราชสีมา", "ขามทะเลสอ", "โปงแดง", "")
    assert r["ok"] and r["commune_id"] == "c1" and r["postcode"] == "30280"
    assert not resolve("นครราชสีมา", "ขามทะเลสอ", "โคกแดง", "")["ok"]
    assert not resolve("นครราชสีมา", "ชามทะเลสอ", "โป่งแดง", "")["ok"]   # huyện sai thì vẫn cần mã bưu điện


def test_misread_district_wrong_postcode_not_guessed():
    r = resolve("นครราชสีมา", "ชามทะเลสอ", "โป่งแดง", "30190")
    assert not r["ok"] and r["error"] == "district_not_found"
    assert not resolve("นครราชสีมา", "อำเภออื่น", "โป่งแดง", "30280")["ok"]


class FailGeo(FakePos):
    async def resolve_address(self, *a):
        return {"ok": False, "error": "district_not_found"}


ARGS = {"customer_name": "คุณสมศรี ทดสอบ", "phone": "0810000001", "address_detail": "9 หมู่ 1 บ้านทดสอบ",
        "subdistrict": "โป่งแดง", "district": "ชามทะเลสอ", "province": "กรุงเทพมหานคร", "postcode": "30280",
        "items": [{"code": "PL727", "color": "BU", "size": "L", "qty": 1}], "discount_level": 0}


def test_address_error_hands_off_and_notifies_customer():
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=FailGeo(), mode="live")
    out = asyncio.run(run_tool(c, "create_order", {**ARGS, "province": "นครราชสีมา"}))
    assert not out["ok"] and "retype" in out["instruction"] and c.address_failed
    asyncio.run(run_tool(c, "handoff_to_sale", {"reason": "Địa chỉ không khớp POS: คุณสมศรี 0810000001 …"}))
    assert c.actions[-1]["type"] == "handoff" and c.actions[-1]["notify_customer"] is True


def test_normal_handoff_does_not_notify():
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=FakePos(), mode="live")
    asyncio.run(run_tool(c, "handoff_to_sale", {"reason": "Khách cần gấp ngày mai"}))
    assert c.actions[-1]["notify_customer"] is False


def test_delivery_note_goes_into_address():
    c = ToolContext(page_id="p", conv_id="c", customer_type="moi", catalog=catalog(), pos=FakePos(), mode="shadow")
    out = asyncio.run(run_tool(c, "create_order", {**ARGS, "delivery_note": "บ้านสีชมพู"}))
    assert out["ok"]
    assert c.actions[-1]["payload"]["shipping_address"]["address"] == "9 หมู่ 1 บ้านทดสอบ (บ้านสีชมพู)"


def test_sheet_tab_error_keeps_old_rows():
    from app.data import sheet_sync

    class WS:
        def __init__(self, name, fail):
            self.name, self.fail = name, fail

        def get_all_values(self):
            if self.fail:
                raise ValueError("Google lỗi")
            return [["page_id"], ["1"]] if self.name == "PAGES" else [["ma_sp_hoac_nhom", "size"], ["X", "M"]]

    class SH:
        def __init__(self, fail):
            self.fail = fail

        def worksheet(self, name):
            return WS(name, self.fail and name == "BANG_SIZE")

    st = sheet_sync.SheetStore() if hasattr(sheet_sync, "SheetStore") else type(sheet_sync.store)()
    st._open = lambda: SH(False)
    assert len(st.refresh().rows("BANG_SIZE")) == 1
    st._open = lambda: SH(True)
    assert st.refresh().rows("BANG_SIZE") == [{"ma_sp_hoac_nhom": "X", "size": "M"}]


# ---- Review 24/11 chiều (Ele Menswear): "อำเภอ เมือง" → huyện trung tâm tỉnh ----
class SskPos(PosClient):
    def __init__(self):
        pass

    async def _geo_list(self, path, params):
        if path == "provinces":
            return [{"id": "s", "name": "ศรีสะเกษ/ Si Sa Ket"}, {"id": "b", "name": "กรุงเทพมหานคร/ Bangkok"},
                    {"id": "n", "name": "นครราชสีมา"}]
        if path == "districts":
            return {"s": [{"id": "mc", "name": "เมืองจันทร์/ Mueang Chan", "postcode": [33120]},
                          {"id": "ms", "name": "เมืองศรีสะเกษ/ Mueang Sisaket", "postcode": [33000]}],
                    "b": [{"id": "dm", "name": "ดอนเมือง/ Don Mueang", "postcode": [10210]}],
                    "n": [{"id": "my", "name": "เมืองยาง", "postcode": [30270]},
                          {"id": "mn", "name": "เมืองนครราชสีมา", "postcode": [30000]}]}[params["province_id"]]
        return {"mc": [{"id": "c0", "name": "เมืองจันทร์"}],
                "ms": [{"id": "c9", "name": "โพธิ์ใหญ่"}, {"id": "c1", "name": "โพธิ์/ Pho"}],
                "dm": [{"id": "c2", "name": "สีกัน"}],
                "my": [{"id": "c3", "name": "ในเมือง"}],
                "mn": [{"id": "c4", "name": "ในเมือง"}]}[params["district_id"]]


def ssk(*a):
    return asyncio.run(SskPos().resolve_address(*a))


def test_plain_mueang_is_province_capital():
    for d in ("เมือง", "อ.เมือง", "อำเภอ เมือง", "เมืองศรีสะเกษ"):
        r = ssk("ศรีสะเกษ", d, "โพธิ์", "33000")
        assert r["ok"] and r["district_id"] == "ms" and r["commune_id"] == "c1", d


def test_named_mueang_district_still_exact():
    assert ssk("ศรีสะเกษ", "เมืองจันทร์", "เมืองจันทร์", "33120")["district_id"] == "mc"


def test_plain_mueang_same_commune_uses_postcode_then_capital():
    assert ssk("นครราชสีมา", "เมือง", "ในเมือง", "30270")["district_id"] == "my"
    assert ssk("นครราชสีมา", "เมือง", "ในเมือง", "30000")["district_id"] == "mn"
    assert ssk("นครราชสีมา", "เมือง", "ในเมือง", "")["district_id"] == "mn"
    assert ssk("นครราชสีมา", "เมือง", "ในเมือง", "40000")["error"] == "postcode_mismatch"


def test_plain_mueang_not_don_mueang_without_proof():
    assert not ssk("กรุงเทพมหานคร", "เมือง", "สีกัน", "10200")["ok"]   # xã + mã bưu điện phải khớp mới nhận


def test_sheet_reads_rows_shifted_right_and_ignores_unnamed_columns():
    """04/12: duyệt SM2067 qua /khai-bao, Google ghi dòng mới lệch sang phải 8 cột → cả tab SAN_PHAM hỏng."""
    from app.data import sheet_sync

    class WS:
        def get_all_values(self):
            return [["ma_sp", "ten", "", "", ""],
                    ["SM1", "a", "", "", ""],
                    ["", "", "", "", ""],
                    ["", "", "SM2", "b", ""]]
    rows, fixed = sheet_sync._records(WS())
    assert rows == [{"ma_sp": "SM1", "ten": "a"}, {"ma_sp": "SM2", "ten": "b"}] and fixed == 1
