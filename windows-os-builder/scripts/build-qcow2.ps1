<#
.SYNOPSIS
    Packages stripped Windows iso_root into a bootable ISO (using native Windows IMAPI2)
    and optionally creates pocketwin-base.qcow2 + launches QEMU installation.
#>
[CmdletBinding()]
param(
    [string]$IsoRoot = "$PSScriptRoot\..\build\iso_root",
    [string]$OutIso = "$PSScriptRoot\..\build\pocketwin-stripped.iso",
    [string]$OutQcow2 = "$PSScriptRoot\..\build\pocketwin-base.qcow2",
    [string]$DiskSize = "20G",
    [switch]$LaunchQemu
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$IsoRootFull = (Resolve-Path $IsoRoot).Path
$OutIsoFull = [System.IO.Path]::GetFullPath($OutIso)
$OutQcow2Full = [System.IO.Path]::GetFullPath($OutQcow2)

# Windows Setup only consumes an answer file named Autounattend.xml at the root of the media.
# A missing/misnamed file silently turns the install into an interactive GUI, which never finishes.
$UnattendInRoot = Join-Path $IsoRootFull "autounattend.xml"
if (-not (Test-Path $UnattendInRoot)) {
    throw "Missing $UnattendInRoot. Copy unattend\autounattend.xml into the ISO root before imaging (strip-offline-wim.ps1 does this)."
}

$BootImage = Join-Path $IsoRootFull "boot\etfsboot.com"
if (-not (Test-Path $BootImage)) {
    throw "BIOS boot sector not found: $BootImage"
}

Write-Host "[PocketWin] Building bootable ISO via Windows IMAPI2: $OutIsoFull"

# Compile tiny C# helper once to stream IMAPI2 IStream to a .iso file
$ImapiHelper = @"
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

public static class IsoWriter {
    public static void WriteStreamToFile(object comStream, string outputPath) {
        IStream stream = (IStream)comStream;
        byte[] buffer = new byte[1024 * 1024];
        IntPtr readPtr = Marshal.AllocCoTaskMem(sizeof(int));
        try {
            using (FileStream fs = new FileStream(outputPath, FileMode.Create, FileAccess.Write)) {
                while (true) {
                    stream.Read(buffer, buffer.Length, readPtr);
                    int bytesRead = Marshal.ReadInt32(readPtr);
                    if (bytesRead <= 0) break;
                    fs.Write(buffer, 0, bytesRead);
                }
            }
        } finally {
            Marshal.FreeCoTaskMem(readPtr);
        }
    }
}
"@
if (-not ("IsoWriter" -as [type])) {
    Add-Type -TypeDefinition $ImapiHelper
}

$fsi = New-Object -ComObject IMAPI2FS.MsftFileSystemImage
$fsi.FileSystemsToCreate = 4 # FsiFileSystemUDF (required for >2GB / Windows setup ISO compatibility)
$fsi.UDFRevision = 0x102     # UDF 1.02
$fsi.FreeMediaBlocks = 0     # Unlimited ISO size (avoid default 650MB CD limit)
$fsi.VolumeName = "POCKETWIN_OS"

$bootStream = New-Object -ComObject ADODB.Stream
$bootStream.Type = 1 # adTypeBinary
$bootStream.Open()
$bootStream.LoadFromFile($BootImage)

$bootOpts = New-Object -ComObject IMAPI2FS.BootOptions
$bootOpts.PlatformId = 0 # x86/x64 BIOS
$bootOpts.Emulation = 0  # None
$bootOpts.AssignBootImage($bootStream)
$fsi.BootImageOptions = $bootOpts

$fsi.Root.AddTree($IsoRootFull, $false)
$result = $fsi.CreateResultImage()
[IsoWriter]::WriteStreamToFile($result.ImageStream, $OutIsoFull)
$bootStream.Close()

Write-Host "[PocketWin] Bootable ISO created: $OutIsoFull ($((Get-Item $OutIsoFull).Length) bytes)"

$qemuImg = Get-Command qemu-img -ErrorAction SilentlyContinue
foreach ($candidate in @("C:\Program Files\qemu\qemu-img.exe", "E:\QEMU\qemu-img.exe")) {
    if (-not $qemuImg -and (Test-Path $candidate)) { $qemuImg = Get-Command $candidate }
}
if ($qemuImg) {
    if (-not (Test-Path $OutQcow2Full)) {
        Write-Host "[PocketWin] Creating dynamic QCOW2 disk ($DiskSize): $OutQcow2Full"
        & $qemuImg.Source create -f qcow2 "$OutQcow2Full" $DiskSize
    }
    $qemuSys = Get-Command qemu-system-x86_64 -ErrorAction SilentlyContinue
    foreach ($candidate in @("C:\Program Files\qemu\qemu-system-x86_64.exe", "E:\QEMU\qemu-system-x86_64.exe")) {
        if (-not $qemuSys -and (Test-Path $candidate)) { $qemuSys = Get-Command $candidate }
    }
    if ($LaunchQemu -and $qemuSys) {
        Write-Host "[PocketWin] Booting unattended Windows install in QEMU (WHPX accelerated)..."
        & $qemuSys.Source `
            -accel whpx `
            -machine q35 `
            -m 4096 `
            -smp 4 `
            -drive "id=disk0,if=none,file=$OutQcow2Full,format=qcow2,cache=writeback" `
            -device "ide-hd,drive=disk0,bus=ide.0" `
            -cdrom "$OutIsoFull" `
            -boot order=cd `
            -vga std `
            -netdev user,id=net0 `
            -device e1000,netdev=net0
    }
} else {
    Write-Host "[PocketWin] qemu-img not found yet. Install QEMU (winget install SoftwareFreedomConservancy.QEMU) to build $OutQcow2Full."
}
