<#
.SYNOPSIS
    Runs inside the Windows guest at FirstLogon: trims services, enables the WebDAV Z:\ mount,
    and starts PocketWinShell.exe at logon.

.NOTES
    Deliberately does NOT replace the Winlogon shell. Replacing the shell with a console app was
    tried and cost us every logon: with `Shell = PocketWinShell.exe` and `AutoRestartShell = 0`,
    a shell that fails to start leaves a bare black desktop with no task manager, no recovery and
    no way back in. It also coincides with the guest wedging forever on "Getting Windows ready"
    (static disk, saturated CPU) at the next boot.

    Starting the shell from the Run key gives the same result - games come up over a blank desktop -
    while leaving explorer.exe intact, so a failure costs one missing window instead of the machine.
#>
$ErrorActionPreference = "Continue"
$LogFile = "C:\PocketWin\post-strip.log"
Start-Transcript -Path $LogFile -Append

Write-Host "[PocketWin] Applying in-guest optimizations..."

# 1. Pin explorer.exe as the shell, even if an older post-strip run changed it.
$WinlogonKey = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
Set-ItemProperty -Path $WinlogonKey -Name "Shell" -Value "explorer.exe" -Type String
Set-ItemProperty -Path $WinlogonKey -Name "AutoRestartShell" -Value 1 -Type DWord

# 2. Disable only services that cannot be needed to reach a logged-in desktop.
#    Update / telemetry / superfetch / theming services are deliberately left alone for now: they
#    are the prime suspects for a logon that waits forever, and the image has to boot reliably
#    before it gets aggressively thin. Get it booting, then trim further.
$ServicesToDisable = @(
    "Spooler",              # Print Spooler
    "WSearch",              # Search Indexing
    "DiagTrack",            # Telemetry
    "dmwappushservice",     # WAP push
    "MapsBroker",
    "lfsvc",                # Geolocation
    "XblAuthManager",
    "XblGameSave",
    "XboxNetApiSvc",
    "WMPNetworkSvc",
    "RemoteRegistry",
    "TabletInputService"
)

foreach ($svc in $ServicesToDisable) {
    if (Get-Service -Name $svc -ErrorAction SilentlyContinue) {
        Stop-Service -Name $svc -Force -ErrorAction SilentlyContinue
        Set-Service -Name $svc -StartupType Disabled -ErrorAction SilentlyContinue
    }
}

# 3. Enable WebClient so Windows can mount PocketWin's in-process WebDAV server as Z:\
if (Get-Service -Name "WebClient" -ErrorAction SilentlyContinue) {
    Set-Service -Name "WebClient" -StartupType Automatic
    Start-Service -Name "WebClient" -ErrorAction SilentlyContinue
}

# Allow Basic/HTTP WebDAV auth on the private QEMU SLIRP link (10.0.2.2)
$WebClientReg = "HKLM:\SYSTEM\CurrentControlSet\Services\WebClient\Parameters"
if (Test-Path $WebClientReg) {
    Set-ItemProperty -Path $WebClientReg -Name "BasicAuthLevel" -Value 2 -Type DWord
    Set-ItemProperty -Path $WebClientReg -Name "FileSizeLimitInBytes" -Value 4294967295 -Type DWord
}

# 4. Disable hibernation and visual animations
powercfg /hibernate off

# Suppress the "Networks" flyout. On first logon Windows pops the network-discovery prompt, and it
# opens *over* the running game because our shell never takes focus away from it. This key is HKLM,
# so it has to be set here - a standard user cannot write it later.
New-Item -Path "HKLM:\SYSTEM\CurrentControlSet\Control\Network" -Force | Out-Null
Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\Network" -Name "NewNetworkWindowOff" -Value 1 -Type DWord
# The guest sits on QEMU's SLIRP link, which Windows classifies as an unidentified public network;
# marking it private keeps discovery prompts and firewall blocks from interfering with the share.
try {
    Get-NetConnectionProfile -ErrorAction Stop | Set-NetConnectionProfile -NetworkCategory Private -ErrorAction Stop
} catch {
    Write-Host ("[PocketWin] Network profile left unchanged: " + $_.Exception.Message)
}

$VisualFxKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects"
New-Item -Path $VisualFxKey -Force | Out-Null
Set-ItemProperty -Path $VisualFxKey -Name "VisualFXSetting" -Value 2 -Type DWord

# 5. Install any staged offline Unity runtimes (VC++ AIO, DirectX Jun 2010, SPICE Guest Tools)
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

# 6. Start the PocketWin shell at every logon via the Run key instead of replacing Winlogon's shell.
$RunKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run"
New-Item -Path $RunKey -Force | Out-Null
Set-ItemProperty -Path $RunKey -Name "PocketWinShell" -Value "C:\PocketWin\PocketWinShell.exe" -Type String

Write-Host "[PocketWin] Shell registered in the Run key; explorer.exe retained as the Winlogon shell."
Write-Host ("[PocketWin] Winlogon Shell value now: " + (Get-ItemProperty $WinlogonKey -Name Shell).Shell)
Stop-Transcript
