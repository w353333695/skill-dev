#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建「交换机监控」（Python 实现）套件 0.1.0（指标定义 → 打包 → 校验）。

做什么（全部幂等，可重复执行）：
  1. 指标定义：从 metricbeat 型「通用交换机监控」的开发目录读取 34 个别名指标，原样复用
     （名称、显示名、维度、单位、指标集都不改），再追加本套件独有的 2 个指标：
       snmp.netware.device_ifoperstate「端口link实际状态」（文本）、snmp_available「SNMP可达」；
     原始指标由别名定义推出：键不变，agentType 改为 easyops，labels 取别名维度的 originDimName；
  2. 源码同步：src/交换机监控.orig → src/交换机监控.py（两者必须逐字节一致）；
  3. 打包：监控套件_交换机监控_<版本>.zip 及 .sha256
     （单根目录、目录先于文件、目录 0755/文件 0664、固定时间戳）；
  4. 校验：对套件目录和 ZIP 各跑一次 validate_monitor_kit.py。

为什么复用同名别名：别名指标在平台上按「名称 + 模型」全局存储，导入是覆盖式的。同一个模型上再定义一套
同义指标，两个套件激活时会互相覆盖对方的别名，已有的告警规则、仪表盘也对不上新指标。路由器套件复用品牌
路由器套件的 snmp.netware.* 别名是同一个做法。

为什么包里不带告警规则：告警规则是模型级的（SWITCH@ONEMODEL 上已导入的「通用交换机监控」告警规则直接
适用于本套件采到的数据），再带一套会对同一台设备重复告警。

为什么包里不带 SWITCH@ONEMODEL.json：套件包里带模型文件时，导入会按它更新目标环境的 CMDB 模型
（collector_plugin_service 的 importRelateObject → object.ImportV3）。交换机模型在各环境都已存在且有
自定义属性，不能被包里的导出覆盖。

用法：
  python3 build_switch_monitor_kit.py                       # 1~4 全做，产物输出到仓库 tmp/switch-monitoring-build/
  python3 build_switch_monitor_kit.py --output-dir <目录>   # 指定产物目录
  python3 build_switch_monitor_kit.py --definitions-only    # 只做 1~2（刷新开发目录里的定义，不打包）
  python3 build_switch_monitor_kit.py --check               # 只做 4（不写任何文件）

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

BASE_DIR = Path(__file__).resolve().parents[1]          # .../platforms/easyops/development
REPO_ROOT = BASE_DIR.parents[4]
KIT = BASE_DIR / "monitor-kits/switch-monitoring"
SOURCE_KIT = BASE_DIR / "monitor-kits/generic-switch-monitoring"      # 指标定义的来源（metricbeat 型）
VALIDATOR = BASE_DIR / "scripts/validate_monitor_kit.py"
KIT_NAME = "交换机监控"
VERSION = "0.1.0"
OBJECT_ID = "SWITCH@ONEMODEL"
DEFAULT_OUTPUT = REPO_ROOT / "tmp" / "switch-monitoring-build"
# 进包文件（显式清单：开发目录里的缓存、临时文件不会被打进包）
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
     "端口是 up 还是 down，阈值类告警条件请配在端口link状态上"),
    ("snmp_available", "SNMP可达", "double", ("ip",), "netware", "",
     "sysDescr 前置检查结果：1 可达，0 不可达（SNMP 不可达时本轮只输出这一项）"),
)
# 维度显示名：ip 用「设备IP」（与路由器套件、光纤交换机套件的 ip 维度一致），其余沿用 metricbeat 型套件的写法（留空）
DIM_DISPLAY = {"ip": "设备IP"}


def alias_name(key):
    """原始指标键 → 别名指标名：点换成下划线（与 metricbeat 型套件的别名命名一致）。"""
    return key.replace(".", "_")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump_json(rows):
    return json.dumps(rows, ensure_ascii=False, indent=4) + "\n"


def sha256_of(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
        description="构建「交换机监控」（Python 实现）监控套件：指标定义（复用 metricbeat 型通用交换机监控的别名）、ZIP 打包与校验",
        epilog=(
            "示例:\n"
            "  python3 build_switch_monitor_kit.py                                   # 全流程，产物在 tmp/switch-monitoring-build/\n"
            "  python3 build_switch_monitor_kit.py --output-dir /path/to/out         # 指定产物目录\n"
            "  python3 build_switch_monitor_kit.py --definitions-only                # 只刷新开发目录里的指标定义并同步 .py\n"
            "  python3 build_switch_monitor_kit.py --check                           # 只校验开发目录\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT), help="ZIP / sha256 的输出目录（默认：仓库 tmp/switch-monitoring-build）")
    parser.add_argument("--definitions-only", action="store_true", help="只生成指标定义并同步运行时脚本，不打包")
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
    print("指标: origin=%d alias=%d metricSets=%d（复用 metricbeat 型通用交换机监控 %d 个别名，本套件新增 %d 个）"
          % (origin_count, alias_count, set_count, alias_count - len(NEW_METRICS), len(NEW_METRICS)))
    code, text = validate(KIT)
    print(text)
    if code != 0:
        return 1
    if args.definitions_only:
        return 0
    zip_path = pack(Path(args.output_dir))
    print("%s  %s  (%d bytes)" % (sha256_of(zip_path), zip_path.name, zip_path.stat().st_size))
    code, text = validate(zip_path)
    print(text)
    return 0 if code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
