# Registers a scheduled task that starts the harness at log-on and restarts it if it exits.
# Run once:   powershell -ExecutionPolicy Bypass -File deploy\install-windows-task.ps1
# Remove:     Unregister-ScheduledTask -TaskName PilotLight -Confirm:$false

$project = Split-Path -Parent $PSScriptRoot
$python = (Get-Command python -ErrorAction Stop).Source

$action = New-ScheduledTaskAction -Execute $python `
    -Argument "-m harness run --no-console --quiet" `
    -WorkingDirectory $project
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName "PilotLight" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Pilot Light always-on agent harness ($project)" -Force | Out-Null

Write-Host "Registered task 'PilotLight' for $project"
Write-Host "Start it now with: Start-ScheduledTask -TaskName PilotLight"
