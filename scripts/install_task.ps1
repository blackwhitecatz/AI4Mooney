# Registers (or updates) the AI4Mooney daily Windows scheduled task.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1
#        optional: -At "15:30" to change the time (also stored in settings; earliest 15:10)
param(
    [string]$TaskName = "AI4Mooney_Daily",
    [string]$At = ""
)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "Virtualenv not found at .venv. Create it and install requirements.txt first."
}
Push-Location -LiteralPath $root
try {
    if (-not $At) {
        $At = (& $python "run.py" time).Trim()
        if ($LASTEXITCODE -ne 0) {
            throw "Could not read run time from settings."
        }
    }
    if ($At -notmatch '^([01]\d|2[0-3]):[0-5]\d$') {
        throw "Invalid time '$At'. Expected HH:MM in 24-hour format."
    }
    if ($At -lt "15:10") {
        throw "Run time '$At' is earlier than 15:10. The daily task cannot run before the A-share close (15:10 Beijing time)."
    }
    & $python "run.py" time $At | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Could not save run time."
    }
    $runner = Join-Path $root "scripts\run_daily.ps1"
    $action = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`""
    & schtasks.exe /Create /TN $TaskName /SC WEEKLY /D MON,TUE,WED,THU,FRI /ST $At /TR $action /F | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "schtasks failed with exit code $LASTEXITCODE"
    }
    Write-Host "Scheduled task '$TaskName' will run Mon-Fri at $At (Windows local time)."
    Write-Host "The job itself skips weekends, holidays and days without fresh data."
} finally {
    Pop-Location
}
