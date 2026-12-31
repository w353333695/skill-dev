#!/usr/bin/env python
# -*- coding: utf-8 -*-
u"""EasyOps 工具：告警策略积木导入。

功能：
    把「告警策略积木」文本导入平台。积木是平台上可以独立存在、可以被告警规则绑定的策略实例：
    导入后，在「告警规则」的编辑页点「添加策略 → 绑定已有策略」，按名称就能选到它们。
    一段文本里可以写多个积木，用单独一行的 --- 分隔；直接粘贴多行文本即可，不需要上传文件。

    支持的积木类型（type 的取值）：
        target          监控目标      哪些资源参与告警（CMDB_INSTANCES_STRATEGY）。模型级
        condition       告警条件      指标阈值 / 且条件、事件信息模板、处理建议（ALERT_CONDITION_STRATEGY）。套件级
        enrich          指标丰富      告警时带出同一资源的相关指标（ALERT_METRIC_FILL_STRATEGY，fillType=metric）。套件级
        resource        资源信息丰富  把 CMDB 属性或关系取成告警维度（ALERT_METRIC_FILL_STRATEGY，fillType=resourceInfo）。模型级
        notify          通知策略      按告警等级配通知方式与通知人（ALERT_NOTIFY_STRATEGY）。模型级
        notify_group    通知组        通知人的命名模板：资源负责人、关联资源负责人、指定人（_EVENT_NOTIFY_GROUP_STRATEGY）
        rule            告警规则      把上面几类积木按名称组合成一条规则（ALERT_RULE）

    积木文本的写法：一行一个「键: 值」；缩进表示从属；「- 」开头是列表项；「|」后面缩进的是多行文本；# 是注释。

        #==== 监控目标：只监控 agent 状态正常的主机 ====
        type: target
        name: 主机-agent状态正常
        object_id: HOST
        scope: search            # all 全部实例 | search 按条件筛选 | constant 指定实例
        query:
          _agentStatus: 正常

        ---
        #==== 告警条件：路由器监控套件的常规阈值 ====
        type: condition
        name: 路由器监控-常规阈值
        object_id: ROUTER@ONEMODEL
        kit: 路由器监控           # 套件名：只作标记，不写入平台
        operator: or             # or 任一条件命中 | and 全部条件同时命中
        interval: 60             # 告警收敛（分钟），0 不收敛
        event_template: |        # 事件信息模板；不写 = 平台默认「指标名: 值 方向 阈值」
          {{metricName}} 为 {{metricValue}}，{{metricDirection}} 阈值 {{metricThreshold}}
        recover_template: |      # 告警解除信息模板：写法与事件信息模板相同——解除时方向词自动变成「不大于 / 不小于」
          {{metricName}} 为 {{metricValue}}，{{metricDirection}} 阈值 {{metricThreshold}}，已恢复
        suggestion: |            # 告警处理建议（纯文本，显示在事件详情里）
          1. 登录设备，查看 CPU 占用最高的进程
        conditions:
          - metric: snmp_netware_cpu_utilization
            comparator: bigger_than
            thresholds: [info=60, warning=70, critical=90]
            window: 3            # 判断窗口：取最近 N 个点
            count: 3             # 命中个数
            recover: 1           # 连续 N 个点不命中则自动解除；0 不自动解除
          - metric: snmp_netware_fan_status
            comparator: diff     # 突增突降；阈值写 [变化值, 变化率]，两个 null = 任意变化
            thresholds: [warning=[null, null], critical=[null, null]]
            count: 1
            recover: 0

        ---
        #==== 指标丰富：内存使用率告警时带出内存相关指标 ====
        type: enrich
        name: 主机监控-内存告警丰富
        object_id: HOST
        kit: 主机监控
        filter:                  # 哪个告警指标触发丰富；不写 = 该资源的全部告警
          - key: metricName
            comparator: eq
            value: system_memory_actual_used_pct
        metrics: [system_memory_total, system_memory_actual_used_bytes]

        ---
        #==== 资源信息丰富：告警带出操作系统类型与所属系统名称 ====
        type: resource
        name: 主机-操作系统与所属系统
        object_id: HOST          # 模型级：同一个模型上的套件共用
        fields:                  # 每项 = id（丰富出来的告警维度 ID，通知模板里 alertDims|mvalue:'<id>' 取）+ path（取值路径）
          - id: osSystem
            path: osSystem      # 实例自身的属性
            label: 操作系统类型
          - id: systemName
            path: serviceSets.system.name   # 关系路径：主机.服务集.系统.名称
            label: 所属系统

        ---
        #==== 通知策略：主机告警通知给所属系统的运维负责人 ====
        type: notify
        name: 主机-通知系统运维负责人
        object_id: HOST
        configs:
          - level: warning
            methods: [email]     # 通知方式：取值以平台「通知方式」里启用的为准
            relations: [serviceSets.system.owner]   # 沿 CMDB 关系找人：主机.服务集.系统.运维负责人
          - level: critical
            methods: [email]
            relations: [serviceSets.system.owner]
            groups: [主机负责人]  # 通知组的名称
        content_template: |
          {{time|ts2str:'%H:%M'}}发生{{levelName}}告警
          告警资源：{{target}}
          告警信息：{{originContent}}

        ---
        #==== 通知组：资源自身的负责人 ====
        type: notify_group
        name: 主机负责人
        object_id: HOST          # 不写 = 所有模型都能用
        self_fields: [owner]     # 本模型上指向用户 / 用户组的关系

        ---
        #==== 告警规则：把积木组合起来 ====
        type: rule
        name: 主机告警
        object_id: HOST
        priority: 100
        targets: [主机-agent状态正常]
        conditions: [主机监控-内存使用率]
        enrich: [主机监控-内存告警丰富]
        notifies: [主机-通知系统运维负责人]

    全部字段与取值见 skill api-orchestrator 的 platforms/easyops/formats/alert-kit/alert-policy-pieces.yaml。

入参：
    action       操作类型：预览 / 导入 / 导出（必填）。
                 预览 = 只校验文本、查平台现状，列出每个积木会「新建 / 不变 / 更新」，不写任何数据；
                 导入 = 按预览的结果写入；
                 导出 = 把平台上已有的策略导出成同样格式的积木文本。
    policies     积木文本：预览、导入时必填，直接粘贴多行文本（可以有多段）。
    object_id    资源模型 ID（如 HOST）。导出时只导这个模型的积木，留空 = 全部；预览、导入时不用。
    overwrite    导入时平台上已有同名积木而内容不同：是（默认）= 更新成文本里的内容；否 = 保持平台现状，并在报告里列出差异。

做什么（预览与导入）：
    1. 解析并校验整段文本。任何一处有错都不会写入（退出码 2），报告里给出位置与改法。
    2. 按模型读出平台上已有的策略，逐个积木比对：名称相同且内容相同 = 不变；名称相同而内容不同 = 更新；
       平台上没有 = 新建。通知策略里的通知组名称、规则积木里的积木名称，在这一步换成平台上的实例 ID。
    3. 导入时按「通知组 → 监控目标 → 告警条件 → 指标丰富 / 资源信息丰富 → 通知策略 → 规则」的顺序写入，
       走事件中心和告警服务自己的接口（有重名检查，并同步评估引擎的规则状态）。新建的规则默认不启用。
    4. 更新已有策略时只改积木表达的内容；积木不涉及的设置（告警升级、屏蔽时间、规则上绑定的
       分组 / 屏蔽 / 抑制策略等）保持平台现状。

注意：
    · 积木的名称在同一模型内不能重复，它在「绑定已有策略」的下拉框里直接显示。套件级的积木名称要带套件名，
      模型级的带模型名：同一个模型有多个套件时才分得清。
    · 阈值写指标自身单位的值（与采集指标定义里的单位一致），不是页面上的显示值。
      例如指标单位是 percent(1)、页面显示 1% 时，这里写 0.01。
    · 模板语法错误平台不会拦截，会把错误文本当成通知内容发出去。本工具入库前会检查括号配对、过滤器名和变量名，
      有疑问的列在报告的「提醒」里，请核对。
    · 通知方式（methods）的取值来自当前环境已启用的通知方式，本工具不核对；写错时这一档通知不会发出。
    · 导入会在事件列表里留下「新建 / 修改了…策略」的系统事件。
    · 本工具不删除任何策略。要删除请在「告警规则」页面上操作。

输出：
    PutStr("summary", ...)    第一行是结论和计数
    PutStr("report", ...)     明细：每个积木的结果、差异、错误原文与改法、提醒
    PutStr("exported", ...)   导出的积木文本（操作类型 = 导出时）
    有错误时，原因同时写进标准错误日志（平台执行详情里的「脚本输出」）。
    日志默认只输出错误；设环境变量 EASYOPS_LOG_LEVEL=DEBUG 可看到每次请求。

运行环境：EasyOps 沙箱（内置 agent 执行，Python 2.7）/ 本地 Python 3。依赖：只用标准库。

接口调用（都是内部 API：请求头 org / user / Host，不需要登录 Cookie，不访问前端网关）：
    CMDB 服务（默认端口 8079）：读已有的策略实例
    事件中心（默认端口 12006）：写监控目标 / 告警条件 / 告警丰富 / 通知策略 / 规则；请求头另带 giraffe-contract-name
    告警服务（默认端口 8131）：写通知组
    地址取 agent 配置文件 conf.yaml 里的平台主机加各自的默认端口；读不到时取环境变量
    EASYOPS_CMDB_BACKEND_URL / EASYOPS_EVENT_CENTER_BACKEND_URL / EASYOPS_ALERT_SERVICE_BACKEND_URL；
    组织号取同一配置文件的 base.client_id，读不到时取 EASYOPS_ORG。

命令行（本地调试用；平台执行时不经过这里）：
    python alert_policy_tool.py --action 预览|导入|导出 [--text-file 文件 | --stdin] [--object-id HOST] [--overwrite 是|否]
                                   [--base-url http://平台IP] [-h | --help] [--version]
    积木文本也可以放在环境变量 EASYOPS_TOOL_POLICIES 里，或用 --policies "<文本>" 传入。
    --base-url 只用于本地调试：给出平台地址后，三个服务按默认端口拼出来。

退出码：
    0  成功：预览没有错误 / 导入没有失败项 / 导出完成
    1  导入有失败项（其余已写入）：看报告里的明细
    2  没有写入任何数据就结束：文本有错、环境不通、预览时有错、没有积木
"""
import copy
import json
import logging
import os
import platform
import re
import sys
import time
import traceback
from collections import OrderedDict

if sys.version_info[0] == 2:
    import httplib as _http_client
else:
    import http.client as _http_client

try:
    import ssl
except ImportError:                 # pragma: no cover - 极简环境
    ssl = None

IS_PY2 = sys.version_info[0] == 2
if IS_PY2:
    _STRING_TYPES = (str, unicode)   # noqa: F821

    class _Quoted(unicode):          # noqa: F821
        u"""带引号写的字符串：不做 null / true / 数字 的解释。"""
else:
    _STRING_TYPES = (str,)

    class _Quoted(str):
        pass

TOOL_NAME = u'告警策略积木导入'
TOOL_VERSION = '1.0.5'
HOST_HEADER = 'admin.easyops.local'
PORTS = {'cmdb': 8079, 'event': 12006, 'alert': 8131}
CONTRACT_PREFIX = 'easyops.api.event_center.alert_rule.'
HTTP_TIMEOUT = 60
NAME_MAX_LENGTH = 36                 # 页面上策略名称的长度上限
PAGE_SIZE = 2000
AGENT_CONF_PATH = (r'C:\easyOps\agent\conf\conf.yaml' if platform.system().lower() == 'windows'
                   else '/usr/local/easyops/agent/conf/conf.yaml')
PARAMS = ('action', 'policies', 'object_id', 'overwrite')
ACTION_PREVIEW, ACTION_IMPORT, ACTION_EXPORT = u'预览', u'导入', u'导出'
ACTIONS = (ACTION_PREVIEW, ACTION_IMPORT, ACTION_EXPORT)
YES_NO = (u'是', u'否')
OBJECT_ID_PATTERN = re.compile(r'^[a-zA-Z_][0-9a-zA-Z_]{0,46}(@[A-Z]{1,16})?$')

# ---------------------------------------------------------------------------
# 积木类型 → 平台模型与事件中心接口（按事件中心的流程定义 event_center-PF 逐个核对）
# ---------------------------------------------------------------------------
KINDS = OrderedDict([
    ('notify_group', OrderedDict([
        ('title', u'通知组'), ('model', '_EVENT_NOTIFY_GROUP_STRATEGY'), ('service', 'alert'),
        ('create_path', '/api/v1/notify_group_strategy'), ('update_path', '/api/v1/notify_group_strategy/'),
        ('delete_type', ''),
        ('fields', ['instanceId', 'name', 'objectId', 'description', 'receiverFields', 'receiverPathList',
                    'extendReceivers', 'extendReceiverGroups']),
    ])),
    ('target', OrderedDict([
        ('title', u'监控目标'), ('model', 'CMDB_INSTANCES_STRATEGY'), ('service', 'event'),
        ('create', 'CreateCmdbInstancesStrategy'), ('create_path', '/api/v1/cmdb_instances_strategy'),
        ('update', 'UpdateCmdbInstancesStrategy'), ('update_path', '/api/v1/cmdb_instances_strategy'),
        ('delete_type', 'cmdbInstancesStrategy'),
        ('fields', ['instanceId', 'name', 'objectId', 'instances', 'appSystemId', 'serviceSetId', 'extendPath']),
    ])),
    ('condition', OrderedDict([
        ('title', u'告警条件'), ('model', 'ALERT_CONDITION_STRATEGY'), ('service', 'event'),
        ('create', 'CreateAlertConditionStrategy'), ('create_path', '/api/v1/alert_condition_strategy'),
        ('update', 'UpdateAlertConditionStrategy'), ('update_path', '/api/v1/alert_condition_strategy'),
        ('delete_type', 'alertConditionStrategy'),
        ('fields', ['instanceId', 'name', 'objectId', 'conditionType', 'version', 'description', 'conditionsOperator',
                    'alertInterval', 'alertTimeout', 'multiConditions', 'templates', 'suggestion', 'effectiveTime',
                    'upgradeCondition', 'eventFilterType', 'eventFilterQuery', 'source', 'alertCount', 'detectWindow',
                    'recoverCount', 'granularity', 'andConditions', 'blockTime']),
    ])),
    ('fill', OrderedDict([
        ('title', u'告警丰富'), ('model', 'ALERT_METRIC_FILL_STRATEGY'), ('service', 'event'),
        ('create', 'CreateAlertMetricFillStrategy'), ('create_path', '/api/v1/alert-rule/alert-metric-fill-strategy'),
        ('update', 'UpdateAlertMetricFillStrategy'), ('update_path', '/api/v1/alert-rule/alert-metric-fill-strategy/'),
        ('delete_type', 'alertMetricFillStrategy'),
        ('fields', ['instanceId', 'name', 'objectId', 'description', 'fillType', 'type', 'relatedResourceId', 'metrics',
                    'metricDims', 'order', 'limit', 'fields', 'match', 'eventFilterType', 'eventFilterQuery']),
    ])),
    ('notify', OrderedDict([
        ('title', u'通知策略'), ('model', 'ALERT_NOTIFY_STRATEGY'), ('service', 'event'),
        ('create', 'CreateAlertNotifyStrategy'), ('create_path', '/api/v1/alert_notify_strategy'),
        ('update', 'UpdateAlertNotifyStrategy'), ('update_path', '/api/v1/alert_notify_strategy'),
        ('delete_type', 'alertNotifyStrategy'),
        ('fields', ['instanceId', 'name', 'objectId', 'description', 'repeatInterval', 'eventFilterType',
                    'eventFilterQuery', 'effectiveTime', 'notifyConfigs', 'templates']),
    ])),
    ('rule', OrderedDict([
        ('title', u'告警规则'), ('model', 'ALERT_RULE'), ('service', 'event'),
        ('create', 'CreateAlertRule'), ('create_path', '/api/v1/alert-rule/alert-rule'),
        ('update', 'UpdateAlertRule'), ('update_path', '/api/v1/alert-rule/alert-rule/'), ('delete_type', ''),
        ('fields', ['instanceId', 'name', 'objectId', 'monitorResourceName', 'enabled', 'priority', 'description',
                    'disabledStrategies', 'cmdb_instances_strategies', 'alert_condition_strategies',
                    'alert_group_strategies', 'alert_metric_fill_strategies', 'alert_notify_strategies',
                    'alert_notify_block_strategies', 'alert_notify_inhibit_strategies', 'whiteList',
                    'appSystemId', 'serviceSetId']),
    ])),
])
WRITE_ORDER = ('notify_group', 'target', 'condition', 'fill', 'notify', 'rule')
# 文本里的 type 写法（中英都认）→ (内部类型, 导出时写的类型名)
TYPE_ALIASES = OrderedDict([
    ('target', 'target'), (u'监控目标', 'target'),
    ('condition', 'condition'), (u'告警条件', 'condition'),
    ('enrich', 'fill'), (u'指标丰富', 'fill'),
    ('resource', 'fill'), (u'resource_fill', 'fill'), (u'资源信息丰富', 'fill'),
    ('notify', 'notify'), (u'通知策略', 'notify'),
    ('notify_group', 'notify_group'), (u'通知组', 'notify_group'),
    ('rule', 'rule'), (u'规则', 'rule'), (u'告警规则', 'rule'),
])
FILL_TYPE_NAMES = {'metric': 'enrich', 'resourceInfo': 'resource'}
OPERATORS = ('or', 'and')
LEVELS = ('info', 'warning', 'critical', 'emergency')
SCALAR_COMPARATORS = ('bigger_than', 'smaller_than', 'equal', 'unequal', 'include', 'exclude')
DIFF_COMPARATORS = ('diff', 'diff_day')
EMPTY_COMPARATORS = ('is_empty', 'not_empty')
PREDICT_COMPARATORS = ('predict_bigger_than', 'predict_smaller_than', 'predict_exclude')
COMPARATORS = SCALAR_COMPARATORS + DIFF_COMPARATORS + EMPTY_COMPARATORS + PREDICT_COMPARATORS
SCOPES = ('all', 'search', 'constant')
DIM_COMPARATORS = ('equal', 'unequal', 'include', 'exclude', 'regex')
FILTER_COMPARATORS = ('eq', 'in', 'nin', 'ne', 'contain', 'containAny', 'containAll', 'notContainAll', 'gt', 'lt',
                      'gte', 'lte')
FILTER_KEYS = ('metricName', 'source', 'originContent', 'ingestionContent', 'level', 'objectId', 'instanceId', 'target',
               'ruleId', 'content', 'field.content')
EVENT_FILTER_TYPES = ('all', 'query', 'group')
FILL_SOURCES = ('instance', 'relation')
OFFLINE_KEYS = ('kit', 'kit_version', 'source')       # 只留在积木里、不写进平台的键
# 规则上的关系字段 → 积木里的键 → 被引用积木的内部类型（None = 积木不表达，更新时保持平台现状）
RULE_RELATIONS = (('cmdb_instances_strategies', 'targets', 'target'),
                  ('alert_condition_strategies', 'conditions', 'condition'),
                  ('alert_metric_fill_strategies', 'enrich', 'fill'),
                  ('alert_notify_strategies', 'notifies', 'notify'),
                  ('alert_group_strategies', None, None), ('alert_notify_block_strategies', None, None),
                  ('alert_notify_inhibit_strategies', None, None))
EMPTY_FILTER = {'type': 'filter', 'filter': {'conditionGroup': [{'conditionList': []}]}}
DEFAULT_EFFECTIVE_TIME = {'type': 'static', 'static': {'dayOfWeek': [1, 2, 3, 4, 5, 6, 0],
                                                       'dayStartTime': '00:00:00', 'dayEndTime': '23:59:59'}}
DIFF_PARAMS = OrderedDict([('offset', 0), ('window', 8)])      # 突增突降 / 日同比的两个必填参数；hub 模板一直用这组值
# 可选键：积木里写了才比较、才覆盖；没写时新建用平台默认值、更新保持平台现状
OPTIONAL_KEYS = {
    'notify_group': ('description',),
    'target': ('description', 'app_system_id', 'service_set_id'),
    'condition': ('description', 'effective_time', 'event_template', 'recover_template', 'suggestion'),   # 后三个：不写时新建用平台默认、更新保留平台现状
    'fill': ('description',),
    'notify': ('description', 'effective_time', 'subject_template', 'content_template', 'recover_subject_template', 'recover_content_template'),
    'rule': ('description', 'priority', 'enabled'),
}
# 各类型的键与输出顺序（kit / kit_version / source 是离线标记，排在最前）
FIELD_ORDER = OrderedDict([
    ('notify_group', ('self_fields', 'paths', 'users', 'groups')),
    ('target', ('scope', 'query')),
    ('condition', ('operator', 'interval', 'timeout', 'window', 'count', 'recover', 'granularity', 'event_filter',
                   'event_filter_conditions', 'event_template', 'recover_template', 'suggestion', 'conditions')),
    ('fill', ('event_filter', 'source', 'related_resource', 'filter', 'metrics', 'dims', 'order', 'limit')),
    ('notify', ('interval', 'event_filter', 'configs')),
    ('rule', ('targets', 'conditions', 'enrich', 'notifies')),
])      # 突增突降 / 日同比在旧版接口里必填的两个参数；hub 模板的「或」策略一直用这组值
# 事件信息 / 解除信息模板里能用的变量（告警通道渲染事件信息时放进上下文的键）
EVENT_TEMPLATE_VARS = ('metricName', 'metricValue', 'metricThreshold', 'thresholdValue', 'metricDirection',
                       'metricAverageValue', 'diffValue', 'diffThresholdValue', 'diffRate', 'diffRateThreshold',
                       'collectorJob', 'alertDims', 'easyops_ip', 'metrics', 'forloop')
# 通知内容模板的变量：事件上下文里的键与通知模板专有键；以 TEMPLATE_VAR_PREFIXES 开头的是自定义变量，不提醒
TEMPLATE_VARS = [
    'eventId', 'alertId', 'ruleId', 'ruleName', 'alertRuleId', 'alertRuleVersion', 'strategyType', 'time', 'timestamp',
    'startTime', 'duration', 'notifyTime', 'level', 'levelName', 'alert_level', 'source', 'sourceName', 'objectId',
    'instanceId', 'target', 'alert_target', 'type', 'isRecover', 'recoverType', 'isNotify', 'isGroup', 'status',
    'originContent', 'content', 'subject', 'originTitle', 'metricName', 'metricDisplayName', 'metricValue', 'alert_value',
    'metricUnit', 'unit', 'alertThreshold', 'metricThreshold', 'alert_threshold', 'metricThresholdValue',
    'metricThresholdComparator', 'objectMetricName', 'alertMetrics', 'alertDims', 'alert_dims', 'dimDisplayNameMap',
    'metrics', 'collectorJob', 'instance', 'field', 'relatedMetricData', 'alertReceivers', 'alertReceiverUserGroupIds',
    'org', 'alertCount', 'notify', 'ingestionContent', 'easyops_ip', 'countEvent', 'countRecoverEvent', 'origin',
    'groupInfo', 'forloop',
]
TEMPLATE_VAR_PREFIXES = ('instance.', 'alertDims.', 'metrics.', 'groupInfo.', 'notify.', 'field.', 'origin.', 'forloop.')
# 过滤器：平台注册的 + 模板引擎（pongo2）内置的。清单外的过滤器执行时会报错，错误文本会被当成通知内容发出
TEMPLATE_FILTERS = [
    'mjoin', 'ts2str', 'mvalue', 'count', 'count_is', 'index', 'jsonpath', 'value', 'unique', 'render_related_metric',
    'duration_format', 'setkey', 'setvalue', 'exclude', 'showname', 'integer',
    'add', 'addslashes', 'capfirst', 'center', 'default', 'dictsort', 'divisibleby', 'escapejs', 'first', 'floatformat',
    'get_digit', 'iriencode', 'join', 'last', 'length', 'length_is', 'linebreaks', 'linebreaksbr', 'linenumbers',
    'ljust', 'lower', 'make_list', 'rjust', 'slice', 'stringformat', 'striptags', 'title', 'truncatechars',
    'truncatewords', 'unordered_list', 'upper', 'urlize', 'wordcount', 'safe', 'escape', 'date', 'timeuntil',
    'filesizeformat', 'random', 'sort', 'toJSON', 'fromJSON', 'bool', 'int', 'float', 'string', 'list',
]


class PieceError(Exception):
    u"""文本里的一处错误：where 是位置，hint 是改法。"""

    def __init__(self, message, where=u'', hint=u''):
        Exception.__init__(self, message)
        self.message = message
        self.where = where
        self.hint = hint


class GuardError(Exception):
    u"""参数或环境错误：没有写入任何数据。消息直接给使用者看。"""

    def __init__(self, message):
        Exception.__init__(self, message)
        self.message = message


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
        if isinstance(value, unicode):   # noqa: F821
            return value
        if isinstance(value, str):
            try:
                return value.decode('utf-8')
            except Exception:
                return value.decode('utf-8', 'replace')
        try:
            return unicode(value)        # noqa: F821
        except Exception:
            return unicode(str(value), 'utf-8', 'replace')   # noqa: F821
    return str(value)


def _plain(value):
    u"""去掉 _Quoted 标记的字符串。"""
    return _text(value)


def _output_text(value):
    u"""输出用文本：PutStr 在 py2 agent 里要求 utf-8 bytes。"""
    text = _text(value)
    if IS_PY2 and isinstance(text, unicode):   # noqa: F821
        return text.encode('utf-8')
    return text


def _exception_text(error):
    return _text(getattr(error, 'message', None) or error)


def _json_bytes(value):
    u"""请求体用的 UTF-8 字节，保留中文。"""
    text = json.dumps(value, ensure_ascii=False)
    if not IS_PY2 or isinstance(text, unicode):   # noqa: F821
        return text.encode('utf-8')
    return text


def _loads(text):
    u"""解析 JSON；py2 下保持键顺序。"""
    return json.loads(text, object_pairs_hook=OrderedDict)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _pyvalue(raw):
    u"""积木里的一个标量 → Python 值。带引号写的一律当字符串；否则 null / true / false / 数字按字面解释。"""
    if isinstance(raw, _Quoted):
        return _plain(raw)
    value = _text(raw).strip()
    if value == 'null' or value == '~':
        return None
    if value == 'true':
        return True
    if value == 'false':
        return False
    if re.match(r'^-?\d+$', value):
        return int(value)
    if re.match(r'^-?\d+(\.\d+)?([eE][-+]?\d+)?$', value):
        return float(value)
    return _text(raw)


def _convert_tree(raw):
    u"""把解析器给出的结构里的标量全部转成 Python 值（监控目标的 query 这类自由结构用）。"""
    if isinstance(raw, list):
        return [_convert_tree(item) for item in raw]
    if isinstance(raw, dict):
        return OrderedDict([(key, _convert_tree(value)) for key, value in raw.items()])
    return _pyvalue(raw)


def _number(value, where, what):
    if _is_number(value):
        return value
    raise PieceError(u'%s 不是数字：%s' % (what, _text(value) or u'<空>'), where, u'写成数字，例如 60 或 0.01')


def _int_field(doc, key, default, where):
    if doc.get(key) is None:
        return default
    number = _number(_pyvalue(doc[key]), where, u'「%s」' % key)
    if number != int(number):
        raise PieceError(u'「%s」要是整数：%s' % (key, number), where, u'写成整数')
    return int(number)


def _choice_field(doc, key, default, allowed, where):
    if doc.get(key) is None:
        return default
    value = _text(_pyvalue(doc[key])).strip()
    if value not in allowed:
        raise PieceError(u'「%s」的取值不对：%s' % (key, value or u'<空>'), where, u'只能写其中之一：%s' % u' / '.join(allowed))
    return value


def _text_field(doc, key, where, default=u''):
    if doc.get(key) is None:
        return default
    return _plain(_pyvalue(doc[key]))


def _mapping_field(doc, key, where, default=None):
    if doc.get(key) is None:
        return OrderedDict() if default is None else default
    value = doc[key]
    if isinstance(value, dict):
        return value
    raise PieceError(u'「%s」要用缩进的下一层来写' % key, where, u'在「%s:」的下一行缩进两格写内容' % key)


def _list_field(doc, key, where, required=False):
    u"""列表字段：不写 → None（或必填时报错）；[] → []；否则必须是列表。"""
    value = doc.get(key)
    if value is None:
        if required:
            raise PieceError(u'缺少「%s」' % key, where, u'写上「%s:」，下一行缩进用「- 」列出每一项' % key)
        return None
    if not isinstance(value, list):
        raise PieceError(u'「%s」要写成列表' % key, where, u'每项一行、以「- 」开头；或写成一行 [a, b]')
    return value


def _string_list(raw, where, what):
    result = []
    for item in raw:
        text = _plain(_pyvalue(item)).strip()
        if text and text not in result:
            result.append(text)
    return result


def _check_object_id(value, where, what=u'「object_id」', allow_empty=False):
    text = _text(value).strip()
    if not text:
        if allow_empty:
            return u''
        raise PieceError(u'缺少%s' % what, where, u'写资源模型 ID，例如 HOST 或 ROUTER@ONEMODEL')
    if not OBJECT_ID_PATTERN.match(text):
        raise PieceError(u'%s 不是合法的模型 ID：%s' % (what, text), where,
                         u'字母或下划线开头，可带 @ONEMODEL 这样的后缀，例如 HOST、STORAGE@ONEMODEL')
    return text


class _Utf8Stream(object):
    u"""把日志流包一层：写入前统一成 utf-8，避免 py2 往 ascii 流写中文时报编码错误。"""

    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        self._stream.write(_output_text(text))

    def flush(self):
        self._stream.flush()


LOGGER = logging.getLogger('alert_policy_tool')


def _init_logger():
    raw = os.environ.get('EASYOPS_LOG_LEVEL') or os.environ.get('LOG_LEVEL') or 'ERROR'
    name = raw.strip().upper()
    if name == 'WARNING':
        name = 'WARN'
    if name not in ('DEBUG', 'INFO', 'WARN', 'ERROR'):
        name = 'ERROR'
    LOGGER.setLevel({'DEBUG': logging.DEBUG, 'INFO': logging.INFO, 'WARN': logging.WARNING}.get(name, logging.ERROR))
    if not LOGGER.handlers:
        handler = logging.StreamHandler(_Utf8Stream(sys.stderr))
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s [alert_policy_tool] %(message)s'))
        LOGGER.addHandler(handler)
    LOGGER.propagate = False


# ---------------------------------------------------------------------------
# 积木文本解析
#   受限的 YAML 写法：「键: 值」、缩进的子层、「- 」列表项、「|」多行文本、行内 [a, b] 与 {}；# 是注释
#   解析结果里标量都是字符串（带引号的是 _Quoted）；数字 / null / 布尔在各类型校验时再解释
# ---------------------------------------------------------------------------
_HEADER = re.compile(r'^#\s*={2,}\s*(.*?)\s*=*\s*$')
_KV = re.compile(r'^([^\s:#][^:]*?)\s*[:：](?:\s+(.*))?$', re.S)
_KV_TIGHT = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)[:：](.*)$', re.S)
_ITEM = re.compile(r'^-(?:\s+(.*))?$')


class _Line(object):
    __slots__ = ('number', 'raw', 'indent', 'body', 'kind')

    def __init__(self, number, raw):
        self.number = number
        self.raw = raw
        self.indent = len(raw) - len(raw.lstrip(' '))
        stripped = raw.strip()
        self.body = u''
        if stripped == '':
            self.kind = 'blank'
        elif stripped.startswith('#'):
            self.kind = 'comment'
        elif _ITEM.match(stripped):
            self.kind = 'item'
        else:
            self.kind = 'text'


def _strip_comment(text):
    u"""去掉行尾的「 # 注释」（引号里的 # 不算）。"""
    quote = None
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == quote:
                quote = None
        elif char in (u'"', u"'"):
            quote = char
        elif char == u'#' and index > 0 and text[index - 1].isspace():
            return text[:index].rstrip()
        index += 1
    return text.rstrip()


def _split_kv(body):
    u"""「键: 值」→ (键, 值文本)；不是键值行返回 None。值里可以再有冒号（只按第一个冒号切）。"""
    match = _KV.match(body)
    if match is None:
        match = _KV_TIGHT.match(body)
    if match is None:
        return None
    key = match.group(1).strip()
    if key == '':
        return None
    return key, (match.group(2) if match.group(2) is not None else u'')


def _inline_error(line, text, where):
    return PieceError(u'第 %d 行的值写错了：%s' % (line.number, _text(text)[:60]), where,
                      u'行内列表写成 [a, b]，元素之间用逗号分开，引号要成对；值里有逗号或方括号时加引号，或改用「|」块')


# 行内列表里的「名字=值」元素（如 thresholds: [info=60, warning=70]）：解析成两元列表 [名字, 值]
_PAIR = re.compile(r'([^\s,\[\]{}="\'=]+)=')


def _parse_inline(text, pos, in_list):
    u"""行内值：[a, b]、{}、「名字=值」、引号字符串、裸字符串。返回 (值, 新位置)。
    裸字符串在列表里读到逗号或右括号为止。"""
    while pos < len(text) and text[pos].isspace():
        pos += 1
    if pos >= len(text):
        return u'', pos
    char = text[pos]
    if char == '[':
        items, pos = [], pos + 1
        while True:
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos >= len(text):
                raise ValueError(u'no closing bracket')
            if text[pos] == ']':
                return items, pos + 1
            pair = _PAIR.match(text, pos)
            if pair:
                name, pos = pair.group(1), pair.end()
                value, pos = _parse_inline(text, pos, True)
                items.append([name, value])
            else:
                value, pos = _parse_inline(text, pos, True)
                items.append(value)
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos < len(text) and text[pos] == ',':
                pos += 1
            elif pos >= len(text) or text[pos] != ']':
                raise ValueError(u'comma expected')
    if char == '{':
        if text[pos:pos + 2] == '{}':
            return OrderedDict(), pos + 2
        raise ValueError(u'only empty {}')
    if char in (u'"', u"'"):
        end = text.find(char, pos + 1)
        if end < 0:
            raise ValueError(u'quote not closed')
        return _Quoted(text[pos + 1:end]), end + 1
    end = pos
    while end < len(text) and not (in_list and text[end] in (',', ']')):
        end += 1
    return _text(text[pos:end]).strip(), end


def _inline_value(line, text, where):
    try:
        value, pos = _parse_inline(text, 0, False)
        if text[pos:].strip():
            raise ValueError(u'trailing text')
    except ValueError:
        raise _inline_error(line, text, where)
    return value


def _documents(text):
    u"""整段文本 → [(标题, [_Line…])]。以 --- 或「#==== 标题」分隔；没有内容的段不算。"""
    text = _text(text).replace('\r\n', '\n').replace('\r', '\n')
    docs, title, lines = [], u'', []

    def flush():
        if any(line.kind not in ('blank', 'comment') for line in lines):
            docs.append((title, lines))
    for number, raw in enumerate(text.split('\n'), 1):
        stripped = raw.strip()
        header = _HEADER.match(stripped) if stripped.startswith('#') else None
        if stripped == '---' or header is not None:
            flush()
            lines = []
            title = u''                              # 新的一段：没有块头就不要沿用上一段的标题
            if header is not None:
                title = header.group(1)
            continue
        lines.append(_Line(number, raw))
    flush()
    return docs


def parse_text(text):
    u"""积木文本 → [(序号, 标题, 起始行号, OrderedDict)]。写错时抛 PieceError（带位置与改法）。"""
    result = []
    for index, (title, lines) in enumerate(_documents(text), 1):
        where = u'第 %d 个积木（%s）' % (index, title or u'没有块头标题')
        for line in lines:
            if '\t' in line.raw:
                raise PieceError(u'第 %d 行里有制表符（Tab）' % line.number, where, u'把制表符换成空格，缩进都用空格')
            if line.kind in ('item', 'text'):
                line.body = _strip_comment(line.raw.strip())
                if line.kind == 'text':
                    line.kind = 'kv' if _split_kv(line.body) is not None else 'text'
        first, _pos = _peek(lines, 0)
        if first is not None and first.indent != 0:
            raise PieceError(u'第 %d 行不该缩进：%s' % (first.number, first.body[:60]), where, u'积木的第一层键顶格写')
        doc, pos = _parse_mapping(lines, 0, 0, where)
        rest, _pos = _peek(lines, pos)
        if rest is not None:
            if rest.kind == 'item':
                raise PieceError(u'第 %d 行的列表项不知道属于哪个键：%s' % (rest.number, rest.body[:60]), where,
                                 u'列表项要写在某个空值键的下面，比它多缩进（或与它对齐）')
            raise PieceError(u'第 %d 行的缩进不对：%s' % (rest.number, rest.body[:60]), where,
                             u'每一层比上一层多缩进两个空格；列表项下面的键从「- 」后一格的位置对齐')
        result.append((index, title, lines[0].number if lines else 0, doc))
    return result


def _peek(lines, pos):
    u"""从 pos 起第一个非空、非注释的行及其下标；没有返回 (None, pos)。"""
    while pos < len(lines) and lines[pos].kind in ('blank', 'comment'):
        pos += 1
    return (lines[pos], pos) if pos < len(lines) else (None, pos)


def _parse_mapping(lines, pos, indent, where):
    u"""解析缩进为 indent 的「键: 值」行，直到遇到缩进更浅的行（或与它对齐的列表项）。返回 (OrderedDict, 新位置)。"""
    result = OrderedDict()
    while True:
        line, pos = _peek(lines, pos)
        if line is None or line.indent < indent:
            return result, pos
        if line.indent > indent:
            raise PieceError(u'第 %d 行缩进多了：%s' % (line.number, line.body[:60]), where,
                             u'同一层的键缩进要相同；只有上一层是空值键时才多缩进一层')
        if line.kind == 'item':
            return result, pos
        kv = _split_kv(line.body)
        if kv is None:
            raise PieceError(u'第 %d 行不是「键: 值」的写法：%s' % (line.number, line.body[:60]), where,
                             u'写成「键: 值」；多行的内容放到「|」块里，说明文字用 # 注释')
        key, value = kv
        if key in result:
            raise PieceError(u'第 %d 行：键「%s」出现了两次' % (line.number, key), where, u'同一个积木里每个键只写一次')
        value, pos = _read_value(lines, pos + 1, indent, value, where)
        result[key] = value
    return result, pos


def _read_value(lines, pos, indent, value, where):
    u"""键值行的值：空值键（内容在后面的行）/「|」多行文本 / 行内值。返回 (值, 新位置)。"""
    line = lines[pos - 1]
    if value == '':
        child, _child_pos = _peek(lines, pos)
        if child is None or child.indent < indent or (child.indent == indent and child.kind != 'item'):
            return None, pos
        if child.kind == 'item':
            return _parse_sequence(lines, pos, child.indent, where)
        return _parse_mapping(lines, pos, child.indent, where)
    if value in ('|', '|-', '|+'):
        return _parse_block(lines, pos, indent, value != '|-')
    return _inline_value(line, value, where), pos


def _parse_sequence(lines, pos, indent, where):
    u"""解析缩进为 indent 的「- 」列表项。返回 (列表, 新位置)。"""
    result = []
    while True:
        line, pos = _peek(lines, pos)
        if line is None or line.indent < indent:
            return result, pos
        if line.indent > indent or line.kind != 'item':
            raise PieceError(u'第 %d 行的缩进或写法不对：%s' % (line.number, line.body[:60]), where,
                             u'同一个列表里的项缩进要相同、都以「- 」开头；项里面的键从「- 」后一格的位置对齐')
        rest = _ITEM.match(line.body).group(1) or u''
        rest = rest.strip()
        pos += 1
        if rest == '':
            child, child_pos = _peek(lines, pos)
            if child is not None and child.indent > indent:
                raise PieceError(u'第 %d 行的列表项要写成「- 键: 值」' % line.number, where,
                                 u'把下一行的第一个键写到「- 」后面，其余键与它对齐')
            result.append(None)
            continue
        kv = None if rest[0] in '[{"\'' else _split_kv(rest)
        if kv is None:
            result.append(_inline_value(line, rest, where))
            continue
        # 「- 键: 值」：这一项是个映射，它的键从「- 」后面开始对齐
        inner = indent + (len(line.body) - len(line.body[1:].lstrip()))
        entry = OrderedDict()
        entry[kv[0]], pos = _read_value(lines, pos, inner, kv[1], where)
        more, pos = _parse_mapping(lines, pos, inner, where)
        for key, value in more.items():
            if key in entry:
                raise PieceError(u'第 %d 行：键「%s」出现了两次' % (line.number, key), where, u'同一个列表项里每个键只写一次')
            entry[key] = value
        result.append(entry)
    return result, pos


def _parse_block(lines, pos, indent, clip):
    u"""「|」多行文本：后面缩进比键深的行（含空行、注释行）原样收下，去掉公共缩进。clip 保留一个结尾换行，strip 不留。"""
    block = []
    while pos < len(lines):
        line = lines[pos]
        if line.kind != 'blank' and line.indent <= indent:
            break
        block.append(line)
        pos += 1
    base = min([item.indent for item in block if item.kind != 'blank'] or [0])
    rows = [(item.raw[min(item.indent, base):].rstrip() if item.kind != 'blank' else u'') for item in block]
    while rows and rows[-1] == u'':
        rows.pop()
    text = u'\n'.join(rows)
    if text.strip() == u'':
        return u'', pos
    return text + (u'\n' if clip else u''), pos


# ---------------------------------------------------------------------------
# 积木文本渲染（平台对象 → 积木时用；与上面的解析器互逆）
# ---------------------------------------------------------------------------
def _render_scalar(value):
    if value is None:
        return u'null'
    if isinstance(value, bool):
        return u'true' if value else u'false'
    if _is_number(value):
        return _text(value)
    text = _text(value)
    plain = (not isinstance(value, _Quoted) and text != u'' and text == text.strip()
             and not re.match(r'^(null|~|true|false|-?\d+(\.\d+)?([eE][-+]?\d+)?)$', text)
             and re.match(u'^[^\\s\"\'#\\[\\]{},&*!|>%@`?-][^#\"\\[\\]{},]*$', text)
             and u': ' not in text and not text.endswith(u':'))
    if plain:
        return text
    if u'"' in text and u"'" not in text:
        return u"'%s'" % text
    return u'"%s"' % text


def _render_inline(value):
    if isinstance(value, list):
        return u'[%s]' % u', '.join([_render_inline(item) for item in value])
    if isinstance(value, dict):
        if list(value.keys()) == [u'level', u'value']:      # 阈值的一档：写成 等级=值
            return u'%s=%s' % (value['level'], _render_inline(value['value']))
        return u'{}'
    return _render_scalar(value)


def _render_value(value):
    u"""一个值 → (第一行冒号后的文本, 其余行列表)。"""
    if isinstance(value, dict):
        if not value:
            return u'{}', []
        rows = []
        _render_mapping(value, rows, 0)
        return u'', rows
    if isinstance(value, list):
        if not value:
            return u'[]', []
        simple = True
        for item in value:
            if isinstance(item, (dict, list)) and not is_level_value(item):
                simple = False
            elif isinstance(item, _STRING_TYPES) and (u'\n' in item or item != item.strip()):
                simple = False
        if simple and len(_render_inline(value)) <= 100:
            return _render_inline(value), []
        rows = []
        _render_sequence(value, rows, 0)
        return u'', rows
    if isinstance(value, _STRING_TYPES) and u'\n' in value:
        # 多行文本：第一行的前导空格会被当成缩进，所以给每一行都补上同样多的空格
        rows = value.rstrip(u'\n').split(u'\n')
        lead = len(rows[0]) - len(rows[0].lstrip(u' '))
        if lead:
            rows = [u' ' * lead + row for row in rows]
        return (u'|' if value.endswith(u'\n') else u'|-'), rows
    text = _text(value)
    rendered = _render_scalar(value)
    if rendered[0] in (u'\"', u"'") and rendered[0] in rendered[1:-1]:
        return u'|-', [text]          # 引号里还有同样的引号：用「|」块写，块里的字符原样保留
    return rendered, []


def is_level_value(item):
    u"""阈值的一档：只有 level / value 两个键。"""
    return isinstance(item, dict) and list(item.keys()) == [u'level', u'value']


def _render_mapping(mapping, rows, indent):
    pad = u' ' * indent
    for key, value in mapping.items():
        head, tail = _render_value(value)
        rows.append(u'%s%s%s' % (pad, key, (u': ' + head) if head else u':'))
        rows.extend([pad + u'  ' + row if row else u'' for row in tail])


def _render_sequence(items, rows, indent):
    pad = u' ' * indent
    for item in items:
        if isinstance(item, dict) and item:
            head, tail = _render_value(item)
            rows.append(pad + u'- ' + tail[0].lstrip())
            rows.extend([pad + u'  ' + row if row else u'' for row in tail[1:]])
        else:
            rows.append(u'%s- %s' % (pad, _render_inline(item)))


def render_piece(fields):
    u"""积木的键值（OrderedDict，已按输出顺序排好）→ 文本，末尾带换行。"""
    rows = []
    _render_mapping(fields, rows, 0)
    return u'\n'.join(rows) + u'\n'


# ---------------------------------------------------------------------------
# 各类型的校验与规范化：解析器的原始键值 → 规范积木（Python 类型、带默认值、键按输出顺序）
# ---------------------------------------------------------------------------
_MISSING = object()
META_KEYS = ('type', 'name', 'object_id', 'kit', 'kit_version', 'source', 'description')
COMMON_KEYS = ('type', 'name', 'object_id') + OFFLINE_KEYS + ('description',)
ALLOWED_KEYS = dict((kind, COMMON_KEYS + fields) for kind, fields in FIELD_ORDER.items())
ALLOWED_KEYS['fill'] = COMMON_KEYS + FIELD_ORDER['fill'] + ('fields',)      # 指标丰富与资源信息丰富共用一个内部类型
for _kind in OPTIONAL_KEYS:
    ALLOWED_KEYS[_kind] = ALLOWED_KEYS[_kind] + OPTIONAL_KEYS[_kind]
# 资源信息丰富（fillType=resourceInfo）的键
RESOURCE_FIELDS = ('event_filter', 'fields')
FILL_ONLY_FIELDS = ('source', 'related_resource', 'filter', 'metrics', 'dims', 'order', 'limit')
# 渲染时省略的默认值（解析回来会补上，比较不受影响）
RENDER_DEFAULTS = {
    'condition': {'interval': 60, 'timeout': 0, 'event_filter': 'all', 'event_template': u'', 'recover_template': u'',
                  'suggestion': u''},
    'fill': {'event_filter': 'all', 'source': 'instance', 'related_resource': u'', 'filter': [], 'dims': [], 'order': [],
             'limit': -1},
    'notify': {'interval': 0, 'event_filter': 'all'},
    'notify_group': {'self_fields': [], 'paths': [], 'users': [], 'groups': []},
    'rule': {'targets': [], 'conditions': [], 'enrich': [], 'notifies': []},
    'target': {'query': OrderedDict()},
}
CONDITION_DEFAULTS = (('dims', []), ('mode', 'static'), ('params', OrderedDict()), ('unit', u''))




def _strip_meta(piece):
    u"""比较与渲染用的业务字段（去掉离线标记与内部键）。"""
    return OrderedDict([(key, value) for key, value in piece.items()
                        if key not in ('kind', 'type', 'name', 'object_id', 'index') + OFFLINE_KEYS and not key.startswith('_')])


def _effective_time(doc, where):
    u"""生效时间：all = 全周全天；否则写 type: static（days / start / end）或 type: calendar（calendar_id / day_of_calendar / period）。"""
    value = doc.get('effective_time')
    if value is None:
        return u'all'
    if isinstance(value, _STRING_TYPES) or isinstance(value, _Quoted):
        return _choice_field(OrderedDict([('effective_time', value)]), 'effective_time', u'all', ('all',), where)
    value = OrderedDict([(key, item) for key, item in value.items()])
    kind = _choice_field(value, 'type', None, ('static', 'calendar'), where)
    result = OrderedDict([('type', kind)])
    if kind == 'static':
        days = _string_list(_list_field(value, 'days', where) or ['1', '2', '3', '4', '5', '6', '0'], where, u'days')
        result['days'] = [_int_field(OrderedDict([('d', item)]), 'd', 0, where) for item in days]
        result['start'] = _text_field(value, 'start', where, u'00:00:00') or u'00:00:00'
        result['end'] = _text_field(value, 'end', where, u'23:59:59') or u'23:59:59'
    else:
        result['calendar_id'] = _text_field(value, 'calendar_id', where)
        result['day_of_calendar'] = _choice_field(value, 'day_of_calendar', u'working', ('working', 'off'), where)
        result['period'] = _choice_field(value, 'period', u'onWork', ('allDay', 'onWork', 'nonRest'), where)
    return result


def _effective_time_body(value):
    if value == u'all' or value is None:
        return json.loads(json.dumps(DEFAULT_EFFECTIVE_TIME))
    if value['type'] == 'static':
        return {'type': 'static', 'static': {'dayOfWeek': value['days'], 'dayStartTime': value['start'],
                                             'dayEndTime': value['end']}}
    return {'type': 'calendar', 'calendar': {'calendarId': value['calendar_id'],
                                             'dayOfCalendar': value['day_of_calendar'], 'period': value['period']}}


def _effective_time_extract(body):
    if not isinstance(body, dict):
        return u'all'
    if body.get('type') == 'static':
        static = body.get('static') or {}
        value = OrderedDict([('type', 'static'), ('days', list(static.get('dayOfWeek') or [])),
                             ('start', _text(static.get('dayStartTime'))), ('end', _text(static.get('dayEndTime')))])
        if sorted(value['days'] or []) == [0, 1, 2, 3, 4, 5, 6] and value['start'] == '00:00:00' and value['end'] == '23:59:59':
            return u'all'
        return value
    if body.get('type') == 'calendar':
        calendar = body.get('calendar') or {}
        return OrderedDict([('type', 'calendar'), ('calendar_id', _text(calendar.get('calendarId'))),
                            ('day_of_calendar', _text(calendar.get('dayOfCalendar')) or u'working'),
                            ('period', _text(calendar.get('period')) or u'onWork')])
    return u'all'


def _event_filter_body(value, conditions):
    if value != 'query':
        return json.loads(json.dumps(EMPTY_FILTER))
    return {'type': 'filter', 'filter': {'conditionGroup': [{'conditionList': [
        {'comparator': item['comparator'], 'keyPath': item['key'], 'value': item['value']} for item in conditions]}]}}


def _filter_conditions(doc, where):
    raw = _list_field(doc, 'filter', where) or _list_field(doc, 'event_filter_conditions', where) or []
    result = []
    for item in raw:
        if not isinstance(item, dict):
            raise PieceError(u'「filter」的每一项要写成「- 键: 值」', where, u'例如 - key: metricName')
        key = _choice_field(item, 'key', None, FILTER_KEYS, where)
        entry = OrderedDict([('key', key)])
        entry['comparator'] = _choice_field(item, 'comparator', 'eq', FILTER_COMPARATORS, where)
        if item.get('value') is None:
            raise PieceError(u'「filter」里 %s 这一项没有值' % key, where, u'写上 value: …')
        entry['value'] = _pyvalue(item['value'])
        result.append(entry)
    return result


def _normalize_target(doc, piece, where):
    piece['scope'] = _choice_field(doc, 'scope', 'all', SCOPES, where)
    query = _convert_tree(_mapping_field(doc, 'query', where))
    if piece['scope'] == 'all' and query:
        raise PieceError(u'scope 是 all 的时候不能同时写 query', where,
                         u'要按条件筛选就写 scope: search（all 配 query 时平台两个服务理解不一致）')
    if piece['scope'] != 'all' and not query:
        raise PieceError(u'scope 是 %s 时必须写 query' % piece['scope'], where,
                         u'search 写 CMDB 检索条件；constant 写 instanceId: {$in: [实例ID]}' if piece['scope'] == 'search'
                         else u'constant 写：\n        query:\n          instanceId:\n            $in: [实例ID]')
    piece['query'] = query


def _threshold_value(comparator, raw, level, where):
    what = u'「%s」这一档的阈值' % level
    if raw is _MISSING or raw is None:
            # 只写了等级、没写值：这一档不设阈值（页面上可以只给部分等级配阈值），不按这一档告警
        return [None, None] if comparator in DIFF_COMPARATORS else None
    if comparator in DIFF_COMPARATORS or comparator in PREDICT_COMPARATORS:
        if isinstance(raw, list):
            values = [_number(_pyvalue(item), where, what) if _pyvalue(item) is not None else None for item in raw[:2]]
            return (values + [None, None])[:2]
        return [_number(_pyvalue(raw), where, what), None]
    if comparator in EMPTY_COMPARATORS:
        return None
    value = _pyvalue(raw)
    if value is None:
        return None      # null：这一档不设阈值
    if isinstance(value, bool):
        raise PieceError(u'%s不是数字或文本' % what, where, u'数字直接写；文本值加引号，如 critical="up"')
    return value


def _thresholds(raw, comparator, where):
    result = []
    for item in raw:
        if isinstance(item, list):
            level, value = _text(item[0]).strip(), (item[1] if len(item) > 1 else _MISSING)
        elif isinstance(item, dict):
            level, value = _text(item.get('level')).strip(), item.get('value', _MISSING)
            if 'value' not in item:
                value = _MISSING
        else:
            level, value = _text(item).strip(), _MISSING
        if level not in LEVELS:
            raise PieceError(u'告警等级「%s」不对' % (level or u'<空>'), where, u'只能写 %s' % u' / '.join(LEVELS))
        entry = OrderedDict([('level', level)])
        entry['value'] = _threshold_value(comparator, value, level, where)
        result.append(entry)
    return result


def _condition(item, operator, where):
    if not isinstance(item, dict):
        raise PieceError(u'conditions 的每一项要写成「- 键: 值」', where, u'例如 - metric: 指标名')
    where = where
    metric = _text_field(item, 'metric', where).strip()
    if not metric:
        raise PieceError(u'有一个条件没有写 metric（指标名）', where, u'写别名指标名，如 snmp_netware_cpu_utilization')
    comparator = _choice_field(item, 'comparator', None, COMPARATORS, where)
    entry = OrderedDict([('metric', metric), ('comparator', comparator)])
    entry['thresholds'] = _thresholds(_list_field(item, 'thresholds', where, required=True) or [], comparator, where)
    if operator == 'or':
        for key, default in (('window', 3), ('count', 3), ('recover', 1)):
            entry[key] = _int_field(item, key, default, where)
    else:
        for key in ('window', 'count', 'recover'):
            if item.get(key) is not None:
                raise PieceError(u'条件关系是 and 时，「%s」写在策略层（与 conditions 对齐），不写在单个条件里' % key, where,
                                 u'把 %s 移到 conditions 的上一行' % key)
    dims = []
    for dim in (_list_field(item, 'dims', where) or []):
        if not isinstance(dim, dict):
            raise PieceError(u'dims 的每一项要写成「- 键: 值」', where, u'例如 - name: 端口名称')
        row = OrderedDict([('name', _text_field(dim, 'name', where).strip())])
        if not row['name']:
            raise PieceError(u'限定维度没有写 name', where, u'name 写维度名，如 port_name')
        row['comparator'] = _choice_field(dim, 'comparator', 'equal', DIM_COMPARATORS, where)
        row['values'] = [_pyvalue(value) for value in (_list_field(dim, 'values', where, required=True) or [])]
        if not row['values']:
            raise PieceError(u'限定维度 %s 没有写 values' % row['name'], where, u'values: [值1, 值2]')
        dims.append(row)
    entry['dims'] = dims
    entry['mode'] = _choice_field(item, 'mode', 'static', ('static', 'dynamic'), where)
    params = OrderedDict()
    if item.get('params') is not None:          # 不写就不带（存量套件的「且」策略里没有这两个参数）
        for key, value in _mapping_field(item, 'params', where).items():
            if key not in DIFF_PARAMS:
                raise PieceError(u'params 里不认识「%s」' % key, where, u'只能写 offset / window')
            params[key] = _number(_pyvalue(value), where, u'params.%s' % key)
    entry['params'] = params
    entry['unit'] = _text_field(item, 'unit', where)
    return entry


def _check_template(text, what, variables, where):
    u"""模板入库前的检查：括号与块标签成对是错误；清单外的变量、过滤器是提醒（平台不拦截模板错误）。"""
    warnings = []
    text = _text(text)
    for left, right in (('{{', '}}'), ('{%', '%}')):
        if text.count(left) != text.count(right):
            raise PieceError(u'%s里的 %s 和 %s 不成对' % (what, left, right), where, u'检查是否漏写了右边的括号')
    stack = []
    for tag in re.findall(r'{%\s*(\w+)', text):
        if tag in ('if', 'for', 'raw', 'filter', 'block', 'with', 'spaceless', 'autoescape'):
            stack.append(tag)
        elif tag in ('endif', 'endfor', 'endraw', 'endfilter', 'endblock', 'endwith', 'endspaceless', 'endautoescape'):
            if not stack or stack.pop() != tag[3:]:
                raise PieceError(u'%s里的块标签配不上：{%s' % (what, tag), where, u'每个 {% if %} / {% for %} 都要有对应的 {% endif %} / {% endfor %}')
    if stack:
        raise PieceError(u'%s里的 {%s … 没有结束标签' % (what, stack[-1]), where, u'补上 {% end%s %%}' % stack[-1])
    for body in re.findall(r'{{(.*?)}}', text, re.S):
        first = re.split(r'\|', body, 1)[0].strip().lstrip('(').strip()
        root = re.match(r'[\w.]+', first)
        if root and '.' not in root.group(0) and root.group(0) not in variables \
                and not re.match(r"^(not\s+|'|\"|\d)", first):
            warnings.append(u'%s用到的变量「%s」不在内置变量清单里，请确认它是自定义变量' % (what, root.group(0)))
    for name in re.findall(r'\|\s*([A-Za-z_][A-Za-z0-9_]*)', text):
        if name not in TEMPLATE_FILTERS:
            warnings.append(u'%s用到的过滤器「%s」不在已知清单里：执行出错时平台会把错误文本当成内容发出去，请核对' % (what, name))
    return warnings


def _normalize_condition(doc, piece, where):
    piece['operator'] = _choice_field(doc, 'operator', 'or', OPERATORS, where)
    piece['interval'] = _int_field(doc, 'interval', 60, where)
    piece['timeout'] = _int_field(doc, 'timeout', 0, where)
    if piece['operator'] == 'and':
        for key, default in (('window', 1), ('count', 1), ('recover', 0)):
            piece[key] = _int_field(doc, key, default, where)
        piece['granularity'] = _int_field(doc, 'granularity', 60, where)
    piece['event_filter'] = _choice_field(doc, 'event_filter', 'all', EVENT_FILTER_TYPES, where)
    piece['event_filter_conditions'] = _filter_conditions(doc, where)
    if piece['event_filter'] == 'query' and not piece['event_filter_conditions']:
        raise PieceError(u'event_filter 是 query 时要写过滤条件', where, u'写 filter 列表：- key: metricName')
    for key, label in (('event_template', u'事件信息模板'), ('recover_template', u'告警解除信息模板')):
        if doc.get(key) is not None:          # 可选键：不写时新建用平台默认、更新保留平台现状（1.0.2 及之前不写会把平台上的模板清空）
            piece[key] = _text_field(doc, key, where)
    if doc.get('suggestion') is not None:
        piece['suggestion'] = _text_field(doc, 'suggestion', where)
    raw = _list_field(doc, 'conditions', where, required=True) or []
    piece['conditions'] = [_condition(item, piece['operator'], where) for item in raw]
    if not piece['conditions']:
        raise PieceError(u'conditions 是空的', where, u'至少写一个条件')
    if piece['operator'] == 'and':
        metrics = [item['metric'] for item in piece['conditions']]
        if len(set(metrics)) != len(metrics):
            raise PieceError(u'and 条件里同一个指标出现了两次', where, u'平台对同一指标只保留一个条件：换成两个不同的指标')
        levels = [tuple(sorted([t['level'] for t in item['thresholds']])) for item in piece['conditions']]
        if len(set(levels)) != 1:
            raise PieceError(u'and 条件里各条件的告警等级不一致', where, u'and 的每个等级要求全部条件同时成立，各条件要写相同的等级')
    piece['_warnings'] = []
    for key, label in (('event_template', u'事件信息模板'), ('recover_template', u'告警解除信息模板')):
        piece['_warnings'].extend(_check_template(piece.get(key) or u'', label, EVENT_TEMPLATE_VARS, where))
    blank = [u'%s 的 %s' % (item['metric'], t['level']) for item in piece['conditions'] for t in item['thresholds']
              if t['value'] is None and item['comparator'] not in EMPTY_COMPARATORS]
    if blank:
        piece['_warnings'].append(u'这些等级没有写阈值，不会按它们告警（要告警就写成 等级=值）：%s' % u'、'.join(blank[:6]))


def _normalize_fill(doc, piece, where):
    fill_type = 'resourceInfo' if piece['type'] == 'resource' else 'metric'
    piece['event_filter'] = _choice_field(doc, 'event_filter', 'all', EVENT_FILTER_TYPES, where)
    other = RESOURCE_FIELDS[1:] if fill_type == 'metric' else FILL_ONLY_FIELDS
    wrong = [key for key in doc.keys() if key in other]
    if wrong:
        raise PieceError(u'%s 类型的积木不认识键：%s' % (piece['type'], u'、'.join(wrong)), where,
                         u'指标丰富写 metrics / filter / source；资源信息丰富写 fields')
    if fill_type == 'metric':
        piece['source'] = _choice_field(doc, 'source', 'instance', FILL_SOURCES, where)
        piece['related_resource'] = _text_field(doc, 'related_resource', where).strip()
        if piece['source'] == 'relation' and not piece['related_resource']:
            raise PieceError(u'source 是 relation 时必须写 related_resource', where, u'写监控配置里「关联资源」的 ID')
        piece['filter'] = _filter_conditions(doc, where)
        piece['metrics'] = _string_list(_list_field(doc, 'metrics', where, required=True) or [], where, u'metrics')
        if not piece['metrics']:
            raise PieceError(u'metrics 是空的', where, u'至少写一个要带出的指标名')
        piece['dims'] = _string_list(_list_field(doc, 'dims', where) or [], where, u'dims')
        piece['order'] = _convert_tree(_list_field(doc, 'order', where) or [])
        piece['limit'] = _int_field(doc, 'limit', -1, where)
    else:
        fields = []
        for item in (_list_field(doc, 'fields', where, required=True) or []):
            if not isinstance(item, dict):
                raise PieceError(u'fields 的每一项要写成「- 键: 值」', where, u'例如 - id: systemName')
            row = OrderedDict([('id', _text_field(item, 'id', where).strip())])
            row['path'] = _text_field(item, 'path', where).strip()
            if not row['id'] or not row['path']:
                raise PieceError(u'fields 里有一项缺少 id 或 path', where, u'id 是丰富出的维度 ID；path 是从告警实例出发的关系路径')
            row['label'] = _text_field(item, 'label', where).strip()
            fields.append(row)
        if not fields:
            raise PieceError(u'fields 是空的', where, u'至少写一个要丰富的字段')
        piece['fields'] = fields


def _normalize_notify(doc, piece, where):
    piece['interval'] = _int_field(doc, 'interval', 0, where)
    piece['event_filter'] = _choice_field(doc, 'event_filter', 'all', EVENT_FILTER_TYPES, where)
    configs = []
    for item in (_list_field(doc, 'configs', where, required=True) or []):
        if not isinstance(item, dict):
            raise PieceError(u'configs 的每一项要写成「- 键: 值」', where, u'例如 - level: warning')
        row = OrderedDict([('level', _choice_field(item, 'level', None, LEVELS, where))])
        if any(existing['level'] == row['level'] for existing in configs):
            raise PieceError(u'configs 里等级 %s 出现了两次' % row['level'], where, u'每个等级只写一项')
        for key in ('methods', 'groups', 'relations', 'users', 'user_groups'):
            row[key] = _string_list(_list_field(item, key, where) or [], where, key)
        configs.append(row)
    piece['configs'] = configs
    piece['_warnings'] = []
    for key, label in (('subject', u'告警标题模板'), ('content', u'告警内容模板'), ('recover_subject', u'解除标题模板'),
                       ('recover_content', u'解除内容模板')):
        if piece.get(key):
            piece['_warnings'].extend(_check_template(piece[key], label, TEMPLATE_VARS, where))
    if not any(row['methods'] for row in configs):
        piece['_warnings'].append(u'通知策略没有写任何通知方式（methods），平台上不会发出通知')
    if not piece.get('content_template') and not piece.get('recover_content_template'):
        piece['_warnings'].append(u'通知策略没有写告警 / 解除内容模板，通知内容会是空的')


def _normalize_notify_group(doc, piece, where):
    piece['self_fields'] = _string_list(_list_field(doc, 'self_fields', where) or [], where, u'self_fields')
    paths = []
    for item in (_list_field(doc, 'paths', where) or []):
        if not isinstance(item, dict):
            raise PieceError(u'paths 的每一项要写成「- 键: 值」', where,
                             u'例如 - dst: APP_SYSTEM@ONEMODEL 再缩进写 key 与 fields')
        row = OrderedDict([('dst', _check_object_id(_text(item.get('dst') or u'').strip(), where, u'paths 里的 dst'))])
        row['key'] = _text_field(item, 'key', where).strip()
        if not row['key']:
            raise PieceError(u'paths 里有一项没有写 key（反向查询键）', where,
                             u'用 CMDB 接口 object_relation_related_key（src=告警模型，dst=终点模型）取 reverseQueryKey')
        row['fields'] = _string_list(_list_field(item, 'fields', where, required=True) or [], where, u'fields')
        if not row['fields']:
            raise PieceError(u'paths 里有一项没有写 fields（终点模型上指向用户的关系）', where, u'例如 fields: [owner]')
        row['label'] = _text_field(item, 'label', where).strip()
        paths.append(row)
    piece['paths'] = paths
    piece['users'] = _string_list(_list_field(doc, 'users', where) or [], where, u'users')
    piece['groups'] = _string_list(_list_field(doc, 'groups', where) or [], where, u'groups')


def _normalize_rule(doc, piece, where):
    for key, title in (('targets', u'监控目标'), ('conditions', u'告警条件'), ('enrich', u'告警丰富'),
                       ('notifies', u'通知策略')):
        piece[key] = _string_list(_list_field(doc, key, where) or [], where, key)
    if doc.get('priority') is not None:
        piece['priority'] = _number(_pyvalue(doc['priority']), where, u'「priority」')
    if 'enabled' in piece:
        piece['enabled'] = _pyvalue(doc['enabled'])
        if not isinstance(piece['enabled'], bool):
            raise PieceError(u'「enabled」要是 true 或 false', where, u'写 enabled: false 或 enabled: true')
    piece['_warnings'] = []
    if not piece['conditions']:
        piece['_warnings'].append(u'规则没有绑定任何告警条件，不会产生告警')


NORMALIZERS = {'target': _normalize_target, 'condition': _normalize_condition, 'fill': _normalize_fill,
               'notify': _normalize_notify, 'notify_group': _normalize_notify_group, 'rule': _normalize_rule}


def normalize_piece(index, title, line0, doc):
    u"""解析器的一个积木 → (规范积木, 提醒列表)。"""
    where = u'第 %d 个积木「%s」' % (index, title or doc.get('name') or u'未命名')
    raw_type = _text(doc.get('type') or u'').strip()
    if raw_type not in TYPE_ALIASES:
        raise PieceError(u'type 的取值不对：%s' % (raw_type or u'<空>'), where,
                         u'只能写其中之一：%s' % u' / '.join([u'target 监控目标', u'condition 告警条件', u'enrich 指标丰富',
                                                        u'resource 资源信息丰富', u'notify 通知策略', u'notify_group 通知组',
                                                        u'rule 告警规则']))
    kind = TYPE_ALIASES[raw_type]
    for key in doc.keys():
        if key not in ALLOWED_KEYS[kind]:
            raise PieceError(u'%s 类型的积木不认识键「%s」' % (raw_type, key), where,
                             u'可以写的键：%s' % u' / '.join(ALLOWED_KEYS[kind]))
    type_name = {'target': 'target', 'condition': 'condition', 'notify': 'notify', 'notify_group': 'notify_group', 'rule': 'rule',
                 'enrich': 'enrich', 'resource': 'resource'}.get(raw_type)
    if type_name is None:
        type_name = {u'监控目标': 'target', u'告警条件': 'condition', u'指标丰富': 'enrich', u'资源信息丰富': 'resource',
                     u'通知策略': 'notify', u'通知组': 'notify_group', u'规则': 'rule', u'告警规则': 'rule',
                     u'resource_fill': 'resource'}[raw_type]
    piece = OrderedDict([('kind', kind), ('type', type_name)])
    name = _text_field(doc, 'name', where).strip()
    if not name:
        raise PieceError(u'缺少「name」（积木名称）', where, u'写上名称；套件级的带套件名，如「路由器监控-常规阈值」')
    piece['name'] = name
    piece['object_id'] = _check_object_id(_text(doc.get('object_id') or u'').strip(), where, allow_empty=(kind == 'notify_group'))
    for key in ('kit', 'kit_version', 'source'):
        value = _text_field(doc, key, where).strip()
        if value:
            piece[key] = value
    for key in OPTIONAL_KEYS[kind]:
        if doc.get(key) is None:
            continue
        if key == 'effective_time':
            piece[key] = _effective_time(doc, where)
        elif key == 'priority':
            continue                      # 规则的 priority 在 _normalize_rule 里按数字读
        elif kind == 'condition' and key in ('event_template', 'recover_template', 'suggestion'):
            continue                      # 多行文本，_normalize_condition 原样读（这里读会去掉首尾空白）
        else:
            piece[key] = _plain(_pyvalue(doc[key]))     # enabled 在这里读成 true / false，_normalize_rule 再校验类型
    NORMALIZERS[kind](doc, piece, where)
    ordered = OrderedDict([(u'kind', kind)] + [(key, piece[key]) for key in piece.keys() if key in META_KEYS])
    order_keys = RESOURCE_FIELDS if (kind == u'fill' and piece['type'] == u'resource') else FIELD_ORDER[kind]
    for key in OPTIONAL_KEYS[kind]:
        # 不在 order_keys 里的可选键（说明、生效时间…）排在前面；同时在 order_keys 里的（如条件的事件模板）按 order_keys 的顺序放
        if key in piece and key not in ordered and key not in order_keys:
            ordered[key] = piece[key]
    for key in order_keys:
        if key not in piece:
            continue
        ordered[key] = piece[key]
    warnings = list(piece.get('_warnings') or [])
    if len(name) > NAME_MAX_LENGTH:
        warnings.append(u'名称超过 %d 个字符（页面上的上限），平台接口可能不接受' % NAME_MAX_LENGTH)
    return ordered, warnings


def fields_for_render(piece):
    u"""规范积木 → 渲染用的键值（去掉等于默认值的键，文本更短；解析回来会补上默认值）。不改积木本身。"""
    kind = piece['kind']
    fields = OrderedDict()
    for key, value in piece.items():
        if key.startswith('_') or key in ('kind', '_warnings', '_notes', 'index') or (key in OFFLINE_KEYS and not value):
            continue
        if key in RENDER_DEFAULTS[kind] and value == RENDER_DEFAULTS[kind][key]:
            continue
        if key in ('description', 'event_filter_conditions') and not value:
            continue
        fields[key] = copy.deepcopy(value)
    if kind == 'condition':
        for item in fields['conditions']:
            for key, default in CONDITION_DEFAULTS + ((u'window', 3), (u'count', 3), (u'recover', 1)) if fields.get('operator', 'or') == 'or' else CONDITION_DEFAULTS:
                if item.get(key) == default:
                    item.pop(key, None)
    if kind == 'notify':
        for item in fields['configs']:
            for key in ('groups', 'relations', 'users', 'user_groups'):
                if item.get(key) == []:
                    item.pop(key, None)
    for path in fields.get('paths', []) if kind == 'notify_group' else []:
        if not path.get('label'):
            path.pop('label', None)
    for field in fields.get('fields', []) if kind == 'fill' else []:
        if not field.get('label'):
            field.pop('label', None)
    return fields


def render_pieces(pieces):
    return u''.join([u'#==== %s：%s\n%s' % (KINDS[piece['kind']]['title'], piece['name'],
                                          render_piece(fields_for_render(piece))) for piece in pieces])


# ---------------------------------------------------------------------------
# 规范积木 → 平台请求体（existing：平台上同名对象；更新时带上积木没有表达的设置）
# ---------------------------------------------------------------------------
def _params_list(params):
    return [{'key': key, 'value': value} for key, value in (params or {}).items()]


def _effective_body(piece, existing):
    if piece.get('effective_time') is not None:
        return _effective_time_body(piece['effective_time'])
    return existing.get('effectiveTime') or json.loads(json.dumps(DEFAULT_EFFECTIVE_TIME))


def _keep_filters(piece, existing):
    if piece['event_filter'] == 'all' and (existing.get('eventFilterType') or 'all') == 'all':
        return existing.get('eventFilterQuery') or json.loads(json.dumps(EMPTY_FILTER))
    conditions = piece.get('event_filter_conditions')
    if conditions is None:
        conditions = piece.get('filter') or []
    return _event_filter_body('query', conditions)


def build_body(piece, existing, group_ids):
    kind, name, object_id = piece['kind'], piece['name'], piece['object_id']
    ex = existing or {}
    description = piece.get('description')
    if description is None:
        description = ex.get('description') or u''
    body = OrderedDict([('name', name), ('objectId', object_id)])
    if kind == 'target':
        instances = OrderedDict([('objectId', object_id), ('type', piece['scope']),
                                 ('query', json.loads(json.dumps(piece['query'])))])
        for key, value in (ex.get('instances') or {}).items():
            if key not in instances:
                instances[key] = value                    # 页面写入的附加字段（如 extraType）保留
        body['instances'] = instances
        body['extendPath'] = ex.get('extendPath') or {}
        for src, dst in (('app_system_id', 'appSystemId'), ('service_set_id', 'serviceSetId')):
            if piece.get(src) is not None:
                body[dst] = piece[src]
            elif ex.get(dst):
                body[dst] = ex[dst]
    elif kind == 'condition':
        old_items = dict([(item.get('metricName'), item) for item in (ex.get('multiConditions') or [])])
        multi, is_and = [], piece['operator'] == 'and'
        for cond in piece['conditions']:
            old = old_items.get(cond['metric']) or {}
            old_cmp = dict([(item.get('level'), item) for item in (old.get('comparators') or [])])
            item = OrderedDict([('metricName', cond['metric']), ('metricDisplayName', old.get('metricDisplayName') or u''),
                                ('metricUnit', old.get('metricUnit') or cond.get('unit') or u''), ('mode', cond['mode']),
                                ('alertDims', [OrderedDict([('name', dim['name']), ('comparator', dim['comparator']),
                                                            ('values', [OrderedDict([('value', value), ('display_value', _text(value))])
                                                                        for value in dim['values']])]) for dim in cond['dims']]),
                                ('detectWindow', 0), ('alertCount', 0), ('recoverCount', 0), ('comparators', []),
                                # 「且」策略页面上提交时条件项不带 type（比较器写在 andConditions 里）；「或」策略每项带
                                ('type', None if is_and else cond['comparator'])])
            if not is_and:
                item['detectWindow'], item['alertCount'], item['recoverCount'] = cond['window'], cond['count'], cond['recover']
                item['comparators'] = [OrderedDict([('level', t['level']), ('type', cond['comparator']), ('threshold', t['value']),
                                                    ('displayThreshold', t['value']),
                                                    ('displayUnit', (old_cmp.get(t['level']) or {}).get('displayUnit') or u''),
                                                    ('tolerance', 0), ('params', _params_list(cond['params']))])
                                       for t in cond['thresholds']]
            multi.append(item)
        and_conditions = []
        if is_and:
            # 每项带 _id =「模式__指标名」：页面上配「且」策略时提交前会给每项生成它（TplAlertRuleConditionStrategyFormV2.yaml:815），
            # 这里照页面的结构写，和页面上配出来的策略保持一致
            for level in [t['level'] for t in piece['conditions'][0]['thresholds']]:
                and_conditions.append(OrderedDict([('level', level), ('metrics', [
                    OrderedDict([('_id', u'%s__%s' % (cond['mode'], cond['metric'])), ('name', cond['metric']), ('comparator', cond['comparator']),
                                 ('threshold', t['value']),
                                 ('displayThreshold', t['value']), ('displayUnit', u''), ('unit', cond.get('unit') or u''),
                                 ('mode', u'static'), ('tolerance', 0), ('params', _params_list(cond['params']))])
                    for cond in piece['conditions'] for t in cond['thresholds'] if t['level'] == level])]))
        body.update(OrderedDict([
            ('conditionType', u'metricThreshold'), ('version', ex.get('version') or 1), ('description', description),
            ('alertInterval', piece['interval']), ('alertTimeout', piece['timeout']),
            ('conditionsOperator', piece['operator']), ('source', ex.get('source') or u''),
            ('eventFilterType', piece['event_filter']), ('eventFilterQuery', _keep_filters(piece, ex)),
            ('granularity', piece.get('granularity') if is_and else None),
            ('templates', OrderedDict([('originContentTemplate', piece.get('event_template') if piece.get('event_template') is not None
                                        else ((ex.get('templates') or {}).get('originContentTemplate') or u'')),
                                       ('originContentRecoverTemplate', piece.get('recover_template') if piece.get('recover_template') is not None
                                        else ((ex.get('templates') or {}).get('originContentRecoverTemplate') or u''))])),
            ('upgradeCondition', ex.get('upgradeCondition') or {'enable': False}),
            ('effectiveTime', _effective_body(piece, ex)), ('multiConditions', multi),
            ('alertCount', piece.get('count', 0)),
            ('detectWindow', piece.get('window', 0)), ('recoverCount', piece.get('recover', 0)),
            ('andConditions', and_conditions), ('suggestion', piece['suggestion'] if piece.get('suggestion') is not None else (ex.get('suggestion') or u'')),
            ('blockTime', ex.get('blockTime') or {})]))
    elif kind == 'fill':
        body.update(OrderedDict([('description', description), ('eventFilterType', piece['event_filter']),
                                 ('eventFilterQuery', _keep_filters(piece, ex)), ('fillType', 'resourceInfo' if piece['type'] == 'resource' else 'metric')]))
        if piece['type'] == 'resource':
            body.update(OrderedDict([
                ('fields', [OrderedDict([('id', field['id']), ('type', u'alertResourceRelation'), ('key', field['path']),
                                         ('label', field['label'])]) for field in piece['fields']]),
                ('match', []), ('type', u''), ('relatedResourceId', u''), ('metrics', []), ('metricDims', []), ('order', []),
                ('limit', -1)]))
        else:
            body.update(OrderedDict([
                ('type', piece['source']), ('relatedResourceId', piece['related_resource']),
                ('metrics', [OrderedDict([('metricName', metric)]) for metric in piece['metrics']]),
                ('metricDims', list(piece['dims'])), ('order', json.loads(json.dumps(piece['order']))), ('limit', piece['limit']),
                ('fields', []),
                ('match', OrderedDict([('type', u'filter'), ('filter', OrderedDict([
                    ('instances', OrderedDict([('objectId', object_id), ('type', u'all')])),
                    ('conditionGroup', [OrderedDict([('conditionList', [OrderedDict([('comparator', item['comparator']), ('keyPath', item['key']),
                                                                                     ('value', item['value'])])
                                                                                    for item in piece['filter']])])])]))]))]))
    elif kind == 'notify':
        old_tpl = ex.get('templates') or {}
        body.update(OrderedDict([
            ('repeatInterval', piece['interval']), ('eventFilterType', piece['event_filter']), ('description', description),
            ('eventFilterQuery', _keep_filters(piece, ex)), ('effectiveTime', _effective_body(piece, ex)),
            ('notifyConfigs', [OrderedDict([('level', config['level']), ('methods', list(config['methods'])),
                                            ('receiverStrategyList', [group_ids[g] for g in config['groups']]),
                                            ('receiverRelations', list(config['relations'])), ('receivers', list(config['users'])),
                                            ('receiverGroups', list(config['user_groups']))]) for config in piece['configs']]),
            ('templates', OrderedDict([
                ('subjectTemplate', piece.get('subject_template', old_tpl.get('subjectTemplate') or u'')),
                ('contentTemplate', piece.get('content_template', old_tpl.get('contentTemplate') or u'')),
                ('recoverySubjectTemplate', piece.get('recover_subject_template', old_tpl.get('recoverySubjectTemplate') or u'')),
                ('recoveryContentTemplate', piece.get('recover_content_template', old_tpl.get('recoveryContentTemplate') or u''))]))]))
    elif kind == 'notify_group':
        old_paths = ex.get('receiverPathList') or []
        body.update(OrderedDict([
            ('description', description), ('receiverFields', list(piece['self_fields'])),
            ('receiverPathList', [OrderedDict([('dstObjectId', path['dst']), ('reverseQueryKey', path['key']),
                                               ('receiverFields', list(path['fields'])),
                                               ('label', path.get('label') or (old_paths[index] if index < len(old_paths) else {}).get('label') or u''),
                                               ('path', (old_paths[index] if index < len(old_paths) else {}).get('path') or [])])
                                  for index, path in enumerate(piece['paths'])]),
            ('extendReceivers', list(piece['users'])), ('extendReceiverGroups', list(piece['groups']))]))
    elif kind == 'rule':
        refs = piece.get('_refs') or []
        body = OrderedDict([('name', name), ('objectId', object_id),
                            # 「适用资源对象」：页面表单里是必填项，值就是模型 ID。告警规则列表按它筛选——为空的规则在列表页看不到
                            # （1.0.3 及之前用积木新建的规则就是空的），所以新建时写模型 ID，更新时保留平台上已有的值
                            ('monitorResourceName', ex.get('monitorResourceName') or object_id),
                            ('enabled', piece['enabled'] if piece.get('enabled') is not None else bool(ex.get('enabled'))),
                            ('priority', piece.get('priority') if piece.get('priority') is not None else (ex.get('priority') if ex else -1)),
                            ('description', description if description is not None else (ex.get('description') or u'')),
                            ('disabledStrategies', ex.get('disabledStrategies') or []),
                            ('whiteList', ex.get('whiteList') or []),
                            ('appSystemId', ex.get('appSystemId') or u''), ('serviceSetId', ex.get('serviceSetId') or u'')])
        for relation, key, _kind in RULE_RELATIONS:
            if key is not None:
                body[relation] = [ident for field, ident in (piece.get('_refs_ids') or []) if field == relation]
            else:
                body[relation] = _relation_ids(ex, relation)
    return body


# ---------------------------------------------------------------------------
# 平台对象 → 规范积木（导出、以及导入时和平台上已有的同名积木比对）
# ---------------------------------------------------------------------------
SYSTEM_KEYS = ('_impl_from', '_object_id', '_object_version', '_pre_ts', '_ts', '_version', 'creator', 'ctime', 'modifier',
               'mtime', 'org', 'deleteAuthorizers', 'readAuthorizers', 'updateAuthorizers')


def _clean(obj):
    return OrderedDict([(key, value) for key, value in obj.items() if key not in SYSTEM_KEYS])


def _relation_ids(obj, relation):
    out = []
    for item in (obj or {}).get(relation) or []:
        ident = item.get('instanceId') if isinstance(item, dict) else item
        if ident and ident not in out:
            out.append(ident)
    return out


def extract_piece(kind, obj, names):
    u"""平台上的一个策略实例 → 规范积木。names 是 ID → 名称 的对照（通知组、规则引用的策略）。"""
    piece = OrderedDict()
    piece['kind'] = kind
    piece['type'] = {'target': 'target', 'condition': 'condition', 'notify': 'notify', 'notify_group': 'notify_group',
                     'rule': 'rule'}.get(kind) or ('resource' if obj.get('fillType') == 'resourceInfo' else 'enrich')
    piece['name'] = _text(obj.get('name'))
    piece['object_id'] = _text(obj.get('objectId'))
    for key in OPTIONAL_KEYS[kind]:
        value = None
        if key == 'description':
            value = obj.get('description') or None
        elif key == 'effective_time':
            value = _effective_time_extract(obj.get('effectiveTime')) if obj.get('effectiveTime') else None
            if value == u'all' and not obj.get('effectiveTime'):
                value = None
        elif key in ('app_system_id', 'service_set_id'):
            value = obj.get('appSystemId') if key == 'app_system_id' else obj.get('serviceSetId')
            value = value or None
        elif key == 'priority':
            value = obj.get('priority')
        elif key == 'enabled':
            value = obj.get('enabled')
        elif key in ('subject_template', 'content_template', 'recover_subject_template', 'recover_content_template'):
            templates = obj.get('templates') or {}
            value = templates.get({'subject_template': 'subjectTemplate', 'content_template': 'contentTemplate',
                                   'recover_subject_template': 'recoverySubjectTemplate',
                                   'recover_content_template': 'recoveryContentTemplate'}[key]) or None
        if value is not None:
            piece[key] = value
    if kind == 'target':
        instances = obj.get('instances') or {}
        piece['scope'] = _text(instances.get('type') or 'all')
        piece['query'] = OrderedDict([(key, value) for key, value in (instances.get('query') or {}).items()])
    elif kind == 'condition':
        multi = obj.get('multiConditions') or []
        piece['operator'] = _text(obj.get('conditionsOperator') or 'or')
        piece['interval'] = int(obj.get('alertInterval') or 0)
        piece['timeout'] = int(obj.get('alertTimeout') or 0)
        is_and = piece['operator'] == 'and'
        if is_and:
            piece['window'], piece['count'] = int(obj.get('detectWindow') or 0), int(obj.get('alertCount') or 0)
            piece['recover'], piece['granularity'] = int(obj.get('recoverCount') or 0), int(obj.get('granularity') or 0)
        piece['event_filter'] = _text(obj.get('eventFilterType') or 'all')
        piece['event_filter_conditions'] = _extract_filter_conditions(obj.get('eventFilterQuery'))
        templates = obj.get('templates') or {}
        piece['event_template'] = _text(templates.get('originContentTemplate'))
        piece['recover_template'] = _text(templates.get('originContentRecoverTemplate'))
        piece['suggestion'] = _text(obj.get('suggestion'))
        conditions = []
        for item in multi:
            cond = OrderedDict([('metric', _text(item.get('metricName')))])
            comparators = item.get('comparators') or []
            cond['comparator'] = _text(item.get('type') or (comparators[0].get('type') if comparators else u''))
            cond['thresholds'] = [OrderedDict([('level', _text(c.get('level'))), ('value', c.get('threshold'))]) for c in comparators]
            if is_and:
                for group in obj.get('andConditions') or []:
                    for metric in group.get('metrics') or []:
                        if metric.get('name') == cond['metric']:
                            cond['comparator'] = _text(metric.get('comparator'))
                            cond['thresholds'].append(OrderedDict([('level', _text(group.get('level'))), ('value', metric.get('threshold'))]))
            for key, field in (('window', 'detectWindow'), ('count', 'alertCount'), ('recover', 'recoverCount')):
                if not is_and:
                    cond[key] = int(item.get(field) or 0)
            cond['dims'] = [OrderedDict([('name', _text(dim.get('name'))), ('comparator', _text(dim.get('comparator') or 'equal')),
                                         ('values', [v.get('value') for v in (dim.get('values') or [])])]) for dim in (item.get('alertDims') or [])]
            cond['mode'] = _text(item.get('mode') or 'static')
            params = OrderedDict()
            source_params = (comparators[0].get('params') if comparators else None) or []
            if is_and:
                for group in obj.get('andConditions') or []:
                    for metric in group.get('metrics') or []:
                        if metric.get('name') == cond['metric'] and metric.get('params'):
                            source_params = metric.get('params')
                            break
            for param in source_params:
                params[_text(param.get('key'))] = param.get('value')
            cond['params'] = params
            cond['unit'] = _text(item.get('metricUnit') or u'')
            conditions.append(cond)
        piece['conditions'] = conditions
    elif kind == 'fill':
        piece['event_filter'] = _text(obj.get('eventFilterType') or 'all')
        if piece['type'] == 'resource':
            piece['fields'] = [OrderedDict([('id', _text(f.get('id'))), ('path', _text(f.get('key'))), ('label', _text(f.get('label')))])
                               for f in (obj.get('fields') or [])]
        else:
            piece['source'] = _text(obj.get('type') or 'instance')
            piece['related_resource'] = _text(obj.get('relatedResourceId'))
            match = obj.get('match') or {}
            groups = ((match.get('filter') or {}).get('conditionGroup')) or []
            piece['filter'] = _extract_filter_conditions(match)
            piece['metrics'] = [_text(m.get('metricName')) for m in (obj.get('metrics') or [])]
            piece['dims'] = [_text(x) for x in (obj.get('metricDims') or [])]
            piece['order'] = json.loads(json.dumps(obj.get('order') or []))
            piece['limit'] = int(obj.get('limit') if obj.get('limit') is not None else -1)
    elif kind == 'notify':
        piece['interval'] = int(obj.get('repeatInterval') or 0)
        piece['event_filter'] = _text(obj.get('eventFilterType') or 'all')
        configs = []
        for config in obj.get('notifyConfigs') or []:
            row = OrderedDict([('level', _text(config.get('level')))])
            row['methods'] = [_text(x) for x in (config.get('methods') or [])]
            row['groups'] = [_resolve(names, x, kind='notify_group') for x in (config.get('receiverStrategyList') or [])]
            row['relations'] = [_text(x) for x in (config.get('receiverRelations') or [])]
            row['users'] = [_text(x) for x in (config.get('receivers') or [])]
            row['user_groups'] = [_text(x) for x in (config.get('receiverGroups') or [])]
            configs.append(row)
        piece['configs'] = configs
    elif kind == 'notify_group':
        piece['self_fields'] = [_text(x) for x in (obj.get('receiverFields') or [])]
        piece['paths'] = [OrderedDict([('dst', _text(p.get('dstObjectId'))), ('key', _text(p.get('reverseQueryKey'))),
                                       ('fields', [_text(x) for x in (p.get('receiverFields') or [])]),
                                       ('label', _text(p.get('label')))]) for p in (obj.get('receiverPathList') or [])]
        piece['users'] = [_text(x) for x in (obj.get('extendReceivers') or [])]
        piece['groups'] = [_text(x) for x in (obj.get('extendReceiverGroups') or [])]
    elif kind == 'rule':
        piece['_monitor_resource_name'] = obj.get('monitorResourceName') or u''     # 内部键：比较时用（见 piece_diffs），不渲染
        for relation, key, ref_kind in RULE_RELATIONS:
            if key is None:
                continue
            piece[key] = _resolve_all(names, _relation_ids(obj, relation))
    return piece


def _resolve(names, ident, kind=None):
    u"""实例 ID → 名称；查不到时原样保留 ID。"""
    if ident is None:
        return None
    text = _text(ident)
    return names.get((kind, text)) or names.get((None, text)) or text


def _resolve_all(names, idents):
    return [_resolve(names, ident) for ident in idents]


def _extract_filter_conditions(query):
    out = []
    for group in ((query or {}).get('filter') or {}).get('conditionGroup') or []:
        for item in group.get('conditionList') or []:
            out.append(OrderedDict([('key', _text(item.get('keyPath'))), ('comparator', _text(item.get('comparator') or 'eq')),
                                    ('value', item.get('value'))]))
    return out


def piece_title(piece):
    return u'%s「%s」' % (KINDS[piece['kind']]['title'], piece['name'])


def piece_diffs(new, old):
    u"""新积木（文本）与平台上同名积木的差异（最多列 8 条）。只比新积木写了的内容。"""
    if new['kind'] == 'rule' and (old.get('_monitor_resource_name') or u'') != new['object_id']:
        # 平台上的「适用资源对象」与模型不一致或是空的：算差异（积木不表达这个键，但列表页按它筛选，导入时要补上）
        return [u'monitorResourceName（适用资源对象）：%s → %s（告警规则列表按它筛选，为空时这条规则在列表页看不到）'
                % (_brief(old.get('_monitor_resource_name')) , new['object_id'])]
    left = _strip_meta(new)
    right = _strip_meta(old)
    for key in OPTIONAL_KEYS[new['kind']]:
        if key not in left and key in right:
            del right[key]
    if new['kind'] == 'condition':
        # 条件项的 unit 只用于回显：积木里没写时更新会保留平台上的单位，比较时也不要算差异（否则每次导入都多一次没有实际变化的「更新」）
        old_items = right.get('conditions') or []
        for index, item in enumerate(left.get('conditions') or []):
            if not item.get('unit') and index < len(old_items):
                old_items[index]['unit'] = u''
    # 规则里绑定的策略、通知配置里的通知人：按集合比（平台存储的顺序没有意义）
    if new['kind'] == 'rule':
        for key in ('targets', 'conditions', 'enrich', 'notifies'):
            left[key] = sorted(left.get(key) or [])
            right[key] = sorted(right.get(key) or [])
    return diff_list(left, right, u'', 8)


def diff_list(left, right, path, limit):
    u"""两份结构的差异清单（第一层起，最多 limit 条）。"""
    # 平台保存模板等文本时会去掉结尾换行：比较时两边都不看结尾换行
    if isinstance(left, _STRING_TYPES):
        left = left.rstrip(u'\n')
    if isinstance(right, _STRING_TYPES):
        right = right.rstrip(u'\n')
    out = []
    if isinstance(left, dict) and isinstance(right, dict):
        for key in list(left.keys()) + [key for key in right.keys() if key not in left]:
            name = u'%s.%s' % (path, key) if path else key
            if key not in right:
                out.append(u'%s：平台上没有，文本里有 %s' % (name, _brief(left[key])))
            elif key not in left:
                out.append(u'%s：文本里没有，平台上是 %s' % (name, _brief(right[key])))
            else:
                out.extend(diff_list(left[key], right[key], name, limit - len(out)))
            if len(out) >= limit:
                break
    elif isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            out.append(u'%s：条数 %d → %d' % (path or u'<根>', len(right), len(left)))
        for index, (one, two) in enumerate(zip(left, right)):
            out.extend(diff_list(one, two, u'%s[%d]' % (path, index), limit - len(out)))
            if len(out) >= limit:
                break
    elif left != right and not (_is_number(left) and _is_number(right) and float(left) == float(right)):
        out.append(u'%s：%s → %s' % (path or u'<根>', _brief(right), _brief(left)))
    return out[:limit]


def _brief(value):
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 60 else text[:57] + u'…'


# ---------------------------------------------------------------------------
# 服务地址与请求头（内部 API：请求头 org / user / Host）
# ---------------------------------------------------------------------------
AGENT_CONFIG_CACHE = [None]
BASE_URLS = {'cmdb': u'', 'event': u'', 'alert': u''}


def _host(value):
    return re.sub(r'^https?://', '', _text(value or u'')).split('/', 1)[0].split(':', 1)[0]


def _agent_config_host_org():
    u"""读 agent conf.yaml：平台主机（command.server_groups[0].hosts[0].ip）与组织号（base.client_id）。按文本解析。"""
    if AGENT_CONFIG_CACHE[0] is not None:
        return AGENT_CONFIG_CACHE[0]
    try:
        with open(AGENT_CONF_PATH, 'r') as stream:
            raw = stream.read()
        org = re.search(r'(?m)^[ \t]*(?:-[ \t]*)?client_id[ \t]*:[ \t]*["\']?([^#\s"\']+)', raw)
        ip = re.search(r'(?m)^[ \t]*(?:-[ \t]*)?ip[ \t]*:[ \t]*["\']?([^#,\s"\']+)', raw)
        if org and ip:
            AGENT_CONFIG_CACHE[0] = (ip.group(1).split(',')[0].strip(), _text(org.group(1)))
            return AGENT_CONFIG_CACHE[0]
    except Exception as error:
        LOGGER.debug(u'读取 agent 配置失败：%s', _exception_text(error))
    return (u'', u'')


def _org():
    value = _agent_config_host_org()[1] or os.environ.get('EASYOPS_ORG')
    if value in (None, u''):
        raise GuardError(u'无法确定组织（org），没有发出任何请求。需要 agent 配置文件 %s 里的 base.client_id，'
                         u'或环境变量 EASYOPS_ORG。' % _text(AGENT_CONF_PATH))
    return _text(value)


def _user():
    return _text(os.environ.get('EASYOPS_USER') or u'easyops')


def _base_url(service):
    u"""命令行 --base-url > 各服务环境变量 > agent 配置的主机 + 默认端口。"""
    if BASE_URLS[service]:
        return BASE_URLS[service].rstrip(u'/')
    host = _agent_config_host_org()[0]
    variable = {'cmdb': 'EASYOPS_CMDB_BACKEND_URL', 'event': 'EASYOPS_EVENT_CENTER_BACKEND_URL',
                'alert': 'EASYOPS_ALERT_SERVICE_BACKEND_URL'}[service]
    value = os.environ.get(variable)
    if value:
        return _text(value).rstrip(u'/')
    if host:
        return u'http://%s:%d' % (_host(host), PORTS[service])
    raise GuardError(u'缺少%s地址，没有发出任何请求。需要 agent 配置文件 %s 里的平台主机，或环境变量 %s。'
                     % ({'cmdb': u'CMDB 服务', 'event': u'事件中心', 'alert': u'告警服务'}[service],
                        _text(AGENT_CONF_PATH), variable))


def _http(service, method, path, body=None, contract=None):
    u"""调内部 API。成功返回解析后的响应（dict）；失败抛 ApiError（消息含方法、服务、路径与平台错误原文）。"""
    base = _base_url(service)
    scheme = u'https' if base.lower().startswith(u'https://') else u'http'
    host = _host(base)
    port = int(re.search(r':(\d+)', base).group(1)) if re.search(r':(\d+)', base.split(u'//', 1)[-1]) else (443 if scheme == u'https' else 80)
    headers = OrderedDict([('Content-Type', u'application/json'), (u'Host', HOST_HEADER), (u'org', _org()), (u'user', _user())])
    if contract:
        headers[u'giraffe-contract-name'] = CONTRACT_PREFIX + contract
    payload = _json_bytes(body) if body is not None else None
    LOGGER.debug(u'-> %s %s:%s%s %s', method, host, port, _text(path), _text(payload or b''))
    connection = _http_client.HTTPSConnection if scheme == u'https' else _http_client.HTTPConnection
    if scheme == u'https' and ssl is not None:
        try:
            conn = connection(host, port, timeout=HTTP_TIMEOUT, context=ssl._create_unverified_context())
        except TypeError:
            conn = connection(host, port, timeout=HTTP_TIMEOUT)
    else:
        conn = connection(host, port, timeout=HTTP_TIMEOUT)
    try:
        if IS_PY2:
            # Python 2 的 httplib 把请求行、请求头、请求体拼在同一个字节串里：只要有一项是 unicode，
            # 遇到含中文的 UTF-8 请求体就报「'ascii' codec can't decode byte …」。所以全部先转成 UTF-8 字节。
            conn.request(_text(method).encode('utf-8'), _text(path).encode('utf-8'), payload,
                         dict([(_text(key).encode('utf-8'), _text(value).encode('utf-8')) for key, value in headers.items()]))
        else:
            conn.request(method, path, payload, dict(headers))
        response = conn.getresponse()
        raw, status = response.read(), response.status
    except Exception as error:
        raise ApiError(u'%s %s:%s%s 连接或读取失败：%s' % (method, host, port, _text(path), _exception_text(error)))
    finally:
        conn.close()
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else _text(raw)
    LOGGER.debug(u'<- HTTP %s，%d 字节，响应体=%s', status, len(raw), text[:2000])
    try:
        data = _loads(text)
    except Exception:
        data = None
    where = u'%s %s:%s%s' % (method, host, port, _text(path))
    detail = u''
    if isinstance(data, dict):
        detail = _text(data.get('error') or data.get('message') or data.get('codeExplain') or u'')
    else:
        detail = text[:500]
    if status >= 400:
        raise ApiError(u'HTTP %s %s：%s' % (status, where, detail or text[:300] or u'<空响应>'), status, detail)
    if not isinstance(data, dict):
        raise ApiError(u'响应不是 JSON（%s）：%s' % (where, text[:300] or u'<空响应>'), status, detail)
    if data.get('code') not in (None, 0, u'0'):
        raise ApiError(u'平台返回错误 code=%s（%s）：%s' % (_text(data.get('code')), where, detail), status, detail)
    return data


def _search(model, query, fields):
    u"""CMDB 实例检索（翻页取全）。"""
    result, page = [], 1
    while True:
        data = _http(u'cmdb', u'POST', u'/v3/object/%s/instance/_search' % model,
                     OrderedDict([('page', page), (u'page_size', PAGE_SIZE), (u'query', query), (u'fields', fields)]))[u'data']
        rows = data.get(u'list') or []
        result.extend(rows)
        if not rows or len(result) >= int(data.get(u'total') or 0):
            return result
        page += 1


def load_platform(object_ids):
    u"""读出平台上已有的策略：{内部类型: [实例…]}。object_ids 非空时只读这些模型的（通知组和规则总是全量）。"""
    platform = OrderedDict()
    for kind in KINDS:
        rows = []
        if object_ids and kind not in (u'notify_group', u'rule'):
            for object_id in object_ids:
                rows.extend(_search(KINDS[kind][u'model'], {u'objectId': object_id}, KINDS[kind][u'fields']))
        else:
            rows = _search(KINDS[kind][u'model'], {}, KINDS[kind][u'fields'])
        platform[kind] = rows
    return platform


def _names(platform):
    u"""(内部类型, 实例ID) → 名称。"""
    names = {}
    for kind, rows in platform.items():
        for row in rows:
            names[(kind, _text(row.get(u'instanceId')))] = _text(row.get(u'name'))
            names[(None, _text(row.get(u'instanceId')))] = _text(row.get(u'name'))
    return names


def _find_same(platform, piece):
    for row in platform[piece['kind']]:
        if _text(row.get(u'name')) != piece['name']:
            continue
        if piece['kind'] == u'notify_group':
            if not piece['object_id'] or not row.get(u'objectId') or _text(row.get(u'objectId')) == piece['object_id']:
                return row
        elif _text(row.get(u'objectId')) == piece['object_id']:
            return row
    return None


def _resolve_group(piece, config, by_name, errors):
    ids = []
    for name in config[u'groups']:
        target = by_name.get((u'notify_group', name))
        if target is None:
            errors.append(u'%s 引用的通知组「%s」不存在' % (piece_title(piece), name))
            continue
        if target.get(u'_failed'):
            errors.append(u'%s 引用的通知组「%s」导入失败' % (piece_title(piece), name))
        ids.append(target)
    return ids


def make_plan(pieces, platform, overwrite):
    u"""逐个积木决定：create 新建 / update 更新 / same 不变 / skip 保持平台现状；error 是引用错误（引用的积木或通知组找不到）。"""
    by_name, steps = OrderedDict(), []
    for kind in platform:                       # 平台上已有的策略也能被引用：按「类型 + 名称」找，同名的取模型相同的那个
        for row in platform[kind]:
            by_name.setdefault((_text(row.get('name')), kind), []).append(row)
    for piece in pieces:
        piece['_existing'] = _find_same(platform, piece)
        piece['_id'] = _text(piece['_existing'].get('instanceId')) if piece['_existing'] else None
        by_name[(piece['name'], piece['kind'])] = [piece]

    def target_of(piece, kind, name, title, same_object):
        rows = by_name.get((name, kind)) or []
        if same_object and len(rows) > 1:
            rows = [row for row in rows if _text(row.get('object_id') or row.get('objectId')) == piece['object_id']] or rows
        if len(rows) != 1:
            errors.append(u'%s 引用的%s「%s」%s' % (piece_title(piece), title, name,
                                                         u'不存在' if not rows else u'有多个同名的，先改成不同的名称'))
            return None
        return rows[0]

    names = _names(platform)
    for piece in pieces:
        step = OrderedDict([('piece', piece), ('action', 'create'), ('diffs', []), ('error', None),
                            ('instance_id', piece['_id']), ('group_targets', [])])
        errors = []
        if piece['kind'] == 'notify':
            for config in piece['configs']:
                for name in config['groups']:
                    target = target_of(piece, 'notify_group', name, KINDS['notify_group']['title'], False)
                    if target is not None:
                        step['group_targets'].append(target)
        if piece['kind'] == 'rule':
            refs = []
            for relation, key, ref_kind in RULE_RELATIONS:
                if key is None:
                    continue
                for name in piece[key]:
                    target = target_of(piece, ref_kind, name, KINDS[ref_kind]['title'], True)
                    if target is not None:
                        refs.append((relation, target))
            piece['_refs'] = refs
        if errors:
            step['action'], step['error'] = 'error', u'；'.join(errors)
            steps.append(step)
            continue
        if piece['_existing'] is None:
            steps.append(step)
            continue
        old = extract_piece(piece['kind'], piece['_existing'], names)
        step['diffs'] = piece_diffs(piece, old)
        if not step['diffs']:
            step['action'] = 'same'
        elif not overwrite:
            step['action'] = 'skip'
        else:
            step['action'] = 'update'
        steps.append(step)
    return steps


WRITTEN = [0]          # 本次执行已经写入平台的个数：脚本中途异常时据此给退出码


def _id_of(target):
    u"""被引用的积木 / 通知组 → 平台实例 ID（按创建先后，导入时才拿得到）。"""
    if target.get(u'_id'):
        return target[u'_id']
    return _text(target.get(u'instanceId'))


def apply_steps(steps):
    u"""按写入顺序执行：通知组 → 监控目标 → 告警条件 → 告警丰富 → 通知策略 → 规则。返回 (写入个数, 失败个数)。"""
    written, failed = 0, 0
    for kind in WRITE_ORDER:
        for step in steps:
            piece = step['piece']
            if piece['kind'] != kind or step['action'] in ('same', 'skip', 'error'):
                continue
            spec = KINDS[kind]
            targets = step['group_targets'] + [target for _field, target in (piece.get('_refs') or [])]
            broken = [_text(target.get('name')) for target in targets if not _id_of(target)]
            if broken:
                step['action'], step['error'] = 'failed', u'它引用的积木没有导入成功：%s' % u'、'.join(broken)
                piece['_failed'] = True
                failed += 1
                continue
            group_ids = OrderedDict([(_text(target['name']), _id_of(target)) for target in step['group_targets']])
            piece['_refs_ids'] = [(relation, _id_of(target)) for relation, target in (piece.get('_refs') or [])]
            body = build_body(piece, piece['_existing'], group_ids)
            try:
                if step['action'] == 'create':
                    path, contract = spec['create_path'], spec.get('create')
                else:
                    path, contract = spec['update_path'], spec.get('update')
                    if path.endswith('/'):
                        path = path + piece['_id']
                    else:
                        body['instanceId'] = piece['_id']
                data = _http(spec['service'], 'POST' if step['action'] == 'create' else 'PUT', path, body, contract)['data']
                step['instance_id'] = _text((data or {}).get('instanceId')) or piece['_id']
                piece['_id'] = step['instance_id']
                written += 1
                WRITTEN[0] += 1
            except ApiError as error:
                step['action'], step['error'] = 'failed', _exception_text(error)
                piece['_failed'] = True
                failed += 1
                LOGGER.error(u'%s 写入失败：%s', piece_title(piece), _exception_text(error))
    return written, failed


def _count(steps, action):
    return len([step for step in steps if step[u'action'] == action])




def build_report(env_host, action, steps, errors, notes, elapsed):
    state = {u'create': u'新建', u'update': u'更新', u'same': u'不变', u'skip': u'保持现状', u'error': u'错误', u'failed': u'失败'}
    total = len(steps) + len(errors)
    created, updated, same = _count(steps, u'create'), _count(steps, u'update'), _count(steps, u'same')
    failed, skipped = _count(steps, u'failed') + _count(steps, u'error'), _count(steps, u'skip')
    if action == ACTION_PREVIEW:
        summary = u'预览完成，没有写入任何数据：将新建 %d、更新 %d、不变 %d、保持现状 %d、错误 %d（共 %d 个积木）' % (
            created, updated, same, skipped, failed, total)
    elif failed:
        summary = u'导入完成，有 %d 个没成功（新建 %d、更新 %d、不变 %d、保持现状 %d）：看下面的明细' % (
            failed, created, updated, same, skipped)
    else:
        summary = u'导入完成：新建 %d、更新 %d、不变 %d、保持现状 %d（共 %d 个积木）' % (created, updated, same, skipped, total)
    if notes:
        summary += u'；提醒 %d 条' % len(notes)
    lines = [u'环境：%s（org %s，用户 %s）  操作：%s  耗时 %.1f 秒' % (env_host, _org(), _user(), action, elapsed), u'']
    if steps:
        lines.append(u'%-4s %-8s %-30s %-24s %-8s %s' % (u'序号', u'类型', u'名称', u'模型', u'结果', u'实例 ID'))
        for step in steps:
            piece = step[u'piece']
            lines.append(u'%-4s %-8s %-30s %-24s %-8s %s' % (
                piece.get(u'index', u''), KINDS[piece[u'kind']][u'title'], piece[u'name'][:28], piece[u'object_id'][:22],
                state[step[u'action']], step[u'instance_id'] or u'-'))
            for line in step[u'diffs']:
                lines.append(u'       - %s' % line)
            if step[u'error']:
                lines.append(u'       ！%s' % step[u'error'])
            for note in piece.get(u'_notes', []):
                lines.append(u'       提醒：%s' % note)
        lines.append(u'')
    for error in errors:
        lines.append(u'！%s：%s' % (error[u'where'], error[u'message']))
        if error[u'hint']:
            lines.append(u'  改法：%s' % error[u'hint'])
    if notes:
        lines.append(u'')
        lines.append(u'提醒：')
        lines.extend([u'- %s' % note for note in notes])
    return summary, u'\n'.join(lines)


# ---------------------------------------------------------------------------
# 入参、输出与入口
# ---------------------------------------------------------------------------
def _argv_pairs():
    pairs, args, index = [], [_text(arg) for arg in sys.argv[1:]], 0
    while index < len(args):
        text = args[index]
        if text.startswith(u'-') and len(text) > 1:
            body = text.lstrip(u'-')
            if u'=' in body:
                key, value = body.split(u'=', 1)
                pairs.append((key, value))
            elif index + 1 < len(args) and not args[index + 1].startswith(u'-'):
                pairs.append((body, args[index + 1]))
                index += 1
            else:
                pairs.append((body, u''))
        elif u'=' in text:
            key, value = text.split(u'=', 1)
            pairs.append((key, value))
        index += 1
    return pairs


def _input(name, default=None):
    value = globals().get(name)
    if value is not None and value != '':        # 平台注入的入参在 Python 2 下是 UTF-8 字节串，不和 unicode 的空串比较（会打 UnicodeWarning）
        return value
    value = os.environ.get(u'EASYOPS_TOOL_' + name.upper())
    if value is not None and value != '':        # 平台注入的入参在 Python 2 下是 UTF-8 字节串，不和 unicode 的空串比较（会打 UnicodeWarning）
        return value
    try:
        data = _loads(os.environ.get(u'EASYOPS_TOOL_INPUT') or u'{}')
    except Exception:
        data = {}
    if isinstance(data, dict) and data.get(name) is not None and data.get(name) != '':
        return data.get(name)
    for key, value in _argv_pairs():
        if key in (name, name.replace(u'_', u'-')):
            return value
    return default


def _argv_value(*names):
    for key, value in _argv_pairs():
        if key in names:
            return value
    return None


def _emit(outputs):
    for name in (u'summary', u'report', u'exported'):
        if name not in outputs:
            continue
        try:
            PutStr(name, _output_text(outputs[name]))   # noqa: F821
        except Exception:
            sys.stdout.write(_output_text(u'##%s##\n%s\n' % (name.upper(), outputs[name])))
            sys.stdout.flush()


def run(action, text, object_id, overwrite):
    begun = time.time()
    errors, notes, steps, pieces = [], [], [], []
    if action != ACTION_EXPORT:
        if not _text(text).strip():
            raise GuardError(u'「积木文本」是空的。把要导入的积木文本粘贴到「积木文本」里（一段或多段，用 --- 分隔）。')
        for index, title, line0, doc in parse_text(text):
            try:
                piece, warns = normalize_piece(index, title, line0, doc)
                piece['index'], piece['_notes'] = index, warns
                pieces.append(piece)
            except PieceError as error:
                errors.append(OrderedDict([('where', u'%s（第 %d 行起）：%s' % (error.where, line0, title or u'')),
                                           ('message', error.message), ('hint', error.hint)]))
        if not pieces and not errors:
            raise GuardError(u'「积木文本」里没有积木。每段要以「type: …」「name: …」开头。')
        for piece in pieces:
            if (piece['kind'], piece['name']) in [(other['kind'], other['name']) for other in pieces[:pieces.index(piece)]]:
                errors.append(OrderedDict([
                    ('where', u'第 %d 个积木「%s」' % (piece['index'], piece['name'])),
                    ('message', u'同一段文本里出现了两个同名的%s积木' % KINDS[piece['kind']]['title']),
                    ('hint', u'同一模型内名称不能重复：改成不同的名称')]))
    if errors:
        return _finish(action, steps, errors, notes, begun, 2)
    _http('cmdb', 'POST', '/v3/object/HOST/instance/_search', OrderedDict([('page', 1), ('page_size', 1), ('query', {}), ('fields', ['instanceId'])]))
    want = _text(object_id).strip()
    if action == ACTION_EXPORT:
        if want and not OBJECT_ID_PATTERN.match(want):
            raise GuardError(u'「资源模型 ID」不是合法的模型 ID：%s' % want)
        platform = load_platform([want] if want else [])
        names = _names(platform)
        exported = []
        for kind in ('notify_group', 'target', 'condition', 'fill', 'notify', 'rule'):
            for row in platform[kind]:
                if want and _text(row.get('objectId')) not in (want, u''):
                    continue
                exported.append(extract_piece(kind, row, names))
        host = _host(_base_url('cmdb'))
        if not exported:
            summary = u'导出完成：平台上没有%s告警策略（环境 %s）' % ((u'模型 %s 的' % want) if want else u'', host)
        else:
            summary = u'导出完成：%s（环境 %s，共 %d 个积木）' % (
                u'、'.join([u'%s %d' % (KINDS[kind]['title'], len([p for p in exported if p['kind'] == kind]))
                           for kind in ('notify_group', 'target', 'condition', 'fill', 'notify', 'rule')
                           if len([p for p in exported if p['kind'] == kind])]), host, len(exported))
        return OrderedDict([('summary', summary), ('report', summary), ('exported', render_pieces(exported))]), 0
    platform = load_platform(sorted(set([piece['object_id'] for piece in pieces if piece['object_id']])))
    steps = make_plan(pieces, platform, overwrite)
    notes = [u'第 %d 个积木「%s」：%s' % (step['piece']['index'], step['piece']['name'], note)
             for step in steps for note in step['piece'].get('_notes', [])]
    if action == ACTION_PREVIEW:
        return _finish(action, steps, [], notes, begun, 2 if _count(steps, 'error') else 0)
    apply_steps(steps)
    return _finish(action, steps, [], notes, begun, 1 if _count(steps, 'failed') else 0)


def _finish(action, steps, errors, notes, begun, code):
    summary, report = build_report(_host(_base_url(u'cmdb')), action, steps, errors, notes, time.time() - begun)
    if errors and not steps:
        head = u'文本有 %d 处错误，没有写入任何数据' % len(errors)
        summary, report = head, u'%s\n\n%s' % (head, report)
    return (OrderedDict([(u'summary', summary), (u'report', report)])), code


def _print_help():
    sys.stdout.write(_output_text(__doc__))
    sys.stdout.flush()


def main():
    _init_logger()
    if _argv_value(u'h', u'help') is not None:
        _print_help()
        return None, 0
    if _argv_value(u'version') is not None:
        sys.stdout.write(TOOL_VERSION + u'\n')
        return None, 0
    global BASE_URLS
    action = _text(_input(u'action', u'')).strip()
    if action not in ACTIONS:
        raise GuardError(u'「操作类型」必填，只能是 预览 / 导入 / 导出（收到「%s」）' % (action or u'空'))
    text = _text(_input(u'policies', u''))
    for key, value in _argv_pairs():
        if key in (u'text-file', u'text_file') and value:
            with open(value, 'r') as stream:
                text = stream.read().decode(u'utf-8') if IS_PY2 else stream.read()
        elif key == u'stdin':
            text = sys.stdin.read()
    base = _argv_value(u'base-url', u'base_url')
    if base:
        for service in BASE_URLS:
            BASE_URLS[service] = u'%s:%d' % (_text(base).rstrip(u'/'), PORTS[service])
    overwrite = _text(_input(u'overwrite', YES_NO[0])).strip() or YES_NO[0]
    if overwrite not in YES_NO:
        raise GuardError(u'「内容不同时是否更新」只能是 是 / 否（收到「%s」）' % overwrite)
    object_id = _text(_input(u'object_id', u'')).strip()
    LOGGER.info(u'操作=%s overwrite=%s object_id=%s', action, overwrite, object_id or u'<空>')
    return run(action, text, object_id, overwrite == YES_NO[0])


def run_entry():
    u"""入口：命令行与平台执行都走这里（平台执行时入参由平台注入，没有命令行参数）。返回退出码。"""
    _init_logger()
    if _argv_value(u'h', u'help') is not None:
        _print_help()
        return 0
    if _argv_value(u'version') is not None:
        sys.stdout.write(TOOL_VERSION + u'\n')
        return 0
    outputs, code = None, None
    try:
        outputs, code = main()
    except GuardError as error:
        LOGGER.error(u'未执行：%s', _exception_text(error))
        outputs = OrderedDict([('summary', u'未执行：%s' % _exception_text(error)),
                                ('report', u'未执行：%s' % _exception_text(error))])
    except ApiError as error:
        LOGGER.error(u'接口调用失败：%s\n%s', _exception_text(error), _text(traceback.format_exc()))
        outputs = OrderedDict([('summary', u'中止：接口调用失败：%s' % _exception_text(error)),
                                ('report', u'中止：接口调用失败：%s\n建议：核对该服务地址与端口、组织号与用户；设 EASYOPS_LOG_LEVEL=DEBUG 重跑可看到每次请求。'
                                            % _exception_text(error))])
    except Exception as error:
        LOGGER.error(u'脚本异常：%s\n%s', _exception_text(error), _text(traceback.format_exc()))
        outputs = OrderedDict([('summary', u'中止：脚本异常：%s' % _exception_text(error)),
                                ('report', u'中止：脚本异常：%s\n%s' % (_exception_text(error), _text(traceback.format_exc())))])
    if code is None:                            # 中途异常：已经写过平台的按「有失败项」算（1），一个都没写的才是 2
        code = 1 if WRITTEN[0] else 2
    if code:
        LOGGER.error(u'%s', outputs['summary'])
    _emit(outputs)
    return code


if __name__ == u'__main__':
    sys.exit(run_entry())

