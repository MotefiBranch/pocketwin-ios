<#
.SYNOPSIS
    Offline DISM Windows ISO/WIM stripper and PocketWin payload injector.
.DESCRIPTION
    Mounts a Tiny10 x64 or Windows 10 IoT LTSC x64 install.wim/install.esd,
    removes Appx packages and unneeded Windows capabilities while preserving
    Win32 GUI, DirectX, Audio, WoW64, and WebDAV, runs WinSxS ResetBase cleanup,
    and injects PocketWinShell.exe, post-strip.ps1, and autounattend.xml.
.EXAMPLE
    .\strip-offline-wim.ps1 -IsoPath D:\tiny10_x64.iso -WorkDir C:\PocketWinBuild
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory = $true)]
    [string]$IsoPath,

    [string]$WorkDir = "$PSScriptRoot\..\build",

    [int]$ImageIndex = 1,

    [string]$RuntimesDir = "$PSScriptRoot\..\runtimes"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not (Test-Path $IsoPath)) {
    throw "ISO file not found: $IsoPath"
}

$ShellExe = Resolve-Path "$PSScriptRoot\..\shell\PocketWinShell.exe" -ErrorAction SilentlyContinue
if (-not $ShellExe) {
    throw "PocketWinShell.exe not found. Compile windows-os-builder\shell\PocketWinShell.cpp first."
}

$IsoWork = Join-Path $WorkDir "iso_root"
$MountDir = Join-Path $WorkDir "wim_mount"
New-Item -ItemType Directory -Force -Path $IsoWork, $MountDir | Out-Null

Write-Host "[PocketWin] Mounting ISO: $IsoPath"
$disk = Mount-DiskImage -ImagePath (Resolve-Path $IsoPath) -PassThru
try {
    $driveLetter = ($disk | Get-Volume).DriveLetter + ":"
    Write-Host "[PocketWin] Copying ISO contents from $driveLetter to $IsoWork..."
    if ($PSCmdlet.ShouldProcess($IsoWork, "Copy ISO contents")) {
        robocopy "$driveLetter\" "$IsoWork\" /E /NFL /NDL /NJH /NJS | Out-Null
        Get-ChildItem -Path $IsoWork -Recurse | ForEach-Object {
            if ($_.Attributes -band [IO.FileAttributes]::ReadOnly) {
                $_.Attributes = $_.Attributes -band (-bnot [IO.FileAttributes]::ReadOnly)
            }
        }
    }
} finally {
    Dismount-DiskImage -ImagePath (Resolve-Path $IsoPath) | Out-Null
}

$WimPath = Join-Path $IsoWork "sources\install.wim"
$EsdPath = Join-Path $IsoWork "sources\install.esd"
if (-not (Test-Path $WimPath) -and (Test-Path $EsdPath)) {
    Write-Host "[PocketWin] Converting install.esd -> install.wim (index $ImageIndex)..."
    if ($PSCmdlet.ShouldProcess($WimPath, "Export ESD to WIM")) {
        dism /Export-Image /SourceImageFile:"$EsdPath" /SourceIndex:$ImageIndex /DestinationImageFile:"$WimPath" /Compress:max /CheckIntegrity
        Remove-Item $EsdPath -Force
        $ImageIndex = 1
    }
}

if (-not (Test-Path $WimPath) -and -not $WhatIfPreference) {
    throw "Neither install.wim nor install.esd found under $IsoWork\sources."
}

if ($PSCmdlet.ShouldProcess($WimPath, "Mount, strip, inject PocketWinShell, and commit")) {
    dism /Mount-Image /ImageFile:"$WimPath" /Index:$ImageIndex /MountDir:"$MountDir"
    try {
        Write-Host "[PocketWin] Removing provisioned Appx bloat..."
        $appxList = dism /Image:"$MountDir" /Get-ProvisionedAppxPackages | Select-String "PackageName :" | ForEach-Object {
            ($_ -split ":")[1].Trim()
        }
        foreach ($pkg in $appxList) {
            if ($pkg -notmatch "VCLibs|DesktopAppInstaller") {
                dism /Image:"$MountDir" /Remove-ProvisionedAppxPackage /PackageName:"$pkg" | Out-Null
            }
        }

        Write-Host "[PocketWin] Removing non-gaming Windows capabilities..."
        $removeCaps = @(
            "Browser.InternetExplorer~~~~0.0.11.0",
            "MathRecognizer~~~~0.0.1.0",
            "App.StepsRecorder~~~~0.0.1.0",
            "App.Support.QuickAssist~~~~0.0.1.0",
            "Hello.Face.18967~~~~0.0.1.0",
            "Media.WindowsMediaPlayer~~~~0.0.12.0",
            "OneCoreUAP.OneSync~~~~0.0.1.0"
        )
        foreach ($cap in $removeCaps) {
            dism /Image:"$MountDir" /Remove-Capability /CapabilityName:"$cap" 2>$null | Out-Null
        }

        Write-Host "[PocketWin] Injecting C:\PocketWin payload..."
        $TargetPayload = Join-Path $MountDir "PocketWin"
        New-Item -ItemType Directory -Force -Path $TargetPayload | Out-Null
        Copy-Item $ShellExe (Join-Path $TargetPayload "PocketWinShell.exe") -Force
        Copy-Item "$PSScriptRoot\post-strip.ps1" (Join-Path $TargetPayload "post-strip.ps1") -Force

        if (Test-Path $RuntimesDir) {
            $RuntimeTarget = Join-Path $TargetPayload "Runtimes"
            New-Item -ItemType Directory -Force -Path $RuntimeTarget | Out-Null
            Copy-Item "$RuntimesDir\*" $RuntimeTarget -Recurse -Force
        }

        Write-Host "[PocketWin] Running WinSxS StartComponentCleanup /ResetBase..."
        dism /Image:"$MountDir" /Cleanup-Image /StartComponentCleanup /ResetBase

        Write-Host "[PocketWin] Copying autounattend.xml into ISO root..."
        Copy-Item "$PSScriptRoot\..\unattend\autounattend.xml" (Join-Path $IsoWork "autounattend.xml") -Force
    } finally {
        dism /Unmount-Image /MountDir:"$MountDir" /Commit
    }
}

Write-Host "[PocketWin] Stripped Windows source directory ready at: $IsoWork"
Write-Host "[PocketWin] Create bootable ISO using oscdimg or ImgBurn, then install into a 20GB dynamic QCOW2."
