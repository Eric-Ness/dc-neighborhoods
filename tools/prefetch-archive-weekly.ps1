# Weekly refill of the "100 years ago this week" archive cache (ingest/archive_cache), run by a Windows scheduled
# task on this machine. loc.gov refuses GitHub's runners, so the nightly run only reads this cache; without a refill
# it runs out six weeks after the last prefetch and the History pages show "not fetched yet".
#
# Works in its own checkout (..\DCNeighborhoods-prefetch, a git worktree on a detached HEAD) so it never touches
# uncommitted work in the main folder. It updates that checkout to origin/main, runs the prefetch twice (the second
# pass retries searches loc.gov refused), commits only ingest/archive_cache and pushes to main.
#
# Register (once, from PowerShell):  powershell -ExecutionPolicy Bypass -File tools\prefetch-archive-weekly.ps1 -Register
# Run now:                           Start-ScheduledTask -TaskName "DC neighborhoods archive prefetch"
# Remove:                            Unregister-ScheduledTask -TaskName "DC neighborhoods archive prefetch"
# Log: ..\DCNeighborhoods-prefetch.log (next to this repo's folder)

param([switch]$Register)

# Not 'Stop': Windows PowerShell turns any stderr line from git or python into an error; exit codes are checked instead.
$ErrorActionPreference = 'Continue'
$TaskName = 'DC neighborhoods archive prefetch'
$Repo = Split-Path -Parent $PSScriptRoot
$Work = Join-Path (Split-Path -Parent $Repo) 'DCNeighborhoods-prefetch'
$Log = "$Work.log"

if ($Register) {
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    # Sunday 10 a.m.; StartWhenAvailable runs a missed week as soon as the computer is on again.
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At 10am
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 8) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RunOnlyIfNetworkAvailable
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -Description 'Refills ingest/archive_cache from loc.gov and pushes it (tools/prefetch-archive-weekly.ps1).' -Force | Out-Null
    Write-Output "Registered '$TaskName': Sundays at 10 a.m. Log: $Log"
    return
}

function Write-Log($msg) { "$(Get-Date -Format s) $msg" | Add-Content -Encoding utf8 $Log }
function Invoke-Git { & git -C $Work @args 2>&1 | ForEach-Object { Write-Log "  git: $_" }; if ($LASTEXITCODE) { throw "git $args failed" } }

try {
    Write-Log 'Start'
    & git -C $Repo fetch -q origin main 2>&1 | ForEach-Object { Write-Log "  git: $_" }
    if ($LASTEXITCODE) { throw 'git fetch failed' }
    if (-not (Test-Path $Work)) {
        & git -C $Repo worktree add -q --detach $Work origin/main 2>&1 | ForEach-Object { Write-Log "  git: $_" }
        if ($LASTEXITCODE) { throw 'git worktree add failed' }
    }
    Invoke-Git checkout -q --detach origin/main
    Invoke-Git clean -q -fd ingest/archive_cache

    foreach ($pass in 1, 2) {
        Write-Log "Prefetch pass $pass"
        & python -u (Join-Path $Work 'ingest\prefetch_archive.py') --weeks 6 2>&1 | ForEach-Object { Write-Log "  $_" }
    }

    Invoke-Git add ingest/archive_cache
    & git -C $Work diff --cached --quiet
    if ($LASTEXITCODE -eq 0) { Write-Log 'Nothing new to commit'; return }
    $count = (& git -C $Work diff --cached --name-only).Count
    Invoke-Git commit -q -m "data: prefetch 1926 archive clips ($count files)" -m 'Weekly run of tools/prefetch-archive-weekly.ps1.'
    Invoke-Git pull -q --no-rebase --no-edit origin main
    Invoke-Git push -q origin HEAD:main
    Write-Log "Pushed $count files"
} catch {
    Write-Log "FAILED: $_"
    exit 1
}
