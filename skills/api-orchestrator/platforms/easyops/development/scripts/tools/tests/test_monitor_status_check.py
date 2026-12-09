"""CMDB 模型监控状态检查 / 监控任务配置盘点 的离线回归。

覆盖两部分：
  1.1.19 实例监控状态（保持不变）：实例明细、执行主机关联、无执行主机状态、CSV 列
  1.2.0 监控任务配置盘点：入参与报告范围、分页、任务分类、状态明细、指标元数据、
        告警规则解析与阈值、入库核查、汇总数字、xlsx 写入、敏感值不泄漏、命令行入口

全部离线：接口一律用按真实响应形态构造的假数据替换，不连接任何环境。

运行：
    python3 -m unittest discover -s <本目录> -p 'test_monitor_status_check.py'

被测源码默认取 Hub 成品源码，可用环境变量 MONITOR_STATUS_CHECK_SRC 指向其它文件。
"""
import importlib.util
import csv
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.dom.minidom
import zipfile
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
PLATFORMS_DIR = TESTS_DIR.parents[3]
SOURCE = Path(os.environ.get('MONITOR_STATUS_CHECK_SRC') or
              PLATFORMS_DIR / 'hub' / 'scripts' / 'EasyOps开发脚本合集' / 'tools' / 'monitor_status_check.py')
PY2CHECK = PLATFORMS_DIR / 'development' / 'scripts' / 'py2check.py'
SPEC = importlib.util.spec_from_file_location('monitor_status_check', str(SOURCE))
monitor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(monitor)

try:
    import openpyxl
except ImportError:  # 读回校验是加分项，缺库时跳过
    openpyxl = None


# 测试用的临时目录放在项目内的 tmp/ 下（工作区规则：不向工作目录外写文件）；可用环境变量改位置
SCRATCH_ROOT = Path(os.environ.get('MONITOR_STATUS_CHECK_SCRATCH') or
                    (PLATFORMS_DIR.parents[3] / 'tmp' / 'monitor-status-check-tests'))


def new_scratch_dir(test):
    """在项目内新建一个临时目录，测试结束时删除；建不出来就跳过该用例。"""
    try:
        SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
        directory = tempfile.mkdtemp(prefix='case-', dir=str(SCRATCH_ROOT))
    except OSError as error:
        raise unittest.SkipTest('无法在项目内创建临时目录 %s：%s' % (SCRATCH_ROOT, error))
    test.addCleanup(shutil.rmtree, directory, True)
    return directory


class ListHandler(logging.Handler):
    """把日志消息收进列表，供断言。"""

    def __init__(self, logs):
        logging.Handler.__init__(self)
        self.logs = logs
        self.levels = []          # 与 logs 一一对应的级别名

    def emit(self, record):
        self.logs.append(record.getMessage())
        self.levels.append(record.levelname)

    def at_level(self, level):
        return [message for name, message in zip(self.levels, self.logs) if name == level]


def no_emission():
    """测试里不往标准输出打印结果 JSON。"""
    return patch.object(monitor, '_emit')


# ---- 按真实接口响应形态构造的假数据 ----
# 顺序 = _collector_jobs 的排序结果（模型 ID、任务名）：HOST → MYSQL@ONEMODEL → PHYSICAL_SERVER@ONEMODEL
JOBS = [
    {'instanceId': 'jobA', 'jobName': '主机默认', 'objectId': 'HOST', 'enabled': True, 'interval': 60,
     'timeout': 10, 'agentType': 'metricbeat', 'enableAgentJob': True, 'isSmartScan': False,
     'collectAgent': '$.ip', 'centralizedEnable': False, 'useAgentChannel': True},
    {'instanceId': 'jobC', 'jobName': '智能扫描', 'objectId': 'HOST', 'enabled': True, 'interval': 86400,
     'timeout': 10800, 'agentType': 'localScan', 'enableAgentJob': True, 'isSmartScan': True},
    {'instanceId': 'jobB', 'jobName': '已停用', 'objectId': 'MYSQL@ONEMODEL', 'enabled': False, 'interval': 60,
     'timeout': 60, 'agentType': 'metricbeat', 'enableAgentJob': True, 'isSmartScan': False},
    {'instanceId': 'jobD', 'jobName': '旧版任务', 'objectId': 'PHYSICAL_SERVER@ONEMODEL', 'enabled': True,
     'interval': 60, 'timeout': 60, 'agentType': 'easyops', 'enableAgentJob': False, 'isSmartScan': False},
]
# 虚构的测试值：形态与 AK / SK 相同，不是任何环境的真实凭证
AK, SK = '0123456789abcdef01234567', 'RkFLRV9TS19OT1RfQV9SRUFMX0tFWV9YWFhYWFhYWFg='

FRONTEND = {
    'jobA': {'configId': 'jobA', 'jobName': '主机默认', 'objectName': '主机', 'pluginName': 'System',
             'metricSetName': ['cpu', 'mem'], 'instanceNum': 3, 'availableInstanceNum': 7,
             'collectorParams': [{'key': 'password', 'value': 'secret123'}, {'key': 'port', 'value': '161'},
                                 {'key': 'openapiAkText', 'value': '0123456789abcdef01234567'}, {'key': 'openapiSkText', 'value': 'RkFLRV9TS19OT1RfQV9SRUFMX0tFWV9YWFhYWFhYWFg='}],
             'collectAgent': '$.ip'},
    # 前端任务列表不含智能扫描任务（实测），所以 jobC 不在这里
}
METRICS = [
    {'metricName': 'cpu', 'displayName': 'CPU使用率', 'objectId': 'HOST', 'unit': 'percent', 'dataType': 'double',
     'metricSet': [{'name': 'cpu'}], 'dims': [{'dimName': 'nic', 'dimDisplayName': '网卡'}], 'isKeyMetric': True,
     'description': 'CPU', 'jobList': [{'instanceId': 'jobA', 'jobName': '主机默认'}]},
    {'metricName': 'mem', 'displayName': '内存使用率', 'objectId': 'HOST', 'unit': 'percent',
     'metricSet': [{'name': 'mem'}], 'jobList': [{'instanceId': 'jobA'}]},
    {'metricName': 'cpu', 'displayName': 'CPU使用率', 'objectId': 'HOST', 'unit': 'percent', 'metricSet': [],
     'jobList': [{'instanceId': 'jobB'}]},
    {'metricName': 'unused', 'displayName': '未使用', 'objectId': 'HOST', 'metricSet': [], 'jobList': []},
]
ALERT_ROWS = [
    {'instanceId': 'rule1', 'name': 'CPU告警', 'objectId': 'HOST', 'enabled': True, 'priority': 100,
     'description': 'cpu', 'disabledStrategies': [],
     'alert_notify_strategies': [{'instanceId': 'n1', 'name': '通知测试'}],
     'cmdb_instances_strategies': [{'objectId': 'HOST', 'instances': {'objectId': 'HOST', 'type': 'all', 'query': {}}}],
     'alert_condition_strategies': [{'instanceId': 's1', 'name': 'CPU条件', 'conditionType': 'metricThreshold',
                                     'conditionsOperator': 'or', 'suggestion': '请处理', 'alertInterval': 60,
                                     'multiConditions': [{'metricName': 'cpu', 'type': 'bigger_than', 'detectWindow': 3,
                                                          'alertCount': 3, 'recoverCount': 1,
                                                          'comparators': [
                                                              {'level': 'warning', 'threshold': 80, 'displayThreshold': 80, 'displayUnit': ''},
                                                              {'level': 'critical', 'threshold': 90, 'displayThreshold': 90, 'displayUnit': ''}]}],
                                     'andConditions': []}]},
    {'instanceId': 'rule2', 'name': '已停用规则', 'objectId': 'HOST', 'enabled': False, 'priority': 50,
     'description': None, 'disabledStrategies': [],
     'alert_notify_strategies': [],
     'cmdb_instances_strategies': [],
     'alert_condition_strategies': [{'instanceId': 's2', 'name': '内存条件', 'conditionType': 'metricThreshold',
                                     'conditionsOperator': 'and', 'suggestion': '',
                                     'multiConditions': [{'metricName': 'mem', 'type': 'bigger_than'},
                                                         {'metricName': 'disk', 'type': 'bigger_than'}],
                                     'andConditions': [{'level': 'emergency', 'alertCount': 2, 'detectWindow': 2,
                                                        'recoverCount': 0, 'metrics': [
                                                            {'name': 'mem', 'comparator': 'bigger_than', 'threshold': 95},
                                                            {'name': 'disk', 'comparator': 'bigger_than', 'threshold': 95}]}]}]},
]
TARGETS = {'i1': {'instanceId': 'i1', 'name': ['10.0.0.1'], 'host': '10.0.0.1', 'executionHosts': [{'host': '10.0.0.1', 'uuid': 'u1'}]},
           'i2': {'instanceId': 'i2', 'name': ['10.0.0.2'], 'host': '10.0.0.2', 'executionHosts': [{'host': '10.0.0.2', 'uuid': 'u2'}]},
           'i3': {'instanceId': 'i3', 'name': ['10.0.0.3'], 'host': '10.0.0.3', 'executionHosts': [{'host': '10.0.0.3', 'uuid': 'u3'}]}}
STATUS = {
    'i1': {'code': 'ok', 'codes': ['ok'], 'lastErr': '', 'lastTime': 1796715701000000000, 'executors': 1,
           'agentVersion': '3.56.22', 'samplerVersion': '1.29.2', 'hosts': ['10.0.0.1'], 'name': '10.0.0.1'},
    'i2': {'code': 'noData', 'codes': ['noData'], 'lastErr': '', 'lastTime': None, 'executors': 1,
           'agentVersion': '', 'samplerVersion': '', 'hosts': ['10.0.0.2'], 'name': '10.0.0.2'},
    'i3': {'code': 'timeout', 'codes': ['timeout'], 'lastErr': u'请求超时', 'lastTime': None, 'executors': 1,
           'agentVersion': '', 'samplerVersion': '', 'hosts': ['10.0.0.3'], 'name': '10.0.0.3'},
}


def setUpModule():
    """盘点开始前会检查能否确定组织号；测试环境没有 agent 配置，统一模拟成「配置可读」。
    同时屏蔽 shell 里的 EASYOPS_* 变量：跑测试前若加载过某个环境的配置，不应改变测试结果。"""
    _ENV_PATCHER.start()
    _AGENT_PATCHER.start()


def tearDownModule():
    _AGENT_PATCHER.stop()
    _ENV_PATCHER.stop()


_AGENT_PATCHER = patch.object(monitor, '_agent_config_host_org', return_value=('10.0.0.9', '1888'))
_ENV_PATCHER = patch.dict(os.environ, dict([(key, value) for key, value in os.environ.items()
                                            if not key.startswith('EASYOPS_')]), clear=True)


def fake_targets(job):
    job_id = monitor._text(monitor._job_id(job))
    return (dict(TARGETS), u'') if job_id == 'jobA' else ({}, u'')


def build_inventory(ingest=False, alert_rows=None, **kwargs):
    """用假数据走完整的 _build_inventory；alert_rows 可传入额外的告警规则行。"""
    monitor._reset_calls()
    with patch.object(monitor, '_collector_jobs', return_value=[dict(job) for job in JOBS]) as jobs, \
         patch.object(monitor, '_resource_monitor_jobs', return_value=dict(FRONTEND)), \
         patch.object(monitor, '_load_metric_names', return_value=(list(METRICS), len(METRICS))), \
         patch.object(monitor, '_alert_rules',
                      return_value=monitor._alert_rules_from_rows(ALERT_ROWS if alert_rows is None else alert_rows)), \
         patch.object(monitor, '_job_target_map', side_effect=fake_targets), \
         patch.object(monitor, '_status_detail', return_value=dict(STATUS)), \
         patch.object(monitor, '_model_name', return_value=u'模型名'), \
         patch.object(monitor, '_metric_ingest', return_value=({('HOST', 'cpu'): {'points': 5, 'error': u''},
                                                                ('HOST', 'mem'): {'points': 0, 'error': u''}}, u'')):
        inventory = monitor._build_inventory(ingest=ingest, window_hours=24, **kwargs)
    return inventory, jobs


def sheet_text(sheet):
    cells = [str(value) for row in sheet['rows'] for value in row if value is not None]
    return '\n'.join(cells)


class MonitorStatusTests(unittest.TestCase):
    """1.1.19 实例监控状态回归（用例与断言保持不变）。"""

    def test_cmdb_requests_optional_zabbix_memo(self):
        with patch.object(monitor, 'cmdb', return_value={'data': {'list': []}}) as request:
            monitor._search_instances('HOST')
        body = request.call_args.args[2]
        self.assertIn('zabbix_memo', body['fields'])
        self.assertTrue(body['ignore_missing_field_error'])

    def test_main_preserves_memo_and_blanks_missing_values(self):
        instances = [{'instanceId': 'present', 'zabbix_memo': '来自Zabbix,备注'},
                     {'instanceId': 'absent'}, {'instanceId': 'null', 'zabbix_memo': None}]
        captured = []
        with patch.object(monitor, '_selected_models', return_value=[]), \
             patch.object(monitor, '_instance_groups', return_value=[('HOST', '主机', instances)]), \
             patch.object(monitor, '_model_jobs', return_value=[]), \
             patch.object(monitor, '_write_csv', side_effect=lambda rows: captured.extend(rows) or 'memory.csv'), \
             patch.object(monitor, '_base_url', return_value='http://example.invalid'), \
             patch.object(monitor, '_build_inventory', return_value=build_inventory()[0]), \
             patch.object(monitor, '_write_xlsx', side_effect=lambda path, sheets: path), \
             patch.object(monitor, '_output_path', return_value='memory.xlsx'), \
             patch.object(monitor, 'put_str'), no_emission():
            monitor.main()
        self.assertEqual([row['zabbix_memo'] for row in captured], ['来自Zabbix,备注', '', ''])

    def test_csv_contains_optional_memo_column(self):
        stream = io.StringIO()
        with patch.object(monitor.io, 'open', return_value=stream), patch.object(stream, 'close'):
            monitor._write_csv([{'instance': 'one', 'zabbix_memo': '备注,"引号"'}, {'instance': 'two'}])
        rows = list(csv.DictReader(io.StringIO(stream.getvalue().lstrip('\ufeff'))))
        self.assertIn('zabbix_memo', rows[0])
        self.assertEqual(rows[0]['zabbix_memo'], '备注,"引号"')
        self.assertEqual(rows[1]['zabbix_memo'], '')

    def test_csv_goes_to_output_dir_when_given(self):
        target = new_scratch_dir(self)
        stream = io.StringIO()
        with patch.object(monitor, '_input', side_effect=lambda name, default=None: target if name == 'output_dir' else default), \
             patch.object(monitor.io, 'open', return_value=stream) as open_mock, patch.object(stream, 'close'):
            monitor._write_csv([{'instance': 'one'}])
        self.assertEqual(os.path.dirname(open_mock.call_args.args[0]), target)
        self.assertTrue(open_mock.call_args.args[0].endswith('.csv'))

    def test_instance_detail_uses_config_id_and_internal_monitor_api(self):
        pages = [{'data': {'instances': [{'instanceId': 'one'}, {'instanceId': 'two'}], 'total': 3}},
                 {'data': {'instances': [{'instanceId': 'three'}], 'total': 3}}]
        with patch.object(monitor, 'DEFAULT_PAGE_SIZE', 2), patch.object(monitor, '_monitor_get', side_effect=pages) as request:
            rows = monitor._job_instances({'configId': 'job'})
        self.assertEqual(len(rows), 3)
        self.assertEqual(request.call_args_list[0].args[0], monitor.MONITOR_INSTANCES_BACKEND_PATH)
        query = request.call_args_list[0].args[2]
        self.assertEqual(query['configId'], 'job')
        self.assertEqual(query['statusFilter'], 'all')
        self.assertEqual(query['name'], '')
        self.assertNotIn('jobId', query)
        self.assertEqual(request.call_args_list[1].args[2]['page'], 2)

    def test_execution_host_uuid_is_not_target_uuid(self):
        mapping = {'target': {'instanceId': 'target', '_uuid': 'target-uuid',
                              'executionHosts': [{'uuid': 'executor-uuid'}]}}
        with patch.object(monitor, '_status_get', return_value={'data': {'list': [{'instanceId': 'target', 'status': 'ok', 'lastErr': ''}]}}) as request:
            result = monitor._status_map({'configId': 'job', 'uuid': 'job-uuid'}, ['target'], mapping)
        self.assertEqual(request.call_args.args[0]['list'], [{'instanceId': 'target', 'uuid': 'executor-uuid'}])
        self.assertEqual(monitor._row_status(result['target']), '成功')

    def test_missing_executor_does_not_poison_other_instances(self):
        mapping = {'ready': {'uuid': 'executor'}, 'missing': {'_uuid': 'asset-uuid', 'executionHosts': [{'uuid': ''}]}}
        with patch.object(monitor, '_status_get', return_value={'data': {'list': [{'instanceId': 'ready', 'status': 'failed', 'lastErr': 'target null:161'}]}}) as request:
            result = monitor._status_map({'configId': 'job'}, ['ready', 'missing', 'not-covered'], mapping)
        self.assertEqual(request.call_args.args[0]['list'], [{'instanceId': 'ready', 'uuid': 'executor'}])
        self.assertEqual(result['ready']['lastErr'], 'target null:161')
        self.assertEqual(monitor._row_status(result['missing']), '未知')
        self.assertIn('执行主机', result['missing']['lastErr'])
        self.assertNotIn('not-covered', result)

    def test_all_missing_never_calls_status_api(self):
        with patch.object(monitor, '_status_get') as request:
            result = monitor._status_map({'configId': 'job', 'uuid': 'not-an-executor'}, ['target'], {'target': {'executionHosts': [{'uuid': ''}]}})
        request.assert_not_called()
        self.assertEqual(monitor._row_status(result['target']), '未知')

    def test_collector_instance_id_is_not_an_agent_uuid(self):
        with patch.object(monitor, '_status_get') as request:
            result = monitor._status_map({'configId': 'job'}, ['target'], {'target': {'collector': {'instanceId': 'host-cmdb-id'}}})
        request.assert_not_called()
        self.assertEqual(monitor._row_status(result['target']), '未知')

    def test_status_queries_are_batched(self):
        mapping = {str(index): {'uuid': 'executor'} for index in range(3)}
        with patch.object(monitor, 'DEFAULT_PAGE_SIZE', 2), patch.object(monitor, '_status_get', return_value={'data': {'list': []}}) as request:
            result = monitor._status_map({'configId': 'job'}, list(mapping), mapping)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(len(result), 3)
        self.assertTrue(all(monitor._row_status(row) == '未知' for row in result.values()))

    def test_multiple_execution_hosts_aggregate_without_overwrite(self):
        mapping = {'target': {'executionHosts': [{'uuid': 'first'}, {'uuid': 'second'}, {'uuid': 'first'}]}}
        response = {'data': {'list': [{'instanceId': 'target', 'uuid': 'first', 'status': 'ok', 'lastErr': ''},
                                      {'instanceId': 'target', 'uuid': 'second', 'status': 'failed', 'lastErr': 'SNMP timeout'}]}}
        with patch.object(monitor, '_status_get', return_value=response) as request:
            result = monitor._status_map({'configId': 'job'}, ['target'], mapping)
        self.assertEqual(len(request.call_args.args[0]['list']), 2)
        self.assertEqual(monitor._row_status(result['target']), '部分成功')
        self.assertIn('SNMP timeout', result['target']['lastErr'])

    def test_no_response_does_not_fabricate_success(self):
        with patch.object(monitor, '_status_get', return_value={'data': {'list': []}}):
            result = monitor._status_map({'configId': 'job'}, ['target'], {'target': {'uuid': 'executor'}})
        self.assertEqual(monitor._row_status(result['target']), '未知')
        self.assertIn('未返回', result['target']['lastErr'])


class InputTests(unittest.TestCase):
    """入参解析与报告范围。"""

    def setUp(self):
        self._argv = sys.argv
        self._environ = {key: value for key, value in os.environ.items() if key.startswith('EASYOPS_TOOL')}

    def tearDown(self):
        sys.argv = self._argv
        for key in list(os.environ):
            if key.startswith('EASYOPS_TOOL'):
                del os.environ[key]
        os.environ.update(self._environ)

    def test_input_priority_platform_then_env_then_json_then_argv(self):
        sys.argv = ['x']
        os.environ['EASYOPS_TOOL_MODE'] = 'from-env'
        self.assertEqual(monitor._input('mode', 'default'), 'from-env')
        with patch.dict(monitor.__dict__, {'mode': 'from-platform'}):
            self.assertEqual(monitor._input('mode'), 'from-platform')
        del os.environ['EASYOPS_TOOL_MODE']
        os.environ['EASYOPS_TOOL_INPUT'] = json.dumps({'mode': 'from-json', 'other': 0})
        self.assertEqual(monitor._input('mode'), 'from-json')
        self.assertEqual(monitor._input('other'), 0)
        del os.environ['EASYOPS_TOOL_INPUT']
        sys.argv = ['x', '--mode=from-argv', '--flag']
        self.assertEqual(monitor._input('mode'), 'from-argv')
        self.assertEqual(monitor._input('flag'), '')
        sys.argv = ['x', 'mode=plain', 'log_level=DEBUG']
        self.assertEqual(monitor._input('mode'), 'plain')
        self.assertEqual(monitor._input('log_level'), 'DEBUG')
        sys.argv = ['x', '--mode', 'spaced']
        self.assertEqual(monitor._input('mode'), 'spaced')
        self.assertIsNone(monitor._input('missing'))

    def test_report_mode_variants(self):
        cases = {u'全部': 'all', u'全部（任务盘点Excel+实例CSV）': 'all', 'all': 'all', '': 'all', None: 'all',
                 u'仅任务盘点Excel': 'tasks', 'task': 'tasks', u'仅实例状态CSV': 'instances', 'instances': 'instances'}
        for raw, expected in cases.items():
            with patch.object(monitor, '_input', return_value=raw):
                self.assertEqual(monitor._report_mode(), expected, raw)
        with patch.object(monitor, '_input', return_value='随便写的'):
            with self.assertRaises(ValueError):
                monitor._report_mode()

    def test_ingest_window_hours_bounds(self):
        for raw, expected in (('24', 24), (168, 168), ('bad', 24), (None, 24)):
            with patch.object(monitor, '_input', return_value=raw):
                self.assertEqual(monitor._ingest_window_hours(), expected, raw)
        for raw in ('0', '-1', '9000'):
            with patch.object(monitor, '_input', return_value=raw):
                with self.assertRaises(ValueError):
                    monitor._ingest_window_hours()

    def test_cli_help_and_version(self):
        for flag, expected in (('--help', '参数'), ('-h', '参数'), ('--version', monitor.VERSION)):
            result = subprocess.run([sys.executable, str(SOURCE), flag], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(expected, result.stdout)

    def test_cli_without_platform_fails_cleanly(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith('EASYOPS_')}
        env['PATH'] = os.environ.get('PATH', '')
        result = subprocess.run([sys.executable, str(SOURCE)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                universal_newlines=True, timeout=60, env=env)
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(payload['summary'].startswith(u'执行失败'), payload)
        self.assertNotIn('Traceback', result.stdout)
        self.assertIn('Traceback', result.stderr)                  # 默认日志级别下失败必须带完整 traceback


    def test_source_passes_py2check(self):
        try:
            import lib2to3  # noqa: F401
        except ImportError:
            self.skipTest('当前解释器没有 lib2to3，无法做 py2 语法静态检查')
        result = subprocess.run([sys.executable, str(PY2CHECK), str(SOURCE)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, universal_newlines=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class SourceHygieneTests(unittest.TestCase):
    """源码级约束：敏感字段不读取、采集参数值脱敏。"""

    def test_job_fields_exclude_parameter_values(self):
        for field in ('collectorParams', 'params', 'instanceMapping', 'notifyParams'):
            self.assertNotIn(field, monitor.JOB_FIELDS)

    def test_alert_rule_fields_only_take_notify_names(self):
        notify_fields = [field for field in monitor.ALERT_RULE_FIELDS if field.startswith('alert_notify_strategies')]
        self.assertEqual(sorted(notify_fields), ['alert_notify_strategies.instanceId', 'alert_notify_strategies.name'])

    def test_params_text_lists_names_only(self):
        """Excel 任务页只列参数名，不输出任何参数值。"""
        text = monitor._params_text(FRONTEND['jobA'])
        self.assertEqual(text, u'password, port, openapiAkText, openapiSkText, 执行主机=$.ip')
        for value in ('secret123', '161', AK, SK):
            self.assertNotIn(value, text)

    def test_params_text_handles_dict_params(self):
        text = monitor._params_text({'params': {'community': 'public', 'port': 162}})
        self.assertEqual(text, u'community, port')
        self.assertNotIn('public', text)
        self.assertEqual(monitor._params_text(None), u'')


class RedactionTests(unittest.TestCase):
    """采集参数脱敏（CSV 的 collectionParams 列）：按命名黑名单会漏的 AK/SK 必须被值形态规则拦住。"""

    def params(self):
        return [
            {'key': 'openapiAkText', 'value': '0123456789abcdef01234567'},
            {'key': 'openapiSkText', 'value': 'RkFLRV9TS19OT1RfQV9SRUFMX0tFWV9YWFhYWFhYWFg='},
            {'key': 'api_key', 'value': 'k1'}, {'key': 'accessKey', 'value': 'k2'}, {'key': 'token', 'value': 't'},
            {'key': 'community', 'value': 'public'}, {'key': 'priv_password', 'value': 'x'}, {'key': 'passwd', 'value': 'x'},
            {'key': 'secretName', 'value': 'n'}, {'key': 'authKey', 'value': 'a'}, {'key': 'X-Auth-Token', 'value': 'b'},
            {'key': 'password', 'value': 'p', 'isEncrypt': True}, {'key': 'plain', 'value': 'v', 'isFromSecret': True},
            {'key': 'randomName', 'value': 'RkFLRV9TS19OT1Rf7655674a7a707542656d68554a'},
            {'key': 'snmpIp', 'value': '$.ip'}, {'key': 'cacheDir', 'value': '/tmp/easyops/deploy-instance-monitor'},
            {'key': 'hostUuid', 'value': 'f907bc31-c391-4518-be14-fe50d827bfd8'}, {'key': 'instanceId', 'value': '65eb86f148251'},
            {'key': 'ip', 'value': '127.0.0.1'}, {'key': 'gateway', 'value': 'http://192.168.110.24'},
            {'key': 'hosts', 'value': '10.0.0.1,10.0.0.2'}, {'key': 'count', 'value': 3}, {'key': 'packetLoss', 'value': '50'},
            {'key': 'port', 'value': '3306'}, {'key': 'user', 'value': 'root'}, {'key': 'db_name_limit', 'value': 200},
            {'key': 'brand', 'value': 'huawei'}, {'key': 'timeout', 'value': '2'},
        ]

    def values(self, redacted):
        return dict([(item['key'], item['value']) for item in redacted])

    def test_named_secrets_are_masked_and_names_are_kept(self):
        result = self.values(monitor._redact_params(self.params()))
        for key in ('openapiAkText', 'openapiSkText', 'api_key', 'accessKey', 'token', 'community', 'priv_password',
                    'passwd', 'secretName', 'authKey', 'X-Auth-Token', 'password', 'plain', 'randomName'):
            self.assertEqual(result[key], '******', key)                # 参数名保留，值打码
        self.assertIn('openapiAkText', result)

    def test_ordinary_values_survive(self):
        result = self.values(monitor._redact_params(self.params()))
        for key, expected in (('snmpIp', '$.ip'), ('cacheDir', '/tmp/easyops/deploy-instance-monitor'),
                              ('hostUuid', 'f907bc31-c391-4518-be14-fe50d827bfd8'), ('instanceId', '65eb86f148251'),
                              ('ip', '127.0.0.1'), ('gateway', 'http://192.168.110.24'), ('hosts', '10.0.0.1,10.0.0.2'),
                              ('count', 3), ('packetLoss', '50'), ('port', '3306'), ('user', 'root'),
                              ('db_name_limit', 200), ('brand', 'huawei'), ('timeout', '2')):
            self.assertEqual(result[key], expected, key)

    def test_dict_and_nested_forms(self):
        redacted = monitor._redact_params({'params': {'community': 'public', 'port': 162}})
        self.assertEqual(redacted, {'params': {'community': '******', 'port': 162}})
        nested = monitor._redact_params([{'key': 'group', 'params': [{'key': 'password', 'value': 'x'}]}])
        self.assertEqual(nested, [{'key': 'group', 'params': [{'key': 'password', 'value': '******'}]}])

    def test_legacy_csv_column_never_contains_secret_values(self):
        text = monitor._collection_params([{'configId': 'jobA', 'jobName': 'n', 'collectorParams': self.params()}])
        for value in ('0123456789abcdef01234567', 'RkFLRV9TS19OT1Rf', 'public'):
            self.assertNotIn(value, text)
        self.assertIn('"openapiAkText"', text)                         # 参数名仍在

    def test_name_word_splitting(self):
        self.assertEqual(monitor._name_words('openapiAkText'), set(['openapi', 'ak', 'text']))
        self.assertEqual(monitor._name_words('packetLoss'), set(['packet', 'loss']))
        self.assertEqual(monitor._name_words('X-Auth-Token'), set(['x', 'auth', 'token']))
        self.assertTrue(monitor._looks_secret_name('db.password'))
        self.assertFalse(monitor._looks_secret_name('db_name_limit'))


class PagingTests(unittest.TestCase):
    """分页终止以 total 为准，避免后端截断页大小时漏数据。"""

    def test_page_done_trusts_total(self):
        done = monitor._page_done
        self.assertFalse(done([1, 2], 2, 5, 300))      # 后端只给了 2 条，但 total 还有 3 条
        self.assertTrue(done([1], 5, 5, 300))          # 已到 total
        self.assertTrue(done([], 0, 0, 300))
        self.assertTrue(done([1, 2], 2, None, 300))    # 没有 total：不足一页即结束
        self.assertFalse(done([1] * 300, 300, None, 300))

    def test_cmdb_search_all_pages_until_total(self):
        pages = [{'code': 0, 'data': {'list': [{'instanceId': 'a'}, {'instanceId': 'b'}], 'total': 3}},
                 {'code': 0, 'data': {'list': [{'instanceId': 'c'}], 'total': 3}}]
        with patch.object(monitor, 'cmdb', side_effect=pages) as request:
            rows = monitor._cmdb_search_all('_COLLECTOR_JOB', monitor.JOB_FIELDS)
        self.assertEqual([row['instanceId'] for row in rows], ['a', 'b', 'c'])
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[1].args[2]['page'], 2)
        self.assertTrue(request.call_args_list[0].args[2]['ignore_missing_field_error'])

    def test_resource_monitor_jobs_pages_by_total(self):
        pages = [{'code': 0, 'data': {'jobs': [{'configId': 'j1'}], 'total': 2}},
                 {'code': 0, 'data': {'jobs': [{'configId': 'j2'}], 'total': 2}}]
        with patch.object(monitor, '_monitor_get', side_effect=pages) as request:
            jobs = monitor._resource_monitor_jobs()
        self.assertEqual(sorted(jobs), ['j1', 'j2'])
        query = request.call_args_list[0].args[2]
        self.assertEqual(query['objectIdQ'], '')
        self.assertEqual(request.call_args_list[0].args[0], monitor.MONITOR_BACKEND_PATH)

    def test_job_targets_surface_failure(self):
        with patch.object(monitor, '_monitor_get', side_effect=RuntimeError('HTTP 503')):
            mapping, error = monitor._job_target_map({'instanceId': 'jobA'})
        self.assertEqual(mapping, {})
        self.assertIn('采集对象接口读取失败', error)
        self.assertIn('HTTP 503', error)

    def test_collector_jobs_scope_filter(self):
        rows = [{'instanceId': 'j1', 'objectId': 'HOST'}, {'instanceId': 'j2', 'objectId': 'MYSQL@ONEMODEL'}]
        with patch.object(monitor, '_cmdb_search_all', return_value=rows):
            self.assertEqual([job['instanceId'] for job in monitor._collector_jobs()], ['j1', 'j2'])
            self.assertEqual([job['instanceId'] for job in monitor._collector_jobs({'HOST'})], ['j1'])

    def test_job_category(self):
        self.assertEqual(monitor._job_category({'isSmartScan': True}), u'智能扫描')
        self.assertEqual(monitor._job_category({'enableAgentJob': False}), u'旧版监控(3.0)')
        self.assertEqual(monitor._job_category({'enableAgentJob': True}), u'监控任务')
        self.assertEqual(monitor._job_category({}), u'监控任务')


class StatusDetailTests(unittest.TestCase):
    """状态明细：保留原始状态码，多执行主机取最差，无执行主机记未知。"""

    def test_worst_state_wins_and_raw_codes_are_kept(self):
        mapping = {'t': {'instanceId': 't', 'name': ['n1'], 'executionHosts': [{'host': 'h1', 'uuid': 'u1'}, {'host': 'h2', 'uuid': 'u2'}]}}
        response = {'data': {'list': [{'instanceId': 't', 'uuid': 'u1', 'status': 'ok', 'lastErr': '', 'lastTime': 1796715701000000000,
                                      'agent': {'version': '3.56.22'}, 'sampler': {'version': '1.29.2'}},
                                     {'instanceId': 't', 'uuid': 'u2', 'status': 'noData', 'lastErr': ''}]}}
        with patch.object(monitor, '_status_get', return_value=response):
            detail = monitor._status_detail({'instanceId': 'job'}, ['t'], mapping)['t']
        self.assertEqual(detail['code'], 'noData')
        self.assertEqual(detail['codes'], ['ok', 'noData'])
        self.assertEqual(detail['executors'], 2)
        self.assertEqual(detail['hosts'], ['h1', 'h2'])
        self.assertEqual(detail['name'], 'n1')
        self.assertEqual(detail['lastTime'], 1796715701000000000)
        self.assertEqual(detail['agentVersion'], '3.56.22')

    def test_timeout_and_invalid_version_keep_their_codes(self):
        mapping = {'a': {'uuid': 'u'}, 'b': {'uuid': 'u'}, 'c': {'uuid': 'u'}, 'd': {'uuid': 'u'}}
        response = {'data': {'list': [{'instanceId': 'a', 'status': 'timeout'}, {'instanceId': 'b', 'status': 'invalidVersion'},
                                      {'instanceId': 'c', 'status': 'partialData'}, {'instanceId': 'd', 'status': u'成功'}]}}
        with patch.object(monitor, '_status_get', return_value=response):
            detail = monitor._status_detail({'instanceId': 'job'}, ['a', 'b', 'c', 'd'], mapping)
        self.assertEqual([detail[key]['code'] for key in 'abcd'], ['timeout', 'invalidVersion', 'partialData', 'ok'])

    def test_missing_executor_and_missing_response_are_unknown(self):
        mapping = {'nope': {'executionHosts': [{'uuid': ''}]}, 'silent': {'uuid': 'u'}, 'absent': {}}
        with patch.object(monitor, '_status_get', return_value={'data': {'list': []}}) as request:
            detail = monitor._status_detail({'instanceId': 'job'}, ['nope', 'silent', 'absent'], mapping)
        self.assertEqual([len(call.args[0]['list']) for call in request.call_args_list], [1])
        for key in ('nope', 'silent', 'absent'):
            self.assertEqual(detail[key]['code'], 'unknown', key)
        self.assertEqual([detail[key]['executors'] for key in ('nope', 'silent', 'absent')], [0, 1, 0])
        self.assertIn('执行主机', detail['nope']['lastErr'])
        self.assertIn('未返回', detail['silent']['lastErr'])

    def test_time_text_handles_units(self):
        self.assertEqual(monitor._time_text(1796715701), monitor._time_text(1796715701000))
        self.assertEqual(monitor._time_text(1796715701000000000), monitor._time_text(1796715701))
        self.assertEqual(monitor._time_text(None), '')
        self.assertEqual(monitor._time_text('bad'), '')


class MetricSourceTests(unittest.TestCase):
    """指标元数据读取与入库核查。"""

    def test_metric_names_fall_back_to_v1(self):
        responses = [RuntimeError('HTTP 404'), {'data': {'list': [{'metricName': 'm', 'jobList': []}], 'total': 1}}]
        with patch.object(monitor, '_status_backend', return_value='http://example.invalid:8125'), \
             patch.object(monitor, '_internal_request', side_effect=responses) as request:
            rows, total = monitor._load_metric_names()
        self.assertEqual((rows[0]['metricName'], total), ('m', 1))
        self.assertEqual(request.call_args_list[0].args[2], monitor.METRIC_NAMES_BACKEND_PATH)
        self.assertEqual(request.call_args_list[1].args[2], monitor.METRIC_NAMES_LEGACY_BACKEND_PATH)
        self.assertEqual(request.call_args_list[1].args[0], 'GET')

    def test_metric_names_v2_pages(self):
        first = {'data': {'list': [{'metricName': 'm%d' % index} for index in range(1000)], 'total': 1001}}
        second = {'data': {'list': [{'metricName': 'last'}], 'total': 1001}}
        with patch.object(monitor, '_status_backend', return_value='http://example.invalid:8125'), \
             patch.object(monitor, '_internal_request', side_effect=[first, second]):
            rows, total = monitor._load_metric_names()
        self.assertEqual((len(rows), total), (1001, 1001))

    def test_data_exchange_backend_prefers_agent_conf(self):
        with patch.object(monitor, '_agent_config_host_org', return_value=('10.0.0.9', '1888')):
            self.assertEqual(monitor._data_exchange_backend(), 'http://10.0.0.9:8152')
        with patch.object(monitor, '_agent_config_host_org', return_value=('', '')), \
             patch.dict(monitor.__dict__, {'EASYOPS_DATA_EXCHANGE_BACKEND_URL': 'http://env:8152'}):
            self.assertEqual(monitor._data_exchange_backend(), 'http://env:8152')

    def test_olap_request_shape(self):
        with patch.object(monitor, '_internal_request', return_value={'data': {'total': 1, 'list': [
                {'name': 'n', 'values': [{'value': 2, 'time': 1}, {'value': 3, 'time': 2}]}]}}) as request, \
             patch.object(monitor.time, 'time', return_value=1000000):
            points, error = monitor._olap_count('http://de:8152', 'HOST', 'cpu', 640000, 1000000, 15)
        self.assertEqual((points, error), (5, ''))
        args, kwargs = request.call_args
        self.assertEqual((args[0], args[1], args[2]), ('POST', 'http://de:8152', monitor.OLAP_BACKEND_PATH))
        self.assertEqual(kwargs['timeout'], 15)
        body = kwargs['body']
        self.assertEqual(body['model'], 'easyops.HOST')
        self.assertEqual(body['measures'], [{'name': 'n', 'function': {'expression': 'count', 'args': ['cpu']}}])
        self.assertEqual(body['filters'], [{'name': 'time', 'operator': '>=', 'value': '640000'},
                                           {'name': 'time', 'operator': '<', 'value': '1000000'}])

    def test_ingest_preflight_failure_skips_everything(self):
        with patch.object(monitor, '_data_exchange_backend', return_value='http://de:8152'), \
             patch.object(monitor, '_olap_count', side_effect=RuntimeError('connection refused')) as query:
            result, note = monitor._metric_ingest([('HOST', 'a'), ('HOST', 'b'), ('HOST', 'c')], 24)
        self.assertEqual(query.call_count, 1)
        self.assertEqual(query.call_args.args[5], monitor.OLAP_PREFLIGHT_TIMEOUT)
        self.assertEqual(result, {})
        self.assertIn('前置检查失败', note)

    def test_ingest_counts_each_pair_once_and_isolates_failures(self):
        def count(_backend, _object_id, metric, *_rest):
            if metric == 'b':
                raise RuntimeError('boom')
            return (7, u'')
        with patch.object(monitor, '_data_exchange_backend', return_value='http://de:8152'), \
             patch.object(monitor, '_olap_count', side_effect=count) as query:
            result, note = monitor._metric_ingest([('HOST', 'a'), ('HOST', 'b'), ('MYSQL@ONEMODEL', 'a')], 24)
        self.assertEqual(query.call_count, 3)
        self.assertEqual(note, '')
        self.assertEqual(result[('HOST', 'a')]['points'], 7)
        self.assertEqual(result[('MYSQL@ONEMODEL', 'a')]['points'], 7)
        self.assertIsNone(result[('HOST', 'b')]['points'])
        self.assertEqual(result[('HOST', 'b')]['error'], 'RuntimeError: boom')

    def test_ingest_respects_query_limit(self):
        pairs = [('HOST', 'm%d' % index) for index in range(6)]
        with patch.object(monitor, 'OLAP_QUERY_LIMIT', 3), \
             patch.object(monitor, '_data_exchange_backend', return_value='http://de:8152'), \
             patch.object(monitor, '_olap_count', return_value=(1, u'')) as query:
            result, _note = monitor._metric_ingest(pairs, 24)
        self.assertEqual(query.call_count, 3)
        self.assertEqual(len(result), 3)

    def test_ingest_without_backend_is_skipped(self):
        with patch.object(monitor, '_data_exchange_backend', return_value=u''), patch.object(monitor, '_olap_count') as query:
            result, note = monitor._metric_ingest([('HOST', 'a')], 24)
        query.assert_not_called()
        self.assertEqual(result, {})
        self.assertIn('未配置', note)


class AlertRuleTests(unittest.TestCase):
    """告警规则解析、阈值文案、指标匹配。"""

    def test_alert_rules_from_rows(self):
        with patch.object(monitor, '_cmdb_search_all', return_value=ALERT_ROWS):
            rules = monitor._alert_rules()
        self.assertEqual([rule['name'] for rule in rules], ['CPU告警', '已停用规则'])
        first = rules[0]
        self.assertEqual(first['notify'], ['通知测试'])
        self.assertEqual(first['targets'], [('HOST', u'全部实例')])
        self.assertEqual(len(first['conditions']), 1)
        item = first['conditions'][0]
        self.assertEqual((item['metric'], item['comparatorType'], item['alertCount'], item['detectWindow']), ('cpu', 'bigger_than', 3, 3))
        self.assertEqual([comparator['level'] for comparator in item['comparators']], ['warning', 'critical'])
        self.assertFalse(item['disabled'])
        # and 型条件按指标展开
        second = rules[1]
        self.assertEqual([(entry['metric'], entry['comparatorType']) for entry in second['conditions']],
                         [('mem', 'bigger_than'), ('disk', 'bigger_than')])
        self.assertEqual(second['conditions'][0]['comparators'], [{'level': 'emergency', 'threshold': 95}])

    def test_alert_rules_scope_forms(self):
        target = {'instances': {'objectId': 'HOST', 'type': 'constant',
                               'query': {'instanceId': {'$in': ['a', 'b']}}}}

        def condition(strategy_id, metric):
            return {'instanceId': strategy_id, 'conditionType': 'metricThreshold', 'conditionsOperator': 'or',
                    'multiConditions': [{'metricName': metric, 'type': 'equal',
                                         'comparators': [{'level': 'info', 'threshold': 0}]}]}

        rows = [{'instanceId': 'r', 'name': 'n', 'objectId': '', 'enabled': True,
                 'disabledStrategies': [{'instanceId': 's9'}],
                 'cmdb_instances_strategies': [target],
                 'alert_condition_strategies': [condition('s8', 'm'), condition('s9', 'k')]}]
        with patch.object(monitor, '_cmdb_search_all', return_value=rows):
            rule = monitor._alert_rules()[0]
        self.assertEqual(rule['objectId'], 'HOST')                # 规则没填资源模型时取监控目标的模型
        self.assertEqual(rule['targets'], [('HOST', u'指定 2 个实例')])
        self.assertEqual(rule['disabled'], {'s9'})
        self.assertEqual([entry['disabled'] for entry in rule['conditions']], [False, True])
        single = {'objectId': 'HOST', 'type': 'constant', 'query': {'instanceId': 'x'}}
        self.assertEqual(monitor._instance_scope(single, u''), ('HOST', u'指定 1 个实例'))
        loose = {'objectId': 'HOST', 'type': 'constant'}
        self.assertEqual(monitor._instance_scope(loose, u''), ('HOST', u'指定实例'))
        self.assertEqual(monitor._instance_scope(None, u'FALLBACK'), (u'FALLBACK', u''))

    def test_comparator_text_scalar_and_display_unit(self):
        cases = [
            ({'level': 'critical', 'threshold': 90, 'displayThreshold': 90, 'displayUnit': ''}, 'bigger_than', (u'大于', u'>90', 90, u'')),
            ({'level': 'critical', 'threshold': 0, 'displayThreshold': 0, 'displayUnit': ''}, 'equal', (u'等于', u'=0', 0, u'')),
            ({'level': 'warning', 'threshold': 5}, 'smaller_than', (u'小于', u'<5', 5, u'')),
            ({'level': 'warning', 'threshold': 1}, 'unequal', (u'不等于', u'≠1', 1, u'')),
            ({'level': 'critical', 'threshold': 0.12, 'displayThreshold': 12, 'displayUnit': 'percent(100)'}, 'bigger_than', (u'大于', u'>12%', 0.12, u'%')),
            ({'level': 'warning', 'threshold': 0.9, 'displayUnit': 'percent(1)'}, 'bigger_than', (u'大于', u'>0.9（percent(1)）', 0.9, u'（percent(1)）')),
            ({'level': 'warning', 'threshold': 85, 'displayUnit': 'percent(100)'}, 'bigger_than', (u'大于', u'>85%', 85, u'%')),
            ({'level': 'warning', 'threshold': 0.9, 'displayThreshold': 0.9, 'displayUnit': 'percent(1)'}, 'bigger_than', (u'大于', u'>0.9%', 0.9, u'%')),
            ({'level': 'warning', 'threshold': 'running'}, 'include', (u'包含', u'包含 running', 'running', u'')),
            ({'level': 'warning', 'threshold': 80}, '', (u'未设置', u'未设置 80', 80, u'')),
            ({'level': 'warning', 'threshold': 1000, 'displayUnit': 'ms'}, 'bigger_than', (u'大于', u'>1000ms', 1000, u'ms')),
            ({'level': 'warning', 'displayUnit': ''}, 'diff', (u'突增突降', u'突增突降', None, u'')),     # 类型有、阈值缺失
        ]
        for comparator, kind, expected in cases:
            self.assertEqual(monitor._comparator_text(comparator, kind), expected, comparator)

    def test_comparator_text_diff_array(self):
        self.assertEqual(monitor._comparator_text({'level': 'warning', 'threshold': [None, None], 'displayThreshold': [None, None]}, 'diff'),
                         (u'突增突降', u'变化阈值 未设，变化率阈值 未设', [None, None], u''))
        self.assertEqual(monitor._comparator_text({'level': 'critical', 'threshold': [0.12, None], 'displayThreshold': [12, None],
                                                   'displayUnit': 'percent(100)'}, 'diff'),
                         (u'突增突降', u'变化阈值 12%，变化率阈值 未设', [0.12, None], u'%'))
        self.assertEqual(monitor._comparator_text({'level': 'critical', 'threshold': [50, 0.5]}, 'diff_day'),
                         (u'日同比', u'同比变化阈值 50，同比变化率阈值 0.5', [50, 0.5], u''))
        # comparator 自带的 type 优先于条件级 type
        self.assertEqual(monitor._comparator_text({'level': 'critical', 'threshold': 1, 'type': 'transition'}, 'equal')[0], u'状态变更')

    def test_alert_index_matches_model_and_metric(self):
        with patch.object(monitor, '_cmdb_search_all', return_value=ALERT_ROWS):
            rules = monitor._alert_rules()
        index = monitor._alert_index(rules)
        self.assertEqual([rule['id'] for rule, _item in index[('HOST', 'cpu')]], ['rule1'])
        self.assertEqual([rule['id'] for rule, _item in index[('HOST', 'mem')]], ['rule2'])
        self.assertNotIn(('MYSQL@ONEMODEL', 'cpu'), index)     # 模型不同不匹配
        self.assertNotIn(('HOST', 'unused'), index)

    def test_alert_state(self):
        rule = {'enabled': True, 'disabled': set()}
        self.assertEqual(monitor._alert_state(rule, {'disabled': False}), u'生效')
        self.assertEqual(monitor._alert_state(rule, {'disabled': True}), u'策略已禁用')
        self.assertEqual(monitor._alert_state(dict(rule, enabled=False), {'disabled': False}), u'规则已停用')

    def test_alert_summary_marks_inactive_rules(self):
        inventory, _jobs = build_inventory()
        task = inventory['tasks'][0]
        cpu = monitor._alert_summary(task, 'cpu')
        self.assertEqual((cpu['allRules'], cpu['activeRules'], cpu['states']), ('CPU告警', 'CPU告警', u'生效'))
        self.assertEqual(cpu['levels'], u'严重; 警告')
        self.assertEqual(cpu['thresholds'], u'严重：>90; 警告：>80')
        self.assertEqual(cpu['types'], u'大于')
        mem = monitor._alert_summary(task, 'mem')
        self.assertEqual((mem['allRules'], mem['activeRules'], mem['states']), ('已停用规则', '', u'规则已停用'))
        self.assertEqual(mem['thresholds'], u'紧急：>95')
        none = monitor._alert_summary(task, 'unused')
        self.assertEqual((none['allRules'], none['levels'], none['thresholds']), ('', '', ''))


class InventoryTests(unittest.TestCase):
    """汇总：任务、采集对象、状态、指标、告警、入库核查。"""

    def test_build_inventory_aggregates_per_task(self):
        inventory, jobs = build_inventory()
        self.assertEqual([task['id'] for task in inventory['tasks']], ['jobA', 'jobC', 'jobB', 'jobD'])   # 按模型、名称排序
        self.assertEqual(jobs.call_args.args[0], None)
        self.assertEqual(inventory['metricTotal'], len(METRICS))
        task_a = inventory['tasks'][0]
        self.assertEqual((task_a['category'], task_a['enabled'], task_a['visible'], task_a['modelName']),
                         (u'监控任务', True, True, u'主机'))
        self.assertEqual(sorted([metric['metricName'] for metric in task_a['metrics']]), ['cpu', 'mem'])
        self.assertEqual(task_a['targetTotal'], 3)
        self.assertEqual(task_a['counts'], {'ok': 1, 'partialData': 0, 'noData': 1, 'failed': 0, 'timeout': 1, 'invalidVersion': 0, 'unknown': 0})
        self.assertEqual(sorted(task_a['alert']), ['cpu', 'mem'])
        task_b = inventory['tasks'][2]
        self.assertFalse(task_b['enabled'])
        self.assertEqual((task_b['status'], task_b['targetTotal']), ({}, 0))     # 停用任务不查采集状态
        self.assertEqual([metric['metricName'] for metric in task_b['metrics']], ['cpu'])
        task_c = inventory['tasks'][1]
        self.assertEqual(task_c['category'], u'智能扫描')
        self.assertEqual((task_c['metrics'], task_c['targets'], task_c['targetTotal']), ([], {}, None))
        task_d = inventory['tasks'][3]
        self.assertEqual(task_d['category'], u'旧版监控(3.0)')
        self.assertEqual((task_d['modelName'], task_d['visible']), (u'模型名', False))
        self.assertEqual(inventory['errors'], [])

    def test_build_inventory_honours_scope(self):
        inventory, jobs = build_inventory(scope={'HOST'})
        self.assertEqual(jobs.call_args.args[0], {'HOST'})                # 过滤在 _collector_jobs 内完成，这里只验证 scope 被透传

    def test_task_totals_count_each_object_once(self):
        inventory, _jobs = build_inventory()
        totals = monitor._task_totals(inventory['tasks'])
        self.assertEqual(totals['targets'], 3)
        self.assertEqual(totals['ok'], 1)
        self.assertEqual(sum([totals[code] for code in monitor.STATUS_ORDER]), 3)     # 各状态之和 = 采集对象数，不多算
        self.assertEqual(monitor._pct(totals['ok'], totals['targets']), 1.0 / 3.0)

    def test_task_alert_stats(self):
        inventory, _jobs = build_inventory()
        self.assertEqual(monitor._task_alert_stats(inventory['tasks'][0]), (2, 1, u'CPU告警'))
        self.assertEqual(monitor._task_alert_stats(inventory['tasks'][1]), (0, 0, u''))

    def test_inventory_models_skip_smart_scan(self):
        inventory, _jobs = build_inventory()
        self.assertEqual(monitor._inventory_models(inventory),
                         [('HOST', u'主机'), ('MYSQL@ONEMODEL', u'模型名'), ('PHYSICAL_SERVER@ONEMODEL', u'模型名')])

    def test_build_inventory_runs_ingest_when_enabled(self):
        inventory, _jobs = build_inventory(ingest=True)
        self.assertTrue(inventory['ingestEnabled'])
        self.assertEqual(sorted(inventory['ingest']), [('HOST', 'cpu'), ('HOST', 'mem')])    # (模型, 指标) 去重后的组合
        self.assertEqual(monitor._ingest_cell(inventory, inventory['tasks'][0], 'cpu'), u'窗口内有数据（5 个点）')
        self.assertEqual(monitor._ingest_cell(inventory, inventory['tasks'][0], 'mem'), u'窗口内无数据点')
        self.assertEqual(monitor._ingest_cell(inventory, inventory['tasks'][0], 'nothing'), inventory['ingestNote'] or u'未核查')
        cell, rate = monitor._ingest_task_cells(inventory, inventory['tasks'][0])
        self.assertEqual((cell, rate), (u'1 / 2', 0.5))

    def test_ingest_is_off_by_default(self):
        inventory, _jobs = build_inventory()
        self.assertFalse(inventory['ingestEnabled'])
        self.assertEqual(monitor._ingest_cell(inventory, inventory['tasks'][0], 'cpu'), u'未开启')
        self.assertEqual(monitor._ingest_task_cells(inventory, inventory['tasks'][0]), (u'未开启', None))

    def test_build_inventory_records_partial_failures_and_continues(self):
        with patch.object(monitor, '_collector_jobs', return_value=[dict(JOBS[0])]), \
             patch.object(monitor, '_resource_monitor_jobs', side_effect=RuntimeError('HTTP 502')), \
             patch.object(monitor, '_load_metric_names', side_effect=RuntimeError('HTTP 503')), \
             patch.object(monitor, '_alert_rules', return_value=[]), \
             patch.object(monitor, '_job_target_map', side_effect=fake_targets), \
             patch.object(monitor, '_status_detail', return_value={}), \
             patch.object(monitor, '_model_name', return_value=u'主机'):
            inventory = monitor._build_inventory()
        self.assertEqual(len(inventory['errors']), 2)
        self.assertTrue(inventory['frontendError'])
        self.assertTrue(inventory['metricError'])
        self.assertIn('HTTP 502', inventory['errors'][0][1])
        task = inventory['tasks'][0]
        self.assertFalse(task['visible'])
        self.assertEqual(monitor._task_alert_stats(task), (0, 0, u''))
        # 两个来源都读不到时任务清单为空，但盘点照常完成，诊断里写明原因
        results = dict([(record['name'], record['result']) for record in inventory['sources']])
        self.assertEqual(results[u'前端任务列表'], u'失败')
        self.assertEqual(results[u'指标元数据（采集服务旧版进程）'], u'失败')
        self.assertEqual(results[u'采集任务（CMDB 模型 _COLLECTOR_JOB）'], u'成功')
        with patch.object(monitor, '_collector_jobs', side_effect=RuntimeError('cmdb down')), \
             patch.object(monitor, '_resource_monitor_jobs', side_effect=RuntimeError('frontend down')), \
             patch.object(monitor, '_load_metric_names', side_effect=RuntimeError('metric down')), \
             patch.object(monitor, '_alert_rules', return_value=[]):
            empty = monitor._build_inventory()
        self.assertEqual(empty['tasks'], [])
        self.assertEqual([name for name, _reason in empty['errors']],
                         [u'采集任务读取失败', u'前端任务列表读取失败', u'指标元数据读取失败'])

    def test_task_row_cells(self):
        inventory, _jobs = build_inventory(ingest=True)
        row = dict(zip([column[0] for column in monitor.TASK_COLUMNS], monitor._task_row(inventory, inventory['tasks'][0])))
        self.assertEqual(row[u'采集成功率(执行状态)'], 1.0 / 3.0)
        self.assertEqual((row[u'成功'], row[u'无数据'], row[u'超时'], row[u'状态未知']), (1, 1, 1, 0))
        self.assertEqual(row[u'是否配置告警'], u'是（部分指标）')
        self.assertEqual(row[u'生效告警规则'], u'CPU告警')
        self.assertEqual((row[u'配置告警的指标数'], row[u'其中告警生效']), (2, 1))
        self.assertEqual(row[u'指标入库核查(有数据/配置指标)'], u'1 / 2')
        self.assertEqual(row[u'指标入库率'], 0.5)
        self.assertEqual(row[u'采集对象读取'], u'成功')
        self.assertNotIn('secret123', ' '.join([str(value) for value in row.values()]))
        stopped = dict(zip([column[0] for column in monitor.TASK_COLUMNS], monitor._task_row(inventory, inventory['tasks'][2])))
        self.assertEqual(stopped[u'采集成功率(执行状态)'], u'任务已停用')
        self.assertEqual(stopped[u'采集对象读取'], u'任务已停用，未查询采集状态（明细接口返回 0 个采集对象）')
        scan = dict(zip([column[0] for column in monitor.TASK_COLUMNS], monitor._task_row(inventory, inventory['tasks'][1])))
        self.assertEqual(scan[u'采集成功率(执行状态)'], u'非指标监控任务')
        self.assertEqual(scan[u'是否配置告警'], u'-')

    def test_coverage_counts_distinct_active_rules(self):
        """生效告警规则数按规则名去重：两个指标命中同一组规则时是 2 条，不是拼接串的个数，更不是字符数。"""
        extra = {'instanceId': 'rule3', 'name': '第三条', 'objectId': 'HOST', 'enabled': True, 'priority': 1,
                 'cmdb_instances_strategies': [{'instances': {'objectId': 'HOST', 'type': 'all'}}],
                 'alert_condition_strategies': [{'instanceId': 's3', 'conditionType': 'metricThreshold', 'conditionsOperator': 'or',
                                                 'multiConditions': [{'metricName': metric, 'type': 'bigger_than',
                                                                      'comparators': [{'level': 'warning', 'threshold': 1}]}
                                                                     for metric in ('cpu', 'mem')]}]}
        inventory, _jobs = build_inventory(alert_rows=ALERT_ROWS + [extra])
        task = inventory['tasks'][0]
        cpu = monitor._alert_summary(task, 'cpu')
        self.assertEqual(cpu['activeRuleNames'], ['CPU告警', '第三条'])
        self.assertEqual(cpu['activeRules'], u'CPU告警; 第三条')
        self.assertEqual(cpu['states'], u'生效')
        self.assertEqual(monitor._task_alert_stats(task), (2, 2, u'CPU告警; 第三条'))
        coverage = monitor._inventory_sheets(inventory)[5]['rows'][0]
        header = [column[0] for column in monitor.COVERAGE_COLUMNS]
        row = dict(zip(header, coverage))
        self.assertEqual(row[u'配置告警的指标数'], 2)
        self.assertEqual(row[u'告警生效的指标数'], 2)
        self.assertEqual(row[u'未配置告警的指标数'], 0)
        self.assertEqual(row[u'生效告警规则数'], 2)
        summary = dict([(entry[0], entry[1]) for entry in monitor._inventory_sheets(inventory)[0]['rows']])
        self.assertEqual(summary[u'告警规则总数'], 3)
        self.assertEqual(summary[u'启用的告警规则'], 2)
        self.assertEqual(summary[u'配置告警的指标数（任务×指标）'], 2)

    def test_schedule_and_run_mode_text(self):
        job = {'collectTime': {'startTime': '00:00:00', 'endTime': '23:59:59'},
               'effectiveTime': {'type': 'static', 'static': {'dayOfWeek': [0, 1, 2, 3, 4, 5, 6],
                                                              'dayTimeRange': [{'dayStartTime': '00:00:00', 'dayEndTime': '23:59:59'}]}},
               'centralizedEnable': False, 'useAgentChannel': True}
        self.assertEqual(monitor._schedule_text(job), u'采集时段 00:00:00~23:59:59；长期有效（每周 7 天，时段 00:00:00~23:59:59）')
        self.assertEqual(monitor._run_mode_text(job), u'Agent 通道')
        self.assertEqual(monitor._run_mode_text({'centralizedEnable': True}), u'集中式采集（服务端采集机）')
        self.assertEqual(monitor._run_mode_text({}), u'Agent')
        self.assertEqual(monitor._schedule_text({}), u'')


class ConfigSheetTests(unittest.TestCase):
    """监控配置清单页：监控对象 → 任务 → 套件 → 指标 → 是否配置告警 → 告警阈值。"""

    def sheet(self, inventory):
        result = monitor._inventory_sheets(inventory)[1]
        self.assertEqual(result['title'], u'监控配置清单')
        for row in result['rows']:
            self.assertEqual(len(row), len(result['header']))
        return result['header'], [dict(zip(result['header'], row)) for row in result['rows']], result['marks']

    def test_column_order_follows_the_question(self):
        header, _rows, _marks = self.sheet(build_inventory()[0])
        self.assertEqual(header, [u'监控对象（模型）', u'任务名', u'套件', u'指标集', u'指标', u'指标名', u'单位',
                                  u'是否配置告警', u'告警是否生效', u'告警级别', u'告警阈值', u'告警规则',
                                  u'任务是否启用', u'模型ID', u'任务ID'])

    def test_one_row_per_object_task_metric(self):
        header, rows, marks = self.sheet(build_inventory()[0])
        self.assertEqual([(row[u'任务名'], row[u'指标名']) for row in rows],
                         [('主机默认', 'cpu'), ('主机默认', 'mem'), ('已停用', 'cpu'), ('旧版任务', '')])
        self.assertFalse([row for row in rows if row[u'任务名'] == '智能扫描'])       # 智能扫描不是指标监控
        by_key = dict([((row[u'任务名'], row[u'指标名']), row) for row in rows])
        cpu = by_key[('主机默认', 'cpu')]
        self.assertEqual([cpu[name] for name in header[:12]],
                         [u'主机', '主机默认', 'System', 'cpu', 'CPU使用率', 'cpu', 'percent',
                          u'是', u'生效', u'严重; 警告', u'严重：>90; 警告：>80', 'CPU告警'])
        self.assertEqual([cpu[name] for name in header[12:]], [u'是', 'HOST', 'jobA'])
        mem = by_key[('主机默认', 'mem')]
        self.assertEqual([mem[u'是否配置告警'], mem[u'告警是否生效'], mem[u'告警阈值'], mem[u'告警规则']],
                         [u'是', u'规则已停用', u'紧急：>95', '已停用规则'])
        stopped = by_key[('已停用', 'cpu')]
        self.assertEqual([stopped[u'任务名'], stopped[u'套件'], stopped[u'指标'], stopped[u'是否配置告警'],
                          stopped[u'告警是否生效'], stopped[u'告警阈值'], stopped[u'任务是否启用'], stopped[u'模型ID']],
                         ['已停用', u'（任务不在前端任务列表，套件未知）', 'CPU使用率', u'否', '', '', u'否', 'MYSQL@ONEMODEL'])
        empty = by_key[('旧版任务', '')]
        self.assertEqual([empty[u'套件'], empty[u'指标'], empty[u'是否配置告警'], empty[u'任务是否启用']],
                         [u'（任务不在前端任务列表，套件未知）', u'（无配置指标）', u'否', u'是'])
        self.assertEqual(marks, {0: {8: 'good'}, 1: {8: 'warn'}, 2: {7: 'bad'}, 3: {7: 'bad'}})

    def test_metric_read_failure_is_not_reported_as_no_alert(self):
        with patch.object(monitor, '_collector_jobs', return_value=[dict(JOBS[0])]), \
             patch.object(monitor, '_resource_monitor_jobs', return_value=dict(FRONTEND)), \
             patch.object(monitor, '_load_metric_names', side_effect=RuntimeError('HTTP 503')), \
             patch.object(monitor, '_alert_rules', return_value=[]), \
             patch.object(monitor, '_job_target_map', return_value=({}, u'')), \
             patch.object(monitor, '_model_name', return_value=u'主机'):
            inventory = monitor._build_inventory()
        _header, rows, marks = self.sheet(inventory)
        self.assertEqual(len(rows), 1)
        self.assertEqual([rows[0][u'指标'], rows[0][u'是否配置告警']], [u'（指标读取失败）', u'未读取到告警'])
        self.assertEqual(marks, {})                                   # 没读到不等于没配置，不标红

    def test_plugin_text_explains_why_it_is_unknown(self):
        visible = {'visible': True, 'front': {'pluginName': ''}}
        hidden = {'visible': False, 'front': {}}
        self.assertEqual(monitor._plugin_text({'visible': True, 'front': {'pluginName': 'System'}}, {'frontendError': False}), 'System')
        self.assertEqual(monitor._plugin_text(visible, {'frontendError': False}), u'（前端任务列表未给出套件）')
        self.assertEqual(monitor._plugin_text(hidden, {'frontendError': False}), u'（任务不在前端任务列表，套件未知）')
        self.assertEqual(monitor._plugin_text(hidden, {'frontendError': True}), u'（前端任务列表读取失败，套件未知）')

    def test_marks_become_cell_fills_in_the_sheet_xml(self):
        sheets = monitor._inventory_sheets(build_inventory()[0])
        xml = monitor._sheet_xml(sheets[1], monitor._StringTable())
        self.assertIn('<c r="I2" s="7" t="s">', xml)        # 生效：浅绿
        self.assertIn('<c r="I3" s="6" t="s">', xml)        # 规则已停用：浅黄
        self.assertIn('<c r="H4" s="5" t="s">', xml)        # 未配置告警：浅红
        self.assertIn('<c r="H5" s="5" t="s">', xml)        # 无配置指标的任务同样标红
        self.assertIn('<c r="H2" s="0" t="s">', xml)        # 「是」本身不标色
        self.assertIn('<c r="B2" s="0" t="s">', xml)        # 其它列不受影响
        self.assertIn('<cellXfs count="8">', monitor._XLSX_STYLES_XML)
        self.assertIn('<fills count="6">', monitor._XLSX_STYLES_XML)

    def test_marks_never_override_number_formats(self):
        sheet = monitor._new_sheet(u'x', [(u'a', 'int'), (u'b', 'text')])
        sheet['rows'] = [[5, u'文本']]
        sheet['marks'] = {0: {0: 'bad', 1: 'good'}}
        xml = monitor._sheet_xml(sheet, monitor._StringTable())
        self.assertIn('<c r="A2" s="3"><v>5</v></c>', xml)  # 数值单元格保持数字样式
        self.assertIn('<c r="B2" s="7" t="s">', xml)

    @unittest.skipIf(openpyxl is None, '未安装 openpyxl，跳过读回校验')
    def test_openpyxl_reads_back_the_sheet_and_fills(self):
        directory = new_scratch_dir(self)
        path = os.path.join(directory, 'report.xlsx')
        monitor._write_xlsx(path, monitor._inventory_sheets(build_inventory()[0]))
        book = openpyxl.load_workbook(path)
        sheet = book[u'监控配置清单']
        self.assertEqual(sheet.max_row, 5)
        self.assertEqual([cell.value for cell in sheet[1]][:9],
                         [u'监控对象（模型）', u'任务名', u'套件', u'指标集', u'指标', u'指标名', u'单位', u'是否配置告警', u'告警是否生效'])
        self.assertEqual([cell.value for cell in sheet[2]][:11],
                         [u'主机', '主机默认', 'System', 'cpu', 'CPU使用率', 'cpu', 'percent', u'是', u'生效', u'严重; 警告', u'严重：>90; 警告：>80'])
        for cell, colour in (('I2', 'D9EAD3'), ('I3', 'FFF2CC'), ('H4', 'F8D7DA'), ('H5', 'F8D7DA')):
            self.assertEqual(sheet[cell].fill.patternType, 'solid', cell)
            self.assertTrue(sheet[cell].fill.fgColor.rgb.endswith(colour), (cell, sheet[cell].fill.fgColor.rgb))
        self.assertIsNone(sheet['H2'].fill.patternType)     # 未标色的单元格没有底色
        self.assertIsNone(sheet['B2'].fill.patternType)
        self.assertEqual(sheet.freeze_panes, 'A2')
        self.assertEqual(sheet.auto_filter.ref, 'A1:O5')


class XlsxWriterTests(unittest.TestCase):
    """零依赖 xlsx 写入。"""

    def setUp(self):
        directory = new_scratch_dir(self)
        self.path = os.path.join(directory, 'report.xlsx')

    def sample_sheets(self):
        first = monitor._new_sheet(u'监控任务', [(u'任务', 'text'), (u'成功', 'int'), (u'成功率', 'pct')])
        first['rows'] = [[u'主机<&"任务"', 3, 0.75], [u'带控制\x01符', 0, 0.0], [u'空值', None, u'任务已停用'], [u'数字字符串', '12', None]]
        second = monitor._new_sheet(u'口径与说明', [(u'条目', 'text'), (u'内容', 'text')])
        second['wrap'] = True
        second['rows'] = [[u'说明', u'很长的文字' * 30], [u'超长', u'长' * 40000]]
        return [first, second]

    def test_write_xlsx_structure(self):
        monitor._write_xlsx(self.path, self.sample_sheets())
        with zipfile.ZipFile(self.path) as archive:
            names = archive.namelist()
            self.assertEqual(names[0], '[Content_Types].xml')
            self.assertEqual(sorted(names), sorted(['[Content_Types].xml', '_rels/.rels', 'xl/workbook.xml',
                                                    'xl/_rels/workbook.xml.rels', 'xl/styles.xml', 'xl/sharedStrings.xml',
                                                    'xl/worksheets/sheet1.xml', 'xl/worksheets/sheet2.xml']))
            for name in names:        # 每个部件都是合法 XML
                xml.dom.minidom.parseString(archive.read(name))
            workbook = archive.read('xl/workbook.xml').decode('utf-8')
            self.assertIn(u'<sheet name="监控任务" sheetId="1" r:id="rId1"/>', workbook)
            self.assertIn(u'<sheet name="口径与说明" sheetId="2" r:id="rId2"/>', workbook)
            types = archive.read('[Content_Types].xml').decode('utf-8')
            self.assertIn('/xl/worksheets/sheet2.xml', types)
            sheet = archive.read('xl/worksheets/sheet1.xml').decode('utf-8')
            self.assertIn('<pane ySplit="1"', sheet)
            self.assertIn('<autoFilter ref="A1:C5"/>', sheet)
            self.assertIn('<c r="B2" s="3"><v>3</v></c>', sheet)          # 整数样式
            self.assertIn('<c r="C2" s="2"><v>0.75</v></c>', sheet)       # 百分比样式
            self.assertIn('<c r="B3" s="3"><v>0</v></c>', sheet)          # 0 要写出来，不能当空值
            self.assertIn('<c r="C3" s="2"><v>0</v></c>', sheet)
            shared = archive.read('xl/sharedStrings.xml').decode('utf-8')
            self.assertIn('主机&lt;&amp;"任务"', shared)
            self.assertIn('带控制符', shared)                              # 控制字符被剔除
            self.assertNotIn('\x01', shared)
        self.assertTrue(os.path.getsize(self.path) > 0)

    def test_write_xlsx_truncates_cells_over_excel_limit(self):
        monitor._write_xlsx(self.path, self.sample_sheets())
        with zipfile.ZipFile(self.path) as archive:
            shared = archive.read('xl/sharedStrings.xml').decode('utf-8')
        self.assertIn(u'(截断)', shared)
        longest = max([len(node.firstChild.nodeValue) for node in xml.dom.minidom.parseString(shared).getElementsByTagName('t')])
        self.assertLessEqual(longest, monitor._XLSX_CELL_LIMIT)

    def test_write_xlsx_removes_partial_file_on_error(self):
        with patch.object(monitor.zipfile, 'ZipFile', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                monitor._write_xlsx(self.path, self.sample_sheets())
        self.assertFalse(os.path.exists(self.path))

    def test_column_names(self):
        self.assertEqual([monitor._column_name(index) for index in (0, 1, 25, 26, 51, 52, 701, 702)],
                         ['A', 'B', 'Z', 'AA', 'AZ', 'BA', 'ZZ', 'AAA'])

    def test_xml_text(self):
        self.assertEqual(monitor._xml_text(u'a<b>&"c"'), u'a&lt;b&gt;&amp;"c"')     # 文本节点里的引号不需要转义
        self.assertEqual(monitor._xml_text(u'x\x00\x01\x08\x0b\x0c\x0e\x1fy'), u'xy')
        self.assertEqual(monitor._xml_text(None), u'')
        self.assertEqual(monitor._xml_text(12), u'12')

    def test_inventory_sheets_shape(self):
        inventory, _jobs = build_inventory(ingest=True)
        sheets = monitor._inventory_sheets(inventory)
        self.assertEqual([sheet['title'] for sheet in sheets],
                         [u'汇总', u'监控配置清单', u'监控任务', u'指标明细', u'告警策略', u'资源类型覆盖', u'采集对象明细', u'排查诊断', u'口径与说明'])
        for sheet in sheets:
            self.assertEqual(len(sheet['header']), len(sheet['types']), sheet['title'])
            for row in sheet['rows']:
                self.assertEqual(len(row), len(sheet['header']), sheet['title'])
        by_title = dict([(sheet['title'], sheet) for sheet in sheets])
        self.assertEqual(len(by_title[u'监控任务']['rows']), 4)
        self.assertEqual(len(by_title[u'指标明细']['rows']), 3)            # jobA 两个指标 + jobB 一个
        self.assertEqual(len(by_title[u'告警策略']['rows']), 4)            # cpu 两个级别 + mem、disk 各一个
        self.assertEqual(len(by_title[u'采集对象明细']['rows']), 3)
        coverage = by_title[u'资源类型覆盖']['rows']
        self.assertEqual([row[0] for row in coverage], ['HOST', 'MYSQL@ONEMODEL', 'PHYSICAL_SERVER@ONEMODEL'])
        self.assertEqual(coverage[0][2:13], [1, 1, 1, 3, 1, 1.0 / 3.0, 2, 2, 1, 0, 1])
        self.assertEqual(coverage[1][2:13], [1, 0, 0, 0, 0, None, 1, 0, 0, 1, 0])       # 已停用的 MYSQL 任务：不查状态，指标告警匹配不到
        # 汇总页的采集成功率与各状态数对得上，没有被重复累加
        summary = by_title[u'汇总']['rows']
        values = dict([(row[0], row[1]) for row in summary])
        self.assertEqual(values[u'采集对象总数'], 3)
        self.assertEqual(values[u'　其中 成功'], 1)
        self.assertEqual(values[u'采集成功率（执行状态口径）'], u'33.33%')
        self.assertEqual(values[u'采集任务总数'], 4)
        self.assertEqual(values[u'启用中的监控任务'], 2)
        self.assertEqual(values[u'配置指标数（任务×指标）'], 3)
        self.assertEqual(values[u'配置告警的指标数（任务×指标）'], 2)
        self.assertEqual(values[u'未配置告警的指标数（任务×指标）'], 1)
        self.assertEqual(values[u'监控资源类型数'], 3)
        self.assertEqual(values[u'　其中 告警生效'], 1)
        self.assertEqual(values[u'告警规则总数'], 2)
        self.assertEqual(values[u'指标数据入库核查'], u'1 / 2')

    def test_sheets_never_leak_parameter_values(self):
        inventory, _jobs = build_inventory(ingest=True)
        for sheet in monitor._inventory_sheets(inventory):
            text = sheet_text(sheet)
            for value in ('secret123', AK, SK, '161'):
                self.assertNotIn(value, text, sheet['title'])
        task_header = [column[0] for column in monitor.TASK_COLUMNS]
        self.assertIn(u'采集参数(仅参数名)', task_header)
        self.assertNotIn(u'采集参数(脱敏)', task_header)
        row = dict(zip(task_header, monitor._inventory_sheets(inventory)[2]['rows'][0]))
        self.assertEqual(row[u'采集参数(仅参数名)'], u'password, port, openapiAkText, openapiSkText, 执行主机=$.ip')

    def test_object_sheet_truncates_at_limit(self):
        inventory, _jobs = build_inventory()
        with patch.object(monitor, 'OBJECT_DETAIL_LIMIT', 2):
            sheet = monitor._inventory_sheets(inventory)[6]
        self.assertEqual(len(sheet['rows']), 3)
        self.assertIn(u'另有 1 行未写入', sheet['rows'][-1][5])

    @unittest.skipIf(openpyxl is None, '未安装 openpyxl，跳过读回校验')
    def test_openpyxl_reads_back_every_sheet(self):
        inventory, _jobs = build_inventory(ingest=True)
        monitor._write_xlsx(self.path, monitor._inventory_sheets(inventory))
        book = openpyxl.load_workbook(self.path)
        self.assertEqual(book.sheetnames, [u'汇总', u'监控配置清单', u'监控任务', u'指标明细', u'告警策略', u'资源类型覆盖', u'采集对象明细', u'排查诊断', u'口径与说明'])
        tasks = book[u'监控任务']
        header = [cell.value for cell in tasks[1]]
        self.assertEqual(header, [column[0] for column in monitor.TASK_COLUMNS])
        first = dict(zip(header, [cell.value for cell in tasks[2]]))
        self.assertEqual(first[u'任务ID'], 'jobA')
        self.assertEqual(first[u'成功'], 1)
        self.assertAlmostEqual(first[u'采集成功率(执行状态)'], 1.0 / 3.0)
        self.assertEqual(tasks.cell(row=2, column=1).value, 'jobA')
        rate_cell = tasks.cell(row=2, column=header.index(u'采集成功率(执行状态)') + 1)
        self.assertEqual(rate_cell.number_format, '0.00%')
        self.assertEqual(tasks.freeze_panes, 'A2')
        metrics = book[u'指标明细']
        rows = [[cell.value for cell in row] for row in metrics.iter_rows(min_row=2)]
        cpu = [row for row in rows if row[5] == 'cpu' and row[0] == 'jobA'][0]
        metric_header = [cell.value for cell in metrics[1]]
        self.assertEqual(cpu[metric_header.index(u'是否配置告警')], u'是')
        self.assertEqual(cpu[metric_header.index(u'告警是否生效')], u'生效')
        self.assertEqual(cpu[metric_header.index(u'告警阈值')], u'严重：>90; 警告：>80')
        self.assertEqual(cpu[metric_header.index(u'指标数据入库核查')], u'窗口内有数据（5 个点）')
        objects = book[u'采集对象明细']
        self.assertEqual(objects.cell(row=2, column=9).value, u'成功')
        self.assertEqual(objects.cell(row=4, column=9).value, u'超时')
        alert = book[u'告警策略']
        self.assertEqual([cell.value for cell in alert[1]], [column[0] for column in monitor.ALERT_COLUMNS])
        self.assertEqual(alert.cell(row=2, column=17).value, u'>80')
        self.assertEqual(alert.cell(row=3, column=16).value, u'严重')
        whole_book = '\n'.join([str(cell.value) for name in book.sheetnames for row in book[name].iter_rows() for cell in row])
        self.assertNotIn('secret123', whole_book)
        self.assertIn('CPU使用率', whole_book)


class DiagnosticsTests(unittest.TestCase):
    """排查诊断：每次接口调用的记录、每个数据源的读取结果与日志、任务清单并集、诊断页。"""

    def setUp(self):
        monitor._reset_calls()
        self.logs = ListHandler([])
        self.previous = monitor.LOGGER.level
        monitor.LOGGER.setLevel(logging.DEBUG)
        monitor.LOGGER.addHandler(self.logs)

    def tearDown(self):
        monitor.LOGGER.removeHandler(self.logs)
        monitor.LOGGER.setLevel(self.previous)

    def fake_http(self, status, body, request_error=None):
        """替换 HTTP 连接层：返回指定状态码与响应体，或在发起请求时抛错。"""
        response = type('Response', (object,), {'status': status, 'read': lambda self: body})()
        connection = type('Connection', (object,), {
            'request': (lambda *args: (_ for _ in ()).throw(request_error)) if request_error else (lambda *args: None),
            'getresponse': lambda self: response, 'close': lambda self: None})()
        client = type('Client', (object,), {'HTTPConnection': staticmethod(lambda *a, **k: connection)})
        return patch.object(monitor, '_http_client', client)

    # ---- 每次接口调用 ----
    def test_response_shape_describes_structure_without_values(self):
        shape = monitor._response_shape
        self.assertEqual(shape({'code': 0, 'data': {'list': [{'b': 'x', 'a': 'y'}], 'total': 5}}), u'data{list[1][{a,b}], total}')
        self.assertEqual(shape({'data': {'jobs': [], 'total': 0}}), u'data{jobs[0], total}')
        self.assertEqual(shape({'code': 133037, 'error': 'x'}), u'响应{code, error}')
        self.assertEqual(shape([1, 2, 3]), u'响应 是长度 3 的数组')
        self.assertEqual(shape(None), u'没有 data')
        self.assertEqual(shape(u''), u'空响应')
        self.assertEqual(shape(u'<html>login page</html>'), u'响应 <html>login page</html>')   # 返回了网页而不是 JSON 时能看出来          # 返回了网页而不是 JSON 时能看出来

    def test_every_call_is_recorded(self):
        body = b'{"code":0,"data":{"list":[{"instanceId":"a"}],"total":1}}'
        with self.fake_http(200, body):
            monitor._http('POST', '10.0.0.9', 8079, '/v3/object/X/instance/_search', body={'page': 1})
        call = monitor._CALLS[-1]
        self.assertEqual((call['method'], call['target'], call['status'], call['code'], call['bytes'], call['error']),
                         ('POST', '10.0.0.9:8079', 200, 0, len(body), u''))
        self.assertEqual(call['path'], '/v3/object/X/instance/_search')
        self.assertEqual(call['shape'], u'data{list[1][{instanceId}], total}')
        self.assertGreaterEqual(call['elapsed'], 0)
        debug = [m for m in self.logs.at_level('DEBUG') if m.startswith('[_http]')][-1]
        self.assertIn('POST 10.0.0.9:8079/v3/object/X/instance/_search -> HTTP 200', debug)
        self.assertIn('data{list[1][{instanceId}], total}', debug)

    def test_http_failure_names_the_target_and_keeps_the_platform_error(self):
        with self.fake_http(404, b'{"code":404,"error":"contract not found"}'):
            with self.assertRaises(RuntimeError) as caught:
                monitor._http('GET', '10.0.0.9', 12000, '/api/v1/list-resource-monitor-job')
        self.assertIn('HTTP 404 GET 10.0.0.9:12000/api/v1/list-resource-monitor-job: contract not found', str(caught.exception))
        self.assertIn('contract not found', monitor._CALLS[-1]['error'])
        with self.fake_http(200, b'{"code":133037,"error":"\u89e3\u538b\u5931\u8d25"}'):
            with self.assertRaises(RuntimeError) as caught:
                monitor._http('POST', '10.0.0.9', 8125, '/api/v2/collector-metric-names')
        self.assertIn('API code 133037', str(caught.exception))
        self.assertIn('POST 10.0.0.9:8125/api/v2/collector-metric-names', str(caught.exception))

    def test_connection_failure_names_the_target(self):
        with self.fake_http(None, b'', request_error=IOError('Connection refused')):
            with self.assertRaises(RuntimeError) as caught:
                monitor._http('GET', '10.0.0.9', 8125, '/api/v1/collector-metric-names')
        self.assertIn('GET 10.0.0.9:8125/api/v1/collector-metric-names', str(caught.exception))
        self.assertIn('Connection refused', str(caught.exception))
        self.assertEqual((monitor._CALLS[-1]['status'], monitor._CALLS[-1]['target']), (None, '10.0.0.9:8125'))
        self.assertIn('Connection refused', monitor._CALLS[-1]['error'])

    def test_call_log_is_capped(self):
        with patch.object(monitor, '_CALL_LOG_LIMIT', 3):
            for index in range(5):
                monitor._record_call('GET', 'h:1', '/p%d' % index, 200, 0, 1, 0.0, u'', u'')
        self.assertEqual([call['path'] for call in monitor._CALLS], ['/p0', '/p1', '/p2'])
        self.assertEqual(monitor._CALLS_DROPPED[0], 2)
        monitor._reset_calls()
        self.assertEqual((monitor._CALLS, monitor._CALLS_DROPPED[0], monitor._STATUS_STATS), ([], 0, {'pairs': 0, 'failed': 0}))

    # ---- 每个数据源 ----
    def test_source_logs_by_result(self):
        inventory = {'sources': []}
        value, error = monitor._source(inventory, u'甲（测试）', u'用途', u'影响甲', lambda: [1, 2], u'空提示')
        self.assertEqual((value, error), ([1, 2], u''))
        monitor._source(inventory, u'乙（测试）', u'用途', u'影响乙', lambda: [], u'乙为空时这样查')
        monitor._source(inventory, u'丙（测试）', u'用途', u'影响丙', lambda: (_ for _ in ()).throw(RuntimeError('HTTP 502')), u'')
        monitor._source(inventory, u'丁（测试）', u'用途', u'影响丁', lambda: None, u'')
        results = [(record['name'].split(u'（')[0], record['result'], record['count']) for record in inventory['sources']]
        self.assertEqual(results, [(u'甲', u'成功', 2), (u'乙', u'为空', 0), (u'丙', u'失败', None), (u'丁', u'为空', 0)])
        self.assertEqual(inventory['sources'][1]['hint'], u'乙为空时这样查')
        self.assertIn('HTTP 502', inventory['sources'][2]['error'])
        self.assertIn(u'其它可能', inventory['sources'][2]['hint'])            # 失败的数据源给出排查方向
        self.assertIn(u'服务内部错误', inventory['sources'][2]['hint'])         # 按失败的形态给提示（这里抛的是 HTTP 502）
        self.assertNotIn(u'影响丙', inventory['sources'][2]['hint'])           # 影响范围另有专门的位置，不在提示里重复
        self.assertEqual(inventory['sources'][0]['hint'], u'')                # 读到数据的数据源不显示「为空时才该看的提示」
        info, warning, error = self.logs.at_level('INFO'), self.logs.at_level('WARNING'), self.logs.at_level('ERROR')
        self.assertTrue(any(m.startswith(u'[数据源] 甲（测试）：读到 2 条') for m in info), info)
        self.assertTrue(any(m.startswith(u'[数据源] 乙（测试）：返回 0 条') and u'乙为空时这样查' in m for m in warning), warning)
        self.assertTrue(any(m.startswith(u'[数据源] 丙（测试）：失败') and 'HTTP 502' in m for m in error), error)
        self.assertEqual(len(error), 2)                                       # 失败的数据源打两条 ERROR（结果、排查方向）；返回空数据只打 WARNING
        self.assertIn(u'[数据源] 丙（测试） 排查方向：', error[1])

    def test_failure_hint_matches_the_kind_of_failure(self):
        def record(states, error=u''):
            return {'states': states, 'error': error, 'targets': [u'10.0.0.9:8125'], 'interfaces': [u'GET /x']}
        hint = monitor._failure_hint(record(u'连接失败', u'RuntimeError: GET 10.0.0.9:8125/x 连接或读取失败: Connection refused'))
        self.assertIn(u'请求没有发到服务', hint)
        self.assertIn(u'地址或端口', hint)
        hint = monitor._failure_hint(record(u'HTTP 404', u'RuntimeError: HTTP 404 POST 10.0.0.9:8079/v3/object/X/instance/_search'))
        self.assertIn(u'组织（org）与目标环境不一致', hint)
        hint = monitor._failure_hint(record(u'HTTP 403', u'RuntimeError: HTTP 403 GET 10.0.0.9:12000/x'))
        self.assertIn(u'没有读取权限', hint)
        hint = monitor._failure_hint(record(u'HTTP 500；code 500', u'RuntimeError: HTTP 500 GET 10.0.0.9:12000/x'))
        self.assertIn(u'服务内部错误', hint)
        self.assertIn(u'组织（org）', hint)
        hint = monitor._failure_hint(record(u'HTTP 200；code 133037', u'RuntimeError: API code 133037: 解压失败'))
        self.assertIn(u'平台返回的错误码', hint)
        self.assertTrue(all(u'DEBUG' in monitor._failure_hint(record(*item)) for item in (
            (u'连接失败', u''), (u'HTTP 404', u''), (u'HTTP 403', u''), (u'HTTP 500', u''), (u'HTTP 200；code 1', u''))))

    # ---- 任务清单并集 ----
    def test_merge_jobs_marks_where_each_task_came_from(self):
        cmdb = [{'instanceId': 'a', 'jobName': 'A', 'objectId': 'HOST'}, {'instanceId': 'b', 'jobName': 'B', 'objectId': 'HOST'}]
        frontend = {'a': {'configId': 'a', 'jobName': 'A'}, 'c': {'configId': 'c', 'jobName': 'C', 'objectId': 'MYSQL@ONEMODEL'}}
        merged = monitor._merge_jobs(cmdb, frontend)
        self.assertEqual([(job['instanceId'], origin) for job, origin in merged], [('a', u'both'), ('b', u'cmdb'), ('c', u'frontend')])
        only = dict([(job['instanceId'], job) for job, _origin in merged])['c']
        self.assertEqual(only['instanceId'], 'c')                             # 前端列表的任务补上 instanceId
        self.assertEqual(only['jobName'], 'C')
        self.assertEqual(frontend['c'].get('instanceId'), None)                # 不改动前端列表的原对象
        self.assertEqual([job['instanceId'] for job, _origin in monitor._merge_jobs(cmdb, frontend, {'HOST'})], ['a', 'b'])
        self.assertEqual(monitor._merge_jobs(None, None), [])

    def test_frontend_only_task_is_filled_in_when_cmdb_has_nothing(self):
        # 有的环境任务不写进 CMDB 模型：只认模型会让所有 sheet 都空
        front_only = {'jobF': {'configId': 'jobF', 'jobName': '前端才有', 'objectId': 'HOST', 'objectName': '主机',
                               'enabled': True, 'pluginName': '某套件', 'metricSetName': ['cpu']}}
        with patch.object(monitor, '_collector_jobs', side_effect=RuntimeError('HTTP 404')), \
             patch.object(monitor, '_resource_monitor_jobs', return_value=front_only), \
             patch.object(monitor, '_load_metric_names', return_value=(list(METRICS[:1]) + [
                 {'metricName': 'cpu', 'displayName': 'CPU', 'objectId': 'HOST', 'metricSet': [], 'unit': '',
                  'jobList': [{'instanceId': 'jobF'}]}], 2)), \
             patch.object(monitor, '_alert_rules', return_value=[]), \
             patch.object(monitor, '_job_target_map', return_value=({}, u'')), \
             patch.object(monitor, '_model_name', return_value=u'主机'):
            inventory = monitor._build_inventory()
        self.assertEqual([(task['id'], task['origin'], task['category'], task['visible'], task['enabled'], len(task['metrics']))
                          for task in inventory['tasks']], [('jobF', u'frontend', u'监控任务', True, True, 1)])
        row = dict(zip([column[0] for column in monitor.TASK_COLUMNS], monitor._task_row(inventory, inventory['tasks'][0])))
        self.assertEqual(row[u'任务记录来源'], u'仅前端任务列表')
        self.assertEqual(row[u'监控套件'], u'某套件')
        self.assertEqual(row[u'采集成功率(执行状态)'], u'无采集对象')
        self.assertEqual(inventory['errors'], [(u'采集任务读取失败', 'RuntimeError: HTTP 404')])
        notes = dict(inventory['notes'])
        self.assertIn(u'仅前端任务列表有 1 条（已补全', notes[u'任务清单合并'])
        self.assertTrue(any(m.startswith(u'[数据源] 前端任务列表：读到 1 条') for m in self.logs.at_level('INFO')))
        self.assertTrue(any(m.startswith(u'[数据源] 采集任务（CMDB 模型 _COLLECTOR_JOB）：失败') for m in self.logs.at_level('ERROR')))

    # ---- 整体 ----
    def test_preflight_fails_fast_when_org_is_unknown(self):
        environ = {key: value for key, value in os.environ.items() if key != 'EASYOPS_ORG'}
        with patch.object(monitor, '_agent_config_host_org', return_value=('', '')), \
             patch.dict(monitor.__dict__, {'EASYOPS_ORG': ''}), patch.dict(os.environ, environ, clear=True):
            with self.assertRaises(RuntimeError) as caught:
                monitor._build_inventory()
        self.assertIn(u'无法确定组织（org）', str(caught.exception))
        self.assertIn('EASYOPS_ORG', str(caught.exception))
        self.assertEqual(monitor._CALLS, [])                                   # 配置不对就不发出任何请求

    def test_build_inventory_records_sources_env_and_notes(self):
        inventory, _jobs = build_inventory()
        names = [record['name'] for record in inventory['sources']]
        self.assertEqual(names, [u'采集任务（CMDB 模型 _COLLECTOR_JOB）', u'前端任务列表', u'指标元数据（采集服务旧版进程）',
                                 u'告警规则（CMDB 模型 ALERT_RULE）', u'采集对象明细（任务明细接口）', u'采集状态（任务状态接口）'])
        self.assertEqual([record['result'] for record in inventory['sources']], [u'成功'] * 6)
        self.assertEqual([record['count'] for record in inventory['sources']], [4, 1, 4, 2, 3, 3])
        for record in inventory['sources']:
            self.assertTrue(record['affects'] and record['purpose'] and record['elapsed'] >= 0)
        env = dict(inventory['env'])
        self.assertEqual(env[u'脚本版本'], monitor.VERSION)
        self.assertIn(u'（来源：', env[u'组织（org）'])
        self.assertTrue(all(env[name].startswith(u'http://10.0.0.9:') for name in env if name.startswith(u'服务地址：')))
        self.assertEqual(len([name for name in env if name.startswith(u'服务地址：')]), 4)
        notes = dict(inventory['notes'])
        self.assertIn(u'CMDB 模型 4 条，前端任务列表 1 条；两者都有 1 条，仅 CMDB 模型有 3 条，仅前端任务列表有 0 条', notes[u'任务清单合并'])
        self.assertIn(u'绑定到本次任务清单的「任务×指标」共 3 组', notes[u'指标与任务的绑定'])
        self.assertEqual(inventory['errors'], [])
        self.assertEqual((inventory['calls'], inventory['callsDropped']), ([], 0))   # 全部数据源被替换，没有真实请求
        self.assertEqual([task['origin'] for task in inventory['tasks']], [u'both', u'cmdb', u'cmdb', u'cmdb'])

    def test_empty_sources_are_called_out(self):
        with patch.object(monitor, '_collector_jobs', return_value=[]), \
             patch.object(monitor, '_resource_monitor_jobs', return_value={}), \
             patch.object(monitor, '_load_metric_names', return_value=([], 0)), \
             patch.object(monitor, '_alert_rules', return_value=[]):
            inventory = monitor._build_inventory()
        self.assertEqual(inventory['tasks'], [])
        self.assertEqual([record['result'] for record in inventory['sources'][:4]], [u'为空'] * 4)
        self.assertTrue(all(record['hint'] for record in inventory['sources'][:4]))
        self.assertIn(u'任务清单为空', dict(inventory['notes']))
        warning = u'\n'.join(self.logs.at_level('WARNING'))
        self.assertIn(u'[数据源] 采集任务（CMDB 模型 _COLLECTOR_JOB）：返回 0 条', warning)
        self.assertIn(u'[盘点结果] 任务清单为空', warning)
        self.assertEqual(inventory['errors'], [])                               # 为空不是失败

    def test_rate_is_unknown_not_zero_when_no_status_was_read(self):
        """状态接口不可用时「状态未知」不等于「采集失败」：成功率不能写成 0%。"""
        silent = dict([(key, {'code': 'unknown', 'codes': ['unknown'], 'lastErr': u'状态接口未返回 1 个执行主机的采集状态',
                              'lastTime': None, 'executors': 1, 'agentVersion': u'', 'samplerVersion': u'',
                              'hosts': [u'10.0.0.1'], 'name': u'10.0.0.1'}) for key in ('i1', 'i2', 'i3')])
        inventory, _jobs = build_inventory()
        inventory['tasks'][0]['status'] = dict(silent)
        inventory['tasks'][0]['counts'] = dict([(code, 3 if code == 'unknown' else 0) for code in monitor.STATUS_ORDER])
        row = dict(zip([column[0] for column in monitor.TASK_COLUMNS], monitor._task_row(inventory, inventory['tasks'][0])))
        self.assertEqual(row[u'采集成功率(执行状态)'], u'状态未读到')
        totals = monitor._task_totals(inventory['tasks'])
        self.assertEqual(monitor._overall_rate_text(totals['targets'], totals['ok'], totals['unknown']),
                         u'无法确定（3 个采集对象都没有读到状态，不等于采集失败）')
        coverage = monitor._inventory_sheets(inventory)[5]['rows'][0]
        self.assertEqual(coverage[7], u'状态未读到')
        self.assertEqual(monitor._overall_rate_text(0, 0, 0), u'-')
        self.assertEqual(monitor._overall_rate_text(4, 1, 3), u'25.00%')     # 读到过状态就照常计算

    def test_metrics_not_bound_to_any_task_are_called_out(self):
        loose = [dict(metric, jobList=[]) for metric in METRICS]
        with patch.object(monitor, '_collector_jobs', return_value=[dict(JOBS[0])]), \
             patch.object(monitor, '_resource_monitor_jobs', return_value=dict(FRONTEND)), \
             patch.object(monitor, '_load_metric_names', return_value=(loose, len(loose))), \
             patch.object(monitor, '_alert_rules', return_value=[]), \
             patch.object(monitor, '_job_target_map', return_value=({}, u'')), \
             patch.object(monitor, '_model_name', return_value=u'主机'):
            inventory = monitor._build_inventory()
        self.assertEqual(inventory['tasks'][0]['metrics'], [])
        self.assertIn(u'jobList 非空的 0 条', dict(inventory['notes'])[u'指标与任务的绑定'])
        self.assertTrue(any(u'指标元数据有 4 条，但没有一条绑定到本次的任务清单' in m for m in self.logs.at_level('WARNING')))

    # ---- 汇总输出与诊断页 ----
    def test_source_summary_and_notice(self):
        inventory, _jobs = build_inventory()
        summary = monitor._source_summary(inventory)
        self.assertEqual(summary, u'数据源：采集任务=4，前端任务列表=1，指标元数据=4，告警规则=2，采集对象明细=3，采集状态=3；'
                                  u'读取失败 0 项，返回 0 条 0 项')
        self.assertEqual(monitor._result_notice(inventory), u'')
        inventory['sources'][1].update(result=u'失败', error=u'HTTP 502', count=None)
        inventory['sources'][2].update(result=u'为空', count=0)
        self.assertEqual(monitor._source_summary(inventory),
                         u'数据源：采集任务=4，前端任务列表=失败，指标元数据=0，告警规则=2，采集对象明细=3，采集状态=3；'
                         u'读取失败 1 项，返回 0 条 1 项。请看 Excel 的「排查诊断」页；把 log_level 设为 DEBUG 重跑可看到每次接口调用的明细')
        notice = monitor._result_notice(inventory)
        self.assertIn(u'有 1 个数据源读取失败、1 个返回 0 条', notice)
        self.assertIn(u'失败：前端任务列表；为空：指标元数据', notice)
        self.assertEqual(monitor._source_summary({}), u'数据源：无记录；读取失败 0 项，返回 0 条 0 项')

    def test_diagnosis_sheet_layout(self):
        inventory, _jobs = build_inventory()                                  # 构造过程会清空并重置调用记录
        monitor._record_call('POST', '10.0.0.9:8079', '/v3/object/_COLLECTOR_JOB/instance/_search', 200, 0, 900, 0.2, u'',
                             u'data{list[4][{instanceId,jobName}], total}')
        inventory['sources'][1].update(                                   # 模拟一次真实失败留下的记录
            result=u'失败', count=None, error=u'RuntimeError: HTTP 502 GET 10.0.0.9:12000/api/v1/list-resource-monitor-job',
            interfaces=[u'GET /api/v1/list-resource-monitor-job'], targets=[u'10.0.0.9:12000'], states=u'HTTP 502',
            hint=u'…常见原因：这个环境的服务地址或端口与默认值不同…')
        inventory['sources'][2].update(result=u'为空', count=0)
        inventory['calls'] = list(monitor._CALLS)
        sheet = monitor._inventory_sheets(inventory)[7]
        self.assertEqual(sheet['title'], u'排查诊断')
        self.assertEqual(sheet['header'], [u'类别', u'项目', u'结果', u'条数', u'耗时(秒)', u'接口', u'目标地址', u'HTTP状态', u'错误原文或返回结构', u'影响范围与排查提示'])
        for row in sheet['rows']:
            self.assertEqual(len(row), 10)
        order = []
        for row in sheet['rows']:
            if not order or order[-1] != row[0]:
                order.append(row[0])
        self.assertEqual(order, [u'结论', u'环境', u'数据源', u'合并统计', u'接口调用'])
        by_item = dict([(row[1], row) for row in sheet['rows'][:4]])
        self.assertEqual(by_item[u'读取失败的数据源'][2], u'前端任务列表')
        self.assertEqual(by_item[u'返回 0 条的数据源'][2], u'指标元数据')
        self.assertEqual(by_item[u'任务清单'][2], u'4 个任务')
        failed_row = [row for row in sheet['rows'] if row[0] == u'数据源' and row[2] == u'失败'][0]
        self.assertEqual((failed_row[5], failed_row[6], failed_row[7]), (u'GET /api/v1/list-resource-monitor-job', u'10.0.0.9:12000', u'HTTP 502'))
        self.assertEqual(failed_row[8], u'RuntimeError: HTTP 502 GET 10.0.0.9:12000/api/v1/list-resource-monitor-job')
        self.assertTrue(failed_row[9].startswith(u'影响：「套件」「指标集」「前端可见」各列'))
        self.assertIn(u'\n排查：', failed_row[9])
        self.assertIn(u'常见原因', failed_row[9])
        call_row = [row for row in sheet['rows'] if row[0] == u'接口调用'][0]
        self.assertEqual((call_row[1], call_row[2], call_row[6], call_row[7], call_row[8]),
                         (u'POST /v3/object/_COLLECTOR_JOB/instance/_search', u'成功', u'10.0.0.9:8079', u'HTTP 200', u'data{list[4][{instanceId,jobName}], total}'))
        result_cells = [row[2] for row in sheet['rows']]
        self.assertEqual(sheet['marks'][result_cells.index(u'前端任务列表')], {2: 'bad'})
        self.assertEqual(sheet['marks'][result_cells.index(u'指标元数据')], {2: 'warn'})
        self.assertTrue(sheet['wrap'])

    def test_diagnosis_sheet_tolerates_inventory_without_diagnostics(self):
        sheet = monitor._diagnosis_sheet({'tasks': []})
        self.assertEqual([row[0] for row in sheet['rows']], [u'结论'] * 4)
        self.assertEqual(sheet['rows'][0][2], u'无')
        self.assertEqual(sheet['rows'][2][2], u'0 个任务')

    @unittest.skipIf(openpyxl is None, '未安装 openpyxl，跳过读回校验')
    def test_openpyxl_reads_back_the_diagnosis_sheet(self):
        directory = new_scratch_dir(self)
        path = os.path.join(directory, 'report.xlsx')
        monitor._write_xlsx(path, monitor._inventory_sheets(build_inventory()[0]))
        book = openpyxl.load_workbook(path)
        self.assertEqual(book.sheetnames[-2:], [u'排查诊断', u'口径与说明'])
        sheet = book[u'排查诊断']
        self.assertEqual([cell.value for cell in sheet[1]], [u'类别', u'项目', u'结果', u'条数', u'耗时(秒)', u'接口', u'目标地址', u'HTTP状态', u'错误原文或返回结构', u'影响范围与排查提示'])
        rows = [[cell.value for cell in row] for row in sheet.iter_rows(min_row=2)]
        self.assertEqual(rows[0][:3], [u'结论', u'读取失败的数据源', u'无'])
        environment = dict([(row[1], row[2]) for row in rows if row[0] == u'环境'])
        self.assertTrue(environment[u'组织（org）'].startswith(u'1888（来源：'))
        self.assertTrue(environment[u'服务地址：CMDB（采集任务、告警规则）'].startswith(u'http://10.0.0.9:8079'))
        self.assertTrue(any(row[0] == u'环境' and row[1] == u'agent 配置文件' and u'已读到' in row[2] for row in rows))
        source = [row for row in rows if row[0] == u'数据源'][0]
        self.assertEqual((source[2], source[3]), (u'成功', u'4'))
        self.assertTrue(source[9].startswith(u'影响：'))                        # 读到数据的数据源只写影响范围，不带排查提示
        self.assertNotIn(u'\n', source[9])

    def test_main_puts_the_notice_first_and_logs_it(self):
        outputs = []
        broken = build_inventory()[0]
        broken['sources'][0].update(result=u'失败', error=u'HTTP 503', count=None)
        with patch.object(monitor, '_input', side_effect=lambda name, default=None: {u'report_mode': u'仅任务盘点Excel'}.get(name, default)), \
             patch.object(monitor, '_build_inventory', return_value=broken), \
             patch.object(monitor, '_output_path', return_value='memory.xlsx'), \
             patch.object(monitor, '_write_xlsx', side_effect=lambda path, sheets: path), \
             patch.object(monitor, '_emit', side_effect=lambda values: outputs.extend([item for item in values if item[1]])):
            self.assertEqual(monitor.main(), 0)
        summary = [value for key, value in outputs if key == 'summary'][0]
        self.assertTrue(summary.startswith(u'注意：有 1 个数据源读取失败'), summary[:60])
        self.assertIn(u'失败：采集任务；为空：无', summary)
        self.assertIn(u'数据源：采集任务=失败，前端任务列表=1', summary)
        self.assertTrue(any(m.startswith(u'[盘点结果] 注意：') for m in self.logs.at_level('WARNING')))


class MainTests(unittest.TestCase):
    """入口分流：报告范围决定产出什么。"""

    def test_tasks_mode_writes_only_xlsx(self):
        outputs = []
        with patch.object(monitor, '_input', side_effect=lambda name, default=None: {'report_mode': u'仅任务盘点Excel'}.get(name, default)), \
             patch.object(monitor, '_selected_models') as selected, \
             patch.object(monitor, '_build_inventory', return_value=build_inventory()[0]) as inventory, \
             patch.object(monitor, '_instance_rows') as rows, patch.object(monitor, '_write_csv') as write_csv, \
             patch.object(monitor, '_output_path', return_value='memory.xlsx'), \
             patch.object(monitor, '_write_xlsx', side_effect=lambda path, sheets: path), \
             patch.object(monitor, '_emit', side_effect=lambda values: outputs.extend([item for item in values if item[1]])):
            self.assertEqual(monitor.main(), 0)
        selected.assert_not_called()
        rows.assert_not_called()
        write_csv.assert_not_called()
        self.assertIsNone(inventory.call_args.args[0])
        self.assertFalse(inventory.call_args.args[1])                  # 入库核查默认关闭
        self.assertEqual([key for key, _value in outputs], ['xlsx_path', 'summary'])
        self.assertIn('memory.xlsx', outputs[1][1])
        self.assertIn('读取失败=0项', outputs[1][1])

    def test_all_mode_writes_both(self):
        outputs = []
        with patch.object(monitor, '_input', side_effect=lambda name, default=None: default), \
             patch.object(monitor, '_build_inventory', return_value=build_inventory()[0]), \
             patch.object(monitor, '_instance_groups', return_value=[('HOST', u'主机', [{'instanceId': 'i1'}])]), \
             patch.object(monitor, '_model_jobs', return_value=[]), \
             patch.object(monitor, '_write_csv', return_value='memory.csv'), \
             patch.object(monitor, '_output_path', return_value='memory.xlsx'), \
             patch.object(monitor, '_write_xlsx', side_effect=lambda path, sheets: path), \
             patch.object(monitor, '_base_url', return_value='http://example.invalid'), \
             patch.object(monitor, '_emit', side_effect=lambda values: outputs.extend([item for item in values if item[1]])):
            monitor.main()
        self.assertEqual([key for key, _value in outputs], ['xlsx_path', 'csv_path', 'summary'])
        self.assertIn(u'CSV=memory.csv', outputs[2][1])
        self.assertIn(u'模型=3，实例=1，监控任务=0', outputs[2][1])      # 没选模型：模型列表来自盘点（3 个），行数来自分组

    def test_instances_mode_with_models_keeps_legacy_behaviour(self):
        outputs = []
        instances = [{'instanceId': 'present', 'zabbix_memo': '备注'}, {'instanceId': 'absent'}]
        with patch.object(monitor, '_input', side_effect=lambda name, default=None: {'report_mode': u'仅实例状态CSV', 'cmdb_models': 'HOST'}.get(name, default)), \
             patch.object(monitor, '_selected_models', return_value=[('HOST', u'主机')]), \
             patch.object(monitor, '_build_inventory') as inventory, \
             patch.object(monitor, '_instance_groups', return_value=[('HOST', u'主机', instances)]) as groups, \
             patch.object(monitor, '_model_jobs', return_value=[]), \
             patch.object(monitor, '_write_csv', side_effect=lambda rows: 'memory.csv'), \
             patch.object(monitor, '_write_xlsx') as write_xlsx, \
             patch.object(monitor, '_base_url', return_value='http://example.invalid'), \
             patch.object(monitor, '_emit', side_effect=lambda values: outputs.extend([item for item in values if item[1]])):
            self.assertEqual(monitor.main(), 0)
        inventory.assert_not_called()                                  # 选了模型又只要 CSV：不触碰盘点
        write_xlsx.assert_not_called()
        self.assertEqual(groups.call_args.args[0], [('HOST', u'主机')])
        self.assertEqual([key for key, _value in outputs], ['csv_path', 'summary'])
        self.assertEqual(outputs[1][1], u'模型=1，实例=2，监控任务=0，已监控=0，失败/部分=0，跳过=0，CSV=memory.csv')

    def test_instances_mode_without_models_derives_models_from_inventory(self):
        with patch.object(monitor, '_input', side_effect=lambda name, default=None: {'report_mode': u'仅实例状态CSV'}.get(name, default)), \
             patch.object(monitor, '_build_inventory', return_value=build_inventory()[0]) as inventory, \
             patch.object(monitor, '_instance_groups', return_value=[]) as groups, \
             patch.object(monitor, '_write_csv', return_value='memory.csv'), \
             patch.object(monitor, '_write_xlsx') as write_xlsx, \
             patch.object(monitor, '_emit'):
            monitor.main()
        self.assertFalse(inventory.call_args.args[1])
        self.assertEqual([model[0] for model in groups.call_args.args[0]], ['HOST', 'MYSQL@ONEMODEL', 'PHYSICAL_SERVER@ONEMODEL'])
        write_xlsx.assert_not_called()

    def test_emit_uses_platform_sdk_when_present(self):
        with patch.dict(monitor.__dict__, {'PutStr': lambda *args: None}), \
             patch.object(monitor, 'put_str') as put:
            monitor._emit([('summary', u's'), ('xlsx_path', u'')])
        self.assertEqual([call.args[0] for call in put.call_args_list], ['summary'])    # 空值不回吐

    def test_emit_prints_json_without_platform_sdk(self):
        stream = io.StringIO()
        with patch('sys.stdout', stream), patch.object(monitor, 'put_str') as put:
            monitor._emit([('summary', u'执行成功'), ('csv_path', u'/tmp/a.csv'), ('xlsx_path', u'')])
        put.assert_not_called()
        self.assertEqual(json.loads(stream.getvalue()), {'summary': u'执行成功', 'csv_path': u'/tmp/a.csv'})

    def test_output_dirs_order(self):
        with patch.object(monitor, '_input', side_effect=lambda name, default=None: '/data' if name == 'output_dir' else default):
            self.assertEqual(monitor._output_dirs()[0], '/data')
        with patch.object(monitor, '_input', side_effect=lambda name, default=None: default):
            dirs = monitor._output_dirs()
        self.assertEqual(dirs[0], u'/tmp')
        self.assertEqual(dirs[1], os.getcwd())

    def test_output_dir_fallback(self):
        base = new_scratch_dir(self)
        blocked = os.path.join(base, 'blocked')
        os.mkdir(blocked)
        os.chmod(blocked, 0o500)
        self.addCleanup(os.chmod, blocked, 0o700)
        with patch.object(monitor, '_output_dirs', return_value=[blocked, base, 'not-a-dir']):
            path = monitor._output_path('xlsx')
            self.assertEqual(os.path.dirname(path), base)          # 第一个目录不可写 → 回退到下一个
            os.remove(path)
        with patch.object(monitor, '_output_dirs', return_value=[blocked, 'not-a-dir']):
            with self.assertRaises(RuntimeError):
                monitor._output_path('xlsx')                          # 全部不可写：明确报错，并说明每个目录的原因

    def test_bad_report_mode_raises_value_error(self):
        with patch.object(monitor, '_input', side_effect=lambda name, default=None: u'不认识' if name == 'report_mode' else default):
            with self.assertRaises(ValueError):
                monitor.main()


class AgentShapeTests(unittest.TestCase):
    """模拟 agent 形态：平台把输入注入脚本全局变量、注入 PutStr，再执行脚本正文。"""

    CONF = ('base:\n  client_id: "1888"\ncommand:\n  server_groups:\n'
            '    - hosts:\n        - ip: 10.0.0.9,10.0.0.10\n')

    def load(self, injected):
        """按平台的方式执行脚本正文（不跑 main），返回脚本的全局命名空间。"""
        namespace = {'__name__': 'agent_simulated', 'PutStr': lambda *args: None, 'PutRow': lambda *args: None}
        namespace.update(injected)
        exec(compile(SOURCE.read_text(encoding='utf-8'), str(SOURCE), 'exec'), namespace)
        return namespace

    def capture_debug_logs(self, namespace):
        """把脚本的日志级别临时调到 DEBUG 并捕获输出；返回 (日志列表, 恢复函数)。"""
        logger = namespace['LOGGER']
        previous = logger.level
        logger.setLevel(logging.DEBUG)
        logs = []
        handler = ListHandler(logs)
        logger.addHandler(handler)

        def restore():
            logger.removeHandler(handler)
            logger.setLevel(previous)
        return logs, restore

    def test_missing_conf_is_logged_once(self):
        """每次请求都会取服务地址；没有 agent 配置时失败原因只记一次，DEBUG 日志不被刷屏。"""
        namespace = self.load({})
        namespace['_AGENT_CONFIG_FAILURE_LOGGED'] = False
        logs, restore = self.capture_debug_logs(namespace)
        try:
            with patch('builtins.open', side_effect=IOError('no such file')):
                for _index in range(5):
                    namespace['_agent_config_host_org']()
        finally:
            restore()
        failures = [message for message in logs if '_agent_config_host_org' in message]
        self.assertEqual(len(failures), 1, logs)
        self.assertIn('不再重复记录', failures[0])

    def test_http_debug_log_has_no_response_body(self):
        """DEBUG 下每次接口调用留一行方法/路径/状态/字节数，不含响应正文。"""
        namespace = self.load({})
        logs, restore = self.capture_debug_logs(namespace)
        body = b'{"code":0,"data":{"secret":"do-not-log"}}'
        response = type('Response', (object,), {'status': 200, 'read': lambda self: body})()
        connection = type('Connection', (object,), {'request': lambda *args: None, 'getresponse': lambda self: response,
                                                    'close': lambda self: None})()
        original = namespace['_http_client']
        namespace['_http_client'] = type('Client', (object,), {'HTTPConnection': staticmethod(lambda *a, **k: connection)})
        try:
            namespace['_http']('GET', 'example.invalid', 8125, '/v1/x', query={'page': 1}, headers={'org': '1'}, timeout=5)
        finally:
            namespace['_http_client'] = original
            restore()
        self.assertEqual([message for message in logs if message.startswith('[_http]')],
                         ['[_http] GET example.invalid:8125/v1/x?page=1 -> HTTP 200, %d bytes, 0.00s, code=0, data{secret}' % len(body)])
        self.assertNotIn('do-not-log', ' '.join(logs))

    def test_platform_injected_inputs_and_headers(self):
        namespace = self.load({'cmdb_models': ['HOST'], 'EASYOPS_ORG': '1888', 'EASYOPS_USER': 'easyops'})
        self.assertEqual(namespace['_ids'](namespace['_input']('cmdb_models')), ['HOST'])
        self.assertEqual(namespace['_headers'](), {'Content-Type': 'application/json', 'org': '1888', 'user': 'easyops',
                                                   'Host': 'admin.easyops.local'})

    def test_missing_org_raises_instead_of_guessing(self):
        namespace = self.load({})
        namespace['_AGENT_CONFIG_CACHE'] = None
        with patch.object(namespace['os'], 'environ', {key: value for key, value in os.environ.items() if key != 'EASYOPS_ORG'}):
            with self.assertRaises(RuntimeError):
                namespace['_headers']()                                  # 缺 org 必须报错，不猜默认值

    def test_agent_conf_without_yaml_library(self):
        """agent 上没有 PyYAML 时按最小规则解析：server_groups / hosts 是 YAML 列表，行首带「- 」。"""
        namespace = self.load({'EASYOPS_ORG': '9999'})
        namespace['yaml'] = None
        with patch('builtins.open', return_value=io.StringIO(self.CONF)):
            self.assertEqual(namespace['_agent_config_host_org'](), ('10.0.0.9', '1888'))     # 多个 IP 取第一个
        # 命中缓存后不再读文件；各服务地址都从 conf 的主机推导
        with patch('builtins.open', side_effect=AssertionError('不应再读配置文件')):
            self.assertEqual(namespace['_status_backend'](), 'http://10.0.0.9:8125')
            self.assertEqual(namespace['_monitor_backend'](), 'http://10.0.0.9:12000')
            self.assertEqual(namespace['_data_exchange_backend'](), 'http://10.0.0.9:8152')

    def test_agent_conf_with_yaml_library(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest('当前解释器没有 PyYAML，跳过 yaml 解析路径')
        namespace = self.load({'EASYOPS_ORG': '9999'})
        with patch('builtins.open', return_value=io.StringIO(self.CONF)):
            self.assertEqual(namespace['_agent_config_host_org'](), ('10.0.0.9', '1888'))

    def test_missing_conf_falls_back_to_env_then_fails_loudly(self):
        """没有 agent 配置时回退 EASYOPS_* 变量；两者都没有就明确报错，不连 127.0.0.1。"""
        injected = {'EASYOPS_COLLECTOR_SERVICE_LEGACY_URL': 'http://env-host:8125',
                    'EASYOPS_COLLECTOR_SERVICE_BACKEND_URL': 'http://env-host:12000',
                    'EASYOPS_DATA_EXCHANGE_BACKEND_URL': 'http://env-host:8152'}
        namespace = self.load(injected)
        with patch('builtins.open', side_effect=IOError('no such file')):
            self.assertEqual(namespace['_status_backend'](), 'http://env-host:8125')
            self.assertEqual(namespace['_monitor_backend'](), 'http://env-host:12000')
        self.assertEqual(namespace['_data_exchange_backend'](), 'http://env-host:8152')
        empty = self.load({})
        with patch('builtins.open', side_effect=IOError('no such file')):
            with self.assertRaises(RuntimeError):
                empty['_status_backend']()

    def test_output_goes_through_put_str_when_sdk_present(self):
        seen = []
        namespace = self.load({'PutStr': lambda key, value: seen.append((key, value))})
        namespace['_emit']([('summary', u'完成'), ('xlsx_path', u'')])
        self.assertEqual([key for key, _value in seen], ['summary'])


if __name__ == '__main__':
    unittest.main()
