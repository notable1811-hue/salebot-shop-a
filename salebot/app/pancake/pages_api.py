"""Pancake Pages API: đọc tin, gửi tin, gắn/gỡ thẻ, gửi ảnh, ghi chú.

Giới hạn 5 yêu cầu/giây/page. Gửi tin trả HTTP 200 kể cả khi lỗi → phải xem trường `success`.
"""
import asyncio
import html
import re
import time

import httpx

from app import config

_TAG_TTL = 600
# Tên thẻ khác nhau giữa các page (ví dụ Don uni dùng "CHÊ ĐẮT")
TAG_ALIASES = {"đắt": ["CHÊ ĐẮT"]}


def clean_text(s: str | None) -> str:
    """Bỏ thẻ HTML (<div>…) Pancake bọc quanh nội dung tin."""
    s = re.sub(r"<br[^>]*>", "\n", s or "", flags=re.I)  # Pancake dùng <br key='n_0' />
    s = re.sub(r"</(div|p)>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip()


RETRY_WAITS = (2, 5, 10)   # giây chờ giữa các lần thử lại khi Pancake lỗi tạm


class PancakeError(Exception):
    pass


MAX_UPLOAD = 480 * 1024  # Pancake từ chối ảnh trên 500KB


def shrink_image(data: bytes, limit: int = MAX_UPLOAD) -> bytes:
    """Nén ảnh thành JPEG dưới giới hạn: giảm chất lượng rồi giảm kích thước nếu cần."""
    import io

    from PIL import Image

    img = Image.open(io.BytesIO(data))
    if img.mode not in ("RGB", "L"):
        bg = Image.new("RGB", img.size, "white")
        bg.paste(img, mask=img.convert("RGBA").split()[-1])
        img = bg
    width = min(img.width, 1600)
    while True:
        im = img if img.width <= width else img.resize((width, round(img.height * width / img.width)))
        for q in (85, 75, 65, 55):
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=q, optimize=True)
            if buf.tell() <= limit:
                return buf.getvalue()
        width = int(width * 0.8)


class PagesClient:
    def __init__(self, http: httpx.AsyncClient | None = None):
        self.http = http or httpx.AsyncClient(timeout=30)
        self._tags: dict[str, tuple[float, dict[str, int]]] = {}

    def _auth(self, page_id: str) -> dict:
        token = config.page_token(page_id)
        if not token:
            raise PancakeError(f"Thiếu PAGE_TOKEN_{page_id}")
        return {"page_access_token": token}

    def _body(self, page_id: str, **kw) -> dict:
        body = {"action": "reply_inbox", **kw}
        sender = config.bot_sender(page_id)
        if sender:
            body["sender_id"] = sender
        return body

    async def _get(self, url: str, params: dict) -> httpx.Response:
        """GET có thử lại khi Pancake lỗi tạm (5xx, 429, mất mạng) — không bỏ sót tin khách."""
        return await self._retry("GET", url, params=params)

    async def _retry(self, method: str, url: str, **kw) -> httpx.Response:
        """Gọi Pancake, thử lại khi lỗi tạm (5xx, 429 quá tải, mất mạng). Chỉ dùng cho thao tác làm lại
        nhiều lần vẫn cùng kết quả (đọc, gắn/gỡ thẻ, đánh dấu chưa đọc) — KHÔNG dùng cho gửi tin."""
        for attempt in range(len(RETRY_WAITS) + 1):
            try:
                r = await self.http.request(method, url, **kw)
                if r.status_code < 500 and r.status_code != 429:
                    r.raise_for_status()
                    return r
                err: Exception = httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
            except httpx.TransportError as e:
                err = e
            if attempt == len(RETRY_WAITS):
                raise err
            await asyncio.sleep(RETRY_WAITS[attempt])
        raise PancakeError("unreachable")

    async def messages(self, page_id: str, conv_id: str) -> dict:
        r = await self._get(f"{config.PAGES_V1}/pages/{page_id}/conversations/{conv_id}/messages",
                            self._auth(page_id))
        return r.json()

    async def mark_unread(self, page_id: str, conv_id: str) -> None:
        """Đánh dấu hội thoại CHƯA ĐỌC (in đậm, sáng trong danh sách Pancake) để sale thấy ngay."""
        await self._retry("POST", f"{config.PAGES_V1}/pages/{page_id}/conversations/{conv_id}/unread",
                          params=self._auth(page_id))

    async def recent_conversations(self, page_id: str) -> list[dict]:
        """Hội thoại mới cập nhật nhất của page (mới nhất trước)."""
        r = await self._get(f"{config.PAGES_V2}/pages/{page_id}/conversations", self._auth(page_id))
        return r.json().get("conversations") or []

    async def tag_ids(self, page_id: str) -> dict[str, int]:
        """{tên thẻ: tag_id} của page (tag_id khác nhau giữa các page)."""
        hit = self._tags.get(page_id)
        if hit and time.time() - hit[0] < _TAG_TTL:
            return hit[1]
        r = await self._get(f"{config.PAGES_V1}/pages/{page_id}/tags", self._auth(page_id))
        m = {str(t.get("text", "")).strip(): t.get("id") for t in r.json().get("tags", []) if t}
        self._tags[page_id] = (time.time(), m)
        return m

    async def send_text(self, page_id: str, conv_id: str, text: str) -> str:
        r = await self.http.post(f"{config.PAGES_V1}/pages/{page_id}/conversations/{conv_id}/messages",
                                 params=self._auth(page_id), json=self._body(page_id, message=text))
        r.raise_for_status()
        d = r.json()
        if not d.get("success", True) or d.get("error"):
            raise PancakeError(f"Gửi tin lỗi: {d}")
        return str(d.get("id") or (d.get("data") or {}).get("id") or "")

    async def _send(self, page_id: str, conv_id: str, body: dict, what: str) -> str:
        sender = config.bot_sender(page_id)
        if sender:
            body["sender_id"] = sender
        r = await self.http.post(f"{config.PAGES_V1}/pages/{page_id}/conversations/{conv_id}/messages",
                                 params=self._auth(page_id), json=body)
        r.raise_for_status()
        d = r.json()
        if not d.get("success", True) or d.get("error"):
            raise PancakeError(f"{what} lỗi: {d}")
        return str(d.get("id") or (d.get("data") or {}).get("id") or "")

    async def private_reply(self, page_id: str, conv_id: str, post_id: str, comment_id: str, from_id: str,
                            text: str) -> str:
        """Nhắn riêng (Messenger) cho khách từ 1 bình luận. Facebook cho 1 tin/bình luận, trong 7 ngày."""
        return await self._send(page_id, conv_id, {"action": "private_replies", "post_id": post_id,
                                                   "message_id": comment_id, "from_id": from_id,
                                                   "message": text}, "Nhắn riêng từ bình luận")

    async def reply_comment(self, page_id: str, conv_id: str, comment_id: str, text: str) -> str:
        """Trả lời công khai ngay dưới bình luận."""
        return await self._send(page_id, conv_id, {"action": "reply_comment", "message_id": comment_id,
                                                   "message": text}, "Trả lời bình luận")

    async def fetch_image(self, url: str) -> tuple[bytes, str]:
        """Tải ảnh và làm "mới" (dưới 500KB). url là link ảnh, hoặc "may_chu:<đường dẫn trong data/>"
        cho ảnh lưu trên máy chủ (bảng size). Trả (bytes, content-type)."""
        if url.startswith("may_chu:"):
            path = (config.DATA_DIR / url.removeprefix("may_chu:").strip()).resolve()
            if config.DATA_DIR.resolve() not in path.parents:
                raise PancakeError("Đường dẫn ảnh không hợp lệ")
            content, ctype = path.read_bytes(), "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        else:
            img = await self.http.get(url)
            img.raise_for_status()
            content, ctype = img.content, img.headers.get("content-type", "image/jpeg")
        # Gửi đúng ảnh gốc (chủ shop không muốn tạo ảnh mới mỗi lần); chỉ nén khi quá 500KB
        if len(content) > MAX_UPLOAD:
            content, ctype = shrink_image(content), "image/jpeg"
        return content, ctype

    async def upload_image(self, page_id: str, url: str) -> str:
        content, ctype = await self.fetch_image(url)
        r = await self.http.post(f"{config.PAGES_V1}/pages/{page_id}/upload_contents", params=self._auth(page_id),
                                 files={"file": ("image" + (".png" if "png" in ctype else ".jpg"), content, ctype)})
        r.raise_for_status()
        d = r.json()
        cid = d.get("id") or (d.get("data") or {}).get("id")
        if not cid:
            raise PancakeError(f"Tải ảnh lỗi: {d}")
        return str(cid)

    async def send_images(self, page_id: str, conv_id: str, content_ids: list[str]) -> str:
        r = await self.http.post(f"{config.PAGES_V1}/pages/{page_id}/conversations/{conv_id}/messages",
                                 params=self._auth(page_id), json=self._body(page_id, content_ids=content_ids))
        r.raise_for_status()
        d = r.json()
        if not d.get("success", True) or d.get("error"):
            raise PancakeError(f"Gửi ảnh lỗi: {d}")
        return str(d.get("id") or "")

    async def resolve_tag(self, page_id: str, tag_name: str):
        """tag_id theo tên, không phân biệt hoa/thường; thử tên thay thế (page đặt tên khác)."""
        tags = {k.strip().lower(): v for k, v in (await self.tag_ids(page_id)).items()}
        for name in [tag_name, *TAG_ALIASES.get(tag_name, [])]:
            if name.lower() in tags:
                return tags[name.lower()]
        return None

    async def set_tag(self, page_id: str, conv_id: str, tag_name: str, add: bool) -> None:
        tag_id = await self.resolve_tag(page_id, tag_name)
        if tag_id is None:
            raise PancakeError(f"Page {page_id} không có thẻ '{tag_name}'")
        await self._retry("POST", f"{config.PAGES_V1}/pages/{page_id}/conversations/{conv_id}/tags",
                          params=self._auth(page_id), json={"action": "add" if add else "remove", "tag_id": tag_id})

    async def add_note(self, page_id: str, page_customer_id: str, text: str) -> None:
        r = await self.http.post(f"{config.PAGES_V1}/pages/{page_id}/page_customers/{page_customer_id}/notes",
                                 params=self._auth(page_id), json={"message": text})
        r.raise_for_status()
