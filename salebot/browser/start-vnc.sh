#!/bin/sh
# Bắt buộc có mật khẩu VNC (VNC_PASSWORD trong .env)
if [ -z "$VNC_PASSWORD" ]; then echo "Thiếu VNC_PASSWORD"; sleep 60; exit 1; fi
sleep 3
exec x11vnc -display :99 -forever -shared -localhost -rfbport 5900 -passwd "$VNC_PASSWORD" -quiet
