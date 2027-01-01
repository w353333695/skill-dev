#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建「SVC监控套件」1.0.15（源码同步 → 告警条件积木 → 校验 → 打包 → 校验 ZIP → 安装到 Hub）。

做什么（全部幂等，可重复执行）：
  1. 源码同步：src/SVC监控.orig → src/SVC监控.py（两者必须逐字节一致；
     脚本自己从 EASYOPS_COLLECTOR_* 环境变量读参数，不靠平台注入，所以 .py 就是 .orig 的副本）；
  2. 告警条件积木：条件只在本脚本定义一次（ALERT_CONDITIONS 的 11 条，逐字段照抄自套件原有的包内规则）。构建时经 development/scripts/alert_pieces.py 写到
     hub/alert-policy/conditions/告警条件_SVC监控套件.txt（内容相同不写盘）；写出前由 scripts/alert_best_practice.py 按最佳实践整形：
     按值比较的条件按问题类型（可用性 / 状态 / 资源使用率 / 性能与容量 / 硬件状态 / 变更 / 日志与错误）各成一段「或」积木，
等级只用 warning / critical，触发与解除按类型统一，每段带事件信息、解除信息模板和处理建议；
     哪个指标进哪一段、比较器与阈值怎么调整，登记在 alert_best_practice.KIT_DESIGN。
     套件包里不再放 alertRule，也不再配套告警规则模板；
     每一条条件都必须引用套件定义的指标（validate_monitor_kit.py 会拦住引用未定义指标的条件；1.0.13 及以前放过
     12 条引用了套件没有的指标的存量条件，1.0.15 把它们清掉了）；
  3. 校验开发目录：对 monitor-kits/svc-monitoring 跑 validate_monitor_kit.py；
  4. 打包：监控套件_SVC监控_1.0.15.zip 及 .sha256
     （ZIP 单根目录且与套件同名、目录条目先于文件、目录 0755 / 文件 0664、固定时间戳 1980-01-01，
     同一份源码重复打包得到的字节相同）；
  5. 校验 ZIP：再跑一次 validate_monitor_kit.py（它会解压后按目录规则校验）；
  6. --install：把 ZIP 复制到 hub/monitor-kits/（字节与构建产物一致，不重新打包）。

指标定义（origin_metric.json / alias_metric.json / metric_set.json）、plugin.yaml、readme 是
开发目录里的静态文件，不由本脚本生成；改了它们直接重新打包即可。

进包文件是显式清单 PACKAGE_FILES：开发目录里的缓存、临时文件不会被打进包。
文件清单与 1.0.11 相同，去掉 alertRule/SVC监控套件.json；1.0.15 起也不再带 STORAGE@ONEMODEL.json——存储设备是平台已有的模型，导入时会被包里的定义改名成「SVC存储设备」并去掉保护。

用法：
  python3 build_svc_monitor_kit.py                      # 1~5 全做，产物输出到仓库 tmp/svc-monitoring-build/
  python3 build_svc_monitor_kit.py --output-dir <目录>  # 指定产物目录
  python3 build_svc_monitor_kit.py --install            # 1~6 全做，ZIP 复制到 hub/monitor-kits/
  python3 build_svc_monitor_kit.py --check              # 只校验（开发目录 + Hub 成品 + 积木文件），不改动开发目录和 Hub
  python3 build_svc_monitor_kit.py --sync-only          # 只做 1（同步 .py），不打包

退出码：0 成功；1 校验失败、文件缺失或 Hub 成品与重新打包的结果不一致；2 参数错误。
不连接任何环境；只写开发目录（.py）、输出目录和积木文件，--install 时另写 hub/monitor-kits/。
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

sys.path.insert(0, str(Path(__file__).resolve().parent))      # 让构建脚本能 import 同目录的 alert_pieces、alert_status_and
import alert_pieces  # noqa: E402
import alert_status_and  # noqa: E402

BASE_DIR = Path(__file__).resolve().parents[1]          # .../platforms/easyops/development
REPO_ROOT = BASE_DIR.parents[4]
KIT = BASE_DIR / "monitor-kits/svc-monitoring"
VALIDATOR = BASE_DIR / "scripts/validate_monitor_kit.py"
HUB_DIR = BASE_DIR.parent / "hub" / "monitor-kits"
KIT_NAME = "SVC监控套件"                                 # 套件名 = ZIP 根目录 = plugin.yaml 的 name，不能改（改了平台会当成新套件）
VERSION = "1.0.15"
OBJECT_ID = "STORAGE@ONEMODEL"
SOURCE = "build_svc_monitor_kit.py"
PACKAGE_NAME = "监控套件_SVC监控_%s.zip" % VERSION      # Hub 命名规范：{类别}_{名称}_{版本}.{扩展名}
DEFAULT_OUTPUT = REPO_ROOT / "tmp" / "svc-monitoring-build"
SCRIPT_NAME = "SVC监控"                               # 采集脚本的基名（plugin.yaml 的 scriptPath: src/SVC监控.py）
SCRIPT_ORIG = KIT / "src" / (SCRIPT_NAME + ".orig")
SCRIPT_PY = KIT / "src" / (SCRIPT_NAME + ".py")
# 告警条件积木：hub/alert-policy/conditions/告警条件_SVC监控套件.txt，一段
PIECE_NAME = "SVC监控套件-常规阈值"
PIECE_NOTES = [
    u"告警策略积木：%s（%s）" % (KIT_NAME, OBJECT_ID),
    u"来源：套件「%s」%s；由 development/scripts/%s 生成，不要手改——改条件请改构建脚本后重新构建。" % (KIT_NAME, VERSION, SOURCE),
    u"导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。",
    u"组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。",
    u"字段与写法：formats/alert-kit/alert-policy-pieces.yaml",
]
PIECE_DESCRIPTION = "SVC存储设备通用告警规则"          # 原模板 M 列的策略描述，原文照抄（原策略名也是这个）
# 进包文件（显式清单，与 1.0.11 相同，去掉 alertRule）。缓存、临时文件不会被打进包
PACKAGE_FILES = (
    "plugin.yaml", "package.conf.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json",
    "readme",
    "src/%s.py" % SCRIPT_NAME, "src/%s.orig" % SCRIPT_NAME,
)
# 目录条目，先于全部文件写入。空字符串表示根目录
PACKAGE_DIRS = ("", "src")


# ---------------------------------------------------------------------------
# 告警条件（单一事实源）：11 条，逐字段照抄自套件原有的包内规则 alertRule/SVC监控套件.json（1.0.14 清掉 12 条引用了
# 套件没有的指标的条件之后剩下的）。规则 JSON 随包内 alertRule 一起去掉后，这些条件搬成本常量。
# 每项：(指标, 比较方式, 级别阈值列表, 命中个数, 恢复个数, 判断窗口)
# ---------------------------------------------------------------------------
ALERT_RULES = (
    ("m_svc_status", "smaller_than", (("warning", 1), ("critical", 1)), 3, 3, 3),
    ("m_svc_node_status", "smaller_than", (("warning", 1), ("critical", 1)), 3, 3, 3),
    ("m_svc_pool_status", "smaller_than", (("warning", 1), ("critical", 1)), 3, 3, 3),
    ("m_svc_fc_port_status", "smaller_than", (("warning", 1), ("critical", 1)), 3, 3, 3),
    ("m_svc_cpu_pct", "bigger_than", (("warning", 85), ("critical", 95)), 3, 3, 3),
    ("m_svc_node_cpu_pct", "bigger_than", (("warning", 85), ("critical", 95)), 3, 3, 3),
    ("m_svc_pool_overalloc", "bigger_than", (("warning", 100), ("critical", 150)), 3, 3, 3),
    ("m_svc_read_latency", "bigger_than", (("warning", 15), ("critical", 30)), 3, 3, 3),
    ("m_svc_write_latency", "bigger_than", (("warning", 15), ("critical", 30)), 3, 3, 3),
    ("m_svc_alerts_critical", "bigger_than", (("critical", 0),), 1, 3, 3),
    ("m_svc_alerts_warning", "bigger_than", (("warning", 10), ("critical", 30)), 3, 3, 3),
)


def alert_conditions():
    """套件导入器格式（平台 ALERT_CONDITION_STRATEGY 同形）的条件列表。"""
    return [{
        "alertCount": count, "alertDims": None, "mode": "static", "recoverCount": recover, "type": ctype,
        "detectWindow": window, "metricName": metric,
        "comparators": [{"level": level, "threshold": value, "displayThreshold": value, "tolerance": 0, "type": ctype}
                        for level, value in levels],
    } for metric, ctype, levels, count, recover, window in ALERT_RULES]


def condition_strategy():
    """告警条件积木对应的条件策略（关系为或）。生效时间全周全天、告警收敛 60 分钟、不升级——与套件原有规则一致。"""
    return {
        "name": PIECE_NAME, "objectId": OBJECT_ID, "conditionType": "metricThreshold", "conditionsOperator": "or",
        "alertInterval": alert_status_and.ALERT_INTERVAL,
        "effectiveTime": json.loads(json.dumps(alert_status_and.EFFECTIVE_TIME)),
        "eventFilterQuery": json.loads(json.dumps(alert_status_and.EVENT_FILTER)),
        "upgradeCondition": {"enable": False},
        "description": PIECE_DESCRIPTION,
        "multiConditions": alert_conditions(),
    }


def write_alert_pieces():
    """写出积木文件 hub/alert-policy/conditions/告警条件_SVC监控套件.txt（整体重写，内容相同不写盘）。返回 (路径, 是否改动)。"""
    piece = alert_pieces.condition_piece(condition_strategy(), kit=KIT_NAME, kit_version=VERSION, name=PIECE_NAME, source=SOURCE)
    return alert_pieces.write_pieces("condition", KIT_NAME, [piece], PIECE_NOTES)


def piece_path():
    return alert_pieces.piece_path("condition", KIT_NAME)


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
    shutil.rmtree(str(scratch), ignore_errors=True)
    return text, not same


def piece_status():
    """积木文件的状态说明。返回 (文本, 是否有问题)。"""
    path = piece_path()
    if not path.is_file():
        return u"缺少积木文件 %s（先运行构建脚本）" % path, True
    problems, warnings = alert_pieces.check([path])
    for warning in warnings:
        print(u"提醒：%s" % warning)
    for problem in problems:
        print(u"✗ %s" % problem)
    return ((u"✓ " if not problems else u"✗ ") + u"积木 %s（%d 段）" % (path, len(alert_pieces.read_pieces(path)))), bool(problems)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="build_svc_monitor_kit.py",
        description=u"构建「SVC监控套件」%s：同步 .py → 告警条件积木 → 校验开发目录 → 打包 → 校验 ZIP →（可选）安装到 Hub。" % VERSION,
        epilog=(
            u"示例:\n"
            u"  python3 build_svc_monitor_kit.py             # 同步、积木、校验、打包，产物在 tmp/svc-monitoring-build/\n"
            u"  python3 build_svc_monitor_kit.py --install   # 另把 ZIP 复制到 hub/monitor-kits/\n"
            u"  python3 build_svc_monitor_kit.py --check     # 只校验（开发目录、Hub 成品、积木文件），不写文件\n"
            u"\n"
            u"产物: %s 与 .sha256；告警条件积木 hub/alert-policy/conditions/告警条件_SVC监控套件.txt（写出前按最佳实践整形）；套件包里不带 alertRule\n"
            u"退出码: 0 成功; 1 校验失败/文件缺失/Hub 成品与重新打包结果不一致/积木有问题; 2 参数错误\n"
            u"安全: 不连接任何环境；写开发目录里的 .py、输出目录、积木文件，--install 时写 hub/monitor-kits/" % (PACKAGE_NAME,)
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT),
                        help=u"ZIP 与 .sha256 的输出目录（默认：仓库 tmp/svc-monitoring-build）")
    parser.add_argument("--install", action="store_true", help=u"打包后把 ZIP 复制到 hub/monitor-kits/（默认：不复制）")
    parser.add_argument("--check", action="store_true", help=u"只校验开发目录、Hub 成品和积木文件，不改动开发目录和 Hub（默认：否）")
    parser.add_argument("--sync-only", action="store_true", help=u"只把 .orig 同步成 .py，不打包（默认：否）")
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    args = parser.parse_args(argv)

    if args.check:
        # 目录校验不解压；产物目录（不入库的 tmp/）只是用来放校验器可能产生的临时文件，不碰开发目录
        Path(DEFAULT_OUTPUT).mkdir(parents=True, exist_ok=True)
        ok, text = validate(KIT, Path(DEFAULT_OUTPUT))
        print(text)
        note, problem = hub_status()
        print(note)
        note, pieces_problem = piece_status()
        print(note)
        return 0 if ok and not problem and not pieces_problem else 1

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

    pieces_path, changed = write_alert_pieces()
    print(u"告警: 积木 %s（%s）" % (pieces_path, u"已更新" if changed else u"内容未变"))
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
