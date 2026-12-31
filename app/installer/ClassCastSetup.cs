using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

#if ROLE_TEACHER
[assembly: AssemblyTitle("ClassCast Pro 电子教室教师端安装程序")]
[assembly: AssemblyDescription("ClassCast Pro 60FPS 高清多媒体电子教室教师端安装向导")]
#else
[assembly: AssemblyTitle("ClassCast Pro 电子教室学生端安装程序")]
[assembly: AssemblyDescription("ClassCast Pro 60FPS 高清多媒体电子教室学生端安装向导")]
#endif
[assembly: AssemblyCompany("ClassCast Classroom Systems")]
[assembly: AssemblyProduct("ClassCast Pro 高清多媒体电子教室系统")]
[assembly: AssemblyCopyright("Copyright (C) 2026 ClassCast Classroom Systems")]
[assembly: AssemblyVersion("7.54.0.0")]
[assembly: AssemblyFileVersion("7.54.0.0")]

namespace ClassCastSetup
{
    static class InstallerCore
    {
        [DllImport("user32.dll")]
        public static extern bool SetProcessDPIAware();

#if ROLE_TEACHER
        public const bool IsTeacher = true;
        public const string RoleTitle = "ClassCast Pro 教师端 v7.54";
        public const string SubFolder = "Teacher";
        public const string ExeName = "ClassCast教师端.exe";
        public const string TaskName = "ClassCastProTeacher";
        public const string UninstallKeyName = "ClassCastProTeacher";
        public const string ShortcutName = "ClassCast Pro 教师端";
#else
        public const bool IsTeacher = false;
        public const string RoleTitle = "ClassCast Pro 学生端 v7.54";
        public const string SubFolder = "Student";
        public const string ExeName = "ClassCast学生端.exe";
        public const string TaskName = "ClassCastProStudent";
        public const string BootTaskName = "ClassCastProStudentBoot";
        public const string UninstallKeyName = "ClassCastProStudent";
        public const string ShortcutName = "ClassCast Pro 学生端";
#endif

        [StructLayout(LayoutKind.Sequential)]
        struct SYSTEM_POWER_STATUS
        {
            public byte ACLineStatus;
            public byte BatteryFlag;
            public byte BatteryLifePercent;
            public byte SystemStatusFlag;
            public uint BatteryLifeTime;
            public uint BatteryFullLifeTime;
        }

        [DllImport("kernel32.dll")]
        static extern bool GetSystemPowerStatus(out SYSTEM_POWER_STATUS lpSystemPowerStatus);

        public static bool IsLaptopDevice()
        {
            try
            {
                SYSTEM_POWER_STATUS st;
                if (GetSystemPowerStatus(out st))
                {
                    // 128 (0x80) = No system battery; 255 = Unknown
                    if (st.BatteryFlag == 255 || (st.BatteryFlag & 128) != 0) return false;
                    return true;
                }
            }
            catch { }
            return false;
        }

        public static bool IsAdmin()
        {
            try
            {
                using (WindowsIdentity id = WindowsIdentity.GetCurrent())
                {
                    WindowsPrincipal p = new WindowsPrincipal(id);
                    return p.IsInRole(WindowsBuiltInRole.Administrator);
                }
            }
            catch { return false; }
        }

        public static string DefaultInstallDir(bool admin)
        {
            if (admin)
            {
                string pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
                return Path.Combine(pf, "ClassCastPro", SubFolder);
            }
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(local, "Programs", "ClassCastPro", SubFolder);
        }

        private static string MaintenanceFlagPath()
        {
            string pd = Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData);
            if (!string.IsNullOrEmpty(pd))
                return Path.Combine(pd, "ClassCastPro", "student_maintenance.flag");
            return Path.Combine(Path.GetTempPath(), "classcast_student_maintenance.flag");
        }

        public static void SetMaintenanceFlag(bool active)
        {
            string[] paths = new[] { MaintenanceFlagPath(), Path.Combine(Path.GetTempPath(), "classcast_student_maintenance.flag") };
            foreach (string p in paths)
            {
                try
                {
                    if (active)
                    {
                        Directory.CreateDirectory(Path.GetDirectoryName(p));
                        File.WriteAllText(p, DateTimeOffset.UtcNow.ToUnixTimeSeconds().ToString(), Encoding.UTF8);
                    }
                    else if (File.Exists(p))
                    {
                        File.Delete(p);
                    }
                }
                catch { }
            }
        }

        public static void StopRunningProcesses(string targetDir)
        {
            if (!IsTeacher)
            {
                SetMaintenanceFlag(true);
                RunHidden("schtasks.exe", "/End /TN \"" + TaskName + "\"", 5000);
                RunHidden("schtasks.exe", "/End /TN \"ClassCastProStudentBoot\"", 5000);
            }
            string[] matchNames = IsTeacher
                ? new[] { "ClassCast教师端", "ClassCastTeacher", "teacher_app" }
                : new[] { "ClassCast学生端", "ClassCastStudent", "student_app" };
            int myPid = Process.GetCurrentProcess().Id;
            for (int pass = 0; pass < 3; pass++)
            {
                bool killedAny = false;
                foreach (Process p in Process.GetProcesses())
                {
                    try
                    {
                        if (p.Id == myPid) continue;
                        string pn = p.ProcessName ?? "";
                        bool kill = false;
                        foreach (string mn in matchNames)
                        {
                            if (pn.IndexOf(mn, StringComparison.OrdinalIgnoreCase) >= 0)
                            {
                                kill = true;
                                break;
                            }
                        }
                        if (!kill && (pn.Equals("mpv", StringComparison.OrdinalIgnoreCase) || pn.Equals("ffmpeg", StringComparison.OrdinalIgnoreCase)))
                        {
                            try
                            {
                                string path = p.MainModule.FileName ?? "";
                                if (path.IndexOf("ClassCast", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                    (!string.IsNullOrEmpty(targetDir) && path.StartsWith(targetDir, StringComparison.OrdinalIgnoreCase)))
                                {
                                    kill = true;
                                }
                            }
                            catch { }
                        }
                        if (kill)
                        {
                            killedAny = true;
                            p.Kill();
                            p.WaitForExit(2000);
                        }
                    }
                    catch { }
                }
                if (!killedAny) break;
                Thread.Sleep(600);
            }
            Thread.Sleep(500);
        }

        public static void RunHidden(string fileName, string args, int timeoutMs = 15000)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(fileName, args);
                psi.CreateNoWindow = true;
                psi.UseShellExecute = false;
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                using (Process p = Process.Start(psi))
                {
                    if (p != null) p.WaitForExit(timeoutMs);
                }
            }
            catch { }
        }

        public static void ConfigureFirewall()
        {
            if (!IsAdmin()) return;
            if (IsTeacher)
            {
                RunHidden("netsh.exe", "advfirewall firewall delete rule name=\"ClassCastPro-Teacher-HTTP\"");
                RunHidden("netsh.exe", "advfirewall firewall add rule name=\"ClassCastPro-Teacher-HTTP\" dir=in action=allow profile=any protocol=TCP localport=12345");
                RunHidden("netsh.exe", "advfirewall firewall delete rule name=\"ClassCastPro-Teacher-UDP\"");
                RunHidden("netsh.exe", "advfirewall firewall add rule name=\"ClassCastPro-Teacher-UDP\" dir=in action=allow profile=any protocol=UDP localport=12340,12341");
            }
            else
            {
                RunHidden("netsh.exe", "advfirewall firewall delete rule name=\"ClassCast-UDP\"");
                RunHidden("netsh.exe", "advfirewall firewall add rule name=\"ClassCast-UDP\" dir=in action=allow profile=any protocol=UDP localport=12340,12341");
                RunHidden("netsh.exe", "advfirewall firewall delete rule name=\"ClassCast-Remote\"");
                RunHidden("netsh.exe", "advfirewall firewall add rule name=\"ClassCast-Remote\" dir=in action=allow profile=any protocol=TCP localport=12346");
            }
        }

        public static void CreateShortcut(string lnkPath, string targetExe, string workDir, string desc)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(lnkPath));
                Type t = Type.GetTypeFromProgID("WScript.Shell");
                if (t == null) return;
                object shell = Activator.CreateInstance(t);
                object sc = t.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { lnkPath });
                Type st = sc.GetType();
                st.InvokeMember("TargetPath", BindingFlags.SetProperty, null, sc, new object[] { targetExe });
                st.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, sc, new object[] { workDir });
                st.InvokeMember("Description", BindingFlags.SetProperty, null, sc, new object[] { desc });
                st.InvokeMember("IconLocation", BindingFlags.SetProperty, null, sc, new object[] { targetExe + ",0" });
                st.InvokeMember("Save", BindingFlags.InvokeMethod, null, sc, null);
            }
            catch { }
        }

        public static void RegisterAutoStart(string exePath, string workDir)
        {
            // Remove legacy HKCU\...\Run\ClassCastStudent key so 360 never warns about Run registry edits
            try
            {
                using (RegistryKey rk = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Run", true))
                {
                    if (rk != null)
                    {
                        rk.DeleteValue("ClassCastStudent", false);
                        rk.DeleteValue("ClassCastTeacher", false);
                    }
                }
            }
            catch { }

            if (IsAdmin())
            {
                string escExe = exePath.Replace("&", "&amp;").Replace("<", "&lt;").Replace(">", "&gt;").Replace("\"", "&quot;");
                string escDir = workDir.Replace("&", "&amp;").Replace("<", "&lt;").Replace(">", "&gt;").Replace("\"", "&quot;");
                string triggersXml = IsTeacher
                    ? "  <Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger></Triggers>\r\n"
                    : "  <Triggers>\r\n" +
                      "    <LogonTrigger>\r\n" +
                      "      <Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>\r\n" +
                      "      <Enabled>true</Enabled>\r\n" +
                      "    </LogonTrigger>\r\n" +
                      "  </Triggers>\r\n";
                string restartXml = IsTeacher
                    ? ""
                    : "    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>\r\n";
                string principalXml;
                if (!IsTeacher && IsLaptopDevice())
                {
                    string userSid = "";
                    try { userSid = WindowsIdentity.GetCurrent().User.Value; } catch { }
                    if (!string.IsNullOrEmpty(userSid))
                    {
                        principalXml =
                            "    <Principal id=\"Author\">\r\n" +
                            "      <UserId>" + userSid + "</UserId>\r\n" +
                            "      <LogonType>InteractiveToken</LogonType>\r\n" +
                            "      <RunLevel>HighestAvailable</RunLevel>\r\n" +
                            "    </Principal>\r\n";
                    }
                    else
                    {
                        principalXml =
                            "    <Principal id=\"Author\">\r\n" +
                            "      <GroupId>S-1-5-32-545</GroupId>\r\n" +
                            "      <RunLevel>HighestAvailable</RunLevel>\r\n" +
                            "    </Principal>\r\n";
                    }
                }
                else
                {
                    principalXml =
                        "    <Principal id=\"Author\">\r\n" +
                        "      <GroupId>S-1-5-32-545</GroupId>\r\n" +
                        "      <RunLevel>HighestAvailable</RunLevel>\r\n" +
                        "    </Principal>\r\n";
                }
                string xml = "<?xml version=\"1.0\" encoding=\"UTF-16\"?>\r\n" +
                    "<Task version=\"1.2\" xmlns=\"http://schemas.microsoft.com/windows/2004/02/mit/task\">\r\n" +
                    "  <RegistrationInfo>\r\n" +
                    "    <Description>ClassCast Pro 电子教室开机自启服务 (" + TaskName + ")</Description>\r\n" +
                    "    <Author>ClassCast Classroom Systems</Author>\r\n" +
                    "  </RegistrationInfo>\r\n" +
                    triggersXml +
                    "  <Principals>\r\n" +
                    principalXml +
                    "  </Principals>\r\n" +
                    "  <Settings>\r\n" +
                    "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\r\n" +
                    "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\r\n" +
                    "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\r\n" +
                    "    <AllowHardTerminate>true</AllowHardTerminate>\r\n" +
                    "    <StartWhenAvailable>true</StartWhenAvailable>\r\n" +
                    "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\r\n" +
                    "    <AllowStartOnDemand>true</AllowStartOnDemand>\r\n" +
                    "    <Enabled>true</Enabled>\r\n" +
                    "    <Hidden>false</Hidden>\r\n" +
                    "    <RunOnlyIfIdle>false</RunOnlyIfIdle>\r\n" +
                    "    <WakeToRun>false</WakeToRun>\r\n" +
                    "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\r\n" +
                    "    <Priority>5</Priority>\r\n" +
                    restartXml +
                    "  </Settings>\r\n" +
                    "  <Actions Context=\"Author\">\r\n" +
                    "    <Exec>\r\n" +
                    "      <Command>" + escExe + "</Command>\r\n" +
                    "      <WorkingDirectory>" + escDir + "</WorkingDirectory>\r\n" +
                    "    </Exec>\r\n" +
                    "  </Actions>\r\n" +
                    "</Task>";
                string tmpXml = Path.Combine(Path.GetTempPath(), "cc_task_" + Guid.NewGuid().ToString("N") + ".xml");
                try
                {
                    File.WriteAllText(tmpXml, xml, Encoding.Unicode);
                    RunHidden("schtasks.exe", "/Create /TN \"" + TaskName + "\" /XML \"" + tmpXml + "\" /F");
                    string startupLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Startup), TaskName + ".lnk");
                    if (File.Exists(startupLnk)) File.Delete(startupLnk);

                    // Desktop PCs ONLY (laptops exempt): also register OS-boot SYSTEM pre-logon silent service
                    // so classroom desktops connect & display live screen to Teacher immediately on power-on!
                    if (!IsTeacher)
                    {
                        try
                        {
                            string pdDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "ClassCastPro");
                            Directory.CreateDirectory(pdDir);
                            RunHidden("icacls.exe", "\"" + pdDir + "\" /grant *S-1-5-32-545:(OI)(CI)M /T /Q", 6000);
                        }
                        catch { }

                        if (IsLaptopDevice())
                        {
                            RunHidden("schtasks.exe", "/Delete /TN \"ClassCastProStudentBoot\" /F", 5000);
                        }
                        else
                        {
                            string bootXml = "<?xml version=\"1.0\" encoding=\"UTF-16\"?>\r\n" +
                                "<Task version=\"1.2\" xmlns=\"http://schemas.microsoft.com/windows/2004/02/mit/task\">\r\n" +
                                "  <RegistrationInfo>\r\n" +
                                "    <Description>ClassCast Pro Desktop Pre-Logon Silent Boot Service (ClassCastProStudentBoot)</Description>\r\n" +
                                "    <Author>ClassCast Classroom Systems</Author>\r\n" +
                                "  </RegistrationInfo>\r\n" +
                                "  <Triggers>\r\n" +
                                "    <BootTrigger><Delay>PT3S</Delay><Enabled>true</Enabled></BootTrigger>\r\n" +
                                "  </Triggers>\r\n" +
                                "  <Principals>\r\n" +
                                "    <Principal id=\"Author\">\r\n" +
                                "      <UserId>S-1-5-18</UserId>\r\n" +
                                "      <RunLevel>HighestAvailable</RunLevel>\r\n" +
                                "    </Principal>\r\n" +
                                "  </Principals>\r\n" +
                                "  <Settings>\r\n" +
                                "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\r\n" +
                                "    <DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>\r\n" +
                                "    <StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>\r\n" +
                                "    <AllowHardTerminate>true</AllowHardTerminate>\r\n" +
                                "    <StartWhenAvailable>true</StartWhenAvailable>\r\n" +
                                "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\r\n" +
                                "    <AllowStartOnDemand>true</AllowStartOnDemand>\r\n" +
                                "    <Enabled>true</Enabled>\r\n" +
                                "    <Hidden>true</Hidden>\r\n" +
                                "    <RunOnlyIfIdle>false</RunOnlyIfIdle>\r\n" +
                                "    <WakeToRun>false</WakeToRun>\r\n" +
                                "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\r\n" +
                                "    <Priority>5</Priority>\r\n" +
                                "    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>\r\n" +
                                "  </Settings>\r\n" +
                                "  <Actions Context=\"Author\">\r\n" +
                                "    <Exec>\r\n" +
                                "      <Command>" + escExe + "</Command>\r\n" +
                                "      <Arguments>--boot-agent</Arguments>\r\n" +
                                "      <WorkingDirectory>" + escDir + "</WorkingDirectory>\r\n" +
                                "    </Exec>\r\n" +
                                "  </Actions>\r\n" +
                                "</Task>";
                            string tmpBootXml = Path.Combine(Path.GetTempPath(), "cc_boot_" + Guid.NewGuid().ToString("N") + ".xml");
                            try
                            {
                                File.WriteAllText(tmpBootXml, bootXml, Encoding.Unicode);
                                RunHidden("schtasks.exe", "/Create /TN \"ClassCastProStudentBoot\" /XML \"" + tmpBootXml + "\" /F");
                            }
                            finally
                            {
                                try { if (File.Exists(tmpBootXml)) File.Delete(tmpBootXml); } catch { }
                            }
                        }
                    }
                    return;
                }
                catch { }
                finally
                {
                    try { if (File.Exists(tmpXml)) File.Delete(tmpXml); } catch { }
                }
            }

            // Non-admin fallback: Startup folder .lnk shortcut
            string fallbackLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Startup), TaskName + ".lnk");
            CreateShortcut(fallbackLnk, exePath, workDir, RoleTitle);
        }

        public static void RegisterUninstaller(string installDir, string mainExe, string uninstallerExe)
        {
            try
            {
                RegistryKey root = IsAdmin() ? Registry.LocalMachine : Registry.CurrentUser;
                using (RegistryKey uk = root.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\" + UninstallKeyName))
                {
                    if (uk != null)
                    {
                        uk.SetValue("DisplayName", RoleTitle);
                        uk.SetValue("DisplayVersion", "7.54.0.0");
                        uk.SetValue("Publisher", "ClassCast Classroom Systems");
                        uk.SetValue("DisplayIcon", mainExe);
                        uk.SetValue("InstallLocation", installDir);
                        uk.SetValue("UninstallString", "\"" + uninstallerExe + "\" --uninstall");
                        uk.SetValue("NoModify", 1, RegistryValueKind.DWord);
                        uk.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                    }
                }
            }
            catch { }
        }

        public static string SanitizeInstallDir(string rawDir)
        {
            string d = (rawDir ?? "").Trim();
            if (string.IsNullOrEmpty(d))
                return DefaultInstallDir(IsAdmin());
            string full = Path.GetFullPath(d).TrimEnd('\\');
            // Always enforce an isolated ClassCastPro\<Role> subfolder so files can never mix into Desktop, D:\, Program Files, etc.
            string leaf = Path.GetFileName(full) ?? "";
            string parentLeaf = Path.GetFileName(Path.GetDirectoryName(full) ?? "") ?? "";
            bool alreadyIsolated =
                full.IndexOf("ClassCastPro", StringComparison.OrdinalIgnoreCase) >= 0 ||
                leaf.Equals("ClassCastStudent", StringComparison.OrdinalIgnoreCase) ||
                leaf.Equals("ClassCastTeacher", StringComparison.OrdinalIgnoreCase) ||
                (parentLeaf.Equals("ClassCastPro", StringComparison.OrdinalIgnoreCase) && leaf.Equals(SubFolder, StringComparison.OrdinalIgnoreCase));
            if (!alreadyIsolated)
            {
                full = Path.Combine(full, "ClassCastPro", SubFolder);
            }
            return full;
        }

        public static void PerformInstall(string installDir, bool autoStart, bool createShortcuts, bool firewall, Action<int, string> onProgress)
        {
            installDir = SanitizeInstallDir(installDir);
            if (onProgress != null) onProgress(5, "正在停止旧版运行进程...");
            StopRunningProcesses(installDir);

            Directory.CreateDirectory(installDir);
            var installedFiles = new System.Collections.Generic.List<string>();

            if (onProgress != null) onProgress(15, "正在释放应用程序组件...");
            Assembly asm = Assembly.GetExecutingAssembly();
            using (Stream res = asm.GetManifestResourceStream("ClassCastSetup.payload.zip"))
            {
                if (res == null) throw new Exception("安装包内未找到 payload.zip 资源！");
                using (ZipArchive za = new ZipArchive(res, ZipArchiveMode.Read))
                {
                    int total = Math.Max(1, za.Entries.Count);
                    int idx = 0;
                    string rootFull = Path.GetFullPath(installDir);
                    foreach (ZipArchiveEntry entry in za.Entries)
                    {
                        idx++;
                        string fullPath = Path.GetFullPath(Path.Combine(installDir, entry.FullName));
                        if (!fullPath.StartsWith(rootFull, StringComparison.OrdinalIgnoreCase))
                            continue;
                        if (string.IsNullOrEmpty(entry.Name))
                        {
                            Directory.CreateDirectory(fullPath);
                            continue;
                        }
                        Directory.CreateDirectory(Path.GetDirectoryName(fullPath));
                        for (int attempt = 0; attempt < 6; attempt++)
                        {
                            try
                            {
                                entry.ExtractToFile(fullPath, true);
                                break;
                            }
                            catch (IOException)
                            {
                                if (attempt >= 5) throw;
                                Thread.Sleep(350);
                            }
                            catch (UnauthorizedAccessException)
                            {
                                if (attempt >= 5) throw;
                                Thread.Sleep(350);
                            }
                        }
                        installedFiles.Add(entry.FullName.Replace('/', '\\'));
                        if (onProgress != null && (idx % 10 == 0 || idx == total))
                        {
                            int pct = 15 + (int)(idx * 65.0 / total);
                            onProgress(pct, "正在安装文件 (" + idx + "/" + total + ")...");
                        }
                    }
                }
            }

            try
            {
                string manifestPath = Path.Combine(installDir, "install_manifest.txt");
                File.WriteAllLines(manifestPath, installedFiles.ToArray(), Encoding.UTF8);
            }
            catch { }

            string mainExe = Path.Combine(installDir, ExeName);
            string uninstExe = Path.Combine(installDir, "uninstall.exe");

            if (firewall)
            {
                if (onProgress != null) onProgress(83, "正在配置 Windows 防火墙局域网端口...");
                ConfigureFirewall();
            }

            if (autoStart || !IsTeacher)
            {
                if (onProgress != null) onProgress(88, "正在配置 Windows 计划任务开机自启与底层守护...");
                RegisterAutoStart(mainExe, installDir);
            }

            if (createShortcuts)
            {
                if (onProgress != null) onProgress(93, "正在创建开始菜单与桌面快捷方式...");
                string smRoot = IsAdmin()
                    ? Environment.GetFolderPath(Environment.SpecialFolder.CommonPrograms)
                    : Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                string smFolder = Path.Combine(smRoot, "ClassCast Pro");
                CreateShortcut(Path.Combine(smFolder, ShortcutName + ".lnk"), mainExe, installDir, RoleTitle);
                CreateShortcut(Path.Combine(smFolder, "卸载 " + ShortcutName + ".lnk"), uninstExe, installDir, "卸载 " + RoleTitle);

                if (IsTeacher)
                {
                    string desk = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                    CreateShortcut(Path.Combine(desk, ShortcutName + ".lnk"), mainExe, installDir, RoleTitle);
                }
            }

            if (!IsTeacher)
            {
                // Clean up legacy temporary C:\Users\Public\ClassCastStudent folder if migrating to new install dir
                string legacyDir = @"C:\Users\Public\ClassCastStudent";
                if (!string.Equals(Path.GetFullPath(installDir).TrimEnd('\\'), legacyDir, StringComparison.OrdinalIgnoreCase) && Directory.Exists(legacyDir))
                {
                    try { Directory.Delete(legacyDir, true); } catch { }
                }
            }

            RegisterUninstaller(installDir, mainExe, uninstExe);
            if (!IsTeacher) SetMaintenanceFlag(false);
            if (onProgress != null) onProgress(100, "安装完成！");
        }

        public static void PerformUninstall()
        {
            string dir = Path.GetDirectoryName(Application.ExecutablePath);
            StopRunningProcesses(dir);
            RunHidden("schtasks.exe", "/Delete /TN \"" + TaskName + "\" /F");
            if (!IsTeacher)
            {
                RunHidden("schtasks.exe", "/Delete /TN \"ClassCastProStudentBoot\" /F");
                // Clean up any synced Student local scheduled power tasks (ClassCastProPower_*)
                RunHidden("powershell.exe", "-NoProfile -NonInteractive -Command \"Get-ScheduledTask -TaskName 'ClassCastProPower_*' -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false -ErrorAction SilentlyContinue\"");
                SetMaintenanceFlag(true);
            }
            try
            {
                string stLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Startup), TaskName + ".lnk");
                if (File.Exists(stLnk)) File.Delete(stLnk);
                string deskLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), ShortcutName + ".lnk");
                if (File.Exists(deskLnk)) File.Delete(deskLnk);
                foreach (Environment.SpecialFolder sf in new[] { Environment.SpecialFolder.CommonPrograms, Environment.SpecialFolder.Programs })
                {
                    string sm = Path.Combine(Environment.GetFolderPath(sf), "ClassCast Pro", ShortcutName + ".lnk");
                    if (File.Exists(sm)) File.Delete(sm);
                    string smu = Path.Combine(Environment.GetFolderPath(sf), "ClassCast Pro", "卸载 " + ShortcutName + ".lnk");
                    if (File.Exists(smu)) File.Delete(smu);
                }
            }
            catch { }

            try
            {
                Registry.LocalMachine.DeleteSubKeyTree(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\" + UninstallKeyName, false);
            }
            catch { }
            try
            {
                Registry.CurrentUser.DeleteSubKeyTree(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\" + UninstallKeyName, false);
            }
            catch { }

            // SAFE WHITELIST-ONLY UNINSTALL:
            // NEVER run `rmdir /s /q` on the install directory! Delete ONLY files known to belong to ClassCast Pro.
            string dirFull = Path.GetFullPath(dir).TrimEnd('\\');
            string selfExe = Path.GetFullPath(Application.ExecutablePath);
            string manifestPath = Path.Combine(dirFull, "install_manifest.txt");
            var touchedDirs = new System.Collections.Generic.HashSet<string>(StringComparer.OrdinalIgnoreCase);

            if (File.Exists(manifestPath))
            {
                try
                {
                    foreach (string rel in File.ReadAllLines(manifestPath, Encoding.UTF8))
                    {
                        string clean = (rel ?? "").Trim();
                        if (string.IsNullOrEmpty(clean) || clean.Contains("..")) continue;
                        string fp = Path.GetFullPath(Path.Combine(dirFull, clean));
                        if (!fp.StartsWith(dirFull + "\\", StringComparison.OrdinalIgnoreCase)) continue;
                        if (string.Equals(fp, selfExe, StringComparison.OrdinalIgnoreCase)) continue;
                        try
                        {
                            if (File.Exists(fp)) File.Delete(fp);
                        }
                        catch { }
                        string cur = Path.GetDirectoryName(fp);
                        while (!string.IsNullOrEmpty(cur) && cur.Length > dirFull.Length && cur.StartsWith(dirFull + "\\", StringComparison.OrdinalIgnoreCase))
                        {
                            touchedDirs.Add(cur);
                            cur = Path.GetDirectoryName(cur);
                        }
                    }
                    try { File.Delete(manifestPath); } catch { }
                }
                catch { }
            }
            else
            {
                // Fallback when manifest is absent: delete ONLY our exact known executable & isolated runtime subfolders
                string ownExe = Path.Combine(dirFull, ExeName);
                bool hasOwnExe = File.Exists(ownExe);
                try { if (hasOwnExe) File.Delete(ownExe); } catch { }
                if (hasOwnExe && dirFull.IndexOf("ClassCast", StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    foreach (string sub in new[] { "_internal", "bin", "mpv", "assets", "mpv_free", "mpv_locked" })
                    {
                        string sp = Path.Combine(dirFull, sub);
                        if (Directory.Exists(sp))
                        {
                            try { Directory.Delete(sp, true); } catch { }
                        }
                    }
                }
            }

            // Remove empty subdirectories deepest-first (non-recursive!)
            var sortedDirs = new System.Collections.Generic.List<string>(touchedDirs);
            sortedDirs.Sort((a, b) => b.Length.CompareTo(a.Length));
            foreach (string sd in sortedDirs)
            {
                try { if (Directory.Exists(sd)) Directory.Delete(sd, false); } catch { }
            }

            // Self-delete ONLY uninstall.exe, then attempt NON-RECURSIVE `rmdir` (only succeeds if dir is 100% empty!)
            string cmdArgs = "/c ping 127.0.0.1 -n 3 >nul & del /f /q \"" + selfExe + "\"";
            if (dirFull.IndexOf("ClassCast", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                cmdArgs += " & rmdir \"" + dirFull + "\" 2>nul";
            }
            ProcessStartInfo psi = new ProcessStartInfo("cmd.exe", cmdArgs);
            psi.CreateNoWindow = true;
            psi.UseShellExecute = false;
            Process.Start(psi);
        }

        public static void LaunchInstalledApp(string installDir)
        {
            string mainExe = Path.Combine(installDir, ExeName);
            if (!File.Exists(mainExe)) return;
            ProcessStartInfo psi = new ProcessStartInfo(mainExe);
            psi.WorkingDirectory = installDir;
            psi.UseShellExecute = true;
            Process.Start(psi);
        }
    }

    class SetupForm : Form
    {
        TextBox txtDir;
        CheckBox chkAuto;
        CheckBox chkLinks;
        CheckBox chkFw;
        ProgressBar prog;
        Label lblStatus;
        Button btnInstall;

        public SetupForm()
        {
            Text = InstallerCore.RoleTitle + " 安装向导";
            Size = new Size(560, 400);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(15, 23, 42);
            ForeColor = Color.FromArgb(241, 245, 249);
            Font = new Font("Microsoft YaHei UI", 9.5f);

            Label lblHeader = new Label();
            lblHeader.Text = InstallerCore.RoleTitle;
            lblHeader.Font = new Font("Microsoft YaHei UI", 15f, FontStyle.Bold);
            lblHeader.ForeColor = Color.FromArgb(56, 189, 248);
            lblHeader.Location = new Point(24, 18);
            lblHeader.AutoSize = true;
            Controls.Add(lblHeader);

            Label lblSub = new Label();
            lblSub.Text = InstallerCore.IsAdmin()
                ? "当前已获管理员权限：将安装到标准 Program Files 目录并配置最高权限计划任务自启"
                : "当前为标准权限：建议右键以管理员身份运行，否则老师远程无法操控软件安装界面";
            lblSub.ForeColor = InstallerCore.IsAdmin() ? Color.FromArgb(148, 163, 184) : Color.FromArgb(251, 191, 36);
            lblSub.Location = new Point(26, 52);
            lblSub.AutoSize = true;
            Controls.Add(lblSub);

            Label lblDir = new Label { Text = "安装位置：", Location = new Point(26, 92), AutoSize = true };
            Controls.Add(lblDir);

            txtDir = new TextBox();
            txtDir.Text = InstallerCore.DefaultInstallDir(InstallerCore.IsAdmin());
            txtDir.Location = new Point(26, 118);
            txtDir.Size = new Size(410, 28);
            txtDir.BackColor = Color.FromArgb(30, 41, 59);
            txtDir.ForeColor = Color.White;
            Controls.Add(txtDir);

            Button btnBrowse = new Button { Text = "浏览...", Location = new Point(446, 116), Size = new Size(76, 29) };
            btnBrowse.BackColor = Color.FromArgb(51, 65, 85);
            btnBrowse.FlatStyle = FlatStyle.Flat;
            btnBrowse.Click += (s, e) =>
            {
                using (FolderBrowserDialog fbd = new FolderBrowserDialog())
                {
                    fbd.SelectedPath = txtDir.Text;
                    if (fbd.ShowDialog() == DialogResult.OK) txtDir.Text = fbd.SelectedPath;
                }
            };
            Controls.Add(btnBrowse);

            chkAuto = new CheckBox
            {
                Text = "开机自动启动（Windows 官方计划任务 · 最高管理员权限 · 免 UAC 弹窗）",
                Checked = !InstallerCore.IsTeacher,
                Location = new Point(26, 162),
                AutoSize = true
            };
            Controls.Add(chkAuto);

            chkLinks = new CheckBox
            {
                Text = InstallerCore.IsTeacher ? "创建桌面与开始菜单快捷方式" : "创建开始菜单程序组与卸载项",
                Checked = true,
                Location = new Point(26, 192),
                AutoSize = true
            };
            Controls.Add(chkLinks);

            chkFw = new CheckBox
            {
                Text = "自动在 Windows 防火墙放行局域网教学高清投屏与远程协助端口",
                Checked = true,
                Location = new Point(26, 222),
                AutoSize = true
            };
            Controls.Add(chkFw);

            lblStatus = new Label { Text = "准备就绪", Location = new Point(26, 262), Size = new Size(496, 22), ForeColor = Color.FromArgb(74, 222, 128) };
            Controls.Add(lblStatus);

            prog = new ProgressBar { Location = new Point(26, 288), Size = new Size(496, 18), Minimum = 0, Maximum = 100 };
            Controls.Add(prog);

            btnInstall = new Button
            {
                Text = "🚀 立即安装",
                Location = new Point(382, 318),
                Size = new Size(140, 36),
                BackColor = Color.FromArgb(37, 99, 235),
                ForeColor = Color.White,
                FlatStyle = FlatStyle.Flat
            };
            btnInstall.Font = new Font("Microsoft YaHei UI", 10f, FontStyle.Bold);
            btnInstall.Click += OnInstallClick;
            Controls.Add(btnInstall);
        }

        void OnInstallClick(object sender, EventArgs e)
        {
            string targetDir = InstallerCore.SanitizeInstallDir(txtDir.Text.Trim());
            txtDir.Text = targetDir;
            bool auto = chkAuto.Checked;
            bool links = chkLinks.Checked;
            bool fw = chkFw.Checked;
            btnInstall.Enabled = false;
            txtDir.Enabled = false;

            ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    InstallerCore.PerformInstall(targetDir, auto, links, fw, (pct, msg) =>
                    {
                        BeginInvoke((Action)(() =>
                        {
                            prog.Value = Math.Min(100, Math.Max(0, pct));
                            lblStatus.Text = msg;
                        }));
                    });
                    BeginInvoke((Action)(() =>
                    {
                        DialogResult dr = MessageBox.Show(
                            this,
                            InstallerCore.RoleTitle + " 已安装完成！\n\n是否立即启动程序？",
                            "安装成功",
                            MessageBoxButtons.YesNo,
                            MessageBoxIcon.Information
                        );
                        if (dr == DialogResult.Yes)
                        {
                            InstallerCore.LaunchInstalledApp(targetDir);
                        }
                        Close();
                    }));
                }
                catch (Exception ex)
                {
                    BeginInvoke((Action)(() =>
                    {
                        MessageBox.Show(this, "安装失败：\n" + ex.Message, "错误", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        btnInstall.Enabled = true;
                        txtDir.Enabled = true;
                    }));
                }
            });
        }
    }

    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            InstallerCore.SetProcessDPIAware();
            bool silent = false;
            bool uninstall = false;
#if UNINSTALL_ONLY
            uninstall = true;
#endif
            bool elevatedRetry = false;
            string customDir = null;

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i] ?? "";
                if (a.Equals("--silent", StringComparison.OrdinalIgnoreCase) || a.Equals("/S", StringComparison.OrdinalIgnoreCase))
                    silent = true;
                else if (a.Equals("--uninstall", StringComparison.OrdinalIgnoreCase))
                    uninstall = true;
                else if (a.Equals("--elevated", StringComparison.OrdinalIgnoreCase))
                    elevatedRetry = true;
                else if (a.StartsWith("--dir=", StringComparison.OrdinalIgnoreCase))
                    customDir = a.Substring(6).Trim('"');
            }

            if (uninstall)
            {
                if (!InstallerCore.IsAdmin() && !elevatedRetry && !silent)
                {
                    try
                    {
                        ProcessStartInfo psi = new ProcessStartInfo(Application.ExecutablePath, "--uninstall --elevated");
                        psi.Verb = "runas";
                        psi.UseShellExecute = true;
                        Process.Start(psi);
                        return 0;
                    }
                    catch { }
                }
                if (!silent)
                {
                    DialogResult r = MessageBox.Show(
                        "确定要完全卸载 " + InstallerCore.RoleTitle + " 及其开机启动任务吗？",
                        "卸载确认",
                        MessageBoxButtons.YesNo,
                        MessageBoxIcon.Question
                    );
                    if (r != DialogResult.Yes) return 0;
                }
                InstallerCore.PerformUninstall();
                return 0;
            }

            if (silent)
            {
                try
                {
                    string dir = InstallerCore.SanitizeInstallDir(!string.IsNullOrEmpty(customDir) ? customDir : InstallerCore.DefaultInstallDir(InstallerCore.IsAdmin()));
                    bool auto = !InstallerCore.IsTeacher;
                    InstallerCore.PerformInstall(dir, auto, true, true, null);
                    if (!InstallerCore.IsTeacher)
                    {
                        InstallerCore.LaunchInstalledApp(dir);
                    }
                    return 0;
                }
                catch (Exception ex)
                {
                    try
                    {
                        string logPath = Path.Combine(Path.GetTempPath(), "ClassCastSetup_error.log");
                        File.AppendAllText(logPath, DateTime.Now.ToString("s") + " " + ex.ToString() + "\r\n", Encoding.UTF8);
                    }
                    catch { }
                    return 1;
                }
            }

            // Interactive GUI install: request UAC elevation once so Program Files + HighestAvailable Task work seamlessly
            if (!InstallerCore.IsAdmin() && !elevatedRetry)
            {
                try
                {
                    ProcessStartInfo psi = new ProcessStartInfo(Application.ExecutablePath, "--elevated");
                    psi.Verb = "runas";
                    psi.UseShellExecute = true;
                    Process.Start(psi);
                    return 0;
                }
                catch
                {
                    // User declined UAC -> fall through to standard user install in LocalAppData
                }
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new SetupForm());
            return 0;
        }
    }
}
