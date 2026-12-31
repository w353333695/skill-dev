# hub/alert-policy：告警策略积木（导入说明）

告警规则模板 xlsx（`hub/monitor-kits/<套件>_告警规则模板_<版本>.xlsx`，在事件中心用 Excel 导入）已于 2026-12-31 退役。
告警内容改成「告警策略积木」放在本目录：积木是平台上可以独立存在、可以被告警规则反复绑定的策略实例，
由导入工具导到平台上，再由人在「告警规则」编辑页绑定到规则。套件包里不再放 `alertRule/`（hub 里的 19 个成品包 2026-12-31 已全部重打，都不带）。

字段怎么写、各类型能写哪些键、导入工具的行为与退出码，以 `formats/alert-kit/alert-policy-pieces.yaml` 为准，这里不重复。
本文讲：目录与命名、怎么找、怎么导入、怎么组合、新套件怎么加、积木怎么生成与分段、哪些没验证、在 232 上的验证记录。

## 一、目录与命名

| 子目录 | 放什么 | 级别 | 文件名 | 一个文件几段 |
|---|---|---|---|---|
| `targets/` | 监控目标（哪些资源参与告警） | 模型级，跟着资源模型走 | `监控目标_<模型ID>.txt` | 可以有几段 |
| `notify/` | 通知策略与通知组 | 模型级 | `通知策略_<模型ID>.txt` | 通知组与通知策略放在一起 |
| `conditions/` | 告警条件（阈值 / 且条件、事件信息模板、处理建议） | 套件级，引用的是该套件输出的指标 | `告警条件_<套件名>.txt` | 该套件的全部告警条件积木 |
| `enrich/` | 指标丰富（告警时带出同一资源的其它指标） | 套件级 | `指标丰富_<套件名>.txt` | 有才建 |
| `enrich/` | 资源信息丰富（告警带出 CMDB 属性与关系） | 模型级 | `资源信息丰富_<模型ID>.txt` | 有才建 |
| `rules/` | 告警规则：一段 `type: rule` 的积木，按名称引用上面的积木，组合成一条规则 | 模型级 | `告警规则_<规则名>.txt` | 一个规则一段；每个有套件级告警条件的模型一段（`write-rules` 生成），手写的规则积木也放这里 |

- 「套件名」取自平台内置插件时就是插件名（如主机默认采集任务的插件 `System`，文件 `conditions/告警条件_System.txt`）。
- 「模型 ID」是资源模型的 objectId（如 `HOST`、`STORAGE@ONEMODEL`）；「套件名」是套件 plugin.yaml 的 name（如 `路由器监控`、`存储设备SNMP监控-存储模型`）。
- 为什么要分模型级与套件级：监控目标、通知策略对一个模型是通用的，跟哪个套件采集无关；告警条件、指标丰富引用的是某个套件输出的指标——
  同一个模型可能有多个套件（metricbeat 型「通用交换机监控」与 Python 型「交换机监控」都在 `SWITCH@ONEMODEL` 上），不按套件分开就分不清一条条件能不能用。
- 积木名（`name`）在同一模型内不能重复（平台按「模型 + 名称」查重），并且在「绑定已有策略」的下拉框里直接显示：套件级 `<套件名>-<问题类型>`（如 `路由器监控-可用性`、`路由器监控-端口状态`；怎么分段见「六」），
  模型级 `<模型中文名>-<范围>`（如 `主机-agent状态正常`、`主机-通知系统运维负责人`，通知组 `主机负责人`）。名称不超过 36 个字符（页面表单的上限）。
- 每段积木可以带 `kit`（套件名）与 `kit_version`，只作标记、不写进平台；文件开头用 `#` 注释写明来源、导入与组合步骤、该套件要注意的事；
  每段积木以「`#==== 类型：名称`」的块头开头（只是给人读的标题，导入工具报错时用它指出是哪一段）。
- 通知组的名称在整个平台上不能重复（不同模型下同名也报「名称不能重复」，232 实测）：名称要带模型名。

## 二、怎么找某个模型的积木

1. 按模型找：`ls hub/alert-policy/targets/监控目标_<模型ID>.txt`、`notify/通知策略_<模型ID>.txt`；该模型下各套件的条件文件在文末清单的「模型」列里查。
2. 列出全部积木（文件、类型、名称、模型）：`python3 development/scripts/alert_pieces.py list`；看一个文件里的积木清单：`python3 development/scripts/alert_pieces.py show <文件>`；
   按模型归并的清单（就是文末那张表）：`python3 development/scripts/alert_pieces.py table`。
3. 积木引用的指标必须由该模型上的某个套件输出（套件已导入并激活）：指标不存在时条件不会触发。拿不准时对照套件包里的 `alias_metric.json`，
   各套件的积木都已逐个核对过：构建脚本生成的在构建时核对，迁移脚本生成的用 `python3 development/scripts/migrate_alert_xlsx_to_pieces.py check` 重算；2026-12-31 还把 19 个成品包声明的别名指标定义与 232 的指标目录逐项比对过（见「九」）。

## 三、怎么导入

### 3.1 页面上粘贴（推荐）

1. AutoOps 工具管理 → 导入工具包 `hub/tools/工具_告警策略积木导入_<版本>.tool.tar.gz`（源码 `hub/scripts/EasyOps开发脚本合集/tools/alert_policy_tool.py`）。
2. 执行表单里填三项：操作类型、积木文本、内容不同时是否更新。积木文本直接把 `.txt` 文件全文粘贴进去（开头的 `#` 注释行是注释，不用删；可以一次粘多个文件的内容，段与段之间有 `---` 即可）。
3. 操作类型先选「预览」：不写任何数据，列出每个积木会「新建 / 不变 / 更新 / 保持现状」和具体差异；文本有错时退出码 2 并给出位置与改法。
4. 确认后选「导入」。输出 `summary`（第一行是结论和计数）与 `report`（逐个积木的结果、差异、错误原文与改法、提醒）。「导出」可以把平台上已有的策略导成同样格式的文本。

### 3.2 开发机命令行（同一个工具，照抄 `alert_policy_tool.py --help`）

```
python alert_policy_tool.py --action 预览|导入|导出 [--text-file 文件 | --stdin] [--object-id HOST] [--overwrite 是|否]
                               [--base-url http://平台IP] [-h | --help] [--version]
```

例：

```
python3 hub/scripts/EasyOps开发脚本合集/tools/alert_policy_tool.py --action 预览 --text-file hub/alert-policy/conditions/告警条件_路由器监控.txt --base-url http://<平台IP>
```

- 需要环境变量 `EASYOPS_ORG`、`EASYOPS_USER`（有 agent 配置文件 `/usr/local/easyops/agent/conf/conf.yaml` 时不给 `--base-url`）。
- 去掉 `--text-file`、加 `--stdin` 可以直接粘贴；`--object-id HOST` 配合「导出」只导一个模型。
- 退出码：0 成功（预览没有错误 / 导入没有失败项 / 导出完成）；1 导入有失败项，其余已写入；2 没有写入任何数据就结束（文本有错、环境不通、预览有错、没有积木）。
- 导入前先做三件事：积木引用的指标已在该模型上存在；通知方式、通知组名称、关系路径里的关系 ID 以目标环境为准（见 3.3）；导入前看预览报告里的「提醒」，导入后在页面上点「通知调试」看模板渲染结果。

### 3.3 232 上的实际核对记录（2026-12-31，org 18832008，只读）

- 14 段积木（存量迁移的 10 个文件 + 手写的 2 个模型级文件）用导入工具对 232 做了一次「预览」：全部「将新建」、0 错误、未写入任何数据，与现网已有的策略没有重名。
- HOST 的 `_agentStatus` 取值、通知路径四段关系、启用的通知方式，核对过程与结果写在对应文件的文件头（`targets/监控目标_HOST.txt`、`notify/通知策略_HOST.txt`）。
- 232 上启用的通知方式只有站内信 `easyops_site_message`，所以通知策略积木的 `methods` 按它写；换环境导入前以目标环境「通知方式」里启用的为准（`GET :8095 /api/v1/message_sender/method`），预览报告只提醒、不校验取值。

## 四、导入后怎么组合成规则
**套件级的积木已经组合好了**（2026-12-31 用户决定「组合」）：每个有套件级告警条件的模型有一段生成的规则积木（`rules/告警规则_<模型>监控告警.txt`，共 12 段），
引用这个模型下各套件的全部告警条件和告警丰富；主机的还带上监控范围、通知策略（沿用手写的「主机基础资源告警」所用的那两段）。
把它和它引用的积木一起导入，规则就建好了（默认不启用，核对后再启用）。重新生成：`python3 development/scripts/alert_best_practice.py write-rules`（`--check` 只核对）。

下面是手工组合的步骤，给要自己调整规则的人看：

1. 事件中心 → 告警规则 → 新建：填规则名称，选资源对象（模型）。
2. 「监控目标」处添加策略 → 绑定已有策略 → 选该模型的监控目标积木（如 `主机-agent状态正常`）。
3. 「告警条件」处逐个绑定：这个模型下各套件的告警条件积木（如 `交换机监控-可用性`、`交换机监控-端口状态`）。
4. 按需绑定告警丰富（指标丰富 / 资源信息丰富）、通知策略；分组压缩、通知屏蔽、通知抑制在页面上配（导入工具暂不支持这三类）。
5. 保存后在列表里启用规则。

🔴 **规则要在页面列表里看得到，模型得先登记在「监控资源配置」里**（CMDB 模型 `_RES_MONITOR_CONFIG`）。232 上实测（2026-12-31）：
告警规则页面的列表接口（`SearchAlertRulesV2`）只返回模型在这份配置里的规则——12 条新生成的规则里 6 条看得见（主机、IBMMQ、交换机、存储设备、物理服务器、路由器），
6 条看不见（BES 两个实例、Oracle 实例、云平台账号、光纤交换机、负载均衡器）。规则本身都在（旧接口 `SearchAlertRule` 13 条都在），详情和策略绑定都对。
事件中心后端源码不在本地，「按这份配置过滤」是与配置逐个对出来的结论。
导入规则前先查目标环境的这份配置：`object_instance search _RES_MONITOR_CONFIG`（字段只要 instanceId / objectId / relatedObjects / isOtherResourceMonitor；
多要别的属性会被接口拒掉）。模型不在配置里时，要么先在监控配置里登记这个模型，要么接受这条规则只能按 ID 打开编辑页。

一个模型通常只留一条启用的规则，把该模型各套件的告警条件都绑在这条规则上：同一个实例同一个指标有多个告警策略时，高优先级覆盖低优先级，
多条规则各带一套监控目标和通知策略会重复告警、重复通知。不同采集方法互斥的套件（如 metricbeat 型与 Python 型的交换机监控）只绑定实际在用的那个套件的条件。
也可以用一段 `type: rule` 的积木声明组合（名称引用其它积木），随积木一起导入，工具按顺序建好并绑定；规则默认不启用，核对后再启用。

## 五、新套件怎么把积木加进来

- 套件包里只放采集与指标定义（plugin.yaml、脚本、origin/alias/metric_set、资源发现），不再放 `alertRule/` 目录，也不再配套告警规则模板；平台上已有模型的定义文件也不放（导入时会被包里的定义改写），只有平台没有的模型才随包带定义文件。
- 告警内容写成积木：有构建脚本的套件在脚本里定义条件，构建时调 `development/scripts/alert_pieces.py` 的 `write_pieces` 生成（写出前自动按「六」的规则整形、分段）
  `conditions/告警条件_<套件名>.txt`（内容相同不写盘，不要手改生成的文件；改脚本后重新构建）；需要带出其它指标时再生成 `enrich/`。
  该模型还没有监控目标 / 通知策略文件、又需要缩范围或通知人时，新建 `targets/监控目标_<模型ID>.txt`、`notify/通知策略_<模型ID>.txt`（模型级，手写，文件头写明依据与核对结果）。
  新模型的规则名还没登记时，在 `alert_best_practice.py` 的 `RULE_NAMES` 里加一行，再跑 `write-rules` 生成它的规则积木。
- 打包前跑 `python3 development/scripts/alert_pieces.py check`（整个 hub/alert-policy 都能解析、同一模型下没有重名）。
- 交付物：套件包 + 积木文件。导入说明里写明积木文件路径、每个积木的名称、绑定到哪个模型的规则、未验证项。
- 登记在 `hub/INDEX.yaml`：一个模型一条（`category: alert-policy`），`files` 列出该模型的监控目标、通知策略文件与各套件的条件 / 丰富文件；新套件在该模型那条的 `files` 里加文件（套件的积木变了之后记得重新生成规则积木）、`history` 追加一行。

## 六、积木是怎么生成的、按什么规则分段

**怎么生成的（三类）**

- **构建脚本生成**（7 个套件，37 段、147 个条件）：路由器监控、交换机监控、光纤交换机监控、IBM MQ监控、Oracle监控、SVC监控套件、物理服务器IPMI监控。
  告警条件在构建脚本里定义一次，写积木文件前由 `development/scripts/alert_best_practice.py` 整形；不要手改生成的文件，改脚本后重新构建。
- **迁移脚本生成**（10 个没有构建脚本的套件，31 段、81 个条件）：BCS监控、BWS监控、物理服务器Redfish监控套件、主机Ping监控、存储设备SNMP监控-存储模型、
  物理服务器SNMP监控、深信服AD负载均衡器监控、vCenter监控、主机部署实例监控、操作系统SNMP监控。由 `development/scripts/migrate_alert_xlsx_to_pieces.py` 生成，同样先整形再写出。
  对账基线（「监控什么、阈值取多少」的出处）有两种：前 7 个是退役的包内告警规则，原件在 `development/tests/monitor-kits/fixtures/retired_alert_rules/`；
  后 3 个是脚本内置的来源快照（原来的告警规则模板 xlsx 删除前留下的，记了 sha256 与所在提交）。
  `python3 development/scripts/migrate_alert_xlsx_to_pieces.py check` 把积木读回，与「来源经整形后」的结果逐条对账。
- **手写的模型级积木**：`targets/监控目标_HOST.txt`（主机-agent状态正常）、`notify/通知策略_HOST.txt`（通知策略与通知组）、`conditions/告警条件_System.txt`（主机三组条件）、
  `rules/告警规则_主机基础资源告警.txt`。

**规则积木**（生成的，12 段，`python3 development/scripts/alert_best_practice.py write-rules` 按 `RULE_NAMES` 生成；不要手改，套件的积木变了就重新生成）

- 一个模型一段：引用这个模型下各套件的全部告警条件（共 68 段，每段恰好挂在一条规则上）和全部资源信息丰富。
- 监控范围与通知策略沿用这个模型上手写的规则积木所用的（目前只有主机有：`主机-agent状态正常`、`主机-通知系统与主机负责人`）；
  其余 11 个模型没有这两类积木——规则对模型的全部实例生效，启用后只产生告警、不发通知。
- 已被手写的规则积木引用的条件不再组合进来：主机的 System 三组只挂在「主机基础资源告警」上，「主机套件监控告警」只有三个套件的 8 段。
- 规则默认不启用（`enabled: false`）。

**分段规则**（套件级告警条件，写出前统一整形；规则登记在 `alert_best_practice.py`，改规则改那里）

- 按问题类型分组，一组一段「或」策略：可用性、状态、资源使用率、性能与容量、硬件状态、变更、流量突变、日志与错误。一个套件有几类问题就有几段，名字是 `<套件名>-<组名>`。
  原来需要两个指标同时成立的（端口状态码变化 且 实际状态不等于正常）仍是单独的「且」策略，放在同一文件里。
- 等级只用 warning / critical：原来的 info 并入 warning、emergency 并入 critical；几档阈值相同的只留最高一档。
- 触发与解除按类型统一，告警收敛都是 60 分钟：

  | 组 | 判断窗口 / 命中 / 解除 | 含义 |
  |---|---|---|
  | 可用性、状态、日志与错误、流量突变 | 1 / 1 / 1 | 1 个采集点命中即告警，恢复后自动解除 |
  | 资源使用率、性能与容量 | 3 / 3 / 1 | 连续 3 个采集点命中才告警，回落 1 个采集点后自动解除 |
  | 硬件状态、变更 | 1 / 1 / 0 | 1 个采集点命中即告警，不自动解除，处理后须人工确认关闭 |

  硬件状态里的温度、光功率这类数值阈值仍按 3 / 3 / 1。
- 每段都写事件信息模板、解除信息模板、处理建议。
  「或」策略阈值类的事件信息是「指标名 当前值，比较方向 阈值 X」，解除信息多一句「已恢复」。多维度指标在指标名后面带出关键维度，例如
  「端口带宽利用率（端口 GigabitEthernet0/0/1） 当前值 95，大于 阈值 90」：每个维度单独用 `{% if %}` 判断，指标没有这个维度就不显示，
  所以同一段里设备级指标和端口级指标可以放在一起。
  「且」策略的模板按指标显示名取同组指标的值，例如「端口实际状态 down，端口运行状态 2」；它的解除信息不引用阈值（解除时为空）。
- 旧模板里的几处写法在这里改掉：可用性指标用 diff（一开始就不通反而不报、恢复倒报一条）改成按值判断；同一指标在一个组里写两条的合并；
  没有实际意义的条件去掉（`KIT_DESIGN` 里登记为不告警，目前只有 Oracle 的「节点非活动会话数」一条）。
- 每个指标进哪一组、比较器与阈值要不要调整，在 `KIT_DESIGN` 里逐套件登记（没登记的走自动分类，`python3 development/scripts/alert_best_practice.py show` 会把自动分类的标出来）；
  每组的处理建议在 `KIT_SUGGESTIONS`。`python3 development/tests/monitor-kits/test_alert_best_practice.py` 守住这些规则。

**资源信息丰富**（模型级，11 段，由 `alert_best_practice.py write-enrich` 按 `ENRICH_DESIGN` 生成）

- 设备类（基础硬件设备的子模型：路由器、交换机、光纤交换机、负载均衡器、物理服务器）：机房 `rack.idc.name`、机柜 `rack.name`、起始 U 位 `startU`、占用 U 数 `occupiedU`。
- 部署实例类（部署实例的子模型：IBM MQ、Oracle、BCS、BWS 实例）：所属系统 `host.serviceSets.system.name`、部署主机 `host.hostname`。
- 云平台账号：所属数据中心 `dataCenter.name`。
- 主机的「主机-操作系统与所属系统」是手写文件，不在这里生成。关系 ID 以 172.30.0.232 的模型详情为准（2026-12-31 核对）；哪些路径取到过值见「七」。

**没有告警内容的套件**：应用服务端口拨测从 1.0.0 起就没有任何告警条件，所以没有积木文件。
通用交换机监控（metricbeat 型）不产出告警内容，交换机模型的条件在「交换机监控」的文件里（见 `hub/INDEX.yaml` 该套件的说明）。
要给端口拨测定条件（比如端口状态不等于正常），在它的构建脚本里加条件、生成积木，并登记到本目录。

### 「SNMP 信息完整的设备才纳入监控」：怎么查、怎么写、哪里没核对

用户要的另一个模型级监控目标是「SNMP 信息完整的设备才纳入监控」。232 上查过，没有凭空造积木，查法与结论如下：

- **怎么查**（232，2026-12-31，只读）：`GET /object_basic?page=1&page_size=3000` 列全部模型（803 个），再对候选模型 `GET /object/<模型ID>` 看 `attrList` 里 `value.type` 为
  `struct` / `structs` 的属性与 `value.struct_define[]` 子字段。
- **查到了什么**：232 上没有叫 `snmp_conf` 的属性。网络设备类模型（抽象父模型 `BASE_NETWARE@ONEMODEL`「网络设备」，及继承它的 `SWITCH@ONEMODEL`、`ROUTER@ONEMODEL`、
  `FIBERCHANNEL_SWITCH@ONEMODEL`、`LOADBALANCER@ONEMODEL`、`SECURITY_DEVICE@ONEMODEL`）上有结构体 `auth`「snmp验证信息」，子字段 snmpVersion / community / securityLevel /
  securityName / authProtocol / authKey / privProtocol / privKey / contextName，另有顶层属性 `snmpIp`（采集机器IP）、`snmpPort`（snmp端口）。`STORAGE@ONEMODEL` 上只有 `authInfo`
  （username / password，不是 SNMP）；`HOST`、`PHYSICAL_SERVER@ONEMODEL` 上没有 SNMP 相关属性。
- **和套件对上**：交换机监控、光纤交换机监控、路由器监控、深信服AD负载均衡器监控、通用交换机监控的参数读 `$.auth.*` 与 `$.snmpPort`（232 上原生有）；
  存储设备SNMP监控-存储模型、操作系统SNMP监控、物理服务器SNMP监控读 `$.snmp_conf.*`（232 上这三个模型都没有这个结构体，要部署方先加——
  开发目录 `storage-snmp-monitoring/readme`、`os-snmp-monitoring/readme` 的「模型核对记录」写的是别的环境加过）。
- **怎么写**（未验证，验证通过后再入库）：给网络设备模型写一段监控目标，例如交换机：

  ```
  type: target
  name: 交换机-SNMP信息完整
  object_id: SWITCH@ONEMODEL
  scope: search
  query:
    auth.community:
      $exists: true
  ```

  给读 `$.snmp_conf.*` 的三个套件写同样的段前，先确认目标环境的模型上确有 `snmp_conf` 结构体。
- **哪里没核对**：① 232 上这些设备模型一个实例都没有（SWITCH / ROUTER / FIBERCHANNEL_SWITCH / LOADBALANCER / SECURITY_DEVICE / STORAGE / PHYSICAL_SERVER / CLOUD_PROVIDER
  各 0 个），query 命中多少实例没法数；② `$exists` 对结构体子字段的语义没有在源码里看到（CMDB 的 `FormatQuery` 把 query 原样下推到存储层），未实测；
  ③ 实测时只发 `$exists: true` 这类查询并先在测试环境数 total——在 232 上用 `{"_agentStatus": {"$exists": false}}` 检索实例返回过 HTTP 500（请求级错误，服务未受影响），
  不要拿 `$exists: false` 做探针。验证步骤：导入前用实例检索 `POST /v3/object/<模型>/instance/_search`（`page_size` 1 看 `total`）数一下命中多少，与模型详情里该结构体非空的实例数对上。

## 七、没验证的

- **重设计的套件级积木没有真实触发过**（17 个套件 68 段）：232 上这些模型没有实例，也没有采集任务。做过的验证是「导入后从平台读回、与 hub 文件逐段一致」，
  以及用「通知调试」渲染了 HOST 上 8 段的模板（见「九」）。交付前至少拿一个套件建采集任务、真实触发一轮。
- **模板里带维度的写法**：`{{metricName}}{% if alertDims|mvalue:'维度ID' %}（维度名 {{alertDims|mvalue:'维度ID'|join:','}}）{% endif %} 当前值 …`。
  「维度不存在时不显示、不留空格」这一半在 232 上用通知调试实测过；「维度存在时显示成什么样」没有在真实告警里看过——调试接口里这些指标的维度是空的，
  只有资源信息丰富出来的「主机.服务集.系统.名称」在真实告警里取到过值（「八」）。
- **「且」策略的模板**（按指标显示名取同组指标的值）：写法与「八」里真实触发过的主机「且」策略相同，但路由器、交换机、光纤交换机这四段端口状态自己没有真实触发过。
- **生成的 12 条规则没有启用过**：没有真实触发过，也没有验证过启用后告警通道、通知的表现。其中 11 个模型没有通知策略积木，启用后只产生告警、不发通知。
- **6 条规则在告警规则页面的列表里看不到**（232 上模型不在监控资源配置里，见「四」）：只能在编辑页按 ID 打开。这些规则启用后评估引擎会不会照常评估，没有验证。
- **diff 类模板与「变更」「流量突变」两组**：事件信息里的 `metricAverageValue`、`diffRate`、`diffRateThreshold` 没有在真实告警里看过渲染结果。
  「通知调试」对 diff 且没有具体阈值的条件造不出样例值（调试接口返回 500），不能用调试预览来看。
- **单位是 `percent` 的指标**：「通知调试」的取值生成器只认 `percent(N)` 这种写法（`alert_service/internal/alert_condition_util/operator/metric_data_operator.go`），
  这类条件没法用调试预览；这只影响调试，告警评估不走这段代码，但也没有用真实数据验证过。
- **资源信息丰富的路径**：除主机外，设备类（机房、机柜、U 位）和部署实例类（所属系统、部署主机）的路径都只是按模型的关系定义写的，232 上没有这些模型的实例，没有取到过值。
- **采集脚本的修改没有在 Python 2 下运行过**：本次有 14 个套件的采集脚本变了（11 个只改版本号常量；BCS、BWS、物理服务器Redfish、深信服AD、物理服务器SNMP、存储设备SNMP监控-存储模型
  另外去掉了 `ensure_ascii=False`；主机Ping 另外去掉了 future 导入；物理服务器Redfish 的 `.orig` 更新到与 `.py` 同一版本）。
  开发机没有 Python 2 解释器，只在 Python 3 下做了语法检查和离线测试。平台的执行节点是 Python 2.7，上线前在真实执行节点跑一轮。
- **参数修正没有在采集任务里验证**：SVC、BCS 新增的 `secretName` 参数在 232 上升级后已加上；深信服AD 的 `authKey`、`privKey` 加密标志在包里改成了 false，
  但更新导入对已有参数的加密标志是继承旧实例的，232 上仍是「加密 / 密钥」。这几处都没有建采集任务验证参数链路。
- **告警通道的处理延迟**：232 上 2026-12-31 实测，告警通道（事件入库、通知）有一次积压了约 45 分钟（11:24–12:09 产生的事件到 12:09 才集中处理，
  积压超过约 30 分钟的事件补处理时不再发通知）。评估引擎照常产生了告警，「当前告警」列表里却看不到。验证触发时等不到告警，先分清是「没触发」还是「没处理」：
  看历史告警里事件的 time 与 insertTime 是否差很远。
- **交付参数下的触发与解除**（连续 3 个点触发、收敛 60 分钟）没有单独跑：主机的真实触发验证用的是 1 个点触发 / 解除的参数，结构、模板、绑定、通知路径完全相同
  （见「八」）。阈值大小因环境而异，导入前按实际情况改。
- 只在 232 的一台 Linux 主机上验证过（System 默认采集任务、站内信一种通知方式）。Windows 主机、别的套件、邮件 / 短信等通知方式、通知组、分组压缩没有真实触发过。
- 通知只确认到「事件上的通知记录是已发送、接收人解析正确」，没有从用户的站内信列表里核对是否真的收到。
- 接口对名称长度（页面表单上限 36 个字符）、通知方式取值是否校验（没有试过非法值）。
- 各套件在目标环境是否已导入并激活、别名指标是否同名，导入前自查（指标不存在时条件不会触发）。
- Oracle 的「Zabbix 指标阈值比对表」：`hub/monitor-kits/Oracle监控_Zabbix指标阈值比对表_0.1.6.xlsx` 是保留下来的旧成品，构建脚本不再生成 xlsx 版，
  改成 `python3 development/scripts/build_oracle_monitor_kit.py --compare` 打印文本比对；下次升版时 hub 里那份不会自动更新。
- 物理服务器IPMI监控的 `.py` 由 `.orig` 加一段参数注入段生成（构建脚本的做法）。2026-12-31 用户确认允许这种构建方式，`validate_monitor_kit.py` 1.2.0 起把它算作同一版本源码、校验通过；规则见 `development/docs/monitor-kits/README.md`「.py 与 .orig」一节。

已经关闭的旧疑点：

- **「且」条件组的判断间隔（`granularity`）写 0 能触发**：原来担心 0 与页面上新建的 60 不等价。232 实测：判断间隔 0 的「且」策略在规则启用后
  第 2 个采集点（约 10 分钟后）就首报了。套件级「且」积木的判断间隔保持 0 不动。
- **「且」策略解除时不带阈值**：解除模板里不要引用阈值（232 实测渲染为空）。`告警条件_System.txt` 的写法是「已回落到告警阈值以内」。

## 八、验证记录（2026-12-31，172.30.0.232 真实触发）

用主机上的「System默认采集任务」（5 分钟一个点）把 `主机基础资源告警` 这套积木完整走了一遍：`development/tests/tools/e2e_alert_firing.py`
（分步：prepare 造数据与关系 → arm 换成验证参数并启用规则 → fire 等触发并核对 → disarm 抬高阈值 → recover 等解除并核对 → finalize 落回交付参数并停用规则）。

| 验证了什么 | 结果 |
|---|---|
| 规则启用后多久触发 | 「或」的 CPU：半分钟内；三组一起启用后下一个采集点（约 4 分钟）三组都报了 |
| 事件信息模板 | `CPU 使用率 12.70%，大于告警阈值 0.10%`；`内存使用率 48.88%，大于阈值 0.10%` + `内存总量 29.80GiB，已使用 14.57GiB，剩余 15.23GiB`；`文件系统使用率 90.05%，大于阈值 0.10%` + `挂载点 /：总量 2.36TB，已使用 2.02TB，剩余 343.01GB` |
| 资源信息丰富 | 告警维度里有 `操作系统 = Linux`、`所属系统 = <系统的名称>`（路径 serviceSets.system.name 取到了值） |
| 通知人 | 两条关系路径各解析到一个人：系统运维负责人 `easyops`（serviceSets.system.owner）、主机运维负责人 `ali-admin`（owner）；通知记录状态「已发送」 |
| 通知内容 | 带所属系统、操作系统、告警内容、首次发生时间与已持续时长、事件详情链接（`{{easyops_ip}}` 渲染成平台地址）；标题 `【警告】<主机>` / `【紧急】<主机>` |
| 自动解除 | 抬高阈值后下一个采集点，三组全部自动解除（不是手动关闭）；解除信息与解除通知都按模板渲染，内容里有「持续 5分钟0秒」 |
| 落回交付参数 | 阈值、连续 3 点、收敛 60 分钟、判断间隔 60 都回读一致；规则停用；再预览 9 个积木全部不变（重复导入幂等） |

这次验证顺带修掉的工具缺陷（都是 1.0.2–1.0.5）：资源信息丰富积木导入即出错、规则积木的启用状态不生效、条件积木不写模板时清空平台上的模板、
规则缺「适用资源对象」在列表页看不到、积木没写指标单位时每次导入多一次空更新。积木文件本身的修正：「且」的解除模板不引用阈值；
通知标题不引用规则名（渲染为空）和指标名（「且」策略取到的是同组别的指标）。

232 上这次留下的东西：交付版的 9 个对象（规则不启用）、验证用的系统「E2E_告警验证系统」与服务集「E2E_告警验证服务集」、
主机上的两个关系（运维负责人 ali-admin、所属服务集），以及验证期间产生的告警事件和站内信。要恢复原样执行 `e2e_alert_firing.py cleanup`
（会删掉本套的 9 个对象、清掉主机上的两个关系、删掉那个系统与服务集；不碰别的规则，比如同一天在页面上建的 test）。

## 九、套件升级与积木重新导入的核对记录（2026-12-31，172.30.0.232）

同一天做的第二件事：hub 里 19 个监控套件按「包里不带告警、不带平台上已有模型的定义文件」重打并各升一个版本，告警积木按「六」的规则重新生成，
然后全部导入 232 看效果。用户的选择：原样导入并激活套件、不建采集任务；重打后升级到新版本并重新激活。

| 步骤 | 结果 |
|---|---|
| 导入积木前预览 | 80 段：将新建 75、更新 4、不变 1，0 错误、无提醒 |
| 导入积木 | 第一次：新建 75（64 段告警条件 + 11 段告警丰富）、更新 4、不变 1（主机的资源信息丰富）；条件策略 41 → 105。之后把带维度的模板改成条件写法、给四段「且」补上事件 / 解除信息，又导入一次：更新 49、不变 31、新建 0（段名没变，原地更新） |
| 读回核对 | 用工具「导出」把 13 个模型的积木从平台导回来逐段比对：hub 的 83 段里 79 段完全一致；1 段只是数字写法（2.0 与 2）；3 段（主机的 System-CPU使用率、内存使用率、文件系统使用率）平台上是用户在页面上改过的测试阈值，没有动 |
| 页面列表 | 「绑定已有策略」用的列表接口返回 105 条，hub 的 68 段都在、模型正确、无重名；告警丰富的列表接口返回 12 条，hub 的 12 段都在 |
| 升级套件 | 19 个全部更新导入成功并重新激活（`plugin_package import_update` + 内部激活接口，不建、不改采集任务）；状态都是 enabled |
| 升级前后的数量 | 采集任务 2 → 2，仪表盘 5 → 5，告警规则 12 → 12，模型总数 805 → 805，别名指标 1344 → 1344；只有指标定义按新包更新（主机 Ping 的 5 个指标补了单位和维度声明） |
| 指标定义 | 19 个新包里声明的别名指标（名称、显示名、单位、维度显示名）与平台目录逐项一致，0 缺失、0 不一致 |
| 模板渲染 | 用「通知调试」渲染了 HOST 上 8 段新积木：19 个条件的事件 / 解除信息正常（如 `Ping可达 当前值 0，等于 阈值 0`、`… 已恢复`；带维度判断的写法在维度不存在时渲染成 `部署实例-进程存活 当前值 0，等于 阈值 0`，不留空格）；11 个失败是调试工具的限制，见「七」 |
| 清理（用户决定「删除」） | 逐个回读确认，共删 54 个对象：18 段被取代的旧结构积木；11 条旧包激活时自动生成的规则和随它们生成的 25 个策略（16 段告警条件、9 段监控目标）。删完：规则 12 → 1，告警条件策略 105 → 71（恰好等于 hub 里的 71 段），监控范围策略 10 → 1 |
| 规则积木（用户决定「组合」） | 生成 12 段（`write-rules`），预览「将新建 12」、无提醒，导入「新建 12」，都是未启用。逐条读规则详情：挂着的告警条件、告警丰富、监控范围、通知策略与规则积木引用的逐项相同；导出读回一致；没有哪段告警条件同时挂在两条规则上。规则 1 → 13 |
| 页面可见性 | 告警规则页面的列表接口（`SearchAlertRulesV2`）只返回 7 条规则：所在模型（主机、IBMMQ、交换机、存储设备、物理服务器、路由器）都登记在监控资源配置里；另外 6 条的模型不在配置里，页面上看不到。见「四」里的红字说明 |

这次确认下来的平台行为：

- **更新导入不会删旧包自动生成的规则**：新包不带 `alertRule`，激活返回「告警规则 0」，旧包激活时自动生成的那 11 条规则（不启用）仍在平台上。
- **更新导入对已有参数的加密标志是继承旧实例的**：包里把标志改了也不生效（深信服AD 的 `authKey`、`privKey`）；新增的参数会加上（SVC、BCS 的 `secretName`）。
- **新包不带模型文件时，更新导入和激活不会再改平台已有模型**（第一阶段原样导入旧包时，包里的模型文件改过 5 个内置模型——路由器、交换机、负载均衡器、物理服务器、存储设备；用户决定保留现状）。
- **每个模型上平台自带 4 个别名指标**：`health_event_score`、`health_resource_score`、`health_total_score`、`metric_status`，不是哪个套件声明的。
- **积木文本的块写法末尾带换行，平台上存的不带**：读回比对要去掉首尾空白。
- **metricbeat 型套件的 `pluginYaml` 里没有 version 键**：核对版本只看详情里的 `packageVersion`。

232 上这次留下的东西：

- 19 个套件的新版本（实例 ID 不变，见 `hub/INDEX.yaml` 各套件的记录）；没有建采集任务。
- 重设计的 79 段积木，由 12 段生成的规则积木组合成 12 条规则（默认不启用；启用要在页面上操作）。
- **已按用户决定清理**（2026-12-31 晚，用户：「删除」「删除」「不管了」「组合」）：删掉 18 段被取代的旧结构积木；删掉 11 条旧包激活时自动生成的规则和随它们生成的 25 个策略
  （16 段告警条件、9 段监控目标——删规则不级联，不删就是孤立数据）。逐个回读确认，共 54 个对象。删完平台上：规则 1 条、告警条件策略 71 段（恰好等于 hub 里的 71 段）、监控范围策略 1 段。
  更正：上一版说平台上另有「19 段环境里原有的」策略，其实其中 16 段就是这 11 条自动规则的配套策略，另外 3 段是主机规则的 System 条件。

## 清单：模型 → 套件 → 积木文件（脚本生成，别手改）

| 模型 | 套件 | 积木文件 | 积木 | 怎么来的 |
|---|---|---|---|---|
| BCS@ONEMODEL | BCS监控 | `conditions/告警条件_BCS监控.txt` | BCS监控-可用性（告警条件，2 个条件） | 手写（套件级） |
| BCS@ONEMODEL | BCS监控 | `conditions/告警条件_BCS监控.txt` | BCS监控-性能与容量（告警条件，3 个条件） | 手写（套件级） |
| BCS@ONEMODEL | BCS监控 | `conditions/告警条件_BCS监控.txt` | BCS监控-资源使用率（告警条件，1 个条件） | 手写（套件级） |
| BCS@ONEMODEL | —（模型级） | `enrich/资源信息丰富_BCS@ONEMODEL.txt` | BES CACHE SERVER实例-所属系统与部署主机（资源信息丰富，2 个字段） | 手写（模型级） |
| BCS@ONEMODEL | —（模型级） | `rules/告警规则_BES CACHE SERVER实例告警.txt` | BES CACHE SERVER实例告警（告警规则，3 组条件） | 手写（模型级） |
| BWS@ONEMODEL | BWS监控 | `conditions/告警条件_BWS监控.txt` | BWS监控-可用性（告警条件，2 个条件） | 手写（套件级） |
| BWS@ONEMODEL | BWS监控 | `conditions/告警条件_BWS监控.txt` | BWS监控-性能与容量（告警条件，4 个条件） | 手写（套件级） |
| BWS@ONEMODEL | —（模型级） | `enrich/资源信息丰富_BWS@ONEMODEL.txt` | BES WEB SERVER实例-所属系统与部署主机（资源信息丰富，2 个字段） | 手写（模型级） |
| BWS@ONEMODEL | —（模型级） | `rules/告警规则_BES WEB SERVER实例告警.txt` | BES WEB SERVER实例告警（告警规则，2 组条件） | 手写（模型级） |
| IBMMQ@ONEMODEL | IBM MQ监控 | `conditions/告警条件_IBM MQ监控.txt` | IBM MQ监控-可用性（告警条件，7 个条件） | 构建脚本 `build_ibmmq_monitor_kit.py` 生成 |
| IBMMQ@ONEMODEL | IBM MQ监控 | `conditions/告警条件_IBM MQ监控.txt` | IBM MQ监控-性能与容量（告警条件，6 个条件） | 构建脚本 `build_ibmmq_monitor_kit.py` 生成 |
| IBMMQ@ONEMODEL | IBM MQ监控 | `conditions/告警条件_IBM MQ监控.txt` | IBM MQ监控-日志与错误（告警条件，6 个条件） | 构建脚本 `build_ibmmq_monitor_kit.py` 生成 |
| IBMMQ@ONEMODEL | —（模型级） | `enrich/资源信息丰富_IBMMQ@ONEMODEL.txt` | IBMMQ实例-所属系统与部署主机（资源信息丰富，2 个字段） | 手写（模型级） |
| IBMMQ@ONEMODEL | —（模型级） | `rules/告警规则_IBMMQ实例监控告警.txt` | IBMMQ实例监控告警（告警规则，3 组条件） | 手写（模型级） |
| ORACLE@ONEMODEL | Oracle监控 | `conditions/告警条件_Oracle监控.txt` | Oracle监控-变更（告警条件，4 个条件） | 构建脚本 `build_oracle_monitor_kit.py` 生成 |
| ORACLE@ONEMODEL | Oracle监控 | `conditions/告警条件_Oracle监控.txt` | Oracle监控-可用性（告警条件，10 个条件） | 构建脚本 `build_oracle_monitor_kit.py` 生成 |
| ORACLE@ONEMODEL | Oracle监控 | `conditions/告警条件_Oracle监控.txt` | Oracle监控-性能与容量（告警条件，7 个条件） | 构建脚本 `build_oracle_monitor_kit.py` 生成 |
| ORACLE@ONEMODEL | Oracle监控 | `conditions/告警条件_Oracle监控.txt` | Oracle监控-日志与错误（告警条件，10 个条件） | 构建脚本 `build_oracle_monitor_kit.py` 生成 |
| ORACLE@ONEMODEL | Oracle监控 | `conditions/告警条件_Oracle监控.txt` | Oracle监控-状态（告警条件，10 个条件） | 构建脚本 `build_oracle_monitor_kit.py` 生成 |
| ORACLE@ONEMODEL | Oracle监控 | `conditions/告警条件_Oracle监控.txt` | Oracle监控-硬件状态（告警条件，1 个条件） | 构建脚本 `build_oracle_monitor_kit.py` 生成 |
| ORACLE@ONEMODEL | Oracle监控 | `conditions/告警条件_Oracle监控.txt` | Oracle监控-资源使用率（告警条件，9 个条件） | 构建脚本 `build_oracle_monitor_kit.py` 生成 |
| ORACLE@ONEMODEL | —（模型级） | `enrich/资源信息丰富_ORACLE@ONEMODEL.txt` | Oracle实例-所属系统与部署主机（资源信息丰富，2 个字段） | 手写（模型级） |
| ORACLE@ONEMODEL | —（模型级） | `rules/告警规则_Oracle实例监控告警.txt` | Oracle实例监控告警（告警规则，7 组条件） | 手写（模型级） |
| STORAGE@ONEMODEL | SVC监控套件 | `conditions/告警条件_SVC监控套件.txt` | SVC监控套件-可用性（告警条件，3 个条件） | 构建脚本 `build_svc_monitor_kit.py` 生成 |
| STORAGE@ONEMODEL | SVC监控套件 | `conditions/告警条件_SVC监控套件.txt` | SVC监控套件-性能与容量（告警条件，2 个条件） | 构建脚本 `build_svc_monitor_kit.py` 生成 |
| STORAGE@ONEMODEL | SVC监控套件 | `conditions/告警条件_SVC监控套件.txt` | SVC监控套件-状态（告警条件，2 个条件） | 构建脚本 `build_svc_monitor_kit.py` 生成 |
| STORAGE@ONEMODEL | SVC监控套件 | `conditions/告警条件_SVC监控套件.txt` | SVC监控套件-硬件状态（告警条件，1 个条件） | 构建脚本 `build_svc_monitor_kit.py` 生成 |
| STORAGE@ONEMODEL | SVC监控套件 | `conditions/告警条件_SVC监控套件.txt` | SVC监控套件-资源使用率（告警条件，3 个条件） | 构建脚本 `build_svc_monitor_kit.py` 生成 |
| STORAGE@ONEMODEL | 存储设备SNMP监控-存储模型 | `conditions/告警条件_存储设备SNMP监控-存储模型.txt` | 存储设备SNMP监控-存储模型-变更（告警条件，1 个条件） | 手写（套件级） |
| STORAGE@ONEMODEL | 存储设备SNMP监控-存储模型 | `conditions/告警条件_存储设备SNMP监控-存储模型.txt` | 存储设备SNMP监控-存储模型-可用性（告警条件，1 个条件） | 手写（套件级） |
| STORAGE@ONEMODEL | 存储设备SNMP监控-存储模型 | `conditions/告警条件_存储设备SNMP监控-存储模型.txt` | 存储设备SNMP监控-存储模型-硬件状态（告警条件，1 个条件） | 手写（套件级） |
| STORAGE@ONEMODEL | 存储设备SNMP监控-存储模型 | `conditions/告警条件_存储设备SNMP监控-存储模型.txt` | 存储设备SNMP监控-存储模型-资源使用率（告警条件，1 个条件） | 手写（套件级） |
| STORAGE@ONEMODEL | —（模型级） | `enrich/资源信息丰富_STORAGE@ONEMODEL.txt` | 存储设备-机房机柜与U位（资源信息丰富，4 个字段） | 手写（模型级） |
| STORAGE@ONEMODEL | —（模型级） | `rules/告警规则_存储设备监控告警.txt` | 存储设备监控告警（告警规则，9 组条件） | 手写（模型级） |
| HOST | System | `conditions/告警条件_System.txt` | System-CPU使用率（告警条件，1 个条件） | 手写（套件级） |
| HOST | System | `conditions/告警条件_System.txt` | System-内存使用率（告警条件，4 个条件） | 手写（套件级） |
| HOST | System | `conditions/告警条件_System.txt` | System-文件系统使用率（告警条件，4 个条件） | 手写（套件级） |
| HOST | 主机Ping监控 | `conditions/告警条件_主机Ping监控.txt` | 主机Ping监控-可用性（告警条件，1 个条件） | 手写（套件级） |
| HOST | 主机Ping监控 | `conditions/告警条件_主机Ping监控.txt` | 主机Ping监控-性能与容量（告警条件，1 个条件） | 手写（套件级） |
| HOST | 主机部署实例监控 | `conditions/告警条件_主机部署实例监控.txt` | 主机部署实例监控-可用性（告警条件，4 个条件） | 手写（套件级） |
| HOST | 主机部署实例监控 | `conditions/告警条件_主机部署实例监控.txt` | 主机部署实例监控-性能与容量（告警条件，1 个条件） | 手写（套件级） |
| HOST | 主机部署实例监控 | `conditions/告警条件_主机部署实例监控.txt` | 主机部署实例监控-资源使用率（告警条件，3 个条件） | 手写（套件级） |
| HOST | 操作系统SNMP监控 | `conditions/告警条件_操作系统SNMP监控.txt` | 操作系统SNMP监控-变更（告警条件，1 个条件） | 手写（套件级） |
| HOST | 操作系统SNMP监控 | `conditions/告警条件_操作系统SNMP监控.txt` | 操作系统SNMP监控-可用性（告警条件，1 个条件） | 手写（套件级） |
| HOST | 操作系统SNMP监控 | `conditions/告警条件_操作系统SNMP监控.txt` | 操作系统SNMP监控-资源使用率（告警条件，3 个条件） | 手写（套件级） |
| HOST | —（模型级） | `enrich/资源信息丰富_HOST.txt` | 主机-操作系统与所属系统（资源信息丰富，2 个字段） | 手写（模型级） |
| HOST | —（模型级） | `notify/通知策略_HOST.txt` | 主机-通知系统与主机负责人（通知策略，2 档通知） | 手写（模型级） |
| HOST | —（模型级） | `notify/通知策略_HOST.txt` | 主机-通知系统运维负责人（通知策略，3 档通知） | 手写（模型级） |
| HOST | —（模型级） | `notify/通知策略_HOST.txt` | 主机负责人（通知组，self_fields ['owner']） | 手写（模型级） |
| HOST | —（模型级） | `rules/告警规则_主机基础资源告警.txt` | 主机基础资源告警（告警规则，3 组条件） | 手写（模型级） |
| HOST | —（模型级） | `rules/告警规则_主机套件监控告警.txt` | 主机套件监控告警（告警规则，8 组条件） | 手写（模型级） |
| HOST | —（模型级） | `targets/监控目标_HOST.txt` | 主机-agent状态正常（监控目标，按条件筛选） | 手写（模型级） |
| CLOUD_PROVIDER@ONEMODEL | vCenter监控 | `conditions/告警条件_vCenter监控.txt` | vCenter监控-变更（告警条件，1 个条件） | 手写（套件级） |
| CLOUD_PROVIDER@ONEMODEL | vCenter监控 | `conditions/告警条件_vCenter监控.txt` | vCenter监控-可用性（告警条件，5 个条件） | 手写（套件级） |
| CLOUD_PROVIDER@ONEMODEL | vCenter监控 | `conditions/告警条件_vCenter监控.txt` | vCenter监控-性能与容量（告警条件，2 个条件） | 手写（套件级） |
| CLOUD_PROVIDER@ONEMODEL | vCenter监控 | `conditions/告警条件_vCenter监控.txt` | vCenter监控-状态（告警条件，4 个条件） | 手写（套件级） |
| CLOUD_PROVIDER@ONEMODEL | vCenter监控 | `conditions/告警条件_vCenter监控.txt` | vCenter监控-资源使用率（告警条件，4 个条件） | 手写（套件级） |
| CLOUD_PROVIDER@ONEMODEL | —（模型级） | `enrich/资源信息丰富_CLOUD_PROVIDER@ONEMODEL.txt` | 云平台账号-所属数据中心（资源信息丰富，1 个字段） | 手写（模型级） |
| CLOUD_PROVIDER@ONEMODEL | —（模型级） | `rules/告警规则_云平台账号监控告警.txt` | 云平台账号监控告警（告警规则，5 组条件） | 手写（模型级） |
| SWITCH@ONEMODEL | 交换机监控 | `conditions/告警条件_交换机监控.txt` | 交换机监控-变更（告警条件，3 个条件） | 构建脚本 `build_switch_monitor_kit.py` 生成 |
| SWITCH@ONEMODEL | 交换机监控 | `conditions/告警条件_交换机监控.txt` | 交换机监控-可用性（告警条件，2 个条件） | 构建脚本 `build_switch_monitor_kit.py` 生成 |
| SWITCH@ONEMODEL | 交换机监控 | `conditions/告警条件_交换机监控.txt` | 交换机监控-性能与容量（告警条件，6 个条件） | 构建脚本 `build_switch_monitor_kit.py` 生成 |
| SWITCH@ONEMODEL | 交换机监控 | `conditions/告警条件_交换机监控.txt` | 交换机监控-硬件状态（告警条件，2 个条件） | 构建脚本 `build_switch_monitor_kit.py` 生成 |
| SWITCH@ONEMODEL | 交换机监控 | `conditions/告警条件_交换机监控.txt` | 交换机监控-端口状态（告警条件，2 个条件） | 构建脚本 `build_switch_monitor_kit.py` 生成 |
| SWITCH@ONEMODEL | 交换机监控 | `conditions/告警条件_交换机监控.txt` | 交换机监控-资源使用率（告警条件，4 个条件） | 构建脚本 `build_switch_monitor_kit.py` 生成 |
| SWITCH@ONEMODEL | —（模型级） | `enrich/资源信息丰富_SWITCH@ONEMODEL.txt` | 交换机-机房机柜与U位（资源信息丰富，4 个字段） | 手写（模型级） |
| SWITCH@ONEMODEL | —（模型级） | `rules/告警规则_交换机监控告警.txt` | 交换机监控告警（告警规则，6 组条件） | 手写（模型级） |
| FIBERCHANNEL_SWITCH@ONEMODEL | 光纤交换机监控 | `conditions/告警条件_光纤交换机监控.txt` | 光纤交换机监控-FC端口状态（告警条件，2 个条件） | 构建脚本 `build_fc_switch_monitor_kit.py` 生成 |
| FIBERCHANNEL_SWITCH@ONEMODEL | 光纤交换机监控 | `conditions/告警条件_光纤交换机监控.txt` | 光纤交换机监控-变更（告警条件，1 个条件） | 构建脚本 `build_fc_switch_monitor_kit.py` 生成 |
| FIBERCHANNEL_SWITCH@ONEMODEL | 光纤交换机监控 | `conditions/告警条件_光纤交换机监控.txt` | 光纤交换机监控-可用性（告警条件，4 个条件） | 构建脚本 `build_fc_switch_monitor_kit.py` 生成 |
| FIBERCHANNEL_SWITCH@ONEMODEL | 光纤交换机监控 | `conditions/告警条件_光纤交换机监控.txt` | 光纤交换机监控-性能与容量（告警条件，5 个条件） | 构建脚本 `build_fc_switch_monitor_kit.py` 生成 |
| FIBERCHANNEL_SWITCH@ONEMODEL | 光纤交换机监控 | `conditions/告警条件_光纤交换机监控.txt` | 光纤交换机监控-接口状态（告警条件，2 个条件） | 构建脚本 `build_fc_switch_monitor_kit.py` 生成 |
| FIBERCHANNEL_SWITCH@ONEMODEL | 光纤交换机监控 | `conditions/告警条件_光纤交换机监控.txt` | 光纤交换机监控-硬件状态（告警条件，5 个条件） | 构建脚本 `build_fc_switch_monitor_kit.py` 生成 |
| FIBERCHANNEL_SWITCH@ONEMODEL | 光纤交换机监控 | `conditions/告警条件_光纤交换机监控.txt` | 光纤交换机监控-资源使用率（告警条件，4 个条件） | 构建脚本 `build_fc_switch_monitor_kit.py` 生成 |
| FIBERCHANNEL_SWITCH@ONEMODEL | —（模型级） | `enrich/资源信息丰富_FIBERCHANNEL_SWITCH@ONEMODEL.txt` | 光纤交换机-机房机柜与U位（资源信息丰富，4 个字段） | 手写（模型级） |
| FIBERCHANNEL_SWITCH@ONEMODEL | —（模型级） | `rules/告警规则_光纤交换机监控告警.txt` | 光纤交换机监控告警（告警规则，7 组条件） | 手写（模型级） |
| LOADBALANCER@ONEMODEL | 深信服AD负载均衡器监控 | `conditions/告警条件_深信服AD负载均衡器监控.txt` | 深信服AD负载均衡器监控-变更（告警条件，1 个条件） | 手写（套件级） |
| LOADBALANCER@ONEMODEL | 深信服AD负载均衡器监控 | `conditions/告警条件_深信服AD负载均衡器监控.txt` | 深信服AD负载均衡器监控-可用性（告警条件，2 个条件） | 手写（套件级） |
| LOADBALANCER@ONEMODEL | 深信服AD负载均衡器监控 | `conditions/告警条件_深信服AD负载均衡器监控.txt` | 深信服AD负载均衡器监控-性能与容量（告警条件，4 个条件） | 手写（套件级） |
| LOADBALANCER@ONEMODEL | 深信服AD负载均衡器监控 | `conditions/告警条件_深信服AD负载均衡器监控.txt` | 深信服AD负载均衡器监控-流量突变（告警条件，7 个条件） | 手写（套件级） |
| LOADBALANCER@ONEMODEL | 深信服AD负载均衡器监控 | `conditions/告警条件_深信服AD负载均衡器监控.txt` | 深信服AD负载均衡器监控-状态（告警条件，6 个条件） | 手写（套件级） |
| LOADBALANCER@ONEMODEL | 深信服AD负载均衡器监控 | `conditions/告警条件_深信服AD负载均衡器监控.txt` | 深信服AD负载均衡器监控-资源使用率（告警条件，3 个条件） | 手写（套件级） |
| LOADBALANCER@ONEMODEL | —（模型级） | `enrich/资源信息丰富_LOADBALANCER@ONEMODEL.txt` | 负载均衡器-机房机柜与U位（资源信息丰富，4 个字段） | 手写（模型级） |
| LOADBALANCER@ONEMODEL | —（模型级） | `rules/告警规则_负载均衡器监控告警.txt` | 负载均衡器监控告警（告警规则，6 组条件） | 手写（模型级） |
| PHYSICAL_SERVER@ONEMODEL | 物理服务器IPMI监控 | `conditions/告警条件_物理服务器IPMI监控.txt` | 物理服务器IPMI监控-变更（告警条件，1 个条件） | 构建脚本 `build_ipmi_monitor_kit.py` 生成 |
| PHYSICAL_SERVER@ONEMODEL | 物理服务器IPMI监控 | `conditions/告警条件_物理服务器IPMI监控.txt` | 物理服务器IPMI监控-可用性（告警条件，3 个条件） | 构建脚本 `build_ipmi_monitor_kit.py` 生成 |
| PHYSICAL_SERVER@ONEMODEL | 物理服务器IPMI监控 | `conditions/告警条件_物理服务器IPMI监控.txt` | 物理服务器IPMI监控-硬件状态（告警条件，1 个条件） | 构建脚本 `build_ipmi_monitor_kit.py` 生成 |
| PHYSICAL_SERVER@ONEMODEL | 物理服务器Redfish监控套件 | `conditions/告警条件_物理服务器Redfish监控套件.txt` | 物理服务器Redfish监控套件-硬件状态（告警条件，7 个条件） | 手写（套件级） |
| PHYSICAL_SERVER@ONEMODEL | 物理服务器SNMP监控 | `conditions/告警条件_物理服务器SNMP监控.txt` | 物理服务器SNMP监控-硬件状态（告警条件，1 个条件） | 手写（套件级） |
| PHYSICAL_SERVER@ONEMODEL | 物理服务器SNMP监控 | `conditions/告警条件_物理服务器SNMP监控.txt` | 物理服务器SNMP监控-资源使用率（告警条件，3 个条件） | 手写（套件级） |
| PHYSICAL_SERVER@ONEMODEL | —（模型级） | `enrich/资源信息丰富_PHYSICAL_SERVER@ONEMODEL.txt` | 物理服务器-机房机柜与U位（资源信息丰富，4 个字段） | 手写（模型级） |
| PHYSICAL_SERVER@ONEMODEL | —（模型级） | `rules/告警规则_物理服务器监控告警.txt` | 物理服务器监控告警（告警规则，6 组条件） | 手写（模型级） |
| ROUTER@ONEMODEL | 路由器监控 | `conditions/告警条件_路由器监控.txt` | 路由器监控-变更（告警条件，2 个条件） | 构建脚本 `build_router_monitor_kit.py` 生成 |
| ROUTER@ONEMODEL | 路由器监控 | `conditions/告警条件_路由器监控.txt` | 路由器监控-可用性（告警条件，3 个条件） | 构建脚本 `build_router_monitor_kit.py` 生成 |
| ROUTER@ONEMODEL | 路由器监控 | `conditions/告警条件_路由器监控.txt` | 路由器监控-性能与容量（告警条件，6 个条件） | 构建脚本 `build_router_monitor_kit.py` 生成 |
| ROUTER@ONEMODEL | 路由器监控 | `conditions/告警条件_路由器监控.txt` | 路由器监控-硬件状态（告警条件，2 个条件） | 构建脚本 `build_router_monitor_kit.py` 生成 |
| ROUTER@ONEMODEL | 路由器监控 | `conditions/告警条件_路由器监控.txt` | 路由器监控-端口状态（告警条件，2 个条件） | 构建脚本 `build_router_monitor_kit.py` 生成 |
| ROUTER@ONEMODEL | 路由器监控 | `conditions/告警条件_路由器监控.txt` | 路由器监控-资源使用率（告警条件，4 个条件） | 构建脚本 `build_router_monitor_kit.py` 生成 |
| ROUTER@ONEMODEL | —（模型级） | `enrich/资源信息丰富_ROUTER@ONEMODEL.txt` | 路由器-机房机柜与U位（资源信息丰富，4 个字段） | 手写（模型级） |
| ROUTER@ONEMODEL | —（模型级） | `rules/告警规则_路由器监控告警.txt` | 路由器监控告警（告警规则，6 组条件） | 手写（模型级） |
