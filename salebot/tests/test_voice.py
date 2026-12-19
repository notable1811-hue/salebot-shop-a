"""7/12: khách gửi tin thoại → bot chuyển thành chữ rồi trả lời; nghe không ra → xin khách nhắn chữ."""
import asyncio
import base64
import json

import httpx

from app import speech, worker
from app.agent import prompt

AUDIO = {"file_url": "https://cdn.fbsbx.com/x/audioclip-1796610905000-4458.mp4?dl=1", "id": "1",
         "mime_type": "audio/mpeg", "name": "audioclip-1796610905000-4458.mp4", "size": 39075}


def msg(who, t, text="", *atts):
    return {"from": {"id": who}, "message": text, "inserted_at": f"2026-12-07T02:{t}:00.000000",
            "attachments": list(atts)}


def test_audio_url_detection():
    assert speech.audio_url(AUDIO) == AUDIO["file_url"]
    assert speech.audio_url({"type": "photo", "url": "https://x/a.jpg"}) is None
    assert speech.audio_url({"type": "sticker", "url": "https://x/s.png"}) is None
    assert worker.icon_only_message(msg("c", 10, "<div></div>", AUDIO)) is None


def test_voice_becomes_text_for_bot():
    msgs = [msg("p", 10, "ราคา 649"), msg("c", 35, "<div></div>", AUDIO)]

    async def tr(url):
        return "เอาสีดำไซส์ L ค่ะ"
    assert asyncio.run(worker.add_voice_text(msgs, "p", tr)) == 1
    _, _, texts = worker.build_transcript(msgs, "p")
    assert texts == [f"{worker.VOICE_LABEL}: เอาสีดำไซส์ L ค่ะ"]


def test_voice_failed_asks_to_type_and_old_voice_ignored():
    old = msg("c", 1, "", AUDIO)
    old["inserted_at"] = "2026-12-05T10:11:11.000000"
    msgs = [old, msg("p", 10, "x"), msg("c", 35, "ช่วยด้วย", AUDIO)]

    async def tr(url):
        return None
    assert asyncio.run(worker.add_voice_text(msgs, "p", tr)) == 1
    assert msgs[-1]["message"] == f"ช่วยด้วย {worker.VOICE_FAILED}" and old["message"] == ""


def test_transcribe_calls_google(monkeypatch):
    seen = {}

    def h(req):
        if req.method == "GET":
            return httpx.Response(200, content=b"mp4data")
        body = json.loads(req.content)
        seen["cfg"] = body["config"]
        seen["audio"] = base64.b64decode(body["audio"]["content"])
        return httpx.Response(200, json={"results": [{"alternatives": [{"transcript": "สวัสดีค่ะ"}]},
                                                     {"alternatives": [{"transcript": " เอาสีดำ "}]}]})

    async def flac(data):
        return b"FLAC" + data

    monkeypatch.setattr(speech, "to_flac", flac)
    monkeypatch.setattr(speech, "_token", lambda: "tok")
    speech._cache.clear()
    http = httpx.AsyncClient(transport=httpx.MockTransport(h))
    assert asyncio.run(speech.transcribe("https://cdn/u1", http)) == "สวัสดีค่ะ เอาสีดำ"
    assert seen["cfg"]["languageCode"] == "th-TH" and seen["audio"] == b"FLACmp4data"


def test_transcribe_error_returns_none_and_is_retried(monkeypatch):
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(403, json={"error": "SERVICE_DISABLED"})

    async def flac(data):
        return data

    monkeypatch.setattr(speech, "to_flac", flac)
    monkeypatch.setattr(speech, "_token", lambda: "tok")
    speech._cache.clear()
    http = httpx.AsyncClient(transport=httpx.MockTransport(h))
    assert asyncio.run(speech.transcribe("https://cdn/u2", http)) is None
    assert asyncio.run(speech.transcribe("https://cdn/u2", http)) is None and len(calls) == 2


def test_prompt_rule():
    text = open(prompt.__file__, encoding="utf8").read()
    assert worker.VOICE_LABEL in text and worker.VOICE_FAILED in text
