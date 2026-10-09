param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("api")]
    [string]$Service
)

$ErrorActionPreference = "Stop"
$env:PYTHONHOME = $null
$env:STYLE_ROTATION_ENVIRONMENT = "local"
$workspace = Split-Path -Parent $PSScriptRoot
$runtimeDirectory = if ($env:LOCALAPPDATA) {
    Join-Path $env:LOCALAPPDATA "style-rotation\current-services"
} else {
    Join-Path $workspace ".codex_work\current-services"
}
$stdoutLog = Join-Path $runtimeDirectory ("{0}.stdout.log" -f $Service)
$stderrLog = Join-Path $runtimeDirectory ("{0}.stderr.log" -f $Service)
$exitRecord = Join-Path $runtimeDirectory ("{0}.exit.json" -f $Service)

$pythonCandidates = @(
    @(
        $env:STYLE_ROTATION_PYTHON,
        (Join-Path $workspace ".venv\Scripts\python.exe"),
        (Join-Path $env:USERPROFILE ".cache\style-rotation\venv\Scripts\python.exe")
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
)
if ($pythonCandidates.Count -eq 0) { throw "No current Python runtime was found" }
$python = $pythonCandidates[0]

New-Item -ItemType Directory -Path $runtimeDirectory -Force | Out-Null
$arguments = @(
    "-m", "uvicorn", "style_rotation.api.app:create_app", "--factory",
    "--host", "127.0.0.1", "--port", "8000"
)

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
