# 常用转换速查

供 skill 编排时快速参考。完整支持矩阵、用法、依赖、扩展指南见能力 project：
`projects/doc-converter/README.md`、`projects/doc-converter/docs/converter-guide.md`。

## 支持的转换

| 转换 | 命令示例 | 提取模式 |
|------|---------|---------|
| Mermaid -> PNG/SVG | `convert x.md -t png` | 从 MD 提取 mermaid 块: `--extract mermaid` |
| Markdown -> PDF | `convert x.md -t pdf` | 全量；Mermaid 需 [render] 嵌入 |
| Markdown -> HTML | `convert x.md -t html` | 全量，含样式/Mermaid/代码高亮 |
| Markdown -> Word | `convert x.md -t docx` | 全量 |
| Word -> Markdown | `convert x.docx -t md` | 全量，图片提取到 `_assets/<文件名>/` |
| Markdown -> Excel | `convert x.md -t xlsx` | 提取表格: `--extract table` |
| Markdown -> 纯文本 | `convert x.md -t txt` | 全量，去标记保留段落结构 |
| Markdown -> JSON | `convert x.md -t json` | `--extract outline/links/images/code` |
| HTML -> PDF | `convert x.html -t pdf` | 全量 |
| CSV/TSV -> Excel | `convert x.csv -t xlsx` | 全量 |
| Excel -> CSV | `convert x.xlsx -t csv` | 全量 |
| JSON/YAML -> Excel | `convert x.json -t xlsx` | 自动扁平化嵌套 |
| JSON/YAML -> CSV | `convert x.json -t csv` | 自动扁平化嵌套 |
| PDF -> Word | `convert x.pdf -t docx` | 全量，保留排版和表格 |
| PDF -> PNG/JPEG | `convert x.pdf -t png --options page=1` | 按页输出：`page=1` 或 `pages=1,3-5`；不给 = 全部页 |
| 代码 -> 高亮HTML | `convert x.py -t html` | 全量，Pygments 语法高亮 |
| 代码 -> 高亮图片 | `convert x.py -t png` | 全量 |

## 常见场景

```bash
# MD 含 Mermaid 转 PDF
doc-converter convert doc.md -t pdf -o doc.pdf

# 从 MD 提取 Mermaid 转图片
doc-converter convert doc.md -t png --extract mermaid -o diagram.png

# JSON 转 Excel
doc-converter convert data.json -t xlsx -o data.xlsx

# 从 MD 提取结构化数据 / 纯文本
doc-converter convert doc.md -t json --extract outline -o outline.json
doc-converter convert doc.md -t txt -o doc.txt

# Word 转 Markdown（图片提取）
doc-converter convert 手册.docx -t md -o 手册.md
# 自定义图片目录
doc-converter convert 手册.docx -t md -o 手册.md --options media_dir=assets/img

# PDF 转图片（页码从 1 起；不给页码 = 全部页，每页一个文件 <主名>_<页码>.<扩展名>）
doc-converter convert 报销单.pdf -t png -o 报销单_p1.png --options page=1
doc-converter convert 报销单.pdf -t jpg --options pages=1-3 --options dpi=300
```

## 额外选项（--options k=v）

```bash
--options landscape=true        # PDF 横向
--options theme=dark            # Mermaid 主题
--options encoding=gbk          # CSV 编码
--options media_dir=assets/img  # Word->MD 图片目录
--options cover=true            # md->Word：首个 H1 转封面页（垂直居中）
--options toc=true              # md->Word：生成目录页（Word 原生 TOC 域）
--options toc_title=目录        # md->Word：目录标题
--options toc_depth=3           # md->Word：目录收录级别（1-6）
--options toc_page_break=true   # md->Word：目录后分页（默认 true）
--options h1_page_break=true    # md->Word：H1 段前分页写入 Heading 1 样式（cover=true 时默认开启）
--options heading_numbering=true  # md->Word：标题自动编号 1./1.1./1.1.1.（写入样式，增删自动重排）
--options mermaid_js=/path/to/mermaid.min.js  # md->Word/PDF：本地 Mermaid JS（默认自动发现 skill 的 assets/mermaid.min.js；也可 export MERMAID_JS_PATH）
--options page=1               # PDF→图片：只转这一页（从 1 起；给了 page 时忽略 pages）
--options pages=1,3,5-7        # PDF→图片：转指定页（默认全部页）
--options dpi=300              # PDF→图片：分辨率（默认 200，范围 1-1000）
--options quality=85           # PDF→图片：JPEG 质量 1-95（默认 90；PNG 忽略）
```

## 依赖自检

```bash
doc-converter doctor          # 核心依赖 + 可选 extras + 运行时大件
doc-converter install-deps    # 装 chromium（装 [render] 后）
```

核心转换无需重依赖。PDF→图片 属核心依赖（PDFium 渲染），不需要 chromium/poppler。按需装 extras：
```bash
pip install 'doc-converter[typst]'    # md→pdf 主路径（pandoc3+typst，原生中文/表格/代码高亮）
pip install 'doc-converter[render]'   # PDF/截图渲染、mermaid 嵌入、代码→图片
pip install 'doc-converter[pdf]'      # PDF→Word
```
md→pdf 引擎链自动回退：pandoc3+typst → 系统 pandoc+xelatex → playwright。
mermaid 图嵌入需 `[render]`；未装时 mermaid 优雅回退为代码块，不阻断转换。
