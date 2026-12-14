# ClassCast Pro

一款面向机房与多媒体教室的 **Windows 60FPS 高清超低延迟电子教室与屏幕广播系统**（基于 Python / PySide6 / FFmpeg NVENC / mpv / WASAPI），用于替代老旧电子教室软件，同时支持有线千兆台式机与校园 Wi-Fi 笔记本混合教室环境。

## 核心特性

- **几乎无延迟 60FPS 高清投屏（音画解耦 + GPU 零拷贝）**
  - DXGI `ddagrab` 多显示器硬件直采 + NVIDIA NVENC 超低延迟编码（`tune=ull`、`zerolatency=1`、`bf=0`）。
  - **音画解耦架构**：纯视频 MPEG-TS 流（`/live.ts`，支持 PAT/PMT + IDR 关键帧秒开与 2.4MB 突发防丢帧队列）配合独立 10ms 48kHz 立体声无损 PCM 音频通道（`/live_audio.pcm`），学生端 `mpv` 以真正无缓冲 `--untimed=yes` 播放，端到端延迟低至 ~30–50ms。
  - **有线 + Wi-Fi 硬件双流并发**：同一 GPU 同时输出 1080p60 有线主路与 720p30 1.8Mbps + 24kHz 单声道无线副路（`/live_wifi.ts`），学生端自动识别 802.11 无线网卡并支持笔记本双显卡安全回退；全程自动绕过 Clash Verge 等系统代理。
  - 支持 **强制全屏防切屏**（低级键盘钩子拦截 Win / Alt+Tab / Alt+F4，保留 `Ctrl+Alt+Shift+U` 教师紧急解锁）与 **自由小窗模式**（投屏中可实时切换）。

- **低延迟远程控制 & 学生演示转播**
  - 原生 Qt 零缓冲画布 + 直连 MJPEG 帧流与 `<1ms` 键鼠透传，支持完整组合键。
  - **Wi-Fi 防火墙/AP 隔离自动穿透**：直连超时自动切换单连接流式反向穿透通道（视频、键鼠、音频全出站穿透）。
  - **学生声音监听**：学生端共享多路 48kHz 重采样 `StudentPcmHub` + 教师端非阻塞 WASAPI 回调播放，支持插拔耳机自动切换。
  - **全班学生演示**：教师机 GPU 硬编转播被控学生画面与声音至全班（同时覆盖有线与 Wi-Fi 学生，被演示学生机零视频编码负担）。

- **硬件录屏（独立于投屏，随时启停）**
  - 支持电脑声音 + 麦克风双轨混音、设备选择、多种清晰度/帧率与自定义命名模板。
  - **700 MB 自动分段**：达到上限自动无损封包并无缝开启下一段，不中断投屏。
  - **防断电 + 时长自动补全**：录制中采用分段 MP4 防断电，结束/分段后自动无损 `-c copy -movflags +faststart` 封装，Windows 资源管理器直接显示准确时长与码率。

- **完整课堂管理与极简 Apple 风格界面**
  - 32 教室频道防串台、学生举手提问（`Ctrl+Alt+H`）、学生重命名、自定义单/多选课堂投票、发消息、一键打开网页/目录/命令。
  - 支持多 GB 大文件与嵌套文件夹流式分发（双端实时进度条）及作业收集。
  - 离线/关机卡片持久化显示 + Wake-on-LAN 远程开机、立即/10 秒倒计时关机与重启。
  - 一键纯 HTTP 推送更新学生端；原生 C# 安装/卸载程序内置安装目录强制隔离与白名单安全卸载机制。

## 目录结构

```text
app/
├── common/
│   ├── protocol.py         # 频道/组播协议、配置读写、WOL 唤醒
│   └── win_integration.py  # Windows 计划任务开机自启、权限与图标工具
├── teacher/
│   ├── teacher_app.py      # 教师端主界面与课堂调度
│   ├── media_engine.py     # FFmpeg NVENC 双流投屏、学生演示转播、700MB 分段录屏
│   ├── http_server.py      # 高并发 HTTP-TS / PCM / 反向穿透 / 文件分发服务
│   ├── remote_viewer.py    # 零延迟远程控制窗口与 WASAPI 音频监听
│   ├── dialogs.py          # 统一设置中心、投票、电源控制、WOL、文件传输弹窗
│   └── apple_theme.py      # macOS Sequoia 风格界面样式
├── student/
│   └── student_app.py      # 学生端托盘、mpv 投屏接收、WASAPI PCM 播放、远程受控端
├── installer/
│   └── ClassCastSetup.cs   # 原生 .NET 安装向导与白名单安全卸载器
├── make_assets.py          # 图标与 PE 版本信息生成
└── build_apps.py           # PyInstaller + csc.exe 一键打包脚本
```

## 快速开始（源码运行与打包）

### 1. 环境准备
- Windows 10 / 11 (x64)，Python 3.11+（教师端推荐 NVIDIA 显卡以启用 NVENC 硬编）
- 安装 Python 依赖：
  ```bash
  pip install -r requirements.txt
  ```
- 准备第三方多媒体运行时（仓库不包含大体积二进制文件）：
  - 将 `ffmpeg.exe`（支持 `ddagrab` 与 `h264_nvenc`）放入 `bin/ffmpeg.exe`
  - 将 Windows 版 `mpv`（含 `mpv.exe`）放入 `student/mpv/`

### 2. 直接运行
```bash
# 启动教师端
python app/teacher/teacher_app.py

# 启动学生端
python app/student/student_app.py
```

### 3. 打包单文件安装程序
```bash
python app/build_apps.py
```
编译完成后将在 `Release_安装包/` 目录生成独立的教师端与学生端单文件安装程序。

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
