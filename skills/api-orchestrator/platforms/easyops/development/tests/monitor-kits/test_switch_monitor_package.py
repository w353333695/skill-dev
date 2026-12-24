# -*- coding: utf-8 -*-
"""交换机监控（Python 实现）0.1.7 回归（定义、告警与打包）：复用的别名指标与 metricbeat 型「通用交换机监控」逐项相同、
脚本与指标定义互相对得上、plugin.yaml 契约、告警规则（一条规则两组条件策略；端口状态是「状态码突增突降 且
实际状态不等于 up」，两个条件落在两个指标上）、两行告警模板、包结构（不带模型文件）、构建幂等、接收与发送光功率状态两个文本指标。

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

import openpyxl
import yaml
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

BASE = Path(__file__).resolve().parents[2]          # .../platforms/easyops/development
REPO_ROOT = BASE.parents[4]
KIT = BASE / "monitor-kits/switch-monitoring"
SOURCE_KIT = BASE / "monitor-kits/generic-switch-monitoring"      # 指标定义的来源（metricbeat 型）
BUILD = BASE / "scripts/build_switch_monitor_kit.py"
VALIDATOR = BASE / "scripts/validate_monitor_kit.py"
VERSION = "0.1.7"
KIT_NAME = "交换机监控"
OBJECT_ID = "SWITCH@ONEMODEL"
REUSED = 34                                           # 复用 metricbeat 型套件的别名指标数
NEW_NAMES = ["snmp_netware_device_ifoperstate", "snmp_netware_device_ifrxpower_state", "snmp_netware_device_iftxpower_state", "snmp_available"]
XLSX_NAME = "%s_告警规则模板_%s.xlsx" % (KIT_NAME, VERSION)
KIT_FILES = (
    "plugin.yaml", "package.conf.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json", "readme",
    "dashboard/概览.json", "dashboard/端口状态.json", "alertRule/%s.json" % KIT_NAME,
    "src/%s.py" % KIT_NAME, "src/%s.orig" % KIT_NAME, XLSX_NAME,      # 告警模板放在开发目录，不进包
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
PORT_STATUS_METRIC = "snmp_netware_device_ifoperstatus"
PORT_STATE_METRIC = "snmp_netware_device_ifoperstate"
STRATEGY_BLOCK = set("E F G H I J K L M N O P Q R S T U".split())      # xlsx 里属于条件策略组的列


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


class TempKitMixin(object):
    """在仓库 tmp 下复制一份套件目录，构建脚本的 KIT 指到这份副本上。"""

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

    def test_kit_dir_has_exactly_the_expected_files(self):
        names = sorted(str(path.relative_to(KIT)) for path in KIT.rglob("*") if path.is_file())
        self.assertEqual(names, sorted(KIT_FILES))
        # 包里不带模型文件（原因见 build_switch_monitor_kit.py 的模块说明）；告警规则只有一个文件
        self.assertNotIn("%s.json" % OBJECT_ID, names)
        self.assertEqual(sorted(path.name for path in (KIT / "alertRule").iterdir()), ["%s.json" % KIT_NAME])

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
        for needle in (u"同名同定义", u"同一台设备只由其中一个套件采集", u"端口link实际状态", u"SNMP可达", u"告警规则由本套件交付",
                       u"不等于 up", u"同一个指标只保留一个条件", u"须在使用前验证", u"包里不带 SWITCH 模型文件",
               u"上报采集状态", u"SNMP可达 = 0", u"run timeout",
                       u"logLevel", u"sampleInterval", u"snmpget", u"link up", u"65535",
                       # 0.1.6：批量遍历、超时重传的诊断、光功率占位值、新旧两组 OID、超时时间建议
                       u"snmpbulkwalk", u"SNMP_RETRANSMIT", u"2147483647", u"新旧两组 OID", u"不小于 300 秒", u"0.1.6 更新"):
            self.assertIn(needle, text, needle)


# ===========================================================================
# 告警规则：一条规则两组条件策略（常规阈值「或」+ 端口状态「且」）、两行模板
# ===========================================================================
class SwitchAlertRuleTests(unittest.TestCase):
    """交换机模型的告警规则随本套件交付（2026-12-16 用户决定交换机改用本套件采集）：
    metricbeat 型「通用交换机监控」没有「端口link实际状态」指标，端口状态这组「且」条件只有本套件能满足。"""

    @classmethod
    def setUpClass(cls):
        cls.builder = load_module("build_switch_monitor_kit_alert", BUILD)
        cls.rule = load_json(KIT / "alertRule" / (KIT_NAME + ".json"))
        cls.regular, cls.status = cls.rule["alertConditionStrategy"]
        cls.conditions = cls.builder.alert_conditions()
        cls.alias = dict((row["name"], row) for row in load_json(KIT / "alias_metric.json"))
        cls.origin_keys = set(row["key"] for row in load_json(KIT / "origin_metric.json"))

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

    def test_snmp_unreachable_raises_an_alert(self):
        """SNMP 不通时脚本只落一个 snmp_available=0 的数据点、退出码是 0，采集任务不会显示失败——
        所以规则里必须有「SNMP可达 = 0」的告警条件（2026-12-17 用户要求有问题要主动暴露）。与路由器、光纤交换机套件一致。"""
        item = self.conditions[0]
        self.assertEqual((item["metricName"], item["type"], item["threshold"]), ("snmp_available", "equal", 0))
        self.assertEqual([(one["level"], one["threshold"]) for one in item["comparators"]], [("warning", 0)])
        self.assertEqual((item["alertCount"], item["recoverCount"], item["detectWindow"]), (3, 1, 3))   # 连续 3 点命中，恢复 1 点后自动解除
        self.assertEqual(self.alias["snmp_available"]["dataType"], "double")
        self.assertNotIn("snmp_available", [one["metricName"] for one in self.conditions[1:]])        # 只有一条

    def test_every_alert_metric_is_a_defined_alias(self):
        names = set(self.alias)
        self.assertEqual([item["metricName"] for item in self.conditions], [expected[0] for expected in EXPECTED_ALERTS])
        for item in self.conditions:
            self.assertIn(item["metricName"], names, item["metricName"])
            self.assertNotIn(".", item["metricName"], "告警引用的必须是下划线别名指标名")

    def test_rule_is_one_rule_with_two_strategies(self):
        """包内规则：一条规则两组条件策略——常规阈值（或）在前，端口状态（且）在后；告警规则是模型级的，一个模型只留这一份。"""
        rule = self.rule
        self.assertEqual((rule["name"], rule["objectId"], rule["priority"]), ("交换机监控默认告警模板", OBJECT_ID, 50))
        self.assertEqual((rule["_rule_name_format"], rule["_source_template"]),
                         ("{objectName}{appSystemName}{serviceSetName}交换机告警规则", XLSX_NAME))
        strategies = rule["alertConditionStrategy"]
        self.assertEqual([one["conditionsOperator"] for one in strategies], ["or", "and"])
        self.assertEqual([one["name"] for one in strategies], ["交换机通用告警规则", "交换机端口状态告警策略"])
        self.assertEqual(len(set(one["instanceId"] for one in strategies)), 2)                 # 策略名、标识都不能重复
        for strategy in strategies:
            self.assertEqual((strategy["objectId"], strategy["conditionType"]), (OBJECT_ID, "metricThreshold"))
            self.assertEqual(strategy["upgradeCondition"], {"enable": False})
            self.assertEqual((strategy["alertInterval"], strategy["effectiveTime"]),
                             (60, self.builder.alert_status_and.EFFECTIVE_TIME))                # 平台导入校验：告警间隔、生效时间必填
        self.assertEqual(self.regular["multiConditions"], self.conditions)
        self.assertEqual(rule["cmdbInstanceStrategy"], [{
            "instanceId": rule["cmdbInstanceStrategy"][0]["instanceId"],
            "instances": {"objectId": OBJECT_ID, "type": "all"},
            "name": "{appSystemName}{serviceSetName}目标资源", "objectId": OBJECT_ID}])
        for key in ("alertGroupStrategy", "alertMetricFillStrategy", "alertNotifyStrategy"):
            self.assertIsNone(rule[key], key)
        # 包内规则就是构建脚本重新生成的那份
        self.assertEqual(self.builder.build_rule(), rule)

    def test_port_status_strategy_is_change_and_not_up_on_two_metrics(self):
        """端口状态这组条件（关系为「且」）：状态码指标发生变化（突增突降）且 实际状态指标（文本）不等于 up。

        两个条件落在两个指标上——平台「且」条件组对同一个指标只保留一个条件（2026-12-16 用户实证）。
        """
        strategy = self.status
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
        self.assertEqual(strategy["effectiveTime"], self.regular["effectiveTime"])
        self.assertEqual(strategy["alertInterval"], self.regular["alertInterval"])

    def test_xlsx_has_two_rows_for_one_rule(self):
        """模板第 3 行常规阈值、第 4 行端口状态：条件关系 and，R4 是主指标，N4 是 AND 条件，规则信息各列与第 3 行相同；
        第 3 行与已验证的底版相比只有构建脚本写过的单元格变了；每次构建字节一致。"""
        sheet, base = load_workbook(KIT / XLSX_NAME).active, load_workbook(self.builder.BASE_XLSX).active
        self.assertEqual((sheet.max_row, sheet.max_column, sheet.title), (4, base.max_column, base.title))
        self.assertEqual(sheet["J3"].value, "or")
        self.assertEqual(json.loads(sheet["R3"].value), self.conditions)
        self.assertEqual(json.loads(sheet["N3"].value), [])                                  # 常规阈值没有 AND 条件
        cells = self.builder.xlsx_cells()
        for cell, value in cells.items():
            self.assertEqual(sheet[cell].value, value, cell)
        self.assertEqual((sheet["A3"].value, sheet["B3"].value, sheet["C3"].value),
                         (self.rule["name"], OBJECT_ID, self.rule["_rule_name_format"]))
        self.assertEqual(sheet["J4"].value, "and")
        self.assertEqual(json.loads(sheet["R4"].value), self.status["multiConditions"])
        self.assertEqual(json.loads(sheet["N4"].value), self.status["andConditions"])
        self.assertEqual((sheet["F4"].value, sheet["K4"].value, sheet["U4"].value), (1, 1, 0))
        self.assertEqual(sheet["E4"].value, "{objectName}端口状态告警策略")
        self.assertIn(u"不等于 up", sheet["M4"].value)
        self.assertIn(u"不自动恢复", sheet["M4"].value)
        # 条件策略组（E~U）之外，第 4 行与第 3 行逐格相同：同一条规则的模板名称、规则名称格式、目标策略、通知策略
        for column in range(1, sheet.max_column + 1):
            letter = get_column_letter(column)
            if letter not in STRATEGY_BLOCK:
                self.assertEqual(sheet[letter + "4"].value, sheet[letter + "3"].value, letter)
        self.assertNotEqual(sheet["E4"].value, sheet["E3"].value)                            # 条件策略名称格式不同（策略名不能重复）
        # 第 3 行与底版：只有 xlsx_cells() 写过的单元格变了
        changed = sorted(cell.coordinate for row in base.iter_rows() for cell in row if sheet[cell.coordinate].value != cell.value)
        self.assertEqual(changed, sorted(cells))
        root = REPO_ROOT / "tmp"
        root.mkdir(exist_ok=True)
        temporary = tempfile.mkdtemp(prefix="switch-alert-", dir=str(root))
        try:
            target = self.builder.build_xlsx(Path(temporary) / XLSX_NAME)
            self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(),
                             hashlib.sha256((KIT / XLSX_NAME).read_bytes()).hexdigest())    # 每次构建字节一致，开发目录里就是构建产物
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    def test_check_products_detects_drift_and_missing_xlsx(self):
        """构建脚本的产物核对：模板缺失、单元格被改、第 4 行被吞掉都要能查出来。"""
        root = REPO_ROOT / "tmp"
        root.mkdir(exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix="switch-alert-check-", dir=str(root)))
        try:
            self.assertEqual(self.builder.check_products(temporary), [u"缺少 %s" % (temporary / XLSX_NAME)])
            target = self.builder.build_xlsx(temporary / XLSX_NAME)
            self.assertEqual(self.builder.check_products(temporary), [])
            for cell in ("R3", "N4", "J4", "A4"):
                workbook = load_workbook(target)
                workbook.active[cell] = "[]"
                workbook.save(target)
                problems = self.builder.check_products(temporary)
                self.assertEqual(len(problems), 1, (cell, problems))
                self.assertIn(cell, problems[0])
                self.builder.build_xlsx(target)                                             # 改回去，下一轮只留一处不一致
            # 少了第 4 行（端口状态这组条件被吞掉）也要能查出来
            workbook = load_workbook(target)
            workbook.active.delete_rows(4)
            workbook.save(target)
            problems = self.builder.check_products(temporary)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn(u"应有 4 行", problems[0])
        finally:
            shutil.rmtree(temporary, ignore_errors=True)


# ===========================================================================
# 构建脚本：幂等、与开发目录一致、ZIP 结构
# ===========================================================================
class SwitchBuildTest(TempKitMixin, unittest.TestCase):
    def definitions(self):
        names = ("origin_metric.json", "alias_metric.json", "metric_set.json", "alertRule/%s.json" % KIT_NAME)
        return dict((name, (self.kit / name).read_bytes()) for name in names)

    def test_build_is_idempotent_and_matches_kit_dir(self):
        self.build.sync_definitions()
        self.build.sync_alert_json()
        first = self.definitions()
        self.build.sync_definitions()
        self.build.sync_alert_json()
        self.assertEqual(self.definitions(), first)                               # 再跑一遍结果不变
        for name, content in first.items():
            self.assertEqual((KIT / name).read_bytes(), content, name)            # 开发目录里的文件就是构建产物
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
        self.build.sync_alert_json()
        self.build.build_xlsx(self.kit / XLSX_NAME)
        output = self.tmp / "out"
        zip_path, xlsx_path = self.build.pack(output)
        self.assertEqual((zip_path.name, xlsx_path.name), ("监控套件_交换机监控_%s.zip" % VERSION, XLSX_NAME))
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
                if not item.filename.endswith("/"):
                    self.assertIn(item.filename.rsplit("/", 1)[0] + "/", dirs_so_far)
                    self.assertGreater(item.file_size, 0)
                self.assertNotIn("__pycache__", item.filename)
                self.assertFalse(item.filename.endswith((".pyc", ".xlsx")))                   # 告警模板不进包
            files = sorted(name.split("/", 1)[1] for name in names if not name.endswith("/"))
            self.assertEqual(files, sorted(name for name in KIT_FILES if name != XLSX_NAME))  # 进包的只有清单里的文件
            self.assertNotIn("%s/%s.json" % (KIT_NAME, OBJECT_ID), names)                      # 不带模型文件
            # 包里带一条告警规则（交换机模型级），内容就是构建出来的那份
            self.assertEqual([name for name in names if "/alertRule" in name and not name.endswith("/")],
                             ["%s/alertRule/%s.json" % (KIT_NAME, KIT_NAME)])
            self.assertEqual(archive.read("%s/alertRule/%s.json" % (KIT_NAME, KIT_NAME)), (KIT / "alertRule" / (KIT_NAME + ".json")).read_bytes())
            self.assertEqual(archive.read(KIT_NAME + "/src/%s.py" % KIT_NAME), archive.read(KIT_NAME + "/src/%s.orig" % KIT_NAME))
            plugin = yaml.safe_load(archive.read(KIT_NAME + "/plugin.yaml").decode("utf-8"))
            self.assertEqual(plugin["version"], VERSION)
        code, text = validate(zip_path)
        self.assertEqual(code, 0, text)
        self.assertEqual(xlsx_path.read_bytes(), (self.kit / XLSX_NAME).read_bytes())          # 模板随包一起交付
        for path in (zip_path, xlsx_path):
            digest = (output / (path.name + ".sha256")).read_text(encoding="utf-8").split()
            self.assertEqual((len(digest[0]), digest[1]), (64, path.name))
            self.assertEqual(digest[0], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_pack_is_deterministic(self):
        self.build.sync_definitions()
        self.build.build_xlsx(self.kit / XLSX_NAME)
        first, second = self.build.pack(self.tmp / "one"), self.build.pack(self.tmp / "two")
        self.assertEqual([hashlib.sha256(path.read_bytes()).hexdigest() for path in first],
                         [hashlib.sha256(path.read_bytes()).hexdigest() for path in second])

    def test_build_script_help_and_check(self):
        result = subprocess.run([sys.executable, str(BUILD), "-h"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for needle in ("--output-dir", "--definitions-only", "--check", "--version", "示例", "tmp/switch-monitoring-build"):
            self.assertIn(needle, result.stdout, needle)
        self.assertIn("为什么复用同名别名", (BUILD).read_text(encoding="utf-8"))                 # 设计取舍写在脚本说明里
        self.assertIn("为什么包里不带 SWITCH@ONEMODEL.json", BUILD.read_text(encoding="utf-8"))
        self.assertIn("为什么告警规则挂在本套件", BUILD.read_text(encoding="utf-8"))             # 告警归属的取舍也写在脚本说明里
        result = subprocess.run([sys.executable, str(BUILD), "--check"], capture_output=True, text=True)
        self.assertEqual((result.returncode, "metrics=%d" % (REUSED + len(NEW_NAMES)) in result.stdout), (0, True), result.stdout + result.stderr)
        result = subprocess.run([sys.executable, str(BUILD), "--version"], capture_output=True, text=True)
        self.assertEqual(result.stdout.strip().split()[-1], VERSION)


if __name__ == "__main__":
    unittest.main()
