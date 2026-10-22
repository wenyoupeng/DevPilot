# 利用本机已有报告补充平台详情；不执行评测，不覆盖旧归档。
param([Parameter(Mandatory=$true)][string]$RunId)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONUTF8 = '1'
if ($RunId -notmatch '^[A-Za-z0-9_-]{6,64}$') { throw '运行编号无效' }
$root = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$conf = Get-Content -LiteralPath (Join-Path $root '同步配置.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$target = $conf.ssh_target
if ($target -notmatch '^[A-Za-z0-9][A-Za-z0-9@._-]*$') { throw 'SSH目标别名无效' }
$base = $conf.remote_base
if ($base -notmatch '^/[A-Za-z0-9_./-]+$' -or $base.Contains('..')) { throw '服务器归档目录无效' }
$run = Join-Path $root "报告/runs/$RunId"
if (-not (Test-Path -LiteralPath (Join-Path $run 'result.json'))) { throw '本机缺少此运行的原始 result.json，不能补充' }
$temp = Join-Path $env:TEMP ('wen-eval-details-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $temp | Out-Null
function Native-Ssh([string]$Command) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & ssh -o BatchMode=yes $target $Command
    $code = $LASTEXITCODE
    $ErrorActionPreference = $previous
    return $code
}
try {
    # 原清单仅用于哈希绑定，不采集当前版本，也不写回服务器。
    & scp -q -o BatchMode=yes "${target}:$base/runs/$RunId/manifest.json" "$temp/manifest.json"
    if ($LASTEXITCODE -ne 0) { throw '无法读取服务器原清单' }
    & python (Join-Path $root '脚本/lib/补充详情.py') --run-dir $run --out-dir "$temp/payload" --original-manifest "$temp/manifest.json"
    if ($LASTEXITCODE -ne 0) { throw '详情生成失败' }
    $remote = "$base/details-inbox/$RunId"
    $result = @(Native-Ssh "mkdir -p '$remote'")
    if ($result[-1] -ne 0) { throw '详情临时目录创建失败' }
    foreach ($name in @('cases.json','payload_sha256.json')) {
        & scp -q -o BatchMode=yes "$temp/payload/$name" "${target}:$remote/$name"
        if ($LASTEXITCODE -ne 0) { throw '详情上传失败，可用相同编号重试' }
    }
    $result = @(Native-Ssh "python3 '$base/bin/eval_archive.py' --base '$base' --run '$RunId' --details")
    if ($result[-1] -notin @(0,3)) { throw '详情校验归档失败，原始归档未修改' }
    Write-Host '详情已归档或已存在，刷新平台查看。原始归档保持不变。'
} finally {
    $resolved = [IO.Path]::GetFullPath($temp)
    $tempRoot = [IO.Path]::GetFullPath($env:TEMP).TrimEnd('\') + '\'
    if ($resolved.StartsWith($tempRoot, [StringComparison]::OrdinalIgnoreCase) -and (Split-Path -Leaf $resolved).StartsWith('wen-eval-details-')) {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
