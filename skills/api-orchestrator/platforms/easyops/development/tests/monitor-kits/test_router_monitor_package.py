# -*- coding: utf-8 -*-
"""路由器监控 1.4.3 回归（定义、告警、模板与打包）：已有内容与 1.3.3 基线逐项一致，
新增 16 个数值指标 / 12 条告警符合 SPEC，端口实际状态是文本指标（dataType=string），xlsx 与 JSON 同源，
构建幂等，ZIP 结构合规。

告警从 1.4.3 起是两条规则：常规阈值（条件关系「或」，17 条，不含端口运行状态）和端口状态（条件关系「且」：
端口运行状态码发生变化 且 不等于 1），各自有包内 JSON 与告警模板 xlsx。

全部离线；1.3.3 基线快照在 fixtures/router（取自 hub 的路由器监控套件_v1.3.4.zip）。
运行:
  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \\
      -s skills/api-orchestrator/platforms/easyops/development/tests/monitor-kits -p 'test_router_monitor_*.py'
"""
import importlib.util
import json
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from importlib.machinery import SourceFileLoader
from pathlib import Path

import yaml
from openpyxl import load_workbook

BASE = Path(__file__).resolve().parents[2]          # .../platforms/easyops/development
REPO_ROOT = BASE.parents[4]
KIT = BASE / "monitor-kits/router-monitoring"
FIXTURES = BASE / "tests/monitor-kits/fixtures/router"
BUILD = BASE / "scripts/build_router_monitor_kit.py"
VALIDATOR = BASE / "scripts/validate_monitor_kit.py"
VERSION = "1.4.3"
KIT_NAME = "路由器监控"
ALERT_JSON = KIT / "alertRule" / (KIT_NAME + ".json")
PORT_STATUS_JSON = KIT / "alertRule" / (KIT_NAME + "_端口状态.json")
PORT_STATUS_METRIC = "m_port_oper_status"
XLSX_BASE = KIT / "alertRule" / (KIT_NAME + "_告警规则模板.base.xlsx")
XLSX_OUT = KIT / ("%s_告警规则模板_%s.xlsx" % (KIT_NAME, VERSION))
NEW_KEYS = ["ping_available", "ping_packet_loss_pct", "ping_rtt_avg_ms", "snmp_available", "m_uptime", "m_stp_topchanges",
            "m_port_speed_mbps", "m_port_duplex_status", "m_port_in_utilization", "m_port_out_utilization",
            "m_port_in_errors_rate", "m_port_out_errors_rate", "m_port_in_discards_rate", "m_port_out_discards_rate",
            "m_port_rx_power", "m_port_tx_power", "m_port_oper_state"]      # 前 16 个对齐 Zabbix；最后 1 个是文本指标（1.4.2）
STRING_KEYS = ["m_port_oper_state"]
# (指标, 类型, 阈值, 级别, alertCount, detectWindow, recoverCount)
NEW_ALERTS = [
    ("ping_available", "equal", 0, "critical", 3, 3, 0),
    ("ping_packet_loss_pct", "bigger_than", 20, "warning", 3, 3, 1),
    ("ping_rtt_avg_ms", "bigger_than", 500, "warning", 3, 3, 1),
    ("snmp_available", "equal", 0, "warning", 3, 3, 1),
    ("m_uptime", "smaller_than", 600, "warning", 3, 3, 1),
    ("m_port_in_utilization", "bigger_than", 90, "warning", 3, 3, 1),
    ("m_port_out_utilization", "bigger_than", 90, "warning", 3, 3, 1),
    ("m_port_in_errors_rate", "bigger_than", 2, "warning", 3, 3, 1),
    ("m_port_out_errors_rate", "bigger_than", 2, "warning", 3, 3, 1),
    ("m_port_duplex_status", "equal", 2, "warning", 1, 1, 1),
    ("m_port_rx_power", "smaller_than", -15, "warning", 3, 3, 1),
    ("m_port_tx_power", "smaller_than", -15, "warning", 3, 3, 1),
]


def load_module(name, path):
    sys.dont_write_bytecode = True
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def baseline(name):
    return load_json(FIXTURES / name)


def conditions(data):
    return data["alertConditionStrategy"][0]["multiConditions"]


def validate(target):
    result = subprocess.run([sys.executable, str(VALIDATOR), str(target)], capture_output=True, text=True)
    return result.returncode, (result.stdout + result.stderr).strip()


class TempKitMixin(object):
    """在仓库 tmp 下复制一份套件目录，构建脚本的路径常量指到这份副本上。"""

    def setUp(self):
        root = REPO_ROOT / "tmp"
        root.mkdir(exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="router-pkg-", dir=str(root)))
        self.kit = self.tmp / "router-monitoring"
        shutil.copytree(str(KIT), str(self.kit), ignore=shutil.ignore_patterns("__pycache__"))
        self.build = load_module("build_router_monitor_kit_pkg", BUILD)
        self.build.KIT = self.kit
        self.build.ALERT_JSON = self.kit / "alertRule" / (KIT_NAME + ".json")
        self.build.XLSX_BASE = self.kit / "alertRule" / (KIT_NAME + "_告警规则模板.base.xlsx")
        self.build.XLSX_OUT = self.kit / ("%s_告警规则模板_%s.xlsx" % (KIT_NAME, VERSION))
        self.build.PORT_STATUS_JSON = self.kit / "alertRule" / (KIT_NAME + "_端口状态.json")
        self.build.PORT_XLSX_OUT = self.kit / ("%s_端口状态告警模板_%s.xlsx" % (KIT_NAME, VERSION))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ===========================================================================
# 套件目录与校验
# ===========================================================================
class RouterPackageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.origin = load_json(KIT / "origin_metric.json")
        cls.alias = load_json(KIT / "alias_metric.json")
        cls.alert = load_json(ALERT_JSON)
        cls.port_rule = load_json(PORT_STATUS_JSON)
        cls.plugin = yaml.safe_load((KIT / "plugin.yaml").read_text(encoding="utf-8"))

    def test_orig_and_runtime_are_identical(self):
        self.assertEqual((KIT / "src/路由器监控.py").read_bytes(), (KIT / "src/路由器监控.orig").read_bytes())
        self.assertIn('VERSION = "%s"' % VERSION, (KIT / "src/路由器监控.orig").read_text(encoding="utf-8"))

    def test_validator_passes_on_kit_dir(self):
        code, text = validate(KIT)
        self.assertEqual(code, 0, text)
        self.assertIn("version=%s" % VERSION, text)

    def test_kit_dir_has_no_cache_or_stray_files(self):
        names = sorted(str(path.relative_to(KIT)) for path in KIT.rglob("*") if path.is_file())
        self.assertFalse([name for name in names if "__pycache__" in name or name.endswith(".pyc")], names)
        for name in ("plugin.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json", "readme", "resource_discovery_define.json",
                     "ROUTER@ONEMODEL.json", "alertRule/路由器监控.json", "alertRule/路由器监控_端口状态.json",
                     "dashboard/概览.json", "dashboard/端口状态.json",
                     "src/路由器监控.py", "src/路由器监控.orig", "alertRule/路由器监控_告警规则模板.base.xlsx",
                     "路由器监控_告警规则模板_%s.xlsx" % VERSION, "路由器监控_端口状态告警模板_%s.xlsx" % VERSION):
            self.assertIn(name, names)

    def test_existing_origin_metrics_unchanged(self):
        old = baseline("baseline_metrics_v1.3.3.json")["origin"]
        self.assertEqual(len(old), 16)
        head = self.origin[:16]
        self.assertEqual([row["key"] for row in head], [row["key"] for row in old])
        for now, before in zip(head, old):
            self.assertEqual(now.get("agentType"), before["agentType"], before["key"])
            self.assertEqual([tag["name"] for tag in now["tagDefine"]], before["tagDefine"], before["key"])
            self.assertEqual(now.get("unit"), before["unit"], before["key"])
            self.assertEqual(now["labels"], before["tagDefine"], before["key"])     # labels 与 tagDefine 一致（已验证套件的写法）

    def test_existing_alias_metrics_unchanged(self):
        old = baseline("baseline_metrics_v1.3.3.json")["alias"]
        head = self.alias[:16]
        self.assertEqual([row["name"] for row in head], [row["name"] for row in old])
        for now, before in zip(head, old):
            for field in ("displayName", "unit", "objectId", "metricSet", "originalMetrics", "description"):
                self.assertEqual(now.get(field), before.get(field), (before["name"], field))
            self.assertEqual([[d["dimName"], d["originDimName"]] for d in now["dims"]], before["dims"], before["name"])
        self.assertEqual([row["name"] for row in load_json(KIT / "metric_set.json")][:2],
                         [row["name"] for row in baseline("baseline_metrics_v1.3.3.json")["metric_sets"]])

    def test_new_origin_metrics(self):
        self.assertEqual([row["key"] for row in self.origin[16:]], NEW_KEYS)
        self.assertEqual(len(self.origin), 33)
        units = dict((row["key"], row.get("unit", "")) for row in self.origin[16:])
        self.assertEqual(units, {"ping_available": "", "ping_packet_loss_pct": "percent", "ping_rtt_avg_ms": "ms", "snmp_available": "",
                                 "m_uptime": "s", "m_stp_topchanges": "次", "m_port_speed_mbps": "Mbps", "m_port_duplex_status": "",
                                 "m_port_in_utilization": "%", "m_port_out_utilization": "%", "m_port_in_errors_rate": "个/s",
                                 "m_port_out_errors_rate": "个/s", "m_port_in_discards_rate": "个/s", "m_port_out_discards_rate": "个/s",
                                 "m_port_rx_power": "dBm", "m_port_tx_power": "dBm", "m_port_oper_state": ""})
        for row in self.origin[16:]:
            self.assertEqual(row["agentType"], "easyops")
            # 文本指标（端口实际状态）的 dataType 是 string，其余都是 double；metricType 两者一致
            self.assertEqual((row["dataType"], row["metricType"]), ("string" if row["key"] in STRING_KEYS else "double", "gauge"), row["key"])
            self.assertEqual(row["labels"], [tag["name"] for tag in row["tagDefine"]])
            self.assertEqual(row["labels"], ["ip"] if row["key"] in NEW_KEYS[:6] else ["ip", "port_name"])
        for name in ("snmp.netware.uptime", "snmp.netware.stp_topchanges"):
            self.assertNotIn(name, [row["key"] for row in self.origin])              # 不与通用交换机套件的同名指标撞维度

    def test_oper_state_is_a_text_metric(self):
        """1.4.2：端口运行状态码与实际状态分别采集为两个指标，定义同端口、同维度，只有实际状态是文本。"""
        origin = dict((row["key"], row) for row in self.origin)
        alias = dict((row["name"], row) for row in self.alias)
        code, state = origin["m_port_oper_status"], origin["m_port_oper_state"]
        self.assertEqual((code["dataType"], state["dataType"]), ("double", "string"))
        self.assertEqual(state["labels"], code["labels"])
        self.assertEqual(state["tagDefine"], code["tagDefine"])
        self.assertEqual(state["metricType"], code["metricType"])
        self.assertEqual(state.get("unit", ""), "")
        row = alias["m_port_oper_state"]
        self.assertEqual(row["originalMetrics"], ["m_port_oper_state"])
        self.assertEqual(row["dataType"], "string")
        self.assertEqual(row["type"], "normal")
        self.assertEqual(row["displayName"], "端口实际状态")
        self.assertEqual(row["objectId"], alias["m_port_oper_status"]["objectId"])
        self.assertEqual(row["metricSet"], alias["m_port_oper_status"]["metricSet"])
        self.assertEqual([(d["dimName"], d["originDimName"], d["dimDisplayName"]) for d in row["dims"]],
                         [(d["dimName"], d["originDimName"], d["dimDisplayName"]) for d in alias["m_port_oper_status"]["dims"]])
        for word in ("up", "down", "testing", "unknown", "dormant", "notPresent", "lowerLayerDown", "other("):
            self.assertIn(word, row["description"], word)
        # 显示名在套件内、同模型内唯一（激活时按 objectId + displayName 建唯一索引）
        display_names = [item["displayName"] for item in self.alias]
        self.assertEqual(len(display_names), len(set(display_names)))
        # 文本指标没有告警条件：状态告警继续用状态码 m_port_oper_status
        self.assertFalse(set(STRING_KEYS) & set(condition["metricName"] for condition in conditions(load_json(ALERT_JSON))))

    def test_new_alias_metrics(self):
        new = self.alias[16:]
        self.assertEqual([row["name"] for row in new], NEW_KEYS)                    # 原始指标键就是别名指标名
        by_name = dict((row["name"], row) for row in new)
        for key in NEW_KEYS:
            row = by_name[key]
            self.assertEqual(row["objectId"], "ROUTER@ONEMODEL")
            self.assertEqual(row["originalMetrics"], [key])
            self.assertEqual(row["type"], "normal")
            self.assertTrue(row["displayName"] and row["description"], key)
            self.assertEqual([d["originDimName"] for d in row["dims"]], ["ip"] if key in NEW_KEYS[:6] else ["ip", "port_name"])
        # Ping 三项与光纤交换机套件、主机Ping监控的同名别名保持一致
        self.assertEqual([(by_name[k]["displayName"], by_name[k]["unit"]) for k in ("ping_available", "ping_packet_loss_pct", "ping_rtt_avg_ms")],
                         [("Ping可达", ""), ("Ping丢包率", "percent"), ("平均往返时延", "ms")])
        ping_kit = load_json(BASE / "monitor-kits/ping-monitoring/origin_metric.json")   # 主机Ping监控的原始指标定义（已验证导入）
        for row in ping_kit:
            if row["key"] in ("ping_available", "ping_packet_loss_pct", "ping_rtt_avg_ms"):
                self.assertEqual(by_name[row["key"]]["unit"], row.get("unit") or "", row["key"])
        self.assertEqual(by_name["m_uptime"]["displayName"], "运行时长")
        self.assertEqual(by_name["m_stp_topchanges"]["displayName"], "STP拓扑变化次数")
        names = [row["name"] for row in load_json(KIT / "metric_set.json")]
        self.assertEqual(names, ["netware", "端口指标", "可达性指标", "系统状态指标"])
        self.assertEqual(sorted(set(s for row in new for s in row["metricSet"])), sorted(set(names[1:])))
        for row in new:
            self.assertEqual(len(row["metricSet"]), 1)
            expected = "端口指标" if row["name"].startswith("m_port_") else ("可达性指标" if row["name"] in NEW_KEYS[:4] else "系统状态指标")
            self.assertEqual(row["metricSet"], [expected], row["name"])

    # ---- 告警 ----
    def test_existing_alert_conditions_unchanged(self):
        """套件原有的 6 条里前 5 条原样；第 6 条「端口运行状态变化」从 1.4.3 起移到单独的端口状态规则里。"""
        old = baseline("baseline_alertRule_v1.3.3.json")
        self.assertEqual(len(conditions(old)), 6)
        self.assertEqual(old["alertConditionStrategy"][0]["multiConditions"][5]["metricName"], PORT_STATUS_METRIC)
        self.assertEqual(conditions(self.alert)[:5], conditions(old)[:5])
        self.assertNotIn(PORT_STATUS_METRIC, [row["metricName"] for row in conditions(self.alert)])   # 常规规则里没有端口状态

    def test_new_alert_conditions(self):
        new = conditions(self.alert)[5:]
        self.assertEqual(len(conditions(self.alert)), 17)
        alias_names = set(row["name"] for row in self.alias)
        got = []
        for row in new:
            self.assertEqual(row["metricName"] in alias_names, True, row["metricName"])
            self.assertIsNone(row["alertDims"])
            self.assertEqual(row["mode"], "static")
            self.assertEqual(row["type"], row["comparators"][0]["type"])
            self.assertEqual(len(row["comparators"]), 1)
            for comparator in row["comparators"]:
                self.assertEqual(comparator, {"level": comparator["level"], "threshold": comparator["threshold"],
                                              "displayThreshold": comparator["threshold"], "tolerance": 0, "type": row["type"]})
                self.assertIn(comparator["level"], ("warning", "critical"))
            got.append((row["metricName"], row["type"], row["comparators"][0]["threshold"], row["comparators"][0]["level"],
                        row["alertCount"], row["detectWindow"], row["recoverCount"]))
        self.assertEqual(got, NEW_ALERTS)

    def test_alert_json_other_fields_unchanged(self):
        old = baseline("baseline_alertRule_v1.3.3.json")
        self.assertEqual(list(self.alert), list(old))
        for key in old:
            if key != "alertConditionStrategy":
                self.assertEqual(self.alert[key], old[key], key)
        now, before = dict(self.alert["alertConditionStrategy"][0]), dict(old["alertConditionStrategy"][0])
        now.pop("multiConditions"), before.pop("multiConditions")
        self.assertEqual(now, before)                                      # 策略名等原样保留（含历史遗留的“光纤交换机通用告警规则”）

    # ---- 模板 xlsx ----
    def test_xlsx_matches_json_and_keeps_base_cells(self):
        workbook, base = load_workbook(XLSX_OUT), load_workbook(XLSX_BASE)
        self.assertEqual(workbook.sheetnames, base.sheetnames)
        sheet, origin = workbook.active, base.active
        self.assertEqual(json.loads(sheet["R3"].value), conditions(self.alert))
        self.assertIn("Zabbix", sheet["X3"].value)
        self.assertIn("华为/Brocade", sheet["X3"].value)
        self.assertIn(u"条件关系：或", sheet["X3"].value)                       # 常规模板说明里写明「或」且不含端口运行状态
        self.assertIn(u"不含端口运行状态", sheet["X3"].value)
        self.assertEqual((sheet["J3"].value, base.active["J3"].value), ("or", "or"))   # 条件关系沿用底版：or
        changed = []
        for row in origin.iter_rows():
            for cell in row:
                value = sheet[cell.coordinate].value
                if value != cell.value:
                    changed.append(cell.coordinate)
        self.assertEqual(sorted(changed), ["R3", "X3"])
        self.assertEqual([str(item) for item in sheet.merged_cells.ranges], [str(item) for item in origin.merged_cells.ranges])
        self.assertEqual(sheet["B3"].value, "ROUTER@ONEMODEL")

    # ---- 端口状态规则（条件关系「且」）----
    def port_strategy(self):
        self.assertEqual(len(self.port_rule["alertConditionStrategy"]), 1)
        return self.port_rule["alertConditionStrategy"][0]

    def test_port_status_rule_json(self):
        """端口状态规则：主指标 + AND 条件（突增突降、不等于 1），策略级 1 点触发、不自动恢复。"""
        rule, strategy = self.port_rule, self.port_strategy()
        regular = dict((key, value) for key, value in self.alert.items() if key != "alertConditionStrategy")
        self.assertEqual((rule["objectId"], rule["priority"]), (regular["objectId"], regular["priority"]))
        self.assertEqual((strategy["conditionsOperator"], strategy["conditionType"], strategy["objectId"]),
                         ("and", "metricThreshold", "ROUTER@ONEMODEL"))
        self.assertEqual((strategy["alertCount"], strategy["detectWindow"], strategy["recoverCount"]), (1, 1, 0))
        self.assertEqual(strategy["upgradeCondition"], {"enable": False})
        self.assertEqual((strategy["effectiveTime"], strategy["alertInterval"]),
                         (self.alert["alertConditionStrategy"][0]["effectiveTime"], self.alert["alertConditionStrategy"][0]["alertInterval"]))
        main = strategy["multiConditions"]
        self.assertEqual([row["metricName"] for row in main], [PORT_STATUS_METRIC])
        self.assertNotIn("comparators", main[0])
        alias = [row for row in self.alias if row["name"] == PORT_STATUS_METRIC][0]
        self.assertEqual((main[0]["metricDisplayName"], main[0]["dims"], main[0]["alertDims"], main[0]["mode"]),
                         (alias["displayName"], alias["dims"], [], "static"))
        # 沿用原「端口运行状态变化」条件的两个级别；每个级别都是「变化」且「不等于 1」
        self.assertEqual([group["level"] for group in strategy["andConditions"]], ["warning", "critical"])
        for group in strategy["andConditions"]:
            self.assertEqual([(one["name"], one["comparator"], one["threshold"]) for one in group["metrics"]],
                             [(PORT_STATUS_METRIC, "diff", [None, None]), (PORT_STATUS_METRIC, "unequal", 1)])
            for one in group["metrics"]:
                self.assertEqual((one["mode"], one["tolerance"], one["unit"]), ("static", 0, ""))
        # 同一批导入里名称不能重复：规则名、目标策略名都与常规规则不同
        self.assertNotEqual(rule["name"], regular["name"])
        self.assertNotEqual(rule["_rule_name_format"], regular["_rule_name_format"])
        self.assertNotEqual(rule["cmdbInstanceStrategy"][0]["name"], regular["cmdbInstanceStrategy"][0]["name"])
        self.assertNotEqual(rule["cmdbInstanceStrategy"][0]["instanceId"], regular["cmdbInstanceStrategy"][0]["instanceId"])
        self.assertEqual(rule["cmdbInstanceStrategy"][0]["instances"], regular["cmdbInstanceStrategy"][0]["instances"])
        self.assertNotEqual(strategy["instanceId"], self.alert["alertConditionStrategy"][0]["instanceId"])
        for metric in [one["name"] for group in strategy["andConditions"] for one in group["metrics"]]:
            self.assertIn(metric, set(row["name"] for row in self.alias))     # 告警引用的必须是已定义的别名指标

    def test_port_status_xlsx(self):
        """端口状态模板：单行规则，条件关系 and，R3 是主指标，N3 是 AND 条件；除写入的单元格外与底版逐格一致。"""
        workbook, base = load_workbook(KIT / ("路由器监控_端口状态告警模板_%s.xlsx" % VERSION)), load_workbook(XLSX_BASE)
        sheet, origin = workbook.active, base.active
        strategy = self.port_strategy()
        self.assertEqual((sheet.max_row, sheet.title), (3, base.active.title))
        self.assertEqual(sheet["J3"].value, "and")
        self.assertEqual((sheet["F3"].value, sheet["K3"].value, sheet["U3"].value, sheet["G3"].value), (1, 1, 0, strategy["alertInterval"]))
        self.assertEqual(json.loads(sheet["R3"].value), strategy["multiConditions"])
        self.assertEqual(json.loads(sheet["N3"].value), strategy["andConditions"])
        self.assertEqual((sheet["B3"].value, sheet["C3"].value, sheet["W3"].value),
                         ("ROUTER@ONEMODEL", self.port_rule["_rule_name_format"], self.port_rule["cmdbInstanceStrategy"][0]["name"]))
        self.assertEqual(sheet["A3"].value, self.port_rule["name"])
        self.assertIn(u"不等于 1", sheet["M3"].value)                          # 策略描述写明触发条件
        self.assertIn(u"不自动恢复", sheet["M3"].value)
        regular = load_workbook(XLSX_OUT).active
        for cell in ("A3", "C3", "E3", "W3", "AX3"):
            self.assertNotEqual(sheet[cell].value, regular[cell].value, cell)
        written = set("A3 B3 C3 E3 F3 G3 J3 K3 M3 N3 R3 U3 W3 X3 AX3".split())
        changed = sorted(cell.coordinate for row in origin.iter_rows(max_row=3) for cell in row if sheet[cell.coordinate].value != cell.value)
        # 资源模型、告警间隔、恢复个数写了但与底版相同（ROUTER@ONEMODEL / 60 / 0），所以实际变化的是其余 12 格
        self.assertEqual(changed, sorted(written - {"B3", "G3", "U3"}))
        self.assertEqual([str(item) for item in sheet.merged_cells.ranges], [str(item) for item in origin.merged_cells.ranges])
        self.assertEqual(json.loads(sheet["R3"].value)[0]["metricName"], PORT_STATUS_METRIC)

    # ---- plugin.yaml / readme ----
    def test_plugin_yaml(self):
        plugin, old = self.plugin, yaml.safe_load((FIXTURES / "baseline_plugin_v1.3.3.yaml").read_text(encoding="utf-8"))
        self.assertEqual(plugin["version"], VERSION)
        self.assertEqual(plugin["name"], KIT_NAME)
        self.assertEqual((plugin["type"], plugin["agentType"], plugin["relateObjectId"], plugin["command"]),
                         ("simple-script", "easyops", "ROUTER@ONEMODEL", old["command"]))
        self.assertEqual(plugin["params"], old["params"] + ["logLevel", "sampleInterval", "pingCount", "pingTimeout"])
        self.assertEqual(plugin["paramDefine"][:9], old["paramDefine"])      # 原有 9 个参数原样
        new = dict((row["name"], row) for row in plugin["paramDefine"][9:])
        self.assertEqual(list(new), ["logLevel", "sampleInterval", "pingCount", "pingTimeout"])
        for name, value_type, default in (("logLevel", "string", "ERROR"), ("sampleInterval", "int", "10"),
                                          ("pingCount", "int", "3"), ("pingTimeout", "int", "2")):
            row = new[name]
            self.assertEqual((row["valueType"], str(row["defaultValue"])), (value_type, default))
            self.assertEqual((row["use"], row["display"], row["optional"], row["isFromSecret"], row["isEncrypt"]),
                             ("collectParams", True, True, False, False))
        for key in old:
            if key not in ("version", "params", "paramDefine"):
                self.assertEqual(plugin[key], old[key], key)

    def test_readme(self):
        text = (KIT / "readme").read_text(encoding="utf-8")
        for needle in ("v1.4.0", "v1.4.1", "v1.4.2", "v1.4.3", "link up", "端口实际状态", "m_port_oper_state", "snmpget", "ping", "logLevel",
                       "sampleInterval", "ping_available", "m_port", "光功率", u"条件关系",
                       "路由器监控_告警规则模板_%s.xlsx" % VERSION, "路由器监控_端口状态告警模板_%s.xlsx" % VERSION,
                       "snmp_available=0", "net-snmp"):
            self.assertIn(needle, text)
        self.assertGreater(len(text), len((FIXTURES / "baseline_readme_v1.3.3.txt").read_text(encoding="utf-8")))


# ===========================================================================
# 构建脚本：幂等、与开发目录一致、ZIP 结构
# ===========================================================================
class RouterBuildTest(TempKitMixin, unittest.TestCase):
    def snapshot(self):
        return dict((name, (self.kit / name).read_bytes()) for name in ("origin_metric.json", "alias_metric.json", "metric_set.json", "alertRule/路由器监控.json", "alertRule/路由器监控_端口状态.json"))

    def build_all(self):
        self.build.sync_metrics()
        self.build.sync_alert_json()
        self.build.sync_port_status_json()

    def test_build_is_idempotent_and_matches_kit_dir(self):
        self.build_all()
        first = self.snapshot()
        self.build_all()
        self.assertEqual(self.snapshot(), first)                               # 再跑一遍结果不变
        for name, content in first.items():
            self.assertEqual((KIT / name).read_bytes(), content, name)         # 开发目录里的文件就是构建产物，没有陈旧内容

    def test_build_from_baseline_reaches_same_result(self):
        """从 1.3.3 基线出发构建，得到的指标定义与告警和当前开发目录一致。"""
        origin = [row for row in load_json(KIT / "origin_metric.json") if row["key"] not in NEW_KEYS]
        for row in origin:
            row["labels"] = []                                                  # 1.3.3 的原始指标没有 labels
        (self.kit / "origin_metric.json").write_text(json.dumps(origin, ensure_ascii=False), encoding="utf-8")
        (self.kit / "alias_metric.json").write_text(json.dumps(self.alias_without_new(), ensure_ascii=False), encoding="utf-8")
        (self.kit / "metric_set.json").write_text(json.dumps([{"name": "netware"}, {"name": "端口指标"}], ensure_ascii=False), encoding="utf-8")
        (self.build.ALERT_JSON).write_text((FIXTURES / "baseline_alertRule_v1.3.3.json").read_text(encoding="utf-8"), encoding="utf-8")
        self.build_all()
        for name in ("origin_metric.json", "alias_metric.json", "metric_set.json", "alertRule/路由器监控.json", "alertRule/路由器监控_端口状态.json"):
            self.assertEqual(load_json(self.kit / name), load_json(KIT / name), name)

    def alias_without_new(self):
        return [row for row in load_json(KIT / "alias_metric.json") if row["name"] not in NEW_KEYS]

    def test_rebuild_from_generated_files_does_not_duplicate(self):
        """已经构建过的文件再构建：不会重复追加，也不会把新增项当成“已有”。"""
        self.build.sync_metrics()
        self.build.sync_alert_json()
        self.assertEqual(len(load_json(self.kit / "origin_metric.json")), 33)
        self.assertEqual(len(conditions(load_json(self.build.ALERT_JSON))), 17)
        # 端口状态规则每次重新生成，instanceId 固定
        self.assertEqual(load_json(self.build.PORT_STATUS_JSON), load_json(PORT_STATUS_JSON))

    def test_port_status_json_follows_regular_rule_changes(self):
        """端口状态规则的外壳取自常规规则：常规规则的生效时间、告警间隔变了，它跟着变。"""
        self.build_all()
        regular = load_json(self.build.ALERT_JSON)
        regular["alertConditionStrategy"][0]["alertInterval"] = 300
        (self.build.ALERT_JSON).write_text(json.dumps(regular, ensure_ascii=False), encoding="utf-8")
        self.build.sync_port_status_json()
        self.assertEqual(load_json(self.build.PORT_STATUS_JSON)["alertConditionStrategy"][0]["alertInterval"], 300)

    def test_pack_zip_structure_and_validation(self):
        self.build_all()
        conditions_now = load_json(self.build.ALERT_JSON)["alertConditionStrategy"][0]["multiConditions"]
        self.build.build_xlsx(conditions_now)
        self.build.build_port_status_xlsx(load_json(self.build.PORT_STATUS_JSON)["alertConditionStrategy"][0])
        output = self.tmp / "out"
        zip_path, xlsx_path, port_xlsx_path = self.build.pack(output)
        self.assertEqual(zip_path.name, "监控套件_路由器监控_%s.zip" % VERSION)
        self.assertEqual(xlsx_path.name, "路由器监控_告警规则模板_%s.xlsx" % VERSION)
        self.assertEqual(port_xlsx_path.name, "路由器监控_端口状态告警模板_%s.xlsx" % VERSION)
        with zipfile.ZipFile(str(zip_path)) as archive:
            entries = archive.infolist()
            names = [item.filename for item in entries]
            self.assertEqual({name.split("/", 1)[0] for name in names}, {KIT_NAME})            # 单根目录，且等于 plugin.yaml 的 name
            dirs = [item.filename for item in entries if item.filename.endswith("/")]
            self.assertEqual(names[:len(dirs)], dirs)                                          # 目录先于文件
            self.assertEqual(sorted(dirs), sorted(KIT_NAME + "/" + part for part in ("", "alertRule/", "dashboard/", "src/")))
            dirs_so_far = set(dirs)
            for item in entries:
                mode = stat.S_IMODE(item.external_attr >> 16)
                self.assertEqual(mode, 0o755 if item.filename.endswith("/") else 0o664, item.filename)
                self.assertEqual(item.date_time, (1980, 1, 1, 0, 0, 0))
                parent = item.filename.rsplit("/", 1)[0] + "/"
                if not item.filename.endswith("/"):
                    self.assertIn(parent, dirs_so_far)
                    self.assertGreater(item.file_size, 0)
                self.assertNotIn("__pycache__", item.filename)
                self.assertFalse(item.filename.endswith((".pyc", ".xlsx")))
            self.assertIn(KIT_NAME + "/src/路由器监控.orig", names)
            self.assertIn(KIT_NAME + "/src/路由器监控.py", names)
            self.assertEqual(archive.read(KIT_NAME + "/src/路由器监控.py"), archive.read(KIT_NAME + "/src/路由器监控.orig"))
            self.assertEqual(yaml.safe_load(archive.read(KIT_NAME + "/plugin.yaml").decode("utf-8"))["version"], VERSION)
            self.assertEqual(len(names), 4 + len(self.build.PACKAGE_FILES))
            # 包内两条告警规则：常规阈值（或）+ 端口状态（且）
            rules = sorted(name for name in names if name.startswith(KIT_NAME + "/alertRule/") and name.endswith(".json"))
            self.assertEqual(rules, sorted([KIT_NAME + "/alertRule/路由器监控.json", KIT_NAME + "/alertRule/路由器监控_端口状态.json"]))
            packed = json.loads(archive.read(KIT_NAME + "/alertRule/路由器监控_端口状态.json").decode("utf-8"))
            self.assertEqual(packed["alertConditionStrategy"][0]["conditionsOperator"], "and")
        code, text = validate(zip_path)
        self.assertEqual(code, 0, text)
        for path in (zip_path, xlsx_path, port_xlsx_path):
            digest = (output / (path.name + ".sha256")).read_text(encoding="utf-8").split()
            self.assertEqual((len(digest[0]), digest[1]), (64, path.name))
        self.assertEqual(xlsx_path.read_bytes(), self.build.XLSX_OUT.read_bytes())
        self.assertEqual(port_xlsx_path.read_bytes(), self.build.PORT_XLSX_OUT.read_bytes())

    def test_build_script_help(self):
        result = subprocess.run([sys.executable, str(BUILD), "-h"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("--definitions-only", result.stdout)
        self.assertIn("示例", result.stdout)


if __name__ == "__main__":
    unittest.main()
