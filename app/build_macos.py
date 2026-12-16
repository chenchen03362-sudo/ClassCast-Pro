#!/usr/bin/env python3
"""Build native macOS .app bundles and .dmg installers for ClassCast Pro (Apple Silicon & Intel).

Usage (on macOS):
    python3 app/build_macos.py
    python3 app/build_macos.py --skip-dmg

Outputs in Release_macOS/:
    - ClassCastPro_Teacher_<ver>_macOS_<arch>.dmg
    - ClassCastPro_Student_<ver>_macOS_<arch>.dmg
"""
from __future__ import annotations

import argparse
import os
import platform
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
ASSETS_DIR = ROOT_DIR / "assets"
DIST_DIR = ROOT_DIR / "dist_macos"
BUILD_DIR = ROOT_DIR / "build_macos"
RELEASE_DIR = ROOT_DIR / "Release_macOS"

if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from common.protocol import APP_VERSION  # noqa: E402


def _version_num() -> str:
    raw = APP_VERSION.lstrip("vV").strip()
    parts = [p for p in raw.split(".") if p.isdigit()]
    while len(parts) < 3:
        parts.append("0")
    return ".".join(parts[:3])


def _ensure_png_assets() -> None:
    if not (ASSETS_DIR / "teacher.png").exists() or not (ASSETS_DIR / "student.png").exists():
        print("[1/5] Generating brand PNG/ICO assets via make_assets.py ...")
        subprocess.check_call([sys.executable, str(APP_DIR / "make_assets.py")])


def _png_to_icns(png_path: Path, icns_path: Path) -> Path:
    """Convert a high-res PNG to a native macOS .icns using iconutil (with Pillow fallback)."""
    iconset = icns_path.with_suffix(".iconset")
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir(parents=True, exist_ok=True)
    img = Image.open(png_path).convert("RGBA")
    specs = [
        (16, "icon_16x16.png"),
        (32, "icon_16x16@2x.png"),
        (32, "icon_32x32.png"),
        (64, "icon_32x32@2x.png"),
        (128, "icon_128x128.png"),
        (256, "icon_128x128@2x.png"),
        (256, "icon_256x256.png"),
        (512, "icon_256x256@2x.png"),
        (512, "icon_512x512.png"),
        (1024, "icon_512x512@2x.png"),
    ]
    for sz, fname in specs:
        resized = img.resize((sz, sz), Image.Resampling.LANCZOS)
        resized.save(iconset / fname, format="PNG")
    try:
        subprocess.check_call(["iconutil", "-c", "icns", str(iconset), "-o", str(icns_path)])
    finally:
        shutil.rmtree(iconset, ignore_errors=True)
    return icns_path


def _patch_info_plist(app_bundle: Path, bundle_id: str, display_name: str, is_student: bool) -> None:
    plist_path = app_bundle / "Contents" / "Info.plist"
    if not plist_path.exists():
        return
    with open(plist_path, "rb") as fp:
        info = plistlib.load(fp)
    ver_num = _version_num()
    info["CFBundleIdentifier"] = bundle_id
    info["CFBundleDisplayName"] = display_name
    info["CFBundleName"] = display_name
    info["CFBundleShortVersionString"] = ver_num
    info["CFBundleVersion"] = ver_num
    info["NSHighResolutionCapable"] = True
    info["LSMinimumSystemVersion"] = "12.0"
    info["NSScreenCaptureUsageDescription"] = (
        "ClassCast Pro 需要“屏幕录制”权限以进行 60FPS 高清课堂投屏、录屏及远程画面查看。"
    )
    info["NSMicrophoneUsageDescription"] = (
        "ClassCast Pro 需要“麦克风”权限以采集讲解语音或 BlackHole 虚拟声卡的电脑内录声音。"
    )
    info["NSAppleEventsUsageDescription"] = (
        "ClassCast Pro 需要系统自动化权限以支持强制全屏投屏置顶及课堂远程电源管理。"
    )
    info["NSLocalNetworkUsageDescription"] = (
        "ClassCast Pro 需要访问局域网以连接同一教室内的教师端与学生端并传输低延迟音视频流。"
    )
    if is_student:
        # Run student agent cleanly in the macOS menu bar without occupying a Dock slot
        info["LSUIElement"] = True
    with open(plist_path, "wb") as fp:
        plistlib.dump(info, fp)


def _bundle_optional_static_binaries(app_bundle: Path, is_student: bool) -> None:
    """If static macOS binaries are placed in app/bin/ffmpeg or app/student/mpv/mpv, bundle them inside Resources."""
    res_dir = app_bundle / "Contents" / "Resources"
    ff_src = APP_DIR / "bin" / "ffmpeg"
    if ff_src.exists() and ff_src.is_file():
        dst = res_dir / "bin" / "ffmpeg"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ff_src, dst)
        dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        print(f"    Bundled static ffmpeg -> {dst}")

    if is_student:
        mpv_src = APP_DIR / "student" / "mpv" / "mpv"
        if mpv_src.exists() and mpv_src.is_file():
            dst = res_dir / "mpv" / "mpv"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(mpv_src, dst)
            dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            print(f"    Bundled static mpv -> {dst}")


def _codesign_adhoc(app_bundle: Path) -> None:
    """Ad-hoc sign the .app bundle so Apple Silicon AMFI allows execution after Info.plist edits."""
    try:
        subprocess.check_call(["codesign", "--force", "--deep", "--sign", "-", str(app_bundle)])
        print(f"    Ad-hoc codesigned: {app_bundle.name}")
    except Exception as e:
        print(f"    [WARN] codesign skipped/failed ({e})")


def _build_one_app(
    name: str,
    entry: Path,
    icns: Path,
    bundle_id: str,
    is_student: bool,
    extra_hidden: list[str],
) -> Path:
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name", name,
        "--icon", str(icns),
        "--distpath", str(DIST_DIR),
        "--workpath", str(BUILD_DIR),
        "--specpath", str(BUILD_DIR),
        "--paths", str(APP_DIR),
        "--osx-bundle-identifier", bundle_id,
        "--add-data", f"{ASSETS_DIR}:assets",
        "--collect-submodules", "Quartz",
    ]
    base_hidden = [
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "numpy",
        "PIL",
        "PIL.Image",
        "PIL.ImageDraw",
        "PIL.ImageGrab",
        "mss",
        "sounddevice",
        "Quartz",
        "Quartz.CoreGraphics",
        "common.chat_store",
        "common.flip_card",
        "common.platform_utils",
        "common.protocol",
        "common.win_integration",
    ]
    for mod in base_hidden + extra_hidden:
        cmd += ["--hidden-import", mod]
    cmd.append(str(entry))

    print(f"    Building {name}.app ...")
    subprocess.check_call(cmd, cwd=str(APP_DIR))
    app_bundle = DIST_DIR / f"{name}.app"
    if not app_bundle.exists():
        raise FileNotFoundError(f"Expected .app bundle not created: {app_bundle}")

    _patch_info_plist(app_bundle, bundle_id, name, is_student=is_student)
    _bundle_optional_static_binaries(app_bundle, is_student=is_student)
    _codesign_adhoc(app_bundle)
    return app_bundle


def _write_dmg_helpers(stage_dir: Path, is_student: bool) -> None:
    setup_cmd = stage_dir / "安装运行依赖(首次使用双击).command"
    if is_student:
        core_pkgs = "ffmpeg mpv portaudio"
        role_txt = "学生端"
    else:
        core_pkgs = "ffmpeg portaudio"
        role_txt = "教师端"

    setup_cmd.write_text(
        "#!/bin/bash\n"
        "set -e\n"
        'echo "=============================================="\n'
        f'echo "  ClassCast Pro {APP_VERSION} ({role_txt}) macOS 依赖安装"\n'
        'echo "=============================================="\n'
        'if ! command -v brew >/dev/null 2>&1; then\n'
        '  echo "未检测到 Homebrew，正在引导安装..."\n'
        '  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"\n'
        '  if [ -x /opt/homebrew/bin/brew ]; then eval "$(/opt/homebrew/bin/brew shellenv)"; fi\n'
        "fi\n"
        f'echo "正在通过 Homebrew 安装核心依赖: {core_pkgs} ..."\n'
        f"brew install {core_pkgs}\n"
        'echo "尝试安装可选虚拟内录声卡: blackhole-2ch ..."\n'
        'brew install --cask blackhole-2ch || brew install blackhole-2ch || true\n'
        'echo ""\n'
        'echo "依赖安装完成！如首次打开提示“无法验证开发者”，请右键应用 -> 打开。"\n'
        'echo "按任意键关闭窗口..."\n'
        "read -n 1 -s\n",
        encoding="utf-8",
    )
    setup_cmd.chmod(setup_cmd.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    readme = stage_dir / "首次打开说明.txt"
    readme.write_text(
        f"ClassCast Pro {APP_VERSION} macOS {role_txt} 安装说明\n"
        "================================================\n\n"
        "1. 安装应用：\n"
        "   将左侧 .app 图标拖拽到右侧 Applications（应用程序）文件夹中。\n\n"
        "2. 安装音视频依赖（如本机尚未安装 ffmpeg / mpv）：\n"
        "   双击本磁盘中的“安装运行依赖(首次使用双击).command”，等待自动完成即可。\n\n"
        "3. 首次打开授权：\n"
        "   - 若 macOS 提示“无法验证开发者”：在“应用程序”中找到本应用，右键点击 -> 打开 -> 仍要打开。\n"
        "     或在终端执行：xattr -dr com.apple.quarantine \"/Applications/ClassCast Pro *.app\"\n"
        "   - 系统设置 -> 隐私与安全性 -> 屏幕录制：勾选 ClassCast Pro 后重启应用。\n"
        "   - 如需老师远程控制本机 Mac：隐私与安全性 -> 辅助功能：勾选 ClassCast Pro 学生端。\n"
        "   - 如需采集 Mac 电脑系统声音（内录）：安装 BlackHole 2ch 并在“音频 MIDI 设置”创建多输出设备。\n",
        encoding="utf-8",
    )


def _create_dmg(app_bundle: Path, dmg_path: Path, vol_name: str, is_student: bool) -> Path:
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    if dmg_path.exists():
        dmg_path.unlink()
    with tempfile.TemporaryDirectory(prefix="cc_dmg_") as tmp:
        stage = Path(tmp) / "stage"
        stage.mkdir(parents=True, exist_ok=True)
        shutil.copytree(app_bundle, stage / app_bundle.name, symlinks=True)
        os.symlink("/Applications", stage / "Applications")
        _write_dmg_helpers(stage, is_student=is_student)

        subprocess.check_call([
            "hdiutil", "create",
            "-volname", vol_name,
            "-srcfolder", str(stage),
            "-ov",
            "-format", "UDZO",
            str(dmg_path),
        ])
    print(f"    Created DMG: {dmg_path} ({dmg_path.stat().st_size / (1024 * 1024):.1f} MB)")
    return dmg_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Build ClassCast Pro macOS .app bundles and .dmg installers.")
    parser.add_argument("--skip-dmg", action="store_true", help="Only build .app bundles without creating .dmg")
    args = parser.parse_args()

    if sys.platform != "darwin":
        print("Error: app/build_macos.py must be executed on macOS (Darwin).")
        print("Tip: Push to GitHub to trigger the automated macOS build in .github/workflows/build-macos.yml")
        sys.exit(1)

    arch = platform.machine().lower()  # arm64 or x86_64
    _ensure_png_assets()

    print("[2/5] Building macOS .icns application icons ...")
    teacher_icns = _png_to_icns(ASSETS_DIR / "teacher.png", ASSETS_DIR / "teacher.icns")
    student_icns = _png_to_icns(ASSETS_DIR / "student.png", ASSETS_DIR / "student.icns")

    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)

    print("[3/5] Building ClassCast Pro Teacher (.app) ...")
    teacher_app = _build_one_app(
        name="ClassCast Pro 教师端",
        entry=APP_DIR / "teacher" / "teacher_app.py",
        icns=teacher_icns,
        bundle_id="com.classcastpro.teacher",
        is_student=False,
        extra_hidden=[
            "teacher.apple_theme",
            "teacher.dialogs",
            "teacher.http_server",
            "teacher.media_engine",
            "teacher.remote_viewer",
        ],
    )

    print("[4/5] Building ClassCast Pro Student (.app) ...")
    student_app = _build_one_app(
        name="ClassCast Pro 学生端",
        entry=APP_DIR / "student" / "student_app.py",
        icns=student_icns,
        bundle_id="com.classcastpro.student",
        is_student=True,
        extra_hidden=[],
    )

    if not args.skip_dmg:
        print("[5/5] Packaging macOS .dmg installers ...")
        _create_dmg(
            teacher_app,
            RELEASE_DIR / f"ClassCastPro_Teacher_{APP_VERSION}_macOS_{arch}.dmg",
            f"ClassCast Pro 教师端 {APP_VERSION}",
            is_student=False,
        )
        _create_dmg(
            student_app,
            RELEASE_DIR / f"ClassCastPro_Student_{APP_VERSION}_macOS_{arch}.dmg",
            f"ClassCast Pro 学生端 {APP_VERSION}",
            is_student=True,
        )
    print("\nDone! macOS build finished successfully.")


if __name__ == "__main__":
    main()
