param([Parameter(Mandatory)][string]$Evidence)
. "$PSScriptRoot/harness.ps1"
if (-not (Test-Path (Join-Path $Evidence 'session.json'))) { exit 0 }
$done = Join-Path $Evidence 'cleanup.txt'
if ((Test-Path $done) -and (Get-Content $done -Raw) -match '^CLEANUP PASSED:') {
    'CLEANUP ALREADY PASSED: this session was cleaned by an earlier pass; recorded process ids were not inspected again' | Add-Content $done
    exit 0
}
$session = Read-Session $Evidence
$app = Get-Process -Id $session.pid -ErrorAction SilentlyContinue
if ($app) {
    $app = Get-App $session
    $null = $app.CloseMainWindow()
    if (-not $app.WaitForExit(10000)) {
        Stop-Process -Id $app.Id -Force
        Assert-That ($app.WaitForExit(5000)) 'Owned process did not exit'
    }
}
$owned = $false
if ($session.PSObject.Properties.Name -contains 'bridge_pid') {
    $bridge = Get-Process -Id $session.bridge_pid -ErrorAction SilentlyContinue
    if ($bridge -and $bridge.StartTime.ToUniversalTime().Ticks.ToString() -eq $session.bridge_start_ticks -and $bridge.Path -eq $session.bridge_exe) {
        Stop-Process -Id $bridge.Id -Force
        Assert-That ($bridge.WaitForExit(5000)) 'Fake bridge survived cleanup'
        $owned = $true
    } elseif ($bridge) {
        $reused = [PSCustomObject]@{ recorded_pid = $session.bridge_pid; recorded_start = $session.bridge_start_ticks; recorded_exe = $session.bridge_exe; observed_start = $bridge.StartTime.ToUniversalTime().Ticks.ToString(); observed_exe = $bridge.Path }
        $reused | ConvertTo-Json | Set-Content (Join-Path $session.evidence 'bridge-pid-reused.json')
    }
}
if (Test-Path "$($session.root)/local/Messages") {
    Copy-Item "$($session.root)/local/Messages" (Join-Path $session.evidence 'final-data') -Recurse -Force
}
$registry = "HKCU:\Software\MessagesVerification\$($session.id)"
if (Test-Path $registry) {
    Get-ItemProperty "$registry\Software\Messages" -ErrorAction SilentlyContinue | Format-List | Out-File (Join-Path $session.evidence 'preferences.txt')
    Remove-Item $registry -Recurse -Force
}
if (Test-Path $session.root) { Remove-Item $session.root -Recurse -Force }
$assertions = @(
    @{ Condition = (-not (Test-Path $session.root)); Message = 'Scratch data survived cleanup' },
    @{ Condition = (-not (Test-Path $registry)); Message = 'Scratch registry survived cleanup' },
    @{ Condition = ($null -eq (Get-Process -Id $session.pid -ErrorAction SilentlyContinue)); Message = 'Owned process survived cleanup' })
if ($owned) { $assertions += @{ Condition = ($null -eq (Get-Process -Id $session.bridge_pid -ErrorAction SilentlyContinue)); Message = 'Fake bridge survived cleanup' } }
foreach ($assertion in $assertions) { Assert-That $assertion.Condition $assertion.Message }
'CLEANUP PASSED: owned process, scratch registry and scratch data removed; evidence retained' | Set-Content (Join-Path $session.evidence 'cleanup.txt')
