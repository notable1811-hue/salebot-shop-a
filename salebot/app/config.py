"""Đọc cấu hình từ biến môi trường (.env). Không có bí mật nào nằm trong code."""
import os
from pathlib import Path
from datetime import timedelta, timezone

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes")


WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
BOT_KILL_SWITCH = _bool("BOT_KILL_SWITCH")
TZ = timezone(timedelta(hours=7), "Asia/Bangkok")  # Thái Lan không đổi giờ theo mùa

# ---- AI ----
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
BOT_MODEL = os.getenv("BOT_MODEL", "claude-haiku-5-5")
BOT_EFFORT = os.getenv("BOT_EFFORT", "medium")
# Giá Haiku 5.5 (USD / 1 triệu token) — dùng để tính chi phí mỗi ngày
PRICE_IN, PRICE_OUT, PRICE_CACHE_READ, PRICE_CACHE_WRITE = 0.10, 0.50, 0.01, 0.125
# Giá các model khác (USD / 1 triệu token: vào, ra, đọc cache, ghi cache 5 phút) — cho AI dịch / khai báo sản phẩm
MODEL_PRICES = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
}
DAILY_COST_LIMIT_USD = float(os.getenv("DAILY_COST_LIMIT_USD", "15"))
# Báo cáo chi phí AI mỗi tối qua Telegram. Khóa Admin API (sk-ant-admin..., tạo ở platform.claude.com →
# Settings → Admin keys) để lấy số tiền chính xác Anthropic tính; trống → chỉ báo số bot tự đếm.
ANTHROPIC_ADMIN_KEY = os.getenv("ANTHROPIC_ADMIN_KEY", "")
BROWSER_REPORT_HOUR = int(os.getenv("BROWSER_REPORT_HOUR", "22"))   # báo cáo nick phụ; -1 = tắt
COST_REPORT_HOUR = int(os.getenv("COST_REPORT_HOUR", "21"))   # giờ Thái Lan; -1 = tắt
USD_VND = float(os.getenv("USD_VND", "26300"))
# Thuế cộng thêm vào hóa đơn Anthropic (chủ shop 12/12: báo cáo tính cả 10% thuế)
COST_TAX_RATE = float(os.getenv("COST_TAX_RATE", "0.10"))
MAX_BOT_TURNS_PER_DAY = int(os.getenv("MAX_BOT_TURNS_PER_DAY", "25"))
DEBOUNCE_SECONDS = float(os.getenv("DEBOUNCE_SECONDS", "15"))
ICON_WAIT_SECONDS = float(os.getenv("ICON_WAIT_SECONDS", "45"))   # khách chỉ thả sticker → chờ thêm rồi mới chuyển sale
# Hội thoại thử: bot chạy THẬT ở đây dù page đang shadow, bỏ qua kiểm tra "nhân viên vừa nhắn".
# Đơn tạo ra được ghi chú "ĐƠN THỬ" để sale hủy.
LIVE_TEST_CONVS = {x.strip() for x in os.getenv("LIVE_TEST_CONVS", "").split(",") if x.strip()}

# ---- POS ----
POS_BASE = "https://pos.pages.fm/api/v1"
POS_VN_API_KEY = os.getenv("POS_VN_API_KEY", "")
POS_VN_SHOP_ID = os.getenv("POS_VN_SHOP_ID", "")
POS_TH_API_KEY = os.getenv("POS_TH_API_KEY", "")
POS_TH_SHOP_ID = os.getenv("POS_TH_SHOP_ID", "")
# Kho xuất hàng cho đơn bot tạo (id kho trên POS của shop chính). Bắt buộc điền trong .env.
ORDER_WAREHOUSE_ID = os.getenv("ORDER_WAREHOUSE_ID", "")
# Kho "của mình": khách còn đơn chưa nhận ở kho này thì bot chặn lên đơn mới. Mặc định = kho xuất hàng.
OWN_WAREHOUSE_ID = os.getenv("OWN_WAREHOUSE_ID", "") or ORDER_WAREHOUSE_ID
# Tên kho đó trên POS (viết hoa) và mã đội/thương hiệu 2 chữ nằm trong mã hàng (vd 4S26JLSM1589 → JL)
OWN_WAREHOUSE_NAME = os.getenv("OWN_WAREHOUSE_NAME", "").strip().upper()
OWN_BRAND = os.getenv("OWN_BRAND", "").strip().upper()

# ---- Pancake Pages ----
PAGES_V1 = "https://pages.fm/api/public_api/v1"
PAGES_V2 = "https://pages.fm/api/public_api/v2"

# ---- Google Sheet ----
GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "/app/secrets/service-account.json")
BOT_DATA_SHEET_ID = os.getenv("BOT_DATA_SHEET_ID", "")
SHEET_REFRESH_SECONDS = int(os.getenv("SHEET_REFRESH_SECONDS", "900"))

# ---- Telegram ----
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
# Nhóm riêng cho khai báo sản phẩm (/khai-bao); trống → dùng nhóm cảnh báo chung
TELEGRAM_FORM_CHAT_ID = os.getenv("TELEGRAM_FORM_CHAT_ID", "") or TELEGRAM_CHAT_ID
# Nhóm nhận báo cáo chi phí mỗi tối; trống → nhóm cảnh báo chung
TELEGRAM_COST_CHAT_ID = os.getenv("TELEGRAM_COST_CHAT_ID", "") or TELEGRAM_CHAT_ID

# ---- Gửi dự phòng qua trình duyệt (nick phụ + Pancake v2 extension), chỉ khi API bị chặn ----
BROWSER_SENDER_URL = os.getenv("BROWSER_SENDER_URL", "").rstrip("/")
# Tên nhân viên Pancake của nick phụ: tin nick này gửi là tin của bot, không phải sale
# Tên nick phụ hiển thị trong cảnh báo "cần đăng nhập lại"
BROWSER_NICK_NAME = os.getenv("BROWSER_NICK_NAME", "nick phụ")
BOT_BROWSER_ADMIN_NAMES = {x.strip().lower() for x in os.getenv("BOT_BROWSER_ADMIN_NAMES", "").split(",")
                           if x.strip()}


def page_token(page_id: str) -> str | None:
    return os.getenv(f"PAGE_TOKEN_{page_id}") or None


def bot_sender(page_id: str) -> str | None:
    """Tài khoản Pancake đứng tên tin bot gửi (sender_id). Không đặt thì Pancake tự chọn
    tài khoản mặc định — tài khoản đó có thể bị Facebook chặn nhắn tin (lỗi #2022)."""
    return os.getenv(f"BOT_SENDER_{page_id}") or os.getenv("BOT_SENDER_ID") or None

# ---- Link khai báo sản phẩm cho nhân viên (/khai-bao) ----
# FORM_ADMIN_PASSWORD: mật khẩu trang duyệt (chỉ chủ shop); để trống = tắt link khai báo. Nhân viên không cần mật khẩu.
FORM_ADMIN_PASSWORD = os.getenv("FORM_ADMIN_PASSWORD", "")
# AI đọc ảnh bảng size + viết mô tả tiếng Thái từ mô tả POS (ít lượt, cần chính xác)
FORM_AI_MODEL = os.getenv("FORM_AI_MODEL", "claude-opus-5-5")
PUBLIC_URL = os.getenv("PUBLIC_URL", f"https://{os.getenv('DOMAIN', '')}".rstrip("/"))

# Thử nghiệm Master Sale #3 (12–17/12, 10 page chốt thấp: báo giá đầu 1 áo + 2 áo + 1 câu hỏi màu): không tăng tỷ lệ
# chốt → chủ shop duyệt DỪNG 17/12. Mặc định tắt; muốn thử lại thì liệt kê page_id trong .env, cách nhau dấu phẩy.
SHORT_QUOTE_TEST_PAGES = {p.strip() for p in os.getenv("SHORT_QUOTE_TEST_PAGES", "").split(",") if p.strip()}
