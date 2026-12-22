using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Forms;
using System.Windows.Interop;

namespace Jarvis.WindowsAgent;

public partial class App : System.Windows.Application
{
    private HudWindow? _hud;
    private PipeServer? _pipeServer;
    private NotifyIcon? _trayIcon;
    private HwndSource? _hotkeySource;

    private const int HOTKEY_ID = 0x4A52; // "JR"
    private const uint MOD_ALT = 0x0001;
    private const uint VK_SPACE = 0x20;
    private const int WM_HOTKEY = 0x0312;

    [DllImport("user32.dll")]
    private static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);

    [DllImport("user32.dll")]
    private static extern bool UnregisterHotKey(IntPtr hWnd, int id);

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);

        _hud = new HudWindow();
        bool startHidden = Array.Exists(e.Args, a => a.Equals("--hidden", StringComparison.OrdinalIgnoreCase));
        if (!startHidden)
            _hud.Show();

        _pipeServer = new PipeServer(_hud);
        _pipeServer.Start();

        SetupTrayIcon();
        RegisterGlobalHotkey();
    }

    private void SetupTrayIcon()
    {
        _trayIcon = new NotifyIcon
        {
            Icon = SystemIcons.Shield,
            Visible = true,
            Text = "J.A.R.V.I.S. Windows Agent (.NET 9)"
        };

        var menu = new ContextMenuStrip();
        menu.Items.Add("Toggle HUD (Alt+Space)", null, (_, _) => ToggleHud());
        menu.Items.Add("Exit Agent", null, (_, _) => Shutdown());
        _trayIcon.ContextMenuStrip = menu;
        _trayIcon.DoubleClick += (_, _) => ToggleHud();
    }

    private void RegisterGlobalHotkey()
    {
        var helper = new WindowInteropHelper(_hud!);
        IntPtr hwnd = helper.EnsureHandle();
        _hotkeySource = HwndSource.FromHwnd(hwnd);
        _hotkeySource?.AddHook(WndProc);
        RegisterHotKey(hwnd, HOTKEY_ID, MOD_ALT, VK_SPACE);
    }

    private IntPtr WndProc(IntPtr hwnd, int msg, IntPtr wParam, IntPtr lParam, ref bool handled)
    {
        if (msg == WM_HOTKEY && wParam.ToInt32() == HOTKEY_ID)
        {
            ToggleHud();
            handled = true;
        }
        return IntPtr.Zero;
    }

    private void ToggleHud()
    {
        if (_hud == null) return;
        if (_hud.IsVisible) _hud.Hide();
        else _hud.Show();
    }

    protected override void OnExit(ExitEventArgs e)
    {
        if (_hud != null)
        {
            var hwnd = new WindowInteropHelper(_hud).Handle;
            if (hwnd != IntPtr.Zero) UnregisterHotKey(hwnd, HOTKEY_ID);
        }
        _hotkeySource?.RemoveHook(WndProc);
        _pipeServer?.Stop();
        if (_trayIcon != null)
        {
            _trayIcon.Visible = false;
            _trayIcon.Dispose();
        }
        base.OnExit(e);
    }
}
