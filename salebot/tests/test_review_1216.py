"""Review 16/12 (anh duyệt 1-2-3): bot quên size đã chốt; khách đòi tên người nhận; "ไซร์44"."""
import json

from app import worker
from app.agent import prompt
from app.store import db
from tests.test_tools import ctx, run


def test_size_number_is_inches():
    assert worker.size_inches(["ไซร์44สมศรีทดสอบ9ม.1ต.บางตะบูน"]) == [44]
    assert worker.size_inches(["size 36 ครับ", "เบอร์ 32"]) == [36, 32]
    assert worker.size_inches(["ไซส์ 55 กก", "ไซส์ 2XL", "ไซส์ 99"]) == []


def test_recommended_size_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "_conn", db.connect(tmp_path))
    calls = [{"tool": "recommend_size", "input": {"code": "SM2453", "chest": 46, "height_cm": None},
              "output": {"size": "3XL", "status": "ok"}}]
    db.execute(worker._conn, "INSERT INTO drafts (at, conv_id, tool_calls) VALUES (?,?,?)",
               (db.now_iso(), "c1", json.dumps(calls)))
    assert worker.recommended_size_24h("c1") == {"code": "SM2453", "size": "3XL", "from_measurements": {"chest": 46}}
    assert worker.recommended_size_24h("c2") is None


def test_no_name_uses_facebook_name():
    c = ctx()
    c.facebook_name = "Somsri Test"
    args = {"customer_name": "", "phone": "0860000007", "address_detail": "11/1 หมู่ 2", "subdistrict": "s",
            "district": "d", "province": "กรุงเทพมหานคร", "postcode": "10110",
            "items": [{"code": "SM1896", "color": "GN", "size": "L", "qty": 1}], "discount_level": 0,
            "customer_confirmed_summary": True}
    out = run(c, "create_order", args)
    assert "missing_name" not in str(out)
    c2 = ctx()
    assert "missing_name" in str(run(c2, "create_order", dict(args, customer_name="")))


def test_prompt_rules():
    for k in ("size_already_recommended_24h", "customer_size_number_inches", "customer_facebook_name as customer_name"):
        assert k in prompt.BASE
