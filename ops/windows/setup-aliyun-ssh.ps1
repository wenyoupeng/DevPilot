$ErrorActionPreference = 'Stop'
# Run in an elevated Windows PowerShell window. No credentials are stored.
$keyPath = Join-Path $env:USERPROFILE '.ssh\aliyun_agentops_ed25519'
if (-not (Test-Path -LiteralPath $keyPath)) { throw "Missing local private key: $keyPath" }
if (-not (Test-Path -LiteralPath "$keyPath.pub")) { throw 'Missing public key.' }
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script as the same Windows user with administrator elevation.'
}
Set-Service ssh-agent -StartupType Automatic
Start-Service ssh-agent
& ssh-add $keyPath
if ($LASTEXITCODE -ne 0) { throw 'ssh-add failed.' }
Get-Service ssh-agent | Select-Object Name, Status, StartType
& ssh-add -l
if ($LASTEXITCODE -ne 0) { throw 'Agent verification failed.' }
