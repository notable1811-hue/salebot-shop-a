"""Link khai báo sản phẩm cho nhân viên: https://<DOMAIN>/khai-bao — duyệt: /khai-bao/duyet/<id>.

Nhân viên: không cần mật khẩu, chỉ gõ tên (mọi khai báo vẫn phải chờ chủ shop duyệt). Chủ shop duyệt bằng FORM_ADMIN_PASSWORD.
Gửi → máy kiểm tra (checks.validate + tải từng ảnh) → agent (agent.py) kiểm duyệt:
  đạt → tự duyệt, ghi vào Sheet (apply.py), bot dùng ngay;
  sai / bất thường → "can_sua", Telegram báo lỗi kèm nút Sửa lại / Tôi khai đúng (khiếu nại → chủ shop quyết định);
  giá khác POS, agent trục trặc hoặc lỗi chữ Thái → "cho_duyet", chủ shop bấm Duyệt như cũ.
"""
import asyncio
import base64
import hashlib
import hmac
import html
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse

from app import config, worker
from app.data.catalog import Catalog, short_code
from app.data.sheet_sync import _truthy, store as sheet_store
from app.form import agent, ai, apply, checks, store
from app.logic import pricing

log = logging.getLogger(__name__)
router = APIRouter()
_STATIC = Path(__file__).parent / "static"
_TOKEN_DAYS = 30
_fails: dict[str, list[float]] = {}
_OPEN = ("cho_duyet", "can_sua")     # chủ shop còn duyệt / từ chối được
_write_lock = asyncio.Lock()         # ghi Sheet từng khai báo một (dòng mới ghi theo số dòng hiện có)


# ---------------- đăng nhập ----------------
def _key() -> bytes:
    return hashlib.sha256(f"{config.WEBHOOK_SECRET}|{config.FORM_ADMIN_PASSWORD}".encode()).digest()


def _sign(payload: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=False).encode()).decode().rstrip("=")
    sig = hmac.new(_key(), body.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{body}.{sig}"


def _verify(token: str | None, role: str) -> dict:
    try:
        body, sig = str(token or "").rsplit(".", 1)
        if not hmac.compare_digest(sig, hmac.new(_key(), body.encode(), hashlib.sha256).hexdigest()[:32]):
            raise ValueError
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if payload.get("r") != role or payload.get("e", 0) < time.time():
            raise ValueError
        return payload
    except (ValueError, json.JSONDecodeError):
        raise HTTPException(status_code=401, detail="Phiên đăng nhập hết hạn, đăng nhập lại.") from None


def _enabled():
    if not config.FORM_ADMIN_PASSWORD:
        raise HTTPException(status_code=404)


def _ip(request: Request) -> str:
    return (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")).split(",")[0]


def _check_password(request: Request, given: str, real: str) -> None:
    ip, now = _ip(request), time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < 600]
    if len(recent) >= 10:
        raise HTTPException(status_code=429, detail="Sai mật khẩu quá nhiều lần, thử lại sau 10 phút.")
    if not real or not hmac.compare_digest(str(given or "").encode(), real.encode()):
        _fails[ip] = recent + [now]
        raise HTTPException(status_code=401, detail="Sai mật khẩu.")


def _staff(token: str | None) -> str:
    _enabled()
    return _verify(token, "staff")["n"]


def _admin(token: str | None) -> None:
    _enabled()
    _verify(token, "admin")


# ---------------- trang ----------------
@router.get("/khai-bao", response_class=HTMLResponse)
def page_form():
    _enabled()
    return FileResponse(_STATIC / "khai_bao.html", headers={"Cache-Control": "no-store"})


@router.get("/khai-bao/duyet/{sub_id}", response_class=HTMLResponse)
def page_review(sub_id: int):
    _enabled()
    return FileResponse(_STATIC / "duyet.html", headers={"Cache-Control": "no-store"})


@router.post("/khai-bao/api/dang-nhap")
async def login(request: Request):
    _enabled()
    b = await request.json()
    name = " ".join(str(b.get("name", "")).split())[:40]
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Nhập tên của bạn.")
    return {"token": _sign({"n": name, "r": "staff", "e": time.time() + _TOKEN_DAYS * 86400}), "name": name}


@router.post("/khai-bao/api/admin")
async def admin_login(request: Request):
    _enabled()
    b = await request.json()
    _check_password(request, b.get("password"), config.FORM_ADMIN_PASSWORD)
    return {"token": _sign({"n": "admin", "r": "admin", "e": time.time() + _TOKEN_DAYS * 86400})}


# ---------------- tra cứu ----------------
@router.get("/khai-bao/api/pages")
def pages(x_token: str = Header(None)):
    _staff(x_token)
    data = sheet_store.get()
    return [{"page_id": str(r.get("page_id")), "ten_page": str(r.get("ten_page") or r.get("page_id"))}
            for r in data.rows("PAGES") if str(r.get("page_id", "")).strip()]


# ---------------- bật / tắt bot theo page ----------------
def _bot_state(p: dict) -> dict:
    owner_on = _truthy(p.get("dang_chay"))
    paused = _truthy(p.get("tam_dung"))
    return {"page_id": str(p.get("page_id")).strip(), "ten_page": str(p.get("ten_page") or p.get("page_id")),
            "owner_on": owner_on, "paused": paused, "running": owner_on and not paused,
            "note": str(p.get("tam_dung_ghi_chu") or "")}


@router.get("/khai-bao/api/bot")
def bot_pages(x_token: str = Header(None)):
    _staff(x_token)
    rows = [_bot_state(r) for r in sheet_store.get().rows("PAGES") if str(r.get("page_id", "")).strip()]
    return sorted(rows, key=lambda r: (not r["owner_on"], r["ten_page"].lower()))


@router.post("/khai-bao/api/bot")
async def bot_toggle(request: Request, x_token: str = Header(None)):
    """Nhân viên tắt / bật lại bot ở 1 page. Chỉ đổi được page chủ shop đang bật (dang_chay)."""
    staff = _staff(x_token)
    b = await request.json()
    page_id = str(b.get("page_id") or "").strip()
    turn_on = bool(b.get("on"))
    p = sheet_store.get().page(page_id)
    if not p:
        raise HTTPException(status_code=404, detail="Không có page này.")
    st = _bot_state(p)
    if not st["owner_on"]:
        raise HTTPException(status_code=409, detail="Page này đang được chủ shop tắt trong Sheet — nhân viên không bật được.")
    if st["running"] == turn_on:
        return {"ok": True, **st}
    when = datetime.now(config.TZ).strftime("%d/%m %H:%M")
    note = f"{'Bật lại' if turn_on else 'Tắt'} bởi {staff} lúc {when}"
    try:
        await run_in_threadpool(apply.set_paused, page_id, not turn_on, note)
    except Exception as e:
        log.exception("Ghi tắt/bật bot lỗi (page %s)", page_id)
        raise HTTPException(status_code=500, detail=f"Chưa đổi được ({e}). Thử lại.") from None
    await worker.alert(f"{'▶️ BẬT LẠI' if turn_on else '⏸ TẮT'} bot ở page {st['ten_page']} — {staff} ({when})",
                       chat_id=config.TELEGRAM_FORM_CHAT_ID)
    return {"ok": True, **st, "paused": not turn_on, "running": turn_on, "note": note}


async def _pos_product(code: str) -> tuple[dict | None, str]:
    want = re.sub(r"[\s-]", "", str(code or "")).upper()
    if not want:
        return None, "Nhập mã sản phẩm."
    try:
        cands = await worker.pos.find_products(want)
    except Exception:
        log.exception("Tra POS lỗi")
        return None, "Không tra được POS lúc này, thử lại sau ít phút."
    hits = [c for c in cands if c["ma_sp"] == want or short_code(c["ma_sp"]) == want]
    if not hits:
        return None, f"Không thấy mã {want} trên POS (shop chính)."
    if len(hits) > 1:
        return None, "Nhiều mã khớp: " + ", ".join(c["ma_sp"] for c in hits) + " — gõ mã đầy đủ."
    return hits[0], ""


@router.get("/khai-bao/api/ma")
async def lookup(page_id: str, code: str, x_token: str = Header(None)):
    _staff(x_token)
    pos, err = await _pos_product(code)
    if not pos:
        raise HTTPException(status_code=404, detail=err)
    data = sheet_store.get()
    cat = Catalog(data, None, page_id)
    p = cat.get(pos["ma_sp"])
    page = data.page(page_id) or {}
    sold = {c.upper() for c in re.split(r"[,\s;]+", str(page.get("ma_sp_ban") or "")) if c}
    price = pricing.single_price(cat, p, pos["price"]) if p else None
    return {"ma_sp": pos["ma_sp"], "short": short_code(pos["ma_sp"]) or pos["ma_sp"], "is_new": p is None,
            "colors": pos["colors"], "sizes": pos["sizes"], "pos_price": pos["price"],
            "note_ok": len(" ".join(pos["note"].split())) >= checks.MIN_POS_NOTE, "note": pos["note"][:600],
            "on_page": bool(p and (p.ma_sp in sold or p.short in sold)), "current_price": price,
            "loai": p.loai if p else checks.loai_of(pos["ma_sp"]),
            "have": checks.have_info(cat, p), "post_ids": p.post_ids if p else [], "best_colors": p.mau_ban_chay if p else []}


@router.post("/khai-bao/api/doc-bang-size")
async def read_size(request: Request, x_token: str = Header(None)):
    _staff(x_token)
    b = await request.json()
    try:
        content = await store.download(b.get("url"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Ảnh bảng size: {e}") from None
    try:
        res = await ai.read_size_chart(content, b.get("loai") or "ao")
    except Exception as e:
        log.exception("AI đọc bảng size lỗi")
        raise HTTPException(status_code=502, detail=f"AI chưa đọc được bảng size ({e}). Thử lại hoặc nhập tay.") from None
    return res


@router.get("/khai-bao/api/gan-day")
def recent(x_token: str = Header(None)):
    _staff(x_token)
    return [{**r, "ten_page": _page_name(r["page_id"])} for r in store.recent(worker._conn)]


# ---------------- gửi ----------------
async def _download_all(imgs: dict) -> tuple[dict, list[str]]:
    """Tải mọi ảnh cùng lúc. Trả ({khóa: bytes}, lỗi). Khóa: size_info, size_send, back, combined, color_<i>, fb_<i>."""
    jobs = {k: imgs.get(k) for k in ("size_info", "size_send", "back", "combined") if str(imgs.get(k) or "").strip()}
    for i, c in enumerate(imgs.get("colors") or []):
        if str(c.get("url") or "").strip():
            jobs[f"color_{i}"] = c["url"]
    for i, u in enumerate(imgs.get("feedback") or []):
        if str(u or "").strip():
            jobs[f"fb_{i}"] = u
    labels = {"size_info": "Ảnh bảng size lấy thông tin", "size_send": "Ảnh bảng size gửi khách",
              "back": "Ảnh mặt sau", "combined": "Ảnh tổng hợp"}
    results = await asyncio.gather(*(store.download(u) for u in jobs.values()), return_exceptions=True)
    got, errs = {}, []
    for k, r in zip(jobs, results):
        if isinstance(r, Exception):
            label = labels.get(k) or (f"Ảnh màu {int(k[6:]) + 1}" if k.startswith("color_")
                                      else f"Ảnh feedback {int(k[3:]) + 1}")
            errs.append(f"{label}: {r}")
        else:
            got[k] = r
    return got, errs


@router.post("/khai-bao/api/gui")
async def submit(request: Request, background: BackgroundTasks, x_token: str = Header(None)):
    staff = _staff(x_token)
    sub = await request.json()
    page_id = str(sub.get("page_id") or "")
    data = sheet_store.get()
    page = data.page(page_id)
    pos, err = await _pos_product(sub.get("code"))
    cat = Catalog(data, None, page_id)
    errors, warns = checks.validate(sub, pos, cat, page)
    if err:
        errors.insert(0, err)
    imgs = sub.get("images") or {}
    files, img_errs = await _download_all(imgs) if pos else ({}, [])
    errors += img_errs
    if errors:
        return {"ok": False, "errors": errors, "warnings": warns}
    if warns and not sub.get("confirm"):
        return {"ok": False, "need_confirm": True, "errors": [], "warnings": warns}

    ma = pos["ma_sp"]
    p = cat.get(ma)
    folder = store.new_folder()
    saved = {"colors": [], "feedback": []}
    for k, content in files.items():
        if k.startswith("color_"):
            col = str(imgs["colors"][int(k[6:])]["color"]).upper()
            saved["colors"].append({"color": col, "file": store.save_image(folder, f"{col.lower()}_{k[6:]}", content)})
        elif k.startswith("fb_"):
            saved["feedback"].append(store.save_image(folder, f"feedback_{k[3:]}", content))
        else:
            saved[k] = store.save_image(folder, k, content)
    saved["colors"].sort(key=lambda c: int(c["file"].rsplit("_", 1)[1].split(".")[0]))
    post_ids, _ = checks.parse_post_ids(sub.get("posts", ""))
    record = {
        "ma_sp": ma, "price": float(str(sub["price"]).replace(",", ".")), "post_ids": post_ids,
        "ad_ids": [x for x in re.split(r"[\s,;]+", str(sub.get("ads") or "")) if x],
        "size_unit": sub.get("size_unit") or "inch", "size_rows": checks.clean_size_rows(sub.get("size_rows") or []),
        "size_note": str(sub.get("size_note") or "")[:500],
        "best_colors": [c.upper() for c in sub.get("best_colors") or [] if c],
        "quote_combined": bool(sub.get("quote_combined")), "folder": folder, "files": saved,
        "urls": imgs, "warnings": warns, "ten_mau": dict(p.ten_mau) if p else {},
        "pos": {"colors": pos["colors"], "sizes": pos["sizes"], "price": pos["price"], "note": pos["note"][:6000]},
        "thai": {},
    }
    sub_id = store.insert(worker._conn, staff, page_id, ma, p is None, record)
    try:
        old = store.get(worker._conn, int(sub.get("replaces") or 0))
    except (TypeError, ValueError):
        old = None
    if old and old["status"] == "can_sua":
        store.update(worker._conn, old["id"], status="thay_the", note=f"Đã sửa và gửi lại thành #{sub_id}")
    store.update(worker._conn, sub_id, status="dang_kiem")
    background.add_task(_after_submit, sub_id)
    return {"ok": True, "id": sub_id}


async def _after_submit(sub_id: int) -> None:
    """Mã mới: AI viết thông tin tiếng Thái từ mô tả POS. Rồi agent kiểm duyệt."""
    try:
        sub = store.get(worker._conn, sub_id)
        d = sub["data"]
        if sub["is_new"] and not d.get("thai"):
            try:
                colors = [c["color"] for c in d["files"]["colors"]]
                t = await ai.thai_info(sub["ma_sp"], checks.loai_of(sub["ma_sp"]), list(dict.fromkeys(colors)),
                                       d["pos"]["note"])
                d["ten_mau"] = {x["ma"].upper(): x["ten_thai"] for x in t.pop("ten_mau", []) if x.get("ten_thai")}
                d["thai"] = t
            except Exception as e:
                log.exception("AI viết tiếng Thái lỗi (khai báo #%s)", sub_id)
                d["warnings"].append(f"AI chưa viết được mô tả tiếng Thái ({e}) — điền tay khi duyệt.")
            store.update(worker._conn, sub_id, data=d)
        await _agent_review(sub_id)
    except Exception as e:
        log.exception("Agent kiểm duyệt lỗi (khai báo #%s)", sub_id)
        if store.get(worker._conn, sub_id)["status"] in ("dang_kiem", "dang_ghi"):
            await _to_owner(sub_id, [f"Agent gặp lỗi ({str(e)[:150]}), cần anh kiểm tra tay."])


async def _agent_review(sub_id: int) -> None:
    sub = store.get(worker._conn, sub_id)
    try:
        data = await run_in_threadpool(sheet_store.refresh)
    except Exception:
        log.exception("Không tải lại được Sheet, agent dùng bản đang có")
        data = sheet_store.get()
    res = await agent.review(sub, data)
    sub["data"]["agent"] = res.as_dict()
    store.update(worker._conn, sub_id, data=sub["data"])
    log.info("Agent kiểm duyệt #%s: %s", sub_id, res.as_dict())
    if res.loi:
        await _to_staff(sub_id, res)
        return
    if res.chu:
        await _to_owner(sub_id, res.chu)
        return
    try:
        done = await _approve(sub_id, ("dang_kiem",))
    except HTTPException as e:
        await _to_owner(sub_id, [str(e.detail)])
        return
    lines = [f"✅ <b>Agent đã tự duyệt khai báo #{sub_id}</b> — bot dùng từ bây giờ", *_head(sub),
             *(f"• {_short(x)}" for x in done)]
    if res.ghi_chu:
        lines += ["", "Ghi chú (không cần sửa):", *(f"⚠️ {_short(x)}" for x in res.ghi_chu[:agent.MAX_ITEMS])]
    await worker.alert("\n".join(lines), html=True, chat_id=config.TELEGRAM_FORM_CHAT_ID,
                       buttons=[{"text": "Xem chi tiết", "url": f"{config.PUBLIC_URL}/khai-bao/duyet/{sub_id}"}])


def _short(text: str) -> str:
    text = " ".join(str(text).split())
    return html.escape(text if len(text) <= 240 else text[:239] + "…")


def _head(sub: dict) -> list[str]:
    e = html.escape
    return [f"Page: {e(_page_name(sub['page_id']))}", f"Mã: {e(sub['ma_sp'])} · {sub['data']['price']:g} baht",
            f"Người khai: <b>{e(sub['staff'])}</b>"]


async def _to_staff(sub_id: int, res) -> None:
    """Sai / bất thường → trả về cho nhân viên sửa ngay."""
    sub = store.get(worker._conn, sub_id)
    store.update(worker._conn, sub_id, status="can_sua", note="\n".join(res.loi))
    lines = [f"❌ <b>Khai báo #{sub_id} CẦN SỬA</b> — bot chưa dùng", *_head(sub), "",
             *(f"{i}. {_short(x)}" for i, x in enumerate(res.loi[:agent.MAX_ITEMS], 1))]
    if len(res.loi) > agent.MAX_ITEMS:
        lines.append(f"… và {len(res.loi) - agent.MAX_ITEMS} lỗi nữa (xem trên link)")
    lines += ["", f"👉 {html.escape(sub['staff'])} bấm nút dưới đây để sửa ngay."]
    url = f"{config.PUBLIC_URL}/khai-bao"
    await worker.alert("\n".join(lines), html=True, chat_id=config.TELEGRAM_FORM_CHAT_ID,
                       buttons=[{"text": "✏️ Sửa lại ngay", "url": f"{url}?sua={sub_id}"},
                                {"text": "🙋 Tôi khai đúng", "url": f"{url}?dung={sub_id}"}])


async def _to_owner(sub_id: int, reasons: list[str]) -> None:
    """Agent không quyết được → chủ shop duyệt."""
    store.update(worker._conn, sub_id, status="cho_duyet", note="")
    text = (_summary(sub_id) + "\n\n👉 <b>Cần chủ shop duyệt:</b>\n"
            + "\n".join(f"• {_short(x)}" for x in reasons[:agent.MAX_ITEMS]))
    await worker.alert(text, html=True, chat_id=config.TELEGRAM_FORM_CHAT_ID,
                       buttons=[{"text": "Xem & duyệt", "url": f"{config.PUBLIC_URL}/khai-bao/duyet/{sub_id}"}])


async def _approve(sub_id: int, allowed: tuple) -> list[str]:
    """Ghi 1 khai báo vào Sheet, lần lượt từng cái. Không được thì trả về trạng thái cũ và ném HTTPException."""
    async with _write_lock:
        sub = store.get(worker._conn, sub_id)
        if sub["status"] not in allowed:
            raise HTTPException(status_code=409, detail="Khai báo này đã được xử lý rồi.")
        before = sub["status"]
        if sub["is_new"]:
            try:
                fresh = await run_in_threadpool(sheet_store.refresh)
            except Exception as e:
                raise HTTPException(status_code=500,
                                    detail=f"Không đọc được Sheet: {e}. Chưa duyệt, thử lại.") from None
            if Catalog(fresh).get(sub["ma_sp"]):
                raise HTTPException(status_code=409, detail="Mã này vừa được thêm vào Sheet (khai báo khác). "
                                    "Từ chối khai báo này và khai lại dạng bộ ảnh cho bài mới.")
        store.update(worker._conn, sub_id, status="dang_ghi")
        try:
            done = await run_in_threadpool(apply.apply, sub)
        except Exception as e:
            log.exception("Ghi Sheet lỗi (khai báo #%s)", sub_id)
            store.update(worker._conn, sub_id, status=before)
            raise HTTPException(status_code=500, detail=f"Ghi Sheet lỗi: {e}. Chưa duyệt — xem Sheet có dòng ghi dở "
                                                        "không rồi thử lại.") from None
        store.update(worker._conn, sub_id, status="da_duyet", note="\n".join(done))
        return done


async def recover() -> list[int]:
    """Máy chủ khởi động lại giữa chừng: kiểm tra tiếp các khai báo đang dở."""
    todo = [r[0] for r in store.by_status(worker._conn, "dang_kiem")]
    for (sub_id,) in store.by_status(worker._conn, "dang_ghi"):
        await _to_owner(sub_id, ["Máy chủ khởi động lại đúng lúc đang ghi Sheet — xem Sheet đã có dòng của khai báo "
                                 "này chưa trước khi bấm duyệt."])
    for sub_id in todo:
        await _after_submit(sub_id)
    return todo


# ---------------- nhân viên sửa lại / khiếu nại ----------------
@router.get("/khai-bao/api/sua/{sub_id}")
def fix_data(sub_id: int, x_token: str = Header(None)):
    """Dữ liệu đã khai, để điền sẵn vào form."""
    _staff(x_token)
    sub = store.get(worker._conn, sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Không có khai báo này.")
    d = sub["data"]
    return {"id": sub_id, "status": sub["status"], "page_id": sub["page_id"], "ma_sp": sub["ma_sp"],
            "loi": (d.get("agent") or {}).get("loi", []),
            **{k: d.get(k) for k in ("price", "post_ids", "ad_ids", "size_unit", "size_rows", "size_note",
                                     "best_colors", "quote_combined")}, "images": d.get("urls") or {}}


@router.post("/khai-bao/api/khieu-nai/{sub_id}")
async def dispute(sub_id: int, request: Request, x_token: str = Header(None)):
    """Nhân viên cho là mình khai đúng → chủ shop quyết định."""
    staff = _staff(x_token)
    b = await request.json()
    reason = " ".join(str(b.get("reason") or "").split())[:300]
    if len(reason) < 5:
        raise HTTPException(status_code=400, detail="Ghi rõ lý do vì sao khai báo này đúng.")
    sub = store.get(worker._conn, sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Không có khai báo này.")
    if sub["status"] != "can_sua":
        raise HTTPException(status_code=409, detail="Khai báo này không ở trạng thái cần sửa.")
    d = sub["data"]
    d["khieu_nai"] = {"staff": staff, "reason": reason}
    store.update(worker._conn, sub_id, data=d)
    await _to_owner(sub_id, [f"{staff} nói khai đúng: {reason}",
                             *(f"Agent báo: {x}" for x in d.get("agent", {}).get("loi", []))])
    return {"ok": True}


def _page_name(page_id: str) -> str:
    p = sheet_store.get().page(page_id) or {}
    return str(p.get("ten_page") or page_id)


def _summary(sub_id: int) -> str:
    sub = store.get(worker._conn, sub_id)
    d = sub["data"]
    e = html.escape
    lines = [f"📝 <b>Khai báo sản phẩm #{sub_id}</b> — chờ duyệt",
             f"Page: {e(_page_name(sub['page_id']))}",
             f"Mã: {e(sub['ma_sp'])} ({'MÃ MỚI' if sub['is_new'] else 'bộ ảnh cho bài viết mới của mã đã có'})",
             f"Người khai: {e(sub['staff'])}",
             f"Giá 1 cái: {d['price']:g} baht (POS {d['pos']['price']:g})",
             "Ảnh màu: " + ", ".join(dict.fromkeys(c["color"] for c in d["files"]["colors"])),
             "Bài viết / QC: " + e(", ".join(d["post_ids"] + d["ad_ids"]))]
    if d["size_rows"]:
        lines.append(f"Bảng size: {len(d['size_rows'])} size ({e(d['size_unit'])})")
    for w in d["warnings"]:
        lines.append(f"⚠️ {e(w)}")
    return "\n".join(lines)


# ---------------- duyệt ----------------
@router.get("/khai-bao/api/duyet/{sub_id}")
def review_data(sub_id: int, x_token: str = Header(None)):
    _admin(x_token)
    sub = store.get(worker._conn, sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Không có khai báo này.")
    sub["page_name"] = _page_name(sub["page_id"])
    return sub


@router.get("/khai-bao/anh/{folder}/{name}")
def image(folder: str, name: str, k: str = ""):
    _admin(k)
    if not re.fullmatch(r"[0-9a-f]{16}", folder) or not re.fullmatch(r"[\w.-]+\.(jpg|png)", name):
        raise HTTPException(status_code=404)
    path = config.DATA_DIR / store.ROOT / folder / name
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path)


@router.post("/khai-bao/api/duyet/{sub_id}")
async def review(sub_id: int, request: Request, x_token: str = Header(None)):
    _admin(x_token)
    b = await request.json()
    sub = store.get(worker._conn, sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Không có khai báo này.")
    if sub["status"] not in _OPEN:
        raise HTTPException(status_code=409, detail="Khai báo này đã được xử lý rồi.")
    if b.get("action") == "reject":
        reason = str(b.get("reason") or "").strip()[:500] or "(không ghi lý do)"
        store.update(worker._conn, sub_id, status="tu_choi", note=reason)
        await worker.alert(f"❌ Khai báo #{sub_id} ({sub['ma_sp']}, {sub['staff']}) bị từ chối: {reason}",
                           chat_id=config.TELEGRAM_FORM_CHAT_ID)
        return {"ok": True, "status": "tu_choi"}
    d = sub["data"]
    if sub["is_new"]:
        t = {k: str(v).strip() for k, v in (b.get("thai") or {}).items()}
        if not t.get("ten_thai"):
            raise HTTPException(status_code=400, detail="Mã mới cần tên tiếng Thái (ten_thai).")
        if t.get("gioi_tinh") not in ("nu", "nam") or t.get("loai") not in ("ao", "quan", "vay", "bo"):
            raise HTTPException(status_code=400, detail="gioi_tinh phải là nu/nam, loai là ao/quan/vay/bo.")
        d["thai"] = t
        d["ten_mau"] = {k.upper(): str(v).strip() for k, v in (b.get("ten_mau") or {}).items() if str(v).strip()}
    store.update(worker._conn, sub_id, data=d)
    done = await _approve(sub_id, _OPEN)
    await worker.alert(f"✅ Đã duyệt khai báo #{sub_id} ({sub['ma_sp']}, {sub['staff']}) — bot dùng từ bây giờ.\n"
                       + "\n".join(done), chat_id=config.TELEGRAM_FORM_CHAT_ID)
    return {"ok": True, "status": "da_duyet", "done": done}
