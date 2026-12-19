# SAO LƯU VÀ KHÔI PHỤC SALEBOT

Tài liệu cho chủ shop và người hỗ trợ kỹ thuật (hoặc Claude) khi cần dựng lại hệ thống.

## 1. Cái gì được sao lưu, nằm ở đâu

| Thứ cần giữ | Bản chính | Bản sao lưu |
|---|---|---|
| Code bot | Máy tính + VPS | GitHub `<tài-khoản>/<repo>` (private) |
| Database (đơn, hội thoại, khách cũ, giảm giá đã dùng…) | VPS `/opt/salebot/salebot/data/salebot.db` | Hằng đêm 2h: `/opt/backup/salebot-*.tar.zst` trên VPS (giữ 3 bản) → tải về Google Drive (giữ 2 bản) |
| `.env` (khoá Pancake, Claude, Telegram, token các page) | VPS | Nằm trong file `salebot-*.tar.zst` ở trên + **Bitwarden** |
| `secrets/service-account.json` (khoá Google Sheet) | VPS + máy | Trong file `.tar.zst` + file `may-*.zip` + **Bitwarden** |
| Ảnh sản phẩm, bảng size, khai báo, review, master-sale | VPS `data/` | Trong file `.tar.zst` |
| Trí nhớ của Claude (quy tắc giảm giá, review 20h, thông tin VPS…) và các skill | Máy: `C:\Users\Admin\.claude` | Hằng ngày 9h: `may-*.zip` trên Google Drive (giữ 14 bản) |
| Khoá SSH vào VPS `C:\Users\Admin\.ssh\salebot_vps` | Máy | **Bitwarden** (không để trên Drive) |

**Không** sao lưu (dựng lại được): log webhook thô `raw_webhooks.jsonl*`, ảnh lỗi `browser-errors`, `api_checks`, phiên đăng nhập nick phụ `browser-profile` (khi khôi phục đăng nhập lại nick qua noVNC).

Hai script làm việc này:
- `salebot/scripts/backup_vps.sh`: chạy trên VPS bằng cron, lỗi thì báo nhóm Telegram chính.
- `salebot/scripts/backup_windows.ps1`: chạy trên máy Windows bằng Task Scheduler, ghi nhật ký vào `backup-log.txt` trong thư mục sao lưu.

## 2. Cài đặt lần đầu

**Trên VPS** (Claude làm qua SSH):
```bash
chmod +x /opt/salebot/salebot/scripts/backup_vps.sh
mkdir -p /opt/backup
/opt/salebot/salebot/scripts/backup_vps.sh          # chạy thử 1 lần, ~5-10 phút
( crontab -l 2>/dev/null; echo '0 19 * * * /opt/salebot/salebot/scripts/backup_vps.sh >> /opt/backup/backup.log 2>&1' ) | crontab -
```
(19:00 UTC = 2:00 sáng giờ Việt Nam.)

**Trên máy Windows:**
1. Cài **Google Drive for Desktop** (drive.google.com/download), đăng nhập. Ổ `G:\My Drive` sẽ xuất hiện.
2. Mở PowerShell, chạy:
   ```powershell
   cd "C:\THANHCLAUDECODE\BOT SALE CHATPANCAKE\salebot\scripts"
   powershell -ExecutionPolicy Bypass -File backup_windows.ps1            # chạy thử
   powershell -ExecutionPolicy Bypass -File backup_windows.ps1 -Install   # cài lịch 9h hằng ngày
   ```
   Script tự tìm thư mục Google Drive và lưu vào `salebot-backup`. Không có Drive thì lưu vào `C:\SalebotBackup`.
3. Mở **Bitwarden** (miễn phí), tạo 3 Secure Note: nội dung `.env` trên VPS, nội dung `service-account.json`, nội dung khoá `salebot_vps`. Mỗi khi thêm page mới (token mới trong `.env`) thì cập nhật lại note.

**Nên làm thêm (tuỳ chọn):**
- Bật **DigitalOcean Backups** cho droplet (khoảng 20% giá droplet, tức khoảng $4.8/tháng): chụp toàn bộ VPS hằng tuần, khôi phục bằng một nút.
- Gắn **Reserved IP** (miễn phí khi đang gắn với droplet): nếu phải tạo VPS mới thì chuyển IP sang, giữ nguyên địa chỉ webhook trên Pancake.

## 3. Kiểm tra sao lưu có chạy không (mỗi tháng 1 lần)

- Mở Google Drive → `salebot-backup`: phải có `may-<hôm qua hoặc hôm nay>.zip` và `salebot-<1-2 ngày gần đây>.tar.zst`.
- Mở `backup-log.txt`: không có dòng `LỖI` hay `CẢNH BÁO`.
- Nhóm Telegram chính không có tin "Sao lưu VPS salebot THẤT BẠI".

## 4. Khôi phục

### Tình huống A: máy tính hỏng, VPS vẫn chạy
Bot vẫn trả lời khách bình thường, không cần vội. Trên máy mới:
1. Cài Git, Python 3.12, VS Code và extension Claude Code, Google Drive for Desktop.
2. Lấy code:
   ```powershell
   mkdir C:\THANHCLAUDECODE; cd C:\THANHCLAUDECODE
   git clone https://github.com/<tài-khoản>/<repo>.git "BOT SALE CHATPANCAKE"
   ```
3. Mở file `may-*.zip` mới nhất trên Drive (bấm đúp để giải nén):
   - Chép thư mục `claude\` vào `C:\Users\<tên>\.claude\` (gồm `projects\...\memory`, `skills`, `agents`, `settings.json`).
     Lưu ý: tên thư mục memory phải khớp đường dẫn dự án. Nếu đặt dự án đúng `C:\THANHCLAUDECODE\BOT SALE CHATPANCAKE` thì tên giữ nguyên là `c--THANHCLAUDECODE-BOT-SALE-CHATPANCAKE`.
   - Chép `salebot\secrets\` và `salebot\data\` vào thư mục dự án.
4. Lấy khoá SSH từ Bitwarden, lưu thành `C:\Users\<tên>\.ssh\salebot_vps`.
5. Chạy lại `backup_windows.ps1 -Install`.

### Tình huống B: VPS hỏng hoặc mất
1. Nếu đã bật DigitalOcean Backups: vào droplet → Backups → Restore. Xong. Nếu không thì làm tiếp các bước dưới.
2. Tạo droplet mới (Singapore, Ubuntu 24.04, 4GB) và cài Docker theo `2026-11-17-huong-dan-cai-vps.md` Phần 1 và 3.
3. Lấy code về `/opt/salebot`. Cần deploy key mới: `ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N ""`, dán `~/.ssh/id_ed25519.pub` vào GitHub → repo → Settings → Deploy keys.
   ```bash
   git clone git@github.com:<tài-khoản>/<repo>.git /opt/salebot
   ```
4. Chép bản sao lưu mới nhất từ Google Drive lên VPS rồi giải nén:
   ```bash
   # từ máy Windows:
   scp -i ~/.ssh/salebot_vps "G:\My Drive\salebot-backup\salebot-YYYYMMDD-HHMM.tar.zst" root@<IP mới>:/root/
   # trên VPS:
   apt install -y zstd
   tar -I zstd -xf /root/salebot-*.tar.zst -C /opt/salebot/salebot     # ra .env, secrets/, data/ (có salebot.db)
   cd /opt/salebot/salebot && docker compose up -d --build
   curl -s https://<IP-mới-gạch-ngang>.sslip.io/health
   ```
5. **Nếu IP đổi** (không dùng Reserved IP):
   - Sửa trong `.env` các biến có chứa IP hoặc `sslip.io`, rồi chạy `docker compose up -d`.
   - Vào Pancake, đổi URL webhook của **từng page** sang địa chỉ mới.
   - Đổi đường dẫn form `/khai-bao` đã gửi cho nhân viên.
6. Đăng nhập lại nick phụ vào Facebook và Pancake qua noVNC.
7. Cài lại cron sao lưu (mục 2).

Phần mất: dữ liệu từ lần sao lưu gần nhất (2h sáng) đến lúc hỏng. Khách vẫn còn nguyên trên Pancake, chỉ mất ghi chú nội bộ của bot trong khoảng đó.

### Tình huống C: chỉ database bị lỗi hoặc lỡ xoá dữ liệu
```bash
cd /opt/salebot/salebot
docker compose stop api
cp data/salebot.db data/salebot.db.hong-$(date +%F)      # giữ bản hỏng phòng khi cần
rm -f data/salebot.db-wal data/salebot.db-shm
tar -I zstd -xf "$(ls -1t /opt/backup/salebot-*.tar.zst | head -1)" -C . data/salebot.db
docker compose start api
```

### Tình huống D: mất cả máy lẫn VPS
Làm tình huống B (dùng bản trên Google Drive + Bitwarden), rồi đến tình huống A.
