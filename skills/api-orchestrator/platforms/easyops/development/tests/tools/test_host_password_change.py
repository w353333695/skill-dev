# -*- coding: utf-8 -*-
"""host_password_change 工具的本地回归测试（Python 3，unittest，可用 pytest 运行）。

不连接任何真实环境。覆盖三块：
  A. 纯函数：密码生成、key 模板、IP 提取、日志脱敏、shadow 校验、证书探测、API 错误判定
  B. mTLS HTTP 层：对一个强制客户端证书的本地 HTTPS mock，分别走 requests 与标准库两条路径
  C. 主流程：打桩主机侧（root / 用户 / shadow / chpasswd）与密钥服务（内存实现），覆盖预览、
     前置检查失败、执行成功、各类失败与密钥库回滚，并断言密码明文不进输出与日志

临时文件：默认放仓库内 tmp/host-password-change-tests/（可用环境变量 TMPDIR 改），用完即删。
运行：
  python3 development/tests/tools/test_host_password_change.py
"""
import base64
import crypt
import importlib.util
import io
import json
import logging
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
# 被测脚本路径；默认取仓库内源码。变异测试/临时验证时可用环境变量 HPC_TOOL_PATH 指向变异体或副本。
TOOL_PATH = os.environ.get('HPC_TOOL_PATH') or os.path.normpath(
    os.path.join(HERE, '..', '..', 'scripts', 'tools', 'host_password_change.py'))
INPUT_KEYS = ('@agents', 'os_user', 'complexity', 'password_length', 'secret_name', 'key_template',
              'secret_alias', 'secret_description', 'secret_category', 'cert_dir', 'action', 'log_level',
              'EASYOPS_ORG', 'EASYOPS_USER', 'EASYOPS_SECRET_HOST', 'EASYOPS_LOCAL_IP', 'PutStr')
FIXED_PASSWORD = 'Known#Passw0rdXy'      # 打桩 generate_password 的固定返回值，用于断言「不泄露」
KV = '/api/v1/secret_service/data/kv'
KV_DATA = '/api/v1/secret_service/data/kv-data'
DELETE = '/api/v1/secret_service/data/data'


def _tmp_base():
    """临时目录的父目录：优先环境变量 TMPDIR；否则用仓库内的 tmp/host-password-change-tests
    （工作空间约定：临时文件放项目内，不往系统目录写）；项目内不可写时回退系统默认。"""
    if os.environ.get('TMPDIR'):
        return os.environ['TMPDIR']
    root = os.path.normpath(os.path.join(HERE, *['..'] * 7))     # tools→tests→development→easyops→platforms→api-orchestrator→skills→仓库根
    base = os.path.join(root, 'tmp', 'host-password-change-tests')
    try:
        if not os.path.isdir(base):
            os.makedirs(base)
        probe = tempfile.mkdtemp(dir=base)
        os.rmdir(probe)
        return base
    except OSError:
        return None


def load_tool():
    spec = importlib.util.spec_from_file_location('host_password_change_under_test', TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def b64(text):
    return base64.b64encode(text.encode('utf-8')).decode('ascii')


# ---------------------------------------------------------------------------
# 内存密钥库：按现网实测行为（2026-12-07）路由，与传输层无关，B/C 两部分共用
# ---------------------------------------------------------------------------
class FakeSecretStore(object):
    def __init__(self, name='password', data=None):
        self.secrets = {}
        if data is not None:
            self.secrets[name] = {'name': name, 'alias': u'主机密码', 'description': 'test',
                                  'category': 'OS系统',
                                  'data': dict([(k, b64(v)) for k, v in data.items()]),
                                  'metadata': {'instanceId': '6620c5c9b5aad'},
                                  'permission': {'readAuthorizers': ['easyops']}}
        self.calls = []            # (method, path, 解码后的 body 或 None, 发起调用的 user 头)
        self.deny = False          # True = 模拟当前用户不在白名单
        self.fail_write = False    # True = 写接口一律 500

    @staticmethod
    def _err(status, code, explain, message):
        return status, {'code': code, 'codeExplain': explain, 'error': message, 'data': None}

    @staticmethod
    def _name_of(path):
        """从 kv/{name}、kv/{name}/key/{key}、kv-data/{name}、data/{name} 里取 name；不匹配返回 None。"""
        for prefix in (KV + '/', KV_DATA + '/', DELETE + '/'):
            if path.startswith(prefix):
                return path[len(prefix):].split('/', 1)[0]
        return None

    def handle(self, method, path, body, user):
        self.calls.append((method, path, body, user))
        if self.deny:
            return self._err(500, 500, 'ERR_UNKNOWN_ERROR',
                             '[130600]cmdb:_SECRET_SERVICE_DATA_instance_access:error unknown: 操作无权限')
        name = self._name_of(path)
        exists = name in self.secrets
        if method == 'GET' and path.startswith(KV_DATA + '/'):
            return 404, '404 page not found'
        if method == 'GET' and '/key/' in path and name is not None:
            if not exists:
                return self._err(404, 100005, 'ERR_NOT_FOUND', '实例不存在或用户没有权限查看')
            key = path.rsplit('/key/', 1)[1]
            if key not in self.secrets[name]['data']:
                return self._err(404, 100005, 'ERR_NOT_FOUND', '该密钥不存在此key')
            return 200, {'code': 0, 'data': {'value': self.secrets[name]['data'][key]}}
        if method == 'GET' and name is not None:
            if not exists:
                return self._err(500, 500, 'ERR_UNKNOWN_ERROR', '实例不存在')
            return 200, {'code': 0, 'data': dict(self.secrets[name])}
        if self.fail_write and method in ('PUT', 'POST', 'DELETE'):
            return self._err(500, 500, 'ERR_UNKNOWN_ERROR', 'internal error')
        if method == 'PUT' and path.startswith(KV_DATA + '/'):
            if not exists:
                return self._err(500, 500, 'ERR_UNKNOWN_ERROR', '实例不存在')
            if not isinstance(body, dict) or 'data' not in body:
                return self._err(400, 100000, 'ERR_INVALID_ARGUMENT', '必填key data 不存在')
            self.secrets[name]['data'] = dict(body['data'])
            return 200, {'code': 0, 'data': {}}
        if method == 'PUT' and name is not None:
            # 全量更新（工具不应使用）：data 不传即清空
            if not exists:
                return self._err(500, 500, 'ERR_UNKNOWN_ERROR', '实例不存在')
            self.secrets[name]['data'] = dict((body or {}).get('data') or {})
            return 200, {'code': 0, 'data': {}}
        if method == 'POST' and path == KV:
            new_name = (body or {}).get('name')
            if new_name in self.secrets:
                return self._err(500, 500, 'ERR_UNKNOWN_ERROR',
                                 '[133126]batch create instance failed, code:300306, message:Duplicated index value, '
                                 'object_id:_SECRET_SERVICE_DATA, index_name: u&name: 已存在重复的实例')
            self.secrets[new_name] = {'name': new_name, 'alias': body.get('alias', ''),
                                      'description': body.get('description', ''),
                                      'category': body.get('category', ''),
                                      'data': dict(body.get('data') or {}),
                                      'metadata': {'instanceId': '6620d037d64dd'},
                                      'permission': {'readAuthorizers': [user]}}
            return 200, {'code': 0, 'data': {}}
        if method == 'DELETE' and path.startswith(DELETE + '/'):
            if not exists:
                return self._err(500, 500, 'ERR_UNKNOWN_ERROR', '实例不存在')
            del self.secrets[name]
            return 200, {'code': 0, 'data': {}}
        return 404, '404 page not found'

    def method_paths(self):
        return [(m, p) for m, p, _, _ in self.calls]


# ---------------------------------------------------------------------------
# 强制客户端证书的本地 HTTPS mock（传输层），把请求转给 FakeSecretStore
# ---------------------------------------------------------------------------
STATE = {'store': None, 'override': None}


class MtlsHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _handle(self, method):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length) if length else b''
        try:
            body = json.loads(raw.decode('utf-8')) if raw else None
        except ValueError:
            body = None
        store = STATE['store']
        result = STATE['override'](method, self.path) if STATE['override'] else None
        if result is None:
            result = store.handle(method, self.path, body, self.headers.get('user'))
        status, payload = result
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        chunk = text.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)

    def do_GET(self):
        self._handle('GET')

    def do_PUT(self):
        self._handle('PUT')

    def do_POST(self):
        self._handle('POST')

    def do_DELETE(self):
        self._handle('DELETE')


CERTS = {}


def _openssl(args, cwd):
    proc = subprocess.Popen(['openssl'] + args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _, err = proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError('openssl %s 失败: %s' % (args[0], err.decode('utf-8', 'replace')))


def make_certs(folder):
    """CA + 服务端证书（SAN=127.0.0.1）+ CA 签发的客户端证书 + 一张 CA 之外的自签客户端证书（非法）。"""
    _openssl(['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'ca.key', '-out', 'ca.cer',
              '-days', '2', '-subj', '/CN=e2e-ca'], folder)
    _openssl(['req', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'server.key', '-out', 'server.csr',
              '-subj', '/CN=localhost'], folder)
    with open(os.path.join(folder, 'ext.cnf'), 'w') as stream:
        stream.write('subjectAltName=IP:127.0.0.1,DNS:localhost\n')
    _openssl(['x509', '-req', '-in', 'server.csr', '-CA', 'ca.cer', '-CAkey', 'ca.key', '-CAcreateserial',
              '-out', 'server.cer', '-days', '2', '-extfile', 'ext.cnf'], folder)
    _openssl(['req', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'client.key', '-out', 'client.csr',
              '-subj', '/CN=e2e-client'], folder)
    _openssl(['x509', '-req', '-in', 'client.csr', '-CA', 'ca.cer', '-CAkey', 'ca.key', '-CAcreateserial',
              '-out', 'client.cer', '-days', '2'], folder)
    _openssl(['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'rogue.key', '-out', 'rogue.cer',
              '-days', '2', '-subj', '/CN=rogue-client'], folder)


def start_mtls_server():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(CERTS['server.cer'], CERTS['server.key'])
    context.verify_mode = ssl.CERT_REQUIRED          # 复刻 secret_service：不带（合法）客户端证书握不上手
    context.load_verify_locations(CERTS['ca.cer'])
    server = ThreadingHTTPServer(('127.0.0.1', 0), MtlsHandler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()
    return server, server.server_address[1]


# ---------------------------------------------------------------------------
# 测试基类：加载工具、隔离输入、收集输出与日志
# ---------------------------------------------------------------------------
class ToolCase(unittest.TestCase):
    def setUp(self):
        self.tool = load_tool()
        self.outputs = {}
        for name in INPUT_KEYS:
            self.tool.__dict__.pop(name, None)
        self.tool.PutStr = lambda key, value: self.outputs.__setitem__(key, value)   # 平台注入的输出函数
        self.logs = []

        class _Grab(logging.Handler):
            def emit(handler, record):
                self.logs.append(record.getMessage())
        self.handler = _Grab(level=logging.DEBUG)
        self.logger = logging.getLogger('host_password_change')       # logging 按名字缓存，各用例拿到的是同一个
        self.logger.addHandler(self.handler)
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False                                 # 不冒泡到根记录器，避免日志刷到测试输出

    def tearDown(self):
        self.logger.removeHandler(self.handler)
        self.logger.propagate = True

    def text_seen(self):
        """本次全部可见文本：输出参数 + 日志。"""
        return u'\n'.join([self._u(v) for v in self.outputs.values()] + self.logs)

    @staticmethod
    def _u(value):
        return value.decode('utf-8') if isinstance(value, bytes) else value

    @classmethod
    def exc_text(cls, error):
        return cls._u(error.args[0]) if error.args else u''

    def assert_no_secret(self, *secrets):
        text = self.text_seen()
        for secret in secrets:
            if not secret:
                continue
            self.assertNotIn(secret, text, '泄露了密码或其 base64：%r' % secret)
            self.assertNotIn(b64(secret), text, '泄露了密码的 base64：%r' % secret)


# ===========================================================================
# A. 纯函数
# ===========================================================================
class PasswordTests(ToolCase):
    def test_each_class_present_and_length(self):
        for level, size in ((u'低', 8), (u'中', 12), (u'高', 16)):
            alphabet = ''.join(self.tool.COMPLEXITY[level]['classes'])
            for _ in range(300):
                password = self.tool.generate_password(level)
                self.assertEqual(len(password), size)
                self.assertTrue(all(ch in alphabet for ch in password), '%s 出现档位外字符 %r' % (level, password))
                for pool in self.tool.COMPLEXITY[level]['classes']:
                    self.assertTrue(any(ch in pool for ch in password), '%s 缺少字符类 %r' % (level, pool))

    def test_not_constant(self):
        seen = set([self.tool.generate_password(u'高') for _ in range(50)])
        self.assertEqual(len(seen), 50)

    def test_custom_length(self):
        self.assertEqual(len(self.tool.generate_password(u'高', '0')), 16)
        self.assertEqual(len(self.tool.generate_password(u'高', '20')), 20)
        self.assertEqual(len(self.tool.generate_password(u'低', '9')), 9)
        self.assertEqual(len(self.tool.generate_password(u'中', '128')), 128)

    def test_rejects_bad_input(self):
        for level, length in ((u'超高', '0'), (u'高', '3'), (u'高', 'abc'), (u'高', '129'), (u'低', '-1')):
            with self.assertRaises(ValueError, msg='%s/%s 应报错' % (level, length)):
                self.tool.generate_password(level, length)

    def test_special_charset_has_no_shell_or_separator_chars(self):
        for ch in ' \'"\\/;&|<>`~$':
            self.assertNotIn(ch, self.tool.SPECIAL)


class RenderKeyTests(ToolCase):
    def test_default_template(self):
        self.assertEqual(self.tool.render_key(u'{ip}_{user}', '192.168.110.24', 'root'), '192_168_110_24_root')

    def test_ip_only(self):
        self.assertEqual(self.tool.render_key(u'{ip}', '10.0.0.8', 'oracle'), '10_0_0_8')

    def test_rejects_unknown_placeholder(self):
        with self.assertRaises(ValueError):
            self.tool.render_key(u'{ip}_{host}', '10.0.0.8', 'root')

    def test_rejects_illegal_key(self):
        with self.assertRaises(ValueError):
            self.tool.render_key(u'{user}@{ip}', '10.0.0.8', 'root')

    def test_rejects_non_ascii_like_backend(self):
        """密钥服务后端（Go 的 \\w）只认 ASCII：中文、带变音的字母都要在本地就拦下，不能等它去拒绝。"""
        for user in (u'管理员', u' José', u'tëst'):
            with self.assertRaises(ValueError, msg=user):
                self.tool.render_key(u'{ip}_{user}', '10.0.0.8', user)
        for name in (u'密码', u'pwdé'):
            self.assertIsNone(self.tool.NAME_RE.match(name), u'NAME_RE 不应放行 %s' % name)
        self.assertTrue(self.tool.KEY_RE.match('192_168_110_24_Administrator.01-a'))


class InstanceIpTests(ToolCase):
    def test_shapes(self):
        ip = self.tool._instance_ip
        self.assertEqual(ip({'ip': '1.2.3.4'}), '1.2.3.4')
        self.assertEqual(ip({'ip': '1.2.3.4,5.6.7.8'}), '1.2.3.4')
        self.assertEqual(ip({'instanceId': 'x', 'properties': {'ip': '1.2.3.4'}}), '1.2.3.4')
        self.assertEqual(ip('"1.2.3.4"'), '1.2.3.4')
        self.assertEqual(ip('[1.2.3.4]'), '1.2.3.4')
        self.assertEqual(ip({'name': 'no-ip'}), u'')

    def _agents(self, value):
        self.tool._AGENT_CONFIG_CACHE = (u'127.0.0.1', u'1888')
        self.tool.__dict__['@agents'] = value
        self.tool.EASYOPS_LOCAL_IP = ''

    def test_target_prefers_matching_local(self):
        self._agents([{'ip': '10.0.0.1'}, {'ip': '10.0.0.2'}])
        self.tool.EASYOPS_LOCAL_IP = '10.0.0.2'
        self.assertEqual(self.tool._target_ip(), '10.0.0.2')

    def test_target_falls_back_to_first(self):
        self._agents([{'ip': '10.0.0.1'}, {'ip': '10.0.0.2'}])
        self.assertEqual(self.tool._target_ip(), '10.0.0.1')

    def test_target_without_agents(self):
        self._agents(None)
        self.tool.EASYOPS_LOCAL_IP = '10.0.0.9'
        self.assertEqual(self.tool._target_ip(), '10.0.0.9')


class RedactTests(ToolCase):
    def test_value_map_is_redacted(self):
        body = {'name': 'password', 'data': {'k': b64('top-secret')}}
        text = json.dumps(self.tool._redact(body), ensure_ascii=False)
        self.assertNotIn(b64('top-secret'), text)
        self.assertIn('<redacted:%s>' % len(b64('top-secret')), text)

    def test_nested_secret_detail_is_redacted(self):
        detail = {'code': 0, 'data': {'name': 'password', 'alias': u'主机密码',
                                      'data': {'k': b64('top-secret')},
                                      'metadata': {'creator': 'easyops'},
                                      'permission': {'readAuthorizers': ['easyops', 'wwh']}}}
        out = self.tool._redact(detail)
        self.assertEqual(out['data']['name'], 'password')
        self.assertEqual(out['data']['metadata']['creator'], 'easyops')
        self.assertEqual(out['data']['data']['k'], u'<redacted:%s>' % len(b64('top-secret')))
        self.assertEqual(out['data']['permission'], u'<authorizers: 2>')

    def test_single_value_field(self):
        self.assertEqual(self.tool._redact({'data': {'value': b64('abc')}})['data']['value'], u'<redacted:4>')


class VerifyPasswordTests(ToolCase):
    OLD = crypt.crypt('old-password', '$6$abcdefgh$')

    def _new(self, password, prefix='$6$ijklmnop$'):
        return crypt.crypt(password, prefix)

    def test_sha512_match(self):
        new = self._new('New#Pass1')
        state, how, detail = self.tool.verify_password('New#Pass1', new, self.OLD)
        self.assertEqual((state, how), (self.tool.VERIFY_OK, u'密码反算'))
        self.assertIn(u'一致', detail)

    def test_sha512_mismatch(self):
        new = self._new('New#Pass1')
        state, how, detail = self.tool.verify_password('Other#Pass1', new, self.OLD)
        self.assertEqual((state, how), (self.tool.VERIFY_MISMATCH, u'密码反算'))
        self.assertIn(u'不一致', detail)

    def test_yescrypt_match(self):
        new = crypt.crypt('New#Pass1', '$y$j9T$abcdefgh$')
        if new.startswith('*0'):
            self.skipTest('本机 libcrypt 不支持 yescrypt')
        self.assertEqual(self.tool.verify_password('New#Pass1', new, self.OLD)[0], self.tool.VERIFY_OK)

    def test_rounds_salt_keeps_salt(self):
        new = crypt.crypt('New#Pass1', '$6$rounds=5000$abcdefgh$')
        self.assertEqual(self.tool._crypt_salt(new), '$6$rounds=5000$abcdefgh$')
        self.assertEqual(self.tool.verify_password('New#Pass1', new, self.OLD)[0], self.tool.VERIFY_OK)

    def test_unsupported_type_only_changed(self):
        new = '$argon2id$v=19$m=65536,t=2,p=1$abc$hash'
        self.assertEqual(self.tool.verify_password('x', new, self.OLD)[0], self.tool.VERIFY_CHANGED)
        # bcrypt：glibc 对它可能返回格式合法但不相等的值，必须按类型白名单排除，不能误判为不一致
        new = '$2b$12$abcdefghijklmnopqrstuvOqAGTq6hHcHdnJmH9LFoIin6GHYqLKaa'
        self.assertEqual(self.tool.verify_password('x', new, self.OLD)[0], self.tool.VERIFY_CHANGED)

    def test_unreliable_types_never_call_crypt(self):
        """白名单之外（bcrypt / argon2 / scrypt）一律不调 crypt：一旦调用就可能拿到「格式合法但不相等」的返回值，
        把已经改成功的密码误判成不一致。用假的 crypt 记录调用——真实 libcrypt 对不认识的类型多返回 *0，
        靠真实返回值测不出「白名单是否生效」。"""
        calls = []

        class FakeCrypt(object):
            @staticmethod
            def crypt(password, salt):
                calls.append(salt)
                return 'looks-valid-but-not-equal'
        original = self.tool._crypt
        try:
            self.tool._crypt = FakeCrypt
            for new in ('$2b$12$abcdefghijklmnopqrstuvOqAGTq6hHcHdnJmH9LFoIin6GHYqLKaa',   # bcrypt
                        '$2a$10$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ01234',     # bcrypt
                        '$argon2id$v=19$m=65536,t=2,p=1$abc$hash',                           # argon2
                        '$7$C6..../....Salty$hash',                                          # scrypt
                        '$scrypt$ln=16,r=8,p=1$abcdefghijklmnopqrstuvwxyz$hash'):            # scrypt(libxcrypt)
                state, how, detail = self.tool.verify_password('x', new, self.OLD)
                self.assertEqual((state, how), (self.tool.VERIFY_CHANGED, u'变化对比'), new[:10])
                self.assertIn(u'无法在本机可靠反算', detail)
            self.assertEqual(calls, [], '不可靠的哈希类型不应调用 crypt')
            # 白名单内的类型会调用，并按结果判定
            self.assertEqual(self.tool.verify_password('x', '$6$ijklmnop$hash', self.OLD)[0],
                             self.tool.VERIFY_MISMATCH)
            self.assertEqual(calls, ['$6$ijklmnop$'])
        finally:
            self.tool._crypt = original

    def test_unchanged_states(self):
        self.assertEqual(self.tool.verify_password('x', self.OLD, self.OLD)[0], self.tool.VERIFY_UNCHANGED)
        self.assertEqual(self.tool.verify_password('x', None, self.OLD)[0], self.tool.VERIFY_UNCHANGED)
        self.assertEqual(self.tool.verify_password('x', '!' + self._new('x'), self.OLD)[0], self.tool.VERIFY_UNCHANGED)

    def test_without_crypt_module(self):
        new = self._new('New#Pass1')
        original = self.tool._crypt
        try:
            self.tool._crypt = None
            self.assertEqual(self.tool.verify_password('New#Pass1', new, self.OLD)[0], self.tool.VERIFY_CHANGED)
        finally:
            self.tool._crypt = original

    def test_salt_prefixes(self):
        self.assertEqual(self.tool._crypt_salt('$1$ab$rest'), '$1$ab$')
        self.assertEqual(self.tool._crypt_salt('$y$j9T$abc$rest'), '$y$j9T$abc$')
        self.assertEqual(self.tool._crypt_salt('ab12345678901'), 'ab')


class MiscTests(ToolCase):
    def test_api_error_not_found(self):
        cls = self.tool.SecretAPIError
        self.assertTrue(cls(404, 100005, u'实例不存在或用户没有权限查看', '/x').not_found)
        self.assertTrue(cls(500, 500, u'实例不存在', '/x').not_found)
        self.assertFalse(cls(500, 500, u'[130600]cmdb:…操作无权限', '/x').not_found)
        self.assertFalse(cls(400, 100000, u'data不合法', '/x').not_found)

    def test_find_cert_explicit_dir(self):
        folder = tempfile.mkdtemp(dir=_tmp_base())
        try:
            for name in ('client.cer', 'client.key'):
                open(os.path.join(folder, name), 'w').close()
            cert, key = self.tool._find_cert(folder)
            self.assertEqual((cert, key), (os.path.join(folder, 'client.cer'), os.path.join(folder, 'client.key')))
        finally:
            for name in ('client.cer', 'client.key'):
                os.remove(os.path.join(folder, name))
            os.rmdir(folder)

    def test_find_cert_explicit_dir_missing_key(self):
        folder = tempfile.mkdtemp(dir=_tmp_base())
        try:
            open(os.path.join(folder, 'client.cer'), 'w').close()
            with self.assertRaises(RuntimeError) as caught:
                self.tool._find_cert(folder)
            # 报错列出找过的目录，方便确认「证书目录」参数有没有生效
            self.assertIn(u'已找过的目录', self.exc_text(caught.exception))
            self.assertIn(folder, self.exc_text(caught.exception))
        finally:
            os.remove(os.path.join(folder, 'client.cer'))
            os.rmdir(folder)

    def test_find_cert_default_dirs(self):
        original = list(self.tool.CERT_DIRS)
        folder = tempfile.mkdtemp(dir=_tmp_base())
        try:
            for name in ('client.cer', 'client.key'):
                open(os.path.join(folder, name), 'w').close()
            self.tool.CERT_DIRS = [folder]
            self.assertEqual(self.tool._find_cert('')[0], os.path.join(folder, 'client.cer'))
            self.tool.CERT_DIRS = []
            with self.assertRaises(RuntimeError):
                self.tool._find_cert('')
        finally:
            self.tool.CERT_DIRS = original
            for name in ('client.cer', 'client.key'):
                os.remove(os.path.join(folder, name))
            os.rmdir(folder)


# ===========================================================================
# A2. Linux 主机侧：直接执行真实函数（认证源解析、本地账户检查、shadow 解析、chpasswd 调用）
#     这里只替换「系统给不出的东西」（文件路径、pwd 查询、子进程），被测逻辑本身必须是真实的——
#     1.0.0 的 nsswitch bug 就是因为流程测试把整段检查换成了假实现才漏掉的。
# ===========================================================================
class _FakeStream(object):
    def __init__(self, data=b''):
        self._buf = io.BytesIO(data)
        self.written = b''            # 流关闭后仍可读到的写入内容

    def write(self, data):
        self.written += data
        return self._buf.write(data)

    def read(self):
        return self._buf.read()

    def close(self):
        self.closed = True
        self._buf.close()


class _FakeProc(object):
    def __init__(self, rc=0, out=b'', err=b'', never_exits=False):
        self.stdin = _FakeStream()
        self.stdout = _FakeStream(out)
        self.stderr = _FakeStream(err)
        self.returncode = None if never_exits else rc
        self.killed = False
        self.waited = False

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self):
        self.waited = True


class _FakeSubprocess(object):
    PIPE = 'PIPE'

    def __init__(self, proc=None, error=None):
        self.proc, self.error, self.calls = proc, error, []

    def Popen(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        if self.error is not None:
            raise self.error
        return self.proc


class _FakeTime(object):
    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += 20.0          # 每等一次相当于过了 20 秒


def _no_such_user(user):
    raise KeyError(user)


class _Entry(tuple):
    """pwd 条目的替身，字段顺序同 pwd.struct_passwd（name, passwd, uid, gid, gecos, dir, shell）。"""
    def __new__(cls, name, uid, gid, home, shell):
        return tuple.__new__(cls, (name, 'x', uid, gid, '', home, shell))


def _entry_from_line(line):
    fields = line.rstrip('\n').split(':')
    return _Entry(fields[0], int(fields[2]), int(fields[3]), fields[5], fields[6])


def _resolve_like_files(path):
    """假的系统解析（相当于只有 files 源）：按给定的 passwd 文件返回条目；没有这个用户抛 KeyError。"""
    def resolve(user):
        with open(path) as stream:
            for line in stream:
                if line.split(':', 1)[0] == user:
                    return _entry_from_line(line)
        raise KeyError(user)
    return resolve


class LinuxHostTests(ToolCase):
    REAL_LINE = 'passwd:     files sss\n'        # 现网 /etc/nsswitch.conf 的真实形态（库名后面带冒号）

    def setUp(self):
        ToolCase.setUp(self)
        self.tmp = tempfile.mkdtemp(dir=_tmp_base())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.tool._is_windows = lambda: False
        self.remote = {}                             # 由集中认证解析出来的账户 {用户名: _Entry}，优先于本地文件
        self.tool._pwnam = self.resolve              # pwd 是 C 模块，改不了它本身，用假的系统解析替代

    def resolve(self, user):
        """假的系统解析：先查「集中认证」，再按本地 passwd 文件（相当于 nsswitch 的 files 源）。"""
        if user in self.remote:
            return self.remote[user]
        return _resolve_like_files(self.tool.ETC_PASSWD)(user)

    def _file(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, 'w') as stream:
            stream.write(text)
        return path

    def _nsswitch(self, text):
        self.tool.NSSWITCH_CONF = self._file('nsswitch.conf', text)

    # ---- nsswitch 解析 ----
    def test_sources_real_file_shape(self):
        self._nsswitch(self.REAL_LINE)
        self.assertEqual(self.tool._passwd_sources(), ['files', 'sss'])

    def test_sources_variants(self):
        cases = [
            ('passwd:files\n', ['files']),
            ('passwd: sss files\n', ['sss', 'files']),
            ('passwd:  files [UNAVAIL=continue] sss\n', ['files', 'sss']),
            ('passwd: files [NOTFOUND=return] systemd\n', ['files', 'systemd']),
            ('passwd: compat systemd\n', ['compat', 'systemd']),
            ('  passwd:   files  \n', ['files']),
            ('passwd: files # 注释\n', ['files']),
            ('# passwd: ldap\n', ['files']),
            ('hosts: files dns\n', ['files']),
            ('passwdd: ldap\n', ['files']),
            ('passwd_compat: files\n', ['files']),
            ('\n\n', ['files']),
            ('', ['files']),
        ]
        for text, expected in cases:
            self._nsswitch(text)
            self.assertEqual(self.tool._passwd_sources(), expected, repr(text))

    def test_sources_missing_file_means_files(self):
        self.tool.NSSWITCH_CONF = os.path.join(self.tmp, 'no-such-nsswitch.conf')
        self.assertEqual(self.tool._passwd_sources(), ['files'])

    def test_sources_unreadable_is_unknown(self):
        self.tool.NSSWITCH_CONF = self.tmp                 # 目录读不了（不是「文件不存在」）
        self.assertIsNone(self.tool._passwd_sources())

    # ---- 本地账户检查（真实实现）----
    def _account(self, nsswitch_text=REAL_LINE, in_passwd=True):
        self.tool.ETC_PASSWD = self._file('passwd', 'root:x:0:0:root:/root:/bin/bash\n'
                                          + ('test:x:1006:1006::/home/test:/bin/bash\n' if in_passwd else ''))
        self._nsswitch(nsswitch_text)

    def test_check_passes_on_real_file_shape(self):
        self._account()
        notes = self.tool.check_local_user('test')
        self.assertEqual(len(notes), 1)
        self.assertIn(u'是本机本地账户', notes[0])
        self.assertIn(u'uid=1006', notes[0])
        self.assertIn(u'认证源 files sss', notes[0])           # 通过时也带回解析依据与认证源，写进检查明细

    def test_check_passes_when_central_auth_comes_first(self):
        """10.61.254.7 的场景：nsswitch 写作「sss files」，本地账户照样解析到本地条目——必须放行。"""
        self._account('passwd:     sss files systemd\n')
        notes = self.tool.check_local_user('test')
        self.assertEqual(len(notes), 2)
        self.assertTrue(notes[0].startswith(u'是本机本地账户'))
        self.assertIn(u'认证源 sss files systemd', notes[0])
        self.assertIn(u'本机认证源以「sss」开头', notes[1])       # 报告里如实注明认证源顺序

    def test_check_fails_when_remote_account_shadows_local_one(self):
        """本地与集中认证里有同名账户，而系统解析到的是集中认证那条：登录不用本地密码，必须拒绝。"""
        self._account('passwd:     sss files\n')
        self.remote['test'] = _Entry('test', 4321, 4321, '/home/test', '/bin/bash')
        with self.assertRaises(ValueError) as caught:
            self.tool.check_local_user('test')
        text = self.exc_text(caught.exception)
        self.assertIn(u'集中认证里的同名账户', text)
        self.assertIn(u'uid 1006', text)
        self.assertIn(u'uid 4321', text)

    def test_shadowing_is_detected_even_when_uid_matches(self):
        """uid 相同但家目录不同：同样是另一条账户，不能只比 uid。"""
        self._account('passwd: sss files\n')
        self.remote['test'] = _Entry('test', 1006, 1006, '/remote/home/test', '/bin/bash')
        with self.assertRaises(ValueError) as caught:
            self.tool.check_local_user('test')
        self.assertIn(u'集中认证里的同名账户', self.exc_text(caught.exception))

    def test_check_passes_when_nsswitch_has_no_passwd_line_or_no_file(self):
        self._account('hosts: files dns\n')
        notes = self.tool.check_local_user('test')
        self.assertEqual(len(notes), 1)                              # 默认按 files 解析，不需要额外提示
        self.tool.NSSWITCH_CONF = os.path.join(self.tmp, 'no-such-nsswitch.conf')
        self.tool.check_local_user('test')

    def test_check_passes_when_nsswitch_unreadable(self):
        """读不到 nsswitch 不影响判断（看的是系统解析结果）；报告里如实注明。"""
        self._account()
        self.tool.NSSWITCH_CONF = self.tmp
        notes = self.tool.check_local_user('test')
        self.assertEqual(len(notes), 1)
        self.assertIn(u'读不到', notes[0])

    def test_check_passes_with_compat(self):
        self._account('passwd:     compat\n')
        notes = self.tool.check_local_user('test')
        self.assertEqual(len(notes), 1)                              # compat 也是本地认证，不提示

    def test_check_fails_when_user_only_exists_in_central_auth(self):
        self._account(in_passwd=False)
        self.remote['test'] = _Entry('test', 4321, 4321, '/home/test', '/bin/bash')
        with self.assertRaises(ValueError) as caught:
            self.tool.check_local_user('test')
        text = self.exc_text(caught.exception)
        self.assertIn(u'不在本机', text)
        self.assertIn(u'集中认证', text)

    def test_check_fails_when_system_cannot_see_local_user(self):
        """/etc/passwd 里有，但认证源里没有 files（系统解析不到它）：登录用不到本地密码。"""
        self._account('passwd:     sss\n')
        self.tool._pwnam = _no_such_user
        with self.assertRaises(ValueError) as caught:
            self.tool.check_local_user('test')
        text = self.exc_text(caught.exception)
        self.assertIn(u'解析不到它', text)
        self.assertIn(u'（sss）', text)

    def test_check_fails_when_system_does_not_know_user(self):
        self._account(in_passwd=False)
        self.tool._pwnam = _no_such_user
        with self.assertRaises(ValueError) as caught:
            self.tool.check_local_user('test')
        self.assertIn(u'不存在', self.exc_text(caught.exception))

    def test_check_fails_when_passwd_file_unreadable(self):
        """读不了 /etc/passwd 就无从判断账户是否在本机：必须停下，不能放行。"""
        self._account()
        self.tool.ETC_PASSWD = self.tmp                             # 目录：读不了
        with self.assertRaises(ValueError) as caught:
            self.tool.check_local_user('test')
        text = self.exc_text(caught.exception)
        self.assertIn(u'读不到或无法解析', text)
        self.assertIn(u'无法确认账户是否在本机', text)

    def test_check_fails_when_user_lookup_raises(self):
        def broken(user):
            raise OSError('NSS backend unavailable')
        self._account()
        self.tool._pwnam = broken
        with self.assertRaises(ValueError) as caught:
            self.tool.check_local_user('test')
        self.assertIn(u'无法确认账户来源', self.exc_text(caught.exception))

    def test_check_fails_on_invalid_user_name(self):
        self._account()
        for bad in ('Bad User!', 'ro.ot', '', 'a' * 40, '1abc', 'test ', '-test'):
            with self.assertRaises(ValueError, msg=bad) as caught:
                self.tool.check_local_user(bad)
            self.assertIn(u'不合法', self.exc_text(caught.exception))

    def test_dispatch_uses_linux_branch(self):
        self.tool.check_local_user_windows = lambda user: [u'来自 windows 分支']
        self._account()
        self.assertTrue(self.tool.check_local_user('test')[0].startswith(u'是本机本地账户'))   # Linux 分支的说明，不会走 Windows 分支

    # ---- shadow 解析（回退到直接读文件的分支）----
    def test_shadow_entry_from_file(self):
        self.tool.spwd = None                       # 强制走「直接解析 /etc/shadow」的回退分支
        self.tool.ETC_SHADOW = self._file('shadow', 'root:$6$abc$hash:19000:0:99999:7:::\n'
                                          'locked:!$6$abc$hash:19000:0:99999:7:::\n')
        self.assertEqual(self.tool._shadow_entry('root'), '$6$abc$hash')
        self.assertEqual(self.tool._shadow_entry('locked'), '!$6$abc$hash')
        self.assertIsNone(self.tool._shadow_entry('nobody'))

    def test_shadow_entry_missing_file(self):
        self.tool.spwd = None
        self.tool.ETC_SHADOW = os.path.join(self.tmp, 'no-such-shadow')
        self.assertIsNone(self.tool._shadow_entry('root'))

    def test_shadow_entry_reads_both_python_field_names(self):
        # Python 2 的 spwd 条目叫 sp_pwd，Python 3 叫 sp_pwdp（agent 是 2.7，本地是 3.x）
        class _FakeSpwd(object):
            def __init__(self, entry):
                self.entry = entry

            def getspnam(self, user):
                return self.entry

        class _Entry(object):
            pass
        entry = _Entry()
        entry.sp_pwd = 'py2-value'
        self.tool.spwd = _FakeSpwd(entry)
        self.assertEqual(self.tool._shadow_entry('root'), 'py2-value')
        entry = _Entry()
        entry.sp_pwdp = 'py3-value'
        self.tool.spwd = _FakeSpwd(entry)
        self.assertEqual(self.tool._shadow_entry('root'), 'py3-value')

    def test_identity_text(self):
        self.assertTrue(self.tool._identity_text().startswith(u'uid=%s，用户 ' % os.geteuid()))
        # agent 以 root 运行时通常没有 USER 这类环境变量：按 uid 反查，不显示成「（未取到用户名）」
        saved = dict((k, os.environ.pop(k)) for k in ('USER', 'LOGNAME') if k in os.environ)
        try:
            expected = self.tool.pwd.getpwuid(os.geteuid()).pw_name
            self.assertEqual(self.tool._identity_text(), u'uid=%s，用户 %s' % (os.geteuid(), expected))
        finally:
            os.environ.update(saved)
        self.tool._is_windows = lambda: True
        self.assertTrue(self.tool._identity_text().startswith(u'Windows 账户 '))

    def test_advice_matches_common_failures(self):
        advice = self.tool._advice
        self.assertIn(u'合法的账户名', advice(u'系统用户名「A B」不合法（须匹配 …）'))
        self.assertIn(u'已经有的账户名', advice(u'用户「x」不存在'))
        central = u'这个账户由 LDAP/AD 等集中认证提供或被其同名账户覆盖'
        self.assertIn(central, advice(u'用户「x」不在本机 /etc/passwd 里，由 LDAP 等集中认证提供——登录密码在目录服务器上，改本地密码不会生效，不处理'))
        self.assertIn(central, advice(u'用户「x」在本机 /etc/passwd 里（uid 1006），但系统解析到的是集中认证里的同名账户（uid 4321）——登录用的是集中认证的密码，不处理'))
        self.assertIn(u'nsswitch 配置', advice(u'用户「x」在本机 /etc/passwd 里，但系统按当前认证源（sss）解析不到它——登录用不到本地密码，不处理'))
        self.assertIn(u'/etc/passwd 可读', advice(u'读不到或无法解析 /etc/passwd：[Errno 21] Is a directory，无法确认账户是否在本机，不处理'))
        self.assertIn(u'「证书目录」', advice(u'找不到密钥服务的客户端证书与私钥。已找过的目录（需同时含 client.cer 与 client.key）：/a'))
        self.assertIn(u'白名单', advice(u'密钥服务返回 HTTP 500 code=500：操作无权限'))
        self.assertIn(u'密钥服务地址可达', advice(u'密钥服务返回 HTTP 500 code=500：database unavailable'))
        self.assertEqual(advice(u'别的原因'), u'')

    def test_current_hash_is_none_on_windows(self):
        self.tool._shadow_entry = lambda user: self.fail(u'Windows 上不应去读 shadow')
        self.tool._is_windows = lambda: True
        self.assertIsNone(self.tool._current_hash('root'))

    # ---- chpasswd 调用（真实的 change_password_linux，只替换子进程）----
    def test_chpasswd_gets_password_on_stdin_never_in_argv(self):
        fake = _FakeSubprocess(_FakeProc())
        self.tool.subprocess = fake
        ok, detail = self.tool.change_password_linux('root', 'Secr#t-Pass1')
        self.assertEqual((ok, detail), (True, u''))
        argv, kwargs = fake.calls[0]
        self.assertEqual(argv, ['chpasswd'])                                   # 命令行里没有密码
        self.assertNotIn('Secr#t-Pass1', repr(fake.calls))
        self.assertEqual(fake.proc.stdin.written, b'root:Secr#t-Pass1\n')                # 密码只经 stdin
        self.assertEqual(kwargs['stdin'], 'PIPE')
        self.assertNotIn('Secr#t-Pass1', self.text_seen())

    def test_chpasswd_nonzero_exit_is_reported(self):
        self.tool.subprocess = _FakeSubprocess(_FakeProc(rc=1, err=b'chpasswd: (root) pam_chauthtok() failed:\n'
                                                                  b'password not accepted\n'))
        ok, detail = self.tool.change_password_linux('root', 'Secr#t-Pass1')
        self.assertEqual(ok, False)
        self.assertIn(u'退出码 1', detail)
        self.assertIn(u'pam_chauthtok', detail)
        self.assertNotIn('Secr#t-Pass1', detail)

    def test_chpasswd_start_failure(self):
        self.tool.subprocess = _FakeSubprocess(error=OSError(2, 'No such file or directory'))
        ok, detail = self.tool.change_password_linux('root', 'Secr#t-Pass1')
        self.assertEqual((ok, detail), (False, u'无法启动 chpasswd：[Errno 2] No such file or directory'))

    def test_chpasswd_timeout_kills_process(self):
        proc = _FakeProc(never_exits=True)
        self.tool.subprocess = _FakeSubprocess(proc)
        self.tool.time = _FakeTime()
        ok, detail = self.tool.change_password_linux('root', 'Secr#t-Pass1')
        self.assertEqual(ok, False)
        self.assertIn(u'未结束', detail)
        self.assertTrue(proc.killed and proc.waited)

    def test_change_password_dispatches_to_linux(self):
        self.tool.change_password_windows = lambda user, password: self.fail(u'Linux 主机不应走 Windows 分支')
        self.tool.subprocess = _FakeSubprocess(_FakeProc())
        self.assertEqual(self.tool.change_password('root', 'x'), (True, u''))

    def test_admin_check_on_linux_uses_geteuid(self):
        self.tool._win_is_admin = lambda: self.fail(u'Linux 主机不应调用 Windows 接口')
        self.assertEqual(self.tool._is_admin(), os.geteuid() == 0)
        self.assertEqual(self.tool._admin_requirement(), u'root')


# ===========================================================================
# B. mTLS HTTP 层（真实 TLS 握手，两条实现路径）
# ===========================================================================
class MtlsHttpTests(ToolCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.mkdtemp(prefix='hpc-certs-', dir=_tmp_base())
        make_certs(folder)
        for name in ('ca.cer', 'server.cer', 'server.key', 'client.cer', 'client.key', 'rogue.cer', 'rogue.key'):
            CERTS[name] = os.path.join(folder, name)
        cls.server, port = start_mtls_server()
        cls.port = port
        cls.cert_dir = os.path.dirname(CERTS['ca.cer'])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.cert_dir, ignore_errors=True)

    def setUp(self):
        ToolCase.setUp(self)
        self.store = FakeSecretStore(data={'192_168_110_24_root': 'old-pass'})
        STATE['store'] = self.store
        STATE['override'] = None
        self.cert, self.key = CERTS['client.cer'], CERTS['client.key']
        self.tool.EASYOPS_SECRET_HOST = '127.0.0.1:%s' % self.port
        self.tool.EASYOPS_ORG, self.tool.EASYOPS_USER = '1888', 'easyops'
        self.saved_requests = self.tool.requests

    def tearDown(self):
        self.tool.requests = self.saved_requests
        STATE['override'] = None
        ToolCase.tearDown(self)

    def _paths(self):
        return ['requests', 'stdlib']

    def _use(self, path):
        self.tool.requests = self.saved_requests if path == 'requests' else None

    def test_read_and_not_found(self):
        for path in self._paths():
            self._use(path)
            secret = self.tool.secret_get('password', self.cert, self.key)
            self.assertEqual(secret['name'], 'password')
            self.assertEqual(self.tool._unb64(secret['data']['192_168_110_24_root']), 'old-pass')
            self.assertIsNone(self.tool.secret_get('no-such', self.cert, self.key))

    def test_rogue_client_cert_rejected_at_tls_layer(self):
        for path in self._paths():
            self._use(path)
            with self.assertRaises(Exception) as caught:
                self.tool.secret_get('password', CERTS['rogue.cer'], CERTS['rogue.key'])
            self.assertNotIsInstance(caught.exception, self.tool.SecretAPIError)
            self.assertNotIsInstance(caught.exception, AssertionError)

    def test_missing_cert_files_raise(self):
        for path in self._paths():
            self._use(path)
            with self.assertRaises(Exception) as caught:
                self.tool.secret_get('password', '/no/such/cert.pem', '/no/such/key.pem')
            self.assertNotIsInstance(caught.exception, self.tool.SecretAPIError)

    def test_error_status_raises_api_error(self):
        for path in self._paths():
            self._use(path)
            with self.assertRaises(self.tool.SecretAPIError) as caught:
                self.tool.secret_read_value('password', 'no-such-key', self.cert, self.key)
            self.assertEqual((caught.exception.status, caught.exception.not_found), (404, True))
            self.store.deny = True
            try:
                with self.assertRaises(self.tool.SecretAPIError) as denied:
                    self.tool.secret_get('password', self.cert, self.key)
                self.assertEqual(denied.exception.status, 500)
                self.assertIn('操作无权限', self._u(denied.exception.message))
                self.assertFalse(denied.exception.not_found)
            finally:
                self.store.deny = False

    def test_business_code_error_raises(self):
        STATE['override'] = lambda method, p: (200, {'code': 100000, 'error': 'data不合法'})
        for path in self._paths():
            self._use(path)
            with self.assertRaises(self.tool.SecretAPIError) as caught:
                self.tool.secret_get('password', self.cert, self.key)
            self.assertEqual((caught.exception.status, caught.exception.code), (200, 100000))

    def test_write_merges_then_restore(self):
        for path in self._paths():
            self._use(path)
            self.store = FakeSecretStore(data={'a': '1', 'b': '2'})
            STATE['store'] = self.store
            existing = self.tool.secret_get('password', self.cert, self.key)
            done, old = self.tool.secret_write('password', 'c', b64('3'), existing, self.cert, self.key,
                                               {'alias': 'x', 'description': 'y', 'category': 'z'})
            self.assertEqual((done, sorted(old)), ('updated', ['a', 'b']))
            after = self.tool.secret_get('password', self.cert, self.key)['data']
            self.assertEqual(sorted(after), ['a', 'b', 'c'])          # 保留了原有 key
            self.assertEqual(self.tool._unb64(after['c']), '3')
            self.assertEqual(self.tool.secret_read_value('password', 'c', self.cert, self.key), b64('3'))
            self.assertEqual(self.tool.secret_rollback('password', 'c', b64('3'), None, self.cert, self.key), [])
            self.assertEqual(sorted(self.tool.secret_get('password', self.cert, self.key)['data']), ['a', 'b'])

    def test_create_then_restore_deletes(self):
        for path in self._paths():
            self._use(path)
            self.store = FakeSecretStore()
            STATE['store'] = self.store
            done, old = self.tool.secret_write('new-secret', 'k', b64('v'), None, self.cert, self.key,
                                               {'alias': u'别名', 'description': u'描述', 'category': u'OS系统'})
            self.assertEqual((done, old), ('created', None))
            created = self.store.secrets['new-secret']
            self.assertEqual((created['alias'], created['description'], created['category']), (u'别名', u'描述', u'OS系统'))
            self.assertEqual(self.tool.secret_read_value('new-secret', 'k', self.cert, self.key), b64('v'))
            self.assertEqual(self.tool.secret_rollback('new-secret', 'k', b64('v'), None, self.cert, self.key), [])
            self.assertIsNone(self.tool.secret_get('new-secret', self.cert, self.key))

    def test_restore_failure_is_reported_not_raised(self):
        self._use('requests')
        store = FakeSecretStore(data={'a': '1'})
        STATE['store'] = store
        existing = self.tool.secret_get('password', self.cert, self.key)
        done, old = self.tool.secret_write('password', 'c', b64('3'), existing, self.cert, self.key, {})
        store.fail_write = True
        errors = self.tool.secret_rollback('password', 'c', b64('3'), None, self.cert, self.key)
        self.assertEqual(len(errors), 1)
        self.assertIn(u'撤销本次对 key c 的改动失败', errors[0])

    def test_never_calls_full_update_endpoint(self):
        for path in self._paths():
            self._use(path)
            existing = self.tool.secret_get('password', self.cert, self.key)
            self.tool.secret_write('password', 'k', b64('x'), existing, self.cert, self.key, {})
        self.assertEqual([p for m, p in self.store.method_paths() if m == 'PUT' and p.startswith(KV + '/')], [])

    def test_request_headers_and_body(self):
        self._use('requests')
        self.tool.secret_get('password', self.cert, self.key)
        method, p, body, user = self.store.calls[-1]
        self.assertEqual((method, p, user), ('GET', KV + '/password', 'easyops'))

    def test_logs_are_redacted(self):
        self._use('stdlib')
        existing = self.tool.secret_get('password', self.cert, self.key)
        self.tool.secret_write('password', 'new', b64('Brand#New1'), existing, self.cert, self.key, {})
        self.tool.secret_read_value('password', 'new', self.cert, self.key)
        self.assertIn('[secret]', u'\n'.join(self.logs))          # DEBUG 下确实打了交互日志
        self.assert_no_secret('old-pass', 'Brand#New1')


# ===========================================================================
# C. 主流程（Linux 主机）
#    密钥服务换成内存实现、子进程与 shadow 读写换成假的最底层；账户检查、校验、分派、回滚都走真实代码。
# ===========================================================================
class _HostFake(object):
    """Linux 主机侧的替身：真实的 /etc/passwd、/etc/nsswitch.conf 文件 + 假的 pwd 查询、shadow 表、chpasswd。"""

    def __init__(self, case, tool, tmp):
        self.case, self.tool = case, tool
        self.shadow = {'root': MainFlowTests.OLD_HASH, 'locked': '!' + MainFlowTests.OLD_HASH}
        self.chpasswd = {'fail': False, 'no_effect': False, 'calls': []}
        self.local_users = ['root:x:0:0:root:/root:/bin/bash', 'locked:x:1000:1000::/home/locked:/bin/bash']
        self.remote_users = {}                         # 由集中认证解析出来的账户 {用户名: _Entry}，优先于本地文件
        self.auth_sources = ['files', 'sss']           # 现网形态：本地文件优先
        self.admin = True
        self.nsswitch_path = os.path.join(tmp, 'nsswitch.conf')
        self.tool.ETC_PASSWD = os.path.join(tmp, 'passwd')
        self.tool.NSSWITCH_CONF = self.nsswitch_path
        self.tool._is_windows = lambda: False
        self.tool._pwnam = self.resolve
        self.tool._is_admin = lambda: self.admin
        self.tool._shadow_entry = lambda user: self.shadow.get(user)
        self.tool.change_password_linux = self.fake_change   # 真实的 chpasswd 调用在 LinuxHostTests 里测过

    def sync(self):
        """把用例改过的账户表、认证源写进 passwd / nsswitch 文件（auth_sources 为 None = 没有 passwd 行）。"""
        text = '' if self.auth_sources is None else 'passwd:     %s\n' % ' '.join(self.auth_sources)
        with open(self.nsswitch_path, 'w') as stream:
            stream.write(text)
        with open(self.tool.ETC_PASSWD, 'w') as stream:
            stream.write(''.join(line + '\n' for line in self.local_users))

    def resolve(self, user):
        """假的系统解析：先查「集中认证」，再按本地账户表（相当于 files 源）。"""
        if user in self.remote_users:
            return self.remote_users[user]
        for line in self.local_users:
            if line.split(':', 1)[0] == user:
                return _entry_from_line(line)
        raise KeyError(user)

    def fake_change(self, user, password):
        self.chpasswd['calls'].append((user, password))
        if self.chpasswd['fail']:
            return False, u'chpasswd 退出码 1：Authentication failure'
        if not self.chpasswd['no_effect']:
            self.shadow[user] = crypt.crypt(password, '$6$qrstuvwxyz$')
        return True, u''


class MainFlowTests(ToolCase):
    OLD_HASH = crypt.crypt('old-pass', '$6$abcdefgh$')

    def setUp(self):
        ToolCase.setUp(self)
        tmp = tempfile.mkdtemp(dir=_tmp_base())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.host = self._make_host(tmp)
        self.store = FakeSecretStore(data={'192_168_110_24_app': 'old-pass'})
        self.shadow, self.chpasswd = self.host.shadow, self.host.chpasswd
        tool = self.tool

        def fake_http(method, path, body=None, cert=None, key=None):
            """替代真实 mTLS 传输：把内存密钥库的结果按 _http_mtls 的规则返回或抛 SecretAPIError。"""
            status, payload = self.store.handle(method, path, body, 'easyops')
            if status >= 400:
                raise tool.SecretAPIError(status, payload.get('code') if isinstance(payload, dict) else '',
                                          payload.get('error') if isinstance(payload, dict) else payload, path)
            return payload
        tool._http_mtls = fake_http
        tool._find_cert = lambda cert_dir: ('/fake/conf/ssl/client.cer', '/fake/conf/ssl/client.key')
        tool._secret_base = lambda: '192.168.110.24:8154'
        tool._target_ip = lambda: '192.168.110.24'
        tool.generate_password = lambda level, length='0': FIXED_PASSWORD
        self.events = []
        for name in ('secret_write', 'secret_read_value', 'secret_rollback'):
            original = getattr(tool, name)

            def wrap(fn, label):
                def inner(*args, **kwargs):
                    self.events.append(label)
                    return fn(*args, **kwargs)
                return inner
            setattr(tool, name, wrap(original, name))
        original_change = tool.change_password                    # 保持真实的平台分派

        def tracked_change(user, password):
            self.events.append('change_password')
            return original_change(user, password)
        tool.change_password = tracked_change

    def _make_host(self, tmp):
        host = _HostFake(self, self.tool, tmp)
        self.tool.EASYOPS_ORG, self.tool.EASYOPS_USER = '1888', 'easyops'
        self.tool.os_user, self.tool.action, self.tool.log_level = 'root', u'执行', 'DEBUG'
        host.sync()
        return host

    def run_main(self, **inputs):
        for name, value in inputs.items():
            setattr(self.tool, name, value)
        self.host.sync()
        self.outputs.clear()
        rc = self.tool.main()
        return rc, dict((k, self._u(v)) for k, v in self.outputs.items())

    def secret_data(self, name='password'):
        return dict([(k, self.tool._unb64(v)) for k, v in self.store.secrets[name]['data'].items()])

    def assert_failed(self, rc, outputs, *fragments):
        self.assertEqual(rc, 1)
        self.assertEqual(outputs['result'], u'failed')
        for fragment in fragments:
            self.assertIn(fragment, outputs['summary'] + outputs['report'], u'缺少「%s」' % fragment)

    # ---- 预览 ----
    def test_preview_existing_secret_changes_nothing(self):
        rc, outputs = self.run_main(action=u'预览')
        self.assertEqual((rc, outputs['result']), (0, u'success'))
        self.assertIn(u'预览通过', outputs['summary'])
        self.assertIn(u'192_168_110_24_root', outputs['summary'])
        self.assertIn(u'已存在', outputs['report'])
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass'})
        self.assertEqual(self.events, [])
        self.assert_no_secret(FIXED_PASSWORD, 'old-pass')

    def test_preview_new_secret(self):
        self.store = FakeSecretStore()
        rc, outputs = self.run_main(action=u'预览')
        self.assertEqual((rc, outputs['result']), (0, u'success'))
        self.assertIn(u'不存在，将新建', outputs['report'])
        self.assertEqual(self.store.secrets, {})

    def test_default_action_is_preview(self):
        self.tool.action = None
        rc, outputs = self.run_main()
        self.assertEqual(outputs['result'], u'success')
        self.assertIn(u'预览', outputs['summary'])
        self.assertEqual(self.events, [])

    # ---- 前置检查失败：不写库、不改密 ----
    def test_preflight_not_root(self):
        self.host.admin = False
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'root')
        self.assertEqual(self.events, [])
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass'})
        self.assertEqual(self.shadow['root'], self.OLD_HASH)

    def test_preflight_unknown_user(self):
        self.host.local_users = []                   # 本地没有、系统也解析不到
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'不存在')

    def test_sss_first_host_local_account_passes_and_gets_changed(self):
        """10.61.254.7 的场景（端到端）：nsswitch 写作「sss files」，本地账户照常改密；报告里注明认证源顺序。"""
        self.host.auth_sources = ['sss', 'files']
        rc, outputs = self.run_main(action=u'执行')
        self.assertEqual((rc, outputs['result']), (0, u'success'), outputs['report'])
        self.assertEqual(self.secret_data()['192_168_110_24_root'], FIXED_PASSWORD)
        self.assertIn(u'认证源 sss files', outputs['report'])
        self.assertIn(u'本机认证源以「sss」开头', outputs['report'])

    def test_preflight_remote_account_shadowing_local_is_rejected(self):
        """本地与集中认证里有同名账户，系统解析到的是集中认证那条：不写库、不改密。"""
        self.host.auth_sources = ['sss', 'files']
        self.host.remote_users['root'] = _Entry('root', 4321, 4321, '/home/root', '/bin/bash')
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'集中认证里的同名账户', u'uid 4321')
        self.assertEqual(self.events, [])
        self.assertEqual(self.chpasswd['calls'], [])
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass'})

    def test_preflight_remote_only_account_is_rejected(self):
        """账户只在集中认证里（/etc/passwd 没有）：改本地密码没有意义，不写库、不改密。"""
        self.host.local_users = []
        self.host.remote_users['root'] = _Entry('root', 4321, 4321, '/home/root', '/bin/bash')
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'不在本机', u'集中认证')
        self.assertEqual(self.events, [])
        self.assertEqual(self.chpasswd['calls'], [])

    def test_preflight_secret_service_unreachable_or_denied(self):
        self.store.deny = True
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'前置检查未通过：密钥服务：', u'操作无权限')
        self.assertEqual(self.chpasswd['calls'], [])
        self.assertEqual(self.events, [])
        self.assertEqual(self.shadow['root'], self.OLD_HASH)

    def test_preflight_no_shadow_entry(self):
        self.host.shadow.clear()
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'shadow')

    # ---- 执行成功 ----
    def test_execute_updates_existing_secret_then_changes_password(self):
        rc, outputs = self.run_main()
        self.assertEqual((rc, outputs['result']), (0, u'success'))
        self.assertEqual(self.events, ['secret_write', 'secret_read_value', 'change_password'])
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass',
                                              '192_168_110_24_root': FIXED_PASSWORD})
        self.assertEqual(self.chpasswd['calls'], [('root', FIXED_PASSWORD)])
        self.assertEqual(crypt.crypt(FIXED_PASSWORD, self.shadow['root']), self.shadow['root'])
        self.assertIn(u'结果=成功', outputs['summary'])
        self.assertIn(u'密码反算', outputs['report'])
        self.assert_no_secret(FIXED_PASSWORD, 'old-pass')

    def test_execute_creates_secret_when_missing(self):
        self.store = FakeSecretStore()
        rc, outputs = self.run_main()
        self.assertEqual((rc, outputs['result']), (0, u'success'))
        self.assertEqual(self.secret_data('password'), {'192_168_110_24_root': FIXED_PASSWORD})
        created = self.store.secrets['password']
        self.assertEqual((created['alias'], created['category']), (u'主机密码', u'OS系统'))
        self.assertIn(u'已新建密钥', outputs['report'])

    def test_key_template_and_secret_name_inputs(self):
        rc, outputs = self.run_main(key_template=u'{ip}_{user}', secret_name='hostpwd', secret_alias=u'别名',
                                    secret_category=u'数据库', os_user='root')
        self.assertEqual(outputs['result'], u'success')
        self.assertEqual(sorted(self.secret_data('hostpwd')), ['192_168_110_24_root'])
        self.assertEqual(self.store.secrets['hostpwd']['category'], u'数据库')

    def test_locked_account_reported_before_change(self):
        rc, outputs = self.run_main(os_user='locked', action=u'预览')
        self.assertEqual(outputs['result'], u'success')
        self.assertIn(u'已锁定', outputs['report'])

    # ---- 前置检查未通过时要看得出是哪一项、为什么 ----
    def test_preflight_failure_names_reason_in_first_line_and_logs_report(self):
        self.tool.log_level = 'ERROR'                  # 默认级别：不开 DEBUG 也要看得到原因
        rc, outputs = self.run_main(os_user='no_such_user_hpc')
        self.assert_failed(rc, outputs)
        first_line = outputs['report'].split('\n')[0]
        for text in (outputs['summary'], first_line):
            self.assertIn(u'前置检查未通过', text)
            self.assertIn(u'账户「no_such_user_hpc」：', text)     # 第一行就点名是哪一项
            self.assertIn(u'不存在', text)                # 以及为什么
        # 执行日志里有摘要和完整报告（平台的执行详情主要展示脚本输出）
        seen = self.text_seen()
        self.assertIn(u'执行失败：主机=192.168.110.24 用户=no_such_user_hpc', seen)
        self.assertIn(u'主机密码修改【未执行】——前置检查未通过：账户「no_such_user_hpc」', seen)
        self.assertIn(u'检查明细（按执行顺序）：', seen)
        self.assertIn(u'运行环境：', seen)

    def test_preflight_report_lists_every_check_and_advice(self):
        self.host.admin = False
        self.host.remote_users['no_such_user_hpc'] = _Entry('no_such_user_hpc', 4321, 4321, '/home/x', '/bin/bash')
        rc, outputs = self.run_main(os_user='no_such_user_hpc')
        head, rest = outputs['report'].split(u'检查明细（按执行顺序）：')
        self.assertIn(u'未通过的检查（2 项；在改密之前就停下了，主机密码与密钥库都没有被改动）：', head)
        self.assertIn(u'✗ 执行身份：uid=', head)
        self.assertIn(u'✗ 账户「no_such_user_hpc」：用户「no_such_user_hpc」不在本机 ', head)
        self.assertIn(u'建议：用 root 身份执行（工具的「默认执行用户」设为 root）', head)
        self.assertIn(u'建议：这个账户由 LDAP/AD 等集中认证提供或被其同名账户覆盖，登录密码在目录服务器上；本工具只改本机账户的密码，不处理', head)
        self.assertIn(u'前置检查未通过：执行身份：', outputs['summary'])            # 多项时逐项列出
        self.assertIn(u'；账户「no_such_user_hpc」：', outputs['summary'])
        lines = [l.strip() for l in rest.split('\n') if l.strip()]
        # 明细里只标出未通过；原文与建议在上面的「未通过的检查」里，不重复两遍
        self.assertEqual(lines[0], u'✗ 执行身份：未通过（原因与建议见上方）')
        self.assertEqual(lines[1], u'✗ 账户「no_such_user_hpc」：未通过（原因与建议见上方）')
        self.assertEqual(lines[2], u'- 密码哈希：未检查（执行身份或账户检查未通过）')     # 没检查的也写明原因，不悄悄略过
        self.assertTrue(lines[3].startswith(u'✓ 客户端证书：'))
        self.assertTrue(lines[4].startswith(u'✓ 密钥服务：192.168.110.24:8154 可访问'))
        self.assertEqual(lines[5], u'运行环境：')
        self.assertIn(u'系统 Linux', lines[6])
        self.assertIn(u'工具版本 %s' % self.tool.TOOL_VERSION, lines[6])
        self.assertIn(u'密钥服务地址 192.168.110.24:8154', lines[7])          # 运行环境占两行
        self.assertIn(u'证书目录参数：（未指定，按默认位置自动探测）', lines[7])

    def test_preflight_summary_line_stays_readable(self):
        self.host.admin = False
        self.host.remote_users['no_such_user_hpc'] = _Entry('no_such_user_hpc', 4321, 4321, '/home/x', '/bin/bash')
        rc, outputs = self.run_main(os_user='no_such_user_hpc')
        self.assert_failed(rc, outputs)
        # 两项都没过时，摘要仍然是一眼能读完的一行：只留结论，「——」之后的解释与「，不处理」不进摘要
        self.assertLess(len(outputs['summary']), 260)
        self.assertIn(u'账户「no_such_user_hpc」：用户「no_such_user_hpc」不在本机 ', outputs['summary'])
        self.assertNotIn(u'登录密码在目录服务器上', outputs['summary'])
        self.assertNotIn(u'不处理', outputs['summary'])
        self.assertIn(u'——登录密码在目录服务器上，改本地密码不会生效，不处理', outputs['report'])   # 全文仍在报告里

    def test_short_reason(self):
        short = self.tool._short_reason
        self.assertEqual(short(u'用户「x」不在本机 /etc/passwd 里，由 LDAP 等集中认证提供——登录密码在目录服务器上，改本地密码不会生效，不处理'),
                         u'用户「x」不在本机 /etc/passwd 里，由 LDAP 等集中认证提供')
        self.assertEqual(short(u'用户「x」在本机 /etc/passwd 里（uid 1006），但系统解析到的是集中认证里的同名账户（uid 4321）——登录用的是集中认证的密码，不处理'),
                         u'用户「x」在本机 /etc/passwd 里（uid 1006），但系统解析到的是集中认证里的同名账户（uid 4321）')
        self.assertEqual(short(u'当前不是 root'), u'当前不是 root')
        self.assertEqual(short(u'甲' * 100), u'甲' * 72 + u'…')
        self.assertEqual(short(u'需要 root（见文档）'), u'需要 root（见文档）')          # 句尾没有「不处理」的括号保留

    def test_preflight_cert_dirs_param_shows_in_report(self):
        rc, outputs = self.run_main(action=u'预览', cert_dir='/opt/my certs')
        self.assertIn(u'证书目录参数：/opt/my certs', outputs['report'])

    def test_preflight_cert_missing_lists_dirs_and_skips_service(self):
        def no_cert(cert_dir):
            raise RuntimeError(u'找不到密钥服务的客户端证书与私钥。已找过的目录（需同时含 client.cer 与 client.key）：/a、/b')
        self.tool._find_cert = no_cert
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'客户端证书：找不到密钥服务的客户端证书',
                      u'建议：把 secret_service 的 conf/ssl/client.cer 与 client.key 放到这台主机的受控目录')
        self.assertIn(u'/a、/b', outputs['report'])                 # 探测过的目录列出来
        self.assertIn(u'- 密钥服务：未检查（客户端证书未找到）', outputs['report'])
        self.assertEqual(self.events, [])

    def test_preview_report_includes_checks_and_is_quiet(self):
        self.tool.log_level = 'ERROR'
        rc, outputs = self.run_main(action=u'预览')
        self.assertEqual((rc, outputs['result']), (0, u'success'))
        self.assertIn(u'前置检查 5 项全部通过', outputs['report'])
        self.assertIn(u'✓ 执行身份：', outputs['report'])
        self.assertIn(u'✓ 账户「root」：是本机本地账户', outputs['report'])
        self.assertIn(u'✓ 密码哈希：已读到', outputs['report'])
        self.assertNotIn(u'执行失败：', self.text_seen())

    def test_success_is_quiet_at_default_log_level(self):
        self.tool.log_level = 'ERROR'
        rc, outputs = self.run_main()
        self.assertEqual((rc, outputs['result']), (0, u'success'))
        self.assertEqual(self.secret_data()['192_168_110_24_root'], FIXED_PASSWORD)
        self.assertNotIn(u'执行失败：', self.text_seen())

    def test_each_check_is_logged_at_info_level(self):
        self.run_main(action=u'预览')                   # 用例默认 DEBUG
        seen = self.text_seen()
        for name in (u'执行身份', u'账户「root」', u'密码哈希', u'客户端证书', u'密钥服务'):
            self.assertIn(u'[检查] %s：通过' % name, seen)

    def test_report_complexity_line(self):
        # desc 自带「N 位」：报告里不能再多拼一个「位」
        desc = self.tool.COMPLEXITY[u'高']['desc']
        rc, outputs = self.run_main(action=u'预览')
        line = [l.strip() for l in outputs['report'].split('\n') if u'密码复杂度' in l][0]
        self.assertEqual(line, u'密码复杂度：高（%s）' % desc)
        rc, outputs = self.run_main(action=u'预览', password_length='20')
        line = [l.strip() for l in outputs['report'].split('\n') if u'密码复杂度' in l][0]
        self.assertEqual(line, u'密码复杂度：高（%s；自定义长度 20 位）' % desc)

    # ---- 失败与回滚 ----
    def test_readback_mismatch_rolls_back_and_does_not_touch_host(self):
        original = self.tool.secret_read_value
        self.tool.secret_read_value = lambda *a, **k: b64('something-else')
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'回读不一致', u'密钥库已恢复')
        self.assertEqual(self.chpasswd['calls'], [])
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass'})
        self.assertEqual(self.shadow['root'], self.OLD_HASH)

    def test_readback_mismatch_on_new_secret_deletes_it(self):
        self.store = FakeSecretStore()
        self.tool.secret_read_value = lambda *a, **k: b64('something-else')
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'回读不一致', u'密钥库已恢复')
        self.assertEqual(self.store.secrets, {})

    def test_chpasswd_failure_rolls_back_secret(self):
        self.chpasswd['fail'] = True
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'退出码 1', u'密钥库已恢复')
        self.assertEqual(self.events[-1], 'secret_rollback')
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass'})
        self.assertIn(u'主机密码未改动', outputs['report'])

    def test_chpasswd_ok_but_shadow_unchanged_rolls_back(self):
        self.chpasswd['no_effect'] = True
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'未变化', u'密钥库已恢复')
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass'})

    def test_mismatch_keeps_new_password_in_secret(self):
        # shadow 变了但反算对不上：状态不确定，不能回滚（否则可能弄丢唯一的新密码）
        def change_to_other(user, password):
            self.shadow[user] = crypt.crypt('not-the-new-password', '$6$qrstuvwxyz$')
            return True, u''
        self.tool.change_password_linux = change_to_other
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'不一致', u'需人工核对')
        self.assertNotIn('secret_rollback', self.events)
        self.assertEqual(self.secret_data()['192_168_110_24_root'], FIXED_PASSWORD)
        self.assertIn(u'可能已是', outputs['report'])

    # ---- 认证方式：流程级（账户检查走的是真实实现 + 真实格式的 nsswitch 文件）----
    def test_host_fake_feeds_realistic_nsswitch_line(self):
        # 替身写出的必须是真实格式（库名带冒号）——1.0.0 的 bug 正是在这个格式上暴露的
        self.host.sync()
        with open(self.host.nsswitch_path) as stream:
            self.assertEqual(stream.read(), 'passwd:     files sss\n')
        rc, outputs = self.run_main()
        self.assertEqual(outputs['result'], u'success', outputs['report'])

    def test_no_passwd_line_still_passes(self):
        self.host.auth_sources = None
        rc, outputs = self.run_main()
        self.assertEqual(outputs['result'], u'success', outputs['report'])

    def test_unreadable_nsswitch_still_changes_local_account(self):
        """读不到 nsswitch 不影响判断（看的是系统解析结果）：本地账户照常处理，报告里如实注明。"""
        self.tool.NSSWITCH_CONF = os.path.dirname(self.host.nsswitch_path)      # 目录：读不了
        rc, outputs = self.run_main()
        self.assertEqual((rc, outputs['result']), (0, u'success'), outputs['report'])
        self.assertIn(u'读不到', outputs['report'])
        self.assertEqual(self.secret_data()['192_168_110_24_root'], FIXED_PASSWORD)

    def test_account_name_not_representable_in_key_is_rejected_before_any_change(self):
        # 账户名进不了密钥 key（字符集与后端一致）时，在碰任何外部系统之前就停下
        with self.assertRaises(ValueError) as caught:
            self.run_main(os_user=u'管理员')
        self.assertIn(u'不合法', self.exc_text(caught.exception))
        self.assertEqual(self.events, [])
        self.assertEqual(self.store.calls, [])

    # ---- 回滚加固：写入请求本身出错也要恢复 ----
    def test_write_request_error_restores_secret(self):
        original = self.tool.secret_write

        def failing_write(*args, **kwargs):
            original(*args)                                               # 只记录调用，不真的写
            raise self.tool.SecretAPIError(500, 500, u'timeout', '/kv-data/password')
        self.tool.secret_write = failing_write
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'密钥库写入失败', u'密钥库已恢复')
        self.assertIn('secret_rollback', self.events)
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass'})
        self.assertEqual(self.chpasswd['calls'], [])                       # 主机密码没碰

    def test_write_response_lost_still_restores_secret(self):
        # 服务端已经写进去、但响应丢了（写入调用抛异常）：必须按写入前的状态把旧 data 写回去
        original = self.tool.secret_write

        def write_then_lose_response(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError(u'read timed out')
        self.tool.secret_write = write_then_lose_response
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'密钥库写入失败', u'密钥库已恢复')
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass'})
        self.assertEqual(self.chpasswd['calls'], [])

    def test_readback_failure_rolls_back(self):
        # 写入成功、回读对不上：恢复旧 data（与「写入失败」走同一个回滚出口，但报的是回读不一致）
        self.tool.secret_read_value = lambda *a, **k: b64('something-else')
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'密钥库回读不一致', u'密钥库已恢复')
        self.assertIn('secret_rollback', self.events)
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass'})

    def test_new_secret_is_deleted_when_rollbacking(self):
        # 新建场景回滚：密钥里恰好只有本次写入的内容 → 确是本次新建的，删除并读回确认
        self.store = FakeSecretStore()
        self.chpasswd['fail'] = True
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'密钥库已恢复')
        self.assertEqual(self.store.secrets, {})

    def test_rollback_when_secret_never_got_created(self):
        # 新建请求根本没到服务端：回滚时密钥不存在，已是原状
        self.store = FakeSecretStore()

        def failing_write(*args, **kwargs):
            raise self.tool.SecretAPIError(500, 500, u'timeout', '/x')
        self.tool.secret_write = failing_write
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'密钥库写入失败', u'密钥库已恢复')
        self.assertEqual(self.store.secrets, {})

    def test_never_deletes_a_secret_that_already_existed(self):
        # 预检把一条已存在的密钥误判成「不存在」→ 执行时创建被拒（重名）。
        # 密钥必须原样保留，绝不能被回滚当成「本次新建的」删掉——这是会丢掉整条密钥的事故。
        self.store = FakeSecretStore(data={'someone_elses_key': 'keep-me'})
        real_get = self.tool.secret_get
        reads = {'n': 0}

        def blind_first_read(*args, **kwargs):
            reads['n'] += 1
            return None if reads['n'] == 1 else real_get(*args, **kwargs)      # 只有预检那一次读错
        self.tool.secret_write = self.tool.secret_write                        # 保持被跟踪的原函数
        original_write = self.tool.secret_write
        try:
            self.tool.secret_get = blind_first_read
            rc, outputs = self.run_main()
        finally:
            self.tool.secret_get = real_get
            self.tool.secret_write = original_write
        self.assert_failed(rc, outputs, u'密钥库写入失败', u'需人工核对', u'未做改动')
        self.assertEqual(self.secret_data(), {'someone_elses_key': 'keep-me'})   # 密钥完好无损
        self.assertEqual([m for m, p, _, _ in self.store.calls if m == 'DELETE'], [])   # 从未尝试删除

    def test_rollback_only_touches_this_key(self):
        # 回滚以当前数据为准：期间有人往同一条密钥里写了别的 key，撤销本次 key 时必须保留它
        original = self.tool.secret_write

        def write_and_add_foreign_key(*args, **kwargs):
            result = original(*args, **kwargs)
            self.store.secrets['password']['data']['added_by_someone_else'] = b64('other')
            return result
        self.tool.secret_write = write_and_add_foreign_key
        self.chpasswd['fail'] = True
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'密钥库已恢复')
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass',
                                            'added_by_someone_else': 'other'})

    def test_rollback_restores_previous_value_of_the_key(self):
        # 这个 key 原来就有旧值：回滚要把它恢复成旧值，而不是去掉
        self.store = FakeSecretStore(data={'192_168_110_24_root': 'previous-pass'})
        self.chpasswd['fail'] = True
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'密钥库已恢复')
        self.assertEqual(self.secret_data(), {'192_168_110_24_root': 'previous-pass'})

    def test_rollback_leaves_key_when_it_no_longer_holds_our_value(self):
        # 本次写入的 key 在回滚前已被别人改成别的值：不能覆盖别人的新值，如实报告
        self.chpasswd['fail'] = True
        original = self.tool.secret_write

        def write_then_overwrite(*args, **kwargs):
            result = original(*args, **kwargs)
            self.store.secrets['password']['data']['192_168_110_24_root'] = b64('rewritten-by-other')
            return result
        self.tool.secret_write = write_then_overwrite
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'需人工核对', u'未做改动')
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass',
                                            '192_168_110_24_root': 'rewritten-by-other'})

    def test_rollback_reports_when_readback_disagrees(self):
        # 回滚的删除「成功」了但密钥其实还在：必须报出来，不能报已恢复
        self.store = FakeSecretStore()
        self.chpasswd['fail'] = True
        real_handle = self.store.handle

        def handle_but_drop_deletes(method, path, body, user):
            if method == 'DELETE':
                self.store.calls.append((method, path, body, user))
                return 200, {'code': 0, 'data': {}}
            return real_handle(method, path, body, user)
        self.store.handle = handle_but_drop_deletes
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'读回仍存在', u'需人工核对')

    def test_rollback_reports_when_restore_did_not_take_effect(self):
        # 回滚的回写「成功」了但密钥里还是本次写入的值：必须报出来，不能报已恢复
        self.chpasswd['fail'] = True
        real_handle = self.store.handle

        puts = {'n': 0}

        def handle_but_swallow_second_write(method, path, body, user):
            # 第 1 次 PUT 是正常写入；从第 2 次（回滚的回写）开始吞掉：返回成功但不生效
            if method == 'PUT' and path.startswith(KV_DATA + '/'):
                puts['n'] += 1
                if puts['n'] >= 2:
                    self.store.calls.append((method, path, body, user))
                    return 200, {'code': 0, 'data': {}}
            return real_handle(method, path, body, user)
        self.store.handle = handle_but_swallow_second_write
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'与写入前的值不一致', u'需人工核对')
        self.assertEqual(puts['n'], 2)

    def test_rollback_reports_real_write_failures(self):
        # 服务端对写类接口一律报内部错误：回滚写不回去，必须如实报回滚失败
        self.store.fail_write = True
        self.assertEqual(self.tool.secret_rollback('never-created', 'k', b64('v'), None, 'c', 'k'), [])   # 读不到 → 本来就没建成
        self.store.secrets['password']['data']['192_168_110_24_root'] = b64('v')                         # 本次 key 确实写进去了
        errors = self.tool.secret_rollback('password', '192_168_110_24_root', b64('v'), None, 'c', 'k')
        self.assertEqual(len(errors), 1)
        self.assertIn(u'撤销本次对 key', errors[0])
        self.assertIn(u'internal error', errors[0])

    def test_rollback_failure_is_reported(self):
        self.chpasswd['fail'] = True
        original = self.tool.secret_write
        state = {'fail_after_write': False}

        def write_then_fail(*args, **kwargs):
            result = original(*args, **kwargs)
            self.store.fail_write = True
            return result
        self.tool.secret_write = write_then_fail
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'回滚失败', u'需人工核对')

    # ---- 参数校验 ----
    def _reset_inputs(self):
        for name in ('os_user', 'complexity', 'password_length', 'secret_name', 'key_template', 'action'):
            setattr(self.tool, name, None)

    def test_rejects_bad_params_before_any_io(self):
        for inputs, fragment in (({'os_user': ''}, u'os_user'),
                                 ({'complexity': u'超高'}, u'密码复杂度'),
                                 ({'password_length': '4'}, u'小于复杂度'),
                                 ({'password_length': '-1'}, u'负数'),
                                 ({'secret_name': 'bad name'}, u'密钥名'),
                                 ({'key_template': u'{user}@{ip}'}, u'key_template'),
                                 ({'action': u'run'}, u'动作')):
            self.events = []
            self.store.calls = []
            self._reset_inputs()
            self.tool.os_user = 'root'          # 除被测参数外，其余保持合法
            with self.assertRaises(ValueError, msg=str(inputs)) as caught:
                self.run_main(**inputs)
            self.assertIn(fragment, self.exc_text(caught.exception))
            self.assertEqual(self.events, [])
            self.assertEqual(self.store.calls, [])

    def test_length_input_passed_to_generator(self):
        seen = []
        self.tool.generate_password = lambda level, length='0': seen.append((level, length)) or FIXED_PASSWORD
        rc, outputs = self.run_main(password_length='24')
        self.assertEqual(seen[0], (u'高', '24'))


# ===========================================================================
# C2. 主流程（Windows 主机）
#     只把 4 个调系统接口的函数（_win_is_admin / _win_net_user_get_flags / _win_net_user_set_password /
#     _win_logon_check）换成假的；平台分派、账户检查、校验与回滚都走真实代码。
#     Linux 专有的函数在这里被设成「一调用就失败」，分派漏了会立刻暴露。
#     ⚠️这 4 个真实函数只能靠 Windows 真机验证，本文件覆盖不到。
# ===========================================================================
class WindowsFlowTests(ToolCase):
    ACCOUNT = 'Administrator'

    def setUp(self):
        ToolCase.setUp(self)
        self.store = FakeSecretStore(data={'192_168_1_10_Administrator': 'old-pass'})
        self.admin = True
        self.win = {'get': (0, 0x201), 'set': 0, 'logon': (True, 0)}
        self.calls = []
        tool = self.tool
        tool._is_windows = lambda: True
        tool._win_is_admin = lambda: self.admin
        tool._win_net_user_get_flags = lambda user: (self.calls.append(('get', user)), self.win['get'])[1]
        tool._win_net_user_set_password = self._win_set
        tool._win_logon_check = lambda user, password: (self.calls.append(('logon', user, password)),
                                                        self.win['logon'])[1]
        for name in ('change_password_linux', 'check_local_user_linux', '_shadow_entry', '_pwnam',
                     'change_password_windows', 'verify_password_windows', 'check_local_user_windows'):
            pass                                                     # 这几个是真实代码，必须保留
        for name in ('change_password_linux', 'check_local_user_linux', '_shadow_entry', '_pwnam'):
            setattr(tool, name, self._forbidden(name))

        def fake_http(method, path, body=None, cert=None, key=None):
            status, payload = self.store.handle(method, path, body, 'easyops')
            if status >= 400:
                raise tool.SecretAPIError(status, payload.get('code') if isinstance(payload, dict) else '',
                                          payload.get('error') if isinstance(payload, dict) else payload, path)
            return payload
        tool._http_mtls = fake_http
        tool._find_cert = lambda cert_dir: ('C:\\easyOps\\agent\\conf\\ssl\\client.cer',
                                           'C:\\easyOps\\agent\\conf\\ssl\\client.key')
        tool._secret_base = lambda: '192.168.110.24:8154'
        tool._target_ip = lambda: '192.168.1.10'
        tool.generate_password = lambda level, length='0': FIXED_PASSWORD
        tool.EASYOPS_ORG, tool.EASYOPS_USER = '1888', 'easyops'
        tool.os_user, tool.action, tool.log_level = self.ACCOUNT, u'执行', 'DEBUG'
        self.events = []
        for name in ('secret_write', 'secret_read_value', 'secret_rollback'):
            original = getattr(tool, name)

            def wrap(fn, label):
                def inner(*args, **kwargs):
                    self.events.append(label)
                    return fn(*args, **kwargs)
                return inner
            setattr(tool, name, wrap(original, name))

    def _win_set(self, user, password):
        self.calls.append(('set', user, password))
        return self.win['set']

    def _forbidden(self, name):
        def forbidden(*args, **kwargs):
            self.fail(u'Windows 主机上不应该调用 Linux 专有函数 %s' % name)
        return forbidden

    def run_main(self, **inputs):
        for name, value in inputs.items():
            setattr(self.tool, name, value)
        self.outputs.clear()
        rc = self.tool.main()
        return rc, dict((k, self._u(v)) for k, v in self.outputs.items())

    def secret_data(self, name='password'):
        return dict([(k, self.tool._unb64(v)) for k, v in self.store.secrets[name]['data'].items()])

    def assert_failed(self, rc, outputs, *fragments):
        self.assertEqual(rc, 1)
        self.assertEqual(outputs['result'], u'failed')
        for fragment in fragments:
            self.assertIn(fragment, outputs['summary'] + outputs['report'], u'缺少「%s」' % fragment)

    # ---- 分派 ----
    def test_dispatch_picks_windows_branches(self):
        tool = self.tool
        self.assertTrue(tool._is_admin())
        self.assertIsNone(tool._current_hash('x'))
        self.assertTrue(tool.check_local_user(self.ACCOUNT)[0].startswith(u'是本机本地账户'))
        self.assertEqual(tool.change_password(self.ACCOUNT, 'Secr#t1'), (True, u''))
        self.assertEqual(tool.verify_change(self.ACCOUNT, 'Secr#t1', None)[0], self.tool.VERIFY_OK)
        self.assertEqual(self.calls, [('get', self.ACCOUNT), ('set', self.ACCOUNT, 'Secr#t1'),
                                      ('logon', self.ACCOUNT, 'Secr#t1')])
        self.assertEqual(tool._admin_requirement(), u'管理员或 SYSTEM 账户（Windows）')

    # ---- 预览 ----
    def test_preview_only_reads_account(self):
        rc, outputs = self.run_main(action=u'预览')
        self.assertEqual((rc, outputs['result']), (0, u'success'))
        self.assertEqual(self.calls, [('get', self.ACCOUNT)])
        self.assertIn(u'Windows 本地账户', outputs['report'])
        self.assertEqual(self.events, [])
        self.assert_no_secret('old-pass')

    def test_disabled_account_is_noted_in_report(self):
        self.win['get'] = (0, 0x0002)
        rc, outputs = self.run_main(action=u'预览')
        self.assertEqual(outputs['result'], u'success')
        self.assertIn(u'已禁用', outputs['report'])

    # ---- 执行成功 ----
    def test_execute_sets_password_then_logon_check(self):
        rc, outputs = self.run_main()
        self.assertEqual((rc, outputs['result']), (0, u'success'))
        self.assertEqual(self.calls, [('get', self.ACCOUNT), ('set', self.ACCOUNT, FIXED_PASSWORD),
                                      ('logon', self.ACCOUNT, FIXED_PASSWORD)])
        self.assertEqual(self.secret_data(), {'192_168_1_10_Administrator': FIXED_PASSWORD})
        self.assertIn(u'登录验证', outputs['report'])
        self.assert_no_secret(FIXED_PASSWORD, 'old-pass')

    def test_logon_blocked_by_account_state_still_counts_as_set(self):
        for code, text in ((1331, u'账户已禁用'), (1907, u'更改密码'), (1909, u'账户已锁定'), (1385, u'网络方式登录')):
            self.calls = []
            self.win['logon'] = (False, code)
            rc, outputs = self.run_main()
            self.assertEqual((rc, outputs['result']), (0, u'success'), code)
            self.assertIn(text, outputs['report'])
            self.assertIn(u'未能用登录确认', outputs['report'])

    def test_account_name_case_is_kept_in_key(self):
        rc, outputs = self.run_main(os_user='AppSrv01')
        self.assertEqual(outputs['result'], u'success')
        self.assertEqual(self.secret_data(), {'192_168_1_10_Administrator': 'old-pass',
                                             '192_168_1_10_AppSrv01': FIXED_PASSWORD})   # 追加新 key，旧 key 原样保留

    # ---- 失败与回滚 ----
    def test_set_password_rejected_by_policy_rolls_back(self):
        for code, text in ((2247, u'密码不符合密码策略要求'), (2245, u'最短长度'), (2246, u'密码历史'),
                           (2244, u'密码策略'), (5, u'拒绝访问')):
            self.events = []
            self.win['set'] = code
            rc, outputs = self.run_main()
            self.assert_failed(rc, outputs, u'NetUserSetInfo 返回 %s' % code, text, u'密钥库已恢复')
            self.assertIn('secret_rollback', self.events)
            self.assertNotIn(('logon', self.ACCOUNT, FIXED_PASSWORD), self.calls)
            self.assertEqual(self.secret_data(), {'192_168_1_10_Administrator': 'old-pass'})

    def test_set_password_unknown_code_is_reported_with_code(self):
        self.win['set'] = 4321
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'NetUserSetInfo 返回 4321', u'没有预置说明')

    def test_logon_bad_password_rolls_back(self):
        self.win['logon'] = (False, 1326)
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'没有设置成功', u'密钥库已恢复')
        self.assertEqual(self.secret_data(), {'192_168_1_10_Administrator': 'old-pass'})

    def test_logon_unexpected_error_keeps_new_password(self):
        self.win['logon'] = (False, 9999)
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'未预期的错误 9999', u'需人工核对')
        self.assertNotIn('secret_rollback', self.events)
        self.assertEqual(self.secret_data()['192_168_1_10_Administrator'], FIXED_PASSWORD)

    def test_api_exceptions_are_reported(self):
        def boom_set(user, password):
            raise OSError(22, 'network')
        self.tool._win_net_user_set_password = boom_set
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'调用 NetUserSetInfo 失败', u'密钥库已恢复')

        def boom_logon(user, password):
            raise RuntimeError(u'advapi32 不可用')
        self.tool._win_net_user_set_password = self._win_set
        self.tool._win_logon_check = boom_logon
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'调用 LogonUser 失败', u'需人工核对')

    def test_write_request_error_restores_secret_on_windows(self):
        original = self.tool.secret_write
        def failing_write(*args, **kwargs):
            original(*args)
            raise self.tool.SecretAPIError(500, 500, u'timeout', '/x')
        self.tool.secret_write = failing_write
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'密钥库写入失败', u'密钥库已恢复')
        self.assertNotIn(('set', self.ACCOUNT, FIXED_PASSWORD), self.calls)

    # ---- 前置检查 ----
    def test_not_admin_stops_before_any_change(self):
        self.admin = False
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'管理员或 SYSTEM 账户')
        self.assertEqual([c[0] for c in self.calls], ['get'])        # 账户检查照做；设密码与登录验证都没发生
        self.assertEqual(self.events, [])

    def test_account_missing_or_query_failed(self):
        self.win['get'] = (2221, None)
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'本机没有名为', u'域账户不在本机')
        self.win['get'] = (5, None)
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'拒绝访问')

    def test_invalid_account_names(self):
        bad_names = ['bad"name', 'a/b', 'a' + chr(92) + 'b', 'dom' + chr(92) + 'user', 'a[1]', 'a:b', 'a;b', 'a|b',
                     'a=b', 'a,b', 'a+b', 'a*b', 'a?b', 'a<b>', 'a$', 'a' * 21, 'a.b.', '.', '', ' dom']
        for bad in bad_names:
            with self.assertRaises(ValueError, msg=bad) as caught:
                self.tool.check_local_user(bad)
            self.assertIn(u'不合法', self.exc_text(caught.exception), bad)
            self.assertEqual(len(self.calls), 0, u'名字不合法就不该去查系统')
        # 空格、!、括号等在 Windows 账户名里是合法的
        for good in ('bad name!', 'a b', 'SVC(01)', 'a' * 20):
            self.assertTrue(self.tool.check_local_user(good)[0].startswith(u'是本机本地账户'))
            self.assertEqual(self.calls[-1], ('get', good))        # 合法名字才会去查系统

    def test_account_name_not_representable_in_key_is_rejected_before_any_change(self):
        for name in (u'管理员', 'do main'):
            with self.assertRaises(ValueError, msg=name):
                self.run_main(os_user=name)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.store.calls, [])


class EntryPointTests(ToolCase):
    """__main__ 分支：未捕获异常 → 输出 failed 且退出码 1；正常 → 透传 main 的退出码。"""

    def _run_script(self, args, env_extra):
        env = dict(os.environ)
        env.pop('EASYOPS_TOOL_INPUT', None)
        env.update(env_extra)
        proc = subprocess.Popen([sys.executable, TOOL_PATH] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env)
        out, err = proc.communicate()
        return proc.returncode, out.decode('utf-8', 'replace'), err.decode('utf-8', 'replace')

    def test_missing_user_exits_1_with_failure_output(self):
        rc, out, err = self._run_script(['os_user='], {})
        text = out + err
        self.assertEqual(rc, 1)
        self.assertIn('[result]', text)                 # 本地无平台 SDK：put_str 回退为日志输出
        self.assertIn('os_user', text)

    def test_preview_on_non_root_host_reports_preflight_failure(self):
        # 本机非 root、无 agent 配置、无证书：预览必须以失败收场并说明原因，而不是误报成功
        rc, out, err = self._run_script(['os_user=root', '@agents=192.168.110.24',
                                         'EASYOPS_ORG=1888', 'EASYOPS_USER=easyops',
                                         'EASYOPS_SECRET_HOST=127.0.0.1:1'], {})
        text = out + err
        self.assertEqual(rc, 1)
        self.assertIn('[result] failed', text)
        self.assertNotIn('结果=预览通过', text)
        self.assertIn('root', text)


def main():
    unittest.main()


if __name__ == '__main__':
    main()
