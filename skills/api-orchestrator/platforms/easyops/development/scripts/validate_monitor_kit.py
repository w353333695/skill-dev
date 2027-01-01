#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""校验 EasyOps 监控套件的包结构与附属资源契约（套件目录或 ZIP）。

查什么（遇到第一个问题就停，退出码 1）：
  · plugin.yaml 的 name / version；参数定义里动态取值与加密标志的搭配（凭证参数口径）；
  · src/*.py 与同名 .orig 是同一版本源码（逐字节相同，或 .py 只比 .orig 多一段文件头之后的参数注入段，见 same_source），
    且不含 ensure_ascii=False、from __future__ import、主机侧 DEBUG 日志文件；
  · 包内不含 __pycache__ / .pyc；
  · origin_metric.json / alias_metric.json / metric_set.json：结构、引用闭合、指标集、维度、显示名必须是中文；
  · resource_discovery_define.json：顶层数组，每项有 objectId / category / type；
  · alertRule/*.json（新流程的套件包不再带；存量成品包还带，所以内容校验保留）：规则字段齐全、条件策略名不重复、
    条件只引用套件定义过的指标、条件关系为 and 的策略按平台导入口径检查（andConditions / 策略级计数 / 间隔与生效时间）。

提醒（不算失败）：校验通过时如果包里有 alertRule/ 目录，在结果行后面多打印一行——新流程的套件包不再随包带告警规则，
告警内容以积木交付（formats/alert-kit/alert-policy-pieces.yaml）；存量套件下次升版时去掉。

用法：
  python3 validate_monitor_kit.py <套件目录或 ZIP>
  python3 validate_monitor_kit.py ../monitor-kits/router-monitoring
  python3 validate_monitor_kit.py ../../hub/monitor-kits/监控套件_路由器监控_1.4.7.zip
  -h, --help      显示本说明
  --version       显示校验器版本

校验 ZIP 时会在当前目录建临时目录 .monitor-kit-validation（已存在则报错，请删掉后重试），校验完删除；
多个人同时在同一目录跑时各换一个目录。
退出码：0 通过；1 校验失败（问题打到 stderr）；2 参数错误。
不连接任何环境；除上述临时目录外不写任何文件。
"""
import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

VERSION = "1.2.0"
# 参数注入段里的一行：<参数名> = os.environ.get("EASYOPS_COLLECTOR_<参数名>")。构建脚本可以把这段拼在 .orig 的文件头之后生成 .py
# （物理服务器IPMI监控的做法；2026-12-31 用户确认允许这种构建方式）。
INJECTED_PARAM_LINE = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*) = os\.environ\.get\("EASYOPS_COLLECTOR_\1"\)$')
CODING_LINE = re.compile(r"coding[:=]\s*[-\w.]+")
# 校验通过但包里仍带 alertRule/ 时的提醒（存量成品包还带；新流程的套件包不再随包带告警规则）
ALERT_RULE_REMINDER = ("提醒：包内带有 alertRule——新流程的套件包不再随包带告警规则，告警内容以积木交付"
                       "（formats/alert-kit/alert-policy-pieces.yaml）；存量套件下次升版时去掉。")


class ValidationError(Exception):
    pass


# 指标显示名里允许保留英文的专有名词（2026-12-24 用户立规：指标、维度别名的显示名都要是中文）。
# 维度没有这样的豁免：译名只在 scripts/dim_display_names.py 登记，各套件共用。
ENGLISH_METRIC_DISPLAY_NAMES = {"Domain ID"}
_CHINESE = re.compile("[一-鿿]")              # CJK 统一表意文字


def has_chinese(text):
    """显示名里有没有汉字。None、空串、纯英文或数字都算没有。"""
    return bool(text) and bool(_CHINESE.search(text))


def param_injection(source_text, orig_text):
    u""".py 比 .orig 多出来的「参数注入段」→ [(行号, 参数名)]；不是「只多了参数注入段」时返回 None。

    认可的形态（打包规范《监控套件 Python 源码与 .orig 配套文件》：.py 仅增加环境变量注入段，除注入段外正文应与 .orig 一致）：
      .orig 的前 k 行（k ≤ 2，shebang / 编码声明）原样 → 「import os」+ 若干行
      「<参数名> = os.environ.get("EASYOPS_COLLECTOR_<参数名>")」→ .orig 其余各行原样。
    注入段前后可以有空白行（平台导出包的两种真实形态：物理服务器Redfish监控的注入段前有一个空行，物理服务器SNMP监控的注入段后有一个空行），
    空白行不算正文差异。
    注入段必须紧跟文件头：不能插在编码声明之前（Python 2 的编码声明必须在第一或第二行），也不能插在正文中间；
    多一行别的代码、少一行、改一个字符都算不一致。
    """
    py_lines, orig_lines = source_text.split("\n"), orig_text.split("\n")
    for k in range(0, min(2, len(orig_lines)) + 1):
        if py_lines[:k] != orig_lines[:k]:
            continue
        if any(CODING_LINE.search(line) for line in orig_lines[k:min(2, len(orig_lines))]):
            continue                      # 注入点落在编码声明之前
        j = k
        while j < len(py_lines) and not py_lines[j].strip():
            j += 1
        if j >= len(py_lines) or py_lines[j].strip() != "import os":   # 注入段以 import os 开头（否则 os 未定义，脚本跑不起来）
            continue
        j += 1
        names = []
        while j < len(py_lines) and INJECTED_PARAM_LINE.match(py_lines[j].strip()):
            names.append(INJECTED_PARAM_LINE.match(py_lines[j].strip()).group(1))
            j += 1
        while j < len(py_lines) and not py_lines[j].strip():
            j += 1
        o = k                                   # .orig 在同一位置的空白行也跳过（两边各跳各的，只比正文）
        while o < len(orig_lines) and not orig_lines[o].strip():
            o += 1
        if names and py_lines[j:] == orig_lines[o:]:
            return [(k, name) for name in names]
    return None


def same_source(source_text, orig_text, param_names):
    u""".py 与 .orig 是否算「同一版本源码」：逐字节相同；或 .py 只比 .orig 多一段参数注入段，且注入的参数都在 plugin.yaml 里定义过。
    返回 None 表示一致，否则返回给用户看的原因。"""
    if source_text == orig_text:
        return None
    injected = param_injection(source_text, orig_text)
    if injected is None:
        return "与对应 .orig 内容不一致（既不是逐字节相同，也不只是多了文件头之后的参数注入段）"
    unknown = sorted(set(name for _, name in injected) - set(param_names))
    if unknown:
        return "的参数注入段读了 plugin.yaml 里没有定义的参数 %s" % unknown
    return None


def parse_params(text):
    u"""plugin.yaml 的 paramDefine → [{name, defaultValue, isFromSecret, isEncrypt}]。

    两种写法都认（平台导出的包多是展开写法，开发目录手写的多是行内写法）：
        行内：- {name: password, valueType: string, defaultValue: "", isFromSecret: true, isEncrypt: true}
        展开：- name: password
                valueType: string
                defaultValue: ""
                isFromSecret: true
    只看 paramDefine: 这一块（到下一个顶层键为止），别的列表里的 name 不算参数。
    2026-12-31 之前只认行内写法：19 个存量成品包里 9 个是展开写法，它们的凭证口径检查一直没跑到。
    """
    block_start = re.search(r"(?m)^paramDefine:[ \t]*(?:#.*)?$", text)
    if not block_start:
        return []
    rest = text[block_start.end():]
    next_key = re.search(r"(?m)^[A-Za-z_][\w-]*:", rest)
    block = rest[:next_key.start()] if next_key else rest
    params, current = [], None
    for raw in block.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        inline = re.search(r"\{name:\s*([^,}]+)", line)
        if inline:
            default = re.search(r"defaultValue:\s*([^,}]+)", line)
            params.append({
                "name": inline.group(1).strip(),
                "defaultValue": default.group(1).strip().strip("'\"") if default else "",
                "isFromSecret": bool(re.search(r"isFromSecret:\s*true", line)),
                "isEncrypt": bool(re.search(r"isEncrypt:\s*true", line)),
            })
            current = None
            continue
        expanded = re.match(r"^\s*-\s*name\s*:\s*(.+?)\s*$", line)
        if expanded:
            current = {"name": expanded.group(1).strip().strip("'\""), "defaultValue": "", "isFromSecret": False, "isEncrypt": False}
            params.append(current)
            continue
        field = re.match(r"^\s+([A-Za-z_]\w*)\s*:\s*(.*)$", line)
        if current is not None and field and field.group(1) in ("defaultValue", "isFromSecret", "isEncrypt"):
            value = field.group(2).split(" #", 1)[0].strip().strip("'\"")
            if field.group(1) == "defaultValue":
                current["defaultValue"] = value
            else:
                current[field.group(1)] = value.lower() == "true"
    return params


def load_json(path, label):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValidationError("%s 不是合法 JSON: %s" % (label, exc))


def dimension_labels(row):
    """原始指标的维度标签集合。

    脚本型套件把维度写在 labels；metricbeat 型套件（如通用交换机监控，平台导出格式）labels 为空、
    维度写在 tagDefine[].name。两种写法都认。
    """
    labels = set(row.get("labels") or [])
    labels.update(tag.get("name") for tag in (row.get("tagDefine") or []) if isinstance(tag, dict) and tag.get("name"))
    return labels


def validate_alert(data, label, metric_keys):
    required = ("name", "objectId", "priority", "_rule_name_format", "alertConditionStrategy", "cmdbInstanceStrategy")
    for key in required:
        if key not in data:
            raise ValidationError("%s 缺少字段 %s" % (label, key))
    if not isinstance(data["alertConditionStrategy"], list):
        raise ValidationError("%s.alertConditionStrategy 必须是数组" % label)
    if not isinstance(data["cmdbInstanceStrategy"], list):
        raise ValidationError("%s.cmdbInstanceStrategy 必须是数组，不能是对象" % label)
    strategy_names = set()                     # 一条规则可以有多组条件策略，但策略名不能重复（平台导入会拒绝）
    for index, strategy in enumerate(data["alertConditionStrategy"]):
        for key in ("name", "instanceId", "objectId", "conditionType", "multiConditions", "upgradeCondition"):
            if key not in strategy or strategy[key] in (None, ""):
                raise ValidationError("%s.alertConditionStrategy[%d] 缺少 %s" % (label, index, key))
        if not isinstance(strategy["multiConditions"], list):
            raise ValidationError("%s.alertConditionStrategy[%d].multiConditions 必须是数组" % (label, index))
        if strategy["name"] in strategy_names:
            raise ValidationError("%s.alertConditionStrategy[%d] 条件策略名重复：%s（一条规则里策略名不能重复）"
                                  % (label, index, strategy["name"]))
        strategy_names.add(strategy["name"])
        for condition in strategy["multiConditions"]:
            metric = condition.get("metricName")
            if metric and metric not in metric_keys:
                raise ValidationError("%s 引用了未定义指标 %s" % (label, metric))
        if (strategy.get("conditionsOperator") or "or") == "and":
            validate_and_strategy(strategy, label, index)
        elif strategy.get("andConditions"):
            raise ValidationError("%s.alertConditionStrategy[%d] 条件关系不是 and 却带了 andConditions" % (label, index))
    for index, strategy in enumerate(data["cmdbInstanceStrategy"]):
        if not isinstance(strategy, dict):
            raise ValidationError("%s.cmdbInstanceStrategy[%d] 必须是对象" % (label, index))
        for key in ("instanceId", "instances", "objectId"):
            if key not in strategy or not strategy[key]:
                raise ValidationError("%s.cmdbInstanceStrategy[%d] 缺少 %s" % (label, index, key))
        instances = strategy["instances"]
        if not isinstance(instances, dict) or not instances.get("objectId") or not instances.get("type"):
            raise ValidationError("%s.cmdbInstanceStrategy[%d].instances 必须包含 objectId/type" % (label, index))


def validate_and_strategy(strategy, label, index):
    """条件关系为「且」的条件策略（conditionsOperator=and），按平台导入时的校验口径检查。

    平台里 and 策略的结构与 or 不同：multiConditions 只列主指标（不带比较器），条件写在 andConditions 里
    （按等级分组），命中个数 / 判断窗口 / 恢复个数是策略级的。依据见 scripts/alert_status_and.py 的模块说明：
    collector_plugin_service checkAlertRules 要求 andConditions、multiConditions 都不能为空。
    """
    where = "%s.alertConditionStrategy[%d]" % (label, index)
    if not strategy.get("andConditions") or not isinstance(strategy["andConditions"], list):
        raise ValidationError("%s 条件关系为 and 时 andConditions 不能为空（平台导入会拒绝）" % where)
    main = set(condition.get("metricName") for condition in strategy["multiConditions"])
    for group in strategy["andConditions"]:
        if not isinstance(group, dict) or not group.get("level") or not group.get("metrics"):
            raise ValidationError("%s 的 andConditions 每组要有 level 和非空 metrics" % where)
        seen = set()
        for metric in group["metrics"]:
            if metric.get("name") not in main:
                raise ValidationError("%s 的 AND 条件引用了主指标之外的指标 %s" % (where, metric.get("name")))
            if not metric.get("comparator"):
                raise ValidationError("%s 的 AND 条件 %s 缺少 comparator" % (where, metric.get("name")))
            if metric.get("name") in seen:
                # 2026-12-16 用户在平台上实证：同一组里同一个指标写两条条件，只有一条生效
                raise ValidationError("%s 的同一组 AND 条件里指标 %s 出现了多次：平台对同一指标只保留一个条件，"
                                      "「状态码变化」和「状态不等于正常」要分别落在两个指标上" % (where, metric.get("name")))
            seen.add(metric.get("name"))
    for key in ("alertCount", "detectWindow"):
        if not strategy.get(key):
            raise ValidationError("%s 缺少策略级的 %s（and 规则对所有条件统一按它判断）" % (where, key))
    if "recoverCount" not in strategy:
        raise ValidationError("%s 缺少策略级的 recoverCount（0 表示不自动恢复）" % where)
    if not strategy.get("alertInterval") or strategy.get("effectiveTime") is None:
        raise ValidationError("%s 缺少 alertInterval 或 effectiveTime（平台导入会拒绝）" % where)


def validate_dir(root, require_name_match=False):
    plugin = root / "plugin.yaml"
    if not plugin.exists():
        raise ValidationError("缺少 plugin.yaml")
    text = plugin.read_text(encoding="utf-8")
    name = re.search(r"(?m)^name:\s*(.+?)\s*$", text)
    version = re.search(r"(?m)^version:\s*[\"']?([^\"'\s]+)", text)
    if not name or not name.group(1).strip():
        raise ValidationError("plugin.yaml 缺少 name")
    if not version or not version.group(1).strip():
        raise ValidationError("plugin.yaml 缺少 version")
    if require_name_match and root.name != name.group(1).strip():
        raise ValidationError("ZIP/目录名 %s 与 plugin.yaml.name %s 不一致" % (root.name, name.group(1).strip()))
    params = parse_params(text)                  # paramDefine 的行内写法、展开写法都认
    param_names = set(param["name"] for param in params)
    source_files = list((root / "src").glob("*.py")) if (root / "src").exists() else []
    for source in source_files:
        orig = source.with_suffix(".orig")
        if not orig.exists() or orig.stat().st_size == 0:
            raise ValidationError("缺少与 %s 对应的 src/%s.orig" % (source.name, source.stem))
        source_text = source.read_text(encoding="utf-8")
        orig_text = orig.read_text(encoding="utf-8")
        if "ensure_ascii=False" in source_text or "ensure_ascii=False" in orig_text:
            raise ValidationError("%s 使用 ensure_ascii=False；Python 2.7遇到非ASCII字节串会UnicodeDecodeError，请使用默认ASCII escape" % source.name)
        if re.search(r"(?m)^\s*from\s+__future__\s+import\b", source_text) or re.search(r"(?m)^\s*from\s+__future__\s+import\b", orig_text):
            raise ValidationError("%s 或对应 .orig 使用 from __future__ import；平台注入参数后 future 导入可能不在文件开头，请在 Python 2 语法下显式实现除法/输出" % source.name)
        if any(token in source_text or token in orig_text for token in ("debugLogPath", ".debug.log", "logging.FileHandler")):
            raise ValidationError("%s 或对应 .orig 配置主机侧DEBUG日志文件；监控诊断必须内存缓冲后经stdout前端协议输出" % source.name)
        mismatch = same_source(source_text, orig_text, param_names)
        if mismatch:
            raise ValidationError("%s %s" % (source.name, mismatch))
    for forbidden in root.rglob("*"):
        if forbidden.is_file() and ("__pycache__" in forbidden.parts or forbidden.suffix == ".pyc"):
            raise ValidationError("ZIP/目录禁止包含缓存文件: %s" % forbidden.relative_to(root))
    for param in params:
        param_name, default = param["name"], param["defaultValue"]
        from_secret, encrypt = param["isFromSecret"], param["isEncrypt"]
        if default.startswith("$.") and (from_secret or encrypt):
            raise ValidationError("paramDefine.%s 使用$.动态取值时 isFromSecret/isEncrypt 必须为false" % param_name)
        # 凭证参数口径（2026-11-20 按 DM监控套件 65dc3d3488b19 线上实证修正）：
        # 加密手填 = string/任意类型 + isFromSecret:true + isEncrypt:true + 配套隐藏
        # secretName 参数——缺 secretName 时 Secret 解密链路异常，手填值报 illegal
        # base64 data（vCenter 0.1.1/0.1.2 无 secretName 实测）。
        # 拦两类坏形态：① isFromSecret=true 无 secretName 配套；② 非 Secret 引用
        # 却 isEncrypt=true（明文直存+加密标志，下发 decrypt 必炸）。
        # 同名参数升级强制继承旧标志，改标志须评估继承（DM 形态同名继承一致则无需更名）。
        if not default.startswith("$.") and from_secret and "secretName" not in param_names:
            raise ValidationError("paramDefine.%s 启用isFromSecret但缺少配套secretName参数（display=false、use=collectorParams）；缺失时下发解密报illegal base64 data" % param_name)
        if not default.startswith("$.") and not from_secret and encrypt:
            raise ValidationError("paramDefine.%s 未走Secret引用却启用isEncrypt（明文直存+加密标志，下发decrypt报illegal base64 data）；加密手填请用isFromSecret=true+isEncrypt=true并配套secretName参数" % param_name)
    origin = load_json(root / "origin_metric.json", "origin_metric.json")
    metric_keys = {row.get("key") for row in origin if isinstance(row, dict) and row.get("key")}
    metric_sets = load_json(root / "metric_set.json", "metric_set.json")
    if not isinstance(metric_sets, list) or not metric_sets:
        raise ValidationError("metric_set.json 必须是非空数组")
    metric_set_names = set()
    for index, metric_set in enumerate(metric_sets):
        if not isinstance(metric_set, dict) or not metric_set.get("name"):
            raise ValidationError("metric_set.json[%d] 必须是包含非空 name 的对象，不能是字符串" % index)
        metric_set_names.add(metric_set["name"])
    alias_path = root / "alias_metric.json"
    aliases = load_json(alias_path, "alias_metric.json")
    if not isinstance(aliases, list) or not aliases:
        raise ValidationError("alias_metric.json 必须是非空数组")
    origin_dimensions = {
        row.get("key"): dimension_labels(row)
        for row in origin
        if isinstance(row, dict) and row.get("key")
    }
    # 告警绑定的是平台存储的指标名：脚本型套件原始指标键就是别名指标名；metricbeat 型套件
    # （如通用交换机监控）原始键带点（snmp.netware.*），告警引用下划线别名（OLAP 字段）。两类都算已定义。
    alias_names = {alias.get("name") for alias in aliases if isinstance(alias, dict) and alias.get("name")}
    for index, alias in enumerate(aliases):
        if not isinstance(alias, dict):
            raise ValidationError("alias_metric.json[%d] 必须是对象" % index)
        for key in ("name", "objectId", "dataType", "type", "dims", "metricSet", "originalMetrics"):
            if key not in alias:
                raise ValidationError("alias_metric.json[%d] 缺少 %s" % (index, key))
        if not isinstance(alias["dims"], list) or not isinstance(alias["metricSet"], list) or not isinstance(alias["originalMetrics"], list):
            raise ValidationError("alias_metric.json[%d] 的 dims/metricSet/originalMetrics 必须是数组" % index)
        unknown_metric_sets = set(alias["metricSet"]) - metric_set_names
        if unknown_metric_sets:
            raise ValidationError("alias_metric.json[%d] 引用了未定义指标集 %s" % (index, sorted(unknown_metric_sets)))
        unknown = set(alias["originalMetrics"]) - metric_keys
        if unknown:
            raise ValidationError("alias_metric.json[%d] 引用了未定义原始指标 %s" % (index, sorted(unknown)))
        # 别名维度的来源名：metricbeat 型套件 dimName 是下划线化的存储字段、originDimName 才对应原始指标标签；
        # 脚本型套件没有 originDimName，dimName 就是原始指标标签。
        alias_dimensions = {
            (row.get("originDimName") or row.get("dimName"))
            for row in alias["dims"] if isinstance(row, dict)
        }
        if len(alias["originalMetrics"]) == 1:
            expected_dimensions = origin_dimensions.get(alias["originalMetrics"][0], set())
            if alias_dimensions != expected_dimensions:
                raise ValidationError("alias_metric.json[%d] 维度 %s 与原始指标标签 %s 不一致" % (index, sorted(alias_dimensions), sorted(expected_dimensions)))
        # 指标、维度别名的显示名必须是中文（2026-12-24 用户立规）：平台的指标列表、告警里的维度名直接显示它们，
        # 留空或写英文，使用者看到的就是 ip、pool_name 这样的原始字段名。
        display = alias.get("displayName")
        if not has_chinese(display) and display not in ENGLISH_METRIC_DISPLAY_NAMES:
            raise ValidationError(
                "alias_metric.json[%d]（%s）的指标显示名不是中文：%r；专有名词要保留英文的，登记到 "
                "validate_monitor_kit.ENGLISH_METRIC_DISPLAY_NAMES" % (index, alias.get("name"), display))
        for dim in alias["dims"]:
            if isinstance(dim, dict) and not has_chinese(dim.get("dimDisplayName")):
                raise ValidationError(
                    "alias_metric.json[%d]（%s）的维度 %s 的显示名不是中文：%r；译名查 scripts/dim_display_names.py，"
                    "没登记的先登记" % (index, alias.get("name"), dim.get("dimName") or dim.get("originDimName"),
                                     dim.get("dimDisplayName")))
    # alertRule 的内容校验保留给存量成品包（2026-12-31 之前的包激活时会自动建一条规则）；新流程的套件包不再带这个目录，
    # 告警内容以积木交付。包里有它时内容照样要合法，只是校验通过后多打一行提醒（见 main）。
    alert_dir = root / "alertRule"
    if alert_dir.exists():
        for path in alert_dir.glob("*.json"):
            validate_alert(load_json(path, str(path)), str(path), metric_keys | alias_names)
    discovery = root / "resource_discovery_define.json"
    if discovery.exists():
        data = load_json(discovery, "resource_discovery_define.json")
        if not isinstance(data, list):
            raise ValidationError("resource_discovery_define.json 顶层必须是数组")
        for index, row in enumerate(data):
            if not isinstance(row, dict):
                raise ValidationError("resource_discovery_define.json[%d] 必须是对象" % index)
            for key in ("objectId", "category", "type"):
                if not row.get(key):
                    raise ValidationError("resource_discovery_define.json[%d] 缺少 %s" % (index, key))
    return "目录校验通过: %s (version=%s, metrics=%d, metricSets=%d)" % (name.group(1).strip(), version.group(1), len(metric_keys), len(metric_set_names))


def validate_zip(path):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        roots = {name.split("/", 1)[0] for name in names if "/" in name}
        if len(roots) != 1:
            raise ValidationError("ZIP 必须只有一个顶层套件目录，实际为 %s" % sorted(roots))
        root_name = next(iter(roots)) + "/"
        directories = {name for name in names if name.endswith("/")}
        for name in names:
            if name.endswith("/"):
                continue
            current = name.rsplit("/", 1)[0]
            missing = []
            while current:
                if current + "/" not in directories:
                    missing.append(current + "/")
                current = current.rsplit("/", 1)[0] if "/" in current else ""
            if missing:
                raise ValidationError("ZIP 文件 %s 缺少显式父目录条目 %s；EasyOps Go解压器不会自动创建父目录" % (name, sorted(missing)))
        temp = Path(".monitor-kit-validation")
        if temp.exists():
            raise ValidationError("临时校验目录已存在，请删除后重试: %s" % temp)
        temp.mkdir()
        try:
            archive.extractall(temp)
            return validate_dir(temp / root_name.rstrip("/"), require_name_match=True)
        finally:
            for child in sorted(temp.rglob("*"), reverse=True):
                if child.is_file():
                    child.unlink()
                elif child.is_dir():
                    child.rmdir()
            temp.rmdir()


def has_alert_rule(path):
    u"""套件目录或 ZIP 里有没有 alertRule/ 目录（只看条目名，不解压）。"""
    path = Path(path)
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(str(path)) as archive:
            return any("/alertRule/" in name or name.endswith("alertRule/") for name in archive.namelist())
    return (path / "alertRule").is_dir()


def main():
    parser = argparse.ArgumentParser(
        description=u"校验 EasyOps 监控套件目录或 ZIP 的结构、指标集、告警和资源发现契约（详细说明见 -h）",
        epilog=(
            u"示例:\n"
            u"  python3 validate_monitor_kit.py ../monitor-kits/router-monitoring\n"
            u"  python3 validate_monitor_kit.py ../../hub/monitor-kits/监控套件_路由器监控_1.4.7.zip\n"
            u"\n"
            u"退出码: 0 通过; 1 校验失败; 2 参数错误\n"
            u"注意: 校验 ZIP 时在当前目录建临时目录 .monitor-kit-validation，并发运行时各换一个目录；"
            u"包里带 alertRule/ 时通过后多打一行提醒（不算失败）"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("package", help=u"套件目录或 ZIP 文件")
    parser.add_argument("--version", action="version", version=u"%(prog)s " + VERSION)
    args = parser.parse_args()
    path = Path(args.package)
    try:
        result = validate_zip(path) if path.suffix.lower() == ".zip" else validate_dir(path)
        carried = has_alert_rule(path)
    except ValidationError as exc:
        print(u"校验失败: %s" % exc, file=sys.stderr)
        return 1
    print(result)
    if carried:
        print(ALERT_RULE_REMINDER)
    return 0


if __name__ == "__main__":
    sys.exit(main())
