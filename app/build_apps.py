import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
ASSETS_DIR = ROOT / "assets"
DIST_ROOT = ROOT / "dist"
BUILD_ROOT = ROOT / "build_tmp"
RELEASE_ROOT = ROOT / "Release_安装包"
CSC_EXE = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")


def run_pyinstaller(
    script: Path,
    name: str,
    icon_path: Path,
    version_file: Path,
    extra_hidden: list[str],
    excludes: list[str] | None = None,
):
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--noupx",
        "--windowed",
        "--onedir",
        "--name", name,
        "--icon", str(icon_path),
        "--version-file", str(version_file),
        "--distpath", str(DIST_ROOT),
        "--workpath", str(BUILD_ROOT),
        "--specpath", str(BUILD_ROOT),
        "--paths", str(APP_DIR),
    ]
    for h in extra_hidden:
        cmd += ["--hidden-import", h]
    for ex in (excludes or []):
        cmd += ["--exclude-module", ex]
    cmd.append(str(script))
    print("Building:", " ".join(cmd))
    subprocess.check_call(cmd)


def zip_dir(src_dir: Path, out_zip: Path):
    print(f"Creating payload archive: {out_zip.name} ...")
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=5) as zf:
        for item in sorted(src_dir.rglob("*")):
            rel = item.relative_to(src_dir)
            if item.is_dir():
                continue
            zf.write(item, rel.as_posix())


def compile_csc(out_exe: Path, defines: str, icon_path: Path, payload_zip: Path | None = None):
    cs_src = APP_DIR / "installer" / "ClassCastSetup.cs"
    cmd = [
        str(CSC_EXE),
        "/nologo",
        "/target:winexe",
        "/optimize+",
        f"/define:{defines}",
        f"/win32icon:{icon_path}",
        "/r:System.dll",
        "/r:System.Drawing.dll",
        "/r:System.Windows.Forms.dll",
        "/r:System.IO.Compression.dll",
        "/r:System.IO.Compression.FileSystem.dll",
        f"/out:{out_exe}",
    ]
    if payload_zip is not None:
        cmd.append(f"/resource:{payload_zip},ClassCastSetup.payload.zip")
    cmd.append(str(cs_src))
    print("Compiling native .NET binary:", out_exe.name)
    subprocess.check_call(cmd)


def copy_runtime_assets(app_dir: Path, ico_name: str):
    (app_dir / "bin").mkdir(exist_ok=True)
    shutil.copy2(ROOT / "bin" / "ffmpeg.exe", app_dir / "bin" / "ffmpeg.exe")
    mpv_dst = app_dir / "mpv"
    if mpv_dst.exists():
        shutil.rmtree(mpv_dst)
    shutil.copytree(ROOT / "student" / "mpv", mpv_dst)
    # Ensure Khronos vulkan-1.dll is bundled beside mpv.exe (static PE import of mpv.exe;
    # prevents 0xC0000135 missing-DLL failure on lab Windows PCs without Vulkan/GPU drivers!)
    vk_dst = mpv_dst / "vulkan-1.dll"
    if not vk_dst.exists():
        vk_sys = Path(r"C:\Windows\System32\vulkan-1.dll")
        if vk_sys.exists():
            shutil.copy2(vk_sys, vk_dst)
    ast_dst = app_dir / "assets"
    ast_dst.mkdir(exist_ok=True)
    shutil.copy2(ASSETS_DIR / ico_name, ast_dst / ico_name)


def main():
    sys.path.insert(0, str(APP_DIR))
    from common.protocol import APP_VERSION
    import make_assets
    make_assets.main()

    DIST_ROOT.mkdir(parents=True, exist_ok=True)
    BUILD_ROOT.mkdir(parents=True, exist_ok=True)
    RELEASE_ROOT.mkdir(parents=True, exist_ok=True)

    # 1. Build Teacher App (--noupx + PE Version Info + Custom Icon)
    run_pyinstaller(
        APP_DIR / "teacher" / "teacher_app.py",
        "ClassCast教师端",
        ASSETS_DIR / "teacher.ico",
        ASSETS_DIR / "version_teacher.txt",
        [
            "numpy",
            "pyaudiowpatch",
            "common.chat_store",
            "common.checkin_store",
            "common.clipboard_sync",
            "common.daily_archive",
            "common.flip_card",
            "common.mcp_core",
            "common.platform_utils",
            "common.protocol",
            "common.win_integration",
            "teacher.apple_theme",
            "teacher.dialogs",
            "teacher.media_engine",
            "teacher.http_server",
            "teacher.remote_viewer",
        ],
        excludes=["faster_whisper", "ctranslate2", "onnxruntime", "fitz", "pymupdf", "av", "huggingface_hub", "tokenizers"],
    )
    teacher_dir = DIST_ROOT / "ClassCast教师端"
    copy_runtime_assets(teacher_dir, "teacher.ico")

    # 2. Build Student App (--noupx + PE Version Info + Custom Icon)
    run_pyinstaller(
        APP_DIR / "student" / "student_app.py",
        "ClassCast学生端",
        ASSETS_DIR / "student.ico",
        ASSETS_DIR / "version_student.txt",
        [
            "mss",
            "numpy",
            "PIL",
            "PIL.Image",
            "PIL.ImageDraw",
            "PIL.ImageGrab",
            "pyaudiowpatch",
            "common.chat_store",
            "common.checkin_store",
            "common.clipboard_sync",
            "common.flip_card",
            "common.platform_utils",
            "common.protocol",
            "common.win_integration",
        ],
        excludes=["faster_whisper", "ctranslate2", "onnxruntime", "fitz", "pymupdf", "av", "huggingface_hub", "tokenizers"],
    )
    student_dir = DIST_ROOT / "ClassCast学生端"
    copy_runtime_assets(student_dir, "student.ico")

    # 3. Compile native lightweight uninstallers & full single-file Setup Installers via Microsoft csc.exe
    if CSC_EXE.exists():
        compile_csc(teacher_dir / "uninstall.exe", "ROLE_TEACHER;UNINSTALL_ONLY", ASSETS_DIR / "teacher.ico")
        compile_csc(student_dir / "uninstall.exe", "ROLE_STUDENT;UNINSTALL_ONLY", ASSETS_DIR / "student.ico")

        t_zip = BUILD_ROOT / "teacher_payload.zip"
        s_zip = BUILD_ROOT / "student_payload.zip"
        zip_dir(teacher_dir, t_zip)
        zip_dir(student_dir, s_zip)

        t_setup = RELEASE_ROOT / f"ClassCastPro_教师端安装程序_{APP_VERSION}.exe"
        s_setup = RELEASE_ROOT / f"ClassCastPro_学生端安装程序_{APP_VERSION}.exe"
        compile_csc(t_setup, "ROLE_TEACHER", ASSETS_DIR / "setup.ico", t_zip)
        compile_csc(s_setup, "ROLE_STUDENT", ASSETS_DIR / "setup.ico", s_zip)
        print("Teacher Setup Installer:", t_setup)
        print("Student Setup Installer:", s_setup)

    print(f"\n=== BUILD {APP_VERSION} SUCCESS ===")
    print("Teacher App:", teacher_dir / "ClassCast教师端.exe")
    print("Student App:", student_dir / "ClassCast学生端.exe")


if __name__ == "__main__":
    main()
