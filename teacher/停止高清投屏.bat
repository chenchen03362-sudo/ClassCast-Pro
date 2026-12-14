@echo off
chcp 65001 >nul
taskkill /f /im ffmpeg.exe >nul 2>&1
echo 已停止教师端高清组播推流。
timeout /t 1 /nobreak >nul
