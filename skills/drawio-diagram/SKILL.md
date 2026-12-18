---
name: drawio-diagram
description: 把「自然语言 + 资料」变成可编辑的 draw.io 图并导出：架构图、数据流图、调用关系图、依赖关系图，以及左到右的树状图和链式图，输出 .drawio 文件（可多标签页），可导出 PNG / JPG / PDF / SVG（每页一个文件，PDF 是矢量图）。模型只写一份 YAML 规格（节点在哪条通道第几行、连线和连线说明），坐标、正交走线、连线说明避让、跨线由程序计算，再用 draw.io 官方引擎渲染并实测审计（说明是否压线、连线是否穿节点、交叉处是否恰好一道跨线）。触发场景：画 drawio / draw.io 图、生成 .drawio 文件、把 drawio 图导出成 PNG / JPG / PDF / SVG、要架构图 / 数据流图 / 调用关系图 / 组件依赖图的 drawio 格式、给图加跨线、检查 drawio 图的连线说明是否压线、把文字资料或接口文档画成链路图。不适用于时序图、思维导图、自由摆放的网络拓扑图，以及 Mermaid 就够用的简单图。
---

# Draw.io Diagram — 自然语言 + 资料 → 可编辑 draw.io 图

分工是固定的：**模型管语义，程序管几何，draw.io 官方引擎管验收。**

- 模型只决定：有哪些节点和连线、每条连线的说明、节点放在哪条通道的第几行、哪些次要连线不画。
- 程序决定：坐标、端口、正交走线、说明放在哪不压线、交叉处由谁跳线，并写出未压缩的 draw.io XML。
- 官方引擎无头渲染出预览图，再对真实几何做审计。结论以审计数字为准，不以“看着差不多”为准。

下文的 `$SKILL` 是占位符，指本 skill 的目录，运行命令时替换成实际路径（加载 skill 时给出的 Base directory，例如 `/workspace/.claude/skills/drawio-diagram`）。

## 适用范围

| 适合 | 不适合 |
|---|---|
| 分层的架构图、数据流图、调用关系图、依赖关系图 | 时序图、思维导图 |
| 左到右的树状图、链式图 | 自由摆放的网络拓扑图 |
| 每页约 40 个节点、55 条带说明的连线（实测上限：节点最多的一页 39 个，连线最多的一页 52 条） | 更密的图：说明会放不下，只能减线或拆页 |
| 一个文件多个标签页，每页一张图 | 自上而下的布局（只支持从左到右） |

## 执行流程

### Step 0 环境自检

```bash
python3 $SKILL/scripts/drawio.py doctor
```

缺 PyYAML 就装（`pip install pyyaml`）；缺查看器引擎执行 `python3 $SKILL/scripts/drawio.py fetch-engine`；缺 Chromium 或 Playwright 时见 `references/troubleshooting.md`。渲染环境补不齐也能出图，只是审计会被跳过——交付时必须如实说明“未经真实引擎审计”。

### Step 1 定范围，从资料里提炼节点和连线

1. 一张图只讲一个主题；多个主题写成多个标签页，不要挤在一页。
2. 阅读方向固定从左到右：来源 → 入口 → 核心 → 依赖 → 存储。
3. 逐条列出连线，写成「谁 → 谁，协议 / 内容」，例如 `pay_service → MySQL：支付流水读写`。资料里找不到依据的连线不要画。
4. 连线说明用短语，一行能放下最好；需要两行时用 `|` 多行写法。
5. 超出密度的次要连线不画，写进页底 `notes` 并注明“未画出”。零冲突比边数重要。

### Step 2 分通道、定行号——最影响成败的一步

通道（lane）是图上的竖列，代表一层；行（row）是节点在这一列里的位置。先读 `references/layout-rules.md`（第一次用必读），要点：

- 通道按调用方向从左到右排；被多个节点读写的枢纽（网关、数据库、消息队列）做成高节点（`span`），让调用方都能水平直连。
- 同一通道里上下相邻的节点之间用短竖线相连；夹在两条竖线中间的节点放中间。
- 方向相反的一对调用合并成一条双向箭头（`both: true`），不要画成两条。
- 链式图保持纯链，不要有跳过中间一环的连线。
- 拿不准行序时先按直觉写，再试 `--order auto`（只在真实排版更好时才会被采用）。

### Step 3 写规格（YAML）

字段说明见 `references/spec.md`。照着例子写：

- `examples/web-order.yaml`——单页分层架构图（最常见）
- `examples/order-system.yaml`——多页：树状图 + 链式图
- `examples/easyops/`——真实的六页图集，含自定义主题 `theme.yaml`

不要手写坐标或 draw.io XML，只写规格。

### Step 4 快速诊断（秒级，不用渲染）

```bash
python3 $SKILL/scripts/drawio.py diagnose SPEC.yaml
```

输出每页的交叉数、跨线分配和“说明文字问题”。改规格直到 `说明文字问题 0 处`。每条问题都带具体连线和改法提示。

### Step 5 出图 + 渲染审计（一条命令）

```bash
python3 $SKILL/scripts/drawio.py all SPEC.yaml -o OUT.drawio
```

产出三样：`OUT.drawio`（交付物）、`OUT.plan.json`（规划，审计用）、`OUT-预览/`（每页一张 PNG 和 `geometry.json`）。输出位置按用户要求；没要求时放在工作空间根目录，文件名用图的主题。常用选项：`--tiles 2x2` 额外输出四分块放大图；`--pages 0,2` 只审计部分页；`--jump gap` 换跨线样式；`--json` 给程序读。

退出码：`0` 通过；`1` 审计有错误，按提示改规格后重跑；`2` 规格或参数写错（按报错位置改）；`3` 渲染环境不可用。

### Step 6 看图，迭代

用 Read 打开 `OUT-预览/` 里的 PNG，判断三件事：通道划分是否符合直觉、说明是否一眼可读、有没有明显绕远的线。细节看不清就重跑并加 `--tiles 2x2`。常见问题按下表改规格，回到 Step 4。

| 现象 | 改法 |
|---|---|
| 说明被别的连线穿过 | 把连线两端的节点错开一行，或减少同一通道里的连线 |
| 两条连线的说明重叠 | 把其中一端的节点挪一行，或缩短说明 |
| 说明没有位置放 | 缩短说明，或把被调用方做成高节点让这条线水平直连 |
| 连线穿过节点 | 调整节点行号，或给这条连线指定 `exit` / `entry` |
| 某页交叉特别多、跨线成了气泡 | 这一页太密：拆页或删减次要连线（写进 notes） |
| 节点文字放不下 | 缩短标题 / 副标题，或加大 `col_width` |

每轮只改一两类问题。审计 0 错误即可停；三轮仍不收敛就减线或拆页，不要硬调。

### Step 7 交付

给出 `.drawio` 和预览目录的路径，并如实说明：

- 审计结论：错误数、交叉总数、其中多少处有且仅有一道跨线。**“无跨线”的交叉是引擎的固有限制（共用主干的连线之间画不了跨线），要原样报出，不要说成全部都有跨线。**
- 图是未压缩 XML，可直接在 draw.io / diagrams.net 里打开编辑。
- 需要图片或 PDF 时导出：`python3 $SKILL/scripts/drawio.py export OUT.drawio --format png,pdf,svg`，每页一个文件，默认写到 `OUT-导出/`。选哪种格式见下面「已有 .drawio 文件」一节的表；**SVG 放进 Office 这类软件会丢文字，交给用户时要说明**。
- 提醒：在 draw.io 里手工调整连线的图层（置顶 / 置底）可能让部分跨线消失。

### 已有 .drawio 文件：审计或导出

```bash
python3 $SKILL/scripts/drawio.py verify FILE.drawio [--preview-dir DIR]        # 审计
python3 $SKILL/scripts/drawio.py export FILE.drawio --format png,jpg,pdf,svg   # 导出，每页一个文件
```

任何 .drawio 都可以，包括在 draw.io 里保存过的压缩格式。审计时没有同名规划文件就只检查引擎输出本身：说明压线、连线穿节点、共线重叠、跨线气泡、节点文字溢出。要预览图加 `--preview-dir`；复用上一次的渲染结果加 `--render-dir DIR`。

| 格式 | 特点 | 用在哪 |
|---|---|---|
| png / jpg | 位图，清晰度由 `--scale` 决定（默认 2 倍） | 聊天、文档插图 |
| pdf | 矢量图，文字可选中可搜索；每页一个文件，纸张大小等于图的大小 | 打印、正式文档 |
| svg | 引擎原生导出，在浏览器里与原图一致；**在不支持 `foreignObject` 的软件里会丢文字** | 网页、浏览器里查看 |

本程序不做“保留手工布局的增量修改”：要在已有图上改内容，改规格重新生成；在 draw.io 里拖动过的位置重新生成后会丢失。

## 文件一览

- `scripts/drawio.py`——命令行：`diagnose` / `all` / `build` / `render` / `verify` / `export` / `doctor` / `fetch-engine`
- `scripts/df_engine.py`（排版引擎）、`df_spec.py`（规格加载）、`df_render.py`（无头渲染）、`df_verify.py`（审计）
- `styles/default.yaml`——默认主题，复制后可改配色和图例文字
- `assets/viewer-static.min.js`——draw.io 官方查看器引擎（diagrams.net v30.2.5，Apache-2.0，许可证同目录）
- `references/spec.md`——规格格式全解
- `references/layout-rules.md`——分通道、定行号、连线的规则和反例
- `references/engine-notes.md`——draw.io 引擎的实测规则（标签定位、跨线、图层顺序）
- `references/troubleshooting.md`——环境、报错和每类审计问题的含义
- `examples/`——示例；`tests/run_tests.py`——自检（改过脚本后运行：`python3 $SKILL/tests/run_tests.py`）
