# 部署历史同步工具

`sync_deploy_history.py` 查询 `notify.oplog.ListOperationLog` 的 `system=deploy` 数据，
并通过 CMDB `/object/DEPLOY_HISTORY@EASYOPS/instance/_import` 按 `oplog_id` 幂等写入。

## 运行参数

平台工具可注入同名全局变量；本地调试使用环境变量：`EASYOPS_DEPLOY_URL`、
`EASYOPS_CMDB_BACKEND_URL`、`EASYOPS_ORG`、`EASYOPS_USER`、`EASYOPS_DEPLOY_COOKIE`、
`EASYOPS_START_TIME`、`EASYOPS_END_TIME`、`EASYOPS_PAGE_SIZE`、`EASYOPS_MODEL_ID`。
Cookie 只通过环境变量传入，不写入包和日志。

## 导入顺序

1. 先用 `easyops-cmdb.yaml` 的 `object_model import` 导入 `DEPLOY_HISTORY@EASYOPS.json`。
2. 在 EasyOps 工具中心导入工具包并配置上述参数。
3. 先用最近 1 小时范围试跑，确认实例字段和数量，再扩大到默认 30 天。
