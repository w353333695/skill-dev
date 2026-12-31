#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""监控套件的告警内容 → 告警策略积木文本（hub/alert-policy/ 下）。构建脚本与存量迁移脚本共用，测试也用它读回核对。

积木是什么、字段怎么写、导入后怎么组合，见 platforms/easyops/formats/alert-kit/alert-policy-pieces.yaml。
本模块只做三件事：把「套件导入器格式」的策略对象（套件包 alertRule/*.json 里的那一段）转成积木、写出文件、读回核对。
解析、校验、渲染都在导入工具里（hub/scripts/EasyOps开发脚本合集/tools/alert_policy_tool.py），这里不重复实现。

🔴告警条件积木写出前会统一按最佳实践整形（development/scripts/alert_best_practice.py，2026-12-31 起）：各构建脚本、
迁移脚本只提供「监控什么、阈值多少」（指标、比较器、阈值），分组、等级、触发与解除、事件与解除模板、处理建议都由整形决定——
一个套件有几个问题类型（可用性 / 资源使用率 / 性能与容量 …）就写出几段积木，调用时给的积木名不保留。
要调整某个指标进哪一组、改比较器或阈值，改 alert_best_practice.KIT_DESIGN，不要改生成的文件。

被构建脚本 import：
    import alert_pieces
    path = alert_pieces.write_pieces(u'condition', u'路由器监控', [
        alert_pieces.condition_piece(strategy, kit=u'路由器监控', kit_version=u'1.4.7'),
        ...], notes)
    # 同一个套件每次构建都整体重写这一个文件。传进来的条件会被按最佳实践整形（见上），文件里的段数、名称由整形决定；
    # notes 里要列各段时用 alert_pieces.condition_notes(…) 的结果，不要手写段名和条数。

命令行：
    python3 alert_pieces.py show <积木文件>            解析并打印文件里的积木清单（类型、名称、模型、条件数）
    python3 alert_pieces.py check [目录或文件 ...]      校验：每个文件都能被导入工具解析；同一模型下名称不重复
                                                        （不给路径 = 整个 hub/alert-policy）
    python3 alert_pieces.py list [目录]                 列出目录下全部积木（制表符分隔：文件、类型、名称、模型），
                                                        用来核对 Hub 索引里登记的文件与实际一致
    python3 alert_pieces.py table                      打印「模型 → 套件 → 积木文件 → 积木 → 怎么来的」清单
                                                        （hub/alert-policy/README.md 结尾那张表；改动积木后用它的输出整段替换）
    规则积木（rules/告警规则_<规则名>.txt）不由本模块的命令行生成：
        python3 alert_best_practice.py write-rules [--check]   按模型把 hub 里现有的告警条件、告警丰富组合成一条规则（见该脚本的 --help）
    -h, --help                                         显示本说明

退出码（check）：0 全部通过；1 有文件解析失败或名称重复；2 参数错误。
本模块不连接任何环境；只写调用方指定的文件。
"""
import argparse
import importlib.util
import json
import os
import sys
from collections import OrderedDict

HERE = os.path.dirname(os.path.abspath(__file__))                       # development/scripts
PLATFORMS_DIR = os.path.abspath(os.path.join(HERE, '..', '..'))          # platforms/easyops
TOOL_PATH = os.path.join(PLATFORMS_DIR, 'hub', 'scripts', u'EasyOps开发脚本合集', 'tools', 'alert_policy_tool.py')
PIECES_ROOT = os.path.join(PLATFORMS_DIR, 'hub', 'alert-policy')
# 积木类型 → 子目录 / 文件名前缀。告警条件、指标丰富按套件一个文件；监控目标、通知策略（含通知组）按模型一个文件；
# 告警规则一个规则一个文件（规则名全局唯一），由 alert_best_practice.py 的 write-rules 按模型生成，手写的规则积木也在这个目录。
SUBDIR = OrderedDict([(u'condition', u'conditions'), (u'enrich', u'enrich'), (u'target', u'targets'), (u'notify', u'notify'), (u'rule', u'rules')])
PREFIX = {u'condition': u'告警条件_', u'enrich': u'指标丰富_', u'target': u'监控目标_',
          u'notify': u'通知策略_', u'notify_group': u'通知策略_', u'rule': u'告警规则_'}
META_ORDER = ('kind', 'type', 'name', 'object_id', 'kit', 'kit_version', 'source', 'description')
_TOOL = [None]


class PieceFileError(Exception):
    u"""积木文件有问题：解析不了，或同一模型下名称重复。"""


def load_tool():
    u"""按路径加载导入工具的源码（只用它的解析、校验、渲染）。
    禁止写字节码：工具源码在 hub 里（分发物），默认的 import 会在它旁边留下 __pycache__ / .pyc。"""
    if _TOOL[0] is None:
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location('alert_policy_tool', TOOL_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _TOOL[0] = module
    return _TOOL[0]


def _text(value):
    return load_tool()._text(value)


def piece_path(kind, owner):
    u"""积木文件路径：kind 是 condition / enrich（owner = 套件名）、target / notify（owner = 模型 ID；通知组与通知策略放同一个文件）、
    rule（owner = 规则名）。资源信息丰富积木的文件名前缀是「资源信息丰富_」，由 alert_best_practice.write_enrich 自己拼，不走这里。"""
    owner = _text(owner).strip()
    if not owner:
        raise ValueError(u'积木文件的归属（套件名、模型 ID 或规则名）不能为空')
    if kind not in SUBDIR:
        raise ValueError(u'不认识的积木类型：%s（只能是 condition / enrich / target / notify / rule）' % _text(kind))
    return os.path.join(PIECES_ROOT, SUBDIR[kind], PREFIX[kind] + owner + u'.txt')


def order_piece(piece):
    u"""把键排成导入工具输出的顺序（kind / type / name / object_id / 套件标记 / 可选键 / 各类型字段）。"""
    tool = load_tool()
    kind = piece['kind']
    ordered = OrderedDict()
    for key in META_ORDER:
        if key in piece:
            ordered[key] = piece[key]
    for key in tool.OPTIONAL_KEYS[kind]:
        if key in piece and key not in ordered:
            ordered[key] = piece[key]
    fields = tool.RESOURCE_FIELDS if (kind == u'fill' and piece.get('type') == u'resource') else tool.FIELD_ORDER[kind]
    for key in list(fields) + [k for k in piece.keys() if k not in ordered and k not in tool.OFFLINE_KEYS]:
        if key in piece and key not in ordered:
            ordered[key] = piece[key]
    return ordered


def condition_piece(strategy, kit, kit_version, name=None, source=None, object_id=None):
    u"""套件包里的一组告警条件策略（套件导入器格式，与平台上存储的 ALERT_CONDITION_STRATEGY 同形）→ 告警条件积木。
    name 不给时沿用原策略名（不带套件名，不推荐：同一个模型有多个套件时在「绑定已有策略」里分不清）。
    object_id：老套件的规则把资源模型只写在规则上、策略里没有，这时把规则的 objectId 传进来。"""
    tool = load_tool()
    piece = tool.extract_piece(u'condition', strategy, {})
    piece[u'name'] = _text(name if name is not None else strategy.get(u'name')).strip()
    if not _text(piece[u'object_id']).strip() and object_id:
        piece[u'object_id'] = _text(object_id).strip()
    piece[u'kit'], piece[u'kit_version'] = _text(kit).strip(), _text(kit_version).strip()
    if source:
        piece[u'source'] = _text(source).strip()
    return order_piece(piece)


def enrich_piece(strategy, kit, kit_version, name=None, source=None):
    u"""套件的一组告警丰富策略（ALERT_METRIC_FILL_STRATEGY 同形）→ 指标丰富 / 资源信息丰富积木。"""
    tool = load_tool()
    piece = tool.extract_piece(u'fill', strategy, {})
    piece[u'name'] = _text(name if name is not None else strategy.get(u'name')).strip()
    piece[u'kit'], piece[u'kit_version'] = _text(kit).strip(), _text(kit_version).strip()
    if source:
        piece[u'source'] = _text(source).strip()
    return order_piece(piece)


def piece_header(piece):
    u"""一段积木的块头「#==== 类型：名称」：只是给人读的标题（解析不依赖它），导入工具报错时用它指出是哪一段。"""
    return u'#==== %s：%s' % (load_tool().KINDS[piece[u'kind']][u'title'], piece[u'name'])


def render_file(pieces, notes):
    u"""积木文件全文：开头是说明注释（notes 的每一行），后面是积木，每段以块头开头，积木之间用 --- 分隔。"""
    tool = load_tool()
    if not pieces:
        raise ValueError(u'没有积木可写')
    header = u'\n'.join([u'# ' + _text(line) if _text(line) else u'#' for line in notes]).rstrip(u'#').rstrip()
    body = u'\n\n---\n\n'.join([piece_header(piece) + u'\n' + tool.render_piece(tool.fields_for_render(piece)).rstrip(u'\n')
                                for piece in pieces])
    return header + u'\n\n' + body + u'\n'


def shape_conditions(pieces):
    u"""告警条件积木（各生成脚本的原始输出）→ 按最佳实践整形后的积木列表。规则、各套件的登记表见 alert_best_practice.py。"""
    import alert_best_practice          # 延后导入：它要用到本模块的解析与渲染，模块级互相导入会循环
    return alert_best_practice.shape_conditions(pieces)


DESIGN_NOTE = (
    u'设计：写出前由 development/scripts/alert_best_practice.py 按最佳实践整形——按问题类型分组、每组一段，等级只用 warning / critical，'
    u'触发与解除按类型统一，每段带事件信息、解除信息模板和处理建议；哪个指标进哪一段、比较器与阈值怎么调整登记在它的 KIT_DESIGN。')


def with_design_notes(notes, pieces):
    u"""文件头里插入「本文件 N 段」和设计说明两行（放在「导入：」那一行之前；没有这一行就接在末尾）。"""
    extra = [u'本文件 %d 段：%s。' % (len(pieces), u'；'.join(condition_notes(pieces))), DESIGN_NOTE]
    notes = list(notes)
    at = next((i for i, line in enumerate(notes) if line.startswith(u'导入：')), len(notes))
    return notes[:at] + extra + notes[at:]


def _log_pieces(pieces):
    u"""构建日志：逐段打印一行「名称（或 / 且，N 个条件，触发口径）」。"""
    for note in condition_notes(pieces):
        print(u'告警:   %s' % note)


def condition_notes(pieces):
    u"""整形后各段的清单（「名称（或，N 个条件，3/3/1）」这样的行），给生成脚本写文件头的「本文件 N 段」一行用。"""
    import alert_best_practice
    return alert_best_practice.condition_notes(pieces)


def write_pieces(kind, owner, pieces, notes):
    u"""写出（或整体重写）一个积木文件，返回 (路径, 是否改动了)。内容相同就不写，构建可以重复执行。
    告警条件积木（kind=condition）写出前先按最佳实践整形（shape_conditions），notes 由调用方给。"""
    path = piece_path(kind, owner)
    if kind == u'condition':
        pieces = shape_conditions(pieces)
        notes = with_design_notes(notes, pieces)
    text = render_file(pieces, notes)
    folder = os.path.dirname(path)
    if not os.path.isdir(folder):
        os.makedirs(folder)
    if os.path.isfile(path) and _read(path) == text:
        _log_pieces(pieces)
        return path, False
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(text)
    _log_pieces(pieces)
    return path, True


def _read(path):
    with open(path, 'r', encoding='utf-8') as handle:
        return handle.read()


def read_text(text):
    u"""积木文本 → [(积木, [提醒…])]。解析或校验失败抛导入工具的 PieceError。"""
    tool = load_tool()
    result = []
    for index, title, line0, doc in tool.parse_text(text):
        piece, warnings = tool.normalize_piece(index, title, line0, doc)
        result.append((order_piece(piece), warnings))
    return result


def read_pieces(path):
    u"""读回一个积木文件 → [(积木, [提醒…])]。"""
    return read_text(_read(path))


def iter_files(root=PIECES_ROOT):
    u"""目录下全部积木文件（按路径排序）。"""
    found = []
    for folder in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        full = os.path.join(root, folder)
        if not os.path.isdir(full):
            continue
        found.extend([os.path.join(full, name) for name in sorted(os.listdir(full)) if name.endswith(u'.txt')])
    return sorted(found)


def check(paths):
    u"""校验：每个文件都能解析；同一模型下名称不重复（平台按「模型 + 名称」查重；规则与通知组按名称全局查重——
    通知组的名称在不同模型下同名也会报「名称不能重复」，2026-12-31 在 232 上实测）。返回 (问题列表, 提醒列表)，问题列表为空 = 通过。"""
    problems, seen, warnings = [], {}, []
    for path in paths:
        try:
            pieces = read_pieces(path)
        except Exception as error:        # noqa: B902 - 逐个文件收集，一次报全
            problems.append(u'%s：%s' % (os.path.relpath(path, PIECES_ROOT), getattr(error, u'message', error)))
            continue
        for piece, notes in pieces:
            label = u'%s「%s」' % (os.path.relpath(path, PIECES_ROOT), piece[u'name'])
            global_name = piece[u'kind'] in (u'rule', u'notify_group')
            key = (piece[u'kind'], u'' if global_name else piece[u'object_id'], piece[u'name'])
            if key in seen:
                problems.append(u'%s 与 %s 重名（%s）' % (
                    label, seen[key], u'规则和通知组的名称在整个平台上不能重复' if global_name else u'平台上「模型 + 名称」不能重复'))
            seen[key] = label
            warnings.extend([u'%s：%s' % (label, note) for note in notes])
    return problems, warnings


def show(path):
    tool = load_tool()
    lines = []
    for piece, warnings in read_pieces(path):
        if piece[u'kind'] == u'condition':
            detail = u'%s，%d 个条件' % ({u'or': u'任一条件命中', u'and': u'全部条件同时命中'}[piece[u'operator']], len(piece[u'conditions']))
        elif piece[u'kind'] == u'fill':
            detail = (u'%d 个字段' % len(piece[u'fields'])) if piece[u'type'] == u'resource' else (u'%d 个指标' % len(piece[u'metrics']))
        elif piece[u'kind'] == u'notify':
            detail = u'%d 档通知' % len(piece[u'configs'])
        elif piece[u'kind'] == u'rule':
            detail = u'条件 %d、通知 %d' % (len(piece[u'conditions']), len(piece[u'notifies']))
        else:
            detail = u''
        lines.append(u'%s\t%s\t%s\t%s\t%s' % (tool.KINDS[piece[u'kind']][u'title'], piece[u'name'], piece[u'object_id'] or u'-', detail,
                                              (u'套件 ' + piece[u'kit']) if piece.get(u'kit') else u''))
        lines.extend([u'    提醒：%s' % warning for warning in warnings])
    return u'\n'.join(lines)


def _origin(path, piece):
    u"""这段积木是怎么来的（清单的最后一列）。"""
    model_level = piece[u'kind'] in (u'target', u'notify', u'notify_group', u'rule') or (
        piece[u'kind'] == u'fill' and piece[u'type'] == u'resource' and not piece.get(u'kit'))     # 资源信息丰富跟模型走，不跟套件
    if model_level:
        return u'手写（模型级）'
    if piece.get(u'source'):
        return u'构建脚本 `%s` 生成' % piece[u'source']
    if u'迁出' in _read(path):
        return u'存量迁移（migrate_alert_xlsx_to_pieces.py）'
    return u'手写（套件级）' if piece.get(u'kit') else u'—'


def _what_size(piece):
    u"""清单的「积木」列：类型与规模。"""
    kind, piece_type = piece[u'kind'], piece[u'type']
    if kind == u'condition':
        return u'告警条件', u'%d 个条件' % len(piece[u'conditions'])
    if kind == u'fill':
        if piece_type == u'resource':
            return u'资源信息丰富', u'%d 个字段' % len(piece[u'fields'])
        return u'指标丰富', u'%d 个指标' % len(piece[u'metrics'])
    if kind == u'target':
        return u'监控目标', {u'all': u'全部实例', u'search': u'按条件筛选', u'constant': u'指定实例'}[piece[u'scope']]
    if kind == u'notify':
        return u'通知策略', u'%d 档通知' % len(piece[u'configs'])
    if kind == u'notify_group':
        return u'通知组', (u'self_fields %s' % (piece[u'self_fields'] or u'[]')) if piece[u'self_fields'] else u''
    return u'告警规则', u'%d 组条件' % len(piece[u'conditions'])


def table(root=PIECES_ROOT):
    u"""「模型 → 套件 → 积木文件 → 积木 → 怎么来的」清单：hub/alert-policy/README.md 结尾那张表，按模型归并，每段积木一行。
    改动积木后用它的输出整段替换 README 里的表，不要手改那张表。"""
    rows, order = {}, []
    for path in iter_files(root):
        rel = os.path.relpath(path, root).replace(os.sep, u'/')
        for piece, _ in read_pieces(path):
            model = piece[u'object_id'] or u'（全部模型）'
            if model not in rows:
                rows[model], order = [], (order + [model])
            what, size = _what_size(piece)
            rows[model].append((piece.get(u'kit') or u'—（模型级）', rel, piece[u'name'], what, size, _origin(path, piece)))
    lines = [u'| 模型 | 套件 | 积木文件 | 积木 | 怎么来的 |', u'|---|---|---|---|---|']
    for model in order:
        for kit, rel, name, what, size, source in sorted(rows[model], key=lambda row: (row[1], row[2])):
            lines.append(u'| %s | %s | `%s` | %s（%s） | %s |' % (model, kit, rel, name, what, source) if not size else
                         u'| %s | %s | `%s` | %s（%s，%s） | %s |' % (model, kit, rel, name, what, size, source))
    return u'\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=u'告警策略积木文件的写出与核对（构建脚本与迁移脚本的共用模块）')
    sub = parser.add_subparsers(dest=u'command')
    for name, help_text in ((u'show', u'解析并打印一个积木文件里的积木清单'), (u'check', u'校验积木文件（不给路径 = 整个 hub/alert-policy）'),
                            (u'list', u'列出积木清单（制表符分隔：文件、类型、名称、模型）'),
                            (u'table', u'打印「模型 → 套件 → 积木文件 → 积木 → 怎么来的」清单（hub/alert-policy/README.md 结尾那张表）')):
        one = sub.add_parser(name, help=help_text, description=help_text)
        if name != u'table':
            one.add_argument(u'paths', nargs=u'*', help=u'积木文件或目录')
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    if args.command == u'table':
        print(table())
        return 0
    paths = []
    for path in (args.paths or [PIECES_ROOT]):
        paths.extend([path] if os.path.isfile(path) else iter_files(path))
    if not paths:
        print(u'没有找到积木文件（.txt）')
        return 2
    if args.command == u'show':
        for path in paths:
            print(u'## %s' % os.path.relpath(path, PIECES_ROOT))
            print(show(path))
        return 0
    if args.command == u'list':
        for path in paths:
            print(show(path))
        return 0
    problems, warnings = check(paths)
    for warning in warnings:
        print(u'提醒：%s' % warning)
    for problem in problems:
        print(u'✗ %s' % problem)
    total = sum([len(read_pieces(path)) for path in paths])
    print((u'✓ ' if not problems else u'✗ ') + u'%d 个文件、%d 个积木：%s' % (
        len(paths), total, u'全部能解析，同一模型下没有重名' if not problems else u'%d 个问题' % len(problems)))
    return 1 if problems else 0


if __name__ == u'__main__':
    sys.exit(main())
