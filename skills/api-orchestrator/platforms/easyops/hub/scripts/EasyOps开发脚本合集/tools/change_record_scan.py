#!/usr/bin/env python
# -*- coding: utf-8 -*-
u"""EasyOps 工具：实例变更记录扫描。

功能：
    扫描指定「模型 × 属性」在时间范围内的实例变更（CMDB 变更历史），把每条变更
    连同负责人写入「变更记录」模型，并通知负责人去查看、确认。

处理过程：
    解析入参与时间 → 解析配置 → 逐个「模型 × 属性」查变更历史 → 定负责人 →
    去掉已写入过的变更 →〔执行〕核对通知方式 → 写入「变更记录」→ 按负责人发通知。

负责人（只取一个人，取到第一个就停）：
    配置里属性下的 owner  →  配置里模型的 owner  →  入参「总负责人」。
    写的姓名按 CMDB 用户（USER 模型）的用户名或昵称匹配；这一级匹配不到就看下一级。
    昵称重名（同一个昵称对应多个用户）时没法确定是谁，不按昵称取，在报告里列出来——请改填用户名。
    三级都匹配不到的变更【不写入、不通知】，在报告里列出来；修正配置后重跑即可补上。

「变更记录」模型每条记录：
    模型 / 变更内容 / 变更时间 / 变更记录URL（唯一键）/ 实例URL / 负责人 / 是否确认（新建为「否」）。
    同一条变更命中多个属性时合成一条，变更内容用「、」连接。
    已写入过的变更（按变更记录URL 里的事件 ID 判断）再次扫描时跳过：不改「是否确认」等
    人工修改，也不重复通知。平台地址变了也不会重复写入。

动作：
    预览（默认）：只列出会写入的记录、会通知谁；不写 CMDB，不发通知。
    执行：写入新增记录，并给每位负责人发一条通知（其名下的新增记录 + 变更记录实例列表 URL）。
          通知正文最多列 NOTICE_MAX_LINES 条明细，完整清单在执行报告里。

入参（平台执行时注入同名变量；本地调试用环境变量 EASYOPS_TOOL_<名称大写> 或命令行 名称=值）：
    start_time      开始时间，留空 = 结束时间的 7 天前。格式 2026-12-17 或 2026-12-17 10:00:00
    end_time        结束时间，留空 = 现在。只写日期时指当天 23:59:59
    config          必填。多行配置，每项一个模型，attr 下每项一个关注的属性：
                        - object_id: HOST
                          object_name: 主机
                          owner: 王五
                          attr:
                            - id: _agentStatus
                              name: Agent状态变化
                              owner: 张三
    general_owner   总负责人：CMDB 用户，可多选；按选择顺序取第一个匹配到的
    notify_method   必填。通知方式（通知管理里已启用的方式）
    action          预览（默认）或 执行
    log_level       日志级别（隐藏）：ERROR（默认）/ INFO / WARN / DEBUG。DEBUG 输出每次请求的请求体和完整响应体

输出：
    PutStr("summary", ...)  一行汇总，第一行就是结论
    PutStr("report", ...)   完整报告（各属性的命中数、逐条变更与负责人、写入与通知结果）
    失败时原因与报告同时写进标准错误日志（平台执行详情的「脚本输出」），默认日志级别可见。

接口（全部是内部 API：请求头 org / user / Host，不需要登录 Cookie）：
    CMDB（默认端口 8079）：
        GET  /change/history                              变更历史（system=cmdb 必填；
                                                           with_children / without_total 必传，缺省接口直接 400）
        POST /v3/object/USER/instance/_search             按用户名、昵称、实例 ID 找负责人
        POST /v3/object/<变更记录模型>/instance/_search     查已写入的变更
        POST /object/<变更记录模型>/instance/_import       写入变更记录（按 变更记录URL upsert）
    通知服务 msgsender（默认端口 8095）：
        GET  /api/v1/message_sender/method                启用中的通知方式
        POST /api/v1/message_sender/send_message          发送

地址：
    平台主机与组织号取 agent 配置文件 conf.yaml（command.server_groups[0].hosts[0].ip、base.client_id），
    读不到时依次取环境变量 EASYOPS_CMDB_BACKEND_URL / EASYOPS_MSGSENDER_BACKEND_URL / EASYOPS_CONSOLE_URL
    （或 EASYOPS_CMDB_FRONTEND_URL），都没有就报错，不会去连 127.0.0.1。

命令行（本地调试用；平台执行时不经过这里）：
    python change_record_scan.py [选项] [名称=值 ...]

    选项：
      -h, --help              显示本说明并退出
      --version               显示版本号并退出
      --config-file 路径      从文件读配置（推荐：配置是多行文本，命令行里不好写）
      --cmdb-url 地址         指定 CMDB 地址，如 http://10.0.0.1:8079
      --msg-url 地址          指定通知服务地址，如 http://10.0.0.1:8095
      --console-url 地址      指定平台访问地址（拼链接用），如 http://10.0.0.1
    也支持不带横线的写法：action=预览 notify_method=easyops_site_message

退出码：
    0  完成：预览；或执行且没有遗留问题
    1  执行了但有遗留问题（看报告里的「问题」）：有变更定不到负责人（未写入）、写入后回读数量对不上、
       有负责人没收到通知
    2  没有写入任何记录就中止：参数错误、配置解析失败、接口报错、变更记录模型不存在、通知方式无效

示例：
    # 1) 预览：看最近 7 天会写入哪些变更、通知谁
    EASYOPS_ORG=1888 EASYOPS_USER=easyops EASYOPS_CMDB_BACKEND_URL=http://10.0.0.1:8079 \\
        EASYOPS_MSGSENDER_BACKEND_URL=http://10.0.0.1:8095 EASYOPS_CONSOLE_URL=http://10.0.0.1 \\
        python change_record_scan.py --config-file config.yaml notify_method=easyops_site_message

    # 2) 执行：写入并发通知，打开调试日志
    python change_record_scan.py --config-file config.yaml notify_method=easyops_site_message \\
        general_owner=wwh action=执行 log_level=DEBUG
"""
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
except ImportError:                 # 没有 yaml 库时按固定格式逐行解析配置
    yaml = None

IS_PY2 = sys.version_info[0] == 2
if IS_PY2:
    import urllib2 as _urlrequest
    import urllib as _urlparse
    from urllib2 import HTTPError as _HTTPError
    from urllib2 import URLError as _URLError
else:
    import urllib.request as _urlrequest
    import urllib.parse as _urlparse
    from urllib.error import HTTPError as _HTTPError
    from urllib.error import URLError as _URLError

TOOL_NAME = u'实例变更记录扫描'
TOOL_VERSION = '1.0.1'

# ---- 写入目标：「变更记录」模型 ----
RECORD_MODEL = 'CHANGE_RECORD@ONEMODEL'   # 模型 ID
RECORD_UNIQUE_KEY = 'change_url'          # 唯一键：变更记录URL
RECORD_OWNER_FIELD = 'owner'              # 模型上指向 USER 的关系字段（负责人）
RECORD_CONFIRMED = u'否'                  # 新建记录的「是否确认」

# ---- 扫描范围与批量大小 ----
DEFAULT_DAYS = 7          # 开始时间留空时，取结束时间的几天前
PAGE_SIZE = 1000          # 变更历史每页条数（接口上限 3000）
MAX_PAGES = 1000          # 每个「模型 × 属性」最多翻多少页
EXISTING_CHUNK = 200      # 查「已写入的变更」时，一批比对多少个事件 ID
WRITE_BATCH = 200         # 每批写入多少条记录
NOTICE_MAX_LINES = 30     # 通知正文最多列多少条明细（完整清单在报告里）
HTTP_TIMEOUT = 30         # 单次请求超时秒数
READBACK_RETRY = 3        # 写入后回读数量对不上时，隔几秒再读一次

CMDB_PORT = 8079
MSGSENDER_PORT = 8095
HOST_HEADER = 'admin.easyops.local'
HISTORY_PATH = '/change/history'
SEARCH_PATH = '/v3/object/%s/instance/_search'
IMPORT_PATH = '/object/%s/instance/_import'
NOTIFY_CONFIG_MODEL = '_MSGSENDER_NOTIFY_CONFIG@EASYOPS'
METHOD_PATH = '/api/v1/message_sender/method'
SEND_PATH = '/api/v1/message_sender/send_message'
CHANGE_URL_PATH = '/next/cmdb-changelog/detail/%s'
INSTANCE_URL_PATH = '/next/next-cmdb-instance-management/next/%s/instance/%s'
LIST_URL_PATH = '/next/next-cmdb-instance-management/next/%s/list'
SEND_FLAG_TEXT = {
    'not support': u'通知服务里没有这种通知方式（接口返回 not support）',
    'disable': u'这种通知方式已被停用（接口返回 disable）',
    'error': u'通知方式自己的发送脚本报错（接口返回 error）；原因在通知服务的日志里',
}

AGENT_CONF_PATH = (r'C:\easyOps\agent\conf\conf.yaml' if platform.system().lower() == 'windows'
                   else '/usr/local/easyops/agent/conf/conf.yaml')   # 平台主机与组织号优先从这里取
AGENT_CONFIG_CACHE = None
CLI = {'cmdb_url': '', 'msg_url': '', 'console_url': '', 'config_file': None}
INPUT_NAMES = ('start_time', 'end_time', 'config', 'general_owner', 'notify_method', 'action', 'log_level')
CLI_FLAGS = ('h', 'help', 'version', 'config-file', 'cmdb-url', 'msg-url', 'console-url')


class GuardError(Exception):
    u"""参数、环境或校验错误。消息直接给使用者看；report 可带一份完整报告。"""

    def __init__(self, message, report=None):
        Exception.__init__(self, message)
        self.message = message
        self.report = report


class ApiError(Exception):
    u"""接口调用失败。status 是 HTTP 状态码（连接失败时为 None），detail 是平台返回的错误原文。"""

    def __init__(self, message, status=None, detail=u''):
        Exception.__init__(self, message)
        self.message = message
        self.status = status
        self.detail = detail


# ---------------------------------------------------------------------------
# 文本与类型（py2 / py3 兼容）
# ---------------------------------------------------------------------------
def _text(value):
    u"""统一成文本：py2 得到 unicode，py3 得到 str。"""
    if value is None:
        return u'' if IS_PY2 else ''
    if IS_PY2:
        if isinstance(value, unicode):
            return value
        if isinstance(value, str):
            try:
                return value.decode('utf-8')
            except UnicodeDecodeError:
                return value.decode('utf-8', 'replace')
        return unicode(value)
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    return str(value)


def _output_text(value):
    u"""输出用文本：PutStr 与 print 在 py2 agent 里要 utf-8 bytes，不能留给它做 ascii 隐式编码。"""
    text = _text(value)
    if IS_PY2 and isinstance(text, unicode):
        return text.encode('utf-8')
    return text


def _exception_text(error):
    return _text(getattr(error, 'message', None) or error)


def _json_text(value):
    u"""紧凑（不带空格）、保留中文、键排序（py2 的字典没有稳定顺序）的 JSON 文本。"""
    return _text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')))


def _int(value, default=0):
    u"""转整数；空值、布尔、不可转换时返回 default。"""
    try:
        if value is None or value == '' or isinstance(value, bool):
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _pick(item, *names):
    u"""按顺序取第一个非空字段（兼容不同平台版本的下划线 / 驼峰键名）。"""
    for name in names:
        value = item.get(name)
        if value not in (None, ''):
            return value
    return u''


def _fmt_time(seconds):
    return _text(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(seconds)))


class _Utf8Stream(object):
    u"""把日志流包一层：写入前统一成 utf-8，避免 py2 往 ascii 流写中文时报编码错误。"""

    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        self._stream.write(_output_text(text))

    def flush(self):
        self._stream.flush()


LOGGER = logging.getLogger('change_record_scan')


def _init_logger():
    u"""日志默认 ERROR；入参 log_level 或环境变量 EASYOPS_LOG_LEVEL / LOG_LEVEL 可切到 INFO / DEBUG。"""
    raw = _text(_input('log_level', '')) or os.environ.get('EASYOPS_LOG_LEVEL') or os.environ.get('LOG_LEVEL') or 'ERROR'
    name = raw.strip().upper()
    if name not in ('DEBUG', 'INFO', 'WARN', 'ERROR'):
        name = 'ERROR'
    LOGGER.setLevel({'DEBUG': logging.DEBUG, 'INFO': logging.INFO, 'WARN': logging.WARNING}.get(name, logging.ERROR))
    if not LOGGER.handlers:
        handler = logging.StreamHandler(_Utf8Stream(sys.stderr))
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        LOGGER.addHandler(handler)
    LOGGER.propagate = False


# ---------------------------------------------------------------------------
# 入参（平台注入 globals 同名变量；本地调试兼容环境变量与命令行）
# ---------------------------------------------------------------------------
def _argv_pairs():
    u"""命令行入参归一为 (名称, 值)：兼容 name=value、--name=value、--name value、--flag。"""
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


def _input(name, default=None):
    value = globals().get(name)
    if value not in (None, ''):
        return value
    value = os.environ.get('EASYOPS_TOOL_' + name.upper())
    if value not in (None, ''):
        return value
    for key, val in _argv_pairs():
        if key == name or key == name.replace('_', '-'):
            return val
    return default


def _read_cli_flags():
    known = set(CLI_FLAGS) | set(INPUT_NAMES) | set([name.replace('_', '-') for name in INPUT_NAMES])
    for key, val in _argv_pairs():
        if key not in known:
            raise GuardError(u'无法识别的命令行选项：%s。用 -h 或 --help 查看用法。' % _text(key))
        if key in ('cmdb-url', 'cmdb_url'):
            CLI['cmdb_url'] = val
        elif key in ('msg-url', 'msg_url'):
            CLI['msg_url'] = val
        elif key in ('console-url', 'console_url'):
            CLI['console_url'] = val
        elif key in ('config-file', 'config_file'):
            try:
                with open(val, 'rb') as stream:
                    CLI['config_file'] = _text(stream.read())
            except Exception as error:
                raise GuardError(u'读不到配置文件「%s」：%s' % (_text(val), _exception_text(error)))


def _action():
    action = _text(_input('action', u'预览')).strip() or u'预览'
    if action not in (u'预览', u'执行'):
        raise GuardError(u'「动作」只支持 预览 或 执行，当前：%s。没有写入任何记录，也没有发通知。' % action)
    return action


TIME_RE = re.compile(r'^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?$')


def _parse_time(raw, default, is_end):
    u"""入参时间 → 时间戳。接受 2026-12-17、2026-12-17 10:00、2026-12-17 10:00:00（日期与时间之间可用空格或 T）。
    只写日期时：开始时间指当天 00:00:00，结束时间指当天 23:59:59。"""
    text = _text(raw).strip()
    if not text:
        return default
    found = TIME_RE.match(text)
    if not found:
        raise GuardError(u'时间格式不对：「%s」。请写成 2026-12-17 或 2026-12-17 10:00:00。没有写入任何记录，也没有发通知。' % text)
    year, month, day = _int(found.group(1)), _int(found.group(2)), _int(found.group(3))
    hour, minute, second = _int(found.group(4), None), _int(found.group(5), None), _int(found.group(6), None)
    if hour is None and is_end:
        hour, minute, second = 23, 59, 59
    try:
        stamp = time.mktime((year, month, day, hour or 0, minute or 0, second or 0, 0, 0, -1))
    except (OverflowError, ValueError):
        stamp = None
    if stamp is None or time.strftime('%Y-%m-%d', time.localtime(stamp)) != '%04d-%02d-%02d' % (year, month, day):
        raise GuardError(u'日期不存在：「%s」。没有写入任何记录，也没有发通知。' % text)
    return stamp


def _values(raw):
    u"""多值归一成去重的文本列表：接受 list/tuple、JSON 数组字符串、逗号 / 分号 / 顿号 / 换行分隔的文本。
    元素是对象时取 instanceId，其次 name。"""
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
            except ValueError:
                parsed = None
        items = parsed if isinstance(parsed, list) else re.split(u'[,，;；、\r\n]+', text)
    result = []
    for item in items:
        if isinstance(item, dict):
            item = item.get('instanceId') or item.get('name')
        value = _text(item).strip().strip(u'"\'')
        if value and value not in result:
            result.append(value)
    return result


def _names(raw):
    u"""配置里的 owner：可以写一个人，也可以用逗号、顿号、空格分隔写多个（按书写顺序取第一个匹配到的）。"""
    result = []
    for item in _values(raw):
        for name in re.split(u'\\s+', item):
            if name and name not in result:
                result.append(name)
    return result


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
def _unquote(text):
    if len(text) >= 2 and text[0] == text[-1] and text[0] in (u'"', u"'"):
        return text[1:-1]
    return text


def _parse_config_lines(text):
    u"""没有 yaml / json 可用时，按固定格式逐行解析：顶层「- 」开头的行是一个模型，模型里 attr 下面
    缩进的「- 」行是一个属性，其余行写进最近的一项。解析不了的行报 GuardError（带行号）。"""
    models, target, model, attr_open, base = [], None, None, False, None
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.expandtabs(2).rstrip()
        body = line.strip()
        if not body or body.startswith('#'):
            continue
        indent = len(line) - len(line.lstrip())
        if base is None:
            base = indent
        parts = re.split(u'[:：]', body.lstrip('-').strip(), 1)
        if len(parts) != 2:
            raise GuardError(u'配置第 %d 行不是「名称: 值」的写法：%s' % (number, _text(raw).strip()))
        key, value = parts[0].strip(), _unquote(parts[1].strip())
        if body.startswith('-'):
            if attr_open and indent > base:               # attr 列表里的一项：一个属性
                target = {}
                model['attr'].append(target)
            else:                                         # 顶层列表项：一个模型
                model, target, attr_open = {'attr': []}, None, False
                target = model
                models.append(model)
        elif target is None:
            raise GuardError(u'配置第 %d 行不属于任何模型项（第一行要以「- 」开头）：%s' % (number, _text(raw).strip()))
        target[key] = value
        if target is model and key == 'attr' and not value:
            target['attr'] = []
            attr_open = True
    return models


def _config(raw):
    u"""配置 → [{object_id, object_name, owner: [姓名], attr: [{id, name, owner: [姓名]}]}]。
    依次按 JSON、YAML（有 yaml 库时）、固定格式逐行解析。"""
    if isinstance(raw, (list, tuple, dict)):
        data = raw
    else:
        text = _text(raw).strip()
        if not text:
            raise GuardError(u'「配置」为空。请按下面的格式填写，每项一个模型：\n- object_id: HOST\n  attr:\n    - id: _agentStatus')
        data = None
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if data is None and yaml is not None:
            try:
                data = yaml.safe_load(text.encode('utf-8') if IS_PY2 else text)
            except Exception:
                data = None
        if data is None:
            data = _parse_config_lines(text)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data:
        raise GuardError(u'「配置」必须是一个列表（每项一个模型），当前不是。没有写入任何记录，也没有发通知。')
    models = []
    for number, item in enumerate(data, 1):
        if not isinstance(item, dict):
            raise GuardError(u'配置第 %d 项不是模型定义（应写成「- object_id: ...」）。' % number)
        object_id = _text(item.get('object_id') or item.get('objectId') or '').strip()
        if not object_id:
            raise GuardError(u'配置第 %d 项缺少 object_id。' % number)
        attrs_raw = item.get('attr') or []
        if isinstance(attrs_raw, dict):
            attrs_raw = [dict(v, id=k) if isinstance(v, dict) else {'id': k, 'name': v} for k, v in attrs_raw.items()]
        if not isinstance(attrs_raw, list) or not attrs_raw:
            raise GuardError(u'配置第 %d 项（%s）没有 attr。每个模型至少要有一个关注的属性。' % (number, object_id))
        attrs = []
        for item_attr in attrs_raw:
            attr_id = _text(item_attr.get('id') or '').strip() if isinstance(item_attr, dict) else ''
            if not attr_id:
                raise GuardError(u'配置第 %d 项（%s）的 attr 里有缺少 id 的属性。' % (number, object_id))
            attrs.append({'id': attr_id,
                          'name': _text(item_attr.get('name') or '').strip() or attr_id,
                          'owner': _names(item_attr.get('owner'))})
        models.append({'object_id': object_id,
                       'object_name': _text(item.get('object_name') or item.get('objectName') or '').strip() or object_id,
                       'owner': _names(item.get('owner')),
                       'attr': attrs})
    return models


# ---------------------------------------------------------------------------
# 服务地址与请求头（内部 API：仿 sdk/easyops_client.py 的 internal 模式）
# ---------------------------------------------------------------------------
def _agent_config_host_org():
    u"""读 agent conf.yaml：平台主机（command.server_groups[0].hosts[0].ip）与组织号（base.client_id）。"""
    global AGENT_CONFIG_CACHE
    if AGENT_CONFIG_CACHE is not None:
        return AGENT_CONFIG_CACHE
    try:
        with open(AGENT_CONF_PATH, 'r') as stream:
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
        LOGGER.debug(u'[_agent_config_host_org] 读取 agent 配置失败 path=%s：%s', _text(AGENT_CONF_PATH), _exception_text(error))
    return (u'', u'')


def _org():
    _agent_host, agent_org = _agent_config_host_org()
    value = agent_org or globals().get('EASYOPS_ORG') or os.environ.get('EASYOPS_ORG')
    if value in (None, ''):
        raise GuardError(u'无法确定组织（org）。需要 agent 配置文件 %s 里的 base.client_id，或环境变量 EASYOPS_ORG。'
                         % _text(AGENT_CONF_PATH))
    return _text(value)


def _user():
    return _text(globals().get('EASYOPS_USER') or os.environ.get('EASYOPS_USER') or 'easyops')


def _env_url(*names):
    u"""按顺序取第一个非空的环境变量 / 平台注入变量。"""
    for name in names:
        value = globals().get(name) or os.environ.get(name) or ''
        if _text(value).strip():
            return _text(value).strip()
    return u''


def _host(value):
    return re.sub(r'^https?://', '', _text(value or '')).split('/', 1)[0].split(':', 1)[0]


def _backend(kind):
    u"""CMDB / 通知服务地址：命令行 > agent 配置的平台主机 + 默认端口 > EASYOPS_* 环境变量。"""
    port = CMDB_PORT if kind == 'cmdb' else MSGSENDER_PORT
    if CLI[kind + '_url']:
        return _text(CLI[kind + '_url']).rstrip('/')
    agent_host, _agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s:%d' % (_host(agent_host), port)
    names = (('EASYOPS_CMDB_BACKEND_URL', 'EASYOPS_CMDB_HOST', 'EASYOPS_CMDB_SERVICE_HOST') if kind == 'cmdb'
             else ('EASYOPS_MSGSENDER_BACKEND_URL',))
    value = _env_url(*names)
    if not value:
        return u''
    if re.match(r'^https?://', value):
        return value.rstrip('/')
    return value if ':' in value else 'http://%s:%d' % (_host(value), port)


def _console_url():
    u"""平台访问地址，用来拼变更记录 / 实例 / 列表链接。回环地址（127.0.0.1 等）对收通知的人没有意义，不用——
    实测沙箱里注入的 EASYOPS_CONSOLE_URL 就是 http://127.0.0.1。"""
    if CLI['console_url']:
        return _text(CLI['console_url']).rstrip('/')
    agent_host, _agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s' % _host(agent_host)
    value = _env_url('EASYOPS_CONSOLE_URL', 'EASYOPS_CMDB_FRONTEND_URL').rstrip('/')
    if value and not re.match(r'^https?://', value, re.I):
        value = 'http://' + value
    if re.match(r'^https?://(127[.]|localhost|\[::1\])', value, re.I):
        return u''
    return value


def _quote(text, safe):
    u"""URL 路径分段转义（py2 的 urllib.quote 只接受字节串）。"""
    if IS_PY2:
        return _text(_urlparse.quote(_text(text).encode('utf-8'), safe=safe.encode('utf-8')))
    return _text(_urlparse.quote(_text(text), safe=safe))


def _query(params):
    pairs = [(_text(key), _text(value)) for key, value in params]
    if IS_PY2:
        pairs = [(key.encode('utf-8'), value.encode('utf-8')) for key, value in pairs]
    return _text(_urlparse.urlencode(pairs))


def _call(method, base_url, path, body=None, timeout=HTTP_TIMEOUT):
    u"""调内部 API。成功返回解析后的响应（dict）；失败抛 ApiError（消息含方法、地址与平台错误原文）。
    检查 HTTP 状态与业务 code（code 不为 0 即失败）。"""
    text_base = _text(base_url or '')
    if not re.match(r'^https?://', text_base):
        raise GuardError(u'内部 API 缺少有效的服务地址：%s。需要 agent 配置文件 %s 里的平台主机，或环境变量 '
                         u'EASYOPS_CMDB_BACKEND_URL / EASYOPS_MSGSENDER_BACKEND_URL。'
                         % (text_base or u'<空>', _text(AGENT_CONF_PATH)))
    url = text_base + path
    headers = {'Host': HOST_HEADER, 'org': _org(), 'user': _user()}
    payload = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        payload = _text(json.dumps(body, ensure_ascii=False)).encode('utf-8')
    if IS_PY2:
        headers = dict([(_text(key).encode('utf-8'), _text(value).encode('utf-8')) for key, value in headers.items()])
    LOGGER.debug(u'[_call] -> %s %s 请求体=%s', _text(method), _text(url), _text(payload) if payload is not None else u'<无>')
    # py2 的 httplib 把请求行原样拼进请求头缓冲区：URL 是 unicode 时请求头也成了 unicode，
    # 再拼接含中文的 utf-8 请求体就按 ascii 解码报错（实测 PyPy 2.7）。所以 py2 下 URL 必须是字节串。
    request = _urlrequest.Request(url.encode('utf-8') if IS_PY2 else url, data=payload, headers=headers)
    unverified = getattr(ssl, '_create_unverified_context', None) if ssl is not None else None
    try:
        if url.lower().startswith('https://') and unverified is not None:
            response = _urlrequest.urlopen(request, timeout=timeout, context=unverified())
        else:
            response = _urlrequest.urlopen(request, timeout=timeout)
        status, raw = response.getcode(), response.read()
    except _HTTPError as error:
        status, raw = error.code, error.read()
    except _URLError as error:
        LOGGER.debug(u'[_call] 连接阶段异常原文：\n%s', _text(traceback.format_exc()))
        raise ApiError(u'%s %s 连接或读取失败：%s' % (_text(method), _text(url), _exception_text(error)))
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else _text(raw)
    LOGGER.debug(u'[_call] <- HTTP %s 响应体=%s', status, text)
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    detail = (_text(data.get('error') or data.get('msg') or data.get('codeExplain') or u'')
              if isinstance(data, dict) else text[:500])
    if status >= 400 or (isinstance(data, dict) and data.get('code') not in (None, 0, '0')):
        raise ApiError(u'HTTP %s %s %s：%s' % (status, _text(method), _text(url), detail or text[:500] or u'<空响应>'), status, detail)
    if not isinstance(data, dict):
        raise ApiError(u'响应不是 JSON 对象（%s %s）：%s' % (_text(method), _text(url), text[:500] or u'<空响应>'), status, detail)
    return data


def _failure_hint(error):
    u"""按失败形态给出对路的排查方向。"""
    text = _exception_text(error)
    status = getattr(error, 'status', None)
    detail = _text(getattr(error, 'detail', u''))
    looked = text + u' ' + detail
    if u'连接或读取失败' in text:
        return (u'请求没有发到服务：执行主机到平台的 CMDB（端口 %d）或通知服务（端口 %d）不通。脚本用的地址 = agent '
                u'配置文件 %s 里的平台主机 + 端口，读不到时取环境变量 EASYOPS_CMDB_BACKEND_URL / EASYOPS_MSGSENDER_BACKEND_URL。'
                % (CMDB_PORT, MSGSENDER_PORT, _text(AGENT_CONF_PATH)))
    if RECORD_MODEL in looked:
        return u'「变更记录」模型（%s）不存在或缺少字段。请先导入模型定义，再运行本工具。' % RECORD_MODEL
    if u'access_resource_change_log' in looked:
        return u'当前账号没有访问变更历史的权限（permission:access_resource_change_log），请联系管理员授权。'
    if status in (401, 403) or u'permission' in looked.lower() or u'权限' in looked:
        return u'平台拒绝了请求：当前账号没有权限，或组织（org）/ 用户（user）请求头不对。'
    if status == 404:
        return u'接口返回 404：当前平台版本没有这个接口路径，或服务地址指向了别的服务。请核对地址与端口。'
    if status == 400:
        return u'请求参数不被接受（%s）。请确认平台版本，并把 log_level 设为 DEBUG 重跑查看请求。' % (detail or u'无说明')
    if status in (500, 502, 503):
        return u'服务内部错误（%s）。稍后重试；仍失败时把 log_level 设为 DEBUG 重跑并携日志联系平台运维。' % (detail or u'无说明')
    return u'请看上面的错误原文；把 log_level 设为 DEBUG 重跑，可看到每次请求的地址、请求体和完整响应体。'


# ---------------------------------------------------------------------------
# 扫描：变更历史 → 记录
# ---------------------------------------------------------------------------
def _fetch_events(cmdb, object_id, attr_id, start_text, end_text):
    u"""拉某个「模型 × 属性」在时间范围内的全部变更事件（实例级明细在子事件里，所以 with_children=true）。"""
    events, page = [], 1
    base = HISTORY_PATH + '?' + _query([
        ('system', 'cmdb'), ('with_children', 'true'), ('without_total', 'false'),
        ('pageSize', str(PAGE_SIZE)), ('target_category', object_id), ('field_id', attr_id),
        ('start_time', start_text), ('end_time', end_text)])
    while page <= MAX_PAGES:
        data = _call('GET', cmdb, '%s&page=%d' % (base, page)).get('data') or {}
        rows = data.get('list') or []
        events.extend([row for row in rows if isinstance(row, dict)])
        if not rows or len(events) >= _int(data.get('total')):
            break
        page += 1
    return events


def _event_ext(event):
    u"""事件的扩展信息（ext_info）。"""
    ext = event.get('ext_info')
    if not isinstance(ext, dict):
        ext = event.get('extInfo')
    return ext if isinstance(ext, dict) else {}


def _event_id(event):
    u"""事件的 event_id；没有实例的事件（如批量操作的汇总）返回空，不记。"""
    event_id = _text(_pick(event, 'event_id', 'eventId')).strip()
    return event_id if event_id and _text(_pick(event, 'target_id', 'targetId')).strip() else u''


def _build_records(groups, general):
    u"""事件 → 记录（按事件 ID 去重；同一条变更命中多个属性时合成一条）。
    每条记录的 levels 是按顺序排好的负责人候选 [(级别名, [姓名])]：命中它的各属性的 owner（按配置顺序）→ 模型 owner → 总负责人。
    变更时间取实例的更新时间 ext_info._ts（即变更真正发生的时刻）；事件上的 ctime 是变更历史落库的时间，
    延迟落库时会晚很多（实测相差近一小时），只在 _ts 缺失时兜底。"""
    records, index = [], {}
    for model, attr, events in groups:
        for event in events:
            event_id = _event_id(event)
            if not event_id:
                continue
            record = index.get(event_id)
            if record is None:
                record = {'event_id': event_id, 'object_id': model['object_id'], 'object_name': model['object_name'],
                          'instance_id': _text(_pick(event, 'target_id', 'targetId')).strip(),
                          'change_time': _int(_event_ext(event).get('_ts'), 0) or _int(_pick(event, 'ctime'), 0),
                          'contents': [], 'attr_levels': [], 'levels': []}
                index[event_id] = record
                records.append(record)
                for label, names in ((u'模型负责人', model['owner']), (u'总负责人', general)):
                    if names:
                        record['levels'].append((label, names))
            if attr['name'] not in record['contents']:
                record['contents'].append(attr['name'])
            level = (u'属性负责人', attr['owner'])
            if attr['owner'] and level not in record['attr_levels']:
                record['attr_levels'].append(level)
    for record in records:
        record['levels'] = record['attr_levels'] + record['levels']
    records.sort(key=lambda record: -record['change_time'])     # 最新的变更排最前（稳定排序，同一时刻保持配置顺序）
    return records


def _load_users(cmdb, records):
    u"""一次查出负责人候选里出现的所有姓名 / 实例 ID 对应的 CMDB 用户。
    返回 (按用户名, 按昵称, 按实例ID, 昵称重名的)：前三张表的值是 {instanceId, name, nickname}；
    昵称重名的是 {昵称: [用户名...]}——同一个昵称对应多个用户时没法确定是谁，不放进「按昵称」表（实测 .24 上
    好几个用户的昵称都是「test」，随手取一个会把变更派给不相干的人）。"""
    tokens = []
    for record in records:
        for _label, names in record['levels']:
            for name in names:
                if name not in tokens:
                    tokens.append(name)
    by_name, by_nickname, by_id, duplicated = {}, {}, {}, {}
    if not tokens:
        return by_name, by_nickname, by_id, duplicated
    body = {'page': 1, 'page_size': len(tokens) * 3, 'fields': ['instanceId', 'name', 'nickname'],
            'query': {'$or': [{'name': {'$in': tokens}}, {'nickname': {'$in': tokens}},
                              {'instanceId': {'$in': tokens}}]}}
    data = _call('POST', cmdb, SEARCH_PATH % 'USER', body).get('data') or {}
    found = []
    for row in data.get('list') or []:
        if not isinstance(row, dict) or not row.get('instanceId'):
            continue
        user = {'instanceId': _text(row['instanceId']), 'name': _text(row.get('name') or u''),
                'nickname': _text(row.get('nickname') or u'')}
        by_name[user['name']] = user
        by_id[user['instanceId']] = user
        found.append(user)
    for user in found:
        nickname = user['nickname']
        if not nickname:
            continue
        first = by_nickname.get(nickname)
        if first is None:
            by_nickname[nickname] = user
        elif first['instanceId'] != user['instanceId']:
            duplicated.setdefault(nickname, [first['name']]).append(user['name'])
    for nickname in duplicated:
        by_nickname.pop(nickname, None)
    return by_name, by_nickname, by_id, duplicated


def _pick_owner(record, users):
    u"""按「属性负责人 → 模型负责人 → 总负责人」取第一个人：先按用户名、再按昵称、最后按实例 ID 匹配。"""
    by_name, by_nickname, by_id, _duplicated = users
    for label, names in record['levels']:
        for name in names:
            user = by_name.get(name) or by_nickname.get(name) or by_id.get(name)
            if user:
                return user, u'%s：%s' % (label, user['name'])
    return None, u''


def _existing(cmdb, event_ids):
    u"""「变更记录」里已经写入过的事件 ID 集合。只比较变更记录URL 里的事件 ID 部分。"""
    found, ids = set(), [event_id for event_id in event_ids if event_id]
    path = SEARCH_PATH % _quote(RECORD_MODEL, u'@')
    for offset in range(0, len(ids), EXISTING_CHUNK):
        chunk = ids[offset:offset + EXISTING_CHUNK]
        body = {'page': 1, 'page_size': len(chunk), 'fields': [RECORD_UNIQUE_KEY],
                'query': {'$or': [{RECORD_UNIQUE_KEY: {'$like': '%%/%s' % event_id}} for event_id in chunk]}}
        data = _call('POST', cmdb, path, body).get('data') or {}
        for row in data.get('list') or []:
            found.add(_text(row.get(RECORD_UNIQUE_KEY)).rsplit('/', 1)[-1])
    return found


def _row(record, user, console):
    row = {'model': record['object_name'], 'content': u'、'.join(record['contents']),
           'change_time': _fmt_time(record['change_time']),
           RECORD_UNIQUE_KEY: console + CHANGE_URL_PATH % record['event_id'],
           'instance_url': console + INSTANCE_URL_PATH % (record['object_id'], record['instance_id']),
           'confirmed': RECORD_CONFIRMED,
           RECORD_OWNER_FIELD: user['instanceId']}
    return row


COUNT_FIELDS = (('insert_count', u'新增'), ('update_count', u'更新'), ('failed_count', u'失败'))


def _write(cmdb, records, owners, console):
    u"""写入新增记录（按 变更记录URL upsert），再回读核对数量。
    返回 (回读到的条数, 接口返回的计数说明, 说明或 None)。"""
    path = IMPORT_PATH % _quote(RECORD_MODEL, u'@')
    counts = {'insert_count': 0, 'update_count': 0, 'failed_count': 0}
    for offset in range(0, len(records), WRITE_BATCH):
        chunk = [_row(record, owners[record['event_id']], console) for record in records[offset:offset + WRITE_BATCH]]
        data = _call('POST', cmdb, path, {'keys': [RECORD_UNIQUE_KEY], 'datas': chunk}).get('data')
        for key in counts:
            counts[key] += _int((data or {}).get(key))
    counted = u'、'.join([u'%s %d' % (label, counts[key]) for key, label in COUNT_FIELDS])
    ids = [record['event_id'] for record in records]
    written = len(_existing(cmdb, ids))
    if written < len(records):
        time.sleep(READBACK_RETRY)
        written = len(_existing(cmdb, ids))
    note = None
    if counts['failed_count'] or written < len(records):
        note = (u'写入「变更记录」后数量对不上：应写 %d 条，接口返回 %s，回读到 %d 条。请打开「变更记录」模型核对；'
                u'重跑本工具会补写缺的，已有的不会重复。' % (len(records), counted, written))
    return written, counted, note


# ---------------------------------------------------------------------------
# 通知
# ---------------------------------------------------------------------------
def _method(backend, cmdb, raw):
    u"""通知方式入参 → 发送接口认的方式名。入参可以是方式名，也可以是通知配置的实例 ID。"""
    value = _text(raw).strip()
    if not value:
        raise GuardError(u'「通知方式」为空。请选择通知管理里已启用的通知方式。没有写入任何记录，也没有发通知。')
    available = {}
    for item in (_call('GET', backend, METHOD_PATH).get('data') or []):
        if isinstance(item, dict) and item.get('inform_type'):
            available[_text(item['inform_type'])] = item.get('enable')
    if value in available:
        return value
    body = {'page': 1, 'page_size': 5, 'fields': ['name'],
            'query': {'$or': [{'instanceId': value}, {'name': value}]}}
    for row in (_call('POST', cmdb, SEARCH_PATH % _quote(NOTIFY_CONFIG_MODEL, u'@'), body).get('data') or {}).get('list') or []:
        if _text(row.get('name')) in available:
            return _text(row['name'])
    raise GuardError(u'通知方式不存在或未启用：%s。当前启用中的通知方式：%s。没有写入任何记录，也没有发通知。'
                     % (value, u'、'.join(sorted(available)) or u'<无>'))


def _send(backend, method, user_name, subject, content):
    u"""给一个人发一条通知。返回 (是否成功, 说明文本)。"""
    body = {'data': {'receivers': [{'user': user_name, 'method': method}],
                     'msg_data': {'subject': subject, 'content': content}}}
    result = _call('POST', backend, SEND_PATH, body).get('data')
    if not isinstance(result, dict) or method not in result:
        return False, (u'通知服务的返回里没有「%s」这一项。通常是通知服务没有把这个用户解析成有效的收件人'
                       u'（CMDB 的 USER 模型里不存在，或状态不是 valid）；接口在这种情况下照常返回成功。' % method)
    value = result.get(method)
    if _text(value) in SEND_FLAG_TEXT:
        return False, SEND_FLAG_TEXT[_text(value)]
    return True, u'成功（接口返回：%s）' % _json_text(value)


def _notice(records, console):
    u"""一条通知的 (主题, 正文)：其名下的新增记录 + 变更记录实例列表 URL。"""
    lines = [u'您名下有 %d 条实例变更待确认，请点击链接查看，并把「是否确认」改为「是」：' % len(records)]
    for record in records[:NOTICE_MAX_LINES]:
        lines.append(u'· [%s] %s（%s）' % (record['object_name'], u'、'.join(record['contents']), _fmt_time(record['change_time'])))
        lines.append(u'  实例：%s' % (console + INSTANCE_URL_PATH % (record['object_id'], record['instance_id'])))
    if len(records) > NOTICE_MAX_LINES:
        lines.append(u'……其余 %d 条见下方列表' % (len(records) - NOTICE_MAX_LINES))
    lines.append(u'变更记录列表：%s' % (console + LIST_URL_PATH % RECORD_MODEL))
    return u'【变更记录待确认】%d 条实例变更' % len(records), u'\n'.join(lines)


# ---------------------------------------------------------------------------
# 报告与入口
# ---------------------------------------------------------------------------
def _emit(outputs):
    for key, value in outputs:
        text = _output_text(value)
        try:
            PutStr(key, text)  # noqa: F821（平台注入；本地运行时没有这个函数）
        except NameError:
            print(text)
            sys.stdout.flush()


def _abort(error):
    u"""没有写入任何记录就结束：原因写进汇总第一行，带报告；两者同时写进脚本输出。返回退出码 2。"""
    hint = _failure_hint(error) if isinstance(error, ApiError) else u''
    report = getattr(error, 'report', None)
    message = _text(getattr(error, 'message', None) or error)
    summary = message if not hint else u'%s\n处理建议：%s' % (message, hint)
    if isinstance(error, ApiError):
        LOGGER.error(u'[main] 接口调用失败：\n%s', _text(traceback.format_exc()))
    LOGGER.error(u'[main] 未执行：%s', summary)
    outputs = [('summary', u'未执行：%s' % summary)]
    if report:
        LOGGER.error(u'[main] 报告：\n%s', _text(report))
        outputs.append(('report', report))
    _emit(outputs)
    return 2


def main():
    u"""入口：入参 → 配置 → 查变更历史 → 定负责人 → 去重 → 预览或（核对通知方式 → 写入 → 通知）→ 报告。返回退出码。"""
    started = time.time()
    _read_cli_flags()
    _init_logger()
    action = _action()
    end_stamp = _parse_time(_input('end_time'), time.time(), True)
    start_stamp = _parse_time(_input('start_time'), end_stamp - DEFAULT_DAYS * 86400, False)
    if start_stamp >= end_stamp:
        raise GuardError(u'开始时间不能晚于或等于结束时间：%s ~ %s。没有写入任何记录，也没有发通知。'
                         % (_fmt_time(start_stamp), _fmt_time(end_stamp)))
    start_text, end_text = _fmt_time(start_stamp), _fmt_time(end_stamp)
    models = _config(CLI['config_file'] if CLI['config_file'] is not None else _input('config'))
    general = _values(_input('general_owner'))
    cmdb, backend, console = _backend('cmdb'), _backend('msg'), _console_url()
    if not cmdb:
        raise GuardError(u'缺少 CMDB 服务地址。需要 agent 配置文件 %s 里的平台主机，或环境变量 EASYOPS_CMDB_BACKEND_URL。'
                         % _text(AGENT_CONF_PATH))
    if not console:
        raise GuardError(u'拿不到平台访问地址，无法拼变更记录URL。需要 agent 配置文件 %s 里的平台主机，或环境变量 '
                         u'EASYOPS_CONSOLE_URL / EASYOPS_CMDB_FRONTEND_URL。' % _text(AGENT_CONF_PATH))
    LOGGER.debug(u'[main] 开始 动作=%s 时间=%s ~ %s 模型=%d python=%s', _text(action), start_text, end_text,
                 len(models), _text(sys.version.split()[0]))

    # 1) 查变更历史
    groups, stats = [], []
    for model in models:
        for attr in model['attr']:
            events = _fetch_events(cmdb, model['object_id'], attr['id'], start_text, end_text)
            unique = len(set([key for key in [_event_id(row) for row in events] if key]))
            stats.append(u'%s × %s（%s）：%d 条%s' % (
                model['object_id'], attr['id'], attr['name'], unique,
                u'' if unique == len(events) else u'（变更历史返回 %d 行，同一事件的多份记录已合并）' % len(events)))
            groups.append((model, attr, events))
    records = _build_records(groups, general)
    # 2) 定负责人
    users = _load_users(cmdb, records)
    owners, owner_labels = {}, {}
    for record in records:
        owners[record['event_id']], owner_labels[record['event_id']] = _pick_owner(record, users)
    # 3) 去掉已写入过的
    existing = _existing(cmdb, [record['event_id'] for record in records]) if records else set()
    new_records = [record for record in records
                   if record['event_id'] not in existing and owners[record['event_id']] is not None]
    missing = [record for record in records
               if record['event_id'] not in existing and owners[record['event_id']] is None]
    unresolved = sorted(set([name for record in missing for _label, names in record['levels'] for name in names]))

    # 4) 按负责人分组生成通知（预览也生成：报告里能看到会发出什么），执行时先核对通知方式，再写入，最后发送
    targets = {}
    for record in new_records:
        targets.setdefault(owners[record['event_id']]['name'], []).append(record)
    notices = [(user_name, len(targets[user_name])) + _notice(targets[user_name], console)
               for user_name in sorted(targets)]
    problems, notify_results, written, method, counted = [], [], 0, u'', u''
    if action == u'执行' and new_records:
        method = _method(backend, cmdb, _input('notify_method'))
        written, counted, note = _write(cmdb, new_records, owners, console)
        if note:
            problems.append(note)
        for user_name, count, subject, content in notices:
            try:
                passed, detail = _send(backend, method, user_name, subject, content)
            except ApiError as error:
                LOGGER.error(u'[main] 发送失败 负责人=%s：\n%s', _text(user_name), _text(traceback.format_exc()))
                passed, detail = False, u'%s。建议：%s' % (_exception_text(error), _failure_hint(error))
            if passed:
                continue
            notify_results.append((user_name, detail))
            problems.append(u'已写入，但负责人 %s 没收到通知（%s）。已写入的变更不会再次通知，请手动提醒。'
                            % (user_name, detail))
    if missing:
        problems.append(u'有 %d 条变更定不到负责人，没有写入也没有通知（%s）。'
                        u'请修正配置里的 owner 或「总负责人」后重跑，这几条会补上。%s'
                        % (len(missing), u'匹配不到的姓名：%s' % u'、'.join(unresolved) if unresolved else u'配置里没写任何负责人，也没选总负责人',
                           u'昵称重名的请改填用户名（见报告）。' if users[3] else u''))

    # 5) 汇总与报告
    if action == u'预览':
        prefix = u'结果=预览（未写入、未通知）'
    else:
        prefix = u'结果=成功' if not problems else u'结果=完成，但有 %d 个问题' % len(problems)
    summary = u'；'.join([
        prefix, u'时间=%s ~ %s' % (start_text, end_text),
        u'命中变更=%d' % len(records), u'已写入过=%d' % (len(records) - len(new_records) - len(missing)),
        u'待写入=%d' % len(new_records), u'本次写入=%d' % written,
        u'定不到负责人=%d' % len(missing),
        u'涉及负责人=%d 人' % len(set([owners[record['event_id']]['name'] for record in new_records]))])
    lines = [u'%s · %s' % (TOOL_NAME, summary)]
    lines.append(u'配置（%d 项、%d 个属性）：' % (len(models), len(groups)))
    lines.extend([u'  · %s' % item for item in stats])
    lines.append(u'负责人规则：属性负责人 → 模型负责人 → 总负责人，取第一个人（总负责人：%s）'
                 % (u'、'.join(general) or u'未填'))
    if users[3]:
        lines.append(u'昵称对应多个用户、没法确定是谁、没按它取的：%s'
                     % u'；'.join([u'%s（%s）' % (nickname, u'、'.join(names))
                                  for nickname, names in sorted(users[3].items())]))
    lines.append(u'逐条变更（状态 | 变更时间 | 模型 | 变更内容 | 负责人 | 实例URL | 变更记录URL）：')
    for record in records:
        if record['event_id'] in existing:
            mark = u'已写入过'
        elif owners[record['event_id']] is None:
            mark = u'定不到负责人'
        else:
            mark = u'新增' if action == u'执行' else u'待写入'
        lines.append(u'%s | %s | %s | %s | %s | %s | %s' % (
            mark, _fmt_time(record['change_time']), record['object_name'], u'、'.join(record['contents']),
            owner_labels[record['event_id']] or u'-',
            console + INSTANCE_URL_PATH % (record['object_id'], record['instance_id']),
            console + CHANGE_URL_PATH % record['event_id']))
    if action == u'执行' and new_records:
        lines.append(u'写入「%s」：应写 %d 条，接口返回 %s，回读到 %d 条' % (RECORD_MODEL, len(new_records), counted, written))
        lines.append(u'通知（方式 %s）：%d 人，成功 %d，失败 %d' % (
            method, len(notices), len(notices) - len(notify_results), len(notify_results)))
    elif notices:
        lines.append(u'将发出的通知（预览，未发送）：%d 人' % len(notices))
    sent = dict(notify_results)                 # 没发成的负责人 → 原因
    for user_name, count, subject, content in notices:
        state = (u'没发成——%s' % sent[user_name]) if user_name in sent else (u'已发送' if action == u'执行' else u'未发送')
        lines.append(u'  · 负责人 %s（%d 条）：%s' % (user_name, count, state))
        lines.append(u'    主题：%s' % subject)
        lines.append(u'\n'.join([u'    ' + item for item in content.split(u'\n')]))
    lines.extend([u'问题：%s' % item for item in problems])
    lines.append(u'变更记录模型：%s；变更记录列表：%s' % (RECORD_MODEL, console + LIST_URL_PATH % RECORD_MODEL))
    lines.append(u'CMDB：%s；通知服务：%s；执行身份：org=%s user=%s；运行环境：Python %s，%s；耗时：%.1f 秒' % (
        cmdb, backend or u'未使用', _org(), _user(), _text(sys.version.split()[0]), _text(platform.platform()),
        time.time() - started))
    report = u'\n'.join(lines)
    _emit([('summary', summary), ('report', report)])
    if problems:
        # 平台的执行详情主要展示脚本输出：有问题时把汇总和完整报告打一遍，默认日志级别就能看到
        LOGGER.error(u'[main] 有问题：%s\n%s', summary, report)
        return 1
    LOGGER.info(u'[main] 结束 %s', summary)
    return 0


def _print_help():
    print(_output_text((__doc__ or u'').lstrip()))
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
    except (GuardError, ApiError) as error:
        _init_logger()
        sys.exit(_abort(error))
    except Exception as error:
        _init_logger()
        LOGGER.exception(u'[main] 执行失败：%s', _exception_text(error))
        _emit([('summary', u'执行失败：%s。把 log_level 设为 DEBUG 重跑，可看到出错前的请求与响应。' % _exception_text(error))])
        sys.exit(2)
