# 一键评测：环境检查 → promptfoo eval（默认 --no-cache 真实调用）→ 中文摘要+清单 → 可选自动同步
# 用法：
#   powershell -File 脚本/测评.ps1                  # A类检索评测（基准集.yaml）
#   powershell -File 脚本/测评.ps1 -Agent           # B类端到端问答（真实 ai/jobs 接口，评测账号已豁免配额）
#   powershell -File 脚本/测评.ps1 -Smoke           # 3题连通性冒烟
#   powershell -File 脚本/测评.ps1 -AutoSync        # 评测完成后自动同步脱敏摘要
#   powershell -File 脚本/测评.ps1 -UseCache        # 允许 promptfoo 缓存（默认关闭保证真实调用）
# 退出码：0=全部通过；100=存在断言失败（报告正常生成）；1/2=环境或引擎错误
param(
    [switch]$Agent,
    [switch]$Smoke,
    [switch]$UseCache,
    [switch]$AutoSync,
    [switch]$NoRemote,
    [string]$Config = '',
    [string]$TestSet = '',
    [string]$SuiteName = ''
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONUTF8 = '1'

$scriptDir = Split-Path -Parent $PSCommandPath
$evalRoot = Split-Path -Parent $scriptDir
Set-Location $evalRoot

# 1) 环境与凭据：只从 Windows 用户级环境变量注入，不落盘
$kbPath = [Environment]::GetEnvironmentVariable('knowledgePath', 'User')
$companyHasher = [Security.Cryptography.SHA256]::Create()
$companyId = ([BitConverter]::ToString($companyHasher.ComputeHash([Text.Encoding]::UTF8.GetBytes([string]$kbPath)))).Replace('-', '').ToLowerInvariant().Substring(0,16)
$companyHasher.Dispose()
$credentialName = if ($kbPath -eq 'acme-travel') { 'DEVPILOT_MCP_AUTH' } else { 'DEVPILOT_MCP_AUTH_' + $companyId.ToUpperInvariant() }
$legacyCredentialName = if ($kbPath -eq 'acme-travel') { 'WEN_KB_MCP_AUTH' } else { 'WEN_KB_MCP_AUTH_' + $companyId.ToUpperInvariant() }
$auth = [Environment]::GetEnvironmentVariable($credentialName, 'User')
if (-not $auth) { $auth = [Environment]::GetEnvironmentVariable($legacyCredentialName, 'User') }
$env:MCP_URL = 'https://demo.example.com/mcp/' + $companyId
if (-not $auth -or $auth -cnotmatch '^Bearer kbm_[A-Za-z0-9_-]{43}$') { Write-Error '缺少有效的用户环境变量 DEVPILOT_MCP_AUTH（账号绑定的 Bearer Key）。请先在平台接入页重新安装 Key 客户端。'; exit 1 }
if (-not $kbPath) { Write-Error '缺少用户环境变量 knowledgePath（公司命名空间）。'; exit 1 }
$env:DEVPILOT_MCP_AUTH = $auth
$env:DEVPILOT_KB_PATH = $kbPath
$env:PROMPTFOO_CONFIG_DIR = Join-Path $evalRoot '.promptfoo'
$env:PROMPTFOO_CACHE_PATH = Join-Path $evalRoot '.promptfoo/cache'
$env:PROMPTFOO_DISABLE_TELEMETRY = '1'

# 2) 依赖检查
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { Write-Error '未找到 node，请先安装 Node.js。'; exit 1 }
if (-not (Test-Path (Join-Path $evalRoot 'node_modules/promptfoo'))) {
    Write-Host '首次运行：安装固定版本 promptfoo（npm ci）…'
    & npm ci --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { Write-Error 'npm ci 失败'; exit 1 }
}

# 3) 选择配置与测试集（局部变量必须避开参数同名：PowerShell 变量不区分大小写，
#    $config 与参数 $Config 是同一变量，默认赋值会覆盖调用方传入值）
if ($Smoke) { $cfgFile = 'promptfooconfig.smoke.yaml'; $suite = '冒烟'; $testSetFile = '测试集/冒烟.yaml' }
elseif ($Agent) { $cfgFile = 'promptfooconfig.agent.yaml'; $suite = '端到端'; $testSetFile = '测试集/基准集-问答.yaml' }
else { $cfgFile = 'promptfooconfig.yaml'; $suite = '检索'; $testSetFile = '测试集/基准集.yaml' }
if ($Config) {
    $cfgFile = $Config
    $suite = if ($SuiteName) { $SuiteName } else { $cfgFile -replace '\.yaml$' -replace '^promptfooconfig\.?' }
    if ($TestSet) { $testSetFile = $TestSet }
    elseif ($cfgFile -match 'retrieval-v3') { $testSetFile = '测试集/基准集-v3-dev.yaml' }
}
if (-not (Test-Path (Join-Path $evalRoot $cfgFile))) { Write-Error "缺少配置 $cfgFile"; exit 1 }
if (-not (Test-Path (Join-Path $evalRoot $testSetFile))) { Write-Error "缺少测试集 $testSetFile"; exit 1 }

# 4) runId 与输出目录
$runId = '{0}-{1}' -f (Get-Date -Format 'yyyyMMdd-HHmmss'), ([guid]::NewGuid().ToString('N').Substring(0, 6))
$runDir = Join-Path $evalRoot "报告/runs/$runId"
New-Item -ItemType Directory -Force -Path $runDir | Out-Null
Write-Host "运行编号 runId=$runId 套件=$suite"

# 5) 执行 promptfoo eval（退出码 100 = 存在断言失败，仍属正常完成）
$evalArgs = @('promptfoo', 'eval', '-c', $cfgFile, '-o', "$runDir/result.json", '-o', "$runDir/report.html")
if (-not $UseCache) { $evalArgs += '--no-cache' }
& npx @evalArgs
$evalExit = $LASTEXITCODE
if ($evalExit -ne 0 -and $evalExit -ne 100) { Write-Error "promptfoo 引擎执行失败（退出码 $evalExit），请查看上方错误输出。"; exit $evalExit }

# 6) 生成清单与中文摘要（记录版本信息与指标；远程信息采集失败不阻塞）
$manifestArgs = @((Join-Path $scriptDir 'lib/运行清单.py'), '--run-dir', $runDir, '--result', "$runDir/result.json", '--suite', $suite, '--test-set', $testSetFile)
if (-not $NoRemote) { $manifestArgs += '--collect-remote' }
& python @manifestArgs
if ($LASTEXITCODE -ne 0) { Write-Warning '清单/摘要生成失败，评测原始结果仍在 result.json' }

# 7) 初始同步状态
$syncState = [ordered]@{ run_id = $runId; status = 'pending'; updated = (Get-Date).ToString('o'); remote = ''; error = '' }
$syncState | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir '同步状态.json') -Encoding UTF8

if ($AutoSync -and -not $Smoke) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $scriptDir '同步.ps1') -RunId $runId
    if ($LASTEXITCODE -ne 0) { Write-Warning '自动同步失败；本地结果不受影响，可稍后执行 同步.ps1 -Retry' }
}

Write-Host "完成：报告目录 $runDir（result.json / report.html / 摘要.md / 清单.json）"
exit $(if ($evalExit -eq 100) { 100 } else { 0 })
