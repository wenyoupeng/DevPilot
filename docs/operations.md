# 部署与运维

## 使用

进入管理台 → AI 问答与报告 → 新会话或选择历史会话 → 提问／追问。报告选择日期并输入真实工作记录；来源和证据等级在最终回答下方，执行详情可展开查看。停止按钮终止本任务；生成完成不会自动保存。

管理员在同页修改主备模型和重试次数，仅影响新任务。模型名必须是当前 CLI 支持的名称；设置不会改变登录账号或允许执行系统命令。

会话列表标题旁的垃圾桶用于删除，确认前可取消。生成中先点击停止再删除。删除后本人列表、任务结果与追问入口均不可访问，历史数据继续参与限额并按原30天规则清理；已保存文档保持不变。

## 现有服务器升级

1. 在工程根目录运行 `python scripts/build_release.py`。输出在被忽略的 `.release`，仅含显式源码白名单、兼容入口、服务模板和带 SHA256 的启动器。
2. 将 `.release` 内容传至 `agentops` 的 `/opt/agent-kb/workspace-release/`。
3. 从构建电脑读取 `.release/root-command.txt`，在可信的阿里云管理员 Workbench 执行整行命令。不要运行服务器上未经独立核对的命令文本。
4. 安装器停止两个服务，备份代码与 SQLite，更新包和 worker 的 Devin 最小必要挂载，迁移表，再验证服务和心跳；失败自动恢复备份。
5. 验证公网登录、原MCP工具、流式问答、Devin接管与知识库状态。

该升级入口针对已部署的托管服务器，要求 `/opt/kb-mcp/.kb-mcp-managed`；不把历史引导脚本当作新机器完整安装器。`ops/linux/legacy` 仅供追溯，不能直接运行于当前包布局。

服务器应用源码仓库位于 `/opt/agent-kb/wen-ai-workspace`，与知识库正文仓库独立。后续先确认工作区干净，再 `git pull --ff-only`、核对目标提交并构建发布；使用与本地已审查版本一致的启动器校验值运行安装器，不能只拉取源码而跳过服务发布。

现有证书、Caddy配置及其证书专用代理保持原样。无需变更防火墙、SSH、密码登录或 sudo 策略。

## 用户选用的完整管理员授权

2026-10-21，所有者明确选择让 `agentops` 获得完整服务器免密 sudo，替代最初禁止免密 sudo 的要求。

一次性入口是 `ops/linux/grant-agentops-sudo.sh`，必须先独立校验 SHA256 并复制到 root 私有临时目录，再由现有管理员执行。脚本仅创建受管理的 `/etc/sudoers.d/90-agentops-workspace-admin`，内容为 `agentops ALL=(ALL:ALL) NOPASSWD: ALL`，安装权限为 root:root、0440。已有非本项目管理的同名策略会拒绝覆盖；安装前后运行 visudo，失败时恢复原配置。

安装后由新的 SSH 会话执行 `sudo -n id -u` 验证，预期输出0。此后在用户授权的工作范围内，部署、安装和服务管理可直接完成，无需管理员重复粘贴命令。发布仍保留白名单、SHA256检查和回滚机制。

该授权等于授予整个账号管理员能力，SSH私钥持有者均可使用。撤销时由管理员删除上述单个策略文件并执行 `visudo -c`，不改动其他 sudoers 配置。

## 备份与回滚

版本备份位于 `/var/backups/wen-ai-workspace-时间/`，仅root可读。自动回滚通过 SQLite backup API 恢复数据库，保留固定文件所有者与 ACL；不能用普通复制随意替换共享数据库。生产升级前后记录版本与验证结果。

失败排查首先查看后台的脱敏错误与追踪编号。需要系统日志时，由管理员读取 `kb-ai`／`kb-mcp` 服务日志；不要分享登录文件、授权头或原始认证日志。

## 知识库同步

当前已安装的 Windows 计划任务、服务器03:00同步及每分钟镜像继续使用原路径，本次不重装或更改调度。工程维护的同步实现位于 Python 包中。

未来重新安装 Windows 同步任务前，先让配置的 Python 安装本工程，再给 `ops/windows/install-windows-task.ps1` 显式传入 `-VaultPath`。仓库路径不能从工程脚本所在目录推断。

## Gitee

工程远程：`https://gitee.com/wen155/wen-ai-workspace.git`；知识内容远程另行维护。推送前运行 `python scripts/check_repository.py`。使用本机凭据管理器或服务器已有 SSH 凭据，私钥不进入工程。

`scripts/provider_probe.py` 和 `scripts/smoke_takeover.py` 是显式触发的真实调用测试，会使用模型额度；普通测试不会调用外部模型。
