param(
    [Parameter(Mandatory = $true, ParameterSetName = "Database")][string]$Database,
    [Parameter(Mandatory = $true, ParameterSetName = "Installation")][string]$InstallationRoot,
    [string]$PythonPath = "",
    [string]$TaskName = "",
    [ValidateRange(60, 10080)][int]$IntervalMinutes = 1440,
    [ValidatePattern('^\d{2}:\d{2}$')][string]$RunAt = "02:00",
    [switch]$Remove,
    [switch]$Apply
)

$ErrorActionPreference = "Stop"
$backend = Split-Path -Parent $MyInvocation.MyCommand.Path
if ($PSCmdlet.ParameterSetName -eq "Installation") {
    $root = (Resolve-Path -LiteralPath $InstallationRoot).Path
    $scriptPath = Join-Path $root "scheduled_backup.py"
    $configPath = Join-Path $root "data\branch.json"
    $config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
    if ($config.branch -cnotin @("PF", "PWD", "GT")) { throw "Invalid branch installation." }
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $id = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant()))).Replace("-", "").Substring(0,12)
    } finally { $hash.Dispose() }
    $managedName = "CheemaBackup-$($config.branch)-$id"
    if ($TaskName -and $TaskName -cne $managedName) { throw "Use the generated task name for this installation." }
    $TaskName = $managedName
    $workDirectory = $root
    $arguments = "-I -B `"$scriptPath`""
    $pollMinutes = 15
    if (-not $Remove) {
        if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) { throw "Install the branch scheduler first." }
        if (-not $PythonPath) {
            $runtime = & py -3.12 -c "import sys; print(sys._base_executable)"
            if ($LASTEXITCODE -ne 0 -or -not $runtime) { throw "Install 64-bit Python 3.12 first." }
            $PythonPath = Join-Path (Split-Path -Parent $runtime) "pythonw.exe"
        }
    }
} else {
    $databasePath = [System.IO.Path]::GetFullPath($Database)
    if (-not (Test-Path -LiteralPath $databasePath -PathType Leaf)) { throw "Database file does not exist: $databasePath" }
    if (-not $PythonPath) { $PythonPath = Join-Path $backend "venv\Scripts\python.exe" }
    if (-not $TaskName) {
        $safeName = [System.IO.Path]::GetFileNameWithoutExtension($databasePath) -replace '[^a-zA-Z0-9_-]', '-'
        $TaskName = "CheemaBackup-$safeName"
    }
    $scriptPath = Join-Path $backend "backup_manager.py"
    $arguments = "-B `"$scriptPath`" scheduled --database `"$databasePath`""
    $workDirectory = $backend
    $pollMinutes = $IntervalMinutes
}

if ($Remove) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $existing) {
        Write-Output "No task named '$TaskName' exists; nothing was changed."
        exit 0
    }
    if (-not $Apply) {
        Write-Output "Removal preview only. Re-run with -Remove -Apply to remove '$TaskName'."
        exit 0
    }
    $required = "REMOVE $TaskName"
    $confirmation = Read-Host "Type exactly '$required' to remove this task"
    if ($confirmation -cne $required) {
        throw "Task removal confirmation did not match."
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed task '$TaskName'. No database or backup files were deleted."
    exit 0
}

$python = (Resolve-Path -LiteralPath $PythonPath).Path
$triggerTime = [DateTime]::ParseExact($RunAt, "HH:mm", [Globalization.CultureInfo]::InvariantCulture)
$firstRun = (Get-Date).Date.Add($triggerTime.TimeOfDay)
if ($firstRun -le (Get-Date)) {
    $firstRun = $firstRun.AddDays(1)
}
$trigger = New-ScheduledTaskTrigger -Once -At $firstRun `
    -RepetitionInterval (New-TimeSpan -Minutes $pollMinutes) `
    -RepetitionDuration (New-TimeSpan -Days 3650)
$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $workDirectory
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$user = "$env:USERDOMAIN\$env:USERNAME"

if (-not $Apply) {
    Write-Output "Preview only; no task was installed."
    Write-Output "Task: $TaskName"
    Write-Output "Windows account: $user (limited, password-authenticated task)"
    Write-Output "Python: $python"
    Write-Output "Action: $arguments"
    Write-Output "Check interval: $pollMinutes minutes; start: $RunAt; missed runs start when available."
    Write-Output "Run again with -Apply to create the task. No administrator account is requested."
    exit 0
}

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    throw "Task '$TaskName' already exists. Choose another name or remove it explicitly."
}
if ($PSCmdlet.ParameterSetName -eq "Installation") {
    $required = "INSTALL $TaskName"
    if ((Read-Host "Type exactly '$required' to install this task") -cne $required) {
        throw "Task installation confirmation did not match."
    }
}
$credential = Get-Credential -UserName $user -Message "Windows password for this normal user account; Task Scheduler stores it for unattended runs."
if (-not $credential) {
    throw "Task registration cancelled."
}
$taskPassword = $credential.GetNetworkCredential().Password
$principal = New-ScheduledTaskPrincipal -UserId $credential.UserName -LogonType Password -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -User $credential.UserName -Password $taskPassword | Out-Null
Write-Output "Installed '$TaskName' for $($credential.UserName). Verify Last Run Result in Task Scheduler."
