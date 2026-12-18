// SPDX-License-Identifier: AGPL-3.0-or-later
using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Diagnostics;
using System.IO;
using System.Text.RegularExpressions;
using System.Windows.Forms;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Web.WebView2.Core;

namespace AstrBotDesktop {
    internal sealed class SoftButton : Button {
        public Color Surface, Hover, Ink, Border = Color.Transparent;
        public int Radius;
        private bool over;
        public SoftButton() {
            FlatStyle = FlatStyle.Flat;
            FlatAppearance.BorderSize = 0;
            DoubleBuffered = true;
            Cursor = Cursors.Hand;
            UseVisualStyleBackColor = false;
        }
        protected override void OnMouseEnter(EventArgs e) { over = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { over = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnPaint(PaintEventArgs e) {
            var g = e.Graphics;
            g.Clear(Parent.BackColor);
            g.SmoothingMode = SmoothingMode.AntiAlias;
            int d = Radius * 2, w = Width - 1, h = Height - 1;
            using (var p = new GraphicsPath()) {
                p.AddArc(0,0,d,d,180,90); p.AddArc(w-d,0,d,d,270,90);
                p.AddArc(w-d,h-d,d,d,0,90); p.AddArc(0,h-d,d,d,90,90);
                p.CloseFigure();
                using (var b = new SolidBrush(over && Enabled ? Hover : Surface)) g.FillPath(b, p);
                using (var pen = new Pen(Focused && ShowFocusCues ? Color.DeepSkyBlue : Border)) g.DrawPath(pen, p);
            }
            TextRenderer.DrawText(g, Text, Font, ClientRectangle,
                Enabled ? Ink : Color.FromArgb(117,133,154),
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding);
        }
    }

    internal sealed partial class MainWindow {
        static Color Navy = Color.FromArgb(21, 33, 56);
        static Color Pale = Color.FromArgb(242, 246, 251);
        static Color Accent = Color.FromArgb(43, 94, 216);
        static Color Muted = Color.FromArgb(87, 106, 133);
        static Color Ice = Color.FromArgb(222,233,253);
        private float scale;
        private Panel bar, host, landing, center, badge;
        private Label stateText, stats, headline, detail, errorText;
        private SoftButton bots, market, power, more, action, import, retryWeb, repairUi, giftLogin, ledger;
        private TextBox initial, repeat;
        private PictureBox mark;
        private Image logo;
        private WebView2 web;
        private ContextMenuStrip menu;
        private bool openingWeb;
        private string nextRoute = "/";
        private readonly ToolTip tip = new ToolTip();
        private int S(int logical) { return (int)Math.Round(logical * scale); }
        private Font Face(int size, bool bold) {
            return new Font("Microsoft YaHei UI", S(size), bold ? FontStyle.Bold : FontStyle.Regular, GraphicsUnit.Pixel);
        }
        private Label Caption(Control parent, string text, int size, Color ink, bool bold) {
            var l = new Label { Text = text, ForeColor = ink, AutoSize = false, BackColor = Color.Transparent,
                Font = Face(size, bold), TextAlign = ContentAlignment.MiddleLeft, UseMnemonic = false };
            parent.Controls.Add(l);
            return l;
        }
        private SoftButton Btn(Control parent, string label, bool primary, EventHandler click) {
            bool top = parent == bar;
            var b = new SoftButton {
                Text = label, AccessibleName = label, Font = Face(14, primary), BackColor = parent.BackColor,
                Surface = primary ? Accent : (top ? Color.FromArgb(35,51,78) : Color.White),
                Hover = primary ? Color.FromArgb(36,77,188) : (top ? Color.FromArgb(52,71,101) : Pale),
                Ink = primary || top ? Color.White : Navy, Radius = S(8),
                Border = top || primary ? Color.Transparent : Color.FromArgb(207,218,232)
            };
            b.Click += click;
            parent.Controls.Add(b);
            return b;
        }
        private void At(Control c, int x, int y, int w, int h) { c.SetBounds(S(x), S(y), S(w), S(h)); }
        private void BuildWindow() {
            SuspendLayout();
            Text = Program.Title + (Program.TestProfile ? "  ·  测试环境" : "");
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            using (var stream = typeof(Program).Assembly.GetManifestResourceStream("brand.png"))
            using (var original = Image.FromStream(stream)) logo = new Bitmap(original);
            using (var g = CreateGraphics()) scale = g.DpiX / 96f;
            AutoScaleMode = AutoScaleMode.None;
            StartPosition = FormStartPosition.CenterScreen;
            Font = Face(14,false);
            BackColor = Pale;
            var work = Screen.FromControl(this).WorkingArea;
            MinimumSize = new Size(Math.Min(work.Width,S(810)), Math.Min(work.Height,S(550)));
            Size = new Size(Math.Min(S(1392), (int)(work.Width * .94)), Math.Min(S(920), (int)(work.Height * .94)));
            if (work.Width < S(1150) || work.Height < S(750)) WindowState = FormWindowState.Maximized;
            KeyPreview = true;
            KeyDown += delegate(object sender, KeyEventArgs args) {
                if (args.Control && args.Shift && args.KeyCode == Keys.R && running) {
                    RebuildWeb(); args.Handled = args.SuppressKeyPress = true;
                } else if (args.Control && args.KeyCode == Keys.R && running) {
                    if (web != null && web.CoreWebView2 != null) web.Reload();
                    args.Handled = true;
                } else if (args.Control && args.KeyCode == Keys.Home) {
                    Navigate("/"); args.Handled = true;
                }
            };
            bar = new Panel { BackColor = Navy, Dock = DockStyle.Top, Height = S(62) };
            host = new Panel { Dock = DockStyle.Fill, BackColor = Pale };
            Controls.Add(host); Controls.Add(bar);
            var brand = new PictureBox { Image = logo, SizeMode = PictureBoxSizeMode.Zoom, Cursor = Cursors.Hand };
            bar.Controls.Add(brand); At(brand,18,13,36,36);
            var name = Caption(bar, "AstrBot", 20, Color.White, true); At(name,62,8,96,46);
            name.Cursor = Cursors.Hand;
            brand.Click += delegate { Navigate("/"); }; name.Click += delegate { Navigate("/"); };
            tip.SetToolTip(brand, "返回管理首页  Ctrl+Home"); tip.SetToolTip(name, "返回管理首页  Ctrl+Home");
            badge = new Panel { BackColor = Navy };
            bar.Controls.Add(badge); At(badge,163,13,94,36);
            stateText = Caption(badge, "准备中", 14, Ice, true); At(stateText,18,0,79,36);
            badge.Paint += delegate(object sender, PaintEventArgs e) {
                e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
                using (var brush = new SolidBrush(stateText.ForeColor))
                    e.Graphics.FillEllipse(brush,S(1),S(14),S(8),S(8));
            };
            stats = Caption(bar,"",13,Ice,false); At(stats,264,9,270,44);
            bots = Btn(bar, "机器人", false, delegate { Navigate("/#/platforms"); });
            market = Btn(bar, "插件市场", false, delegate { Navigate("/#/extension/plugins/market"); });
            ledger = Btn(bar, "汪汪币账本", false, delegate { Navigate("/#/plugin-view/astrbot_plugin_xiaowang_wake/lottery"); });
            giftLogin = Btn(bar, "礼物登录", false, delegate { OpenGiftLogin(); });
            repairUi = Btn(bar, "重建前台", false, delegate { RebuildWeb(); });
            tip.SetToolTip(repairUi, "只重新创建管理窗口，机器人保持在线。未保存的页面编辑会丢失。Ctrl+Shift+R");
            tip.SetToolTip(giftLogin, "B 站主播扫码登录，仅供直播礼物核对");
            power = Btn(bar, "启动服务", false, delegate {
                if (child == null) StartEngine(null);
                else if (Confirm("重启期间机器人会短暂离线，确定现在重启吗？")) StopEngine(true);
            });
            more = Btn(bar, "桌面设置  ▾", false, delegate {
                if (menu != null) menu.Dispose();
                menu = MakeMenu(false);
                menu.Show(more, new Point(more.Width, more.Height + S(6)), ToolStripDropDownDirection.BelowLeft);
            });
            tip.SetToolTip(more,"开机自启、备份、后台运行和退出");
            bar.Resize += delegate { ArrangeHeader(); };
            landing = new Panel { BackColor = Pale, Dock = DockStyle.Fill };
            host.Controls.Add(landing);
            center = new Panel { BackColor = Color.White, Size = new Size(S(488), S(306)) };
            center.Paint += delegate(object sender, PaintEventArgs e) {
                var g = e.Graphics;
                g.SmoothingMode = SmoothingMode.AntiAlias;
                int d = S(34), w = center.Width-1, h = center.Height-1;
                g.Clear(Pale);
                using (var path = new GraphicsPath()) {
                    path.AddArc(0,0,d,d,180,90); path.AddArc(w-d,0,d,d,270,90);
                    path.AddArc(w-d,h-d,d,d,0,90); path.AddArc(0,h-d,d,d,90,90); path.CloseFigure();
                    g.FillPath(Brushes.White, path);
                    using (var pen = new Pen(Color.FromArgb(219,228,241))) g.DrawPath(pen, path);
                }
                if (initial != null && initial.Visible) {
                    foreach (var f in new TextBox[] {initial,repeat}) {
                        using (var pen = new Pen(f.Focused ? Accent : Color.FromArgb(197,211,230), f.Focused ? S(2) : S(1)))
                            g.DrawRectangle(pen, S(50), f.Top-S(6), S(388), S(37));
                    }
                }
            };
            center.Resize += delegate { center.Invalidate(); };
            landing.Controls.Add(center);
            landing.Resize += delegate { CenterCard(); };
            mark = new PictureBox { Image = logo, SizeMode = PictureBoxSizeMode.Zoom };
            center.Controls.Add(mark);
            headline = Caption(center, "正在准备", 23, Navy, true);
            detail = Caption(center, "", 14, Muted, false);
            headline.TextAlign = detail.TextAlign = ContentAlignment.MiddleCenter;
            errorText = Caption(center, "", 13, Color.Firebrick, false);
            At(errorText,49,309,390,26);
            initial = PasswordBox("设置管理密码", 196); repeat = PasswordBox("再次输入密码", 258);
            action = Btn(center, "启动服务", true, delegate { StartEngine(null); });
            import = Btn(center, "导入已有数据", false, delegate { ChooseFolder(false); });
            retryWeb = Btn(center, "重新加载界面", true, delegate { RebuildWeb(); });
            ArrangeHeader();
            ResumeLayout(true);
        }

        private TextBox PasswordBox(string label, int y) {
            var field = new TextBox { UseSystemPasswordChar = true, Font = Face(17, false), MaxLength = 128,
                AccessibleName = label, BorderStyle = BorderStyle.None };
            var title = Caption(center, label, 13, Muted, false);
            At(title,50,y-23,380,20); At(field,59,y+7,368,26);
            field.GotFocus += delegate { center.Invalidate(); };
            field.LostFocus += delegate { center.Invalidate(); };
            field.VisibleChanged += delegate { center.Invalidate(); };
            field.Tag = title;
            center.Controls.Add(field);
            field.KeyDown += delegate(object sender, KeyEventArgs e) {
                if (e.KeyCode != Keys.Enter) return;
                e.SuppressKeyPress = true;
                if (field == initial) repeat.Focus(); else CreateProfile();
            };
            return field;
        }
        private void ArrangeHeader() {
            if (more == null) return;
            int w = (int)(bar.ClientSize.Width / scale);
            At(more,w-130,13,112,36); At(power,w-235,13,95,36);
            At(market,w-340,13,95,36); At(bots,w-428,13,78,36);
            At(repairUi,w-532,13,94,36);
            int used = 532;
            bool showLedger = w >= 1010 && HasLedger;
            bool showGiftLogin = w >= 1120 && HasGiftLogin;
            ledger.Visible = showLedger;
            giftLogin.Visible = showGiftLogin;
            if (showLedger) { used += 112; At(ledger,w-used,13,102,36); }
            if (showGiftLogin) { used += 104; At(giftLogin,w-used,13,94,36); }
            stats.Width = Math.Max(0,S(w-used-276));
            RefreshStats();
        }
        private void CenterCard() {
            center.Location = new Point(Math.Max(0,(landing.Width-center.Width)/2), Math.Max(S(6),(landing.Height-center.Height)/2));
            landing.AutoScroll = landing.Width < center.Width || landing.Height < center.Height + S(12);
        }
        private void RefreshStats() {
            if (stats == null) return;
            string q = qqCount > 0 ? "QQ 在线 " + qqOnline + "/" + qqCount : "";
            string p = "运行插件 " + pluginCount + (failureCount > 0 ? "  ·  异常 " + failureCount : "");
            stats.Text = !running ? "" : stats.Width < S(200) && q != "" ? q : (q == "" ? "" : q + "    ·    ") + p;
            stats.ForeColor = failureCount > 0 || qqOnline < qqCount ? Color.FromArgb(255,206,131) : Ice;
            tip.SetToolTip(stats, p + "   " + q);
            tray.Text = Program.Title + "  " + stateText.Text + (running ? "  " + q : "");
        }
        private void RefreshButtons() {
            bots.Enabled = market.Enabled = ledger.Enabled = repairUi.Enabled = running;
            giftLogin.Enabled = !quitting && !copying;
            power.Enabled = !stopping && !copying && (running || (child == null && File.Exists(Program.Config)));
            power.Text = child == null ? "启动服务" : "重启服务";
            power.AccessibleName = power.Text;
            more.Enabled = !copying && !quitting;
            RefreshStats();
        }
        private void Status(string status, string title, string message, int tone) {
            stateText.Text = status;
            stateText.ForeColor = new Color[] { Ice, Color.FromArgb(255,212,138),
                Color.FromArgb(105,234,186), Color.FromArgb(255,148,145) }[tone];
            badge.Invalidate();
            landing.Visible = true;
            landing.BringToFront();
            if (web != null) web.Visible = false;
            headline.Text = title; detail.Text = message;
            center.Height = S(296);
            At(mark,213,31,62,62); At(headline,24,102,440,44); At(detail,33,149,422,64);
            At(action,160,225,168,41); At(retryWeb,152,225,184,41);
            action.Visible = !copying && !quitting && child == null;
            retryWeb.Visible = running && tone == 3;
            action.Text = tone == 3 ? "重新尝试" : "启动服务";
            import.Visible = errorText.Visible = initial.Visible = ((Label)initial.Tag).Visible =
                repeat.Visible = ((Label)repeat.Tag).Visible = false;
            if (setupButton != null) setupButton.Visible = false;
            CenterCard();
            RefreshButtons();
        }
        private SoftButton setupButton;
        private void ShowSetup() {
            Status("首次使用", "欢迎使用 AstrBot", "为本机管理账号 astrbot 设置密码。\n至少 8 位，包含大写字母、小写字母和数字。", 0);
            center.Height = S(428);
            At(mark,218,19,52,52); At(headline,24,73,440,40); At(detail,36,111,416,49);
            initial.Visible = repeat.Visible = ((Label)initial.Tag).Visible = ((Label)repeat.Tag).Visible = true;
            errorText.Text = ""; errorText.Visible = true;
            action.Visible = false;
            if (setupButton == null) setupButton = Btn(center, "创建并启动", true, delegate { CreateProfile(); });
            setupButton.Visible = import.Visible = true;
            At(import,50,352,183,44); At(setupButton,247,352,191,44);
            CenterCard(); initial.Focus();
        }
        private void CreateProfile() {
            string password = initial.Text;
            if (password.Length < 8 || !Regex.IsMatch(password, "[a-z]") || !Regex.IsMatch(password, "[A-Z]") ||
                !Regex.IsMatch(password, "[0-9]")) {
                errorText.Text = "请使用至少 8 位的大小写字母和数字组合。"; initial.Focus(); return;
            }
            if (password != repeat.Text) { errorText.Text = "两次输入的密码不一致。"; repeat.Focus(); return; }
            initial.Clear(); repeat.Clear();
            StartEngine(password);
        }
    }
}
