# Salebot Pancake: hướng dẫn cho Claude

## Người dùng
- Thường là chủ shop hoặc nhân viên, **không biết lập trình**, mới dùng Claude Code lần đầu. Trả lời bằng tiếng Việt, câu ngắn, không dùng thuật ngữ khi không cần.
- Khi cài đặt: dẫn **một bước mỗi lần** theo [README.md](README.md) (Bước 4 → 9), chờ người dùng báo xong mới sang bước tiếp. Lệnh nào người dùng phải tự gõ thì đưa nguyên văn, trong khối code.
- Trước khi chạy một lệnh, giải thích bằng một câu lệnh đó làm gì.

## Bí mật: quy tắc bắt buộc
- **Không bao giờ** đề nghị người dùng dán API key, token, mật khẩu hay nội dung file JSON vào chat. Các giá trị đó người dùng tự dán vào `/opt/salebot/salebot/.env` và `secrets/service-account.json` **trên VPS**, bằng `nano`.
- Người dùng lỡ dán một khoá vào chat: báo họ tạo lại khoá đó ngay. Không dùng khoá đã lộ.
- Không đọc, in ra hay chép file `.env` hoặc `secrets/`. Muốn kiểm tra một biến đã điền chưa, dùng lệnh chỉ in tên biến và việc nó có giá trị hay không, ví dụ `grep -c '^ANTHROPIC_API_KEY=.\+' .env`.
- Không commit `.env`, `secrets/`, `data/`.

## Dự án
- Code bot: `salebot/app/` (FastAPI + worker). Điểm vào là `app/main.py` (webhook Pancake); xử lý hội thoại ở `app/worker.py`; câu lệnh cho AI ở `app/agent/prompt.py`; các công cụ (báo giá, lên đơn…) ở `app/agent/tools.py`; giá và giảm giá ở `app/logic/pricing.py`; chọn size ở `app/logic/sizing.py`.
- Cấu hình: `salebot/.env` (mẫu `salebot/.env.example`, đọc ở `app/config.py`).
- Dữ liệu sản phẩm, page, chính sách nằm trong **Google Sheet BOT_DATA**, không nằm trong code. Bot tải lại Sheet sau mỗi 15 phút. Muốn đổi sản phẩm hay giá thì sửa Sheet trước, chỉ sửa code khi đổi cách bot làm việc.
- Chạy trên VPS bằng Docker Compose (`salebot/docker-compose.yml`): `api` (bot), `caddy` (HTTPS), `browser` (gửi dự phòng bằng nick phụ, không bắt buộc).
- Bản mẫu viết cho shop thời trang bán ở Thái Lan (trả lời tiếng Thái, tiền baht, COD).

## Lệnh thường dùng
- Chạy test trên máy (cần Python 3.12): `cd salebot && python -m pip install -r requirements.txt pytest && python -m pytest -q`. Sau mỗi lần sửa code, test phải chạy qua hết rồi mới cập nhật lên VPS.
- Trên VPS (thư mục `/opt/salebot/salebot`):
  - chạy hoặc cập nhật: `docker compose up -d --build`
  - xem log: `docker compose logs --since 2h api`
  - kiểm tra: `curl -s https://<DOMAIN>/health`
  - xem các kho POS để lấy `ORDER_WAREHOUSE_ID`: `docker compose run --rm -v ./scripts:/app/scripts api python scripts/check_pos_api.py`
  - review hội thoại 24 giờ qua: `docker compose cp scripts/review_day.py api:/tmp/review_day.py && docker compose exec -T -e PYTHONPATH=/app -w /app api python /tmp/review_day.py 24`. Script in ra đường dẫn file báo cáo trong container. File lớn thì đọc bảng thống kê đầu file rồi tìm theo từ khoá, không đọc hết.
- Cập nhật code lên VPS: nếu người dùng có repo GitHub riêng thì commit, push, rồi trên VPS chạy `git pull` và `docker compose up -d --build`. Hỏi người dùng trước khi push hay khởi động lại bot.

## An toàn khi vận hành
- Page mới luôn chạy `che_do` = `shadow` trước (bot chỉ ghi vào tab `SHADOW_LOG`, không gửi khách). Chỉ chuyển `live` khi người dùng đồng ý.
- Tắt gấp toàn bộ bot: `BOT_KILL_SWITCH=true` trong `.env` rồi `docker compose up -d`. Trần chi phí AI mỗi ngày: `DAILY_COST_LIMIT_USD`.
- Không tự tạo hay huỷ đơn thật trên POS, không tự nhắn khách thật để thử. Muốn thử thì dùng chế độ shadow hoặc `LIVE_TEST_CONVS`.
- `.claude/agents/master-sale.md` được viết cho shop gốc. Trước khi dùng, thay `<IP-VPS>`, `<chat_id nhóm điều hành>`, `<chat_id nhóm CSKH>` bằng giá trị của người dùng.

## Tài liệu
- [README.md](README.md): quy trình từ đầu đến cuối cho người mới.
- [HUONG-DAN-CAI-DAT.md](HUONG-DAN-CAI-DAT.md): cài đặt kỹ thuật, danh sách biến `.env`.
- [salebot/docs/2026-11-17-huong-dan-cai-vps.md](salebot/docs/2026-11-17-huong-dan-cai-vps.md): thuê VPS, Google service account, Telegram, khoá Pancake.
- [salebot/docs/2026-12-16-sao-luu-va-khoi-phuc.md](salebot/docs/2026-12-16-sao-luu-va-khoi-phuc.md): sao lưu.
