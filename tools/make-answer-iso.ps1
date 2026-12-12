# Builds a minimal UDF ISO containing only Autounattend.xml.
# Windows Setup scans every drive root for Autounattend.xml, so this lets us install from an
# untouched ISO while still applying our answer file - with no chance Setup reads a second
# install.wim from the answer media.
param(
    [string]$AnswerXml = "H:\Ai Projects\Hermes Deepseek\ios emulaltion\windows-os-builder\unattend\autounattend.xml",
    [string]$OutIso = "H:\pw-build\answer.iso"
)
$ErrorActionPreference = "Stop"

if (-not (Test-Path $AnswerXml)) { throw "Answer file not found: $AnswerXml" }

$staging = Join-Path ([System.IO.Path]::GetTempPath()) ("pw-answer-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $staging | Out-Null
Copy-Item $AnswerXml (Join-Path $staging "Autounattend.xml") -Force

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
if (-not ("IsoWriter" -as [type])) { Add-Type -TypeDefinition $ImapiHelper }

$fsi = New-Object -ComObject IMAPI2FS.MsftFileSystemImage
$fsi.FileSystemsToCreate = 4   # UDF
$fsi.UDFRevision = 0x102
$fsi.FreeMediaBlocks = 0
$fsi.VolumeName = "POCKETWIN_ANSWER"
$fsi.Root.AddTree($staging, $false)

$result = $fsi.CreateResultImage()
[IsoWriter]::WriteStreamToFile($result.ImageStream, $OutIso)

Remove-Item $staging -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "[PocketWin] Answer ISO created: $OutIso ($((Get-Item $OutIso).Length) bytes)"
