#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""「状态码发生变化 且 实际状态不等于正常值」告警条件策略（条件关系为 AND）的构造工具。

路由器监控、光纤交换机监控、交换机监控三个套件的构建脚本用本模块生成「且」策略对象，再经
development/scripts/alert_pieces.py 转成告警条件积木（hub/alert-policy/conditions/告警条件_<套件名>.txt）。
本模块只构造策略对象，不写文件、不连环境。

为什么要两个指标（2026-12-16 用户指正）：平台「且」条件组里每个指标只保留一个比较器，同一个指标写两条
（突增突降 + 不等于 1）只有一条生效。所以「状态码发生变化」和「状态不等于正常」分别落在两个指标上：
  · 状态码指标（数值）：comparator=diff（突增突降），threshold=[null, null] 表示任意变化；
  · 实际状态指标（文本）：comparator=unequal，threshold 是正常值的文本（如 "up"）。

「条件关系 = 且」的条件策略与「或」不是同一种结构（字段与取值见 formats/alert-kit/alert-rule-template.yaml）：
  · multiConditions（复合告警条件）：只列主指标——指标名、显示名、单位、维度，不带比较器；
  · andConditions（AND 告警多条件）：按告警等级分组，每组列出要同时满足的条件，每个指标一条
    [{level, metrics: [{name, comparator, threshold, displayThreshold, displayUnit, unit, mode, tolerance}]}]；
  · alertCount / detectWindow / recoverCount 是策略级的，对所有条件统一生效；本模块固定为
    连续 1 点命中 1 点触发（alertCount=1、detectWindow=1）、recoverCount=0 不自动恢复——状态类告警的既定口径，
    须人工确认关闭；
  · 同一组里同一个指标只能出现一次；不同指标不能用「且」连起来要求它们「同时变化」，一种状态写一段积木。

平台导入校验（collector_plugin_service checkAlertRules）：conditionsOperator=and 时 andConditions、
multiConditions 都不能为空，alertInterval、effectiveTime 必填；告警通道对「且」条件的实际触发与恢复行为
没有离线验证手段，导入前先在目标环境用一个测试端口验证（见各套件 readme 的「须在使用前验证」）。

依据（本地源码，2026-12-16 核对）：
  · 前端 events/Functions/formatThresholdStrategyFormValueV2.yaml：条件关系为且时提交的就是上面这组字段；
  · alert_service internal/alert_condition_util：AND 条件的比较器支持 bigger_than / smaller_than / equal /
    unequal / diff（突增突降，threshold 是 [变化值, 变化率] 数组）；文本指标的阈值是字符串。

用法（被构建脚本 import）:
    strategy = status_and_strategy(...)        # 「且」条件策略（dict，套件导入器格式 / 平台 ALERT_CONDITION_STRATEGY 同形）
    piece = alert_pieces.condition_piece(strategy, kit=..., kit_version=..., name=..., source=...)
"""
import json

EFFECTIVE_TIME = {"type": "static", "static": {"dayStartTime": "00:00:00", "dayEndTime": "23:59:59", "dayOfWeek": [1, 2, 3, 4, 5, 6, 0]}}
EVENT_FILTER = {"type": "filter", "filter": {"conditionGroup": [{"conditionList": []}]}}
ALERT_INTERVAL = 60          # 告警收敛（分钟）：这段时间内相同告警不再发；三个套件的常规阈值与「且」策略一致


def _copy(value):
    return json.loads(json.dumps(value))


def status_and_strategy(code_metric, code_display, code_dims, state_metric, state_display, state_dims, normal_text,
                        levels, object_id, name, effective_time=None, alert_interval=ALERT_INTERVAL, description=None):
    u"""一条「状态码发生变化 且 实际状态不等于正常值」的条件策略（两个指标各一个条件）。

    code_*：状态码指标（数值）的名称、显示名、别名定义里的维度；
    state_*：实际状态指标（文本）的名称、显示名、维度；
    normal_text：实际状态的正常值（如 "up"），不等于它即视为非正常；
    levels：告警等级列表，每个等级一组条件，组内两个条件同时成立才报该等级；
    description：可选，写进平台策略的描述字段。
    连续 1 点命中 1 点触发；recoverCount=0 不自动恢复（状态类告警的既定口径：须人工确认关闭）。
    """
    if not levels:
        raise ValueError(u"「且」条件策略至少要有一个告警等级")
    if code_metric == state_metric:
        raise ValueError(u"状态码指标与实际状态指标必须是两个不同的指标：平台对同一指标只保留一个条件")
    and_conditions = [{
        "level": level,
        "metrics": [
            {
                "name": code_metric, "comparator": "diff", "threshold": [None, None], "displayThreshold": [None, None],
                "displayUnit": "", "unit": "", "mode": "static", "tolerance": 0,
            },
            {
                "name": state_metric, "comparator": "unequal", "threshold": normal_text, "displayThreshold": normal_text,
                "displayUnit": "", "unit": "", "mode": "static", "tolerance": 0,
            },
        ],
    } for level in levels]
    strategy = {
        "name": name,
        "objectId": object_id,
        "conditionType": "metricThreshold",
        "conditionsOperator": "and",
        "multiConditions": [
            {"metricName": code_metric, "metricDisplayName": code_display, "metricUnit": "",
             "alertDims": [], "dims": [dict(dim) for dim in code_dims], "mode": "static"},
            {"metricName": state_metric, "metricDisplayName": state_display, "metricUnit": "",
             "alertDims": [], "dims": [dict(dim) for dim in state_dims], "mode": "static"},
        ],
        "andConditions": and_conditions,
        "granularity": None,
        "alertCount": 1,
        "detectWindow": 1,
        "recoverCount": 0,
        "effectiveTime": _copy(effective_time or EFFECTIVE_TIME),
        "alertInterval": alert_interval,
        "eventFilterQuery": _copy(EVENT_FILTER),
        "upgradeCondition": {"enable": False},
    }
    if description:
        strategy["description"] = description
    return strategy
