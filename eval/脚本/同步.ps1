# 评测结果同步：默认上传脱敏结构化结果（manifest.json+summary.md+cases.json+payload_sha256.json），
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
if ($sshTarget -notmatch '^[A-Za-z0-9][A-Za-z0-9@._-]*$') { throw 'SSH目标别名无效' }
$remoteBase = $conf.remote_base
if ($remoteBase -notin @('/var/lib/devpilot/eval', '/var/lib/kb-eval')) { throw '当前平台仅支持受控评测归档目录，用户目录回退不再支持' }
$archiveScript = Join-Path $evalRoot '脚本/lib/eval_archive.py'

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

$serviceUser = $env:DEVPILOT_SERVICE_USER
if ([string]::IsNullOrWhiteSpace($serviceUser)) {
    $probe = Invoke-Ssh 'if getent passwd kb-mcp >/dev/null && ! getent passwd devpilot >/dev/null; then echo kb-mcp; else echo devpilot; fi'
    $serviceUser = $probe.out.Trim()
}
if ($serviceUser -notmatch '^(devpilot|kb-mcp)$') { throw '无法识别服务器知识服务账号' }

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
    & ssh -o BatchMode=yes $sshTarget "sudo -n install -d -m 750 -o agentops -g agentops '$remoteBase' '$remoteBase/inbox' '$remoteBase/runs' '$remoteBase/bin' '$remoteBase/details' '$remoteBase/details-inbox'"
    if ($LASTEXITCODE -ne 0) { throw '初始化失败：需要管理员创建受控目录，不回退到后台无法读取的用户目录' }
    & ssh -o BatchMode=yes $sshTarget "sudo -n setfacl -m u:${serviceUser}:rx -m d:u:${serviceUser}:rx '$remoteBase' '$remoteBase/inbox' '$remoteBase/runs' '$remoteBase/details' '$remoteBase/details-inbox'"
    if ($LASTEXITCODE -ne 0) { throw '后台读取权限配置失败' }
    & ssh -o BatchMode=yes $sshTarget "sudo -n find -P '$remoteBase' -type d -exec setfacl -m u:${serviceUser}:rx -m d:u:${serviceUser}:rx {} + && sudo -n find -P '$remoteBase' -type f -exec setfacl -m u:${serviceUser}:r {} +"
    if ($LASTEXITCODE -ne 0) { throw '历史归档读取权限配置失败' }
    & scp -o BatchMode=yes "$archiveScript" "${sshTarget}:$remoteBase/bin/eval_archive.py"
    if ($LASTEXITCODE -ne 0) { Write-Error '校验脚本上传失败'; exit 2 }
    & ssh -o BatchMode=yes $sshTarget "python3 '$remoteBase/bin/eval_archive.py' --help >/dev/null && echo ARCHIVE_READY"
    if ($LASTEXITCODE -ne 0) { Write-Error '远端 python3 或校验脚本不可用'; exit 2 }
    if ($conf.remote_base -ne $remoteBase) {
        $conf.remote_base = $remoteBase
        $conf | ConvertTo-Json | Set-Content -LiteralPath $confPath -Encoding UTF8
        Write-Host "已记录实际远端目录：$remoteBase"
    }
    $verify = @'
from pathlib import Path
root=Path('/var/lib/kb-eval/runs')
for manifest in root.glob('*/manifest.json'):
    manifest.read_bytes()
    for name in ('summary.md','cases.json'):
        path=manifest.parent/name
        if path.exists(): path.read_bytes()
    break
print('ARCHIVE_READ_OK')
'@
    $verify = $verify.Replace('/var/lib/kb-eval/runs', $remoteBase + '/runs')
    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($verify))
    & ssh -o BatchMode=yes $sshTarget "printf %s '$encoded' | base64 -d | sudo -n runuser -u $serviceUser -- python3 -"
    if ($LASTEXITCODE -ne 0) { throw '后台实际读取历史归档失败' }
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
    if ($id -notmatch '^[A-Za-z0-9_-]{6,64}$') { Write-Warning '拒绝非法运行目录名'; $exitAll = 1; continue }
    $outbox = Join-Path $env:TEMP "eval-outbox-$id"
    New-Item -ItemType Directory -Force -Path $outbox | Out-Null
    # 脱敏摘要集：远端文件名统一 ASCII，本地临时目录避免 sftp 批处理中文路径编码问题
    $pairs = [ordered]@{}
    if (Test-Path (Join-Path $dir '清单.json')) { $pairs['manifest.json'] = Join-Path $dir '清单.json' }
    if (Test-Path (Join-Path $dir '摘要.md')) { $pairs['summary.md'] = Join-Path $dir '摘要.md' }
    if (Test-Path (Join-Path $dir 'cases.json')) { $pairs['cases.json'] = Join-Path $dir 'cases.json' }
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
