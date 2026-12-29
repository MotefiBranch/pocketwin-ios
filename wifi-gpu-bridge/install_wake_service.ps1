param(
    [string]$GamePath = "G:\XLibrary\Post Nut Calamity\v0.4.2\Post Nut Calamity.exe",
    [int]$BridgePort = 9777,
    [int]$WakePort = 9778,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$BridgeDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $BridgeDir
$BridgeTaskName = "PocketWinBridge"
$WakeTaskName = "PocketWinWake"
$TokenFile = Join-Path $BridgeDir "wake_token.txt"
$BridgeScript = Join-Path $BridgeDir "gpu_bridge_server.py"
$WakeScript = Join-Path $BridgeDir "wake_service.py"
$WakeLog = Join-Path $BridgeDir "wake_service.log"
$BridgeLog = Join-Path $BridgeDir "gpu_bridge.log"

$IsAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)

if ($Uninstall) {
    foreach ($name in @($WakeTaskName, $BridgeTaskName)) {
        if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
            Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $name -Confirm:$false
            Write-Host "[PocketWin] Removed scheduled task: $name"
        }
    }
    if ($IsAdmin) {
        foreach ($rule in @("PocketWin GPU Bridge", "PocketWin Wake Service")) {
            Remove-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue
        }
        Write-Host "[PocketWin] Removed firewall rules."
    }
    Write-Host "[PocketWin] Uninstall complete."
    exit 0
}

# Resolve pythonw.exe (windowless) and python.exe
$PythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $PythonExe -or $PythonExe -match "WindowsApps\\python.exe") {
    $Candidate = "C:\Users\ducky\AppData\Local\Programs\Python\Python312\python.exe"
    if (Test-Path $Candidate) { $PythonExe = $Candidate }
}
if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    throw "Could not find Python 3 executable. Install Python 3 or update \$PythonExe."
}
$PythonW = Join-Path (Split-Path -Parent $PythonExe) "pythonw.exe"
if (-not (Test-Path $PythonW)) { $PythonW = $PythonExe }

# Generate or read shared secret wake token (gitignored)
if (-not (Test-Path $TokenFile)) {
    $bytes = New-Object byte[] 16
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $Token = ($bytes | ForEach-Object { $_.ToString("x2") }) -join ""
    Set-Content -Path $TokenFile -Value $Token -Encoding Ascii -NoNewline
} else {
    $Token = (Get-Content -Path $TokenFile -Raw).Trim()
}

# 1. On-demand interactive task: launches gpu_bridge_server.py ONLY when woken by PocketWin.
#    No logon/startup trigger! Exits cleanly when the phone disconnects (--exit-on-disconnect).
$BridgeArgs = "-u `"$BridgeScript`" --port $BridgePort --exit-on-disconnect"
if ($GamePath -and (Test-Path $GamePath)) {
    $BridgeArgs += " --game `"$GamePath`""
}
$BridgeAction = New-ScheduledTaskAction -Execute $PythonExe -Argument $BridgeArgs -WorkingDirectory $RepoRoot
$BridgePrincipal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$BridgeSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 0) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $BridgeTaskName `
    -Action $BridgeAction `
    -Principal $BridgePrincipal `
    -Settings $BridgeSettings `
    -Description "On-demand PocketWin Wi-Fi GPU Bridge (launched only when woken by iPhone)" `
    -Force | Out-Null

# 2. Hidden wake listener task: zero-GPU tiny TCP listener (port 9778) registered in Task Scheduler
#    (NOT the Startup folder), runs invisibly via pythonw.exe.
$WakeArgs = "`"$WakeScript`" --port $WakePort --bridge-port $BridgePort --task-name `"$BridgeTaskName`" --token-file `"$TokenFile`" --log-file `"$WakeLog`""
$WakeAction = New-ScheduledTaskAction -Execute $PythonW -Argument $WakeArgs -WorkingDirectory $BridgeDir
$WakeTrigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$WakeSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -Hidden `
    -ExecutionTimeLimit (New-TimeSpan -Hours 0) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $WakeTaskName `
    -Action $WakeAction `
    -Trigger $WakeTrigger `
    -Principal $BridgePrincipal `
    -Settings $WakeSettings `
    -Description "Lightweight token-authenticated wake trigger for PocketWin GPU Bridge" `
    -Force | Out-Null

# 3. Firewall rules (requires elevation; skipped gracefully otherwise)
if ($IsAdmin) {
    foreach ($entry in @(
        @{ Name = "PocketWin GPU Bridge"; Port = $BridgePort },
        @{ Name = "PocketWin Wake Service"; Port = $WakePort }
    )) {
        Remove-NetFirewallRule -DisplayName $entry.Name -ErrorAction SilentlyContinue
        New-NetFirewallRule `
            -DisplayName $entry.Name `
            -Direction Inbound `
            -Action Allow `
            -Protocol TCP `
            -LocalPort $entry.Port `
            -Profile Private | Out-Null
    }
    Write-Host "[PocketWin] Firewall rules added for Private network TCP $BridgePort and $WakePort."
} else {
    Write-Host "[PocketWin] NOTE: Not running as Admin, so firewall rules were not changed."
    Write-Host "            If Phone 2 cannot reach port $WakePort, re-run this script elevated once."
}

# Start the tiny wake listener right now (does NOT launch the game or GPU bridge).
Stop-ScheduledTask -TaskName $WakeTaskName -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300
Start-ScheduledTask -TaskName $WakeTaskName

$LanIP = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -like "192.168.*" -or $_.IPAddress -like "10.*" } | Select-Object -First 1).IPAddress
Write-Host ""
Write-Host "=== PocketWin Auto-Wake Installed ==="
Write-Host "  On-demand task : $BridgeTaskName (no startup trigger, exits on disconnect)"
Write-Host "  Wake service   : $WakeTaskName (hidden pythonw.exe, zero GPU, port $WakePort)"
Write-Host "  Host IP        : $LanIP"
Write-Host "  Bridge Port    : $BridgePort"
Write-Host "  Wake Port      : $WakePort"
Write-Host "  Wake Token     : $Token"
Write-Host ""
Write-Host "Enter that Wake Token once in PocketWin -> Setup -> Wi-Fi GPU Bridge."
Write-Host "To remove later: .\wifi-gpu-bridge\install_wake_service.ps1 -Uninstall"
