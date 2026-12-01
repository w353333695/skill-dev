#!/usr/bin/env python3
"""Audit the geometry that the *real* diagrams.net engine produced (the output of df_render).

Measured for every page:
  * the engine drew what was planned - edge polylines and label positions match the plan
  * no label overlaps another label, a node or any edge (nor its own corners)
  * no edge cuts through a node; unrelated edges do not overlap collinearly
  * every crossing of two edges has exactly one line jump (two = a "bubble", none = an unclear crossing)
  * warnings: labels bigger than planned, node text overflowing its box

Crossings are only found between horizontal and vertical segments (orthogonal routing) - a
diagram with free-floating diagonal edges is outside what this audit can judge.
"""
from __future__ import annotations

import os
import re
import sys
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from df_engine import _xsect  # noqa: E402

EPS = 0.6
PAD_X, PAD_Y = 3.0, 2.5          # draw.io draws the white label background slightly larger than the text
MAX_PAIRWISE_EDGES = 600         # beyond this the O(n^2) checks are skipped (reported as a warning)
LEGACY_DECOR = re.compile(r"^(bg|t|lg|le)[0-9]+$|^(ljv|ljh|title|subtitle)$")   # files of the predecessor tool

HINTS = {
    "missing/edge": "规划里有这条连线，引擎却没有渲染出来：检查 XML 是否被手工改动过",
    "missing/label": "规划里有说明，引擎没有渲染出来：检查连线说明是否为空",
    "drift/label": "引擎排出的说明位置与规划不一致：缩短说明，或给这条连线换一个独立线段",
    "drift/edge": "引擎排出的连线走向与规划不一致：检查航点附近是否过于拥挤",
    "label/label": "两条连线的说明抢同一处：把其中一端的节点挪一行，或缩短说明",
    "label/node": "说明伸进了节点：加大通道间距（gutter）或缩短说明",
    "label/own-edge": "说明盖住了自己的拐角：缩短说明，或用 exit / entry 改走线方向",
    "label/edge": "说明被别的连线穿过：把两端节点错开一行，或减少同一通道里的连线",
    "edge/node": "连线穿过节点：调整节点行号，或给这条连线指定 exit / entry",
    "edge/edge-collinear": "两条不相关的连线叠在一起：调整行号让它们分开",
    "jump/double": "交叉处两道跨线叠成了气泡：改布线让这两条线不在这里相交（密图上限，见 layout-rules）",
    "jump/unplanned": "出现了规划之外的跨线：在 draw.io 里手工调过连线图层会出现这种情况",
    "render/failed": "文件可能已损坏，或用了查看器不支持的格式：在 draw.io 里重新保存一次",
    "label/size": "实际字宽比估计的大（渲染字体不同）：给说明多留一点空间",
    "node/text-overflow": "节点文字放不下：缩短标题 / 副标题，或加大 col_width",
}


def h(p, q):
    return abs(p[1] - q[1]) < EPS


def v(p, q):
    return abs(p[0] - q[0]) < EPS


def seg_box(p, q, b):
    x0, y0, x1, y1 = b
    if h(p, q):
        if not (y0 - EPS <= p[1] <= y1 + EPS):
            return False
        return max(min(p[0], q[0]), x0) <= min(max(p[0], q[0]), x1)
    if v(p, q):
        if not (x0 - EPS <= p[0] <= x1 + EPS):
            return False
        return max(min(p[1], q[1]), y0) <= min(max(p[1], q[1]), y1)
    return False


def overlap_box(a, b, pad=0.0):
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def on_border(pt, nb):
    """True if pt lies on the border rectangle of node box nb."""
    x0, y0, x1, y1 = nb
    if abs(pt[1] - y0) < EPS or abs(pt[1] - y1) < EPS:
        return x0 - EPS <= pt[0] <= x1 + EPS
    if abs(pt[0] - x0) < EPS or abs(pt[0] - x1) < EPS:
        return y0 - EPS <= pt[1] <= y1 + EPS
    return False


def dist(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _short(text, n=24):
    text = (text or "").replace("\n", " / ").strip()
    return text if len(text) <= n else text[:n] + "…"


def _decorative(cid: str) -> bool:
    return cid.startswith("_")


def _legacy_decorative(cid: str) -> bool:
    return bool(LEGACY_DECOR.match(cid))


def _snap(points):
    """Terminal anchors carry ~1e-5 px noise from the relative exit/entry coordinates: snap to the
    integer grid the plan is built on (same tolerance draw.io itself uses when merging points)."""
    out = []
    for x, y in points:
        out.append((round(x), round(y)) if abs(x - round(x)) < 0.01 and abs(y - round(y)) < 0.01 else (x, y))
    return out


def audit_page(page: dict, planned: Optional[dict]) -> dict:
    """One page of the render output (+ its plan when there is one) -> errors, warnings, jump statistics."""
    g = page["geo"]
    sc = g["scale"]                                # graph zoom (the boxes are measured in CSS px)
    cont = page["container"]
    offx, offy = cont["x"] + g["tx"] * sc, cont["y"] + g["ty"] * sc

    def conv(r):                                   # screen box -> diagram coordinates
        return ((r["bx"] - offx) / sc - PAD_X, (r["by"] - offy) / sc - PAD_Y,
                (r["bx"] - offx + r["bw"]) / sc + PAD_X, (r["by"] - offy + r["bh"]) / sc + PAD_Y)

    planned = planned or {}
    errs, warns = [], []

    def bad(check, msg, edge=None, other=None):
        errs.append({"check": check, "msg": msg, "edge": edge, "other": other, "hint": HINTS.get(check, "")})

    def warn(check, msg, edge=None, other=None):
        warns.append({"check": check, "msg": msg, "edge": edge, "other": other, "hint": HINTS.get(check, "")})

    # ---- what counts as a node: the planned ones; without a plan, every labelled box and every
    #      vertex an edge is attached to (decorative cells of this tool carry a "_" id prefix)
    pnodes = {n["id"] for n in planned.get("nodes", [])}
    incident = {e.get("src") for e in g["edges"]} | {e.get("dst") for e in g["edges"]}

    def is_real(n):
        if pnodes:
            return n["id"] in pnodes
        return not _decorative(n["id"]) and not _legacy_decorative(n["id"]) and (bool(n.get("text", "").strip()) or n["id"] in incident)

    real = [n for n in g["nodes"] if is_real(n)]
    nboxes = [(n["id"], (n["sx"], n["sy"], n["sx"] + n["sw"], n["sy"] + n["sh"])) for n in real]
    edges = []
    for e in g["edges"]:
        if len(e["pts"]) < 2 or _decorative(e["id"]):
            continue
        lab = e.get("label")
        edges.append({"id": e["id"], "src": e.get("src"), "dst": e.get("dst"), "text": e.get("text") or "",
                      "pts": [(p["x"], p["y"]) for p in e["pts"]], "lab": conv(lab) if lab else None,
                      "labc": (lab["cx"], lab["cy"]) if lab and lab.get("cx") is not None else None,
                      "rp": [(p["x"], p["y"]) for p in e.get("rp") or []],
                      "js": e.get("jumpStyle"), "nj": bool(e.get("noJump"))})
    byid = {e["id"]: e for e in edges}

    # ---- 0) plan vs engine
    for pe in planned.get("edges", []):
        e = byid.get(pe["id"])
        if e is None:
            bad("missing/edge", "规划里的连线 %s 在引擎输出里不存在" % pe["id"], pe["id"])
            continue
        if pe.get("label") and pe.get("lc"):
            if e["labc"] is None:
                bad("missing/label", "规划里有说明，引擎没有渲染出来：%s（%s）" % (pe["id"], _short(pe["label"])), pe["id"])
            elif abs(e["labc"][0] - pe["lc"][0]) > 1.5 or abs(e["labc"][1] - pe["lc"][1]) > 1.5:
                bad("drift/label", "说明位置偏移：%s（%s）规划 %s，引擎 %s"
                    % (pe["id"], _short(pe["label"]), [round(x, 1) for x in pe["lc"]], [round(x, 1) for x in e["labc"]]), pe["id"])
        pp = [tuple(p) for p in pe["pts"]]
        if len(pp) != len(e["pts"]) or any(abs(a[0] - b[0]) > 1.5 or abs(a[1] - b[1]) > 1.5 for a, b in zip(pp, e["pts"])):
            bad("drift/edge", "连线走向偏移：%s（%s）规划 %s，引擎 %s"
                % (pe["id"], _short(pe.get("label")), [(round(a), round(b)) for a, b in pp], [(round(a), round(b)) for a, b in e["pts"]]), pe["id"])
        if pe.get("label") and e["lab"]:
            lw, lh = pe["ls"]
            if e["lab"][2] - e["lab"][0] > lw + 1.5 or e["lab"][3] - e["lab"][1] > lh + 1.5:
                warn("label/size", "说明实际比规划的大：%s（%s）实际 %.0fx%.0f，规划 %.0fx%.0f"
                     % (pe["id"], _short(pe["label"]), e["lab"][2] - e["lab"][0], e["lab"][3] - e["lab"][1], lw, lh), pe["id"])

    labs = [(e["id"], e["lab"], e["text"]) for e in edges if e["lab"]]
    if len(edges) > MAX_PAIRWISE_EDGES:
        warns.append({"check": "audit/skipped", "edge": None, "other": None, "hint": "",
                      "msg": "连线超过 %d 条，已跳过两两相交与跨线检查" % MAX_PAIRWISE_EDGES})
        edges = edges[:MAX_PAIRWISE_EDGES]
    # ---- 1) label vs label
    for i in range(len(labs)):
        for j in range(i + 1, len(labs)):
            if overlap_box(labs[i][1], labs[j][1], pad=1.5):
                bad("label/label", "两条连线的说明重叠：%s（%s）与 %s（%s）" % (labs[i][0], _short(labs[i][2]), labs[j][0], _short(labs[j][2])),
                    labs[i][0], labs[j][0])
    # ---- 2) label vs node
    for (eid, lb, tx) in labs:
        for (nid, nb) in nboxes:
            if overlap_box(lb, nb, pad=0.5):
                bad("label/node", "连线说明压到节点：%s（%s）压住 %s" % (eid, _short(tx), nid), eid, nid)
    # ---- 3) label vs edge
    for (eid, lb, tx) in labs:
        me = byid[eid]
        for e in edges:
            pts = e["pts"]
            for k in range(len(pts) - 1):
                if not seg_box(pts[k], pts[k + 1], lb):
                    continue
                if e["id"] == eid:
                    c = me["labc"]
                    if c is None or not seg_box(pts[k], pts[k + 1], (c[0] - EPS, c[1] - EPS, c[0] + EPS, c[1] + EPS)):
                        bad("label/own-edge", "连线说明盖住了自己的拐角：%s（%s）第 %d 段" % (eid, _short(tx), k), eid)
                else:
                    bad("label/edge", "连线说明被其他连线穿过：%s（%s）被 %s（%s）穿过" % (eid, _short(tx), e["id"], _short(e["text"])), eid, e["id"])
    # ---- 4) edge vs node
    for e in edges:
        pts = e["pts"]
        for (nid, nb) in nboxes:
            inner = (nb[0] + 1.5, nb[1] + 1.5, nb[2] - 1.5, nb[3] - 1.5)
            for k in range(len(pts) - 1):
                if seg_box(pts[k], pts[k + 1], inner) and not (on_border(pts[k], nb) or on_border(pts[k + 1], nb)):
                    bad("edge/node", "连线穿过节点：%s（%s）穿过 %s（第 %d 段）" % (e["id"], _short(e["text"]), nid, k), e["id"], nid)
                    break
    # ---- 5) edge vs edge collinear (edges of one hub may legitimately share a trunk)
    for i in range(len(edges)):
        for j in range(i + 1, len(edges)):
            a, b = edges[i], edges[j]
            mates = (a["src"] and b["src"] and (a["src"] == b["src"] or a["dst"] == b["dst"]))
            if mates:
                continue
            for k in range(len(a["pts"]) - 1):
                for m in range(len(b["pts"]) - 1):
                    p, q, r, s = a["pts"][k], a["pts"][k + 1], b["pts"][m], b["pts"][m + 1]
                    if h(p, q) and h(r, s) and abs(p[1] - r[1]) < EPS and \
                            min(max(p[0], q[0]), max(r[0], s[0])) > max(min(p[0], q[0]), min(r[0], s[0])) + 1.5:
                        bad("edge/edge-collinear", "两条不相关的连线共线重叠：%s（%s）与 %s（%s），y=%g"
                            % (a["id"], _short(a["text"]), b["id"], _short(b["text"]), p[1]), a["id"], b["id"])
                    if v(p, q) and v(r, s) and abs(p[0] - r[0]) < EPS and \
                            min(max(p[1], q[1]), max(r[1], s[1])) > max(min(p[1], q[1]), min(r[1], s[1])) + 1.5:
                        bad("edge/edge-collinear", "两条不相关的连线共线重叠：%s（%s）与 %s（%s），x=%g"
                            % (a["id"], _short(a["text"]), b["id"], _short(b["text"]), p[0]), a["id"], b["id"])
    # ---- 6) node text overflow
    for n in real:
        t = n.get("textrect")
        if t and n["sw"] > 0 and (t["bw"] > n["bw"] + 1 or t["bh"] > n["bh"] + 1):
            warn("node/text-overflow", "节点文字溢出：%s（%s）文字 %dx%d，节点 %dx%d"
                 % (n["id"], _short(n.get("text"), 16), t["bw"], t["bh"], n["bw"], n["bh"]), n["id"])

    # ---- 7) line jumps the engine actually drew
    linked = [e for e in edges if e["src"]]
    ids = [e["id"] for e in linked]
    pts = {e["id"]: _snap(e["pts"]) for e in linked}
    rp = {e["id"]: e["rp"] for e in linked}
    js = {e["id"]: e["js"] for e in linked}
    crossings, n_arc, n_plain = [], 0, 0
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            for (p, q) in zip(pts[a], pts[a][1:]):
                for (r, s) in zip(pts[b], pts[b][1:]):
                    pt = _xsect(p, q, r, s)
                    if pt is None:
                        continue
                    if min(dist(p, pt), dist(q, pt)) > 0.6 and min(dist(r, pt), dist(s, pt)) > 0.6:
                        crossings.append((a, b, pt))
    for (a, b, pt) in crossings:
        ea = any(dist(x, pt) < 1.0 for x in rp[a])
        eb = any(dist(x, pt) < 1.0 for x in rp[b])
        if ea and eb:
            bad("jump/double", "交叉处两道跨线（会叠成气泡）：位置 %s，%s 与 %s" % ([round(x) for x in pt], a, b), a, b)
        elif ea or eb:
            n_arc += 1
        else:
            n_plain += 1
    for a in ids:
        for x in rp[a]:
            if not any(dist(x, pt) < 1.0 for (u, w, pt) in crossings if u == a or w == a):
                bad("jump/unplanned", "计划外的跨线：%s 在 %s（jumpStyle=%s）" % (a, [round(t) for t in x], js[a]), a)
    for a in ids:
        if js[a] and js[a] not in ("arc", "gap", "sharp", "line"):
            bad("jump/style", "jumpStyle 取值无效：%s 的 %s" % (a, js[a]), a)
    return {"index": int(page.get("index", 0)), "name": page.get("name", ""), "nodes": len(real), "edges": len(edges),
            "labels": len(labs), "errors": errs, "warnings": warns, "crossings": len(crossings),
            "with_jump": n_arc, "plain": n_plain, "jumping_edges": sum(1 for a in ids if js[a]),
            "planned": bool(planned.get("edges")), "render_errors": page.get("errors") or []}


def audit(data: dict, plan: Optional[dict] = None) -> dict:
    """data: render output ({page index: {...}}) | plan: {page index: plan} from the build (optional)."""
    plan = plan or {}
    pages = []
    for key in sorted(data, key=lambda k: int(k)):
        page = dict(data[key])
        page["index"] = int(key)
        if page.get("error"):                          # the engine could not show this page
            pages.append({"index": int(key), "name": page.get("name", ""), "nodes": 0, "edges": 0, "labels": 0,
                          "errors": [{"check": "render/failed", "msg": page["error"], "edge": None, "other": None,
                                      "hint": HINTS["render/failed"]}],
                          "warnings": [], "crossings": 0, "with_jump": 0, "plain": 0, "jumping_edges": 0,
                          "planned": False, "render_errors": []})
            continue
        pages.append(audit_page(page, plan.get(key)))
    return {"pages": pages,
            "errors": sum(len(p["errors"]) for p in pages),
            "warnings": sum(len(p["warnings"]) for p in pages),
            "crossings": sum(p["crossings"] for p in pages),
            "with_jump": sum(p["with_jump"] for p in pages)}


def format_page(p: dict, max_show: int = 30) -> List[str]:
    out = ["第 %d 页「%s」：%d 节点 / %d 连线 / %d 条说明 -> 错误 %d，警告 %d%s"
           % (p["index"] + 1, p["name"], p["nodes"], p["edges"], p["labels"], len(p["errors"]), len(p["warnings"]),
              "" if p["planned"] else "（没有规划文件：只检查了引擎输出本身）")]
    if p["crossings"] or p["jumping_edges"]:
        out.append("   交叉 %d 处：有且仅有一道跨线 %d，无跨线 %d；带跨线样式的连线 %d 条"
                   % (p["crossings"], p["with_jump"], p["plain"], p["jumping_edges"]))
    for e in p["errors"][:max_show]:
        out.append("   错误 [%s] %s" % (e["check"], e["msg"]))
    if len(p["errors"]) > max_show:
        out.append("   …… 还有 %d 条错误未列出（--json 可看全部）" % (len(p["errors"]) - max_show))
    for w in p["warnings"][:max_show]:
        out.append("   警告 [%s] %s" % (w["check"], w["msg"]))
    if len(p["warnings"]) > max_show:
        out.append("   …… 还有 %d 条警告未列出" % (len(p["warnings"]) - max_show))
    return out
