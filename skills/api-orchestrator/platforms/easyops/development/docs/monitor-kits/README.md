# 监控套件开发知识

本目录只存监控套件专属知识，例如指标、指标集、监控任务、套件激活、监控结果和监控前端验收。

涉及 ZIP 结构、文件权限、导入失败、版本递增、Hub 成品管理等公共问题，先读取 `../common/README.md` 和其中的公共文档，不在本目录重复维护。

告警策略怎么设计（监控范围、告警条件与模板、告警丰富、通知人）→ [../alert-policy/README.md](../alert-policy/README.md)；告警内容以积木交付（2026-12-31 起，告警 Excel 模板退役），见下文「告警内容以积木交付」。

## 指标、维度别名的显示名必须用中文（2026-12-24 用户立规）

别名指标（`alias_metric.json`）里，指标自己的显示名 `displayName` 和每个维度的显示名 `dims[].dimDisplayName` 都必须是中文，不能留空，不能写 `ip`、`pool_name` 这样的字段名。平台的指标列表、告警里的维度名直接显示它们；留空时使用者看到的就是原始字段名。

- **译名只登记在一处**：`development/scripts/dim_display_names.py`（按维度名 `dimName` 查）。同一个维度名在所有套件里用同一个显示名——别名指标按「名称 + 模型」全局存储、导入是覆盖式的，两边写法不同时后激活的会覆盖先激活的。新增维度先登记，再写采集逻辑。
- **构建脚本生成别名定义**：`import dim_display_names`（同目录），用 `dim_display_name(维度名)`；没登记的维度名直接报错，不要写成「查不到就留空」。
- **静态维护 `alias_metric.json` 的套件**：`python3 development/scripts/translate_dim_display_names.py apply <开发目录>`。只在 hub 里维护、没有构建脚本的用 `rezip`；源码目录里还有采集脚本版本号要同步的，改好开发目录后用 `repack`。
- **打包前**：`translate_dim_display_names.py check <套件目录或 zip>`；`validate_monitor_kit.py` 会阻断显示名不是中文的包。指标显示名里的专有名词可以保留英文，要在校验器的 `ENGLISH_METRIC_DISPLAY_NAMES` 登记（目前只有「Domain ID」）；维度没有例外。
- 2026-12-24 把 12 个存量套件按此翻译并各升一个版本，做法、对照表和踩到的情况见 [指标与维度显示名用中文_2026-12-24.md](指标与维度显示名用中文_2026-12-24.md)。

## 双平台本地采集强制要求

本地部署中间件监控套件立项时必须先核对产品官方支持平台。IBM MQ等官方同时支持Windows和Linux的产品，套件必须同时实现并测试两个平台：命令定位、可执行扩展名、进程资源采集、readme、plugin memo、Hub索引和离线回归缺一不可。确有单平台限制时必须在所有交付说明中显式写“仅支持XX”，并说明另一平台的阻塞原因。用户明确确认首版只做单平台时（如 2026-12-11 Oracle 监控：仅 Linux），同样在 readme、plugin memo、Hub 索引和开发文档里写明“仅支持 Linux”及原因（用户确认的范围 + 无另一平台环境可验证），不得笼统写成“支持本地执行”。

## 本地采集日志与缺失指标排障强制要求

本地命令行监控套件必须提供 `logLevel` 参数，默认 `ERROR`，可选 `DEBUG/INFO/WARN/ERROR`。非DEBUG模式成功路径stdout必须保持纯JSON数组，不输出过程日志；致命异常仍走`COLLECT_ERROR:`。DEBUG诊断模式的日志直接进stdout：按 `COLLECT_ERROR:` 协议输出（前端把stdout全文当错误正文展示，免登执行主机取日志），诊断行在前、指标JSON放在末尾 `METRICS:` 标记之后可提取复验；不写文件、不写stderr。DEBUG输出会让自动指标解析按错误处理，这正是前端可见日志的手段，仅用于一次性排障，排障完成后必须恢复ERROR。默认ERROR只输出命令失败、致命异常和缺失指标摘要（缺失经 error_count/collect_complete 等数值指标可见）；DEBUG必须独立定位问题，至少包含命令路径与参数、输入命令、返回码和原始输出、目录探测候选、资源解析/过滤原因、每个分类对象的计数、最终输出指标清单，以及未出现指标名清单。日志不得输出凭证、Cookie、密钥或数据库连接串。新增或优化指标时，离线测试必须覆盖日志默认级别静默、DEBUG的COLLECT_ERROR协议输出与METRICS尾部JSON可解析、指标缺失摘要。参照实现：vcenter-monitoring（DebugLog 内存缓冲 + main() 末尾统一输出）。

### DEBUG 必须详尽到一眼看出报错和修改方案（2026-12-11 用户立规，通用）

DEBUG 输出的读者是拿到前端任务正文后排障的人（或开发人员），必须做到不登执行主机、不再复采就能定位：

1. **结论置顶**：`COLLECT_ERROR:` 之后第一段是 `[VERDICT]`——本轮成功还是失败、哪个进程目标、哪个数据库/实例、什么错误码；每目标一行。
2. **诊断可执行**：`[DIAGNOSIS]` 按严重度排序（ERROR > WARN > INFO），每条固定「症状 / 原因 / 处理」三行，处理建议要能照着改（改哪个任务参数、执行什么授权语句、在哪台主机执行什么命令），不写“请检查配置”这类空话；同一问题重复出现只累计次数。
3. **每一步都有输入和输出**：每条命令记录 argv、超时、stdin 全文、返回码、耗时，stdout/stderr 原文放 `[OUTPUT]` 块不截断（按 UTF-8 原样输出，不做 ASCII 转义）；每次决策记录依据（实例名/用户/端口取自哪里、工具探测的全部候选与选中项、SQL 段解析行数与错误）。
   - 结构化事件用 `[DEBUG]` 单行 JSON（源码里必须保持 `ensure_ascii=True`，校验器会拦截别的写法），因此 JSON 行里的中文只能是 `\uXXXX` 转义、py2 下尤其不可读。**每一步另出一行明文叙事 `[TRACE] <时间> <阶段> <中文一句话>`**，保证人读输出时每一步都看得懂；`[DEBUG]` JSON 行留给需要完整字段的场合。
4. **未输出指标有原因**：`[SUMMARY]` 按原因分组列出未输出的指标，并指向对应的诊断条目。
5. 凭证仍然不出现在任何级别：密码只给长度，连接串去掉口令后的描述符（主机/端口/SID）可以输出，否则无法判断连到了哪里。
6. 文本一律先解码成文本再用（py2 的环境变量、命令输出、文件内容都是字节串），JSON 序列化前不要自己做 `unicode_escape`——py2 下会把反斜杠再转义一次，输出成字面量 `\uXXXX`。
7. 新增套件或新增采集路径时，离线测试必须断言 VERDICT 文案、TRACE 叙事行、诊断三段齐全、命令原始输出在 `[OUTPUT]` 中、JSON 行里的中文没有被二次转义、凭证不在输出里；并且**用真实的 Python 2.7 解释器跑一遍回放**（沙箱没有 python2 时可下载 PyPy 2.7 到仓库 `tmp/` 下，测试用 `ORACLE_TEST_PYTHON=<pypy 路径>` 指定解释器）——静态检查抓不到文本编码类问题。参照实现：oracle-monitoring（`verdict_lines` + `DebugLog.problem` + `[TRACE]` 行 + `[OUTPUT]` 块）。

### 回放桩必须按真实执行语义工作（2026-12-14 Oracle 监控真机教训，通用）

Oracle 监控 0.1.0–0.1.4 的 SQL 全部没有语句结束符，SQL*Plus 在真库上一条查询都没执行过，而全部离线测试都通过：回放桩只校验 `CONNECT`，然后按段名无条件回放样本，等于只测了解析器，没测脚本会不会被执行。账号密码改对后真机才暴露（登录成功但输出 0 字节）。规则：

1. **交给外部解释器的脚本，语句的执行条件由代码统一保证并有断言**：例如 SQL*Plus 的语句以分号或独占一行的斜杠结束才执行——结束符不手写，由生成函数追加（`sql_section()`）；测试断言每条语句的最后一行带结束符。
2. **回放桩照真实执行语义工作**：满足执行条件才输出数据；不满足时和真实程序一样不输出、不报错（空行使语句作废、遇到命令被丢弃、报错时回显出错行）。桩不是「读到标记就吐样本」。
3. **留一条守住桩的用例**：把脚本故意破坏（去掉结束符）喂给桩，断言没有任何数据行。桩被改回无条件回放时，这条用例先失败。
4. **报错输出按真实格式模拟**：出错语句行的回显、星号、`ERROR at line N:`、错误码，并且可能走 stderr；解析器要能把这些归到具体的段，不被回显行干扰。
5. **语法解析器只证明语句文本合法，不证明它会被执行**；用它时要覆盖交给解释器的每一条语句，包括预检这类不在段里的。装了 sqlglot 时把逐条解析做成可选用例（`skipTest`），开发期跑一遍。
6. **机械改动之后通读完整差异**：修正上面这个问题的补丁脚本又误插入了一行重复的 `NVL(…)`，预检 SQL 变成语法错误，桩、语法核对（当时不含预检）和全部用例都没拦住，是通读差异才发现的。关键语句的原文写死断言；补丁脚本的「匹配串」和「替换串」都要核对。

## Oracle监控（2026-12-11）

新增 `Oracle监控`（当前 0.1.6；下面写到 0.1.5 为止，0.1.6 只把别名指标的维度显示名改成中文）：通过 sqlplus 连接 Oracle（本地或远端），关联现网内置 `ORACLE@ONEMODEL`，120 个指标 / 17 个指标集。多实例发现读取 CMDB 实例 `processList`，**实例名取进程 cmdline、sqlplus 执行用户取进程 `user`、端口取进程 `ports`**；两条参考实例（19c RAC 节点）的进程都是 grid 用户的 `tnslsnr`，本地监听器按 lsnrctl 注册实例逐个连接数据库，ASM/SCAN 监听器只出监听器指标。指标与告警逐条对齐 Zabbix 导出的 6 个 Oracle 模板（108 个监控项 key、64 条触发器事实全覆盖，另有 22 个补充指标、12 条补充告警条件），比对表随包交付。兼容基线 Oracle 19.0，回归测试固化数据字典对象白名单。监听不在主机 IP 上（VIP、SCAN IP）时，连接地址参数在任务里可见可改，本机判断另按实例主机 IP（0.1.2）；本机执行时探测和连接按 `lsnrctl status` 报出的监听地址走（0.1.3，真机日志纠正：ASM 监听器绑在私网地址上，用主机 IP 探测会误报端口不可达）。DEBUG 输出第一行固定提醒「平台不会入库，排查完改回 ERROR」（0.1.3：真机上任务停在 DEBUG，平台报 `json unmarshal data failed`）。平台按 `processList` 逐进程各跑一轮且 debug 只回其中一轮，数据库指标原本只在本地监听器那一轮采，改成每轮都能采、轮间用缓存去重（0.1.4，保留 processList 划定各监听器自己的指标范围）。0.1.5 修正 SQL 语句缺结束符（0.1.4 及以前在真库上一条查询都没执行过，账号密码改对后才暴露），并把没授权时的诊断改成直接给出可执行的授权语句。**仅支持 Linux 执行节点**（用户确认；无 Windows 环境可验证）。认证失败带退避，避免触发 Oracle 账号锁定；sqlplus 口令经 stdin 传入不进命令行。离线回放（sqlplus/lsnrctl 桩）在 Python 3 与真实 Python 2.7.18（PyPy）下全部通过；真实 19c 实例采集待目标环境建任务验证。设计、SQL 口径与踩坑见 [Oracle监控_sqlplus多实例_2026-12-11.md](Oracle监控_sqlplus多实例_2026-12-11.md)。

## 告警内容以积木交付（原「告警规则模板」，2026-12-31 起）

告警 Excel 模板（`hub/monitor-kits/<套件>_告警规则模板_<版本>.xlsx`，在事件中心用 Excel 导入）已于 2026-12-31 退役：hub 里的模板已删除，套件包也不再放 `alertRule/`。告警内容改成「告警策略积木」——平台上可以独立存在、可以被告警规则反复绑定的策略实例，在 `hub/alert-policy/` 统一存储，由导入工具导到平台上，供人在页面上绑定到告警规则。新流程的做法：

- **放哪、叫什么**：监控目标、通知策略（含通知组）按模型一个文件（`targets/监控目标_<模型ID>.txt`、`notify/通知策略_<模型ID>.txt`）；告警条件、指标丰富按套件一个文件（`conditions/告警条件_<套件名>.txt`、`enrich/指标丰富_<套件名>.txt`，套件名 = plugin.yaml 的 name）。积木名带归属：套件级 `<套件名>-<问题类型>`（如 路由器监控-可用性、路由器监控-端口状态），模型级 `<模型中文名>-<范围>`（如 主机-agent状态正常、路由器-机房机柜与U位）。
- **怎么生成**：有构建脚本的套件在脚本里定义条件（指标、比较器、阈值），写出前由 `development/scripts/alert_best_practice.py` 按问题类型整形、分段
  （按问题类型一组一段「或」策略，等级只用 warning / critical，触发与解除按类型统一，每段带事件信息、解除信息、处理建议），
  再用 `development/scripts/alert_pieces.py` 的 `write_pieces` 落成文件（内容相同不写盘；不要手改生成的文件，改脚本重新构建）。
  没有构建脚本的十个套件由 `development/scripts/migrate_alert_xlsx_to_pieces.py` 生成（对账基线是退役的包内规则夹具
  `tests/monitor-kits/fixtures/retired_alert_rules/` 与脚本内置的来源快照；`check` 子命令对账），同样先整形再写出。
  资源信息丰富积木由 `alert_best_practice.py write-enrich` 按 `ENRICH_DESIGN` 生成。哪个指标进哪一段登记在 `KIT_DESIGN`。
- **怎么导入**：平台工具「告警策略积木导入」（源码 `hub/scripts/EasyOps开发脚本合集/tools/alert_policy_tool.py`），操作类型先选「预览」看计划、再选「导入」，把积木文本整段粘贴进去；开发机上用同一个工具的命令行。
- **怎么绑定**：不用手工绑——`python3 development/scripts/alert_best_practice.py write-rules` 按模型生成规则积木（`hub/alert-policy/rules/告警规则_<规则名>.txt`），
  把这个模型下各套件的告警条件和告警丰富组合成一条规则（默认不启用；`--check` 核对与现有积木一致）。导入积木时把规则积木一起导，核对后在页面列表里启用。
  要自己调整规则，再到「告警规则」编辑页 → 添加策略 → 绑定已有策略。规则要在页面列表里看得到，模型得先在目标环境的监控资源配置里
  （`hub/alert-policy/README.md` 的「四」）。
- **交付前**：`python3 development/scripts/alert_pieces.py check`（整个 hub/alert-policy 能解析、同一模型下不重名）；积木引用的指标必须由该套件输出（拿套件包的 `alias_metric.json` 逐个核对），套件里没有的指标不要写。
- **套件包里不放什么**（2026-12-31 hub 的 19 个成品包已全部重打）：不放 `alertRule/`、不配套告警模板 xlsx；平台上已有模型的定义文件也不放
  （导入时会被包里的定义改写，见下面「关联模型迁移与动态参数核对」），只有平台没有的模型才随包带定义文件（BCS、BWS）。
  升级环境里已有的套件用更新导入再重新激活：旧包激活时自动生成的规则不会被删，更新导入对已有参数的加密标志继承旧实例（232 实测，
  见 `hub/alert-policy/README.md` 的「九」）。

字段、写法、导入与组合的细节以 `formats/alert-kit/alert-policy-pieces.yaml` 为准（不在这里重复），导入说明在 `hub/alert-policy/README.md`；告警策略怎么设计（监控范围、告警条件与模板、告警丰富、通知人）见 [../alert-policy/README.md](../alert-policy/README.md)。套件级的条件怎么分组、触发与解除怎么取，由 `development/scripts/alert_best_practice.py` 统一整形（分段规则见 [告警积木按最佳实践重设计_2026-12-31.md](告警积木按最佳实践重设计_2026-12-31.md)）；手写的模型级条件：状态类指标通常用 `diff`，阈值类指标按实际业务阈值配置；交付说明里列出积木文件、积木名、资源模型、告警条件和指标清单。

## 服务器 SNMP 品牌与解析

见 `物理服务器SNMP_Zabbix品牌映射.md`：品牌来源、协议边界、温度/容量/风扇单位、实机验收边界及证据文件。


## `.py` 与 `.orig`：允许一段参数注入（2026-12-31 用户确认）

打包规范要求 `src/<脚本>.py` 与同名 `.orig` 是同一版本源码。两种形态都算（`validate_monitor_kit.py` 1.2.0 起）：

- **逐字节相同**：脚本自己读 `EASYOPS_COLLECTOR_<参数>`，构建时把 `.orig` 同步成 `.py`（多数套件的做法）。
- **`.py` 比 `.orig` 多一段参数注入段**：物理服务器IPMI监控的构建脚本把 `import os` 加若干行「`<参数> = os.environ.get("EASYOPS_COLLECTOR_<参数>")`」拼在 `.orig` 的文件头（shebang、编码声明）之后生成 `.py`。
  条件很严：注入段紧跟文件头（不能插在编码声明之前）、以 `import os` 开头、每行读的就是自己的参数名、参数都在 `plugin.yaml` 的 paramDefine 里定义过；
  除此以外多一行、少一行、改一个字符都按「内容不一致」拦。

同一次把 paramDefine 的参数解析补成行内写法（`- {name: …}`）和展开写法（`- name: …`）都认。此前只认行内写法：19 个存量成品包里 9 个是展开写法
（平台导出的包多是这种），它们的凭证口径检查一直没跑到；补上后当场拦出 SVC监控套件 的 password 启用 isFromSecret 却没有配套 secretName。
回归：`development/tests/monitor-kits/test_monitor_kit_validator.py`（注入形态的正反样本、两种写法的解析、展开写法的凭证检查）。

## metric_sampler 失败输出与退出码

监控前端依赖采集脚本的 stdout 展示错误，不能用非零退出码代替错误正文。simple-script + `metric_sampler` 统一使用以下入口：

```python
def main():
    result = collect()
    print(json.dumps(result))
    return 0

if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        sys.stdout.write('COLLECT_ERROR:\n')
        traceback.print_exc(file=sys.stdout)
        sys.stdout.flush()
        sys.exit(0)
```

局部指标或可选资源失败只记录 WARN 并继续；只有无法进入采集的异常才进入顶层 `COLLECT_ERROR`。`logLevel!=DEBUG` 的正常采集输出必须仍是纯 JSON 数组；不要把 traceback 写到 stderr 后直接 `exit(1)`，否则前端可能看不到错误。

EasyOps 旧执行环境可能使用 Python 2.7。脚本源码或采集数据包含中文时，`ensure_ascii=False` 会让 Python 2 的 JSON encoder 先按 ASCII 解码字节串并抛出 `UnicodeDecodeError`。监控脚本统一使用默认 `ensure_ascii=True`：输出为 `\\uXXXX`，JSON 语义不变，且 Python 2/3 均稳定。打包校验器必须阻断 Python 采集脚本中的 `ensure_ascii=False`。

Python 2 的 `/proc`、OpenAPI 或命令输出解码后可能得到 `unicode`。通用文本归一函数不能对它直接执行 `str(value)`：Python 2 会按 ASCII 编码并在中文字符处抛出 `UnicodeEncodeError`。应显式保留 `unicode` 值，仅字节串按 UTF-8 解码；JSON 输出继续使用默认 ASCII escape。

Windows Python 2的`traceback.format_exc()`可能返回GBK等本地编码字节串，直接进入`json.dumps`会按UTF-8解码并抛`UnicodeDecodeError`，进而掩盖原始采集异常。监控脚本输出DEBUG/ERROR诊断行前必须归一化文本：字节按系统编码解码、非ASCII转escape、数值/布尔保持原类型，最终每行保持ASCII安全且JSON合法。

### 本次错误暴露实现（2026-11-05）

监控套件脚本必须在 `__main__` 顶层捕获无法进入采集的异常：先使用带函数标记和 `traceback.format_exc()` 的 ERROR 事件，再向 stdout 输出固定前缀 `COLLECT_ERROR:` 和完整诊断，并以退出码 0 结束。这样 `metric_sampler` 前端可以直接展示实际异常正文；不能只写 stderr 或只依赖非零退出码。`logLevel!=DEBUG` 成功路径 stdout 只能输出 JSON 数组；DEBUG成功路径按上述stdout协议输出，局部可选资源失败使用ERROR/DEBUG事件并继续。

## 监控套件发布前契约校验（强制）

监控套件不能只做 JSON 语法校验；EasyOps 的 `importOther` 会按后端结构反序列化附属文件，数组/对象类型错误会在导入阶段才暴露。每次打包前必须执行：

```bash
python3 skills/api-orchestrator/platforms/easyops/development/scripts/validate_monitor_kit.py <套件目录>
python3 skills/api-orchestrator/platforms/easyops/development/scripts/validate_monitor_kit.py <套件.zip>
```

校验器必须阻断以下问题：

- 告警 `metricName` 既不是 `origin_metric.json` 的原始指标键，也不是 `alias_metric.json` 的别名指标名，导致规则导入后无法绑定指标。告警绑定的是平台存储的指标名：脚本型套件两者相同；原始键带点的套件（如路由器、metricbeat 型的通用交换机）告警写的是下划线别名。
- 别名指标的维度与原始指标的维度不一致。原始指标的维度同时认 `labels` 和 `tagDefine[].name`（metricbeat 型套件是平台导出格式，`labels` 为空）；别名维度按 `originDimName` 对应原始标签，没有 `originDimName` 时用 `dimName`。
- `src/*.py` 缺少同名 `.orig`，或两者内容不一致（允许的唯一差别：`.py` 比 `.orig` 多一段参数注入，见下面「.py 与 .orig」；校验器 1.2.0 起按此判定）。
- `plugin.yaml` 里走加密的参数（`isFromSecret` / `isEncrypt`）缺配套的 `secretName`（平台的解密链路需要；SVC、BCS 的 password 曾因此不通过）。`paramDefine` 的行内写法与展开写法校验器都认。
- `resource_discovery_define.json` 顶层不是数组，或条目缺少 `objectId`、`category`、`type`。
- ZIP 顶层目录超过一个、缺少 `plugin.yaml`、版本号为空。
- Python 采集脚本包含 `ensure_ascii=False`，在 Python 2.7 环境遇到中文字节串时触发 `UnicodeDecodeError`。
- Python 采集脚本包含 `debugLogPath`、`.debug.log` 或 `logging.FileHandler`，把诊断日志写到主机侧文件，破坏前端直接复制调试正文的目标。
- 别名指标的显示名、维度的显示名不是中文（留空或英文）。指标显示名里只有登记在 `ENGLISH_METRIC_DISPLAY_NAMES` 的专有名词可以保留英文；维度没有例外。

### 当前环境导入验收

离线校验通过后，必须使用新版本 ZIP 调用 `POST /api/v1/plugin/import`；不得把 HTTP 200 单独当作完整验收。至少记录：

1. 响应 `code=0`、`data.instanceId`、`agentType`。
2. `GET /api/v1/plugin/detail/{instanceId}` 返回 `status=available`、套件名称和版本正确。
3. 查询 `_COLLECTOR_EASYOPS_PLUGIN` 的 `pluginResConfig`，确认资源发现配置实际写入。
4. 告警内容不随包交付（2026-12-31 起），导入激活后要核对的是积木：`python3 development/scripts/alert_pieces.py check` 通过，再用导入工具「预览」（不写数据）确认每个积木会「新建」、绑定的资源模型与指标名都对得上，然后在页面上绑定到规则并核对策略组数。升级环境里已有的套件：用更新导入（`plugin_package import_update`，api-cli 真调可用）后再调一次激活；新包不带 alertRule 时旧包自动生成的规则不会被删，包里不带模型文件时不会再改平台已有模型（2026-12-31 在 172.30.0.232 上 19 个套件实测）
5. 失败时保留后端原始错误，并修复后递增版本号重新导入；禁止覆盖同版本号包继续重试。

### 契约真源与变更规则

- 优先复制当前环境已经成功导入的监控套件结构，再替换指标和阈值，不从字段名猜测数组/对象类型。
- 平台后端契约、`formats/collector-kit/package-format.yaml` 和已验证套件是结构真源；README 只能解释用法，不能替代结构校验。

### 激活时报 `search originMetric` / `page_size validate failed`

该错误不能直接归因于 SNMP 采集脚本。优先按以下顺序排查：

1. 查询 `/api/v1/plugin/metrics/list/{instanceId}`，确认原始指标数量大于 0。
2. 通过 legacy 指标接口 `POST /api/v2/collector-metric-names`（`page=1,pageSize>=1,pluginId=...`）确认别名指标已生成；不能只看 `plugin.detail`，其 `aliasMetrics`/`metricSets` 可能为空或不返回附属资源。
3. 检查 `alias_metric.json` 是否使用完整字段：`name`、`objectId`、`dataType`、`type`、`dims`、`metricSet`、`originalMetrics`、`unit`、`expression`；不能使用自定义的 `metricId` 代替 `name/originalMetrics`。
4. 确认 `metricSet` 中的名称都存在于 `metric_set.json`，`originalMetrics` 都存在于 `origin_metric.json`。
5. 若套件已用错误版本导入，不能只重试激活；必须递增版本并用 `import_update` 重新导入附属指标，再重新查询指标元数据。
6. 若原始指标和别名指标都正常而仍报 `page_size`，再核对激活接口的请求分页参数；`page_size=0`、缺失分页字段或调用了错误端口/旧 contract 都属于平台调用问题，不应修改 OID 或采集脚本掩盖。

## 关联模型迁移与动态参数核对

2026-11-09，当前 demo 环境存储套件实测：`import_update` 将 `relateObjectId` 从 `HOST` 改为 `STORAGE@ONEMODEL` 返回 `100010`，内部原因为“不支持修改适用监控资源，请修改后重新上传”。不能把换模型当成普通升级，也不能用 `upsert` 绕过校验；应新名称导入，保留旧套件和旧任务，由使用者迁移采集目标。

- 存储设备使用 `STORAGE@ONEMODEL`；`HOST-RESOURCES-MIB` 是协议名称，不决定 CMDB 模型归属。
- `plugin.yaml.relateObjectId`、别名指标、告警规则（含嵌套策略）、告警积木和资源发现的模型引用必须一致；资源发现 `type` 按目标环境契约核对。
- 导入前读取目标模型，逐项核对 `$.ip`、`$.snmp_conf.*`。缺失属性只能在明确授权后新增，不迁移任何真实凭证。模型更新须保留保护标记、继承、已有属性、视图及权限；视图中的 `attr_authorizers` 可能为 null，合并前按空对象处理。
- 当前环境已为存储模型新增 `snmp_conf` struct，含 snmpVersion/snmpPort/community/securityLevel/securityName/authProtocol/authKey/privProtocol/privKey/contextName；读取权限为 easyops 及平台管理员，字段权限不等于加密。
- 新实例 `65fcf03206da9`，名称“存储设备SNMP监控-存储模型”，版本 `0.1.6`，回读关联模型为存储模型、状态 available。这只证明导入和定义回读，不证明激活、告警落库或真机采集成功。

## 通用交换机与光纤交换机排查（2026-11-09）

本节是 1.1.9 / 1.0.17 的历史，这两个版本已被下节的 1.2.0 / 1.0.18 取代。

见 `交换机与光纤交换机监控_2026-11-09.md`：通用交换机 1.1.9 已在配置环境升级并回读；地址保持 `$.ip`、空/null 端口默认 161。光交后续已修复为1.0.17，完成24项离线回归、配置环境导入和导出核验，详情见 `光纤交换机监控修复验收_2026-11-09.md`。未激活或启动任务，不能把 `exit status 1` 直接归因到某个OID，也不能声称CSV设备已恢复。

## 网络设备监控对齐 Zabbix（2026-12-11）

当前版本：路由器监控 1.4.7、光纤交换机监控 1.0.24、通用交换机监控 1.2.6，另有 Python 实现的交换机监控 0.1.7（见下节）；2026-12-24 这三个套件把维度显示名改成中文并各升一个版本，光纤交换机的维度显示名原本就是中文。只补 Zabbix 有、hub 缺的监控项和告警，OID 复用 Zabbix 现网模板，hub 已有的指标和阈值不动。阈值取华为/Brocade 口径，级别只用 warning/critical。12-11 的改动、取舍和踩坑见 [网络设备监控对齐Zabbix_2026-12-11.md](网络设备监控对齐Zabbix_2026-12-11.md)；12-14 把端口状态告警统一改成 diff，并修了现网告警导出里的两类占位值误报（温度 65535、link 非 up 端口的光功率与双工读数），见 [网络设备监控_端口状态告警改diff与现网告警分析_2026-12-14.md](网络设备监控_端口状态告警改diff与现网告警分析_2026-12-14.md)；12-15 把路由器和光纤交换机的端口运行状态拆成状态码与实际状态两个指标，见 [网络设备监控_端口状态拆成状态码与实际状态_2026-12-15.md](网络设备监控_端口状态拆成状态码与实际状态_2026-12-15.md)；12-16 把三个套件的告警改成「一条规则、多组条件策略」（常规阈值「或」+ 端口状态「且」），见 [告警规则拆分_常规阈值与端口状态_2026-12-16.md](告警规则拆分_常规阈值与端口状态_2026-12-16.md)；12-17 至 12-18 给交换机、路由器、光纤交换机加了光功率状态（接收、发送各一个文本指标），见 [网络设备监控_端口光功率状态_2026-12-17.md](网络设备监控_端口光功率状态_2026-12-17.md)；12-21 交换机监控 0.1.6 把逐行 snmpwalk 改成批量遍历、加了超时重传统计，见 [交换机监控_Python实现_2026-12-15.md](交换机监控_Python实现_2026-12-15.md)「采集慢与 run timeout」。12-14 之后的版本都未导入配置环境、未真机验证；12-11 的三个版本（路由器 1.4.0、光纤交换机 1.0.18、通用交换机 1.2.0）已在配置环境 192.168.110.24 用 `import_update` 升级并回读。

通用约定（后续改这三个套件或新增网络设备套件时照做）：

- **同名别名必须同定义**：新增指标前先在路由器、光纤交换机、通用交换机、主机Ping 四个套件之间比对同名别名的中文名、单位、维度；撞名就改新增方。已被占用的名字举例：`snmp_netware_uptime`、`snmp_netware_stp_topchanges`（通用交换机，维度为空）、`m_port_speed`（光纤交换机，Gbps）、`m_port_*` 在路由器与光纤交换机里是两个数据源。
- **端口状态告警是一组「且」条件：状态码变化 且 实际状态不等于正常**（2026-12-16 用户要求，取代 12-14 的 diff）：三个套件都采全部接口、没有状态，按状态判断（equal 2 / unequal 1）会让没连线的端口从启用告警起一直告警（现网 76 台交换机 5527 条）；diff 只在状态跳变时报，但端口恢复时也会报一条。现在是状态码指标突增突降、**且**实际状态指标（文本）不等于正常值，连续 1 点触发、不自动恢复；和常规阈值（或）同在一条规则里，是两组条件策略。两个条件必须落在两个指标上——平台的「且」条件组对同一个指标只保留一个条件。详见下文「告警规则拆分」。
- **状态类指标拆成状态码与实际状态两个指标**（2026-12-15 用户要求）：状态码是原有的数值指标，告警条件配在它上面；实际状态是文本指标（`dataType=string`，显示名「××实际状态」），与状态码按端口同行输出，状态码取不到时都不输出。取值用 MIB 的枚举名，标准之外的记 `other(<码>)`。脚本型套件直接在 `vals` 里输出字符串，统一清洗数值的地方要按指标名单放行文本（路由器的 `STRING_METRICS`）；metricbeat 型套件没有数值映射成文本的处理器（只有 calculate / rate / format），做不了——交换机这一项由 Python 实现的「交换机监控」0.1.0 承担。平台依据和细节见 12-15 文档。
- **不要做「只监控 CMDB 标记端口」**：平台没有把端口列表一次交给脚本的形态（`…join()` 是数组，脚本型任务会不执行；不带 join 则每个端口各跑一次脚本），agent 对多组参数顺序执行。通用交换机套件的任务参数 `interface_names` 是官方套件自带的 `…ifName.join()`，在模板里只挂在端口 link 状态指标上。细节见 12-14 文档。
- **端口类指标只对 link up 的口取值**（2026-12-14 现网告警导出的教训）：套件采全部接口，而 Zabbix 的接口发现只认管理 up 且运行 up 的口。没起来的端口读到的双工（未协商）和光功率（模块无光时的底数，现网 -25～-37 dBm）会被阈值判成告警；温度的 65535 是无传感器占位值。处理方式：脚本型套件在脚本里按运行状态判断，metricbeat 型套件在模板里加 ifOperStatus 过滤器，占位值在采集侧过滤（hub 积木里用到的告警条件类型 bigger_than / smaller_than / equal / unequal / diff 都是单指标单比较，没有「大于 75 且小于 1000」这样的区间判断）。各套件的具体做法和未验证项见 12-14 文档「修复一」「修复二」。
- **速率类指标**在脚本里用一次采集内两次采样计算（参数 `sampleInterval`，默认 10 秒，0 关闭）；回绕、Δ秒≤0、速率为 0 的口不输出、不补 0。
- **SNMP 前置检查失败时仍输出数据点**（可达 = 0 加 Ping），否则「SNMP 不可达」告警发不出来；失败原因放 DEBUG。
- **告警内容以积木交付（2026-12-31 起，xlsx 模板退役）**：每个套件一个 `hub/alert-policy/conditions/告警条件_<套件名>.txt`，一组条件策略一段积木（一组策略只有一个条件关系），由构建脚本生成；常规阈值（或）和端口状态（且）是同一条规则里的两段。路由器、光纤交换机原有的包内 `alertRule` JSON 随存量成品包保留、升版时去掉；包内本来没有告警文件的套件（含 metricbeat 型）不新增。
- 三个脚本型 / 模板型套件共用 `development/scripts/validate_monitor_kit.py`，改校验规则要同时更新 `test_monitor_kit_validator.py`。

## 告警规则：一条规则多组条件策略（2026-12-16）
> **状态（2026-12-31）**：本文的「常规阈值（或）+ 端口状态（且）」结构和多行 xlsx 模板已被取代——套件级告警条件现在按问题类型分段，以积木交付，
> 见上面「告警内容以积木交付」和 [告警积木按最佳实践重设计_2026-12-31.md](告警积木按最佳实践重设计_2026-12-31.md)。
> 本文保留作当时的平台事实记录：一条规则可以有多组条件策略、「且」条件组对同一个指标只保留一个条件、不同指标不能用「且」要求同时变化。

用户要求告警条件配置两个：一个「或」，常规阈值，不包括端口状态；一个「且」，端口状态码突增突降 且 状态不等于正常。三个套件的告警都是一条规则、多组条件策略，采集与指标没有变动。2026-12-16 交付时每个套件一个多行 xlsx 模板；2026-12-31 起告警内容以积木交付（每个套件一个 `hub/alert-policy/conditions/告警条件_<套件名>.txt`，由构建脚本生成，xlsx 模板退役）：

| 套件 | 版本 | 告警积木（2026-12-31 起；括号内是 12-16 交付的模板） |
|---|---|---|
| 路由器监控 | 1.4.2 → 1.4.4 | `告警条件_路由器监控.txt`（2 段：常规阈值 17 条 + 端口状态；当时是 2 行模板） |
| 光纤交换机监控 | 1.0.21 → 1.0.23 | `告警条件_光纤交换机监控.txt`（3 段：常规阈值 19 条 + FC 端口状态 + IF-MIB 接口状态；当时是 3 行模板） |
| 交换机监控（Python 实现） | 0.1.0 → 0.1.4 | `告警条件_交换机监控.txt`（2 段：常规阈值 17 条 + 端口状态；0.1.2 起含「SNMP可达 = 0」；当时是 2 行模板）；通用交换机监控（metricbeat）1.2.4 → 1.2.5 不配套告警内容 |

- 「且」条件落在两个指标上：状态码指标（数值）`diff`，实际状态指标（12-15 加的文本指标）`unequal` 正常值（up；Brocade FC 端口是 online）。
- 交换机模型的告警规则由 Python 实现的「交换机监控」交付：端口状态那组条件用到「端口link实际状态」文本指标，只有它输出，metricbeat 型做不了。1.2.4 曾把模板挂在通用交换机监控名下，用户核对时发现「模板里有 snmp_netware_device_ifoperstate，实际套件里没有」，当天改挂。用通用交换机监控（metricbeat）采集的交换机，这组条件不会触发。
- 当天的中间版本（1.4.3 / 1.0.22 / 1.2.3：拆成两条规则、「且」条件写在同一个指标上）已被取代，用户在平台上实证同一个指标写两条「且」条件只有一条生效；1.2.4 的交换机模板引用了 metricbeat 套件没有的指标，也已取代。
- **三个套件 2026-12-16 已导入配置环境 192.168.110.24 并激活**（路由器 1.4.4、光纤交换机 1.0.23、交换机监控 0.1.1）：平台把包内规则原样存下，重新导出后与上传包逐项一致；平台生成的告警规则默认未启用；没有新建采集任务。

**没有在平台上实测**：「且」条件的实际触发与恢复行为、「且」策略积木的导入与绑定结果（应是一条规则多组策略；2026-12-31 前是多行模板的 Excel 导入）。常规阈值里已经没有端口状态条件，**如果「且」条件不生效或绑定时漏了端口状态那组，端口状态告警会缺失**——导入前先核对规则里的策略组数，再用一个测试端口做一次 down / up。平台事实、结构、未验证清单和验证步骤见 [告警规则拆分_常规阈值与端口状态_2026-12-16.md](告警规则拆分_常规阈值与端口状态_2026-12-16.md)；平台知识在 `formats/alert-kit/alert-rule-template.yaml#strategies.condition.runtime_and` 与 `objects.yaml#api_behavior.alert_policy_and_condition_limits`。

这次立下的做法：

- **「且」策略只在一个地方构造**：`development/scripts/alert_status_and.py`，三个构建脚本共用；校验器对 and 策略做结构检查（同组指标不重复、策略名不重复、策略级命中 / 窗口 / 恢复个数齐全）。
- **同一个指标在一个「且」条件组里只能出现一次**：平台的表单对同一个指标只保留一个条件。「状态码变化」和「状态不等于正常」是两个指标上的两个条件。
- **一条规则可以有多组条件策略，策略名不能重复**；一组策略只有一个条件关系。
- **不同指标不能用「且」连在一起**（要求它们同时变化）：光纤交换机的 FC 端口状态与 IF-MIB 接口状态各一组策略。
- **告警规则挂在能满足它的套件上，一个模型只留一份**：积木引用的指标必须由同名下的套件输出，交付前拿套件包的别名定义逐个核对。
- **套件导入与激活之后要回读三样**：套件状态与版本、平台生成的告警规则（默认未启用）、采集任务数有没有变。
- **采集任务必须带状态指标（上报采集状态，metric_status），套件的问题才看得到**：agent 只在有状态指标时上报任务状态；没有它，采集成功/失败/无数据全是 0，脚本的 COLLECT_ERROR 和 DEBUG 诊断都不显示，与 logLevel 无关（2026-12-17 用户反馈「三项全 0、不报错」）。同时套件自己要有不依赖任务状态的暴露手段：采不到数据的情况落一个可告警的数据点（SNMP 不可达 → `snmp_available=0` + 告警条件）。
- **用户的词要对上指标**：用户说「状态码」和「状态」时指的是两个指标（数字和可读文本），第一次做时把它们当成了同一个指标。
- **不给没验证过的东西下结论**：引擎源码不在本地。能看到的 `data_exchange` 阈值规则函数对 and 策略只保留大于 / 小于 / 等于，但它对 or 策略同样只保留这三种，而 or 规则里的 diff 在现网是能报的——所以不能据此断定引擎不支持 and 里的 diff，也不能断定支持。

## 交换机监控（Python 实现）（2026-12-15）

用户在「通用交换机监控做不了端口实际状态」之后要求另做一版 Python 实现的套件。成品「交换机监控」0.1.7（simple-script，`SWITCH@ONEMODEL`）：34 个别名指标与 metricbeat 型「通用交换机监控」同名同定义，另有端口link实际状态、接口接收光功率状态、接口发送光功率状态（文本）与 SNMP可达；Cisco / H3C / 华为 / VRP / 锐捷 / 神州数码 / Gigamon 自适应。0.1.1 起带交换机模型的告警规则（2026-12-31 起告警内容以积木交付，配套 xlsx 模板退役，见上面「告警内容以积木交付」一节）。配置环境里在用的是用户自己导入的「交换机监控pyy」（2026-12-17 用改名升级包升到 0.1.2 并激活；我 12-16 导入的同名套件已删除），未真机采集；0.1.3 起的版本都未导入。设计取舍、与 metricbeat 版的差异、未验证项见 [交换机监控_Python实现_2026-12-15.md](交换机监控_Python实现_2026-12-15.md)。

这个套件立下的做法（以后在同一模型上做第二个套件、或新增脚本型套件时照做）：

- **同一模型上做替代套件时复用同名别名，定义逐字段相同**。别名指标按「名称 + 模型」全局存储、导入是覆盖式的，另起一套名字会让告警规则和仪表盘全部重做。构建脚本从来源套件的开发目录读取别名定义再生成自己的三个定义文件，测试断言两者逐字段相同。同一台设备只能由其中一个套件采集。
- **告警规则是模型级的（`cmdbInstanceStrategy.instances.type = all`），一个模型只留一份，挂在能满足它的套件上**：0.1.0 时没有带告警规则，沿用通用交换机监控的；2026-12-16 用户发现 1.2.4 的模板引用了本套件才有的「端口link实际状态」指标，于是把规则和模板改挂到本套件（0.1.1），告警条件的定义也搬到 `build_switch_monitor_kit.py`。
- **表索引不一定是接口索引，对不上时经名称对应，并在诊断里说明对不到几行**：CloudEngine S5755-H 的光功率表索引是端口实体的索引（entPhysicalIndex），直接当接口索引用会一行都对不上（2026-12-17 真机日志）。现在先按接口索引匹配，再按「实体索引 → 实体名 → 接口名」对应；对不到接口的读数不输出并计数。metricbeat 型套件按接口索引取同一张表，对这类设备大概率同样取不到（未实测）。
- **应输出的指标没有全部输出时，诊断里要逐项列出**：DEBUG 的 [DIAGNOSIS] 登记一条 [WARN] METRICS_MISSING，不能只写在 [SUMMARY] 里、上面却写「未发现问题」。
- **真机日志要做成回放样例**：平台任务页复制出来的 DEBUG 输出里有每条命令的原文应答，可以直接解析成回放桩的设备样例（fixtures/switch/），修复前先用它复现、修复后做回归。设备不支持的 OID 在样例里就不放那张表（桩回 No Such Object）。
- **算出来的状态指标单独定义成文本指标，和被计算的数值指标同行输出；接收、发送各一个**：接收光功率状态、发送光功率状态各由同一行的接收、发送光功率算出（2026-12-18 用户要求「数值和状态都要分接收、发送」；两个方向的故障含义不同，合成一个「取最差一档」就分不出来是哪边的问题），档位名称沿用光模块数字诊断的叫法（预警 / 告警）。部署到执行节点的脚本必须自包含，所以每个脚本内嵌一份门限和分档函数；共用的参考定义在 `development/scripts/optical_state.py`：构建脚本从它生成别名说明，测试核对脚本与它逐点一致。门限是通用值时在说明里写明不读取模块自身的门限、哪些模块会被误判。以太网口与光纤通道口各一组门限，新指标的单位或适用范围没有把握时（如 Cisco MDS 的 SFP 光功率）宁可不输出状态，并在未输出原因里说明。路由器 1.4.6、交换机 0.1.5、光纤交换机 1.0.24 的做法见 [网络设备监控_端口光功率状态_2026-12-17.md](网络设备监控_端口光功率状态_2026-12-17.md)。
- **遍历 SNMP 表用批量请求，并让「一次采集要多久、时间花在哪」看得见**：逐行 snmpwalk 遍历大表时每秒向设备发一百多个请求，设备 SNMP 进程忙不过来或链路丢包时，每丢一个请求要等满 6 秒才重传（真机 H3C S10506：一次采集 172.7 秒，32 条命令里 18 条的耗时是 6 秒的整数倍多）。v2c / v3 用 `snmpbulkwalk -Cr10`，请求数约十分之一；超时先不缩，只减少请求数；命令不存在、报错或超时、设备不支持 GetBulk 时自动回退。DEBUG 里按耗时估算超时重传次数，等待明显时给出处理建议（任务超时时间、是否有其它系统同时采集）。判断一张表有没有数据要数「键带索引的行」：net-snmp 对设备没有的表会回一行 No Such Object，输出并不为空——回放桩对缺失表的输出格式和真机不同，这类差别只有对着真机日志的命令原文块才看得出（交换机监控 0.1.6）。规则文本在 `formats/collector-kit/sampler-types.yaml` 的 `snmp_walk_rules`。
- **现网怎么做，先查现网的 Zabbix 模板再定**：工作区里有现网 Zabbix 的导出（apps/zabbix-template-export），监控项的 OID、触发器阈值、最近值都在里面，比凭记忆定门限可靠。
- **包里不要带已存在模型的 `<模型ID>.json`**：导入时会调 `object.ImportV3` 按它更新目标环境的模型。只有需要新建模型时才带。
- **设备级 OID 一律写成完整的列 OID 常量，不在代码里拼「表 OID + 列号」**，并用测试拿采集模板（或来源套件的 OID 清单）逐个核对。这次拼错两处（Cisco CPU 多拼了一段、Cisco 内存少了一段），是回放测试抓出来的；之后又加了与采集模板逐个核对的用例。
- **品牌以设备的 sysDescr 为准，任务参数只作兜底**：CMDB 的品牌属性写得不规范时，按参数走会采不到设备级指标。参数与设备对不上时在 DEBUG 的 `[DIAGNOSIS]` 里提醒。
- **真实 Python 2.7 回放不能省**：Cisco 内存使用率 `used / (used + free)` 在 py2 下是整除，py3 全绿。

## 主机Ping监控（2026-11-10）

新增 `主机Ping监控` 0.1.0：关联 `HOST` 模型，地址取 `$.ip`，执行节点通过系统 `ping` 命令采集可达状态、丢包率和最小/平均/最大往返时延，默认3次、单次超时2秒。套件只代表ICMP可达性，不替代TCP端口或业务协议探测；成品包见 Hub 索引，尚未导入配置环境或执行真实设备Ping。


## 应用服务端口拨测（2026-12-18）

现网的「应用服务端口拨测」1.0.0（simple-script，`SERVICE@ONEMODEL`，地址和端口取 `$.ip` / `$.port`）只有一个文本指标「拨测响应信息」，取值是 success / fail / timeout，但超时走不到 timeout 分支，实际只有 success 和 fail。用户要求加一个 string 类型的端口状态指标，方便判断不通的原因。成品 1.1.0 新增文本指标 `socket_port_state`「端口状态」，与原有的 `socket_detect_code`（状态码）同行输出：正常 / 连接超时 / 连接被拒绝 / 主机不可达 / 网络不可达 / 连接被重置 / 域名解析失败 / 参数错误，未归类的错误码记 `其他错误(<码>)`；原有三个指标不变。Hub 查重时没有 TCP 端口探测类的套件，这是第一个（「主机Ping监控」只是 ICMP 可达性）。未导入任何环境，未在平台上查看文本值。设计、实测记录和未验证项见 [应用服务端口拨测_端口状态指标_2026-12-18.md](应用服务端口拨测_端口状态指标_2026-12-18.md)。 1.1.1（2026-12-24）只把维度显示名改成中文（`socket_addr`→拨测地址），见上面「指标、维度别名的显示名必须用中文」。

这次立下的做法（以后写网络探测类脚本、或把现成导出包入库时照做）：

- **判断连接超时不能只靠 `except socket.timeout`**：带超时的 `socket.connect_ex` 在超时后不抛异常，直接返回错误码（2026-12-18 实测 CPython 3.11.2 与 PyPy 2.7.18 都返回 EWOULDBLOCK，耗时等于超时时间）。必须把返回码当输入来翻译；`EINPROGRESS`、`ETIMEDOUT` 和抛出的 `socket.timeout` 也按超时算。桩的返回值要照这个真实行为设。
- **连接失败的返回码翻译成中文状态文本，与状态码同行输出**：同一个原因在不同系统上数字不同，系统错误码平台使用者也看不懂。映射表只写错误名（`ECONNREFUSED` 等，Windows 另加 `WSAE*`），数值运行时从当前系统的 `errno` / `socket` 模块取；未归类的记 `其他错误(<码>)`，不丢信息。常见原因和排查建议写进 readme 的对照表，指标说明（`description`）里写全部取值。
- **参数不对也要输出数据点**：ip / port 没取到值（含动态参数没被替换）、port 不是 1-65535 的整数、timeout 不是正整数时，输出状态是「参数错误」的数据点，「拨测响应信息」里写具体是哪个参数、什么问题；不要返回另一种结构的对象，也不要让脚本崩溃。
- **现成导出包入库前过一遍公共打包规范**（`../common/套件开发_导入权限与打包规范.md`）：这个导出包的根目录是 `/`、`.py` 带平台注入段（与 `.orig` 内容不同）、文件名多数没置 UTF-8 标志位，都过不了 `validate_monitor_kit.py`；改成脚本自读环境变量、`.py` 与 `.orig` 一致后重新打包。包里已存在模型的 `<模型ID>.json` 要去掉。


## SVC 监控（2026-12-24）

Hub 里原有的「SVC监控套件」升级到 1.0.12：存储池状态（`m_svc_pool_status`）只有数值，`online` 记 1，`degraded`、`offline` 都是 0；按用户要求新增文本指标「存储池实际状态」（`m_svc_pool_state`），与状态码同行输出，取设备 `lsmdiskgrp` 返回的原文 online / degraded / offline，状态缺失记 unknown。取值依据是 IBM CLI 手册：4.1.0 版写明 status 取值 online、degraded、offline；6.4.0 版的定义是「池内优先级最高的 MDisk 状态」，示例输出里有 degraded（8.6.0 在线文档只写了 Online / Offline 两项的定义，这一条是摘要工具的转述）。原有指标、告警规则和告警模板未变。 1.0.13（同日）把别名指标的维度显示名改成中文（`ip`、`node_name`、`pool_name`、`port_name`），见上面「指标、维度别名的显示名必须用中文」。

这个套件是 8 月入库的，这次一并按公共打包规范整理：`.py` 与 `.orig` 逐字节相同、JSON 输出用默认 ASCII 转义、ZIP 补上根目录条目。真实 Python 2.7 回放里看到：REST 通道下存储池名含中文时，1.0.11 的 `ensure_ascii=False` 会让整份输出在打印时崩掉，1.0.12 正常。

2026-12-25 升到 1.0.14：按用户要求清掉告警规则里 12 条引用了套件没有的指标的条件（卷、控制器、电源、电池、磁盘、IP 端口的状态与故障、控制器温度），23 → 11 条，留下的条件和阈值不变；包内 JSON 与 xlsx 模板同步，模板改名为 `SVC监控_告警规则模板_1.0.14.xlsx`。构建脚本去掉放行逻辑，`validate_monitor_kit.py` 对它完全通过。

这次立下的做法（以后给现成的套件加指标时照做）：

- **期望值取原包脚本的实际输出，不凭推算写**：回放样例用手册里的示例输出，先用原包脚本跑一遍、把输出逐值抄进测试，再断言新版「只多这一个指标」。这次凭推算写的期望第一跑就有失败。
- **校验器对老套件本来就不过时，不要为了让它变绿去改告警规则**：`validate_monitor_kit.py` 遇到第一个错误就停。先在内存里逐条复述它的检查，把存量问题列全再动手；构建脚本只放行原包已有的那 12 个未定义指标（多一个都算失败），其余检查照常。清不清理这些存量问题交给使用者决定——SVC 的 12 条在用户确认后于 1.0.14 清掉，构建脚本里的放行逻辑随之删除（放行只是过渡，问题清掉后要记得拿掉）。
- **回放解释器报的错不一定是真机的问题，先做小实验再归因**：PyPy 2.7 的 csv 模块不接受含非 ASCII 字符的 unicode 行，SSH 通道下含中文池名的样例整组存储池指标缺失；同一份输出按字节串喂给 csv 就能解析。agent 上是 CPython 2.7.18，这里没有实测，所以没有改解析器，只在用例里标成已知限制。这次第一眼的归因（`StringIO` 解码）就是错的。
- **回放桩要按脚本取数的形状给应答，并确认走的是指定通道**：REST 桩的 `lssystem` 一开始给成了单个对象，脚本按 `resp["result"]` 取不到数据就静默回退 SSH，「REST 通道」的回放其实全走的是 SSH。
- **只改现成 xlsx 的一个单元格时，在 zip 的 XML 层原位替换**（告警 xlsx 模板 2026-12-31 已退役，这条只对别的 xlsx 成品有用；告警内容现在直接改积木文件 `hub/alert-policy/conditions/*.txt`）：用 openpyxl 读回再保存会重新序列化整份文件（列宽、行高、样式都可能跟着变）。先确认目标值在 `xl/worksheets/sheetN.xml` 或 `xl/sharedStrings.xml` 里恰好出现一次，替换后另存为新文件名，再逐单元格比对，并核对合并区域、列宽、行高和其余 zip 条目与旧文件一致。模板文件名带版本号时，包内 alertRule 的 `_source_template` 要同步改；模板和包内规则的条件列表要有用例断言一致。

未导入任何环境，未真机采集；CPython 2.7 未实测。依据、回放记录和未验证项见 [SVC监控_存储池实际状态指标_2026-12-24.md](SVC监控_存储池实际状态指标_2026-12-24.md)。

## 华为存储实测样本校准

见 `华为存储SNMP校准_2026-11-11.md`：身份树与数据树分离、ASN.1类型保留、完整SNMPINDEX、容量MiB到字节换算、硬件字段和用户walk回放。新版套件0.1.7已走导入并重新导出验证；未宣称激活/真机验收。

## 网关启用、同步与立即采集（2026-11-11）

- [请求示例、用户验收与排障结论纠正](监控套件网关启用与立即采集_2026-11-11.md)
- 接口权威：`../../../easyops-collector-service.yaml`；流程：`../../../flows/activate-and-test-monitor-kit.yaml`。

## IBM MQ监控（2026-11-16）

新增 `IBM MQ监控` 0.4.10：绑定现网内置中间件实例模型 `IBMMQ@ONEMODEL`（继承 `ARTIFACT_INST@ONEMODEL`），同时支持Linux和Windows执行节点。采集读取真实CMDB `processList` structs契约（元素字段`cwd/cmdline/pname/confPath/logPaths/ports/user`）；0.4.8复核collector_service与easy_metric_sampler源码后使用`$.processList`让平台按进程展开为单dict JSON字符串，脚本从cmdline解析队列管理器并保留user关联。禁止`$.processList.cmdline.join()`/`$.processList.user.join()`作为simple-script动态参数：join产物是原生数组，违反Agent `ParamGroups []map[string]string`契约，0.4.6因此出现任务无脚本输出。Linux按队列管理器用`su - <user>`执行`dspmq/runmqsc`，Windows保持Agent当前用户执行，字段缺失或非法时回退`dspmq`全量自动发现。再调用 `runmqsc` 采集队列管理器、监听器、通道、本地/传输/死信队列、GET/PUT、通道收发字节数和进程资源；不再暴露 `qmgrName/mqBinPath` 任务参数，模型与进程/cmdline 自动发现规律见 `IBM_MQ监控模型与自动发现_2026-11-16.md`。45个别名指标均已配置中文名。已按Zabbix导出模板对齐队列占用率80%/90%、死信队列深度连续2点Critical、队列管理器/监听器单点异常等阈值；GET/PUT异常按Zabbix禁用触发器处理为仅采集展示。0.2.0曾导入插件`6605ad8dec33d`并激活成功，回读`enabled`、9个指标集、30个别名指标与维度映射、1条资源发现配置均正确。0.4.10完成双平台离线模拟回归、目录/ZIP校验、34项专项单测和两段真实DEBUG日志回放，修复MQSC属性换行、中文运行状态、中文成功回显解析及Python 2 ASCII解码异常；保留0.4.7的IBM MQ 7.5通道/监听器MQSC语法修复，采集脚本不依赖`from __future__ import`，支持默认ERROR与DEBUG前端直读排障日志，尚未导入线上，未创建正式采集任务，也未连接真实 IBM MQ 实例执行采集。

## 主机部署实例监控（2026-11-12）

当前版本 `主机部署实例监控` 0.1.18：绑定 HOST，读取本地缓存，缓存缺失或超过7天时通过 OpenAPI search 刷新 `ARTIFACT_INST@ONEMODEL` 中 `isMonitor=是` 的部署实例；目标定位使用uuid/ip/instanceId单条件，agent配置发现的OpenAPI地址默认使用HTTPS。采集进程、端口、CPU、内存和句柄指标。数据结构、抽象模型更新坑位和导入验收见 `主机部署实例监控_数据结构与离线交付_2026-11-12.md`。

## vCenter监控（2026-11-19）

新增 `vCenter监控` 0.1.0：关联 `CLOUD_PROVIDER@ONEMODEL`（模型零修改），地址默认动态参数 `$.url`（模型已有url属性），username/password 任务参数手填。采集脚本依赖 agent py2 内置 pyVim/pyVmomi（无需 vendor）；一次 SmartConnect 完成认证预检+采集（复用连接，认证失败即跳过本轮）；按数据中心分批 PropertyCollector 拉 ComputeResource/HostSystem/VirtualMachine/Datastore 属性，再分批 QueryPerf（intervalId=20 实时）取数据存储 totalRead/WriteLatency 与宿主机 net.received/transmitted；perf 缺失按实体跳过不伪造。35 个别名指标/5 指标集，维度 vc→datacenter→cluster→datastore/host/vm 名称动态枚举。指标与告警对齐 zabbix54 导出现网（3394项/1362触发器提取归并，见套件 sources.md）：存储空间 usage>85/95%、读写延迟≥1000ms、宿主机重启 uptime≤600s、集群红/黄、电源状态 diff。验收：导入 instanceId=6609e070e86b5 status=available，v1 `/api/v1/plugin/metrics/list` 35/35 别名落库中文名全覆盖（该环境无 v2 collector-metric-names 端点），激活 totalStatus=success 且 metricSet 资源 35 项逐条 success，回读 aliasDims 逐层继承正确；真机采集待部署方建云平台实例后验证。

`vCenter监控` 0.1.1（2026-11-19）：logLevel=DEBUG 的诊断日志统一为**内存缓冲后按 `COLLECT_ERROR:` 协议整体输出到 stdout**——前端把 stdout 全文当错误正文直接展示，跨环境排障免登执行主机取日志；指标 JSON 保留在末尾 `METRICS:` 标记之后可提取复验；cacheDir 参数随之删除（paramDefine 收敛为 address/username/password/timeout/logLevel 5 个）。已 import_update 升级导入（instanceId 不变，回读 version=0.1.1、status=enabled、5 参数）并重新激活 totalStatus=success。该口径已提升为本目录「本地采集日志与缺失指标排障强制要求」的通用规则。

`vCenter监控` 0.1.2（2026-11-19）：排查目标环境手填密码报 `illegal base64 data at input byte 4`，当时误判为形态问题改出 passwordText 明文形态（string+两标志false）——该结论已废弃。

`vCenter监控` 0.1.3（2026-11-20）：**真根因修正**——对比线上 DM监控套件（65dc3d3488b19，密码加密输入且正常工作）：其 password 为 `string + isFromSecret:true + isEncrypt:true` 且**配套隐藏 `secretName` 参数**（display=false、use=collectorParams）；illegal base64 data 的真根因是**缺 secretName 配套参数**导致平台 Secret 解密链路异常，而非两标志为 true 本身。0.1.3 完全对齐 DM 形态：恢复参数名 `password`（string+true+true）+ 新增隐藏 `secretName`，与 DM 套件参数定义同构；demo 环境 import_update 回读 version=0.1.3/enabled、password(string,True,True)+secretName、激活 totalStatus=success。目标环境 password 同名继承（已手工改成 DM 形态，继承值与包定义一致）升级无缝，已填密码值保留。加密口径已更新为唯一权威规范（`../common/套件开发_导入权限与打包规范.md`），validate_monitor_kit 阻断「isFromSecret=true 无 secretName 配套」与「非Secret引用却isEncrypt=true」两类坏形态。0.1.2 的 passwordText 明文形态废弃（参数已从包内移除，升级后任务需重填 password）。

`vCenter监控` 0.1.4（2026-11-20）：目标环境 11.66.19.194 debug-collector-job 实测两项修复。① TLS：目标 pyVim 旧版无 `disableSslCertValidation` 参数（TypeError 后裸调），且该版本默认校验证书报 CERTIFICATE_VERIFY_FAILED——traceback 实证其 SmartConnect 支持 `sslContext` 参数，脚本改为三级降级（①disableSslCertValidation→②sslContext=CERT_NONE→③裸调）。② 密码：读平台源码 `collector_service/agent_job/job_generator.go` 的 `decrypt` 证实——`IsEncrypt` 参数解密失败时 **WARN 后保原值注入**（不报错）；前端 debug 弹窗对加密参数只做轻混淆（`1234Asd!`→base64(`1234.Asd!`)=`MTIzNC5Bc2Qh`），不是平台密文格式 → debug 注入的是未解密混淆值；**正式任务创建链路前端用平台算法加密，decrypt 正常**（DM 套件即此链路）。脚本加密码候选兜底：注入值可 base64 解码为可打印文本时优先用解码值连接、认证失败回退原值；正式任务明文不受影响。排障口径：**验证加密参数链路必须建正式采集任务，debug-collector-job 弹窗对 isEncrypt 参数的注入不代表正式任务**。

### pyVmomi 版本兼容三连坑（2026-11-20~24 目标环境真机三轮回归）

目标环境（vCenter 6.7.0 + 较新 pyVim/pyVmomi 的 py2）真机回归实证三处版本差异，链路逐级打通：
① TLS：旧 pyVim 无 `disableSslCertValidation` 参数但支持 `sslContext`，默认校验证书报
CERTIFICATE_VERIFY_FAILED——三级降级（①disableSslCertValidation→②sslContext=CERT_NONE→③裸调）；
② PropertyCollector 请求侧：较新 pyVmomi 的 TraversalSpec/PropertySpec `type` 字段
CheckField 要求 ManagedObject **类对象**，字符串报 For "type" expected type type——类对象优先、字符串兜底；
③ 响应侧：pyVmomi 对象是托管类实例，**类型名只在 `obj.__class__.__name__` 上**
（`_type`/`type` 实例属性都不存在——社区代码用 isinstance(vim.HostSystem) 判型的原因），
类名即 API 类型名；识别失败的 unknown 按**类名**聚合展示（单条日志，诊断价值高）。
排障口径：真机版本差异只能靠 DEBUG 日志一轮轮收敛，`connect.ok`（含版本号）→
`inventory.datacenters` → `inventory.dc_batch`（各层计数）三级日志足以定位挂点。
### vSphere perf 实时采样范围坑（2026-11-24 目标环境 306 条指标回归）

真机 306 条指标全量产出后 perf 链路补齐：vSphere 实时采样（intervalId=20）仅对
HostSystem/VirtualMachine 有效；**Datastore 是聚合实体只有历史间隔**（300s 起，
Zabbix datastore latency 也用 300）——传 20 报 `InvalidArgument: querySpec.interval`；
且 Datastore 与 HostSystem 混在同一批 `QueryPerf` 调用时**一损俱损**（单个非法
interval 让整批失败，拖死宿主机网络指标）。修复：按实体类型分组（HostSystem=20
实时、Datastore=300 历史取最新样本）独立调用，组间互不拖累；查不到按组 WARN 跳过
不伪造值（perf 挂了只影响存储延迟与宿主机网络四项，状态/使用率指标不受影响）。
**存储延迟最终定稿（0.1.12）**：0.1.11 真机 `perf.resolved` 统计定案——Datastore
实体 300 历史组 requested=58、resolved=0（vCenter 6.7 不产生该实体的性能数据）。
最终方案走**宿主机视角**（Zabbix datastore latency 同款链路）：Datastore 属性请求
加 `host` 挂载关系 → HostSystem 实体上按 `PerfMetricId(instance=<存储名>)` 查
`datastore.totalRead/WriteLatency`（实时 20，数据可靠）→ 跨挂载宿主机取最大
（峰值口径）。经验：vSphere 性能查询遇实体「请求成功但无数据」时，优先换数据源
视角（聚合实体的计数器往往挂在成员实体上），而不是调间隔或等数据。

### 激活请求经网关被 301 降级 GET 的坑（2026-11-19）

api-cli 经前端网关调 `kit.activate`（合约路径 `@1.0.19`）时，网关对合约路径返回重定向，POST 被降级为 GET，后端报「register: POST ... req: GET ... Matching route not found」——降级与 http/https 入口无关（https+insecure 复现同样错误）。已验证可用配方即 `systems.yaml#collector_service.runtime.gateway_monitor_lifecycle.internal_activation`：curl 直连 `EASYOPS_COLLECTOR_SERVICE_BACKEND_URL`（:12000）POST `/api/v1/collector/kit/activate`，headers 带 Host/org/user + `giraffe-contract-name: easyops.api.collector_service.job.ActivateCollectorKit`（无@版本），body 不变，返回 code=0/totalStatus=success。api-cli `--insecure` 用于跳过自签证书校验（网关 HTTPS 需要）；导入手感是 curl -F 直连 8151。

## 指标、维度显示名中文化：12 个存量套件（2026-12-24）

用户发现监控套件「指标维度的别名都没有翻译成中文」，要求统一处理，并把规定写进开发知识（见本文开头「指标、维度别名的显示名必须用中文」）。hub 的 20 个监控套件包里，8 个包的维度显示名是英文、5 个套件的是空的；除 IBM MQ 外 11 个套件各升一个版本（存储设备SNMP 0.1.11、操作系统SNMP 0.1.14、物理服务器SNMP 0.1.14、主机部署实例 0.1.24、物理服务器IPMI 0.1.5、Oracle 0.1.6、路由器 1.4.7、交换机监控 0.1.7、通用交换机 1.2.6、应用服务端口拨测 1.1.1、SVC 1.0.13），IBM MQ 在未合并分支的 0.4.18 基础上做成 0.4.19。采集逻辑、指标、告警规则都没有变。各套件回归通过（含真实 Python 2.7），lint 与改动前逐项相同；未导入任何环境，未真机采集。细节见 [指标与维度显示名用中文_2026-12-24.md](指标与维度显示名用中文_2026-12-24.md)。

这次立下的做法（以后给存量套件做「只改定义」的批量改动时照做）：

- **改写 JSON 定义用文本原位替换，不重新序列化**：存量套件的 `alias_metric.json` 有紧凑单行、缩进 0 / 2 / 4、不同键顺序好几种写法，靠「猜序列化参数再整体重写」在主机部署实例上就被拦了。只替换目标值，再用解析结果做前后校验，对不上不写文件。
- **升版本不只是 `plugin.yaml`**：采集脚本里的 `VERSION` 常量、`package.conf.yaml`、readme 里引用的配套文件名（告警模板已退役，不再有模板文件名要跟着走）、测试里的版本常量和成品文件名都要跟着走。路由器、交换机、端口拨测、Oracle、IBM MQ、主机部署实例都是被测试拦下来才补齐的。构建脚本有的不同步 `.py`（路由器要手工从 `.orig` 复制）、有的不写 `plugin.yaml` 的版本号，跑之前看一眼。
- **成品能否由构建脚本复现，先比一次再决定怎么出新包**：IPMI 真构建出来的 `plugin.yaml`、`package.conf.yaml` 与 hub 里经过验证的成品写法不同（平台导出后的展开格式），所以成品用原位改写，构建脚本只同步改掉以后会留英文的那一行。
- **查表键是 `dimName`，不是 `originDimName`**：物理服务器 SNMP 的原始标签是带点的 `snmp.server.cpu_name`，按原始标签查表整包被拦。
- **同模型共用别名的套件，翻译后核对 `dims` 逐字段相同**：通用交换机与交换机（Python）34 个同名别名。与另一个模型共用的同名别名（路由器）只保证共同维度的显示名一致，维度个数不同是原本就有的。
- **测试里钉着「旧定义不动」的基线哈希时，先证明再改**：把旧文件按对照表替换显示名，确认结果与新文件逐项相等，再更新哈希，并在旁边写明为什么变。
- **改版本号的工具要保留原来的引号风格**：`version: 1.1.0` 被写成 `version: "1.1.1"` 语义相同，但测试断言的是原文，差异里也多出一处无关改动。
- **用新规则过一遍存量成品再上线规则**：校验器加检查前，先对 hub 全部包跑一遍，确认会被拦的只有准备修的那些；别的会话正在做的套件（IBM MQ 当时有两个未发布的版本）要单独问清怎么处理。
