# 生成/审核测试题：扫描本地知识库 Markdown → 候选集.jsonl（待审核）→ -Merge 合并 approved 入基准集
# 用法：
#   powershell -File 脚本/生成测试题.ps1                  # 全量生成候选题
#   powershell -File 脚本/生成测试题.ps1 -Incremental    # 仅处理新增/修改的 Markdown
#   powershell -File 脚本/生成测试题.ps1 -Merge          # 把 status=approved 的候选合并入基准集.yaml
#   powershell -File 脚本/生成测试题.ps1 -VaultPath "D:\Work\obsidianPath\示例组织知识库"
param(
    [string]$VaultPath = '',
    [switch]$Incremental,
    [switch]$Merge
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONUTF8 = '1'
$evalRoot = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$script = Join-Path $evalRoot '脚本/lib/生成候选题.py'

$argv = @()
if ($Merge) { $argv += 'merge' } else { $argv += 'generate' }
if ($Incremental) { $argv += '--incremental' }
if ($VaultPath) { $argv += @('--vault', $VaultPath) }

& python $script @argv
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
