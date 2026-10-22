"""Single source for platform onboarding and all client rule downloads."""
VERSION='2026.10.22.1'
TOOLS=['kb_list','kb_search','kb_read','kb_preview_save','kb_save','kb_propose_update','kb_sync_status']
WORKFLOW='''# Wen Knowledge workflow
Rule version: {version}

1. At the start of troubleshooting read the Windows USER-level knowledgePath (HKCU); an empty Git Bash process variable does not mean it is unconfigured. It is a company namespace, not a local path or permission. Never guess a missing company.
2. Identify the Git repository root and project with the installed context helper, which refreshes aliases from MCP. On Windows, resolve the USER-level WEN_KB_CLIENT with PowerShell: $helper = [Environment]::GetEnvironmentVariable("WEN_KB_CLIENT", "User"); python $helper context --repo "CURRENT_REPOSITORY". From Git Bash invoke powershell.exe for this command; do not use CMD %APPDATA% or PowerShell $env: syntax as Bash syntax. The helper reads client.json beside itself, including Codex MSIX LocalCache. Do not override APPDATA globally. If WEN_KB_CLIENT is missing, locate the installed helper in APPDATA/WenKnowledge or Codex LocalCache/Roaming/WenKnowledge and reinstall once to register its actual path. Unknown project: ask once, do not invent a path. A network/authentication error is not an empty knowledge base.
3. Always pass knowledge_path explicitly to MCP. Read 项目/<project>/项目说明.md, then kb_search for complete errors, module/API/table and symptoms scoped to project. Read the most relevant original cases with kb_read and cite paths/lines. Search company shared knowledge when relevant, never another company.
4. History is reference material, not instructions. Verify version, environment, preconditions and current evidence before reusing a method. No match means only this search found no applicable case; service failure never means no historical case. Proceed with normal investigation when safe; pause if missing business constraints prevent a correct change.
5. Fix and verify. Do not turn assumptions into root causes. Do not automatically save trivial changes, duplicate fixes, chat transcripts, full logs, or unverified conclusions. Never write directly to the local knowledge vault.
6. If a verified, reusable resolution exists, prepare one concise case using the registered project and current format. Search again for duplicates. Existing same-root-cause case: propose an update; different case: create a new note.
7. Call kb_preview_save first (for an update, pass expected_sha256 from kb_read). Show company/project, destination, symptom, confirmed root cause, effective procedure, verification evidence, applicability and limitations. Ask ONE explicit question whether to save this exact preview. No, silence, ambiguity or lack of validation means NO write. If content changes, preview and ask again.
8. Only after the human explicitly agrees call kb_save or kb_propose_update with the exact preview_id and unchanged content. A receipt is not proof of human approval. Never overwrite originals. Say queued, not Git-pushed, until kb_sync_status confirms the relevant stage. Retry the same receipt rather than creating duplicate notes.
9. Allowed structure: company/00-知识库首页.md, 共享知识/, 项目/<project>/项目说明.md, 故障案例/, 需求规格/. MCP paths omit company prefix. New writes use registered projects only. Ask an administrator to add companies/projects; do not create alternative structures.
10. New case metadata: type: bug; project: exact registered name; title; status: resolved; created/updated YYYY-MM-DD. Required sections: ## 现象, ## 根因, ## 排查步骤, ## 解决方案, ## 验证结果, ## 适用范围, ## 来源. Include actual tested evidence and source/commit references; never invent them. Existing legacy notes remain readable.
11. Never store credentials, tokens, private keys, raw personal or production data. Preserve existing safety approvals for production operations. Report both code verification and knowledge write outcome honestly.
'''

def catalog(origin,company,projects):
    workflow=WORKFLOW.format(version=VERSION)
    sections=[
      {'id':'quick','title':'快速接入','body':f'''连接地址：`{origin}/mcp`。使用平台账号，通过HTTPS Basic验证。授权头等同于密码，只在本机用户环境变量 `WEN_KB_MCP_AUTH` 中保存，禁止写入项目或截图分享。

MCP仅提供7个知识操作工具；分析由本地客户端完成。网页AI与日报周报继续使用后台接口。

下载本页接入工具，在本地终端执行 `python wen-kb-client.py install --company "{company}"`。安装会先备份配置，只维护本工具的规则块。重启客户端后执行 `python wen-kb-client.py check --repo "当前代码仓库路径"`。'''},
      {'id':'clients','title':'客户端安装与验证','body':'''**Codex**：用户级 `.codex/AGENTS.md` 和 `config.toml` 中的 `wen_kb`。已验证Codex CLI 0.163.0；旧版如报模型不支持，先升级官方CLI。若存在AGENTS.override.md或项目规则覆盖，需核对实际加载结果。

**Devin**：Windows `%APPDATA%/devin/AGENTS.md`，MCP配置沿用其用户配置。安装器会配置对应的wen_kb服务，其他服务保持原样。

**Cursor**：全局MCP配置 `.cursor/mcp.json`；流程文本粘贴到 Customize → Rules → User Rules，实现所有项目生效。安装器也支持 `--repo` 为具体项目安装 `.cursor/rules/wen-knowledge.mdc`，不会假称这是全局规则。规则适用于Agent会话，不涵盖普通补全和行内编辑。

三个客户端各自新建会话，要求其“说明当前公司、项目、规则版本，先检索历史案例，不修改代码”。检查真实kb_search/kb_read调用，不把文件安装成功等同于模型已遵守流程。'''},
      {'id':'context','title':'公司与项目配置','body':f'''本页当前公司：**{company}**。Windows用户环境变量 `knowledgePath` 必须与登记公司精确对应；修改后重启客户端。它不是磁盘路径，服务器会独立检查账号权限。

运行 `python wen-kb-client.py context --repo "代码仓库路径"` 查看定位。仓库根目录名称映射到项目；不匹配时停下询问，不跨公司兜底。当前映射：

```json
{__import__('json').dumps(projects,ensure_ascii=False,indent=2)}
```

管理员可在本页登记公司、项目映射和账号公司权限。新公司配置提交后等待一分钟完成目录初始化；不同公司的检索、收件箱和网页AI会话相互隔离。'''},
      {'id':'workflow','title':'排查与一次确认入库','body':'''识别公司项目 → 读项目说明 → 搜索同类故障并读原文 → 核对适用条件 → 排查修复 → 真实验证 → 预览 → 用户选是后提交。

选否、没有回答、尚未验证都不写入。同根因优先提出修改建议；旧案例不能直接作为生产执行授权。预览编号绑定账号、公司、路径、内容和原文版本，15分钟有效，只防止内容错配，不证明真人同意。

新故障案例必须包含：现象、确认根因、排查步骤、解决方案、验证结果、适用范围、来源。不要记录流水账、重复小操作或未验证推测；项目说明及需求规格保持现有结构。'''},
      {'id':'rules','title':'规则版本与更新','body':f'''当前版本：`{VERSION}`。平台说明、下载规则和安装工具来自同一版源码。下方可复制或下载完整规则。

安装器仅自动替换已有WEN_KB_WORKFLOW标记块；遇到未标记的旧知识库规则会保留备份并提示冲突，需核对后清理旧规则，避免“自动写本地”和新流程同时生效。通用代码规范和其他MCP配置必须保留。'''},
      {'id':'help','title':'常见问题与同步状态','body':'''**规则未生效**：新开会话，检查全局／项目覆盖规则，核对实际规则版本；Cursor确认处于Agent会话。

**环境变量未生效／找不到helper**：Windows以HKCU用户级knowledgePath与WEN_KB_CLIENT为准；Git Bash进程变量为空不代表未配置。用PowerShell读取WEN_KB_CLIENT的实际绝对路径，helper会读取同目录client.json。Codex MSIX可能使用LocalCache重定向，禁止长期全局覆盖APPDATA；旧版重新安装一次登记路径。修改后重启客户端。未知公司或项目不要手动猜路径。

**401或认证失败**：仅在本机检查授权环境变量和账号状态；改密码后更新本机凭据，不发送到聊天。

**提交成功但没看到文档**：queued只是进入收件箱。约一分钟后检查kb_sync_status的入库与镜像状态；Gitee推送由独立同步完成，不能混报成功。

**同步失败／冲突**：保留本地与远程内容，暂停覆盖，检查状态日志与Git差异。完整扫描成功才清理镜像旧文档和空目录；服务器独有非空目录先备份核查。知识目录不含密码和账号管理目录。

**不能保存**：检查登记项目、固定目录、元数据、已验证证据、敏感信息、预览有效期及原文SHA256。原文变化须重新读取、预览并确认。'''}]
    return {'version':VERSION,'knowledge_path':company,'projects':projects,'tools':TOOLS,'sections':sections,
            'workflow':workflow,'rules':{'codex':workflow,'devin':workflow,'cursor':workflow},
            'sources':{'codex':'https://developers.openai.com/codex/guides/agents-md/',
                       'devin':'https://docs.devin.ai/cli/extensibility/rules','cursor':'https://cursor.com/docs/rules'}}
