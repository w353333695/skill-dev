#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把监控套件里别名指标的维度显示名改成中文（对照表在同目录的 dim_display_names.py）。

五个子命令，都只读写本地文件，不连接任何环境：

  check <套件目录或 zip>...
        列出维度显示名不是中文的指标（以及显示名为空或是未登记英文的指标）。目录读其中的 alias_metric.json；
        zip 读包内一层目录下的 alias_metric.json。有漏翻的退出码 1。打包前跑一次。

  apply <套件目录>... [--check]
        改写开发目录里 alias_metric.json 的 dims[].dimDisplayName，幂等。只替换这个值，文件其余字节不变
        （紧凑单行、缩进、键顺序都保持原样）。表里没登记的维度名会报出来并拒绝写盘——先到 dim_display_names.py 登记。
        --check 只列出会改什么，不写文件。

  set-version <套件目录或 plugin.yaml> --version <新版本>
        把开发目录里 plugin.yaml 的版本号改成新版本（幂等），和 rezip 出来的成品保持同一个版本。

  rezip <旧 zip> --version <新版本> [--output <新 zip 路径>]
        给没有构建脚本、只在 hub 里维护的套件用：在成品包上原位改写——只动 alias_metric.json 的维度显示名和
        plugin.yaml 的版本号，其余条目的内容、顺序、权限、时间戳逐项照搬。新 zip 默认写在旧 zip 旁边，文件名里的
        旧版本号换成新版本号；文件名里找不到旧版本号时必须给 --output。
  repack <旧 zip> --source <开发目录> --version <新版本> [--output <新 zip 路径>]
        按旧成品包的条目（顺序、时间戳、权限、压缩方式不变），内容取自开发目录，重新装一个包。给「源码目录维护着一份、
        版本号还写在采集脚本或 package.conf.yaml 里」的静态套件用：先在开发目录里 apply、把各处版本号改好，再 repack。
        开发目录的 alias_metric.json 里不能还有非中文的维度显示名，plugin.yaml 的版本必须等于 --version；
        开发目录里旧包没有的文件不会装进去（会列出来）。

为什么维度显示名要用中文、为什么对照表只有一份：见 dim_display_names.py 的模块说明。

用法示例：
  python3 translate_dim_display_names.py check ../../hub/monitor-kits/监控套件_路由器监控_1.4.6.zip
  python3 translate_dim_display_names.py apply ../monitor-kits/storage-snmp-monitoring --check
  python3 translate_dim_display_names.py apply ../monitor-kits/storage-snmp-monitoring
  python3 translate_dim_display_names.py set-version ../monitor-kits/storage-snmp-monitoring --version 0.1.11
  python3 translate_dim_display_names.py rezip ../../hub/monitor-kits/存储设备SNMP监控套件_0.1.10.zip \\
      --version 0.1.11 --output ../../hub/monitor-kits/监控套件_存储设备SNMP监控_0.1.11.zip
  python3 translate_dim_display_names.py repack ../../hub/monitor-kits/监控套件_主机部署实例监控_0.1.23.zip --source ../monitor-kits/host-deploy-instance-monitoring --version 0.1.24

退出码：0 成功（check 表示没有漏翻；apply / set-version 对已是目标内容的文件也是 0）；
        1 有漏翻、有未登记的维度名、输出文件已存在或参数不对；
        2 文件不存在、zip 结构不对、内容无法安全改写、开发目录缺旧包里的文件。
查工具自身的版本：python3 translate_dim_display_names.py --version（放在子命令之前；rezip 的 --version 是套件的新版本号）。
"""
import argparse
import json
import os
import re
import sys
import zipfile
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dim_display_names  # noqa: E402

ALIAS_FILE = "alias_metric.json"
PLUGIN_FILE = "plugin.yaml"
VERSION_LINE = re.compile(r"""(?m)^(version:[ \t]*)(?P<quote>["']?)([^"' \t]+)(?P=quote)[ \t]*$""")
# 指标显示名里允许保留英文的专有名词（validate_monitor_kit.py 里登记的是同一份）
PROPER_NOUNS = {"Domain ID"}
DIM_OBJECT = re.compile(r"\{[^{}]*\}")                       # 不含嵌套花括号的对象：dims 里的一个维度定义
DISPLAY_VALUE = re.compile(r'("dimDisplayName"\s*:\s*)("(?:[^"\\]|\\.)*"|null)')
JSON_STRING = r'"(?:[^"\\]|\\.)*"'


class ToolError(Exception):
    pass


# ---------------------------------------------------------------- 读 alias_metric.json

def load_alias(data, label):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=OrderedDict)
    except ValueError as exc:
        raise ToolError("%s 不是合法 JSON：%s" % (label, exc))


def string_value(obj, key):
    """从一段维度定义的原文里取某个字符串键的值；没有这个键返回 None。"""
    match = re.search(r'"%s"\s*:\s*(%s)' % (key, JSON_STRING), obj)
    return json.loads(match.group(1)) if match else None


def expected_copy(aliases):
    """解析结果深拷贝一份，把维度显示名换成对照表里的中文——用来校验文本替换的结果。"""
    clone = json.loads(json.dumps(aliases), object_pairs_hook=OrderedDict)
    for alias in clone:
        for dim in alias.get("dims") or []:
            dim["dimDisplayName"] = dim_display_names.DIM_DISPLAY_NAMES[dim_display_names.dim_key(dim)]
    return clone


def translate_bytes(data, label):
    """改写一份 alias_metric.json：只把 dims[].dimDisplayName 的值换成中文，其余字节原样保留（不重新序列化，
    所以紧凑单行、缩进 0/2/4、不同的键顺序都不受影响）。返回 (新内容, 改了几处)。

    没登记的维度名、维度定义里没有 dimDisplayName 键、文本替换的结果与按解析结果算出来的不一致，都抛 ToolError。
    """
    aliases = load_alias(data, label)
    if not isinstance(aliases, list):
        raise ToolError("%s 顶层不是数组" % label)
    changed, unknown = 0, {}
    for alias in aliases:
        if not isinstance(alias, dict):
            continue
        for dim in alias.get("dims") or []:
            if not isinstance(dim, dict):
                continue
            key = dim_display_names.dim_key(dim)
            display = dim_display_names.DIM_DISPLAY_NAMES.get(key)
            if display is None:
                unknown.setdefault(key, []).append(alias.get("name"))
                continue
            if "dimDisplayName" not in dim:
                raise ToolError("%s 里指标 %s 的维度 %s 没有 dimDisplayName 键；本工具只替换已有的值，不插入键" % (
                    label, alias.get("name"), key))
            if dim.get("dimDisplayName") != display:
                changed += 1
    if unknown:
        raise ToolError("%s 里有对照表没登记的维度名：%s（先到 scripts/dim_display_names.py 登记）" % (
            label, ", ".join("%s（%s）" % (name, users[0]) for name, users in sorted(unknown.items()))))

    replaced = [0]

    def fix(match):
        obj = match.group(0)
        if '"dimDisplayName"' not in obj:
            return obj
        dim = {"dimName": string_value(obj, "dimName"), "originDimName": string_value(obj, "originDimName")}
        display = dim_display_names.DIM_DISPLAY_NAMES.get(dim_display_names.dim_key(dim))
        if display is None:                       # 解析阶段已经确认都登记了；到这里说明原文和解析结果对不上
            raise ToolError("%s：在原文里定位维度 %s 失败" % (label, dim))
        value = DISPLAY_VALUE.search(obj)
        if value is None:
            raise ToolError("%s：在原文里定位维度 %s 的 dimDisplayName 失败" % (label, dim))
        if json.loads(value.group(2)) == display:
            return obj

        def swap(value_match):
            replaced[0] += 1
            return value_match.group(1) + json.dumps(display, ensure_ascii=False)

        return DISPLAY_VALUE.sub(swap, obj, count=1)

    new_data = DIM_OBJECT.sub(fix, data.decode("utf-8")).encode("utf-8")
    if replaced[0] != changed:
        raise ToolError("%s：原文里替换了 %d 处，按解析结果应当改 %d 处，没有写文件" % (label, replaced[0], changed))
    if load_alias(new_data, label + "（替换后）") != expected_copy(aliases):
        raise ToolError("%s：替换后的内容与预期不一致，没有写文件" % label)
    return new_data, changed


# ---------------------------------------------------------------- check

def missing_in(data, label):
    """返回 [(指标名, 维度名, 现显示名)]：维度显示名不是中文；或指标自己的显示名是空 / 未登记的英文。"""
    rows = []
    for alias in load_alias(data, label):
        if not isinstance(alias, dict):
            continue
        name = alias.get("name")
        display = alias.get("displayName")
        if not dim_display_names.has_chinese(display) and display not in PROPER_NOUNS:
            rows.append((name, "(指标显示名)", display))
        rows.extend((name, dim, current)
                    for dim, current in dim_display_names.missing_display_names(alias.get("dims") or []))
    return rows


def alias_bytes_of(target):
    """套件目录或 zip → (alias_metric.json 的内容, 标签)。"""
    target = Path(target)
    if target.is_dir():
        path = target / ALIAS_FILE
        if not path.is_file():
            raise ToolError("%s 里没有 %s" % (target, ALIAS_FILE))
        return path.read_bytes(), str(path)
    if target.is_file():
        with zipfile.ZipFile(str(target)) as archive:
            names = [n for n in archive.namelist() if n.count("/") == 1 and n.endswith("/" + ALIAS_FILE)]
            if len(names) != 1:
                raise ToolError("%s 里一层目录下的 %s 不是恰好一个：%s" % (target.name, ALIAS_FILE, names))
            return archive.read(names[0]), "%s!%s" % (target.name, names[0])
    raise ToolError("找不到 %s" % target)


def cmd_check(args):
    bad = 0
    for target in args.targets:
        try:
            data, label = alias_bytes_of(target)
            rows = missing_in(data, label)
        except (ToolError, zipfile.BadZipFile) as exc:
            print("无法检查  %s" % exc, file=sys.stderr)
            bad += 1
            continue
        if not rows:
            print("都是中文  %s" % target)
            continue
        bad += 1
        print("有漏翻    %s（%d 处）" % (target, len(rows)))
        for metric, dim, current in rows:
            print("    %-34s %-30s 现在是 %r" % (metric, dim, current))
    return 1 if bad else 0


# ---------------------------------------------------------------- apply / set-version

def cmd_apply(args):
    failed = 0
    for target in args.targets:
        path = Path(target) / ALIAS_FILE
        if not path.is_file():
            print("找不到 %s" % path, file=sys.stderr)
            failed += 1
            continue
        try:
            new, changed = translate_bytes(path.read_bytes(), str(path))
        except ToolError as exc:
            print("没有改动  %s" % exc, file=sys.stderr)
            failed += 1
            continue
        if not changed:
            print("已是中文  %s" % path)
        elif args.check:
            print("将改 %d 处（--check，没有写文件）  %s" % (changed, path))
        else:
            path.write_bytes(new)
            print("已改 %d 处  %s" % (changed, path))
    return 1 if failed else 0


def bump_version(data, new_version, label):
    """plugin.yaml 的内容 → (改了版本号的内容, 旧版本号)。只换版本号，保留原来带不带引号的写法；
    version 行不是恰好一行时抛 ToolError。"""
    text = data.decode("utf-8")
    matches = list(VERSION_LINE.finditer(text))
    if len(matches) != 1:
        raise ToolError("%s 里的 version 行不是恰好一行：%s" % (label, [match.group(0) for match in matches]))
    match = matches[0]
    if match.group(3) == new_version:
        raise ToolError("%s 的版本已经是 %s" % (label, new_version))
    quote = match.group(2)
    head = text[:match.start()] + match.group(1) + quote + new_version + quote
    return (head + text[match.end():]).encode("utf-8"), match.group(3)


def cmd_set_version(args):
    target = Path(args.target)
    path = target if target.is_file() else target / PLUGIN_FILE
    if not path.is_file():
        raise ToolError("找不到 %s" % path)
    old = path.read_bytes()
    try:
        new, old_version = bump_version(old, args.version, str(path))
    except ToolError as exc:
        print("无变化    %s" % exc)
        return 0
    path.write_bytes(new)
    print("已改版本  %s  %s → %s" % (path, old_version, args.version))
    return 0


# ---------------------------------------------------------------- rezip

def write_zip_like(source, infos, payload, output):
    """按 infos 的顺序、时间戳、权限、压缩方式写一个新 zip；payload 是 {条目名: 新内容}，没有的条目内容照搬。"""
    output = Path(output)
    if output.exists():
        raise ToolError("输出文件已存在：%s（先确认它是什么，再决定是否覆盖）" % output)
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(output.name + ".part")
    with zipfile.ZipFile(str(partial), "w") as target:
        target.comment = source.comment
        for info in infos:
            clone = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            clone.external_attr = info.external_attr
            clone.create_system = info.create_system
            clone.compress_type = info.compress_type
            clone.extra = info.extra
            clone.comment = info.comment
            clone.internal_attr = info.internal_attr
            target.writestr(clone, payload.get(info.filename, b"" if info.is_dir() else source.read(info.filename)))
    os.replace(str(partial), str(output))


def top_level(infos, label):
    """一层目录下的 alias_metric.json、plugin.yaml 的条目名。不是各一个就抛 ToolError。"""
    at_top = [info.filename for info in infos if info.filename.count("/") == 1]
    alias = [n for n in at_top if n.endswith("/" + ALIAS_FILE)]
    plugin = [n for n in at_top if n.endswith("/" + PLUGIN_FILE)]
    if len(alias) != 1 or len(plugin) != 1:
        raise ToolError("%s 的一层目录下 alias_metric.json / plugin.yaml 不是各一个：%s %s" % (label, alias, plugin))
    return alias[0], plugin[0]


def output_path(old, old_version, new_version, given):
    """新 zip 放哪：给了就用给的；否则放在旧 zip 旁边，文件名里的旧版本号换成新版本号。"""
    output = Path(given) if given else old.with_name(old.name.replace(old_version, new_version))
    if output.resolve() == old.resolve():
        raise ToolError("输出路径和旧包相同：%s（用 --output 指定新文件）" % output)
    return output


def cmd_rezip(args):
    old = Path(args.zip)
    if not old.is_file():
        raise ToolError("找不到 %s" % old)
    with zipfile.ZipFile(str(old)) as source:
        infos = source.infolist()
        alias, plugin = top_level(infos, old.name)
        label = "%s!%s" % (old.name, alias)
        new_alias, changed = translate_bytes(source.read(alias), label)
        if not changed:
            raise ToolError("%s 的维度显示名已经都是中文（源码目录也维护着一份的套件，改用 repack）" % old.name)
        new_plugin, old_version = bump_version(source.read(plugin), args.version, "%s!%s" % (old.name, plugin))
        output = output_path(old, old_version, args.version, args.output)
        write_zip_like(source, infos, {alias: new_alias, plugin: new_plugin}, output)
    print("已生成 %s" % output)
    print("  版本 %s → %s；维度显示名改了 %d 处；其余 %d 个条目原样照搬" % (old_version, args.version, changed, len(infos) - 2))
    return 0


def cmd_repack(args):
    """按旧成品包的条目（顺序、时间戳、权限、压缩方式不变），内容取自开发目录，重新装一个包。"""
    old, source_dir = Path(args.zip), Path(args.source)
    if not old.is_file():
        raise ToolError("找不到 %s" % old)
    if not source_dir.is_dir():
        raise ToolError("找不到开发目录 %s" % source_dir)
    with zipfile.ZipFile(str(old)) as source:
        infos = source.infolist()
        roots = sorted({info.filename.split("/", 1)[0] for info in infos if "/" in info.filename})
        if len(roots) != 1:
            raise ToolError("%s 的顶层目录不止一个：%s" % (old.name, roots))
        prefix = roots[0] + "/"
        payload = {}
        for info in infos:
            if info.is_dir():
                continue
            path = source_dir / info.filename[len(prefix):]
            if not path.is_file():
                raise ToolError("开发目录里没有旧包里的这个文件：%s" % path)
            payload[info.filename] = path.read_bytes()
        alias, plugin = top_level(infos, old.name)
        rows = missing_in(payload[alias], "%s!%s" % (source_dir.name, alias))
        if rows:
            raise ToolError("开发目录里的维度显示名还不都是中文（先跑 apply）：%s" % ", ".join(
                "%s.%s" % (metric, dim) for metric, dim, _ in rows[:6]))
        versions = VERSION_LINE.findall(payload[plugin].decode("utf-8"))
        old_versions = VERSION_LINE.findall(source.read(plugin).decode("utf-8"))
        if versions != [args.version]:
            raise ToolError("开发目录 plugin.yaml 的版本是 %s，不是 %s（先跑 set-version）" % (versions, args.version))
        changed = [name for name, data in sorted(payload.items()) if data != source.read(name)]
        output = output_path(old, old_versions[0] if len(old_versions) == 1 else None, args.version, args.output)
        write_zip_like(source, infos, payload, output)
    packed = set(payload)
    extra = sorted(p.relative_to(source_dir).as_posix() for p in source_dir.rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts and prefix + p.relative_to(source_dir).as_posix() not in packed)
    print("已生成 %s" % output)
    print("  共 %d 个文件取自 %s；其中 %d 个和旧包不同：%s" % (len(payload), source_dir.name, len(changed), ", ".join(
        name[len(prefix):] for name in changed)))
    if extra:
        print("  开发目录里有、旧包里没有、所以没有装进去的文件：%s" % ", ".join(extra))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="translate_dim_display_names.py",
        description="把监控套件别名指标的维度显示名改成中文（对照表：dim_display_names.py）。"
                    "check 查漏、apply 改开发目录、set-version 改开发目录的版本号、rezip 原位改写成品包。、repack 按旧包的结构从开发目录重新装包。",
        epilog=(
            "示例:\n"
            "  python3 translate_dim_display_names.py check ../../hub/monitor-kits/监控套件_路由器监控_1.4.6.zip\n"
            "  python3 translate_dim_display_names.py apply ../monitor-kits/storage-snmp-monitoring --check\n"
            "  python3 translate_dim_display_names.py apply ../monitor-kits/storage-snmp-monitoring\n"
            "  python3 translate_dim_display_names.py set-version ../monitor-kits/storage-snmp-monitoring --version 0.1.11\n"
            "  python3 translate_dim_display_names.py rezip <旧.zip> --version 0.1.11 --output <新.zip>\n"
            "  python3 translate_dim_display_names.py repack <旧.zip> --source <开发目录> --version <新版本>\n"
            "\n"
            "退出码: 0 成功（check 表示没有漏翻）; 1 有漏翻 / 有未登记的维度名 / 输出文件已存在 / 参数不对;\n"
            "        2 文件不存在、zip 结构不对、内容无法安全改写\n"
            "安全: 只读写本地文件；apply 改开发目录里的 alias_metric.json，rezip 另写一个新 zip、不覆盖已有文件；不连接任何环境"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version="%(prog)s 1.0.0",
                        help="工具自身的版本（放在子命令之前）")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="列出维度显示名不是中文的指标；有则退出码 1")
    check.add_argument("targets", nargs="+", help="套件开发目录或套件 zip")
    apply_parser = sub.add_parser("apply", help="把开发目录里 alias_metric.json 的维度显示名改成中文（幂等）")
    apply_parser.add_argument("targets", nargs="+", help="套件开发目录")
    apply_parser.add_argument("--check", action="store_true", help="只列出会改什么，不写文件（默认：写文件）")
    set_version = sub.add_parser("set-version", help="把开发目录里 plugin.yaml 的版本号改成新版本（幂等）")
    set_version.add_argument("target", help="套件开发目录，或 plugin.yaml 本身")
    set_version.add_argument("--version", required=True, help="新版本号")
    rezip = sub.add_parser("rezip", help="在成品包上原位改写：维度显示名 + plugin.yaml 版本号，其余条目照搬")
    rezip.add_argument("zip", help="旧套件 zip")
    rezip.add_argument("--version", required=True, help="新版本号（写进 plugin.yaml；默认也用来拼新文件名）")
    rezip.add_argument("--output", help="新 zip 路径（默认：旧 zip 旁边，文件名里的旧版本号换成新版本号）")
    repack = sub.add_parser("repack", help="按旧成品包的条目（顺序、权限不变），内容取自开发目录重新装包")
    repack.add_argument("zip", help="旧套件 zip")
    repack.add_argument("--source", required=True, help="套件开发目录（内容取自这里）")
    repack.add_argument("--version", required=True, help="新版本号（须与开发目录 plugin.yaml 的版本一致；也用来拼新文件名）")
    repack.add_argument("--output", help="新 zip 路径（默认：旧 zip 旁边，文件名里的旧版本号换成新版本号）")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            return cmd_check(args)
        if args.command == "apply":
            return cmd_apply(args)
        if args.command == "set-version":
            return cmd_set_version(args)
        if args.command == "repack":
            return cmd_repack(args)
        return cmd_rezip(args)
    except ToolError as exc:
        print("出错：%s" % exc, file=sys.stderr)
        return 1 if "没有登记" in str(exc) or "已存在" in str(exc) else 2


if __name__ == "__main__":
    sys.exit(main())
