# -*- coding: utf-8 -*-
"""交换机监控（Python 实现）0.1.7 回归（定义、告警条件积木与打包）：复用的别名指标与 metricbeat 型「通用交换机监控」逐项相同、
脚本与指标定义互相对得上、plugin.yaml 契约、告警条件（两段积木：常规阈值「或」+ 端口状态「且」——端口状态是「状态码突增突降 且
实际状态不等于 up」，两个条件落在两个指标上）、与存量成品包里的规则逐条对账、包结构（不带模型文件、不带 alertRule）、构建幂等、
接收与发送光功率状态两个文本指标。

全部离线。运行:
  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \\
      -s skills/api-orchestrator/platforms/easyops/development/tests/monitor-kits -p 'test_switch_monitor_package.py'
"""
import hashlib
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
KIT = BASE / "monitor-kits/switch-monitoring"
SOURCE_KIT = BASE / "monitor-kits/generic-switch-monitoring"      # 指标定义的来源（metricbeat 型）
BUILD = BASE / "scripts/build_switch_monitor_kit.py"
VALIDATOR = BASE / "scripts/validate_monitor_kit.py"
PIECES_FILE = BASE.parent / "hub/alert-policy/conditions/告警条件_交换机监控.txt"
RETIRED_RULE = BASE / "tests/monitor-kits/fixtures/retired_alert_rules"   # 退役的包内告警规则（对账基线；套件包 2026-12-31 起不再带 alertRule）
HUB_ZIP = BASE.parent / "hub/monitor-kits/监控套件_交换机监控_0.1.8.zip"      # 存量成品包（仍带 alertRule，不重打）：对账的「迁移前」
VERSION = "0.1.8"
KIT_NAME = "交换机监控"
OBJECT_ID = "SWITCH@ONEMODEL"
REGULAR_PIECE = "交换机监控-常规阈值"
PORT_PIECE = "交换机监控-端口状态"
# 积木文件里的段（写出前按最佳实践整形后的名称）：阈值类条件按问题类型分五段「或」，端口状态「且」在最后。
# REGULAR_PIECE 只是构建脚本里那一组条件的名字（用来和退役的包内规则对账），hub 的积木文件里已经没有这一段。
SHAPED_PIECES = ["交换机监控-可用性", "交换机监控-资源使用率", "交换机监控-性能与容量", "交换机监控-硬件状态", "交换机监控-变更"]
REUSED = 34                                           # 复用 metricbeat 型套件的别名指标数
NEW_NAMES = ["snmp_netware_device_ifoperstate", "snmp_netware_device_ifrxpower_state", "snmp_netware_device_iftxpower_state", "snmp_available"]
KIT_FILES = (
    "plugin.yaml", "package.conf.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json", "readme",
    "dashboard/概览.json", "dashboard/端口状态.json",
    "src/%s.py" % KIT_NAME, "src/%s.orig" % KIT_NAME,
)
# 17 条常规阈值告警（条件关系「或」，不含端口 link 状态）：指标 | 类型 | 阈值 | alertCount | recoverCount | detectWindow | [(级别, 阈值)]
EXPECTED_ALERTS = [
    ("snmp_available", "equal", 0, 3, 1, 3, [("warning", 0)]),          # 0.1.2：SNMP 不可达要有告警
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
DIFF_PARAMS = (("offset", 0), ("window", 8))
PORT_STATUS_METRIC = "snmp_netware_device_ifoperstatus"
PORT_STATE_METRIC = "snmp_netware_device_ifoperstate"


def load_module(name, path):
    sys.dont_write_bytecode = True
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def validate(target):
    result = subprocess.run([sys.executable, str(VALIDATOR), str(target)], capture_output=True, text=True)
    return result.returncode, (result.stdout + result.stderr).strip()


def read_pieces(path=PIECES_FILE):
    return load_module("alert_pieces_for_switch_test", BASE / "scripts/alert_pieces.py").read_pieces(path)


def hub_rule():
    """退役的包内告警规则 JSON（迁移前的条件）。2026-12-31 起套件包不再带 alertRule，原件存为测试夹具。"""
    return json.loads((RETIRED_RULE / (KIT_NAME + ".json")).read_text(encoding="utf-8"))


def or_rows(multi):
    """套件导入器格式的「或」条件 → 可比形态：(指标, 比较器, 各档(级别, 阈值), 窗口, 命中, 恢复, diff 参数)。"""
    return [(c["metricName"], c["type"], tuple((x["level"], x["threshold"]) for x in c["comparators"]), c["detectWindow"],
             c["alertCount"], c["recoverCount"], tuple(sorted((p["key"], p["value"]) for p in (c["comparators"][0].get("params") or []))))
            for c in multi]


def piece_or_rows(piece):
    return [(c["metric"], c["comparator"], tuple((t["level"], t["value"]) for t in c["thresholds"]), c.get("window"),
             c.get("count"), c.get("recover"), tuple(sorted((c.get("params") or {}).items()))) for c in piece["conditions"]]


def and_rows(strategy):
    return sorted((g["level"], m["name"], m["comparator"], m["threshold"]) for g in strategy["andConditions"] for m in g["metrics"])


def piece_and_rows(piece):
    return sorted((t["level"], c["metric"], c["comparator"], t["value"]) for c in piece["conditions"] for t in c["thresholds"])


class TempKitMixin(object):
    """在仓库 tmp 下复制一份套件目录，构建脚本的 KIT 指到这份副本上；积木文件写到副本旁的临时目录，不碰 hub。"""

    def setUp(self):
        root = REPO_ROOT / "tmp"
        root.mkdir(exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="switch-pkg-", dir=str(root)))
        self.kit = self.tmp / "switch-monitoring"
        shutil.copytree(str(KIT), str(self.kit), ignore=shutil.ignore_patterns("__pycache__"))
        self.build = load_module("build_switch_monitor_kit_pkg", BUILD)
        self.build.KIT = self.kit
        self.build.SCRIPT_ORIG = self.kit / "src" / (KIT_NAME + ".orig")
        self.build.SCRIPT_PY = self.kit / "src" / (KIT_NAME + ".py")
        self.pieces_root = self.tmp / "hub" / "alert-policy"
        patcher = mock.patch.object(self.build.alert_pieces, "PIECES_ROOT", str(self.pieces_root))
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ===========================================================================
# 套件目录、指标定义与契约
# ===========================================================================
class SwitchPackageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.origin = load_json(KIT / "origin_metric.json")
        cls.alias = load_json(KIT / "alias_metric.json")
        cls.src_origin = load_json(SOURCE_KIT / "origin_metric.json")
        cls.src_alias = load_json(SOURCE_KIT / "alias_metric.json")
        cls.plugin = yaml.safe_load((KIT / "plugin.yaml").read_text(encoding="utf-8"))
        cls.script = load_module("switch_monitor_script_for_package_test", KIT / "src" / (KIT_NAME + ".orig"))

    def test_orig_and_runtime_are_identical(self):
        self.assertEqual((KIT / "src" / (KIT_NAME + ".py")).read_bytes(), (KIT / "src" / (KIT_NAME + ".orig")).read_bytes())
        self.assertIn('VERSION = "%s"' % VERSION, (KIT / "src" / (KIT_NAME + ".orig")).read_text(encoding="utf-8"))

    def test_validator_passes_on_kit_dir(self):
        code, text = validate(KIT)
        self.assertEqual(code, 0, text)
        self.assertIn("version=%s" % VERSION, text)
        self.assertIn("metrics=%d" % (REUSED + len(NEW_NAMES)), text)
        self.assertNotIn("alertRule", text)                                 # 开发目录不再带 alertRule，校验器不打提醒

    def test_kit_dir_has_exactly_the_expected_files(self):
        names = sorted(str(path.relative_to(KIT)) for path in KIT.rglob("*") if path.is_file())
        self.assertEqual(names, sorted(KIT_FILES))
        # 包里不带模型文件（原因见 build_switch_monitor_kit.py 的模块说明）；新流程的开发目录不带 alertRule，也没有告警规则模板
        self.assertNotIn("%s.json" % OBJECT_ID, names)
        self.assertFalse((KIT / "alertRule").exists())
        self.assertFalse([name for name in names if name.endswith(".xlsx")], names)

    def test_reused_alias_metrics_are_identical_to_metricbeat_kit(self):
        """前 34 个别名指标与 metricbeat 型「通用交换机监控」逐字段相同：别名按「名称 + 模型」全局存储，定义必须一致。"""
        self.assertEqual(len(self.alias), REUSED + len(NEW_NAMES))
        self.assertEqual(self.alias[:REUSED], self.src_alias)
        self.assertEqual([row["name"] for row in self.alias[REUSED:]], NEW_NAMES)
        self.assertTrue(all(row["objectId"] == OBJECT_ID for row in self.alias))

    def test_origin_metrics_follow_the_alias_definitions(self):
        by_key = dict((row["key"], row) for row in self.origin)
        src_by_key = dict((row["key"], row) for row in self.src_origin)
        self.assertEqual(len(by_key), len(self.origin))
        for alias in self.alias:
            key = alias["originalMetrics"][0]
            origin = by_key[key]
            self.assertEqual(origin["agentType"], "easyops")                      # 脚本型套件
            labels = [dim["originDimName"] for dim in alias["dims"]]
            self.assertEqual(origin["labels"], labels, key)                       # 维度与别名定义一致
            self.assertEqual([tag["name"] for tag in origin["tagDefine"]], labels, key)
            self.assertEqual((origin["dataType"], origin["metricType"]), (alias["dataType"], "gauge"), key)
            if key in src_by_key:
                self.assertEqual((origin["metricType"], origin["unit"]), (src_by_key[key]["metricType"], src_by_key[key].get("unit") or ""), key)
        self.assertEqual(set(by_key) - set(src_by_key),
                         set(["snmp.netware.device_ifoperstate", "snmp.netware.device_ifrxpower_state",
                              "snmp.netware.device_iftxpower_state", "snmp_available"]))

    def test_new_metric_definitions(self):
        alias = dict((row["name"], row) for row in self.alias)
        state, available = alias["snmp_netware_device_ifoperstate"], alias["snmp_available"]
        self.assertEqual((state["displayName"], state["dataType"], state["metricSet"], state["unit"]), (u"端口link实际状态", "string", ["netware"], ""))
        self.assertEqual([(d["dimName"], d["originDimName"]) for d in state["dims"]], [("snmp_netware_device_ifname", "snmp.netware.device_ifname")])
        # 0.1.5：光功率状态拆成接收、发送两个文本指标（与端口link实际状态同维度、同指标集），各有读数时各算各的
        for name, display, kind in (("snmp_netware_device_ifrxpower_state", u"接口接收光功率状态", u"接收"),
                                   ("snmp_netware_device_iftxpower_state", u"接口发送光功率状态", u"发送")):
            power_state = alias[name]
            self.assertEqual((power_state["displayName"], power_state["dataType"], power_state["dims"], power_state["metricSet"], power_state["objectId"]),
                             (display, "string", state["dims"], ["netware"], OBJECT_ID))
            # 原始指标键 = 点号形式的指标名（snmp.netware.device_ifrxpower_state），别名指标名是它的下划线形式
            self.assertEqual((power_state["type"], power_state["originalMetrics"], power_state["unit"]),
                             ("normal", ["snmp.netware." + name[len("snmp_netware_"):]], ""))
            for needle in (u"normal 正常", u"low_warning 偏低", u"low_alarm 过低", u"high_warning 偏高", u"high_alarm 过高",
                           u"只对 link up", u"有%s读数的端口输出" % kind):
                self.assertIn(needle, power_state["description"], needle)
        # 两个状态的说明互不相同：各自说的是接收还是发送、哪个方向容易被误判
        self.assertNotEqual(alias["snmp_netware_device_ifrxpower_state"]["description"], alias["snmp_netware_device_iftxpower_state"]["description"])
        self.assertIn(u"接收读数也会被判成过低", alias["snmp_netware_device_ifrxpower_state"]["description"])
        self.assertIn(u"百兆光模块的发送功率", alias["snmp_netware_device_iftxpower_state"]["description"])
        # 与端口link状态同维度、同指标集：两个指标按端口同行
        link = alias["snmp_netware_device_ifoperstatus"]
        self.assertEqual((state["dims"], state["metricSet"], state["objectId"]), (link["dims"], link["metricSet"], link["objectId"]))
        self.assertEqual((available["displayName"], available["unit"], available["originalMetrics"]), (u"SNMP可达", "", ["snmp_available"]))
        self.assertEqual([(d["dimName"], d["originDimName"], d["dimDisplayName"]) for d in available["dims"]], [("ip", "ip", u"设备IP")])
        names = [row["name"] for row in self.alias]
        displays = [row["displayName"] for row in self.alias]
        self.assertEqual((len(names), len(set(names)), len(set(displays))), (len(self.alias), len(self.alias), len(self.alias)))
        # 新增的显示名不与 SWITCH 模型上已有的别名重名（激活时按「显示名 + 模型」建唯一索引）
        self.assertFalse(set([u"端口link实际状态", u"接口接收光功率状态", u"接口发送光功率状态", u"SNMP可达"]) & set(row["displayName"] for row in self.src_alias))
        self.assertEqual([row["dataType"] for row in self.alias if row["dataType"] == "string"], ["string", "string", "string"])   # 三个文本指标

    def test_script_and_definitions_agree(self):
        """脚本里每个品牌「应输出的指标」合起来正好是已定义的指标；脚本用到的维度也正好是定义里的维度。"""
        m = self.script
        union = set()
        for brand_name in m.BRAND_LABEL:
            union |= set(m.expected_metrics(brand_name))
        self.assertEqual(union, set(row["key"] for row in self.origin))
        dims_in_script = set(getattr(m, name) for name in dir(m) if name.startswith("D_"))
        dims_in_definitions = set(label for row in self.origin for label in row["labels"])
        self.assertEqual(dims_in_script, dims_in_definitions)
        self.assertEqual(m.STRING_METRICS, ("snmp.netware.device_ifoperstate", "snmp.netware.device_ifrxpower_state", "snmp.netware.device_iftxpower_state"))
        text_metrics = [row["key"] for row in self.origin if row["dataType"] == "string"]
        self.assertEqual(text_metrics, list(m.STRING_METRICS))

    def test_plugin_yaml_contract(self):
        plugin = self.plugin
        self.assertEqual((plugin["type"], plugin["agentType"], plugin["relateObjectId"], plugin["name"], plugin["version"]),
                         ("simple-script", "easyops", OBJECT_ID, KIT_NAME, VERSION))
        self.assertEqual(plugin["samplerType"], "metric_sampler")
        self.assertEqual(plugin["command"]["collect"]["scriptPath"], ["src", "%s.py" % KIT_NAME])
        self.assertEqual(plugin["command"]["collect"]["type"], "python")
        params = plugin["paramDefine"]
        self.assertEqual(plugin["params"], [item["name"] for item in params])
        by_name = dict((item["name"], item) for item in params)
        # 动态取值的参数：valueType 用 cmdb（数字端口用 int），isFromSecret / isEncrypt 必须为 false
        for item in params:
            if str(item["defaultValue"]).startswith("$."):
                self.assertIn(item["valueType"], ["cmdb", "int"], item["name"])
                self.assertFalse(item["isFromSecret"] or item["isEncrypt"], item["name"])
                self.assertEqual(item["use"], "collectParams", item["name"])
        expected_defaults = {"ip": "$.ip", "port": "$.snmpPort", "version": "$.auth.snmpVersion", "community": "$.auth.community",
                             "username": "$.auth.securityName", "auth_key": "$.auth.authKey", "auth_protocol": "$.auth.authProtocol",
                             "priv_key": "$.auth.privKey", "priv_protocol": "$.auth.privProtocol", "context_name": "$.auth.contextName",
                             "security_level": "$.auth.securityLevel", "brand": "$.brand"}
        self.assertEqual(dict((name, by_name[name]["defaultValue"]) for name in expected_defaults), expected_defaults)
        # 上下文名的属性是 contextName（与 ROUTER / SWITCH 模型 auth 结构一致；metricbeat 型套件写的 context_name 取不到值）
        self.assertEqual(by_name["context_name"]["defaultValue"], "$.auth.contextName")
        self.assertEqual((by_name["logLevel"]["valueType"], by_name["logLevel"]["defaultValue"]), ("string", "ERROR"))
        self.assertEqual((by_name["sampleInterval"]["valueType"], by_name["sampleInterval"]["defaultValue"]), ("int", "10"))
        for name in ("ip", "version", "community"):
            self.assertFalse(by_name[name]["optional"], name)                  # 必填：地址与认证
        self.assertNotIn("pingCount", by_name)                                  # 交换机不做 Ping

    def test_dashboards_are_copies_of_the_metricbeat_kit(self):
        for name in ("概览.json", "端口状态.json"):
            self.assertEqual((KIT / "dashboard" / name).read_bytes(), (SOURCE_KIT / "dashboard" / name).read_bytes(), name)
            data = json.loads((KIT / "dashboard" / name).read_text(encoding="utf-8"))
            self.assertIn("panels", data)

    def test_readme(self):
        text = (KIT / "readme").read_text(encoding="utf-8")
        for needle in (u"同名同定义", u"同一台设备只由其中一个套件采集", u"端口link实际状态", u"SNMP可达", u"告警内容随本套件交付",
                       u"不等于 up", u"同一个指标只保留一个条件", u"须在使用前验证", u"包里不带 SWITCH 模型文件",
                       u"上报采集状态", u"SNMP可达 = 0", u"run timeout",
                       u"logLevel", u"sampleInterval", u"snmpget", u"link up", u"65535",
                       # 0.1.6：批量遍历、超时重传的诊断、光功率占位值、新旧两组 OID、超时时间建议
                       u"snmpbulkwalk", u"SNMP_RETRANSMIT", u"2147483647", u"新旧两组 OID", u"不小于 300 秒", u"0.1.6 更新",
                       # 告警内容以积木交付
                       u"告警条件_交换机监控.txt", "交换机监控-可用性", "交换机监控-变更", PORT_PIECE, u"告警策略积木导入", u"绑定已有策略", u"「且」条件的实际触发和恢复行为"):
            self.assertIn(needle, text, needle)
        for gone in ("xlsx", "Excel 导入", "alertRule/交换机监控.json", u"告警规则模板_"):
            self.assertNotIn(gone, text, gone)                          # 模板与包内规则的说法已去掉（「旧告警模板」的提醒不算）


# ===========================================================================
# 告警条件积木：两段（常规阈值「或」+ 端口状态「且」）、与存量成品包里的规则对账
# ===========================================================================
class SwitchAlertRuleTests(unittest.TestCase):
    """交换机模型的告警内容随本套件交付（2026-12-16 用户决定交换机改用本套件采集）：
    metricbeat 型「通用交换机监控」没有「端口link实际状态」指标，端口状态这组「且」条件只有本套件能满足。"""

    @classmethod
    def setUpClass(cls):
        cls.builder = load_module("build_switch_monitor_kit_alert", BUILD)
        cls.conditions = cls.builder.alert_conditions()
        cls.alias = dict((row["name"], row) for row in load_json(KIT / "alias_metric.json"))
        cls.origin_keys = set(row["key"] for row in load_json(KIT / "origin_metric.json"))
        cls.pieces = read_pieces()
        cls.by_name = dict((piece["name"], piece) for piece, _w in cls.pieces)
        cls.status = cls.by_name[PORT_PIECE]
        # 脚本定义的那组「或」条件：积木文件写出前会按最佳实践整形（按问题类型拆成几段），文件里已经没有这一段
        cls.regular = cls.builder.condition_pieces()[0]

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
                if item["type"] == "equal" and item["metricName"] != "snmp_available":
                    # 状态判定类（半双工）：单点即报，恢复正常自动恢复
                    self.assertEqual((item["alertCount"], item["recoverCount"], item["detectWindow"]), (1, 1, 1), item["metricName"])
                else:
                    # 阈值类与 SNMP 不可达：连续 3 点命中，回落 1 点自动恢复
                    self.assertEqual((item["alertCount"], item["recoverCount"], item["detectWindow"]), (3, 1, 3), item["metricName"])
                for one in item["comparators"]:
                    self.assertEqual(one["type"], item["type"], item["metricName"])
                    self.assertEqual(one["displayThreshold"], one["threshold"], item["metricName"])
                    self.assertEqual(one["tolerance"], 0, item["metricName"])
                self.assertEqual(item["threshold"], min(one["threshold"] for one in item["comparators"]), item["metricName"])

    def test_regular_conditions_have_no_port_status_condition(self):
        """常规阈值这组条件（关系「或」）里没有端口 link 状态，它走「且」条件组。

        沿革：12-11「等于 2」会让一直 down 的空端口持续告警（现网 76 台交换机 5527 条）；12-14 改成 diff（任意变化即报），
        端口恢复 up 时也会报；现在是「状态码变化 且 实际状态不是 up」。
        """
        self.assertFalse([one for one in self.conditions if "operstatus" in one["metricName"]])
        self.assertEqual(len(self.conditions), 17)
        self.assertFalse([c for c in self.regular["conditions"] if "operstatus" in c["metric"]])

    def test_snmp_unreachable_raises_an_alert(self):
        """SNMP 不通时脚本只落一个 snmp_available=0 的数据点、退出码是 0，采集任务不会显示失败——
        所以规则里必须有「SNMP可达 = 0」的告警条件（2026-12-17 用户要求有问题要主动暴露）。与路由器、光纤交换机套件一致。"""
        item = self.conditions[0]
        self.assertEqual((item["metricName"], item["type"], item["threshold"]), ("snmp_available", "equal", 0))
        self.assertEqual([(one["level"], one["threshold"]) for one in item["comparators"]], [("warning", 0)])
        self.assertEqual((item["alertCount"], item["recoverCount"], item["detectWindow"]), (3, 1, 3))   # 连续 3 点命中，恢复 1 点后自动解除
        self.assertEqual(self.alias["snmp_available"]["dataType"], "double")
        self.assertNotIn("snmp_available", [one["metricName"] for one in self.conditions[1:]])        # 只有一条
        first = self.regular["conditions"][0]                                          # 积木里同样第一条就是它
        self.assertEqual((first["metric"], first["comparator"], [(t["level"], t["value"]) for t in first["thresholds"]],
                          first["window"], first["count"], first["recover"]), ("snmp_available", "equal", [("warning", 0)], 3, 3, 1))

    def test_every_alert_metric_is_a_defined_alias(self):
        names = set(self.alias)
        self.assertEqual([item["metricName"] for item in self.conditions], [expected[0] for expected in EXPECTED_ALERTS])
        for item in self.conditions:
            self.assertIn(item["metricName"], names, item["metricName"])
            self.assertNotIn(".", item["metricName"], "告警引用的必须是下划线别名指标名")
        for cond in self.regular["conditions"] + self.status["conditions"]:
            self.assertIn(cond["metric"], names, cond["metric"])
            self.assertIn(self.alias[cond["metric"]]["originalMetrics"][0], self.origin_keys, cond["metric"])

    def test_piece_file_has_shaped_pieces(self):
        """一个文件、六段告警条件积木：阈值类条件写出前按最佳实践整形，分成五段「或」，端口状态「且」在最后；
        告警内容是模型级的，交换机模型只留这一份。"""
        self.assertEqual([(piece["kind"], piece["name"]) for piece, _w in self.pieces],
                         [("condition", name) for name in SHAPED_PIECES] + [("condition", PORT_PIECE)])
        for piece, _w in self.pieces:
            self.assertEqual(piece["object_id"], OBJECT_ID)
            self.assertEqual((piece["kit"], piece["kit_version"], piece["source"]), (KIT_NAME, VERSION, "build_switch_monitor_kit.py"))
            self.assertEqual((piece["interval"], piece.get("effective_time")), (60, "all" if piece["name"] == PORT_PIECE else None))          # 平台导入校验：告警间隔、生效时间必填
            self.assertTrue(len(piece["name"]) <= 36, piece["name"])
            self.assertEqual(_w, [])
        # 文件头是统一的七行说明（含「本文件 N 段」和设计说明）
        text = PIECES_FILE.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertEqual(lines[0], "# 告警策略积木：交换机监控（SWITCH@ONEMODEL）")
        self.assertTrue(lines[1].startswith("# 来源：套件「交换机监控」%s；由 development/scripts/build_switch_monitor_kit.py 生成" % VERSION), lines[1])
        self.assertTrue(lines[2].startswith("# 本文件 6 段：交换机监控-可用性（"), lines[2])      # 文件头列出整形后的每一段
        self.assertTrue(lines[3].startswith("# 设计：写出前由 development/scripts/alert_best_practice.py 按最佳实践整形"), lines[3])
        self.assertEqual(lines[4], "# 导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。")
        self.assertEqual(lines[5], "# 组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。")
        self.assertEqual(lines[6], "# 字段与写法：formats/alert-kit/alert-policy-pieces.yaml")
        self.assertEqual(text.count("\n---\n"), len(self.pieces) - 1)               # 段与段之间各一个分隔
        # 构建脚本的条件定义与「且」组 = hub 文件重新生成的那份（写出前整形）
        self.assertEqual([piece["name"] for piece in self.builder.condition_pieces()], [REGULAR_PIECE, PORT_PIECE])
        self.assertEqual([piece["conditions"] for piece in self.builder.condition_pieces()],
                         [self.regular["conditions"], self.status["conditions"]])

    def test_pieces_match_hub_rule_json(self):
        """对账：两段积木 = 存量成品包 alertRule JSON 的两组条件策略（指标、比较器、各档阈值、窗口 / 命中 / 恢复、diff 参数逐条相同）。"""
        old = hub_rule()
        regular, status = old["alertConditionStrategy"]
        self.assertEqual(piece_or_rows(self.regular), or_rows(regular["multiConditions"]))
        self.assertEqual(regular["multiConditions"], self.conditions)              # 常规阈值：脚本里的定义就是包内规则里的那 17 条
        self.assertEqual((self.regular["operator"], self.regular["interval"]),
                         (regular.get("conditionsOperator") or "or", regular["alertInterval"]))
        self.assertEqual(status["conditionsOperator"], "and")
        self.assertEqual(piece_and_rows(self.status), and_rows(status))
        self.assertEqual((self.status["window"], self.status["count"], self.status["recover"]),
                         (status["detectWindow"], status["alertCount"], status["recoverCount"]))
        self.assertEqual([c["metric"] for c in self.status["conditions"]], [m["metricName"] for m in status["multiConditions"]])

    def test_port_status_strategy_is_change_and_not_up_on_two_metrics(self):
        """端口状态这组条件（关系为「且」）：状态码指标发生变化（突增突降）且 实际状态指标（文本）不等于 up。

        两个条件落在两个指标上——平台「且」条件组对同一个指标只保留一个条件（2026-12-16 用户实证）。
        """
        strategy = self.builder.port_status_strategy()
        self.assertEqual((strategy["alertCount"], strategy["detectWindow"], strategy["recoverCount"]), (1, 1, 0))   # 1 点即报、不自动恢复
        main = strategy["multiConditions"]
        self.assertEqual([row["metricName"] for row in main], [PORT_STATUS_METRIC, PORT_STATE_METRIC])
        for row in main:                                                     # 主指标只列指标，不带比较器
            self.assertEqual((row["alertDims"], row["mode"]), ([], "static"))
            self.assertNotIn("comparators", row)
        # 显示名、维度取自本套件的别名指标定义；状态码是数值，实际状态是文本
        self.assertEqual([(row["metricDisplayName"], row["dims"]) for row in main],
                         [(self.alias[name]["displayName"], self.alias[name]["dims"]) for name in (PORT_STATUS_METRIC, PORT_STATE_METRIC)])
        self.assertEqual((self.alias[PORT_STATUS_METRIC]["dataType"], self.alias[PORT_STATE_METRIC]["dataType"]), ("double", "string"))
        self.assertEqual(self.alias[PORT_STATE_METRIC]["displayName"], u"端口link实际状态")
        # 两个指标都是本套件定义并输出的原始指标
        for name in (PORT_STATUS_METRIC, PORT_STATE_METRIC):
            self.assertIn(self.alias[name]["originalMetrics"][0], self.origin_keys, name)
        self.assertEqual([group["level"] for group in strategy["andConditions"]], ["warning"])
        metrics = strategy["andConditions"][0]["metrics"]
        self.assertEqual([(one["name"], one["comparator"], one["threshold"]) for one in metrics],
                         [(PORT_STATUS_METRIC, "diff", [None, None]), (PORT_STATE_METRIC, "unequal", "up")])
        self.assertEqual([(one["displayThreshold"], one["displayUnit"], one["mode"], one["tolerance"]) for one in metrics],
                         [([None, None], "", "static", 0), ("up", "", "static", 0)])
        self.assertEqual(len(set(one["name"] for one in metrics)), 2)                        # 同一组里指标不重复
        self.assertEqual(strategy["effectiveTime"], self.builder.regular_strategy()["effectiveTime"])
        self.assertEqual(strategy["alertInterval"], self.builder.regular_strategy()["alertInterval"])
        # 积木侧：策略级 1 点命中 1 点触发、不自动恢复；条件只有指标 / 比较器 / 各档
        self.assertEqual((self.status["window"], self.status["count"], self.status["recover"]), (1, 1, 0))
        self.assertEqual([(c["metric"], c["comparator"], [(t["level"], t["value"]) for t in c["thresholds"]], c.get("params"))
                          for c in self.status["conditions"]],
                         [(PORT_STATUS_METRIC, "diff", [("warning", [None, None])], {}),
                          (PORT_STATE_METRIC, "unequal", [("warning", "up")], {})])

    def test_diff_params_survive_in_piece(self):
        """diff 条件的 offset / window 两个参数进积木不丢（import 工具从 comparator 的 params 里取）。"""
        diffs = [row for row in piece_or_rows(self.regular) if row[1] == "diff"]
        self.assertEqual([row[0] for row in diffs], ["snmp_netware_fan_status", "snmp_netware_power_status", "snmp_netware_device_ifspeed"])
        for row in diffs:
            self.assertEqual(row[6], DIFF_PARAMS)
            self.assertEqual((row[3], row[4], row[5]), (1, 1, 0))


# ===========================================================================
# 构建脚本：幂等、与开发目录一致、ZIP 结构
# ===========================================================================
class SwitchBuildTest(TempKitMixin, unittest.TestCase):
    def definitions(self):
        names = ("origin_metric.json", "alias_metric.json", "metric_set.json")
        return dict((name, (self.kit / name).read_bytes()) for name in names)

    def test_build_is_idempotent_and_matches_kit_dir(self):
        self.build.sync_definitions()
        path, changed = self.build.write_alert_pieces()
        first = self.definitions()
        self.assertTrue(changed)
        self.build.sync_definitions()
        path2, changed2 = self.build.write_alert_pieces()
        self.assertEqual((path2, changed2), (path, False))                               # 再跑一遍结果不变、不写盘
        self.assertEqual(self.definitions(), first)
        for name, content in first.items():
            self.assertEqual((KIT / name).read_bytes(), content, name)            # 开发目录里的文件就是构建产物
        self.assertEqual(Path(path).read_bytes(), PIECES_FILE.read_bytes())        # 副本上生成的积木与 hub 里已提交的那份逐字节相同
        self.assertFalse((self.kit / "alertRule").exists())                           # 新流程不再生成 alertRule
        self.assertFalse(list(self.kit.glob("*.xlsx")))
        self.assertEqual(self.build.SCRIPT_PY.read_bytes(), self.build.SCRIPT_ORIG.read_bytes())

    def test_definitions_come_from_the_metricbeat_kit_not_from_stale_files(self):
        """把副本里的定义清空再构建：结果与开发目录一致（定义是从 metricbeat 型套件读出来的，不是沿用旧文件）。"""
        for name in ("origin_metric.json", "alias_metric.json"):
            (self.kit / name).write_text("[]", encoding="utf-8")
        self.build.sync_definitions()
        for name in ("origin_metric.json", "alias_metric.json", "metric_set.json"):
            self.assertEqual(load_json(self.kit / name), load_json(KIT / name), name)
        self.assertEqual(len(load_json(self.kit / "alias_metric.json")), REUSED + len(NEW_NAMES))

    def test_pack_zip_structure_and_validation(self):
        self.build.sync_definitions()
        self.build.write_alert_pieces()
        output = self.tmp / "out"
        zip_path = self.build.pack(output)
        self.assertEqual(zip_path.name, "监控套件_交换机监控_%s.zip" % VERSION)
        with zipfile.ZipFile(str(zip_path)) as archive:
            entries = archive.infolist()
            names = [item.filename for item in entries]
            self.assertEqual({name.split("/", 1)[0] for name in names}, {KIT_NAME})            # 单根目录，且等于 plugin.yaml 的 name
            dirs = [item.filename for item in entries if item.filename.endswith("/")]
            self.assertEqual(names[:len(dirs)], dirs)                                          # 目录先于文件
            self.assertEqual(sorted(dirs), sorted(KIT_NAME + "/" + part for part in ("", "dashboard/", "src/")))   # 没有 alertRule/
            dirs_so_far = set(dirs)
            for item in entries:
                mode = stat.S_IMODE(item.external_attr >> 16)
                self.assertEqual(mode, 0o755 if item.filename.endswith("/") else 0o664, item.filename)
                self.assertEqual(item.date_time, (1980, 1, 1, 0, 0, 0))
                if not item.filename.endswith("/"):
                    self.assertIn(item.filename.rsplit("/", 1)[0] + "/", dirs_so_far)
                    self.assertGreater(item.file_size, 0)
                self.assertNotIn("__pycache__", item.filename)
                self.assertNotIn("alertRule", item.filename)                                   # 新流程的套件包不带告警规则
                self.assertFalse(item.filename.endswith((".pyc", ".xlsx")))
            files = sorted(name.split("/", 1)[1] for name in names if not name.endswith("/"))
            self.assertEqual(files, sorted(KIT_FILES))                                          # 进包的只有清单里的文件
            self.assertNotIn("%s/%s.json" % (KIT_NAME, OBJECT_ID), names)                      # 不带模型文件
            self.assertEqual(archive.read(KIT_NAME + "/src/%s.py" % KIT_NAME), archive.read(KIT_NAME + "/src/%s.orig" % KIT_NAME))
            plugin = yaml.safe_load(archive.read(KIT_NAME + "/plugin.yaml").decode("utf-8"))
            self.assertEqual(plugin["version"], VERSION)
        code, text = validate(zip_path)
        self.assertEqual(code, 0, text)
        self.assertNotIn("alertRule", text)
        # 产物目录里只有套件 zip 和它的 sha256
        self.assertEqual(sorted(path.name for path in output.iterdir()), [zip_path.name, zip_path.name + ".sha256"])
        digest = (output / (zip_path.name + ".sha256")).read_text(encoding="utf-8").split()
        self.assertEqual((len(digest[0]), digest[1]), (64, zip_path.name))
        self.assertEqual(digest[0], hashlib.sha256(zip_path.read_bytes()).hexdigest())

    def test_pack_is_deterministic(self):
        self.build.sync_definitions()
        first, second = self.build.pack(self.tmp / "one"), self.build.pack(self.tmp / "two")
        self.assertEqual(hashlib.sha256(first.read_bytes()).hexdigest(), hashlib.sha256(second.read_bytes()).hexdigest())

    def test_build_script_help_and_check(self):
        result = subprocess.run([sys.executable, str(BUILD), "-h"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for needle in ("--output-dir", "--definitions-only", "--check", "--version", "示例", "退出码", "tmp/switch-monitoring-build",
                       "告警条件_交换机监控.txt", "最佳实践整形", "端口状态"):
            self.assertIn(needle, result.stdout, needle)
        for gone in ("xlsx", "告警模板", "告警规则 JSON"):
            self.assertNotIn(gone, result.stdout, gone)
        text = BUILD.read_text(encoding="utf-8")
        self.assertIn("为什么复用同名别名", text)                                                 # 设计取舍写在脚本说明里
        self.assertIn("为什么包里不带 SWITCH@ONEMODEL.json", text)
        self.assertIn("为什么告警规则挂在本套件", text)                                             # 告警归属的取舍也写在脚本说明里
        self.assertNotIn("openpyxl", text)
        result = subprocess.run([sys.executable, str(BUILD), "--check"], capture_output=True, text=True)
        self.assertEqual((result.returncode, "metrics=%d" % (REUSED + len(NEW_NAMES)) in result.stdout), (0, True), result.stdout + result.stderr)
        self.assertNotIn("alertRule", result.stdout)
        result = subprocess.run([sys.executable, str(BUILD), "--version"], capture_output=True, text=True)
        self.assertEqual(result.stdout.strip().split()[-1], VERSION)


if __name__ == "__main__":
    unittest.main()
