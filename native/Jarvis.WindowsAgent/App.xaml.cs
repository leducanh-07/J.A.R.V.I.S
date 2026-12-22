using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Forms;

namespace Jarvis.WindowsAgent;

public partial class App : System.Windows.Application
{
    private PipeServer? _pipeServer;
    private NotifyIcon? _trayIcon;

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);

        _pipeServer = new PipeServer();
        _pipeServer.Start();

        SetupTrayIcon();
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
        menu.Items.Add("Exit Agent", null, (_, _) => Shutdown());
        _trayIcon.ContextMenuStrip = menu;
    }

    protected override void OnExit(ExitEventArgs e)
    {
        _pipeServer?.Stop();
        if (_trayIcon != null)
        {
            _trayIcon.Visible = false;
            _trayIcon.Dispose();
        }
        base.OnExit(e);
    }
}
