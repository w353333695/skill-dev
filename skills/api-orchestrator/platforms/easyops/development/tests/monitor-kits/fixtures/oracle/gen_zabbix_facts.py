#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 Oracle 子集生成 Zabbix 事实清单（监控项 + 触发器），供比对表与回归测试使用。

用法: python3 -I gen_zabbix_facts.py <oracle_subset.json> <out.json>
只读 Zabbix 导出子集；输出两个列表：
  items    —— 去重后的监控项 key（含原型），带名称/单位/模板/是否容器
  triggers —— 去重后的触发器事实（表达式宏值已解析），带级别/状态/模板
"""
import io
import json
import re
import sys

PRI = {"0": "未分类", "1": "信息", "2": "警告", "3": "一般严重", "4": "严重", "5": "灾难"}
SHORT = {
    "10328": "Oracle by ODBC",
    "10335": "Oracle by Zabbix Agent 2",
    "12289": "Oracle by ODBC 11G RAC-shuiwu",
    "12290": "Oracle by ODBC 11G single-shuiwu",
    "12297": "TEMP_PBC_DB_ORACLE_BASE_Agent2",
    "12303": "TEMP_PBC_DB_ORACLE_LOG",
}
ORDER = ["12297", "12303", "12289", "12290", "10328", "10335"]


def norm_key(key):
    return re.sub(r"\[.*$", "", key or "")


def main():
    src, out = sys.argv[1], sys.argv[2]
    data = json.load(io.open(src, encoding="utf-8"))
    items_by_id = {}
    for arr in ("items", "item_prototypes"):
        for item in data[arr]:
            items_by_id[item["itemid"]] = item
    macros = dict((t["templateid"], dict((m.get("macro"), m.get("value")) for m in t.get("macros", []))) for t in data["templates"])

    # ---- items ----
    union = {}
    for tid in ORDER:
        for arr in ("items", "item_prototypes"):
            for item in data[arr]:
                if item["hostid"] != tid:
                    continue
                key = norm_key(item.get("key_"))
                row = union.setdefault(key, {
                    "key": key, "names": [], "unit": "", "value_type": "", "delay": "",
                    "templates": [], "prototype": arr == "item_prototypes",
                    "key_example": item.get("key_"), "master": bool(item.get("master_itemid") not in (None, "", "0")),
                    "description": (item.get("description") or "").strip(),
                })
                name = re.sub(r"\{#[A-Z_]+\}", "{#MACRO}", item.get("name") or "")
                if name not in row["names"]:
                    row["names"].append(name)
                row["unit"] = row["unit"] or (item.get("units") or "")
                row["value_type"] = row["value_type"] or {"0": "float", "1": "char", "2": "log", "3": "uint", "4": "text"}.get(item.get("value_type"), "")
                row["delay"] = row["delay"] or (item.get("delay") or "")
                if SHORT[tid] not in row["templates"]:
                    row["templates"].append(SHORT[tid])
    master_keys = set()
    for arr in ("items", "item_prototypes"):
        for item in data[arr]:
            master = items_by_id.get(str(item.get("master_itemid") or ""))
            if master is not None:
                master_keys.add(norm_key(master.get("key_")))
    for row in union.values():
        row["container"] = row["key"] in master_keys or row["key"] in ("db.odbc.get", "logrt")
        row.pop("master", None)
    items = [union[k] for k in sorted(union)]

    # ---- triggers ----
    facts = {}
    for tid in ORDER:
        for arr in ("triggers", "trigger_prototypes"):
            for trig in data[arr]:
                if not any(h["hostid"] == tid for h in trig["hosts"]):
                    continue
                funcs = dict((f["functionid"], f) for f in (trig.get("functions") or []))

                def readable(expr, resolve):
                    def rep(m):
                        fn = funcs.get(m.group(1))
                        if not fn:
                            return "{?}"
                        it = items_by_id.get(fn.get("itemid"), {})
                        param = re.sub(r"^\$,?", "", fn.get("parameter") or "")
                        return "%s.%s(%s)" % (norm_key(it.get("key_")), fn.get("function"), param)
                    expr = re.sub(r"\{(\d+)\}", rep, expr)

                    def mrep(m):
                        if not resolve:
                            return m.group(0)
                        value = macros.get(tid, {}).get(m.group(0))
                        if value is None or value == "" or str(value).startswith("<"):
                            return m.group(0)
                        try:
                            return "%g" % float(value)
                        except ValueError:
                            return value
                    return re.sub(r"\{\$[A-Z_.]+\}", mrep, expr)

                raw = trig.get("expression") or ""
                resolved = re.sub(r"\{#[A-Z_]+\}", "{#MACRO}", readable(raw, True))
                normalized = resolved
                if normalized.startswith("(") and normalized.endswith(")=1"):
                    normalized = normalized[1:-3]
                desc_for_sig = ""
                if normalized.startswith("logrt."):
                    desc_for_sig = re.sub(r"\{#[A-Z_]+\}", "{#MACRO}", (trig.get("description") or "").strip())
                sig = "%s | %s | %s" % (normalized, trig.get("priority"), desc_for_sig)
                fact = facts.setdefault(sig, {
                    "expr_resolved": resolved,
                    "expr_normalized": normalized,
                    "expr_macro": re.sub(r"\{#[A-Z_]+\}", "{#MACRO}", readable(raw, False)),
                    "priority": PRI.get(trig.get("priority"), trig.get("priority")),
                    "descriptions": [], "templates": [], "status": [],
                    "prototype": arr == "trigger_prototypes",
                    "dependencies": [],
                })
                desc = re.sub(r"\{#[A-Z_]+\}", "{#MACRO}", (trig.get("description") or "").strip())
                if desc not in fact["descriptions"]:
                    fact["descriptions"].append(desc)
                if SHORT[tid] not in fact["templates"]:
                    fact["templates"].append(SHORT[tid])
                st = "启用" if trig.get("status") == "0" else "停用"
                if st not in fact["status"]:
                    fact["status"].append(st)
                for dep in trig.get("dependencies") or []:
                    d = re.sub(r"\{#[A-Z_]+\}", "{#MACRO}", dep.get("description") or "").strip()
                    if d and d not in fact["dependencies"]:
                        fact["dependencies"].append(d)
    triggers = [facts[k] for k in sorted(facts, key=lambda s: (int(s.split(" | ")[1]), s.split(" | ")[0]))]
    result = {
        "source": "apps/zabbix-template-export/zabbix54_20261112_144121_866000 (Zabbix 5.4.5)",
        "templates": [SHORT[t] for t in ORDER],
        "items": items,
        "triggers": triggers,
    }
    io.open(out, "w", encoding="utf-8").write(json.dumps(result, ensure_ascii=False, indent=1) + "\n")
    print("items=%d (containers=%d) triggers=%d" % (len(items), sum(1 for r in items if r["container"]), len(triggers)))


if __name__ == "__main__":
    main()
