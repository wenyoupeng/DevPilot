# 配置示例

`ai-settings.example.json` 展示后台可配置字段；生产实际值由管理员在页面设置并保存到 SQLite，新任务保存该设置的快照。

这里不存放生产密码、Bearer/Basic 授权头、CLI 登录凭据或代理订阅。运行路径和服务约束由 `ops/linux` 模板管理。

## 公开源码检查

在准备分支上将候选文件加入 Git 索引后，用 `python scripts/check_oss.py --list` 查看公开白名单。扫描使用白名单文件的工作树内容。发布时使用导出命令，导出内容以 Git 索引为准。

将真实组织名、域名、生产地址、内部项目和仓库标识逐行写入本地 `.oss-private-terms`，然后运行 `python scripts/check_oss.py --terms-file .oss-private-terms`。可以通过 `--gitleaks` 指定可执行文件。命中只报告位置。公开候选包含脱敏后的根 README。内部产品和设计材料继续排除。

`.env.example` 和 `eval/.env.example` 是可以提交的环境变量模板。将实际值载入进程环境，保留真实部署配置在 Git 之外。已有部署可将 `KB_DEFAULT_COMPANY` 设置为原租户名，并沿用原 `KB_ROOT` 与数据目录。

### 部署配置

Linux 服务从 /etc/devpilot/workspace.env 加载与生产拓扑有关的配置。按需指定 KB_PUBLIC_ORIGIN、KB_DEFAULT_COMPANY、KB_ROOT、KB_PUBLIC_HOST 和 KB_CADDY_SITE。同步进程通过部署环境配置 KB_KNOWLEDGE_GIT_REMOTE 或 KB_PERSONAL_GIT_REMOTE，二者接受已批准的单个 Git 远端。

研发 Worker 的 /etc/devpilot/rd-worker.env 必须设置 KB_RD_PROJECT_ID。仓库中的 runtime-config.json 为无远端的离线模板。真实执行和交付使用由 root 管理的配置文件。将其绝对路径作为 KB_RD_RUNTIME_CONFIG_FILE 传入安装脚本，并明确设置模型代理、独立 Docker 网络及批准的 Git 远端。启用模型代理时，另行配置 /etc/devpilot/rd-proxy.env 中的 KB_RD_PROXY_LISTEN 和 KB_RD_PROXY_FORWARD。

### 导出并复核公开源码

将拟发布变更暂存后，运行 `python scripts/export_oss.py <外部目录> --terms-file <本地词表>`。
导出目录须为新建路径或空目录。脚本在公开白名单、私有敏感词与 Gitleaks 均通过后交付快照，报告包含 Git 索引树和文件数量。
公开 CI 使用 `--public-ci --strict` 检查整个公开 Git 索引。项目敏感词表仅供维护者本地复扫。
