import ctypes
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from common.platform_utils import detect_is_laptop_os
from common.protocol import get_app_root

TEACHER_TASK_NAME = "ClassCastProTeacher"
STUDENT_TASK_NAME = "ClassCastProStudent"
STUDENT_BOOT_TASK_NAME = "ClassCastProStudentBoot"
STUDENT_POWER_TASK_PREFIX = "ClassCastProPower_"


def get_shared_programdata_dir() -> Path:
    if os.name == "nt":
        pd = os.environ.get("ProgramData") or os.environ.get("ALLUSERSPROFILE") or ""
        if pd:
            return Path(pd) / "ClassCastPro"
    return Path(tempfile.gettempdir()) / "ClassCastPro"


def get_student_boot_config_path() -> Path:
    return get_shared_programdata_dir() / "student_boot_config.json"


def save_student_boot_config(cfg: dict) -> None:
    """Mirror essential student connection fields into %ProgramData%\\ClassCastPro so SYSTEM --boot-agent
    has exact teacher_ip / channel / student_note immediately at OS power-on before user login.
    """
    import json as _json
    p = get_student_boot_config_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        subset = {
            "teacher_ip": str(cfg.get("teacher_ip") or "192.168.1.0"),
            "http_port": int(cfg.get("http_port", 12345)),
            "ctrl_port": int(cfg.get("ctrl_port", 12341)),
            "remote_ctrl_port": int(cfg.get("remote_ctrl_port", 12346)),
            "channel": max(1, min(32, int(cfg.get("channel", 1)))),
            "student_note": str(cfg.get("student_note") or "").strip()[:32],
            "power_schedules_ver": str(cfg.get("power_schedules_ver") or ""),
        }
        tmp = p.with_suffix(".tmp")
        tmp.write_text(_json.dumps(subset, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def load_student_boot_config() -> dict:
    import json as _json
    p = get_student_boot_config_path()
    if p.exists():
        try:
            data = _json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def touch_student_interactive_alive() -> None:
    """Updated every ~2s by interactive StudentAgent so SYSTEM --boot-agent knows user-session GUI is active."""
    import time as _t
    p = get_shared_programdata_dir() / "interactive_alive.ts"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{_t.time():.3f}|{os.getpid()}", encoding="utf-8")
    except Exception:
        pass


def is_student_interactive_alive(max_age_sec: float = 6.5) -> bool:
    import time as _t
    p = get_shared_programdata_dir() / "interactive_alive.ts"
    try:
        if not p.exists():
            return False
        age = abs(_t.time() - p.stat().st_mtime)
        return age <= max_age_sec
    except Exception:
        return False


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

    is_student_task = (task_name == STUDENT_TASK_NAME)
    if use_highest:
        # On personal Windows 10/11 laptops, bind HighestAvailable directly to the logged-in user with
        # InteractiveToken so Task Scheduler ALWAYS grants High IL (0x3000) on logon (avoids GroupId=Users staying Medium IL!).
        cur_user = os.environ.get("USERNAME", "")
        cur_dom = os.environ.get("USERDOMAIN", "")
        full_user = f"{cur_dom}\\{cur_user}" if cur_dom and cur_user else cur_user
        if is_student_task and detect_is_laptop_os() and full_user:
            principal_xml = f"""    <Principal id="Author">
      <UserId>{_xml_esc(full_user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>"""
        else:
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


_WIN_WEEKDAY_TAGS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def _normalize_schedule_days(sched: dict) -> list[int]:
    """Return sorted weekday indices 0(Mon)..6(Sun) from a schedule entry."""
    raw = sched.get("days")
    if isinstance(raw, list) and raw:
        out = sorted({int(d) for d in raw if isinstance(d, (int, float)) and 0 <= int(d) <= 6})
        if out:
            return out
    rep = str(sched.get("repeat") or "daily")
    if rep == "weekdays":
        return [0, 1, 2, 3, 4]
    return [0, 1, 2, 3, 4, 5, 6]


def build_student_power_task_xml(
    task_name: str,
    command: str,
    arguments: str,
    work_dir: str,
    action: str,
    hhmm: str,
    days: list[int],
    repeat: str = "weekly",
    use_system: bool = True,
) -> str:
    """Build hidden, battery-safe Windows Task Scheduler 1.2 XML for student-side local scheduled power control.
    - Runs silently without showing any UI to the student (<Hidden>true</Hidden>).
    - DisallowStartIfOnBatteries=true prevents execution on battery-powered laptops even at OS level.
    - StartWhenAvailable=false guarantees a missed shutdown NEVER fires late on next boot.
    - WakeToRun=true on 'wake' tasks enables local RTC wake from Sleep/Hibernate even when Teacher PC is offline.
    """
    from datetime import datetime, timedelta

    def _xml_esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

    try:
        hh_s, mm_s = str(hhmm or "18:00").split(":", 1)
        hh = max(0, min(23, int(hh_s)))
        mm = max(0, min(59, int(mm_s)))
    except Exception:
        hh, mm = 18, 0

    now = datetime.now()
    start_dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if repeat == "once":
        if start_dt <= now + timedelta(seconds=15):
            start_dt = start_dt + timedelta(days=1)
        triggers_xml = f"""  <Triggers>
    <TimeTrigger>
      <StartBoundary>{start_dt.strftime('%Y-%m-%dT%H:%M:%S')}</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>"""
    else:
        valid_days = sorted({int(d) for d in (days or [0, 1, 2, 3, 4, 5, 6]) if 0 <= int(d) <= 6})
        if not valid_days:
            valid_days = [0, 1, 2, 3, 4, 5, 6]
        day_tags = "\n".join(f"          <{_WIN_WEEKDAY_TAGS[d]} />" for d in valid_days)
        triggers_xml = f"""  <Triggers>
    <CalendarTrigger>
      <StartBoundary>2026-01-01T{hh:02d}:{mm:02d}:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek>
        <DaysOfWeek>
{day_tags}
        </DaysOfWeek>
        <WeeksInterval>1</WeeksInterval>
      </ScheduleByWeek>
    </CalendarTrigger>
  </Triggers>"""

    if use_system:
        principal_xml = """    <Principal id="Author">
      <UserId>S-1-5-18</UserId>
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

    wake_xml = "true" if action == "wake" else "false"
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>ClassCast Pro Student Scheduled Power ({_xml_esc(task_name)})</Description>
    <Author>ClassCast Classroom Systems</Author>
  </RegistrationInfo>
{triggers_xml}
  <Principals>
{principal_xml}
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>{wake_xml}</WakeToRun>
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{_xml_esc(command)}</Command>
      <Arguments>{_xml_esc(arguments)}</Arguments>
      <WorkingDirectory>{_xml_esc(work_dir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def list_student_power_tasks() -> list[str]:
    """List all registered Windows Scheduled Tasks starting with ClassCastProPower_."""
    if os.name != "nt":
        return []
    found: list[str] = []
    try:
        r = subprocess.run(
            ["schtasks.exe", "/Query", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if r.returncode == 0:
            raw = r.stdout or b""
            txt = raw.decode("gbk", errors="ignore")
            for line in txt.splitlines():
                line = line.strip()
                if not line.startswith('"'):
                    continue
                first = line.split('","', 1)[0].strip('"').lstrip("\\")
                if first.startswith(STUDENT_POWER_TASK_PREFIX):
                    if first not in found:
                        found.append(first)
    except Exception:
        pass
    return found


def clear_all_student_power_tasks() -> int:
    """Remove all local ClassCastProPower_* scheduled tasks cleanly."""
    if os.name != "nt":
        return 0
    removed = 0
    for tn in list_student_power_tasks():
        try:
            r = subprocess.run(
                ["schtasks.exe", "/Delete", "/TN", tn, "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if r.returncode == 0:
                removed += 1
        except Exception:
            pass
    return removed


def sync_student_power_tasks(
    schedules: list[dict],
    exe_path: Path | None = None,
    *,
    eligible_wired_desktop: bool = True,
) -> dict:
    """Synchronize Student-side OS scheduled power tasks with Teacher's schedule list.
    - If `eligible_wired_desktop` is False (laptop OR Wi-Fi), ALL local power tasks are deleted and NONE created.
    - Cancelled / disabled / removed schedules are immediately deleted from Windows Task Scheduler.
    """
    if os.name != "nt":
        return {"applied": 0, "removed": 0, "skipped_reason": "non_windows"}

    if not eligible_wired_desktop:
        rm = clear_all_student_power_tasks()
        return {"applied": 0, "removed": rm, "skipped_reason": "laptop_or_wifi"}

    import re as _re

    if exe_path is None:
        exe_path = Path(sys.executable)
    exe_res = exe_path.resolve()
    work_str = str(exe_res.parent)
    is_frozen = getattr(sys, "frozen", False)
    if is_frozen:
        cmd_exe = str(exe_res)
        arg_prefix = ""
    else:
        pyw = exe_res.parent / "pythonw.exe"
        cmd_exe = str(pyw if pyw.exists() else exe_res)
        script_p = get_app_root() / "app" / "student" / "student_app.py"
        if not script_p.exists():
            script_p = get_app_root() / "student" / "student_app.py"
        arg_prefix = f'"{script_p}" '

    use_sys = is_admin()
    desired: dict[str, dict] = {}
    has_wake = False
    for s in schedules or []:
        if not isinstance(s, dict) or not s.get("enabled", True):
            continue
        act = str(s.get("action") or "").strip().lower()
        if act not in ("wake", "shutdown", "reboot"):
            continue
        sid = _re.sub(r"[^A-Za-z0-9_-]+", "", str(s.get("id") or ""))[:24]
        if not sid:
            continue
        tn = f"{STUDENT_POWER_TASK_PREFIX}{sid}"
        desired[tn] = s
        if act == "wake":
            has_wake = True

    existing = list_student_power_tasks()
    removed = 0
    for tn in existing:
        if tn not in desired:
            try:
                r = subprocess.run(
                    ["schtasks.exe", "/Delete", "/TN", tn, "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                if r.returncode == 0:
                    removed += 1
            except Exception:
                pass

    applied = 0
    for tn, s in desired.items():
        act = str(s.get("action") or "shutdown").strip().lower()
        hhmm = str(s.get("time") or "18:00")
        rep = str(s.get("repeat") or "daily")
        days = _normalize_schedule_days(s)
        xml = build_student_power_task_xml(
            task_name=tn,
            command=cmd_exe,
            arguments=f"{arg_prefix}--exec-scheduled-power {act}",
            work_dir=work_str,
            action=act,
            hhmm=hhmm,
            days=days,
            repeat=rep,
            use_system=use_sys,
        )
        tmp_xml = None
        try:
            fd, tmp_path = tempfile.mkstemp(suffix=".xml", prefix="cc_pwr_")
            os.close(fd)
            tmp_xml = Path(tmp_path)
            tmp_xml.write_bytes(xml.encode("utf-16"))
            r = subprocess.run(
                ["schtasks.exe", "/Create", "/TN", tn, "/XML", str(tmp_xml), "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=12,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if r.returncode == 0:
                applied += 1
        except Exception:
            pass
        finally:
            if tmp_xml and tmp_xml.exists():
                try:
                    tmp_xml.unlink()
                except Exception:
                    pass

    # Enable AC RTC wake timers silently if any wake task is active (allows local Sleep/Hibernate wake)
    if has_wake and use_sys:
        try:
            subprocess.run(
                ["powercfg.exe", "/setacvalueindex", "SCHEME_CURRENT", "SUB_SLEEP", "RTCWAKE", "1"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=6,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            subprocess.run(
                ["powercfg.exe", "/setactive", "SCHEME_CURRENT"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=6,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except Exception:
            pass

    return {"applied": applied, "removed": removed, "skipped_reason": ""}


def build_desktop_boot_task_xml(exe_path: Path) -> str:
    """Build hidden Windows Task Scheduler <BootTrigger> XML running as SYSTEM on desktop PCs ONLY.
    - Starts silently at OS boot BEFORE any user logs in.
    - DisallowStartIfOnBatteries=true provides an OS-level battery/laptop guard.
    - RestartOnFailure ensures continuous availability across network or session changes.
    """
    def _xml_esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

    exe_str = str(exe_path.resolve())
    work_str = str(exe_path.resolve().parent)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>ClassCast Pro Desktop Pre-Logon Silent Boot Service ({STUDENT_BOOT_TASK_NAME})</Description>
    <Author>ClassCast Classroom Systems</Author>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger>
      <Delay>PT3S</Delay>
      <Enabled>true</Enabled>
    </BootTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>S-1-5-18</UserId>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{_xml_esc(exe_str)}</Command>
      <Arguments>--boot-agent</Arguments>
      <WorkingDirectory>{_xml_esc(work_str)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def register_desktop_boot_task(exe_path: Path, *, is_laptop: bool = False) -> tuple[bool, str]:
    """Register (on desktop PCs) or remove (on laptops) the OS-boot silent SYSTEM service task."""
    if os.name != "nt":
        return False, "non_windows"
    if is_laptop:
        unregister_desktop_boot_task()
        return False, "laptop_exempt"
    if not is_admin():
        return False, "not_admin"
    xml = build_desktop_boot_task_xml(exe_path)
    tmp_xml = None
    try:
        fd, tmp_path = tempfile.mkstemp(suffix=".xml", prefix="cc_boot_")
        os.close(fd)
        tmp_xml = Path(tmp_path)
        tmp_xml.write_bytes(xml.encode("utf-16"))
        r = subprocess.run(
            ["schtasks.exe", "/Create", "/TN", STUDENT_BOOT_TASK_NAME, "/XML", str(tmp_xml), "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=12,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return (r.returncode == 0), ("已注册台式机开机静默启动服务" if r.returncode == 0 else "注册失败")
    except Exception as e:
        return False, str(e)
    finally:
        if tmp_xml and tmp_xml.exists():
            try:
                tmp_xml.unlink()
            except Exception:
                pass


def unregister_desktop_boot_task() -> bool:
    if os.name != "nt":
        return False
    try:
        r = subprocess.run(
            ["schtasks.exe", "/Delete", "/TN", STUDENT_BOOT_TASK_NAME, "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return r.returncode == 0
    except Exception:
        return False
