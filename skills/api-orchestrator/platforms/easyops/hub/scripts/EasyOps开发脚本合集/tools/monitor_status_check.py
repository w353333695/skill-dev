# -*- coding: utf-8 -*-
"""EasyOps 工具：CMDB 模型监控状态检查 + 监控任务配置盘点（v1.2.2）。

用途
    1) 监控任务配置盘点（新增）：读取环境内全部采集任务（CMDB _COLLECTOR_JOB 全集），整理
       每个任务监控了哪种资源、哪些实例、哪些指标，采集是否成功，是否配置告警及告警阈值，
       输出多 sheet 的 Excel（.xlsx）。
    2) 实例监控状态（原有）：按选定的 CMDB 模型逐实例判断是否配置监控、所属任务、最近状态和
       实际报错，输出 CSV。列与判定逻辑与 1.1.19 一致。

输入（平台注入变量 → 环境变量 EASYOPS_TOOL_<名称大写> → EASYOPS_TOOL_INPUT(JSON)
      → 命令行 name=value / --name=value / --name value；平台与本地命令行均可）
    cmdb_models           CMDB_MODEL@EASYOPS 模型多选（父模型自动含子模型），也兼容直接传模型 ID。
                          可选：不填 = 全环境，任务范围取全部采集任务，实例 CSV 覆盖这些任务的资源模型。
    report_mode           报告范围，枚举，默认「全部」：
                            全部 = 任务盘点 Excel + 实例状态 CSV
                            仅任务盘点Excel / 仅实例状态CSV
    metric_ingest_check   是否做「指标数据入库核查」（按任务×指标查时序库窗口内的数据点数），
                          枚举 开启/关闭，默认关闭。该查询链路在部分环境取不到数据，见「口径与说明」页。
    ingest_window_hours   入库核查的统计窗口（小时）。平台入参是枚举 24 / 168 / 720，默认 24；
                          命令行或环境变量方式可传 1~8760 的任意整数。
    output_dir            输出目录（Excel 与 CSV），可选；默认写系统临时目录（沙箱为 /tmp）。目录不可写时回退。
    instance_limit        每个模型最多输出多少实例行到 CSV，0=全量（原有参数）。
    log_level             日志级别 DEBUG/INFO/WARN/ERROR，默认 ERROR（生产静默）；也可用环境变量
                          EASYOPS_LOG_LEVEL / LOG_LEVEL。DEBUG 输出每阶段进出与计数，以及每次接口调用的
                          方法、路径、状态码和响应字节数；响应正文不进日志（任务明细里带采集参数值）。

沙箱执行：不需要 @agents，平台自动选择内部 agent；只读接口，写文件仅限输出目录。

输出
    Excel 文件（report_mode 含任务盘点时）：汇总 / 监控配置清单 / 监控任务 / 指标明细 / 告警策略 /
        资源类型覆盖 / 采集对象明细 / 口径与说明，共 8 个 sheet。
        「监控配置清单」是最直接的一页：一行一个「监控对象（模型）× 任务 × 指标」，
        列为监控对象、任务名、套件、指标、是否配置告警、告警阈值等。
    CSV 文件（report_mode 含实例状态时）：模型名称、实例、是否监控、所属监控任务、监控状态、报错、
        采集参数（敏感值脱敏）、zabbix_memo（无属性或无值留空）。
    PutStr 输出：xlsx_path、csv_path、summary。

退出码
    0 成功；1 执行失败（原因见 summary 与日志）；命令行 -h/--help、--version 打印后返回 0。

安全
    全部为只读查询；不输出采集参数值（可能含口令、团体名），通知策略只取名称不取接收人。
"""
import json
import logging
import io
import platform
import os
import re
import sys
import time
import traceback
import zipfile
try:
    import ssl
except ImportError:
    ssl = None

try:
    import yaml
except ImportError:
    yaml = None

IS_PY2 = sys.version_info[0] == 2
if IS_PY2:
    import httplib as _http_client
    import urllib
    # 接口返回与源码里的中文统一按 UTF-8 处理，避免 unicode 与字节串拼接时按 ASCII 解码失败。
    reload(sys)
    sys.setdefaultencoding('utf-8')
else:
    import http.client as _http_client
    import urllib.parse as _url_parse

try:
    _STRING_TYPES = (str, unicode)
except NameError:
    _STRING_TYPES = (str,)

VERSION = u'1.2.2'
LOGGER = logging.getLogger('monitor_status_check')
CMDB_PORT = 8079
DEFAULT_PAGE_SIZE = 300
MONITOR_BACKEND_PATH = '/api/v1/list-resource-monitor-job'
MONITOR_INSTANCES_BACKEND_PATH = '/api/v1/list-resource-monitor-job-instances'
STATUS_BACKEND_PATH = '/v1/job_status/get'
STATUS_CONTRACT = 'easyops.api.collector_service.job_status.GetStatus'
MONITOR_JOB_CONTRACT = 'easyops.api.collector_service.job.ListResourceMonitorJob'
MONITOR_INSTANCES_CONTRACT = 'easyops.api.collector_service.job.ListJobInstances'

# ---- 1.2.0 监控任务配置盘点 ----
DATA_EXCHANGE_PORT = 8152
METRIC_NAMES_BACKEND_PATH = '/api/v2/collector-metric-names'
METRIC_NAMES_LEGACY_BACKEND_PATH = '/api/v1/collector-metric-names'
OLAP_BACKEND_PATH = '/api/v3/data_exchange/olap'
OLAP_PREFLIGHT_TIMEOUT = 5      # 入库核查前置检查：短超时、不重试
OLAP_QUERY_TIMEOUT = 15
OLAP_QUERY_LIMIT = 3000         # 入库核查最多发出的查询数，防止大环境拖垮执行
OBJECT_DETAIL_LIMIT = 200000    # 「采集对象明细」最多写入的行数
COLLECTOR_JOB_OBJECT_ID = '_COLLECTOR_JOB'
ALERT_RULE_OBJECT_ID = 'ALERT_RULE'
METRIC_CONDITION_TYPE = 'metricThreshold'
# _COLLECTOR_JOB 只取以下字段；collectorParams/params 可能含口令与团体名，不读取。
JOB_FIELDS = ['instanceId', 'jobName', 'objectId', 'enabled', 'interval', 'timeout', 'agentType',
              'collectAgent', 'enableAgentJob', 'isBuiltin', 'isSmartScan', 'useAgentChannel',
              'centralizedEnable', 'crontab', 'namespace', 'collectTime', 'effectiveTime']
ALERT_RULE_FIELDS = ['instanceId', 'name', 'objectId', 'enabled', 'priority', 'description',
                     'disabledStrategies', 'alert_condition_strategies', 'cmdb_instances_strategies',
                     'alert_notify_strategies.instanceId', 'alert_notify_strategies.name']
# 实例最近一次采集状态（collector_service agent_job/const.go 的枚举全集）
STATUS_NAMES = {
    'ok': u'成功',
    'partialData': u'部分无数据',
    'noData': u'无数据',
    'failed': u'失败',
    'timeout': u'超时',
    'invalidVersion': u'配置不一致',
    'unknown': u'未知',       # 本地码：状态接口没有返回、或任务明细里没有可用的执行主机
}
# 一个采集对象有多个执行主机时取「最差」状态，数值越大越差
STATUS_RANK = {'failed': 60, 'timeout': 50, 'invalidVersion': 45, 'noData': 40,
               'partialData': 30, 'ok': 10, 'unknown': 5}
STATUS_ORDER = ['ok', 'partialData', 'noData', 'failed', 'timeout', 'invalidVersion', 'unknown']
# 比较类型与等级的中文名取自平台源码
# （collector_service/internal/enums/alert_condition_strategy/enum.go）
COMPARATOR_NAMES = {
    'bigger_than': u'大于', 'smaller_than': u'小于', 'equal': u'等于', 'unequal': u'不等于',
    'include': u'包含', 'exclude': u'不包含', 'transition': u'状态变更', 'diff': u'突增突降',
    'diff_day': u'日同比', 'dynamic': u'动态阈值', 'predict_bigger_than': u'高于基带上限',
    'predict_smaller_than': u'低于基带下限', 'predict_exclude': u'超出基带范围',
    'not_empty': u'字符串非空', 'is_empty': u'字符串为空',
}
COMPARATOR_SYMBOLS = {'bigger_than': u'>', 'smaller_than': u'<', 'equal': u'=', 'unequal': u'≠'}
LEVEL_NAMES = {'emergency': u'紧急', 'critical': u'严重', 'warning': u'警告',
               'info': u'通知', 'message': u'消息'}
LEVEL_ORDER = ['emergency', 'critical', 'warning', 'info', 'message']
CONDITION_TYPE_NAMES = {'metricThreshold': u'指标阈值'}


def _text(value):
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
    """PutStr/PutRow 在 py2 agent 中要求 utf-8 bytes，禁止隐式 ascii 编码。"""
    text = _text(value)
    if IS_PY2 and isinstance(text, unicode):
        return text.encode('utf-8')
    return text


def _log_text(value):
    return _output_text(value)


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


def _argv_pairs():
    """命令行入参归一为 (name, value)：兼容 name=value、--name=value、--name value。"""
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
    raw = os.environ.get('EASYOPS_TOOL_INPUT')
    data = _json_load(raw, {}) or {}
    if isinstance(data, dict) and data.get(name) not in (None, ''):
        return data.get(name)
    for key, val in _argv_pairs():
        if key == name:
            return val
    return default


def _init_logger():
    """日志默认 ERROR（生产静默）；EASYOPS_LOG_LEVEL / LOG_LEVEL / 入参 log_level 可切到 DEBUG。"""
    name = _log_level_name()
    LOGGER.setLevel({'DEBUG': logging.DEBUG, 'INFO': logging.INFO, 'WARN': logging.WARNING}.get(name, logging.ERROR))
    if not LOGGER.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        LOGGER.addHandler(handler)
    LOGGER.propagate = False


def _log_level_name():
    raw = _input('log_level', '')
    raw = raw or os.environ.get('EASYOPS_LOG_LEVEL') or os.environ.get('LOG_LEVEL') or 'ERROR'
    name = _text(raw).strip().upper()
    if name == 'WARNING':
        name = 'WARN'
    if name not in ('DEBUG', 'INFO', 'WARN', 'ERROR'):
        name = 'ERROR'
    return name


def _int(value, default=None):
    """转整数；空值、布尔、NaN、不可转换时返回 default（兼容 py2 的 int/long 与数字字符串）。"""
    try:
        if value is None or value == '' or isinstance(value, bool):
            return default
        number = float(value)
        if number != number:
            return default
        return int(number)
    except Exception:
        return default


def _float(value, default=None):
    try:
        if value is None or value == '' or isinstance(value, bool):
            return default
        number = float(value)
        return default if number != number else number
    except Exception:
        return default


def _bool(value, default=False):
    if isinstance(value, bool):
        return value
    text = _text(value).strip().lower()
    if text in ('true', '1', 'yes', 'y', 'on', u'是', u'开启', u'启用'):
        return True
    if text in ('false', '0', 'no', 'n', 'off', u'否', u'关闭', u'停用', ''):
        return False if text else default
    return default


def _exception_text(error):
    """异常的可读消息：优先取首个参数按 UTF-8 解码，兼容消息是 bytes 或 unicode。"""
    args = getattr(error, 'args', None)
    if isinstance(args, tuple) and args:
        return _text(args[0])
    return _text(error)


def _pct(part, whole):
    """占比（0~1 的 float）；分母不是正数时返回 None，交给调用方显示「不适用」。"""
    try:
        whole = float(whole)
        if whole <= 0:
            return None
        return max(0.0, min(1.0, float(part) / whole))
    except Exception:
        return None


def _join(values, sep=u'; '):
    seen = []
    for value in values:
        text = _text(value).strip()
        if text and text not in seen:
            seen.append(text)
    return sep.join(seen)


def _time_text(value):
    """接口时间戳（秒/毫秒/微秒/纳秒）转本地可读时间；无法识别返回空串。"""
    number = _int(value)
    if number is None or number <= 0:
        return u''
    try:
        if number > 100000000000000000:
            number //= 1000000000
        elif number > 100000000000000:
            number //= 1000000
        elif number > 100000000000:
            number //= 1000
        return _text(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(number)))
    except Exception:
        return u''


_init_logger()


def _ids(value):
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        items = value
    else:
        parsed = _json_load(value)
        if isinstance(parsed, list):
            items = parsed
        else:
            items = _text(value).strip('[]').split(',')
    result = []
    for item in items:
        if isinstance(item, dict):
            item = item.get('instanceId') or item.get('id') or item.get('objectId') or item.get('modelId')
        item = _text(item).strip().strip('"\'')
        if item and item not in result:
            result.append(item)
    return result


def _host(value):
    value = _text(value or '')
    value = re.sub(r'^https?://', '', value).split('/', 1)[0]
    return value.split(':', 1)[0] or '127.0.0.1'


def _base_url():
    for key in ('EASYOPS_CMDB_FRONTEND_URL', 'EASYOPS_OPENAPI_GATEWAY_URL', 'EASYOPS_COLLECTOR_FRONTEND_URL'):
        value = globals().get(key) or os.environ.get(key)
        if value:
            # 前端入口会把 HTTP 重定向到 HTTPS；工具 HTTP 客户端不跟随
            # 重定向，因此统一使用 HTTPS，避免网关请求被 301 截断。
            value = _text(value).rstrip('/')
            return re.sub(r'^http://', 'https://', value, flags=re.I)
    # 沙箱没有前端 URL 注入时，复用 agent conf.yaml 中的内网地址，避免生成 127.0.0.1 链接。
    try:
        agent_host, _ = _agent_config_host_org()
        if agent_host:
            return 'https://%s' % _host(agent_host)
    except Exception as error:
        LOGGER.debug('resolve frontend base url from agent conf failed: %s', _log_text(error))
    return 'https://127.0.0.1'


_AGENT_CONFIG_CACHE = None
_AGENT_CONFIG_FAILURE_LOGGED = False


def _agent_config_host_org():
    """读取 agent conf.yaml 的 command server host 与 base client_id。"""
    global _AGENT_CONFIG_CACHE, _AGENT_CONFIG_FAILURE_LOGGED
    if _AGENT_CONFIG_CACHE is not None:
        return _AGENT_CONFIG_CACHE
    path = r'C:\easyOps\agent\conf\conf.yaml' if platform.system().lower() == 'windows' else '/usr/local/easyops/agent/conf/conf.yaml'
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
        # 没有 yaml 库时按示例配置的写法做最小解析，仍不依赖第三方包。
        # server_groups 与 hosts 都是 YAML 列表，行首可能带「- 」，匹配时要允许。
        org_match = re.search(r'(?m)^[ \t]*(?:-[ \t]*)?client_id[ \t]*:[ \t]*["\']?([^#\s"\']+)', raw)
        ip_match = re.search(r'(?m)^[ \t]*(?:-[ \t]*)?ip[ \t]*:[ \t]*["\']?([^#,\s"\']+)', raw)
        if org_match and ip_match:
            _AGENT_CONFIG_CACHE = (ip_match.group(1).split(',')[0].strip(), org_match.group(1))
            return _AGENT_CONFIG_CACHE
    except Exception as error:
        if not _AGENT_CONFIG_FAILURE_LOGGED:          # 每次请求都会取服务地址，失败原因只记一次，避免刷屏
            _AGENT_CONFIG_FAILURE_LOGGED = True
            LOGGER.debug(u'[_agent_config_host_org] 读取 agent 配置失败 path=%s: %s（后续回退 EASYOPS_* 变量，不再重复记录）',
                         _log_text(path), _log_text(error))
    return ('', '')


def _headers():
    agent_host, agent_org = _agent_config_host_org()
    org = agent_org or globals().get('EASYOPS_ORG') or os.environ.get('EASYOPS_ORG')
    if org in (None, ''):
        raise RuntimeError(u'缺少 agent 配置或 EASYOPS_ORG，无法构建内部请求')
    user = globals().get('EASYOPS_USER') or os.environ.get('EASYOPS_USER') or 'easyops'
    headers = {'Content-Type': 'application/json', 'org': _text(org), 'user': _text(user), 'Host': 'admin.easyops.local'}
    return headers


def _status_backend():
    agent_host, agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s:8125' % _host(agent_host)
    value = (globals().get('EASYOPS_COLLECTOR_SERVICE_LEGACY_URL') or
             os.environ.get('EASYOPS_COLLECTOR_SERVICE_LEGACY_URL'))
    if value:
        return value
    value = (globals().get('EASYOPS_COLLECTOR_SERVICE_BACKEND_URL') or
             os.environ.get('EASYOPS_COLLECTOR_SERVICE_BACKEND_URL'))
    if value:
        return 'http://%s:8125' % _host(value)
    raise RuntimeError(u'缺少 agent conf.yaml 或采集服务旧版内网地址')


def _status_get(body):
    backend = _status_backend()
    LOGGER.info('query status internal target host=%s port=%s', _log_text(_host(backend)), _port(backend, 8125))
    return _internal_request('POST', backend, STATUS_BACKEND_PATH, body=body,
                             contract=STATUS_CONTRACT)


def _monitor_backend():
    agent_host, agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s:12000' % _host(agent_host)
    value = (globals().get('EASYOPS_COLLECTOR_SERVICE_BACKEND_URL') or
             os.environ.get('EASYOPS_COLLECTOR_SERVICE_BACKEND_URL') or
             globals().get('EASYOPS_COLLECTOR_SERVICE_HOST') or
             os.environ.get('EASYOPS_COLLECTOR_SERVICE_HOST'))
    if value:
        return value
    value = (globals().get('EASYOPS_CMDB_SERVICE_HOST') or
             os.environ.get('EASYOPS_CMDB_SERVICE_HOST'))
    if value:
        return 'http://%s:12000' % _host(value)
    raise RuntimeError(u'缺少 agent conf.yaml 或采集服务内网地址')


_MONITOR_TARGET_LOGGED = False


def _monitor_get(path, contract, query):
    global _MONITOR_TARGET_LOGGED
    backend = _monitor_backend()
    headers = _headers()
    headers['giraffe-contract-name'] = contract
    if not _MONITOR_TARGET_LOGGED:
        LOGGER.info('monitor internal target host=%s port=%s org=%s', _log_text(_host(backend)), _port(backend, 12000), _log_text(headers.get('org')))
        _MONITOR_TARGET_LOGGED = True
    return _internal_request('GET', backend, path, query=query, contract=contract)


def _port(value, default):
    text = _text(value or '')
    match = re.search(r':(\d+)(?:/|$)', text)
    return int(match.group(1)) if match else default


def _http(method, host, port, path, body=None, query=None, headers=None, timeout=30, scheme='http'):
    params = query or {}
    if params:
        encoded = urllib.urlencode(params) if IS_PY2 else _url_parse.urlencode(params)
        path += ('&' if '?' in path else '?') + encoded
    payload = json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None
    connection = _http_client.HTTPSConnection if scheme.lower() == 'https' else _http_client.HTTPConnection
    if scheme.lower() == 'https' and ssl is not None:
        try:
            conn = connection(host, port, timeout=timeout,
                              context=ssl._create_unverified_context())
        except TypeError:
            # Python 2.7 的 HTTPSConnection 可能不支持 context 参数。
            conn = connection(host, port, timeout=timeout)
    else:
        conn = connection(host, port, timeout=timeout)
    try:
        conn.request(method, path, payload, headers or {})
        response = conn.getresponse()
        raw = response.read()
        status = response.status
    finally:
        conn.close()
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else raw
    try:
        data = json.loads(text)
    except Exception:
        data = text
    # 只记录方法、路径、状态码与响应字节数：任务明细等接口的响应里带采集参数值，正文不进日志。
    LOGGER.debug(u'[_http] %s %s:%s%s -> HTTP %s, %d bytes', method, _log_text(host), port, _log_text(path),
                 status, len(raw))
    if status >= 400:
        raise RuntimeError(u'HTTP %s %s: %s' % (status, path, _safe_error(data)))
    if isinstance(data, dict) and data.get('code') not in (None, 0, '0'):
        raise RuntimeError(u'API code %s: %s' % (data.get('code'), _safe_error(data)))
    return data


def _safe_error(data):
    if isinstance(data, dict):
        return _text(data.get('error') or data.get('message') or data.get('codeExplain') or data)[:1000]
    return _text(data)[:1000]


def _internal_request(method, base_url, path, body=None, query=None, contract=None, timeout=None):
    if not base_url or not re.match(r'^https?://', _text(base_url)):
        raise RuntimeError(u'内部 API 缺少有效的服务地址')
    if path.startswith('/next/'):
        raise ValueError(u'内部 API 禁止使用前端网关路径')
    headers = _headers()
    if contract:
        headers['giraffe-contract-name'] = contract
    scheme = 'https' if _text(base_url).lower().startswith('https://') else 'http'
    return _http(method, _host(base_url), _port(base_url, 443 if scheme == 'https' else 80),
                 path, body=body, query=query, headers=headers, scheme=scheme, timeout=timeout or 30)


def cmdb(method, path, body=None, query=None):
    agent_host, agent_org = _agent_config_host_org()
    base = ('http://%s:%s' % (_host(agent_host), CMDB_PORT)) if agent_host else (
        globals().get('EASYOPS_CMDB_BACKEND_URL') or os.environ.get('EASYOPS_CMDB_BACKEND_URL'))
    if not base:
        injected = globals().get('EASYOPS_CMDB_SERVICE_HOST') or os.environ.get('EASYOPS_CMDB_SERVICE_HOST')
        if injected:
            base = 'http://%s:%s' % (_host(injected), _port(injected, CMDB_PORT))
    return _internal_request(method, base, path, body=body, query=query)


def _data(response):
    if isinstance(response, dict):
        return response.get('data', response)
    return response


def _list(response):
    data = _data(response)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ('list', 'items', 'jobs', 'instances', 'rows', 'result'):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def _search_instances(object_id, query=None):
    rows = []
    page = 1
    while True:
        body = {'page': page, 'page_size': DEFAULT_PAGE_SIZE,
                'fields': ['instanceId', '_object_id', '_uuid', 'name', 'deviceName', 'objectId', 'modelId', 'modelName', 'ip', 'status', 'zabbix_memo'],
                'query': query or {}, 'ignore_missing_field_error': True}
        response = cmdb('POST', '/v3/object/%s/instance/_search' % object_id, body)
        batch = _list(response)
        rows.extend(batch)
        total = (_data(response) or {}).get('total') if isinstance(_data(response), dict) else None
        if not batch or len(batch) < DEFAULT_PAGE_SIZE or (isinstance(total, int) and len(rows) >= total):
            return rows
        page += 1
        if page > 1000:
            return rows


def _model_name(model_id):
    try:
        response = cmdb('GET', '/object/%s' % model_id)
        data = _data(response) or {}
        return data.get('objectName') or data.get('name') or data.get('displayName') or model_id
    except Exception:
        return model_id


def _descendants(model_id):
    result = [model_id]
    queue = [model_id]
    seen = set(result)
    while queue:
        parent = queue.pop(0)
        try:
            children = _list(cmdb('GET', '/object_basic', query={'parentObjectId': parent, 'page': 1, 'pageSize': 300}))
        except Exception as error:
            LOGGER.warning(u'查询子模型失败 %s: %s', parent, error)
            children = []
        for child in children:
            child_id = child.get('objectId') or child.get('id') or child.get('object_id')
            if child_id and child_id not in seen:
                seen.add(child_id)
                result.append(child_id)
                queue.append(child_id)
    return result


def _selected_models():
    selected = _ids(_input('cmdb_models'))
    if not selected:
        raise ValueError(u'cmdb_models 必填：请选择 CMDB_MODEL@EASYOPS 模型实例')
    model_rows = []
    direct = []
    for instance_id in selected:
        try:
            rows = _search_instances('CMDB_MODEL@EASYOPS', {'instanceId': {'$eq': instance_id}})
        except Exception:
            rows = []
        if rows:
            row = rows[0]
            model_id = row.get('objectId') or row.get('modelId') or row.get('object_id') or row.get('id')
            if model_id:
                model_rows.append((model_id, row.get('objectName') or row.get('name') or row.get('displayName') or model_id))
        elif '@' in instance_id:
            direct.append(instance_id)
    if not model_rows and direct:
        model_rows = [(model_id, _model_name(model_id)) for model_id in direct]
    if not model_rows:
        raise ValueError(u'未能从 CMDB_MODEL@EASYOPS 选择项解析模型 ID')
    models = []
    seen = set()
    for model_id, name in model_rows:
        for child_id in _descendants(model_id):
            if child_id not in seen:
                seen.add(child_id)
                models.append((child_id, name if child_id == model_id else _model_name(child_id)))
    return models


def _job_filter_matches(job, instance_id):
    """按监控任务 filter 判断实例是否被任务覆盖，兼容 all/constant 两种形态。"""
    raw = job.get('filter')
    spec = _json_load(raw, {}) if isinstance(raw, (str, unicode) if IS_PY2 else (str,)) else (raw or {})
    if not isinstance(spec, dict):
        return False
    instances = spec.get('instances') or {}
    mode = instances.get('type') or instances.get('extraType')
    query = instances.get('query') or {}
    if mode == 'all':
        return True
    values = query.get('instanceId') if isinstance(query, dict) else None
    if isinstance(values, dict):
        values = values.get('$in') or values.get('in')
    if isinstance(values, (list, tuple)):
        return _text(instance_id) in [_text(value) for value in values]
    if values not in (None, ''):
        return _text(instance_id) == _text(values)
    return False


def _job_id(job):
    return job.get('jobId') or job.get('instanceId') or job.get('id') or job.get('configId')


def _job_url(job_id):
    return '%s/next/collect-platform/data-collection/strategy/%s/detail?page=1' % (_base_url(), job_id)


def _instance_url(model_id, instance_id):
    return '%s/next/next-cmdb-instance-management/next/%s/instance/%s' % (_base_url(), model_id, instance_id)


def _model_jobs(model_id):
    # 监控服务内网接口：GET :12000/api/v1/list-resource-monitor-job。
    # 该接口要求完整 query 字段；不再调用 /next/api/gateway 前端代理。
    query = {'page': 1, 'pageSize': DEFAULT_PAGE_SIZE, 'nameQ': '',
             'objectIdQ': model_id, 'statusQ': '', 'agentQ': '',
             'typeQ': '', 'enableQ': ''}
    try:
        response = _monitor_get(MONITOR_BACKEND_PATH, MONITOR_JOB_CONTRACT, query)
        return _list(response)
    except Exception as error:
        LOGGER.warning('query monitor jobs failed model=%s: %s', _log_text(model_id), _log_text(error))
        return []


def _job_instances(job):
    job_id = _job_id(job)
    if not job_id:
        return []
    rows = []
    page = 1
    try:
        while True:
            query = {'page': page, 'pageSize': DEFAULT_PAGE_SIZE, 'configId': job_id,
                     'statusFilter': 'all', 'name': ''}
            response = _monitor_get(MONITOR_INSTANCES_BACKEND_PATH, MONITOR_INSTANCES_CONTRACT, query)
            batch = _list(response)
            rows.extend(batch)
            data = _data(response)
            total = data.get('total') if isinstance(data, dict) else None
            if not batch or len(batch) < DEFAULT_PAGE_SIZE or (total is not None and len(rows) >= int(total)):
                return rows
            page += 1
    except Exception:
        LOGGER.warning(u'[_job_instances] 查询任务实例失败 job=%s，继续查询实例状态: %s',
                       _log_text(job_id), _log_text(traceback.format_exc()))
        return rows


def _status_query(job_id, instance_ids, instance_mapping):
    """按任务明细里的执行主机 UUID 查询实例最近状态，按实例分组返回原始行。

    返回 (requested, grouped, result)：
        requested = {instanceId: [执行主机 uuid, …]}  已发出状态查询的实例
        grouped   = {instanceId: [状态接口原始行, …]}  接口返回或失败时补的 unknown 行
        result    = {instanceId: 行}                  任务明细里没有可用执行主机、无法查询的实例
    禁止用目标实例的 _uuid / 插件 instanceId / 任务 UUID 冒充执行主机 UUID；空 UUID 不发请求。
    """
    requested = {}
    grouped = {}
    result = {}
    status_list = []
    if not job_id or not instance_ids:
        return requested, grouped, result
    instance_mapping = instance_mapping or {}
    for value in instance_ids:
        instance_id = _text(value)
        detail = instance_mapping.get(instance_id)
        if not isinstance(detail, dict):
            continue
        executors = detail.get('executionHosts') or []
        uuids = []
        if executors:
            for executor in executors:
                uuid = _text(executor.get('uuid')) if isinstance(executor, dict) else ''
                if uuid and uuid not in uuids:
                    uuids.append(uuid)
        else:
            uuid = _extract_uuid(detail)
            if uuid:
                uuids.append(uuid)
        if not uuids:
            result[instance_id] = {'instanceId': instance_id, 'status': 'unknown',
                                   'lastErr': u'任务覆盖该实例，但任务明细未返回可用执行主机，无法查询监控状态'}
            continue
        requested[instance_id] = uuids
        for uuid in uuids:
            status_list.append({'instanceId': instance_id, 'uuid': uuid})
    LOGGER.debug('[_status_query] job=%s targets=%d executorPairs=%d missingExecutor=%d',
                 _log_text(job_id), len(instance_ids), len(status_list), len(result))
    for offset in range(0, len(status_list), DEFAULT_PAGE_SIZE):
        batch = status_list[offset:offset + DEFAULT_PAGE_SIZE]
        body = {'configId': _text(job_id), 'list': batch, 'sampler': 'metric_sampler'}
        try:
            response = _status_get(body)
            for row in _list(response):
                if not isinstance(row, dict):
                    continue
                instance_id = _text(row.get('instanceId') or row.get('instance_id') or row.get('id'))
                if instance_id not in requested:
                    continue
                nested = row.get('collectStatus') or row.get('collect_status')
                if isinstance(nested, dict):
                    merged = dict(nested)
                    merged.update(row)
                    row = merged
                grouped.setdefault(instance_id, []).append(row)
            LOGGER.debug('[_status_query] job=%s batch=%d returned=%d', _log_text(job_id), len(batch),
                         len(_list(response)))
        except Exception:
            tb = traceback.format_exc()
            LOGGER.warning(u'[_status_map] 查询实例状态失败 job=%s requested=%d: %s',
                           _log_text(job_id), len(batch), _log_text(tb))
            for item in batch:
                grouped.setdefault(item['instanceId'], []).append({
                    'instanceId': item['instanceId'], 'uuid': item['uuid'], 'status': 'unknown',
                    'lastErr': u'[_status_map] 状态查询失败: %s' % _text(tb.strip().splitlines()[-1])})
    return requested, grouped, result


def _status_map(job, instance_ids, instance_mapping=None):
    """按目标 instanceId 关联任务明细，使用实际执行主机查询状态。"""
    job_id = _job_id(job)
    if not job_id or not instance_ids:
        return {}
    requested, grouped, result = _status_query(job_id, instance_ids, instance_mapping)
    returned = len(grouped)
    for instance_id, uuids in requested.items():
        rows = grouped.get(instance_id, [])
        if len(rows) < len(uuids):
            rows.append({'instanceId': instance_id, 'status': 'unknown',
                         'lastErr': u'状态接口未返回全部执行主机的实例级监控状态'})
        if len(rows) == 1:
            result[instance_id] = rows[0]
            continue
        states = set(_row_status(row) for row in rows)
        state = 'partial' if len(states) > 1 else {
            u'成功': 'ok', u'失败': 'failed', u'部分成功': 'partial'}.get(next(iter(states)), 'unknown')
        errors = []
        for row in rows:
            error = _status_error(row)
            if error and error not in errors:
                errors.append(error)
        result[instance_id] = {'instanceId': instance_id, 'status': state,
                               'lastErr': u'; '.join(errors)}
    LOGGER.info('[_status_map] job=%s targets=%d returned=%d missingExecutor=%d',
                _log_text(job_id), len(instance_ids), returned, len(result) - len(requested))
    return result


def _status_text(value):
    text = _text(value).lower()
    if any(x in text for x in (u'success', u'succeed', u'successful', u'正常', u'成功', u'ok', u'done')):
        return u'成功'
    if any(x in text for x in (u'partial', u'部分', u'warning', u'warn')):
        return u'部分成功'
    if any(x in text for x in (u'fail', u'error', u'failed', u'nodata', u'no data', u'失败', u'异常')):
        return u'失败'
    return u'未知'


def _row_status(row):
    if not isinstance(row, dict):
        return _status_text(row)
    nested = row.get('collectStatus') or row.get('collect_status')
    if isinstance(nested, dict):
        nested_status = _row_status(nested)
        if nested_status != u'未知':
            return nested_status
    for key in ('status', 'jobStatus', 'taskStatus', 'state', 'resultStatus', 'monitorStatus'):
        if row.get(key) not in (None, ''):
            return _status_text(row.get(key))
    return u'未知'


def _error_text(value):
    if isinstance(value, dict):
        for key in ('errMsg', 'error', 'message', 'errorMsg', 'reason', 'detail'):
            if value.get(key):
                return _text(value[key])
        return _safe_error(value)
    return _text(value)


def _status_error(row):
    if not isinstance(row, dict):
        return _error_text(row)
    nested = row.get('collectStatus') or row.get('collect_status')
    if isinstance(nested, dict):
        nested_error = _status_error(nested)
        if nested_error:
            return nested_error
    return _error_text(row.get('lastErr') or row.get('last_err') or row.get('errMsg') or
                       row.get('error') or row.get('errorMsg') or row.get('message'))


def _extract_uuid(row):
    """兼容任务明细返回的执行采集器 UUID，不使用目标资产 _uuid。"""
    if not isinstance(row, dict):
        return ''
    for key in ('uuid', 'samplerUuid', 'samplerUUID', 'agentJobUuid', 'collectorInstanceId',
                'collector_instance_id'):
        value = row.get(key)
        if value not in (None, ''):
            return _text(value)
    collector = row.get('collector')
    if isinstance(collector, dict):
        for key in ('uuid', '_uuid'):
            value = collector.get(key)
            if value not in (None, ''):
                return _text(value)
        fields = collector.get('fields')
        if isinstance(fields, dict):
            for key in ('uuid', '_uuid'):
                value = fields.get(key)
                if isinstance(value, dict):
                    value = value.get('stringValue') or value.get('StringValue') or value.get('value')
                if value not in (None, ''):
                    return _text(value)
    return ''


def _job_instance_map(job):
    mapping = {}
    for row in _job_instances(job):
        instance_id = row.get('instanceId') or row.get('targetInstanceId') or row.get('id')
        if instance_id:
            mapping[_text(instance_id)] = row
    return mapping


_ROW_SEQ = 0

def put_row(table, values):
    global _ROW_SEQ
    try:
        _ROW_SEQ += 1
        values = dict(values)
        # 先写入稳定且唯一的行时间戳；SDK 仍会追加自身 _E_TS，兼容两种解析器。
        values['_E_TS'] = str(int(time.time() * 1000) + _ROW_SEQ)
        pairs = []
        for key, value in values.items():
            text = _output_text(value)
            if IS_PY2:
                encoded = urllib.quote_plus(text)
            else:
                encoded = _url_parse.quote_plus(text)
            pairs.append('%s=%s' % (key, encoded))
        PutRow(table, '&'.join(pairs))
        # 平台 SDK 以毫秒级 _E_TS 作为行标识；连续 PutRow 可能覆盖同毫秒的上一行。
        time.sleep(0.002)
    except NameError:
        print(json.dumps({'table': table, 'values': values}, ensure_ascii=False))


def put_str(key, value):
    try:
        PutStr(key, _output_text(value))
    except NameError:
        LOGGER.info('%s: %s', _log_text(key), _log_text(value))


_SECRET_WORDS = frozenset([
    u'password', u'passwd', u'pwd', u'pass', u'passphrase', u'community', u'auth', u'authkey', u'priv',
    u'privkey', u'token', u'secret', u'credential', u'cookie', u'authorization', u'key', u'ak', u'sk',
    u'signing', u'salt', u'keystore', u'cert', u'certificate', u'pin', u'otp', u'session',
])
_CAMEL_BOUNDARY = re.compile(u'([a-z0-9])([A-Z])')
_SECRET_SHAPE = re.compile(u'^[A-Za-z0-9+/=_-]{16,}$')
_UUID_SHAPE = re.compile(u'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')


def _name_words(name):
    """参数名切词：下划线、短横线与驼峰边界都算分隔（openapiAkText → openapi, ak, text）。"""
    text = _CAMEL_BOUNDARY.sub(u'\\1_\\2', _text(name))
    return set([word.lower() for word in re.split(u'[^A-Za-z0-9]+', text) if word])


def _looks_secret_name(name):
    return bool(_SECRET_WORDS.intersection(_name_words(name)))


def _looks_secret_value(value):
    """值本身像密钥或令牌：16 位以上、只含字母数字和 +/=_- 的串。

    以下不算：动态引用（$.ip 这类取值表达式）、以 / 开头的路径、UUID 形态的标识符。
    宁可多脱敏，也不能把 AK/SK 这类按命名黑名单会漏掉的值写出去。
    """
    if not isinstance(value, _STRING_TYPES):
        return False
    text = _text(value).strip()
    if not text or text.startswith(u'$.') or text.startswith(u'/'):
        return False
    if _UUID_SHAPE.match(text):
        return False
    return bool(_SECRET_SHAPE.match(text))


def _redact_params(value):
    """采集参数脱敏，宁严勿漏。

    - 参数名（或字段名）切词后命中密钥类词（password / community / token / ak / sk / key …）→ 值打码；
    - 标记为加密或取自密钥管理的参数（isEncrypt / isFromSecret）→ 值打码；
    - 值本身像密钥（见 _looks_secret_value）→ 打码；
    - 参数名字段（key / name）保留，读者需要知道这是什么参数。
    """
    if isinstance(value, list):
        return [_redact_params(item) for item in value]
    if not isinstance(value, dict):
        return value
    flags = (True, 'true', 'True', 1)
    encrypted = value.get('isEncrypt') in flags or value.get('isFromSecret') in flags
    named_secret = _looks_secret_name(value.get('key') if 'key' in value else value.get('name'))
    result = {}
    for key, item in value.items():
        field = _text(key)
        if field in ('key', 'name'):
            result[key] = item
        elif field in ('value', 'paramValue', 'default', 'defaultValue') and (encrypted or named_secret or _looks_secret_value(item)):
            result[key] = '******'
        elif _looks_secret_name(field):
            result[key] = '******'
        else:
            result[key] = _redact_params(item)
    return result


def _collection_params(jobs):
    result = []
    for job in jobs:
        entry = {'jobId': _job_id(job), 'jobName': job.get('jobName') or ''}
        for key in ('collectAgent', 'collectorParams', 'collectParams', 'params'):
            if key in job:
                entry[key] = _redact_params(job[key])
        result.append(entry)
    return json.dumps(result, ensure_ascii=False, sort_keys=True)


def _first_writable_dir():
    """输出目录候选里第一个存在的目录（默认 /tmp，与 1.1.19 一致；可用 output_dir 指定）。"""
    for directory in _output_dirs():
        if directory and os.path.isdir(directory):
            return directory
    return u'/tmp'


def _write_csv(rows):
    path = os.path.join(_first_writable_dir(), u'cmdb_monitor_status_%s.csv' % time.strftime('%Y%m%d_%H%M%S'))
    columns = ['modelName', 'ip', 'instance', 'isMonitored', 'monitorJob', 'monitorStatus', 'error', 'collectionParams', 'zabbix_memo']
    try:
        stream = io.open(path, 'w', encoding='utf-8', newline='')
        try:
            stream.write(u'\ufeff')
            stream.write(u','.join([u'"%s"' % column for column in columns]) + u'\n')
            for row in rows:
                values = []
                for column in columns:
                    value = _text(row.get(column, '')).replace(u'"', u'""').replace(u'\r', u' ').replace(u'\n', u' ')
                    values.append(u'"%s"' % value)
                stream.write(u','.join(values) + u'\n')
        finally:
            stream.close()
    except Exception as error:
        raise RuntimeError(u'写入 CSV 失败 path=%s: %s' % (path, _text(error)))
    return path


def _instance_groups(models):
    """按实例实际所属模型分组，父子模型或多选重复命中的实例只处理一次。"""
    grouped = {}
    model_order = []
    names = dict(models)
    seen = set()
    duplicates = 0
    for query_model, query_name in models:
        for instance in _search_instances(query_model):
            instance_id = _text(instance.get('instanceId') or instance.get('id'))
            if not instance_id:
                continue
            actual_model = _text(instance.get('_object_id') or query_model)
            identity = (actual_model, instance_id)
            if identity in seen:
                duplicates += 1
                continue
            seen.add(identity)
            if actual_model not in grouped:
                grouped[actual_model] = []
                model_order.append(actual_model)
            grouped[actual_model].append(instance)
    LOGGER.info(u'[_instance_groups] 查询模型=%d，实际模型=%d，去重实例=%d，重复命中=%d',
                len(models), len(model_order), len(seen), duplicates)
    return [(model_id, names.get(model_id) or _model_name(model_id), grouped[model_id])
            for model_id in model_order]


# =============================================================================
# 1.2.0 监控任务配置盘点：数据获取
# =============================================================================

def _report_mode():
    """报告范围：all=任务盘点 Excel + 实例 CSV；tasks=仅 Excel；instances=仅 CSV（1.1.19 行为）。

    枚举值以「全部」「仅任务」「仅实例」开头即可识别，兼容枚举值后面带说明文字。
    """
    raw = _text(_input('report_mode', u'全部')).strip().lower()
    if not raw or raw == 'all' or raw.startswith(u'全部'):
        return 'all'
    if raw.startswith(u'仅任务') or 'task' in raw:
        return 'tasks'
    if raw.startswith(u'仅实例') or 'instance' in raw:
        return 'instances'
    raise ValueError(u'report_mode 无法识别：%s（可选：全部 / 仅任务盘点Excel / 仅实例状态CSV）' % raw)


def _ingest_enabled():
    return _bool(_input('metric_ingest_check', u'关闭'), False)


def _ingest_window_hours():
    value = _int(_input('ingest_window_hours', '24'), 24)
    if value < 1 or value > 8760:
        raise ValueError(u'ingest_window_hours 必须是 1~8760 的整数（小时）')
    return value


def _cmdb_search_all(object_id, fields, query=None):
    """CMDB V3 实例搜索并翻页取全量。"""
    rows = []
    page = 1
    while True:
        body = {'page': page, 'page_size': DEFAULT_PAGE_SIZE, 'fields': fields,
                'query': query or {}, 'ignore_missing_field_error': True}
        response = cmdb('POST', '/v3/object/%s/instance/_search' % object_id, body)
        batch = _list(response)
        rows.extend(batch)
        data = _data(response)
        total = _int(data.get('total')) if isinstance(data, dict) else None
        LOGGER.debug('[_cmdb_search_all] object=%s page=%d batch=%d rows=%d total=%s',
                     _log_text(object_id), page, len(batch), len(rows), _log_text(total))
        if _page_done(batch, len(rows), total, DEFAULT_PAGE_SIZE):
            return rows
        page += 1
        if page > 1000:
            LOGGER.warning(u'[_cmdb_search_all] object=%s 超过 1000 页，结果可能不完整', _log_text(object_id))
            return rows


def _page_done(batch, count, total, requested_size):
    """是否已到最后一页。count 为已取到的条数；接口给出 total 时以 total 为准，
    避免后端把页大小截小时被「本页不满一页」误判为最后一页。"""
    if not batch:
        return True
    if total is not None:
        return count >= total
    return len(batch) < requested_size


def _job_category(job):
    """任务类别：智能扫描 / 旧版监控(3.0) / 监控任务。字段语义见 _COLLECTOR_JOB 模型属性说明。"""
    if _bool(job.get('isSmartScan')):
        return u'智能扫描'
    if not _bool(job.get('enableAgentJob'), True):
        return u'旧版监控(3.0)'
    return u'监控任务'


def _collector_jobs(scope=None):
    """全部采集任务（CMDB _COLLECTOR_JOB）。scope 为模型 ID 集合时只保留这些模型下的任务。"""
    rows = _cmdb_search_all(COLLECTOR_JOB_OBJECT_ID, JOB_FIELDS)
    jobs = []
    for row in rows:
        if not isinstance(row, dict) or not row.get('instanceId'):
            continue
        if scope and _text(row.get('objectId')) not in scope:
            continue
        jobs.append(row)
    jobs.sort(key=lambda item: (_text(item.get('objectId')), _text(item.get('jobName'))))
    LOGGER.debug('[_collector_jobs] total=%d kept=%d scope=%s', len(rows), len(jobs), bool(scope))
    return jobs


def _resource_monitor_jobs():
    """前端「采集策略」列表里的任务，返回 {configId: 任务}。接口失败直接抛出，由调用方记录。"""
    result = {}
    page = 1
    while True:
        query = {'page': page, 'pageSize': DEFAULT_PAGE_SIZE, 'nameQ': '', 'objectIdQ': '',
                 'statusQ': '', 'agentQ': '', 'typeQ': '', 'enableQ': ''}
        response = _monitor_get(MONITOR_BACKEND_PATH, MONITOR_JOB_CONTRACT, query)
        batch = _list(response)
        for job in batch:
            if isinstance(job, dict) and _job_id(job):
                result[_text(_job_id(job))] = job
        data = _data(response)
        total = _int(data.get('total')) if isinstance(data, dict) else None
        if _page_done(batch, len(result), total, DEFAULT_PAGE_SIZE):
            LOGGER.debug('[_resource_monitor_jobs] jobs=%d total=%s', len(result), _log_text(total))
            return result
        page += 1
        if page > 1000:
            return result


def _job_targets(job):
    """任务的采集对象明细（含执行主机），翻页取全量。

    与 _job_instances 的区别：不吞异常，接口失败时抛出，便于报表区分「没有采集对象」和「读取失败」。
    """
    job_id = _job_id(job)
    rows = []
    page = 1
    while True:
        query = {'page': page, 'pageSize': DEFAULT_PAGE_SIZE, 'configId': _text(job_id),
                 'statusFilter': 'all', 'name': ''}
        response = _monitor_get(MONITOR_INSTANCES_BACKEND_PATH, MONITOR_INSTANCES_CONTRACT, query)
        batch = _list(response)
        rows.extend([row for row in batch if isinstance(row, dict)])
        data = _data(response)
        total = _int(data.get('total')) if isinstance(data, dict) else None
        if _page_done(batch, len(rows), total, DEFAULT_PAGE_SIZE):
            LOGGER.debug('[_job_targets] job=%s rows=%d total=%s', _log_text(job_id), len(rows), _log_text(total))
            return rows
        page += 1
        if page > 1000:
            return rows


def _job_target_map(job):
    """{目标实例ID: 明细行}；读取失败返回 (空映射, 失败原因)。"""
    try:
        rows = _job_targets(job)
    except Exception:
        tb = traceback.format_exc()
        LOGGER.warning(u'[_job_target_map] 读取任务采集对象失败 job=%s: %s', _log_text(_job_id(job)), _log_text(tb))
        return {}, u'采集对象接口读取失败：%s' % _text(tb.strip().splitlines()[-1])
    mapping = {}
    for row in rows:
        instance_id = _text(row.get('instanceId') or row.get('targetInstanceId') or row.get('id'))
        if instance_id:
            mapping[instance_id] = row
    return mapping, u''


def _raw_status(row):
    text = _text(row.get('status')).strip()
    if text in STATUS_NAMES:
        return text
    if text.lower() in STATUS_NAMES:
        return text.lower()
    # 状态不在别的键或为中文文案时，沿用 1.1.19 的归一规则
    return {u'成功': 'ok', u'部分成功': 'partialData', u'失败': 'failed'}.get(_row_status(row), 'unknown')


def _status_detail(job, instance_ids, instance_mapping):
    """每个采集对象一条状态明细（原始状态码、最近采集时间、错误、版本、执行主机）。

    一个对象有多个执行主机时取「最差」状态（STATUS_RANK），其余执行主机的状态码保留在 codes 里。
    """
    requested, grouped, result = _status_query(_job_id(job), instance_ids, instance_mapping)
    details = {}
    for value in instance_ids:
        instance_id = _text(value)
        mapping = instance_mapping.get(instance_id) if isinstance(instance_mapping, dict) else None
        mapping = mapping if isinstance(mapping, dict) else {}
        hosts = []
        for executor in mapping.get('executionHosts') or []:
            host = _text(executor.get('host')) if isinstance(executor, dict) else u''
            if host and host not in hosts:
                hosts.append(host)
        if not hosts and mapping.get('host'):
            hosts.append(_text(mapping.get('host')))
        names = mapping.get('name')
        name = _join(names) if isinstance(names, (list, tuple)) else _text(names)
        uuids = requested.get(instance_id) or []
        rows = list(grouped.get(instance_id) or [])
        if not uuids:
            fallback = result.get(instance_id) or {}
            details[instance_id] = {'code': 'unknown', 'codes': [], 'executors': 0, 'hosts': hosts, 'name': name,
                                   'lastTime': None, 'agentVersion': u'', 'samplerVersion': u'',
                                   'lastErr': _text(fallback.get('lastErr')) or u'任务采集对象明细中没有该实例'}
            continue
        # 状态接口没有返回全部执行主机时，缺的部分按「未知」计并写明原因
        missing = len(uuids) - len(rows)
        notes = []
        if missing > 0:
            notes.append(u'状态接口未返回 %d 个执行主机的采集状态' % missing)
        codes = [_raw_status(row) for row in rows] + ['unknown'] * max(0, missing)
        code = max(codes, key=lambda item: STATUS_RANK.get(item, 0))
        errors = []
        for row in rows:
            error = _status_error(row)
            if error and error not in errors:
                errors.append(error)
        details[instance_id] = {
            'code': code,
            'codes': sorted(set(codes), key=lambda item: STATUS_ORDER.index(item) if item in STATUS_ORDER else len(STATUS_ORDER)),
            'lastErr': _join(errors + notes),
            'lastTime': max([_int(row.get('lastTime')) or 0 for row in rows] or [0]) or None,
            'executors': len(uuids),
            'agentVersion': _join([_text((row.get('agent') or {}).get('version')) for row in rows if isinstance(row.get('agent'), dict)]),
            'samplerVersion': _join([_text((row.get('sampler') or {}).get('version')) for row in rows if isinstance(row.get('sampler'), dict)]),
            'hosts': hosts, 'name': name,
        }
    return details


def _all_metric_names():
    """全量指标元数据（含 jobList 任务绑定、metricSet）。优先 v2 接口，不可用时回退 v1。"""
    backend = _status_backend()
    rows = []
    page = 1
    total = None
    while True:
        response = _internal_request('POST', backend, METRIC_NAMES_BACKEND_PATH,
                                     body={'page': page, 'pageSize': 1000})
        batch = _list(response)
        rows.extend([row for row in batch if isinstance(row, dict)])
        data = _data(response)
        total = _int(data.get('total')) if isinstance(data, dict) else None
        if _page_done(batch, len(rows), total, 1000):
            return rows, total
        page += 1
        if page > 200:
            return rows, total


def _metric_names_legacy():
    backend = _status_backend()
    rows = []
    page = 1
    total = None
    while True:
        response = _internal_request('GET', backend, METRIC_NAMES_LEGACY_BACKEND_PATH,
                                     query={'page': page, 'pageSize': DEFAULT_PAGE_SIZE})
        batch = _list(response)
        rows.extend([row for row in batch if isinstance(row, dict)])
        data = _data(response)
        total = _int(data.get('total')) if isinstance(data, dict) else None
        if _page_done(batch, len(rows), total, DEFAULT_PAGE_SIZE):
            return rows, total
        page += 1
        if page > 1000:
            return rows, total


def _load_metric_names():
    try:
        return _all_metric_names()
    except Exception:
        tb = traceback.format_exc()
        LOGGER.warning(u'[_load_metric_names] v2 指标接口不可用，回退 v1: %s', _log_text(tb))
        return _metric_names_legacy()


def _data_exchange_backend():
    agent_host, _agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s:%s' % (_host(agent_host), DATA_EXCHANGE_PORT)
    value = globals().get('EASYOPS_DATA_EXCHANGE_BACKEND_URL') or os.environ.get('EASYOPS_DATA_EXCHANGE_BACKEND_URL')
    return _text(value)


def _olap_count(backend, object_id, metric_name, start, end, timeout):
    """统计窗口内某指标的数据点数。返回 (数据点数, 错误文案)；查询失败时数据点数为 None。"""
    body = {'model': 'easyops.%s' % object_id, 'dims': [],
            'measures': [{'name': 'n', 'function': {'expression': 'count', 'args': [metric_name]}}],
            'filters': [{'name': 'time', 'operator': '>=', 'value': _text(start)},
                        {'name': 'time', 'operator': '<', 'value': _text(end)}]}
    response = _internal_request('POST', backend, OLAP_BACKEND_PATH, body=body, timeout=timeout)
    points = 0
    for series in _list(response):
        if not isinstance(series, dict):
            continue
        for point in series.get('values') or []:
            value = _float(point.get('value')) if isinstance(point, dict) else None
            points += int(value) if value else 0
    if LOGGER.isEnabledFor(logging.DEBUG):
        LOGGER.debug('[_olap_count] %s/%s points=%d raw=%s', _log_text(object_id), _log_text(metric_name), points,
                     _log_text(json.dumps(response, ensure_ascii=True, sort_keys=True)))
    return points, u''


def _metric_ingest(pairs, window_hours):
    """指标数据入库核查：每个 (资源模型, 指标) 查一次窗口内的数据点数。

    pairs 需已去重。返回 {pair: {'points': int|None, 'error': 文案}}。
    先用第一个查询做前置检查（短超时、不重试）；前置检查不过则整体跳过，不逐个等待超时。
    """
    backend = _data_exchange_backend()
    if not backend:
        return {}, u'未配置数据交换服务地址，未做入库核查'
    if not pairs:
        return {}, u''
    end = int(time.time())
    start = end - window_hours * 3600
    result = {}
    try:
        points, error = _olap_count(backend, pairs[0][0], pairs[0][1], start, end, OLAP_PREFLIGHT_TIMEOUT)
        result[pairs[0]] = {'points': points, 'error': error}
    except Exception:
        tb = traceback.format_exc()
        LOGGER.warning(u'[_metric_ingest] 前置检查失败，跳过入库核查: %s', _log_text(tb))
        return {}, u'数据交换服务前置检查失败（%s），未做入库核查' % _text(tb.strip().splitlines()[-1])
    if len(pairs) > OLAP_QUERY_LIMIT:
        LOGGER.warning(u'[_metric_ingest] 待核查 %d 项超过上限 %d，超出部分未核查', len(pairs), OLAP_QUERY_LIMIT)
    for pair in pairs[1:OLAP_QUERY_LIMIT]:
        try:
            points, error = _olap_count(backend, pair[0], pair[1], start, end, OLAP_QUERY_TIMEOUT)
            result[pair] = {'points': points, 'error': error}
        except Exception:
            tb = traceback.format_exc()
            LOGGER.debug(u'[_olap_count] 查询失败 %s/%s: %s', _log_text(pair[0]), _log_text(pair[1]), _log_text(tb))
            result[pair] = {'points': None, 'error': _text(tb.strip().splitlines()[-1])}
    return result, u''


def _strategy_disabled(value):
    """规则禁用的策略 ID 集合；兼容 ID 数组与对象数组两种形态。"""
    ids = set()
    if not isinstance(value, (list, tuple)):
        return ids
    for item in value:
        if isinstance(item, dict):
            ids.add(_text(item.get('instanceId') or item.get('id')))
        else:
            ids.add(_text(item))
    ids.discard(u'')
    return ids


def _instance_scope(instances, fallback_object_id):
    """监控目标策略的 (资源模型, 范围文案)。"""
    if not isinstance(instances, dict):
        return fallback_object_id, u''
    object_id = _text(instances.get('objectId')) or fallback_object_id
    if _text(instances.get('type')) == 'all':
        return object_id, u'全部实例'
    query = instances.get('query') if isinstance(instances.get('query'), dict) else {}
    value = query.get('instanceId')
    if isinstance(value, dict):
        value = value.get('$in') or value.get('in') or []
    if isinstance(value, (list, tuple)) and value:
        return object_id, u'指定 %d 个实例' % len(value)
    if value not in (None, ''):
        return object_id, u'指定 1 个实例'
    return object_id, u'指定实例'


def _flatten_conditions(row):
    """把规则下的条件策略展开成「一个指标一条」的列表（and 组内按 metrics 逐条展开）。"""
    items = []
    for strategy in row.get('alert_condition_strategies') or []:
        if not isinstance(strategy, dict):
            continue
        base = {
            'strategyId': _text(strategy.get('instanceId')),
            'strategyName': _text(strategy.get('name')),
            'conditionType': _text(strategy.get('conditionType')),
            'operator': _text(strategy.get('conditionsOperator')) or 'or',
            'suggestion': _text(strategy.get('suggestion')),
            'alertInterval': _int(strategy.get('alertInterval')),
        }
        if base['operator'] == 'and':
            for group in strategy.get('andConditions') or []:
                if not isinstance(group, dict):
                    continue
                for metric in group.get('metrics') or []:
                    if not isinstance(metric, dict):
                        continue
                    items.append(dict(base, metric=_text(metric.get('name')), comparatorType=_text(metric.get('comparator')),
                                      comparators=[{'level': _text(group.get('level')), 'threshold': metric.get('threshold')}],
                                      alertCount=_int(group.get('alertCount')), detectWindow=_int(group.get('detectWindow')),
                                      recoverCount=_int(group.get('recoverCount')), metricDisplayName=u''))
            continue
        for condition in strategy.get('multiConditions') or []:
            if not isinstance(condition, dict):
                continue
            comparators = [item for item in condition.get('comparators') or [] if isinstance(item, dict)]
            items.append(dict(base, metric=_text(condition.get('metricName')), comparatorType=_text(condition.get('type')),
                              comparators=comparators or [{}], alertCount=_int(condition.get('alertCount')),
                              detectWindow=_int(condition.get('detectWindow')), recoverCount=_int(condition.get('recoverCount')),
                              metricDisplayName=_text(condition.get('metricDisplayName'))))
    return items


def _alert_rules_from_rows(rows):
    """把 ALERT_RULE 搜索结果的每一行解析成一条规则（条件、监控目标、通知策略名称）。"""
    rules = []
    for row in rows:
        if not isinstance(row, dict) or not row.get('instanceId'):
            continue
        rule = {
            'id': _text(row.get('instanceId')),
            'name': _text(row.get('name')),
            'objectId': _text(row.get('objectId')),
            'enabled': _bool(row.get('enabled')),
            'priority': _int(row.get('priority')),
            'description': _text(row.get('description')),
            'disabled': _strategy_disabled(row.get('disabledStrategies')),
            'notify': [_text(item.get('name')) for item in row.get('alert_notify_strategies') or [] if isinstance(item, dict)],
            'targets': [],
            'conditions': [],
        }
        for target in row.get('cmdb_instances_strategies') or []:
            if isinstance(target, dict):
                rule['targets'].append(_instance_scope(target.get('instances'), _text(target.get('objectId'))))
        if not rule['objectId'] and rule['targets']:
            rule['objectId'] = rule['targets'][0][0]
        for item in _flatten_conditions(row):
            item['disabled'] = item['strategyId'] in rule['disabled']
            rule['conditions'].append(item)
        rules.append(rule)
    LOGGER.debug(u'[_alert_rules] rules=%d conditions=%d', len(rules),
                 sum([len(rule['conditions']) for rule in rules]))
    return rules


def _alert_rules():
    """全部告警规则及其条件、监控目标、通知策略名称。"""
    return _alert_rules_from_rows(_cmdb_search_all(ALERT_RULE_OBJECT_ID, ALERT_RULE_FIELDS))


def _alert_index(rules):
    """{(资源模型, 指标名): [(规则, 条件), …]}，供任务指标匹配告警。"""
    index = {}
    for rule in rules:
        for item in rule['conditions']:
            if not item['metric'] or item['conditionType'] != METRIC_CONDITION_TYPE:
                continue
            index.setdefault((rule['objectId'], item['metric']), []).append((rule, item))
    return index


def _alert_state(rule, item):
    if not rule['enabled']:
        return u'规则已停用'
    if item.get('disabled'):
        return u'策略已禁用'
    return u'生效'


def _number_text(value):
    number = _float(value)
    if number is None:
        return u''
    text = ('%.6f' % number).rstrip('0').rstrip('.')
    return _text(text if text else '0')


def _suffix_for(display_unit, use_display):
    """阈值展示的单位后缀。

    displayUnit 以 percent 开头表示百分比。有平台展示值时百分比一律显示 %；
    只有原始值时不做换算：percent(100) 的值本身就是百分数，percent(1) 的值保持原样并标注单位，
    避免在缺少平台展示值的情况下自行换算出错误数字。
    """
    raw = _text(display_unit).strip()
    if raw.lower().startswith('percent'):
        if use_display or raw.lower() != 'percent(1)':
            return u'%'
        return u'（percent(1)）'
    return raw


def _value_text(value, unit):
    if value is None or value == '':
        return u'未设'
    number = _float(value)
    if number is not None:
        return _number_text(number) + unit
    return _text(value)


def _comparator_text(comparator, default_type):
    """(比较方式中文, 阈值文案, 阈值原始值, 单位后缀)。

    diff / diff_day 的阈值是 [变化阈值, 变化率阈值] 二元数组，其余比较类型是标量
    （alert_service/internal/alert_condition_util/alert_condition_util.go）。
    展示值优先用 displayThreshold（平台展示口径），没有展示值时用原始值且不换算，见 _suffix_for。
    """
    kind = _text(comparator.get('type')) or _text(default_type)
    type_name = COMPARATOR_NAMES.get(kind, kind or u'未设置')
    threshold = comparator.get('threshold')
    display = comparator.get('displayThreshold')
    display_unit = comparator.get('displayUnit')
    if isinstance(threshold, (list, tuple)) or isinstance(display, (list, tuple)):
        labels = (u'同比变化阈值', u'同比变化率阈值') if kind == 'diff_day' else (u'变化阈值', u'变化率阈值')
        use_display = isinstance(display, (list, tuple)) and any(item not in (None, '') for item in display)
        source = display if use_display else threshold
        unit = _suffix_for(display_unit, use_display)
        parts = []
        for index in range(2):
            value = source[index] if isinstance(source, (list, tuple)) and index < len(source) else None
            parts.append(u'%s %s' % (labels[index], _value_text(value, unit)))
        return type_name, u'，'.join(parts), threshold, unit
    use_display = display not in (None, '')
    unit = _suffix_for(display_unit, use_display)
    text = _value_text(display if use_display else threshold, unit)
    symbol = COMPARATOR_SYMBOLS.get(kind)
    if symbol and text:
        detail = symbol + text
    elif text and text != u'未设':
        detail = u'%s %s' % (type_name, text)
    else:
        detail = type_name if kind else u'未设置阈值'
    return type_name, detail, threshold, unit


def _instance_rows(models, instance_limit):
    """1.1.19 的实例行逻辑，逐行保持不变。返回 (CSV 行, 任务数, 因 instance_limit 跳过的实例数)。"""
    all_rows = []
    task_count = 0
    omitted = 0
    for model_id, model_name, instances in models:
        if instance_limit and len(instances) > instance_limit:
            omitted += len(instances) - instance_limit
            LOGGER.warning(u'模型 %s 实例数=%d，按 instance_limit=%d 输出前 %d 行',
                           _log_text(model_id), len(instances), instance_limit, instance_limit)
            instances = instances[:instance_limit]
        LOGGER.info(u'[_instance_rows] 查询普通模型监控任务 model=%s instances=%d',
                    _log_text(model_id), len(instances))
        jobs = _model_jobs(model_id)
        task_count += len(jobs)
        instance_ids = [_text(instance.get('instanceId') or instance.get('id')) for instance in instances]
        maps = []
        for job in jobs:
            job_mapping = _job_instance_map(job)
            maps.append((job, job_mapping, _status_map(job, instance_ids, job_mapping)))
        for instance in instances:
            instance_id = _text(instance.get('instanceId') or instance.get('id'))
            if not instance_id:
                continue
            matched = []
            statuses = []
            errors = []
            for job, mapping, status_map in maps:
                if instance_id in mapping:
                    detail = status_map.get(instance_id) or mapping[instance_id]
                    matched.append(job)
                    statuses.append(_row_status(detail))
                    errors.append(_status_error(detail))
                    continue
                # 先按任务 filter 判断覆盖范围；明细接口暂时无返回时不能误判为未监控。
                if _job_filter_matches(job, instance_id):
                    matched.append(job)
                    # 任务 filter 只能证明实例被覆盖，不能代表实例执行状态；状态必须来自任务详情/实例状态接口。
                    status = status_map.get(instance_id)
                    if status:
                        statuses.append(_row_status(status))
                        errors.append(_status_error(status))
                    else:
                        statuses.append(u'未知')
                        errors.append(u'任务覆盖该实例，但未返回实例级监控状态')
                    continue
                # 非覆盖任务仍补查状态接口，兼容接口不返回 filter 的环境。
                status = status_map.get(instance_id)
                if status:
                    matched.append(job)
                    statuses.append(_row_status(status))
                    errors.append(_status_error(status))
            if not matched:
                monitor = u'否'
                state = u'未知'
                error = u'未找到该实例对应的监控任务'
                task_url = ''
            else:
                monitor = u'是'
                uniq = set(statuses)
                state = u'失败' if u'失败' in uniq else (u'部分成功' if u'部分成功' in uniq or len(uniq) > 1 else (u'成功' if u'成功' in uniq else u'未知'))
                error = '; '.join(x for x in errors if x)
                task_url = _job_url(_job_id(matched[0]))
            row = {'modelName': model_name, 'ip': _text(instance.get('ip') or ''), 'instance': _instance_url(_text(instance.get('_object_id') or model_id), instance_id),
                   'isMonitored': monitor, 'monitorJob': task_url, 'monitorStatus': state,
                   'error': error, 'collectionParams': _collection_params(matched),
                   'zabbix_memo': _text(instance.get('zabbix_memo'))}
            all_rows.append(row)
    return all_rows, task_count, omitted


# =============================================================================
# 1.2.0 监控任务配置盘点：汇总
# =============================================================================

def _plain(value):
    """单元格用的标量文本：列表/字典转 JSON（ASCII 转义，py2 安全）。"""
    if isinstance(value, (list, tuple, dict)):
        return _text(json.dumps(value, ensure_ascii=True, sort_keys=True))
    return _text(value)


def _params_text(job):
    """任务的采集参数名清单，不输出任何参数值。

    参数值可能含口令、团体名、AK/SK，且命名无法穷举；报表里只保留「配置了哪些参数」。
    """
    names = []
    if isinstance(job, dict):
        for key in ('collectorParams', 'collectParams', 'params'):
            value = job.get(key)
            if isinstance(value, dict):
                items = [{'key': name} for name in value.keys()]
            elif isinstance(value, list):
                items = [item for item in value if isinstance(item, dict)]
            else:
                continue
            for item in items:
                name = _text(item.get('key') or item.get('name'))
                if name and name not in names:
                    names.append(name)
        agent = _text(job.get('collectAgent'))
        if agent:
            names.append(u'执行主机=%s' % agent)      # 采集器执行主机的取值表达式，不是凭证
    return u', '.join(names)


def _schedule_text(job):
    """采集时段与生效时间。"""
    parts = []
    collect_time = job.get('collectTime')
    if isinstance(collect_time, dict) and (_text(collect_time.get('startTime')) or _text(collect_time.get('endTime'))):
        parts.append(u'采集时段 %s~%s' % (_text(collect_time.get('startTime')), _text(collect_time.get('endTime'))))
    effective = job.get('effectiveTime')
    if isinstance(effective, dict) and _text(effective.get('type')):
        kind = _text(effective.get('type'))
        static = effective.get('static')
        if kind == 'static' and isinstance(static, dict):
            days = static.get('dayOfWeek')
            ranges = [u'%s~%s' % (_text(item.get('dayStartTime')), _text(item.get('dayEndTime')))
                      for item in static.get('dayTimeRange') or [] if isinstance(item, dict)]
            parts.append(u'长期有效（每周 %s 天%s）' % (len(days) if isinstance(days, list) else u'-',
                                                   u'，时段 ' + _join(ranges) if ranges else u''))
        else:
            parts.append(u'生效时间 %s' % kind)
    return u'；'.join(parts)


def _run_mode_text(job):
    if _bool(job.get('centralizedEnable')):
        return u'集中式采集（服务端采集机）'
    if _bool(job.get('useAgentChannel')):
        return u'Agent 通道'
    return u'Agent'


def _remember_error(inv, what, tb):
    """记录一个「读取失败」步骤：默认日志可见且带完整 traceback，报表里保留最后一行原因。"""
    inv['errors'].append((what, _text(tb.strip().splitlines()[-1])))
    LOGGER.error('[_build_inventory] %s\n%s', _log_text(what), _log_text(tb))


def _build_inventory(scope=None, ingest=False, window_hours=24):
    """读取并汇总监控任务的配置、采集对象、采集状态、指标、告警和入库核查。

    任务全集读取失败直接抛出（核心数据）；其余步骤失败只记录到 inv['errors']，对应列留空。
    scope 为模型 ID 集合时只盘点这些模型下的任务。
    """
    started = time.time()
    LOGGER.debug('[_build_inventory] enter scope=%s ingest=%s window=%dh', bool(scope), ingest, window_hours)
    inv = {'version': VERSION, 'errors': [], 'tasks': [], 'rules': [], 'windowHours': window_hours,
           'ingestEnabled': bool(ingest), 'ingest': {}, 'ingestNote': u'', 'metricTotal': None,
           'metricError': False, 'frontendError': False, 'elapsed': 0}
    jobs = _collector_jobs(scope)
    try:
        frontend = _resource_monitor_jobs()
    except Exception:
        tb = traceback.format_exc()
        _remember_error(inv, u'前端任务列表（list-resource-monitor-job）读取失败，套件、指标集等列留空', tb)
        frontend = {}
        inv['frontendError'] = True
    try:
        metric_rows, metric_total = _load_metric_names()
        inv['metricTotal'] = metric_total
    except Exception:
        tb = traceback.format_exc()
        _remember_error(inv, u'指标元数据（collector-metric-names）读取失败，配置指标与指标告警列留空', tb)
        metric_rows, metric_total = [], None
        inv['metricError'] = True
    try:
        rules = _alert_rules()
    except Exception:
        tb = traceback.format_exc()
        _remember_error(inv, u'告警规则（ALERT_RULE）读取失败，告警相关列留空', tb)
        rules = []
    inv['rules'] = rules
    alert_index = _alert_index(rules)
    LOGGER.debug('[_build_inventory] jobs=%d frontend=%d metrics=%d rules=%d',
                 len(jobs), len(frontend), len(metric_rows), len(rules))

    metrics_by_job = {}
    for metric in metric_rows:
        for bound in metric.get('jobList') or []:
            if isinstance(bound, dict) and bound.get('instanceId'):
                metrics_by_job.setdefault(_text(bound.get('instanceId')), []).append(metric)
    model_names = {}

    for job in jobs:
        job_id = _text(job.get('instanceId'))
        front = frontend.get(job_id) or {}
        category = _job_category(job)
        object_id = _text(job.get('objectId'))
        if object_id not in model_names:
            model_names[object_id] = _text(front.get('objectName')) or _model_name(object_id)
        task = {
            'id': job_id, 'job': job, 'front': front, 'category': category,
            'enabled': _bool(job.get('enabled')),
            'objectId': object_id, 'modelName': model_names[object_id],
            'visible': job_id in frontend,
            'metrics': [], 'alert': {},
            'targets': {}, 'targetTotal': None, 'targetError': u'', 'status': {},
            'counts': dict([(code, 0) for code in STATUS_ORDER]),
        }
        if category != u'智能扫描':
            task['metrics'] = metrics_by_job.get(job_id, [])
            task['targets'], task['targetError'] = _job_target_map(job)
            task['targetTotal'] = len(task['targets'])
            if task['enabled'] and task['targets']:
                task['status'] = _status_detail(job, list(task['targets'].keys()), task['targets'])
                for detail in task['status'].values():
                    task['counts'][detail['code']] += 1
            for metric in task['metrics']:
                name = _text(metric.get('metricName'))
                # 只按「任务的资源模型 + 指标名」匹配；不能拿指标元数据自带的模型兜底，
                # 否则任务与规则的资源模型不同时也会被算作已配置告警。
                matched = alert_index.get((object_id, name)) or []
                if name and matched:
                    task['alert'].setdefault(name, []).extend(matched)
        inv['tasks'].append(task)

    if ingest:
        pairs = []
        seen = set()
        for task in inv['tasks']:
            for metric in task['metrics']:
                pair = (task['objectId'], _text(metric.get('metricName')))
                if pair[1] and pair not in seen:
                    seen.add(pair)
                    pairs.append(pair)
        LOGGER.debug('[_build_inventory] ingest pairs=%d', len(pairs))
        inv['ingest'], inv['ingestNote'] = _metric_ingest(pairs, window_hours)
    inv['elapsed'] = time.time() - started
    LOGGER.debug('[_build_inventory] exit tasks=%d errors=%d elapsed=%.1fs', len(inv['tasks']), len(inv['errors']), inv['elapsed'])
    return inv


def _inventory_models(inventory):
    """盘点到的监控任务涉及的资源模型（去重），供实例状态 CSV 使用。"""
    models = []
    for task in inventory['tasks']:
        if task['category'] == u'智能扫描':
            continue
        if task['objectId'] not in [model[0] for model in models]:
            models.append((task['objectId'], task['modelName']))
    return models


def _task_totals(tasks):
    """按任务累加：采集对象数与各状态数、成功数。只统计启用且读取到采集对象的监控任务。"""
    totals = dict([(code, 0) for code in STATUS_ORDER])
    totals['targets'] = 0
    totals['ok'] = 0
    for task in tasks:
        if task['category'] == u'智能扫描' or not task['enabled']:
            continue
        totals['targets'] += task['targetTotal'] or 0
        for code in STATUS_ORDER:
            totals[code] += task['counts'].get(code, 0)
    return totals


def _alert_summary(task, metric_name):
    """某任务指标匹配到的告警：生效状态、规则、级别、阈值等（多规则时去重拼接）。

    级别与阈值按「紧急 → 消息」排序后输出，同一指标的多个级别看起来有固定顺序。
    带 Names 后缀的字段是结构化列表（activeRuleNames / allRuleNames），供上层按规则聚合计数；
    其余字段是直接写入单元格的文本。
    """
    matched = task['alert'].get(metric_name) or []
    summary = {'states': [], 'activeRules': u'', 'activeRuleNames': [], 'allRules': u'', 'allRuleNames': [],
               'levels': u'', 'thresholds': u'', 'types': u'', 'counts': u'', 'windows': u'', 'recovers': u'',
               'strategies': u'', 'scopes': u'', 'notifies': u'', 'active': 0}
    state_list = []
    strategy_list = []
    scope_list = []
    notify_list = []
    counts = []
    windows = []
    recovers = []
    entries = []
    for rule, item in matched:
        state = _alert_state(rule, item)
        state_list.append(state)
        if rule['name'] not in summary['allRuleNames']:
            summary['allRuleNames'].append(rule['name'])
        if state == u'生效':
            summary['active'] += 1
            if rule['name'] not in summary['activeRuleNames']:
                summary['activeRuleNames'].append(rule['name'])
        strategy_list.append(item['strategyName'])
        scope_list.extend([scope for _model, scope in rule['targets']] or [u'未设置'])
        notify_list.extend(rule['notify'])
        for comparator in item['comparators']:
            level = _text(comparator.get('level'))
            level_key = level.lower() if level.lower() in LEVEL_NAMES else 'message'
            type_name, detail, _raw, _unit = _comparator_text(comparator, item['comparatorType'])
            entries.append((LEVEL_ORDER.index(level_key), LEVEL_NAMES[level_key], type_name, detail))
        if item['alertCount'] is not None and item['alertCount'] not in counts:
            counts.append(item['alertCount'])
        if item['detectWindow'] not in (None, 0) and item['detectWindow'] not in windows:
            windows.append(item['detectWindow'])
        if item['recoverCount'] not in (None, 0) and item['recoverCount'] not in recovers:
            recovers.append(item['recoverCount'])
    entries.sort(key=lambda entry: entry[0:3])
    summary['levels'] = _join([entry[1] for entry in entries])
    summary['thresholds'] = _join([u'%s：%s' % (entry[1], entry[3]) for entry in entries if entry[3]])
    summary['types'] = _join([entry[2] for entry in entries])
    summary['states'] = _join(state_list)
    summary['strategies'] = _join(strategy_list)
    summary['scopes'] = _join(scope_list)
    summary['notifies'] = _join(notify_list)
    summary['counts'] = _join([_text(value) for value in counts])
    summary['windows'] = _join([_text(value) for value in windows])
    summary['recovers'] = _join([_text(value) for value in recovers])
    summary['allRules'] = _join(summary['allRuleNames'])
    summary['activeRules'] = _join(summary['activeRuleNames'])
    return summary


def _alert_flag(summary, metric_error):
    """「是否配置告警」列。"""
    if not summary['allRules']:
        return u'未读取到告警' if metric_error else u'否'
    return u'是'


def _task_alert_stats(task):
    """(配置告警的指标数, 其中告警生效的指标数, 生效规则名)。"""
    configured = 0
    active = 0
    rules = []
    for metric in task['metrics']:
        summary = _alert_summary(task, _text(metric.get('metricName')))
        if summary['allRules']:
            configured += 1
        if summary['active']:
            active += 1
            rules.extend(summary['activeRuleNames'])
    return configured, active, _join(rules)


def _ingest_cell(inventory, task, metric_name):
    """指标数据入库核查单元格文案。"""
    if not inventory['ingestEnabled']:
        return u'未开启'
    pair = (task['objectId'], metric_name)
    result = inventory['ingest'].get(pair)
    if result is None:
        return inventory['ingestNote'] or u'未核查'
    if result.get('points') is None:
        return u'查询失败：%s' % result.get('error')
    if result.get('points') == 0:
        return u'窗口内无数据点'
    return u'窗口内有数据（%d 个点）' % result['points']


def _ingest_stats(inventory):
    """(已核查指标数, 窗口内有数据的指标数, 文案)。"""
    checked = 0
    with_data = 0
    for task in inventory['tasks']:
        for metric in task['metrics']:
            result = inventory['ingest'].get((task['objectId'], _text(metric.get('metricName'))))
            if result and result.get('points') is not None:
                checked += 1
                if result['points'] > 0:
                    with_data += 1
    return checked, with_data, inventory['ingestNote']


def _new_sheet(title, columns):
    return {'title': title, 'header': [column[0] for column in columns],
            'types': [column[1] for column in columns], 'rows': []}


# =============================================================================
# 1.2.0 监控任务配置盘点：报表各 sheet
# =============================================================================

def _summary_sheet(inv, totals):
    sheet = _new_sheet(u'汇总', [(u'指标', 'text'), (u'数值', 'text'), (u'说明', 'text')])

    def add(name, value, note):
        sheet['rows'].append([name, value, note])

    tasks = inv['tasks']
    monitor = [task for task in tasks if task['category'] != u'智能扫描']
    active = [task for task in monitor if task['enabled']]
    pairs = 0
    unique_metrics = set()
    alert_configured = 0
    alert_active = 0
    for task in monitor:
        for metric in task['metrics']:
            pairs += 1
            name = _text(metric.get('metricName'))
            unique_metrics.add((task['objectId'], name))
            summary = _alert_summary(task, name)
            if summary['allRules']:
                alert_configured += 1
            if summary['active']:
                alert_active += 1
    ingest_checked, ingest_with_data, ingest_note = _ingest_stats(inv)
    add(u'统计时间', _time_text(int(time.time())), u'脚本读取各接口的时刻；采集状态是各接口当时的最新值')
    add(u'脚本版本', VERSION, u'CMDB模型监控状态检查 / 监控任务配置盘点')
    add(u'采集任务总数', len(tasks), u'CMDB 模型 _COLLECTOR_JOB 的全部任务，含已停用任务')
    add(u'　其中 监控任务', len([task for task in tasks if task['category'] == u'监控任务']), u'')
    add(u'　其中 旧版监控(3.0)', len([task for task in tasks if task['category'] == u'旧版监控(3.0)']), u'enableAgentJob=false 的任务')
    add(u'　其中 智能扫描', len([task for task in tasks if task['category'] == u'智能扫描']), u'不是指标监控，不统计采集成功率、指标与告警')
    add(u'启用中的监控任务', len(active), u'监控任务与旧版监控中 enabled=true 的任务')
    add(u'前端可见任务', len([task for task in tasks if task['visible']]), u'出现在前端采集策略列表中的任务' + (u'；前端任务列表读取失败，本项及套件、指标集列不可用' if inv['frontendError'] else u''))
    add(u'监控资源类型数', len(_inventory_models(inv)), u'监控任务涉及的资源模型（去重）')
    add(u'监控套件数', len(set([_text(task['front'].get('pluginName')) for task in monitor if _text(task['front'].get('pluginName'))])),
        u'监控任务（含已停用）所关联的监控套件名称（去重）')
    add(u'采集对象总数', totals['targets'], u'启用中的监控任务的采集对象（任务×实例）合计')
    for code in STATUS_ORDER:
        add(u'　其中 %s' % STATUS_NAMES[code], totals[code], u'')
    rate = _pct(totals['ok'], totals['targets'])
    add(u'采集成功率（执行状态口径）', _pct_text(rate),
        u'成功 ÷ 采集对象总数，按任务×实例合计；口径见「口径与说明」页')
    add(u'配置指标数（任务×指标）', pairs, u'指标元数据中 jobList 绑定到这些任务的指标' + (u'；指标元数据读取失败' if inv['metricError'] else u''))
    add(u'配置指标数（去重）', len(unique_metrics), u'按「资源模型 + 指标名」去重')
    add(u'环境已导入指标总数', inv['metricTotal'] if inv['metricTotal'] is not None else u'未读取到', u'指标元数据全量，包含未被任何任务使用的指标')
    add(u'告警规则总数', len(inv['rules']), u'CMDB 模型 ALERT_RULE')
    add(u'启用的告警规则', len([rule for rule in inv['rules'] if rule['enabled']]), u'')
    add(u'配置告警的指标数（任务×指标）', alert_configured, u'按「资源模型 + 指标名」匹配到告警规则条件的指标')
    add(u'　其中 告警生效', alert_active, u'规则启用且条件策略未被禁用')
    add(u'未配置告警的指标数（任务×指标）', pairs - alert_configured, u'')
    if inv['ingestEnabled']:
        add(u'指标数据入库核查', u'%d / %d' % (ingest_with_data, ingest_checked),
            u'窗口内有数据点的指标数 / 已核查指标数（去重）；窗口=近 %d 小时。%s' % (inv['windowHours'], ingest_note))
    else:
        add(u'指标数据入库核查', u'未开启', u'入参 metric_ingest_check=开启 时执行')
    add(u'读取失败项', len(inv['errors']), _join([u'%s：%s' % (what, reason) for what, reason in inv['errors']]) or u'无')
    add(u'执行耗时(秒)', round(inv['elapsed'], 1), u'')
    return sheet


def _pct_text(rate):
    return u'-' if rate is None else u'%.2f%%' % (rate * 100.0)


def _ingest_task_cells(inv, task):
    """任务级入库核查：(文案, 入库率)。"""
    if not inv['ingestEnabled']:
        return u'未开启', None
    if not task['metrics']:
        return u'-', None
    if not inv['ingest']:
        return inv['ingestNote'] or u'未核查', None
    with_data = 0
    unchecked = 0
    for metric in task['metrics']:
        result = inv['ingest'].get((task['objectId'], _text(metric.get('metricName'))))
        if result is None or result.get('points') is None:
            unchecked += 1
        elif result['points'] > 0:
            with_data += 1
    text = u'%d / %d' % (with_data, len(task['metrics']))
    if unchecked:
        text += u'（%d 项未查到结果）' % unchecked
    return text, _pct(with_data, len(task['metrics']))


TASK_COLUMNS = [
    (u'任务ID', 'text'), (u'任务名称', 'text'), (u'任务类别', 'text'), (u'资源模型ID', 'text'), (u'资源模型', 'text'),
    (u'是否启用', 'text'), (u'前端可见', 'text'), (u'监控套件', 'text'), (u'指标集', 'text'),
    (u'采集间隔(秒)', 'int'), (u'执行超时(秒)', 'int'), (u'采集器类型', 'text'), (u'执行方式', 'text'), (u'采集时段', 'text'),
    (u'平台报告采集实例数', 'int'), (u'模型可用实例数', 'int'),
    (u'采集对象数', 'int'), (u'采集对象读取', 'text'), (u'配置指标数', 'int'),
    (u'成功', 'int'), (u'部分无数据', 'int'), (u'无数据', 'int'), (u'失败', 'int'), (u'超时', 'int'),
    (u'配置不一致', 'int'), (u'状态未知', 'int'), (u'采集成功率(执行状态)', 'pct'),
    (u'指标入库核查(有数据/配置指标)', 'text'), (u'指标入库率', 'pct'),
    (u'配置告警的指标数', 'int'), (u'其中告警生效', 'int'), (u'是否配置告警', 'text'), (u'生效告警规则', 'text'),
    (u'采集参数(仅参数名)', 'text'), (u'任务详情链接', 'text'),
]


def _task_row(inv, task):
    job = task['job']
    front = task['front']
    counts = task['counts']
    targets = task['targetTotal']
    if task['category'] == u'智能扫描':
        rate_cell = u'非指标监控任务'
    elif not task['enabled']:
        rate_cell = u'任务已停用'
    elif not targets:
        rate_cell = u'无采集对象'
    else:
        rate_cell = _pct(counts['ok'], targets)
    if task['category'] == u'智能扫描':
        target_note = u'-'
    elif task['targetError']:
        target_note = task['targetError']
    elif not task['enabled']:
        target_note = u'任务已停用，未查询采集状态' + (u'（明细接口返回 0 个采集对象）' if not targets else u'')
    elif not targets:
        target_note = (u'前端任务明细接口未返回该任务的采集对象（任务不在前端任务列表中）'
                       if not task['visible'] else u'读取成功，任务没有采集对象')
    else:
        target_note = u'成功'
    ingest_cell, ingest_rate = _ingest_task_cells(inv, task)
    configured, active_count, active_rules = _task_alert_stats(task)
    if not task['metrics']:
        alert_flag = u'未读取到指标' if inv['metricError'] else (u'-' if task['category'] == u'智能扫描' else u'无配置指标')
    elif not configured:
        alert_flag = u'否'
    elif not active_count:
        alert_flag = u'已配置（均未生效）'
    elif active_count < len(task['metrics']):
        alert_flag = u'是（部分指标）'
    else:
        alert_flag = u'是'
    return [
        task['id'], _text(job.get('jobName')), task['category'], task['objectId'], task['modelName'],
        u'是' if task['enabled'] else u'否', u'是' if task['visible'] else u'否',
        _text(front.get('pluginName')), _join([_text(item) for item in front.get('metricSetName') or []]),
        _int(job.get('interval')), _int(job.get('timeout')), _text(job.get('agentType')), _run_mode_text(job), _schedule_text(job),
        _int(front.get('instanceNum')), _int(front.get('availableInstanceNum')),
        targets, target_note, len(task['metrics']),
        counts['ok'], counts['partialData'], counts['noData'], counts['failed'], counts['timeout'],
        counts['invalidVersion'], counts['unknown'], rate_cell,
        ingest_cell, ingest_rate,
        configured, active_count, alert_flag, active_rules,
        _params_text(front), _job_url(task['id']),
    ]


def _task_sheet(inv):
    sheet = _new_sheet(u'监控任务', TASK_COLUMNS)
    for task in inv['tasks']:
        sheet['rows'].append(_task_row(inv, task))
    return sheet


METRIC_COLUMNS = [
    (u'任务ID', 'text'), (u'任务名称', 'text'), (u'资源模型ID', 'text'), (u'任务是否启用', 'text'),
    (u'指标集', 'text'), (u'指标名', 'text'), (u'指标显示名', 'text'), (u'单位', 'text'), (u'数据类型', 'text'),
    (u'维度', 'text'), (u'关键指标', 'text'),
    (u'是否配置告警', 'text'), (u'告警是否生效', 'text'), (u'生效告警规则', 'text'), (u'告警规则(含未生效)', 'text'),
    (u'告警级别', 'text'), (u'告警阈值', 'text'), (u'比较方式', 'text'),
    (u'连续触发点数', 'text'), (u'判断窗口', 'text'), (u'恢复点数', 'text'), (u'告警条件策略', 'text'),
    (u'监控目标范围', 'text'), (u'通知策略', 'text'), (u'治理建议', 'text'),
    (u'指标数据入库核查', 'text'), (u'指标描述', 'text'),
]


def _metric_sheet(inv):
    sheet = _new_sheet(u'指标明细', METRIC_COLUMNS)
    for task in inv['tasks']:
        for metric in sorted(task['metrics'], key=lambda item: _text(item.get('metricName'))):
            name = _text(metric.get('metricName'))
            summary = _alert_summary(task, name)
            sheet['rows'].append([
                task['id'], _text(task['job'].get('jobName')), task['objectId'], u'是' if task['enabled'] else u'否',
                _join([_text(item.get('name')) for item in metric.get('metricSet') or [] if isinstance(item, dict)]),
                name, _text(metric.get('displayName')), _text(metric.get('unit')), _text(metric.get('dataType')),
                _join([_text(item.get('dimDisplayName') or item.get('dimName')) for item in metric.get('dims') or [] if isinstance(item, dict)]),
                u'是' if _bool(metric.get('isKeyMetric')) else u'否',
                _alert_flag(summary, inv['metricError']), summary['states'], summary['activeRules'], summary['allRules'],
                summary['levels'], summary['thresholds'], summary['types'],
                summary['counts'], summary['windows'], summary['recovers'], summary['strategies'],
                summary['scopes'], summary['notifies'], _alert_suggestion(task, name),
                _ingest_cell(inv, task, name), _text(metric.get('description')),
            ])
    return sheet


ALERT_COLUMNS = [
    (u'告警规则ID', 'text'), (u'告警规则', 'text'), (u'规则资源模型', 'text'), (u'规则是否启用', 'text'),
    (u'优先级', 'int'), (u'规则描述', 'text'),
    (u'条件策略ID', 'text'), (u'条件策略', 'text'), (u'条件类型', 'text'), (u'条件关系', 'text'),
    (u'策略是否被规则禁用', 'text'), (u'是否生效', 'text'),
    (u'指标名', 'text'), (u'指标显示名', 'text'), (u'比较方式', 'text'), (u'告警级别', 'text'),
    (u'告警阈值', 'text'), (u'阈值原始值', 'text'), (u'阈值单位', 'text'),
    (u'连续触发点数', 'int'), (u'判断窗口', 'int'), (u'恢复点数', 'int'), (u'告警间隔(秒)', 'int'),
    (u'监控目标模型', 'text'), (u'监控目标范围', 'text'), (u'通知策略', 'text'), (u'治理建议', 'text'),
]


def _alert_suggestion(task, metric_name):
    return _join([item['suggestion'] for _rule, item in task['alert'].get(metric_name) or [] if item.get('suggestion')])


def _alert_sheet(inv):
    sheet = _new_sheet(u'告警策略', ALERT_COLUMNS)
    for rule in inv['rules']:
        scope_models = _join([model for model, _scope in rule['targets']]) or rule['objectId']
        scopes = _join([scope for _model, scope in rule['targets']]) or u'未设置'
        for item in rule['conditions']:
            kind_label = CONDITION_TYPE_NAMES.get(item['conditionType'], item['conditionType'] or u'未知')
            for comparator in item['comparators'] or [{}]:
                type_name, detail, raw, unit = _comparator_text(comparator, item['comparatorType'])
                level = _text(comparator.get('level'))
                sheet['rows'].append([
                    rule['id'], rule['name'], rule['objectId'], u'是' if rule['enabled'] else u'否',
                    rule['priority'], rule['description'],
                    item['strategyId'], item['strategyName'], kind_label, item['operator'],
                    u'是' if item.get('disabled') else u'否', _alert_state(rule, item),
                    item['metric'], item['metricDisplayName'], type_name, LEVEL_NAMES.get(level.lower(), level),
                    detail, _plain(raw), unit,
                    item['alertCount'], item['detectWindow'], item['recoverCount'], item['alertInterval'],
                    scope_models, scopes, _join(rule['notify']), item['suggestion'],
                ])
    return sheet


COVERAGE_COLUMNS = [
    (u'资源模型ID', 'text'), (u'资源模型', 'text'), (u'监控任务数', 'int'), (u'启用任务数', 'int'), (u'前端可见任务数', 'int'),
    (u'采集对象数', 'int'), (u'成功采集对象数', 'int'), (u'采集成功率(执行状态)', 'pct'),
    (u'配置指标数(去重)', 'int'), (u'配置告警的指标数', 'int'), (u'告警生效的指标数', 'int'),
    (u'未配置告警的指标数', 'int'), (u'生效告警规则数', 'int'),
]


def _coverage_sheet(inv):
    sheet = _new_sheet(u'资源类型覆盖', COVERAGE_COLUMNS)
    groups = {}
    order = []
    for task in inv['tasks']:
        if task['category'] == u'智能扫描' or not task['objectId']:
            continue
        if task['objectId'] not in groups:
            groups[task['objectId']] = []
            order.append(task['objectId'])
        groups[task['objectId']].append(task)
    for object_id in order:
        members = groups[object_id]
        stats = _task_totals(members)
        matched = {}
        for task in members:
            for metric in task['metrics']:
                name = _text(metric.get('metricName'))
                if name and name not in matched:
                    matched[name] = _alert_summary(task, name)
        configured = len([1 for summary in matched.values() if summary['allRules']])
        active = len([1 for summary in matched.values() if summary['active']])
        active_rules = set()
        for summary in matched.values():
            active_rules.update(summary['activeRuleNames'])   # 按规则名去重计数
        sheet['rows'].append([
            object_id, members[0]['modelName'], len(members), len([task for task in members if task['enabled']]),
            len([task for task in members if task['visible']]),
            stats['targets'], stats['ok'], _pct(stats['ok'], stats['targets']),
            len(matched), configured, active, len(matched) - configured, len(active_rules),
        ])
    return sheet


OBJECT_COLUMNS = [
    (u'任务ID', 'text'), (u'任务名称', 'text'), (u'资源模型ID', 'text'), (u'任务是否启用', 'text'),
    (u'实例ID', 'text'), (u'实例名称', 'text'), (u'执行主机', 'text'), (u'执行主机数', 'int'),
    (u'最近采集状态', 'text'), (u'各执行主机状态', 'text'), (u'最近采集时间', 'text'), (u'错误信息', 'text'),
    (u'Agent版本', 'text'), (u'Sampler版本', 'text'), (u'实例详情链接', 'text'),
]


def _object_sheet(inv):
    """一行一个「任务 × 采集对象」；只含启用且读取到采集对象的任务。超过行数上限时截断并标注。"""
    sheet = _new_sheet(u'采集对象明细', OBJECT_COLUMNS)
    omitted = 0
    for task in inv['tasks']:
        for instance_id in sorted(task['status'].keys()):
            if len(sheet['rows']) >= OBJECT_DETAIL_LIMIT:
                omitted += 1
                continue
            detail = task['status'][instance_id]
            sheet['rows'].append([
                task['id'], _text(task['job'].get('jobName')), task['objectId'], u'是' if task['enabled'] else u'否',
                instance_id, detail['name'], _join(detail['hosts']), detail['executors'],
                STATUS_NAMES.get(detail['code'], detail['code'] or u'未知'),
                _join([STATUS_NAMES.get(code, code) for code in detail['codes']]),
                _time_text(detail['lastTime']), detail['lastErr'],
                detail['agentVersion'], detail['samplerVersion'],
                _instance_url(task['objectId'], instance_id),
            ])
    if omitted:
        sheet['rows'].append([u'', u'', u'', u'', u'（已截断）', u'另有 %d 行未写入，上限 %d 行' % (omitted, OBJECT_DETAIL_LIMIT),
                              u'', None, u'', u'', u'', u'', u'', u'', u''])
    return sheet


def _notes_sheet(inv, totals):
    sheet = _new_sheet(u'口径与说明', [(u'条目', 'text'), (u'内容', 'text')])

    def add(name, text):
        sheet['rows'].append([name, text])

    add(u'数据范围', u'采集任务取 CMDB 模型 _COLLECTOR_JOB 的全部任务（含已停用）。「前端可见」表示任务出现在前端采集策略列表中；'
                    u'不可见的任务同样列出，但其套件、指标集等取自前端列表的列可能为空。')
    add(u'任务类别', u'isSmartScan=true 为「智能扫描」，不是指标监控，不统计采集状态、指标与告警；enableAgentJob=false 为「旧版监控(3.0)」；其余为「监控任务」。')
    add(u'资源模型', u'取任务的 objectId。名称优先取前端任务列表的 objectName，取不到时用 CMDB 模型名。')
    add(u'采集对象', u'取任务明细接口（list-resource-monitor-job-instances）返回的目标实例，按实例去重。「采集对象读取」列写明是否读取成功；'
                    u'读取失败时「采集对象数」为空，成功率无法计算。实例名称取明细里的显示键。')
    add(u'采集成功率（执行状态口径，主口径）',
        u'采集成功率 = 最近一次采集状态为「成功」的采集对象数 ÷ 采集对象数。状态来自任务状态接口（job_status/get），'
        u'是每个「任务×实例×执行主机」最近一次执行的状态，不是一段时间内的成功率。一个采集对象有多个执行主机时取最差状态。'
        u'已停用的任务不采集，不计算成功率。状态接口没有返回的采集对象计入「状态未知」，在分母内、不在分子内；'
        u'常见原因是实例所在主机没有可用的 agent，任务明细里没有执行主机（错误信息列会写明）。')
    add(u'状态含义', u'成功 = 全部指标采集成功；部分无数据 = 部分指标无数据；无数据 = 全部指标无数据；失败；超时；'
                   u'配置不一致 = 服务端与 agent 配置不一致，可尝试前端「立即同步」。')
    add(u'错误信息列（平台原文中的指标级摘要）',
        u'「错误信息」是任务状态接口返回的 lastErr 原文。v1.2.0 实测：metricbeat 类采集任务（如 System默认采集、通用防火墙、MySQL、Tomcat）'
        u'会在其中附带单个采集对象的指标级采集摘要，形如「metric status success: 66, no data: 11, failed: 0」，'
        u'比「指标数据入库核查」更能反映指标是否采到，建议优先看这一列；其它类型采集器一般为空或为报错原因。')
    add(u'指标数据入库核查（第二口径，需开启）',
        u'按「资源模型×指标」查询时序库在统计窗口内的数据点数（数据交换服务 olap count）。'
        u'注意：v1.2.0 的开发验证环境（192.168.110.24）经该接口从未查到任何数据，包括平台自身的 Agent 指标，原因未查明。'
        u'因此「指标入库率」只表示经该接口查到了多少数据，不能当作真实的采集成功率；有数据时的计算逻辑只做过离线验证，'
        u'请结合监控图表或仪表盘核对。')
    add(u'配置指标', u'取指标元数据（collector-metric-names）中 jobList 绑定到该任务的指标。指标元数据读取失败时相关列为空并标注。')
    add(u'告警匹配', u'告警规则取 CMDB 模型 ALERT_RULE，条件取其关联的告警条件策略（ALERT_CONDITION_STRATEGY）中 conditionType=metricThreshold 的条件。'
                   u'匹配规则：规则的资源模型 = 任务的资源模型，且条件的指标名 = 指标名。未做实例级交集：规则只对个别实例生效时，'
                   u'「监控目标范围」列标注「指定 N 个实例」。规则与任务分别配置在父、子模型时不会匹配。')
    add(u'告警是否生效', u'规则启用且该条件策略未被规则禁用时为「生效」，否则为「规则已停用」或「策略已禁用」。')
    add(u'告警阈值', u'优先显示平台展示值（displayThreshold），单位按 displayUnit 换算（百分比显示为 %）；「阈值原始值」列是平台存储值。'
                   u'「突增突降」「日同比」的阈值是「[变化阈值, 变化率阈值]」，未设置时显示「未设」。比较类型与等级的中文名取自平台源码。')
    add(u'AND 型条件', u'条件关系为 and 时，同一条件策略下的各指标必须同时满足才告警；本表按指标逐行列出。')
    add(u'采集参数', u'只列出参数名，不输出任何参数值（参数值可能含口令、团体名、AK/SK，且命名无法穷举）。'
                   u'需要看脱敏后的参数值时，请用同一工具的「仅实例状态CSV」模式，CSV 的 collectionParams 列按「宁严勿漏」脱敏。')
    add(u'通知策略', u'只列出通知策略的名称，不读取接收人。')
    add(u'平台报告采集实例数 / 模型可用实例数',
        u'取自前端任务列表接口的同名字段。该接口的 v2 实现源码不在手边，含义按同名的旧版字段理解（已下发的采集实例数 / 模型实例总数），仅供参考。')
    add(u'监控配置清单页',
        u'一行一个「监控对象 × 任务 × 指标」，只保留回答「监控了什么、有没有告警、阈值多少」所需的列；维度的完整指标信息见「指标明细」页。'
        u'没有绑定任何指标的任务各占一行（指标列写明原因），保证每个监控任务都出现在表里；智能扫描不是指标监控，不列入。'
        u'「是否配置告警」为「否」的单元格标浅红；「告警是否生效」标浅绿表示生效，浅黄表示规则已停用或策略被禁用。'
        u'「套件」取自前端任务列表，不在列表中的任务无法得知套件，已如实标注。')
    add(u'采集对象明细页', u'一行一个「任务 × 采集对象」，只含启用且读取到采集对象的任务。上限 %d 行，超出部分截断并在末行标注。' % OBJECT_DETAIL_LIMIT)
    add(u'读取失败项', _join([u'%s：%s' % (what, reason) for what, reason in inv['errors']]) or u'无')
    add(u'合计（启用任务）', u'采集对象 %d，成功 %d，采集成功率 %s' % (totals['targets'], totals['ok'], _pct_text(_pct(totals['ok'], totals['targets']))))
    return sheet


CONFIG_COLUMNS = [
    (u'监控对象（模型）', 'text'), (u'任务名', 'text'), (u'套件', 'text'), (u'指标集', 'text'),
    (u'指标', 'text'), (u'指标名', 'text'), (u'单位', 'text'),
    (u'是否配置告警', 'text'), (u'告警是否生效', 'text'), (u'告警级别', 'text'), (u'告警阈值', 'text'), (u'告警规则', 'text'),
    (u'任务是否启用', 'text'), (u'模型ID', 'text'), (u'任务ID', 'text'),
]
_CONFIG_HEADER = [column[0] for column in CONFIG_COLUMNS]
_CONFIG_FLAG = _CONFIG_HEADER.index(u'是否配置告警')
_CONFIG_STATE = _CONFIG_HEADER.index(u'告警是否生效')


def _plugin_text(task, inventory):
    """套件名只在前端任务列表里返回；拿不到时如实写明原因，不留空让人猜。"""
    plugin = _text(task['front'].get('pluginName'))
    if plugin:
        return plugin
    if inventory['frontendError']:
        return u'（前端任务列表读取失败，套件未知）'
    if not task['visible']:
        return u'（任务不在前端任务列表，套件未知）'
    return u'（前端任务列表未给出套件）'


def _config_sheet(inv):
    """监控配置清单：一行一个「监控对象 × 任务 × 指标」。

    只保留回答「监控了什么、有没有告警、阈值多少」所需的列；维度的完整指标信息在「指标明细」页。
    没有绑定任何指标的任务各占一行，保证每个监控任务都出现在表里；智能扫描不是指标监控，不列入。
    「是否配置告警」为「否」的单元格标浅红；「告警是否生效」标浅绿表示生效、浅黄表示未生效。
    """
    sheet = _new_sheet(u'监控配置清单', CONFIG_COLUMNS)
    marks = {}
    for task in inv['tasks']:
        if task['category'] == u'智能扫描':
            continue
        base = [task['modelName'], _text(task['job'].get('jobName')), _plugin_text(task, inv)]
        tail = [u'是' if task['enabled'] else u'否', task['objectId'], task['id']]
        metrics = sorted(task['metrics'], key=lambda item: _text(item.get('metricName')))
        if not metrics:
            flag = u'未读取到告警' if inv['metricError'] else u'否'
            note = u'（指标读取失败）' if inv['metricError'] else u'（无配置指标）'
            if flag == u'否':                      # 读取失败不算「没配告警」，不标红
                marks[len(sheet['rows'])] = {_CONFIG_FLAG: 'bad'}
            sheet['rows'].append(base + [u'', note, u'', u'', flag, u'', u'', u'', u''] + tail)
            continue
        for metric in metrics:
            name = _text(metric.get('metricName'))
            summary = _alert_summary(task, name)
            flag = _alert_flag(summary, inv['metricError'])
            state = summary['states']
            row_marks = {}
            if flag == u'否':
                row_marks[_CONFIG_FLAG] = 'bad'
            if state == u'生效':
                row_marks[_CONFIG_STATE] = 'good'
            elif state in (u'规则已停用', u'策略已禁用'):
                row_marks[_CONFIG_STATE] = 'warn'
            if row_marks:
                marks[len(sheet['rows'])] = row_marks
            sheet['rows'].append(base + [
                _join([_text(item.get('name')) for item in metric.get('metricSet') or [] if isinstance(item, dict)]),
                _text(metric.get('displayName')) or name, name, _text(metric.get('unit')),
                flag, state, summary['levels'], summary['thresholds'], summary['allRules'],
            ] + tail)
    sheet['marks'] = marks
    return sheet


def _inventory_sheets(inv):
    totals = _task_totals(inv['tasks'])
    return [_summary_sheet(inv, totals), _config_sheet(inv), _task_sheet(inv), _metric_sheet(inv), _alert_sheet(inv),
            _coverage_sheet(inv), _object_sheet(inv), _notes_sheet(inv, totals)]


# =============================================================================
# 零依赖 xlsx 写入（标准库 zipfile）
# 不依赖 openpyxl：平台公约要求 agent 工具脚本自包含、只用标准库。
# 当前 agent 的 Python 2 环境装有 openpyxl 2.6.4（2026-12-08 用户告知），但换一个环境不一定有。
# =============================================================================

_XLSX_NS = u'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
_XLSX_REL_NS = u'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_XLSX_PKG_REL_NS = u'http://schemas.openxmlformats.org/package/2006/relationships'
_XLSX_INVALID = re.compile(u'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]')
_XLSX_CELL_LIMIT = 32767
_XLSX_STYLE_TEXT = 0
_XLSX_STYLE_HEADER = 1
_XLSX_STYLE_PERCENT = 2
_XLSX_STYLE_INT = 3
_XLSX_STYLE_WRAP = 4
_XLSX_MARK_STYLES = {'bad': 5, 'warn': 6, 'good': 7}     # 文本 + 浅红 / 浅黄 / 浅绿底色
_XLSX_STYLES_XML = (
    u'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    u'<styleSheet xmlns="%s">'
    u'<fonts count="2">'
    u'<font><sz val="11"/><name val="Microsoft YaHei"/></font>'
    u'<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Microsoft YaHei"/></font>'
    u'</fonts>'
    u'<fills count="6">'
    u'<fill><patternFill patternType="none"/></fill>'
    u'<fill><patternFill patternType="gray125"/></fill>'
    u'<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E79"/><bgColor indexed="64"/></patternFill></fill>'
    u'<fill><patternFill patternType="solid"><fgColor rgb="FFF8D7DA"/><bgColor indexed="64"/></patternFill></fill>'
    u'<fill><patternFill patternType="solid"><fgColor rgb="FFFFF2CC"/><bgColor indexed="64"/></patternFill></fill>'
    u'<fill><patternFill patternType="solid"><fgColor rgb="FFD9EAD3"/><bgColor indexed="64"/></patternFill></fill>'
    u'</fills>'
    u'<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    u'<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    u'<cellXfs count="8">'
    u'<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    u'<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1">'
    u'<alignment vertical="center" wrapText="1"/></xf>'
    u'<xf numFmtId="10" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    u'<xf numFmtId="3" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    u'<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
    u'<alignment vertical="top" wrapText="1"/></xf>'
    u'<xf numFmtId="0" fontId="0" fillId="3" borderId="0" xfId="0" applyFill="1"/>'
    u'<xf numFmtId="0" fontId="0" fillId="4" borderId="0" xfId="0" applyFill="1"/>'
    u'<xf numFmtId="0" fontId="0" fillId="5" borderId="0" xfId="0" applyFill="1"/>'
    u'</cellXfs>'
    u'<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    u'</styleSheet>') % _XLSX_NS
_XLSX_ROOT_RELS_XML = (
    u'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    u'<Relationships xmlns="%s">'
    u'<Relationship Id="rId1" Type="%s/officeDocument" Target="xl/workbook.xml"/>'
    u'</Relationships>') % (_XLSX_PKG_REL_NS, _XLSX_REL_NS)


def _xml_text(value):
    """单元格文本：去掉 XML 不允许的控制字符，转义，超过 Excel 单元格上限时截断并标注。"""
    text = _XLSX_INVALID.sub(u'', _text(value))
    if len(text) > _XLSX_CELL_LIMIT:
        text = text[:_XLSX_CELL_LIMIT - 6] + u'(截断)'
    return text.replace(u'&', u'&amp;').replace(u'<', u'&lt;').replace(u'>', u'&gt;')


def _column_name(index):
    """0 → A，25 → Z，26 → AA。"""
    name = u''
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = (unichr(65 + rest) if IS_PY2 else chr(65 + rest)) + name
    return name


def _display_width(value):
    return sum([2 if ord(char) > 255 else 1 for char in _text(value)])


def _column_width(sheet, index):
    """按表头与前 300 行估算列宽；中日韩字符按 2 计。"""
    longest = _display_width(sheet['header'][index])
    for row in sheet['rows'][:300]:
        if index < len(row) and not _is_number(row[index]):
            longest = max(longest, min(_display_width(row[index]), 120))
    return max(8.0, min(float(longest + 2), 80.0))


_NUMBER_TYPES = (int, long, float) if IS_PY2 else (int, float)


def _is_number(value):
    return isinstance(value, _NUMBER_TYPES) and not isinstance(value, bool)


def _row_xml(number, values, types, header, strings, wrap, marks=None):
    """一行单元格。marks = {列号: bad|warn|good}，给对应的文本单元格加底色；数值单元格保持数字格式。"""
    cells = []
    for index, value in enumerate(values):
        if value is None or value == '':
            continue
        kind = types[index] if index < len(types) else 'text'
        style = _XLSX_STYLE_HEADER if header else (_XLSX_STYLE_WRAP if wrap else _XLSX_STYLE_TEXT)
        numeric = kind in ('int', 'pct') and _is_number(value)
        if not header and numeric:
            style = _XLSX_STYLE_INT if kind == 'int' else _XLSX_STYLE_PERCENT
            text = (u'%d' % value) if kind == 'int' else (u'%.15g' % value)
            cells.append(u'<c r="%s%d" s="%d"><v>%s</v></c>' % (
                _column_name(index), number, style, text))
            continue
        if not header and marks and index in marks:
            style = _XLSX_MARK_STYLES[marks[index]]
        text = _xml_text(value)
        if not text:
            continue
        cells.append(u'<c r="%s%d" s="%d" t="s"><v>%d</v></c>' % (
            _column_name(index), number, style, strings.add(text)))
    return u'<row r="%d">%s</row>' % (number, u''.join(cells))


def _sheet_xml(sheet, strings):
    rows = sheet['rows']
    types = sheet['types']
    columns = len(sheet['header'])
    marks = sheet.get('marks') or {}
    pane = u''
    if rows:
        pane = (u'<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
                u'<selection pane="bottomLeft" activeCell="A2" sqref="A2"/>')
    widths = u''.join([u'<col min="%d" max="%d" width="%.1f" customWidth="1"/>' % (index + 1, index + 1, _column_width(sheet, index))
                       for index in range(columns)])
    body = [_row_xml(1, sheet['header'], types, True, strings, False)]
    for offset, row in enumerate(rows):
        body.append(_row_xml(offset + 2, row, types, False, strings, sheet.get('wrap'), marks.get(offset)))
    auto_filter = u''
    if rows and columns:
        auto_filter = u'<autoFilter ref="A1:%s%d"/>' % (_column_name(columns - 1), len(rows) + 1)
    return (u'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            u'<worksheet xmlns="%s"><sheetViews><sheetView workbookViewId="0">%s</sheetView></sheetViews>'
            u'<cols>%s</cols><sheetData>%s</sheetData>%s</worksheet>') % (
        _XLSX_NS, pane, widths, u''.join(body), auto_filter)


def _workbook_xml(sheets):
    entries = u''.join([u'<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (_xml_text(sheet['title']), index + 1, index + 1)
                        for index, sheet in enumerate(sheets)])
    return (u'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            u'<workbook xmlns="%s" xmlns:r="%s"><sheets>%s</sheets></workbook>') % (_XLSX_NS, _XLSX_REL_NS, entries)


def _workbook_rels_xml(count):
    entries = u''.join([u'<Relationship Id="rId%d" Type="%s/worksheet" Target="worksheets/sheet%d.xml"/>' % (index + 1, _XLSX_REL_NS, index + 1)
                        for index in range(count)])
    entries += u'<Relationship Id="rId%d" Type="%s/styles" Target="styles.xml"/>' % (count + 1, _XLSX_REL_NS)
    entries += u'<Relationship Id="rId%d" Type="%s/sharedStrings" Target="sharedStrings.xml"/>' % (count + 2, _XLSX_REL_NS)
    return (u'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            u'<Relationships xmlns="%s">%s</Relationships>') % (_XLSX_PKG_REL_NS, entries)


def _content_types_xml(count):
    main_type = u'application/vnd.openxmlformats-officedocument.spreadsheetml.'
    overrides = u''.join([u'<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="%sworksheet+xml"/>' % (index + 1, main_type)
                          for index in range(count)])
    return (u'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            u'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            u'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            u'<Default Extension="xml" ContentType="application/xml"/>'
            u'<Override PartName="/xl/workbook.xml" ContentType="%ssheet.main+xml"/>%s'
            u'<Override PartName="/xl/styles.xml" ContentType="%sstyles+xml"/>'
            u'<Override PartName="/xl/sharedStrings.xml" ContentType="%ssharedStrings+xml"/>'
            u'</Types>') % (main_type, overrides, main_type, main_type)


class _StringTable(object):
    """sharedStrings：去重后的文本表。"""

    def __init__(self):
        self.index = {}
        self.items = []
        self.count = 0

    def add(self, text):
        if text not in self.index:
            self.index[text] = len(self.items)
            self.items.append(text)
        self.count += 1
        return self.index[text]

    def xml(self):
        items = u''.join([u'<si><t xml:space="preserve">%s</t></si>' % item for item in self.items])
        return (u'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                u'<sst xmlns="%s" count="%d" total="%d">%s</sst>') % (_XLSX_NS, self.count, len(self.items), items)


def _write_xlsx(path, sheets):
    """把若干 sheet 写成一个 .xlsx。sheet = {title, header, types, rows, wrap?}。"""
    strings = _StringTable()
    members = [
        ('[Content_Types].xml', _content_types_xml(len(sheets))),
        ('_rels/.rels', _XLSX_ROOT_RELS_XML),
        ('xl/workbook.xml', _workbook_xml(sheets)),
        ('xl/_rels/workbook.xml.rels', _workbook_rels_xml(len(sheets))),
        ('xl/styles.xml', _XLSX_STYLES_XML),
    ]
    for index, sheet in enumerate(sheets):
        members.append(('xl/worksheets/sheet%d.xml' % (index + 1), _sheet_xml(sheet, strings)))
    members.append(('xl/sharedStrings.xml', strings.xml()))
    archive = zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED)
    try:
        for name, content in members:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, content.encode('utf-8'))
    except Exception:
        archive.close()
        try:
            os.remove(path)
        except Exception:
            pass
        raise
    archive.close()
    LOGGER.debug('[_write_xlsx] path=%s sheets=%d strings=%d bytes=%d', _log_text(path), len(sheets),
                 len(strings.items), os.path.getsize(path))
    return path


def _output_dirs():
    """输出目录候选，按顺序尝试：指定目录 → /tmp → 当前目录 → 系统临时目录。"""
    dirs = []
    custom = _text(_input('output_dir', '')).strip()
    if custom:
        dirs.append(custom)
    dirs.extend([u'/tmp', _text(os.getcwd()),
                 _text(os.environ.get('TMPDIR') or os.environ.get('TEMP') or u'')])
    return dirs


def _output_path(suffix):
    """在第一个可写的候选目录下生成输出文件路径（先创建空文件以确认可写）。"""
    name = u'monitor_inventory_%s.%s' % (time.strftime('%Y%m%d_%H%M%S'), _text(suffix))
    tried = []
    for directory in _output_dirs():
        if not directory or not os.path.isdir(directory):
            continue
        path = os.path.join(directory, name)
        try:
            handle = io.open(path, 'ab')
            handle.close()
            return path
        except Exception:
            tb = traceback.format_exc()
            tried.append(u'%s：%s' % (directory, _text(tb.strip().splitlines()[-1])))
            LOGGER.debug(u'[_output_path] 目录不可写 %s: %s', _log_text(directory), _log_text(tb))
    raise RuntimeError(u'找不到可写的输出目录（%s）' % _join(tried))


def _instance_limit():
    try:
        return max(0, int(_text(_input('instance_limit', '0'))))
    except Exception:
        raise ValueError(u'instance_limit 必须是非负整数，0 表示全量')


def main():
    """入口：按 report_mode 产出任务盘点 Excel 和/或实例状态 CSV。"""
    started = time.time()
    mode = _report_mode()
    instance_limit = _instance_limit()
    selected = _ids(_input('cmdb_models'))
    models = _selected_models() if selected else None
    scope = set([model[0] for model in models]) if models else None
    window_hours = _ingest_window_hours()
    ingest = _ingest_enabled() if mode != 'instances' else False
    LOGGER.debug('[main] mode=%s scope=%s ingest=%s window=%dh instance_limit=%d',
                 mode, bool(scope), ingest, window_hours, instance_limit)
    inventory = None
    if mode != 'instances' or not models:
        inventory = _build_inventory(scope, ingest, window_hours)
    csv_path = u''
    row_count = task_count = omitted = monitored = failing = 0
    if mode != 'tasks':
        scope_models = models if models else _inventory_models(inventory)
        LOGGER.info(u'[main] 实例监控状态 model=%d', len(scope_models))
        rows, task_count, omitted = _instance_rows(_instance_groups(scope_models), instance_limit)
        csv_path = _write_csv(rows)
        row_count = len(rows)
        monitored = len([row for row in rows if row['isMonitored'] == u'是'])
        failing = len([row for row in rows if row['monitorStatus'] in (u'失败', u'部分成功')])
        LOGGER.info(u'完成采集：模型数=%d，实例行数=%d，监控任务数=%d，跳过实例=%d',
                    len(scope_models), row_count, task_count, omitted)
    xlsx_path = u''
    inventory_summary = u''
    if mode != 'instances':
        totals = _task_totals(inventory['tasks'])
        tasks = inventory['tasks']
        monitor = [task for task in tasks if task['category'] != u'智能扫描']
        metric_pairs = 0
        alert_configured = 0
        alert_active = 0
        for task in monitor:
            metric_pairs += len(task['metrics'])
            configured, active_count, _rules = _task_alert_stats(task)
            alert_configured += configured
            alert_active += active_count
        sheet_list = _inventory_sheets(inventory)
        xlsx_path = _write_xlsx(_output_path('xlsx'), sheet_list)
        inventory_summary = (u'监控任务盘点：任务=%d（启用=%d），资源类型=%d，采集对象=%d，采集成功率=%s，'
                             u'配置指标=%d，指标配置告警=%d（生效=%d），告警规则=%d（启用=%d），读取失败=%d项，Excel=%s') % (
            len(monitor), len([task for task in monitor if task['enabled']]), len(_inventory_models(inventory)),
            totals['targets'], _pct_text(_pct(totals['ok'], totals['targets'])), metric_pairs,
            alert_configured, alert_active, len(inventory['rules']),
            len([rule for rule in inventory['rules'] if rule['enabled']]), len(inventory['errors']), xlsx_path)
    parts = []
    if inventory_summary:
        parts.append(inventory_summary)
    if mode != 'tasks':
        parts.append(u'模型=%d，实例=%d，监控任务=%d，已监控=%d，失败/部分=%d，跳过=%d，CSV=%s' % (
            len(scope_models), row_count, task_count, monitored, failing, omitted, csv_path))
    summary = u'；'.join(parts)
    LOGGER.info('[main] done mode=%s elapsed=%.1fs', mode, time.time() - started)
    _emit([('xlsx_path', xlsx_path), ('csv_path', csv_path), ('summary', summary)])
    return 0


def _emit(outputs):
    """回吐输出：有平台 SDK 走 PutStr（outputDefs 声明的 id）；本地命令行没有 SDK 时打印一行 JSON 到标准输出。"""
    outputs = [(key, value) for key, value in outputs if value]
    if u'PutStr' in globals():
        for key, value in outputs:
            put_str(key, value)
        return
    print(_output_text(json.dumps(dict(outputs), ensure_ascii=True)))


_HELP_TEXT = u'''
参数（平台入参与命令行通用；命令行写法 --name=value 或 --name value）：
  --cmdb_models           CMDB_MODEL@EASYOPS 模型多选，多个用逗号分隔；也兼容直接传模型 ID。
                          可选，默认全部。只盘点这些模型（含子模型）下的任务。
  --report_mode           报告范围：全部（默认）/ 仅任务盘点Excel / 仅实例状态CSV
  --metric_ingest_check   指标数据入库核查：关闭（默认）/ 开启
  --ingest_window_hours   入库核查统计窗口（小时），默认 24；平台入参是枚举 24/168/720，命令行可传 1~8760
  --output_dir            Excel 与 CSV 的输出目录，默认系统临时目录（沙箱为 /tmp）
  --instance_limit        每个模型最多写入 CSV 的实例行数，默认 0（全量）
  --log_level             日志级别，默认 ERROR；排障用 DEBUG
  -h, --help              显示本帮助
  --version               显示版本

示例：
  # 盘点全部监控任务并输出 Excel，同时输出实例状态 CSV
  python monitor_status_check.py
  # 只输出任务盘点 Excel，开启入库核查，窗口 7 天，指定输出目录
  python monitor_status_check.py --report_mode=仅任务盘点Excel --metric_ingest_check=开启 --ingest_window_hours=168 --output_dir=/tmp
  # 只看 HOST 及其子模型的实例监控状态（1.1.19 的用法，输出 CSV）
  python monitor_status_check.py --report_mode=仅实例状态CSV --cmdb_models=HOST --log_level=DEBUG
'''


def _print_help():
    print(_output_text(__doc__))
    print(_output_text(u'版本：%s' % VERSION))
    print(_output_text(_HELP_TEXT))


def _cli_arguments():
    return [_text(argument) for argument in sys.argv[1:]]


if __name__ == '__main__':
    arguments = _cli_arguments()
    if '-h' in arguments or '--help' in arguments:
        _print_help()
        sys.exit(0)
    if '--version' in arguments:
        print(_output_text(u'monitor_status_check %s' % VERSION))
        sys.exit(0)
    try:
        sys.exit(main())
    except Exception as error:
        LOGGER.exception('monitor status check failed: %s', _log_text(_exception_text(error)))
        _emit([('summary', u'执行失败：%s' % _exception_text(error))])
        sys.exit(1)
