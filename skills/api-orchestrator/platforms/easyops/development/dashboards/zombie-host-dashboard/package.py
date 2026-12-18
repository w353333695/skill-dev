# -*- coding: utf-8 -*-
"""把「僵尸主机监控」大屏打成离线交付包（可导入成品）。

用法:
  python3 package.py <build目录> <输出目录> [--version 1.0.0]

输出:
  <输出目录>/仪表盘_僵尸主机监控_<版本>.zip   内含同名目录：
      僵尸主机监控.json   仪表盘配置（创建接口的请求体）
      判定口径.json       信号、权重、阈值（机器可读）
      内容清单.md         数据源 / 面板布局 / 每个面板的取数
      导入说明.md         交付物清单 / 导入方式 / 验收 / 依赖与注意 / 验证情况

说明文档由 build 目录里的 dashboard.json 与 rules.json 生成，口径只有一份来源。
zip 的时间戳固定，同样的输入得到逐字节相同的包。
"""
from __future__ import print_function

import io
import json
import os
import shutil
import sys
import zipfile

import yaml

PKG_NAME = "僵尸主机监控"
CATEGORY = "仪表盘"
VERIFIED_ENV = "192.168.110.24 / org 1888，2026-12-18，仪表盘微应用 1.45.2"


def panel_rows(dash):
    rows = []
    for p in dash["panels"]:
        conf = json.loads(p["brickConf"])
        props = conf.get("properties") or {}
        title = p.get("title") or (p["brickId"] if p["brickId"] not in ("micro-dashboard.page-title", "div")
                                   else ("页脚：判定口径" if p["brickId"] == "div" else "标题栏"))
        if p["brickId"] == "general-charts.statistic-card":
            detail = "取数：`%s`" % props.get("value", "")
        elif p["brickId"] in ("chart-v2.pie-chart", "chart-v2.horizontal-bar-chart"):
            detail = "取数：`%s`" % props.get("data", "")
        elif p["brickId"] == "presentational-bricks.brick-table":
            cols = "、".join(c["title"] for c in props["columns"])
            detail = "列：%s；每页 %s 行" % (cols, props["dataSource"].get("pageSize"))
        elif p["brickId"] == "dashboard-v2.scroll-table":
            cols = "、".join(c["title"] for c in props["columns"])
            detail = "列：%s；一屏 %s 行，每 3 秒滚动" % (cols, props.get("slidesToShow"))
        elif p["brickId"] == "div":
            detail = props.get("textContent", "")
        else:
            detail = "`%s`" % props.get("pageTitle", "")
        rows.append((p["x"], p["y"], p["width"], p["height"], p["brickId"], title, detail))
    return rows


def write_readme(path, dash, rules, version):
    sig = rules["signals"]
    sig_rows = "\n".join("| %s | %s | %d |" % (s["label"], s["desc"], s["weight"]) for s in sig)
    th = rules["level_rule"]
    text = u"""# {name} {ver} —— 导入说明

EasyOps 仪表盘（CMDB `_DASHBOARD` 实例）的离线交付包。暗黑大屏，数据只取 HOST 模型，不依赖监控指标。

## 1. 交付物清单

| 文件 | 内容 |
|---|---|
| `{name}.json` | 仪表盘配置，即创建接口的请求体（平铺字段，无 `instance` 包装） |
| `判定口径.json` | {n} 个信号的判定条件、权重与分级阈值 |
| `内容清单.md` | 盘面构成：数据源、面板布局、每个面板的取数 |
| `导入说明.md` | 本文件 |

## 2. 导入方式

### 2.1 创建接口（已验证）

`POST http://<EasyOps 主机>:8079/v2/object/_DASHBOARD/instance`

请求头：`Content-Type: application/json`、`Host: admin.easyops.local`、`org: <租户 org>`、`user: <有 _DASHBOARD 创建权限的用户名>`。
请求体：`{name}.json` 原文。

```bash
curl -X POST "http://<EasyOps 主机>:8079/v2/object/_DASHBOARD/instance" \\
  -H "Content-Type: application/json" \\
  -H "Host: admin.easyops.local" \\
  -H "org: <租户org>" -H "user: <用户名>" \\
  --data-binary @"{name}.json"
# 成功返回：{{"code":0,...,"data":{{"instanceId":"<13位>","name":"{name}",...}}}}
```

用 api-orchestrator 的 api-cli 等价：

```bash
scripts/run.sh --spec $PLATFORMS_ROOT/easyops/easyops-cmdb.yaml \\
  dashboard create _DASHBOARD --body-file "{name}.json" --yes
```

### 2.2 前端导入页（未验证）

仪表盘列表页的「导入」上传 .json，走 `ImportInstanceWithJson`，按 `instanceId` 匹配更新。
本包的 JSON 不带 `instanceId`（由平台生成），这条路径没有验证过，请用 2.1。

## 3. 验收

打开 `https://<EasyOps 主机>/next/dashboard/dashboard/v2/<instanceId>?_fullscreen_=true`（全屏，1920×1080 等比缩放）；
去掉 `_fullscreen_=true` 则嵌在平台导航内，画布按窗口宽度等比缩小。

核对点：

1. 8 张指标卡显示「数值 + 单位」的精确值（不是 2K 这类缩写）。
2. 「主机健康度分布」三段为 僵尸 / 疑似 / 健康，中心数字 = 主机总数。
3. 「僵尸成因排行」柱子右侧的数值标签完整，没有被裁切。
4. 「非健康主机清单」每页 6 行、分页器可见；主机名可点进实例详情。
5. 「僵尸指数 Top 榜」自动滚动。
6. 页脚一行是判定口径。

## 4. 依赖与注意

**依赖**：只读 CMDB 的 HOST 模型现有属性（{fields}）。不改模型、不建指标、不建采集任务。

**判定口径**：先归一 agent 状态：{agent_rule}。再逐台计分：

| 信号 | 判定条件（HOST 字段） | 权重 |
|---|---|---|
{sig_rows}

{th}。

**这个环境的实际效果**：HOST 的 agent 状态、虚拟机状态、采集数据状态、责任人、部门、是否监控等字段基本为空，
能区分主机的只有「有没有 agent」和「管理属性是否登记」。2026-12-18 按 1927 台试算：僵尸 1465、疑似 462、健康 0。
口径是数据现状的如实反映——没有一台主机同时做到已纳管、在监控、有归属、状态已登记。

**限制**：

- {limit}
- agent 心跳只判断有无（`> 0`），不判断新鲜度：`_agentHeartBeat` 的时间单位在现网数据里无法核实（全部是 -1）。
- 不自动刷新：仪表盘默认手动刷新，自动刷新靠 URL 的 `refreshInterval=<秒>`（工具栏「Manual Refresh」下拉就是写这个参数，
  档位 手动 / 5 秒 / 15 秒 / 30 秒 / 1 分钟 / 5 分钟 / 30 分钟），配置里没有刷新间隔字段。大屏挂墙时把参数带在书签里。
- 大屏模板不显示变量选择器；本盘配置了 `hiddenTimeRange: true`，时间选择器也不显示。
- 「僵尸指数 Top 榜」每 3 秒滚动一次是构件自己的行为（`autoplaySpeed`），与数据刷新无关。
- 画布固定 1920×1080。HOST 数量、字段取值变化都不需要改配置。

**怎么改口径**（权重、阈值、增减信号）：

1. 取当前配置：`object_instance search _DASHBOARD`，`fields` 用 `["*"]`，按 `instanceId` 过滤。
2. 改 `context` 里 `name=主机清单` 的 `transform`：
   - 权重在 `score: _.sumBy(item.signals, s => ({{ ... }})[s])` 的对象里；
   - 分级阈值在末尾 `item.score >= 50 ? "僵尸" : item.score >= 25 ? "疑似" : "健康"`；
   - 增减信号：在 `signals` 数组里加/删一行「条件 ? "名称" : null」，并在权重对象里登记同名权重。
3. 同步改页脚（`brickId` 为 `div` 的面板的 `textContent`）和 `判定口径.json`。
4. 回写：`PUT /v2/object/_DASHBOARD/instance/<instanceId>`。全量覆盖，必须回传完整配置，漏传的字段会被清空。

**实现要点**（给后续维护的人）：

- `template=bigScreen` 会强制 `dark-v2` 主题；卡片用大屏默认的深蓝渐变（`wrappedConf`），标题白色。
- 数据源 2 个：`主机清单`（cmdb-list，HOST，`pageSize: 3000`）在 `transform` 里算信号、指数、等级；`主机总数`（cmdb-count）。
  其余面板都从 `CTX.DS.主机清单` 聚合，不另发请求。
- 指标卡的 `value` 用模板字符串拼成「<数值><单位>」的**字符串**：statistic-card 对数字会短缩写（1927 → 2K），
  `unit` 写 GB 还会被自动换算成 TB；字符串原样显示。
- 横向柱图设 `axis.yAxis.max`（最大值 × 1.2 向上取整到好记的刻度），否则顶格的柱子右侧数值标签会被裁切。
- 表格开 `ellipsisInfo`（单行省略），否则「成因」列折行、行高翻倍，分页器被挤出面板。
- 面板都是 `mode: yaml`：在界面编辑器里改的是 YAML，表达式不会被表单覆盖。
- `<% %>` 里是**单个 JS 表达式**，由前端原生求值；本包只用 `_.chain`、表达式体箭头函数、三元、`??`、`?.`。
- `memSize`、`diskSize` 的单位是 KB（平台各采集器统一按 KB 上报）。

## 5. 验证情况

已验证（{env}）：

- 创建接口 `code=0`；读回配置与本地逐项比对一致。
- 无头浏览器打开真实页面：全屏 1920×1080 与 1440×900 普通窗口两种视图渲染正常；两个数据源请求经网关返回；
  控制台没有表达式报错。
- 指标卡数字与「同一份表达式对全量 HOST 数据的本地计算」一致。
- 主机名链接打开实例详情页；「主机总数」卡链接打开主机列表页；Top 榜在自动滚动。
- 判定逻辑用 22 个构造用例逐条核对（关机、下线隔离、维修、报废、Agent 异常/已卸载/未安装、采集丢失、无心跳、
  未监控、状态未登记、无归属、信息残缺及其组合，空数据源）。

未验证：

- 其他环境、其他构件版本（本环境的 general-charts 1.24.10 / chart-v2 1.111.8 / dashboard-v2 1.19.2 / presentational-bricks 1.339.2）。
- 前端导入页上传（见 2.2）。
- HOST 超过 3000 台的环境。
- 关机/下线/报废、Agent 异常/已卸载、采集丢失这几类硬证据信号在真实数据下的展示：现网对应字段全空，只用构造数据验证了判定逻辑。
""".format(
        name=PKG_NAME, ver=version, n=len(sig), agent_rule=rules["agent_state_rule"], sig_rows=sig_rows, th=th,
        fields="、".join("`%s`" % f for f in sorted(set(f for s in sig for f in s["fields"]))),
        limit=rules["limits"], env=VERIFIED_ENV)
    io.open(path, "w", encoding="utf-8").write(text)


def write_manifest(path, dash, rules, version):
    lines = []
    lines.append(u"# %s %s —— 内容清单" % (PKG_NAME, version))
    lines.append(u"")
    lines.append(u"不用打开工具就能知道包里有什么。配置主体是 `%s.json`（_DASHBOARD 实例的平铺字段）。" % PKG_NAME)
    lines.append(u"")
    lines.append(u"## 画布")
    lines.append(u"")
    lines.append(u"- 名称 `%s`，分类「%s」，模板 `%s`（强制暗黑主题），画布 %s×%s，24 列 × 28 行网格。"
                 % (dash["name"], dash["category"], dash["template"], dash["size"]["width"], dash["size"]["height"]))
    lines.append(u"- 底色 `%s`；卡片深蓝渐变 `#0b2b5c1a → #0d3574e6`；标题白色。" % dash["background"]["backgroundColor"])
    lines.append(u"- 不自动刷新：页面默认手动刷新；要自动刷新，在工具栏「Manual Refresh」里选间隔，或访问时在 URL 带 `refreshInterval=<秒>`。")
    lines.append(u"")
    lines.append(u"## 数据源（%d 个，只读 HOST 模型）" % len(dash["context"]))
    lines.append(u"")
    for c in dash["context"]:
        args = yaml.safe_load(c["args"])
        body = args[1]
        if c["type"] == "cmdb-list":
            desc = u"模型 `%s`，`pageSize: %s`，取 %d 个字段" % (args[0], body.get("pageSize"), len(body.get("fields", [])))
        else:
            desc = u"模型 `%s`，满足条件的实例总数" % args[0]
        lines.append(u"- **%s**（`%s`，`%s`）：%s" % (c["name"], c["type"], c["provider"], desc))
    lines.append(u"")
    lines.append(u"`主机清单` 的 `transform` 逐台计算：归一 agent 状态 → 命中的信号 → 僵尸指数（权重和）→ 等级，并按指数降序。"
                 u"其余面板都从它聚合。")
    lines.append(u"")
    lines.append(u"## 判定口径")
    lines.append(u"")
    lines.append(u"%s" % rules["agent_state_rule"])
    lines.append(u"")
    lines.append(u"| 信号 | 判定条件 | 权重 | 用到的字段 |")
    lines.append(u"|---|---|---|---|")
    for s in rules["signals"]:
        lines.append(u"| %s | %s | %d | %s |" % (s["label"], s["desc"], s["weight"], "、".join(s["fields"])))
    lines.append(u"")
    lines.append(u"%s。" % rules["level_rule"])
    lines.append(u"")
    lines.append(u"## 面板（%d 个）" % len(dash["panels"]))
    lines.append(u"")
    lines.append(u"| 位置（x, y, 宽, 高） | 构件 | 标题 | 内容 |")
    lines.append(u"|---|---|---|---|")
    for x, y, w, h, brick, title, detail in panel_rows(dash):
        d = detail.replace("|", "\\|")
        if len(d) > 260:
            d = d[:257] + "…"
        lines.append(u"| %d, %d, %d, %d | `%s` | %s | %s |" % (x, y, w, h, brick, title, d))
    lines.append(u"")
    io.open(path, "w", encoding="utf-8").write(u"\n".join(lines))


def main(build_dir, out_dir, version):
    dash = json.load(io.open(os.path.join(build_dir, "dashboard.json"), encoding="utf-8"))
    rules = json.load(io.open(os.path.join(build_dir, "rules.json"), encoding="utf-8"))
    pkg = u"%s_%s_%s" % (CATEGORY, PKG_NAME, version)
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    staging = os.path.join(out_dir, ".staging")
    if os.path.isdir(staging):
        shutil.rmtree(staging)
    root = os.path.join(staging, pkg)
    os.makedirs(root)
    io.open(os.path.join(root, PKG_NAME + u".json"), "w", encoding="utf-8").write(
        json.dumps(dash, ensure_ascii=False, indent=1))
    io.open(os.path.join(root, u"判定口径.json"), "w", encoding="utf-8").write(
        json.dumps(rules, ensure_ascii=False, indent=1))
    write_manifest(os.path.join(root, u"内容清单.md"), dash, rules, version)
    write_readme(os.path.join(root, u"导入说明.md"), dash, rules, version)

    zip_path = os.path.join(out_dir, pkg + ".zip")
    if os.path.exists(zip_path):
        os.unlink(zip_path)
    names = sorted(os.listdir(root))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for n in names:
            data = io.open(os.path.join(root, n), "rb").read()
            info = zipfile.ZipInfo(filename=pkg + "/" + n, date_time=(2026, 12, 18, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    shutil.rmtree(staging)

    with zipfile.ZipFile(zip_path) as zf:
        assert zf.testzip() is None
        print("zip: %s (%d bytes)" % (zip_path, os.path.getsize(zip_path)))
        for info in zf.infolist():
            print("   %7d  %s" % (info.file_size, info.filename))


if __name__ == "__main__":
    argv = sys.argv[1:]
    ver = "1.0.0"
    if "--version" in argv:
        i = argv.index("--version")
        ver = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    main(argv[0], argv[1], ver)
