"""Tin thoại của khách → chữ (Google Speech-to-Text, tiếng Thái). Chủ shop yêu cầu 7/12 (khách gửi voice,
bot im lặng vì không có chữ / ảnh).

Dùng chung service account với Google Sheet. Tin thoại Messenger là file mp4 (AAC) → ffmpeg đổi sang FLAC 16 kHz mono
rồi gọi speech:recognize (tối đa ~60 giây; dài hơn thì chỉ nghe 59 giây đầu).
Lỗi bất kỳ (API chưa bật, tải file lỗi…) → None: bot vẫn trả lời, nhờ khách nhắn chữ."""
import asyncio
import base64
import logging
import os
import tempfile

import httpx

from app import config

log = logging.getLogger("salebot.speech")

MAX_SECONDS = 59
MAX_BYTES = 8 * 1024 * 1024
RECOGNIZE_URL = "https://speech.googleapis.com/v1/speech:recognize"
_cache: dict[str, str | None] = {}
_creds = None


def audio_url(att: dict) -> str | None:
    """Link file của một tệp đính kèm là tin thoại, không phải thì None."""
    mime = str(att.get("mime_type") or "")
    name = str(att.get("name") or "")
    url = att.get("file_url") or att.get("url")
    if url and (mime.startswith("audio/") or att.get("type") == "audio" or name.startswith("audioclip")
                or "/audioclip-" in str(url)):
        return url
    return None


def _token() -> str:
    global _creds
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    if _creds is None:
        _creds = service_account.Credentials.from_service_account_file(
            config.GOOGLE_SERVICE_ACCOUNT_FILE, scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if not _creds.valid:
        _creds.refresh(Request())
    return _creds.token


async def to_flac(data: bytes) -> bytes:
    """mp4/aac/mp3… → FLAC 16 kHz mono (file tạm: mp4 cần đọc được cả file, không đọc qua pipe được)."""
    fd, src = tempfile.mkstemp(suffix=".audio")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        p = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-i", src, "-t", str(MAX_SECONDS), "-ac", "1", "-ar", "16000",
            "-f", "flac", "pipe:1", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(p.communicate(), 60)
        if p.returncode != 0 or not out:
            raise RuntimeError(f"ffmpeg lỗi: {err.decode(errors='ignore')[:200]}")
        return out
    finally:
        os.unlink(src)


async def recognize(flac: bytes, http: httpx.AsyncClient) -> str:
    token = await asyncio.to_thread(_token)
    r = await http.post(RECOGNIZE_URL, headers={"Authorization": f"Bearer {token}"}, timeout=60, json={
        "config": {"encoding": "FLAC", "sampleRateHertz": 16000, "languageCode": "th-TH",
                   "alternativeLanguageCodes": ["en-US"], "enableAutomaticPunctuation": True},
        "audio": {"content": base64.b64encode(flac).decode()}})
    if r.status_code != 200:
        raise RuntimeError(f"Speech-to-Text {r.status_code}: {r.text[:300]}")
    parts = [(x.get("alternatives") or [{}])[0].get("transcript", "") for x in r.json().get("results") or []]
    return " ".join(p.strip() for p in parts if p.strip())


async def transcribe(url: str, http: httpx.AsyncClient | None = None) -> str | None:
    """Chữ trong tin thoại ("" = không nghe ra lời nào); lỗi → None. Có bộ nhớ đệm theo link."""
    if url in _cache:
        return _cache[url]
    own = http is None
    http = http or httpx.AsyncClient(follow_redirects=True)
    try:
        r = await http.get(url, timeout=30, follow_redirects=True)
        r.raise_for_status()
        if len(r.content) > MAX_BYTES:
            raise RuntimeError(f"file quá lớn ({len(r.content)} byte)")
        text = await recognize(await to_flac(r.content), http)
        _cache[url] = text
        return text
    except Exception as e:
        log.warning("Không chuyển được tin thoại thành chữ: %s: %s", type(e).__name__, str(e)[:300])
        return None
    finally:
        if own:
            await http.aclose()
