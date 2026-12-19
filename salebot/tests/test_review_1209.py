"""Review 9/12 (Rubiee Fashion): khách nhắn "VE074", Facebook ghi dòng "moved to spam" dưới tên page
→ bot tưởng page đã trả lời, im lặng."""
from app import worker

PAGE = "506546329208425"


def _msgs(sys_text):
    return [
        {"id": "c1", "from": {"id": "999", "name": "Khach Test"}, "message": "<div>VE074</div>",
         "inserted_at": "2026-12-09T04:31:17", "attachments": []},
        {"id": "p1", "from": {"id": PAGE, "name": "Rubiee Fashion"}, "message": f"<div>{sys_text}</div>",
         "inserted_at": "2026-12-09T04:31:19", "attachments": [{"type": "system_message", "message": sys_text}]},
    ]


def test_spam_line_is_not_a_reply():
    for t in ("This message was automatically moved to spam.", "Đã tự động chuyển tin nhắn này vào thư mục spam.",
              "Messenger automatically created a transfer request. Learn more"):
        transcript, imgs, last = worker.build_transcript(_msgs(t), PAGE)
        assert last == ["VE074"]
        assert "spam" not in transcript and "transfer" not in transcript
        assert worker.page_streak(_msgs(t), PAGE) == 0


def test_spam_line_no_greeting_wait():
    assert worker.greeting_wait(_msgs("This message was automatically moved to spam."), PAGE) == 0.0


def test_real_page_reply_still_counts():
    msgs = _msgs("x")[:1] + [{"id": "p2", "from": {"id": PAGE, "admin_name": "SALE A"}, "message": "<div>สวัสดีค่ะ</div>",
                               "inserted_at": "2026-12-09T04:36:40", "attachments": []}]
    assert worker.build_transcript(msgs, PAGE)[2] == []
