using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace MCKaiFuTai
{
    /// <summary>
    /// PCL MyMsgText 风无边框自绘消息对话框（替换 Windows 原生灰框 MessageBox）。
    /// 独立视觉组件：不依赖 WebView2，后端启动失败或托盘停服等原生场景也可直接弹出。
    /// 按钮从左到右按传入顺序排列（主操作在左、取消在右，与 PCL MyMsg Btn1/Btn2 顺序一致）。
    /// 返回：1..N 按钮序号（从 1 开始）；0 表示 Esc / 直接关窗取消。
    /// </summary>
    internal sealed class PslMessageDialog : Form
    {
        private readonly string _title;
        private readonly string _message;
        private readonly string[] _buttons;
        private readonly bool _warn;
        private readonly bool _dark;
        private int _focusIdx;          // 0-based
        private int _hoverIdx = -1;
        private int _pressIdx = -1;
        private bool _keyboardNav;
        private bool _dwmRoundedOk;

        private Font _titleFont;
        private Font _bodyFont;
        private Font _btnFont;
        private Rectangle _lineRect;
        private Rectangle _bodyRect;
        private readonly List<Rectangle> _btnRects = new List<Rectangle>();

        private Color _bg, _fgTitle, _fgBody, _outerBorder;

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);
        [DllImport("gdi32.dll")]
        private static extern IntPtr CreateRoundRectRgn(int x1, int y1, int x2, int y2, int cxEllipse, int cyEllipse);
        [DllImport("user32.dll")]
        private static extern int SetWindowRgn(IntPtr hWnd, IntPtr hRgn, bool bRedraw);

        public static int ShowDialogPcl(IWin32Window owner, string title, string message, string[] buttons, bool warn, bool dark, int defaultButtonIndex = 1)
        {
            if (buttons == null || buttons.Length == 0) buttons = new[] { "确定" };
            if (buttons.Length > 3) Array.Resize(ref buttons, 3);
            // WinForms UI 线程保护：若从非 UI 线程调用且 owner 有 Invoke 能力，封送过去
            var ownerForm = owner as Form;
            if (ownerForm != null && ownerForm.IsHandleCreated && ownerForm.InvokeRequired)
            {
                return (int)ownerForm.Invoke(new Func<int>(() => ShowDialogPcl(owner, title, message, buttons, warn, dark, defaultButtonIndex)));
            }
            using (var dlg = new PslMessageDialog(title ?? "", message ?? "", buttons, warn, dark, defaultButtonIndex))
            {
                bool hasOwner = ownerForm != null && ownerForm.Visible && ownerForm.WindowState != FormWindowState.Minimized;
                dlg.TopMost = !hasOwner;
                Rectangle area = hasOwner ? ownerForm.Bounds : Screen.FromPoint(Cursor.Position).WorkingArea;
                dlg.Location = new Point(area.X + Math.Max(0, (area.Width - dlg.Width) / 2),
                                        area.Y + Math.Max(0, (area.Height - dlg.Height) / 2));
                if (hasOwner) dlg.ShowDialog(ownerForm);
                else dlg.ShowDialog();
                return dlg._resultIndex;
            }
        }

        private int _resultIndex;

        private PslMessageDialog(string title, string message, string[] buttons, bool warn, bool dark, int defaultButtonIndex)
        {
            _title = title;
            _message = message;
            _buttons = buttons;
            _warn = warn;
            _dark = dark;
            _focusIdx = Math.Max(0, Math.Min(buttons.Length - 1, defaultButtonIndex - 1));

            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = false;
            AutoScaleMode = AutoScaleMode.None;
            DoubleBuffered = true;
            KeyPreview = true;
            MinimizeBox = false;
            MaximizeBox = false;
            ControlBox = false;
            Text = string.IsNullOrEmpty(title) ? "PSL" : title;

            ApplyPalette();
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);

            var h = Handle; GC.KeepAlive(h); // 强制创建句柄以获取准确 DeviceDpi
            _titleFont = new Font("Microsoft YaHei UI", Sc(23), FontStyle.Bold, GraphicsUnit.Pixel);
            _bodyFont = new Font("Microsoft YaHei UI", Sc(15), FontStyle.Regular, GraphicsUnit.Pixel);
            _btnFont = new Font("Microsoft YaHei UI", Sc(13), FontStyle.Regular, GraphicsUnit.Pixel);

            BackColor = _bg;
            RecalcLayout();
            ApplyWindowCorners();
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

        private void ApplyPalette()
        {
            if (_dark)
            {
                _bg = Color.FromArgb(27, 35, 49);
                _fgTitle = _warn ? Color.FromArgb(255, 107, 107) : Color.FromArgb(142, 194, 255);
                _fgBody = Color.FromArgb(213, 222, 235);
                _outerBorder = Color.FromArgb(50, 62, 82);
            }
            else
            {
                _bg = Color.FromArgb(251, 251, 251);
                _fgTitle = _warn ? Color.FromArgb(255, 76, 76) : Color.FromArgb(11, 91, 203);
                _fgBody = Color.FromArgb(92, 92, 92);
                _outerBorder = Color.FromArgb(219, 226, 236);
            }
        }

        private int Sc(float logical)
        {
            int dpi = DeviceDpi <= 0 ? 96 : DeviceDpi;
            return (int)Math.Round(logical * dpi / 96f);
        }

        private static GraphicsPath RoundPath(Rectangle r, int radius)
        {
            int d = Math.Max(2, radius * 2);
            if (d > r.Width) d = r.Width;
            if (d > r.Height) d = r.Height;
            var p = new GraphicsPath();
            if (d <= 2)
            {
                p.AddRectangle(r);
                p.CloseFigure();
                return p;
            }
            p.AddArc(r.X, r.Y, d, d, 180, 90);
            p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }

        private static Color Blend(Color top, Color bottom, double alpha)
        {
            int r = (int)Math.Round(top.R * alpha + bottom.R * (1 - alpha));
            int g = (int)Math.Round(top.G * alpha + bottom.G * (1 - alpha));
            int b = (int)Math.Round(top.B * alpha + bottom.B * (1 - alpha));
            return Color.FromArgb(r, g, b);
        }

        private void RecalcLayout()
        {
            int padX = Sc(22);
            _btnRects.Clear();

            using (var g = CreateGraphics())
            {
                var single = TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix;
                var titleSz = TextRenderer.MeasureText(g, string.IsNullOrEmpty(_title) ? " " : _title, _titleFont, new Size(int.MaxValue, int.MaxValue), single);

                int n = _buttons.Length;
                var bw = new int[n];
                int totalBtnW = 0;
                for (int i = 0; i < n; i++)
                {
                    string label = _buttons[i] ?? "确定";
                    int tw = TextRenderer.MeasureText(g, label, _btnFont, new Size(int.MaxValue, int.MaxValue), single).Width;
                    bw[i] = Math.Max(tw + Sc(22), Sc(64));
                    totalBtnW += bw[i];
                }
                totalBtnW += Sc(12) * (n - 1);

                int w = Math.Max(Sc(420), Math.Max(totalBtnW + padX * 2 + Sc(8), titleSz.Width + padX * 2 + Sc(20)));
                w = Math.Min(w, Sc(600));
                Width = w;

                // 标题：x = padX + 7（LabTitle Margin 左=7），线：x1 = padX, x2 = Width - padX
                int lineThickness = Math.Max(1, Sc(2));
                int lineY = Sc(18) + Math.Max(titleSz.Height, Sc(26)) + Sc(9);
                _lineRect = new Rectangle(padX, lineY, w - padX * 2, lineThickness);

                // 正文：线下 13px，左缩进 7px（LabCaption Padding="7,0,15,0"）
                int bodyX = padX + Sc(7);
                int bodyW = w - padX * 2 - Sc(7) - Sc(8);
                int bodyH = string.IsNullOrEmpty(_message) ? Sc(22) : TextRenderer.MeasureText(g, _message, _bodyFont, new Size(bodyW, int.MaxValue), TextFormatFlags.WordBreak | TextFormatFlags.NoPrefix).Height;
                _bodyRect = new Rectangle(bodyX, lineY + lineThickness + Sc(13), bodyW, bodyH);

                // 按钮：顶距 17（PCL 正文底距 17），右端距分割线右端 8px（PanBtn Margin 右=8），间距 12px
                int btnY = _bodyRect.Bottom + Sc(17);
                int btnH = Sc(28);
                int rightEdge = w - padX - Sc(8);
                for (int i = n - 1; i >= 0; i--)
                {
                    int x = rightEdge - bw[i];
                    _btnRects.Insert(0, new Rectangle(x, btnY, bw[i], btnH));
                    rightEdge = x - Sc(12);
                }
                Height = btnY + btnH + Sc(20);
            }
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            ApplyWindowCorners();
        }

        protected override void OnSizeChanged(EventArgs e)
        {
            base.OnSizeChanged(e);
            if (IsHandleCreated && !_dwmRoundedOk) ApplyWindowCorners();
        }

        private void ApplyWindowCorners()
        {
            try
            {
                int round = 2; // DWMWCP_ROUND（Win11 原生圆角 + 原生阴影）
                int rc = DwmSetWindowAttribute(Handle, 33, ref round, 4);
                _dwmRoundedOk = (rc == 0);
                int darkFlag = _dark ? 1 : 0;
                DwmSetWindowAttribute(Handle, 20, ref darkFlag, 4);
                if (!_dwmRoundedOk)
                {
                    IntPtr rgn = CreateRoundRectRgn(0, 0, Width + 1, Height + 1, Sc(14), Sc(14));
                    if (rgn != IntPtr.Zero) SetWindowRgn(Handle, rgn, true);
                }
            }
            catch { }
        }

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            Activate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.Clear(_bg);
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.PixelOffsetMode = PixelOffsetMode.Half;

            // 1px 外框描边（柔和、不突兀）
            using (var path = RoundPath(new Rectangle(0, 0, Width, Height), Sc(7)))
            using (var pen = new Pen(_outerBorder, 1f))
                g.DrawPath(pen, path);

            // 标题（ClearType 由 TextRenderer 渲染，笔画锐利）
            TextRenderer.DrawText(g, _title, _titleFont, new Rectangle(Sc(22 + 7), Sc(17), Width - Sc(22 * 2 + 7), Sc(34)), _fgTitle,
                TextFormatFlags.SingleLine | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis);

            // 2px 分割线（像素整数填充，颜色随标题）
            using (var brush = new SolidBrush(_fgTitle))
                g.FillRectangle(brush, _lineRect.X, _lineRect.Y, _lineRect.Width, _lineRect.Height);

            // 正文
            TextRenderer.DrawText(g, _message, _bodyFont, _bodyRect, _fgBody,
                TextFormatFlags.WordBreak | TextFormatFlags.NoPrefix | TextFormatFlags.PreserveGraphicsClipping);

            // 按钮
            for (int i = 0; i < _btnRects.Count; i++)
                DrawButton(g, i);
        }

        private void DrawButton(Graphics g, int idx)
        {
            Rectangle r = _btnRects[idx];
            bool isPrimaryBtn = idx == 0;
            bool isRed = isPrimaryBtn && _warn;
            bool hovered = _hoverIdx == idx;
            bool pressed = _pressIdx == idx;

            Color fg, border, bg;
            if (isRed)
            {
                fg = _dark ? Color.FromArgb(255, 120, 120) : Color.FromArgb(206, 33, 17);
                border = fg;
                bg = _bg;
                if (hovered || pressed)
                {
                    border = _dark ? Color.FromArgb(255, 107, 107) : Color.FromArgb(255, 76, 76);
                    bg = _dark ? Color.FromArgb(48, 38, 48) : Blend(Color.FromArgb(251, 221, 221), _bg, pressed ? 0.92 : 0.78);
                }
            }
            else if (isPrimaryBtn)
            {
                fg = _dark ? Color.FromArgb(125, 180, 255) : Color.FromArgb(11, 91, 203);
                border = fg;
                bg = _bg;
                if (hovered || pressed)
                {
                    border = _dark ? Color.FromArgb(92, 157, 255) : Color.FromArgb(19, 112, 243);
                    bg = _dark ? (pressed ? Color.FromArgb(42, 62, 94) : Color.FromArgb(35, 50, 75))
                               : (pressed ? Color.FromArgb(213, 230, 253) : Color.FromArgb(224, 234, 253));
                    fg = border;
                }
            }
            else
            {
                fg = _dark ? Color.FromArgb(221, 231, 245) : Color.FromArgb(52, 61, 74);
                border = _dark ? Color.FromArgb(168, 184, 207) : Color.FromArgb(52, 61, 74);
                bg = _bg;
                if (hovered || pressed)
                {
                    border = _dark ? Color.FromArgb(92, 157, 255) : Color.FromArgb(19, 112, 243);
                    fg = border;
                    bg = _dark ? (pressed ? Color.FromArgb(42, 62, 94) : Color.FromArgb(35, 50, 75))
                               : (pressed ? Color.FromArgb(213, 230, 253) : Color.FromArgb(224, 234, 253));
                }
            }

            // 按下时文字向内微缩 1px 呈现按压反馈（不改变按钮外框位置，不抖动布局）
            Rectangle drawRect = r;
            if (pressed) drawRect.Inflate(0, -1);

            using (var path = RoundPath(drawRect, Sc(3)))
            using (var bgBrush = new SolidBrush(bg))
            using (var pen = new Pen(border, 1f))
            {
                g.FillPath(bgBrush, path);
                g.DrawPath(pen, path);
            }

            TextRenderer.DrawText(g, _buttons[idx], _btnFont, drawRect, fg,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix);

            // 仅键盘导航（Tab/方向键）时显示细内框焦点提示，鼠标用户看不到多余光圈
            if (_keyboardNav && _focusIdx == idx)
            {
                Rectangle inner = drawRect;
                inner.Inflate(-3, -3);
                using (var ip = RoundPath(inner, Sc(2)))
                using (var ipen = new Pen(Color.FromArgb(120, border.R, border.G, border.B), 1f))
                {
                    ipen.DashStyle = DashStyle.Dot;
                    g.DrawPath(ipen, ip);
                }
            }
        }

        private void InvalidateButton(int idx)
        {
            if (idx >= 0 && idx < _btnRects.Count) Invalidate(_btnRects[idx]);
        }

        private int HitButton(Point p)
        {
            for (int i = 0; i < _btnRects.Count; i++) if (_btnRects[i].Contains(p)) return i;
            return -1;
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            int idx = HitButton(e.Location);
            Cursor = idx >= 0 ? Cursors.Hand : Cursors.Default;
            if (idx != _hoverIdx)
            {
                int old = _hoverIdx;
                _hoverIdx = idx;
                InvalidateButton(old);
                InvalidateButton(idx);
            }
        }

        protected override void OnMouseLeave(EventArgs e)
        {
            base.OnMouseLeave(e);
            Cursor = Cursors.Default;
            if (_hoverIdx >= 0) { int old = _hoverIdx; _hoverIdx = -1; InvalidateButton(old); }
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Button == MouseButtons.Left)
            {
                int idx = HitButton(e.Location);
                _pressIdx = idx;
                _keyboardNav = false;
                if (idx >= 0) { _focusIdx = idx; InvalidateButton(idx); }
            }
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            if (e.Button == MouseButtons.Left && _pressIdx >= 0)
            {
                int idx = _pressIdx;
                _pressIdx = -1;
                if (HitButton(e.Location) == idx)
                {
                    _resultIndex = idx + 1;
                    DialogResult = System.Windows.Forms.DialogResult.OK;
                    Close();
                    return;
                }
                InvalidateButton(idx);
            }
        }

        protected override void OnMouseCaptureChanged(EventArgs e)
        {
            base.OnMouseCaptureChanged(e);
            if (_pressIdx >= 0) { int old = _pressIdx; _pressIdx = -1; InvalidateButton(old); }
        }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            base.OnKeyDown(e);
            if (e.KeyCode == Keys.Escape)
            {
                _resultIndex = 0;
                DialogResult = System.Windows.Forms.DialogResult.Cancel;
                e.Handled = true;
                Close();
            }
            else if (e.KeyCode == Keys.Enter || e.KeyCode == Keys.Space)
            {
                _resultIndex = _focusIdx + 1;
                DialogResult = System.Windows.Forms.DialogResult.OK;
                e.Handled = true;
                Close();
            }
            else if (e.KeyCode == Keys.Left || (e.KeyCode == Keys.Tab && e.Shift))
            {
                _keyboardNav = true;
                _focusIdx = (_focusIdx - 1 + _buttons.Length) % _buttons.Length;
                Invalidate();
                e.Handled = true;
            }
            else if (e.KeyCode == Keys.Right || e.KeyCode == Keys.Tab)
            {
                _keyboardNav = true;
                _focusIdx = (_focusIdx + 1) % _buttons.Length;
                Invalidate();
                e.Handled = true;
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                try { if (_titleFont != null) _titleFont.Dispose(); } catch { }
                try { if (_bodyFont != null) _bodyFont.Dispose(); } catch { }
                try { if (_btnFont != null) _btnFont.Dispose(); } catch { }
            }
            base.Dispose(disposing);
        }
    }
}
