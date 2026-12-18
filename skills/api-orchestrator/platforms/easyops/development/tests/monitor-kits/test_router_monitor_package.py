# -*- coding: utf-8 -*-
"""路由器监控 1.4.6 回归（定义、告警、模板与打包）：已有内容与 1.3.3 基线逐项一致，
新增 16 个数值指标 / 12 条告警符合 SPEC，端口实际状态、端口接收光功率状态、端口发送光功率状态是文本指标（dataType=string），xlsx 与 JSON 同源，
构建幂等，ZIP 结构合规。

告警从 1.4.4 起是一条规则、两组条件策略（同一个包内 JSON、同一个两行的告警模板 xlsx）：
常规阈值（条件关系「或」，17 条，不含端口运行状态）和端口状态（条件关系「且」：端口运行状态码发生变化
且 端口实际状态不等于 up——两个条件落在两个指标上，平台对同一指标只保留一个条件）。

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

import openpyxl
import yaml
from openpyxl import load_workbook

BASE = Path(__file__).resolve().parents[2]          # .../platforms/easyops/development
REPO_ROOT = BASE.parents[4]
KIT = BASE / "monitor-kits/router-monitoring"
FIXTURES = BASE / "tests/monitor-kits/fixtures/router"
BUILD = BASE / "scripts/build_router_monitor_kit.py"
VALIDATOR = BASE / "scripts/validate_monitor_kit.py"
VERSION = "1.4.6"
KIT_NAME = "路由器监控"
ALERT_JSON = KIT / "alertRule" / (KIT_NAME + ".json")
PORT_STATUS_METRIC = "m_port_oper_status"                      # 状态码（数值）
PORT_STATE_METRIC = "m_port_oper_state"                       # 实际状态（文本）
PORT_STATE_NORMAL = "up"
XLSX_BASE = KIT / "alertRule" / (KIT_NAME + "_告警规则模板.base.xlsx")
XLSX_OUT = KIT / ("%s_告警规则模板_%s.xlsx" % (KIT_NAME, VERSION))
NEW_KEYS = ["ping_available", "ping_packet_loss_pct", "ping_rtt_avg_ms", "snmp_available", "m_uptime", "m_stp_topchanges",
            "m_port_speed_mbps", "m_port_duplex_status", "m_port_in_utilization", "m_port_out_utilization",
            "m_port_in_errors_rate", "m_port_out_errors_rate", "m_port_in_discards_rate", "m_port_out_discards_rate",
            "m_port_rx_power", "m_port_tx_power", "m_port_oper_state", "m_port_rxpower_state", "m_port_txpower_state"]      # 前 16 个对齐 Zabbix；后 3 个是文本指标（1.4.2、1.4.6）
STRING_KEYS = ["m_port_oper_state", "m_port_rxpower_state", "m_port_txpower_state"]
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
                     "ROUTER@ONEMODEL.json", "alertRule/路由器监控.json",
                     "dashboard/概览.json", "dashboard/端口状态.json",
                     "src/路由器监控.py", "src/路由器监控.orig", "alertRule/路由器监控_告警规则模板.base.xlsx",
                     "路由器监控_告警规则模板_%s.xlsx" % VERSION):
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
        self.assertEqual(len(self.origin), 35)
        units = dict((row["key"], row.get("unit", "")) for row in self.origin[16:])
        self.assertEqual(units, {"ping_available": "", "ping_packet_loss_pct": "percent", "ping_rtt_avg_ms": "ms", "snmp_available": "",
                                 "m_uptime": "s", "m_stp_topchanges": "次", "m_port_speed_mbps": "Mbps", "m_port_duplex_status": "",
                                 "m_port_in_utilization": "%", "m_port_out_utilization": "%", "m_port_in_errors_rate": "个/s",
                                 "m_port_out_errors_rate": "个/s", "m_port_in_discards_rate": "个/s", "m_port_out_discards_rate": "个/s",
                                 "m_port_rx_power": "dBm", "m_port_tx_power": "dBm", "m_port_oper_state": "", "m_port_rxpower_state": "", "m_port_txpower_state": ""})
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
        # 文本指标没有告警条件：状态告警继续用状态码 m_port_oper_status，光功率告警继续用收、发光功率的数值条件
        self.assertFalse(set(STRING_KEYS) & set(condition["metricName"] for condition in conditions(load_json(ALERT_JSON))))


    def test_power_states_are_text_metrics(self):
        """1.4.6：光功率状态是接收、发送两个文本指标，各与对应的光功率同维度、同指标集；说明里的档位、门限取自共用的参考定义
        scripts/optical_state.py，与交换机监控的同一指标一字不差。"""
        origin = dict((row["key"], row) for row in self.origin)
        alias = dict((row["name"], row) for row in self.alias)
        self.assertNotIn("m_port_power_state", origin)                              # 1.4.5 合在一起的那个指标已去掉
        for key, display, power_key, kind in (("m_port_rxpower_state", u"端口接收光功率状态", "m_port_rx_power", u"接收"),
                                           ("m_port_txpower_state", u"端口发送光功率状态", "m_port_tx_power", u"发送")):
            state, power = origin[key], origin[power_key]
            self.assertEqual((state["dataType"], state["labels"], state["tagDefine"], state.get("unit", "")),
                             ("string", power["labels"], power["tagDefine"], ""))
            row = alias[key]
            self.assertEqual((row["dataType"], row["displayName"], row["originalMetrics"], row["type"], row["unit"]),
                             ("string", display, [key], "normal", ""))
            self.assertEqual((row["objectId"], row["metricSet"], row["dims"]),
                             (alias[power_key]["objectId"], alias[power_key]["metricSet"], alias[power_key]["dims"]))
            reference = load_module("optical_state_reference", BASE / "scripts/optical_state.py")
            self.assertEqual(row["description"], reference.description("rx" if kind == u"接收" else "tx", u"端口%s光功率" % kind))
            self.assertIn(u"有%s读数的端口输出" % kind, row["description"])
        self.assertNotEqual(alias["m_port_rxpower_state"]["description"], alias["m_port_txpower_state"]["description"])   # 接收、发送的说明各说各的
        for key in ("m_port_rxpower_state", "m_port_txpower_state"):
            for needle in (u"normal 正常", u"low_warning 偏低", u"low_alarm 过低", u"high_warning 偏高", u"high_alarm 过高", u"只对 link up"):
                self.assertIn(needle, alias[key]["description"], (key, needle))
        # 显示名在套件内唯一（激活时按 objectId + displayName 建唯一索引）
        display_names = [item["displayName"] for item in self.alias]
        self.assertEqual(len(display_names), len(set(display_names)))
        # 文本指标不进告警条件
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
        """套件原有的 6 条里前 5 条原样；第 6 条「端口运行状态变化」从 1.4.3 起移出常规条件，改成端口状态这组「且」条件。"""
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

    # ---- 一条规则两组条件策略 ----
    def strategies(self, rule=None):
        return (rule or self.alert)["alertConditionStrategy"]

    def regular(self, rule=None):
        return [item for item in self.strategies(rule) if item["conditionsOperator"] == "or"][0]

    def status(self, rule=None):
        return [item for item in self.strategies(rule) if item["conditionsOperator"] == "and"][0]

    def test_rule_has_regular_and_status_strategies(self):
        """一条规则、两组条件策略：常规阈值在前（或），端口状态在后（且）；策略名不重复（平台导入会拒绝重名）。"""
        strategies = self.strategies()
        self.assertEqual([item["conditionsOperator"] for item in strategies], ["or", "and"])
        names = [item["name"] for item in strategies]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual((self.regular()["name"], self.regular()["objectId"]), (u"光纤交换机通用告警规则", "ROUTER@ONEMODEL"))   # 原有策略名原样保留
        self.assertEqual(self.status()["name"], "路由器端口状态告警规则")
        for item in strategies:
            self.assertEqual((item["conditionType"], item["objectId"], item["upgradeCondition"]),
                             ("metricThreshold", "ROUTER@ONEMODEL", {"enable": False}))
            self.assertNotEqual(item["instanceId"], strategies[0]["instanceId"] if item is not strategies[0] else None)

    def test_port_status_strategy_is_change_and_not_normal(self):
        """端口状态这组条件：状态码指标突增突降，且 实际状态（文本）指标不等于 up——两个不同的指标各一个条件。

        平台「且」条件组对同一个指标只保留一个条件（2026-12-16 用户实证），所以不能写成状态码上「变化 且 不等于 1」。
        """
        strategy = self.status()
        self.assertEqual((strategy["alertCount"], strategy["detectWindow"], strategy["recoverCount"]), (1, 1, 0))   # 1 点即报、不自动恢复
        self.assertEqual((strategy["effectiveTime"], strategy["alertInterval"]),
                         (self.regular()["effectiveTime"], self.regular()["alertInterval"]))
        main = strategy["multiConditions"]                              # 主指标：状态码 + 实际状态，不带比较器
        self.assertEqual([row["metricName"] for row in main], [PORT_STATUS_METRIC, PORT_STATE_METRIC])
        alias = dict((row["name"], row) for row in self.alias)
        for row in main:
            self.assertNotIn("comparators", row)
            self.assertEqual((row["metricDisplayName"], row["dims"], row["alertDims"], row["mode"]),
                             (alias[row["metricName"]]["displayName"], alias[row["metricName"]]["dims"], [], "static"))
        self.assertEqual(alias[PORT_STATE_METRIC]["dataType"], "string")
        self.assertEqual([group["level"] for group in strategy["andConditions"]], ["warning", "critical"])   # 沿用原条件的级别
        for group in strategy["andConditions"]:
            metrics = group["metrics"]
            self.assertEqual(len(set(one["name"] for one in metrics)), len(metrics))            # 同一组里指标不重复
            self.assertEqual([(one["name"], one["comparator"], one["threshold"]) for one in metrics],
                             [(PORT_STATUS_METRIC, "diff", [None, None]), (PORT_STATE_METRIC, "unequal", PORT_STATE_NORMAL)])
            self.assertEqual([(one["displayThreshold"], one["mode"], one["tolerance"]) for one in metrics],
                             [([None, None], "static", 0), (PORT_STATE_NORMAL, "static", 0)])
        self.assertFalse([one for group in strategy["andConditions"] for one in group["metrics"] if one["comparator"] == "unequal"
                         and one["name"] == PORT_STATUS_METRIC])                            # 状态码指标上不再有「不等于 1」

    # ---- 模板 xlsx ----
    def test_xlsx_matches_json_and_keeps_base_cells(self):
        """一个模板、一条规则、两行：第 3 行常规阈值只改 M3 / R3 / X3；第 4 行端口状态，规则信息各列与第 3 行相同。"""
        workbook, base = load_workbook(XLSX_OUT), load_workbook(XLSX_BASE)
        self.assertEqual(workbook.sheetnames, base.sheetnames)
        sheet, origin = workbook.active, base.active
        self.assertEqual((sheet.max_row, sheet.title), (4, base.active.title))
        self.assertEqual(json.loads(sheet["R3"].value), conditions(self.alert))
        self.assertIn("Zabbix", sheet["M3"].value)                             # 第 3 行的条件策略描述写明阈值口径
        self.assertIn("华为/Brocade", sheet["M3"].value)
        self.assertIn(u"条件关系：或", sheet["M3"].value)
        self.assertIn(u"不含端口运行状态", sheet["M3"].value)
        self.assertIn(u"一条规则两组条件策略", sheet["X3"].value)               # 规则描述说明整条规则
        self.assertEqual((sheet["J3"].value, base.active["J3"].value), ("or", "or"))   # 条件关系沿用底版：or
        changed = sorted(cell.coordinate for row in origin.iter_rows() for cell in row if sheet[cell.coordinate].value != cell.value)
        self.assertEqual(changed, ["M3", "R3", "X3"])
        self.assertEqual([str(item) for item in sheet.merged_cells.ranges], [str(item) for item in origin.merged_cells.ranges])
        self.assertEqual(sheet["B3"].value, "ROUTER@ONEMODEL")
        # 第 4 行：端口状态这组条件策略
        strategy = self.status()
        self.assertEqual(sheet["J4"].value, "and")
        self.assertEqual((sheet["F4"].value, sheet["K4"].value, sheet["U4"].value, sheet["G4"].value, sheet["E4"].value),
                         (1, 1, 0, strategy["alertInterval"], "{objectName}端口状态告警策略"))
        self.assertEqual(json.loads(sheet["R4"].value), strategy["multiConditions"])
        self.assertEqual(json.loads(sheet["N4"].value), strategy["andConditions"])
        self.assertIn(u"不等于 up", sheet["M4"].value)
        self.assertIn(u"不自动恢复", sheet["M4"].value)
        # 条件策略组（E~U）之外，第 4 行与第 3 行逐格相同：同一条规则的模板名称、规则名称格式、目标策略、通知策略
        strategy_block = set("E F G H I J K L M N O P Q R S T U".split())
        for column in range(1, sheet.max_column + 1):
            letter = openpyxl.utils.get_column_letter(column)
            if letter not in strategy_block:
                self.assertEqual(sheet[letter + "4"].value, sheet[letter + "3"].value, letter)
        self.assertNotEqual(sheet["E4"].value, sheet["E3"].value)             # 条件策略名称格式不同（策略名不能重复）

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
        for needle in ("v1.4.0", "v1.4.1", "v1.4.2", "v1.4.4", "v1.4.6", "link up", "端口实际状态", "m_port_oper_state", "snmpget", "ping",
                       "端口接收光功率状态", "端口发送光功率状态", "m_port_rxpower_state", "m_port_txpower_state",
                       "logLevel", "sampleInterval", "ping_available", "m_port", "光功率", u"条件关系", u"不等于 up",
                       "路由器监控_告警规则模板_%s.xlsx" % VERSION, u"须在使用前验证", "snmp_available=0", "net-snmp"):
            self.assertIn(needle, text)
        self.assertGreater(len(text), len((FIXTURES / "baseline_readme_v1.3.3.txt").read_text(encoding="utf-8")))


# ===========================================================================
# 构建脚本：幂等、与开发目录一致、ZIP 结构
# ===========================================================================
class RouterBuildTest(TempKitMixin, unittest.TestCase):
    def snapshot(self):
        return dict((name, (self.kit / name).read_bytes()) for name in
                    ("origin_metric.json", "alias_metric.json", "metric_set.json", "alertRule/路由器监控.json"))

    def build_all(self):
        self.build.sync_metrics()
        self.build.sync_alert_json()
        return self.build.sync_status_strategies()

    def test_build_is_idempotent_and_matches_kit_dir(self):
        self.build_all()
        first = self.snapshot()
        second = self.build_all()
        self.assertEqual(self.snapshot(), first)                               # 再跑一遍结果不变
        self.assertEqual([item["conditionsOperator"] for item in second["alertConditionStrategy"]], ["or", "and"])   # 「且」策略不会被并入两次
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
        for name in ("origin_metric.json", "alias_metric.json", "metric_set.json", "alertRule/路由器监控.json"):
            self.assertEqual(load_json(self.kit / name), load_json(KIT / name), name)

    def alias_without_new(self):
        return [row for row in load_json(KIT / "alias_metric.json") if row["name"] not in NEW_KEYS]

    def test_rebuild_from_generated_files_does_not_duplicate(self):
        """已经构建过的文件再构建：不会重复追加，也不会把新增项当成“已有”。"""
        rule = self.build_all()
        rebuilt = load_json(self.kit / "origin_metric.json")
        self.assertEqual(len(rebuilt), 35)
        # 从 METRICS 里删掉的指标不能残留：sync_metrics() 只替换现在的清单，已停用的要靠 RETIRED_METRIC_KEYS 清出去
        self.assertNotIn("m_port_power_state", [row["key"] for row in rebuilt])
        self.assertEqual(self.build.RETIRED_METRIC_KEYS, ("m_port_power_state",))
        self.assertNotIn("m_port_power_state", [row["name"] for row in load_json(self.kit / "alias_metric.json")])
        self.assertEqual(len(conditions(load_json(self.build.ALERT_JSON))), 17)
        self.assertEqual([item["name"] for item in rule["alertConditionStrategy"]],
                         [u"光纤交换机通用告警规则", "路由器端口状态告警规则"])

    def test_status_strategy_follows_regular_strategy_changes(self):
        """端口状态这组条件的生效时间、告警间隔取自常规阈值那组：常规条件改了，它跟着变。"""
        self.build_all()
        regular = load_json(self.build.ALERT_JSON)
        regular["alertConditionStrategy"][0]["alertInterval"] = 300
        (self.build.ALERT_JSON).write_text(json.dumps(regular, ensure_ascii=False), encoding="utf-8")
        rule = self.build.sync_status_strategies()
        self.assertEqual(rule["alertConditionStrategy"][1]["alertInterval"], 300)

    def test_pack_zip_structure_and_validation(self):
        rule = self.build_all()
        self.build.build_xlsx(conditions(rule), rule["alertConditionStrategy"][1])
        output = self.tmp / "out"
        zip_path, xlsx_path = self.build.pack(output)
        self.assertEqual(zip_path.name, "监控套件_路由器监控_%s.zip" % VERSION)
        self.assertEqual(xlsx_path.name, "路由器监控_告警规则模板_%s.xlsx" % VERSION)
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
            # 包内一个告警规则文件，里面两组条件策略：常规阈值（或）+ 端口状态（且）
            rules = [name for name in names if name.startswith(KIT_NAME + "/alertRule/") and name.endswith(".json")]
            self.assertEqual(rules, [KIT_NAME + "/alertRule/路由器监控.json"])
            packed = json.loads(archive.read(rules[0]).decode("utf-8"))
            self.assertEqual([item["conditionsOperator"] for item in packed["alertConditionStrategy"]], ["or", "and"])
            self.assertEqual([one["name"] for one in packed["alertConditionStrategy"][1]["andConditions"][0]["metrics"]],
                             ["m_port_oper_status", "m_port_oper_state"])
        code, text = validate(zip_path)
        self.assertEqual(code, 0, text)
        for path in (zip_path, xlsx_path):
            digest = (output / (path.name + ".sha256")).read_text(encoding="utf-8").split()
            self.assertEqual((len(digest[0]), digest[1]), (64, path.name))
        self.assertEqual(xlsx_path.read_bytes(), self.build.XLSX_OUT.read_bytes())

    def test_build_script_help(self):
        result = subprocess.run([sys.executable, str(BUILD), "-h"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("--definitions-only", result.stdout)
        self.assertIn("示例", result.stdout)


if __name__ == "__main__":
    unittest.main()
