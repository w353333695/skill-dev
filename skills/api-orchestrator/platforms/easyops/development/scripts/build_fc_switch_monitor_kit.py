#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成「光纤交换机监控」套件 1.0.22 的告警规则、告警规则模板 xlsx 与成品 ZIP。

共三条告警规则（2026-12-16 用户要求：常规阈值一个「或」条件，端口状态一个「且」条件）：
  1. 常规阈值 alertRule/光纤交换机监控.json + 光纤交换机监控_告警规则模板_<版本>.xlsx：
     条件关系「或」，任一条件命中即报；不含端口运行状态与接口运行状态。
  2. 端口状态 alertRule/光纤交换机监控_端口状态.json + 光纤交换机监控_端口状态告警模板_<版本>.xlsx：
     条件关系「且」——FC 端口运行状态码发生变化（突增突降）且状态码不等于 1（在线）。
  3. 接口状态 alertRule/光纤交换机监控_接口状态.json + 光纤交换机监控_接口状态告警模板_<版本>.xlsx：
     条件关系「且」——IF-MIB 接口运行状态码发生变化且不等于 1（up）。
两个状态指标各一条规则：不同指标不能用「且」连在一起，否则要求它们同时变化。

「且」规则的构造在 scripts/alert_status_and.py；它的实际触发与恢复行为没法离线验证，
导入前先在目标环境用一个测试端口验证。

常规阈值规则的条件只在本脚本里定义一次（单一事实源），同时写进 JSON 和 xlsx。
条件的来源分三类：
  - 已有条件：从套件目录里现有的 alertRule JSON 原样载入，不重新手写，顺序不变；
  - 替换（放在原位置，按用户确认）：「m_sensor_status unequal 2」换成 Zabbix 口径两条（状态=2 严重、≠4 提示）；
  - 新增：对齐 Zabbix「TEMP_PBC_FC_Brocade FC SNMP」模板的条件，追加在最后。
端口运行状态、接口运行状态的原条件（1.0.19 起为「值变化即报」）从常规规则里移除。
重复运行是幂等的：新增与替换的条件每次由本脚本重新生成，已有的原样保留。

成品 ZIP 的结构规则（见 development/docs/common/套件开发_导入权限与打包规范.md）：
  - 只有一个顶层目录，且与 plugin.yaml 的 name 完全一致；
  - 条目顺序：根目录 → 子目录 → 文件（Go 解压器不会自动创建父目录）；
  - 目录 0755、文件 0664，时间戳固定为 1980-01-01；
  - 不含 __pycache__、.pyc、测试、build-support 等开发态文件。
打包后自动调用 validate_monitor_kit.py 校验套件目录和 ZIP。

用法:
  python3 build_fc_switch_monitor_kit.py                # 生成 JSON、xlsx、ZIP、sha256 并校验
  python3 build_fc_switch_monitor_kit.py --skip-zip     # 只生成 alertRule JSON 与 xlsx
  python3 build_fc_switch_monitor_kit.py --out <目录>    # 指定产物目录（必须在本仓库工作树内）
  python3 build_fc_switch_monitor_kit.py --skip-validate # 跳过打包后的校验（仅调试用）

示例:
  # 日常发版：在 development 目录下执行，产物落在 <仓库根>/tmp/fc-switch-monitoring-build/
  python3 scripts/build_fc_switch_monitor_kit.py
  # 只刷新告警定义，改完指标定义后再打包
  python3 scripts/build_fc_switch_monitor_kit.py --skip-zip
  # 查看本次会生成哪些告警条件而不落盘
  python3 -c "import sys; sys.path.insert(0, 'scripts'); import build_fc_switch_monitor_kit as b; \\
             [print(c['metricName'], c['type'], c['comparators']) for c in b.alert_conditions()]"

退出码: 0=成功；1=打包后校验失败（禁止交付）；2=参数或路径错误。
产物只写到 --out 指定的目录（默认仓库根的 tmp/），不会写 hub/。
"""
import argparse
import hashlib
import json
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

from openpyxl import load_workbook

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))            # 让构建脚本能 import 同目录的 alert_status_and
import alert_status_and
DEVELOPMENT = SCRIPT.parents[1]
REPO = SCRIPT.parents[6]
KIT = DEVELOPMENT / "monitor-kits/fc-switch-monitoring"
VALIDATOR = SCRIPT.parent / "validate_monitor_kit.py"
BASE_XLSX = KIT / "build-support/告警规则模板底版_1.0.17.xlsx"
ALERT_JSON = KIT / "alertRule/光纤交换机监控.json"
OBJECT_ID = "FIBERCHANNEL_SWITCH@ONEMODEL"

# 状态类规则（条件关系为且）：状态码发生变化 且 不等于 1。2026-12-16 用户要求——原「值变化即报」在端口恢复时也会报，
# 改成「变成非正常值才报」；两个指标各自一条规则（不同指标不能用「且」连在一起，否则要求它们同时变化）。
# 每项：(指标, 级别, 规则名, 规则名称格式, 条件策略名, 模板名, 模板文件前缀, JSON 文件名)
STATUS_RULES = (
    ("m_port_oper_status", ("critical",), "光纤交换机端口状态告警规则模板",
     "{objectName}{appSystemName}{serviceSetName}光纤交换机端口状态告警规则", "光纤交换机端口状态告警规则",
     "光纤交换机端口状态告警规则模板", "光纤交换机监控_端口状态告警模板", "光纤交换机监控_端口状态.json", "端口"),
    ("m_if_oper_status", ("warning",), "光纤交换机接口状态告警规则模板",
     "{objectName}{appSystemName}{serviceSetName}光纤交换机接口状态告警规则", "光纤交换机接口状态告警规则",
     "光纤交换机接口状态告警规则模板", "光纤交换机监控_接口状态告警模板", "光纤交换机监控_接口状态.json", "接口"),
)
STATUS_METRICS = frozenset(item[0] for item in STATUS_RULES)

# ZIP 内只放套件运行必需文件；build-support 等开发态文件不进包
ZIP_FILES = (
    "FIBERCHANNEL_SWITCH@ONEMODEL.json",
    "alertRule/光纤交换机监控.json",
    "alertRule/光纤交换机监控_接口状态.json",
    "alertRule/光纤交换机监控_端口状态.json",
    "alias_metric.json",
    "metric_set.json",
    "origin_metric.json",
    "package.conf.yaml",
    "plugin.yaml",
    "readme",
    "src/光纤交换机监控.orig",
    "src/光纤交换机监控.py",
)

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
        # 接口运行状态不在这里：它是状态类指标，单独一条「变化 且 不等于 1」的规则（见 STATUS_RULES）。
        threshold("m_if_in_utilization", "bigger_than", IF_UTIL_WARN_PCT, (("warning", IF_UTIL_WARN_PCT),)),
        threshold("m_if_out_utilization", "bigger_than", IF_UTIL_WARN_PCT, (("warning", IF_UTIL_WARN_PCT),)),
        threshold("m_if_in_errors_rate", "bigger_than", IF_ERRORS_WARN_PER_SEC, (("warning", IF_ERRORS_WARN_PER_SEC),)),
        threshold("m_if_out_errors_rate", "bigger_than", IF_ERRORS_WARN_PER_SEC, (("warning", IF_ERRORS_WARN_PER_SEC),)),
        # 速率为「值变化即报」（Zabbix：ifHighSpeed 下降）；位置与 1.0.18 以来一致，排在最后
        diff("m_if_speed"),
    ]


def alert_conditions(existing=None):
    """常规阈值规则的条件列表（条件关系「或」）：已有的原样保留，传感器状态的替换放在原位置，新增的追加在最后。

    端口运行状态、接口运行状态两条不在这个列表里：从 1.0.22 起它们各自是一条「变化 且 不等于 1」的规则。
    """
    if existing is None:
        existing = json.loads(ALERT_JSON.read_text(encoding="utf-8"))["alertConditionStrategy"][0]["multiConditions"]
    result = []
    replaced = set()
    for condition in existing:
        metric = condition.get("metricName")
        if metric == "m_sensor_status":
            if "m_sensor_status" not in replaced:
                result.extend(replacement_conditions())
                replaced.add("m_sensor_status")
            continue
        if metric in STATUS_METRICS:
            continue                                # 状态类指标走单独的规则，常规规则里不留
        if metric in MANAGED_METRICS:
            continue
        result.append(condition)
    if "m_sensor_status" not in replaced:
        # 1.0.17 的条件里一定有 m_sensor_status；没有说明文件被改过，不能静默追加
        raise SystemExit("alertRule 里找不到待替换的 m_sensor_status 条件，请核对 %s" % ALERT_JSON)
    result.extend(new_conditions())
    return result


def status_strategies():
    """两条状态类规则的条件策略：状态码发生变化（突增突降）且不等于 1（在线 / up）。主指标的显示名、维度取别名指标定义。"""
    alias = dict((row["name"], row) for row in json.loads((KIT / "alias_metric.json").read_text(encoding="utf-8")))
    strategy = json.loads(ALERT_JSON.read_text(encoding="utf-8"))["alertConditionStrategy"][0]
    return [(item, alert_status_and.status_and_strategy(
        item[0], alias[item[0]]["displayName"], alias[item[0]]["dims"], item[1], OBJECT_ID, item[4],
        effective_time=strategy["effectiveTime"], alert_interval=strategy["alertInterval"])) for item in STATUS_RULES]


def build_status_rules_json():
    """两条状态类规则的套件包内 JSON：沿用常规规则的外壳，条件策略换成「且」。须在 build_alert_json() 之后调用。"""
    base_rule = json.loads(ALERT_JSON.read_text(encoding="utf-8"))
    targets = []
    for item, strategy in status_strategies():
        rule = alert_status_and.status_and_rule(
            base_rule, strategy, item[2], item[3], "%s.xlsx" % item[6], "{appSystemName}{serviceSetName}%s状态目标资源" % item[8])
        target = KIT / "alertRule" / item[7]
        target.write_text(json.dumps(rule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        targets.append(target)
    return targets


def build_status_xlsx(output_dir, name, version):
    """两条状态类规则的告警模板 xlsx（各一行规则，条件关系写 and）。"""
    targets = []
    for item, strategy in status_strategies():
        metric_label = u"FC 端口" if item[0] == "m_port_oper_status" else u"IF-MIB 光纤通道接口"
        cells = alert_status_and.status_and_xlsx_cells(
            strategy, item[5], item[3], "{objectName}%s状态告警策略" % item[8],
            "{appSystemName}{serviceSetName}%s状态目标资源" % item[8], "{objectName}%s状态通知策略" % item[8],
            u"光纤交换机%s状态告警（%s）：%s运行状态码发生变化（突增突降）且变化后的状态码不等于 1 时告警。"
            u"只在变成非正常状态（不在线 / down 等）时报；一直不正常的端口不报，恢复正常也不报。"
            u"连续 1 点命中 1 点触发；不自动恢复，须人工确认关闭。级别 %s。" % (item[8], metric_label, item[8], "、".join(item[1])),
            u"%s 模型全部实例；按%s（%s）判断，恢复后原有告警不自动关闭。" % (OBJECT_ID, item[8], metric_label),
            None)
        target = output_dir / ("%s_%s.xlsx" % (item[6], version))
        targets.append(alert_status_and.write_xlsx(BASE_XLSX, target, cells))
    return targets


STRATEGY_DESCRIPTION = (
    "光纤交换机通用告警规则；阈值对齐Zabbix现网：Ping连续3次不可达Critical、丢包率>20%、平均时延>800ms，"
    "SNMP不可达，设备重启（运行时长<600秒），传感器状态=2 Critical、≠4 Warning，传感器温度>65/75℃及<5℃，"
    "带宽利用率>90%、错误率>2个/秒、速率变化（条件关系：或，任一条件命中即报）。"
    "FC端口运行状态与IF-MIB光纤通道接口运行状态不在本规则里，各自是单独的「状态码发生变化 且 不等于 1」规则（条件关系：且）。"
    "传感器状态取Brocade swSensorStatus真实值（4=正常、2=故障），1.0.18起修正列号。"
)


def read_meta():
    text = (KIT / "plugin.yaml").read_text(encoding="utf-8")
    name = re.search(r"(?m)^name:\s*(.+?)\s*$", text).group(1).strip()
    version = re.search(r"(?m)^version:\s*[\"']?([^\"'\s]+)", text).group(1).strip()
    return name, version


def build_alert_json():
    document = json.loads(ALERT_JSON.read_text(encoding="utf-8"))
    conditions = alert_conditions(document["alertConditionStrategy"][0]["multiConditions"])
    document["alertConditionStrategy"][0]["multiConditions"] = conditions
    ALERT_JSON.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return conditions


def build_xlsx(conditions, output_dir, name, version):
    """以 1.0.17 的成品模板为底，只改「描述」(M3) 和「复合告警条件」(R3) 两格。"""
    workbook = load_workbook(BASE_XLSX)
    sheet = workbook.active
    sheet["M3"] = STRATEGY_DESCRIPTION
    sheet["R3"] = json.dumps(conditions, ensure_ascii=False)
    target = output_dir / ("%s_告警规则模板_%s.xlsx" % (name, version))
    workbook.save(target)
    normalize_zip_timestamps(target)
    return target


def normalize_zip_timestamps(path):
    """把 xlsx 内部 zip 条目的时间戳统一成 1980-01-01（openpyxl 会写入当前时间，导致每次 sha256 不同）。"""
    with zipfile.ZipFile(path) as source:
        entries = [(item.filename, source.read(item.filename)) for item in sorted(source.infolist(), key=lambda i: i.filename)]
    with zipfile.ZipFile(path, "w") as target:
        for arcname, data in entries:
            if arcname == "docProps/core.xml":
                # openpyxl 的 save_workbook 会把“修改时间”强制写成当前时间，这里改回固定值
                data = re.sub(br"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)",
                              br"\g<1>1980-01-01T00:00:00Z\g<2>", data)
            info = zipfile.ZipInfo(arcname, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(info, data)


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
        for directory in (name + "/", name + "/alertRule/", name + "/src/"):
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


def write_sha256(output_dir):
    """每个产物配一个同名 .sha256（内容：<sha256>  <文件名>），返回打印用的文本。"""
    lines = []
    for item in sorted(output_dir.iterdir()):
        if item.suffix in (".zip", ".xlsx"):
            line = "%s  %s\n" % (sha256_file(item), item.name)
            (output_dir / (item.name + ".sha256")).write_text(line, encoding="utf-8")
            lines.append(line)
    return "".join(lines)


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


def main():
    parser = argparse.ArgumentParser(
        description="生成光纤交换机监控套件的告警规则 JSON、告警规则模板 xlsx 与成品 ZIP",
        epilog=__doc__.split("用法:")[1].split("退出码:")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-o", "--out", default=None,
                        help="产物目录（默认 <仓库根>/tmp/fc-switch-monitoring-build；必须在本仓库工作树内，不写 hub/）")
    parser.add_argument("--skip-zip", action="store_true", help="只生成 alertRule JSON 与 xlsx，不打包 ZIP")
    parser.add_argument("--skip-validate", action="store_true", help="跳过打包后的 validate_monitor_kit 校验（仅调试用）")
    parser.add_argument("-n", "--dry-run", action="store_true", help="只打印将生成的告警条件，不写任何文件")
    args = parser.parse_args()

    name, version = read_meta()
    existing = json.loads(ALERT_JSON.read_text(encoding="utf-8"))["alertConditionStrategy"][0]["multiConditions"]
    conditions = alert_conditions(existing)
    if args.dry_run:
        for index, condition in enumerate(conditions, 1):
            levels = ",".join("%s%s" % (item["level"], item.get("threshold")) for item in condition["comparators"])
            print("%2d. %-26s %-12s %-28s %s点/%s窗" % (index, condition["metricName"], condition["type"], levels,
                                                     condition["alertCount"], condition["detectWindow"]))
        return 0

    output_dir = Path(args.out).resolve() if args.out else REPO / "tmp/fc-switch-monitoring-build"
    if REPO not in output_dir.parents:
        parser.error("产物目录必须位于本仓库工作树内: %s" % output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    build_alert_json()
    status_json = build_status_rules_json()
    xlsx = build_xlsx(conditions, output_dir, name, version)
    print("xlsx: %s" % xlsx)
    for target in status_json:
        print("json: %s" % target)
    for target in build_status_xlsx(output_dir, name, version):
        print("xlsx: %s" % target)
    package = None
    if not args.skip_zip:
        package = build_zip(output_dir, name, version)
        print("zip : %s" % package)
    print(write_sha256(output_dir), end="")
    if not args.skip_validate:
        if validate((KIT,) if package is None else (KIT, package), output_dir):
            print("打包后校验失败，禁止交付")
            return 1
    print("完成: name=%s version=%s alert_conditions=%d status_rules=%d out=%s"
          % (name, version, len(conditions), len(status_json), output_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
