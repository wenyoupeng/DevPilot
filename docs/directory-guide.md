# 目录与文件说明

由 `python scripts/document_tree.py` 从受版本控制文件生成；`--check` 检查遗漏。

## 目录

| 目录 | 用途 |
| --- | --- |
| `.agents/` | 对应模块的实现与资源。 |
| `.agents/skills/` | 对应模块的实现与资源。 |
| `.agents/skills/impeccable/` | 对应模块的实现与资源。 |
| `.agents/skills/impeccable/agents/` | 对应模块的实现与资源。 |
| `.agents/skills/impeccable/reference/` | 对应模块的实现与资源。 |
| `.agents/skills/impeccable/reference/degraded/` | 对应模块的实现与资源。 |
| `.agents/skills/impeccable/scripts/` | 对应模块的实现与资源。 |
| `.agents/skills/impeccable/scripts/data/` | 对应模块的实现与资源。 |
| `.claude/` | 对应模块的实现与资源。 |
| `.claude/skills/` | 对应模块的实现与资源。 |
| `.claude/skills/impeccable/` | 对应模块的实现与资源。 |
| `.claude/skills/impeccable/agents/` | 对应模块的实现与资源。 |
| `.claude/skills/impeccable/reference/` | 对应模块的实现与资源。 |
| `.claude/skills/impeccable/reference/degraded/` | 对应模块的实现与资源。 |
| `.claude/skills/impeccable/scripts/` | 对应模块的实现与资源。 |
| `.claude/skills/impeccable/scripts/data/` | 对应模块的实现与资源。 |
| `.devin/` | 对应模块的实现与资源。 |
| `.devin/skills/` | 对应模块的实现与资源。 |
| `.devin/skills/impeccable/` | 对应模块的实现与资源。 |
| `.devin/skills/impeccable/agents/` | 对应模块的实现与资源。 |
| `.devin/skills/impeccable/reference/` | 对应模块的实现与资源。 |
| `.devin/skills/impeccable/reference/degraded/` | 对应模块的实现与资源。 |
| `.devin/skills/impeccable/scripts/` | 对应模块的实现与资源。 |
| `.devin/skills/impeccable/scripts/data/` | 对应模块的实现与资源。 |
| `JobWorker/` | 研发组常驻 Worker 的部署资产。 |
| `config/` | 不包含真实凭据的设置示例。 |
| `docs/` | 架构、运维、安全及验证说明。 |
| `eval/` | 对应模块的实现与资源。 |
| `eval/测试集/` | 对应模块的实现与资源。 |
| `eval/脚本/` | 对应模块的实现与资源。 |
| `eval/脚本/lib/` | 对应模块的实现与资源。 |
| `eval/脚本/providers/` | 对应模块的实现与资源。 |
| `ops/` | 部署与本地环境工具。 |
| `ops/linux/` | Linux 当前部署和运维模板。 |
| `ops/linux/legacy/` | 历史一次性引导脚本，仅供追溯，禁止直接用于当前发布。 |
| `ops/windows/` | 本机 SSH、CLI 登录与知识库计划任务工具。 |
| `scripts/` | 开发、打包与验证入口。 |
| `src/` | 应用源码。 |
| `src/devpilot/` | 可安装应用包。 |
| `src/devpilot/ai/` | HTTP 推理、重试、任务队列与证据校验。 |
| `src/devpilot/api/` | MCP、后台 HTTP 与登录验证的 SSE 接口。 |
| `src/devpilot/auth/` | SQLite 账号与授权。 |
| `src/devpilot/clients/` | 对应模块的实现与资源。 |
| `src/devpilot/employees/` | 对应模块的实现与资源。 |
| `src/devpilot/knowledge/` | 受限文档读写和镜像桥接。 |
| `src/devpilot/proxy/` | 对应模块的实现与资源。 |
| `src/devpilot/skills/` | 对应模块的实现与资源。 |
| `src/devpilot/sync/` | 独立 Git 知识库协作同步。 |
| `src/devpilot/web/` | 随包分发的静态前端。 |
| `tests/` | 隔离临时数据的自动化测试。 |
| `tools/` | 对应模块的实现与资源。 |

## 文件

| 文件 | 用途 |
| --- | --- |
| [.agents/skills/impeccable/SKILL.md](../.agents/skills/impeccable/SKILL.md) | ---。 |
| [.agents/skills/impeccable/agents/impeccable_asset_producer.toml](../.agents/skills/impeccable/agents/impeccable_asset_producer.toml) | 运维入口：impeccable_asset_producer。 |
| [.agents/skills/impeccable/agents/impeccable_documenter.toml](../.agents/skills/impeccable/agents/impeccable_documenter.toml) | 运维入口：impeccable_documenter。 |
| [.agents/skills/impeccable/agents/impeccable_finish_reviewer.toml](../.agents/skills/impeccable/agents/impeccable_finish_reviewer.toml) | 运维入口：impeccable_finish_reviewer。 |
| [.agents/skills/impeccable/agents/impeccable_manual_edit_applier.toml](../.agents/skills/impeccable/agents/impeccable_manual_edit_applier.toml) | 运维入口：impeccable_manual_edit_applier。 |
| [.agents/skills/impeccable/agents/openai.yaml](../.agents/skills/impeccable/agents/openai.yaml) | 运维入口：openai。 |
| [.agents/skills/impeccable/reference/adapt.md](../.agents/skills/impeccable/reference/adapt.md) | > **Additional context needed**: target platforms/devices and usage contexts.。 |
| [.agents/skills/impeccable/reference/adapt.native.md](../.agents/skills/impeccable/reference/adapt.native.md) | > **Additional context needed**: target platforms/devices and usage contexts.。 |
| [.agents/skills/impeccable/reference/android.md](../.agents/skills/impeccable/reference/android.md) | Android platform。 |
| [.agents/skills/impeccable/reference/animate.md](../.agents/skills/impeccable/reference/animate.md) | > **Additional context needed**: performance constraints.。 |
| [.agents/skills/impeccable/reference/audit.md](../.agents/skills/impeccable/reference/audit.md) | Run systematic **technical** quality checks and generate a comprehensive report. Don't fix issues; document them for other commands to address.。 |
| [.agents/skills/impeccable/reference/audit.native.md](../.agents/skills/impeccable/reference/audit.native.md) | Run systematic **technical** quality checks on a native app (`ios` / `android` / `adaptive`) and generate a comprehensive report. Don't fix issues; document them for other commands to address.。 |
| [.agents/skills/impeccable/reference/bolder.md](../.agents/skills/impeccable/reference/bolder.md) | > **Additional context needed**: which section is the target, and what must stay untouched.。 |
| [.agents/skills/impeccable/reference/clarify.md](../.agents/skills/impeccable/reference/clarify.md) | > **Additional context needed**: audience knowledge and emotional state.。 |
| [.agents/skills/impeccable/reference/colorize.md](../.agents/skills/impeccable/reference/colorize.md) | > **Additional context needed**: existing brand colors.。 |
| [.agents/skills/impeccable/reference/component-review.md](../.agents/skills/impeccable/reference/component-review.md) | Plan and asset review。 |
| [.agents/skills/impeccable/reference/craft-floor.md](../.agents/skills/impeccable/reference/craft-floor.md) | Craft floor。 |
| [.agents/skills/impeccable/reference/craft.md](../.agents/skills/impeccable/reference/craft.md) | Craft (deprecated alias)。 |
| [.agents/skills/impeccable/reference/critique.md](../.agents/skills/impeccable/reference/critique.md) | Purpose。 |
| [.agents/skills/impeccable/reference/degraded/asset-producer.md](../.agents/skills/impeccable/reference/degraded/asset-producer.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.agents/skills/impeccable/reference/degraded/documenter.md](../.agents/skills/impeccable/reference/degraded/documenter.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.agents/skills/impeccable/reference/degraded/finish-reviewer.md](../.agents/skills/impeccable/reference/degraded/finish-reviewer.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.agents/skills/impeccable/reference/degraded/manual-edit-applier.md](../.agents/skills/impeccable/reference/degraded/manual-edit-applier.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.agents/skills/impeccable/reference/delight.md](../.agents/skills/impeccable/reference/delight.md) | > **Additional context needed**: the brand's emotional range.。 |
| [.agents/skills/impeccable/reference/distill.md](../.agents/skills/impeccable/reference/distill.md) | Strip a design to its essence. Remove anything that doesn't earn its place: redundant elements, repeated information, decorative noise, cosmetic complexity.。 |
| [.agents/skills/impeccable/reference/doctor.md](../.agents/skills/impeccable/reference/doctor.md) | Report and repair drift between this project's Impeccable artifacts and what the installed version reads: PRODUCT.md, DESIGN.md and its `.impeccable/design.json` sidecar, `.impeccable/config.json`, persisted surface briefs, and the design hook.。 |
| [.agents/skills/impeccable/reference/document.md](../.agents/skills/impeccable/reference/document.md) | Generate a `DESIGN.md` file at the project root that captures the current visual design system, so AI agents generating new screens stay on-brand.。 |
| [.agents/skills/impeccable/reference/extract.md](../.agents/skills/impeccable/reference/extract.md) | Extract Flow。 |
| [.agents/skills/impeccable/reference/generate.md](../.agents/skills/impeccable/reference/generate.md) | > **Additional context needed**: only the target element, when the request does not name one that resolves uniquely on the page.。 |
| [.agents/skills/impeccable/reference/harden.md](../.agents/skills/impeccable/reference/harden.md) | Designs that only work with perfect data aren't production-ready. Harden the interface against the inputs, errors, languages, and network conditions that real users will throw at it.。 |
| [.agents/skills/impeccable/reference/hooks.md](../.agents/skills/impeccable/reference/hooks.md) | $impeccable hooks。 |
| [.agents/skills/impeccable/reference/init.md](../.agents/skills/impeccable/reference/init.md) | Init flow。 |
| [.agents/skills/impeccable/reference/ios.md](../.agents/skills/impeccable/reference/ios.md) | iOS platform。 |
| [.agents/skills/impeccable/reference/layout.md](../.agents/skills/impeccable/reference/layout.md) | Layout turns product priority into reading order, grouping, rhythm, and usable space. Diagnose the structural problem before moving boxes.。 |
| [.agents/skills/impeccable/reference/live-setup.md](../.agents/skills/impeccable/reference/live-setup.md) | One-time live-mode project setup. Loaded from [live.md](live.md) only when `impeccable live` reports `config_missing` / `config_invalid`, when `configDrift` needs handling, or when the config lacks `cspChecked`. Not part of the per-session hot path.。 |
| [.agents/skills/impeccable/reference/live.md](../.agents/skills/impeccable/reference/live.md) | Interactive live variant mode: select elements in the browser, pick a design action, and get AI-generated HTML+CSS variants hot-swapped via the dev server's HMR.。 |
| [.agents/skills/impeccable/reference/mode-operate.md](../.agents/skills/impeccable/reference/mode-operate.md) | Operate。 |
| [.agents/skills/impeccable/reference/mode-persuade.md](../.agents/skills/impeccable/reference/mode-persuade.md) | Persuade and Experience。 |
| [.agents/skills/impeccable/reference/mode-read.md](../.agents/skills/impeccable/reference/mode-read.md) | Read。 |
| [.agents/skills/impeccable/reference/new-work.md](../.agents/skills/impeccable/reference/new-work.md) | New visual work。 |
| [.agents/skills/impeccable/reference/onboard.md](../.agents/skills/impeccable/reference/onboard.md) | > **Additional context needed**: the "aha moment" you want users to reach, and users' experience level.。 |
| [.agents/skills/impeccable/reference/operate.md](../.agents/skills/impeccable/reference/operate.md) | Operate mode depth (and Read notes)。 |
| [.agents/skills/impeccable/reference/optimize.md](../.agents/skills/impeccable/reference/optimize.md) | Performance is a feature. Identify the actual bottleneck for THIS interface, fix it, then measure. Don't optimize what isn't slow.。 |
| [.agents/skills/impeccable/reference/overdrive.md](../.agents/skills/impeccable/reference/overdrive.md) | Start your response with:。 |
| [.agents/skills/impeccable/reference/polish.md](../.agents/skills/impeccable/reference/polish.md) | > **Additional context needed**: quality bar and shipping constraints.。 |
| [.agents/skills/impeccable/reference/quieter.md](../.agents/skills/impeccable/reference/quieter.md) | Quiet design is harder than bold design. Subtlety needs precision. Reduce visual intensity in designs that are too loud, aggressive, or overstimulating without losing personality or making the result generic.。 |
| [.agents/skills/impeccable/reference/region-map.md](../.agents/skills/impeccable/reference/region-map.md) | Region map。 |
| [.agents/skills/impeccable/reference/routing.md](../.agents/skills/impeccable/reference/routing.md) | Command guidance。 |
| [.agents/skills/impeccable/reference/shape.md](../.agents/skills/impeccable/reference/shape.md) | Shape。 |
| [.agents/skills/impeccable/reference/typeset.md](../.agents/skills/impeccable/reference/typeset.md) | Typography carries information, hierarchy, and voice. Improve it inside the established visual world; do not replace the identity unless the user asked to.。 |
| [.agents/skills/impeccable/reference/visualize.md](../.agents/skills/impeccable/reference/visualize.md) | Visualize: Direction Comps & Asset Production。 |
| [.agents/skills/impeccable/scripts/VERSION](../.agents/skills/impeccable/scripts/VERSION) | 运维入口：VERSION。 |
| [.agents/skills/impeccable/scripts/command-metadata.json](../.agents/skills/impeccable/scripts/command-metadata.json) | 运维入口：command-metadata。 |
| [.agents/skills/impeccable/scripts/data/font-index-failures.json](../.agents/skills/impeccable/scripts/data/font-index-failures.json) | 运维入口：font-index-failures。 |
| [.agents/skills/impeccable/scripts/data/font-index.json](../.agents/skills/impeccable/scripts/data/font-index.json) | 运维入口：font-index。 |
| [.agents/skills/impeccable/scripts/engine-checksums.txt](../.agents/skills/impeccable/scripts/engine-checksums.txt) | 运维入口：engine-checksums。 |
| [.agents/skills/impeccable/scripts/impeccable](../.agents/skills/impeccable/scripts/impeccable) | 运维入口：impeccable。 |
| [.agents/skills/impeccable/scripts/impeccable.cmd](../.agents/skills/impeccable/scripts/impeccable.cmd) | 运维入口：impeccable。 |
| [.agents/skills/impeccable/scripts/live-browser-dom.js](../.agents/skills/impeccable/scripts/live-browser-dom.js) | 运维入口：live-browser-dom。 |
| [.agents/skills/impeccable/scripts/live-browser-ignores.js](../.agents/skills/impeccable/scripts/live-browser-ignores.js) | 运维入口：live-browser-ignores。 |
| [.agents/skills/impeccable/scripts/live-browser-session.js](../.agents/skills/impeccable/scripts/live-browser-session.js) | 运维入口：live-browser-session。 |
| [.agents/skills/impeccable/scripts/live-browser.js](../.agents/skills/impeccable/scripts/live-browser.js) | 运维入口：live-browser。 |
| [.agents/skills/impeccable/scripts/modern-screenshot.umd.js](../.agents/skills/impeccable/scripts/modern-screenshot.umd.js) | 运维入口：modern-screenshot.umd。 |
| [.claude/skills/impeccable/SKILL.md](../.claude/skills/impeccable/SKILL.md) | ---。 |
| [.claude/skills/impeccable/agents/impeccable_asset_producer.toml](../.claude/skills/impeccable/agents/impeccable_asset_producer.toml) | 运维入口：impeccable_asset_producer。 |
| [.claude/skills/impeccable/agents/impeccable_documenter.toml](../.claude/skills/impeccable/agents/impeccable_documenter.toml) | 运维入口：impeccable_documenter。 |
| [.claude/skills/impeccable/agents/impeccable_finish_reviewer.toml](../.claude/skills/impeccable/agents/impeccable_finish_reviewer.toml) | 运维入口：impeccable_finish_reviewer。 |
| [.claude/skills/impeccable/agents/impeccable_manual_edit_applier.toml](../.claude/skills/impeccable/agents/impeccable_manual_edit_applier.toml) | 运维入口：impeccable_manual_edit_applier。 |
| [.claude/skills/impeccable/agents/openai.yaml](../.claude/skills/impeccable/agents/openai.yaml) | 运维入口：openai。 |
| [.claude/skills/impeccable/reference/adapt.md](../.claude/skills/impeccable/reference/adapt.md) | > **Additional context needed**: target platforms/devices and usage contexts.。 |
| [.claude/skills/impeccable/reference/adapt.native.md](../.claude/skills/impeccable/reference/adapt.native.md) | > **Additional context needed**: target platforms/devices and usage contexts.。 |
| [.claude/skills/impeccable/reference/android.md](../.claude/skills/impeccable/reference/android.md) | Android platform。 |
| [.claude/skills/impeccable/reference/animate.md](../.claude/skills/impeccable/reference/animate.md) | > **Additional context needed**: performance constraints.。 |
| [.claude/skills/impeccable/reference/audit.md](../.claude/skills/impeccable/reference/audit.md) | Run systematic **technical** quality checks and generate a comprehensive report. Don't fix issues; document them for other commands to address.。 |
| [.claude/skills/impeccable/reference/audit.native.md](../.claude/skills/impeccable/reference/audit.native.md) | Run systematic **technical** quality checks on a native app (`ios` / `android` / `adaptive`) and generate a comprehensive report. Don't fix issues; document them for other commands to address.。 |
| [.claude/skills/impeccable/reference/bolder.md](../.claude/skills/impeccable/reference/bolder.md) | > **Additional context needed**: which section is the target, and what must stay untouched.。 |
| [.claude/skills/impeccable/reference/clarify.md](../.claude/skills/impeccable/reference/clarify.md) | > **Additional context needed**: audience knowledge and emotional state.。 |
| [.claude/skills/impeccable/reference/colorize.md](../.claude/skills/impeccable/reference/colorize.md) | > **Additional context needed**: existing brand colors.。 |
| [.claude/skills/impeccable/reference/component-review.md](../.claude/skills/impeccable/reference/component-review.md) | Plan and asset review。 |
| [.claude/skills/impeccable/reference/craft-floor.md](../.claude/skills/impeccable/reference/craft-floor.md) | Craft floor。 |
| [.claude/skills/impeccable/reference/craft.md](../.claude/skills/impeccable/reference/craft.md) | Craft (deprecated alias)。 |
| [.claude/skills/impeccable/reference/critique.md](../.claude/skills/impeccable/reference/critique.md) | Purpose。 |
| [.claude/skills/impeccable/reference/degraded/asset-producer.md](../.claude/skills/impeccable/reference/degraded/asset-producer.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.claude/skills/impeccable/reference/degraded/documenter.md](../.claude/skills/impeccable/reference/degraded/documenter.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.claude/skills/impeccable/reference/degraded/finish-reviewer.md](../.claude/skills/impeccable/reference/degraded/finish-reviewer.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.claude/skills/impeccable/reference/degraded/manual-edit-applier.md](../.claude/skills/impeccable/reference/degraded/manual-edit-applier.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.claude/skills/impeccable/reference/delight.md](../.claude/skills/impeccable/reference/delight.md) | > **Additional context needed**: the brand's emotional range.。 |
| [.claude/skills/impeccable/reference/distill.md](../.claude/skills/impeccable/reference/distill.md) | Strip a design to its essence. Remove anything that doesn't earn its place: redundant elements, repeated information, decorative noise, cosmetic complexity.。 |
| [.claude/skills/impeccable/reference/doctor.md](../.claude/skills/impeccable/reference/doctor.md) | Report and repair drift between this project's Impeccable artifacts and what the installed version reads: PRODUCT.md, DESIGN.md and its `.impeccable/design.json` sidecar, `.impeccable/config.json`, persisted surface briefs, and the design hook.。 |
| [.claude/skills/impeccable/reference/document.md](../.claude/skills/impeccable/reference/document.md) | Generate a `DESIGN.md` file at the project root that captures the current visual design system, so AI agents generating new screens stay on-brand.。 |
| [.claude/skills/impeccable/reference/extract.md](../.claude/skills/impeccable/reference/extract.md) | Extract Flow。 |
| [.claude/skills/impeccable/reference/generate.md](../.claude/skills/impeccable/reference/generate.md) | > **Additional context needed**: only the target element, when the request does not name one that resolves uniquely on the page.。 |
| [.claude/skills/impeccable/reference/harden.md](../.claude/skills/impeccable/reference/harden.md) | Designs that only work with perfect data aren't production-ready. Harden the interface against the inputs, errors, languages, and network conditions that real users will throw at it.。 |
| [.claude/skills/impeccable/reference/hooks.md](../.claude/skills/impeccable/reference/hooks.md) | $impeccable hooks。 |
| [.claude/skills/impeccable/reference/init.md](../.claude/skills/impeccable/reference/init.md) | Init flow。 |
| [.claude/skills/impeccable/reference/ios.md](../.claude/skills/impeccable/reference/ios.md) | iOS platform。 |
| [.claude/skills/impeccable/reference/layout.md](../.claude/skills/impeccable/reference/layout.md) | Layout turns product priority into reading order, grouping, rhythm, and usable space. Diagnose the structural problem before moving boxes.。 |
| [.claude/skills/impeccable/reference/live-setup.md](../.claude/skills/impeccable/reference/live-setup.md) | One-time live-mode project setup. Loaded from [live.md](live.md) only when `impeccable live` reports `config_missing` / `config_invalid`, when `configDrift` needs handling, or when the config lacks `cspChecked`. Not part of the per-session hot path.。 |
| [.claude/skills/impeccable/reference/live.md](../.claude/skills/impeccable/reference/live.md) | Interactive live variant mode: select elements in the browser, pick a design action, and get AI-generated HTML+CSS variants hot-swapped via the dev server's HMR.。 |
| [.claude/skills/impeccable/reference/mode-operate.md](../.claude/skills/impeccable/reference/mode-operate.md) | Operate。 |
| [.claude/skills/impeccable/reference/mode-persuade.md](../.claude/skills/impeccable/reference/mode-persuade.md) | Persuade and Experience。 |
| [.claude/skills/impeccable/reference/mode-read.md](../.claude/skills/impeccable/reference/mode-read.md) | Read。 |
| [.claude/skills/impeccable/reference/new-work.md](../.claude/skills/impeccable/reference/new-work.md) | New visual work。 |
| [.claude/skills/impeccable/reference/onboard.md](../.claude/skills/impeccable/reference/onboard.md) | > **Additional context needed**: the "aha moment" you want users to reach, and users' experience level.。 |
| [.claude/skills/impeccable/reference/operate.md](../.claude/skills/impeccable/reference/operate.md) | Operate mode depth (and Read notes)。 |
| [.claude/skills/impeccable/reference/optimize.md](../.claude/skills/impeccable/reference/optimize.md) | Performance is a feature. Identify the actual bottleneck for THIS interface, fix it, then measure. Don't optimize what isn't slow.。 |
| [.claude/skills/impeccable/reference/overdrive.md](../.claude/skills/impeccable/reference/overdrive.md) | Start your response with:。 |
| [.claude/skills/impeccable/reference/polish.md](../.claude/skills/impeccable/reference/polish.md) | > **Additional context needed**: quality bar and shipping constraints.。 |
| [.claude/skills/impeccable/reference/quieter.md](../.claude/skills/impeccable/reference/quieter.md) | Quiet design is harder than bold design. Subtlety needs precision. Reduce visual intensity in designs that are too loud, aggressive, or overstimulating without losing personality or making the result generic.。 |
| [.claude/skills/impeccable/reference/region-map.md](../.claude/skills/impeccable/reference/region-map.md) | Region map。 |
| [.claude/skills/impeccable/reference/routing.md](../.claude/skills/impeccable/reference/routing.md) | Command guidance。 |
| [.claude/skills/impeccable/reference/shape.md](../.claude/skills/impeccable/reference/shape.md) | Shape。 |
| [.claude/skills/impeccable/reference/typeset.md](../.claude/skills/impeccable/reference/typeset.md) | Typography carries information, hierarchy, and voice. Improve it inside the established visual world; do not replace the identity unless the user asked to.。 |
| [.claude/skills/impeccable/reference/visualize.md](../.claude/skills/impeccable/reference/visualize.md) | Visualize: Direction Comps & Asset Production。 |
| [.claude/skills/impeccable/scripts/VERSION](../.claude/skills/impeccable/scripts/VERSION) | 运维入口：VERSION。 |
| [.claude/skills/impeccable/scripts/command-metadata.json](../.claude/skills/impeccable/scripts/command-metadata.json) | 运维入口：command-metadata。 |
| [.claude/skills/impeccable/scripts/data/font-index-failures.json](../.claude/skills/impeccable/scripts/data/font-index-failures.json) | 运维入口：font-index-failures。 |
| [.claude/skills/impeccable/scripts/data/font-index.json](../.claude/skills/impeccable/scripts/data/font-index.json) | 运维入口：font-index。 |
| [.claude/skills/impeccable/scripts/engine-checksums.txt](../.claude/skills/impeccable/scripts/engine-checksums.txt) | 运维入口：engine-checksums。 |
| [.claude/skills/impeccable/scripts/impeccable](../.claude/skills/impeccable/scripts/impeccable) | 运维入口：impeccable。 |
| [.claude/skills/impeccable/scripts/impeccable.cmd](../.claude/skills/impeccable/scripts/impeccable.cmd) | 运维入口：impeccable。 |
| [.claude/skills/impeccable/scripts/live-browser-dom.js](../.claude/skills/impeccable/scripts/live-browser-dom.js) | 运维入口：live-browser-dom。 |
| [.claude/skills/impeccable/scripts/live-browser-ignores.js](../.claude/skills/impeccable/scripts/live-browser-ignores.js) | 运维入口：live-browser-ignores。 |
| [.claude/skills/impeccable/scripts/live-browser-session.js](../.claude/skills/impeccable/scripts/live-browser-session.js) | 运维入口：live-browser-session。 |
| [.claude/skills/impeccable/scripts/live-browser.js](../.claude/skills/impeccable/scripts/live-browser.js) | 运维入口：live-browser。 |
| [.claude/skills/impeccable/scripts/modern-screenshot.umd.js](../.claude/skills/impeccable/scripts/modern-screenshot.umd.js) | 运维入口：modern-screenshot.umd。 |
| [.devin/skills/impeccable/SKILL.md](../.devin/skills/impeccable/SKILL.md) | ---。 |
| [.devin/skills/impeccable/agents/impeccable_asset_producer.toml](../.devin/skills/impeccable/agents/impeccable_asset_producer.toml) | 运维入口：impeccable_asset_producer。 |
| [.devin/skills/impeccable/agents/impeccable_documenter.toml](../.devin/skills/impeccable/agents/impeccable_documenter.toml) | 运维入口：impeccable_documenter。 |
| [.devin/skills/impeccable/agents/impeccable_finish_reviewer.toml](../.devin/skills/impeccable/agents/impeccable_finish_reviewer.toml) | 运维入口：impeccable_finish_reviewer。 |
| [.devin/skills/impeccable/agents/impeccable_manual_edit_applier.toml](../.devin/skills/impeccable/agents/impeccable_manual_edit_applier.toml) | 运维入口：impeccable_manual_edit_applier。 |
| [.devin/skills/impeccable/agents/openai.yaml](../.devin/skills/impeccable/agents/openai.yaml) | 运维入口：openai。 |
| [.devin/skills/impeccable/reference/adapt.md](../.devin/skills/impeccable/reference/adapt.md) | > **Additional context needed**: target platforms/devices and usage contexts.。 |
| [.devin/skills/impeccable/reference/adapt.native.md](../.devin/skills/impeccable/reference/adapt.native.md) | > **Additional context needed**: target platforms/devices and usage contexts.。 |
| [.devin/skills/impeccable/reference/android.md](../.devin/skills/impeccable/reference/android.md) | Android platform。 |
| [.devin/skills/impeccable/reference/animate.md](../.devin/skills/impeccable/reference/animate.md) | > **Additional context needed**: performance constraints.。 |
| [.devin/skills/impeccable/reference/audit.md](../.devin/skills/impeccable/reference/audit.md) | Run systematic **technical** quality checks and generate a comprehensive report. Don't fix issues; document them for other commands to address.。 |
| [.devin/skills/impeccable/reference/audit.native.md](../.devin/skills/impeccable/reference/audit.native.md) | Run systematic **technical** quality checks on a native app (`ios` / `android` / `adaptive`) and generate a comprehensive report. Don't fix issues; document them for other commands to address.。 |
| [.devin/skills/impeccable/reference/bolder.md](../.devin/skills/impeccable/reference/bolder.md) | > **Additional context needed**: which section is the target, and what must stay untouched.。 |
| [.devin/skills/impeccable/reference/clarify.md](../.devin/skills/impeccable/reference/clarify.md) | > **Additional context needed**: audience knowledge and emotional state.。 |
| [.devin/skills/impeccable/reference/colorize.md](../.devin/skills/impeccable/reference/colorize.md) | > **Additional context needed**: existing brand colors.。 |
| [.devin/skills/impeccable/reference/component-review.md](../.devin/skills/impeccable/reference/component-review.md) | Plan and asset review。 |
| [.devin/skills/impeccable/reference/craft-floor.md](../.devin/skills/impeccable/reference/craft-floor.md) | Craft floor。 |
| [.devin/skills/impeccable/reference/craft.md](../.devin/skills/impeccable/reference/craft.md) | Craft (deprecated alias)。 |
| [.devin/skills/impeccable/reference/critique.md](../.devin/skills/impeccable/reference/critique.md) | Purpose。 |
| [.devin/skills/impeccable/reference/degraded/asset-producer.md](../.devin/skills/impeccable/reference/degraded/asset-producer.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.devin/skills/impeccable/reference/degraded/documenter.md](../.devin/skills/impeccable/reference/degraded/documenter.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.devin/skills/impeccable/reference/degraded/finish-reviewer.md](../.devin/skills/impeccable/reference/degraded/finish-reviewer.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.devin/skills/impeccable/reference/degraded/manual-edit-applier.md](../.devin/skills/impeccable/reference/degraded/manual-edit-applier.md) | <!-- Generated from skill/agents/ at build time. Do not edit; edit the agent definition. -->。 |
| [.devin/skills/impeccable/reference/delight.md](../.devin/skills/impeccable/reference/delight.md) | > **Additional context needed**: the brand's emotional range.。 |
| [.devin/skills/impeccable/reference/distill.md](../.devin/skills/impeccable/reference/distill.md) | Strip a design to its essence. Remove anything that doesn't earn its place: redundant elements, repeated information, decorative noise, cosmetic complexity.。 |
| [.devin/skills/impeccable/reference/doctor.md](../.devin/skills/impeccable/reference/doctor.md) | Report and repair drift between this project's Impeccable artifacts and what the installed version reads: PRODUCT.md, DESIGN.md and its `.impeccable/design.json` sidecar, `.impeccable/config.json`, persisted surface briefs, and the design hook.。 |
| [.devin/skills/impeccable/reference/document.md](../.devin/skills/impeccable/reference/document.md) | Generate a `DESIGN.md` file at the project root that captures the current visual design system, so AI agents generating new screens stay on-brand.。 |
| [.devin/skills/impeccable/reference/extract.md](../.devin/skills/impeccable/reference/extract.md) | Extract Flow。 |
| [.devin/skills/impeccable/reference/generate.md](../.devin/skills/impeccable/reference/generate.md) | > **Additional context needed**: only the target element, when the request does not name one that resolves uniquely on the page.。 |
| [.devin/skills/impeccable/reference/harden.md](../.devin/skills/impeccable/reference/harden.md) | Designs that only work with perfect data aren't production-ready. Harden the interface against the inputs, errors, languages, and network conditions that real users will throw at it.。 |
| [.devin/skills/impeccable/reference/hooks.md](../.devin/skills/impeccable/reference/hooks.md) | $impeccable hooks。 |
| [.devin/skills/impeccable/reference/init.md](../.devin/skills/impeccable/reference/init.md) | Init flow。 |
| [.devin/skills/impeccable/reference/ios.md](../.devin/skills/impeccable/reference/ios.md) | iOS platform。 |
| [.devin/skills/impeccable/reference/layout.md](../.devin/skills/impeccable/reference/layout.md) | Layout turns product priority into reading order, grouping, rhythm, and usable space. Diagnose the structural problem before moving boxes.。 |
| [.devin/skills/impeccable/reference/live-setup.md](../.devin/skills/impeccable/reference/live-setup.md) | One-time live-mode project setup. Loaded from [live.md](live.md) only when `impeccable live` reports `config_missing` / `config_invalid`, when `configDrift` needs handling, or when the config lacks `cspChecked`. Not part of the per-session hot path.。 |
| [.devin/skills/impeccable/reference/live.md](../.devin/skills/impeccable/reference/live.md) | Interactive live variant mode: select elements in the browser, pick a design action, and get AI-generated HTML+CSS variants hot-swapped via the dev server's HMR.。 |
| [.devin/skills/impeccable/reference/mode-operate.md](../.devin/skills/impeccable/reference/mode-operate.md) | Operate。 |
| [.devin/skills/impeccable/reference/mode-persuade.md](../.devin/skills/impeccable/reference/mode-persuade.md) | Persuade and Experience。 |
| [.devin/skills/impeccable/reference/mode-read.md](../.devin/skills/impeccable/reference/mode-read.md) | Read。 |
| [.devin/skills/impeccable/reference/new-work.md](../.devin/skills/impeccable/reference/new-work.md) | New visual work。 |
| [.devin/skills/impeccable/reference/onboard.md](../.devin/skills/impeccable/reference/onboard.md) | > **Additional context needed**: the "aha moment" you want users to reach, and users' experience level.。 |
| [.devin/skills/impeccable/reference/operate.md](../.devin/skills/impeccable/reference/operate.md) | Operate mode depth (and Read notes)。 |
| [.devin/skills/impeccable/reference/optimize.md](../.devin/skills/impeccable/reference/optimize.md) | Performance is a feature. Identify the actual bottleneck for THIS interface, fix it, then measure. Don't optimize what isn't slow.。 |
| [.devin/skills/impeccable/reference/overdrive.md](../.devin/skills/impeccable/reference/overdrive.md) | Start your response with:。 |
| [.devin/skills/impeccable/reference/polish.md](../.devin/skills/impeccable/reference/polish.md) | > **Additional context needed**: quality bar and shipping constraints.。 |
| [.devin/skills/impeccable/reference/quieter.md](../.devin/skills/impeccable/reference/quieter.md) | Quiet design is harder than bold design. Subtlety needs precision. Reduce visual intensity in designs that are too loud, aggressive, or overstimulating without losing personality or making the result generic.。 |
| [.devin/skills/impeccable/reference/region-map.md](../.devin/skills/impeccable/reference/region-map.md) | Region map。 |
| [.devin/skills/impeccable/reference/routing.md](../.devin/skills/impeccable/reference/routing.md) | Command guidance。 |
| [.devin/skills/impeccable/reference/shape.md](../.devin/skills/impeccable/reference/shape.md) | Shape。 |
| [.devin/skills/impeccable/reference/typeset.md](../.devin/skills/impeccable/reference/typeset.md) | Typography carries information, hierarchy, and voice. Improve it inside the established visual world; do not replace the identity unless the user asked to.。 |
| [.devin/skills/impeccable/reference/visualize.md](../.devin/skills/impeccable/reference/visualize.md) | Visualize: Direction Comps & Asset Production。 |
| [.devin/skills/impeccable/scripts/VERSION](../.devin/skills/impeccable/scripts/VERSION) | 运维入口：VERSION。 |
| [.devin/skills/impeccable/scripts/command-metadata.json](../.devin/skills/impeccable/scripts/command-metadata.json) | 运维入口：command-metadata。 |
| [.devin/skills/impeccable/scripts/data/font-index-failures.json](../.devin/skills/impeccable/scripts/data/font-index-failures.json) | 运维入口：font-index-failures。 |
| [.devin/skills/impeccable/scripts/data/font-index.json](../.devin/skills/impeccable/scripts/data/font-index.json) | 运维入口：font-index。 |
| [.devin/skills/impeccable/scripts/engine-checksums.txt](../.devin/skills/impeccable/scripts/engine-checksums.txt) | 运维入口：engine-checksums。 |
| [.devin/skills/impeccable/scripts/impeccable](../.devin/skills/impeccable/scripts/impeccable) | 运维入口：impeccable。 |
| [.devin/skills/impeccable/scripts/impeccable.cmd](../.devin/skills/impeccable/scripts/impeccable.cmd) | 运维入口：impeccable。 |
| [.devin/skills/impeccable/scripts/live-browser-dom.js](../.devin/skills/impeccable/scripts/live-browser-dom.js) | 运维入口：live-browser-dom。 |
| [.devin/skills/impeccable/scripts/live-browser-ignores.js](../.devin/skills/impeccable/scripts/live-browser-ignores.js) | 运维入口：live-browser-ignores。 |
| [.devin/skills/impeccable/scripts/live-browser-session.js](../.devin/skills/impeccable/scripts/live-browser-session.js) | 运维入口：live-browser-session。 |
| [.devin/skills/impeccable/scripts/live-browser.js](../.devin/skills/impeccable/scripts/live-browser.js) | 运维入口：live-browser。 |
| [.devin/skills/impeccable/scripts/modern-screenshot.umd.js](../.devin/skills/impeccable/scripts/modern-screenshot.umd.js) | 运维入口：modern-screenshot.umd。 |
| [.gitattributes](../.gitattributes) | 统一文本换行和二进制属性。 |
| [.gitignore](../.gitignore) | 排除秘密、运行状态和生成文件。 |
| [AGENTS.md](../AGENTS.md) | 项目协作规范。 |
| [DESIGN.md](../DESIGN.md) | DevPilot知识工作台 — 设计系统。 |
| [PRODUCT.md](../PRODUCT.md) | Product。 |
| [README.md](../README.md) | 项目入口、模块分工和开发方式。 |
| [config/README.md](../config/README.md) | 配置示例。 |
| [config/ai-settings.example.json](../config/ai-settings.example.json) | 无秘密的引擎、模型与重试设置示例。 |
| [docs/accounts.md](../docs/accounts.md) | 平台账号与单公司权限。 |
| [docs/architecture.md](../docs/architecture.md) | 执行逻辑和接口。 |
| [docs/boss-employee.md](../docs/boss-employee.md) | BOSS直聘职位采集数字员工。 |
| [docs/directory-guide.md](../docs/directory-guide.md) | 自动维护的逐目录与逐文件用途说明。 |
| [docs/eval-acceptance-2026-10-22.md](../docs/eval-acceptance-2026-10-22.md) | Eval 结果页面上线验收。 |
| [docs/frontend-design.md](../docs/frontend-design.md) | 记录固定版本设计skill、工作台视觉规范与交互验收要求。 |
| [docs/operations.md](../docs/operations.md) | 部署与运维。 |
| [docs/prompt-square-and-todos.md](../docs/prompt-square-and-todos.md) | Prompt 广场与管理员待办。 |
| [docs/retrieval-upgrade-plan.md](../docs/retrieval-upgrade-plan.md) | 检索升级实施方案（生产级混合检索）。 |
| [docs/security.md](../docs/security.md) | 安全边界。 |
| [docs/skills.md](../docs/skills.md) | Skills 与 Skill Factory。 |
| [docs/unified-workflow.md](../docs/unified-workflow.md) | 统一知识库工作流与客户端接入。 |
| [docs/verification.md](../docs/verification.md) | 验证记录。 |
| [docs/检索名词速查.md](../docs/检索名词速查.md) | 检索系统名词速查。 |
| [eval/README.md](../eval/README.md) | eval/ —— LLM Wiki 本地评测。 |
| [eval/package-lock.json](../eval/package-lock.json) | 运维入口：package-lock。 |
| [eval/package.json](../eval/package.json) | 运维入口：package。 |
| [eval/promptfooconfig.agent.yaml](../eval/promptfooconfig.agent.yaml) | 运维入口：promptfooconfig.agent。 |
| [eval/promptfooconfig.retrieval-v3.yaml](../eval/promptfooconfig.retrieval-v3.yaml) | 运维入口：promptfooconfig.retrieval-v3。 |
| [eval/promptfooconfig.smoke.yaml](../eval/promptfooconfig.smoke.yaml) | 运维入口：promptfooconfig.smoke。 |
| [eval/promptfooconfig.yaml](../eval/promptfooconfig.yaml) | 运维入口：promptfooconfig。 |
| [eval/同步配置.json](../eval/同步配置.json) | 运维入口：同步配置。 |
| [eval/测试集/v2清洗报告.json](../eval/测试集/v2清洗报告.json) | 运维入口：v2清洗报告。 |
| [eval/测试集/v3候选预筛报告.json](../eval/测试集/v3候选预筛报告.json) | 运维入口：v3候选预筛报告。 |
| [eval/测试集/候选集-v3.jsonl](../eval/测试集/候选集-v3.jsonl) | 运维入口：候选集-v3。 |
| [eval/测试集/候选集.jsonl](../eval/测试集/候选集.jsonl) | 运维入口：候选集。 |
| [eval/测试集/冒烟.yaml](../eval/测试集/冒烟.yaml) | 运维入口：冒烟。 |
| [eval/测试集/基准集-v3-dev.yaml](../eval/测试集/基准集-v3-dev.yaml) | 运维入口：基准集-v3-dev。 |
| [eval/测试集/基准集-v3-test.yaml](../eval/测试集/基准集-v3-test.yaml) | 运维入口：基准集-v3-test。 |
| [eval/测试集/基准集-问答.yaml](../eval/测试集/基准集-问答.yaml) | 运维入口：基准集-问答。 |
| [eval/测试集/基准集.yaml](../eval/测试集/基准集.yaml) | 运维入口：基准集。 |
| [eval/测试集/检索基准-v2.json](../eval/测试集/检索基准-v2.json) | 运维入口：检索基准-v2。 |
| [eval/测试集/检索基准-v3-dev.json](../eval/测试集/检索基准-v3-dev.json) | 运维入口：检索基准-v3-dev。 |
| [eval/测试集/检索基准-v3-test.json](../eval/测试集/检索基准-v3-test.json) | 运维入口：检索基准-v3-test。 |
| [eval/测试集/检索基准-v3.json](../eval/测试集/检索基准-v3.json) | 运维入口：检索基准-v3。 |
| [eval/测试集/生成状态.json](../eval/测试集/生成状态.json) | 运维入口：生成状态。 |
| [eval/脚本/lib/eval_archive.py](../eval/脚本/lib/eval_archive.py) | 评测结果服务器端校验归档。部署到 /var/lib/kb-eval/bin/eval_archive.py，仅标准库。 |
| [eval/脚本/lib/run_spike_hybrid.sh](../eval/脚本/lib/run_spike_hybrid.sh) | 运维入口：run_spike_hybrid。 |
| [eval/脚本/lib/run_spike_test.sh](../eval/脚本/lib/run_spike_test.sh) | 运维入口：run_spike_test。 |
| [eval/脚本/lib/spike_milvus_features.py](../eval/脚本/lib/spike_milvus_features.py) | 第 3 阶段 spike 之二：Milvus Lite 功能项验证（不依赖百炼 API）。 |
| [eval/脚本/lib/spike_milvus_hybrid_eval.py](../eval/脚本/lib/spike_milvus_hybrid_eval.py) | 第 3 阶段 spike 之四：真实 embedding × Milvus 内建 BM25 的 hybrid_search 评测。 |
| [eval/脚本/lib/spike_milvus_lite.py](../eval/脚本/lib/spike_milvus_lite.py) | 第 3 阶段隔离 spike：Milvus Lite + Bailian text-embedding-v4 混合检索可行性验证。 |
| [eval/脚本/lib/spike_union_analysis.py](../eval/脚本/lib/spike_union_analysis.py) | 第 3 阶段 spike 之三：dense×BM25 理想融合上限（oracle）分析。 |
| [eval/脚本/lib/verify_e2e.py](../eval/脚本/lib/verify_e2e.py) | 端到端验证：生产链路 retrieve() 的 hybrid / hybrid_rerank 效果与降级行为。 |
| [eval/脚本/lib/合并改写候选v3.py](../eval/脚本/lib/合并改写候选v3.py) | 把人工 approved 的 v3 改写候选合并进 检索基准-v3.json。 |
| [eval/脚本/lib/拆分检索基准v3.py](../eval/脚本/lib/拆分检索基准v3.py) | 把 v3 基准集按文档分层拆分为校准集(dev)与留出测试集(test)。 |
| [eval/脚本/lib/检索离线评测.py](../eval/脚本/lib/检索离线评测.py) | 离线检索评测：在知识库副本上直接调用检索函数，输出 Recall@k、MRR、nDCG@5、 |
| [eval/脚本/lib/清洗检索基准v2.py](../eval/脚本/lib/清洗检索基准v2.py) | 清洗检索基准 v2 噪声题 → v3 基础集，并把 gold 回标到“路径＋行号范围”。 |
| [eval/脚本/lib/生成候选题.py](../eval/脚本/lib/生成候选题.py) | 从本地知识库 Markdown 生成候选测试题（JSONL），以及把已审核候选合并进基准集。 |
| [eval/脚本/lib/生成检索基准v2.py](../eval/脚本/lib/生成检索基准v2.py) | 从知识库副本规则化生成检索基准 v2：原文摘录症状题、高频标识符题、标题题与无答案题。 |
| [eval/脚本/lib/生成检索改写题v3.py](../eval/脚本/lib/生成检索改写题v3.py) | v3 改写题生成：抽样文档段落 → LLM 用户语言改写 → Jaccard 重合过滤 → 候选集。 |
| [eval/脚本/lib/补充详情.py](../eval/脚本/lib/补充详情.py) | 从已有 result.json 生成与原始清单绑定的逐题详情；不采集当前版本、不执行评测。 |
| [eval/脚本/lib/转换检索基准v3.py](../eval/脚本/lib/转换检索基准v3.py) | 把 v3 检索基准 JSON 转成 promptfoo 测试 YAML（沿用 mcp_tool.js provider 与现有断言约定）。 |
| [eval/脚本/lib/运行清单.py](../eval/脚本/lib/运行清单.py) | 评测运行清单：收集版本信息、聚合指标、生成中文摘要.md 与 清单.json。 |
| [eval/脚本/lib/预筛改写候选v3.py](../eval/脚本/lib/预筛改写候选v3.py) | v3 改写候选自动预筛：在人工审核前先标出硬伤，降低审核量。 |
| [eval/脚本/providers/agent_ask.js](../eval/脚本/providers/agent_ask.js) | 运维入口：agent_ask。 |
| [eval/脚本/providers/mcp_tool.js](../eval/脚本/providers/mcp_tool.js) | 运维入口：mcp_tool。 |
| [eval/脚本/同步.ps1](../eval/脚本/同步.ps1) | 同步。 |
| [eval/脚本/打开界面.ps1](../eval/脚本/打开界面.ps1) | 打开界面。 |
| [eval/脚本/测评.ps1](../eval/脚本/测评.ps1) | 测评。 |
| [eval/脚本/生成测试题.ps1](../eval/脚本/生成测试题.ps1) | 生成测试题。 |
| [eval/脚本/补充详情.ps1](../eval/脚本/补充详情.ps1) | 补充详情。 |
| [ops/linux/Caddyfile](../ops/linux/Caddyfile) | 可信 IP HTTPS 反向代理示例。 |
| [ops/linux/fix-certificate-network.sh](../ops/linux/fix-certificate-network.sh) | 为证书续期配置专用代理，不修改全局联网方式。 |
| [ops/linux/grant-agentops-sudo.sh](../ops/linux/grant-agentops-sudo.sh) | 按所有者明确选择安装完整免密sudo，校验策略并在失败时回滚。 |
| [ops/linux/install-boss-employee.sh](../ops/linux/install-boss-employee.sh) | 运维入口：install-boss-employee。 |
| [ops/linux/install-proxy-control.sh](../ops/linux/install-proxy-control.sh) | 运维入口：install-proxy-control。 |
| [ops/linux/install-server-cron.py](../ops/linux/install-server-cron.py) | 只更新当前用户的知识库同步计划，保留其他定时任务。 |
| [ops/linux/install-server.sh](../ops/linux/install-server.sh) | 安装独立知识库仓库并运行首次同步。 |
| [ops/linux/install-skills.sh](../ops/linux/install-skills.sh) | 运维入口：install-skills。 |
| [ops/linux/devpilot-ai.service](../ops/linux/devpilot-ai.service) | 隔离 AI worker；推理走同机 magpie 网关的回环 HTTP 接口。 |
| [ops/linux/devpilot-employee.service](../ops/linux/devpilot-employee.service) | 运维入口：devpilot-employee。 |
| [ops/linux/devpilot-https.service](../ops/linux/devpilot-https.service) | HTTPS 和证书续期服务模板。 |
| [ops/linux/devpilot-ai.conf](../ops/linux/devpilot-ai.conf) | 让公共服务与worker使用同一受保护队列，并禁用旧Bearer。 |
| [ops/linux/devpilot.service](../ops/linux/devpilot.service) | 隔离公共 MCP 后端的 systemd 模板。 |
| [ops/linux/devpilot-skills-sync.service](../ops/linux/devpilot-skills-sync.service) | 运维入口：devpilot-skills-sync。 |
| [ops/linux/legacy/bootstrap-root.sh](../ops/linux/legacy/bootstrap-root.sh) | 历史HTTPS/MCP首次引导记录，依赖旧发布布局。 |
| [ops/linux/legacy/group-organization.py](../ops/linux/legacy/group-organization.py) | 历史知识目录提升至acme-travel层级的迁移记录。 |
| [ops/linux/legacy/upgrade-admin.sh](../ops/linux/legacy/upgrade-admin.sh) | 历史SQLite账号后台升级记录，不作为当前升级入口。 |
| [ops/linux/legacy/upgrade-ai.sh](../ops/linux/legacy/upgrade-ai.sh) | 历史初版AI队列部署记录，不作为当前升级入口。 |
| [ops/linux/server-bootstrap.sh](../ops/linux/server-bootstrap.sh) | 初始创建非root SSH账号、追加公钥和检查知识目录权限。 |
| [ops/linux/upgrade-workspace.sh](../ops/linux/upgrade-workspace.sh) | 备份、迁移并升级现有服务；检查失败时恢复旧版本。 |
| [ops/linux/devpilot-proxy-control.service](../ops/linux/devpilot-proxy-control.service) | 运维入口：devpilot-proxy-control。 |
| [ops/linux/devpilot-proxy-control.socket](../ops/linux/devpilot-proxy-control.socket) | 运维入口：devpilot-proxy-control。 |
| [ops/windows/configure-skills-gitee.py](../ops/windows/configure-skills-gitee.py) | Provision the existing local Git credential to the isolated skill sync account. |
| [ops/windows/install-windows-task.ps1](../ops/windows/install-windows-task.ps1) | 显式指定知识库路径后安装同步计划任务。 |
| [ops/windows/login-codex.ps1](../ops/windows/login-codex.ps1) | 维护 magpie 网关上游 Codex 账号的登录状态，worker 推理不再直接调用 CLI。 |
| [ops/windows/login-devin-diagnostic.ps1](../ops/windows/login-devin-diagnostic.ps1) | Devin 上游登录的重新授权入口，不记录认证调试日志。 |
| [ops/windows/login-devin.ps1](../ops/windows/login-devin.ps1) | 维护 magpie 网关上游 Devin 账号的登录状态，worker 推理不再直接调用 CLI。 |
| [ops/windows/run-windows-sync.ps1](../ops/windows/run-windows-sync.ps1) | 隐藏窗口运行同步并写入本机私有状态。 |
| [ops/windows/setup-aliyun-ssh.ps1](../ops/windows/setup-aliyun-ssh.ps1) | 保留既有配置的 Windows SSH 初始化工具。 |
| [probe_boss_local.py](../probe_boss_local.py) | Local E2E check of the production BOSS employee path: login page -> QR -> optional collect. |
| [pyproject.toml](../pyproject.toml) | Python 包、依赖版本与测试配置。 |
| [scripts/build_release.py](../scripts/build_release.py) | 构建源码白名单发布包与带独立SHA256校验的管理员启动器。 |
| [scripts/check_repository.py](../scripts/check_repository.py) | 扫描暂存区，阻止运行数据和常见凭据进入Git。 |
| [scripts/configure_password_client.py](../scripts/configure_password_client.py) | 只更新本机devpilot_kb客户端配置，交互输入密码并保留其他MCP。 |
| [scripts/document_tree.py](../scripts/document_tree.py) | 生成并检查本目录文件说明，防止新增文件遗漏文档。 |
| [scripts/preview.py](../scripts/preview.py) | 启动仅环回可见的临时测试后台，使用虚构账号和回答。 |
| [scripts/product_todo_titles.txt](../scripts/product_todo_titles.txt) | 运维入口：product_todo_titles。 |
| [scripts/provider_probe.py](../scripts/provider_probe.py) | 显式调用真实 HTTP 引擎，验证接口、协议和文本增量。 |
| [scripts/smoke_ai.py](../scripts/smoke_ai.py) | 使用合成文档显式触发真实推理，验证已配置引擎的查询、追问和日报。 |
| [scripts/verify_ai_public.py](../scripts/verify_ai_public.py) | 使用本机私有环境凭据验证公网AI工具，不打印授权头。 |
| [scripts/verify_chat_public.py](../scripts/verify_chat_public.py) | 在生产验证账号登录、SSE正文增量、持续追问与请求幂等。 |
| [scripts/verify_eval_public.py](../scripts/verify_eval_public.py) | Read-only HTTPS acceptance. Credentials remain in memory; no model jobs submitted. |
| [scripts/verify_public.py](../scripts/verify_public.py) | 验证公网TLS、MCP工具和认证，保持凭据不输出。 |
| [scripts/verify_skills_live.py](../scripts/verify_skills_live.py) | Explicit live acceptance: one real model task and one labelled private Gitee release. |
| [skills-lock.json](../skills-lock.json) | 运维入口：skills-lock。 |
| [src/devpilot/__init__.py](../src/devpilot/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/devpilot/ai/__init__.py](../src/devpilot/ai/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/devpilot/ai/catalog.py](../src/devpilot/ai/catalog.py) | Read-only model discovery while the inference worker is idle; no prompt turns. |
| [src/devpilot/ai/chat_completions.py](../src/devpilot/ai/chat_completions.py) | Official DeepSeek / Zhipu / custom / magpie Chat Completions, bounded SSE, no tool execution or redirects. |
| [src/devpilot/ai/connection_test.py](../src/devpilot/ai/connection_test.py) | Bounded, non-persistent checks using the administrator's current inputs. |
| [src/devpilot/ai/credentials.py](../src/devpilot/ai/credentials.py) | Encrypted API credentials. Master key stays outside SQLite and job snapshots. |
| [src/devpilot/ai/custom_endpoint.py](../src/devpilot/ai/custom_endpoint.py) | HTTPS endpoints for administrator-configured OpenAI-compatible services. |
| [src/devpilot/ai/deepseek.py](../src/devpilot/ai/deepseek.py) | Compatibility entry point for the bounded official DeepSeek transport. |
| [src/devpilot/ai/evidence.py](../src/devpilot/ai/evidence.py) | 根据证据与缺失信息生成保守的置信度说明。 |
| [src/devpilot/ai/inbox.py](../src/devpilot/ai/inbox.py) | 推理请求收件箱：员工（生产者）和 AI 服务（消费者）之间唯一共享的东西。 |
| [src/devpilot/ai/jobs.py](../src/devpilot/ai/jobs.py) | 管理固定SQLite队列、私有会话、事件、配置和任务生命周期。 |
| [src/devpilot/ai/magpie.py](../src/devpilot/ai/magpie.py) | Loopback-only endpoint for the co-located magpie inference gateway. |
| [src/devpilot/ai/providers.py](../src/devpilot/ai/providers.py) | 校验各引擎配置与历史兼容，绑定凭据版本并控制同引擎重试。 |
| [src/devpilot/ai/worker.py](../src/devpilot/ai/worker.py) | 通过统一检索获取章节证据、调用模型并验证原始行号引用。 |
| [src/devpilot/ai/zhipu.py](../src/devpilot/ai/zhipu.py) | Official documented text model candidates; this is not an account entitlement list. |
| [src/devpilot/api/__init__.py](../src/devpilot/api/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/devpilot/api/accounts.py](../src/devpilot/api/accounts.py) | Control-plane routes and company-scoped account administration. |
| [src/devpilot/api/admin.py](../src/devpilot/api/admin.py) | 处理登录、账号管理、AI会话、模型设置和SSE鉴权。 |
| [src/devpilot/api/mcp_transport.py](../src/devpilot/api/mcp_transport.py) | Authenticated interactive MCP sessions, alongside legacy stateless calls. |
| [src/devpilot/api/proxy.py](../src/devpilot/api/proxy.py) | Admin-only, narrowly scoped access to the local proxy bridge. |
| [src/devpilot/api/reviews.py](../src/devpilot/api/reviews.py) | Session-only administration for reviewing knowledge changes; Keys cannot approve. |
| [src/devpilot/api/server.py](../src/devpilot/api/server.py) | 注册10个MCP工具、校验连接身份并装配后台服务。 |
| [src/devpilot/api/stream.py](../src/devpilot/api/stream.py) | 发送可撤销、可恢复且仅本人可见的流式事件。 |
| [src/devpilot/auth/__init__.py](../src/devpilot/auth/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/devpilot/auth/migrate.py](../src/devpilot/auth/migrate.py) | Offline, explicit single-company identity migration. Never run inside the web service. |
| [src/devpilot/auth/store.py](../src/devpilot/auth/store.py) | 存储密码哈希、账号、会话及操作审计，立即执行停用和撤销。 |
| [src/devpilot/clients/__init__.py](../src/devpilot/clients/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/devpilot/clients/catalog.py](../src/devpilot/clients/catalog.py) | 客户端接入页面、下载规则与版本的唯一内容来源。 |
| [src/devpilot/clients/install.py](../src/devpilot/clients/install.py) | 独立本地安装器、公司项目检查与不落盘凭据的HTTPS桥接。 |
| [src/devpilot/employees/__init__.py](../src/devpilot/employees/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/devpilot/employees/boss.py](../src/devpilot/employees/boss.py) | Read-only BOSS adapter. No credential replay, captcha solving or account actions. |
| [src/devpilot/employees/browser.py](../src/devpilot/employees/browser.py) | Scoped login-page compatibility and a separate browser-side read-only boundary. |
| [src/devpilot/employees/judge.py](../src/devpilot/employees/judge.py) | 阶段 1：用大模型给单条职位做判断（工作流，单次调用，不是 Agent）。 |
| [src/devpilot/employees/report.py](../src/devpilot/employees/report.py) | Bounded, deterministic recruitment analysis; never invents job responsibilities. |
| [src/devpilot/employees/store.py](../src/devpilot/employees/store.py) | A separate bounded queue; company and job ownership are checked on every web access. |
| [src/devpilot/employees/worker.py](../src/devpilot/employees/worker.py) | Dedicated serial browser worker, entirely separate from AI conversation history. |
| [src/devpilot/evaluation.py](../src/devpilot/evaluation.py) | Bounded, read-only evaluation archives and a shared export contract (stdlib only). |
| [src/devpilot/knowledge/__init__.py](../src/devpilot/knowledge/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/devpilot/knowledge/bridge.py](../src/devpilot/knowledge/bridge.py) | 在MCP进程提供按任务租约授权的本机Unix socket检索入口。 |
| [src/devpilot/knowledge/chunking.py](../src/devpilot/knowledge/chunking.py) | Markdown chunking strategies for the hybrid index (retrieval plan section 6). |
| [src/devpilot/knowledge/context.py](../src/devpilot/knowledge/context.py) | 将统一检索命中扩展为有界原文章节，保留行号和版本。 |
| [src/devpilot/knowledge/core.py](../src/devpilot/knowledge/core.py) | 限制知识库路径和读写范围，防止链接穿越和覆盖原文。 |
| [src/devpilot/knowledge/export.py](../src/devpilot/knowledge/export.py) | 导入已确认收件箱并导出供公共服务读取的只读镜像。 |
| [src/devpilot/knowledge/git_identity.py](../src/devpilot/knowledge/git_identity.py) | Conservative, offline normalization of Git remote identities. |
| [src/devpilot/knowledge/provision.py](../src/devpilot/knowledge/provision.py) | Root-only, fixed personal-company provisioning. Repository is prepared separately. |
| [src/devpilot/knowledge/retrieval.py](../src/devpilot/knowledge/retrieval.py) | Unified retrieval entry: one algorithm behind MCP, web and review search. |
| [src/devpilot/knowledge/reviews.py](../src/devpilot/knowledge/reviews.py) | Version-bound review commands; source replacement runs only in the import bridge. |
| [src/devpilot/knowledge/search.py](../src/devpilot/knowledge/search.py) | 按公司隔离的SQLite全文索引、中文切词与有来源的排序结果。 |
| [src/devpilot/knowledge/status.py](../src/devpilot/knowledge/status.py) | 生成不联网拉取的Git状态快照。 |
| [src/devpilot/knowledge/storage.py](../src/devpilot/knowledge/storage.py) | Root-managed company repository registry; never supplied by web clients. |
| [src/devpilot/knowledge/tenants.py](../src/devpilot/knowledge/tenants.py) | 公司授权、固定写入结构、预览收据与幂等提交。 |
| [src/devpilot/knowledge/vectors.py](../src/devpilot/knowledge/vectors.py) | Milvus Lite per-company hybrid index plus Bailian embed/rerank clients. |
| [src/devpilot/platform_content.py](../src/devpilot/platform_content.py) | Shared prompt catalog and account-private platform administrator todos. |
| [src/devpilot/premium_prompts.py](../src/devpilot/premium_prompts.py) | Curated public prompt content, imported as data rather than instructions. |
| [src/devpilot/prompts.py](../src/devpilot/prompts.py) | Built-in, editable public prompts for the prompt square. |
| [src/devpilot/proxy/__init__.py](../src/devpilot/proxy/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/devpilot/proxy/control.py](../src/devpilot/proxy/control.py) | Privileged-by-identity local Mihomo bridge; the web service never reads proxy credentials. |
| [src/devpilot/skills/__init__.py](../src/devpilot/skills/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/devpilot/skills/factory.py](../src/devpilot/skills/factory.py) | Data-only AI authoring: proposed text changes, never execution or publication. |
| [src/devpilot/skills/http.py](../src/devpilot/skills/http.py) | HTTP adapters; callers must establish a current password session or company Key. |
| [src/devpilot/skills/maintenance.py](../src/devpilot/skills/maintenance.py) | Archive obsolete review bodies, retaining decisions and hashes. Dry-run by default. |
| [src/devpilot/skills/packages.py](../src/devpilot/skills/packages.py) | Bounded data-only skill packages. Nothing in a package is executed. |
| [src/devpilot/skills/store.py](../src/devpilot/skills/store.py) | Company-scoped drafts and immutable reviewed release snapshots. |
| [src/devpilot/skills/sync.py](../src/devpilot/skills/sync.py) | Single-writer, fast-forward-only publication to a dedicated bare Git repository. |
| [src/devpilot/skills/traffic.py](../src/devpilot/skills/traffic.py) | Bound peak package memory, including slow response transmission. |
| [src/devpilot/sync/__init__.py](../src/devpilot/sync/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/devpilot/sync/engine.py](../src/devpilot/sync/engine.py) | 检查敏感资料、处理Git同步和冲突，保留原始知识文档。 |
| [src/devpilot/sync/personal.py](../src/devpilot/sync/personal.py) | Personal repository sync, serialized with its inbox importer and isolated from work. |
| [src/devpilot/web/accounts.js](../src/devpilot/web/accounts.js) | 运维入口：accounts。 |
| [src/devpilot/web/ai.js](../src/devpilot/web/ai.js) | 持续问答、真实 SSE、证据来源和模型设置界面。 |
| [src/devpilot/web/app.js](../src/devpilot/web/app.js) | 管理台导航、账号、知识库与工具交互。 |
| [src/devpilot/web/connection.js](../src/devpilot/web/connection.js) | 接入指南、版本规则下载及公司项目权限管理界面。 |
| [src/devpilot/web/content.css](../src/devpilot/web/content.css) | 运维入口：content。 |
| [src/devpilot/web/content.js](../src/devpilot/web/content.js) | 运维入口：content。 |
| [src/devpilot/web/employees.js](../src/devpilot/web/employees.js) | 运维入口：employees。 |
| [src/devpilot/web/eval.js](../src/devpilot/web/eval.js) | 运维入口：eval。 |
| [src/devpilot/web/glossary.js](../src/devpilot/web/glossary.js) | 运维入口：glossary。 |
| [src/devpilot/web/index.html](../src/devpilot/web/index.html) | 管理台登录和主页面结构。 |
| [src/devpilot/web/models.js](../src/devpilot/web/models.js) | 运维入口：models。 |
| [src/devpilot/web/nav.js](../src/devpilot/web/nav.js) | 双层分类导航、面板折叠、收藏与最近访问、Ctrl+K 全局功能搜索。 |
| [src/devpilot/web/proxy.js](../src/devpilot/web/proxy.js) | 运维入口：proxy。 |
| [src/devpilot/web/rd.css](../src/devpilot/web/rd.css) | 数字工作室办公室场景、抽屉与研发组表单样式。 |
| [src/devpilot/web/rd.js](../src/devpilot/web/rd.js) | 研发组数据加载、抽屉编排与任务详情。 |
| [src/devpilot/web/retrieval.js](../src/devpilot/web/retrieval.js) | 运维入口：retrieval。 |
| [src/devpilot/web/reviews.css](../src/devpilot/web/reviews.css) | 运维入口：reviews。 |
| [src/devpilot/web/reviews.html](../src/devpilot/web/reviews.html) | 运维入口：reviews。 |
| [src/devpilot/web/reviews.js](../src/devpilot/web/reviews.js) | 运维入口：reviews。 |
| [src/devpilot/web/skills.css](../src/devpilot/web/skills.css) | 运维入口：skills。 |
| [src/devpilot/web/skills.js](../src/devpilot/web/skills.js) | 运维入口：skills。 |
| [src/devpilot/web/studio.js](../src/devpilot/web/studio.js) | 数字工作室办公室场景、小人 SVG、抽屉外壳与选择式控件。 |
| [src/devpilot/web/style.css](../src/devpilot/web/style.css) | 管理台与会话页面的响应式样式。 |
| [src/devpilot/web/ui.js](../src/devpilot/web/ui.js) | 提供静态SVG图标和仅用安全DOM节点渲染的Markdown排版。 |
| [tests/conftest.py](../tests/conftest.py) | 验证 conftest 的行为和异常边界。 |
| [tests/test_account_identity.py](../tests/test_account_identity.py) | 验证 account / identity 的行为和异常边界。 |
| [tests/test_admin.py](../tests/test_admin.py) | 验证 admin 的行为和异常边界。 |
| [tests/test_ai.py](../tests/test_ai.py) | 验证 ai 的行为和异常边界。 |
| [tests/test_chunking.py](../tests/test_chunking.py) | 验证 chunking 的行为和异常边界。 |
| [tests/test_client_hooks.py](../tests/test_client_hooks.py) | 验证 client / hooks 的行为和异常边界。 |
| [tests/test_company_key_pipeline.py](../tests/test_company_key_pipeline.py) | 验证 company / key / pipeline 的行为和异常边界。 |
| [tests/test_company_only_access.py](../tests/test_company_only_access.py) | 验证 company / only / access 的行为和异常边界。 |
| [tests/test_company_project_management.py](../tests/test_company_project_management.py) | 验证 company / project / management 的行为和异常边界。 |
| [tests/test_company_spaces.py](../tests/test_company_spaces.py) | 验证 company / spaces 的行为和异常边界。 |
| [tests/test_custom_api.py](../tests/test_custom_api.py) | 验证 custom / api 的行为和异常边界。 |
| [tests/test_employees.py](../tests/test_employees.py) | 验证 employees 的行为和异常边界。 |
| [tests/test_eval_conversations.py](../tests/test_eval_conversations.py) | 验证 eval / conversations 的行为和异常边界。 |
| [tests/test_eval_key_provider.cjs](../tests/test_eval_key_provider.cjs) | 验证 eval / key / provider 的行为和异常边界。 |
| [tests/test_evaluation.py](../tests/test_evaluation.py) | 验证 evaluation 的行为和异常边界。 |
| [tests/test_export.py](../tests/test_export.py) | 验证 export 的行为和异常边界。 |
| [tests/test_git_identity.py](../tests/test_git_identity.py) | 验证 git / identity 的行为和异常边界。 |
| [tests/test_http.py](../tests/test_http.py) | 验证 http 的行为和异常边界。 |
| [tests/test_inbox.py](../tests/test_inbox.py) | 验证 inbox 的行为和异常边界。 |
| [tests/test_interactive_mcp.py](../tests/test_interactive_mcp.py) | 验证 interactive / mcp 的行为和异常边界。 |
| [tests/test_judge.py](../tests/test_judge.py) | 验证 judge 的行为和异常边界。 |
| [tests/test_kb.py](../tests/test_kb.py) | 验证 kb 的行为和异常边界。 |
| [tests/test_knowledge_onboarding.py](../tests/test_knowledge_onboarding.py) | 验证 knowledge / onboarding 的行为和异常边界。 |
| [tests/test_login_context.cjs](../tests/test_login_context.cjs) | 验证 login / context 的行为和异常边界。 |
| [tests/test_magpie.py](../tests/test_magpie.py) | 验证 magpie 的行为和异常边界。 |
| [tests/test_models.py](../tests/test_models.py) | 验证 models 的行为和异常边界。 |
| [tests/test_native_confirmation.py](../tests/test_native_confirmation.py) | 验证 native / confirmation 的行为和异常边界。 |
| [tests/test_navigation.py](../tests/test_navigation.py) | 验证 navigation 的行为和异常边界。 |
| [tests/test_platform_content.py](../tests/test_platform_content.py) | 验证 platform / content 的行为和异常边界。 |
| [tests/test_project_keys.py](../tests/test_project_keys.py) | 验证 project / keys 的行为和异常边界。 |
| [tests/test_proxy_control.py](../tests/test_proxy_control.py) | 验证 proxy / control 的行为和异常边界。 |
| [tests/test_retired_personas.py](../tests/test_retired_personas.py) | 验证 retired / personas 的行为和异常边界。 |
| [tests/test_retrieval_bridge.py](../tests/test_retrieval_bridge.py) | 验证 retrieval / bridge 的行为和异常边界。 |
| [tests/test_search_audit.py](../tests/test_search_audit.py) | 验证 search / audit 的行为和异常边界。 |
| [tests/test_skills.py](../tests/test_skills.py) | 验证 skills 的行为和异常边界。 |
| [tests/test_skills_http.py](../tests/test_skills_http.py) | 验证 skills / http 的行为和异常边界。 |
| [tests/test_sync_integration.py](../tests/test_sync_integration.py) | 验证 sync / integration 的行为和异常边界。 |
| [tests/test_upgrade.py](../tests/test_upgrade.py) | 验证 upgrade 的行为和异常边界。 |
| [tests/test_workflow.py](../tests/test_workflow.py) | 验证 workflow 的行为和异常边界。 |
| [tests/test_zhipu.py](../tests/test_zhipu.py) | 验证 zhipu 的行为和异常边界。 |
| [tools/boss_session_export.py](../tools/boss_session_export.py) | 在自己电脑上登录 BOSS 并导出登录态，供员工进程导入。 |
