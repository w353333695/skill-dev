#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""真实触发的端到端：主机基础资源告警（hub/alert-policy 里的积木）在目标环境上真的告警、通知、解除。

验证的是什么：积木导入后，告警真的会触发、事件信息与通知内容按模板渲染、资源信息丰富带出操作系统与所属系统、
通知按关系找到系统负责人和主机负责人、阈值回落后自动解除并发解除通知。分步执行，状态记在工作目录的 state.json 里，
哪一步失败就从哪一步重跑，不用从头再来。

步骤（子命令）：
  prepare  前置检查；造验证用的数据与关系（系统 → 服务集 → 主机，系统负责人、主机负责人各一个用户），回读关系
  arm      生成「1 个点触发 / 解除、告警收敛 10 分钟、阈值极低、规则启用」的验证版积木，预览、导入、回读
  fire     轮询当前告警直到三组条件各出现一条（最长 --wait 分钟），逐项核对事件内容
  disarm   把三组条件的阈值改成不可能触发的值并导入（更新这三条策略）
  recover  轮询直到三条告警自动解除，核对解除事件与解除通知
  finalize 导入交付版（阈值、连续 3 点、收敛 60 分钟、规则不启用），回读，再预览应全部不变
  cleanup  删除规则与策略、清掉主机上的测试关系、删除服务集与系统，回读确认
  all      prepare → arm → fire → disarm → recover → finalize

验证版与交付版的差别只有阈值与时间参数（和规则的启用状态），积木的结构、模板、绑定关系完全相同，验证的就是交付的那一套。
验证用的策略实例就是交付版的实例（同名称，arm 时建、finalize 时更新成交付参数）。

会写入目标环境：两个 CMDB 实例（系统、服务集，名称带 E2E_ 前缀）、主机的两个关系（owner、serviceSets，原来是空的）、
  一条规则和六个策略（交付版的名称，结束时规则不启用）、真实产生的告警与站内信通知（发给系统负责人和主机负责人各 3 条告警 + 3 条解除）。
fire 超时或脚本报错时自动 disarm（抬高阈值），不让低阈值的规则一直告警；之后用 cleanup 或接着跑后面的步骤。

用法：
  python3 -B e2e_alert_firing.py <子命令> [--env 172.30.0.232] [--org 18832008] [--user easyops]
        [--granularity 0] [--wait 15] [--no-cleanup-on-fail]
    --granularity  「且」策略的判断间隔（验证版用；交付版固定 60）。默认 0：验证 0 能不能触发；不能就再用 60 跑一次 arm
    --wait         fire / recover 每次最多等多少分钟（采集周期 5 分钟一个点，一般 6～10 分钟内出结果）
退出码：0 这一步通过；1 有失败项；2 前置条件不满足（没有写入）。
"""
import argparse
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PLATFORMS = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
REPO = '/workspace'                    # 部署根（.api-orchestrator）所在的仓库根：api-cli 的 run.sh 要在这里调
TOOL = os.path.join(PLATFORMS, 'hub', 'scripts', 'EasyOps开发脚本合集', 'tools', 'alert_policy_tool.py')
CMDB_SPEC = os.path.join(REPO, 'skills/api-orchestrator/platforms/easyops/easyops-cmdb.yaml')
RUN_SH = os.path.join(REPO, 'skills/api-orchestrator/scripts/run.sh')
HUB = os.path.join(PLATFORMS, 'hub', 'alert-policy')
WORK = os.path.join(PLATFORMS, '.local', 'e2e-alert-firing')
STATE = os.path.join(WORK, 'state.json')

HOST_ID = '663d2d65336f5'
SYSTEM_OWNER = 'easyops'              # 系统的运维负责人
HOST_OWNER = 'ali-admin'               # 主机自身的运维负责人
SYSTEM_NAME = u'E2E_告警验证系统'
SERVICE_SET_NAME = u'E2E_告警验证服务集'
RULE_NAME = u'主机基础资源告警'
CONDITIONS = {                         # 条件策略名 → (告警等级, 事件信息里必须出现的片段, 同组指标的个数)
    u'System-CPU使用率': ('warning', [u'CPU 使用率'], 1),
    u'System-内存使用率': ('critical', [u'内存使用率', u'内存总量'], 4),
    u'System-文件系统使用率': ('critical', [u'文件系统使用率', u'挂载点'], 4),
}
RECOVER_MARK = {u'System-CPU使用率': u'已恢复', u'System-内存使用率': u'已回落到告警阈值以内', u'System-文件系统使用率': u'已回落到告警阈值以内'}
DISPLAY_NAME = {}                      # 等级 ID → 这个环境实际显示的等级名：从通知标题里读出来（232 实测 warning 是「警告」，不是资料里写的大禹口径「错误」）
ORG, USER, HOST_HEADER = '18832008', 'easyops', 'admin.easyops.local'
CHECKS, FAILED, TIMELINE = [], [], []


def log(message):
    print(message, flush=True)


def check(label, ok, detail=u''):
    CHECKS.append(label)
    log(u'%s %s%s' % (u'✓' if ok else u'✗', label, (u'\n      ' + detail.replace(u'\n', u'\n      ')) if detail and not ok else u''))
    if not ok:
        FAILED.append(label)
    return ok


def now():
    return int(time.time())


def stamp(ts):
    return time.strftime('%H:%M:%S', time.localtime(ts)) if ts else u'-'


def http(method, port, path, body=None):
    u"""直连内部接口（org / user / Host 三件 header）。"""
    data = json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None
    req = urllib.request.Request('http://%s:%d%s' % (ARGS.env, port, path), data=data, method=method,
                              headers={'Content-Type': 'application/json', 'Host': HOST_HEADER, 'org': ARGS.org, 'user': ARGS.user})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode('utf-8', 'replace'))
    except urllib.error.HTTPError as error:
        return {'code': error.code, 'error': u'HTTP %d：%s' % (error.code, error.read().decode('utf-8', 'replace')[:400])}


def search(object_id, query, fields, page_size=200):
    d = http('POST', 8079, '/v3/object/%s/instance/_search' % object_id, {'page': 1, 'page_size': page_size, 'query': query, 'fields': fields})
    return (d.get('data') or {}).get('list') or [], d


def cmdb_write(verb, object_id, *extra):
    u"""写 CMDB 走 api-cli（有写闸门、留痕）：import / delete。"""
    env = dict(os.environ, API_CLI_ENV=ARGS.env, PYTHONIOENCODING='utf-8')
    done = subprocess.run(['bash', RUN_SH, '--spec', CMDB_SPEC, 'object_instance', verb, object_id] + list(extra) + ['--yes', '--format', 'json'],
                        cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out = done.stdout.decode('utf-8', 'replace')
    rows = []
    # api-cli 的输出可能是整份多行 JSON，也可能是每行一个对象的流式输出，两种都认
    try:
        whole = json.loads(out)
        rows = whole if isinstance(whole, list) else [whole]
    except ValueError:
        for line in out.splitlines():
            line = line.strip()
            if line.startswith('{'):
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
    return done.returncode, rows, (done.stderr or '')[-500:]


def load_state():
    return json.load(io.open(STATE, encoding='utf-8')) if os.path.exists(STATE) else {}


def save_state(state):
    if not os.path.isdir(WORK):
        os.makedirs(WORK)
    io.open(STATE, 'w', encoding='utf-8').write(json.dumps(state, ensure_ascii=False, indent=1))


def load_tool():
    sys.dont_write_bytecode = True      # 工具源码在 hub 里，不在它旁边留 __pycache__
    spec = importlib.util.spec_from_file_location('alert_policy_tool_firing', TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    os.environ['EASYOPS_ORG'], os.environ['EASYOPS_USER'] = ARGS.org, ARGS.user
    for service, port in module.PORTS.items():
        module.BASE_URLS[service] = 'http://%s:%d' % (ARGS.env, port)
    return module


def read_pieces(tool, rel):
    u"""hub/alert-policy 下的一个积木文件 → [(标题, 规范积木)]。"""
    text = io.open(os.path.join(HUB, rel), encoding='utf-8').read()
    return [(title, tool.normalize_piece(index, title, line0, doc)[0]) for index, title, line0, doc in tool.parse_text(text)]


def set_thresholds(condition, value):
    for item in condition['conditions']:
        for level in item['thresholds']:
            level['value'] = value if item is condition['conditions'][0] else -1      # 同组带出的指标恒成立


def condition_variant(tool, title, piece, mode, granularity):
    u"""验证版的条件积木：fire = 阈值极低（当前值一定超过）；recover = 阈值高到不可能触发。都是 1 个点触发 / 解除、收敛 10 分钟。"""
    piece = json.loads(json.dumps(piece, ensure_ascii=False))
    if piece['operator'] == 'or':
        first = piece['conditions'][0]
        first['thresholds'] = [{'level': 'warning', 'value': 0.001 if mode == 'fire' else 1.5}]
        first['window'], first['count'], first['recover'] = 1, 1, 1
    else:
        piece['conditions'][0]['thresholds'] = [{'level': 'critical', 'value': 0.001 if mode == 'fire' else 1.5}]
        for item in piece['conditions'][1:]:
            item['thresholds'] = [{'level': 'critical', 'value': -1}]
        piece['window'], piece['count'], piece['recover'], piece['granularity'] = 1, 1, 1, granularity
    piece['interval'] = 10
    return tool.render_pieces([piece])


def run_tool(tool, action, text, *extra):
    path = os.path.join(WORK, 'input-%s-%d.txt' % (action, now()))
    io.open(path, 'w', encoding='utf-8').write(text)
    env = dict(os.environ, EASYOPS_ORG=ARGS.org, EASYOPS_USER=ARGS.user, PYTHONIOENCODING='utf-8')
    done = subprocess.run([sys.executable, '-B', TOOL, '--action', action, '--base-url', 'http://%s' % ARGS.env, '--text-file', path] + list(extra),
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    out = done.stdout.decode('utf-8', 'replace')
    summary = out.split('##SUMMARY##\n', 1)[1].split('\n', 1)[0] if '##SUMMARY##' in out else ''
    report = out.split('##REPORT##\n', 1)[1].split('##EXPORTED##', 1)[0] if '##REPORT##' in out else ''
    log(u'   [工具 %s] exit=%d  %s' % (action, done.returncode, summary))
    return done.returncode, summary, report


def rows_by_name(tool, kind):
    return dict((tool._text(r.get('name')), r) for r in tool._search(tool.KINDS[kind]['model'], {}, tool.KINDS[kind]['fields']))


def alert_counts(tool):
    return dict((kind, len(tool._search(tool.KINDS[kind]['model'], {}, tool.KINDS[kind]['fields']))) for kind in tool.KINDS)


def active_events(rule_id):
    d = http('POST', 8131, '/api/v1/monitor_event/not_recover/_search',
            {'page': 1, 'page_size': 50, 'st': '0', 'et': '', 'query': {'ruleId': rule_id}})
    return (d.get('data') or {}).get('list') or [], d


def history_events(rule_id):
    d = http('POST', 8131, '/api/v1/monitor_event/_search',
            {'page': 1, 'page_size': 200, 'st': '0', 'et': '', 'query': {'ruleId': rule_id}, 'sort': '-time'})
    return (d.get('data') or {}).get('list') or [], d


def wanted():
    u"""本轮要等、要核对的条件组：--only-and 时去掉「或」的 CPU 那组。"""
    return dict([(name, value) for name, value in CONDITIONS.items() if not ARGS.only_and or name != u'System-CPU使用率'])


def condition_of(event):
    u"""这条告警是哪个条件策略报的：处理链路里 type=metric_threshold 的那一步。"""
    for item in event.get('handlers') or []:
        if item.get('type') == 'metric_threshold':
            return item.get('name')
    return u''


def dump_event(event):
    keep = dict((key, event.get(key)) for key in ('eventId', 'alertId', 'level', 'status', 'isNotify', 'isRecover', 'recoverType', 'startTime', 'time',
                                                  'originContent', 'subject', 'content', 'notifies', 'alertReceivers', 'alertDims', 'metrics',
                                                  'metricNames', 'target', 'suggestion', 'handlers', 'instanceId', 'objectId'))
    return json.dumps(keep, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------------------------------------
# 步骤
# ---------------------------------------------------------------------------------------------
def step_prepare(tool, state):
    u"""前置检查 + 造数据与关系。"""
    counts = alert_counts(tool)
    log(u'   平台上的告警对象：%s' % json.dumps(counts, ensure_ascii=False))
    # 本套积木（交付版）可以已经在平台上：之后各步按名称更新它。别的规则只要不带着本套之外的条件策略就不管——
    # 同一个实例同一个指标有多条告警策略时高优先级覆盖低优先级，会干扰验证
    mine = set(CONDITIONS) | {u'主机-agent状态正常', u'主机-操作系统与所属系统', u'主机-通知系统与主机负责人',
                              u'主机-通知系统运维负责人', u'主机负责人', RULE_NAME}
    foreign = {}
    for kind in tool.KINDS:
        names = [tool._text(r.get('name')) for r in tool._search(tool.KINDS[kind]['model'], {}, tool.KINDS[kind]['fields'])]
        if [n for n in names if n not in mine]:
            foreign[kind] = [n for n in names if n not in mine]
    if foreign.get('condition'):
        return 2, u'平台上有本套之外的告警条件 %s：可能与本套条件判断同一个指标、结果互相覆盖——先停用或删除它们所在的规则' % foreign['condition']
    for row in tool._search(tool.KINDS['rule']['model'], {}, tool.KINDS['rule']['fields']):
        name = tool._text(row.get('name'))
        if name != RULE_NAME:
            bound = [tool._text(x.get('name')) for x in (row.get('alert_condition_strategies') or []) if isinstance(x, dict)]
            log(u'   平台上另有规则「%s」（%s，绑定的条件：%s）——不碰它' % (name, u'启用' if row.get('enabled') else u'未启用', bound or u'无'))
    if foreign:
        log(u'   平台上还有本套之外的对象（不碰）：%s' % json.dumps(foreign, ensure_ascii=False))
    hosts, d = search('HOST', {'instanceId': HOST_ID}, ['instanceId', 'ip', 'owner', 'serviceSets', '_agentStatus'])
    if len(hosts) != 1:
        return 2, u'找不到主机 %s：%s' % (HOST_ID, d.get('error') or len(hosts))
    host = hosts[0]
    if host.get('owner') or host.get('serviceSets'):
        return 2, u'主机 %s 已经有负责人或服务集关系（%s），不是预期的空关系——不覆盖' % (HOST_ID, json.dumps(dict((k, host.get(k)) for k in ('owner', 'serviceSets')), ensure_ascii=False)[:200])
    users, d = search('USER', {}, ['instanceId', 'name', 'state'])
    by_name = dict((u.get('name'), u['instanceId']) for u in users)
    if SYSTEM_OWNER not in by_name or HOST_OWNER not in by_name:
        return 2, u'环境里没有用户 %s / %s' % (SYSTEM_OWNER, HOST_OWNER)
    state['host_before'] = {'owner': host.get('owner'), 'serviceSets': host.get('serviceSets')}
    state['users'] = {SYSTEM_OWNER: by_name[SYSTEM_OWNER], HOST_OWNER: by_name[HOST_OWNER]}
    state['system_count_before'] = len(search('APP_SYSTEM@ONEMODEL', {}, ['instanceId'])[0])
    state['service_set_count_before'] = len(search('SERVICE_SET@ONEMODEL', {}, ['instanceId'])[0])

    body = {'keys': ['name'], 'disableNestedCreateInstance': True,
            'datas': [{'name': SYSTEM_NAME, 'businessId': 'E2E-ALERT-FIRING', 'memo': u'告警策略端到端验证用的测试系统（可删）',
                       'owner': [by_name[SYSTEM_OWNER]]}]}
    code, rows, err = cmdb_write('import', 'APP_SYSTEM@ONEMODEL', '--body', json.dumps(body, ensure_ascii=False))
    data = (rows[0].get('data') or {}) if rows else {}
    if code or data.get('failed_count') or not (data.get('insert_count') or data.get('update_count')):
        return 1, u'建系统失败：exit=%s %s %s' % (code, json.dumps(data, ensure_ascii=False)[:300], err)
    systems, _ = search('APP_SYSTEM@ONEMODEL', {'name': SYSTEM_NAME}, ['instanceId', 'name', 'owner.name', 'serviceSets.name'])
    if len(systems) != 1:
        return 1, u'建完系统回读到的不是 1 条：%d' % len(systems)
    state['system_id'] = systems[0]['instanceId']
    body = {'keys': ['name'], 'disableNestedCreateInstance': True,
            'datas': [{'name': SERVICE_SET_NAME, 'aliasName': u'E2E告警验证服务集', 'memo': u'告警策略端到端验证用的测试服务集（可删）',
                       'system': [state['system_id']], 'hosts': [HOST_ID]}]}
    code, rows, err = cmdb_write('import', 'SERVICE_SET@ONEMODEL', '--body', json.dumps(body, ensure_ascii=False))
    data = (rows[0].get('data') or {}) if rows else {}
    if code or data.get('failed_count') or not (data.get('insert_count') or data.get('update_count')):
        return 1, u'建服务集失败：exit=%s %s %s' % (code, json.dumps(data, ensure_ascii=False)[:300], err)
    sets, _ = search('SERVICE_SET@ONEMODEL', {'name': SERVICE_SET_NAME}, ['instanceId', 'name', 'system.name', 'hosts.instanceId'])
    if len(sets) != 1:
        return 1, u'建完服务集回读到的不是 1 条：%d' % len(sets)
    state['service_set_id'] = sets[0]['instanceId']
    # 主机自身的运维负责人：只改这一个关系（批量导入按键局部更新，不碰主机的其它字段）
    body = {'keys': ['instanceId'], 'disableNestedCreateInstance': True, 'datas': [{'instanceId': HOST_ID, 'owner': [by_name[HOST_OWNER]]}]}
    code, rows, err = cmdb_write('import', 'HOST', '--body', json.dumps(body, ensure_ascii=False))
    data = (rows[0].get('data') or {}) if rows else {}
    if code or data.get('failed_count') or not (data.get('insert_count') or data.get('update_count')):
        return 1, u'给主机加负责人失败：exit=%s %s %s' % (code, json.dumps(data, ensure_ascii=False)[:300], err)

    hosts, _ = search('HOST', {'instanceId': HOST_ID}, ['instanceId', 'ip', 'osSystem', 'owner', 'owner.name', 'serviceSets.name',
                                                        'serviceSets.system.name', 'serviceSets.system.owner.name', 'serviceSets.system.instanceId'])
    host = hosts[0]
    state['host_after'] = host
    log(u'   主机现在的归属：%s' % json.dumps(dict((k, host.get(k)) for k in ('owner', 'serviceSets')), ensure_ascii=False))
    check(u'造数据：系统「%s」、服务集「%s」已建' % (SYSTEM_NAME, SERVICE_SET_NAME), True)
    check(u'主机的运维负责人 = %s' % HOST_OWNER, [x.get('name') for x in host.get('owner') or []] == [HOST_OWNER], json.dumps(host.get('owner'), ensure_ascii=False))
    systems = host.get('serviceSets') or []
    check(u'主机.服务集.系统.名称 = %s' % SYSTEM_NAME,
          len(systems) == 1 and [x.get('name') for x in systems] == [SERVICE_SET_NAME]
          and [x.get('name') for x in (systems[0].get('system') or [])] == [SYSTEM_NAME] if systems else False,
          json.dumps(systems, ensure_ascii=False)[:500])
    if systems and systems[0].get('system'):
        owners = [x.get('name') for x in (systems[0]['system'][0].get('owner') or [])]
        check(u'主机.服务集.系统.运维负责人 = %s' % SYSTEM_OWNER, owners == [SYSTEM_OWNER], json.dumps(systems[0]['system'][0], ensure_ascii=False)[:300])
    return 0, u''


def build_arm_text(tool, state, mode):
    u"""验证版的整段积木：监控目标（原样）+ 三组条件（验证参数）+ 资源信息丰富（原样）+ 通知策略（原样）+ 规则（启用）。"""
    parts = [tool.render_pieces([p]) for _t, p in read_pieces(tool, u'targets/监控目标_HOST.txt')]
    ids = {}
    for title, piece in read_pieces(tool, u'conditions/告警条件_System.txt'):
        parts.append(condition_variant(tool, title, piece, mode, ARGS.granularity))
        ids[piece['name']] = piece
    for title, piece in read_pieces(tool, u'enrich/资源信息丰富_HOST.txt') + read_pieces(tool, u'notify/通知策略_HOST.txt'):
        parts.append(tool.render_pieces([piece]))
    # 规则用原文、只把启用状态翻开：经工具渲染时 enabled: true 会被当成默认值省掉，导进去的规则就是不启用的
    rule_text = io.open(os.path.join(HUB, u'rules/告警规则_主机基础资源告警.txt'), encoding='utf-8').read()
    if u'enabled: false' not in rule_text:
        raise SystemExit(u'规则积木里没有「enabled: false」这一行，没法改成启用：%s' % rule_text[-300:])
    parts.append(rule_text.replace(u'enabled: false', u'enabled: true') + u'\n')     # 注释行（含块头）原样保留，块头是分段用的
    return u''.join(parts)


def do_disarm(tool, state):
    u"""把三组条件的阈值抬到不可能触发并导入。fire 超时、脚本报错时也调它，不让低阈值的规则一直告警。"""
    text = u''.join([condition_variant(tool, title, piece, 'recover', ARGS.granularity)
                    for title, piece in read_pieces(tool, u'conditions/告警条件_System.txt')])
    code, summary, report = run_tool(tool, u'导入', text)
    return code == 0 and u'更新 3' in summary, summary + u'\n' + report


def step_arm(tool, state):
    if 'system_id' not in state:
        return 2, u'还没有造数据：先跑 prepare'
    text = build_arm_text(tool, state, 'fire')
    io.open(os.path.join(WORK, 'arm_pieces.txt'), 'w', encoding='utf-8').write(text)
    code, summary, report = run_tool(tool, u'预览', text)
    if code or u'错误 0' not in summary:
        return 1, u'预览没通过：%s\n%s' % (summary, report)
    code, summary, report = run_tool(tool, u'导入', text)
    if code:
        return 1, u'导入有失败项：%s\n%s' % (summary, report)
    rule = rows_by_name(tool, 'rule').get(RULE_NAME)
    if not rule:
        return 1, u'导入后找不到规则「%s」：%s\n%s' % (RULE_NAME, summary, report)
    state['rule_id'] = rule['instanceId']
    ok = check(u'规则「%s」已启用，绑定了 1 个监控目标、3 组条件、1 个资源信息丰富、1 个通知策略' % RULE_NAME,
               rule.get('enabled') is True and [len(rule.get(k) or []) for k in (
                   'cmdb_instances_strategies', 'alert_condition_strategies', 'alert_metric_fill_strategies', 'alert_notify_strategies')] == [1, 3, 1, 1],
               json.dumps(dict((k, rule.get(k)) for k in ('enabled', 'cmdb_instances_strategies', 'alert_condition_strategies', 'alert_metric_fill_strategies', 'alert_notify_strategies')), ensure_ascii=False)[:700])
    state['arm_at'] = now()
    state['arm_log'] = report
    save_state(state)
    log(u'   规则 %s：%s 启用（判断间隔 granularity=%s）' % (rule['instanceId'], stamp(state['arm_at']), ARGS.granularity))
    return (0 if ok else 1), u''


def verify_fired(tool, state, events):
    u"""逐项核对三条告警。"""
    names = dict((condition_of(e), e) for e in events)
    ok_all = True
    for name, (level, fragments, metric_count) in wanted().items():
        event = names.get(name)
        if not event:
            ok_all = check(u'%s：告警已产生' % name, False, u'当前告警里没有这组条件的告警') and ok_all
            continue
        bad = []
        if event.get('level') != level:
            bad.append(u'等级是 %s，应为 %s' % (event.get('level'), level))
        content = event.get('originContent') or u''
        if u'failed' in content:
            bad.append(u'事件信息模板渲染出错：%s' % content[:200])
        for fragment in fragments:
            if fragment not in content:
                bad.append(u'事件信息里没有「%s」' % fragment)
        if len(event.get('metrics') or []) != metric_count:
            bad.append(u'同组指标 %d 个，应为 %d 个：%s' % (len(event.get('metrics') or []), metric_count, event.get('metricNames')))
        dims = event.get('alertDims') or {}
        if dims.get('osSystem') != ['Linux']:
            bad.append(u'告警维度 osSystem = %s，应为 ["Linux"]' % json.dumps(dims.get('osSystem'), ensure_ascii=False))
        if [dims.get('systemName')] != [[SYSTEM_NAME]]:
            bad.append(u'告警维度 systemName = %s，应为 ["%s"]' % (json.dumps(dims.get('systemName'), ensure_ascii=False), SYSTEM_NAME))
        notifies = event.get('notifies') or []
        if not notifies:
            bad.append(u'没有通知记录')
        for note in notifies:
            subject, body_text = note.get('subject') or u'', note.get('content') or u''
            if note.get('status') != 'sent':
                bad.append(u'通知状态是 %s' % note.get('status'))
            if u'failed' in subject or u'failed' in body_text:
                bad.append(u'通知模板渲染出错：%s' % (subject + body_text)[:300])
            # 标题以「【<等级显示名>】<告警对象>」开头；显示名以这个环境实际渲染的为准（从标题里读出来，解除通知的断言也用它）
            shown = re.match(u'^【(.+?)】', subject)
            shown = shown.group(1) if shown else u''
            DISPLAY_NAME[level] = shown
            if not shown or not subject.startswith(u'【%s】%s' % (shown, event.get('target'))):
                bad.append(u'通知标题不对：%s' % subject)
            for fragment in (u'所属系统：%s' % SYSTEM_NAME, u'操作系统：Linux', u'告警内容：', u'发生%s告警' % shown, u'/next/events/%s/detail' % event.get('eventId')):
                if fragment not in body_text:
                    bad.append(u'通知内容里没有「%s」' % fragment)
            if content.strip() not in body_text:
                bad.append(u'通知内容里没有带上事件信息原文')
        receivers = sorted([r.get('name') for r in event.get('alertReceivers') or []])
        if receivers != sorted([SYSTEM_OWNER, HOST_OWNER]):
            bad.append(u'通知接收人是 %s，应为 %s 和 %s' % (receivers, SYSTEM_OWNER, HOST_OWNER))
        if event.get('status') != 'sent':
            bad.append(u'事件状态是 %s' % event.get('status'))
        ok = check(u'%s：告警内容、丰富维度、通知（标题 / 内容 / 接收人 / 状态）都对' % name, not bad, u'；'.join(bad))
        ok_all = ok and ok_all
        log(u'      事件信息：%s' % content.replace(u'\n', u' ⏎ '))
        log(u'      同组指标：%s' % json.dumps([(m.get('metricDisplayName'), m.get('value')) for m in event.get('metrics') or []], ensure_ascii=False))
        if notifies:
            log(u'      通知标题：%s' % notifies[0].get('subject'))
            log(u'      通知内容：%s' % (notifies[0].get('content') or u'').replace(u'\n', u' ⏎ '))
        log(u'      首次告警 %s，最后告警 %s，告警次数 %s' % (stamp(event.get('startTime')), stamp(event.get('time')), event.get('alertCount')))
    return ok_all


def step_fire(tool, state):
    if 'rule_id' not in state:
        return 2, u'规则还没导入：先跑 arm'
    rule_id, deadline, seen = state['rule_id'], now() + ARGS.wait * 60, {}
    log(u'   等三组条件的告警（最长 %d 分钟；采集周期 5 分钟一个点）…' % ARGS.wait)
    while now() < deadline:
        events, d = active_events(rule_id)
        if d.get('code') not in (0, None):
            log(u'   查当前告警出错：%s' % d.get('error'))
        for event in events:
            name = condition_of(event)
            if name in wanted() and name not in seen:
                seen[name] = event['eventId']
                state.setdefault('fired', {})[name] = {'eventId': event['eventId'], 'alertId': event.get('alertId'), 'startTime': event.get('startTime'), 'time': event.get('time'),
                                                       'seen_at': now(), 'minutes_after_arm': round((now() - state['arm_at']) / 60.0, 1) if state.get('arm_at') else None}
                log(u'   %s  %s 报了：%s（启用后 %s 分钟）' % (stamp(now()), name, event['eventId'], state['fired'][name]['minutes_after_arm']))
                save_state(state)
        if len(seen) == len(wanted()):
            break
        time.sleep(20)
    events, _ = active_events(rule_id)
    io.open(os.path.join(WORK, 'events_fired.json'), 'w', encoding='utf-8').write(u'\n'.join([dump_event(e) for e in events]))
    if events:
        log(u'   事件的全部键：%s' % u', '.join(sorted(events[0].keys())))
    for name in wanted():
        if name not in seen:
            fired = [n for n in seen]
            hint = u'（「或」的 CPU 报了、「且」的两组没报 → 多半是判断间隔 granularity=%s 不触发：执行 arm --granularity 60 再试）' % ARGS.granularity \
                if u'System-CPU使用率' in fired else u''
            check(u'%s：在 %d 分钟内产生了告警%s' % (name, ARGS.wait, hint), False)
    if len(seen) != len(wanted()):
        return 1, u'有条件组没有全部触发：已触发 %s' % sorted(seen)
    ok = verify_fired(tool, state, events)
    return (0 if ok else 1), u''


def step_disarm(tool, state):
    if 'rule_id' not in state:
        return 2, u'规则还没导入：先跑 arm'
    ok, detail = do_disarm(tool, state)
    state['disarm_at'] = now()
    save_state(state)
    check(u'阈值已抬到不可能触发的值（三组条件各更新一条）', ok, detail)
    return (0 if ok else 1), u''


def step_recover(tool, state):
    if len([n for n in wanted() if n in (state.get('fired') or {})]) != len(wanted()):
        return 2, u'三条告警还没有全部触发：先跑 fire'
    rule_id, deadline = state['rule_id'], now() + ARGS.wait * 60
    log(u'   等三条告警自动解除（最长 %d 分钟）…' % ARGS.wait)
    recovered = {}
    while now() < deadline:
        history, _ = history_events(rule_id)
        for event in history:
            if not event.get('isRecover'):
                continue
            name = condition_of(event)
            # 只认 fire 时记下的那几条告警（同一个告警 ID）的解除事件，并且解除事件要比本轮告警新：
            # 同一个告警 ID 每轮验证都相同，历史里留着上一轮的解除事件，不比时间就会把旧的当成本轮的（2026-12-31 踩到）
            seen = state['fired'].get(name) or {}
            born = max(seen.get('time') or 0, seen.get('startTime') or 0, state.get('disarm_at') or 0)     # 本轮告警之后、抬高阈值之后才算
            if (name in wanted() and name not in recovered and event.get('alertId') == state['fired'][name].get('alertId')
                    and (event.get('time') or 0) > born and event.get('eventId') != state['fired'][name].get('eventId')):
                recovered[name] = event
                log(u'   %s  %s 解除了：%s（%s）' % (stamp(now()), name, event.get('eventId'), event.get('recoverType')))
                save_state(state)
        if len(recovered) == len(wanted()):
            break
        time.sleep(20)
    io.open(os.path.join(WORK, 'events_recovered.json'), 'w', encoding='utf-8').write(u'\n'.join([dump_event(e) for e in recovered.values()]))
    for name in wanted():
        if name not in recovered:
            check(u'%s：在 %d 分钟内自动解除' % (name, ARGS.wait), False, u'历史告警里没有这组条件的解除事件')
    if len(recovered) != len(wanted()):
        return 1, u'有告警没有自动解除：%s' % sorted(recovered)
    ok_all = True
    for name, event in recovered.items():
        bad = []
        if event.get('recoverType') != 'auto':
            bad.append(u'解除方式是 %s，应为 auto' % event.get('recoverType'))
        content = event.get('originContent') or u''
        if u'failed' in content:
            bad.append(u'解除信息模板渲染出错：%s' % content[:200])
        if RECOVER_MARK[name] not in content:
            bad.append(u'解除信息里没有「%s」：%s' % (RECOVER_MARK[name], content[:200]))
        notifies = event.get('notifies') or []
        if not notifies:
            bad.append(u'没有解除通知记录')
        for note in notifies:
            subject, body_text = note.get('subject') or u'', note.get('content') or u''
            if note.get('status') != 'sent':
                bad.append(u'解除通知状态是 %s' % note.get('status'))
            if u'failed' in subject or u'failed' in body_text:
                bad.append(u'解除通知模板渲染出错：%s' % (subject + body_text)[:300])
            shown = DISPLAY_NAME.get(CONDITIONS[name][0]) or u''
            if not subject.startswith(u'【恢复】%s' % event.get('target')):
                bad.append(u'解除通知标题不对：%s' % subject)
            for fragment in (u'%s告警已恢复' % shown, u'所属系统：%s' % SYSTEM_NAME, u'操作系统：Linux', u'解除信息：', u'持续 '):
                if fragment not in body_text:
                    bad.append(u'解除通知内容里没有「%s」' % fragment)
        dims = event.get('alertDims') or {}
        if dims.get('systemName') != [SYSTEM_NAME]:
            bad.append(u'解除事件的告警维度 systemName = %s' % json.dumps(dims.get('systemName'), ensure_ascii=False))
        ok = check(u'%s：自动解除，解除信息与解除通知都对' % name, not bad, u'；'.join(bad))
        ok_all = ok and ok_all
        log(u'      解除信息：%s' % content.replace(u'\n', u' ⏎ '))
        if notifies:
            log(u'      解除通知标题：%s' % notifies[0].get('subject'))
            log(u'      解除通知内容：%s' % (notifies[0].get('content') or u'').replace(u'\n', u' ⏎ '))
    left, _ = active_events(rule_id)
    mine = set([state['fired'][name].get('eventId') for name in wanted()])
    left = [event for event in left if event.get('eventId') in mine]          # 只看本轮验证的那几条（--only-and 时 CPU 那条不在此列）
    ok_all = check(u'当前告警里已经没有本轮验证的这几条告警（剩 %d 条）' % len(left), not left) and ok_all
    return (0 if ok_all else 1), u''


def step_finalize(tool, state):
    if 'rule_id' not in state:
        return 2, u'规则还没导入：先跑 arm'
    text = u''.join([io.open(os.path.join(HUB, rel), encoding='utf-8').read() for rel in (
        u'targets/监控目标_HOST.txt', u'conditions/告警条件_System.txt', u'enrich/资源信息丰富_HOST.txt', u'notify/通知策略_HOST.txt', u'rules/告警规则_主机基础资源告警.txt')])
    code, summary, report = run_tool(tool, u'预览', text)
    if code:
        return 1, u'交付版预览没通过：%s\n%s' % (summary, report)
    code, summary, report = run_tool(tool, u'导入', text)
    if code:
        return 1, u'交付版导入有失败项：%s\n%s' % (summary, report)
    rule = rows_by_name(tool, 'rule').get(RULE_NAME) or {}
    check(u'规则「%s」已改成交付参数并不启用' % RULE_NAME, rule.get('enabled') is False, json.dumps(dict((k, rule.get(k)) for k in ('enabled', 'priority')), ensure_ascii=False))
    conditions = rows_by_name(tool, 'condition')
    ok = True
    for name, expected in ((u'System-CPU使用率', (0.8, 0.9)), (u'System-内存使用率', (0.85, 0.9)), (u'System-文件系统使用率', (0.85, 0.92))):
        piece = conditions.get(name) or {}
        first_metric = ((piece.get('multiConditions') or [{}])[0]).get('metricName')
        if piece.get('conditionsOperator') == 'and':
            # 「且」：阈值在 andConditions（按等级分组，取使用率那个指标），判断窗口 / 命中个数 / 解除点数在策略级
            got = sorted([m.get('threshold') for group in piece.get('andConditions') or [] for m in group.get('metrics') or []
                          if m.get('name') == first_metric])
            timing = (piece.get('detectWindow'), piece.get('alertCount'), piece.get('recoverCount'), piece.get('granularity'))
            want, timing_label = (3, 3, 3, 60), u'连续 3 点触发、3 点解除、判断间隔 60'
        else:
            # 「或」：阈值在 multiConditions[0].comparators，判断窗口 / 命中个数 / 解除点数在条件项上
            first = (piece.get('multiConditions') or [{}])[0]
            got = sorted([c.get('threshold') for c in first.get('comparators') or []])
            timing = (first.get('detectWindow'), first.get('alertCount'), first.get('recoverCount'))
            want, timing_label = (3, 3, 1), u'连续 3 点触发、1 点解除'
        ok = check(u'%s：阈值 %s、告警收敛 60 分钟' % (name, list(expected)), got == sorted(expected) and piece.get('alertInterval') == 60,
                   u'阈值 %s、收敛 %s' % (got, piece.get('alertInterval'))) and ok
        ok = check(u'%s：%s' % (name, timing_label), timing == want, u'实际 %s，应为 %s' % (timing, want)) and ok
    code, summary, _report = run_tool(tool, u'预览', text)
    ok = check(u'交付版再预览：全部不变', code == 0 and u'不变 9' in summary and u'更新 0' in summary, summary) and ok
    state['finalized_at'] = now()
    save_state(state)
    return (0 if ok else 1), u''


def step_cleanup(tool, state):
    u"""删除规则与策略、清主机上的测试关系、删服务集与系统。"""
    problems = []
    for row in tool._search(tool.KINDS['rule']['model'], {'name': RULE_NAME}, tool.KINDS['rule']['fields']):
        tool._http('event', 'DELETE', '/api/v1/alert-rule/alert-rule/' + row['instanceId'], None, 'DeleteAlertRule')
    wanted = set(CONDITIONS) | {u'主机-agent状态正常', u'主机-操作系统与所属系统', u'主机-通知系统与主机负责人', u'主机-通知系统运维负责人'}
    for kind in ('notify', 'fill', 'condition', 'target'):
        for row in tool._search(tool.KINDS[kind]['model'], {'objectId': 'HOST'}, tool.KINDS[kind]['fields']):
            if row.get('name') in wanted:
                tool._http('event', 'DELETE', '/api/v1/alert-rule/general-delete/%s/%s' % (tool.KINDS[kind]['delete_type'], row['instanceId']), None, 'DeleteStrategy')
    for row in tool._search(tool.KINDS['notify_group']['model'], {'name': u'主机负责人'}, tool.KINDS['notify_group']['fields']):
        tool._http('alert', 'DELETE', '/api/v1/notify_group_strategy/' + row['instanceId'])
    # 只看本套的对象：平台上别的规则（比如用户自己建的）不归这里管，也不许动
    mine = set(CONDITIONS) | {u'主机-agent状态正常', u'主机-操作系统与所属系统', u'主机-通知系统与主机负责人',
                              u'主机-通知系统运维负责人', u'主机负责人', RULE_NAME}
    left = {}
    for kind in tool.KINDS:
        names = [tool._text(r.get('name')) for r in tool._search(tool.KINDS[kind]['model'], {}, tool.KINDS[kind]['fields']) if tool._text(r.get('name')) in mine]
        if names:
            left[kind] = names
    others = sum(alert_counts(tool).values()) - sum([len(names) for names in left.values()])
    if left:
        problems.append(u'本套的告警对象没删干净：%s' % json.dumps(left, ensure_ascii=False))
    if state.get('host_before') is not None:
        body = {'keys': ['instanceId'], 'disableNestedCreateInstance': True,
                'datas': [{'instanceId': HOST_ID, 'owner': [], 'serviceSets': []}]}
        code, rows, err = cmdb_write('import', 'HOST', '--body', json.dumps(body, ensure_ascii=False))
        hosts, _ = search('HOST', {'instanceId': HOST_ID}, ['instanceId', 'owner', 'serviceSets'])
        left = dict((k, hosts[0].get(k)) for k in ('owner', 'serviceSets')) if hosts else {}
        if left.get('owner') or left.get('serviceSets'):
            problems.append(u'主机的关系没清干净：%s（exit=%s %s）' % (json.dumps(left, ensure_ascii=False)[:200], code, err))
    for object_id, key, name in (('SERVICE_SET@ONEMODEL', 'service_set_id', SERVICE_SET_NAME), ('APP_SYSTEM@ONEMODEL', 'system_id', SYSTEM_NAME)):
        rows, _ = search(object_id, {'name': name}, ['instanceId'])
        for row in rows:
            code, _rows, err = cmdb_write('delete', object_id, '--instanceIds=' + row['instanceId'])
            if code:
                problems.append(u'删除 %s 失败：%s' % (name, err))
        left, _ = search(object_id, {'name': name}, ['instanceId'])
        if left:
            problems.append(u'%s 还在' % name)
    check(u'清理：本套的告警对象已删除、主机关系为空、验证用的系统与服务集已删除（平台上其余 %d 个告警对象不动）' % others, not problems, u'；'.join(problems))
    return (0 if not problems else 1), u''


STEPS = {'prepare': step_prepare, 'arm': step_arm, 'fire': step_fire, 'disarm': step_disarm, 'recover': step_recover,
         'finalize': step_finalize, 'cleanup': step_cleanup}


def run_step(tool, state, name):
    log(u'\n== %s（%s）' % (name, stamp(now())))
    code, detail = STEPS[name](tool, state)
    if code == 2:
        log(u'   前置条件不满足，没有写入：%s' % detail)
        return 2
    if detail:
        check(u'%s：执行成功' % name, False, detail)
    save_state(state)
    return code


def main():
    global ARGS
    parser = argparse.ArgumentParser(description=u'主机基础资源告警：真实触发、通知、解除的端到端')
    parser.add_argument('step', choices=sorted(STEPS) + ['all'])
    parser.add_argument('--env', default='172.30.0.232')
    parser.add_argument('--org', default=ORG)
    parser.add_argument('--user', default=USER)
    parser.add_argument('--granularity', type=int, default=0)
    parser.add_argument('--wait', type=int, default=15)
    parser.add_argument('--only-and', action='store_true', help=u'本轮只等、只核对「且」的两组条件（内存、文件系统）；CPU 那组不看不等')
    parser.add_argument('--no-disarm-on-fail', action='store_true', help='fire 超时或报错时不自动抬高阈值')
    args = parser.parse_args()
    ARGS = args
    if not os.path.isdir(WORK):
        os.makedirs(WORK)
    if args.step == 'all':
        io.open(STATE, 'w', encoding='utf-8').write(u'{}')
    tool = load_tool()
    state = load_state()
    order = ['prepare', 'arm', 'fire', 'disarm', 'recover', 'finalize'] if args.step == 'all' else [args.step]
    worst = 0
    try:
        for name in order:
            worst = max(worst, run_step(tool, state, name))
            if worst == 2:
                break
            if name == 'fire' and worst == 1 and not args.no_disarm_on_fail and state.get('rule_id'):
                ok, detail = do_disarm(tool, state)
                log(u'   fire 没通过：已自动把阈值抬高（%s），规则不再低阈值告警' % (u'成功' if ok else u'失败：' + detail[:300]))
                state['auto_disarmed_at'] = now()
                save_state(state)
    except Exception as error:
        import traceback
        traceback.print_exc()
        check(u'脚本没有报错', False, u'%s: %s' % (type(error).__name__, error))
        worst = 1
        if not args.no_disarm_on_fail and state.get('rule_id') and 'finalized_at' not in state:
            ok, detail = do_disarm(tool, state)
            log(u'   脚本报错：已自动把阈值抬高（%s）' % (u'成功' if ok else u'失败：' + detail[:300]))
            state['auto_disarmed_at'] = now()
    save_state(state)
    print(u'\n%s「%s」：%d 项通过，失败 %d 项%s' % (
        u'端到端' if args.step == 'all' else u'步骤', args.step, len(CHECKS) - len(FAILED), len(FAILED), u'' if not FAILED else u'：\n  ✗ ' + u'\n  ✗ '.join(FAILED)))
    return 1 if FAILED or worst else 0


if __name__ == '__main__':
    sys.exit(main())
