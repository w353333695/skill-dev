#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端回归：告警策略积木导入工具（直连目标环境，真调接口）。

做什么（按顺序，全部走工具的真实入口）：
  1. 导出：把目标环境里资源模型为 HOST 的已有策略导出成积木文本（只读）；
  2. 预览：一段带 E2E_ 前缀的积木（通知组 / 监控目标 / 告警条件 / 指标丰富 / 资源信息丰富 / 通知策略 / 规则各一个），断言全部是「新建」、退出码 0；
  3. 导入：断言 7 个全部新建；回读平台，核对实例存在与关键字段；
  4. 再预览：全部「不变」（幂等）；
  5. 改阈值再导入：只有告警条件是「更新」，回读阈值已变；
  6. 把 E2E 的积木从平台导出，再预览：全部「不变」（导出的文本可以原样导回去）；
  7. 清理：删除 E2E 建的规则、策略、通知组，回读确认已不存在，原有的策略实例一个不少。

会写入目标环境：7 个带 E2E_ 前缀的对象（新建的规则不启用），验证完删除。
不会碰：任何不带 E2E_ 前缀的对象。

用法：
  python3 -B e2e_alert_policy.py [--env 172.30.0.232] [--org 18832008] [--user easyops] [--keep]
    --keep  验证完不清理（排查用）；默认清理。
退出码：0 全部通过；1 有失败或清理没干净。
"""
import argparse
import importlib.util
import io
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLATFORMS = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
TOOL = os.path.join(PLATFORMS, 'hub', 'scripts', 'EasyOps开发脚本合集', 'tools', 'alert_policy_tool.py')
WORK = os.path.join(PLATFORMS, '.local', 'e2e-alert-policy')
PREFIX = 'E2E_'
CHECKS = []

PIECES = u'''#==== 通知组：E2E 主机负责人 ====
type: notify_group
name: E2E_通知组-主机负责人
object_id: HOST
self_fields: [owner]

---
#==== 监控目标：E2E 只监控 agent 状态正常的主机 ====
type: target
name: E2E_监控目标-HOST agent正常
object_id: HOST
scope: search
query:
  _agentStatus: 正常

---
#==== 告警条件：E2E 内存使用率 ====
type: condition
name: E2E_条件-内存使用率
object_id: HOST
kit: E2E
operator: or
interval: 60
event_template: |
  {{metricName}} 当前值 {{metricValue}}，{{metricDirection}} 阈值 {{metricThreshold}}
recover_template: |
  {{metricName}} 当前值 {{metricValue}}，{{metricDirection}} 阈值 {{metricThreshold}}，已恢复
suggestion: |
  1. 登录主机查看占用内存最高的进程
conditions:
  - metric: system_memory_actual_used_pct
    comparator: bigger_than
    thresholds: [info=0.6, warning=0.7, critical=0.9]
    window: 3
    count: 3
    recover: 1

---
#==== 指标丰富：E2E 内存告警时带出内存指标 ====
type: enrich
name: E2E_丰富-内存告警
object_id: HOST
kit: E2E
filter:
  - key: metricName
    comparator: eq
    value: system_memory_actual_used_pct
metrics: [system_memory_total, system_memory_actual_used_bytes]

---
#==== 资源信息丰富：E2E 告警带出操作系统类型与所属系统 ====
type: resource
name: E2E_丰富-主机系统
object_id: HOST
fields:
  - id: osSystem
    path: osSystem
    label: 操作系统类型
  - id: systemName
    path: serviceSets.system.name
    label: 所属系统

---
#==== 通知策略：E2E 通知系统运维负责人 ====
type: notify
name: E2E_通知-系统运维负责人
object_id: HOST
configs:
  - level: warning
    methods: [email]
    relations: [serviceSets.system.owner]
    groups: [E2E_通知组-主机负责人]
  - level: critical
    methods: [email]
    relations: [serviceSets.system.owner]
content_template: |
  {{time|ts2str:'%H:%M'}}发生{{levelName}}告警
  告警资源：{{target}}
  告警信息：{{originContent}}

---
#==== 告警规则：E2E 把积木组合起来 ====
type: rule
name: E2E_规则-主机告警
object_id: HOST
priority: 50
enabled: false
targets: [E2E_监控目标-HOST agent正常]
conditions: [E2E_条件-内存使用率]
enrich: [E2E_丰富-内存告警, E2E_丰富-主机系统]
notifies: [E2E_通知-系统运维负责人]
'''
CONDITION_NAME = u'E2E_条件-内存使用率'


def load_tool():
    sys.dont_write_bytecode = True      # 工具源码在 hub 里，不在它旁边留 __pycache__
    spec = importlib.util.spec_from_file_location('alert_policy_tool_e2e', TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class E2E(object):
    def __init__(self, env, org, user):
        self.env, self.org, self.user = env, org, user
        self.tool = load_tool()
        self.KINDS = self.tool.KINDS
        os.environ['EASYOPS_ORG'], os.environ['EASYOPS_USER'] = org, user
        for service, port in self.tool.PORTS.items():
            self.tool.BASE_URLS[service] = 'http://%s:%d' % (env, port)
        if not os.path.isdir(WORK):
            os.makedirs(WORK)

    def run(self, action, text='', *extra):
        command = [sys.executable, '-B', TOOL, '--action', action, '--base-url', 'http://%s' % self.env] + list(extra)
        env = dict(os.environ, PYTHONIOENCODING='utf-8')
        if text:
            path = os.path.join(WORK, 'input-%d.txt' % int(time.time() * 1000))
            io.open(path, 'w', encoding='utf-8').write(text)
            command += ['--text-file', path]
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        out = done.stdout.decode('utf-8', 'replace')
        summary = out.split('##SUMMARY##\n', 1)[1].split('\n', 1)[0] if '##SUMMARY##' in out else ''
        report = out.split('##REPORT##\n', 1)[1].split('##EXPORTED##', 1)[0] if '##REPORT##' in out else ''
        exported = out.split('##EXPORTED##\n', 1)[1] if '##EXPORTED##' in out else ''
        print(u'   [%s] exit=%d  %s' % (action, done.returncode, summary))
        return done.returncode, summary, report, exported

    def rows(self, kind, name_prefix=PREFIX):
        found = []
        for row in self.tool._search(self.tool.KINDS[kind]['model'], {}, self.tool.KINDS[kind]['fields']):
            if self.tool._text(row.get('name')).startswith(name_prefix):
                found.append(row)
        return found

    def snapshot(self):
        return dict((kind, sorted([self.tool._text(r.get('instanceId')) for r in self.rows(kind, '') if not self.tool._text(r.get('name')).startswith(PREFIX)]))
                    for kind in self.tool.KINDS)

    def one(self, kind, name):
        rows = [r for r in self.rows(kind) if r.get('name') == name]
        assert len(rows) == 1, u'%s 里名为「%s」的有 %d 个' % (kind, name, len(rows))
        return rows[0]

    def rule_page_query(self, monitor_resource_name):
        u"""照列表页的请求体调列表接口（SearchAlertRulesV2），返回列表里的规则名。"""
        body = {'query': {'alertRuleType': {'$ne': 'abnormal'}}, 'sort': [{'key': 'ctime', 'order': -1}],
                'monitorResourceName': monitor_resource_name, 'name': None, 'metric': None, 'dimFilter': '', 'effectiveTimeFilter': None,
                'instanceId': None, 'page': 1, 'pageSize': 50,
                'fields': ['name', 'instanceId', 'enabled']}
        data = self.tool._http('event', 'POST', '/api/v2/alert-rule/alert-rule/search', body, 'SearchAlertRulesV2')      # 工具的 _http 会自动加上 easyops.api.event_center.alert_rule. 前缀
        return [self.tool._text(row.get('name')) for row in ((data.get('data') or {}).get('list') or [])]

    def clean(self):
        for row in self.rows('rule'):
            self.tool._http('event', 'DELETE', '/api/v1/alert-rule/alert-rule/' + row['instanceId'], None, 'DeleteAlertRule')
        for kind in ('notify', 'fill', 'condition', 'target'):
            for row in self.rows(kind):
                self.tool._http('event', 'DELETE', '/api/v1/alert-rule/general-delete/%s/%s' % (self.tool.KINDS[kind]['delete_type'], row['instanceId']), None, 'DeleteStrategy')
        for row in self.rows('notify_group'):
            self.tool._http('alert', 'DELETE', '/api/v1/notify_group_strategy/' + row['instanceId'])
        left = sum([len(self.rows(kind)) for kind in self.tool.KINDS])
        assert left == 0, u'清理后还有 %d 个 %s 开头的对象' % (left, PREFIX)
        print(u'   清理完成，平台上已没有 %s 开头的对象' % PREFIX)


def main():
    parser = argparse.ArgumentParser(description='告警策略积木导入工具的端到端回归')
    parser.add_argument('--env', default='172.30.0.232')
    parser.add_argument('--org', default='18832008')
    parser.add_argument('--user', default='easyops')
    parser.add_argument('--keep', action='store_true')
    args = parser.parse_args()
    e2e, failed = E2E(args.env, args.org, args.user), []

    def step(title, function):
        print(u'\n== %s' % title)
        try:
            function()
        except Exception as error:      # noqa: B902 - 逐项记录，跑完一起看
            failed.append(u'%s：%s' % (title, error))
            print(u'   ✗ %s' % error)

    def s1():
        code, summary, _report, exported = e2e.run('导出', '', '--object-id', 'HOST')
        assert code == 0, summary
        io.open(os.path.join(WORK, 'exported-HOST.txt'), 'w', encoding='utf-8').write(exported)
        if exported.strip():                      # 目标环境里这个模型有策略：导出的文本里有监控目标，各段带块头
            assert u'#==== 告警规则：' in exported and u'type: target' in exported, exported[:600]
            CHECKS.append(u'导出（%s）' % summary.split(u'（', 1)[1].rstrip(u'）'))
        else:                                     # 目标环境里这个模型没有任何策略：导出为空，也是对的
            assert u'没有模型' in summary, summary
            CHECKS.append(u'导出：目标环境里 HOST 还没有策略，导出为空')

    def s2():
        left = sum([len(e2e.rows(kind)) for kind in e2e.KINDS])
        assert left == 0, u'目标环境里已经有 %d 个 %s 开头的对象，先清理再跑' % (left, PREFIX)
        code, summary, report, _ = e2e.run('预览', PIECES)
        assert code == 0 and u'错误 0' in summary and u'将新建 7' in summary, summary + u'\n' + report

    def s3():
        code, summary, report, _ = e2e.run('导入', PIECES)
        assert code == 0 and u'新建 7' in summary and u'不变 0' in summary, summary + u'\n' + report
        target = e2e.one('target', u'E2E_监控目标-HOST agent正常')
        assert target['instances']['type'] == 'search' and target['instances']['query'] == {'_agentStatus': u'正常'}, target['instances']
        condition = e2e.one('condition', CONDITION_NAME)
        assert condition['conditionsOperator'] == 'or' and condition['alertInterval'] == 60
        comparators = condition['multiConditions'][0]['comparators']
        assert sorted([(c['level'], c['threshold']) for c in comparators]) == [('critical', 0.9), ('info', 0.6), ('warning', 0.7)], comparators
        assert condition['multiConditions'][0]['alertCount'] == 3 and condition['multiConditions'][0]['detectWindow'] == 3
        assert condition['templates']['originContentTemplate'].startswith(u'{{metricName}} 当前值')
        assert condition['suggestion'].startswith(u'1. 登录主机')
        fill = e2e.one('fill', u'E2E_丰富-内存告警')
        assert fill['fillType'] == 'metric' and [m['metricName'] for m in fill['metrics']] == ['system_memory_total', 'system_memory_actual_used_bytes']
        assert fill['match']['filter']['conditionGroup'][0]['conditionList'][0]['value'] == 'system_memory_actual_used_pct'
        resource = e2e.one('fill', u'E2E_丰富-主机系统')
        assert resource['fillType'] == 'resourceInfo' and resource.get('metrics') in (None, []), dict((k, resource.get(k)) for k in ('fillType', 'metrics', 'fields'))
        assert [(f['id'], f['key'], f['label']) for f in resource['fields']] == [
            ('osSystem', 'osSystem', u'操作系统类型'), ('systemName', 'serviceSets.system.name', u'所属系统')], resource.get('fields')
        group = e2e.one('notify_group', u'E2E_通知组-主机负责人')
        assert group['receiverFields'] == ['owner'] and group['objectId'] == 'HOST'
        notify = e2e.one('notify', u'E2E_通知-系统运维负责人')
        configs = dict([(c['level'], c) for c in notify['notifyConfigs']])
        assert configs['warning']['methods'] == ['email'] and configs['warning']['receiverRelations'] == ['serviceSets.system.owner']
        assert configs['warning']['receiverStrategyList'] == [group['instanceId']], configs['warning']
        assert notify['templates']['contentTemplate'].startswith(u'{{time|'), notify['templates']
        rule = e2e.one('rule', u'E2E_规则-主机告警')
        assert rule['enabled'] is False and rule['priority'] == 50
        # 「适用资源对象」= 模型 ID：告警规则列表页按它筛选，为空的规则在列表里看不到（1.0.3 及之前用积木新建的规则就是空的）
        assert rule.get('monitorResourceName') == 'HOST', dict((k, rule.get(k)) for k in ('monitorResourceName', 'objectId'))
        # 用列表页的原始查询条件（前端 Pages/AlertRule/AlertRule/AlertRule/route.yaml 表格数据源）查一次：这条规则要出现在列表里
        listed = e2e.rule_page_query('HOST')
        assert u'E2E_规则-主机告警' in listed, listed
        ids = dict((kind, e2e.one(kind, name)['instanceId']) for kind, name in (
            ('target', u'E2E_监控目标-HOST agent正常'), ('condition', CONDITION_NAME), ('notify', u'E2E_通知-系统运维负责人')))
        for relation, kind in (('cmdb_instances_strategies', 'target'), ('alert_condition_strategies', 'condition'),
                               ('alert_notify_strategies', 'notify')):
            assert [x['instanceId'] for x in rule[relation]] == [ids[kind]], (relation, rule[relation])
        # 规则上绑了两个丰富策略（指标丰富、资源信息丰富），顺序与积木里写的一致
        fill_ids = [e2e.one('fill', name)['instanceId'] for name in (u'E2E_丰富-内存告警', u'E2E_丰富-主机系统')]
        assert [x['instanceId'] for x in rule['alert_metric_fill_strategies']] == fill_ids, rule.get('alert_metric_fill_strategies')
        CHECKS.append(u'导入后回读：监控目标 / 告警条件 / 指标丰富 / 资源信息丰富 / 通知组 / 通知策略 / 规则的绑定关系都对')

    def s4():
        code, summary, report, _ = e2e.run('预览', PIECES)
        assert code == 0 and u'将新建 0、更新 0、不变 7' in summary, summary + u'\n' + report

    def s5():
        changed = PIECES.replace(u'thresholds: [info=0.6, warning=0.7, critical=0.9]', u'thresholds: [info=0.6, warning=0.75, critical=0.9]')
        code, summary, report, _ = e2e.run('导入', changed)
        assert code == 0 and u'新建 0、更新 1、不变 6' in summary and (CONDITION_NAME in report), summary + u'\n' + report
        comparators = dict([(c['level'], c['threshold']) for c in e2e.one('condition', CONDITION_NAME)['multiConditions'][0]['comparators']])
        assert comparators['warning'] == 0.75, comparators
        code, summary, _report, _ = e2e.run('预览', PIECES)
        assert u'更新 1' in summary and u'0.75 → 0.7' in _report, summary + u'\n' + _report
        code, summary, _report, _ = e2e.run('预览', PIECES, '--overwrite', u'否')
        assert code == 0 and u'保持现状 1' in summary, summary

    def s6():
        code, _summary, _report, exported = e2e.run('导出', '', '--object-id', 'HOST')
        assert code == 0
        blocks = [u'#==== ' + block for block in exported.split(u'#==== ')[1:] if u'name: ' + PREFIX in block]
        mine = u''.join([block if block.endswith(u'\n') else block + u'\n' for block in blocks])
        assert mine.count(u'#====') == 7, mine[:400]
        io.open(os.path.join(WORK, 'exported-E2E.txt'), 'w', encoding='utf-8').write(mine)
        code, summary, report, _ = e2e.run('预览', mine)
        assert code == 0 and u'不变 7' in summary and u'更新 0' in summary, summary + u'\n' + report

    def s6b():
        u"""积木分几个文件导入：先导策略，再单独导一段规则——规则引用的是平台上已有的策略，不在这一段文本里。"""
        code, _summary, _report, exported = e2e.run('导出', '', '--object-id', 'HOST')
        assert code == 0
        mine = [u'#==== ' + block for block in exported.split(u'#==== ')[1:] if u'name: ' + PREFIX in block]
        rules = [block for block in mine if u'type: rule' in block]
        assert len(rules) == 1, len(rules)
        io.open(os.path.join(WORK, 'rule-only.txt'), 'w', encoding='utf-8').write(rules[0])
        code, summary, report, _ = e2e.run('预览', rules[0])
        assert code == 0 and u'不变 1' in summary and u'错误 0' in summary, summary + u'\n' + report
        # 引用一个不存在的积木：预览就报错，不写入
        code, summary, report, _ = e2e.run('预览', rules[0].replace(u'conditions: [', u'conditions: [不存在的条件, '))
        assert code == 2 and u'错误 1' in summary and u'不存在' in report, summary + u'\n' + report
        CHECKS.append(u'规则引用平台上已有的策略可以分段导入；引用不存在的积木时预览报错')

    def s7():
        code, summary, report, _ = e2e.run('预览', u'type: condition\nname: x\nobject_id: HOST\nconditions:\n  - metric: a\n    comparator: bigger\n    thresholds: [info=60]\n')
        assert code == 2 and u'没有写入' in summary and u'取值不对' in report, summary + u'\n' + report
        code, summary, report, _ = e2e.run('预览', u'type: notify\nname: x\nobject_id: HOST\nconfigs:\n  - level: warning\n    methods: [email]\n    groups: [不存在的通知组]\n')
        assert code == 2 and u'错误 1' in summary and u'不存在' in report, summary + u'\n' + report
        before = e2e.snapshot()
        assert sum([len(e2e.rows(kind)) for kind in e2e.KINDS]) == 7
        if not args.keep:
            e2e.clean()
        after = e2e.snapshot()
        assert before == after, u'清理前后的原有对象不一致'

    step('1. 导出目标环境已有的策略（只读）', s1)
    step('2. 预览：7 个积木全部是新建', s2)
    step('3. 导入并回读', s3)
    step('4. 再预览：全部不变', s4)
    step('5. 改阈值再导入：只更新告警条件', s5)
    step('6. 从平台导出的积木原样导回去：全部不变', s6)
    step('6b. 分段导入：规则引用平台上已有的策略', s6b)
    step('7. 错误的文本不写入；清理并核对原有对象', s7)
    print(u'\n端到端%s：%d 个步骤，失败 %d 个' % (u'通过' if not failed else u'未通过', 8, len(failed)))
    for line in failed:
        print(u'  ✗ ' + line)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
