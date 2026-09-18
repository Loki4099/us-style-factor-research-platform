# Run manually in an Administrator PowerShell. Candidate evidence only.
$ErrorActionPreference = 'Stop'
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Administrator PowerShell is required.' }
$repoRoot = Split-Path $PSScriptRoot -Parent
$evidenceRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot 'data/v025-p1/product-evidence'))
$report = Get-Content -LiteralPath (Join-Path $repoRoot 'reports/v0.25/frontend-product-acceptance-progress.json') -Raw | ConvertFrom-Json
if ($report.service_account -ne 'LTQ\17866') { throw 'Unexpected service account' }
foreach ($item in $report.blocked_references) {
    $filePath = [IO.Path]::GetFullPath((Join-Path $evidenceRoot $item.uri))
    if (-not $filePath.StartsWith($evidenceRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw 'Path outside candidate evidence root' }
    $versionPath = Split-Path $filePath -Parent
    if ((Get-Item -LiteralPath $versionPath -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Reparse point rejected' }
    & takeown.exe /F $versionPath /A /R /D Y
    if ($LASTEXITCODE -ne 0) { throw 'Taking ownership failed' }
    & icacls.exe $versionPath /grant 'LTQ\17866:(OI)(CI)M' /T
    if ($LASTEXITCODE -ne 0) { throw 'Granting candidate service access failed' }
    if ((Get-FileHash -LiteralPath $filePath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $item.sha256) { throw 'Original evidence hash differs' }
}
Write-Host 'Candidate evidence access repaired; original hashes preserved. No product data deleted. Retry archive from the product page.'
