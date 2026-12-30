#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成「通用交换机监控」套件（metricbeat 型）的离线包。

用途
----
通用交换机监控是 metricbeat 型套件：采集靠 config.template.yaml（Go text/template 渲染的
metricbeat snmp 配置）和 plugin.yaml 里的 processors，没有采集脚本。本脚本只做一件事：打包 ZIP。
    单根目录 = plugin.yaml 的 name；条目顺序是根目录 → 子目录 → 文件
    （EasyOps 的 Go 解压器不会自动创建父目录）；目录 0755、文件 0664；时间戳固定
    1980-01-01，同输入重打字节一致；不含缓存、测试、临时文件和告警文件。打包后调用
    validate_monitor_kit.py 校验套件目录和 ZIP。

告警（不由本脚本产出）
----
交换机模型（SWITCH@ONEMODEL）的告警规则是模型级的，一个模型只能留一份。告警内容随 Python 实现的
「交换机监控」套件以告警条件积木交付（scripts/build_switch_monitor_kit.py 生成
hub/alert-policy/conditions/告警条件_交换机监控.txt，两段：常规阈值、端口状态）：常规阈值
那组条件对本套件采到的数据照常生效；端口状态那组「且」条件用到 Python 版输出的「端口link实际状态」指标，
本套件（metricbeat 型）没有这个指标，用本套件采集的交换机端口状态那组条件不会触发。
积木的导入与绑定见 formats/alert-kit/alert-policy-pieces.yaml。

告警里的 metricName 写下划线别名指标名（如 snmp_netware_cpu_utilization），不写带点的
原始指标键（snmp.netware.cpu_utilization）：metricbeat 型套件在平台里的存储字段就是
下划线化的名字，带点的键写进告警会被当作分隔符。

不做的事
--------
不改指标定义（origin_metric.json / alias_metric.json / metric_set.json 是静态文件）、
不改 config.template.yaml 和 plugin.yaml、不改版本号（版本以 plugin.yaml 为准）、
不产出告警内容、不连接任何 EasyOps 环境或设备、不读取凭证。

用法
----
python3 build_generic_switch_monitor_kit.py                 # 写 ZIP + sha256，并校验
python3 build_generic_switch_monitor_kit.py --out /path/dir # 指定产物目录
python3 build_generic_switch_monitor_kit.py --skip-zip      # 只校验套件目录

选项
----
--out DIR      产物目录。默认 <仓库根>/tmp/generic-switch-monitoring-build
               （tmp/ 已被 git 忽略；Hub 回流由编排步骤另行复制）。
--skip-zip     不打 ZIP，只校验开发目录。
--version      打印脚本版本和套件版本后退出。
-h, --help     显示本帮助。

退出码
------
0   成功
1   校验失败
2   参数错误或依赖文件缺失

示例
----
# 1. 改完套件目录（指标定义、模板、readme）后出一版离线包
python3 scripts/build_generic_switch_monitor_kit.py

# 2. 产物直接出到指定目录
python3 scripts/build_generic_switch_monitor_kit.py --out ./dist

# 3. 手工复核 ZIP（脚本已自动跑过一遍）
python3 scripts/validate_monitor_kit.py tmp/generic-switch-monitoring-build/监控套件_通用交换机监控_<版本>.zip

安全与边界
----------
只写产物目录。不联网。
"""
import argparse
import hashlib
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

SCRIPT_VERSION = "1.3.0"

REPO_ROOT = Path(__file__).resolve().parents[6]
DEVELOPMENT = Path(__file__).resolve().parents[1]
KIT = DEVELOPMENT / "monitor-kits/generic-switch-monitoring"
VALIDATOR = DEVELOPMENT / "scripts/validate_monitor_kit.py"
DEFAULT_OUT = REPO_ROOT / "tmp/generic-switch-monitoring-build"

NAME = "通用交换机监控"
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


def main():
    parser = argparse.ArgumentParser(
        prog="build_generic_switch_monitor_kit.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="产物目录（默认：%(default)s）")
    parser.add_argument("--skip-zip", action="store_true", help="不打 ZIP，只校验套件目录（默认：打 ZIP）")
    parser.add_argument("--version", action="version", version="build_generic_switch_monitor_kit %s" % SCRIPT_VERSION)
    args = parser.parse_args()

    missing = [str(path) for path in (KIT / "plugin.yaml", VALIDATOR) if not path.exists()]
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
    zip_name = "监控套件_%s_%s.zip" % (name, version)

    targets = [KIT]
    if not args.skip_zip:
        out_dir.mkdir(parents=True, exist_ok=True)
        zip_path = build_zip(out_dir / zip_name)
        print("written: %s  sha256=%s" % (zip_path, write_sha256(zip_path)))
        targets.append(zip_path)
    for target in targets:
        code, output = run_validator(target)
        print("%s: %s" % (target, output))
        if code != 0:
            print("校验失败，禁止交付", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
