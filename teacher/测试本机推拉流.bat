@echo off
chcp 65001 >nul
title 本机闭环测试 - NVENC 60FPS 组播推流 + mpv 收流
set "ROOT=%~dp0.."

echo [1/2] 正在后台启动教师端 NVENC 60FPS 组播推流...
start "FFmpeg-Test-Cast" cmd /c "python "%~dp0teacher_cast.py""

timeout /t 2 /nobreak >nul

echo [2/2] 正在打开本机 mpv 窗口验证组播收流（按 Q 或关闭窗口结束测试）...
if not exist "%ROOT%\student\mpv\mpv.exe" (
    echo [错误] 未找到 %ROOT%\student\mpv\mpv.exe
    pause
    exit /b 1
)

"%ROOT%\student\mpv\mpv.exe" --config-dir="%ROOT%\student" --geometry=1280x720 --no-fs "udp://@239.255.10.10:12340?fifo_size=500000&overrun_nonfatal=1&buffer_size=4194304"

echo 正在停止测试推流...
taskkill /f /im ffmpeg.exe >nul 2>&1
echo 测试完成！
pause
