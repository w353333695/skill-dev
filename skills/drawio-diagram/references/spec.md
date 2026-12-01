# 规格格式（YAML / JSON）

规格只描述「有什么、在哪条通道第几行、谁连谁」，不含任何坐标。字段写错时程序会报出位置，例如
`pages[2]（CICD）nodes[5]：lane 'core' 没有定义（可用：source、access、biz）`。

## 1. 文档结构

**单页**：通道、节点、连线直接写在顶层，整个文件就是一个标签页。

```yaml
name: web-order                    # 标签页名；不写则用文件名
title: 订单系统：组件调用关系与数据流   # 图上方的大标题；不写则同 name
subtitle: 依据：接口文档 v2           # 可选
lanes: [...]
nodes: [...]
edges: [...]
notes: [...]                       # 可选：图底部的说明
options: {...}                     # 可选
```

**多页**：`pages` 下每一项是一页，一个文件出一个多标签页的 .drawio。

```yaml
theme: theme.yaml                  # 可选：主题文件（路径相对本文件）或内联映射
options: {gutter: 260}             # 可选：对所有页生效的默认选项
pages:
  - name: 模块分解
    title: ...
    lanes: [...]
    nodes: [...]
    edges: [...]
    notes: [...]
    options: {order: auto}         # 可选：本页覆盖文档级选项
  - name: 下单链路
    ...
```

顶层不能同时出现 `pages` 和 `nodes`。`.json` 文件按同样的结构写。

## 2. 最小示例

```yaml
lanes:
  - {id: client, title: 调用端}
  - {id: svc,    title: 业务服务}
nodes:
  - {id: web,   lane: client, row: 0, kind: source, title: Web 前端}
  - {id: order, lane: svc,    row: 0, kind: biz,    title: 订单服务}
edges:
  - {from: web, to: order, label: 下单请求, type: http}
```

列表项既可以用 `{...}` 写成一行，也可以展开成多行。值里有冒号加空格、`#`、行首特殊符号时给整个值加引号。

## 3. 通道 lanes

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 标识，节点用 `lane: id` 引用 |
| `title` | 否 | 通道标题，显示在列的上方 |
| `kind` | 否 | 取某个节点类型，通道底色用主题里该类型的浅色 |
| `fill` | 否 | 直接指定通道底色（`#RRGGBB`），优先于 `kind` |

通道在列表里的位置就是它在图上从左到右的顺序。至少要有一条。声明了但没有节点的通道不会显示（会有一条提示）。

## 4. 节点 nodes

| 字段 | 默认 | 说明 |
|---|---|---|
| `id` | 必填 | 唯一标识。不能是 `0`、`1`，不能以 `_` 开头 |
| `lane` | 必填 | 所在通道的 id；也接受 0 起的位置序号 |
| `row` | 自动 | 从 0 起的行号。不写则从上往下找第一段够长的空行（已写明 `row` 的节点优先），按书写顺序依次分配 |
| `span` | `1` | 占几行。大于 1 时节点变高，盖住 `row` 到 `row+span-1` |
| `title` | `id` | 节点名（加粗） |
| `sub` | 空 | 副标题（小字），可多行 |
| `kind` | `biz` | 节点类型，决定底色 / 边框色和图例。取值见主题 |
| `fill` / `stroke` | 主题值 | 单独指定这个节点的底色 / 边框色 |
| `pin` | `false` | 自动排序时不动这个节点 |

同一个通道里节点占用的行不能重叠（算上 `span`）。一行的节点端口太多时，这一行会自动变高，不需要为了放端口去加 `span`；`span` 是为了让一个枢纽节点正对着多行调用方。

## 5. 连线 edges

| 字段 | 默认 | 说明 |
|---|---|---|
| `from` / `to` | 必填 | 两端节点 id（也可写 `src` / `dst` 或 `source` / `target`） |
| `label` | 空 | 连线说明。多行用 `|` 块写法 |
| `type` | `rpc` | 连线类型，决定颜色 / 线宽 / 虚线和图例。取值见主题（也可写 `kind`） |
| `id` | 自动 `e1`、`e2`… | 自定义 id 时不能与节点 id 重名 |
| `both` | `false` | 双向箭头，用于方向相反的一对调用 |
| `exit` / `entry` | 自动 | 强制出入方向：`e` 右、`w` 左、`n` 上、`s` 下。一般不用写 |
| `zone` | `auto` | 说明偏向哪一端：`src` 靠起点、`dst` 靠终点 |
| `order` | `0` | 走线先后，小的先走。用于个别连线抢道时 |

没有 `label` 的连线不参与说明避让，但会计入交叉。不支持自环。

## 6. 选项 options

文档级 `options` 对所有页生效，页级 `options` 覆盖它；命令行参数优先于两者。

| 选项 | 默认 | 说明 |
|---|---|---|
| `gutter` | `240` | 通道之间的水平间距（px）。说明放不下时可加大 |
| `col_width` | `210` | 节点宽度（px） |
| `row_height` | `50` | 单行节点的高度（px） |
| `row_gap` | `60` | 行与行之间的间距（px） |
| `order` | `keep` | `auto`：自动微调单行节点的行序以减少交叉，只在真实排版更好时才采用 |
| `jump` | `arc` | 跨线样式：`arc`（弧）、`gap`（断口）、`sharp`（折角）、`none`（不加） |
| `jump_size` | `12` | 跨线弧的大小（px）。12 最清晰；引擎自己的默认值 6 太小，14 偏笨重 |
| `jump_all` | `false` | 每条连线都加跨线。会出现气泡和鼓包，仅用于对比效果 |

多页文档里，`jump` / `jump_size` / `jump_all` 整份文件共用一个值，只能写在文档级 `options` 或命令行；单页文档直接写在顶层 `options`。

## 7. 主题 theme

主题决定节点类型、连线类型和图例文字。默认主题见 `styles/default.yaml`，要改就复制一份，在规格里用 `theme:` 指向它（路径相对规格文件），或者直接内联：

```yaml
theme:
  kinds:
    svc:   {fill: '#DAE8FC', stroke: '#6C8EBF', legend: 微服务}
    store: {fill: '#FFF2CC', stroke: '#D6B656', legend: 存储}
  edge_types:
    call:  {color: '#595959', width: 1.2, dashed: false, legend: 同步调用}
    event: {color: '#B85450', width: 1.3, dashed: true,  legend: 异步事件}
```

- 写了 `kinds` 或 `edge_types` 就整体替换默认值；没写的部分沿用默认主题。
- 书写顺序就是图例顺序；`legend` 写成空字符串则不进图例。
- 节点的 `kind`、连线的 `type` 不在主题里时，按默认类型绘制并给出提示。
- 完整例子：`examples/easyops/theme.yaml`。

## 8. 常见写错的地方

| 现象 | 原因 |
|---|---|
| `重复的键 'nodes'（第 3 行）` | 同一层级写了两遍同名键，后一段会悄悄覆盖前一段，程序直接报错 |
| `YAML 语法错误 … mapping values are not allowed` | 没加引号的值里有冒号，如 `label: 地址: 端口`，给整个值加引号 |
| `… 缩进不能用 Tab` | 用空格缩进 |
| `字段 id 的值被 YAML 当成了布尔值` | `yes` / `no` / `on` / `off` 这类词必须加引号 |
| `无法识别的字段 / 选项` | 字段名拼错；报错里列出了可用的名字 |
| `节点 … 重叠` | 同一通道里两个节点占了同一行，检查 `row` / `span` |
| 多行说明写在 `{...}` 里 | 块写法 `|-` 不能放在花括号内，把这一项展开成多行 |
