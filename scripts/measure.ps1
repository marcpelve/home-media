<#
measure.ps1 - resource use of a running Home Media, for the v0.3.0 "stays
lightweight" check (docs/plan-v0.3.0.md, item 23).

Samples memory and CPU of the app's processes once a second and prints the
average and peak per group:
  shell    the app window (Tauri shell; desktop.exe or "Home Media.exe")
  webview  the WebView2 processes the shell started (msedgewebview2.exe)
  backend  home-media.exe (the Python backend) and its helpers, minus mpv
  mpv      mpv.exe (only while something plays)
  total    all of the above
It finds the app from its backend (home-media.exe) and walks the process tree
from there, so other apps' WebView2 or mpv processes don't count.

How to use (on the PC being measured, with Home Media already open):
  powershell -ExecutionPolicy Bypass -File .\measure.ps1 -Label idle
On the HTPC, copy it over and collect the results as AGENTS.md, "Testing on
the HTPC" describes.
Run it once per scenario, 60 s each, and keep doing the same thing during the
run:
  idle         Home screen open, don't touch anything
  browsing     scroll the Home rows and open a few title pages
  playing      an episode playing (start the script ~10 s after it starts)
  downloading  one download running, app left on the Downloads screen
Each run prints a table and appends rows to
%LOCALAPPDATA%\HomeMedia\logs\measure.csv (with the app version), so the
v0.2.6 baseline and the 0.3.0 numbers end up side by side.

Download speed (dl_mb_s): the MB/s that running downloads wrote to disk over
the run, so "downloading" runs on different PCs or versions compare like for
like. It asks the backend once at the start which downloads are running
(GET /downloads) and then only reads their file sizes, so it adds no load.
Blank when nothing was downloading. A CSV from an older measure.ps1 gets the
new column added (its old rows are kept, with it blank).

Memory: "WS" is the working set (RAM in use right now), "Private" is memory
only this process owns (the better number for growth). CPU is a percentage of
the whole machine (all cores = 100%).

The script only reads process information; it changes nothing. It is
PowerShell 5.1 compatible (Windows' built-in PowerShell).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$Label,

    [ValidateRange(5, 3600)]
    [int]$Seconds = 60,

    [string]$Csv = (Join-Path $env:LOCALAPPDATA 'HomeMedia\logs\measure.csv')
)

$ErrorActionPreference = 'Stop'
$Groups = @('shell', 'webview', 'backend', 'mpv')
$Cores = [Environment]::ProcessorCount

# Process tree from WMI. It is slowish (tens of ms), so it is refreshed every
# few seconds, not every sample: the tree rarely changes, while Get-Process
# below is cheap enough to call every second without skewing the numbers.
function Get-AppTree {
    $all = @(Get-CimInstance Win32_Process -Property ProcessId, ParentProcessId, Name)
    $children = @{}
    $names = @{}
    foreach ($p in $all) {
        $names[[int]$p.ProcessId] = $p.Name
        $parent = [int]$p.ParentProcessId
        if (-not $children.ContainsKey($parent)) { $children[$parent] = New-Object System.Collections.ArrayList }
        [void]$children[$parent].Add([int]$p.ProcessId)
    }
    # The backend can be one process or a bootloader + child: take the
    # topmost home-media.exe (whose parent isn't also home-media.exe).
    $backends = @($all | Where-Object { $_.Name -ieq 'home-media.exe' })
    if ($backends.Count -eq 0) { return $null }
    $backendIds = @($backends | ForEach-Object { [int]$_.ProcessId })
    $root = $backends | Where-Object { $backendIds -notcontains [int]$_.ParentProcessId } | Select-Object -First 1
    if (-not $root) { $root = $backends[0] }
    $backendPid = [int]$root.ProcessId
    $shellPid = [int]$root.ParentProcessId

    $descendants = {
        param([int]$start)
        $out = New-Object System.Collections.ArrayList
        $stack = New-Object System.Collections.Stack
        $stack.Push($start)
        while ($stack.Count -gt 0) {
            $id = $stack.Pop()
            if ($children.ContainsKey($id)) {
                foreach ($c in $children[$id]) { [void]$out.Add($c); $stack.Push($c) }
            }
        }
        , $out
    }

    $map = @{}   # pid -> group
    if ($names.ContainsKey($shellPid)) { $map[$shellPid] = 'shell' }
    $map[$backendPid] = 'backend'
    foreach ($id in (& $descendants $backendPid)) {
        if ($names[$id] -ieq 'mpv.exe') { $map[$id] = 'mpv' } else { $map[$id] = 'backend' }
    }
    if ($names.ContainsKey($shellPid)) {
        foreach ($id in (& $descendants $shellPid)) {
            if ($map.ContainsKey($id)) { continue }
            if ($names[$id] -ieq 'msedgewebview2.exe') { $map[$id] = 'webview' }
        }
    }
    return @{ Map = $map; ShellPid = $shellPid; BackendPid = $backendPid }
}

function Get-AppVersion([int]$shellPid) {
    try {
        $path = (Get-Process -Id $shellPid).Path
        if ($path) {
            $v = (Get-Item -LiteralPath $path).VersionInfo.ProductVersion
            if ($v) { return $v.Trim() }
        }
    } catch { }
    return 'unknown'
}

# File path -> size in bytes, for the downloads running now. One request to
# the backend; $null when it doesn't answer.
function Get-ActiveDownloads {
    try {
        $r = Invoke-RestMethod -Uri 'http://127.0.0.1:8790/downloads' -TimeoutSec 5
    } catch { return $null }
    $out = @{}
    foreach ($d in @($r.downloads)) {
        if ($d.status -eq 'downloading' -and $d.file_path) { $out[[string]$d.file_path] = 0 }
    }
    return $out
}

function Get-FileBytes([string]$path) {
    try { return (Get-Item -LiteralPath $path -ErrorAction Stop).Length } catch { return 0 }
}

$tree = Get-AppTree
if (-not $tree) {
    Write-Host 'Home Media is not running (no home-media.exe found). Open the app first.' -ForegroundColor Red
    exit 1
}
$version = Get-AppVersion $tree.ShellPid
$shellName = 'unknown'
try { $shellName = (Get-Process -Id $tree.ShellPid).ProcessName } catch { }

Write-Host ("Measuring '{0}' for {1} s: Home Media {2} (shell {3}, pid {4}; backend pid {5}); {6} logical cores." -f `
    $Label, $Seconds, $version, $shellName, $tree.ShellPid, $tree.BackendPid, $Cores)

$downloads = Get-ActiveDownloads
if ($null -ne $downloads) {
    foreach ($f in @($downloads.Keys)) { $downloads[$f] = Get-FileBytes $f }
}

# Per-sample sums per group, collected across the run.
$samples = @{}
foreach ($g in $Groups + 'total') {
    $samples[$g] = @{ ws = New-Object System.Collections.ArrayList; priv = New-Object System.Collections.ArrayList; cpu = New-Object System.Collections.ArrayList }
}
$lastCpu = @{}   # pid -> TotalProcessorTime at the previous sample
$lastTick = [Diagnostics.Stopwatch]::StartNew()
$prevElapsed = 0.0

for ($i = 0; $i -le $Seconds; $i++) {
    if ($i -gt 0 -and ($i % 5) -eq 0) {
        # Re-read the tree: mpv starts and stops, WebView2 can respawn a
        # renderer. Keep the old map if the backend vanished mid-run.
        $t = Get-AppTree
        if ($t) { $tree = $t }
    }
    $elapsed = $lastTick.Elapsed.TotalSeconds
    $dt = $elapsed - $prevElapsed
    $prevElapsed = $elapsed

    $sum = @{}
    foreach ($g in $Groups) { $sum[$g] = @{ ws = 0.0; priv = 0.0; cpu = 0.0 } }
    $seen = @{}
    foreach ($entry in $tree.Map.GetEnumerator()) {
        $procId = [int]$entry.Key
        $group = $entry.Value
        $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if (-not $p) { continue }
        $seen[$procId] = $true
        $sum[$group].ws += $p.WorkingSet64
        $sum[$group].priv += $p.PrivateMemorySize64
        $cpuNow = $null
        try { $cpuNow = $p.TotalProcessorTime.TotalSeconds } catch { }
        if ($null -ne $cpuNow -and $lastCpu.ContainsKey($procId) -and $dt -gt 0) {
            $sum[$group].cpu += 100.0 * ($cpuNow - $lastCpu[$procId]) / ($dt * $Cores)
        }
        if ($null -ne $cpuNow) { $lastCpu[$procId] = $cpuNow }
    }
    foreach ($k in @($lastCpu.Keys)) { if (-not $seen.ContainsKey($k)) { $lastCpu.Remove($k) } }

    # The first pass only primes the CPU counters; record from the second on.
    if ($i -gt 0) {
        $tot = @{ ws = 0.0; priv = 0.0; cpu = 0.0 }
        foreach ($g in $Groups) {
            [void]$samples[$g].ws.Add($sum[$g].ws / 1MB)
            [void]$samples[$g].priv.Add($sum[$g].priv / 1MB)
            [void]$samples[$g].cpu.Add($sum[$g].cpu)
            $tot.ws += $sum[$g].ws; $tot.priv += $sum[$g].priv; $tot.cpu += $sum[$g].cpu
        }
        [void]$samples['total'].ws.Add($tot.ws / 1MB)
        [void]$samples['total'].priv.Add($tot.priv / 1MB)
        [void]$samples['total'].cpu.Add($tot.cpu)
        Write-Progress -Activity "Measuring '$Label'" -Status ("{0}/{1} s  total {2:N0} MB, {3:N1}% CPU" -f $i, $Seconds, ($tot.ws / 1MB), $tot.cpu) -PercentComplete (100 * $i / $Seconds)
    }
    $wait = ($i + 1) - $lastTick.Elapsed.TotalSeconds
    if ($wait -gt 0) { Start-Sleep -Milliseconds ([int]($wait * 1000)) }
}
Write-Progress -Activity "Measuring '$Label'" -Completed
$runSeconds = $lastTick.Elapsed.TotalSeconds

# A download that finished mid-run still counts: its file kept growing until
# then. One that started mid-run isn't in the list and doesn't.
$dlMbS = ''
$hadDownloads = ($null -ne $downloads) -and ($downloads.Count -gt 0)
if ($hadDownloads -and $runSeconds -gt 0) {
    $grown = 0.0
    # [double] throughout: with a literal 0, [math]::Max picks its Int32
    # overload and fails on any file over 2 GB.
    foreach ($f in @($downloads.Keys)) {
        $grown += [math]::Max([double]0, [double](Get-FileBytes $f) - [double]$downloads[$f])
    }
    $dlMbS = [math]::Round($grown / 1MB / $runSeconds, 2)
}

function Stat($list) {
    if ($list.Count -eq 0) { return @{ avg = 0.0; peak = 0.0 } }
    $m = $list | Measure-Object -Average -Maximum
    return @{ avg = [double]$m.Average; peak = [double]$m.Maximum }
}

$stamp = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
$rows = foreach ($g in $Groups + 'total') {
    $ws = Stat $samples[$g].ws; $pv = Stat $samples[$g].priv; $cp = Stat $samples[$g].cpu
    [pscustomobject]@{
        time = $stamp; computer = $env:COMPUTERNAME; version = $version; label = $Label
        seconds = $Seconds; samples = $samples[$g].ws.Count; group = $g
        ws_avg_mb = [math]::Round($ws.avg, 1); ws_peak_mb = [math]::Round($ws.peak, 1)
        priv_avg_mb = [math]::Round($pv.avg, 1); priv_peak_mb = [math]::Round($pv.peak, 1)
        cpu_avg_pct = [math]::Round($cp.avg, 2); cpu_peak_pct = [math]::Round($cp.peak, 2)
        dl_mb_s = $dlMbS
    }
}

Write-Host ''
Write-Host ("Home Media {0} on {1}, scenario '{2}', {3} s:" -f $version, $env:COMPUTERNAME, $Label, $Seconds)
$rows | Format-Table @{ n = 'group'; e = { $_.group } },
    @{ n = 'WS avg MB'; e = { $_.ws_avg_mb }; a = 'right' }, @{ n = 'WS peak MB'; e = { $_.ws_peak_mb }; a = 'right' },
    @{ n = 'Private avg MB'; e = { $_.priv_avg_mb }; a = 'right' }, @{ n = 'Private peak MB'; e = { $_.priv_peak_mb }; a = 'right' },
    @{ n = 'CPU avg %'; e = { $_.cpu_avg_pct }; a = 'right' }, @{ n = 'CPU peak %'; e = { $_.cpu_peak_pct }; a = 'right' } -AutoSize | Out-Host
if ($null -eq $downloads) {
    Write-Host "Download speed: the backend didn't answer GET /downloads."
} elseif (-not $hadDownloads) {
    Write-Host 'Download speed: nothing was downloading at the start.'
} else {
    Write-Host ("Download speed: {0} MB/s written to disk ({1} download(s))." -f $dlMbS, $downloads.Count)
}

try {
    $dir = Split-Path -Parent $Csv
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
    # Export-Csv -Append refuses rows whose columns differ from the file's,
    # so give an older file the new column first (old rows keep it blank).
    if (Test-Path -LiteralPath $Csv) {
        $header = Get-Content -LiteralPath $Csv -TotalCount 1
        if ($header -and $header -notmatch '"dl_mb_s"') {
            $old = @(Import-Csv -LiteralPath $Csv)
            $old | Select-Object *, @{ n = 'dl_mb_s'; e = { '' } } |
                Export-Csv -LiteralPath $Csv -NoTypeInformation -Encoding UTF8
        }
    }
    $rows | Export-Csv -LiteralPath $Csv -NoTypeInformation -Append -Encoding UTF8
    Write-Host "Appended to $Csv"
} catch {
    Write-Host "Couldn't write $Csv : $($_.Exception.Message)" -ForegroundColor Yellow
}
