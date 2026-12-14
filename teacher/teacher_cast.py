import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.json"


def find_ffmpeg() -> str:
    local_bin = BASE_DIR / "bin" / "ffmpeg.exe"
    if local_bin.exists():
        return str(local_bin)

    in_path = shutil.which("ffmpeg")
    if in_path:
        return in_path

    winget_root = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if winget_root.exists():
        for match in winget_root.glob("Gyan.FFmpeg*\\**\\ffmpeg.exe"):
            return str(match)

    raise FileNotFoundError("未找到 ffmpeg.exe，请先确认 bin\\ffmpeg.exe 存在或已安装 FFmpeg。")


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def build_ffmpeg_cmd(ffmpeg_path: str, cfg: dict, use_hwdownload: bool = False) -> list[str]:
    fps = int(cfg.get("fps", 60))
    gop = max(15, fps * int(cfg.get("gop_seconds", 1)))
    monitor_idx = int(cfg.get("monitor_index", 0))
    codec = cfg.get("codec", "h264_nvenc")
    preset = cfg.get("preset", "p2")
    bitrate = cfg.get("bitrate", "30M")
    maxrate = cfg.get("maxrate", "40M")
    bufsize = cfg.get("bufsize", "10M")

    multicast_ip = cfg.get("multicast_ip", "239.255.10.10")
    multicast_port = int(cfg.get("multicast_port", 12340))
    teacher_ip = cfg.get("teacher_ip", "").strip()
    ttl = int(cfg.get("ttl", 4))

    url_params = [
        "pkt_size=1316",
        f"ttl={ttl}",
    ]
    if teacher_ip:
        url_params.append(f"localaddr={teacher_ip}")
    udp_url = f"udp://{multicast_ip}:{multicast_port}?{'&'.join(url_params)}"

    if use_hwdownload:
        filter_str = f"ddagrab=output_idx={monitor_idx}:framerate={fps}:draw_mouse=1,hwdownload,format=bgra"
    else:
        filter_str = f"ddagrab=output_idx={monitor_idx}:framerate={fps}:draw_mouse=1"

    cmd = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel", "warning",
        "-stats",
        "-filter_complex", filter_str,
        "-c:v", codec,
        "-preset", preset,
        "-tune", "ull",
        "-zerolatency", "1",
        "-rc", "cbr",
        "-b:v", bitrate,
        "-maxrate", maxrate,
        "-bufsize", bufsize,
        "-g", str(gop),
        "-bf", "0",
        "-forced-idr", "1",
    ]

    if codec == "h264_nvenc":
        cmd += ["-profile:v", "high"]
    elif codec == "hevc_nvenc":
        cmd += ["-profile:v", "main"]

    cmd += [
        "-f", "mpegts",
        "-mpegts_flags", "+resend_headers",
        "-muxdelay", "0",
        "-muxpreload", "0",
        udp_url,
    ]
    return cmd


def main() -> int:
    cfg = load_config()
    ffmpeg_path = find_ffmpeg()

    print("=" * 60)
    print("  高清 60FPS GPU 组播投屏 - 教师端")
    print("=" * 60)
    print(f"  FFmpeg  : {ffmpeg_path}")
    print(f"  组播地址 : udp://{cfg['multicast_ip']}:{cfg['multicast_port']}")
    print(f"  绑定网卡 : {cfg.get('teacher_ip') or '自动'}")
    print(f"  采集屏幕 : 显示器 #{cfg.get('monitor_index', 0)} @ {cfg.get('fps', 60)} FPS")
    print(f"  硬件编码 : {cfg.get('codec', 'h264_nvenc')} ({cfg.get('bitrate', '30M')}, 极速低延迟)")
    print("  按 Ctrl+C 或关闭窗口即可停止投屏")
    print("=" * 60)

    cmd = build_ffmpeg_cmd(ffmpeg_path, cfg, use_hwdownload=False)
    proc = subprocess.Popen(cmd)

    def handle_sig(signum, frame):
        if proc.poll() is None:
            proc.terminate()

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    ret = proc.wait()
    if ret != 0:
        print("\n[提示] 零拷贝模式退出，尝试使用兼容模式 (hwdownload)...")
        cmd_fb = build_ffmpeg_cmd(ffmpeg_path, cfg, use_hwdownload=True)
        proc_fb = subprocess.Popen(cmd_fb)
        ret = proc_fb.wait()
    return ret


if __name__ == "__main__":
    sys.exit(main())
