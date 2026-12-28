# Runs the AI4Mooney daily job once and appends output to logs\daily-YYYY-MM-DD.log.
# Called by Windows Task Scheduler (see install_task.ps1). ASCII-only on purpose:
# Windows PowerShell 5.1 may misread UTF-8 scripts without a BOM.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    $python = "python"
}
Set-Location -LiteralPath $root
$logDir = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$env:PYTHONIOENCODING = "utf-8"
$log = Join-Path $logDir ("daily-" + (Get-Date -Format "yyyy-MM-dd") + ".log")
& $python "run.py" daily *>> $log
exit $LASTEXITCODE
