# -*- coding: utf-8 -*-
u"""消息订阅通知工具的 Python 2 冒烟（必须在 Python 2 解释器下运行）。

按平台的注入形态拼脚本头（入参变量以三引号字符串的形式放在源码之前）再执行，用假的接口层把
预览 / 发送 / 发送结果异常 / 通知人无效 / 连不上通知服务 各跑一遍，再跑命令行入口；
检查 py2 下容易出问题的地方：入参是字节串时中文、引号、反斜杠能原样解析，PutStr 收到的是 utf-8 bytes，
请求体是 utf-8 bytes，中文日志不报编码错误，失败日志带函数标记与 traceback。
离线：不连接任何环境。日常回归用 scripts/tools/tests/test_event_notify.py（Python 3）；
本脚本在改动了文本处理、日志或 HTTP 层之后跑一次。

用法（用真实的 Python 2 解释器；agent 是 CPython 2.7，本机可用 PyPy 2.7 代替）:
    pypy development/tests/tools/py2_smoke_event_notify.py [工具源码路径]

退出码: 0=全部通过；1=有用例失败。
"""
from __future__ import print_function
import json, os, subprocess, sys
sys.dont_write_bytecode = True
assert sys.version_info[0] == 2, sys.version
HERE = os.path.dirname(os.path.abspath(__file__))
# tests/tools → tests → development → easyops
DEFAULT_SRC = os.path.normpath(os.path.join(HERE, '..', '..', '..', 'hub', 'scripts', u'EasyOps开发脚本合集', 'tools', 'event_notify.py'))
SRC = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SRC
SRC_BYTES = SRC.encode('utf-8') if isinstance(SRC, unicode) else SRC     # py2：路径含中文，打开文件与传给子进程都要用字节
SRC_TEXT = SRC_BYTES.decode('utf-8')
say = lambda text: print(text.encode('utf-8'))
BS = chr(92)
ENV = {'PATH': os.environ.get('PATH', ''), 'EASYOPS_ORG': '1888', 'EASYOPS_USER': 'easyops',
       'EASYOPS_MSGSENDER_BACKEND_URL': 'http://notify.test:8095', 'EASYOPS_CMDB_BACKEND_URL': 'http://cmdb.test:8079'}
os.environ.clear(); os.environ.update(ENV)
EMITTED = []

TRICKY = u'a\'b"c' + BS + u'd' + BS + BS + u'e中"""文' + BS + u'u4e2d'     # 单引号、双引号、反斜杠、三连双引号、中文、字面的 \u
DIFF = {u'description': {u'new': u'aasd', u'old': u'a'},
        u'note': {u'new': TRICKY, u'old': u''},
        u'osPassword': {u'new': u'new-pass', u'old': u'old-pass'}}
SAMPLE = {
    u'topic': u'event_v2.instance.modify.GENERAL_CERTIFICATE@ONEMODEL',
    u'data': {
        u'event_id': u'b7eabc1f42da3de10604075a0b47df2fff5c0d48',
        u'memo': u'编辑了"cmdb.easyops.local"：描述信息',
        u'target_id': u'662ce1ca7ae27',
        u'ext_info': {u'object_name': u'通用证书', u'_pre_ts': 1797497102, u'object_version': 1, u'diff_data': DIFF,
                      u'_ts': 1797497805, u'_version': 9, u'object_id': u'GENERAL_CERTIFICATE@ONEMODEL',
                      u'instance_id': u'662ce1ca7ae27', u'MaxDiffStructsSize': 20000,
                      u'_change_fields': [u'description', u'note', u'osPassword'],
                      u'instance_name': u'cmdb.easyops.local'},
        u'target_category': u'GENERAL_CERTIFICATE@ONEMODEL', u'target_name': u'通用证书-cmdb.easyops.local',
        u'operator': u'easyops', u'event': u'event_v2.instance.modify.GENERAL_CERTIFICATE@ONEMODEL'},
    u'opentracing': {}, u'seq': 0, u'system': u'cmdb'}
MSGINFO = repr(SAMPLE)                     # Python 2 的 repr 就是订阅传来的事件原文写法（u'' 前缀 + \uXXXX）


def add_slashes(text):
    """平台注入脚本头前的转义（tool_service utils.AddSlashes）：\\ " ' 前加反斜杠。"""
    return text.replace(BS, BS + BS).replace('"', BS + '"').replace("'", BS + "'")


class FakeApi(object):
    u"""按真实接口语义构造的假接口：通知方式列表、用户核对、模型属性、发送。"""
    def __init__(self, send=None, fail=None):
        self.send = send or (lambda body: {u'easyops_site_message': [u'wwh']})
        self.fail = fail or {}
        self.calls = []
        self.sent = []

    def __call__(self, method, base, path, body=None, timeout=30):
        tool['_headers'](body is not None)
        self.calls.append(path)
        if path in self.fail:
            raise self.fail[path]
        if path == tool['METHOD_PATH']:
            return {u'code': 0, u'data': [{u'inform_type': u'easyops_site_message'}, {u'inform_type': u'ctp_message'}]}
        if path == tool['USER_SEARCH_PATH']:
            wanted = body[u'query'][u'name'][u'$in']
            rows = [{u'instanceId': u'x', u'name': n, u'state': u'valid'} for n in wanted if n in (u'wwh', u'easyops')]
            return {u'code': 0, u'data': {u'list': rows, u'total': len(rows)}}
        if path == tool['MODEL_DETAIL_PATH'] % u'GENERAL_CERTIFICATE@ONEMODEL':
            return {u'code': 0, u'data': {u'attrList': [{u'id': u'description', u'name': u'描述信息'},
                                                         {u'id': u'note', u'name': u'备注'}]}}
        if path == tool['SEND_PATH']:
            self.sent.append(body)
            return {u'code': 0, u'msg': u'create success', u'data': self.send(body)}
        raise AssertionError(path)


def load(msginfo, **inputs):
    u"""按平台注入的形态执行：脚本头 = 编码声明 + 入参变量，后面是源码。返回命名空间。"""
    values = {u'msginfo': msginfo, u'notify_method': u'easyops_site_message', u'receivers': u'wwh'}
    values.update(inputs)
    lines = [u'# -*- coding: utf-8 -*-']
    for name in (u'msginfo', u'notify_method', u'receivers', u'action', u'max_chars', u'mask_sensitive'):
        if name in values:
            lines.append(u'%s="""%s"""' % (name, add_slashes(values[name])))
    header = u'\n'.join(lines) + u'\n'
    namespace = {u'__name__': u'tool_under_test', u'PutStr': lambda k, v: EMITTED.append((k, v))}
    source = header + open(SRC_BYTES).read().decode('utf-8')
    exec(compile(source.encode('utf-8'), 'event_notify.py', 'exec'), namespace)   # py2：带 coding 声明的源码要按字节编译
    return namespace


def run(api, msginfo=MSGINFO, **inputs):
    u"""跑 main。返回 (退出码, {输出名: 输出值}, 用的假接口)。"""
    global tool
    del EMITTED[:]
    tool = load(msginfo, **inputs)
    tool['_http'] = api
    tool['AGENT_CONFIG_CACHE'] = (u'', u'')
    try:
        code = tool['main']()
    except tool['GuardError'] as error:
        code = tool['_abort'](error)
    return code, dict(EMITTED), api


def decoded(out):
    return dict([(key, value.decode('utf-8') if isinstance(value, str) else value) for key, value in out.items()])


# 1) 预览：不发送；入参是 py2 字节串，中文 / 引号 / 反斜杠原样解析
api = FakeApi()
code, out, _api = run(api, action=u'预览')
assert code == 0, (code, out)
assert tool['SEND_PATH'] not in api.calls and len(api.calls) == 3, api.calls
assert isinstance(tool['msginfo'], str) and tool['msginfo'].decode('utf-8') == MSGINFO       # 平台注入的是字节串
for key in (u'summary', u'report', u'notice'):
    assert isinstance(out[key], str), (key, type(out[key]))                                 # PutStr 收到 utf-8 bytes
text = decoded(out)
assert text[u'summary'].startswith(u'结果=预览（未发送）；事件=CMDB 实例编辑 通用证书/cmdb.easyops.local；'
                                   u'通知方式=easyops_site_message；通知人=wwh'), text[u'summary']
expected_note = u'  · 备注（note）："" → ' + unicode(json.dumps(TRICKY, ensure_ascii=False))    # 新旧值完整、不截断、不加省略号
for needle in (u'【CMDB实例编辑】cmdb.easyops.local（通用证书）', u'  · 描述信息（description）："a" → "aasd"',
               expected_note, u'  · osPassword：****** → ******',
               u'摘要：编辑了"cmdb.easyops.local"：描述信息'):
    assert needle in text[u'notice'], needle
assert u'new-pass' not in text[u'report'] and u'new-pass' not in text[u'notice']
say(u'py2 预览 OK：核对请求 %d 次，没有发送；输出都是 utf-8 bytes' % len(api.calls))

# 2) 发送：请求体与接收人的类型、编码
api = FakeApi()
code, out, _api = run(api)
assert code == 0 and len(api.sent) == 1, (code, api.calls)
body = api.sent[0]
raw = tool['_json_bytes'](body)
assert isinstance(raw, str) and u'【CMDB实例编辑】'.encode('utf-8') in raw                 # 请求体是 utf-8 bytes
assert body[u'data'][u'receivers'] == [{u'user': u'wwh', u'method': u'easyops_site_message'}]
assert body[u'data'][u'msg_data'][u'subject'] == u'【CMDB实例编辑】cmdb.easyops.local（通用证书）'
headers = tool['_headers'](True)
assert headers == {'Host': 'admin.easyops.local', 'org': '1888', 'user': 'easyops', 'Content-Type': 'application/json'}, headers
text = decoded(out)
assert text[u'summary'].startswith(u'结果=已发送；') and u'成功=1 失败=0' in text[u'summary'], text[u'summary']
assert u'easyops_site_message：成功（接口返回：["wwh"]）' in text[u'report']
say(u'py2 发送 OK：请求体 utf-8，主题与正文类型正确')

# 3) 发送结果异常：退出码 1，原因进报告
api = FakeApi(send=lambda body: {u'easyops_site_message': u'error'})
code, out, _api = run(api)
text = decoded(out)
assert code == 1 and u'通知方式自己的发送脚本报错（接口返回 error）' in text[u'report'], (code, text[u'summary'])
assert text[u'summary'].startswith(u'结果=发送失败（1 种通知方式全部失败，无效通知人 0 个）；'), text[u'summary']
api = FakeApi(send=lambda body: {})
code, out, _api = run(api, receivers=u'nope,alsonope')
assert code == 2 and api.sent == [], code                                                   # 通知人全部无效：不发
assert decoded(out)[u'summary'].startswith(u'未执行：通知人全部无效：nope、alsonope'), decoded(out)[u'summary']
say(u'py2 发送异常与无效通知人 OK')

# 4) 连不上通知服务：退出码 2，日志带函数标记与 traceback、中文不报编码错误
def flaky(method, base, path, body=None, timeout=30):
    raise tool['ApiError'](u'GET notify.test:8095/api/v1/message_sender/method 连接或读取失败：Connection refused')


code, out, _api = run(flaky)
assert code == 2 and decoded(out)[u'summary'].startswith(u'未执行：无法连接通知服务或请求被拒绝'), (code, decoded(out)[u'summary'])
say(u'py2 连不上通知服务 OK')


def cli(args):
    p = subprocess.Popen([sys.executable, '-B', SRC_BYTES] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV)
    return p.wait(), p.stdout.read(), p.stderr.read()


event_file = os.path.join(HERE, 'py2_smoke_event.txt')
with open(event_file, 'wb') as f:
    f.write(MSGINFO.encode('ascii'))
try:
    rc, out, err = cli([u'-h']); assert rc == 0 and u'退出码'.encode('utf-8') in out, (rc, err[-300:])
    rc, out, err = cli([u'--version']); assert (rc, out.strip()) == (0, u'消息订阅通知 1.0.0'.encode('utf-8')), (rc, out)
    base = [u'--msginfo-file', event_file.decode('utf-8'), u'--notify-method', u'easyops_site_message', u'--receivers', u'wwh']
    rc, out, err = cli(base + [u'--action', u'预览', u'--base-url', u'http://127.0.0.1:1', u'--cmdb-url', u'http://127.0.0.1:1',
                               u'--log-level', u'DEBUG'])
    err_text = err.decode('utf-8', 'replace')
    out_text = out.decode('utf-8', 'replace')
    assert rc == 2 and u'未执行：无法连接通知服务或请求被拒绝'.encode('utf-8') in out, (rc, out_text[-300:], err_text[-300:])
    assert '--- Logging error ---' not in err_text and 'UnicodeEncodeError' not in err_text, err[-600:]   # 中文日志不报编码错误
    assert u'[_check_methods]'.encode('utf-8') in err and 'Traceback (most recent call last)' in err_text   # 函数标记 + traceback
    assert u'[_http] -> GET 127.0.0.1:1'.encode('utf-8') in err                                   # DEBUG 输出每次请求
    rc, out, err = cli(base)
    assert rc == 2 and u'未执行：无法连接通知服务或请求被拒绝'.encode('utf-8') in out, (rc, out[-300:])
    say(u'py2 命令行入口 OK：-h / --version / 连接失败（exit 2）/ DEBUG 日志')
finally:
    if os.path.exists(event_file):
        os.remove(event_file)
say(u'PY2 SMOKE OK  %s' % sys.version.replace('\n', ' '))
