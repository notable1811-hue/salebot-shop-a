import os

# Cấu hình kho dùng cho test (trước khi import app.config). Bản chạy thật lấy từ .env.
os.environ.setdefault("ORDER_WAREHOUSE_ID", "f4984d4c-d101-46ca-a994-ff6c2bb5526d")
os.environ.setdefault("OWN_WAREHOUSE_NAME", "JYLY")
os.environ.setdefault("OWN_BRAND", "JL")

import pytest


@pytest.fixture(autouse=True)
def _fresh_sent_images():
    """Mỗi test bắt đầu với danh sách 'ảnh đã gửi 10 phút qua' trống."""
    from app import worker
    worker._sent_images.clear()


@pytest.fixture(autouse=True)
def _no_real_translation(monkeypatch):
    """Test không gọi AI thật để dịch: trả 'VI(...)'."""
    from app.agent import runner

    async def fake(text):
        return f"VI({text})" if text else ""
    monkeypatch.setattr(runner, "translate_vi", fake)
