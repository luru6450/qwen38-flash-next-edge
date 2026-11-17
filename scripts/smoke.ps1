#requires -Version 7.0
<#
  First contact with the phone: files, app, load, one token.

  The 66 GB model is the one thing that can fail in a way no benchmark script can
  explain, so this does the checks in the order they can fail and, when the load
  does fail, dumps the app's logcat instead of leaving you with state=error.

    1. adb forward + API key, so a broken key is the first thing you hear about
    2. free space on /data and the files actually in the model folder
    3. /api/models: is the model complete, how many shards, how many bytes
    4. load it and watch the state, with free RAM beside it
    5. one 8-token generation, to prove inference (not just loading)
    6. on failure: last -LogLines lines of logcat for this package

  ASCII output on purpose: the Windows console turns CJK into noise.

  Examples:
    pwsh .\scripts\smoke.ps1
    pwsh .\scripts\smoke.ps1 -ModelPath /data/local/tmp/bmoe/Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf
    pwsh .\scripts\smoke.ps1 -ModelDir D:\gguf\qwen38      # also compares device bytes to local
    pwsh .\scripts\smoke.ps1 -SkipGeneration
#>
[CmdletBinding()]
param(
    [string]$Package = 'dev.qwen38.edge.dev',
    [string]$Adb = 'C:\temp\opencode\platform-tools\platform-tools\adb.exe',
    [string]$ModelPath = '',
    [string]$ModelDir = '',
    [string]$DeviceDir = '/data/local/tmp/bmoe',
    [int]$TimeoutMin = 30,
    [int]$LogLines = 100,
    [int]$MaxTokens = 8,
    [switch]$SkipGeneration
)

$ErrorActionPreference = 'Stop'
$base = 'http://127.0.0.1:8765'

function Fail {
    param([string]$Message, [string[]]$Logcat = @())
    Write-Host ''
    Write-Host "FAILED: $Message" -ForegroundColor Red
    if ($Logcat.Count) {
        Write-Host ''
        Write-Host "==== last $($Logcat.Count) logcat lines ($Package)"
        $Logcat | ForEach-Object { Write-Host "  $_" }
    }
    exit 2
}

# ── 1. transport ─────────────────────────────────────────────────────────────
& $Adb forward tcp:8765 tcp:8765 | Out-Null
$key = ((& $Adb shell run-as $Package cat no_backup/server-api-key) 2>$null) -join ''
if (-not $key) {
    Fail "no API key at /data/data/$Package/no_backup/. Is the app installed and the dev flavor?" @(
        ((& $Adb shell "logcat -d -t 40 -s AndroidRuntime:E" 2>$null) -join "`n") -split "`n" | Where-Object { $_ }
    )
}
$headers = @{ Authorization = "Bearer $($key.Trim())" }

function Invoke-Api {
    param([string]$Path, [string]$Method = 'GET', $Body = $null, [int]$Timeout = 300)
    $p = @{ Uri = "$base$Path"; Method = $Method; Headers = $headers; TimeoutSec = $Timeout }
    if ($null -ne $Body) { $p.Body = ($Body | ConvertTo-Json -Compress -Depth 8); $p.ContentType = 'application/json' }
    Invoke-RestMethod @p
}

function Get-Logcat {
    param([int]$Lines = 100)
    @((& $Adb shell "logcat -d -t $Lines" 2>$null)) |
        Where-Object { $_ -match 'bmoe|qwen|llama|ggml|AndroidRuntime|ainfer|engine' } |
        Select-Object -Last $Lines
}

function Device-Bytes {
    param([string]$Path)
    $t = (((& $Adb shell "stat -c %s '$Path' 2>/dev/null") -join '') -replace '\D', '')
    $v = [int64]0
    [void][int64]::TryParse($t, [ref]$v)
    $v
}

try {
    $info = Invoke-Api '/api/info' -Timeout 30
} catch {
    Fail "the app's HTTP server did not answer on $base : $($_.Exception.Message)" (Get-Logcat)
}

Write-Host ("app    : version {0}, state {1}" -f $info.version, $info.state)
Write-Host ("host   : RAM total {0} MiB, available {1} MiB" -f $info.host.ram_total_mib, $info.host.ram_available_mib)
if ($info.state -eq 'ready' -and $info.model) {
    Write-Host ("loaded : {0}" -f $info.model.name)
}

# ── 2. disk and files ────────────────────────────────────────────────────────
$df = ((& $Adb shell "df -k $DeviceDir | tail -n 1") -join ' ').Trim()
Write-Host ("disk   : {0}" -f ($df -replace '\s+', ' '))
$listing = @((& $Adb shell "ls -l $DeviceDir/*.gguf 2>/dev/null") | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if (-not $listing.Count) {
    Fail "no .gguf files in $DeviceDir. Push them first: pwsh .\scripts\install.ps1 -ModelDir D:\gguf\qwen38 -SkipInstall"
}
Write-Host ("files  : {0} gguf in {1}" -f $listing.Count, $DeviceDir)

# ── 3. what the app sees ─────────────────────────────────────────────────────
$models = Invoke-Api '/api/models' -Timeout 60
$local = @($models.local)
if (-not $local.Count) {
    Fail "/api/models sees no model. The dev build may lack all-files access: adb shell appops set --uid $Package MANAGE_EXTERNAL_STORAGE allow"
}
Write-Host ''
Write-Host ("{0,-58} {1,10} {2,6} {3,6} {4}" -f 'model', 'GiB', 'shard', 'bytes', 'complete')
foreach ($m in $local) {
    $sum = [int64]0
    foreach ($f in @($m.files)) { $sum += (Device-Bytes -Path $f) }
    Write-Host ("{0,-58} {1,10:N2} {2,6} {3,6} {4}" -f `
            (Split-Path $m.name -Leaf), ($sum / 1GB), $m.shards, $m.bytes, $m.complete)
    if ($ModelDir -and $m.complete) {
        # The push is the one step that can silently truncate; compare to the PC copy.
        $first = @($m.files)[0]
        $leaf = Split-Path $first -Leaf
        $lp = Join-Path $ModelDir $leaf
        if (Test-Path $lp) {
            $localBytes = (Get-Item $lp).Length
            $devBytes = Device-Bytes -Path $first
            $ok = ($devBytes -eq $localBytes)
            Write-Host ("         first shard vs {0}: {1}" -f $lp, $(if ($ok) { 'size matches' } else { "MISMATCH device $devBytes vs local $localBytes" })) `
                -ForegroundColor $(if ($ok) { 'Green' } else { 'Red' })
            if (-not $ok) { Fail 'the push is truncated; re-run install.ps1 (it skips files whose size already matches)' }
        }
    }
}

# ── 4. load ──────────────────────────────────────────────────────────────────
if (-not $ModelPath) {
    $pick = @($local | Where-Object { $_.complete -and $_.name -match 'Q2_0' } | Select-Object -First 1)
    if (-not $pick.Count) { $pick = @($local | Where-Object { $_.complete } | Select-Object -First 1) }
    if (-not $pick.Count) { Fail 'no complete model to load' }
    $ModelPath = $pick[0].path
}
if ($info.state -eq 'ready' -and $info.model.path -eq $ModelPath) {
    Write-Host ''
    Write-Host "already loaded: $ModelPath"
} else {
    Write-Host ''
    Write-Host "loading: $ModelPath"
    Invoke-Api '/api/session/load' -Method POST -Body @{ model = $ModelPath } -Timeout 120 | Out-Null
    $deadline = (Get-Date).AddMinutes($TimeoutMin)
    $last = ''
    $t0 = Get-Date
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        $i = Invoke-Api '/api/info' -Timeout 30
        if ($i.state -ne $last) {
            $el = [int]((Get-Date) - $t0).TotalSeconds
            Write-Host ("  {0,4}s  state={1}  ram free {2} MiB" -f $el, $i.state, $i.host.ram_available_mib)
            $last = $i.state
        }
        if ($i.state -eq 'ready') { $info = $i; break }
        if ($i.state -eq 'error') { Fail "load failed: $($i.error)" (Get-Logcat -Lines $LogLines) }
    }
    if ($info.state -ne 'ready') { Fail "load did not finish in $TimeoutMin min" (Get-Logcat -Lines $LogLines) }
}

$m = $info.model
Write-Host ''
Write-Host ("ready  : {0}" -f $m.name)
Write-Host ("         ctx {0}, experts/token {1}, threads {2} (busy {3}), backend {4}, streaming {5}" -f `
        $m.n_ctx, $m.n_expert_used, $m.compute_threads, $m.busy_threads, $m.backend, $m.streaming)
Write-Host ("         engine load {0:N1} s, path {1}" -f $m.load_s, $m.path)

# ── 5. one generation ────────────────────────────────────────────────────────
if ($SkipGeneration) { exit 0 }
Write-Host ''
Write-Host "generating $MaxTokens tokens ..."
$t1 = Get-Date
try {
    $r = Invoke-Api '/v1/chat/completions' -Method POST -Timeout 900 -Body @{
        model       = 'local'
        messages    = @(@{ role = 'user'; content = 'Reply with the single word ready' })
        max_tokens  = $MaxTokens
        temperature = 0
        stream      = $false
    }
} catch {
    Fail "generation failed: $($_.Exception.Message)" (Get-Logcat -Lines $LogLines)
}
$s = $r.bmoe.summary
$text = $r.choices[0].message.content
Write-Host ("  text   : {0}" -f ($text -replace '\s+', ' '))
Write-Host ("  wall   : {0:N1} s" -f ((Get-Date) - $t1).TotalSeconds)
Write-Host ("  engine : {0} tok/s, prefill {1} tok/s, cache hit {2}%, read {3} MiB" -f `
        $s.tok_s, $s.prefill_tps, $s.cache_hit_pct, $s.read_mib)
if ($null -ne $s.mtp_drafted) {
    $acc = if ($s.mtp_drafted -gt 0) { 100.0 * $s.mtp_accepted / $s.mtp_drafted } else { 0 }
    Write-Host ("  mtp    : {0}/{1} accepted ({2:N0}%)" -f $s.mtp_accepted, $s.mtp_drafted, $acc)
}

Write-Host ''
Write-Host 'next: pwsh .\scripts\bench-suite.ps1 -Tag first-run'
