# Register the bridge as a logon task in Windows Task Scheduler.
# Paths are resolved relative to this script's folder: the bridge
# (phone_bridge.py) lives in the repository root, one level up.
# Adjust $python if your Python 3.12 lives elsewhere.

$root = Split-Path $PSScriptRoot -Parent
$python = 'C:\Program Files\Python312\pythonw.exe'
$bridge = Join-Path $root 'phone_bridge.py'

$action = New-ScheduledTaskAction -Execute $python -Argument $bridge -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName 'PhoneForAI' -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Get-ScheduledTask -TaskName 'PhoneForAI' | Select-Object TaskName, State
