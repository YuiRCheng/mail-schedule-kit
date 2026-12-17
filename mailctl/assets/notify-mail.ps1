param([string]$Payload = '')
$ErrorActionPreference = 'SilentlyContinue'
$title = '日程已更新'
$body = '本次处理完成'
$seconds = 8
$link = ''

if ($Payload -and (Test-Path -LiteralPath $Payload)) {
    try {
        $raw = [System.IO.File]::ReadAllText($Payload, [System.Text.Encoding]::UTF8)
        $p = $raw | ConvertFrom-Json
        if ($p.title) { $title = [string]$p.title }
        if ($p.body) { $body = [string]$p.body }
        if ($p.seconds) { $seconds = [int]$p.seconds }
        if ($p.link) { $link = [string]$p.link }
    } catch { }
    Remove-Item -LiteralPath $Payload -Force -ErrorAction SilentlyContinue
}
if ($seconds -lt 2) { $seconds = 2 }
if ($seconds -gt 30) { $seconds = 30 }
$durationMs = $seconds * 1000

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

Add-Type -ReferencedAssemblies System.Drawing, System.Windows.Forms -TypeDefinition @"
using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;
using System.Windows.Forms;

public class MailNoticeForm : Form
{
    private Timer timer;

    public MailNoticeForm(string title, string body, int ms, string link)
    {
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.Manual;
        ShowInTaskbar = false;
        TopMost = true;
        BackColor = Color.FromArgb(248, 250, 251);
        DoubleBuffered = true;

        float s = DpiScale();
        Font fTitle = new Font("Microsoft YaHei", 11F, FontStyle.Bold);
        Font fMeta = new Font("Microsoft YaHei", 8.5F, FontStyle.Regular);
        Font fBody = new Font("Microsoft YaHei", 9.5F, FontStyle.Regular);

        int w = (int)(420 * s), pad = (int)(16 * s);
        int textW = w - pad * 2;

        Size bs = TextRenderer.MeasureText(body, fBody, new Size(textW, 1000), TextFormatFlags.WordBreak);
        int bodyH = Math.Min(bs.Height, (int)(130 * s));

        int titleTop = (int)(14 * s);
        int metaTop = (int)(48 * s);
        int bodyTop = (int)(70 * s);
        Width = w;
        Height = bodyTop + bodyH + (int)(18 * s);

        Label bar = new Label();
        bar.Text = "";
        bar.BackColor = Color.FromArgb(47, 158, 143);
        bar.Size = new Size((int)(4 * s), (int)(18 * s));
        bar.Location = new Point(pad, titleTop + (int)(5 * s));
        Controls.Add(bar);

        Label titleLbl = new Label();
        titleLbl.Text = title;
        titleLbl.Font = fTitle;
        titleLbl.ForeColor = Color.FromArgb(27, 36, 40);
        titleLbl.AutoSize = true;
        titleLbl.Location = new Point(pad + (int)(12 * s), titleTop);
        Controls.Add(titleLbl);

        Label close = new Label();
        close.Text = "✕";
        close.Font = new Font("Segoe UI Symbol", 10F, FontStyle.Regular);
        close.ForeColor = Color.FromArgb(120, 130, 136);
        close.AutoSize = true;
        close.Location = new Point(w - pad - (int)(14 * s), titleTop + (int)(2 * s));
        close.Cursor = Cursors.Hand;
        close.Click += delegate { Close(); };
        Controls.Add(close);

        Label meta = new Label();
        meta.Text = "日程管理 · 点击打开日程日报";
        meta.Font = fMeta;
        meta.ForeColor = Color.FromArgb(120, 130, 136);
        meta.AutoSize = true;
        meta.Location = new Point(pad, metaTop);
        Controls.Add(meta);

        Label bodyLbl = new Label();
        bodyLbl.Text = body;
        bodyLbl.Font = fBody;
        bodyLbl.ForeColor = Color.FromArgb(45, 55, 60);
        bodyLbl.AutoSize = false;
        bodyLbl.Size = new Size(textW, bodyH);
        bodyLbl.Location = new Point(pad, bodyTop);
        bodyLbl.AutoEllipsis = true;
        bodyLbl.Click += delegate { OpenLink(link); Close(); };
        Controls.Add(bodyLbl);

        this.Click += delegate { OpenLink(link); Close(); };
        meta.Click += delegate { OpenLink(link); Close(); };

        int r = (int)(14 * s);
        GraphicsPath p = new GraphicsPath();
        p.AddArc(0, 0, r * 2, r * 2, 180, 90);
        p.AddArc(Width - r * 2, 0, r * 2, r * 2, 270, 90);
        p.AddArc(Width - r * 2, Height - r * 2, r * 2, r * 2, 0, 90);
        p.AddArc(0, Height - r * 2, r * 2, r * 2, 90, 90);
        p.CloseFigure();
        Region = new Region(p);

        int bo = Math.Max(1, (int)(1 * s));
        float pw = Math.Max(1f, 1f * s);
        Paint += delegate(object snd, PaintEventArgs e)
        {
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            GraphicsPath bp = new GraphicsPath();
            bp.AddArc(bo, bo, r * 2 - bo * 2, r * 2 - bo * 2, 180, 90);
            bp.AddArc(Width - r * 2 - bo, bo, r * 2 - bo * 2, r * 2 - bo * 2, 270, 90);
            bp.AddArc(Width - r * 2 - bo, Height - r * 2 - bo, r * 2 - bo * 2, r * 2 - bo * 2, 0, 90);
            bp.AddArc(bo, Height - r * 2 - bo, r * 2 - bo * 2, r * 2 - bo * 2, 90, 90);
            bp.CloseFigure();
            using (Pen pen = new Pen(Color.FromArgb(222, 230, 233), pw))
            {
                e.Graphics.DrawPath(pen, bp);
            }
            bp.Dispose();
        };

        timer = new Timer();
        timer.Interval = ms;
        timer.Tick += delegate { timer.Stop(); Close(); };
        timer.Start();
    }

    private void OpenLink(string link)
    {
        try
        {
            if (link != "" && System.IO.File.Exists(link))
            {
                Process.Start(new ProcessStartInfo(link) { UseShellExecute = true });
            }
        }
        catch { }
    }

    public static float DpiScale()
    {
        using (Graphics g = Graphics.FromHwnd(IntPtr.Zero))
        {
            return g.DpiX / 96f;
        }
    }

    protected override bool ShowWithoutActivation { get { return true; } }

    protected override CreateParams CreateParams
    {
        get
        {
            CreateParams cp = base.CreateParams;
            cp.ExStyle |= 0x08000000;
            return cp;
        }
    }
}

public class MailNoticeDpi
{
    [DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr value);

    [DllImport("user32.dll")]
    public static extern bool SetProcessDPIAware();
}
"@

$dpiOk = $false
try { $dpiOk = [MailNoticeDpi]::SetProcessDpiAwarenessContext([IntPtr](-4)) } catch { }
if (-not $dpiOk) { try { [MailNoticeDpi]::SetProcessDPIAware() | Out-Null } catch { } }

$form = New-Object MailNoticeForm($title, $body, $durationMs, $link)
$wa = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$margin = [int](20 * [MailNoticeForm]::DpiScale())
$form.Location = New-Object System.Drawing.Point(($wa.Right - $form.Width - $margin), ($wa.Bottom - $form.Height - $margin))
[System.Windows.Forms.Application]::Run($form)
