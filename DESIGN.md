# DevPilot知识工作台 — 设计系统

视觉世界：**站台时刻表 × 线路导视**（Station Timetable & Route Map）
模式：Operate（管理后台），所有页面共享同一套令牌与组件。

## 世界观

把整个工作台想成一座私人的小型车站：左侧是线路图导航，每条业务线有自己的颜色与站点圆点；顶部是深绿站台看板，实时显示本站时间；表格是发车信息板，结果列直接显示"成功 / 失败"；问答输入框是一张检票口票根。纸面底色模拟旧票券与时刻表纸，墨色文字保证可读性。

## 令牌（style.css `:root`）

| 令牌 | 值 | 用途 |
| --- | --- | --- |
| `--paper` | `#F5F2EA` | 页面底色（票纸） |
| `--panel` | `#FFFFFF` | 卡片与浮层 |
| `--ink` / `--muted` / `--faint` | `#20242C` / `#6E6A5B` / `#8B8574` | 文字三级 |
| `--line` / `--line-soft` | `#DED8C4` / `#EAE4D2` | 边框与分隔 |
| `--board` / `--board-2` | `#1E3A2F` / `#2A4A3C` | 站台看板深绿（主按钮、顶栏、选中态） |
| `--red` | `#C93A31` | 看板缘线、品牌徽标描边、危险操作 |
| `--ok` / `--warn` / `--bad` | `#2E8B6E` / `#B5791F` / `#C93A31` | 状态色 |
| `--blue` | `#3B6FE0` | 链接与焦点辅助 |

### 线路色（导航 `--lc`）

每个 `data-view` 一个颜色，导航圆点与选中底色跟随：
问答 `#3B6FE0`、知识文档 `#2E8B6E`、数字员工 `#B5791F`、视频库 `#3E8E8E`、Prompt `#8A6FA8`、Skills `#4E7A4E`、Skill Factory `#A85C32`、概览 `#C93A31`、评测 `#6E5AA8`、服务管理组 `#5B6B7A`。

## 组件约定

- **导航**：双层结构。一级为 64px 深绿分类轨（`.sidebar > .rail`，站台看板同色；分类 = 站区，选中态为浅绿底 + 线路色圆点，不用粗侧边框）；二级为 216px 暖米白功能面板（`.nav-panel`，展开总宽 280px，含搜索入口、常用/最近快捷区、分类功能表与底部工作区铭牌）。线路色仍按 `data-view` 映射。大屏可整体收起面板（`body.nav-collapsed`，偏好按 `账号+公司` 持久化在 `devpilot-nav-v1:*`）；≤1100px 面板变为浮层（`body.nav-pop`）不挤压主区；≤560px 复用抽屉 `body.nav-open`。全局功能搜索 `Ctrl/Cmd+K` 使用原生 `dialog.nav-palette`。
- **顶栏**：深绿看板条，红色下缘；含实时时钟 `.board-clock`、面包屑、公司切换、身份与退出。
- **发车信息板**：`table(...,'departures')` 生成深绿表头 + 等宽数字；结果列使用"成功 / 失败"徽标。
- **统计条** `.stats`：四格发车板式数据，等宽数字、宽字距标签、SVG 图标（不用字符符号）。
- **问答工作台**：会话面板为"往期班次"列表（左侧时间轴、选示例银行站点圆点）；提问气泡为白色票根；回答区保留引用、置信度、草稿状态；输入框为票据式 `.composer-box`（虚线分隔页签区）。
- **对话框**：白底细边框，标题宽字距；破坏性操作保持 `danger-button` 红色。
- **徽标**：`badge` / `warn` / `bad` / `board` / `gray`，等宽小号宽字距。
- **数字工作室**：研发组渲染成一间办公室（`.studio-floor` 网格工位），每位员工是坐在桌后的扁平 SVG 小人；`data-state`（away/asking/working/queued/idle）由任务快照推导，决定姿势、气泡短句与桌上信号灯颜色。页面无后台轮询，工具条显示「状态读取于 HH:MM:SS」+ 手动「重新读取」；动画只表现上次快照。取色走 CSP 允许的 CSSOM：工位节点写 `--shirt/--hair/--skin/--delay`，SVG 元素以 `fill:var(--shirt)` 等 class 取色。派活、任务、配置收进右侧 `.studio-drawer`（`aside[role=dialog]` + 遮罩，z-index 低于 `#toast`）。

## 硬性约束（保持）

- 所有业务文案、DOM id、JS 钩子、API 语义不变；Markdown 仍走 `markdown()` 安全渲染，不注入 HTML。
- 移动端 ≤560px：导航隐藏为抽屉（`.nav-open` 同时展开分类轨与功能面板），问答会话面板改为覆盖层 `.sessions-open`。
- `prefers-reduced-motion` 全局禁用过渡。
- 焦点可见：`outline: 2px solid var(--board)`。
- 数字使用 `tabular-nums`。

## 反模式（impeccable detect 已清零）

- 不用彩色粗边框做卡片侧标（side-tab）；需要强调时用完整边框、浅底色或 inset 阴影。
- 圆角元素不叠加粗色上边框。
- 功能文字不小于 10–11px；占位符对比度 ≥ 4.5:1。
