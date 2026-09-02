[CmdletBinding()]
param(
    [ValidateRange(10, 180)]
    [int]$ReadyTimeoutSeconds = 90,
    [switch]$ShowDashboard
)

$ErrorActionPreference = "Stop"

$dockerDesktopPath = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
$dockerCliPath = Join-Path $env:ProgramFiles "Docker\Docker\DockerCli.exe"
$dockerPath = Join-Path $env:ProgramFiles "Docker\Docker\resources\bin\docker.exe"
$dockerRoot = Join-Path $env:LOCALAPPDATA "Docker"
$secretsRoot = Join-Path $env:LOCALAPPDATA "docker-secrets-engine"
$quarantineRoot = Join-Path $env:LOCALAPPDATA "Docker-runtime-quarantine"
$runtimeDirectories = @(
    [pscustomobject]@{ Path = (Join-Path $dockerRoot "run"); Label = "Docker-run" },
    [pscustomobject]@{ Path = $secretsRoot; Label = "docker-secrets-engine" }
)

function Test-DockerEngineReady {
    try {
        & $dockerPath info --format "{{.ServerVersion}}" *> $null
        return $LASTEXITCODE -eq 0
    } catch {
        # A stopped Docker daemon is an expected probe result.  Windows
        # PowerShell can otherwise promote docker.exe stderr to a terminating
        # NativeCommandError when ErrorActionPreference is Stop.
        return $false
    }
}

function Assert-LocalAppDataChild {
    param([Parameter(Mandatory = $true)][string]$Path)

    $localRoot = [System.IO.Path]::GetFullPath($env:LOCALAPPDATA).TrimEnd("\") + "\"
    $candidate = [System.IO.Path]::GetFullPath($Path)
    if (-not $candidate.StartsWith($localRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to manage a runtime path outside LOCALAPPDATA: $candidate"
    }
}

if (-not (Test-Path -LiteralPath $dockerDesktopPath)) {
    throw "Docker Desktop executable was not found: $dockerDesktopPath"
}

if (-not (Test-Path -LiteralPath $dockerPath)) {
    throw "Docker CLI executable was not found: $dockerPath"
}

if (Test-DockerEngineReady) {
    Write-Output "Docker engine is already ready; no runtime directories were changed."
    if ($ShowDashboard) {
        Start-Process -FilePath $dockerDesktopPath
    }
    exit 0
}

if (Test-Path -LiteralPath $dockerCliPath) {
    & $dockerCliPath -Shutdown 2>$null
}

$shutdownDeadline = (Get-Date).AddSeconds(20)
do {
    Start-Sleep -Milliseconds 500
    $dockerProcesses = Get-Process -Name "Docker Desktop", "com.docker.backend", "com.docker.build", "dockerd" -ErrorAction SilentlyContinue
} while ($dockerProcesses -and (Get-Date) -lt $shutdownDeadline)

if ($dockerProcesses) {
    $dockerProcesses | Stop-Process -Force
}

& wsl.exe --terminate docker-desktop *> $null
Start-Sleep -Seconds 1

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$sessionQuarantine = Join-Path $quarantineRoot $stamp
New-Item -ItemType Directory -Path $sessionQuarantine -Force | Out-Null

foreach ($runtimeDirectory in $runtimeDirectories) {
    Assert-LocalAppDataChild -Path $runtimeDirectory.Path

    if (Test-Path -LiteralPath $runtimeDirectory.Path) {
        $resolvedPath = (Resolve-Path -LiteralPath $runtimeDirectory.Path).Path
        Assert-LocalAppDataChild -Path $resolvedPath
        $destination = Join-Path $sessionQuarantine $runtimeDirectory.Label
        if (Test-Path -LiteralPath $destination) {
            throw "Runtime quarantine destination already exists: $destination"
        }
        Move-Item -LiteralPath $resolvedPath -Destination $destination
        Write-Output "Quarantined runtime directory: $resolvedPath -> $destination"
    }

    New-Item -ItemType Directory -Path $runtimeDirectory.Path -Force | Out-Null
}

$windowStyle = if ($ShowDashboard) { "Normal" } else { "Hidden" }
Start-Process -FilePath $dockerDesktopPath -WindowStyle $windowStyle

$readyDeadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
do {
    Start-Sleep -Seconds 2
    $ready = Test-DockerEngineReady
} while (-not $ready -and (Get-Date) -lt $readyDeadline)

if (-not $ready) {
    throw "Docker engine did not become ready within $ReadyTimeoutSeconds seconds. Runtime files remain recoverable in $sessionQuarantine"
}

$summary = & $dockerPath info --format "Server={{.ServerVersion}} Containers={{.Containers}} Running={{.ContainersRunning}} Images={{.Images}}"
Write-Output "Docker engine ready. $summary"
Write-Output "Runtime quarantine: $sessionQuarantine"
