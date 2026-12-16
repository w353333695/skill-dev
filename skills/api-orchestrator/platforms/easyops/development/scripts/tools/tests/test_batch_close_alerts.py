"""批量关闭告警工具的离线回归。

覆盖：入参解析、安全约束（执行必须指定模型或指标、缺组织号/地址时不发请求）、只读检查、翻页与去重、
指标显示名降级、告警模型解析、预览报告不截断、执行的分批提交、批量失败后的逐条隔离、关闭后回查、
试运行不发关闭请求、真实 HTTP 请求头与请求体、平台变量注入模式、命令行入口、
以及工具包构建脚本（结构、自检、可复现、成品与源码一致）。

全部离线：接口一律用按真实响应形态构造的假数据替换，不连接任何环境；真实 HTTP 用本机回环的临时服务。

运行:
    python3 -m unittest discover -s <本目录> -p 'test_batch_close_alerts.py'

被测源码默认取 Hub 成品源码，可用环境变量 BATCH_CLOSE_ALERTS_SRC 指向其它文件。
"""
import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True          # Hub 目录里不能出现 __pycache__

TESTS_DIR = Path(__file__).resolve().parent
PLATFORMS_DIR = TESTS_DIR.parents[3]     # tests → tools → scripts → development → easyops
HUB_SOURCE = PLATFORMS_DIR / 'hub' / 'scripts' / 'EasyOps开发脚本合集' / 'tools' / 'batch_close_alerts.py'
SOURCE = Path(os.environ.get('BATCH_CLOSE_ALERTS_SRC') or HUB_SOURCE)
BUILDER = PLATFORMS_DIR / 'development' / 'scripts' / 'tools' / 'build_batch_close_alerts_tool.py'
PY2CHECK = PLATFORMS_DIR / 'development' / 'scripts' / 'py2check.py'
HUB_PACKAGE = PLATFORMS_DIR / 'hub' / 'tools' / u'工具_批量关闭告警_1.0.1.tool.tar.gz'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = load('batch_close_alerts', SOURCE)

# 测试用的临时目录放在项目内的 tmp/ 下（工作区规则：不向工作目录外写文件）；可用环境变量改位置
SCRATCH_ROOT = Path(os.environ.get('BATCH_CLOSE_ALERTS_SCRATCH') or
                    (PLATFORMS_DIR.parents[3] / 'tmp' / 'batch-close-alerts-tests'))
ENV = {'EASYOPS_ORG': '1888', 'EASYOPS_USER': 'easyops',
       'EASYOPS_ALERT_SERVICE_BACKEND_URL': 'http://alert.test:8131',
       'EASYOPS_CMDB_BACKEND_URL': 'http://cmdb.test:8079'}


def clean_env(extra=None):
    """去掉会影响被测代码的环境变量，再放上测试用的地址与身份。"""
    env = dict([(key, value) for key, value in os.environ.items() if not key.startswith('EASYOPS_')])
    env.pop('LOG_LEVEL', None)
    env.update(ENV)
    env.update(extra or {})
    return env


def event(event_id, **overrides):
    """按现网返回行的形态构造一条未恢复告警。"""
    row = {'_id': event_id, 'eventId': event_id, 'alertId': 'a' * 32, 'batchId': 'a' * 32 + '-1781236353',
           'source': 'system', 'objectId': 'HOST', 'instanceId': '6536ddfbb43f1',
           'target': u'192.168.110.24(正常)', 'metricName': 'system_cpu_total_norm_pct',
           'metricDisplayName': u'CPU使用率', 'level': 'critical', 'status': 'sent', 'operatingStatus': '',
           'isGroup': False, 'isRecover': False, 'type': 'alert', 'startTime': 1781236353, 'time': 1792866997,
           'alertCount': 3, 'originContent': u'CPU使用率: 23.72%大于10.00%，变化绝对值0.14大于0.12',
           'ruleId': '65378de2138a1', 'responder': '', 'responderShowName': ''}
    row.update(overrides)
    return row


def ids(prefix, count):
    """生成 count 个合法形态的告警事件 ID（24 位小写 hex）。"""
    return ['%s%023d' % (prefix, number) for number in range(count)]


class FakeApi(object):
    """按真实接口语义构造的假告警服务：查询按 query 过滤后分页；关闭对一批 ID 整批生效或整批失败。"""

    MODELS = {'6536dc5d1e0ad': ('HOST', u'主机'), '6536dc5d20a79': ('PHYSICAL_SERVER@ONEMODEL', u'物理服务器')}

    def __init__(self, rows):
        self.rows = dict([(row['eventId'], row) for row in rows])
        self.bad_ids = set()          # 关闭接口取不到的 ID：整批失败
        self.stuck_ids = set()        # 已受理但一直显示为未恢复的 ID
        self.fail_display = False     # 带显示名的查询报服务端错误
        self.first_error = None       # 第一次查询抛出的异常
        self.overlap = None           # 翻页时重复出现的行（模拟翻页期间数据移动）
        self.calls = []
        self.recover_calls = []       # 每次关闭请求提交的 ID 列表（按尝试顺序）

    def __call__(self, method, base_url, path, body=None, timeout=30, allow_non_json=False):
        tool._headers()                  # 与真实接口层一致：组织号或用户请求头缺失时在这里就停
        self.calls.append({'method': method, 'base': base_url, 'path': path, 'body': body,
                           'timeout': timeout, 'allow_non_json': allow_non_json})
        if path == tool.SEARCH_PATH:
            return self.search(body)
        if path == tool.RECOVER_PATH:
            return self.recover(body)
        if path.endswith('/CMDB_MODEL@EASYOPS/instance/_search'):
            return self.cmdb(body)
        raise AssertionError('unexpected path: %s' % path)

    def search(self, body):
        if self.first_error is not None:
            error, self.first_error = self.first_error, None
            raise error
        if body.get('displayNameEnabled') and self.fail_display:
            raise tool.ApiError(u'HTTP 500 POST alert.test:8131%s：get metric info fail' % tool.SEARCH_PATH,
                                500, 'get metric info fail')
        matched = []
        for row in self.rows.values():
            for key, condition in (body.get('query') or {}).items():
                values = condition['$in'] if isinstance(condition, dict) else [condition]
                if str(row.get(key)) not in [str(value) for value in values]:
                    break
            else:
                matched.append(row)
        matched.sort(key=lambda row: row.get('startTime', 0))
        page, size = int(body['page']), int(body['page_size'])
        window = matched[(page - 1) * size:page * size]
        if page == 2 and self.overlap is not None:
            window = window + [self.overlap]
        return {'code': 0, 'codeExplain': '', 'error': '',
                'data': {'page': page, 'page_size': size, 'total': len(matched), 'list': window}}

    def recover(self, body):
        sent = list(body.get('ids') or [])
        self.recover_calls.append(sent)          # 记录每一次尝试，包括失败的整批与失败的单条
        if [item for item in sent if item in self.bad_ids]:
            raise tool.ApiError(u'HTTP 500 POST alert.test:8131%s：invalid id' % tool.RECOVER_PATH, 500,
                                'invalid id x: encoding/hex: invalid byte')
        for event_id in sent:
            if event_id not in self.stuck_ids:
                self.rows.pop(event_id, None)
        return {}

    def cmdb(self, body):
        wanted = [clause[key]['$eq'] for clause in body['query']['$or'] for key in clause]
        rows = [{'instanceId': instance_id, 'objectId': value[0], 'objectName': value[1]}
                for instance_id, value in self.MODELS.items() if instance_id in wanted or value[0] in wanted]
        return {'code': 0, 'error': '', 'message': '', 'data': {'list': rows, 'total': len(rows)}}

    def paths(self):
        return [call['path'] for call in self.calls]


def run_main(api, argv=(), injected=None, patches=None):
    """在进程内跑 main：替换接口层与输出层，命令行与按平台变量注入两种入参都支持。返回 (退出码, 输出, 接口层)。"""
    outputs = []
    managers = [patch.object(tool, '_http', api), patch.object(tool, '_emit', lambda items: outputs.extend(items)),
                patch.object(tool, 'AGENT_CONFIG_CACHE', ('', '')),
                patch.dict(tool.CLI, {'dry_run': False, 'base_url': ''}, clear=True),
                patch.dict(os.environ, clean_env(injected), clear=True),
                patch.object(sys, 'argv', ['batch_close_alerts.py'] + list(argv))]
    for target in patches or []:
        managers.append(target)
    for manager in managers:
        manager.__enter__()
    try:
        code = tool.main()
    finally:
        for manager in reversed(managers):
            manager.__exit__(None, None, None)
    return code, dict(outputs), api


class InputParsingTest(unittest.TestCase):
    def test_values_accepts_lists_json_and_separators(self):
        self.assertEqual(tool._values(None), [])
        self.assertEqual(tool._values(u'  '), [])
        self.assertEqual(tool._values(['b', 'a', 'b']), ['b', 'a'])
        self.assertEqual(tool._values(u'["m1", "m2"]'), ['m1', 'm2'])
        self.assertEqual(tool._values(u'm1, m2；m3\nm1，m2'), ['m1', 'm2', 'm3'])
        self.assertEqual(tool._values([{'instanceId': 'x'}, {'objectId': 'y'}]), ['x', 'y'])

    def test_build_query_uses_in_for_multiple_values(self):
        self.assertEqual(tool._build_query(['system'], [], []), {'source': 'system'})
        self.assertEqual(tool._build_query(['a', 'b'], ['HOST'], ['m1', 'm2']),
                         {'source': {'$in': ['a', 'b']}, 'objectId': 'HOST', 'metricName': {'$in': ['m1', 'm2']}})

    def test_display_helpers(self):
        self.assertEqual(tool._respond_state(''), u'未响应')
        self.assertEqual(tool._respond_state(None), u'未响应')
        self.assertEqual(tool._respond_state('responded'), u'已响应')
        self.assertEqual(tool._respond_state('other'), 'other')
        self.assertEqual(tool._format_time(None), u'-')
        self.assertEqual(len(tool._format_time(1781236353)), 19)
        self.assertEqual(tool._int('12'), 12)
        self.assertEqual(tool._int(''), None)


class GuardTest(unittest.TestCase):
    def test_execute_requires_model_or_metric_and_sends_nothing(self):
        for argv in (['--action', u'执行'], ['--action', u'执行', '--alert-source', 'system']):
            api = FakeApi([event(ids('a', 1)[0])])
            with self.assertRaises(tool.GuardError) as caught:
                run_main(api, argv)
            self.assertIn(u'告警模型', caught.exception.message)
            self.assertEqual(api.calls, [], '被安全约束拒绝时不能发出任何请求')

    def test_bad_action_and_unknown_flag_are_rejected(self):
        api = FakeApi([])
        with self.assertRaises(tool.GuardError):
            run_main(api, ['--action', u'关闭', '--alert-model', 'HOST'])
        with self.assertRaises(tool.GuardError) as caught:
            run_main(api, ['--bogus', '1'])
        self.assertIn(u'bogus', caught.exception.message)
        self.assertEqual(api.calls, [])

    def test_missing_org_or_address_stops_before_any_request(self):
        api = FakeApi([])
        env = {'EASYOPS_ORG': ''}
        with self.assertRaises(tool.GuardError) as caught:
            run_main(api, [], injected=env)
        self.assertIn(u'组织', caught.exception.message)
        api = FakeApi([])
        with self.assertRaises(tool.GuardError) as caught:
            run_main(api, [], injected={'EASYOPS_ALERT_SERVICE_BACKEND_URL': ''})
        self.assertIn(u'告警服务地址', caught.exception.message)
        self.assertEqual(api.calls, [])

    def test_preflight_failure_reports_cause_and_hint(self):
        api = FakeApi([])
        api.first_error = tool.ApiError(u'POST alert.test:8131%s 连接或读取失败：Connection refused' % tool.SEARCH_PATH)
        with self.assertRaises(tool.GuardError) as caught:
            run_main(api, [])
        self.assertIn(u'没有查询也没有关闭任何告警', caught.exception.message)
        self.assertIn(u'EASYOPS_ALERT_SERVICE_BACKEND_URL', caught.exception.message)
        self.assertEqual(len(api.calls), 1, '只读检查失败后不能再往下查询')
        self.assertEqual(api.calls[0]['timeout'], tool.PREFLIGHT_TIMEOUT)

    def test_too_many_matches_aborts_without_closing(self):
        api = FakeApi([event(event_id) for event_id in ids('a', 5)])
        with self.assertRaises(tool.GuardError) as caught:
            run_main(api, ['--action', u'执行', '--alert-metric', 'system_cpu_total_norm_pct'], patches=[patch.object(tool, 'MAX_EVENTS', 4)])
        self.assertIn(u'超过单次上限', caught.exception.message)
        self.assertEqual(tool.RECOVER_PATH in api.paths(), False)


class PreviewTest(unittest.TestCase):
    def test_lists_every_match_across_pages_without_truncation(self):
        api = FakeApi([event(event_id) for event_id in ids('a', 250)])
        code, outputs, _api = run_main(api, ['--alert-model', 'HOST'], patches=[patch.object(tool, 'PAGE_SIZE', 100)])
        report = outputs['report']
        self.assertEqual(code, 0)
        self.assertEqual(tool.RECOVER_PATH in api.paths(), False)
        self.assertEqual(len([call for call in api.calls if call['path'] == tool.SEARCH_PATH]), 1 + 3)   # 检查 1 次 + 3 页
        self.assertIn(u'命中：250 条', report)
        self.assertIn(u'[250]', report)
        self.assertNotIn(u'其余', report)
        self.assertIn(u'告警来源=system；告警模型=主机(HOST)；告警指标=不限', report)
        self.assertIn(u'未关闭', outputs['summary'])

    def test_request_body_matches_verified_contract(self):
        api = FakeApi([event(ids('a', 1)[0])])
        run_main(api, ['--alert-source', 'system,other', '--alert-metric', 'm1\nm2'])
        search = [call for call in api.calls if call['path'] == tool.SEARCH_PATH][-1]['body']
        self.assertEqual(search['st'], '0')
        self.assertEqual(search['et'], '')
        self.assertEqual(search['hasOrder'], False)
        self.assertEqual(search['withCurrentStepUsers'], False)
        self.assertEqual(search['displayNameEnabled'], True)
        self.assertEqual(search['sort'], 'startTime')
        self.assertEqual(search['query'], {'source': {'$in': ['system', 'other']}, 'metricName': {'$in': ['m1', 'm2']}})
        self.assertNotIn('*', search['fields'])
        for name in ('eventId', 'metricDisplayName', 'operatingStatus', 'originContent'):
            self.assertIn(name, search['fields'])
        self.assertTrue(all(call['base'] == 'http://alert.test:8131' for call in api.calls))

    def test_model_is_resolved_through_cmdb_and_labelled(self):
        api = FakeApi([event(ids('a', 1)[0])])
        _code, outputs, _api = run_main(api, ['--alert-model', '6536dc5d1e0ad'])
        search = [call for call in api.calls if call['path'] == tool.SEARCH_PATH][-1]['body']
        self.assertEqual(search['query'], {'source': 'system', 'objectId': 'HOST'})
        self.assertIn(u'告警模型=主机(HOST)', outputs['report'])

    def test_model_object_id_skips_cmdb(self):
        api = FakeApi([])
        _code, outputs, _api = run_main(api, ['--alert-model', 'ORACLE@ONEMODEL', 'action=预览'])
        self.assertEqual([call for call in api.calls if 'CMDB_MODEL' in call['path']], [])
        self.assertIn(u'告警模型=ORACLE@ONEMODEL', outputs['report'])
        self.assertIn(u'没有符合条件的未恢复告警', outputs['report'])

    def test_unknown_model_is_rejected(self):
        api = FakeApi([])
        with self.assertRaises(tool.GuardError) as caught:
            run_main(api, ['--alert-model', 'no-such-model'])
        self.assertIn(u'无法对应到唯一的 CMDB 模型', caught.exception.message)
        self.assertEqual(len(api.calls), 2, '只读检查 1 次 + CMDB 查询 1 次，不再查告警')

    def test_display_name_degrades_when_metric_lookup_fails(self):
        api = FakeApi([event(ids('a', 1)[0])])
        api.fail_display = True
        code, outputs, _api = run_main(api, [])
        searches = [call['body']['displayNameEnabled'] for call in api.calls if call['path'] == tool.SEARCH_PATH]
        self.assertEqual((code, searches), (0, [False, True, False]))       # 检查、带显示名失败、降级重试
        self.assertIn(u'指标显示名：未取到', outputs['report'])

    def test_display_name_degrade_does_not_hide_client_errors(self):
        api = FakeApi([])
        api.first_error = tool.ApiError(u'HTTP 400 POST alert.test:8131%s：必填key page 不存在' % tool.SEARCH_PATH,
                                        400, u'必填key page 不存在')
        with patch.object(tool, '_http', api), patch.dict(os.environ, clean_env(), clear=True):
            with self.assertRaises(tool.ApiError) as caught:
                tool._search_active('http://alert.test:8131', {})
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(len(api.calls), 1, '客户端错误不做降级重试')

    def test_duplicate_row_across_pages_is_listed_once(self):
        rows = [event(event_id) for event_id in ids('a', 6)]
        api = FakeApi(rows)
        api.overlap = rows[0]
        _code, outputs, _api = run_main(api, [], patches=[patch.object(tool, 'PAGE_SIZE', 3)])
        self.assertEqual(outputs['report'].count(u'eventId=%s' % rows[0]['eventId']), 1)
        self.assertIn(u'[6]', outputs['report'])
        self.assertNotIn(u'[7]', outputs['report'])

    def test_responded_alerts_are_listed_with_state(self):
        api = FakeApi([event(ids('a', 1)[0], operatingStatus='responded')])
        _code, outputs, _api = run_main(api, [])
        self.assertIn(u'响应状态=已响应', outputs['report'])
        self.assertIn(u'不按响应状态过滤', outputs['report'])


class ExecuteTest(unittest.TestCase):
    def rows(self, count, prefix='a'):
        return [event(event_id, startTime=1781236353 + number) for number, event_id in enumerate(ids(prefix, count))]

    def test_success_closes_in_one_batch_and_verifies(self):
        api = FakeApi(self.rows(3))
        code, outputs, _api = run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行'])
        self.assertEqual(code, 0)
        self.assertEqual(api.recover_calls, [ids('a', 3)])
        self.assertEqual(api.calls[-1]['body']['query'], {'eventId': {'$in': ids('a', 3)}})     # 回查用提交过的 eventId
        self.assertEqual(api.rows, {})
        self.assertEqual(outputs['report'].splitlines()[0], u'批量关闭告警 · 执行——全部已关闭（3 条）')
        self.assertIn(u'关闭结果：已关闭', outputs['report'])
        self.assertIn(u'已提交=3；提交失败=0；回查确认已关闭=3；仍未恢复=0', outputs['summary'])

    def test_recover_request_body(self):
        api = FakeApi(self.rows(1))
        run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行'])
        call = [call for call in api.calls if call['path'] == tool.RECOVER_PATH][0]
        self.assertEqual(call['method'], 'POST')
        self.assertEqual(call['body'], {'blockNoitfy': True, 'ids': ids('a', 1), 'reason': 'normal'})
        self.assertEqual(call['allow_non_json'], True)
        self.assertEqual(call['timeout'], tool.HTTP_TIMEOUT)

    def test_execute_requeries_instead_of_reusing_a_preview(self):
        api = FakeApi(self.rows(2))
        run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行'])
        paths = api.paths()
        self.assertEqual(paths.count(tool.SEARCH_PATH), 3)      # 只读检查、执行前的查询、回查
        self.assertLess(paths.index(tool.SEARCH_PATH), paths.index(tool.RECOVER_PATH))

    def test_submits_in_batches(self):
        api = FakeApi(self.rows(5))
        run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行'], patches=[patch.object(tool, 'RECOVER_BATCH', 2)])
        self.assertEqual([len(sent) for sent in api.recover_calls], [2, 2, 1])

    def test_batch_failure_falls_back_to_single_submissions(self):
        rows = self.rows(3)
        api = FakeApi(rows)
        api.bad_ids = set([rows[1]['eventId']])
        code, outputs, _api = run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行'])
        self.assertEqual(code, 1)
        self.assertEqual(api.recover_calls, [[row['eventId'] for row in rows]] + [[row['eventId']] for row in rows])
        self.assertEqual(api.recover_calls[0][1], rows[1]['eventId'])
        self.assertIn(u'提交失败明细（1 条）', outputs['report'])
        self.assertIn(u'eventId=%s：' % rows[1]['eventId'], outputs['report'])
        self.assertEqual(outputs['report'].splitlines()[0], u'批量关闭告警 · 执行——部分告警未能确认关闭（提交失败 1 条，仍未恢复 0 条），见明细')
        self.assertIn(u'已提交=2；提交失败=1；回查确认已关闭=2；仍未恢复=0', outputs['summary'])
        self.assertEqual(sorted(api.rows.keys()), [rows[1]['eventId']])        # 取不到的那条原样留着

    def test_alert_still_active_after_timeout_is_reported(self):
        rows = self.rows(2)
        api = FakeApi(rows)
        api.stuck_ids = set([rows[0]['eventId']])
        code, outputs, _api = run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行'],
                                       patches=[patch.object(tool, 'VERIFY_TIMEOUT', 0), patch.object(tool, 'VERIFY_INTERVAL', 0)])
        self.assertEqual(code, 1)
        self.assertIn(u'仍未恢复明细（1 条', outputs['report'])
        self.assertIn(u'eventId=%s' % rows[0]['eventId'], outputs['report'])
        self.assertIn(u'不要重复提交', outputs['report'])
        self.assertTrue(outputs['summary'].startswith(u'结果=部分告警未能确认关闭（提交失败=0，仍未恢复=1）；动作=执行；'))
        self.assertIn(u'已提交=2；提交失败=0；回查确认已关闭=1；仍未恢复=1', outputs['summary'])

    def test_verification_polls_until_clear(self):
        rows = self.rows(1)
        api = FakeApi(rows)
        polls = []

        def search(body):
            polls.append(1)
            if len(polls) == 3 and 'eventId' in (body.get('query') or {}):     # 第 3 次查询 = 第一次回查
                return {'code': 0, 'data': {'page': 1, 'page_size': 1, 'total': 1, 'list': rows}}
            return FakeApi.search(api, body)

        api.search = search
        sleeps = []
        code, _outputs, _api = run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行'],
                                        patches=[patch.object(tool.time, 'sleep', lambda seconds: sleeps.append(seconds))])
        self.assertEqual((code, len(polls), sleeps), (0, 4, [tool.VERIFY_INTERVAL]))      # 回查 2 次，中间等 1 个间隔

    def test_dry_run_never_sends_a_close_request(self):
        api = FakeApi(self.rows(2))
        code, outputs, _api = run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行', '--dry-run'])
        self.assertEqual(code, 0)
        self.assertEqual(tool.RECOVER_PATH in api.paths(), False)
        self.assertEqual(len(api.rows), 2)
        self.assertIn(u'试运行：没有发送关闭请求', outputs['report'])
        self.assertIn(u'POST %s {blockNoitfy: true, reason: normal, ids: [%s, %s]}' % (
            tool.RECOVER_PATH, ids('a', 2)[0], ids('a', 2)[1]), outputs['report'])
        self.assertIn(u'动作=执行（试运行）', outputs['summary'])

    def test_rows_with_invalid_event_id_are_not_submitted(self):
        rows = self.rows(2)
        api = FakeApi(rows + [event('not-an-object-id')])
        code, outputs, _api = run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行'])
        self.assertEqual(code, 0)
        self.assertEqual(api.recover_calls, [[row['eventId'] for row in rows]])
        self.assertIn(u'eventId 不是 24 位十六进制，没有提交', outputs['report'])
        self.assertIn(u'not-an-object-id', outputs['report'])

    def test_no_match_closes_nothing_and_succeeds(self):
        api = FakeApi([])
        code, outputs, _api = run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行'])
        self.assertEqual((code, api.recover_calls), (0, []))
        self.assertIn(u'没有符合条件的未恢复告警，未提交关闭', outputs['report'])

    def test_failed_execution_logs_summary_and_report_at_error_level(self):
        """平台执行详情主要展示脚本输出：有告警没关成时必须能在那里看到原因。"""
        rows = self.rows(2)
        api = FakeApi(rows)
        api.stuck_ids = set([rows[0]['eventId']])
        with self.assertLogs(tool.LOGGER, level='ERROR') as captured:
            code, outputs, _api = run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行'],
                                           patches=[patch.object(tool, 'VERIFY_TIMEOUT', 0)])
        self.assertEqual(code, 1)
        self.assertEqual(len(captured.records), 1)
        logged = captured.records[0].getMessage()
        self.assertIn(u'[main] 有告警未能确认关闭', logged)
        self.assertIn(outputs['summary'], logged)
        self.assertIn(outputs['report'], logged)

    def test_successful_execution_logs_nothing_at_error_level(self):
        api = FakeApi(self.rows(1))
        with self.assertLogs(tool.LOGGER, level='INFO') as captured:          # 日志级别设为 INFO 才收得到记录；断言的是没有 ERROR
            code, _outputs, _api = run_main(api, ['--alert-metric', 'system_cpu_total_norm_pct', '--action', u'执行',
                                                  '--log-level', 'INFO'])
        self.assertEqual(code, 0)
        self.assertTrue(captured.records)
        self.assertEqual([record for record in captured.records if record.levelno >= logging.ERROR], [])

    def test_first_line_states_the_conclusion(self):
        api = FakeApi(self.rows(1))
        _code, outputs, _api = run_main(api, [])
        self.assertEqual(outputs['report'].splitlines()[0], u'批量关闭告警 · 预览（未关闭任何告警）')
        self.assertIn(u'运行环境：Python %s' % sys.version.split()[0], outputs['report'])
        api = FakeApi([])
        _code, outputs, _api = run_main(api, ['--alert-metric', 'm', '--action', u'执行'])
        self.assertEqual(outputs['report'].splitlines()[0], u'批量关闭告警 · 执行——没有符合条件的未恢复告警，未提交关闭')

    def test_injected_variables_drive_the_tool(self):
        """平台执行时入参是注入脚本头的全局变量、输出走 PutStr；按这种方式加载整个脚本跑一遍执行。"""
        rows = self.rows(1)
        api = FakeApi(rows)
        emitted = []
        namespace = {'__name__': 'tool_under_test', 'PutStr': lambda key, value: emitted.append((key, value)),
                     'alert_source': 'system', 'alert_model': '6536dc5d1e0ad', 'alert_metric': 'system_cpu_total_norm_pct',
                     'action': u'执行', 'log_level': 'ERROR'}
        with patch.dict(os.environ, clean_env(), clear=True), patch.object(sys, 'argv', []):
            exec(compile(SOURCE.read_text(encoding='utf-8'), str(SOURCE), 'exec'), namespace)
            namespace['_http'] = api
            code = namespace['main']()
        self.assertEqual(code, 0)
        self.assertEqual(api.recover_calls, [[rows[0]['eventId']]])
        self.assertEqual([key for key, _value in emitted], ['report', 'summary'])
        self.assertIn(u'全部已关闭（1 条）', emitted[0][1])
        self.assertEqual(emitted[1][1], u'动作=执行；告警来源=system；告警模型=主机(HOST)；'
                                       u'告警指标=system_cpu_total_norm_pct；命中=1；已提交=1；提交失败=0；'
                                       u'回查确认已关闭=1；仍未恢复=0')


class RealHttpTest(unittest.TestCase):
    """起本机回环服务，验证真实发出的请求行、请求头与请求体，以及错误形态的归类。"""

    @classmethod
    def setUpClass(cls):
        cls.seen = []
        status = {'code': 200}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                cls.seen.append({'path': self.path, 'headers': dict(self.headers),
                                 'body': self.rfile.read(length).decode('utf-8')})
                if status['code'] == 400:
                    self.reply(400, {'code': 100000, 'codeExplain': 'ERR_INVALID_ARGUMENT', 'error': u'必填key page 不存在', 'data': None})
                elif status['code'] == 500:
                    self.reply(500, {'code': 500, 'codeExplain': 'ERR_UNKNOWN_ERROR', 'error': 'OrgUser not found', 'data': None})
                else:
                    self.reply(200, {'code': 0, 'codeExplain': '', 'error': '', 'data': {'page': 1, 'page_size': 1, 'total': 0, 'list': []}})

            def reply(self, http_status, payload):
                raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                self.send_response(http_status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        cls.status = status
        cls.server = HTTPServer(('127.0.0.1', 0), Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.daemon = True
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.status['code'] = 200
        del RealHttpTest.seen[:]
        patcher = patch.dict(os.environ, clean_env(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def url(self):
        return 'http://127.0.0.1:%d' % self.port

    def test_request_carries_internal_headers_and_utf8_json(self):
        data = tool._http('POST', self.url(), tool.SEARCH_PATH, {'query': {'source': u'地市动环'}, 'page': 1})
        self.assertEqual(data['data']['total'], 0)
        sent = RealHttpTest.seen[0]
        self.assertEqual(sent['path'], tool.SEARCH_PATH)
        self.assertEqual(sent['headers']['org'], '1888')
        self.assertEqual(sent['headers']['user'], 'easyops')
        self.assertEqual(sent['headers']['Host'], 'admin.easyops.local')
        self.assertEqual(sent['headers']['Content-Type'], 'application/json')
        self.assertEqual(json.loads(sent['body']), {'query': {'source': u'地市动环'}, 'page': 1})
        self.assertNotIn('Cookie', sent['headers'])

    def test_validation_error_is_reported_with_status_and_detail(self):
        self.status['code'] = 400
        with self.assertRaises(tool.ApiError) as caught:
            tool._http('POST', self.url(), tool.SEARCH_PATH, {})
        self.assertEqual(caught.exception.status, 400)
        self.assertIn(u'必填key page 不存在', _text(caught.exception))
        self.assertIn(u'请求参数不被接受', tool._failure_hint(caught.exception))

    def test_missing_org_is_recognised_from_error_text(self):
        self.status['code'] = 500
        with self.assertRaises(tool.ApiError) as caught:
            tool._http('POST', self.url(), tool.SEARCH_PATH, {'page': 1})
        self.assertEqual(caught.exception.status, 500)
        self.assertIn(u'组织（org）', tool._failure_hint(caught.exception))

    def test_connection_failure_and_gateway_path(self):
        with self.assertRaises(tool.ApiError) as caught:
            tool._http('POST', 'http://127.0.0.1:1', tool.SEARCH_PATH, {})
        self.assertIn(u'连接或读取失败', _text(caught.exception))
        self.assertIn(u'EASYOPS_ALERT_SERVICE_BACKEND_URL', tool._failure_hint(caught.exception))
        with self.assertRaises(tool.GuardError):
            tool._http('POST', self.url(), '/next/api/gateway/logic.alert_service/api/v1/monitor_event/_recovered', {})
        self.assertEqual(RealHttpTest.seen, [])


def _text(error):
    return tool._text(getattr(error, 'message', None) or error)


class CliTest(unittest.TestCase):
    def run_cli(self, args, extra=None):
        return subprocess.run([sys.executable, '-B', str(SOURCE)] + args, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=clean_env(extra), timeout=60)

    def test_help_and_version(self):
        for flag in ('-h', '--help'):
            result = self.run_cli([flag])
            self.assertEqual(result.returncode, 0, result.stderr)
            text = result.stdout.decode('utf-8')
            for needle in (u'安全约束', u'退出码', u'示例', u'--alert-source', u'--action 预览|执行', u'--dry-run', u'脚本输出', u'版本：批量关闭告警'):
                self.assertIn(needle, text)
        result = self.run_cli(['--version'])
        self.assertEqual((result.returncode, result.stdout.decode('utf-8').strip()), (0, u'批量关闭告警 %s' % tool.TOOL_VERSION))

    def test_guards_exit_with_2_and_send_nothing(self):
        result = self.run_cli(['--action', u'执行'])
        self.assertEqual(result.returncode, 2)
        self.assertIn(u'没有发出任何关闭请求', result.stdout.decode('utf-8'))
        result = self.run_cli(['--action', u'执行', '--base-url', 'http://127.0.0.1:1', '--alert-metric', 'system_cpu_total_norm_pct'])
        self.assertEqual(result.returncode, 2)
        self.assertIn(u'无法连接告警服务', result.stdout.decode('utf-8'))
        self.assertIn(u'EASYOPS_ALERT_SERVICE_BACKEND_URL', result.stdout.decode('utf-8'))

    @unittest.skipUnless(PY2CHECK.is_file(),
                     u'本机没有 development/scripts/py2check.py（随其它提交入库），跳过 Python 2 兼容性静态检查')
    def test_passes_python2_compatibility_check(self):
        result = subprocess.run([sys.executable, '-B', str(PY2CHECK), str(SOURCE)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout.decode('utf-8') + result.stderr.decode('utf-8'))


class BuilderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.builder = load('build_batch_close_alerts_tool', BUILDER)

    def setUp(self):
        try:
            SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
            directory = tempfile.mkdtemp(prefix='case-', dir=str(SCRATCH_ROOT))
        except OSError as error:
            raise unittest.SkipTest('无法在项目内创建临时目录 %s：%s' % (SCRATCH_ROOT, error))
        self.addCleanup(shutil.rmtree, directory, True)
        self.scratch = directory

    def test_build_is_reproducible_and_passes_self_check(self):
        first = os.path.join(self.scratch, 'a.tool.tar.gz')
        second = os.path.join(self.scratch, 'b.tool.tar.gz')
        self.assertEqual(self.builder.main(['--stamp', '1797298590', '--output', first]), 0)
        self.assertEqual(self.builder.main(['--stamp', '1797298590', '--output', second]), 0)
        self.assertEqual(Path(first).read_bytes(), Path(second).read_bytes())
        self.assertEqual(self.builder.check(first, '1.0.1'), [])

    def test_self_check_rejects_tampering(self):
        path = os.path.join(self.scratch, 'bad.tool.tar.gz')
        self.builder.main(['--stamp', '1797298590', '--output', path])
        with open(path, 'wb') as stream:
            stream.write(b'not gzip')
        self.assertTrue(self.builder.check(path, '1.0.1'))
        self.assertTrue(self.builder.check(SOURCE, '1.0.1'), '非包文件必须被拒绝')
        good = os.path.join(self.scratch, 'good.tool.tar.gz')
        self.assertEqual(self.builder.main(['--stamp', '1797298590', '--output', good]), 0)
        self.assertEqual(self.builder.main(['--check-only', '--version', '9.9.9', '--output', good]), 1, '版本号对不上必须被拒绝')

    def test_package_content(self):
        path = os.path.join(self.scratch, 'pkg.tool.tar.gz')
        members, _stamp = self.builder.build('1.0.1', 'desc', None, 1797298590)
        dat, config = json.loads(members[0][1].decode('utf-8')), json.loads(members[1][1].decode('utf-8'))
        self.assertEqual(dat['package']['packageId'], self.builder.TOOL_ID)
        self.assertEqual(dat['package']['category'], 'CMDB.监控')
        self.assertEqual(config['vId'], dat['version']['versionId'])
        self.assertEqual((config['type'], config['sandboxRun'], config['timeout']), ('python', True, 600))
        by_name = dict([(item['name'], item) for item in config['inputs']])
        self.assertEqual(by_name['alert_source']['default'], 'system')
        self.assertEqual(by_name['alert_model']['cmdbObjectId'], 'CMDB_MODEL@EASYOPS')
        self.assertEqual((by_name['action']['enum'], by_name['action']['default']), ([u'预览', u'执行'], u'预览'))
        self.assertEqual([item['id'] for item in config['outputDefs']], ['report', 'summary'])
        self.assertEqual(members[2][1], SOURCE.read_bytes().rstrip(b'\n'))

    def test_hub_package_matches_source(self):
        if not HUB_PACKAGE.is_file():
            self.skipTest('Hub 里还没有成品包：%s' % HUB_PACKAGE)
        self.assertEqual(self.builder.check(str(HUB_PACKAGE), '1.0.1'), [])

    def test_builder_help(self):
        result = subprocess.run([sys.executable, '-B', str(BUILDER), '-h'], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(result.returncode, 0)
        self.assertIn(u'--precheck', result.stdout.decode('utf-8'))


if __name__ == '__main__':
    unittest.main()
