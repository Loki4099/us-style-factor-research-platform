param(
    [UInt64]$MinimumShmBytes = 1073741824
)

$ErrorActionPreference = "Stop"
$workspace = Split-Path -Parent $PSScriptRoot
$dataMountTarget = "/var/lib/postgresql/data"

$specifications = @(
    [PSCustomObject]@{
        Project = "signalanalysisamerican"
        ComposeFile = Join-Path $workspace "compose.yaml"
        Service = "postgres"
        Database = "style_rotation_v024"
        RequireRunning = $true
    },
    [PSCustomObject]@{
        Project = "signalanalysisamerican"
        ComposeFile = Join-Path $workspace "compose.yaml"
        Service = "postgres-test"
        Database = "style_rotation_v024_test"
        RequireRunning = $false
    },
    [PSCustomObject]@{
        Project = "migratorybird-green"
        ComposeFile = Join-Path $workspace "compose.green.yaml"
        Service = "postgres-green"
        Database = "style_rotation_v024_green"
        RequireRunning = $false
    }
)

function Get-RenderedCompose {
    param([object]$Specification)
    $rendered = @(
        & docker compose -p $Specification.Project -f $Specification.ComposeFile `
            config --format json
    )
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to render Compose contract for $($Specification.Service)"
    }
    try {
        return (($rendered -join "`n") | ConvertFrom-Json)
    } catch {
        throw "Compose returned invalid JSON for $($Specification.Service): $($_.Exception.Message)"
    }
}

function Get-ServiceDefinition {
    param([object]$Rendered, [string]$Service)
    $property = $Rendered.services.PSObject.Properties[$Service]
    if ($null -eq $property) {
        throw "Compose service is missing: $Service"
    }
    return $property.Value
}

function Assert-NamedDataVolume {
    param([object[]]$Volumes, [string]$Service, [string]$Origin)
    $dataVolume = @(
        $Volumes | Where-Object {
            [string]$_.type -eq "volume" -and
            [string]$_.target -eq $dataMountTarget -and
            -not [string]::IsNullOrWhiteSpace([string]$_.source)
        }
    )
    if ($dataVolume.Count -ne 1) {
        throw "$Service must have exactly one named volume at $dataMountTarget ($Origin)"
    }
}

foreach ($specification in $specifications) {
    $rendered = Get-RenderedCompose $specification
    $serviceDefinition = Get-ServiceDefinition $rendered $specification.Service
    $declaredShmBytes = [UInt64]$serviceDefinition.shm_size
    if ($declaredShmBytes -lt $MinimumShmBytes) {
        throw (
            "$($specification.Service) declares shm_size=$declaredShmBytes; " +
            "expected at least $MinimumShmBytes bytes"
        )
    }
    Assert-NamedDataVolume @($serviceDefinition.volumes) $specification.Service "Compose"

    $containerIdLines = @(
        & docker compose -p $specification.Project -f $specification.ComposeFile `
            ps -q -a $specification.Service
    )
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to resolve the container for $($specification.Service)"
    }
    $containerId = ($containerIdLines -join "").Trim()
    if ([string]::IsNullOrWhiteSpace($containerId)) {
        if ($specification.RequireRunning) {
            throw "Required PostgreSQL container is missing: $($specification.Service)"
        }
        Write-Output "$($specification.Service): static contract ok; container not created"
        continue
    }

    $inspectionLines = @(& docker inspect $containerId)
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to inspect the container for $($specification.Service)"
    }
    $inspection = @(($inspectionLines -join "`n") | ConvertFrom-Json)[0]
    $actualShmBytes = [UInt64]$inspection.HostConfig.ShmSize
    if ($actualShmBytes -lt $MinimumShmBytes -or $actualShmBytes -ne $declaredShmBytes) {
        $repair = (
            "docker compose -p $($specification.Project) -f `"$($specification.ComposeFile)`" " +
            "up -d --no-deps --force-recreate --wait $($specification.Service)"
        )
        throw (
            "$($specification.Service) is stale: declared shm_size=$declaredShmBytes, " +
            "actual=$actualShmBytes. Recreate only this service without deleting volumes: $repair"
        )
    }

    $runtimeVolume = @(
        $inspection.Mounts | Where-Object {
            [string]$_.Type -eq "volume" -and
            [string]$_.Destination -eq $dataMountTarget -and
            -not [string]::IsNullOrWhiteSpace([string]$_.Name)
        }
    )
    if ($runtimeVolume.Count -ne 1) {
        throw "$($specification.Service) does not mount one named data volume at $dataMountTarget"
    }

    if ($specification.RequireRunning) {
        if ([string]$inspection.State.Status -ne "running") {
            throw "Required PostgreSQL container is not running: $($specification.Service)"
        }
        $health = [string]$inspection.State.Health.Status
        if ($health -ne "healthy") {
            throw "$($specification.Service) is not healthy (state=$health)"
        }
        & docker compose -p $specification.Project -f $specification.ComposeFile `
            exec -T $specification.Service pg_isready -U style_rotation `
            -d $specification.Database | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "pg_isready failed for $($specification.Service)"
        }
    }

    Write-Output (
        "$($specification.Service): shm_size=$actualShmBytes; " +
        "volume=$($runtimeVolume[0].Name); state=$($inspection.State.Status)"
    )
}

Write-Output "PostgreSQL container contracts are valid"
