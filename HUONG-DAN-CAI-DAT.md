# HƯỚNG DẪN CÀI ĐẶT SALEBOT PANCAKE

Bot tự trả lời tin nhắn và bình luận Facebook của shop qua Pancake, tư vấn size, báo giá và lên đơn trên Pancake POS. Bot dùng AI Claude và báo cho chủ shop qua Telegram.

Thời gian cài: khoảng 2 giờ. Không cần biết lập trình, chỉ cần copy và dán lệnh theo đúng thứ tự.

---

## 0. Cần chuẩn bị

| Thứ cần có | Dùng để làm gì | Chi phí |
|---|---|---|
| VPS Ubuntu 4GB RAM (DigitalOcean, Vultr…) | Máy chủ chạy bot 24/7 | ~24 USD/tháng |
| Một tên miền, ví dụ `bot.tenshop.com` | Để Pancake gửi tin về bot | ~10 USD/năm |
| Tài khoản Claude API (platform.claude.com) + nạp tiền | AI trả lời khách | tùy lượng tin, có giới hạn mỗi ngày |
| Pancake (pancake.vn) + Pancake POS | Nhận tin page, lên đơn | gói Pancake hiện có |
| Google account | Sheet dữ liệu sản phẩm BOT_DATA | miễn phí |
| Telegram | Nhận cảnh báo, duyệt khai báo | miễn phí |

## 1. Thuê VPS, trỏ tên miền, cài Docker, tạo Google và Telegram

Làm theo [salebot/docs/2026-11-17-huong-dan-cai-vps.md](salebot/docs/2026-11-17-huong-dan-cai-vps.md), từ Phần 1 đến Phần 5.

Kết quả cần có: IP máy chủ, tên miền đã trỏ về IP đó, file `service-account.json` của Google, token bot Telegram và chat_id nhóm Telegram.

## 2. Tạo Google Sheet BOT_DATA

1. Xin người giao bot một **bản sao trống** của Sheet BOT_DATA. Người giao làm: File → Tạo bản sao, xoá dữ liệu nhưng giữ hàng tiêu đề và các dòng có mã bắt đầu bằng `VD-`.
   Sheet có các tab: `PAGES, SAN_PHAM, BANG_SIZE, KHUYEN_MAI, GIAM_GIA, CHINH_SACH, CAU_MAU, THE, BO_ANH, SHADOW_LOG`. **Không đổi tên tab và tên cột.**
2. Bấm **Chia sẻ** Sheet cho email của service account (dạng `...@...iam.gserviceaccount.com`), quyền **Người chỉnh sửa**.
3. Copy ID sheet: phần nằm giữa `/d/` và `/edit` trên link.
4. Tab `PAGES`: mỗi page một dòng, gồm `page_id`, tên page, `dang_chay` = TRUE, `che_do` = `shadow`.
   (`shadow` = bot chỉ soạn thử, ghi vào SHADOW_LOG, không gửi khách. Chạy thử vài ngày ổn rồi mới đổi sang `live`.)
5. Nhập sản phẩm, bảng size, khuyến mãi vào các tab còn lại, theo đúng mẫu dòng `VD-`.

## 3. Lấy khoá Pancake

Làm theo Phần 6 của tài liệu VPS ở bước 1:
- **POS API key + shop_id** của shop chính (shop bot lên đơn). Nếu có kho Thái riêng thì lấy thêm cho shop kho Thái.
- **Page Access Token** của từng page.
- **id kho xuất hàng** (`ORDER_WAREHOUSE_ID`). Sau khi điền xong khoá POS (bước 4), chạy lệnh sau để xem danh sách kho:
  ```
  docker compose run --rm -v ./scripts:/app/scripts api python scripts/check_pos_api.py
  ```

## 4. Đưa code lên máy chủ và điền `.env`

```bash
ssh root@<IP-VPS>
git clone <link repo được chia sẻ> /opt/salebot
cd /opt/salebot/salebot
cp .env.example .env
nano .env            # điền từng dòng theo ghi chú trong file, Ctrl+O lưu, Ctrl+X thoát
mkdir -p secrets && nano secrets/service-account.json   # dán nội dung file JSON của Google
```

Các dòng **bắt buộc** trong `.env`:

| Biến | Lấy ở đâu |
|---|---|
| `DOMAIN` | tên miền ở bước 1 |
| `WEBHOOK_SECRET` | chạy `openssl rand -hex 24`, dán kết quả |
| `ANTHROPIC_API_KEY` | platform.claude.com → API keys |
| `POS_VN_API_KEY`, `POS_VN_SHOP_ID`, `ORDER_WAREHOUSE_ID` | bước 3 |
| `OWN_WAREHOUSE_NAME`, `OWN_BRAND` | tên kho của mình trên POS; mã đội 2 chữ trong mã hàng (vd `4S26JLSM1589` → `JL`) |
| `PAGE_TOKEN_<page_id>` | mỗi page một dòng; xoá 2 dòng mẫu `111…`, `222…` |
| `BOT_DATA_SHEET_ID` | bước 2 |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | bước 1 |
| `DAILY_COST_LIMIT_USD` | trần chi phí AI mỗi ngày, vượt là bot tự dừng |

Để trống được: `POS_TH_*` (nếu không có kho Thái), `BROWSER_*`/`VNC_*` (gửi dự phòng bằng nick phụ, bật sau), `FORM_ADMIN_PASSWORD` (link khai báo sản phẩm cho nhân viên).

## 5. Chạy bot

```bash
cd /opt/salebot/salebot
docker compose up -d --build
docker compose logs -f api        # xem log, Ctrl+C để thoát
curl https://<DOMAIN>/health      # phải trả {"ok":true,...}
```

## 6. Gắn webhook Pancake

Với từng page trong Pancake: **Cài đặt → Webhook**, dán URL:

```
https://<DOMAIN>/webhook/pancake/<WEBHOOK_SECRET>/<page_id>
```

Lưu ý: mỗi page bật webhook tốn 1 slot kết nối trong gói Pancake.

## 7. Chạy thử rồi bật thật

1. Để các page ở `che_do = shadow` 2–3 ngày. Xem câu bot soạn ở tab `SHADOW_LOG`.
2. Sửa sản phẩm, chính sách, câu mẫu trong Sheet cho đúng cách bán của shop. Bot tự tải lại Sheet sau 15 phút.
3. Khi đã ổn, đổi `che_do` sang `live` cho từng page.
4. Muốn tắt gấp toàn bộ bot: đặt `BOT_KILL_SWITCH=true` trong `.env` rồi chạy `docker compose up -d`. Muốn tắt 1 page: đặt `dang_chay` = FALSE trong tab `PAGES`.

## 8. Những gì cần tự chỉnh cho shop của bạn

Bản mẫu này được viết cho **shop thời trang bán ở Thái Lan** (trả lời tiếng Thái, tiền baht, giao COD, tư vấn size theo chiều cao/cân nặng). Nếu shop bạn khác, cần sửa:

| Nội dung | Nằm ở |
|---|---|
| Sản phẩm, giá, bảng size, khuyến mãi, câu mẫu, chính sách | Google Sheet BOT_DATA (không cần sửa code) |
| Giọng văn, quy tắc tư vấn của bot | [salebot/app/agent/prompt.py](salebot/app/agent/prompt.py) |
| Chính sách giảm giá (khách mới / khách cũ) | [salebot/app/logic/pricing.py](salebot/app/logic/pricing.py) |
| Quy tắc chọn size | [salebot/app/logic/sizing.py](salebot/app/logic/sizing.py), [salebot/docs/2026-11-17-quy-tac-tu-van-size.md](salebot/docs/2026-11-17-quy-tac-tu-van-size.md) |
| Tên page trong báo cáo review hằng ngày | tạo file `salebot/data/page_names.json` dạng `{"<page_id>": "Tên page"}` |

Sửa code xong thì chạy `docker compose up -d --build` để cập nhật.

## 9. Sao lưu

Xem [salebot/docs/2026-12-16-sao-luu-va-khoi-phuc.md](salebot/docs/2026-12-16-sao-luu-va-khoi-phuc.md).

## Bảo mật

- **Không bao giờ** gửi file `.env`, `service-account.json`, API key hay token qua chat, email hoặc commit lên git.
- Token nào lỡ bị lộ thì tạo lại ngay trên Pancake hoặc Claude.
