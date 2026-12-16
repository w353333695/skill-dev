#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「状态码发生变化 且 实际状态不等于正常值」告警条件策略（条件关系为 AND）的构造工具。

路由器监控、光纤交换机监控、通用交换机监控三个套件的构建脚本共用本模块，生成两样东西：
  · 套件包内的告警规则 JSON：把「且」策略并进常规阈值那条规则的 alertConditionStrategy（一条规则、多组策略）；
  · 告警模板 xlsx：一个模板、一条规则、多行——每行一组条件策略，规则信息各列相同。

为什么要两个指标（2026-12-16 用户指正）：平台「且」条件组里每个指标只保留一个比较器，同一个指标写两条
（突增突降 + 不等于 1）只有一条生效。所以「状态码发生变化」和「状态不等于正常」分别落在两个指标上：
  · 状态码指标（数值）：comparator=diff（突增突降），[null, null] 表示任意变化；
  · 实际状态指标（文本）：comparator=unequal，threshold 是正常值的文本（如 "up"）。

平台里「条件关系 = 且」的条件策略与「或」不是同一种结构：
  · multiConditions（复合告警条件）：只列主指标——指标名、显示名、单位、维度，不带比较器；
  · andConditions（AND 告警多条件）：按告警等级分组，每组列出要同时满足的条件，每个指标一条
    [{level, metrics: [{name, comparator, threshold, displayThreshold, displayUnit, unit, mode, tolerance}]}]；
  · alertCount / detectWindow / recoverCount 是策略级的，对所有条件统一生效。

一条规则可以有多组条件策略（规则 JSON 的 alertConditionStrategy 是数组，平台导入校验要求同一批里
策略名不重复）。xlsx 一行放得下一组条件策略的列，所以一条规则有几组策略就是几行，规则信息各列相同。
多行 xlsx 的导入行为（合并成一条规则还是各成一条）没有样例可查，见各套件 readme 的「须在使用前验证」。

依据（本地源码，2026-12-16 核对）：
  · 前端 events/Functions/formatThresholdStrategyFormValueV2.yaml：条件关系为且时提交的就是上面这组字段；
  · collector_plugin_service imexport_service.go checkAlertRules：conditionsOperator=and 时 andConditions、
    multiConditions 都不能为空，alertInterval、effectiveTime 必填；同一批导入里规则名与各级策略名不能重复；
  · alert_service internal/alert_condition_util：AND 条件的比较器支持 bigger_than / smaller_than / equal /
    unequal / diff（突增突降，threshold 是 [变化值, 变化率] 数组）；文本指标的阈值是字符串。

用法（被构建脚本 import）:
  strategy = status_and_strategy(...)                    # 「且」条件策略（dict）
  merge_into_rule(rule, [strategy, ...])                 # 并进规则（替换已有的「且」策略，保留「或」策略）
  write_rule_xlsx(base, target, regular_cells, rows)     # 写出多行模板

本模块不连接任何环境，不读写调用方指定的文件以外的任何文件。
"""
import copy
import hashlib
import json
import re
import zipfile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

EFFECTIVE_TIME = {"type": "static", "static": {"dayStartTime": "00:00:00", "dayEndTime": "23:59:59", "dayOfWeek": [1, 2, 3, 4, 5, 6, 0]}}
EVENT_FILTER = {"type": "filter", "filter": {"conditionGroup": [{"conditionList": []}]}}
# xlsx 里「告警条件策略」这一组的列（第 3 行起每行一组）：条件策略名称格式 … 告警恢复个数
STRATEGY_COLUMNS = ("E", "F", "G", "H", "I", "J", "K", "L", "M", "N", "O", "P", "Q", "R", "S", "T", "U")
FIRST_DATA_ROW = 3


def stable_id(prefix, seed):
    """由名称推出的固定 12 位 id（同一规则每次构建得到同一个 instanceId）。"""
    return "%s-%s" % (prefix, hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12])


def status_and_strategy(code_metric, code_display, code_dims, state_metric, state_display, state_dims, normal_text,
                        levels, object_id, name, effective_time=None, alert_interval=60):
    """一条「状态码发生变化 且 实际状态不等于正常值」的条件策略（两个指标各一个条件）。

    code_*：状态码指标（数值）的名称、显示名、别名定义里的维度；
    state_*：实际状态指标（文本）的名称、显示名、维度；
    normal_text：实际状态的正常值（如 "up"），不等于它即视为非正常；
    levels：告警等级列表，每个等级一组条件，组内两个条件同时成立才报该等级。
    连续 1 点命中 1 点触发；recoverCount=0 不自动恢复（状态类告警的既定口径：须人工确认关闭）。
    """
    if not levels:
        raise ValueError("「且」条件策略至少要有一个告警等级")
    if code_metric == state_metric:
        raise ValueError("状态码指标与实际状态指标必须是两个不同的指标：平台对同一指标只保留一个条件")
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
    return {
        "instanceId": stable_id("alertConditions-strategy", object_id + "/" + name),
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
        "effectiveTime": json.loads(json.dumps(effective_time or EFFECTIVE_TIME)),
        "alertInterval": alert_interval,
        "eventFilterQuery": json.loads(json.dumps(EVENT_FILTER)),
        "upgradeCondition": {"enable": False},
    }


def merge_into_rule(rule, strategies):
    """把「且」策略并进规则：规则里已有的「且」策略被替换，「或」策略原样保留，顺序为「或」在前。

    同一批导入里条件策略名不能重复，重名直接报错而不是悄悄覆盖。
    """
    kept = [item for item in rule["alertConditionStrategy"] if (item.get("conditionsOperator") or "or") == "or"]
    names = [item["name"] for item in kept]
    for strategy in strategies:
        if strategy["name"] in names:
            raise ValueError("条件策略名重复：%s" % strategy["name"])
        names.append(strategy["name"])
    rule["alertConditionStrategy"] = kept + [json.loads(json.dumps(item)) for item in strategies]
    return rule


def strategy_cells(strategy, name_format, description):
    """「且」策略那一行里属于条件策略组的单元格：{列字母: 值}（行号由 write_rule_xlsx 填）。"""
    return {
        "E": name_format,                                   # 条件策略名称格式
        "F": strategy["alertCount"],                        # 告警命中个数（策略级：所有指标统一）
        "G": strategy["alertInterval"],                     # 告警间隔
        "J": strategy["conditionsOperator"],                # 复合条件关系：and
        "K": strategy["detectWindow"],                      # 告警判断窗口（策略级）
        "L": strategy["granularity"],                       # 粒度
        "M": description,                                   # 描述
        "N": json.dumps(strategy["andConditions"], ensure_ascii=False, separators=(",", ":")),      # AND 告警多条件
        "R": json.dumps(strategy["multiConditions"], ensure_ascii=False, separators=(",", ":")),   # 复合告警条件（主指标）
        "U": strategy["recoverCount"],                      # 告警恢复个数（策略级）
    }


def write_rule_xlsx(base, target, regular_cells, status_rows):
    """写出一个告警模板：一条规则、多行条件策略。

    base：已验证可导入的底版（两行表头 + 一行规则数据）。
    regular_cells：第 3 行（常规阈值策略）要写的单元格 {列字母: 值}，没写的保持底版原值。
    status_rows：[(strategy, 条件策略名称格式, 描述), …]，每个追加一行；新行先整行复制第 3 行
    （规则信息、目标策略、通知策略各列相同），再改写条件策略组的列。
    内部时间戳统一成 1980-01-01，保证每次构建哈希相同。
    """
    workbook = load_workbook(base)
    sheet = workbook.active
    for column, value in regular_cells.items():
        sheet["%s%d" % (column, FIRST_DATA_ROW)] = value
    for offset in range(1, len(status_rows) + 1):
        row = FIRST_DATA_ROW + offset
        for index in range(1, sheet.max_column + 1):
            source, target_cell = sheet.cell(FIRST_DATA_ROW, index), sheet.cell(row, index)
            target_cell.value = source.value
            target_cell._style = copy.copy(source._style)
        sheet.row_dimensions[row].height = sheet.row_dimensions[FIRST_DATA_ROW].height
    for offset, (strategy, name_format, description) in enumerate(status_rows, 1):
        for column, value in strategy_cells(strategy, name_format, description).items():
            sheet["%s%d" % (column, FIRST_DATA_ROW + offset)] = value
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
