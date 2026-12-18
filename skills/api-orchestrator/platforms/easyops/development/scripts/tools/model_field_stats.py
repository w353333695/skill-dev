# -*- coding: utf-8 -*-
"""model_field_stats.py —— 统计某模型实例各属性的填写率与取值分布。

用途：做「按模型属性统计/判定」的仪表盘或规则前，先弄清哪些字段真有数据。
      判定口径建立在没数据的字段上，结果就是一个看起来对、其实没有区分度的盘。
      （2026-12-18 僵尸主机盘：HOST 101 个属性里 65 个全空，关机/下线/责任人这些字段根本没数据。）

用法:
  python3 model_field_stats.py <instances.ndjson> [<模型详情.json>]

  instances.ndjson   模型全字段实例，每行一条：
                       scripts/run.sh --spec <easyops-cmdb.yaml> object_instance search <objectId> --all \
                         --format json --body '{"fields":["*"],"page":1,"page_size":100}' > instances.ndjson
  模型详情.json       可选。给了会带上属性的中文名、枚举取值，并列出「模型里有、但全量都没值」的属性：
                       scripts/run.sh --spec <easyops-cmdb.yaml> object_model detail <objectId> \
                         --ignoreAttrPermission=true --format json > model.json

输出:
  每个在实例里出现过的字段：条数、填写率、属性中文名、前几个高频取值；数值字段的量级。
  只读本地文件，不访问网络。实例数据是敏感的，ndjson 放项目内 tmp/，不提交、不外传。
"""
from __future__ import print_function

import collections
import io
import json
import sys
import time

EMPTY = (None, "", [], {})


def is_empty(v):
    return v in EMPTY or v == "null"


def short(v, n=46):
    if isinstance(v, (dict, list)):
        return "<%s len=%d>" % (type(v).__name__, len(v))
    s = str(v)
    return s if len(s) <= n else s[:n - 1] + "~"


def main(instances, model_path=None):
    rows = [json.loads(line) for line in io.open(instances, encoding="utf-8") if line.strip()]
    print("实例数: %d" % len(rows))
    if not rows:
        return
    names, enums = {}, {}
    if model_path:
        m = json.load(io.open(model_path, encoding="utf-8"))
        m = m.get("data", m)
        for a in m.get("attrList") or []:
            names[a.get("id")] = a.get("name")
            vals = (a.get("value") or {})
            # regex 是列表才是枚举取值；是字符串时是格式校验正则（如 IP），不是取值范围
            if isinstance(vals, dict) and vals.get("type") == "enum" and isinstance(vals.get("regex"), list):
                enums[a.get("id")] = vals.get("regex")

    filled = collections.Counter()
    for r in rows:
        for k, v in r.items():
            if not is_empty(v):
                filled[k] += 1

    print("")
    print("%-4s %-28s %-22s %7s %7s  %s" % ("#", "字段", "中文名", "有值", "填写率", "高频取值"))
    for i, k in enumerate(sorted(filled, key=lambda x: (-filled[x], x))):
        c = collections.Counter()
        for r in rows:
            v = r.get(k)
            if not is_empty(v):
                c[short(v)] += 1
        top = " | ".join("%s=%d" % (kv[0][:30], kv[1]) for kv in c.most_common(3))
        print("%-4d %-28s %-22s %7d %6.1f%%  %s" % (i, k, str(names.get(k, ""))[:22], filled[k], 100.0 * filled[k] / len(rows), top))

    if names:
        missing = [k for k in names if k not in filled]
        print("")
        print("模型里有、但全部实例都没值的属性（%d 个）: %s" % (len(missing), ", ".join(missing) or "无"))
        print("这些字段上写的判定条件在当前环境永远不命中。")

    if enums:
        print("")
        print("枚举型属性的取值范围:")
        for k, vals in sorted(enums.items()):
            if vals:
                print("  %-26s %s（有值 %d 条）" % (k, " / ".join(str(x) for x in vals)[:120], filled.get(k, 0)))

    now = time.time()
    print("")
    print("数值字段量级（判断单位与脏数据）:")
    for k in sorted(filled):
        vals = []
        for r in rows:
            v = r.get(k)
            if isinstance(v, bool) or is_empty(v):
                continue
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                continue
        if len(vals) < 2:
            continue
        vals.sort()
        print("  %-26s n=%5d min=%s p50=%s p90=%s max=%s" % (
            k, len(vals), vals[0], vals[len(vals) // 2], vals[int(len(vals) * 0.9)], vals[-1]))


if __name__ == "__main__":
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        sys.exit(0)
    main(argv[0], argv[1] if len(argv) > 1 else None)
