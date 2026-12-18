import ctypes
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from common.protocol import get_app_root

TEACHER_TASK_NAME = "ClassCastProTeacher"
STUDENT_TASK_NAME = "ClassCastProStudent"


def get_student_maintenance_flag_path() -> Path:
    """Shared maintenance marker path so official installer/updater/uninstaller stops the student guard cleanly."""
    if os.name == "nt":
        pd = os.environ.get("ProgramData") or os.environ.get("ALLUSERSPROFILE") or ""
        if pd:
            return Path(pd) / "ClassCastPro" / "student_maintenance.flag"
    return Path(tempfile.gettempdir()) / "classcast_student_maintenance.flag"


def write_student_maintenance_flag() -> Path:
    p = get_student_maintenance_flag_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(int(__import__("time").time())), encoding="utf-8")
        return p
    except Exception:
        fb = Path(tempfile.gettempdir()) / "classcast_student_maintenance.flag"
        try:
            fb.write_text(str(int(__import__("time").time())), encoding="utf-8")
        except Exception:
            pass
        return fb


def is_student_maintenance_active(max_age_sec: float = 45.0) -> bool:
    import time as _t
    now = _t.time()
    cands = [get_student_maintenance_flag_path(), Path(tempfile.gettempdir()) / "classcast_student_maintenance.flag"]
    for p in cands:
        try:
            if p.exists():
                age = abs(now - p.stat().st_mtime)
                if age <= max_age_sec:
                    return True
        except Exception:
            pass
    return False


def is_admin() -> bool:
    if os.name == "nt":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    try:
        return os.geteuid() == 0
    except Exception:
        return False


def relaunch_as_admin(extra_args: list[str] | None = None) -> bool:
    if os.name != "nt":
        return False
    try:
        if getattr(sys, "frozen", False):
            exe = sys.executable
            args_list = (extra_args if extra_args is not None else sys.argv[1:])
        else:
            exe = sys.executable
            args_list = [sys.argv[0]] + (extra_args if extra_args is not None else sys.argv[1:])
        params = subprocess.list2cmdline(args_list) if args_list else ""
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, str(get_app_root()), 1)
        return int(rc) > 32
    except Exception:
        return False


def get_app_icon_path(filename: str) -> Path:
    root = get_app_root()
    names = [filename]
    if sys.platform == "darwin" and filename.endswith(".ico"):
        names = [filename[:-4] + ".icns", filename[:-4] + ".png", filename]
    for nm in names:
        for cand in [
            root / "assets" / nm,
            root / "_internal" / "assets" / nm,
            root.parent / "Resources" / "assets" / nm,
            root.parent / "assets" / nm,
        ]:
            if cand.exists():
                return cand
    return root / "assets" / filename


def _mac_launch_agent_path(task_name: str) -> Path:
    label = f"com.classcastpro.{task_name.lower()}"
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"


def _startup_lnk_path(name: str) -> Path:
    appdata = os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / f"{name}.lnk"


def create_shortcut(lnk_path: Path, target_exe: Path, work_dir: Path, desc: str = "", icon_path: Path | None = None, args: str = "") -> bool:
    if os.name != "nt":
        return False
    try:
        lnk_path.parent.mkdir(parents=True, exist_ok=True)
        ico = str(icon_path if (icon_path and icon_path.exists()) else target_exe)
        ps = (
            "$w = New-Object -ComObject WScript.Shell; "
            f"$s = $w.CreateShortcut('{str(lnk_path).replace(chr(39), chr(39)*2)}'); "
            f"$s.TargetPath = '{str(target_exe).replace(chr(39), chr(39)*2)}'; "
            f"$s.WorkingDirectory = '{str(work_dir).replace(chr(39), chr(39)*2)}'; "
            f"$s.Arguments = '{args.replace(chr(39), chr(39)*2)}'; "
            f"$s.Description = '{desc.replace(chr(39), chr(39)*2)}'; "
            f"$s.IconLocation = '{ico.replace(chr(39), chr(39)*2)},0'; "
            "$s.Save()"
        )
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return r.returncode == 0 and lnk_path.exists()
    except Exception:
        return False


def remove_legacy_run_key(value_name: str = "ClassCastStudent") -> None:
    if os.name != "nt":
        return
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as k:
            winreg.DeleteValue(k, value_name)
    except Exception:
        pass


def register_autostart_task(task_name: str, exe_path: Path, highest: bool = True, interactive_elevate: bool = False) -> tuple[bool, str]:
    """Register OS login autostart (Windows Scheduled Task or macOS LaunchAgent)."""
    if sys.platform == "darwin":
        try:
            plist_path = _mac_launch_agent_path(task_name)
            plist_path.parent.mkdir(parents=True, exist_ok=True)
            label = plist_path.stem
            target = str(exe_path.resolve())
            keep_alive = "<true/>" if task_name == STUDENT_TASK_NAME else "<false/>"
            plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{target}</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  {keep_alive}
</dict>
</plist>
"""
            plist_path.write_text(plist, encoding="utf-8")
            return True, "macOS LaunchAgent 开机自启"
        except Exception as e:
            return False, f"创建 macOS LaunchAgent 失败：{e}"
    if os.name != "nt":
        return False, "当前系统不支持自动启动配置"

    exe_str = str(exe_path.resolve())
    work_str = str(exe_path.resolve().parent)
    admin_now = is_admin()
    use_highest = bool(highest and (admin_now or interactive_elevate))

    def _xml_esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

    if use_highest:
        principal_xml = """    <Principal id="Author">
      <GroupId>S-1-5-32-545</GroupId>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>"""
    else:
        cur_user = os.environ.get("USERNAME", "")
        cur_dom = os.environ.get("USERDOMAIN", "")
        full_user = f"{cur_dom}\\{cur_user}" if cur_dom and cur_user else cur_user
        principal_xml = f"""    <Principal id="Author">
      <UserId>{_xml_esc(full_user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>"""

    is_student_task = (task_name == STUDENT_TASK_NAME)
    triggers_xml = (
        """  <Triggers>
    <LogonTrigger>
      <Repetition>
        <Interval>PT1M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <Enabled>true</Enabled>
    </LogonTrigger>
  </Triggers>"""
        if is_student_task
        else """  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
    </LogonTrigger>
  </Triggers>"""
    )
    restart_xml = (
        """    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
"""
        if is_student_task
        else ""
    )

    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>ClassCast Pro 电子教室系统开机自启服务 ({_xml_esc(task_name)})</Description>
    <Author>ClassCast Classroom Systems</Author>
  </RegistrationInfo>
{triggers_xml}
  <Principals>
{principal_xml}
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
{restart_xml}  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{_xml_esc(exe_str)}</Command>
      <WorkingDirectory>{_xml_esc(work_str)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""
    tmp_xml = None
    try:
        fd, tmp_path = tempfile.mkstemp(suffix=".xml", prefix="cc_task_")
        os.close(fd)
        tmp_xml = Path(tmp_path)
        tmp_xml.write_bytes(xml.encode("utf-16"))
        if admin_now or not interactive_elevate:
            r = subprocess.run(
                ["schtasks.exe", "/Create", "/TN", task_name, "/XML", str(tmp_xml), "/F"],
                capture_output=True,
                timeout=12,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            ok_task = (r.returncode == 0)
        else:
            # Interactive teacher click while non-elevated: elevate schtasks.exe once via ShellExecuteW("runas")
            params = f'/Create /TN "{task_name}" /XML "{tmp_xml}" /F'
            rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "schtasks.exe", params, None, 0)
            if int(rc) > 32:
                import time as _t
                for _ in range(20):
                    _t.sleep(0.25)
                    if is_autostart_registered(task_name)[0]:
                        break
            ok_task = is_autostart_registered(task_name)[0]

        if ok_task:
            lnk = _startup_lnk_path(task_name)
            if lnk.exists():
                try:
                    lnk.unlink()
                except Exception:
                    pass
            mode_desc = "管理员最高权限计划任务" if use_highest else "Windows 登录计划任务"
            return True, mode_desc
    except Exception:
        pass
    finally:
        if tmp_xml and tmp_xml.exists():
            try:
                tmp_xml.unlink()
            except Exception:
                pass

    # Fallback for non-admin restricted accounts: standard Startup folder .lnk shortcut (no registry Run edit!)
    lnk = _startup_lnk_path(task_name)
    if create_shortcut(lnk, Path(exe_str), Path(work_str), desc=f"ClassCast Pro ({task_name})"):
        return True, "当前用户启动文件夹快捷方式"
    return False, "未能创建计划任务或启动快捷方式（请以管理员身份运行）"


def unregister_autostart_task(task_name: str, interactive_elevate: bool = False) -> bool:
    if sys.platform == "darwin":
        p = _mac_launch_agent_path(task_name)
        if p.exists():
            try:
                p.unlink()
                return True
            except Exception:
                return False
        return False
    if os.name != "nt":
        return False
    ok = False
    try:
        r = subprocess.run(
            ["schtasks.exe", "/Delete", "/TN", task_name, "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if r.returncode == 0:
            ok = True
        elif interactive_elevate and not is_admin() and is_autostart_registered(task_name)[0]:
            rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "schtasks.exe", f'/Delete /TN "{task_name}" /F', None, 0)
            if int(rc) > 32:
                import time as _t
                _t.sleep(0.8)
                ok = not is_autostart_registered(task_name)[0]
    except Exception:
        pass
    lnk = _startup_lnk_path(task_name)
    if lnk.exists():
        try:
            lnk.unlink()
            ok = True
        except Exception:
            pass
    return ok


def is_autostart_registered(task_name: str) -> tuple[bool, str]:
    if sys.platform == "darwin":
        if _mac_launch_agent_path(task_name).exists():
            return True, "已启用（macOS LaunchAgent 开机自启）"
        return False, "未启用"
    if os.name != "nt":
        return False, "未启用"
    try:
        r = subprocess.run(
            ["schtasks.exe", "/Query", "/TN", task_name, "/XML"],
            capture_output=True,
            timeout=8,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if r.returncode == 0:
            raw = r.stdout or b""
            xml_txt = raw.decode("utf-16", errors="ignore") if b"\x00" in raw[:32] else raw.decode("gbk", errors="ignore")
            if "HighestAvailable" in xml_txt:
                return True, "已启用（Windows 计划任务 · 管理员最高权限）"
            return True, "已启用（Windows 登录计划任务）"
    except Exception:
        pass
    if _startup_lnk_path(task_name).exists():
        return True, "已启用（启动文件夹快捷方式）"
    return False, "未启用"
