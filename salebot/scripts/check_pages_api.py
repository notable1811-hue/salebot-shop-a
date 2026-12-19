"""Kiểm chứng Pancake Pages API — CHỈ ĐỌC.

Chạy:  python scripts/check_pages_api.py <page_id> [<page_id> ...]
Cần:   PAGE_TOKEN_<page_id> trong .env

Đọc: danh sách thẻ (tag_id), 5 hội thoại gần nhất (có ad_ids?), tin nhắn của 1 hội thoại.
Kết quả thô lưu ở data/api_checks/ (thư mục không commit).
"""
import os
import sys

from dotenv import load_dotenv

from _http import get, save

V1 = "https://pages.fm/api/public_api/v1"
V2 = "https://pages.fm/api/public_api/v2"

# Thẻ mà bot cần dùng hoặc cần đọc để dừng (mục 5 kế hoạch)
NEEDED_TAGS = [
    "Salebot phm", "Salebot tvm", "Salebot chốt", "Salebot phc", "Salebot tvc", "Salebot cs",
    "POS", "đắt", "Cần sale", "sale 1", "sale 2", "sale 3",
    "sale 1 chốt", "sale 2 chốt", "sale 3 chốt", "MÃ TEST", "không mua",
]


def check_page(page_id: str) -> None:
    token = os.getenv(f"PAGE_TOKEN_{page_id}")
    if not token:
        print(f"[{page_id}] THIẾU PAGE_TOKEN_{page_id} trong .env — bỏ qua")
        return
    auth = {"page_access_token": token}
    print(f"\n===== PAGE {page_id} =====")

    # 1. Thẻ
    tags = get(f"{V1}/pages/{page_id}/tags", auth)
    save(f"pages_{page_id}_tags", tags)
    by_name = {t.get("text", "").strip(): t.get("id") for t in tags.get("tags", [])}
    print(f"Tổng số thẻ trên page: {len(by_name)}")
    for name in NEEDED_TAGS:
        print(f"  {'OK ' if name in by_name else 'THIẾU'}  {name:<16} tag_id={by_name.get(name)}")

    # 2. Hội thoại
    fields = "id,type,post_id,inserted_at,updated_at,tags,ad_ids,last_sent_by,message_count"
    conv = get(f"{V2}/pages/{page_id}/conversations", {**auth, "fields": fields})
    save(f"pages_{page_id}_conversations", conv)
    convs = conv.get("conversations", [])
    print(f"Hội thoại trả về: {len(convs)}")
    for c in convs[:5]:
        print(f"  {c.get('type'):<8} id={c.get('id')} ad_ids={c.get('ad_ids')} "
              f"tags={c.get('tags')} inserted_at={c.get('inserted_at')}")

    # 3. Tin nhắn của hội thoại inbox đầu tiên
    inbox = next((c for c in convs if c.get("type") == "INBOX"), None)
    if inbox:
        msgs = get(f"{V1}/pages/{page_id}/conversations/{inbox['id']}/messages", auth)
        save(f"pages_{page_id}_messages_sample", msgs)
        items = msgs.get("messages", [])
        print(f"Tin nhắn mẫu (hội thoại {inbox['id']}): {len(items)} tin. Khóa trả về: {sorted(msgs.keys())}")
        for m in items[-5:]:
            sender = (m.get("from") or {}).get("id")
            who = "PAGE" if sender == page_id else "KHÁCH"
            print(f"  [{who}] id={m.get('id')} at={m.get('inserted_at')} "
                  f"text={(m.get('message') or '')[:40]!r} attach={len(m.get('attachments') or [])}")


if __name__ == "__main__":
    load_dotenv()
    if len(sys.argv) < 2:
        sys.exit("Cách dùng: python scripts/check_pages_api.py <page_id> [<page_id> ...]")
    for pid in sys.argv[1:]:
        check_page(pid)
    print("\nĐã lưu dữ liệu thô vào data/api_checks/")
