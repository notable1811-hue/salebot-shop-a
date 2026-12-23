# Salebot Pancake: bắt đầu từ đây

Salebot là trợ lý bán hàng tự động cho shop dùng **Pancake**. Bot tự trả lời tin nhắn và bình luận Facebook, tư vấn size, báo giá và lên đơn trên Pancake POS. Khi cần người xử lý, bot báo về Telegram.

Tài liệu này dành cho **người mới hoàn toàn**: chưa từng dùng Claude Code, không biết lập trình. Bạn chỉ cần làm đúng thứ tự từ trên xuống. Phần khó sẽ có **Claude Code** (trợ lý AI chạy trên máy bạn) dẫn từng bước và chạy lệnh giúp.

---

## Toàn bộ quy trình

| Bước | Việc | Thời gian |
|---|---|---|
| 0 | Chuẩn bị tài khoản | 30 phút |
| 1 | Cài ứng dụng Claude trên máy tính | 15 phút |
| 2 | Lấy code bot về máy | 5 phút |
| 3 | Nhờ Claude Code dẫn đường | 1 phút |
| 4 | Thuê máy chủ (VPS) và tên miền | 30 phút |
| 5 | Tạo Google Sheet dữ liệu | 20 phút |
| 6 | Lấy khoá Telegram và Pancake | 20 phút |
| 7 | Đưa bot lên máy chủ | 30 phút |
| 8 | Gắn webhook, chạy thử, bật thật | 2–3 ngày chạy thử |
| 9 | Vận hành hằng ngày | |

---

## Bước 0: Chuẩn bị tài khoản

Đăng ký sẵn các tài khoản sau. Ghi mật khẩu vào trình quản lý mật khẩu hoặc sổ riêng.

| Tài khoản | Để làm gì | Chi phí |
|---|---|---|
| **Claude** gói Pro hoặc Max (claude.ai) | Dùng Claude Code để cài đặt và vận hành. Gói miễn phí không dùng được Claude Code | theo gói |
| **Claude Console** (platform.claude.com), nạp tiền | Lấy **API key** cho bot trả lời khách. Đây là tài khoản **khác** với gói Pro/Max ở trên | theo lượng tin; bot tự dừng khi chạm trần chi phí mỗi ngày |
| **DigitalOcean** (hoặc Vultr) | Thuê máy chủ chạy bot 24/7 | khoảng 24 USD/tháng |
| Tên miền, ví dụ `bot.tenshop.com` | Để Pancake gửi tin về bot. Lúc chạy thử có thể dùng tên miền miễn phí | khoảng 10 USD/năm |
| **Pancake** + **Pancake POS** | Shop đang dùng sẵn | gói hiện có |
| **Google** | Sheet dữ liệu sản phẩm | miễn phí |
| **Telegram** | Nhận cảnh báo | miễn phí |
| **GitHub** (không bắt buộc) | Lưu bản code riêng của bạn khi muốn sửa code | miễn phí |

---

## Bước 1: Cài ứng dụng Claude trên máy tính

Dùng **ứng dụng Claude cho Windows** (Claude Desktop). Ứng dụng có sẵn Claude Code, không cần mở cửa sổ dòng lệnh. Máy cần Windows 10 trở lên.

1. **Cài Git:** vào https://git-scm.com/download/win, tải bản cài, bấm **Next** đến hết. Claude cần Git để tải code bot về.
2. **Cài Claude:** vào https://claude.com/download, tải bản cho Windows, chạy file cài đặt.
3. Mở **Claude** từ menu Start, đăng nhập tài khoản Claude gói Pro hoặc Max.
4. Bấm tab **Code** ở đầu thanh bên trái. Nếu thanh chỉ hiện biểu tượng, rê chuột lên từng biểu tượng để xem tên.
   - Hiện lời mời nâng cấp: tài khoản chưa có gói trả phí.
   - Hiện lời nhắc đăng nhập: đăng nhập xong thì tắt ứng dụng và mở lại.

---

## Bước 2: Lấy code bot về máy

1. Tạo một thư mục trống, ví dụ `C:\salebot`.
2. Trong tab **Code**, nhìn hàng nút ngay dưới ô chat:
   - Nút đầu tiên là chọn môi trường: chọn dòng trên cùng trong nhóm **Local** (chạy trên máy bạn).
   - Nút bên cạnh là chọn thư mục: bấm **Open folder…** rồi chọn `C:\salebot`.
3. Ở hàng nút đó có ô chế độ quyền. Chọn **Manual**: Claude hỏi bạn trước mỗi lần sửa file hay chạy lệnh. Đây là chế độ an toàn nhất cho người mới.
4. Dán vào ô chat:
   ```
   Hãy tải code từ https://github.com/notable1811-hue/salebot-shop-a.git vào đúng thư mục này (git clone vào thư mục hiện tại).
   ```
   Claude hỏi cho phép chạy lệnh `git clone` thì bấm cho phép.
5. Mở thư mục `C:\salebot` trong File Explorer. Thấy file `README.md`, `CLAUDE.md` và thư mục `salebot` là xong.
6. **Mở một phiên chat mới** trong tab **Code**, vẫn chọn thư mục `C:\salebot`. Claude chỉ đọc hướng dẫn riêng của dự án (`CLAUDE.md`) khi bắt đầu phiên, nên cần phiên mới sau khi đã có code.

> Không cài được Git? Trên trang https://github.com/notable1811-hue/salebot-shop-a bấm nút xanh **Code** → **Download ZIP**, giải nén vào `C:\salebot` (sao cho `README.md` nằm ngay trong `C:\salebot`), rồi làm tiếp từ mục 6.
>
> Nếu sau này bạn sẽ sửa code, nên có repo GitHub **riêng tư** của mình. Bạn có thể nhờ Claude: "Tạo repo GitHub riêng tư của tôi tên salebot và đẩy code lên".
>
> Dùng VS Code thay cho ứng dụng: cài tiện ích **Claude Code** của Anthropic trong mục Extensions, mở thư mục `C:\salebot`, bấm biểu tượng Claude màu cam. Dùng dòng lệnh: mở PowerShell, chạy `irm https://claude.ai/install.ps1 | iex`, mở lại PowerShell, vào thư mục bằng `cd C:\salebot` rồi gõ `claude`.

---

## Bước 3: Nhờ Claude Code dẫn đường

Trong phiên chat mới ở tab **Code** (thư mục `C:\salebot`), dán câu sau:

```
Tôi là người mới, không biết lập trình. Hãy đọc README.md và HUONG-DAN-CAI-DAT.md rồi dẫn tôi cài bot từ Bước 4, mỗi lần một bước. Chờ tôi báo xong mới sang bước tiếp.
```

Từ đây Claude sẽ dẫn bạn đi tiếp. Các bước 4–9 bên dưới là bản đồ để bạn biết mình đang ở đâu.

**Quy tắc khi chat với Claude:**

| Gửi cho Claude được | **Không bao giờ** gửi vào chat |
|---|---|
| IP máy chủ, tên miền | API key Claude |
| page_id, shop_id, id kho | Token page Pancake, API key POS |
| Email service account Google | Nội dung file JSON của Google |
| chat_id Telegram | Token bot Telegram, mật khẩu VPS |

Các khoá bí mật chỉ dán vào file `.env` **trên máy chủ**. Lỡ gửi một khoá vào chat thì tạo lại khoá đó ngay.

Ở chế độ **Manual**, trước khi sửa file hay chạy lệnh Claude sẽ hỏi bạn cho phép. Hãy đọc lời giải thích của Claude rồi mới bấm cho phép.

---

## Bước 4: Thuê máy chủ và tên miền

Làm theo [salebot/docs/2026-11-17-huong-dan-cai-vps.md](salebot/docs/2026-11-17-huong-dan-cai-vps.md), **Phần 1 đến Phần 3**:
- Thuê VPS Ubuntu 24.04, **4 GB RAM**, vùng Singapore.
- Trỏ tên miền về IP máy chủ. Chưa có tên miền thì dùng `<IP>.sslip.io`.
- Cài Docker lên máy chủ.

**Mẹo:** nhờ Claude "tạo SSH key và hướng dẫn tôi gắn vào VPS". Sau đó Claude chạy được lệnh trên máy chủ giúp bạn, bạn không phải gõ tay.

---

## Bước 5: Tạo Google Sheet dữ liệu

1. Mở link **Sheet mẫu BOT_DATA** mà người giao bot gửi cho bạn → **Tệp → Tạo bản sao** → đặt tên `BOT_DATA`.
2. Tạo Google service account (tài khoản robot đọc Sheet): làm theo **Phần 4** của tài liệu VPS.
3. Bấm **Chia sẻ** Sheet cho email service account, quyền **Người chỉnh sửa**.
4. Điền dữ liệu, giữ nguyên tên tab và tên cột:
   - `PAGES`: mỗi page một dòng; để `dang_chay` = FALSE và `che_do` = `shadow` cho đến Bước 8.
   - `SAN_PHAM`, `BANG_SIZE`, `KHUYEN_MAI`: sản phẩm, bảng size, giá combo. Làm theo các dòng mẫu `VD-`.
   - `CHINH_SACH`: sửa cho đúng chính sách shop bạn rồi đánh `da_xac_nhan` = TRUE. Dòng nào FALSE thì bot không dùng.

---

## Bước 6: Lấy khoá Telegram và Pancake

- **Telegram:** tạo bot và nhóm nhận cảnh báo, làm theo **Phần 5** của tài liệu VPS.
- **Pancake:** lấy API key POS, shop_id và token từng page, làm theo **Phần 6** của tài liệu VPS.
- **Claude API key:** vào platform.claude.com → **API Keys** → **Create Key**.

Giữ các khoá này trong sổ riêng, chưa dán vào đâu cả.

---

## Bước 7: Đưa bot lên máy chủ

Làm theo [HUONG-DAN-CAI-DAT.md](HUONG-DAN-CAI-DAT.md), **mục 3 đến mục 5**. Tóm tắt:
1. Tải code lên máy chủ vào thư mục `/opt/salebot`.
2. Tạo file `.env` từ `.env.example`, **tự tay** dán các khoá vào bằng lệnh `nano`. Claude chỉ cho bạn dòng nào điền gì.
3. Dán file JSON Google vào `secrets/service-account.json`.
4. Chạy `docker compose up -d --build`.
5. Mở `https://<tên miền>/health`. Thấy `{"ok":true,...}` là bot đã chạy.

---

## Bước 8: Gắn webhook, chạy thử, bật thật

1. Trong Pancake, mỗi page vào **Cài đặt → Webhook**, dán:
   ```
   https://<tên miền>/webhook/pancake/<WEBHOOK_SECRET>/<page_id>
   ```
2. Trong Sheet, tab `PAGES`: đặt `dang_chay` = TRUE, vẫn giữ `che_do` = `shadow`. Ở chế độ này bot **chỉ soạn thử**, ghi câu trả lời vào tab `SHADOW_LOG`, không gửi cho khách.
3. Chạy thử 2–3 ngày. Mỗi tối đọc `SHADOW_LOG`, thấy câu nào sai thì sửa dữ liệu trong Sheet, hoặc nhờ Claude sửa cách bot trả lời.
4. Ổn rồi thì đổi `che_do` = `live` cho từng page, bắt đầu từ 1 page.

---

## Bước 9: Vận hành hằng ngày

Mở ứng dụng Claude → tab **Code** → thư mục `C:\salebot`, rồi nhờ Claude. Ví dụ:

| Muốn | Nói với Claude |
|---|---|
| Xem bot có lỗi không | "Xem log bot trên VPS 2 giờ qua, có lỗi gì không?" |
| Xem bot đã trả lời khách ra sao | "Chạy review 24 giờ qua và tóm tắt các chỗ bot trả lời chưa tốt" |
| Thêm sản phẩm | Không cần Claude: thêm dòng vào tab `SAN_PHAM`, `BANG_SIZE`, `KHUYEN_MAI`. Bot tự tải lại sau 15 phút |
| Đổi cách bot tư vấn hoặc chính sách giảm giá | "Sửa để bot … rồi chạy test và cập nhật lên VPS" |
| Tắt bot 1 page | Đặt `dang_chay` = FALSE trong tab `PAGES` |
| **Tắt gấp toàn bộ bot** | "Bật BOT_KILL_SWITCH trên VPS" (hoặc tự sửa `BOT_KILL_SWITCH=true` trong `.env` rồi chạy `docker compose up -d`) |

---

## Khi gặp sự cố

| Hiện tượng | Làm gì |
|---|---|
| `/health` không mở được | Nhờ Claude: "Kiểm tra container trên VPS và log của caddy, api" |
| Bot không trả lời khách | Kiểm tra `dang_chay`, `che_do` trong tab `PAGES`, webhook trong Pancake, rồi xem log |
| Telegram báo hết trần chi phí | Bot tự dừng đến hôm sau. Muốn nâng trần thì sửa `DAILY_COST_LIMIT_USD` trong `.env` |
| Bot trả lời sai thông tin sản phẩm | Sửa trong Sheet trước. Sheet đúng mà bot vẫn sai thì nhờ Claude xem |
| Lỡ gửi khoá bí mật vào chat | Tạo lại khoá đó ngay trên trang gốc (Pancake, Claude, Telegram), rồi cập nhật `.env` |

Tài liệu chi tiết:
- [HUONG-DAN-CAI-DAT.md](HUONG-DAN-CAI-DAT.md): cài đặt kỹ thuật, danh sách biến `.env`.
- [salebot/docs/2026-11-17-huong-dan-cai-vps.md](salebot/docs/2026-11-17-huong-dan-cai-vps.md): thuê VPS, Google, Telegram, Pancake.
- [salebot/docs/2026-12-16-sao-luu-va-khoi-phuc.md](salebot/docs/2026-12-16-sao-luu-va-khoi-phuc.md): sao lưu và khôi phục.
