param([Parameter(Mandatory = $true)][string]$VaultPath)
$ErrorActionPreference = 'Stop'
$vaultPath = (Resolve-Path -LiteralPath $VaultPath).Path
$pythonExecutable = (Get-Command python.exe -ErrorAction Stop).Source
$powershellExecutable = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$currentUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$stateDirectory = Join-Path $env:LOCALAPPDATA 'DevPilotKnowledgeSync'
[void][IO.Directory]::CreateDirectory($stateDirectory)
$privateAcl = [Security.AccessControl.DirectorySecurity]::new()
$privateAcl.SetAccessRuleProtection($true, $false)
foreach ($sid in @([Security.Principal.WindowsIdentity]::GetCurrent().User, [Security.Principal.SecurityIdentifier]::new('S-1-5-18'), [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))) {
    $rule = [Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
    $privateAcl.AddAccessRule($rule)
}
$existingAcl = Get-Acl -LiteralPath $stateDirectory
$expectedSids = @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value, 'S-1-5-18', 'S-1-5-32-544')
$unexpectedRules = @($existingAcl.Access | Where-Object { $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -notin $expectedSids -or $_.AccessControlType -ne 'Allow' })
if (-not $existingAcl.AreAccessRulesProtected -or $unexpectedRules.Count -gt 0) {
    Set-Acl -LiteralPath $stateDirectory -AclObject $privateAcl
}
$taskName = 'DevPilotKnowledgeSync'
$legacyArguments = '"' + (Join-Path $PSScriptRoot 'sync.py') + '" --repo "' + $vaultPath + '"'
$legacyLauncherArguments = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + (Join-Path $PSScriptRoot 'run-windows-sync.ps1') + '"'
$arguments = $legacyLauncherArguments + ' -PythonExecutable "' + $pythonExecutable + '" -VaultPath "' + $vaultPath + '"'
$existingTask = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existingTask) {
    $existingArguments = @($existingTask.Actions | ForEach-Object Arguments)
    if ($existingArguments -notcontains $arguments -and $existingArguments -notcontains $legacyArguments -and $existingArguments -notcontains $legacyLauncherArguments) { throw 'A different task already uses the DevPilotKnowledgeSync name.' }
}
$action = New-ScheduledTaskAction -Execute $powershellExecutable -Argument $arguments -WorkingDirectory $vaultPath
$daily = New-ScheduledTaskTrigger -Daily -At '02:40'
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $currentUser
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 15) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 15) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Hidden
$principal = New-ScheduledTaskPrincipal -UserId $currentUser -LogonType Interactive -RunLevel Limited
$definition = New-ScheduledTask -Action $action -Trigger @($daily, $atLogon) -Settings $settings -Principal $principal -Description 'Wen知识库：本地与 Gitee 双向同步。每天02:40及登录时运行；冲突停止并保留文档。'
Register-ScheduledTask -TaskName $taskName -InputObject $definition -Force | Select-Object TaskName, State
Start-ScheduledTask -TaskName $taskName
