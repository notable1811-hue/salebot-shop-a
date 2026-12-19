#!/bin/sh
# Hồ sơ Chrome nằm trong /profile (volume) → đăng nhập Facebook/Pancake 1 lần là nhớ
sleep 2
rm -f /profile/SingletonLock /profile/SingletonCookie /profile/SingletonSocket
exec google-chrome --no-sandbox --disable-dev-shm-usage --user-data-dir=/profile \
    --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 \
    --no-first-run --no-default-browser-check --lang=vi-VN \
    --window-position=0,0 --window-size=1366,850 --disable-features=Translate \
    https://pancake.vn
