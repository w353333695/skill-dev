# -*- coding: utf-8 -*-
"""EasyOps 工具：主机密码修改（并同步到密钥管理）。

功能：
    在【每台目标主机本地】以 root 执行：按密码复杂度生成随机密码 → 更新密钥管理（EasyOps 密钥管理）→
    修改指定系统用户的密码 → 校验系统 shadow → 回读密钥校验。多台主机各自独立执行、各自独立密码、
    各自一个密钥 key，单台失败不影响其它主机。

执行顺序与安全设计（顺序是有意为之，不要调整）：
    ① 前置检查（root 权限、用户是本地用户、本机走本地认证、密钥服务可连可读）
    ② 生成新密码（系统安全随机源）
    ③ 先更新密钥库并回读校验        ← 可回滚的一步先做
    ④ 再改主机密码并校验 shadow      ← 不可逆的一步后做
    ⑤ 失败处理按「主机密码到底改没改」区分：
       · 确定没改成（chpasswd 报错，或 shadow 未变化/仍锁定）→ 把密钥库恢复为写入前的值
       · shadow 已变成新哈希但反算没对上（状态不确定）→ 【不回滚】，密钥库保留新密码并报失败待人工核对，
         因为此时主机密码可能已是新密码，回滚会把唯一的新密码弄丢
    这样任何一步失败都有恢复路径：不会出现「主机密码已改但没有人知道新密码」，
    也不会长期留下「密钥库是新密码、主机还是旧密码」的不一致。

入参（平台注入 globals 同名变量；本地调试可用环境变量/argv 兜底）：
    @agents          执行目标（必填，cmdbInstances，HOST 模型，取 ip）
    os_user          系统用户名（必填，如 root）
    complexity       密码复杂度（枚举 低/中/高，默认 高）
                     低=8 位 小写字母+数字；中=12 位 大小写字母+数字；
                     高=16 位 大小写字母+数字+特殊字符。各档位均保证每类字符至少 1 个
    password_length  密码长度（可选，默认 0=用档位默认长度；指定时不得小于档位默认长度）
    secret_name      密钥管理里的密钥名（默认 password）
    key_template     密钥 data 的 key 模板（默认 {ip}_{user}；占位符 {ip}=主机 IP 点换下划线、{user}=系统用户）
    secret_alias     新建密钥时的别名（默认 主机密码；密钥已存在时不使用）
    secret_description 新建密钥时的描述（默认 主机账号密码，由改密流程自动维护；密钥已存在时不使用）
    secret_category  新建密钥时的分类（默认 OS系统；密钥已存在时不使用）
    cert_dir         密钥服务 mTLS 客户端证书目录（可选，默认自动探测；需含 client 证书与私钥）
    action           动作（枚举 预览/执行，默认 预览）
                     预览=只做前置检查并报告将要做什么，不改密、不写密钥库
                     执行=按上面的顺序真正执行
    log_level        日志级别（枚举 ERROR/WARN/INFO/DEBUG，默认 ERROR）

安全约束：
    · 密码只存在于本进程内存与发往密钥服务的 HTTPS 请求体中：不进命令行参数（chpasswd 走 stdin）、
      不落盘、不进日志、不进输出参数。日志里的密钥值一律脱敏为 <redacted:len>。
    · 只处理本地用户且本机以 files 为首选认证源的主机；集中认证（LDAP/SSSD/Winbind 等）直接失败，
      不做「改了本地但实际登录不走本地」的无效修改。
    · 密钥服务是 mTLS：证书目录找不到、或读不到该密钥（无权限/网络不通）时在改密【之前】失败。
    · 输出参数只含主机、用户、密钥 key、状态与原因，不含密码。

输出：
    PutStr("result", ...)   success / failed
    PutStr("summary", ...)  一行汇总
    PutStr("report", ...)   执行报告（完整文本，不含密码）

密钥管理接口（v1，现网实测 2026-12-07）：
    GET    /api/v1/secret_service/data/kv/{name}            读密钥（值=标准 base64）
    GET    /api/v1/secret_service/data/kv/{name}/key/{key}  读单个值
    PUT    /api/v1/secret_service/data/kv-data/{name}       只替换 data（整体替换，须回传完整 data）
    POST   /api/v1/secret_service/data/kv                   新建密钥
    DELETE /api/v1/secret_service/data/data/{name}          删除密钥
    ⚠️不要用 PUT /api/v1/secret_service/data/kv/{name} 做更新——它不回传 data 会把密钥值清空。

运行环境：EasyOps agent（sandboxRun=false，root 执行，Python 2.7）/ 本地 Python 3。
依赖：requests 优先（EasyOps agent 自带，用于 mTLS）；未安装时回退标准库 httplib + ssl。
"""
import base64
import json
import logging
import os
import platform
import pwd
import random
import re
import socket
import subprocess
import sys
import time
import warnings

try:
    warnings.filterwarnings('ignore', message="'crypt' is deprecated")  # Python 3.12/3.13 的弃用告警
except Exception:
    pass

try:
    import crypt as _crypt
except ImportError:  # Python 3.13 起移除；没有它只做弱校验
    _crypt = None

try:
    import spwd
except ImportError:  # 个别发行版不带；回退直接解析 /etc/shadow
    spwd = None

try:
    import ssl
except ImportError:  # pragma: no cover
    ssl = None

try:
    import yaml
except ImportError:
    yaml = None

try:
    import requests
except ImportError:
    requests = None
else:
    try:
        requests.packages.urllib3.disable_warnings()
    except Exception:
        pass

IS_PY2 = sys.version_info[0] == 2
if IS_PY2:
    import httplib as _http_client
else:
    import http.client as _http_client

TOOL_VERSION = '1.0.0'
SECRET_PORT = 8154
SECRET_PATH_KV = '/api/v1/secret_service/data/kv'
SECRET_PATH_KV_DATA = '/api/v1/secret_service/data/kv-data'
SECRET_PATH_DELETE = '/api/v1/secret_service/data/data'
CHPASSWD_TIMEOUT = 30
HTTP_TIMEOUT = 15
KEY_RE = re.compile(r'^[\w.-]{1,255}$')
NAME_RE = re.compile(r'^[\w.-]{1,255}$')
USER_RE = re.compile(r'^[a-z_][a-z0-9_-]{0,31}$')
MAX_PASSWORD_LENGTH = 128

LOWER = 'abcdefghijklmnopqrstuvwxyz'
UPPER = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
DIGITS = '0123456789'
# 特殊字符集刻意排除：空格、引号、反斜杠、/ 与 :（路径与分隔符）、& ; | $ ~ ` > < （shell 元字符），
# 降低密码被写进脚本/配置文件时被截断或被 shell 解释的概率。
SPECIAL = '!@#%^*()_+=-[]{}?.'
COMPLEXITY = {
    u'低': {'length': 8, 'classes': [LOWER, DIGITS], 'desc': u'8 位，小写字母+数字'},
    u'中': {'length': 12, 'classes': [LOWER, UPPER, DIGITS], 'desc': u'12 位，大小写字母+数字'},
    u'高': {'length': 16, 'classes': [LOWER, UPPER, DIGITS, SPECIAL],
            'desc': u'16 位，大小写字母+数字+特殊字符（%s）' % SPECIAL},
}
CERT_DIRS = [
    '/usr/local/easyops/secret_service/conf/ssl',
    '/usr/local/easyops/api_gateway/conf/ssl',
    '/usr/local/easyops/secret_service/conf',
    '/usr/local/easyops/agent/conf/ssl',
    '/usr/local/easyops/conf/ssl',
]
CERT_NAMES = ['client', 'client.pem', 'client.crt', 'tls']
KEY_NAMES = ['client.key', 'client.pem', 'key.pem', 'tls.key']
IP_KEYS = ('ip', 'IP', 'hostIp', 'instanceIp', 'innerIp', 'manageIp', 'address')
NESTED_KEYS = ('properties', 'attrs', 'attributes', 'property_values', 'values')

LOGGER = logging.getLogger('host_password_change')


def _text(value):
    if value is None:
        return u''
    if IS_PY2:
        if isinstance(value, unicode):
            return value
        if isinstance(value, str):
            try:
                return value.decode('utf-8')
            except Exception:
                return value.decode('utf-8', 'replace')
        try:
            return unicode(value)
        except Exception:
            return unicode(str(value), 'utf-8', 'replace')
    return str(value)


def _bytes(value):
    text = _text(value)
    if isinstance(text, bytes):
        return text
    return text.encode('utf-8')


def _output_text(value):
    """PutStr/PutRow 在 py2 agent 中要求 utf-8 bytes，禁止隐式 ascii 编码。"""
    text = _text(value)
    if IS_PY2 and isinstance(text, unicode):
        return text.encode('utf-8')
    return text


def _json_load(value, default=None):
    if isinstance(value, (dict, list)):
        return value
    if value is None:
        return default
    text = _text(value).strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except Exception:
        return default


def _json_bytes(value):
    text = json.dumps(value, ensure_ascii=False)
    if IS_PY2 and isinstance(text, unicode):
        return text.encode('utf-8')
    if not isinstance(text, bytes):
        return text.encode('utf-8')
    return text


def _input(name, default=None):
    """平台把入参注入 globals；本地调试兼容环境变量、EASYOPS_TOOL_INPUT 与 argv k=v。"""
    value = globals().get(name)
    if value not in (None, ''):
        return value
    value = os.environ.get('EASYOPS_TOOL_' + name.upper())
    if value not in (None, ''):
        return value
    data = _json_load(os.environ.get('EASYOPS_TOOL_INPUT'), {})
    if isinstance(data, dict) and data.get(name) not in (None, ''):
        return data.get(name)
    for item in sys.argv[1:]:
        if '=' in item:
            key, val = item.lstrip('-').split('=', 1)
            if key == name:
                return val
    return default


def _setup_logging():
    """logging 模块 + 默认 ERROR（生产静默）；参数 log_level / 环境变量 EASYOPS_LOG_LEVEL、LOG_LEVEL 一键打明细。"""
    level_text = _text(_input('log_level') or os.environ.get('EASYOPS_LOG_LEVEL')
                       or os.environ.get('LOG_LEVEL') or 'ERROR').strip().upper()
    level = getattr(logging, level_text, None)
    if not isinstance(level, int):
        level = logging.ERROR
    logging.basicConfig(level=level, format='%(asctime)s %(levelname)s %(message)s')
    LOGGER.setLevel(level)
    for name in ('urllib3', 'requests'):
        logging.getLogger(name).setLevel(max(level, logging.WARNING))


_AGENT_CONFIG_CACHE = None


def _agent_config_host_org():
    """读取 agent conf.yaml 的 command server host 与 base client_id（org）。"""
    global _AGENT_CONFIG_CACHE
    if _AGENT_CONFIG_CACHE is not None:
        return _AGENT_CONFIG_CACHE
    path = (r'C:\easyOps\agent\conf\conf.yaml' if platform.system().lower() == 'windows'
            else '/usr/local/easyops/agent/conf/conf.yaml')
    try:
        with open(path, 'r') as stream:
            raw = stream.read()
        data = None
        if yaml is not None:
            try:
                data = yaml.safe_load(raw) or {}
            except Exception:
                data = None
        if isinstance(data, dict):
            org = ((data.get('base') or {}).get('client_id'))
            groups = ((data.get('command') or {}).get('server_groups') or [])
            hosts = (groups[0].get('hosts') or []) if groups else []
            host_value = hosts[0].get('ip') if hosts else ''
            host = _text(host_value).split(',')[0].strip()
            if host and org not in (None, ''):
                _AGENT_CONFIG_CACHE = (host, _text(org))
                return _AGENT_CONFIG_CACHE
        org_match = re.search(r'(?m)^\s*client_id\s*:\s*["\']?([^#\s"\']+)', raw)
        ip_match = re.search(r'(?m)^\s*ip\s*:\s*["\']?([^#\s"\']+)', raw)
        if org_match and ip_match:
            _AGENT_CONFIG_CACHE = (ip_match.group(1).split(',')[0].strip(), org_match.group(1))
            return _AGENT_CONFIG_CACHE
    except Exception as error:
        LOGGER.debug(u'[agent_config] read failed path=%s: %s', path, _text(error))
    return (u'', u'')


def _org():
    _, agent_org = _agent_config_host_org()
    org = agent_org or globals().get('EASYOPS_ORG') or os.environ.get('EASYOPS_ORG')
    if org in (None, ''):
        raise RuntimeError(u'缺少 agent 配置或 EASYOPS_ORG，无法构建内部请求')
    return _text(org)


def _user():
    return _text(globals().get('EASYOPS_USER') or os.environ.get('EASYOPS_USER') or 'easyops')


def _is_windows():
    return platform.system().lower() == 'windows'


def _is_root():
    return hasattr(os, 'geteuid') and os.geteuid() == 0


# ---------------------------------------------------------------------------
# 目标主机 IP
# ---------------------------------------------------------------------------
def _instance_ip(item, depth=0):
    """从平台注入的实例对象里取 IP；兼容属性平铺与属性包在 properties 等子键里的两种形态。"""
    if isinstance(item, dict):
        for name in IP_KEYS:
            value = item.get(name)
            if value not in (None, ''):
                if isinstance(value, (list, tuple)):
                    value = value[0] if value else ''
                return _text(value).split(',')[0].strip()
        if depth < 3:
            for name in NESTED_KEYS:
                nested = item.get(name)
                if isinstance(nested, dict):
                    found = _instance_ip(nested, depth + 1)
                    if found:
                        return found
        return u''
    return _text(item).strip().strip('[]').split(',')[0].strip().strip('"\'').strip()


def _local_ip():
    """本机对外的首选 IP：取一条通往平台地址的 UDP 套接字本地地址（不发包），失败返回空。"""
    _, agent_host = _agent_config_host_org()
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(1)
        sock.connect((agent_host or '8.8.8.8', 9))
        return sock.getsockname()[0]
    except Exception:
        return u''
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _target_ip():
    """确定本机在 CMDB 登记的 IP。

    平台按执行目标注入 @agents（cmdbInstances，cmdbAttrId=ip）：可能是本机对应的实例对象，
    也可能是实例列表（多目标执行时）。多实例时优先匹配本机 IP，匹配不到取第一个并在日志说明。
    """
    agents = _input('@agents')
    items = agents if isinstance(agents, (list, tuple)) else [agents]
    candidates = []
    for item in items:
        ip = _instance_ip(item)
        if ip:
            candidates.append(ip)
    local = _text(globals().get('EASYOPS_LOCAL_IP') or os.environ.get('EASYOPS_LOCAL_IP')).strip() or _local_ip()
    LOGGER.debug(u'[target] agents=%s local=%s', _text(agents)[:500], local)
    if len(candidates) > 1 and local in candidates:
        return local
    if candidates:
        if len(candidates) > 1 and local not in candidates:
            LOGGER.warn(u'[target] @agents 有 %d 个实例且无一匹配本机 IP %s，取第一个 %s',
                        len(candidates), local, candidates[0])
        return candidates[0]
    if local:
        LOGGER.debug(u'[target] @agents 未注入可识别的 IP，回退本机 IP %s', local)
        return local
    raise RuntimeError(u'无法确定本机 IP：@agents 未注入且本机地址获取失败')


# ---------------------------------------------------------------------------
# 密码
# ---------------------------------------------------------------------------
def _password_length(level, length_text):
    spec = COMPLEXITY[level]
    try:
        wanted = int(_text(length_text).strip() or 0)
    except ValueError:
        raise ValueError(u'密码长度必须是整数，当前：%s' % _text(length_text))
    if wanted < 0:
        raise ValueError(u'密码长度不能为负数，当前：%s' % wanted)
    size = wanted if wanted > 0 else spec['length']
    if size < spec['length']:
        raise ValueError(u'密码长度 %s 小于复杂度「%s」的下限 %s' % (size, level, spec['length']))
    if size > MAX_PASSWORD_LENGTH:
        raise ValueError(u'密码长度 %s 超过上限 %s' % (size, MAX_PASSWORD_LENGTH))
    return size


def generate_password(level, length_text='0'):
    """按复杂度档位生成随机密码：每类字符至少 1 个，其余从该档位全字符集取，打乱顺序。"""
    spec = COMPLEXITY.get(level)
    if spec is None:
        raise ValueError(u'密码复杂度只支持 %s，当前：%s' % (u'/'.join([k for k in COMPLEXITY]), _text(level)))
    size = _password_length(level, length_text)
    rnd = random.SystemRandom()
    alphabet = ''.join(spec['classes'])
    chars = [rnd.choice(pool) for pool in spec['classes']]
    chars += [rnd.choice(alphabet) for _ in range(size - len(chars))]
    rnd.shuffle(chars)
    return u''.join(chars)


def _b64(text):
    return base64.b64encode(_bytes(text)).decode('ascii')


def _unb64(text):
    return base64.b64decode(_text(text)).decode('utf-8', 'replace')


def render_key(template, ip, user):
    """把 key 模板渲染成密钥 data 的 key：{ip}=IP 点换下划线，{user}=系统用户。"""
    try:
        result = _text(template).format(ip=ip.replace('.', '_'), user=user)
    except (KeyError, IndexError, ValueError) as error:
        raise ValueError(u'key_template「%s」不合法（占位符只支持 {ip} 与 {user}）：%s'
                         % (_text(template), _text(error)))
    if not KEY_RE.match(result):
        raise ValueError(u'密钥 key「%s」不合法（须匹配 %s）：检查 key_template 与主机 IP、用户名'
                         % (result, KEY_RE.pattern))
    return result


# ---------------------------------------------------------------------------
# 密钥服务（mTLS）
# ---------------------------------------------------------------------------
class SecretAPIError(RuntimeError):
    def __init__(self, status, code, message, path):
        message = _text(message)
        RuntimeError.__init__(self, u'密钥服务返回 HTTP %s code=%s：%s（%s）' % (status, code, message, path))
        self.status = status
        self.code = code
        self.message = message
        self.not_found = (status == 404) or (u'实例不存在' in message)


def _is_value_map(item):
    return isinstance(item, dict) and all(isinstance(v, (str, unicode)) if IS_PY2
                                          else isinstance(v, str) for v in item.values())


def _redact(value, depth=0):
    """日志脱敏：data 的值、value 字段都是 base64 密文（等同明文），替换为 <redacted:len>。

    只有「值全为字符串的 data 映射」才当作 key→值 表来脱敏；密钥详情里外层的 data 还含
    name/alias/metadata 等子结构，不是值表，继续递归。
    """
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            key_text = _text(key)
            if key_text == 'data' and _is_value_map(item):
                out[key] = dict([(_text(k), u'<redacted:%s>' % len(_text(v))) for k, v in item.items()])
            elif key_text == 'value' and item:
                out[key] = u'<redacted:%s>' % len(_text(item))
            elif key_text == 'permission' and isinstance(item, dict):
                out[key] = u'<authorizers: %s>' % sum([len(v) for v in item.values()
                                                       if isinstance(v, (list, tuple))])
            elif depth < 6:
                out[key] = _redact(item, depth + 1)
            else:
                out[key] = u'<nested>'
        return out
    if isinstance(value, list):
        return [_redact(item, depth + 1) for item in value]
    return value


def _headers():
    return {
        'Content-Type': 'application/json',
        'org': _org(),
        'user': _user(),
        'Host': 'admin.easyops.local',
    }


def _secret_base():
    """密钥服务地址：平台注入的 EASYOPS_SECRET_HOST > agent conf 的平台地址 + 8154。"""
    value = _text(globals().get('EASYOPS_SECRET_HOST') or os.environ.get('EASYOPS_SECRET_HOST')).strip()
    if value:
        value = re.sub(r'^https?://', '', value).rstrip('/')
        if ':' not in value:
            value += ':%s' % SECRET_PORT
        return value
    agent_host, _ = _agent_config_host_org()
    if agent_host:
        return '%s:%s' % (agent_host, SECRET_PORT)
    raise RuntimeError(u'无法确定密钥服务地址：未注入 EASYOPS_SECRET_HOST，且读不到 agent conf.yaml')


def _find_cert(cert_dir):
    """定位 mTLS 客户端证书与私钥：显式目录优先，否则按常见安装路径探测。"""
    folder_list = [_text(cert_dir).strip()] if _text(cert_dir).strip() else list(CERT_DIRS)
    tried = []
    for folder in folder_list:
        for cert_name in CERT_NAMES:
            for ext in ('.cer', '.crt', '.pem', ''):
                cert = os.path.join(folder, cert_name + ext)
                for key_name in KEY_NAMES:
                    key = os.path.join(folder, key_name)
                    if os.path.isfile(cert) and os.path.isfile(key):
                        return cert, key
                tried.append(cert)
    raise RuntimeError(
        u'找不到密钥服务的客户端证书与私钥（已探测 %d 个候选路径，如 %s）。'
        u'请把 secret_service 的 conf/ssl/client.cer 与 client.key 放到本机受控目录后，'
        u'用参数 cert_dir 指定该目录' % (len(tried), tried[0] if tried else u'-'))


def _http_stdlib_mtls(method, host, port, path, payload, headers, cert, key):
    """标准库实现：手工建 TCP → 包 TLS（带客户端证书、跳过服务端主机名校验）→ 交给 HTTPSConnection 复用该 socket。"""
    if ssl is None:
        raise RuntimeError(u'当前 Python 无 ssl 模块，且未安装 requests，无法建立 mTLS 连接')
    raw_headers = {}
    for name, value in headers.items():
        raw_headers[_text(name)] = _bytes(value) if IS_PY2 else _text(value)
    sock = socket.create_connection((host, port), HTTP_TIMEOUT)
    try:
        if hasattr(ssl, 'SSLContext'):
            context = ssl.SSLContext(ssl.PROTOCOL_SSLv23)
            context.load_cert_chain(cert, key)
            context.check_hostname = False
            # 现网服务端证书无 IP/SAN，IP 直连校验不过；服务端身份由客户端证书双向认证兜底。
            context.verify_mode = ssl.CERT_NONE
            tls_sock = context.wrap_socket(sock)
        else:  # Python 2.7.9 之前的 ssl 没有 SSLContext
            tls_sock = ssl.wrap_socket(sock, keyfile=key, certfile=cert, cert_reqs=ssl.CERT_NONE)
        conn = _http_client.HTTPSConnection(host, port, timeout=HTTP_TIMEOUT)
        conn.sock = tls_sock
        try:
            conn.request(method, path, payload, raw_headers)
            response = conn.getresponse()
            raw = response.read()
            status = response.status
        finally:
            conn.close()
    finally:
        try:
            sock.close()
        except Exception:
            pass
    return status, raw


def _http_mtls(method, path, body=None, cert=None, key=None):
    """经 mTLS 调密钥服务，返回解析后的 JSON。HTTP ≥400 或业务 code≠0 抛 SecretAPIError。"""
    host_port = _secret_base()
    host, _, port_text = host_port.partition(':')
    port = int(port_text or SECRET_PORT)
    headers = _headers()
    payload = _json_bytes(body) if body is not None else None
    LOGGER.debug(u'[secret] %s https://%s%s body=%s', method, host_port, path,
                 _redact(body) if body is not None else None)
    if requests is not None:
        raw_headers = dict([(_text(k), _bytes(v) if IS_PY2 else _text(v)) for k, v in headers.items()])
        response = requests.request(method, 'https://%s%s' % (host_port, path), data=payload,
                                    headers=raw_headers, cert=(cert, key), verify=False,
                                    timeout=HTTP_TIMEOUT)
        status, raw = response.status_code, response.content
    else:
        status, raw = _http_stdlib_mtls(method, host, port, path, payload, headers, cert, key)
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else _text(raw)
    try:
        data = json.loads(text)
    except Exception:
        data = text
    LOGGER.debug(u'[secret] <- HTTP %s body=%s', status, _redact(data))
    if status >= 400:
        message = data.get('error') if isinstance(data, dict) else text
        code = data.get('code') if isinstance(data, dict) else ''
        raise SecretAPIError(status, code, _text(message)[:500] or text[:500], path)
    if isinstance(data, dict) and data.get('code') not in (None, 0, '0'):
        raise SecretAPIError(status, data.get('code'),
                             _text(data.get('error') or data.get('codeExplain'))[:500], path)
    return data


def secret_get(name, cert, key):
    """读密钥；不存在返回 None（v1 对不存在的 name 回 HTTP 500『实例不存在』，get_value 回 404）。"""
    try:
        data = _http_mtls('GET', '%s/%s' % (SECRET_PATH_KV, name), cert=cert, key=key)
    except SecretAPIError as error:
        if error.not_found:
            return None
        raise
    payload = data.get('data') if isinstance(data, dict) else None
    return payload if isinstance(payload, dict) else None


def secret_read_value(name, key_name, cert, key):
    data = _http_mtls('GET', '%s/%s/key/%s' % (SECRET_PATH_KV, name, key_name), cert=cert, key=key)
    return _text((data.get('data') or {}).get('value'))


def secret_write(name, key_name, value_b64, existing, cert, key, meta):
    """写入一个 key：密钥已存在 → 取回原 data 合并后整体替换；不存在 → 新建。

    返回 (动作, 原 data 的副本)；原 data 用于改密失败时恢复。
    """
    if existing is not None:
        old_data = dict(existing.get('data') or {})
        new_data = dict(old_data)
        new_data[key_name] = value_b64
        _http_mtls('PUT', '%s/%s' % (SECRET_PATH_KV_DATA, name),
                   body={'data': new_data}, cert=cert, key=key)
        return 'updated', old_data
    _http_mtls('POST', SECRET_PATH_KV, body={
        'name': name, 'alias': _text(meta.get('alias')), 'description': _text(meta.get('description')),
        'category': _text(meta.get('category')), 'data': {key_name: value_b64},
    }, cert=cert, key=key)
    return 'created', None


def secret_restore(name, action_done, old_data, cert, key):
    """把密钥库恢复到写入前的状态（仅当改密失败时调用）。返回失败原因列表（空=恢复成功）。"""
    errors = []
    try:
        if action_done == 'created':
            _http_mtls('DELETE', '%s/%s' % (SECRET_PATH_DELETE, name), cert=cert, key=key)
        else:
            _http_mtls('PUT', '%s/%s' % (SECRET_PATH_KV_DATA, name),
                       body={'data': old_data}, cert=cert, key=key)
    except Exception as error:
        errors.append(u'%s：%s' % (u'删除本次新建的密钥失败' if action_done == 'created' else u'回写旧 data 失败',
                                 _text(error)))
    return errors


# ---------------------------------------------------------------------------
# 主机侧：用户、认证方式、shadow、改密
# ---------------------------------------------------------------------------
def _passwd_sources():
    try:
        with open('/etc/nsswitch.conf', 'r') as stream:
            for line in stream:
                parts = line.split('#', 1)[0].split()
                if len(parts) >= 2 and parts[0] == 'passwd':
                    return [item.split('[', 1)[0] for item in parts[1:] if item]
    except Exception as error:
        LOGGER.debug(u'[nsswitch] read failed: %s', _text(error))
        return []
    return []


def check_local_user(user):
    """用户必须是本地用户，且本机 passwd 查询以 files 为首选源；集中认证直接拒绝。"""
    if not USER_RE.match(user):
        raise ValueError(u'系统用户名「%s」不合法（须匹配 %s）' % (user, USER_RE.pattern))
    try:
        pwd.getpwnam(user)
    except KeyError:
        raise ValueError(u'用户「%s」不存在' % user)
    local_seen = False
    try:
        with open('/etc/passwd', 'r') as stream:
            for line in stream:
                if line.split(':', 1)[0] == user:
                    local_seen = True
                    break
    except Exception as error:
        LOGGER.debug(u'[passwd] read failed: %s', _text(error))
    if not local_seen:
        raise ValueError(u'用户「%s」不在本机 /etc/passwd（可能来自 LDAP 等集中认证），不处理' % user)
    sources = _passwd_sources()
    if not sources:
        raise ValueError(u'读不到 /etc/nsswitch.conf 的 passwd 配置，无法确认认证方式，不处理')
    if sources[0] != 'files':
        raise ValueError(u'本机 passwd 首选认证源是「%s」而非 files（集中认证），改本地密码不会生效，不处理'
                         % sources[0])


def _shadow_entry(user):
    """返回 shadow 的哈希字段；优先 spwd，回退解析 /etc/shadow。读不到返回 None。"""
    if spwd is not None:
        try:
            return spwd.getspnam(user).sp_pwdp
        except Exception as error:
            LOGGER.debug(u'[shadow] spwd failed: %s', _text(error))
    try:
        with open('/etc/shadow', 'r') as stream:
            for line in stream:
                fields = line.rstrip('\n').split(':')
                if fields[0] == user:
                    return fields[1]
    except Exception as error:
        LOGGER.debug(u'[shadow] read failed: %s', _text(error))
    return None


def _crypt_salt(hash_text):
    """取 crypt 的完整 salt 前缀（到最后一个 $ 为止）。

    $6$rounds=5000$abc$… → $6$rounds=5000$abc$ ；$y$j9T$abc$… → $y$j9T$abc$ ；$1$ab$… → $1$ab$ ；
    DES（无 $ 的 13 位）→ 前 2 位。其它形态返回 None。
    """
    if '$' not in hash_text:
        return hash_text[:2] if len(hash_text) == 13 else None
    return hash_text.rsplit('$', 1)[0] + '$'


# 只对这些哈希类型做密码反算（glibc/libxcrypt 明确支持）：MD5 / SHA-256 / SHA-512 / yescrypt，外加 DES。
# 其余类型（bcrypt $2a$/$2b$、argon2、scrypt …）crypt 的返回值不可靠（libxcrypt 对不支持的类型可能
# 返回一个格式合法但不相等的值，而不是 *0），一律只做「哈希已变化」的对比。
CRYPT_VERIFIED_IDS = ('1', '5', '6', 'y')


def _crypt_id(hash_text):
    if '$' not in hash_text:
        return 'des'
    return hash_text.split('$')[1] if hash_text.startswith('$') else u''


# verify_password 的状态：
VERIFY_OK = 'ok'                # 确认新密码已生效
VERIFY_CHANGED = 'changed'      # shadow 已变为非锁定的新哈希，但无法反算确认
VERIFY_UNCHANGED = 'unchanged'  # shadow 没变 / 仍锁定 → 密码没有改成功
VERIFY_MISMATCH = 'mismatch'    # shadow 已变化，但反算结果不一致（状态不确定，需人工核对）


def verify_password(password, new_hash, old_hash):
    """校验新密码是否已生效。返回 (状态, 方式, 说明)，状态取值见 VERIFY_*。

    - 哈希未变化或仍是锁定/无密码 → VERIFY_UNCHANGED（密码肯定没改）。
    - 哈希已变化且类型在 CRYPT_VERIFIED_IDS 内：crypt(新密码, 当前 salt) 与 shadow 比对，
      一致 → VERIFY_OK，不一致 → VERIFY_MISMATCH。
    - 哈希已变化但类型无法可靠反算（或本机 Python 无 crypt 模块）→ VERIFY_CHANGED，说明里注明未反算。
    """
    if not new_hash:
        return VERIFY_UNCHANGED, u'读取 shadow', u'改密后读不到该用户的 shadow 记录'
    if new_hash == old_hash:
        return VERIFY_UNCHANGED, u'对比 shadow', u'shadow 哈希未变化，密码没有改成功'
    if new_hash.startswith('!') or new_hash.startswith('*'):
        return VERIFY_UNCHANGED, u'对比 shadow', u'新哈希仍是锁定/无密码状态'
    kind = _crypt_id(new_hash)
    salt = _crypt_salt(new_hash)
    if _crypt is not None and salt and kind in CRYPT_VERIFIED_IDS:
        computed = None
        try:
            computed = _crypt.crypt(password, salt)
        except Exception as error:
            LOGGER.debug(u'[verify] crypt raised: %s', _text(error))
        if computed and computed not in ('*0', '*1'):
            if computed == new_hash:
                return VERIFY_OK, u'密码反算', u'用新密码反算与 shadow 一致（哈希类型 %s）' % kind
            return VERIFY_MISMATCH, u'密码反算', (u'用新密码反算与 shadow 不一致（哈希类型 %s）' % kind)
    return VERIFY_CHANGED, u'变化对比', (u'shadow 哈希已变化且非锁定态；哈希类型 %s 无法在本机可靠反算'
                                     u'（或 Python 无 crypt 模块），未做密码反算校验' % kind)


def change_password(user, password):
    """用 chpasswd 改密：密码经 stdin 传入，不出现在命令行参数与日志中。返回 (ok, 说明)。"""
    if _is_windows():
        return False, u'本工具只支持 Linux 主机'
    try:
        proc = subprocess.Popen(['chpasswd'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
    except OSError as error:
        return False, u'无法启动 chpasswd：%s' % _text(error)
    try:
        try:
            proc.stdin.write(_bytes(user + ':' + password + '\n'))
            proc.stdin.close()
        except (IOError, OSError) as error:
            proc.kill()
            proc.wait()
            return False, u'向 chpasswd 写入失败：%s' % _text(error)
        deadline = time.time() + CHPASSWD_TIMEOUT
        while proc.poll() is None:
            if time.time() > deadline:
                proc.kill()
                proc.wait()
                return False, u'chpasswd 超过 %s 秒未结束，已终止' % CHPASSWD_TIMEOUT
            time.sleep(0.1)
        out = _text(proc.stdout.read()).strip() if proc.stdout is not None else u''
        err = _text(proc.stderr.read()).strip() if proc.stderr is not None else u''
        if out:
            LOGGER.debug(u'[chpasswd] stdout=%s', out)
        if err:
            LOGGER.debug(u'[chpasswd] stderr=%s', err)
        if proc.returncode != 0:
            return False, u'chpasswd 退出码 %s：%s' % (proc.returncode, err or out or u'无输出')
        return True, u''
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def _meta():
    return {
        'alias': _text(_input('secret_alias', u'主机密码')),
        'description': _text(_input('secret_description', u'主机账号密码，由改密流程自动维护')),
        'category': _text(_input('secret_category', u'OS系统')),
    }


def _params():
    user = _text(_input('os_user')).strip()
    if not user:
        raise ValueError(u'缺少系统用户名 os_user')
    action = _text(_input('action', u'预览')).strip() or u'预览'
    if action not in (u'预览', u'执行'):
        raise ValueError(u'动作只支持 预览/执行，当前：%s' % action)
    level = _text(_input('complexity', u'高')).strip() or u'高'
    if level not in COMPLEXITY:
        raise ValueError(u'密码复杂度只支持 %s，当前：%s' % (u'/'.join([k for k in COMPLEXITY]), level))
    length = _text(_input('password_length', '0')).strip() or '0'
    secret_name = _text(_input('secret_name', 'password')).strip() or 'password'
    if not NAME_RE.match(secret_name):
        raise ValueError(u'密钥名「%s」不合法（须匹配 %s）' % (secret_name, NAME_RE.pattern))
    key_template = _text(_input('key_template', '{ip}_{user}')).strip() or '{ip}_{user}'
    return {
        'user': user, 'action': action, 'level': level, 'length': length,
        'secret_name': secret_name, 'key_template': key_template,
        'cert_dir': _text(_input('cert_dir', '')).strip(),
    }


def put_str(key, value):
    """输出一个标量参数（平台 PutStr）。不在平台环境里（本地调试/测试，没有 PutStr）时写 stderr，
    保证结果与失败原因一定看得到——不能退回成 WARNING 日志：默认日志级别是 ERROR，那样会「退出码 1 却没有任何输出」。"""
    text = _output_text(value)
    try:
        PutStr(key, text)  # noqa: F821 (平台注入)
    except NameError:
        line = u'[%s] %s\n' % (key, _text(text))
        try:
            if IS_PY2:
                sys.stderr.write(_bytes(line))
            else:
                sys.stderr.write(line)
            sys.stderr.flush()
        except Exception:
            pass


def _emit(result, summary, report):
    for name, value in (('result', result), ('summary', summary), ('report', report)):
        try:
            put_str(name, value)
        except Exception as error:
            LOGGER.error(u'[output] PutStr(%s) failed: %s', name, _text(error))


def _report(title, lines, extra=None):
    body = [u'%s' % title] + [u'  %s' % item for item in lines]
    if extra:
        body += [u'  %s' % item for item in extra]
    return u'\n'.join(body)


def main():
    _setup_logging()
    is_root = _is_root()
    params = _params()
    user, action, level = params['user'], params['action'], params['level']
    secret_name, key_template = params['secret_name'], params['key_template']
    LOGGER.info(u'[main] action=%s user=%s complexity=%s length=%s secret=%s tool_version=%s http=%s root=%s',
                action, user, level, params['length'], secret_name, TOOL_VERSION,
                'requests' if requests is not None else 'httplib', is_root)
    hostname = socket.gethostname()
    ip = _target_ip()
    key_name = render_key(key_template, ip, user)
    size = _password_length(level, params['length'])

    lines = [u'主机：%s（%s）' % (ip, hostname),
             u'系统用户：%s' % user,
             u'密码复杂度：%s（%s 位）' % (level, COMPLEXITY[level]['desc'] if size == COMPLEXITY[level]['length']
                                     else u'%s，自定义长度 %s' % (COMPLEXITY[level]['desc'], size)),
             u'密钥：%s / key=%s' % (secret_name, key_name)]
    problems = []
    try:
        check_local_user(user)
    except ValueError as error:
        problems.append(_text(error))
    if not is_root:
        problems.append(u'当前不是 root（修改密码需要 root）')
    old_hash = _shadow_entry(user) if is_root and not problems else None
    if is_root and not problems and old_hash is None:
        problems.append(u'读不到用户 %s 的 shadow 记录' % user)
    if old_hash:
        lines.append(u'当前密码状态：%s' % (u'已锁定或无密码，修改后变为可登录'
                                         if old_hash.startswith('!') or old_hash.startswith('*') else u'正常'))

    # 密钥服务可达性与证书：预览也检查，把证书/网络/权限问题挡在改密之前。
    cert = key = None
    existing = None
    try:
        cert, key = _find_cert(params['cert_dir'])
        LOGGER.debug(u'[cert] cert=%s key=%s', cert, key)
        existing = secret_get(secret_name, cert, key)
        lines.append(u'密钥服务：可访问（https://%s）；密钥「%s」%s' % (
            _secret_base(), secret_name,
            u'已存在，将追加/替换该 key' if existing is not None else u'不存在，将新建'))
        if existing is not None and key_name in (existing.get('data') or {}):
            lines.append(u'该 key 已有旧值，将被覆盖')
    except Exception as error:
        problems.append(u'密钥服务检查失败：%s' % _text(error))

    if problems:
        _emit(u'failed', u'主机=%s 用户=%s 密钥key=%s 结果=未执行（前置检查未通过）' % (ip, user, key_name),
              _report(u'主机密码修改【未执行】——前置检查未通过：', lines, [u'问题：'] + problems))
        return 1

    if action == u'预览':
        _emit(u'success', u'主机=%s 用户=%s 密钥key=%s 结果=预览通过（未改密、未写密钥库）' % (ip, user, key_name),
              _report(u'主机密码修改【预览】——未改密、未写密钥库：', lines, [
                  u'执行时的动作：先%s，再修改本机用户 %s 的密码并校验 shadow'
                  % (u'更新密钥 %s 的 key %s' % (secret_name, key_name)
                     if existing is not None else u'新建密钥 %s 并写入 key %s' % (secret_name, key_name), user)]))
        return 0

    # ---- 执行：先密钥库（可回滚），后主机密码（不可逆）----
    password = generate_password(level, params['length'])
    value_b64 = _b64(password)
    action_done, old_data = secret_write(secret_name, key_name, value_b64, existing, cert, key, _meta())
    LOGGER.info(u'[main] secret %s (%s), key=%s', secret_name, action_done, key_name)
    try:
        if secret_read_value(secret_name, key_name, cert, key) != value_b64:
            raise RuntimeError(u'密钥库回读的值与写入值不一致')
    except Exception as error:
        rollback = secret_restore(secret_name, action_done, old_data, cert, key)
        note = u'；密钥库已恢复' if not rollback else u'；⚠️密钥库回滚失败，需人工核对'
        _emit(u'failed', u'主机=%s 用户=%s 密钥key=%s 结果=失败（密钥库回读不一致，主机未改密%s）'
              % (ip, user, key_name, note),
              _report(u'主机密码修改【失败】——密钥库写入后回读校验未通过，主机密码未改：', lines,
                      [u'原因：%s' % _text(error),
                       u'密钥库回滚：%s' % (u'已恢复为写入前的值' if not rollback else u'；'.join(rollback))]))
        return 1

    ok, detail = change_password(user, password)
    state = VERIFY_UNCHANGED
    how, verify_detail = u'修改密码', detail
    if ok:
        state, how, verify_detail = verify_password(password, _shadow_entry(user), old_hash)
    if ok and state in (VERIFY_OK, VERIFY_CHANGED):
        del password
        lines.append(u'主机校验：%s：%s' % (how, verify_detail))
        lines.append(u'密钥库：%s，回读与写入值一致' % (u'已更新 key' if action_done == 'updated' else u'已新建密钥'))
        _emit(u'success', u'主机=%s 用户=%s 密码复杂度=%s 密钥=%s/%s 结果=成功' % (
            ip, user, level, secret_name, key_name), _report(u'主机密码修改【成功】：', lines))
        return 0

    if state == VERIFY_MISMATCH:
        # 状态不确定：shadow 已变成新哈希，只是反算没对上（可能是本机 crypt 对该类型的兼容问题）。
        # 这时【不回滚】密钥库——若主机其实已改成功，回滚会把唯一的新密码弄丢；保留新值并报失败待人工核对。
        _emit(u'failed', u'主机=%s 用户=%s 密钥key=%s 结果=失败（%s；密钥库保留本次新密码，需人工核对）'
              % (ip, user, key_name, verify_detail[:120]),
              _report(u'主机密码修改【失败】——主机密码校验未通过，⚠️需人工核对：', lines, [
                  u'原因：%s' % verify_detail,
                  u'shadow 哈希已变化：主机密码【可能已是】本次生成的新密码，其值已保存在密钥 %s 的 key %s 中'
                  % (secret_name, key_name),
                  u'若登录验证发现主机仍是旧密码，请把该 key 恢复为旧值或重新执行本工具']))
        return 1

    # 确定主机密码没有改成功（chpasswd 失败，或 shadow 未变化/仍锁定）→ 把密钥库恢复为写入前的值。
    reason = detail if not ok else verify_detail
    rollback = secret_restore(secret_name, action_done, old_data, cert, key)
    if rollback:
        title = u'主机密码修改【失败】——⚠️密钥库回滚失败，需人工核对密钥 %s 与主机 %s：' % (secret_name, ip)
        tail = [u'原因：%s' % reason] + [u'回滚失败：%s' % item for item in rollback]
        note = u'；⚠️密钥库回滚失败，需人工核对'
    else:
        title = u'主机密码修改【失败】——主机密码未改动，密钥库已恢复为写入前的值：'
        tail = [u'原因：%s' % reason]
        note = u'；密钥库已恢复'
    _emit(u'failed', u'主机=%s 用户=%s 密钥key=%s 结果=失败（%s%s）' % (
        ip, user, key_name, reason[:120], note), _report(title, lines, tail))
    return 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as error:
        LOGGER.exception(u'[host_password_change] 执行失败: %s', _text(error))
        try:
            _emit(u'failed', u'结果=失败（%s）' % _text(error)[:160],
                  u'主机密码修改【失败】：%s' % _text(error))
        except Exception:
            pass
        sys.exit(1)
