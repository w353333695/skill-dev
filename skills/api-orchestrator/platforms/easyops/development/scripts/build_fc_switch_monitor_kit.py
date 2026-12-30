#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""生成「光纤交换机监控」套件 1.0.24 的指标定义（SFP 光功率状态）、告警条件积木与成品 ZIP。

告警内容是三段告警条件积木（hub/alert-policy/conditions/告警条件_光纤交换机监控.txt；2026-12-16 用户要求：常规阈值一个「或」条件，
端口状态、接口状态各一个「且」条件），条件只在本脚本里定义一次（单一事实源），构建时经 development/scripts/alert_pieces.py
写出积木文件，内容相同不写盘：
  1. 光纤交换机监控-常规阈值：条件关系「或」，任一条件命中即报；不含端口运行状态与接口运行状态。
  2. 光纤交换机监控-FC端口状态：条件关系「且」——端口运行状态码（m_port_oper_status，数值）发生变化（突增突降），
     且 端口实际状态（m_port_oper_state，文本）不等于 online。
  3. 光纤交换机监控-接口状态：条件关系「且」——接口运行状态码（m_if_oper_status）发生变化，
     且 接口实际状态（m_if_oper_state，文本）不等于 up。
每组「且」条件落在两个指标上：平台对同一指标只保留一个条件（2026-12-16 用户在平台上实证）。
两个状态各一组：不同指标不能用「且」连在一起，否则要求它们同时变化。
「且」条件的构造在 scripts/alert_status_and.py；它的实际触发与恢复行为没法离线验证，导入前先在目标环境用一个测试端口验证。

常规阈值的条件来源分三类：
  - 已有条件：EXISTING_CONDITIONS 常量（CPU、内存、设备运行状态、SFP 温度、SFP 接收光功率 5 条），逐字段照抄自套件原有的
    包内规则（1.0.17 底版），顺序不变；
  - 替换（放在原位置，按用户确认）：「m_sensor_status unequal 2」换成 Zabbix 口径两条（状态=2 严重、≠4 提示）；
  - 新增：对齐 Zabbix「TEMP_PBC_FC_Brocade FC SNMP」模板的条件，追加在最后。
端口运行状态、接口运行状态的原条件（1.0.19 起为「值变化即报」）从常规条件里移除。
重复运行是幂等的：积木文件每次由本脚本重新生成。

1.0.24 的两个文本指标 m_sfp_rxpower_state（接收光功率状态）、m_sfp_txpower_state（发射光功率状态）的定义
也由本脚本写进 origin_metric.json / alias_metric.json（紧跟在 m_sfp_rx_power 之后，见 SFP_STATE_METRICS）；
说明里的档位、门限取自共用的参考定义 scripts/optical_state.py（FC_THRESHOLDS，偏低 -10、过低 -15 dBm，
与「SFP 接收光功率」告警条件对齐）。脚本里其余指标的定义是套件目录里的现成文件，本脚本不改。
文本指标不进告警条件：光功率告警继续用 m_sfp_rx_power 的数值条件。

成品 ZIP 的结构规则（见 development/docs/common/套件开发_导入权限与打包规范.md）：
  - 只有一个顶层目录，且与 plugin.yaml 的 name 完全一致；
  - 条目顺序：根目录 → 子目录 → 文件（Go 解压器不会自动创建父目录）；
  - 目录 0755、文件 0664，时间戳固定为 1980-01-01；
  - 不含 __pycache__、.pyc、测试、build-support 等开发态文件，也不含 alertRule（新流程的套件包不再随包带告警规则）。
打包后自动调用 validate_monitor_kit.py 校验套件目录和 ZIP。

用法:
  python3 build_fc_switch_monitor_kit.py                # 生成指标定义、积木、ZIP、sha256 并校验
  python3 build_fc_switch_monitor_kit.py --skip-zip     # 只生成指标定义与告警条件积木，不打包 ZIP
  python3 build_fc_switch_monitor_kit.py --out <目录>    # 指定产物目录（必须在本仓库工作树内）
  python3 build_fc_switch_monitor_kit.py --skip-validate # 跳过打包后的校验（仅调试用）
  python3 build_fc_switch_monitor_kit.py --dry-run      # 只打印将生成的告警条件，不写任何文件

示例:
  # 日常发版：在 development 目录下执行，产物落在 <仓库根>/tmp/fc-switch-monitoring-build/
  python3 scripts/build_fc_switch_monitor_kit.py
  # 只刷新指标定义与积木，改完条件后再打包
  python3 scripts/build_fc_switch_monitor_kit.py --skip-zip
  # 查看本次会生成哪些告警条件而不落盘
  python3 scripts/build_fc_switch_monitor_kit.py --dry-run

退出码: 0=成功；1=打包后校验失败（禁止交付）；2=参数或路径错误。
积木写到 platforms/easyops/hub/alert-policy/conditions/；ZIP 只写到 --out 指定的目录（默认仓库根的 tmp/），不会写 hub/monitor-kits/。
"""
import argparse
import copy
import hashlib
import json
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))            # 让构建脚本能 import 同目录的 alert_pieces、alert_status_and
import alert_pieces
import alert_status_and
import optical_state
DEVELOPMENT = SCRIPT.parents[1]
REPO = SCRIPT.parents[6]
KIT = DEVELOPMENT / "monitor-kits/fc-switch-monitoring"
VALIDATOR = SCRIPT.parent / "validate_monitor_kit.py"
OBJECT_ID = "FIBERCHANNEL_SWITCH@ONEMODEL"
SOURCE = "build_fc_switch_monitor_kit.py"


def read_meta():
    """套件名与版本以 plugin.yaml 为准（唯一事实源）。"""
    text = (KIT / "plugin.yaml").read_text(encoding="utf-8")
    name = re.search(r"(?m)^name:\s*(.+?)\s*$", text).group(1).strip()
    version = re.search(r"(?m)^version:\s*[\"']?([^\"'\s]+)", text).group(1).strip()
    return name, version


KIT_NAME, KIT_VERSION = read_meta()

# 状态类条件（关系为且）：状态码发生变化 且 实际状态不等于正常值。2026-12-16 用户要求——原「值变化即报」
# 在端口恢复时也会报，改成「变成非正常值才报」；两个条件落在两个指标上（状态码 + 实际状态文本），
# FC 端口与 IF-MIB 接口各一组（不同指标不能用「且」连在一起，否则要求它们同时变化）。
# 每项：(状态码指标, 实际状态指标, 实际状态的正常值, 级别, 积木名称, 说明里用的名称)
# FC 端口实际状态的正常值按 Brocade 取 online；Cisco MDS 分支的正常值是 up、华为与 FCMGMT 分支是 ready，
# 这几个分支上「不等于 online」恒成立，端口状态这组条件退化为「变化即报」（恢复时也会报）。
STATUS_RULES = (
    ("m_port_oper_status", "m_port_oper_state", "online", ("critical",),
     "光纤交换机监控-FC端口状态", u"FC 端口"),
    ("m_if_oper_status", "m_if_oper_state", "up", ("warning",),
     "光纤交换机监控-接口状态", u"IF-MIB 光纤通道接口"),
)
STATUS_METRICS = frozenset(item[0] for item in STATUS_RULES)
REGULAR_PIECE_NAME = "光纤交换机监控-常规阈值"
PIECE_NOTES = [
    u"告警策略积木：%s（%s）" % (KIT_NAME, OBJECT_ID),
    u"来源：套件「%s」%s；由 development/scripts/%s 生成，不要手改——改条件请改构建脚本后重新构建。" % (KIT_NAME, KIT_VERSION, SOURCE),
    u"导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。",
    u"组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。",
    u"字段与写法：formats/alert-kit/alert-policy-pieces.yaml",
]

# ZIP 内只放套件运行必需文件；build-support 等开发态文件不进包，新流程也不再放 alertRule
ZIP_FILES = (
    "FIBERCHANNEL_SWITCH@ONEMODEL.json",
    "alias_metric.json",
    "metric_set.json",
    "origin_metric.json",
    "package.conf.yaml",
    "plugin.yaml",
    "readme",
    "src/光纤交换机监控.orig",
    "src/光纤交换机监控.py",
)
ZIP_DIRECTORIES = (KIT_NAME + "/", KIT_NAME + "/src/")

# ---------------------------------------------------------------------------
# 告警条件（阈值口径：Zabbix 华为/Brocade 模板；级别只用平台已验证的 warning/critical）
# ---------------------------------------------------------------------------
PING_RTT_WARN_MS = 800          # Zabbix: {$ICMP_RESPONSE_TIME_WARN}=0.8（秒）
PING_LOSS_WARN_PCT = 20         # Zabbix: {$ICMP_LOSS_WARN}=20
RESTART_UPTIME_SECONDS = 600    # Zabbix: 运行时间 < 10m
SENSOR_TEMP_WARN = 65           # Zabbix: {$TEMP_WARN}=65
SENSOR_TEMP_CRIT = 75           # Zabbix: {$TEMP_CRIT}=75
SENSOR_TEMP_LOW = 5             # Zabbix: {$TEMP_CRIT_LOW}=5
SENSOR_STATUS_CRIT = 2          # Zabbix: {$FAN_CRIT_STATUS}/{$PSU_CRIT_STATUS}=2
SENSOR_STATUS_OK = 4            # Zabbix: {$FAN_OK_STATUS}/{$PSU_OK_STATUS}=4
IF_UTIL_WARN_PCT = 90           # Zabbix: {$IF.UTIL.MAX}=90
IF_ERRORS_WARN_PER_SEC = 2      # Zabbix: {$IF.ERRORS.WARN}=2

# 被本脚本接管的指标：这些指标的条件每次都重新生成
MANAGED_METRICS = frozenset((
    "m_sensor_status", "ping_available", "ping_packet_loss_pct", "ping_rtt_avg_ms", "m_snmp_available",
    "m_sys_uptime", "m_sensor_temperature", "m_port_oper_status", "m_if_oper_status", "m_if_in_utilization",
    "m_if_out_utilization", "m_if_in_errors_rate", "m_if_out_errors_rate", "m_if_speed",
))

# 1.0.24：SFP 光功率状态（文本，接收、发射各一个）。这两项的指标定义由本脚本写进 origin_metric.json /
# alias_metric.json，放在 m_sfp_rx_power（接收光功率）之后；维度、指标集与接收光功率相同。
# 项：(指标键, 显示名, 方向, 说明里对光功率的叫法, 这个方向容易被误判的提示)
SFP_STATE_METRICS = (
    ("m_sfp_rxpower_state", "接收光功率状态", "rx", u"接收光功率",
     u"长距模块（LWL、ELWL）的接收灵敏度可能低于 -15 dBm，正常的接收读数也会被判成过低"),
    ("m_sfp_txpower_state", "发射光功率状态", "tx", u"发射光功率",
     u"偏高、过高的门限没有实测依据，被判成偏高、过高时按光模块规格书核对"),
)
SFP_STATE_SCOPE = u"在线端口"           # 说明里的输出范围：Brocade 分支的光功率只对在线端口输出
SFP_STATE_ANCHOR = "m_sfp_rx_power"      # 新指标插在它的后面
METRIC_FILES = ("origin_metric.json", "alias_metric.json")


def threshold(metric, condition_type, threshold_value, levels, alert_count=3, recover_count=1, window=3):
    """阈值/状态类条件。levels 为 ((级别, 阈值), …)，每个级别一条 comparator。"""
    return {
        "alertCount": alert_count,
        "alertDims": None,
        "comparators": [{
            "level": level, "threshold": value, "displayThreshold": value, "tolerance": 0, "type": condition_type,
        } for level, value in levels],
        "detectWindow": window,
        "metricName": metric,
        "mode": "static",
        "recoverCount": recover_count,
        "type": condition_type,
    }


def diff(metric, levels=("warning",)):
    """值变化类条件：写法照路由器监控套件（按用户真机样例校准的 diff 形态）。"""
    params = [{"key": "offset", "value": 0}, {"key": "window", "value": 8}]
    return {
        "alertCount": 1,
        "alertDims": [],
        "comparators": [{
            "displayThreshold": [None, None], "displayUnit": "", "level": level, "params": params,
            "threshold": [None, None], "tolerance": 0,
        } for level in levels],
        "detectWindow": 1,
        "metricName": metric,
        "mode": "static",
        "recoverCount": 0,
        "type": "diff",
    }


def replacement_conditions():
    """替换原「m_sensor_status unequal 2」的两条（用户确认改成 Zabbix 口径）。"""
    return [
        threshold("m_sensor_status", "equal", SENSOR_STATUS_CRIT, (("critical", SENSOR_STATUS_CRIT),),
                  alert_count=1, recover_count=1, window=1),
        threshold("m_sensor_status", "unequal", SENSOR_STATUS_OK, (("warning", SENSOR_STATUS_OK),),
                  alert_count=1, recover_count=1, window=1),
    ]


def new_conditions():
    """对齐 Zabbix 新增的条件，顺序即写入顺序。"""
    return [
        # Ping：与 Hub「主机Ping监控」已验证契约同构（可达性 equal 0，3 点，recover 0）
        threshold("ping_available", "equal", 0, (("critical", 0),), alert_count=3, recover_count=0, window=3),
        threshold("ping_packet_loss_pct", "bigger_than", PING_LOSS_WARN_PCT, (("warning", PING_LOSS_WARN_PCT),)),
        threshold("ping_rtt_avg_ms", "bigger_than", PING_RTT_WARN_MS, (("warning", PING_RTT_WARN_MS),)),
        # 采集链路与设备
        threshold("m_snmp_available", "equal", 0, (("warning", 0),)),
        threshold("m_sys_uptime", "smaller_than", RESTART_UPTIME_SECONDS, (("warning", RESTART_UPTIME_SECONDS),)),
        # 传感器温度：过高两档 + 过低
        threshold("m_sensor_temperature", "bigger_than", SENSOR_TEMP_WARN,
                  (("warning", SENSOR_TEMP_WARN), ("critical", SENSOR_TEMP_CRIT))),
        threshold("m_sensor_temperature", "smaller_than", SENSOR_TEMP_LOW, (("warning", SENSOR_TEMP_LOW),)),
        # IF-MIB 光纤通道接口
        # 接口运行状态不在这里：它是状态类指标，走「且」条件组（见 STATUS_RULES）。
        threshold("m_if_in_utilization", "bigger_than", IF_UTIL_WARN_PCT, (("warning", IF_UTIL_WARN_PCT),)),
        threshold("m_if_out_utilization", "bigger_than", IF_UTIL_WARN_PCT, (("warning", IF_UTIL_WARN_PCT),)),
        threshold("m_if_in_errors_rate", "bigger_than", IF_ERRORS_WARN_PER_SEC, (("warning", IF_ERRORS_WARN_PER_SEC),)),
        threshold("m_if_out_errors_rate", "bigger_than", IF_ERRORS_WARN_PER_SEC, (("warning", IF_ERRORS_WARN_PER_SEC),)),
        # 速率为「值变化即报」（Zabbix：ifHighSpeed 下降）；位置与 1.0.18 以来一致，排在最后
        diff("m_if_speed"),
    ]


# ---------------------------------------------------------------------------
# 套件原有的 5 条常规条件，逐字段照抄自套件原有的包内规则（1.0.17 底版里保留的 CPU、内存、设备运行状态、
# SFP 温度、SFP 接收光功率；传感器状态那一条被 replacement_conditions() 替换，端口运行状态那一条移到了「且」条件组）。
# 以前构建时从 alertRule/光纤交换机监控.json 里读出来再替换、追加，规则 JSON 随包内 alertRule 一起去掉后，
# 这 5 条搬成常量。注意 m_sfp_rx_power 的 threshold 是 -100 / -150、displayThreshold 是 -10 / -15，原样保留。
# ---------------------------------------------------------------------------
EXISTING_CONDITIONS = (
    {"alertCount": 3, "alertDims": None, "comparators": [
        {"level": "info", "threshold": 60, "displayThreshold": 60, "tolerance": 0, "type": "bigger_than"},
        {"level": "warning", "threshold": 70, "displayThreshold": 70, "tolerance": 0, "type": "bigger_than"},
        {"level": "critical", "threshold": 90, "displayThreshold": 90, "tolerance": 0, "type": "bigger_than"}],
     "detectWindow": 3, "metricName": "m_cpu_usage", "mode": "static", "recoverCount": 0, "type": "bigger_than"},
    {"alertCount": 3, "alertDims": None, "comparators": [
        {"level": "info", "threshold": 70, "displayThreshold": 70, "tolerance": 0, "type": "bigger_than"},
        {"level": "warning", "threshold": 80, "displayThreshold": 80, "tolerance": 0, "type": "bigger_than"},
        {"level": "critical", "threshold": 90, "displayThreshold": 90, "tolerance": 0, "type": "bigger_than"}],
     "detectWindow": 3, "metricName": "m_mem_usage", "mode": "static", "recoverCount": 0, "type": "bigger_than"},
    {"alertCount": 3, "alertDims": None, "comparators": [
        {"level": "critical", "threshold": 1, "displayThreshold": 1, "tolerance": 0, "type": "unequal"}],
     "detectWindow": 3, "metricName": "m_oper_status", "mode": "static", "recoverCount": 0, "type": "unequal"},
    {"alertCount": 3, "alertDims": None, "comparators": [
        {"level": "warning", "threshold": 70, "displayThreshold": 70, "tolerance": 0, "type": "bigger_than"},
        {"level": "critical", "threshold": 80, "displayThreshold": 80, "tolerance": 0, "type": "bigger_than"}],
     "detectWindow": 3, "metricName": "m_sfp_temperature", "mode": "static", "recoverCount": 0, "type": "bigger_than"},
    {"alertCount": 3, "alertDims": None, "comparators": [
        {"level": "warning", "threshold": -100, "displayThreshold": -10, "tolerance": 0, "type": "smaller_than"},
        {"level": "critical", "threshold": -150, "displayThreshold": -15, "tolerance": 0, "type": "smaller_than"}],
     "detectWindow": 3, "metricName": "m_sfp_rx_power", "mode": "static", "recoverCount": 0, "type": "smaller_than"},
)


def alert_conditions():
    """常规阈值这组条件（关系为或）的列表：原有的 5 条原样保留，传感器状态的替换放在原位置（第 4、5 条），新增的追加在最后。

    端口运行状态、接口运行状态两条不在这个列表里：从 1.0.23 起它们是另外两组「且」条件（见 STATUS_RULES）。
    每次都返回新对象，调用方改不到常量。
    """
    existing = json.loads(json.dumps(EXISTING_CONDITIONS))
    return existing[:3] + replacement_conditions() + existing[3:] + new_conditions()


def regular_strategy():
    """常规阈值那段积木对应的条件策略（关系为或）。"""
    return {
        "name": REGULAR_PIECE_NAME, "objectId": OBJECT_ID, "conditionType": "metricThreshold", "conditionsOperator": "or",
        "alertInterval": alert_status_and.ALERT_INTERVAL,
        "effectiveTime": json.loads(json.dumps(alert_status_and.EFFECTIVE_TIME)),
        "eventFilterQuery": json.loads(json.dumps(alert_status_and.EVENT_FILTER)),
        "upgradeCondition": {"enable": False},
        "description": STRATEGY_DESCRIPTION,
        "multiConditions": alert_conditions(),
    }


def status_strategies():
    """两组「且」条件策略：状态码发生变化（突增突降）且 实际状态（文本）不等于正常值。

    显示名、维度取自套件的别名指标定义；生效时间、告警间隔与常规阈值那段相同。返回 [(STATUS_RULES 的项, 策略)]。
    """
    alias = dict((row["name"], row) for row in json.loads((KIT / "alias_metric.json").read_text(encoding="utf-8")))
    return [(item, alert_status_and.status_and_strategy(
        item[0], alias[item[0]]["displayName"], alias[item[0]]["dims"],
        item[1], alias[item[1]]["displayName"], alias[item[1]]["dims"], item[2], item[3], OBJECT_ID, item[4],
        description=status_description(item))) for item in STATUS_RULES]


def status_description(item):
    return (u"光纤交换机%s状态告警（条件关系：且）：%s运行状态码（%s）发生变化（突增突降），"
            u"且 实际状态（%s，文本）不等于 %s 时告警。只在变成非正常状态时报；一直不正常的端口不报，恢复正常也不报。"
            u"连续 1 点命中 1 点触发；不自动恢复，须人工确认关闭。级别 %s。"
            % (item[5], item[5], item[0], item[1], item[2], u"、".join(item[3])))


def condition_pieces():
    """三段告警条件积木（规范积木）：常规阈值（或）在前，FC 端口状态、接口状态（且）在后。"""
    pieces = [alert_pieces.condition_piece(regular_strategy(), kit=KIT_NAME, kit_version=KIT_VERSION,
                                           name=REGULAR_PIECE_NAME, source=SOURCE)]
    pieces.extend(alert_pieces.condition_piece(strategy, kit=KIT_NAME, kit_version=KIT_VERSION, name=item[4], source=SOURCE)
                  for item, strategy in status_strategies())
    return pieces


def write_alert_pieces():
    """写出积木文件 hub/alert-policy/conditions/告警条件_光纤交换机监控.txt（整体重写，内容相同不写盘）。返回 (路径, 是否改动)。"""
    return alert_pieces.write_pieces("condition", KIT_NAME, condition_pieces(), PIECE_NOTES)


STRATEGY_DESCRIPTION = (
    "光纤交换机监控常规阈值策略（条件关系：或，任一条件命中即报；不含FC端口与IF-MIB接口的运行状态）。"
    "阈值对齐Zabbix现网：Ping连续3次不可达Critical、丢包率>20%、平均时延>800ms，"
    "SNMP不可达，设备重启（运行时长<600秒），传感器状态=2 Critical、≠4 Warning，传感器温度>65/75℃及<5℃，"
    "带宽利用率>90%、错误率>2个/秒、速率变化。"
    "FC端口运行状态与IF-MIB光纤通道接口运行状态是另外两段积木「" + STATUS_RULES[0][4] + "」「" + STATUS_RULES[1][4] + "」（条件关系：且）。"
    "传感器状态取Brocade swSensorStatus真实值（4=正常、2=故障），1.0.18起修正列号。"
)


def load_metric_file(name):
    return json.loads((KIT / name).read_text(encoding="utf-8"))


def dump_metric_file(rows):
    """origin_metric.json / alias_metric.json 的原样格式：顶层每条一项、缩进 4 格，条目内每个键一行（按字母序），值保持单行。
    按这个格式写回，追加指标时其它行的字节不变。"""
    return "[\n" + ",\n".join(_metric_entry(row) for row in rows) + "\n]\n" if rows else "[]\n"


def _metric_entry(row):
    lines = []
    for key in sorted(row):
        lines.append("        %s: %s" % (json.dumps(key, ensure_ascii=False), json.dumps(row[key], ensure_ascii=False, sort_keys=True)))
    return "    {\n" + ",\n".join(lines) + "\n    }"


def sync_sfp_state_metrics():
    """把 SFP 光功率状态两个指标写进 origin_metric.json / alias_metric.json，紧跟在 m_sfp_rx_power 之后。
    先摘掉这两个指标现有的条目再按 SFP_STATE_METRICS 写回，重复运行不会重复追加。返回 (origin 条数, alias 条数)。"""
    keys = [item[0] for item in SFP_STATE_METRICS]
    files = dict((name, [row for row in load_metric_file(name) if row.get("key", row.get("name")) not in keys])
                 for name in METRIC_FILES)
    origin, alias = files["origin_metric.json"], files["alias_metric.json"]
    origin_rows, alias_rows = [], []
    for key, display, direction, label, caveat in SFP_STATE_METRICS:
        # 原始指标：与接收光功率同一张表、同样的维度（设备IP + 端口名称），只是数据类型是字符串
        row = copy.deepcopy([item for item in origin if item["key"] == SFP_STATE_ANCHOR][0])
        row["key"] = key
        row["dataType"] = "string"
        origin_rows.append(row)
        # 别名指标：维度、指标集（SFP光模块）、对象与接收光功率相同；说明里的档位、门限取自共用的参考定义
        row = copy.deepcopy([item for item in alias if item["name"] == SFP_STATE_ANCHOR][0])
        row.update({"name": key, "originalMetrics": [key], "displayName": display, "dataType": "string", "unit": "",
                    "description": optical_state.description(direction, label, optical_state.FC_THRESHOLDS,
                                                             scope=SFP_STATE_SCOPE, caveat=caveat)})
        alias_rows.append(row)
    # 在接收光功率（锚点）之后插入；切片赋值 [n:n] 只插入、不改动前后的条目
    origin_at = [index for index, item in enumerate(origin) if item["key"] == SFP_STATE_ANCHOR][0] + 1
    alias_at = [index for index, item in enumerate(alias) if item["name"] == SFP_STATE_ANCHOR][0] + 1
    origin[origin_at:origin_at] = origin_rows
    alias[alias_at:alias_at] = alias_rows
    for name in METRIC_FILES:
        (KIT / name).write_text(dump_metric_file(files[name]), encoding="utf-8")
    return len(origin), len(alias)


def add_entry(archive, arcname, source=None):
    info = zipfile.ZipInfo(arcname, (1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.flag_bits |= 0x800  # UTF-8 文件名
    if arcname.endswith("/"):
        info.external_attr = (stat.S_IFDIR | 0o755) << 16
        archive.writestr(info, b"")
        return
    info.external_attr = (stat.S_IFREG | 0o664) << 16
    archive.writestr(info, source.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)


def build_zip(output_dir, name, version):
    target = output_dir / ("监控套件_%s_%s.zip" % (name, version))
    with zipfile.ZipFile(target, "w") as archive:
        for directory in ZIP_DIRECTORIES:
            add_entry(archive, directory)
        for relative in sorted(ZIP_FILES):
            add_entry(archive, "%s/%s" % (name, relative), KIT / relative)
    return target


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_sha256(package):
    """成品 ZIP 配一个同名 .sha256（内容：<sha256>  <文件名>），返回打印用的文本。"""
    line = "%s  %s\n" % (sha256_file(package), package.name)
    (package.parent / (package.name + ".sha256")).write_text(line, encoding="utf-8")
    return line


def validate(packages, output_dir):
    """对套件目录和成品 ZIP 各校验一次；校验器会在当前目录解压，所以 cwd 指到产物目录。"""
    failed = False
    for package in packages:
        result = subprocess.run([sys.executable, str(VALIDATOR), str(package)],
                                capture_output=True, text=True, cwd=str(output_dir))
        sys.stdout.write(result.stdout)
        sys.stdout.write(result.stderr)
        failed = failed or result.returncode != 0
    return failed


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=u"生成光纤交换机监控套件的指标定义（SFP 光功率状态）、告警条件积木（hub/alert-policy/conditions/，三段）与成品 ZIP",
        epilog=(
            u"示例:\n"
            u"  python3 scripts/build_fc_switch_monitor_kit.py                 # 日常发版：指标定义、积木、ZIP、sha256 并校验，产物在 <仓库根>/tmp/fc-switch-monitoring-build/\n"
            u"  python3 scripts/build_fc_switch_monitor_kit.py --skip-zip     # 只刷新指标定义与积木，不打包\n"
            u"  python3 scripts/build_fc_switch_monitor_kit.py --dry-run      # 只打印将生成的告警条件，不写任何文件\n"
            u"\n"
            u"产物: 监控套件_<套件名>_<版本>.zip 与 .sha256；积木 hub/alert-policy/conditions/告警条件_光纤交换机监控.txt\n"
            u"      （三段：%s「或」19 条、%s「且」、%s「且」）；套件包里不带 alertRule\n"
            u"退出码: 0 成功; 1 打包后校验失败（禁止交付）; 2 参数或路径错误\n"
            u"安全: 不连接任何环境；ZIP 只写 --out 目录（不写 hub/monitor-kits/），积木写 hub/alert-policy/conditions/"
            % (REGULAR_PIECE_NAME, STATUS_RULES[0][4], STATUS_RULES[1][4])
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-o", "--out", default=None,
                        help=u"产物目录（默认 <仓库根>/tmp/fc-switch-monitoring-build；必须在本仓库工作树内，不写 hub/monitor-kits/）")
    parser.add_argument("--skip-zip", action="store_true",
                        help=u"只生成指标定义与告警条件积木，不打包 ZIP")
    parser.add_argument("--skip-validate", action="store_true", help=u"跳过打包后的 validate_monitor_kit 校验（仅调试用）")
    parser.add_argument("-n", "--dry-run", action="store_true", help=u"只打印将生成的告警条件，不写任何文件")
    parser.add_argument("--version", action="version", version=u"%(prog)s 套件 " + KIT_VERSION)
    args = parser.parse_args(argv)

    conditions = alert_conditions()
    if args.dry_run:
        for index, condition in enumerate(conditions, 1):
            levels = ",".join("%s%s" % (item["level"], item.get("threshold")) for item in condition["comparators"])
            print("%2d. %-26s %-12s %-28s %s点/%s窗" % (index, condition["metricName"], condition["type"], levels,
                                                     condition["alertCount"], condition["detectWindow"]))
        for item in STATUS_RULES:
            print(u"且 %s：%s 突增突降 且 %s 不等于 %s（%s）" % (item[4], item[0], item[1], item[2], u"、".join(item[3])))
        return 0

    output_dir = Path(args.out).resolve() if args.out else REPO / "tmp/fc-switch-monitoring-build"
    if REPO not in output_dir.parents:
        parser.error(u"产物目录必须位于本仓库工作树内: %s" % output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    origin_count, alias_count = sync_sfp_state_metrics()
    print("metrics: origin=%d alias=%d（其中 SFP 光功率状态 %d 项：%s）"
          % (origin_count, alias_count, len(SFP_STATE_METRICS), "、".join(item[0] for item in SFP_STATE_METRICS)))
    pieces_path, changed = write_alert_pieces()
    print(u"pieces: %s（%s；三段：%s「或」%d 条、%s「且」、%s「且」）"
          % (pieces_path, u"已更新" if changed else u"内容未变", REGULAR_PIECE_NAME, len(conditions),
             STATUS_RULES[0][4], STATUS_RULES[1][4]))
    package = None
    if not args.skip_zip:
        package = build_zip(output_dir, KIT_NAME, KIT_VERSION)
        print("zip : %s" % package)
        print(write_sha256(package), end="")
    if not args.skip_validate:
        if validate((KIT,) if package is None else (KIT, package), output_dir):
            print("打包后校验失败，禁止交付")
            return 1
    print("完成: name=%s version=%s alert_conditions=%d status_strategies=%d out=%s"
          % (KIT_NAME, KIT_VERSION, len(conditions), len(STATUS_RULES), output_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
