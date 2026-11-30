---
type: bug
project: devpilot-arch
title: 安全加固误启 Codex bwrap 导致任务容器启动失败
status: resolved
created: 2026-04-10
updated: 2026-04-12
---

# BUG-2026-0410 安全加固误启 Codex bwrap 导致任务容器启动失败

## 现象

2026-04-10 上午，acme-travel 的 RD 执行任务在 execute 节点集中进入 `execution_unavailable`。`_WireTap` 的 `cli_transcript` 只有少量启动输出，没有 `thread.started`，也没有正常 `ctrl/exit` 记录。任务 workspace 已保存，但 CLI session artifact 未产生。

失败集中在更换执行镜像 digest 后；旧 digest 回滚的任务可以继续。管理台没有显示 Docker 容器特权错误，`docker inspect` 能看到容器曾进入 exited 状态。

## 根因

直接原因是安全评审临时补丁移除了 Codex 参数中的：

```text
--sandbox danger-full-access
```

补丁意图是让 Codex 自己再用 bwrap 建 user namespace。这个意图与 DevPilot 的部署模型冲突。

真实代码 `src/devpilot/rd/executors.py` 在 `CodexProtocol.arguments()` 中固定构造 `codex exec --sandbox danger-full-access --json ...`，旁边注释明确：任务容器本身就是隔离边界，bwrap 建 userns 在受限容器里不可用，所以按容器内全权限模式运行。

这不是降低安全，而是边界分层：

- `TaskContainer.arguments()` 使用 `--cap-drop=ALL`。
- 使用 `--security-opt=no-new-privileges`。
- `DockerPolicy.user` 必须匹配非 root `uid:gid`。
- 只允许一个任务 workspace bind mount 到 `/workspace`。
- `_FORBIDDEN_ARGS` 禁止 `--privileged`、host network、任意 volume、设备等参数。

宿主 Ubuntu 还启用 `kernel/apparmor_restrict_unprivileged_userns`。`ops/linux/install-boss-employee.sh` 只给 Chromium headless/full 二进制配置 `userns` AppArmor profile，没有给 Codex/bwrap 放行。临时补丁让 CLI 在容器内再次创建 userns，于是启动阶段即失败。

根因不是 Docker daemon 故障，也不是应该给容器补 `--privileged` 或 `SYS_ADMIN`；而是把“容器即隔离边界”的架构约束误改成了容器内套娃隔离。

## 排查步骤

1. 查看任务事件，确认失败发生在 execute 节点，未进入固定检查。
2. 按 attempt 找到 `cli_transcript`；trace 中没有 `thread.started`，说明 Codex 协议会话未建立。
3. 对比新旧镜像 digest 和 `cli_session` artifact，确认失败任务没有可恢复 session。
4. 核对 `CodexProtocol.arguments()` 当前部署包，发现 `--sandbox danger-full-access` 被临时补丁删除。
5. 在 Linux 宿主检查 `/proc/sys/kernel/apparmor_restrict_unprivileged_userns`，值为 `1`。
6. 查看 `ops/linux/install-boss-employee.sh`：AppArmor userns 只授予 Chromium 两个 profile。
7. 核对容器 launch 参数，确认平台未使用 privileged、host network 或额外 volume。
8. 手动在同等非 root、cap-drop、no-new-privileges 条件下尝试创建 user namespace，启动失败可复现；放开 privileged 可启动但被安全评审拒绝。

## 解决方案

1. 回滚临时补丁，恢复 `CodexProtocol.arguments()` 中的 `--sandbox danger-full-access`。
2. 不放宽 Docker 容器权限，不添加 `SYS_ADMIN`，不允许 host network 或额外挂载。
3. 将安全评审记录改为：Agent CLI 内层 sandbox 不是信任边界；边界由容器、挂载、网络和凭据注入策略承担。
4. 对执行镜像做 digest 级回滚，并用 `ImageCatalog` 记录重新核对。
5. 在上线检查中加入协议参数审查：Codex 命令必须包含 `--sandbox danger-full-access`，Devin ACP 路径不得套用 Codex 参数。
6. 对受影响任务先确认 checkpoint 与容器退出，再从无 session 状态重新执行；没有伪造 `cli_session`。

## 验证结果

1. 单元级参数检查确认 `CodexProtocol.arguments("codex", "default")` 输出包含 `--sandbox` 与 `danger-full-access`。
2. 使用回滚镜像执行一条演练任务，`thread.started` 正常出现，`cli_session` artifact 写入 provider/model/image/version。
3. `_WireTap` trace 出现 `ctrl/exit`，`stop_and_confirm` 后容器状态为 `exited`。
4. `docker inspect` 结果中仍无非 root、cap-drop、no-new-privileges 之外的特权配置。
5. 连续两条修复验证任务完成固定检查；未再出现启动阶段 `execution_unavailable`。
6. 安全复核明确拒绝 privileged 方案，保持容器边界不变。

## 适用范围

适用于使用 DockerHost/TaskContainer 执行 Codex CLI 的 Linux RD 部署，尤其是 Ubuntu 启用 unprivileged userns 限制的环境。不同 CLI 版本的参数细节可能变化，升级时必须重新核对 `src/devpilot/rd/executors.py` 与镜像内 CLI 实际行为。

不适用于直接在宿主机运行 Codex 的开发模式；那种模式没有本案例的容器边界。

## 来源

- acme-travel 2026-04-10 RD execute 节点演练事故复盘。
- 真实源码：`src/devpilot/rd/executors.py`、`src/devpilot/rd/images.py`、`src/devpilot/rd/docker_host.py`。
- 真实部署脚本：`ops/linux/install-boss-employee.sh`。
- 架构依据：`README.md` “容器即隔离边界”。
