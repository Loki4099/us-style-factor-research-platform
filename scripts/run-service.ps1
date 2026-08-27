param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("api", "suite-worker", "asset-export-worker", "product-worker", "gc-worker", "processing-diagnostic-worker", "daily-refresh-worker")]
    [string]$Service,
    [double]$PollSeconds = 1.0
)

$ErrorActionPreference = "Stop"
$env:PYTHONHOME = $null
$env:STYLE_ROTATION_ENVIRONMENT = "local"
$env:STYLE_ROTATION_LOCAL_DEVELOPMENT_ENABLED = "true"
$workspace = Split-Path -Parent $PSScriptRoot
$runtimeDirectory = if ($env:LOCALAPPDATA) {
    Join-Path $env:LOCALAPPDATA "style-rotation\current-services"
} else {
    Join-Path $workspace ".codex_work\current-services"
}
$env:STYLE_ROTATION_WORKER_HEARTBEAT_PATH = Join-Path $runtimeDirectory "suite-worker.json"
$stdoutLog = Join-Path $runtimeDirectory ("{0}.stdout.log" -f $Service)
$stderrLog = Join-Path $runtimeDirectory ("{0}.stderr.log" -f $Service)
$exitRecord = Join-Path $runtimeDirectory ("{0}.exit.json" -f $Service)

if ($PollSeconds -le 0) { throw "PollSeconds must be positive" }

$pythonCandidates = @(
    @(
        $env:STYLE_ROTATION_PYTHON,
        (Join-Path $env:USERPROFILE ".cache\style-rotation\venv\Scripts\python.exe"),
        (Join-Path $workspace ".venv\Scripts\python.exe")
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
)
if ($pythonCandidates.Count -eq 0) { throw "No current Python runtime was found" }
$python = $pythonCandidates[0]
$runtimeIdentity = (& $python -c "from style_rotation.runtime.runtime_contract import INTERMEDIATE_NUMERIC_ENCODING_VERSION as e; from style_rotation.runtime.suite_runtime_commands import SUITE_RUNTIME_EXECUTOR_VERSION as s; from style_rotation.runtime.suite_runtime_planner import PROCESSING_RUNTIME_EXECUTOR_VERSION as p, RUNTIME_CATALOG_VERSION as c; print(f'current-suite-worker-local|suite={s}|processing={p}|catalog={c}|encoding={e}')").Trim()
if ($LASTEXITCODE -ne 0 -or -not $runtimeIdentity) {
    throw "Unable to resolve the current runtime identity"
}

New-Item -ItemType Directory -Path $runtimeDirectory -Force | Out-Null
$arguments = switch ($Service) {
    "api" {
        @("-m", "uvicorn", "style_rotation.api.app:app", "--host", "127.0.0.1", "--port", "8000")
    }
    "suite-worker" {
        @(
        "-m", "style_rotation.cli.suite_worker",
        "--worker-id", $runtimeIdentity,
        "--forever", "--poll-seconds", [string]$PollSeconds
        )
    }
    "asset-export-worker" {
        @(
        "-m", "style_rotation.cli.asset_data_export_worker",
        "--worker-id", "current-asset-data-export-worker-local",
        "--forever", "--poll-seconds", [string]$PollSeconds
        )
    }
    "product-worker" {
        @(
        "-m", "style_rotation.cli.product_worker",
        "--worker-id", "current-product-worker-local",
        "--forever", "--poll-seconds", [string]$PollSeconds
        )
    }
    "gc-worker" {
        @(
        "-m", "style_rotation.cli.research_round_gc_worker",
        "--forever", "--poll-seconds", [string][Math]::Max($PollSeconds, 5.0)
        )
    }
    "processing-diagnostic-worker" {
        @(
        "-m", "style_rotation.cli.processing_diagnostic_worker",
        "--worker-id", "current-processing-diagnostic-worker-local",
        "--forever", "--poll-seconds", [string]$PollSeconds
        )
    }
    "daily-refresh-worker" {
        @(
        "-m", "style_rotation.cli.daily_refresh_worker",
        "--worker-id", "current-daily-refresh-worker-local",
        "--forever", "--poll-seconds", [string][Math]::Max($PollSeconds, 300.0)
        )
    }
}

$startedAt = (Get-Date).ToUniversalTime().ToString("o")
try {
    $process = Start-Process `
        -FilePath $python `
        -ArgumentList $arguments `
        -WorkingDirectory $workspace `
        -NoNewWindow `
        -PassThru `
        -Wait `
        -RedirectStandardOutput $stdoutLog `
        -RedirectStandardError $stderrLog
    $exitCode = $process.ExitCode
} catch {
    $_ | Out-String | Add-Content -LiteralPath $stderrLog -Encoding UTF8
    $exitCode = 1
}

[PSCustomObject]@{
    service = $Service
    started_at = $startedAt
    exited_at = (Get-Date).ToUniversalTime().ToString("o")
    exit_code = $exitCode
} | ConvertTo-Json | Set-Content -LiteralPath $exitRecord -Encoding UTF8
exit $exitCode
