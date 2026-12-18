// SPDX-License-Identifier: AGPL-3.0-or-later
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;
using System.Runtime.InteropServices;

[assembly: AssemblyTitle("AstrBot Desktop")]
[assembly: AssemblyDescription("AstrBot 桌面版 · 本地管理与运行")]
[assembly: AssemblyCompany("AstrBot Desktop Community Build")]
[assembly: AssemblyProduct("AstrBot Desktop")]
[assembly: AssemblyVersion("1.0.2.0")]
[assembly: AssemblyFileVersion("1.0.2.0")]

namespace AstrBotDesktop {
    internal static class Program {
        public static readonly string AppDir = AppDomain.CurrentDomain.BaseDirectory;
        public static readonly string DefaultHome = Path.Combine(Environment.GetFolderPath(
            Environment.SpecialFolder.LocalApplicationData), "AstrBotDesktop");
        public static readonly string Home = Path.GetFullPath(
            Environment.GetEnvironmentVariable("ASTRBOT_DESKTOP_HOME") ?? DefaultHome).TrimEnd('\\');
        public static readonly bool TestProfile = !String.Equals(Home, DefaultHome, StringComparison.OrdinalIgnoreCase);
        public static readonly string Engine = Path.Combine(AppDir, "runtime", "python.exe");
        public static readonly string Data = Path.Combine(Home, "data");
        public static readonly string Config = Path.Combine(Data, "cmd_config.json");
        public static readonly string Journal = Path.Combine(Home, "desktop.log");
        public static readonly int Port = GetPort();
        public const string Title = "AstrBot 桌面版";
        public const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        public const string RunName = "AstrBotDesktop";
        public static EventWaitHandle Restore, Quit, Restart;

        static int GetPort() {
            int result;
            if (TestProfile && Int32.TryParse(Environment.GetEnvironmentVariable("ASTRBOT_DESKTOP_PORT"), out result)
                && result >= 1024 && result <= 65535) return result;
            return 6185;
        }
        public static void Note(string message) {
            try {
                if (File.Exists(Journal) && new FileInfo(Journal).Length > 512 * 1024)
                    File.Copy(Journal, Journal + ".previous", true);
                bool reset = File.Exists(Journal) && new FileInfo(Journal).Length > 512 * 1024;
                using (var file = new StreamWriter(Journal, !reset, Encoding.UTF8))
                    file.WriteLine(DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "  " + message);
            } catch (IOException) {} catch (UnauthorizedAccessException) {}
        }

        public static bool StartupEnabled() {
            using (var key = Registry.CurrentUser.OpenSubKey(RunKey))
                return key != null && StartupCommand() == key.GetValue(RunName) as string;
        }
        public static string StartupCommand() { return "\"" + Application.ExecutablePath + "\" --tray"; }
        public static void SetStartup(bool enable) {
            if (TestProfile) return;
            using (var key = Registry.CurrentUser.CreateSubKey(RunKey)) {
                if (enable) key.SetValue(RunName, StartupCommand(), RegistryValueKind.String);
                else if (key.GetValue(RunName) as string == StartupCommand()) key.DeleteValue(RunName, false);
            }
        }

        [STAThread]
        public static int Main(string[] args) {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            string id;
            using (var sha = SHA256.Create())
                id = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(Home.ToUpperInvariant())), 0, 12);
            string prefix = @"Local\AstrBotDesktop-" + id;
            bool fresh;
            bool quit = args.Contains("--exit"), restart = args.Contains("--restart");
            using (var mutex = new Mutex(true, prefix, out fresh))
            using (Restore = new EventWaitHandle(false, EventResetMode.AutoReset, prefix + "-restore"))
            using (Quit = new EventWaitHandle(false, EventResetMode.AutoReset, prefix + "-quit"))
            using (Restart = new EventWaitHandle(false, EventResetMode.AutoReset, prefix + "-restart")) {
                if (!fresh) {
                    if (quit) {
                        Quit.Set();
                        try { return mutex.WaitOne(35000) ? 0 : 2; }
                        catch (AbandonedMutexException) { return 0; }
                    }
                    if (restart) Restart.Set();
                    else if (!args.Contains("--tray")) Restore.Set();
                    return 0;
                }
                if (quit || restart) return 0;
                try {
                    Directory.CreateDirectory(Home);
                    using (var running = new Mutex(false, TestProfile ? prefix + "-test" : @"Local\AstrBotDesktopRunning"))
                    // The file lock extends single-instance protection across Windows sessions.
                    using (var profileLock = new FileStream(Path.Combine(Home, "desktop.lock"),
                            FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None))
                    using (var form = new MainWindow(args.Contains("--tray") && File.Exists(Config))) {
                        Application.Run(form);
                    }
                } catch (Exception ex) {
                    Note("WINDOW_ERROR " + ex.GetType().Name);
                    MessageBox.Show("无法打开桌面窗口。请确认没有其他会话正在运行，并检查安装文件和数据目录权限。\n\n"
                        + ex.GetType().Name, Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return 1;
                } finally {
                    mutex.ReleaseMutex();
                }
            }
            return 0;
        }
    }

    internal sealed partial class MainWindow : Form {
        private static class NativeWindowRecovery {
            internal const int ShowWithoutActivation = 8, Restore = 9;
            [DllImport("user32.dll")]
            internal static extern bool IsWindowVisible(IntPtr handle);
            [DllImport("user32.dll")]
            internal static extern bool IsIconic(IntPtr handle);
            [DllImport("user32.dll")]
            internal static extern bool ShowWindow(IntPtr handle, int command);
            [DllImport("user32.dll")]
            internal static extern bool SetForegroundWindow(IntPtr handle);
        }
        private Process child;
        private bool quitting, stopping, copying, closed, running, inTray;
        private bool retryAfterStop, wasStartup, busyPort;
        private int startsFailed, pluginCount, failureCount, qqOnline, qqCount;
        private DateTime startedAt, stopDeadline, retryAt = DateTime.MaxValue;
        private DateTime heartbeat;
        private bool delayed;
        private string lastError = "";
        private DateTime nextWindowRecovery = DateTime.MinValue;
        private readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
        private readonly string address = "http://127.0.0.1:" + Program.Port.ToString();
        private readonly NotifyIcon tray = new NotifyIcon();
        private bool closeTipShown;
        private bool shouldExport;
        private string transferFolder;

        public MainWindow(bool minimized) {
            inTray = minimized;
            if (Environment.GetCommandLineArgs().Contains("--check-input"))
                checkUntil = DateTime.UtcNow.AddMinutes(10);
            BuildWindow();
            tray.Icon = Icon;
            tray.Text = Program.Title;
            tray.ContextMenuStrip = MakeMenu(true);
            tray.DoubleClick += delegate { ShowWindow(); };
            tray.Visible = true;
            timer.Interval = 300;
            timer.Tick += Tick;
            FormClosing += ClosingWindow;
            Shown += delegate {
                if (inTray) { Hide(); ShowInTaskbar = true; }
                timer.Start();
                StartEngine(null);
            };
            if (inTray) { ShowInTaskbar = false; WindowState = FormWindowState.Minimized; }
            Activated += delegate { RestoreWebFocus(); };
            ResizeEnd += delegate { RestoreWebFocus(); };
            SizeChanged += delegate {
                if (WindowState != FormWindowState.Minimized) RestoreWebFocus();
            };
        }

        private void ShowWindow() { ShowWindow(false); }
        private void ShowWindow(bool navigate) {
            if (closed || quitting || IsDisposed || Disposing) return;
            inTray = false;
            RecoverWindowSurface(true);
            if (running) { OpenWeb(navigate); RestoreWebFocus(); }
            Program.Note(WindowMissing() ? "SHOW_WINDOW_HIDDEN" : "SHOW_WINDOW");
        }

        private bool WindowMissing() {
            return !Visible || !IsHandleCreated || !NativeWindowRecovery.IsWindowVisible(Handle);
        }
        // WinForms can report Visible even when the first native show was suppressed.
        // Run synchronously on the UI thread so a delayed restore cannot undo a tray close.
        private void RecoverWindowSurface(bool foreground) {
            if (closed || quitting || inTray || IsDisposed || Disposing) return;
            ShowInTaskbar = true;
            if (!Visible) Show();
            var handle = Handle;
            if (foreground && (WindowState == FormWindowState.Minimized || NativeWindowRecovery.IsIconic(handle)))
                NativeWindowRecovery.ShowWindow(handle, NativeWindowRecovery.Restore);
            if (!NativeWindowRecovery.IsWindowVisible(handle))
                NativeWindowRecovery.ShowWindow(handle, NativeWindowRecovery.ShowWithoutActivation);
            if (WindowState == FormWindowState.Normal) {
                var screen = Screen.FromRectangle(Bounds).WorkingArea;
                var title = Rectangle.Intersect(new Rectangle(Left, Top, Width, SystemInformation.CaptionHeight), screen);
                if (screen.Width > 0 && screen.Height > 0 && (title.Width < S(64) || title.Height < S(8))) {
                    int w = Math.Min(Width, screen.Width), h = Math.Min(Height, screen.Height);
                    SetBounds(screen.Left + (screen.Width - w) / 2, screen.Top + (screen.Height - h) / 2, w, h);
                    Program.Note("WINDOW_RECENTERED");
                }
            }
            if (!foreground) return;
            Activate();
            BringToFront();
            NativeWindowRecovery.SetForegroundWindow(handle);
        }
        private void MinimizeToTray() {
            inTray = true;
            if (web != null && !web.IsDisposed) web.Visible = false;
            Hide();
            Program.Note("TO_TRAY");
            if (!closeTipShown) {
                closeTipShown = true;
                tray.ShowBalloonTip(2400, Program.Title, "窗口已收起。双击托盘图标恢复，右键可退出程序。", ToolTipIcon.Info);
            }
        }
        private void ClosingWindow(object sender, FormClosingEventArgs args) {
            if (closed) return;
            if (args.CloseReason == CloseReason.UserClosing) {
                args.Cancel = true;
                if (!quitting) MinimizeToTray();
                return;
            }
            quitting = true;
            if (child != null && !child.HasExited) {
                SendStop();
                try { child.WaitForExit(6500); } catch (InvalidOperationException) {}
            }
            CleanUp();
        }
        private void ExitDesktop() {
            if (copying || quitting) return;
            quitting = true;
            shouldExport = retryAfterStop = false;
            if (child != null) StopEngine(false);
            else Finish();
        }
        private void CleanUp() {
            timer.Stop();
            tray.Visible = false;
            tray.Dispose();
            closed = true;
            DisposeWeb();
            Program.Note("DESKTOP_EXIT");
        }
        private void Finish() { CleanUp(); Close(); }

        private ProcessStartInfo ChildInfo(string script) {
            var info = new ProcessStartInfo(Program.Engine,
                "-I -B -X utf8 -u \"" + Path.Combine(Program.AppDir, script) + "\"");
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.WorkingDirectory = Program.Home;
            info.RedirectStandardInput = info.RedirectStandardOutput = info.RedirectStandardError = true;
            info.StandardOutputEncoding = info.StandardErrorEncoding = new UTF8Encoding(false);
            info.EnvironmentVariables["ASTRBOT_DESKTOP_HOME"] = Program.Home;
            info.EnvironmentVariables["ASTRBOT_DESKTOP_PORT"] = Program.Port.ToString();
            return info;
        }

        private void StartEngine(string initialPassword) {
            if (quitting || child != null || copying) return;
            retryAt = DateTime.MaxValue;
            if (!File.Exists(Program.Config) && initialPassword == null) {
                ShowSetup();
                if (inTray) ShowWindow();
                return;
            }
            lastError = "";
            running = stopping = busyPort = false;
            wasStartup = true;
            pluginCount = failureCount = qqCount = qqOnline = pluginPort = 0;
            startedAt = DateTime.UtcNow;
            Status("启动中", "正在启动 AstrBot", "正在准备本地运行环境和管理界面。", 1);
            action.Visible = false;
            var instance = new Process { StartInfo = ChildInfo("desktop_engine.py") };
            DataReceivedEventHandler output = delegate(object sender, DataReceivedEventArgs args) {
                string line = args.Data;
                if (String.IsNullOrEmpty(line) || closed || IsDisposed) return;
                if (!line.StartsWith("@@ASTRBOT-DESKTOP ", StringComparison.Ordinal)) return;
                try {
                    BeginInvoke((Action)delegate {
                        if (instance == child && !stopping && !quitting)
                            Receive(line.Substring("@@ASTRBOT-DESKTOP ".Length).Split(' '));
                    });
                } catch (InvalidOperationException) {}
            };
            instance.OutputDataReceived += output;
            instance.ErrorDataReceived += output;
            try {
                instance.Start();
                child = instance;
                instance.BeginOutputReadLine();
                instance.BeginErrorReadLine();
                var frame = initialPassword == null ? "START" :
                    "CREATE " + Convert.ToBase64String(Encoding.UTF8.GetBytes(initialPassword));
                // Use ASCII bytes explicitly; StreamWriter's encoding follows the system code page.
                byte[] bytes = Encoding.ASCII.GetBytes(frame + "\n");
                instance.StandardInput.BaseStream.Write(bytes, 0, bytes.Length);
                instance.StandardInput.BaseStream.Flush();
                Array.Clear(bytes, 0, bytes.Length);
                Program.Note("START pid=" + child.Id + " port=" + Program.Port);
            } catch (Exception ex) {
                Program.Note("LAUNCH_ERROR " + ex.GetType().Name);
                if (child != null) { StopEngine(false); return; }
                instance.Dispose();
                Status("启动失败", "运行环境无法打开", "请检查程序目录内的运行文件，或重新运行安装程序。", 3);
            }
            RefreshButtons();
        }

        private void Receive(string[] parts) {
            int pid;
            switch (parts[0]) {
                case "LOADING":
                    if (!running) detail.Text = "正在加载机器人、模型和插件。";
                    break;
                case "READY":
                    if (parts.Length != 2 || !Int32.TryParse(parts[1], out pid) || pid != child.Id) break;
                    running = true;
                    heartbeat = DateTime.UtcNow;
                    delayed = false;
                    wasStartup = false;
                    Program.Note("READY pid=" + pid);
                    Status("运行中", "正在打开管理界面", "本地服务已就绪。", 2);
                    if (!inTray) OpenWeb(true);
                    break;
                case "STATE":
                    if (parts.Length != 6 || !Int32.TryParse(parts[1], out pluginCount)
                        || !Int32.TryParse(parts[5], out pluginPort)
                        || !Int32.TryParse(parts[2], out failureCount) || !Int32.TryParse(parts[3], out qqOnline)
                        || !Int32.TryParse(parts[4], out qqCount)) return;
                    Program.Note(String.Format("STATE plugins={0} failed={1} QQ={2}/{3} console={4}", pluginCount, failureCount, qqOnline, qqCount, pluginPort));
                    RefreshStats();
                    break;
                case "BUSY":
                    busyPort = true;
                    break;
                case "ERROR":
                    if (parts.Length > 1 && parts[1].Length < 64 && parts[1].All(Char.IsLetterOrDigit)) {
                        lastError = parts[1];
                        Program.Note("ERROR " + lastError);
                    }
                    break;
                case "ALIVE":
                    if (running) heartbeat = DateTime.UtcNow;
                    break;
            }
        }
        private void SendStop() {
            try { child.StandardInput.WriteLine("STOP"); child.StandardInput.Close(); } catch (Exception) {}
        }
        private void StopEngine(bool restart) {
            if (copying || stopping) return;
            retryAt = DateTime.MaxValue;
            if (child == null) {
                if (restart && !quitting) StartEngine(null);
                return;
            }
            retryAfterStop = restart && !quitting;
            stopping = true;
            running = false;
            stopDeadline = DateTime.UtcNow.AddSeconds(25);
            Status("停止中", restart ? "正在重启服务" : "正在停止服务", "等待机器人断开连接并保存数据。", 1);
            SendStop();
        }
        private void Tick(object sender, EventArgs args) {
            if (closed) return;
            InputHealthTick();
            if (Program.Quit.WaitOne(0)) { ExitDesktop(); return; }
            if (Program.Restore.WaitOne(0)) ShowWindow();
            if (!inTray && !quitting && running && DateTime.UtcNow >= nextWindowRecovery) {
                nextWindowRecovery = DateTime.UtcNow.AddSeconds(5);
                if (WindowState != FormWindowState.Minimized && WindowMissing()) {
                    RecoverWindowSurface(false);
                    OpenWeb(false);
                    Program.Note(WindowMissing() ? "WINDOW_REPAIR_FAILED" : "WINDOW_SURFACE_REPAIR");
                }
            }
            if (Program.Restart.WaitOne(0) && !copying && !quitting) StopEngine(true);
            if (child == null) {
                if (!quitting && DateTime.UtcNow >= retryAt) StartEngine(null);
                return;
            }
            if (!child.HasExited) {
                bool late = running && (DateTime.UtcNow - heartbeat).TotalSeconds > 35;
                if (running && late != delayed) {
                    delayed = late;
                    stateText.Text = late ? "响应慢" : "运行中";
                    stateText.ForeColor = late ? Color.FromArgb(255,212,138) : Color.FromArgb(105,234,186);
                    badge.Invalidate();
                    Program.Note(late ? "DELAYED" : "RECOVERED");
                    RefreshStats();
                }
                if (stopping && DateTime.UtcNow > stopDeadline) {
                    Program.Note("STOP_TIMEOUT pid=" + child.Id);
                    shouldExport = false;
                    try { child.Kill(); } catch (Exception) {}
                    stopDeadline = DateTime.UtcNow.AddSeconds(10);
                } else if (!stopping && !running && (DateTime.UtcNow - startedAt).TotalSeconds > 60) {
                    detail.Text = "启动时间较长，可能正在安装插件依赖。可在右上角停止服务后重试。";
                } else if (running && (DateTime.UtcNow - startedAt).TotalSeconds > 120) {
                    startsFailed = 0;
                }
                return;
            }
            var exit = child.ExitCode;
            Program.Note("STOP code=" + exit);
            child.Dispose();
            child = null;
            running = false;
            DisposeWeb();
            if (quitting) { Finish(); return; }
            if (stopping) {
                stopping = false;
                if (shouldExport) {
                    shouldExport = false;
                    Transfer(false, transferFolder, retryAfterStop);
                } else if (retryAfterStop) StartEngine(null);
                else Status("已停止", "机器人服务已停止", "点击启动即可恢复本机管理界面与机器人连接。", 0);
                return;
            }
            if (busyPort || exit == 20) {
                Status("端口占用", "已有其他服务正在运行", "本机端口 " + Program.Port + " 已被占用。请先关闭原有实例，避免重复登录。", 3);
            } else if (!wasStartup && ++startsFailed <= 3) {
                retryAt = DateTime.UtcNow.AddSeconds(6 * startsFailed);
                Status("重新连接", "服务意外中断", "稍后将自动重新启动，也可以点击下方按钮立即重试。", 1);
            } else {
                Status("启动失败", "服务未能正常启动", "请检查安装和数据文件，或打开诊断记录。错误代码 " + exit + "  " + lastError, 3);
            }
            if (inTray) tray.ShowBalloonTip(4800, Program.Title, headline.Text, ToolTipIcon.Warning);
        }
    }
}
