$ErrorActionPreference = "Stop"
$workspace = Split-Path -Parent $PSScriptRoot
$runtimeDirectory = if ($env:LOCALAPPDATA) {
    Join-Path $env:LOCALAPPDATA "style-rotation\current-services"
} else {
    Join-Path $workspace ".codex_work\current-services"
}
$stateFile = Join-Path $runtimeDirectory "services.json"

if (-not (Test-Path -LiteralPath $stateFile)) {
    Write-Output "No recorded current local services."
    exit 0
}

$state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
foreach ($record in @($state.processes)) {
    $process = Get-Process -Id ([int]$record.pid) -ErrorAction SilentlyContinue
    if ($null -eq $process) { continue }
    $expected = if ($record.started_at -is [DateTime]) {
        ([DateTime]$record.started_at).ToUniversalTime()
    } else {
        [DateTimeOffset]::Parse(
            [string]$record.started_at,
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::RoundtripKind
        ).UtcDateTime
    }
    if ([Math]::Abs(($process.StartTime.ToUniversalTime() - $expected).TotalSeconds) -gt 30) {
        throw "Refusing to stop PID $($record.pid): recorded start time does not match"
    }
    # Record descendants before killing the root, so an orphan cannot be
    # mistaken for a successful stop. Creation times protect against PID reuse.
    $tree = @{}
    $tree[[int]$process.Id] = $process.StartTime.ToUniversalTime()
    $allProcesses = @(Get-CimInstance Win32_Process)
    do {
        $added = $false
        foreach ($child in $allProcesses) {
            $childId = [int]$child.ProcessId
            $parentId = [int]$child.ParentProcessId
            if (-not $tree.ContainsKey($childId) -and $tree.ContainsKey($parentId) -and
                $child.CreationDate.ToUniversalTime() -ge $tree[$parentId]) {
                $tree[$childId] = $child.CreationDate.ToUniversalTime()
                $added = $true
            }
        }
    } while ($added)
    # taskkill may report a child already exited even when the tree is gone.
    # Capture native stderr, then verify the original process identity independently.
    $oldPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $null = & taskkill.exe /PID $process.Id /T /F 2>&1
    } finally {
        $ErrorActionPreference = $oldPreference
    }
    # Native termination can return before Windows has reaped every child.
    # Wait only for the captured identities; never terminate a reused PID.
    $stopDeadline = [DateTime]::UtcNow.AddSeconds(10)
    do {
        $survivors = @()
        foreach ($trackedId in @($tree.Keys)) {
            $remaining = Get-Process -Id $trackedId -ErrorAction SilentlyContinue
            if ($null -eq $remaining) { continue }
            $remainingStart = $null
            try { $remainingStart = $remaining.StartTime } catch { }
            if ($null -eq $remainingStart) {
                # The process can exit between enumeration and property access.
                # Treat an unreadable identity as unknown until the next poll.
                $survivors += $trackedId
                continue
            }
            if ([Math]::Abs(($remainingStart.ToUniversalTime() - $tree[$trackedId]).TotalSeconds) -lt 1) {
                $survivors += $trackedId
            }
        }
        if ($survivors.Count -eq 0) { break }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $stopDeadline)
    if ($survivors.Count -gt 0) {
        throw "Recorded service tree is still alive after stop: PID $($survivors -join ',')"
    }
    Write-Output ("Stopped {0} (PID {1})" -f $record.name, $process.Id)
}

Remove-Item -LiteralPath $stateFile
