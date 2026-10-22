# 评测结果同步：默认仅上传脱敏摘要（manifest.json+summary.md+payload_sha256.json），
# 经 SFTP 到服务器 inbox，再由服务器端 eval_archive.py 校验后归档 runs/<runId>（拒绝覆盖/重复导入）。
# 用法：
#   powershell -File 脚本/同步.ps1 -RunId 20261022-104229-99dc94   # 同步指定运行
#   powershell -File 脚本/同步.ps1 -All                            # 同步全部 pending/failed
#   powershell -File 脚本/同步.ps1 -Retry                          # 仅重试失败的
#   powershell -File 脚本/同步.ps1 -InitServer                     # 初始化服务器目录并部署校验脚本
#   powershell -File 脚本/同步.ps1 -RunId <id> -IncludeFull        # 显式附带完整报告（非默认）
param(
    [string]$RunId = '',
    [switch]$All,
    [switch]$Retry,
    [switch]$InitServer,
    [switch]$IncludeFull
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$evalRoot = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$confPath = Join-Path $evalRoot '同步配置.json'
$conf = Get-Content -LiteralPath $confPath -Raw -Encoding UTF8 | ConvertFrom-Json
$sshTarget = $conf.ssh_target
$remoteBase = $conf.remote_base
$archiveScript = Join-Path $evalRoot '脚本/lib/eval_archive.py'
$agentScript = Join-Path $evalRoot '脚本/lib/eval_agent.py'

function Test-Ssh {
    [bool](& ssh -o BatchMode=yes -o ConnectTimeout=8 $sshTarget 'echo SYNC_OK' 2>$null | Select-String -SimpleMatch 'SYNC_OK')
}

# PS5.1 下 native 命令写 stderr 会被 EAP=Stop 视为终止错误（NativeCommandError），
# 统一封装：调用期间降为 Continue，返回 @{code; out} 供调用方自行判断。
function Invoke-Ssh {
    param([string]$Cmd)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $out = & ssh -o BatchMode=yes $sshTarget $Cmd 2>&1
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    return @{ code = $code; out = (($out | ForEach-Object { "$_" }) -join "`n") }
}

function Invoke-Sftp {
    param([string]$BatchFile)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & sftp -o BatchMode=yes -b "$BatchFile" $sshTarget 2>&1 | Out-Null
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    return $code
}

function Set-Status($dir, $status, $remote, $err) {
    $state = [ordered]@{ run_id = (Split-Path -Leaf $dir); status = $status; updated = (Get-Date).ToString('o'); remote = $remote; error = $err }
    $state | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $dir '同步状态.json') -Encoding UTF8
}

if (-not (Get-Command ssh -ErrorAction SilentlyContinue) -or -not (Get-Command sftp -ErrorAction SilentlyContinue)) {
    Write-Error '未找到 OpenSSH 客户端（ssh/sftp）。'
    exit 2
}

if ($InitServer) {
    if (-not (Test-Ssh)) { Write-Error "SSH 无法连接 $sshTarget（检查 ~/.ssh/config 与密钥）。本地评测不受影响。"; exit 2 }
    Write-Host "初始化服务器目录 $remoteBase …"
    & ssh -o BatchMode=yes $sshTarget "sudo -n install -d -o agentops -g agentops '$remoteBase' '$remoteBase/inbox' '$remoteBase/runs' '$remoteBase/bin'"
    if ($LASTEXITCODE -ne 0) {
        $remoteBase = $conf.remote_fallback_base
        Write-Warning "无 sudo 或目录创建失败，回退到 $remoteBase"
        & ssh -o BatchMode=yes $sshTarget "mkdir -p $remoteBase/inbox $remoteBase/runs $remoteBase/bin"
        if ($LASTEXITCODE -ne 0) { Write-Error '远程目录创建失败（含回退路径）'; exit 2 }
    }
    & scp -o BatchMode=yes "$archiveScript" "${sshTarget}:$remoteBase/bin/eval_archive.py"
    if ($LASTEXITCODE -ne 0) { Write-Error '校验脚本上传失败'; exit 2 }
    & scp -o BatchMode=yes "$agentScript" "${sshTarget}:$remoteBase/bin/eval_agent.py"
    if ($LASTEXITCODE -ne 0) { Write-Error 'Agent驱动上传失败'; exit 2 }
    & ssh -o BatchMode=yes $sshTarget "python3 -c 'import json,hashlib,os,re,sys' && test -f $remoteBase/bin/eval_archive.py && test -f $remoteBase/bin/eval_agent.py && cd /opt/kb-mcp && /opt/kb-mcp/venv/bin/python -c 'import wen_ai_workspace.ai.worker' && echo ARCHIVE_READY"
    if ($LASTEXITCODE -ne 0) { Write-Error '远端 python3 / 校验脚本 / Agent 运行时不可用'; exit 2 }
    if ($conf.remote_base -ne $remoteBase) {
        $conf.remote_base = $remoteBase
        $conf | ConvertTo-Json | Set-Content -LiteralPath $confPath -Encoding UTF8
        Write-Host "已记录实际远端目录：$remoteBase"
    }
    Write-Host "服务器就绪：$sshTarget : $remoteBase"
    exit 0
}

$runsDir = Join-Path $evalRoot '报告/runs'
$targets = @()
if ($RunId) {
    if ($RunId -notmatch '^[A-Za-z0-9_-]{6,64}$') { Write-Error '非法 runId'; exit 2 }
    $targets = @(Join-Path $runsDir $RunId)
} else {
    $targets = @(Get-ChildItem -LiteralPath $runsDir -Directory -ErrorAction SilentlyContinue | ForEach-Object {
        $st = Join-Path $_.FullName '同步状态.json'
        $status = if (Test-Path $st) { (Get-Content $st -Raw -Encoding UTF8 | ConvertFrom-Json).status } else { 'pending' }
        if ($All -and $status -in @('pending','failed')) { $_.FullName }
        elseif ($Retry -and $status -eq 'failed') { $_.FullName }
    })
}
if (-not $targets) { Write-Host '没有待同步的运行。'; exit 0 }
if (-not (Test-Ssh)) {
    Write-Warning "SSH 无法连接 $sshTarget。本地结果不受影响；同步状态标记为失败，可稍后 -Retry。"
    foreach ($d in $targets) { if (Test-Path $d) { Set-Status $d 'failed' '' 'SSH 不可用' } }
    exit 2
}

$exitAll = 0
foreach ($dir in $targets) {
    if (-not (Test-Path $dir)) { continue }
    $id = Split-Path -Leaf $dir
    $outbox = Join-Path $env:TEMP "eval-outbox-$id"
    New-Item -ItemType Directory -Force -Path $outbox | Out-Null
    # 脱敏摘要集：远端文件名统一 ASCII，本地临时目录避免 sftp 批处理中文路径编码问题
    $pairs = [ordered]@{}
    if (Test-Path (Join-Path $dir '清单.json')) { $pairs['manifest.json'] = Join-Path $dir '清单.json' }
    if (Test-Path (Join-Path $dir '摘要.md')) { $pairs['summary.md'] = Join-Path $dir '摘要.md' }
    if ($IncludeFull) {
        if (Test-Path (Join-Path $dir 'result.json')) { $pairs['result.json'] = Join-Path $dir 'result.json' }
        if (Test-Path (Join-Path $dir 'report.html')) { $pairs['report.html'] = Join-Path $dir 'report.html' }
    }
    if (-not $pairs.Contains('manifest.json') -or -not $pairs.Contains('summary.md')) {
        Set-Status $dir 'failed' '' '缺少清单.json或摘要.md（先运行 测评.ps1 生成）'; $exitAll = 1; continue
    }
    $digests = [ordered]@{}
    foreach ($k in $pairs.Keys) {
        Copy-Item -LiteralPath $pairs[$k] -Destination (Join-Path $outbox $k) -Force
        $digests[$k] = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $outbox $k)).Hash.ToLower()
    }
    @{ files = $digests } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $outbox 'payload_sha256.json') -Encoding UTF8

    # staging 视为临时区：上传前清理该 runId 的旧 staging，保证重试幂等（runs/ 永不动）
    $r1 = Invoke-Ssh "rm -rf `"$remoteBase/inbox/$id`" `"$remoteBase/inbox/$id.partial`" && mkdir -p `"$remoteBase/inbox/$id.partial`""
    if ($r1.code -ne 0) { Set-Status $dir 'failed' '' ('远端 staging 目录创建失败: ' + $r1.out); $exitAll = 1; continue }
    $batch = Join-Path $env:TEMP ("sftp-eval-" + $id + ".txt")
    $lines = @()
    foreach ($k in (@($pairs.Keys) + 'payload_sha256.json')) {
        $localPath = (Join-Path $outbox $k) -replace '\\', '/'
        $lines += ('put "' + $localPath + '" "' + "$remoteBase/inbox/$id.partial/$k" + '"')
    }
    [IO.File]::WriteAllLines($batch, $lines)
    Write-Host "上传 $id → ${sshTarget}:$remoteBase/inbox/ …"
    $sftpCode = Invoke-Sftp $batch
    Remove-Item $batch -Force -ErrorAction SilentlyContinue
    Remove-Item $outbox -Recurse -Force -ErrorAction SilentlyContinue
    if ($sftpCode -ne 0) { Set-Status $dir 'failed' '' 'SFTP 上传失败'; Write-Warning "$id 上传失败"; $exitAll = 1; continue }

    $r2 = Invoke-Ssh "test -d `"$remoteBase/inbox/$id`" || mv -T `"$remoteBase/inbox/$id.partial`" `"$remoteBase/inbox/$id`"; python3 `"$remoteBase/bin/eval_archive.py`" --run `"$id`" --base `"$remoteBase`""
    $code = $r2.code
    $detail = (($r2.out -split "`n") | Where-Object { $_ } | Select-Object -First 5) -join ' '
    if ($code -eq 0) { Set-Status $dir 'synced' "${sshTarget}:$remoteBase/runs/$id" ''; Write-Host "$id 已归档（服务器校验通过）" }
    elseif ($code -eq 3) { Set-Status $dir 'duplicate' "${sshTarget}:$remoteBase/runs/$id" '服务器已存在该 runId，未覆盖未重复导入'; Write-Warning "$id 重复，未覆盖" }
    else { Set-Status $dir 'failed' "${sshTarget}:$remoteBase" ("远端校验/归档失败: " + $detail); Write-Warning "$id 远端校验失败：$detail"; $exitAll = 1 }
}
exit $exitAll
