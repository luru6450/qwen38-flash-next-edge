#requires -Version 7.0
<#
  Read (and, where the OS allows, open) the REDMAGIC performance levers.

  Why this exists: on this tablet the prime core is software-capped below its
  hardware maximum, and thermal-engine.conf drops every core hard at fixed skin
  temperatures (46/48/49 C). A benchmark that does not record which of those
  states it ran in is not comparable to one that does.

  Read-only by default. It changes nothing on the device.

    -Open fan        show the cooling-fan mode chooser (fan fast = lower skin)
    -Open gamespace  open Game Space, where a per-app performance mode is set
    -Register        list this app in Game Space (one row in its app database);
                     the per-app "super performance" switch itself is still a tap
    -Require         exit 3 unless boost is on
    -OutFile <path>  also append one self-describing line (CSV with a header)

  Examples:
    pwsh .\scripts\boost.ps1
    pwsh .\scripts\boost.ps1 -Open fan
    pwsh .\scripts\boost.ps1 -Require -OutFile .\results\boost.csv
#>
[CmdletBinding()]
param(
    [string]$Adb = 'C:\temp\opencode\platform-tools\platform-tools\adb.exe',
    [string]$Package = 'dev.qwen38.edge.dev',
    [ValidateSet('none', 'fan', 'gamespace')]
    [string]$Open = 'none',
    [switch]$Register,
    [string]$Activity = 'io.bigmoeonedge.app.MainActivity',
    [switch]$Require,
    [string]$OutFile
)

$ErrorActionPreference = 'Stop'

function Sh {
    param([string]$Cmd)
    ((& $Adb shell $Cmd 2>$null) -join "`n")
}

function Num {
    param([string]$Text)
    $t = ($Text -replace '[^0-9]', '')
    if (-not $t) { return $null }
    [int64]$t
}

function Cluster {
    param([int]$Cpu)
    [pscustomobject]@{
        cpu = "cpu$Cpu"
        hw  = Num (Sh "cat /sys/devices/system/cpu/cpu$Cpu/cpufreq/cpuinfo_max_freq")
        max = Num (Sh "cat /sys/devices/system/cpu/cpu$Cpu/cpufreq/scaling_max_freq")
        cur = Num (Sh "cat /sys/devices/system/cpu/cpu$Cpu/cpufreq/scaling_cur_freq")
    }
}

$dev = Sh 'getprop ro.product.marketname; getprop ro.product.model; getprop ro.soc.model; getprop ro.build.display.id'
$lines = @($dev -split "`n" | Where-Object { $_ })

$prime = Cluster 7
$big = Cluster 4
$little = Cluster 0

$skin = Num (Sh 'for z in /sys/class/thermal/thermal_zone*; do [ "$(cat $z/type 2>/dev/null)" = "skin-msm-therm" ] && cat $z/temp; done')
$thermal = (Sh 'dumpsys thermalservice | grep "Thermal Status"') -replace '.*Thermal Status:\s*', ''
$batt = Sh 'dumpsys battery'
$charge = if ($batt -match 'AC powered: true') { 'AC' } elseif ($batt -match 'USB powered: true') { 'USB' } else { 'battery' }
$battLevel = Num (($batt -split "`n" | Where-Object { $_ -match '^\s*level:' }) -join '')
$battTemp = Num (($batt -split "`n" | Where-Object { $_ -match '^\s*temperature:' }) -join '')

$fanMode = (Sh 'settings get global fan_state_of_mode').Trim()
$fanManual = (Sh 'settings get global fan_state_of_manual').Trim()
$gameFg = (Sh 'settings get system game_app_foreground').Trim()
$perfList = (Sh 'settings get global NubiaperformanceMode').Trim()
$ourMode = ($perfList -split ',' | Where-Object { $_ -like "$Package+*" })

# Thermal-engine bands, read from the file that enforces them.
$conf = Sh 'cat /vendor/etc/thermal-engine.conf'
$bands = @()
$inSection = $false
foreach ($l in ($conf -split "`n")) {
    if ($l -match '^\s*\[SKIN_CPU_MONITOR\]') { $inSection = $true; continue }
    if ($inSection -and $l -match '^\s*\[') { break }
    if ($inSection -and $l -match '^\s*thresholds\s+(.+)$') {
        $bands = @($matches[1] -split '\s+' | Where-Object { $_ } | ForEach-Object { [int]([int]$_ / 1000) })
        break
    }
}

$primePct = if ($prime.hw -and $prime.max) { 100.0 * $prime.max / $prime.hw } else { $null }
$primeUnlocked = ($prime.hw -and $prime.max -ge $prime.hw)
$super = (Sh 'getprop persist.sys.game.super.enable').Trim()
$superOn = ($super -eq '1')
# Game Space's "super performance" does not lift the prime core's scaling cap on
# this tablet (2.75 of 3.40 GHz stays), yet it cuts decode compute by a third, so
# either signal counts as boost being on.
$boostOn = ($primeUnlocked -or $superOn)
$skinC = if ($null -ne $skin) { $skin / 1000.0 } else { $null }

$band = $null
if ($bands.Count -and $null -ne $skinC) {
    $hits = @($bands | Where-Object { $skinC -ge $_ })
    if ($hits.Count) {
        $i = [array]::IndexOf($bands, $hits[-1])
        $band = "{0} C band: all cores held down" -f $bands[$i]
    } else {
        $band = "below {0} C: no thermal cap" -f $bands[0]
    }
}

Write-Host ''
Write-Host ("device : {0}" -f ($lines -join ' / '))
Write-Host ("prime  : cpu7 {0:N2} GHz max, hw {1:N2} GHz ({2:N0}%){3}" -f `
        ($prime.max / 1e6), ($prime.hw / 1e6), $primePct, $(if ($primeUnlocked) { '  [unlocked]' } else { '  [capped]' })) `
    -ForegroundColor $(if ($primeUnlocked) { 'Green' } else { 'Yellow' })
Write-Host ("big    : cpu4 {0:N2} GHz max, hw {1:N2} GHz" -f ($big.max / 1e6), ($big.hw / 1e6))
Write-Host ("little : cpu0 {0:N2} GHz max, hw {1:N2} GHz" -f ($little.max / 1e6), ($little.hw / 1e6))
Write-Host ("boost  : game super {0}{1}" -f $(if ($super) { $super } else { '?' }), $(if ($superOn) { '  [super performance ON]' } else { '  [super performance off]' })) `
    -ForegroundColor $(if ($superOn) { 'Green' } else { 'Yellow' })
Write-Host ("thermal: status {0}, skin {1:N1} C, {2}" -f $thermal, $skinC, $(if ($band) { $band } else { 'bands unknown' }))
Write-Host ("power  : {0}, battery {1}%, {2:N1} C" -f $charge, $battLevel, ($battTemp / 10.0))
Write-Host ("fan    : mode {0}, manual {1}  (settings keys; the fan app owns the rest)" -f $fanMode, $fanManual)
Write-Host ("game   : foreground {0}, our mode {1}" -f $gameFg, $(if ($ourMode) { $ourMode } else { 'not set' }))
Write-Host ''

if (-not $boostOn) {
    Write-Host 'boost is OFF: neither the prime cap was lifted nor Game Space super on.' -ForegroundColor Yellow
    Write-Host '  Game Space -> add this app -> super performance, and fan fast.' -ForegroundColor Yellow
    Write-Host '  On REDMAGIC the app has to be in Game Space first: rerun with -Register.' -ForegroundColor Yellow
} elseif ($superOn) {
    Write-Host 'boost is ON: Game Space super performance is on (prime cap stays put, compute drops).' -ForegroundColor Green
} else {
    Write-Host 'boost is ON: the prime core can reach its hardware maximum.' -ForegroundColor Green
}

if ($Register) {
    $uri = 'content://cn.nubia.gamelauncher.db.AppAddProvider/appadd'
    $where = "--where `"component LIKE '$Package%'`""
    $have = Sh "content query --uri $uri $where"
    if ($have -match [regex]::Escape($Package)) {
        $null = Sh "content update --uri $uri --bind isAdd:i:1 --bind autoOpenFan:i:1 $where"
        Write-Host "game space: already listed (fan auto-open on)"
    } else {
        $add = "content insert --uri $uri --bind component:s:$Package,$Activity --bind isAdd:i:1 --bind isGame:i:0 " +
               "--bind urlType:s:net --bind gamename:s:Qwen3.8Edge --bind autoOpenFan:i:1 --bind autoOpenLiquid:i:1"
        $null = Sh $add
        if ((Sh "content query --uri $uri $where") -match [regex]::Escape($Package)) {
            Write-Host "game space: registered; open it once and turn super performance on"
        } else {
            Write-Host 'game space: registration failed (provider refused the write)' -ForegroundColor Yellow
        }
    }
}

if ($Open -ne 'none') {
    if ($Open -eq 'fan') {
        $null = Sh "am start -n cn.nubia.fan/.components.FanModeChooseActivity"
        Write-Host 'opened: fan mode chooser'
    } else {
        $null = Sh 'monkey -p cn.nubia.gamelauncher -c android.intent.category.LAUNCHER 1'
        Write-Host 'opened: Game Space'
    }
}

if ($OutFile) {
    $dir = Split-Path $OutFile -Parent
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Force $dir | Out-Null }
    if (-not (Test-Path $OutFile)) {
        'timestamp,device,prime_max_mhz,prime_hw_mhz,prime_pct,big_max_mhz,little_max_mhz,game_super,skin_c,thermal_status,power,battery_pct,battery_c,fan_mode,fan_manual,our_mode' |
            Set-Content -Encoding ascii $OutFile
    }
    $row = @(
        (Get-Date).ToString('o'),
        ($lines -join ' '),
        [int]($prime.max / 1000), [int]($prime.hw / 1000), [int]$primePct,
        [int]($big.max / 1000), [int]($little.max / 1000), $super,
        $skinC, $thermal, $charge, $battLevel, ($battTemp / 10.0),
        $fanMode, $fanManual, $(if ($ourMode) { $ourMode } else { '' })
    ) -join ','
    Add-Content -Encoding ascii -Path $OutFile -Value $row
    Write-Host "appended: $OutFile"
}

if ($Require -and -not $boostOn) { exit 3 }
