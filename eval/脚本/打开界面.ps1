# 打开 Promptfoo 可视化界面（本项目独立数据目录 eval/.promptfoo）
# 用法：powershell -File 脚本/打开界面.ps1 [-Port 15500]
# 界面为 Promptfoo 官方英文 UI；中文信息在各测试的 description 与本目录 报告/ 摘要中查看。
param([int]$Port = 15500)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$evalRoot = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
Set-Location $evalRoot
$env:PROMPTFOO_CONFIG_DIR = Join-Path $evalRoot '.promptfoo'
$env:PROMPTFOO_CACHE_PATH = Join-Path $evalRoot '.promptfoo/cache'
$env:PROMPTFOO_DISABLE_TELEMETRY = '1'

if (-not (Test-Path (Join-Path $evalRoot 'node_modules/promptfoo'))) {
    Write-Host '首次运行：安装固定版本 promptfoo（npm ci）…'
    & npm ci --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { Write-Error 'npm ci 失败'; exit 1 }
}
if (-not (Test-Path $env:PROMPTFOO_CONFIG_DIR)) { Write-Error '尚无评测历史：请先运行 脚本/测评.ps1'; exit 1 }
Write-Host "启动可视化界面：http://localhost:$Port （Ctrl+C 结束）"
& npx promptfoo view "$env:PROMPTFOO_CONFIG_DIR" -y -p $Port
