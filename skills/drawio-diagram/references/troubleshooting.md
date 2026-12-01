# 环境、报错与排错

## 1. 环境自检

```bash
python3 $SKILL/scripts/drawio.py doctor
```

| 检查项 | 缺失时怎么办 |
|---|---|
| Python 3.8+ | 升级 Python |
| PyYAML | `pip install pyyaml`。没有它读不了 YAML 规格（JSON 规格不受影响） |
| Playwright | `pip install playwright`。只用来驱动浏览器，**不需要**再执行 `playwright install` 下载它自带的浏览器 |
| 查看器引擎 | `python3 $SKILL/scripts/drawio.py fetch-engine`。需要 npm：从 npm 源下载 `@file-viewer/assets-drawing`，只取出里面的 `viewer-static.min.js`，并核对指纹。没有 npm 时，从别的机器把这一个文件拷到 `$SKILL/assets/` 或 `~/.cache/drawio-diagram/` |
| Chromium | 程序先试 Playwright 自带的，再依次找本机已装的 Chromium / Chrome / Edge。都找不到时安装 Chromium，或用环境变量指定一个可执行文件 |
| 中文字体 | 没有中文字体时渲染出来是方框、字宽失真，审计结果不可信。Debian / Ubuntu：`apt install fonts-noto-cjk` |

环境变量（都可省略）：

| 变量 | 作用 |
|---|---|
| `DRAWIO_CHROMIUM` 或 `PLAYWRIGHT_CHROMIUM` | 浏览器可执行文件的路径 |
| `DRAWIO_VIEWER_JS` | 查看器引擎文件的路径 |

查看器引擎的查找顺序：环境变量 → `$SKILL/assets/` → `~/.cache/drawio-diagram/` → 用 npm 下载到缓存目录。
引擎文件带指纹校验，下载到的文件与验证过的版本不一致会被拒绝，避免用到被改动或不完整的文件。

渲染环境补不齐时：规格照样能变成 .drawio 文件（未压缩 XML，draw.io 能直接打开），只是审计被跳过，命令以退出码 `3` 结束。交付时必须说明“未经真实引擎审计”。

## 2. 退出码

| 码 | 含义 | 下一步 |
|---|---|---|
| `0` | 通过 | 交付 |
| `1` | 审计发现错误 | 按输出里的连线 id 改规格，重跑 |
| `2` | 规格或参数写错 | 报错里带位置和可用取值，照着改 |
| `3` | 渲染环境不可用，没法审计 | 见上一节；或先交付并说明 |

## 3. 命令速查

| 命令 | 用途 | 耗时 |
|---|---|---|
| `diagnose SPEC` | 只排版，不写文件。给出说明文字问题和跨线分配 | 每页几秒 |
| `all SPEC -o OUT.drawio` | 排版 + 出文件 + 渲染 + 审计，一步到位 | 每页约 10 秒 |
| `build SPEC -o OUT.drawio` | 只排版出文件（会打印说明文字问题） | 每页约 5 秒 |
| `render FILE.drawio -o DIR` | 渲染已有 .drawio：预览图 + `geometry.json` | 每页约 5 秒 |
| `verify FILE.drawio` | 渲染并审计已有 .drawio（不必是本程序生成的） | 每页约 5 秒 |
| `doctor` | 环境自检 | 几秒 |
| `fetch-engine` | 下载查看器引擎 | 看网络 |

`diagnose` / `build` / `render` / `verify` / `all` 都支持 `--json`，输出一份可解析的 JSON。
`--pages` 接受 `0,2` 这样的序号或标签页名；`--tiles 2x2` 让预览图额外输出四分块放大图。

## 4. 看懂输出

### 排版阶段（`diagnose` / `all` 的前半段）

```
第 1 页「CMDB」：27 节点 / 39 连线（39 条带说明），2990 x 1340 px
   跨线：交叉 46 处，46 处有且仅有一道跨线，0 处无跨线；跳动的连线 14/39，noJump 7 条
   ✗ 连线 e10（order → pay）「创建支付单 / 支付结果回调」：label covers 2 other line(s)
        ↳ 有其他连线穿过说明所在的位置：把两端节点错开一行，或减少同一通道里的连线
排版结论：6 页，说明文字问题 1 处
```

- 「说明文字问题」是排版程序自己预估的，秒级得出，用来快速迭代。它报出的问题在渲染审计里几乎必然出现；它没报出的问题审计里偶尔会有，所以两者都要看。
- 「跳动的连线 14/39」：39 条连线里有 14 条负责跳。`noJump` 的连线是成组同步跳的，别的线跨不过它们。
- 「有 N 处跨线离拐角较近」只是拥挤程度的提示，是否画得出来以审计为准。
- 「自动排序：挪动了 N 个节点」或「没有让排版更好，已保留规格里的行序」：只在 `order: auto` 时出现。

### 审计阶段（`all` 的后半段 / `verify`）

错误（必须改成 0）：

| 代号 | 含义 | 改法 |
|---|---|---|
| `label/edge` | 连线说明被别的连线穿过 | 两端节点错开一行；减少同一通道的连线 |
| `label/label` | 两条连线的说明重叠 | 挪动其中一端的节点；缩短说明 |
| `label/node` | 连线说明压到节点 | 加大 `gutter`；缩短说明 |
| `label/own-edge` | 说明盖住了自己这条线的拐角 | 缩短说明；用 `exit` / `entry` 改走线方向 |
| `edge/node` | 连线穿过节点 | 调整节点行号；给这条连线指定 `exit` / `entry` |
| `edge/edge-collinear` | 两条不相关的连线有一段重合 | 调整行号让它们分开 |
| `jump/double` | 一个交叉处画了两道跨线（叠成气泡） | 这一页太密，改布线让两条线不在这里相交 |
| `jump/unplanned` | 出现了规划之外的跨线 | 通常是在 draw.io 里手工调过连线图层。重新生成 |
| `drift/label`、`drift/edge`、`missing/*` | 引擎画出来的与规划不一致 | 缩短说明或换位置；连续出现说明规格过密 |
| `render/failed` | 这一页查看器加载不出来 | 文件损坏或格式不支持，在 draw.io 里重新保存一次。其余页照常审计 |

警告（不阻塞交付，但要判断）：

| 代号 | 含义 |
|---|---|
| `label/size` | 实际字宽比估计的大（渲染字体不同）。紧挨别的元素时要留意 |
| `node/text-overflow` | 节点文字放不下。缩短标题 / 副标题或加大 `col_width` |
| `audit/skipped` | 连线超过 600 条，跳过了两两相交检查 |

「N 处无跨线」不是错误：多条连线共用主干时，它们之间的交叉引擎画不了跨线。如实报给用户，不要当成已解决。

## 5. 常见情况

**规格报错，看不懂位置。** 报错形如 `pages[2]（CICD）nodes[5]：…`：`pages` 下第 3 页（括号里是页名）的 `nodes` 下第 6 项，序号从 0 起。单页文档显示为 `顶层`。

**同一份规格，换个机器审计结果不同。** 多半是中文字体：用 `doctor` 看「中文字体」一行。

**图很大，担心预览图被截断。** 不用担心：内容比初始画布大时程序会换更大的画布重新渲染；单边超过 8000px 时自动降低截图清晰度，保证截图单边不超过 16000px。实测 9650px 高的页面截图完整（清晰度降到 1.66 倍），审计结论不变。预览图太大打不开就加 `--tiles 2x2` 看分块。

**想在 draw.io 里手工改过之后再审计。** 可以：`verify FILE.drawio`。没有同名 `.plan.json` 时只检查引擎输出本身，装饰元素（色带、标题、图例）按 id 前缀识别。draw.io 保存后是压缩格式，引擎会自行解压，实测渲染结果与未压缩时逐像素一致，审计照常工作。

**在 draw.io 里调了连线的图层（置顶 / 置底）。** 跨线依赖连线在文件里的先后顺序，调过之后部分跨线会消失或冒出计划外的跨线。要保留跨线效果就改规格重新生成，不要在 draw.io 里调图层。

**要改已有图的个别节点。** 改 YAML 规格再重新生成。本程序不做“保留手工布局的增量修改”，在 draw.io 里拖动过的位置重新生成后会丢失。

**审计三轮还是不干净。** 说明这一页超出了能排好的密度。删减次要连线（写进 `notes` 注明未画出）或拆成两页，比继续调行号有效。

## 6. 改过脚本之后

```bash
python3 $SKILL/tests/run_tests.py          # 全部检查，约 3 分钟
python3 $SKILL/tests/run_tests.py --fast   # 不渲染，约 1 分半
python3 $SKILL/tests/run_tests.py --only regression,verify
```

| 检查项 | 验证什么 |
|---|---|
| `engine` | 查看器引擎的指纹；`styles/default.yaml` 与引擎内置主题一致 |
| `docs` | `SKILL.md` 的头部信息合法；文档里点名的文件都真实存在 |
| `spec` | 规格加载：接受各种简写，报错文案带位置 |
| `cli` | 命令行的退出码和 `--json` 输出 |
| `verify` | 审计规则本身：用手工构造的几何逐条验证每个错误代号 |
| `examples` | 三个示例页排版没有说明问题 |
| `reorder` | 自动排序不会把图改坏，且结果确定 |
| `repeat` | 同一份规格构建两次，文件完全一致 |
| `regression` | `examples/easyops/` 的六页规格逐单元格重现 `expected.drawio` |
| `render` | 真实引擎：示例、六页图集、无规划的外部文件、draw.io 压缩格式的文件都通过审计；损坏的页单独报错 |

`regression` 是最重要的一项：`expected.drawio` 是已交付给用户的定稿，任何引擎改动都不能让它变化（装饰单元格的 id 前缀除外）。改了引擎之后这一项失败，先确认是预期的行为变化，再决定是回退还是连同 `expected.drawio` 一起更新。
