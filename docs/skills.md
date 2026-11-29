# Skills 与 Skill Factory

平台管理标准 Agent Skills 技能包及 `WORKFLOW.md` 流程文档。Factory 根据当前公司的模型配置生成待审阅的文本文件变更，不运行脚本。技能文件与知识库正文独立存储，不增加七个知识 MCP 工具。

## 制作与发布

在「Skills → 我的草稿」创建或导入。Factory 左侧说明需求，右侧编辑、预览文件及声明依赖；AI 变更点击应用后才修改草稿。保存或应用检查修订号，冲突保留当前草稿。个人草稿和工厂对话仅本人可见，管理员只读取明确提交的审核快照。

静态校验检查标准 frontmatter、入口、包内引用与疑似凭据；不代表脚本已经运行。流程文档需说明输入、步骤、输出和验收。ZIP 导入限制为压缩后10 MiB、解压后30 MiB、300文件；拒绝链接、特殊文件、不安全路径和重复文件。资源采用按文件读取，页面仅加载有界预览。

管理员在「待我审核」核对内容和差异，通过后冻结版本并进入独立同步队列。状态区分待同步、同步中、同步失败和已发布；仅远端确认提交后发布，新版本失败时原发布版本继续可用。

## Gitee

用部署环境中的 KB_SKILLS_GIT_REMOTE 指定已批准的发布远端。

全部公司统一使用私有 `https://gitee.com/example/wen-skills.git`，默认 `main` 分支。目录为 `companies/<稳定公司ID>/skills/<slug>/` 或 `workflows/<slug>/`；各公司维护自己的 `catalog.json`，每次发布另有不可变 `releases/<发布编号>.json`，用于推送回执丢失后的幂等恢复。

同步服务使用独立裸仓库和 Git 对象/index 操作，不签出内容，不执行 hooks 或技能脚本。Git 提交使用中文；只做 fast-forward 推送，远端目标内容变化时停止并保留双方数据。直接在 Gitee 改文件不会自动成为平台新版本。

普通成员和本地 AI 仅获得公司平台 Key。仓库写入凭据只由专用 OS 账号读取；有仓库读取权限的管理员可以读取全部公司目录。撤销平台授权不能收回已经下载或克隆的内容。

## 安装与凭据

构建 `python scripts/build_release.py --skills`。按现有发布流程上传 `.release` 的受校验源码；首次接入先执行生成的 `prepare-skills-command.txt`，完成独立账号、固定 SQLite 队列及 PyYAML 依赖准备。

随后在 Windows 执行 `python ops/windows/configure-skills-gitee.py`，通过本机 Git 凭据管理器获取现有目标仓库凭据，经 SSH 标准输入配置到 `/etc/kb-skills-sync/credentials.json`，不会在本机写文件或输出密钥。凭据必须为 root 所有、`root:kb-skills-sync` 组、0640、单硬链接普通文件；目录0750，web和模型服务均不可访问。

最后执行生成的 `root-command.txt`，按 manifest/SHA256 验证、备份和升级，然后启用同步服务。缺少或不安全的凭据会使 enable 返回非零，不报告安装成功。`install-skills.sh prepare/enable` 是两阶段操作；enable 会重启 web/AI 以加载环境、组和沙箱设置。

持久化数据：网页私有 `KB_STATE/skills.sqlite3`；已审核同步收件箱 `/var/lib/kb-skills-outbox/outbox.sqlite3`；同步账号私有 Git 对象 `/var/lib/kb-skills-sync/repository.git`。备份时使用 SQLite backup API，保留固定队列 inode、root 所有者和0660组权限。Git 仓库不保存账号、对话、草稿或凭据。

## 本地 AI

更新「客户端接入」中的 helper，一次配置公司 Key 后使用：

```sh
python wen-kb-client.py skills list --company "个人项目"
python wen-kb-client.py skills read --url "技能详情复制的manifest地址" --company "个人项目"
python wen-kb-client.py skills read --id "技能ID" --version 1 --path SKILL.md --company "个人项目"
python wen-kb-client.py skills download --url "manifest地址" --output skill.zip --company "个人项目"
```

helper 禁止带凭据跨站重定向，下载核对清单、大小、文件类型和 SHA256，不覆盖已有文件、不自动安装或执行。网页链接、原文和 ZIP 都固定到同一发布版本。机器接口为只读 `/client/skills` 和 `/client/skills/<id>/versions/<version>/{manifest,download,files/<path>}`。

## 容量与维护

默认每账号每公司最多100个技能，私有草稿及所属审核/发布记录共128 MiB，公司512 MiB，全部技能存储768 MiB；每分钟最多30次变更。已有发布版本的条目不能删除，避免破坏固定版本链接。未经发布、也未在审核中的草稿可由本人删除。

管理员可先预览旧退回/失效审核正文的归档范围：

```sh
python -m wen_ai_workspace.skills.maintenance --database /var/lib/kb-mcp/skills.sqlite3 --days 90
```

添加 `--backup /var/backups/skills-before-archive-日期.sqlite3` 才执行；先生成私有完整备份，再移除过期审核正文，保留审核决定、作者、备注和哈希。不会删除发布版本、待审核正文或 Git 历史。发布历史达到容量上限或每技能200版本时，需管理员先备份并规划扩容/迁移；首版不自动清理已发布历史。

## 验证

自动化覆盖包安全、公司和所有者隔离、审核快照、并发修订、生成未激活任务、明确应用、版本固定、Git 失败/冲突/重试/回执丢失、Key 读取与撤销。使用临时 bare remote，不操作正式仓库。`scripts/preview.py` 提供一次性本地账号和合成模型，支持 `KB_PREVIEW_PORT` 避免端口冲突；不能把其结果当作真实模型或 Gitee 验证。

## 可选开发技能

本仓库使用根目录的技能依赖清单记录 Impeccable 上游。需要时，在项目目录运行
`npx skills add https://github.com/pbakaus/impeccable --skill impeccable`，
再选择实际使用的客户端。本地安装生成的技能目录由各客户端维护。
