// SPDX-License-Identifier: AGPL-3.0-or-later
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace AstrBotDesktop {
    internal sealed partial class MainWindow {
        private int pluginPort;
        private int webGeneration;
        private bool compatibilityMode;
        private DateTime checkUntil, nextInputRead;
        private bool readingInput;
        private string lastInput;
        private string LoginFile { get { return Path.Combine(Program.Data, "plugins", "astrbot_plugin_bililive", "gift_identity.py"); } }
        private bool HasGiftLogin { get { return !Program.TestProfile && File.Exists(LoginFile); } }
        private bool HasLedger { get { return File.Exists(Path.Combine(Program.Data,"plugins","astrbot_plugin_xiaowang_wake","pages","lottery","index.html")); } }

        private void OpenGiftLogin() {
            if (!HasGiftLogin) return;
            try {
                var info = new ProcessStartInfo(Path.Combine(Program.AppDir, "runtime", "pythonw.exe"),
                    "-I -B -X utf8 \"" + LoginFile + "\" --login");
                info.UseShellExecute = false;
                info.WorkingDirectory = Program.Home;
                Process.Start(info).Dispose();
            } catch (Exception) { Alert("未能打开礼物登录，请检查 B 站订阅助手是否安装完整。"); }
        }
        private void RestoreWebFocus() {
            var active = web;
            if (closed || !running || inTray || !Visible || active == null || active.IsDisposed ||
                !active.Visible || !IsHandleCreated || WindowState == FormWindowState.Minimized) return;
            BeginInvoke((Action)delegate {
                if (closed || inTray || !running || active != web || active.IsDisposed ||
                    !active.Visible || !ContainsFocus || (menu != null && menu.Visible)) return;
                if (!active.ContainsFocus && active.CanFocus) active.Focus();
            });
        }
        private void DisposeWeb() {
            webGeneration++;
            openingWeb = false;
            var old = web;
            web = null;
            if (old == null || old.IsDisposed) return;
            host.Controls.Remove(old);
            old.Dispose();
        }
        private void RebuildWeb() {
            if (!running || closed || quitting) return;
            Uri previous = null;
            try { if (web != null && !web.IsDisposed) previous = web.Source; } catch (InvalidOperationException) {}
            nextRoute = Trusted(previous) && previous.Port == Program.Port && previous.Fragment.StartsWith("#/") ?
                "/" + previous.Fragment : "/";
            Program.Note("WEBVIEW_REBUILD");
            compatibilityMode = true;
            DisposeWeb();
            Status("运行中","正在重建管理界面","QQ 和直播监听保持在线。",2);
            if (inTray || !Visible) ShowWindow(); else OpenWeb(true);
        }

        // Optional local diagnosis: event counters only. Never read input values or page contents.
        private async void InputHealthTick() {
            if (closed || inTray || !running || web == null || openingWeb || readingInput ||
                DateTime.UtcNow > checkUntil || DateTime.UtcNow < nextInputRead || !web.Visible) return;
            nextInputRead = DateTime.UtcNow.AddSeconds(2);
            var active = web;
            readingInput = true;
            try {
                if (active.CoreWebView2 == null || !Trusted(active.Source) || active.Source.Port != Program.Port) return;
                const string code = @"(function(){
                    if(!window.__astroDesktopClicks){
                        var n=[0,0,0,0,0,0]; window.__astroDesktopClicks=n;
                        var stop=new AbortController();
                        ['pointerdown','pointerup','mousedown','mouseup','click','pointercancel'].forEach(function(t,i){
                            window.addEventListener(t,function(){n[i]++;},{capture:true,passive:true,signal:stop.signal});
                        });
                        setTimeout(function(){stop.abort();delete window.__astroDesktopClicks;},600000);
                    }
                    return window.__astroDesktopClicks.join(',');
                })()";
                var data = (await active.CoreWebView2.ExecuteScriptAsync(code)).Trim('"');
                if (web == active && !closed && data != lastInput &&
                    System.Text.RegularExpressions.Regex.IsMatch(data, @"^\d{1,8}(,\d{1,8}){5}$")) {
                    Program.Note("WEBVIEW_INPUT_COUNTS " + data);
                    lastInput = data;
                }
            } catch (Exception) {} finally { readingInput = false; }
        }
        private bool Confirm(string question) {
            return MessageBox.Show(this, question, Program.Title, MessageBoxButtons.YesNo,
                MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
        }
        private void Alert(string text) {
            MessageBox.Show(this, text, Program.Title, MessageBoxButtons.OK, MessageBoxIcon.Information);
        }
        private void Launch(string item) {
            try { Process.Start(new ProcessStartInfo(item) { UseShellExecute = true }); }
            catch (Exception ex) { Alert("无法打开指定项目。\n" + ex.GetType().Name); }
        }
        private void Navigate(string route) {
            if (!running) return;
            nextRoute = route;
            if (inTray || WindowMissing() || WindowState == FormWindowState.Minimized) ShowWindow(true);
            else OpenWeb(true);
        }
        private void FillPluginPages(ToolStripMenuItem parent) {
            parent.DropDownItems.Clear();
            parent.Visible = false;
            if (!running) return;
            string folder = Path.Combine(Program.Data, "plugins");
            if (!Directory.Exists(folder)) return;
            try {
                foreach (var path in Directory.GetDirectories(folder)) {
                    string plugin = Path.GetFileName(path);
                    if (!System.Text.RegularExpressions.Regex.IsMatch(plugin, @"^[\w.-]+$")) continue;
                    string pages = Path.Combine(path, "pages");
                    if (!Directory.Exists(pages)) continue;
                    foreach (var page in Directory.GetDirectories(pages)) {
                        string id = Path.GetFileName(page);
                        if (!System.Text.RegularExpressions.Regex.IsMatch(id, @"^[\w.-]+$") ||
                                !File.Exists(Path.Combine(page, "index.html"))) continue;
                        string owner = plugin == "astrbot_plugin_xiaowang_wake" ? "小汪 · " :
                            plugin == "astrbot_plugin_xiaoxing_wake" ? "小星 · " : "";
                        string label = id == "bililive-panel" ? "B 站订阅助手" :
                            id == "lottery" && owner != "" ? owner + "汪汪币账本" :
                            id == "sources" ? owner + "知识溯源" : id == "memes" ? owner + "表情包管理" :
                            plugin.Replace("astrbot_plugin_", "") + "  /  " + id;
                        var route = "/#/plugin-view/" + Uri.EscapeDataString(plugin) + "/" + Uri.EscapeDataString(id);
                        var button = new ToolStripMenuItem(label);
                        button.Click += delegate { Navigate(route); };
                        parent.DropDownItems.Add(button);
                    }
                }
            } catch (IOException) {} catch (UnauthorizedAccessException) {}
            parent.Visible = parent.DropDownItems.Count > 0;
        }
        private bool Trusted(Uri uri) {
            return uri != null && uri.Scheme == "http" && uri.UserInfo.Length == 0
                && ((uri.Host == "127.0.0.1" && uri.Port == Program.Port)
                    || (pluginPort > 0 && uri.Host == "localhost" && uri.Port == pluginPort));
        }
        private void External(Uri uri) {
            if (uri == null || uri.IsLoopback || (uri.Scheme != "https" && uri.Scheme != "http") || uri.UserInfo.Length != 0)
                return;
            BeginInvoke((Action)delegate {
                if (Confirm("是否用系统浏览器打开外部链接？\n\n" + uri.GetLeftPart(UriPartial.Authority)))
                    Launch(uri.AbsoluteUri);
            });
        }
        private void WebError(string info) {
            if (!running) return;
            Program.Note("WEBVIEW_ERROR " + info);
            Status("界面异常", "机器人服务仍在运行", "内嵌界面未能打开。请重试，或运行安装包修复 WebView2 组件。", 3);
        }
        private async void OpenWeb(bool navigate) {
            if (!running || inTray || openingWeb || closed) return;
            openingWeb = true;
            int generation = ++webGeneration;
            try {
                if (web == null || web.CoreWebView2 == null) {
                    if (web != null) web.Dispose();
                    web = new WebView2 { Dock = DockStyle.Fill, Visible = true, TabStop = true,
                        AccessibleName = "AstrBot 管理界面", DefaultBackgroundColor = Pale };
                    var active = web;
                    host.Controls.Add(web);
                    var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(Program.Home, "WebView"), null);
                    if (closed || generation != webGeneration || active != web) return;
                    await active.EnsureCoreWebView2Async(env);
                    if (closed || generation != webGeneration || active != web) return;
                    var view = web.CoreWebView2;
                    if (compatibilityMode) web.AllowExternalDrop = false;
                    web.KeyDown += delegate(object unused, KeyEventArgs key) {
                        if (key.Control && key.Shift && key.KeyCode == Keys.R && active == web) {
                            key.Handled = key.SuppressKeyPress = true;
                            BeginInvoke((Action)RebuildWeb);
                        }
                    };
                    view.Settings.IsStatusBarEnabled = false;
                    view.Settings.IsPasswordAutosaveEnabled = false;
                    view.Settings.IsGeneralAutofillEnabled = false;
                    view.Settings.IsWebMessageEnabled = false;
                    view.Settings.AreHostObjectsAllowed = false;
                    view.Settings.AreDevToolsEnabled = false;
                    view.NavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs args) {
                        Uri uri;
                        if (!Uri.TryCreate(args.Uri, UriKind.Absolute, out uri) || !Trusted(uri) || !running) {
                            args.Cancel = true;
                            if (args.IsUserInitiated && running) External(uri);
                        }
                    };
                    view.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs args) {
                        args.Handled = true;
                        Uri uri;
                        if (!running || !Uri.TryCreate(args.Uri, UriKind.Absolute, out uri)) return;
                        if (Trusted(uri)) { view.Navigate(uri.AbsoluteUri); return; }
                        if (args.IsUserInitiated) External(uri);
                    };
                    view.NavigationCompleted += delegate(object sender, CoreWebView2NavigationCompletedEventArgs args) {
                        if (closed || !running || active != web || active.IsDisposed) return;
                        if (!args.IsSuccess && args.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled)
                            WebError(args.WebErrorStatus.ToString());
                        else if (args.IsSuccess) { Program.Note("WEBVIEW_READY"); RestoreWebFocus(); }
                    };
                    view.ProcessFailed += delegate(object sender, CoreWebView2ProcessFailedEventArgs args) {
                        if (closed || active != web || active.IsDisposed) return;
                        if (args.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited ||
                            args.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessUnresponsive ||
                            args.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited) {
                            WebError(args.ProcessFailedKind.ToString());
                            BeginInvoke((Action)delegate {
                                if (active == web) DisposeWeb();
                            });
                        }
                    };
                    navigate = true;
                }
                if (!running || closed || generation != webGeneration || inTray) return;
                if (navigate || landing.Visible) {
                    string destination = nextRoute == "@proactive" && pluginPort > 0
                        ? "http://localhost:" + pluginPort + "/" : address + (nextRoute == "@proactive" ? "/" : nextRoute);
                    nextRoute = "/";
                    web.CoreWebView2.Navigate(destination);
                }
                stateText.Text = "运行中";
                stateText.ForeColor = Color.FromArgb(105,234,186);
                badge.Invalidate();
                landing.Visible = false;
                web.Visible = true;
                web.BringToFront();
                RestoreWebFocus();
            } catch (Exception ex) { if (!closed && generation == webGeneration) WebError(ex.GetType().Name); }
            finally { if (generation == webGeneration) openingWeb = false; }
        }
        private ToolStripMenuItem Add(ContextMenuStrip list, string text, Action clicked) {
            var item = new ToolStripMenuItem(text);
            item.Click += delegate { clicked(); };
            list.Items.Add(item);
            return item;
        }
        private ContextMenuStrip MakeMenu(bool fromTray) {
            var list = new ContextMenuStrip { Font = Face(14,false), ShowImageMargin = true, Padding = new Padding(3,5,3,5) };
            if (fromTray) Add(list,"显示主窗口", ShowWindow);
            var home = Add(list,"管理首页",delegate { Navigate("/"); });
            if (HasGiftLogin) Add(list,"B 站礼物登录",OpenGiftLogin);
            var pages = new ToolStripMenuItem("插件页面");
            list.Items.Add(pages);
            var log = Add(list,"运行日志",delegate { Navigate("/#/data/logs"); });
            var proactive = Add(list,"主动消息管理",delegate { Navigate("@proactive"); });
            var reload = Add(list,"刷新界面", delegate { if (web != null && web.CoreWebView2 != null) web.Reload(); else Navigate("/"); });
            var rebuild = Add(list,"重建前台（机器人保持在线）",RebuildWeb);
            list.Items.Add(new ToolStripSeparator());
            var startup = Add(list,"开机自启（登录后）", delegate {
                try { Program.SetStartup(!Program.StartupEnabled()); }
                catch (Exception) { Alert("无法保存开机自启设置，请检查当前账号权限。"); }
            });
            var folder = Add(list,"打开数据目录", delegate { Launch(Directory.Exists(Program.Data) ? Program.Data : Program.Home); });
            var backup = Add(list,"备份数据到…", delegate { ChooseFolder(true); });
            Add(list,"桌面诊断记录",delegate { Program.Note("OPEN_LOG"); Launch(Program.Journal); });
            Add(list,"使用说明",delegate { Launch(Path.Combine(Program.AppDir, "使用说明.txt")); });
            list.Items.Add(new ToolStripSeparator());
            var toggle = Add(list,"停止服务",delegate {
                if (child == null) StartEngine(null);
                else if (Confirm("停止服务后所有机器人都会离线，确定继续吗？")) StopEngine(false);
            });
            if (!fromTray) Add(list,"收起到托盘",MinimizeToTray);
            var exit = Add(list,"退出并停止服务",ExitDesktop);
            list.Opening += delegate {
                home.Enabled = log.Enabled = reload.Enabled = rebuild.Enabled = running;
                FillPluginPages(pages);
                proactive.Visible = running && pluginPort > 0;
                startup.Enabled = !Program.TestProfile;
                startup.Checked = !Program.TestProfile && Program.StartupEnabled();
                toggle.Text = child == null ? "启动服务" : "停止服务";
                toggle.Enabled = !stopping && !copying && (child != null || File.Exists(Program.Config));
                backup.Enabled = !stopping && !copying && File.Exists(Program.Config);
                exit.Enabled = !quitting && !copying;
                folder.Enabled = !copying;
            };
            return list;
        }

        private void ChooseFolder(bool export) {
            if (copying || stopping || quitting) return;
            using (var choose = new FolderBrowserDialog()) {
                choose.Description = export ? "选择保存位置。备份将写入新的带日期文件夹。" : "选择已停止的 AstrBot 的 data 文件夹或桌面备份文件夹。";
                choose.ShowNewFolderButton = export;
                if (choose.ShowDialog(this) != DialogResult.OK) return;
                string folder = Path.GetFullPath(choose.SelectedPath);
                if (!Confirm(export ? "服务会短暂停止，完成后自动恢复。备份含账号凭据、聊天记录和插件，请保存在可信位置。\n\n继续备份吗？"
                    : "请确认来源可信且原服务已停止。导入后会运行其中的插件，使用原管理密码，并自动连接机器人。\n\n继续导入吗？")) return;
                if (export && child != null) {
                    transferFolder = folder;
                    shouldExport = true;
                    StopEngine(true);
                } else Transfer(!export, folder, false);
            }
        }
        private async void Transfer(bool importing, string folder, bool resume) {
            copying = true;
            string caption = importing ? "导入" : "备份";
            Status(caption + "中", "正在" + caption + "数据", "复制并校验文件和数据库，请保持程序运行。", 1);
            int result = -1;
            try {
                var info = ChildInfo("profile_transfer.py");
                info.EnvironmentVariables["ASTRBOT_TRANSFER_ACTION"] = importing ? "import" : "export";
                info.EnvironmentVariables["ASTRBOT_TRANSFER_FOLDER"] = folder;
                result = await Task.Run(delegate {
                    using (var proc = Process.Start(info)) {
                        proc.StandardInput.Close();
                        proc.BeginOutputReadLine();
                        proc.BeginErrorReadLine();
                        proc.WaitForExit();
                        return proc.ExitCode;
                    }
                });
            } catch (Exception ex) { Program.Note("TRANSFER_ERROR " + ex.GetType().Name); }
            copying = false;
            Program.Note("TRANSFER code=" + result);
            if (result != 0) {
                string reason = result == 11 ? "请选择包含 cmd_config.json 的 data 文件夹。" :
                    result == 12 ? "目标已包含数据，或源目录与目标重叠。程序没有覆盖原文件。" :
                    result == 13 ? "检测到正在使用的数据库、文件变化或链接。请先关闭来源服务，并移除目录链接。" :
                    "请检查磁盘空间、数据完整性和目录权限。";
                Alert(caption + "未完成。\n" + reason);
            }
            if (resume || importing) StartEngine(null);
            else Status("已停止", "机器人服务已停止", "可点击启动恢复机器人连接。", 0);
            if (!importing && result == 0) Alert("备份已完成并通过校验。\n\n" + folder);
        }
    }
}
