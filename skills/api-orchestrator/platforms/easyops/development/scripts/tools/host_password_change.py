# -*- coding: utf-8 -*-
"""EasyOps 工具：主机密码修改（并同步到密钥管理）。

功能：
    在【每台目标主机本地】以最高权限执行（Linux 为 root，Windows 为 SYSTEM/管理员）：
    按密码复杂度生成随机密码 → 更新密钥管理（EasyOps 密钥管理）→ 修改指定账户的密码 → 校验密码已生效
    → 回读密钥校验。多台主机各自独立执行、各自独立密码、各自一个密钥 key，单台失败不影响其它主机。
    支持 Linux 与 Windows 主机。

各平台的做法：
                      Linux                                    Windows
    账户检查          必须在 /etc/passwd 里，且认证首选 files    必须是本机本地账户（域账户不处理）
    修改密码          chpasswd（密码经 stdin 传入）              NetUserSetInfo(level=1003)（密码经内存指针传入）
    校验              shadow 哈希反算                           用新密码做一次本机网络登录（LogonUserW）
    所需身份          root                                      SYSTEM 或管理员

执行顺序与安全设计（顺序是有意为之，不要调整）：
    ① 前置检查（权限、账户是本地账户、本机走本地认证、密钥服务可连可读）
    ② 生成新密码（系统安全随机源）
    ③ 先更新密钥库并回读校验        ← 可回滚的一步先做
    ④ 再改主机密码并校验            ← 不可逆的一步后做
    ⑤ 失败处理按「后续步骤走到哪、主机密码到底改没改」区分：
       · 密钥库写入或回读出错 → 按写入前的状态恢复密钥库，主机密码不动
       · 确定没改成（改密调用报错，或校验判定密码未生效）→ 把密钥库恢复为写入前的值
       · 状态不确定（校验没法确认）→ 【不回滚】，密钥库保留新密码并报失败待人工核对，
         因为此时主机密码可能已是新密码，回滚会把唯一的新密码弄丢
    这样任何一步失败都有恢复路径：不会出现「主机密码已改但没有人知道新密码」，
    也不会长期留下「密钥库是新密码、主机还是旧密码」的不一致。

Linux 账户检查：只处理「解析到本机」的本地账户——系统按 /etc/nsswitch.conf 的认证源顺序解析这个账户名时，
    得到的必须就是 /etc/passwd 里的那条（uid、gid、家目录、shell 都一致）。判据是解析结果，不是认证源里谁排第一：
    接入了 LDAP/AD（sssd）的主机常写成「passwd: sss files」，本地账户照样解析到本地条目、用本地密码登录。
    拒绝的只有两种：账户只在集中认证里（/etc/passwd 没有）；两边有同名账户而系统解析到的是集中认证那条。
    nsswitch.conf 只用于报告（读不到时注明，不影响判断）。
    （1.0.0 在这里有个 bug：比较库名时没去掉「passwd:」后面的冒号，导致任何主机都通不过；1.0.1 修复。
      1.0.1～1.0.3 只看认证源首位是否为 files，把接入了 sssd 的主机上的本地账户也全拦了；1.0.4 改为看解析结果。）
版本沿革：1.0.1 修复认证方式检查、写入出错时也回滚、兼容 Windows；
          1.0.2 回滚改为「以当前数据为准、只撤销本次这一个 key、删除前先确认确是本次新建的密钥」，
                修正 Python 2 的 shadow 字段名（sp_pwd），修正报告里复杂度一行的文案。
          1.0.3 前置检查失败时把原因写进摘要与报告的第一行、把完整报告写进执行日志（默认日志级别即可见），
                每项检查列出取值与建议，运行环境（系统、Python、证书目录、密钥服务地址）一并写进报告。
          1.0.4 账户检查的判据由「认证源首位是 files」改为「系统解析结果与 /etc/passwd 一致」，
                接入了 LDAP/AD（nsswitch 写作 sss 在前）的主机上的本地账户不再被误拦。
          1.0.5 入参说明更正（不再写「以本地文件为首选认证源」）；交付物改为可直接导入工具库的工具包，不再附带流程。

入参（平台注入 globals 同名变量；本地调试可用环境变量/argv 兜底）：
    @agents          执行目标（必填，cmdbInstances，HOST 模型，取 ip）
    os_user          账户名（必填）：Linux 填系统用户名如 root；Windows 填本地账户名如 Administrator
    complexity       密码复杂度（枚举 低/中/高，默认 高）
                     低=8 位 小写字母+数字；中=12 位 大小写字母+数字；
                     高=16 位 大小写字母+数字+特殊字符。各档位均保证每类字符至少 1 个
                     （Windows 主机若启用了密码复杂性策略，「低」档可能被系统拒绝，报告中会说明返回码）
    password_length  密码长度（可选，默认 0=用档位默认长度；指定时不得小于档位默认长度）
    secret_name      密钥管理里的密钥名（默认 password）
    key_template     密钥 data 的 key 模板（默认 {ip}_{user}；占位符 {ip}=主机 IP 点换下划线、{user}=账户名）
    secret_alias     新建密钥时的别名（默认 主机密码；密钥已存在时不使用）
    secret_description 新建密钥时的描述（默认 主机账号密码，由改密流程自动维护；密钥已存在时不使用）
    secret_category  新建密钥时的分类（默认 OS系统；密钥已存在时不使用）
    cert_dir         密钥服务 mTLS 客户端证书目录（可选，默认自动探测；需含 client 证书与私钥）
    action           动作（枚举 预览/执行，默认 预览）
                     预览=只做前置检查并报告将要做什么，不改密、不写密钥库
                     执行=按上面的顺序真正执行
    log_level        日志级别（枚举 ERROR/WARN/INFO/DEBUG，默认 ERROR）

安全约束：
    · 密码只存在于本进程内存与发往密钥服务的 HTTPS 请求体中：不进命令行参数（Linux 的 chpasswd 走 stdin，
      Windows 走内存指针）、不落盘、不进日志、不进输出参数。日志里的密钥值一律脱敏为 <redacted:len>。
    · 只处理本地账户，且系统解析到的就是本机那条（Linux 比对解析结果与 /etc/passwd，Windows 查本机 SAM）；
      由集中认证（LDAP/SSSD/Winbind、Windows 域账户）提供或覆盖的账户直接失败，
      不做「改了本地但实际登录不走本地」的无效修改。
    · 密钥服务是 mTLS：证书目录找不到、或读不到该密钥（无权限/网络不通）时在改密【之前】失败。
      每台执行主机都要有这份证书——Windows 主机没有默认位置，需把证书放到受控目录并用 cert_dir 指定。
    · 输出参数只含主机、账户、密钥 key、状态与原因，不含密码。

输出：
    PutStr("result", ...)   success / failed
    PutStr("summary", ...)  一行汇总；未通过前置检查时在这一行里直接列出是哪几项没过
    PutStr("report", ...)   执行报告（完整文本，不含密码）：未通过的检查与建议、每项检查的取值、运行环境
    失败时（任何原因）另外把摘要与完整报告写进日志（LOGGER.error，默认日志级别就能看到）——
    平台的执行详情主要展示脚本输出，输出参数里的报告常常只露第一行。

密钥管理接口（v1，现网实测 2026-12-07）：
    GET    /api/v1/secret_service/data/kv/{name}            读密钥（值=标准 base64）
    GET    /api/v1/secret_service/data/kv/{name}/key/{key}  读单个值
    PUT    /api/v1/secret_service/data/kv-data/{name}       只替换 data（整体替换，须回传完整 data）
    POST   /api/v1/secret_service/data/kv                   新建密钥
    DELETE /api/v1/secret_service/data/data/{name}          删除密钥
    ⚠️不要用 PUT /api/v1/secret_service/data/kv/{name} 做更新——它不回传 data 会把密钥值清空。

运行环境：EasyOps agent（sandboxRun=false；Linux 以 root、Windows 以 SYSTEM 执行；Python 2.7）/ 本地 Python 3。
依赖：requests 优先（EasyOps Linux agent 自带，用于 mTLS）；未安装时回退标准库 httplib + ssl（Windows agent 靠这条）。
      Windows 上另需标准库 ctypes（调系统接口设密码与做登录验证）。
验证范围：本地测试覆盖 Linux 的全部逻辑；Windows 只覆盖分支处理，调系统接口的 4 个 _win_* 函数
      （_win_is_admin / _win_net_user_get_flags / _win_net_user_set_password / _win_logon_check）只能在 Windows 真机上验证。
      各平台在真实主机上的验证记录见 platforms 知识库 flows/build-host-password-change-flow.yaml。
"""
import base64
import errno
import json
import logging
import os
import platform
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
except ImportError:  # 个别发行版不带，Windows 上没有；回退直接解析 /etc/shadow
    spwd = None

try:
    import pwd
except ImportError:  # Unix 专有模块，Windows 上没有（Windows 走 check_local_user_windows）
    pwd = None

try:
    import ctypes
except ImportError:  # Windows 上调系统接口设密码、做登录验证要用；Linux 不需要
    ctypes = None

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

TOOL_VERSION = '1.0.5'
SECRET_PORT = 8154
SECRET_PATH_KV = '/api/v1/secret_service/data/kv'
SECRET_PATH_KV_DATA = '/api/v1/secret_service/data/kv-data'
SECRET_PATH_DELETE = '/api/v1/secret_service/data/data'
CHPASSWD_TIMEOUT = 30
HTTP_TIMEOUT = 15
# 密钥名与 key 的字符集写成显式的 ASCII 字符类：密钥服务后端（Go）的 \w 只匹配 ASCII，
# 用 Python 的 \w 会放过中文，导致本地校验通过而服务端拒绝。
KEY_RE = re.compile(r'^[0-9A-Za-z_.-]{1,255}$')
NAME_RE = re.compile(r'^[0-9A-Za-z_.-]{1,255}$')
USER_RE = re.compile(r'^[a-z_][a-z0-9_-]{0,31}$')                # Linux 系统用户名
WIN_USER_BAD_CHARS = re.compile(r'["/\\\[\]:;|=,+*?<>]')         # Windows 本地账户名不允许的字符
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
    'C:\\easyOps\\agent\\conf\\ssl',      # Windows agent：没有密钥服务组件，证书需人工放到受控目录（或用 cert_dir 指定）
]
CERT_NAMES = ['client', 'client.pem', 'client.crt', 'tls']
KEY_NAMES = ['client.key', 'client.pem', 'key.pem', 'tls.key']
IP_KEYS = ('ip', 'IP', 'hostIp', 'instanceIp', 'innerIp', 'manageIp', 'address')
NESTED_KEYS = ('properties', 'attrs', 'attributes', 'property_values', 'values')

# ---- Windows：系统接口返回码的说明（只收录与设密码、登录验证有关的）----
WIN_UF_ACCOUNTDISABLE = 0x0002           # 本地账户「已禁用」标志位
WIN_ERROR_TEXT = {
    5: u'拒绝访问（需要管理员或 SYSTEM 身份）',
    86: u'密码不符合本机密码策略（如复杂性、长度要求）',
    2221: u'本地账户不存在',
    2244: u'密码被拒绝（不符合密码策略或账户限制）',
    2245: u'密码比策略要求的最短长度短——换更高的密码复杂度档位',
    2246: u'密码与最近用过的重复（密码历史策略），或距上次修改太近（最短密码期限）',
    2247: u'密码不符合密码策略要求（长度、复杂性、历史）——换更高的密码复杂度档位',
}
# LogonUser 的这些返回码表示「密码是对的，但账户当前状态不允许这样登录」。
WIN_LOGON_STATE_ERRORS = {
    1327: u'账户限制（如只允许从控制台登录）',
    1330: u'密码已过期，登录前必须更改',
    1331: u'账户已禁用',
    1385: u'该账户不允许网络方式登录',
    1907: u'账户被要求下次登录时更改密码',
    1909: u'账户已锁定',
}
WIN_LOGON_BAD_PASSWORD = 1326            # 用户名或密码错误（系统不区分是哪一样）
WIN_LOGON_NETWORK = 3                    # LOGON32_LOGON_NETWORK：不建立交互会话的网络登录
WIN_LOGON_PROVIDER_DEFAULT = 0
WIN_LEVEL_SET_PASSWORD = 1003            # USER_INFO_1003：只含新密码

if ctypes is not None:
    class _WinUserInfo1(ctypes.Structure):
        """USER_INFO_1（NetUserGetInfo level=1）。这里只用到 usri1_flags，前面的字段必须按真实布局列全才能取对位置。"""
        _fields_ = [
            ('usri1_name', ctypes.c_void_p), ('usri1_password', ctypes.c_void_p),
            ('usri1_password_age', ctypes.c_uint32), ('usri1_priv', ctypes.c_uint32),
            ('usri1_home_dir', ctypes.c_void_p), ('usri1_comment', ctypes.c_void_p),
            ('usri1_flags', ctypes.c_uint32), ('usri1_script_path', ctypes.c_void_p),
            ('usri1_auth_flags', ctypes.c_uint32), ('usri1_full_name', ctypes.c_void_p),
            ('usri1_usr_comment', ctypes.c_void_p), ('usri1_parms', ctypes.c_void_p),
            ('usri1_workstations', ctypes.c_void_p), ('usri1_last_logon', ctypes.c_uint32),
            ('usri1_last_logoff', ctypes.c_uint32), ('usri1_acct_expires', ctypes.c_uint32),
            ('usri1_max_storage', ctypes.c_uint32), ('usri1_units_per_week', ctypes.c_uint32),
            ('usri1_logon_hours', ctypes.c_void_p), ('usri1_bad_pw_count', ctypes.c_uint32),
            ('usri1_num_logons', ctypes.c_uint32), ('usri1_logon_server', ctypes.c_void_p),
            ('usri1_country_code', ctypes.c_uint32), ('usri1_code_page', ctypes.c_uint32),
        ]
else:  # pragma: no cover（非 Windows 或缺 ctypes）
    _WinUserInfo1 = None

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


class _SafeStream(object):
    """日志输出包装：遇到当前输出编码写不了的字符就用问号代替。

    英文版 Windows 的控制台编码不是 UTF-8，而日志里有中文；不包一层的话这些日志要么整条丢失，
    要么在 Python 2 下抛编码错误。
    """

    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        try:
            self._stream.write(text)
            return
        except Exception:
            pass
        encoding = getattr(self._stream, 'encoding', None) or 'utf-8'
        try:
            fallback = text.encode(encoding, 'replace')
        except Exception:
            fallback = text.encode('utf-8', 'replace')
        try:
            self._stream.write(fallback)
        except Exception:
            pass

    def flush(self):
        try:
            self._stream.flush()
        except Exception:
            pass


def _setup_logging():
    """logging 模块 + 默认 ERROR（生产静默）；参数 log_level / 环境变量 EASYOPS_LOG_LEVEL、LOG_LEVEL 一键打明细。"""
    level_text = _text(_input('log_level') or os.environ.get('EASYOPS_LOG_LEVEL')
                       or os.environ.get('LOG_LEVEL') or 'ERROR').strip().upper()
    level = getattr(logging, level_text, None)
    if not isinstance(level, int):
        level = logging.ERROR
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler(_SafeStream(sys.stderr))
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        root.addHandler(handler)
    root.setLevel(level)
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


def _is_admin():
    """是否有修改本机账户密码的权限：Linux 看是不是 root，Windows 看是不是管理员或 SYSTEM。"""
    if _is_windows():
        return _win_is_admin()
    return hasattr(os, 'geteuid') and os.geteuid() == 0


def _admin_requirement():
    if _is_windows():
        return u'管理员或 SYSTEM 账户（Windows）'
    return u'root'


def _identity_text():
    """当前进程以什么身份在跑（写进检查明细，用来解释「不是 root」这类失败）。"""
    name = u''
    try:
        name = _text(os.environ.get('USERNAME') or os.environ.get('USER') or os.environ.get('LOGNAME') or '')
    except Exception:
        name = u''
    if _is_windows():
        return u'Windows 账户 %s' % (name or u'（未取到账户名）')
    if hasattr(os, 'geteuid'):
        uid = os.geteuid()
        if not name and pwd is not None:
            try:
                name = _text(pwd.getpwuid(uid).pw_name)
            except Exception:
                name = u''
        return u'uid=%s，用户 %s' % (uid, name or u'（未取到用户名）')
    return u'（未取到身份信息）'


def _short_reason(reason, limit=72):
    """写进摘要与报告标题的短原因：只留结论——去掉「——」之后的解释、句尾括号里的补充说明与「，不处理」，
    再截断（全文在报告正文里）。"""
    text = _text(reason).strip().split(u'——', 1)[0].strip()
    text = re.sub(u'（[^（）]*）\s*，?\s*不处理$', u'', text).strip()
    if len(text) > limit:
        text = text[:limit] + u'…'
    return text


def _advice(detail):
    """按失败原因给出可操作的建议（前置检查未通过时写进报告）。"""
    if u'不合法' in detail:
        return u'账户名里有本工具不接受的字符：改成这台主机上合法的账户名'
    if u'不存在' in detail:
        return u'确认填的是这台主机上已经有的账户名；账户还没建就先建账户'
    if u'解析不到它' in detail:
        return u'本机的认证源里没有本地文件（files），系统看不到这个本地账户；请管理员确认 nsswitch 配置'
    if u'集中认证' in detail:
        return u'这个账户由 LDAP/AD 等集中认证提供或被其同名账户覆盖，登录密码在目录服务器上；本工具只改本机账户的密码，不处理'
    if u'无法确认账户' in detail:
        return u'确认 /etc/passwd 可读、系统查询账户正常后重试'
    if u'找不到密钥服务的客户端证书' in detail:
        return (u'把 secret_service 的 conf/ssl/client.cer 与 client.key 放到这台主机的受控目录，'
                u'再用参数「证书目录」指定该目录')
    if u'无权限' in detail:
        return u'把执行流程的账号加进这条密钥的读、写白名单（或由密钥创建者授权）'
    if u'密钥服务' in detail:
        return u'确认密钥服务地址可达、执行账号与 org 正确（地址见下面的运行环境）'
    return u''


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
    folders = list(folder_list)
    raise RuntimeError(
        u'找不到密钥服务的客户端证书与私钥。已找过的目录（需同时含 client.cer 与 client.key）：%s'
        % (u'、'.join(folders) if folders else u'（无）'))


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


def secret_rollback(name, key_name, value_b64, old_value_b64, cert, key):
    """撤销本次对 key 的改动（仅当后续步骤失败时调用）。返回失败原因列表（空=已恢复到写入前的状态）。

    以【当前】读到的密钥数据为准，只动本次这一个 key，不依赖「预检时密钥存不存在」的判断：
      · 密钥不存在 → 本次没建成，已是原状。
      · old_value_b64 为空（预检时没有这个 key）且密钥数据恰好只等于本次写入的内容 → 确是本次新建的密钥，整个删除；
        删除后读回确认。预检若把一条已存在的密钥误判成「不存在」（执行时创建会被拒），走不到这一步——
        那条密钥里还有别的 key 或值对不上，不会被删。
      · 该 key 当前值 == 本次写入值 → 只撤销这一个 key：原来有就恢复旧值，原来没有就去掉；其余 key 原样保留
        （即使期间有别人写入了别的 key 也不会被抹掉）。
      · 其它情况（该 key 的当前值不是本次写入的值）→ 不动密钥库，如实报告，交人工核对。
    """
    try:
        current = secret_get(name, cert, key)
    except Exception as error:
        return [u'回滚前读取密钥「%s」失败，未做任何改动：%s' % (name, _text(error))]
    if current is None:
        return []
    data = dict(current.get('data') or {})
    tag = u'撤销本次对 key %s 的改动失败' % key_name
    if old_value_b64 is None and data == {key_name: value_b64}:
        tag = u'删除本次新建的密钥「%s」失败' % name
        try:
            _http_mtls('DELETE', '%s/%s' % (SECRET_PATH_DELETE, name), cert=cert, key=key)
            left = secret_get(name, cert, key)
            if left is not None:
                return [u'删除本次新建的密钥「%s」后读回仍存在，需人工核对' % name]
        except Exception as error:
            return [u'%s：%s' % (tag, _text(error))]
        return []
    if data.get(key_name) != value_b64:
        return [u'密钥「%s」的 key %s 当前值不是本次写入的值（密钥可能本来就已存在），未做改动，需人工核对'
                % (name, key_name)]
    if old_value_b64 is None:
        data.pop(key_name, None)
    else:
        data[key_name] = old_value_b64
    try:
        _http_mtls('PUT', '%s/%s' % (SECRET_PATH_KV_DATA, name), body={'data': data}, cert=cert, key=key)
        after = secret_get(name, cert, key)
        if after is None or (after.get('data') or {}).get(key_name, old_value_b64) != old_value_b64:
            return [u'回写后读回的 key %s 与写入前的值不一致，需人工核对' % key_name]
    except Exception as error:
        return [u'%s：%s' % (tag, _text(error))]
    return []


# ---------------------------------------------------------------------------
# 主机侧：用户、认证方式、shadow、改密
# ---------------------------------------------------------------------------
NSSWITCH_CONF = '/etc/nsswitch.conf'
ETC_PASSWD = '/etc/passwd'
ETC_SHADOW = '/etc/shadow'
# nsswitch.conf 里排在首位时仍算本地文件认证的源：files 就是本地文件；compat 是 files 加 NIS 风格的 +/- 条目。
LOCAL_FIRST_SOURCES = ('files', 'compat')


def _passwd_sources():
    """解析 nsswitch.conf 的 passwd 行，返回认证源列表（已去掉 [NOTFOUND=return] 这类动作项）。

    返回 ['files'] 有三种来源：行首源就是 files；文件里没有 passwd 行；文件不存在。
    后两种按 glibc 的默认行为等同于 `passwd: files`，不算异常。
    返回 None 表示读不了这个文件（权限、IO 错误等）。这个结果只用于报告：账户检查看的是系统解析结果，不依赖它。
    """
    default = ['files']
    try:
        with open(NSSWITCH_CONF, 'r') as stream:
            for line in stream:
                parts = line.split('#', 1)[0].split()
                # 行形如「passwd:     files sss」——库名后面带冒号，比较前去掉。
                if len(parts) >= 2 and parts[0].rstrip(':') == 'passwd':
                    return [name for name in (item.split('[', 1)[0] for item in parts[1:]) if name]
            return list(default)
    except IOError as error:
        if error.errno == errno.ENOENT:
            return list(default)
        LOGGER.debug(u'[nsswitch] read failed: %s', _text(error))
    except Exception as error:
        LOGGER.debug(u'[nsswitch] read failed: %s', _text(error))
    return None


def _pwnam(user):
    if pwd is None:
        raise KeyError(user)
    return pwd.getpwnam(user)


def _etc_passwd_entry(user):
    """本机 /etc/passwd 里该用户的条目，返回 (uid, gid, 家目录, shell)；文件里没有这个用户返回 None。

    文件读不了或这一行格式不对时抛 RuntimeError——这时「账户是否在本机」无从判断，调用方要停下来，
    不能当成「不在本机」也不能放行。
    """
    try:
        with open(ETC_PASSWD, 'r') as stream:
            for line in stream:
                fields = line.rstrip('\n').split(':')
                if len(fields) >= 7 and fields[0] == user:
                    return (int(fields[2]), int(fields[3]), fields[5], fields[6])
    except (IOError, OSError, ValueError) as error:
        raise RuntimeError(u'读不到或无法解析 %s：%s' % (ETC_PASSWD, _text(error)))
    return None


def check_local_user_linux(user):
    """用户必须是「解析到本机」的本地账户：系统按 nsswitch 的认证源顺序解析这个账户名时，
    得到的必须就是本机 /etc/passwd 里的那条（uid、gid、家目录、shell 都一致）。

    判据是「解析结果与本地条目一致」，不是「认证源里 files 排第一」。接入了 LDAP/AD（sssd）的主机上
    nsswitch 常写成「passwd: sss files」，本地账户照样解析到本地条目、用本地密码登录；只看首位就拒绝，
    会把这类主机上所有本地账户都拦掉（2026-12-08 在 10.61.254.7 上遇到：账户 poc 在 /etc/passwd 里，
    却因为认证源以 sss 开头被拒）。真正要拒绝的是这两种，它们登录用的不是本机 /etc/shadow 里的密码：
      · 账户只在集中认证里（/etc/passwd 没有）；
      · /etc/passwd 与集中认证里有同名账户，而系统解析到的是集中认证那条（uid 等对不上）。
    nsswitch 的认证源只用于报告，读不到不影响判断（glibc 自己也读不到时按默认的 files 解析）。

    返回要写进报告的备注（列表）；不满足条件时抛 ValueError。
    """
    if not USER_RE.match(user):
        raise ValueError(u'系统用户名「%s」不合法（须匹配 %s）' % (user, USER_RE.pattern))
    try:
        local = _etc_passwd_entry(user)
    except RuntimeError as error:
        raise ValueError(u'%s，无法确认账户是否在本机，不处理' % _text(error))
    try:
        resolved = _pwnam(user)                      # 系统解析结果：登录时实际使用的身份来源
    except KeyError:
        resolved = None
    except Exception as error:
        raise ValueError(u'系统查询用户「%s」出错（%s），无法确认账户来源，不处理' % (user, _text(error)))
    sources = _passwd_sources()
    source_text = u' '.join(sources) if sources else u'读不到 %s' % NSSWITCH_CONF

    if local is None and resolved is None:
        raise ValueError(u'用户「%s」不存在' % user)
    if local is None:
        raise ValueError(u'用户「%s」不在本机 %s 里，由 LDAP 等集中认证提供——登录密码在目录服务器上，'
                         u'改本地密码不会生效，不处理' % (user, ETC_PASSWD))
    if resolved is None:
        raise ValueError(u'用户「%s」在本机 %s 里，但系统按当前认证源（%s）解析不到它——登录用不到本地密码，不处理'
                         % (user, ETC_PASSWD, source_text))
    # pwd 条目的字段顺序：name, passwd, uid, gid, gecos, dir, shell
    resolved_fields = (resolved[2], resolved[3], resolved[5], resolved[6])
    if resolved_fields != local:
        raise ValueError(u'用户「%s」在本机 %s 里（uid %s），但系统解析到的是集中认证里的同名账户（uid %s）'
                         u'——登录用的是集中认证的密码，改本地密码不会生效，不处理'
                         % (user, ETC_PASSWD, local[0], resolved[2]))
    notes = [u'是本机本地账户（系统解析结果与 %s 一致，uid=%s；认证源 %s）' % (ETC_PASSWD, local[0], source_text)]
    if sources and sources[0] not in LOCAL_FIRST_SOURCES:
        notes.append(u'本机认证源以「%s」开头：这个账户解析到的仍是本地条目。'
                     u'（只有当集中认证里还有一个 uid、家目录、shell 都相同的同名账户时，本检查才区分不出来）'
                     % sources[0])
    return notes


def check_local_user(user):
    """【平台分派】改密前的账户检查。返回要写进报告的账户状态备注（列表，通常为空）；不满足条件时抛 ValueError。"""
    if _is_windows():
        return check_local_user_windows(user)
    return check_local_user_linux(user)


def _shadow_entry(user):
    """返回 shadow 的哈希字段；优先 spwd，回退解析 /etc/shadow。读不到返回 None。

    spwd 条目的字段名两个 Python 不同：2.x 是 sp_pwd，3.x 是 sp_pwdp——只认 3.x 的名字在 agent（2.7）
    上会抛属性错误（2026-12-08 真机实测），虽然会被下面的回退分支兜住，但每次都白走一趟。
    """
    if spwd is not None:
        try:
            entry = spwd.getspnam(user)
            hash_text = getattr(entry, 'sp_pwdp', None) or getattr(entry, 'sp_pwd', None)
            if hash_text:
                return hash_text
        except Exception as error:
            LOGGER.debug(u'[shadow] spwd failed: %s', _text(error))
    try:
        with open(ETC_SHADOW, 'r') as stream:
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


# 校验状态的含义（Linux 的 verify_password 与 Windows 的 verify_password_windows 都用这四种）：
VERIFY_OK = 'ok'                # 确认新密码已生效
VERIFY_CHANGED = 'changed'      # 已设置为新密码，但无法做反算/登录确认（或账户状态不允许登录）
VERIFY_UNCHANGED = 'unchanged'  # 密码没有改成功（shadow 没变 / 仍锁定 / 用新密码登录被判为密码错误）
VERIFY_MISMATCH = 'mismatch'    # 状态不确定，需人工核对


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
    """【平台分派】修改本机账户的密码。返回 (ok, 说明)；密码只在本进程内存里传递，不进命令行参数。"""
    if _is_windows():
        return change_password_windows(user, password)
    return change_password_linux(user, password)


def change_password_linux(user, password):
    """Linux：用 chpasswd 改密，密码经 stdin 传入，不出现在命令行参数与日志中。"""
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
# 主机侧（Windows）：本地账户检查、设密码、登录验证。
# 下面 4 个 _win_* 是对 Windows 系统接口最薄的封装——它们只能在 Windows 真机上验证；
# 分支处理都在 check_local_user_windows / change_password_windows / verify_password_windows 里，
# 把 _win_* 换成假实现后，这三处的逻辑在 Linux 上也能测。
# ---------------------------------------------------------------------------
def _win_dll(name):
    if ctypes is None:
        raise RuntimeError(u'当前 Python 没有 ctypes 模块，无法调用 Windows 系统接口')
    return ctypes.WinDLL(name, use_last_error=True)


def _win_error_text(code):
    return WIN_ERROR_TEXT.get(code, u'系统返回码 %s（没有预置说明）' % code)


def _win_is_admin():
    """当前进程是否以管理员或 SYSTEM 身份运行（IsUserAnAdmin）。判断不了按无权限处理。"""
    try:
        return bool(_win_dll('shell32').IsUserAnAdmin())
    except Exception as error:
        LOGGER.debug(u'[win] IsUserAnAdmin failed: %s', _text(error))
        return False


def _win_net_user_get_flags(user):
    """NetUserGetInfo(level=1)：账户必须是本机的本地账户（域账户不在本机账户库里）。返回 (返回码, 账户标志位)。"""
    api = _win_dll('netapi32')
    api.NetUserGetInfo.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32,
                                   ctypes.POINTER(ctypes.c_void_p)]
    api.NetUserGetInfo.restype = ctypes.c_uint32
    buf = ctypes.c_void_p()
    rc = api.NetUserGetInfo(None, _text(user), 1, ctypes.byref(buf))
    flags = None
    if rc == 0 and buf.value:
        try:
            flags = ctypes.cast(buf, ctypes.POINTER(_WinUserInfo1)).contents.usri1_flags
        except Exception as error:
            LOGGER.debug(u'[win] read USER_INFO_1 failed: %s', _text(error))
        finally:
            api.NetApiBufferFree.argtypes = [ctypes.c_void_p]
            api.NetApiBufferFree.restype = ctypes.c_uint32
            api.NetApiBufferFree(buf)
    return rc, flags


def _win_net_user_set_password(user, password):
    """NetUserSetInfo(level=1003)：设置本地账户密码。密码以 UTF-16 指针传入，不进命令行。返回系统返回码（0=成功）。"""
    api = _win_dll('netapi32')
    api.NetUserSetInfo.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p,
                                   ctypes.POINTER(ctypes.c_uint32)]
    api.NetUserSetInfo.restype = ctypes.c_uint32
    info = ctypes.c_wchar_p(_text(password))          # USER_INFO_1003 只有一个字段：新密码
    return api.NetUserSetInfo(None, _text(user), WIN_LEVEL_SET_PASSWORD, ctypes.cast(info, ctypes.c_void_p), None)


def _win_logon_check(user, password):
    """用给定密码对本机账户做一次网络登录（LogonUserW，不建立交互会话）。返回 (是否成功, 系统错误码)。"""
    api = _win_dll('advapi32')
    api.LogonUserW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32,
                               ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    api.LogonUserW.restype = ctypes.c_int
    token = ctypes.c_void_p()
    ctypes.set_last_error(0)
    # 参数顺序是「用户名、域、密码」。域固定填本机计算机名，确保按本地账户验证，而不是交给域控。
    computer = os.environ.get('COMPUTERNAME')
    ok = api.LogonUserW(_text(user), _text(computer) if computer else None, _text(password),
                        WIN_LOGON_NETWORK, WIN_LOGON_PROVIDER_DEFAULT, ctypes.byref(token))
    if not ok:
        return False, ctypes.get_last_error()
    try:
        kernel32 = _win_dll('kernel32')
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(token)
    except Exception as error:
        LOGGER.debug(u'[win] CloseHandle failed: %s', _text(error))
    return True, 0


def _check_windows_user_name(user):
    if not user or len(user) > 20:
        raise ValueError(u'Windows 本地账户名「%s」不合法（长度须为 1~20 个字符）' % user)
    if user != user.strip() or user.endswith('.') or set(user) <= set('. '):
        raise ValueError(u'Windows 本地账户名「%s」不合法（首尾不能有空格，结尾不能是点，不能全是点或空格）' % user)
    if WIN_USER_BAD_CHARS.search(user):
        raise ValueError(u'Windows 本地账户名「%s」不合法：含有 Windows 账户名不允许的字符' % user)
    if user.endswith('$'):
        raise ValueError(u'Windows 本地账户名「%s」不合法：以 $ 结尾，像是计算机账户或系统托管账户，不处理' % user)


def check_local_user_windows(user):
    """账户必须是本机的本地账户（域账户不在本机，本工具不处理）。返回要写进报告的账户状态备注。"""
    _check_windows_user_name(user)
    try:
        rc, flags = _win_net_user_get_flags(user)
    except Exception as error:
        raise ValueError(u'查询本地账户「%s」失败：%s' % (user, _text(error)))
    if rc == 2221:
        raise ValueError(u'本机没有名为「%s」的本地账户（域账户不在本机，本工具不处理）' % user)
    if rc != 0:
        raise ValueError(u'查询本地账户「%s」失败：NetUserGetInfo 返回 %s：%s'
                         % (user, rc, _win_error_text(rc)))
    if flags is not None and flags & WIN_UF_ACCOUNTDISABLE:
        return [u'是本机本地账户，当前是【已禁用】状态：改密不会启用它']
    return [u'是本机本地账户']


def change_password_windows(user, password):
    """Windows：用 NetUserSetInfo(level=1003) 设置本地账户密码。返回 (ok, 说明)。"""
    try:
        rc = _win_net_user_set_password(user, password)
    except Exception as error:
        return False, u'调用 NetUserSetInfo 失败：%s' % _text(error)
    if rc != 0:
        return False, u'NetUserSetInfo 返回 %s：%s' % (rc, _win_error_text(rc))
    return True, u''


def verify_password_windows(user, password):
    """Windows 读不到密码哈希，改用「拿新密码登录一次」确认。返回 (状态, 方式, 说明)。

    用【正确的新密码】登录不会累加失败次数，也就不会触发账户锁定。
    """
    try:
        ok, code = _win_logon_check(user, password)
    except Exception as error:
        return VERIFY_MISMATCH, u'登录验证', u'调用 LogonUser 失败，无法确认密码是否生效：%s' % _text(error)
    if ok:
        return VERIFY_OK, u'登录验证', u'用新密码做本机登录验证通过'
    if code == WIN_LOGON_BAD_PASSWORD:
        return VERIFY_UNCHANGED, u'登录验证', u'用新密码登录被判定为用户名或密码错误，密码没有设置成功'
    if code in WIN_LOGON_STATE_ERRORS:
        return VERIFY_CHANGED, u'登录验证', (u'密码已设置；用新密码登录时因账户状态被拒（%s：%s），未能用登录确认'
                                          % (code, WIN_LOGON_STATE_ERRORS[code]))
    return VERIFY_MISMATCH, u'登录验证', u'用新密码登录返回未预期的错误 %s，无法确认密码是否生效' % code


def verify_change(user, password, old_hash):
    """【平台分派】改密后的校验。返回 (状态, 方式, 说明)，状态取值见 VERIFY_*。"""
    if _is_windows():
        return verify_password_windows(user, password)
    return verify_password(password, _shadow_entry(user), old_hash)


def _current_hash(user):
    """改密前的密码哈希（只有 Linux 读得到）；Windows 没有可读的哈希，返回 None。"""
    if _is_windows():
        return None
    return _shadow_entry(user)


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
    if result == u'failed':
        # 失败时把摘要与完整报告写进日志：平台的执行详情主要展示脚本输出，
        # 输出参数里的报告常常只露第一行；不写日志就是「退出码 1 却看不到原因」。
        LOGGER.error(u'执行失败：%s\n%s', summary, report)


def _env_lines(windows, ip, hostname, params):
    """运行环境（写进报告，排障用：系统、Python 与 HTTP 实现、密钥服务地址、证书目录参数）。"""
    try:
        secret_base = _secret_base()
    except Exception as error:
        secret_base = u'无法确定（%s）' % _text(error)
    return [u'主机 %s（%s），系统 %s，Python %s，HTTP 实现 %s，工具版本 %s' % (
                ip, hostname, u'Windows' if windows else u'Linux', sys.version.split()[0],
                (u'requests ' + _text(requests.__version__)) if requests is not None else u'标准库',
                TOOL_VERSION),
            u'密钥服务地址 %s；证书目录参数：%s' % (secret_base, params['cert_dir'] or u'（未指定，按默认位置自动探测）')]


def _report(title, lines, extra=None):
    body = [u'%s' % title] + [u'  %s' % item for item in lines]
    if extra:
        body += [u'  %s' % item for item in extra]
    return u'\n'.join(body)


def main():
    _setup_logging()
    is_admin = _is_admin()
    windows = _is_windows()
    params = _params()
    user, action, level = params['user'], params['action'], params['level']
    secret_name, key_template = params['secret_name'], params['key_template']
    LOGGER.info(u'[main] action=%s user=%s complexity=%s length=%s secret=%s tool_version=%s http=%s os=%s admin=%s',
                action, user, level, params['length'], secret_name, TOOL_VERSION,
                'requests' if requests is not None else 'httplib', 'windows' if windows else 'linux', is_admin)
    hostname = socket.gethostname()
    ip = _target_ip()
    key_name = render_key(key_template, ip, user)
    size = _password_length(level, params['length'])

    info = [u'主机：%s（%s）' % (ip, hostname),
            u'账户：%s（%s）' % (user, u'Windows 本地账户' if windows else u'Linux 系统用户'),
            # desc 自带「N 位，…」，自定义长度时在后面补一句实际长度
            u'密码复杂度：%s（%s%s）' % (level, COMPLEXITY[level]['desc'],
                                    u'' if size == COMPLEXITY[level]['length']
                                    else u'；自定义长度 %s 位' % size),
            u'密钥：%s / key=%s' % (secret_name, key_name)]
    checks = []      # 检查明细 [(名称, 是否通过, 取值与说明)]，顺序即执行顺序；是否通过为 None = 未检查
    problems = []    # 未通过项 [(名称, 原因, 建议)]

    def check(name, ok, detail, advice=None):
        """记录一项检查的结果：通过与未通过都进检查明细并打日志；未通过的同时进问题列表。"""
        checks.append((name, ok, detail))
        LOGGER.info(u'[检查] %s：%s（%s）', name, u'通过' if ok else u'未通过', detail)
        if not ok:
            problems.append((name, detail, advice or u''))

    # ① 执行身份
    identity = _identity_text()
    check(u'执行身份', is_admin,
          u'%s，%s（需要 %s）' % (identity, u'满足要求' if is_admin else u'不满足要求', _admin_requirement()),
          u'' if is_admin else (u'用 SYSTEM 或管理员身份执行（工具的 Windows 执行用户设为 System）' if windows
                                else u'用 root 身份执行（工具的「默认执行用户」设为 root）'))
    # ② 账户
    try:
        notes = check_local_user(user)
        info.extend(notes)
        check(u'账户「%s」' % user, True, u'；'.join(notes))
    except ValueError as error:
        detail = _text(error)
        check(u'账户「%s」' % user, False, detail, _advice(detail))
    # ③ 密码哈希（只有 Linux 读；依赖前两项通过）
    old_hash = None
    if windows:
        checks.append((u'密码哈希', None, u'Windows 读不到密码哈希，改密后用登录验证'))
    elif problems:
        checks.append((u'密码哈希', None, u'未检查（执行身份或账户检查未通过）'))
    else:
        old_hash = _shadow_entry(user)
        if old_hash:
            locked = old_hash.startswith('!') or old_hash.startswith('*')
            info.append(u'当前密码状态：%s' % (u'已锁定或无密码，修改后变为可登录' if locked else u'正常'))
            check(u'密码哈希', True, u'已读到' + (u'，当前是锁定或无密码状态' if locked else u'，当前是正常状态'))
        else:
            check(u'密码哈希', False, u'读不到该账户的 shadow 记录',
                  u'确认 shadow 文件里有该账户；这台主机若不使用本地 shadow，本工具不处理')
    # ④ 客户端证书
    cert = key = None
    try:
        cert, key = _find_cert(params['cert_dir'])
        LOGGER.info(u'[证书] cert=%s key=%s', cert, key)
        check(u'客户端证书', True, u'%s 与 %s' % (cert, key))
    except Exception as error:
        detail = _text(error)
        check(u'客户端证书', False, detail, _advice(detail))
    # ⑤ 密钥服务（依赖证书）
    existing = None
    if cert is None:
        checks.append((u'密钥服务', None, u'未检查（客户端证书未找到）'))
    else:
        try:
            existing = secret_get(secret_name, cert, key)
            state = u'已存在，将追加/替换该 key' if existing is not None else u'不存在，将新建'
            info.append(u'密钥服务：可访问（https://%s）；密钥「%s」%s' % (_secret_base(), secret_name, state))
            if existing is not None and key_name in (existing.get('data') or {}):
                info.append(u'该 key 已有旧值，将被覆盖')
            check(u'密钥服务', True, u'%s 可访问，密钥「%s」%s' % (_secret_base(), secret_name, state))
        except Exception as error:
            detail = _text(error)
            check(u'密钥服务', False, detail, _advice(detail))

    def detail_lines():
        """检查明细 + 运行环境（预览与未执行两种报告共用）。"""
        out = [u'检查明细（按执行顺序）：']
        for name, ok, note in checks:
            if ok is True:
                out.append(u'✓ %s：%s' % (name, note))
            elif ok is False:
                out.append(u'✗ %s：未通过（原因与建议见上方）' % name)
            else:
                out.append(u'- %s：%s' % (name, note))
        out.append(u'运行环境：')
        out.extend(_env_lines(windows, ip, hostname, params))
        return out

    if problems:
        # 原因写进第一行（摘要与报告标题）：平台列表与通知往往只显示第一行，
        # 「前置检查未通过」单独一句看不出是哪一项没过。
        headline = u'；'.join(u'%s：%s' % (name, _short_reason(reason)) for name, reason, _ in problems)
        out = [u'未通过的检查（%d 项；在改密之前就停下了，主机密码与密钥库都没有被改动）：' % len(problems)]
        for name, reason, advice in problems:
            out.append(u'✗ %s：%s' % (name, reason))
            if advice:
                out.append(u'  建议：%s' % advice)
        out.extend(detail_lines())
        _emit(u'failed', u'主机=%s 用户=%s 密钥key=%s 结果=未执行（前置检查未通过：%s）' % (ip, user, key_name, headline),
              _report(u'主机密码修改【未执行】——前置检查未通过：%s' % headline, info, out))
        return 1

    if action == u'预览':
        passed = len([1 for _, ok, _ in checks if ok])
        _emit(u'success', u'主机=%s 用户=%s 密钥key=%s 结果=预览通过（未改密、未写密钥库）' % (ip, user, key_name),
              _report(u'主机密码修改【预览】——未改密、未写密钥库：', info, [
                  u'执行时的动作：先%s，再修改本机账户 %s 的密码并校验'
                  % (u'更新密钥 %s 的 key %s' % (secret_name, key_name)
                     if existing is not None else u'新建密钥 %s 并写入 key %s' % (secret_name, key_name), user),
                  u'前置检查 %d 项全部通过' % passed] + detail_lines()[1:]))
        return 0

    # ---- 执行：先密钥库（可回滚），后主机密码（不可逆）----
    password = generate_password(level, params['length'])
    value_b64 = _b64(password)
    # 回滚动作由【写入前】的状态决定，不取写入调用的返回值：密钥原本存在 → 回写旧 data；原本不存在 → 删除。
    # 这样「写入请求本身出错」（如响应超时）时也能按写入前的状态恢复，不会留下密钥库已变、主机未改的不一致。
    # 回滚只针对这一个 key：old_value_b64 是它在预检时的值（None = 当时还没有这个 key）。
    old_value_b64 = (existing.get('data') or {}).get(key_name) if existing is not None else None
    action_done = 'updated' if existing is not None else 'created'
    stage = u'密钥库写入失败'
    try:
        secret_write(secret_name, key_name, value_b64, existing, cert, key, _meta())
        LOGGER.info(u'[main] secret %s (%s), key=%s', secret_name, action_done, key_name)
        stage = u'密钥库回读不一致'
        if secret_read_value(secret_name, key_name, cert, key) != value_b64:
            raise RuntimeError(u'密钥库回读的值与写入值不一致')
    except Exception as error:
        rollback = secret_rollback(secret_name, key_name, value_b64, old_value_b64, cert, key)
        note = u'；密钥库已恢复' if not rollback else u'；⚠️密钥库回滚失败，需人工核对'
        _emit(u'failed', u'主机=%s 用户=%s 密钥key=%s 结果=失败（%s，主机未改密%s）'
              % (ip, user, key_name, stage, note),
              _report(u'主机密码修改【失败】——%s，主机密码未改：' % stage, info,
                      [u'原因：%s' % _text(error),
                       u'密钥库回滚：%s' % (u'已恢复为写入前的值' if not rollback else u'；'.join(rollback))]))
        return 1

    ok, detail = change_password(user, password)
    state = VERIFY_UNCHANGED
    how, verify_detail = u'修改密码', detail
    if ok:
        state, how, verify_detail = verify_change(user, password, old_hash)
    if ok and state in (VERIFY_OK, VERIFY_CHANGED):
        del password
        info.append(u'主机校验：%s：%s' % (how, verify_detail))
        info.append(u'密钥库：%s，回读与写入值一致' % (u'已更新 key' if action_done == 'updated' else u'已新建密钥'))
        _emit(u'success', u'主机=%s 用户=%s 密码复杂度=%s 密钥=%s/%s 结果=成功' % (
            ip, user, level, secret_name, key_name), _report(u'主机密码修改【成功】：', info))
        return 0

    if state == VERIFY_MISMATCH:
        # 状态不确定：改密调用没有报错，但校验没法确认密码是否生效（可能是本机 crypt 或登录验证的兼容问题）。
        # 这时【不回滚】密钥库——若主机其实已改成功，回滚会把唯一的新密码弄丢；保留新值并报失败待人工核对。
        _emit(u'failed', u'主机=%s 用户=%s 密钥key=%s 结果=失败（%s；密钥库保留本次新密码，需人工核对）'
              % (ip, user, key_name, verify_detail[:120]),
              _report(u'主机密码修改【失败】——主机密码校验未通过，⚠️需人工核对：', info, [
                  u'原因：%s' % verify_detail,
                  u'主机的密码【可能已是】本次生成的新密码，其值已保存在密钥 %s 的 key %s 中'
                  % (secret_name, key_name),
                  u'若登录验证发现主机仍是旧密码，请把该 key 恢复为旧值或重新执行本工具']))
        return 1

    # 确定主机的密码没有改成功（改密调用失败，或校验判定密码未生效）→ 把密钥库恢复为写入前的值。
    reason = detail if not ok else verify_detail
    rollback = secret_rollback(secret_name, key_name, value_b64, old_value_b64, cert, key)
    if rollback:
        title = u'主机密码修改【失败】——⚠️密钥库回滚失败，需人工核对密钥 %s 与主机 %s：' % (secret_name, ip)
        tail = [u'原因：%s' % reason] + [u'回滚失败：%s' % item for item in rollback]
        note = u'；⚠️密钥库回滚失败，需人工核对'
    else:
        title = u'主机密码修改【失败】——主机密码未改动，密钥库已恢复为写入前的值：'
        tail = [u'原因：%s' % reason]
        note = u'；密钥库已恢复'
    _emit(u'failed', u'主机=%s 用户=%s 密钥key=%s 结果=失败（%s%s）' % (
        ip, user, key_name, reason[:120], note), _report(title, info, tail))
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
