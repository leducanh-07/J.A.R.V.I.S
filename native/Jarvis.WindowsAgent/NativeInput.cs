using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace Jarvis.WindowsAgent;

public static class NativeInput
{
    [StructLayout(LayoutKind.Sequential)]
    private struct INPUT
    {
        public uint type;
        public InputUnion U;
    }

    [StructLayout(LayoutKind.Explicit)]
    private struct InputUnion
    {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MOUSEINPUT
    {
        public int dx;
        public int dy;
        public uint mouseData;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct KEYBDINPUT
    {
        public ushort wVk;
        public ushort wScan;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct RECT
    {
        public int Left, Top, Right, Bottom;
    }

    private const uint INPUT_MOUSE = 0;
    private const uint INPUT_KEYBOARD = 1;
    private const uint MOUSEEVENTF_MOVE = 0x0001;
    private const uint MOUSEEVENTF_LEFTDOWN = 0x0002;
    private const uint MOUSEEVENTF_LEFTUP = 0x0004;
    private const uint MOUSEEVENTF_RIGHTDOWN = 0x0008;
    private const uint MOUSEEVENTF_RIGHTUP = 0x0010;
    private const uint MOUSEEVENTF_WHEEL = 0x0800;
    private const uint MOUSEEVENTF_VIRTUALDESK = 0x4000;
    private const uint MOUSEEVENTF_ABSOLUTE = 0x8000;
    private const uint KEYEVENTF_KEYUP = 0x0002;
    private const uint KEYEVENTF_UNICODE = 0x0004;

    private const int SW_SHOW = 5;
    private const int SW_MINIMIZE = 6;
    private const int SW_MAXIMIZE = 3;
    private const int SW_RESTORE = 9;
    private const uint SWP_SHOWWINDOW = 0x0040;
    private const uint SWP_NOMOVE = 0x0002;
    private const uint SWP_NOSIZE = 0x0001;
    private static readonly IntPtr HWND_TOPMOST = new(-1);
    private static readonly IntPtr HWND_NOTOPMOST = new(-2);
    private static readonly IntPtr HWND_TOP = new(0);

    private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

    [DllImport("user32.dll")]
    private static extern int GetSystemMetrics(int nIndex);

    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

    [DllImport("user32.dll")]
    private static extern bool IsWindowVisible(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern bool IsIconic(IntPtr hWnd);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

    [DllImport("user32.dll")]
    public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern void SwitchToThisWindow(IntPtr hWnd, bool fAltTab);

    [DllImport("user32.dll")]
    private static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

    [DllImport("user32.dll")]
    private static extern IntPtr OpenInputDesktop(uint dwFlags, bool fInherit, uint dwDesiredAccess);

    [DllImport("user32.dll")]
    private static extern bool SetThreadDesktop(IntPtr hDesktop);

    [DllImport("user32.dll")]
    private static extern bool CloseDesktop(IntPtr hDesktop);

    [DllImport("user32.dll")]
    private static extern bool EnumDesktopWindows(IntPtr hDesktop, EnumWindowsProc lpfn, IntPtr lParam);

    public static void AttachInputDesktop()
    {
        try
        {
            IntPtr hDesk = OpenInputDesktop(0, false, 0x01FF);
            if (hDesk != IntPtr.Zero)
            {
                SetThreadDesktop(hDesk);
                CloseDesktop(hDesk);
            }
        }
        catch { }
    }

    private static (int nx, int ny) NormalizePoint(int x, int y)
    {
        int vx = GetSystemMetrics(76); // SM_XVIRTUALSCREEN
        int vy = GetSystemMetrics(77); // SM_YVIRTUALSCREEN
        int vw = Math.Max(1, GetSystemMetrics(78)); // SM_CXVIRTUALSCREEN
        int vh = Math.Max(1, GetSystemMetrics(79)); // SM_CYVIRTUALSCREEN

        int nx = (int)Math.Round(((x - vx) * 65535.0) / Math.Max(1, vw - 1));
        int ny = (int)Math.Round(((y - vy) * 65535.0) / Math.Max(1, vh - 1));
        return (Math.Clamp(nx, 0, 65535), Math.Clamp(ny, 0, 65535));
    }

    public static void MoveMouse(int x, int y)
    {
        var (nx, ny) = NormalizePoint(x, y);
        var inp = new INPUT
        {
            type = INPUT_MOUSE,
            U = new InputUnion
            {
                mi = new MOUSEINPUT
                {
                    dx = nx,
                    dy = ny,
                    dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
                }
            }
        };
        SendInput(1, [inp], Marshal.SizeOf<INPUT>());
    }

    public static void Click(int x, int y, string button = "left", int clicks = 1)
    {
        var (nx, ny) = NormalizePoint(x, y);
        uint downFlag = button.Equals("right", StringComparison.OrdinalIgnoreCase) ? MOUSEEVENTF_RIGHTDOWN : MOUSEEVENTF_LEFTDOWN;
        uint upFlag = button.Equals("right", StringComparison.OrdinalIgnoreCase) ? MOUSEEVENTF_RIGHTUP : MOUSEEVENTF_LEFTUP;

        MoveMouse(x, y);
        Thread.Sleep(25);

        for (int i = 0; i < Math.Max(1, clicks); i++)
        {
            var inputs = new INPUT[]
            {
                new() { type = INPUT_MOUSE, U = new InputUnion { mi = new MOUSEINPUT { dx = nx, dy = ny, dwFlags = downFlag | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK } } },
                new() { type = INPUT_MOUSE, U = new InputUnion { mi = new MOUSEINPUT { dx = nx, dy = ny, dwFlags = upFlag | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK } } },
            };
            SendInput((uint)inputs.Length, inputs, Marshal.SizeOf<INPUT>());
            if (i + 1 < clicks) Thread.Sleep(45);
        }
    }

    public static void Drag(int x1, int y1, int x2, int y2)
    {
        var (nx1, ny1) = NormalizePoint(x1, y1);
        MoveMouse(x1, y1);
        Thread.Sleep(40);
        SendInput(1, [new INPUT { type = INPUT_MOUSE, U = new InputUnion { mi = new MOUSEINPUT { dx = nx1, dy = ny1, dwFlags = MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK } } }], Marshal.SizeOf<INPUT>());

        int steps = 10;
        for (int s = 1; s <= steps; s++)
        {
            int ix = x1 + ((x2 - x1) * s) / steps;
            int iy = y1 + ((y2 - y1) * s) / steps;
            MoveMouse(ix, iy);
            Thread.Sleep(18);
        }

        var (nx2, ny2) = NormalizePoint(x2, y2);
        SendInput(1, [new INPUT { type = INPUT_MOUSE, U = new InputUnion { mi = new MOUSEINPUT { dx = nx2, dy = ny2, dwFlags = MOUSEEVENTF_LEFTUP | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK } } }], Marshal.SizeOf<INPUT>());
    }

    public static void Scroll(int delta = -360)
    {
        var inp = new INPUT
        {
            type = INPUT_MOUSE,
            U = new InputUnion
            {
                mi = new MOUSEINPUT
                {
                    mouseData = unchecked((uint)delta),
                    dwFlags = MOUSEEVENTF_WHEEL
                }
            }
        };
        SendInput(1, [inp], Marshal.SizeOf<INPUT>());
    }

    public static void TypeUnicode(string text)
    {
        if (string.IsNullOrEmpty(text)) return;
        var inputs = new List<INPUT>(text.Length * 2);
        foreach (char ch in text)
        {
            inputs.Add(new INPUT
            {
                type = INPUT_KEYBOARD,
                U = new InputUnion { ki = new KEYBDINPUT { wScan = ch, dwFlags = KEYEVENTF_UNICODE } }
            });
            inputs.Add(new INPUT
            {
                type = INPUT_KEYBOARD,
                U = new InputUnion { ki = new KEYBDINPUT { wScan = ch, dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP } }
            });
        }
        SendInput((uint)inputs.Count, inputs.ToArray(), Marshal.SizeOf<INPUT>());
    }

    private static ushort MapKeyNameToVk(string keyName) => keyName.ToLowerInvariant().Trim() switch
    {
        "ctrl" or "control" => 0x11,
        "alt" or "menu" => 0x12,
        "shift" => 0x10,
        "win" or "windows" or "lwin" => 0x5B,
        "enter" or "return" => 0x0D,
        "esc" or "escape" => 0x1B,
        "tab" => 0x09,
        "space" => 0x20,
        "backspace" or "back" => 0x08,
        "delete" or "del" => 0x2E,
        "up" => 0x26,
        "down" => 0x28,
        "left" => 0x25,
        "right" => 0x27,
        "f1" => 0x70, "f2" => 0x71, "f3" => 0x72, "f4" => 0x73,
        "f5" => 0x74, "f6" => 0x75, "f7" => 0x76, "f8" => 0x77,
        "f9" => 0x78, "f10" => 0x79, "f11" => 0x7A, "f12" => 0x7B,
        _ when keyName.Length == 1 && char.IsLetterOrDigit(keyName[0]) => (ushort)char.ToUpperInvariant(keyName[0]),
        _ => 0
    };

    public static bool SendHotkey(IReadOnlyList<string> keys)
    {
        var vks = new List<ushort>();
        foreach (var k in keys)
        {
            ushort vk = MapKeyNameToVk(k);
            if (vk != 0) vks.Add(vk);
        }
        if (vks.Count == 0) return false;

        var inputs = new List<INPUT>();
        foreach (ushort vk in vks)
            inputs.Add(new INPUT { type = INPUT_KEYBOARD, U = new InputUnion { ki = new KEYBDINPUT { wVk = vk } } });
        for (int i = vks.Count - 1; i >= 0; i--)
            inputs.Add(new INPUT { type = INPUT_KEYBOARD, U = new InputUnion { ki = new KEYBDINPUT { wVk = vks[i], dwFlags = KEYEVENTF_KEYUP } } });

        SendInput((uint)inputs.Count, inputs.ToArray(), Marshal.SizeOf<INPUT>());
        return true;
    }

    public static List<Dictionary<string, object>> ListWindows()
    {
        AttachInputDesktop();
        var list = new List<Dictionary<string, object>>();
        EnumWindowsProc cb = (hwnd, _) =>
        {
            if (!IsWindowVisible(hwnd)) return true;
            var sb = new StringBuilder(512);
            GetWindowText(hwnd, sb, sb.Capacity);
            string title = sb.ToString().Trim();
            if (string.IsNullOrEmpty(title) || title is "Settings" or "Nahimic" or "NVIDIA GeForce Overlay" or "Windows Input Experience")
                return true;

            GetWindowThreadProcessId(hwnd, out uint pid);
            string procName = "";
            try { procName = Process.GetProcessById((int)pid).ProcessName; } catch { }
            GetWindowRect(hwnd, out RECT rect);
            if (rect.Right - rect.Left < 100 || rect.Bottom - rect.Top < 100) return true;

            list.Add(new Dictionary<string, object>
            {
                ["hwnd"] = hwnd.ToInt64(),
                ["title"] = title,
                ["process"] = procName,
                ["state"] = IsIconic(hwnd) ? "Minimized" : "Visible",
                ["rect"] = new[] { rect.Left, rect.Top, rect.Right, rect.Bottom }
            });
            return true;
        };

        IntPtr hDesk = OpenInputDesktop(0, false, 0x01FF);
        if (hDesk != IntPtr.Zero)
        {
            EnumDesktopWindows(hDesk, cb, IntPtr.Zero);
            CloseDesktop(hDesk);
        }
        else
        {
            EnumWindows(cb, IntPtr.Zero);
        }
        return list;
    }

    public static IntPtr FindWindowByQuery(string query)
    {
        string q = (query ?? "").Trim().ToLowerInvariant();
        if (string.IsNullOrEmpty(q)) return GetForegroundWindow();

        string[] keywords = q switch
        {
            "spotify" => ["spotify"],
            "chrome" or "google chrome" => ["chrome", "google chrome"],
            "code" or "vs code" or "vscode" or "antigravity" => ["visual studio code", "vscode", "code", "antigravity"],
            "edge" => ["msedge", "microsoft edge"],
            "notepad" => ["notepad", "untitled"],
            "terminal" => ["powershell", "windows terminal", "terminal", "windowsterminal"],
            _ => [q]
        };

        var wins = ListWindows();
        foreach (var w in wins)
        {
            string title = ((string)w["title"]).ToLowerInvariant();
            foreach (var kw in keywords)
                if (title.Contains(kw)) return new IntPtr((long)w["hwnd"]);
        }
        foreach (var w in wins)
        {
            string proc = ((string)w["process"]).ToLowerInvariant();
            foreach (var kw in keywords)
                if (proc.Contains(kw)) return new IntPtr((long)w["hwnd"]);
        }
        return IntPtr.Zero;
    }

    public static bool FocusWindow(IntPtr hwnd, bool maximize = false)
    {
        if (hwnd == IntPtr.Zero) return false;
        if (IsIconic(hwnd)) ShowWindow(hwnd, SW_RESTORE);
        ShowWindow(hwnd, maximize ? SW_MAXIMIZE : SW_SHOW);
        SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW);
        SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW);
        SwitchToThisWindow(hwnd, true);
        SetForegroundWindow(hwnd);
        return true;
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

    [DllImport("user32.dll")]
    private static extern bool IsHungAppWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern short GetAsyncKeyState(int vKey);

    public static Dictionary<string, object> GetPushToTalkState(string hotkey = "ctrl+space")
    {
        string norm = string.IsNullOrWhiteSpace(hotkey) ? "ctrl+space" : hotkey.Trim().ToLowerInvariant();
        int[] vks = norm switch
        {
            "alt+space" => [0x12, 0x20],
            "f8" => [0x77],
            "f9" => [0x78],
            "ctrl+shift+space" => [0x11, 0x10, 0x20],
            _ => [0x11, 0x20] // ctrl+space
        };

        bool pressed = true;
        foreach (int vk in vks)
        {
            if ((GetAsyncKeyState(vk) & 0x8000) == 0)
            {
                pressed = false;
                break;
            }
        }
        return new Dictionary<string, object>
        {
            ["pressed"] = pressed,
            ["hotkey"] = norm
        };
    }

    [DllImport("ntdll.dll")]
    private static extern int NtSetSystemInformation(int SystemInformationClass, ref int SystemInformation, int SystemInformationLength);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool OpenProcessToken(IntPtr ProcessHandle, uint DesiredAccess, out IntPtr TokenHandle);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool LookupPrivilegeValue(string? lpSystemName, string lpName, out LUID lpLuid);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool AdjustTokenPrivileges(IntPtr TokenHandle, bool DisableAllPrivileges, ref TOKEN_PRIVILEGES NewState, uint BufferLength, IntPtr PreviousState, IntPtr ReturnLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr hObject);

    [StructLayout(LayoutKind.Sequential)]
    private struct LUID
    {
        public uint LowPart;
        public int HighPart;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct TOKEN_PRIVILEGES
    {
        public uint PrivilegeCount;
        public LUID Luid;
        public uint Attributes;
    }

    public static List<Dictionary<string, object>> CheckHungWindows()
    {
        var hung = new List<Dictionary<string, object>>();
        foreach (var w in ListWindows())
        {
            long rawHwnd = (long)w["hwnd"];
            if (IsHungAppWindow(new IntPtr(rawHwnd)))
            {
                GetWindowThreadProcessId(new IntPtr(rawHwnd), out uint pid);
                hung.Add(new Dictionary<string, object>
                {
                    ["hwnd"] = rawHwnd,
                    ["pid"] = pid,
                    ["process"] = w["process"],
                    ["title"] = w["title"]
                });
            }
        }
        return hung;
    }

    public static Dictionary<string, object> PurgeStandbyMemory()
    {
        bool isAdmin = false;
        try
        {
            using var id = WindowsIdentity.GetCurrent();
            isAdmin = new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator);
        }
        catch { }

        if (!isAdmin)
        {
            return new Dictionary<string, object>
            {
                ["ok"] = false,
                ["reason"] = "requires_admin"
            };
        }

        IntPtr hToken = IntPtr.Zero;
        try
        {
            if (OpenProcessToken(Process.GetCurrentProcess().Handle, 0x0020 | 0x0008, out hToken))
            {
                if (LookupPrivilegeValue(null, "SeProfileSingleProcessPrivilege", out LUID luid))
                {
                    var tp = new TOKEN_PRIVILEGES { PrivilegeCount = 1, Luid = luid, Attributes = 0x00000002 };
                    AdjustTokenPrivileges(hToken, false, ref tp, 0, IntPtr.Zero, IntPtr.Zero);
                }
            }

            const int SystemMemoryListInformation = 80;
            int command = 4; // MemoryPurgeStandbyList
            int status = NtSetSystemInformation(SystemMemoryListInformation, ref command, sizeof(int));
            return new Dictionary<string, object>
            {
                ["ok"] = status == 0,
                ["ntstatus"] = status
            };
        }
        catch (Exception ex)
        {
            return new Dictionary<string, object>
            {
                ["ok"] = false,
                ["error"] = ex.Message
            };
        }
        finally
        {
            if (hToken != IntPtr.Zero) CloseHandle(hToken);
        }
    }

    public static bool LaunchChromeWithCdp(string profileDir, int port = 9222)
    {
        try
        {
            string[] candidates =
            {
                System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Google", "Chrome", "Application", "chrome.exe"),
                System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), "Google", "Chrome", "Application", "chrome.exe"),
                System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Google", "Chrome", "Application", "chrome.exe"),
            };
            string? chromeExe = Array.Find(candidates, System.IO.File.Exists);
            if (string.IsNullOrEmpty(chromeExe)) return false;

            if (!string.IsNullOrWhiteSpace(profileDir))
                System.IO.Directory.CreateDirectory(profileDir);

            var psi = new ProcessStartInfo
            {
                FileName = chromeExe,
                Arguments = $"--remote-debugging-port={port} --user-data-dir=\"{profileDir}\" --no-first-run",
                UseShellExecute = true
            };
            Process.Start(psi);
            return true;
        }
        catch
        {
            return false;
        }
    }

    public static bool SelectOsFileDialog(string filePath)
    {
        if (string.IsNullOrWhiteSpace(filePath)) return false;
        IntPtr targetDialog = IntPtr.Zero;
        EnumWindows((hwnd, _) =>
        {
            if (!IsWindowVisible(hwnd)) return true;
            var cls = new StringBuilder(64);
            GetClassName(hwnd, cls, cls.Capacity);
            if (cls.ToString() == "#32770")
            {
                var title = new StringBuilder(256);
                GetWindowText(hwnd, title, title.Capacity);
                string t = title.ToString().ToLowerInvariant();
                if (t.Contains("open") || t.Contains("mở") || t.Contains("chọn") || t.Contains("save") || t.Contains("upload"))
                {
                    targetDialog = hwnd;
                    return false;
                }
            }
            return true;
        }, IntPtr.Zero);

        if (targetDialog == IntPtr.Zero) return false;
        FocusWindow(targetDialog, maximize: false);
        Thread.Sleep(120);
        TypeUnicode(filePath);
        Thread.Sleep(80);
        SendHotkey(new[] { "enter" });
        return true;
    }

    public static bool SnapWindow(IntPtr hwnd, string position)
    {
        if (hwnd == IntPtr.Zero) return false;
        var wa = Screen.PrimaryScreen?.WorkingArea ?? new System.Drawing.Rectangle(0, 0, 1920, 1040);
        int x0 = wa.X, y0 = wa.Y, w = wa.Width, h = wa.Height;

        var (tx, ty, tw, th) = (position ?? "left_half").ToLowerInvariant() switch
        {
            "right_half" => (x0 + w / 2, y0, w - w / 2, h),
            "left_two_thirds" => (x0, y0, (int)(w * 0.67), h),
            "right_one_third" => (x0 + (int)(w * 0.67), y0, w - (int)(w * 0.67), h),
            "left_third" => (x0, y0, w / 3, h),
            "center_third" => (x0 + w / 3, y0, w / 3, h),
            "right_third" => (x0 + 2 * (w / 3), y0, w - 2 * (w / 3), h),
            "top_left" => (x0, y0, w / 2, h / 2),
            "top_right" => (x0 + w / 2, y0, w - w / 2, h / 2),
            "bottom_left" => (x0, y0 + h / 2, w / 2, h - h / 2),
            "bottom_right" => (x0 + w / 2, y0 + h / 2, w - w / 2, h - h / 2),
            "top_half" => (x0, y0, w, h / 2),
            "bottom_half" => (x0, y0 + h / 2, w, h - h / 2),
            _ => (x0, y0, w / 2, h)
        };

        ShowWindow(hwnd, SW_RESTORE);
        Thread.Sleep(50);
        SetWindowPos(hwnd, HWND_TOP, tx, ty, tw, th, SWP_SHOWWINDOW);
        FocusWindow(hwnd, maximize: false);
        return true;
    }
}
