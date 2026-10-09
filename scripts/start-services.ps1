param(
    [int]$HealthTimeoutSeconds = 180,
    [switch]$SkipFrontendBuild
)

$ErrorActionPreference = "Stop"
$workspace = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $PSScriptRoot "run-service.ps1"
$env:PYTHONPATH = Join-Path $workspace "src"
$env:PYTHONUTF8 = "1"
$runtimeDirectory = if ($env:LOCALAPPDATA) {
    Join-Path $env:LOCALAPPDATA "style-rotation\current-services"
} else {
    Join-Path $workspace ".codex_work\current-services"
}
$stateFile = Join-Path $runtimeDirectory "services.json"
$activeBinding = Get-Content -LiteralPath (Join-Path $workspace "deployment\active-runtime.json") -Raw | ConvertFrom-Json
$requirePipeline = $activeBinding.development_runtime -eq "v0.30"

$powershell = (Get-Command powershell.exe -ErrorAction Stop).Source

if ($HealthTimeoutSeconds -lt 10) { throw "HealthTimeoutSeconds must be at least 10" }

$pythonCandidates = @(
    @(
        $env:STYLE_ROTATION_PYTHON,
        (Join-Path $workspace ".venv\Scripts\python.exe"),
        (Join-Path $env:USERPROFILE ".cache\style-rotation\venv\Scripts\python.exe")
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
)
if ($pythonCandidates.Count -eq 0) { throw "No current Python runtime was found" }
$python = $pythonCandidates[0]
if ($requirePipeline) {
    & $python -m style_rotation.runtime.storage_preflight
    if ($LASTEXITCODE -ne 0) { throw "Candidate storage unavailable; start Docker Desktop and check the existing MigratoryBird stores" }
}
$contractReleaseAttestationJson = (& $python (
    Join-Path $PSScriptRoot "validate_current_contract_release.py"
)).Trim()
if ($LASTEXITCODE -ne 0 -or -not $contractReleaseAttestationJson) {
    throw "Current contract release validation failed"
}
try {
    $contractReleaseAttestation = $contractReleaseAttestationJson | ConvertFrom-Json
} catch {
    throw "Current contract release validation returned invalid JSON"
}
$supportedReleases = @{
    "0.25.0" = @("MigratoryBird-v0.25", "v025_verified_database_active")
    "0.26.0" = @("MigratoryBird-v0.26", "v026_verified_database_active")
    "0.30.0" = @("MigratoryBird-v0.30", "v030_verified_database_active")
}
$expectedRelease = $supportedReleases[$contractReleaseAttestation.contract_version]
if (
    $contractReleaseAttestation.status -ne "validated" -or
    -not $expectedRelease -or
    $contractReleaseAttestation.release_key -ne $expectedRelease[0] -or
    $contractReleaseAttestation.database_transition -ne $expectedRelease[1]
) {
    throw "Current contract release validation returned an unsupported release"
}

$runtimeAttestationJson = (& $python -c "import json, pathlib, style_rotation; from style_rotation.config.current_release import current_release_manifest; current=current_release_manifest(); print(json.dumps({'contract_version':current.system_version,'database_transition':current.database_transition,'module_root':str(pathlib.Path(style_rotation.__file__).resolve())},sort_keys=True,separators=(',',':'))) ").Trim()
if ($LASTEXITCODE -ne 0 -or -not $runtimeAttestationJson) {
    throw "Unable to resolve the current runtime attestation"
}
$runtimeAttestation = $runtimeAttestationJson | ConvertFrom-Json
$sourceRoot = Join-Path $workspace "src\style_rotation"
[string[]]$sourceFiles = @(Get-ChildItem -LiteralPath $sourceRoot -Recurse -File -Filter "*.py" | ForEach-Object { $_.FullName })
[Array]::Sort($sourceFiles, [StringComparer]::Ordinal)
$sourceDigestInput = @(
    foreach ($sourceFile in $sourceFiles) {
        $relativePath = $sourceFile.Substring($sourceRoot.Length)
        $contentHash = (Get-FileHash -LiteralPath $sourceFile -Algorithm SHA256).Hash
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
$runtimeAttestation | Add-Member -NotePropertyName contract_release_sha256 `
    -NotePropertyValue $contractReleaseAttestation.contract_release_sha256
# A changed database/development binding must restart an otherwise identical API.
$bindingFingerprint = @(
    "active-runtime.json", "v030-runtime.json" | ForEach-Object {
        $bindingPath = Join-Path $workspace "deployment\$_"
        if (Test-Path -LiteralPath $bindingPath) {
            (Get-FileHash -LiteralPath $bindingPath -Algorithm SHA256).Hash
        }
    }
) -join ":"
$runtimeAttestation | Add-Member -NotePropertyName runtime_binding_fingerprint `
    -NotePropertyValue $bindingFingerprint
$runtimeAttestationJson = $runtimeAttestation | ConvertTo-Json -Compress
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

$serviceNameByWorker = @{
    api = "api"
}
$requiredServices = @(
    $contractReleaseAttestation.workers | ForEach-Object {
        if (-not $serviceNameByWorker.ContainsKey([string]$_)) {
            throw "Current Release declares an unknown worker: $_"
        }
        $serviceNameByWorker[[string]$_]
    }
)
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

foreach ($recordName in @($records.Keys)) {
    if ($requiredServices -contains $recordName) { continue }
    $obsoleteRecord = $records[$recordName]
    if (Test-RecordedProcess $obsoleteRecord) {
        Stop-Process -Id ([int]$obsoleteRecord.pid) -Force
    }
    $records.Remove($recordName)
}

foreach ($name in $requiredServices) {
    if (-not $records.ContainsKey($name)) {
        $arguments = @(
            "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-WindowStyle", "Hidden", "-File", ('"{0}"' -f $runner),
            "-Service", $name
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
        $runtimeStatus = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v2/runtime-status" -TimeoutSec 5
        if (-not (Test-RecordedProcess $records["api"])) {
            Set-ApiRecordFromListener | Out-Null
        }
        $servicesAlive = @(
            $requiredServices | Where-Object {
                $records.ContainsKey($_) -and (Test-RecordedProcess $records[$_])
            }
        ).Count -eq $requiredServices.Count
        $pipelineReady = $true
        if ($requirePipeline) {
            $dataStatus = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v2/pipeline-health" -TimeoutSec 5
            $pipelineReady = $dataStatus.worker_alive -eq $true
        }
        if (
            $pipelineReady -and
            $health.quality.state -eq "ok" -and
            $runtimeStatus.mode -eq "active" -and
            $runtimeStatus.research_editing_allowed -eq $true -and
            $runtimeStatus.product_operations_allowed -eq $true -and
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
    throw "The required current API service did not become ready"
}
Save-ServiceState
if ($requirePipeline) {
    Write-Output "v0.30.0 services and automatic updater are ready at http://127.0.0.1:8000"
} else {
    Write-Output "Current $($contractReleaseAttestation.contract_version) local services are ready at http://127.0.0.1:8000"
}
Write-Output "Contract release attestation: $contractReleaseAttestationJson"
Write-Output "Runtime attestation: $runtimeAttestationJson"
