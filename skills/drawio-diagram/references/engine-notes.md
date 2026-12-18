# draw.io 引擎的实测规则

排版引擎的每条设计都对应下面一条 draw.io（diagrams.net）的行为。来源：读 v30.2.5 查看器源码 + 无头渲染后取真实几何逐像素比对。改引擎前先读这一页。

## 1. 连线说明的定位

- 说明的位置由 `mxGeometry x` 的相对值决定：`x = 2 × 弧长比例 − 1`。`0` 是路径中点，`-1` 是起点，`1` 是终点。引擎算出的锚点与规划值误差不超过 1px。
- 说明带白底（`labelBackgroundColor=#FFFFFF`），会遮住压在下面的线——所以“说明压线”在成品里就是真的看不见那段线，必须靠审计拦住。
- 说明的真实文本框要从 `st.text.node.querySelector('foreignObject div div')` 上量；外层 `<g>` 量出来是整个容器，不能用。
- 字宽按 Arial 字宽表估算，中文每字按一个字号计。估准了才能提前规划出不压线的位置；渲染机器的字体不同会出现“说明实际比规划的大”这类警告。

## 2. 走线

- `edgeStyle=orthogonalEdgeStyle` 加上 `<Array as="points">` 航点和 `exitX/exitY/entryX/entryY`（`Dx=Dy=0`），渲染出的折点与航点完全一致。
- 高节点（跨多行）上的相对坐标要写 7 位以上小数，4 位会因舍入多出 0.0x px 的微小拐点。
- 节点标签里的换行写成 `&#10;`；属性里的裸换行会被 XML 规范化成空格。
- 双向箭头是 `startArrow=block;startFill=1`。

## 3. 跨线（line jump）

默认样式 `jumpStyle=arc;jumpSize=12`。引擎规则（`mxGraphView.updateLineJumps` / `mxConnector.paintLine`）：

- 带 `jumpStyle` 的连线，会在它**遇见的每一条没有 `noJump=1` 的连线处**画跨线——不只是真正的交叉处：
  - 两条交叉的线都带 `jumpStyle` → 各画一道弧，叠成一个小气泡；
  - 别的线的拐角落在它的线段上（支线汇入共用主干）→ 在汇入处鼓出半个圆；
  - 多条线共线共用一段主干 → 只在其中一条上画弧，弧旁边还留着别的直线。
- 所以 draw.io 里“全选连线 → 跨线”的效果不能直接要。程序的做法是**每个交叉只让一条线跳**。
- **图层顺序是硬约束**：引擎检查一条线时，列表里只有排在它前面的线。跳的线必须写在被跳的线之后。输出分三层：不跳的 → 普通跳线（可被跨）→ 成组同步跳线（带 `noJump=1`，谁都跨不过它）。
- 离拐角太近画不下：交叉点到跳动线两端的距离都大于 `(jumpSize − 2) / 2 + 线宽` 才画，否则静默跳过。
- 共用主干或互相汇入的连线是一“组”，成员互为对方的汇入宿主。组内只有两种一致的赋值：全不跳，或全组同步跳。**组内成员之间的交叉画不了跨线**，这是密图交叉覆盖率的来源。
- `jumpSize` 引擎默认 6 太小；线距 20px、线宽 1.2–2.2 时 12 最清晰，14 偏笨重。样式取值 `arc | gap | sharp | line`。

## 4. 怎么取到“引擎实际画了什么”

无头渲染后在页面里遍历 `model.getRoot()` 的子单元格，读 `view.getState(cell)`：

| 要的东西 | 取法 |
|---|---|
| 节点框 | `st.x / y / width / height` |
| 连线折点 | `st.absolutePoints` |
| 说明锚点 | `st.absoluteOffset` |
| 实际画了跨线的位置 | `st.routedPoints` 里 `type === 1` 的点 |

- `routedPoints` 与 `absolutePoints` 在同一坐标系，直接比较，不要再做换算（平移量非 0 时实测仍精确吻合）。
- 端点锚带 1e-5 px 的噪声，比对前先把接近整数的点取整。
- 审计时屏幕坐标换算成图坐标：`(屏幕值 − 容器偏移 − translate × scale) / scale`。

## 5. 无头渲染的要点

- 查看器用法：`<div class="mxgraph" data-mxgraph='{"xml": …, "page": 索引, …}'>`，再调 `GraphViewer.createViewerForElement(container, 回调)`。**实例只经回调返回**，函数本身没有返回值。
- 页面要 `color-scheme: light`，并置 `mxLoadResources=false`、`mxLoadStylesheets=false` 等全局变量保持离线。启动时查看器会找一次 `math4/es5/startup.js`，报一条 `ERR_FILE_NOT_FOUND`，无害。
- `zoom: 1`、`auto-fit: false`，图不会被缩放。截图清晰度用设备的 `device_scale_factor` 控制（默认 2 倍）；实测 1、1.5、2、3 倍下审计结论完全一致，清晰度只影响预览图。
- **画布必须装得下整张图。** 画布比内容小时，查看器会把整张图按比例缩小（文字一起缩），文字排布随之略有变化，审计里出现真实的压线。所以渲染时先量内容的真实大小（用缩放比还原被缩小的尺寸），再在足够大的画布上重画。只要装得下，画布多大结果都一样（实测 6 种尺寸逐像素一致）。压缩格式的文件读不到页面宽高，这条规则就是为它准备的。
- Chromium 启动参数沿用验证过的组合：`--allow-file-access-from-files`、`--disable-web-security`（页面和引擎脚本都是 `file://` 加载）。
- draw.io 保存的文件每页是压缩的：`<diagram>` 正文 = `base64(raw deflate(encodeURIComponent(xml)))`，查看器用 `pako.inflateRaw` 解开。带 zlib 头的 deflate 它解不了。

## 6. 导出

打包的查看器里只有 SVG 导出（`Graph.prototype.getSvg`，draw.io 导出对话框背后的同一个函数）；没有 PNG 编码、PDF 生成、VSDX 的库。其余格式由浏览器产出。

- **png / jpg**：对引擎显示的页面截图，清晰度 = 设备缩放比（`--scale`）。
- **pdf**：浏览器打印。这个版本的打印接口没有裁剪参数，所以把纸张大小设成截图区域（从页面原点量起）。结果是矢量图，文字是真文字（实测没有位图），文字位置与屏幕显示相差不到 2px。打印会先把页面切到打印媒体再切回来，所以排在截图之后。
- **svg**：`graph.getSvg(背景色, 缩放, 边距)`。传背景色时在最底层垫一块同色矩形。每个文字是一个 `<switch>`：支持 `foreignObject` 的软件显示 HTML 文本框，否则显示备用的 `<text>`。**备用文字被引擎故意截断**——多行只留第一行再加省略号，CJK 文字按两倍宽度计——所以它只是兜底，不是等价替代。文件末尾另有一个提示块，只在软件不支持 `foreignObject` 时显示一行 “Text is not SVG - cannot display”。
- 导出的 SVG 默认带 `light-dark()` 颜色，跟随嵌入页面的深浅主题。导出时临时关掉 `mxUtils.lightDarkColorSupported`（导出对话框“浅色”主题用的是同一个开关），得到固定的浅色外观。
- `getSvg()` 会动页面上的图，所以写文件的顺序固定为 png → jpg → pdf → svg。实测同时导出四种格式时，png 与单独渲染时字节一致。

## 7. 踩过的坑

- `df_engine.py` 里模块级的 `G` 是布线网格步长（10px），到处都在用。曾经加边状态常量写成 `O, J, G = 0, 1, 2` 把它覆盖成 2：网格变成 2px，布线慢 25 倍、端口偏离网格、说明全部压线。文件末尾有 `assert G == 10` 自检；新常量不要用这个名字。
- 排版会就地改写连线对象（折点、说明位置、是否跳线）。程序保证每次排版从干净状态开始，所以同一份规格重复构建结果一致；改引擎时不要在 `build_page` 之外的地方给连线对象赋值。
- 背景色带、图例、标题这些装饰单元格的 id 以 `_` 开头，和节点 / 连线的 id 不会冲突，审计靠这个前缀把它们排除。
