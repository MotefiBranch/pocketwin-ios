<#
.SYNOPSIS
    Applies install.wim directly to a dynamic VHDX on Windows (native SSD speed),
    installs the BIOS bootloader + unattend.xml, and converts to QCOW2.
.DESCRIPTION
    Avoids QEMU virtual CD/IDE bottlenecks by applying install.wim on the host
    and converting the resulting VHDX to pocketwin-base.qcow2 via qemu-img.
#>
[CmdletBinding()]
param(
    [string]$WimPath = "$PSScriptRoot\..\build\iso_root\sources\install.wim",
    [string]$UnattendPath = "$PSScriptRoot\..\unattend\autounattend.xml",
    [string]$WorkDir = "E:\PocketWinBuild",
    [int]$SizeMB = 20480,
    [int]$ImageIndex = 1
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    throw "Administrator elevation is required for diskpart VHDX + dism /Apply-Image. Run from Terminal (Admin)."
}

if (-not (Test-Path $WimPath)) { throw "WIM not found: $WimPath" }
if (-not (Test-Path $UnattendPath)) { throw "Unattend XML not found: $UnattendPath" }

$qemuImg = Get-Command qemu-img -ErrorAction SilentlyContinue
foreach ($c in @("E:\QEMU\qemu-img.exe", "C:\Program Files\qemu\qemu-img.exe")) {
    if (-not $qemuImg -and (Test-Path $c)) { $qemuImg = Get-Command $c }
}
if (-not $qemuImg) { throw "qemu-img.exe not found." }

New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
$VhdxPath = Join-Path $WorkDir "pocketwin-temp.vhdx"
$Qcow2Path = Join-Path $WorkDir "pocketwin-base.qcow2"
$DpCreate = Join-Path $WorkDir "dp_create.txt"
$DpDetach = Join-Path $WorkDir "dp_detach.txt"

# Pick an unused drive letter
$usedLetters = (Get-PSDrive -PSProvider FileSystem).Name
$letter = @("P","Q","R","T","U","V","W","Y") | Where-Object { $_ -notin $usedLetters } | Select-Object -First 1
if (-not $letter) { throw "No free drive letter available." }

if (Test-Path $VhdxPath) {
    @"
select vdisk file="$VhdxPath"
detach vdisk
"@ | Set-Content -Encoding ASCII $DpDetach
    & diskpart /s $DpDetach 2>$null | Out-Null
    Remove-Item $VhdxPath -Force
}

Write-Host "[PocketWin] Creating and mounting $VhdxPath as ${letter}:..."
@"
create vdisk file="$VhdxPath" maximum=$SizeMB type=expandable
select vdisk file="$VhdxPath"
attach vdisk
convert mbr
create partition primary
format quick fs=ntfs label="PocketWinOS"
active
assign letter=$letter
"@ | Set-Content -Encoding ASCII $DpCreate

try {
    & diskpart /s $DpCreate
    if ($LASTEXITCODE -ne 0) { throw "diskpart create/attach failed." }

    Write-Host "[PocketWin] Applying WIM directly at native speed -> ${letter}:\..."
    & dism /Apply-Image /ImageFile:"$((Resolve-Path $WimPath).Path)" /Index:$ImageIndex /ApplyDir:"${letter}:\"
    if ($LASTEXITCODE -ne 0) { throw "dism /Apply-Image failed with exit code $LASTEXITCODE" }

    Write-Host "[PocketWin] Installing BIOS MBR bootloader..."
    & bcdboot "${letter}:\Windows" /s "${letter}:" /f BIOS
    if ($LASTEXITCODE -ne 0) { throw "bcdboot failed." }
    & bootsect /nt60 "${letter}:" /mbr
    if ($LASTEXITCODE -ne 0) { throw "bootsect failed." }

    Write-Host "[PocketWin] Staging OOBE unattend.xml..."
    $pantherDir = "${letter}:\Windows\Panther"
    New-Item -ItemType Directory -Force -Path $pantherDir | Out-Null
    Copy-Item (Resolve-Path $UnattendPath).Path (Join-Path $pantherDir "unattend.xml") -Force
} finally {
    @"
select vdisk file="$VhdxPath"
detach vdisk
"@ | Set-Content -Encoding ASCII $DpDetach
    & diskpart /s $DpDetach | Out-Null
}

Write-Host "[PocketWin] Converting VHDX -> $Qcow2Path..."
if (Test-Path $Qcow2Path) { Remove-Item $Qcow2Path -Force }
& $qemuImg.Source convert -p -O qcow2 "$VhdxPath" "$Qcow2Path"
if ($LASTEXITCODE -ne 0) { throw "qemu-img convert failed." }

Remove-Item $VhdxPath, $DpCreate, $DpDetach -Force -ErrorAction SilentlyContinue
Write-Host "[PocketWin] Ready: $Qcow2Path ($((Get-Item $Qcow2Path).Length) bytes)"
