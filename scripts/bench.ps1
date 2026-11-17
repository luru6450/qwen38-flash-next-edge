#requires -Version 7.0
<#
.SYNOPSIS
  Benchmark Qwen3.8-Flash-Next in Qwen3.8 Edge over the engine's HTTP API.

.DESCRIPTION
  Talks to the app's server on 127.0.0.1:8765 through adb forward, applies an
  optional config, and measures decode throughput, prefill, cache hit rate and
  MTP acceptance per turn. Turn 1 is a warm-up and is reported but excluded
  from the summary.

  The model must be loaded in the app first (Models -> Load), unless -Reload is
  given with -Model (or a model already chosen in the app).

.EXAMPLE
  pwsh .\bench.ps1 -Turns 3 -MaxTokens 128

.EXAMPLE
  pwsh .\bench.ps1 -Config @{ spec='mtp'; 'mtp-head'='/data/local/tmp/bmoe/mtp-Qwen3.8-Flash-Next-Q4_K_M.gguf' }

.EXAMPLE
  pwsh .\bench.ps1 -Config @{ 'cache-ceil-mb'=8192 } -Turns 5

.EXAMPLE
  pwsh .\bench.ps1 -Reset 'cache-ceil-mb','spec','mtp-head' -NoBench

.EXAMPLE
  pwsh .\bench.ps1 -Reload -Model '/data/local/tmp/bmoe/Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf'
#>
[CmdletBinding()]
param(
    [string]$Package = 'dev.qwen38.edge.dev',
    [string]$Serial,
    [string]$Adb,
    [string]$ApiKey,
    [int]$Port = 8765,
    [int]$Turns = 3,
    [int]$Warmup = 1,
    [int]$MaxTokens = 128,
    # Formulaic by default so rows stay comparable with the ones already recorded. Note that this
    # prompt is the one shape where MTP looks best: it accepted 100% of two-token drafts (+31%),
    # while a prose prompt accepted 57% and lost 15% at width 2 but won 5% at width 1. Pass
    # -Prompt with a prompt from your own workload when the question is "is MTP good for me".
    [string]$Prompt = 'Explain in plain words how a mixture-of-experts language model decides which experts to run for each token, and why that makes a large model affordable on a phone.',
    # Reasoning text is far more predictable than prose, so it is the one shape where MTP
    # acceptance can climb. Off by default: it also spends tokens on thinking.
    [switch]$Think,
    [hashtable]$Config,
    # Same thing as JSON, for a command line (or another script) that cannot pass a hashtable
    # through -File: `pwsh -File bench.ps1 -ConfigJson '{"spec":"mtp"}'`. Prefer -ConfigFile
    # from a script: quoting JSON through cmd/PowerShell is easy to get wrong.
    [string]$ConfigJson,
    [string]$ConfigFile,
    [string[]]$Reset,
    [switch]$Reload,
    [string]$Model,
    [switch]$NoBench,
    [string]$Csv
)

$ErrorActionPreference = 'Stop'

# ── adb and the loopback port ───────────────────────────────────────────────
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
$deviceLabel = ($devices[0] -split '\t')[0]

# 127.0.0.1:8765 on the phone; $Port on this PC so two sessions can coexist.
& $adb @devArgs forward "tcp:$Port" 'tcp:8765' | Out-Null
$base = "http://127.0.0.1:$Port"

if (-not $ApiKey) {
    $ApiKey = (& $adb @devArgs shell run-as $Package cat no_backup/server-api-key) -join ''
    $ApiKey = $ApiKey.Trim()
    if (-not $ApiKey) {
        throw @'
Could not read the API key. Is this the debug build, and is the app running?
Workaround: Settings -> "Serve on the network" shows the key, then pass -ApiKey <key>.
'@
    }
}
$headers = @{ Authorization = "Bearer $ApiKey" }

function Invoke-Json {
    param(
        [string]$Method = 'GET',
        [Parameter(Mandatory)][string]$Path,
        $Body
    )
    $p = @{ Uri = "$base$Path"; Method = $Method; Headers = $headers; TimeoutSec = 1800 }
    if ($null -ne $Body) {
        $p.Body = ($Body | ConvertTo-Json -Depth 10 -Compress)
        $p.ContentType = 'application/json'
    }
    try { return Invoke-RestMethod @p }
    catch {
        $detail = $_.ErrorDetails.Message
        throw "HTTP $Method $Path failed: $($_.Exception.Message) $detail"
    }
}

function Get-Prop {
    param([string]$Name)
    return ((& $adb @devArgs shell getprop $Name) -join '').Trim()
}

# ── optional config ─────────────────────────────────────────────────────────
# Before the load, not after: a value that needs a reload (spec, dense-weights, cache size)
# only takes effect in the load that follows it. Applied afterwards, the run silently measured
# the previous config — which is how an `spec=none` run still reported 57% MTP acceptance.
if ($ConfigFile) {
    if (-not (Test-Path $ConfigFile)) { throw "Config file not found: $ConfigFile" }
    $ConfigJson = Get-Content -Raw -Encoding utf8 $ConfigFile
}
if ($ConfigJson) {
    $fromJson = $ConfigJson | ConvertFrom-Json
    if (-not $Config) { $Config = @{} }
    foreach ($p in $fromJson.PSObject.Properties) { $Config[$p.Name] = $p.Value }
}
$configNeedsReload = $false
if ($Config -or $Reset) {
    $values = if ($Config) { $Config } else { @{} }
    # A bare `if (...) { @() } else { @() }` assignment unrolls to $null, and the server
    # rejects `"reset": null` ("values must be an object and reset an array").
    $resets = @()
    if ($Reset) { $resets = @($Reset) }
    $c = Invoke-Json -Method PUT -Path '/api/config' -Body @{ values = $values; reset = $resets }
    Write-Host ("Config : applied (reload_required={0})" -f $c.reload_required)
    $configNeedsReload = [bool]$c.reload_required
    if ($c.rejected -and $c.rejected.PSObject.Properties.Count -gt 0) {
        Write-Host "  rejected: $($c.rejected | ConvertTo-Json -Compress)"
    }
}

# ── what is loaded ──────────────────────────────────────────────────────────
if ($Reload) {
    $body = if ($Model) { @{ model = $Model } } else { @{} }
    Write-Host "Reload : requesting a load ..."
    Invoke-Json -Method POST -Path '/api/session/load' -Body $body | Out-Null
    $deadline = (Get-Date).AddMinutes(15)
    $last = ''
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 2
        $info = Invoke-Json -Path '/api/info'
        if ($info.state -ne $last) {
            Write-Host "         state=$($info.state) elapsed=$($info.load_elapsed_s)s"
            $last = $info.state
        }
        if ($info.state -eq 'ready') { break }
        if ($info.state -eq 'error') { throw "Load failed: $($info.error)" }
    }
    if ($last -ne 'ready') { throw 'Load did not finish in 15 minutes.' }
}
elseif ($configNeedsReload) {
    Write-Host 'WARNING: config needs a reload and -Reload was not given; these turns run the old config.'
}

$info = Invoke-Json -Path '/api/info'
if ($info.state -ne 'ready' -or -not $info.model) {
    throw "No model loaded (state=$($info.state)). Open the app -> Models -> Load, or pass -Reload -Model <path>."
}

$soc = Get-Prop 'ro.soc.model'
if (-not $soc) { $soc = Get-Prop 'ro.board.platform' }
$modelName = $info.model.name

Write-Host ''
Write-Host "Device : $deviceLabel  ($soc)"
Write-Host "Model  : $modelName"
Write-Host ("Host   : RAM {0} MiB total / {1} MiB available, {2} threads" -f `
        $info.host.ram_total_mib, $info.host.ram_available_mib, $info.host.cpu_threads)
Write-Host ("Loaded : {0}s, streaming={1}, ctx={2}, threads={3}/{4}" -f `
        $info.model.load_s, $info.model.streaming, $info.model.n_ctx, `
        $info.model.compute_threads, $info.model.busy_threads)

$plan = Invoke-Json -Path '/api/plan?cached=1'
if ($plan.summary.sentence) { Write-Host "Plan   : $($plan.summary.sentence)" }
if ($plan.predicted) { Write-Host "Predict: $($plan.predicted | ConvertTo-Json -Compress -Depth 4)" }

if ($NoBench) { Write-Host ''; Write-Host 'Done (no benchmark).'; return }

# ── the turns ───────────────────────────────────────────────────────────────
if (-not $Csv) { $Csv = "bench-$(Get-Date -Format 'yyyyMMdd').csv" }
$configJson = if ($Config) { ($Config | ConvertTo-Json -Compress -Depth 6) } else { '{}' }
$rows = @()

for ($i = 1; $i -le ($Turns + $Warmup); $i++) {
    $isWarmup = $i -le $Warmup
    $body = @{
        model       = 'local'
        messages    = @(@{ role = 'user'; content = $Prompt })
        max_tokens  = $MaxTokens
        temperature = 0
        stream      = $false
        think       = [bool]$Think
    }
    if ($Think) {
        # The server accepts either shape; send both so the template cannot be the reason a
        # `think` run silently reasons nothing.
        $body.chat_template_kwargs = @{ enable_thinking = $true }
    }
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $r = Invoke-Json -Method POST -Path '/v1/chat/completions' -Body $body
    $sw.Stop()
    $s = $r.bmoe.summary
    $u = $r.usage
    $cached = 0
    if ($u.prompt_tokens_details -and $null -ne $u.prompt_tokens_details.cached_tokens) {
        $cached = [int]$u.prompt_tokens_details.cached_tokens
    }
    $tag = if ($isWarmup) { 'warm-up' } else { 'turn' }
    $tokS = [double]$s.tok_s
    Write-Host ''
    Write-Host ("{0} {1}/{2}  wall {3:N1} s  {4}" -f $tag, $i, ($Turns + $Warmup), $sw.Elapsed.TotalSeconds, `
            $(if ($s.cancelled) { '(cancelled)' } else { '' }))
    Write-Host ("  tokens    : {0} generated / {1} prompt ({2} cached)" -f `
            $s.tokens, $s.n_prompt, $cached)
    Write-Host ("  decode    : {0:N2} tok/s" -f $tokS)
    Write-Host ("  prefill   : {0:N1} tok/s ({1:N1} s)" -f $s.prefill_tps, $s.prefill_s)
    Write-Host ("  cache hit : {0:N1} %   budget {1} MiB / resident {2} MiB" -f `
            $s.cache_hit_pct, $s.cache_budget_mib, $s.cache_resident_mib)
    $readPerTok = if ($s.tokens -gt 0) { [double]$s.read_mib / [double]$s.tokens } else { 0 }
    Write-Host ("  flash     : {0:N1} MiB/token   (turn total {1:N1} MiB)   stall {2:N3} s/tok" -f `
            $readPerTok, $s.read_mib, $s.stall_s_tok)
    if ($null -ne $s.mtp_drafted) {
        $acc = if ($s.mtp_drafted -gt 0) { 100.0 * $s.mtp_accepted / $s.mtp_drafted } else { 0 }
        Write-Host ("  mtp       : drafted {0} / accepted {1} ({2:N1} %)" -f $s.mtp_drafted, $s.mtp_accepted, $acc)
    }

    $rows += [pscustomobject]@{
        timestamp         = (Get-Date).ToString('o')
        device            = $deviceLabel
        soc               = $soc
        package           = $Package
        turn              = $i
        warmup            = $isWarmup
        wall_s            = [math]::Round($sw.Elapsed.TotalSeconds, 3)
        tok_s             = [math]::Round($tokS, 3)
        prefill_tps       = [math]::Round([double]$s.prefill_tps, 2)
        cache_hit_pct     = [math]::Round([double]$s.cache_hit_pct, 2)
        prompt_tokens     = $s.n_prompt
        cached_tokens     = $cached
        completion_tokens = $s.tokens
        read_mib          = [math]::Round([double]$s.read_mib, 2)
        read_mib_per_tok  = [math]::Round($readPerTok, 2)
        mtp_drafted       = $s.mtp_drafted
        mtp_accepted      = $s.mtp_accepted
        cache_budget_mib  = $s.cache_budget_mib
        cache_resident_mib = $s.cache_resident_mib
        config_json       = $configJson
    }
}

# ── summary ─────────────────────────────────────────────────────────────────
$warm = @($rows | Where-Object { -not $_.warmup })

function Get-Median {
    param([double[]]$Value)
    if (-not $Value -or $Value.Count -eq 0) { return $null }
    $s = @($Value | Sort-Object)
    if ($s.Count % 2 -eq 1) { return $s[[int](($s.Count - 1) / 2)] }
    return ($s[$s.Count / 2 - 1] + $s[$s.Count / 2]) / 2
}

$rates = [double[]]@($warm | ForEach-Object { $_.tok_s })
$hits = [double[]]@($warm | ForEach-Object { $_.cache_hit_pct })
Write-Host ''
Write-Host '── summary (warm turns only) ─────────────────────────────────'
Write-Host ("  decode  : mean {0:N2}  median {1:N2}  min {2:N2}  max {3:N2} tok/s" -f `
        (($rates | Measure-Object -Average).Average), (Get-Median -Value $rates), `
        (($rates | Measure-Object -Minimum).Minimum), (($rates | Measure-Object -Maximum).Maximum))
Write-Host ("  cache   : mean {0:N1} % hit" -f (($hits | Measure-Object -Average).Average))
Write-Host ("  csv     : $((Resolve-Path -LiteralPath $Csv -ErrorAction SilentlyContinue)?.Path ?? $Csv)")

$rows | Export-Csv -Path $Csv -Append -Encoding utf8
Write-Host ''
Write-Host 'Compare conditions as: cool 10 min -> A/B/A/B -> median of 3 warm turns.'
Write-Host 'A difference under 5% is noise on a phone.'
