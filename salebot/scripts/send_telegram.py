"""Gửi nội dung 1 file văn bản vào 1 nhóm Telegram (dùng cho báo cáo review/Master Sale 20h).

Chạy trong container:  python -m scripts.send_telegram <chat_id> <đường_dẫn_file>
Tự cắt thành nhiều tin nếu dài hơn giới hạn 4096 ký tự của Telegram (cắt ở chỗ xuống dòng).
Gửi chữ thường, không parse_mode, để ký tự lạ trong hội thoại khách không làm hỏng tin.
"""
import sys

import httpx

from app import config

LIMIT = 4000


def chunks(text: str, limit: int = LIMIT) -> list[str]:
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:  # 1 dòng quá dài thì cắt cứng
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) > limit:
            out.append(cur)
            cur = ""
        cur += line
    if cur.strip():
        out.append(cur)
    return [c.rstrip() for c in out if c.strip()]


def main(chat_id: str, path: str) -> None:
    if not config.TELEGRAM_BOT_TOKEN:
        sys.exit("Thiếu TELEGRAM_BOT_TOKEN")
    text = open(path, encoding="utf-8").read()
    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage"
    with httpx.Client(timeout=30) as h:
        for i, part in enumerate(chunks(text), 1):
            r = h.post(url, json={"chat_id": chat_id, "text": part, "disable_web_page_preview": True})
            if r.status_code != 200:
                sys.exit(f"Tin {i} lỗi {r.status_code}: {r.text[:300]}")
            print(f"Đã gửi tin {i}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Cách dùng: python -m scripts.send_telegram <chat_id> <file>")
    main(sys.argv[1], sys.argv[2])
