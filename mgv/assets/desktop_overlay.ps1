param(
    [Parameter(Mandatory = $true)]
    [string] $ImagePath,
    [string] $ReadyPath
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $ImagePath -PathType Leaf)) {
    throw "MGV image not found: $ImagePath"
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class MgvDesktopWindow {
    private delegate bool EnumWindowsProc(IntPtr hwnd, IntPtr lParam);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr FindWindow(string className, string windowName);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "FindWindowExW")]
    private static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string className, string windowName);
    [DllImport("user32.dll")]
    private static extern bool EnumWindows(EnumWindowsProc callback, IntPtr lParam);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "SendMessageTimeoutW")]
    private static extern IntPtr SendMessageTimeout(IntPtr hwnd, uint msg, UIntPtr wParam, IntPtr lParam,
        uint flags, uint timeout, out UIntPtr result);
    [DllImport("user32.dll", EntryPoint = "SetParent")]
    private static extern IntPtr SetParentNative(IntPtr child, IntPtr parent);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "GetWindowLongPtrW")]
    private static extern IntPtr GetWindowLongPtr(IntPtr hwnd, int index);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "SetWindowLongPtrW")]
    private static extern IntPtr SetWindowLongPtr(IntPtr hwnd, int index, IntPtr value);
    [DllImport("user32.dll")]
    private static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")]
    private static extern bool SetLayeredWindowAttributes(IntPtr hwnd, uint colorKey, byte alpha, uint flags);

    public static IntPtr FindWorker() {
        IntPtr progman = FindWindow("Progman", null);
        if (progman != IntPtr.Zero) {
            UIntPtr result;
            SendMessageTimeout(progman, 0x052C, UIntPtr.Zero, IntPtr.Zero, 0, 1000, out result);
            SendMessageTimeout(progman, 0x052C, new UIntPtr(0xD), new IntPtr(1), 0, 1000, out result);
        }
        IntPtr worker = IntPtr.Zero;
        EnumWindows(delegate(IntPtr top, IntPtr ignored) {
            if (FindWindowEx(top, IntPtr.Zero, "SHELLDLL_DefView", null) != IntPtr.Zero) {
                worker = FindWindowEx(IntPtr.Zero, top, "WorkerW", null);
                return false;
            }
            return true;
        }, IntPtr.Zero);
        return worker != IntPtr.Zero ? worker : progman;
    }

    public static void Prepare(IntPtr child) {
        long style = GetWindowLongPtr(child, -20).ToInt64();
        style |= 0x08000000L | 0x00000080L | 0x00000020L | 0x00080000L;
        SetWindowLongPtr(child, -20, new IntPtr(style));
        SetLayeredWindowAttributes(child, 0, 255, 0x00000002);
    }

    public static bool Attach(IntPtr child, IntPtr worker, int x, int y, int width, int height) {
        if (child == IntPtr.Zero || worker == IntPtr.Zero) return false;
        SetParentNative(child, worker);
        long style = GetWindowLongPtr(child, -16).ToInt64();
        style = (style | 0x40000000L | 0x10000000L) & ~0x80000000L;
        SetWindowLongPtr(child, -16, new IntPtr(style));
        return SetWindowPos(child, IntPtr.Zero, x, y, width, height, 0x0020 | 0x0004 | 0x0040);
    }
}
'@

$script:mgvImage = [System.Drawing.Image]::FromFile([IO.Path]::GetFullPath($ImagePath))
$script:mgvForm = New-Object System.Windows.Forms.Form
$form = $script:mgvForm
$form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::None
$form.ShowInTaskbar = $false
$form.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
$form.BackColor = [System.Drawing.Color]::FromArgb(24, 17, 16)
$form.TopMost = $false
$form.Text = 'Maui Goomba Virus'
$form.Bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen

$bounds = $form.Bounds
$scale = [Math]::Max(0.65, [Math]::Min(1.4, $bounds.Width / 1600.0))
$title = New-Object System.Windows.Forms.Label
$title.Text = 'MAUI GOOMBA VIRUS'
$title.ForeColor = [System.Drawing.Color]::FromArgb(248, 211, 173)
$title.Font = [System.Drawing.Font]::new('Segoe UI', [single](30 * $scale), [System.Drawing.FontStyle]::Bold)
$title.TextAlign = [System.Drawing.ContentAlignment]::MiddleCenter
$title.BackColor = [System.Drawing.Color]::Transparent
$title.SetBounds(0, [int](38 * $scale), $bounds.Width, [int](62 * $scale))
$form.Controls.Add($title)

$subtitle = New-Object System.Windows.Forms.Label
$subtitle.Text = 'YOUR DESKTOP HAS A NEW RESIDENT'
$subtitle.ForeColor = [System.Drawing.Color]::FromArgb(225, 137, 77)
$subtitle.Font = [System.Drawing.Font]::new('Segoe UI Semibold', [single](12 * $scale), [System.Drawing.FontStyle]::Bold)
$subtitle.TextAlign = [System.Drawing.ContentAlignment]::MiddleCenter
$subtitle.BackColor = [System.Drawing.Color]::Transparent
$subtitle.SetBounds(0, [int](100 * $scale), $bounds.Width, [int](32 * $scale))
$form.Controls.Add($subtitle)

$picture = New-Object System.Windows.Forms.PictureBox
$picture.Image = $script:mgvImage
$picture.SizeMode = [System.Windows.Forms.PictureBoxSizeMode]::Zoom
$picture.BackColor = [System.Drawing.Color]::Transparent
$imageWidth = [Math]::Min([int](620 * $scale), [int]($bounds.Width * 0.48))
$imageHeight = [Math]::Min([int](640 * $scale), [int]($bounds.Height * 0.66))
$picture.SetBounds([int](($bounds.Width - $imageWidth) / 2), [int](($bounds.Height - $imageHeight) / 2), $imageWidth, $imageHeight)
$form.Controls.Add($picture)
$picture.SendToBack()
$title.BringToFront()
$subtitle.BringToFront()

$footer = New-Object System.Windows.Forms.Label
$footer.Text = 'MGV  •  DESKTOP RESIDENT'
$footer.ForeColor = [System.Drawing.Color]::FromArgb(151, 123, 110)
$footer.Font = [System.Drawing.Font]::new('Segoe UI', [single](9 * $scale), [System.Drawing.FontStyle]::Regular)
$footer.TextAlign = [System.Drawing.ContentAlignment]::MiddleCenter
$footer.BackColor = [System.Drawing.Color]::Transparent
$footer.SetBounds(0, [int]($bounds.Height - 42 * $scale), $bounds.Width, [int](24 * $scale))
$form.Controls.Add($footer)
$footer.BringToFront()

$formHandle = $form.Handle
[MgvDesktopWindow]::Prepare($formHandle)
$script:mgvAttach = {
    $worker = [MgvDesktopWindow]::FindWorker()
    if ($worker -ne [IntPtr]::Zero) {
        $screen = [System.Windows.Forms.SystemInformation]::VirtualScreen
        $attached = [MgvDesktopWindow]::Attach($script:mgvForm.Handle, $worker, $screen.Left, $screen.Top, $screen.Width, $screen.Height)
        if ($attached -and $script:mgvReadyPath -and -not (Test-Path -LiteralPath $script:mgvReadyPath)) {
            [IO.File]::WriteAllText($script:mgvReadyPath, 'attached')
        } elseif (-not $attached -and $script:mgvReadyPath) {
            [IO.File]::WriteAllText($script:mgvReadyPath, 'attach-failed')
        }
    } elseif ($script:mgvReadyPath) {
        [IO.File]::WriteAllText($script:mgvReadyPath, 'worker-not-found')
    }
}
$script:mgvReadyPath = $ReadyPath
$form.Add_Shown({ & $script:mgvAttach })
$script:mgvTimer = New-Object System.Windows.Forms.Timer
$script:mgvTimer.Interval = 3000
$script:mgvTimer.Add_Tick({ & $script:mgvAttach })
$script:mgvTimer.Start()
$form.Add_FormClosed({
    $script:mgvTimer.Stop()
    $script:mgvImage.Dispose()
})
[System.Windows.Forms.Application]::Run($form)
