#!/usr/bin/env python3
"""Spec loader: turn the YAML / JSON document written by the model into Page objects.

A document is either a list of pages or a single page written at the top level:

    theme: styles/default.yaml      # optional: path (relative to the spec file) or an inline mapping
    options: {gutter: 240}          # optional: defaults for every page
    pages:
      - name: ITSM                  # tab name
        title: ...                  # big heading
        lanes: [{id: access, title: 接入层, kind: access}, ...]      # left -> right
        nodes: [{id: nginx, lane: access, row: 0, kind: access}, ...]
        edges: [{from: browser, to: nginx, label: "HTTP 请求", type: http}, ...]
        notes: ["..."]

Errors raise SpecError with a path such as  pages[2]（CICD）nodes[5]  so that they can be fixed
in one go.  Full reference: ../references/spec.md
"""
from __future__ import annotations

import itertools
import json
import os
import sys
from typing import List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from df_engine import (DECORATIVE_PREFIX, DIRS, Edge, Lane, Node, Page, SpecError,  # noqa: E402
                       Theme, default_theme, theme_from_dict, validate_page)

CR, LF = chr(13), chr(10)

# option name -> layout parameter of the engine (both spellings are accepted)
GEOM_KEYS = {"gutter": "gutter", "col_width": "col_w", "col_w": "col_w",
             "row_height": "row_h", "row_h": "row_h", "row_gap": "row_gap"}
BUILD_KEYS = ("jump", "jump_size", "jump_all")        # one setting for all pages of a document
ORDER_MODES = ("keep", "auto")
JUMPS = ("arc", "gap", "sharp", "none")
PAGE_KEYS = ("name", "title", "subtitle", "lanes", "nodes", "edges", "notes", "options")
DOC_KEYS = ("theme", "options", "pages") + PAGE_KEYS
THEME_KEYS = ("name", "kinds", "edge_types", "lane_fill", "default_kind", "default_edge",
              "jump_legend", "legend_title", "notes_title")
NODE_KEYS = ("id", "lane", "row", "span", "rowspan", "title", "sub", "kind", "fill", "stroke", "pin")
EDGE_KEYS = ("id", "from", "src", "source", "to", "dst", "target", "label", "type", "kind",
             "both", "exit", "entry", "zone", "order")
TRUE_WORDS, FALSE_WORDS = ("true", "yes", "on", "1"), ("false", "no", "off", "0")
# beyond the verified range labels tend not to fit any more: the largest audited pages had
# 39 nodes (with 50 edges) and 52 edges (with 31 nodes), every edge labelled
DENSITY_NODES, DENSITY_EDGES = 40, 55


# --------------------------------------------------------------------------- YAML / JSON input
_LOADER = None


def _strict_mapping(loader, node):
    """Mapping constructor that refuses duplicate keys (PyYAML would silently keep the last one)."""
    import yaml
    mapping = {}
    for key_node, value_node in node.value:
        try:
            key = loader.construct_object(key_node, deep=True)
            hash(key)
        except TypeError:
            raise yaml.constructor.ConstructorError(None, None, "映射的键必须是标量", key_node.start_mark)
        if key == "<<":
            raise yaml.constructor.ConstructorError(None, None, "不支持 YAML 合并键 <<", key_node.start_mark)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                None, None, "重复的键 %r（后一个会悄悄覆盖前一个，通常是多写了一段）" % (key,), key_node.start_mark)
        mapping[key] = loader.construct_object(value_node, deep=True)
    return mapping


def _loader():
    """PyYAML SafeLoader without duplicate keys (created on first use - PyYAML may be missing)."""
    global _LOADER
    if _LOADER is None:
        import yaml
        _LOADER = type("StrictLoader", (yaml.SafeLoader,), {})
        _LOADER.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _strict_mapping)
    return _LOADER


def _yaml_error(path, ex):
    mark = getattr(ex, "problem_mark", None)
    problem = getattr(ex, "problem", "") or str(ex)
    where = "第 %d 行第 %d 列" % (mark.line + 1, mark.column + 1) if mark is not None else ""
    if "tab" in problem.lower() or chr(92) + "t" in problem:        # PyYAML reports a tab as "found character '\\t'"
        hint = "（YAML 缩进不能用 Tab，请换成空格）"
    elif "mapping values are not allowed" in problem:
        hint = "（通常是没加引号的值里出现了冒号，例如 label: A:B —— 请给整个值加引号）"
    else:
        hint = ""
    return SpecError("%s：YAML 语法错误 %s：%s%s" % (path, where, problem, hint))


def _json_pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("重复的键 %r" % (k,))
        out[k] = v
    return out


def read_structured(path: str):
    """Parse a .yaml / .yml / .json file (any other extension is read as YAML)."""
    try:
        text = open(path, encoding="utf-8-sig").read()
    except OSError as ex:
        raise SpecError("无法读取 %s：%s" % (path, ex))
    if os.path.splitext(path)[1].lower() == ".json":
        try:
            return json.loads(text, object_pairs_hook=_json_pairs)
        except ValueError as ex:
            raise SpecError("%s：不是合法的 JSON（%s）" % (path, ex))
    try:
        import yaml
    except ImportError:
        raise SpecError("读取 YAML 需要 PyYAML（pip install pyyaml），或者把规格存成 .json")
    try:
        return yaml.load(text, Loader=_loader())
    except yaml.YAMLError as ex:
        raise _yaml_error(path, ex)


# --------------------------------------------------------------------------- typed field access
def _kind(v) -> str:
    if v is None:
        return "空值"
    return {bool: "布尔值", int: "整数", float: "数字", str: "字符串", list: "列表", dict: "映射"}.get(type(v), type(v).__name__)


def _mapping(v, where):
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise SpecError("%s：应该是一个映射（键: 值），现在是%s" % (where, _kind(v)))
    return v


def _list(v, where, field):
    if v is None:
        return []
    if not isinstance(v, list):
        raise SpecError("%s：字段 %s 应该是一个列表，现在是%s" % (where, field, _kind(v)))
    return v


def _no_unknown(d, where, allowed):
    unknown = [k for k in d if k not in allowed]
    if unknown:
        raise SpecError("%s：无法识别的字段 %s（可用：%s）" % (where, "、".join(str(k) for k in unknown), " / ".join(allowed)))


def _str(v, where, field) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, bool):
        raise SpecError("%s：字段 %s 的值被 YAML 当成了布尔值（%s）—— %s 这类词必须加引号写成 %r"
                        % (where, field, v, " / ".join(TRUE_WORDS[:3]) if v else " / ".join(FALSE_WORDS[:3]),
                           TRUE_WORDS[1] if v else FALSE_WORDS[1]))
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return v
    raise SpecError("%s：字段 %s 必须是字符串，现在是%s" % (where, field, _kind(v)))


def _text(v, where, field) -> str:
    s = _str(v, where, field)
    return "" if s is None else s.replace(CR + LF, LF).replace(CR, LF)


def _int(v, where, field, minimum=None) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not v.is_integer()):
        raise SpecError("%s：字段 %s 必须是整数，现在是%s %r" % (where, field, _kind(v), v))
    n = int(v)
    if minimum is not None and n < minimum:
        raise SpecError("%s：字段 %s 不能小于 %d（现在是 %d）" % (where, field, minimum, n))
    return n


def _num(v, where, field, minimum=0.0) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise SpecError("%s：字段 %s 必须是数字，现在是%s %r" % (where, field, _kind(v), v))
    if v < minimum:
        raise SpecError("%s：字段 %s 不能小于 %g（现在是 %r）" % (where, field, minimum, v))
    return float(v)


def _bool(v, where, field) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in TRUE_WORDS + FALSE_WORDS:
        return v.strip().lower() in TRUE_WORDS
    raise SpecError("%s：字段 %s 必须是 true / false，现在是%s %r" % (where, field, _kind(v), v))


def _choice(v, where, field, allowed) -> str:
    s = _str(v, where, field)
    if s is not None and s.strip().lower() in allowed:
        return s.strip().lower()
    raise SpecError("%s：字段 %s 只能是 %s（现在是 %r）" % (where, field, " / ".join(allowed), v))


def _side(v, where, field) -> Optional[str]:
    if v is None:
        return None
    s = _str(v, where, field)
    if s not in DIRS:
        raise SpecError("%s：字段 %s 只能是 e（右）/ w（左）/ n（上）/ s（下），现在是 %r" % (where, field, s))
    return s


# --------------------------------------------------------------------------- theme
def _check_theme_dict(d: dict, where: str) -> None:
    _no_unknown(d, where, THEME_KEYS)
    for sec, need in (("kinds", ("fill", "stroke")), ("edge_types", ("color", "width"))):
        items = d.get(sec)
        if items is None:
            continue
        if not isinstance(items, dict) or not items:
            raise SpecError("%s：%s 应该是非空的映射（类型名: {...}）" % (where, sec))
        for name, v in items.items():
            w = "%s.%s.%s" % (where, sec, name)
            if not isinstance(v, dict):
                raise SpecError("%s：应该写成 {%s, legend}" % (w, ", ".join(need)))
            for key in need:
                if v.get(key) is None:
                    raise SpecError("%s：缺少 %s" % (w, key))


def load_theme_file(path: str) -> Theme:
    if not os.path.isfile(path):
        raise SpecError("找不到主题文件：%s" % path)
    d = _mapping(read_structured(path), path)
    _check_theme_dict(d, "主题文件 %s" % path)
    return theme_from_dict(d)


def resolve_theme(raw, base_dir: str, override: Optional[str]) -> Theme:
    """Document `theme:` = path relative to the spec file | "default" | inline mapping.  `override` wins."""
    if override:
        return load_theme_file(os.path.abspath(override))
    if raw is None or raw == "default":
        return default_theme()
    if isinstance(raw, str):
        return load_theme_file(raw if os.path.isabs(raw) else os.path.join(base_dir, raw))
    if isinstance(raw, dict):
        _check_theme_dict(raw, "theme（内联）")
        return theme_from_dict(raw)
    raise SpecError("theme 必须是主题文件路径或内联映射，现在是%s" % _kind(raw))


# --------------------------------------------------------------------------- options
def parse_options(raw, where: str, allow_build: bool):
    """-> (geom: engine layout parameters, other: jump / jump_size / jump_all / order).

    allow_build: whether the jump settings (one per document) may appear here."""
    raw = _mapping(raw, where)
    allowed = tuple(GEOM_KEYS) + (("order",) + BUILD_KEYS if allow_build else ("order",))
    geom, other = {}, {}
    for k, v in raw.items():
        w = "%s.%s" % (where, k)
        if k not in allowed:
            what = "（jump / jump_size / jump_all 只能写在文档顶层 options 或命令行里）" if k in BUILD_KEYS else ""
            raise SpecError("%s：无法识别的选项 %r%s（可用：%s）" % (where, k, what, " / ".join(allowed)))
        if k in GEOM_KEYS:
            geom[GEOM_KEYS[k]] = _num(v, w, k, minimum=1)
        elif k == "jump":
            other[k] = _choice(v, w, k, JUMPS)
        elif k == "jump_size":
            other[k] = _num(v, w, k, minimum=1)
        elif k == "jump_all":
            other[k] = _bool(v, w, k)
        else:
            other[k] = _choice(v, w, k, ORDER_MODES)
    return geom, other


# --------------------------------------------------------------------------- one page
def build_page_spec(d, where: str, theme: Theme, default_name: str, warnings: List[str],
                    doc_geom: Optional[dict] = None, doc_other: Optional[dict] = None,
                    single: bool = False) -> Page:
    """One page of the document -> a validated Page object (doc_* = options that apply to every page)."""
    doc_geom, doc_other = doc_geom or {}, doc_other or {}
    pd = _mapping(d, where)
    _no_unknown(pd, where, PAGE_KEYS)
    geom, other = parse_options(pd.get("options"), where + ".options", allow_build=single)
    geom = dict(doc_geom, **geom)                 # page level wins over document level
    order = other.get("order", doc_other.get("order", "keep"))
    name = _text(pd.get("name"), where + ".name", "name").strip() or default_name
    title = _text(pd.get("title"), where + ".title", "title") or name

    # ---- lanes: position in the list == column (left -> right)
    lanes, lane_index = [], {}
    for i, item in enumerate(_list(pd.get("lanes"), where, "lanes")):
        w = "%s.lanes[%d]" % (where, i)
        ln = _mapping(item, w)
        _no_unknown(ln, w, ("id", "title", "fill", "kind"))
        lid = _str(ln.get("id"), w, "id")
        if not lid:
            raise SpecError("%s：通道缺少 id" % w)
        if lid in lane_index:
            raise SpecError("%s：通道 id %r 重复" % (w, lid))
        lane_index[lid] = i
        lanes.append(Lane(id=lid, title=_text(ln.get("title"), w, "title"), fill=_str(ln.get("fill"), w, "fill"),
                          kind=_str(ln.get("kind"), w, "kind")))
    if not lanes:
        raise SpecError("%s：缺少 lanes（至少要有一条通道，节点靠 lane 落位）" % where)

    def lane_of(v, w):
        if v is None:
            raise SpecError("%s：缺少 lane" % w)
        key = _str(v, w, "lane")
        if key in lane_index:                    # by id first ...
            return lane_index[key]
        if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < len(lanes):   # ... then by position
            return v
        raise SpecError("%s：lane %r 没有定义（可用：%s）" % (w, v, "、".join(lane_index)))

    # ---- nodes
    nodes, by_id, used = [], {}, set()
    for i, item in enumerate(_list(pd.get("nodes"), where, "nodes")):
        w = "%s.nodes[%d]" % (where, i)
        nd = _mapping(item, w)
        _no_unknown(nd, w, NODE_KEYS)
        nid = _str(nd.get("id"), w, "id")
        if not nid:
            raise SpecError("%s：节点缺少 id" % w)
        if nid in ("0", "1") or nid.startswith(DECORATIVE_PREFIX):
            raise SpecError("%s：节点 id %r 是保留字（不能是 0、1，也不能以 %r 开头）" % (w, nid, DECORATIVE_PREFIX))
        if nid in by_id:
            raise SpecError("%s：节点 id %r 重复（上一个在 %s）" % (w, nid, by_id[nid]))
        by_id[nid] = w
        kind = _str(nd.get("kind"), w, "kind") or theme.default_kind
        if kind not in theme.kinds:
            warnings.append("%s：kind %r 不在主题里，已按默认类型 %r 绘制（可用：%s）"
                            % (w, kind, theme.default_kind, "、".join(theme.kinds)))
            kind = theme.default_kind
        span = _int(nd.get("span", nd.get("rowspan", 1)), w, "span", minimum=1)
        row = None if nd.get("row") is None else _int(nd.get("row"), w, "row", minimum=0)
        col = lane_of(nd.get("lane"), w)
        if row is not None:
            used.update((col, row + k) for k in range(span))
        nodes.append(Node(id=nid, title=_text(nd.get("title"), w, "title") or nid, col=col, row=row if row is not None else -1,
                          kind=kind, sub=_text(nd.get("sub"), w, "sub"), rowspan=span,
                          fill=_str(nd.get("fill"), w, "fill"), stroke=_str(nd.get("stroke"), w, "stroke"),
                          pinned=_bool(nd.get("pin", False), w, "pin")))
    if not nodes:
        raise SpecError("%s：缺少 nodes" % where)
    # nodes without an explicit row take the lowest free rows of their lane (in list order)
    for n in nodes:
        if n.row >= 0:
            continue
        r = 0
        while any((n.col, r + k) in used for k in range(n.rowspan)):
            r += 1
        n.row = r
        used.update((n.col, r + k) for k in range(n.rowspan))
    occ = {}
    for n in nodes:
        for k in range(n.rowspan):
            at = (n.col, n.row + k)
            if at in occ:
                raise SpecError("%s.nodes：节点 %r（%s）与节点 %r 在通道 %r 的第 %d 行重叠（检查 row / span）"
                                % (where, occ[at], by_id[occ[at]], n.id, lanes[n.col].id, n.row + k + 1))
            occ[at] = n.id

    # ---- edges
    raw_edges = _list(pd.get("edges"), where, "edges")
    edge_ids, taken = {}, set(by_id)
    counter = itertools.count(1)
    edges = []
    for i, item in enumerate(raw_edges):
        w = "%s.edges[%d]" % (where, i)
        ed = _mapping(item, w)
        _no_unknown(ed, w, EDGE_KEYS)
        ends = {}
        for side, names in (("from", ("from", "src", "source")), ("to", ("to", "dst", "target"))):
            got = [(n, ed[n]) for n in names if ed.get(n) is not None]
            if len(got) > 1:
                raise SpecError("%s：%s 只能写其中一个" % (w, " / ".join(n for n, _ in got)))
            if not got:
                raise SpecError("%s：缺少 %s" % (w, names[0]))
            ends[side] = _str(got[0][1], w, got[0][0])
        src, dst = ends["from"], ends["to"]
        if src not in by_id:
            raise SpecError("%s：from 引用了不存在的节点 %r" % (w, src))
        if dst not in by_id:
            raise SpecError("%s：to 引用了不存在的节点 %r" % (w, dst))
        if src == dst:
            raise SpecError("%s：from 和 to 是同一个节点 %r（不支持自环）" % (w, src))
        eid = _str(ed.get("id"), w, "id")
        if eid is None:
            eid = "e%d" % next(counter)
            while eid in taken:
                eid = "e%d" % next(counter)
        else:
            if eid in by_id:
                raise SpecError("%s：连线 id %r 与节点 id 重名" % (w, eid))
            if eid in ("0", "1") or eid.startswith(DECORATIVE_PREFIX):
                raise SpecError("%s：连线 id %r 是保留字（不能是 0、1，也不能以 %r 开头）" % (w, eid, DECORATIVE_PREFIX))
            if eid in edge_ids:
                raise SpecError("%s：连线 id %r 重复（上一个在 %s）" % (w, eid, edge_ids[eid]))
            edge_ids[eid] = w
        taken.add(eid)
        kind = _str(ed.get("type", ed.get("kind")), w, "type") or theme.default_edge
        if kind not in theme.edge_types:
            warnings.append("%s：type %r 不在主题里，已按默认类型 %r 绘制（可用：%s）"
                            % (w, kind, theme.default_edge, "、".join(theme.edge_types)))
            kind = theme.default_edge
        edges.append(Edge(id=eid, src=src, dst=dst, label=_text(ed.get("label"), w, "label"), kind=kind,
                          exit=_side(ed.get("exit"), w, "exit"), entry=_side(ed.get("entry"), w, "entry"),
                          zone=_choice(ed.get("zone", "auto"), w, "zone", ("auto", "src", "dst")),
                          order=_int(ed.get("order", 0), w, "order", minimum=0),
                          both=_bool(ed.get("both", False), w, "both")))

    page = Page(name=name, title=title, subtitle=_text(pd.get("subtitle"), where + ".subtitle", "subtitle"),
                nodes=nodes, edges=edges, lanes=lanes, theme=theme, geom=geom, auto_row_order=(order == "auto"),
                notes=[_text(t, "%s.notes[%d]" % (where, i), "notes") for i, t in enumerate(_list(pd.get("notes"), where, "notes"))])
    validate_page(page)                          # backstop for everything the checks above might miss
    empty = [l.id for i, l in enumerate(lanes) if not any(n.col == i for n in nodes)]
    if empty:
        warnings.append("%s：通道 %s 没有节点，不会显示" % (where, "、".join(empty)))
    if len(nodes) > DENSITY_NODES or len(edges) > DENSITY_EDGES:
        warnings.append("%s：%d 个节点 / %d 条连线，超出验证过的规模（每页约 %d 个节点、%d 条连线），说明文字可能放不下"
                        % (where, len(nodes), len(edges), DENSITY_NODES, DENSITY_EDGES))
    return page


# --------------------------------------------------------------------------- document
def load_document(path: str, theme_path: Optional[str] = None, jump: Optional[str] = None,
                  jump_size: Optional[float] = None, jump_all: Optional[bool] = None,
                  order: Optional[str] = None) -> dict:
    """Read a spec document.

    -> {"pages": [Page], "theme": Theme, "options": {jump, jump_size, jump_all}, "warnings": [str], "source": path}
    The keyword arguments are command line overrides.
    """
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise SpecError("找不到规格文件：%s" % path)
    doc = _mapping(read_structured(path), path)
    _no_unknown(doc, path, DOC_KEYS)
    warnings: List[str] = []
    theme = resolve_theme(doc.get("theme"), os.path.dirname(path), theme_path)
    single = "pages" not in doc
    geom, other = parse_options(doc.get("options"), "options", allow_build=True)
    if single:
        if "nodes" not in doc:
            raise SpecError("%s：既没有 pages，也没有顶层的 nodes —— 至少要有一页" % path)
        stem = os.path.splitext(os.path.basename(path))[0]
        pages = [build_page_spec({k: v for k, v in doc.items() if k != "theme"}, "顶层", theme, stem, warnings, single=True)]
    else:
        if [k for k in doc if k in PAGE_KEYS and k != "options"]:
            raise SpecError("%s：多页文档里 name / lanes / nodes / edges 等要写在 pages 下面的某一页里" % path)
        raw_pages = doc["pages"]
        if not isinstance(raw_pages, list) or not raw_pages:
            raise SpecError("%s：pages 必须是非空列表" % path)
        pages = []
        for i, item in enumerate(raw_pages):
            hint = item.get("name") if isinstance(item, dict) and item.get("name") else ""
            pages.append(build_page_spec(item, "pages[%d]" % i + ("（%s）" % hint if hint else ""), theme,
                                         "第%d页" % (i + 1), warnings, geom, other))
    seen = {}
    for i, p in enumerate(pages):
        if p.name in seen:
            raise SpecError("pages[%d] 与 pages[%d] 的标签页名都是 %r，draw.io 里会分不清" % (i, seen[p.name], p.name))
        seen[p.name] = i
    if order is not None:
        if order not in ORDER_MODES:
            raise SpecError("order 只能是 keep 或 auto（收到 %r）" % order)
        for p in pages:
            p.auto_row_order = (order == "auto")
    opts = {"jump": other.get("jump", "arc"), "jump_size": other.get("jump_size", 12.0),
            "jump_all": other.get("jump_all", False)}       # command line > document
    for k, v in (("jump", jump), ("jump_size", jump_size), ("jump_all", jump_all)):
        if v is not None:
            opts[k] = v
    opts["jump"] = _choice(opts["jump"], "命令行", "jump", JUMPS)
    return {"pages": pages, "theme": theme, "options": opts, "warnings": warnings, "source": path}
