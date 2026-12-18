# -*- coding: utf-8 -*-
"""校验：平台上的仪表盘实例与本地配置逐项一致。

用法: python3 verify_readback.py <本地 dashboard.json> <读回的 ndjson>
读回用 api-cli：object_instance search _DASHBOARD --body '{"fields":["*"],query:{instanceId:...}}'
"""
from __future__ import print_function

import io
import json
import sys


def main(local_path, readback_path):
    local = json.load(io.open(local_path, encoding="utf-8"))
    rows = [json.loads(line) for line in io.open(readback_path, encoding="utf-8") if line.strip()]
    if len(rows) != 1:
        print("FAIL 读回应恰好 1 条，实际 %d" % len(rows))
        sys.exit(1)
    remote = rows[0]
    bad = 0

    def check(label, got, want):
        nonlocal bad
        ok = got == want
        if not ok:
            bad += 1
        show = json.dumps(got, ensure_ascii=False)
        print("  %s %s: %s" % ("ok  " if ok else "FAIL", label, show if len(show) <= 160 else show[:157] + "..."))

    print("instanceId=%s name=%s _version=%s" % (remote.get("instanceId"), remote.get("name"), remote.get("_version")))
    for k in ("name", "category", "dashboardVersion", "template", "timerange", "namespace",
              "hiddenTimeRange", "adaptive", "type", "background", "size", "variables", "messages"):
        check(k, remote.get(k), local.get(k))

    rc = remote.get("context") or []
    lc = local.get("context") or []
    check("context.count", len(rc), len(lc))
    for i, (a, b) in enumerate(zip(rc, lc)):
        for k in ("id", "name", "type", "provider", "dataType", "args", "transform", "outputFields"):
            check("context[%d].%s" % (i, k), a.get(k), b.get(k))
        # formData 只比运行相关的键（编辑器镜像键允许平台补默认值）
        for k in ("objectId", "pageSize", "fields", "transform"):
            check("context[%d].formData.%s" % (i, k), (a.get("formData") or {}).get(k), (b.get("formData") or {}).get(k))

    rp = remote.get("panels") or []
    lp = local.get("panels") or []
    check("panels.count", len(rp), len(lp))
    for i, (a, b) in enumerate(zip(rp, lp)):
        for k in ("brickId", "brickConf", "x", "y", "width", "height", "wrapped", "wrappedConf", "mode", "title", "titleStyle"):
            check("panels[%d].%s" % (i, k), a.get(k), b.get(k))

    print("不一致项: %d" % bad)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
