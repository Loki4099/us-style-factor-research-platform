$ErrorActionPreference = 'Stop'
$workspace = Split-Path -Parent $PSScriptRoot
$localRoot = Join-Path $env:LOCALAPPDATA 'MigratoryBird'
$package = Get-Content -LiteralPath (Join-Path $workspace 'reports/v0.25/cleanup-recovery-package.json') -Raw | ConvertFrom-Json
if ($package.status -ne 'verified') { throw 'Recovery verification missing' }
foreach ($record in @($package)) {
    if ((Get-FileHash -LiteralPath $record.path -Algorithm SHA256).Hash.ToLowerInvariant() -ne $record.sha256) { throw 'Recovery package changed' }
}
$manifestPath = Join-Path $workspace 'reports/v0.25/cleanup-storage-copy.json'
if (Test-Path -LiteralPath $manifestPath) {
    $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
} else {
    $stream = [IO.File]::OpenRead("$manifestPath.gz")
    $gzip = [IO.Compression.GZipStream]::new($stream, [IO.Compression.CompressionMode]::Decompress)
    $reader = [IO.StreamReader]::new($gzip)
    try { $manifest = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose(); $gzip.Dispose(); $stream.Dispose() }
}
$parentRoot = Split-Path -Parent $workspace
$allowed = @(
    (Join-Path $workspace 'data/v024'),
    (Join-Path $parentRoot '.codex_work/worktrees/signalanalysis-v025/data/v025-p1'),
    (Join-Path $parentRoot '.codex_work/worktrees/signalanalysis-v025/reports'),
    (Join-Path $parentRoot '.codex_work/r6-preflight-pair-20260831')
)
$allowed += @(Get-ChildItem -LiteralPath (Join-Path $parentRoot '.codex_work') -Directory -Filter 'g4-ridge*20260901' | ForEach-Object FullName)
$allowed = @($allowed | ForEach-Object { [IO.Path]::GetFullPath($_).TrimEnd('\') + '\' })
$removed = 0
$removedBytes = [long]0
$failures = [Collections.Generic.List[object]]::new()
foreach ($item in $manifest.files) {
    if (-not $item.source) { continue }
    $source = [IO.Path]::GetFullPath([string]$item.source)
    if (-not (@($allowed | Where-Object { $source.StartsWith($_, [StringComparison]::OrdinalIgnoreCase) }).Count)) { throw "Unexpected source: $source" }
    $destination = [IO.Path]::GetFullPath((Join-Path $localRoot $item.relative))
    if (-not $destination.StartsWith(([IO.Path]::GetFullPath($localRoot) + '\'), [StringComparison]::OrdinalIgnoreCase)) { throw 'Destination escape' }
    try {
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw 'Source inaccessible or absent' }
        if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.ToLowerInvariant() -ne $item.sha256) { throw 'Source changed' }
        if ((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash.ToLowerInvariant() -ne $item.sha256) { throw 'Destination changed' }
        Remove-Item -LiteralPath $source -Force -ErrorAction Stop
        $removed++
        $removedBytes += [long]$item.bytes
    } catch {
        $failures.Add(@{ source = $source; reason = $_.Exception.Message })
    }
}
$result = @{ removed_files = $removed; removed_bytes = $removedBytes; retained = $failures.ToArray() }
$result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $workspace 'reports/v0.25/cleanup-source-removal.json') -Encoding utf8
@{ removed_files = $removed; removed_bytes = $removedBytes; retained_files = $failures.Count } | ConvertTo-Json
