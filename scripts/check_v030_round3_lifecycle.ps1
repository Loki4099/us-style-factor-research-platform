param([string]$Label = "pwsh")
$ErrorActionPreference = "Stop"
$workspace = Split-Path -Parent $PSScriptRoot
$startText = [IO.File]::ReadAllText((Join-Path $PSScriptRoot "start-services.ps1"))
$begin = $startText.IndexOf('$sourceRoot =')
$end = $startText.IndexOf('$runtimeAttestation | Add-Member', $begin)
. ([scriptblock]::Create($startText.Substring($begin, $end - $begin)))
$stopText = [IO.File]::ReadAllText((Join-Path $PSScriptRoot "stop-services.ps1"))
$stopText = $stopText.Replace('$workspace = Split-Path -Parent $PSScriptRoot', '$workspace = "C:/Dev/MigratoryBird"')
$results = @()
foreach ($case in @("already-exited", "child-survives", "pid-reused")) {
    $results += & {
        param($scenario, $stopSource)
        $script:stoppedFake = $false
        $script:removedFake = $false
        $stamp = [DateTime]::UtcNow.AddMinutes(-5)
        $fakeRecord = [pscustomobject]@{ pid=42420; name="fixture"; started_at=$stamp.ToString("o") }
        $fakeState = @{ processes=@($fakeRecord) } | ConvertTo-Json -Depth 4
        function Test-Path { param($LiteralPath) return $true }
        function Get-Content { param($LiteralPath, [switch]$Raw) return $fakeState }
        function Get-CimInstance {
            param($ClassName)
            return [pscustomobject]@{ ProcessId=42421; ParentProcessId=42420; CreationDate=$stamp.AddSeconds(1) }
        }
        function Get-Process {
            param($Id, $ErrorAction)
            if (-not $script:stoppedFake) {
                $started = if ($scenario -eq "pid-reused") { $stamp.AddMinutes(2) } else { $stamp }
                return [pscustomobject]@{ Id=$Id; StartTime=$started }
            }
            if ($scenario -eq "child-survives" -and $Id -eq 42421) {
                return [pscustomobject]@{ Id=$Id; StartTime=$stamp.AddSeconds(1) }
            }
            return $null
        }
        function taskkill.exe {
            $script:stoppedFake = $true
            $global:LASTEXITCODE = 1
            Write-Error "fixture: process already exited" -ErrorAction Continue
        }
        function Remove-Item { param($LiteralPath) $script:removedFake = $true }
        $failure = $null
        try { $null = & ([scriptblock]::Create($stopSource)) } catch { $failure = $_.Exception.Message }
        if ($scenario -eq "already-exited") {
            if ($failure -or -not $script:removedFake) { throw "Exited process incorrectly reported failed: $failure" }
        } elseif ($scenario -eq "child-survives") {
            if ($failure -notlike '*tree is still alive*' -or $script:removedFake) { throw "Surviving child was hidden: $failure" }
        } else {
            if ($failure -notlike '*start time does not match*' -or $script:stoppedFake) { throw "Reused PID was stopped" }
        }
        [pscustomobject]@{case=$scenario;passed=$true}
    } $case $stopText
}
[pscustomobject]@{version=$PSVersionTable.PSVersion.ToString();source_fingerprint=$sourceFingerprint;tests=$results} | ConvertTo-Json -Depth 5 | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $workspace "reports/v0.30/p1/round3/lifecycle-$Label.json")
Write-Output "$Label $sourceFingerprint 3/3 passed (mocked processes only)"
