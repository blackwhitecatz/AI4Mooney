# Removes the AI4Mooney daily Windows scheduled task.
param(
    [string]$TaskName = "AI4Mooney_Daily"
)
$ErrorActionPreference = "Continue"
& schtasks.exe /Query /TN $TaskName *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Scheduled task '$TaskName' does not exist."
    exit 0
}
& schtasks.exe /Delete /TN $TaskName /F | Out-Host
if ($LASTEXITCODE -ne 0) {
    throw "Could not delete scheduled task '$TaskName' (exit code $LASTEXITCODE)."
}
Write-Host "Deleted scheduled task '$TaskName'."
