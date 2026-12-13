<#
.SYNOPSIS
    Boot the PocketWin guest in QEMU on the PC (install or run mode).

.DESCRIPTION
    install : boot the stripped ISO against a blank qcow2 so Autounattend.xml installs Windows.
    run     : boot the installed qcow2 with the same machine/storage/display model the iOS app uses
              (q35 + ide-hd on ide.0 + qxl), so a guest that works here works on the phone.

.EXAMPLE
    .\run-qemu.ps1 -Mode install -Iso H:\pw-build\pocketwin-stripped.iso -Disk H:\pw-build\pocketwin-base.qcow2

.EXAMPLE
    .\run-qemu.ps1 -Mode run -Disk H:\pw-build\pocketwin-base.qcow2 -MemoryMB 4096
#>
[CmdletBinding()]
param(
    [ValidateSet("install", "run")]
    [string]$Mode = "run",

    [string]$Disk = "H:\pw-build\pocketwin-base.qcow2",
    [string]$Iso = "H:\pw-build\pocketwin-stripped.iso",

    # Optional second CD. Windows Setup scans every drive root for Autounattend.xml, so this
    # lets us install from an untouched ISO while still applying our answer file.
    [string]$Iso2 = "",

    [int]$MemoryMB = 4096,
    [int]$Cpus = 4,
    [ValidateSet("whpx", "tcg")]
    [string]$Accel = "whpx",

    [ValidateSet("pc", "q35")]
    [string]$Machine = "pc",

    [string]$GuestErrorLog = "H:\pw-build\qemu-guest-errors.log",

    # Default to guest_errors only: `int` logs every interrupt with a register dump and will
    # balloon into gigabytes on a long run. Pass -DebugItems "guest_errors,int,cpu_reset" to
    # diagnose a silent reset on a short run.
    [string]$DebugItems = "guest_errors",

    [ValidateSet("std", "qxl", "virtio", "none")]
    [string]$Vga = "std",

    # A missing NIC isolates network-stack driver faults during `specialize`.
    [switch]$NoNic,

    [ValidateSet("window", "spice", "none")]
    [string]$Display = "window",
    [int]$SpicePort = 5930,
    [int]$QmpPort = 4444,

    [string]$QemuHome = "E:\QEMU"
)

$ErrorActionPreference = "Stop"

$qemu = Join-Path $QemuHome "qemu-system-x86_64.exe"
if (-not (Test-Path $qemu)) {
    throw "qemu-system-x86_64.exe not found under $QemuHome (set -QemuHome)."
}
if (-not (Test-Path $Disk)) {
    throw "Disk image not found: $Disk"
}

if ($Accel -eq "whpx") {
    $accelArg = "whpx"
    $cpuArg = "host"          # 'max' is a TCG-only CPU model and WHPX rejects it
} else {
    $accelArg = "tcg,thread=multi"
    $cpuArg = "max"
}

# i440fx + plain IDE is the most-tested Windows-install path; q35 is available for parity checks.
if ($Machine -eq "pc") {
    $storageArgs = @(
        # No discard=unmap: Windows Setup's TRIM storm deadlocks qcow2 metadata updates.
        "-drive", "id=disk0,if=none,file=$Disk,format=qcow2,cache=writeback",
        "-device", "ide-hd,drive=disk0,bus=ide.0,unit=0,bootindex=2"
    )
} else {
    $storageArgs = @(
        "-drive", "id=disk0,if=none,file=$Disk,format=qcow2,cache=writeback",
        "-device", "ide-hd,drive=disk0,bus=ide.0,bootindex=2"
    )
}

$qemuArgs = @(
    "-machine", $Machine,
    "-accel", $accelArg,
    "-cpu", $cpuArg,
    "-m", "$MemoryMB",
    "-smp", "$Cpus,sockets=1,cores=$Cpus"
) + $storageArgs + @(
    # std (Bochs VBE) has an inbox Windows driver. QXL has none in the guest, so WinPE
    # falls back to QXL's partial VGA compat, which renders black during Setup.
    "-vga", $Vga,
    "-rtc", "base=localtime",
    # Absolute pointing device. PS/2 is relative-only, so scripted clicks land wherever the
    # accumulated delta happens to put them; usb-tablet gives 1:1 absolute coordinates, which is
    # what makes QMP able to click a specific button in a game menu. The phone's touch is absolute too.
    "-device", "qemu-xhci",
    "-device", "usb-tablet",
    "-qmp", "tcp:127.0.0.1:$QmpPort,server=on,wait=off"
)

if (-not $NoNic) {
    $qemuArgs += @("-netdev", "user,id=net0", "-device", "e1000,netdev=net0")
}

if ($GuestErrorLog) {
    $qemuArgs += @("-d", $DebugItems, "-D", $GuestErrorLog)
}

switch ($Display) {
    "window" { }
    "none"   { $qemuArgs += @("-display", "none") }
    "spice"  { $qemuArgs += @("-display", "none", "-spice", "port=$SpicePort,disable-ticketing=on") }
}

if ($Mode -eq "install") {
    if (-not (Test-Path $Iso)) { throw "ISO not found: $Iso" }
    # order=cd (not once=d): after Setup's reboot the CD prompt times out and SeaBIOS falls
    # through to the hard disk, so a half-installed disk is retried instead of dead-ending.
    $qemuArgs += @("-boot", "order=cd")
    if ($Iso2 -and (Test-Path $Iso2)) {
        # Two CDs need explicit boot indices or SeaBIOS may hand off to the answer-file disc,
        # which has no boot record and leaves the screen black. bootindex lives on the device.
        $cdBus = if ($Machine -eq "pc") { "ide.1" } else { "ide.2" }
        $qemuArgs += @(
            "-drive", "id=cd1,if=none,file=$Iso,media=cdrom,readonly=on",
            "-device", "ide-cd,drive=cd1,bus=$cdBus,unit=0,bootindex=1",
            "-drive", "id=cd2,if=none,file=$Iso2,media=cdrom,readonly=on",
            "-device", "ide-cd,drive=cd2,bus=$cdBus,unit=1,bootindex=3"
        )
    } else {
        $qemuArgs += @("-cdrom", $Iso)
    }
    Write-Host "[PocketWin] Installing from $Iso into $Disk (accel=$Accel)"
} else {
    # No -no-reboot: a freshly applied image reboots once to finish `specialize`, and again
    # after OOBE. Killing the VM on the first reset leaves the install half-configured.
    Write-Host "[PocketWin] Booting $Disk (accel=$Accel)"
}

Write-Host "[PocketWin] $qemu $($qemuArgs -join ' ')"
& $qemu @qemuArgs
