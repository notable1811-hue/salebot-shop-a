"""Báo cáo chi phí AI mỗi tối: số bot tự đếm + số chính xác từ Anthropic (giả lập)."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

from app import config, cost_report
from app.agent import runner
from app.store import db

NOW = datetime(2026, 12, 4, 21, 0, tzinfo=config.TZ)


import pytest


@pytest.fixture(autouse=True)
def _no_tax(monkeypatch):
    monkeypatch.setattr(config, "COST_TAX_RATE", 0.0)   # các test số liệu tính chưa thuế; thuế test riêng


def _conn(tmp_path):
    conn = db.connect(tmp_path)
    db.add_cost(conn, "2026-12-04", 1.0)
    db.add_cost(conn, "2026-12-04", 0.5)
    db.add_cost(conn, "2026-12-03", 2.8)
    db.add_extra_cost(conn, "2026-12-04", "dich", 0.02)
    # 01:00 UTC ngày 4 = 08:00 giờ Thái ngày 4; 20:00 UTC ngày 3 = 03:00 giờ Thái ngày 4
    for at, page, usd in [("2026-12-04T01:00:00+00:00", "p1", 1.0), ("2026-12-03T20:00:00+00:00", "p2", 0.5)]:
        db.execute(conn, "INSERT INTO drafts (at, page_id, cost_usd) VALUES (?, ?, ?)", (at, page, usd))
    return conn


def test_extra_cost_counts_toward_daily_limit(tmp_path):
    conn = _conn(tmp_path)
    assert abs(db.cost_today(conn, "2026-12-04") - 1.52) < 1e-9
    b = cost_report.bot_day(conn, "2026-12-04")
    assert b["turns"] == 2 and abs(b["total"] - 1.52) < 1e-9
    assert [p for p, _, _ in b["pages"]] == ["p1", "p2"]   # cả 2 tin đều thuộc ngày 4 giờ Thái


def test_record_extra_uses_model_price(tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr(runner, "cost_sink", lambda kind, usd: got.append((kind, usd)))
    runner.record_extra("khai_bao", "claude-opus-5-5", NS(input_tokens=1_000_000, output_tokens=0,
                                                          cache_read_input_tokens=0, cache_creation_input_tokens=0))
    runner.record_extra("dich", "claude-haiku-5-5", NS(input_tokens=0, output_tokens=1_000_000))
    assert got == [("khai_bao", 4.0), ("dich", 0.5)]


def test_report_without_admin_key(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_ADMIN_KEY", "")
    text = asyncio.run(cost_report.build(_conn(tmp_path), NOW))
    assert "Hôm nay (bot tự đếm, đến 21:00): $1.52" in text
    assert "1 lần" in text and "cần khóa Admin API" in text
    assert "Dự kiến tháng 12" in text and "(bot đếm)" in text


class _FakePage:
    def __init__(self, items, refreshed):
        self.items, self.data_refreshed_at = items, refreshed

    def __aiter__(self):
        async def gen():
            for i in self.items:
                yield i
        return gen()


def test_report_with_anthropic_numbers(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_ADMIN_KEY", "sk-ant-admin-x")
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-api-abcd")
    seen = {}

    def item(utc_hour: datetime, cents: str, key="k1"):
        return NS(starting_at=utc_hour, cost=NS(amount=cents), group=NS(api_key_id=key))

    # 16:00 UTC ngày 3 = 23:00 ngày 3 giờ Thái; 17:00 UTC ngày 3 = 00:00 ngày 4 giờ Thái
    items = [item(datetime(2026, 12, 3, 16, tzinfo=timezone.utc), "290.5"),
             item(datetime(2026, 12, 3, 17, tzinfo=timezone.utc), "100"),
             item(datetime(2026, 11, 30, 5, tzinfo=timezone.utc), "1000")]
    refreshed = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)   # 17:00 ngày 4 giờ Thái

    class Cost:
        async def list(self, **kw):
            seen.update(kw)
            return _FakePage(items, refreshed)

    class Keys:
        def list(self, **kw):
            return _FakePage([NS(id="k1", name="salebot", partial_key_hint="sk-ant-api...abcd")], None)

    fake = NS(beta=NS(organization=NS(analytics=NS(cost=Cost()), api_keys=Keys())))
    monkeypatch.setattr(cost_report.anthropic, "AsyncAnthropic", lambda **kw: fake)
    text = asyncio.run(cost_report.build(_conn(tmp_path), NOW))
    assert seen["time_bucket_width"] == "1h"
    assert seen["starting_at"] == datetime(2026, 11, 26, 17, tzinfo=timezone.utc)   # 00:00 27/11 giờ Thái
    assert "• 03/12: $2.90" in text and "bot đếm $2.80" in text
    assert "• 30/11: $10.00" in text
    assert "Hôm nay đến 17:00: $1.00" in text
    assert "Tháng 12 đến nay: $3.90" in text
    assert "(Anthropic)" in text


def test_loop_sends_once_per_day(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    sent = []

    async def fake_send(c, now=None):
        sent.append(now)
    monkeypatch.setattr(cost_report, "send", fake_send)
    calls = {"n": 0}

    async def fake_sleep(s):
        calls["n"] += 1
        if calls["n"] > 3:
            raise asyncio.CancelledError

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW + timedelta(minutes=calls["n"])
    monkeypatch.setattr(cost_report, "datetime", FakeDT)
    monkeypatch.setattr(cost_report.asyncio, "sleep", fake_sleep)
    try:
        asyncio.run(cost_report.loop(conn))
    except asyncio.CancelledError:
        pass
    assert len(sent) == 1 and db.report_sent(conn, cost_report.REPORT, "2026-12-04")


def test_report_amounts_include_tax(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_ADMIN_KEY", "")
    monkeypatch.setattr(config, "COST_TAX_RATE", 0.10)
    monkeypatch.setattr(config, "USD_VND", 26300)
    text = asyncio.run(cost_report.build(_conn(tmp_path), NOW))
    assert "đã gồm 10% thuế" in text
    assert "Hôm nay (bot tự đếm, đến 21:00): $1.67 ≈ 44.000đ" in text   # 1.52 × 1.1 = 1.672
    assert "Giới hạn bot tự dừng $15.00/ngày (chưa thuế)" in text
