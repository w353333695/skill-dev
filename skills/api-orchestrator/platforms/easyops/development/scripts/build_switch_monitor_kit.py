#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""构建「交换机监控」（Python 实现）套件 0.1.7（指标定义 → 告警条件积木 → 打包 → 校验）。

做什么（全部幂等，可重复执行）：
  1. 指标定义：从 metricbeat 型「通用交换机监控」的开发目录读取 34 个别名指标，原样复用
     （名称、显示名、维度、单位、指标集都不改），再追加本套件独有的 4 个指标：
       snmp.netware.device_ifoperstate「端口link实际状态」（文本）、
       snmp.netware.device_ifrxpower_state「接口接收光功率状态」、snmp.netware.device_iftxpower_state「接口发送光功率状态」（文本，
       说明由 scripts/optical_state.py 生成）、snmp_available「SNMP可达」；
     原始指标由别名定义推出：键不变，agentType 改为 easyops，labels 取别名维度的 originDimName；
  2. 告警条件积木（SWITCH@ONEMODEL 模型级，两段；2026-12-16 用户要求的「一条规则、两组条件策略」改以积木交付），条件只在本脚本定义一次：
       · 交换机监控-常规阈值（条件关系「或」，17 条：SNMP 不可达 1 条 + 阈值 16 条，不含端口 link 状态）；
       · 交换机监控-端口状态（条件关系「且」）——端口 link 状态码（snmp_netware_device_ifoperstatus）
         发生变化（突增突降），且 端口 link 实际状态（snmp_netware_device_ifoperstate）不等于 up；
     构建时写到 hub/alert-policy/conditions/告警条件_交换机监控.txt（development/scripts/alert_pieces.py，内容相同不写盘）。
     套件包里不再放 alertRule，也不再配套告警规则模板；
  3. 源码同步：src/交换机监控.orig → src/交换机监控.py（两者必须逐字节一致）；
  4. 打包：监控套件_交换机监控_<版本>.zip 及 .sha256
     （ZIP 单根目录、目录先于文件、目录 0755/文件 0664、固定时间戳）；
  5. 校验：对套件目录和 ZIP 各跑一次 validate_monitor_kit.py。

为什么复用同名别名：别名指标在平台上按「名称 + 模型」全局存储，导入是覆盖式的。同一个模型上再定义一套
同义指标，两个套件激活时会互相覆盖对方的别名，已有的告警规则、仪表盘也对不上新指标。路由器套件复用品牌
路由器套件的 snmp.netware.* 别名是同一个做法。

为什么告警规则挂在本套件（而不是 metricbeat 型「通用交换机监控」）：告警规则是模型级的，同一个模型只能留
一份，否则一台设备会被两条规则各报一次。端口状态那组「且」条件用到本套件输出的「端口link实际状态」
指标，metricbeat 型套件做不了这个指标；2026-12-16 用户决定交换机改用本套件采集。告警条件的定义也随积木
一起放在这里（原先在 build_generic_switch_monitor_kit.py），只在本脚本定义一次。
用 metricbeat 型套件采集的交换机：常规阈值那组条件照常生效，端口状态那组不会触发（没有实际状态指标）。

「且」条件的两个条件必须落在两个指标上：平台的「且」条件组对同一个指标只保留一个条件（2026-12-16 用户在
平台上实证）。

脚本输出的错误正文（COLLECT_ERROR、DEBUG 诊断）只有在采集任务开启了「上报采集状态」（状态指标 metric_status）
时平台才显示；没开启的任务采集成功/失败/无数据全是 0，也不显示任何错误，与 logLevel 无关。所以 SNMP 不可达
除了落 snmp_available=0 的数据点，还要有告警条件（2026-12-17 用户要求「有问题要主动暴露问题」）。

为什么包里不带 SWITCH@ONEMODEL.json：套件包里带模型文件时，导入会按它更新目标环境的 CMDB 模型
（collector_plugin_service 的 importRelateObject → object.ImportV3）。交换机模型在各环境都已存在且有
自定义属性，不能被包里的导出覆盖。

积木怎么用：平台工具「告警策略积木导入」先「预览」再「导入」，然后在「告警规则」编辑页绑定到规则
（formats/alert-kit/alert-policy-pieces.yaml）。没法离线验证的：「且」条件的实际触发与恢复行为（引擎源码不在本地），
导入前先用一个测试端口做一次 down / up。

用法：
  python3 build_switch_monitor_kit.py                       # 1~5 全做，产物输出到仓库 tmp/switch-monitoring-build/
  python3 build_switch_monitor_kit.py --output-dir <目录>   # 指定产物目录
  python3 build_switch_monitor_kit.py --definitions-only    # 只做 1~3（刷新开发目录里的定义与积木文件，不打包）
  python3 build_switch_monitor_kit.py --check               # 只做 5 里对开发目录的校验（不写任何文件）

退出码：0 成功；1 校验失败或文件缺失；2 参数错误。
不连接任何环境；只写开发目录、输出目录和 hub/alert-policy/conditions/ 下的积木文件。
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

sys.path.insert(0, str(Path(__file__).resolve().parent))      # 让构建脚本能 import 同目录的 alert_pieces、alert_status_and、optical_state、dim_display_names
import alert_pieces
import alert_status_and
import dim_display_names
import optical_state

BASE_DIR = Path(__file__).resolve().parents[1]          # .../platforms/easyops/development
REPO_ROOT = BASE_DIR.parents[4]
KIT = BASE_DIR / "monitor-kits/switch-monitoring"
SOURCE_KIT = BASE_DIR / "monitor-kits/generic-switch-monitoring"      # 指标定义的来源（metricbeat 型）
VALIDATOR = BASE_DIR / "scripts/validate_monitor_kit.py"
KIT_NAME = "交换机监控"
VERSION = "0.1.7"
OBJECT_ID = "SWITCH@ONEMODEL"
SOURCE = "build_switch_monitor_kit.py"
DEFAULT_OUTPUT = REPO_ROOT / "tmp" / "switch-monitoring-build"
# 告警条件积木：hub/alert-policy/conditions/告警条件_交换机监控.txt，一个文件两段
REGULAR_PIECE_NAME = "交换机监控-常规阈值"
PORT_PIECE_NAME = "交换机监控-端口状态"
PIECE_NOTES = [
    u"告警策略积木：%s（%s）" % (KIT_NAME, OBJECT_ID),
    u"来源：套件「%s」%s；由 development/scripts/%s 生成，不要手改——改条件请改构建脚本后重新构建。" % (KIT_NAME, VERSION, SOURCE),
    u"导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。",
    u"组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。",
    u"字段与写法：formats/alert-kit/alert-policy-pieces.yaml",
]
# 进包文件（显式清单：开发目录里的缓存、临时文件不会被打进包；新流程的套件包不再放 alertRule）
PACKAGE_FILES = (
    "plugin.yaml", "package.conf.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json",
    "readme", "dashboard/概览.json", "dashboard/端口状态.json",
    "src/%s.py" % KIT_NAME, "src/%s.orig" % KIT_NAME,
)
PACKAGE_DIRS = ("", "dashboard", "src")
# 由构建生成、不要求事先存在的文件
GENERATED_FILES = ("origin_metric.json", "alias_metric.json", "metric_set.json", "src/%s.py" % KIT_NAME)
SCRIPT_ORIG = KIT / "src" / (KIT_NAME + ".orig")
SCRIPT_PY = KIT / "src" / (KIT_NAME + ".py")

# 本套件独有的指标：(原始指标键=别名名, 显示名, 数据类型, 维度 originDimName, 指标集, 单位, 说明)
NEW_METRICS = (
    ("snmp.netware.device_ifoperstate", "端口link实际状态", "string", ("snmp.netware.device_ifname",), "netware", "",
     "端口运行状态码(ifOperStatus)对应的实际状态文本：up / down / testing / unknown / dormant / notPresent / "
     "lowerLayerDown，标准之外的取值记 other(<码>)；与端口link状态（状态码）按端口同行输出，用于在视图里直接看"
     "端口是 up 还是 down；阈值类告警条件配在状态码上，端口状态告警的「状态不等于 up」条件用本指标"),
    ("snmp.netware.device_ifrxpower_state", "接口接收光功率状态", "string", ("snmp.netware.device_ifname",), "netware", "",
     optical_state.description("rx", u"接口接收光功率")),      # 档位、门限与路由器监控共用一份参考定义
    ("snmp.netware.device_iftxpower_state", "接口发送光功率状态", "string", ("snmp.netware.device_ifname",), "netware", "",
     optical_state.description("tx", u"接口发送光功率")),
    ("snmp_available", "SNMP可达", "double", ("ip",), "netware", "",
     "sysDescr 前置检查结果：1 可达，0 不可达（SNMP 不可达时本轮只输出这一项，其余指标为空）；等于 0 时触发「SNMP可达」告警"),
)
# 维度显示名一律取 scripts/dim_display_names.py 的对照表（按维度名查），与来源套件、路由器、光纤交换机一致；
# 表里没有登记的维度名直接报错，不留空（2026-12-24 用户立规：指标、维度的显示名都要是中文）

# ---------------------------------------------------------------------------
# 告警条件积木（SWITCH@ONEMODEL）：两段——常规阈值（或）、端口状态（且）
# ---------------------------------------------------------------------------
REGULAR_DESCRIPTION = (
    "交换机常规阈值策略（条件关系：或，任一条件命中即报；不含端口 link 状态），共 17 条："
    "SNMP 不可达（SNMP可达 snmp_available = 0，连续 3 点命中、恢复 1 点自动解除）——IP/端口/团体名或认证参数不对、"
    "设备未放行执行节点、执行节点缺少 snmp 命令时都会报，此时该设备其余指标为空；"
    "阈值对齐现网 Zabbix（华为/Brocade 口径）：CPU/内存 90%、温度 65/75℃、运行时长<600 秒、端口带宽利用率 90%、"
    "端口错误率 2 个/秒、半双工、光功率<-15 dBm；风扇/电源状态、端口速率为 diff（任意变化即报，不自动恢复）。"
    "级别仅 warning/critical。端口 link 状态的变化告警是另一段积木「" + PORT_PIECE_NAME + "」（条件关系：且）。"
)
# 端口状态这组条件（关系为且）。两个条件落在两个指标上：状态码指标（数值）突增突降，
# 实际状态指标（文本，本套件输出）不等于 up。显示名、维度都取自套件的别名指标定义。
PORT_STATUS_METRIC = "snmp_netware_device_ifoperstatus"
PORT_STATE_METRIC = "snmp_netware_device_ifoperstate"
PORT_STATE_NORMAL = "up"
PORT_STATUS_LEVELS = ("warning",)                      # 沿用原「端口 link 状态」diff 条件的级别
PORT_DESCRIPTION = (
    "交换机端口状态告警策略（条件关系：且）：端口 link 状态码（snmp_netware_device_ifoperstatus）发生变化"
    "（突增突降），且 端口 link 实际状态（snmp_netware_device_ifoperstate）不等于 up 时告警。"
    "只在端口变成非正常状态时报；一直 down 的端口不报，端口恢复 up 也不报。"
    "连续 1 点命中 1 点触发；不自动恢复，须人工确认关闭。级别 warning。"
)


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
                        "dims": [{"dimDisplayName": dim_display_names.dim_display_name(alias_name(name)),
                                  "dimName": alias_name(name),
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
        # 2026-12-17 用户要求「有问题要主动暴露问题」：与路由器、光纤交换机套件一致，补上这条告警。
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
# 两段积木对应的条件策略
# ---------------------------------------------------------------------------
def alias_row(name):
    row = [item for item in load_json(KIT / "alias_metric.json") if item["name"] == name]
    if not row:
        raise SystemExit("alias_metric.json 里找不到指标 %s" % name)
    return row[0]


def regular_strategy():
    """常规阈值这组条件（关系为或）。形态与路由器、光纤交换机套件包内规则里的常规策略一致。"""
    return {
        "name": REGULAR_PIECE_NAME, "objectId": OBJECT_ID, "conditionType": "metricThreshold", "conditionsOperator": "or",
        "alertInterval": alert_status_and.ALERT_INTERVAL,
        "effectiveTime": json.loads(json.dumps(alert_status_and.EFFECTIVE_TIME)),
        "eventFilterQuery": json.loads(json.dumps(alert_status_and.EVENT_FILTER)),
        "upgradeCondition": {"enable": False},
        "description": REGULAR_DESCRIPTION,
        "multiConditions": alert_conditions(),
    }


def port_status_strategy():
    """端口状态这组条件（关系为且）：状态码发生变化 且 实际状态不等于 up。

    两个条件落在两个指标上：snmp_netware_device_ifoperstatus（数值）diff，
    snmp_netware_device_ifoperstate（本套件输出的文本指标）unequal up。
    显示名、维度都取自套件的别名指标定义；生效时间、告警间隔与常规阈值那段相同。
    """
    code, state = alias_row(PORT_STATUS_METRIC), alias_row(PORT_STATE_METRIC)
    return alert_status_and.status_and_strategy(
        PORT_STATUS_METRIC, code["displayName"], code["dims"], PORT_STATE_METRIC, state["displayName"], state["dims"],
        PORT_STATE_NORMAL, PORT_STATUS_LEVELS, OBJECT_ID, PORT_PIECE_NAME, description=PORT_DESCRIPTION)


def condition_pieces():
    """两段告警条件积木（规范积木）：常规阈值（或）在前，端口状态（且）在后。"""
    return [alert_pieces.condition_piece(strategy, kit=KIT_NAME, kit_version=VERSION, name=name, source=SOURCE)
            for strategy, name in ((regular_strategy(), REGULAR_PIECE_NAME), (port_status_strategy(), PORT_PIECE_NAME))]


def write_alert_pieces():
    """写出积木文件 hub/alert-policy/conditions/告警条件_交换机监控.txt（整体重写，内容相同不写盘）。返回 (路径, 是否改动)。"""
    return alert_pieces.write_pieces("condition", KIT_NAME, condition_pieces(), PIECE_NOTES)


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
        description=u"构建「交换机监控」（Python 实现）监控套件：指标定义（复用 metricbeat 型通用交换机监控的别名）、"
                    u"告警条件积木（hub/alert-policy/conditions/，两段）、ZIP 打包与校验",
        epilog=(
            u"示例:\n"
            u"  python3 build_switch_monitor_kit.py                                   # 全流程，产物在 tmp/switch-monitoring-build/\n"
            u"  python3 build_switch_monitor_kit.py --output-dir /path/to/out         # 指定产物目录\n"
            u"  python3 build_switch_monitor_kit.py --definitions-only                # 只刷新开发目录里的指标定义与积木文件并同步 .py\n"
            u"  python3 build_switch_monitor_kit.py --check                           # 只校验开发目录\n"
            u"\n"
            u"产物: 监控套件_交换机监控_%s.zip 与 .sha256；告警条件积木 hub/alert-policy/conditions/告警条件_交换机监控.txt\n"
            u"      （两段：%s「或」17 条、%s「且」）；套件包里不带 alertRule、不带模型文件\n"
            u"退出码: 0 成功; 1 校验失败/文件缺失; 2 参数错误\n"
            u"安全: 不连接任何环境；只写开发目录、输出目录和积木文件" % (VERSION, REGULAR_PIECE_NAME, PORT_PIECE_NAME)
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT), help="ZIP 与 .sha256 的输出目录（默认：仓库 tmp/switch-monitoring-build）")
    parser.add_argument("--definitions-only", action="store_true", help="只生成指标定义、告警条件积木并同步运行时脚本，不打包")
    parser.add_argument("--check", action="store_true", help="只校验开发目录，不写任何文件")
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    args = parser.parse_args(argv)
    if args.check:
        code, text = validate(KIT)
        print(text)
        return 0 if code == 0 else 1
    # 构建会生成的不要求事先存在：指标定义三个文件和运行时脚本 .py（由 .orig 同步）
    generated = set(GENERATED_FILES)
    required = [SOURCE_KIT / "alias_metric.json", SOURCE_KIT / "origin_metric.json", SCRIPT_ORIG]
    required += [KIT / rel for rel in PACKAGE_FILES if rel not in generated]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        print("缺少文件:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 1
    origin_count, alias_count, set_count = sync_definitions()
    pieces_path, changed = write_alert_pieces()
    print("指标: origin=%d alias=%d metricSets=%d（复用 metricbeat 型通用交换机监控 %d 个别名，本套件新增 %d 个）"
          % (origin_count, alias_count, set_count, alias_count - len(NEW_METRICS), len(NEW_METRICS)))
    print("告警: 积木 %s（%s）" % (pieces_path, "已更新" if changed else "内容未变"))
    print("告警:   %s（条件关系「或」，%d 条）" % (REGULAR_PIECE_NAME, len(alert_conditions())))
    print("告警:   %s（条件关系「且」：%s 突增突降 且 %s 不等于 %s）"
          % (PORT_PIECE_NAME, PORT_STATUS_METRIC, PORT_STATE_METRIC, PORT_STATE_NORMAL))
    code, text = validate(KIT)
    print(text)
    if code != 0:
        return 1
    if args.definitions_only:
        return 0
    zip_path = pack(Path(args.output_dir))
    print("%s  %s  (%d bytes)" % (sha256_of(zip_path), zip_path, zip_path.stat().st_size))
    code, text = validate(zip_path)
    print(text)
    return 0 if code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
