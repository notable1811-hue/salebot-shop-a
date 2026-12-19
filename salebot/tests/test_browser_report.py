"""Báo cáo nick phụ 22h: ghi nhật ký + nội dung báo cáo."""
import asyncio
from datetime import datetime, timedelta, timezone

from app import browser_report, config
from app.store import db

NOW = datetime(2026, 12, 5, 22, 0, tzinfo=config.TZ)
OK = {"ok": True, "facebook_login": True, "pancake_login": True}


def _add(conn, hours_ago, page, conv, kind, ok, detail=""):
    at = (NOW - timedelta(hours=hours_ago)).astimezone(timezone.utc).isoformat()
    db.execute(conn, "INSERT INTO browser_log VALUES (?,?,?,?,?,?)", (at, page, conv, kind, ok, detail))


def _build(conn, status=OK):
    return asyncio.run(browser_report.build(conn, NOW, status=status))


def test_report_counts_and_reasons(tmp_path):
    conn = db.connect(tmp_path)
    _add(conn, 1, "P1", "P1_a", "text", 1)
    _add(conn, 1, "P1", "P1_a", "images", 1)
    _add(conn, 2, "P2", "P2_b", "text", 0, "Trình duyệt gửi lỗi: Tin bị báo đỏ. Lý do: (#551) This person isn't available")
    _add(conn, 3, "P2", "P2_c", "text", 0, "Nick phụ đã bị đăng xuất khỏi Pancake")
    _add(conn, 4, "P1", "P1_d", "trung", 1)
    _add(conn, 30, "P1", "P1_old", "text", 0, "cũ hơn 24 giờ")   # ngoài khoảng báo cáo
    t = _build(conn)
    assert "Tin chữ: 1/3 tới khách" in t and "Tin ảnh: 1/1 tới khách" in t
    assert "Tránh gửi trùng: 1 lần" in t
    assert "#551" in t and "mất đăng nhập" in t and "P1_old" not in t
    assert "https://pancake.vn/P2?c_id=P2_b" in t
    assert "✅" in t


def test_no_activity_and_login_problem(tmp_path):
    conn = db.connect(tmp_path)
    t = _build(conn, {**OK, "pancake_login": False})
    assert "không phải gửi thay tin nào" in t and "⚠️ Nick phụ mất đăng nhập Pancake" in t


def test_record_writes_row(tmp_path):
    conn = db.connect(tmp_path)
    browser_report.record(conn, "P1", "P1_a", "text", False, "x" * 900)
    r = db.one(conn, "SELECT page_id, kind, ok, length(detail) FROM browser_log")
    assert r == ("P1", "text", 0, 500)


def test_reason_group():
    g = browser_report.reason_group
    assert g("Mở Pancake 2 lần không thấy ô soạn tin").startswith("Không mở được")
    assert g("(#10) This message is sent outside of allowed window").startswith("Quá 24 giờ")
    assert g("Trình duyệt đã bấm gửi nhưng tin không tới khách (Facebook từ chối)").startswith("Bấm gửi được")
    assert g("(#10) Messenger hiện kiểm soát đoạn chat khi người dùng đang trong quy trình").startswith("Khách đang trong")
    assert g("(#10) something else") == "Facebook không cho gửi lúc này (#10)"
    assert g("abc") == "Lỗi khác"
