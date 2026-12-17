#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建「交换机监控」（Python 实现）套件 0.1.4（指标定义 → 告警规则 → 打包 → 校验）。

做什么（全部幂等，可重复执行）：
  1. 指标定义：从 metricbeat 型「通用交换机监控」的开发目录读取 34 个别名指标，原样复用
     （名称、显示名、维度、单位、指标集都不改），再追加本套件独有的 3 个指标：
       snmp.netware.device_ifoperstate「端口link实际状态」（文本）、snmp.netware.device_ifpower_state「端口光功率状态」（文本）、
       snmp_available「SNMP可达」；
     原始指标由别名定义推出：键不变，agentType 改为 easyops，labels 取别名维度的 originDimName；
  2. 告警规则（SWITCH@ONEMODEL 模型级：一条规则、两组条件策略，2026-12-16 用户要求）：
       · alertRule/交换机监控.json：第 1 组常规阈值（条件关系「或」，17 条：SNMP 不可达 1 条 + 阈值 16 条，
         不含端口 link 状态）；
         第 2 组端口状态（条件关系「且」）——端口 link 状态码（snmp_netware_device_ifoperstatus）
         发生变化（突增突降），且 端口 link 实际状态（snmp_netware_device_ifoperstate）不等于 up；
       · 交换机监控_告警规则模板_<版本>.xlsx：一个模板、一条规则、两行——第 3 行常规阈值，第 4 行端口状态；
  3. 源码同步：src/交换机监控.orig → src/交换机监控.py（两者必须逐字节一致）；
  4. 打包：监控套件_交换机监控_<版本>.zip、交换机监控_告警规则模板_<版本>.xlsx 及各自 .sha256
     （ZIP 单根目录、目录先于文件、目录 0755/文件 0664、固定时间戳）；
  5. 校验：对套件目录和 ZIP 各跑一次 validate_monitor_kit.py。

为什么复用同名别名：别名指标在平台上按「名称 + 模型」全局存储，导入是覆盖式的。同一个模型上再定义一套
同义指标，两个套件激活时会互相覆盖对方的别名，已有的告警规则、仪表盘也对不上新指标。路由器套件复用品牌
路由器套件的 snmp.netware.* 别名是同一个做法。

为什么告警规则挂在本套件（而不是 metricbeat 型「通用交换机监控」）：告警规则是模型级的，同一个模型只能留
一份模板，否则一台设备会被两条规则各报一次。端口状态那组「且」条件用到本套件输出的「端口link实际状态」
指标，metricbeat 型套件做不了这个指标；2026-12-16 用户决定交换机改用本套件采集。告警条件的定义也随模板
一起搬到这里（原先在 build_generic_switch_monitor_kit.py），只在本脚本定义一次。
用 metricbeat 型套件采集的交换机：常规阈值那组条件照常生效，端口状态那组不会触发（没有实际状态指标）。

「且」条件的两个条件必须落在两个指标上：平台的「且」条件组对同一个指标只保留一个条件（2026-12-16 用户在
平台上实证）。

脚本输出的错误正文（COLLECT_ERROR、DEBUG 诊断）只有在采集任务开启了「上报采集状态」（状态指标 metric_status）
时平台才显示；没开启的任务采集成功/失败/无数据全是 0，也不显示任何错误，与 logLevel 无关。所以 SNMP 不可达
除了落 snmp_available=0 的数据点，还要有告警条件（2026-12-17 用户要求「有问题要主动暴露问题」）。

为什么包里不带 SWITCH@ONEMODEL.json：套件包里带模型文件时，导入会按它更新目标环境的 CMDB 模型
（collector_plugin_service 的 importRelateObject → object.ImportV3）。交换机模型在各环境都已存在且有
自定义属性，不能被包里的导出覆盖。

没法离线验证的：「且」条件的实际触发与恢复行为、两行 xlsx 的导入结果（引擎与导入器源码都不在本地）。
导入前先在目标环境核对规则里的策略组数，再用一个测试端口做一次 down / up。

用法：
  python3 build_switch_monitor_kit.py                       # 1~5 全做，产物输出到仓库 tmp/switch-monitoring-build/
  python3 build_switch_monitor_kit.py --output-dir <目录>   # 指定产物目录
  python3 build_switch_monitor_kit.py --definitions-only    # 只做 1~3（刷新开发目录里的定义、告警 JSON，不打包）
  python3 build_switch_monitor_kit.py --check               # 只做 5（不写任何文件）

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

sys.path.insert(0, str(Path(__file__).resolve().parent))      # 让构建脚本能 import 同目录的 alert_status_and
import alert_status_and

BASE_DIR = Path(__file__).resolve().parents[1]          # .../platforms/easyops/development
REPO_ROOT = BASE_DIR.parents[4]
KIT = BASE_DIR / "monitor-kits/switch-monitoring"
SOURCE_KIT = BASE_DIR / "monitor-kits/generic-switch-monitoring"      # 指标定义的来源（metricbeat 型）
VALIDATOR = BASE_DIR / "scripts/validate_monitor_kit.py"
# 已验证可导入的告警模板底版（主机部署实例监控 0.1.23，hub 同一文件）
BASE_XLSX = BASE_DIR / "monitor-kits/host-deploy-instance-monitoring/主机部署实例监控_告警规则模板.xlsx"
KIT_NAME = "交换机监控"
VERSION = "0.1.4"
OBJECT_ID = "SWITCH@ONEMODEL"
DEFAULT_OUTPUT = REPO_ROOT / "tmp" / "switch-monitoring-build"
XLSX_NAME = "%s_告警规则模板_%s.xlsx" % (KIT_NAME, VERSION)
# 进包文件（显式清单：开发目录里的 xlsx、缓存、临时文件不会被打进包）
PACKAGE_FILES = (
    "plugin.yaml", "package.conf.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json",
    "readme", "dashboard/概览.json", "dashboard/端口状态.json", "alertRule/%s.json" % KIT_NAME,
    "src/%s.py" % KIT_NAME, "src/%s.orig" % KIT_NAME,
)
PACKAGE_DIRS = ("", "alertRule", "dashboard", "src")
# 由构建生成、不要求事先存在的文件
GENERATED_FILES = ("origin_metric.json", "alias_metric.json", "metric_set.json", "alertRule/%s.json" % KIT_NAME,
                  "src/%s.py" % KIT_NAME)
SCRIPT_ORIG = KIT / "src" / (KIT_NAME + ".orig")
SCRIPT_PY = KIT / "src" / (KIT_NAME + ".py")

# 端口光功率状态的门限（dBm，对收、发两个方向相同）。-15 与现网 Zabbix 触发器「光口收发光功率异常(<-15dBm)」、
# 本套件原来的光功率告警条件同一口径；偏低档取距告警线 3 dB（光功率余量的经验值）。必须与采集脚本里的同名常量一致，测试会核对。
OPTICAL_THRESHOLDS = {"low_alarm": -15.0, "low_warning": -12.0, "high_warning": 3.0, "high_alarm": 5.0}


def optical_state_description():
    """「端口光功率状态」别名指标的说明，门限值从 OPTICAL_THRESHOLDS 生成（说明里不手写数字）。"""
    low_alarm, low_warning = OPTICAL_THRESHOLDS["low_alarm"], OPTICAL_THRESHOLDS["low_warning"]
    high_warning, high_alarm = OPTICAL_THRESHOLDS["high_warning"], OPTICAL_THRESHOLDS["high_alarm"]
    return (
        u"按端口收、发光功率计算，取两个方向里最差的一档：normal 正常；low_warning 偏低（预警，低于 %g dBm）；"
        u"low_alarm 过低（告警，低于 %g dBm）；high_warning 偏高（预警，高于 %+g dBm）；high_alarm 过高（告警，高于 %+g dBm）。"
        u"只对 link up 且有光功率读数的端口输出。门限对收、发两个方向相同，是通用值，不读取光模块自身的门限；"
        u"百兆光模块的发光功率本身就低（约 -19 到 -14 dBm），会被判成偏低或过低"
        % (low_warning, low_alarm, high_warning, high_alarm))


# 本套件独有的指标：(原始指标键=别名名, 显示名, 数据类型, 维度 originDimName, 指标集, 单位, 说明)
NEW_METRICS = (
    ("snmp.netware.device_ifoperstate", "端口link实际状态", "string", ("snmp.netware.device_ifname",), "netware", "",
     "端口运行状态码(ifOperStatus)对应的实际状态文本：up / down / testing / unknown / dormant / notPresent / "
     "lowerLayerDown，标准之外的取值记 other(<码>)；与端口link状态（状态码）按端口同行输出，用于在视图里直接看"
     "端口是 up 还是 down；阈值类告警条件配在状态码上，端口状态告警的「状态不等于 up」条件用本指标"),
    ("snmp.netware.device_ifpower_state", "端口光功率状态", "string", ("snmp.netware.device_ifname",), "netware", "",
     optical_state_description()),
    ("snmp_available", "SNMP可达", "double", ("ip",), "netware", "",
     "sysDescr 前置检查结果：1 可达，0 不可达（SNMP 不可达时本轮只输出这一项，其余指标为空）；等于 0 时触发「SNMP可达」告警"),
)
# 维度显示名：ip 用「设备IP」（与路由器套件、光纤交换机套件的 ip 维度一致），其余沿用 metricbeat 型套件的写法（留空）
DIM_DISPLAY = {"ip": "设备IP"}

# ---------------------------------------------------------------------------
# 告警规则（SWITCH@ONEMODEL）：一条规则、两组条件策略
# ---------------------------------------------------------------------------
TEMPLATE_NAME = "%s默认告警模板" % KIT_NAME
RULE_NAME_FORMAT = "{objectName}{appSystemName}{serviceSetName}交换机告警规则"
STRATEGY_NAME = "交换机通用告警规则"
TARGET_NAME_FORMAT = "{appSystemName}{serviceSetName}目标资源"
NOTIFY_NAME_FORMAT = "{objectName}交换机通知策略"
STRATEGY_DESCRIPTION = (
    "交换机常规阈值策略（条件关系：或，任一条件命中即报；不含端口 link 状态），共 17 条："
    "SNMP 不可达（SNMP可达 snmp_available = 0，连续 3 点命中、恢复 1 点自动解除）——IP/端口/团体名或认证参数不对、"
    "设备未放行执行节点、执行节点缺少 snmp 命令时都会报，此时该设备其余指标为空；"
    "阈值对齐现网 Zabbix（华为/Brocade 口径）：CPU/内存 90%、温度 65/75℃、运行时长<600 秒、端口带宽利用率 90%、"
    "端口错误率 2 个/秒、半双工、光功率<-15 dBm；风扇/电源状态、端口速率为 diff（任意变化即报，不自动恢复）。"
    "级别仅 warning/critical。端口 link 状态的变化告警是本规则的另一组条件策略「交换机端口状态告警策略」（条件关系：且）。"
)
RULE_DESCRIPTION = "交换机 SNMP 不可达，CPU、内存、温度、风扇、电源、运行时长、带宽利用率、错误率、双工和光功率默认告警，以及端口 link 状态变成非 up 时的告警。"
TARGET_DESCRIPTION = (
    "%s 模型全部实例；一条规则两组条件策略：常规阈值（或）与端口状态（且）。端口类告警作用于任务采集到的接口。" % OBJECT_ID
)
# 端口状态这组条件（关系为且）。两个条件落在两个指标上：状态码指标（数值）突增突降，
# 实际状态指标（文本，本套件输出）不等于 up。显示名、维度都取自套件的别名指标定义。
PORT_STATUS_METRIC = "snmp_netware_device_ifoperstatus"
PORT_STATE_METRIC = "snmp_netware_device_ifoperstate"
PORT_STATE_NORMAL = "up"
PORT_STATUS_LEVELS = ("warning",)                      # 沿用原「端口 link 状态」diff 条件的级别
PORT_STRATEGY_NAME = "交换机端口状态告警策略"
PORT_STRATEGY_NAME_FORMAT = "{objectName}端口状态告警策略"
PORT_STRATEGY_DESCRIPTION = (
    "交换机端口状态告警策略（条件关系：且）：端口 link 状态码（snmp_netware_device_ifoperstatus）发生变化"
    "（突增突降），且 端口 link 实际状态（snmp_netware_device_ifoperstate）不等于 up 时告警。"
    "只在端口变成非正常状态时报；一直 down 的端口不报，端口恢复 up 也不报。"
    "连续 1 点命中 1 点触发；不自动恢复，须人工确认关闭。级别 warning。"
)
# 规则级的列：第 4 行必须与第 3 行相同（同一条规则）
RULE_LEVEL_COLUMNS = ("A", "B", "C", "D", "V", "W", "X", "Y", "AX", "AY", "BA", "BB", "BC", "BD")


def alias_name(key):
    """原始指标键 → 别名指标名：点换成下划线（与 metricbeat 型套件的别名命名一致）。"""
    return key.replace(".", "_")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump_json(rows):
    return json.dumps(rows, ensure_ascii=False, indent=4) + "\n"


def sha256_of(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# 指标定义
# ---------------------------------------------------------------------------
def build_definitions():
    """返回 (原始指标列表, 别名指标列表, 指标集列表)。"""
    src_origin = load_json(SOURCE_KIT / "origin_metric.json")
    src_alias = load_json(SOURCE_KIT / "alias_metric.json")
    sets = load_json(SOURCE_KIT / "metric_set.json")
    units = dict((row["key"], row.get("unit") or "") for row in src_origin)
    metric_types = dict((row["key"], row.get("metricType") or "gauge") for row in src_origin)
    aliases, origins = [], []
    for row in src_alias:
        key = row["originalMetrics"][0]
        if len(row["originalMetrics"]) != 1 or key not in units:
            raise SystemExit("来源套件的别名指标 %s 不是「一个别名对应一个原始指标」，无法照搬: %s" % (row["name"], SOURCE_KIT))
        alias = json.loads(json.dumps(row, ensure_ascii=False))          # 深拷贝，原样复用
        if alias["objectId"] != OBJECT_ID:
            raise SystemExit("来源套件的别名指标 %s 不属于 %s" % (alias["name"], OBJECT_ID))
        labels = [dim["originDimName"] for dim in alias["dims"]]
        origins.append({"agentType": "easyops", "dataType": row["dataType"], "instanceId": "", "key": key,
                        "labels": labels, "metricType": metric_types[key],
                        "tagDefine": [{"name": name, "readOnly": False} for name in labels], "unit": units[key]})
        aliases.append(alias)
    for key, display, data_type, labels, metric_set, unit, description in NEW_METRICS:
        origins.append({"agentType": "easyops", "dataType": data_type, "instanceId": "", "key": key,
                        "labels": list(labels), "metricType": "gauge",
                        "tagDefine": [{"name": name, "readOnly": False} for name in labels], "unit": unit})
        aliases.append({"dataType": data_type, "description": description,
                        "dims": [{"dimDisplayName": DIM_DISPLAY.get(name, ""), "dimName": alias_name(name),
                                  "isArray": False, "originDimName": name} for name in labels],
                        "displayName": display, "expression": "", "metricSet": [metric_set],
                        "name": alias_name(key), "objectId": OBJECT_ID, "originalMetrics": [key],
                        "type": "normal", "unit": unit})
    return origins, aliases, sets


# ---------------------------------------------------------------------------
# 告警条件（单一事实源）。metricName 写下划线别名指标名（如 snmp_netware_cpu_utilization）：别名指标在平台上的名字就是它。
# ---------------------------------------------------------------------------
def threshold_rule(metric, condition_type, threshold, levels, alert_count=3, recover_count=1, window=3):
    """阈值类条件（bigger_than / smaller_than / equal）。

    threshold 取各级里最小的那个（与已验证模板一致）；levels 是 (级别, 阈值) 列表，
    级别只用 warning / critical（平台枚举）。阈值类默认连续 3 点命中、回落 1 点自动恢复。
    """
    comparators = [{
        "level": level, "threshold": value, "displayThreshold": value,
        "tolerance": 0, "type": condition_type,
    } for level, value in levels]
    return {
        "metricName": metric, "mode": "static", "type": condition_type,
        "threshold": threshold, "alertCount": alert_count,
        "recoverCount": recover_count, "detectWindow": window,
        "comparators": comparators,
    }


def diff_rule(metric, level="warning"):
    """值变化类条件（diff）：任意跃变即报，不自动恢复，须人工确认关闭。

    结构照 formats/alert-kit/alert-rule-template.yaml：threshold 用数组形（条件本身和每个
    comparator 里都是 [null, null]）、comparators 里没有 type 键、alertCount=1、recoverCount=0、detectWindow=1。
    """
    params = [{"key": "offset", "value": 0}, {"key": "window", "value": 8}]
    comparator = {
        "level": level, "threshold": [None, None], "displayThreshold": [None, None],
        "displayUnit": "", "params": [dict(item) for item in params], "tolerance": 0,
    }
    return {
        "alertDims": [], "alertCount": 1, "comparators": [comparator],
        "detectWindow": 1, "metricName": metric, "mode": "static",
        "recoverCount": 0, "threshold": [None, None], "type": "diff",
    }


def alert_conditions():
    """常规阈值这组条件的唯一定义。每条后面的注释是对应的 Zabbix 触发器及其现网宏值。"""
    return [
        # ---- 可达性 ----
        # SNMP 不可达：sysDescr 前置检查失败时脚本只落一个 snmp_available=0 的数据点、退出码是 0，任务本身不会显示失败。
        # 2026-12-17 用户要求「有问题要主动暴露问题」：与路由器、光纤交换机套件的规则一致，补上这条告警。
        threshold_rule("snmp_available", "equal", 0, (("warning", 0),)),
        # ---- 设备级 ----
        # Huawei: min(system.cpu.util,5m)>{$CPU.UTIL.CRIT}=90；Brocade 同为 90
        threshold_rule("snmp_netware_cpu_utilization", "bigger_than", 90, (("warning", 90),)),
        # Huawei: min(vm.memory.util,5m)>{$MEMORY.UTIL.MAX}=90；Brocade 同为 90
        threshold_rule("snmp_netware_memory_utilization", "bigger_than", 90, (("warning", 90),)),
        # Brocade: avg(temperature,5m)>{$TEMP_WARN}=65 警告 / >{$TEMP_CRIT}=75 严重。
        # 没用 Huawei 模板的 50/60：现网 H3C 楼层交换机实测温度 95 分位 60℃、最高 69℃，用 50/60 会上线即大面积告警。
        threshold_rule("snmp_netware_temperature_val", "bigger_than", 65, (("warning", 65), ("critical", 75))),
        # H3C: 风扇状态<>1 且<>3；Huawei: 风扇状态=2。各品牌状态值不统一，按值变化告警。
        diff_rule("snmp_netware_fan_status"),
        # H3C: 电源状态<>1 且<>3；Huawei: 电源状态=2（不在位）。按值变化告警。
        diff_rule("snmp_netware_power_status"),
        # Huawei / Brocade: last(system.uptime)<10m 且 max(15m)<497 天（防计数器回绕）
        threshold_rule("snmp_netware_uptime", "smaller_than", 600, (("warning", 600),)),
        # ---- 端口级 ----
        # 端口 link 状态不在这里：它是状态类指标，走端口状态那组「且」条件，见 port_status_strategy()。
        # 沿革：12-11 用「等于 2」会让每个没连线的空端口持续告警（现网 76 台交换机 5527 条）；12-14 改成 diff（值变化即报），端口恢复 up 时也会报。
        # Huawei / Brocade: avg(bits,15m) > {$IF.UTIL.MAX}=90% × 速率（H3C 现网为 99%，取严）
        threshold_rule("snmp_netware_device_if_in_utilization", "bigger_than", 90, (("warning", 90),)),
        threshold_rule("snmp_netware_device_if_out_utilization", "bigger_than", 90, (("warning", 90),)),
        # Huawei / Brocade: min(errors,5m) > {$IF.ERRORS.WARN}=2 个/秒（H3C 现网为 20，取严）
        threshold_rule("snmp_netware_device_ifinerrors_per", "bigger_than", 2, (("warning", 2),)),
        threshold_rule("snmp_netware_device_ifouterrors_per", "bigger_than", 2, (("warning", 2),)),
        # Interfaces SNMP: ifHighSpeed 下降（速率降低），这里按速率变化告警
        diff_rule("snmp_netware_device_ifspeed"),
        # H3C / EtherLike-MIB: dot3StatsDuplexStatus=2（变为半双工）
        threshold_rule("snmp_netware_device_ifduplexstatus", "equal", 2, (("warning", 2),), 1, 1, 1),
        # H3C 核心交换机: 收光或发光 < -15 dBm（原值乘 0.01 换算后比较）
        threshold_rule("snmp_netware_device_ifrxpower", "smaller_than", -15, (("warning", -15),)),
        threshold_rule("snmp_netware_device_iftxpower", "smaller_than", -15, (("warning", -15),)),
        threshold_rule("snmp_netware_device_ifrxpower_legacy", "smaller_than", -15, (("warning", -15),)),
        threshold_rule("snmp_netware_device_iftxpower_legacy", "smaller_than", -15, (("warning", -15),)),
    ]


# ---------------------------------------------------------------------------
# 告警规则：一条规则、两组条件策略
# ---------------------------------------------------------------------------
def alias_row(name):
    row = [item for item in load_json(KIT / "alias_metric.json") if item["name"] == name]
    if not row:
        raise SystemExit("alias_metric.json 里找不到指标 %s" % name)
    return row[0]


def regular_strategy():
    """常规阈值这组条件（关系为或）。形态与路由器、光纤交换机套件包内规则里的常规策略一致。"""
    return {
        "instanceId": alert_status_and.stable_id("alertConditions-strategy", OBJECT_ID + "/" + STRATEGY_NAME),
        "name": STRATEGY_NAME, "objectId": OBJECT_ID, "conditionType": "metricThreshold", "conditionsOperator": "or",
        "alertInterval": 60,
        "effectiveTime": json.loads(json.dumps(alert_status_and.EFFECTIVE_TIME)),
        "eventFilterQuery": json.loads(json.dumps(alert_status_and.EVENT_FILTER)),
        "upgradeCondition": {"enable": False},
        "multiConditions": alert_conditions(),
    }


def port_status_strategy():
    """端口状态这组条件（关系为且）：状态码发生变化 且 实际状态不等于 up。

    两个条件落在两个指标上：m/…/snmp_netware_device_ifoperstatus（数值）diff，
    snmp_netware_device_ifoperstate（本套件输出的文本指标）unequal up。
    显示名、维度都取自套件的别名指标定义；生效时间、告警间隔与常规阈值那组相同。
    """
    regular = regular_strategy()
    code, state = alias_row(PORT_STATUS_METRIC), alias_row(PORT_STATE_METRIC)
    return alert_status_and.status_and_strategy(
        PORT_STATUS_METRIC, code["displayName"], code["dims"], PORT_STATE_METRIC, state["displayName"], state["dims"],
        PORT_STATE_NORMAL, PORT_STATUS_LEVELS, OBJECT_ID, PORT_STRATEGY_NAME,
        effective_time=regular["effectiveTime"], alert_interval=regular["alertInterval"])


def build_rule():
    """套件包内的告警规则：常规阈值（或）在前，端口状态（且）在后。"""
    rule = {
        "name": TEMPLATE_NAME,
        "objectId": OBJECT_ID,
        "priority": 50,
        "_rule_name_format": RULE_NAME_FORMAT,
        "_source_template": XLSX_NAME,
        "alertConditionStrategy": [regular_strategy()],
        "alertGroupStrategy": None,
        "alertMetricFillStrategy": None,
        "alertNotifyStrategy": None,
        "cmdbInstanceStrategy": [{
            "instanceId": alert_status_and.stable_id("instances-strategy", OBJECT_ID + "/" + TARGET_NAME_FORMAT),
            "instances": {"objectId": OBJECT_ID, "type": "all"},
            "name": TARGET_NAME_FORMAT,
            "objectId": OBJECT_ID,
        }],
    }
    return alert_status_and.merge_into_rule(rule, [port_status_strategy()])


def xlsx_cells():
    """要写进告警模板第 3 行（常规阈值这组条件策略）的单元格（列位置见底版两行表头）。

    R3「复合告警条件」= alert_conditions() 的 JSON；其余几格是模板名、资源模型、各级名称格式和描述。
    第 4 行由 alert_status_and.write_rule_xlsx 复制本行后改条件策略组的列。
    """
    return {
        "A3": TEMPLATE_NAME,                              # 模板名称
        "B3": OBJECT_ID,                                  # 资源模型
        "C3": RULE_NAME_FORMAT,                           # 规则名称格式
        "E3": STRATEGY_NAME,                              # 条件策略名称格式
        "M3": STRATEGY_DESCRIPTION,                       # 条件策略描述
        "R3": json.dumps(alert_conditions(), ensure_ascii=False, separators=(",", ":")),  # 复合告警条件
        "W3": TARGET_NAME_FORMAT,                         # 目标策略名称格式
        "X3": TARGET_DESCRIPTION,                         # 规则描述
        "AX3": NOTIFY_NAME_FORMAT,                        # 通知策略名称格式
        "BD3": RULE_DESCRIPTION,                          # 通知策略描述
    }


def regular_cells():
    """第 3 行要写的单元格，键是列字母（xlsx_cells() 的键带行号 3）。"""
    return dict((cell[:-1], value) for cell, value in xlsx_cells().items())


def status_row():
    """模板第 4 行（端口状态这组条件策略）：(策略, 条件策略名称格式, 描述)。"""
    return (port_status_strategy(), PORT_STRATEGY_NAME_FORMAT, PORT_STRATEGY_DESCRIPTION)


def status_cells():
    """第 4 行里属于条件策略组的单元格，键是列字母。"""
    return alert_status_and.strategy_cells(*status_row())


def build_xlsx(target):
    """告警模板：一个模板、一条规则、两行。第 3 行常规阈值，第 4 行端口状态。"""
    return alert_status_and.write_rule_xlsx(BASE_XLSX, target, regular_cells(), [status_row()])


def check_products(out_dir):
    """核对磁盘上的告警模板与定义是否一致。返回不一致说明列表（空 = 一致）。"""
    from openpyxl import load_workbook

    path = out_dir / XLSX_NAME
    if not path.exists():
        return ["缺少 %s" % path]
    sheet = load_workbook(path).active
    problems = []
    if sheet.max_row != 4:
        return ["%s 应有 4 行（两行表头 + 两组条件策略），实际 %d 行" % (path.name, sheet.max_row)]
    for cell, value in xlsx_cells().items():
        if sheet[cell].value != value:
            problems.append("%s 的 %s 与定义不一致" % (path.name, cell))
    for column, value in status_cells().items():
        if sheet[column + "4"].value != value:
            problems.append("%s 的 %s4 与定义不一致" % (path.name, column))
    for column in RULE_LEVEL_COLUMNS:                 # 第 4 行的规则信息、目标策略、通知策略与第 3 行相同
        if sheet[column + "4"].value != sheet[column + "3"].value:
            problems.append("%s 的第 4 行 %s4 与第 3 行不同（应是同一条规则）" % (path.name, column))
    return problems


# ---------------------------------------------------------------------------
# 生成与打包
# ---------------------------------------------------------------------------
def sync_definitions():
    origins, aliases, sets = build_definitions()
    for name, rows in (("origin_metric.json", origins), ("alias_metric.json", aliases), ("metric_set.json", sets)):
        (KIT / name).write_text(dump_json(rows), encoding="utf-8")
    if not SCRIPT_PY.exists() or SCRIPT_ORIG.read_bytes() != SCRIPT_PY.read_bytes():
        shutil.copyfile(str(SCRIPT_ORIG), str(SCRIPT_PY))
    return len(origins), len(aliases), len(sets)


def alert_json():
    """包内告警规则文件的路径。写成函数：测试会把 KIT 指到套件目录的副本上。"""
    return KIT / "alertRule" / (KIT_NAME + ".json")


def sync_alert_json():
    path = alert_json()
    path.parent.mkdir(exist_ok=True)
    rule = build_rule()
    path.write_text(json.dumps(rule, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return rule


def pack(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_path = output_dir / ("监控套件_%s_%s.zip" % (KIT_NAME, VERSION))
    xlsx_path = output_dir / XLSX_NAME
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
    shutil.copyfile(str(KIT / XLSX_NAME), str(xlsx_path))
    for path in (zip_path, xlsx_path):
        (output_dir / (path.name + ".sha256")).write_text("%s  %s\n" % (sha256_of(path), path.name), encoding="utf-8")
    return zip_path, xlsx_path


def validate(target):
    result = subprocess.run([sys.executable, str(VALIDATOR), str(target)], capture_output=True, text=True)
    return result.returncode, (result.stdout + result.stderr).strip()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="构建「交换机监控」（Python 实现）监控套件：指标定义（复用 metricbeat 型通用交换机监控的别名）、"
                  "告警规则（一条规则两组条件策略）、ZIP 打包与校验",
        epilog=(
            "示例:\n"
            "  python3 build_switch_monitor_kit.py                                   # 全流程，产物在 tmp/switch-monitoring-build/\n"
            "  python3 build_switch_monitor_kit.py --output-dir /path/to/out         # 指定产物目录\n"
            "  python3 build_switch_monitor_kit.py --definitions-only                # 只刷新开发目录里的指标定义、告警 JSON 并同步 .py\n"
            "  python3 build_switch_monitor_kit.py --check                           # 只校验开发目录\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT), help="ZIP / xlsx / sha256 的输出目录（默认：仓库 tmp/switch-monitoring-build）")
    parser.add_argument("--definitions-only", action="store_true", help="只生成指标定义、告警规则并同步运行时脚本，不打包")
    parser.add_argument("--check", action="store_true", help="只校验开发目录，不写任何文件")
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    args = parser.parse_args(argv)
    if args.check:
        code, text = validate(KIT)
        print(text)
        return 0 if code == 0 else 1
    # 构建会生成的不要求事先存在：指标定义三个文件、告警规则 JSON 和运行时脚本 .py（由 .orig 同步）
    generated = set(GENERATED_FILES)
    required = [SOURCE_KIT / "alias_metric.json", SOURCE_KIT / "origin_metric.json", BASE_XLSX, SCRIPT_ORIG]
    required += [KIT / rel for rel in PACKAGE_FILES if rel not in generated]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        print("缺少文件:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 1
    origin_count, alias_count, set_count = sync_definitions()
    rule = sync_alert_json()
    strategies = rule["alertConditionStrategy"]
    xlsx = build_xlsx(KIT / XLSX_NAME)
    print("指标: origin=%d alias=%d metricSets=%d（复用 metricbeat 型通用交换机监控 %d 个别名，本套件新增 %d 个）"
          % (origin_count, alias_count, set_count, alias_count - len(NEW_METRICS), len(NEW_METRICS)))
    print("告警: 一条规则 %d 组条件策略 → %s" % (len(strategies), alert_json()))
    print("告警:   第 1 组 %s（条件关系「或」，%d 条）" % (strategies[0]["name"], len(strategies[0]["multiConditions"])))
    print("告警:   第 2 组 %s（条件关系「且」：%s 突增突降 且 %s 不等于 %s）"
          % (strategies[1]["name"], PORT_STATUS_METRIC, PORT_STATE_METRIC, PORT_STATE_NORMAL))
    print("模板: %s（第 3 行常规阈值，第 4 行端口状态）" % xlsx)
    code, text = validate(KIT)
    print(text)
    if code != 0:
        return 1
    if args.definitions_only:
        return 0
    zip_path, xlsx_path = pack(Path(args.output_dir))
    for path in (zip_path, xlsx_path):
        print("%s  %s  (%d bytes)" % (sha256_of(path), path, path.stat().st_size))
    code, text = validate(zip_path)
    print(text)
    return 0 if code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
