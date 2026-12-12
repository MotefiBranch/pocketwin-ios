<#
.SYNOPSIS
    Offline DISM Windows ISO/WIM stripper and PocketWin payload injector.
.DESCRIPTION
    Mounts a Tiny10 x64 or Windows 10 IoT LTSC x64 install.wim/install.esd,
    removes Appx packages and unneeded Windows capabilities while preserving
    Win32 GUI, DirectX, Audio, WoW64, and WebDAV, runs WinSxS ResetBase cleanup,
    and injects PocketWinShell.exe, post-strip.ps1, and autounattend.xml.
.EXAMPLE
    .\strip-offline-wim.ps1 -IsoPath .\tiny10_21H2_x64_beta_1.iso
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory = $true)]
    [string]$IsoPath,

    [string]$WorkDir = "$PSScriptRoot\..\build",

    [int]$ImageIndex = 1,

    [string]$RuntimesDir = "$PSScriptRoot\..\runtimes",

    [switch]$ForceCopy
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin -and -not $WhatIfPreference) {
    throw "Administrator elevation is required for DISM. Please run this script from an Administrator PowerShell window."
}

if (-not (Test-Path $IsoPath)) {
    throw "ISO file not found: $IsoPath"
}

$ShellExe = Resolve-Path "$PSScriptRoot\..\shell\PocketWinShell.exe" -ErrorAction SilentlyContinue
if (-not $ShellExe) {
    throw "PocketWinShell.exe not found. Compile windows-os-builder\shell\PocketWinShell.cpp first."
}

$IsoFullPath = (Resolve-Path $IsoPath).Path
$IsoWork = [System.IO.Path]::GetFullPath((Join-Path $WorkDir "iso_root")).TrimEnd('\')
$MountDir = [System.IO.Path]::GetFullPath((Join-Path $WorkDir "wim_mount")).TrimEnd('\')
New-Item -ItemType Directory -Force -Path $IsoWork, $MountDir | Out-Null

$existingSourceImg = (Test-Path (Join-Path $IsoWork "sources\install.wim")) -or (Test-Path (Join-Path $IsoWork "sources\install.esd"))
if ($ForceCopy -or -not $existingSourceImg) {
    Write-Host "[PocketWin] Mounting ISO: $IsoFullPath"
    $disk = Mount-DiskImage -ImagePath $IsoFullPath -PassThru
    try {
        $vol = $null
        for ($i = 0; $i -lt 10; $i++) {
            $vol = Get-DiskImage -ImagePath $IsoFullPath | Get-Volume -ErrorAction SilentlyContinue | Where-Object { $_.DriveLetter } | Select-Object -First 1
            if ($vol) { break }
            Start-Sleep -Milliseconds 300
        }
        if (-not $vol -or -not $vol.DriveLetter) {
            throw "Failed to obtain drive letter for mounted ISO: $IsoFullPath"
        }
        $driveRoot = "$($vol.DriveLetter):\"
        Write-Host "[PocketWin] Copying ISO contents from $driveRoot to $IsoWork..."
        if ($PSCmdlet.ShouldProcess($IsoWork, "Copy ISO contents")) {
            & robocopy "$($vol.DriveLetter):\\" "$IsoWork" /E /NFL /NDL /NJH /NJS
            if ($LASTEXITCODE -ge 8) {
                throw "robocopy failed with exit code $LASTEXITCODE"
            }
        }
    } finally {
        Dismount-DiskImage -ImagePath $IsoFullPath | Out-Null
    }
} else {
    Write-Host "[PocketWin] Using existing extracted ISO contents at $IsoWork (pass -ForceCopy to re-extract)."
}

Get-ChildItem -Path $IsoWork -Recurse | ForEach-Object {
    if ($_.Attributes -band [IO.FileAttributes]::ReadOnly) {
        $_.Attributes = $_.Attributes -band (-bnot [IO.FileAttributes]::ReadOnly)
    }
}

$WimPath = Join-Path $IsoWork "sources\install.wim"
$EsdPath = Join-Path $IsoWork "sources\install.esd"
if (-not (Test-Path $WimPath) -and (Test-Path $EsdPath)) {
    Write-Host "[PocketWin] Converting install.esd -> install.wim (index $ImageIndex)..."
    if ($PSCmdlet.ShouldProcess($WimPath, "Export ESD to WIM")) {
        & dism /Export-Image /SourceImageFile:"$EsdPath" /SourceIndex:$ImageIndex /DestinationImageFile:"$WimPath" /Compress:max /CheckIntegrity
        if ($LASTEXITCODE -ne 0) {
            throw "dism /Export-Image failed with exit code $LASTEXITCODE"
        }
        Remove-Item $EsdPath -Force
        $ImageIndex = 1
    }
}

if (-not (Test-Path $WimPath) -and -not $WhatIfPreference) {
    throw "Neither install.wim nor install.esd found under $IsoWork\sources."
}

if ($PSCmdlet.ShouldProcess($WimPath, "Mount, strip, inject PocketWinShell, and commit")) {
    & dism /Mount-Image /ImageFile:"$WimPath" /Index:$ImageIndex /MountDir:"$MountDir"
    if ($LASTEXITCODE -ne 0) {
        throw "dism /Mount-Image failed with exit code $LASTEXITCODE"
    }
    $committed = $false
    try {
        $ErrorActionPreference = "Continue"

        Write-Host "[PocketWin] Removing consumer Appx bloat (allowlist - never OOBE/shell)..."
        # Allowlist, not a keep-list. Removing every package except a few killed OOBE outright
        # ("Windows could not configure one or more system components") because packages such as
        # CloudExperienceHost and OOBENetworkConnectionFlow are part of setup itself. Only these
        # explicitly named consumer apps are safe to drop.
        $removePattern = "Microsoft\.Xbox|Microsoft\.Bing|Microsoft\.Zune|" +
            "Microsoft\.MicrosoftSolitaireCollection|Microsoft\.MicrosoftOfficeHub|" +
            "Microsoft\.GetHelp|Microsoft\.Getstarted|Microsoft\.SkypeApp|" +
            "Microsoft\.YourPhone|Microsoft\.WindowsMaps|Microsoft\.WindowsFeedbackHub|" +
            "Microsoft\.MixedReality\.Portal|Microsoft\.OneConnect|Microsoft\.People|" +
            "Microsoft\.WindowsAlarms|Microsoft\.WindowsCamera|Microsoft\.WindowsCommunicationsApps"
        $appxLines = & dism /Image:"$MountDir" /Get-ProvisionedAppxPackages | Select-String "PackageName :"
        foreach ($line in @($appxLines)) {
            if (-not $line) { continue }
            $pkg = ($line.ToString() -split ":")[1].Trim()
            if ($pkg -and $pkg -match $removePattern) {
                & dism /Image:"$MountDir" /Remove-ProvisionedAppxPackage /PackageName:"$pkg" | Out-Null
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
            & dism /Image:"$MountDir" /Remove-Capability /CapabilityName:"$cap" 2>$null | Out-Null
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
        & dism /Image:"$MountDir" /Cleanup-Image /StartComponentCleanup /ResetBase | Out-Null

        Write-Host "[PocketWin] Copying autounattend.xml into ISO root..."
        Copy-Item "$PSScriptRoot\..\unattend\autounattend.xml" (Join-Path $IsoWork "autounattend.xml") -Force

        $ErrorActionPreference = "Stop"
        & dism /Unmount-Image /MountDir:"$MountDir" /Commit
        if ($LASTEXITCODE -ne 0) {
            throw "dism /Unmount-Image /Commit failed with exit code $LASTEXITCODE"
        }
        $committed = $true
    } finally {
        $ErrorActionPreference = "Stop"
        if (-not $committed) {
            & dism /Unmount-Image /MountDir:"$MountDir" /Discard 2>$null | Out-Null
        }
    }
}

Write-Host "[PocketWin] Stripped Windows source directory ready at: $IsoWork"
Write-Host "[PocketWin] Next: package $IsoWork into a bootable ISO (oscdimg / ImgBurn) and install into a 20GB dynamic QCOW2."
