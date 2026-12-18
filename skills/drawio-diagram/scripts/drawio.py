#!/usr/bin/env python3
"""Command line of the drawio-diagram skill.

  build        SPEC.yaml -o OUT.drawio    spec -> .drawio (+ <stem>.plan.json); prints label problems
  diagnose     SPEC.yaml                  the same, without writing anything (seconds, no rendering)
  render       FILE.drawio -o DIR         real diagrams.net engine: PNG previews + geometry.json
  export       FILE.drawio [--format ...]   png / jpg / pdf / svg, one file per page (default: png)
  verify       FILE.drawio                render (unless geometry exists) + audit of the real geometry
  all          SPEC.yaml -o OUT.drawio    build + render + audit in one go
  doctor                                  what is installed, what is missing
  fetch-engine                             download the diagrams.net viewer engine

Exit code: 0 passed | 1 the audit found errors | 2 the spec or the arguments are wrong | 3 could not verify
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import df_engine as E  # noqa: E402
import df_render as R  # noqa: E402
import df_spec as S  # noqa: E402
import df_verify as V  # noqa: E402

LABEL_HINTS = (
    ("no room for label", "这条连线没有属于自己的足够长的线段：缩短说明，或挪动节点让它成为一条直连的水平线"),
    ("label covers", "有其他连线穿过说明所在的位置：把两端节点错开一行，或减少同一通道里的连线"),
    ("label overlaps another label", "两条连线的说明抢同一处：把其中一端的节点挪一行，或缩短说明"),
    ("label overlaps a node", "说明伸进了节点：加大通道间距（gutter），或缩短说明"),
    ("label covers its own corner", "说明盖住了自己的拐角：缩短说明，或用 exit / entry 改走线方向"),
)


def say(msg=""):
    print(msg, flush=True)


def note(msg):
    print(msg, file=sys.stderr, flush=True)


def emit(args, payload):
    """With --json print only the payload (the caller must print nothing else before)."""
    if args.json:
        say(json.dumps(payload, ensure_ascii=False))


def hint_for(problem: str) -> str:
    for start, hint in LABEL_HINTS:
        if problem.startswith(start):
            return hint
    return ""


def display_width(text: str) -> int:
    """Width on a terminal: CJK characters take two cells."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


# --------------------------------------------------------------------------- spec handling
def spec_options(ap):
    ap.add_argument("--theme", help="主题文件（覆盖规格里的 theme）")
    ap.add_argument("--jump", choices=E.JUMP_STYLES + ("none",), help="跨线样式，默认 arc")
    ap.add_argument("--jump-size", type=float, help="跨线弧的大小（px），默认 12")
    ap.add_argument("--jump-all", action="store_true", default=None,
                    help="每条连线都加跨线（draw.io 里全选连线加跨线的原始效果，会出现气泡和鼓包，不推荐）")
    ap.add_argument("--order", choices=S.ORDER_MODES, help="auto = 自动微调节点的行序以减少交叉（默认 keep：按规格里的 row 原样排）")
    ap.add_argument("--json", action="store_true", help="只输出一份 JSON（给程序读）")
    ap.add_argument("--quiet", action="store_true", help="不显示进度")


def load_spec(args) -> dict:
    return S.load_document(args.spec, theme_path=args.theme, jump=args.jump, jump_size=args.jump_size,
                           jump_all=getattr(args, "jump_all", None), order=args.order)


def run_build(doc: dict, write: bool, quiet: bool = False):
    opts = doc["options"]

    def progress(idx, page):
        if not quiet:
            note("   排版中：%d/%d 页「%s」（%d 节点 / %d 连线）…"
                 % (idx + 1, len(doc["pages"]), page.name, len(page.nodes), len(page.edges)))
    return E.build_document(doc["pages"], jump=opts["jump"], jump_size=opts["jump_size"], jump_all=opts["jump_all"],
                            write=write, progress=progress)


def problem_count(res: dict) -> int:
    return sum(len(it["problems"]) for st in res["stats"] for it in st["label_issues"]) + \
        sum(len(st["unrouted"]) for st in res["stats"])


def describe_build(res: dict, jump: str):
    for st in res["stats"]:
        say("第 %d 页「%s」：%d 节点 / %d 连线（%d 条带说明），%d x %d px"
            % (st["index"] + 1, st["name"], st["nodes"], st["edges"], st["labels"], st["width"], st["height"]))
        j = st["jumps"]
        if jump != "none":
            say("   跨线：交叉 %d 处，%d 处有且仅有一道跨线，%d 处无跨线；跳动的连线 %s，noJump %d 条"
                % (j["crossings"], j["jumped"], j["plain"], j["jumping"], j["noJump"]))
            if j["cramped"]:
                say("   有 %d 处跨线离拐角较近，略显拥挤（是否画得出来以渲染审计为准）" % j["cramped"])
        if st["reordered"]:
            say("   自动排序：挪动了 %d 个节点" % st["reordered"])
        if st.get("order_note"):
            say("   自动排序：%s" % st["order_note"])
        for w in st["text_warnings"]:
            say("   ！%s" % w)
        for it in st["label_issues"]:
            for p in it["problems"]:
                say("   ✗ 连线 %s（%s → %s）「%s」：%s"
                    % (it["id"], it["src"], it["dst"], it["label"].replace("\n", " / "), p))
                if hint_for(p):
                    say("        ↳ %s" % hint_for(p))
        if st["unrouted"]:
            say("   ✗ 走不通的连线（被节点围死）：%s" % "、".join(st["unrouted"]))
    n = problem_count(res)
    say("排版结论：%d 页，说明文字问题 %d 处%s"
        % (len(res["stats"]), n, "" if n else "（规划层面干净，以随后的渲染审计为准）"))


def write_build(res: dict, out: str, plan_path: str = None) -> str:
    out = os.path.abspath(out)
    folder = os.path.dirname(out)
    if folder:
        os.makedirs(folder, exist_ok=True)
    plan_path = os.path.abspath(plan_path or os.path.splitext(out)[0] + ".plan.json")
    with open(out, "w", encoding="utf-8") as f:
        f.write(res["xml"])
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(res["plan"], f, ensure_ascii=False)
    return plan_path


def print_audit(rep: dict, show: int = 30):
    for p in rep["pages"]:
        say("\n".join(V.format_page(p, show)))
    say("审计结论：%d 错误，%d 警告；交叉 %d 处，其中 %d 处有且仅有一道跨线"
        % (rep["errors"], rep["warnings"], rep["crossings"], rep["with_jump"]))


def pick_pages(data: dict, pages: str):
    names = [data[k]["name"] for k in sorted(data, key=lambda k: int(k))]
    want = R.select_pages(pages, names)
    return {k: v for k, v in data.items() if int(k) in want}


# --------------------------------------------------------------------------- commands
def cmd_build(args):
    doc = load_spec(args)
    res = run_build(doc, write=True, quiet=args.quiet)
    plan_path = write_build(res, args.out, args.plan)
    emit(args, {"out": os.path.abspath(args.out), "plan": plan_path, "options": doc["options"],
                "warnings": doc["warnings"], "pages": res["stats"]})
    if args.json:
        return 0
    for w in doc["warnings"]:
        say("提示 %s" % w)
    describe_build(res, doc["options"]["jump"])
    say("已写出：%s（%d 页）" % (os.path.abspath(args.out), len(res["stats"])))
    say("规划文件：%s" % plan_path)
    return 0


def cmd_diagnose(args):
    doc = load_spec(args)
    res = run_build(doc, write=False, quiet=True)
    emit(args, {"options": doc["options"], "warnings": doc["warnings"], "pages": res["stats"]})
    if args.json:
        return 0
    for w in doc["warnings"]:
        say("提示 %s" % w)
    describe_build(res, doc["options"]["jump"])
    return 0


def cmd_render(args):
    t0 = time.time()
    res = R.render(args.file, out_dir=args.out, scale=args.scale, pages=args.pages, tiles=args.tiles)
    emit(args, {"out": os.path.abspath(args.out), "engine": res["engine"], "chromium": res["chromium"],
                "pages": {k: {"name": p["name"], "png": p["png"], "tiles": p["tiles"], "errors": p["errors"]}
                          for k, p in res["pages"].items()}})
    if args.json:
        return 0
    for k in sorted(res["pages"], key=int):
        p = res["pages"][k]
        say("第 %d 页「%s」-> %s%s" % (int(k) + 1, p["name"], p["png"],
                                   "（分块 %d 张）" % len(p["tiles"]) if p["tiles"] else ""))
    say("已写出 %d 页到 %s（%.1f 秒）" % (len(res["pages"]), os.path.abspath(args.out), time.time() - t0))
    return 0


def cmd_export(args):
    t0 = time.time()
    res = R.export(args.file, out_dir=args.out, formats=args.format, scale=args.scale, pages=args.pages,
                   quality=args.quality)
    failed = [k for k, p in res["pages"].items() if p.get("error")]
    emit(args, {"out": res["out"], "formats": res["formats"], "pages": res["pages"]})
    if args.json:
        return 1 if failed else 0
    for k in sorted(res["pages"], key=int):
        p = res["pages"][k]
        if p.get("error"):
            say("第 %d 页「%s」-> 导出失败：%s" % (int(k) + 1, p["name"], p["error"]))
        else:
            say("第 %d 页「%s」-> %s" % (int(k) + 1, p["name"], "  ".join(p["files"].values())))
    say("已导出 %d 页（%s）到 %s（%.0f 秒）%s"
        % (len(res["pages"]) - len(failed), " / ".join(res["formats"]), res["out"], time.time() - t0,
           "" if not failed else "；%d 页失败" % len(failed)))
    return 1 if failed else 0


def cmd_verify(args):
    plan, plan_path = None, args.plan
    if plan_path is None:
        guess = os.path.splitext(args.file)[0] + ".plan.json"
        plan_path = guess if os.path.isfile(guess) else None
    if plan_path:
        if not os.path.isfile(plan_path):
            raise ValueError("找不到规划文件：%s" % plan_path)
        with open(plan_path, encoding="utf-8") as f:
            plan = json.load(f)
    if args.render_dir:
        data = pick_pages(R.load_geometry(args.render_dir), args.pages)
        how = "复用 %s 里的渲染结果" % os.path.abspath(args.render_dir)
    else:
        res = R.render(args.file, out_dir=args.preview_dir, scale=args.scale, pages=args.pages, tiles=args.tiles,
                       formats=("png",) if args.preview_dir else ())
        data, how = res["pages"], "已用真实引擎渲染（%s）" % res["engine"]
    rep = V.audit(data, plan)
    emit(args, {"file": os.path.abspath(args.file), "plan": plan_path, "audit": rep})
    if args.json:
        return 1 if rep["errors"] else 0
    say("%s；%s" % (os.path.abspath(args.file), how))
    say("规划文件：%s" % (plan_path or "无（只检查了引擎输出本身）"))
    print_audit(rep)
    return 1 if rep["errors"] else 0


def cmd_all(args):
    t0 = time.time()
    doc = load_spec(args)
    res = run_build(doc, write=True, quiet=args.quiet)
    out = os.path.abspath(args.out)
    plan_path = write_build(res, out, args.plan)
    preview = args.preview_dir or os.path.splitext(out)[0] + "-预览"
    if args.no_render:
        emit(args, {"out": out, "plan": plan_path, "options": doc["options"], "warnings": doc["warnings"],
                    "pages": res["stats"], "audit": None})
        if args.json:
            return 0
        for w in doc["warnings"]:
            say("提示 %s" % w)
        describe_build(res, doc["options"]["jump"])
        say("已写出：%s（%d 页）" % (out, len(res["stats"])))
        say("已按 --no-render 跳过渲染审计：文件可以打开，但没有经过真实引擎的检查")
        return 0
    if not args.quiet:
        note("   渲染中（真实 draw.io 引擎，约 5 秒/页）…")
    rendered = R.render(out, out_dir=preview, scale=args.scale, pages=args.pages, tiles=args.tiles)
    rep = V.audit(rendered["pages"], res["plan"])
    emit(args, {"out": out, "plan": plan_path, "preview_dir": os.path.abspath(preview), "options": doc["options"],
                "warnings": doc["warnings"], "pages": res["stats"], "audit": rep})
    if args.json:
        return 1 if rep["errors"] else 0
    for w in doc["warnings"]:
        say("提示 %s" % w)
    describe_build(res, doc["options"]["jump"])
    say("已写出：%s（%d 页）" % (out, len(res["stats"])))
    say("预览图：%s" % os.path.abspath(preview))
    print_audit(rep)
    say("用时 %.0f 秒" % (time.time() - t0))
    return 1 if rep["errors"] else 0


def cmd_fetch_engine(args):
    info = R.fetch_engine(args.dest, args.version)
    say("已下载 draw.io 查看器引擎 %s@%s：%s（%.1f MB，sha256 %s…）"
        % (R.ENGINE_PACKAGE, args.version, info["path"], info["size"] / 1e6, info["sha256"][:16]))
    return 0


def cmd_doctor(args):
    ok, rows = True, []

    def row(name, value, good=True):
        nonlocal ok
        rows.append((name, value))
        ok = ok and good

    row("Python", platform.python_version() + ("" if sys.version_info >= (3, 8) else "（建议 3.8+）"), sys.version_info >= (3, 8))
    try:
        import yaml
        row("PyYAML", yaml.__version__)
    except ImportError:
        row("PyYAML", "未安装 —— 读不了 YAML 规格（pip install pyyaml）", False)
    try:
        row("Playwright", importlib.metadata.version("playwright"))
    except importlib.metadata.PackageNotFoundError:
        row("Playwright", "未安装 —— 不能渲染审计（pip install playwright）", False)
    engine = R.engine_path()
    if engine:
        with open(engine, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        good = digest == R.ENGINE_SHA256
        row("查看器引擎", "%s（%.1f MB，%s）" % (engine, os.path.getsize(engine) / 1e6,
                                         "指纹与验证过的版本一致" if good else "指纹不一致，请重新执行 fetch-engine"), good)
    else:
        row("查看器引擎", "未找到 —— 执行 fetch-engine 下载，或用 DRAWIO_VIEWER_JS 指定", False)
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser, used = R.launch_browser(p)
            browser.close()
        row("Chromium", used)
    except Exception as ex:
        row("Chromium", "启动不了（%s）" % str(ex)[:160], False)
    if shutil.which("fc-list"):
        try:
            out = subprocess.run(["fc-list", ":lang=zh", "family"], capture_output=True, text=True, timeout=20).stdout
            n = len({f.strip() for f in out.splitlines() if f.strip()})
            row("中文字体", "%d 个家族" % n if n else "没有 —— 中文会显示成方框，字宽失真，审计会误报", bool(n))
        except Exception as ex:
            row("中文字体", "检查失败：%s" % str(ex)[:80])
    else:
        row("中文字体", "无法判断（没有 fc-list）")
    width = max(display_width(n) for n, _ in rows)
    for name, value in rows:
        say("%s%s  %s" % (name, " " * (width - display_width(name)), value))
    say("结论：%s" % ("环境齐备，可以渲染审计" if ok else "有缺项（见上）；没有渲染环境时文件仍能生成，只是审计会被跳过"))
    return 0 if ok else 3


# --------------------------------------------------------------------------- arguments
def parser():
    ap = argparse.ArgumentParser(prog="drawio.py", description="draw.io 图：规格 -> 排版 -> 渲染 -> 审计")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("build", help="规格 -> .drawio，并打印说明文字的问题")
    p.add_argument("spec", help="规格文件（YAML / JSON）")
    p.add_argument("-o", "--out", required=True, help="输出的 .drawio 文件")
    p.add_argument("--plan", help="规划文件路径（默认 <输出文件名>.plan.json）")
    spec_options(p)
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("diagnose", help="只排版、不写文件：几秒内给出说明文字问题")
    p.add_argument("spec")
    spec_options(p)
    p.set_defaults(fn=cmd_diagnose)

    p = sub.add_parser("render", help="用真实 draw.io 引擎渲染：预览图 + geometry.json")
    p.add_argument("file", help=".drawio 文件")
    p.add_argument("-o", "--out", required=True, help="输出目录")
    p.add_argument("--scale", type=float, default=2.0, help="截图清晰度（默认 2 倍；审计结论在 1–3 倍下一致）")
    p.add_argument("--pages", help="只渲染这些页：0,2 或 标签页名")
    p.add_argument("--tiles", help="另外按 2x2 这样的行列数切块输出，便于看细节")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_render)

    p = sub.add_parser("export", help="导出 png / jpg / pdf / svg，每页一个文件")
    p.add_argument("file", help=".drawio 文件")
    p.add_argument("-o", "--out", help="输出目录（默认 <文件名>-导出）")
    p.add_argument("--format", default="png", help="逗号分隔：png, jpg, pdf, svg（默认 png）")
    p.add_argument("--scale", type=float, default=2.0, help="png / jpg 的清晰度（默认 2 倍）；pdf 和 svg 是矢量格式，不受影响")
    p.add_argument("--quality", type=int, default=90, help="jpg 质量 1-100（默认 90）")
    p.add_argument("--pages", help="只导出这些页：0,2 或 标签页名")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("verify", help="渲染（或复用已有渲染结果）+ 审计")
    p.add_argument("file", help=".drawio 文件")
    p.add_argument("--plan", help="规划文件（默认找同名 .plan.json）")
    p.add_argument("--render-dir", help="已有 geometry.json 的目录：复用它，不再渲染")
    p.add_argument("--preview-dir", help="把预览图留在这个目录（默认不留）")
    p.add_argument("--scale", type=float, default=2.0)
    p.add_argument("--pages")
    p.add_argument("--tiles")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("all", help="build + render + verify 一次做完")
    p.add_argument("spec")
    p.add_argument("-o", "--out", required=True, help="输出的 .drawio 文件")
    p.add_argument("--plan")
    p.add_argument("--preview-dir", help="预览图目录（默认 <输出文件名>-预览）")
    p.add_argument("--scale", type=float, default=2.0, help="截图清晰度（默认 2 倍；审计结论在 1–3 倍下一致）")
    p.add_argument("--tiles")
    p.add_argument("--pages", help="只渲染审计这些页（所有页都会写入文件）")
    p.add_argument("--no-render", action="store_true", help="只排版出文件，跳过渲染审计")
    spec_options(p)
    p.set_defaults(fn=cmd_all)

    sub.add_parser("doctor", help="检查运行环境").set_defaults(fn=cmd_doctor)
    p = sub.add_parser("fetch-engine", help="下载 draw.io 查看器引擎")
    p.add_argument("--dest", help="存放位置（默认 ~/.cache/drawio-diagram/）")
    p.add_argument("--version", default=R.ENGINE_VERSION)
    p.set_defaults(fn=cmd_fetch_engine)
    return ap


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    args = parser().parse_args(argv)
    try:
        return args.fn(args)
    except (S.SpecError, ValueError) as ex:
        say("输入有误：%s" % ex)
        return 2
    except R.RenderUnavailable as ex:
        say("无法渲染校验：%s" % ex)
        return 3
    except OSError as ex:
        say("文件错误：%s" % ex)
        return 2


if __name__ == "__main__":
    sys.exit(main())
