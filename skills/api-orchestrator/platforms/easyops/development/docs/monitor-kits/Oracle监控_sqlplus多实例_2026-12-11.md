# Oracle 监控套件：sqlplus 多实例发现与 Zabbix 对齐（2026-12-11）

## 结论

- 新增套件「Oracle监控」0.1.4（0.1.1 补缓存目录回退；0.1.2 把连接地址参数放开可改；0.1.3 探测与连接改用监听器实际监听地址并加 DEBUG 不入库提醒；0.1.4 数据库指标不再依赖进程列表里有没有本地监听器，均升版重新导入）：`simple-script / metric_sampler / agentType=easyops`，关联现网内置受保护模型 `ORACLE@ONEMODEL`（不修改模型）。通过 sqlplus 连接 Oracle（本地或远端），120 个原始指标、17 个指标集、55 条告警条件。
- 多实例发现依据 CMDB 实例的 `processList`：平台按进程展开为多个 paramGroup，脚本对每个进程各跑一次，**实例名取自进程 cmdline、sqlplus 执行用户取自进程 `user`、端口取自进程 `ports`**。
- 指标与告警逐条对齐 Zabbix 5.4 导出的 6 个 Oracle 模板：108 个监控项 key（95 叶子 + 13 容器）、64 条触发器事实全部映射，另有 22 个补充指标和 12 条补充告警条件。
- 兼容基线 **Oracle 19.0（19c）**，由用户确认；更低版本未验证。
- **仅支持 Linux 执行节点**。Oracle 官方同时支持 Windows 和 Linux，本套件按用户确认首版只做 Linux（两条参考实例都是 Linux；沙箱没有 Windows 环境可验证）。Windows 版需要另做进程枚举（无 `/proc`）、`su` 替代、路径与编码适配，不能把 Linux 实现直接推广。
- 验证边界：全部为离线验证（sqlplus/lsnrctl 回放桩、Python 2 静态检查、包结构校验、Zabbix 覆盖回归）。`.24` 环境里两条参考实例只是导入的参考数据（没有对应 HOST 记录和执行 Agent），**尚未在真实 Oracle 19c 实例上执行采集**。

## 参考实例与进程形态

2026-12-11 实查 `ORACLE@ONEMODEL`（192.168.110.24 / org 1888），两条实例为国库集中支付的 19c RAC 节点，`processList` 里只有 grid 用户的监听进程：

| 实例 | ip | installPath | version | 进程（cmdline / user / ports） |
|---|---|---|---|---|
| 66252854df839 | 9.132.63.142 | /u01/app/19.0.0/grid | 19.0.0 | `tnslsnr ASMNET1LSNR_ASM` / grid / 1525；`tnslsnr LISTENER` / grid / 1521, 12761 |
| 66252854df771 | 9.132.63.143 | /u01/app/19.0.0/grid | 19.0.0 | `tnslsnr ASMNET1LSNR_ASM` / grid / 1525；`tnslsnr LISTENER_SCAN1` / grid / 23831, 1521；`tnslsnr LISTENER` / grid / 1521, 13413 |

实例属性 `ports` 是字符串数组，`processList` 元素字段为 `cwd/cmdline/pname/ports/user`（`confPath`、`logPaths` 可缺省），`cmdline` 第一个 token 是绝对路径，`cwd` 形如 `/u01/app/grid/crsdata/<host>/core`。

进程分类与采集范围：

| 进程 | kind | 实例名（instanceName 维度） | 数据库指标 |
|---|---|---|---|
| `tnslsnr <NAME>`，NAME 非 SCAN/ASM | listener | NAME | 采集：按 lsnrctl 注册的非 ASM 实例逐个连接 |
| `tnslsnr ASMNET*LSNR_ASM` | listener_asm | NAME | 自己不连库；本机执行时回退到本机承担数据库实例的监听器（0.1.4） |
| `tnslsnr LISTENER_SCAN*` | listener_scan | NAME | 同 ASM 监听器（0.1.4） |
| `ora_pmon_<SID>`、`oracle<SID>` | instance | SID | 采集该 SID；SID 以 `+` 开头（ASM 实例）不采集 |
| 其他 | other | — | 跳过，输出 `[]` |

任务参数 `serviceName` / `instanceName` 一旦填写，对所有监听器与实例进程生效并强制采集数据库。`instanceName` 同时覆盖维度值。

平台把 `processList` 的每个元素展开成一个参数组：一条实例有 N 个进程，脚本就执行 N 轮，每轮只拿到一个进程（单 dict JSON）。回放日志里的 `items: 1` 即如此。

## 采集链路

1. **参数**：`$.instanceId / $.ip / $.processList / $.installPath / $.sid / $.ports` 六个动态参数（值缺失时平台丢弃该参数，脚本均有回退），加 22 个手填或可见参数。
   - **按监听器实际地址探测和连接（0.1.3，真机日志纠正）**：真机 db2 的 ASM 监听器 `ASMNET1LSNR_ASM` 由 lsnrctl 报出的端点是 `HOST=163.163.163.2 PORT=1525`（私网地址），旧逻辑拿实例主机 IP `9.132.63.143:1525` 做 TCP 探测，得到 Connection refused 并误报 PORT_UNREACHABLE。现在监听器目标先取 `lsnrctl status`，解析 `(ADDRESS=(PROTOCOL=tcp)(HOST=…)(PORT=…))` 端点（tcps 不取；HOST 为空表示监听本机全部地址）：每个端口的探测地址按端点走；连接地址依次按「手动填过 → 用手动值」「端点在实例 IP / 本机主机名上或监听全部地址 → 用实例 IP」「只在别的地址上监听 → 用那个地址」选择。远程执行拿不到 lsnrctl 时仍用任务里的地址。指标维度 `hostIp` 不随自动选择变化，结论行与 `[TRACE] listener.address` 会写出实际用的地址和原因。
   - **连接地址可改（0.1.2，用户要求）**：有的 Oracle 监听不在主机 IP 上（VIP、SCAN IP）。`hostIp`（显示名「数据库地址(监听IP)」）默认 `$.ip`、`display=true`，在任务参数里可手动改成监听实际监听的地址，sqlplus 和 TCP 探测都用它，指标维度 `hostIp` 也记它。另设隐藏参数 `instanceIp`（`$.ip`）只用于判断执行节点是否数据库主机——如果仍拿改过的连接地址判断，SCAN 地址会让本机 Agent 被当成远程，`lsnrctl`、监听进程数和日志关键字全部不采。`instanceIp` 未注入（旧任务、手工运行）时退回连接地址。排除类正则（`tablespaceExclude`、`dbNameExclude`）被注入为空串表示使用者主动清空，不再回退默认值。
2. **端口**：`port` 参数 > 进程 `ports`（含 1521 优先，否则取最小）> 实例 `ports` > 1521。对进程全部端口做 TCP 探测（单端口 3 秒）。
3. **监听器**（执行节点是数据库主机时）：`/proc` 按 `tnslsnr <监听名>` 计数；`su - <user> -c "<ORACLE_HOME>/bin/lsnrctl status <监听名>"`，解析运行状态、运行时长、TCP 端口、监听日志路径和已注册的服务/实例。执行用户不存在于执行节点或 Agent 无权 `su` 时回退 Agent 当前用户。
4. **连接目标**：`serviceName` > `instanceName` > 实例进程的 SID > 实例 `sid` 属性 > lsnrctl 注册的非 ASM 实例（READY 优先）> 本机 `ora_pmon_<SID>`。连接串为内联 TNS 描述符，不依赖 tnsnames.ora。
5. **预检**：`sqlplus -S -L /nolog`，stdin 里 `CONNECT` + 一条只读查询，超时 `preflightTimeout`（默认 5 秒）。失败即跳过本轮全量采集并输出 `oracle_ping=0 / oracle_collect_success=0 / oracle_last_error_code`；认证类失败（ORA-01017/28000/28001）写入退避标记，`authBackoffSeconds`（默认 600 秒）内不再登录，避免触发 Oracle 账号锁定。
6. **主查询**：一次 sqlplus 会话跑完 19 个 `@@BEGIN/@@END` 标记段，每段独立（`WHENEVER SQLERROR CONTINUE`），单段失败只丢该段指标并计入 `oracle_metric_error_count`。字段分隔符 `CHR(31)`，状态文本到数值编码的映射在脚本里完成，SQL 只输出原始值。
7. **去重**：同一数据库实例（实例 ID + 主机 + 端口 + SID/服务名 + 账号）的多个进程组在 `dedupeWindowSeconds`（默认 10 秒）内只真实采集一次，其余进程组复用结果。标记文件放 Agent 基目录 `EASYOPS_BASE_PATH/oracle_monitor_cache/`；该目录建不出来或不可写时依次回退系统临时目录，全部不可用只关闭缓存（不去重、不记退避），不影响采集。
8. **日志关键字**：主机级指标，每个 CMDB 实例每轮只扫一次。显式 `logPaths` 优先；否则按执行用户 `ORACLE_BASE`、lsnrctl 监听日志路径、进程 `cwd`、`/etc/oratab` 推导 ORACLE_BASE，匹配 `<base>/diag/crs/*/crs/trace/alert.log`、`<base>/diag/{rdbms,asm}/*/*/trace/alert_*.log` 和 `/home/*/rman_*.log`。读取每个文件末尾 256KB，统计近 `logWindowMinutes`（默认 10 分钟）内的命中条数；多行条目的续行沿用上一条时间戳，支持 ADR（`2026-12-11T10:00:00.123456+08:00`）和 CRS alert.log（`2026-12-11 10:00:00.123`）两种时间格式。

平台机制（源码 `easy_metric_sampler/collector/easyops.go`）：`$.processList` 展开的多个 paramGroup 逐组顺序执行脚本，**任一进程组输出非法 JSON 就判该实例的指标失败**，所以非 Oracle 进程必须输出 `[]` 而不是报错文本。

### 真机首轮回放（2026-12-14，客户环境 db2，CPython 2.7.18 / root）

用户提供的 `Oracle采集失败日志.log` 是 `ASMNET1LSNR_ASM` 进程组的 DEBUG 输出（套件 0.1.2）。读出的事实：

- 平台采集状态为 `metric status success: 0, no data: 0, failed: 1`，错误是 `json unmarshal data failed: invalid character 'C'`——任务开着 DEBUG，stdout 以 `COLLECT_ERROR:` 开头，平台无法解析，该轮指标不入库。DEBUG 只能用于取诊断，取完必须改回 ERROR；0.1.3 起把这句话写在 DEBUG 输出第一行和诊断里。
- 该进程组按设计不采集数据库指标（ASM 监听器），输出 21 个指标、未输出 99 个数据库指标；数据库指标由本地监听器 `LISTENER` 进程组产出，该进程组的输出不在日志里，数据库指标为什么没数据无法从这份日志判断。
- `su - grid`、`lsnrctl status` 解析（4 个服务 / 8 个实例）、告警日志自动发现（CRS、+ASM2、assp2 三个 alert.log）在真机上工作正常；本机 pmon 扫描得到 `assp2`（19c 的 ASM 后台进程名是 `asm_pmon_+ASM2`，不会被当成数据库实例，符合预期）。
- 误报：PORT_UNREACHABLE，见上「按监听器实际地址探测和连接」。
- 这一轮只输出 21 个指标是设计使然，但暴露了两个盲区：① debug 接口对每台执行主机只回一段 stdout（`collector_service/agent_job/assign_job.go` 的 `formatDebugResp`：每个 `CollectNowV2` 响应一个 `Data`），进程有多个时界面上只看得到其中一轮，0.1.3 及以前恰好是 ASM 监听器那一轮，数据库采集所在的那一轮看不到；② 数据库指标完全依赖进程列表里有本地监听器且那一轮执行成功。0.1.4 把这两点一起改掉（见下「数据库指标不依赖本地监听器进程」）。

### 数据库指标不依赖本地监听器进程（0.1.4，用户确认保留 processList）

平台按 `processList` 的元素数决定执行轮数，每轮只拿一个进程（`collector_service/agent_job/cmdb_path_helper/param_extract.go`：数组逐元素展开成参数组）。`processList` 继续保留两个职责：决定跑几轮、限定每个监听器自己的指标范围（每个进程的那一轮输出它自己的监听器指标）。数据库指标改成不依赖它：

- `db_role` 返回 `own / fallback / off`：自己就是数据库监听器、实例进程，或显式配置了 serviceName / instanceName 时为 `own`，沿用原逻辑；自己是 ASM / SCAN 监听器时为 `fallback`。
- `fallback` 且本机执行：`proc_scan` 找出主机上全部监听器名，排除 SCAN / ASM，逐个 `lsnrctl status`，取注册了非 ASM 实例的作为「承担数据库实例的监听器」；连接地址按该监听器的端点选（`listener_addresses`），端口优先 1521、否则最小。
- 同实例去重键改为 实例 ID + 实例主机 IP + SID/服务名 + 监控账号，不含监听器名、连接地址和端口：同一数据库实例不管由哪个监听器、哪一轮采到都是同一个目标。先执行的进程组真正连库，并把结果（成功或失败）连同维度写入缓存；后续进程组复用。失败也缓存，是为了同一轮里不重复尝试（否则 ASM、SCAN、LISTENER 三轮各试一次）。采集间隔小于去重窗口（默认 10 秒）时会复用上一轮结果，这个约束原本就有。
- 数据库指标行和状态行的维度统一按「承担该实例的监听器」记（`instanceName` 是该监听器名），与由哪一轮采到无关；监听器自己的指标仍按各轮自己的进程记。
- 回退模式找不到承担数据库实例的监听器（例如只跑 ASM 的主机）或未填账号时不报失败、不输出数据库状态——承担该实例的监听器那一轮会报，避免同一问题在多个监听器名下重复告警。远程执行时 ASM / SCAN 不采集数据库，行为不变。
- 执行用户没有改：仍取进程的 `user`（保留 processList 后每轮都有）。
- 回归：单元层 mock 真正连库的 `_collect_db_once`，让去重键、缓存、失败复用逻辑真实执行；另有一个端到端用例用一个命令行改名为 `tnslsnr` 的假进程冒充本地监听器，整脚本跑通「进程列表第一个是 ASM 监听器」的场景——那一轮输出 110 个指标，结论行写出「经监听器 LISTENER」。尚无真机证据。

## Oracle 19.0 兼容基线

SQL 引用的数据字典对象全部在 19c 内，回归测试 `Oracle19cCompatibilityTest` 固化了白名单（对象 + 带别名的列），改动 SQL 引入白名单外的对象会直接失败：

- 动态性能视图：`v$instance`、`v$sysmetric`、`v$system_parameter`、`v$session`、`gv$session`、`v$active_session_history`、`v$osstat`、`v$pgastat`、`v$sgastat`、`v$recovery_file_dest`、`v$restore_point`、`v$process`、`v$datafile`、`v$log`、`v$database`、`v$pdbs`、`v$archive_dest`、`v$parameter`、`gv$sort_segment`、`v$asm_diskgroup`
- 字典视图：`dba_users`、`dba_data_files`、`dba_tablespaces`、`dba_free_space`、`dba_temp_files`
- SQL*Plus 选项：`WHENEVER SQLERROR/OSERROR CONTINUE`、`SET DEFINE OFF`、`LINESIZE 32767` 等，均为 19c sqlplus 支持

现网佐证：导出里两台 19.0.0.0.0 EE 主机上，对应这些查询的叶子监控项全部有值（`oracle.instance_name`=assp1/assp2、`oracle.user.info`=999、表空间/FRA/PGA/SGA/会话等）；`oracle.asm_*` 在这两台主机上一条都没发现到，说明监控账号在该客户环境没有 ASM 磁盘组视图权限——套件里 ASM 段无权限时只丢该段。

监控账号授权（最简）：`CREATE SESSION` + `SELECT_CATALOG_ROLE`，再对 `dba_users`、`dba_data_files`、`dba_tablespaces`、`dba_free_space`、`dba_temp_files` 授 `SELECT`。`v$active_session_history` 属诊断包，`v$asm_diskgroup` 通常需在 ASM 实例授权，两者为可选。

语法保险：20 段 SQL（19 段主查询 + 预检）用 Oracle 方言解析器（sqlglot 30.40，开发期一次性检查，装在仓库 `tmp/` 下，不进套件依赖）逐段解析通过，引用对象与白名单一致；只证明语法成立，不证明对象权限与列语义。

未验证项：真实 19c 实例上的 SQL 执行、sqlplus 19c 客户端的实际输出格式、lsnrctl 19c 实际输出。回放样本按 19c 格式手工构造。

## 指标与告警对齐

数据源 `apps/zabbix-template-export/zabbix54_20261112_144121_866000`，提取事实固化在 `development/tests/monitor-kits/fixtures/oracle/zabbix_facts.json`（生成脚本同目录）。6 个模板：Oracle by ODBC、Oracle by Zabbix Agent 2、Oracle by ODBC 11G RAC-shuiwu、Oracle by ODBC 11G 节点监控-shuiwu、TEMP_PBC_DB_ORACLE_BASE_Agent2、TEMP_PBC_DB_ORACLE_LOG。

- 监控项：108 个 key 全部映射。13 个主监控项容器按其叶子指标逐行对应；Agent2 与 ODBC 的同义指标（`oracle.datafiles.stats` / `oracle.db_files_count` 等）映射到同一个套件指标；`oracle.session.active1/2`、`inactive1/2` 以 `racNode` 维度承载全部节点；字符项（实例名、主机名、版本）以 CRC32 数值签名承载。
- 触发器：64 条事实全部映射到 55 条条件。Zabbix `min/max(5m)` 的阈值类条件落为 `alertCount=3 / detectWindow=3`（采集间隔 1 分钟即持续 3 分钟，比 Zabbix 的 5 分钟触发更早；阈值相同，不会少报），`last()` 落为单点；`proc.num.max(#3)=0`、`net.tcp.service.max(#3)=0`（最近 3 次均为 0）落为单点，灵敏度不低于 Zabbix。
- 窗口取 3 而不是照搬 5：平台侧（`alert_service` 源码、proto 注释）只确认了「detect_window 个时间窗内命中 alert_count 个点」的语义和级别枚举 info/warning/critical，没有窗口范围约束的证据；Hub 既有模板（含平台导出底版）的条件窗口和模板级「告警命中个数 / 告警判断窗口」格最大都只用到 3。3 点在已验证的导入范围内；要与 Zabbix 的 5 分钟逐点对齐，把构建脚本的 `WZ` 改成 `(5, 1, 5)` 并同步模板级两格，但窗口 5 未经前端 Excel 导入验证。
- 级别：信息→info，警告→warning，一般严重/严重/灾难→critical；同一条件对应多条事实时取最高级别。
- 特殊处理：
  - `oracle.tbs_used_pct`（已分配/最大）在官方和 PBC 模板里 >90 同时配了警告和一般严重（宏 `TBS.USED.PCT.MAX.WARN` 与 `TBS.UTIL.PCT.MAX.HIGH` 默认都是 90），同阈值只能取最高级别，落为 `critical@90`。
  - 税务复合条件（`tbs_used_pct>90 且 tbs_allow_free_bytes<=30GB` 警告、`>=90 且 <=10GB` 严重）落为派生指标 `oracle_tbs_extent_alarm_level`（0/1/2）。Zabbix 严重条件引用的宏名 `{$EXTENT_WARN_FULL_FREE_BYTES}` 在模板里不存在，按 `{$EXTENT_FULL_FREE_BYTES}`（10GiB）落地。
  - `force_logging=0 且 log_mode=1` 落为派生指标 `oracle_force_logging_off_in_archivelog`。
  - `inactive>=3000`：平台没有 `>=` 条件，计数为整数，用 `bigger_than 2999` 等价表达。
  - 监控账号密码到期宏 `{$ORACLE.EXPIRE.PASSWORD.MIN.WARN}` 被导出脱敏，取官方默认 7 天。
  - 无数据触发器（信息/警告/灾难三档）以 `oracle_collect_success equal 0 → critical` 承载。
  - 日志关键字 10 条（`logrt.nodata(5m)=0`）对应 10 个日志指标，窗口 10 分钟覆盖 Zabbix 5 分钟采集 + 5 分钟驻留。
- 比对表：`Oracle监控_Zabbix指标阈值比对表_0.1.4.xlsx`（监控项比对 / 触发器比对 / 套件指标 / 告警规则 / Zabbix宏默认值 五页），与指标定义、告警模板出自同一份构建数据。

## DEBUG 诊断协议（2026-12-11 用户立规）

`logLevel=DEBUG` 时 stdout 按 `COLLECT_ERROR:` 协议整体输出，前端任务输出直接可见，**要求详尽到一眼看出报错和修改方案**：

```
COLLECT_ERROR:
[VERDICT] 采集失败：1 个进程目标、1 个数据库实例中 1 个失败。
[VERDICT] LISTENER（本地监听器，端口 1521）；监听器运行中；端口 TCP 不可达；数据库实例 assp1 采集失败（ORA-01017）
[DIAGNOSIS] 1. [ERROR] ORA-01017
[DIAGNOSIS]    症状: … / 原因: … / 处理: …
[TRACE] 12:07:55 target.run_user sqlplus/lsnrctl 执行用户：grid（来源：进程 processList.user；Agent 当前用户 root）
[TRACE] 12:07:55 db.resolve_targets 连接目标：assp1（来源：lsnrctl status 注册实例）
[DEBUG] {"stage": "command.start", "argv": [...], "timeout": 5, ...}      # 结构化事件（中文为 \uXXXX 转义）
[OUTPUT] <<< sqlplus.main.assp1.stdin                                     # 命令 stdin（SQL 全文，口令为 <redacted>）
| CONNECT zabbix_mon/"<redacted>"@(DESCRIPTION=...)
[OUTPUT] >>> …
[OUTPUT] <<< lsnrctl.status.stdout                                        # 命令原始输出，不截断
[SUMMARY] version=0.1.1 … metrics=110/120 missing=10 problems=1 elapsed=0.13s
[SUMMARY] 未输出 10 项（日志：…）：oracle_log_crs_1607, …
METRICS:
[{...指标 JSON...}]
```

- 第一行固定提醒：`[VERDICT] 当前为 DEBUG 诊断模式：输出不是纯 JSON，平台不会入库（前端会报 json unmarshal data failed: invalid character 'C'）；排查完请把任务参数 logLevel 改回 ERROR。` 并配一条 INFO 诊断（`DEBUG_MODE`）。
- `[VERDICT]` 置顶：成功还是失败、哪个目标（含实际探测与连接地址）、哪个数据库实例、什么错。
- `[DIAGNOSIS]` 按严重度排序（ERROR > WARN > INFO），每条必须有症状、原因、处理三行；同一问题重复出现只累计次数。内置诊断覆盖：认证失败/账号锁定/密码过期、TCP 超时、无监听、SID 或服务名不被监听器认识、实例不可用、未填账号、解析不出连接目标、找不到 sqlplus/lsnrctl、执行用户不存在或无权 `su`、端口不通、SQL 段权限不足（附授权语句）、sqlplus 超时/输出不可解析、日志找不到或无读取权限、参数非法。
- `[TRACE]` 每步一行明文叙事（UTF-8 中文）：执行节点是否数据库主机、每次 TCP 探测结果、执行用户及来源、工具定位结果、每条命令的执行与完成（返回码/耗时/行数）、监听器解析摘要、是否采集数据库及原因、连接目标及来源、预检结果、SQL 段解析汇总、去重/退避命中、本轮汇总。监控脚本源码必须保持 `ensure_ascii=True`（校验器拦截），JSON 行里的中文只能是转义形式，所以叙事单独出明文行。
- `[DEBUG]` 单行 JSON 事件：参数快照、进程解析与分类依据、实例名/用户/端口来源、工具探测候选与选中项、每条命令的 argv/超时/返回码/耗时、SQL 段解析行数与错误。
- `[SUMMARY]` 按原因分组列出未输出的指标。
- 密码只以 `<len=N>` 出现，CONNECT 行固定为 `<redacted>`；任何级别不输出密码，不写 stderr，不写主机侧日志文件。
- INFO/WARN/ERROR 成功路径 stdout 保持纯 JSON 数组。顶层致命错误在任何级别都输出 `COLLECT_ERROR:` + `[ERROR] [main]` 函数标记 + 完整 traceback + 诊断，退出码 0。

## 离线验证

```bash
cd skills/api-orchestrator/platforms/easyops/development
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests/monitor-kits -p 'test_oracle_monitor*.py'   # 77 项
ORACLE_TEST_PYTHON=<pypy 路径> PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests/monitor-kits -p 'test_oracle_monitor*.py'   # 采集脚本放到 Python 2.7 下跑同一套
python3 scripts/py2check.py monitor-kits/oracle-monitoring/src/oracle_monitor.orig
python3 scripts/build_oracle_monitor_kit.py --check                 # Zabbix 覆盖自检
python3 scripts/validate_monitor_kit.py monitor-kits/oracle-monitoring
```

- 回放桩：`tests/monitor-kits/fixtures/oracle/home/bin/{sqlplus,lsnrctl}`，按 stdin 里的 `PROMPT @@BEGIN <段>` 回放 `sqlplus/sections.json`；样本取值参照现网两台 19c 主机的真实量级。测试临时目录建在仓库 `tmp/` 下，`TMPDIR` 指向它，不写项目外文件。
- 回归覆盖：参考实例三条监听进程回放、表空间派生值与告警级别、RAC 节点会话、PDB/归档/ASM、远端模式、端口探测、认证失败退避、预检失败不执行主查询、连接超时上界、sqlplus 缺失、SQL 段权限隔离、同实例去重、日志窗口与自动发现、DEBUG 协议与密码不出现在输出、参数错误的 traceback 与处理建议、19c 白名单、Zabbix 覆盖、定义文件与构建脚本一致、告警模板与比对表、ZIP 结构。
- 随机顺序三轮通过，用例间无依赖。
- 真实 Python 2.7：沙箱没有 python2，下载 PyPy 2.7.18（7.3.17）到仓库 `tmp/` 后，用 `ORACLE_TEST_PYTHON=<pypy 路径>` 把采集脚本放在 py2 下跑完同一套回放（桩与测试运行器仍在 py3）。静态检查（`py2check.py`）之外的唯一 py2 佐证来自这里；Agent 实际使用的是 CPython 2.7，不是 PyPy。

## 开发期踩坑

1. 拼给 sqlplus 的连接行漏了 `CONNECT ` 关键字——回放桩直接拒绝才暴露，真机同样会失败。没有真实数据库时，桩必须校验 CONNECT 语法而不是见到口令就放行。
2. 归档目的地的错误文本字段里带 `ORA-12541`，被整段正则当成 SQL 执行错误。数据行必含 `CHR(31)`，错误码只在段外行和段内非数据行里识别。
3. RMAN 日志 glob 模板有一项不含 `%s`，统一做字符串格式化时 `TypeError` 崩溃——日志自动发现用例补上后才抓到。
4. 排除类正则参数被清空后仍回退默认值，使用者无法取消排除。
5. 补丁式修改在文件里留下了两份同名的顶层定义，后者静默覆盖前者；已加 AST 守卫测试（顶层函数/类/常量唯一）。
6. 结果缓存最初落在系统临时目录，开发冒烟时写到了项目外；改为优先 Agent 基目录，开发与测试一律 `TMPDIR` 指向仓库 `tmp/`。
7. 去重缓存与日志扫描都用缓存文件，TTL 必须远小于采集周期（默认 10 秒），否则下一轮会复用上一轮结果。
8. py2 下 JSON 序列化前对文本做了 `unicode_escape`，反斜杠被二次转义，中文字段值输出成字面量 `\uXXXX`——py3 回放和静态检查都发现不了，用 PyPy 2.7 跑同一套回放才暴露（63 项里 2 项失败）。修复：文本先解码成 unicode 直接交给 `json.dumps(ensure_ascii=True)`；人读的叙事另出 `[TRACE]` 明文行，`[OUTPUT]` 原文按 UTF-8 原样输出。
9. `get_param` 最初直接返回环境变量字节串：py2 下带中文的参数值（如 `collectDatabase=是`）和含非 ASCII 的 ip 在拼接诊断消息时会 `UnicodeDecodeError`。取参入口统一解码成文本。

## 导入验收记录（192.168.110.24 / org 1888，2026-12-11）

| 步骤 | 结果 | 证据 |
|---|---|---|
| 同名查重 | 0 个同名套件，按新建导入（`upsert=false`） | `_COLLECTOR_EASYOPS_PLUGIN` name=Oracle监控 查询为空 |
| 0.1.0 导入 | `code=0`，`instanceId=66254bebd119d`，`agentType=easyops` | `POST /api/v1/plugin/import`（curl -F 直连 8151） |
| 0.1.0 激活 | `code=0`，`totalStatus=success`，6 类资源全部 success | `kit.activate --endpoint frontend --insecure`，`notRequireJob=true, needUpdateJob=false` |
| 升级到 0.1.1 | `code=0`，`instanceId` 不变，`packageVersion=0.1.1` | `PUT /api/v1/plugin/import_update/66254bebd119d`；口令参数 `isFromSecret/isEncrypt` 与 `secretName` 保留 |
| 0.1.1 激活 | `code=0`，`totalStatus=success`，metricSet 120，其余资源类 count=0（collectorJob count=1 仅为资源类别计数） | 同上 |
| 升级到 0.1.2 | `code=0`，`instanceId` 不变，`packageVersion=0.1.2`，28 个参数（`hostIp` 可见、`instanceIp` 隐藏），口令参数标志保留 | `PUT /api/v1/plugin/import_update/66254bebd119d`（升级前复核：12 个任务均不引用本套件） |
| 0.1.2 激活 | `code=0`，`totalStatus=success`，6 类资源全部 success，metricSet 120 | 同上。注：第一次激活因执行目录不在部署根（鉴权配置按 `$PWD/.api-orchestrator` 解析）在 `auth_load` 阶段失败、未发出请求，回到 `/workspace` 重跑成功 |
| 升级到 0.1.3 | `code=0`，`instanceId` 不变，`packageVersion=0.1.3`，28 个参数，口令参数标志保留 | `PUT /api/v1/plugin/import_update/66254bebd119d`（升级前复核：12 个任务均不引用本套件） |
| 0.1.3 激活 | `code=0`，`totalStatus=success`，6 类资源全部 success，metricSet 120 | 同上，在 `/workspace` 下执行 |
| 升级到 0.1.4 | `code=0`，`instanceId` 不变，`packageVersion=0.1.4`，28 个参数，口令参数标志保留 | `PUT /api/v1/plugin/import_update/66254bebd119d`（升级前复核：12 个任务均不引用本套件） |
| 0.1.4 激活 | `code=0`，`totalStatus=success`，6 类资源全部 success，metricSet 120 | 同上 |
| 远端导出核验 | `src/oracle_monitor.py`、`.orig`、`resource_discovery_define.json` 与交付源码逐字节一致 | `GET /api/v1/plugin/export/66254bebd119d`；0.1.4 脚本 sha256 `4f2f093c…949e` |
| CMDB 回读 | `status=enabled`、`relateObjectId=ORACLE@ONEMODEL`、`pluginResConfig` 1 条、`relateMetricSets` 17 条（17 个指标集名全部一致）、`aliasMetrics` 120 条 | `_COLLECTOR_EASYOPS_PLUGIN` |
| 别名指标落库 | 120 条，objectId 均为 `ORACLE@ONEMODEL`，120 条带 dims；各指标集条数与定义一致（系统指标 26、会话 10、实例信息 10、表空间 10、日志关键字 10、监听器 8、采集状态 8……） | `_COLLECTOR_ALIAS_METRIC` displayName like `Oracle-%` |
| 运行任务 | 每次升级/激活前后 `_COLLECTOR_JOB` 均为 12 条，没有一条引用本套件——未创建任务，符合约定 | `_COLLECTOR_JOB` 全量比对 |

平台行为记录：激活会把别名指标的内部 `name` 从 `<套件ID>-<指标名>` 改写成纯指标名，`GET /api/v1/plugin/metrics/list/{instanceId}` 在激活前返回 120 行、激活后返回 0 行；`plugin.detail` 的 `metricSets/aliasMetrics/alertRules` 列表也不回传。落库核对必须直接查 `_COLLECTOR_ALIAS_METRIC` 与套件实例的 `aliasMetrics/relateMetricSets` 关系，不能据这两个接口判丢失。

未验收项：
- 真实 Oracle 19c 实例采集。两条参考实例在 `.24` 没有对应 HOST 记录和执行 Agent，未建采集任务、未连过任何真实数据库。
- 告警模板《Oracle监控_告警规则模板_0.1.4.xlsx》的前端 Excel 导入。事件中心的导入入口只有前端页面，本次只做了离线结构校验（克隆自已验证可导入的底版，条件窗口不超过 3）。
- Agent 实际使用的 CPython 2.7：离线回放用 PyPy 2.7.18 代替执行；2026-12-14 客户真机日志证实 0.1.2 的 ASM 监听器进程组在 CPython 2.7.18 上跑通（`su - grid`、lsnrctl、日志发现），sqlplus 连接段仍无 CPython 真机证据。
