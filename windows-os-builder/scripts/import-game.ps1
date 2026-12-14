<#
.SYNOPSIS
    Imports a game from the PocketWin share into the guest's local disk.

.DESCRIPTION
    Games cannot be run straight off the WebDAV share. Windows' WebClient redirector enforces
    FileSizeLimitInBytes (4 GB max) per file, and Unity titles ship multi-gigabyte asset streams -
    Project Exhibitionist alone has a 16 GB resources.assets.resS. WebDAV access to a file that size
    fails outright, and even under the cap every asset read becomes a network round trip over SLIRP,
    which makes startup crawl.

    So: enumerate the share through the already-mounted Z:, then fetch each file over plain HTTP with
    curl.exe, which has no 4 GB limit and streams efficiently. Files already present at the right size
    are skipped, so an interrupted import resumes instead of starting over.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File C:\PocketWin\import-game.ps1 -Name "NetoriPhone\NetoriPhone0.23"

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File C:\PocketWin\import-game.ps1 -Name "Project Exhibitionist\v1.6.0 Steam"
#>
param(
    [Parameter(Mandatory = $true)][string]$Name,
    [string]$ShareRoot = "http://10.0.2.2:8080/Games",
    [string]$LocalRoot = "C:\Games",
    [string]$MountLetter = "Z:",
    [int]$ReportEvery = 25
)

$ErrorActionPreference = "Continue"

# curl.exe ships with Windows 10 1803+ but a stripped image may have dropped it;
# WebClient.DownloadFile streams to disk too, just slower.
$script:HasCurl = [bool](Get-Command curl.exe -ErrorAction SilentlyContinue)
if (-not $script:HasCurl) {
    Write-Host "[import] curl.exe not found; using System.Net.WebClient"
}

function ConvertTo-UrlPath {
    param([string]$Path)
    # Escape each segment separately so separators survive but spaces and brackets are encoded.
    ($Path -split '/' | Where-Object { $_ -ne '' } | ForEach-Object {
        [uri]::EscapeDataString($_)
    }) -join '/'
}

$src = Join-Path "${MountLetter}\Games" $Name
if (-not (Test-Path -LiteralPath $src)) {
    throw "Game not found on the share: $src"
}

$leaf = Split-Path $Name -Leaf
$dst = Join-Path $LocalRoot $leaf
New-Item -ItemType Directory -Force -Path $dst | Out-Null

$files = @(Get-ChildItem -LiteralPath $src -Recurse -File -ErrorAction SilentlyContinue)
$totalBytes = ($files | Measure-Object -Property Length -Sum).Sum
Write-Host ("[import] {0}: {1} files, {2:N0} MB -> {3}" -f $leaf, $files.Count, ($totalBytes / 1MB), $dst)

$done = 0
$skipped = 0
$failed = @()
$started = Get-Date
$copiedBytes = 0

foreach ($f in $files) {
    $rel = $f.FullName.Substring($src.Length).TrimStart('\')
    $urlRel = ConvertTo-UrlPath ("$Name/" + ($rel -replace '\\', '/'))
    $url = "$ShareRoot/$urlRel"
    $out = Join-Path $dst $rel
    $outDir = Split-Path $out -Parent
    if ($outDir -and -not (Test-Path -LiteralPath $outDir)) {
        New-Item -ItemType Directory -Force -Path $outDir | Out-Null
    }

    if ((Test-Path -LiteralPath $out) -and ((Get-Item -LiteralPath $out).Length -eq $f.Length)) {
        $skipped++
        continue
    }

    $ok = $false
    if ($script:HasCurl) {
        & curl.exe -s -f --retry 3 --retry-delay 2 -o "$out" "$url" 2>$null
        $ok = ($LASTEXITCODE -eq 0)
    } else {
        try {
            $wc = New-Object System.Net.WebClient
            $wc.DownloadFile($url, $out)
            $wc.Dispose()
            $ok = $true
        } catch {
            $ok = $false
        }
    }
    if (-not $ok) {
        $failed += $rel
        Write-Warning "[import] FAILED: $rel"
        continue
    }

    $done++
    $copiedBytes += $f.Length
    if ($ReportEvery -gt 0 -and ($done % $ReportEvery) -eq 0) {
        $elapsed = ((Get-Date) - $started).TotalSeconds
        $rate = if ($elapsed -gt 0) { ($copiedBytes / 1MB) / $elapsed } else { 0 }
        Write-Host ("[import] {0}/{1} files, {2:N0}/{3:N0} MB, {4:N1} MB/s" -f `
            $done, $files.Count, ($copiedBytes / 1MB), ($totalBytes / 1MB), $rate)
    }
}

$elapsed = ((Get-Date) - $started).TotalSeconds
Write-Host ("[import] finished: {0} copied, {1} already present, {2} failed, {3:N1}s" -f `
    $done, $skipped, $failed.Count, $elapsed)
if ($failed.Count -gt 0) {
    Write-Host "[import] failures:"
    $failed | ForEach-Object { Write-Host "  $_" }
    exit 1
}
exit 0
