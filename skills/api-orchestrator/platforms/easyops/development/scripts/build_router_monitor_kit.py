#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建「路由器监控」监控套件 1.4.6（定义 → 告警 → 模板 → 打包 → 校验）。

做什么（全部幂等，可重复执行）：
  1. 指标定义：已有 16 个指标原样保留（只补全与 tagDefine 一致的 labels，已验证套件的写法），
     追加 16 个对齐 Zabbix 的指标和 3 个文本指标（端口实际状态、端口接收光功率状态、端口发送光功率状态）到 origin_metric.json /
     alias_metric.json / metric_set.json；光功率状态的说明（档位与门限）取自共用的参考定义 scripts/optical_state.py；
  2. 告警规则（一条规则、两组条件策略，2026-12-16 用户要求），都在 alertRule/路由器监控.json：
     · 常规阈值（条件关系「或」）= 套件原有的 5 条（CPU、内存、温度、风扇、电源；原有的「端口运行状态变化」
       已移到下一组）+ 12 条对齐 Zabbix 的新增（只在本脚本定义一次）；
     · 端口状态（条件关系「且」）= 端口运行状态码（m_port_oper_status，数值）发生变化（突增突降）
       且 端口实际状态（m_port_oper_state，文本）不等于 up——只在端口变成非正常状态时报，一直 down 的端口不报，
       恢复 up 也不报。两个条件必须是两个指标：平台对同一指标只保留一个条件（构造逻辑在 scripts/alert_status_and.py）；
  3. 告警模板 xlsx（一个模板、一条规则、两行）：以 alertRule/路由器监控_告警规则模板.base.xlsx 为底，
     第 3 行是常规阈值策略（只改 X3、R3），第 4 行是端口状态策略（整行复制第 3 行后改条件策略组的列）；
  4. 打包：监控套件_路由器监控_1.4.6.zip（单根目录、目录先于文件、目录 0755/文件 0664、固定时间戳）、
     路由器监控_告警规则模板_1.4.6.xlsx 及各自 .sha256；
  5. 校验：对套件目录和 ZIP 各跑一次 validate_monitor_kit.py。

端口状态这组条件（关系为且）的实际触发与恢复行为、多行 xlsx 的导入行为都没法离线验证，
导入前先在目标环境用一个测试端口验证（见 scripts/alert_status_and.py 的模块说明）。

用法：
  python3 build_router_monitor_kit.py                      # 1~5 全做，产物输出到仓库 tmp/router-monitoring-build/
  python3 build_router_monitor_kit.py --output-dir <目录>   # 指定产物目录
  python3 build_router_monitor_kit.py --definitions-only    # 只做 1~3（刷新开发目录里的定义与模板，不打包）
  python3 build_router_monitor_kit.py --check               # 只做 5（不写任何文件）

退出码：0 成功；1 校验失败或文件缺失；2 参数错误。
不连接任何环境；只写开发目录和输出目录。
"""
import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

try:
    from openpyxl import load_workbook
except ImportError:  # pragma: no cover
    load_workbook = None

sys.path.insert(0, str(Path(__file__).resolve().parent))      # 让构建脚本能 import 同目录的 alert_status_and、optical_state
import alert_status_and
import optical_state

BASE_DIR = Path(__file__).resolve().parents[1]          # .../platforms/easyops/development
REPO_ROOT = BASE_DIR.parents[4]
KIT = BASE_DIR / "monitor-kits/router-monitoring"
VALIDATOR = BASE_DIR / "scripts/validate_monitor_kit.py"
KIT_NAME = "路由器监控"
VERSION = "1.4.6"
OBJECT_ID = "ROUTER@ONEMODEL"
ALERT_JSON = KIT / "alertRule" / (KIT_NAME + ".json")
XLSX_BASE = KIT / "alertRule" / (KIT_NAME + "_告警规则模板.base.xlsx")
XLSX_OUT = KIT / ("%s_告警规则模板_%s.xlsx" % (KIT_NAME, VERSION))
# 端口状态这组条件（关系为且）：并进常规阈值那条规则，是规则的第二组条件策略
PORT_STATUS_METRIC = "m_port_oper_status"                  # 状态码（数值）
PORT_STATE_METRIC = "m_port_oper_state"                   # 实际状态（文本）
PORT_STATE_NORMAL = "up"                                 # 实际状态的正常值
PORT_STATUS_LEVELS = ("warning", "critical")              # 沿用原「端口运行状态变化」条件的级别
PORT_STRATEGY_NAME = "路由器端口状态告警规则"
PORT_STRATEGY_NAME_FORMAT = "{objectName}端口状态告警策略"
PORT_STRATEGY_DESCRIPTION = (
    "路由器端口状态告警（条件关系：且）：端口运行状态码（m_port_oper_status）发生变化（突增突降），"
    "且 端口实际状态（m_port_oper_state）不等于 up 时告警。只在端口变成非正常状态时报；一直 down 的端口不报，"
    "端口恢复 up 也不报。连续 1 点命中 1 点触发；不自动恢复，须人工确认关闭。级别 warning、critical。"
)
DEFAULT_OUTPUT = REPO_ROOT / "tmp" / "router-monitoring-build"
# 进包文件（显式清单：开发目录里的 xlsx、缓存等不会被打进包）
PACKAGE_FILES = (
    "plugin.yaml", "package.conf.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json",
    "readme", "resource_discovery_define.json", "ROUTER@ONEMODEL.json",
    "alertRule/%s.json" % KIT_NAME, "dashboard/概览.json", "dashboard/端口状态.json",
    "src/%s.py" % KIT_NAME, "src/%s.orig" % KIT_NAME,
)
PACKAGE_DIRS = ("", "alertRule", "dashboard", "src")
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
# 新增告警条件（单一事实源）。阈值取 Zabbix 华为/Brocade 口径，级别只用 warning/critical。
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


NEW_ALERT_NAMES = [condition["metricName"] for condition, _source in new_conditions()]
RULE_DESCRIPTION = (
    "%s 模型全部实例；一条规则两组条件策略：常规阈值（或，17 条，不含端口运行状态）与端口状态"
    "（且：端口运行状态码发生变化 且 端口实际状态不等于 up）。" % OBJECT_ID
)
XLSX_DESCRIPTION = (
    "路由器监控常规阈值策略（条件关系：或，任一条件命中即报；不含端口运行状态）。"
    "前 5 条为套件原有条件（CPU 60/70/90、内存 70/80/90、温度 60/75、风扇/电源状态变化），"
    "后 12 条对齐 Zabbix 现网模板（华为/Brocade 口径）：Ping 连续 3 次不可达严重、丢包率>20%、平均往返时延>500ms；"
    "SNMP 连续 3 点不可达；运行时长<600 秒（重启）；端口入/出带宽利用率>90%、入/出错误率>2 个/秒；端口半双工；"
    "接收/发送光功率<-15dBm。阈值类均为连续 3 点触发、1 点恢复。"
    "端口运行状态的变化告警是本规则的另一组条件策略「路由器端口状态告警规则」（条件关系：且）。"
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


def sync_alert_json():
    """常规阈值这组条件（关系为或）：套件原有条件去掉端口运行状态，再追加对齐 Zabbix 的 12 条。

    只改规则里第一组（关系为或）条件策略；端口状态那组（关系为且）由 sync_status_strategies() 并入。
    """
    data = load_json(ALERT_JSON)
    strategy = [item for item in data["alertConditionStrategy"] if (item.get("conditionsOperator") or "or") == "or"][0]
    existing = [row for row in strategy["multiConditions"]
                if row.get("metricName") not in NEW_ALERT_NAMES and row.get("metricName") != PORT_STATUS_METRIC]
    conditions = existing + [condition for condition, _source in new_conditions()]
    strategy["multiConditions"] = conditions
    # 先把「且」策略摘出去，保证重复运行时 sync_status_strategies() 总是从「只有或策略」的状态开始
    data["alertConditionStrategy"] = [item for item in data["alertConditionStrategy"]
                                     if (item.get("conditionsOperator") or "or") == "or"]
    ALERT_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return len(existing), len(conditions)


def alias_row(name):
    row = [item for item in load_json(KIT / "alias_metric.json") if item["name"] == name]
    if not row:
        raise SystemExit("alias_metric.json 里找不到指标 %s" % name)
    return row[0]


def port_status_strategy():
    """端口状态这组条件（关系为且）：状态码发生变化 且 实际状态不等于 up。

    两个条件落在两个指标上（m_port_oper_status 数值、m_port_oper_state 文本）——平台对同一指标只保留一个条件。
    显示名、维度取自套件的别名指标定义；生效时间、告警间隔与常规阈值那组相同。
    """
    regular = [item for item in load_json(ALERT_JSON)["alertConditionStrategy"]
               if (item.get("conditionsOperator") or "or") == "or"][0]
    code, state = alias_row(PORT_STATUS_METRIC), alias_row(PORT_STATE_METRIC)
    return alert_status_and.status_and_strategy(
        PORT_STATUS_METRIC, code["displayName"], code["dims"], PORT_STATE_METRIC, state["displayName"], state["dims"],
        PORT_STATE_NORMAL, PORT_STATUS_LEVELS, OBJECT_ID, PORT_STRATEGY_NAME,
        effective_time=regular["effectiveTime"], alert_interval=regular["alertInterval"])


def sync_status_strategies():
    """把端口状态这组条件（关系为且）并进规则：规则里已有的「且」策略被替换，「或」策略保留。须在 sync_alert_json() 之后调用。"""
    rule = alert_status_and.merge_into_rule(load_json(ALERT_JSON), [port_status_strategy()])
    ALERT_JSON.write_text(json.dumps(rule, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return rule


def build_xlsx(conditions, strategy):
    """告警模板：一个模板、一条规则、两行。第 3 行常规阈值（改 M3 条件策略描述、X3 规则描述、R3 条件，其它保持底版原值），
    第 4 行端口状态。"""
    if load_workbook is None:
        raise SystemExit("缺少 openpyxl：pip install -i https://pypi.tuna.tsinghua.edu.cn/simple openpyxl")
    return alert_status_and.write_rule_xlsx(
        XLSX_BASE, XLSX_OUT,
        {"M": XLSX_DESCRIPTION, "X": RULE_DESCRIPTION, "R": json.dumps(conditions, ensure_ascii=False, separators=(",", ":"))},
        [(strategy, PORT_STRATEGY_NAME_FORMAT, PORT_STRATEGY_DESCRIPTION)])


def pack(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_path = output_dir / ("监控套件_%s_%s.zip" % (KIT_NAME, VERSION))
    xlsx_path = output_dir / ("%s_告警规则模板_%s.xlsx" % (KIT_NAME, VERSION))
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
    shutil.copyfile(str(XLSX_OUT), str(xlsx_path))
    for path in (zip_path, xlsx_path):
        (output_dir / (path.name + ".sha256")).write_text("%s  %s\n" % (sha256_of(path), path.name), encoding="utf-8")
    return zip_path, xlsx_path


def validate(target):
    result = subprocess.run([sys.executable, str(VALIDATOR), str(target)], capture_output=True, text=True)
    return result.returncode, (result.stdout + result.stderr).strip()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="构建「路由器监控」监控套件：指标定义、告警规则、告警模板 xlsx、ZIP 打包与校验",
        epilog=(
            "示例:\n"
            "  python3 build_router_monitor_kit.py                                   # 全流程，产物在 tmp/router-monitoring-build/\n"
            "  python3 build_router_monitor_kit.py --output-dir /path/to/out         # 指定产物目录\n"
            "  python3 build_router_monitor_kit.py --definitions-only                # 只刷新开发目录里的定义、告警 JSON 与 xlsx\n"
            "  python3 build_router_monitor_kit.py --check                           # 只校验开发目录\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT), help="ZIP / xlsx / sha256 的输出目录（默认：仓库 tmp/router-monitoring-build）")
    parser.add_argument("--definitions-only", action="store_true", help="只生成指标定义、告警 JSON 与 xlsx，不打包")
    parser.add_argument("--check", action="store_true", help="只校验开发目录，不写任何文件")
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    args = parser.parse_args(argv)
    if args.check:
        code, text = validate(KIT)
        print(text)
        return 0 if code == 0 else 1
    if load_workbook is None:
        print("缺少 openpyxl：pip install -i https://pypi.tuna.tsinghua.edu.cn/simple openpyxl", file=sys.stderr)
        return 1
    if not XLSX_BASE.exists():
        print("缺少告警模板底版: %s" % XLSX_BASE, file=sys.stderr)
        return 1
    origin_count, alias_count, set_count = sync_metrics()
    existing, total = sync_alert_json()
    rule = sync_status_strategies()
    strategies = rule["alertConditionStrategy"]
    conditions = [item for item in strategies if item["conditionsOperator"] == "or"][0]["multiConditions"]
    xlsx = build_xlsx(conditions, [item for item in strategies if item["conditionsOperator"] == "and"][0])
    print("指标: origin=%d alias=%d metricSets=%d（新增 %d）" % (origin_count, alias_count, set_count, len(METRICS)))
    print("告警: 一条规则 %d 组条件策略 → %s" % (len(strategies), ALERT_JSON))
    print("告警:   常规阈值 %d 条（套件原有 %d 条 + 对齐 Zabbix 新增 %d 条，条件关系「或」）" % (total, existing, total - existing))
    print("告警:   端口状态 1 组（%s 突增突降 且 %s 不等于 %s，条件关系「且」）"
          % (PORT_STATUS_METRIC, PORT_STATE_METRIC, PORT_STATE_NORMAL))
    print("模板: %s（第 3 行常规阈值，第 4 行端口状态）" % xlsx)
    code, text = validate(KIT)
    print(text)
    if code != 0:
        return 1
    if args.definitions_only:
        return 0
    output_dir = Path(args.output_dir)
    zip_path, xlsx_path = pack(output_dir)
    code, text = validate(zip_path)
    print(text)
    if code != 0:
        return 1
    for path in (zip_path, xlsx_path):
        print("%s  %s  (%d bytes)" % (sha256_of(path), path, path.stat().st_size))
    return 0


if __name__ == "__main__":
    sys.exit(main())
