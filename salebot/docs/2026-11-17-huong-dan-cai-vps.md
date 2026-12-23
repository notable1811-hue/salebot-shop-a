# HƯỚNG DẪN CHUẨN BỊ MÁY CHỦ CHO SALEBOT

> Dành cho chủ shop. Làm lần lượt từ Phần 1 đến Phần 6. Mỗi phần xong thì đánh dấu ✅.
> Khi gặp chữ trong khung xám như `lệnh này` — đó là lệnh, **copy nguyên văn** rồi dán.
>
> ⚠️ **Quy tắc vàng:** Không gửi mật khẩu, token, API key, file JSON qua chat (kể cả cho Claude). Chỉ dán chúng vào file `.env` trên máy chủ ở Phần 6.

Tổng thời gian: khoảng 60–90 phút.

---

## Phần 1 – Thuê VPS ở Singapore (≈15 phút)

Đề xuất **DigitalOcean** (giao diện đơn giản, có vùng Singapore). Vultr cũng được, các bước tương tự.

1. Vào https://www.digitalocean.com → **Sign up** → đăng ký bằng email công ty → thêm thẻ thanh toán.
2. Bấm nút xanh **Create** (góc trái trên) → kéo xuống nhóm **CORE CLOUD** → bấm **Droplet** (bỏ qua các mục AI/Database phía trên).
3. **Choose Region:** chọn **Singapore**.
4. **Choose an image:** chọn **Ubuntu** → phiên bản **24.04 (LTS) x64**.
5. **Choose Size:** chọn **Basic** → **Regular** → gói **2 vCPU / 4 GB** (khoảng 24 USD/tháng; kiểm tra giá hiện tại trên trang). Bot có thêm một trình duyệt dự phòng chiếm khoảng 2 GB, nên không chọn gói nhỏ hơn.
6. **Authentication:** chọn **Password** → đặt mật khẩu mạnh (≥16 ký tự). **Ghi vào sổ / trình quản lý mật khẩu**, không gửi qua chat.
7. **Hostname:** gõ `salebot`.
8. Bấm **Create Droplet**. Chờ 1 phút.
9. Trong danh sách Droplets, **copy địa chỉ IP** (dạng `128.199.x.x`). Đây là **IP máy chủ**.

✅ Kết quả: có 1 IP máy chủ.

---

## Phần 2 – Trỏ tên miền về máy chủ (≈10 phút)

> **Công ty chưa có tên miền?** Bỏ qua phần này. Giai đoạn thử dùng tên miền miễn phí dạng `<IP>.sslip.io`, trong đó IP viết dấu gạch ngang thay dấu chấm (ví dụ IP `128.199.10.20` → `128-199-10-20.sslip.io`). Tên này tự trỏ về IP máy chủ, không cần cài đặt gì. Trước khi chạy thật trên nhiều page, nên mua tên miền riêng (khoảng 10 USD/năm) rồi làm theo các bước dưới.

Cần 1 tên miền phụ cho bot, ví dụ `bot.tenmiencongty.com`. Nếu công ty đã có tên miền thì dùng luôn, không cần mua mới.

1. Đăng nhập nơi quản lý tên miền (Cloudflare, Namecheap, Mắt Bão, PA Việt Nam…).
2. Vào mục **DNS** của tên miền.
3. Bấm **Add record / Thêm bản ghi**:
   - **Type:** `A`
   - **Name / Host:** `bot`
   - **Value / IPv4:** IP máy chủ ở Phần 1
   - **TTL:** Auto
   - Nếu dùng Cloudflare: tắt đám mây cam (chọn **DNS only**, đám mây màu xám).
4. Lưu.

✅ Kết quả: tên miền `bot.<tên miền của anh>`. **Báo cho Claude tên miền này** (tên miền không phải bí mật).

---

## Phần 3 – Cài Docker lên máy chủ (≈10 phút)

1. Trên máy tính Windows, bấm phím **Windows** → gõ `PowerShell` → Enter.
2. Dán lệnh sau (thay `IP` bằng IP máy chủ) → Enter:
   ```
   ssh root@IP
   ```
3. Lần đầu sẽ hỏi `Are you sure you want to continue connecting` → gõ `yes` → Enter.
4. Nhập mật khẩu ở Phần 1 (khi gõ sẽ **không hiện ký tự**, cứ gõ rồi Enter).
5. Thấy dòng `root@salebot:~#` là đã vào máy chủ. Dán lần lượt từng lệnh sau, chờ chạy xong mới dán lệnh tiếp:
   ```
   apt update && apt upgrade -y
   ```
   ```
   curl -fsSL https://get.docker.com | sh
   ```
   ```
   ufw allow OpenSSH && ufw allow 80 && ufw allow 443 && ufw --force enable
   ```
   ```
   docker --version
   ```
6. Lệnh cuối hiện ra `Docker version ...` là thành công. Gõ `exit` để thoát.

✅ Kết quả: máy chủ đã có Docker và tường lửa.

---

## Phần 4 – Tạo Google service account (≈15 phút)

Đây là "tài khoản robot" để bot đọc/ghi Google Sheet `BOT_DATA`.

1. Vào https://console.cloud.google.com bằng tài khoản Google của công ty.
2. Thanh trên cùng → bấm ô chọn project → **New Project** → tên `salebot` → **Create**. Chờ xong thì chọn project `salebot`.
3. Ô tìm kiếm trên cùng gõ `Google Sheets API` → bấm vào → **Enable**.
4. Làm tương tự với `Google Drive API` → **Enable**.
5. Ô tìm kiếm gõ `Service Accounts` → bấm vào → **+ Create service account**:
   - Tên: `salebot-sheet` → **Create and continue** → bỏ qua phần quyền → **Done**.
6. Trong danh sách, bấm vào email vừa tạo (dạng `salebot-sheet@salebot-xxxx.iam.gserviceaccount.com`). **Copy email này** — gửi cho Claude được (không phải bí mật).
7. Tab **Keys** → **Add key** → **Create new key** → **JSON** → **Create**. Máy sẽ tải về 1 file `.json`.
   - ⚠️ File này là **chìa khóa**. Không gửi qua chat, Zalo, email. Để trong thư mục riêng trên máy anh.
8. Mở Google Sheet `BOT_DATA` (bản sao bạn tạo từ Sheet mẫu) → nút **Chia sẻ** → dán email ở bước 6 → quyền **Người chỉnh sửa** → bỏ tick "Thông báo" → **Chia sẻ**.

✅ Kết quả: 1 file JSON trên máy anh + email service account.

---

## Phần 5 – Tạo bot Telegram nhận cảnh báo (≈5 phút)

1. Mở Telegram → tìm **@BotFather** (có tick xanh) → bấm **Start**.
2. Gõ `/newbot` → đặt tên, ví dụ `Salebot Canh Bao` → đặt username kết thúc bằng `bot`, ví dụ `tenshop_salebot_bot`.
3. BotFather trả về 1 dòng **token** dạng `123456789:AA...`. Đây là bí mật — giữ lại cho Phần 6.
4. Tạo 1 nhóm Telegram (ví dụ "Cảnh báo Salebot"), thêm bot vừa tạo vào nhóm, rồi nhắn 1 câu bất kỳ trong nhóm.
5. Mở trình duyệt, vào địa chỉ (thay `TOKEN`):
   `https://api.telegram.org/botTOKEN/getUpdates`
6. Tìm đoạn `"chat":{"id":-100...` → con số (có dấu `-`) đó là **chat id**.

✅ Kết quả: token Telegram + chat id.

---

## Phần 6 – Lấy khóa Pancake và điền file `.env` (làm khi Claude báo sẵn sàng)

Đã đối chiếu với tài liệu chính thức của Pancake. Anh làm như sau:

1. **POS API key — làm cho cả 2 shop:**
   - Vào pos.pancake.vn → **shop chính** (shop bot lên đơn) → **Truy cập**.
   - **Cài đặt** → **Ứng dụng** → **Webhook/API** → tab **API Key** → **Thêm**. Ghi chú "Salebot". Copy key.
   - **shop_id**: là dãy số trên thanh địa chỉ trình duyệt khi đang ở trong shop (dạng `pos.pancake.vn/shop/123456789/...`). Số này không phải bí mật, gửi Claude được.
   - Làm y hệt cho **shop kho Thái** (nếu có).
2. **Page Access Token cho 3 page thử:**
   - Mở page trong Pancake (pancake.vn) → **Cài đặt** → **Công cụ** → copy **Page Access Token**.
   - Nếu token từng bị gửi qua chat, bấm **tạo lại** token. Token cũ mất hiệu lực ngay.
   - Token này **không tự hết hạn**, nên càng phải giữ kín.
3. **Webhook (bật ở bước sau, chưa làm vội):** theo tài liệu Pancake, **mỗi page bật webhook tốn thêm 1 slot kết nối** trong gói Pancake. Anh vào **Cài đặt gói (Subscription)** kiểm tra còn bao nhiêu slot trống, báo Claude con số này.

Khi điền `.env`, Claude sẽ đưa lệnh copy-paste để mở file trên máy chủ và chỗ dán từng giá trị.

---

## Gửi cho Claude sau khi xong

| Thông tin | Gửi qua chat được? |
|---|---|
| IP máy chủ | ✅ |
| Tên miền bot | ✅ |
| Email service account | ✅ |
| Mật khẩu VPS, token Telegram, chat id, POS API key, token page, file JSON | ❌ **Không** — chỉ dán vào `.env` trên máy chủ |
