"""AI cho trang khai báo: đọc ảnh bảng size thành số, viết thông tin tiếng Thái từ mô tả POS (tiếng Việt).

Kết quả luôn được người kiểm tra lại (nhân viên sửa bảng size, chủ shop sửa tiếng Thái khi duyệt).
"""
import base64
import io
import json
import logging

from PIL import Image

from app import config
from app.agent.runner import client, record_extra
from app.form.checks import SIZE_COLS

log = logging.getLogger(__name__)
_BETAS = ["server-side-fallback-2026-07-01"]


class AIError(Exception):
    pass


def _jpeg_b64(content: bytes, max_side: int = 2000) -> str:
    img = Image.open(io.BytesIO(content))
    img = img.convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return base64.standard_b64encode(buf.getvalue()).decode()


async def _ask(content: list, schema: dict, max_tokens: int = 8000) -> dict:
    resp = await client().beta.messages.create(
        model=config.FORM_AI_MODEL, max_tokens=max_tokens, betas=_BETAS, fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": content}])
    record_extra("khai_bao", resp.model, resp.usage)
    if resp.stop_reason == "refusal":
        raise AIError("AI từ chối đọc nội dung này")
    if resp.stop_reason == "max_tokens":
        raise AIError("AI trả lời quá dài, bị cắt")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise AIError("AI trả về dữ liệu không đọc được") from e


_SIZE_SCHEMA = {
    "type": "object",
    "properties": {
        "don_vi": {"type": "string", "enum": ["inch", "cm"]},
        "rows": {"type": "array", "items": {
            "type": "object", "properties": {c: {"type": "string"} for c in SIZE_COLS},
            "required": SIZE_COLS, "additionalProperties": False}},
        "ghi_chu": {"type": "string"},
    },
    "required": ["don_vi", "rows", "ghi_chu"],
    "additionalProperties": False,
}

_SIZE_PROMPT = """Ảnh này là bảng size nội bộ của một sản phẩm quần áo (loại: {loai}). Đọc CHÍNH XÁC từng ô, không đoán.

Mỗi size một dòng, các cột:
- size: tên size viết hoa, ví dụ M, L, XL, 2XL (XXL → 2XL, XXXL → 3XL).
- chieu_cao_min / chieu_cao_max: chiều cao người mặc (cm). can_nang_min / can_nang_max: cân nặng người mặc (kg).
  Bảng ghi "45-54kg" → min 45, max 54. Chỉ có 1 số → để vào cả min và max.
- vong_nguc: nếu bảng ghi vòng ngực NGƯỜI MẶC dạng khoảng thì ghi khoảng "34-36"; nếu là số đo ngực của áo thì ghi 1 số.
- vong_eo, vong_hong, dai_ao, rong_vai, dai_tay, dai_quan, rong_ong_quan, dai_vay: số đo trên sản phẩm.
- Ô không có trong bảng → chuỗi rỗng "". Số thập phân dùng dấu chấm. Không ghi đơn vị trong ô.
don_vi: đơn vị của các số đo sản phẩm (inch hoặc cm). ghi_chu: tiếng Việt, ngắn — ô nào mờ/khó đọc, cột nào không
khớp các cột trên (bỏ qua cột đó và nói ở đây); để rỗng nếu không có gì."""


async def read_size_chart(image: bytes, loai: str) -> dict:
    data = await _ask([
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _jpeg_b64(image)}},
        {"type": "text", "text": _SIZE_PROMPT.format(loai={"ao": "áo", "quan": "quần", "vay": "váy",
                                                          "bo": "bộ quần áo"}.get(loai, loai))},
    ], _SIZE_SCHEMA)
    return data


_THAI_SCHEMA = {
    "type": "object",
    "properties": {
        "ten_thai": {"type": "string"},
        "gioi_tinh": {"type": "string", "enum": ["nu", "nam"]},
        "loai": {"type": "string", "enum": ["ao", "quan", "vay", "bo"]},
        "chat_lieu_thai": {"type": "string"},
        "diem_ban_thai": {"type": "string"},
        "mo_ta_mat_sau": {"type": "string"},
        "ten_mau": {"type": "array", "items": {
            "type": "object", "properties": {"ma": {"type": "string"}, "ten_thai": {"type": "string"}},
            "required": ["ma", "ten_thai"], "additionalProperties": False}},
        "luu_y_tu_van": {"type": "string"},
    },
    "required": ["ten_thai", "gioi_tinh", "loai", "chat_lieu_thai", "diem_ban_thai", "mo_ta_mat_sau", "ten_mau",
                 "luu_y_tu_van"],
    "additionalProperties": False,
}

_THAI_PROMPT = """Bên dưới là mô tả sản phẩm (tiếng Việt) trên phần mềm bán hàng của một shop thời trang bán cho khách
Thái Lan. Mã sản phẩm: {ma}. Loại theo mã: {loai}. Các mã màu đang có: {colors}.

Viết thông tin cho bot tư vấn bằng TIẾNG THÁI tự nhiên, chỉ dùng điều có trong mô tả, không bịa thêm:
- ten_thai: tên sản phẩm ngắn (vd "เสื้อเชิ้ตผู้หญิง ลายทาง ซิปหน้า แขนยาว").
- gioi_tinh: nu hoặc nam. loai: ao / quan / vay / bo (theo kiểu dáng thật trong mô tả).
- chat_lieu_thai: chất liệu; mô tả không nói thì "".
- diem_ban_thai: 1–3 câu điểm nổi bật để tư vấn (kiểu dáng, chi tiết, dịp mặc).
- mo_ta_mat_sau: mặt sau sản phẩm nếu mô tả có nói; không thì "".
- ten_mau: tên tiếng Thái cho từng mã màu (vd BL → ดำ), theo phần MÀU của mô tả nếu có.
- luu_y_tu_van: các LƯU Ý KHI TƯ VẤN trong mô tả, dịch sang tiếng Thái ngắn gọn; không có thì "".
  Bỏ qua phần bảng size (đã có bảng riêng).

MÔ TẢ:
{note}"""


async def thai_info(ma: str, loai: str, colors: list[str], note: str) -> dict:
    return await _ask([{"type": "text", "text": _THAI_PROMPT.format(ma=ma, loai=loai, colors=", ".join(colors),
                                                                    note=note[:6000])}], _THAI_SCHEMA, 4000)
