#requires -Version 7.0
<#
  On-device A/B matrix for Qwen3.8 Edge (Snapdragon 8 Gen 3, 16 GB).

  Drives the loaded app's HTTP API: applies a config, reloads the model with it,
  runs one warm-up plus N measured turns, and records decode tok/s, prefill,
  cache hit, flash reads and MTP acceptance. One variable per row, thermal
  figures beside it. ASCII output on purpose (the console is useless for CJK).

  Matrices: basic (MTP on/off), cache (cache-mb sweep, MTP off), dense
  (pinned/anon), mtp (draft width), threads (2/4/6, plus MTP 4/5/6), lossy
  (fewer experts, dropped cold misses, near-tie substitution: quality changes,
  so screen the winner with scripts/run-eval.py).

  MTP rows are prompt-dependent: the default prompt is formulaic (100% draft
  acceptance, +31% at width 2), while a prose prompt accepted 57% and lost 15%
  at width 2 but won 5% at width 1. Pass -Prompt "..." with a prompt from the
  workload you care about before treating the MTP rows as a verdict.

  Prereq: the model is on the phone, the app is installed and running, and
  `adb forward tcp:8765 tcp:8765` works.

  Pass -Base and -ApiKey to point it at any server with the same API, which is how
  the matrix is tested against scripts/mock-server.py (no adb, no model).
#>
[CmdletBinding()]
param(
    [string]$Package = 'dev.qwen38.edge.dev',
    [string]$Adb = 'C:\temp\opencode\platform-tools\platform-tools\adb.exe',
    [string]$ModelPath = '/data/local/tmp/bmoe/Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf',
    [string]$MtpHead = '/data/local/tmp/bmoe/mtp-Qwen3.8-Flash-Next-Q4_K_M.gguf',
    # Measured ceiling on a 15.3 GB phone: the head (2.8 GB) plus its draft context (~1.3 GB)
    # leave room for this much expert cache and no more. 3072 MiB OOM-kills the engine, and
    # 2560 MiB buys the same tok/s as 2048, so 2048 is the value with margin (docs/device-notes.md §3).
    [int]$MtpCacheMb = 2048,
    [int]$Turns = 3,
    [int]$MaxTokens = 128,
    [int]$CooldownS = 45,
    # MTP acceptance is a property of the prompt, and so is the sign of the whole MTP result: a
    # formulaic prompt accepted 100% of two-token drafts (+31%), while a prose prompt accepted 57%
    # and lost 15% at the same width but won 5% at width 1 (docs/device-notes.md section 8). The
    # default here is the formulaic one for continuity with the rows already recorded, so pass a
    # prompt from your own workload before you read the MTP rows as a verdict.
    [string]$Prompt = 'Explain in plain words how a mixture-of-experts language model decides which experts to run for each token, and why that makes a large model affordable on a phone.',
    [ValidateSet('basic', 'cache', 'dense', 'mtp', 'threads', 'lossy')]
    [string]$Matrix = 'basic',
    [switch]$SkipFirstLoad,
    [string]$Base = 'http://127.0.0.1:8765',
    # Passing an API key skips adb entirely, which is how this is tested against a mock server.
    [string]$ApiKey = '',
    [string]$OutDir = ''
)
$ErrorActionPreference = 'Stop'
if (-not $OutDir) { $OutDir = Join-Path (Split-Path $PSScriptRoot -Parent) 'bench\results\ab' }
New-Item -ItemType Directory -Force $OutDir | Out-Null

$base = $Base
$viaDevice = -not $ApiKey
if ($viaDevice) {
    & $Adb forward tcp:8765 tcp:8765 | Out-Null
    $key = (& $Adb shell run-as $Package cat no_backup/server-api-key) -join ''
} else {
    $key = $ApiKey
}
$headers = @{ Authorization = "Bearer $key" }

# Find the head wherever it was pushed, unless the caller named an existing file.
if ($viaDevice) {
    $heads = @((& $Adb shell "ls /data/local/tmp/bmoe/mtp-*.gguf 2>/dev/null; ls /storage/emulated/0/Download/mtp-*.gguf 2>/dev/null") -split "`n" |
        ForEach-Object { $_.Trim() } | Where-Object { $_ })
    if ($heads -contains $MtpHead) {
        $mtpAvailable = $true
    } elseif ($heads.Count) {
        $MtpHead = $heads[0]
        $mtpAvailable = $true
        Write-Host "MTP head: $MtpHead"
    } else {
        $mtpAvailable = $false
        Write-Host 'MTP head: not found; the basic matrix will run spec=none only' -ForegroundColor Yellow
    }
} else {
    # No adb: the server validates the path on load, so trust the caller.
    $mtpAvailable = [bool]$MtpHead
}

# Game Space boost changes decode compute by ~30% on REDMAGIC hardware, so every
# matrix run states the state it ran in instead of leaving it to memory.
if ($viaDevice) {
    $boostScript = Join-Path $PSScriptRoot 'boost.ps1'
    if (Test-Path $boostScript) {
        $boostCsv = Join-Path $OutDir ("boost-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.csv')
        & pwsh -NoProfile -File $boostScript -Adb $Adb -Package $Package -OutFile $boostCsv | Out-Host
    }
}

function Invoke-Api {
    param([string]$Path, [string]$Method = 'GET', $Body = $null, [int]$Timeout = 300)
    $p = @{ Uri = "$base$Path"; Method = $Method; Headers = $headers; TimeoutSec = $Timeout }
    if ($null -ne $Body) { $p.Body = ($Body | ConvertTo-Json -Compress -Depth 8); $p.ContentType = 'application/json' }
    Invoke-RestMethod @p
}

function Get-LoadState { (Invoke-Api '/api/info' -Timeout 30) }

# An MTP load needs about 11.5 GiB free: the same session as `none` plus the head and its draft
# context. Below that the engine is OOM-killed part-way through the load and the port dies
# (docs/device-notes.md §3), which reads as a crash rather than as the memory shortage it is.
# A row that cannot fit is skipped and said so, instead of being recorded as an MTP failure.
function Get-MemAvailMb {
    if (-not $viaDevice) { return $null }
    $line = (& $Adb shell 'grep MemAvailable /proc/meminfo') -join ''
    if ($line -match '(\d+)') { return [int]([int64]$Matches[1] / 1024) }
    return $null
}

function Test-MtpMemory {
    param([int]$NeedMb = 11500)
    $avail = Get-MemAvailMb
    if ($null -eq $avail) { return $true }
    if ($avail -lt $NeedMb) {
        Write-Host ("  MTP row skipped: MemAvailable {0} MiB < {1} MiB needed; reboot reclaims zram" -f `
                $avail, $NeedMb) -ForegroundColor Yellow
        return $false
    }
    Write-Host ("  MemAvailable {0} MiB before the MTP load" -f $avail)
    return $true
}

function Wait-Ready {
    param([int]$Minutes = 25)
    $deadline = (Get-Date).AddMinutes($Minutes)
    $last = ''
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        $i = Get-LoadState
        if ($i.state -ne $last) { Write-Host ("  load state: {0}" -f $i.state); $last = $i.state }
        if ($i.state -eq 'ready') { return $i }
        if ($i.state -eq 'error') { throw "load failed: $($i.error)" }
    }
    throw 'load did not finish'
}

function Set-Cfg {
    param([hashtable]$Values, [string[]]$Reset = @())
    $c = Invoke-Api '/api/config' -Method PUT -Body @{ values = $Values; reset = $Reset } -Timeout 60
    if ($c.rejected -and $c.rejected.PSObject.Properties.Count -gt 0) {
        Write-Host ("  rejected: {0}" -f ($c.rejected | ConvertTo-Json -Compress))
    }
    $c
}

function Get-Thermal {
    if (-not $viaDevice) { return $null }
    $t = (& $Adb shell 'dumpsys thermalservice | grep Temperature' 2>$null) -join ' '
    $vals = @()
    foreach ($line in ($t -split 'Temperature')) {
        if ($line -match 'mName=CPU[0-9]*' -and $line -match 'mValue=([0-9.]+)') {
            $vals += [double]$Matches[1]
        }
    }
    if ($vals.Count) { [math]::Round(($vals | Measure-Object -Maximum).Maximum, 1) } else { $null }
}

function Invoke-Bench {
    param([string]$Tag)

    $rows = @()
    for ($i = 1; $i -le ($Turns + 1); $i++) {
        $body = @{
            model       = 'local'
            messages    = @(@{ role = 'user'; content = $Prompt })
            max_tokens  = $MaxTokens
            temperature = 0
            stream      = $false
        }
        $r = Invoke-Api '/v1/chat/completions' -Method POST -Body $body -Timeout 1800
        $s = $r.bmoe.summary
        $rows += [pscustomobject]@{
            run     = $Tag
            turn    = $i
            warmup  = ($i -eq 1)
            tok_s   = [double]$s.tok_s
            prefill = [double]$s.prefill_tps
            hit     = [double]$s.cache_hit_pct
            read_mb = [double]$s.read_mib
            read_mb_tok = if ($s.tokens -gt 0) { [double]$s.read_mib / [double]$s.tokens } else { 0.0 }
            io_s_tok = [double]$s.io_s_tok
            compute_s_tok = [double]$s.compute_s_tok
            mgmt_s_tok = [double]$s.mgmt_s_tok
            budget  = [int]$s.cache_budget_mib
            resid   = [int]$s.cache_resident_mib
            drafted = [int]$s.mtp_drafted
            accept  = [int]$s.mtp_accepted
            tokens  = [int]$s.tokens
            stall   = [double]$s.stall_s_tok
            prompt  = $Prompt
        }
        $mtpNote = if ($null -ne $s.mtp_drafted) { "mtp {0}/{1}" -f $s.mtp_accepted, $s.mtp_drafted } else { "mtp off" }
        Write-Host ("  turn {0}: {1:N2} tok/s  hit {2:N1}%  read {3:N1} MiB/tok  io {4:N2} compute {5:N2} s/tok  {6}" -f `
                $i, $s.tok_s, $s.cache_hit_pct, ($s.read_mib / [math]::Max(1, [int]$s.tokens)), $s.io_s_tok, $s.compute_s_tok, $mtpNote)
    }
    $w = @($rows | Where-Object { -not $_.warmup })
    $median = { param($a) ($a | Sort-Object)[[int][math]::Floor($a.Count / 2)] }
    $tok = & $median @($w | ForEach-Object { $_.tok_s })
    $pre = & $median @($w | ForEach-Object { $_.prefill })
    $hit = & $median @($w | ForEach-Object { $_.hit })
    $read = & $median @($w | ForEach-Object { $_.read_mb })
    $readTok = & $median @($w | ForEach-Object { $_.read_mb_tok })
    $io = & $median @($w | ForEach-Object { $_.io_s_tok })
    $cmp = & $median @($w | ForEach-Object { $_.compute_s_tok })
    $dr = ($w | Measure-Object drafted -Sum).Sum
    $ac = ($w | Measure-Object accept -Sum).Sum
    $acc = if ($dr -gt 0) { 100.0 * $ac / $dr } else { $null }
    [pscustomobject]@{
        tok_s = [math]::Round($tok, 3); prefill_tps = [math]::Round($pre, 1)
        hit = [math]::Round($hit, 2); read_mb = [math]::Round($read, 1)
        read_mb_tok = [math]::Round($readTok, 1)
        io_s_tok = [math]::Round($io, 3); compute_s_tok = [math]::Round($cmp, 3)
        accept_pct = if ($null -ne $acc) { [math]::Round($acc, 1) } else { $null }
        budget = $w[0].budget; resid = $w[0].resid
    }
}

function Reload-Model {
    Write-Host ("  loading {0}" -f (Split-Path $ModelPath -Leaf))
    Invoke-Api '/api/session/load' -Method POST -Body @{ model = $ModelPath } -Timeout 120 | Out-Null
    $i = Wait-Ready
    Write-Host ("  ready in {0}s, threads={1}/{2}, ctx={3}, streaming={4}" -f `
            $i.model.load_s, $i.model.compute_threads, $i.model.busy_threads, $i.model.n_ctx, $i.model.streaming)
    if ($i.model.backend) { Write-Host ("  backend: {0}" -f $i.model.backend) }
}

function Run-Row {
    param([string]$Tag, [hashtable]$Values, [string[]]$Reset = @())

    Write-Host ''
    Write-Host "== $Tag"
    Set-Cfg -Values $Values -Reset $Reset | Out-Null
    if ($CooldownS -gt 0) { Start-Sleep -Seconds $CooldownS }
    Reload-Model
    $c = Invoke-Api '/api/config' -Timeout 30
    Write-Host ("  config: spec={0} draft={1} dense={2} cache={3} ceil={4} threads={5}" -f `
            $c.values.spec, $c.values.draft, $c.values.'dense-weights', $c.values.'cache-mb', `
            $c.values.'cache-ceil-mb', $c.values.threads)
    $measured = Invoke-Bench -Tag $Tag
    $thermal = Get-Thermal
    Write-Host ("  => {0:N2} tok/s, hit {1:N1}%, {2} C" -f $measured.tok_s, $measured.hit, $thermal)
    # One row per condition, carrying its own config: a CSV that needs a second file to be read is
    # a CSV nobody reads two weeks later.
    [pscustomobject]@{
        tag         = $Tag
        spec        = $c.values.spec
        draft       = $c.values.draft
        dense       = $c.values.'dense-weights'
        cache_mb    = $c.values.'cache-mb'
        ceil_mb     = $c.values.'cache-ceil-mb'
        ctx         = $c.values.'ctx-size'
        threads     = $c.values.threads
        tok_s       = $measured.tok_s
        prefill_tps = $measured.prefill_tps
        hit_pct     = $measured.hit
        read_mib    = $measured.read_mb
        read_mib_tok = $measured.read_mb_tok
        io_s_tok    = $measured.io_s_tok
        compute_s_tok = $measured.compute_s_tok
        mtp_pct     = $measured.accept_pct
        budget_mib  = $measured.budget
        resid_mib   = $measured.resid
        thermal_c   = $thermal
    }
}

# ── state ────────────────────────────────────────────────────────────────────
$info = Get-LoadState
Write-Host ("before: state={0} model={1}" -f $info.state, $info.model.name)

if (-not $SkipFirstLoad -and $info.state -ne 'ready') {
    Reload-Model
    $profile = @{
        'dense-weights'  = 'pinned'
        'cache-mb'       = 'auto'
        'cache-floor-mb' = 3836
        'cache-ceil-mb'  = 7424
        'ctx-size'       = 4096
        'release-mmap'   = $true
    }
    Write-Host ''
    Write-Host '== profile + plan'
    Set-Cfg -Values $profile | Out-Null
    $plan = Invoke-Api '/api/plan?measure=1' -Timeout 600
    if ($plan.warning) { Write-Host ("  plan warning: {0}" -f $plan.warning) }
    if ($plan.summary.sentence) { Write-Host ("  plan: {0}" -f $plan.summary.sentence) }
    foreach ($d in @($plan.decisions | Where-Object { $_.group -eq 'set' })) {
        Write-Host ("    {0} = {1}  ({2})" -f $d.knob, $d.value_text, $d.source)
    }
    if ($plan.values) { Write-Host ("  values: {0}" -f ($plan.values | ConvertTo-Json -Compress)) }
    Invoke-Api '/api/plan/apply' -Method POST -Body @{} -Timeout 60 | Out-Null
    Write-Host '  plan applied; reloading so the cache sizes itself under it'
    $i = Get-LoadState
    Reload-Model
    $c = Invoke-Api '/api/config' -Timeout 30
    Write-Host ("  effective: ceil={0} MiB, threads={1}, ubatch={2}" -f `
            $c.values.'cache-ceil-mb', $c.values.threads, $c.values.ubatch)
}

$thermal0 = Get-Thermal
Write-Host ("idle max CPU temp: {0} C" -f $thermal0)

function Merge-H {
    # Hashtable '+' throws on a repeated key; later parts must win, as they would with a spread.
    param($Parts)
    $out = @{}
    foreach ($p in @($Parts)) { foreach ($k in $p.Keys) { $out[$k] = $p[$k] } }
    $out
}

$spec = @{ spec = 'none'; 'cache-mb' = 'auto' }
# An MTP load costs the head plus a draft context, and the planner's `auto` budget prices the
# head so conservatively that it lands ~5% slower than a stated budget. State one. Draft width 1
# is the shipped default (83% accepted, +5% on prose, where width 2 accepted 57% and lost 15%);
# the `mtp` matrix sweeps 1/2/3 itself.
$mtp = @{ spec = 'mtp'; draft = 1; 'mtp-head' = $MtpHead; 'cache-mb' = $MtpCacheMb }
$ceil = 7424
# Every row states every knob it depends on, so no row can inherit a previous matrix's leftover.
# threads matters most: it persists on the server, so a `threads` matrix that ended on 6 would
# otherwise re-run every later matrix at 6 (measured 1.93 vs 2.64 tok/s at cache 7,168). The lossy
# keys matter the same way: `drop-cold-experts` and `expert-substitute` change the output and the
# read rate, so a matrix that ran after `lossy` would silently measure a different model.
$common = @{ 'cache-ceil-mb' = $ceil; 'dense-weights' = 'pinned'; threads = 4
             'drop-cold-experts' = 0; 'expert-substitute' = 0 }

$results = @()
switch ($Matrix) {
    'basic' {
        foreach ($round in 1..2) {
            $results += Run-Row -Tag "nomtp-r$round" -Values (Merge-H @($common, $spec))
            if ($mtpAvailable -and (Test-MtpMemory)) {
                $results += Run-Row -Tag "mtp-r$round" -Values (Merge-H @($common, $mtp))
            }
        }
        if (-not $mtpAvailable) { Write-Host 'MTP rows skipped (no head file)' -ForegroundColor Yellow }
    }
    'cache' {
        # The budget itself, not the ceiling: with MTP off the cache can take the RAM the head
        # would have held, and that is the one lever that cuts the bytes an I/O-bound decode reads.
        foreach ($c in 2048, 4096, 5120, 6144, 7168) {
            $results += Run-Row -Tag "cache-$c" -Values (Merge-H @($common, @{ spec = 'none' }, @{ 'cache-mb' = $c }))
        }
    }
    'dense' {
        $results += Run-Row -Tag 'dense-pinned' -Values (Merge-H @($common, $spec, @{ 'dense-weights' = 'pinned' }))
        $results += Run-Row -Tag 'dense-anon' -Values (Merge-H @($common, $spec, @{ 'dense-weights' = 'anon' }))
    }
    # These change the output: each row's quality needs run-eval.py, which this matrix does not
    # run (it is 10+ minutes per row). Speed first, then a 25-item MMLU screen on the winner.
    'lossy' {
        $results += Run-Row -Tag 'top10' -Values (Merge-H @($common, $spec, @{ 'n-expert-used' = 0 }))
        foreach ($k in 8, 6) {
            $results += Run-Row -Tag "top$k" -Values (Merge-H @($common, $spec, @{ 'n-expert-used' = $k }))
        }
        foreach ($f in 0.3, 0.5) {
            $results += Run-Row -Tag "drop-$f" -Values (Merge-H @($common, $spec, @{ 'drop-cold-experts' = $f }))
        }
        $results += Run-Row -Tag 'subst-0.15' -Values (Merge-H @($common, $spec, @{ 'n-expert-used' = 0; 'expert-substitute' = 0.15 }))
    }
    'mtp' {
        if (-not $mtpAvailable) { throw 'MTP head not found; pass -MtpHead <path on phone>' }
        if (Test-MtpMemory) {
            foreach ($d in 1, 2, 3) {
                $results += Run-Row -Tag "draft-$d" -Values (Merge-H @($common, $mtp, @{ draft = $d })) -Reset @('mtp-p-min')
            }
            $results += Run-Row -Tag 'draft-2-pmin05' -Values (Merge-H @($common, $mtp, @{ 'mtp-p-min' = 0.5 }))
        }
    }
    # MTP moves the bottleneck: compute falls from ~0.44 to ~0.33 s/token while the read cost
    # stays, so the thread count that won for `none` (4) is not automatically right here. Sweep
    # `none` too: the planner's own sweep picks 2 on this quantised matmul, not 4.
    'threads' {
        foreach ($t in 2, 4, 6) {
            $results += Run-Row -Tag "none-threads-$t" -Values (Merge-H @($common, $spec, @{ threads = $t }))
        }
        if ($mtpAvailable -and (Test-MtpMemory)) {
            foreach ($t in 4, 5, 6) {
                $results += Run-Row -Tag "mtp-threads-$t" -Values (Merge-H @($common, $mtp, @{ threads = $t }))
            }
        }
    }
}

$csv = Join-Path $OutDir ("ab-{0}-{1}.csv" -f $Matrix, (Get-Date -Format 'yyyyMMdd-HHmmss'))
$results | Export-Csv -Path $csv
Write-Host ''
Write-Host ("results -> {0}" -f $csv)
$results | Format-Table tag, tok_s, prefill_tps, hit_pct, read_mib_tok, io_s_tok, compute_s_tok, mtp_pct, spec, draft, dense, threads, cache_mb, ceil_mb, thermal_c -AutoSize | Out-String | Write-Host
