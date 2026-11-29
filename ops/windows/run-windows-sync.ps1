param([Parameter(Mandatory = $true)][string]$PythonExecutable, [Parameter(Mandatory = $true)][string]$VaultPath)
$ErrorActionPreference = 'Stop'
$vaultPath = (Resolve-Path -LiteralPath $VaultPath).Path
$stateDirectory = Join-Path $env:LOCALAPPDATA 'WenKnowledgeSync'
$launcherRecord = Join-Path $stateDirectory 'windows-launcher-last-run.json'
$record = [ordered]@{ started = [DateTimeOffset]::Now.ToString('o'); status = 'starting' }
try {
    if (-not [IO.Path]::IsPathRooted($PythonExecutable) -or -not (Test-Path -LiteralPath $PythonExecutable -PathType Leaf)) { throw 'Configured Python executable is unavailable.' }
    $startInfo = [Diagnostics.ProcessStartInfo]::new()
    $startInfo.FileName = $PythonExecutable
    $startInfo.Arguments = '-m wen_ai_workspace.sync.engine --repo "' + $vaultPath + '"'
    $startInfo.WorkingDirectory = $vaultPath
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.StandardOutputEncoding = [Text.Encoding]::UTF8
    $startInfo.StandardErrorEncoding = [Text.Encoding]::UTF8
    $startInfo.EnvironmentVariables['PYTHONUTF8'] = '1'
    $process = [Diagnostics.Process]::Start($startInfo)
    $outputRead = $process.StandardOutput.ReadToEndAsync()
    $errorRead = $process.StandardError.ReadToEndAsync()
    $process.WaitForExit()
    $record['exit_code'] = $process.ExitCode
    $record['status'] = if ($process.ExitCode -eq 0) { 'ok' } else { 'failed' }
    $record['output'] = $outputRead.Result
    $record['error'] = $errorRead.Result
    $resultCode = $process.ExitCode
} catch {
    $record['status'] = 'launcher_failed'
    $record['error'] = $_.Exception.Message
    $resultCode = 1
} finally {
    $record['finished'] = [DateTimeOffset]::Now.ToString('o')
    $record | ConvertTo-Json | Set-Content -LiteralPath $launcherRecord -Encoding UTF8
}
exit $resultCode
