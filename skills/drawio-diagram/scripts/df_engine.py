#!/usr/bin/env python3
"""draw.io diagram engine: spec -> geometry -> XML.

Pipeline (all deterministic, no LLM involved):
  1. grid layout      nodes sit on a column (= lane) x row grid; a row grows when a node needs ports
  2. port assignment  every edge gets its own anchor on both nodes (>= 20px apart)
  3. routing          A* orthogonal router on a 10px grid: avoids nodes, discourages crossings,
                      lets edges of one hub share a vertical trunk
  4. labels           every edge label is placed on a stretch of its own edge where it touches
                      nothing else (no other line, label or node)
  5. line jumps       exactly one of two crossing edges hops (draw.io jumpStyle / noJump rules)
  6. XML              uncompressed draw.io XML, one <diagram> per page

The geometry is meant to be re-checked against the real diagrams.net engine (df_render + df_verify).
The semantic work - which nodes and edges exist, which lane and row a node gets - is done by the
caller (the model writes a YAML spec, see df_spec.py).
"""
from __future__ import annotations

import copy
import heapq
import itertools
import json
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

G = 10            # router grid step (px)
CLEAR = 15        # keep lines at least this far from node borders
LABEL_H = 22      # one label line (incl. padding)


# --------------------------------------------------------------------------- text metrics
# Arial / Helvetica advance widths (em) - what draw.io uses for fontSize=11 labels.
_ARIAL = {
    " ": .278, "!": .278, '"': .355, "#": .556, "$": .556, "%": .889, "&": .667, "'": .191, "(": .333, ")": .333,
    "*": .389, "+": .584, ",": .278, "-": .333, ".": .278, "/": .278, ":": .278, ";": .278, "<": .584, "=": .584,
    ">": .584, "?": .556, "@": 1.015, "[": .278, "\\": .278, "]": .278, "^": .469, "_": .556, "`": .333,
    "{": .334, "|": .26, "}": .334, "~": .584,
    "A": .667, "B": .667, "C": .722, "D": .722, "E": .667, "F": .611, "G": .778, "H": .722, "I": .278, "J": .5,
    "K": .667, "L": .556, "M": .833, "N": .722, "O": .778, "P": .667, "Q": .778, "R": .722, "S": .667, "T": .611,
    "U": .722, "V": .667, "W": .944, "X": .667, "Y": .667, "Z": .611,
    "a": .556, "b": .556, "c": .5, "d": .556, "e": .556, "f": .278, "g": .556, "h": .556, "i": .222, "j": .222,
    "k": .5, "l": .222, "m": .833, "n": .556, "o": .556, "p": .556, "q": .556, "r": .333, "s": .5, "t": .278,
    "u": .556, "v": .5, "w": .722, "x": .5, "y": .5, "z": .5,
}


def text_width(text: str, size: int = 11) -> float:
    w = 0.0
    for ch in text:
        if ch in _ARIAL:
            w += size * _ARIAL[ch]
        elif ord(ch) > 0x2E7F:          # CJK / full-width punctuation
            w += size
        elif ch in "→←↑↓":
            w += size          # drawn with a CJK fallback font: full width
        elif ch in "·×":
            w += size * 0.6
        else:
            w += size * 0.6
    return w


def label_lines(text: str) -> List[str]:
    return text.split("\n") if text else []


LABEL_PAD_X, LABEL_PAD_Y = 4.0, 3.4     # draw.io: 2px spacing + background border


def label_size(text: str) -> Tuple[float, float]:
    """Visible (white) box of an edge label."""
    lines = label_lines(text)
    return (max(text_width(l) for l in lines) + 2 * LABEL_PAD_X, len(lines) * (13.2 + 2 * LABEL_PAD_Y))


# --------------------------------------------------------------------------- model
@dataclass
class Node:
    id: str
    title: str
    col: int
    row: int
    kind: str = "biz"            # source|access|channel|biz|common|data|external|agent
    sub: str = ""                # second line (ports / role)
    rowspan: int = 1
    fill: Optional[str] = None   # optional colour override, else theme
    stroke: Optional[str] = None
    pinned: bool = False         # keep this row when the page uses automatic ordering
    # filled by the layout
    x: float = 0
    y: float = 0
    w: float = 0
    h: float = 0
    ports: Dict[str, List["Edge"]] = field(default_factory=lambda: {"e": [], "w": [], "n": [], "s": []})

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


@dataclass
class Edge:
    id: str
    src: str
    dst: str
    label: str = ""
    kind: str = "rpc"            # http|rpc|kafka|tcp|store|event
    exit: Optional[str] = None   # force exit side  (e/w/n/s)
    entry: Optional[str] = None  # force entry side
    zone: str = "auto"           # where to put the label: auto|src|dst   (as written in the spec)
    zone_eff: str = "auto"       # zone used by the layout (auto -> src / dst for hub edges, set by build_page)
    order: int = 0               # routing order (smaller is routed first)
    both: bool = False           # arrow heads on both ends (consume / produce, long connection ...)
    jump: bool = False           # this edge draws a line jump where it crosses other edges
    no_jump: bool = False        # other edges do not "jump over" this one (draw.io noJump=1)
    # results
    exit_side: str = "e"
    entry_side: str = "w"
    pa: Optional[Tuple[float, float]] = None     # anchor on the source
    pb: Optional[Tuple[float, float]] = None     # anchor on the target
    pts: List[Tuple[float, float]] = field(default_factory=list)
    label_pos: Optional[Tuple[float, float]] = None
    label_size: Tuple[float, float] = (0, 0)
    problems: List[str] = field(default_factory=list)


@dataclass
class Band:
    """A background strip (no border) used to group nodes visually."""
    title: str
    x: float
    y: float
    w: float
    h: float
    fill: str = "#EEF3F9"
    lane: bool = False           # True for the bands apply_lanes() derives from the lanes (rebuilt on every build)


@dataclass
class Page:
    name: str
    title: str
    subtitle: str = ""
    nodes: List[Node] = field(default_factory=list)
    edges: List[Edge] = field(default_factory=list)
    bands: List[Band] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    col_titles: Dict[int, str] = field(default_factory=dict)
    band_fill: Dict[int, str] = field(default_factory=dict)   # column -> background colour
    geom: Dict[str, float] = field(default_factory=dict)      # extra layout knobs (col_w, gutter, ...)
    lanes: List["Lane"] = field(default_factory=list)        # column index == position in this list
    theme: "Theme" = field(default_factory=lambda: default_theme())
    auto_row_order: bool = False         # let auto_order() swap neighbouring single-row nodes before layout
    jump_style: Optional[str] = None     # "arc" | "gap" | "sharp" (draw.io line jumps), None = no jumps
    jump_size: float = 12.0


# --------------------------------------------------------------------------- theme
@dataclass
class Lane:
    """One vertical band of the diagram (a semantic layer).  Its index in Page.lanes is the column."""
    id: str
    title: str = ""
    fill: Optional[str] = None      # background colour; None -> theme.lane_fill[kind] -> neutral grey
    kind: Optional[str] = None


@dataclass
class Theme:
    """Colours and legend texts.  kinds / edge_types keep their insertion order - it is the legend order."""
    name: str = "default"
    kinds: Dict[str, Tuple[str, str]] = field(default_factory=dict)                # kind -> (fill, stroke)
    kind_legend: Dict[str, str] = field(default_factory=dict)                     # kind -> legend text ("" = no entry)
    edge_types: Dict[str, Tuple[str, float, bool]] = field(default_factory=dict)  # type -> (color, width, dashed)
    edge_legend: Dict[str, str] = field(default_factory=dict)                     # type -> legend text ("" = no entry)
    lane_fill: Dict[str, str] = field(default_factory=dict)                       # kind -> lane background colour
    default_kind: str = "biz"
    default_edge: str = "rpc"
    jump_legend: str = "跨线：两条连线在此交叉，互不相连"
    legend_title: str = "图例"
    notes_title: str = "说明"

    def kind_style(self, kind: str) -> Tuple[str, str]:
        return self.kinds.get(kind) or self.kinds[self.default_kind]

    def edge_style(self, kind: str) -> Tuple[str, float, bool]:
        return self.edge_types.get(kind) or self.edge_types[self.default_edge]


# the built-in theme (same content as ../styles/default.yaml); keep the two in sync - tests/check.py does
BUILTIN_THEME = {
    "name": "default",
    "kinds": {
        "access":   {"fill": "#DAE8FC", "stroke": "#6C8EBF", "legend": "接入层"},
        "biz":      {"fill": "#FFE6CC", "stroke": "#D79B00", "legend": "核心组件"},
        "channel":  {"fill": "#D5E8D4", "stroke": "#82B366", "legend": "通道组件"},
        "agent":    {"fill": "#D5E8D4", "stroke": "#82B366", "legend": "采集端"},
        "common":   {"fill": "#F5F5F5", "stroke": "#666666", "legend": "依赖 / 公共组件"},
        "data":     {"fill": "#FFF2CC", "stroke": "#D6B656", "legend": "数据存储"},
        "source":   {"fill": "#E1D5E7", "stroke": "#9673A6", "legend": "调用方"},
        "external": {"fill": "#F8CECC", "stroke": "#B85450", "legend": "外部系统"},
    },
    "edge_types": {
        "http":  {"color": "#6C8EBF", "width": 1.6, "dashed": False, "legend": "HTTP 调用"},
        "rpc":   {"color": "#595959", "width": 1.2, "dashed": False, "legend": "RPC / gRPC 同步调用"},
        "kafka": {"color": "#9673A6", "width": 1.4, "dashed": True, "legend": "消息队列（生产 / 消费）"},
        "tcp":   {"color": "#82B366", "width": 2.2, "dashed": False, "legend": "TCP 长连接"},
        "store": {"color": "#D6B656", "width": 1.4, "dashed": False, "legend": "数据读写"},
        "event": {"color": "#B85450", "width": 1.3, "dashed": True, "legend": "事件 / 通知（异步）"},
    },
    "lane_fill": {
        "access": "#E9F0FA", "biz": "#FDEBD6", "channel": "#E6F2E4", "agent": "#E6F2E4", "common": "#EEF2F5",
        "data": "#FFF6CC", "source": "#F3EDF7", "external": "#F6F1F8",
    },
}


def theme_from_dict(d: Optional[dict], base: Optional[dict] = None) -> Theme:
    """Theme from a parsed styles file.  Every missing section falls back to the built-in theme
    (or to `base` when given)."""
    src = dict(BUILTIN_THEME if base is None else base)
    d = d or {}
    for k in ("name", "default_kind", "default_edge", "jump_legend", "legend_title", "notes_title"):
        if d.get(k) is not None:
            src[k] = d[k]
    for sec in ("kinds", "edge_types", "lane_fill"):
        if isinstance(d.get(sec), dict) and d[sec]:
            src[sec] = d[sec]
    t = Theme(
        name=str(src.get("name", "default")),
        kinds={k: (str(v["fill"]), str(v["stroke"])) for k, v in src["kinds"].items()},
        kind_legend={k: str(v.get("legend", "")) for k, v in src["kinds"].items()},
        edge_types={k: (str(v["color"]), float(v["width"]), bool(v.get("dashed", False)))
                    for k, v in src["edge_types"].items()},
        edge_legend={k: str(v.get("legend", "")) for k, v in src["edge_types"].items()},
        lane_fill={k: str(v) for k, v in (src.get("lane_fill") or {}).items()},
        default_kind=str(src.get("default_kind", "biz")),
        default_edge=str(src.get("default_edge", "rpc")),
        jump_legend=str(src.get("jump_legend", Theme.jump_legend)),
        legend_title=str(src.get("legend_title", Theme.legend_title)),
        notes_title=str(src.get("notes_title", Theme.notes_title)),
    )
    if t.default_kind not in t.kinds:
        t.default_kind = next(iter(t.kinds))
    if t.default_edge not in t.edge_types:
        t.default_edge = next(iter(t.edge_types))
    return t


def default_theme() -> Theme:
    return theme_from_dict(None)


# --------------------------------------------------------------------------- layout
class Layout:
    """Grid geometry: fixed column widths/gutters; a row grows when it hosts a port-heavy node."""

    def __init__(self, page: Page, col_w: float = 210, gutter: float = 240,
                 row_h: float = 50, row_gap: float = 60, left: float = 40, top: float = 134):
        self.page = page
        self.col_w = round(col_w / G) * G
        self.gutter = round(gutter / G) * G
        self.row_h = round(row_h / G) * G
        self.row_gap = round(row_gap / G) * G
        self.left = math.ceil(left / G) * G          # everything on the 10px grid ...
        self.top = math.ceil(top / G) * G            # ... so that port lattices never lose a slot
        self.nodes: Dict[str, Node] = {}
        self.cols: Dict[int, float] = {}
        self.row_tops: Dict[int, float] = {}
        self.row_h_eff: Dict[int, float] = {}
        self.width = 0
        self.height = 0

    def place(self):
        p = self.page
        self.nodes = {n.id: n for n in p.nodes}
        used_cols = sorted({n.col for n in p.nodes})
        x = self.left
        for c in used_cols:
            self.cols[c] = x
            x += self.col_w + self.gutter
        self.width = x - self.gutter + self.left
        max_row = max(n.row + n.rowspan - 1 for n in p.nodes)
        y = self.top
        for r in range(max_row + 1):
            self.row_tops[r] = y
            need = self.row_h
            for n in p.nodes:
                if n.rowspan == 1 and n.row == r:
                    k = max(len(n.ports["e"]), len(n.ports["w"]))
                    need = max(need, self._h_for_ports(k))
            self.row_h_eff[r] = need
            y += need + self.row_gap
        self.height = y - self.row_gap + 40
        for n in p.nodes:
            n.x = self.cols[n.col]
            n.w = self.col_w
            n.y = self.row_tops[n.row]
            end = n.row + n.rowspan - 1
            n.h = self.row_tops[end] + self.row_h_eff[end] - n.y
        return self

    @staticmethod
    def _h_for_ports(k: int) -> float:
        return max(50.0, 20.0 * k)   # 10 + 20*(k-1) + 10: every port 20px apart

    def col_x(self, c: int, align: str = "left") -> float:
        v = self.cols[c]
        return {"left": v, "center": v + self.col_w / 2, "right": v + self.col_w}[align]

    def node_bottom(self) -> float:
        return max(n.y + n.h for n in self.page.nodes)


# --------------------------------------------------------------------------- geometry helpers
def _dist(p, q) -> float:
    return abs(p[0] - q[0]) + abs(p[1] - q[1])


def seg_intersect_box(p, q, box) -> bool:
    x0, y0, x1, y1 = box
    if abs(p[1] - q[1]) < 1e-6:
        if p[1] < y0 - 1e-6 or p[1] > y1 + 1e-6:
            return False
        return max(min(p[0], q[0]), x0) <= min(max(p[0], q[0]), x1)
    if abs(p[0] - q[0]) < 1e-6:
        if p[0] < x0 - 1e-6 or p[0] > x1 + 1e-6:
            return False
        return max(min(p[1], q[1]), y0) <= min(max(p[1], q[1]), y1)
    return False


def boxes_overlap(a, b) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _seg_contains(p, q, c) -> bool:
    if abs(p[1] - q[1]) < 1e-6:
        return abs(c[1] - p[1]) < 1e-6 and min(p[0], q[0]) - 1e-6 <= c[0] <= max(p[0], q[0]) + 1e-6
    if abs(p[0] - q[0]) < 1e-6:
        return abs(c[0] - p[0]) < 1e-6 and min(p[1], q[1]) - 1e-6 <= c[1] <= max(p[1], q[1]) + 1e-6
    return False


def _dist_along(pts, c) -> float:
    acc = 0.0
    for p, q in zip(pts, pts[1:]):
        if _seg_contains(p, q, c):
            return acc + _dist(p, c)
        acc += _dist(p, q)
    return acc


def along_fraction(pts, c) -> float:
    """Arc-length fraction (0..1) of point c on polyline pts - this is what draw.io uses for edge labels."""
    total = sum(_dist(p, q) for p, q in zip(pts, pts[1:]))
    return _dist_along(pts, c) / total if total else 0.0


# --------------------------------------------------------------------------- router
DIRS = {"e": (1, 0), "w": (-1, 0), "n": (0, -1), "s": (0, 1)}
OPP = {"e": "w", "w": "e", "n": "s", "s": "n"}


class Router:
    CROSS = 80           # crossing an unrelated line (= 8 grid steps of detour)
    PARALLEL = 24        # running within one grid step of an unrelated line
    OVERLAP = 2600       # collinear overlap with an unrelated line (forbidden in practice)
    SHARE = -3           # collinear overlap with a line of the same hub (shared trunk)
    PORT_ROW = 500      # running along the row in front of somebody else's port
    TURN = 80

    def __init__(self, layout: Layout):
        self.L = layout
        self.nx = int(layout.width // G) + 8
        self.ny = int(layout.height // G) + 8
        self.blocked = set()
        for n in layout.nodes.values():
            self._block(n)
        self.occ: Dict[Tuple[int, int], List[Tuple[str, str, str, str]]] = {}
        # rows right in front of a port belong to that port's edge: other edges must not run
        # along them (they would overlap the short stub with which the edge leaves its node)
        self.res_h: Dict[Tuple[int, int], List[str]] = {}
        self.res_v: Dict[Tuple[int, int], List[str]] = {}
        for n in layout.nodes.values():
            for side, es in n.ports.items():
                for e in es:
                    anc = e.pa if e.src == n.id else e.pb
                    if anc is None:
                        continue
                    ix, iy = int(round(anc[0] / G)), int(round(anc[1] / G))
                    if side in "ew":
                        dx = 1 if side == "e" else -1
                        for k in range(2, 5):
                            self.res_h.setdefault((ix + dx * k, iy), []).append(e.id)
                    else:
                        dy = 1 if side == "s" else -1
                        for k in range(2, 5):
                            self.res_v.setdefault((ix, iy + dy * k), []).append(e.id)

    def _block(self, n: Node):
        x0, y0, x1, y1 = n.x - CLEAR, n.y - CLEAR, n.x + n.w + CLEAR, n.y + n.h + CLEAR
        for ix in range(int(math.floor(x0 / G)), int(math.ceil(x1 / G))):
            for iy in range(int(math.floor(y0 / G)), int(math.ceil(y1 / G))):
                cx, cy = (ix + 0.5) * G, (iy + 0.5) * G
                if x0 <= cx <= x1 and y0 <= cy <= y1:
                    self.blocked.add((ix, iy))

    # ------------------------------------------------------------------ ports
    @staticmethod
    def side_range(n: Node, side: str) -> Tuple[float, float]:
        """First/last grid coordinate usable by a port on a side (10px kept free at the corners)."""
        horiz_side = side in ("e", "w")
        base, length = (n.y, n.h) if horiz_side else (n.x, n.w)
        lo = math.ceil((base + 10) / G) * G
        hi = math.floor((base + length - 10) / G) * G
        return lo, hi

    @classmethod
    def side_positions(cls, n: Node, side: str, total: int) -> List[float]:
        """Grid coordinates a side can offer (>= 20px apart)."""
        lo, hi = cls.side_range(n, side)
        if total >= 3:
            return [lo + 20 * i for i in range((int(hi - lo) // 20) + 1)]
        return list(range(int(lo), int(hi) + 1, 10))

    @staticmethod
    def anchor(n: Node, side: str, v: float) -> Tuple[float, float]:
        if side == "e":
            return (n.x + n.w, v)
        if side == "w":
            return (n.x, v)
        if side == "n":
            return (v, n.y)
        return (v, n.y + n.h)

    def _stub(self, p: Tuple[float, float], d: str) -> Tuple[int, int]:
        dx, dy = DIRS[d]
        ix, iy = int(round(p[0] / G)), int(round(p[1] / G))
        guard = 0
        while (ix, iy) in self.blocked and guard < 40:
            ix, iy = ix + dx, iy + dy
            guard += 1
        return (ix, iy)

    # ------------------------------------------------------------------ costs
    def _cell_cost(self, cell, orient: str, src: str, dst: str, eid: str = "") -> float:
        cost = 0.0
        res = self.res_h if orient == "h" else self.res_v
        owners = res.get(cell)
        if owners and eid not in owners:
            cost += self.PORT_ROW
        for (o, uid, s, d) in self.occ.get(cell, ()):
            same = (s == src or d == dst)
            if o == orient:
                # edges of one hub may share the vertical *trunk*; horizontal branches/twigs stay
                # separate so that every edge keeps a stretch of its own for its label
                cost += (self.SHARE if o == "v" else self.OVERLAP) if same else self.OVERLAP
            else:
                cost += 0 if same else self.CROSS
        return cost

    def _side_cost(self, cell, orient: str, src: str, dst: str) -> float:
        (ix, iy) = cell
        cost = 0.0
        for d in ((0, 1), (0, -1)) if orient == "h" else ((1, 0), (-1, 0)):
            c2 = (ix + d[0], iy + d[1])
            for (o, uid, s, dd) in self.occ.get(c2, ()):
                if o == orient and not (s == src or dd == dst):
                    cost += self.PARALLEL
        return cost

    # ------------------------------------------------------------------ routing
    def route(self, e: Edge) -> Optional[List[Tuple[float, float]]]:
        pa, pb = e.pa, e.pb
        sa, sb = self._stub(pa, e.exit_side), self._stub(pb, e.entry_side)
        path = self._astar(sa, e.exit_side, sb, e.entry_side, e)
        if path is None:
            return None
        raw = [pa] + [(ix * G, iy * G) for (ix, iy) in path] + [pb]
        return self._simplify(raw)

    def _far_x(self, col: int, side: str) -> float:
        """Far end of the gutter next to a column (where a trunk for stacked sources should live)."""
        cols = sorted(self.L.cols)
        i = cols.index(col)
        if side == "e":
            return self.L.cols[cols[i + 1]] - 30 if i + 1 < len(cols) else self.L.cols[col] + self.L.col_w + self.L.gutter
        return self.L.cols[cols[i - 1]] + self.L.col_w + 30 if i > 0 else self.L.left

    def _astar(self, start, start_dir, goal, goal_dir, e: Edge):
        ns, nd = self.L.nodes[e.src], self.L.nodes[e.dst]
        pad = 360
        x0, y0 = max(int((min(ns.x, nd.x) - pad) // G), 0), max(int((min(ns.y, nd.y) - pad) // G), 0)
        x1 = min(int((max(ns.x + ns.w, nd.x + nd.w) + pad) // G), self.nx - 1)
        y1 = min(int((max(ns.y + ns.h, nd.y + nd.h) + pad) // G), self.ny - 1)
        blocked = self.blocked

        # tie-breaker: put the trunk next to the busier end so that labels get room on the other side
        #   fan-out (source is a hub): trunk next to the source, long labelled branches to the targets
        #   fan-in  (target is a hub): trunk next to the target, long labelled twigs from the sources
        #   stacked in one column: the trunk goes to the far end of the gutter (away from the sources)
        fan_out = len(self.L.nodes[e.src].ports[e.exit_side]) >= 3
        fan_in = len(self.L.nodes[e.dst].ports[e.entry_side]) >= 3
        same_col = ns.col == nd.col
        pref_x, bias = None, 0.0
        if fan_in and same_col:
            # stacked sources feeding one target: the trunk sits at the far end of the gutter,
            # whatever the source itself is (otherwise the twigs are too short for labels)
            pref_x = self._far_x(nd.col, e.entry_side)
        elif fan_out and not fan_in:
            pref_x = self._far_x(ns.col, e.exit_side) if same_col else \
                ((ns.x + ns.w) if e.exit_side == "e" else ns.x)
        elif fan_in and not fan_out:
            pref_x = self._far_x(nd.col, e.entry_side) if same_col else \
                (nd.x if e.entry_side == "w" else (nd.x + nd.w))
        if pref_x is not None:
            bias = 2.5      # per vertical cell per grid step of distance: dominates crossing / detour costs

        h = lambda c: (abs(c[0] - goal[0]) + abs(c[1] - goal[1])) * G
        tick = itertools.count()
        heap = [(h(start), next(tick), 0, start, start_dir)]
        best = {(start, start_dir): 0}
        came = {}
        found = None
        while heap:
            f, _, g, cur, d0 = heapq.heappop(heap)
            if cur == goal:
                found = (cur, d0)
                break
            if g > best.get((cur, d0), 1e18) + 1e-9:
                continue
            for d, (dx, dy) in DIRS.items():
                if d == OPP.get(d0):
                    continue
                nxt = (cur[0] + dx, cur[1] + dy)
                if not (x0 <= nxt[0] <= x1 and y0 <= nxt[1] <= y1):
                    continue
                if nxt in blocked:
                    continue
                orient = "h" if dx else "v"
                ng = g + G
                if d != d0:
                    ng += self.TURN
                ng += self._cell_cost(nxt, orient, e.src, e.dst, e.id)
                ng += self._side_cost(nxt, orient, e.src, e.dst)
                if bias and orient == "v":
                    ng += bias * abs(nxt[0] * G - pref_x) / G
                key = (nxt, d)
                if ng < best.get(key, 1e18) - 1e-9:
                    best[key] = ng
                    came[key] = (cur, d0)
                    heapq.heappush(heap, (ng + h(nxt), next(tick), ng, nxt, d))
        if found is None:
            return None
        path = []
        cur = found
        while cur in came:
            path.append(cur[0])
            cur = came[cur]
        path.append(start)
        path.reverse()
        return path

    @staticmethod
    def _simplify(pts):
        res = [pts[0]]
        for p in pts[1:]:
            q = res[-1]
            if abs(p[0] - q[0]) < 1e-6 and abs(p[1] - q[1]) < 1e-6:
                continue
            res.append(p)
        out = [res[0]]
        for i in range(1, len(res) - 1):
            a, b, c = out[-1], res[i], res[i + 1]
            if (a[0] == b[0] == c[0]) or (a[1] == b[1] == c[1]):
                continue
            out.append(b)
        out.append(res[-1])
        return [(float(x), float(y)) for x, y in out]

    def register(self, e: Edge):
        pts = e.pts
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if abs(y0 - y1) < 1e-6:
                iy = int(round(y0 / G))
                for ix in range(int(round(min(x0, x1) / G)), int(round(max(x0, x1) / G)) + 1):
                    self.occ.setdefault((ix, iy), []).append(("h", e.id, e.src, e.dst))
            elif abs(x0 - x1) < 1e-6:
                ix = int(round(x0 / G))
                for iy in range(int(round(min(y0, y1) / G)), int(round(max(y0, y1) / G)) + 1):
                    self.occ.setdefault((ix, iy), []).append(("v", e.id, e.src, e.dst))


# --------------------------------------------------------------------------- port assignment
def assign_ports(L: "Layout", edges: List[Edge]):
    """Choose the exact anchor of every edge on its two nodes.

    Pass 1 tries to give horizontally (or vertically) neighbouring nodes the *same*
    coordinate so that the edge is a straight line.  Pass 2 gives the remaining edges
    the free slot closest to their natural position.  Slots are >= 20px apart.
    """
    info = {}
    for n in L.nodes.values():
        for side, es in n.ports.items():
            if es:
                info[(n.id, side)] = {"edges": es, "used": []}

    def positions(key):
        n = L.nodes[key[0]]
        return Router.side_positions(n, key[1], len(info[key]["edges"]))

    def free(lst, used):
        return [p for p in lst if all(abs(p - u) >= 20 for u in used)]

    def natural(key, e):
        es = info[key]["edges"]
        n = L.nodes[key[0]]
        lo, hi = Router.side_range(n, key[1])
        k = es.index(e)
        off = (lo + hi) / 2 if len(es) == 1 else lo + (hi - lo) * k / (len(es) - 1)
        return round(off / G) * G

    for key, d in info.items():
        n = L.nodes[key[0]]
        if len(positions(key)) < len(d["edges"]):
            raise ValueError("node %r has %d edge(s) on side %r but only room for %d port(s) "
                             "(h=%g, w=%g) -> give it a bigger rowspan" % (
                                 key[0], len(d["edges"]), key[1], len(positions(key)), n.h, n.w))
    straight = [e for e in edges if (e.exit_side in "ew" and e.entry_side in "ew")
                or (e.exit_side in "ns" and e.entry_side in "ns")]
    straight.sort(key=lambda e: (len(L.nodes[e.src].ports[e.exit_side]) + len(L.nodes[e.dst].ports[e.entry_side])))
    done = set()
    for e in straight:
        ka, kb = (e.src, e.exit_side), (e.dst, e.entry_side)
        cand = [p for p in positions(ka) if p in positions(kb) and p in free(positions(ka), info[ka]["used"])
                and p in free(positions(kb), info[kb]["used"])]
        if not cand:
            continue
        p = min(cand, key=lambda p: (abs(p - natural(ka, e)) + abs(p - natural(kb, e)), p))
        info[ka]["used"].append(p)
        info[kb]["used"].append(p)
        e.pa = Router.anchor(L.nodes[e.src], e.exit_side, p)
        e.pb = Router.anchor(L.nodes[e.dst], e.entry_side, p)
        done.add(e.id)
    for key, d in info.items():
        n = L.nodes[key[0]]
        lo, hi = Router.side_range(n, key[1])
        for e in d["edges"]:
            if e.id in done:
                continue
            cand = free(positions(key), d["used"])
            if not cand:                     # should not happen (rows grow for it) - fall back to any slot
                cand = free(list(range(int(lo), int(hi) + 1, 10)), d["used"])
            t = natural(key, e)
            p = min(cand, key=lambda p: (abs(p - t), p))
            d["used"].append(p)
            if e.src == key[0] and e.exit_side == key[1]:
                e.pa = Router.anchor(n, key[1], p)
            else:
                e.pb = Router.anchor(n, key[1], p)
    missing = [e.id for e in edges if e.pa is None or e.pb is None]
    assert not missing, "ports not assigned: %s" % missing


# --------------------------------------------------------------------------- label placement
class LabelPlacer:
    def __init__(self, layout: Layout, edges: List[Edge]):
        self.L = layout
        self.E = edges
        self.placed: List[Tuple[str, tuple]] = []

    def _node_hit(self, box) -> bool:
        for n in self.L.nodes.values():
            if boxes_overlap(box, (n.x - 3, n.y - 3, n.x + n.w + 3, n.y + n.h + 3)):
                return True
        return False

    def _label_hit(self, eid: str, box) -> bool:
        for (oid, ob) in self.placed:
            if oid != eid and boxes_overlap(box, (ob[0] - 6, ob[1] - 4, ob[2] + 6, ob[3] + 4)):
                return True
        return False

    def _edge_hit(self, eid: str, box, ignore_seg: int):
        hits_own = hits_other = 0
        for e in self.E:
            if not e.pts:
                continue
            for i, (p, q) in enumerate(zip(e.pts, e.pts[1:])):
                if seg_intersect_box(p, q, box):
                    if e.id == eid:
                        if i != ignore_seg:
                            hits_own += 1
                    else:
                        hits_other += 1
        return hits_other, hits_own

    def candidates(self, e: Edge):
        lw, lh = label_size(e.label)
        segs = list(zip(e.pts, e.pts[1:]))
        out = []
        last = len(segs) - 1
        for i, (p, q) in enumerate(segs):
            length = _dist(p, q)
            horiz = abs(p[1] - q[1]) < 1e-6
            half = (lw if horiz else lh) / 2
            if length < 2 * half + 4:
                continue
            pu, qu = (p[0], q[0]) if horiz else (p[1], q[1])
            u0, u1 = min(pu, qu) + half + 3, max(pu, qu) - half - 3
            # never cover the arrow head (target end) or the very start of the edge
            if i == 0:
                if pu <= qu:
                    u0 = max(u0, pu + 18 + half)
                else:
                    u1 = min(u1, pu - 18 - half)
            if i == last:
                if qu >= pu:
                    u1 = min(u1, qu - 18 - half)
                else:
                    u0 = max(u0, qu + 18 + half)
            if u1 < u0:
                continue
            n = max(1, int((u1 - u0) // 5) + 1)
            for k in range(n):
                u = u0 + (u1 - u0) * k / (n - 1) if n > 1 else (u0 + u1) / 2
                c = (u, p[1]) if horiz else (p[0], u)
                out.append((i, c, (c[0] - lw / 2, c[1] - lh / 2, c[0] + lw / 2, c[1] + lh / 2), horiz, length))
        return out, lw, lh

    def place(self, e: Edge) -> bool:
        """Put the label where it touches nothing else.  Returns False (and still chooses the least
        harmful spot, recording a problem) when no perfectly clean spot exists."""
        if not e.label or not e.pts:
            return True
        cands, lw, lh = self.candidates(e)
        e.label_size = (lw, lh)
        segs = list(zip(e.pts, e.pts[1:]))
        total = sum(_dist(p, q) for p, q in segs)
        best = None
        for (i, c, box, horiz, length) in cands:
            node_hit = self._node_hit(box)
            label_hit = self._label_hit(e.id, box)
            hits_other, hits_own = self._edge_hit(e.id, box, i)
            pref = (0 if horiz else 30) + max(0, (320 - length)) * 0.05
            d_start = _dist_along(e.pts, c)
            d_end = total - d_start
            if e.zone_eff == "src":
                pref += d_start * 0.10
            elif e.zone_eff == "dst":
                pref += d_end * 0.10
            else:
                pref += abs(d_start - d_end) * 0.05
            score = pref + hits_other * 1000 + hits_own * 60 + (5000 if label_hit else 0) + (9000 if node_hit else 0)
            if best is None or score < best[0]:
                best = (score, c, box, hits_other, hits_own, label_hit, node_hit)
        if best is None:
            # nothing along the edge is long enough: fall back to the middle of the longest segment
            i = max(range(len(segs)), key=lambda j: _dist(*segs[j]))
            p, q = segs[i]
            c = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
            best = (1e9, c, (c[0] - lw / 2, c[1] - lh / 2, c[0] + lw / 2, c[1] + lh / 2), 0, 0, False, False)
            e.problems.append("no room for label on its own edge")
        if best[3]:
            e.problems.append("label covers %d other line(s)" % best[3])
        if best[4]:
            e.problems.append("label covers its own corner")
        if best[5]:
            e.problems.append("label overlaps another label")
        if best[6]:
            e.problems.append("label overlaps a node")
        e.label_pos = best[1]
        self.placed.append((e.id, best[2]))
        return not e.problems


# --------------------------------------------------------------------------- orchestrator
def build_page(page: Page, col_w=210, gutter=240, row_h=50, row_gap=60, **geom) -> dict:
    nodes = {n.id: n for n in page.nodes}
    ids = set(nodes)
    seen = set()
    for e in page.edges:
        assert e.src in ids and e.dst in ids, "unknown endpoint on edge %s" % e.id
        assert e.src != e.dst, "self loop on edge %s" % e.id
        assert e.id not in seen, "duplicate edge id %s" % e.id
        seen.add(e.id)
    for e in page.edges:                      # every build starts from a clean slate (a page may be built repeatedly)
        e.problems, e.pts, e.label_pos = [], [], None
        e.jump = e.no_jump = False
    for n in page.nodes:
        n.ports = {"e": [], "w": [], "n": [], "s": []}

    def auto_sides(e: Edge):
        s, d = nodes[e.src], nodes[e.dst]
        if d.col > s.col:
            a, b = "e", "w"
        elif d.col < s.col:
            a, b = "w", "e"
        elif d.row > s.row:
            a, b = "s", "n"
        else:
            a, b = "n", "s"
        return e.exit or a, e.entry or b

    for e in page.edges:
        e.exit_side, e.entry_side = auto_sides(e)
        nodes[e.src].ports[e.exit_side].append(e)
        nodes[e.dst].ports[e.entry_side].append(e)
    L = Layout(page, col_w, gutter, row_h, row_gap, **geom).place()
    for n in page.nodes:
        for side in ("e", "w"):
            n.ports[side].sort(key=lambda e: nodes[e.dst if e.src == n.id else e.src].cy)
        for side in ("n", "s"):
            n.ports[side].sort(key=lambda e: nodes[e.dst if e.src == n.id else e.src].cx)
    assign_ports(L, page.edges)
    # default label zone: fan-out branches carry their label next to the target,
    # fan-in twigs next to the source (both are the long, uniquely-rowed parts of the edge)
    for e in page.edges:
        e.zone_eff = e.zone                   # the spec value stays as written
        if e.zone != "auto":
            continue
        if e.exit_side in "ew" and len(nodes[e.src].ports[e.exit_side]) >= 3:
            e.zone_eff = "dst"
        elif e.entry_side in "ew" and len(nodes[e.dst].ports[e.entry_side]) >= 3:
            e.zone_eff = "src"

    def span(e):
        a, b = nodes[e.src], nodes[e.dst]
        return abs(a.cx - b.cx) + abs(a.cy - b.cy)
    R = Router(L)
    report = {"unrouted": [], "unlabelled": [], "routing": []}
    def hub_rank(e):
        """Edges of a hub (>=3 ports on the used side) are routed first so that they own their trunk."""
        k_out = len(nodes[e.src].ports[e.exit_side])
        k_in = len(nodes[e.dst].ports[e.entry_side])
        return 0 if max(k_out, k_in) >= 3 else 1
    for e in sorted(page.edges, key=lambda e: (e.order, hub_rank(e), span(e))):
        pts = R.route(e)
        if pts is None:
            report["unrouted"].append(e.id)
            continue
        e.pts = pts
        R.register(e)

    LP = LabelPlacer(L, page.edges)
    todo = [e for e in page.edges if e.label and e.pts]
    pre = {e.id: len(LP.candidates(e)[0]) for e in todo}
    for e in sorted(todo, key=lambda e: pre[e.id]):
        if not LP.place(e):
            report["unlabelled"].append(e.id)
    report["label_problems"] = ["%s (%s): %s" % (e.id, e.label.replace("\n", " / "), "; ".join(e.problems))
                                for e in page.edges if e.problems]
    report["label_issues"] = [{"id": e.id, "label": e.label, "src": e.src, "dst": e.dst, "problems": list(e.problems)}
                             for e in page.edges if e.problems]
    return {"layout": L, "report": report}


# --------------------------------------------------------------------------- line jumps
def _xsect(p, q, r, s):
    """Intersection of a horizontal and a vertical segment (None if parallel / not overlapping)."""
    h1, h2 = abs(p[1] - q[1]) < 1e-6, abs(r[1] - s[1]) < 1e-6
    if h1 == h2:
        return None
    (hp, hq), (vp, vq) = ((p, q), (r, s)) if h1 else ((r, s), (p, q))
    x, y = vp[0], hp[1]
    if min(hp[0], hq[0]) - 1e-6 <= x <= max(hp[0], hq[0]) + 1e-6 and \
            min(vp[1], vq[1]) - 1e-6 <= y <= max(vp[1], vq[1]) + 1e-6:
        return (x, y)
    return None


def _collinear(p, q, r, s):
    """True if segment pq and segment rs lie on the same infinite horizontal / vertical line."""
    if abs(p[1] - q[1]) < 1e-6 and abs(r[1] - s[1]) < 1e-6:
        return abs(p[1] - r[1]) < 1e-6
    if abs(p[0] - q[0]) < 1e-6 and abs(r[0] - s[0]) < 1e-6:
        return abs(p[0] - r[0]) < 1e-6
    return False


def _on_span(pt, r, s):
    k = 0 if abs(r[1] - s[1]) < 1e-6 else 1
    return min(r[k], s[k]) - 1e-6 <= pt[k] <= max(r[k], s[k]) + 1e-6


class JumpModel:
    """Crossing / junction / shared-trunk relations of one page and the draw.io jump rules.

    For every edge two switches are decided:
      jump   (jumpStyle)  - this edge hops over every edge it meets that is not noJump
      noJump (noJump=1)   - no other edge hops over this edge
    A crossing shows exactly one arc when exactly one of its two edges hops, i.e.
        arc_a = jump[a] and not noJump[b]      arc_b = jump[b] and not noJump[a]
    Hard rules (all derived from mxGraphView.updateLineJumps / mxConnector.paintLine):
      bump   - if i hops, every edge whose corner ends on i must be noJump (else i hops at the junction)
      side   - if i hops at a crossing that lies on a stretch shared with other edges, all of them
               must hop there as well (else the arc is drawn next to their straight line)
      double - both edges hop at the same crossing
    draw.io only draws a jump that has room before a corner: the crossing must be further than
    (jumpSize - 2) / 2 + lineWidth from both ends of the hopping edge's segment.  Crossings closer
    than that are plain for that edge (the other edge may still hop).
    """

    def __init__(self, page: Page, size=12.0):
        E = [e for e in page.edges if e.pts]
        self.E, self.n = E, len(E)
        self.size = size
        segs = [[(tuple(p), tuple(q)) for p, q in zip(e.pts, e.pts[1:])] for e in E]
        n = self.n
        # room draw.io needs on the hopping edge (slightly under the engine's value, so that
        # whatever the engine draws is always an arc in the plan)
        self.clear = [(size - 2) / 2 + page.theme.edge_style(e.kind)[1] - 0.4 for e in E]
        self.joined = [set() for _ in range(n)]       # joined[i] = edges whose corner ends on i
        mates = [set() for _ in range(n)]            # edges overlapping i collinearly (shared trunk)
        cross = []                                   # [ia, ib, da, db, ov_a, ov_b, point]
        parent = list(range(n))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for i in range(n):
            for k in range(i + 1, n):
                for (p, q) in segs[i]:
                    for (r, s_) in segs[k]:
                        pt = _xsect(p, q, r, s_)
                        if pt is not None:
                            da = min(_dist(p, pt), _dist(q, pt))      # distance to the nearest corner/end of i's segment
                            db = min(_dist(r, pt), _dist(s_, pt))
                            if da > 0.6 and db > 0.6:                  # a real crossing
                                cross.append([i, k, da, db, None, None, pt])
                            elif da > 0.6:                             # k's corner ends on i: i hosts a junction
                                self.joined[i].add(k)
                                parent[find(i)] = find(k)
                            elif db > 0.6:
                                self.joined[k].add(i)
                                parent[find(i)] = find(k)
                        elif _collinear(p, q, r, s_):                  # overlapping stretch of a shared trunk
                            c = 0 if abs(p[1] - q[1]) < 1e-6 else 1
                            if min(max(p[c], q[c]), max(r[c], s_[c])) - max(min(p[c], q[c]), min(r[c], s_[c])) > 0.6:
                                mates[i].add(k)
                                mates[k].add(i)
                                parent[find(i)] = find(k)

        def overlapped(i, pt):
            """(mate, distance) for edges lying on the same line as edge i at point pt, together
            with the mate's own distance from pt to the ends of its segment there."""
            out = []
            for k in mates[i]:
                for (r, s_) in segs[k]:
                    if _seg_contains(r, s_, pt) and _dist(r, s_) > 0.6:
                        out.append((k, min(_dist(r, pt), _dist(s_, pt))))
                        break
            return out

        for c in cross:
            c[4] = overlapped(c[0], c[6])
            c[5] = overlapped(c[1], c[6])
        self.cross = cross
        self.joined_l = [sorted(v) for v in self.joined]
        groups = {}
        for i in range(n):
            groups.setdefault(find(i), []).append(i)
        self.groups = [g for g in groups.values() if len(g) > 1]

    def arcs(self, S, c):
        """(arc by first edge, arc by second edge) for crossing c under states S (0 obstacle,
        1 visible jumper, 2 group jumper with noJump)."""
        i, k, da, db = c[0], c[1], c[2], c[3]
        return (S[i] != 0 and S[k] != 2 and da >= self.clear[i],
                S[k] != 0 and S[i] != 2 and db >= self.clear[k])

    def evaluate(self, S):
        """-> (arcs, violations, cramped)   cramped = arcs squeezed against the hopping edge's corner"""
        arcs = viol = cramped = 0
        cl = self.clear
        for c in self.cross:
            aA, aB = self.arcs(S, c)
            if aA and aB:
                viol += 1
            elif aA or aB:
                arcs += 1
            if aA:
                if c[2] < self.size + 2:
                    cramped += 1
                if any(S[m] == 0 or dm < cl[m] for (m, dm) in c[4]):
                    viol += 1
            if aB:
                if c[3] < self.size + 2:
                    cramped += 1
                if any(S[m] == 0 or dm < cl[m] for (m, dm) in c[5]):
                    viol += 1
        for i in range(self.n):
            if S[i] != 0 and any(S[k2] != 2 for k2 in self.joined_l[i]):
                viol += 1
        return arcs, viol, cramped


def plan_jumps(page: Page, style="arc", size=12.0, all_edges=False, seed=0, restarts=12):
    """Decide, edge by edge, who carries the line jump (rules: see JumpModel).

    Edges that share a trunk or join each other form small groups in which the members host each
    other's corners; inside such a group only two state combinations are consistent (all obstacles,
    or all "group jumpers").  Every internally consistent combination is enumerated, the remaining
    independent edges are solved exactly per connected component of the crossing graph, and both
    are alternated until nothing improves (with random restarts).  Objective: as many crossings as
    possible with exactly one arc; tie-break: fewer arcs squeezed against a corner.
    all_edges=True gives the naive "select all edges -> line jumps" behaviour of draw.io.
    """
    import itertools
    import random
    O, J, G = 0, 1, 2          # local names on purpose: the module level G is the router grid step
    E = [e for e in page.edges if e.pts]
    for e in page.edges:
        e.jump = False
        e.no_jump = False
    if not style or style == "none":
        return {"crossings": 0, "jumped": 0, "plain": 0, "edges": 0}
    if all_edges:
        for e in E:
            e.jump = True
        return {"mode": "all", "edges": len(E)}
    M = JumpModel(page, size)
    n = M.n
    arcs_of = M.arcs
    cramped_of = M.clear

    def key_of(S, scope):
        """ranking of state vector S over the crossings in scope: (-violations, arcs, -cramped)"""
        arcs = viol = cramped = 0
        for c in scope:
            aA, aB = arcs_of(S, c)
            if aA and aB:
                viol += 1
            elif aA or aB:
                arcs += 1
            if aA:
                cramped += c[2] < size + 2
            if aB:
                cramped += c[3] < size + 2
        return -viol * 1000000 + arcs * 100 - cramped, arcs, viol

    full = M.cross
    best_all, best_key = [O] * n, None
    if any(len(g) > 13 for g in M.groups):        # a group too big to enumerate: leave everything plain
        key = key_of(best_all, full)
        best_key = key
    else:
        # ---- internally consistent state combinations per group (with their ranking) and the
        #      crossings each group has with the rest of the page
        combos, ext = [], []
        for g in M.groups:
            gs = set(g)
            rel = [c for c in full if c[0] in gs and c[1] in gs]
            ext.append([c for c in full if (c[0] in gs) != (c[1] in gs)])
            good = []
            for st in itertools.product((O, J, G), repeat=len(g)):
                S = [O] * n
                for i, v in zip(g, st):
                    S[i] = v
                if M.evaluate(S)[1] == 0:          # no rule broken inside the group
                    good.append((st, key_of(S, rel)))
            combos.append(good)

        # ---- independent edges: components of their crossing graph
        grouped = set(i for g in M.groups for i in g)
        clean = [i for i in range(n) if i not in grouped]
        adj = {i: set() for i in clean}
        for c in full:
            if c[0] in adj and c[1] in adj:
                adj[c[0]].add(c[1])
                adj[c[1]].add(c[0])
        comps, seen = [], set()
        for i in clean:
            if i in seen:
                continue
            stack, comp = [i], []
            seen.add(i)
            while stack:
                u = stack.pop()
                comp.append(u)
                for v in adj[u]:
                    if v not in seen:
                        seen.add(v)
                        stack.append(v)
            comps.append(comp)

        def solve_clean(S):
            for comp in comps:
                if len(comp) > 22:
                    continue
                cs = set(comp)
                own = [c for c in full if c[0] in cs or c[1] in cs]  # every crossing that touches the component
                best, best_st = None, None
                for st in itertools.product((O, J), repeat=len(comp)):
                    for i, v in zip(comp, st):
                        S[i] = v
                    key = key_of(S, own)
                    if best is None or key > best:
                        best, best_st = key, st
                for i, v in zip(comp, best_st):
                    S[i] = v

        def group_step(S, gi):
            g = M.groups[gi]
            best, best_st = None, None
            for st, _ in combos[gi]:
                for i, v in zip(g, st):
                    S[i] = v
                key = key_of(S, ext[gi])
                if best is None or key > best:
                    best, best_st = key, st
            for i, v in zip(g, best_st):
                S[i] = v

        rnd = random.Random(seed)
        for r in range(max(1, restarts)):
            S = [O] * n
            if r:
                for gi, g in enumerate(M.groups):
                    st = rnd.choice(combos[gi])[0]
                    for i, v in zip(g, st):
                        S[i] = v
            solve_clean(S)
            for _round in range(8):
                before = list(S)
                for gi in range(len(M.groups)):
                    group_step(S, gi)
                solve_clean(S)
                if S == before:
                    break
            key = key_of(S, full)
            if best_key is None or key > best_key:
                best_all, best_key = S[:], key
    S = best_all
    arcs, viol, cramped = M.evaluate(S)
    for i, e in enumerate(E):
        e.jump = S[i] != O
        e.no_jump = S[i] == G
    return {"crossings": len(full), "jumped": arcs, "plain": len(full) - arcs, "violations": viol,
            "cramped": cramped, "groups": len(M.groups), "jumping": "%d/%d" % (sum(1 for v in S if v != O), n),
            "noJump": sum(1 for v in S if v == G)}


# --------------------------------------------------------------------------- draw.io XML
def attr(v) -> str:
    """XML attribute value: escaped, with newlines written as &#10; (draw.io line break)."""
    s = str(v)
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    s = s.replace("\r", "").replace("\n", "&#10;")
    return '"%s"' % s


def node_html(n: Node) -> str:
    t = "<b>%s</b>" % n.title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if n.sub:
        sub = n.sub.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        t += '<br><font style="font-size:10px;font-weight:normal">%s</font>' % sub
    return t


# decorative cells (bands, free text, legend swatches) use ids with this reserved prefix, so that
# they can never collide with a node / edge id and are recognisable in an audit
DECORATIVE_PREFIX = "_"


def page_xml(page: Page, built: dict, page_w: float, page_h: float) -> str:
    L = built["layout"]
    theme = page.theme
    out = []
    add = out.append
    add('<mxGraphModel dx="%d" dy="%d" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" '
        'arrows="1" fold="1" page="1" pageScale="1" pageWidth="%d" pageHeight="%d" math="0" shadow="0">'
        % (page_w / 2, page_h / 2, page_w, page_h))
    add('<root><mxCell id="0"/><mxCell id="1" parent="0"/>')
    vid = itertools.count(1)

    def text_cell(value, x, y, w, h, style):
        add('<mxCell id="%st%d" value=%s style="%s" vertex="1" parent="1">'
            '<mxGeometry x="%g" y="%g" width="%g" height="%g" as="geometry"/></mxCell>'
            % (DECORATIVE_PREFIX, next(vid), attr(value), style, x, y, w, h))

    for b in page.bands:
        add('<mxCell id="%sbg%d" value="" style="rounded=0;html=1;fillColor=%s;strokeColor=none;pointerEvents=0;" '
            'vertex="1" parent="1"><mxGeometry x="%g" y="%g" width="%g" height="%g" as="geometry"/></mxCell>'
            % (DECORATIVE_PREFIX, next(vid), b.fill, b.x, b.y, b.w, b.h))
        if b.title:
            text_cell(b.title, b.x + 10, b.y + 4, b.w - 20, 24,
                      "text;html=1;align=left;verticalAlign=middle;strokeColor=none;fillColor=none;"
                      "fontSize=12;fontStyle=1;fontColor=#4A6080;whiteSpace=wrap;")

    text_cell(page.title, L.left, 12, page_w - L.left * 2, 36,
              "text;html=1;align=left;verticalAlign=middle;strokeColor=none;fillColor=none;fontSize=21;"
              "fontStyle=1;fontColor=#1F3552;")
    if page.subtitle:
        text_cell(page.subtitle, L.left, 46, page_w - L.left * 2, 40,
                  "text;html=1;align=left;verticalAlign=top;strokeColor=none;fillColor=none;fontSize=11;"
                  "fontColor=#4D4D4D;whiteSpace=wrap;")
    for c, t in sorted(page.col_titles.items()):
        text_cell(t, L.cols[c] - 40, L.top - 40, L.col_w + 80, 28,
                  "text;html=1;align=center;verticalAlign=bottom;strokeColor=none;fillColor=none;"
                  "fontSize=13;fontStyle=1;fontColor=#33475B;")

    for n in page.nodes:
        fill, stroke = theme.kind_style(n.kind)
        fill, stroke = n.fill or fill, n.stroke or stroke
        add('<mxCell id=%s value=%s style="rounded=1;whiteSpace=wrap;html=1;fillColor=%s;strokeColor=%s;'
            'strokeWidth=1.5;fontSize=12;fontColor=#1A1A1A;spacingTop=1;spacingBottom=1;" vertex="1" parent="1">'
            '<mxGeometry x="%g" y="%g" width="%g" height="%g" as="geometry"/></mxCell>'
            % (attr(n.id), attr(node_html(n)), fill, stroke, n.x, n.y, n.w, n.h))

    # draw.io only lets an edge jump over edges that precede it in the document (z-order below it):
    # when the view looks for crossings of an edge, its list only holds the edges validated before
    # it.  So every jumping edge must be written after everything it jumps over.  Three tiers
    # satisfy all cases (an edge never jumps over another edge of its own tier):
    #   1. edges that do not jump
    #   2. edges that jump and can be jumped over (no noJump)
    #   3. edges of a shared-trunk group: they jump in unison and carry noJump, so nobody jumps
    #      over them - they are the ones that hop over tier 1 and tier 2
    def tier(e):
        return 0 if not (page.jump_style and e.jump) else (2 if e.no_jump else 1)
    for e in sorted((e for e in page.edges if e.pts), key=tier):
        color, width, dashed = theme.edge_style(e.kind)
        s, d = L.nodes[e.src], L.nodes[e.dst]
        pa, pb = e.pts[0], e.pts[-1]
        ex, ey = (pa[0] - s.x) / s.w, (pa[1] - s.y) / s.h
        nx, ny = (pb[0] - d.x) / d.w, (pb[1] - d.y) / d.h
        style = ("edgeStyle=orthogonalEdgeStyle;rounded=1;arcSize=12;html=1;exitX=%.7f;exitY=%.7f;exitDx=0;exitDy=0;"
                 "entryX=%.7f;entryY=%.7f;entryDx=0;entryDy=0;strokeColor=%s;strokeWidth=%s;%s"
                 "endArrow=block;endFill=1;endSize=7;%s%s%sfontSize=11;fontColor=#242424;"
                 "labelBackgroundColor=#FFFFFF;"
                 % (ex, ey, nx, ny, color, width, "dashed=1;dashPattern=6 3;" if dashed else "",
                    "startArrow=block;startFill=1;startSize=7;" if e.both else "",
                    "jumpStyle=%s;jumpSize=%g;" % (page.jump_style, page.jump_size)
                    if (page.jump_style and e.jump) else "",
                    "noJump=1;" if (page.jump_style and e.no_jump) else ""))
        geo = ' relative="1" as="geometry"'
        if e.label_pos:
            geo = ' x="%.5f" relative="1" as="geometry"' % (2 * along_fraction(e.pts, e.label_pos) - 1)
        pts = "".join('<mxPoint x="%g" y="%g"/>' % (p[0], p[1]) for p in e.pts[1:-1])
        arr = '<Array as="points">%s</Array>' % pts if pts else ""
        add('<mxCell id=%s value=%s style=%s edge="1" parent="1" source=%s target=%s>'
            '<mxGeometry%s>%s</mxGeometry></mxCell>'
            % (attr(e.id), attr(e.label), attr(style), attr(e.src), attr(e.dst), geo, arr))

    # ---- legend + notes (bottom)
    y0 = L.node_bottom() + 46
    text_cell(theme.legend_title, L.left, y0, 80, 24,
              "text;html=1;align=left;verticalAlign=middle;strokeColor=none;fillColor=none;fontSize=12;fontStyle=1;"
              "fontColor=#33475B;")
    x = L.left
    y = y0 + 30
    kinds = [k for k in theme.kinds if theme.kind_legend.get(k) and any(n.kind == k for n in page.nodes)]
    for k in kinds:
        fill, stroke = theme.kinds[k]
        add('<mxCell id="%slg%d" value="" style="rounded=1;html=1;fillColor=%s;strokeColor=%s;strokeWidth=1.5;" '
            'vertex="1" parent="1"><mxGeometry x="%g" y="%g" width="46" height="22" as="geometry"/></mxCell>'
            % (DECORATIVE_PREFIX, next(vid), fill, stroke, x, y))
        label = theme.kind_legend[k]
        text_cell(label, x + 50, y - 1, 150, 24,
                  "text;html=1;align=left;verticalAlign=middle;strokeColor=none;fillColor=none;fontSize=11;"
                  "fontColor=#333333;")
        x += 60 + max(120, text_width(label, 11) + 22)
    used = [k for k in theme.edge_types if theme.edge_legend.get(k) and any(e.kind == k and e.pts for e in page.edges)]
    x = L.left
    y = y0 + 66
    for k in used:
        color, width, dashed = theme.edge_types[k]
        x2 = x + 56
        add('<mxCell id="%sle%d" value="" style="endArrow=block;endFill=1;html=1;rounded=0;strokeColor=%s;'
            'strokeWidth=%s;%s" edge="1" parent="1"><mxGeometry relative="1" as="geometry">'
            '<mxPoint x="%g" y="%g" as="sourcePoint"/><mxPoint x="%g" y="%g" as="targetPoint"/></mxGeometry></mxCell>'
            % (DECORATIVE_PREFIX, next(vid), color, width, "dashed=1;dashPattern=6 3;" if dashed else "", x, y + 12, x2, y + 12))
        label = theme.edge_legend[k]
        text_cell(label, x2 + 8, y, 230, 24,
                  "text;html=1;align=left;verticalAlign=middle;strokeColor=none;fillColor=none;fontSize=11;"
                  "fontColor=#333333;")
        x += 70 + text_width(label, 11) + 46
    if page.jump_style and any(e.jump and e.pts for e in page.edges):
        jx, jy = x + 30, y + 12
        add('<mxCell id="%sljv" value="" style="endArrow=none;html=1;strokeColor=#595959;strokeWidth=1.2;" '
            'edge="1" parent="1"><mxGeometry relative="1" as="geometry">'
            '<mxPoint x="%g" y="%g" as="sourcePoint"/><mxPoint x="%g" y="%g" as="targetPoint"/></mxGeometry></mxCell>'
            % (DECORATIVE_PREFIX, jx, jy - 10, jx, jy + 10))
        add('<mxCell id="%sljh" value="" style="endArrow=block;endFill=1;endSize=7;html=1;strokeColor=#595959;'
            'strokeWidth=1.2;jumpStyle=%s;jumpSize=%g;" edge="1" parent="1"><mxGeometry relative="1" as="geometry">'
            '<mxPoint x="%g" y="%g" as="sourcePoint"/><mxPoint x="%g" y="%g" as="targetPoint"/></mxGeometry></mxCell>'
            % (DECORATIVE_PREFIX, page.jump_style, page.jump_size, jx - 34, jy, jx + 34, jy))
        jump_legend = theme.jump_legend
        if jump_legend:
            text_cell(jump_legend, x + 70, y, 250, 24,
                      "text;html=1;align=left;verticalAlign=middle;strokeColor=none;fillColor=none;fontSize=11;"
                      "fontColor=#333333;")
            x += 80 + text_width(jump_legend, 11)
    if page.notes:
        ny = y0 + 108
        body = "<b>%s</b>" % theme.notes_title + "".join("<br>%d. %s" % (i + 1, t.replace("&", "&amp;").replace("<", "&lt;"))
                                      for i, t in enumerate(page.notes))
        text_cell(body, L.left, ny, page_w - L.left * 2, 18 + 17 * len(page.notes),
                  "text;html=1;align=left;verticalAlign=top;strokeColor=none;fillColor=none;fontSize=11;"
                  "fontColor=#4D4D4D;whiteSpace=wrap;")
        bottom = ny + 18 + 17 * len(page.notes)
    else:
        bottom = y0 + 100
    add('</root></mxGraphModel>')
    built["bottom"] = bottom + 30
    return "\n".join(out)


# --------------------------------------------------------------------------- lanes, ordering, validation
def apply_lanes(page: Page, L: "Layout") -> None:
    """Background band + title for every lane that has nodes (call after build_page()).
    The lane bands are rebuilt every time, so a page can be laid out repeatedly."""
    own = [b for b in page.bands if not b.lane]          # bands that the spec itself declared
    for c in sorted(L.cols):
        lane = page.lanes[c] if c < len(page.lanes) else None
        fill = "#EEF2F5"
        if lane is not None:
            fill = lane.fill or (page.theme.lane_fill.get(lane.kind) if lane.kind else None) or fill
        ys = [n.y for n in page.nodes if n.col == c]
        ye = [n.y + n.h for n in page.nodes if n.col == c]
        own.append(Band("", L.cols[c] - 16, min(ys) - 16, L.col_w + 32, max(ye) - min(ys) + 32, fill, lane=True))
        if lane is not None and lane.title:
            page.col_titles[c] = lane.title
    page.bands = own


def auto_order(page: Page, sweeps: int = 40) -> int:
    """Reduce crossings by swapping neighbouring single-row nodes of a lane (adjacent interchange).

    Cost = number of "inversions" (two edges towards the same other lane whose endpoints are ordered
    differently in the two lanes - they must cross) + penalties for misalignment: an edge to a node
    of another lane pays for every row it lies outside that node's row interval (keeps children
    under their parent), an edge between two nodes of one lane pays per row of distance (stacked
    neighbours must stay adjacent).  A swap is made only when it lowers the cost, so the order can
    only get better by this measure.  Nodes spanning several rows and pinned nodes keep their row.
    Deterministic.  Returns the number of nodes that changed row."""
    nodes = {n.id: n for n in page.nodes}
    incident = {i: [] for i in nodes}
    for e in page.edges:
        incident[e.src].append(e)
        incident[e.dst].append(e)
    intra_weight = 3.0

    def other(e, i):
        return nodes[e.dst if e.src == i else e.src]

    def reach(row, x, same_lane):
        """distance of a single-row node placed at `row` from its neighbour x (0 = well aligned)"""
        if same_lane:
            return intra_weight * abs(row - (x.row + (x.rowspan - 1) / 2.0))
        lo, hi = x.row, x.row + x.rowspan - 1
        return float(lo - row if row < lo else row - hi if row > hi else 0.0)

    def movable(n):
        return n.rowspan == 1 and not n.pinned

    def delta(a, b):                              # a sits one row above b: cost(b above a) - cost(a above b)
        d = 0.0
        for e in incident[a.id]:
            x = other(e, a.id)
            if x is not b:
                d += reach(b.row, x, x.col == a.col) - reach(a.row, x, x.col == a.col)
        for e in incident[b.id]:
            y = other(e, b.id)
            if y is not a:
                d += reach(a.row, y, y.col == b.col) - reach(b.row, y, y.col == b.col)
        for e1 in incident[a.id]:
            x = other(e1, a.id)
            if x.col == a.col:
                continue
            for e2 in incident[b.id]:
                y = other(e2, b.id)
                if y is x or y.col != x.col:
                    continue
                rx, ry = x.row + (x.rowspan - 1) / 2.0, y.row + (y.rowspan - 1) / 2.0
                d += (1.0 if rx < ry else 0.0) - (1.0 if rx > ry else 0.0)
        return d

    start = {n.id: n.row for n in page.nodes}
    for _ in range(sweeps):
        changed = False
        for c in sorted({n.col for n in page.nodes}):
            slots = {n.row: n for n in page.nodes if n.col == c and movable(n)}
            for r in sorted(slots):
                a, b = slots.get(r), slots.get(r + 1)
                if a is None or b is None:
                    continue
                if delta(a, b) < -1e-9:
                    a.row, b.row = b.row, a.row
                    slots[r], slots[r + 1] = b, a
                    changed = True
        if not changed:
            break
    return sum(1 for n in page.nodes if n.row != start[n.id])


def _route_score(page: Page, built: dict) -> Tuple[int, int]:
    """Quality of a laid out page, the smaller the better:
    (label problems + edges that could not be routed, crossings between the routed edges)."""
    problems = sum(len(e.problems) for e in page.edges) + len(built["report"]["unrouted"])
    routed = [e.pts for e in page.edges if e.pts]
    crossings = 0
    for i, a in enumerate(routed):
        for b in routed[i + 1:]:
            for (p, q) in zip(a, a[1:]):
                for (r, s) in zip(b, b[1:]):
                    pt = _xsect(p, q, r, s)
                    if pt is not None and min(_dist(p, pt), _dist(q, pt)) > 0.6 and min(_dist(r, pt), _dist(s, pt)) > 0.6:
                        crossings += 1
    return problems, crossings


def _auto_order(page: Page):
    """Automatic row ordering with a safety net.  auto_order() only proposes an order (a cheap
    estimate); the proposal and the rows as written are both laid out for real, and the proposal
    is used only when the result is better (fewer label problems, then fewer crossings).
    The given page is never modified.
    -> (page to build, its layout if it already exists, nodes moved, note or None)"""
    candidate = copy.deepcopy(page)
    moved = auto_order(candidate)
    if not moved:
        return page, None, 0, None
    mine = build_page(candidate, **candidate.geom)
    reference = copy.deepcopy(page)
    if _route_score(candidate, mine) < _route_score(reference, build_page(reference, **reference.geom)):
        return candidate, mine, moved, None
    return page, None, 0, "自动排序没有让排版更好，已保留规格里的行序"


class SpecError(ValueError):
    """Something is wrong with the diagram spec (the message names the page / node / edge)."""


def validate_page(page: Page) -> None:
    """Raise SpecError for everything that would produce a broken or misleading document."""
    def where(kind, ident):
        return "页 %r 的%s %r" % (page.name, kind, ident)

    if not page.nodes:
        raise SpecError("页 %r 没有节点" % page.name)
    ids = set()
    occ = {}
    for n in page.nodes:
        if not isinstance(n.id, str) or not n.id:
            raise SpecError(where("节点", n.id) + "：id 必须是非空字符串")
        if n.id in ("0", "1") or n.id.startswith(DECORATIVE_PREFIX):
            raise SpecError(where("节点", n.id) + "：id %r 是保留字（不能是 0、1 或以 %r 开头）" % (n.id, DECORATIVE_PREFIX))
        if n.id in ids:
            raise SpecError(where("节点", n.id) + "：id 重复")
        ids.add(n.id)
        if n.row < 0 or n.rowspan < 1:
            raise SpecError(where("节点", n.id) + "：row 必须 >= 0，span 必须 >= 1")
        for r in range(n.row, n.row + n.rowspan):
            if (n.col, r) in occ:
                raise SpecError("页 %r：节点 %r 与节点 %r 在同一通道的第 %d 行重叠（检查 row / span）"
                               % (page.name, occ[(n.col, r)], n.id, r + 1))
            occ[(n.col, r)] = n.id
    seen = set()
    for e in page.edges:
        if not isinstance(e.id, str) or not e.id:
            raise SpecError("页 %r 有一条连线没有 id" % page.name)
        if e.id in ids or e.id in ("0", "1") or e.id.startswith(DECORATIVE_PREFIX):
            raise SpecError("页 %r 的连线 %r：id 与节点重名或是保留字" % (page.name, e.id))
        if e.id in seen:
            raise SpecError("页 %r 的连线 %r：id 重复" % (page.name, e.id))
        seen.add(e.id)
        for x in (e.src, e.dst):
            if x not in ids:
                raise SpecError("页 %r 的连线 %r：引用了不存在的节点 %r" % (page.name, e.id, x))
        if e.src == e.dst:
            raise SpecError("页 %r 的连线 %r：起点和终点是同一个节点 %r" % (page.name, e.id, e.src))
        for x in (e.exit, e.entry):
            if x is not None and x not in DIRS:
                raise SpecError("页 %r 的连线 %r：exit / entry 只能是 e、w、n、s" % (page.name, e.id))
        if e.zone not in ("auto", "src", "dst"):
            raise SpecError("页 %r 的连线 %r：zone 只能是 auto、src、dst" % (page.name, e.id))


def node_text_warnings(page: Page, L: "Layout") -> List[str]:
    """Estimated node texts that do not fit their box (the rendered audit measures this exactly).
    Text wraps inside a node, so only the number of wrapped lines matters."""
    out = []
    for n in page.nodes:
        avail = max(n.w - 12.0, 20.0)                       # inner width (spacing + border)
        subs = n.sub.split("\n") if n.sub else []
        lines = max(1, int(math.ceil(text_width(n.title, 12) * 1.06 / avail)))       # bold 12px title
        need = lines * 15 + sum(max(1, int(math.ceil(text_width(s, 10) / avail))) for s in subs) * 13
        if need > n.h - 6:
            out.append("节点 %r 的文字估计放不下：约需 %dpx 高，节点只有 %.0fpx —— 缩短标题/副标题，或加大 col_width / span"
                       % (n.id, need, n.h))
    return out


JUMP_STYLES = ("arc", "gap", "sharp")


def build_document(pages: List[Page], jump: str = "arc", jump_size: float = 12.0, jump_all: bool = False,
                   agent: str = "drawio-diagram-skill", write: bool = True, progress=None) -> dict:
    """Run the whole pipeline for every page.

    jump      line-jump style: arc | gap | sharp | none
    jump_all  put the jump on every edge (draw.io "select all edges" behaviour: bubbles + bumps)
    write     False -> only plan and statistics (fast diagnosis, no XML)
    progress  optional callback (page index, Page) run before a page is laid out
    -> {"xml": document or None, "plan": {page index: plan}, "stats": [per page]}
    """
    if jump != "none" and jump not in JUMP_STYLES:
        raise SpecError("jump 只能是 arc、gap、sharp 或 none（收到 %r）" % jump)
    for page in pages:
        validate_page(page)
    diagrams, plan, stats = [], {}, []
    for idx, page in enumerate(pages):
        if progress:
            progress(idx, page)
        page, built, moved, order_note = _auto_order(page) if page.auto_row_order else (page, None, 0, None)
        if built is None:
            built = build_page(page, **page.geom)
        L = built["layout"]
        apply_lanes(page, L)
        page.jump_style, page.jump_size = jump, jump_size
        jstat = plan_jumps(page, jump, jump_size, all_edges=jump_all)
        if jstat.get("violations"):
            raise SpecError("页 %r 的跨线分配违反了 draw.io 规则（%r），不应输出" % (page.name, jstat))
        rep_ = built["report"]
        text_warn = node_text_warnings(page, L)
        if write:
            diagrams.append(("page-%s" % page.name, page.name, page_xml(page, built, L.width, L.height)))
        plan[str(idx)] = plan_of(page, built)
        stats.append({
            "index": idx, "name": page.name, "title": page.title, "nodes": len(page.nodes),
            "edges": len(page.edges), "labels": sum(1 for e in page.edges if e.label),
            "width": int(L.width), "height": int(L.height), "reordered": moved, "order_note": order_note,
            "jumps": jstat,
            "label_issues": rep_["label_issues"], "unrouted": rep_["unrouted"],
            "text_warnings": text_warn,
        })
    return {"xml": wrap_mxfile(diagrams, agent=agent) if write else None, "plan": plan, "stats": stats}


def wrap_mxfile(diagrams: List[Tuple[str, str, str]], agent: str = "drawio-diagram-skill") -> str:
    """diagrams: [(id, name, mxGraphModel xml)] -> full .drawio document."""
    parts = ['<mxfile host="Electron" agent=%s version="24.7.17" type="device">' % attr(agent)]
    for did, name, xml in diagrams:
        parts.append('<diagram id=%s name=%s>' % (attr(did), attr(name)))
        parts.append(xml)
        parts.append('</diagram>')
    parts.append('</mxfile>')
    return "\n".join(parts)


def plan_of(page: Page, built: dict) -> dict:
    L = built["layout"]
    return {
        "name": page.name,
        "nodes": [{"id": n.id, "box": [n.x, n.y, n.x + n.w, n.y + n.h], "title": n.title} for n in page.nodes],
        "edges": [{"id": e.id, "src": e.src, "dst": e.dst, "kind": e.kind, "label": e.label,
                   "pts": [list(p) for p in e.pts], "lc": list(e.label_pos) if e.label_pos else None,
                   "ls": list(e.label_size), "jump": bool(e.jump), "nojump": bool(e.no_jump)}
                  for e in page.edges if e.pts],
        "report": built["report"],
    }


# The router grid step G (10px) is used all over this module; a module level name re-using the
# letter G (e.g. "O, J, G = 0, 1, 2" for edge states) silently re-wires everything on a 2px grid.
assert G == 10 and CLEAR == 15, "router grid constants were overwritten (G=%r)" % G

if __name__ == "__main__":
    print("library module - use drawio.py (build / diagnose / render / verify / all)")
