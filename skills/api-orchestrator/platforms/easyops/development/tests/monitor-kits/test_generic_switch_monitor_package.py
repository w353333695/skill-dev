#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通用交换机监控套件（metricbeat 型）离线测试——不连网络、不连设备。

覆盖 1.2.0「对齐 Zabbix」的改动、1.2.1 把端口 link 状态告警改成 diff、1.2.2 的占位值过滤，
以及 1.2.4 的告警（一条规则两组条件策略：常规阈值「或」+ 端口状态「且」，一个两行模板）：
- 已有定义不动：24 个旧指标、13 个旧处理器、模板旧行、关联模型文件、仪表盘、readme 旧内容；
- 新增 10 个指标的 origin / alias / 指标集定义，以及模板里的 OID；
- processors 覆盖丢包速率与光功率换算；
- 16 条常规阈值告警条件（不含端口 link 状态）的阈值、级别、窗口和格式；告警模板 xlsx 的条件列表与构建脚本的定义一致；
- 端口状态这组条件是「状态码指标发生变化（突增突降）且 实际状态指标（文本）不等于 up」，条件关系为 and；
  两个条件落在两个指标上（平台对同一指标只保留一个条件）；模板第 4 行，规则信息各列与第 3 行相同；
- 1.2.2：各品牌温度值过滤排除占位值 65535；双工与光功率只保留 link up（ifOperStatus=1）的端口；
- 套件 ZIP 和开发目录都不带告警文件（xlsx 是唯一的告警交付格式）；
- ZIP 结构（单根目录、目录先于文件、权限、时间戳、可重复）与校验器；
- 可选：调用 go test 渲染各品牌模板，再用 PyYAML 复核渲染结果（找不到 go 时跳过）。

运行：
    cd skills/api-orchestrator/platforms/easyops/development
    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests/monitor-kits -p 'test_generic_switch_monitor*.py' -v

阈值口径：现网 Zabbix 的华为/Brocade 一侧（H3C 与之不一致时取更严的一方）。
"""
import hashlib
import importlib.util
import json
import openpyxl
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

DEVELOPMENT = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[7]
TESTS_DIR = Path(__file__).resolve().parent
KIT = DEVELOPMENT / "monitor-kits/generic-switch-monitoring"
BUILDER = DEVELOPMENT / "scripts/build_generic_switch_monitor_kit.py"
VALIDATOR = DEVELOPMENT / "scripts/validate_monitor_kit.py"
BASE_XLSX = DEVELOPMENT / "monitor-kits/host-deploy-instance-monitoring/主机部署实例监控_告警规则模板.xlsx"
BUILD_TMP = REPO_ROOT / "tmp/generic-switch-monitoring-build"
NAME = "通用交换机监控"
OBJECT_ID = "SWITCH@ONEMODEL"
VERSION = "1.2.4"

IF_LABEL = "snmp.netware.device_ifname"


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_json(relative):
    return json.loads((KIT / relative).read_text(encoding="utf-8"))


# 1.1.9（git 历史版本）的内容指纹：用于断言「已有的不动」。
ORIGIN_24_SHA = "c7111ccbf648b95bcf159bddc2b35d6645f41e620857569a99069ebc6d6a5c45"
ALIAS_24_SHA = "aaa9ecf2b0ad41c375202dad03394dbb73abfa005664dd3945c667e617099cf8"
METRIC_SET_3_SHA = "d392ef92befbc49535ba0072b11437304beaaeb40aec0892c3339811b4b9e5f1"
FILE_SHA = {
    "SWITCH@ONEMODEL.json": "6a18d29e532783fc080584f4a87046cecfcba3500196c8fee04c0ff554ae024c",
    "dashboard/概览.json": "757dabf04f8b1671d0acce973875ac61a6263d151255945e64e1e5c1ad5a3c51",
    "dashboard/端口状态.json": "840f4c498c5dc20b0ad32caa45b76d15fed02f8729efe3801b955925d7a74a28",
}
CONFIG_HEAD_SHA = "0520818a961b53dbd72b05090eb6c0427dba97975e296a0efbd75474a73304f2"
PLUGIN_BASE_SHA = "5108ed3881cae19460bae696d4bc7e3012f0f9ef827ac1459f1950c2c3941e66"
PLUGIN_PROCESSORS_13_SHA = "6e49267f174488f258ee027a5de414be048f925ec2536030d68f5c808b8703c4"
README_HEAD_SHA = "1ac1ee2c7508385f23b3133cb27aac453b305acb276bc3fc2d18bd086901782d"
README_HEAD_SIZE = 17069
EXISTING_PROCESSORS = [
    "format_uptime", "format_fan_index", "format_power_index", "format_cpu_name", "format_memory_name",
    "format_temperature_name", "cal_memory_pct", "cal_device_ifhcinoctets_per_sec",
    "cal_device_ifhcoutoctets_per_sec", "cal_device_ifinerrors_per_sec", "cal_device_ifouterrors_per_sec",
    "cal_device_if_in_utilization", "cal_device_if_out_utilization",
]

# 1.2.0 在模板 walk 段新增的行（原文），剥离后应还原成 1.1.9 的模板。
ADDED_WALK_LINES = [
    "    - 1.3.6.1.2.1.2.2.1.13     # 接口入站丢包数 (ifInDiscards)",
    "    - 1.3.6.1.2.1.2.2.1.19     # 接口出站丢包数 (ifOutDiscards)",
    "    - 1.3.6.1.2.1.10.7.2.1.19  # 接口双工状态 (dot3StatsDuplexStatus)",
    "    - 1.3.6.1.2.1.17.2.4.0     # STP 拓扑变化次数 (stpTopChanges)",
    "    - 1.3.6.1.4.1.2011.5.25.31.1.1.3.1.8    # Huawei 端口接收光功率",
    "    - 1.3.6.1.4.1.2011.5.25.31.1.1.3.1.9    # Huawei 端口发送光功率",
    "    - 1.3.6.1.4.1.25506.2.70.1.1.1.9     # H3C 端口接收光功率",
    "    - 1.3.6.1.4.1.25506.2.70.1.1.1.12    # H3C 端口发送光功率",
    "    - 1.3.6.1.4.1.2011.10.2.70.1.1.1.9     # H3C 旧版本端口接收光功率",
    "    - 1.3.6.1.4.1.2011.10.2.70.1.1.1.12    # H3C 旧版本端口发送光功率",
]

# ---- 1.2.2 新增的过滤器（模板 filters 段，位于 VRP 块结束与接口名称过滤器之间）----
IFNAME_FILTER_LINE = '    - oid:  "1.3.6.1.2.1.31.1.1.1.1"'
# 温度值白名单：与 1.1.9 H3C 分支同一组，只保留 0~65534；65535 是「无温度传感器」的占位值
TEMP_ALLOW_VALUES = [
    "^[0-9]{1,4}$", "^[0-5][0-9]{4}$", "^6[0-4][0-9]{3}$", "^65[0-4][0-9]{2}$", "^655[0-2][0-9]$", "^6553[0-4]$",
]
# 1.2.2 新增温度过滤器的品牌及其温度值 OID（H3C 分支 1.1.9 就有，不在这里）
TEMP_FILTER_BRANDS = {
    "Cisco": "1.3.6.1.4.1.9.9.13.1.3.1.3",
    "VRP": "1.3.6.1.4.1.56813.5.25.31.1.1.1.1.11",
    "Huawei": "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.11",
    "Ruijie": "1.3.6.1.4.1.4881.1.1.10.2.1.1.44.1.5",
    "Digital China": "1.3.6.1.4.1.6339.100.1.11.9",
}
OPER_FILTER_OID = "1.3.6.1.2.1.2.2.1.8"           # ifOperStatus：只保留取值为 1（link up）的端口
DUPLEX_OID = "1.3.6.1.2.1.10.7.2.1.19"           # dot3StatsDuplexStatus：全品牌
# 端口运行状态过滤器的 targets：键为品牌（None = 全品牌共有的部分）
LINK_FILTER_TARGETS = {
    None: [DUPLEX_OID],
    "H3C": ["1.3.6.1.4.1.25506.2.70.1.1.1.9", "1.3.6.1.4.1.25506.2.70.1.1.1.12",
            "1.3.6.1.4.1.2011.10.2.70.1.1.1.9", "1.3.6.1.4.1.2011.10.2.70.1.1.1.12"],
    "Huawei": ["1.3.6.1.4.1.2011.5.25.31.1.1.3.1.8", "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.9"],
}


FIRST_ADDED_FILTER_LINE = "    # 1.2.2：其余品牌的温度值过滤器"   # 新增过滤器块的第一行（注释）


def strip_added_filters(lines):
    """切掉 1.2.2 新增的过滤器块（第一行注释到接口名称过滤器之前），返回 (剩余行, 新增行)。"""
    begin = [index for index, line in enumerate(lines) if line.startswith(FIRST_ADDED_FILTER_LINE)][0]
    if lines[begin - 1] != "    {{- end }}":          # 新增块紧跟在 1.1.9 最后一段品牌块的后面
        raise AssertionError("1.2.2 过滤器块不在预期的位置：上一行是 %r" % lines[begin - 1])
    end = [index for index, line in enumerate(lines) if line.startswith(IFNAME_FILTER_LINE)][0]   # 该行带行尾注释
    return lines[:begin] + lines[end:], lines[begin:end]


def assert_added_filters(test, added):
    """逐项核对 1.2.2 新增过滤器块的源码。"""
    text = "\n".join(added)
    for brand, oid in sorted(TEMP_FILTER_BRANDS.items()):
        marker = '    {{- if eq .brand "%s" }}' % brand if brand == "Cisco" else '    {{- else if eq .brand "%s" }}' % brand
        test.assertIn(marker, text, brand)
        test.assertEqual(text.count('- oid: "%s"' % oid), 1, brand)          # 过滤对象
        test.assertEqual(text.count('        - "%s"' % oid), 1, brand)      # 作用目标
    test.assertEqual(text.count('        - "%s"' % TEMP_ALLOW_VALUES[0]), len(TEMP_FILTER_BRANDS))
    test.assertEqual(text.count('        - "%s"' % TEMP_ALLOW_VALUES[-1]), len(TEMP_FILTER_BRANDS))
    # 白名单放行正常温度，不放行 65535
    for value in ("0", "35", "58", "65400"):
        test.assertTrue(any(re.match(rule, value) for rule in TEMP_ALLOW_VALUES), value)
    test.assertFalse([rule for rule in TEMP_ALLOW_VALUES if re.search(rule, "65535")], "65535 不能被任何一条放行")
    # 端口运行状态过滤器：只保留 link up（取值 1）
    test.assertEqual([line for line in added if line.startswith('    - oid:  "%s"' % OPER_FILTER_OID)],
                     ['    - oid:  "%s"           # 端口运行状态过滤器 (ifOperStatus)' % OPER_FILTER_OID])
    test.assertEqual(text.count('        - "^1$"'), 1)
    for brand, oids in LINK_FILTER_TARGETS.items():
        for oid in oids:
            test.assertEqual(text.count('        - "%s"' % oid), 1, oid)
    optical = set(LINK_FILTER_TARGETS["H3C"]) | set(LINK_FILTER_TARGETS["Huawei"])
    test.assertEqual(optical, {
        "1.3.6.1.4.1.25506.2.70.1.1.1.9", "1.3.6.1.4.1.25506.2.70.1.1.1.12",
        "1.3.6.1.4.1.2011.10.2.70.1.1.1.9", "1.3.6.1.4.1.2011.10.2.70.1.1.1.12",
        "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.8", "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.9"})
    # 端口运行状态过滤器里的光功率目标按品牌给（只有 H3C、Huawei 有光功率指标）
    oper_begin = [index for index, line in enumerate(added) if line.startswith('    - oid:  "%s"' % OPER_FILTER_OID)][0]
    oper_end = [index for index in range(oper_begin, len(added)) if added[index] == "      values:"][0]
    brand_lines = [line for line in added[oper_begin:oper_end] if "{{- if " in line or "{{- else if " in line]
    test.assertEqual(brand_lines, ['        {{- if eq .brand "H3C" }}', '        {{- else if eq .brand "Huawei" }}'])

# 新增原始指标：键 -> (维度标签, 单位；None 表示不写 unit)。维度标签按本套件的 metricbeat 写法放在 tagDefine。
NEW_ORIGIN = {
    "snmp.netware.device_ifindiscards": ([IF_LABEL], None),
    "snmp.netware.device_ifindiscards_per": ([IF_LABEL], "个/s"),
    "snmp.netware.device_ifoutdiscards": ([IF_LABEL], None),
    "snmp.netware.device_ifoutdiscards_per": ([IF_LABEL], "个/s"),
    "snmp.netware.device_ifduplexstatus": ([IF_LABEL], None),
    "snmp.netware.stp_topchanges": ([], None),
    "snmp.netware.device_ifrxpower": ([IF_LABEL], "dBm"),
    "snmp.netware.device_iftxpower": ([IF_LABEL], "dBm"),
    "snmp.netware.device_ifrxpower_legacy": ([IF_LABEL], "dBm"),
    "snmp.netware.device_iftxpower_legacy": ([IF_LABEL], "dBm"),
}

# 新增别名指标：名 -> (中文名, 指标集, 单位)
NEW_ALIAS = {
    "snmp_netware_device_ifindiscards": ("流入的丢弃报文数", "netware", ""),
    "snmp_netware_device_ifindiscards_per": ("每秒流入的丢弃报文数", "netware", "个/s"),
    "snmp_netware_device_ifoutdiscards": ("流出的丢弃报文数", "netware", ""),
    "snmp_netware_device_ifoutdiscards_per": ("每秒流出的丢弃报文数", "netware", "个/s"),
    "snmp_netware_device_ifduplexstatus": ("接口双工状态", "netware", ""),
    "snmp_netware_stp_topchanges": ("STP拓扑变化次数", "netware", ""),
    "snmp_netware_device_ifrxpower": ("接口接收光功率", "光模块指标", "dBm"),
    "snmp_netware_device_iftxpower": ("接口发送光功率", "光模块指标", "dBm"),
    "snmp_netware_device_ifrxpower_legacy": ("接口接收光功率（旧版OID）", "光模块指标", "dBm"),
    "snmp_netware_device_iftxpower_legacy": ("接口发送光功率（旧版OID）", "光模块指标", "dBm"),
}

# 新增指标在模板里的 OID 与品牌归属（None = 所有品牌）。OID 取自现网 Zabbix 模板。
TEMPLATE_METRICS = [
    ("device_ifindiscards", "1.3.6.1.2.1.2.2.1.13", None),
    ("device_ifoutdiscards", "1.3.6.1.2.1.2.2.1.19", None),
    ("device_ifduplexstatus", "1.3.6.1.2.1.10.7.2.1.19", None),
    ("stp_topchanges", "1.3.6.1.2.1.17.2.4.0", None),
    ("device_ifrxpower", "1.3.6.1.4.1.25506.2.70.1.1.1.9", "H3C"),
    ("device_iftxpower", "1.3.6.1.4.1.25506.2.70.1.1.1.12", "H3C"),
    ("device_ifrxpower_legacy", "1.3.6.1.4.1.2011.10.2.70.1.1.1.9", "H3C"),
    ("device_iftxpower_legacy", "1.3.6.1.4.1.2011.10.2.70.1.1.1.12", "H3C"),
    ("device_ifrxpower", "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.8", "Huawei"),
    ("device_iftxpower", "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.9", "Huawei"),
]
BRANDS = ["Cisco", "Huawei", "H3C", "VRP", "Gigamon", "Ruijie", "Digital China", "unknown"]

# 16 条常规阈值告警（条件关系「或」，不含端口 link 状态）：指标 | 类型 | 阈值 | alertCount | recoverCount | detectWindow | [(级别, 阈值)]
EXPECTED_ALERTS = [
    ("snmp_netware_cpu_utilization", "bigger_than", 90, 3, 1, 3, [("warning", 90)]),
    ("snmp_netware_memory_utilization", "bigger_than", 90, 3, 1, 3, [("warning", 90)]),
    ("snmp_netware_temperature_val", "bigger_than", 65, 3, 1, 3, [("warning", 65), ("critical", 75)]),
    ("snmp_netware_fan_status", "diff", [None, None], 1, 0, 1, [("warning", [None, None])]),
    ("snmp_netware_power_status", "diff", [None, None], 1, 0, 1, [("warning", [None, None])]),
    ("snmp_netware_uptime", "smaller_than", 600, 3, 1, 3, [("warning", 600)]),
    ("snmp_netware_device_if_in_utilization", "bigger_than", 90, 3, 1, 3, [("warning", 90)]),
    ("snmp_netware_device_if_out_utilization", "bigger_than", 90, 3, 1, 3, [("warning", 90)]),
    ("snmp_netware_device_ifinerrors_per", "bigger_than", 2, 3, 1, 3, [("warning", 2)]),
    ("snmp_netware_device_ifouterrors_per", "bigger_than", 2, 3, 1, 3, [("warning", 2)]),
    ("snmp_netware_device_ifspeed", "diff", [None, None], 1, 0, 1, [("warning", [None, None])]),
    ("snmp_netware_device_ifduplexstatus", "equal", 2, 1, 1, 1, [("warning", 2)]),
    ("snmp_netware_device_ifrxpower", "smaller_than", -15, 3, 1, 3, [("warning", -15)]),
    ("snmp_netware_device_iftxpower", "smaller_than", -15, 3, 1, 3, [("warning", -15)]),
    ("snmp_netware_device_ifrxpower_legacy", "smaller_than", -15, 3, 1, 3, [("warning", -15)]),
    ("snmp_netware_device_iftxpower_legacy", "smaller_than", -15, 3, 1, 3, [("warning", -15)]),
]


def build_dir():
    BUILD_TMP.mkdir(parents=True, exist_ok=True)
    return tempfile.mkdtemp(prefix="test-", dir=str(BUILD_TMP))


class ExistingDefinitionsUntouchedTests(unittest.TestCase):
    """hub 已有的不动：旧指标、旧处理器、模板旧行、模型文件、仪表盘、readme 旧内容。"""

    def test_existing_origin_alias_and_metric_sets_unchanged(self):
        origin, alias, sets = read_json("origin_metric.json"), read_json("alias_metric.json"), read_json("metric_set.json")
        self.assertEqual(sha256(canonical(origin[:24])), ORIGIN_24_SHA)
        self.assertEqual(sha256(canonical(alias[:24])), ALIAS_24_SHA)
        self.assertEqual(sha256(canonical(sets[:3])), METRIC_SET_3_SHA)
        self.assertEqual(len(origin), 34)
        self.assertEqual(len(alias), 34)

    def test_model_file_and_dashboards_unchanged(self):
        for relative, digest in FILE_SHA.items():
            self.assertEqual(sha256((KIT / relative).read_bytes()), digest, relative)

    def test_config_template_only_adds_lines(self):
        """模板只追加了行：剥掉 1.2.0 新增的 walk 行、末尾的新指标块，以及 1.2.2 新增的过滤器块后，
        应与 1.1.9 逐字节一致。"""
        lines = (KIT / "config.template.yaml").read_text(encoding="utf-8").split("\n")
        for added in ADDED_WALK_LINES:
            self.assertIn(added, lines)
        start = lines.index("    - name: device_ifindiscards")
        version_index = lines.index('  version: "{{.version}}"')
        block_end = max(index for index in range(version_index) if lines[index] == "    {{- end }}")
        kept = [line for line in lines[:start] if line not in ADDED_WALK_LINES] + lines[block_end + 1:]
        kept, added_filters = strip_added_filters(kept)
        self.assertEqual(sha256("\n".join(kept).encode("utf-8")), CONFIG_HEAD_SHA)
        assert_added_filters(self, added_filters)

    def test_template_text_contains_sentinel_and_link_filters(self):
        """1.2.2：模板源文件里有温度占位值过滤和端口运行状态过滤（逐行核对 OID 与取值）。"""
        lines = (KIT / "config.template.yaml").read_text(encoding="utf-8").split("\n")
        _, added = strip_added_filters(lines)
        assert_added_filters(self, added)

    def test_plugin_yaml_only_version_and_appended_processors_changed(self):
        plugin = yaml.safe_load((KIT / "plugin.yaml").read_text(encoding="utf-8"))
        self.assertEqual(plugin["name"], NAME)
        self.assertEqual(plugin["version"], VERSION)
        self.assertEqual(plugin["type"], "metricbeat")
        self.assertEqual(plugin["relateObjectId"], OBJECT_ID)
        processors = plugin.pop("processors")
        plugin.pop("version")
        self.assertEqual(sha256(canonical(plugin)), PLUGIN_BASE_SHA)
        self.assertEqual([item["name"] for item in processors[:13]], EXISTING_PROCESSORS)
        self.assertEqual(sha256(canonical(processors[:13])), PLUGIN_PROCESSORS_13_SHA)
        self.assertEqual(len(processors), 19)

    def test_readme_existing_content_is_untouched_prefix(self):
        data = (KIT / "readme").read_bytes()
        self.assertGreater(len(data), README_HEAD_SIZE, "readme 应追加 1.2.0 说明")
        self.assertEqual(sha256(data[:README_HEAD_SIZE]), README_HEAD_SHA)


class NewMetricsTests(unittest.TestCase):
    def test_new_origin_metrics(self):
        origin = {row["key"]: row for row in read_json("origin_metric.json")}
        for key, (labels, unit) in NEW_ORIGIN.items():
            row = origin[key]
            self.assertEqual(row["agentType"], "metricbeat", key)
            self.assertEqual(row["dataType"], "double", key)
            self.assertEqual(row["metricType"], "gauge", key)
            self.assertEqual(row["instanceId"], "", key)
            self.assertEqual([tag["name"] for tag in row["tagDefine"]], labels, key)
            self.assertEqual(row.get("labels", []), [], key)
            self.assertEqual(row.get("unit"), unit, key)

    def test_new_alias_metrics(self):
        alias = {row["name"]: row for row in read_json("alias_metric.json")}
        sets = {row["name"] for row in read_json("metric_set.json")}
        self.assertIn("光模块指标", sets)
        for name, (display, metric_set, unit) in NEW_ALIAS.items():
            row = alias[name]
            key = name.replace("snmp_netware_", "snmp.netware.", 1)
            self.assertEqual(row["originalMetrics"], [key], name)
            self.assertEqual(row["objectId"], OBJECT_ID, name)
            self.assertEqual(row["displayName"], display, name)
            self.assertEqual(row["metricSet"], [metric_set], name)
            self.assertEqual(row.get("unit"), unit, name)
            self.assertEqual(row["type"], "normal", name)
            self.assertEqual(row["dataType"], "double", name)
            self.assertTrue(row["description"], name)
            if key in NEW_ORIGIN and NEW_ORIGIN[key][0]:
                self.assertEqual(row["dims"], [{
                    "dimDisplayName": "", "dimName": "snmp_netware_device_ifname", "isArray": False, "originDimName": IF_LABEL,
                }], name)
            else:
                self.assertEqual(row["dims"], [], name)

    def test_template_declares_new_metrics_with_zabbix_oids(self):
        text = (KIT / "config.template.yaml").read_text(encoding="utf-8")
        lines = text.split("\n")
        # 指标块的头三行是 name / type / oid（顺序不限，标量照 uptime 把 oid 写在 type 前）；
        # 同名指标可在不同品牌分支出现多次（device_ifrxpower），只要有一处取到指定 OID 即可。
        blocks = {}
        for index, line in enumerate(lines):
            if line.startswith("    - name: "):
                blocks.setdefault(line, []).append([item.split("#")[0].strip() for item in lines[index:index + 3]])
        for metric, oid, _brand in TEMPLATE_METRICS:
            heads = blocks["    - name: %s" % metric]
            self.assertTrue(any("oid: %s" % oid in head for head in heads), "%s 应取 OID %s" % (metric, oid))
            for head in heads:
                self.assertIn("type: gauge", head, metric)
        for line in ADDED_WALK_LINES[:4]:
            self.assertIn(line, text)

    def test_processors_cover_rates_and_optical_conversion(self):
        processors = {item["name"]: item["action"] for item in yaml.safe_load((KIT / "plugin.yaml").read_text(encoding="utf-8"))["processors"]}
        for suffix, source in (("in", "device_ifindiscards"), ("out", "device_ifoutdiscards")):
            action = processors["cal_device_if%sdiscards_per_sec" % suffix]
            self.assertEqual(action["func"], "rate")
            self.assertEqual(action["param"]["metricName"], "snmp.netware." + source)
            self.assertEqual(action["param"]["targetField"], "snmp.netware.%s_per" % source)
            self.assertEqual(action["param"]["dims"], [IF_LABEL])
        for suffix in ("ifrxpower", "iftxpower", "ifrxpower_legacy", "iftxpower_legacy"):
            action = processors["cal_device_%s_dbm" % suffix]
            self.assertEqual(action["func"], "calculate")
            self.assertEqual(action["param"]["expression"], "[snmp.netware.device_%s] * 0.01" % suffix)
            self.assertEqual(action["param"]["targetField"], "snmp.netware.device_" + suffix)


class AlertRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.builder = load_module(BUILDER, "build_generic_switch_monitor_kit")
        cls.conditions = cls.builder.alert_conditions()

    def test_alert_conditions_match_agreed_thresholds(self):
        actual = [(
            item["metricName"], item["type"], item["threshold"], item["alertCount"], item["recoverCount"],
            item["detectWindow"], [(one["level"], one.get("threshold")) for one in item["comparators"]],
        ) for item in self.conditions]
        self.assertEqual(actual, EXPECTED_ALERTS)

    def test_levels_and_condition_structure(self):
        allowed = {"warning", "critical"}
        for item in self.conditions:
            self.assertEqual(item["mode"], "static", item["metricName"])
            self.assertEqual({one["level"] for one in item["comparators"]} <= allowed, True, item["metricName"])
            if item["type"] == "diff":
                # formats/alert-kit/alert-rule-template.yaml：数组阈值、comparators 无 type、1 点即报、不自动恢复
                self.assertEqual(item["threshold"], [None, None], item["metricName"])
                self.assertEqual(item["alertDims"], [], item["metricName"])
                for one in item["comparators"]:
                    self.assertNotIn("type", one, item["metricName"])
                    self.assertEqual(one["threshold"], [None, None], item["metricName"])
                    self.assertEqual(one["displayThreshold"], [None, None], item["metricName"])
                    self.assertEqual(one["params"], [{"key": "offset", "value": 0}, {"key": "window", "value": 8}], item["metricName"])
                    self.assertEqual(one["tolerance"], 0, item["metricName"])
            else:
                self.assertNotIn("alertDims", item, item["metricName"])
                if item["type"] == "equal":
                    # 状态判定类（半双工）：单点即报，恢复正常自动恢复
                    self.assertEqual((item["alertCount"], item["recoverCount"], item["detectWindow"]), (1, 1, 1), item["metricName"])
                else:
                    # 阈值类：连续 3 点命中，回落 1 点自动恢复
                    self.assertEqual((item["alertCount"], item["recoverCount"], item["detectWindow"]), (3, 1, 3), item["metricName"])
                for one in item["comparators"]:
                    self.assertEqual(one["type"], item["type"], item["metricName"])
                    self.assertEqual(one["displayThreshold"], one["threshold"], item["metricName"])
                    self.assertEqual(one["tolerance"], 0, item["metricName"])
                self.assertEqual(item["threshold"], min(one["threshold"] for one in item["comparators"]), item["metricName"])

    def test_regular_rule_has_no_port_status_condition(self):
        """常规阈值这组条件（关系「或」）里没有端口 link 状态，它走「且」条件组（2026-12-16 用户要求）。

        沿革：1.2.0「等于 2」会让一直 down 的空端口持续告警；1.2.1 改成 diff（任意变化即报），端口恢复 up 时也会报。
        """
        self.assertFalse([one for one in self.conditions if "operstatus" in one["metricName"]])
        self.assertEqual(len(self.conditions), 16)

    def test_every_alert_metric_is_a_defined_alias(self):
        names = {row["name"] for row in read_json("alias_metric.json")}
        self.assertEqual([item["metricName"] for item in self.conditions], [expected[0] for expected in EXPECTED_ALERTS])
        for item in self.conditions:
            self.assertIn(item["metricName"], names, item["metricName"])
            self.assertNotIn(".", item["metricName"], "告警引用的必须是下划线别名指标名")

    def test_xlsx_conditions_match_builder_and_reference_defined_aliases(self):
        """xlsx 是唯一的告警交付格式：第 3 行 R3 的条件列表必须与 alert_conditions() 逐项一致，
        每个条件的 metricName 必须是已定义的别名指标名；没被改写的单元格与底版一致。"""
        temporary = build_dir()
        try:
            xlsx_name = "通用交换机监控_告警规则模板_%s.xlsx" % VERSION
            target = self.builder.build_xlsx(Path(temporary) / xlsx_name)
            sheet = load_workbook(target).active
            base = load_workbook(BASE_XLSX).active
            self.assertEqual(sheet.max_row, 4, "告警模板应是两行表头 + 两组条件策略")
            self.assertEqual(sheet.title, base.title)
            conditions = json.loads(sheet["R3"].value)
            self.assertEqual(conditions, self.conditions)
            self.assertEqual(len(conditions), 16)
            alias_names = {row["name"] for row in read_json("alias_metric.json")}
            for item in conditions:
                self.assertIn(item["metricName"], alias_names, item["metricName"])
            cells = self.builder.xlsx_cells()
            for cell, value in cells.items():
                self.assertEqual(sheet[cell].value, value, cell)
            # 没被脚本改写的单元格必须与已验证的底版逐格一致（优先级、命中个数、间隔、复合条件关系等）
            for row in base.iter_rows(min_row=1, max_row=3):
                for cell in row:
                    if cell.coordinate not in cells:
                        self.assertEqual(sheet[cell.coordinate].value, cell.value, cell.coordinate)
            self.assertEqual(sheet["D3"].value, base["D3"].value)
            self.assertEqual(sheet["B3"].value, OBJECT_ID)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    def test_check_mode_detects_drift_and_missing_xlsx(self):
        temporary = build_dir()
        try:
            out_dir = Path(temporary)
            xlsx_name = self.builder.product_names(VERSION)[1]
            self.assertEqual(len(self.builder.check_products(out_dir, VERSION)), 1, "xlsx 不存在时应报缺失")
            target = self.builder.build_xlsx(out_dir / xlsx_name)
            self.assertEqual(self.builder.check_products(out_dir, VERSION), [])
            for cell in ("R3", "N4", "J4", "A4"):
                workbook = load_workbook(out_dir / xlsx_name)
                workbook.active[cell] = "[]"
                workbook.save(out_dir / xlsx_name)
                problems = self.builder.check_products(out_dir, VERSION)
                self.assertEqual(len(problems), 1, (cell, problems))
                self.assertIn(cell, problems[0])
                # 改回去，下一轮只留一处不一致
                self.builder.build_xlsx(out_dir / xlsx_name)
            # 少了第 4 行（端口状态这组条件被吞掉）也要能查出来
            workbook = load_workbook(out_dir / xlsx_name)
            workbook.active.delete_rows(4)
            workbook.save(out_dir / xlsx_name)
            problems = self.builder.check_products(out_dir, VERSION)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("应有 4 行", problems[0])
        finally:
            shutil.rmtree(temporary, ignore_errors=True)


class StatusStrategyTests(unittest.TestCase):
    """端口状态这组条件（1.2.4）：条件关系为「且」——状态码指标发生变化（突增突降）且 实际状态指标（文本）不等于 up。"""

    @classmethod
    def setUpClass(cls):
        cls.builder = load_module(BUILDER, "build_generic_switch_monitor_kit_status")
        cls.strategy = cls.builder.port_status_strategy()
        cls.code = "snmp_netware_device_ifoperstatus"
        cls.state = "snmp_netware_device_ifoperstate"

    def test_strategy_is_and_of_change_and_not_normal_on_two_metrics(self):
        strategy = self.strategy
        self.assertEqual((strategy["conditionsOperator"], strategy["conditionType"], strategy["objectId"]), ("and", "metricThreshold", OBJECT_ID))
        self.assertEqual((strategy["alertCount"], strategy["detectWindow"], strategy["recoverCount"]), (1, 1, 0))   # 1 点即报、不自动恢复
        # 主指标是两个：状态码 + 实际状态，只列指标不带比较器
        main = strategy["multiConditions"]
        self.assertEqual([row["metricName"] for row in main], [self.code, self.state])
        for row in main:
            self.assertEqual((row["alertDims"], row["mode"]), ([], "static"))
            self.assertNotIn("comparators", row)
        alias = [row for row in read_json("alias_metric.json") if row["name"] == self.code][0]
        self.assertEqual((main[0]["metricDisplayName"], main[0]["dims"]), (alias["displayName"], alias["dims"]))
        # AND 条件：状态码指标突增突降，实际状态指标不等于 up——两个不同的指标各一个条件。
        # 平台「且」条件组对同一个指标只保留一个条件（2026-12-16 用户实证），不能写成状态码上「变化 且 不等于 1」。
        self.assertEqual([group["level"] for group in strategy["andConditions"]], ["warning"])
        metrics = strategy["andConditions"][0]["metrics"]
        self.assertEqual([(one["name"], one["comparator"], one["threshold"]) for one in metrics],
                         [(self.code, "diff", [None, None]), (self.state, "unequal", "up")])
        self.assertEqual([(one["displayThreshold"], one["displayUnit"], one["mode"], one["tolerance"]) for one in metrics],
                         [([None, None], "", "static", 0), ("up", "", "static", 0)])
        self.assertEqual(len(set(one["name"] for one in metrics)), len(metrics))
        for key in ("effectiveTime", "alertInterval", "eventFilterQuery", "upgradeCondition"):
            self.assertIn(key, strategy)
        self.assertEqual(strategy["upgradeCondition"], {"enable": False})

    def test_state_metric_comes_from_python_switch_kit(self):
        """「端口link实际状态」由 Python 实现的「交换机监控」套件定义并输出；本套件（metricbeat 型）没有这个指标。
        两个指标同名同定义（同模型），维度相同——模板里这组条件对两个套件都引用得到。"""
        python_kit = KIT.parent / "switch-monitoring" / "alias_metric.json"
        state = [row for row in json.loads(python_kit.read_text(encoding="utf-8")) if row["name"] == self.state]
        self.assertEqual(len(state), 1, "Python 版交换机监控必须定义端口link实际状态指标")
        state = state[0]
        code = [row for row in read_json("alias_metric.json") if row["name"] == self.code][0]
        self.assertEqual(state["dataType"], "string")
        self.assertEqual((state["objectId"], state["dims"]), (code["objectId"], code["dims"]))
        self.assertEqual(state["displayName"], self.builder.PORT_STATE_DISPLAY)
        self.assertNotIn(self.state, set(row["name"] for row in read_json("alias_metric.json")))   # 本套件没有
        # 所以模板的规则描述里必须写明：这组条件需要 Python 版套件输出指标
        self.assertIn(u"交换机监控", self.builder.TARGET_DESCRIPTION)

    def test_xlsx_has_two_rows_for_one_rule(self):
        """模板第 3 行常规阈值、第 4 行端口状态：条件关系 and，R4 是主指标，N4 是 AND 条件，规则信息各列与第 3 行相同。"""
        temporary = build_dir()
        try:
            self.assertEqual(self.builder.product_names(VERSION)[1], "通用交换机监控_告警规则模板_%s.xlsx" % VERSION)
            target = self.builder.build_xlsx(Path(temporary) / "template.xlsx")
            sheet, base = load_workbook(target).active, load_workbook(self.builder.BASE_XLSX).active
            self.assertEqual((sheet.max_row, sheet.title), (4, base.title))
            self.assertEqual(sheet["J4"].value, "and")
            self.assertEqual(json.loads(sheet["R4"].value), self.strategy["multiConditions"])
            self.assertEqual(json.loads(sheet["N4"].value), self.strategy["andConditions"])
            self.assertEqual((sheet["F4"].value, sheet["K4"].value, sheet["U4"].value), (1, 1, 0))
            self.assertEqual(sheet["E4"].value, "{objectName}端口状态告警策略")
            self.assertIn(u"不等于 up", sheet["M4"].value)
            self.assertIn(u"不自动恢复", sheet["M4"].value)
            # 条件策略组（E~U）之外，第 4 行与第 3 行逐格相同：同一条规则的模板名称、规则名称格式、目标策略、通知策略
            for column in range(1, sheet.max_column + 1):
                letter = get_column_letter(column)
                if letter not in set(self.builder.alert_status_and.STRATEGY_COLUMNS):
                    self.assertEqual(sheet[letter + "4"].value, sheet[letter + "3"].value, letter)
            self.assertNotEqual(sheet["E4"].value, sheet["E3"].value)             # 条件策略名称格式不同（策略名不能重复）
            # 第 3 行与底版：只有 xlsx_cells() 写过的单元格变了
            cells = self.builder.xlsx_cells()
            changed = sorted(cell.coordinate for row in base.iter_rows() for cell in row
                             if sheet[cell.coordinate].value != cell.value)
            self.assertEqual(changed, sorted(cells))
            # 每次构建字节一致
            again = self.builder.build_xlsx(Path(temporary) / "again.xlsx")
            self.assertEqual(sha256(target.read_bytes()), sha256(again.read_bytes()))
        finally:
            shutil.rmtree(temporary, ignore_errors=True)


class PackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.builder = load_module(BUILDER, "build_generic_switch_monitor_kit")
        cls.validator = load_module(VALIDATOR, "validate_monitor_kit_test")

    def setUp(self):
        self.temporary = build_dir()

    def tearDown(self):
        shutil.rmtree(self.temporary, ignore_errors=True)

    def test_zip_structure_content_and_reproducibility(self):
        zip_name = self.builder.product_names(VERSION)[0]
        first = self.builder.build_zip(Path(self.temporary) / "a" / zip_name)
        second = self.builder.build_zip(Path(self.temporary) / "b" / zip_name)
        self.assertEqual(sha256(first.read_bytes()), sha256(second.read_bytes()), "同输入重打的 ZIP 应逐字节一致")
        with zipfile.ZipFile(first) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            root = NAME + "/"
            self.assertEqual(names[:2], [root, root + "dashboard/"])
            self.assertEqual(names[2], root + "SWITCH@ONEMODEL.json", "目录条目必须排在文件之前")
            self.assertEqual(names, list(self.builder.ZIP_DIRECTORIES) + [root + item for item in self.builder.ZIP_FILES])
            self.assertFalse(any("alertRule" in name for name in names), "包内不带告警文件，xlsx 是唯一告警交付格式")
            self.assertFalse((KIT / "alertRule").exists(), "开发目录不留 alertRule 目录")
            for entry in entries:
                mode = stat.S_IMODE(entry.external_attr >> 16)
                self.assertEqual(entry.date_time, (1980, 1, 1, 0, 0, 0), entry.filename)
                self.assertTrue(entry.filename.startswith(root), entry.filename)
                self.assertNotIn("__pycache__", entry.filename)
                self.assertNotIn(".pyc", entry.filename)
                if entry.filename.endswith("/"):
                    self.assertEqual(mode, 0o755, entry.filename)
                else:
                    self.assertEqual(mode, 0o664, entry.filename)
                    self.assertEqual(archive.read(entry), (KIT / entry.filename[len(root):]).read_bytes(), entry.filename)
            self.assertEqual(len(names), len(self.builder.ZIP_DIRECTORIES) + len(self.builder.ZIP_FILES))

    def test_validator_passes_for_directory_and_zip(self):
        self.assertIn("version=%s" % VERSION, self.validator.validate_dir(KIT))
        zip_name = self.builder.product_names(VERSION)[0]
        target = self.builder.build_zip(Path(self.temporary) / zip_name)
        self.assertIn("目录校验通过", self.validator.validate_zip(target))

    def test_builder_cli_writes_products_and_check_passes(self):
        out_dir = Path(self.temporary)
        built = subprocess.run([sys.executable, str(BUILDER), "--out", str(out_dir)], capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        zip_name, xlsx_name = self.builder.product_names(VERSION)
        for name in (zip_name, xlsx_name, zip_name + ".sha256", xlsx_name + ".sha256"):
            self.assertTrue((out_dir / name).exists(), name)
            self.assertNotIn("__pycache__", name)
        digest = sha256((out_dir / zip_name).read_bytes())
        self.assertEqual((out_dir / (zip_name + ".sha256")).read_text(encoding="utf-8").split()[0], digest)
        # 跑完构建脚本后，开发目录和 ZIP 里都不能出现告警文件（xlsx 是唯一告警交付格式）
        self.assertFalse((KIT / "alertRule").exists())
        with zipfile.ZipFile(out_dir / zip_name) as archive:
            self.assertFalse(any("alertRule" in name for name in archive.namelist()))
        self.assertFalse(any("alertRule" in line for line in built.stdout.splitlines()), built.stdout)
        checked = subprocess.run([sys.executable, str(BUILDER), "--out", str(out_dir), "--check"], capture_output=True, text=True)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("核对通过", checked.stdout)
        helped = subprocess.run([sys.executable, str(BUILDER), "-h"], capture_output=True, text=True)
        self.assertEqual(helped.returncode, 0)
        for word in ("--out", "--skip-zip", "--check", "--version", "退出码", "示例"):
            self.assertIn(word, helped.stdout, word)


class RenderedTemplateTests(unittest.TestCase):
    """Go text/template 渲染结果用 PyYAML 复核；go 不在环境里时跳过（Go 自身的断言见同目录 Go 测试）。"""

    def test_rendered_configs_are_valid_yaml_per_brand(self):
        go = shutil.which("go") or str(Path.home() / ".local/go-parent/go/bin/go")
        if not Path(go).exists():
            self.skipTest("找不到 go 解释器，跳过模板渲染复核")
        temporary = build_dir()
        caches = {name: REPO_ROOT / "tmp" / name for name in ("gopath", "go-mod", "go-build", "go-telemetry")}
        for path in caches.values():
            path.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.update({
            "PATH": str(Path(go).parent) + os.pathsep + env.get("PATH", ""),
            "GOPATH": str(caches["gopath"]), "GOMODCACHE": str(caches["go-mod"]), "GOCACHE": str(caches["go-build"]),
            "GOTELEMETRYDIR": str(caches["go-telemetry"]), "GOENV": "off", "GOTOOLCHAIN": "local",
            "GOPROXY": "https://goproxy.cn,direct", "GENERIC_SWITCH_RENDER_DIR": temporary,
        })
        try:
            result = subprocess.run([go, "test", "generic_switch_template_test.go"], cwd=str(TESTS_DIR), env=env,
                                    capture_output=True, text=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for brand in BRANDS:
                with open(os.path.join(temporary, brand + ".yaml"), encoding="utf-8") as handle:
                    config = yaml.safe_load(handle)
                self.assertIsInstance(config, list, brand)
                self.assertEqual(len(config), 1, brand)
                module = config[0]
                self.assertEqual(module["module"], "snmp", brand)
                self.assertIn('hosts', module, brand)
                self.assertIn('auth', module, brand)
                # 同名指标在不同品牌取不同 OID（如 device_ifrxpower），按 (指标名, OID) 成对判断
                declared = {(item["name"], item["oid"]) for item in module["metrics"]}
                for metric, oid, owner in TEMPLATE_METRICS:
                    expected = owner is None or owner == brand
                    self.assertEqual((metric, oid) in declared, expected, "%s/%s/%s" % (brand, metric, oid))
                optical_names = [name for (name, _oid) in declared if name.startswith("device_if") and "power" in name]
                self.assertEqual(len(optical_names), {"H3C": 4, "Huawei": 2}.get(brand, 0), brand)
                for oid in ("1.3.6.1.2.1.2.2.1.13", "1.3.6.1.2.1.2.2.1.19", "1.3.6.1.2.1.10.7.2.1.19", "1.3.6.1.2.1.17.2.4.0"):
                    self.assertIn(oid, module["walk"], "%s walk 应含 %s" % (brand, oid))
                optical_walk = [item for item in module["walk"] if item.startswith("1.3.6.1.4.1.") and ("2.70.1.1.1." in item or "1.1.3.1." in item)]
                self.assertEqual(len(optical_walk), {"H3C": 4, "Huawei": 2}.get(brand, 0), brand)
                # 1.2.2：温度值过滤器——排除「无温度传感器」占位值 65535（H3C 分支 1.1.9 就有，保持不变）
                filters_by_oid = dict((item["oid"], item) for item in module.get("filters") or [])
                temp_oid = TEMP_FILTER_BRANDS.get(brand)
                if temp_oid:
                    self.assertIn(temp_oid, filters_by_oid, brand)
                    self.assertEqual(filters_by_oid[temp_oid]["targets"], [temp_oid], brand)
                    self.assertEqual(filters_by_oid[temp_oid]["values"], TEMP_ALLOW_VALUES, brand)
                    self.assertTrue(all(not re.match(rule, "65535") for rule in filters_by_oid[temp_oid]["values"]), brand)
                # 1.2.2：端口运行状态过滤器——双工与光功率只保留 link up（取值 1）的端口
                oper = filters_by_oid[OPER_FILTER_OID]
                self.assertEqual(oper["values"], ["^1$"], brand)
                self.assertEqual(oper["targets"], LINK_FILTER_TARGETS[None] + LINK_FILTER_TARGETS.get(brand, []), brand)
                # ifName 过滤器（1.1.9 就有）保持在最后，取值来自 interface_names
                self.assertEqual(module["filters"][-1]["oid"], "1.3.6.1.2.1.31.1.1.1.1", brand)
                self.assertEqual(module["filters"][-1]["values"], ["^Ethernet1$", "^Ethernet2$"], brand)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
