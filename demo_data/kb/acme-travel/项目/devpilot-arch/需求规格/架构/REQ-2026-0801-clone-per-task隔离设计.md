---
type: requirement
project: devpilot-arch
title: clone-per-task 工作区隔离设计
created: 2026-08-01
updated: 2026-08-01
---

# REQ-2026-0801 clone-per-task 工作区隔离设计

## 背景与目标

RD Coding Agent 会在仓库中读写文件、运行测试并可能执行 Git 命令。多个任务共用同一个工作目录会把未提交文件、Git index、凭据助手、hook 和分支状态混在一起，既影响隔离，也让断点续作无法证明现场归属。

DevPilot 的真实设计是 clone-per-task：`src/devpilot/rd/workspace.py` 中 `WorkspaceManager` 的类注释明确写着 `One independent local clone per task; no remote movement.` 每个任务有独立目录、独立 clone、独立 `clone_id` 和可校验快照。

目标：

1. 任务之间不能通过共享 `.git`、hook、remote 或 worktree 写穿。
2. 不继承宿主机 Git 凭据、全局配置或模板 hook。
3. 任务现场可快照、可恢复、可审计。
4. 恢复时必须能发现 clone 被替换、HEAD 偏离或快照版本不匹配。

## 设计决策与约束

### 为什么禁用 git worktree

Git worktree 的 `.git` 通常是一个指向共同 gitdir 的文件，而不是完整目录。多个 worktree 共享对象库、refs、config 和 hook 体系，隔离边界依赖 Git 自身的引用约束，而不是文件系统边界。RD 任务要求任务现场能够独立保存和核对，因此不使用 worktree。

真实防线在 `WorkspaceManager._sanitize_clone()`：

```python
if (workspace / ".git").is_file():
    raise WorkspaceSecurityError("Git worktrees are not allowed; use an independent clone")
```

也就是说，哪怕攻击者或异常配置制造了 worktree 形态，校验也会直接失败。

### clone 的真实参数

`WorkspaceManager.prepare()` 执行的是非共享对象 clone：

```text
git clone --no-local --no-hardlinks --no-recurse-submodules \
  --single-branch --branch <baseline> -- <source> <stage_workspace>
```

这些参数来自 `src/devpilot/rd/workspace.py`：

- `--no-local` 与 `--no-hardlinks` 避免对象硬链接共享。
- `--no-recurse-submodules` 避免隐式拉取额外仓库。
- `--single-branch` 与显式 baseline 限定初始可见历史。
- 先 clone 到 `.<task>.staging-*`，校验后才发布到任务目录。

clone 后 `baseline_sha` 必须是 40 位十六进制；随后创建 `rd/<task_id>` 分支，并要求 HEAD 与 baseline 完全一致。

### 清空 remote、hooks 与配置

`_sanitize_clone()` 做三类处理：

1. `git remote remove origin`；失败也不忽略后续检查。
2. 设置 `core.hooksPath` 到 workspace root 下的 `.empty-hooks`。
3. 设置 `submodule.recurse=false`，并重写本地 `.git/config`。

`_reset_local_config()` 只保留最小 `[core]` 配置和可选 `objectFormat=sha256`，丢弃 remote、include、凭据或其他继承配置。空 hooks 目录如果非空，初始化阶段就会报 `WorkspaceSecurityError`。

### Git 环境白名单

`WorkspaceManager._build_git_env()` 不继承普通进程环境。它只保留 Windows 必需的少量变量，并显式设置：

- `GIT_CONFIG_NOSYSTEM=1`
- `GIT_CONFIG_GLOBAL=<managed empty config>`
- `GIT_TERMINAL_PROMPT=0`
- `GCM_INTERACTIVE=Never`
- `GIT_TEMPLATE_DIR=<empty hooks>`
- `LC_ALL=C`、`LANG=C`

这保证 Git 不会交互式询问凭据，也不会加载用户全局配置或模板 hook。

## 关键机制

### 任务目录与身份

`_task_paths()` 返回：

```text
<root>/tasks/<task_id>/
  repo/
  workspace.json
  clone.id
```

`workspace.json` 记录 `record_version`、`repository_id`、`clone_id`、`baseline_branch`、`baseline_sha`、`task_branch` 和 `head_sha`。`clone.id` 必须与记录一致；不一致说明目录被替换或手工混合。

`_load_record()`、`_verify_record()` 和 `_sanitize_clone()` 在 reopen/snapshot 前反复核对。HEAD 与记录不同时必须是从旧 SHA 向前的延续；`_verify_record()` 用 `merge-base --is-ancestor` 判断，不能分叉混用。

### 快照格式

`SNAPSHOT_VERSION = 1`，`RECORD_VERSION = 1`。快照核心字段包括：

- `task_id`、`repository_id`、`clone_id`
- `baseline_branch`、`baseline_sha`、`task_branch`
- `head_sha`、`branch`
- `commit_identity`
- `files`

每个文件记录 `path`、`kind`、`state`，普通文件含 `content_b64` 与 `mode`；staged 文件可另存 `index_content_b64` 与 `index_mode`。`_validate_snapshot()` 先重算 digest，再检查版本、clone 归属、重复路径、路径形态和文件状态。

### 恢复边界

恢复不是简单覆盖目录。代码会校验 snapshot digest、版本、任务身份、符号链接、路径逃逸、特殊文件和 staged/unstaged 状态。快照目标不能位于 task clone 内，防止把归档自身递归纳入现场。

## 边界与退化行为

1. 只接受本地路径或安全的 `file://` origin；UNC 路径和带凭据/query 的 file URL 被拒绝。
2. Windows 下会加 `core.longpaths=true`，但不改变安全边界。
3. `.git` 为文件、reparse point、符号链接根目录或 hook 目录非空都会失败。
4. 并发创建时 staging 目录可以清理，已经赢得发布的任务目录不会被误删。
5. clone 没有 origin，任务内不能意外 fetch/push 到源仓库。

## 运维注意事项

- 不要把任务 repo 当普通开发 checkout 手工修改；修改后先通过 snapshot 保留证据。
- 不要在 workspace root 下创建 symlink/junction 来“节省空间”，初始化与校验会拒绝。
- 若磁盘空间紧张，应清理已完成任务或归档 artifact，不应改用 worktree。
- 排障优先查看 `workspace.json`、`clone.id`、Git HEAD 和快照 digest 是否一致。
- Git stderr 会经 `_redact()` 处理，但不能因此把真实凭据放进 origin 或日志。

## 验收标准

1. 两个任务同时运行时没有共享 `.git` 目录、Git index 或 remote。
2. 任务 clone 中 `.git` 必须是目录，不能是 worktree 指针文件。
3. 快照 digest 改动任一字节都会校验失败。
4. 替换 clone 后 `clone_id` 不匹配，reopen 明确失败。
5. Git 命令在非交互环境运行，不能触发凭据 prompt。

## 非目标

本设计不承诺任务内测试命令本身安全；命令执行由 Docker 沙箱负责。它也不做远程 Git 服务同步，clone 的源移动和推送由上层交付流程显式处理。
