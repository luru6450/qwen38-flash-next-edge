#requires -Version 7.0
<#
  One command for the whole on-device battery of measurements.

  Runs, in this order:
    1. latency   TTFT and per-token latency at four prompt shapes
    2. sustained N minutes at full load: tok/s drift, CPU temp, free RAM, J/token
    3. quality   MMLU/ARC/HellaSwag/WinoGrande/GSM8K/instructions + determinism
    4. optional  the speed A/B matrix (scripts/ab-matrix.ps1)

  The boost/thermal state is written to boost-$Tag.csv next to the results, so a
  number can always be read back with the state it was taken in.

  Prereq: model loaded in the app, `adb devices` shows the phone, and the screen
  stays on. Unplug the charger before the sustained run or energy is skipped.
  -Model <path on the phone> loads that model first (e.g. the IQ3_S shard), and
  -Config @{ spec='mtp'; 'cache-mb'=2048 } states the values the run is under.

  Examples:
    pwsh .\scripts\bench-suite.ps1 -Tag sd8g3-cold
    pwsh .\scripts\bench-suite.ps1 -Tag quick -Seconds 120 -SkipEval
    pwsh .\scripts\bench-suite.ps1 -Tag full -Matrix basic
    pwsh .\scripts\bench-suite.ps1 -Tag sd8g3-iq3s `
      -Model /data/local/tmp/bmoe/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00001-of-00002.gguf `
      -Config @{ spec='mtp'; 'cache-mb'=2048 }

  Without a phone: pass -Base and -ApiKey to run the same three steps against
  scripts/mock-server.py. Nothing is measured then; it only proves the plumbing.
#>
[CmdletBinding()]
param(
    [string]$Tag = '',
    [int]$Seconds = 600,
    [string]$Adb = 'C:\temp\opencode\platform-tools\platform-tools\adb.exe',
    [string]$Python = 'python',
    [string]$Package = 'dev.qwen38.edge.dev',
    [string]$Base = '',
    [string]$ApiKey = '',
    [string]$OutDir = '',
    # Load this model before the steps run. Without it the suite measures whatever is loaded.
    [string]$Model = '',
    # Values to merge into /api/config before the load (spec, cache-mb, threads, ...).
    [hashtable]$Config = @{},
    # Same thing as JSON, for a command line where a hashtable literal will not survive.
    [string]$ConfigJson = '',
    [ValidateSet('', 'basic', 'cache', 'dense', 'mtp', 'threads')]
    [string]$Matrix = '',
    [switch]$SkipLatency,
    [switch]$SkipSustained,
    [switch]$SkipEval
)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
if (-not $Tag) { $Tag = Get-Date -Format 'yyyyMMdd-HHmm' }
if (-not $OutDir) { $OutDir = Join-Path $root 'bench\results' }
# `python` is not on PATH on a stock Windows install; find the interpreter once, loudly.
if (-not (Get-Command $Python -ErrorAction SilentlyContinue)) {
    $fallback = @('C:\Python314\python.exe', 'C:\Python312\python.exe', "$env:LOCALAPPDATA\Programs\Python\Python314\python.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $fallback) { throw "python not found: pass -Python <path to python.exe>" }
    Write-Host "python : $fallback (no '$Python' on PATH)"
    $Python = $fallback
}
$results = $OutDir
New-Item -ItemType Directory -Force $results | Out-Null

if ($ConfigJson) {
    $fromJson = $ConfigJson | ConvertFrom-Json
    foreach ($p in $fromJson.PSObject.Properties) { $Config[$p.Name] = $p.Value }
}

$viaDevice = -not $ApiKey
if ($viaDevice) {
    $device = (& $Adb shell getprop ro.product.model).Trim()
    $soc = (& $Adb shell getprop ro.soc.model).Trim()
    $ram = (& $Adb shell 'grep MemTotal /proc/meminfo').Trim()
    # Xiaomi/HyperOS denies shell reads of the battery sysfs: the command returns nothing, and
    # calling .Trim() on that null killed the whole suite before a single row was measured.
    $batRaw = (& $Adb shell 'cat /sys/class/power_supply/battery/status' 2>$null)
    $bat = if ($batRaw) { ($batRaw -join ' ').Trim() } else { 'unavailable' }
    Write-Host "device : $device  soc=$soc  $ram  battery=$bat"
    if ($bat -ne 'unavailable' -and $bat -notmatch 'Discharging|Not charging') {
        Write-Host "WARNING: battery is '$bat'. Energy per token is only valid unplugged." -ForegroundColor Yellow
    }
    & $Adb forward tcp:8765 tcp:8765 | Out-Null
    $conn = @('--package', $Package, '--adb', $Adb)
} else {
    Write-Host "server : $Base  (API key given; no adb, numbers are whatever the server says)"
    # A name that cannot exist, so device sampling quietly returns nothing instead of
    # mixing a real phone's thermals into a mock run.
    $conn = @('--base', $Base, '--key', $ApiKey, '--package', $Package, '--adb', 'adb-not-used')
}

function Invoke-Step {
    param([string]$Name, [string]$Exe, [string[]]$Arguments)
    Write-Host ''
    Write-Host "==== $Name"
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) {
        Write-Host "$Name failed (exit $LASTEXITCODE); continuing" -ForegroundColor Yellow
    }
}

$py = Join-Path $root 'scripts'

# Starting state: a suite run is only comparable if it says which model and which values it ran
# under. -Model loads (or reloads) one path; -Config is merged into whatever the app already has.
if ($viaDevice -and ($Model -or $Config.Count)) {
    $key = ((& $Adb shell run-as $Package cat no_backup/server-api-key) -join '').Trim()
    $hdr = @{ Authorization = "Bearer $key" }
    $api = 'http://127.0.0.1:8765'
    if ($Config.Count) {
        $cur = @{}
        (Invoke-RestMethod "$api/api/config" -Headers $hdr -TimeoutSec 30).values.PSObject.Properties |
            ForEach-Object { $cur[$_.Name] = $_.Value }
        foreach ($k in $Config.Keys) { $cur[$k] = $Config[$k] }
        $put = Invoke-RestMethod "$api/api/config" -Method PUT -Headers $hdr -TimeoutSec 60 `
            -ContentType 'application/json' -Body (@{ values = $cur; reset = @() } | ConvertTo-Json -Compress -Depth 8)
        if (-not $put.valid) { throw "config invalid: $($put.error)" }
        Write-Host ("config : spec={0} draft={1} cache={2} threads={3} reload_required={4}" -f `
                $cur.spec, $cur.draft, $cur.'cache-mb', $cur.threads, $put.reload_required)
    }
    if ($Model) {
        Write-Host ("load   : {0}" -f (Split-Path $Model -Leaf))
        Invoke-RestMethod "$api/api/session/load" -Method POST -Headers $hdr -TimeoutSec 120 `
            -ContentType 'application/json' -Body (@{ model = $Model } | ConvertTo-Json -Compress) | Out-Null
        $deadline = (Get-Date).AddMinutes(15)
        $info = $null
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 3
            try { $info = Invoke-RestMethod "$api/api/info" -Headers $hdr -TimeoutSec 20 } catch { throw "server died during load: $($_.Exception.Message)" }
            if ($info.state -eq 'ready') { break }
            if ($info.state -eq 'error') { throw "load error: $($info.error)" }
        }
        if ($info.state -ne 'ready') { throw 'load timed out' }
        Write-Host ("ready  : {0} in {1:N1}s, ctx={2}" -f $info.model.name, $info.model.load_s, $info.model.n_ctx)
    }
}

$boostLog = Join-Path $results "boost-$Tag.csv"
if ($viaDevice -and (Test-Path (Join-Path $py 'boost.ps1'))) {
    & pwsh -NoProfile -File (Join-Path $py 'boost.ps1') -Adb $Adb -Package $Package -OutFile $boostLog | Out-Host
}
if (-not $SkipLatency) {
    Invoke-Step -Name 'latency' -Exe $Python -Arguments (@(
        (Join-Path $py 'run-latency.py'), '--modes', 'latency', '--tag', $Tag,
        '--out-dir', $OutDir
    ) + $conn)
}
if (-not $SkipSustained) {
    Invoke-Step -Name "sustained $Seconds s" -Exe $Python -Arguments (@(
        (Join-Path $py 'run-latency.py'), '--modes', 'sustained', '--seconds', "$Seconds",
        '--tag', $Tag, '--out-dir', $OutDir
    ) + $conn)
}
if (-not $SkipEval) {
    Invoke-Step -Name 'quality' -Exe $Python -Arguments (@(
        (Join-Path $py 'run-eval.py'), '--tag', $Tag, '--out-dir', $OutDir
    ) + $conn)
}
if ($Matrix) {
    Invoke-Step -Name "ab matrix $Matrix" -Exe 'pwsh' -Arguments (@(
        '-NoProfile', '-File', (Join-Path $py 'ab-matrix.ps1'), '-Matrix', $Matrix,
        '-Package', $Package
    ) + $(if ($viaDevice) { @('-Adb', $Adb) } else { @('-Base', $Base, '-ApiKey', $ApiKey) }) +
        @('-OutDir', (Join-Path $OutDir 'ab')))
}

Write-Host ''
Write-Host '==== results'
Get-ChildItem $results -Filter "*$Tag*" | Sort-Object LastWriteTime |
    Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize | Out-String | Write-Host
$ab = Join-Path $results 'ab'
if (Test-Path $ab) {
    Get-ChildItem $ab -Filter '*.csv' | Sort-Object LastWriteTime | Select-Object -Last 3 |
        Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize | Out-String | Write-Host
}
Write-Host "tag: $Tag"
