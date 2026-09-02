param(
    [double]$PollSeconds = 1.0,
    [int]$HealthTimeoutSeconds = 180,
    [switch]$SkipFrontendBuild,
    [switch]$DisableProductWorker,
    [switch]$SkipDockerPreflight
)

$ErrorActionPreference = "Stop"
$workspace = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $PSScriptRoot "run-service.ps1"
$runtimeDirectory = if ($env:LOCALAPPDATA) {
    Join-Path $env:LOCALAPPDATA "style-rotation\current-services"
} else {
    Join-Path $workspace ".codex_work\current-services"
}
$stateFile = Join-Path $runtimeDirectory "services.json"
$powershell = (Get-Command powershell.exe -ErrorAction Stop).Source

if ($PollSeconds -le 0) { throw "PollSeconds must be positive" }
if ($HealthTimeoutSeconds -lt 10) { throw "HealthTimeoutSeconds must be at least 10" }

if (-not $SkipDockerPreflight) {
    $dockerReadyTimeoutSeconds = [Math]::Min(180, $HealthTimeoutSeconds)
    & (Join-Path $PSScriptRoot "start-docker-desktop-safe.ps1") `
        -ReadyTimeoutSeconds $dockerReadyTimeoutSeconds
    if ($LASTEXITCODE -ne 0) { throw "Docker Desktop preflight failed" }
}

# The rendered Compose files and already-created containers can drift. Verify
# both before migrations or workers are allowed to touch the current database.
& (Join-Path $PSScriptRoot "assert-postgres-container-contract.ps1")
if ($LASTEXITCODE -ne 0) { throw "PostgreSQL container contract preflight failed" }

$pythonCandidates = @(
    @(
        $env:STYLE_ROTATION_PYTHON,
        (Join-Path $env:USERPROFILE ".cache\style-rotation\venv\Scripts\python.exe"),
        (Join-Path $workspace ".venv\Scripts\python.exe")
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
)
if ($pythonCandidates.Count -eq 0) { throw "No current Python runtime was found" }
$python = $pythonCandidates[0]
$runtimeAttestationJson = (& $python -c "import json, pathlib, style_rotation; from style_rotation.runtime.runtime_contract import INTERMEDIATE_NUMERIC_ENCODING_VERSION as e; from style_rotation.runtime.suite_runtime_commands import SUITE_RUNTIME_EXECUTOR_VERSION as s; from style_rotation.runtime.suite_runtime_planner import PROCESSING_RUNTIME_EXECUTOR_VERSION as p, RUNTIME_CATALOG_VERSION as c; print(json.dumps({'suite_runtime':s,'processing_runtime':p,'catalog_version':c,'encoding_version':e,'module_root':str(pathlib.Path(style_rotation.__file__).resolve())},sort_keys=True,separators=(',',':'))) ").Trim()
if ($LASTEXITCODE -ne 0 -or -not $runtimeAttestationJson) {
    throw "Unable to resolve the current runtime attestation"
}
$runtimeAttestation = $runtimeAttestationJson | ConvertFrom-Json
$sourceRoot = Join-Path $workspace "src\style_rotation"
$sourceDigestInput = @(
    Get-ChildItem -LiteralPath $sourceRoot -Recurse -File -Filter "*.py" |
        Sort-Object FullName |
        ForEach-Object {
            $relativePath = $_.FullName.Substring($sourceRoot.Length)
            $contentHash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash
            "$relativePath=$contentHash"
        }
) -join "`n"
$sourceDigestBytes = [Text.Encoding]::UTF8.GetBytes($sourceDigestInput)
$sourceDigestAlgorithm = [Security.Cryptography.SHA256]::Create()
try {
    $sourceFingerprint = (
        [BitConverter]::ToString(
            $sourceDigestAlgorithm.ComputeHash($sourceDigestBytes)
        ) -replace "-", ""
    ).ToLowerInvariant()
} finally {
    $sourceDigestAlgorithm.Dispose()
}
$runtimeAttestation | Add-Member -NotePropertyName source_fingerprint `
    -NotePropertyValue $sourceFingerprint
$runtimeAttestationJson = $runtimeAttestation | ConvertTo-Json -Compress
$expectedSuiteWorkerKey = "current-suite-worker-local"
$expectedProductWorkerKey = "current-product-worker-local"

if (-not $SkipFrontendBuild) {
    $pnpmCandidates = @(
        @(
            $env:STYLE_ROTATION_PNPM,
            (Join-Path $env:USERPROFILE ".cache\codex-runtimes\codex-primary-runtime\dependencies\bin\fallback\pnpm.cmd")
        ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
    )
    if ($pnpmCandidates.Count -eq 0) { throw "No frontend pnpm runtime was found" }
    & $pnpmCandidates[0] --dir (Join-Path $workspace "frontend") build
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed" }
}

& $python -m alembic upgrade head
if ($LASTEXITCODE -ne 0) { throw "Database migration failed" }
& $python (Join-Path $PSScriptRoot "publish_current_runtime_catalog.py")
if ($LASTEXITCODE -ne 0) { throw "Current runtime catalog publication failed" }
New-Item -ItemType Directory -Path $runtimeDirectory -Force | Out-Null

function Test-RecordedProcess {
    param([object]$Record)
    if ($null -eq $Record -or $null -eq $Record.pid -or $null -eq $Record.started_at) { return $false }
    $process = Get-Process -Id ([int]$Record.pid) -ErrorAction SilentlyContinue
    if ($null -eq $process) { return $false }
    try {
        # ConvertFrom-Json materializes ISO timestamps as DateTime values on newer
        # PowerShell versions.  Casting such a value to string drops the original
        # `Z` suffix, and reparsing that string as local time shifts the expected
        # start by the host UTC offset.  Preserve the DateTime kind when it has
        # already been parsed; only parse strings as round-trip ISO timestamps.
        $expected = if ($Record.started_at -is [DateTime]) {
            ([DateTime]$Record.started_at).ToUniversalTime()
        } else {
            [DateTimeOffset]::Parse(
                [string]$Record.started_at,
                [Globalization.CultureInfo]::InvariantCulture,
                [Globalization.DateTimeStyles]::RoundtripKind
            ).UtcDateTime
        }
        return [Math]::Abs(($process.StartTime.ToUniversalTime() - $expected).TotalSeconds) -le 30
    } catch { return $false }
}

function Set-ApiRecordFromListener {
    $listener = Get-NetTCPConnection -LocalAddress "127.0.0.1" -LocalPort 8000 `
        -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $listener) { return $false }
    $process = Get-Process -Id ([int]$listener.OwningProcess) -ErrorAction SilentlyContinue
    if ($null -eq $process) { return $false }
    $records["api"] = [PSCustomObject]@{
        name = "api"
        pid = [int]$process.Id
        started_at = $process.StartTime.ToUniversalTime().ToString("o")
    }
    return $true
}

function Save-ServiceState {
    [PSCustomObject]@{
        updated_at = (Get-Date).ToUniversalTime().ToString("o")
        runtime_attestation_json = $runtimeAttestationJson
        processes = @($records.Values | Sort-Object name)
    } | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath "$stateFile.tmp" -Encoding UTF8
    Move-Item -LiteralPath "$stateFile.tmp" -Destination $stateFile -Force
}

$records = @{}
$newServiceNames = @()
$stateAttestationMatches = $false
if (Test-Path -LiteralPath $stateFile) {
    try {
        $saved = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
        $stateAttestationMatches = (
            [string]$saved.runtime_attestation_json -eq $runtimeAttestationJson
        )
        @($saved.processes) | ForEach-Object {
            if (Test-RecordedProcess $_) { $records[[string]$_.name] = $_ }
        }
        if (-not $stateAttestationMatches) {
            foreach ($record in @($records.Values)) {
                if (-not (Test-RecordedProcess $record)) { continue }
                & taskkill.exe /PID ([int]$record.pid) /T /F | Out-Null
                if ($LASTEXITCODE -ne 0) {
                    throw "Failed to stop obsolete current service $($record.name)"
                }
            }
            $records = @{}
        }
    } catch {
        if ($records.Count -gt 0) { throw }
        $records = @{}
        $stateAttestationMatches = $false
    }
}

if (-not $records.ContainsKey("api") -and $stateAttestationMatches) {
    try {
        $existingHealth = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v2/health" `
            -TimeoutSec 5
        if ($existingHealth.quality.state -eq "ok") {
            Set-ApiRecordFromListener | Out-Null
        }
    } catch { }
}

if ($records.ContainsKey("gc-worker")) {
    $gcRecord = $records["gc-worker"]
    if (Test-RecordedProcess $gcRecord) {
        Stop-Process -Id ([int]$gcRecord.pid) -Force
    }
    $records.Remove("gc-worker")
}

$requiredServices = @(
    "api",
    "suite-worker",
    "asset-export-worker",
    "processing-diagnostic-worker",
    "daily-refresh-worker"
)
if (-not $DisableProductWorker) { $requiredServices += "product-worker" }

# Fail immediately when another application owns the API port.  Without this
# check the generic readiness loop waits for its full timeout while polling the
# unrelated service, which hides the actionable PID/process identity.
if (-not $records.ContainsKey("api")) {
    $occupiedListener = Get-NetTCPConnection -LocalAddress "127.0.0.1" `
        -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -ne $occupiedListener) {
        $occupiedProcess = Get-Process -Id ([int]$occupiedListener.OwningProcess) `
            -ErrorAction SilentlyContinue
        $occupiedName = if ($null -ne $occupiedProcess) {
            [string]$occupiedProcess.ProcessName
        } else {
            "unknown"
        }
        throw (
            "Candidate API port 127.0.0.1:8000 is already owned by PID " +
            "$($occupiedListener.OwningProcess) ($occupiedName). Stop the conflicting " +
            "application or container before starting Candidate services."
        )
    }
}

if ($DisableProductWorker -and $records.ContainsKey("product-worker")) {
    $productRecord = $records["product-worker"]
    if (Test-RecordedProcess $productRecord) {
        Stop-Process -Id ([int]$productRecord.pid) -Force
    }
    $records.Remove("product-worker")
}

if ($DisableProductWorker) {
    & $python -c "from style_rotation.runtime.suite_worker_readiness import LocalSuiteWorkerHeartbeat, default_product_heartbeat_path; LocalSuiteWorkerHeartbeat(default_product_heartbeat_path()).write(worker_key='current-product-worker-local', state='disabled')"
    if ($LASTEXITCODE -ne 0) { throw "Unable to publish disabled Product Worker readiness" }
}

foreach ($name in $requiredServices) {
    if (-not $records.ContainsKey($name)) {
        $arguments = @(
            "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-WindowStyle", "Hidden", "-File", ('"{0}"' -f $runner),
            "-Service", $name, "-PollSeconds", [string]$PollSeconds
        )
        $process = Start-Process -FilePath $powershell -ArgumentList $arguments `
            -WorkingDirectory $workspace -WindowStyle Hidden -PassThru
        $records[$name] = [PSCustomObject]@{
            name = $name
            pid = [int]$process.Id
            started_at = (Get-Date).ToUniversalTime().ToString("o")
        }
        $newServiceNames += $name
    }
}

Save-ServiceState

$deadline = (Get-Date).AddSeconds($HealthTimeoutSeconds)
do {
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v2/health" -TimeoutSec 5
        $readiness = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v2/workspace/graph-suite-runtime/readiness" -TimeoutSec 5
        $productReadiness = if ($DisableProductWorker) {
            $null
        } else {
            Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v2/current/products/runtime/readiness" -TimeoutSec 5
        }
        $runtimeStatus = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v2/runtime-status" -TimeoutSec 5
        if (-not (Test-RecordedProcess $records["api"])) {
            Set-ApiRecordFromListener | Out-Null
        }
        $servicesAlive = @(
            $requiredServices | Where-Object {
                $records.ContainsKey($_) -and (Test-RecordedProcess $records[$_])
            }
        ).Count -eq $requiredServices.Count
        if (
            $health.quality.state -eq "ok" -and
            $readiness.ready -eq $true -and
            $readiness.worker_key -eq $expectedSuiteWorkerKey -and
            ($DisableProductWorker -or (
                $productReadiness.ready -eq $true -and
                $productReadiness.worker_key -eq $expectedProductWorkerKey
            )) -and
            $runtimeStatus.mode -eq "active" -and
            $runtimeStatus.research_editing_allowed -eq $true -and
            $servicesAlive
        ) { break }
    } catch { }
    Start-Sleep -Milliseconds 500
} while ((Get-Date) -lt $deadline)

if ((Get-Date) -ge $deadline) {
    foreach ($name in $newServiceNames) {
        if (-not $records.ContainsKey($name)) { continue }
        $record = $records[$name]
        if (Test-RecordedProcess $record) {
            & taskkill.exe /PID ([int]$record.pid) /T /F | Out-Null
        }
        $records.Remove($name)
    }
    if ($records.Count -gt 0) {
        Save-ServiceState
    } elseif (Test-Path -LiteralPath $stateFile) {
        Remove-Item -LiteralPath $stateFile
    }
    throw "A required current v0.23 API or worker service did not become ready"
}
Save-ServiceState
Write-Output "Current v0.23 local services are ready at http://127.0.0.1:8000"
Write-Output "Runtime attestation: $runtimeAttestationJson"
