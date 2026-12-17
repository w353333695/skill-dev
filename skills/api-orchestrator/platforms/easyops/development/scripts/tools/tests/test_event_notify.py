u"""消息订阅通知工具的离线回归。

覆盖：事件内容（msginfo）解析的几种形态与平台注入形态、事件匹配、通知内容（显示名、打码、不截断、上限）、
通知人与通知方式入参、发送前核对（通知方式、通知人、模型属性查不到时降级）、发送结果的四种形态、
部分通知人无效、连不上通知服务、真实 HTTP 请求头与请求体、命令行入口、工具包构建脚本。

全部离线：接口一律用按真实响应形态构造的假数据替换，不连接任何环境；真实 HTTP 用本机回环的临时服务。

运行:
    PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s <本目录> -p 'test_event_notify.py'

被测源码默认取 Hub 成品源码，可用环境变量 EVENT_NOTIFY_SRC 指向其它文件。
"""
import copy
import hashlib
import importlib.util
import json
import logging
import os
import subprocess
import sys
import tarfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.dont_write_bytecode = True          # Hub 目录里不能出现 __pycache__

TESTS_DIR = Path(__file__).resolve().parent
PLATFORMS_DIR = TESTS_DIR.parents[3]     # tests → tools → scripts → development → easyops
HUB_SOURCE = PLATFORMS_DIR / 'hub' / 'scripts' / 'EasyOps开发脚本合集' / 'tools' / 'event_notify.py'
SOURCE = Path(os.environ.get('EVENT_NOTIFY_SRC') or HUB_SOURCE)
BUILDER = PLATFORMS_DIR / 'development' / 'scripts' / 'tools' / 'build_event_notify_tool.py'
SCRATCH_ROOT = Path(os.environ.get('EVENT_NOTIFY_SCRATCH') or
                    (PLATFORMS_DIR.parents[3] / 'tmp' / 'event-notify-tests'))
ENV = {'EASYOPS_ORG': '1888', 'EASYOPS_USER': 'easyops',
       'EASYOPS_MSGSENDER_BACKEND_URL': 'http://notify.test:8095',
       'EASYOPS_CMDB_BACKEND_URL': 'http://cmdb.test:8079'}

BS, NL, DQ, SQ = chr(92), chr(10), chr(34), chr(39)      # 反斜杠、换行、双引号、单引号（不用转义写法，避免看错层数）
MASK = u'******'
MODEL = u'GENERAL_CERTIFICATE@ONEMODEL'
NAMES = {u'description': u'描述信息', u'name': u'名称', u'osPassword': u'操作系统密码'}
# 用户给的样例事件（CMDB 实例编辑）
SAMPLE = {
    u'topic': u'event_v2.instance.modify.GENERAL_CERTIFICATE@ONEMODEL',
    u'data': {
        u'event_id': u'b7eabc1f42da3de10604075a0b47df2fff5c0d48',
        u'memo': u'编辑了"cmdb.easyops.local"：描述信息',
        u'target_id': u'662ce1ca7ae27',
        u'ext_info': {
            u'object_name': u'通用证书', u'_pre_ts': 1797497102, u'object_version': 1,
            u'diff_data': {u'description': {u'new': u'aasd', u'old': u'a'}},
            u'_ts': 1797497805, u'_version': 9, u'object_id': u'GENERAL_CERTIFICATE@ONEMODEL',
            u'instance_id': u'662ce1ca7ae27', u'MaxDiffStructsSize': 20000,
            u'_change_fields': [u'description'], u'instance_name': u'cmdb.easyops.local'},
        u'target_category': u'GENERAL_CERTIFICATE@ONEMODEL', u'target_name': u'通用证书-cmdb.easyops.local',
        u'operator': u'easyops', u'event': u'event_v2.instance.modify.GENERAL_CERTIFICATE@ONEMODEL'},
    u'opentracing': {}, u'seq': 0, u'system': u'cmdb'}
EMITTED = []


def py2_repr(value):
    """模拟 Python 2 的 repr：文本带 u 前缀、非 ASCII 转成 \\uXXXX、双引号不转义（订阅传来的事件原文的写法）。"""
    if isinstance(value, bool):
        return 'True' if value else 'False'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return u"u'%s'" % value.encode('unicode_escape').decode('ascii').replace(SQ, BS + SQ)
    if isinstance(value, dict):
        return u'{' + u', '.join([u'%s: %s' % (py2_repr(key), py2_repr(item)) for key, item in value.items()]) + u'}'
    if isinstance(value, list):
        return u'[' + u', '.join([py2_repr(item) for item in value]) + u']'
    raise TypeError(type(value))


SAMPLE_TEXT = py2_repr(SAMPLE)


def clean_env(extra=None):
    """去掉会影响被测代码的环境变量，再放上测试用的地址与身份。"""
    env = dict([(key, value) for key, value in os.environ.items() if not key.startswith('EASYOPS_')])
    env.pop('LOG_LEVEL', None)
    env.update(ENV)
    env.update(extra or {})
    return env


def load_tool(source=SOURCE):
    """把工具源码装进一个普通字典（模拟平台的 globals），PutStr 换成收集器；日志不输出（需要时用 assertLogs 捕获）。"""
    namespace = {'__name__': 'event_notify', 'PutStr': lambda key, value: EMITTED.append((key, value))}
    exec(compile(source.read_bytes(), 'event_notify.py', 'exec'), namespace)   # noqa: S102
    namespace['LOGGER'].addHandler(logging.NullHandler())
    return namespace


tool = load_tool()
_spec = importlib.util.spec_from_file_location('build_event_notify_tool', str(BUILDER))
builder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(builder)


class FakeApi(object):
    """按真实接口语义构造的假接口：通知方式列表、用户核对、模型属性、发送。"""

    def __init__(self, methods=None, users=None, names=NAMES, send=None, fail=None):
        self.methods = [u'easyops_site_message', u'ctp_message'] if methods is None else methods
        self.users = {u'wwh': u'valid', u'easyops': u'valid'} if users is None else users
        self.names = names
        self.send = send or self._delivered
        self.fail = fail or {}
        self.calls = []
        self.sent = []

    @staticmethod
    def _delivered(body):
        """默认的发送结果：每种通知方式下列出送达的人（与内置脚本一致，返回值是送达标识列表）。"""
        result = {}
        for item in body['data']['receivers']:
            who = item.get('user') or item.get('email_addr') or item.get('user_group') or u''
            result.setdefault(item['method'], []).append(who)
        return result

    def __call__(self, method, base, path, body=None, timeout=30):
        tool['_headers'](body is not None)              # 走一遍请求头逻辑（org / user）
        self.calls.append((method, base, path, body))
        if path in self.fail:
            raise self.fail[path]
        if path == tool['METHOD_PATH']:
            return {'code': 0, 'data': [{'inform_type': name, 'enable': True} for name in self.methods]}
        if path == tool['USER_SEARCH_PATH']:
            wanted = body['query']['name']['$in']
            rows = [{'instanceId': 'x', 'name': name, 'state': self.users[name]}
                    for name in wanted if name in self.users]
            return {'code': 0, 'data': {'list': rows, 'total': len(rows)}}
        if path == tool['MODEL_DETAIL_PATH'] % MODEL:
            if self.names is None:
                raise tool['ApiError'](u'HTTP 404 GET cmdb.test:8079/object/%s：not found' % MODEL, 404, u'not found')
            return {'code': 0, 'data': {'objectId': MODEL,
                                        'attrList': [{'id': key, 'name': value} for key, value in self.names.items()]}}
        if path == tool['SEND_PATH']:
            self.sent.append(body)
            return {'code': 0, 'msg': 'create success', 'data': self.send(body)}
        raise AssertionError(u'没有预期的请求：%s' % path)

    def paths(self):
        return [call[2] for call in self.calls]


def run(inputs, api=None, argv=None, cli=None):
    """按平台注入的形态（globals 里的同名变量）跑 main。返回 (退出码, {输出名: 文本}, 使用的接口)。

    api=None 时用假接口；api='real' 时保留脚本自己的 _http（真实回环 HTTP 用例）。
    """
    for name in tool['INPUT_NAMES']:
        tool.pop(name, None)
    tool.update(inputs)
    fake = api if api is not None else FakeApi()
    saved = (tool['_http'], tool['AGENT_CONFIG_CACHE'], dict(tool['CLI']), sys.argv)
    if api != 'real':
        tool['_http'] = fake
    tool['AGENT_CONFIG_CACHE'] = ('', '')
    tool['CLI'].update({'base_url': u'', 'cmdb_url': u'', 'msginfo': None})
    tool['CLI'].update(cli or {})
    sys.argv = [str(SOURCE)] + (argv or [])
    del EMITTED[:]
    try:
        try:
            code = tool['main']()
        except tool['GuardError'] as error:
            code = tool['_abort'](error)
    finally:
        tool['_http'], tool['AGENT_CONFIG_CACHE'] = saved[0], saved[1]
        tool['CLI'].clear()
        tool['CLI'].update(saved[2])
        sys.argv = saved[3]
    return code, dict(EMITTED), fake


class patch_globals(object):
    """临时往工具的 globals 里放几个变量（模拟平台注入），用完还原。"""
    MISSING = object()

    def __init__(self, values):
        self.values = values

    def __enter__(self):
        self.saved = dict([(key, tool.get(key, self.MISSING)) for key in self.values])
        tool.update(self.values)

    def __exit__(self, *_exc):
        for key, value in self.saved.items():
            if value is self.MISSING:
                tool.pop(key, None)
            else:
                tool[key] = value


BASE = {u'msginfo': SAMPLE_TEXT, u'notify_method': u'easyops_site_message', u'receivers': u'wwh'}


class EventParseTests(unittest.TestCase):
    def test_py2_repr_sample(self):
        event = tool['parse_msginfo'](SAMPLE_TEXT)
        self.assertEqual(event, SAMPLE)
        topic, data = tool['split_event'](event)
        self.assertEqual(topic, SAMPLE[u'topic'])
        self.assertIs(data, event[u'data'])
        self.assertEqual(tool['_match'](topic), (tool['RULE_NAME'], MODEL))

    def test_json_and_wrapped_forms(self):
        json_text = json.dumps(SAMPLE, ensure_ascii=False)
        self.assertEqual(tool['parse_msginfo'](json_text), SAMPLE)
        wrapped = json.dumps(SAMPLE_TEXT)                       # 外面套了一层 JSON 字符串
        self.assertEqual(tool['parse_msginfo'](wrapped), SAMPLE)
        self.assertEqual(tool['parse_msginfo'](json.dumps(SAMPLE_TEXT)), SAMPLE)     # 再套一层也行
        self.assertEqual(tool['parse_msginfo'](SAMPLE), SAMPLE)                     # 已经是字典
        self.assertEqual(tool['parse_msginfo'](json.dumps([SAMPLE]))[u'seq'], 0)      # 单项列表
        flat = dict(SAMPLE[u'data'])                                              # 没有外壳、字段直接在最外层
        topic, data = tool['split_event'](tool['parse_msginfo'](json.dumps(flat)))
        self.assertEqual((topic, data), (SAMPLE[u'topic'], flat))

    def test_bad_input_is_reported_with_raw_text(self):
        for raw in (None, u'', u'   ', NL):
            with self.assertRaises(tool['GuardError']) as caught:
                tool['parse_msginfo'](raw)
            self.assertIn(u'为空', caught.exception.message)
        with self.assertRaises(tool['GuardError']) as caught:
            tool['parse_msginfo'](u"{u'topic': u'x', u'data': {")
        self.assertIn(u'无法解析成事件', caught.exception.message)
        self.assertIn(u'原文第', caught.exception.message)
        self.assertIn(u"u'topic': u'x'", caught.exception.report)        # 原文完整进报告
        with self.assertRaises(tool['GuardError']) as caught:
            tool['parse_msginfo'](u'[1, 2]')
        self.assertIn(u'2 项的列表', caught.exception.message)
        with self.assertRaises(tool['GuardError']) as caught:
            tool['parse_msginfo'](u'42')
        self.assertIn(u'无法解析成事件', caught.exception.message)

    def test_platform_injection_form_keeps_value_intact(self):
        """平台把入参转义后拼成 msginfo=\"\"\"…\"\"\" 放在脚本头：值里的引号、反斜杠、换行、\\u 转义都必须原样到达脚本。"""
        tricky = (u'a' + SQ + u'b' + DQ + u'c' + BS + u'd' + BS + BS + u'e' + NL + u'中"""文' + BS + u'u4e2d'
                  + u'"' + BS)
        event = copy.deepcopy(SAMPLE)
        event[u'data'][u'ext_info'][u'diff_data'][u'description'][u'new'] = tricky
        text = py2_repr(event)
        escaped = text.replace(BS, BS + BS).replace(DQ, BS + DQ).replace(SQ, BS + SQ)   # 平台的 AddSlashes
        header = u'# -*- coding: utf-8 -*-' + NL + u'msginfo="""' + escaped + u'"""' + NL
        namespace = {'__name__': 'event_notify', 'PutStr': lambda key, item: EMITTED.append((key, item))}
        exec(compile(header + SOURCE.read_text(encoding='utf-8'), 'event_notify.py', 'exec'), namespace)   # noqa: S102
        self.assertEqual(namespace['msginfo'], text)
        parsed = namespace['parse_msginfo'](namespace['msginfo'])
        self.assertEqual(parsed[u'data'][u'ext_info'][u'diff_data'][u'description'][u'new'], tricky)

    def test_match_topics(self):
        match = tool['_match']
        self.assertEqual(match(u'event_v2.instance.modify.HOST@EASYOPS'), (tool['RULE_NAME'], u'HOST@EASYOPS'))
        self.assertEqual(match(u'event.instance.modify.HOST@EASYOPS'), (tool['RULE_NAME'], u'HOST@EASYOPS'))
        self.assertEqual(match(SAMPLE[u'topic']), (tool['RULE_NAME'], MODEL))
        for topic in (u'event_v2.instance.create.HOST@EASYOPS', u'event_v2.instance.delete.HOST@EASYOPS',
                      u'event_v2.instance.archive.HOST@EASYOPS', u'event_v2.object.modify.HOST@EASYOPS',
                      u'event_v2.instance.modifyx.HOST@EASYOPS', u''):
            self.assertIsNone(match(topic), topic)


class NoticeTests(unittest.TestCase):
    def build(self, event=None, names=NAMES, mask=True, console=u'http://10.0.0.1'):
        event = SAMPLE if event is None else event
        _rule, object_id = tool['_match'](event[u'topic'])          # 与 main 一致：模型 ID 取自 topic
        _topic, data = tool['split_event'](event)
        return tool['build_cmdb_instance_edit'](data, object_id, event[u'topic'], names, mask, console)

    def test_content_with_display_names(self):
        notice = self.build()
        self.assertEqual(notice['subject'], u'【CMDB实例编辑】cmdb.easyops.local（通用证书）')
        for needle in (u'CMDB 实例被编辑', u'模型：通用证书（GENERAL_CERTIFICATE@ONEMODEL）',
                       u'实例：cmdb.easyops.local（ID 662ce1ca7ae27）', u'操作人：easyops',
                       u'时间：' + tool['_format_time'](1797497805),
                       u'变更内容：', NL + u'  · 描述信息（description）："a" → "aasd"',
                       u'摘要：编辑了"cmdb.easyops.local"：描述信息',
                       u'查看实例：http://10.0.0.1/next/next-cmdb-instance-management/next/'
                       u'GENERAL_CERTIFICATE@ONEMODEL/instance/662ce1ca7ae27',
                       u'事件：event_v2.instance.modify.GENERAL_CERTIFICATE@ONEMODEL',
                       u'事件ID：b7eabc1f42da3de10604075a0b47df2fff5c0d48'):
            self.assertIn(needle, notice['content'])
        self.assertEqual(notice['masked'], [])
        self.assertEqual(notice['target'], u'通用证书/cmdb.easyops.local')

    def test_without_names_and_link(self):
        notice = self.build(names={}, console=u'')
        self.assertIn(u'  · description："a" → "aasd"', notice['content'])
        self.assertNotIn(u'查看实例', notice['content'])

    def test_minimal_event_still_renders(self):
        event = {u'topic': u'event_v2.instance.modify.HOST@EASYOPS', u'data': {u'operator': u'easyops'}}
        notice = self.build(event, names={}, console=u'')
        self.assertEqual(notice['subject'], u'【CMDB实例编辑】HOST@EASYOPS')
        for needle in (u'模型：HOST@EASYOPS', u'实例：-', u'时间：-', u'事件里没有变更明细）'):
            self.assertIn(needle, notice['content'])
        self.assertNotIn(u'摘要', notice['content'])

    def sensitive_event(self):
        event = copy.deepcopy(SAMPLE)
        ext = event[u'data'][u'ext_info']
        ext[u'diff_data'] = {
            u'osPassword': {u'old': u'old-pass', u'new': u'new-pass'},
            u'dbPwd': {u'old': u'a', u'new': u'b'},
            u'note': {u'old': u'n1', u'new': u'n2'},
            u'serverConfig': {u'old': {u'smtp_host': u'h', u'login_password': u'c3R5', u'token': u't'},
                              u'new': {u'smtp_host': u'h2', u'login_password': u'bmV3', u'token': u't2'}},
            u'account': {u'old': [{u'name': u'root', u'accessKey': u'ak1'}],
                         u'new': [{u'name': u'admin', u'accessKey': u'ak2'}]},
            u'publicKey': {u'old': u'p1', u'new': u'p2'},
            u'description': {u'old': u'a', u'new': u''},
        }
        ext[u'_change_fields'] = [u'osPassword', u'dbPwd', u'note', u'serverConfig', u'account', u'publicKey',
                                  u'description']
        return event

    def test_sensitive_values_are_masked(self):
        event = self.sensitive_event()
        names = dict(NAMES, note=u'登录密码备注')
        content = self.build(event, names=names)['content']
        self.assertIn(u'  · 操作系统密码（osPassword）：' + MASK + u' → ' + MASK, content)      # 按 ID（password）
        self.assertIn(u'  · dbPwd：' + MASK + u' → ' + MASK, content)                            # 按 ID（pwd）
        self.assertIn(u'  · 登录密码备注（note）：' + MASK + u' → ' + MASK, content)              # 按中文显示名
        self.assertIn(u'  · serverConfig：{"login_password":"' + MASK + u'","smtp_host":"h","token":"' + MASK
                      + u'"} → {"login_password":"' + MASK + u'","smtp_host":"h2","token":"' + MASK + u'"}', content)
        self.assertIn(u'  · account：[{"accessKey":"' + MASK + u'","name":"root"}] → [{"accessKey":"' + MASK
                      + u'","name":"admin"}]', content)
        self.assertIn(u'  · publicKey："p1" → "p2"', content)                                     # 普通带 key 的字段不打码
        self.assertIn(u'  · 描述信息（description）："a" → ""', content)
        for secret in (u'old-pass', u'new-pass', u'"a" → "b"', u'n1', u'n2', u'c3R5', u'bmV3', u'"t"', u'"t2"',
                       u'ak1', u'ak2'):
            self.assertNotIn(secret, content, secret)
        self.assertEqual(self.build(event, names=names)['masked'],
                         [u'osPassword', u'dbPwd', u'note', u'serverConfig.login_password', u'serverConfig.token',
                          u'account[0].accessKey'])

    def test_mask_can_be_turned_off(self):
        content = self.build(self.sensitive_event(), mask=False)['content']
        self.assertIn(u'  · 操作系统密码（osPassword）："old-pass" → "new-pass"', content)
        self.assertIn(u'{"login_password":"c3R5","smtp_host":"h","token":"t"}', content)
        self.assertIn(u'"accessKey":"ak1"', content)

    def test_values_are_not_truncated_and_cap_applies(self):
        event = copy.deepcopy(SAMPLE)
        long_text = u'长' * 5000
        event[u'data'][u'ext_info'][u'diff_data'] = {u'description': {u'old': u'a', u'new': long_text}}
        notice = self.build(event)
        self.assertIn(long_text, notice['content'])
        capped, was_capped = tool['_cap'](notice['content'], 500)
        self.assertTrue(was_capped)
        self.assertLessEqual(len(capped), 500)
        self.assertIn(u'已截断', capped)
        self.assertEqual(tool['_cap'](notice['content'], 0), (notice['content'], False))
        self.assertEqual(tool['_cap'](u'short', 500), (u'short', False))

    def test_value_formats(self):
        fmt = tool['_fmt_value']
        self.assertEqual(fmt(None), u'（空）')
        self.assertEqual(fmt(True), u'true')
        self.assertEqual(fmt(False), u'false')
        self.assertEqual(fmt(u''), u'""')
        self.assertEqual(fmt(u'a' + NL + u'b' + DQ + u'c'), DQ + u'a' + BS + u'n' + u'b' + BS + DQ + u'c' + DQ)
        self.assertEqual(fmt(12), u'12')
        self.assertEqual(fmt(1.5), u'1.5')
        self.assertEqual(fmt([1, u'中']), u'[1,"中"]')
        self.assertEqual(fmt({u'b': 1, u'a': 2}), u'{"a":2,"b":1}')


class InputTests(unittest.TestCase):
    def test_receivers_forms(self):
        parse = tool['_receivers']
        self.assertEqual(parse(u'wwh, easyops;group:ops' + NL + u'mail:a@b.c'),
                         [{'user': u'wwh'}, {'user': u'easyops'}, {'user_group': u'ops'}, {'email_addr': u'a@b.c'}])
        self.assertEqual(parse(u'wwh,wwh'), [{'user': u'wwh'}])
        self.assertEqual(parse(u'["wwh","zhangsan"]'), [{'user': u'wwh'}, {'user': u'zhangsan'}])
        self.assertEqual(parse([{'user': u'wwh'}]), [{'user': u'wwh'}])
        for raw in (None, u'', u' , ', u'group:', u'wwh,mail: '):
            with self.assertRaises(tool['GuardError']):
                parse(raw)

    def test_validations(self):
        with patch_globals({u'action': u'删除'}):
            self.assertRaises(tool['GuardError'], tool['_action'])
        with patch_globals({u'action': u'预览'}):
            self.assertEqual(tool['_action'](), u'预览')
        self.assertEqual(tool['_action'](), u'发送')
        with patch_globals({u'max_chars': u'-1'}):
            self.assertRaises(tool['GuardError'], tool['_max_chars'])
        with patch_globals({u'max_chars': u'200'}):
            self.assertEqual(tool['_max_chars'](), 200)
        with patch_globals({u'max_chars': 40}):
            self.assertEqual(tool['_max_chars'](), 40)
        with patch_globals({u'mask_sensitive': u'否'}):
            self.assertFalse(tool['_mask_on']())
        with patch_globals({u'mask_sensitive': u'也许'}):
            self.assertRaises(tool['GuardError'], tool['_mask_on'])


class MainTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        os.environ.clear()
        os.environ.update(clean_env())

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)

    def test_out_of_scope_event_is_skipped(self):
        api = FakeApi()
        for topic in (u'event_v2.instance.create.HOST@EASYOPS', u'event_v2.object.modify.HOST@EASYOPS'):
            event = copy.deepcopy(SAMPLE)
            event[u'topic'] = event[u'data'][u'event'] = topic
            code, out, _api = run(dict(BASE, msginfo=json.dumps(event)), api)
            self.assertEqual(code, 0)
            self.assertIn(u'结果=未发送（事件不在处理范围：topic=%s）；支持的事件=CMDB 实例编辑' % topic, out['summary'])
            self.assertIn(u'解析后的事件', out['report'])
        self.assertEqual(api.calls, [])

    def test_topic_falls_back_to_data_event(self):
        """外壳上没有 topic 时用 data.event（v1 事件把 topic 放在 data 里）；两处都没有 = 不在处理范围。"""
        event = copy.deepcopy(SAMPLE)
        del event[u'topic']
        code, out, api = run(dict(BASE, msginfo=json.dumps(event)))
        self.assertEqual(code, 0)
        self.assertEqual(len(api.sent), 1)
        event[u'data'][u'event'] = u''
        code, out, api = run(dict(BASE, msginfo=json.dumps(event)))
        self.assertEqual(code, 0)
        self.assertIn(u'结果=未发送（事件不在处理范围：topic=<空>）', out['summary'])
        self.assertEqual(api.sent, [])

    CHECKS = ['/object/GENERAL_CERTIFICATE@ONEMODEL', '/api/v1/message_sender/method',
              '/v3/object/USER/instance/_search']            # 发送前的三次核对：模型属性、通知方式、通知人

    def test_preview_sends_nothing(self):
        code, out, api = run(dict(BASE, action=u'预览'))
        self.assertEqual(code, 0)
        self.assertEqual(api.paths(), self.CHECKS)
        self.assertTrue(out['summary'].startswith(u'结果=预览（未发送）；事件=CMDB 实例编辑 通用证书/cmdb.easyops.local；'
                                                  u'通知方式=easyops_site_message；通知人=wwh'))
        self.assertNotIn(u'发送结果', out['report'])
        self.assertIn(u'通知内容（预览，未发送）：', out['report'])
        self.assertIn(u'通知人：wwh：有效', out['report'])
        self.assertIn(u'运行环境：Python %s，' % sys.version.split()[0], out['report'])
        self.assertIn(u'执行身份：org=1888 user=easyops', out['report'])
        self.assertTrue(out['notice'].startswith(u'【CMDB实例编辑】cmdb.easyops.local（通用证书）' + NL + u'CMDB 实例被编辑'))

    def test_send_success_request_shape(self):
        code, out, api = run(dict(BASE, notify_method=u'easyops_site_message,ctp_message', receivers=u'wwh,easyops'))
        self.assertEqual(code, 0)
        self.assertEqual(api.paths(), self.CHECKS + [tool['SEND_PATH'], tool['SEND_PATH']])
        first, second = api.sent
        self.assertEqual(first['data']['msg_data'], {
            'subject': u'【CMDB实例编辑】cmdb.easyops.local（通用证书）',
            'content': out['notice'].split(NL, 1)[1]})
        self.assertEqual(first['data']['receivers'], [{'user': 'wwh', 'method': 'easyops_site_message'},
                                                      {'user': 'easyops', 'method': 'easyops_site_message'}])
        self.assertEqual(second['data']['receivers'][0]['method'], 'ctp_message')
        self.assertEqual(api.calls[0][:3], ('GET', u'http://cmdb.test:8079', tool['MODEL_DETAIL_PATH'] % MODEL))
        self.assertEqual(api.calls[1][:3], ('GET', u'http://notify.test:8095', tool['METHOD_PATH']))
        self.assertEqual(api.calls[2][:3], ('POST', u'http://cmdb.test:8079', tool['USER_SEARCH_PATH']))
        self.assertTrue(out['summary'].startswith(u'结果=已发送；'))
        self.assertIn(u'成功=2 失败=0', out['summary'])
        self.assertIn(u'发送结果（成功 2，失败 0）：', out['report'])
        self.assertIn(u'easyops_site_message：成功（接口返回：["wwh","easyops"]）', out['report'])

    def test_send_result_flags(self):
        outcomes = {
            'error': u'通知方式自己的发送脚本报错（接口返回 error）',
            'disable': u'这种通知方式已被停用（接口返回 disable）',
            'not support': u'通知服务里没有这种通知方式（接口返回 not support）',
            'missing': u'通知服务的返回里没有「easyops_site_message」这一项',
        }
        for flag, needle in outcomes.items():
            send = (lambda body, flag=flag: {} if flag == 'missing' else {u'easyops_site_message': flag})
            code, out, _api = run(BASE, FakeApi(send=send))
            self.assertEqual(code, 1, flag)
            self.assertTrue(out['summary'].startswith(u'结果=发送失败（1 种通知方式全部失败，无效通知人 0 个）；'),
                            out['summary'])
            self.assertIn(needle, out['report'], flag)
        code, out, _api = run(dict(BASE, notify_method=u'easyops_site_message,ctp_message'),
                              FakeApi(send=lambda body: {u'easyops_site_message': [u'wwh']}))
        self.assertEqual(code, 1)                                                    # 一种成功一种失败 = 部分失败
        self.assertTrue(out['summary'].startswith(u'结果=部分失败（发送失败=1，无效通知人=0）'))
        self.assertIn(u'ctp_message：失败——通知服务的返回里没有', out['report'])

    def test_send_failure_is_logged_with_report(self):
        with self.assertLogs(tool['LOGGER'], level='ERROR') as logs:
            code, out, _api = run(BASE, FakeApi(send=lambda body: {u'easyops_site_message': u'error'}))
        self.assertEqual(code, 1)
        text = NL.join([record.getMessage() for record in logs.records])
        self.assertIn(u'[main] 发送有问题：结果=发送失败', text)
        self.assertIn(u'通知内容（已提交给通知服务）：', text)                    # 报告全文进了脚本输出
        with self.assertLogs(tool['LOGGER'], level='ERROR') as logs:
            code, out, _api = run(BASE, FakeApi(fail={
                tool['METHOD_PATH']: tool['ApiError'](u'GET x 连接或读取失败：refused')}))
        self.assertEqual(code, 2)
        text = NL.join([record.getMessage() for record in logs.records])
        self.assertIn(u'[_check_methods]', text)
        self.assertIn(u'Traceback (most recent call last)', text)

    def test_unknown_method_is_stopped_before_sending(self):
        for methods in (u'no_such_method', u'easyops_site_message,no_such_method'):
            code, out, api = run(dict(BASE, notify_method=methods), FakeApi())
            self.assertEqual(code, 2)
            self.assertTrue(out['summary'].startswith(u'未执行：通知方式不存在或未启用：no_such_method。'), out['summary'])
            self.assertIn(u'当前启用中的通知方式：easyops_site_message、ctp_message', out['summary'])
            self.assertIn(u'主题：【CMDB实例编辑】', out['report'])                 # 附上报告，便于核对内容
            self.assertEqual(api.sent, [])

    def test_receivers_are_checked(self):
        code, out, api = run(dict(BASE, receivers=u'nope,alsonope'), FakeApi())       # 全部无效：不发
        self.assertEqual(code, 2)
        self.assertIn(u'通知人全部无效：nope、alsonope', out['summary'])
        self.assertEqual(api.sent, [])
        code, out, api = run(dict(BASE, receivers=u'wwh,nope,easyops'), FakeApi())     # 部分无效：只发给有效的
        self.assertEqual(code, 1)
        self.assertEqual(api.sent[0]['data']['receivers'], [{'user': 'wwh', 'method': 'easyops_site_message'},
                                                            {'user': 'easyops', 'method': 'easyops_site_message'}])
        self.assertTrue(out['summary'].startswith(u'结果=部分失败（发送失败=0，无效通知人=1）'))
        self.assertIn(u'无效通知人=nope', out['summary'])
        self.assertIn(u'wwh：有效、nope：无效（CMDB 的 USER 模型里不存在，或状态不是 valid）、easyops：有效', out['report'])
        code, out, api = run(dict(BASE, receivers=u'zhangsan'), FakeApi(users={u'zhangsan': u'invalid'}))
        self.assertEqual(code, 2)                                                     # 状态不是 valid 也算无效
        self.assertIn(u'通知人全部无效：zhangsan', out['summary'])
        code, out, api = run(dict(BASE, receivers=u'group:ops,mail:a@b.c'), FakeApi())   # 用户组、邮箱不做这一步核对
        self.assertEqual(code, 0)
        self.assertEqual(api.paths().count(tool['USER_SEARCH_PATH']), 0)
        self.assertEqual(api.sent[0]['data']['receivers'], [{'user_group': 'ops', 'method': 'easyops_site_message'},
                                                            {'email_addr': 'a@b.c', 'method': 'easyops_site_message'}])
        code, out, api = run(dict(BASE, receivers=u'wwh,nope', action=u'预览'))       # 预览时只提示，不算失败
        self.assertEqual(code, 0)
        self.assertIn(u'无效通知人=nope', out['summary'])

    def test_cmdb_failures_degrade(self):
        api = FakeApi(names=None)                                        # 模型属性查不到：字段用 ID 显示，照常发
        code, out, _api = run(BASE, api)
        self.assertEqual(code, 0)
        self.assertIn(u'  · description："a" → "aasd"', out['notice'])
        self.assertIn(u'提示：字段没有带中文显示名：查询 CMDB 模型 %s 的属性失败' % MODEL, out['report'])
        failure = tool['ApiError'](u'POST cmdb.test:8075 连接或读取失败：timed out')
        api = FakeApi(fail={tool['USER_SEARCH_PATH']: failure})          # 用户核对查询失败：跳过核对，照常发
        code, out, _api = run(BASE, api)
        self.assertEqual(code, 0)
        self.assertEqual(len(api.sent), 1)
        self.assertIn(u'提示：通知人未核对：CMDB 用户查询失败', out['report'])
        self.assertIn(u'通知人：wwh：未核对', out['report'])

    def test_missing_inputs(self):
        for key in (u'notify_method', u'receivers', u'msginfo'):
            inputs = dict(BASE)
            inputs[key] = u''
            code, out, api = run(inputs)
            self.assertEqual(code, 2, key)
            self.assertTrue(out['summary'].startswith(u'未执行：'), out['summary'])
            self.assertEqual(api.sent, [])

    def test_msginfo_unparseable(self):
        code, out, api = run(dict(BASE, msginfo=u"{u'topic': 'x'"))
        self.assertEqual(code, 2)
        self.assertIn(u'无法解析成事件', out['summary'])
        self.assertIn(u"{u'topic': 'x'", out['report'])
        self.assertEqual(api.calls, [])

    def test_unreachable_msgsender(self):
        unreachable = tool['ApiError'](u'GET notify.test:8095/api/v1/message_sender/method 连接或读取失败：Connection refused')
        code, out, api = run(BASE, FakeApi(fail={tool['METHOD_PATH']: unreachable}))
        self.assertEqual(code, 2)
        self.assertIn(u'无法连接通知服务或请求被拒绝', out['summary'])
        self.assertIn(u'EASYOPS_MSGSENDER_BACKEND_URL', out['summary'])
        self.assertEqual(api.sent, [])
        code, out, api = run(BASE, FakeApi(fail={tool['METHOD_PATH']: tool['ApiError'](u'HTTP 404 ...', 404, u'nf')}))
        self.assertEqual(code, 0)                                        # 这个版本没有列表接口：跳过核对，照常发
        self.assertEqual(len(api.sent), 1)

    def test_send_http_failure_keeps_other_method(self):
        failure = tool['ApiError'](u'POST notify.test:8095%s 连接或读取失败：timed out' % tool['SEND_PATH'])
        real = FakeApi()

        def flaky(method, base, path, body=None, timeout=30):
            if path == tool['SEND_PATH'] and body['data']['receivers'][0]['method'] == u'ctp_message':
                raise failure
            return real(method, base, path, body, timeout)

        code, out, _api = run(dict(BASE, notify_method=u'ctp_message,easyops_site_message'), flaky)
        self.assertEqual(code, 1)
        self.assertEqual(len(real.sent), 1)
        self.assertIn(u'ctp_message：失败——POST notify.test:8095', out['report'])
        self.assertIn(u'建议：', out['report'])
        self.assertIn(u'easyops_site_message：成功（接口返回：["wwh"]）', out['report'])

    def test_report_masks_event_and_respects_max_chars(self):
        event = NoticeTests().sensitive_event()
        code, out, _api = run(dict(BASE, msginfo=json.dumps(event, ensure_ascii=False), max_chars=300), FakeApi())
        self.assertEqual(code, 0)
        sent = _api.sent[0]['data']['msg_data']['content']
        self.assertLessEqual(len(sent), 300)
        self.assertIn(u'已截断', sent)
        self.assertTrue(out['notice'].endswith(sent.split(NL)[-1]))     # 输出的通知内容 = 实际发出的（截断版）
        self.assertIn(u'完整正文如下', out['report'])
        prefix = u'data.ext_info.diff_data.'
        self.assertIn(u'已打码的疑似凭证（8 处）：' + prefix + u'account.new[0].accessKey、' + prefix
                      + u'account.old[0].accessKey、' + prefix + u'dbPwd、' + prefix + u'osPassword、' + prefix
                      + u'serverConfig.new.login_password、' + prefix + u'serverConfig.new.token、' + prefix
                      + u'serverConfig.old.login_password、' + prefix + u'serverConfig.old.token', out['report'])
        for secret in (u'new-pass', u'bmV3', u'ak2'):
            self.assertNotIn(secret, out['report'], secret)


class RealHttpTests(unittest.TestCase):
    """真实 HTTP：走脚本自己的 _http，对本机回环服务发请求，核对方法、请求头、请求体。"""

    def setUp(self):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _reply(self, payload):
                body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                outer.requests.append(('GET', self.path, dict(self.headers), raw))
                if self.path == tool['METHOD_PATH']:
                    self._reply({'code': 0, 'data': [{'inform_type': 'easyops_site_message'}]})
                else:
                    self._reply({'code': 0, 'data': {'attrList': [{'id': 'description', 'name': u'描述信息'}]}})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                outer.requests.append(('POST', self.path, dict(self.headers), raw))
                payload = {'code': 0, 'data': {}}
                if self.path == tool['SEND_PATH']:
                    payload['data'] = {'easyops_site_message': ['wwh']}
                elif self.path == tool['USER_SEARCH_PATH']:
                    payload['data'] = {'list': [{'name': 'wwh', 'state': 'valid'}], 'total': 1}
                self._reply(payload)

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.daemon = True
        self.thread.start()
        self._env = dict(os.environ)
        os.environ.clear()
        os.environ.update(clean_env({'EASYOPS_USER': 'defaultUser'}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        os.environ.clear()
        os.environ.update(self._env)

    def test_requests_on_the_wire(self):
        base = u'http://127.0.0.1:%d' % self.server.server_address[1]
        code, out, _api = run(dict(BASE, log_level=u'ERROR'), api='real', cli={'base_url': base, 'cmdb_url': base})
        self.assertEqual(code, 0)
        self.assertEqual([(item[0], item[1]) for item in self.requests],
                         [('GET', tool['MODEL_DETAIL_PATH'] % MODEL), ('GET', tool['METHOD_PATH']),
                          ('POST', tool['USER_SEARCH_PATH']), ('POST', tool['SEND_PATH'])])
        headers = [item[2] for item in self.requests]
        for item in headers:
            self.assertEqual(item.get('org'), '1888')
            self.assertEqual(item.get('user'), 'defaultUser')
            self.assertEqual(item.get('Host'), 'admin.easyops.local')
        self.assertIsNone(headers[0].get('Content-Type'))                   # GET 不带请求体，也不带 Content-Type
        self.assertEqual(headers[-1].get('Content-Type'), 'application/json')
        body = json.loads(self.requests[-1][3].decode('utf-8'))
        self.assertEqual(body['data']['receivers'], [{'user': 'wwh', 'method': 'easyops_site_message'}])
        self.assertEqual(body['data']['msg_data']['subject'], u'【CMDB实例编辑】cmdb.easyops.local（通用证书）')
        self.assertIn(u'描述信息（description）："a" → "aasd"', body['data']['msg_data']['content'])
        user_query = json.loads(self.requests[2][3].decode('utf-8'))
        self.assertEqual(user_query['query'], {'name': {'$in': ['wwh']}})
        self.assertEqual(user_query['fields'], ['name', 'state'])


class CliTests(unittest.TestCase):
    def cli(self, args, extra=None):
        process = subprocess.Popen([sys.executable, '-B', str(SOURCE)] + args, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=clean_env(extra))
        out, err = process.communicate(timeout=60)
        return process.returncode, out.decode('utf-8'), err.decode('utf-8')

    def test_help_and_version(self):
        code, out, _err = self.cli(['-h'])
        self.assertEqual(code, 0)
        for needle in (u'消息订阅通知', u'退出码', u'--msginfo-file', u'mask_sensitive', u'示例', u'版本：消息订阅通知 1.0.0'):
            self.assertIn(needle, out)
        code, out, _err = self.cli(['--version'])
        self.assertEqual((code, out.strip()), (0, u'消息订阅通知 1.0.0'))

    def test_msginfo_file(self):
        scratch = SCRATCH_ROOT / 'cli'
        scratch.mkdir(parents=True, exist_ok=True)
        path = scratch / 'event.txt'
        path.write_text(SAMPLE_TEXT, encoding='utf-8')
        base = ['--msginfo-file', str(path), '--notify-method', 'easyops_site_message', '--receivers', 'wwh']
        unreachable = ['--base-url', 'http://127.0.0.1:1', '--cmdb-url', 'http://127.0.0.1:1']
        code, out, err = self.cli(base + ['--action', u'预览'] + unreachable + ['--log-level', 'DEBUG'])
        self.assertEqual(code, 2)
        self.assertIn(u'未执行：无法连接通知服务或请求被拒绝', out)
        self.assertIn(u'运行环境：Python %s，' % sys.version.split()[0], out)         # 报告也进了输出
        self.assertIn(u'[_check_methods]', err)
        self.assertIn(u'Traceback (most recent call last)', err)
        self.assertNotIn(u'--- Logging error ---', err)
        code, out, _err = self.cli(base + ['--action', u'预览', '--base-url', 'http://127.0.0.1:1'])
        self.assertEqual(code, 2)
        self.assertIn(u'未执行：无法连接通知服务或请求被拒绝', out)

    def test_out_of_scope_event_needs_no_network(self):
        scratch = SCRATCH_ROOT / 'cli'
        scratch.mkdir(parents=True, exist_ok=True)
        path = scratch / 'create.txt'
        path.write_text(json.dumps(dict(SAMPLE, topic=u'event_v2.instance.create.HOST@EASYOPS')), encoding='utf-8')
        code, out, err = self.cli(['--msginfo-file', str(path)])
        self.assertEqual(code, 0)
        self.assertIn(u'结果=未发送（事件不在处理范围：topic=event_v2.instance.create.HOST@EASYOPS）', out)
        self.assertNotIn(u'Traceback', err)

    def test_unknown_flag_and_empty_msginfo(self):
        code, out, _err = self.cli(['--nope', '1'])
        self.assertEqual(code, 2)
        self.assertIn(u'无法识别的命令行选项：nope', out)
        code, out, _err = self.cli(['notify_method=x', 'receivers=wwh'])
        self.assertEqual(code, 2)
        self.assertIn(u'「msginfo」为空', out)
        code, out, _err = self.cli(['--msginfo-file', str(SCRATCH_ROOT / 'no-such-file.txt')])
        self.assertEqual(code, 2)
        self.assertIn(u'读不到事件内容文件', out)


class PackageTests(unittest.TestCase):
    def test_build_is_reproducible_and_passes_check(self):
        scratch = SCRATCH_ROOT / 'package'
        scratch.mkdir(parents=True, exist_ok=True)
        built = []
        for index in range(2):
            members, stamp = builder.build('1.0.0', builder.DEFAULT_VDESC, None, 1797500000)
            path = scratch / ('pkg%d.tool.tar.gz' % index)
            builder.write_package(str(path), members, stamp)
            self.assertEqual(builder.check(str(path), '1.0.0'), [])
            built.append(path.read_bytes())
        self.assertEqual(built[0], built[1])
        with tarfile.open(str(scratch / 'pkg0.tool.tar.gz'), 'r:gz') as archive:
            names = archive.getnames()
            config = json.loads(archive.extractfile(u'消息订阅通知/config').read().decode('utf-8'))
            script = archive.extractfile(u'消息订阅通知/script').read()
        self.assertEqual(names, [u'消息订阅通知/._easyPackageConfig.dat', u'消息订阅通知/config', u'消息订阅通知/script'])
        self.assertEqual([item['name'] for item in config['inputs']], builder.INPUT_NAMES)
        self.assertIs(config['sandboxRun'], True)
        self.assertEqual([item['id'] for item in config['outputDefs']], builder.OUTPUT_IDS)
        self.assertEqual(script, SOURCE.read_bytes().rstrip(b'\n'))

    def test_check_reports_drift(self):
        scratch = SCRATCH_ROOT / 'package'
        scratch.mkdir(parents=True, exist_ok=True)
        members, stamp = builder.build('1.0.1', builder.DEFAULT_VDESC, None, 1797500000)   # 版本名与脚本里的 1.0.0 不一致
        path = scratch / 'drift.tool.tar.gz'
        builder.write_package(str(path), members, stamp)
        problems = builder.check(str(path), '1.0.1')
        self.assertEqual(problems, [u'script 的 TOOL_VERSION=1.0.0 与 config.vName=1.0.1 不一致'])

    def test_hub_product_matches_source(self):
        package = PLATFORMS_DIR / 'hub' / 'tools' / u'工具_消息订阅通知_1.0.0.tool.tar.gz'
        if not package.exists():
            self.skipTest(u'Hub 里还没有成品包')
        self.assertEqual(builder.check(str(package), '1.0.0'), [])

if __name__ == '__main__':
    unittest.main()
