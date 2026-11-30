# 项目协作规范

- Git 提交标题和正文使用中文，清楚说明实际改动及目的。文件名、命令、技术名词和必要的协议名称保留原文。
- 不重写已发布的 Git 历史来翻译旧提交；后续新提交遵守此规范。

## Commands

- 安装依赖：`.venv/Scripts/python.exe -m pip install -e .[test,dev]`
- 变更文件清单：`git diff --name-only HEAD`（含未跟踪新文件时用 `git status --porcelain`）
- 变更文件检查：`ruff check --fix <files>`、`ruff format <files>`、`mypy <files>`、`sg scan <files>`
- 全量检查（仅按需）：`ruff check .`、`ruff format --check .`、`mypy .`、`sg scan`
- 测试：`pytest`

## Definition of Done (Mandatory)

- 增量卡死：每次修改代码后，仅针对本次修改/新增的文件依次运行 `ruff check --fix`、`ruff format`、`mypy`、`sg scan`，全部退出码为 0 才算完成（文件级全绿，不按 diff 行判定）。
- 严禁顺手重构无关的历史文件；文件中已存在的历史告警超出本次任务范围的不处理。
- 严禁未经允许使用 `# noqa`、`# type: ignore` 绕过检查；确需豁免必须先征得同意并注明原因。
- Commit 前 pre-commit hook 会自动执行 `ruff check`、`ruff format --check`、`sg scan`，被拦截时必须修复后重新提交。
- 存量违规文件拆分提交：若任务触碰了存量违规较多的老文件，先对该文件运行 `ruff format` / `ruff check --fix` 并单独提交 `style: format <file>` 的 commit，再提交业务逻辑改动，便于 Code Review。

## Code Quality Gate
- Before finishing any task or running `git commit`, you MUST ensure all modified and created Python files pass Ruff linting and formatting:
  `ruff check . --fix && ruff format . && ruff check . && ruff format --check .`
- Do NOT bypass git hooks using `git commit --no-verify`.
- Do NOT silence lint errors with `# noqa` or weaken `pyproject.toml` rules unless explicitly instructed.
