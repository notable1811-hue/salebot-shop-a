"""Xem / gửi ngay báo cáo chi phí AI (bình thường bot tự gửi lúc COST_REPORT_HOUR giờ Thái mỗi tối).

Chạy trong container:  python -m scripts.cost_report          → chỉ in ra màn hình
                       python -m scripts.cost_report --send   → gửi Telegram luôn
"""
import asyncio
import sys

from app import config, cost_report
from app.data.sheet_sync import store as sheet_store
from app.store import db


async def main() -> None:
    try:
        sheet_store.refresh()   # để có tên page
    except Exception:
        pass
    conn = db.connect(config.DATA_DIR)
    if "--send" in sys.argv:
        print(await cost_report.send(conn))
    else:
        print(await cost_report.build(conn))


if __name__ == "__main__":
    asyncio.run(main())
