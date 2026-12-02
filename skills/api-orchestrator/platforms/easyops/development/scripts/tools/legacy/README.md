# 老平台部署历史同步（离线交付）

适配 `tmp/openapi.zip`：

- notify：`GET http://<notify_ip>:8069/operation/log`
- CMDB：`POST http://<cmdb_ip>:8079/import/object/DEPLOY_HISTORY/instance/json`，multipart 上传 JSON 文件，`keys[0]=oplog_id`
- 后端 IP 从 Agent `conf.yaml` 的 `command.server_groups[0].hosts[0].ip` 读取，不作为工具入参。
- 模型 ID：`DEPLOY_HISTORY`，不含 `@`。
- 操作类型为 `enums` 多枚举，默认手工部署-主机、一键部署-主机。
- `oplog_id` 仅作内部幂等键，列表隐藏；`jump_url` 为 URL 类型。
- 每次运行按默认 5 年清理过期实例。

用户验收：导入 `DEPLOY_HISTORY.json`，再导入 `部署历史同步_老平台_1.0.0.tar.gz`；本版本未执行远端导入和调试。
