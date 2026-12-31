# hub/alert-policy：告警策略积木（导入说明）

告警规则模板 xlsx（`hub/monitor-kits/<套件>_告警规则模板_<版本>.xlsx`，在事件中心用 Excel 导入）已于 2026-12-31 退役。
告警内容改成「告警策略积木」放在本目录：积木是平台上可以独立存在、可以被告警规则反复绑定的策略实例，
由导入工具导到平台上，再由人在「告警规则」编辑页绑定到规则。套件包里不再放 `alertRule/`（2026-12-31 之前的存量成品包里仍带，见文末提醒）。

字段怎么写、各类型能写哪些键、导入工具的行为与退出码，以 `formats/alert-kit/alert-policy-pieces.yaml` 为准，这里不重复。
本文讲：目录与命名、怎么找、怎么导入、怎么组合、新套件怎么加、哪些是迁移来的、哪些没验证。

## 一、目录与命名

| 子目录 | 放什么 | 级别 | 文件名 | 一个文件几段 |
|---|---|---|---|---|
| `targets/` | 监控目标（哪些资源参与告警） | 模型级，跟着资源模型走 | `监控目标_<模型ID>.txt` | 可以有几段 |
| `notify/` | 通知策略与通知组 | 模型级 | `通知策略_<模型ID>.txt` | 通知组与通知策略放在一起 |
| `conditions/` | 告警条件（阈值 / 且条件、事件信息模板、处理建议） | 套件级，引用的是该套件输出的指标 | `告警条件_<套件名>.txt` | 该套件的全部告警条件积木 |
| `enrich/` | 指标丰富（告警时带出同一资源的其它指标） | 套件级 | `指标丰富_<套件名>.txt` | 有才建 |
| `enrich/` | 资源信息丰富（告警带出 CMDB 属性与关系） | 模型级 | `资源信息丰富_<模型ID>.txt` | 有才建 |
| `rules/` | 告警规则：一段 `type: rule` 的积木，按名称引用上面的积木，组合成一条规则 | 模型级 | `告警规则_<规则名>.txt` | 一个规则一段 |

- 「套件名」取自平台内置插件时就是插件名（如主机默认采集任务的插件 `System`，文件 `conditions/告警条件_System.txt`）。
- 「模型 ID」是资源模型的 objectId（如 `HOST`、`STORAGE@ONEMODEL`）；「套件名」是套件 plugin.yaml 的 name（如 `路由器监控`、`存储设备SNMP监控-存储模型`）。
- 为什么要分模型级与套件级：监控目标、通知策略对一个模型是通用的，跟哪个套件采集无关；告警条件、指标丰富引用的是某个套件输出的指标——
  同一个模型可能有多个套件（metricbeat 型「通用交换机监控」与 Python 型「交换机监控」都在 `SWITCH@ONEMODEL` 上），不按套件分开就分不清一条条件能不能用。
- 积木名（`name`）在同一模型内不能重复（平台按「模型 + 名称」查重），并且在「绑定已有策略」的下拉框里直接显示：套件级 `<套件名>-<条件组名>`（如 `路由器监控-常规阈值`），
  模型级 `<模型中文名>-<范围>`（如 `主机-agent状态正常`、`主机-通知系统运维负责人`，通知组 `主机负责人`）。名称不超过 36 个字符（页面表单的上限）。
- 每段积木可以带 `kit`（套件名）与 `kit_version`，只作标记、不写进平台；文件开头用 `#` 注释写明来源、导入与组合步骤、该套件要注意的事；
  每段积木以「`#==== 类型：名称`」的块头开头（只是给人读的标题，导入工具报错时用它指出是哪一段）。
- 通知组的名称在整个平台上不能重复（不同模型下同名也报「名称不能重复」，232 实测）：名称要带模型名。

## 二、怎么找某个模型的积木

1. 按模型找：`ls hub/alert-policy/targets/监控目标_<模型ID>.txt`、`notify/通知策略_<模型ID>.txt`；该模型下各套件的条件文件在文末清单的「模型」列里查。
2. 列出全部积木（文件、类型、名称、模型）：`python3 development/scripts/alert_pieces.py list`；看一个文件里的积木清单：`python3 development/scripts/alert_pieces.py show <文件>`；
   按模型归并的清单（就是文末那张表）：`python3 development/scripts/alert_pieces.py table`。
3. 积木引用的指标必须由该模型上的某个套件输出（套件已导入并激活）：指标不存在时条件不会触发。拿不准时对照套件包里的 `alias_metric.json`，
   迁移来的十个套件已逐个核对过（文件头「指标核对」一行；`python3 development/scripts/migrate_alert_xlsx_to_pieces.py check` 会重算）。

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

1. 事件中心 → 告警规则 → 新建：填规则名称，选资源对象（模型）。
2. 「监控目标」处添加策略 → 绑定已有策略 → 选该模型的监控目标积木（如 `主机-agent状态正常`）。
3. 「告警条件」处逐个绑定：这个模型下各套件的告警条件积木（如 `交换机监控-常规阈值`、`交换机监控-端口状态`）。
4. 按需绑定告警丰富（指标丰富 / 资源信息丰富）、通知策略；分组压缩、通知屏蔽、通知抑制在页面上配（导入工具暂不支持这三类）。
5. 保存后在列表里启用规则。

一个模型通常只留一条启用的规则，把该模型各套件的告警条件都绑在这条规则上：同一个实例同一个指标有多个告警策略时，高优先级覆盖低优先级，
多条规则各带一套监控目标和通知策略会重复告警、重复通知。不同采集方法互斥的套件（如 metricbeat 型与 Python 型的交换机监控）只绑定实际在用的那个套件的条件。
也可以用一段 `type: rule` 的积木声明组合（名称引用其它积木），随积木一起导入，工具按顺序建好并绑定；规则默认不启用，核对后再启用。

## 五、新套件怎么把积木加进来

- 套件包里只放采集与指标定义（plugin.yaml、脚本、origin/alias/metric_set、资源发现），不再放 `alertRule/` 目录，也不再配套告警规则模板。
- 告警内容写成积木：有构建脚本的套件在脚本里定义条件，构建时调 `development/scripts/alert_pieces.py` 的 `write_pieces` 生成
  `conditions/告警条件_<套件名>.txt`（内容相同不写盘，不要手改生成的文件；改脚本后重新构建）；需要带出其它指标时再生成 `enrich/`。
  该模型还没有监控目标 / 通知策略文件、又需要缩范围或通知人时，新建 `targets/监控目标_<模型ID>.txt`、`notify/通知策略_<模型ID>.txt`（模型级，手写，文件头写明依据与核对结果）。
- 打包前跑 `python3 development/scripts/alert_pieces.py check`（整个 hub/alert-policy 都能解析、同一模型下没有重名）。
- 交付物：套件包 + 积木文件。导入说明里写明积木文件路径、每个积木的名称、绑定到哪个模型的规则、未验证项。
- 登记在 `hub/INDEX.yaml`：一个模型一条（`category: alert-policy`），`files` 列出该模型的监控目标、通知策略文件与各套件的条件 / 丰富文件；新套件在该模型那条的 `files` 里加文件、`history` 追加一行。

## 六、哪些积木是迁移来的、哪些是构建脚本生成的

- **存量迁移**（没有构建脚本的十个套件，`development/scripts/migrate_alert_xlsx_to_pieces.py` 从旧来源迁出，内容逐条未变；之后直接维护积木文件，
  `check` 子命令把积木读回与来源逐条对账）：BCS监控、BWS监控、物理服务器Redfish监控套件、主机Ping监控、存储设备SNMP监控-存储模型、物理服务器SNMP监控、
  深信服AD负载均衡器监控（来源是成品包内 alertRule JSON）；vCenter监控、主机部署实例监控、操作系统SNMP监控（来源是告警规则模板 xlsx；vCenter 与操作系统SNMP 的 xlsx
  已删且成品包内无副本，脚本内置了删除前的来源快照并记了 sha256 与所在提交）。迁移时发现的问题都写在各文件头：主机部署实例监控的 description 是从操作系统SNMP模板沿用来的、与条件不符（原样保留）；
  vCenter 描述里的「10%%」；Redfish 模板里的 `cut` 过滤器不在导入工具的已知清单里；深信服AD 成品包内 plugin.yaml 版本 1.0.3 与 hub 登记 1.0.4 不一致。
- **构建脚本生成**（有构建脚本的套件，告警条件在脚本里定义一次，构建时生成积木文件；不要手改）：路由器监控、交换机监控、光纤交换机监控、IBM MQ监控、Oracle监控、
  物理服务器IPMI监控、SVC监控套件（共 7 个文件 11 段积木、130 个条件；迁移前后逐条对账相同）。
- **没有告警内容的套件**：应用服务端口拨测从 1.0.0 起就没有任何告警条件（包里的 `alertRule/` 是空目录，也没有过告警模板），
  所以没有积木文件；构建脚本只把那个空目录从包里去掉了。通用交换机监控（metricbeat 型）1.2.5 起也不再产出告警内容，交换机模型的条件在「交换机监控」的文件里。
  要给端口拨测定条件（比如端口状态不等于正常），在它的构建脚本里加条件、生成积木，并登记到本目录。
- **手写的模型级积木**：`targets/监控目标_HOST.txt`（主机-agent状态正常）、`notify/通知策略_HOST.txt`（主机-通知系统运维负责人、通知组 主机负责人）。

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

- **告警通道的处理延迟**：232 上 2026-12-31 实测，告警通道（事件入库、通知）有一次积压了约 45 分钟（11:24–12:09 产生的事件到 12:09 才集中处理，
  积压超过约 30 分钟的事件补处理时不再发通知）。评估引擎照常产生了告警，「当前告警」列表里却看不到。验证触发时等不到告警，先分清是「没触发」还是「没处理」：
  看历史告警里事件的 time 与 insertTime 是否差很远。
- 交付参数（连续 3 个点触发、收敛 60 分钟）下的触发与解除没有单独跑：真实触发验证用的是 1 个点触发 / 解除的参数，结构、模板、绑定、通知路径完全相同
  （见「八、验证记录」）。阈值大小因环境而异，导入前按实际情况改。
- 只在 232 的一台 Linux 主机上验证过（System 默认采集任务、站内信一种通知方式）。Windows 主机、别的套件、邮件 / 短信等通知方式、通知组、分组压缩没有真实触发过。
- 通知只确认到「事件上的通知记录是已发送、接收人解析正确」，没有从用户的站内信列表里核对是否真的收到。
- 接口对名称长度（页面表单上限 36 个字符）、通知方式取值是否校验（没有试过非法值）。
- Redfish 模板里的 `cut` 过滤器在平台模板引擎里的渲染结果（导入工具预览时会提醒；它是成品包内 alertRule 原有的写法）。
- 迁移来的积木：指标引用已核对都在套件里，但各套件在目标环境是否已导入并激活、别名指标是否同名，导入前自查。
- Oracle 的「Zabbix 指标阈值比对表」：`hub/monitor-kits/Oracle监控_Zabbix指标阈值比对表_0.1.6.xlsx` 是保留下来的旧成品，构建脚本不再生成 xlsx 版，
  改成 `python3 development/scripts/build_oracle_monitor_kit.py --compare` 打印文本比对；下次升版时 hub 里那份不会自动更新。
- 物理服务器IPMI监控的 `.py` 由 `.orig` 加一段参数注入段生成（构建脚本的做法）。2026-12-31 用户确认允许这种构建方式，`validate_monitor_kit.py` 1.2.0 起把它算作同一版本源码、校验通过；规则见 `development/docs/monitor-kits/README.md`「.py 与 .orig」一节。

已经关闭的旧疑点：

- **「且」条件组的判断间隔（`granularity`）写 0 能触发**：原来担心 0 与页面上新建的 60 不等价。232 实测：判断间隔 0 的「且」策略在规则启用后
  第 2 个采集点（约 10 分钟后）就首报了。路由器监控、交换机监控、光纤交换机监控的五个「且」积木保持 0 不动。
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

## 提醒：存量套件包内仍带 alertRule

2026-12-31 之前入库的成品包（`hub/monitor-kits/*.zip`）不重打，其中 BCS监控套件、BWS监控套件、物理服务器Redfish监控套件、主机Ping监控、存储设备SNMP监控、物理服务器SNMP监控、
深信服AD负载均衡器监控、交换机监控、光纤交换机监控、路由器监控、SVC监控套件 的包里仍带 `alertRule/*.json`：激活套件时平台会据此自动生成一条默认不启用的告警规则
（含监控目标与条件策略）。用积木方式时不要再启用那条自动生成的规则——导入积木、自己组合规则；这些套件下次升版时按新流程去掉包内 `alertRule/`。
其余套件（IBM MQ监控、Oracle监控、vCenter监控、主机部署实例监控、应用服务端口拨测、物理服务器IPMI监控、通用交换机监控）包里没有 alertRule 文件
（应用服务端口拨测 的包里只有一个空的 `alertRule/` 目录），激活不会生成规则。

## 清单：模型 → 套件 → 积木文件（脚本生成，别手改）

| 模型 | 套件 | 积木文件 | 积木 | 怎么来的 |
|---|---|---|---|---|
| BCS@ONEMODEL | BCS监控 | `conditions/告警条件_BCS监控.txt` | BCS监控-实例通用告警（告警条件，6 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| BWS@ONEMODEL | BWS监控 | `conditions/告警条件_BWS监控.txt` | BWS监控-实例通用告警（告警条件，6 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| IBMMQ@ONEMODEL | IBM MQ监控 | `conditions/告警条件_IBM MQ监控.txt` | IBM MQ监控-常规阈值（告警条件，19 个条件） | 构建脚本 `build_ibmmq_monitor_kit.py` 生成 |
| ORACLE@ONEMODEL | Oracle监控 | `conditions/告警条件_Oracle监控.txt` | Oracle监控-常规阈值（告警条件，55 个条件） | 构建脚本 `build_oracle_monitor_kit.py` 生成 |
| STORAGE@ONEMODEL | SVC监控套件 | `conditions/告警条件_SVC监控套件.txt` | SVC监控套件-常规阈值（告警条件，11 个条件） | 构建脚本 `build_svc_monitor_kit.py` 生成 |
| STORAGE@ONEMODEL | 存储设备SNMP监控-存储模型 | `conditions/告警条件_存储设备SNMP监控-存储模型.txt` | 存储设备SNMP监控-常规阈值（告警条件，4 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| HOST | System | `conditions/告警条件_System.txt` | System-CPU使用率（告警条件，1 个条件） | 手写（套件级） |
| HOST | System | `conditions/告警条件_System.txt` | System-内存使用率（告警条件，4 个条件） | 手写（套件级） |
| HOST | System | `conditions/告警条件_System.txt` | System-文件系统使用率（告警条件，4 个条件） | 手写（套件级） |
| HOST | 主机Ping监控 | `conditions/告警条件_主机Ping监控.txt` | 主机Ping监控-可达性与丢包（告警条件，2 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| HOST | 主机部署实例监控 | `conditions/告警条件_主机部署实例监控.txt` | 主机部署实例监控-常规阈值（告警条件，8 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| HOST | 操作系统SNMP监控 | `conditions/告警条件_操作系统SNMP监控.txt` | 操作系统SNMP监控-常规阈值（告警条件，5 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| HOST | —（模型级） | `enrich/资源信息丰富_HOST.txt` | 主机-操作系统与所属系统（资源信息丰富，2 个字段） | 手写（模型级） |
| HOST | —（模型级） | `notify/通知策略_HOST.txt` | 主机-通知系统与主机负责人（通知策略，2 档通知） | 手写（模型级） |
| HOST | —（模型级） | `notify/通知策略_HOST.txt` | 主机-通知系统运维负责人（通知策略，3 档通知） | 手写（模型级） |
| HOST | —（模型级） | `notify/通知策略_HOST.txt` | 主机负责人（通知组，self_fields ['owner']） | 手写（模型级） |
| HOST | —（模型级） | `rules/告警规则_主机基础资源告警.txt` | 主机基础资源告警（告警规则，3 组条件） | 手写（模型级） |
| HOST | —（模型级） | `targets/监控目标_HOST.txt` | 主机-agent状态正常（监控目标，按条件筛选） | 手写（模型级） |
| CLOUD_PROVIDER@ONEMODEL | vCenter监控 | `conditions/告警条件_vCenter监控.txt` | vCenter监控-常规阈值（告警条件，16 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| SWITCH@ONEMODEL | 交换机监控 | `conditions/告警条件_交换机监控.txt` | 交换机监控-常规阈值（告警条件，17 个条件） | 构建脚本 `build_switch_monitor_kit.py` 生成 |
| SWITCH@ONEMODEL | 交换机监控 | `conditions/告警条件_交换机监控.txt` | 交换机监控-端口状态（告警条件，2 个条件） | 构建脚本 `build_switch_monitor_kit.py` 生成 |
| FIBERCHANNEL_SWITCH@ONEMODEL | 光纤交换机监控 | `conditions/告警条件_光纤交换机监控.txt` | 光纤交换机监控-FC端口状态（告警条件，2 个条件） | 构建脚本 `build_fc_switch_monitor_kit.py` 生成 |
| FIBERCHANNEL_SWITCH@ONEMODEL | 光纤交换机监控 | `conditions/告警条件_光纤交换机监控.txt` | 光纤交换机监控-常规阈值（告警条件，19 个条件） | 构建脚本 `build_fc_switch_monitor_kit.py` 生成 |
| FIBERCHANNEL_SWITCH@ONEMODEL | 光纤交换机监控 | `conditions/告警条件_光纤交换机监控.txt` | 光纤交换机监控-接口状态（告警条件，2 个条件） | 构建脚本 `build_fc_switch_monitor_kit.py` 生成 |
| LOADBALANCER@ONEMODEL | 深信服AD负载均衡器监控 | `conditions/告警条件_深信服AD负载均衡器监控.txt` | 深信服AD负载均衡器监控-常规阈值（告警条件，23 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| PHYSICAL_SERVER@ONEMODEL | 物理服务器IPMI监控 | `conditions/告警条件_物理服务器IPMI监控.txt` | 物理服务器IPMI监控-常规阈值（告警条件，5 个条件） | 构建脚本 `build_ipmi_monitor_kit.py` 生成 |
| PHYSICAL_SERVER@ONEMODEL | 物理服务器Redfish监控套件 | `conditions/告警条件_物理服务器Redfish监控套件.txt` | 物理服务器Redfish监控-温度状态（告警条件，1 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| PHYSICAL_SERVER@ONEMODEL | 物理服务器Redfish监控套件 | `conditions/告警条件_物理服务器Redfish监控套件.txt` | 物理服务器Redfish监控-设备健康状态（告警条件，6 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| PHYSICAL_SERVER@ONEMODEL | 物理服务器SNMP监控 | `conditions/告警条件_物理服务器SNMP监控.txt` | 物理服务器SNMP监控-资源阈值告警（告警条件，4 个条件） | 存量迁移（migrate_alert_xlsx_to_pieces.py） |
| ROUTER@ONEMODEL | 路由器监控 | `conditions/告警条件_路由器监控.txt` | 路由器监控-常规阈值（告警条件，17 个条件） | 构建脚本 `build_router_monitor_kit.py` 生成 |
| ROUTER@ONEMODEL | 路由器监控 | `conditions/告警条件_路由器监控.txt` | 路由器监控-端口状态（告警条件，2 个条件） | 构建脚本 `build_router_monitor_kit.py` 生成 |
