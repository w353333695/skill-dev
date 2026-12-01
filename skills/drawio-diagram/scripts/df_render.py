#!/usr/bin/env python3
"""Render a .drawio file with the official diagrams.net viewer in headless Chromium.

For every page: a PNG preview + the *real* geometry (node boxes, edge polylines, label boxes and
the line jumps actually drawn) as the engine laid it out.  df_verify measures overlaps on that
output, so "does a label sit on a line" is measured instead of guessed.

The viewer engine (viewer-static.min.js) is the unmodified file of the npm package
@file-viewer/assets-drawing (diagrams.net v30.2.5, Apache-2.0).  It is looked up in this order:
    $DRAWIO_VIEWER_JS  ->  <skill>/assets/  ->  ~/.cache/drawio-diagram/  ->  npm pack (fetch_engine)
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

ENGINE_PACKAGE = "@file-viewer/assets-drawing"
ENGINE_VERSION = "3.3.7"            # ships diagrams.net viewer v30.2.5
ENGINE_MEMBER = "package/viewer/vendor/drawio/viewer-static.min.js"
ENGINE_SHA256 = "61e88d3eba787b984da5ca177c64c41d5c5d1701b952a6bf7c5519eb92953c91"   # verified 2026-12-01
NOTICE_MEMBERS = (("package/LICENSE", "viewer-static.LICENSE.txt"),
                  ("package/viewer/vendor/drawio/SOURCE.md", "viewer-static.SOURCE.md"))
CACHE_DIR = os.path.expanduser("~/.cache/drawio-diagram")
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_TEXTURE = 16000                # px: screenshots stay below the usual GPU texture limit
PAD = 8                             # white margin around the diagram in a preview
HARMLESS = ("math4/es5/startup.js",)   # resource the viewer probes for at start-up (not needed)

LAUNCH_ARGS = ["--allow-file-access-from-files", "--disable-web-security"]

HARNESS = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>draw.io render check</title>
<script>
  // keep the viewer fully offline: no stylesheets / resources / remote asset lookups
  var mxLoadResources = false, mxLoadStylesheets = false, mxImageBasePath = '', mxLanguage = 'none';
  var DRAWIO_SERVER_URL = '', DRAWIO_GOOGLE_URL = '', DRAWIO_DROPBOX_URL = '', DRAWIO_ONEDRIVE_URL = '';
</script>
<script src="__VIEWER_URL__"></script>
<style>
  html, body { margin: 0; padding: 0; background: #ffffff; color-scheme: light; }
  #host { margin: 0; padding: 0; }
  .mxgraph { border: 0 !important; }
</style>
</head>
<body>
<div id="host"></div>
<script>
(function () {
  function boot() {
    const cfg = { xml: window.__XML, page: window.__PAGE || 0, toolbar: null, nav: false, resize: true,
                  lightbox: false, zoom: 1, border: 0, 'auto-fit': false, highlight: 'none', tooltips: false };
    const container = document.createElement('div');
    container.className = 'mxgraph';
    container.style.cssText = 'max-width:100%;border:0;';
    container.setAttribute('data-mxgraph', JSON.stringify(cfg));
    document.getElementById('host').appendChild(container);
    // the viewer instance is only handed to the callback - createViewerForElement returns nothing
    try {
      GraphViewer.createViewerForElement(container, function (v) { window.__viewer = v; });
    } catch (e) {
      window.__viewerError = String((e && e.message) || e);
    }
  }
  if (typeof GraphViewer === 'undefined') {
    let n = 0;                       // the viewer script may defer its public API by a tick
    const t = setInterval(function () {
      if (typeof GraphViewer !== 'undefined') { clearInterval(t); boot(); }
      else if (++n > 100) { clearInterval(t); window.__viewerError = 'GraphViewer undefined'; }
    }, 50);
  } else {
    boot();
  }

  // where the graph sits on the page (CSS px)
  window.__box = function () {
    const g = window.__viewer.graph, r = g.container.getBoundingClientRect();
    return { x: r.left, y: r.top, w: r.width, h: r.height, right: r.right, bottom: r.bottom,
             vw: window.innerWidth, vh: window.innerHeight };
  };

  // real geometry from the engine (screen coordinates - the caller converts them)
  window.__collect = function () {
    const v = window.__viewer;
    const g = v.graph;
    const model = g.model;
    const out = { nodes: [], edges: [], labels: [], scale: g.view.scale, tx: g.view.translate.x, ty: g.view.translate.y };
    const stack = [model.getRoot()];
    const seen = new Set();
    while (stack.length) {
      const cell = stack.pop();
      if (!cell || seen.has(cell)) continue;
      seen.add(cell);
      for (let i = cell.getChildCount() - 1; i >= 0; i--) stack.push(cell.getChildAt(i));
      if (cell === model.getRoot()) continue;
      const st = g.view.getState(cell);
      if (!st) continue;
      const id = cell.getId ? cell.getId() : null;
      if (cell.vertex && cell.edge) {           // edge label (child of an edge)
        const r = st.text && st.text.node ? st.text.node.getBoundingClientRect() : null;
        out.labels.push({ id: id, parent: cell.parent ? cell.parent.getId() : null,
          bx: r ? r.left : 0, by: r ? r.top : 0, bw: r ? r.width : 0, bh: r ? r.height : 0 });
      } else if (cell.edge) {
        const pts = (st.absolutePoints || []).filter(Boolean).map(p => ({ x: p.x, y: p.y }));
        let lab = null;
        if (st.text && st.text.node && (st.text.node.textContent || '').trim().length) {
          // html labels: <g><g><foreignObject (100%x100%)><div (1px anchor)><div (real label box)>
          const el = st.text.node.querySelector('foreignObject div div') || st.text.node.querySelector('foreignObject') || st.text.node;
          const r = el.getBoundingClientRect();
          lab = { bx: r.left, by: r.top, bw: r.width, bh: r.height,
                  cx: st.absoluteOffset ? st.absoluteOffset.x : null, cy: st.absoluteOffset ? st.absoluteOffset.y : null };
        }
        const tS = cell.getTerminal(true), tT = cell.getTerminal(false);
        const rp = (st.routedPoints || []).filter(function (p) { return p && p.type === 1; })
          .map(function (p) { return { x: p.x, y: p.y }; });
        out.edges.push({ id: id, pts: pts, label: lab, rp: rp, jumpStyle: (st.style && st.style.jumpStyle) || null,
          noJump: !!(st.style && String(st.style.noJump) === '1'),
          text: cell.value ? String(cell.value) : '',
          src: tS ? tS.getId() : null, dst: tT ? tT.getId() : null });
      } else if (cell.vertex) {
        const r = st.shape && st.shape.node ? st.shape.node.getBoundingClientRect() : null;
        let tr = null;
        if (st.text && st.text.node) {
          const el = st.text.node.querySelector('foreignObject div div') || st.text.node.querySelector('foreignObject');
          if (el) { const q = el.getBoundingClientRect(); tr = { bx: q.left, by: q.top, bw: q.width, bh: q.height }; }
        }
        out.nodes.push({ id: id, sx: st.x, sy: st.y, sw: st.width, sh: st.height,
          bx: r ? r.left : 0, by: r ? r.top : 0, bw: r ? r.width : 0, bh: r ? r.height : 0, textrect: tr,
          text: cell.value ? String(cell.value).replace(/<[^>]+>/g, ' ') : '' });
      }
    }
    return out;
  };
})();
</script>
</body>
</html>
"""


class RenderUnavailable(RuntimeError):
    """No viewer engine or no Chromium: rendering (and therefore the audit) cannot run."""


# --------------------------------------------------------------------------- engine file
def _check_engine_bytes(data: bytes) -> None:
    if len(data) < 1000000 or b"GraphViewer" not in data:
        raise RenderUnavailable("下载到的 viewer-static.min.js 不完整（%d 字节），请重新执行 fetch-engine" % len(data))
    digest = hashlib.sha256(data).hexdigest()
    if digest != ENGINE_SHA256:
        raise RenderUnavailable("viewer-static.min.js 的指纹与验证过的版本不一致（sha256 %s...），已拒绝使用；"
                                "请确认 npm 源可信后重新执行 fetch-engine" % digest[:16])


def engine_path(skill: str = None):
    """Where the viewer engine is, or None."""
    skill = skill or SKILL_DIR
    for c in (os.environ.get("DRAWIO_VIEWER_JS"), os.path.join(skill, "assets", "viewer-static.min.js"),
              os.path.join(CACHE_DIR, "viewer-static.min.js")):
        if c and os.path.isfile(c) and os.path.getsize(c) > 1000000:
            return os.path.abspath(c)
    return None


def _download(tmp: str, version: str):
    """`npm pack` the package into the empty directory tmp -> (tarball path)."""
    npm = shutil.which("npm")
    if not npm:
        raise RenderUnavailable("没有 npm，无法下载 draw.io 查看器引擎；可手动放置 viewer-static.min.js"
                                "（来源见 assets/viewer-static.SOURCE.md）或用 DRAWIO_VIEWER_JS 指定路径")
    cmd = [npm, "pack", "%s@%s" % (ENGINE_PACKAGE, version), "--ignore-scripts", "--pack-destination", tmp, "--json"]
    try:
        r = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        raise RenderUnavailable("npm pack 超时（10 分钟），请检查网络后重试")
    if r.returncode != 0:
        raise RenderUnavailable("npm pack 失败：%s" % (r.stderr.strip()[-300:] or r.stdout.strip()[-300:]))
    try:
        name = json.loads(r.stdout)[0]["filename"]
    except (ValueError, KeyError, IndexError, TypeError):
        found = [f for f in os.listdir(tmp) if f.endswith(".tgz")]
        if len(found) != 1:
            raise RenderUnavailable("npm pack 没有产出压缩包")
        name = found[0]
    return os.path.join(tmp, name)


def _extract(tgz: str, dest: str) -> dict:
    """Copy the single engine file (and its notices) out of the tarball - nothing else is taken out."""
    with tarfile.open(tgz, "r:gz") as t:
        data = t.extractfile(t.getmember(ENGINE_MEMBER)).read()
        _check_engine_bytes(data)
        folder = os.path.dirname(os.path.abspath(dest))
        os.makedirs(folder, exist_ok=True)
        part = dest + ".part"
        with open(part, "wb") as f:
            f.write(data)
        os.replace(part, dest)
        for member, out_name in NOTICE_MEMBERS:          # Apache-2.0: keep the licence with the file
            try:
                notice = t.extractfile(t.getmember(member)).read()
            except KeyError:
                continue
            with open(os.path.join(folder, out_name), "wb") as f:
                f.write(notice)
    return {"path": os.path.abspath(dest), "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def fetch_engine(dest: str = None, version: str = ENGINE_VERSION) -> dict:
    """Download the official viewer engine and store it at dest (default: the user's cache folder)."""
    dest = os.path.abspath(dest or os.path.join(CACHE_DIR, "viewer-static.min.js"))
    tmp = tempfile.mkdtemp(prefix="drawio-engine-")     # download goes into its own empty directory
    try:
        return _extract(_download(tmp, version), dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def ensure_engine(skill: str = None, fetch: bool = True) -> str:
    """Path of the engine; downloads it into the cache folder when it is missing."""
    path = engine_path(skill)
    if path:
        return path
    if not fetch:
        raise RenderUnavailable("找不到 draw.io 查看器引擎 viewer-static.min.js")
    try:
        return fetch_engine()["path"]
    except RenderUnavailable as ex:
        raise RenderUnavailable("%s。渲染校验已跳过：.drawio 文件本身可以正常打开，只是没有经过真实引擎的审计" % ex)


# --------------------------------------------------------------------------- chromium
def chromium_candidates():
    """Installed browsers that Playwright can drive (most promising first)."""
    env = os.environ.get("DRAWIO_CHROMIUM") or os.environ.get("PLAYWRIGHT_CHROMIUM")
    home = os.path.expanduser("~")
    found = [env] if env else []
    found += sorted(__import__("glob").glob(os.path.join(home, ".cache/ms-playwright/chromium-*/chrome-linux/chrome")), reverse=True)
    found += sorted(__import__("glob").glob(os.path.join(home, ".cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell")), reverse=True)
    found += ["/opt/chrome/chrome", "/opt/google/chrome/chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
              "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Chromium.app/Contents/MacOS/Chromium",
              "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
              os.path.expandvars("%ProgramFiles%\\Google\\Chrome\\Application\\chrome.exe"),
              os.path.expandvars("%ProgramFiles(x86)%\\Google\\Chrome\\Application\\chrome.exe"),
              os.path.expandvars("%LOCALAPPDATA%\\Google\\Chrome\\Application\\chrome.exe"),
              os.path.expandvars("%ProgramFiles(x86)%\\Microsoft\\Edge\\Application\\msedge.exe")]
    seen, out = set(), []
    for c in found:
        if c and c not in seen and os.path.isfile(c):
            seen.add(c)
            out.append(c)
    return out


def launch_browser(p):
    """-> (browser, description).  Tries the browser bundled with Playwright, then installed ones."""
    errors, env = [], os.environ.get("DRAWIO_CHROMIUM") or os.environ.get("PLAYWRIGHT_CHROMIUM")
    attempts = ([("环境变量指定的浏览器 %s" % env, env)] if env and os.path.isfile(env) else [])
    attempts.append(("Playwright 自带的 Chromium", None))
    attempts += [(c, c) for c in chromium_candidates() if c != env]
    for label, exe in attempts:
        try:
            browser = p.chromium.launch(args=LAUNCH_ARGS, executable_path=exe) if exe else p.chromium.launch(args=LAUNCH_ARGS)
            return browser, (exe or label)
        except Exception as ex:                          # wrong revision, missing browser, ...
            errors.append("%s：%s" % (label, str(ex).strip().split("\n")[0][:140]))
    raise RenderUnavailable("无法启动 Chromium（%s）。请安装 Chromium / Chrome，或用 DRAWIO_CHROMIUM 指定可执行文件路径"
                            % "；".join(errors))


# --------------------------------------------------------------------------- pages of a file
def page_infos(xml: str):
    """-> (names, sizes): tab names and (pageWidth, pageHeight) of every page (None when compressed)."""
    starts = [m.start() for m in re.finditer("<diagram[ >]", xml)]
    names, sizes = [], []
    for k, pos in enumerate(starts):
        end = xml.index(">", pos) + 1
        name = re.search('name="([^"]*)"', xml[pos:end])
        names.append(html.unescape(name.group(1)) if name else "第%d页" % (k + 1))
        body = xml[end:starts[k + 1] if k + 1 < len(starts) else len(xml)]
        w, h = re.search('pageWidth="([0-9.]+)"', body), re.search('pageHeight="([0-9.]+)"', body)
        sizes.append((float(w.group(1)) if w else None, float(h.group(1)) if h else None))
    return names, sizes


def select_pages(pages, names):
    """--pages 0,2 or --pages CMDB,ITSM -> sorted list of page indexes."""
    if not pages:
        return list(range(len(names)))
    out = []
    for tok in re.split("[,，\\s]+", pages.strip()):
        if not tok:
            continue
        if tok.isdigit():
            i = int(tok)
            if i >= len(names):
                raise ValueError("没有第 %d 页（共 %d 页，序号从 0 开始）" % (i, len(names)))
        elif tok in names:
            i = names.index(tok)
        else:
            raise ValueError("没有名为 %r 的标签页（可用：%s）" % (tok, "、".join(names)))
        if i not in out:
            out.append(i)
    return sorted(out)


def _safe(name: str) -> str:
    return re.sub('[<>:"/\\\\|?*\\x00-\\x1f]', "_", name).strip() or "page"


def _viewport(size):
    w, h = size
    return (int(min(max((w or 3000) + 160, 1200), MAX_TEXTURE)),      # room for the legend / notes below the rows
            int(min(max((h or 2000) + 700, 900), MAX_TEXTURE)))


# --------------------------------------------------------------------------- render
def render(drawio_path: str, out_dir: str = None, scale: float = 2.0, pages: str = None,
           tiles: str = None, skill: str = None, fetch: bool = True, png: bool = True) -> dict:
    """Render every (selected) page.

    out_dir   where the previews and geometry.json go (None: nothing is kept, audit only)
    scale     device scale factor of the screenshots (the audit gives the same result from 1 to 3)
    tiles     e.g. "2x2": also write that many overlapping crops per page (to inspect details)
    -> {page index (str): {name, geo, container, errors, png, scale, tiles}}
    """
    xml = open(drawio_path, encoding="utf-8").read()
    names, sizes = page_infos(xml)
    want = select_pages(pages, names)
    engine = ensure_engine(skill, fetch)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RenderUnavailable("没有安装 Playwright（pip install playwright），无法进行渲染校验")
    try:
        tx, ty = (int(v) for v in tiles.lower().split("x")) if tiles else (0, 0)
        if min(tx, ty) < 0 or (tiles and min(tx, ty) < 1):
            raise ValueError
    except ValueError:
        raise ValueError("tiles 的写法是 2x2 这样的行列数（收到 %r）" % tiles)
    work = tempfile.mkdtemp(prefix="drawio-harness-")
    result = {}
    try:
        harness = os.path.join(work, "harness.html")
        with open(harness, "w", encoding="utf-8") as f:
            f.write(HARNESS.replace("__VIEWER_URL__", "file:" + urllib.request.pathname2url(engine)))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with sync_playwright() as p:
            browser, used = launch_browser(p)
            try:
                for i in want:
                    vw, vh = _viewport(sizes[i])
                    s = min(float(scale), MAX_TEXTURE / max(vw, vh))
                    ctx = None
                    try:
                        for attempt in (1, 2, 3):
                            ctx = browser.new_context(viewport={"width": vw, "height": vh}, device_scale_factor=s)
                            page = ctx.new_page()
                            errs = []
                            page.on("pageerror", lambda e: errs.append("pageerror: %s" % e))

                            def on_console(m):
                                if m.type != "error":
                                    return
                                url = (m.location or {}).get("url", "")
                                if any(h in url or h in m.text for h in HARMLESS):
                                    return                              # start-up probe of an optional resource
                                errs.append("console.error: %s %s" % (m.text, url))
                            page.on("console", on_console)
                            page.add_init_script("window.__XML = %s; window.__PAGE = %d;" % (json.dumps(xml), i))
                            page.goto("file://" + harness)
                            try:
                                page.wait_for_function("window.__viewer || window.__viewerError", timeout=45000)
                            except Exception:
                                raise RuntimeError("查看器 45 秒内没有完成加载（文件可能已损坏或格式不支持）。浏览器报错：%s"
                                                   % ("；".join(errs[:3]) or "无"))
                            if page.evaluate("!!window.__viewerError"):
                                raise RuntimeError("查看器没有启动：%s" % page.evaluate("window.__viewerError"))
                            page.wait_for_function(                     # wait until every cell has a state
                                "() => { const g = window.__viewer.graph; const m = g.model; let n = 0; const s = [m.getRoot()]; "
                                "while (s.length) { const c = s.pop(); n++; for (let k = 0; k < c.getChildCount(); k++) s.push(c.getChildAt(k)); } "
                                "return n > 2 && g.view.getState(m.getRoot().getChildAt(0).getChildAt(0)) !== null; }", timeout=60000)
                            page.wait_for_timeout(400)
                            geo = page.evaluate("window.__collect()")
                            box = page.evaluate("window.__box()")
                            # A canvas smaller than the graph makes the viewer shrink the graph - and with it the
                            # text, which then lays out slightly differently.  Measure the unscaled size and render
                            # again on a canvas that fits (compressed pages carry no size hint, and the legend /
                            # notes grow below the rows).  Any canvas that fits gives the same result.
                            zoom = float(geo.get("scale") or 1.0)
                            cw, ch = box["w"] / zoom, box["h"] / zoom
                            if (abs(zoom - 1.0) > 1e-6 or cw + 2 * PAD > vw or ch + 2 * PAD > vh) and attempt < 3:
                                ctx.close()
                                ctx = None
                                vw, vh = int(min(math.ceil(cw) + 160, MAX_TEXTURE)), int(min(math.ceil(ch) + 700, MAX_TEXTURE))
                                s = min(float(scale), MAX_TEXTURE / max(vw, vh))
                                continue
                            break
                        clip = {"x": max(box["x"] - PAD, 0), "y": max(box["y"] - PAD, 0)}
                        clip["width"] = min(box["w"] + 2 * PAD, vw - clip["x"])
                        clip["height"] = min(box["h"] + 2 * PAD, vh - clip["y"])
                        shot = "%d-%s.png" % (i + 1, _safe(names[i]))
                        shots = []
                        if png and out_dir:
                            page.screenshot(path=os.path.join(out_dir, shot), clip=clip, full_page=False)
                            shots.append(shot)
                            for r in range(ty):
                                for c in range(tx):
                                    tw, th = clip["width"] / tx, clip["height"] / ty
                                    part = {"x": clip["x"] + c * tw, "y": clip["y"] + r * th,
                                            "width": min(tw + 60, clip["width"] - c * tw),
                                            "height": min(th + 60, clip["height"] - r * th)}
                                    name = "%d-%s_r%dc%d.png" % (i + 1, _safe(names[i]), r + 1, c + 1)
                                    page.screenshot(path=os.path.join(out_dir, name), clip=part, full_page=False)
                                    shots.append(name)
                        result[str(i)] = {"name": names[i], "geo": geo,
                                          "container": {k: box[k] for k in ("x", "y", "w", "h")},
                                          "errors": errs[:20], "png": shots[0] if shots else None,
                                          "tiles": shots[1:], "device_scale": s}
                    except RuntimeError as ex:                   # a broken page: report it, go on with the rest
                        result[str(i)] = {"name": names[i], "error": str(ex)}
                    finally:
                        if ctx is not None:
                            ctx.close()
            finally:
                browser.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if out_dir:
        with open(os.path.join(out_dir, "geometry.json"), "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False)
    return {"pages": result, "engine": engine, "chromium": used}


def load_geometry(render_dir: str) -> dict:
    with open(os.path.join(render_dir, "geometry.json"), encoding="utf-8") as f:
        return json.load(f)
