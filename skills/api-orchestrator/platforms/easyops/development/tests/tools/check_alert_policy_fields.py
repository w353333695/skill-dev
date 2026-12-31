#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""积木字段覆盖检查（离线，不连平台）：formats/alert-kit/alert-policy-pieces.yaml 里说「能写」的每个键，
写上去都必须真的生效——规范化后的积木里有它，发给平台的请求体也因它而变。抓的是「文档说能写、工具静默忽略」这类缺陷
（1.0.2 之前有两个：资源信息丰富积木导入即出错；规则积木里的 enabled 写了不生效）。

三类检查：
  1. 每个键：不写 vs 写了——规范化结果、新建的请求体、更新的请求体都要因它而变（写「不写 = 保留平台现状」的键另见第 3 类）。
  2. 平台接口没有的字段：监控目标没有描述字段——积木里写了不报错，也写不进平台（这是平台的事实，不是缺陷）。
  3. 标了「不写 = 保留平台现状」的可选键：更新已有策略时不写就保留平台现状、写了才改。

用法：python3 -B check_alert_policy_fields.py <工具源码路径>      退出码：0 全部通过；1 有键不生效。
Python 2.7 / 3 都能跑。约定文件里新增或改动积木键时，在这里加一条。"""
import copy
import json
import sys

sys.dont_write_bytecode = True
if sys.version_info[0] == 2:
    import imp
    tool = imp.load_source('alert_policy_tool_fields', sys.argv[1])
else:
    import importlib.util
    _spec = importlib.util.spec_from_file_location('alert_policy_tool_fields', sys.argv[1])
    tool = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(tool)

FAILED, TOTAL = [], 0
GROUP_IDS = {u'主机负责人': u'组ID', u'另一个通知组': u'组ID2'}


def norm(text):
    docs = tool.parse_text(text)
    assert len(docs) == 1, u'测试文本应当只有一段：%s' % text[:80]
    return tool.normalize_piece(*docs[0])[0]


def plain(value):
    u"""OrderedDict 等 → 普通结构，便于比较。"""
    return json.loads(json.dumps(value, ensure_ascii=False))


def diff_keys(old, new, prefix=u''):
    u"""两个结构之间值不同的键路径。"""
    if isinstance(old, dict) and isinstance(new, dict):
        out = []
        for key in sorted(set(old) | set(new), key=tool._text):
            out += diff_keys(old.get(key), new.get(key), (u'%s.%s' % (prefix, key)) if prefix else tool._text(key))
        return out
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        out = []
        for i, (a, b) in enumerate(zip(old, new)):
            out += diff_keys(a, b, u'%s[%d]' % (prefix, i))
        return out
    return [] if plain(old) == plain(new) else [prefix]


def check(label, ok, detail=u''):
    global TOTAL
    TOTAL += 1
    print(u'%s %s%s' % (u'✓' if ok else u'✗', label, (u'\n      ' + detail.replace(u'\n', u'\n      ')) if detail and not ok else u''))
    if not ok:
        FAILED.append(label)


# 平台上「已有策略」的现状：每个可选键给一个与默认值、与积木里写的值都不同的值，用来验证「不写就保留现状」
EXISTING = {
    'rule': {'instanceId': 'r1', 'name': u'试-规则', 'objectId': 'HOST', 'enabled': True, 'priority': 5, 'description': u'旧说明',
             'monitorResourceName': u'旧值', 'disabledStrategies': ['x'], 'whiteList': ['w'], 'appSystemId': u'旧系统', 'serviceSetId': u'旧服务集',
             'cmdb_instances_strategies': [], 'alert_condition_strategies': [], 'alert_metric_fill_strategies': [], 'alert_notify_strategies': [],
             'alert_group_strategies': [{'instanceId': 'g1'}], 'alert_notify_block_strategies': [], 'alert_notify_inhibit_strategies': []},
    'condition': {'instanceId': 'c1', 'name': u'试-告警条件', 'objectId': 'HOST', 'version': 7, 'source': u'旧来源', 'description': u'旧说明',
                  'conditionsOperator': 'or', 'alertInterval': 5, 'alertTimeout': 99, 'eventFilterType': 'query', 'alertCount': 9,
                  'effectiveTime': {'type': 'static', 'static': {'dayOfWeek': [1, 7], 'dayStartTime': '01:00:00', 'dayEndTime': '02:00:00'}},
                  'templates': {'originContentTemplate': u'旧告警模板', 'originContentRecoverTemplate': u'旧解除模板'}, 'suggestion': u'旧建议',
                  'upgradeCondition': u'旧升级', 'blockTime': 11, 'multiConditions': []},
    'fill': {'instanceId': 'f1', 'name': u'试-丰富', 'objectId': 'HOST', 'description': u'旧说明', 'fillType': 'metric', 'type': 'instance',
             'eventFilterType': 'all', 'relatedResourceId': '', 'metrics': [], 'metricDims': [], 'order': [], 'limit': -1, 'fields': []},
    'notify': {'instanceId': 'n1', 'name': u'试-通知策略', 'objectId': 'HOST', 'description': u'旧说明', 'repeatInterval': 0,
               'eventFilterType': 'all', 'notifyConfigs': [], 'effectiveTime': {'type': 'static', 'static': {'dayOfWeek': [1, 7], 'dayStartTime': '01:00:00', 'dayEndTime': '02:00:00'}},
               'templates': {'subjectTemplate': u'旧标题', 'contentTemplate': u'旧内容', 'recoverySubjectTemplate': u'旧解除标题',
                            'recoveryContentTemplate': u'旧解除内容'}},
    'notify_group': {'instanceId': 'g1', 'name': u'试-通知组', 'objectId': 'HOST', 'description': u'旧说明', 'receiverFields': [],
                     'receiverPathList': [], 'extendReceivers': [], 'extendReceiverGroups': []},
    'target': {'instanceId': 't1', 'name': u'试-监控目标', 'objectId': 'HOST', 'description': u'旧说明', 'appSystemId': u'旧系统', 'serviceSetId': u'旧服务集',
               'instances': {'objectId': 'HOST', 'type': 'all', 'query': {}}, 'extendPath': [u'旧路径']},
}
TEMPLATES = {
    'condition': {'event_template': 'originContentTemplate', 'recover_template': 'originContentRecoverTemplate'},
    'notify': {'subject_template': 'subjectTemplate', 'content_template': 'contentTemplate',
               'recover_subject_template': 'recoverySubjectTemplate', 'recover_content_template': 'recoveryContentTemplate'},
}
TITLE = {'rule': u'告警规则', 'condition': u'告警条件', 'notify': u'通知策略', 'target': u'监控目标', 'fill': u'告警丰富', 'notify_group': u'通知组'}


def bodies(piece):
    u"""(新建的请求体, 更新已有策略的请求体)。规则里引用的积木名称在真实导入时由计划步骤换成实例 ID，这里照样预先换好。"""
    piece = copy.deepcopy(piece)
    if piece['kind'] == 'rule':
        piece['_refs_ids'] = [(relation, u'ID-' + name) for relation, key, _kind in tool.RULE_RELATIONS if key is not None for name in piece.get(key) or []]
    new = tool.build_body(piece, None, GROUP_IDS)
    upd = tool.build_body(piece, copy.deepcopy(EXISTING[piece['kind']]), GROUP_IDS)
    return new, upd


def run_case(kind, label, base, written, allow_same_update=False):
    u"""不写这个键的积木与写了的积木各规范化一次：键必须出现在规范化结果里，且让新建的请求体不同（更新的请求体一般也要不同）。"""
    try:
        before, after = norm(base), norm(written)
    except tool.PieceError as error:
        check(u'%s：%s' % (TITLE[kind], label), False, u'解析报错：%s' % error)
        return
    new_before, upd_before = bodies(before)
    new_after, upd_after = bodies(after)
    piece_keys = [k for k in diff_keys(plain(before), plain(after)) if not k.startswith('_') and k.split('.')[0] not in ('kit', 'kit_version')]
    new_keys, upd_keys = diff_keys(new_before, new_after), diff_keys(upd_before, upd_after)
    ok = bool(piece_keys) and bool(new_keys) and (bool(upd_keys) or allow_same_update)
    check(u'%s：%s' % (TITLE[kind], label), ok,
          u'规范化结果变化的键 %s；新建请求体变化的键 %s；更新请求体变化的键 %s' % (piece_keys, new_keys, upd_keys))
    if ok:
        print(u'      → 请求体里变化的键：%s' % u'、'.join(sorted(set([k.split('.')[0].split('[')[0] for k in new_keys]))))


def run_keep(kind, label, base, extra, body_path):
    u"""可选键「不写 = 保留平台现状」：不写时更新请求体里是平台现状；写时是积木里的值（effective_time 写 all 时是全周全天）。"""
    try:
        without, with_ = norm(base), norm(base + extra)
    except tool.PieceError as error:
        check(u'%s：%s' % (TITLE[kind], label), False, u'解析报错：%s' % error)
        return
    _new_b, upd_b = bodies(without)
    _new_w, upd_w = bodies(with_)

    def get(value, path):
        for part in path:
            value = value[part]
        return value
    try:
        got_without, got_with, current = get(upd_b, body_path), get(upd_w, body_path), get(EXISTING[kind], body_path)
    except (KeyError, IndexError, TypeError) as error:
        check(u'%s：%s' % (TITLE[kind], label), False, u'请求体里取不到 %s：%s' % (list(body_path), error))
        return
    if body_path[0] == 'effectiveTime':
        # 写 all = 全周全天 = 平台默认值；写 static 块 = 请求体里换成平台的形态（dayOfWeek / dayStartTime / dayEndTime）
        ok_with = plain(got_with) != plain(current) and (extra.strip() == u'effective_time: all' or plain(got_with) == plain(bodies(with_)[0].get('effectiveTime')))
    else:
        written_value = plain(with_.get(extra.split(':')[0].strip()))
        ok_with = plain(got_with) == written_value
    ok_without = plain(got_without) == plain(current)
    check(u'%s：%s 不写时保留平台现状，写时用积木里的值' % (TITLE[kind], label), ok_without and ok_with,
          u'平台现状 %r；不写 → %r；写 → %r' % (current, got_without, got_with))


def or_item(extra):
    u"""「或」策略的单个条件项，后面带上条件项级的键。"""
    return (u'type: condition\nname: 试-告警条件\nobject_id: HOST\noperator: or\n'
            u'conditions:\n  - metric: a\n    comparator: bigger_than\n    thresholds: [warning=1, critical=2]\n' + extra)


def notify_with(level_extra=u''):
    return (u'type: notify\nname: 试-通知策略\nobject_id: HOST\nconfigs:\n  - level: warning\n    methods: [email]\n' + level_extra)


CONDITION_AND = (u'type: condition\nname: 试-告警条件\nobject_id: HOST\noperator: and\n'
                 u'conditions:\n  - metric: a\n    comparator: bigger_than\n    thresholds: [warning=1, critical=2]\n'
                 u'  - metric: b\n    comparator: bigger_than\n    thresholds: [warning=1, critical=2]\n')
CONDITION_OR = or_item(u'')
ENRICH = u'type: enrich\nname: 试-丰富\nobject_id: HOST\nmetrics: [m1, m2]\n'
RESOURCE = u'type: resource\nname: 试-资源丰富\nobject_id: HOST\nfields:\n  - id: a\n    path: a\n    label: 甲\n'
NOTIFY = notify_with()
NOTIFY_TWO = notify_with(u'  - level: critical\n    methods: [email]\n')
GROUP = u'type: notify_group\nname: 试-通知组\nobject_id: HOST\nself_fields: [owner]\n'
TARGET = u'type: target\nname: 试-监控目标\nobject_id: HOST\nscope: all\n'
RULE = u'type: rule\nname: 试-规则\nobject_id: HOST\ntargets: [主机-agent状态正常]\nconditions: [System-CPU使用率]\n'
STATIC_TIME = u"effective_time:\n  type: static\n  days: [1, 3, 5]\n  start: '09:00'\n  end: '18:00'\n"

CASES = [
    # ---- 监控目标 ----
    ('target', u'scope: search + query（按条件筛选）', TARGET, TARGET.replace(u'scope: all\n', u'scope: search\nquery:\n  _agentStatus: 正常\n')),
    ('target', u'scope: constant（指定实例）', TARGET, TARGET.replace(u'scope: all\n', u'scope: constant\nquery:\n  instanceId:\n    $in: [i1, i2]\n')),
    ('target', u'app_system_id', TARGET, TARGET + u'app_system_id: sys9\n'),
    ('target', u'service_set_id', TARGET, TARGET + u'service_set_id: set9\n'),
    # ---- 告警条件（且：判断窗口、命中个数等写在策略级）----
    ('condition', u'interval（告警收敛）', CONDITION_AND, CONDITION_AND + u'interval: 10\n'),
    ('condition', u'timeout（超时自动恢复）', CONDITION_AND, CONDITION_AND + u'timeout: 300\n'),
    ('condition', u'window / count / recover（策略级）', CONDITION_AND, CONDITION_AND + u'window: 7\ncount: 5\nrecover: 4\n'),
    ('condition', u'granularity（判断间隔）', CONDITION_AND, CONDITION_AND + u'granularity: 30\n'),
    ('condition', u'event_filter: query + event_filter_conditions', CONDITION_AND,
     CONDITION_AND + u'event_filter: query\nevent_filter_conditions:\n  - key: level\n    comparator: eq\n    value: warning\n'),
    ('condition', u'effective_time: static 块', CONDITION_AND, CONDITION_AND + STATIC_TIME),
    ('condition', u'event_template', CONDITION_AND, CONDITION_AND + u"event_template: |\n  内存 {{ metrics|mvalue:u'使用率'|mvalue:'value' }}\n"),
    ('condition', u'recover_template', CONDITION_AND, CONDITION_AND + u'recover_template: |\n  已回落\n'),
    ('condition', u'suggestion', CONDITION_AND, CONDITION_AND + u'suggestion: |\n  1. 看内存\n'),
    ('condition', u'description', CONDITION_AND, CONDITION_AND + u'description: 内存告警\n'),
    ('condition', u'同组指标的阈值', CONDITION_AND, CONDITION_AND.replace(u'[warning=1, critical=2]', u'[warning=3, critical=4]')),
    ('condition', u'同组指标的个数', CONDITION_AND, CONDITION_AND + u'  - metric: c\n    comparator: bigger_than\n    thresholds: [warning=1, critical=2]\n'),
    # ---- 告警条件（或：判断窗口、命中个数写在条件项上）----
    ('condition', u'interval（告警收敛）', CONDITION_OR, CONDITION_OR + u'interval: 10\n'),
    ('condition', u'timeout（超时自动恢复）', CONDITION_OR, CONDITION_OR + u'timeout: 300\n'),
    ('condition', u'条件项 window / count / recover', CONDITION_OR, or_item(u'    window: 5\n    count: 2\n    recover: 0\n')),
    ('condition', u'条件项 dims（限定维度）', CONDITION_OR, or_item(u'    dims:\n      - name: mount\n        values: [/data]\n')),
    ('condition', u'条件项 unit（回显用）', CONDITION_OR, or_item(u'    unit: percent(1)\n')),
    ('condition', u'阈值只写等级不带值（这一档不告警）', CONDITION_OR, or_item(u'').replace(u'thresholds: [warning=1, critical=2]', u'thresholds: [warning, critical=2]')),
    ('condition', u'阈值', CONDITION_OR, or_item(u'').replace(u'[warning=1, critical=2]', u'[warning=6, critical=7]')),
    ('condition', u'comparator', CONDITION_OR, or_item(u'').replace(u'bigger_than', u'smaller_than')),
    ('condition', u'metric', CONDITION_OR, or_item(u'').replace(u'metric: a\n', u'metric: z\n')),
    ('condition', u'多个指标', CONDITION_OR, CONDITION_OR + u'  - metric: b\n    comparator: smaller_than\n    thresholds: [critical=5]\n'),
    ('condition', u'event_filter: query + event_filter_conditions', CONDITION_OR,
     CONDITION_OR + u'event_filter: query\nevent_filter_conditions:\n  - key: level\n    comparator: eq\n    value: warning\n'),
    ('condition', u'effective_time: static 块', CONDITION_OR, CONDITION_OR + STATIC_TIME),
    ('condition', u'event_template', CONDITION_OR, CONDITION_OR + u'event_template: |\n  {{metricName}} 当前 {{metricValue}}\n'),
    ('condition', u'recover_template', CONDITION_OR, CONDITION_OR + u'recover_template: |\n  {{metricName}} 已恢复\n'),
    ('condition', u'suggestion', CONDITION_OR, CONDITION_OR + u'suggestion: |\n  1. 登录主机\n'),
    ('condition', u'description', CONDITION_OR, CONDITION_OR + u'description: CPU 告警\n'),
    ('condition', u'diff 的 params（offset / window）',
     u'type: condition\nname: 试-告警条件\nobject_id: HOST\noperator: or\nconditions:\n  - metric: a\n    comparator: diff\n    thresholds: [warning=[null, null]]\n',
     u'type: condition\nname: 试-告警条件\nobject_id: HOST\noperator: or\nconditions:\n  - metric: a\n    comparator: diff\n    thresholds: [warning=[null, null]]\n    params:\n      offset: 0\n      window: 8\n'),
    # ---- 指标丰富 ----
    ('fill', u'event_filter: query', ENRICH, ENRICH + u'event_filter: query\n'),
    ('fill', u'source: relation + related_resource', ENRICH, ENRICH + u'source: relation\nrelated_resource: rr9\n'),
    ('fill', u'filter（哪个告警指标触发丰富）', ENRICH, ENRICH + u'filter:\n  - key: metricName\n    comparator: eq\n    value: m0\n'),
    ('fill', u'metrics（要带出的指标）', ENRICH, ENRICH.replace(u'[m1, m2]', u'[m1, m2, m3]')),
    ('fill', u'dims', ENRICH, ENRICH + u'dims: [d1]\n'),
    ('fill', u'limit', ENRICH, ENRICH + u'limit: 10\n'),
    ('fill', u'description', ENRICH, ENRICH + u'description: 内存告警带出内存指标\n'),
    # ---- 资源信息丰富 ----
    ('fill', u'resource：event_filter: query', RESOURCE, RESOURCE + u'event_filter: query\n'),
    ('fill', u'resource：fields 多一项', RESOURCE, RESOURCE + u'  - id: b\n    path: serviceSets.system.name\n    label: 所属系统\n'),
    ('fill', u'resource：field 的 label', RESOURCE, RESOURCE.replace(u'label: 甲', u'label: 乙')),
    ('fill', u'resource：field 的 path', RESOURCE, RESOURCE.replace(u'    path: a\n', u'    path: osSystem\n')),
    ('fill', u'resource：description', RESOURCE, RESOURCE + u'description: 带出系统\n'),
    # ---- 通知策略 ----
    ('notify', u'interval（重复通知间隔）', NOTIFY, NOTIFY + u'interval: 30\n'),
    ('notify', u'event_filter: query', NOTIFY, NOTIFY + u'event_filter: query\n'),
    ('notify', u'event_filter: group', NOTIFY, NOTIFY + u'event_filter: group\n'),
    ('notify', u'effective_time: static 块', NOTIFY, NOTIFY + STATIC_TIME),
    ('notify', u'subject_template', NOTIFY, NOTIFY + u'subject_template: |\n  【{{levelName}}】{{target}}\n'),
    ('notify', u'content_template', NOTIFY, NOTIFY + u'content_template: |\n  {{originContent}}\n'),
    ('notify', u'recover_subject_template', NOTIFY, NOTIFY + u'recover_subject_template: |\n  【恢复】{{target}}\n'),
    ('notify', u'recover_content_template', NOTIFY, NOTIFY + u'recover_content_template: |\n  已恢复\n'),
    ('notify', u'configs 再加一档 critical', NOTIFY, NOTIFY_TWO),
    ('notify', u'configs 的 methods', NOTIFY, NOTIFY.replace(u'methods: [email]', u'methods: [email, easyops_site_message]')),
    ('notify', u'configs.relations（按关系找人）', NOTIFY, NOTIFY + u'    relations: [serviceSets.system.owner, owner]\n'),
    ('notify', u'configs.users（指定通知人）', NOTIFY, NOTIFY + u'    users: [u1]\n'),
    ('notify', u'configs.user_groups（指定用户组）', NOTIFY, NOTIFY + u'    user_groups: [g1]\n'),
    ('notify', u'configs.groups（通知组）', NOTIFY_TWO, NOTIFY_TWO + u'    groups: [主机负责人]\n'),
    ('notify', u'description', NOTIFY, NOTIFY + u'description: 通知给负责人\n'),
    # ---- 通知组 ----
    ('notify_group', u'self_fields', GROUP.replace(u'self_fields: [owner]\n', u''), GROUP.replace(u'self_fields: [owner]', u'self_fields: [owner, backupowner]')),
    ('notify_group', u'paths', GROUP, GROUP + u'paths:\n  - dst: APP_SYSTEM@ONEMODEL\n    key: serviceSets.hosts\n    fields: [owner]\n    label: 主机所在系统的负责人\n'),
    ('notify_group', u'users', GROUP, GROUP + u'users: [u1]\n'),
    ('notify_group', u'groups', GROUP, GROUP + u'groups: [g1]\n'),
    ('notify_group', u'description', GROUP, GROUP + u'description: 主机负责人\n'),
    # ---- 规则 ----
    ('rule', u'priority', RULE, RULE + u'priority: 200\n'),
    ('rule', u'enabled（平台现状是不启用）', RULE, RULE + u'enabled: true\n', True),
    ('rule', u'description', RULE, RULE + u'description: 主机基础资源\n'),
    ('rule', u'enrich（告警丰富）', RULE, RULE + u'enrich: [主机-操作系统与所属系统]\n'),
    ('rule', u'notifies（通知策略）', RULE, RULE + u'notifies: [主机-通知系统与主机负责人]\n'),
    ('rule', u'多个监控目标', RULE, RULE.replace(u'targets: [主机-agent状态正常]', u'targets: [主机-agent状态正常, 另一个目标]')),
    ('rule', u'多个条件', RULE.replace(u'conditions: [System-CPU使用率]', u'conditions: [System-CPU使用率, System-内存使用率]'), RULE.replace(u'conditions: [System-CPU使用率]', u'conditions: [System-CPU使用率, System-内存使用率, System-文件系统使用率]')),
]


def main():
    print(u'工具版本 %s' % tool.TOOL_VERSION)
    for case in CASES:
        assert len(case) in (4, 5) and case[0] in TITLE, u'用例应当是 (类型, 键, 不写的积木, 写了的积木[, 允许更新请求体不变])：%r' % (case[:2],)
    for case in CASES:
        run_case(*case)
    # 平台接口没有的字段：监控目标没有描述字段（事件中心创建 / 更新监控目标的请求体里没有它）——写了不报错，也写不进平台
    after = norm(TARGET + u'description: 不会写进平台的说明\n')
    new_b, upd_b = bodies(after)
    base_b, _ = bodies(norm(TARGET))
    check(u'监控目标：description 写不进平台（接口没有这个字段）——规范化结果里有、请求体不变',
          after.get('description') == u'不会写进平台的说明' and plain(new_b) == plain(base_b) and u'description' not in upd_b,
          json.dumps(diff_keys(base_b, new_b), ensure_ascii=False))
    # 可选键「不写 = 保留平台现状」：更新已有策略时不被清掉，写了才改
    print(u'\n-- 可选键「不写 = 保留平台现状」')
    for piece_key, text in (('enabled', u'enabled: false\n'), ('priority', u'priority: 200\n'), ('description', u'description: 新说明\n')):
        run_keep('rule', piece_key, RULE, text, (piece_key,))
    for piece_key, body_key in TEMPLATES['condition'].items():
        run_keep('condition', piece_key, CONDITION_OR, u'%s: |\n  新模板\n' % piece_key, ('templates', body_key))
    run_keep('condition', u'effective_time: static 块', CONDITION_OR, STATIC_TIME, ('effectiveTime',))
    run_keep('condition', u'effective_time: all（全周全天）', CONDITION_OR, u'effective_time: all\n', ('effectiveTime',))
    run_keep('condition', 'suggestion', CONDITION_OR, u'suggestion: |\n  新建议\n', ('suggestion',))
    run_keep('condition', 'description', CONDITION_OR, u'description: 新说明\n', ('description',))
    # 1.0.2 及之前：告警条件不写事件模板 / 解除模板 / 处理建议时，更新会把平台上的这三样清空；现在和生效时间一样保留平台现状
    run_keep('condition', 'suggestion', CONDITION_OR, u'suggestion: |\n  新建议\n', ('suggestion',))
    _n, upd_b = bodies(norm(CONDITION_OR))
    check(u'告警条件：不写模板 / 建议 / 生效时间时更新请求体里全是平台现状',
          upd_b.get('templates') == {'originContentTemplate': u'旧告警模板', 'originContentRecoverTemplate': u'旧解除模板'}
          and upd_b.get('suggestion') == u'旧建议' and plain(upd_b.get('effectiveTime')) == plain(EXISTING['condition']['effectiveTime']),
          json.dumps(dict((k, upd_b.get(k)) for k in ('templates', 'suggestion', 'effectiveTime')), ensure_ascii=False))
    _new, _u = bodies(norm(CONDITION_OR))
    check(u'告警条件：不写模板时新建请求体用平台默认（空模板）', _new.get('templates') == {'originContentTemplate': u'', 'originContentRecoverTemplate': u''}, json.dumps(_new.get('templates'), ensure_ascii=False))
    for piece_key, body_key in TEMPLATES['notify'].items():
        run_keep('notify', piece_key, NOTIFY, u'%s: |\n  新模板\n' % piece_key, ('templates', body_key))
    run_keep('notify', u'effective_time: all（全周全天）', NOTIFY, u'effective_time: all\n', ('effectiveTime',))
    run_keep('target', 'app_system_id', TARGET, u'app_system_id: 新系统\n', ('appSystemId',))
    run_keep('target', 'service_set_id', TARGET, u'service_set_id: 新服务集\n', ('serviceSetId',))
    run_keep('notify_group', 'description', GROUP, u'description: 新说明\n', ('description',))
    # 规则更新：分组 / 屏蔽 / 抑制的绑定保持平台现状；没写的 monitorResourceName / whiteList 也保留
    _new_b, upd_b = bodies(norm(RULE))
    check(u'告警规则：更新时保留平台上绑定的分组策略、monitorResourceName、whiteList',
          upd_b.get('alert_group_strategies') == ['g1'] and upd_b.get('monitorResourceName') == u'旧值' and upd_b.get('whiteList') == ['w'],
          json.dumps(dict((k, upd_b.get(k)) for k in ('alert_group_strategies', 'monitorResourceName', 'whiteList')), ensure_ascii=False))
    _new_r, _upd_r = bodies(norm(RULE))
    check(u'告警规则：「适用资源对象」新建时写模型 ID（页面列表按它筛选，为空的规则在列表页看不到），更新时保留平台上的值',
          _new_r.get('monitorResourceName') == 'HOST' and _upd_r.get('monitorResourceName') == u'旧值',
          json.dumps(dict((k, (_new_r.get(k), _upd_r.get(k))) for k in ('monitorResourceName',)), ensure_ascii=False))
    import copy as _copy
    platform_rule = _copy.deepcopy(EXISTING['rule'])
    platform_rule.update({'monitorResourceName': u'', 'cmdb_instances_strategies': [{'instanceId': u'主机-agent状态正常'}],
                           'alert_condition_strategies': [{'instanceId': u'System-CPU使用率'}]})
    old_piece = tool.extract_piece('rule', platform_rule, {})
    d_blank, d_same, d_other = (tool.piece_diffs(norm(RULE), old_piece),
                               tool.piece_diffs(norm(RULE), tool.extract_piece('rule', dict(platform_rule, monitorResourceName='HOST'), {})),
                               tool.piece_diffs(norm(RULE), tool.extract_piece('rule', dict(platform_rule, monitorResourceName='SWITCH@ONEMODEL'), {})))
    check(u'告警规则：平台上的「适用资源对象」为空或与模型不一致时算差异（重新导入会补上），一致时不算',
          any(u'monitorResourceName' in x for x in d_blank) and d_other and not d_same, json.dumps([d_blank, d_same, d_other], ensure_ascii=False))
    check(u'告警规则：从平台导出的积木文本里不带内部键', u'_monitor' not in tool.render_pieces([old_piece]), tool.render_pieces([old_piece])[-200:])
    check(u'告警规则：不写 enabled / priority 时保留平台现状（启用、优先级 5）', upd_b.get('enabled') is True and upd_b.get('priority') == 5,
          json.dumps(dict((k, upd_b.get(k)) for k in ('enabled', 'priority'))))
    # 条件项的 unit（只用于回显）：积木里不写时更新保留平台上的单位，比较时也不算差异；写了且不同才算
    and_text = u'type: condition\nname: 试-告警条件\nobject_id: HOST\noperator: and\nconditions:\n  - metric: a\n    comparator: bigger_than\n    thresholds: [critical=2]\n'
    platform_unit = {'instanceId': 'c9', 'name': u'试-告警条件', 'objectId': 'HOST', 'conditionsOperator': 'and', 'alertInterval': 60, 'detectWindow': 1, 'alertCount': 1, 'recoverCount': 0, 'granularity': 60,     # 与积木不写时的默认值相同
                     'multiConditions': [{'metricName': 'a', 'metricUnit': 'percent(1)'}],
                     'andConditions': [{'level': 'critical', 'metrics': [{'name': 'a', 'comparator': 'bigger_than', 'threshold': 2, 'mode': 'static', 'unit': 'percent(1)'}]}]}
    silent = tool.piece_diffs(norm(and_text), tool.extract_piece('condition', platform_unit, {}))
    written = tool.piece_diffs(norm(and_text.replace(u'thresholds: [critical=2]', u'thresholds: [critical=2]\n    unit: bibytes')), tool.extract_piece('condition', platform_unit, {}))
    check(u'告警条件：条件项的 unit 积木里不写时不算差异（平台上的单位保留）；写了且不同才算差异',
          not silent and any(u'unit' in item for item in written), json.dumps([silent, written], ensure_ascii=False))
    # 「且」策略的结构与页面上一致：每项带 _id（模式__指标名），条件项不带 type
    and_body = bodies(norm(and_text))[0]
    check(u'告警条件（且）：andConditions 每项带 _id = static__<指标名>，multiConditions 的条件项不带 type',
          and_body['andConditions'][0]['metrics'][0].get('_id') == u'static__a' and and_body['andConditions'][0]['metrics'][0].get('name') == u'a'
          and all(item.get('type') is None for item in and_body['multiConditions']),
          json.dumps(and_body['andConditions'], ensure_ascii=False) + json.dumps([i.get('type') for i in and_body['multiConditions']]))
    # 只作标记、不写进平台的键：kit / kit_version
    after = norm(CONDITION_OR + u'kit: 试套件\nkit_version: 9.9\n')
    new_b, _u = bodies(after)
    base_b, _u2 = bodies(norm(CONDITION_OR))
    check(u'kit / kit_version 只作标记：规范化结果里有、请求体里没有',
          after.get('kit') == u'试套件' and after.get('kit_version') == u'9.9' and plain(new_b) == plain(base_b),
          json.dumps(diff_keys(base_b, new_b), ensure_ascii=False))
    print(u'\n结论：%d 项检查，失败 %d 项%s' % (TOTAL, len(FAILED), u'' if not FAILED else u'：\n  ✗ ' + u'\n  ✗ '.join(FAILED)))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
