"""HTTP GET dùng chung cho script kiểm chứng: thử lại khi 429/5xx, không bao giờ in token."""
import json
import time
from pathlib import Path

import httpx

OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "api_checks"


def get(url: str, params: dict, tries: int = 4) -> dict:
    for i in range(tries):
        r = httpx.get(url, params=params, timeout=30)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 ** i)
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()
    return r.json()


def save(name: str, data) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    p = OUT_DIR / f"{name}.json"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return p
