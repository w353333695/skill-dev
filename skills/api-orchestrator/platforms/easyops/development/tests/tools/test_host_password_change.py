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
        self.tool.LOGGER.addHandler(self.handler)
        self.tool.LOGGER.setLevel(logging.DEBUG)

    def tearDown(self):
        self.tool.LOGGER.removeHandler(self.handler)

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
            self.assertIn('cert_dir', self.exc_text(caught.exception))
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
            self.assertEqual(self.tool.secret_restore('password', done, old, self.cert, self.key), [])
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
            self.assertEqual(self.tool.secret_restore('new-secret', done, old, self.cert, self.key), [])
            self.assertIsNone(self.tool.secret_get('new-secret', self.cert, self.key))

    def test_restore_failure_is_reported_not_raised(self):
        self._use('requests')
        store = FakeSecretStore(data={'a': '1'})
        STATE['store'] = store
        existing = self.tool.secret_get('password', self.cert, self.key)
        done, old = self.tool.secret_write('password', 'c', b64('3'), existing, self.cert, self.key, {})
        store.fail_write = True
        errors = self.tool.secret_restore('password', done, old, self.cert, self.key)
        self.assertEqual(len(errors), 1)
        self.assertIn('回写旧 data 失败', errors[0])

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
# C. 主流程（主机侧与密钥服务全部打桩）
# ===========================================================================
class MainFlowTests(ToolCase):
    OLD_HASH = crypt.crypt('old-pass', '$6$abcdefgh$')

    def setUp(self):
        ToolCase.setUp(self)
        self.store = FakeSecretStore(data={'192_168_110_24_app': 'old-pass'})
        self.shadow = {'root': self.OLD_HASH, 'locked': '!' + self.OLD_HASH}
        self.chpasswd = {'fail': False, 'no_effect': False, 'calls': []}
        self.user_exists = True
        self.auth_sources = ['files']
        self.root = True
        self.tool.EASYOPS_ORG, self.tool.EASYOPS_USER = '1888', 'easyops'
        self.tool.os_user, self.tool.action, self.tool.log_level = 'root', u'执行', 'DEBUG'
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
        tool._is_root = lambda: self.root
        tool._shadow_entry = lambda user: self.shadow.get(user)
        tool._local_ip = lambda: '192.168.110.24'

        def fake_check(user):
            if not self.user_exists:
                raise ValueError(u'用户「%s」不存在' % user)
            if self.auth_sources[0] != 'files':
                raise ValueError(u'本机 passwd 首选认证源是「%s」而非 files（集中认证）' % self.auth_sources[0])
        tool.check_local_user = fake_check

        def fake_change(user, password):
            self.chpasswd['calls'].append((user, password))
            if self.chpasswd['fail']:
                return False, u'chpasswd 退出码 1：Authentication failure'
            if not self.chpasswd['no_effect']:
                self.shadow[user] = crypt.crypt(password, '$6$qrstuvwxyz$')
            return True, u''
        tool.change_password = fake_change
        self.events = []
        for name in ('secret_write', 'secret_read_value', 'secret_restore'):
            original = getattr(tool, name)

            def wrap(fn, label):
                def inner(*args, **kwargs):
                    self.events.append(label)
                    return fn(*args, **kwargs)
                return inner
            setattr(tool, name, wrap(original, name))
        original_change = tool.change_password

        def tracked_change(user, password):
            self.events.append('change_password')
            return original_change(user, password)
        tool.change_password = tracked_change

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
        self.root = False
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'root')
        self.assertEqual(self.events, [])
        self.assertEqual(self.secret_data(), {'192_168_110_24_app': 'old-pass'})
        self.assertEqual(self.shadow['root'], self.OLD_HASH)

    def test_preflight_unknown_user(self):
        self.user_exists = False
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'不存在')

    def test_preflight_central_auth(self):
        self.auth_sources = ['sss', 'files']
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'集中认证')
        self.assertEqual(self.chpasswd['calls'], [])

    def test_preflight_secret_service_unreachable_or_denied(self):
        self.store.deny = True
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'密钥服务检查失败', u'操作无权限')
        self.assertEqual(self.chpasswd['calls'], [])
        self.assertEqual(self.events, [])
        self.assertEqual(self.shadow['root'], self.OLD_HASH)

    def test_preflight_no_shadow_entry(self):
        self.shadow = {}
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
        self.assertEqual(self.events[-1], 'secret_restore')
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
        self.tool.change_password = change_to_other
        rc, outputs = self.run_main()
        self.assert_failed(rc, outputs, u'不一致', u'需人工核对')
        self.assertNotIn('secret_restore', self.events)
        self.assertEqual(self.secret_data()['192_168_110_24_root'], FIXED_PASSWORD)
        self.assertIn(u'可能已是', outputs['report'])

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
