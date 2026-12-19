"""Đọc Google Sheet BOT_DATA (đội tự sửa) và ghi SHADOW_LOG.

Dữ liệu được giữ trong bộ nhớ, tải lại mỗi SHEET_REFRESH_SECONDS. Dòng có mã bắt đầu
bằng "VD-" là dòng ví dụ, bot bỏ qua.
"""
import logging
import threading
import time

from app import config

log = logging.getLogger(__name__)

# BO_ANH: bộ ảnh riêng cho từng bài viết / quảng cáo của một mã (khai báo qua link /khai-bao)
TABS = ["PAGES", "SAN_PHAM", "BANG_SIZE", "KHUYEN_MAI", "GIAM_GIA", "CHINH_SACH", "CAU_MAU", "THE", "BO_ANH"]


def _is_example(row: dict) -> bool:
    for key in ("ma_sp", "ma_sp_hoac_nhom"):
        if str(row.get(key, "")).strip().upper().startswith("VD-"):
            return True
    return False


def _records(ws) -> tuple[list[dict], int]:
    """Đọc 1 tab thành list dict theo hàng tiêu đề, giữ nguyên chữ (không tự đổi số).

    Cột không có tiêu đề bị bỏ qua (gspread get_all_records báo lỗi "duplicates ['']" và làm hỏng cả tab).
    Dòng bị ghi lệch sang phải (cột A trống, có chữ ở cột không tiêu đề — lỗi khi Google tự nhận vùng bảng,
    24/11 và 04/12) được đọc lùi về đúng cột. Trả (các dòng, số dòng đã đọc lùi)."""
    v = ws.get_all_values()
    if not v:
        return [], 0
    head = [h.strip() for h in v[0]]
    named = [i for i, h in enumerate(head) if h]
    if not named:
        return [], 0
    dup = sorted({h for h in head if h and head.count(h) > 1})
    if dup:
        raise ValueError(f"hàng tiêu đề có tên cột trùng: {dup}")
    last = max(named)
    out, fixed = [], 0
    for r in v[1:]:
        if not any(str(x).strip() for x in r):
            continue
        if not str(r[0]).strip() and any(str(x).strip() for x in r[last + 1:]):
            k = next(j for j, x in enumerate(r) if str(x).strip())
            r, fixed = r[k:], fixed + 1
        r = list(r) + [""] * (len(head) - len(r))
        out.append({head[i]: r[i] for i in named})
    return out, fixed


def _truthy(v) -> bool:
    return str(v).strip().upper() in ("TRUE", "1", "YES", "X", "✓")


class SheetData:
    """Ảnh chụp dữ liệu Sheet. Có thể tạo trực tiếp từ dict để test."""

    def __init__(self, tabs: dict[str, list[dict]] | None = None):
        self.tabs = {name: [r for r in (tabs or {}).get(name, []) if not _is_example(r)] for name in TABS}
        self.loaded_at = time.time()

    def rows(self, tab: str) -> list[dict]:
        return self.tabs.get(tab, [])

    def page(self, page_id: str) -> dict | None:
        for r in self.rows("PAGES"):
            if str(r.get("page_id")).strip() == str(page_id):
                return r
        return None

    def page_active(self, page_id: str) -> tuple[bool, str]:
        """(đang chạy?, chế độ shadow/live). Chạy = chủ shop bật (dang_chay) VÀ nhân viên không tạm dừng
        (tam_dung, bấm trên link /khai-bao)."""
        p = self.page(page_id)
        if not p:
            return False, "shadow"
        mode = str(p.get("che_do", "shadow")).strip().lower()
        return (_truthy(p.get("dang_chay")) and not _truthy(p.get("tam_dung")),
                "live" if mode == "live" else "shadow")

    def policies(self) -> list[dict]:
        """Chỉ chính sách đã được chủ dự án đánh dấu TRUE."""
        return [r for r in self.rows("CHINH_SACH") if _truthy(r.get("da_xac_nhan"))]

    def discount_rule(self, customer_type: str) -> dict:
        for r in self.rows("GIAM_GIA"):
            if str(r.get("loai_khach")).strip() == customer_type:
                return r
        return {"muc_1": 0, "muc_toi_da": 0}


class SheetStore:
    """Giữ bản SheetData mới nhất, tải lại định kỳ từ Google."""

    def __init__(self):
        self._data = SheetData()
        self._lock = threading.Lock()
        self._client = None
        self._last_try = 0.0

    def _open(self):
        if self._client is None:
            import gspread  # nhập muộn để test không cần thư viện Google
            self._client = gspread.service_account(filename=config.GOOGLE_SERVICE_ACCOUNT_FILE)
        return self._client.open_by_key(config.BOT_DATA_SHEET_ID)

    def refresh(self) -> SheetData:
        self._last_try = time.time()   # get() không tải chồng thêm lần nữa trong lúc đang tải
        sh = self._open()
        tabs = {}
        for name in TABS:
            try:
                # Giữ nguyên chữ: Sheet dùng dấu phẩy thập phân ("41,7"); để gspread tự đổi số
                # thì "41,7" thành 417. Code tự đổi số ở chỗ dùng (_f / _num).
                tabs[name], fixed = _records(sh.worksheet(name))
                if fixed:
                    log.warning("Tab %s có %d dòng bị ghi lệch sang phải → bot đã tự đọc đúng cột", name, fixed)
            except Exception as e:
                # Tab lỗi (vd hàng tiêu đề hỏng, 24/11) → giữ dữ liệu lần trước; tab chưa từng có thì coi như rỗng
                old = self._data.rows(name) if self._data else []
                log.warning("Không đọc được tab %s (giữ %d dòng cũ): %s", name, len(old), e)
                tabs[name] = list(old)
        data = SheetData(tabs)
        with self._lock:
            self._data = data
        return data

    def get(self) -> SheetData:
        """Trả dữ liệu hiện có; tải lại nếu đã cũ (không làm sập bot khi Google lỗi)."""
        now = time.time()
        stale = now - self._data.loaded_at > config.SHEET_REFRESH_SECONDS or not self._data.rows("PAGES")
        if stale and now - self._last_try > 60:
            self._last_try = now
            if self._data.rows("PAGES"):
                # Đã có dữ liệu → tải lại ở luồng riêng, trả ngay bản hiện có. Tải trên luồng chính mất 18-60 giây,
                # suốt lúc đó máy chủ không nhận được webhook → Pancake báo lỗi timeout (8/12)
                threading.Thread(target=self._refresh_quietly, daemon=True).start()
            else:
                try:
                    return self.refresh()
                except Exception as e:
                    log.error("Tải Sheet lỗi: %s", e)
        return self._data

    def _refresh_quietly(self) -> None:
        try:
            self.refresh()
        except Exception as e:
            log.error("Tải Sheet lỗi: %s", e)

    def append_shadow(self, row: list) -> None:
        self._open().worksheet("SHADOW_LOG").append_row(row, value_input_option="RAW")


store = SheetStore()
