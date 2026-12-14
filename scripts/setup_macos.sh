#!/usr/bin/env bash
# ClassCast Pro v7.5 — macOS 一键环境准备脚本（支持 Apple Silicon M1-M4 & Intel Mac）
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

echo "[1/3] 安装核心音视频依赖 (ffmpeg / mpv / portaudio / blackhole-2ch)..."
brew install ffmpeg mpv portaudio || true
brew install --cask blackhole-2ch || brew install blackhole-2ch || true

echo "[2/3] 安装 Python 运行依赖 (requirements-macos.txt)..."
python3 -m pip install --upgrade pip
python3 -m pip install -r "${ROOT_DIR}/requirements-macos.txt"

echo "[3/3] 校验环境..."
python3 - <<'PY'
import sys
sys.path.insert(0, "app")
import PySide6, numpy, PIL, mss, sounddevice
from common.platform_utils import IS_MAC, find_ffmpeg_bin, find_mpv_bin
print("Python:", sys.version.split()[0], "| IS_MAC:", IS_MAC)
print("ffmpeg:", find_ffmpeg_bin())
print("mpv   :", find_mpv_bin())
PY

echo ""
echo "全部就绪！常用命令："
echo "  启动教师端: python3 app/teacher/teacher_app.py"
echo "  启动学生端: python3 app/student/student_app.py"
echo "  打包 .dmg : python3 app/build_macos.py"
