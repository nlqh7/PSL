using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace MCKaiFuTai
{
    /// <summary>
    /// PSL 托盘右键弹出菜单：独立的视觉与交互实现（与主窗口业务逻辑解耦）。
    /// 使用无边框双缓冲 Form 自绘，避免 WinForms 原生 ContextMenuStrip 的左空槽、蓝框、分层窗口绘制异常等问题。
    /// 支持浅/深色主题、Win11 原生圆角与原生阴影、状态圆点置顶、柔和圆角 hover、键盘上下/回车/Esc。
    /// </summary>
    internal sealed class PslTrayMenuBundle
    {
        private readonly PslTrayPopupForm _form;
        private bool _dark;

        internal PslTrayMenuBundle(Action onShow, Action onStop, Action onExit, Action onExitShell)
        {
            _dark = false;
            _form = new PslTrayPopupForm();
            _form.SetEntries(
                "服务器未运行", "idle", false,
                onShow, onStop, onExit, onExitShell);
            _form.ApplyTheme(false);
        }

        public void SetTheme(bool dark)
        {
            _dark = dark;
            _form.ApplyTheme(dark);
        }

        public void SetStatus(string text, string tag, bool stopEnabled)
        {
            string statusText = string.IsNullOrEmpty(text) ? "服务器未运行" : text;
            string statusTag = string.IsNullOrEmpty(tag) ? "idle" : tag;
            _form.SetStatus(statusText, statusTag, stopEnabled);
        }

        public void ShowPopup(Point anchorScreenPos)
        {
            _form.ShowAt(anchorScreenPos);
        }

        public void ShowPopup()
        {
            _form.ShowAt(Cursor.Position);
        }

        public void Dispose()
        {
            try { if (!_form.IsDisposed) _form.Dispose(); } catch { }
        }
    }

    internal static class PslTrayMenuFactory
    {
        public static PslTrayMenuBundle Create(Action onShow, Action onStop, Action onExit, Action onExitShell)
        {
            return new PslTrayMenuBundle(onShow, onStop, onExit, onExitShell);
        }
    }

    /// <summary>纯自绘的无边框托盘菜单窗口（视觉、排版、悬停与键盘交互全部显式可控）。</summary>
    internal sealed class PslTrayPopupForm : Form
    {
        private enum RowKind { Status, Separator, Action }

        private sealed class Row
        {
            public RowKind Kind;
            public string Text;
            public string Tag;
            public bool Enabled;
            public bool Primary;
            public Action OnClick;
            public Rectangle Bounds;
        }

        private static readonly Font FontMenu = new Font("Microsoft YaHei UI", 9.5f, FontStyle.Regular, GraphicsUnit.Point);
        private static readonly Font FontMenuBold = new Font("Microsoft YaHei UI", 9.5f, FontStyle.Bold, GraphicsUnit.Point);
        private static readonly Font FontStatus = new Font("Microsoft YaHei UI", 8.5f, FontStyle.Regular, GraphicsUnit.Point);

        private readonly List<Row> _rows = new List<Row>();
        private int _hoverIndex = -1;
        private int _pressIndex = -1;
        private bool _dark;
        private string _statusText = "服务器未运行";
        private string _statusTag = "idle";
        private bool _stopEnabled;
        private bool _autoCloseOnDeactivate = true;
        private bool _dwmRoundedOk;

        private Color _bg = Color.White, _fg, _muted, _disabled, _hoverBg, _hoverFg, _pressBg, _border, _sep;

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);
        [DllImport("gdi32.dll")]
        private static extern IntPtr CreateRoundRectRgn(int x1, int y1, int x2, int y2, int cxEllipse, int cyEllipse);
        [DllImport("user32.dll")]
        private static extern int SetWindowRgn(IntPtr hWnd, IntPtr hRgn, bool bRedraw);

        public PslTrayPopupForm()
        {
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = false;
            TopMost = true;
            AutoScaleMode = AutoScaleMode.None;
            DoubleBuffered = true;
            KeyPreview = true;
            BackColor = Color.White;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        }


        protected override CreateParams CreateParams
        {
            get
            {
                const int WS_EX_TOOLWINDOW = 0x00000080;
                const int CS_DROPSHADOW = 0x00020000;
                var cp = base.CreateParams;
                cp.ExStyle |= WS_EX_TOOLWINDOW;
                cp.ClassStyle |= CS_DROPSHADOW;
                return cp;
            }
        }

        public void ApplyTheme(bool dark)
        {
            _dark = dark;
            if (dark)
            {
                _bg = Color.FromArgb(0x22, 0x29, 0x37);
                _fg = Color.FromArgb(0xE9, 0xEF, 0xF8);
                _muted = Color.FromArgb(0xA3, 0xB1, 0xC6);
                _disabled = Color.FromArgb(0x5E, 0x6B, 0x80);
                _hoverBg = Color.FromArgb(0x2C, 0x3E, 0x66);
                _hoverFg = Color.FromArgb(0x8F, 0xB9, 0xFF);
                _pressBg = Color.FromArgb(0x35, 0x4B, 0x7A);
                _border = Color.FromArgb(0x35, 0x40, 0x53);
                _sep = Color.FromArgb(0x31, 0x3B, 0x4D);
            }
            else
            {
                _bg = Color.White;
                _fg = Color.FromArgb(0x1E, 0x27, 0x36);
                _muted = Color.FromArgb(0x7B, 0x87, 0x99);
                _disabled = Color.FromArgb(0xA8, 0xB2, 0xC1);
                _hoverBg = Color.FromArgb(0xED, 0xF3, 0xFE);
                _hoverFg = Color.FromArgb(0x1D, 0x56, 0xC8);
                _pressBg = Color.FromArgb(0xDD, 0xE9, 0xFD);
                _border = Color.FromArgb(0xE3, 0xE8, 0xF0);
                _sep = Color.FromArgb(0xE6, 0xEB, 0xF2);
            }
            BackColor = _bg;
            if (IsHandleCreated) ApplyWindowCorners();
            RecalcLayout();
            if (IsHandleCreated) Invalidate();
        }

        public void SetStatus(string text, string tag, bool stopEnabled)
        {
            _statusText = text;
            _statusTag = tag;
            _stopEnabled = stopEnabled;
            foreach (var r in _rows)
            {
                if (r.Kind == RowKind.Status) { r.Text = text; r.Tag = tag; }
                if (r.Text != null && r.Kind == RowKind.Action && r.Text.StartsWith("停止当前服务器")) r.Enabled = stopEnabled;
            }
            RecalcLayout();
            if (IsHandleCreated) Invalidate();
        }

        public void SetEntries(string statusText, string statusTag, bool stopEnabled,
            Action aShow, Action aStop, Action aExit, Action aExitShell)
        {
            _statusText = statusText; _statusTag = statusTag; _stopEnabled = stopEnabled;
            _rows.Clear();
            _rows.Add(new Row { Kind = RowKind.Status, Text = statusText, Tag = statusTag, Enabled = false });
            _rows.Add(new Row { Kind = RowKind.Separator });
            _rows.Add(new Row { Kind = RowKind.Action, Text = "显示主窗口", Enabled = true, Primary = true, OnClick = aShow });
            _rows.Add(new Row { Kind = RowKind.Action, Text = "停止当前服务器", Enabled = stopEnabled, OnClick = aStop });
            _rows.Add(new Row { Kind = RowKind.Separator });
            _rows.Add(new Row { Kind = RowKind.Action, Text = "退出（运行中则先停服）", Enabled = true, OnClick = aExit });
            _rows.Add(new Row { Kind = RowKind.Action, Text = "仅退出外壳（保持后台服务器运行）", Enabled = true, OnClick = aExitShell });
            RecalcLayout();
            if (IsHandleCreated) Invalidate();
        }

        private int Sc(float logical)
        {
            int dpi = DeviceDpi <= 0 ? 96 : DeviceDpi;
            return (int)Math.Round(logical * dpi / 96f);
        }

        private void RecalcLayout()
        {
            if (!IsHandleCreated && !IsDisposed) { var _h = Handle; GC.KeepAlive(_h); }
            if (_rows.Count == 0) return;
            int textX = Sc(18);
            int rightPad = Sc(16);
            int maxTextW = 0;
            using (var g = CreateGraphics())
            {
                foreach (var r in _rows)
                {
                    if (r.Kind == RowKind.Action)
                    {
                        Font f = r.Primary ? FontMenuBold : FontMenu;
                        int tw = TextRenderer.MeasureText(g, r.Text, f, new Size(int.MaxValue, int.MaxValue), TextFormatFlags.SingleLine).Width;
                        if (tw > maxTextW) maxTextW = tw;
                    }
                }
                int statusTextW = TextRenderer.MeasureText(g, _statusText, FontStatus, new Size(int.MaxValue, int.MaxValue), TextFormatFlags.SingleLine).Width;
                int statusNeeded = Sc(18) + Sc(7) + Sc(8) + statusTextW + rightPad + Sc(8);
                int w = Math.Max(maxTextW + textX + rightPad + Sc(12), statusNeeded);

                int statusH = Sc(30);
                int sepH = Sc(11);
                int itemH = Sc(33);
                int padTop = Sc(7), padBottom = Sc(7);
                int itemMarginX = Sc(5);

                int h = padTop + padBottom;
                int y = padTop;
                foreach (var r in _rows)
                {
                    int rh = r.Kind == RowKind.Status ? statusH : r.Kind == RowKind.Separator ? sepH : itemH;
                    if (r.Kind == RowKind.Action)
                        r.Bounds = new Rectangle(itemMarginX, y, w - itemMarginX * 2, rh);
                    else
                        r.Bounds = new Rectangle(Sc(5), y, w - Sc(10), rh);
                    y += rh;
                    h += rh;
                }
                Width = w;
                Height = h;
            }
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            RecalcLayout();
            ApplyWindowCorners();
        }

        private void ApplyWindowCorners()
        {
            try
            {
                int round = 2; // DWMWCP_ROUND（Win11 原生圆角）
                int rc = DwmSetWindowAttribute(Handle, 33, ref round, 4);
                _dwmRoundedOk = (rc == 0);
                int darkFlag = _dark ? 1 : 0;
                DwmSetWindowAttribute(Handle, 20, ref darkFlag, 4);
                if (rc != 0)
                {
                    // Win10 回退：GDI 圆角裁剪
                    int d = Sc(14);
                    IntPtr rgn = CreateRoundRectRgn(0, 0, Width + 1, Height + 1, d, d);
                    if (rgn != IntPtr.Zero)
                        SetWindowRgn(Handle, rgn, true);
                }
            }
            catch { }
        }

        public void ShowAt(Point screenPos)
        {
            _pressIndex = -1;
            RecalcLayout();
            Screen scr = Screen.FromPoint(screenPos);
            Rectangle wa = scr.WorkingArea;
            int x = screenPos.X - Width + Sc(16);
            int y = screenPos.Y - Height - Sc(10);
            if (x < wa.Left + 6) x = screenPos.X - Sc(4);
            if (y < wa.Top + 6) y = screenPos.Y + Sc(10);
            x = Math.Max(wa.Left + 6, Math.Min(x, wa.Right - Width - 6));
            y = Math.Max(wa.Top + 6, Math.Min(y, wa.Bottom - Height - 6));
            Location = new Point(x, y);

            if (!Visible) Show();
            Activate();
            Invalidate(true);
        }

        /// <summary>仅供自动化截图测试：关闭失焦自动隐藏并直接绘制位图。</summary>
        public Bitmap RenderForTest(bool dark, string statusText, string statusTag, bool stopEnabled, int hoverRowIndex)
        {
            _autoCloseOnDeactivate = false;
            ApplyTheme(dark);
            SetStatus(statusText, statusTag, stopEnabled);
            RecalcLayout();
            _hoverIndex = (hoverRowIndex >= 0 && hoverRowIndex < _rows.Count) ? hoverRowIndex : -1;
            var bmp = new Bitmap(Width, Height);
            using (var g = Graphics.FromImage(bmp))
            {
                g.Clear(_bg);
                DrawMenu(g);
            }
            return bmp;
        }

        protected override void OnPaintBackground(PaintEventArgs e)
        {
            using (var br = new SolidBrush(_bg))
                e.Graphics.FillRectangle(br, ClientRectangle);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            DrawMenu(e.Graphics);
        }

        private void DrawMenu(Graphics g)
        {
            var prevSmooth = g.SmoothingMode;
            var prevText = g.TextRenderingHint;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAlias;

            if (!_dwmRoundedOk)
            {
                float r = Sc(9);
                using (var path = RoundedRect(new Rectangle(0, 0, Width - 1, Height - 1), r))
                using (var pen = new Pen(_border, 1f))
                    g.DrawPath(pen, path);
            }

            var fmt = new StringFormat(StringFormatFlags.NoWrap)
            {
                Alignment = StringAlignment.Near,
                LineAlignment = StringAlignment.Center,
                Trimming = StringTrimming.EllipsisCharacter
            };

            foreach (var row in _rows)
            {
                if (row.Kind == RowKind.Status)
                {
                    Color dotColor = row.Tag == "running" ? Color.FromArgb(0x2E, 0xA8, 0x6B)
                        : row.Tag == "busy" ? Color.FromArgb(0x2F, 0x6F, 0xE4)
                        : Color.FromArgb(0x9A, 0xA4, 0xB5);
                    int dotD = Sc(7);
                    int dotX = row.Bounds.X + Sc(13);
                    int dotY = row.Bounds.Y + (row.Bounds.Height - dotD) / 2;
                    using (var br = new SolidBrush(dotColor))
                        g.FillEllipse(br, dotX, dotY, dotD, dotD);

                    int tx = dotX + dotD + Sc(8);
                    var tr = new RectangleF(tx, row.Bounds.Y, Math.Max(10, row.Bounds.Right - Sc(10) - tx), row.Bounds.Height);
                    using (var tb = new SolidBrush(_muted))
                        g.DrawString(row.Text, FontStatus, tb, tr, fmt);
                }
                else if (row.Kind == RowKind.Separator)
                {
                    int ly = row.Bounds.Y + row.Bounds.Height / 2;
                    int lx = Sc(12);
                    using (var br = new SolidBrush(_sep))
                        g.FillRectangle(br, lx, ly, Width - lx * 2, 1);
                }
                else
                {
                    int idx = _rows.IndexOf(row);
                    bool hovered = idx == _hoverIndex && row.Enabled;
                    if (hovered)
                    {
                        Color fill = idx == _pressIndex ? _pressBg : _hoverBg;
                        using (var path = RoundedRect(row.Bounds, 6f * DeviceDpi / 96f))
                        using (var br = new SolidBrush(fill))
                            g.FillPath(br, path);
                    }

                    Color tc = !row.Enabled ? _disabled : (hovered ? _hoverFg : _fg);
                    Font f = row.Primary ? FontMenuBold : FontMenu;
                    var tr = new RectangleF(row.Bounds.X + Sc(11), row.Bounds.Y, row.Bounds.Width - Sc(22), row.Bounds.Height);
                    using (var tb = new SolidBrush(tc))
                        g.DrawString(row.Text, f, tb, tr, fmt);
                }
            }
            fmt.Dispose();
            g.TextRenderingHint = prevText;
            g.SmoothingMode = prevSmooth;
        }

        private static GraphicsPath RoundedRect(Rectangle r, float radius)
        {
            var path = new GraphicsPath();
            float d = Math.Max(1f, Math.Min(radius * 2f, Math.Min(r.Width, r.Height)));
            path.AddArc(r.Left, r.Top, d, d, 180, 90);
            path.AddArc(r.Right - d, r.Top, d, d, 270, 90);
            path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            path.AddArc(r.Left, r.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        private int HitTest(Point p)
        {
            for (int i = 0; i < _rows.Count; i++)
            {
                if (_rows[i].Kind == RowKind.Action && _rows[i].Bounds.Contains(p))
                    return i;
            }
            return -1;
        }

        private void SetHover(int idx)
        {
            if (_hoverIndex == idx) return;
            int old = _hoverIndex;
            _hoverIndex = idx;
            if (old >= 0) Invalidate(_rows[old].Bounds);
            if (idx >= 0) Invalidate(_rows[idx].Bounds);
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            SetHover(HitTest(e.Location));
        }

        protected override void OnMouseLeave(EventArgs e)
        {
            base.OnMouseLeave(e);
            SetHover(-1);
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Button == MouseButtons.Left)
            {
                int idx = HitTest(e.Location);
                _pressIndex = idx;
                if (idx >= 0) Invalidate(_rows[idx].Bounds);
            }
            else
            {
                Dismiss();
            }
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            if (e.Button != MouseButtons.Left) return;
            int idx = HitTest(e.Location);
            int pressed = _pressIndex;
            _pressIndex = -1;
            if (idx >= 0 && idx == pressed && _rows[idx].Enabled && _rows[idx].OnClick != null)
                ActivateRow(_rows[idx]);
            else if (idx >= 0)
                Invalidate(_rows[idx].Bounds);
        }

        private void Dismiss()
        {
            _pressIndex = -1;
            _hoverIndex = -1;
            try { if (Visible) Hide(); } catch { }
        }
        private void ActivateRow(Row row)
        {
            Action act = row.OnClick;
            Dismiss();
            if (act != null)
            {
                try { act(); } catch { }
            }
        }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            base.OnKeyDown(e);
            if (e.KeyCode == Keys.Escape) { Dismiss(); e.Handled = true; }
            else if (e.KeyCode == Keys.Up || e.KeyCode == Keys.Down)
            {
                int dir = e.KeyCode == Keys.Down ? 1 : -1;
                int i = _hoverIndex;
                for (int step = 0; step < _rows.Count; step++)
                {
                    i = (i + dir + _rows.Count) % _rows.Count;
                    if (_rows[i].Kind == RowKind.Action && _rows[i].Enabled) break;
                }
                SetHover(i);
                e.Handled = true;
            }
            else if (e.KeyCode == Keys.Enter && _hoverIndex >= 0 && _rows[_hoverIndex].Enabled)
            {
                ActivateRow(_rows[_hoverIndex]);
                e.Handled = true;
            }
        }

        protected override void OnDeactivate(EventArgs e)
        {
            base.OnDeactivate(e);
            if (_autoCloseOnDeactivate)
            {
                Dismiss();
            }
        }
    }
}
