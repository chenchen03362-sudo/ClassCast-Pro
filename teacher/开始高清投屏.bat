@echo off
chcp 65001 >nul
title 教师端 - 高清60帧组播投屏
cd /d "%~dp0"
python "%~dp0teacher_cast.py"
if errorlevel 1 (
    echo.
    echo [错误] 推流异常退出，请查看上方提示。
    pause
)
