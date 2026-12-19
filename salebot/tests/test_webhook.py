import importlib
import json

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBHOOK_SECRET", "s3cret")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from app import config, main
    importlib.reload(config)
    importlib.reload(main)
    return TestClient(main.app), tmp_path


def test_health(client):
    c, _ = client
    assert c.get("/health").json()["ok"] is True


def test_wrong_secret_rejected(client):
    c, tmp = client
    assert c.post("/webhook/pancake/wrong/123", json={"a": 1}).status_code == 404
    assert not (tmp / "raw_webhooks.jsonl").exists()


def test_payload_saved_raw(client):
    c, tmp = client
    r = c.post("/webhook/pancake/s3cret/123", json={"event": "messaging", "text": "สวัสดีค่ะ"})
    assert r.status_code == 200
    line = json.loads((tmp / "raw_webhooks.jsonl").read_text(encoding="utf-8").strip())
    assert line["page_id"] == "123"
    assert json.loads(line["body"])["text"] == "สวัสดีค่ะ"


def test_url_without_page_id(client):
    c, _ = client
    assert c.post("/webhook/pancake/s3cret", content=b"raw").status_code == 200
