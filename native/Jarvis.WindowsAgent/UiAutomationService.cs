using System;
using System.Collections.Generic;
using System.Threading;
using System.Windows;
using System.Windows.Automation;

namespace Jarvis.WindowsAgent;

public static class UiAutomationService
{
    private static T RunSta<T>(Func<T> action)
    {
        if (Thread.CurrentThread.GetApartmentState() == ApartmentState.STA)
            return action();

        T? result = default;
        Exception? err = null;
        var thread = new Thread(() =>
        {
            NativeInput.AttachInputDesktop();
            try { result = action(); }
            catch (Exception ex) { err = ex; }
        });
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
        thread.Join();
        if (err != null) throw err;
        return result!;
    }

    public static List<Dictionary<string, object>> InspectElements(IntPtr hwnd, int maxItems = 60, int maxDepth = 7)
    {
        return RunSta(() => InspectElementsInternal(hwnd, maxItems, maxDepth));
    }

    private static List<Dictionary<string, object>> InspectElementsInternal(IntPtr hwnd, int maxItems, int maxDepth)
    {
        NativeInput.AttachInputDesktop();
        var results = new List<Dictionary<string, object>>();
        if (hwnd == IntPtr.Zero) hwnd = NativeInput.GetForegroundWindow();
        if (hwnd == IntPtr.Zero)
        {
            var wins = NativeInput.ListWindows();
            foreach (var w in wins)
            {
                string title = (string)w["title"];
                if (!string.Equals(title, "Program Manager", StringComparison.OrdinalIgnoreCase))
                {
                    hwnd = new IntPtr((long)w["hwnd"]);
                    break;
                }
            }
        }
        if (hwnd == IntPtr.Zero) return results;

        try
        {
            var root = AutomationElement.FromHandle(hwnd);
            if (root == null) return results;
            WalkTree(root, 0, maxDepth, maxItems, results);
        }
        catch { }

        return results;
    }

    private static void WalkTree(AutomationElement node, int depth, int maxDepth, int maxItems, List<Dictionary<string, object>> acc)
    {
        if (depth > maxDepth || acc.Count >= maxItems) return;

        try
        {
            var current = node.Current;
            string name = (current.Name ?? "").Trim();
            var rect = current.BoundingRectangle;

            if (!string.IsNullOrEmpty(name) && !rect.IsEmpty && rect.Width > 4 && rect.Height > 4 && !current.IsOffscreen)
            {
                string ctrlType = current.ControlType?.ProgrammaticName?.Replace("ControlType.", "") ?? "Unknown";
                if (ctrlType is "Button" or "ListItem" or "TreeItem" or "TabItem" or "MenuItem" or "Edit" or "Hyperlink" or "Text" or "Group")
                {
                    int cx = (int)(rect.Left + rect.Width / 2.0);
                    int cy = (int)(rect.Top + rect.Height / 2.0);
                    acc.Add(new Dictionary<string, object>
                    {
                        ["name"] = name,
                        ["type"] = ctrlType,
                        ["x"] = cx,
                        ["y"] = cy,
                        ["rect"] = new[] { (int)rect.Left, (int)rect.Top, (int)rect.Right, (int)rect.Bottom }
                    });
                }
            }

            if (acc.Count >= maxItems) return;
            var walker = TreeWalker.ControlViewWalker;
            var child = walker.GetFirstChild(node);
            while (child != null && acc.Count < maxItems)
            {
                WalkTree(child, depth + 1, maxDepth, maxItems, acc);
                child = walker.GetNextSibling(child);
            }
        }
        catch { }
    }

    public static List<Dictionary<string, object>> ListSpotifyLibrary()
    {
        IntPtr hwnd = NativeInput.FindWindowByQuery("spotify");
        if (hwnd == IntPtr.Zero) return [];

        NativeInput.FocusWindow(hwnd, maximize: true);
        System.Threading.Thread.Sleep(250);

        var elements = InspectElements(hwnd, maxItems: 140, maxDepth: 12);
        var items = new List<Dictionary<string, object>>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        foreach (var el in elements)
        {
            string name = (string)el["name"];
            string type = (string)el["type"];
            int x = (int)el["x"];
            int y = (int)el["y"];

            // Spotify "Your Library" sits in the left sidebar (x < 430, 180 <= y <= 960); exclude container Groups (e.g. "Main")
            if (x < 430 && y >= 180 && y <= 960 && type is "ListItem" or "TreeItem" or "Button")
            {
                string clean = name.Split('\n')[0].Trim();
                if (clean.Length < 3) continue;
                if (clean.Equals("Main", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Home", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Search", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Navigation", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Your Library", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Collapse Your Library", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Expand Your Library", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Create playlist or folder", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Filter", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Playlists", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Artists", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Downloaded", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Recents", StringComparison.OrdinalIgnoreCase) ||
                    clean.Equals("Create", StringComparison.OrdinalIgnoreCase))
                    continue;

                if (seen.Add(clean))
                {
                    items.Add(new Dictionary<string, object>
                    {
                        ["title"] = clean,
                        ["type"] = type,
                        ["x"] = Math.Max(140, Math.Min(x, 220)),
                        ["y"] = y
                    });
                }
            }
        }
        return items;
    }

    public static Dictionary<string, object>? FindElement(string query, string? windowQuery = null)
    {
        IntPtr hwnd = string.IsNullOrWhiteSpace(windowQuery)
            ? NativeInput.GetForegroundWindow()
            : NativeInput.FindWindowByQuery(windowQuery);

        var elements = InspectElements(hwnd, maxItems: 120, maxDepth: 10);
        string q = (query ?? "").Trim().ToLowerInvariant();
        if (string.IsNullOrEmpty(q)) return null;

        // Exact match first, then substring match prioritizing interactive controls
        Dictionary<string, object>? best = null;
        foreach (var el in elements)
        {
            string name = ((string)el["name"]).ToLowerInvariant();
            if (name == q) return el;
            if (best == null && (name.Contains(q) || q.Contains(name)))
                best = el;
        }
        return best;
    }

    public static Dictionary<string, object> ClickElement(string query, string? windowQuery = null, int clicks = 1)
    {
        var el = FindElement(query, windowQuery);
        if (el == null)
            return new Dictionary<string, object> { ["found"] = false };

        int x = (int)el["x"];
        int y = (int)el["y"];
        NativeInput.Click(x, y, "left", clicks);
        return new Dictionary<string, object>
        {
            ["found"] = true,
            ["name"] = el["name"],
            ["type"] = el["type"],
            ["x"] = x,
            ["y"] = y
        };
    }
}
