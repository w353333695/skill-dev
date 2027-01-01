#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""存量监控套件的告警内容 → 告警策略积木（hub/alert-policy/conditions/告警条件_<套件名>.txt）。

2026-12-31 告警规则模板 xlsx 退役（hub/monitor-kits 下的模板已删除），没有构建脚本的十个存量套件的告警内容由本脚本
从旧来源迁出，之后直接维护积木文件；有构建脚本的套件由各自的构建脚本生成积木（development/scripts/alert_pieces.py）。

迁哪十个、从哪迁（套件名 = hub 成品包 plugin.yaml 的 name；版本 = hub/INDEX.yaml 的 version）：

    套件                        模型                      来源                                   积木
    BCS监控                     BCS@ONEMODEL             成品包内 alertRule JSON                BCS监控-实例通用告警
    BWS监控                     BWS@ONEMODEL             成品包内 alertRule JSON                BWS监控-实例通用告警
    物理服务器Redfish监控套件     PHYSICAL_SERVER@ONEMODEL  成品包内 alertRule JSON                物理服务器Redfish监控-设备健康状态、…-温度状态
    主机Ping监控                 HOST                     成品包内 alertRule JSON                主机Ping监控-可达性与丢包
    存储设备SNMP监控-存储模型     STORAGE@ONEMODEL          成品包内 alertRule JSON                存储设备SNMP监控-常规阈值
    物理服务器SNMP监控           PHYSICAL_SERVER@ONEMODEL  成品包内 alertRule JSON                物理服务器SNMP监控-资源阈值告警
    深信服AD负载均衡器监控       LOADBALANCER@ONEMODEL     成品包内 alertRule JSON                深信服AD负载均衡器监控-常规阈值
    vCenter监控                 CLOUD_PROVIDER@ONEMODEL   告警规则模板 xlsx（hub 里的文件，已删）     vCenter监控-常规阈值
    主机部署实例监控             HOST                      告警规则模板 xlsx（成品包内仍有一份）     主机部署实例监控-常规阈值
    操作系统SNMP监控            HOST                      告警规则模板 xlsx（hub 里的文件，已删）     操作系统SNMP监控-常规阈值

来源怎么读：
  · 包内 alertRule JSON（套件导入器格式）：alertConditionStrategy[] 每项是一组条件策略，用 alert_pieces.condition_piece 转成积木；
    策略里没写 objectId 的，用规则上的 objectId。
  · 告警规则模板 xlsx：两行表头（第 1 行是合并的分组表头，第 2 行是列名）+ 数据行，一行一组条件策略。按「分组表头 / 列名」定位列
    （表头有重名：三个「描述」、三个「事件过滤器」，不能只按列名找），取「告警条件策略」这一组的列拼成与 JSON 同形的策略对象。
    hub 里的 xlsx 已删除，所以：先找 hub/monitor-kits 下的文件，再找成品 zip 内的副本，都没有就用脚本末尾的来源快照
    （删除前从 hub 文件解析出的原始单元格，附文件的 sha256 与所在提交）。读到真实文件时核对其 sha256 与快照一致，不一致算对账失败。

xlsx 列（0 起算；openpyxl 的列号要 +1）。这套列结构原来登记在 formats/alert-kit/alert-rule-template.yaml，xlsx 模板 2026-12-31 退役后
那个文件已重写为告警规则结构的说明，列结构现在只记在这里：
    1=资源模型 | 4=条件策略名称格式 | 5=告警命中个数 | 6=告警间隔 | 7=告警超时自动恢复 | 8=告警治理建议 | 9=复合条件关系
    10=告警判断窗口 | 11=粒度 | 12=描述 | 13=AND 告警多条件 | 14=屏蔽时间配置 | 15=生效时间 | 16=事件过滤器
    17=复合告警条件（multiConditions JSON）| 18=模板配置 | 19=告警升级条件 | 20=告警恢复个数
  与包内 JSON 对照（8 个两者都有的套件）：条件逐字段相同；差别只有 name（xlsx 存的是名称格式）、description
  （导入器没把「描述」列写进策略）、个别 xlsx 的 diff 条件没带 params。

积木文件开头的说明行由本脚本生成（来源、导入与组合步骤、该套件要注意的事），字段写法见
formats/alert-kit/alert-policy-pieces.yaml。

用法：
    python3 migrate_alert_xlsx_to_pieces.py migrate [--kit 套件名 ...]   执行迁移（不给 --kit = 全部十个；可重复执行，内容相同不写盘）
    python3 migrate_alert_xlsx_to_pieces.py check   [--kit 套件名 ...]   对账：积木文件读回与来源逐条比较，再做 alert_pieces.check（能解析、同模型不重名）
                                                                      与指标核对（条件引用的指标是否由该套件输出）
    python3 migrate_alert_xlsx_to_pieces.py list   [--kit 套件名 ...]   列出迁移清单（套件、模型、来源、积木名、文件是否已生成）
    python3 migrate_alert_xlsx_to_pieces.py snapshot [--kit 套件名 ...]  打印 xlsx 来源快照的 Python 字面量（维护用：hub 里还有 xlsx 时跑，贴回本文件末尾）

退出码：0 全部通过；1 对账失败（积木与来源不同、来源与快照不同、文件解析失败或重名）；2 参数错误 / 来源找不到。
本脚本不连接任何环境；只写 hub/alert-policy/conditions/ 下自己的十个文件。
"""
import argparse
import hashlib
import io
import json
import os
import sys
import zipfile
from collections import OrderedDict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alert_pieces  # noqa: E402

PLATFORMS_DIR = alert_pieces.PLATFORMS_DIR
HUB_KITS = os.path.join(PLATFORMS_DIR, u'hub', u'monitor-kits')
# 退役的包内告警规则 JSON（对账基线）：2026-12-31 起套件包不再带 alertRule，没有构建脚本的 7 个套件从这里读「监控什么、阈值多少」
RETIRED_RULES = os.path.join(PLATFORMS_DIR, u'development', u'tests', u'monitor-kits', u'fixtures', u'retired_alert_rules')
MIGRATED_ON = u'2026-12-31'
SHAPED_ON = u'2026-12-31'       # 起不再照搬旧模板：来源经最佳实践整形后写出
XLSX_GROUP = u'告警条件策略'
# 「告警条件策略」组里读的列：(列名, 策略对象里的键, 类型)
XLSX_COLUMNS = [
    (u'条件策略名称格式', u'name', u'text'), (u'告警间隔', u'alertInterval', u'int'),
    (u'告警超时自动恢复（单位：秒）', u'alertTimeout', u'int'), (u'粒度', u'granularity', u'int'),
    (u'告警治理建议', u'suggestion', u'text'), (u'描述', u'description', u'text'),
    (u'复合条件关系', u'conditionsOperator', u'text'),
    (u'告警命中个数', u'alertCount', u'int'), (u'告警判断窗口', u'detectWindow', u'int'), (u'告警恢复个数', u'recoverCount', u'int'),
    (u'AND 告警多条件', u'andConditions', u'json'), (u'屏蔽时间配置', u'blockTime', u'json'),
    (u'生效时间', u'effectiveTime', u'json'), (u'事件过滤器', u'eventFilterQuery', u'json'),
    (u'复合告警条件', u'multiConditions', u'json'), (u'模板配置', u'templates', u'json'), (u'告警升级条件', u'upgradeCondition', u'json'),
]
TOP_COLUMNS = [(u'资源模型', u'objectId', u'text')]

# 十个套件。groups 是 [(策略序号, 积木名)]；notes 是写进文件头的补充说明。
KITS = [
    OrderedDict([
        (u'kit', u'BCS监控'), (u'kit_version', u'1.0.1'), (u'object_id', u'BCS@ONEMODEL'),
        (u'source', OrderedDict([(u'kind', u'fixture'), (u'file', u'BCS监控.json'), (u'zip', u'监控套件_BCS监控_1.0.1.zip')])),
        (u'groups', [(0, u'BCS监控-实例通用告警')]),
        (u'notes', [u'版本：hub/INDEX.yaml 里本套件没有 version（包名无版本语义），kit_version 取的是成品包 plugin.yaml 的 version。']),
    ]),
    OrderedDict([
        (u'kit', u'BWS监控'), (u'kit_version', u'1.0.1'), (u'object_id', u'BWS@ONEMODEL'),
        (u'source', OrderedDict([(u'kind', u'fixture'), (u'file', u'BWS监控.json'), (u'zip', u'监控套件_BWS监控_1.0.1.zip')])),
        (u'groups', [(0, u'BWS监控-实例通用告警')]),
        (u'notes', [u'版本：hub/INDEX.yaml 里本套件没有 version（包名无版本语义），kit_version 取的是成品包 plugin.yaml 的 version。']),
    ]),
    OrderedDict([
        (u'kit', u'物理服务器Redfish监控套件'), (u'kit_version', u'1.0.19'), (u'object_id', u'PHYSICAL_SERVER@ONEMODEL'),
        (u'source', OrderedDict([(u'kind', u'fixture'), (u'file', u'物理服务器Redfish监控套件.json'), (u'zip', u'物理服务器Redfish监控套件_1.0.19.zip')])),
        (u'groups', [(0, u'物理服务器Redfish监控-设备健康状态'), (1, u'物理服务器Redfish监控-温度状态')]),
        (u'notes', [
            u'「设备健康状态」的 6 个条件带维度限定 status_type = Health，「温度状态」不带；两段都有策略级模板（事件信息 / 解除信息），按原样迁。',
            u'模板里用的 cut 过滤器不在导入工具的已知清单里，预览时会有一条提醒；它是包内 alertRule 原有的写法，平台上实际渲染未验证。',
            u'包内 alertRule 的条件里还有 empty_placeholder、metricDisplayName 等平台回填或含义未查明的键，积木不承载。',
        ]),
    ]),
    OrderedDict([
        (u'kit', u'主机Ping监控'), (u'kit_version', u'0.1.1'), (u'object_id', u'HOST'),
        (u'source', OrderedDict([(u'kind', u'fixture'), (u'file', u'主机Ping监控.json'), (u'zip', u'监控套件_主机Ping监控_0.1.1.zip')])),
        (u'groups', [(0, u'主机Ping监控-可达性与丢包')]),
        (u'notes', []),
    ]),
    OrderedDict([
        (u'kit', u'存储设备SNMP监控-存储模型'), (u'kit_version', u'0.1.12'), (u'object_id', u'STORAGE@ONEMODEL'),
        (u'source', OrderedDict([(u'kind', u'fixture'), (u'file', u'存储设备SNMP监控-存储模型.json'), (u'zip', u'监控套件_存储设备SNMP监控_0.1.12.zip')])),
        (u'groups', [(0, u'存储设备SNMP监控-常规阈值')]),
        (u'notes', [
            u'hub 里原有的同名 xlsx（存储设备SNMP监控_告警规则模板_0.1.11.xlsx，成品包内也有一份 0.1.10）与包内 JSON 的差别只在 diff 条件的 params'
            u'（xlsx 里没带 offset / window），积木按 JSON 迁、保留了 params。',
        ]),
    ]),
    OrderedDict([
        (u'kit', u'物理服务器SNMP监控'), (u'kit_version', u'0.1.15'), (u'object_id', u'PHYSICAL_SERVER@ONEMODEL'),
        (u'source', OrderedDict([(u'kind', u'fixture'), (u'file', u'物理服务器SNMP监控.json'), (u'zip', u'监控套件_物理服务器SNMP监控_0.1.15.zip')])),
        (u'groups', [(0, u'物理服务器SNMP监控-资源阈值告警')]),
        (u'notes', []),
    ]),
    OrderedDict([
        (u'kit', u'深信服AD负载均衡器监控'), (u'kit_version', u'1.0.5'), (u'object_id', u'LOADBALANCER@ONEMODEL'),
        (u'source', OrderedDict([(u'kind', u'fixture'), (u'file', u'深信服AD负载均衡器监控.json'), (u'zip', u'监控套件_深信服AD负载均衡器监控_1.0.5.zip')])),
        (u'groups', [(0, u'深信服AD负载均衡器监控-常规阈值')]),
        (u'notes', [u'版本：hub/INDEX.yaml 是 1.0.4（zip 文件名同），成品包内 plugin.yaml 的 version 写的是 1.0.3——成品包自身的不一致，迁移时未改。']),
    ]),
    OrderedDict([
        (u'kit', u'vCenter监控'), (u'kit_version', u'0.1.16'), (u'object_id', u'CLOUD_PROVIDER@ONEMODEL'),
        (u'source', OrderedDict([(u'kind', u'xlsx'), (u'file', u'vCenter监控_告警规则模板_0.1.15.xlsx'), (u'zip', u'监控套件_vCenter监控_0.1.16.zip'), (u'member', None)])),
        (u'groups', [(0, u'vCenter监控-常规阈值')]),
        (u'notes', [u'description 里的「10%%」是原模板的写法，原样保留。']),
    ]),
    OrderedDict([
        (u'kit', u'主机部署实例监控'), (u'kit_version', u'0.1.25'), (u'object_id', u'HOST'),
        (u'source', OrderedDict([(u'kind', u'xlsx'), (u'file', u'主机部署实例监控_告警规则模板_0.1.24.xlsx'),
                                 (u'zip', u'监控套件_主机部署实例监控_0.1.25.zip'), (u'member', u'主机部署实例监控/主机部署实例监控_告警规则模板.xlsx')])),
        (u'groups', [(0, u'主机部署实例监控-常规阈值')]),
        (u'notes', [
            u'⚠ description 的文字（「…带内 SNMP 通用告警；状态类采用 diff…」）与操作系统SNMP监控模板的描述列相同，和本套件的实际条件不符'
            u'（本套件没有 diff 条件）；迁移时原样保留，待修正。',
            u'hub 里的 xlsx 删除后，来源取成品包内自带的那份（主机部署实例监控_告警规则模板.xlsx，删除前核对过与 hub 的 0.1.24 逐格相同）。',
        ]),
    ]),
    OrderedDict([
        (u'kit', u'操作系统SNMP监控'), (u'kit_version', u'0.1.15'), (u'object_id', u'HOST'),
        (u'source', OrderedDict([(u'kind', u'xlsx'), (u'file', u'操作系统SNMP监控_告警规则模板_0.1.12.xlsx'), (u'zip', u'监控套件_操作系统SNMP监控_0.1.15.zip'), (u'member', None)])),
        (u'groups', [(0, u'操作系统SNMP监控-常规阈值')]),
        (u'notes', [
            u'模板版本 0.1.12 落后于套件 0.1.14（hub/INDEX.yaml 0.1.14 的 history 写明告警模板没变）：模板引用的 5 个指标都在套件 0.1.14 的别名指标里，没有引用套件没有的指标。',
            u'开发目录 os-snmp-monitoring/alertRule/操作系统SNMP告警.json 与本模板的条件逐字段相同（只是没有 description），以 hub 成品的 xlsx 为准。',
        ]),
    ]),
]

# 来源快照：hub/monitor-kits 下的 xlsx 删除前解析出的原始单元格（表头两行 + 每个数据行的非空格），只给只有 xlsx 的三个套件用。
# 维护：hub 里还有 xlsx 时跑 `snapshot --commit <提交号>` 重新生成，贴回这里。taken_from 记文件路径、sha256 与能用 git show 取回的提交。
SNAPSHOTS = {
    "vCenter监控": {
        "sha256": "0e1aee62a6e11f26f592d6e2597c382bfdf1743263fba1e9bc652635f71a68af",
        "taken_from": "hub/monitor-kits/vCenter监控_告警规则模板_0.1.15.xlsx（b692cf29）",
        "headers": [['模板名称', '资源模型', '规则名称格式', '优先级', '告警条件策略', None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None], [None, None, None, None, '条件策略名称格式', '告警命中个数', '告警间隔', '告警超时自动恢复（单位：秒）', '告警治理建议', '复合条件关系', '告警判断窗口', '粒度', '描述', 'AND 告警多条件', '屏蔽时间配置', '生效时间', '事件过滤器', '复合告警条件', '模板配置', '告警升级条件', '告警恢复个数']],
        "rows": [
            json.loads("{\"1\":\"CLOUD_PROVIDER@ONEMODEL\",\"4\":\"{name} vCenter关键指标告警\",\"6\":60,\"12\":\"vCenter关键指标默认告警；阈值对齐现网Zabbix：集群红/黄、数据存储空间85%/95%、读写延迟1000ms、宿主机重启10分钟内、连接断开、总体状态黄/红、气球内存10%%；虚拟机电源状态变化diff、Tools异常。级别仅warning/critical（平台枚举）。\",\"9\":\"or\",\"5\":3,\"10\":3,\"20\":1,\"13\":[],\"15\":{\"type\":\"static\",\"static\":{\"dayStartTime\":\"00:00:00\",\"dayEndTime\":\"23:59:59\",\"dayOfWeek\":[1,2,3,4,5,6,0]}},\"16\":{\"type\":\"filter\",\"filter\":{\"conditionGroup\":[{\"conditionList\":[]}]}},\"17\":[{\"metricName\":\"vcenter_available\",\"mode\":\"static\",\"type\":\"equal\",\"threshold\":0,\"alertCount\":1,\"recoverCount\":1,\"detectWindow\":1,\"comparators\":[{\"level\":\"critical\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"equal\"}]},{\"metricName\":\"vcenter_collect_complete\",\"mode\":\"static\",\"type\":\"equal\",\"threshold\":0,\"alertCount\":1,\"recoverCount\":1,\"detectWindow\":1,\"comparators\":[{\"level\":\"warning\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"equal\"}]},{\"metricName\":\"vcenter_cluster_status\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":0,\"alertCount\":1,\"recoverCount\":1,\"detectWindow\":1,\"comparators\":[{\"level\":\"warning\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"bigger_than\"},{\"level\":\"critical\",\"threshold\":1,\"displayThreshold\":1,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"vcenter_datastore_usage_pct\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":85,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":85,\"displayThreshold\":85,\"tolerance\":0,\"type\":\"bigger_than\"},{\"level\":\"critical\",\"threshold\":95,\"displayThreshold\":95,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"vcenter_datastore_read_latency_ms\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":1000,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":1000,\"displayThreshold\":1000,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"vcenter_datastore_write_latency_ms\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":1000,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":1000,\"displayThreshold\":1000,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"vcenter_datastore_accessible\",\"mode\":\"static\",\"type\":\"equal\",\"threshold\":0,\"alertCount\":1,\"recoverCount\":1,\"detectWindow\":1,\"comparators\":[{\"level\":\"critical\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"equal\"}]},{\"metricName\":\"vcenter_host_connection_state\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":0,\"alertCount\":1,\"recoverCount\":1,\"detectWindow\":1,\"comparators\":[{\"level\":\"warning\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"bigger_than\"},{\"level\":\"critical\",\"threshold\":1,\"displayThreshold\":1,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"vcenter_host_overall_status\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":0,\"alertCount\":1,\"recoverCount\":1,\"detectWindow\":1,\"comparators\":[{\"level\":\"warning\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"bigger_than\"},{\"level\":\"critical\",\"threshold\":1,\"displayThreshold\":1,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"vcenter_host_uptime_seconds\",\"mode\":\"static\",\"type\":\"smaller_than\",\"threshold\":600,\"alertCount\":1,\"recoverCount\":1,\"detectWindow\":1,\"comparators\":[{\"level\":\"warning\",\"threshold\":600,\"displayThreshold\":600,\"tolerance\":0,\"type\":\"smaller_than\"}]},{\"metricName\":\"vcenter_host_cpu_usage_pct\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":90,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":90,\"displayThreshold\":90,\"tolerance\":0,\"type\":\"bigger_than\"},{\"level\":\"critical\",\"threshold\":95,\"displayThreshold\":95,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"vcenter_host_mem_usage_pct\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":90,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":90,\"displayThreshold\":90,\"tolerance\":0,\"type\":\"bigger_than\"},{\"level\":\"critical\",\"threshold\":95,\"displayThreshold\":95,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"vcenter_host_mem_ballooned_pct\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":10,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":10,\"displayThreshold\":10,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"vcenter_host_power_state\",\"mode\":\"static\",\"type\":\"equal\",\"threshold\":0,\"alertCount\":1,\"recoverCount\":1,\"detectWindow\":1,\"comparators\":[{\"level\":\"warning\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"equal\"}]},{\"threshold\":[null,null],\"alertCount\":1,\"recoverCount\":0,\"detectWindow\":1,\"params\":[{\"key\":\"offset\",\"value\":0},{\"key\":\"window\",\"value\":8}],\"metricName\":\"vcenter_vm_power_state\",\"mode\":\"static\",\"type\":\"diff\",\"comparators\":[{\"level\":\"warning\",\"threshold\":[null,null],\"displayThreshold\":[null,null],\"displayUnit\":\"\",\"params\":[{\"key\":\"offset\",\"value\":0},{\"key\":\"window\",\"value\":8}],\"tolerance\":0,\"type\":\"diff\"}]},{\"metricName\":\"vcenter_vm_tools_status\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":0,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"bigger_than\"}]}],\"19\":{\"enable\":false}}"),
        ],
    },
    "主机部署实例监控": {
        "sha256": "c2e89d30fd9638cefae86c9b99e14d5c8725efdcfcc26fa1fd597141e28b2a2c",
        "taken_from": "hub/monitor-kits/主机部署实例监控_告警规则模板_0.1.24.xlsx（b692cf29）",
        "headers": [['模板名称', '资源模型', '规则名称格式', '优先级', '告警条件策略', None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None], [None, None, None, None, '条件策略名称格式', '告警命中个数', '告警间隔', '告警超时自动恢复（单位：秒）', '告警治理建议', '复合条件关系', '告警判断窗口', '粒度', '描述', 'AND 告警多条件', '屏蔽时间配置', '生效时间', '事件过滤器', '复合告警条件', '模板配置', '告警升级条件', '告警恢复个数']],
        "rows": [
            json.loads("{\"1\":\"HOST\",\"4\":\"{hostname}部署实例进程端口与资源告警\",\"6\":60,\"12\":\"操作系统 Linux/Windows 带内 SNMP 通用告警；状态类采用 diff，阈值类按连续采样触发。\",\"9\":\"or\",\"5\":3,\"10\":3,\"20\":1,\"13\":[],\"15\":{\"type\":\"static\",\"static\":{\"dayStartTime\":\"00:00:00\",\"dayEndTime\":\"23:59:59\",\"dayOfWeek\":[1,2,3,4,5,6,0]}},\"16\":{\"type\":\"filter\",\"filter\":{\"conditionGroup\":[{\"conditionList\":[]}]}},\"17\":[{\"metricName\":\"deploy_instance_process_alive\",\"mode\":\"static\",\"type\":\"equal\",\"threshold\":0,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"equal\"},{\"level\":\"critical\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"equal\"}]},{\"metricName\":\"deploy_instance_port_listen\",\"mode\":\"static\",\"type\":\"equal\",\"threshold\":0,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"equal\"}]},{\"metricName\":\"deploy_instance_config_valid\",\"mode\":\"static\",\"type\":\"equal\",\"threshold\":0,\"alertCount\":1,\"recoverCount\":1,\"detectWindow\":1,\"comparators\":[{\"level\":\"warning\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"equal\"}]},{\"metricName\":\"deploy_instance_collect_success\",\"mode\":\"static\",\"type\":\"equal\",\"threshold\":0,\"alertCount\":1,\"recoverCount\":1,\"detectWindow\":1,\"comparators\":[{\"level\":\"critical\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"equal\"}]},{\"metricName\":\"deploy_instance_zombie_process_count\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":0,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":0,\"displayThreshold\":0,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"deploy_instance_process_cpu_percent\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":80,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":80,\"displayThreshold\":80,\"tolerance\":0,\"type\":\"bigger_than\"},{\"level\":\"critical\",\"threshold\":95,\"displayThreshold\":95,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"deploy_instance_process_memory_percent\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":80,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":80,\"displayThreshold\":80,\"tolerance\":0,\"type\":\"bigger_than\"},{\"level\":\"critical\",\"threshold\":90,\"displayThreshold\":90,\"tolerance\":0,\"type\":\"bigger_than\"}]},{\"metricName\":\"deploy_instance_process_fd_usage_percent\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":80,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":80,\"displayThreshold\":80,\"tolerance\":0,\"type\":\"bigger_than\"},{\"level\":\"critical\",\"threshold\":90,\"displayThreshold\":90,\"tolerance\":0,\"type\":\"bigger_than\"}]}],\"19\":{\"enable\":false}}"),
        ],
    },
    "操作系统SNMP监控": {
        "sha256": "55086bb08b997a4fcb0415680b19c3dcad52a1dc8e7cd78c945e329932cb8d3d",
        "taken_from": "hub/monitor-kits/操作系统SNMP监控_告警规则模板_0.1.12.xlsx（b692cf29）",
        "headers": [['模板名称', '资源模型', '规则名称格式', '优先级', '告警条件策略', None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None], [None, None, None, None, '条件策略名称格式', '告警命中个数', '告警间隔', '告警超时自动恢复（单位：秒）', '告警治理建议', '复合条件关系', '告警判断窗口', '粒度', '描述', 'AND 告警多条件', '屏蔽时间配置', '生效时间', '事件过滤器', '复合告警条件', '模板配置', '告警升级条件', '告警恢复个数']],
        "rows": [
            json.loads("{\"1\":\"HOST\",\"4\":\"{hostname}操作系统SNMP通用告警规则\",\"6\":60,\"12\":\"操作系统 Linux/Windows 带内 SNMP 通用告警；状态类采用 diff，阈值类按连续采样触发。\",\"9\":\"or\",\"5\":3,\"10\":3,\"20\":1,\"13\":[],\"15\":{\"type\":\"static\",\"static\":{\"dayStartTime\":\"00:00:00\",\"dayEndTime\":\"23:59:59\",\"dayOfWeek\":[1,2,3,4,5,6,0]}},\"16\":{\"type\":\"filter\",\"filter\":{\"conditionGroup\":[{\"conditionList\":[]}]}},\"17\":[{\"metricName\":\"os_snmp_available\",\"mode\":\"static\",\"type\":\"diff\",\"threshold\":[null,null],\"alertCount\":1,\"recoverCount\":0,\"detectWindow\":1,\"comparators\":[{\"level\":\"warning\",\"threshold\":[null,null],\"displayThreshold\":[null,null],\"displayUnit\":\"\",\"params\":[{\"key\":\"offset\",\"value\":0},{\"key\":\"window\",\"value\":8}],\"tolerance\":0}],\"displayThreshold\":[null,null],\"params\":[{\"key\":\"offset\",\"value\":0},{\"key\":\"window\",\"value\":8}]},{\"metricName\":\"os_cpu_util\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":80,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":80,\"displayThreshold\":80,\"type\":\"bigger_than\",\"tolerance\":0},{\"level\":\"critical\",\"threshold\":95,\"displayThreshold\":95,\"type\":\"bigger_than\",\"tolerance\":0}]},{\"metricName\":\"os_mem_pused\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":80,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":80,\"displayThreshold\":80,\"type\":\"bigger_than\",\"tolerance\":0},{\"level\":\"critical\",\"threshold\":90,\"displayThreshold\":90,\"type\":\"bigger_than\",\"tolerance\":0}]},{\"metricName\":\"os_fs_pused\",\"mode\":\"static\",\"type\":\"bigger_than\",\"threshold\":80,\"alertCount\":3,\"recoverCount\":1,\"detectWindow\":3,\"comparators\":[{\"level\":\"warning\",\"threshold\":80,\"displayThreshold\":80,\"type\":\"bigger_than\",\"tolerance\":0},{\"level\":\"critical\",\"threshold\":90,\"displayThreshold\":90,\"type\":\"bigger_than\",\"tolerance\":0}]},{\"metricName\":\"os_if_oper_status\",\"mode\":\"static\",\"type\":\"diff\",\"threshold\":[null,null],\"alertCount\":1,\"recoverCount\":0,\"detectWindow\":1,\"comparators\":[{\"level\":\"warning\",\"threshold\":[null,null],\"displayThreshold\":[null,null],\"displayUnit\":\"\",\"params\":[{\"key\":\"offset\",\"value\":0},{\"key\":\"window\",\"value\":8}],\"tolerance\":0}],\"displayThreshold\":[null,null],\"params\":[{\"key\":\"offset\",\"value\":0},{\"key\":\"window\",\"value\":8}]}],\"19\":{\"enable\":false}}"),
        ],
    },
}


# ---------------------------------------------------------------------------
# 读来源
# ---------------------------------------------------------------------------
def _kit_by_name(name):
    for kit in KITS:
        if kit[u'kit'] == name:
            return kit
    raise KeyError(u'不认识的套件：%s（只能是：%s）' % (name, u'、'.join([k[u'kit'] for k in KITS])))


def _read_retired_rule(source):
    u"""退役的包内告警规则 JSON（夹具 development/tests/monitor-kits/fixtures/retired_alert_rules/<套件名>.json，内容是重打前的原件）。"""
    path = os.path.join(RETIRED_RULES, source[u'file'])
    if not os.path.isfile(path):
        raise IOError(u'找不到退役的包内告警规则（夹具）：%s' % path)
    with open(path, 'rb') as fh:
        return json.loads(fh.read().decode(u'utf-8'), object_pairs_hook=OrderedDict)


def _alias_metrics(zip_name):
    u"""成品包 alias_metric.json 里的指标名（套件输出的别名指标）。"""
    path = os.path.join(HUB_KITS, zip_name)
    if not os.path.isfile(path):
        return None
    zf = zipfile.ZipFile(path)
    try:
        members = [m for m in zf.namelist() if m.endswith(u'/alias_metric.json') or m == u'alias_metric.json']
        if not members:
            return None
        data = json.loads(zf.read(members[0]).decode(u'utf-8'), object_pairs_hook=OrderedDict)
    finally:
        zf.close()
    rows = data if isinstance(data, list) else (data.get(u'data') or data.get(u'metrics') or [])
    return [row.get(u'name') for row in rows if isinstance(row, dict) and row.get(u'name')]


def _xlsx_cells(raw):
    u"""xlsx 文件的字节 → (表头两行, 数据行)。表头截到用到的最后一列；每个数据行只留本脚本读的列：
    {列号(0起): 值}，JSON 列已解析成对象（与快照同形，可以直接比较）。"""
    try:
        import openpyxl
    except ImportError:
        raise IOError(u'读取 xlsx 需要 openpyxl（pip install openpyxl）')
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    headers = [list(rows[0]) if rows else [], list(rows[1]) if len(rows) > 1 else []]
    used = [_column(headers, group, name) for group, columns in ((None, TOP_COLUMNS), (XLSX_GROUP, XLSX_COLUMNS)) for name, _, _ in columns]
    width = max(used) + 1
    headers = [h[:width] for h in headers]
    data = []
    for values in rows[2:]:
        cells = OrderedDict()
        for group, columns in ((None, TOP_COLUMNS), (XLSX_GROUP, XLSX_COLUMNS)):
            for name, key, kind in columns:
                c = _column(headers, group, name)
                if c < len(values) and values[c] not in (None, u''):
                    cells[c] = json.loads(values[c], object_pairs_hook=OrderedDict) if kind == u'json' else values[c]
        if cells:
            data.append(cells)
    return headers, data


def _snapshot_cells(snapshot):
    u"""内置快照 → 与 _xlsx_cells 相同的形式。"""
    return [list(h) for h in snapshot[u'headers']], [OrderedDict([(int(k), v) for k, v in row.items()]) for row in snapshot[u'rows']]


def _column(headers, group, name):
    r1, r2 = headers
    width = max(len(r1), len(r2))
    r1, r2 = list(r1) + [None] * (width - len(r1)), list(r2) + [None] * (width - len(r2))
    if group is None:
        for c in range(width):
            if r1[c] == name and not r2[c]:
                return c
        raise KeyError(u'表头里找不到顶层列「%s」' % name)
    current = None
    for c in range(width):
        if r1[c] and r2[c]:
            current = r1[c]
        if r2[c] == name and current == group:
            return c
    raise KeyError(u'表头里找不到「%s / %s」' % (group, name))


def row_to_strategy(headers, cells):
    u"""xlsx 的一个数据行（_xlsx_cells 的形式，或内置快照）→ 套件导入器格式的条件策略对象（与包内 alertRule JSON 里的 alertConditionStrategy[] 同形）。"""
    strategy = OrderedDict()
    for group, columns in ((None, TOP_COLUMNS), (XLSX_GROUP, XLSX_COLUMNS)):
        for name, key, kind in columns:
            c = _column(headers, group, name)
            if c not in cells:
                continue
            value = cells[c]
            if kind == u'json' and not isinstance(value, (dict, list)):
                value = json.loads(value, object_pairs_hook=OrderedDict)
            elif kind == u'int':
                value = int(value)
            strategy[key] = value
    if u'conditionsOperator' not in strategy:
        strategy[u'conditionsOperator'] = u'or'
    return strategy


def load_source(kit):
    u"""→ (策略对象列表, 来源说明, 额外信息)。xlsx 来源：hub 文件 → 成品包内副本 → 内置快照；读到真实文件时核对其 sha256 与快照一致。"""
    source = kit[u'source']
    extra = {u'problems': [], u'zip': None}
    if source[u'kind'] == u'fixture':
        rule = _read_retired_rule(source)
        strategies = list(rule.get(u'alertConditionStrategy') or [])
        extra[u'zip'], extra[u'rule'] = source[u'zip'], rule
        return strategies, u'退役的包内告警规则（夹具 fixtures/retired_alert_rules/%s）' % source[u'file'], extra
    extra[u'zip'] = source[u'zip']
    snapshot = SNAPSHOTS.get(kit[u'kit'])
    raw, where = None, u''
    hub_path = os.path.join(HUB_KITS, source[u'file'])
    if os.path.isfile(hub_path):
        with open(hub_path, u'rb') as fh:
            raw = fh.read()
        where = u'hub/monitor-kits/%s' % source[u'file']
    elif source.get(u'zip') and source.get(u'member'):
        zip_path = os.path.join(HUB_KITS, source[u'zip'])
        if os.path.isfile(zip_path):
            zf = zipfile.ZipFile(zip_path)
            try:
                raw = zf.read(source[u'member']) if source[u'member'] in zf.namelist() else None   # 新版套件包不再带 xlsx：没有就退回快照
            finally:
                zf.close()
            where = u'成品包 %s 内的 %s' % (source[u'zip'], source[u'member'])
    if raw is not None:
        if snapshot and snapshot[u'sha256'] != hashlib.sha256(raw).hexdigest():
            extra[u'problems'].append(u'%s 与脚本里的来源快照不是同一个文件（sha256 不同）' % where)
        headers, data = _xlsx_cells(raw)
        return [row_to_strategy(headers, cells) for cells in data], where, extra
    if not snapshot:
        raise IOError(u'%s：hub 里的 xlsx 已删除、成品包里没有副本、脚本里也没有来源快照' % source[u'file'])
    headers, data = _snapshot_cells(snapshot)
    return [row_to_strategy(headers, cells) for cells in data], u'来源快照（%s，删除前记录的 sha256 %s…）' % (
        snapshot[u'taken_from'], snapshot[u'sha256'][:12]), extra


def expected_pieces(kit):
    u"""来源 → 期望的积木列表（先按最佳实践整形，与积木文件读回的结果同形，用于对账）。"""
    strategies, where, extra = load_source(kit)
    if len(strategies) != len(kit[u'groups']):
        raise IOError(u'%s：来源里有 %d 组条件策略，脚本登记的是 %d 组' % (kit[u'kit'], len(strategies), len(kit[u'groups'])))
    rule_id = (extra.get(u'rule') or {}).get(u'objectId') or kit[u'object_id']
    pieces = []
    for index, name in kit[u'groups']:
        strategy = strategies[index]
        if strategy.get(u'objectId') and strategy[u'objectId'] != kit[u'object_id']:
            raise IOError(u'%s：第 %d 组策略的 objectId 是 %s，脚本登记的是 %s' % (kit[u'kit'], index, strategy[u'objectId'], kit[u'object_id']))
        if rule_id != kit[u'object_id']:
            raise IOError(u'%s：来源规则的 objectId 是 %s，脚本登记的是 %s' % (kit[u'kit'], rule_id, kit[u'object_id']))
        pieces.append(alert_pieces.condition_piece(strategy, kit[u'kit'], kit[u'kit_version'], name=name, object_id=rule_id))
    # 2026-12-31 起不再照搬旧模板：来源只提供「监控什么、阈值多少」，写出与对账的都是经最佳实践整形后的积木
    return alert_pieces.shape_conditions(pieces), where, extra


def origin_description(kit):
    u"""文件头「来源」行里写的原始出处（固定写原始文件，不随运行时从哪里读到来源而变，保证 migrate 幂等）。"""
    source = kit[u'source']
    if source[u'kind'] == u'xlsx':
        return u'告警规则模板 xlsx hub/monitor-kits/%s（已退役删除）' % source[u'file']
    return u'退役的包内告警规则 %s（已从套件包移到测试夹具）' % source[u'file']


def header_notes(kit, pieces, extra):
    u"""积木文件开头的说明行。"""
    lines = [
        u'告警策略积木：%s（%s）' % (kit[u'kit'], kit[u'object_id']),
        u'来源：套件「%s」%s。监控什么、阈值取自原来的 %s；' % (kit[u'kit'], kit[u'kit_version'], origin_description(kit)),
        u'分组、等级、触发与解除、事件与解除模板、处理建议由 development/scripts/alert_best_practice.py 按最佳实践生成（%s 起，不再照搬旧模板）。'
        u'不要手改本文件：要改某个指标进哪一组、改比较器或阈值，改 alert_best_practice.KIT_DESIGN。' % SHAPED_ON,
    ]
    lines.extend(kit[u'notes'])
    metrics = []
    for piece in pieces:
        for cond in piece[u'conditions']:
            if cond[u'metric'] not in metrics:
                metrics.append(cond[u'metric'])
    alias = _alias_metrics(kit[u'source'].get(u'zip')) if kit[u'source'].get(u'zip') else None
    if alias is None:
        lines.append(u'指标核对：没读到成品包的 alias_metric.json，未核对条件引用的指标是否由套件输出。')
    else:
        missing = [m for m in metrics if m not in alias]
        if missing:
            lines.append(u'⚠ 指标核对：%d 个条件引用了套件 %s 没有的指标：%s（原样迁出，导入后这些条件不会触发）。' % (
                len(missing), kit[u'kit_version'], u'、'.join(missing)))
        else:
            lines.append(u'指标核对：%d 个条件引用的 %d 个指标都在套件 %s 的别名指标里。' % (
                sum([len(p[u'conditions']) for p in pieces]), len(metrics), kit[u'kit_version']))
    if kit[u'source'][u'kind'] == u'fixture':
        rule = extra.get(u'rule') or {}
        lines.append(u'套件包里原来的 alertRule 已移到测试夹具（%s），新版套件包不再带它，激活不会自动生成规则；'
                    u'用旧版包激活过的环境里那条自动生成的规则「%s」可以删除。' % (kit[u'source'][u'file'], rule.get(u'name') or u''))
    else:
        lines.append(u'成品包 %s 内不带 alertRule，激活套件不会自动生成规则。' % kit[u'source'][u'zip'])
    lines.extend([
        u'导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。',
        u'组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。',
        u'字段与写法：formats/alert-kit/alert-policy-pieces.yaml',
    ])
    return lines


# ---------------------------------------------------------------------------
# 子命令
# ---------------------------------------------------------------------------
def _piece_file(kit):
    return alert_pieces.piece_path(u'condition', kit[u'kit'])


def cmd_migrate(kits):
    failed = 0
    for kit in kits:
        try:
            pieces, where, extra = expected_pieces(kit)
        except Exception as error:                                   # noqa: B902 - 逐个套件报告
            print(u'✗ %s：读不到来源——%s' % (kit[u'kit'], error))
            failed += 1
            continue
        if extra[u'problems']:
            print(u'✗ %s：%s' % (kit[u'kit'], u'；'.join(extra[u'problems'])))
            failed += 1
            continue
        path, changed = alert_pieces.write_pieces(u'condition', kit[u'kit'], pieces, header_notes(kit, pieces, extra))
        print(u'%s %s（%s）：%d 段积木，%s' % (u'✓' if changed else u'=', kit[u'kit'], kit[u'object_id'], len(pieces),
                                           u'已写出' if changed else u'内容相同，未写盘'))
        if changed:
            print(u'    %s' % os.path.relpath(path, PLATFORMS_DIR))
    return 1 if failed else 0


def _first_diff(expected, actual):
    u"""期望积木（来源经整形后）与文件读回的积木的第一处不同；相同返回空串。
    可选键（事件模板 / 解除模板 / 处理建议 / 生效时间…）两边都是空算相同：来源迁出来时写成空串，渲染成文本时被省略，文件读回就没有这个键。"""
    optional = set([key for keys in alert_pieces.load_tool().OPTIONAL_KEYS.values() for key in keys])
    if len(expected) != len(actual):
        return u'积木段数 %d ≠ 来源整形后 %d' % (len(actual), len(expected))
    for i, (a, b) in enumerate(zip(expected, actual)):
        for key in sorted(set(a) | set(b)):
            if a.get(key) == b.get(key) or (key in optional and not a.get(key) and not b.get(key)):
                continue
            if key == u'conditions' and len(a[key]) == len(b[key]):
                for j, (ca, cb) in enumerate(zip(a[key], b[key])):
                    if ca != cb:
                        return u'第 %d 段「%s」条件[%d]（%s）：文件=%s 来源=%s' % (
                            i + 1, a[u'name'], j, ca[u'metric'], json.dumps(cb, ensure_ascii=False, default=str)[:300],
                            json.dumps(ca, ensure_ascii=False, default=str)[:300])
            return u'第 %d 段「%s」的 %s：文件=%s 来源=%s' % (
                i + 1, a[u'name'], key, json.dumps(b.get(key), ensure_ascii=False, default=str)[:300],
                json.dumps(a.get(key), ensure_ascii=False, default=str)[:300])
    return u''


def cmd_check(kits):
    failed = 0
    paths = []
    for kit in kits:
        label = u'%s（%s）' % (kit[u'kit'], kit[u'object_id'])
        try:
            pieces, where, extra = expected_pieces(kit)
        except Exception as error:                                   # noqa: B902 - 逐个套件报告
            print(u'✗ %s：读不到来源——%s' % (label, error))
            failed += 1
            continue
        for problem in extra[u'problems']:
            print(u'✗ %s：%s' % (label, problem))
            failed += 1
        path = _piece_file(kit)
        if not os.path.isfile(path):
            print(u'✗ %s：积木文件不存在（%s）' % (label, os.path.relpath(path, PLATFORMS_DIR)))
            failed += 1
            continue
        paths.append(path)
        try:
            actual = [piece for piece, _ in alert_pieces.read_pieces(path)]
        except Exception as error:                                   # noqa: B902 - 逐个套件报告
            print(u'✗ %s：积木文件解析失败——%s' % (label, getattr(error, u'message', error)))
            failed += 1
            continue
        diff = _first_diff(pieces, actual)
        if diff:
            print(u'✗ %s：与来源不同——%s' % (label, diff))
            failed += 1
        else:
            print(u'✓ %s：%d 段、%d 个条件，与「来源经最佳实践整形后」的结果逐条相同（来源：%s）' % (
                label, len(pieces), sum([len(p[u'conditions']) for p in pieces]), where))
    if paths:
        problems, warnings = alert_pieces.check(paths)
        for warning in warnings:
            print(u'提醒：%s' % warning)
        for problem in problems:
            print(u'✗ %s' % problem)
        failed += len(problems)
        print((u'✓ ' if not problems else u'✗ ') + u'alert_pieces.check：%d 个文件、%d 段积木%s' % (
            len(paths), sum([len(alert_pieces.read_pieces(p)) for p in paths]), u'，全部能解析、同一模型下没有重名' if not problems else u'，%d 个问题' % len(problems)))
    print((u'✓ ' if not failed else u'✗ ') + u'对账 %d 个套件：%s' % (len(kits), u'全部通过' if not failed else u'%d 处失败' % failed))
    return 1 if failed else 0


def cmd_list(kits):
    print(u'套件\t模型\t来源\t积木名\t文件')
    for kit in kits:
        source = kit[u'source']
        where = (u'夹具 %s' % source[u'file']) if source[u'kind'] == u'fixture' else (u'包内 %s' % source[u'member']) if source[u'kind'] == u'zip' else (u'xlsx %s' % source[u'file'])
        path = _piece_file(kit)
        state = os.path.relpath(path, PLATFORMS_DIR) if os.path.isfile(path) else u'（未生成）'
        for _, name in kit[u'groups']:
            print(u'%s\t%s\t%s\t%s\t%s' % (kit[u'kit'], kit[u'object_id'], where, name, state))
    return 0


def cmd_snapshot(kits, commit):
    u"""打印 xlsx 来源快照的 Python 字面量（从 hub 里的 xlsx 生成；hub 里没有就报错），贴回本文件的 SNAPSHOTS。"""
    for kit in kits:
        if kit[u'source'][u'kind'] != u'xlsx':
            continue
        path = os.path.join(HUB_KITS, kit[u'source'][u'file'])
        if not os.path.isfile(path):
            print(u'✗ %s：hub 里没有 %s，无法生成快照' % (kit[u'kit'], kit[u'source'][u'file']))
            continue
        with open(path, u'rb') as fh:
            raw = fh.read()
        headers, data = _xlsx_cells(raw)
        sha = hashlib.sha256(raw).hexdigest()
        rel = u'hub/monitor-kits/' + kit[u'source'][u'file']
        print(u'    %s: {' % json.dumps(kit[u'kit'], ensure_ascii=False))
        print(u'        %s: %s,' % (json.dumps(u'sha256', ensure_ascii=False), json.dumps(sha)))
        print(u'        %s: %s,' % (json.dumps(u'taken_from', ensure_ascii=False),
                                  json.dumps(u'%s（%s）' % (rel, commit or u'<提交号>'), ensure_ascii=False)))
        print(u'        %s: %s,' % (json.dumps(u'headers', ensure_ascii=False), repr(headers)))
        print(u'        %s: [' % json.dumps(u'rows', ensure_ascii=False))
        for cells in data:
            print(u'            json.loads(%s),' % json.dumps(json.dumps(OrderedDict([(str(c), v) for c, v in cells.items()]),
                                                                      ensure_ascii=False, separators=(u',', u':')), ensure_ascii=False))
        print(u'        ],')
        print(u'    },')
    return 0


EXAMPLES = {
    u'migrate': u'示例：\n  python3 migrate_alert_xlsx_to_pieces.py migrate                   # 全部十个套件，内容相同的不写盘\n'
                u'  python3 migrate_alert_xlsx_to_pieces.py migrate --kit vCenter监控          # 只迁一个套件',
    u'check': u'示例：\n  python3 migrate_alert_xlsx_to_pieces.py check                     # 十个套件对账 + alert_pieces.check + 指标核对\n'
              u'  python3 migrate_alert_xlsx_to_pieces.py check --kit 操作系统SNMP监控   # 只对一个套件对账（来源：hub 文件 → 成品包内副本 → 内置快照）',
    u'list': u'示例：\n  python3 migrate_alert_xlsx_to_pieces.py list',
    u'snapshot': u'示例（hub 里还有告警规则模板 xlsx 时）：\n  python3 migrate_alert_xlsx_to_pieces.py snapshot --commit <提交号>   # 输出贴回本文件末尾的 SNAPSHOTS',
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     epilog=u'退出码：0 全部通过；1 对账失败；2 参数错误或来源找不到。只写 hub/alert-policy/conditions/ 下自己的十个文件，不连接任何环境。')
    sub = parser.add_subparsers(dest=u'command')
    for name, text in ((u'migrate', u'执行迁移（可重复执行，内容相同不写盘）'), (u'check', u'对账：积木读回与来源逐条比较，再校验解析 / 重名 / 指标'),
                       (u'list', u'列出迁移清单'), (u'snapshot', u'打印 xlsx 来源快照的 Python 字面量（维护用）')):
        one = sub.add_parser(name, help=text, description=text, formatter_class=argparse.RawDescriptionHelpFormatter,
                             epilog=EXAMPLES[name])
        one.add_argument(u'--kit', action=u'append', default=[], help=u'只处理这些套件（套件名，可多次给）；不给 = 全部十个')
        if name == u'snapshot':
            one.add_argument(u'--commit', default=u'', help=u'写进快照 taken_from 的提交号（说明从哪个提交可以用 git show 取回 xlsx）')
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    try:
        kits = [_kit_by_name(name) for name in args.kit] if args.kit else list(KITS)
    except KeyError as error:
        print(u'%s' % error)
        return 2
    if args.command == u'snapshot':
        return cmd_snapshot(kits, args.commit)
    return {u'migrate': cmd_migrate, u'check': cmd_check, u'list': cmd_list}[args.command](kits)


if __name__ == u'__main__':
    sys.exit(main())
