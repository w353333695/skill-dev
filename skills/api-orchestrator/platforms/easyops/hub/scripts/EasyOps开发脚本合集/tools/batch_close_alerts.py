#!/usr/bin/env python
# -*- coding: utf-8 -*-
u"""EasyOps 工具：批量关闭告警。

功能：
    按三个条件筛出平台上「当前未恢复」的告警，预览清单，或把它们批量关闭（恢复）。
    走告警服务的业务接口（POST /api/v1/monitor_event/_recovered），与前端告警列表里点「关闭」是同一条链路：
    会走完整的恢复流程（状态清理、归档），不是直接删告警表的数据。

    条件（都可留空；留空 = 不限，告警来源除外）：
        alert_source  告警来源：告警的 source 字段，默认 system（平台默认来源「统一数据告警」）
        alert_model   告警模型：CMDB 模型，按模型的 objectId 精确匹配，不含子模型
        alert_metric  告警指标：指标 ID（告警的 metricName，如 system_cpu_total_norm_pct），不是显示名
        action        动作：预览（默认）或 执行
    「告警指标」不知道填什么时，先留空做一次预览：清单里每条告警都列出指标 ID 和显示名。

    预览：只查询，不关闭任何告警。清单列出全部命中的告警，不截断。
    执行：按本次查询结果关闭，然后回查确认这些告警已从当前告警里消失。

安全约束：
    · 关闭不可撤销。动作默认是预览；执行必须显式选择。
    · 执行必须至少指定「告警模型」或「告警指标」之一。只按来源筛选等于清空一类来源的全部当前告警，
      工具会拒绝，不会发出任何请求去关闭。
    · 执行时重新查询，不沿用上一次预览的清单；只提交查询返回的告警事件 ID（eventId，24 位）。
    · 告警服务对一批 ID 是整批生效或整批不生效。批量提交失败时工具改为逐条提交，把有问题的 ID 隔离出来，
      失败明细写在报告里。
    · 已转工单的告警查不出来，也不会被关闭（查询接口固定不含它们）。
    · 关闭时不发恢复通知（与前端「关闭」的默认一致），关闭原因记为「正常关闭」。
    · 单次最多处理 10000 条，超过直接中止，要求缩小范围。

与前端「当前告警」页的两处差异：
    ① 页面只显示未响应的告警；本工具按上面三个条件筛，不过滤响应状态，清单条数可能比页面上的多。
       预览清单里逐条列出响应状态，可在执行前核对。
    ② 查询不限制起始时间，挂起很久的告警也会列出。

入参的取值来源（平台执行时由平台注入同名变量；本地调试按后面的命令行写法）：
    alert_source / alert_model / alert_metric / action / log_level

输出：
    PutStr("summary", ...)  一行汇总（第一行就是结论）
    PutStr("report", ...)   预览或执行报告（完整文本）
    有告警没能关成、或因为参数 / 环境问题中止时，原因与完整报告同时写进标准错误日志
    （平台执行详情里的「脚本输出」），默认日志级别就能看到。

运行环境：EasyOps 沙箱（sandboxRun=true，内置 agent 执行，Python 2.7）/ 本地 Python 3。
依赖：只用标准库（yaml 可选，用来读 agent 配置；没有时按文本解析）。

接口调用：
    直连告警服务（alert_service，默认端口 8131），内部 API，请求头 org / user / Host，不需要登录 Cookie；
    不访问前端网关。地址取 agent 配置文件 conf.yaml 里的平台主机，读不到时取 EASYOPS_ALERT_SERVICE_BACKEND_URL；
    组织号取同一配置文件的 base.client_id，读不到时取 EASYOPS_ORG，都没有就报错，不会去连 127.0.0.1。

命令行（本地调试用；平台执行时不经过这里）：
    python batch_close_alerts.py [选项] [名称=值 ...]

    选项：
      -h, --help                 显示本说明并退出
      --version                  显示版本号并退出
      --alert-source 值          告警来源，多个用逗号或换行分隔（默认 system）
      --alert-model 值           告警模型：CMDB_MODEL@EASYOPS 的实例 ID 或模型 objectId（默认空 = 不限）
      --alert-metric 值          告警指标 ID，多个用逗号或换行分隔（默认空 = 不限）
      --action 预览|执行         动作（默认 预览）
      --log-level ERROR|WARN|INFO|DEBUG
                                 日志级别，输出到标准错误（默认 ERROR）；DEBUG 打印每次请求的目标地址、
                                 请求体和完整响应体
      --base-url 地址            指定告警服务地址，如 http://10.0.0.1:8131（默认空 = 按上面的规则解析）；
                                 仅本地调试用，不影响平台内的解析顺序
      --dry-run                  配合「执行」：照常查询并打印将要提交的关闭请求，但不发送任何关闭请求
    也支持不带横线的写法：alert_source=system alert_model=HOST action=预览

退出码：
    0  完成。预览：未关闭任何告警；执行：已提交并回查确认全部关闭（--dry-run 返回 0，但没有关闭任何告警；
       执行时命中 0 条也返回 0）
    1  执行动作提交后，有告警提交失败或回查时仍显示为未恢复——看报告里的明细
    2  没有发出任何关闭请求就结束：参数或环境错误、查询失败、被安全约束拒绝

示例：
    # 1) 看 HOST 模型上 CPU 使用率指标的当前告警（不关闭）
    python batch_close_alerts.py --alert-model HOST --alert-metric system_cpu_total_norm_pct

    # 2) 先看某模型下全部指标有哪些告警，从清单里抄指标 ID
    EASYOPS_ORG=1888 EASYOPS_USER=easyops EASYOPS_ALERT_SERVICE_BACKEND_URL=http://10.0.0.1:8131 \\
        python batch_close_alerts.py alert_model=ORACLE@ONEMODEL action=预览

    # 3) 确认清单无误后执行关闭，并打开调试日志
    python batch_close_alerts.py --alert-model HOST --alert-metric system_cpu_total_norm_pct \\
        --action 执行 --log-level DEBUG

    # 4) 只试不关：看执行时会提交哪些关闭请求
    python batch_close_alerts.py --alert-model HOST --action 执行 --dry-run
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
except ImportError:                 # agent 自带 yaml；没有时按文本解析配置
    yaml = None

IS_PY2 = sys.version_info[0] == 2
if IS_PY2:
    import httplib as _http_client
    import urllib
else:
    import http.client as _http_client
    import urllib.parse as _url_parse

TOOL_NAME = u'批量关闭告警'
TOOL_VERSION = '1.0.1'
SEARCH_PATH = '/api/v1/monitor_event/not_recover/_search'      # 查询当前（未恢复）告警
RECOVER_PATH = '/api/v1/monitor_event/_recovered'              # 手动关闭（恢复）告警
MODEL_OBJECT_ID = 'CMDB_MODEL@EASYOPS'
ALERT_SERVICE_PORT = 8131
CMDB_PORT = 8079
DEFAULT_SOURCE = 'system'
HOST_HEADER = 'admin.easyops.local'

PAGE_SIZE = 200                     # 查询接口每页条数（实测 1 与 200 均可用）
MAX_EVENTS = 10000                  # 单次最多处理的告警数，超过直接中止
MAX_PAGES = 1000
RECOVER_BATCH = 50                  # 每次关闭请求提交的 eventId 数
RECOVER_BLOCK_NOTIFY = True         # 关闭时不发恢复通知（与前端「关闭」默认一致）
RECOVER_REASON = 'normal'           # 关闭原因：正常关闭
VERIFY_TIMEOUT = 30                 # 关闭后回查的最长等待秒数（关闭是异步生效的）
VERIFY_INTERVAL = 3                 # 回查间隔秒数
VERIFY_CHUNK = 500                  # 回查时每个 $in 条件的 ID 数
HTTP_TIMEOUT = 30                   # 单次请求超时秒数
PREFLIGHT_TIMEOUT = 10              # 读取前的连通性检查：短超时、不重试、不轮询

EVENT_ID_RE = re.compile(r'^[0-9a-f]{24}$')
# 只取报告要用的字段；不要用 ["*"]，那会带回告警对象整份 CMDB 快照，单条数十 KB
SEARCH_FIELDS = ['eventId', 'alertId', 'batchId', 'source', 'objectId', 'instanceId', 'target',
                 'metricName', 'metricDisplayName', 'level', 'status', 'operatingStatus', 'isGroup',
                 'isRecover', 'type', 'startTime', 'time', 'alertCount', 'originContent', 'ruleId',
                 'responder', 'responderShowName']
# 级别与通知状态的中文名取自平台常量（alert_channel_go internal/event/constant）
LEVEL_NAMES = {'emergency': u'紧急', 'critical': u'严重', 'warning': u'警告',
               'info': u'通知', 'message': u'消息'}
STATUS_NAMES = {'unsent': u'未通知', 'sent': u'已通知', 'group': u'分组', 'suppress': u'抑制',
                'block': u'屏蔽', 'converged': u'收敛', 'inhibition': u'抑制'}

AGENT_CONF_PATH = (r'C:\easyOps\agent\conf\conf.yaml' if platform.system().lower() == 'windows'
                   else '/usr/local/easyops/agent/conf/conf.yaml')   # 平台主机与组织号优先从这里取
AGENT_CONFIG_CACHE = None
CLI = {'dry_run': False, 'base_url': ''}


class GuardError(Exception):
    """安全约束或参数错误：没有发出任何关闭请求。消息直接给使用者看。"""

    def __init__(self, message):
        Exception.__init__(self, message)
        self.message = message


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
    return str(value)


def _output_text(value):
    """输出用文本：PutStr 在 py2 agent 里要求 utf-8 bytes，不能留给它做 ascii 隐式编码。"""
    text = _text(value)
    if IS_PY2 and isinstance(text, unicode):
        return text.encode('utf-8')
    return text


def _exception_text(error):
    return _text(getattr(error, 'message', None) or error)


def _json_bytes(value):
    text = json.dumps(value, ensure_ascii=False)
    if IS_PY2 and isinstance(text, unicode):
        return text.encode('utf-8')
    if not IS_PY2:
        return text.encode('utf-8')
    return text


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
            item = item.get('instanceId') or item.get('objectId') or item.get('id') or item.get('value')
        text = _text(item).strip().strip(u'"\'')
        if text and text not in result:
            result.append(text)
    return result


class _Utf8Stream(object):
    """把日志流包一层：写入前统一成 utf-8，避免 py2 往 ascii 流写中文时报编码错误。"""

    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        self._stream.write(_output_text(text))

    def flush(self):
        self._stream.flush()


LOGGER = logging.getLogger('batch_close_alerts')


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
        if key in ('dry-run', 'dry_run'):
            CLI['dry_run'] = True
        elif key == 'base-url':
            CLI['base_url'] = val


def _unknown_flags():
    """命令行里没被识别的选项名（用来给使用者提示拼写错误）；平台执行时没有命令行参数。"""
    known = set(['h', 'help', 'version', 'dry-run', 'dry_run', 'base-url', 'log-level'])
    for name in ('alert_source', 'alert_model', 'alert_metric', 'action', 'log_level'):
        known.add(name)
        known.add(name.replace('_', '-'))
    return [key for key, _val in _argv_pairs() if key not in known]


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
            u'无法确定组织（org），没有发出任何请求。需要 agent 配置文件 %s 里的 base.client_id，'
            u'或环境变量 EASYOPS_ORG。请确认 agent 已安装且配置文件可读（本地调试请设置 EASYOPS_ORG）。'
            % _text(AGENT_CONF_PATH))
    return _text(value)


def _user():
    value = globals().get('EASYOPS_USER') or os.environ.get('EASYOPS_USER') or 'easyops'
    return _text(value)


def _headers():
    headers = {'Content-Type': 'application/json', 'Host': HOST_HEADER, 'org': _org(), 'user': _user()}
    if IS_PY2:
        return dict([(_text(key).encode('utf-8'), _text(value).encode('utf-8')) for key, value in headers.items()])
    return headers


def _alert_backend():
    """告警服务地址：命令行 --base-url > agent 配置的主机 + 8131 > EASYOPS_ALERT_SERVICE_BACKEND_URL / _HOST。"""
    if CLI['base_url']:
        return _text(CLI['base_url']).rstrip('/')
    agent_host, _agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s:%s' % (_host(agent_host), ALERT_SERVICE_PORT)
    value = (globals().get('EASYOPS_ALERT_SERVICE_BACKEND_URL') or
             os.environ.get('EASYOPS_ALERT_SERVICE_BACKEND_URL') or '')
    if value:
        return _text(value).rstrip('/')
    value = globals().get('EASYOPS_ALERT_SERVICE_HOST') or os.environ.get('EASYOPS_ALERT_SERVICE_HOST')
    if value:
        return 'http://%s:%s' % (_host(value), _port(value, ALERT_SERVICE_PORT))
    raise GuardError(
        u'缺少告警服务地址，没有发出任何请求。需要 agent 配置文件 %s 里的平台主机，'
        u'或环境变量 EASYOPS_ALERT_SERVICE_BACKEND_URL（如 http://<平台IP>:%d）。'
        % (_text(AGENT_CONF_PATH), ALERT_SERVICE_PORT))


def _cmdb_backend():
    """CMDB 服务地址：agent 配置的主机 + 8079，其次注入的 EASYOPS_CMDB_BACKEND_URL / EASYOPS_CMDB_HOST。"""
    agent_host, _agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s:%s' % (_host(agent_host), CMDB_PORT)
    value = (globals().get('EASYOPS_CMDB_BACKEND_URL') or os.environ.get('EASYOPS_CMDB_BACKEND_URL') or
             globals().get('EASYOPS_CMDB_HOST') or os.environ.get('EASYOPS_CMDB_HOST') or '')
    if value:
        return _text(value).rstrip('/')
    value = globals().get('EASYOPS_CMDB_SERVICE_HOST') or os.environ.get('EASYOPS_CMDB_SERVICE_HOST')
    if value:
        return 'http://%s:%s' % (_host(value), _port(value, CMDB_PORT))
    return u''


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def _http(method, base_url, path, body=None, timeout=HTTP_TIMEOUT, allow_non_json=False):
    """调内部 API。成功返回解析后的响应（dict）；失败抛 ApiError（消息含方法、地址、路径与平台错误原文）。

    检查 HTTP 状态与业务 code（code 不为 0 即失败）。allow_non_json=True 时允许成功响应不是 JSON 对象
    （关闭接口成功时返回空对象，形态未实测）。
    """
    text_base = _text(base_url or '')
    if not re.match(r'^https?://', text_base):
        raise GuardError(u'内部 API 缺少有效的服务地址：%s' % (text_base or u'<空>'))
    if path.startswith('/next/'):
        raise GuardError(u'内部 API 禁止使用前端网关路径：%s（工具与脚本只能直连后端组件）' % _text(path))
    scheme = 'https' if text_base.lower().startswith('https://') else 'http'
    host = _host(text_base)
    port = _port(text_base, 443 if scheme == 'https' else 80)
    headers = _headers()
    payload = _json_bytes(body) if body is not None else None
    LOGGER.debug(u'[_http] -> %s %s:%s%s 超时=%ss 请求体=%s', _text(method), _text(host), port, _text(path),
                 timeout, _text(payload))
    connection = _http_client.HTTPSConnection if scheme == 'https' else _http_client.HTTPConnection
    if scheme == 'https' and ssl is not None:
        try:
            conn = connection(host, port, timeout=timeout, context=ssl._create_unverified_context())
        except TypeError:
            conn = connection(host, port, timeout=timeout)      # py2.7 的 HTTPSConnection 可能没有 context 参数
    else:
        conn = connection(host, port, timeout=timeout)
    begun = time.time()
    try:
        conn.request(method, path, payload, headers)
        response = conn.getresponse()
        raw = response.read()
        status = response.status
    except Exception as error:
        LOGGER.debug(u'[_http] 连接阶段异常原文：\n%s', _text(traceback.format_exc()))
        raise ApiError(u'%s %s:%s%s 连接或读取失败：%s' % (_text(method), _text(host), port, _text(path),
                                                          _exception_text(error)))
    finally:
        conn.close()
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else _text(raw)
    elapsed = time.time() - begun
    LOGGER.debug(u'[_http] <- HTTP %s，%d 字节，%.2fs，响应体=%s', status, len(raw), elapsed, text)
    try:
        data = json.loads(text)
    except Exception:
        data = None
    detail = _text(data.get('error') or data.get('message') or data.get('codeExplain') or u'') \
        if isinstance(data, dict) else text[:500]
    where = u'%s %s:%s%s' % (_text(method), _text(host), port, _text(path))
    if status >= 400:
        raise ApiError(u'HTTP %s %s：%s' % (status, where, detail or text[:500] or u'<空响应>'), status, detail)
    if isinstance(data, dict) and data.get('code') not in (None, 0, '0'):
        raise ApiError(u'平台返回错误 code=%s（%s）：%s' % (_text(data.get('code')), where, detail), status, detail)
    if not isinstance(data, dict) and not allow_non_json:
        raise ApiError(u'响应不是 JSON 对象（%s）：%s' % (where, text[:500] or u'<空响应>'), status, detail)
    return data if isinstance(data, dict) else {}


def _failure_hint(error):
    """按失败形态给出对路的排查方向。"""
    text = _exception_text(error)
    status = getattr(error, 'status', None)
    detail = _text(getattr(error, 'detail', u''))
    looked = text + u' ' + detail
    if u'连接或读取失败' in text:
        if u'timed out' in text or u'timeout' in text.lower():
            return u'请求超时：告警服务在运行但没有在时限内返回。可稍后重试；数据量大的环境可调大执行超时。'
        return (u'请求没有发到告警服务：本环境的告警服务地址或端口与脚本用的不同，或服务不可达。'
                u'脚本用的地址 = agent 配置文件 %s 里的平台主机 + 端口 %d（读不到配置时取 '
                u'EASYOPS_ALERT_SERVICE_BACKEND_URL）。多节点或端口不同的环境，请设置该变量后重试。'
                % (_text(AGENT_CONF_PATH), ALERT_SERVICE_PORT))
    if u'OrgUser not found' in looked or status in (401, 403):
        return (u'平台拒绝了请求：组织（org）或用户（user）请求头不对，或当前账号没有权限。'
                u'org 取 agent 配置文件的 base.client_id，读不到时取 EASYOPS_ORG；请核对后重试，或换有权限的执行用户。')
    if status == 404:
        return (u'接口返回 404：当前平台版本的告警服务没有这个接口路径，或告警服务地址指向了别的服务。'
                u'请核对地址与端口（默认 %d）。' % ALERT_SERVICE_PORT)
    if status == 400:
        return u'请求参数不被接受（%s）。请确认平台版本，并把 log_level 设为 DEBUG 重跑查看请求体。' % (detail or u'无说明')
    if status in (500, 502, 503):
        return (u'告警服务内部错误（%s）。常见于组织（org）与目标环境不一致；请核对后重试，'
                u'仍失败时把 log_level 设为 DEBUG 重跑并携日志联系平台运维。' % (detail or u'无说明'))
    return u'请看上面的错误原文；把 log_level 设为 DEBUG 重跑，可看到每次请求的目标地址、请求体和完整响应。'


# ---------------------------------------------------------------------------
# 告警服务接口
# ---------------------------------------------------------------------------
def _preflight(backend):
    """读取前的只读检查：一次 page_size=1 的当前告警查询，短超时、不重试、不轮询。失败即停，不带着错误配置往下走。"""
    body = {'page': 1, 'page_size': 1, 'st': '0', 'et': '', 'hasOrder': False, 'displayNameEnabled': False,
            'withCurrentStepUsers': False, 'fields': ['eventId'], 'query': {}}
    try:
        _http('POST', backend, SEARCH_PATH, body, timeout=PREFLIGHT_TIMEOUT)
    except ApiError as error:
        LOGGER.exception(u'[_preflight] 告警服务只读检查失败：%s', _exception_text(error))
        raise GuardError(u'无法连接告警服务或鉴权失败，没有查询也没有关闭任何告警。\n原因：%s\n建议：%s'
                         % (_exception_text(error), _failure_hint(error)))


def _search_page(backend, query, page, display):
    # sort 取 startTime 升序（实测可用）：翻页期间新产生的告警排在末尾，不会把还没读到的行往前挤。
    body = {'page': page, 'page_size': PAGE_SIZE, 'st': '0', 'et': '', 'hasOrder': False, 'sort': 'startTime',
            'displayNameEnabled': bool(display), 'withCurrentStepUsers': False,
            'fields': list(SEARCH_FIELDS), 'query': query}
    return _http('POST', backend, SEARCH_PATH, body)


def _page(data):
    """从一页响应取 (行列表, 总数)。响应形态 {code, data:{page, page_size, total, list[]}}。"""
    payload = data.get('data') if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        raise ApiError(u'查询接口返回的结构里没有 data 对象：%s' % _text(json.dumps(data, ensure_ascii=False))[:500])
    rows = payload.get('list')
    if not isinstance(rows, list):
        rows = []
    total = _int(payload.get('total'), len(rows))
    return [row for row in rows if isinstance(row, dict)], total


def _search_active(backend, query, limit=MAX_EVENTS):
    """翻页取出全部匹配的未恢复告警。返回 (行列表, 总数, 是否带指标显示名)。

    st 固定传 "0"（不限制起始时间），否则挂起很久的告警会漏。
    指标显示名依赖采集服务：带显示名的查询遇到服务端错误时降级为不带显示名重试一次。
    """
    display = True
    try:
        data = _search_page(backend, query, 1, True)
    except ApiError as error:
        if getattr(error, 'status', None) not in (500, 502, 503):
            raise
        LOGGER.warning(u'[_search_active] 带指标显示名的查询失败，改为不带显示名重试：%s', _exception_text(error))
        display = False
        data = _search_page(backend, query, 1, False)
    rows, total = _page(data)
    everything = []
    seen = set()
    LOGGER.debug(u'[_search_active] 第 1 页：%d 行，总数 %s，显示名=%s', len(rows), total, display)
    page = 1
    while True:
        for row in rows:                      # 翻页期间若有告警恢复，同一行可能在两页里都出现，按 eventId 去重
            event_id = _event_id(row)
            if event_id not in seen:
                seen.add(event_id)
                everything.append(row)
        if not rows or len(everything) >= total or page >= MAX_PAGES or len(everything) >= limit:
            break
        page += 1
        data = _search_page(backend, query, page, display)
        rows, total = _page(data)
        LOGGER.debug(u'[_search_active] 第 %d 页：%d 行，累计 %d', page, len(rows), len(everything))
    return everything, total, display


def _post_recover(backend, ids):
    """提交一批关闭请求。ids 是 eventId 列表；服务端对一批 ID 要么全部生效、要么全部不生效。"""
    body = {'blockNoitfy': RECOVER_BLOCK_NOTIFY, 'ids': list(ids), 'reason': RECOVER_REASON}
    return _http('POST', backend, RECOVER_PATH, body, allow_non_json=True)


def _recover(backend, ids):
    """分批关闭。返回 (已受理的 eventId 列表, 失败明细 [{eventId, error}])。

    一批失败后改为逐条提交：把有问题的 ID 隔离出来，其余照常关闭。
    """
    accepted = []
    failed = []
    batches = [ids[index:index + RECOVER_BATCH] for index in range(0, len(ids), RECOVER_BATCH)] or []
    for batch in batches:
        LOGGER.debug(u'[_recover] 提交关闭 %d 条：%s', len(batch), _text(batch))
        try:
            _post_recover(backend, batch)
            accepted.extend(batch)
            continue
        except ApiError as error:
            first_error = error
            LOGGER.exception(u'[_recover] 批量关闭失败（%d 条），改为逐条提交：%s', len(batch), _exception_text(error))
        if len(batch) == 1:
            failed.append({'eventId': batch[0], 'error': _exception_text(first_error)})
            continue
        for event_id in batch:
            try:
                _post_recover(backend, [event_id])
                accepted.append(event_id)
            except ApiError as error:
                LOGGER.exception(u'[_recover] 单条关闭失败 eventId=%s：%s', _text(event_id), _exception_text(error))
                failed.append({'eventId': event_id, 'error': _exception_text(error)})
    return accepted, failed


def _verify_closed(backend, ids, timeout=None, interval=None):
    """回查：关闭是异步生效的，隔 interval 秒按 eventId 查一次，最多等 timeout 秒。返回仍显示为未恢复的 eventId 列表。"""
    timeout = VERIFY_TIMEOUT if timeout is None else timeout
    interval = VERIFY_INTERVAL if interval is None else interval
    remaining = sorted(set(ids))
    if not remaining:
        return []
    deadline = time.time() + timeout
    attempts = 0
    while True:
        attempts += 1
        found = []
        for index in range(0, len(remaining), VERIFY_CHUNK):
            chunk = remaining[index:index + VERIFY_CHUNK]
            rows, _total, _display = _search_active(backend, {'eventId': {'$in': chunk}}, limit=MAX_EVENTS)
            found.extend([_event_id(row) for row in rows])
        remaining = sorted(set(found))
        LOGGER.debug(u'[_verify_closed] 第 %d 次回查：%d 条已提交的告警仍显示为未恢复', attempts, len(remaining))
        if not remaining or time.time() >= deadline:
            return remaining
        time.sleep(max(0, min(interval, deadline - time.time())))


# ---------------------------------------------------------------------------
# 入参解析与校验
# ---------------------------------------------------------------------------
def _event_id(row):
    value = _text(row.get('eventId') or row.get('_id')).strip()
    return value.lower() if EVENT_ID_RE.match(value) else value


def _action():
    action = _text(_input('action', u'预览')).strip() or u'预览'
    if action not in (u'预览', u'执行'):
        raise GuardError(u'「动作」只支持 预览 或 执行，当前：%s。没有发出任何关闭请求。' % action)
    return action


def _resolve_model(raw, cmdb_backend):
    """把「告警模型」入参解析成 (模型 objectId, 模型名)。入参是 CMDB_MODEL@EASYOPS 的实例 ID 或模型 objectId。"""
    for value in _values(raw):
        if '@' in value:                        # 模型 objectId 直接用（CMDB 实例 ID 是 13 位，不含 @）
            yield value, value
            continue
        if not cmdb_backend:
            raise GuardError(u'无法解析「告警模型」%s：读不到 CMDB 服务地址（agent 配置文件或 EASYOPS_CMDB_BACKEND_URL）。'
                             % value)
        body = {'page': 1, 'page_size': 10, 'fields': ['instanceId', 'objectId', 'objectName'],
                'query': {'$or': [{'instanceId': {'$eq': value}}, {'objectId': {'$eq': value}}]},
                'ignore_missing_field_error': True}
        try:
            data = _http('POST', cmdb_backend, '/v3/object/%s/instance/_search' % MODEL_OBJECT_ID, body)
        except ApiError as error:
            LOGGER.exception(u'[_resolve_model] 查询 CMDB 模型实例失败：%s', _exception_text(error))
            raise GuardError(u'解析「告警模型」%s 时 CMDB 查询失败，没有发出任何关闭请求。\n原因：%s\n建议：%s'
                             % (value, _exception_text(error), _failure_hint(error)))
        payload = data.get('data') if isinstance(data, dict) else None
        rows = payload.get('list') if isinstance(payload, dict) else None
        rows = [row for row in (rows or []) if isinstance(row, dict)]
        object_ids = sorted(set([_text(row.get('objectId')) for row in rows if row.get('objectId')]))
        if len(object_ids) != 1:
            raise GuardError(u'「告警模型」%s 无法对应到唯一的 CMDB 模型（匹配到 %d 个）。'
                             u'请在入参里从 CMDB 模型实例中选择，或填模型的 objectId。没有发出任何关闭请求。'
                             % (value, len(object_ids)))
        names = [_text(row.get('objectName')) for row in rows if row.get('objectName')]
        yield object_ids[0], (names[0] if names else object_ids[0])


def _build_query(sources, object_ids, metrics):
    query = {}
    if sources:
        query['source'] = sources[0] if len(sources) == 1 else {'$in': sources}
    if object_ids:
        query['objectId'] = object_ids[0] if len(object_ids) == 1 else {'$in': object_ids}
    if metrics:
        query['metricName'] = metrics[0] if len(metrics) == 1 else {'$in': metrics}
    return query


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
def _name(mapping, value):
    text = _text(value)
    return mapping.get(text, text) if text else u'-'


def _respond_state(value):
    text = _text(value)
    if text in ('', 'None', 'null'):
        return u'未响应'
    return {u'responded': u'已响应'}.get(text, text)


def _label_model(model):
    return u'%s(%s)' % (model[1], model[0]) if model[1] != model[0] else model[0]


def _describe(value, empty, formatter):
    return u'、'.join([formatter(item) for item in value]) if value else empty


def _count_by(rows, key):
    """按字段计数并从多到少排列，返回 [(值, 次数)]。"""
    counts = {}
    for row in rows:
        value = key(row)
        counts[value] = counts.get(value, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def _header(title, backend, sources, models, metrics, rows, total, display):
    """报告开头：第一行是结论，然后是筛选条件、告警服务与运行环境、查询口径、命中数与分布。"""
    lines = [title]
    lines.append(u'筛选条件：告警来源=%s；告警模型=%s；告警指标=%s' % (
        _describe(sources, u'<空>', _text),
        _describe(models, u'不限', _label_model),
        _describe(metrics, u'不限', _text)))
    lines.append(u'告警服务：%s；执行身份：org=%s user=%s；运行环境：Python %s，%s' % (
        _text(backend), _text(_org()), _user(), _text(sys.version.split()[0]), _text(platform.platform())))
    lines.append(u'查询口径：只含未恢复的告警；不含已转工单的告警；不按响应状态过滤'
                 u'（前端「当前告警」页只显示未响应的）；不限制起始时间')
    if not display:
        lines.append(u'指标显示名：未取到（查询指标定义的服务不可用），清单里只有指标 ID')
    lines.append(u'命中：%s 条' % (total if total is not None else len(rows)))
    if rows:
        lines.append(u'模型分布：%s' % _describe(
            [(value, count) for value, count in _count_by(rows, lambda row: _text(row.get('objectId')))],
            u'-', lambda item: u'%s×%d' % (item[0] or u'-', item[1])))
        lines.append(u'指标分布：%s' % _describe(
            _count_by(rows, lambda row: (u'%s（%s）' % (_text(row.get('metricName')) or u'-',
                                                        _text(row.get('metricDisplayName')) or u'无显示名'))),
            u'-', lambda item: u'%s×%d' % (item[0], item[1])))
        lines.append(u'来源分布：%s' % _describe(
            _count_by(rows, lambda row: _text(row.get('source')) or u'-'), u'-',
            lambda item: u'%s×%d' % (item[0], item[1])))
    return lines


def _alert_lines(index, row):
    """清单里一条告警的文本行。"""
    metric = _text(row.get('metricName')) or u'-'
    display = _text(row.get('metricDisplayName'))
    lines = [
        u'  [%d] 级别=%s 模型=%s 对象=%s 指标=%s' % (
            index, _name(LEVEL_NAMES, row.get('level')), _text(row.get('objectId')) or u'-',
            _text(row.get('target')) or u'-', metric + (u'（%s）' % display if display else u'')),
        u'      来源=%s 状态=%s 响应状态=%s 告警次数=%s' % (
            _text(row.get('source')) or u'-', _name(STATUS_NAMES, row.get('status')),
            _respond_state(row.get('operatingStatus')), _int(row.get('alertCount'), 0)),
        u'      首次告警=%s 最后告警=%s' % (_format_time(row.get('startTime')), _format_time(row.get('time'))),
        u'      内容=%s' % (_text(row.get('originContent')) or u'-'),
        u'      eventId=%s' % _event_id(row),
    ]
    return lines


def _preview_report(backend, sources, models, metrics, rows, total, display, skipped):
    lines = _header(u'%s · 预览（未关闭任何告警）' % TOOL_NAME, backend, sources, models, metrics, rows, total,
                    display)
    if rows:
        lines.append(u'告警清单（全部 %d 条）：' % len(rows))
        index = 0
        for row in rows:
            index += 1
            lines.extend(_alert_lines(index, row))
    else:
        lines.append(u'没有符合条件的未恢复告警。')
    if skipped:
        lines.append(u'')
        lines.append(u'以下 %d 条的 eventId 不是 24 位十六进制，不会进入关闭范围：' % len(skipped))
        for item in skipped:
            lines.append(u'  - %s（%s）' % (_text(item.get('raw')), _text(item.get('objectId'))))
    lines.append(u'')
    lines.append(u'提示：预览不关闭任何告警。确认清单无误后把「动作」改为「执行」；关闭不可撤销。')
    return u'\n'.join(lines)


def _verdict(rows, submitted_count, accepted, failed, remaining):
    """执行结果的一句话结论，写在报告与汇总的第一行。"""
    if not rows:
        return u'没有符合条件的未恢复告警，未提交关闭'
    if not submitted_count:
        return u'没有可提交的告警（eventId 都不是 24 位十六进制），未关闭任何告警'
    if not accepted:
        return u'没有关闭任何告警：提交全部失败（%d 条），见明细' % len(failed)
    if failed or remaining:
        return u'部分告警未能确认关闭（提交失败 %d 条，仍未恢复 %d 条），见明细' % (len(failed), len(remaining))
    return u'全部已关闭（%d 条）' % len(accepted)


def _execute_report(backend, sources, models, metrics, rows, total, display, dry_run, skipped, batches,
                    accepted, failed, remaining):
    accepted_set = set(accepted)
    failed_map = dict([(_text(item['eventId']), _text(item['error'])) for item in failed])
    remaining_set = set(remaining)
    submitted_count = sum([len(batch) for batch in batches])
    if dry_run:
        title = u'%s · 执行（试运行：不发送关闭请求）' % TOOL_NAME
    else:
        title = u'%s · 执行——%s' % (TOOL_NAME, _verdict(rows, submitted_count, accepted, failed, remaining))
    lines = _header(title, backend, sources, models, metrics, rows, total, display)
    if dry_run:
        lines.append(u'试运行：没有发送关闭请求。执行时将分 %d 批提交，每批请求体如下：' % len(batches))
        for batch in batches:
            lines.append(u'  POST %s {blockNoitfy: %s, reason: %s, ids: [%s]}' % (
                RECOVER_PATH, _text(RECOVER_BLOCK_NOTIFY).lower(), RECOVER_REASON, _text(u', '.join(batch))))
    else:
        lines.append(u'提交关闭：%d 条已受理，%d 条失败' % (len(accepted), len(failed)))
        lines.append(u'回查（最多 %d 秒）：已确认关闭 %d 条，仍显示为未恢复 %d 条' % (
            VERIFY_TIMEOUT, len(accepted_set - remaining_set), len(remaining)))
        lines.append(u'')
        lines.append(u'告警清单（本次查询命中 %d 条）：' % len(rows))
        index = 0
        for row in rows:
            index += 1
            event_id = _event_id(row)
            if event_id in failed_map:
                state = u'提交失败'
            elif event_id in remaining_set:
                state = u'已提交，仍未恢复'
            elif event_id in accepted_set:
                state = u'已关闭'
            else:
                state = u'未提交'
            lines.extend(_alert_lines(index, row))
            lines.append(u'      关闭结果：%s' % state)
        if failed:
            lines.append(u'')
            lines.append(u'提交失败明细（%d 条）：' % len(failed))
            for item in failed:
                lines.append(u'  - eventId=%s：%s' % (_text(item['eventId']), _text(item['error'])))
            lines.append(u'  处理建议：报告里的错误原文说明了原因。常见的「invalid id」「can not find event」表示这条告警已不在'
                         u'可关闭的范围（已恢复或不是告警事件 ID），刷新当前告警页核对后可忽略；其余情况按原文排查后重跑。')
        if remaining:
            lines.append(u'')
            lines.append(u'仍未恢复明细（%d 条，已提交关闭但回查时还在当前告警里）：' % len(remaining))
            for event_id in remaining:
                lines.append(u'  - eventId=%s' % _text(event_id))
            lines.append(u'  处理建议：关闭是异步生效的，稍等片刻在前端「当前告警」页刷新核对；若一直还在，'
                         u'说明告警服务的恢复处理没有完成，把 log_level 设为 DEBUG 重跑并携日志联系平台运维。不要重复提交当作重试。')
    if skipped:
        lines.append(u'')
        lines.append(u'以下 %d 条的 eventId 不是 24 位十六进制，没有提交：' % len(skipped))
        for item in skipped:
            lines.append(u'  - %s（%s）' % (_text(item.get('raw')), _text(item.get('objectId'))))
    return u'\n'.join(lines)


def _summary(action, sources, models, metrics, total, accepted=None, failed=None, remaining=None, dry_run=False):
    base = u'动作=%s%s；告警来源=%s；告警模型=%s；告警指标=%s；命中=%s' % (
        action, u'（试运行）' if dry_run else u'', _describe(sources, u'<空>', _text),
        _describe(models, u'不限', _label_model), _describe(metrics, u'不限', _text), total)
    if action == u'预览' or accepted is None:
        return base + u'；未关闭'
    tail = u'；已提交=%d；提交失败=%d；回查确认已关闭=%d；仍未恢复=%d' % (
        len(accepted), len(failed), len(set(accepted) - set(remaining)), len(remaining))
    if failed or remaining:
        return u'结果=部分告警未能确认关闭（提交失败=%d，仍未恢复=%d）；%s%s' % (len(failed), len(remaining), base, tail)
    return base + tail


def _emit(outputs):
    for key, value in outputs:
        text = _output_text(value)
        LOGGER.debug(u'[输出] %s：\n%s', _text(key), _text(value))
        try:
            PutStr(key, text)  # noqa: F821（平台注入；本地运行时没有这个函数）
        except NameError:
            print(text)
            sys.stdout.flush()


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main():
    """入口：解析入参 → 只读检查 → 查询 → 预览报告，或 关闭 → 回查 → 执行报告。返回退出码。"""
    started = time.time()
    _read_cli_flags()
    level = _init_logger()
    unknown = _unknown_flags()
    if unknown:
        raise GuardError(u'无法识别的命令行选项：%s。用 -h 或 --help 查看用法。' % _text(u'、'.join(unknown)))
    action = _action()
    sources = _values(_input('alert_source') or DEFAULT_SOURCE) or [DEFAULT_SOURCE]
    metrics = _values(_input('alert_metric'))
    dry_run = CLI['dry_run']
    LOGGER.debug(u'[main] 开始 动作=%s 试运行=%s 来源=%s 指标=%s 日志级别=%s python=%s', action, dry_run,
                 _text(sources), _text(metrics), _text(level), _text(sys.version.split()[0]))
    if action == u'执行' and not _values(_input('alert_model')) and not metrics:
        raise GuardError(
            u'「执行」要求至少填写「告警模型」或「告警指标」之一，没有发出任何关闭请求。'
            u'只按告警来源筛选（当前：%s）等于关闭这一类来源的全部当前告警，工具不做这样的事。'
            u'请缩小范围；只想看有哪些告警请把「动作」设为「预览」。' % _text(u'、'.join(sources)))

    backend = _alert_backend()
    _preflight(backend)
    models = list(_resolve_model(_input('alert_model'), _cmdb_backend()))
    query = _build_query(sources, [model[0] for model in models], metrics)
    LOGGER.debug(u'[main] 查询条件=%s', _text(json.dumps(query, ensure_ascii=False)))
    rows, total, display = _search_active(backend, query)
    if total > MAX_EVENTS:
        raise GuardError(
            u'符合条件的未恢复告警有 %d 条，超过单次上限 %d 条，已中止，没有发出任何关闭请求。'
            u'请加上「告警模型」或「告警指标」缩小范围后重跑。' % (total, MAX_EVENTS))
    LOGGER.info(u'[main] 命中 %d 条（总数 %s，显示名=%s）', len(rows), total, display)

    skipped = []
    closable = []
    for row in rows:
        event_id = _event_id(row)
        if EVENT_ID_RE.match(event_id):
            if event_id not in closable:
                closable.append(event_id)
        else:
            skipped.append({'raw': event_id or u'<空>', 'objectId': _text(row.get('objectId'))})

    if action == u'预览':
        report = _preview_report(backend, sources, models, metrics, rows, total, display, skipped)
        _emit([('report', report), ('summary', _summary(action, sources, models, metrics, total))])
        return 0

    batches = [closable[index:index + RECOVER_BATCH] for index in range(0, len(closable), RECOVER_BATCH)]
    accepted, failed, remaining = [], [], []
    if closable and not dry_run:
        accepted, failed = _recover(backend, closable)
        if accepted:
            try:
                remaining = _verify_closed(backend, accepted)
            except ApiError as error:
                LOGGER.exception(u'[main] 关闭后回查失败：%s', _exception_text(error))
                raise GuardError(
                    u'已提交关闭 %d 条，但回查失败，无法确认是否已关闭。\n原因：%s\n'
                    u'处理建议：不要重复提交；稍后在前端「当前告警」页按下面的 eventId 核对。\n  %s'
                    % (len(accepted), _exception_text(error), u'\n  '.join(accepted)))
    report = _execute_report(backend, sources, models, metrics, rows, total, display, dry_run, skipped,
                             batches, accepted, failed, remaining)
    outputs_summary = _summary(action, sources, models, metrics, total, accepted, failed, remaining, dry_run)
    _emit([('report', report), ('summary', outputs_summary)])
    LOGGER.info(u'[main] 结束 命中=%d 已提交=%d 失败=%d 仍未恢复=%d 耗时=%.1fs',
                len(rows), len(accepted), len(failed), len(remaining), time.time() - started)
    if failed or remaining:
        # 平台的执行详情主要展示脚本输出：有告警没关成时，把汇总和完整报告打一遍，默认日志级别就能看到
        LOGGER.error(u'[main] 有告警未能确认关闭：%s\n%s', outputs_summary, report)
        return 1
    return 0


def _print_help():
    print(_output_text(__doc__))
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
        LOGGER.error(u'[main] 未执行：%s', error.message)
        _emit([('summary', u'未执行：%s' % error.message)])
        sys.exit(2)
    except Exception as error:
        _init_logger()
        LOGGER.exception(u'[main] 执行失败：%s', _exception_text(error))
        _emit([('summary', u'执行失败：%s\n处理建议：%s' % (_exception_text(error), _failure_hint(error)))])
        sys.exit(2)
