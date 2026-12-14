#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成「通用交换机监控」套件（metricbeat 型）的告警规则模板与离线包。

用途
----
通用交换机监控是 metricbeat 型套件：采集靠 config.template.yaml（Go text/template 渲染的
metricbeat snmp 配置）和 plugin.yaml 里的 processors，没有采集脚本。本脚本只做两件事：

1. 告警条件「单一事实源」。alert_conditions() 在这里只定义一次，只写出一份告警产物：
   告警规则模板 xlsx（Hub 配套交付物，在「事件中心 → 告警规则 → Excel 导入」使用）。
   xlsx 以已验证可导入的「主机部署实例监控」模板为底，只改模板名、资源模型、名称格式、
   描述和「复合告警条件」几格，其余单元格原样保留。
   xlsx 是唯一的告警交付格式：套件 ZIP 和开发目录里都不放 alertRule JSON（工作区 README 的
   规定，也是 vCenter、Oracle 等已导入并激活验证过的套件的做法）。
2. 打包 ZIP。单根目录 = plugin.yaml 的 name；条目顺序是根目录 → 子目录 → 文件
   （EasyOps 的 Go 解压器不会自动创建父目录）；目录 0755、文件 0664；时间戳固定
   1980-01-01，同输入重打字节一致；不含缓存、测试、临时文件和告警文件。打包后调用
   validate_monitor_kit.py 校验套件目录和 ZIP。

告警里的 metricName 写下划线别名指标名（如 snmp_netware_cpu_utilization），不写带点的
原始指标键（snmp.netware.cpu_utilization）：metricbeat 型套件在平台里的存储字段就是
下划线化的名字，带点的键写进告警会被当作分隔符。

不做的事
--------
不改指标定义（origin_metric.json / alias_metric.json / metric_set.json 是静态文件）、
不改 config.template.yaml 和 plugin.yaml、不改版本号（版本以 plugin.yaml 为准）、
不连接任何 EasyOps 环境或设备、不读取凭证。

用法
----
python3 build_generic_switch_monitor_kit.py                 # 写 xlsx + ZIP + sha256，并校验
python3 build_generic_switch_monitor_kit.py --check         # 只核对磁盘上的 xlsx 与定义是否一致
python3 build_generic_switch_monitor_kit.py --out /path/dir # 指定产物目录
python3 build_generic_switch_monitor_kit.py --skip-zip      # 只写 xlsx

选项
----
--out DIR      产物目录。默认 <仓库根>/tmp/generic-switch-monitoring-build
               （tmp/ 已被 git 忽略；Hub 回流由编排步骤另行复制）。
--skip-zip     不打 ZIP，只写产物目录里的 xlsx。
--check        只核对不写文件：产物目录里的 xlsx 是否与本脚本的定义一致。
               用于改动 alert_conditions() 之后确认产物没有走样。
--version      打印脚本版本和套件版本后退出。
-h, --help     显示本帮助。

退出码
------
0   成功（--check 时表示一致）
1   校验失败，或 --check 发现不一致
2   参数错误或依赖文件缺失

示例
----
# 1. 改完套件目录（指标定义、模板、readme）或告警阈值后出一版离线包
python3 scripts/build_generic_switch_monitor_kit.py

# 2. 只确认 xlsx 没有和定义脱节（提交前自检，不写文件）
python3 scripts/build_generic_switch_monitor_kit.py --check

# 3. 产物直接出到指定目录
python3 scripts/build_generic_switch_monitor_kit.py --out ./dist

# 4. 手工复核 ZIP（脚本已自动跑过一遍）
python3 scripts/validate_monitor_kit.py tmp/generic-switch-monitoring-build/监控套件_通用交换机监控_<版本>.zip

安全与边界
----------
只写产物目录。不联网；告警阈值取现网 Zabbix 的华为/Brocade 口径，改动阈值请改
alert_conditions() 后重新生成，不要手改产物。
"""
import argparse
import hashlib
import json
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

SCRIPT_VERSION = "1.0.0"

REPO_ROOT = Path(__file__).resolve().parents[6]
DEVELOPMENT = Path(__file__).resolve().parents[1]
KIT = DEVELOPMENT / "monitor-kits/generic-switch-monitoring"
VALIDATOR = DEVELOPMENT / "scripts/validate_monitor_kit.py"
# 已验证可导入的底版（主机部署实例监控 0.1.23，hub 同一文件 SHA-256 c2e89d30…）
BASE_XLSX = DEVELOPMENT / "monitor-kits/host-deploy-instance-monitoring/主机部署实例监控_告警规则模板.xlsx"
DEFAULT_OUT = REPO_ROOT / "tmp/generic-switch-monitoring-build"

NAME = "通用交换机监控"
OBJECT_ID = "SWITCH@ONEMODEL"
TEMPLATE_NAME = "%s默认告警模板" % NAME
RULE_NAME_FORMAT = "{objectName}{appSystemName}{serviceSetName}交换机告警规则"
STRATEGY_NAME = "交换机通用告警规则"
TARGET_NAME_FORMAT = "{appSystemName}{serviceSetName}目标资源"
NOTIFY_NAME_FORMAT = "{objectName}交换机通知策略"
STRATEGY_DESCRIPTION = (
    "交换机 SNMP 通用告警；阈值对齐现网 Zabbix（华为/Brocade 口径）：CPU/内存 90%、温度 65/75℃、"
    "运行时长<600 秒、端口带宽利用率 90%、端口错误率 2 个/秒、半双工、光功率<-15 dBm；"
    "风扇/电源状态、端口 link 状态、端口速率为 diff（任意变化即报，不自动恢复）。级别仅 warning/critical。"
)
RULE_DESCRIPTION = "交换机 CPU、内存、温度、风扇、电源、运行时长、端口状态、带宽利用率、错误率、双工和光功率默认告警。"
TARGET_DESCRIPTION = "%s 模型全部实例；端口类告警作用于任务采集到的接口。" % OBJECT_ID

# ZIP 条目，与 1.1.9 成品完全一致：目录在前，文件顺序不变；包内不带告警文件。
ZIP_DIRECTORIES = ("%s/" % NAME, "%s/dashboard/" % NAME)
ZIP_FILES = (
    "SWITCH@ONEMODEL.json",
    "alias_metric.json",
    "config.template.yaml",
    "dashboard/概览.json",
    "dashboard/端口状态.json",
    "metric_set.json",
    "origin_metric.json",
    "plugin.yaml",
    "readme",
)


def read_meta():
    """从 plugin.yaml 读套件名和版本——版本号的唯一事实源。"""
    text = (KIT / "plugin.yaml").read_text(encoding="utf-8")
    name = re.search(r"(?m)^name:\s*(.+?)\s*$", text)
    version = re.search(r"(?m)^version:\s*[\"']?([^\"'\s]+)", text)
    if not name or not name.group(1).strip() or not version or not version.group(1).strip():
        raise RuntimeError("plugin.yaml 缺少 name 或 version: %s" % (KIT / "plugin.yaml"))
    return name.group(1).strip(), version.group(1).strip()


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
    """告警条件的唯一定义。每条后面的注释是对应的 Zabbix 触发器及其现网宏值。"""
    return [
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
        # 端口 link 状态：按值变化告警（用户 2026-12-14 决定，与路由器套件同口径）。
        # Zabbix 的 Link down 只对发现时处于 up 的接口、由 up 变 down 时报；本套件采全部接口，
        # 1.2.0 用「等于 2」会让每个没连线的空端口持续告警（现网 76 台交换机 5527 条），
        # 改成 diff 后只有状态跳变才报，一直 down 的端口不再告警。
        diff_rule("snmp_netware_device_ifoperstatus"),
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


def xlsx_cells():
    """要写进告警模板 xlsx 第 3 行的单元格（列位置见底版两行表头）。

    R3「复合告警条件」= alert_conditions() 的 JSON；其余几格是模板名、资源模型、各级名称格式和描述。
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


def product_names(version):
    return "监控套件_%s_%s.zip" % (NAME, version), "%s_告警规则模板_%s.xlsx" % (NAME, version)


def build_xlsx(target):
    from openpyxl import load_workbook

    workbook = load_workbook(BASE_XLSX)
    sheet = workbook.active
    for cell, value in xlsx_cells().items():
        sheet[cell] = value
    workbook.save(target)
    return target


def zip_entry(archive, arcname, data=None):
    info = zipfile.ZipInfo(arcname, (1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.flag_bits |= 0x800            # 文件名含中文，按 UTF-8 写入
    if data is None:
        info.external_attr = (stat.S_IFDIR | 0o755) << 16
        archive.writestr(info, b"")
        return
    info.external_attr = (stat.S_IFREG | 0o664) << 16
    archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)


def build_zip(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w") as archive:
        for directory in ZIP_DIRECTORIES:
            zip_entry(archive, directory)
        for relative in ZIP_FILES:
            zip_entry(archive, "%s/%s" % (NAME, relative), (KIT / relative).read_bytes())
    return target


def write_sha256(path):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(path.name + ".sha256").write_text("%s  %s\n" % (digest, path.name), encoding="utf-8")
    return digest


def run_validator(target):
    result = subprocess.run([sys.executable, str(VALIDATOR), str(target)], capture_output=True, text=True)
    return result.returncode, (result.stdout + result.stderr).strip()


def check_products(out_dir, version):
    """核对磁盘上的告警模板与定义是否一致。返回不一致说明列表（空 = 一致）。"""
    from openpyxl import load_workbook

    xlsx_path = out_dir / product_names(version)[1]
    if not xlsx_path.exists():
        return ["缺少 %s" % xlsx_path]
    sheet = load_workbook(xlsx_path).active
    return [
        "%s 的 %s 与定义不一致" % (xlsx_path.name, cell)
        for cell, value in xlsx_cells().items()
        if sheet[cell].value != value
    ]


def main():
    parser = argparse.ArgumentParser(
        prog="build_generic_switch_monitor_kit.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="产物目录（默认：%(default)s）")
    parser.add_argument("--skip-zip", action="store_true", help="不打 ZIP，只写 xlsx（默认：打 ZIP）")
    parser.add_argument("--check", action="store_true", help="只核对 xlsx 与定义是否一致，不写文件（默认：生成）")
    parser.add_argument("--version", action="version", version="build_generic_switch_monitor_kit %s" % SCRIPT_VERSION)
    args = parser.parse_args()

    missing = [str(path) for path in (KIT / "plugin.yaml", BASE_XLSX, VALIDATOR) if not path.exists()]
    if missing:
        print("缺少依赖文件: %s" % missing, file=sys.stderr)
        return 2
    try:
        name, version = read_meta()
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 2
    if name != NAME:
        print("plugin.yaml 的 name 是 %s，与本脚本针对的套件 %s 不一致" % (name, NAME), file=sys.stderr)
        return 2
    out_dir = Path(args.out)
    zip_name, xlsx_name = product_names(version)

    if args.check:
        problems = check_products(out_dir, version)
        for problem in problems:
            print("不一致: %s" % problem)
        if problems:
            print("核对失败：请不带 --check 重新生成后再核对")
            return 1
        print("核对通过: %s %s 的 %s 与定义一致" % (name, version, xlsx_name))
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    xlsx_path = build_xlsx(out_dir / xlsx_name)
    print("written: %s  sha256=%s" % (xlsx_path, write_sha256(xlsx_path)))
    if not args.skip_zip:
        zip_path = build_zip(out_dir / zip_name)
        print("written: %s  sha256=%s" % (zip_path, write_sha256(zip_path)))
    for target in ([KIT] if args.skip_zip else [KIT, out_dir / zip_name]):
        code, output = run_validator(target)
        print("%s: %s" % (target, output))
        if code != 0:
            print("校验失败，禁止交付", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
