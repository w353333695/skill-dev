# -*- coding: utf-8 -*-
"""eo_brick_props.py —— 查 EasyOps 前端构件（自定义元素）真实声明的属性与实现片段，不靠猜字段名。

背景：仪表盘构件参数写错不报错，只是渲染不对。构件的真实参数在平台静态目录的脚本里
      （/next/sa-static/-/bricks/<包>/<版本>/dist/index.<hash>.js），下载下来读定义最准。
      本工具只读：下载公开静态脚本、在本地按正则查找，不执行任何下载内容。

用法:
  python3 eo_brick_props.py fetch <resources.json> --out <目录> [--match <正则>] [--cookie-file <yaml>]
      resources.json 是 eo_page_probe.js --resources 输出的地址列表（JSON 数组）。
      默认只取 sa-static/-/ 下的 .js；--match 再按正则筛（如 general-charts|chart-v2）。
  python3 eo_brick_props.py props <js文件> "<customElements.define 里的构件名>" [back]
      列出该构件类声明的属性/方法名，并打印类定义末尾一段原文。
      不给 back：只看该构件自己声明的成员。构件是类继承（柱图 ← 基础图表 ← 基类），
      data/xField/axis/padding 这类继承来的属性在基类里——给 back（字符数，如 80000）往前多看一段才会列出来。
  python3 eo_brick_props.py ctx <js文件> <正则> [before=120] [after=300] [max=6]
      压缩文件是超长单行，grep 整行没法看；这里按命中位置截上下文。
      只确认某个属性存不存在，用 ctx 查 key:"<属性名>" 最快。

会话凭证：fetch 时从当前环境 / 用户的凭证目录读取 easyops-cookie.yaml（scripts/run.sh 按 API_CLI_ENV / API_CLI_USER
          解析出凭证目录；已设 API_CLI_AUTH_D 时直接用它），只放进请求头，不打印、不落盘。
          平台证书是自签的，这里不校验证书（与浏览器里点「继续访问」等价）。
"""
from __future__ import print_function

import io
import json
import os
import re
import ssl
import sys
import urllib.request

def default_cookie():
    """默认的会话凭证文件：当前环境 / 用户的凭证目录（scripts/run.sh 按 API_CLI_ENV / API_CLI_USER 解析）下的
    easyops-cookie.yaml。已设 API_CLI_AUTH_D 时直接用它；找不到 bash / run.sh 才退回旧位置（部署根 auth.d/）。"""
    auth_d = os.environ.get("API_CLI_AUTH_D")
    if not auth_d:
        # tools → scripts → development → easyops → platforms → skill 根
        run_sh = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                               "..", "..", "..", "..", "..", "scripts", "run.sh"))
        import subprocess
        out = ""
        try:
            out = subprocess.check_output(["bash", run_sh, "env", "--exports"], stderr=subprocess.STDOUT).decode("utf-8")
        except subprocess.CalledProcessError as e:      # run.sh 自己报错了（如默认环境指针内容不对）：不退回别的环境
            raise SystemExit(u"取环境配置失败：\n" + (e.output or b"").decode("utf-8", "replace").strip())
        except OSError:                                 # 找不到 bash / run.sh：退回旧位置
            pass
        for line in out.splitlines():
            if line.startswith("API_CLI_AUTH_D="):
                auth_d = line.split("=", 1)[1].strip()
        if not auth_d:
            root = os.environ.get("API_CLI_DEPLOYMENT_ROOT") or os.path.join(os.getcwd(), ".api-orchestrator")
            auth_d = os.path.join(root, "auth.d")
    return os.path.join(auth_d, "easyops-cookie.yaml")


def cookie_header(path):
    try:
        m = re.search(r"cookie:\s*(.+)", io.open(path, encoding="utf-8").read())
    except IOError:
        return None
    return m.group(1).strip() if m else None


def cmd_fetch(resources, out_dir, match):
    urls = json.load(io.open(resources, encoding="utf-8"))
    if not isinstance(urls, list):
        raise SystemExit("resources.json 应是地址数组")
    rx = re.compile(match) if match else None
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    ck = cookie_header(default_cookie())
    ctx = ssl._create_unverified_context()
    n = 0
    for u in urls:
        if not u.endswith(".js") or "/sa-static/-/" not in u:
            continue
        if rx and not rx.search(u):
            continue
        name = re.sub(r"^https?://[^/]+/next/sa-static/-/", "", u)
        name = re.sub(r"[/?=&]", "_", name)
        req = urllib.request.Request(u, headers={"Cookie": ck} if ck else {})
        with urllib.request.urlopen(req, context=ctx, timeout=60) as resp:
            data = resp.read()
        with open(os.path.join(out_dir, name), "wb") as f:
            f.write(data)
        n += 1
        print("ok  %9d  %s" % (len(data), name))
    print("共下载 %d 个脚本到 %s（只读查看，不要执行）" % (n, out_dir))


def cmd_props(path, name, back):
    s = io.open(path, encoding="utf-8", errors="replace").read()
    marker = 'customElements.define("%s"' % name
    i = s.find(marker)
    if i < 0:
        raise SystemExit("没有找到 %s；可用名字：\n  %s" % (
            marker, "\n  ".join(sorted(set(re.findall(r'customElements\.define\("([^"]+)"', s)))[:80])))
    if back is None:
        # 默认只看「上一个 define 之后」这一段 = 该构件自己声明的成员
        start = s.rfind("customElements.define(", 0, i)
    else:
        # 显式给了范围：往前多看这么多字符，把基类里继承来的属性也包进来（构件是类继承，如柱图 ← 基础图表）
        start = max(0, i - back)
    seg = s[start:i]
    keys = []
    for m in re.finditer(r'key:"([A-Za-z_]+)",value', seg):
        if m.group(1) not in keys:
            keys.append(m.group(1))
    print("公开属性/方法: %s" % ", ".join(k for k in keys if not k.startswith("_")))
    print("内部成员    : %s" % ", ".join(k for k in keys if k.startswith("_")))
    print("")
    print("--- 类定义末尾原文（属性默认值看 value: 后面）---")
    print(seg[-2400:])


def cmd_ctx(path, pattern, before, after, limit):
    s = io.open(path, encoding="utf-8", errors="replace").read()
    hits = list(re.finditer(pattern, s))
    print("命中 %d 处  /%s/" % (len(hits), pattern))
    for n, m in enumerate(hits[:limit]):
        print("--- 第 %d 处 @%d ---" % (n + 1, m.start()))
        print(s[max(0, m.start() - before):min(len(s), m.end() + after)].replace("\n", "\\n"))


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    cmd, rest = argv[0], argv[1:]
    if cmd == "fetch":
        out = rest[rest.index("--out") + 1] if "--out" in rest else None
        match = rest[rest.index("--match") + 1] if "--match" in rest else None
        if len(rest) < 2 or not out:
            raise SystemExit("用法: fetch <resources.json> --out <目录> [--match <正则>]")
        cmd_fetch(rest[0], out, match)
    elif cmd == "props":
        cmd_props(rest[0], rest[1], int(rest[2]) if len(rest) > 2 else None)
    elif cmd == "ctx":
        cmd_ctx(rest[0], rest[1],
                int(rest[2]) if len(rest) > 2 else 120,
                int(rest[3]) if len(rest) > 3 else 300,
                int(rest[4]) if len(rest) > 4 else 6)
    else:
        raise SystemExit("未知子命令 %s\n%s" % (cmd, __doc__))


if __name__ == "__main__":
    main()
