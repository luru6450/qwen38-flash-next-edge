#requires -Version 7.0
<#
.SYNOPSIS
  Install Qwen3.8 Edge on a phone, push the model files, and launch it.

.DESCRIPTION
  Installs the dev APK, grants the all-files access the dev flavor asks for,
  copies the GGUF files to /data/local/tmp/bmoe (a real filesystem, so the
  engine's O_DIRECT reads work), and starts the app.

.EXAMPLE
  pwsh .\install.ps1
.EXAMPLE
  pwsh .\install.ps1 -ModelDir D:\gguf\qwen38
.EXAMPLE
  pwsh .\install.ps1 -Serial 1234567890 -Uninstall
#>
[CmdletBinding()]
param(
    [string]$Apk = (Join-Path $PSScriptRoot '..\apk\Qwen3.8-Edge-1.0.0-dev.apk'),
    [string]$ModelDir = '',
    [string]$Target = '/data/local/tmp/bmoe',
    [string]$Package = 'dev.qwen38.edge.dev',
    [string]$Serial,
    [string]$Adb,
    [switch]$Uninstall,
    [switch]$SkipInstall,
    [switch]$NoLaunch
)

$ErrorActionPreference = 'Stop'

function Resolve-Adb {
    param([string]$Given)
    if ($Given) { return $Given }
    if ($env:ADB) { return $env:ADB }
    $c = Get-Command adb -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    $known = 'C:\temp\opencode\platform-tools\platform-tools\adb.exe'
    if (Test-Path $known) { return $known }
    throw 'adb not found. Install platform-tools or pass -Adb <path>.'
}

$adb = Resolve-Adb -Given $Adb
$devArgs = @()
if ($Serial) { $devArgs += @('-s', $Serial) }

$devices = @((& $adb @devArgs devices) -split "`r?`n" | Where-Object { $_ -match '\tdevice$' })
if (-not $devices) { throw 'No device attached. Enable USB debugging and check "adb devices".' }
Write-Host "Device : $($devices[0])"

if ($Uninstall) {
    Write-Host 'Uninstalling (downloaded models in app storage go with it) ...'
    & $adb @devArgs uninstall $Package
    return
}

if (-not $SkipInstall) {
    if (-not (Test-Path $Apk)) { throw "APK not found: $Apk" }
    $apkItem = Get-Item $Apk
    Write-Host ("APK    : {0}  ({1:N1} MB)" -f $apkItem.Name, ($apkItem.Length / 1MB))

    Write-Host 'Installing ...'
    $out = & $adb @devArgs install -r -g $apkItem.FullName
    $out | ForEach-Object { Write-Host "  $_" }
    if ($LASTEXITCODE -ne 0) { throw 'adb install failed.' }

    # The dev flavor asks for all-files access on its first Refresh; this grants it up front.
    try { & $adb @devArgs shell appops set --uid $Package MANAGE_EXTERNAL_STORAGE allow 2>$null } catch { }
}

if ($ModelDir) {
    if (-not (Test-Path $ModelDir)) { throw "ModelDir not found: $ModelDir" }
    $models = @(Get-ChildItem -Path $ModelDir -Filter *.gguf -File)
    if (-not $models) { throw "No .gguf files in $ModelDir" }

    & $adb @devArgs shell mkdir -p $Target | Out-Null

    # Decide what actually has to move before checking free space: a file already on the phone
    # (or a symlink to an identical one, see below) costs nothing.
    $todo = @()
    foreach ($m in $models) {
        # A 70 GB push is an hour; do not redo a file that is already there at the right size.
        # -L follows a symlink, which is how IQ3_S shard 2 can point at the identical Q2_0 file
        # (README: `ln` is refused on /data but `ln -s` works, so only shard 1 needs pushing).
        $remote = ((& $adb @devArgs shell "stat -L -c %s '$Target/$($m.Name)' 2>/dev/null") -join '') -replace '\D', ''
        $remoteSize = [int64]0
        [void][int64]::TryParse($remote, [ref]$remoteSize)
        if ($remoteSize -eq $m.Length) {
            Write-Host ("  {0}  already there ({1:N2} GB)" -f $m.Name, ($m.Length / 1e9))
        } else {
            $todo += $m
        }
    }
    if (-not $todo) {
        Write-Host 'Push   : nothing to do; every file matches its local size.'
    } else {
        $need = ($todo | Measure-Object -Property Length -Sum).Sum
        $dfLine = (& $adb @devArgs shell df -k $Target) -split "`r?`n" | Select-Object -Last 1
        $availKb = 0
        $parts = ($dfLine -split '\s+') | Where-Object { $_ }
        if ($parts.Count -ge 4) { [void][int64]::TryParse($parts[3], [ref]$availKb) }
        Write-Host ("Push   : {0} file(s), {1:N1} GB -> {2} (free {3:N1} GB)" -f $todo.Count, ($need / 1e9), $Target, ($availKb / 1e6))
        if ($availKb -gt 0 -and ($availKb * 1024) -lt $need) {
            throw "Not enough free space on the phone: need $([math]::Round($need/1e9,1)) GB."
        }
    }

    foreach ($m in $todo) {
        Write-Host ("  {0}  ({1:N2} GB)" -f $m.Name, ($m.Length / 1e9))
        & $adb @devArgs push $m.FullName "$Target/$($m.Name)"
        if ($LASTEXITCODE -ne 0) { throw "adb push failed for $($m.Name)" }
        $remote = ((& $adb @devArgs shell "stat -L -c %s '$Target/$($m.Name)' 2>/dev/null") -join '') -replace '\D', ''
        $remoteSize = [int64]0
        [void][int64]::TryParse($remote, [ref]$remoteSize)
        if ($remoteSize -ne $m.Length) {
            throw "size mismatch after push: $($m.Name) local $($m.Length) remote $remoteSize"
        }
    }

    # The engine opens these O_DIRECT; 644 is enough and needs no root.
    & $adb @devArgs shell "chmod 644 $Target/*.gguf" | Out-Null
    Write-Host 'Every pushed file matches its local size.'
}

if (-not $NoLaunch) {
    & $adb @devArgs shell monkey -p $Package -c android.intent.category.LAUNCHER 1 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        & $adb @devArgs shell am start -n "$Package/io.bigmoeonedge.app.MainActivity"
    }
    Write-Host 'Launched. Next: Models -> Load, then Plan -> Apply profile -> Measure.'
}
