Set WshShell = CreateObject("WScript.Shell")
' Chay run_jarvis.bat o che do an hoan toan (0 = Hidden window)
WshShell.Run "cmd /c """ & CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName) & "\run_jarvis.bat""", 0, False
