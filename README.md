# ClassCast Pro

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011%20x64-0078D6.svg)](#系统要求)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](#开发者从源码运行与打包)
[![Version](https://img.shields.io/badge/Version-v7.4-34C759.svg)](https://github.com/chenchen03362-sudo/ClassCast-Pro)

**ClassCast Pro** 是一款面向机房、AI 设计教室与多媒体教室的 **Windows 60FPS 高清超低延迟电子教室与屏幕广播系统**（基于 Python / PySide6 / FFmpeg NVENC / mpv / WASAPI），用于全面替代老旧电子教室软件，同时支持 **有线千兆台式机 + 校园 Wi-Fi 笔记本** 混合教室环境。

> 📖 完整图文操作手册请查看：**[ClassCast Pro 使用说明书（教师端 + 学生端 + 运维排错）](docs/使用说明书.md)**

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

### 1. 几乎无延迟 60FPS 高清投屏（音画解耦 + GPU 零拷贝）
- **DXGI 多显示器硬件直采**：自动匹配任意主屏/副屏的 DXGI 输出索引，配合 NVIDIA NVENC 超低延迟编码（`preset=p1`、`tune=ull`、`zerolatency=1`、`bf=0`），零 CPU 抓屏开销。
- **音画解耦直通架构**：
  - 视频通道（`/live.ts`）：纯视频 MPEG-TS，内置 PAT/PMT + IDR 关键帧秒开缓存与 `2.4 MB` 突发防丢帧队列，学生端 `mpv` 以真正无缓冲 `--untimed=yes` 硬解上屏，稳态端到端延迟 **~30–50 ms**。
  - 声音通道（`/live_audio.pcm`）：教师端 WASAPI 10ms 无损 48kHz 立体声 PCM 直传学生端非阻塞 WASAPI 回调播放，绕过 AAC 编解码延迟，无爆音、无卡顿。
- **有线 + Wi-Fi 硬件双流并发**：同一块 GPU 并发输出 **有线 1080p60（8–24M）** 与 **Wi-Fi 720p30（1.8M + 24kHz 单声道 48KB/s）**，学生端自动识别 `802.11` 无线网卡并支持笔记本双显卡自动安全回退；全程强制绕过 Clash Verge 等系统代理。
- **强制全屏防切屏 & 自由小窗**：支持低级键盘钩子拦截 `Win` / `Alt+Tab` / `Alt+F4`（保留 `Ctrl+Alt+Shift+U` 教师紧急解锁），投屏中可随时一键切换全屏/小窗。

### 2. 零延迟远程控制 & 全班学生演示
- 原生 Qt 零缓冲画布 + 直连 MJPEG 帧流与 `<1ms` 键鼠透传，完整支持组合键。
- **Wi-Fi 防火墙/AP 隔离自动穿透**：直连学生 `:12346` 超时时自动切换单连接流式反向穿透（视频、键鼠、音频全出站穿透）。
- **学生声音实时监听**：学生端共享多路 48kHz 重采样 `StudentPcmHub`（支持插拔耳机自动切换当前活动声卡）+ 教师端原生 WASAPI 回调播放。
- **投屏学生画面给全班看**：教师机 GPU 硬编转播被控学生画面与声音至全班（同时覆盖有线与 Wi-Fi 学生，被演示学生机 0% 视频编码负担）。

### 3. 独立硬件录屏（随时启停 + 700MB 自动分段 + 时长补全）
- 录屏与投屏完全解耦，投屏期间可随时开始/停止/重新录屏而不中断学生画面。
- 支持 **电脑声音 + 麦克风双轨混音**、音频设备选择、多种清晰度/帧率与自定义命名模板。
- **700 MB 自动分段**（默认 700 MB，可自定义）：接近上限自动无损封包并无缝开启下一段。
- **防断电 + Windows 资源管理器时长显示**：录制中采用分段 MP4 防断电，结束或自动分段后后台 `<0.5s` 自动无损 `-c copy -movflags +faststart` 封装，资源管理器直接显示准确时长与总比特率。

### 4. 完整课堂管理（Apple macOS 极简风格）
- **32 频道防串台**、**学生举手提问（`Ctrl+Alt+H`）**、**学生机位重命名**、**自定义单/多选课堂投票**、**发消息**、**一键开网页/文件夹/命令**。
- **大文件与整个文件夹流式分发**（支持多 GB 文件、双端实时进度与速率显示）及 **收作业**。
- **离线/关机卡片持久化 + Wake-on-LAN 远程开机**、**立即/10 秒倒计时关机与重启**。
- **一键纯 HTTP 推送更新学生端**；原生 C# 安装程序强制目录隔离 + 白名单安全卸载（绝不误删用户文件）。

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
| **教师端** | Windows 10 / 11 (x64)，千兆有线网卡，NVIDIA 独显（支持 NVENC） |
| **学生端** | Windows 10 / 11 (x64)，有线或 Wi-Fi 均可，核显/独显均可 |

### 局域网端口（安装程序自动放行公用/专用防火墙）
| 端口 | 协议 | 用途 |
| --- | --- | --- |
| `12345` | TCP (教师端) | 投屏视频流、PCM 音频流、心跳、文件/文件夹分发、作业上传、Wi-Fi 反向穿透、学生端更新 |
| `12346` | TCP (学生端) | 远程控制画面（`/stream.mjpeg`）、键鼠输入（`/input`）、学生声音（`/audio.pcm`）、高清截屏（`/screen.jpg`） |
| `12341` | UDP (组播) | 教室广播指令（按频道 1–32 自动映射 `239.255.10.x`，Wi-Fi 环境下自动走 TCP 心跳队列兜底） |

---

## 快速部署（教室使用）

1. **教师机**：运行打包好的 `ClassCastPro_教师端安装程序_v7.4.exe`（默认安装至 `C:\Program Files\ClassCastPro\Teacher` 并自动配置防火墙与开机自启）。
2. **学生机**：运行 `ClassCastPro_学生端安装程序_v7.4.exe`（支持 `--silent` 静默部署）；已安装旧版学生机的教室，只需在教师端右上角点击 **「更新学生端」** 即可全班自动升级。
3. **日常使用**：详细操作请见 [docs/使用说明书.md](docs/使用说明书.md)。

---

## 开发者：从源码运行与打包

### 1. 安装依赖
```bash
pip install -r requirements.txt
```

### 2. 放置多媒体运行时（仓库不含大体积二进制）
- 下载支持 `ddagrab` 与 `h264_nvenc` 的 Windows 版 `ffmpeg.exe`，放入 `bin/ffmpeg.exe`
- 下载 Windows 版 `mpv`（含 `mpv.exe`），放入 `student/mpv/`

### 3. 直接运行源码
```bash
# 启动教师端
python app/teacher/teacher_app.py

# 启动学生端
python app/student/student_app.py
```

### 4. 编译单文件安装程序
```bash
python app/build_apps.py
```
脚本将自动调用 `make_assets.py`、`PyInstaller` 与 Windows 自带 `.NET Framework csc.exe`，在 `Release_安装包/` 目录生成独立的教师端与学生端单文件安装程序。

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
