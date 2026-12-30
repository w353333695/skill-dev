#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""构建「路由器监控」监控套件 1.4.7（定义 → 告警条件积木 → 打包 → 校验）。

做什么（全部幂等，可重复执行）：
  1. 指标定义：已有 16 个指标原样保留（只补全与 tagDefine 一致的 labels，已验证套件的写法），
     追加 16 个对齐 Zabbix 的指标和 3 个文本指标（端口实际状态、端口接收光功率状态、端口发送光功率状态）到 origin_metric.json /
     alias_metric.json / metric_set.json；光功率状态的说明（档位与门限）取自共用的参考定义 scripts/optical_state.py；
  2. 告警条件积木（两段，2026-12-16 用户要求的「一条规则、两组条件策略」改以积木交付），条件只在本脚本定义一次
     （套件原有 5 条是下面的 EXISTING_CONDITIONS 常量，新增 12 条是 new_conditions()）：
     · 路由器监控-常规阈值（条件关系「或」）= 套件原有的 5 条（CPU、内存、温度、风扇、电源；原有的「端口运行状态变化」
       已移到下一组）+ 12 条对齐 Zabbix 的新增；
     · 路由器监控-端口状态（条件关系「且」）= 端口运行状态码（m_port_oper_status，数值）发生变化（突增突降）
       且 端口实际状态（m_port_oper_state，文本）不等于 up——只在端口变成非正常状态时报，一直 down 的端口不报，
       恢复 up 也不报。两个条件必须是两个指标：平台对同一指标只保留一个条件（构造逻辑在 scripts/alert_status_and.py）；
     构建时写到 hub/alert-policy/conditions/告警条件_路由器监控.txt（development/scripts/alert_pieces.py，内容相同不写盘）。
     套件包里不再放 alertRule，也不再配套告警规则模板；
  3. 打包：监控套件_路由器监控_1.4.7.zip（单根目录、目录先于文件、目录 0755/文件 0664、固定时间戳）及 .sha256；
  4. 校验：对套件目录和 ZIP 各跑一次 validate_monitor_kit.py。

积木怎么用：平台工具「告警策略积木导入」先「预览」再「导入」，然后在「告警规则」编辑页绑定到规则
（formats/alert-kit/alert-policy-pieces.yaml）。端口状态这组条件（关系为且）的实际触发与恢复行为没法离线验证，
导入前先在目标环境用一个测试端口验证（见 scripts/alert_status_and.py 的模块说明）。

用法：
  python3 build_router_monitor_kit.py                      # 1~4 全做，产物输出到仓库 tmp/router-monitoring-build/
  python3 build_router_monitor_kit.py --output-dir <目录>   # 指定产物目录
  python3 build_router_monitor_kit.py --definitions-only    # 只做 1~2（刷新开发目录里的定义与积木文件，不打包）
  python3 build_router_monitor_kit.py --check               # 只做 4 里对开发目录的校验（不写任何文件）

退出码：0 成功；1 校验失败或文件缺失；2 参数错误。
不连接任何环境；只写开发目录、输出目录和 hub/alert-policy/conditions/ 下的积木文件。
"""
import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))      # 让构建脚本能 import 同目录的 alert_pieces、alert_status_and、optical_state
import alert_pieces
import alert_status_and
import optical_state

BASE_DIR = Path(__file__).resolve().parents[1]          # .../platforms/easyops/development
REPO_ROOT = BASE_DIR.parents[4]
KIT = BASE_DIR / "monitor-kits/router-monitoring"
VALIDATOR = BASE_DIR / "scripts/validate_monitor_kit.py"
KIT_NAME = "路由器监控"
VERSION = "1.4.7"
OBJECT_ID = "ROUTER@ONEMODEL"
SOURCE = "build_router_monitor_kit.py"
DEFAULT_OUTPUT = REPO_ROOT / "tmp" / "router-monitoring-build"
# 告警条件积木：hub/alert-policy/conditions/告警条件_路由器监控.txt，一个文件两段
REGULAR_PIECE_NAME = "路由器监控-常规阈值"
PORT_PIECE_NAME = "路由器监控-端口状态"
PIECE_NOTES = [
    u"告警策略积木：%s（%s）" % (KIT_NAME, OBJECT_ID),
    u"来源：套件「%s」%s；由 development/scripts/%s 生成，不要手改——改条件请改构建脚本后重新构建。" % (KIT_NAME, VERSION, SOURCE),
    u"导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。",
    u"组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。",
    u"字段与写法：formats/alert-kit/alert-policy-pieces.yaml",
]
# 端口状态这组条件（关系为且）：状态码发生变化 且 实际状态不等于正常值
PORT_STATUS_METRIC = "m_port_oper_status"                  # 状态码（数值）
PORT_STATE_METRIC = "m_port_oper_state"                   # 实际状态（文本）
PORT_STATE_NORMAL = "up"                                 # 实际状态的正常值
PORT_STATUS_LEVELS = ("warning", "critical")              # 沿用原「端口运行状态变化」条件的级别
PORT_DESCRIPTION = (
    "路由器端口状态告警（条件关系：且）：端口运行状态码（m_port_oper_status）发生变化（突增突降），"
    "且 端口实际状态（m_port_oper_state）不等于 up 时告警。只在端口变成非正常状态时报；一直 down 的端口不报，"
    "端口恢复 up 也不报。连续 1 点命中 1 点触发；不自动恢复，须人工确认关闭。级别 warning、critical。"
)
# 进包文件（显式清单：开发目录里的缓存等不会被打进包；新流程的套件包不再放 alertRule）
PACKAGE_FILES = (
    "plugin.yaml", "package.conf.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json",
    "readme", "resource_discovery_define.json", "ROUTER@ONEMODEL.json", "dashboard/概览.json", "dashboard/端口状态.json",
    "src/%s.py" % KIT_NAME, "src/%s.orig" % KIT_NAME,
)
PACKAGE_DIRS = ("", "dashboard", "src")
D_IP = {"dimDisplayName": "设备IP", "dimName": "ip", "isArray": False, "originDimName": "ip"}
D_PORT = {"dimDisplayName": "端口名称", "dimName": "port_name", "isArray": False, "originDimName": "port_name"}
SET_REACH = "可达性指标"
SET_STATUS = "系统状态指标"
SET_PORT = "端口指标"

# ---------------------------------------------------------------------------
# 新增指标目录（单一事实源）：
#   (原始指标键=别名名, 中文名, 单位, 维度, 指标集, 说明, OID 来源[, 数据类型])
# 第 8 项可省略，默认 double；文本指标写 string（平台别名指标的 dataType 取值：double / long / string）。
# ---------------------------------------------------------------------------
METRICS = (
    ("ping_available", "Ping可达", "", ("ip",), SET_REACH,
     "ICMP Ping 可达性：至少收到1个回应为1，全部丢包为0（对齐 Zabbix icmpping）", "系统 ping 命令"),
    ("ping_packet_loss_pct", "Ping丢包率", "percent", ("ip",), SET_REACH,
     "本轮 Ping 的丢包率百分比；全部丢包时不输出（对齐 Zabbix icmppingloss）", "系统 ping 命令"),
    ("ping_rtt_avg_ms", "平均往返时延", "ms", ("ip",), SET_REACH,
     "本轮 Ping 的平均往返时延（毫秒）；全部丢包时不输出（对齐 Zabbix icmppingsec）", "系统 ping 命令"),
    ("snmp_available", "SNMP可达", "", ("ip",), SET_REACH,
     "sysDescr 前置检查结果：1 可达，0 不可达（对齐 Zabbix zabbix[host,snmp,available]）", "1.3.6.1.2.1.1.1.0"),
    ("m_uptime", "运行时长", "s", ("ip",), SET_STATUS,
     "设备自本次启动以来的运行秒数；先取 snmpEngineTime，取不到取 sysUpTime×0.01（对齐 Zabbix system.uptime）",
     "1.3.6.1.6.3.10.2.1.3.0 / 1.3.6.1.2.1.1.3.0"),
    ("m_stp_topchanges", "STP拓扑变化次数", "次", ("ip",), SET_STATUS,
     "自启动以来 STP 拓扑变化的累计次数（对齐 Zabbix stp.topchange，仅采集不告警）", "1.3.6.1.2.1.17.2.4.0"),
    ("m_port_speed_mbps", "端口速率", "Mbps", ("ip", "port_name"), SET_PORT,
     "端口当前协商速率，单位 Mbps（对齐 Zabbix net.if.speed）", "1.3.6.1.2.1.31.1.1.1.15"),
    ("m_port_duplex_status", "端口双工状态", "", ("ip", "port_name"), SET_PORT,
     "端口双工状态：1 未知，2 半双工，3 全双工（对齐 Zabbix net.if.duplex）", "1.3.6.1.2.1.10.7.2.1.19"),
    ("m_port_in_utilization", "端口入带宽利用率", "%", ("ip", "port_name"), SET_PORT,
     "入方向带宽利用率百分比 = 每秒入字节×8 ÷ 端口速率；由二次采样计算（对齐 Zabbix High bandwidth usage）",
     "ifHCInOctets + ifHighSpeed"),
    ("m_port_out_utilization", "端口出带宽利用率", "%", ("ip", "port_name"), SET_PORT,
     "出方向带宽利用率百分比 = 每秒出字节×8 ÷ 端口速率；由二次采样计算（对齐 Zabbix High bandwidth usage）",
     "ifHCOutOctets + ifHighSpeed"),
    ("m_port_in_errors_rate", "端口入错误率", "个/s", ("ip", "port_name"), SET_PORT,
     "入方向每秒错误包数；由二次采样计算（对齐 Zabbix net.if.in.errors 的 CHANGE_PER_SECOND）", "1.3.6.1.2.1.2.2.1.14"),
    ("m_port_out_errors_rate", "端口出错误率", "个/s", ("ip", "port_name"), SET_PORT,
     "出方向每秒错误包数；由二次采样计算（对齐 Zabbix net.if.out.errors 的 CHANGE_PER_SECOND）", "1.3.6.1.2.1.2.2.1.20"),
    ("m_port_in_discards_rate", "端口入丢包率", "个/s", ("ip", "port_name"), SET_PORT,
     "入方向每秒丢弃包数；由二次采样计算（对齐 Zabbix net.if.in.discards 的 CHANGE_PER_SECOND）", "1.3.6.1.2.1.2.2.1.13"),
    ("m_port_out_discards_rate", "端口出丢包率", "个/s", ("ip", "port_name"), SET_PORT,
     "出方向每秒丢弃包数；由二次采样计算（对齐 Zabbix net.if.out.discards 的 CHANGE_PER_SECOND）", "1.3.6.1.2.1.2.2.1.19"),
    ("m_port_rx_power", "端口接收光功率", "dBm", ("ip", "port_name"), SET_PORT,
     "光模块接收光功率 dBm（原值×0.01，仅 H3C、华为品牌输出；对齐 Zabbix net.if.rx.power）",
     "H3C 25506.2.70.1.1.1.9 / 旧版 2011.10.2.70.1.1.1.9 / 华为 2011.5.25.31.1.1.3.1.8"),
    ("m_port_tx_power", "端口发送光功率", "dBm", ("ip", "port_name"), SET_PORT,
     "光模块发送光功率 dBm（原值×0.01，仅 H3C、华为品牌输出；对齐 Zabbix net.if.tx.power）",
     "H3C 25506.2.70.1.1.1.12 / 旧版 2011.10.2.70.1.1.1.12 / 华为 2011.5.25.31.1.1.3.1.9"),
    # v1.4.2：状态码与实际状态分别采集为两个指标——m_port_oper_status 是状态码，本项是实际状态文本
    ("m_port_oper_state", "端口实际状态", "", ("ip", "port_name"), SET_PORT,
     "端口运行状态码对应的实际状态文本：up / down / testing / unknown / dormant / notPresent / lowerLayerDown"
     "（状态码见「端口运行状态」；标准之外的取值记 other(<码>)）", "由 ifOperStatus 状态码 1.3.6.1.2.1.2.2.1.8 换算",
     "string"),
    # v1.4.6：光功率状态（文本）拆成接收、发送两个，各由同一行的光功率算出；说明取自共用的参考定义 scripts/optical_state.py
    ("m_port_rxpower_state", "端口接收光功率状态", "", ("ip", "port_name"), SET_PORT,
     optical_state.description("rx", u"端口接收光功率"),
     "由光模块接收光功率 m_port_rx_power 换算（H3C 25506.2.70.1.1.1 / 华为 2011.5.25.31.1.1.3.1）", "string"),
    ("m_port_txpower_state", "端口发送光功率状态", "", ("ip", "port_name"), SET_PORT,
     optical_state.description("tx", u"端口发送光功率"),
     "由光模块发送光功率 m_port_tx_power 换算（H3C 25506.2.70.1.1.1 / 华为 2011.5.25.31.1.1.3.1）", "string"),
)
NEW_METRIC_KEYS = [row[0] for row in METRICS]
NEW_METRIC_SETS = [SET_REACH, SET_STATUS]
# 已停用、曾经由本脚本写入定义文件的指标：构建时从 origin_metric.json / alias_metric.json 里去掉。
# sync_metrics() 只替换「现在清单里」的指标，从 METRICS 里删掉的指标不会被自动清出去，会残留在包里。
RETIRED_METRIC_KEYS = ("m_port_power_state",)      # 1.4.5 合在一起的端口光功率状态（未部署）→ 1.4.6 拆成接收、发送两个
def alias_name(key):
    """新增指标的原始指标键就是别名指标名（与光纤交换机、主机Ping等已验证套件一致）。"""
    return key


def data_type(row):
    """METRICS 行的第 8 项：数据类型，省略时为 double。"""
    return row[7] if len(row) > 7 else "double"


def origin_entry(key, labels, unit="", data_type="double"):
    return {"agentType": "easyops", "dataType": data_type, "instanceId": "", "key": key, "labels": list(labels),
            "metricType": "gauge", "tagDefine": [{"name": name, "readOnly": False} for name in labels], "unit": unit}


def alias_entry(key, display, unit, labels, metric_set, description, data_type="double"):
    # 维度显示名沿用套件已有别名的写法（设备IP / 端口名称）
    dims = [(D_IP if name == "ip" else D_PORT) for name in labels]
    return {"dataType": data_type, "description": description, "dims": [dict(d) for d in dims],
            "displayName": display, "expression": "", "metricSet": [metric_set], "name": alias_name(key),
            "objectId": OBJECT_ID, "originalMetrics": [key], "type": "normal", "unit": unit}


# ---------------------------------------------------------------------------
# 告警条件（单一事实源）。阈值取 Zabbix 华为/Brocade 口径，级别只用 warning/critical。
# ---------------------------------------------------------------------------
def _condition(metric, ctype, levels, count, window, recover):
    return {"alertCount": count, "alertDims": None, "mode": "static", "recoverCount": recover, "type": ctype,
            "detectWindow": window, "metricName": metric,
            "comparators": [{"level": level, "threshold": value, "displayThreshold": value, "tolerance": 0, "type": ctype}
                            for level, value in levels]}


def threshold(metric, value, level="warning"):
    """阈值类：连续 3 点超阈值告警，1 点回落恢复。"""
    return _condition(metric, "bigger_than", ((level, value),), 3, 3, 1)


def new_conditions():
    # (条件, 对应 Zabbix 触发器)
    return [
        (_condition("ping_available", "equal", (("critical", 0),), 3, 3, 0), "主机连续三次PING检测失败 (High)"),
        (threshold("ping_packet_loss_pct", 20), "主机PING监测丢包率超过{$ICMP_LOSS_WARN}% (Warning, 华为 20)"),
        (threshold("ping_rtt_avg_ms", 500), "主机PING检测响应时间超过{$ICMP_RESPONSE_TIME_WARN}s (Warning, 华为 0.5s)"),
        (_condition("snmp_available", "equal", (("warning", 0),), 3, 3, 1), "该设备SNMP接口超过{$SNMP.TIMEOUT}采集不到数据 (Warning)"),
        (_condition("m_uptime", "smaller_than", (("warning", 600),), 3, 3, 1), "设备SNMP接口重启，运行时间小于10分钟 (Warning)"),
        (threshold("m_port_in_utilization", 90), "Interface: High bandwidth usage (>{$IF.UTIL.MAX}%) (Warning, 华为 90)"),
        (threshold("m_port_out_utilization", 90), "Interface: High bandwidth usage (>{$IF.UTIL.MAX}%) (Warning, 华为 90)"),
        (threshold("m_port_in_errors_rate", 2), "Interface: High error rate (>{$IF.ERRORS.WARN} for 5m) (Warning, 华为 2/s)"),
        (threshold("m_port_out_errors_rate", 2), "Interface: High error rate (>{$IF.ERRORS.WARN} for 5m) (Warning, 华为 2/s)"),
        (_condition("m_port_duplex_status", "equal", (("warning", 2),), 1, 1, 1), "Interface: In half-duplex mode (Warning)"),
        (_condition("m_port_rx_power", "smaller_than", (("warning", -15),), 3, 3, 1), "光口收发光功率异常(<-15dBm) (Average)"),
        (_condition("m_port_tx_power", "smaller_than", (("warning", -15),), 3, 3, 1), "光口收发光功率异常(<-15dBm) (Average)"),
    ]


# ---------------------------------------------------------------------------
# 套件原有的 5 条常规条件（CPU、内存、温度、风扇、电源），逐字段照抄自 1.3.3 基线的包内规则
# （tests/monitor-kits/fixtures/router/baseline_alertRule_v1.3.3.json 的前 5 条；基线第 6 条「端口运行状态」
# 1.4.3 起移出常规条件，改成端口状态那段积木）。以前构建时从 alertRule/路由器监控.json 里读出来再追加新条件，
# 规则 JSON 随包内 alertRule 一起去掉后，这 5 条搬成常量，仍然只在本脚本定义一次。
# ---------------------------------------------------------------------------
EXISTING_CONDITIONS = (
    {"alertCount": 3, "alertDims": None, "comparators": [
        {"level": "info", "threshold": 60, "displayThreshold": 60, "tolerance": 0, "type": "bigger_than"},
        {"level": "warning", "threshold": 70, "displayThreshold": 70, "tolerance": 0, "type": "bigger_than"},
        {"level": "critical", "threshold": 90, "displayThreshold": 90, "tolerance": 0, "type": "bigger_than"}],
     "detectWindow": 3, "metricName": "snmp_netware_cpu_utilization", "mode": "static", "recoverCount": 1, "type": "bigger_than"},
    {"alertCount": 3, "alertDims": None, "comparators": [
        {"level": "info", "threshold": 70, "displayThreshold": 70, "tolerance": 0, "type": "bigger_than"},
        {"level": "warning", "threshold": 80, "displayThreshold": 80, "tolerance": 0, "type": "bigger_than"},
        {"level": "critical", "threshold": 90, "displayThreshold": 90, "tolerance": 0, "type": "bigger_than"}],
     "detectWindow": 3, "metricName": "snmp_netware_memory_utilization", "mode": "static", "recoverCount": 1, "type": "bigger_than"},
    {"alertCount": 3, "alertDims": None, "comparators": [
        {"level": "warning", "threshold": 60, "displayThreshold": 60, "tolerance": 0, "type": "bigger_than"},
        {"level": "critical", "threshold": 75, "displayThreshold": 75, "tolerance": 0, "type": "bigger_than"}],
     "detectWindow": 3, "metricName": "snmp_netware_temperature_val", "mode": "static", "recoverCount": 1, "type": "bigger_than"},
    {"alertCount": 1, "alertDims": [], "comparators": [
        {"displayThreshold": [None, None], "displayUnit": "", "level": "warning",
         "params": [{"key": "offset", "value": 0}, {"key": "window", "value": 8}], "threshold": [None, None], "tolerance": 0},
        {"displayThreshold": [None, None], "displayUnit": "", "level": "critical",
         "params": [{"key": "offset", "value": 0}, {"key": "window", "value": 8}], "threshold": [None, None], "tolerance": 0}],
     "detectWindow": 1, "metricName": "snmp_netware_fan_status", "mode": "static", "recoverCount": 0, "type": "diff"},
    {"alertCount": 1, "alertDims": [], "comparators": [
        {"displayThreshold": [None, None], "displayUnit": "", "level": "warning",
         "params": [{"key": "offset", "value": 0}, {"key": "window", "value": 8}], "threshold": [None, None], "tolerance": 0},
        {"displayThreshold": [None, None], "displayUnit": "", "level": "critical",
         "params": [{"key": "offset", "value": 0}, {"key": "window", "value": 8}], "threshold": [None, None], "tolerance": 0}],
     "detectWindow": 1, "metricName": "snmp_netware_power_status", "mode": "static", "recoverCount": 0, "type": "diff"},
)
REGULAR_DESCRIPTION = (
    "路由器监控常规阈值策略（条件关系：或，任一条件命中即报；不含端口运行状态）。"
    "前 5 条为套件原有条件（CPU 60/70/90、内存 70/80/90、温度 60/75、风扇/电源状态变化），"
    "后 12 条对齐 Zabbix 现网模板（华为/Brocade 口径）：Ping 连续 3 次不可达严重、丢包率>20%、平均往返时延>500ms；"
    "SNMP 连续 3 点不可达；运行时长<600 秒（重启）；端口入/出带宽利用率>90%、入/出错误率>2 个/秒；端口半双工；"
    "接收/发送光功率<-15dBm。阈值类均为连续 3 点触发、1 点恢复。"
    "端口运行状态的变化告警是另一段积木「" + PORT_PIECE_NAME + "」（条件关系：且）。"
)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump_lines(rows):
    """一行一条（与套件原有文件格式一致）。"""
    return "[\n" + ",\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n]\n"


def sha256_of(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sync_metrics():
    managed = list(NEW_METRIC_KEYS) + list(RETIRED_METRIC_KEYS)      # 现在的清单 + 已停用的：都由本脚本管理，先摘出去再按清单写回
    origin = [row for row in load_json(KIT / "origin_metric.json") if row.get("key") not in managed]
    alias = [row for row in load_json(KIT / "alias_metric.json") if row.get("name") not in [alias_name(k) for k in managed]]
    for row in origin:
        if not row.get("labels"):
            row["labels"] = [tag["name"] for tag in row.get("tagDefine", [])]
    origin += [origin_entry(row[0], row[3], row[2], data_type(row)) for row in METRICS]
    alias += [alias_entry(*row[:6], data_type(row)) for row in METRICS]
    sets = load_json(KIT / "metric_set.json")
    names = [row["name"] for row in sets]
    for name in NEW_METRIC_SETS:
        if name not in names:
            sets.append({"name": name})
    (KIT / "origin_metric.json").write_text(dump_lines(origin), encoding="utf-8")
    (KIT / "alias_metric.json").write_text(dump_lines(alias), encoding="utf-8")
    (KIT / "metric_set.json").write_text(json.dumps(sets, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return len(origin), len(alias), len(sets)


def alias_row(name):
    row = [item for item in load_json(KIT / "alias_metric.json") if item["name"] == name]
    if not row:
        raise SystemExit("alias_metric.json 里找不到指标 %s" % name)
    return row[0]


def regular_conditions():
    """常规阈值这组条件（关系为或）：套件原有 5 条 + 对齐 Zabbix 的 12 条。每次都返回新对象，调用方改不到常量。"""
    return json.loads(json.dumps(list(EXISTING_CONDITIONS))) + [condition for condition, _source in new_conditions()]


def regular_strategy():
    """常规阈值那段积木对应的条件策略（关系为或）。"""
    return {
        "name": REGULAR_PIECE_NAME, "objectId": OBJECT_ID, "conditionType": "metricThreshold", "conditionsOperator": "or",
        "alertInterval": alert_status_and.ALERT_INTERVAL,
        "effectiveTime": json.loads(json.dumps(alert_status_and.EFFECTIVE_TIME)),
        "eventFilterQuery": json.loads(json.dumps(alert_status_and.EVENT_FILTER)),
        "upgradeCondition": {"enable": False},
        "description": REGULAR_DESCRIPTION,
        "multiConditions": regular_conditions(),
    }


def port_status_strategy():
    """端口状态这组条件（关系为且）：状态码发生变化 且 实际状态不等于 up。

    两个条件落在两个指标上（m_port_oper_status 数值、m_port_oper_state 文本）——平台对同一指标只保留一个条件。
    显示名、维度取自套件的别名指标定义；生效时间、告警间隔与常规阈值那段相同。
    """
    code, state = alias_row(PORT_STATUS_METRIC), alias_row(PORT_STATE_METRIC)
    return alert_status_and.status_and_strategy(
        PORT_STATUS_METRIC, code["displayName"], code["dims"], PORT_STATE_METRIC, state["displayName"], state["dims"],
        PORT_STATE_NORMAL, PORT_STATUS_LEVELS, OBJECT_ID, PORT_PIECE_NAME, description=PORT_DESCRIPTION)


def condition_pieces():
    """两段告警条件积木（规范积木，import 工具的字段形态）：常规阈值（或）在前，端口状态（且）在后。"""
    return [alert_pieces.condition_piece(strategy, kit=KIT_NAME, kit_version=VERSION, name=name, source=SOURCE)
            for strategy, name in ((regular_strategy(), REGULAR_PIECE_NAME), (port_status_strategy(), PORT_PIECE_NAME))]


def write_alert_pieces():
    """写出积木文件 hub/alert-policy/conditions/告警条件_路由器监控.txt（整体重写，内容相同不写盘）。返回 (路径, 是否改动)。"""
    return alert_pieces.write_pieces("condition", KIT_NAME, condition_pieces(), PIECE_NOTES)


def pack(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_path = output_dir / ("监控套件_%s_%s.zip" % (KIT_NAME, VERSION))
    tmp_path = zip_path.with_suffix(".zip.part")
    with zipfile.ZipFile(str(tmp_path), "w", zipfile.ZIP_DEFLATED) as archive:
        for folder in PACKAGE_DIRS:
            info = zipfile.ZipInfo(KIT_NAME + ("/" if folder == "" else "/" + folder + "/"), (1980, 1, 1, 0, 0, 0))
            info.external_attr = (stat.S_IFDIR | 0o755) << 16
            info.create_system = 3
            archive.writestr(info, b"")
        for rel in PACKAGE_FILES:
            info = zipfile.ZipInfo(KIT_NAME + "/" + rel, (1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o664 << 16
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, (KIT / rel).read_bytes())
    os.replace(str(tmp_path), str(zip_path))
    (output_dir / (zip_path.name + ".sha256")).write_text("%s  %s\n" % (sha256_of(zip_path), zip_path.name), encoding="utf-8")
    return zip_path


def validate(target):
    result = subprocess.run([sys.executable, str(VALIDATOR), str(target)], capture_output=True, text=True)
    return result.returncode, (result.stdout + result.stderr).strip()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=u"构建「路由器监控」监控套件：指标定义、告警条件积木（hub/alert-policy/conditions/）、ZIP 打包与校验",
        epilog=(
            u"示例:\n"
            u"  python3 build_router_monitor_kit.py                                   # 全流程，产物在 tmp/router-monitoring-build/\n"
            u"  python3 build_router_monitor_kit.py --output-dir /path/to/out         # 指定产物目录\n"
            u"  python3 build_router_monitor_kit.py --definitions-only                # 只刷新开发目录里的定义与积木文件，不打包\n"
            u"  python3 build_router_monitor_kit.py --check                           # 只校验开发目录\n"
            u"\n"
            u"产物: 监控套件_路由器监控_%s.zip 与 .sha256；告警条件积木 hub/alert-policy/conditions/告警条件_路由器监控.txt\n"
            u"      （两段：%s「或」17 条、%s「且」）；套件包里不带 alertRule\n"
            u"退出码: 0 成功; 1 校验失败或文件缺失; 2 参数错误\n"
            u"安全: 不连接任何环境；只写开发目录、输出目录和积木文件" % (VERSION, REGULAR_PIECE_NAME, PORT_PIECE_NAME)
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT), help="ZIP 与 .sha256 的输出目录（默认：仓库 tmp/router-monitoring-build）")
    parser.add_argument("--definitions-only", action="store_true", help="只生成指标定义与告警条件积木，不打包")
    parser.add_argument("--check", action="store_true", help="只校验开发目录，不写任何文件")
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    args = parser.parse_args(argv)
    if args.check:
        code, text = validate(KIT)
        print(text)
        return 0 if code == 0 else 1
    origin_count, alias_count, set_count = sync_metrics()
    pieces_path, changed = write_alert_pieces()
    print("指标: origin=%d alias=%d metricSets=%d（新增 %d）" % (origin_count, alias_count, set_count, len(METRICS)))
    print("告警: 积木 %s（%s）" % (pieces_path, "已更新" if changed else "内容未变"))
    regular = regular_conditions()
    print("告警:   %s %d 条（套件原有 %d 条 + 对齐 Zabbix 新增 %d 条，条件关系「或」）"
          % (REGULAR_PIECE_NAME, len(regular), len(EXISTING_CONDITIONS), len(regular) - len(EXISTING_CONDITIONS)))
    print("告警:   %s 1 组（%s 突增突降 且 %s 不等于 %s，条件关系「且」）"
          % (PORT_PIECE_NAME, PORT_STATUS_METRIC, PORT_STATE_METRIC, PORT_STATE_NORMAL))
    code, text = validate(KIT)
    print(text)
    if code != 0:
        return 1
    if args.definitions_only:
        return 0
    output_dir = Path(args.output_dir)
    zip_path = pack(output_dir)
    code, text = validate(zip_path)
    print(text)
    if code != 0:
        return 1
    print("%s  %s  (%d bytes)" % (sha256_of(zip_path), zip_path, zip_path.stat().st_size))
    return 0


if __name__ == "__main__":
    sys.exit(main())
