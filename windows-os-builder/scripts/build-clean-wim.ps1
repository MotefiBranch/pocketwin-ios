# Builds a clean install WIM from a stock/tiny10 ISO and injects the PocketWin payload.
#
# Deliberately does NOT strip components. Offline Appx removal is what broke OOBE
# ("Windows could not configure one or more system components") because packages such as
# CloudExperienceHost and OOBENetworkConnectionFlow are part of setup itself. Stripping is
# deferred to C:\PocketWin\post-strip.ps1, which runs at FirstLogon where it cannot break setup.
#
# Needs no Administrator: wimlib reads the ISO's install.esd and rewrites the WIM directly.
#
#   powershell -ExecutionPolicy Bypass -File build-clean-wim.ps1 `
#       -IsoPath "H:\Ai Projects\Antigravity\ios emulation\tiny10_21H2_x64_beta_1.iso" `
#       -OutWim  "H:\pw-build\install-clean.wim"
param(
    [Parameter(Mandatory = $true)][string]$IsoPath,
    [string]$OutWim = "H:\pw-build\install-clean.wim",
    [string]$Wimlib = "H:\pw-build\tools\wimlib-imagex.exe",
    [string]$PayloadDir = ""
)
$ErrorActionPreference = "Stop"

if (-not (Test-Path $IsoPath))  { throw "ISO not found: $IsoPath" }
if (-not (Test-Path $Wimlib))   { throw "wimlib not found: $Wimlib" }
if (-not $PayloadDir) {
    $PayloadDir = Join-Path $PSScriptRoot "..\shell"
    $PostStrip  = Join-Path $PSScriptRoot "post-strip.ps1"
} else {
    $PostStrip = Join-Path $PayloadDir "post-strip.ps1"
}

Write-Host "[PocketWin] Mounting $IsoPath..."
Mount-DiskImage -ImagePath $IsoPath | Out-Null
try {
    Start-Sleep -Seconds 2
    $letter = (Get-DiskImage -ImagePath $IsoPath | Get-Volume).DriveLetter
    if (-not $letter) { throw "ISO did not mount with a drive letter." }

    $src = @("install.esd", "install.wim") |
        ForEach-Object { Join-Path "${letter}:\sources" $_ } |
        Where-Object { Test-Path $_ } |
        Select-Object -First 1
    if (-not $src) { throw "Neither install.esd nor install.wim found under ${letter}:\sources" }

    $staged = Join-Path ([System.IO.Path]::GetTempPath()) "pw-src" (Split-Path $src -Leaf)
    New-Item -ItemType Directory -Force -Path (Split-Path $staged) | Out-Null
    Write-Host "[PocketWin] Copying $(Split-Path $src -Leaf) out of the ISO..."
    Copy-Item $src $staged -Force
} finally {
    Dismount-DiskImage -ImagePath $IsoPath | Out-Null
}

Write-Host "[PocketWin] Exporting image 1 -> $OutWim (LZX)..."
if (Test-Path $OutWim) { Remove-Item $OutWim -Force }
& $Wimlib export $staged 1 $OutWim --compress=LZX
if ($LASTEXITCODE -ne 0) { throw "wimlib export failed ($LASTEXITCODE)" }

$shell = Join-Path $PayloadDir "PocketWinShell.exe"
if (-not (Test-Path $shell)) { throw "PocketWinShell.exe not found: $shell" }
if (-not (Test-Path $PostStrip)) { throw "post-strip.ps1 not found: $PostStrip" }

Write-Host "[PocketWin] Injecting C:\PocketWin payload..."
$cmds = @(
    "add $($shell -replace '\\','/') /PocketWin/PocketWinShell.exe",
    "add $($PostStrip -replace '\\','/') /PocketWin/post-strip.ps1"
) -join "`n"
$cmds | & $Wimlib update $OutWim 1
if ($LASTEXITCODE -ne 0) { throw "wimlib update failed ($LASTEXITCODE)" }

Write-Host "[PocketWin] Verifying payload in image..."
& $Wimlib dir $OutWim 1 --path=/PocketWin

Write-Host "[PocketWin] Clean WIM ready: $OutWim ($((Get-Item $OutWim).Length) bytes)"
