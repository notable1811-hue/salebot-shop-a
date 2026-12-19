#!/usr/bin/env bash
# Sao lưu salebot hằng đêm trên VPS.
#
# Tạo /opt/backup/salebot-YYYYMMDD-HHMM.tar.zst gồm:
#   data/salebot.db   (bản sao an toàn bằng SQLite backup API, bot vẫn chạy bình thường)
#   .env, secrets/    (khoá API, service account Google)
#   data/...          (ảnh, khai báo sản phẩm, review, master-sale...)
# Bỏ qua: raw_webhooks.jsonl* (log thô), browser-errors, api_checks, logs, browser-upload,
#         browser-profile (phiên đăng nhập nick phụ, đăng nhập lại qua noVNC khi khôi phục).
# Giữ KEEP bản mới nhất (mặc định 3). Lỗi → báo Telegram nhóm chính.
#
# Cài cron (2h sáng giờ VN = 19:00 UTC):
#   0 19 * * * /opt/salebot/salebot/scripts/backup_vps.sh >> /opt/backup/backup.log 2>&1
# Khôi phục: xem docs/2026-12-16-sao-luu-va-khoi-phuc.md
set -Eeuo pipefail

APP=${APP:-/opt/salebot/salebot}
DEST=${DEST:-/opt/backup}
KEEP=${KEEP:-3}
MIN_FREE_GB=${MIN_FREE_GB:-10}
STAMP=$(date -u +%Y%m%d-%H%M)
WORK="$DEST/.work-$STAMP"
OUT="$DEST/salebot-$STAMP.tar.zst"

env_get() { grep -m1 "^$1=" "$APP/.env" 2>/dev/null | cut -d= -f2- | tr -d '"\r' || true; }

notify_fail() {
  local msg="⚠️ Sao lưu VPS salebot THẤT BẠI ($STAMP UTC): $1. Xem /opt/backup/backup.log"
  echo "$msg"
  local token chat
  token=$(env_get TELEGRAM_BOT_TOKEN); chat=$(env_get TELEGRAM_CHAT_ID)
  if [[ -n "$token" && -n "$chat" ]]; then
    curl -s -m 20 "https://api.telegram.org/bot$token/sendMessage" \
      --data-urlencode "chat_id=$chat" --data-urlencode "text=$msg" >/dev/null || true
  fi
}

cleanup() { rm -rf "$WORK" "$OUT.part"; }
trap 'notify_fail "lỗi ở dòng $LINENO"; cleanup' ERR
trap cleanup EXIT

mkdir -p "$DEST"
echo "== $(date -u '+%F %T') UTC: bắt đầu sao lưu"

free_gb=$(df -BG --output=avail "$DEST" | tail -1 | tr -dc '0-9')
if (( free_gb < MIN_FREE_GB )); then
  notify_fail "ổ đĩa chỉ còn ${free_gb}GB trống (cần ≥ ${MIN_FREE_GB}GB)"
  exit 1
fi

mkdir -p "$WORK"

# 1) Sao chép database an toàn trong lúc bot đang ghi (WAL), rồi kiểm tra bản sao.
python3 - "$APP/data/salebot.db" "$WORK/salebot.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1], timeout=60)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
src.close()
ok = dst.execute("PRAGMA quick_check").fetchone()[0]
dst.close()
if ok != "ok":
    sys.exit(f"quick_check: {ok}")
print("database OK")
PY

# 2) Nén. --exclude phải đứng trước các đường dẫn.
# tar trả mã 1 khi có file đổi trong lúc đọc (bot vẫn chạy) — chấp nhận được.
set +e
tar -cf - --warning=no-file-changed --warning=no-file-removed \
  --exclude='data/salebot.db' --exclude='data/salebot.db-*' \
  --exclude='data/raw_webhooks.jsonl*' \
  --exclude='data/browser-errors' --exclude='data/api_checks' \
  --exclude='data/logs' --exclude='data/browser-upload' \
  --exclude='__pycache__' \
  --transform='s,^salebot\.db$,data/salebot.db,' \
  -C "$WORK" salebot.db \
  -C "$APP" .env secrets data \
  | zstd -q -T0 -6 -o "$OUT.part"
st=("${PIPESTATUS[@]}")
set -e
if (( st[0] > 1 || st[1] != 0 )); then
  notify_fail "nén thất bại (tar=${st[0]}, zstd=${st[1]})"
  exit 1
fi
zstd -q -t "$OUT.part"
mv "$OUT.part" "$OUT"
echo "Đã tạo $OUT ($(du -h "$OUT" | cut -f1))"

# 3) Giữ KEEP bản mới nhất.
ls -1t "$DEST"/salebot-*.tar.zst 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f --
echo "== $(date -u '+%F %T') UTC: xong. Đang giữ: $(ls -1 "$DEST"/salebot-*.tar.zst | wc -l) bản"
