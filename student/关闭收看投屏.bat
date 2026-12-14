@echo off
chcp 65001 >nul
taskkill /f /im mpv.exe >nul 2>&1
exit /b 0
