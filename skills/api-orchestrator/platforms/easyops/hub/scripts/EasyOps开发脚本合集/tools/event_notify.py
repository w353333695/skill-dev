#!/usr/bin/env python
# -*- coding: utf-8 -*-
_HELP_TEXT = u"""EasyOps 工具：消息订阅通知。

功能：
    收到消息订阅（事件总线）传来的事件后，把事件整理成一条通知，按指定的通知方式发给指定的通知人。
    订阅把事件原文作为入参 msginfo 传给本工具；通知方式、通知人是入参。

    现在支持的事件（其余事件不发通知，正常结束，汇总里写明原因）：
        CMDB 实例编辑   topic 形如 event_v2.instance.modify.<模型ID>（event.instance.modify.<模型ID> 也认）

    处理过程：
        解析 msginfo → 匹配事件 → 取模型属性的显示名 → 生成通知 → 核对通知方式与通知人 → 发送 → 核对发送结果

通知内容（CMDB 实例编辑）：
    主题：【CMDB实例编辑】<实例名>（<模型名>）
    正文：模型、实例、操作人、时间、逐个变更字段（旧值 → 新值，字段名取模型的中文显示名）、变更摘要、
         实例详情页链接、事件 topic 与事件 ID。值不截断（入参 max_chars 可设上限）。

安全与边界：
    · 疑似凭证打码：属性名或 JSON 键名含 password / passwd / pwd / secret / token / credential /
      privateKey / accessKey / apiKey / authorization，或显示名含「密码 / 口令 / 密钥 / 秘钥 / 凭证 / 私钥」时，
      新旧值都显示为 ******（入参 mask_sensitive 选「否」可关）。CMDB 的变更事件会带出属性的新旧值，
      改主机密码、通知配置这类属性时，不打码就会随通知发出去。
    · 发送前核对通知方式与通知人：通知服务的发送接口在「一个通知人都解析不到」时照常返回成功，只是结果里
      没有这种通知方式。工具发送前先查通知人是否在 CMDB 里（USER 模型、状态 valid），全部无效则不发送。
    · 不去重：同一个事件被订阅投递两次，就会发两条。

入参：
    msginfo          必填。订阅传来的事件内容：事件原文（Python 2 的字典写法，{u'topic': u'...', ...}）、
                     JSON 文本都行；外面再套一层 JSON 字符串也能解开
    notify_method    必填。通知方式名（通知管理里已启用的方式名，如 easyops_site_message），多个用逗号分隔
    receivers        必填。通知人：CMDB 用户名，多个用逗号分隔；group:组名 = 用户组；mail:邮箱 = 直接邮箱地址
    action           发送（默认）或 预览。预览只生成通知内容并核对通知方式、通知人，不发送
    log_level        日志级别，输出到标准错误，默认 ERROR；DEBUG 输出每次请求的目标地址、请求体和完整响应体
    max_chars        通知正文上限（字数），默认 0 = 不截断；超过时截断正文，完整内容仍在报告里
    mask_sensitive   疑似凭证是否打码，默认「是」

入参的取值来源（平台执行时由平台注入同名变量；本地调试按后面的命令行写法）：
    msginfo / notify_method / receivers / action / log_level / max_chars / mask_sensitive

输出：
    PutStr("summary", ...)  一行汇总（第一行就是结论）
    PutStr("report", ...)   完整报告（解析后的事件、通知内容、通知人核对结果、每种通知方式的发送结果）
    PutStr("notice", ...)   实际发出的通知（主题 + 正文）
    发送失败、或因为参数 / 环境问题中止时，原因与完整报告同时写进标准错误日志
    （平台执行详情里的「脚本输出」），默认日志级别就能看到。

运行环境：EasyOps 沙箱（sandboxRun=true，内置 agent 执行，Python 2.7）/ 本地 Python 3。
依赖：只用标准库（yaml 可选，用来读 agent 配置；没有时按文本解析）。

接口调用（全部是内部 API，请求头 org / user / Host，不需要登录 Cookie，不访问前端网关）：
    通知服务 msgsender（默认端口 8095）：
        GET  /api/v1/message_sender/method         启用中的通知方式（发送前核对通知方式名）
        POST /api/v1/message_sender/send_message   发送
    CMDB（默认端口 8079）：
        GET  /object/<模型ID>                      模型的属性列表（取字段的中文显示名；查不到时用字段 ID）
        POST /v3/object/USER/instance/_search      核对通知人（查不到时跳过核对，照常发送）
    地址取 agent 配置文件 conf.yaml 里的平台主机，读不到时取环境变量 EASYOPS_MSGSENDER_BACKEND_URL /
    EASYOPS_CMDB_BACKEND_URL；组织号取同一配置文件的 base.client_id，读不到时取 EASYOPS_ORG，
    都没有就报错，不会去连 127.0.0.1。实例详情页链接用 agent 配置文件里的平台主机拼，拿不到就不带链接。

命令行（本地调试用；平台执行时不经过这里）：
    python event_notify.py [选项] [名称=值 ...]

    选项：
      -h, --help                 显示本说明并退出
      --version                  显示版本号并退出
      --msginfo-file 路径        从文件读事件内容（推荐：事件原文很长，命令行里不好写）
      --notify-method 值         通知方式名，多个用逗号分隔
      --receivers 值             通知人，多个用逗号分隔；group:组名 / mail:邮箱
      --action 发送|预览         动作（默认 发送）
      --log-level ERROR|WARN|INFO|DEBUG
                                 日志级别，输出到标准错误（默认 ERROR）
      --max-chars 整数           通知正文上限（默认 0 = 不截断）
      --mask-sensitive 是|否     疑似凭证是否打码（默认 是）
      --base-url 地址            指定通知服务地址，如 http://10.0.0.1:8095（默认空 = 按上面的规则解析）
      --cmdb-url 地址            指定 CMDB 地址，如 http://10.0.0.1:8079（默认空 = 按上面的规则解析）
    也支持不带横线的写法：notify_method=easyops_site_message receivers=wwh action=预览
    事件内容也可以直接用 msginfo=... 传（值里有空格和引号时要整体加引号）。

退出码：
    0  完成。已发送且全部成功；或 预览（未发送）；或 事件不在处理范围（未发送）
    1  已尝试发送，但有通知方式发送失败，或有通知人无效（其余照常发出）。看报告里的明细
    2  没有发出任何通知：参数错误、msginfo 为空或解析失败、通知方式不存在、通知人全部无效、
       连接不上通知服务

示例：
    # 1) 预览：用一条事件原文看会发出什么，不发送
    python event_notify.py --msginfo-file event.txt --notify-method easyops_site_message --receivers wwh --action 预览

    # 2) 真实发送，并打开调试日志
    EASYOPS_ORG=1888 EASYOPS_USER=easyops EASYOPS_MSGSENDER_BACKEND_URL=http://10.0.0.1:8095 \\
        python event_notify.py --msginfo-file event.txt --notify-method easyops_site_message \\
        --receivers wwh --log-level DEBUG

    # 3) 一种通知方式发不通时还有另一种：两种方式各发一次，通知人相同
    python event_notify.py --msginfo-file event.txt --notify-method easyops_site_message,ctp_message \\
        --receivers wwh,group:ops
"""
import ast
import json
import logging
import os
import platform
import re
import sys
import time
import traceback

try:
    import ssl
except ImportError:                 # pragma: no cover - 极简环境
    ssl = None

try:
    import yaml
except ImportError:                 # agent 自带 yaml；没有时按文本解析配置
    yaml = None

IS_PY2 = sys.version_info[0] == 2
if IS_PY2:
    import httplib as _http_client
    import urllib as _urllib
    _STRING_TYPES = (str, unicode)      # noqa: F821（py2 才有 unicode）
    _NUMBER_TYPES = (int, long, float)  # noqa: F821（py2 才有 long）
else:
    import http.client as _http_client
    import urllib.parse as _urllib
    _STRING_TYPES = (str,)
    _NUMBER_TYPES = (int, float)

TOOL_NAME = u'消息订阅通知'
TOOL_VERSION = '1.0.1'
METHOD_PATH = '/api/v1/message_sender/method'            # 启用中的通知方式
SEND_PATH = '/api/v1/message_sender/send_message'        # 发送通知
USER_SEARCH_PATH = '/v3/object/USER/instance/_search'    # 核对通知人
MODEL_DETAIL_PATH = '/object/%s'                         # 模型详情（含属性列表）
INSTANCE_URL_PATH = '/next/next-cmdb-instance-management/next/%s/instance/%s'   # 实例详情页
MSGSENDER_PORT = 8095
CMDB_PORT = 8079
HOST_HEADER = 'admin.easyops.local'
RULE_NAME = u'CMDB 实例编辑'

HTTP_TIMEOUT = 30                    # 单次请求超时秒数
CHECK_TIMEOUT = 10                   # 发送前核对（通知方式、通知人、属性名）的超时秒数
USER_CHUNK = 500                     # 核对通知人时每次查询的用户名个数
MAX_DECODE_LAYERS = 3                # msginfo 最多剥几层编码
MASK = u'******'
# 疑似凭证的命名特征（属性 ID / JSON 键名；忽略大小写、下划线、短横线）与中文显示名特征
SENSITIVE_WORDS = ('password', 'passwd', 'pwd', 'secret', 'token', 'credential',
                   'privatekey', 'accesskey', 'apikey', 'authorization')
SENSITIVE_ZH = (u'密码', u'口令', u'密钥', u'秘钥', u'凭证', u'私钥')
SEND_FLAG_TEXT = {
    'not support': u'通知服务里没有这种通知方式（接口返回 not support）',
    'disable': u'这种通知方式已被停用（接口返回 disable）',
    'error': u'通知方式自己的发送脚本报错（接口返回 error）；原因在通知服务的日志里，或把 log_level 设为 DEBUG 重跑',
}

AGENT_CONF_PATH = (r'C:\easyOps\agent\conf\conf.yaml' if platform.system().lower() == 'windows'
                   else '/usr/local/easyops/agent/conf/conf.yaml')   # 平台主机与组织号优先从这里取
AGENT_CONFIG_CACHE = None
CLI = {'base_url': '', 'cmdb_url': '', 'msginfo': None}
INPUT_NAMES = ('msginfo', 'notify_method', 'receivers', 'action', 'log_level', 'max_chars', 'mask_sensitive')
CLI_FLAGS = ('h', 'help', 'version', 'base-url', 'cmdb-url', 'msginfo-file')


class GuardError(Exception):
    """参数、环境或校验错误：没有发出任何通知。消息直接给使用者看；report 可带一份完整报告。"""

    def __init__(self, message, report=None):
        Exception.__init__(self, message)
        self.message = message
        self.report = report


class ApiError(Exception):
    """接口调用失败。status 是 HTTP 状态码（连接失败时为 None），detail 是平台返回的错误原文。"""

    def __init__(self, message, status=None, detail=u''):
        Exception.__init__(self, message)
        self.message = message
        self.status = status
        self.detail = detail


# ---------------------------------------------------------------------------
# 文本与类型（py2 / py3 兼容）
# ---------------------------------------------------------------------------
def _text(value):
    """统一成文本：py2 得到 unicode，py3 得到 str。"""
    if value is None:
        return u'' if IS_PY2 else ''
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
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    return str(value)


def _output_text(value):
    """输出用文本：PutStr 在 py2 agent 里要求 utf-8 bytes，不能留给它做 ascii 隐式编码。"""
    text = _text(value)
    if IS_PY2 and isinstance(text, unicode):
        return text.encode('utf-8')
    return text


def _exception_text(error):
    return _text(getattr(error, 'message', None) or error)


def _json_text(value):
    """紧凑（不带空格）、保留中文、键排序（py2 的字典没有稳定顺序）的 JSON 文本。"""
    return _text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')))


def _json_bytes(value):
    return _text(json.dumps(value, ensure_ascii=False)).encode('utf-8')


def _unicode_tree(value):
    """把解析结果里的字节串统一成文本、键统一成文本，避免 py2 下字节串与文本混拼时按 ascii 解码报错。"""
    if isinstance(value, dict):
        return dict([(_text(_unicode_tree(key)), _unicode_tree(item)) for key, item in value.items()])
    if isinstance(value, (list, tuple)):
        return [_unicode_tree(item) for item in value]
    if isinstance(value, bytes) or (IS_PY2 and isinstance(value, str)):
        return _text(value)
    return value


def _int(value, default=None):
    """转整数；空值、布尔、不可转换时返回 default（兼容 py2 的 int/long 与数字字符串）。"""
    try:
        if value is None or value == '' or isinstance(value, bool):
            return default
        number = float(value)
        if number != number:
            return default
        return int(number)
    except Exception:
        return default


def _format_time(seconds):
    value = _int(seconds)
    if value is None:
        return u'-'
    try:
        return _text(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(value)))
    except Exception:
        return _text(seconds)


def _values(raw):
    """多值入参归一成去重的文本列表：接受 list/tuple、JSON 数组字符串、逗号/分号/换行分隔的文本。"""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        text = _text(raw).strip()
        if not text:
            return []
        parsed = None
        if text.startswith('['):
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = None
        if isinstance(parsed, list):
            items = parsed
        else:
            items = re.split(u'[,;，；\r\n]+', text)
    result = []
    for item in items:
        if isinstance(item, dict):
            item = item.get('name') or item.get('user') or item.get('instanceId') or item.get('id') or item.get('value')
        text = _text(item).strip().strip(u'"\'')
        if text and text not in result:
            result.append(text)
    return result


def _quote(text, safe):
    """URL 路径分段转义（py2 的 urllib.quote 只接受字节串）。"""
    if IS_PY2:
        return _text(_urllib.quote(_text(text).encode('utf-8'), safe=safe.encode('utf-8')))
    return _text(_urllib.quote(_text(text), safe=safe))


def _fmt_value(value):
    """变更值的一个写法：字符串加引号（换行等转义成一行），容器用紧凑 JSON，不截断。"""
    if value is None:
        return u'（空）'
    if isinstance(value, bool):
        return u'true' if value else u'false'
    if isinstance(value, bytes) or isinstance(value, _STRING_TYPES):
        text = _text(value)
        return u'""' if text == u'' else _json_text(text)
    if isinstance(value, _NUMBER_TYPES):
        return _text(value)
    return _json_text(value)


def _is_sensitive(name):
    """名称（属性 ID、JSON 键名、显示名）看起来像凭证。忽略大小写、下划线、短横线。"""
    text = _text(name or u'')
    compact = re.sub(r'[\s_\-]+', '', text.lower())
    for word in SENSITIVE_WORDS:
        if word in compact:
            return True
    for word in SENSITIVE_ZH:
        if word in text:
            return True
    return False


def _mask_tree(value, path, masked, sensitive_fields=()):
    """递归给容器里疑似凭证的值打码。

    path 是点路径（如 data.ext_info.diff_data.serverConfig.login_password、list[0].token）；
    命中的路径追加到 masked。sensitive_fields 是按属性显示名判定出来的凭证字段 ID，整棵子树打码。
    """
    if isinstance(value, dict):
        result = {}
        for key in sorted(value.keys(), key=_text):
            child = u'%s.%s' % (path, _text(key)) if path else _text(key)
            item = value[key]
            if _is_sensitive(key) or _text(key) in sensitive_fields:
                if item not in (None, u'', '') and child not in masked:
                    masked.append(child)
                result[key] = MASK
            else:
                result[key] = _mask_tree(item, child, masked, sensitive_fields)
        return result
    if isinstance(value, (list, tuple)):
        return [_mask_tree(item, u'%s[%d]' % (path, index), masked, sensitive_fields)
                for index, item in enumerate(value)]
    return value


class _Utf8Stream(object):
    """把日志流包一层：写入前统一成 utf-8，避免 py2 往 ascii 流写中文时报编码错误。"""

    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        self._stream.write(_output_text(text))

    def flush(self):
        self._stream.flush()


LOGGER = logging.getLogger('event_notify')


def _init_logger():
    """日志默认 ERROR（生产静默）；入参 log_level 或环境变量 EASYOPS_LOG_LEVEL / LOG_LEVEL 可切到 DEBUG。"""
    raw = _text(_input('log_level', '')) or os.environ.get('EASYOPS_LOG_LEVEL') or os.environ.get('LOG_LEVEL') or 'ERROR'
    name = raw.strip().upper()
    if name == 'WARNING':
        name = 'WARN'
    if name not in ('DEBUG', 'INFO', 'WARN', 'ERROR'):
        name = 'ERROR'
    LOGGER.setLevel({'DEBUG': logging.DEBUG, 'INFO': logging.INFO, 'WARN': logging.WARNING}.get(name, logging.ERROR))
    if not LOGGER.handlers:
        handler = logging.StreamHandler(_Utf8Stream(sys.stderr))
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        LOGGER.addHandler(handler)
    LOGGER.propagate = False
    return name


# ---------------------------------------------------------------------------
# 入参（平台注入 globals 同名变量；本地调试兼容环境变量与命令行）
# ---------------------------------------------------------------------------
def _argv_pairs():
    """命令行入参归一为 (名称, 值)：兼容 name=value、--name=value、--name value、--flag。"""
    pairs = []
    args = sys.argv[1:]
    index = 0
    while index < len(args):
        text = _text(args[index])
        if text.startswith('-') and len(text) > 1 and not text.startswith('---'):
            body = text.lstrip('-')
            if '=' in body:
                key, val = body.split('=', 1)
                pairs.append((key, val))
            elif index + 1 < len(args) and not _text(args[index + 1]).startswith('-'):
                pairs.append((body, _text(args[index + 1])))
                index += 1
            else:
                pairs.append((body, ''))
        elif '=' in text:
            key, val = text.split('=', 1)
            pairs.append((key, val))
        index += 1
    return pairs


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


def _input(name, default=None):
    value = globals().get(name)
    if value not in (None, ''):
        return value
    value = os.environ.get('EASYOPS_TOOL_' + name.upper())
    if value not in (None, ''):
        return value
    data = _json_load(os.environ.get('EASYOPS_TOOL_INPUT'), {}) or {}
    if isinstance(data, dict) and data.get(name) not in (None, ''):
        return data.get(name)
    for key, val in _argv_pairs():
        if key == name or key == name.replace('_', '-'):
            return val
    return default


def _read_cli_flags():
    for key, val in _argv_pairs():
        if key in ('base-url', 'base_url'):
            CLI['base_url'] = val
        elif key in ('cmdb-url', 'cmdb_url'):
            CLI['cmdb_url'] = val
        elif key in ('msginfo-file', 'msginfo_file'):
            try:
                with open(val, 'rb') as stream:
                    CLI['msginfo'] = _text(stream.read())
            except Exception as error:
                raise GuardError(u'读不到事件内容文件「%s」：%s' % (val, _exception_text(error)))


def _unknown_flags():
    """命令行里没被识别的选项名（用来给使用者提示拼写错误）；平台执行时没有命令行参数。"""
    known = set([name.replace('_', '-') for name in CLI_FLAGS] + list(CLI_FLAGS))
    for name in INPUT_NAMES:
        known.add(name)
        known.add(name.replace('_', '-'))
    return [key for key, _val in _argv_pairs() if key not in known]


def _action():
    action = _text(_input('action', u'发送')).strip() or u'发送'
    if action not in (u'发送', u'预览'):
        raise GuardError(u'「动作」只支持 发送 或 预览，当前：%s。没有发出任何通知。' % action)
    return action


def _max_chars():
    value = _int(_input('max_chars', 0), 0)
    if value < 0:
        raise GuardError(u'「通知正文上限」（max_chars）不能是负数，当前：%s。没有发出任何通知。' % _text(value))
    return value


def _mask_on():
    raw = _text(_input('mask_sensitive', u'是')).strip().lower()
    if raw in (u'否', 'no', 'false', '0', 'off'):
        return False
    if raw in (u'是', 'yes', 'true', '1', 'on', ''):
        return True
    raise GuardError(u'「疑似凭证是否打码」（mask_sensitive）只支持 是 或 否，当前：%s。没有发出任何通知。' % raw)


def _msginfo_raw():
    if CLI['msginfo'] is not None:
        return CLI['msginfo']
    return _input('msginfo')


def _methods(raw):
    methods = _values(raw)
    if not methods:
        raise GuardError(
            u'「通知方式」为空，没有发出任何通知。请填通知管理里已启用的通知方式名（如 easyops_site_message），'
            u'多个用逗号分隔。')
    return methods


def _receivers(raw):
    """通知人入参 → 通知服务认的接收人列表 [{user | user_group | email_addr}]。"""
    tokens = _values(raw)
    if not tokens:
        raise GuardError(
            u'「通知人」为空，没有发出任何通知。请填 CMDB 用户名，多个用逗号分隔；group:组名 = 用户组；'
            u'mail:邮箱 = 直接邮箱地址。')
    result = []
    seen = set()
    for token in tokens:
        low = token.lower()
        if low.startswith(u'group:'):
            item = {'user_group': token[len(u'group:'):].strip()}
        elif low.startswith(u'mail:'):
            item = {'email_addr': token[len(u'mail:'):].strip()}
        else:
            item = {'user': token}
        if not list(item.values())[0]:
            raise GuardError(u'「通知人」里有一项「%s」没有写内容，没有发出任何通知。' % token)
        key = _json_text(item)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def _receiver_label(item):
    if 'user_group' in item:
        return u'用户组 %s' % _text(item['user_group'])
    if 'email_addr' in item:
        return u'邮箱 %s' % _text(item['email_addr'])
    return _text(item.get('user'))


# ---------------------------------------------------------------------------
# 服务地址与请求头（内部 API：仿 sdk/easyops_client.py 的 internal 模式）
# ---------------------------------------------------------------------------
def _host(value):
    value = _text(value or '')
    value = re.sub(r'^https?://', '', value).split('/', 1)[0]
    return value.split(':', 1)[0]


def _port(value, default):
    text = _text(value or '')
    match = re.search(r':(\d+)(?:/|$)', text)
    return int(match.group(1)) if match else default


def _agent_config_host_org():
    """读 agent conf.yaml：平台主机（command.server_groups[0].hosts[0].ip）与组织号（base.client_id）。"""
    global AGENT_CONFIG_CACHE
    if AGENT_CONFIG_CACHE is not None:
        return AGENT_CONFIG_CACHE
    path = AGENT_CONF_PATH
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
                AGENT_CONFIG_CACHE = (host, _text(org))
                return AGENT_CONFIG_CACHE
        # 没有 yaml 库时按文本做最小解析；server_groups 与 hosts 是 YAML 列表，行首可能带「- 」。
        org_match = re.search(r'(?m)^[ \t]*(?:-[ \t]*)?client_id[ \t]*:[ \t]*["\']?([^#\s"\']+)', raw)
        ip_match = re.search(r'(?m)^[ \t]*(?:-[ \t]*)?ip[ \t]*:[ \t]*["\']?([^#,\s"\']+)', raw)
        if org_match and ip_match:
            AGENT_CONFIG_CACHE = (ip_match.group(1).split(',')[0].strip(), org_match.group(1))
            return AGENT_CONFIG_CACHE
    except Exception as error:
        LOGGER.debug(u'[_agent_config_host_org] 读取 agent 配置失败 path=%s：%s（回退 EASYOPS_* 变量）',
                     _text(path), _exception_text(error))
    return ('', '')


def _org():
    agent_host, agent_org = _agent_config_host_org()
    value = agent_org or globals().get('EASYOPS_ORG') or os.environ.get('EASYOPS_ORG')
    if value in (None, ''):
        raise GuardError(
            u'无法确定组织（org），没有发出任何通知。需要 agent 配置文件 %s 里的 base.client_id，'
            u'或环境变量 EASYOPS_ORG。请确认 agent 已安装且配置文件可读（本地调试请设置 EASYOPS_ORG）。'
            % _text(AGENT_CONF_PATH))
    return _text(value)


def _user():
    value = globals().get('EASYOPS_USER') or os.environ.get('EASYOPS_USER') or 'easyops'
    return _text(value)


def _headers(with_body):
    headers = {'Host': HOST_HEADER, 'org': _org(), 'user': _user()}
    if with_body:
        headers['Content-Type'] = 'application/json'
    if IS_PY2:
        return dict([(_text(key).encode('utf-8'), _text(value).encode('utf-8')) for key, value in headers.items()])
    return dict([(key, _text(value)) for key, value in headers.items()])


def _env_url(*names):
    """按顺序取第一个非空的环境变量 / 平台注入变量。"""
    for name in names:
        value = globals().get(name) or os.environ.get(name) or ''
        if _text(value).strip():
            return _text(value).strip()
    return u''


def _msgsender_backend():
    """通知服务地址：命令行 --base-url > agent 配置的主机 + 8095 > EASYOPS_MSGSENDER_BACKEND_URL。"""
    if CLI['base_url']:
        return _text(CLI['base_url']).rstrip('/')
    agent_host, _agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s:%s' % (_host(agent_host), MSGSENDER_PORT)
    value = _env_url('EASYOPS_MSGSENDER_BACKEND_URL')
    if value:
        return value.rstrip('/')
    raise GuardError(
        u'缺少通知服务地址，没有发出任何通知。需要 agent 配置文件 %s 里的平台主机，'
        u'或环境变量 EASYOPS_MSGSENDER_BACKEND_URL（如 http://<平台IP>:%d）。'
        % (_text(AGENT_CONF_PATH), MSGSENDER_PORT))


def _cmdb_backend():
    """CMDB 地址：命令行 --cmdb-url > agent 配置的主机 + 8079 > EASYOPS_CMDB_BACKEND_URL / EASYOPS_CMDB_HOST。"""
    if CLI['cmdb_url']:
        return _text(CLI['cmdb_url']).rstrip('/')
    agent_host, _agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s:%s' % (_host(agent_host), CMDB_PORT)
    value = _env_url('EASYOPS_CMDB_BACKEND_URL', 'EASYOPS_CMDB_HOST')
    if value:
        return value.rstrip('/')
    value = _env_url('EASYOPS_CMDB_SERVICE_HOST')
    if value:
        if re.match(r'^https?://', value):
            return value.rstrip('/')
        return 'http://%s:%s' % (_host(value), _port(value, CMDB_PORT))
    return u''


def _console_url():
    """平台访问地址，用来拼实例详情页链接；拿不到就返回空（通知里不带链接）。

    取 agent 配置文件里的平台主机（与通知服务、CMDB 用的是同一个地址）；读不到时取平台注入的
    EASYOPS_CONSOLE_URL。回环地址（127.0.0.1、localhost）对收通知的人没有意义，不用——
    实测沙箱里注入的 EASYOPS_CONSOLE_URL 就是 http://127.0.0.1。
    """
    agent_host, _agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s' % _host(agent_host)
    value = _env_url('EASYOPS_CONSOLE_URL').rstrip('/')
    if value and not re.match(r'^https?://', value, re.I):
        value = 'http://' + value
    if re.match(r'^https?://(127[.]|localhost|\[::1\])', value, re.I):
        return u''
    return value


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def _http(method, base_url, path, body=None, timeout=HTTP_TIMEOUT):
    """调内部 API。成功返回解析后的响应（dict）；失败抛 ApiError（消息含方法、地址、路径与平台错误原文）。

    检查 HTTP 状态与业务 code（code 不为 0 即失败）。
    """
    text_base = _text(base_url or '')
    if not re.match(r'^https?://', text_base):
        raise GuardError(u'内部 API 缺少有效的服务地址：%s' % (text_base or u'<空>'))
    if path.startswith('/next/'):
        raise GuardError(u'内部 API 禁止使用前端网关路径：%s（工具与脚本只能直连后端组件）' % _text(path))
    scheme = 'https' if text_base.lower().startswith('https://') else 'http'
    host = _host(text_base)
    port = _port(text_base, 443 if scheme == 'https' else 80)
    headers = _headers(body is not None)
    payload = _json_bytes(body) if body is not None else None
    LOGGER.debug(u'[_http] -> %s %s:%s%s 超时=%ss 请求体=%s', _text(method), _text(host), port, _text(path),
                 timeout, _text(payload) if payload is not None else u'<无>')
    connection = _http_client.HTTPSConnection if scheme == 'https' else _http_client.HTTPConnection
    unverified = getattr(ssl, '_create_unverified_context', None) if ssl is not None else None
    conn = None
    begun = time.time()
    try:
        if scheme == 'https' and unverified is not None:
            conn = connection(host, port, timeout=timeout, context=unverified())
        else:
            conn = connection(host, port, timeout=timeout)
        conn.request(method, path, payload, headers)
        response = conn.getresponse()
        raw = response.read()
        status = response.status
    except Exception as error:
        LOGGER.debug(u'[_http] 连接阶段异常原文：\n%s', _text(traceback.format_exc()))
        raise ApiError(u'%s %s:%s%s 连接或读取失败：%s' % (_text(method), _text(host), port, _text(path),
                                                          _exception_text(error)))
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                  # pragma: no cover - 连接已断开时 close 可能报错，不影响结果
                pass
    elapsed = time.time() - begun
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else _text(raw)
    LOGGER.debug(u'[_http] <- HTTP %s，%d 字节，%.2fs，响应体=%s', status, len(raw), elapsed, text)
    try:
        data = json.loads(text)
    except Exception:
        data = None
    detail = _text(data.get('error') or data.get('message') or data.get('msg') or data.get('codeExplain') or u'') \
        if isinstance(data, dict) else text[:500]
    where = u'%s %s:%s%s' % (_text(method), _text(host), port, _text(path))
    if status >= 400:
        raise ApiError(u'HTTP %s %s：%s' % (status, where, detail or text[:500] or u'<空响应>'), status, detail)
    if isinstance(data, dict) and data.get('code') not in (None, 0, '0'):
        raise ApiError(u'平台返回错误 code=%s（%s）：%s' % (_text(data.get('code')), where, detail), status, detail)
    if not isinstance(data, dict):
        raise ApiError(u'响应不是 JSON 对象（%s）：%s' % (where, text[:500] or u'<空响应>'), status, detail)
    return data


def _failure_hint(error):
    """按失败形态给出对路的排查方向。"""
    text = _exception_text(error)
    status = getattr(error, 'status', None)
    detail = _text(getattr(error, 'detail', u''))
    looked = text + u' ' + detail
    if u'连接或读取失败' in text:
        if u'timed out' in text or u'timeout' in text.lower():
            return u'请求超时：服务在运行但没有在时限内返回。可稍后重试。'
        return (u'请求没有发到服务：执行主机到平台的通知服务（端口 %d）或 CMDB（端口 %d）不通，或端口与本环境不一致。'
                u'脚本用的地址 = agent 配置文件 %s 里的平台主机 + 端口（读不到配置时取 '
                u'EASYOPS_MSGSENDER_BACKEND_URL / EASYOPS_CMDB_BACKEND_URL）。'
                u'多节点或端口不同的环境，请设置该变量后重试。'
                % (MSGSENDER_PORT, CMDB_PORT, _text(AGENT_CONF_PATH)))
    if u'OrgUser not found' in looked or status in (401, 403):
        return (u'平台拒绝了请求：组织（org）或用户（user）请求头不对，或当前账号没有权限。'
                u'org 取 agent 配置文件的 base.client_id，读不到时取 EASYOPS_ORG；请核对后重试。')
    if status == 404:
        return u'接口返回 404：当前平台版本没有这个接口路径，或服务地址指向了别的服务。请核对地址与端口。'
    if status == 400:
        return u'请求参数不被接受（%s）。请确认平台版本，并把 log_level 设为 DEBUG 重跑查看请求体。' % (detail or u'无说明')
    if status in (500, 502, 503):
        return (u'服务内部错误（%s）。请核对组织（org）与目标环境一致后重试，'
                u'仍失败时把 log_level 设为 DEBUG 重跑并携日志联系平台运维。' % (detail or u'无说明'))
    return u'请看上面的错误原文；把 log_level 设为 DEBUG 重跑，可看到每次请求的目标地址、请求体和完整响应。'


# ---------------------------------------------------------------------------
# 事件解析与匹配
# ---------------------------------------------------------------------------
INSTANCE_MODIFY_RE = re.compile(r'^event(?:_v2)?\.instance\.modify\.(.+)$')


def _literal_error(error):
    """按事件原文解析失败时的错误说明：带上出错的行、列，方便在原文里定位。"""
    if isinstance(error, SyntaxError) and getattr(error, 'lineno', None):
        message = error.message if IS_PY2 else error.args[0]
        return u'%s（原文第 %s 行、第 %s 列附近）' % (_text(message), error.lineno, getattr(error, 'offset', None))
    return _exception_text(error)


def _pick_single(items):
    """解析结果是一个列表时，只有「恰好一个事件」才当成事件本体。"""
    dicts = [item for item in items if isinstance(item, dict)]
    if len(items) == 1 and dicts:
        return _unicode_tree(dicts[0])
    report = u'%s · 未执行——msginfo 不是一个事件\n解析结果（%d 项）：\n%s' % (
        TOOL_NAME, len(items), _json_text(_unicode_tree(list(items))))
    raise GuardError(u'「msginfo」是一个 %d 项的列表，不是单个事件（工具一次只处理一个事件）。没有发出任何通知。'
                     % len(items), report)


def _parse_once(text):
    """按 JSON、再按 Python 字面量各试一次。返回 (解析结果, None) 或 (None, 两次失败的原因)。"""
    try:
        return json.loads(text), None
    except Exception as error:
        why_json = u'按 JSON 解析：%s' % _exception_text(error)
    try:
        return ast.literal_eval(text), None
    except Exception as error:
        return None, u'%s；按事件原文（Python 字面量）解析：%s' % (why_json, _literal_error(error))


def parse_msginfo(raw):
    """把 msginfo 解析成事件字典（所有值已是文本）。

    依次按 JSON、Python 字面量（事件原文的写法）解析；解析出来还是一段文本（外面套了一层字符串编码）
    就再剥一层。dict 直接返回；list 只有恰好一项时当成事件。解析不了时抛 GuardError，原文放进报告。
    """
    if isinstance(raw, dict):
        return _unicode_tree(raw)
    if isinstance(raw, (list, tuple)):
        return _pick_single(list(raw))
    text = _text(raw).strip()
    if not text:
        raise GuardError(
            u'「msginfo」为空：订阅没有把事件内容传给工具。请在订阅的工具参数里把事件内容填到 msginfo。'
            u'没有发出任何通知。')
    errors = []
    length = len(text)
    for _layer in range(MAX_DECODE_LAYERS):
        candidate, why = _parse_once(text)
        if isinstance(candidate, dict):
            return _unicode_tree(candidate)
        if isinstance(candidate, (list, tuple)):
            return _pick_single(list(candidate))
        if isinstance(candidate, _STRING_TYPES):
            text = _text(candidate).strip()
            if not text:
                errors.append(u'剥掉外层编码后内容为空')
                break
            errors.append(u'外层是一段字符串编码，已剥掉一层再解析')
            continue
        if why:
            errors.append(why)
        else:
            errors.append(u'解析结果是 %s，不是事件对象' % type(candidate).__name__)
        break
    report = u'%s · 未执行——msginfo 无法解析成事件\n原文（%d 个字符）：\n%s' % (TOOL_NAME, length, text)
    raise GuardError(
        u'「msginfo」无法解析成事件（%d 个字符），没有发出任何通知。原因：%s。'
        u'请核对订阅里传给工具的事件内容；完整原文见报告。' % (length, u'；'.join(errors)), report)


def split_event(event):
    """取出 topic 与事件内容。事件可能带外壳（{topic, data, system, ...}），也可能字段直接在最外层。"""
    data = event.get('data')
    if not isinstance(data, dict):
        data = event
    topic = event.get('topic') or data.get('topic') or data.get('event') or u''
    return _text(topic).strip(), data


def _match(topic):
    """按 topic 找处理规则。返回 (规则名, topic 里的模型 ID) 或 None（不在处理范围）。"""
    found = INSTANCE_MODIFY_RE.match(topic)
    if found:
        return RULE_NAME, _text(found.group(1)).strip()
    return None


def _field_label(field, names):
    """变更字段的写法：中文显示名（字段 ID）；取不到显示名时只写字段 ID。"""
    name = _text(names.get(field) or u'')
    if name and name != field:
        return u'%s（%s）' % (name, field)
    return field


def build_cmdb_instance_edit(data, object_id, topic, names, mask, console_url):
    """CMDB 实例编辑事件 → 通知。返回 {subject, content, masked, target, event_id}。

    masked 是被打码的疑似凭证路径列表；target 是报告与汇总里的一句话对象（模型名/实例名）。
    """
    ext = data.get('ext_info') if isinstance(data.get('ext_info'), dict) else {}
    object_id = _text(ext.get('object_id') or data.get('target_category') or object_id).strip()
    object_name = _text(ext.get('object_name') or u'').strip()
    instance_id = _text(data.get('target_id') or ext.get('instance_id') or u'').strip()
    instance_name = (_text(ext.get('instance_name') or u'').strip() or
                     _text(data.get('target_name') or u'').strip())
    operator = _text(data.get('operator') or u'').strip()
    memo = _text(data.get('memo') or u'').strip()
    event_id = _text(data.get('event_id') or u'').strip()
    diff = ext.get('diff_data') if isinstance(ext.get('diff_data'), dict) else {}
    fields = [_text(item) for item in (ext.get('_change_fields') or []) if _text(item)]
    for key in diff:
        text = _text(key)
        if text and text not in fields:
            fields.append(text)
    sensitive = set([field for field in fields
                     if _is_sensitive(field) or _is_sensitive(names.get(field))])
    masked = []
    changes = []
    for field in fields:
        label = _field_label(field, names)
        item = diff.get(field) if isinstance(diff.get(field), dict) else None
        if item is None:
            changes.append(u'  · %s：已变更（事件里没有新旧值）' % label)
            continue
        old, new = item.get('old'), item.get('new')
        if mask and field in sensitive:
            if old not in (None, u'', '') or new not in (None, u'', ''):
                masked.append(field)
            changes.append(u'  · %s：%s → %s' % (label, MASK, MASK))
            continue
        if mask:
            old = _mask_tree(old, field, masked)
            new = _mask_tree(new, field, masked)
        changes.append(u'  · %s：%s → %s' % (label, _fmt_value(old), _fmt_value(new)))
    if not changes:
        changes.append(u'  · （事件里没有变更明细%s）' % (u'，见下方摘要' if memo else u''))
    if instance_name and object_name and instance_name != object_name:
        subject = u'【CMDB实例编辑】%s（%s）' % (instance_name, object_name)
    else:
        subject = u'【CMDB实例编辑】%s' % (instance_name or object_name or object_id or u'-')
    lines = [u'CMDB 实例被编辑']
    if object_name and object_name != object_id:
        lines.append(u'模型：%s（%s）' % (object_name, object_id or u'-'))
    else:
        lines.append(u'模型：%s' % (object_id or u'-'))
    if instance_name and instance_id:
        lines.append(u'实例：%s（ID %s）' % (instance_name, instance_id))
    else:
        lines.append(u'实例：%s' % (instance_name or instance_id or u'-'))
    if operator:
        lines.append(u'操作人：%s' % operator)
    lines.append(u'时间：%s' % _format_time(ext.get('_ts')))
    lines.append(u'变更内容：')
    lines.extend(changes)
    if memo:
        lines.append(u'摘要：%s' % memo)
    if console_url and object_id and instance_id:
        lines.append(u'查看实例：%s%s' % (console_url, INSTANCE_URL_PATH % (
            _quote(object_id, u'@'), _quote(instance_id, u''))))
    lines.append(u'事件：%s' % topic)
    if event_id:
        lines.append(u'事件ID：%s' % event_id)
    return {
        'subject': subject,
        'content': u'\n'.join(lines),
        'masked': masked,
        'sensitive': sensitive,
        'target': u'%s/%s' % (object_name or object_id or u'-', instance_name or instance_id or u'-'),
        'event_id': event_id,
    }


def _cap(text, limit):
    """按上限截断通知正文。返回 (正文, 是否截断)；limit 为 0 表示不截断。"""
    if limit <= 0 or len(text) <= limit:
        return text, False
    notice = u'\n……正文超过 %d 字，已截断；完整内容见本次执行的报告' % limit
    keep = max(limit - len(notice), 0)
    return text[:keep] + notice, True


def _indent(text, prefix):
    return u'\n'.join([prefix + line for line in _text(text).split(u'\n')])


# ---------------------------------------------------------------------------
# 发送前核对与发送（通知服务 msgsender、CMDB）
# ---------------------------------------------------------------------------
def _check_methods(backend, methods):
    """核对通知方式名是否在启用列表里。返回启用中的通知方式名列表。

    接口返回 400 / 404（这个版本的通知服务没有这个接口）时跳过核对，交给发送结果体现；
    连不上或被拒绝时中止（这时发送也一定失败），不带着错误配置往下走。
    """
    try:
        data = _http('GET', backend, METHOD_PATH, timeout=CHECK_TIMEOUT)
    except ApiError as error:
        LOGGER.error(u'[_check_methods] 查询启用中的通知方式失败：\n%s', _text(traceback.format_exc()))
        if getattr(error, 'status', None) in (400, 404):
            LOGGER.warning(u'[_check_methods] 通知服务没有通知方式列表接口（HTTP %s），跳过通知方式核对',
                           error.status)
            return []
        raise GuardError(u'无法连接通知服务或请求被拒绝，没有发出任何通知。\n原因：%s\n建议：%s'
                         % (_exception_text(error), _failure_hint(error)))
    available = []
    payload = data.get('data')
    for item in (payload if isinstance(payload, list) else []):
        if isinstance(item, dict) and item.get('inform_type'):
            available.append(_text(item['inform_type']))
    if not available:
        LOGGER.warning(u'[_check_methods] 通知方式列表为空或形态不符，跳过通知方式核对：%s', _json_text(data))
        return []
    missing = [method for method in methods if method not in available]
    if missing:
        raise GuardError(u'通知方式不存在或未启用：%s。当前启用中的通知方式：%s。没有发出任何通知。'
                         % (u'、'.join(missing), u'、'.join(available)))
    return available


def _attr_names(cmdb_backend, object_id):
    """取模型属性的显示名 {字段 ID: 显示名}。查不到时返回 (None, 原因)——字段用 ID 显示，照常生成通知。"""
    if not cmdb_backend:
        return None, u'字段没有带中文显示名：读不到 CMDB 服务地址，通知里只写字段 ID'
    path = _text(MODEL_DETAIL_PATH % _quote(object_id, u'@'))
    try:
        data = _http('GET', cmdb_backend, path, timeout=CHECK_TIMEOUT)
    except ApiError as error:
        LOGGER.error(u'[_attr_names] 查询模型 %s 的属性失败，字段用 ID 显示：\n%s',
                     object_id, _text(traceback.format_exc()))
        return None, (u'字段没有带中文显示名：查询 CMDB 模型 %s 的属性失败（%s），通知里只写字段 ID'
                      % (object_id, _exception_text(error)))
    payload = data.get('data') if isinstance(data, dict) else None
    attrs = payload.get('attrList') if isinstance(payload, dict) else None
    names = {}
    for attr in attrs or []:
        if isinstance(attr, dict) and attr.get('id'):
            names[_text(attr['id'])] = _text(attr.get('name') or u'')
    if not names:
        return None, u'字段没有带中文显示名：模型 %s 的属性列表为空，通知里只写字段 ID' % object_id
    return names, None


def _check_users(cmdb_backend, receivers):
    """发送前核对通知人。返回 (无效的用户名列表, 说明或 None)。

    通知服务查不到用户、或用户状态不是 valid 时会静默跳过；这里先查一遍 CMDB（USER 模型），
    让无效的通知人在发送前就暴露出来。CMDB 查不到时跳过核对（说明里写明原因），照常发送。
    """
    users = [item['user'] for item in receivers if item.get('user')]
    if not users:
        return [], None
    if not cmdb_backend:
        return [], u'通知人未核对：读不到 CMDB 服务地址。通知人写错时通知服务会静默跳过，不会报错'
    states = {}
    for index in range(0, len(users), USER_CHUNK):
        chunk = users[index:index + USER_CHUNK]
        body = {'page': 1, 'page_size': len(chunk), 'fields': ['name', 'state'],
                'query': {'name': {'$in': chunk}}, 'ignore_missing_field_error': True}
        try:
            data = _http('POST', cmdb_backend, USER_SEARCH_PATH, body, timeout=CHECK_TIMEOUT)
        except ApiError as error:
            LOGGER.error(u'[_check_users] 查询 CMDB 用户失败，跳过通知人核对：\n%s',
                         _text(traceback.format_exc()))
            return [], (u'通知人未核对：CMDB 用户查询失败（%s）。通知人写错时通知服务会静默跳过，不会报错'
                        % _exception_text(error))
        payload = data.get('data') if isinstance(data, dict) else None
        rows = payload.get('list') if isinstance(payload, dict) else None
        for row in rows or []:
            if isinstance(row, dict) and row.get('name'):
                states[_text(row.get('name'))] = _text(row.get('state') or u'')
    return [name for name in users if states.get(name) != 'valid'], None


def _send(backend, method, receivers, subject, content):
    """发一种通知方式。返回 (是否成功, 说明文本)。HTTP 层失败抛 ApiError。"""
    targets = []
    for item in receivers:
        target = dict(item)
        target['method'] = method
        targets.append(target)
    body = {'data': {'receivers': targets, 'msg_data': {'subject': subject, 'content': content}}}
    data = _http('POST', backend, SEND_PATH, body)
    result = data.get('data') if isinstance(data, dict) else None
    if not isinstance(result, dict) or method not in result:
        return False, (u'失败——通知服务的返回里没有「%s」这一项。通常是这种通知方式下一个通知人都没有解析到'
                       u'有效用户（CMDB 的 USER 模型里不存在，或状态不是 valid）；接口在这种情况下照常返回成功。'
                       u'建议：核对「通知人」里填的是 CMDB 用户名（USER 模型的 name），不是姓名或工号' % method)
    value = result.get(method)
    if _text(value) in SEND_FLAG_TEXT:
        return False, u'失败——%s' % SEND_FLAG_TEXT[_text(value)]
    return True, u'成功（接口返回：%s）' % _json_text(value)


# ---------------------------------------------------------------------------
# 报告、汇总与入口
# ---------------------------------------------------------------------------
def _receiver_states(receivers, invalid_users, check_note):
    """通知人核对结果的一段文字，按入参顺序逐个写明。"""
    invalid = set(invalid_users or [])
    parts = []
    for item in receivers:
        if not item.get('user'):
            state = u'由通知服务解析'
        elif check_note:
            state = u'未核对'
        elif item['user'] in invalid:
            state = u'无效（CMDB 的 USER 模型里不存在，或状态不是 valid）'
        else:
            state = u'有效'
        parts.append(u'%s：%s' % (_receiver_label(item), state))
    return u'、'.join(parts)


def _verdict_prefix(results, invalid_users):
    """汇总与报告开头的结果词。results 为 None 表示预览。"""
    if results is None:
        return u'结果=预览（未发送）'
    failed = len([item for item in results if not item[1]])
    if not failed and not invalid_users:
        return u'结果=已发送'
    if failed == len(results):
        return u'结果=发送失败（%d 种通知方式全部失败，无效通知人 %d 个）' % (failed, len(invalid_users))
    return u'结果=部分失败（发送失败=%d，无效通知人=%d）' % (failed, len(invalid_users))


def _report(title, ctx, reason=None):
    """完整报告。第一行是结论；reason 是中止原因（未执行时写在结论后面）。"""
    lines = [title if not reason else u'%s——%s' % (title, reason)]
    lines.append(u'事件 topic：%s' % (ctx['topic'] or u'<空>'))
    if ctx.get('event_id'):
        lines.append(u'事件 ID：%s' % ctx['event_id'])
    lines.append(u'匹配规则：%s' % ctx['rule'])
    lines.append(u'解析后的事件（%s）：%s' % (u'疑似凭证已打码' if ctx['mask'] else u'未打码',
                                             _json_text(ctx['event'])))
    lines.append(u'通知方式：%s' % u'、'.join(ctx['methods']))
    lines.append(u'通知人：%s' % _receiver_states(ctx['receivers'], ctx['invalid_users'], ctx['check_note']))
    notice = ctx['notice']
    lines.append(u'通知内容（%s）：' % (u'预览，未发送' if ctx['results'] is None else u'已提交给通知服务'))
    lines.append(u'  主题：%s' % notice['subject'])
    lines.append(u'  正文：')
    lines.append(_indent(ctx['content'], u'    '))
    if ctx['capped']:
        lines.append(u'  （正文超过上限 %d 字，上面是实际发出的版本；完整正文如下）' % ctx['limit'])
        lines.append(_indent(notice['content'], u'    '))
    if ctx['masked']:
        lines.append(u'已打码的疑似凭证（%d 处）：%s' % (len(ctx['masked']), u'、'.join(ctx['masked'])))
    results = ctx['results']
    if results is not None:
        failed = len([item for item in results if not item[1]])
        lines.append(u'发送结果（成功 %d，失败 %d）：' % (len(results) - failed, failed))
        for method, passed, detail in results:
            lines.append(u'  · %s：%s' % (method, detail))
    for note in ctx['notes']:
        lines.append(u'提示：%s' % note)
    lines.append(u'通知服务：%s；CMDB：%s；执行身份：org=%s user=%s；运行环境：Python %s，%s' % (
        ctx['backend'], ctx['cmdb_backend'] or u'未配置', ctx.get('org') or u'-', ctx['user'],
        _text(sys.version.split()[0]), _text(platform.platform())))
    lines.append(u'耗时：%.1f 秒' % ctx['elapsed'])
    return u'\n'.join(lines)


def _summary(prefix, ctx):
    """一行汇总，结论在最前。"""
    parts = [prefix,
             u'事件=%s %s' % (ctx['rule'], ctx['target']),
             u'通知方式=%s' % u'、'.join(ctx['methods']),
             u'通知人=%s' % u'、'.join([_receiver_label(item) for item in ctx['receivers']])]
    if ctx['results'] is not None:
        failed = len([item for item in ctx['results'] if not item[1]])
        parts.append(u'成功=%d 失败=%d' % (len(ctx['results']) - failed, failed))
    if ctx['invalid_users']:
        parts.append(u'无效通知人=%s' % u'、'.join(ctx['invalid_users']))
    return u'；'.join(parts)


def _emit(outputs):
    for key, value in outputs:
        text = _output_text(value)
        LOGGER.debug(u'[输出] %s：\n%s', _text(key), _text(value))
        try:
            PutStr(key, text)  # noqa: F821（平台注入；本地运行时没有这个函数）
        except NameError:
            print(text)
            sys.stdout.flush()


def _abort(error):
    """没有发出任何通知就结束：原因写进汇总第一行，带报告；两者同时写进脚本输出。返回退出码 2。"""
    LOGGER.error(u'[main] 未执行：%s', error.message)
    outputs = [('summary', u'未执行：%s' % error.message)]
    if error.report:
        LOGGER.error(u'[main] 报告：\n%s', error.report)
        outputs.append(('report', error.report))
    _emit(outputs)
    return 2


def _skip(topic, event, mask):
    """事件不在处理范围：不发送，正常结束。返回退出码 0。"""
    masked = []
    shown = _mask_tree(event, u'', masked) if mask else event
    summary = u'结果=未发送（事件不在处理范围：topic=%s）；支持的事件=%s' % (topic or u'<空>', RULE_NAME)
    lines = [u'%s · 未发送——事件不在处理范围' % TOOL_NAME, summary,
             u'支持的事件：%s（topic 形如 event_v2.instance.modify.<模型ID>）' % RULE_NAME,
             u'解析后的事件（%s）：%s' % (u'疑似凭证已打码' if mask else u'未打码', _json_text(shown))]
    if masked:
        lines.append(u'已打码的疑似凭证（%d 处）：%s' % (len(masked), u'、'.join(masked)))
    _emit([('summary', summary), ('report', u'\n'.join(lines))])
    LOGGER.info(u'[main] 事件不在处理范围，未发送：topic=%s', topic or u'<空>')
    return 0


def main():
    """入口：解析事件 → 匹配 → 生成通知 → 核对 → 预览或发送 → 报告。返回退出码。"""
    started = time.time()
    _read_cli_flags()
    level = _init_logger()
    unknown = _unknown_flags()
    if unknown:
        raise GuardError(u'无法识别的命令行选项：%s。用 -h 或 --help 查看用法。' % _text(u'、'.join(unknown)))
    action = _action()
    limit = _max_chars()
    mask = _mask_on()
    event = parse_msginfo(_msginfo_raw())
    topic, data = split_event(event)
    LOGGER.debug(u'[main] 开始 动作=%s 日志级别=%s python=%s topic=%s system=%s', action, _text(level),
                 _text(sys.version.split()[0]), topic, _text(event.get('system')))
    matched = _match(topic)
    if matched is None:
        return _skip(topic, event, mask)
    rule, object_id = matched
    methods = _methods(_input('notify_method'))
    receivers = _receivers(_input('receivers'))
    backend = _msgsender_backend()
    cmdb_backend = _cmdb_backend()
    names, names_error = _attr_names(cmdb_backend, object_id)
    notice = build_cmdb_instance_edit(data, object_id, topic, names or {}, mask, _console_url())
    content, capped = _cap(notice['content'], limit)
    masked = []
    shown = _mask_tree(event, u'', masked, notice['sensitive']) if mask else event
    ctx = {
        'topic': topic, 'event_id': notice['event_id'], 'rule': rule, 'event': shown, 'mask': mask,
        'methods': methods, 'receivers': receivers, 'invalid_users': [], 'check_note': None,
        'notice': notice, 'content': content, 'capped': capped, 'limit': limit, 'masked': masked,
        'results': None, 'notes': [], 'backend': backend, 'cmdb_backend': cmdb_backend,
        'org': u'', 'user': _user(), 'elapsed': 0.0, 'target': notice['target'],
    }
    if names_error:
        ctx['notes'].append(names_error)
    try:
        ctx['org'] = _org()
        _check_methods(backend, methods)
        ctx['invalid_users'], ctx['check_note'] = _check_users(cmdb_backend, receivers)
        if ctx['check_note']:
            ctx['notes'].append(ctx['check_note'])
        users = [item['user'] for item in receivers if item.get('user')]
        if users and len(ctx['invalid_users']) == len(users):
            raise GuardError(u'通知人全部无效：%s（CMDB 的 USER 模型里不存在，或状态不是 valid）。没有发出任何通知。'
                             % u'、'.join(ctx['invalid_users']))
    except GuardError as error:
        ctx['elapsed'] = time.time() - started
        error.report = _report(u'%s · 未执行' % TOOL_NAME, ctx, error.message)
        return _abort(error)
    invalid = set(ctx['invalid_users'])
    targets = [item for item in receivers if not item.get('user') or item['user'] not in invalid]
    if action == u'发送':
        results = []
        for method in methods:
            try:
                passed, detail = _send(backend, method, targets, notice['subject'], content)
            except ApiError as error:
                LOGGER.error(u'[main] 发送失败 通知方式=%s：\n%s', method, _text(traceback.format_exc()))
                passed = False
                detail = u'失败——%s。建议：%s' % (_exception_text(error), _failure_hint(error))
            results.append((method, passed, detail))
        ctx['results'] = results
    ctx['elapsed'] = time.time() - started
    prefix = _verdict_prefix(ctx['results'], ctx['invalid_users'])
    report = _report(u'%s · %s' % (TOOL_NAME, prefix), ctx)
    summary = _summary(prefix, ctx)
    _emit([('summary', summary), ('report', report), ('notice', u'%s\n%s' % (notice['subject'], content))])
    LOGGER.info(u'[main] 结束 %s 耗时=%.1fs', summary, ctx['elapsed'])
    problems = bool(ctx['invalid_users']) or any([not item[1] for item in ctx['results'] or []])
    if action == u'发送' and problems:
        # 平台的执行详情主要展示脚本输出：发送有问题时，把汇总和完整报告打一遍，默认日志级别就能看到
        LOGGER.error(u'[main] 发送有问题：%s\n%s', summary, report)
        return 1
    return 0


def _print_help():
    print(_output_text(_HELP_TEXT))
    print(_output_text(u'版本：%s %s' % (TOOL_NAME, TOOL_VERSION)))


if __name__ == '__main__':
    _arguments = [_text(argument) for argument in sys.argv[1:]]
    if '-h' in _arguments or '--help' in _arguments:
        _print_help()
        sys.exit(0)
    if '--version' in _arguments:
        print(_output_text(u'%s %s' % (TOOL_NAME, TOOL_VERSION)))
        sys.exit(0)
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except GuardError as error:
        _init_logger()
        sys.exit(_abort(error))
    except Exception as error:
        _init_logger()
        LOGGER.exception(u'[main] 执行失败：%s', _exception_text(error))
        _emit([('summary', u'执行失败：%s\n处理建议：%s' % (_exception_text(error), _failure_hint(error)))])
        sys.exit(2)
