# -*- coding: utf-8 -*-
"""交换机监控（Python 实现）0.1.0 回归（定义与打包）：复用的别名指标与 metricbeat 型「通用交换机监控」逐项相同、
脚本与指标定义互相对得上、plugin.yaml 契约、包结构（不带模型文件与告警规则）、构建幂等。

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

import yaml

BASE = Path(__file__).resolve().parents[2]          # .../platforms/easyops/development
REPO_ROOT = BASE.parents[4]
KIT = BASE / "monitor-kits/switch-monitoring"
SOURCE_KIT = BASE / "monitor-kits/generic-switch-monitoring"      # 指标定义的来源（metricbeat 型）
BUILD = BASE / "scripts/build_switch_monitor_kit.py"
VALIDATOR = BASE / "scripts/validate_monitor_kit.py"
VERSION = "0.1.0"
KIT_NAME = "交换机监控"
OBJECT_ID = "SWITCH@ONEMODEL"
REUSED = 34                                           # 复用 metricbeat 型套件的别名指标数
NEW_NAMES = ["snmp_netware_device_ifoperstate", "snmp_available"]
KIT_FILES = (
    "plugin.yaml", "package.conf.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json", "readme",
    "dashboard/概览.json", "dashboard/端口状态.json", "src/%s.py" % KIT_NAME, "src/%s.orig" % KIT_NAME,
)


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
        # 包里不带模型文件与告警规则（原因见 build_switch_monitor_kit.py 的模块说明）
        self.assertNotIn("%s.json" % OBJECT_ID, names)
        self.assertFalse((KIT / "alertRule").exists())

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
        self.assertEqual(set(by_key) - set(src_by_key), set(["snmp.netware.device_ifoperstate", "snmp_available"]))

    def test_new_metric_definitions(self):
        alias = dict((row["name"], row) for row in self.alias)
        state, available = alias["snmp_netware_device_ifoperstate"], alias["snmp_available"]
        self.assertEqual((state["displayName"], state["dataType"], state["metricSet"], state["unit"]), (u"端口link实际状态", "string", ["netware"], ""))
        self.assertEqual([(d["dimName"], d["originDimName"]) for d in state["dims"]], [("snmp_netware_device_ifname", "snmp.netware.device_ifname")])
        # 与端口link状态同维度、同指标集：两个指标按端口同行
        link = alias["snmp_netware_device_ifoperstatus"]
        self.assertEqual((state["dims"], state["metricSet"], state["objectId"]), (link["dims"], link["metricSet"], link["objectId"]))
        self.assertEqual((available["displayName"], available["unit"], available["originalMetrics"]), (u"SNMP可达", "", ["snmp_available"]))
        self.assertEqual([(d["dimName"], d["originDimName"], d["dimDisplayName"]) for d in available["dims"]], [("ip", "ip", u"设备IP")])
        names = [row["name"] for row in self.alias]
        displays = [row["displayName"] for row in self.alias]
        self.assertEqual((len(names), len(set(names)), len(set(displays))), (len(self.alias), len(self.alias), len(self.alias)))
        # 新增的显示名不与 SWITCH 模型上已有的别名重名（激活时按「显示名 + 模型」建唯一索引）
        self.assertFalse(set([u"端口link实际状态", u"SNMP可达"]) & set(row["displayName"] for row in self.src_alias))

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
        self.assertEqual(m.STRING_METRICS, ("snmp.netware.device_ifoperstate",))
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
        for needle in (u"同名同定义", u"同一台设备只由其中一个套件采集", u"端口link实际状态", u"SNMP可达", u"不自带告警规则",
                       u"包里不带 SWITCH 模型文件", u"logLevel", u"sampleInterval", u"snmpget", u"link up", u"65535"):
            self.assertIn(needle, text, needle)


# ===========================================================================
# 构建脚本：幂等、与开发目录一致、ZIP 结构
# ===========================================================================
class SwitchBuildTest(TempKitMixin, unittest.TestCase):
    def definitions(self):
        return dict((name, (self.kit / name).read_bytes()) for name in ("origin_metric.json", "alias_metric.json", "metric_set.json"))

    def test_build_is_idempotent_and_matches_kit_dir(self):
        self.build.sync_definitions()
        first = self.definitions()
        self.build.sync_definitions()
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
        output = self.tmp / "out"
        zip_path = self.build.pack(output)
        self.assertEqual(zip_path.name, "监控套件_交换机监控_%s.zip" % VERSION)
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
                if not item.filename.endswith("/"):
                    self.assertIn(item.filename.rsplit("/", 1)[0] + "/", dirs_so_far)
                    self.assertGreater(item.file_size, 0)
                self.assertNotIn("__pycache__", item.filename)
                self.assertFalse(item.filename.endswith((".pyc", ".xlsx")))
            files = sorted(name.split("/", 1)[1] for name in names if not name.endswith("/"))
            self.assertEqual(files, sorted(KIT_FILES))                                         # 进包的只有清单里的文件
            self.assertNotIn("%s/%s.json" % (KIT_NAME, OBJECT_ID), names)                      # 不带模型文件
            self.assertFalse([name for name in names if "/alertRule" in name])                 # 不带告警规则
            self.assertEqual(archive.read(KIT_NAME + "/src/%s.py" % KIT_NAME), archive.read(KIT_NAME + "/src/%s.orig" % KIT_NAME))
            plugin = yaml.safe_load(archive.read(KIT_NAME + "/plugin.yaml").decode("utf-8"))
            self.assertEqual(plugin["version"], VERSION)
        code, text = validate(zip_path)
        self.assertEqual(code, 0, text)
        digest = (output / (zip_path.name + ".sha256")).read_text(encoding="utf-8").split()
        self.assertEqual((len(digest[0]), digest[1]), (64, zip_path.name))
        self.assertEqual(digest[0], hashlib.sha256(zip_path.read_bytes()).hexdigest())

    def test_pack_is_deterministic(self):
        self.build.sync_definitions()
        first = self.build.pack(self.tmp / "one")
        second = self.build.pack(self.tmp / "two")
        self.assertEqual(hashlib.sha256(first.read_bytes()).hexdigest(), hashlib.sha256(second.read_bytes()).hexdigest())

    def test_build_script_help_and_check(self):
        result = subprocess.run([sys.executable, str(BUILD), "-h"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for needle in ("--output-dir", "--definitions-only", "--check", "--version", "示例", "tmp/switch-monitoring-build"):
            self.assertIn(needle, result.stdout, needle)
        self.assertIn("为什么复用同名别名", (BUILD).read_text(encoding="utf-8"))                 # 设计取舍写在脚本说明里
        self.assertIn("为什么包里不带 SWITCH@ONEMODEL.json", BUILD.read_text(encoding="utf-8"))
        result = subprocess.run([sys.executable, str(BUILD), "--check"], capture_output=True, text=True)
        self.assertEqual((result.returncode, "metrics=%d" % (REUSED + len(NEW_NAMES)) in result.stdout), (0, True), result.stdout + result.stderr)
        result = subprocess.run([sys.executable, str(BUILD), "--version"], capture_output=True, text=True)
        self.assertEqual(result.stdout.strip().split()[-1], VERSION)


if __name__ == "__main__":
    unittest.main()
