<#
Sao lưu salebot từ máy Windows vào một thư mục (nên là thư mục Google Drive để có bản trên mây).

Mỗi lần chạy:
  1) Nén phần chỉ có trên máy này -> may-YYYYMMDD-HHMM.zip
       - Trí nhớ của Claude về các dự án (C:\Users\<tên>\.claude\projects\*\memory)
       - Skill, agent, settings.json của Claude (C:\Users\<tên>\.claude)
       - salebot\secrets (service-account.json) và salebot\data trên máy
  2) Tải bản sao lưu mới nhất của VPS (/opt/backup/salebot-*.tar.zst) về, nếu chưa có.
  3) Giữ $KeepLocal bản máy và $KeepVps bản VPS mới nhất.

Chạy tay:            powershell -ExecutionPolicy Bypass -File backup_windows.ps1
Đổi thư mục đích:    ... -Dest "G:\My Drive\salebot-backup"
Bỏ qua tải từ VPS:   ... -SkipVps
Cài lịch chạy hằng ngày 9h sáng (Task Scheduler): ... -Install
Khôi phục: xem salebot\docs\2026-12-16-sao-luu-va-khoi-phuc.md
#>
param(
  [string]$Dest = "",
  [string]$VpsHost = "root@IP-VPS-CUA-BAN",
  [string]$SshKey = "$env:USERPROFILE\.ssh\salebot_vps",
  [int]$KeepLocal = 14,
  [int]$KeepVps = 2,
  [switch]$SkipVps,
  [switch]$Install
)
$ErrorActionPreference = "Stop"

$Repo = (Resolve-Path "$PSScriptRoot\..\..").Path      # ...\BOT SALE CHATPANCAKE
$ClaudeDir = Join-Path $env:USERPROFILE ".claude"

if (-not $Dest) {
  # Tự tìm thư mục Google Drive for Desktop, không có thì dùng C:\SalebotBackup
  $candidates = @("G:\My Drive", "G:\Drive của tôi", "$env:USERPROFILE\My Drive", "$env:USERPROFILE\Google Drive")
  $drive = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
  if ($drive) { $Dest = Join-Path $drive "salebot-backup" } else { $Dest = "C:\SalebotBackup" }
}
New-Item -ItemType Directory -Force $Dest | Out-Null
$Log = Join-Path $Dest "backup-log.txt"
function Write-Log($msg) {
  $line = "{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
  Write-Host $line
  Add-Content -Path $Log -Value $line -Encoding UTF8
}

if ($Install) {
  $action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PSCommandPath`" -Dest `"$Dest`""
  $trigger = New-ScheduledTaskTrigger -Daily -At 9:00am
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 3)
  Register-ScheduledTask -TaskName "Salebot Backup" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
  Write-Log "Đã cài lịch 'Salebot Backup' chạy 9:00 hằng ngày (chạy bù khi máy bật lại) -> $Dest"
  exit 0
}

function Remove-Old($pattern, $keep) {
  Get-ChildItem -Path $Dest -Filter $pattern | Sort-Object LastWriteTime -Descending |
    Select-Object -Skip $keep | ForEach-Object { Remove-Item $_.FullName -Force; Write-Log "Xoá bản cũ $($_.Name)" }
}

$failed = $false
$stamp = Get-Date -Format "yyyyMMdd-HHmm"

# ---------- 1) Phần trên máy ----------
try {
  $stage = Join-Path $env:TEMP "salebot-backup-$stamp"
  New-Item -ItemType Directory -Force $stage | Out-Null

  # Trí nhớ Claude của mọi dự án (chỉ thư mục memory, không lấy lịch sử hội thoại)
  Get-ChildItem (Join-Path $ClaudeDir "projects") -Directory -ErrorAction SilentlyContinue | ForEach-Object {
    $mem = Join-Path $_.FullName "memory"
    if (Test-Path $mem) {
      $null = robocopy $mem (Join-Path $stage "claude\projects\$($_.Name)\memory") /E /NFL /NDL /NJH /NJS /NP
    }
  }
  foreach ($sub in @("skills", "agents")) {
    $src = Join-Path $ClaudeDir $sub
    if (Test-Path $src) { $null = robocopy $src (Join-Path $stage "claude\$sub") /E /NFL /NDL /NJH /NJS /NP }
  }
  $settings = Join-Path $ClaudeDir "settings.json"
  if (Test-Path $settings) { Copy-Item $settings (Join-Path $stage "claude\settings.json") }

  # Bí mật + dữ liệu salebot trên máy
  foreach ($sub in @("secrets", "data")) {
    $src = Join-Path $Repo "salebot\$sub"
    if (Test-Path $src) { $null = robocopy $src (Join-Path $stage "salebot\$sub") /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ }
  }
  $envFile = Join-Path $Repo "salebot\.env"
  if (Test-Path $envFile) { Copy-Item $envFile (Join-Path $stage "salebot\.env") }

  $zip = Join-Path $Dest "may-$stamp.zip"
  & tar.exe -a -cf $zip -C $stage claude salebot
  if ($LASTEXITCODE -ne 0) { throw "tar.exe lỗi $LASTEXITCODE" }
  Remove-Item $stage -Recurse -Force
  Write-Log ("Đã tạo {0} ({1:N1} MB)" -f (Split-Path $zip -Leaf), ((Get-Item $zip).Length / 1MB))
  Remove-Old "may-*.zip" $KeepLocal
} catch {
  $failed = $true
  Write-Log "LỖI phần máy: $_"
}

# ---------- 2) Bản sao lưu VPS ----------
if (-not $SkipVps) {
  try {
    $sshOpts = @("-i", $SshKey, "-o", "BatchMode=yes", "-o", "ConnectTimeout=20")
    $latest = (& ssh.exe @sshOpts $VpsHost "ls -1t /opt/backup/salebot-*.tar.zst 2>/dev/null | head -1").Trim()
    if (-not $latest) { throw "VPS chưa có bản sao lưu nào trong /opt/backup" }
    $name = Split-Path $latest -Leaf
    $target = Join-Path $Dest $name
    if (Test-Path $target) {
      Write-Log "Bản VPS $name đã có, bỏ qua"
    } else {
      & scp.exe @sshOpts "${VpsHost}:$latest" "$target.part"
      if ($LASTEXITCODE -ne 0) { throw "scp lỗi $LASTEXITCODE" }
      Move-Item "$target.part" $target -Force
      Write-Log ("Đã tải {0} ({1:N0} MB)" -f $name, ((Get-Item $target).Length / 1MB))
    }
    # Cảnh báo nếu bản VPS mới nhất đã cũ hơn 2 ngày (cron trên VPS có thể đã ngừng)
    if ($name -match "salebot-(\d{8})-") {
      $age = (Get-Date) - [datetime]::ParseExact($Matches[1], "yyyyMMdd", $null)
      if ($age.TotalDays -gt 2) { Write-Log "CẢNH BÁO: bản VPS mới nhất đã $([int]$age.TotalDays) ngày, kiểm tra cron trên VPS" }
    }
    Remove-Old "salebot-*.tar.zst" $KeepVps
  } catch {
    $failed = $true
    Write-Log "LỖI phần VPS: $_"
  }
}

if ($failed) { exit 1 } else { Write-Log "Hoàn tất -> $Dest" }
