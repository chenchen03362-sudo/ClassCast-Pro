# ClassCast Pro

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20%7C%20macOS%2012%2B-0078D6.svg)](#系统要求与端口说明)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](#开发者从源码运行与打包)
[![Version](https://img.shields.io/badge/Version-v7.46-34C759.svg)](https://github.com/chenchen03362-sudo/ClassCast-Pro/releases)

**ClassCast Pro** 是一款面向机房、AI 设计教室与多媒体教室的 **跨平台（Windows + macOS）60FPS 高清超低延迟电子教室与屏幕广播系统**（基于 Python / PySide6 / FFmpeg NVENC & Apple VideoToolbox / mpv / WASAPI & CoreAudio），支持 **Windows 台式机 + macOS (Apple Silicon M1–M4 / Intel) + 校园 Wi-Fi 笔记本** 混合教室无缝互联。

> 📖 完整图文操作手册请查看：**[ClassCast Pro 使用说明书（教师端 + 学生端 + 运维排错）](docs/使用说明书.md)**  
> 🎬 安装与使用视频教程：**[ClassCast_Pro_安装使用视频教程.mp4](https://github.com/chenchen03362-sudo/ClassCast-Pro/raw/main/docs/ClassCast_Pro_%E5%AE%89%E8%A3%85%E4%BD%BF%E7%94%A8%E8%A7%86%E9%A2%91%E6%95%99%E7%A8%8B.mp4)**（亦可在 [GitHub Releases](https://github.com/chenchen03362-sudo/ClassCast-Pro/releases) 页面直接下载）

---

## 目录

- [核心特性](#核心特性)
- [系统架构](#系统架构)
- [系统要求与端口说明](#系统要求与端口说明)
- [快速部署（教室使用）](#快速部署教室使用)
- [开发者：从源码运行与打包](#开发者从源码运行与打包)
- [常见问题 FAQ](#常见问题-faq)
- [开源协议](#开源协议)

---

## 核心特性

### 1. 几乎无延迟 60FPS 高清投屏（音画解耦 + 硬件编码）
- **双平台硬件零拷贝直采**：
  - **Windows**：DXGI 多显示器硬件直采（`ddagrab`）+ NVIDIA NVENC 超低延迟编码（`preset=p1`、`tune=ull`、`zerolatency=1`、`bf=0`）。
  - **macOS (Apple Silicon / Intel)**：AVFoundation 原生采屏 + Apple **VideoToolbox**（`h264_videotoolbox` / `hevc_videotoolbox`）硬件编解码与 `mpv` VideoToolbox 硬解，与 Windows 教室完全协议互通。
- **音画解耦直通架构**：
  - 视频通道（`/live.ts`）：纯视频 MPEG-TS，内置 PAT/PMT + IDR 关键帧秒开缓存与 `2.4 MB` 突发防丢帧队列，学生端 `mpv` 以真正无缓冲 `--untimed=yes` 硬解上屏，稳态端到端延迟 **~30–50 ms**。
  - 声音通道（`/live_audio.pcm`）：教师端多通道 WASAPI 全覆盖回采（自动同时捕获蓝牙音箱、HDMI、板载声卡与虚拟音频，支持热插拔自动刷新与 `paFloat32` 回退）+ 独立「电脑声音 / 麦克风」实时热开关，投屏中随时一键开关声音且零中断画面。
- **有线 + Wi-Fi 硬件双流并发**：同一块 GPU 并发输出 **有线 1080p60（8–24M）** 与 **Wi-Fi 720p30（1.8M + 24kHz 单声道 48KB/s）**，学生端自动识别 `802.11` 无线网卡并支持笔记本双显卡自动安全回退；全程强制绕过 Clash Verge 等系统代理。
- **强制全屏防切屏 & 自由小窗**：支持低级键盘钩子拦截 `Win` / `Alt+Tab` / `Alt+F4`（保留 `Ctrl+Alt+Shift+U` 教师紧急解锁），投屏中可随时一键切换全屏/小窗。

### 2. 零延迟远程控制 & 全班学生演示
- 原生 Qt 零缓冲画布 + 直连 MJPEG 帧流与 `<1ms` 64 位 `SendInput` 键鼠透传，支持修饰键原子状态同步、低级钩子自愈与 Qt 双路兜底，完整兼容 **剪映专业版 (JianyingPro)** 等 Qt6/视频剪辑软件单键及组合快捷键（`Ctrl+B`/`Ctrl+Z`/`B`/`V`/`Space`/`Delete`/`Esc`）。
- **Wi-Fi 防火墙/AP 隔离自动穿透**：直连学生 `:12346` 超时时自动切换单连接流式反向穿透（视频、键鼠、音频全出站穿透）。
- **学生声音实时监听**：学生端多路并发 WASAPI 音频回采混音 `StudentPcmHub`（同时覆盖耳机/HDMI/默认扬声器，插拔自动重采）+ 教师端原生 `winmm WAVE_MAPPER` 零冲突播放（自动跟随蓝牙音箱/耳机热切换与 44.1kHz/48kHz 硬件重采样）。
- **课堂限时签到 & 智麻浏览器插件自动联动提交**：教师端支持一键发起默认 1 分钟（可自定义 10–600 秒）课堂签到，全班学生机弹出置顶签到窗口；配套升级的浏览器插件 [`browser_extension/zhima-attendance`](browser_extension/zhima-attendance) 自动回传智麻考勤名单、实时勾选「已到」、严格保留系统锁定「请假」，并在倒计时结束后将未签到学生默认标为「迟到」（可改选「旷课」「早退」「留空」）后自动点击网页「确认提交」。
- **控屏双向剪贴板共享（文字 / 截图图片 / 文件与文件夹，严格按控屏时段生效）**：仅在教师开启「共同操作」或「全权控制」期间自动启用师生双向剪贴板同步——支持纯文本、任意 Windows 截图与复制图片（自动兼容 `image/png`/`CF_DIB`/`PIL` 兜底，最高 15 MB）以及真实文件与文件夹跨机复制粘贴（流式分块传输，最高 1 GB / 500 项，直连与 Wi-Fi 穿透双通道全兼容）；切换至「观看模式」或关闭控屏窗口后，学生端即刻收回租约并硬拒绝（HTTP 403）一切剪贴板与文件接口，非控屏时段绝不生效。
- **投屏学生画面给全班看**：教师机 GPU 硬编转播被控学生画面与声音至全班（同时覆盖有线与 Wi-Fi 学生，被演示学生机 0% 视频编码负担）。

### 3. 独立硬件录屏（暂停/继续 + 随时启停 + 700MB 自动分段 + 时长补全）
- 录屏与投屏完全解耦，投屏期间可随时开始/停止/重新录屏，支持关闭投屏时保持继续录屏。
- **录屏暂停与继续**：支持随时暂停/继续录屏，暂停期间不计入有效时长，停止时后台自动无损 `-c copy` 合并为单个完整 MP4；默认自动丢弃 ≤15 秒误触录屏（可自定义）。
- 支持 **电脑声音 + 麦克风双轨混音**、音频设备选择、多种清晰度/帧率、固定录屏显示器与自定义命名模板。
- **700 MB 自动分段**（默认 700 MB，可自定义）：接近上限自动无损封包并无缝开启下一段。
- **防断电 + Windows 资源管理器时长显示**：录制中采用分段 MP4 防断电，结束或自动分段后后台 `<0.5s` 自动无损 `-c copy -movflags +faststart` 封装，资源管理器直接显示准确时长与总比特率。

### 4. 完整课堂管理（Apple macOS 极简风格）
- **学生画布双布局模式 & 拖拽直接互换位置**：默认单选、按住 `Ctrl` 多选、`Ctrl+A` 全选、点击空白处取消选择；支持 **「网格排列」与「自定义布局（不遵循网格，自由拖拽至画布任意位置摆放真实教室座次）」** 一键切换，两种模式下将卡片拖至他人卡片上均**直接互换位置（不顺移插入）**，布局与排序重启后永久保持。
- **师生双向 24 小时消息会话**：学生可随时向老师发消息，教师桌面右下角弹出非抢焦点悬浮提示（支持在悬浮卡片直接快捷回复，或单击打开 24 小时完整气泡对话弹窗连续回复），双端消息自动记忆 24 小时。
- **学生端 Apple 极简悬浮快捷栏**：雪白磨砂全胶囊设计 + 2x 矢量线稿图标，支持**全屏自由拖拽**、**临近屏幕顶/左/右边缘自动吸附收起并鼠标悬停丝滑弹出**，学生可在**学生端设置 / 托盘菜单随时开启或关闭**（强制全屏投屏与黑屏时自动隐身，零干扰）。
- **课堂投票预设管理**：内置 4 套常用课堂投票默认预设，支持自由修改、另存新预设、指定默认打开项与重启持久化。
- **临时作业分组（随机分组 + 翻牌抽组 + 学生自由组队 + 队友聊天互动）**：教师端分组控制台与学生端抽签弹窗统一采用 `21st.dev dudadecesaro/flip-card` 3D 立体翻牌组件（每张卡片均可单独翻转或级联翻开/盖回）；支持 **老师一键自动分组**、**学生翻牌抽组** 与 **学生自由组队**（由老师设置固定人数、自定义人数范围或不限人数，学生可互相发送/同意组队申请）；全班分组情况师生实时可见，学生可通过顶部悬浮快捷栏随时与同组队友聊天互动；分组状态重启后自动保持，老师可随时一键解除。
- **双端独立设备备注与权限隔离**：学生可在设置、悬浮栏菜单或小组窗口随时为自己的设备设置备注（如真实姓名/座号），教师端也可为学生机设置老师专属备注；**教师端同时展示老师备注与学生自设备注**，而**学生端（自由组队、分组列表、队友聊天等）仅显示学生自己的备注与同学们各自设置的备注**，严格不暴露老师备注。
- **大文件与整个文件夹流式分发（支持拖拽上传）**（支持多 GB 文件、直接拖入文件/文件夹、双端实时进度与速率显示）及 **收作业**。
- **离线/关机卡片持久化 + Wake-on-LAN 远程开机**、**立即/10 秒倒计时关机与重启**。
- **一键跨版本远程更新学生端**（分批限流直推 + 自动绕过系统代理 + 跨版本通用兼容通道 + 40 秒未升级自动补发）；原生 C# 安装程序强制目录隔离 + 白名单安全卸载（绝不误删用户文件）。

### 5. AI 课堂知识笔记 MCP 接口（极简低 Token · 支持 HTTP 与离线 Stdio）
- **永久课堂每日归档**：教师端自动按天永久归档发送的消息、班级聊天、师生问答、推送网址/文件夹、分发文件清单、课堂投票、作业与录屏（并兼容回溯历史日志与录屏目录）。
- **4 个极简低 Token 工具**（总 Schema 仅 ~500 Tokens，2 步生成完整知识笔记）：
  1. `get_day_brief`：一次拉取某天精炼 Markdown 汇总（消息 + 问答 + 网址 + 投票 + 文件正文摘录 + 已缓存录屏文稿）。
  2. `read_recording`：免费本地 `faster-whisper` 语音转写 + 60 秒段落压缩 + 永久磁盘缓存（较直传视频节省 **95%+ Token**，支持按需提取场景变化关键帧路径）。
  3. `read_sent_file`：原生解析 `.txt/.md/.pdf/.docx/.pptx/.xlsx/代码/.zip` 及文件夹清单。
  4. `save_knowledge_note`：将整理好的 Markdown 笔记一键保存到 `课堂笔记/YYYY-MM-DD_标题.md`。
- **双通道零配置接入**：教师端运行中直接提供 Streamable HTTP 接口 `http://127.0.0.1:12345/mcp`；同时提供独立离线 Stdio 服务 `python app/mcp_server.py`（教师端未打开也可供 Antigravity / Claude Desktop / Cursor / Dify / n8n 等 Agent 调用）。

---

## 系统架构

```mermaid
flowchart LR
    subgraph Teacher["教师端 (Teacher PC · RTX NVENC)"]
        DDA["DXGI ddagrab / 学生画面"] --> NVENC["FFmpeg NVENC 双流硬编"]
        WASAPI["WASAPI 扬声器+麦克风"] --> PCM["10ms PCM 采集"]
        NVENC -->|"/live.ts (1080p60)"| HTTP["TeacherHttpServer :12345"]
        NVENC -->|"/live_wifi.ts (720p30)"| HTTP
        PCM -->|"/live_audio.pcm & _wifi"| HTTP
        HTTP <-->|"心跳/指令/文件/反向穿透"| CTRL["组播 :12341 + TCP 命令队列"]
    end

    subgraph Wired["有线学生机 (1Gbps)"]
        HTTP -->|"/live.ts + /live_audio.pcm"| WMPV["mpv (--untimed=yes) + WASAPI"]
    end

    subgraph Wifi["Wi-Fi 笔记本学生机"]
        HTTP -->|"/live_wifi.ts + /live_audio_wifi.pcm"| LMPV["mpv (hwdec=auto-safe) + 24kHz PCM"]
    end
```

---

## 系统要求与端口说明

| 角色 | 推荐配置 |
| --- | --- |
| **Windows 教师端** | Windows 10 / 11 (x64)，千兆有线网卡；支持 NVIDIA NVENC / Intel 核显 QSV / AMD AMF / CPU `libx264` 自动检测回退（RTX 独显最佳，普通集显办公机亦可直接运行） |
| **Windows 学生端** | Windows 10 / 11 (x64)，有线或 Wi-Fi 均可，核显/独显均可 |
| **macOS 教师端 / 学生端** | macOS 12+（Apple Silicon M1/M2/M3/M4 或 Intel Mac），原生 VideoToolbox 硬件编解码，支持与 Windows 混合教室完全互通 |

### 局域网端口（安装程序自动放行公用/专用防火墙）
| 端口 | 协议 | 用途 |
| --- | --- | --- |
| `12345` | TCP (教师端) | 投屏视频流、PCM 音频流、心跳、文件/文件夹分发、作业上传、Wi-Fi 反向穿透、学生端更新 |
| `12346` | TCP (学生端) | 远程控制画面（`/stream.mjpeg`）、键鼠输入（`/input`）、学生声音（`/audio.pcm`）、高清截屏（`/screen.jpg`） |
| `12341` | UDP (组播) | 教室广播指令（按频道 1–32 自动映射 `239.255.10.x`，Wi-Fi 环境下自动走 TCP 心跳队列兜底） |

---

## 快速部署（教室使用）

### Windows 教室
1. **教师机**：运行打包好的 `ClassCastPro_教师端安装程序_v7.15.exe`（默认安装至 `C:\Program Files\ClassCastPro\Teacher` 并自动配置防火墙与开机自启）。
2. **学生机**：运行 `ClassCastPro_学生端安装程序_v7.15.exe`（支持 `--silent` 静默部署）；已安装旧版学生机的教室，只需在教师端右上角点击 **「更新学生端」** 即可全班自动升级。

### macOS 教室（Apple Silicon & Intel）
1. **方式 A：安装 `.dmg` 安装包**（支持从 GitHub Actions / Releases 获取或本机执行 `python3 app/build_macos.py` 生成）
   - 将 `ClassCast Pro 教师端.app` 或 `ClassCast Pro 学生端.app` 拖入 `Applications`（应用程序）；
   - 双击 DMG 内的 **`安装运行依赖(首次使用双击).command`** 自动安装 `ffmpeg`、`mpv`、`blackhole-2ch`。
2. **方式 B：终端一键脚本运行（开发者 / 尝鲜）**
   ```bash
   git clone https://github.com/chenchen03362-sudo/ClassCast-Pro.git
   cd ClassCast-Pro
   bash scripts/setup_macos.sh

   # 启动教师端或学生端
   python3 app/teacher/teacher_app.py
   python3 app/student/student_app.py
   ```
3. **macOS 首次权限授权**：在「系统设置 → 隐私与安全性」勾选 **屏幕录制**（必需）、**辅助功能**（学生端被远程控制时必需）及 **麦克风**（声音采集时必需）。详细图文指引请见 [docs/使用说明书.md](docs/使用说明书.md#三macos-版本部署与权限配置)。

---

## 开发者：从源码运行与打包

### Windows 开发与打包
```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 放置多媒体运行时（仓库不含大体积二进制）
#    - Windows 版 ffmpeg.exe（支持 ddagrab + h264_nvenc） -> bin/ffmpeg.exe
#    - Windows 版 mpv（含 mpv.exe） -> student/mpv/

# 3. 直接运行源码
python app/teacher/teacher_app.py
python app/student/student_app.py

# 4. 编译单文件安装程序（输出至 Release_安装包/）
python app/build_apps.py
```

### macOS 开发与 `.app` / `.dmg` 打包
```bash
# 1. 一键安装 Homebrew (ffmpeg / mpv / portaudio / blackhole-2ch) 与 Python 依赖
bash scripts/setup_macos.sh

# 2. 直接运行源码
python3 app/teacher/teacher_app.py
python3 app/student/student_app.py

# 3. 一键构建原生 .app 与 .dmg 安装包（自动生成 .icns、写入隐私 Info.plist 并 Ad-hoc 签名）
python3 app/build_macos.py
# 输出位于 Release_macOS/ClassCastPro_Teacher_v7.5_macOS_<arch>.dmg 与 Student .dmg
```

---

## 常见问题 FAQ

- **学生机开了 Clash Verge / 代理软件导致连不上或卡顿？**  
  `v6.7+` 已在 Python 网络层与 `mpv` / `ffmpeg` 进程环境全面禁用系统代理（`ProxyHandler({})`、`NO_PROXY=*`、`--http-proxy=`），无需关闭代理即可正常使用。
- **可以和腾讯会议同时使用吗？**  
  可以。全程采用 DXGI 并发抓屏与 WASAPI 共享音频模式，与腾讯会议同时屏幕共享和共享电脑声音互不冲突。
- **360 安全卫士提示拦截怎么办？**  
  本软件未加壳（`--noupx`）且采用标准 Windows 计划任务自启；如遇安全软件拦截，将安装目录 `C:\Program Files\ClassCastPro` 加入信任区即可。
- **卸载会误删桌面或 D 盘其他文件吗？**  
  不会。安装程序强制将文件隔离在独立 `\ClassCastPro\Teacher` 或 `\Student` 子目录，并在安装时写入 `install_manifest.txt` 白名单，卸载时仅精准删除白名单内自身文件。

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源，欢迎自由使用、修改与提交 PR。
