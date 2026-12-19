"""Chạy thử bot trên một hội thoại THẬT, không gửi gì, không ghi Sheet.

Chạy:  python scripts/dry_run.py <page_id> <conversation_id> [--fixtures]
  --fixtures : dùng dữ liệu mẫu trong tests/fixtures.py thay cho Google Sheet
In ra: câu bot định trả lời, các việc định làm (thẻ, ảnh, đơn), các tool đã gọi, chi phí.
"""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, worker  # noqa: E402
from app.data import sheet_sync  # noqa: E402
from app.store import db  # noqa: E402


async def main(page_id: str, conv_id: str, use_fixtures: bool) -> None:
    if use_fixtures:
        from tests.fixtures import SHEET
        tabs = {**SHEET, "PAGES": [{"page_id": page_id, "ten_page": "dry-run", "dang_chay": "TRUE",
                                    "che_do": "shadow", "xung_ho_mac_dinh": "nu"}]}
        data = sheet_sync.SheetData(tabs)
    else:
        data = sheet_sync.store.refresh()
        tabs = {k: list(v) for k, v in data.tabs.items()}
        tabs["PAGES"] = [{**(data.page(page_id) or {"page_id": page_id}), "dang_chay": "TRUE", "che_do": "shadow"}]
        data = sheet_sync.SheetData(tabs)
    sheet_sync.store.get = lambda: data                      # không đọc lại Sheet

    captured = {}
    worker._shadow_log = lambda *a: captured.update(args=a)  # không ghi SHADOW_LOG
    worker.init(db.connect(Path(tempfile.mkdtemp())))       # DB tạm, không đụng dữ liệu thật
    config.DEBOUNCE_SECONDS = 0
    await worker.process(page_id, conv_id)
    if not captured:
        print("Bot không xử lý (page tắt / không có tin khách mới).")
        return
    _, _, last_texts, imgs, reply, ctx, result, notes, ctype = captured["args"]
    print("=== KHÁCH (cụm tin mới nhất) ===\n" + "\n".join(last_texts) + (f"\n[ảnh] {imgs}" if imgs else ""))
    print(f"\n=== BOT ĐỊNH TRẢ LỜI (khách {ctype}) ===\n{reply}")
    print("\n=== VIỆC ĐỊNH LÀM ===\n" + json.dumps(ctx.actions, ensure_ascii=False, indent=1, default=str)[:3000])
    print("\n=== TOOL ĐÃ GỌI ===")
    for c in result.tool_calls:
        print(f"- {c['tool']} {json.dumps(c['input'], ensure_ascii=False)} -> "
              f"{json.dumps(c['output'], ensure_ascii=False, default=str)[:400]}")
    print(f"\nToken: {result.usage}  Chi phí: ${result.cost_usd:.5f}  Ghi chú: {notes}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1], sys.argv[2], "--fixtures" in sys.argv))
