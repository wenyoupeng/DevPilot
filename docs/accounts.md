# 平台账号与单公司权限

账号角色为 `admin`（平台管理员）、`owner`（公司负责人）、`viewer`（公司普通成员）。会话同时返回 `account_type`、`company`、`company_role`、`capabilities`。公司名称沿用现有登记值，公司稳定 ID 及已发布文件地址不变。

平台管理员无公司、无业务 Key，负责公司/项目登记、账号生命周期和公司模型配置。公司账号绑定不可切换；负责人只能创建、停用、重置本公司普通成员，并审核本公司知识和 Skills。个人草稿、工厂对话仍仅本人可读，审核只读取提交快照。账号类型不通过角色切换来转换，跨公司使用独立账号。

所有业务入口都从会话或 Key 验证唯一公司，不采信旧 `company_members` 多公司记录。Key 由公司账号自行创建，负责人可查看和撤销普通成员 Key，但不能代为签发。Key 明文只在创建时返回一次。未绑定账号的旧兼容 Bearer 不再接受。

## 接口

- `POST /api/admin/users/delete`：传入 `id` 删除账号。平台管理员可删除其他账号，负责人仅可删除本公司普通成员；保护当前账号和最后一位启用的平台管理员／公司负责人。删除从列表移除账号、清除会话、撤销全部 Key，保留历史身份与业务数据，用户名永久保留且无法重新启用，避免同名新账号继承私有数据。

- `GET /api/admin/session`：身份和可用能力；`GET /api/admin/companies`：公司账号返回唯一公司，平台管理员在 `all_companies` 获得登记列表。
- `POST /api/admin/users`：`username/password/role/company`；平台账号的 company 为 null，负责人创建普通成员时可省略 company，服务端固定本公司。
- `GET /api/admin/users` 及 `/users/enabled`、`/users/password`：平台管理所有账号，负责人仅管理本公司普通成员。`/users/role` 仅平台管理员调整公司内部角色，保护最后一个启用负责人。
- `/companies/membership` 拒绝在线修改绑定。`/ai/settings`、`/ai/models` 仅平台管理员使用，须明确目标 `knowledge_path`。`/api/admin/ai/*` 问答接口（提交任务、会话、历史、流式结果）对平台管理员开放，同样须明确目标 `knowledge_path`；任务与会话归属管理员账号，与公司用户会话互相隔离，用于配置调整后立即验证问答效果。管理员仍不能使用知识读写工具、Key 与公司其他业务接口。
- `/keys` 仅本人签发；负责人可查看及撤销本公司普通成员的 Key。停用账号或撤销 Key 后新请求立即失效。

## 旧账号迁移

不要直接把新代码覆盖到仍在使用旧身份的生产实例。旧账号在新应用中会显示待迁移，无法继续登录；不会自动挑选公司或保留旧 Key。

1. 在维护窗口停止网页、AI、研发 Worker 及技能同步服务，处理所有 queued/running 等在途任务、待审核技能以及知识收件箱中的待发布决定和文件。停用定时拉起入口，保持数据库离线直到验收完成。
2. 使用新代码离线输出清单，所有参数均指定真实运行目录：

   ```powershell
   python -m wen_ai_workspace.auth.migrate --state STATE --jobs JOBS --employees EMPLOYEES --outbox OUTBOX --inbox INBOX
   ```

3. 准备并明确确认 JSON 映射。`inventory_sha256` 必须来自停止服务后的清单。列出全部旧账号及新账号；每家登记公司必须有启用负责人。旧管理员保留平台身份，每份私有数据的 `(owner, company)` 都必须列出目标。测试数据迁给单独停用的公司账号。

   ```json
   {
     "inventory_sha256": "停止服务后清单的 SHA256",
     "maintenance_confirmed": true,
     "accounts": [
       {"username": "platform", "role": "admin", "company": null},
       {"username": "company_owner", "role": "owner", "company": "已登记公司"},
       {"username": "sample_archive", "role": "viewer", "company": "已登记公司", "enabled": false}
     ],
     "transfers": [{"from": "platform", "company": "已登记公司", "to": "company_owner"}]
   }
   ```

4. 添加 `--mapping MAPPING.json --backup 新备份目录` 执行。新账号密码在终端隐藏输入，不写入映射、日志或聊天。工具先校验映射、清单版本和在途状态，逐库备份，再以 SQLite 附加数据库事务更新账号及私有数据归属；任一冲突整批回滚。必须使用普通磁盘文件、DELETE/TRUNCATE 日志模式（迁移事务统一用 TRUNCATE 保留固定日志及服务 ACL），WAL 数据库先离线 checkpoint 并切换模式。
5. 发布配套代码并启动服务。全部旧会话、Key 和未使用预览票据失效；公司账号重新创建 Key 并更新 helper/MCP 客户端。知识原文、历史审核人、发布快照、Git SHA 均不改写。数字员工如需重新导入登录态，由公司账号在自己的页面操作。
6. 比对迁移前后的账号、数据数量和归属，以及历史 manifest、ZIP、Git SHA。失败时保持服务停止，恢复整套应用和所有数据库备份，再启动旧版本；不要混用新旧数据库。

备份含私有数据，只保存在受控服务器目录，不提交 Git。清单仅含账号、公司、数量和数据库摘要，不含密码、Key、正文或提示词。明确映射缺失、清单过期、在途任务或唯一索引冲突都会阻止切换。
