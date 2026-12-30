#!/usr/bin/env python3
u"""事件中心接口端到端：经 scripts/run.sh（api-cli）真调 easyops-event-center.yaml 与 easyops-alert-service.yaml，
把清单里的读接口全部走一遍，再用一组名称以 E2ECLI 开头的对象走完「监控目标 → 告警条件 → 通知策略 → 告警丰富 → 规则」的
建 → 读回核对 → 改 → 读回 → 启用切换 → 克隆 → 删 → 读回确认不存在；通知组在告警服务上走一遍建 / 读 / 改 / 删；
结束前断言目标环境没有 E2ECLI 开头的对象、原有的策略实例 ID 集合没有变。

所有请求都经 api-cli（不用 curl），验证的是清单本身能用。

测试对象（都在结束时删除；--keep 可保留）：
  CMDB_INSTANCES_STRATEGY      E2ECLI-监控目标-<时间戳>      HOST 全部实例
  ALERT_CONDITION_STRATEGY     E2ECLI-告警条件-<时间戳>      system_memory_actual_used_pct > 100（不可能触发）
  ALERT_NOTIFY_STRATEGY        E2ECLI-通知策略-<时间戳>      各档不配通知方式（不会发通知）
  ALERT_METRIC_FILL_STRATEGY   E2ECLI-告警丰富-<时间戳>      资源信息丰富
  ALERT_RULE                   E2ECLI-规则-<时间戳>          不启用；启用切换只持续几秒，条件不可能触发、通知方式为空
  _EVENT_NOTIFY_GROUP_STRATEGY E2ECLI-通知组-<时间戳>        指定通知人 easyops
  克隆产生的 E2ECLI-规则-<时间戳><后缀> 及其策略
原有的「主机告警」等规则只读不改。分组压缩 / 通知屏蔽 / 通知抑制只测列表（创建 / 更新没有做）。
找残留对象和清理走 CMDB 的实例检索（easyops-cmdb.yaml），不依赖事件中心的列表接口。
🔴不要试「告警丰富 fillType 给空串」：能建出来，但会让丰富策略列表接口对所有人 500，直到删掉那条策略（2026-12-31 实测过一次，已清理）。

用法:
  python3 -B development/tests/tools/e2e_event_center_api.py [--keep] [--sweep] [--skip-clone]
参数:
  --keep       结束时不删除测试对象（排查用；之后再跑要先 --sweep）
  --sweep      开跑前先把目标环境里残留的 E2ECLI 开头的对象删掉（默认发现残留就停下）
  --skip-clone 不做克隆那一段
环境变量:
  E2E_ENV                 目标环境名（传给 scripts/run.sh 的 API_CLI_ENV），默认 172.30.0.232
  API_CLI_DEPLOYMENT_ROOT 部署根。在 worktree 里跑时必须指向主工作区的 .api-orchestrator（worktree 里没有部署根），
                          例如 API_CLI_DEPLOYMENT_ROOT=/workspace/.api-orchestrator
  E2E_PREFIX              测试对象名的前缀，默认 E2ECLI（在共用环境里只允许建这个前缀的对象，不要改）
  E2E_METRIC               告警条件用的指标名，默认 system_memory_actual_used_pct（须已存在于 HOST 模型上）
退出码: 0 全部通过；1 有失败项（测试对象仍会清理）。
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, *(['..'] * 7)))     # tools → tests → development → easyops → platforms → skill → skills → 仓库根
SKILL = os.path.join(REPO, 'skills', 'api-orchestrator')
RUN_SH = os.path.join(SKILL, 'scripts', 'run.sh')
PLATFORMS = os.path.join(SKILL, 'platforms', 'easyops')
SPEC_EC = os.path.join(PLATFORMS, 'easyops-event-center.yaml')
SPEC_AS = os.path.join(PLATFORMS, 'easyops-alert-service.yaml')
SPEC_CMDB = os.path.join(PLATFORMS, 'easyops-cmdb.yaml')
KEEP = '--keep' in sys.argv
SWEEP = '--sweep' in sys.argv
SKIP_CLONE = '--skip-clone' in sys.argv
PREFIX = os.environ.get('E2E_PREFIX', 'E2ECLI')
METRIC = os.environ.get('E2E_METRIC', 'system_memory_actual_used_pct')
OBJECT_ID = 'HOST'
CONTRACT = 'easyops.api.event_center.alert_rule.'
STAMP = time.strftime('%Y%m%d%H%M%S')
FAILS = []
INFO = []            # 实测到的接口行为（给回流清单用），最后统一打印


def check(name, cond, detail=u""):
    print(u"  %s  %s%s" % (u"ok   " if cond else u"FAIL ", name, (u"  ← " + detail) if (detail and not cond) else u""))
    if not cond:
        FAILS.append(name)
    return cond


def note(text):
    INFO.append(text)
    print(u"  ·    " + text)


def section(title):
    print(u"\n== %s" % title)


# --- 部署根：优先调用方设的 API_CLI_DEPLOYMENT_ROOT；否则用 <仓库根>/.api-orchestrator（主工作区）；都没有就停下 ---
DEPLOY_ROOT = os.environ.get('API_CLI_DEPLOYMENT_ROOT') or os.path.join(REPO, '.api-orchestrator')
if not os.path.isdir(os.path.join(DEPLOY_ROOT, 'env.d')):
    raise SystemExit(u"找不到部署根 %s：在 worktree 里跑时请设 API_CLI_DEPLOYMENT_ROOT=<主工作区>/.api-orchestrator" % DEPLOY_ROOT)
ENV = dict(os.environ, API_CLI_ENV=os.environ.get('E2E_ENV', '172.30.0.232'), API_CLI_DEPLOYMENT_ROOT=DEPLOY_ROOT)
for k in ("API_CLI_USER", "API_CLI_AUTH_D", "API_CLI_ENV_FILE", "API_CLI_PLATFORMS_DIR", "API_CLI_DEPLOYMENT"):
    ENV.pop(k, None)


def cli(spec, *args, **kw):
    # cwd 固定在仓库根；部署根经 API_CLI_DEPLOYMENT_ROOT 显式传给 run.sh
    p = subprocess.run(["bash", RUN_SH, "--spec", spec] + list(args), env=ENV, cwd=REPO,
                       capture_output=True, text=True, timeout=300)
    if kw.get('check_rc', True) and p.returncode != 0:
        raise SystemExit(u"api-cli 失败：%s %s\n%s" % (os.path.basename(spec), " ".join(args)[:300], (p.stderr or p.stdout)[:800]))
    return p


def ec(resource, verb, contract, *args, **kw):
    return cli(SPEC_EC, resource, verb, "--giraffe-contract-name", CONTRACT + contract, *args, **kw)


def asvc(resource, verb, *args, **kw):
    return cli(SPEC_AS, resource, verb, *args, **kw)


def rows(p):
    # 分页输出：stdout 每行一个对象；空结果 stdout 为空
    return [json.loads(l) for l in p.stdout.splitlines() if l.strip()]


def one(p):
    # 单对象响应：整份 JSON（{code, codeExplain, error, data}）
    return json.loads(p.stdout)


def meta(p):
    for l in p.stderr.splitlines():
        if l.strip().startswith('{'):
            try:
                return json.loads(l).get('_meta')
            except ValueError:
                pass
    return None


def err_text(p):
    return (p.stderr or p.stdout).strip()[:400]


def list_all(resource, verb, contract, fields=None):
    body = {"page": 1, "pageSize": 3000}
    if fields:
        body["fields"] = fields
    p = ec(resource, verb, contract, "--body", json.dumps(body))
    return rows(p), meta(p)


def find_by_name(resource, verb, contract, name):
    u"""按名称找策略：返回 (条目 或 None, 同名条数)。"""
    p = ec(resource, verb, contract, "--body", json.dumps({"page": 1, "pageSize": 50, "query": {"name": name}}, ensure_ascii=False))
    hit = [r for r in rows(p) if r.get("name") == name]
    return (hit[0] if hit else None), len(hit)


def without(d, *keys):
    return dict([(k, v) for k, v in d.items() if k not in keys and not k.startswith("_")])


STRATEGIES = [  # (resource, 列表的 verb, 列表的契约名, 通用删除时的 type)
    ("cmdb_instances_strategy", "list", "ListCmdbInstancesStrategy", "cmdbInstancesStrategy"),
    ("alert_condition_strategy", "list", "ListAlertConditionStrategy", "alertConditionStrategy"),
    ("alert_metric_fill_strategy", "search", "SearchAlertMetricFillStrategy", "alertMetricFillStrategy"),
    ("alert_notify_strategy", "list", "ListAlertNotifyStrategy", "alertNotifyStrategy"),
    ("alert_group_strategy", "list", "ListAlertGroupStrategy", "alertGroupStrategy"),
    ("alert_notify_block_strategy", "list", "ListAlertNotifyBlockStrategy", "alertNotifyBlockStrategy"),
    ("alert_notify_inhibit_strategy", "list", "ListAlertNotifyInhibitStrategy", "alertNotifyInhibitStrategy"),
]
RELATIONS = [  # 规则 get 返回的驼峰键 ↔ 通用删除的 type
    ("cmdbInstancesStrategies", "cmdbInstancesStrategy"),
    ("alertConditionStrategies", "alertConditionStrategy"),
    ("alertNotifyStrategies", "alertNotifyStrategy"),
    ("alertMetricFillStrategies", "alertMetricFillStrategy"),
]
RULE_FIELDS = ["instanceId", "name", "objectId", "enabled", "priority", "description"]


def rule_search(fields=None, query=None):
    body = {"page": 1, "pageSize": 3000}
    if fields:
        body["fields"] = fields
    if query:
        body["query"] = query
    return rows(ec("alert_rule", "search", "SearchAlertRule", "--body", json.dumps(body, ensure_ascii=False)))


def groups():
    p = asvc("notify_group_strategy", "search", "--body", json.dumps({"page": 1, "page_size": 3000, "query": {}}))
    return rows(p), meta(p)


def history_records():
    u"""_EVENT_METRIC_THRESHOLD_HISTORY 里名称以 PREFIX 开头的记录：[(实例ID, 名称)]。通知策略每次 update 都会写一条旧版本进来。"""
    p = cli(SPEC_CMDB, "object_instance", "search", "_EVENT_METRIC_THRESHOLD_HISTORY", "--body",
            json.dumps({"fields": ["instanceId", "name"], "page": 1, "page_size": 1000, "query": {"name": {"$like": PREFIX + "%"}}}, ensure_ascii=False), check_rc=False)
    return [(r["instanceId"], r.get("name", "")) for r in rows(p) if (r.get("name") or u"").startswith(PREFIX)]


def snapshot():
    u"""目标环境现有的实例 ID 集合（规则 + 七类策略 + 通知组），写入前后各取一次做对比。
    走 CMDB 的实例检索而不走事件中心的列表接口：清理用的安全网不能依赖被测对象（2026-12-31 实测过一条 fillType 为空的
    告警丰富策略会让 alert_metric_fill_strategy search 整个接口 500）。"""
    snap = {}
    for model in ["ALERT_RULE"] + [s[0].upper() for s in STRATEGIES] + ["_EVENT_NOTIFY_GROUP_STRATEGY"]:
        p = cli(SPEC_CMDB, "object_instance", "search", model, "--body",
                json.dumps({"fields": ["instanceId", "name"], "page": 1, "page_size": 1000}), check_rc=False)
        if p.returncode != 0:
            print(u"  ⚠ CMDB 检索 %s 失败：%s" % (model, err_text(p)[:200]))
            snap[model] = {}
            continue
        snap[model] = dict((r["instanceId"], r.get("name", "")) for r in rows(p))
    return snap


def e2e_objects(snap):
    u"""snap 里名字以 PREFIX 开头的对象：[(模型, 实例ID, 名称)]。"""
    found = []
    for model, ids in snap.items():
        for iid, name in ids.items():
            if (name or u"").startswith(PREFIX):
                found.append((model, iid, name))
    return sorted(found)


def delete_strategy(type_name, iid):
    return ec("alert_rule_strategy", "delete", "DeleteStrategy", type_name, iid, "--yes", check_rc=False)


def sweep(snap):
    u"""删掉目标环境里残留的 PREFIX 对象：先删规则，再删策略，最后删通知组；删完回读确认。
    snap 的模型名是 CMDB 模型 ID（大写）；通用删除的 type 按模型对上。"""
    type_of = dict((resource.upper(), type_name) for resource, _v, _c, type_name in STRATEGIES)
    left = e2e_objects(snap)
    if not left:
        print(u"  没有残留的 %s 开头的对象" % PREFIX)
        return
    print(u"  清理残留的 %d 个对象：%s" % (len(left), [n for _m, _i, n in left]))
    for model, iid, _n in left:
        if model == "ALERT_RULE":
            p = ec("alert_rule", "delete", "DeleteAlertRule", iid, "--yes", check_rc=False)
            print(u"  删规则 %s → exit %s %s" % (iid, p.returncode, err_text(p) if p.returncode else u""))
    for model, iid, _n in left:
        if model in type_of:
            p = delete_strategy(type_of[model], iid)
            print(u"  删策略 %s %s → exit %s %s" % (type_of[model], iid, p.returncode, err_text(p) if p.returncode else u""))
    for model, iid, _n in left:
        if model == "_EVENT_NOTIFY_GROUP_STRATEGY":
            p = asvc("notify_group_strategy", "delete", iid, "--yes", check_rc=False)
            print(u"  删通知组 %s → exit %s %s" % (iid, p.returncode, err_text(p) if p.returncode else u""))
    hist = history_records()
    if hist:
        cli(SPEC_CMDB, "object_instance", "delete", "_EVENT_METRIC_THRESHOLD_HISTORY", "--instanceIds", ";".join(i for i, _n in hist), "--yes")
        print(u"  删通知策略历史版本记录 %d 条 → 剩 %d 条" % (len(hist), len(history_records())))
    after = e2e_objects(snapshot())
    if after:
        print(u"  🔴 清理后仍有残留：%s" % after)
        return False
    print(u"  残留已清理干净")
    return True


def rel_counts(g):
    return [len(g.get(k) or []) for k, _t in RELATIONS]


def rel_ids(g, key):
    return [x.get("instanceId") for x in g.get(key) or []]


def main():
    section(u"0. 连通与基线（环境 %s）" % ENV['API_CLI_ENV'])
    before = snapshot()
    for model, ids in before.items():
        print(u"  %s：%d 条" % (model, len(ids)))
    left = e2e_objects(before)
    if left:
        if not SWEEP:
            raise SystemExit(u"目标环境里已有 %s 开头的对象（上次运行没清理干净？）：%s\n确认后加 --sweep 先清理再跑" % (
                PREFIX, [n for _m, _i, n in left]))
        sweep(before)
        before = snapshot()

    created = {"strategies": [], "rules": [], "groups": []}       # 供清理用
    try:
        # ================= 只读 =================
        section(u"1. 只读接口：规则检索与详情（目标环境现有的规则只读不改）")
        p = ec("alert_rule", "search", "SearchAlertRule", "--body", json.dumps({"page": 1, "pageSize": 3, "fields": RULE_FIELDS}))
        rules = rows(p)
        check(u"alert_rule search：exit 0，_meta.total=%s = 基线 %d" % (meta(p), len(before["ALERT_RULE"])),
              p.returncode == 0 and (meta(p) or {}).get("total") == len(before["ALERT_RULE"]), u"rows=%d total=%s" % (len(rules), meta(p)))
        if rules:
            d = one(ec("alert_rule", "get", "GetAlertRule", rules[0]["instanceId"]))
            data = d.get("data") or {}
            rel_keys = [k for k in data if k.endswith("Strategies") and k != "disabledStrategies"]
            check(u"alert_rule get「%s」：code=%s，带 %d 个策略键（%s）" % (rules[0]["name"], d.get("code"), len(rel_keys), u",".join(sorted(rel_keys))),
                  d.get("code") == 0 and sorted(rel_keys) == sorted([k for k, _t in RELATIONS] + ["alertGroupStrategies", "alertNotifyBlockStrategies", "alertNotifyInhibitStrategies"]))
            note(u"get 成功响应的顶层键：%s（codeExplain=%r error=%r）" % (sorted(d.keys()), d.get("codeExplain"), d.get("error")))
        p = ec("alert_rule", "get", "GetAlertRule", "0000000000000", check_rc=False)
        check(u"alert_rule get 不存在的 ID：非 0 退出", p.returncode != 0)
        note(u"get 不存在的规则：%s" % err_text(p))
        p = cli(SPEC_EC, "alert_rule", "get", "0000000000000", check_rc=False)
        note(u"不带 --giraffe-contract-name：%s" % err_text(p))
        p = ec("alert_rule", "get", "GetAlertRule@1.0.3", "0000000000000", check_rc=False)
        note(u"契约名带版本（GetAlertRule@1.0.3）：%s" % err_text(p))

        section(u"2. 只读接口：七类策略的列表、通知组检索")
        totals = {}
        for resource, verb, contract, _t in STRATEGIES:
            p = ec(resource, verb, contract, "--body", json.dumps({"page": 1, "pageSize": 3000}))
            items = rows(p)
            totals[resource] = len(items)
            check(u"%s %s：exit 0，%d 条（CMDB 基线 %d）" % (resource, verb, len(items), len(before[resource.upper()])),
                  p.returncode == 0 and len(items) == len(before[resource.upper()]))
        p = ec("alert_condition_strategy", "list", "ListAlertConditionStrategy", "--all", "--body", json.dumps({"page": 1, "pageSize": 1}))
        check(u"alert_condition_strategy list --all（pageSize=1）：行数 %d = _meta.total %s" % (len(rows(p)), meta(p)),
              len(rows(p)) == totals["alert_condition_strategy"] and (meta(p) or {}).get("total") == totals["alert_condition_strategy"])
        p = ec("alert_condition_strategy", "list", "ListAlertConditionStrategy", "--body", json.dumps({"page": 1, "pageSize": 1, "fields": ["instanceId", "name"]}))
        item0 = rows(p)[0] if rows(p) else {}
        note(u"alert_condition_strategy list 给 fields=[instanceId,name]：返回项有 %d 个键，alertInterval=%r conditionsOperator=%r（没列出的字段是占位值）"
             % (len(item0), item0.get("alertInterval"), item0.get("conditionsOperator")))
        items, m = groups()
        check(u"notify_group_strategy search（query:{}）：exit 0，%d 条" % len(items), len(items) == len(before["_EVENT_NOTIFY_GROUP_STRATEGY"]))
        p = asvc("notify_group_strategy", "search", "--body", json.dumps({"page": 1, "page_size": 5}), check_rc=False)
        note(u"notify_group_strategy search 不带 query：exit %s，%s" % (p.returncode, err_text(p) or u"响应体为空"))
        p = asvc("notify_group_strategy", "get", "0000000000000", check_rc=False)
        note(u"notify_group_strategy get 不存在的 ID：%s" % err_text(p))

        # ================= 写：监控目标 =================
        section(u"3. 监控目标（cmdb_instances_strategy）：create → list 回读 → update 改监控范围 → 回读")
        target_name = u"%s-监控目标-%s" % (PREFIX, STAMP)
        target_body = {"name": target_name, "objectId": OBJECT_ID, "instances": {"objectId": OBJECT_ID, "type": "all", "query": {}}}
        d = one(ec("cmdb_instances_strategy", "create", "CreateCmdbInstancesStrategy", "--yes", "--body", json.dumps(target_body, ensure_ascii=False)))
        target_id = (d.get("data") or {}).get("instanceId")
        check(u"create：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0 and target_id)
        created["strategies"].append(("cmdbInstancesStrategy", target_id))
        note(u"监控目标 create 成功响应的顶层键：%s" % sorted(d.keys()))
        item, n = find_by_name("cmdb_instances_strategy", "list", "ListCmdbInstancesStrategy", target_name)
        check(u"list 按名称回读：1 条，objectId=%s instances=%s" % ((item or {}).get("objectId"), json.dumps((item or {}).get("instances"), ensure_ascii=False)),
              n == 1 and item.get("objectId") == OBJECT_ID and item["instances"]["type"] == "all")
        p = ec("cmdb_instances_strategy", "create", "CreateCmdbInstancesStrategy", "--yes", "--body", json.dumps(target_body, ensure_ascii=False), check_rc=False)
        check(u"create 重名：非 0 退出", p.returncode != 0)
        note(u"监控目标重名：%s" % err_text(p))
        hosts = rows(cli(SPEC_CMDB, "object_instance", "search", OBJECT_ID, "--body", json.dumps({"fields": ["instanceId"], "page": 1, "page_size": 1})))
        host_id = hosts[0]["instanceId"] if hosts else None
        if host_id:
            d = one(ec("cmdb_instances_strategy", "update", "UpdateCmdbInstancesStrategy", "--yes", "--body", json.dumps(
                {"instanceId": target_id, "name": target_name, "objectId": OBJECT_ID,
                 "instances": {"objectId": OBJECT_ID, "type": "constant", "query": {"instanceId": {"$in": [host_id]}}}}, ensure_ascii=False)))
            item, n = find_by_name("cmdb_instances_strategy", "list", "ListCmdbInstancesStrategy", target_name)
            inst = (item or {}).get("instances") or {}
            check(u"update 改监控范围（all → constant %s）：code=%s，回读 type=%s" % (host_id, d.get("code"), inst.get("type")),
                  d.get("code") == 0 and inst.get("type") == "constant" and inst.get("query", {}).get("instanceId", {}).get("$in") == [host_id])
        else:
            note(u"目标环境没有 HOST 实例，监控目标的 update 与通知调试没有做")

        # ================= 写：告警条件 =================
        section(u"4. 告警条件（alert_condition_strategy）：create → list 回读 → update 改收敛时间 → 回读")
        cond_name = u"%s-告警条件-%s" % (PREFIX, STAMP)
        cond_body = {
            "name": cond_name, "objectId": OBJECT_ID, "conditionType": "metricThreshold", "conditionsOperator": "or",
            "description": u"端到端测试", "alertInterval": 60, "alertTimeout": 0,
            "multiConditions": [{"metricName": METRIC, "mode": "static", "type": "bigger_than", "detectWindow": 3, "alertCount": 3, "recoverCount": 1,
                                 "alertDims": [], "comparators": [{"level": "warning", "type": "bigger_than", "threshold": 100, "displayThreshold": 10000,
                                                                     "displayUnit": "percent(100)", "tolerance": 0, "params": []}],
                                 "templates": {"originContentTemplate": u"E2ECLI 写在指标上的模板"}}],
            "templates": {"originContentTemplate": u"{{metricName}} 当前值 {{metricValue}}，{{metricDirection}} 阈值 {{metricThreshold}}（E2ECLI）"},
            "suggestion": u"E2ECLI 处理建议", "eventFilterType": "all",
            "eventFilterQuery": {"type": "filter", "filter": {"conditionGroup": [{"conditionList": []}]}},
            "effectiveTime": {"type": "static", "static": {"dayOfWeek": [0, 1, 2, 3, 4, 5, 6], "dayStartTime": "00:00:00", "dayEndTime": "23:59:59"}},
        }
        d = one(ec("alert_condition_strategy", "create", "CreateAlertConditionStrategy", "--yes", "--body", json.dumps(cond_body, ensure_ascii=False)))
        cond_id = (d.get("data") or {}).get("instanceId")
        check(u"create：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0 and cond_id)
        created["strategies"].append(("alertConditionStrategy", cond_id))
        item, n = find_by_name("alert_condition_strategy", "list", "ListAlertConditionStrategy", cond_name)
        mc = (item.get("multiConditions") or [{}])[0]
        check(u"list 按名称回读：1 条，version=%s alertInterval=%s 指标=%s 阈值=%s 策略级模板在=%s" % (
            item.get("version"), item.get("alertInterval"), mc.get("metricName"), (mc.get("comparators") or [{}])[0].get("threshold"),
            bool((item.get("templates") or {}).get("originContentTemplate"))),
            n == 1 and item.get("version") == 1 and item.get("alertInterval") == 60 and mc.get("metricName") == METRIC
            and (mc.get("comparators") or [{}])[0].get("threshold") == 100 and bool((item.get("templates") or {}).get("originContentTemplate")))
        check(u"create 丢掉了写在单个指标上的模板（multiConditions[0].templates 为空）", not mc.get("templates"), json.dumps(mc.get("templates"), ensure_ascii=False))
        # 模型里 multiConditions 的结构体定义（只读取自目标环境的模型详情）：没有 templates 子字段，所以指标级模板存不进去
        model = one(cli(SPEC_CMDB, "object_model", "detail", "ALERT_CONDITION_STRATEGY", "--ignoreAttrPermission=true")).get("data") or {}
        mc_attr = [a for a in model.get("attrList") or [] if a.get("id") == "multiConditions"]
        sub_ids = [s.get("id") for s in ((mc_attr[0].get("value") or {}).get("struct_define") or [])] if mc_attr else []
        note(u"目标环境 ALERT_CONDITION_STRATEGY.multiConditions 的结构体子字段：%s（唯一索引 %s）" % (
            sub_ids, json.dumps([i.get("propertyIds") for i in model.get("indexList") or [] if i.get("unique")])))
        check(u"模型的 multiConditions 结构体没有 templates 子字段", bool(sub_ids) and "templates" not in sub_ids, sub_ids)
        note(u"list 回读时补齐的指标信息：metricDisplayName=%r metricUnit=%r dataType=%r；comparators[0].levelNumber=%r" % (
            mc.get("metricDisplayName"), mc.get("metricUnit"), mc.get("dataType"), (mc.get("comparators") or [{}])[0].get("levelNumber")))
        p = ec("alert_condition_strategy", "create", "CreateAlertConditionStrategy", "--yes", "--body", json.dumps(cond_body, ensure_ascii=False), check_rc=False)
        check(u"create 重名：非 0 退出", p.returncode != 0)
        note(u"告警条件重名：%s" % err_text(p))
        body = without(item, "instanceId", "name", "objectId")
        body.update({"instanceId": cond_id, "name": cond_name, "objectId": OBJECT_ID, "alertInterval": 30})
        body["multiConditions"] = [dict(without(mc, "dims", "dataType"), templates={"originContentTemplate": u"E2ECLI 写在指标上的模板"})]
        d = one(ec("alert_condition_strategy", "update", "UpdateAlertConditionStrategy", "--yes", "--body", json.dumps(body, ensure_ascii=False)))
        check(u"update（整体提交，改 alertInterval，并在指标上带 templates）：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0)
        item2, n = find_by_name("alert_condition_strategy", "list", "ListAlertConditionStrategy", cond_name)
        mc2 = (item2.get("multiConditions") or [{}])[0]
        check(u"update 后回读：alertInterval 60 → %s，version 1 → %s，策略级模板=%s" % (
            item2.get("alertInterval"), item2.get("version"), ((item2.get("templates") or {}).get("originContentTemplate"))),
            item2.get("alertInterval") == 30 and item2.get("version") == 2 and bool((item2.get("templates") or {}).get("originContentTemplate")))
        raw = rows(cli(SPEC_CMDB, "object_instance", "search", "ALERT_CONDITION_STRATEGY", "--body", json.dumps(
            {"fields": ["instanceId", "multiConditions"], "page": 1, "page_size": 5, "query": {"instanceId": cond_id}})))
        raw_mc = ((raw[0].get("multiConditions") or [{}])[0] if raw else {})
        check(u"update 原样提交了指标级 templates，但 CMDB 里存不下（原始实例的 multiConditions[0] 没有 templates 键；键=%s）" % sorted(raw_mc.keys()),
              bool(raw) and "templates" not in raw_mc)
        note(u"指标级模板：create 的映射丢掉它；update 原样写入后 CMDB 实例里也没有（模型结构体没有这个子字段）——「或」策略只能用策略级 templates")
        cond_item = item2

        # ================= 写：通知策略 =================
        section(u"5. 通知策略（alert_notify_strategy）：create → list 回读 → update 改内容模板 → 回读")
        notify_name = u"%s-通知策略-%s" % (PREFIX, STAMP)
        notify_body = {
            "name": notify_name, "objectId": OBJECT_ID, "repeatInterval": 0, "eventFilterType": "all", "description": u"端到端测试",
            "eventFilterQuery": {"type": "filter", "filter": {"conditionGroup": [{"conditionList": []}]}},
            "effectiveTime": {"type": "static", "static": {"dayOfWeek": [0, 1, 2, 3, 4, 5, 6], "dayStartTime": "00:00:00", "dayEndTime": "23:59:59"}},
            "notifyConfigs": [{"level": "warning", "methods": [], "receivers": [], "receiverGroups": [], "receiverStrategyList": [], "receiverRelations": []}],
            "templates": {"contentTemplate": u"E2ECLI 告警 {{target}} {{originContent}}", "recoveryContentTemplate": u"E2ECLI 解除 {{target}}"},
        }
        d = one(ec("alert_notify_strategy", "create", "CreateAlertNotifyStrategy", "--yes", "--body", json.dumps(notify_body, ensure_ascii=False)))
        notify_id = (d.get("data") or {}).get("instanceId")
        check(u"create：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0 and notify_id)
        created["strategies"].append(("alertNotifyStrategy", notify_id))
        item, n = find_by_name("alert_notify_strategy", "list", "ListAlertNotifyStrategy", notify_name)
        nc0 = (item.get("notifyConfigs") or [{}])[0]
        check(u"list 按名称回读：1 条，eventFilterType=%s，notifyConfigs=%s" % (item.get("eventFilterType"), json.dumps(item.get("notifyConfigs"), ensure_ascii=False)),
              n == 1 and item.get("eventFilterType") == "all" and len(item.get("notifyConfigs") or []) == 1 and not nc0.get("methods"))
        note(u"通知策略 create 时 notifyConfigs 给了 methods/receivers/receiverGroups/receiverStrategyList/receiverRelations 五个空数组，回读只剩 %s（空数组不落库）" % json.dumps(item.get("notifyConfigs"), ensure_ascii=False))
        body = without(item, "instanceId", "name", "objectId", "alert_rules", "alert_group_rules")
        body.update({"instanceId": notify_id, "name": notify_name, "objectId": OBJECT_ID})
        body["templates"] = dict(body.get("templates") or {}, contentTemplate=u"E2ECLI 改过的告警内容 {{target}}")
        d = one(ec("alert_notify_strategy", "update", "UpdateAlertNotifyStrategy", "--yes", "--body", json.dumps(body, ensure_ascii=False)))
        check(u"update：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0)
        item2, n = find_by_name("alert_notify_strategy", "list", "ListAlertNotifyStrategy", notify_name)
        check(u"update 后回读：contentTemplate=%s" % ((item2.get("templates") or {}).get("contentTemplate")),
              (item2.get("templates") or {}).get("contentTemplate") == u"E2ECLI 改过的告警内容 {{target}}")
        notify_item = item2

        # ================= 写：告警丰富（资源信息丰富）=================
        section(u"6. 告警丰富（alert_metric_fill_strategy，resourceInfo）：create → search 回读 → update 改 label → 回读")
        fill_name = u"%s-告警丰富-%s" % (PREFIX, STAMP)
        fill_body = {"name": fill_name, "objectId": OBJECT_ID, "description": u"端到端测试", "fillType": "resourceInfo", "eventFilterType": "all",
                     "eventFilterQuery": {"type": "filter", "filter": {"conditionGroup": [{"conditionList": []}]}},
                     "fields": [{"id": "e2ecli_name", "type": "alertResourceRelation", "key": "name", "label": u"E2ECLI 名称"}],
                     "match": [], "type": "", "relatedResourceId": "", "metrics": [], "metricDims": [], "order": [], "limit": -1}
        # 必填校验的实际表现：流程里三条检查都用 has() 判断键是否存在，键不存在时表达式本身报错
        def fill_probe(tag, mutate):
            bad = dict(fill_body, name=fill_name + u"-" + tag)
            mutate(bad)
            p = ec("alert_metric_fill_strategy", "create", "CreateAlertMetricFillStrategy", "--yes", "--body", json.dumps(bad, ensure_ascii=False), check_rc=False)
            if p.returncode == 0:
                created["strategies"].append(("alertMetricFillStrategy", (one(p).get("data") or {}).get("instanceId")))
            note(u"告警丰富 create %s：exit %s %s" % (tag, p.returncode, err_text(p) if p.returncode else u"（被接受，已建出）"))
            return p

        def drop(key):
            return lambda b: b.pop(key)

        def put(**kw):   # 改几个键（不要叫 set：会遮蔽内建的 set）
            return lambda b: b.update(kw)

        p = fill_probe(u"缺fillType", drop("fillType"))
        check(u"create 缺 fillType：非 0 退出", p.returncode != 0)
        # 🔴不要再试 fillType 为空串：2026-12-31 实测它能建出来，但会让 alert_metric_fill_strategy search 整个接口 500
        #   （列表流程对 data.fillType 取值报 undefined field），直到把那条策略删掉才恢复。见文末 note。
        note(u"【不要再试】告警丰富 create fillType 给空串：exit 0 能建出来（接口不校验取值），但此后 alert_metric_fill_strategy search "
             u"对所有人都返回 HTTP 500 {code:100010, ERR_UNKNOWN, “cel exec err: undefined field 'data.fillType'”}，删掉那条策略才恢复（2026-12-31 第一次运行实测，已清理）")
        p = fill_probe(u"metric缺metrics", lambda b: (b.update(fillType="metric"), b.pop("metrics")))
        check(u"create fillType=metric 缺 metrics：非 0 退出", p.returncode != 0)
        p = fill_probe(u"metric且metrics为空", put(fillType="metric", metrics=[]))
        check(u"create fillType=metric 且 metrics=[]：非 0 退出（metrics不能为空）", p.returncode != 0)
        p = fill_probe(u"metric缺type", (lambda b: (b.update(fillType="metric", metrics=[{"metricName": METRIC}]), b.pop("type"))))
        check(u"create fillType=metric 缺 type：非 0 退出", p.returncode != 0)
        p = fill_probe(u"relation缺relatedResourceId", put(fillType="metric", metrics=[{"metricName": METRIC}], type="relation", relatedResourceId=""))
        check(u"create type=relation 缺 relatedResourceId：非 0 退出（relatedResourceId不能为空）", p.returncode != 0)
        d = one(ec("alert_metric_fill_strategy", "create", "CreateAlertMetricFillStrategy", "--yes", "--body", json.dumps(fill_body, ensure_ascii=False)))
        fill_id = (d.get("data") or {}).get("instanceId")
        check(u"create：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0 and fill_id)
        created["strategies"].append(("alertMetricFillStrategy", fill_id))
        item, n = find_by_name("alert_metric_fill_strategy", "search", "SearchAlertMetricFillStrategy", fill_name)
        check(u"search 按名称回读：1 条，fillType=%s fields=%s" % (item.get("fillType"), json.dumps(item.get("fields"), ensure_ascii=False)),
              n == 1 and item.get("fillType") == "resourceInfo" and (item.get("fields") or [{}])[0].get("key") == "name")
        body = dict(fill_body, fields=[{"id": "e2ecli_name", "type": "alertResourceRelation", "key": "name", "label": u"E2ECLI 改过的名称"}])
        d = one(ec("alert_metric_fill_strategy", "update", "UpdateAlertMetricFillStrategy", fill_id, "--yes", "--body", json.dumps(body, ensure_ascii=False)))
        check(u"update：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0)
        item2, n = find_by_name("alert_metric_fill_strategy", "search", "SearchAlertMetricFillStrategy", fill_name)
        check(u"update 后回读：label=%s" % ((item2.get("fields") or [{}])[0].get("label")), (item2.get("fields") or [{}])[0].get("label") == u"E2ECLI 改过的名称")

        # ================= 写：规则 =================
        section(u"7. 规则（alert_rule）：create（不启用）→ get 回读 → update → 回读 → enable 切换")
        rule_name = u"%s-规则-%s" % (PREFIX, STAMP)
        rule_body = {"name": rule_name, "objectId": OBJECT_ID, "monitorResourceName": OBJECT_ID, "enabled": False, "priority": 100,
                     "description": u"端到端测试", "disabledStrategies": [], "whiteList": [],
                     "cmdb_instances_strategies": [target_id], "alert_condition_strategies": [cond_id], "alert_notify_strategies": [notify_id],
                     "alert_metric_fill_strategies": [fill_id], "alert_group_strategies": [], "alert_notify_block_strategies": [],
                     "alert_notify_inhibit_strategies": []}
        bad = dict(rule_body)
        del bad["priority"]
        p = ec("alert_rule", "create", "CreateAlertRule", "--yes", "--body", json.dumps(bad, ensure_ascii=False), check_rc=False)
        check(u"create 缺 priority：非 0 退出", p.returncode != 0)
        note(u"规则缺 priority：%s" % err_text(p))
        for key in ("name", "objectId"):
            bad = dict(rule_body)
            del bad[key]
            p = ec("alert_rule", "create", "CreateAlertRule", "--yes", "--body", json.dumps(bad, ensure_ascii=False), check_rc=False)
            check(u"create 缺 %s：非 0 退出" % key, p.returncode != 0)
            note(u"规则缺 %s：%s" % (key, err_text(p)))
        check(u"缺 priority 的 create 没有建出规则", not [r for r in rule_search(RULE_FIELDS, {"name": rule_name})])
        d = one(ec("alert_rule", "create", "CreateAlertRule", "--yes", "--body", json.dumps(rule_body, ensure_ascii=False)))
        rule_id = (d.get("data") or {}).get("instanceId")
        check(u"create：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0 and rule_id)
        created["rules"].append(rule_id)
        g = one(ec("alert_rule", "get", "GetAlertRule", rule_id)).get("data") or {}
        check(u"get 回读：name=%s enabled=%s priority=%s，关系 = 监控目标%s / 条件%s / 通知%s / 丰富%s" % (
            g.get("name"), g.get("enabled"), g.get("priority"), rel_ids(g, "cmdbInstancesStrategies"), rel_ids(g, "alertConditionStrategies"),
            rel_ids(g, "alertNotifyStrategies"), rel_ids(g, "alertMetricFillStrategies")),
            g.get("name") == rule_name and g.get("enabled") is False and g.get("priority") == 100 and g.get("objectId") == OBJECT_ID
            and rel_ids(g, "cmdbInstancesStrategies") == [target_id] and rel_ids(g, "alertConditionStrategies") == [cond_id]
            and rel_ids(g, "alertNotifyStrategies") == [notify_id] and rel_ids(g, "alertMetricFillStrategies") == [fill_id])
        p = ec("alert_rule", "create", "CreateAlertRule", "--yes", "--body", json.dumps(rule_body, ensure_ascii=False), check_rc=False)
        check(u"create 重名：非 0 退出", p.returncode != 0)
        note(u"规则重名：%s" % err_text(p))
        found = [r for r in rule_search(RULE_FIELDS, {"name": rule_name}) if r.get("name") == rule_name]
        check(u"search 按名称能查到新规则（1 条）", len(found) == 1 and found[0]["instanceId"] == rule_id)
        d = one(ec("alert_rule", "update", "UpdateAlertRule", rule_id, "--yes", "--body", json.dumps(dict(rule_body, description=u"E2ECLI 改过的描述"), ensure_ascii=False)))
        check(u"update（整体提交，改 description）：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0)
        g2 = one(ec("alert_rule", "get", "GetAlertRule", rule_id)).get("data") or {}
        check(u"update 后回读：description=%s，四个关系的条数=%s" % (g2.get("description"), rel_counts(g2)),
              g2.get("description") == u"E2ECLI 改过的描述" and rel_counts(g2) == [1, 1, 1, 1])
        p = ec("alert_rule", "update", "UpdateAlertRule", rule_id, "--yes", "--body", json.dumps(
            {"name": rule_name, "objectId": OBJECT_ID, "priority": 100, "enabled": False, "description": u"E2ECLI 省略关系数组"}, ensure_ascii=False), check_rc=False)
        g3 = one(ec("alert_rule", "get", "GetAlertRule", rule_id)).get("data") or {}
        note(u"update 省略七个关系数组：exit %s %s；之后 get 四个关系的条数=%s" % (p.returncode, err_text(p) if p.returncode else u"", rel_counts(g3)))
        empty = dict(rule_body)
        for k in ("cmdb_instances_strategies", "alert_condition_strategies", "alert_notify_strategies", "alert_metric_fill_strategies",
                  "alert_group_strategies", "alert_notify_block_strategies", "alert_notify_inhibit_strategies"):
            empty[k] = []
        p = ec("alert_rule", "update", "UpdateAlertRule", rule_id, "--yes", "--body", json.dumps(empty, ensure_ascii=False), check_rc=False)
        g3b = one(ec("alert_rule", "get", "GetAlertRule", rule_id)).get("data") or {}
        note(u"update 七个关系数组都给 []：exit %s %s；之后 get 四个关系的条数=%s（整体替换：给空数组就是解绑）" % (
            p.returncode, err_text(p) if p.returncode else u"", rel_counts(g3b)))
        check(u"update 给空数组会解绑全部策略（整体替换）", p.returncode == 0 and rel_counts(g3b) == [0, 0, 0, 0], rel_counts(g3b))
        d = one(ec("alert_rule", "update", "UpdateAlertRule", rule_id, "--yes", "--body", json.dumps(rule_body, ensure_ascii=False)))
        g4 = one(ec("alert_rule", "get", "GetAlertRule", rule_id)).get("data") or {}
        check(u"整体提交恢复：code=%s，四个关系=%s" % (d.get("code"), rel_counts(g4)), d.get("code") == 0 and rel_counts(g4) == [1, 1, 1, 1])
        d = one(ec("alert_rule", "enable", "EnableAlertRule", "--body", json.dumps({"instanceId": rule_id, "enabled": True})))
        g5 = one(ec("alert_rule", "get", "GetAlertRule", rule_id)).get("data") or {}
        check(u"enable true：code=%s data=%s；get enabled=%s，关系条数=%s" % (d.get("code"), d.get("data"), g5.get("enabled"), rel_counts(g5)),
              d.get("code") == 0 and g5.get("enabled") is True and rel_counts(g5) == [1, 1, 1, 1])
        d = one(ec("alert_rule", "enable", "EnableAlertRule", "--body", json.dumps({"instanceId": rule_id, "enabled": False})))
        g6 = one(ec("alert_rule", "get", "GetAlertRule", rule_id)).get("data") or {}
        check(u"enable false：code=%s；get enabled=%s" % (d.get("code"), g6.get("enabled")), d.get("code") == 0 and g6.get("enabled") is False)
        p = ec("alert_rule", "enable", "EnableAlertRule", "--body", json.dumps({"instanceId": "0000000000000", "enabled": True}), check_rc=False)
        note(u"enable 不存在的规则：exit %s %s" % (p.returncode, err_text(p)))

        # ================= 通知调试（告警服务，不落库）=================
        if host_id:
            section(u"8. 通知调试（notify_rule_debug preview，不落库）")
            body = {"objectId": OBJECT_ID, "alertRuleId": rule_id, "instanceId": host_id, "level": "warning", "selectMetric": METRIC,
                    "alertConditionStrategy": cond_item, "alertNotifyStrategy": notify_item, "alertMetricFillStrategies": []}
            p = asvc("notify_rule_debug", "preview", "--body", json.dumps(body, ensure_ascii=False), check_rc=False)
            if p.returncode == 0:
                dd = one(p).get("data") or {}
                check(u"preview：code=0，告警 / 解除内容都带 E2ECLI：%r / %r" % (dd.get("notifyContent"), dd.get("recoverContent")),
                      u"E2ECLI" in (dd.get("notifyContent") or u"") and u"E2ECLI" in (dd.get("recoverContent") or u""))
                note(u"preview 返回 data 的键：%s；alertCount=%s target=%r level=%r alertMetrics=%s" % (
                    sorted(dd.keys()), dd.get("alertCount"), dd.get("target"), dd.get("level"), json.dumps(dd.get("alertMetrics"), ensure_ascii=False)[:200]))
            else:
                check(u"preview：exit 0", False, err_text(p))
            g7 = one(ec("alert_rule", "get", "GetAlertRule", rule_id)).get("data") or {}
            check(u"通知调试后规则没有变化（enabled=%s，关系条数=%s）" % (g7.get("enabled"), rel_counts(g7)), g7.get("enabled") is False and rel_counts(g7) == [1, 1, 1, 1])

        # ================= 通知组（告警服务）=================
        section(u"9. 通知组（notify_group_strategy）：create → search / get 回读 → update 改描述 → 回读")
        group_name = u"%s-通知组-%s" % (PREFIX, STAMP)
        group_body = {"name": group_name, "objectId": OBJECT_ID, "description": u"端到端测试", "receiverFields": ["owner"],
                      "receiverPathList": [], "extendReceivers": ["easyops"], "extendReceiverGroups": []}
        p = asvc("notify_group_strategy", "create", "--yes", "--body", json.dumps({"objectId": OBJECT_ID}), check_rc=False)
        check(u"create 缺 name：非 0 退出", p.returncode != 0)
        note(u"通知组缺 name：%s" % err_text(p))
        d = one(asvc("notify_group_strategy", "create", "--yes", "--body", json.dumps(group_body, ensure_ascii=False)))
        group_id = (d.get("data") or {}).get("instanceId")
        check(u"create：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0 and group_id)
        created["groups"].append(group_id)
        note(u"通知组 create 成功响应的顶层键：%s" % sorted(d.keys()))
        items, m = groups()
        hit = [x for x in items if x.get("instanceId") == group_id]
        check(u"search 回读：1 条，objectId=%s receiverFields=%s extendReceivers=%s" % ((hit or [{}])[0].get("objectId"), (hit or [{}])[0].get("receiverFields"), (hit or [{}])[0].get("extendReceivers")),
              len(hit) == 1 and hit[0].get("receiverFields") == ["owner"] and hit[0].get("extendReceivers") == ["easyops"] and hit[0].get("objectId") == OBJECT_ID)
        dd = one(asvc("notify_group_strategy", "get", group_id))
        check(u"get 回读：code=%s，data 的键=%s" % (dd.get("code"), sorted((dd.get("data") or {}).keys())), dd.get("code") == 0 and (dd.get("data") or {}).get("name") == group_name)
        p = asvc("notify_group_strategy", "create", "--yes", "--body", json.dumps(group_body, ensure_ascii=False), check_rc=False)
        check(u"create 重名（同模型）：非 0 退出", p.returncode != 0)
        note(u"通知组重名：%s" % err_text(p))
        other = dict(group_body, objectId="SWITCH@ONEMODEL")       # 同名、不同模型
        p = asvc("notify_group_strategy", "create", "--yes", "--body", json.dumps(other, ensure_ascii=False), check_rc=False)
        if p.returncode == 0:
            created["groups"].append(one(p).get("data", {}).get("instanceId"))
            note(u"通知组：同名不同模型可以建（按 objectId + name 查重）")
            check(u"通知组重名检查按 name 全局查重（同名不同模型也拒绝）", False)
        else:
            check(u"通知组同名不同模型也被拒（按 name 全局查重，不分模型）", True)
            note(u"通知组同名不同模型：%s" % err_text(p))
        extra = dict(group_body, name=group_name + u"-多余字段", extra_field="x")
        p = asvc("notify_group_strategy", "create", "--yes", "--body", json.dumps(extra, ensure_ascii=False), check_rc=False)
        if p.returncode == 0:
            extra_id = one(p).get("data", {}).get("instanceId")
            created["groups"].append(extra_id)
            got = one(asvc("notify_group_strategy", "get", extra_id)).get("data") or {}
            note(u"通知组 create 带模型里没有的字段 extra_field：exit 0（被接受）；get 回读 data 的键=%s" % sorted(got.keys()))
        else:
            note(u"通知组 create 带模型里没有的字段：exit %s %s" % (p.returncode, err_text(p)))
        d = one(asvc("notify_group_strategy", "update", group_id, "--yes", "--body", json.dumps(dict(group_body, description=u"E2ECLI 改过的描述"), ensure_ascii=False)))
        check(u"update：code=%s，data=%s" % (d.get("code"), d.get("data")), d.get("code") == 0)
        dd = one(asvc("notify_group_strategy", "get", group_id)).get("data") or {}
        check(u"update 后回读：description=%s receiverFields=%s" % (dd.get("description"), dd.get("receiverFields")),
              dd.get("description") == u"E2ECLI 改过的描述" and dd.get("receiverFields") == ["owner"])
        p = asvc("notify_group_strategy", "update", group_id, "--yes", "--body", json.dumps({"name": group_name}, ensure_ascii=False), check_rc=False)
        dd = one(asvc("notify_group_strategy", "get", group_id)).get("data") or {}
        note(u"通知组 update 只给 name：exit %s %s；之后 get 的 receiverFields=%s extendReceivers=%s objectId=%r description=%r" % (
            p.returncode, err_text(p) if p.returncode else u"", dd.get("receiverFields"), dd.get("extendReceivers"), dd.get("objectId"), dd.get("description")))
        d = one(asvc("notify_group_strategy", "update", group_id, "--yes", "--body", json.dumps(group_body, ensure_ascii=False)))
        dd = one(asvc("notify_group_strategy", "get", group_id)).get("data") or {}
        check(u"整体提交恢复：receiverFields=%s extendReceivers=%s" % (dd.get("receiverFields"), dd.get("extendReceivers")),
              dd.get("receiverFields") == ["owner"] and dd.get("extendReceivers") == ["easyops"] and dd.get("objectId") == OBJECT_ID)

        # ================= 克隆 =================
        if not SKIP_CLONE:
            section(u"10. 克隆（alert_rule clone）：新规则与新策略都带 E2ECLI 前缀")
            suffix = u"-克隆"
            p = ec("alert_rule", "clone", "CloneAlertRule", "--body", json.dumps({"instanceId": rule_id, "suffix": suffix}, ensure_ascii=False), check_rc=False)
            if p.returncode == 0:
                new_id = (one(p).get("data") or {}).get("newInstanceId")
                check(u"clone：code=0，newInstanceId=%s" % new_id, bool(new_id))
                if new_id:
                    created["rules"].append(new_id)
                    gc = one(ec("alert_rule", "get", "GetAlertRule", new_id)).get("data") or {}
                    names = [[x.get("name") for x in gc.get(k) or []] for k, _t in RELATIONS]
                    check(u"克隆出的规则名=%s enabled=%s，四类策略名=%s" % (gc.get("name"), gc.get("enabled"), json.dumps(names, ensure_ascii=False)),
                          gc.get("name") == rule_name + suffix and names == [[target_name + suffix], [cond_name + suffix], [notify_name + suffix], [fill_name + suffix]])
                    for key, type_name in RELATIONS:
                        for x in gc.get(key) or []:
                            created["strategies"].append((type_name, x.get("instanceId")))
                    p = ec("alert_rule", "clone", "CloneAlertRule", "--body", json.dumps({"instanceId": rule_id, "suffix": suffix}, ensure_ascii=False), check_rc=False)
                    note(u"克隆重名（同样的 suffix 再克隆一次）：exit %s %s" % (p.returncode, err_text(p) if p.returncode else u""))
                    if p.returncode == 0:
                        extra = one(p).get("data", {}).get("newInstanceId")
                        note(u"重名克隆没有报错，多出一条规则 %s（已记入清理清单）" % extra)
                        ge = one(ec("alert_rule", "get", "GetAlertRule", extra)).get("data") or {}
                        created["rules"].append(extra)
                        for key, type_name in RELATIONS:
                            for x in ge.get(key) or []:
                                created["strategies"].append((type_name, x.get("instanceId")))
            else:
                check(u"clone：exit 0", False, err_text(p))

        # ================= 删除 =================
        section(u"11. 删除并回读：规则 → 策略（通用删除）→ 通知组")
        p = ec("alert_rule_strategy", "delete", "DeleteStrategy", "wrongType", "0000000000000", "--yes", check_rc=False)
        check(u"通用删除 type 非法：非 0 退出", p.returncode != 0)
        note(u"通用删除 type 非法：%s" % err_text(p))
        for rid in list(created["rules"]):
            d = one(ec("alert_rule", "delete", "DeleteAlertRule", rid, "--yes"))
            p2 = ec("alert_rule", "get", "GetAlertRule", rid, check_rc=False)
            check(u"删除规则 %s：code=%s data=%s；get 回读 exit %s" % (rid, d.get("code"), d.get("data"), p2.returncode), d.get("code") == 0 and p2.returncode != 0)
            note(u"删除后的规则 get：%s" % err_text(p2))
        g_after_rule_delete = None
        for type_name, sid in list(created["strategies"]):
            resource, verb, contract = [(r, v, c) for r, v, c, t in STRATEGIES if t == type_name][0]
            items, _m = list_all(resource, verb, contract, ["instanceId"])
            if g_after_rule_delete is None:
                g_after_rule_delete = True
                note(u"规则删除后它的策略实例仍在（共 %d 个待删），即删除规则不级联" % sum(1 for _t, s in created["strategies"] if s in [x.get("instanceId") for x in items]))
            d = one(delete_strategy(type_name, sid))
            items, _m = list_all(resource, verb, contract, ["instanceId"])
            check(u"删除策略 %s %s：code=%s data=%s；列表里已无此 ID" % (type_name, sid, d.get("code"), d.get("data")),
                  d.get("code") == 0 and sid not in [x.get("instanceId") for x in items])
        for gid in list(created["groups"]):
            d = one(asvc("notify_group_strategy", "delete", gid, "--yes"))
            p2 = asvc("notify_group_strategy", "get", gid, check_rc=False)
            check(u"删除通知组 %s：code=%s data=%s；get 回读 exit %s" % (gid, d.get("code"), d.get("data"), p2.returncode), d.get("code") == 0 and p2.returncode != 0)
            note(u"删除后的通知组 get：%s" % err_text(p2))
        created = {"strategies": [], "rules": [], "groups": []}
        # 通知策略每次 update 都会把旧版本写进 _EVENT_METRIC_THRESHOLD_HISTORY（唯一键 ruleId + version），删策略不会删它们——
        # 这里把本次留下的（名称以 PREFIX 开头）一并删掉并回读
        left_hist = history_records()
        if left_hist:
            cli(SPEC_CMDB, "object_instance", "delete", "_EVENT_METRIC_THRESHOLD_HISTORY", "--instanceIds", ";".join(i for i, _n in left_hist), "--yes")
        check(u"通知策略的历史版本记录已清理（本次留下 %d 条，删后 %d 条）" % (len(left_hist), len(history_records())), not history_records())
    except SystemExit as exc:                      # api-cli 意外失败：记为失败项，照常清理并做收尾断言
        check(u"脚本被意外中断", False, str(exc)[:600])
    except Exception as exc:                       # noqa
        import traceback
        check(u"脚本异常", False, u"%s: %s" % (type(exc).__name__, exc))
        traceback.print_exc()
    finally:
        if not KEEP:
            section(u"清理")
            try:
                snap = snapshot()
                if e2e_objects(snap):
                    if not sweep(snap):
                        FAILS.append(u"残留的 %s 对象没有清理干净" % PREFIX)
                else:
                    print(u"  没有需要清理的 %s 开头的对象" % PREFIX)
            except BaseException as exc:           # noqa
                FAILS.append(u"清理步骤本身出错：%s" % exc)
                print(u"  🔴 清理步骤出错：%s" % exc)
        else:
            print(u"\n--keep：测试对象保留在目标环境")

    section(u"12. 收尾断言：没有 E2ECLI 开头的对象；原有实例 ID 集合不变")
    after = snapshot()
    left_after = e2e_objects(after)
    check(u"目标环境里没有 %s 开头的对象" % PREFIX, not left_after, json.dumps(left_after, ensure_ascii=False)[:300])
    check(u"目标环境里没有 %s 开头的通知策略历史版本记录" % PREFIX, not history_records(), json.dumps(history_records(), ensure_ascii=False)[:200])
    for model in before:
        b, a = set(before[model]), set(after[model])
        check(u"%s 的实例 ID 集合不变（%d 条）" % (model, len(b)), b == a, u"多出 %s，少了 %s" % (sorted(a - b)[:5], sorted(b - a)[:5]))

    print(u"\n实测到的接口行为（回流清单用）：")
    for t in INFO:
        print(u"  - " + t)
    print(u"\n端到端%s：%d 项失败%s" % (u"通过" if not FAILS else u"未通过", len(FAILS), (u"：" + u"；".join(FAILS)) if FAILS else u""))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
