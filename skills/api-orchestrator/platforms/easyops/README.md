# EasyOps demo 部署（platforms/demo）

外接 EasyOps 的接入资料——**唯一真相来源**，换环境/换 LLM 从这里读。按 SKILL.md 设计的 5 类位置组织，知识分门别类，不堆 README。

## 接入的系统（4 个，同 cookie/org/user，不同 service/端口）

| 系统 | service:端口 | spec | 三层 + verb |
|---|---|---|---|
| **easyops-cmdb** | cmdb_service:8079 | easyops-cmdb.yaml | 模型/关系/实例（19 verb）|
| **easyops-cmdb-collector-debug** | CMDB 网关采集调试 | easyops-cmdb-collector-debug.yaml | 创建任务/立即执行/历史详情 |
| **easyops-autoops** | tool_service:8181 | easyops-autoops.yaml | 工具/版本/库 + 执行/导入导出 |
| **easyops-itsm** | flowable_service:8134 | easyops-itsm.yaml | 表单/流程/服务/工单 + 触发器/通知/SLA/值班组（2026-08-11）+ sso-adapter provider 交付知识（2026-08-13）|
| **easyops-sys-setting** | sys_setting:8271 | easyops-sys-setting.yaml | 工作日历 work_calendar（2026-08-11）|
| **easyops-user** | user_service:8111 | easyops-user.yaml | 用户账号 user（注册/注销/列表/详情）+ password（改密/重置）（2026-10-13）|
| **secret_service** | secret_service:8154（HTTPS+mTLS） | easyops-secret-service.yaml | 密钥 kv（list/get/get_value/create/update/delete）+ kv_data（update）+ kv_v2（现网未部署）（2026-12-07）|
| **alert_service** | alert_service:8131 | easyops-alert-service.yaml | 当前告警查询 monitor_event（search_not_recover）+ 手动关闭 monitor_event_recovery（update）（2026-12-14/15）+ 通知组 notify_group_strategy（search/get/create/update/delete）+ 通知调试 notify_rule_debug（preview，不落库）（2026-12-31）|
| **event_center** | event_center-PF:12006 | easyops-event-center.yaml | 现行告警规则（策略链）：alert_rule（search/get/create/update/delete/enable/clone）+ 监控目标 / 告警条件 / 告警丰富 / 通知策略（list·search / create / update）+ 分组压缩 / 通知屏蔽 / 通知抑制（list；写未实测）+ alert_rule_strategy（七类策略通用删除）+ alert_rule_template（平台模板）（2026-12-31）|
| **easyops-permission** | permission_service:8269 | easyops-permission.yaml | ABAC 策略 policy（列表/详情/模板/规则校验/鉴权诊断；写接口未真调）+ resource_action（权限点目录）+ policy_resource（已配置策略的资源）（2026-12-23）|

> ⚠️ itsm 的 notify_policy 前缀是 `/api/itsc_trigger/v1`（非 flowable_service）但仍走 8134。
> ⚠️ sys-setting 独立 spec：sys_setting:8271 ≠ flowable_service:8134，api-cli endpoint 是 service 级不支持 per-resource 绑端口，故 work_calendar 另起 spec。work_calendar 被 itsm 的 sla（workingCalendarId, 24hex）跨 system 引用。
> ⚠️ user 独立 spec：user_service:8111 亦独立端口（同 sys-setting 理由）。admin 建号走 `/api/v1/users/register`，与 UI 自助注册（网关 `/api/auth/register`，需邀请码）不同。
> ⚠️ secret_service 独立 spec：8154 是 HTTPS 且强制客户端证书，其它后端是免证书 HTTP。调用姿势、证书前提与读写陷阱见下「密钥管理域」。
> ⚠️ event_center 独立 spec：事件中心是流程服务（giraffe），每个接口一个契约名（请求头 giraffe-contract-name，点号连接、不带版本）——清单里每个 operation 的 `--giraffe-contract-name` 参数写着该传的值，漏传 400、带版本 404。告警规则与七类策略在事件中心，通知组与通知调试在告警服务 8131。

## 密钥管理域（secret_service:8154，2026-12-07 接入）

- 常用编排（查 / 取值 / 新建 / 增量写回 / 改元数据 / 删除）→ `flows/secret-kv-manage.yaml`
- 接入面、mTLS、鉴权三层、调用姿势、报错总形态 → `systems.yaml#secret_service.runtime`
- 对象字段、覆盖/清空语义、v2 源码语义 → `objects.yaml#secret_kv`
- name / key / base64 值的字段锚与约定 → `entities.yaml#secret_name` `#secret_key` `#secret_b64_value`，接力见 transitions 的 `secret_*`
- 主机密码修改流程（工具 + 流程 + e2e 的建法）→ `flows/build-host-password-change-flow.yaml`；工具源码与本地测试在 `development/scripts/tools/` 与 `development/tests/tools/`
- 前端验收：`${EASYOPS_CMDB_FRONTEND_URL}/next/key-management/list`、`/next/key-management/edit/{name}`

## 告警：当前告警查询与批量关闭（alert_service:8131，2026-12-14/15 接入）

- 编排步骤（查询 → 确认清单 → 关闭 → 回查）→ `flows/close-alerts-batch.yaml`
- 接入面、时间参数格式、翻页规则、报错形态 → `systems.yaml#alert_service.runtime`
- 查询的请求字段、返回行字段、固定过滤（不含已转工单的告警）→ `objects.yaml#monitor_event_active`；关闭的副作用（不可撤销、异步生效、整批原子）→ `objects.yaml#monitor_event_recovery`
- eventId 的格式与 alertId / batchId 的区别 → `entities.yaml#alert_event_id`，接力见 transitions 的 `alert_close_batch`
- 平台内批量执行的成品工具「批量关闭告警」→ `hub/INDEX.yaml` 的 `batch-close-alerts-tool`
- 通知组与通知调试（2026-12-31 追加）：接入、权限点、实测行为与坑 → `systems.yaml#alert_service.runtime.notify_group_and_debug`；字段与副作用 → `objects.yaml#notify_group_strategy`
- 前端验收：`${EASYOPS_CMDB_FRONTEND_URL}/next/events/events-list?key=0`；通知组 `${EASYOPS_CMDB_FRONTEND_URL}/next/events/alert-rule/notify-users`

## 告警策略积木与事件中心接口（event_center-PF:12006 + alert_service:8131，2026-12-31 接入）

现行「告警规则」= 一条规则（ALERT_RULE）挂若干可复用的策略实例（监控目标 / 告警条件 / 告警丰富 / 通知策略 / 分组压缩 / 通知屏蔽 / 通知抑制）。
监控套件的告警内容以「积木」交付，在 hub 统一存储，由导入工具导入平台，供人在页面上绑定到规则；套件包内不再放 alertRule，告警规则模板 xlsx 已退役。

- 编排步骤（自然语言 → 查现状 → 核实指标 / 模型 / 实例数 → 写积木 → 本地校验 → 预览 → 用户确认 → 导入 → 回读 → 通知调试 → 完结交付）→ `flows/configure-alert-policy.yaml`
- 积木是什么、放哪、怎么命名、文本怎么写、各类型能写哪些键、怎么导入、怎么组合、在套件开发流程里的位置 → `formats/alert-kit/alert-policy-pieces.yaml`
- 规则与七类策略的结构、字段、取值、接口表、副作用；平台模板与旧体系 → `formats/alert-kit/alert-rule-template.yaml`；事件信息 / 解除信息 / 通知内容模板的变量与写法 → `formats/alert-kit/template-variables.yaml`
- 对象字段与各写接口的副作用 → `objects.yaml#alert_rule` `#cmdb_instances_strategy` `#alert_condition_strategy` `#alert_metric_fill_strategy` `#alert_notify_strategy` `#alert_group_strategy` `#notify_group_strategy`；导入怎么幂等、监控范围怎么按模型设计、通知人怎么按关系配、「且」条件的限制 → `objects.yaml#api_behavior.alert_policy_*`
- 事件中心的接入面、契约名、权限点、响应包装、实测的报错形态与坑、导出配方、前端验收地址 → `systems.yaml#event_center`
- 接口清单：`easyops-event-center.yaml`（规则、七类策略、通用删除、规则模板）；通知组与通知调试 → `easyops-alert-service.yaml`
- 积木文件：`hub/alert-policy/`（targets / notify / conditions / enrich，导入说明见其 README.md）；导入 / 预览 / 导出工具源码 → `hub/scripts/EasyOps开发脚本合集/tools/alert_policy_tool.py`；积木生成模块 → `development/scripts/alert_pieces.py`
- 端到端：接口 → `development/tests/tools/e2e_event_center_api.py`（232，89 项）；导入工具 → `development/tests/tools/e2e_alert_policy.py`
- 前端验收：告警规则列表 `${EASYOPS_CMDB_FRONTEND_URL}/next/events/alert-rule/list`、规则详情 `…/alert-rule/detail/{ruleId}`、告警规则模板 `…/alert-rule/templates`、通知组 `…/alert-rule/notify-users`

## 权限中心：ABAC 策略配置（permission_service:8269，2026-12-23 接入）

自然语言权限需求（谁、对什么资源、能做什么、限定哪些）→ ABAC 策略 → 平台实例导出格式的 Excel。

- 编排步骤（读知识 → 取目录 → 理解需求并核实数据 → 写规格 → 工具校验 → 用户确认 → 生成 Excel → 平台复核 → 可选导入：留底 → 试点 → 试点验证通过才全量）→ `flows/configure-abac-policy.yaml`
- 策略模型、CMDB 按策略判定的开关、判定顺序（配策略对现网权限的影响）、过滤条件语法、各权限点的默认规则、自然语言对照、Excel 格式与导入解析 → `objects.yaml#permission_policy`；给一批模型配「只有创建者或关联用户才能增删改查」→ `#permission_policy.api_behavior.own_or_related_pattern`；CMDB 怎么调策略判定 → `#permission_policy.api_behavior.cmdb_enforcement_path`；权限点目录 → `#permission_resource_action`；策略模板 → `#permission_policy_template`
- 接入面、已实测 / 未实测的接口清单、导出与导入配方、前端验收地址、这个环境里普通账号的功能权限 → `systems.yaml#easyops-permission`
- 策略名 / 权限点 id / 生效主体的字段锚 → `entities.yaml#permission_policy_name` `#permission_action_id` `#permission_policy_subject`，接力见 transitions 的 `abac_policy_configure`
- 生成 Excel 的工具（规格校验 + 影响提示 + Excel / 实例 JSON / 平台校验体；relations / own-spec 给一批模型批量生成规格）→ `development/scripts/tools/abac_policy_tool.py`（成品源码见 `hub/INDEX.yaml` 的 `abac-policy-tool-source`）
- 前端验收：用户 / 角色管理页 `${EASYOPS_CMDB_FRONTEND_URL}/next/permission-center/user-management/user`、`…/role`；策略管理页地址待取证

## CMDB 采集任务调试

- 调试流程：`flows/debug-cmdb-collector.yaml`。
- 接口清单：`easyops-cmdb-collector-debug.yaml`。
- 创建任务响应 `data.id` 是 `_COLLECTOR_JOB.instanceId`；`scan-now` 返回的 `scanId` 才是历史详情查询 ID。
- 历史详情包含状态、错误和写回计数，不包含 process_sampler 原始 stdout/stderr；原始输出需到 Agent 侧日志查看。
- 创建 flow 内部是否预生成 Agent Job 尚缺运行环境 flow 本体，不能仅凭契约注册表确认。

## 采集、监控、巡检开发经验

所有相关脚本和套件开发必须遵守 `systems.yaml` 的 `platform_conventions.collection_preflight`：正式采集前做一次同协议、同认证、短超时且有限重试的只读检查；失败跳过本轮，保持各自输出协议，不制造健康结果。详细规则和验证要求以该平台公约为准。

## 资料地图（知识在哪，按需查）

| 文件 | 装什么 | 何时查 |
|---|---|---|
| **systems.yaml** | 4 系统接入：鉴权三件套（+ itsc 权限 for itsm）/ 端口 / org / user / capabilities | 「怎么连」「用哪个 org/user」|
| **objects.yaml** | 4 系统对象模型 + 副作用：cmdb(模型/实例) + autoops(工具/内置变量/工具包) + itsm(表单/版本/容器/控件/脚本/继承/条件显示 + 触发器/通知/SLA/值班组 + sso_provider 交付契约) + sys-setting(工作日历) | 「对象规则」「接口行为」|
| **entities.yaml** | 字段锚 + 转换：4 系统主键格式 + 跨实体/跨 system step 接力（含 work_calendar 24hex → sla） | 「字段格式」「编排接线」|
| **flows/*.yaml** | e2e 流程模板：cmdb(模型/实例/链路) + autoops(工具) + itsm(表单 build/add-version/delete/list + sso-adapter provider 交付 build-sso-provider) + 权限中心(自然语言配 ABAC 策略并导出 Excel configure-abac-policy) + 告警策略(自然语言 → 积木 → 预览 → 导入 configure-alert-policy) | 「规划挡 build/change」「直通挡 读/链路」|
| **easyops-{cmdb,autoops,itsm,sys-setting,user,secret-service,alert-service,event-center,permission}.yaml** | 各系统 api-cli 清单：命令树 + body schema（event-center 的每个操作要带 --giraffe-contract-name，值见其 --help） | 「实际调用」|
| **sdk/** | 编排侧 Python SDK（api-cli 缺口补丁）：`easyops_client.py`（自包含 py2/3，双模式 openapi AK/SK 签名 + 内网直连，补 multipart/binary 缺口）。【编排侧 tool_package 导入导出/openapi 用；非 agent 工具脚本依赖，属 platform_conventions 例外】| 「编排侧 tool_package 导入导出」「外网 AK/SK 调用」|
| formats/ | 跨部署复用的格式包：collector-kit（采集器插件 schema）+ sso-provider（sso-adapter 标准 provider 实物范本 oauth2/cas，交付新 provider 直接仿写）+ dashboard-kit（仪表盘配置结构、数据源 DSL 与返回形态、暗黑大屏配方、构件行为、表达式约束与自检——建盘先读这里，不翻现有仪表盘反推）+ alert-kit（告警策略积木的语法 / 字段 / 导入 alert-policy-pieces、规则与七类策略的结构与接口 alert-rule-template、模板变量 template-variables）| 「格式范本」「sso provider 实物」「建仪表盘」「暗黑大屏」「dashboard」「告警积木」「告警规则结构」|
| development/docs/common/ | 所有套件类型共享的开发、调试、打包、导入和版本维护知识；先读这里再读类型专属文档 | 「公共套件开发知识」「permission denied」「导入失败」 |
| development/docs/cmdb-kits/ | 仅 CMDB 采集套件的模型、采集任务、资源发现和验收知识 | 「CMDB 采集套件」 |
| development/docs/monitor-kits/ | 仅监控套件的指标、指标集、监控任务和激活验收知识 | 「监控套件」 |
| **hub/INDEX.yaml** | 平台商店商品索引（存量成品：套件包/脚本/模板，含版本演进 history） | 「有没有现成的 XX 套件/脚本」（开发前查重） |

## 快速调用

```bash
# 鉴权与环境配置：凭证在部署根 auth.d/<环境>/<用户>/（密钥，API_CLI_AUTH_D 指向；旧单环境布局平铺在 auth.d/ 顶层），
#   非密配置在 env.d/<环境>.env；都由 run.sh 按 API_CLI_ENV / API_CLI_USER 自动加载（scripts/run.sh env 核对当前是哪个）。
#   部署根默认 $PWD/.api-orchestrator；原 home 目录位置已废弃。
# 调用方零传输——无需手 export EASYOPS_*。
scripts/run.sh --spec platforms/demo/easyops-cmdb.yaml <resource> <verb> [args] --insecure   # 统一入口（自动检测环境）
```

- 鉴权/端口/org/user → 查 `systems.yaml` 的 `runtime:` 段
- 建模/属性/关系/约束/接口行为 → 查 `objects.yaml`
- 字段格式/编排接线 → 查 `entities.yaml`
- 端到端建/改/删模型 → 查 `flows/`

## 计数 / total

场景"有几个/多少" → `object_instance.search` 读 **stderr** 的 `_meta.total`（新版 binary）：

```bash
# objectId 速查 systems.yaml#easyops-cmdb.common_models（物理机=PHYSICAL_SERVER@ONEMODEL、主机=HOST）
scripts/run.sh --spec platforms/demo/easyops-cmdb.yaml object_instance search PHYSICAL_SERVER@ONEMODEL \
  --body '{"fields":["instanceId"],"page":1,"page_size":1,"ignore_missing_field_error":true}'
# stderr → {"_meta":{"total":N}}；stdout 是 NDJSON 实例（计数时 page_size:1，几乎不拉数据）
```

- 非空结果：stderr `_meta.total` = 总数。
- 空结果（0 条）：stderr 无 total、stdout 空 → **exit 0 即代表 0 条**（新版错误可读到 stderr 且 exit≠0）。
- 鉴权（cookie + org/user/endpoint）由 run.sh 从当前环境 / 用户的 `auth.d/<环境>/<用户>/` + `env.d/<环境>.env` 自动加载，无需 export；多环境 / 多用户的配法见 SKILL.md「多系统 / 多环境 / 多用户」。

## 三层体系（19 verb + 变更历史）

`object_model`（模型：list/detail/import/import_check/export/delete）· `object_attr`/`object_relation`（属性/关系细粒度 CRUD + `object_relation.related_key` 跨模型链路发现）· `object_instance`（实例：search/import/delete——CRUD 全走批量，import 是建+改的 upsert 统一入口）· `change_history`（变更历史：list）。命令树与 body schema 详见 `easyops-cmdb.yaml`。

## 多模型关系链路（related_key + search 协同）

跨模型沿链取字段/过滤（如 TESTWWH→HOST→服务集→系统）：
1. **发现链路**：`object_relation.related_key`（src, dst）→ 拿 `reverseQueryKey`（dst→src，喂 dst 模型 search）+ 从 `path[].relation_side_id` 拼正向键（src→dst，喂 src 模型 search）。
2. **穿越**：`object_instance.search` 用该键多层 jsonPath——`fields:["<key>.name"]` 取终端名，`query:{<key>.name:{$eq}}` 按终端名过滤。
   实测：HOST search `serviceSets.system.name` 取到系统名 `"Easyops"`。

沿关系链路取到末级对象（如按「部署主机.服务集.系统.负责人」找实例的负责人）：v3 search 的 `fields` 写点分路径 `host.serviceSets.system.owner.name`，一次取到末级的 instanceId 与 name；
每一段是本模型这一侧的边 ID，模型名称映射用新登记的 `object_name_map.list`。实测细节见 `objects.yaml#api_behavior.relation_path_owner_lookup`。

工具入参的默认值：执行表单直接填进输入框（多行文本也行），接口调用时入参缺失才由平台补、传空串不补——脚本里要自带同一份默认值兜底，见 `objects.yaml#api_behavior.tool_input_default`。
模型的直接子模型用新登记的 `object_model.children`（部署实例是抽象模型，子模型清单每个环境都不一样，运行时展开，见 `objects.yaml#api_behavior.model_children_group`）。

## cmdb-instance e2e 场景 → resource.verb 映射

| 场景 | 挡位 | 流程 |
|---|---|---|
| ① 新建 N 实例（含关联）| 规划 | `object_instance.import`（keys+datas，关系字段=Out.Id）→ flows/create-instances.yaml |
| ② 查某网段有几个实例 | 直通 | `object_instance.search`（query ip $like），读 `data.total` |
| ③ 给所有实例补属性 | 规划 | search 取列表 → import 定向改（keys=[instanceId]）→ flows/update-instances-batch.yaml |
| ④ 按 ip 范围删实例 | 规划 | search 取 instanceIds → `object_instance.delete`（分号串）→ flows/delete-instances-by-range.yaml |

实例列表页的链接可以带条件：`…/next/<模型ID>/list?relatedToMe=1&aq=<转义后的查询JSON>` 打开后直接显示当前登录用户自己相关的记录（给别人发「你需要处理的事项」时用）。实测与写法见 `objects.yaml#api_behavior.instance_list_url`。

## CMDB 变更历史（change_history，2026-12-24 接入）

实例的属性变化、新增、删除，以及关联关系的增减，每次都会记一条事件，前端页面是 `/next/cmdb-changelog`。
查「某模型在某段时间改过什么」用 `change_history.list`（`GET /change/history`，cmdb_service:8079）：

```bash
scripts/run.sh --spec $PLATFORMS_ROOT/easyops/easyops-cmdb.yaml change_history list \
  --system cmdb --with_children true --without_total false --target_category HOST \
  --field_id memo --start_time '2026-12-17 00:00:00' --end_time '2026-12-24 00:00:00' [--all]
# 流式 NDJSON，一行一个事件；总数在 stderr 的 _meta.total
```

三种变更的查法：

| 要查什么 | 参数 |
|---|---|
| 属性的值变化 | `target_category=<模型ID>` + `field_id=<属性ID>` |
| 关联关系的增加和删除 | `target_category=<模型ID>` + `field_id=<关系在本模型这一侧的边 ID>`（如 HOST 的 `serviceSets`） |
| 实例的新增、删除 | `target_category=<模型ID>` + `event=event.instance.create`（或 `.delete`），分两次查 |

- 🔴`system=cmdb`、`with_children`、`without_total` 必传：后两个不传直接 400「with_children不是bool」（校验器里 `ParseBool("")` 报错）。
  实例级明细在**子事件**里，所以要 `with_children=true`；顶层事件只是批量操作的汇总。
- 🔴`event` 只支持单值：逗号分隔多个事件名实测返回 0。`exclude_event`、`event_id`、`target_id` 的多值可用。
- 🔴同一个环境里同一次变更可能有多份记录：192.168.110.24 上历史写入器会重复处理（通常 5 份，间隔约 21 秒）。
  实例编辑、新增的多份共用 `event_id`，按 `event_id` 去重；**关系事件的多份连 `event_id` 都不同**，
  要按「同一对实例的同一种事件不会相邻发生两次」合并。172.30.0.90 上每个事件 1 份。
- 变更发生的时间取 `ext_info._ts`；事件上的 `ctime` 是历史落库的时间，.24 实测晚 51 分钟到 6.5 小时。
  例外：删除实例的事件里 `_ts` 是实例最后一次更新的时间，删除要取 `ctime`。
- `_agentStatus`：172.30.0.90 上只有 2026-04-28 / 29 手工编辑产生的 9 条，之后近 8 个月没有；192.168.110.24 近 400 天 0 条。
  推断自动刷新的 Agent 状态切换不进变更历史（未证实）。
- 详情页：`<前端地址>/next/cmdb-changelog/detail/<event_id>`。
- 🔴变更历史是「显式记日志 + 异步落库」：只有页面编辑、导入、按条件更新这些路径会记（upsert 不记）；改完约 100 秒后才查得到；
  模型或属性设了「不记变更历史」的不记；模型当月记录数超过阈值（默认 50 万）后整月不再记——大模型查不到、小模型查得到时先查这一条。
  细节见 `objects.yaml#cmdb_change_history`。

字段语义、全部参数与坑：`objects.yaml#cmdb_change_history`。基于它的成品：hub 的「实例变更记录扫描」工具
（按配置扫描属性变化、关联增删、实例新增删除，写入「变更记录」模型 `CHANGE_RECORD@ONEMODEL` 并通知负责人）。

## EasyOps AutoOps 工具管理（tool_service）
## EasyOps AutoOps 工具管理（tool_service）

三层体系 + 两配套层（16 verb）：`tool`（工具 CRUD：list/get/create/update/delete）· `tool_version`（list；新建版本走 tool.update）· `tool_lib`（库 create/update/delete）· `tool_execution`（run + get_result/get_table/get_status 轮询）· `tool_package`（export_check + export/import，后两者走 Python SDK）。
工具包格式（`.tar.gz` = dat/config/script/libs）+ 内置变量（`EASYOPS_*`，⚠️不存在 `__instance__`/`${cmdb.xxx}`）详见 `objects.yaml#autoops_tool.api_behavior`。Python SDK `sdk/easyops_client.py`（**自包含** py2/3，双模式 openapi AK/SK 签名 + 内网直连，补 api-cli multipart/binary 缺口）——【编排侧库，非 agent 工具脚本依赖，属 platform_conventions.code 例外】；agent 工具脚本须自包含调 cmdb（py2 stdlib）。

### autoops e2e 场景 → resource.verb 映射（6 场景全通，org 18832008，2026-08-10）

| 场景 | 挡位 | 流程 |
|---|---|---|
| ① ITSM 分类查 cmdb 工具 | 直通 | `tool.list`（category=ITSM, name=cmdb；前端 q=name 别名）→ flows/search-tool.yaml |
| ② 建 CMDB 清理脚本工具 | 规划（跨系统）| `tool.create`（脚本须【自包含】调 cmdb，py2 stdlib，不引用 sdk——见 platform_conventions）→ flows/build-cleanup-tool.yaml |
| ③ 加版本+强制删除入参 | 确认 | `tool.get` → **flat** body 改 inputs/content → `tool.update`（派生 development）→ version.list 复查 → flows/add-tool-version.yaml |
| ④ run_cmd 查主机内存 | 规划 | `tool.list` 找 run_cmd → `tool_execution.run`（inputs **map**，具体 vId）→ 轮询 get_table → flows/execute-run-cmd.yaml |
| ⑤ 导出工具 | 确认 | `tool_package.export_check` → `tool_package.export`（GET+versionId，走 SDK）→ flows/export-tool.yaml |
| ⑥ 删工具 | 确认 | `tool.delete`（软删；force/versionId 可选）→ flows/delete-tool.yaml |

⚠️ e2e 实测坑（详见 `systems.yaml#easyops-autoops.runtime.e2e_findings`）：① list NDJSON 流式（非 wrapper）；② update body flat（非 `{tool:{}}`，否则假成功）；③ run inputs 是 map（非数组）；④ run vId 对 development 工具用具体/$latest_development；⑤ update 响应只返 toolId（派生须 version.list 复查）；⑥ 直连后端 cookie 非必需（org+user 够）。

工具入参的说明在执行表单里是**输入框里的占位文字**：单行入参完整显示，多行入参（strings）的文本框默认只露出头两行（拉高后全部可见）——多行入参的说明要把最要紧的放在头两行，长篇说明另放进脚本开头的文档字符串（工具详情页 Script Info）。核对办法与实测尺寸见 `objects.yaml#api_behavior.tool_param_memo_placeholder`。从页面提交执行时入参的真实形态（多选实例是筛选表单、单选实例是实例 ID，平台解析后再注入脚本）见 `objects.yaml#api_behavior.tool_execute_form_request`。

## 数据来源

**cmdb**：契约 `data/api-doc/cmdb-object.json`（4 EAML，模型层）+ `cmdb-instance.json`（3 有效契约，实例层；剔除 csv/json/excel 文件上传噪声）+ 后端 `CMDB/cmdb_service`（object + instance(_extend)，补全端点并修正批量删路径笔误 `instance_batch`）。
**autoops**：契约 `data/api-doc/autoops-tool.json`（10 端点，压扁）+ 后端 `AutoOps/tool_service`（源码补全 list/delete/版本/执行/lib）。
**itsm**：契约 `data/api-doc/itsm-form.json`（8 EAML）+ 后端 `ITSM/flowable_service/form_schema_version`（12 路由，补 ListVersion/V2get/V2upd/Category）+ `internal/form/definition`（容器/控件/脚本权威结构体）。

---

## EasyOps ITSM（flowable_service）—— 表单 + 流程定义

**表单域**（8 verb）：`form`（list/save/delete）· `form_version`（list/get[V2]/update[V2]/delete/set_main）· `formDefinition`（版本内容 JSON 字符串 = []Container，非端点）。内容模型（5 容器 / 23 控件 / 5 生命周期脚本 / 条件显示 / 数据继承）详见 `objects.yaml#itsm_form_definition`。

**流程定义域**（11 verb）：`process_definition`（list/create/edit/delete）· `process_version`（list/get[V2]/create/edit/delete/set_main）· `process_form`（set 节点绑表单）。版本内容 = bpmnXML（标准 BPMN 2.0 XML + flowable:扩展）+ processSetting（节点配置 JSON）。内容模型（BPMN/节点配置/审批人体系/前后置脚本+orderInfo/表单决定流转/自动化节点）详见 `objects.yaml#itsm_process_bpmn` / `itsm_process_node_setting` / `itsm_process_form_flow`。
⚠️流程关键：建版本不部署 Flowable，须 set_main 才生效；表单决定流转用 `${pass==1}`+govaluate（后端求值），与表单 displayCondition `#{...}`（前端求值）不同套。

**知识库**（CMDB 模型，非 flowable_service）：知识 `_ITSC_KNOWLEDGE_BASE@EASYOPS` + 目录 `_ITSC_KNOWLEDGE_CATALOG@EASYOPS`，读写走 `easyops-cmdb` 的 `object_instance`。字段/检索范式/URL 映射见 `objects.yaml#itsm_knowledge_base`、`#itsm_knowledge_catalog`。🔴 前端详情 URL 的 id 段 = 业务属性 `id`（24hex），**不是** `instanceId`（13hex）；推荐/检索只取 `status=已发布`。

```bash
# 检索已发布知识（标题/标签子串匹配；CMDB $like 无分词，多关键词需拆词 $or）
scripts/run.sh --spec $PLATFORMS_ROOT/easyops/easyops-cmdb.yaml object_instance search \
  "_ITSC_KNOWLEDGE_BASE@EASYOPS" --body '{"fields":["id","name","tags","catalog","status"],"query":{"$and":[{"status":{"$eq":"已发布"}},{"$or":[{"name":{"$like":"网络"}},{"tags":{"$like":"网络"}}]}]},"page":1,"page_size":20}'
```

### itsm 表单 e2e 场景 → resource.verb 映射

| 场景 | 挡位 | 流程 |
|---|---|---|
| ① 看 easyops 建了哪些表单 | 直通 | `form.list` → flows/list-forms-and-versions.yaml |
| ② 看 test 有几个版本 | 直通 | `form.list` 找 formId → `form_version.list` 读 `data.total` |
| ③ 新建主机申请表单（多机/VM配置/物理机选实例）| 规划 | `form.save`（formDefinition 构造）→ flows/build-form.yaml |
| ④ 加版本+主机类型多选+条件显示 | 规划 | `form_version.get` → 改 → `form_version.update`（done 版派生新草稿）→ flows/add-version.yaml |
| ⑤ 删 test 表单 | 规划 | `form_version.delete` 清版本（末版本级联删 form）→ `form.delete` → flows/delete-form.yaml |

---

# 采集套件域（collector_plugin_service + collector_service）

> 原 collector deployment 于 2026-08-13 合并入 demo（同一套 EasyOps 系统，迁移场景）。
> 真调环境 172.30.0.90 / org 8888（collector 域已就绪；cmdb/autoops/itsm/sys-setting 暂在 .232 待迁）。

## 两个系统

- **collector_plugin_service:8151** —— 采集套件管理（CRUD/导入导出/指标导入）。spec: `easyops-collector-plugin.yaml`
- **collector_service:8125** —— 采集任务 CRUD、任务状态与指标元数据。启用、v2任务、立即同步与采集走HTTPS前端网关，见`systems.yaml`的`collector_service.runtime.gateway_monitor_lifecycle`。spec: `easyops-collector-service.yaml`

## 关键认知（collector 域）

1. **任务入口** —— 套件导入/升级走 `collector_plugin_service`；前端资源监控任务通过 `resource_monitor_job.create --endpoint frontend` 创建，先查重；legacy CRUD不能替代v2任务编排。
2. **激活机制** —— 启用走前端网关；资源计数不证明运行任务存在，任务创建、同步和实际采集分别验证。检查code、totalStatus和resources逐项结果，fail/wait不能判为完成。
3. **multipart 走 SDK** —— plugin_package.export/import/import_update 是 multipart/binary，api-cli 仅 --print-curl，真调走 curl -F / Python SDK。
4. **list 计数坑** —— plugin.list 的 total 在 data.total（body内），非 stderr _meta.total。
5. **采集脚本 py2.7** —— print 语句/requests/subprocess 无 timeout（详见 formats/collector-kit/sampler-types.yaml）。
6. **两种 samplerType** —— metric_sampler 输出 [{dims,vals}]（监控）/ process_sampler 输出 GATHERING DATA 标记（CMDB采集，解析在 agent 端，proxy 纯转发）。
7. **$.attr 取参** —— `$.` 开头配 paramType=cmdb，取值对象=采集目标实例（详见 formats/collector-kit/param-mechanism.yaml）。

## 套件开发能力（formats/collector-kit/）

跨部署复用的套件包格式知识（在 `formats/collector-kit/`）：plugin-yaml-schema / sampler-types / param-mechanism / package-format。
公共套件导入与打包排障：`development/docs/common/套件开发_导入权限与打包规范.md`；公共知识索引：`development/docs/common/README.md`。
e2e 流程：`flows/develop-and-import-kit.yaml` / `upgrade-plugin.yaml` / `delete-plugin.yaml`。

## CMDB 采集套件前端验收

- 任务列表：`${EASYOPS_CMDB_FRONTEND_URL}/next/auto-discovery/task-manager/list`
- 任务详情：`${EASYOPS_CMDB_FRONTEND_URL}/next/auto-discovery/task-manager/detail/{jobId}`
- 采集历史：`${EASYOPS_CMDB_FRONTEND_URL}/next/auto-discovery/task-history/detail/{scanId}`
- 已验证任务详情：`https://192.168.110.24/next/auto-discovery/task-manager/detail/65ef01175dd79`
- 已验证采集历史：`https://192.168.110.24/next/auto-discovery/task-history/detail/000001a18523320d4f9b91a8fdfdb150`

任务列表不可见的排查重点：必须使用 `CreateResourceDiscoveryJob` 前端编排接口创建，不能用
`collector_service` 旧版直连接口代替。前端创建的 `_COLLECTOR_JOB` 通常包含
`enableAgentJob`、`autoInstallPlugin`、`samplerType`、`params`、`effectiveTime`、`collectAgent`
等关联字段；旧版直连可能只写入基础任务字段，导致单实例查询能看到、前端列表却不显示。

## e2e 真调状态（2026-08-13）

- ✅ collector_plugin_service:8151 完整验证（import/export/import_update/delete/metricbeat_list）—— 真调结论已回流各 runtime/api_behavior 字段
- ⚠️后端直连失败不证明网关能力不存在；使用完整合约路径与`--endpoint frontend`。
- e2e 测试套件A『主机端口可达性监控套件』instanceId=658e73a176ad1 已导入保留（供后续 activate 验证）
- 待解 gap：采集脚本在现网 agent 上的实际执行链路（需 agent 侧日志）；API 契约以源码注册路由为准。

---

# 巡检域（inspection:8103，v1 体系）

> 2026-08-13 接入。实测定调：.90 平台用 **v1 体系**（INSPECTION_INFO 20 套件）；v2（INSP_SUITE 0 套件）仅兼容索引。

## 巡检套件 = 4 对象组装（区别于采集套件单模型）

```
巡检套件（pluginId 串联）
├── INSPECTION_INFO          元信息（id=pluginId/objectId/keys/method）
├── INSPECTION_COLLECTOR     脚本（py2 + args 含 password 类型）
├── INSPECTION_METRIC_GROUP  指标组（vals + conditions 阈值，平台判分）
└── INSPECTION_REPORT_TEMPLATE 报告模板（可选）
```

## 关键认知

1. **包格式 tar.gz**（5 文件：info.yaml/metrics.yaml/collectors/script.py[内容是YAML!]/reports_temp/detail.yaml/models.json）——详见 formats/inspection-kit/suite-package.yaml
2. **脚本协议不同**：参数注入脚本头（非环境变量）；必须输出 INSTANCE ID + start/end 两组标记——详见 formats/inspection-kit/script-protocol.yaml
3. **阈值平台判**：脚本只出原始值，按 conditions 的 comparator/level（0/5/10→80/50/20分）判分——详见 formats/inspection-kit/metric-threshold.yaml
4. **args 密码规范**：password 类型（手填也要 password 禁 text 明文）——详见 formats/inspection-kit/args-design.yaml
5. **导入不幂等**：重复 pluginId 直接报错（先删旧或改 id）
6. **category 两级点分**：指标组分类必须正好 1 个点（如 整体状态.连接数）
7. **无内置 cron**：任务定时委托外部 scheduler（once 绝对时间 / crontab cron 表达式）

## e2e 链路

```
CMDB 确认模型 → 开发套件包(tar.gz) → import → 建4对象 → insp_task.create(建任务)
→ 调度执行产生 jobId → insp_history.list/get(评分/异常) → export_excel/word(报告)
```

# Dashboard 域（cmdb:_DASHBOARD + collector_service:metric + data_exchange，2026-08-14 二次接入；2026-12-18 按源码与真实页面实测补充）

> 仪表盘 = CMDB _DASHBOARD 实例。CRUD 走 easyops-cmdb.yaml#dashboard（create/update 镜像前端 v2
> 保存行为——⚠️非 import upsert，前次接入的误判已纠正）；指标元数据查 collector_service
> collector_metric（tags-list 是空桩勿用）；数据试查 data_exchange olap_metric。
> 建盘先读 `formats/dashboard-kit/` 的五份文件，不要翻现有仪表盘反推。

## 关键认知

1. **CRUD 端点**：create=POST /v2/object/_DASHBOARD/instance / update=PUT .../instance/:id（全量覆盖！先 search 取现配）/ delete=DELETE /object/.../instance/:id
2. **配置三件套**：panels（brickConf 须 JSON.stringify 字符串）+ context（8 种内置数据源类型，不只监控）+ variables（QUERY.{id} 引用，级联靠 selectorQuery 内表达式）
3. **指标查证链**：collector_metric.list（objectId 过滤）→ olap_metric.query_v3 试查活性（空=勿建图）——指标名错图表静默空白，后端不报错
4. **数据源 8 种**：cmdb-list/detail/count/count-multi/group（CMDB 系）+ cmdb-olap（监控指标）+ cmdb-columndb（历史数据统计，18 张 @EASYOPS 历史表）+ http/static
5. **前端渲染 ≠ API 200**：brickConf/context 是前端解释型内容。落库后先读回比对 + 无头浏览器自检（`development/scripts/tools/eo_page_probe.js`：截图、数据源请求、控制台报错），再请用户开 URL 验收
6. **暗黑 = bigScreen**：`template=bigScreen` 强制 dark-v2 主题；画布 1920×1080 按容器宽度等比缩放；页面默认不自动刷新
7. **不靠猜**：构件参数查 `formats/dashboard-kit/bricks-behavior.yaml`（没收录的用 `eo_brick_props.py` 读构件源码）；表达式建盘前先过 `dashboard_expr_check.js`

## 资料地图

- 配置结构/构件选型/变量 → `formats/dashboard-kit/dashboard-config.yaml`
- 数据源类型/args DSL/返回形态/指标查证 → `formats/dashboard-kit/providers-context.yaml`
- 暗黑大屏配方（主题/画布缩放/刷新/默认样式/配色/布局度量）→ `formats/dashboard-kit/bigscreen.yaml`
- 构件参数与渲染行为 → `formats/dashboard-kit/bricks-behavior.yaml`
- 表达式引擎约束、本地预验证、真实页面自检 → `formats/dashboard-kit/expression-and-verify.yaml`
- 建盘流程（含数据摸底、预验证、自检）→ `flows/build-dashboard.yaml`
- 对象结构/副作用 → `objects.yaml#dashboard_instance` `#dashboard_metric_query` `#collector_metric`
- 工具 → `development/scripts/tools/`：dashboard_expr_check.js、eo_page_probe.js、eo_brick_props.py、model_field_stats.py
- 完整样例 → `development/dashboards/zombie-host-dashboard/`（成品 `hub/other/仪表盘_僵尸主机监控_1.0.0.zip`）

## e2e 链路

```
object_model.list(查证objectId) → [按属性判定类：实例字段填写率摸底] → collector_metric.list(查证指标名) → olap_metric.query_v3(试查活性)
→ 组装配置(context+variables+panels) → 本地预验证表达式 → dashboard.create
→ 读回比对 + 无头浏览器自检 → 用户验收 → update 迭代 → delete 清理
```

# AutoOps 流程库（flow_basic / flow_execute）

- API 清单：`easyops-autoops.yaml` 的 `flow`、`flow_execution`、`flow_package` 资源；导出/导入使用 V2 接口；**改节点（stepList）用 `flow.update`（PUT /flows/{flowId}，创建新版本，body 平铺）**，`flow.update_meta` 才是 V2 的元信息接口（两个不同端点）。
- 对象与副作用：`objects.yaml#autoops_flow`、`objects.yaml#autoops_flow_execution`。
- 包格式与兼容性：`formats/flow-kit/package-format.yaml`。
- 24 环境包预处理：`formats/flow-kit/normalize_flow_package.py`；V2 导入链为 `flow_package.import_check` → 人工确认 `flows/tools` → `flow_package.import_v2`。
- JDK 场景模板：`flows/build-jdk-install-flow.yaml`。
- 🔴写任何 agent 工具脚本：失败时原因要进 summary 与报告的第一行，并把完整报告写进执行日志（平台执行详情主要展示脚本输出）→ objects.yaml 顶层 `api_behavior.tool_failure_output_visibility`。
- 排查「执行失败」：流程触发的执行不进工具执行历史；到目标主机看任务痕迹还原入参与输出 → `systems.yaml#easyops-autoops.runtime.execution_history` / `agent_task_traces`。装了 agent 的主机约 451 台 → `agent_inventory`。
- 主机密码修改（成品，工具包）：交付物是可直接导入工具库的 `hub/tools/工具包_主机密码修改_1.0.5.tool.tar.gz`（索引 `host-password-change-tool`；导出脚本 `development/scripts/tools/build_host_password_change_tool_package.py`，导入说明源文件 `host_password_change.导入说明.md`）。**流程不作为交付物**（2026-12-08 用户决定只交付工具；24 环境上仍留有该流程，建法与验证记录在 `flows/build-host-password-change-flow.yaml`）。Linux 已真机验证（含前置检查失败时的输出），Windows 未真机验证。
  🔴多台主机不要同时执行（并发写回同一条密钥会互相覆盖，可能丢密码），修复方案待定——见 `objects.yaml#secret_kv.api_behavior.concurrent_write_lost_update`。
- 🔴建任何工具流程前先读流程输入对接规则（aliasName 必填、@agents 型工具的输入名、默认值继承、两种失败形态）→ `objects.yaml#autoops_flow.api_behavior.flow_input_mapping` / `exec_failure_shapes`；执行前查 agent 是否在线 → `systems.yaml#easyops-autoops.runtime.agent_status_check`。

### 文件包分发能力

- API 清单：`easyops-artifact.yaml`、`easyops-easyflow.yaml`
- 端到端流程：`flows/file-distribution.yaml`
- 文件包类型固定为 `4`；工作区上传使用 multipart，提交版本后再查询版本列表。
- 文件分发使用 `easyflow.deploy.create`，必须用 `easyflow.deploy.get` 查询最终结果。
- 目标目录必须是专用、可清空目录；不得使用系统目录或已有业务目录。
- 完成后必须输出前端验收 URL：文件包版本 `/next/file-distrubute/file-pkg/<packageId>/version/<versionId>/file-tree?path=%2F`；部署任务 `/next/file-distrubute/task/<taskId>?type=fileDelivery&event=deploy`。

### 24 环境实测（2026-10-21）

- 网关 `/next/api/gateway/...` 当前 cookie 返回 `ERR_UNAUTHENTICATED`；artifact/EasyFlow 编排改走后端直连。
- artifact 直连：`${EASYOPS_ARTIFACT_BACKEND_URL}`，`Host: admin.easyops.local`，`org/user` 必填。
- EasyFlow 直连：`${EASYOPS_EASYFLOW_BACKEND_URL}`，`Host: admin.easyops.local`，`org/user` 必填。
- `artifact.package.search(type=4)` 实测返回现有文件包；`type=4,cId=1` 创建文件包成功。
- `workspace.init → upload multipart(file,path) → commit(env_type=1)` 成功创建 v1/v2。
- `version_delete(versionIds=<v1>,deleteFile=true)` 成功，版本列表只剩 v2。
- `deploy.create` 文件包请求必须使用 `packageList[].type="4"`，目标 `targetList[].targetId` 使用主机 `_uuid`，不能使用 CMDB `instanceId`。
- `deploy.get` 最终成功判定：任务 `status=ok` 且目标 `code=0`、包级 `code=0`。
- 本次受控目录：`/opt/knodo-file-distribution-20261021-01`；任务成功：`202610_task18e0946e78a61d8d21b7`。

## 交换机监控更新（2026-11-09）

通用交换机监控 1.1.9：保留 `$.ip`，空/null SNMP 端口默认 161；已同步配置环境并回流 Hub。光纤交换机监控 1.0.17 已修复并同步配置环境与 Hub，24项离线回归通过；未激活或启动采集任务，不能据此认定CSV设备恢复。光交修复验收见 `development/docs/monitor-kits/光纤交换机监控修复验收_2026-11-09.md`。证据、适用环境和未验收边界见 `development/docs/monitor-kits/交换机与光纤交换机监控_2026-11-09.md`，成品见 `hub/INDEX.yaml`。

## 网络设备监控对齐 Zabbix（2026-12-11）

路由器监控 1.4.0、光纤交换机监控 1.0.18、通用交换机监控 1.2.0：只补 Zabbix 有、hub 缺的监控项和告警，OID 复用 Zabbix 现网模板，已有的指标和阈值不动；阈值取华为/Brocade 口径。光纤交换机监控修正了 Brocade 传感器表三列列号，传感器状态告警改为「=2 严重、≠4 提示」。三套件已在配置环境 192.168.110.24 升级并回读（instanceId 不变），未激活、未改任务、未真机采集。改动、取舍、同名别名避让和踩坑见 `development/docs/monitor-kits/网络设备监控对齐Zabbix_2026-12-11.md`，成品见 `hub/INDEX.yaml`。上一节是 1.1.9 / 1.0.17 的历史。

### 端口状态告警改为变化才报（2026-12-14）

版本：通用交换机监控 1.2.2、光纤交换机监控 1.0.20、路由器监控 1.4.1（12-15 路由器 1.4.2、光纤交换机 1.0.21 又各加了状态文本指标，见下一节）。端口状态告警三个套件一律改成 diff——套件采全部接口，按状态判断会让没连线的端口从启用告警起一直告警（现网导出里 76 台交换机 5527 条）。同一天还修了导出里的两类占位值误报：温度 65535（无传感器占位值，通用交换机套件各品牌分支都在采集侧过滤）、link 非 up 端口的光功率与双工读数（模块无光时的底数，三个套件都改成只对 link up 的端口取值）。「只监控 CMDB 标记端口」的方案已放弃：平台没有把端口列表一次交给脚本型套件的形态。12-14 之后的版本都未导入配置环境、未在 metricbeat 和真机上验证；配置环境里仍是 1.2.0 / 1.0.18 / 1.4.0。告警条件自 1.2.1 / 1.0.19 / 1.4.0 起没有变化，还没导入「变化才报」模板的环境要重新导入才更新。细节见 `development/docs/monitor-kits/网络设备监控_端口状态告警改diff与现网告警分析_2026-12-14.md`。

### 端口状态拆成状态码与实际状态（2026-12-15）

当时版本：通用交换机监控 1.2.2、光纤交换机监控 1.0.21、路由器监控 1.4.2（当前版本见下面的 12-16 一节）。端口运行状态拆成两个指标：状态码是原有的数值指标，告警条件继续配在它上面；「端口实际状态」是文本指标（`dataType=string`），取值用 MIB 的枚举名（路由器 up / down / testing …；光纤交换机 Brocade 为 online / offline / testing / faulty / unknown），与状态码按端口同行输出。光纤交换机的 IF-MIB 接口同样加了「接口实际状态」。平台支持文本指标：配置环境里 55 个脚本型套件共 140 个文本原始指标，Hub 里存储设备SNMP监控等 6 个套件也在输出文本。通用交换机没做：它是 metricbeat 型，没有把数值映射成文本的处理器（只有 calculate / rate / format），改由下节的 Python 实现版承担。两个新版本未导入配置环境、未真机采集，文本值在平台上的存储和展示没有实测。告警条件不变。细节见 `development/docs/monitor-kits/网络设备监控_端口状态拆成状态码与实际状态_2026-12-15.md`。

### 交换机监控（Python 实现）（2026-12-15）

新套件「交换机监控」0.1.0（simple-script，`SWITCH@ONEMODEL`），是 metricbeat 型「通用交换机监控」的另一个版本。34 个别名指标与其同名同定义（别名指标按「名称 + 模型」全局存储，导入是覆盖式的；另起一套名字会让告警规则和仪表盘全部重做），另有端口link实际状态（`snmp.netware.device_ifoperstate`，文本）和 SNMP可达（`snmp_available`）。品牌 Cisco / H3C / 华为 / VRP / 锐捷 / 神州数码 / Gigamon，以设备 sysDescr 为准判断。包里不带告警规则（告警规则是模型级的，已有的通用交换机监控规则直接适用）、不带 `SWITCH@ONEMODEL.json`（包里带模型文件导入时会覆盖目标环境的模型）。同一台设备只能由两个交换机套件中的一个采集。未导入、未激活、未真机采集。细节见 `development/docs/monitor-kits/交换机监控_Python实现_2026-12-15.md`。

### 告警规则：一条规则多组条件策略（2026-12-16）

当前 Hub 版本：通用交换机监控 1.2.6、光纤交换机监控 1.0.24、路由器监控 1.4.7，交换机监控（Python 实现）0.1.7（2026-12-24 通用交换机、路由器、交换机监控把维度显示名改成中文并各升一个版本，见下文「指标、维度别名的显示名用中文」）。用户要求告警条件配置两个：一个「或」，常规阈值，不包括端口状态；一个「且」，端口状态码突增突降 且 状态不等于正常。路由器、光纤交换机、交换机监控（Python 实现）的告警都是一条规则、多组条件策略，每个套件一个多行模板：常规阈值（条件关系 `or`，去掉端口状态条件，其余条件不变：交换机 16 条、路由器 17 条、光纤交换机 19 条）和端口状态（条件关系 `and`：状态码指标发生变化（`diff`）且 实际状态指标（文本）`unequal` 正常值 up，连续 1 点触发、不自动恢复；光纤交换机的 FC 端口和 IF-MIB 接口各一组，FC 端口的正常值是 online）。效果是只在端口变成非正常状态时报——一直 down 的端口不报，恢复 up 也不报。两个条件必须落在两个指标上：平台的「且」条件组对同一个指标只保留一个条件（用户在平台上实证）。交换机模型的告警规则由 Python 实现的「交换机监控」交付（1.2.3、1.2.4 曾挂在 metricbeat 型通用交换机监控名下，模板引用了它没有的「端口link实际状态」指标，2026-12-16 改挂）；用 metricbeat 版采集的交换机端口状态那组条件不会触发。**2026-12-16 三个套件已按用户指令导入配置环境 192.168.110.24 并激活**：平台把包内规则原样存下（重新导出后与上传包逐项一致），平台生成的告警规则默认未启用，没有新建采集任务。**没有实测**：「且」条件的实际触发与恢复行为、多行模板的 Excel 导入；「且」条件不生效则端口状态告警会缺失。生产环境未导入。细节见 `development/docs/monitor-kits/告警规则拆分_常规阈值与端口状态_2026-12-16.md`。**2026-12-31 起告警规则模板 xlsx 退役**：告警内容改为积木 `hub/alert-policy/conditions/` 下的「告警条件_<套件名>.txt」（有构建脚本的套件由构建脚本生成），用导入工具粘贴导入后绑定到规则——见上面「告警策略积木与事件中心接口」一节；这里的「多行模板」是当时的做法。

### 光功率状态（接收、发送各一个）：路由器 1.4.6、交换机监控 0.1.5、光纤交换机监控 1.0.24（2026-12-18）

用户先要求加一个字符串类型的光功率状态指标、从实际光功率计算、按最佳实践分几个状态，路由器监控也加上；随后要求「数值和状态都要分接收、发送，把几个套件都处理下」。数值指标本来就分接收、发送，没有改；状态改成接收、发送各一个文本指标，各由同一行的光功率算出、互不影响（交换机 `snmp.netware.device_ifrxpower_state` / `device_iftxpower_state`，路由器 `m_port_rxpower_state` / `m_port_txpower_state`，光纤交换机 `m_sfp_rxpower_state` / `m_sfp_txpower_state`）。档位 normal / low_warning / low_alarm / high_warning / high_alarm。门限是通用值，分两组：以太网口（交换机、路由器）低于 -15 过低、-15 到 -12 偏低、-12 到 +3 正常、+3 到 +5 偏高、高于 +5 过高；光纤通道口（光纤交换机）偏低线取 -10、过底线取 -15，与该套件原有的「SFP 接收光功率」告警条件对齐，高侧相同。交换机、路由器只对 link up 的端口输出；光纤交换机只对在线端口输出，且只在 Brocade 分支算状态（Cisco MDS 分支光功率的单位没有验证）。门限与说明的参考定义在 `development/scripts/optical_state.py`（`THRESHOLDS`、`FC_THRESHOLDS`、`description()`），三个构建脚本从它生成别名说明。路由器监控同时让按端口实体编号的光功率表经实体名对应到接口、华为表里 -1 的读数不输出。合在一起的旧指标（交换机 0.1.4 `device_ifpower_state`、路由器 1.4.5 `m_port_power_state`）没有部署过，已替换。告警规则、仪表盘没有改。三个新版本都没有导入配置环境。细节见 `development/docs/monitor-kits/网络设备监控_端口光功率状态_2026-12-17.md`。

### 采集慢与 run timeout：交换机监控 0.1.6（2026-12-21）

用户反馈「交换机采集很多 run timeout」，并在执行节点用 0.1.5 对 H3C S10506（Comware 7）跑了一次 DEBUG：一次采集 172.7 秒，32 条 SNMP 命令里 18 条的耗时是 6 秒的整数倍多——逐行 snmpwalk 一次采集约 4,200 次请求，设备忙不过来或丢包，每丢一个请求要等满 6 秒才重传（同一脚本在华为 S5755-H 上 15 秒）；这台设备上 Zabbix 还有 1,252 个监控项在逐项取值。0.1.6 把 v2c / v3 的遍历改成 `snmpbulkwalk -Cr10`（请求数约十分之一，超时仍是 6 秒；命令不存在、报错或超时、设备不支持 GetBulk 时自动改用 snmpwalk），DEBUG 里加了请求数与按耗时估算的超时重传次数（等待明显时诊断里有 `SNMP_RETRANSMIT`），并修了两处：H3C 光功率的占位值 2147483647 被当成 21474836.47 dBm；每台 H3C 都会报的 METRICS_MISSING（新旧两组 OID 改为二选一）。指标定义、告警规则没有变。只用回放和真机应答离线验证过，没有导入配置环境。`run timeout` 是 agent 按采集任务的超时时间杀掉脚本（`collector/easyops.go`）；任务超时建议不小于 300 秒、采集间隔不小于 5 分钟，同一台设备不要被多个任务或系统重复采集。规则文本在 `formats/collector-kit/sampler-types.yaml` 的 `snmp_walk_rules`，细节见 `development/docs/monitor-kits/交换机监控_Python实现_2026-12-15.md`「采集慢与 run timeout」。

### 网关同步与立即采集（2026-11-11）

用户已确认Ping任务立即同步与采集成功；接口已录入`easyops-collector-service.yaml`，流程见`flows/activate-and-test-monitor-kit.yaml`。
证据边界与请求示例见[监控套件网关启用与立即采集](development/docs/monitor-kits/监控套件网关启用与立即采集_2026-11-11.md)。不保存抓包Cookie，不把用户验收扩写为已获取五项时序值。

## 应用服务端口拨测：端口状态指标（2026-12-18）

现网「应用服务端口拨测」1.0.0（`SERVICE@ONEMODEL`，TCP 连接 `$.ip:$.port`）的「拨测响应信息」只有 success / fail：带超时的 `connect_ex` 超时后不抛异常而是返回错误码，timeout 分支走不到。按用户要求（加一个 string 类型的端口状态指标，方便判断不通的原因）在 1.0.0 导出包上做成 1.1.0：新增文本指标 `socket_port_state`「端口状态」，与原有的 `socket_detect_code` 同行输出，取值 正常 / 连接超时 / 连接被拒绝 / 主机不可达 / 网络不可达 / 连接被重置 / 域名解析失败 / 参数错误，未归类记 `其他错误(<码>)`；超时现在报 `timeout`；参数错误改为输出状态是「参数错误」的数据点，不再崩溃。原有三个指标、参数、仪表盘不变；入库包去掉了导出包里的 `SERVICE@ONEMODEL.json`。37 项离线回归通过（含真实 Python 2.7 回放）；成功、被拒绝、超时、解析失败、参数错误、IPv6 地址与主机名拨测在沙箱里用 CPython 3.11.2 与 PyPy 2.7.18 真实跑通，主机不可达 / 网络不可达 / 连接被重置只有桩覆盖。未导入配置环境，未在平台上查看文本值，没有配套告警规则。细节见 `development/docs/monitor-kits/应用服务端口拨测_端口状态指标_2026-12-18.md`。 1.1.1（2026-12-24）只把维度显示名改成中文（`socket_addr`→拨测地址），见下文「指标、维度别名的显示名用中文」。

## SVC 监控：存储池实际状态指标（2026-12-24）

Hub 里的「SVC监控套件」1.0.11 升级到 1.0.12（`STORAGE@ONEMODEL`，脚本型，SSH / REST 双通道）。存储池状态（`m_svc_pool_status`）是数值，`online` 记 1，`degraded` 和 `offline` 都是 0；按用户要求新增文本指标 `m_svc_pool_state`「存储池实际状态」，与状态码同行输出，取设备 `lsmdiskgrp` 返回的原文 online / degraded / offline，状态缺失记 unknown。依据是 IBM CLI 手册（4.1.0 版写明取值 online、degraded、offline；6.4.0 版的定义是池内优先级最高的 MDisk 状态，示例输出里有 degraded）。原有 31 个指标、告警规则、告警规则模板不变。打包按公共规范整理（`.py` 与 `.orig` 相同、默认 ASCII 转义、ZIP 根目录条目）。34 项离线回归通过（Python 3 与真实 Python 2.7）；`validate_monitor_kit.py` 仍报 1 项 1.0.11 就有的问题——告警规则 23 条条件里 12 条引用了套件没有的指标，没有处理。配置环境里没有导入过这个套件，本次也没有导入，未真机采集。细节见 `development/docs/monitor-kits/SVC监控_存储池实际状态指标_2026-12-24.md`。 1.0.13（同日）把别名指标的维度显示名改成中文（`ip`、`node_name`、`pool_name`、`port_name`），见下文「指标、维度别名的显示名用中文」。 1.0.14（2026-12-25）按用户要求清掉了这 12 条告警条件（包内规则与 xlsx 模板同步，模板改名为 `SVC监控_告警规则模板_1.0.14.xlsx`；该 xlsx 已随 2026-12-31 告警模板退役删除，告警内容见 `hub/alert-policy/conditions/` 下该套件的积木文件），校验器对它完全通过。

## 指标、维度别名的显示名用中文（2026-12-24）

用户立规：别名指标的显示名、维度的显示名都必须是中文（不能留空或写字段名），并要求把所有监控套件统一处理、把规定写进开发知识。hub 的 20 个监控套件包里有 13 个包的维度显示名不是中文（涉及 12 个套件，IBM MQ 当时两个版本并存），这次全部翻译并各升一个版本：存储设备SNMP 0.1.11、操作系统SNMP 0.1.14、物理服务器SNMP 0.1.14、主机部署实例 0.1.24、物理服务器IPMI 0.1.5、Oracle 0.1.6、路由器 1.4.7、交换机监控 0.1.7、通用交换机 1.2.6、应用服务端口拨测 1.1.1、SVC 1.0.13、IBM MQ 0.4.19（在未合并分支的 0.4.18 基础上）。译名登记在 `development/scripts/dim_display_names.py` 一处（按维度名查，各套件共用）；`translate_dim_display_names.py` 提供 check / apply / set-version / rezip / repack；`validate_monitor_kit.py` 阻断显示名不是中文的包（专有名词白名单只有「Domain ID」）。采集逻辑、指标、告警规则不变，各套件回归通过（含真实 Python 2.7）。未导入任何环境，未真机采集。规定在 `development/docs/monitor-kits/README.md` 开头一节，细节见 `development/docs/monitor-kits/指标与维度显示名用中文_2026-12-24.md`。
