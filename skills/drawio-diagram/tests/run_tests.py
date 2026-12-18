#!/usr/bin/env python3
"""Self-check of the drawio-diagram skill.

    python3 tests/run_tests.py                  # everything this machine can run
    python3 tests/run_tests.py --fast           # without rendering / export (no browser needed)
    python3 tests/run_tests.py --only spec,verify

Checks (the script exits 1 when one of them fails):
  engine      the bundled viewer engine is the verified file; styles/default.yaml == built-in theme
  docs        SKILL.md has a valid frontmatter, and every file the documentation points to exists
  spec        the spec loader: accepted forms and the wording of its errors
  cli         the command line: exit codes and --json output
  verify      the audit rules on hand-made geometry (no browser needed)
  examples    the example diagrams lay out without label problems
  reorder     automatic ordering never makes a page worse, and is deterministic
  repeat      building the same pages twice gives the same file
  regression  the six-page EasyOps atlas is reproduced cell by cell
  render      real engine: examples, atlas and a foreign file pass the audit (needs Playwright + Chromium)
  export      png / jpg / pdf / svg of every page match what the engine shows (needs Playwright + Chromium)
"""
import base64
import copy
import hashlib
import json
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import urllib.parse
import xml.etree.ElementTree as ET
import zlib

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(SKILL, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import df_engine as E  # noqa: E402
import df_render as R  # noqa: E402
import df_spec as S  # noqa: E402
import df_verify as V  # noqa: E402

EX = os.path.join(SKILL, "examples")
FIXTURE = os.path.join(EX, "easyops")
ATLAS_EXPECT = {"with_jump": 315, "crossings": 379}          # the numbers of the delivered atlas
DECOR = re.compile(r"^(bg|t|lg|le)[0-9]+$|^(ljv|ljh|title|subtitle)$")


class T:
    """One check: collects failures and notes."""

    def __init__(self, name):
        self.name, self.fails, self.notes = name, [], []

    def ok(self, cond, msg):
        if not cond:
            self.fails.append(msg)

    def note(self, msg):
        self.notes.append(msg)


# --------------------------------------------------------------------------- helpers
def _write(folder, name, text):
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _load(text, ext=".yaml", name="spec", **kw):
    """Load a spec document written to a temporary file."""
    with tempfile.TemporaryDirectory() as d:
        return S.load_document(_write(d, name + ext, text), **kw)


def _fails(text, *needles, ext=".yaml"):
    """The error message of a broken document (must contain every needle)."""
    try:
        _load(text, ext=ext)
    except S.SpecError as ex:
        for n in needles:
            if n not in str(ex):
                return "message %r lacks %r" % (str(ex), n)
        return None
    return "no error raised"


Y = lambda s: textwrap.dedent(s).lstrip("\n")          # noqa: E731


def _problems(stats):
    return sum(len(st["label_issues"]) for st in stats) + sum(len(st["unrouted"]) for st in stats)


def _cells(text):
    """Every diagram of a .drawio document as comparable tuples (decorative ids ignored)."""
    root = ET.fromstring(text)
    out = []
    for d in root.iter("diagram"):
        model = d.find("mxGraphModel")
        cells = []
        for c in model.iter("mxCell"):
            g = c.find("mxGeometry")
            geo = None
            if g is not None:
                geo = (tuple(sorted(g.attrib.items())), tuple((p.get("x"), p.get("y")) for p in g.iter("mxPoint")))
            cid = c.get("id")
            decor = cid.startswith("_") or bool(DECOR.match(cid))
            cells.append(("_" if decor else cid, c.get("value"), c.get("style"), c.get("vertex"), c.get("edge"),
                          c.get("parent"), c.get("source"), c.get("target"), geo))
        out.append((d.get("id"), d.get("name"), tuple(sorted(model.attrib.items())), cells))
    return root.attrib, out


def _shuffled(page, seed):
    """The page with the single-row nodes of every lane permuted at random."""
    page = copy.deepcopy(page)
    rnd = random.Random(seed)
    for c in sorted({n.col for n in page.nodes}):
        mov = [n for n in page.nodes if n.col == c and n.rowspan == 1]
        rows = [n.row for n in mov]
        rnd.shuffle(rows)
        for n, r in zip(mov, rows):
            n.row = r
    return page


def _score(page, auto):
    """(label problems + unrouted edges, crossings) of a page laid out with / without automatic ordering."""
    page = copy.deepcopy(page)
    page.auto_row_order = auto
    st = E.build_document([page], write=False)["stats"][0]
    return _problems([st]), st["jumps"]["crossings"], st


# --------------------------------------------------------------------------- engine
def t_engine():
    t = T("engine")
    path = R.engine_path()
    if path is None:
        t.note("no viewer engine on this machine - fingerprint not checked")
    else:
        with open(path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        t.ok(digest == R.ENGINE_SHA256, "viewer engine is not the verified file: %s" % path)
        t.ok(os.path.basename(path) == "viewer-static.min.js" and os.path.getsize(path) > 1000000, "engine file looks wrong")
    for name in ("viewer-static.LICENSE.txt", "viewer-static.SOURCE.md"):
        if os.path.exists(os.path.join(SKILL, "assets", "viewer-static.min.js")):
            t.ok(os.path.isfile(os.path.join(SKILL, "assets", name)), "assets/%s is missing (Apache-2.0 notice)" % name)
    import yaml
    with open(os.path.join(SKILL, "styles", "default.yaml"), encoding="utf-8") as f:
        t.ok(E.theme_from_dict(yaml.safe_load(f)) == E.theme_from_dict(E.BUILTIN_THEME),
             "styles/default.yaml differs from the built-in theme")
    return t


# --------------------------------------------------------------------------- documentation
def t_docs():
    """SKILL.md must carry a usable frontmatter, and the documentation must not point to files that are gone."""
    t = T("docs")
    import yaml
    with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as f:
        skill_md = f.read()
    m = re.match(r"---\n(.*?)\n---\n", skill_md, flags=re.S)
    if m is None:
        t.fails.append("SKILL.md has no frontmatter")
        return t
    fm = yaml.safe_load(m.group(1)) or {}
    t.ok(fm.get("name") == os.path.basename(SKILL), "frontmatter name %r differs from the folder name" % fm.get("name"))
    t.ok(isinstance(fm.get("description"), str) and len(fm["description"]) >= 40, "the description should name what triggers the skill")
    docs = [("SKILL.md", skill_md)]
    for name in sorted(os.listdir(os.path.join(SKILL, "references"))):
        with open(os.path.join(SKILL, "references", name), encoding="utf-8") as f:
            docs.append((os.path.join("references", name), f.read()))
    pointed = set()
    for name, body in docs:
        for path in re.findall(r"`(?:\$SKILL/)?((?:scripts|references|styles|assets|examples|tests)/[^`\s*]+)`", body):
            rel = path.rstrip("/")
            pointed.add(rel)
            t.ok(os.path.exists(os.path.join(SKILL, rel)), "%s points to a file that does not exist: %s" % (name, rel))
    t.ok(len(pointed) >= 12, "the documentation points to only %d files" % len(pointed))
    with open(os.path.join(SKILL, "metadata.json"), encoding="utf-8") as f:
        t.ok(re.match(r"[0-9]+\.[0-9]+\.[0-9]+$", str(json.load(f).get("version", ""))) is not None, "metadata.json carries no version")
    return t


# --------------------------------------------------------------------------- spec loader
def t_spec():
    t = T("spec")

    # ---- accepted forms
    d = _load(Y("""
        lanes: [{id: a}, {id: b}]
        nodes:
          - {id: x, lane: a}
          - {id: y, lane: b, row: 3}
        edges:
          - {source: x, target: y, label: hi}
        """))
    p = d["pages"][0]
    t.ok(len(d["pages"]) == 1 and p.name == "spec" and p.title == "spec", "single page defaults (name from the file)")
    t.ok([(n.id, n.row, n.kind, n.col) for n in p.nodes] == [("x", 0, "biz", 0), ("y", 3, "biz", 1)], "rows / default kind")
    t.ok([(e.id, e.kind, e.label, e.exit, e.entry, e.zone) for e in p.edges] == [("e1", "rpc", "hi", None, None, "auto")],
         "edge defaults and automatic id")

    d = _load(Y("""
        lanes: [{id: L}]
        nodes:
          - {id: a, lane: L, row: 2}
          - {id: b, lane: L, span: 2}
          - {id: c, lane: L}
        """))
    t.ok([(n.id, n.row, n.rowspan) for n in d["pages"][0].nodes] == [("a", 2, 1), ("b", 0, 2), ("c", 3, 1)],
         "nodes without a row take the lowest free rows")
    d = _load("lanes: [{id: L}]\nnodes: [{id: a, lane: L, span: 2}, {id: b, lane: L, row: 1}]\n")
    t.ok([(n.id, n.row) for n in d["pages"][0].nodes] == [("a", 2), ("b", 1)], "an automatic row dodges the rows already taken")

    d = _load(Y("""
        lanes: [{id: a}, {id: b}]
        nodes: [{id: x, lane: 0}, {id: y, lane: 1}]
        edges: [{id: k, src: x, dst: y, kind: http, both: yes, zone: src, order: 2}]
        """))
    e = d["pages"][0].edges[0]
    t.ok(d["pages"][0].nodes[1].col == 1 and (e.kind, e.both, e.zone, e.order) == ("http", True, "src", 2), "lane by position, aliases")

    d = _load(Y("""
        options: {gutter: 260, jump: gap, jump_size: 10}
        pages:
          - name: P1
            lanes: [{id: a}]
            nodes: [{id: x, lane: a}]
            options: {order: auto}
          - name: P2
            lanes: [{id: a}]
            nodes: [{id: x, lane: a, pin: true}]
        """))
    t.ok([p.name for p in d["pages"]] == ["P1", "P2"] and d["pages"][0].geom == {"gutter": 260.0}, "multi-page document, options")
    t.ok(d["pages"][0].auto_row_order and not d["pages"][1].auto_row_order and d["pages"][1].nodes[0].pinned, "order / pin")
    t.ok(d["options"] == {"jump": "gap", "jump_size": 10.0, "jump_all": False}, "document options: %r" % d["options"])
    d2 = _load(Y("""
        options: {jump: gap}
        pages:
          - name: P1
            options: {order: auto}
            lanes: [{id: a}]
            nodes: [{id: x, lane: a}]
        """), jump="sharp", order="keep", jump_all=True)
    t.ok(d2["options"] == {"jump": "sharp", "jump_size": 12.0, "jump_all": True} and not d2["pages"][0].auto_row_order,
         "command line overrides win")

    d = _load(Y("""
        theme:
          kinds: {svc: {fill: '#111111', stroke: '#222222', legend: 服务}}
          edge_types: {call: {color: '#333333', width: 2, legend: 调用}}
        lanes: [{id: a}, {id: b}]
        nodes: [{id: x, lane: a, kind: svc}, {id: y, lane: b, kind: nothing}]
        edges: [{from: x, to: y, type: call}]
        """))
    p = d["pages"][0]
    t.ok(list(d["theme"].kinds) == ["svc"] and d["theme"].edge_style("call") == ("#333333", 2.0, False), "inline theme")
    t.ok(p.nodes[1].kind == "svc" and p.nodes[1].col == 1 and any("kind 'nothing'" in w for w in d["warnings"]),
         "unknown kind falls back to the default and is reported")

    with tempfile.TemporaryDirectory() as d:
        _write(d, "theme.yaml", "name: t1\n")
        doc = S.load_document(_write(d, "s.yaml", "theme: theme.yaml\nlanes: [{id: a}]\nnodes: [{id: x, lane: a}]\n"))
        t.ok(doc["theme"].name == "t1" and len(doc["theme"].kinds) == 8, "theme file next to the spec, missing sections fall back")

    d = _load(Y("""
        lanes: [{id: a}, {id: b}]
        nodes: [{id: x, lane: a}, {id: y, lane: b}]
        edges:
          - from: x
            to: y
            label: |-
              第一行
              第二行
        """))
    t.ok(d["pages"][0].edges[0].label == "第一行\n第二行", "multi-line label")

    # ---- errors: the message must say where and what
    cases = [
        ("unknown lane", "lanes: [{id: a}]\nnodes: [{id: x, lane: zz}]\n", ["nodes[0]", "没有定义", "可用：a"]),
        ("duplicate node", "lanes: [{id: a}]\nnodes: [{id: x, lane: a}, {id: x, lane: a, row: 2}]\n", ["重复"]),
        ("overlapping rows", "lanes: [{id: L}]\nnodes: [{id: a, lane: L, row: 0, span: 2}, {id: b, lane: L, row: 1}]\n", ["重叠", "第 2 行"]),
        ("unknown endpoint", "lanes: [{id: a}]\nnodes: [{id: x, lane: a}]\nedges: [{from: x, to: nope}]\n", ["引用了不存在的节点"]),
        ("self loop", "lanes: [{id: a}]\nnodes: [{id: x, lane: a}]\nedges: [{from: x, to: x}]\n", ["自环"]),
        ("duplicate yaml key", "lanes: [{id: a}]\nnodes: [{id: x, lane: a}]\nnodes: [{id: y, lane: a, row: 1}]\n",
         ["重复的键", "第 3 行"]),
        ("yaml syntax", "lanes: [{id: a}]\nnodes: [{id: x, lane: a}]\nlabel: a: b\n", ["YAML 语法错误", "第 3 行"]),
        ("tab indentation", "lanes:\n\t- {id: a}\n", ["Tab"]),
        ("bool id", "lanes: [{id: a}]\nnodes: [{id: no, lane: a}]\n", ["布尔值", "'no'"]),
        ("unknown option", "options: {guter: 20}\nlanes: [{id: a}]\nnodes: [{id: x, lane: a}]\n", ["无法识别的选项", "guter"]),
        ("jump per page", "pages:\n  - name: P\n    options: {jump: gap}\n    lanes: [{id: a}]\n    nodes: [{id: x, lane: a}]\n",
         ["只能写在文档顶层"]),
        ("duplicate page name", "pages:\n  - name: P\n    lanes: [{id: a}]\n    nodes: [{id: x, lane: a}]\n"
         "  - name: P\n    lanes: [{id: a}]\n    nodes: [{id: x, lane: a}]\n", ["标签页名"]),
        ("stray page keys", "nodes: []\npages:\n  - name: P\n    lanes: [{id: a}]\n    nodes: [{id: x, lane: a}]\n", ["pages 下面"]),
        ("no lanes", "nodes: [{id: x}]\n", ["缺少 lanes"]),
        ("bad side", "lanes: [{id: a}, {id: b}]\nnodes: [{id: x, lane: a}, {id: y, lane: b}]\nedges: [{from: x, to: y, exit: q}]\n",
         ["exit"]),
        ("reserved id", "lanes: [{id: a}]\nnodes: [{id: _x, lane: a}]\n", ["保留字"]),
        ("edge id = node id", "lanes: [{id: a}, {id: b}]\nnodes: [{id: x, lane: a}, {id: y, lane: b}]\nedges: [{id: y, from: x, to: y}]\n",
         ["重名"]),
        ("unknown node field", "lanes: [{id: a}]\nnodes: [{id: x, lane: a, colour: red}]\n", ["无法识别的字段", "colour"]),
        ("span zero", "lanes: [{id: a}]\nnodes: [{id: x, lane: a, span: 0}]\n", ["不能小于 1"]),
        ("nothing to draw", "title: x\n", ["至少要有一页"]),
    ]
    for label, text, needles in cases:
        bad = _fails(text, *needles)
        t.ok(bad is None, "%s: %s" % (label, bad))
    bad = _fails('{"lanes": [{"id": "a"}], "lanes": [{"id": "b"}]}', "重复的键", ext=".json")
    t.ok(bad is None, "json duplicate key: %s" % bad)

    t.ok(R.select_pages("CMDB,1", ["CMDB", "ITSM"]) == [0, 1] and R.select_pages("", ["a", "b"]) == [0, 1], "page selection")
    for bad_pages in ("7", "nope"):
        try:
            R.select_pages(bad_pages, ["CMDB"])
            t.ok(False, "page selection %r should fail" % bad_pages)
        except ValueError:
            pass
    return t


# --------------------------------------------------------------------------- command line
def t_cli():
    t = T("cli")
    cli = os.path.join(SCRIPTS, "drawio.py")

    def run(*args):
        r = subprocess.run([sys.executable, cli] + list(args), capture_output=True, text=True, encoding="utf-8", timeout=300)
        return r.returncode, r.stdout, r.stderr

    code, out, err = run("diagnose", os.path.join(EX, "web-order.yaml"), "--json")
    try:
        doc = json.loads(out)
    except ValueError:
        t.ok(False, "diagnose --json did not print JSON: %r %r" % (out[:200], err[:200]))
        return t
    t.ok(code == 0 and doc["pages"][0]["label_issues"] == [] and doc["pages"][0]["unrouted"] == [], "diagnose --json")
    with tempfile.TemporaryDirectory() as d:
        bad = _write(d, "bad.yaml", "lanes: [{id: a}]\nnodes: [{id: x, lane: a, row: zz}]\n")
        code, out, err = run("build", bad, "-o", os.path.join(d, "x.drawio"))
        t.ok(code == 2 and "输入有误" in out and not os.path.exists(os.path.join(d, "x.drawio")), "broken spec -> exit 2, nothing written")
        code, out, err = run("build", os.path.join(EX, "web-order.yaml"), "-o", os.path.join(d, "n", "x.drawio"), "--quiet")
        t.ok(code == 0 and os.path.isfile(os.path.join(d, "n", "x.drawio")) and os.path.isfile(os.path.join(d, "n", "x.plan.json")),
             "build writes the diagram and its plan")
        code, out, err = run("all", os.path.join(EX, "web-order.yaml"), "-o", os.path.join(d, "y.drawio"), "--no-render", "--json")
        t.ok(code == 0 and json.loads(out)["audit"] is None, "all --no-render")
        try:
            R.ensure_engine(fetch=False)
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                R.launch_browser(p)[0].close()
        except Exception as ex:
            t.note("no rendering environment - 'all' with rendering not run (%s)" % str(ex)[:80])
            return t
        code, out, err = run("all", os.path.join(EX, "web-order.yaml"), "-o", os.path.join(d, "y.drawio"), "--json")
        doc = json.loads(out)
        t.ok(code == 0 and doc["audit"]["errors"] == 0 and os.path.isfile(os.path.join(d, "y-预览", "1-web-order.png")),
             "all -> exit 0, preview written next to the file")
        code, out, err = run("verify", os.path.join(d, "y.drawio"), "--render-dir", os.path.join(d, "y-预览"), "--pages", "web-order")
        t.ok(code == 0 and "0 错误" in out, "verify reuses an existing render")
    return t


# --------------------------------------------------------------------------- audit rules
def _node(i, x, y, w=100, h=50, **kw):
    n = {"id": i, "sx": x, "sy": y, "sw": w, "sh": h, "bx": 0, "by": 0, "bw": 0, "bh": 0, "textrect": None, "text": i}
    n.update(kw)
    return n


def _edge(i, pts, box=None, anchor=None, rp=(), js=None, src=None, dst=None, text=""):
    lab = None
    if box:
        lab = {"bx": box[0], "by": box[1], "bw": box[2], "bh": box[3],
               "cx": anchor[0] if anchor else None, "cy": anchor[1] if anchor else None}
    return {"id": i, "pts": [{"x": x, "y": y} for x, y in pts], "label": lab, "rp": [{"x": x, "y": y} for x, y in rp],
            "jumpStyle": js, "noJump": False, "text": text, "src": src, "dst": dst}


def _page(nodes, edges):
    return {"name": "t", "geo": {"nodes": nodes, "edges": edges, "scale": 1, "tx": 0, "ty": 0},
            "container": {"x": 0, "y": 0, "w": 0, "h": 0}, "errors": []}


def _run(nodes, edges, plan=None):
    rep = V.audit({"0": _page(nodes, edges)}, plan)
    p = rep["pages"][0]
    return sorted({e["check"] for e in p["errors"]}), sorted({w["check"] for w in p["warnings"]}), p


def t_verify():
    t = T("verify")
    a, b = _node("a", 0, 0), _node("b", 300, 0)
    straight = [(100, 25), (300, 25)]
    e, w, p = _run([a, b], [_edge("e1", straight, (160, 14, 80, 22), (200, 25), src="a", dst="b")])
    t.ok(e == [] and w == [] and (p["nodes"], p["edges"], p["labels"]) == (2, 1, 1), "clean page: %r %r" % (e, w))

    e, w, _ = _run([], [_edge("e1", straight, (160, 14, 80, 22), (200, 25)),
                        _edge("e2", [(100, 75), (300, 75)], (160, 30, 80, 22), (200, 75))])
    t.ok(e == ["label/label"], "label/label: %r" % e)

    e, w, _ = _run([a, b], [_edge("e1", straight, (260, 14, 80, 22), (290, 25), src="a", dst="b")])
    t.ok(e == ["label/node"], "label/node: %r" % e)

    e, w, _ = _run([a, b], [_edge("e1", straight, (160, 14, 80, 22), (200, 25), src="a", dst="b"),
                            _edge("e3", [(200, -100), (200, 150)])])
    t.ok(e == ["label/edge"], "label/edge: %r" % e)

    e, w, _ = _run([a, _node("c", 300, 100)], [_edge("e1", [(100, 25), (200, 25), (200, 125), (300, 125)],
                                                     (160, 14, 80, 22), (170, 25), src="a", dst="c")])
    t.ok(e == ["label/own-edge"], "label/own-edge: %r" % e)

    e, w, _ = _run([a], [_edge("e4", [(50, -50), (50, 100)])])
    t.ok(e == ["edge/node"], "edge/node: %r" % e)

    e, w, _ = _run([a, b], [_edge("e1", straight, src="a", dst="b"), _edge("e5", [(150, 25), (250, 25)])])
    t.ok(e == ["edge/edge-collinear"], "collinear: %r" % e)

    n1, n2 = _node("n1", -50, 25, 50, 50), _node("n2", 200, 25, 50, 50)
    e, w, p = _run([n1, n2], [_edge("e6", [(0, 50), (200, 50)], rp=[(100, 50)], js="arc", src="n1", dst="n2"),
                              _edge("e7", [(100, -50), (100, 150)], rp=[(100, 50)], js="arc", src="n1", dst="n2")])
    t.ok(e == ["jump/double"] and p["crossings"] == 1, "double jump: %r" % e)
    e, w, p = _run([n1, n2], [_edge("e6", [(0, 50), (200, 50)], rp=[(100, 50)], js="arc", src="n1", dst="n2"),
                              _edge("e7", [(100, -50), (100, 150)], src="n1", dst="n2")])
    t.ok(e == [] and (p["crossings"], p["with_jump"], p["plain"]) == (1, 1, 0), "one jump on a crossing is right: %r" % e)
    e, w, _ = _run([n1, n2], [_edge("e6", [(0, 50), (200, 50)], rp=[(150, 50)], js="arc", src="n1", dst="n2")])
    t.ok(e == ["jump/unplanned"], "unplanned jump: %r" % e)
    e, w, _ = _run([n1, n2], [_edge("e6", [(0, 50), (200, 50)], js="bogus", src="n1", dst="n2")])
    t.ok(e == ["jump/style"], "bad jump style: %r" % e)

    # ---- against a plan
    plan = {"0": {"nodes": [{"id": "a"}, {"id": "b"}],
                   "edges": [{"id": "e1", "label": "hi", "lc": [210, 25], "ls": [40, 10], "pts": [list(p) for p in straight]}]}}
    e, w, _ = _run([a, b], [_edge("e1", straight, (160, 14, 80, 22), (200, 25), src="a", dst="b")], plan)
    t.ok(e == ["drift/label"] and w == ["label/size"], "plan: label drift + size warning: %r %r" % (e, w))
    plan["0"]["edges"][0]["lc"] = [200, 25]
    plan["0"]["edges"][0]["pts"] = [[100, 25], [250, 25], [250, 75], [300, 75]]
    e, w, _ = _run([a, b], [_edge("e1", straight, (160, 14, 80, 22), (200, 25), src="a", dst="b")], plan)
    t.ok(e == ["drift/edge"], "plan: edge drift: %r" % e)
    plan["0"]["edges"].append({"id": "zz", "label": "", "pts": []})
    e, w, _ = _run([a, b], [_edge("e1", straight, (160, 14, 80, 22), (200, 25), src="a", dst="b")], plan)
    t.ok("missing/edge" in e, "plan: missing edge: %r" % e)

    e, w, _ = _run([_node("a", 0, 0, bw=100, bh=50, textrect={"bw": 140, "bh": 30})], [])
    t.ok(w == ["node/text-overflow"], "node text overflow: %r" % w)

    # ---- no plan (a foreign file): decorative cells are recognised by their id
    e, w, p = _run([_node("_bg1", 0, 0, text=""), _node("bg2", 0, 0, text=""), _node("title", 0, 0, text="标题"),
                    _node("a", 0, 0, text="a")],
                   [_edge("_le1", [(0, 0), (50, 0)]), _edge("e1", [(100, 25), (300, 25)], src="a", dst="a")])
    t.ok(p["nodes"] == 1 and p["edges"] == 1 and not p["planned"], "foreign file: %d nodes %d edges" % (p["nodes"], p["edges"]))
    return t


# --------------------------------------------------------------------------- examples
def t_examples():
    t = T("examples")
    for name in ("web-order.yaml", "order-system.yaml"):
        doc = S.load_document(os.path.join(EX, name))
        res = E.build_document(doc["pages"], **doc["options"], write=False)
        for st in res["stats"]:
            t.ok(not st["label_issues"] and not st["unrouted"] and not st["text_warnings"],
                 "%s / %s: %d label problems, %d unrouted" % (name, st["name"], len(st["label_issues"]), len(st["unrouted"])))
    return t


# --------------------------------------------------------------------------- automatic ordering
def t_reorder():
    t = T("reorder")
    pages = S.load_document(os.path.join(EX, "order-system.yaml"))["pages"] + S.load_document(os.path.join(EX, "web-order.yaml"))["pages"]
    worst = 0
    for i, page in enumerate(pages):
        for seed in range(3):
            s = _shuffled(page, seed)
            keep = _score(s, False)[:2]
            auto = _score(s, True)[:2]
            again = _score(s, True)[:2]
            t.ok(auto <= keep, "page %d seed %d: automatic ordering made it worse %r -> %r" % (i, seed, keep, auto))
            t.ok(auto == again, "page %d seed %d: automatic ordering is not deterministic" % (i, seed))
            worst = max(worst, keep[0] + keep[1])
        keep, auto = _score(page, False), _score(page, True)
        t.ok(auto[:2] <= keep[:2], "page %d as written: automatic ordering made it worse %r -> %r" % (i, keep[:2], auto[:2]))
        t.ok(auto[:2] != keep[:2] or auto[2]["reordered"] == 0,
             "page %d as written: nodes were moved although nothing got better" % i)
    tree = copy.deepcopy(pages[0])
    feats = [n for n in tree.nodes if n.col == 2]
    order = []
    for lo, hi in ((0, 2), (3, 4), (5, 6), (7, 8), (9, 10)):
        order.extend(sorted((n for n in feats if lo <= n.row <= hi), key=lambda n: -n.row))
    for n, r in zip(order, sorted(n.row for n in feats)):
        n.row = r
    keep, auto = _score(tree, False), _score(tree, True)
    t.ok(auto[:2] <= keep[:2] and (auto[:2] != keep[:2] or auto[2]["reordered"] == 0),
         "reversed children: %r -> %r, moved %d" % (keep[:2], auto[:2], auto[2]["reordered"]))
    return t


# --------------------------------------------------------------------------- repeatability
def t_repeat():
    t = T("repeat")
    doc = S.load_document(os.path.join(FIXTURE, "easyops-atlas.yaml"))
    pages = doc["pages"][2:4]
    first = E.build_document(pages, **doc["options"])
    rows = [(n.id, n.row) for p in pages for n in p.nodes]
    second = E.build_document(pages, **doc["options"])
    t.ok(first["xml"] == second["xml"] and first["plan"] == second["plan"], "building twice gives a different file")
    t.ok(rows == [(n.id, n.row) for p in pages for n in p.nodes] and sorted({e.zone for p in pages for e in p.edges}) == ["auto", "dst"],
         "building modified the spec objects")
    return t


# --------------------------------------------------------------------------- regression
def t_regression():
    t = T("regression")
    doc = S.load_document(os.path.join(FIXTURE, "easyops-atlas.yaml"))
    res = E.build_document(doc["pages"], **doc["options"])
    with open(os.path.join(FIXTURE, "expected.drawio"), encoding="utf-8") as f:
        _, want = _cells(f.read())
    _, got = _cells(res["xml"])
    t.ok(len(want) == len(got) == 6, "page count %d" % len(got))
    for w, g in zip(want, got):
        diffs = [i for i, (x, y) in enumerate(zip(w[3], g[3])) if x != y]
        t.ok(w[:3] == g[:3] and len(w[3]) == len(g[3]) and not diffs,
             "page %s: header %s, %d vs %d cells, %d different" % (w[1], w[:3] == g[:3], len(w[3]), len(g[3]), len(diffs)))
    return t


def _repack(text, break_page=None):
    """The same document the way draw.io saves it - every page compressed - optionally with one page damaged.
    Page body = base64(raw deflate(encodeURIComponent(xml))), which is what the viewer's inflateRaw expects."""
    heads = re.findall(r"<diagram\b[^>]*>", text)
    bodies = re.findall(r"<diagram\b[^>]*>(.*?)</diagram>", text, flags=re.S)
    out = []
    for i, body in enumerate(bodies):
        if i == break_page:
            out.append("this is not a diagram")
            continue
        raw = zlib.compressobj(9, zlib.DEFLATED, -15)
        data = raw.compress(urllib.parse.quote(body.strip(), safe="-_.!~*'()").encode("ascii")) + raw.flush()
        out.append(base64.b64encode(data).decode("ascii"))
    return '<mxfile host="Electron">' + "".join(h + b + "</diagram>" for h, b in zip(heads, out)) + "</mxfile>"


def _png_size(path):
    with open(path, "rb") as f:
        return struct.unpack(">II", f.read(24)[16:24])


# --------------------------------------------------------------------------- real engine
def t_render():
    t = T("render")
    ready, why = _env_ready()
    if not ready:
        t.note("no rendering environment on this machine - skipped (%s)" % why)
        return t
    work = tempfile.mkdtemp(prefix="drawio-skill-test-")
    try:
        def build(name, pages, options):
            res = E.build_document(pages, **options)
            out = os.path.join(work, name)
            with open(out, "w", encoding="utf-8") as f:
                f.write(res["xml"])
            return out, res["plan"]

        for name in ("web-order.yaml", "order-system.yaml"):
            doc = S.load_document(os.path.join(EX, name))
            out, plan = build(name + ".drawio", doc["pages"], doc["options"])
            rep = V.audit(R.render(out, scale=2.0, formats=())["pages"], plan)
            t.ok(rep["errors"] == 0, "%s: %d audit errors" % (name, rep["errors"]))
            for p in rep["pages"]:
                t.ok(p["plain"] == 0, "%s / %s: %d crossings without a line jump" % (name, p["name"], p["plain"]))
                t.ok(not p["render_errors"], "%s / %s: browser errors %r" % (name, p["name"], p["render_errors"]))

        doc = S.load_document(os.path.join(FIXTURE, "easyops-atlas.yaml"))
        out, plan = build("atlas.drawio", doc["pages"], doc["options"])
        rep = V.audit(R.render(out, scale=2.0, formats=())["pages"], plan)
        t.ok(rep["errors"] == 0 and rep["warnings"] == 0, "atlas: %d errors, %d warnings" % (rep["errors"], rep["warnings"]))
        t.ok((rep["with_jump"], rep["crossings"]) == (ATLAS_EXPECT["with_jump"], ATLAS_EXPECT["crossings"]),
             "atlas: %d/%d crossings with one jump, expected %d/%d"
             % (rep["with_jump"], rep["crossings"], ATLAS_EXPECT["with_jump"], ATLAS_EXPECT["crossings"]))

        # the delivered file has no plan: the audit must still find its nodes and edges
        rep = V.audit(R.render(os.path.join(FIXTURE, "expected.drawio"), scale=2.0, formats=())["pages"], None)
        t.ok(rep["errors"] == 0 and all(not p["planned"] for p in rep["pages"]),
             "foreign file without a plan: %d errors, %d warnings" % (rep["errors"], rep["warnings"]))

        # a file saved by draw.io (compressed pages carry no size hint): same geometry as the plain file
        with open(os.path.join(FIXTURE, "expected.drawio"), encoding="utf-8") as f:
            plain_text = f.read()
        zipped = os.path.join(work, "compressed.drawio")
        with open(zipped, "w", encoding="utf-8") as f:
            f.write(_repack(plain_text))
        plain = R.render(os.path.join(FIXTURE, "expected.drawio"), scale=2.0, formats=())["pages"]
        packed = R.render(zipped, scale=2.0, formats=())["pages"]
        rep = V.audit(packed, None)
        t.ok(rep["errors"] == 0 and all(abs(p["geo"]["scale"] - 1) < 1e-6 for p in packed.values()),
             "compressed file: %d errors, zoom %r" % (rep["errors"], [p["geo"]["scale"] for p in packed.values()]))

        def lines(pages):
            return [[(round(q["x"], 1), round(q["y"], 1)) for q in e["pts"]] for k in sorted(pages, key=int) for e in pages[k]["geo"]["edges"]]
        t.ok(lines(plain) == lines(packed), "compressed file: the polylines differ from the plain file")

        # one damaged page is reported and does not stop the audit of the others
        broken = os.path.join(work, "broken.drawio")
        with open(broken, "w", encoding="utf-8") as f:
            f.write(_repack(plain_text, break_page=2))
        rep = V.audit(R.render(broken, scale=2.0, formats=())["pages"], None)
        codes = [e["check"] for p in rep["pages"] for e in p["errors"]]
        t.ok(codes == ["render/failed"] and sum(1 for p in rep["pages"] if p["crossings"]) == 5, "a damaged page: %r" % codes)

        # a page that outgrows its canvas is rendered again on a bigger one: the screenshot is complete
        doc = S.load_document(os.path.join(EX, "web-order.yaml"))
        doc["pages"][0].notes = ["说明第 %d 条：用来把页面撑高的测试说明。" % i for i in range(80)]
        out, plan = build("tall.drawio", doc["pages"], doc["options"])
        res = R.render(out, out_dir=os.path.join(work, "tall"), scale=2.0)
        page = res["pages"]["0"]
        _, height = _png_size(os.path.join(work, "tall", page["png"]))
        t.ok(abs(height - (page["container"]["h"] + 2 * R.PAD) * page["device_scale"]) <= 2 and page["geo"]["scale"] == 1,
             "tall page: content %dpx, screenshot %dpx high" % (page["container"]["h"], height))

        # previews and tiles
        doc = S.load_document(os.path.join(EX, "web-order.yaml"))
        out, plan = build("preview.drawio", doc["pages"], doc["options"])
        res = R.render(out, out_dir=os.path.join(work, "preview"), scale=1.5, tiles="2x2")
        page = res["pages"]["0"]
        files = os.listdir(os.path.join(work, "preview"))
        t.ok(page["png"] == "1-web-order.png" and len(page["tiles"]) == 4 and "geometry.json" in files and len(files) == 6,
             "preview folder: %r" % sorted(files))
        t.ok(all(os.path.getsize(os.path.join(work, "preview", f)) > 1000 for f in files if f.endswith(".png")), "empty preview")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return t


# --------------------------------------------------------------------------- export
class _hush:
    """Keep whatever a library writes to the C level stderr (file descriptor 2) out of the output."""

    def __enter__(self):
        self.saved, self.devnull = os.dup(2), os.open(os.devnull, os.O_WRONLY)
        os.dup2(self.devnull, 2)

    def __exit__(self, *exc):
        os.dup2(self.saved, 2)
        os.close(self.devnull)
        os.close(self.saved)


def _env_ready():
    """(ready, reason): can this machine show pages in a browser?"""
    try:
        R.ensure_engine(fetch=False)
        sync_playwright = R._playwright()
        with sync_playwright() as p:
            R.launch_browser(p)[0].close()
        return True, ""
    except Exception as ex:
        return False, str(ex)[:100]


def t_export():
    t = T("export")
    ready, why = _env_ready()
    if not ready:
        t.note("no rendering environment on this machine - skipped (%s)" % why)
        return t
    try:
        with _hush():                                    # the import spills log noise from an ML runtime onto stderr
            import pymupdf                               # optional: look inside the PDF
    except ImportError:
        pymupdf = None
        t.note("PyMuPDF not installed - the PDF is only checked by its header")
    try:
        from PIL import Image, ImageChops                # optional: compare pixels
    except ImportError:
        Image = None
        t.note("Pillow not installed - the SVG is not compared pixel by pixel")
    work = tempfile.mkdtemp(prefix="drawio-skill-export-")
    try:
        doc = S.load_document(os.path.join(EX, "web-order.yaml"))
        res = E.build_document(doc["pages"], **doc["options"])
        one = os.path.join(work, "web-order.drawio")
        with open(one, "w", encoding="utf-8") as f:
            f.write(res["xml"])

        # ---- all four formats of one page: alias accepted, order fixed, default folder next to the file
        out = R.export(one, formats="svg, PNG,jpeg ,pdf", quality=75)
        t.ok(out["out"] == os.path.join(work, "web-order-导出") and out["formats"] == ["png", "jpg", "pdf", "svg"],
             "default folder / format order: %r %r" % (out["out"], out["formats"]))
        files = out["pages"]["0"].get("files") or {}
        t.ok(sorted(os.listdir(out["out"])) == sorted(files.values()) and sorted(files) == ["jpg", "pdf", "png", "svg"],
             "export folder content: %r" % sorted(os.listdir(out["out"])))
        path = lambda fmt: os.path.join(out["out"], files[fmt])          # noqa: E731
        with open(path("jpg"), "rb") as f:
            t.ok(f.read(3) == b"\xff\xd8\xff", "jpg is not a JPEG")
        with open(path("pdf"), "rb") as f:
            t.ok(f.read(5) == b"%PDF-", "pdf is not a PDF")

        # ---- the same page rendered by the audit path: geometry + files to compare with
        audit = os.path.join(work, "audit")
        page = R.render(one, out_dir=audit, formats=("png", "pdf", "svg"))["pages"]["0"]
        w, h = page["container"]["w"], page["container"]["h"]
        t.ok(open(path("png"), "rb").read() == open(os.path.join(audit, page["png"]), "rb").read(),
             "the exported png differs from the preview")
        t.ok(page["files"] == {"png": page["png"], "pdf": page["files"]["pdf"], "svg": page["files"]["svg"]}
             and sorted(os.listdir(audit)) == sorted(page["files"].values()) + ["geometry.json"],
             "render writes only the requested files (+ geometry.json): %r" % sorted(os.listdir(audit)))
        with open(path("png"), "rb") as f:
            pw, ph = struct.unpack(">II", f.read(24)[16:24])
        t.ok(abs(pw - 2 * (w + 16)) <= 2 and abs(ph - 2 * (h + 16)) <= 2, "png size %dx%d for a %gx%g graph" % (pw, ph, w, h))

        # ---- pdf: one page, paper = screenshot area, vector text where the screen shows it
        if pymupdf:
            pdf = pymupdf.open(path("pdf"))
            g = pdf[0]
            t.ok(len(pdf) == 1, "pdf has %d pages" % len(pdf))
            t.ok(abs(g.rect.width - 0.75 * (w + 16)) <= 1.5 and abs(g.rect.height - 0.75 * (h + 16)) <= 1.5,
                 "pdf paper %.1fx%.1f pt for a %gx%g px graph" % (g.rect.width, g.rect.height, w, h))
            t.ok(not g.get_images() and "订单系统" in g.get_text(), "pdf must be vector with real text")
            words = g.get_text("words")
            missing = [e["id"] for e in page["geo"]["edges"] if e.get("label")
                       and not any(e["label"]["bx"] * 0.75 - 1 <= (wd[0] + wd[2]) / 2 <= (e["label"]["bx"] + e["label"]["bw"]) * 0.75 + 1
                                   and e["label"]["by"] * 0.75 - 1 <= (wd[1] + wd[3]) / 2 <= (e["label"]["by"] + e["label"]["bh"]) * 0.75 + 1
                                   for wd in words)]
            t.ok(not missing, "pdf: text not where the screen shows the label: %r" % missing)

        # ---- svg: one fixed light appearance, same picture as the png - in a light and in a dark browser
        with open(path("svg"), encoding="utf-8") as f:
            svg = f.read()
        root = ET.fromstring(svg)
        t.ok(root.get("viewBox") == "0 0 %g %g" % (w, h) and root.get("width") == "%gpx" % w, "svg size %r %r" % (
            root.get("width"), root.get("viewBox")))
        t.ok("light-dark(" not in svg and svg.count("<foreignObject") > 0, "svg must carry fixed light colours")
        if Image:
            with R._playwright()() as p:
                browser, _ = R.launch_browser(p)
                try:
                    picture = Image.open(path("png")).convert("RGB").crop((0, 0, round(w * 2), round(h * 2)))
                    for scheme in ("light", "dark"):
                        ctx = browser.new_context(viewport={"width": int(w) + 40, "height": int(h) + 40},
                                                  device_scale_factor=2, color_scheme=scheme)
                        pg = ctx.new_page()
                        pg.goto("file://" + os.path.abspath(path("svg")))
                        pg.wait_for_timeout(600)
                        shot = os.path.join(work, "svg-%s.png" % scheme)
                        pg.screenshot(path=shot, clip={"x": 0, "y": 0, "width": w, "height": h})
                        ctx.close()
                        hist = ImageChops.difference(picture, Image.open(shot).convert("RGB")).convert("L").histogram()
                        mean = sum(i * v for i, v in enumerate(hist)) / (picture.size[0] * picture.size[1])
                        t.ok(mean < 0.2, "svg opened in a %s browser differs from the png (mean %0.3f/255)" % (scheme, mean))
                finally:
                    browser.close()

        # ---- a selection of pages of the atlas, one PDF each
        out = R.export(os.path.join(FIXTURE, "expected.drawio"), formats=("pdf",), pages="CICD,低代码",
                       out_dir=os.path.join(work, "atlas"))
        names = sorted(out["pages"][k]["files"]["pdf"] for k in out["pages"])
        t.ok(names == ["5-CICD.pdf", "6-低代码.pdf"] and sorted(os.listdir(out["out"])) == names, "atlas pdf: %r" % names)
        if pymupdf:
            for name in names:
                pdf = pymupdf.open(os.path.join(out["out"], name))
                t.ok(len(pdf) == 1 and len(pdf[0].get_text()) > 500, "%s: %d page(s), %d chars" % (name, len(pdf), len(pdf[0].get_text())))

        # ---- a damaged page is reported, the others are exported
        broken = os.path.join(work, "broken.drawio")
        with open(os.path.join(FIXTURE, "expected.drawio"), encoding="utf-8") as f:
            with open(broken, "w", encoding="utf-8") as g:
                g.write(_repack(f.read(), break_page=2))
        out = R.export(broken, formats=("png",), pages="0,2,3", out_dir=os.path.join(work, "broken-out"))
        ok = sorted(k for k, p in out["pages"].items() if "files" in p)
        t.ok(ok == ["0", "3"] and "error" in out["pages"]["2"] and len(os.listdir(out["out"])) == 2,
             "a damaged page: exported %r, folder %r" % (ok, os.listdir(out["out"])))

        # ---- the command line
        cli = os.path.join(SCRIPTS, "drawio.py")

        def run(*args):
            r = subprocess.run([sys.executable, cli] + list(args), capture_output=True, text=True, encoding="utf-8", timeout=300)
            return r.returncode, r.stdout
        code, text = run("export", os.path.join(FIXTURE, "expected.drawio"), "--format", "pdf", "--pages", "ITSM",
                         "-o", os.path.join(work, "cli"), "--json")
        data = json.loads(text)
        t.ok(code == 0 and data["pages"]["2"]["files"] == {"pdf": "3-ITSM.pdf"} and os.listdir(os.path.join(work, "cli")) == ["3-ITSM.pdf"],
             "export --json: %r" % data["pages"])
        code, text = run("export", one, "--format", "gif", "-o", os.path.join(work, "nope"))
        t.ok(code == 2 and "format 只能是" in text and not os.path.exists(os.path.join(work, "nope")), "unknown format -> exit 2")
        code, text = run("export", broken, "--pages", "2", "-o", os.path.join(work, "broken-cli"))
        t.ok(code == 1 and "导出失败" in text, "a damaged page -> exit 1")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for bad in ("gif", "", "   "):
        try:
            R.parse_formats(bad)
            t.ok(False, "parse_formats(%r) should fail" % bad)
        except ValueError:
            pass
    t.ok(R.parse_formats(["svg", "jpeg", "jpeg"]) == ["jpg", "svg"], "aliases / duplicates")
    return t


CHECKS = [t_engine, t_docs, t_spec, t_cli, t_verify, t_examples, t_reorder, t_repeat, t_regression, t_render, t_export]


def main(argv):
    only = None
    for i, a in enumerate(argv):                         # --only spec,verify   or   --only=spec,verify
        if a == "--only" and i + 1 < len(argv):
            only = []
            for tok in argv[i + 1:]:
                if tok.startswith("--"):
                    break
                only.extend(x.strip() for x in tok.split(",") if x.strip())
        elif a.startswith("--only="):
            only = [x.strip() for x in a.split("=", 1)[1].split(",") if x.strip()]
    fast = "--fast" in argv
    failed = 0
    for fn in CHECKS:
        if (only and fn.__name__[2:] not in only) or (fast and fn in (t_render, t_export)):
            continue
        try:
            t = fn()
        except Exception as ex:                      # a crashed check is a failed check
            import traceback
            t = T(fn.__name__[2:])
            t.fails.append("crashed: %s" % traceback.format_exc()[-600:])
        failed += len(t.fails)
        print("%-4s %s" % ("PASS" if not t.fails else "FAIL", t.name), flush=True)
        for line in t.notes + t.fails:
            print("       %s" % line)
    print("RESULT: %s" % ("all checks passed" if not failed else "%d failure(s)" % failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
