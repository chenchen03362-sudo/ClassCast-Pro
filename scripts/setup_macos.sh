#!/usr/bin/env bash
# ClassCast Pro v7.5.1 — macOS 一键环境准备脚本（支持 Apple Silicon M1-M4 & Intel Mac）
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

echo "============================================================"
echo "  ClassCast Pro macOS 环境依赖安装 (Apple Silicon / Intel)"
echo "============================================================"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "错误：本脚本仅适用于 macOS。"
  exit 1
fi

if ! command -v brew >/dev/null 2>&1; then
  echo "[1/3] 未检测到 Homebrew，请先安装 Homebrew：https://brew.sh"
  exit 1
fi

echo "[1/3] 安装核心音视频依赖 (ffmpeg / mpv / portaudio)..."
brew install ffmpeg mpv portaudio

echo "[1/3] 尝试安装可选虚拟内录声卡 (blackhole-2ch)..."
brew install --cask blackhole-2ch || brew install blackhole-2ch || echo "[提示] blackhole-2ch 未自动安装（不影响画面投屏，如需采集 Mac 系统声音请手动安装）"

echo "[2/3] 安装 Python 运行依赖 (requirements-macos.txt)..."
python3 -m pip install --upgrade pip
python3 -m pip install -r "${ROOT_DIR}/requirements-macos.txt"

echo "[3/3] 严格校验环境..."
python3 - <<'PY'
import sys
sys.path.insert(0, "app")
import PySide6, numpy, PIL, mss, sounddevice
from common.platform_utils import IS_MAC, find_ffmpeg_bin, find_mpv_bin

ff = find_ffmpeg_bin()
mpv = find_mpv_bin()
print("Python:", sys.version.split()[0], "| IS_MAC:", IS_MAC)
print("ffmpeg:", ff)
print("mpv   :", mpv)
if ff is None or not ff.exists():
    sys.exit("错误：未找到可用的 ffmpeg，请检查 brew install ffmpeg 输出！")
if mpv is None or not mpv.exists():
    sys.exit("错误：未找到可用的 mpv（学生端收看投屏必需），请检查 brew install mpv 输出！")
PY

echo ""
echo "全部核心依赖校验通过！常用命令："
echo "  启动教师端: python3 app/teacher/teacher_app.py"
echo "  启动学生端: python3 app/student/student_app.py"
echo "  打包 .dmg : python3 app/build_macos.py"
