param([string]$Label)
$sourceRoot=Join-Path (Split-Path -Parent $PSScriptRoot) 'src\style_rotation'
$rows=@(Get-ChildItem -LiteralPath $sourceRoot -Recurse -File -Filter '*.py' | Sort-Object FullName | ForEach-Object { $relative=$_.FullName.Substring($sourceRoot.Length); $digest=(Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash; "$relative=$digest" })
$algo=[Security.Cryptography.SHA256]::Create();$digest=([BitConverter]::ToString($algo.ComputeHash([Text.Encoding]::UTF8.GetBytes(($rows -join "`n")))) -replace '-','').ToLowerInvariant();$algo.Dispose()
[pscustomobject]@{version=$PSVersionTable.PSVersion.ToString();hash=$digest;rows=$rows} | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 -LiteralPath (Join-Path (Split-Path -Parent $PSScriptRoot) "reports/v0.30/p1/w7/attestation-$Label.json")
Write-Output "$Label $digest"
