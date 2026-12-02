# 部署历史同步工具

`sync_deploy_history.py` 使用 EasyOps SDK 风格客户端封装查询 `notify.oplog.ListOperationLog` 的 `system=deploy` 数据，
并通过 CMDB `/object/DEPLOY_HISTORY@EASYOPS/instance/_import` 按 `oplog_id` 幂等写入；每次运行后按保留年限清理过期实例。

## 运行参数

平台工具可注入同名全局变量；本地调试使用环境变量：`EASYOPS_DEPLOY_URL`、
`EASYOPS_CMDB_BACKEND_URL`、`EASYOPS_ORG`、`EASYOPS_USER`、`EASYOPS_DEPLOY_COOKIE`、
`EASYOPS_START_TIME`、`EASYOPS_END_TIME`、`EASYOPS_PAGE_SIZE`、`EASYOPS_MODEL_ID`、
`EASYOPS_RETENTION_YEARS`（默认 `5`，按自然年计算，最小为 1）。
Cookie 只通过环境变量传入，不写入包和日志。

## 导入顺序

1. 先用 `easyops-cmdb.yaml` 的 `object_model import` 导入 `DEPLOY_HISTORY@EASYOPS.json`。
2. 在 EasyOps 工具中心导入工具包并配置上述参数。
3. 先用最近 1 小时范围试跑，确认实例字段和数量，再扩大到默认 30 天。
4. 清理逻辑先查询 `operation_time` 早于截止时间的实例，再按 100 个一批调用
   `/object/DEPLOY_HISTORY@EASYOPS/instance_batch` 删除，并输出匹配、删除和失败数量。
