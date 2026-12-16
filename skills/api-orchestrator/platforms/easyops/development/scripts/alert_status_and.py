#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「状态码发生变化 且 不等于正常值」告警规则（条件关系为 AND）的构造工具。

路由器监控、光纤交换机监控、通用交换机监控三个套件的构建脚本共用本模块，生成两样东西：
  · 套件包内的告警规则 JSON（alertConditionStrategy 里放一条 conditionsOperator=and 的条件策略）；
  · 告警模板 xlsx（一行规则：J 列条件关系写 and，R 列写主指标，N 列写 AND 告警多条件）。

平台里「条件关系 = 且」的条件策略与「或」不是同一种结构：
  · multiConditions（复合告警条件）：只列主指标——指标名、显示名、单位、维度，不带比较器；
  · andConditions（AND 告警多条件）：按告警等级分组，每组列出要同时满足的条件
    [{level, metrics: [{name, comparator, threshold, displayThreshold, displayUnit, unit, mode, tolerance}]}]；
  · alertCount / detectWindow / recoverCount 是策略级的，对所有条件统一生效：
    「所有指标连续 detectWindow 点命中 alertCount 点」触发，「任一指标持续 recoverCount 点不满足」自动解除。

为什么要拆成单独一条规则：端口状态只在「变成非正常值」时报，需要「状态码发生变化」和「状态码不等于正常值」
两个条件同时成立；常规阈值是「任一条件命中即报」。两种条件关系不能放在同一条规则里。

依据（本地源码，2026-12-16 核对）：
  · 前端 events/Functions/formatThresholdStrategyFormValueV2.yaml：条件关系为且时提交的就是上面这组字段；
  · collector_plugin_service imexport_service.go checkAlertRules：conditionsOperator=and 时 andConditions、
    multiConditions 都不能为空，alertInterval、effectiveTime 必填；同一批导入里规则名、各级策略名不能重复；
  · alert_service internal/alert_condition_util：AND 条件的比较器支持 bigger_than / smaller_than / equal /
    unequal / diff（突增突降，threshold 是 [变化值, 变化率] 数组）。

用法（被构建脚本 import）:
  strategy = status_and_strategy(...)            # AND 条件策略（dict）
  cells = status_and_xlsx_cells(strategy, ...)   # xlsx 第 3 行要写的单元格
  write_xlsx(BASE_XLSX, target, cells)           # 以底版为底写出单行模板

没法离线验证的：告警引擎对「同一指标上突增突降 + 不等于 1」的实际触发与恢复行为，Excel 导入对 and 行的解析。
两者都须在目标环境用一个测试端口验证后再批量导入。
本模块不连接任何环境，不读写套件目录以外的文件。
"""
import hashlib
import json
import re
import zipfile

from openpyxl import load_workbook

NORMAL_STATUS = 1                 # 端口运行状态的正常值：IF-MIB ifOperStatus=1（up）；光纤交换机映射后的 1（在线）
EFFECTIVE_TIME = {"type": "static", "static": {"dayStartTime": "00:00:00", "dayEndTime": "23:59:59", "dayOfWeek": [1, 2, 3, 4, 5, 6, 0]}}
EVENT_FILTER = {"type": "filter", "filter": {"conditionGroup": [{"conditionList": []}]}}


def stable_id(prefix, seed):
    """由名称推出的固定 12 位 id（同一规则每次构建得到同一个 instanceId）。"""
    return "%s-%s" % (prefix, hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12])


def status_and_strategy(metric, display_name, dims, levels, object_id, name, normal=NORMAL_STATUS, unit="",
                        effective_time=None, alert_interval=60):
    """一条「状态码发生变化 且 不等于正常值」的 AND 条件策略。

    metric / display_name / dims：主指标及其别名定义里的维度（alias_metric.json 的 dims 数组）。
    levels：告警等级列表；每个等级一组条件，全部条件同时成立才报该等级。
    连续 1 点命中 1 点触发；recoverCount=0 不自动恢复（状态类告警的既定口径：须人工确认关闭）。
    """
    if not levels:
        raise ValueError("AND 条件策略至少要有一个告警等级")
    and_conditions = [{
        "level": level,
        "metrics": [
            {
                # 突增突降：threshold 是 [变化值, 变化率]，[null, null] = 任意跃变都算（与「或」规则里的写法一致）
                "name": metric, "comparator": "diff", "threshold": [None, None], "displayThreshold": [None, None],
                "displayUnit": "", "unit": unit, "mode": "static", "tolerance": 0,
            },
            {
                "name": metric, "comparator": "unequal", "threshold": normal, "displayThreshold": normal,
                "displayUnit": "", "unit": unit, "mode": "static", "tolerance": 0,
            },
        ],
    } for level in levels]
    return {
        "instanceId": stable_id("alertConditions-strategy", object_id + "/" + name),
        "name": name,
        "objectId": object_id,
        "conditionType": "metricThreshold",
        "conditionsOperator": "and",
        "multiConditions": [{
            "metricName": metric, "metricDisplayName": display_name, "metricUnit": unit,
            "alertDims": [], "dims": [dict(dim) for dim in dims], "mode": "static",
        }],
        "andConditions": and_conditions,
        "granularity": None,
        "alertCount": 1,
        "detectWindow": 1,
        "recoverCount": 0,
        "effectiveTime": dict(effective_time or EFFECTIVE_TIME),
        "alertInterval": alert_interval,
        "eventFilterQuery": json.loads(json.dumps(EVENT_FILTER)),
        "upgradeCondition": {"enable": False},
    }


def status_and_rule(base_rule, strategy, name, rule_name_format, source_template, target_name_format):
    """套件包内的告警规则 JSON：沿用常规规则的外壳（资源模型、优先级、目标范围），只换名字和条件策略。

    同一批导入里规则名和策略名不能重复，所以规则名、目标策略名都与常规规则不同。
    """
    instance_strategy = dict(base_rule["cmdbInstanceStrategy"][0])
    instance_strategy["instanceId"] = stable_id("instances-strategy", strategy["objectId"] + "/" + target_name_format)
    instance_strategy["name"] = target_name_format
    return {
        "name": name,
        "objectId": strategy["objectId"],
        "priority": base_rule.get("priority", 50),
        "_rule_name_format": rule_name_format,
        "_source_template": source_template,
        "alertConditionStrategy": [strategy],
        "alertGroupStrategy": None,
        "alertMetricFillStrategy": None,
        "alertNotifyStrategy": None,
        "cmdbInstanceStrategy": [instance_strategy],
    }


def status_and_xlsx_cells(strategy, template_name, rule_name_format, strategy_name, target_name_format,
                          notify_name_format, description, rule_description, notify_description):
    """告警模板 xlsx 第 3 行要写的单元格（列位置见底版两行表头）。

    常规模板只改描述和复合告警条件两格；AND 规则还要改名称类单元格和策略级的命中个数、判断窗口、恢复个数。
    """
    return {
        "A3": template_name,                                   # 模板名称
        "B3": strategy["objectId"],                            # 资源模型
        "C3": rule_name_format,                                # 规则名称格式
        "E3": strategy_name,                                   # 条件策略名称格式
        "F3": strategy["alertCount"],                          # 告警命中个数（策略级：所有指标统一）
        "G3": strategy["alertInterval"],                       # 告警间隔
        "J3": strategy["conditionsOperator"],                  # 复合条件关系：and
        "K3": strategy["detectWindow"],                        # 告警判断窗口（策略级）
        "L3": strategy["granularity"],                          # 粒度
        "M3": description,                                     # 条件策略描述
        "N3": json.dumps(strategy["andConditions"], ensure_ascii=False, separators=(",", ":")),     # AND 告警多条件
        "R3": json.dumps(strategy["multiConditions"], ensure_ascii=False, separators=(",", ":")),  # 复合告警条件（主指标）
        "U3": strategy["recoverCount"],                        # 告警恢复个数（策略级）
        "W3": target_name_format,                              # 目标策略名称格式
        "X3": rule_description,                                # 规则描述
        "AX3": notify_name_format,                             # 通知策略名称格式
        "BD3": notify_description,                             # 通知策略描述
    }


def write_xlsx(base, target, cells):
    """以底版为底，只写 cells 里的单元格，保存到 target；内部时间戳统一成 1980-01-01（保证每次构建哈希相同）。"""
    workbook = load_workbook(base)
    sheet = workbook.active
    for cell, value in cells.items():
        sheet[cell] = value
    workbook.save(target)
    _normalize_zip_timestamps(target)
    return target


def _normalize_zip_timestamps(path):
    """把 xlsx 内部 zip 条目的时间戳统一成 1980-01-01（openpyxl 会写入当前时间，导致每次 sha256 不同）。"""
    with zipfile.ZipFile(path) as source:
        entries = [(item.filename, source.read(item.filename)) for item in sorted(source.infolist(), key=lambda i: i.filename)]
    with zipfile.ZipFile(path, "w") as target:
        for arcname, data in entries:
            if arcname == "docProps/core.xml":
                # openpyxl 的 save_workbook 会把“修改时间”强制写成当前时间，这里改回固定值
                data = re.sub(br"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)",
                              br"\g<1>1980-01-01T00:00:00Z\g<2>", data)
            info = zipfile.ZipInfo(arcname, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(info, data)
