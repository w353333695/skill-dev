# 退役的包内告警规则（对账基线）

2026-12-31 起监控套件包不再带 `alertRule/`，告警内容以告警策略积木交付（`hub/alert-policy/`）。这里留的是重打前各套件包里的告警规则 JSON 原件，
内容一字未改，只作「监控什么、阈值多少」的对账基线：

- 有构建脚本的套件（路由器、交换机、光纤交换机、SVC）：离线回归拿它和构建脚本里的条件定义逐条对账；
- 没有构建脚本的套件（BCS、BWS、物理服务器Redfish、主机Ping、存储设备SNMP、物理服务器SNMP、深信服AD）：
  `development/scripts/migrate_alert_xlsx_to_pieces.py` 以它为条件来源，经 `alert_best_practice.py` 按最佳实践整形后写出积木。

文件名 = 套件名（plugin.yaml 的 `name`）。不要改这里的文件；要改告警内容去改积木的设计登记（`alert_best_practice.KIT_DESIGN`）或构建脚本。

| 文件 | 取自（重打前的成品包） | 包内路径 | sha256 前 12 位 |
|---|---|---|---|
| `BCS监控.json` | BCS监控套件.zip | `BCS监控套件/alertRule/BCS监控.json` | `11c5af7f6285` |
| `BWS监控.json` | BWS监控套件.zip | `BWS监控套件/alertRule/BWS监控.json` | `ca540e5c6b18` |
| `物理服务器Redfish监控套件.json` | 物理服务器Redfish监控套件_1.0.18.zip | `alertRule/【物理服务器】通用告警.json` | `6a1dc090eb36` |
| `主机Ping监控.json` | 监控套件_主机Ping监控_0.1.0.zip | `主机Ping监控/alertRule/主机Ping监控.json` | `9d6fcbcb7699` |
| `存储设备SNMP监控-存储模型.json` | 监控套件_存储设备SNMP监控_0.1.11.zip | `存储设备SNMP监控-存储模型/alertRule/存储设备SNMP告警.json` | `cb837c3dfe72` |
| `物理服务器SNMP监控.json` | 监控套件_物理服务器SNMP监控_0.1.14.zip | `物理服务器SNMP监控/alertRule/物理服务器SNMP告警.json` | `2513c0db8887` |
| `深信服AD负载均衡器监控.json` | 监控套件_深信服AD负载均衡器监控_1.0.4.zip | `深信服AD负载均衡器监控/alertRule/深信服AD负载均衡器监控.json` | `22c0f2ef2963` |
| `交换机监控.json` | 监控套件_交换机监控_0.1.7.zip | `交换机监控/alertRule/交换机监控.json` | `b12ff1024485` |
| `光纤交换机监控.json` | 监控套件_光纤交换机监控_1.0.24.zip | `光纤交换机监控/alertRule/光纤交换机监控.json` | `c69323e9d407` |
| `路由器监控.json` | 监控套件_路由器监控_1.4.7.zip | `路由器监控/alertRule/路由器监控.json` | `4e59f3705ba6` |
| `SVC监控套件.json` | 监控套件_SVC监控_1.0.14.zip | `SVC监控套件/alertRule/SVC监控套件.json` | `b83d0a5683c1` |
