import sys, os, win32gui
sys.path.insert(0, os.path.abspath("."))
from jarvis.tools.window_tool import get_all_active_windows

wins = get_all_active_windows()
for w in wins:
    r = win32gui.GetWindowRect(w['hwnd'])
    print(f"{w['hwnd']}: '{w['title']}' ({w['state']}) rect={r}")
