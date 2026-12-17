# 消息订阅通知（EasyOps 工具）导入说明

> 版本 1.0.1。交付物是可直接导入工具库的工具包 `工具_消息订阅通知_1.0.1.tool.tar.gz`，沙箱运行，三个必填入参：
> 事件内容（`msginfo`）、通知方式（`notify_method`）、通知人（`receivers`）。

## 这是什么

一个 EasyOps 工具：消息订阅（事件总线）把事件内容作为入参 `msginfo` 传进来，工具把事件整理成一条通知，
按指定的通知方式发给指定的通知人。现在只处理 **CMDB 实例编辑**事件（topic 形如
`event_v2.instance.modify.<模型ID>`），其它事件不发通知、正常结束。

## 先看这几条

1. **事件总线固定执行工具的最新生产版本。** 导入后要把版本发布为生产版本，否则订阅触发时报「工具版本不存在 100005」。
   192.168.110.24 上 1.0.1 已发布为生产版本。
2. **订阅里给工具的入参**：`msginfo` 填事件内容（事件原文，形如 `{u'topic': u'event_v2.instance.modify....', ...}`，
   JSON 也行）；`notify_method`、`receivers` 填常量。执行目标选装了 agent 的平台主机（沙箱里要能访问通知服务 8095 和 CMDB 8079）。
3. **疑似凭证会打码**：属性名或 JSON 键名含 password / secret / token / key 等的变更值显示为 `******`
   （入参「疑似凭证打码」选「否」可关）。CMDB 的变更事件会带出属性新旧值，改主机密码这类属性时不打码就会随通知发出去。
4. **发送前会核对通知方式和通知人**：通知方式名不在启用列表里、或通知人全部无效时，不发任何通知，任务失败并把原因写在
   「脚本输出」第一行。通知服务的发送接口在「一个通知人都解析不到」时照常返回成功，所以由工具自己核对。
5. **不去重**：同一个事件被订阅投递两次，就会发两条。

## 导入

**前端**：EasyOps 工具库 →「导入」→ 选 `工具_消息订阅通知_1.0.1.tool.tar.gz` → 完成。

**接口**（直连 tool_service:8181；org / user / 地址按实际环境替换）：

```bash
# 导入：multipart，字段名 file；同一个工具 ID 再导入 = 新增一个版本
curl -s -H 'org: <org>' -H 'user: <user>' -H 'Host: admin.easyops.local' \
  -F 'file=@工具_消息订阅通知_1.0.1.tool.tar.gz' \
  'http://<平台地址>:8181/tools/import'
# 返回 code=0，data.tool 里有 toolId 与新版本的 vId。只想先核对包：换成导入预检（字段名 files），返回 code=0 即包没问题
curl -s -H 'org: <org>' -H 'user: <user>' -H 'Host: admin.easyops.local' \
  -F 'files=@工具_消息订阅通知_1.0.1.tool.tar.gz' \
  'http://<平台地址>:8181/api/tool_service/v1/batch/import/pkg/check'
# 发布为生产版本（org 未开启审批时直接生效；checkType 用 approved）
curl -s -X POST -H 'org: <org>' -H 'user: <user>' -H 'Host: admin.easyops.local' -H 'Content-Type: application/json' \
  -d '{"toolId":"<toolId>","vId":"<vId>","checkType":"approved"}' \
  'http://<平台地址>:8181/tools/<toolId>/changeEnvType'
```

导入后在工具详情页确认：分类「CMDB.监控」，名称「消息订阅通知」，版本 1.0.1，「沙箱执行」已勾选，三个必填入参显示正常。
192.168.110.24（org 1888）上：工具 ID `4ca3519e6139637037b7931a49ebf0d4`，1.0.1 的版本 ID `177dc9d6013f04443c855c8be87dbcb0`（生产），
详情页 `<前端地址>/next/tool/management/4ca3519e6139637037b7931a49ebf0d4/detail?vId=177dc9d6013f04443c855c8be87dbcb0`。
同日先导入的 1.0.0（`823fa15d7879a5dae9cb70e61e4c735c`，开发版本）没有发布，不要绑订阅。

## 入参

| 参数 | 说明 |
|---|---|
| 事件内容 `msginfo` | 必填。订阅传来的事件内容：事件原文（Python 2 的字典写法）或 JSON；外面再套一层 JSON 字符串也能解开 |
| 通知方式 `notify_method` | 必填。通知管理里已启用的通知方式名（如 `easyops_site_message`），多个用英文逗号分隔，每种各发一次 |
| 通知人 `receivers` | 必填。CMDB 用户名（USER 模型的 name），多个用英文逗号分隔；`group:组名` = 用户组；`mail:邮箱` = 直接邮箱地址 |
| 动作 `action` | 默认「发送」。「预览」只生成通知内容并核对通知方式、通知人，不发送 |
| 日志级别 `log_level` | 默认 ERROR。排查时选 DEBUG：输出每次请求的目标地址、请求体和完整响应体 |
| 通知正文上限 `max_chars` | 默认 0 = 不截断；大于 0 时正文超过该字数就截断，完整内容仍在报告里 |
| 疑似凭证打码 `mask_sensitive` | 默认「是」 |

## 通知长什么样

```
主题：【CMDB实例编辑】cmdb.easyops.local（通用证书）
CMDB 实例被编辑
模型：通用证书（GENERAL_CERTIFICATE@ONEMODEL）
实例：cmdb.easyops.local（ID 662ce1ca7ae27）
操作人：easyops
时间：2026-12-17 16:56:45
变更内容：
  · 描述信息（description）："a" → "aasd"
摘要：编辑了"cmdb.easyops.local"：描述信息
查看实例：http://192.168.110.24/next/next-cmdb-instance-management/next/GENERAL_CERTIFICATE@ONEMODEL/instance/662ce1ca7ae27
事件：event_v2.instance.modify.GENERAL_CERTIFICATE@ONEMODEL
事件ID：b7eabc1f42da3de10604075a0b47df2fff5c0d48
```

## 结果怎么看

输出有三项：**汇总**（一行，结论在最前）、**报告**（解析后的事件、通知内容、通知人核对结果、每种通知方式的发送结果）、
**通知内容**（实际发出的主题和正文）。值不截断。

| 情况 | 任务状态 | 汇总开头 |
|---|---|---|
| 全部发送成功 | 成功 | `结果=已发送；…` |
| 有通知方式发送失败，或有通知人无效 | 失败（退出码 1） | `结果=部分失败（…）` / `结果=发送失败（…）`；原因与完整报告同时写在「脚本输出」里 |
| 事件不是 CMDB 实例编辑 | 成功 | `结果=未发送（事件不在处理范围：topic=…）` |
| 预览 | 成功 | `结果=预览（未发送）` |
| 没有发出任何通知（msginfo 为空或解析失败、通知方式不存在、通知人全部无效、连不上通知服务） | 失败（退出码 2） | `未执行：…`，第一行就是原因 |

## 依赖与注意

- **通知服务地址**：执行主机上 agent 配置文件（Linux `/usr/local/easyops/agent/conf/conf.yaml`）里的平台主机 + 端口 **8095**；
  读不到配置时取环境变量 `EASYOPS_MSGSENDER_BACKEND_URL`。CMDB 同理，端口 8079，或 `EASYOPS_CMDB_BACKEND_URL`。
- **组织号**：取同一配置文件的 `base.client_id`，读不到时取 `EASYOPS_ORG`；都没有就报错，不会去连 127.0.0.1。
- **执行身份**：请求头里的用户取平台注入的 `EASYOPS_USER`。事件总线触发时是 `defaultUser`。
- **实例详情页链接**：用 agent 配置文件里的平台主机拼（`http://<平台主机>/next/next-cmdb-instance-management/next/<模型ID>/instance/<实例ID>`）；
  拿不到主机时不带链接。用户访问平台的地址与 agent 配置里的主机不同的话，链接会是 agent 配置里的那个地址。
- **运行环境**：沙箱执行（`sandboxRun=true`），以 nobody 身份在 agent 主机上执行，Python 2；只依赖标准库。

## 验证情况

在 192.168.110.24（org 1888）已验证：

- **导入**：1.0.0、1.0.1 先后导入，线上脚本与包内脚本逐字节一致，入参与沙箱设置正确；1.0.1 已发布为生产版本。
- **沙箱预览**（1.0.0，agent 192.168.110.24，Python 2.7.5）：解析、匹配、三次核对全部成功，没有发送。预览中发现实例链接取到
  `http://127.0.0.1`（平台注入的 EASYOPS_CONSOLE_URL 是回环地址），1.0.1 改为取 agent 配置里的平台主机。
- **真实发送**（1.0.1，生产版本）：按事件总线的请求形态执行——`vId=$latest_production`、执行目标用 `cmdbInstanceFilterForm`
  选择器给出——站内信 `easyops_site_message` 发给 `wwh`，通知服务返回 `{"easyops_site_message":["wwh"]}`，退出码 0，约 0.2 秒。
- **离线**：回归 36 项通过；PyPy 2.7.18 冒烟通过（含平台注入形态：入参以三引号字符串拼在源码前）。

尚未验证：

- 订阅真实触发的那一跳（事件总线 → 工具）。事件总线的行为来自 notify 源码（固定执行最新生产版本、以 `defaultUser` 发起），
  没有在现网配订阅跑过；`defaultUser` 的执行权限也没有验证。
- 通知人无效、发送失败等异常分支只在离线回归里跑过，没有在现网触发。
