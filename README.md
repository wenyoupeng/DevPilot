# Wen AI Workspace

私有知识库 MCP、账号管理、持续问答与日报周报工程。知识库正文独立保存在 `wen-knowledge-base` 仓库，本仓库只管理程序和运维工具。

## 入口

- 管理台：`https://39.105.127.172/admin/`
- MCP：`https://39.105.127.172/mcp`，通过 HTTPS 使用账号绑定的 Bearer Key；网页登录仍用账号密码。
- 服务器连接：`ssh aliyun`。
- [逐目录、逐文件说明](docs/directory-guide.md)
- [执行逻辑与接口](docs/architecture.md)
- [部署、回滚和日常使用](docs/operations.md)
- [安全边界](docs/security.md)
- [验证记录](docs/verification.md)
- [统一工作流与客户端接入](docs/unified-workflow.md)
- [工作台设计与交互](docs/frontend-design.md)
- [Skills、制作工厂与 Gitee 发布](docs/skills.md)
- [检索升级实施方案（生产级混合检索）](docs/retrieval-upgrade-plan.md)

## 目录

| 路径 | 用途 |
| --- | --- |
| `src/wen_ai_workspace/api` | MCP、后台 HTTP 和 SSE 接口 |
| `src/wen_ai_workspace/clients` | 接入说明、版本化规则和保留既有配置的安装器 |
| `src/wen_ai_workspace/auth` | SQLite 账号、密码和权限 |
| `src/wen_ai_workspace/knowledge` | 安全文档读写、收件箱导入和镜像 |
| `src/wen_ai_workspace/ai` | AI 执行、来源校验、重试与转交 |
| `src/wen_ai_workspace/sync` | 本地与服务器的 Git 协作同步 |
| `src/wen_ai_workspace/web` | 随 Python 包一起发布的页面与样式 |
| `ops` | Linux 服务模板和 Windows 工具；历史一次性安装脚本单独归档 |
| `scripts` | 打包、验证和客户端配置入口 |
| `tests` | 使用临时目录和虚构文档的自动化测试 |
| `config` | 无密码的配置示例 |
| `docs` | 架构、目录文件说明、运维和验证文档 |

## 开发

Python 3.12+；完整服务与安全文件操作测试在 Linux 执行。

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/python -m pytest -q
python3 scripts/build_release.py
```

默认推理引擎为同机部署的 magpie HTTP 网关（`http://127.0.0.1:3425`，仅回环地址，OpenAI 或 Anthropic 兼容接口），模型默认 `devin/swe-2`；平台管理员可在模型配置页面按公司配置引擎、地址、接口风格与加密 Key。临时网络错误有限重试，不做跨引擎自动接管。页面展示真实文本增量、来源、证据等级与执行记录。

会话仅本人可见，保留30天；模型回答不会自动写入知识库。公司账号可预览并明确确认提交，内容审核由本公司负责人处理。

平台管理员不绑定公司、不签发业务 Key；公司账号固定绑定一家公司，分为负责人和普通成员。权限、接口与离线迁移步骤见 [账号与公司权限](docs/accounts.md)。

首次整理前的原始文件和本机运行资料保存在仓库外的 `E:\DevPilot-backups\20261021-before-upgrade`，不会上传 Git。

开发协作入口：所有账号可使用 Prompt 广场，平台管理员可维护通用模板并记录私人待办，详见 [Prompt 广场与管理员待办](docs/prompt-square-and-todos.md)。
