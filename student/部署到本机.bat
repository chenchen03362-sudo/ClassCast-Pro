@echo off
chcp 65001 >nul
echo 正在将高清投屏学生端部署到 C:\Users\Public\HDCast ...
set "SRC=%~dp0"
set "DST=C:\Users\Public\HDCast"

if not exist "%DST%" mkdir "%DST%" >nul 2>&1
robocopy "%SRC%." "%DST%" /E /NFL /NDL /NJH /NJS /NC /NS >nul 2>&1

:: 放行学生端 Windows 防火墙 UDP 12340 入站端口
netsh advfirewall firewall delete rule name="HDCast-Multicast-UDP" >nul 2>&1
netsh advfirewall firewall add rule name="HDCast-Multicast-UDP" dir=in action=allow protocol=UDP localport=12340 >nul 2>&1

echo 部署完成！目录：%DST%
exit /b 0
