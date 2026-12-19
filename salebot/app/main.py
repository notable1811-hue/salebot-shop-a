"""FastAPI: /health và webhook Pancake.

Mọi webhook đều được lưu bản thô trước (để đối chiếu), rồi mới chuyển cho worker xử lý.
"""
import asyncio
import hmac
import json
import logging
import re
from logging.handlers import RotatingFileHandler

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from app import config, worker
from app.data.sheet_sync import store as sheet_store
from app.form import routes as form_routes, store as form_store
from app.store import db

_SECRET = re.compile(r"((?:page_)?access_token|api_key|token)=[^&\s'\"]+", re.IGNORECASE)


class _MaskSecrets(logging.Formatter):
    """Che token / khóa API trong dòng nhật ký (lỗi httpx có in cả URL)."""
    def format(self, record):
        return _SECRET.sub(r"\1=***", super().format(record))


_fmt = _MaskSecrets("%(asctime)s %(levelname)s %(name)s: %(message)s")
_console = logging.StreamHandler()
_console.setFormatter(_fmt)
_handlers = [_console]
try:   # Lưu nhật ký ra data/logs (không mất khi build lại container) — 10 file × 5 MB, review 23/11
    (config.DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
    _file = RotatingFileHandler(config.DATA_DIR / "logs" / "salebot.log", maxBytes=5_000_000, backupCount=10,
                                encoding="utf-8")
    _file.setFormatter(_fmt)
    _handlers.append(_file)
except OSError:
    pass
logging.basicConfig(level=logging.INFO, handlers=_handlers)
log = logging.getLogger("salebot")
# Thư viện httpx ghi cả URL (chứa token page, khóa POS) → chỉ ghi khi có cảnh báo
for _n in ("httpx", "httpx2", "httpcore"):
    logging.getLogger(_n).setLevel(logging.WARNING)

app = FastAPI(title="salebot")
_conn = db.connect(config.DATA_DIR)
worker.init(_conn)
form_store.init(_conn)
app.include_router(form_routes.router)   # link khai báo sản phẩm /khai-bao

# Header có thể chứa thông tin nhạy cảm — không lưu
_SKIP_HEADERS = {"authorization", "cookie"}


@app.on_event("startup")
async def _startup():
    # Không chờ gì ở đây: uvicorn chỉ mở cổng khi hàm này xong. Trước 8/12 các bước khôi phục chạy ở đây mất
    # ~100 giây; suốt lúc đó webhook Pancake bị lỗi 502 (mỗi lần cập nhật bot) → Pancake cảnh báo sẽ tắt webhook.
    from app import loop_watch
    loop_watch.start()
    worker.ready = asyncio.Event()
    asyncio.create_task(_warm_up())


async def _warm_up():
    """Chạy nền sau khi đã mở cổng, đúng thứ tự cũ: tải Sheet → khôi phục tin bị lỡ → các vòng lặp định kỳ."""
    try:
        await run_in_threadpool(sheet_store.refresh)
        log.info("Đã tải Google Sheet BOT_DATA")
    except Exception as e:  # thiếu khóa Google thì vẫn chạy phần ghi webhook
        log.warning("Chưa tải được Google Sheet: %s", e)
    worker.ready.set()   # tin khách đến trong lúc tải Sheet được xử lý từ đây
    try:
        pending = worker.recover_pending()
        if pending:
            log.info("Trả lời lại %d hội thoại bị lỡ khi khởi động: %s", len(pending), pending)
    except Exception:
        log.exception("Không khôi phục được tin đang chờ")
    try:
        worker.recover_address_watch()
    except Exception:
        log.exception("Không hẹn lại được cảnh báo địa chỉ")
    try:  # tin khách gửi đúng lúc máy chủ tắt (không có webhook nào được lưu) → hỏi thẳng Pancake
        missed = await worker.recover_from_pancake()
        if missed:
            log.info("Pancake còn %d hội thoại khách chờ trả lời: %s", len(missed), missed)
    except Exception:
        log.exception("Không kiểm tra được Pancake khi khởi động")
    asyncio.create_task(worker.browser_watch())   # nick phụ mất đăng nhập → báo Telegram
    from app import cost_report
    asyncio.create_task(cost_report.loop(_conn))  # báo cáo chi phí AI mỗi tối
    from app import browser_report
    asyncio.create_task(browser_report.loop(_conn))  # báo cáo nick phụ 22h
    from app import cod_watch
    asyncio.create_task(cod_watch.loop(_conn))  # mỗi giờ soát COD đơn bot bị sửa
    from app import retention
    asyncio.create_task(retention.loop(_conn))  # 3h sáng xóa webhook thô cũ hơn 7 ngày
    asyncio.create_task(form_routes.recover())  # khai báo sản phẩm agent đang kiểm dở
    try:  # bình luận đang chờ trả lời lúc khởi động lại
        from app import comments
        waiting = await comments.recover()
        if waiting:
            log.info("Kiểm tra lại %d bình luận: %s", len(waiting), waiting)
    except Exception:
        log.exception("Không khôi phục được bình luận đang chờ")


@app.get("/health")
def health():
    db.one(_conn, "SELECT 1")
    return {"ok": True, "kill_switch": config.BOT_KILL_SWITCH}


async def _record(request: Request, secret: str, page_id: str | None):
    if not config.WEBHOOK_SECRET or not hmac.compare_digest(secret, config.WEBHOOK_SECRET):
        raise HTTPException(status_code=404)
    body = (await request.body()).decode("utf-8", errors="replace")
    headers = {k: v for k, v in request.headers.items() if k.lower() not in _SKIP_HEADERS}
    row_id = await run_in_threadpool(db.save_raw_webhook, _conn, config.DATA_DIR, page_id, request.method,
                                     dict(request.query_params), headers, body)
    if request.method == "POST":
        try:
            payload = json.loads(body)
            if isinstance(payload, dict):
                worker.on_webhook(payload)
        except Exception:  # không bao giờ trả lỗi cho Pancake (tránh bị tạm dừng webhook)
            log.exception("Xử lý webhook lỗi (đã lưu bản thô id=%s)", row_id)
    return {"ok": True, "id": row_id}


# Hỗ trợ cả URL có và không có page_id, cả GET (Pancake xác minh URL) và POST
@app.api_route("/webhook/pancake/{secret}", methods=["GET", "POST"])
async def webhook(secret: str, request: Request):
    return await _record(request, secret, None)


@app.api_route("/webhook/pancake/{secret}/{page_id}", methods=["GET", "POST"])
async def webhook_page(secret: str, page_id: str, request: Request):
    return await _record(request, secret, page_id)
