# 部署与运维

## 2026-11-05 Git 项目定位与排查记录确认

规则版本 2026.11.05.1。新增 `kb_resolve_project` 与 `kb_confirm_save`；公司 Key 是权限边界，Git 地址只用于定位，不访问远程仓库。公司负责人在账号与公司维护本公司的项目和 Git 地址数组，平台管理员保留全局管理及新增公司权限；普通成员不可配置。项目映射与地址配置同事务保存。未知地址询问一次，不以目录名掩盖未知 origin。

公司项目管理权限更新备份：`/var/backups/devpilot-20261105-162932`。26项权限、公司隔离及地址测试通过。personal的 DevPilot 已登记 origin；通过实际 MCP 验证 HTTPS 与 SSH 地址返回相同项目 ID 和 `项目/DevPilot` 目录。

更新接入工具后运行 install 可配置 Codex、Cursor、Claude Code、CodeBuddy Code 的用户 Hook，并保留已有配置和备份。Codex 需要首次审阅并信任；Devin 3000.11.92 未确认 Hook 接口，沿用规则。Hook 每会话最多追加一次阶段检查，重要后续阶段由规则继续处理。未实际安装的客户端在接入页面标注未实测。

当前 HTTP 服务无会话，`kb_confirm_save` 通常返回 confirmation_required，由 Agent 展示完整预览并取得聊天确认；不宣称所有客户端都有原生弹窗。明确拒绝、取消或无答复不提交。新建与更新仍需审核，queued 不等于发布。

发布备份：`/var/backups/devpilot-20261105-154400`。公网 TLS、未认证 401、九工具列表和知识读取已验证；Codex CLI 0.163.0 真实调用了项目解析（未知地址返回 unknown）、原文读取及检索。Linux 回归初跑 371 通过，补齐临时环境发布/Eval 资源后余下 4 项通过；审查修复后的相关测试 21 项通过。未将模拟确认测试表述为五款客户端原生弹窗实测。

## 使用

进入管理台 → AI 问答与报告 → 新会话或选择历史会话 → 提问／追问。报告选择日期并输入真实工作记录；来源和证据等级在最终回答下方，执行详情可展开查看。停止按钮终止本任务；生成完成不会自动保存。

管理员在同页修改引擎、模型和重试次数，仅影响新任务。模型名必须是所选引擎支持的名称；设置不会改变登录账号或允许执行系统命令。

会话列表标题旁的垃圾桶用于删除，确认前可取消。生成中先点击停止再删除。删除后本人列表、任务结果与追问入口均不可访问，历史数据继续参与限额并按原30天规则清理；已保存文档保持不变。

## 现有服务器升级

1. 在工程根目录运行 `python scripts/build_release.py`。输出在被忽略的 `.release`，仅含显式源码白名单、兼容入口、服务模板和带 SHA256 的启动器。
2. 将 `.release` 内容传至 `agentops` 的 `/opt/devpilot/workspace-release/`。
3. 从构建电脑读取 `.release/root-command.txt`，在可信的阿里云管理员 Workbench 执行整行命令。不要运行服务器上未经独立核对的命令文本。
4. 安装器停止两个服务，备份代码与 SQLite，更新包，迁移表，再验证服务和心跳；失败自动恢复备份。
5. 验证公网登录、原MCP工具、流式问答、magpie 网关连通性与知识库状态。

统一问答检索使用 `devpilot-ai.conf` 的 `RuntimeDirectory=devpilot-retrieval` 创建 `/run/devpilot-retrieval`；MCP 与 worker 的 `DEVPILOT_RETRIEVAL_SOCKET` 必须一致。MCP 在 ASGI 启动时创建 socket，并用已安装的 `/usr/bin/setfacl` 授予 agentops 访问权。通信层无需新增 Python 依赖或独立服务；Milvus 混合检索仍要求服务环境具备固定版本的 vectors 依赖和公司索引。启动失败时先核对运行目录所有者、socket ACL 和两个服务的环境变量；不要给 worker 开放 `/var/lib/devpilot` 或知识镜像。通信失败会明确报错，Milvus 或 embedding 不可用则由统一检索入口返回 `fallback_lexical`。

该升级入口针对已部署的托管服务器，要求 `/opt/devpilot/.kb-mcp-managed`；不把历史引导脚本当作新机器完整安装器。`ops/linux/legacy` 仅供追溯，不能直接运行于当前包布局。

服务器应用源码仓库位于 `/opt/devpilot/devpilot`，与知识库正文仓库独立。后续先确认工作区干净，再 `git pull --ff-only`、核对目标提交并构建发布；使用与本地已审查版本一致的启动器校验值运行安装器，不能只拉取源码而跳过服务发布。

现有证书、Caddy配置及其证书专用代理保持原样。无需变更防火墙、SSH、密码登录或 sudo 策略。

## 研发组 Worker（JobWorker）

`JobWorker/` 是研发组常驻 Worker 的部署资产，对应两个 systemd 服务：`devpilot-rd-worker`（以 devpilot 身份运行 `devpilot.rd.local_worker`，属 docker 组以访问 `/var/run/docker.sock`）和 `devpilot-rd-proxy`（socat 把 `192.0.2.1:17891` 转发到宿主机 Mihomo `127.0.0.1:17890`）。任务容器只进入 Docker internal 网络 `rd-egress`（subnet 192.0.2.0/24，网关 192.0.2.1），模型流量全部经该转发器出网，容器无法直连外网。

运行配置安装为 root:root 0644 的 `/var/lib/devpilot/rd-runtime/runtime-config.json`，镜像构建上下文在 `/var/lib/devpilot/rd-runtime/image-context`（属主 devpilot，目录 700、文件 600、可执行 700）；`cli-enrollment` 目录下的执行器凭据（`devin/.local/share/devin/credentials.toml`）不随安装脚本复制，由管理员手工放置为属主 devpilot 的 0600 文件。Worker 的 clone 源是 `/var/lib/devpilot/rd/origin`（首次安装时从 `/opt/devpilot/devpilot` 克隆），已存在后不自动更新，需要刷新时由管理员手动 `git -C /var/lib/devpilot/rd/origin fetch` 核对。

安装方法：发布包内含 `JobWorker/install-rd-worker.sh`，与其他安装脚本一样从 root 所有、SHA256 校验过的发布快照目录（`JobWorker/` 子目录）以 root 运行；脚本创建 rd-egress 网络（已存在则跳过）、安装配置与镜像上下文、复制 devin/busybox 静态二进制、克隆 origin、安装并启用两个服务。运行状态用 `journalctl -u devpilot-rd-worker`（及 `-u devpilot-rd-proxy`）查看。

### 三岗需求协同试点

在 Web 服务和研发 Worker 的环境中设置 `RD_REQUIREMENT_COMPANIES=personal`，重新加载服务后，研发工作台显示「需求」。产品分析和 QA 归因沿用公司的 AI 模型设置。私有业务文档可由管理员以 UTF-8 Markdown 放在研发数据目录的 `business-docs/<workspace_id>/`。

在 Worker 的 `runtime-config.json` 按已登记的 `project_id` 配置 `requirement_qa_profiles`。镜像应预装 `python3`、项目运行时及离线依赖，`image` 填部署机器上已核对的镜像 ID。安装、检查和冒烟入口由管理员维护。以下为 Python 项目的配置形态，入口需要匹配项目实际结构。

```json
{
  "requirement_qa_profiles": {
    "<project_id>": {
      "image": "sha256:<64 位十六进制镜像 ID>",
      "cli": ["python3", "-m", "app.cli"],
      "service": ["python3", "-m", "app.server"],
      "port": 8080,
      "bootstrap": {
        "install": ["python3", "-m", "pip", "install", "--user", "--no-index", "--find-links=/wheels", "."],
        "check": ["python3", "-m", "ruff", "check", "."],
        "smoke": ["python3", "-m", "app.cli", "--help"]
      }
    }
  }
}
```

按项目需要配置 CLI 或 HTTP 入口。空仓另外配置 `bootstrap` 三项。QA 命令应在无网络条件下可运行，HTTP 服务在所选端口监听容器内的 loopback 或所有地址。结构化断言支持 API 的状态码和完整 JSON 相等、CLI 的退出码和输出片段。仓库绑定或刷新会固定当前默认分支 SHA。默认分支首次写入需要登记仓库的推送权限和工作台中的用户确认。

备份研发 SQLite 时同时备份 `requirements/` 和 `requirement-bases/`。运行证据由宿主机持有。试点时在一个项目上先核对审批、`READY_FOR_MERGE`、退出后的验收容器清理和临时目录回收。关闭试点前先归档或取消未结束需求，以便释放仓库锁并回收现场。

## 用户选用的完整管理员授权

2026-10-21，所有者明确选择让 `agentops` 获得完整服务器免密 sudo，替代最初禁止免密 sudo 的要求。

一次性入口是 `ops/linux/grant-agentops-sudo.sh`，必须先独立校验 SHA256 并复制到 root 私有临时目录，再由现有管理员执行。脚本仅创建受管理的 `/etc/sudoers.d/90-agentops-workspace-admin`，内容为 `agentops ALL=(ALL:ALL) NOPASSWD: ALL`，安装权限为 root:root、0440。已有非本项目管理的同名策略会拒绝覆盖；安装前后运行 visudo，失败时恢复原配置。

安装后由新的 SSH 会话执行 `sudo -n id -u` 验证，预期输出0。此后在用户授权的工作范围内，部署、安装和服务管理可直接完成，无需管理员重复粘贴命令。发布仍保留白名单、SHA256检查和回滚机制。

该授权等于授予整个账号管理员能力，SSH私钥持有者均可使用。撤销时由管理员删除上述单个策略文件并执行 `visudo -c`，不改动其他 sudoers 配置。

## 备份与回滚

版本备份位于 `/var/backups/devpilot-时间/`，仅root可读。自动回滚通过 SQLite backup API 恢复数据库，保留固定文件所有者与 ACL；不能用普通复制随意替换共享数据库。生产升级前后记录版本与验证结果。

失败排查首先查看后台的脱敏错误与追踪编号。需要系统日志时，由管理员读取 `kb-ai`／`devpilot` 服务日志；不要分享登录文件、授权头或原始认证日志。

## 知识库同步

当前已安装的 Windows 计划任务、服务器03:00同步及每分钟镜像继续使用原路径，本次不重装或更改调度。工程维护的同步实现位于 Python 包中。

未来重新安装 Windows 同步任务前，先让配置的 Python 安装本工程，再给 `ops/windows/install-windows-task.ps1` 显式传入 `-VaultPath`。仓库路径不能从工程脚本所在目录推断。

## Gitee

工程远程：`https://example.com/acme/devpilot.git`；知识内容远程另行维护。推送前运行 `python scripts/check_repository.py`。使用本机凭据管理器或服务器已有 SSH 凭据，私钥不进入工程。

`scripts/provider_probe.py` 和 `scripts/smoke_ai.py` 是显式触发的真实调用测试，会使用模型额度；普通测试不会调用外部模型。

## Eval 可视化

管理员进入「评测结果」，查看当前公司的已归档运行；本机未同步的报告不展示。新部署自动安装归档入口，后台读取权限由受控目录 ACL 授予。代码、数据库、Eval 归档和 ACL 在升级前备份；安装失败恢复服务及旧归档入口。详情补充无需执行模型，操作及指标定义见 [Eval说明](../eval/README.md)。

历史补充使用 `eval/脚本/补充详情.ps1 -RunId <编号>`；新运行沿用 `测评.ps1 -AutoSync` 或 `同步.ps1 -RunId <编号>`。不要通过重复运行评测解决归档或页面读取故障。归档已存在时拒绝覆盖，缺少明确公司信息时不展示。

## 全局模型配置

管理员打开侧栏「模型配置」，选择 Magpie 网关、DeepSeek API、智谱 API（GLM）或自定义 API，选择/填写模型并保存。当前公司的新问答、日报周报、端到端问答评测及使用平台推理队列的数字员工统一使用这套配置；检索评测不调用模型。新选择严格使用所选引擎，不存在跨引擎自动接管。

Magpie 引擎分两层配置：网关地址（默认 `http://127.0.0.1:3425`，仅允许回环地址）、接口风格（OpenAI 或 Anthropic 兼容）和 Key 是所有公司共用的部署级配置；启用模型白名单和默认模型按当前公司保存。管理员点击「刷新模型列表」经 `GET {base}/v1/models` 读取网关目录，勾选本公司要启用的模型（1–50 个，标识限字母数字与 `. _ : / -`），并把其中一个标记为默认模型；已启用但不在最近目录中的模型标记为「已失联」，保存时仍保留在白名单里。公司成员在知识问答页的发送按钮左侧只能从这些启用模型中选择，缺省使用默认模型；服务端对每次提交的 `model` 字段逐字校验白名单，页面记忆按「账号+公司」保存在浏览器。管理员可在高级设置开启「所选模型不存在时自动回退到默认模型」，仅对明确的模型缺失错误生效。

模型目录由空闲 worker 只读获取，点击「读取模型」不产生模型问答。Magpie 与自定义引擎通过 `GET {base}/v1/models`；DeepSeek 通过官方 `/models`。智谱提供从官方文档整理的文本模型候选，并标注来源，不冒充账号授权目录；默认 `glm-4.7-flash`，支持手工填写其他 GLM 模型标识。是否可用以运行结果为准。

Magpie 网关 Key 是所有公司共用的全局凭据（网关默认 Key 为 `magpie`，允许 1 位以上）；DeepSeek、智谱和自定义 API 的 Key 按公司和引擎分别保存（最少 8 位）。后端使用 Fernet 加密后写入共享 SQLite；主密钥位于 root 管理的 `/var/lib/kb-ai-secrets/master.key`，仅两个服务所需身份可读取。不要覆盖、重建或丢失主密钥；升级备份会同时保存已存在的主密钥与数据库。配置接口只返回是否已配置，任务快照不包含明文。Key 更换或清除后对应旧凭据版本失效，尚未执行的旧 API 任务会明确失败，需要重新提交；不会把另一家公司的 Key 作为备用。

智谱使用标准接口 `https://open.bigmodel.cn/api/paas/v4/chat/completions`，采用 Bearer 认证、SSE 流式 JSON 输出，并在本地校验结果结构。使用「模型标准 API」Key；GLM Coding Plan 套餐有独立用途，不能作为本平台普通问答 API 的替代。不会自动切换到 Coding Plan 地址。认证、余额不足、模型权限和临时限流会分别显示，不把所有 HTTP 429 都当作可重试限流。显式连接测试：`python scripts/provider_probe.py zhipu --model glm-4.7-flash`，Key 通过隐藏输入读取。

配置修改有版本校验，已有任务不随修改改变。新版评测 Provider 在一次运行开始时固定配置版本；评测中途配置变化时后续题目拒绝提交，避免混用模型，应重新启动整次评测。使用新功能前更新本机 Provider。API Key 未提供时只验证模拟传输，不宣称 DeepSeek 真实账号验证成功。

官方接口参考：[DeepSeek Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/)、[JSON Output](https://api-docs.deepseek.com/guides/json_mode/)、[智谱 OpenAI 兼容接口](https://docs.bigmodel.cn/cn/guide/develop/openai/introduction)、[智谱结构化输出](https://docs.bigmodel.cn/cn/guide/capabilities/struct-output)、[智谱错误码](https://docs.bigmodel.cn/cn/api/api-code)。Magpie 网关为 OpenAI 兼容（`/v1/chat/completions`、`/v1/models`）与 Anthropic 兼容（`/v1/messages`）接口。

## MCP Key 接入与公司访问（2026-10-23）

1. 在账号与公司创建账号，点击“分配公司”选择可访问的公司。加入公司后可访问该公司的全部项目和共享知识，并可向已登记项目提交知识。
2. 点击该账号的“MCP Key”，填写用途并生成当前公司的 Key。Key 不再区分项目或读写权限。明文只显示一次，复制后妥善保管；遗失或泄漏时撤销重建。普通用户也可在账号设置管理自己的 Key。
3. 在客户端接入页下载 devpilot-client.py，Windows 终端执行 `python devpilot-client.py install --company "acme-travel"`。本地隐藏输入 Key，安装器验证授权后将 Bearer 头保存到 HKCU 的 DEVPILOT_MCP_AUTH；不再把网页登录密码交给客户端。重启客户端后验证。
4. 只更新 Key 时执行 `python devpilot-client.py credential --company "acme-travel"`。请勿把 Key 作为命令参数或发到聊天中。账户密码变化影响网页会话；MCP Key 需单独撤销。停用账号会同时阻断所有 Key。
5. 接入规则版本为 2026.10.22.3，复制、下载和安装内容均为中文。个人规则放在 DEVPILOT_WORKFLOW 管理块以外；升级保留这些规则。
6. 升级前备份认证库与 AI 队列。旧项目授权记录保留供回滚，但升级后不再限制公司成员；旧只读 Key 也获得公司级提交能力。旧 Basic MCP 连接将在发布后返回 401，必须重新安装 Key 接入。应用代码与数据库可按发布备份同时回滚。


## 从旧命名迁移

开源命名以 `devpilot` 为默认；旧安装升级时保留原数据路径与已登记身份，只在新安装中使用新路径。升级脚本会安装新 unit，再停用并删除旧 unit。

| 旧名称 | 新名称 | 兼容策略 |
| --- | --- | --- |
| `wen-proxy-control.service/.socket` | `devpilot-proxy-control.service/.socket` | 网页优先连接 `/run/devpilot-proxy-control/control.sock`，不存在时回退旧 socket；安装后删除旧 unit。 |
| `.wen-update-pending`、`.wen-rollback-*` | `.devpilot-update-pending`、`.devpilot-rollback-*` | 恢复例程先处理新标记；只有新标记不存在时才按整套旧标记恢复，绝不混用。 |
| mihomo `WEN-SELECT`、`wen-extra` | `DEVPILOT-SELECT`、`devpilot-extra` | 订阅安装接受旧规则/组/provider，重写为新名称并移除旧条目；旧订阅文件只作为读取来源。 |
| `WEN_KB_*` 客户端环境变量 | `DEVPILOT_*`（如 `DEVPILOT_MCP_AUTH`、`DEVPILOT_KB_PATH`） | 读取先新后旧；重新安装先写新值，再删除安装器拥有的旧值。 |
| `WEN_KB_WORKFLOW_BEGIN/END`、`WEN_KB_NAV_BEGIN/END` | `DEVPILOT_WORKFLOW_BEGIN/END`、`DEVPILOT_NAV_BEGIN/END` | 更新文件时旧管理块原位替换为新块，不产生重复块。 |
| MCP 客户端条目 `wen_kb`、目录 `WenKnowledge`、Cursor `wen-knowledge.mdc` | `devpilot_kb`、`DevPilot`、`devpilot-knowledge.mdc` | 仅迁移/删除可识别为由安装器管理的旧条目或文件。 |
| 浏览器 localStorage `wen-*` | `devpilot-*` | 读取时从新键回退旧键；写入新键后删除旧键。 |
| 服务用户/组 `kb-mcp` | `devpilot` | 新安装默认 `devpilot`；升级脚本检测已存在 `kb-mcp` 且没有 `devpilot` 时继续使用原用户，并写入相应 unit/drop-in。 |
| `kb-mcp.service`、`kb-ai.service`、`kb-employee.service`、`kb-skills-sync.service`、`kb-rd-*` | `devpilot.service`、`devpilot-ai.service`、`devpilot-employee.service`、`devpilot-skills-sync.service`、`devpilot-rd-*` | 安装新 unit 后停用并删除 `kb-mcp.service`、`kb-ai.service`、`kb-employee.service`、`kb-skills-sync.service`、`kb-rd-*`。 |
| `/var/lib/kb-ai-queue`、`/var/lib/kb-ai-secrets`、`/var/lib/kb-inference`、`/var/lib/kb-employees`、`/var/lib/kb-eval`、`/var/lib/kb-skills-sync`、`/var/lib/kb-rd` | `/var/lib/devpilot/ai-queue`、`ai-secrets`、`inference`、`employees`、`eval`、`skills-sync`、`rd-runtime` | 新安装使用新路径；升级检测到旧路径且新路径不存在时继续显式使用旧路径，绝不改变既有部署的数据位置。 |

服务端 `KB_*` 环境变量仍作为配置别名读取，`DEVPILOT_*` 优先；这不是客户端凭据协议。知识文档正文中的 `WEN_KB_SUBMISSION`、`WEN_KB_REVIEW`、`WEN_KB_CREATE` 是存量审核/投递封包标记，继续按兼容协议解析，避免重写历史知识库内容。`/opt/devpilot/.kb-mcp-managed` 也继续作为旧托管安装标记识别。

## 独立公司空间（2026-10-22）

personal仅默认授权 demo_admin，初始无登记项目。数字员工菜单为实验占位，没有员工实例或执行工具。各公司使用 `/mcp/{company_id}` 与公司绑定 Key；通用 `/mcp` 也按 Key 绑定的公司定位，旧兼容 Key 仅属于acme-travel。knowledge_path 或专属地址与 Key 的公司不一致会拒绝。

模型配置、DeepSeek 密钥、目录缓存按公司保存；Magpie 网关连接、Key 与模型目录为全局共用，各公司的启用白名单仍按公司隔离。原配置只迁移给acme-travel。个人空间须先保存模型配置。CLI 登录与队列仍共用，不增加并发。

个人知识源位于独立 personal-knowledge-base 私有 Git 仓库的“personal”目录；根管理存储注册表 `/etc/devpilot-storage.json` 决定导入/镜像来源，不能由网页指定任意路径。个人同步每日03:10，持有同一导入锁，原公司03:00计划不变。同步校验个人公司命名空间与固定远端，失败保留文件和冲突。

客户端规则2026.10.26.1：直接 MCP 接入可使用通用 `/mcp` 地址和 Bearer Key，由服务端返回 Key 所属公司及项目映射。安装全局规则时运行 `install` 即可，安装器从 Key 验证结果识别公司；--company 可选，用于显式校验。凭据仍保存在公司专用用户环境变量，profiles 只存元数据和变量名；更新保留个人规则。

知识候选审核：公司负责人登录后打开 `/admin/reviews`，选择公司并查看新建或修改建议，点击“通过并发布到知识库”或“退回建议”。通过后约一分钟导入与镜像；目标变化时拒绝覆盖。原文备份与审核记录位于同公司源库 `MCP收件箱/原文备份/`、`MCP收件箱/审核记录/`，普通知识检索不暴露这些目录。此步骤不代表已经推送 Git。

审核决定先持久化到数据库 outbox，再以固定编号发布到收件箱；重启恢复只会发布同一个决定。导入校验失败会产生“审核校验失败，未发布”的终态，不能把 queued 当成成功。所有程序管理的源库写入与 Git 同步共用仓库锁；手工编辑源库也必须持有该锁（必要时暂停定时同步）。未持锁的外部编辑器不在并发版本保护的保证范围内。

## 代理线路管理

平台管理员可在「代理线路」查看服务器现有订阅和附加订阅，按需检测节点到固定检测地址的延迟、手动选择线路或恢复原自动策略。切换影响使用服务器共享代理的服务；延迟来自最近一次检测，失败或未测的节点不显示数值。

网页通过本地 Unix socket 访问独立的 `devpilot-proxy-control` 服务。该服务以 agentops 身份持有 Mihomo 配置和附加订阅，网页只接收节点名、来源和延迟；订阅地址和节点凭据不回显。附加订阅更新前在临时文件执行 Mihomo 配置校验，应用失败恢复原配置。使用源码白名单发布包中的 `install-proxy-control.sh`、`devpilot-proxy-control.service` 和 `devpilot-proxy-control.socket`，从 root 私有、SHA256 校验过的发布快照执行安装脚本。订阅地址仅保存在服务器私有配置目录，不写入仓库或日志。


## 人物资产模块下线（2026-11-02）

按用户要求移除 AIGC 人物资产后台导航、编辑页面、上传、参考图路径登记和 Bot 只读接口。线上旧页面、接口及分享链接均返回 404，原后台与健康检查正常。相关模块源码、前端资源、专属测试和 Pillow 声明依赖已移除，部署仅修改模块接入文件与 Caddy 路由，保留其他后台功能。

原数据库、参考图文件及版本资料已停止提供服务，并归档到 root 私有备份 `/var/backups/wen-persona-retired-20261102-170737/data`；代码和代理配置也保存在同一备份中。没有删除 Bot 共享磁盘上的文件。

验证：本地相关 Python 回归 21 项通过、Node 回归 3 项通过；服务器下线专项验证通过，其他相关回归 31 项通过；公网模块入口/API/脚本 404，后台和健康检查 200。发布中曾因配置文件组权限未保留导致 HTTPS 短暂不可用，已恢复为 root:kb-https 0640，并验证三个服务 active；后续替换配置必须同时保留 uid/gid、mode 和 ACL。

## 索引任务队列（2026-12 设计，只写不执行）

向量索引改为「SQLite 任务队列 + devpilot 进程内常驻消费者」。Milvus Lite 同库只允许一个进程打开，因此不建独立 worker 服务；消费者是 `knowledge/index_worker.py` 在 ASGI lifespan 里启动的线程，与检索请求路径无关。export（agentops）把可见清单的期望状态写入 `expected_state` 并按 revision 生成任务；消费者领取、校验、发布，过期任务记 superseded。以下命令均为部署手册，本仓库内不执行。

### 目录与权限

```bash
install -d -m 2770 -o agentops -g devpilot /var/lib/devpilot-status/indexing
setfacl -m u:agentops:rwX,u:devpilot:rwX -m d:u:agentops:rwX -m d:u:devpilot:rwX /var/lib/devpilot-status/indexing
```

agentops 的 UMask=0027、devpilot 的 UMask=0077，必须默认 ACL 兜底，否则一方创建的 `-wal`/`-shm` 另一方写不动。任务库路径由 `DEVPILOT_INDEX_TASK_DB` 配置，双端必须一致（默认 `/var/lib/devpilot-status/indexing/index-tasks.sqlite3`）。

### 配置面

- devpilot：安装 `/etc/systemd/system/devpilot.service.d/60-indexing.conf`（发布包 `devpilot-indexing.conf`），含 `DEVPILOT_INDEX_TASK_DB`、`DEVPILOT_INDEX_POLL_S=10`、`DEVPILOT_INDEX_LEASE_S=600`、`DEVPILOT_INDEX_CONSUMER=0`、`ReadWritePaths=/var/lib/devpilot-status/indexing`。出厂 `CONSUMER=0` 是刻意设计：seed/入队完成前不消费。
- agentops 用户 unit `kb-status-snapshot.service`：追加 `Environment=DEVPILOT_INDEX_TASK_DB=/var/lib/devpilot-status/indexing/index-tasks.sqlite3`（`systemctl --user edit kb-status-snapshot.service` 写 drop-in）。export 端不配置则每次导出失败（入队失败显式非 0）。
- uvicorn 必须单 worker、不 reload：多进程会违反 Milvus 单写者约束。

### 上线顺序

1. `runuser -u agentops -- systemctl --user stop kb-status-snapshot.timer`：停导出节拍。
2. `systemctl stop devpilot.service`：释放 Milvus 数据目录。**账本惰性迁移在新代码首次启动后才发生，备份必须先做。**
3. 同一停写窗口成套备份：`vectors-meta.sqlite3` 用 SQLite backup API、任务库（若已存在）、`tar -C /var/lib/devpilot -czf backup/vectors.tar.gz vectors/`。索引侧三件套必须成组备份、成组恢复，严禁只还账本留下已清理过的向量库。
4. 升级代码与 systemd：发布包装 `60-indexing.conf`（`CONSUMER=0`），agentops unit 加上述 Environment，`systemctl --user daemon-reload`。
5. `systemctl start devpilot.service`：新代码启动，账本 `user_version` 加法迁移（chunks 复合主键 + skipped_sha 副表，BEGIN IMMEDIATE 事务内）。
6. 初始化与核对（root 或 agentops 执行，`init` 一律用 `runuser -u agentops`，保证 db/-wal/-shm 属主正确）：
   - `runuser -u agentops -- env DEVPILOT_INDEX_TASK_DB=... python3 /opt/devpilot/index_tasks.py init`
   - `python3 /opt/devpilot/index_tasks.py seed-expected --company acme-travel`（root 只读打开账本）
   - `python3 /opt/devpilot/index_tasks.py enqueue-missing --company acme-travel`（dry-run；首次上线应正好列出 `Net8接口登录鉴权补齐-20261111`、`orderapi-net8-迁移prod行为差分修复`、`INV-20261124-Net8-WebApi全量功能一致性差分` 三篇）
   - 核对后 `enqueue-missing --company acme-travel --apply`，再 `index_tasks.py status` 确认 pending 计数。
7. `systemctl edit devpilot.service` 把 `DEVPILOT_INDEX_CONSUMER` 改为 `1`，`systemctl restart devpilot.service`。
8. `index_tasks.py status` 观察收敛（pending 归零、无 dead），对三篇文档抽检索验证命中。
9. `runuser -u agentops -- systemctl --user start kb-status-snapshot.timer` 恢复节拍。

### 属主与 ACL 验证清单（init/seed 后必做）

- `ls -l`/`getfacl` 核对 `index-tasks.sqlite3`、`-wal`、`-shm` 属主与默认 ACL。
- `runuser -u agentops -- python3 -c "import sqlite3;sqlite3.connect('...').execute('PRAGMA wal_checkpoint')"` 与 `runuser -u devpilot --` 各做一次「打开+写入+关闭+重开」探针，覆盖 WAL 双方轮流创建的情形；探针失败即阻断上线。
- 清理旧机制残留：`rm -f /var/lib/devpilot/vectors/dirty-*`（root）。

### 观测与处置

- `index_tasks.py status`：按公司分状态计数、最老 pending/已到期等待时长、running 的 worker 与租约/心跳年龄、最近失败原因、消费者 last_poll/last_ok。pending 长期不动查 `DEVPILOT_INDEX_CONSUMER` 与服务日志；dead 排查后 `index_tasks.py retry-dead --company X` 或 `--id N` 复活。
- `index_tasks.py reconcile --company X`：只读三方对账（镜像可见清单 vs expected_state vs 向量账本），不改数据、不打开 Milvus。
- 环境变量面：`DEVPILOT_INDEX_TASK_DB`、`DEVPILOT_INDEX_POLL_S`（默认 10s）、`DEVPILOT_INDEX_LEASE_S`（默认 600s，按 heartbeat_at 回收）、`DEVPILOT_INDEX_CONSUMER`（默认 1，置 0 停消费）。

### 回滚

- 停消费：`DEVPILOT_INDEX_CONSUMER=0` + restart。队列与 expected_state 保留，索引停更但不丢数据；旧代码不认识队列，脏标记机制已删除，此状态下旧版索引不再自动更新。
- 完整回滚：回退代码后，若索引侧已有任何数据变化，必须成组恢复 `vectors-meta.sqlite3` 与 `vectors/` 目录（或两者都不动）。账本迁移是加法式（同列序、旧 positional INSERT 仍合法，有测试钉死），但回滚仍以备份为准而非依赖兼容。
