# -*- coding: utf-8 -*-
u"""批量关闭告警工具的 Python 2 冒烟（必须在 Python 2 解释器下运行）。

用假的接口层把预览 / 执行 / 试运行 / 安全约束各跑一遍，再跑命令行入口；检查 py2 下容易出问题的地方：
PutStr 收到的是 utf-8 bytes、中文日志不报编码错误、失败日志带函数标记与 traceback。
离线：不连接任何环境。日常回归用 scripts/tools/tests/test_batch_close_alerts.py（Python 3）；
本脚本在改动了文本处理、日志或 HTTP 层之后跑一次。

用法（用真实的 Python 2 解释器；agent 是 CPython 2.7.18，本机可用 PyPy 2.7 代替）:
    pypy development/tests/tools/py2_smoke_batch_close_alerts.py [工具源码路径]

退出码: 0=全部通过；1=有用例失败。
"""
from __future__ import print_function
import os, subprocess, sys
sys.dont_write_bytecode = True
assert sys.version_info[0] == 2, sys.version
HERE = os.path.dirname(os.path.abspath(__file__))
# tests/tools → tests → development → easyops
DEFAULT_SRC = os.path.normpath(os.path.join(HERE, '..', '..', '..', 'hub', 'scripts', u'EasyOps开发脚本合集', 'tools', 'batch_close_alerts.py'))
SRC = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SRC
SRC_BYTES = SRC.encode('utf-8') if isinstance(SRC, unicode) else SRC     # py2：路径含中文，打开文件与传给子进程都要用字节
say = lambda text: print(text.encode('utf-8'))
ENV = {'PATH': os.environ.get('PATH', ''), 'EASYOPS_ORG': '1888', 'EASYOPS_USER': 'easyops',
       'EASYOPS_ALERT_SERVICE_BACKEND_URL': 'http://alert.test:8131', 'EASYOPS_CMDB_BACKEND_URL': 'http://cmdb.test:8079'}
os.environ.clear(); os.environ.update(ENV)
ns = {'__name__': 'tool_under_test', 'PutStr': lambda k, v: EMITTED.append((k, v))}
EMITTED = []
exec(compile(open(SRC_BYTES).read(), 'batch_close_alerts.py', 'exec'), ns)     # py2：带 coding 声明的源码要按字节编译
tool = ns
E1, E2, E3 = '6adcfab56d5f26067888584e', '6adf9db56d5f260678885857', '6adf9db56d5f260678885860'

def row(eid, t, status=u''):
    return {'_id': eid, 'eventId': eid, 'alertId': 'd' * 32, 'source': u'system', 'objectId': u'HOST', 'target': u'192.168.110.24(正常)',
            'metricName': u'system_cpu_total_norm_pct', 'metricDisplayName': u'CPU使用率', 'level': u'critical', 'status': u'sent',
            'operatingStatus': status, 'startTime': t, 'time': t + 100, 'alertCount': 143502,
            'originContent': u'CPU使用率: 23.72%大于10.00%，变化绝对值0.14大于0.12', 'responderShowName': u''}

class FakeApi(object):
    def __init__(self, rows):
        self.rows = dict((r['eventId'], r) for r in rows); self.calls = []; self.sent = []
    def __call__(self, method, base, path, body=None, timeout=30, allow_non_json=False):
        tool['_headers'](); self.calls.append(path)
        if path == tool['SEARCH_PATH']:
            m = [r for r in self.rows.values() if all(str(r.get(k)) in [str(x) for x in (c['$in'] if isinstance(c, dict) else [c])]
                                                       for k, c in (body.get('query') or {}).items())]
            return {u'code': 0, u'data': {u'page': body['page'], u'page_size': body['page_size'], u'total': len(m), u'list': m}}
        if path == tool['RECOVER_PATH']:
            self.sent.append(list(body['ids']))
            for i in body['ids']: self.rows.pop(i, None)
            return {}
        if path.endswith('/CMDB_MODEL@EASYOPS/instance/_search'):
            return {'code': 0, 'data': {'list': [{'instanceId': u'6536dc5d1e0ad', 'objectId': u'HOST', 'objectName': u'主机'}], 'total': 1}}
        raise AssertionError(path)

def run(api, argv):
    del EMITTED[:]; sys.argv = [SRC] + argv; tool['CLI'].update({'dry_run': False, 'base_url': u''})
    tool['_http'] = api; tool['AGENT_CONFIG_CACHE'] = (u'', u'')
    code = tool['main']()
    return code, dict(EMITTED)

api = FakeApi([row(E1, 1781236353), row(E2, 1792996417, u'responded')])
code, out = run(api, [u'alert_model=6536dc5d1e0ad', u'alert_metric=system_cpu_total_norm_pct'])
assert code == 0 and tool['RECOVER_PATH'] not in api.calls, (code, api.calls)
rep = out['report']
assert isinstance(rep, str), type(rep)                       # PutStr 收到的是 utf-8 bytes
for needle in (u'预览', u'主机(HOST)', u'CPU使用率', u'已响应', u'未响应', u'143502', u'[2]', E1, u'命中：2 条'):
    assert needle.encode('utf-8') in rep, needle
assert out['summary'].decode('utf-8') == u'动作=预览；告警来源=system；告警模型=主机(HOST)；告警指标=system_cpu_total_norm_pct；命中=2；未关闭', out['summary']
say(u'py2 预览 OK：%d 字节报告，接口调用 %d 次' % (len(rep), len(api.calls)))

api = FakeApi([row(E1, 1), row(E2, 2), row(E3, 3)])
code, out = run(api, [u'--alert-metric', u'system_cpu_total_norm_pct', u'--action', u'执行', u'--log-level', u'DEBUG'])
assert code == 0 and api.sent == [[E1, E2, E3]], (code, api.sent)
assert out['report'].startswith(u'批量关闭告警 · 执行——全部已关闭（3 条）'.encode('utf-8')), out['report']
say(u'py2 执行 OK：关闭请求 1 次，回查后确认 3 条')

api = FakeApi([row(E1, 1), row(E2, 2)])
code, out = run(api, [u'--alert-metric', u'system_cpu_total_norm_pct', u'--action', u'执行', u'--dry-run'])
assert code == 0 and api.sent == [] and u'试运行'.encode('utf-8') in out['report']
try:
    run(api, [u'--action', u'执行'])
    raise SystemExit(u'安全约束没有生效')
except tool['GuardError'] as error:
    assert u'告警模型'.encode('utf-8') in error.message.encode('utf-8')
say(u'py2 试运行与安全约束 OK')

def cli(args):
    p = subprocess.Popen([sys.executable, '-B', SRC_BYTES] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV)
    return p.wait(), p.stdout.read(), p.stderr.read()
rc, out, err = cli([u'-h']); assert rc == 0 and u'安全约束'.encode('utf-8') in out and u'退出码'.encode('utf-8') in out, (rc, err[-300:])
rc, out, err = cli([u'--version']); assert (rc, out.strip()) == (0, u'批量关闭告警 1.0.1'.encode('utf-8')), (rc, out)
rc, out, err = cli([u'--action', u'执行']); assert rc == 2 and u'没有发出任何关闭请求'.encode('utf-8') in out, (rc, out)
rc, out, err = cli([u'--alert-metric', u'm', u'--base-url', u'http://127.0.0.1:1', u'--action', u'执行'])
assert rc == 2 and u'EASYOPS_ALERT_SERVICE_BACKEND_URL'.encode('utf-8') in out, (rc, out, err[-300:])
err_text = err.decode('utf-8', 'replace')
assert '--- Logging error ---' not in err_text and 'UnicodeEncodeError' not in err_text, err[-400:]   # 日志走 utf-8 流，中文日志不报编码错误
assert u'[_preflight] 告警服务只读检查失败'.encode('utf-8') in err and 'Traceback (most recent call last)' in err_text   # 失败日志带函数标记与完整 traceback
say(u'py2 命令行入口 OK：-h / --version / 安全约束 / 连接失败（exit 2）')
say(u'PY2 SMOKE OK  %s' % sys.version.replace('\n', ' '))
