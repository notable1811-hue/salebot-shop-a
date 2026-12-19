"""Dịch vụ gửi tin qua giao diện Pancake (Chrome thật, nick phụ + Pancake v2 extension).

Bot chỉ gọi khi Pancake API bị Facebook chặn. Chỉ mở trong mạng nội bộ docker (cổng 9000).
  POST /send_text   {page_id, conv_id, text}
  POST /send_images {page_id, conv_id, files: ["browser-upload/x.jpg", ...]}   (đường dẫn trong /data)
  GET  /health
Selector giao diện Pancake chỉnh được KHÔNG cần build lại: /data/browser/selectors.json
"""
import asyncio
import json
import logging
import random
import re
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from playwright.async_api import async_playwright
from pydantic import BaseModel

log = logging.getLogger("sender")
logging.basicConfig(level=logging.INFO)

DATA = Path("/data")
ERR_DIR = DATA / "browser-errors"
CDP = "http://127.0.0.1:9222"

DEFAULT_SELECTORS = {  # đo trên giao diện Pancake thật 23/11/2026
    # ô soạn tin trong khung hội thoại
    "composer": "#replyBoxComposer",
    # nút "ảnh" (mở hộp Thư mục ảnh) và các phần trong hộp đó
    "image_button": ".new-reply-box-btn:has(path[d^='M216,40H72'])",
    "photo_modal": ".select-photos-modal__wrapper",
    "file_input": ".select-photos-modal__wrapper .upload-img-btn input[type='file']",
    "photo_select": ".select-photos-modal__wrapper .select-photo-button",
    "send_button": "[aria-label='Gửi tin nhắn']",
    # khung danh sách tin nhắn (để đếm tin trước/sau khi gửi)
    "message_list": "#message-col-list",
    # ảnh trong tin đã gửi
    "sent_image": ".inbox-message-ele:not(.media-current-customer) img",
    # chữ báo lỗi hiện ra sau khi gửi (regex, không phân biệt hoa thường)
    "error_regex": r"gửi (tin )?(không thành công|thất bại)|send failed|failed to send|#2022",
    # có các chữ này trên trang = chưa đăng nhập
    # (trang giới thiệu Pancake có nút "Đăng nhập" = phiên Pancake hết hạn, gặp 2/12/2026)
    "logged_out_regex": r"đăng nhập bằng facebook|login with facebook|continue with facebook"
                        r"|giải pháp quản lý hội thoại|dùng thử ngay",
}

WATCH_SECONDS = 4   # tin đã hiện vẫn xem thêm mấy giây, phòng Facebook từ chối sau

app = FastAPI()
_lock = asyncio.Lock()
_pw = None
_browser = None
_page = None


def selectors() -> dict:
    s = dict(DEFAULT_SELECTORS)
    f = DATA / "browser" / "selectors.json"
    try:
        s.update(json.loads(f.read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    except Exception:
        log.exception("selectors.json lỗi, dùng mặc định")
    return s


async def _context():
    """Nối vào Chrome đang chạy (qua CDP). Chrome khởi động lại thì nối lại."""
    global _pw, _browser
    if _browser is None or not _browser.is_connected():
        if _pw is None:
            _pw = await async_playwright().start()
        _browser = await _pw.chromium.connect_over_cdp(CDP)
    return _browser.contexts[0]


async def _work_page():
    """Tab riêng để gửi tin (không đụng tab anh đang dùng khi xem qua noVNC)."""
    global _page
    ctx = await _context()
    if _page is None or _page.is_closed() or _page not in ctx.pages:
        _page = await ctx.new_page()
    return _page


async def _shot(page, tag: str) -> str:
    ERR_DIR.mkdir(parents=True, exist_ok=True)
    path = ERR_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{tag}.png"
    try:
        await page.screenshot(path=str(path))
    except Exception:
        return ""
    return str(path)


async def _body(page) -> str:
    try:
        return (await page.inner_text("body", timeout=5000))[:3000]
    except Exception:
        return ""


def _blocked_page(body: str, s: dict) -> None:
    """Trang báo chưa đăng nhập / hết gói cước → báo lỗi ngay, không chờ thêm."""
    if re.search(s["logged_out_regex"], body, re.I):
        raise HTTPException(503, "Nick phụ đã bị đăng xuất khỏi Pancake → cần đăng nhập lại (noVNC)")
    if re.search(r"gói cước.{0,40}hết hạn", body, re.I):
        raise HTTPException(503, "Nick phụ: Pancake báo gói cước của page này đã hết hạn")


async def _open_conv(page, page_id: str, conv_id: str, s: dict):
    """Mở hội thoại, chờ ô soạn tin. Trang trắng → tải lại 1 lần (chưa gõ gì nên không sợ gửi trùng)."""
    for attempt in (1, 2):
        await page.goto(f"https://pancake.vn/{page_id}?c_id={conv_id}", wait_until="domcontentloaded",
                        timeout=45000)
        box = page.locator(s["composer"]).last
        for _ in range(15):   # tối đa ~30 giây
            try:
                await box.wait_for(state="visible", timeout=1000)
                await asyncio.sleep(random.uniform(1.0, 2.0))
                return box
            except Exception:
                pass
            _blocked_page(await _body(page), s)
            await asyncio.sleep(1)
        body = await _body(page)
        _blocked_page(body, s)
        if attempt == 2:
            raise RuntimeError("Mở Pancake 2 lần không thấy ô soạn tin. Chữ trên trang: "
                               f"{' '.join(body.split())[:120]!r}")
        shot = await _shot(page, "open")
        log.warning("Mở %s không thấy ô soạn tin, tải lại (ảnh: %s)", conv_id, shot)
        await asyncio.sleep(random.uniform(2.0, 4.0))


# Tin gửi lỗi: Pancake tô đỏ khung tin và hiện dấu (!) đỏ nhỏ bên cạnh; rê chuột vào dấu thì hiện lý do.
_MARK_JS = r"""(root) => {
  const red = v => { const m = /rgba?\((\d+), (\d+), (\d+)(?:, ([\d.]+))?/.exec(v || '');
    return m && +m[1] > 180 && +m[2] < 100 && +m[3] < 110 && (m[4] === undefined || +m[4] > 0.5); };
  document.querySelectorAll('[data-salebot-err]').forEach(e => e.removeAttribute('data-salebot-err'));
  const bubbles = [], icons = [];
  for (const e of root.querySelectorAll('*')) {
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const c = getComputedStyle(e);
    if (r.width > 40 && r.height > 20 && red(c.backgroundColor)) bubbles.push(e);
    else if (r.width <= 26 && r.height <= 26 && !e.closest('button') &&
             (red(c.fill) || red(c.stroke) || (e.matches('svg, i, .anticon') && red(c.color)))) icons.push(e);
  }
  const last = icons[icons.length - 1];
  if (last) (last.closest('svg, i, .anticon') || last).setAttribute('data-salebot-err', '1');
  const b = bubbles[bubbles.length - 1] || last;
  const row = b && (b.closest('.inbox-message-ele') || (b.parentElement || b).parentElement || b);
  return {bubbles: bubbles.map(e => e.innerText || ''), icons: icons.length,
          html: row ? row.outerHTML.slice(0, 20000) : ''};
}"""


async def _marks(page, s: dict) -> dict:
    """Các dấu báo lỗi màu đỏ trong khung chat. Không đọc được thì coi như không có."""
    try:
        return await page.locator(s["message_list"]).first.evaluate(_MARK_JS, timeout=3000)
    except Exception:
        return {"bubbles": [], "icons": 0, "html": ""}


def _failed_bubbles(marks: dict, snippet: str) -> int:
    return sum(snippet in " ".join(t.split()) for t in marks["bubbles"])


async def _read_reason(page, s: dict, tag: str) -> str:
    """Rê chuột vào dấu (!) đọc lý do. Lưu thêm ảnh + mã HTML của tin lỗi để xem lại. Không đọc được → ''."""
    reason = ""
    marks = await _marks(page, s)
    try:
        if marks["icons"]:
            icon = page.locator("[data-salebot-err]").first
            await icon.scroll_into_view_if_needed(timeout=3000)
            await icon.hover(timeout=3000, force=True)
            await asyncio.sleep(1.5)
            texts = await page.evaluate("""() => {
              const tips = [...document.querySelectorAll('.ant-tooltip, .ant-popover, [role=tooltip]')]
                .filter(e => e.getClientRects().length).map(e => e.innerText);
              let e = document.querySelector('[data-salebot-err]');
              for (let i = 0; e && i < 3; i++, e = e.parentElement) tips.push(e.getAttribute('title') || '');
              return tips; }""")
            parts = [" ".join((t or "").split()) for t in texts]
            reason = " | ".join(dict.fromkeys(t for t in parts if t))[:150]
    except Exception as e:
        log.warning("Không đọc được lý do ở dấu (!): %s", str(e)[:150])
    shot = await _shot(page, f"{tag}-do")
    try:
        if marks["html"] and shot:
            Path(shot).with_suffix(".html").write_text(marks["html"], encoding="utf-8")
    except Exception:
        pass
    log.warning("Dấu báo đỏ, lý do: %r, số dấu (!): %s, ảnh: %s", reason, marks["icons"], shot)
    return reason


async def _clear(page, box) -> None:
    """Gửi lỗi, Pancake trả chữ về ô soạn → xoá, kẻo lần sau gửi kèm tin cũ."""
    try:
        await box.click(timeout=3000)
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Delete")
    except Exception:
        pass


async def _text_count(page, s: dict, snippet: str) -> int:
    try:
        return await page.locator(s["message_list"]).first.get_by_text(snippet, exact=False).count()
    except Exception:
        return 0


async def _composer_empty(box) -> bool:
    """Ô soạn đã trống = Pancake đã nhận lệnh gửi (chữ còn trong ô thì chưa gửi)."""
    try:
        v = await box.evaluate("e => (e.value !== undefined ? e.value : e.innerText) || ''")
        return not v.strip()
    except Exception:
        return False


async def _check_error(page, s: dict) -> None:
    body = await page.inner_text("body")
    m = re.search(s["error_regex"], body, re.I)
    if m:
        raise RuntimeError(f"Pancake báo lỗi: {m.group(0)}")


class TextReq(BaseModel):
    page_id: str
    conv_id: str
    text: str


class ImagesReq(BaseModel):
    page_id: str
    conv_id: str
    files: list[str]


@app.get("/health")
async def health():
    try:
        ctx = await _context()
        cookies = await ctx.cookies(["https://pancake.vn", "https://www.facebook.com"])
        names = {c["name"] for c in cookies}
        return {"ok": True, "chrome": True, "facebook_login": "c_user" in names,
                # cookie "jwt" của pancake.vn mất = phiên Pancake hết hạn (2/12: Facebook vẫn đăng nhập)
                "pancake_login": any(c["name"] == "jwt" and "pancake" in c["domain"] for c in cookies),
                "pancake_cookies": sorted(c["name"] for c in cookies if "pancake" in c["domain"])}
    except Exception as e:
        return {"ok": False, "chrome": False, "error": str(e)[:200]}


@app.post("/send_text")
async def send_text(req: TextReq):
    text = req.text.strip()
    if not text:
        raise HTTPException(400, "text rỗng")
    s = selectors()
    async with _lock:
        page = await _work_page()
        try:
            box = await _open_conv(page, req.page_id, req.conv_id, s)
            lines = text.split("\n")
            snippet = next((ln.strip() for ln in reversed(lines) if ln.strip()), "")[:40]
            flat = " ".join(snippet.split())
            before = await _text_count(page, s, snippet)
            bad_before = _failed_bubbles(await _marks(page, s), flat)
            await box.click()
            for i, line in enumerate(lines):
                if i:
                    await page.keyboard.press("Shift+Enter")
                if line:
                    await page.keyboard.type(line, delay=random.randint(15, 35))
            await asyncio.sleep(random.uniform(0.5, 1.2))
            await page.keyboard.press("Enter")
            seen = 0
            # chờ tin hiện trong khung chat (số lần xuất hiện câu cuối tăng lên)
            for _ in range(30):
                await asyncio.sleep(1)
                await _check_error(page, s)
                if _failed_bubbles(await _marks(page, s), flat) > bad_before:
                    reason = await _read_reason(page, s, "text")
                    await _clear(page, box)
                    raise RuntimeError(f"Tin bị báo đỏ. Lý do: {reason or 'không đọc được, xem ảnh'}")
                if await _composer_empty(box) and await _text_count(page, s, snippet) > before:
                    seen += 1
                if seen > WATCH_SECONDS:   # không bị tô đỏ; bot còn hỏi lại Pancake API rồi mới kết luận
                    return {"ok": True}
            if seen:
                return {"ok": True}
            raise RuntimeError("Không thấy tin xuất hiện sau 30 giây")
        except HTTPException:
            raise
        except Exception as e:
            shot = await _shot(page, "text")
            log.exception("Gửi chữ lỗi")
            raise HTTPException(502, f"{str(e)[:300]} (ảnh màn hình: {shot})")


@app.post("/send_images")
async def send_images(req: ImagesReq):
    paths = []
    for f in req.files:
        p = (DATA / f).resolve()
        if DATA.resolve() not in p.parents or not p.is_file():
            raise HTTPException(400, f"file không hợp lệ: {f}")
        paths.append(str(p))
    if not paths:
        raise HTTPException(400, "không có ảnh")
    s = selectors()
    async with _lock:
        page = await _work_page()
        try:
            await _open_conv(page, req.page_id, req.conv_id, s)
            imgs = page.locator(s["message_list"]).first.locator(s["sent_image"])
            before = await imgs.count()
            bad_before = (await _marks(page, s))["icons"]
            # Nút ảnh → hộp "Thư mục ảnh" → Thêm ảnh (tải lên) → Chọn → ảnh nằm trong khung soạn → Gửi
            await page.locator(s["image_button"]).first.click()
            await page.locator(s["photo_modal"]).first.wait_for(state="visible", timeout=15000)
            await page.locator(s["file_input"]).first.set_input_files(paths)
            select = page.locator(s["photo_select"]).first
            for _ in range(60):  # chờ tải lên xong và nút "Chọn" sáng
                await asyncio.sleep(1)
                if await select.is_enabled():
                    break
            else:
                raise RuntimeError("Tải ảnh lên Pancake quá lâu (nút Chọn không sáng)")
            await asyncio.sleep(random.uniform(0.8, 1.5))
            await select.click()
            await page.locator(s["photo_modal"]).first.wait_for(state="hidden", timeout=15000)
            await asyncio.sleep(random.uniform(1.0, 2.0))
            await page.locator(s["send_button"]).first.click()
            for _ in range(60):
                await asyncio.sleep(1)
                await _check_error(page, s)
                if await imgs.count() >= before + len(paths):
                    await asyncio.sleep(WATCH_SECONDS)
                    note = ""
                    if (await _marks(page, s))["icons"] > bad_before:   # chỉ ghi lại; bot hỏi Pancake API mới kết luận
                        note = await _read_reason(page, s, "images")
                    return {"ok": True, "warning": note}
            note = await _read_reason(page, s, "images") if (await _marks(page, s))["icons"] > bad_before else ""
            raise RuntimeError("Không thấy ảnh xuất hiện sau 60 giây" + (f". Lý do: {note}" if note else ""))
        except HTTPException:
            raise
        except Exception as e:
            shot = await _shot(page, "images")
            log.exception("Gửi ảnh lỗi")
            raise HTTPException(502, f"{str(e)[:300]} (ảnh màn hình: {shot})")
