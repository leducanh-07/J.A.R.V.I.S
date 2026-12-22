<#
.SYNOPSIS
Registers or removes the elevated Windows Scheduled Task 'JARVIS_System_Daemon'
so J.A.R.V.I.S. can launch cleanly at user logon with Administrator privileges (-RunLevel Highest).
Uses only official Windows Task Scheduler & standard UAC elevation (never bypasses security).
#>
param(
    [ValidateSet("Install", "Uninstall", "Status")]
    [string]$Action = "Install"
)

$TaskName = "JARVIS_System_Daemon"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VbsLauncher = Join-Path $RepoRoot "run_jarvis_silent.vbs"

$Principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
$IsAdmin = $Principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if ($Action -eq "Status") {
    $Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($null -eq $Task) {
        Write-Output "NOT_INSTALLED"
        exit 0
    }
    Write-Output ("INSTALLED|" + $Task.State + "|" + $Task.Principal.RunLevel)
    exit 0
}

if (-not $IsAdmin) {
    Write-Error "Administrator privileges are required to $Action Scheduled Task '$TaskName'. Run this script in an elevated PowerShell prompt or execute '.\venv\Scripts\python.exe jarvis_ctl.py elevate'."
    exit 1
}

if ($Action -eq "Uninstall") {
    $Existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($null -ne $Existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Output "Removed Scheduled Task '$TaskName' successfully."
    } else {
        Write-Output "Scheduled Task '$TaskName' is not installed."
    }
    exit 0
}

if (-not (Test-Path $VbsLauncher)) {
    Write-Error "Launcher script not found at '$VbsLauncher'."
    exit 1
}

$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$TaskAction = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "`"$VbsLauncher`"" -WorkingDirectory $RepoRoot
$TaskTrigger = New-ScheduledTaskTrigger -AtLogOn -User $CurrentUser
$TaskPrincipal = New-ScheduledTaskPrincipal -UserId $CurrentUser -LogonType Interactive -RunLevel Highest
$TaskSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $TaskAction `
    -Trigger $TaskTrigger `
    -Principal $TaskPrincipal `
    -Settings $TaskSettings `
    -Description "J.A.R.V.I.S. 3.0 Elevated Workstation Daemon" `
    -Force | Out-Null

Write-Output "Installed Scheduled Task '$TaskName' (-RunLevel Highest) for '$CurrentUser'."
exit 0
