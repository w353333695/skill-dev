#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""abac_policy_tool.py —— EasyOps ABAC 权限策略：规格校验 + 生成「CMDB 实例导出格式」的 Excel。

策略在 EasyOps 里是 CMDB 模型 PERMISSION_POLICY@ONEMODEL（权限中心ABAC策略）的实例。本工具把
「策略规格 JSON」校验并展开成该模型的实例，输出：
  · xlsx   —— 与平台「实例导出 Excel」（instance_excel.export）同格式的文件，可直接导入；
  · JSON   —— 同一批实例的结构化数据，供 object_instance.import 或 policy.create 使用；
  · 校验体 —— 每条策略一份 policy.statement_validate 的请求体，交给平台再校验一遍（不落库）。

自然语言 → 策略规格 JSON 的翻译由调用方（LLM + platforms 知识）完成；本工具只做确定性的
校验与渲染，不访问网络、不写平台。

用法（编排侧 Python 3 + openpyxl；只读写本地文件）:
  # 0) 取现网权限点目录（策略能写哪些动作、各动作属于哪个模块，以现网为准）
  scripts/run.sh --spec easyops-permission.yaml resource_action search --all \\
    --page 1 --pageSize 100 > actions.ndjson
  #    要带上权限点的默认规则（影响提示用）时改从 CMDB 取：
  scripts/run.sh --spec easyops-cmdb.yaml object_instance search PERMISSION_RESOURCE_ACTION@ONEMODEL --all \\
    --body '{"fields":["id","accessLevel","resource","resourceType","isDefaultPolicy","defaultPolicy","memo","disable","system_module.id","system_module.name"],"page":1,"page_size":300}' > actions.ndjson
  # 1) 只校验（不写任何文件）
  python3 abac_policy_tool.py check --spec policies.json --catalog actions.ndjson
  # 2) 生成 Excel + 实例 JSON
  python3 abac_policy_tool.py build --spec policies.json --catalog actions.ndjson \\
    --groups groups.ndjson --roles roles.ndjson \\
    --xlsx out.xlsx --instances out_instances.json
  # 3) 读回一份平台导出的策略 Excel（对账、解读、转成实例 JSON）
  python3 abac_policy_tool.py parse --xlsx export.xlsx --instances parsed.json
  # 4) 用中文解读一份规格 / Excel / 实例 JSON
  python3 abac_policy_tool.py explain --xlsx out.xlsx --catalog actions.ndjson
  # 5) 给一批模型配「只有创建者或关联用户才能增删改查」：先取模型详情（清单里的模型及其父模型都要），再分析、生成规格
  mkdir -p models && while read -r id; do scripts/run.sh --spec easyops-cmdb.yaml \\
    object_model detail "$id" --ignoreAttrPermission=true > "models/$id.json"; done < object-ids.txt
  python3 abac_policy_tool.py relations --model-dir models --object-ids object-ids.txt
  python3 abac_policy_tool.py own-spec --model-dir models --object-ids object-ids.txt \\
    --name-prefix "【E2E】" --out policies.json
  # 5b) 关系人按每个模型实际有的关系找（系统族沿所属关系取系统负责人、其他设备取自身负责人之类的关系、
  #     用户组 / 组织架构 / 用户各按本人所在范围），并可合并成一条策略。模型详情目录里还要有部署链上的模型：
  #     APP_SYSTEM@ONEMODEL、APPLICATION@ONEMODEL、SERVICE_SET@ONEMODEL、SERVICE@ONEMODEL、HOST
  python3 abac_policy_tool.py own-spec --rule actual --merge --name "全部模型 仅创建者或关系人可操作" \
    --model-dir models --object-ids object-ids.txt --out policies.json
  #     生成的每条关系路径都要在目标环境核实：对该模型发一次只读查询 query={<路径去掉末段>: {$exists: true}}，
  #     路径不存在时 CMDB 报 Invalid query field。换环境必须用那个环境的模型详情重新生成。
  # 5c) 用户给了平台导出的模型定义 JSON（JSON 数组）时以它为准：导出里只有各模型自己定义的关系，
  #     先转成模型详情目录并补上继承来的关系（父模型、部署链上的平台内置模型从另一个详情目录取），再 own-spec --rule actual
  python3 abac_policy_tool.py models-from-export --export models-export.json --platform-dir platform-models \
    --out models-from-export --provenance provenance.json
  #     系统上有哪些负责人角色以这份 JSON 为准，不要因为手头的环境没有就改用现网模型。
  #     模型不在导出里、但和导出里的模型有关联时（如制品、应用服务挂在应用下）：--also 把它们的平台内置定义一并放入；
  #     own-spec --under-application 让它们只经「所属应用 → 系统」找系统的负责人角色（外加创建者）。
  python3 abac_policy_tool.py own-spec --rule actual --merge --name <策略名> --model-dir models-from-export \
      --object-ids models-export.json --under-application _ARTIFACT,SERVICE@ONEMODEL --out policies.json

策略规格 JSON（--spec）:
  {
    "policies": [{
      "name": "策略名（全模型唯一）",          # 必填
      "effect": "allow",                      # 必填，allow | deny
      "memo": "备注（可写自然语言原话）",
      "allUser": false,                       # true=对所有用户生效
      "disable": false,                       # true=建好后先禁用
      "user_groups": ["用户组名称"],           # 绑定主体（按显示名）
      "roles": ["角色名称"],
      "statements": [                         # 必填，至少一条
        {"resource": "HOST",                  # 授权对象=模型 ID；权限点资源为 * 时必填
         "level": "read_only",                # 捷径：read_only | operate | all（见 BUNDLES），仅适用 CMDB:instance 模块
         "actions": ["cmdb:instance:export"], # 与 level 取并集；不用 level 时写全
         "filters": "[{}]"}                   # 过滤条件：JSON 数组/对象，或含模板占位符的字符串；[{}]=全部
      ]
    }]
  }

过滤条件里的占位符（平台运行时渲染）:
  {{.Session.User}}       当前用户名
  {{.Session.Identity}}   当前用户的身份集合，渲染成 ["用户名", ":用户组id", ...]
                          写在 JSON 里时不加引号：{"owner.name":{"$in":{{.Session.Identity}}}}
  {{.Prepare.<字段>}}     仅 columnDB 资源，配合 columnDBSearchPrepare 使用

权限档位（level，与平台内置策略模板的规则逐条一致，源码 scripts/gen_policy_template.py:7-154）:
  read_only  查看(access) 提交变更(apply) 操作(operate) 导出(export) 列表(list)
  operate    删除(delete) 编辑(update) + 查看/提交变更/操作/列表
  all        删除 编辑 新建(create) + 导出 + 查看/提交变更/操作/列表

输出格式与平台导出的对应关系（2026-12-23 对 192.168.110.24 的真实导出逐项核对）:
  · sheet 名 sheet1；两行表头（结构体属性跨列）；列顺序=模型属性顺序+关系；
  · 一条策略的每条规则占一行，策略级字段纵向合并；全部是字符串单元格；
  · 关系列（role / user_group）填对端显示名，多个用 ; 连接；
  · 奇数序号的策略整行浅蓝底（FFDBEEF4）；枚举/布尔列带下拉校验；列宽 20。

退出码:
  0  成功（可能有提醒 W，见输出）
  2  规格校验不通过（E），未写任何文件
  1  用法或读写错误

安全提示:
  · 给某个「资源 × 动作」配置策略后，这个动作在该资源上不再使用权限点的默认规则（白名单），
    没有绑定到任何命中策略的用户将被拒绝。导入前务必看输出里的「影响提示」。
  · Excel 导入 / 实例导入按策略名 upsert：与现网已有策略同名会覆盖对方。用 --existing 传入现网
    策略列表做同名检查；确实要覆盖再加 --allow-overwrite。
  · 想先落库后生效：规格里写 "disable": true，导入后在前端核对无误再启用。
  · 导入成功不等于生效：CMDB 只在自己的「按策略判定」开关打开时才按策略过滤，而权限服务的校验、诊断接口不看这个
    开关——诊断接口结果全对、页面和接口却没变化，就是开关没开。所以导入要先拿一两个无关紧要的模型做试点，
    用普通账号真实调用验证，通过后再铺开。
  · 功能权限在策略之前：账号没有某个动作的功能权限时走不到策略判定。用普通账号做验证前，先确认它有哪些功能权限。
  · 本工具不向平台写任何数据；导入动作由调用方在用户确认后执行。
"""
from __future__ import print_function

import argparse
import json
import os
import re
import sys
import traceback
from collections import OrderedDict

TOOL_VERSION = "1.0.4"
TOOL_NAME = "abac_policy_tool"

EXIT_OK, EXIT_ERROR, EXIT_INVALID = 0, 1, 2

# ---------------------------------------------------------------------------
# 模型布局：PERMISSION_POLICY@ONEMODEL 的列（2026-12-23 现网模型 _version=20 实测，
# 与平台 instance_excel.export 的表头逐列一致）。换环境后若平台导出的表头与此不同，
# 以平台导出为准调整这里（可用 headers 子命令打印一份真实导出的表头）。
#   kind: scalar 普通属性 / struct 结构体 / structs 结构体数组 / relation 关系
# ---------------------------------------------------------------------------
HEADER_GREEN = "FFDBEEF4"
COL_WIDTH = 20
SHEET_NAME = "sheet1"
DROPDOWN_LAST_ROW = 1048576
EMPTY_FILTERS = "[{}]"


class Column(object):
    def __init__(self, attr_id, header, ctype, kind="scalar", sub=None, enum=None, required=False):
        self.attr_id = attr_id
        self.header = header
        self.ctype = ctype
        self.kind = kind
        self.sub = sub or []          # [(子属性 id, 子表头, 子类型)]
        self.enum = enum
        self.required = required
        self.start = 0                # 首列列号（1 起），由 layout() 填

    @property
    def width(self):
        return len(self.sub) or 1


COLUMNS = [
    Column("name", "策略名", "str", required=True),
    Column("policyType", "策略类型", "enum", enum=["system", "custom"], required=True),
    Column("effect", "判定效果", "enum", enum=["allow", "deny"], required=True),
    Column("memo", "备注", "str"),
    Column("statement", "策略规则", "structs", kind="structs", sub=[
        ("action", "权限点", "str"),
        ("resourceType", "资源类型", "str"),
        ("resource", "授权对象", "str"),
        ("filters", "过滤条件", "str"),
        ("accessLevel", "动作点类型", "str"),
        ("systemModule", "功能模块", "str"),
        ("extraFilterType", "额外信息, 资源过滤类型", "str"),
        ("extraRelationPath", "额外信息, cmdb资源关系路径", "json"),
    ]),
    Column("allUser", "allUser", "bool"),
    Column("columnDBSearchPrepare", "columnDB辅助关联查询", "struct", kind="struct", sub=[
        ("name", "name", "str"),
        ("resource", "资源id", "str"),
        ("filter", "查询条件", "str"),
        ("fields", "筛选字段", "arr"),
    ]),
    Column("disable", "是否禁用", "bool"),
    Column("editMode", "编辑模式", "enum", enum=["normal", "highLevel"]),
    Column("role", "role", "relation", kind="relation", sub=[("role", "名称", "str")]),
    Column("user_group", "user_group", "relation", kind="relation", sub=[("name", "组名称", "str")]),
]

# 通配符 * 对这些资源不生效（源码 internal/dao/policy/policy_dao.go:363-368）
IGNORE_WILDCARD_RESOURCES = ("USER", "USER_GROUP", "ROLE@ONEMODEL")

# 关系属性 → 实例里存放「对端显示名」的辅助字段名（下划线开头，输出前去掉）
HELPER_KEYS = {"role": "_role_names", "user_group": "_group_names"}

# 权限档位 → CMDB:instance 模块的动作组合
BUNDLES = OrderedDict([
    ("read_only", ["cmdb:instance:access", "cmdb:instance:apply", "cmdb:instance:operate",
                   "cmdb:instance:export", "cmdb:instance:list"]),
    ("operate", ["cmdb:instance:delete", "cmdb:instance:update", "cmdb:instance:access",
                 "cmdb:instance:apply", "cmdb:instance:operate", "cmdb:instance:list"]),
    ("all", ["cmdb:instance:delete", "cmdb:instance:update", "cmdb:instance:create",
             "cmdb:instance:access", "cmdb:instance:apply", "cmdb:instance:operate",
             "cmdb:instance:export", "cmdb:instance:list"]),
])
BUNDLE_MODULE = "CMDB:instance"
LEVEL_NAMES = {"read_only": "只读", "operate": "可管理（增改删查）", "all": "全权限（含新建、导出）"}

TOKEN_IDENTITY = "{{.Session.Identity}}"
TOKEN_USER = "{{.Session.User}}"
_PREPARE_QUOTED = re.compile(r'"(\{\{\.Prepare\.[A-Za-z0-9_]+\}\})"')
_PREPARE_PLAIN = re.compile(r"\{\{\.Prepare\.[A-Za-z0-9_]+\}\}")
_ANY_TOKEN = re.compile(r"\{\{[^{}]*\}\}")


# ---------------------------------------------------------------------------
# 通用小件
# ---------------------------------------------------------------------------
def eprint(*args):
    print(*args, file=sys.stderr)


def read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f, object_pairs_hook=OrderedDict)


def read_ndjson(path):
    """读流式 NDJSON（api-cli --format json 的输出），跳过空行与 _meta 行。"""
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line, object_pairs_hook=OrderedDict)
            except ValueError as exc:
                raise ValueError("[read_ndjson] %s 第 %d 行不是合法 JSON：%s" % (path, lineno, exc))
            if isinstance(obj, dict) and list(obj.keys()) == ["_meta"]:
                continue
            rows.append(obj)
    return rows


def compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def write_text_atomic(path, text):
    """先写 .part，回读校验，再替换到位。"""
    part = path + ".part"
    with open(part, "w", encoding="utf-8") as f:
        f.write(text)
    with open(part, "r", encoding="utf-8") as f:
        if f.read() != text:
            raise IOError("[write_text_atomic] 落盘后回读与预期不一致: %s" % path)
    os.replace(part, path)


def first_module_id(action):
    """权限点所属模块 id：取 system_module 的第一项（平台只认第一个）。"""
    sm = action.get("system_module")
    if isinstance(sm, list) and sm:
        first = sm[0]
        return first.get("id") or "" if isinstance(first, dict) else (first or "")
    if isinstance(sm, dict):
        return sm.get("id") or ""
    return sm or ""


def load_catalog(paths):
    """权限点目录：id → 权限点。多份输入按顺序合并，后者覆盖同 id。"""
    catalog = OrderedDict()
    for path in paths or []:
        for row in read_ndjson(path):
            if isinstance(row, dict) and row.get("id"):
                catalog[row["id"]] = row
    return catalog


def load_bindings(path, name_key):
    """绑定主体目录：显示名 → instanceId。没给文件返回 None；重名直接报错（不能替用户猜）。"""
    if not path:
        return None
    by_name = OrderedDict()
    for row in read_ndjson(path):
        if not isinstance(row, dict):
            continue
        inst_id, name = row.get("instanceId"), row.get(name_key)
        if not inst_id or not name:
            continue
        if name in by_name and by_name[name] != inst_id:
            raise ValueError("[load_bindings] %s 里名称「%s」对应多个实例（%s、%s），无法确定绑定对象"
                             % (path, name, by_name[name], inst_id))
        by_name[name] = inst_id
    return by_name


# ---------------------------------------------------------------------------
# 过滤条件
# ---------------------------------------------------------------------------
def simulate_render(filters_str):
    """按平台的渲染规则把占位符换成假数据，检查结果是不是合法的条件数组。

    平台逻辑（internal/policy_validator/query_executor/query_filter.go:57-75,120-126）：
    先去掉 "{{.Session.Identity}}" 两侧的引号，当 Go 模板渲染，再按 []map 反序列化。
    返回 (解析出的列表, 顶层是否单个对象, 错误信息)。
    """
    text = filters_str.replace('"' + TOKEN_IDENTITY + '"', TOKEN_IDENTITY)
    text = text.replace('"' + TOKEN_USER + '"', TOKEN_USER)
    # columnDB 的 Prepare 占位符同样去引号（columndb/query_filter.go:108-118）
    text = _PREPARE_QUOTED.sub(r"\1", text)
    text = _PREPARE_PLAIN.sub("[]", text)
    text = text.replace(TOKEN_IDENTITY, '["__user__",":__group__"]')
    text = text.replace(TOKEN_USER, '"__user__"')
    unknown = _ANY_TOKEN.findall(text)
    if unknown:
        return None, False, "含未知占位符 %s（只支持 {{.Session.User}}、{{.Session.Identity}}、{{.Prepare.<字段>}}）" % unknown
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        return None, False, "不是合法 JSON（占位符按假数据代入后）：%s" % exc
    if isinstance(parsed, dict):
        return [parsed], True, None
    if not isinstance(parsed, list):
        return None, False, "顶层必须是条件对象数组（或单个条件对象），实际是 %s" % type(parsed).__name__
    for idx, item in enumerate(parsed):
        if not isinstance(item, dict):
            return None, False, "第 %d 项不是条件对象，实际是 %s" % (idx + 1, type(item).__name__)
    return parsed, False, None


def normalize_filters(value):
    """把规格里的 filters（字符串 / 对象 / 数组 / 缺省）规范成平台存的字符串。

    返回 (filters 字符串, extraFilterType, 错误信息)。extraFilterType 的取值规则同平台
    （internal/dao/policy/tools.go:193-204）：等于 [{}] 记 all，否则记 yaml。

    顶层单个对象一律规范成对象数组：平台的创建校验（policy_service.go:598-621）接受对象和
    对象数组两种写法，但运行时只按对象数组反序列化（query_filter.go:36 的 []map），写成单个
    对象能存进去、生效时会渲染失败。
    """
    if value is None or value == "" or value == [] or value == {}:
        return EMPTY_FILTERS, "all", None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return EMPTY_FILTERS, "all", None
        parsed, top_is_object, err = simulate_render(text)
        if err:
            return None, None, err
        if top_is_object:
            text = "[" + text + "]"
    else:
        if isinstance(value, dict):
            value = [value]
        text = compact_json(value)
        parsed, _, err = simulate_render(text)
        if err:
            return None, None, err
    if len(parsed) == 1 and not parsed[0]:
        return EMPTY_FILTERS, "all", None
    return text, "yaml", None


def describe_default(default):
    """把权限点的默认规则翻译成一句话；没有默认规则返回 None。"""
    if not isinstance(default, dict) or not default.get("effect"):
        return None
    effect = "允许" if default.get("effect") == "allow" else "拒绝"
    filters = (default.get("filters") or "").strip()
    if filters == EMPTY_FILTERS:
        return "%s所有人" % effect
    try:
        obj = json.loads(filters)
    except ValueError:
        return "%s：%s" % (effect, filters)
    if isinstance(obj, dict):
        if obj.get("type") == "dynamicDefault":
            return "%s：按实例的白名单字段 %s（dynamicDefault）" % (effect, obj.get("filterKey"))
        return "%s：%s" % (effect, filters)
    if isinstance(obj, list):
        keys = []
        for item in obj:
            if isinstance(item, dict):
                keys.extend(item.keys())
        if keys:
            return "%s：按白名单字段 %s" % (effect, "、".join(sorted(set(keys))))
    return "%s：%s" % (effect, filters)


# ---------------------------------------------------------------------------
# 规格校验与展开
# ---------------------------------------------------------------------------
class Report(object):
    def __init__(self):
        self.items = []       # (级别, 文本)  级别：E 错误 / W 提醒 / I 影响提示

    def error(self, msg):
        self.items.append(("E", msg))

    def warn(self, msg):
        self.items.append(("W", msg))

    def info(self, msg):
        self.items.append(("I", msg))

    def extend(self, other):
        self.items.extend(other.items)

    def extend_items(self, level, msgs):
        for msg in msgs:
            self.items.append((level, msg))

    def of(self, level):
        return [m for lv, m in self.items if lv == level]


def expand_statements(policy, catalog, report):
    """把规格里的 statements 展开为平台存的 statement 列表，并复刻平台的校验规则。

    平台校验（policy/policy_service.go:526-595）：action 必须存在；systemModule 必须等于
    权限点所属模块；resource 为空则回填权限点的资源（权限点资源为 * 时不能为空），非空则
    必须与权限点的资源一致或权限点资源为 *；resourceType / accessLevel 取权限点定义。
    最后按 resourceType+resource+action 稳定排序（policy_service.go:661-665）。
    """
    pid = "策略「%s」" % policy.get("name", "<未命名>")
    entries = policy.get("statements")
    if not isinstance(entries, list) or not entries:
        report.error("%s：statements 必须是非空数组" % pid)
        return []

    statements = []
    for no, entry in enumerate(entries, 1):
        tag = "%s 规则#%d" % (pid, no)
        if not isinstance(entry, dict):
            report.error("%s：不是对象" % tag)
            continue
        resource = (entry.get("resource") or "").strip()
        actions = []
        level = entry.get("level")
        if level is not None:
            if level not in BUNDLES:
                report.error("%s：level「%s」不存在，可选 %s" % (tag, level, " / ".join(BUNDLES)))
                continue
            actions.extend(BUNDLES[level])
        for aid in entry.get("actions") or []:
            if aid not in actions:
                actions.append(aid)
        if not actions:
            report.error("%s：既没有 level 也没有 actions" % tag)
            continue
        if level in BUNDLES and catalog:
            for aid in BUNDLES[level]:
                info = catalog.get(aid)
                if info and first_module_id(info) != BUNDLE_MODULE:
                    report.error("%s：level「%s」里的动作 %s 在现网目录里属于 %s 模块，不是 %s"
                                 % (tag, level, aid, first_module_id(info) or "<无>", BUNDLE_MODULE))

        filters_str, extra_type, err = normalize_filters(entry.get("filters"))
        if err:
            report.error("%s：filters %s" % (tag, err))
            continue
        extra_path = entry.get("extraRelationPath") or []

        for aid in actions:
            info = catalog.get(aid)
            if info is None:
                if catalog:
                    report.error("%s：动作「%s」不在权限点目录里（先查 resource_action search）" % (tag, aid))
                    continue
                report.warn("%s：未提供权限点目录，动作「%s」是否存在、属于哪个模块、资源类型是什么都没有校验" % (tag, aid))
                module = entry.get("systemModule") or ""
                res_type = entry.get("resourceType") or ""
                access = entry.get("accessLevel") or ""
                action_resource = entry.get("actionResource")
            else:
                module = first_module_id(info)
                res_type = info.get("resourceType") or ""
                access = info.get("accessLevel") or ""
                action_resource = info.get("resource") or ""
            given_module = entry.get("systemModule")
            if info is not None and given_module and given_module != module:
                report.error("%s：动作「%s」的 systemModule 应为「%s」，规格写的是「%s」"
                             % (tag, aid, module, given_module))

            if not resource:
                if action_resource is None or action_resource == "*" or action_resource == "":
                    report.error("%s：动作「%s」可用于任意资源（权限点 resource=*），规则里必须写明 resource（模型 ID）"
                                 % (tag, aid))
                    continue
                resource = action_resource
            elif action_resource not in (None, "", "*") and resource != action_resource:
                report.error("%s：动作「%s」只作用于资源「%s」，规则里写的是「%s」" % (tag, aid, action_resource, resource))
                continue

            statements.append(OrderedDict([
                ("action", aid),
                ("resourceType", res_type),
                ("resource", resource),
                ("filters", filters_str),
                ("accessLevel", access),
                ("systemModule", module),
                ("extraFilterType", extra_type),
                ("extraRelationPath", extra_path),
            ]))

    statements.sort(key=lambda s: s["resourceType"] + s["resource"] + s["action"])
    return statements


def validate_policy(policy, index, ctx, report):
    """校验并展开一条策略，返回实例字典（校验有错时返回 None）。"""
    local = Report()
    name = policy.get("name")
    if not isinstance(name, str) or not name.strip():
        local.error("第 %d 条策略：name 必填" % (index + 1))
        report.extend(local)
        return None
    pid = "策略「%s」" % name
    effect = policy.get("effect")
    if effect not in ("allow", "deny"):
        local.error("%s：effect 必须是 allow 或 deny，实际是 %r" % (pid, effect))

    all_user = bool(policy.get("allUser"))
    group_names = [str(v) for v in (policy.get("user_groups") or [])]
    role_names = [str(v) for v in (policy.get("roles") or [])]
    if not all_user and not group_names and not role_names:
        local.warn("%s：既不对所有用户生效，也没有绑定用户组或角色——这条策略不会对任何人生效" % pid)

    role_ids, group_ids = [], []
    for rn in role_names:
        if ctx["roles"] is None:
            local.warn("%s：未提供角色列表（--roles），角色「%s」是否存在没有校验，实例 JSON 不含这条绑定" % (pid, rn))
            continue
        hit = ctx["roles"].get(rn)
        if hit is None:
            local.error("%s：角色「%s」在现网角色列表里找不到" % (pid, rn))
        elif hit not in role_ids:
            role_ids.append(hit)
    for gn in group_names:
        if ctx["groups"] is None:
            local.warn("%s：未提供用户组列表（--groups），用户组「%s」是否存在没有校验，实例 JSON 不含这条绑定" % (pid, gn))
            continue
        hit = ctx["groups"].get(gn)
        if hit is None:
            local.error("%s：用户组「%s」在现网用户组列表里找不到" % (pid, gn))
        elif hit not in group_ids:
            group_ids.append(hit)

    if name in ctx["existing"]:
        if ctx["allow_overwrite"]:
            local.warn("%s：与现网已有策略同名，导入会覆盖对方（已加 --allow-overwrite）" % pid)
        else:
            local.error("%s：与现网已有策略同名——导入按策略名 upsert 会覆盖对方；换一个名字，或确认要覆盖后加 --allow-overwrite" % pid)

    edit_mode = policy.get("editMode", "normal")
    if edit_mode not in ("normal", "highLevel"):
        local.error("%s：editMode 只能是 normal 或 highLevel，实际是 %r" % (pid, edit_mode))

    prepare = policy.get("columnDBSearchPrepare")
    if prepare is not None:
        if not isinstance(prepare, dict):
            local.error("%s：columnDBSearchPrepare 必须是对象" % pid)
            prepare = None
        else:
            for key in ("name", "resource", "filter"):
                if not prepare.get(key):
                    local.error("%s：columnDBSearchPrepare.%s 必填" % (pid, key))
            if not isinstance(prepare.get("fields"), list) or not prepare.get("fields"):
                local.error("%s：columnDBSearchPrepare.fields 必须是非空数组" % pid)
            if prepare.get("filter"):
                _, _, err = normalize_filters(prepare.get("filter"))
                if err:
                    local.error("%s：columnDBSearchPrepare.filter %s" % (pid, err))

    statements = expand_statements(policy, ctx["catalog"], local)
    report.extend(local)
    if local.of("E"):
        return None

    instance = OrderedDict()
    instance["name"] = name
    instance["policyType"] = "custom"
    instance["effect"] = effect
    instance["memo"] = policy.get("memo") or ""
    instance["allUser"] = all_user
    instance["disable"] = bool(policy.get("disable"))
    instance["editMode"] = edit_mode
    instance["statement"] = statements
    if prepare:
        instance["columnDBSearchPrepare"] = OrderedDict(
            (k, prepare.get(k)) for k in ("name", "resource", "filter", "fields"))
    if role_ids:
        instance["role"] = role_ids
    if group_ids:
        instance["user_group"] = group_ids
    instance["_role_names"] = role_names
    instance["_group_names"] = group_names
    return instance


def subject_of(inst):
    parts = []
    if inst.get("allUser") is True or _truthy(inst.get("allUser")):
        parts.append("所有用户")
    parts.extend("角色 %s" % _display(v) for v in (inst.get("_role_names") or []))
    parts.extend("用户组 %s" % _display(v) for v in (inst.get("_group_names") or []))
    return "、".join(parts) or "未绑定主体"


def analyze_impact(instances, catalog, report):
    """影响提示：按「资源 × 动作」汇总新策略，并说明会替换掉的权限点默认规则。

    判定逻辑（policy_validate/policy_validate_service.go:370-407、dao/policy/policy_dao.go:289-337）：
    某个动作在某资源上只要有一条未禁用的策略命中，就不再使用该动作的默认规则；用户没有绑定
    到任何命中策略、或不满足其条件时隐式拒绝。禁用的策略不参与匹配，不影响现网。
    """
    groups = OrderedDict()
    for inst in instances:
        if inst.get("disable") is True:
            report.info("策略「%s」建好后是禁用状态：不影响现网权限，启用时才按下面的规则生效" % inst["name"])
            continue
        for stmt in inst["statement"]:
            groups.setdefault((stmt["resource"], stmt["action"]), []).append((inst, stmt))

    by_resource = OrderedDict()
    for (resource, action) in sorted(groups):
        pairs = groups[(resource, action)]
        info = catalog.get(action) or {}
        default = describe_default(info.get("defaultPolicy")) if info.get("isDefaultPolicy") else None
        line = "    %s ← %s" % (action, "；".join(
            "「%s」%s→%s" % (inst["name"], "允许" if inst["effect"] == "allow" else "拒绝", subject_of(inst))
            for inst, _ in pairs))
        if default:
            line += "　｜原默认规则：%s（不再生效）" % default
            if not any(inst["effect"] == "allow" and _truthy(inst.get("allUser")) and stmt["filters"] == EMPTY_FILTERS
                       for inst, stmt in pairs):
                line += "　｜未覆盖所有用户"
        by_resource.setdefault(resource, []).append(line)
        for inst, stmt in pairs:
            pid = "策略「%s」" % inst["name"]
            unlimited = stmt["filters"] == EMPTY_FILTERS
            if unlimited and inst["effect"] == "allow" and _truthy(inst.get("allUser")) and stmt["accessLevel"] == "Write":
                report.warn("%s：对所有用户放开了写类动作 %s 且不限条件，请确认" % (pid, action))
            if unlimited and inst["effect"] == "deny":
                report.warn("%s：拒绝且不限条件 = 把 %s 在 %s 上整体拒绝，请确认是「禁止使用」的意思" % (pid, action, resource))
            if resource == "*":
                report.warn("%s：resource=* 表示该动作在所有资源上生效（%s 除外，通配符对它们无效）"
                            % (pid, "、".join(IGNORE_WILDCARD_RESOURCES)))
    for resource, lines in by_resource.items():
        report.info("资源 %s（%d 个动作改由策略判定）：" % (resource, len(lines)))
        report.extend_items("I", lines)
    for resource, lines in by_resource.items():
        lost = [ln for ln in lines if "未覆盖所有用户" in ln]
        if lost:
            report.warn("资源 %s：%d 个动作的新策略没有「对所有用户生效且不限条件」的允许规则——没有绑定到允许策略、或不满足"
                        "其条件的用户，在这个资源上对这些动作将失去权限（原先走默认规则）；需要的话给其余用户也配一条策略"
                        % (resource, len(lost)))


def build_from_spec(spec, ctx):
    """规格 → (实例列表, 报告)。实例里下划线开头的字段是辅助信息（绑定主体的显示名），输出前去掉。"""
    report = Report()
    policies = spec.get("policies") if isinstance(spec, dict) else None
    if not isinstance(policies, list) or not policies:
        report.error("规格文件里没有 policies（需要是非空数组）")
        return [], report
    instances, seen = [], OrderedDict()
    for idx, policy in enumerate(policies):
        if not isinstance(policy, dict):
            report.error("第 %d 条策略不是对象" % (idx + 1))
            continue
        inst = validate_policy(policy, idx, ctx, report)
        if inst is None:
            continue
        if inst["name"] in seen:
            report.error("策略「%s」在规格里出现了两次（第 %d 条与第 %d 条）" % (inst["name"], seen[inst["name"]] + 1, idx + 1))
            continue
        seen[inst["name"]] = idx
        instances.append(inst)
    if report.of("E"):
        return [], report
    analyze_impact(instances, ctx["catalog"], report)
    return instances, report


def strip_helpers(instances):
    return [OrderedDict((k, v) for k, v in inst.items() if not k.startswith("_")) for inst in instances]


def print_report(report):
    errors, warnings = report.of("E"), report.of("W")
    impacts = report.of("I")
    print("== 校验结果：%s ==" % ("不通过，%d 个错误" % len(errors) if errors else "通过"))
    for msg in errors:
        print("  [E] %s" % msg)
    for msg in warnings:
        print("  [W] %s" % msg)
    if impacts and not errors:
        print("== 影响提示（导入后现网权限的变化）==")
        for msg in impacts:
            print("  [I] %s" % msg)


# ---------------------------------------------------------------------------
# Excel（平台实例导出格式）
# ---------------------------------------------------------------------------
def _layout():
    col_no = 1
    for col in COLUMNS:
        col.start = col_no
        col_no += col.width
    return col_no - 1


def format_cell(ctype, value):
    """单元格一律写成字符串（平台导出即如此）。

    空值：json / 结构体类型的空列表、空对象写成紧凑 JSON（如 extraRelationPath 的 []），其余写空串。
    """
    if value is None or value == "":
        return ""
    if isinstance(value, (list, dict)) and not value:
        return compact_json(value) if ctype in ("json", "struct", "structs") else ""
    if ctype == "bool":
        return "true" if (value is True or str(value).lower() == "true") else "false"
    if ctype in ("json", "struct", "structs"):
        return value if isinstance(value, str) else compact_json(value)   # 已是 JSON 文本的字符串原样写，不再编码一次
    if ctype == "arr":
        return ";".join(str(v) for v in value) if isinstance(value, list) else str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return compact_json(value)
    return str(value)


def expected_view(inst):
    """实例在 Excel 里的「回读形态」：全部字符串、空串省略（与 parse 的输出同构，不含关系列）。"""
    view = OrderedDict()
    for col in COLUMNS:
        if col.kind == "scalar":
            view[col.attr_id] = format_cell(col.ctype, inst.get(col.attr_id))
        elif col.kind == "structs":
            items = []
            for stmt in (inst.get(col.attr_id) or []):
                item = OrderedDict()
                for sid, _, stype in col.sub:
                    text = format_cell(stype, stmt.get(sid))
                    if text != "":
                        item[sid] = text
                items.append(item)
            view[col.attr_id] = items
        elif col.kind == "struct":
            src = inst.get(col.attr_id)
            if isinstance(src, dict):
                item = OrderedDict()
                for sid, _, stype in col.sub:
                    text = format_cell(stype, src.get(sid))
                    if text != "":
                        item[sid] = text
                view[col.attr_id] = item
    return view


def write_export_xlsx(path, instances):
    """写平台导出格式的 xlsx。返回数据行数（不含表头）。

    结构对应源码 cmdb_service/internal/excelutil：
      · 表头  GenObjectListHeader（path_to_excel.go:171-487）
      · 数据  TransformInstPathToExcel（instance_to_excel.go:407-510）
    写完先落 .part，回读比对无误才替换到位。
    """
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    total_cols = _layout()
    thin = Side(style="thin")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    font = Font(name="宋体", size=12)
    align = Alignment(horizontal="center", vertical="center")
    header_fill = PatternFill("solid", fgColor=HEADER_GREEN)
    zebra_fill = PatternFill("solid", fgColor=HEADER_GREEN)

    def paint(cell, fill):
        cell.font = font
        cell.alignment = align
        cell.border = border
        if fill is not None:
            cell.fill = fill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    for idx in range(1, total_cols + 1):
        ws.column_dimensions[get_column_letter(idx)].width = COL_WIDTH
    ws.sheet_format.defaultRowHeight = 12.85

    # ---- 表头（两行）----
    for col in COLUMNS:
        if col.kind == "scalar":
            paint(ws.cell(1, col.start, col.header), header_fill)
            paint(ws.cell(2, col.start, None), header_fill)
            ws.merge_cells(start_row=1, start_column=col.start, end_row=2, end_column=col.start)
        else:
            for k, (_, sub_header, _) in enumerate(col.sub):
                paint(ws.cell(1, col.start + k, col.header if k == 0 else None), header_fill)
                paint(ws.cell(2, col.start + k, sub_header), header_fill)
            if col.width > 1:
                ws.merge_cells(start_row=1, start_column=col.start, end_row=1, end_column=col.start + col.width - 1)
            elif col.kind == "relation":
                # 平台导出里单子列的关系带一个单格合并（如 T1:T1），照此保留
                ws.merge_cells(start_row=1, start_column=col.start, end_row=1, end_column=col.start)
        if col.enum or col.ctype == "bool":
            options = col.enum or ["true", "false"]
            dv = DataValidation(type="list", formula1='"%s"' % ",".join(options), allow_blank=not col.required)
            ws.add_data_validation(dv)
            letter = get_column_letter(col.start)
            dv.add("%s3:%s%d" % (letter, letter, DROPDOWN_LAST_ROW))

    # ---- 数据：一条策略的每条规则一行 ----
    row = 3
    for inst_idx, inst in enumerate(instances):
        stmts = inst.get("statement") or []
        height = max(1, len(stmts))
        fill = zebra_fill if inst_idx % 2 == 1 else None
        prepare = inst.get("columnDBSearchPrepare") or {}
        for r in range(height):
            for col in COLUMNS:
                if col.kind == "scalar":
                    value = "" if r > 0 else format_cell(col.ctype, inst.get(col.attr_id))
                    paint(ws.cell(row + r, col.start, value), fill)
                elif col.kind == "structs":
                    for k, (sub_id, _, sub_type) in enumerate(col.sub):
                        value = format_cell(sub_type, stmts[r].get(sub_id)) if r < len(stmts) else ""
                        paint(ws.cell(row + r, col.start + k, value), fill)
                elif col.kind == "struct":
                    for k, (sub_id, _, sub_type) in enumerate(col.sub):
                        value = "" if r > 0 else format_cell(sub_type, prepare.get(sub_id))
                        paint(ws.cell(row + r, col.start + k, value), fill)
                else:  # relation：对端显示名，多个用 ; 连接；只在首行
                    value = "" if r > 0 else ";".join(inst.get(HELPER_KEYS[col.attr_id]) or [])
                    paint(ws.cell(row + r, col.start, value), fill)
        if height > 1:
            # 普通属性与单结构体的各子列纵向合并；结构体数组与关系列不合并（同平台）
            for col in COLUMNS:
                if col.kind in ("scalar", "struct"):
                    for k in range(col.width):
                        ws.merge_cells(start_row=row, start_column=col.start + k,
                                       end_row=row + height - 1, end_column=col.start + k)
        row += height

    part = path + ".part.xlsx"   # 临时名须以 .xlsx 结尾，openpyxl 才肯回读
    wb.save(part)
    # 落盘后回读校验（真实落盘 → 重新打开 → 逐策略比对）
    problems = []
    try:
        reread = parse_export_xlsx(part)
    except Exception as exc:  # noqa: BLE001 - 回读失败要带着堆栈报出来
        problems.append("回读失败：%s\n%s" % (exc, traceback.format_exc()))
        reread = []
    expect = [expected_view(inst) for inst in instances]
    if len(expect) != len(reread):
        problems.append("策略数：写入 %d 条，回读 %d 条" % (len(expect), len(reread)))
    for no, (a, b) in enumerate(zip(expect, reread), 1):
        got = OrderedDict((k, v) for k, v in b.items() if k not in ("role", "user_group"))
        for key in sorted(set(list(a.keys()) + list(got.keys()))):
            if a.get(key) != got.get(key):
                problems.append("第 %d 条策略字段 %s：写入 %r，回读 %r" % (no, key, a.get(key), got.get(key)))
    if problems:
        try:
            os.remove(part)
        except OSError:
            pass
        raise IOError("[write_export_xlsx] 落盘后回读校验失败，已删除 %s：\n  %s" % (part, "\n  ".join(problems)))
    os.replace(part, path)
    return row - 3


def parse_export_xlsx(path):
    """读平台导出格式的策略 Excel，还原成实例列表。

    复刻平台导入解析（cmdb_service/internal/excelutil/instance_reader.go:178-481）：只读第一个
    sheet；表头按属性中文名匹配（* 前缀可选）；靠普通列的纵向合并判断一条策略占几行；
    结构体数组逐行取到空行为止。返回的实例全部是字符串；关系列（role / user_group）的值是
    对端显示名列表，不是实例 id。
    """
    import openpyxl

    wb = openpyxl.load_workbook(path)   # 正常模式：read_only 模式对这类文件计数失真
    ws = wb.worksheets[0]
    rows = [[("" if v is None else str(v)) for v in r] for r in ws.iter_rows(values_only=True)]
    if not rows:
        raise ValueError("[parse_export_xlsx] %s 的第一个 sheet 是空的" % path)
    spans = {}
    for mr in ws.merged_cells.ranges:
        spans[(mr.min_row, mr.min_col)] = (mr.max_row - mr.min_row, mr.max_col - mr.min_col)

    def cell(r, c):
        return rows[r][c] if r < len(rows) and c < len(rows[r]) else ""

    header_len = 1
    for (r, _), (row_span, _) in spans.items():
        if r == 1:
            header_len = max(header_len, row_span + 1)

    # 列映射：普通属性 → 列号（0 起）；子属性 → 列号
    attr_cols, sub_cols = {}, {}
    by_header = dict((col.header, col) for col in COLUMNS)
    idx = 0
    while idx < len(rows[0]):
        col = by_header.get(cell(0, idx).lstrip("*"))
        if col is None:
            idx += 1
            continue
        width = col.width
        merge = spans.get((1, idx + 1))
        if col.sub and merge:
            width = max(width, merge[1] + 1)
        if col.sub:
            for k, (sid, _, _) in enumerate(col.sub):
                sub_cols[(col.attr_id, sid)] = idx + k
        else:
            attr_cols[col.attr_id] = idx
        idx += width
    if "name" not in attr_cols:
        raise ValueError("[parse_export_xlsx] %s 的表头里没有「策略名」列，不是权限策略模型的导出文件" % path)

    scalar_cols = [(c.attr_id, c) for c in COLUMNS if c.kind == "scalar"]
    instances, y = [], header_len
    while y < len(rows):
        row_span_max = 0
        for aid, _ in scalar_cols:
            sp = spans.get((y + 1, attr_cols[aid] + 1))
            if sp:
                row_span_max = max(row_span_max, sp[0])
        line = [cell(y, c) for c in range(len(rows[y]))]
        if not any(line):
            y += row_span_max + 1
            continue   # 整行空白，跳过
        inst = OrderedDict()
        for aid, _ in scalar_cols:
            inst[aid] = cell(y, attr_cols[aid])
        for col in COLUMNS:
            if col.kind in ("structs", "struct"):
                items = []
                for k in range(row_span_max + 1):
                    item = OrderedDict()
                    for sid, _, _ in col.sub:
                        value = cell(y + k, sub_cols.get((col.attr_id, sid), -1))
                        if value != "":
                            item[sid] = value
                    if not item:
                        break
                    items.append(item)
                if col.kind == "structs":
                    inst[col.attr_id] = items
                elif items:
                    inst[col.attr_id] = items[0]
            elif col.kind == "relation":
                sid = col.sub[0][0]
                text = cell(y, sub_cols.get((col.attr_id, sid), -1))
                inst[col.attr_id] = [v for v in text.split(";") if v]
        # 键顺序与写入前的实例一致（模型列顺序），便于逐字段回读比对
        instances.append(OrderedDict((col.attr_id, inst[col.attr_id]) for col in COLUMNS if col.attr_id in inst))
        y += row_span_max + 1
    return instances


def headers_of_xlsx(path):
    """打印一份 Excel 的两行表头（核对列布局用）。返回 [(列号, 一级表头, 二级表头)]，空表头为空串。"""
    import openpyxl

    ws = openpyxl.load_workbook(path).worksheets[0]
    out = []
    for c in range(1, ws.max_column + 1):
        top, sub = ws.cell(1, c).value, ws.cell(2, c).value
        out.append((c, "" if top is None else top, "" if sub is None else sub))
    return out


# ---------------------------------------------------------------------------
# 解读
# ---------------------------------------------------------------------------
def _truthy(value):
    return value is True or str(value).strip().lower() == "true"


def _display(value):
    if isinstance(value, dict):
        return value.get("role") or value.get("name") or compact_json(value)
    return str(value)


def _level_hint(actions):
    """动作集合对应哪个权限档位（与平台内置模板一致时给中文提示；单个动作不给提示）。"""
    as_set = set(actions)
    if len(as_set) < 2:
        return ""
    for lv, aids in BUNDLES.items():
        if as_set == set(aids):
            return LEVEL_NAMES[lv]
    if as_set <= set(BUNDLES["all"]):
        return "自定义动作组合"
    return ""


def explain_instances(instances, catalog):
    """用中文解读实例列表，返回文本行。实例可来自规格展开（布尔值）或 Excel 回读（字符串）。"""
    lines = ["共 %d 条策略" % len(instances)]
    total = 0
    for no, inst in enumerate(instances, 1):
        statements = inst.get("statement") or []
        total += len(statements)
        lines.append("")
        lines.append("策略 %d：「%s」" % (no, inst.get("name")))
        effect = inst.get("effect")
        lines.append("  判定效果：%s    类型：%s    状态：%s" % (
            "allow（允许）" if effect == "allow" else ("deny（拒绝）" if effect == "deny" else repr(effect)),
            inst.get("policyType") or "", "已禁用" if _truthy(inst.get("disable")) else "启用"))
        subjects = []
        if _truthy(inst.get("allUser")):
            subjects.append("所有用户")
        # 规格展开的实例带辅助字段（显示名）；Excel 回读的实例关系字段本身就是显示名
        role_vals = inst["_role_names"] if "_role_names" in inst else (inst.get("role") or [])
        group_vals = inst["_group_names"] if "_group_names" in inst else (inst.get("user_group") or [])
        if role_vals:
            subjects.append("角色 %s" % "、".join(_display(v) for v in role_vals))
        if group_vals:
            subjects.append("用户组 %s" % "、".join(_display(v) for v in group_vals))
        lines.append("  生效主体：%s" % ("、".join(subjects) if subjects else "未绑定任何主体（不会生效）"))
        if inst.get("memo"):
            lines.append("  备注：%s" % inst["memo"])
        grouped = OrderedDict()
        for stmt in statements:
            grouped.setdefault((stmt.get("resource"), stmt.get("filters")), []).append(stmt.get("action"))
        for (resource, filters), actions in grouped.items():
            labels = []
            for aid in actions:
                memo = (catalog.get(aid) or {}).get("memo")
                labels.append("%s（%s）" % (aid, memo) if memo else aid)
            hint = _level_hint(actions)
            lines.append("  对 %s%s：%s" % (resource, ("　[%s]" % hint) if hint else "", "、".join(labels)))
            lines.append("      条件：%s" % ("全部实例" if filters == EMPTY_FILTERS else filters))
        prepare = inst.get("columnDBSearchPrepare")
        if prepare:
            lines.append("  辅助关联查询：%s" % compact_json(prepare))
    lines.append("")
    lines.append("规则合计 %d 条（Excel 里一条规则一行）" % total)
    return lines


# ---------------------------------------------------------------------------
# 校验体（交给平台 policy.statement_validate 再验一遍，不落库）
# ---------------------------------------------------------------------------
def _yaml_single(text):
    return "'" + text.replace("'", "''") + "'"


def build_validate_bodies(instances):
    """每条策略一个请求体 {statement: YAML 字符串}，可直接作为 policy statement_validate 的 --body-file。

    分组规则同平台（policy_service.go:59-69，CreatPolicyV2 把分组规则展开成逐动作的 statement）：
    按 resource + systemModule + filters + extraFilterType 归组，actions 列出各动作 id。
    YAML 里 filters 用单引号标量（内部单引号翻倍）。
    """
    out = []
    for inst in instances:
        groups = OrderedDict()
        for stmt in inst["statement"]:
            key = (stmt["resource"], stmt["systemModule"], stmt["filters"], stmt["extraFilterType"])
            groups.setdefault(key, []).append(stmt["action"])
        yaml_lines = []
        for (resource, module, filters, extra_type), actions in groups.items():
            yaml_lines.append("- resource: %s" % _yaml_single(resource))
            yaml_lines.append("  systemModule: %s" % _yaml_single(module))
            yaml_lines.append("  filters: %s" % _yaml_single(filters))
            yaml_lines.append("  extraFilterType: %s" % extra_type)
            yaml_lines.append("  actions:")
            for aid in actions:
                yaml_lines.append("    - id: %s" % _yaml_single(aid))
        out.append((inst["name"], OrderedDict([("statement", "\n".join(yaml_lines) + "\n")])))
    return out


# ---------------------------------------------------------------------------
# 「仅创建者或关联用户可操作」——给一批模型批量生成同一条规则的策略规格
# 来源：2026-12-23 e2e（把一份模型清单里的 157 个模型都设置成「有用户关系或创建者是用户才能增删改查」）。
# ---------------------------------------------------------------------------
USER_TOKEN = "{{.Session.User}}"
OWN_INSTANCE_ACTIONS = ["cmdb:instance:access", "cmdb:instance:apply", "cmdb:instance:list",
                       "cmdb:instance:operate", "cmdb:instance:update", "cmdb:instance:delete"]
OWN_MODEL_ACTIONS = ["cmdb:instance:create", "cmdb:instance:export"]
OWN_NAME_SUFFIX = "仅创建者或关联用户可操作"
MAX_ANCESTOR_DEPTH = 20

# 特殊模型（cmdb_service/internal/permission/generator.go、manage_v2.go）：USER / USER_GROUP 不用通用的实例权限点，
# 单条查看 / 编辑 / 删除用各自的专属权限点；新建是系统管理员才有的功能权限，不需要数据策略。
# 列表的数据过滤对所有模型都用 cmdb:instance:list（cmdb_service/internal/cmdb/logic/util/util.go
# buildSearchPermissionFilterV2），所以这两个模型也要覆盖 cmdb:instance:list。
# 它们没有「指向 USER 的关系」，把「本人用户记录」「本人所在的用户组」当作各自的用户关系。
OWN_SPECIAL_MODELS = OrderedDict([
    ("USER", OrderedDict([
        ("label", "本人用户记录"),
        ("actions", ["cmdb:instance:list", "permission:access_user", "permission:update_user", "permission:delete_user"]),
        ("clauses", [("name", USER_TOKEN), ("creator", USER_TOKEN)]),
        ("relation_labels", ["name（本人用户记录）"]),
    ])),
    ("USER_GROUP", OrderedDict([
        ("label", "本人所在用户组"),
        ("actions", ["cmdb:instance:list", "permission:access_user_group", "permission:update_user_group",
                     "permission:delete_user_group"]),
        ("clauses", [("_members.name", USER_TOKEN), ("creator", USER_TOKEN)]),
        ("relation_labels", ["_members（本人所在用户组）"]),
    ])),
])


def load_model_detail(models_dir, object_id):
    """读 object_model detail 的输出文件 <models_dir>/<objectId>.json；没有该文件返回 None。"""
    if not object_id:
        return None
    path = os.path.join(models_dir, object_id + ".json")
    if not os.path.isfile(path):
        return None
    doc = read_json(path)
    if isinstance(doc, dict) and isinstance(doc.get("data"), dict) and "objectId" in doc["data"]:
        return doc["data"]
    return doc if isinstance(doc, dict) and "objectId" in doc else None


def read_object_ids(path):
    """模型清单文件：每行一个模型 ID 的文本（# 开头为注释），或平台导出的模型定义 JSON 数组（取 objectId）。去重保序。"""
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    stripped = text.lstrip()
    ids = []
    if stripped.startswith("["):
        for item in json.loads(text):
            if isinstance(item, dict) and item.get("objectId"):
                ids.append(str(item["objectId"]))
    else:
        ids = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    return sorted(set(ids), key=ids.index) if ids else []


def classify_relations(detail):
    """把模型自己的关系定义分成：指向用户的（模型 → USER，取本侧 id）和指向用户组的。"""
    user, group = [], []
    oid = detail.get("objectId")
    for rel in detail.get("relation_list") or []:
        left_obj, right_obj = rel.get("left_object_id"), rel.get("right_object_id")
        left_id, right_id = rel.get("left_id"), rel.get("right_id")
        if right_obj == "USER" and left_obj == oid and left_id:
            user.append(left_id)
        elif right_obj == "USER_GROUP" and left_obj == oid and left_id:
            group.append(left_id)
        # USER → 模型（如 USER_GROUP._members 的反方向）不是「实例指向用户」，不计
    return user, group


def analyze_models(models_dir, object_ids):
    """逐个模型算出实际生效的「指向用户的关系」（自身 + 沿父模型继承）。

    返回 (分析列表, 缺失列表, 需要补取父模型详情的 ID 列表)。分析列表每项：
    objectId / name / isAbstract / system / ancestors / userRelations / groupRelations / unresolvedParents。
    父模型详情缺失时继承关系无法确定，记进 unresolvedParents，由调用方决定是否严格。
    """
    result, missing, need_parents = [], [], []
    for oid in object_ids:
        detail = load_model_detail(models_dir, oid)
        if detail is None:
            missing.append(oid)
            continue
        user_own, group_own = classify_relations(detail)
        user_inh, group_inh, ancestors, unresolved = [], [], [], []
        current, depth, seen = detail, 0, {oid}
        while depth < MAX_ANCESTOR_DEPTH:
            parents = [p for p in (current.get("parentObjectIds") or []) if p not in seen]
            if not parents:
                break
            parent = parents[0]
            parent_detail = load_model_detail(models_dir, parent)
            if parent_detail is None:
                unresolved.append(parent)
                break
            ancestors.append(parent)
            seen.add(parent)
            u, g = classify_relations(parent_detail)
            user_inh.extend(u)
            group_inh.extend(g)
            current, depth = parent_detail, depth + 1
        if unresolved and unresolved[-1] not in need_parents:
            need_parents.append(unresolved[-1])
        result.append(OrderedDict([
            ("objectId", oid), ("name", detail.get("name") or ""), ("isAbstract", bool(detail.get("isAbstract"))),
            ("system", detail.get("system") or ""), ("ancestors", ancestors),
            ("userRelations", sorted(set(user_own + user_inh))), ("groupRelations", sorted(set(group_own + group_inh))),
            ("unresolvedParents", unresolved),
        ]))
    return result, missing, sorted(need_parents)


def _own_filters(clauses):
    if len(clauses) == 1:
        return OrderedDict(clauses)
    return OrderedDict([("$or", [OrderedDict([c]) for c in clauses])])


def build_own_policy(info, prefix, disable):
    """一个模型一条策略：实例级动作按「创建者或关联用户」过滤，模型级动作（新建 / 导出）对所有人生效。"""
    oid = info["objectId"]
    if oid in OWN_SPECIAL_MODELS:
        special = OWN_SPECIAL_MODELS[oid]
        statements = [OrderedDict([("resource", oid), ("actions", list(special["actions"])),
                                   ("filters", [_own_filters(special["clauses"])])])]
        relation_labels = list(special["relation_labels"])
    else:
        clauses = [("creator", USER_TOKEN)] + [("%s.name" % rel, USER_TOKEN) for rel in info["userRelations"]]
        statements = [
            OrderedDict([("resource", oid), ("actions", list(OWN_INSTANCE_ACTIONS)), ("filters", [_own_filters(clauses)])]),
            OrderedDict([("resource", oid), ("actions", list(OWN_MODEL_ACTIONS)), ("filters", "[{}]")]),
        ]
        relation_labels = list(info["userRelations"])
    return OrderedDict([
        ("name", "%s%s %s" % (prefix, oid, OWN_NAME_SUFFIX)),
        ("effect", "allow"),
        ("memo", "%s（%s）只有创建者或与实例有用户关系的用户才能增删改查；用户关系：%s" % (
            oid, info["name"], "、".join(relation_labels) or "无")),
        ("allUser", True),
        ("disable", bool(disable)),
        ("statements", statements),
    ])


# ---------------------------------------------------------------------------
# 规则 actual：关系人按每个模型实际有的关系找，不统一套某个关系。
#   系统族（系统、应用、服务集、主机、数据库 / 中间件实例）：沿「所属」关系往上走到系统，取系统的负责人角色；
#   其他设备：自身名称含「负责人 / 责任人 / 管理员」的关系；
#   用户组 / 组织架构 / 用户：本人所在的用户组、部门 / 单位，以及同一部门 / 单位下的用户。
# 以上都另加「创建者是本人」；新建、导出对所有人生效。
# ---------------------------------------------------------------------------
CHAIN_SYSTEM = "APP_SYSTEM@ONEMODEL"
CHAIN_APPLICATION = "APPLICATION@ONEMODEL"
CHAIN_SERVICE_SET = "SERVICE_SET@ONEMODEL"
CHAIN_SERVICE = "SERVICE@ONEMODEL"
CHAIN_HOST = "HOST"
CHAIN_ARTIFACT_INST = "ARTIFACT_INST@ONEMODEL"
CHAIN_ORGANIZATION = "ORGANIZATION@EASYOPS"
ACTUAL_NAME_SUFFIX = "仅创建者或关系人可操作"
# 系统上「负责人及 A / B / C 角色」的关系 id：目标环境的系统上有哪几个就用哪几个
DEFAULT_SYSTEM_ROLES = ["owner", "owner_a", "owner_b", "owner_c"]
# 「负责人之类」：按关系的显示名判断
DEFAULT_DEVICE_HINTS = ["负责人", "责任人", "管理员"]
# 部署链上各模型往上走的跳法：{模型: {关系 id: 目标模型}}
CHAIN_HOPS = {
    CHAIN_SERVICE_SET: {"system": CHAIN_SYSTEM},
    CHAIN_APPLICATION: {"system": CHAIN_SYSTEM},
    CHAIN_SERVICE: {"serviceSets": CHAIN_SERVICE_SET},
    CHAIN_HOST: {"serviceSets": CHAIN_SERVICE_SET, "system": CHAIN_SYSTEM},
}
# 部署链上的层级：系统在最上，往下是服务集 / 应用，再往下是主机 / 应用服务
CHAIN_LEVEL = {CHAIN_SYSTEM: 0, CHAIN_SERVICE_SET: 1, CHAIN_APPLICATION: 1, CHAIN_HOST: 2, CHAIN_SERVICE: 2}
# 用户组 / 组织架构 / 用户：[(路径, 标签)]。路径首段必须是该模型上实际存在的关系，缺的会去掉并提醒
ACTUAL_SPECIAL_CLAUSES = OrderedDict([
    ("USER_GROUP", [("_members.name", "本人所在用户组")]),
    (CHAIN_ORGANIZATION, [("_DEPARTMENT_MEMBER.name", "本人所在部门"), ("_UNIT_MEMBER.name", "本人所在单位")]),
    ("USER", [("name", "本人用户记录"),
              ("_ORGANIZATION_DEPARTMENT._DEPARTMENT_MEMBER.name", "同一组织架构部门下的用户"),
              ("_ORGANIZATION_UNIT._UNIT_MEMBER.name", "同一组织架构单位下的用户")]),
])
ACTUAL_CATEGORY_LABELS = OrderedDict([("system", "系统族"), ("application", "挂在应用下的模型"), ("device", "其他设备"),
                                         ("special", "用户组 / 组织架构 / 用户")])


def model_edges(models_dir, object_id):
    """模型实际有的关系边：[(本侧关系 id, 对端模型, 显示名)]，含从父模型继承的（detail 已展开）。没有详情返回 None。"""
    detail = load_model_detail(models_dir, object_id)
    if detail is None:
        return None
    edges = []
    for rel in detail.get("relation_list") or []:
        left_obj, right_obj = rel.get("left_object_id"), rel.get("right_object_id")
        left_id, right_id = rel.get("left_id"), rel.get("right_id")
        if left_obj == object_id and left_id:
            edges.append((left_id, right_obj, rel.get("left_name") or rel.get("left_description") or ""))
        elif right_obj == object_id and right_id:
            edges.append((right_id, left_obj, rel.get("right_name") or rel.get("right_description") or ""))
    return edges


def _chain_first_hop_allowed(object_id, target):
    """第一跳只能往上走：实例可以指向部署链上任何模型；系统族成员只能指向层级更高的模型（主机的部署 / 关联服务除外）。"""
    if object_id not in CHAIN_LEVEL:
        return True
    if target not in CHAIN_LEVEL:
        return target == CHAIN_SYSTEM
    if target == object_id or CHAIN_LEVEL[target] >= CHAIN_LEVEL[object_id]:
        return object_id == CHAIN_HOST and target == CHAIN_SERVICE
    return True


def actual_system_roles(models_dir, roles):
    """系统模型上实际存在的负责人角色，按 roles 的顺序。"""
    sides = set(side for side, target, _name in model_edges(models_dir, CHAIN_SYSTEM) or [] if target == "USER")
    return [role for role in roles if role in sides]


def actual_system_chains(models_dir, object_id):
    """沿「所属」关系走到系统的链路 [关系路径]（系统本身是 [""]）。返回 (链路列表, 缺少详情的中间模型列表)。"""
    if object_id == CHAIN_SYSTEM:
        return [""], []
    chains, missing = [], []
    for side, target, _name in model_edges(models_dir, object_id) or []:
        if not _chain_first_hop_allowed(object_id, target):
            continue
        if target == CHAIN_SYSTEM:
            chains.append(side)
        elif target in CHAIN_HOPS:
            hops = model_edges(models_dir, target)
            if hops is None:
                missing.append(target)
                continue
            own_sides = set(hop_side for hop_side, _t, _n in hops)
            for hop, hop_target in CHAIN_HOPS[target].items():
                if hop in own_sides:
                    chains.append(side + "." + hop + (".system" if hop_target != CHAIN_SYSTEM else ""))
    return sorted(set(chains)), sorted(set(missing))


def analyze_actual(models_dir, infos, roles, hints, under_application=()):
    """按规则 actual 逐个模型算出关系路径。返回 (条目列表, 需要补取详情的部署链模型列表)。

    条目：objectId / name / category(system|device|special) / relationPaths / labels / unusedChains / dropped。
      unusedChains：其他设备虽然能沿所属关系走到系统、但按规则没有使用的链路（只用于汇报）；
      dropped：特殊模型的路径在目标环境找不到对应关系、已去掉的。
    under_application：挂在应用下的模型（如制品、应用服务），只经「所属应用 → 系统」找系统的负责人角色，
      应用上找不到指向系统的关系时记进需要补取详情的列表。
    """
    entries, need_chain = [], []
    for info in infos:
        oid = info["objectId"]
        edges = model_edges(models_dir, oid) or []
        parents = (load_model_detail(models_dir, oid) or {}).get("parentObjectIds") or []
        entry = OrderedDict([("objectId", oid), ("name", info["name"]), ("category", ""), ("relationPaths", []),
                             ("labels", []), ("unusedChains", []), ("dropped", [])])
        if oid in ACTUAL_SPECIAL_CLAUSES:
            entry["category"] = "special"
            sides = set(side for side, _t, _n in edges)
            kept, dropped = [], []
            for path, label in ACTUAL_SPECIAL_CLAUSES[oid]:
                (kept if path == "name" or path.split(".")[0] in sides else dropped).append((path, label))
            entry["dropped"] = [path for path, _label in dropped]
            entry["relationPaths"] = [path for path, _label in kept]
            entry["labels"] = [label for _path, label in kept]
        elif oid in under_application:
            # 挂在应用下的模型（如制品、应用服务）：只经「所属应用 → 系统」找系统的负责人角色
            entry["category"] = "application"
            application = model_edges(models_dir, CHAIN_APPLICATION)
            if application is None or "system" not in set(side for side, _t, _n in application):
                need_chain.append(CHAIN_APPLICATION)
            app_sides = sorted(set(side for side, target, _name in edges if target == CHAIN_APPLICATION))
            for side in app_sides:
                for role in roles:
                    entry["relationPaths"].append(side + ".system." + role + ".name")
            entry["labels"] = [side + " → 所属应用 → 系统的" + "/".join(roles) for side in app_sides]
        elif oid in CHAIN_LEVEL or CHAIN_ARTIFACT_INST in parents:
            entry["category"] = "system"
            chains, missing = actual_system_chains(models_dir, oid)
            need_chain.extend(m for m in missing if m not in need_chain)
            entry["relationPaths"] = [((chain + ".") if chain else "") + role + ".name" for chain in chains for role in roles]
            entry["labels"] = sorted(set(((chain + " → ") if chain else "") + "系统的" + "/".join(roles) for chain in chains))
        else:
            entry["category"] = "device"
            found = sorted(set((side, name) for side, target, name in edges if target == "USER" and any(h in (name or "") for h in hints)))
            entry["relationPaths"] = ["%s.name" % side for side, _name in found]
            entry["labels"] = ["%s（%s）" % (side, name) for side, name in found]
            entry["unusedChains"] = [chain for chain in actual_system_chains(models_dir, oid)[0] if chain]
        entries.append(entry)
    return entries, need_chain


def build_actual_policy(entry, prefix, disable):
    """规则 actual 的一个模型一条策略：实例级动作按「创建者或关系人」过滤，模型级动作（新建 / 导出）对所有人生效。"""
    oid = entry["objectId"]
    special = OWN_SPECIAL_MODELS.get(oid)
    actions = list(special["actions"]) if special else list(OWN_INSTANCE_ACTIONS)
    clauses = [("creator", USER_TOKEN)] + [(path, USER_TOKEN) for path in entry["relationPaths"]]
    statements = [
        OrderedDict([("resource", oid), ("actions", actions), ("filters", [_own_filters(clauses)])]),
        OrderedDict([("resource", oid), ("actions", list(OWN_MODEL_ACTIONS)), ("filters", "[{}]")]),
    ]
    return OrderedDict([
        ("name", "%s%s %s" % (prefix, oid, ACTUAL_NAME_SUFFIX)),
        ("effect", "allow"),
        ("memo", "%s（%s）只有创建者或关系人才能增删改查；关系人：%s" % (oid, entry["name"], "、".join(entry["labels"]) or "无（仅创建者）")),
        ("allUser", True),
        ("disable", bool(disable)),
        ("statements", statements),
    ])


def actual_memo(roles):
    return ("关系人按每个模型实际有的关系确定：系统、应用、服务集、主机、数据库 / 中间件实例取所属系统的%s；"
            "其他设备取自身的负责人之类的关系；用户组取本人所在组，组织架构取本人所在部门 / 单位，"
            "用户取本人及同一部门 / 单位下的用户；另加创建者本人。新建、导出对所有有功能权限的用户开放。" % "、".join(roles))


def _cmd_own_spec_actual(args, models_dir, object_ids, only, exclude):
    roles = [role.strip() for role in args.system_roles.split(",") if role.strip()]
    hints = [hint.strip() for hint in args.device_hints.split(",") if hint.strip()]
    if model_edges(models_dir, CHAIN_SYSTEM) is None:
        print("== 无法生成：缺少系统模型的详情（%s.json），系统的负责人角色无法确定 ==" % CHAIN_SYSTEM)
        print("  处理：object_model detail %s --ignoreAttrPermission=true 的输出放进 %s 再重跑。" % (CHAIN_SYSTEM, models_dir))
        return EXIT_INVALID
    if args.merge and not (args.name or "").strip():
        print("== 无法生成：--merge 合并成一条策略时必须用 --name 给出策略名 ==")
        return EXIT_INVALID
    roles = actual_system_roles(models_dir, roles)
    if not roles:
        print("== 无法生成：系统（%s）上没有这些负责人角色里的任何一个：%s ==" % (CHAIN_SYSTEM, args.system_roles))
        print("  处理：用 --system-roles 指定目标环境的系统上实际存在的角色关系 id。")
        return EXIT_INVALID
    under_application = [oid.strip() for oid in (args.under_application or "").split(",") if oid.strip()]
    object_ids = object_ids + [oid for oid in under_application if oid not in object_ids]
    infos, missing, _need_parents = analyze_models(models_dir, object_ids)
    selected = _select(infos, only, exclude)
    entries, need_chain = analyze_actual(models_dir, selected, roles, hints, under_application)
    if need_chain and CHAIN_APPLICATION in need_chain and not args.allow_unresolved:
        print("== 无法生成：挂在应用下的模型要经「所属应用 → 系统」找关系人，但应用（%s）的详情缺失或它没有指向系统的关系 =="
              % CHAIN_APPLICATION)
        print("  处理：把应用的详情（object_model detail %s --ignoreAttrPermission=true）放进 %s 再重跑。" % (CHAIN_APPLICATION, models_dir))
        return EXIT_INVALID
    if need_chain and not args.allow_unresolved:
        print("== 无法生成：%d 个部署链上的模型缺少详情，所属关系是否成立无法确定 ==" % len(need_chain))
        for oid in need_chain:
            print("  [E] 缺少 %s 的详情" % oid)
        print("  处理：先取回这些模型的详情（object_model detail <模型ID> --ignoreAttrPermission=true）放进 %s 再重跑；"
              "确认不影响后可加 --allow-unresolved（缺详情的链路不会生成）。" % models_dir)
        return EXIT_INVALID
    policies = [build_actual_policy(entry, args.name_prefix, args.disable) for entry in entries]
    if args.merge:
        policies = [OrderedDict([
            ("name", args.name.strip()), ("effect", "allow"), ("memo", actual_memo(roles)), ("allUser", True),
            ("disable", bool(args.disable)), ("statements", [st for p in policies for st in p["statements"]]),
        ])]
    skipped = [i["objectId"] for i in infos if i not in selected]
    if not policies:
        print("== 没有生成任何策略，未写文件 ==")
        if skipped:
            print("  按参数跳过 %d 个：%s" % (len(skipped), "、".join(skipped)))
        if missing:
            print("  没有详情文件、未生成 %d 个：%s" % (len(missing), "、".join(missing)))
        return EXIT_INVALID
    rules = sum(len(st["actions"]) for p in policies for st in p["statements"])
    spec = OrderedDict([
        ("_说明", "由 own-spec --rule actual 生成：关系人按每个模型实际有的关系确定（%s）；新建、导出对所有人生效（导出数据按列表权限过滤）。%s"
                  % (actual_memo(roles), "全部模型合并为一条策略。" if args.merge else "策略名前缀：%r" % args.name_prefix)),
        ("systemRoles", roles),
        ("policies", policies),
    ])
    write_text_atomic(args.out, json.dumps(spec, ensure_ascii=False, indent=1) + "\n")
    print("== 已生成 %d 条策略（%d 条规则）→ %s ==" % (len(policies), rules, args.out))
    print("  系统上用到的负责人角色：%s" % "、".join(roles))
    print("  " + "；".join("%s %d 个" % (ACTUAL_CATEGORY_LABELS[key], len([e for e in entries if e["category"] == key]))
                           for key in ACTUAL_CATEGORY_LABELS))
    creator_only = [e for e in entries if not e["relationPaths"]]
    if creator_only:
        print("  只能靠创建者判断的 %d 个：%s%s" % (
            len(creator_only), "、".join(e["objectId"] for e in creator_only[:12]), "…" if len(creator_only) > 12 else ""))
    unused = [e for e in entries if e["unusedChains"]]
    if unused:
        print("  提醒：%d 个其他设备能沿所属关系走到系统，但按规则没有使用这条链路（需要的话把它们的链路也加上）：%s%s" % (
            len(unused), "、".join(e["objectId"] for e in unused[:8]), "…" if len(unused) > 8 else ""))
    dropped = [(e["objectId"], path) for e in entries for path in e["dropped"]]
    if dropped:
        print("  提醒：%d 条路径在目标环境的模型上找不到对应关系，已去掉：%s" % (
            len(dropped), "、".join("%s 上的 %s" % (oid, path) for oid, path in dropped)))
    if skipped:
        print("  按参数跳过 %d 个：%s" % (len(skipped), "、".join(skipped)))
    if missing:
        print("  没有详情文件、未生成 %d 个：%s" % (len(missing), "、".join(missing)))
    print("  下一步：逐条核实关系路径在目标环境真实存在（用法见文件头 5b），再 check / build --spec %s --catalog <权限点目录>。" % args.out)
    return EXIT_OK


# ---------------------------------------------------------------------------
# models-from-export：把用户给的平台「模型定义导出」（JSON 数组）转成 own-spec 要的模型详情目录。
# 用户给了模型 JSON 时以它为准。导出里每个模型只有自己定义的关系，不含从父模型继承来的，父模型的定义也不在导出里；
# 继承关系按导出里登记的父模型，从平台内置模型的详情目录补上，并逐条记录出处。
# ---------------------------------------------------------------------------
# 不在导出里、但核对部署链要用到的平台内置模型
EXPORT_CHAIN_MODELS = [CHAIN_SYSTEM, CHAIN_APPLICATION, CHAIN_SERVICE_SET, CHAIN_SERVICE, CHAIN_HOST]


def _rel_key(rel):
    if rel.get("relation_id"):
        return "id:%s" % rel["relation_id"]
    return "tuple:%s|%s|%s|%s" % (rel.get("left_object_id"), rel.get("left_id"), rel.get("right_id"), rel.get("right_object_id"))


def _rebind_to_child(rel, ancestor, child):
    """父模型上的关系改挂到子模型上：父模型在哪一侧就把那一侧换成子模型；自关系（两端都是父模型）不继承"""
    new = dict(rel)
    left, right = new.get("left_object_id"), new.get("right_object_id")
    if left == ancestor and right == ancestor:
        return None
    if left == ancestor:
        new["left_object_id"] = child
        new.setdefault("leftInheritObjectId", ancestor)
    elif right == ancestor:
        new["right_object_id"] = child
        new.setdefault("rightInheritObjectId", ancestor)
    else:
        return None
    new["isInherit"] = True
    return new


def _relation_sides(object_id, relations, source):
    """{本侧关系 id: [对端模型, 出处]}"""
    sides = OrderedDict()
    for key, rel in relations.items():
        if rel.get("left_object_id") == object_id and rel.get("left_id"):
            sides.setdefault(rel["left_id"], [rel.get("right_object_id"), source[key]])
        elif rel.get("right_object_id") == object_id and rel.get("right_id"):
            sides.setdefault(rel["right_id"], [rel.get("left_object_id"), source[key]])
    return sides


def build_models_from_export(models, platform_dir, also=()):
    """返回 (输出详情表 {模型 ID: 详情}, 出处表 {模型 ID: {本侧关系 id: [对端模型, 出处]}}, 缺定义的平台模型列表)。

    出处：user-own 导出里自己定义；user-reverse 导出里别的模型定义、对端是它；inherited:<父模型> 继承来的（取平台内置定义）；platform 平台内置模型。
    """
    by_id = OrderedDict()
    for model in models:
        by_id.setdefault(model["objectId"], model)
    reverse = {}
    for model in by_id.values():
        for rel in model.get("relation_list") or []:
            for side in ("left_object_id", "right_object_id"):
                if rel.get(side) and rel[side] != model["objectId"]:
                    reverse.setdefault(rel[side], []).append(rel)
    files, provenance, missing, platform_cache = OrderedDict(), OrderedDict(), [], {}

    def platform_detail(object_id):
        if object_id not in platform_cache:
            platform_cache[object_id] = load_model_detail(platform_dir, object_id)
            if platform_cache[object_id] is None and object_id not in missing:
                missing.append(object_id)
        return platform_cache[object_id]

    for oid, model in by_id.items():
        relations, source = OrderedDict(), {}
        for rel in model.get("relation_list") or []:
            key = _rel_key(rel)
            if key not in relations:
                relations[key], source[key] = dict(rel), "user-own"
        for rel in reverse.get(oid, []):
            key = _rel_key(rel)
            if key not in relations:
                relations[key], source[key] = dict(rel), "user-reverse"
        ancestors, queue, seen = [], [p for p in model.get("parentObjectIds") or [] if p != oid], set()
        while queue:
            ancestor = queue.pop(0)
            if ancestor in seen:
                continue
            seen.add(ancestor)
            ancestors.append(ancestor)
            if ancestor in by_id:
                queue.extend(p for p in by_id[ancestor].get("parentObjectIds") or [] if p != ancestor)
                continue
            detail = platform_detail(ancestor)
            if detail is not None:
                queue.extend(p for p in detail.get("parentObjectIds") or [] if p != ancestor)
        for ancestor in ancestors:
            if ancestor in by_id:
                candidates = [("inherited:%s" % ancestor, rel) for rel in by_id[ancestor].get("relation_list") or []]
            else:
                detail = platform_detail(ancestor)
                candidates = [("inherited:%s" % ancestor, rel) for rel in (detail.get("relation_list") if detail else None) or []]
            for origin, rel in candidates:
                key = _rel_key(rel)
                new = _rebind_to_child(rel, ancestor, oid)
                if new is not None and key not in relations:
                    relations[key], source[key] = new, origin
        files[oid] = OrderedDict(model)
        files[oid]["relation_list"] = list(relations.values())
        provenance[oid] = _relation_sides(oid, relations, source)
    for oid in list(EXPORT_CHAIN_MODELS) + [oid for oid in also if oid not in EXPORT_CHAIN_MODELS]:
        if oid in by_id:
            continue
        detail = platform_detail(oid)
        if detail is None:
            continue
        numbered = OrderedDict((str(no), rel) for no, rel in enumerate(detail.get("relation_list") or []))
        files[oid] = detail
        provenance[oid] = _relation_sides(oid, numbered, OrderedDict((key, "platform") for key in numbered))
    return files, provenance, sorted(set(missing))


def cmd_models_from_export(args):
    try:
        exported = read_json(args.export)
    except (OSError, ValueError) as exc:
        print("[E] 读不了模型定义导出 %s：%s" % (args.export, exc))
        return EXIT_ERROR
    if isinstance(exported, dict) and isinstance(exported.get("data"), list):
        exported = exported["data"]
    if not isinstance(exported, list) or not exported:
        print("[E] 模型定义导出应是 JSON 数组（每项一个模型）且不能为空：%s" % args.export)
        return EXIT_INVALID
    models = [model for model in exported if isinstance(model, dict) and model.get("objectId")]
    dropped = len(exported) - len(models)
    try:
        platform_dir = _resolve_models_dir(args.platform_dir)
    except ValueError as exc:
        print("[E] %s" % exc)
        return EXIT_INVALID
    if os.path.isdir(args.out) and os.listdir(args.out):
        print("[E] 输出目录不是空的：%s（新旧模型详情混在一起会让关系算错，换一个空目录）" % args.out)
        return EXIT_INVALID
    also = [oid.strip() for oid in (args.also or "").split(",") if oid.strip()]
    files, provenance, missing = build_models_from_export(models, platform_dir, also)
    if missing and not args.allow_missing:
        print("== 无法生成：%d 个平台内置模型在 %s 里没有详情（父模型缺了继承关系就定不准，部署链上的模型缺了链路就核对不了）==" % (
            len(missing), platform_dir))
        for oid in missing:
            print("  [E] 缺少 %s 的详情" % oid)
        print("  处理：object_model detail <模型ID> --ignoreAttrPermission=true 的输出放进该目录再重跑；确认不影响后可加 --allow-missing。")
        return EXIT_INVALID
    os.makedirs(args.out, exist_ok=True)
    for oid, detail in files.items():
        write_text_atomic(os.path.join(args.out, oid + ".json"),
                          json.dumps(OrderedDict([("code", 0), ("data", detail)]), ensure_ascii=False) + "\n")
    if args.provenance:
        write_text_atomic(args.provenance, json.dumps(provenance, ensure_ascii=False, indent=1) + "\n")

    def count(prefix):
        return sum(1 for sides in provenance.values() for _target, origin in sides.values()
                   if origin == prefix or (prefix == "inherited" and origin.startswith("inherited:")))

    copied = [oid for oid in files if oid not in {model["objectId"] for model in models}]
    print("== 已转换 %d 个模型 → %s ==" % (len(models), args.out))
    print("  关系共 %d 条：导出里自己定义 %d、导出里别的模型指向它 %d、从父模型继承 %d（继承部分取平台内置模型的定义）" % (
        count("user-own") + count("user-reverse") + count("inherited"), count("user-own"), count("user-reverse"), count("inherited")))
    print("  另放入 %d 个平台内置模型（核对部署链用，含 --also 指定的）：%s" % (len(copied), "、".join(copied) or "无"))
    if dropped:
        print("  提醒：导出里有 %d 项不是带 objectId 的模型对象，已忽略" % dropped)
    if missing:
        print("  提醒：缺少详情、没有补继承关系的平台模型：%s" % "、".join(missing))
    print("  下一步：own-spec --rule actual --merge --name <策略名> --model-dir %s --object-ids %s --out <规格.json>" % (args.out, args.export))
    return EXIT_OK


def _resolve_models_dir(path):
    """--model-dir 可直接给目录；也接受一个记录了目录路径的文本文件，方便在脚本间传递。"""
    if os.path.isdir(path):
        return path
    if os.path.isfile(path):
        candidate = open(path, "r", encoding="utf-8").read().strip().splitlines()[0].strip()
        if os.path.isdir(candidate):
            return candidate
    raise ValueError("model-dir 不是目录：%s（应放入 object_model detail 的输出文件 <objectId>.json）" % path)


def _select(info_list, only, exclude):
    selected = []
    for info in info_list:
        if only is not None and info["objectId"] not in only:
            continue
        if info["objectId"] in exclude:
            continue
        selected.append(info)
    return selected


def cmd_relations(args):
    models_dir = _resolve_models_dir(args.model_dir)
    object_ids = read_object_ids(args.object_ids)
    infos, missing, need_parents = analyze_models(models_dir, object_ids)
    if args.out:
        write_text_atomic(args.out, json.dumps(OrderedDict([
            ("missing", missing), ("needParents", need_parents), ("models", infos)]), ensure_ascii=False, indent=1) + "\n")
    print("模型清单 %d 个；分析 %d 个；没有详情文件的 %d 个%s" % (
        len(object_ids), len(infos), len(missing), ("：%s" % "、".join(missing[:10]) + ("…" if len(missing) > 10 else "")) if missing else ""))
    with_user = [i for i in infos if i["userRelations"]]
    only_group = [i for i in infos if not i["userRelations"] and i["groupRelations"]]
    neither = [i for i in infos if not i["userRelations"] and not i["groupRelations"] and i["objectId"] not in OWN_SPECIAL_MODELS]
    print("有指向用户的关系 %d 个；只有用户组关系 %d 个；两类都没有 %d 个（另有特殊模型 %d 个：%s）" % (
        len(with_user), len(only_group), len(neither),
        len([i for i in infos if i["objectId"] in OWN_SPECIAL_MODELS]),
        "、".join(i["objectId"] for i in infos if i["objectId"] in OWN_SPECIAL_MODELS) or "无"))
    print("%-6s %-44s %-20s %-4s %-30s %-18s %s" % ("序号", "模型 ID", "名称", "隐藏", "指向用户的关系", "用户组关系", "父模型"))
    for no, info in enumerate(infos, 1):
        print("%-6d %-44s %-20s %-4s %-30s %-18s %s" % (
            no, info["objectId"], info["name"][:18], "是" if info["system"] else "",
            "、".join(info["userRelations"]) or ("（特殊模型）" if info["objectId"] in OWN_SPECIAL_MODELS else "无"),
            "、".join(info["groupRelations"]) or "无", "、".join(info["ancestors"]) or "无"))
    if missing:
        print("提醒：没有详情文件的 %d 个模型无法分析。现网不存在的模型（object_model detail 返回 404）就从清单里去掉。" % len(missing))
    if need_parents:
        print("提醒：缺少父模型详情，继承关系未计入：%s（取回后重跑）" % "、".join(need_parents))
    if args.out:
        print("分析结果已写入 %s" % args.out)
    return EXIT_OK if infos else EXIT_INVALID


def cmd_own_spec(args):
    if args.rule == "actual":
        return _cmd_own_spec_actual(args, _resolve_models_dir(args.model_dir), read_object_ids(args.object_ids),
                                    set(args.only.split(",")) if args.only else None,
                                    set(args.exclude.split(",")) if args.exclude else set())
    models_dir = _resolve_models_dir(args.model_dir)
    object_ids = read_object_ids(args.object_ids)
    only = set(args.only.split(",")) if args.only else None
    exclude = set(args.exclude.split(",")) if args.exclude else set()
    infos, missing, need_parents = analyze_models(models_dir, object_ids)
    selected = _select(infos, only, exclude)
    blocked = [i["objectId"] for i in selected if i["unresolvedParents"]]
    if blocked and not args.allow_unresolved:
        print("== 无法生成：%d 个模型的父模型详情缺失，继承来的用户关系无法确定（漏掉会导致有关系的人被拒绝）==" % len(blocked))
        for info in selected:
            if info["unresolvedParents"]:
                print("  [E] %s 缺少父模型详情：%s" % (info["objectId"], "、".join(info["unresolvedParents"])))
        print("  处理：先取回这些父模型的详情（object_model detail <父模型ID> --ignoreAttrPermission=true）放进 %s 再重跑；"
              "确认它们确实没有指向用户的关系后，可加 --allow-unresolved。" % models_dir)
        return EXIT_INVALID
    policies = [build_own_policy(info, args.name_prefix, args.disable) for info in selected]
    # 三类互斥：特殊模型单列，不计入「带关系」「只能靠创建者」
    special = [p for p, i in zip(policies, selected) if i["objectId"] in OWN_SPECIAL_MODELS]
    with_user = [p for p, i in zip(policies, selected) if i["userRelations"] and i["objectId"] not in OWN_SPECIAL_MODELS]
    creator_only = len(policies) - len(with_user) - len(special)
    rules = sum(len(st["actions"]) for p in policies for st in p["statements"])
    skipped = [i["objectId"] for i in infos if i not in selected]
    if not policies:
        print("== 没有生成任何策略，未写文件 ==")
        if skipped:
            print("  按参数跳过 %d 个：%s" % (len(skipped), "、".join(skipped)))
        if missing:
            print("  没有详情文件、未生成 %d 个：%s" % (len(missing), "、".join(missing)))
        return EXIT_INVALID
    spec = OrderedDict([
        ("_说明", "由 own-spec 生成：清单里的每个模型一条策略，只有实例的创建者或与实例有用户关系的用户才能增删改查；"
                  "新建、导出对所有人生效（导出数据按列表权限过滤）。策略名前缀：%r" % args.name_prefix),
        ("policies", policies),
    ])
    write_text_atomic(args.out, json.dumps(spec, ensure_ascii=False, indent=1) + "\n")
    print("== 已生成 %d 条策略（%d 条规则）→ %s ==" % (len(policies), rules, args.out))
    print("  带指向用户的关系 %d 个；只能靠创建者的 %d 个；特殊模型 %d 个%s" % (
        len(with_user), creator_only, len(special), ("（%s）" % "、".join(p["name"].split(" ")[0].replace(args.name_prefix, "") for p in special)) if special else ""))
    if skipped:
        print("  按参数跳过 %d 个：%s" % (len(skipped), "、".join(skipped)))
    if missing:
        print("  没有详情文件、未生成 %d 个：%s" % (len(missing), "、".join(missing)))
    print("  下一步：check / build --spec %s --catalog <权限点目录>，让平台校验后再导入。" % args.out)
    return EXIT_OK


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------
EXAMPLES = """\
示例:
  # 只校验，不写文件（同时核对现网已有的策略名，避免同名覆盖）
  %(prog)s check --spec policies.json --catalog actions.ndjson --existing policies.ndjson

  # 生成 Excel 与实例 JSON，并为每条策略生成平台校验体
  %(prog)s build --spec policies.json --catalog actions.ndjson \\
      --groups groups.ndjson --roles roles.ndjson \\
      --xlsx 权限策略_ABAC策略实例_1.0.0.xlsx --instances instances.json \\
      --validate-dir validate_bodies

  # 读回平台真实导出的文件，转成实例 JSON，并打印它的表头
  %(prog)s parse --xlsx export.xlsx --instances parsed.json
  %(prog)s headers --xlsx export.xlsx

  # 解读：规格 / 生成的 Excel / 平台导出的 Excel 都可以
  %(prog)s explain --xlsx 权限策略_ABAC策略实例_1.0.0.xlsx --catalog actions.ndjson

  # 给一批模型配「只有创建者或关联用户才能增删改查」：先取模型详情（父模型也要），再分析、生成规格
  mkdir -p models && while read -r id; do scripts/run.sh --spec $PLATFORMS_ROOT/easyops/easyops-cmdb.yaml \\
      object_model detail "$id" --ignoreAttrPermission=true > "models/$id.json"; done < object-ids.txt
  %(prog)s relations --model-dir models --object-ids object-ids.txt
  %(prog)s own-spec --model-dir models --object-ids object-ids.txt --name-prefix "【E2E】" --out policies.json
  # 用户给了平台导出的模型定义 JSON 时以它为准：先转成模型详情目录（补上继承来的关系），再按 5b 生成
  #     导出里没有、但挂在应用下的模型（如制品、应用服务）用 --also 放进来，生成时用 --under-application 让它们经所属应用找系统
  %(prog)s models-from-export --export models-export.json --platform-dir platform-models --out models-from-export --also _ARTIFACT
  %(prog)s models-from-export --export models-export.json --platform-dir platform-models --out models-from-export
  # 关系人按每个模型实际有的关系找，并合并成一条策略（模型详情目录里还要有部署链上的模型，见文件头 5b）
  %(prog)s own-spec --rule actual --merge --name "全部模型 仅创建者或关系人可操作" \
      --model-dir models --object-ids object-ids.txt --out policies.json
"""


def _add_spec_args(sp):
    sp.add_argument("--spec", required=True, metavar="JSON",
                    help="策略规格 JSON 文件（结构见文件头说明：policies[].name/effect/statements/…）")
    sp.add_argument("--catalog", action="append", default=[], metavar="NDJSON",
                    help="权限点目录 NDJSON（可多次给，按顺序合并）。来源：easyops-permission.yaml 的 "
                         "resource_action search，或 easyops-cmdb.yaml 对 PERMISSION_RESOURCE_ACTION@ONEMODEL 的 "
                         "object_instance search（后者带默认规则，能给出更完整的影响提示）。不给则跳过动作校验并逐条提醒")
    sp.add_argument("--groups", metavar="NDJSON",
                    help="用户组目录 NDJSON（USER_GROUP 实例，含 instanceId、name）。用于把规格里的用户组名解析成实例 id 并核对存在性")
    sp.add_argument("--roles", metavar="NDJSON",
                    help="角色目录 NDJSON（ROLE@ONEMODEL 实例，含 instanceId、role）。用于把规格里的角色名解析成实例 id 并核对存在性")
    sp.add_argument("--existing", metavar="NDJSON",
                    help="现网已有策略列表 NDJSON（easyops-permission.yaml 的 policy search 输出）。用于同名检查；"
                         "导入按策略名 upsert，同名会覆盖")
    sp.add_argument("--allow-overwrite", action="store_true",
                    help="与现网策略同名时只提醒不报错（默认报错，防止误覆盖）")


def _make_ctx(args):
    """explain 等子命令没有绑定目录 / 同名检查的参数，取缺省值（None=未提供，set()=无现网策略）。"""
    return {
        "catalog": load_catalog(getattr(args, "catalog", None)),
        "groups": load_bindings(getattr(args, "groups", None), "name"),
        "roles": load_bindings(getattr(args, "roles", None), "role"),
        "existing": set(str(p.get("name")) for p in (read_ndjson(args.existing) if getattr(args, "existing", None) else [])
                        if isinstance(p, dict) and p.get("name")),
        "allow_overwrite": bool(getattr(args, "allow_overwrite", False)),
    }


def cmd_check(args):
    ctx = _make_ctx(args)
    instances, report = build_from_spec(read_json(args.spec), ctx)
    print_report(report)
    if not report.of("E"):
        print("== 策略解读 ==")
        for line in explain_instances(instances, ctx["catalog"]):   # 带辅助字段，主体显示名称而不是实例 id
            print("  %s" % line)
    return EXIT_INVALID if report.of("E") else EXIT_OK


def cmd_build(args):
    ctx = _make_ctx(args)
    instances, report = build_from_spec(read_json(args.spec), ctx)
    print_report(report)
    if report.of("E"):
        eprint("[build] 校验不通过，未写任何文件")
        return EXIT_INVALID
    clean = strip_helpers(instances)
    print("== 策略解读 ==")
    for line in explain_instances(instances, ctx["catalog"]):   # 带辅助字段，主体显示名称而不是实例 id
        print("  %s" % line)

    data_rows = write_export_xlsx(args.xlsx, instances)
    print("== 产出 ==")
    print("  Excel    ：%s（%d 条策略，%d 行数据；平台实例导出格式，可从 CMDB 实例导入或 instance_excel.import 导入）"
          % (args.xlsx, len(clean), data_rows))
    if args.instances:
        # object_instance import 的请求体：模型在路径上（/object/PERMISSION_POLICY@ONEMODEL/instance/_import），body 只有 keys + datas
        payload = OrderedDict([("keys", ["name"]), ("datas", clean)])
        write_text_atomic(args.instances, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        note = ("role / user_group 为实例 id，可直接作为 object_instance import PERMISSION_POLICY@ONEMODEL 的 body"
                if (ctx["groups"] is not None and ctx["roles"] is not None) else
                "未同时提供 --groups / --roles，没解析成实例 id 的绑定不在这份 JSON 里（Excel 的关系列按名称填写）")
        print("  实例 JSON：%s（keys=[name]，按策略名 upsert；%s）" % (args.instances, note))
    if args.validate_dir:
        if not os.path.isdir(args.validate_dir):
            os.makedirs(args.validate_dir)
        mapping = []
        for idx, (name, body) in enumerate(build_validate_bodies(clean), 1):
            target = os.path.join(args.validate_dir, "policy_%02d_validate.json" % idx)
            write_text_atomic(target, json.dumps(body, ensure_ascii=False))
            mapping.append("policy_%02d_validate.json → 策略「%s」" % (idx, name))
        print("  平台校验体：%s（每条策略一个文件，逐个执行 policy statement_validate --body-file <文件> 可让平台再校验一遍；不落库）"
              % args.validate_dir)
        for line in mapping:
            print("      %s" % line)
    return EXIT_OK


def _load_instances_for_explain(args):
    catalog = load_catalog(args.catalog)
    if args.xlsx:
        return parse_export_xlsx(args.xlsx), catalog, "来自 Excel：%s" % args.xlsx
    if args.instances:
        return read_json(args.instances), catalog, "来自实例 JSON：%s" % args.instances
    instances, report = build_from_spec(read_json(args.spec), _make_ctx(args))
    print_report(report)
    if report.of("E"):
        return None, catalog, None
    return strip_helpers(instances), catalog, "来自规格：%s" % args.spec


def cmd_explain(args):
    instances, catalog, note = _load_instances_for_explain(args)
    if instances is None:
        return EXIT_INVALID
    if isinstance(instances, dict):
        instances = instances.get("datas") or instances.get("policies") or []
    lines = explain_instances(instances, catalog)
    lines[0] += "（%s）" % note
    for line in lines:
        print(line)
    return EXIT_OK


def cmd_parse(args):
    instances = parse_export_xlsx(args.xlsx)
    for inst in instances:
        print(json.dumps(inst, ensure_ascii=False))
    eprint("[parse] 共读回 %d 条策略（关系列为对端显示名）" % len(instances))
    if args.instances:
        write_text_atomic(args.instances, json.dumps(instances, ensure_ascii=False, indent=2) + "\n")
        eprint("[parse] 已写入 %s" % args.instances)
    return EXIT_OK


def cmd_headers(args):
    for col_no, top, sub in headers_of_xlsx(args.xlsx):
        print("列 %2d | %s | %s" % (col_no, "" if top is None else top, "" if sub is None else sub))
    return EXIT_OK


def build_parser():
    # --help 用模块文档做说明：用法、规格格式、占位符、权限档位、输出格式、退出码、安全提示一次给全
    ap = argparse.ArgumentParser(
        prog=TOOL_NAME,
        description=__doc__.strip(),
        epilog=EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version="%s %s" % (TOOL_NAME, TOOL_VERSION))
    sub = ap.add_subparsers(title="子命令", metavar="<子命令>", dest="command")

    p = sub.add_parser(
        "check",
        help="只校验策略规格并打印影响提示与解读，不写任何文件",
        description="只校验策略规格：打印校验结果（E 错误 / W 提醒）、影响提示（导入后现网权限的变化）和策略解读，不写任何文件。"
                    "退出码：0 校验通过（可能有 W）；2 校验不通过（E）。")
    _add_spec_args(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser(
        "build",
        help="校验并生成 Excel（平台导出格式）、实例 JSON、平台校验体",
        description="先做与 check 相同的校验，通过后生成：平台实例导出格式的 Excel（必选）、实例 JSON（可选）、"
                    "每条策略一份平台规则校验的请求体（可选）。Excel 写出后会重新打开逐策略回读比对，不一致则不落盘。"
                    "退出码：0 成功；2 校验不通过（不写任何文件）；1 读写错误。")
    _add_spec_args(p)
    p.add_argument("--xlsx", required=True, metavar="OUT.xlsx",
                   help="输出 Excel 路径（平台实例导出格式；同名文件会被覆盖）")
    p.add_argument("--instances", metavar="OUT.json", default=None,
                   help="输出实例 JSON 路径，内容为 {keys:[name], datas:[…]}，可直接作为 easyops-cmdb.yaml "
                        "object_instance import PERMISSION_POLICY@ONEMODEL 的 --body-file（按策略名 upsert）。默认不输出")
    p.add_argument("--validate-dir", metavar="DIR", default=None,
                   help="为每条策略生成一个 policy statement_validate 的请求体文件 policy_NN_validate.json，"
                        "逐个执行可让平台再校验一遍（不落库）。默认不生成")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser(
        "parse",
        help="读回平台导出格式的策略 Excel，还原成实例（显示为 JSON）",
        description="读回一份策略 Excel（平台导出的或本工具生成的），按平台的导入解析规则还原成实例并逐行输出 JSON："
                    "全部是字符串；role / user_group 是对端显示名列表。退出码：0 成功；1 文件不是策略模型的导出格式或读写失败。")
    p.add_argument("--xlsx", required=True, metavar="IN.xlsx", help="策略 Excel")
    p.add_argument("--instances", metavar="OUT.json", default=None, help="把还原结果写成 JSON 文件。默认只输出到屏幕")
    p.set_defaults(func=cmd_parse)

    p = sub.add_parser(
        "explain",
        help="用中文解读策略（规格 / Excel / 实例 JSON 三选一）",
        description="用中文逐条解读：判定效果、类型、启用状态、生效主体、对哪些资源做哪些动作、条件是什么。"
                    "退出码：0 成功；2 用的是规格且有校验错误；1 没给输入 / 给了多个输入 / 读写失败。")
    p.add_argument("--spec", metavar="JSON", default=None, help="策略规格 JSON")
    p.add_argument("--xlsx", metavar="XLSX", default=None, help="策略 Excel（生成的或平台导出的）")
    p.add_argument("--instances", metavar="JSON", default=None,
                   help="实例 JSON（build --instances 或 parse --instances 的输出，或其中的 datas 数组）")
    p.add_argument("--catalog", action="append", default=[], metavar="NDJSON",
                   help="权限点目录 NDJSON，用于把动作 id 翻译成中文名（可选，默认不翻译）")
    p.set_defaults(func=cmd_explain)

    p = sub.add_parser(
        "headers",
        help="打印一份 Excel 的两行表头（核对列布局）",
        description="打印一份 Excel 第一个 sheet 的两行表头（列号 | 一级表头 | 二级表头），用来核对列布局是否与"
                    "工具内置的模型布局一致。换环境后平台导出的表头若有变化，以平台为准调整工具里的 COLUMNS。退出码：0。")
    p.add_argument("--xlsx", required=True, metavar="XLSX", help="Excel 文件")
    p.set_defaults(func=cmd_headers)

    p = sub.add_parser(
        "relations",
        help="分析一批模型各自「指向用户的关系」（自身定义 + 从父模型继承）",
        description="分析一批模型各自指向用户的关系：读 object_model detail 的输出文件，沿父模型算出实际生效的关系，"
                    "并列出指向用户组的关系、是否隐藏模型、父模型。own-spec 的前置步骤，也用来核对「关联用户」该写哪些关系。"
                    "退出码：0=至少分析出一个模型；2=一个都没分析出来；1=读写错误。")
    p.add_argument("--model-dir", required=True, metavar="DIR",
                   help="存放 object_model detail 输出的目录（<objectId>.json；清单里的模型及其全部父模型都要有）")
    p.add_argument("--object-ids", required=True, metavar="FILE",
                   help="模型清单：每行一个模型 ID 的文本（# 开头为注释），或平台导出的模型定义 JSON 数组（取 objectId）")
    p.add_argument("--out", metavar="OUT.json", default=None, help="把分析结果写成 JSON。默认只输出到屏幕")
    p.set_defaults(func=cmd_relations)

    p = sub.add_parser(
        "own-spec",
        help="给一批模型批量生成「仅创建者或关联用户可操作」的策略规格",
        description="给一批模型批量生成同一条规则的策略规格（每个模型一条）：查看、列表、提交变更、操作、编辑、删除的条件是"
                    "「创建者是本人，或本人在某个指向用户的关系里」；新建、导出对所有人生效。USER / USER_GROUP 是特殊模型，"
                    "用各自的专属权限点，「用户关系」取本人用户记录 / 本人所在用户组。父模型详情缺失时默认拒绝生成"
                    "（继承来的用户关系无法确定），确认无碍可加 --allow-unresolved。"
                    "--rule actual 按每个模型实际有的关系找关系人（系统族沿所属关系取系统负责人、其他设备取自身负责人之类的关系、"
                    "用户组 / 组织架构 / 用户取本人所在范围），--merge 可合并成一条策略；此时缺的是部署链上模型的详情。"
                    "退出码：0=已生成；2=没有生成任何策略；1=读写错误。")
    p.add_argument("--model-dir", required=True, metavar="DIR", help="同 relations：object_model detail 输出的目录")
    p.add_argument("--object-ids", required=True, metavar="FILE", help="同 relations：模型清单文件")
    p.add_argument("--only", metavar="ID,ID,…", default=None, help="只处理这些模型（默认处理清单里除 --exclude 外的全部）")
    p.add_argument("--exclude", metavar="ID,ID,…", default="", help="跳过这些模型，逗号分隔（默认不跳过）")
    p.add_argument("--name-prefix", metavar="PREFIX", default="",
                   help="策略名前缀，便于批量识别与清理（如 \"【E2E】\"）。默认不加前缀")
    p.add_argument("--disable", action="store_true", help="生成的策略设为禁用状态（默认启用）")
    p.add_argument("--allow-unresolved", action="store_true",
                   help="父模型详情缺失时照常生成（默认拒绝：漏掉继承来的用户关系会导致有关系的人被拒绝）")
    p.add_argument("--rule", choices=["all-relations", "actual"], default="all-relations",
                   help="关系人怎么找。all-relations（默认）：模型全部「指向用户的关系」；actual：按每个模型实际有的关系分三类——"
                        "系统族（系统 / 应用 / 服务集 / 主机 / 数据库中间件实例）沿所属关系取系统负责人，其他设备取自身负责人之类的关系，"
                        "用户组 / 组织架构 / 用户取本人所在范围。actual 需要模型详情目录里另有部署链上的模型（见文件头 5b）")
    p.add_argument("--merge", action="store_true",
                   help="把所有模型的规则合并成一条策略（必须同时给 --name；此时不用 --name-prefix）")
    p.add_argument("--name", metavar="NAME", default="",
                   help="--merge 时合并后那一条策略的名称（全模型唯一，导入后不能修改）")
    p.add_argument("--system-roles", metavar="ID,ID,…", default=",".join(DEFAULT_SYSTEM_ROLES),
                   help="--rule actual：系统上算作负责人的关系 id，目标环境有哪几个就用哪几个。默认 %s" % ",".join(DEFAULT_SYSTEM_ROLES))
    p.add_argument("--device-hints", metavar="词,词,…", default=",".join(DEFAULT_DEVICE_HINTS),
                   help="--rule actual：其他设备的关系显示名里含哪些词算「负责人之类」。默认 %s" % ",".join(DEFAULT_DEVICE_HINTS))
    p.add_argument("--under-application", metavar="ID,ID,…", default="",
                   help="--rule actual：挂在应用下的模型（如制品 _ARTIFACT、应用服务 SERVICE@ONEMODEL）。它们只经「所属应用 → 系统」"
                        "找系统的负责人角色，外加创建者；清单里没有的会一并处理（详情要在 --model-dir 里）")
    p.add_argument("--out", required=True, metavar="OUT.json", help="输出的策略规格 JSON，交给 check / build 的 --spec")
    p.set_defaults(func=cmd_own_spec)
    p = sub.add_parser(
        "models-from-export",
        help="把平台导出的模型定义 JSON 转成 own-spec 要的模型详情目录（补上继承来的关系）",
        description="用户给了平台导出的模型定义 JSON 时以它为准：把导出（JSON 数组，每项一个模型）转成 own-spec 要的模型详情目录。"
                    "导出里每个模型只有自己定义的关系，不含从父模型继承来的，父模型的定义也不在导出里——继承关系按导出里登记的父模型，"
                    "从平台内置模型的详情目录（--platform-dir）补上；部署链上的平台内置模型（系统、应用、服务集、应用服务、主机）"
                    "不在导出里时也一并放入，供 own-spec 核对链路。系统上有哪些负责人角色以这份导出为准，"
                    "不要因为手头的环境没有就改用现网模型。退出码：0=已转换；2=无法生成（不写任何文件）；1=读写错误。")
    p.add_argument("--export", required=True, metavar="JSON",
                   help="平台导出的模型定义文件（JSON 数组，每项一个模型，含 objectId / parentObjectIds / relation_list）")
    p.add_argument("--platform-dir", required=True, metavar="DIR",
                   help="平台内置模型的详情目录（object_model detail 的输出）。导出里没有的父模型、以及部署链上的模型从这里取")
    p.add_argument("--out", required=True, metavar="DIR", help="输出目录（必须不存在或为空）")
    p.add_argument("--provenance", metavar="JSON",
                   help="（可选）把每条关系的出处写成 JSON：user-own 导出里自己定义 / user-reverse 导出里别的模型指向它 / "
                        "inherited:<父模型> 继承来的 / platform 平台内置模型")
    p.add_argument("--also", metavar="ID,ID,…", default="",
                   help="导出里没有、但要一并放进输出的平台内置模型（如制品 _ARTIFACT），从 --platform-dir 取；"
                        "之后用 own-spec --under-application 让它们经所属应用找系统的负责人角色")
    p.add_argument("--allow-missing", action="store_true",
                   help="平台内置模型详情缺失时照常输出（默认拒绝：缺了继承关系就定不准）")
    p.set_defaults(func=cmd_models_from_export)
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if getattr(args, "func", None) is None:
        ap.print_help()
        return EXIT_ERROR
    if args.command == "explain":
        given = [name for name in ("spec", "xlsx", "instances") if getattr(args, name)]
        if len(given) != 1:
            eprint("[main] explain 需要 --spec / --xlsx / --instances 三选一（当前：%s）" % (", ".join(given) or "无"))
            return EXIT_ERROR
    try:
        return args.func(args)
    except (IOError, OSError, ValueError) as exc:
        eprint("[main] %s 失败：%s\n%s" % (args.command, exc, traceback.format_exc()))
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
