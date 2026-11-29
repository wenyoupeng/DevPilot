# DevPilot

[![CI](https://img.shields.io/badge/CI-awaiting%20first%20run-lightgrey)](#目录与开发)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](#目录与开发)
[![Docker Compose](https://img.shields.io/badge/Docker%20Compose-v2-2496ED?logo=docker&logoColor=white)](#三分钟体验)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
<!-- 首次在 GitHub 跑通 CI 后，将上方 CI 徽章替换为公开仓库的 actions/workflows/ci.yml/badge.svg -->

**面向企业研发团队的多租户 AI 知识工作台与可控研发数字员工平台。**

浏览器与 MCP 客户端共享同一套租户权限模型、知识检索链路与原文引用溯源；研发数字员工基于租约、围栏令牌（Fencing Token）与状态机推进异步任务，将自动排查、人工确认与受限容器执行纳入可审计的工程闭环。

### 核心工程特性

- **纵深租户隔离**：Web 会话与 MCP Bearer Key 均强绑定租户与项目范围；POSIX 文件读写基于目录文件描述符（dirfd）与 `O_NOFOLLOW`，从系统调用层面阻断符号链接与路径穿越。
- **可溯源检索与弹性降级**：支持混合检索配置，向量引擎不可用时自动降级至 SQLite FTS5 词法检索；回答强制附带原文行号与完整文件哈希，拒绝无依据编造。
- **可追踪的研发任务状态机**：通过租约（Lease）、围栏令牌与持久化队列调度研发 Worker，完整记录执行节点、人工审批决策与交付产物。
- **零外部凭据一键演示**：内置双租户合成知识库与模拟执行器，无需配置大模型 API Key 或企业内网环境，3 分钟即可在本地验证全链路与越权拦截。

## 界面预览

| 知识问答与原文引用 | 研发数字员工任务追踪 |
| :---: | :---: |
| ![知识问答](docs/assets/demo-qa.png) | ![研发任务](docs/assets/demo-rd.png) |

---

## 三分钟体验

环境要求：**Docker Compose v2** 与 Linux 容器环境（Windows 用户请通过 Docker Desktop / WSL2 运行）。首次构建会拉取基础镜像并安装 Python 依赖。

```bash
docker compose up --build
```

启动完成后访问 [http://127.0.0.1:18765/admin/](http://127.0.0.1:18765/admin/)（端口可通过 `DEVPILOT_PORT` 调整，默认 `18765`）。终端日志会打印本次启动生成的**一次性登录口令**、本地 MCP 端点与 Bearer Key：

| 演示账号 | 角色与所属租户 | 可验证场景 |
| --- | --- | --- |
| `demo` | 个人项目负责人（默认租户） | 知识问答、MCP 检索、提交与追踪研发任务 |
| `demo_guest` | 星光工坊访客（独立租户） | 独立知识目录检索、访问研发队列触发 `403` 拦截 |

### 推荐验证路径

1. **原文溯源问答**：使用 `demo` 登录，在「知识问答」输入 `缓存设计规范`，展开引用查看命中的合成原文及行号。
2. **MCP 客户端接入与跨租户拦截**：将终端输出的 MCP 地址与 Bearer Key 填入支持 Streamable HTTP 的客户端，调用 `kb_search` 查询 `缓存设计规范`；使用 `demo` 的 Key 请求另一租户端点，确认返回 `HTTP 403`。
3. **研发数字员工闭环**：进入「数字工作室 → 研发组」，查看预置任务的执行节点并下载模拟报告，或为示例应用提交新任务，观察租约与队列流转。
4. **租户与角色越权校验**：退出后改用 `demo_guest` 登录，确认其仅可见「星光工坊」知识目录，且访问研发队列时返回 `HTTP 403`。

### 端到端自动化冒烟

在容器运行期间，可直接执行内置冒烟脚本一键复验上述核心链路：

```bash
docker compose exec -T devpilot python scripts/demo_smoke.py
```

---

## 核心架构

```mermaid
flowchart LR
    subgraph Entry[接入与鉴权边界]
        Browser[Web 浏览器]
        Client[MCP 客户端 · Streamable HTTP]
        API[Web API / MCP Server]
        Auth[会话 / MCP Key / 租户与角色鉴权]
        Browser --> API
        Client --> API
        API --> Auth
    end

    subgraph Data[多租户知识与任务队列]
        Library[租户独立知识目录 · dirfd + O_NOFOLLOW]
        Search[词法 FTS5 / 混合检索 · 原文行号与哈希引用]
        AIQ[(问答队列 · SQLite)]
        RDQ[(研发任务队列 · SQLite)]
        Auth --> Library
        Library --> Search
        Auth --> AIQ
        Auth --> RDQ
    end

    subgraph Workers[异步执行与安全沙箱]
        AI[问答 Worker]
        Worker[研发 Worker · 租约 / 围栏令牌 / 人工确认]
        Sandbox[完整部署 · 非 root 受限任务容器]
        Mock[演示模式 · 固定模拟执行与合成报告]
        Output[静态检查 / 审核记录 / 交付产物]

        AIQ --> AI
        AI --> Search
        RDQ --> Worker
        Worker --> Sandbox
        Worker -. 默认 Compose 演示 .-> Mock
        Sandbox --> Output
    end
```

---

## 演示模式 vs 完整部署边界

为确保开源仓库“开箱即跑、默认安全”，Docker Compose 演示模式刻意收敛了宿主机与外部网络权限；生产级隔离与执行沙箱配置见 [架构说明](docs/architecture.md) 与 [JobWorker](JobWorker/)。

| 能力维度 | 本地一键演示（Docker Compose） | 完整生产部署 |
| --- | --- | --- |
| **网络与端口暴露** | 仅绑定宿主 `127.0.0.1`，一次性口令随启动重建 | 配合反向代理与正式认证体系部署 |
| **租户与存储隔离** | 容器内独立租户目录 + 临时 SQLite（随容器重建） | 分离知识仓库、独立 Unix 服务身份与目录权限 |
| **检索链路** | SQLite FTS5 词法检索 + 原文行号与文件哈希引用 | 可配置混合检索，向量不可用时自动降级至词法检索 |
| **研发任务执行** | 模拟 Worker 产出固定合成报告，不执行命令、不启嵌套容器 | 非 root 受限任务容器（隔离网络、挂载、内存与进程数） |
| **外部系统交付** | 默认关闭外部 Git 推送与真实外部连接 | 经人工审核与显式配置后执行外部交付 |

---

## 目录与开发

| 目录 | 职责说明 |
| --- | --- |
| `src/wen_ai_workspace/` | 核心源码：HTTP/MCP 入口、账号鉴权、多租户知识库、队列、研发 Worker 与 Web 前端 |
| `scripts/` | 本地演示入口、HTTP 冒烟脚本、开源安全门禁检查与白名单导出工具 |
| `tests/`、`eval/` | 自动化回归测试套件与合成评测集 |
| `JobWorker/`、`ops/` | 可选的受限研发执行容器配置与 Linux 部署资产 |
| `docs/`、`config/` | 系统架构文档与脱敏配置模板 |

### 本地开发与验证

Linux 与 Python 3.12 为主验收环境。安装测试与开发依赖（`pip install -e ".[test,dev]"`）及 Gitleaks 后，可运行与 CI 一致的检查集合：

```bash
python -m pytest
node --test tests/*.cjs
ruff check --select E9,F .
ast-grep scan
python scripts/check_oss.py --public-ci
```

## 许可证

本项目基于 [Apache-2.0](LICENSE) 协议开源。
