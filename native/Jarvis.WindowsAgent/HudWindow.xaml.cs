using System;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace Jarvis.WindowsAgent;

public partial class HudWindow : Window
{
    public HudWindow()
    {
        InitializeComponent();
        Loaded += (_, _) => PositionTopRight();
    }

    private void PositionTopRight()
    {
        var wa = SystemParameters.WorkArea;
        Left = wa.Right - Width - 16;
        Top = wa.Top + 16;
    }

    private void Border_MouseLeftButtonDown(object sender, MouseButtonEventArgs e)
    {
        if (e.ChangedButton == MouseButton.Left)
            DragMove();
    }

    public void UpdateHud(string? state, string? text, bool append = false, int progressPct = -1, string? activeTasksSummary = null)
    {
        Dispatcher.Invoke(() =>
        {
            if (!string.IsNullOrWhiteSpace(state))
            {
                string st = state.Trim().ToUpperInvariant();
                StateBadge.Text = st;
                var colorHex = st switch
                {
                    "LISTENING" => "#38BDF8",
                    "THINKING" or "SEARCHING" or "WORKING" => "#F59E0B",
                    "SPEAKING" => "#10B981",
                    "ERROR" => "#EF4444",
                    _ => "#7DD3FC"
                };
                var brush = (SolidColorBrush)new BrushConverter().ConvertFromString(colorHex)!;
                OuterRing.Stroke = brush;
                CoreDot.Fill = brush;
            }

            if (text != null)
            {
                if (append)
                    SubtitleText.Text += text;
                else
                    SubtitleText.Text = text;
            }

            if (progressPct >= 0 && progressPct <= 100)
            {
                TaskProgress.Visibility = Visibility.Visible;
                TaskProgress.Value = progressPct;
            }
            else if (progressPct < -1 || string.Equals(state?.Trim(), "ONLINE", StringComparison.OrdinalIgnoreCase))
            {
                TaskProgress.Visibility = Visibility.Collapsed;
            }

            if (activeTasksSummary != null)
            {
                if (string.IsNullOrWhiteSpace(activeTasksSummary))
                {
                    ActiveTasksText.Text = "";
                    ActiveTasksText.Visibility = Visibility.Collapsed;
                }
                else
                {
                    ActiveTasksText.Text = activeTasksSummary;
                    ActiveTasksText.Visibility = Visibility.Visible;
                }
            }
        });
    }
}
