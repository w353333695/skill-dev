# -*- coding: utf-8 -*-
"""路由器监控 1.4.7 回归（定义、告警条件积木与打包）：已有内容与 1.3.3 基线逐项一致，
新增 16 个数值指标 / 12 条告警符合 SPEC，端口实际状态、端口接收光功率状态、端口发送光功率状态是文本指标（dataType=string），
告警内容是积木文件 hub/alert-policy/conditions/告警条件_路由器监控.txt（由构建脚本从同一份条件定义生成），
构建幂等，ZIP 结构合规、不带 alertRule。

告警从 1.4.4 起是一组两段的条件内容（常规阈值 + 端口状态），2026-12-31 起以积木交付：
常规阈值（条件关系「或」，17 条，不含端口运行状态）和端口状态（条件关系「且」：端口运行状态码发生变化
且 端口实际状态不等于 up——两个条件落在两个指标上，平台对同一指标只保留一个条件）。
对账：积木里的条件 = hub 存量成品包（监控套件_路由器监控_1.4.8.zip）里 alertRule JSON 的条件，逐条逐字段相同。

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
from unittest import mock

import yaml

BASE = Path(__file__).resolve().parents[2]          # .../platforms/easyops/development
REPO_ROOT = BASE.parents[4]
KIT = BASE / "monitor-kits/router-monitoring"
FIXTURES = BASE / "tests/monitor-kits/fixtures/router"
BUILD = BASE / "scripts/build_router_monitor_kit.py"
VALIDATOR = BASE / "scripts/validate_monitor_kit.py"
PIECES_FILE = BASE.parent / "hub/alert-policy/conditions/告警条件_路由器监控.txt"
RETIRED_RULE = BASE / "tests/monitor-kits/fixtures/retired_alert_rules"   # 退役的包内告警规则（对账基线；套件包 2026-12-31 起不再带 alertRule）
HUB_ZIP = BASE.parent / "hub/monitor-kits/监控套件_路由器监控_1.4.8.zip"      # 存量成品包（仍带 alertRule，不重打）：对账的「迁移前」
VERSION = "1.4.8"
KIT_NAME = "路由器监控"
REGULAR_PIECE = "路由器监控-常规阈值"
PORT_PIECE = "路由器监控-端口状态"
# 积木文件里的段（写出前按最佳实践整形后的名称）：阈值类条件按问题类型分五段「或」，端口状态「且」在最后。
# REGULAR_PIECE 只是构建脚本里那一组条件的名字（用来和退役的包内规则对账），hub 的积木文件里已经没有这一段。
SHAPED_PIECES = ["路由器监控-可用性", "路由器监控-资源使用率", "路由器监控-性能与容量", "路由器监控-硬件状态", "路由器监控-变更"]
PORT_STATUS_METRIC = "m_port_oper_status"                      # 状态码（数值）
PORT_STATE_METRIC = "m_port_oper_state"                       # 实际状态（文本）
PORT_STATE_NORMAL = "up"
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


def read_pieces(path=PIECES_FILE):
    """读回积木文件 → [(积木, [提醒…])]。"""
    return load_module("alert_pieces_for_router_test", BASE / "scripts/alert_pieces.py").read_pieces(path)


def hub_rule():
    """退役的包内告警规则 JSON（迁移前的条件）。2026-12-31 起套件包不再带 alertRule，原件存为测试夹具。"""
    return json.loads((RETIRED_RULE / (KIT_NAME + ".json")).read_text(encoding="utf-8"))


def or_rows(multi):
    """套件导入器格式的「或」条件 → 可比形态：(指标, 比较器, 各档(级别, 阈值), 窗口, 命中, 恢复, diff 参数)。"""
    return [(c["metricName"], c["type"], tuple((x["level"], x["threshold"]) for x in c["comparators"]), c["detectWindow"],
             c["alertCount"], c["recoverCount"], tuple(sorted((p["key"], p["value"]) for p in (c["comparators"][0].get("params") or []))))
            for c in multi]


def piece_or_rows(piece):
    """规范积木的「或」条件 → 同一形态。"""
    return [(c["metric"], c["comparator"], tuple((t["level"], t["value"]) for t in c["thresholds"]), c.get("window"),
             c.get("count"), c.get("recover"), tuple(sorted((c.get("params") or {}).items()))) for c in piece["conditions"]]


def and_rows(strategy):
    """「且」策略的 AND 条件 → ((等级, 指标, 比较器, 阈值)…)。"""
    return sorted((g["level"], m["name"], m["comparator"], m["threshold"]) for g in strategy["andConditions"] for m in g["metrics"])


def piece_and_rows(piece):
    return sorted((t["level"], c["metric"], c["comparator"], t["value"]) for c in piece["conditions"] for t in c["thresholds"])


class TempKitMixin(object):
    """在仓库 tmp 下复制一份套件目录，构建脚本的路径常量指到这份副本上；积木文件写到副本旁的临时目录，不碰 hub。"""

    def setUp(self):
        root = REPO_ROOT / "tmp"
        root.mkdir(exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="router-pkg-", dir=str(root)))
        self.kit = self.tmp / "router-monitoring"
        shutil.copytree(str(KIT), str(self.kit), ignore=shutil.ignore_patterns("__pycache__"))
        self.build = load_module("build_router_monitor_kit_pkg", BUILD)
        self.build.KIT = self.kit
        self.pieces_root = self.tmp / "hub" / "alert-policy"
        patcher = mock.patch.object(self.build.alert_pieces, "PIECES_ROOT", str(self.pieces_root))
        patcher.start()
        self.addCleanup(patcher.stop)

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
        cls.plugin = yaml.safe_load((KIT / "plugin.yaml").read_text(encoding="utf-8"))
        cls.pieces = read_pieces()
        cls.by_name = dict((piece["name"], piece) for piece, _warnings in cls.pieces)
        cls.port = cls.by_name[PORT_PIECE]
        cls.build = load_module("build_router_monitor_kit_pkg_defs", BUILD)
        # 脚本定义的那组「或」条件：积木文件写出前会按最佳实践整形（按问题类型拆成几段），文件里已经没有这一段
        cls.regular = cls.build.condition_pieces()[0]

    def test_orig_and_runtime_are_identical(self):
        self.assertEqual((KIT / "src/路由器监控.py").read_bytes(), (KIT / "src/路由器监控.orig").read_bytes())
        self.assertIn('VERSION = "%s"' % VERSION, (KIT / "src/路由器监控.orig").read_text(encoding="utf-8"))

    def test_validator_passes_on_kit_dir(self):
        code, text = validate(KIT)
        self.assertEqual(code, 0, text)
        self.assertIn("version=%s" % VERSION, text)
        self.assertNotIn("alertRule", text)                                 # 开发目录不再带 alertRule，校验器不打提醒

    def test_kit_dir_has_no_cache_or_stray_files(self):
        names = sorted(str(path.relative_to(KIT)) for path in KIT.rglob("*") if path.is_file())
        self.assertFalse([name for name in names if "__pycache__" in name or name.endswith(".pyc")], names)
        for name in ("plugin.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json", "readme", "resource_discovery_define.json",
                     "dashboard/概览.json", "dashboard/端口状态.json",
                     "src/路由器监控.py", "src/路由器监控.orig"):
            self.assertIn(name, names)
        self.assertFalse((KIT / "alertRule").exists(), "新流程的开发目录不再有 alertRule/")
        self.assertFalse([name for name in names if name.endswith(".xlsx")], names)      # 告警规则模板已退役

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
        # 常规阈值里没有文本指标的条件：状态告警的状态码条件在端口状态那段里，光功率告警继续用收、发光功率的数值条件
        self.assertFalse(set(STRING_KEYS) & set(c["metric"] for c in self.regular["conditions"]))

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
        self.assertFalse(set(STRING_KEYS) & set(c["metric"] for c in self.regular["conditions"]))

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

    # ---- 告警条件积木 ----
    def test_piece_file_has_shaped_pieces(self):
        """一个文件、六段告警条件积木：阈值类条件写出前按最佳实践整形，分成五段「或」（可用性 / 资源使用率 / 性能与容量 /
        硬件状态 / 变更），端口状态「且」在最后；名称、模型、套件标记齐全。"""
        self.assertEqual([(piece["kind"], piece["name"]) for piece, _w in self.pieces],
                         [("condition", name) for name in SHAPED_PIECES] + [("condition", PORT_PIECE)])
        for piece, _w in self.pieces:
            self.assertEqual(piece["object_id"], "ROUTER@ONEMODEL")
            self.assertEqual((piece["kit"], piece["kit_version"], piece["source"]), (KIT_NAME, VERSION, "build_router_monitor_kit.py"))
            self.assertTrue(len(piece["name"]) <= 36, piece["name"])
            self.assertEqual((piece["operator"], piece["interval"]), ("and" if piece["name"] == PORT_PIECE else "or", 60))
        # 各段不能重名（平台按「模型 + 名称」查重）
        self.assertEqual(len(set(piece["name"] for piece, _w in self.pieces)), len(self.pieces))

    def test_piece_file_header_and_parse(self):
        """文件头是统一的七行说明（含「本文件 N 段」和设计说明）；整份文件能被导入工具解析，没有提醒。"""
        text = PIECES_FILE.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertEqual(lines[0], "# 告警策略积木：路由器监控（ROUTER@ONEMODEL）")
        self.assertTrue(lines[1].startswith("# 来源：套件「路由器监控」%s；由 development/scripts/build_router_monitor_kit.py 生成" % VERSION), lines[1])
        self.assertTrue(lines[2].startswith("# 本文件 6 段：路由器监控-可用性（"), lines[2])      # 文件头列出整形后的每一段
        self.assertTrue(lines[3].startswith("# 设计：写出前由 development/scripts/alert_best_practice.py 按最佳实践整形"), lines[3])
        self.assertEqual(lines[4], "# 导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。")
        self.assertEqual(lines[5], "# 组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。")
        self.assertEqual(lines[6], "# 字段与写法：formats/alert-kit/alert-policy-pieces.yaml")
        self.assertEqual(text.count("\n---\n"), len(self.pieces) - 1)               # 段与段之间各一个分隔
        for _piece, warnings in self.pieces:
            self.assertEqual(warnings, [])
        problems, warnings = load_module("alert_pieces_check_router", BASE / "scripts/alert_pieces.py").check([str(PIECES_FILE)])
        self.assertEqual((problems, warnings), ([], []))

    def test_existing_alert_conditions_unchanged(self):
        """套件原有的 6 条里前 5 条原样（常量 EXISTING_CONDITIONS = 1.3.3 基线的前 5 条）；第 6 条「端口运行状态变化」
        从 1.4.3 起移出常规条件，改成端口状态那组「且」条件。"""
        old = baseline("baseline_alertRule_v1.3.3.json")
        self.assertEqual(len(conditions(old)), 6)
        self.assertEqual(old["alertConditionStrategy"][0]["multiConditions"][5]["metricName"], PORT_STATUS_METRIC)
        self.assertEqual(list(self.build.EXISTING_CONDITIONS), conditions(old)[:5])
        self.assertEqual(self.build.regular_conditions()[:5], conditions(old)[:5])
        self.assertNotIn(PORT_STATUS_METRIC, [row["metricName"] for row in self.build.regular_conditions()])   # 常规条件里没有端口状态
        self.assertNotIn(PORT_STATUS_METRIC, [c["metric"] for c in self.regular["conditions"]])

    def test_new_alert_conditions(self):
        new = piece_or_rows(self.regular)[5:]
        self.assertEqual(len(self.regular["conditions"]), 17)
        alias_names = set(row["name"] for row in self.alias)
        for row in self.build.regular_conditions()[5:]:
            self.assertEqual(row["metricName"] in alias_names, True, row["metricName"])
            self.assertIsNone(row["alertDims"])
            self.assertEqual(row["mode"], "static")
            self.assertEqual(row["type"], row["comparators"][0]["type"])
            self.assertEqual(len(row["comparators"]), 1)
            for comparator in row["comparators"]:
                self.assertEqual(comparator, {"level": comparator["level"], "threshold": comparator["threshold"],
                                              "displayThreshold": comparator["threshold"], "tolerance": 0, "type": row["type"]})
                self.assertIn(comparator["level"], ("warning", "critical"))
        got = [(metric, ctype, value, level, window, count, recover)
               for metric, ctype, levels, window, count, recover, _params in new
               for level, value in levels]
        self.assertEqual(got, [(m, t, v, l, w, c, r) for m, t, v, l, c, w, r in NEW_ALERTS])
        for _metric, _ctype, _levels, window, count, recover, params in new:
            self.assertEqual(params, ())                                       # 新增的 12 条都是普通比较器，没有 diff 参数

    def test_regular_piece_matches_hub_rule_json(self):
        """对账：积木「路由器监控-常规阈值」的 17 条 = 存量成品包 alertRule JSON 第一组策略的 17 条
        （指标、比较器、各档阈值、窗口 / 命中 / 恢复、diff 参数逐条相同）；策略级的关系、间隔、生效时间也相同。"""
        old = hub_rule()
        self.assertEqual(piece_or_rows(self.regular), or_rows(old["alertConditionStrategy"][0]["multiConditions"]))
        self.assertEqual((self.regular["operator"], self.regular["interval"], self.regular.get("effective_time")),
                         (old["alertConditionStrategy"][0].get("conditionsOperator") or "or", old["alertConditionStrategy"][0]["alertInterval"], "all"))
        # 积木里的条件就是构建脚本从常量 + new_conditions() 拼出来的那 17 条
        self.assertEqual(self.regular["conditions"], self.build.condition_pieces()[0]["conditions"])

    def test_port_status_piece_matches_hub_rule_json(self):
        """对账：积木「路由器监控-端口状态」= 存量成品包 alertRule JSON 第二组策略（条件关系 and）。"""
        old = hub_rule()["alertConditionStrategy"][1]
        self.assertEqual(old["conditionsOperator"], "and")
        self.assertEqual(piece_and_rows(self.port), and_rows(old))
        self.assertEqual((self.port["window"], self.port["count"], self.port["recover"]),
                         (old["detectWindow"], old["alertCount"], old["recoverCount"]))
        self.assertEqual([c["metric"] for c in self.port["conditions"]], [m["metricName"] for m in old["multiConditions"]])
        self.assertEqual(self.port["conditions"], self.build.condition_pieces()[1]["conditions"])

    def test_port_status_strategy_is_change_and_not_normal(self):
        """端口状态这组条件：状态码指标突增突降，且 实际状态（文本）指标不等于 up——两个不同的指标各一个条件。

        平台「且」条件组对同一个指标只保留一个条件（2026-12-16 用户实证），所以不能写成状态码上「变化 且 不等于 1」。
        """
        strategy = self.build.port_status_strategy()
        self.assertEqual((strategy["alertCount"], strategy["detectWindow"], strategy["recoverCount"]), (1, 1, 0))   # 1 点即报、不自动恢复
        self.assertEqual((strategy["effectiveTime"], strategy["alertInterval"]),
                         (self.build.regular_strategy()["effectiveTime"], self.build.regular_strategy()["alertInterval"]))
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
        # 积木侧：两段都是 warning、critical；连续 1 点命中 1 点触发、不自动恢复
        self.assertEqual([(c["metric"], c["comparator"], [(t["level"], t["value"]) for t in c["thresholds"]]) for c in self.port["conditions"]],
                         [(PORT_STATUS_METRIC, "diff", [("warning", [None, None]), ("critical", [None, None])]),
                          (PORT_STATE_METRIC, "unequal", [("warning", "up"), ("critical", "up")])])
        self.assertEqual((self.port["window"], self.port["count"], self.port["recover"]), (1, 1, 0))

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
                       "告警条件_路由器监控.txt", "路由器监控-可用性", "路由器监控-变更", PORT_PIECE, u"告警策略积木导入", u"绑定已有策略",
                       u"须在使用前验证", u"「且」条件的实际触发和恢复行为", "snmp_available=0", "net-snmp"):
            self.assertIn(needle, text, needle)
        for gone in ("xlsx", "Excel 导入", "alertRule/路由器监控.json", "告警规则模板 xlsx"):
            self.assertNotIn(gone, text, gone)                          # 模板与包内规则的说法已去掉
        self.assertGreater(len(text), len((FIXTURES / "baseline_readme_v1.3.3.txt").read_text(encoding="utf-8")))


# ===========================================================================
# 构建脚本：幂等、与开发目录一致、ZIP 结构
# ===========================================================================
class RouterBuildTest(TempKitMixin, unittest.TestCase):
    def definitions(self):
        return dict((name, (self.kit / name).read_bytes()) for name in ("origin_metric.json", "alias_metric.json", "metric_set.json"))

    def build_all(self):
        self.build.sync_metrics()
        path, changed = self.build.write_alert_pieces()
        return Path(path), changed

    def test_build_is_idempotent_and_matches_kit_dir(self):
        path, changed = self.build_all()
        first = self.definitions()
        self.assertTrue(changed)                                           # 第一次写出
        path2, changed2 = self.build_all()
        self.assertEqual((path2, changed2), (path, False))                 # 再跑一遍内容不变、不写盘
        self.assertEqual(self.definitions(), first)
        for name, content in first.items():
            self.assertEqual((KIT / name).read_bytes(), content, name)         # 开发目录里的文件就是构建产物，没有陈旧内容
        # 副本上生成的积木文件与 hub 里已提交的那份逐字节相同
        self.assertEqual(path.read_bytes(), PIECES_FILE.read_bytes())
        self.assertEqual(path, self.pieces_root / "conditions" / "告警条件_路由器监控.txt")

    def test_build_from_baseline_reaches_same_result(self):
        """从 1.3.3 基线出发构建，得到的指标定义与当前开发目录一致（告警条件只在脚本里，不从基线文件读）。"""
        origin = [row for row in load_json(KIT / "origin_metric.json") if row["key"] not in NEW_KEYS]
        for row in origin:
            row["labels"] = []                                                  # 1.3.3 的原始指标没有 labels
        (self.kit / "origin_metric.json").write_text(json.dumps(origin, ensure_ascii=False), encoding="utf-8")
        alias = [row for row in load_json(KIT / "alias_metric.json") if row["name"] not in NEW_KEYS]
        (self.kit / "alias_metric.json").write_text(json.dumps(alias, ensure_ascii=False), encoding="utf-8")
        (self.kit / "metric_set.json").write_text(json.dumps([{"name": "netware"}, {"name": "端口指标"}], ensure_ascii=False), encoding="utf-8")
        self.build_all()
        for name in ("origin_metric.json", "alias_metric.json", "metric_set.json"):
            self.assertEqual(load_json(self.kit / name), load_json(KIT / name), name)

    def test_rebuild_from_generated_files_does_not_duplicate(self):
        """已经构建过的文件再构建：不会重复追加，也不会把新增项当成“已有”。"""
        self.build_all()
        rebuilt = load_json(self.kit / "origin_metric.json")
        self.assertEqual(len(rebuilt), 35)
        # 从 METRICS 里删掉的指标不能残留：sync_metrics() 只替换现在的清单，已停用的要靠 RETIRED_METRIC_KEYS 清出去
        self.assertNotIn("m_port_power_state", [row["key"] for row in rebuilt])
        self.assertEqual(self.build.RETIRED_METRIC_KEYS, ("m_port_power_state",))
        self.assertNotIn("m_port_power_state", [row["name"] for row in load_json(self.kit / "alias_metric.json")])
        self.assertEqual(len(self.build.regular_conditions()), 17)
        self.assertEqual([piece["name"] for piece in self.build.condition_pieces()], [REGULAR_PIECE, PORT_PIECE])

    def test_status_strategy_shares_regular_settings(self):
        """端口状态那组条件的生效时间、告警间隔与常规阈值那组相同（都取 alert_status_and 里的常量）。"""
        regular, port = self.build.regular_strategy(), self.build.port_status_strategy()
        self.assertEqual((port["alertInterval"], port["effectiveTime"]), (regular["alertInterval"], regular["effectiveTime"]))
        self.assertEqual(port["alertInterval"], 60)

    def test_pack_zip_structure_and_validation(self):
        self.build_all()
        output = self.tmp / "out"
        zip_path = self.build.pack(output)
        self.assertEqual(zip_path.name, "监控套件_路由器监控_%s.zip" % VERSION)
        with zipfile.ZipFile(str(zip_path)) as archive:
            entries = archive.infolist()
            names = [item.filename for item in entries]
            self.assertEqual({name.split("/", 1)[0] for name in names}, {KIT_NAME})            # 单根目录，且等于 plugin.yaml 的 name
            dirs = [item.filename for item in entries if item.filename.endswith("/")]
            self.assertEqual(names[:len(dirs)], dirs)                                          # 目录先于文件
            self.assertEqual(sorted(dirs), sorted(KIT_NAME + "/" + part for part in ("", "dashboard/", "src/")))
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
                self.assertNotIn("alertRule", item.filename)                               # 新流程的套件包不带告警规则
                self.assertFalse(item.filename.endswith((".pyc", ".xlsx")))               # 也不带告警规则模板
            self.assertIn(KIT_NAME + "/src/路由器监控.orig", names)
            self.assertIn(KIT_NAME + "/src/路由器监控.py", names)
            self.assertEqual(archive.read(KIT_NAME + "/src/路由器监控.py"), archive.read(KIT_NAME + "/src/路由器监控.orig"))
            self.assertEqual(yaml.safe_load(archive.read(KIT_NAME + "/plugin.yaml").decode("utf-8"))["version"], VERSION)
            self.assertEqual(len(names), 3 + len(self.build.PACKAGE_FILES))
            self.assertFalse([name for name in names if name.endswith(".json") and "/alertRule/" in name])
        code, text = validate(zip_path)
        self.assertEqual(code, 0, text)
        self.assertNotIn("alertRule", text)                                           # 新包没有 alertRule，校验器不打提醒
        # 产物目录里只有套件 zip 和它的 sha256
        self.assertEqual(sorted(path.name for path in output.iterdir()), [zip_path.name, zip_path.name + ".sha256"])
        digest = (output / (zip_path.name + ".sha256")).read_text(encoding="utf-8").split()
        self.assertEqual((len(digest[0]), digest[1]), (64, zip_path.name))

    def test_build_script_help(self):
        result = subprocess.run([sys.executable, str(BUILD), "-h"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        for needle in ("--definitions-only", "--output-dir", "--check", "--version", "示例", "退出码", "告警条件_路由器监控.txt", "最佳实践整形", "端口状态"):
            self.assertIn(needle, result.stdout, needle)
        for gone in ("xlsx", "告警模板", "告警规则 JSON"):
            self.assertNotIn(gone, result.stdout, gone)
        text = BUILD.read_text(encoding="utf-8")
        self.assertNotIn("openpyxl", text)                                           # 构建脚本不再依赖 openpyxl


if __name__ == "__main__":
    unittest.main()
