#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建「SVC监控套件」1.0.14（源码同步 → 校验 → 打包 → 校验 ZIP → 安装到 Hub）。

做什么（全部幂等，可重复执行）：
  1. 源码同步：src/SVC监控.orig → src/SVC监控.py（两者必须逐字节一致；
     脚本自己从 EASYOPS_COLLECTOR_* 环境变量读参数，不靠平台注入，所以 .py 就是 .orig 的副本）；
  2. 校验开发目录：对 monitor-kits/svc-monitoring 跑 validate_monitor_kit.py；
  3. 打包：监控套件_SVC监控_1.0.14.zip 及 .sha256
     （ZIP 单根目录且与套件同名、目录条目先于文件、目录 0755 / 文件 0664、固定时间戳 1980-01-01，
     同一份源码重复打包得到的字节相同）；
  4. 校验 ZIP：再跑一次 validate_monitor_kit.py（它会解压后按目录规则校验）；
  5. --install：把 ZIP 复制到 hub/monitor-kits/（字节与构建产物一致，不重新打包）。

指标定义（origin_metric.json / alias_metric.json / metric_set.json）、plugin.yaml、readme、告警规则是
开发目录里的静态文件，不由本脚本生成；改了它们直接重新打包即可。

告警规则（alertRule/SVC监控套件.json）里的每一条条件都必须引用套件定义的指标：validate_monitor_kit.py
会拦住引用未定义指标的条件，本脚本不放行任何问题（1.0.13 及以前放过 12 条引用了套件没有的指标的存量条件，
1.0.14 把它们清掉了）。配套的告警规则模板 hub/monitor-kits/SVC监控_告警规则模板_<版本>.xlsx 是 hub 里的
独立文件，不由本脚本生成或校验；它的 R3 单元格应当与包内规则的条件逐项相同，tests/monitor-kits/test_svc_monitor.py
里有用例核对。

进包文件是显式清单 PACKAGE_FILES：开发目录里的缓存、临时文件不会被打进包。文件清单与 1.0.11 相同
（含 STORAGE@ONEMODEL.json 和 alertRule/SVC监控套件.json）。

用法：
  python3 build_svc_monitor_kit.py                      # 1~4 全做，产物输出到仓库 tmp/svc-monitoring-build/
  python3 build_svc_monitor_kit.py --output-dir <目录>  # 指定产物目录
  python3 build_svc_monitor_kit.py --install            # 1~5 全做，ZIP 复制到 hub/monitor-kits/
  python3 build_svc_monitor_kit.py --check              # 只校验（开发目录 + Hub 成品），不改动开发目录和 Hub
  python3 build_svc_monitor_kit.py --sync-only          # 只做 1（同步 .py），不打包

退出码：0 成功；1 校验失败、文件缺失或 Hub 成品与重新打包的结果不一致；2 参数错误。
不连接任何环境；只写开发目录（.py）和输出目录，--install 时另写 hub/monitor-kits/。
"""
import argparse
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]          # .../platforms/easyops/development
REPO_ROOT = BASE_DIR.parents[4]
KIT = BASE_DIR / "monitor-kits/svc-monitoring"
VALIDATOR = BASE_DIR / "scripts/validate_monitor_kit.py"
HUB_DIR = BASE_DIR.parent / "hub" / "monitor-kits"
KIT_NAME = "SVC监控套件"                                 # 套件名 = ZIP 根目录 = plugin.yaml 的 name，不能改（改了平台会当成新套件）
VERSION = "1.0.14"
PACKAGE_NAME = "监控套件_SVC监控_%s.zip" % VERSION      # Hub 命名规范：{类别}_{名称}_{版本}.{扩展名}
TEMPLATE_NAME = "SVC监控_告警规则模板_%s.xlsx" % VERSION   # 配套告警规则模板（hub 里的独立文件，包内规则的 _source_template 指向它）
DEFAULT_OUTPUT = REPO_ROOT / "tmp" / "svc-monitoring-build"
SCRIPT_NAME = "SVC监控"                               # 采集脚本的基名（plugin.yaml 的 scriptPath: src/SVC监控.py）
SCRIPT_ORIG = KIT / "src" / (SCRIPT_NAME + ".orig")
SCRIPT_PY = KIT / "src" / (SCRIPT_NAME + ".py")
# 进包文件（显式清单，与 1.0.11 相同）。缓存、临时文件不会被打进包
PACKAGE_FILES = (
    "plugin.yaml", "package.conf.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json",
    "readme", "STORAGE@ONEMODEL.json", "alertRule/%s.json" % KIT_NAME,
    "src/%s.py" % SCRIPT_NAME, "src/%s.orig" % SCRIPT_NAME,
)
# 目录条目，先于全部文件写入。空字符串表示根目录
PACKAGE_DIRS = ("", "alertRule", "src")


def sha256_of(path):
    digest = hashlib.sha256()
    with open(str(path), "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sync_script():
    """src/<脚本>.orig → src/<脚本>.py。返回是否有改动。"""
    data = SCRIPT_ORIG.read_bytes()
    if SCRIPT_PY.exists() and SCRIPT_PY.read_bytes() == data:
        return False
    SCRIPT_PY.write_bytes(data)
    shutil.copymode(str(SCRIPT_ORIG), str(SCRIPT_PY))
    return True


def missing_files():
    return [rel for rel in PACKAGE_FILES if not (KIT / rel).is_file()]


def pack(output_dir):
    """按 EasyOps 导入器要求的结构打包。返回 (ZIP 路径, 缺失文件列表)；文件缺失时 ZIP 路径为 None。"""
    missing = missing_files()
    if missing:
        return None, missing
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_path = output_dir / PACKAGE_NAME
    tmp_path = zip_path.with_suffix(".zip.part")
    stamp = (1980, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(str(tmp_path), "w", zipfile.ZIP_DEFLATED) as archive:
        for folder in PACKAGE_DIRS:
            info = zipfile.ZipInfo(KIT_NAME + "/" + (folder + "/" if folder else ""), stamp)
            info.external_attr = (stat.S_IFDIR | 0o755) << 16
            info.create_system = 3
            archive.writestr(info, b"")
        for rel in PACKAGE_FILES:
            info = zipfile.ZipInfo(KIT_NAME + "/" + rel, stamp)
            info.external_attr = 0o664 << 16
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, (KIT / rel).read_bytes())
    os.replace(str(tmp_path), str(zip_path))
    (output_dir / (zip_path.name + ".sha256")).write_text(
        "%s  %s\n" % (sha256_of(zip_path), zip_path.name), encoding="utf-8")
    return zip_path, []


def run_validator(target, cwd):
    """跑校验器一次。返回 (退出码, 完整输出)。校验器解压 ZIP 时会在当前目录建临时目录，所以指定 cwd。"""
    result = subprocess.run([sys.executable, str(VALIDATOR), str(target)], cwd=str(cwd),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    return result.returncode, (result.stdout + result.stderr).strip()


def validate(target, cwd):
    """校验目录或 ZIP。返回 (是否通过, 输出文本)。校验器遇到第一个错误就停；本脚本不放行任何问题。"""
    code, text = run_validator(target, cwd)
    return code == 0, text


def hub_status():
    """Hub 成品的状态说明。返回 (文本, 是否有问题)。"""
    hub_zip = HUB_DIR / PACKAGE_NAME
    if not hub_zip.exists():
        return "Hub 里还没有 %s" % PACKAGE_NAME, True
    scratch = REPO_ROOT / "tmp" / "svc-monitoring-check"
    fresh, missing = pack(scratch)
    if fresh is None:
        return "开发目录缺文件，无法重新打包比对：%s" % missing, True
    same = sha256_of(fresh) == sha256_of(hub_zip)
    text = "Hub 成品 %s 与重新打包的结果%s（%s）" % (hub_zip.name, "逐字节一致" if same else "不一致，需要重新 --install",
                                                  sha256_of(hub_zip))
    note = "配套模板 %s %s" % (TEMPLATE_NAME, "在" if (HUB_DIR / TEMPLATE_NAME).exists() else "不在 Hub 里")
    shutil.rmtree(str(scratch), ignore_errors=True)
    return text + "；" + note, not same


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="build_svc_monitor_kit.py",
        description="构建「SVC监控套件」%s：同步 .py → 校验开发目录 → 打包 → 校验 ZIP →（可选）安装到 Hub。" % VERSION,
        epilog=(
            "示例:\n"
            "  python3 build_svc_monitor_kit.py             # 同步、校验、打包，产物在 tmp/svc-monitoring-build/\n"
            "  python3 build_svc_monitor_kit.py --install   # 另把 ZIP 复制到 hub/monitor-kits/\n"
            "  python3 build_svc_monitor_kit.py --check     # 只校验，不写文件\n"
            "\n"
            "退出码: 0 成功; 1 校验失败/文件缺失/Hub 成品与重新打包结果不一致; 2 参数错误\n"
            "安全: 只读开发目录和 Hub；写开发目录里的 .py、输出目录，--install 时写 hub/monitor-kits/；不连接任何环境"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT),
                        help="ZIP 与 .sha256 的输出目录（默认：仓库 tmp/svc-monitoring-build）")
    parser.add_argument("--install", action="store_true", help="打包后把 ZIP 复制到 hub/monitor-kits/（默认：不复制）")
    parser.add_argument("--check", action="store_true", help="只校验开发目录和 Hub 成品，不改动开发目录和 Hub（默认：否）")
    parser.add_argument("--sync-only", action="store_true", help="只把 .orig 同步成 .py，不打包（默认：否）")
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    args = parser.parse_args(argv)

    if args.check:
        # 目录校验不解压；产物目录（不入库的 tmp/）只是用来放校验器可能产生的临时文件，不碰开发目录
        Path(DEFAULT_OUTPUT).mkdir(parents=True, exist_ok=True)
        ok, text = validate(KIT, Path(DEFAULT_OUTPUT))
        print(text)
        note, problem = hub_status()
        print(note)
        return 0 if ok and not problem else 1

    missing = missing_files()
    if missing or not SCRIPT_ORIG.is_file():
        # .py 可以由 .orig 同步出来，不要求事先存在；其余文件必须齐全
        required = [rel for rel in missing if rel != "src/%s.py" % SCRIPT_NAME]
        if required or not SCRIPT_ORIG.is_file():
            print("缺少文件:\n  " + "\n  ".join(required + ([] if SCRIPT_ORIG.is_file() else [str(SCRIPT_ORIG)])),
                  file=sys.stderr)
            return 1
    print("源码: %s → %s %s" % (SCRIPT_ORIG.name, SCRIPT_PY.name,
                                "（有改动，已同步）" if sync_script() else "（已一致）"))
    if args.sync_only:
        return 0

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    ok, text = validate(KIT, output_dir)
    print("开发目录校验: " + text)
    if not ok:
        return 1

    zip_path, missing = pack(output_dir)
    if zip_path is None:
        print("缺少文件，未打包:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 1
    print("产物: %s  %s  (%d bytes)" % (sha256_of(zip_path), zip_path, zip_path.stat().st_size))
    ok, text = validate(zip_path, output_dir)
    print("ZIP 校验: " + text)
    if not ok:
        return 1

    if args.install:
        target = HUB_DIR / zip_path.name
        if not HUB_DIR.is_dir():
            print("Hub 目录不存在: %s" % HUB_DIR, file=sys.stderr)
            return 1
        shutil.copyfile(str(zip_path), str(target))        # 复制构建产物，不在这里重新打包
        shutil.copymode(str(zip_path), str(target))
        same = sha256_of(target) == sha256_of(zip_path)
        print("Hub: %s  %s" % (target, "（与构建产物逐字节一致）" if same else "（与构建产物不一致！）"))
        if not same:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
