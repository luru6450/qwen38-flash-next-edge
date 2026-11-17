#requires -Version 7.0
<#
.SYNOPSIS
  Download Qwen3.8-Flash-Next GGUF files on a PC and verify their SHA-256.

.DESCRIPTION
  Fetches the ISTA-DASLab GSQ-RCO quant (Q2_0 or IQ3_S) and, optionally, the
  unsloth MTP head. Downloads resume with curl -C -, and every finished file is
  checked against the SHA-256 in the catalog. Then push the files to the phone:

    adb shell mkdir -p /data/local/tmp/bmoe
    adb push <OutDir>\*.gguf /data/local/tmp/bmoe/

  -ShareFrom points at an already fetched directory. If a file with the same
  name and byte size is already there and its SHA-256 matches the catalog, the
  script creates an NTFS hardlink instead of downloading the bytes again. The
  second shard and the mmproj are identical between Q2_0 and IQ3_S, so IQ3_S
  costs ~54.8 GB instead of ~83.6 GB. Hardlinks must stay on one volume. On the
  phone `ln` is refused but `ln -s` works, so shard 2 can be a symlink to the
  Q2_0 file and only shard 1 needs pushing (see README).

.EXAMPLE
  pwsh .\fetch-models.ps1 -OutDir D:\gguf\qwen38 -Quant q2_0
.EXAMPLE
  pwsh .\fetch-models.ps1 -OutDir D:\gguf\qwen38 -Quant all
.EXAMPLE
  pwsh .\fetch-models.ps1 -OutDir D:\gguf\qwen38-iq3s -Quant iq3_s -ShareFrom D:\gguf\qwen38
#>
[CmdletBinding()]
param(
    [string]$OutDir = '.\gguf',
    [ValidateSet('q2_0', 'iq3_s', 'mtp', 'all')]
    [string]$Quant = 'q2_0',
    [string]$ShareFrom,
    [switch]$NoShare,
    [switch]$SkipVerify
)

$ErrorActionPreference = 'Stop'

$repo = 'https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/resolve/main'
$mtpRepo = 'https://huggingface.co/unsloth/Qwen3.8-Flash-Next-GGUF/resolve/main'

$q2 = @(
    @{ Name = 'Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf'; Bytes = 37623740192
       Sha = '69820c02ec7d0b45ef2ebb19d6620299db749fe2aded7f39f93c6b88b199b720'
       Url = "$repo/Q2_0/Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf?download=true" },
    @{ Name = 'Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf'; Bytes = 28800138432
       Sha = '316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113'
       Url = "$repo/Q2_0/Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf?download=true" },
    @{ Name = 'mmproj-Qwen3.8-Flash-Next-BF16.gguf'; Bytes = 907543008
       Sha = 'b1a82259702816a5330d7bd7607cd9676b11780e79ff7348c21103ff3ce49bd0'
       Url = "$repo/mmproj-Qwen3.8-Flash-Next-BF16.gguf?download=true" }
)

$iq3 = @(
    @{ Name = 'Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00001-of-00002.gguf'; Bytes = 54817524224
       Sha = '4c1eb2ceb4915e1192f4f386021897bde56a97f40a0bb78bb86465e0f7d2aca3'
       Url = "$repo/IQ3_S/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00001-of-00002.gguf?download=true" },
    @{ Name = 'Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00002-of-00002.gguf'; Bytes = 28800138432
       Sha = '316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113'
       Url = "$repo/IQ3_S/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00002-of-00002.gguf?download=true" },
    @{ Name = 'mmproj-Qwen3.8-Flash-Next-BF16.gguf'; Bytes = 907543008
       Sha = 'b1a82259702816a5330d7bd7607cd9676b11780e79ff7348c21103ff3ce49bd0'
       Url = "$repo/mmproj-Qwen3.8-Flash-Next-BF16.gguf?download=true" }
)

$mtp = @(
    @{ Name = 'mtp-Qwen3.8-Flash-Next-Q4_K_M.gguf'; Bytes = 2786204800
       Sha = '8087dbb39fc73f79ac069b1debe4069a44b73ada900c8bd761569d43a5a90231'
       Url = "$mtpRepo/MTP/mtp-Qwen3.8-Flash-Next-Q4_K_M.gguf?download=true" }
)

$files = switch ($Quant) {
    'q2_0'  { $q2 }
    'iq3_s' { $iq3 }
    'mtp'   { $mtp }
    'all'   { @($q2) + @($mtp) }
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path

$shared = [ordered]@{}   # file name -> hardlink source (hash already verified)
$pending = @()           # catalog entries that still need bytes from the network

if ($ShareFrom) {
    if (-not (Test-Path $ShareFrom)) { throw "ShareFrom not found: $ShareFrom" }
    $ShareFrom = (Resolve-Path $ShareFrom).Path
    if ($ShareFrom -eq $OutDir) { throw 'ShareFrom and OutDir are the same directory.' }
}

foreach ($f in $files) {
    $path = Join-Path $OutDir $f.Name
    $pending += $f
    if ($NoShare -or -not $ShareFrom -or (Test-Path $path)) { continue }

    $twin = Join-Path $ShareFrom $f.Name
    if (-not (Test-Path $twin)) { continue }
    if ((Get-Item $twin).Length -ne $f.Bytes) {
        Write-Host "[share] $($f.Name): twin size differs, will download"
        continue
    }

    Write-Host "[hash] $($f.Name) from ShareFrom ... " -NoNewline
    $hash = (Get-FileHash -Algorithm SHA256 -Path $twin).Hash.ToLowerInvariant()
    if ($hash -ne $f.Sha) {
        Write-Host 'mismatch, will download'
        continue
    }
    Write-Host 'ok'

    try {
        New-Item -ItemType HardLink -Path $path -Target $twin -ErrorAction Stop | Out-Null
        $shared[$f.Name] = $twin
        Write-Host "[link] $($f.Name) (0 bytes copied)"
    }
    catch {
        Write-Host "[share] $($f.Name): hardlink failed, will download ($($_.Exception.Message))"
    }
}

$pending = @($pending | Where-Object { -not $shared.Contains($_.Name) })
$want = ($files | Measure-Object -Property Bytes -Sum).Sum
$need = if ($pending.Count) { ($pending | Measure-Object -Property Bytes -Sum).Sum } else { 0 }
$drive = (Get-Item $OutDir).PSDrive
$free = if ($drive) { $drive.Free } else { $null }

Write-Host ''
Write-Host "Target : $OutDir"
Write-Host ("Files  : {0}  ({1:N1} GB)" -f $files.Count, ($want / 1e9))
if ($shared.Count) {
    Write-Host ("Shared : {0} file(s) hardlinked from {1}" -f $shared.Count, $ShareFrom)
}
if ($free) {
    Write-Host ("Free   : {0:N1} GB" -f ($free / 1e9))
    if ($free -lt $need) {
        throw ("Not enough free space: need {0:N1} GB, have {1:N1} GB." -f ($need / 1e9), ($free / 1e9))
    }
}
if ($pending.Count) { Write-Host ("To get : {0} file(s)  ({1:N1} GB)" -f $pending.Count, ($need / 1e9)) }
else { Write-Host 'To get : nothing, every file is already local' }
Write-Host ''

$curl = Get-Command curl.exe -ErrorAction SilentlyContinue
if (-not $curl -and $pending.Count) { throw 'curl.exe not found. Windows 10/11 ships it at C:\Windows\System32\curl.exe.' }

foreach ($f in $pending) {
    $path = Join-Path $OutDir $f.Name
    $have = if (Test-Path $path) { (Get-Item $path).Length } else { 0 }

    if ($have -eq $f.Bytes) {
        Write-Host "[skip] $($f.Name) (already complete)"
    }
    else {
        if ($free -and $drive) {
            $free = (Get-PSDrive -Name $drive.Name).Free
            if ($free -lt ($f.Bytes - $have)) {
                throw ("Not enough free space for {0}: need {1:N1} GB, have {2:N1} GB." -f $f.Name, (($f.Bytes - $have) / 1e9), ($free / 1e9))
            }
        }
        if ($have -gt 0) { Write-Host "[resume] $($f.Name) from $([math]::Round($have/1e9,2)) GB" }
        else { Write-Host "[get] $($f.Name)" }

        # -C - resumes; --retry handles a dropped line; -f fails on 4xx instead of saving an error page.
        & curl.exe -L -f --retry 5 --retry-delay 3 --retry-all-errors -C - -o $path $f.Url
        if ($LASTEXITCODE -ne 0) { throw "curl failed for $($f.Name) (exit $LASTEXITCODE)." }

        $size = (Get-Item $path).Length
        if ($size -ne $f.Bytes) { throw "$($f.Name): got $size bytes, expected $($f.Bytes)." }
    }

    if (-not $SkipVerify) {
        Write-Host '  verifying sha256 ...' -NoNewline
        $hash = (Get-FileHash -Algorithm SHA256 -Path $path).Hash.ToLowerInvariant()
        if ($hash -ne $f.Sha) {
            Remove-Item $path -Force
            throw "SHA-256 mismatch for $($f.Name): got $hash, expected $($f.Sha). File deleted."
        }
        Write-Host ' ok'
    }
}

foreach ($name in @($shared.Keys)) {
    Write-Host "[done] $name (hardlinked, hash already checked)"
}

Write-Host ''
Write-Host 'Done. Push to the phone (the app reads /data/local/tmp/bmoe with O_DIRECT):'
Write-Host ''
Write-Host "  adb shell mkdir -p /data/local/tmp/bmoe"
Write-Host "  adb push `"$OutDir`\*.gguf`" /data/local/tmp/bmoe/"
Write-Host ''
