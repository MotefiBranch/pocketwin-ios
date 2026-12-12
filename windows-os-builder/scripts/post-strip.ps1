<#
.SYNOPSIS
    Runs inside the stripped Windows guest at FirstLogon to replace Explorer
    with PocketWinShell.exe, disable background services, and enable WebDAV Z:\.
#>
$ErrorActionPreference = "Continue"
$LogFile = "C:\PocketWin\post-strip.log"
Start-Transcript -Path $LogFile -Append

Write-Host "[PocketWin] Applying in-guest ultra-barebones optimization..."

# 1. Disable non-essential background services
$ServicesToDisable = @(
    "wuauserv",     # Windows Update
    "UsoSvc",       # Update Orchestrator
    "WinDefend",    # Defender (if present)
    "WdNisSvc",
    "Sense",
    "WSearch",      # Search Indexing
    "Spooler",      # Print Spooler
    "DiagTrack",    # Telemetry
    "dmwappushservice",
    "SysMain",      # Superfetch
    "Themes",       # Desktop Themes
    "BITS",         # Background Intelligent Transfer
    "MapsBroker",
    "lfsvc",        # Geolocation
    "XblAuthManager",
    "XblGameSave",
    "XboxNetApiSvc"
)

foreach ($svc in $ServicesToDisable) {
    if (Get-Service -Name $svc -ErrorAction SilentlyContinue) {
        Stop-Service -Name $svc -Force -ErrorAction SilentlyContinue
        Set-Service -Name $svc -StartupType Disabled -ErrorAction SilentlyContinue
    }
}

# 2. Enable WebClient service so Windows can mount PocketWin's in-process WebDAV server as Z:\
if (Get-Service -Name "WebClient" -ErrorAction SilentlyContinue) {
    Set-Service -Name "WebClient" -StartupType Automatic
    Start-Service -Name "WebClient" -ErrorAction SilentlyContinue
}

# Allow Basic/HTTP WebDAV auth on private QEMU SLIRP link (10.0.2.2)
$WebClientReg = "HKLM:\SYSTEM\CurrentControlSet\Services\WebClient\Parameters"
if (Test-Path $WebClientReg) {
    Set-ItemProperty -Path $WebClientReg -Name "BasicAuthLevel" -Value 2 -Type DWord
    Set-ItemProperty -Path $WebClientReg -Name "FileSizeLimitInBytes" -Value 4294967295 -Type DWord
}

# 3. Disable hibernation, pagefile bloat, and visual animations
powercfg /hibernate off
powercfg /setactive 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c 2>$null

$VisualFxKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects"
New-Item -Path $VisualFxKey -Force | Out-Null
Set-ItemProperty -Path $VisualFxKey -Name "VisualFXSetting" -Value 2 -Type DWord

# 4. Install any staged offline Unity runtimes (VC++ AIO, DirectX Jun 2010, SPICE Guest Tools)
$RuntimeDir = "C:\PocketWin\Runtimes"
if (Test-Path "$RuntimeDir\VC_redist.x64.exe") {
    Start-Process -Wait -FilePath "$RuntimeDir\VC_redist.x64.exe" -ArgumentList "/install /quiet /norestart"
}
if (Test-Path "$RuntimeDir\VC_redist.x86.exe") {
    Start-Process -Wait -FilePath "$RuntimeDir\VC_redist.x86.exe" -ArgumentList "/install /quiet /norestart"
}
if (Test-Path "$RuntimeDir\DXSETUP.exe") {
    Start-Process -Wait -FilePath "$RuntimeDir\DXSETUP.exe" -ArgumentList "/silent"
}
if (Test-Path "$RuntimeDir\spice-guest-tools.exe") {
    Start-Process -Wait -FilePath "$RuntimeDir\spice-guest-tools.exe" -ArgumentList "/S"
}

# 5. Replace Windows Explorer shell with PocketWinShell.exe
$WinlogonKey = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
Set-ItemProperty -Path $WinlogonKey -Name "Shell" -Value "C:\PocketWin\PocketWinShell.exe" -Type String
Set-ItemProperty -Path $WinlogonKey -Name "AutoRestartShell" -Value 0 -Type DWord

Write-Host "[PocketWin] Shell replaced with C:\PocketWin\PocketWinShell.exe."
Stop-Transcript
