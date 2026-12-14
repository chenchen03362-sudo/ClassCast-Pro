@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

set "BASE=%~dp0"
set "MPV_EXE=%BASE%mpv\mpv.exe"
set "URL_FILE=%BASE%stream_url.txt"

if not exist "%MPV_EXE%" (
    echo [错误] 找不到 %MPV_EXE%
    pause
    exit /b 1
)

set "BASE_URL=udp://239.255.10.10:12340"
if exist "%URL_FILE%" (
    set /p BASE_URL=<"%URL_FILE%"
)

:: 自动获取学生机 192.168.x.x 有线网卡 IP，确保组播 IGMP 绑定正确网卡
set "MYIP="
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /i "IPv4" ^| findstr "192.168."') do set "MYIP=%%a"
set "MYIP=%MYIP: =%"

if defined MYIP (
    set "STREAM_URL=%BASE_URL%?localaddr=%MYIP%&fifo_size=500000&overrun_nonfatal=1"
) else (
    set "STREAM_URL=%BASE_URL%?fifo_size=500000&overrun_nonfatal=1"
)

:: 避免重复开启多个播放窗口
taskkill /f /im mpv.exe >nul 2>&1

:: 启动 60FPS 低延迟硬件解码收流（默认全屏+置顶，按 ESC 或双击可切换窗口）
start "" "%MPV_EXE%" --config-dir="%BASE%." --fs --ontop "%STREAM_URL%"
exit /b 0
