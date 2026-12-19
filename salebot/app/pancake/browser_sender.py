"""Gửi dự phòng qua trình duyệt (container `browser`: Chrome + nick phụ + Pancake v2 extension).

Chỉ dùng khi Pancake API bị Facebook chặn (#2022...). Tắt khi BROWSER_SENDER_URL để trống.
Ảnh: bot tải + làm mới ảnh, lưu vào data/browser-upload/ (thư mục dùng chung với container browser).
"""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import httpx

from app import config
from app.pancake.pages_api import clean_text

CONFIRM_SECONDS = 45   # chờ tối đa để thấy tin nick phụ gửi xuất hiện qua Pancake API
CONFIRM_EVERY = 5


class BrowserSendError(Exception):
    pass


def enabled() -> bool:
    return bool(config.BROWSER_SENDER_URL)


async def _post(path: str, body: dict, timeout: float) -> str:
    try:
        async with httpx.AsyncClient(timeout=timeout) as h:
            r = await h.post(f"{config.BROWSER_SENDER_URL}{path}", json=body)
    except Exception as e:
        raise BrowserSendError(f"Không gọi được trình duyệt: {e}") from e
    if r.status_code != 200:
        try:
            detail = r.json().get("detail")
        except Exception:
            detail = r.text[:300]
        raise BrowserSendError(f"Trình duyệt gửi lỗi: {detail}")
    try:
        return str(r.json().get("warning") or "")   # lý do ở dấu (!) đỏ, nếu có
    except Exception:
        return ""


async def _confirm(pages_client, page_id: str, conv_id: str, since: datetime, text: str = "",
                   photos: int = 0) -> None:
    """Trình duyệt báo "đã gửi" chưa chắc tới khách: Pancake hiện tin ngay rồi Facebook mới từ chối
    (tin biến mất, không báo lỗi). Hỏi lại Pancake API: phải thấy tin của nick phụ sau thời điểm gửi."""
    from app.logic.rules import parse_ts
    want = " ".join(text.split())[:25]
    for _ in range(max(1, CONFIRM_SECONDS // max(CONFIRM_EVERY, 1))):
        await asyncio.sleep(CONFIRM_EVERY)
        try:
            msgs = (await pages_client.messages(page_id, conv_id)).get("messages") or []
        except Exception:
            continue
        for m in msgs:
            frm = m.get("from") or {}
            if str(frm.get("id")) != page_id or "(Public API)" in str(frm.get("admin_name") or ""):
                continue
            try:
                if parse_ts(m.get("inserted_at", "")) < since:
                    continue
            except Exception:
                continue
            if want and want in " ".join(clean_text(m.get("message")).split()):
                return
            if photos and any(a.get("type") == "photo" for a in m.get("attachments") or []):
                return
    raise BrowserSendError("Trình duyệt đã bấm gửi nhưng tin không tới khách (Facebook từ chối)")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc) - timedelta(seconds=20)  # trừ hao lệch giờ


async def send_text(page_id: str, conv_id: str, text: str, pages_client=None) -> None:
    since = _now_utc()
    await _post("/send_text", {"page_id": page_id, "conv_id": conv_id, "text": text}, timeout=270)  # dài hơn mọi bước chờ của sender (mở trang 2 lần)
    if pages_client is not None:
        await _confirm(pages_client, page_id, conv_id, since, text=text)


async def send_images(pages_client, page_id: str, conv_id: str, urls: list[str]) -> None:
    folder = config.DATA_DIR / "browser-upload"
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    try:
        for u in urls:
            content, ctype = await pages_client.fetch_image(u)
            name = f"{uuid.uuid4().hex}{'.png' if 'png' in ctype else '.jpg'}"
            (folder / name).write_bytes(content)
            files.append(name)
        since = _now_utc()
        warning = await _post("/send_images", {"page_id": page_id, "conv_id": conv_id,
                                     "files": [f"browser-upload/{n}" for n in files]}, timeout=360)
    finally:
        for n in files:
            (folder / n).unlink(missing_ok=True)
    try:
        await _confirm(pages_client, page_id, conv_id, since, photos=len(urls))
    except BrowserSendError as e:
        if warning:
            raise BrowserSendError(f"{e}. Lý do: {warning}") from e
        raise


async def health() -> dict:
    async with httpx.AsyncClient(timeout=10) as h:
        return (await h.get(f"{config.BROWSER_SENDER_URL}/health")).json()
