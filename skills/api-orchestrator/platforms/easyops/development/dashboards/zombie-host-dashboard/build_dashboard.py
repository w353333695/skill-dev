# -*- coding: utf-8 -*-
"""生成「僵尸主机监控」大屏（EasyOps _DASHBOARD 实例，暗黑 bigScreen）配置。

用法:
  python3 build_dashboard.py <输出目录> [--name 仪表盘名]

输出:
  <输出目录>/dashboard.json      创建请求体（POST /v2/object/_DASHBOARD/instance 的平铺 body）
  <输出目录>/<仪表盘名>.json      同内容的交付副本
  <输出目录>/rules.json          判定口径（信号、条件、权重、阈值）
  stdout                         数据源 / 面板清单

设计要点:
  - 判定规则只在 SIGNALS 定义一次；transform 表达式、脚注文案、rules.json 都由它生成。
  - 数据只取 HOST 模型字段，不依赖监控指标。
  - 面板一律 mode=yaml：运行时只看 brickConf.properties，formData.yamlProperties 是编辑器镜像。
  - 表达式只用现网盘里验证过的写法（_.chain / 表达式体箭头函数 / 三元 / ?? / ?. / 展开），
    不用块体箭头函数、const、if。
  - 模板里含 <% %>，所以一律用 replace 代入，不用 % 格式化（expr_escape_pitfall）。
"""
from __future__ import print_function

import io
import json
import os
import sys

import yaml

# ---------------------------------------------------------------- 判定口径 ----
ZOMBIE_AT = 50      # 僵尸指数 >= 50 判为僵尸
SUSPECT_AT = 25     # 25 ~ 49 疑似；< 25 健康
LEVELS = ["僵尸", "疑似", "健康"]

MEM_KB = 1048576           # memSize 单位 KB（平台各采集器统一 >> 10），换算 GB
DISK_KB = 1073741824       # diskSize 单位 KB，换算 TB
LIST_PAGE_SIZE = 3000      # CMDB 单页上限 3000


class Signal(object):
    """一个僵尸信号：JS 条件（变量名 item）+ 权重 + 中文说明 + 依赖字段。"""

    def __init__(self, key, label, weight, cond, desc, fields):
        self.key = key
        self.label = label
        self.weight = weight
        self.cond = cond
        self.desc = desc
        self.fields = fields


# 顺序即脚注与成因图的展示顺序；硬证据权重 >= 50（单条即判僵尸），管理属性缺失 <= 25
SIGNALS = [
    Signal("stopped", "已停用", 60,
           'item.vmstatus === "Stopped" || _.includes(["下线隔离中", "维修中", "报废"], item.status)',
           "虚拟机状态为 Stopped，或运营状态为 下线隔离中/维修中/报废", ["vmstatus", "status"]),
    Signal("agent_bad", "Agent异常/采集丢失", 50,
           '_.includes(["异常", "已卸载"], item.agentState) || item.collectedDataStatus === "lost"',
           "agent 状态为 异常/已卸载，或采集数据状态为 lost", ["_agentStatus", "collectedDataStatus"]),
    Signal("unmanaged", "未纳管", 25,
           'item.agentState === "未纳管"',
           "没有 agent：agent 状态为空/未安装，且没有 agent 版本", ["_agentStatus", "agentVersion"]),
    Signal("no_hb", "无心跳", 10,
           '_.includes(["正常", "已安装"], item.agentState) && !(Number(item._agentHeartBeat) > 0)',
           "有 agent 但 agent 心跳不是正数（只判断有无，不判断新鲜度）", ["_agentHeartBeat"]),
    Signal("no_mon", "未监控", 10,
           'item.isMonitor !== "是" && item.monitorStat !== "监控中"',
           "是否监控 不是「是」，且监控状态 不是「监控中」", ["isMonitor", "monitorStat"]),
    Signal("no_status", "状态未登记", 10,
           "_.isEmpty(item.status)",
           "运营状态为空", ["status"]),
    Signal("no_owner", "无归属", 10,
           "_.isEmpty(item.user) && _.isEmpty(item.department)",
           "所属责任人与所属部门都为空", ["user", "department"]),
    Signal("sparse", "信息残缺", 5,
           '_.isEmpty(item.osSystem) || _.isEmpty(item.type) || !(Number(item.cpus) > 0) || !(Number(item.memSize) > 0)',
           "操作系统类型、主机类型、CPU 核数、内存大小 任一为空", ["osSystem", "type", "cpus", "memSize"]),
]

# 取数字段：_object_id 是 cmdb-list 约定自带；其余都是 HOST 模型真实属性（object_model detail 查证）
ROW_FIELDS = ["instanceId", "hostname", "ip", "type", "osSystem", "cpus", "memSize", "diskSize"]
QUERY_FIELDS = sorted(set([f for s in SIGNALS for f in s.fields] + ROW_FIELDS))
LIST_FIELDS = ["_object_id"] + QUERY_FIELDS

# ---------------------------------------------------------------- 配色 --------
C = {
    "bg": "#050e1f",            # 画布底色（暗黑）
    "card_end": "#0d3574e6",    # 卡片渐变（大屏默认规范 renderDefaultArgsOfPanel）
    "card_start": "#0b2b5c1a",
    "red": "#ff4c5c",
    "orange": "#fe8b31",
    "yellow": "#fed031",
    "green": "#3eb644",
    "cyan": "#50ffff",
    "sky": "#27b5f2",
    "blue": "#3a6aff",
    "purple": "#6600ff",
    "pink": "#ed64e4",
    "gray": "#7399cc",
    "text_dim": "#9db4d6",
}
LEVEL_COLOR = {"僵尸": C["red"], "疑似": C["orange"], "健康": C["green"]}
PALETTE = [C["blue"], C["cyan"], C["yellow"], C["orange"], C["sky"], C["pink"], C["purple"], C["gray"], C["green"], C["red"]]

HOST_LIST_URL = "/next/next-cmdb-instance-management/next/HOST/list"
HOST_DETAIL_URL = "/next/next-cmdb-instance-management/next/HOST/instance/"

CTX_LIST = "主机清单"
CTX_TOTAL = "主机总数"
CANVAS_W, CANVAS_H = 1920, 1080


def ex(js):
    """JS 表达式 → <% %> 占位。"""
    return "<% " + js + " %>"


def ds(name):
    """数据源取值（数据未到时兜底空值，避免读到 undefined）。"""
    return '(CTX.DS.' + name + ' ?? {})'


LIST = 'CTX.DS.' + CTX_LIST
TOTAL = '((CTX.DS.' + CTX_TOTAL + ' ?? {})["data"] ?? 0)'     # 带外层括号：?? 优先级低于 / *，不括会被截断


def zof(level):
    return '_.filter(CTX.DS.' + CTX_LIST + ' ?? [], { level: "' + level + '" })'


def zombies():
    return '_.chain(CTX.DS.' + CTX_LIST + ' ?? []).filter({ level: "僵尸" })'


# ---------------------------------------------------------------- 表达式 ------
def build_transform():
    """主机清单数据源的 transform：逐台算信号 → 僵尸指数 → 等级。"""
    weights = ", ".join('"' + s.label + '": ' + str(s.weight) for s in SIGNALS)
    sig_lines = "\n".join('        (' + s.cond + ') ? "' + s.label + '" : null,' for s in SIGNALS)
    text = """<%
  _.chain(DATA?.list ?? [])
    .map(item => ({
      ...item,
      agentState: item._agentStatus === "正常" ? "正常"
        : item._agentStatus === "异常" ? "异常"
        : item._agentStatus === "已卸载" ? "已卸载"
        : (!item._agentStatus && item.agentVersion ? "已安装" : "未纳管")
    }))
    .map(item => ({
      ...item,
      signals: [
@@SIGS@@
      ].filter(Boolean)
    }))
    .map(item => ({
      ...item,
      score: _.sumBy(item.signals, s => ({ @@W@@ })[s])
    }))
    .map(item => ({
      instanceId: item.instanceId,
      hostname: item.hostname || item.ip || "-",
      ip: item.ip || "-",
      type: item.type || "未知",
      osSystem: item.osSystem || "未知",
      status: item.status || "未登记",
      agent: item.agentState,
      cpus: Number(item.cpus) || 0,
      memGB: (Number(item.memSize) || 0) / @@MEM@@,
      diskTB: (Number(item.diskSize) || 0) / @@DISK@@,
      signals: item.signals,
      reason: item.signals.join("、") || "无",
      score: item.score,
      level: item.score >= @@Z@@ ? "僵尸" : item.score >= @@S@@ ? "疑似" : "健康"
    }))
    .orderBy(["score", "hostname"], ["desc", "asc"])
    .value()
%>"""
    for key, val in (("@@SIGS@@", sig_lines), ("@@W@@", weights), ("@@MEM@@", str(MEM_KB)),
                     ("@@DISK@@", str(DISK_KB)), ("@@Z@@", str(ZOMBIE_AT)), ("@@S@@", str(SUSPECT_AT))):
        text = text.replace(key, val)
    assert "@@" not in text
    return text


def footnote_text():
    parts = " · ".join("%s %d" % (s.label, s.weight) for s in SIGNALS)
    # 刷新：页面默认手动刷新（定时器只在 URL 的 refreshInterval > 0 时渲染），配置里没有刷新间隔字段
    return ("判定口径（只取 HOST 模型字段，不依赖监控指标）：%s  →  僵尸指数 ≥%d 判僵尸，%d–%d 疑似，<%d 健康；"
            "刷新间隔在右上角工具栏选择，默认手动"
            % (parts, ZOMBIE_AT, SUSPECT_AT, ZOMBIE_AT - 1, SUSPECT_AT))


# ---------------------------------------------------------------- YAML --------
class YamlDumper(yaml.SafeDumper):
    pass


def _repr_str(dumper, data):
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


YamlDumper.add_representer(str, _repr_str)


def to_yaml(obj):
    """对象 → YAML 文本；回读必须与原对象相等，否则退回 JSON（JSON 是合法 YAML）。"""
    text = yaml.dump(obj, Dumper=YamlDumper, allow_unicode=True, sort_keys=False,
                     width=100000, default_flow_style=False)
    try:
        if yaml.safe_load(text) == obj:
            return text
    except Exception:
        pass
    return json.dumps(obj, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- 面板构造 ----
def wrapped_conf(kind):
    if kind in ("card", "flat"):
        base = {
            "background": {"backgroundEndColor": C["card_end"], "backgroundStartColor": C["card_start"],
                           "gradientDirection": "to bottom", "opacity": 100},
            "backgroundType": "gradient",
            "borderType": "solid" if kind == "card" else "none",
        }
        if kind == "card":
            base["border"] = {"borderColor": "#ffffff", "borderRadius": 4, "borderWidth": 1,
                              "padding": {"bottom": 12, "left": 14, "right": 14, "top": 4}}
        else:
            base["border"] = {"padding": {}}
        return base
    return {"background": {}, "backgroundType": "none", "border": {"padding": {}}, "borderType": "none"}


def form_common(title, w, h, kind):
    fd = {
        "backgroundType": "none", "backgroundEndColor": C["card_end"], "backgroundStartColor": C["card_start"],
        "gradientDirection": "to bottom", "borderType": "none",
        "column": w, "row": h, "links": [], "tools": [], "opacity": 100,
        "title": title, "titleFontColor": "white", "titleFontSize": 16,
    }
    if kind in ("card", "flat"):
        fd["backgroundType"] = "gradient"
        fd["borderType"] = "solid" if kind == "card" else "none"
    if kind == "card":
        fd.update({"borderColor": "#ffffff", "borderWidth": 1, "borderRadius": 4,
                   "borderPaddingBottom": 12, "borderPaddingLeft": 14, "borderPaddingRight": 14, "borderPaddingTop": 4})
    return fd


def panel(brick_id, x, y, w, h, props, title=None, kind="flat", slots=None, container_style=None):
    """mode=yaml 面板：brickConf 为 JSON 字符串，formData.yamlProperties 是其 YAML 镜像。"""
    conf = {"brick": brick_id, "properties": props, "slots": slots or {}}
    fd = form_common(title, w, h, kind)
    fd["yamlProperties"] = to_yaml(conf)
    p = {
        "brickConf": json.dumps(conf, ensure_ascii=False),
        "brickContainerStyle": container_style or {},
        "brickId": brick_id,
        "formData": fd,
        "height": h,
        "mode": "yaml",
        "source": "brick",
        "type": "brick",
        "width": w,
        "wrapped": kind != "none",
        "wrappedConf": wrapped_conf(kind),
        "x": x,
        "y": y,
    }
    if title is not None:
        p["title"] = title
        p["titleStyle"] = {"color": "white", "fontSize": 16}
    else:
        p["titleStyle"] = {}
    return p


def fmt(js):
    """数字 → 带千分位的字符串（统计卡 value 传字符串就原样显示；传数字会被缩写成 2K / 自动换算 GB→TB）。"""
    return "(" + js + ').toLocaleString("en-US")'


def nice_max(values_js):
    """坐标轴上限：比最大值多留约 20%，并向上取整到「好记」的刻度，给柱子右侧的数值标签留位置。

    values_js 须是「数值数组」表达式。单表达式写法：外层箭头函数接最大值 m，内层箭头函数接刻度 s。
    """
    return ("(m => m > 0 ? (s => Math.ceil(m * 1.2 / s) * s)(Math.pow(10, Math.floor(Math.log10(m / 2)))) : 10)"
            "(Math.max.apply(null, [0].concat(" + values_js + ")))")


def card(title, value_js, suffix, color, icon, x, y, w=3, h=4, url=None):
    """指标卡：value 用模板字符串拼成「<数值><后缀>」，绕过构件的短缩写（value 为字符串时原样显示）。"""
    props = {
        "title": None,
        "iconPosition": "right",
        "icon": icon,
        "showCard": False,
        "format": {"precision": 0, "unit": ""},
        "value": ex("`${" + value_js + "}" + suffix + "`"),
        "valueStyle": {"color": color, "fontSize": "30px"},
    }
    if url:
        props["url"] = url
    return panel("general-charts.statistic-card", x, y, w, h, props, title=title, kind="card")


def donut(title, data_js, group_field, x, y, w=6, h=9, colors=None):
    props = {
        "data": ex(data_js),
        "groupField": group_field,
        "yField": "count",
        "colors": colors or PALETTE,
        "radius": 0.72,
        "innerRadius": 0.5,
        "labelSettings": {"content": "{{field}}:{{value}}", "style": {"fill": "#ffffff"}},
        "innerTextCfg": {"countField": "count", "content": "{{total}}", "style": {}},
        "legends": False,
        "showPercentOnly": True,
        "showPercentWithVal": True,
        "fillOpacity": 0.85,
        "showBackground": True,
        "style": {"height": "100%"},
    }
    return panel("chart-v2.pie-chart", x, y, w, h, props, title=title, kind="flat",
                 container_style={"overflow": "hidden"})


def hbar(title, data_js, group_field, max_values_js, x, y, w=6, h=9):
    """横向柱图。axis.yAxis.max 经 getMinMax 并入刻度（chart-v2 1.111.8 实测源码），给右侧数值标签留白。"""
    props = {
        "data": ex(data_js),
        "groupField": group_field,
        "yField": "count",
        "xField": group_field,
        "labelSettings": {"content": None, "style": {"fill": "#ffffff", "fontWeight": 600}, "position": "right"},
        "adjustType": "stack",
        "legends": False,
        "axis": {"xAxis": {"type": "cat"}, "yAxis": {"max": ex(nice_max(max_values_js))}},
        "style": {"height": "100%"},
    }
    return panel("chart-v2.horizontal-bar-chart", x, y, w, h, props, title=title, kind="flat")


def cell_text(color_js=None):
    props = {"textContent": "<% _.isObject(DATA.cellData) ? JSON.stringify(DATA.cellData) : DATA.cellData %>"}
    if color_js:
        props["style"] = {"color": ex(color_js), "fontWeight": 600}
    return {"brick": "span", "properties": props, "slots": {}}


def table_column(data_index, title, width=None, sorter=False, use_brick=None):
    col = {"dataIndex": data_index, "key": data_index, "title": title, "sorter": sorter}
    if width is not None:
        col["width"] = width
    col["useBrick"] = use_brick or cell_text()
    return col


def build(name):
    panels = []

    # ---- 标题 ----
    panels.append(panel(
        "micro-dashboard.page-title", 0, 0, 24, 3,
        {"pageTitle": name},
        title=None, kind="none",
        slots={"rightToolbar": {"type": "bricks", "bricks": [
            {"brick": "dashboard-v2.date-indicator-card", "properties": {"type": "vertical"}}]}}))

    # ---- 指标卡（8 张，各 3 列）----
    icons = [
        {"category": "colored-pseudo-3d", "icon": "host", "lib": "easyops"},
        {"category": "model", "icon": "host", "lib": "easyops"},
        {"category": "monitor", "icon": "host", "lib": "easyops"},
        {"category": "colored-pseudo-3d", "icon": "linux-virtual-machine", "lib": "easyops"},
        {"category": "colored-pseudo-3d", "icon": "cluster", "lib": "easyops"},
        {"category": "colored-pseudo-3d", "icon": "host", "lib": "easyops"},
        {"category": "colored-pseudo-3d", "icon": "linux-virtual-machine", "lib": "easyops"},
        {"category": "colored-pseudo-3d", "icon": "cluster", "lib": "easyops"},
    ]
    # 占比：僵尸数 / 主机总数 × 100，保留 1 位小数；分母带括号（?? 优先级低于 / *）
    ratio_js = '(' + TOTAL + ' > 0 ? Math.round(_.size(' + zof("僵尸") + ') / ' + TOTAL + ' * 1000) / 10 : 0)'
    cards = [
        ("主机总数", fmt(TOTAL), " 台", C["cyan"], HOST_LIST_URL),
        ("僵尸主机", fmt("_.size(" + zof("僵尸") + ")"), " 台", C["red"], None),
        ("疑似主机", fmt("_.size(" + zof("疑似") + ")"), " 台", C["orange"], None),
        ("健康主机", fmt("_.size(" + zof("健康") + ")"), " 台", C["green"], None),
        # 比例与容量固定 1 位小数（toFixed 返回字符串，不会被去掉末尾的 0）
        ("僵尸占比", "(" + ratio_js + ").toFixed(1)", "%", C["yellow"], None),
        ("僵尸占用vCPU", fmt('_.sumBy(' + zof("僵尸") + ', "cpus")'), " 核", C["sky"], None),
        ("僵尸占用内存", '(_.sumBy(' + zof("僵尸") + ', "memGB") / 1024).toFixed(1)', " TB", C["sky"], None),
        ("僵尸占用磁盘", '_.sumBy(' + zof("僵尸") + ', "diskTB").toFixed(1)', " TB", C["sky"], None),
    ]
    for i, (title, js, suffix, color, url) in enumerate(cards):
        panels.append(card(title, js, suffix, color, icons[i], x=3 * i, y=3, url=url))

    # ---- 图表（4 张，各 6 列）----
    panels.append(donut(
        "主机健康度分布",
        '["' + '", "'.join(LEVELS) + '"].map(l => ({ level: l, count: _.size(_.filter(CTX.DS.' + CTX_LIST + ' ?? [], { level: l })) }))',
        "level", x=0, y=7, colors=[LEVEL_COLOR[l] for l in LEVELS]))
    panels.append(hbar(
        "僵尸成因排行",
        zombies() + '.flatMap("signals").countBy().toPairs()'
        '.orderBy(x => x[1], "desc").map(x => ({ signal: x[0], count: x[1] })).value()',
        "signal",
        '_.values(_.countBy(_.flatMap(' + zof("僵尸") + ', "signals")))',
        x=6, y=7))
    panels.append(donut(
        "僵尸主机 · 按类型",
        zombies() + '.groupBy("type").toPairs()'
        '.orderBy(x => x[1].length, "desc").map(x => ({ type: x[0], count: x[1].length })).value()',
        "type", x=12, y=7))
    panels.append(hbar(
        "僵尸主机 · 按操作系统",
        zombies() + '.groupBy("osSystem").toPairs()'
        '.orderBy(x => x[1].length, "desc").map(x => ({ osSystem: x[0], count: x[1].length })).value()',
        "osSystem",
        '_.values(_.countBy(' + zof("僵尸") + ', "osSystem"))',
        x=18, y=7))

    # ---- 表格 ----
    # ellipsisInfo：单元格单行省略（否则成因列折行，行高翻倍把分页器挤出面板）
    columns = [
        # 固定列宽合计约 734px，余下宽度留给「成因」（五项成因全称约 290px，尽量不折出不必要省略号）
        table_column("hostname", "主机名", 200, True,
                     {"brick": "presentational-bricks.brick-link",
                      "properties": {"type": "text",
                                     "label": "<% _.isObject(DATA.cellData) ? JSON.stringify(DATA.cellData) : DATA.cellData %>",
                                     "url": ex('"' + HOST_DETAIL_URL + '" + DATA.rowData["instanceId"]')},
                      "slots": {}}),
        table_column("ip", "IP", 110, True),
        table_column("type", "主机类型", 100),
        table_column("osSystem", "操作系统", 96),
        table_column("agent", "Agent", 70),
        table_column("level", "等级", 64, True,
                     cell_text('({"僵尸": "' + C["red"] + '", "疑似": "' + C["orange"] + '", "健康": "' + C["green"]
                               + '"})[DATA.cellData] || "#ffffff"')),
        table_column("score", "僵尸指数", 104, True),
        table_column("reason", "成因"),
    ]
    panels.append(panel(
        "presentational-bricks.brick-table", 0, 16, 14, 11,
        {
            "showHeader": True,
            "zebraPattern": True,
            "size": "small",
            "ellipsisInfo": True,
            "rowKey": "instanceId",
            "shouldUpdateUrlParams": False,
            "shouldRenderWhenUrlParamsUpdate": False,
            "frontSearch": True,
            "dataSource": {"list": ex('_.filter(CTX.DS.' + CTX_LIST + ' ?? [], item => item.level !== "健康")'),
                           "pageSize": 6},
            "columns": columns,
            "showCard": False,
            "pagination": True,
        },
        title="非健康主机清单（僵尸 + 疑似）"))

    panels.append(panel(
        "dashboard-v2.scroll-table", 14, 16, 10, 11,
        {
            "dataSource": {"list": ex("_.take(" + zof("僵尸") + ", 30)")},
            "rowKey": "instanceId",
            "ellipsisInfo": True,
            "columns": [
                {"dataIndex": "hostname", "key": "hostname", "title": "主机名"},
                {"dataIndex": "ip", "key": "ip", "title": "IP"},
                {"dataIndex": "type", "key": "type", "title": "主机类型"},
                {"dataIndex": "score", "key": "score", "title": "僵尸指数"},
            ],
            "autoplaySpeed": 3000,
            "slidesToShow": 9,
            "slidesToScroll": 1,
            "useSwiper": True,
        },
        title="僵尸指数 Top 榜"))

    # ---- 脚注：判定口径 ----
    panels.append(panel(
        "div", 0, 27, 24, 1,
        {"style": {"fontSize": "12px", "fontWeight": 400, "color": C["text_dim"], "letterSpacing": "0.5px"},
         "textContent": footnote_text()},
        title=None, kind="none"))

    # ---- 数据源 ----
    list_fields_yaml = "\n".join("    - " + f for f in LIST_FIELDS)
    list_args = ("- HOST\n- page: 1\n  pageSize: " + str(LIST_PAGE_SIZE) + "\n  fields:\n"
                 + list_fields_yaml + "\n  sort: []\n")
    transform = build_transform()
    context = [
        {
            "id": "data_1_hostList",
            "name": CTX_LIST,
            "type": "cmdb-list",
            "provider": "easyops.api.cmdb.instance@PostSearchV3:1.1.0",
            "dataType": "array",
            "args": list_args,
            "formData": {
                "mode": "form", "name": CTX_LIST, "objectId": "HOST", "page": 1, "pageSize": LIST_PAGE_SIZE,
                "fields": QUERY_FIELDS, "funcs": [], "group_fields": [],
                "query": {"instances": {"query": {}, "type": "all"}, "objectId": "HOST"},
                "sort": [], "transform": transform, "yamlArgs": "",
            },
            "outputFields": [{"alisa": "", "key": k} for k in
                             ("instanceId", "hostname", "ip", "type", "osSystem", "status", "agent", "cpus", "memGB",
                              "diskTB", "signals", "reason", "score", "level")],
            "transform": transform,
        },
        {
            "id": "data_2_hostTotal",
            "name": CTX_TOTAL,
            "type": "cmdb-count",
            "provider": "easyops.api.cmdb.instance@SearchTotal:1.0.0",
            "dataType": "object",
            "args": "- HOST\n- query: {}\n",
            "formData": {
                "mode": "form", "name": CTX_TOTAL, "objectId": "HOST", "page": 1, "pageSize": 20,
                "fields": [], "funcs": [], "group_fields": [],
                "query": {"instances": {"query": {}, "type": "all"}, "objectId": "HOST"},
                "sort": [], "transform": "", "yamlArgs": "",
            },
            "outputFields": [{"alisa": "", "key": k} for k in ("code", "error", "message", "data")],
            "transform": None,
        },
    ]

    body = {
        "name": name,
        "category": "大屏",
        "dashboardVersion": "v2",
        "template": "bigScreen",
        "timerange": "now-1h",
        "namespace": "dashboard",
        "hiddenTimeRange": True,
        "adaptive": False,
        "type": "builtIn",
        "background": {"backgroundColor": C["bg"], "backgroundImage": []},
        "size": {"width": CANVAS_W, "height": CANVAS_H, "gap": 8},
        "context": context,
        "panels": panels,
        "variables": [],
        "messages": [],
    }
    rules = {
        "data_source": "CMDB 模型 HOST（不依赖监控指标）",
        "agent_state_rule": "`_agentStatus` 为 正常/异常/已卸载 时照搬；为空且 `agentVersion` 非空记为「已安装」；"
                            "其余（空且无版本、未安装）记为「未纳管」。各信号按归一后的状态判定，不重复计分",
        "signals": [{"key": s.key, "label": s.label, "weight": s.weight, "desc": s.desc, "fields": s.fields}
                    for s in SIGNALS],
        "level_rule": "僵尸指数 = 命中信号权重之和；≥%d 僵尸，%d–%d 疑似，<%d 健康"
                      % (ZOMBIE_AT, SUSPECT_AT, ZOMBIE_AT - 1, SUSPECT_AT),
        "units": {"memSize": "KB → GB（/%d）" % MEM_KB, "diskSize": "KB → TB（/%d）" % DISK_KB},
        "limits": "cmdb-list 单页上限 %d 台：HOST 超过该数的环境只统计前 %d 台（主机总数卡片不受影响）。"
                  % (LIST_PAGE_SIZE, LIST_PAGE_SIZE),
    }
    return body, rules


def main(out_dir, name):
    body, rules = build(name)
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    text = json.dumps(body, ensure_ascii=False, indent=1)
    io.open(os.path.join(out_dir, "dashboard.json"), "w", encoding="utf-8").write(text)
    io.open(os.path.join(out_dir, name + ".json"), "w", encoding="utf-8").write(text)
    io.open(os.path.join(out_dir, "rules.json"), "w", encoding="utf-8").write(
        json.dumps(rules, ensure_ascii=False, indent=1))

    # 自检：brickConf 可回读；yamlProperties 回读后与 brickConf 相等；args 可解析
    for p in body["panels"]:
        conf = json.loads(p["brickConf"])
        assert yaml.safe_load(p["formData"]["yamlProperties"]) == conf, "yaml 镜像不一致: %s" % p.get("title")
    for c in body["context"]:
        parsed = yaml.safe_load(c["args"])
        assert parsed[0] == "HOST" and isinstance(parsed[1], dict), c["name"]

    print("name=%s template=%s size=%s background=%s" % (
        body["name"], body["template"], json.dumps(body["size"]), body["background"]["backgroundColor"]))
    print("context:")
    for c in body["context"]:
        print("  %-8s type=%-11s provider=%s" % (c["name"], c["type"], c["provider"]))
    print("panels (%d):" % len(body["panels"]))
    for p in body["panels"]:
        print("  x=%-2s y=%-2s w=%-2s h=%-2s %-38s %s" % (
            p["x"], p["y"], p["width"], p["height"], p["brickId"], p.get("title") or ""))
    print("footnote: " + footnote_text())


if __name__ == "__main__":
    args = sys.argv[1:]
    nm = "僵尸主机监控"
    if "--name" in args:
        nm = args[args.index("--name") + 1]
        args = args[:args.index("--name")] + args[args.index("--name") + 2:]
    main(args[0], nm)
