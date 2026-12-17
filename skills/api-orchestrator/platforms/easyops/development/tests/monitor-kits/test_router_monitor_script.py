# -*- coding: utf-8 -*-
"""路由器监控 1.4.5 回归（采集脚本）：品牌探测与已有指标基线、Zabbix 对齐的新指标、可达性、
速率二次采样、双工与光功率只对 link up 端口输出、端口运行状态码与实际状态两个指标、端口光功率状态
（由收、发光功率算出的文本指标）、光功率表按端口实体编号时经实体名对应到接口、DEBUG 诊断协议、顶层错误输出。

全部离线：snmpget/snmpwalk/ping 是 fixtures/router 下的回放桩，不连接任何设备；
样例应答按 Zabbix 现网模板用到的 OID 构造。

运行（任意目录）:
  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \\
      -s skills/api-orchestrator/platforms/easyops/development/tests/monitor-kits -p 'test_router_monitor_*.py'
  可选：KIT_TEST_PYTHON=/path/to/pypy（真实 Python 2.7）把采集脚本放到 py2 下跑同一套回放；
  未设置时 py2 回放用例跳过而不是失败。
"""
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]          # .../platforms/easyops/development
REPO_ROOT = BASE.parents[4]
KIT = BASE / "monitor-kits/router-monitoring"
SOURCE = KIT / "src/路由器监控.orig"
FIXTURES = BASE / "tests/monitor-kits/fixtures/router"
PY2CHECK = BASE / "scripts/py2check.py"
PYTHON2 = os.environ.get("KIT_TEST_PYTHON") or ""
VERSION = "1.4.5"
DEVICE_IP = "192.0.2.10"
COMMUNITY = "S3cr3tC0mm"

# ---- OID（与 Zabbix 现网模板一致）----
IF_NAME, IF_ADMIN, IF_OPER = "1.3.6.1.2.1.31.1.1.1.1", "1.3.6.1.2.1.2.2.1.7", "1.3.6.1.2.1.2.2.1.8"
IF_IN_OCT, IF_OUT_OCT = "1.3.6.1.2.1.31.1.1.1.6", "1.3.6.1.2.1.31.1.1.1.10"
IF_IN_OCT32, IF_OUT_OCT32 = "1.3.6.1.2.1.2.2.1.10", "1.3.6.1.2.1.2.2.1.16"
IF_IN_ERR, IF_OUT_ERR = "1.3.6.1.2.1.2.2.1.14", "1.3.6.1.2.1.2.2.1.20"
IF_IN_DSC, IF_OUT_DSC = "1.3.6.1.2.1.2.2.1.13", "1.3.6.1.2.1.2.2.1.19"
IF_SPEED, DUPLEX = "1.3.6.1.2.1.31.1.1.1.15", "1.3.6.1.2.1.10.7.2.1.19"
ENT_NAME = "1.3.6.1.2.1.47.1.1.1.1.7"
H3C_CPU, H3C_MEM, H3C_TEMP = "1.3.6.1.4.1.25506.2.6.1.1.1.1.6", "1.3.6.1.4.1.25506.2.6.1.1.1.1.8", "1.3.6.1.4.1.25506.2.6.1.1.1.1.12"
H3C_FAN, H3C_PWR = "1.3.6.1.4.1.25506.8.35.9.1.1.1.2", "1.3.6.1.4.1.25506.8.35.9.1.2.1.2"
H3C_RX, H3C_TX = "1.3.6.1.4.1.25506.2.70.1.1.1.9", "1.3.6.1.4.1.25506.2.70.1.1.1.12"
H3C_RX_OLD, H3C_TX_OLD = "1.3.6.1.4.1.2011.10.2.70.1.1.1.9", "1.3.6.1.4.1.2011.10.2.70.1.1.1.12"
HW_CPU, HW_MEM, HW_TEMP = "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.5", "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.7", "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.11"
HW_RX, HW_TX = "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.8", "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.9"
ENGINE_TIME, SYSUP, STP = "1.3.6.1.6.3.10.2.1.3.0", "1.3.6.1.2.1.1.3.0", "1.3.6.1.2.1.17.2.4.0"

COUNTERS = (IF_IN_OCT, IF_OUT_OCT, IF_IN_ERR, IF_OUT_ERR, IF_IN_DSC, IF_OUT_DSC)
# 每次调用的计数增量：间隔 1 秒时 1000M 口入方向约 50%、出方向约 25%
STEPS = {IF_IN_OCT: 62500000, IF_OUT_OCT: 31250000, IF_IN_ERR: 4, IF_OUT_ERR: 2, IF_IN_DSC: 1, IF_OUT_DSC: 1}
PORTS = ("67", "68")                                  # 两个物理口；69=Vlan、70=LoopBack 应被过滤


def load_module(name, path):
    sys.dont_write_bytecode = True
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def module():
    return load_module("router_monitor", SOURCE)


def base_device(sysdescr, scalars=None, tables=None, hc=True):
    """IF-MIB 四个接口 + 计数表 + 速率/双工；各品牌样例在此之上叠加私有 OID。"""
    def counter(oid, first, second, kind):
        return {PORTS[0]: "%s: %d" % (kind, first), PORTS[1]: "%s: %d" % (kind, second)}
    merged = {
        IF_NAME: {"67": 'STRING: "GigabitEthernet1/0/1"', "68": 'STRING: "GigabitEthernet1/0/2"',
                  "69": 'STRING: "Vlan-interface1"', "70": 'STRING: "LoopBack0"'},
        IF_ADMIN: {key: "INTEGER: 1" for key in ("67", "68", "69", "70")},
        IF_OPER: {"67": "INTEGER: 1", "68": "INTEGER: 2", "69": "INTEGER: 1", "70": "INTEGER: 1"},
        IF_IN_ERR: counter(IF_IN_ERR, 10, 20, "Counter32"), IF_OUT_ERR: counter(IF_OUT_ERR, 15, 25, "Counter32"),
        IF_IN_DSC: counter(IF_IN_DSC, 3, 4, "Counter32"), IF_OUT_DSC: counter(IF_OUT_DSC, 5, 6, "Counter32"),
        IF_SPEED: {"67": "Gauge32: 1000", "68": "Gauge32: 1000", "69": "Gauge32: 1000000", "70": "Gauge32: 0"},
        DUPLEX: {"67": "INTEGER: 3", "68": "INTEGER: 2"},
    }
    kind = "Counter64" if hc else "Counter32"
    merged[IF_IN_OCT if hc else IF_IN_OCT32] = counter(IF_IN_OCT, 1000000, 2000000, kind)
    merged[IF_OUT_OCT if hc else IF_OUT_OCT32] = counter(IF_OUT_OCT, 3000000, 4000000, kind)
    merged.update(tables or {})
    return {"sysDescr": sysdescr, "tables": merged, "scalars": scalars or {},
            "counters": list(COUNTERS) if hc else [IF_IN_OCT32, IF_OUT_OCT32, IF_IN_ERR, IF_OUT_ERR, IF_IN_DSC, IF_OUT_DSC],
            "counter_step": dict(STEPS, **({} if hc else {IF_IN_OCT32: STEPS[IF_IN_OCT], IF_OUT_OCT32: STEPS[IF_OUT_OCT]}))}


def h3c_device(optical="primary"):
    tables = {
        ENT_NAME: {"67": 'STRING: "GigabitEthernet1/0/1"', "10": 'STRING: "Board 0"', "11": 'STRING: "Board 1"',
                   "2": 'STRING: "H3C S6520X-30QC-HI"'},
        H3C_CPU: {"10": "INTEGER: 12", "11": "INTEGER: 5"}, H3C_MEM: {"10": "INTEGER: 45", "11": "INTEGER: 38"},
        H3C_TEMP: {"10": "INTEGER: 48", "11": "INTEGER: 65535", "2": "INTEGER: 52"},
        H3C_FAN: {"1": "INTEGER: 1", "2": "INTEGER: 1"}, H3C_PWR: {"1": "INTEGER: 1", "2": "INTEGER: 3"},
    }
    if optical == "primary":
        # 1/0/1（up）的光功率是正常范围的收 -5.2、发 -4.8 dBm
        tables[H3C_RX], tables[H3C_TX] = {"67": "Gauge32: -520"}, {"67": "Gauge32: -480"}
    elif optical == "legacy":
        # 旧版本 OID 放在 link up 的 1/0/1 上：1.4.1 起光功率只对 link up 的端口输出，放 down 口上测不到回退
        tables[H3C_RX_OLD], tables[H3C_TX_OLD] = {"67": "Gauge32: 265"}, {"67": "Gauge32: 240"}
    elif optical == "floor":
        # 现网形态：1/0/1（up）读数正常；1/0/2（down）光模块返回无光时的底数 -36.95 dBm（原值 -3695）
        tables[H3C_RX] = {"67": "Gauge32: -520", "68": "Gauge32: -3695"}
        tables[H3C_TX] = {"67": "Gauge32: -480", "68": "Gauge32: -3695"}
    # Zabbix H3C 模板：system.uptime 取 snmpEngineTime
    return base_device("H3C Comware Platform Software, Software Version 7.1.070, Release 6126P20",
                       {ENGINE_TIME: "INTEGER: 86400 seconds", STP: "Counter32: 12"}, tables)


def huawei_device():
    tables = {
        ENT_NAME: {"10": 'STRING: "MPU Board 0"', "67": 'STRING: "GigabitEthernet0/0/1"'},
        HW_CPU: {"10": "INTEGER: 8"}, HW_MEM: {"10": "INTEGER: 51"}, HW_TEMP: {"10": "INTEGER: 0"},
        "1.3.6.1.4.1.2011.5.25.31.1.1.10.1.7": {"13.1": "INTEGER: 1"},
        "1.3.6.1.4.1.2011.5.25.31.1.1.18.1.6": {"1.0": "INTEGER: 1"},
        HW_RX: {"67": "Gauge32: 250"}, HW_TX: {"67": "Gauge32: 245"},
    }
    # Zabbix 华为模板：运行时间取 sysUpTime（Timeticks）
    return base_device("Huawei Versatile Routing Platform Software\r\nVRP (R) software, Version 5.170 (S6720 V200R011C10SPC600)",
                       {SYSUP: "Timeticks: (315360000) 36 days, 12:00:00.00"}, tables)


def cisco_device():
    tables = {
        "1.3.6.1.4.1.9.9.109.1.1.1.1.8": {"1": "INTEGER: 9"}, "1.3.6.1.4.1.9.9.48.1.1.1.2": {"1": 'STRING: "Processor memory"'},
        "1.3.6.1.4.1.9.9.48.1.1.1.5": {"1": "INTEGER: 400"}, "1.3.6.1.4.1.9.9.48.1.1.1.6": {"1": "INTEGER: 600"},
        "1.3.6.1.4.1.9.9.13.1.4.1.2": {"1": 'STRING: "Fan 1"'}, "1.3.6.1.4.1.9.9.13.1.4.1.3": {"1": "INTEGER: 1"},
        "1.3.6.1.4.1.9.9.13.1.5.1.2": {"1": 'STRING: "Power Supply 1"'}, "1.3.6.1.4.1.9.9.13.1.5.1.3": {"1": "INTEGER: 1"},
        "1.3.6.1.4.1.9.9.13.1.3.1.2": {"1": 'STRING: "Temp 1"'}, "1.3.6.1.4.1.9.9.13.1.3.1.3": {"1": "INTEGER: 38"},
        "1.3.6.1.4.1.9.9.13.1.3.1.6": {"1": "INTEGER: 1"},
    }
    return base_device("Cisco IOS Software, C1900 Software (C1900-UNIVERSALK9-M), Version 15.7(3)M5", {ENGINE_TIME: "INTEGER: 3600"}, tables)


def values(records):
    """{(指标key, 维度tuple): 值}。"""
    table = {}
    for row in records:
        for key, value in row["vals"].items():
            table[(key, tuple(sorted(row["dims"].items())))] = value
    return table


def pick(table, key):
    return sorted(value for (metric, _dims), value in table.items() if metric == key)


def strip_rates(records, rate_keys):
    """去掉速率类指标后的记录（这类指标的数值随采样间隔浮动，不能跨两次运行逐位比较）。"""
    return [{"dims": row["dims"], "vals": dict((key, value) for key, value in row["vals"].items() if key not in rate_keys)}
            for row in records]


IP_DIMS = (("ip", DEVICE_IP),)
PORT_DIMS = (("ip", DEVICE_IP), ("port_name", "GigabitEthernet1/0/1"))


class RouterRunMixin(object):
    """每个用例一个仓库内临时目录：回放桩、设备样例、调用记录都落在这里。"""

    def setUp(self):
        root = REPO_ROOT / "tmp"
        root.mkdir(exist_ok=True)
        self.tmp = tempfile.mkdtemp(prefix="router-test-", dir=str(root))
        self.bin = Path(self.tmp) / "bin"
        self.bin.mkdir()
        for source, target in (("snmpstub.py", "snmpget"), ("snmpstub.py", "snmpwalk"), ("pingstub.py", "ping")):
            shutil.copyfile(str(FIXTURES / source), str(self.bin / target))
            os.chmod(str(self.bin / target), 0o755)
        os.symlink(sys.executable, str(self.bin / "python3"))       # 桩脚本的解释器；PATH 里不放系统命令，保证用的是桩

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, device, ping="ok", mode="ok", empty="", log_level="ERROR", with_ping=True, interpreter=None, **params):
        """跑一次采集，返回 (records, stdout 文本, 进程结果)。DEBUG 模式下 records 取 METRICS: 之后。"""
        if not with_ping:
            os.remove(str(self.bin / "ping"))
        device_path = Path(self.tmp) / "device.json"
        device_path.write_text(json.dumps(device), encoding="utf-8")
        for stale in ("calls.jsonl", "state.json"):                      # 每次运行从第 0 次计数开始，保证两次运行可比
            if os.path.exists(str(Path(self.tmp) / stale)):
                os.remove(str(Path(self.tmp) / stale))
        env = {"PATH": str(self.bin), "HOME": self.tmp, "TMPDIR": self.tmp, "PYTHONDONTWRITEBYTECODE": "1",
               "ROUTER_STUB_DEVICE": str(device_path), "ROUTER_STUB_PING": ping, "ROUTER_STUB_MODE": mode,
               "ROUTER_STUB_EMPTY": empty, "ROUTER_STUB_CALLS": str(Path(self.tmp) / "calls.jsonl"),
               "ROUTER_STUB_STATE": str(Path(self.tmp) / "state.json"),
               "EASYOPS_COLLECTOR_ip": DEVICE_IP, "EASYOPS_COLLECTOR_port": "161", "EASYOPS_COLLECTOR_version": "2c",
               "EASYOPS_COLLECTOR_community": COMMUNITY, "EASYOPS_COLLECTOR_logLevel": log_level,
               "EASYOPS_COLLECTOR_sampleInterval": "1", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
        for key, value in params.items():
            env["EASYOPS_COLLECTOR_" + key] = str(value)
        result = subprocess.run([interpreter or PYTHON2 or sys.executable, str(SOURCE)], env=env, capture_output=True, timeout=240)
        text = result.stdout.decode("utf-8")
        try:
            records = json.loads(text.split("\nMETRICS:\n", 1)[1]) if log_level == "DEBUG" else json.loads(text)
        except ValueError:
            records = None                      # 顶层致命错误（COLLECT_ERROR 文本）时没有指标 JSON，由用例检查文本
        return records, text, result

    def calls(self, command=None, oid=None):
        rows = [json.loads(line) for line in (Path(self.tmp) / "calls.jsonl").read_text(encoding="utf-8").splitlines() if line]
        return [row for row in rows if (command is None or row["cmd"] == command) and (oid is None or row["oid"] == oid)]

    def port(self, table, key, index="1/0/1"):
        return table[(key, (("ip", DEVICE_IP), ("port_name", "GigabitEthernet" + index)))]


# ===========================================================================
# 纯函数
# ===========================================================================
class RouterMonitorUnitTest(unittest.TestCase):
    def setUp(self):
        self.m = module()

    def test_version(self):
        result = subprocess.run([PYTHON2 or sys.executable, str(SOURCE), "--version"], capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn(VERSION, (result.stdout + result.stderr).decode("utf-8"))

    def test_help_does_not_collect(self):
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
        result = subprocess.run([PYTHON2 or sys.executable, str(SOURCE), "-h"], env=env, capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("metric_sampler", result.stdout.decode("utf-8"))

    def test_orig_and_runtime_are_identical(self):
        self.assertEqual(SOURCE.read_bytes(), (KIT / "src/路由器监控.py").read_bytes())

    def test_python2_static_check(self):
        result = subprocess.run([sys.executable, str(PY2CHECK), str(SOURCE)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_no_forbidden_tokens(self):
        text = SOURCE.read_text(encoding="utf-8")
        for token in ("ensure_ascii=False", "from __future__", "logging.FileHandler", "debugLogPath"):
            self.assertNotIn(token, text)

    def test_no_duplicate_top_level_definitions(self):
        import ast
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        names = [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))]
        self.assertEqual(len(names), len(set(names)))
        constants = [target.id for node in tree.body if isinstance(node, ast.Assign) for target in node.targets if isinstance(target, ast.Name)]
        self.assertEqual(len(constants), len(set(constants)))

    def test_parse_walk_output_and_value(self):
        parsed = self.m._parse_walk_output('.1.3.6.1.2.1.2.2.1.8.1 = INTEGER: 1\niso.3.6.1.2.1.1.1.0 = STRING: "x"\n\nbroken line\n')
        self.assertEqual(parsed, {"1.3.6.1.2.1.2.2.1.8.1": "INTEGER: 1", "1.3.6.1.2.1.1.1.0": 'STRING: "x"'})
        self.assertEqual(self.m._parse_value("INTEGER: 7"), (7, "7"))
        self.assertEqual(self.m._parse_value('STRING: "GigabitEthernet1/0/1"'), (None, "GigabitEthernet1/0/1"))
        self.assertEqual(self.m._parse_value("Timeticks: (315360000) 36 days, 12:00:00.00")[0], 315360000)
        self.assertEqual(self.m._parse_value("Counter64: 12345678901")[0], 12345678901)
        self.assertEqual(self.m._parse_value("Gauge32: 3.5")[0], 3.5)
        self.assertEqual(self.m._parse_value("Hex-STRING: 41 42"), (None, "AB"))
        self.assertEqual(self.m._parse_value(None), (None, u""))
        self.assertEqual(self.m._parse_value("No Such Instance currently exists at this OID")[0], None)

    def test_detect_vendor(self):
        detect = self.m.detect_vendor
        self.assertEqual(detect(None, 'STRING: "Cisco IOS Software"')[0], self.m.VENDOR_CISCO)
        self.assertEqual(detect(None, 'STRING: "Huawei Versatile Routing Platform"')[0], self.m.VENDOR_HUAWEI)
        self.assertEqual(detect(None, 'STRING: "VRP software"')[0], self.m.VENDOR_HUAWEI)
        # UNIS 的 sysDescr 含 comware，必须先于 h3c/comware 判断（已有行为）
        self.assertEqual(detect(None, 'STRING: "UNISWARE Comware Software"')[0], self.m.VENDOR_UNIS)
        self.assertEqual(detect(None, 'STRING: "H3C Comware Platform Software"')[0], self.m.VENDOR_H3C)
        self.assertEqual(detect(None, 'STRING: "MyPower OS"')[0], self.m.VENDOR_MAIPU)
        self.assertEqual(detect(None, 'STRING: "Juniper Junos"')[0], self.m.VENDOR_GENERIC)

    def test_precheck_ok(self):
        self.assertTrue(self.m.precheck_ok('STRING: "H3C"', 0))
        self.assertFalse(self.m.precheck_ok('STRING: "H3C"', 1))
        self.assertFalse(self.m.precheck_ok("", 1))
        self.assertFalse(self.m.precheck_ok("No Such Object currently exists on this agent at this OID", 0))
        self.assertFalse(self.m.precheck_ok("End of MIB", 0))

    def test_snmp_failure_diagnosis_is_actionable(self):
        cases = [("", 1, u"Timeout: No Response from 192.0.2.10:161", "161"),
                 ("", 127, "", "net-snmp-utils"),
                 ("", 1, "snmpget: Unknown user name", "authPriv"),
                 ("No Such Object currently exists on this agent at this OID", 0, "", "snmpget -v2c -c <团体名>")]
        for raw, rc, err, expected in cases:
            symptom, cause, fix = self.m.snmp_failure_diagnosis(raw, rc, err)
            self.assertIn(str(rc), symptom)
            self.assertTrue(cause and fix and expected in fix, (raw, rc, err, fix))

    def test_rate_math(self):
        self.assertEqual(self.m.compute_rate(100, 350, 5.0), (50.0, u""))
        self.assertEqual(self.m.compute_rate(350, 100, 5.0)[0], None)          # 回绕/重启不补零
        self.assertEqual(self.m.compute_rate(100, 200, 0)[0], None)
        self.assertEqual(self.m.compute_rate(None, 200, 5.0)[0], None)
        util, reason = self.m.compute_utilization(125000000.0, 1000)
        self.assertAlmostEqual(util, 100.0)
        self.assertEqual(reason, u"")
        self.assertIsNone(self.m.compute_utilization(1.0, 0)[0])
        self.assertIsNone(self.m.compute_utilization(None, 1000)[0])

    def test_parse_ping_output(self):
        iputils = "3 packets transmitted, 2 received, 33% packet loss, time 2004ms\nrtt min/avg/max/mdev = 0.450/0.485/0.520/0.035 ms\n"
        self.assertEqual(self.m.parse_ping_output(iputils, 1), (33.0, 0.485))
        busybox = "3 packets transmitted, 3 packets received, 0% packet loss\nround-trip min/avg/max = 0.1/0.2/0.3 ms\n"
        self.assertEqual(self.m.parse_ping_output(busybox, 0), (0.0, 0.2))
        self.assertEqual(self.m.parse_ping_output("3 packets transmitted, 0 received, 100% packet loss\n", 1), (100.0, None))
        self.assertIsNone(self.m.parse_ping_output("something odd", 2)[0])

    def test_mask_argv_hides_credentials(self):
        argv = ["snmpget", "-On", "-v", "2c", "-c", COMMUNITY, "192.0.2.10:161", "1.3.6.1.2.1.1.1.0"]
        masked = self.m.mask_argv(argv)
        self.assertNotIn(COMMUNITY, masked)
        self.assertEqual(masked[5], u"***")
        v3 = self.m.mask_argv(["snmpget", "-u", "v3user", "-l", "authPriv", "-a", "SHA", "-A", "AUTHSECRET", "-x", "AES", "-X", "PRIVSECRET"])
        self.assertEqual(v3[2], "v3user")
        self.assertNotIn("AUTHSECRET", v3)
        self.assertNotIn("PRIVSECRET", v3)

    def test_oid_constants_match_zabbix(self):
        m = self.m
        self.assertEqual((m.OID_SNMP_ENGINE_TIME, m.OID_STP_TOP_CHANGES), (ENGINE_TIME, STP))
        self.assertEqual((m.OID_IF_HIGHSPEED, m.OID_DUPLEX_STATUS), (IF_SPEED, DUPLEX))
        self.assertEqual((m.OID_OPTICAL_RX_H3C, m.OID_OPTICAL_TX_H3C), (H3C_RX, H3C_TX))
        self.assertEqual((m.OID_OPTICAL_RX_H3C_LEGACY, m.OID_OPTICAL_TX_H3C_LEGACY), (H3C_RX_OLD, H3C_TX_OLD))
        self.assertEqual((m.OID_OPTICAL_RX_HUAWEI, m.OID_OPTICAL_TX_HUAWEI), (HW_RX, HW_TX))
        self.assertEqual(m.OPTICAL_POWER_SCALE, 0.01)

    def test_expected_metrics_per_vendor(self):
        m = self.m
        for vendor in m.VENDOR_MAP:
            expected = m.expected_metrics(vendor)
            self.assertEqual(len(expected), len(set(expected)))
            for key in (m.K_SNMP_AVAILABLE, m.K_UPTIME, m.K_STP, m.K_PING_AVAILABLE, m.K_PORT_SPEED, m.K_PORT_IN_UTIL, m.K_PORT_DUPLEX):
                self.assertIn(key, expected, vendor)
        optical = (m.K_PORT_RX_POWER, m.K_PORT_TX_POWER, m.K_PORT_POWER_STATE)      # v1.4.5：光功率状态随光功率
        for vendor in (m.VENDOR_H3C, m.VENDOR_HUAWEI):
            self.assertTrue(set(optical) <= set(m.expected_metrics(vendor)))
            # 比通用回退多出：该品牌的设备级指标 + 光功率三项（接收、发送、光功率状态）
            self.assertEqual(len(m.expected_metrics(vendor)),
                             len(m.expected_metrics(m.VENDOR_GENERIC)) + len(m.DEVICE_METRICS[vendor]) + 3)
        for vendor in (m.VENDOR_CISCO, m.VENDOR_MAIPU, m.VENDOR_UNIS, m.VENDOR_GENERIC):
            self.assertFalse(set(optical) & set(m.expected_metrics(vendor)), vendor)
        # 端口运行状态两个指标相邻：状态码在前、实际状态（文本）在后
        self.assertEqual(m.expected_metrics(m.VENDOR_GENERIC)[:5],
                         [m.K_PORT_ADMIN, m.K_PORT_OPER, m.K_PORT_OPER_STATE, m.K_PORT_IN_B, m.K_PORT_OUT_B])
        # 两个文本指标：实际状态（所有品牌）、光功率状态（v1.4.5，只有 H3C、华为）；数值指标不能被 sanitize 当成文本放行
        self.assertEqual(m.STRING_METRICS, (m.K_PORT_OPER_STATE, m.K_PORT_POWER_STATE))
        self.assertEqual(set(m.expected_metrics(m.VENDOR_GENERIC)) & set(m.STRING_METRICS), set([m.K_PORT_OPER_STATE]))

    def test_every_expected_metric_has_missing_reason(self):
        m = self.m
        for vendor in m.VENDOR_MAP:
            for snmp_ok in (True, False):
                state = {"snmp_ok": snmp_ok, "ping": {}, "sample_seconds": 0, "interface_rows": 2}
                for key in m.expected_metrics(vendor):
                    self.assertTrue(m._missing_reason(key, state), key)
                if snmp_ok:                      # SNMP 可达但接口表为空：两个状态指标给出的原因都要指向端口
                    state["interface_rows"] = 0
                    for key in (m.K_PORT_OPER_STATE, m.K_PORT_OPER):
                        self.assertIn("端口", m._missing_reason(key, state), key)

    def test_base_monitor_has_no_optical_by_default(self):
        self.assertEqual(self.m.BaseMonitor.optical_pairs(None), ())
        h3c = [pair[:2] for pair in self.m.H3CMonitor.optical_pairs(None)]
        self.assertEqual(h3c, [(H3C_RX, H3C_TX), (H3C_RX_OLD, H3C_TX_OLD)])
        self.assertEqual([pair[:2] for pair in self.m.HuaweiMonitor.optical_pairs(None)], [(HW_RX, HW_TX)])
        for cls in (self.m.CiscoMonitor, self.m.MaipuMonitor, self.m.UnisMonitor):
            self.assertEqual(cls.optical_pairs(None), ())      # Zabbix 没有这些品牌的光功率 OID，不臆造


# ===========================================================================
# 整脚本回放
# ===========================================================================
class RouterMonitorReplayTest(RouterRunMixin, unittest.TestCase):
    def test_h3c_existing_metrics_unchanged(self):
        """1.3.3 已有的 16 个指标：取值、维度、过滤规则保持原样。"""
        records, text, result = self.run_script(h3c_device())
        self.assertEqual(result.returncode, 0)
        table = values(records)
        self.assertEqual(sorted(pick(table, "snmp.netware.cpu_utilization")), [5.0, 12.0])
        self.assertEqual(table[("snmp.netware.cpu_utilization", (("snmp.netware.cpu_name", "Board 0"),))], 12.0)
        self.assertEqual(sorted(pick(table, "snmp.netware.memory_utilization")), [38.0, 45.0])
        self.assertEqual(sorted(pick(table, "snmp.netware.temperature_val")), [48.0, 52.0])   # 65535=无传感器，不输出
        self.assertEqual(sorted(pick(table, "snmp.netware.fan_status")), [1.0, 1.0])
        self.assertEqual(sorted(pick(table, "snmp.netware.power_status")), [1.0, 3.0])
        self.assertEqual(self.port(table, "m_port_in_bytes"), 1000000.0)
        self.assertEqual(self.port(table, "m_port_out_bytes"), 3000000.0)
        self.assertEqual(self.port(table, "m_port_in_errors"), 10.0)
        self.assertEqual(self.port(table, "m_port_out_errors"), 15.0)
        self.assertEqual(self.port(table, "m_port_in_discards"), 3.0)
        self.assertEqual(self.port(table, "m_port_out_discards"), 5.0)
        self.assertEqual(self.port(table, "m_port_admin_status"), 1.0)
        self.assertEqual(self.port(table, "m_port_oper_status"), 1.0)
        self.assertEqual(self.port(table, "m_port_oper_status", "1/0/2"), 2.0)
        ports = sorted(set(dims[1][1] for (key, dims) in table if key.startswith("m_port_")))
        # 过滤关键字区分大小写（已有行为）：Vlan-interface1 被过滤，H3C 写法的 LoopBack0 不匹配 "Loopback"，保留
        self.assertEqual(ports, ["GigabitEthernet1/0/1", "GigabitEthernet1/0/2", "LoopBack0"])
        self.assertEqual(table[(("m_port_oper_status"), (("ip", DEVICE_IP), ("port_name", "LoopBack0")))], 1.0)
        self.assertNotIn("Vlan-interface1", ports)
        self.assertNotIn(b"\\u", result.stdout)                                      # 接口名是 ASCII，输出不应被改动
        self.assertNotIn("COLLECT_ERROR", text)

    def test_h3c_new_scalars(self):
        """v1.4.0 可达性与设备级指标（Zabbix icmpping / zabbix[host,snmp,available] / system.uptime / stp.topchange）。"""
        records, _text, _result = self.run_script(h3c_device())
        table = values(records)
        self.assertEqual(table[("ping_available", IP_DIMS)], 1.0)
        self.assertEqual(table[("ping_packet_loss_pct", IP_DIMS)], 0.0)
        self.assertEqual(table[("ping_rtt_avg_ms", IP_DIMS)], 0.483)
        self.assertEqual(table[("snmp_available", IP_DIMS)], 1.0)
        self.assertEqual(table[("m_uptime", IP_DIMS)], 86400.0)       # snmpEngineTime，秒
        self.assertEqual(table[("m_stp_topchanges", IP_DIMS)], 12.0)

    def test_h3c_new_port_metrics_and_rates(self):
        """端口速率/双工/光功率 + 二次采样得到的利用率与每秒错误、丢包。"""
        records, _text, _result = self.run_script(h3c_device())
        table = values(records)
        self.assertEqual(self.port(table, "m_port_speed_mbps"), 1000.0)
        self.assertEqual(self.port(table, "m_port_duplex_status"), 3.0)
        # 1.4.1：双工只对 link up 的端口输出——1/0/2 是 down 口（设备上报半双工 2），不再输出
        self.assertNotIn(("m_port_duplex_status", (("ip", DEVICE_IP), ("port_name", "GigabitEthernet1/0/2"))), table)
        self.assertEqual(pick(table, "m_port_duplex_status"), [3.0])
        self.assertEqual(self.port(table, "m_port_rx_power"), -5.2)                # 原值 -520 × 0.01
        self.assertEqual(self.port(table, "m_port_tx_power"), -4.8)
        in_util, out_util = self.port(table, "m_port_in_utilization"), self.port(table, "m_port_out_utilization")
        # 间隔 1 秒 + 6 次桩调用的开销：每秒字节 = 步长/Δt，利用率落在 (25, 50]、(12.5, 25]
        self.assertTrue(25.0 < in_util <= 50.5, in_util)
        self.assertTrue(12.5 < out_util <= 25.5, out_util)
        for key, expected in (("m_port_in_errors_rate", 4), ("m_port_out_errors_rate", 2),
                              ("m_port_in_discards_rate", 1), ("m_port_out_discards_rate", 1)):
            rate = self.port(table, key)
            self.assertTrue(0 < rate <= expected + 0.01, (key, rate))              # 每秒增量 = 步长/Δt ≤ 步长
        self.assertTrue(all(value >= 0 for value in pick(table, "m_port_in_utilization")))
        # 二次采样确实发生：流量表被 walk 了两次，间隔不小于设定值
        walks = self.calls("snmpwalk", IF_IN_OCT)
        self.assertEqual(len(walks), 2)
        self.assertGreaterEqual(walks[1]["t"] - walks[0]["t"], 1.0)

    def test_rates_not_output_when_sample_interval_zero(self):
        records, _text, _result = self.run_script(h3c_device(), sampleInterval=0)
        table = values(records)
        for key in ("m_port_in_utilization", "m_port_out_utilization", "m_port_in_errors_rate", "m_port_out_errors_rate",
                    "m_port_in_discards_rate", "m_port_out_discards_rate"):
            self.assertEqual(pick(table, key), [], key)
        self.assertEqual(self.port(table, "m_port_in_bytes"), 1000000.0)          # 累计指标不受影响
        self.assertEqual(len(self.calls("snmpwalk", IF_IN_OCT)), 1)
        self.assertEqual(self.port(table, "m_port_speed_mbps"), 1000.0)

    def test_h3c_legacy_optical_fallback(self):
        """现行 OID 整表无数据时取旧版本 OID（Zabbix H3C_RX_TX_POWER_low_version）。"""
        records, _text, _result = self.run_script(h3c_device("legacy"))
        table = values(records)
        self.assertEqual(table[(("m_port_rx_power"), PORT_DIMS)], 2.65)
        self.assertEqual(pick(table, "m_port_tx_power"), [2.4])

    def test_duplex_and_optical_only_for_link_up_ports(self):
        """1.4.1：双工与光功率只对 link up 的端口输出，其余端口指标不受影响。

        现网告警导出里的形态：没起来的端口光模块读到 -36.95 dBm（无光时的底数）、双工读到 2，
        被阈值 < -15 dBm / = 2 判成告警。Zabbix 的接口发现同样只认运行状态 up 的口。
        """
        records, _text, _result = self.run_script(h3c_device("floor"))
        table = values(records)
        down = (("ip", DEVICE_IP), ("port_name", "GigabitEthernet1/0/2"))
        # down 口：双工与光功率都不输出
        for key in ("m_port_duplex_status", "m_port_rx_power", "m_port_tx_power"):
            self.assertNotIn((key, down), table, key)
        # up 口：照常输出
        self.assertEqual(self.port(table, "m_port_duplex_status"), 3.0)
        self.assertEqual(self.port(table, "m_port_rx_power"), -5.2)
        self.assertEqual(self.port(table, "m_port_tx_power"), -4.8)
        self.assertEqual(pick(table, "m_port_rx_power"), [-5.2])           # -36.95 没有进入输出
        # down 口的其余端口指标不变
        self.assertEqual(table[("m_port_oper_status", down)], 2.0)
        self.assertEqual(table[("m_port_admin_status", down)], 1.0)
        self.assertEqual(table[("m_port_speed_mbps", down)], 1000.0)
        self.assertEqual(table[("m_port_in_bytes", down)], 2000000.0)
        self.assertEqual(table[("m_port_out_bytes", down)], 4000000.0)
        self.assertTrue(table[("m_port_in_utilization", down)] >= 0)

    def test_port_without_oper_status_is_treated_as_not_up(self):
        """ifOperStatus 缺行的端口无法确认 link up：同样不输出双工与光功率。"""
        device = h3c_device("floor")
        del device["tables"][IF_OPER]["67"]
        table = values(self.run_script(device)[0])
        for key in ("m_port_duplex_status", "m_port_rx_power", "m_port_tx_power"):
            self.assertNotIn((key, PORT_DIMS), table, key)
        self.assertEqual(table[("m_port_speed_mbps", PORT_DIMS)], 1000.0)

    def test_debug_explains_link_gate(self):
        """DEBUG 下说明哪些端口因 link 非 up 没有输出双工/光功率；全部端口 down 时摘要按规则给出原因。"""
        _records, text, result = self.run_script(h3c_device("floor"), log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        verdict = [line for line in text.splitlines() if line.startswith("[VERDICT]")]
        self.assertEqual(len(verdict), 3)
        self.assertIn("双工与光功率只对 link up 的端口输出", verdict[1])
        # 三个端口：1/0/1 up、LoopBack0 up、1/0/2 down
        self.assertIn("link up 2 个、非 up 1 个", verdict[1])
        self.assertIn("1 个非 up 端口的双工、1 个非 up 端口的光功率读数未输出", verdict[1])
        trace = [line for line in text.splitlines() if line.startswith("[TRACE] ") and "端口补充指标" in line]
        self.assertEqual(len(trace), 1)
        self.assertIn("link up 2 个、非 up 1 个", trace[0])
        self.assertIn("未协商/无光时的底数", trace[0])
        debug = [json.loads(line[len("[DEBUG] "):]) for line in text.splitlines() if line.startswith("[DEBUG] ")]
        extra = [row for row in debug if row.get("stage") == "interface.extra"]
        self.assertEqual(len(extra), 1)
        self.assertEqual((extra[0]["link_up_ports"], extra[0]["link_not_up_ports"],
                          extra[0]["duplex_skipped_not_up"], extra[0]["optical_skipped_not_up"]), (2, 1, 1, 1))
        # 所有端口都 down：双工与光功率整体缺失，[SUMMARY] 给出的原因必须是 link 规则
        device = h3c_device("floor")
        device["tables"][IF_OPER]["67"] = "INTEGER: 2"
        _records, text, _result = self.run_script(device, log_level="DEBUG")
        summary = [line for line in text.splitlines() if line.startswith("[SUMMARY] 未输出")]
        self.assertTrue(any("双工状态：只对 link up 的端口输出" in line and "m_port_duplex_status" in line for line in summary), summary)
        self.assertTrue(any("光功率：只对 link up 的端口输出" in line and "m_port_rx_power" in line for line in summary), summary)
        self.assertIn("2 个 link 非 up 的端口有读数但未输出", "\n".join(summary))

    def test_oper_status_code_and_state_are_two_metrics(self):
        """1.4.2：端口运行状态码（m_port_oper_status，数值）与对应的实际状态（m_port_oper_state，文本）分别采集。

        两个指标按端口同行输出：有状态码的端口都有实际状态，没有状态码的端口都没有；告警规则继续用状态码。
        """
        records, text, result = self.run_script(h3c_device())
        self.assertEqual(result.returncode, 0)
        table = values(records)
        self.assertEqual((self.port(table, "m_port_oper_status"), self.port(table, "m_port_oper_state")), (1.0, u"up"))
        down = (("ip", DEVICE_IP), ("port_name", "GigabitEthernet1/0/2"))
        self.assertEqual((table[("m_port_oper_status", down)], table[("m_port_oper_state", down)]), (2.0, u"down"))
        self.assertEqual(table[("m_port_oper_state", (("ip", DEVICE_IP), ("port_name", "LoopBack0")))], u"up")
        self.assertEqual(sorted(pick(table, "m_port_oper_state")), [u"down", u"up", u"up"])
        self.assertEqual(set(dims for (key, dims) in table if key == "m_port_oper_state"),
                         set(dims for (key, dims) in table if key == "m_port_oper_status"))
        self.assertNotIn("Vlan-interface1", [dims[1][1] for (key, dims) in table if key == "m_port_oper_state"])
        # 两个文本指标之外全是数值；实际状态原样输出（不转成 \uXXXX）
        self.assertTrue(all(isinstance(value, float) for (key, _dims), value in table.items()
                            if key not in ("m_port_oper_state", "m_port_power_state")))
        self.assertEqual(self.port(table, "m_port_power_state"), u"normal")          # 收 -5.2、发 -4.8 dBm 都在正常范围
        self.assertIn('"up"', text)
        self.assertNotIn("COLLECT_ERROR", text)

    def test_oper_state_text_mapping(self):
        """标准枚举 1~7 各有对应的实际状态；标准之外的取值记 other(<码>)；非整数状态码不产出实际状态。"""
        m = module()
        self.assertEqual([m.oper_state_text(code) for code in (1, 2, 3, 4, 5, 6, 7)],
                         [u"up", u"down", u"testing", u"unknown", u"dormant", u"notPresent", u"lowerLayerDown"])
        self.assertEqual((m.oper_state_text(9), m.oper_state_text(0), m.oper_state_text(-1)), (u"other(9)", u"other(0)", u"other(-1)"))
        for bad in (None, "", "x", float("nan"), float("inf"), float("-inf"), 1.5):
            self.assertEqual(m.oper_state_text(bad), None, bad)
        # 设备回 7（lowerLayerDown）或标准之外的值时，状态码与实际状态照常成对输出
        device = h3c_device()
        device["tables"][IF_OPER]["67"], device["tables"][IF_OPER]["68"] = "INTEGER: 7", "INTEGER: 42"
        records, _text, result = self.run_script(device)
        self.assertEqual(result.returncode, 0)
        table = values(records)
        self.assertEqual((self.port(table, "m_port_oper_status"), self.port(table, "m_port_oper_state")), (7.0, u"lowerLayerDown"))
        self.assertEqual((self.port(table, "m_port_oper_status", "1/0/2"), self.port(table, "m_port_oper_state", "1/0/2")),
                         (42.0, u"other(42)"))

    def test_oper_state_absent_when_oper_status_missing(self):
        """状态码取不到的端口不输出实际状态（两个指标必须成对），其余端口的实际状态不受影响。"""
        device = h3c_device()
        del device["tables"][IF_OPER]["67"]
        records, _text, result = self.run_script(device)
        self.assertEqual(result.returncode, 0)
        table = values(records)
        self.assertNotIn(("m_port_oper_status", PORT_DIMS), table)
        self.assertNotIn(("m_port_oper_state", PORT_DIMS), table)
        self.assertEqual(self.port(table, "m_port_oper_state", "1/0/2"), u"down")

    def test_sanitize_keeps_text_only_for_string_metrics(self):
        """输出清洗：文本指标只保留非空字符串；其它指标里的非数值照旧丢弃（不会因为放行文本而漏网）。"""
        m = module()
        ip = "192.0.2.10"
        rows = [
            {"dims": {"ip": ip, "port_name": "p1"},
             "vals": {"m_port_oper_state": u"up", "m_port_oper_status": 2.0, "m_port_in_bytes": "12.5", "m_port_tx_power": "bad",
                      "m_port_power_state": u"low_warning"}},                                 # v1.4.5：光功率状态也是文本指标
            {"dims": {"ip": ip, "port_name": "p2"}, "vals": {"m_port_oper_state": u"   "}},     # 空白：丢弃，整行没有指标则不输出
            {"dims": {"ip": ip, "port_name": "p3"}, "vals": {"m_port_oper_state": 3.0}},          # 非字符串：丢弃
            {"dims": {"ip": ip, "port_name": "p4"}, "vals": {"m_port_rx_power": u"-36.95"}},     # 数值指标里的数字文本仍按数值收
            {"dims": {"ip": ip, "port_name": "p5"}, "vals": {"m_uptime": u"abc"}},               # 数值指标里的非数字文本丢弃
        ]
        self.assertEqual(m.sanitize_records(rows), [
            {"dims": {"ip": ip, "port_name": "p1"}, "vals": {"m_port_oper_status": 2.0, "m_port_in_bytes": 12.5, "m_port_oper_state": u"up",
                                                               "m_port_power_state": u"low_warning"}},
            {"dims": {"ip": ip, "port_name": "p4"}, "vals": {"m_port_rx_power": -36.95}},
        ])

    def test_debug_mentions_oper_state(self):
        """DEBUG：状态码与实际状态同时输出时摘要不把它们列为缺失。"""
        _records, text, result = self.run_script(h3c_device(), log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        self.assertIn("[SUMMARY] 未输出 0 项", text)

    def test_huawei_device(self):
        records, _text, _result = self.run_script(huawei_device())
        table = values(records)
        self.assertEqual(table[("m_uptime", IP_DIMS)], 3153600.0)      # snmpEngineTime 缺失 → sysUpTime × 0.01
        self.assertNotIn(("m_stp_topchanges", IP_DIMS), table)          # 设备不支持 STP 时不输出
        self.assertEqual(pick(table, "snmp.netware.cpu_utilization"), [8.0])
        self.assertEqual(pick(table, "snmp.netware.temperature_val"), [])          # 0℃ 占位仍按无传感器处理
        self.assertEqual(pick(table, "snmp.netware.fan_status"), [1.0])
        self.assertEqual(pick(table, "snmp.netware.power_status"), [1.0])
        self.assertEqual(self.port(table, "m_port_rx_power"), 2.5)
        self.assertEqual(self.port(table, "m_port_tx_power"), 2.45)
        self.assertEqual(self.port(table, "m_port_power_state"), u"normal")
        self.assertTrue(self.port(table, "m_port_in_utilization") > 0)

    def test_generic_device_uses_32bit_counters(self):
        """非知名品牌：无设备级指标、无光功率；64 位表为空时回退 32 位表，速率照常计算。"""
        device = base_device("Juniper Networks, Inc. ex4200", {}, hc=False)
        records, _text, result = self.run_script(device)
        table = values(records)
        self.assertEqual(result.returncode, 0)
        self.assertEqual([key for (key, _dims) in table if key.startswith("snmp.netware.")], [])
        self.assertEqual(sorted(set(key for (key, _dims) in table if "power" in key)), [])
        self.assertEqual(self.port(table, "m_port_in_bytes"), 1000000.0)
        self.assertTrue(self.port(table, "m_port_in_utilization") > 0)
        self.assertEqual(self.calls("snmpwalk", IF_IN_OCT32)[0]["cmd"], "snmpwalk")
        self.assertEqual(table[("snmp_available", IP_DIMS)], 1.0)

    def test_cisco_device_has_no_optical(self):
        records, _text, _result = self.run_script(cisco_device())
        table = values(records)
        self.assertEqual(pick(table, "snmp.netware.memory_used"), [400.0])
        self.assertEqual(pick(table, "snmp.netware.memory_free"), [600.0])
        self.assertEqual(pick(table, "snmp.netware.memory_utilization"), [40.0])
        self.assertEqual(pick(table, "snmp.netware.temperature_status"), [1.0])
        self.assertEqual(pick(table, "m_port_rx_power") + pick(table, "m_port_tx_power"), [])
        self.assertEqual(self.port(table, "m_port_duplex_status"), 3.0)

    def test_snmp_unreachable_outputs_reachability_only(self):
        """SNMP 前置检查失败：非 DEBUG 下仍是纯 JSON，只给 snmp_available=0 与 Ping，且不再发后续命令。"""
        records, text, result = self.run_script(h3c_device(), mode="timeout")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("COLLECT_ERROR", text)
        self.assertEqual(json.loads(text), records)
        self.assertEqual(records, [{"dims": {"ip": DEVICE_IP}, "vals": {"snmp_available": 0.0, "ping_available": 1.0,
                                                                         "ping_packet_loss_pct": 0.0, "ping_rtt_avg_ms": 0.483}}])
        self.assertEqual(len(self.calls("snmpget")), 1)
        self.assertEqual(self.calls("snmpwalk"), [])

    def test_snmp_precheck_no_such_object(self):
        records, _text, _result = self.run_script(h3c_device(), mode="nosuch")
        self.assertEqual(records[0]["vals"]["snmp_available"], 0.0)
        self.assertEqual(len(records), 1)

    def test_ping_down_outputs_available_only(self):
        records, _text, _result = self.run_script(h3c_device(), ping="down")
        table = values(records)
        self.assertEqual(table[("ping_available", IP_DIMS)], 0.0)
        self.assertEqual(pick(table, "ping_packet_loss_pct"), [])
        self.assertEqual(pick(table, "ping_rtt_avg_ms"), [])
        self.assertEqual(table[("snmp_available", IP_DIMS)], 1.0)                  # ICMP 不通不影响 SNMP 指标
        self.assertEqual(self.port(table, "m_port_speed_mbps"), 1000.0)

    def test_ping_partial_loss_keeps_available(self):
        """与 Zabbix icmpping 一致：收到回应即记可达，丢包率单独告警。"""
        table = values(self.run_script(h3c_device(), ping="loss")[0])
        self.assertEqual(table[("ping_available", IP_DIMS)], 1.0)
        self.assertEqual(table[("ping_packet_loss_pct", IP_DIMS)], 33.0)
        self.assertEqual(table[("ping_rtt_avg_ms", IP_DIMS)], 0.485)

    def test_ping_unavailable_keeps_other_metrics(self):
        records, _text, result = self.run_script(h3c_device(), with_ping=False)
        table = values(records)
        self.assertEqual(result.returncode, 0)
        self.assertEqual([key for (key, _dims) in table if key.startswith("ping_")], [])
        self.assertEqual(table[("snmp_available", IP_DIMS)], 1.0)
        self.assertEqual(table[("m_uptime", IP_DIMS)], 86400.0)
        self.assertEqual(self.port(table, "m_port_speed_mbps"), 1000.0)

    def test_ping_unparseable_output(self):
        table = values(self.run_script(h3c_device(), ping="garbage")[0])
        self.assertEqual([key for (key, _dims) in table if key.startswith("ping_")], [])
        self.assertEqual(table[("snmp_available", IP_DIMS)], 1.0)

    def test_snmp_command_missing(self):
        """执行节点没有 net-snmp：等同 SNMP 不可达，退出码 0，输出可被解析。"""
        os.remove(str(self.bin / "snmpget"))
        os.remove(str(self.bin / "snmpwalk"))
        records, text, result = self.run_script(h3c_device())
        self.assertEqual(result.returncode, 0)
        self.assertEqual(records[0]["vals"]["snmp_available"], 0.0)
        self.assertNotIn("COLLECT_ERROR", text)


# ===========================================================================
# DEBUG 诊断协议与顶层错误
# ===========================================================================
class RouterMonitorDebugProtocolTest(RouterRunMixin, unittest.TestCase):
    def test_debug_success_protocol(self):
        plain, _text, _result = self.run_script(h3c_device())
        records, text, result = self.run_script(h3c_device(), log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        self.assertTrue(text.startswith("COLLECT_ERROR:\n"))
        verdict = [line for line in text.splitlines() if line.startswith("[VERDICT]")]
        self.assertEqual(len(verdict), 3)
        self.assertIn("采集成功", verdict[0])
        self.assertIn(DEVICE_IP, verdict[0])
        self.assertIn("品牌 H3C", verdict[0])
        self.assertIn("Ping 可达", text)
        rate_keys = set(module().RATE_SPECS and [key for _n, _c, rate, util, _f in module().RATE_SPECS for key in (rate, util) if key])
        # DEBUG 尾部 JSON 与非 DEBUG 输出一致（速率类指标随两次运行的采样间隔略有浮动，只比对其余指标和指标集合）
        self.assertEqual(strip_rates(records, rate_keys), strip_rates(plain, rate_keys))
        self.assertEqual(sorted(set((key, dims) for row in records for key, dims in [(k, tuple(sorted(row["dims"].items()))) for k in row["vals"]])),
                         sorted(set((key, dims) for row in plain for key, dims in [(k, tuple(sorted(row["dims"].items()))) for k in row["vals"]])))
        self.assertIn("[DIAGNOSIS] 未发现问题。", text)
        traces = [line for line in text.splitlines() if line.startswith("[TRACE] ")]
        self.assertGreaterEqual(len(traces), 12)
        for needle in ("前置检查", "品牌探测", "端口补充指标", "二次采样", "snmpEngineTime", "STP"):
            self.assertTrue(any(needle in line for line in traces), needle)
        self.assertTrue(any(any(ord(ch) > 127 for ch in line) for line in traces))   # TRACE 是可读中文，不是 \uXXXX
        self.assertFalse(any("\\u" in line for line in traces))
        # 每条 SNMP 命令与 ping 都有 [OUTPUT] 块，块数与桩收到的调用数一致
        outputs = [line for line in text.splitlines() if line.startswith("[OUTPUT] <<< ")]
        self.assertEqual(len(outputs), len(self.calls()) + 1)      # SNMP 命令各一块 + ping 一块
        self.assertTrue(any(line.startswith("[OUTPUT] <<< PING ") for line in outputs))
        self.assertTrue(any("| .%s.67 = " % IF_NAME in line for line in text.splitlines()))   # 原始输出逐行可见
        # [DEBUG] 行都是合法 JSON，且中文没有被二次转义
        debug_lines = [line for line in text.splitlines() if line.startswith("[DEBUG] ")]
        self.assertGreaterEqual(len(debug_lines), 10)
        for line in debug_lines:
            json.loads(line[len("[DEBUG] "):])
            self.assertNotIn('\\\\u', line)
        summary = [line for line in text.splitlines() if line.startswith("[SUMMARY]")]
        self.assertTrue(summary[0].startswith("[SUMMARY] version=%s " % VERSION))
        self.assertIn("metrics=%d/%d" % (len(set(k for r in records for k in r["vals"])), len(module().expected_metrics("h3c"))), summary[0])
        self.assertTrue(any(line.startswith("[SUMMARY] 未输出 0 项") for line in summary))       # H3C 样例应输出指标全部输出时也要有明确一行

    def test_debug_diagnosis_for_ping_down(self):
        _records, text, _result = self.run_script(h3c_device(), ping="down", log_level="DEBUG")
        block = text.split("\n[TRACE]", 1)[0]
        self.assertIn("[VERDICT]", block)
        self.assertIn("[DIAGNOSIS] 1. [WARN] PING_DOWN", block)
        self.assertIn("[DIAGNOSIS]    症状: Ping 全部丢包", block)
        self.assertIn("[DIAGNOSIS]    原因: ", block)
        self.assertIn("ping -c 3 -W 2 %s" % DEVICE_IP, block)                     # 处理步骤可以照着执行
        self.assertLess(text.index("[VERDICT]"), text.index("[DIAGNOSIS]"))      # 结论在前、诊断其次

    def test_debug_diagnosis_for_snmp_unreachable(self):
        for mode, code in (("timeout", "SNMP_UNREACHABLE"), ("nosuch", "SNMP_UNREACHABLE")):
            _records, text, _result = self.run_script(h3c_device(), mode=mode, log_level="DEBUG")
            block = text.split("\n[TRACE]", 1)[0]
            self.assertIn("[VERDICT] 采集失败", block)
            self.assertIn("[DIAGNOSIS] 1. [ERROR] %s" % code, block)
            self.assertIn("[DIAGNOSIS]    处理: ", block)
            self.assertIn("METRICS:\n", text)

    def test_debug_never_leaks_credentials(self):
        params = {"version": "3", "username": "v3user", "auth_key": "AUTHSECRET123", "auth_protocol": "SHA",
                  "priv_key": "PRIVSECRET456", "priv_protocol": "AES"}
        _records, text, _result = self.run_script(h3c_device(), log_level="DEBUG", **params)
        stderr_text = _result.stderr.decode("utf-8")
        for secret in (COMMUNITY, "AUTHSECRET123", "PRIVSECRET456"):
            self.assertNotIn(secret, text)
            self.assertNotIn(secret, stderr_text)
        self.assertIn("-u v3user", text)                                          # 用户名不是密钥，保留
        self.assertIn("-A ***", text)
        self.assertIn("-X ***", text)

    def test_default_level_stays_pure_json(self):
        for kwargs in ({}, {"ping": "down"}, {"mode": "timeout"}, {"with_ping": False}, {"sampleInterval": 0}):
            records, text, result = self.run_script(h3c_device(), **kwargs)
            self.assertEqual(result.returncode, 0)
            self.assertNotIn("COLLECT_ERROR", text)
            self.assertEqual(json.loads(text), records)
            self.assertTrue(all(set(row) == {"dims", "vals"} for row in records))

    def test_fatal_param_error(self):
        for bad, fix in (("port", "port 改成 1~65535"), ("sampleInterval", "sampleInterval 改成 0~300"), ("pingCount", "pingCount 改成 1~10")):
            _records, text, result = self.run_script(h3c_device(), **{bad: "abc"})
            self.assertEqual(result.returncode, 0)
            self.assertTrue(text.startswith("COLLECT_ERROR:\n"))
            self.assertIn("[ERROR] [main] collection aborted: ConfigError", text)
            self.assertIn("Traceback (most recent call last)", text)
            self.assertIn("build_config", text)                                   # 函数标记，定位得到行
            self.assertIn(fix, text)
            self.assertIn("[DIAGNOSIS]    处理: ", text)

    def test_missing_ip_is_fatal(self):
        env = {"PATH": str(self.bin), "PYTHONDONTWRITEBYTECODE": "1", "EASYOPS_COLLECTOR_ip": "$.ip"}
        result = subprocess.run([PYTHON2 or sys.executable, str(SOURCE)], env=env, capture_output=True)
        text = result.stdout.decode("utf-8")
        self.assertEqual(result.returncode, 0)
        self.assertIn("COLLECT_ERROR:", text)
        self.assertIn("缺少有效的设备 IP", text)

    def test_null_port_defaults_to_161(self):
        """平台对未配置的端口会注入 null 字面量：按 161 处理而不是崩溃。"""
        records, text, _result = self.run_script(h3c_device(), port="null")
        self.assertNotIn("COLLECT_ERROR", text)
        self.assertEqual(values(records)[("snmp_available", IP_DIMS)], 1.0)


# ===========================================================================
# v1.4.5：端口光功率状态（文本指标，由收、发光功率算出）、光功率表按端口实体编号时经实体名对应到接口、
# 华为表里 -1（未插光模块）的读数不输出
# ===========================================================================
POWER_DIMS_DOWN = (("ip", DEVICE_IP), ("port_name", "GigabitEthernet1/0/2"))
RATE_KEYS = set([key for _n, _c, rate, util, _f in module().RATE_SPECS for key in (rate, util) if key])


class RouterOpticalStateTest(RouterRunMixin, unittest.TestCase):
    def optical_device(self, rx, tx):
        """H3C 样例，1/0/1（up）的光功率改成指定的原始读数（单位 0.01 dBm）；None 表示这张表里没有这个口。"""
        device = h3c_device()
        for oid, raw in ((H3C_RX, rx), (H3C_TX, tx)):
            table = {}
            if raw is not None:
                table["67"] = "Gauge32: %d" % raw
            device["tables"][oid] = table
        return device

    def test_optical_state_follows_optical_power(self):
        """端口光功率状态由同一行的收、发光功率算出；只对 link up 且有读数的端口输出。"""
        for rx, tx, expected in ((-1600, -1300, u"low_alarm"), (-1300, -200, u"low_warning"), (-520, -480, u"normal"),
                                 (320, -200, u"high_warning"), (600, -200, u"high_alarm"), (-1600, None, u"low_alarm"), (None, 600, u"high_alarm")):
            records, text, result = self.run_script(self.optical_device(rx, tx))
            self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
            table = values(records)
            self.assertEqual(table.get(("m_port_power_state", PORT_DIMS)), expected, (rx, tx))
            self.assertEqual(pick(table, "m_port_power_state"), [expected], (rx, tx))           # 只有一个端口有状态
            self.assertNotIn(("m_port_power_state", POWER_DIMS_DOWN), table)                     # 1/0/2 是 down 口
            self.assertNotIn("COLLECT_ERROR", text)
        # 没有光功率读数：没有光功率状态这项指标
        table = values(self.run_script(h3c_device("none"))[0])
        self.assertNotIn("m_port_power_state", [key for key, _dims in table])

    def test_optical_state_levels_and_reference(self):
        """分档边界；脚本内嵌的门限、分档函数与共用的参考定义 scripts/optical_state.py 一致。"""
        m = module()
        level = m.optical_level
        self.assertEqual([level(value) for value in (-40.0, -15.01, -15.0, -12.01, -12.0, 0.0, 3.0, 3.01, 5.0, 5.01)],
                         [u"low_alarm", u"low_alarm", u"low_warning", u"low_warning", u"normal", u"normal", u"normal",
                          u"high_warning", u"high_warning", u"high_alarm"])
        self.assertIsNone(level(None))
        state = m.optical_state
        self.assertIsNone(state(None, None))
        self.assertEqual(state(-15.0, None), u"low_warning")               # 只有一个方向有读数时按它算
        self.assertEqual(state(-13.0, -16.0), u"low_alarm")                # 过低比偏低严重
        self.assertEqual(state(-13.0, 3.5), u"low_warning")                # 偏低、偏高同为预警级，取先出现的方向（接收）
        reference = load_module("optical_state_reference", BASE / "scripts/optical_state.py")
        self.assertEqual((m.OPTICAL_LOW_ALARM, m.OPTICAL_LOW_WARNING, m.OPTICAL_HIGH_WARNING, m.OPTICAL_HIGH_ALARM),
                         (-15.0, -12.0, 3.0, 5.0))
        self.assertEqual(reference.THRESHOLDS, {"low_alarm": m.OPTICAL_LOW_ALARM, "low_warning": m.OPTICAL_LOW_WARNING,
                                                "high_warning": m.OPTICAL_HIGH_WARNING, "high_alarm": m.OPTICAL_HIGH_ALARM})
        self.assertEqual((reference.ORDER, reference.TEXT), (m.OPTICAL_STATE_ORDER, m.OPTICAL_STATE_TEXT))
        grid = [None] + [round(-45 + 0.25 * step, 2) for step in range(0, 241)]          # -45 到 +15，步长 0.25
        for rx in grid:
            self.assertEqual(level(rx), reference.level(rx), rx)
            for tx in grid[::8]:
                self.assertEqual(state(rx, tx), reference.state(rx, tx), (rx, tx))

    def test_entity_indexed_optical_table_is_mapped_by_port_name(self):
        """部分华为机型光功率表的索引是端口实体的索引（16850691 = 25GE1/0/2），与接口索引是两套编号：
        经「实体索引 → 实体名 → 接口名」对应到接口；实体名表只在有读数对不上接口索引时才多读一次。"""
        device = self.optical_device(None, None)
        device["tables"][H3C_RX] = {"16850691": "Gauge32: -182", "285347871": "Gauge32: -4000"}     # 后一个是 down 口
        device["tables"][H3C_TX] = {"16850691": "Gauge32: -250", "285347871": "Gauge32: -2215"}
        device["tables"][ENT_NAME]["16850691"] = 'STRING: "GigabitEthernet1/0/1"'
        device["tables"][ENT_NAME]["285347871"] = 'STRING: "GigabitEthernet1/0/2"'
        records, text, result = self.run_script(device, log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        table = values(records)
        self.assertEqual((self.port(table, "m_port_rx_power"), self.port(table, "m_port_tx_power"), self.port(table, "m_port_power_state")),
                         (-1.82, -2.5, u"normal"))
        self.assertNotIn(("m_port_rx_power", POWER_DIMS_DOWN), table)                         # 非 up 端口不输出
        self.assertEqual(len(self.calls("snmpwalk", ENT_NAME)), 3)                            # 设备级、风扇电源各一次 + 对应光功率一次
        self.assertIn(u"2 行光功率读数的表索引不是接口索引，经实体名对应到接口", text)
        # 表索引就是接口索引的设备：不多读实体名表
        self.run_script(h3c_device())
        self.assertEqual(len(self.calls("snmpwalk", ENT_NAME)), 2)
        # 实体名在接口表里找不到对应端口：读数不输出，并说明对不到几行
        device["tables"][ENT_NAME]["16850691"] = 'STRING: "XGigabitEthernet0/0/9"'
        device["tables"][ENT_NAME]["285347871"] = 'STRING: "XGigabitEthernet0/0/10"'
        records, text, _result = self.run_script(device, log_level="DEBUG")
        table = values(records)
        for key in ("m_port_rx_power", "m_port_tx_power", "m_port_power_state"):
            self.assertNotIn(key, [one for one, _dims in table], key)
        self.assertIn(u"2 行光功率读数对不到接口上", text)
        self.assertIn(u"光模块表有 2 行读数，但都对不到接口上", text)

    def test_huawei_minus_one_rows_are_not_optical_power(self):
        """华为光功率表里 -1 是「未插光模块 / 该端口不支持」：即使端口 link up 也不输出 -0.01 dBm，也不算状态。"""
        device = huawei_device()
        device["tables"][HW_RX] = {"67": "Gauge32: -1"}
        device["tables"][HW_TX] = {"67": "Gauge32: -1"}
        records, text, result = self.run_script(device, log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        table = values(records)
        for key in ("m_port_rx_power", "m_port_tx_power", "m_port_power_state"):
            self.assertNotIn(key, [one for one, _dims in table], key)
        self.assertNotIn("-0.01", text)
        self.assertIn(u"光功率表里 2 行读数是未插光模块的占位值，不输出", text)
        # 同一张表里有效的读数照常输出（发送方向仍只有 -1：按接收方向算状态）
        device["tables"][HW_RX]["67"] = "Gauge32: -520"
        table = values(self.run_script(device)[0])
        self.assertEqual((self.port(table, "m_port_rx_power"), self.port(table, "m_port_power_state")), (-5.2, u"normal"))

    def test_abnormal_optical_power_is_reported_in_debug(self):
        """有端口光功率不在正常范围：DEBUG 的 [DIAGNOSIS] 列出端口、档位、收发读数和处理建议；非 DEBUG 时 stdout 仍是纯 JSON。"""
        records, text, _result = self.run_script(self.optical_device(-1600, -1300), log_level="DEBUG")
        self.assertIn(u"[DIAGNOSIS] 1. [WARN] OPTICAL_ABNORMAL", text)
        self.assertIn(u"症状: 1 个 link up 的端口光功率不在正常范围：GigabitEthernet1/0/1（过低；收 -16.0、发 -13.0 dBm）", text)
        self.assertIn(u"门限：低于 -15 过低、低于 -12 偏低、高于 +3 偏高、高于 +5 过高，dBm", text)
        self.assertIn(u"清洁或更换光纤跳线和光模块", text)
        verdict = [line for line in text.splitlines() if line.startswith("[VERDICT]")]
        self.assertEqual(len(verdict), 3)
        self.assertIn(u"光功率状态：过低 1 个。", verdict[1])
        self.assertIn(u"光功率状态：1 个 link up 的端口有读数——过低 1 个", text)
        summary = [line for line in text.splitlines() if line.startswith(u"[SUMMARY] version=")][0]
        self.assertIn(u"problems=1", summary)                                  # H3C 样例指标全部输出，诊断只有光功率异常这一条
        entries = [line for line in text.splitlines() if line.startswith(u"[DIAGNOSIS] ") and (u"[WARN] " in line or u"[ERROR] " in line)]
        self.assertEqual(entries, [u"[DIAGNOSIS] 1. [WARN] OPTICAL_ABNORMAL"])
        plain, plain_text, result = self.run_script(self.optical_device(-1600, -1300))
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertEqual(strip_rates(plain, RATE_KEYS), strip_rates(records, RATE_KEYS))
        self.assertNotIn(u"OPTICAL_ABNORMAL", plain_text)
        # 都在正常范围时：结论行写各档端口数，诊断里没有光功率异常
        _records, text, _result = self.run_script(h3c_device(), log_level="DEBUG")
        self.assertIn(u"光功率状态：正常 1 个。", [line for line in text.splitlines() if line.startswith("[VERDICT]")][1])
        self.assertNotIn(u"OPTICAL_ABNORMAL", text)

    @unittest.skipUnless(PYTHON2, "未设置 KIT_TEST_PYTHON：跳过真实 Python 2.7 回放")
    def test_python2_replay_matches(self):
        """光功率状态、按端口名对应光功率表在真实 Python 2.7 下与 py3 输出一致。"""
        device = self.optical_device(None, None)
        device["tables"][H3C_RX] = {"16850691": "Gauge32: -182", "285347871": "Gauge32: -4000"}
        device["tables"][H3C_TX] = {"16850691": "Gauge32: -250", "285347871": "Gauge32: -2215"}
        device["tables"][ENT_NAME]["16850691"] = 'STRING: "GigabitEthernet1/0/1"'
        device["tables"][ENT_NAME]["285347871"] = 'STRING: "GigabitEthernet1/0/2"'
        py3, _text, _result = self.run_script(device, log_level="DEBUG", interpreter=sys.executable)
        py2, text, result = self.run_script(device, log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertIn(u"python=2.", text)
        self.assertEqual(strip_rates(py2, RATE_KEYS), strip_rates(py3, RATE_KEYS))
        self.assertEqual(values(py2)[("m_port_power_state", PORT_DIMS)], u"normal")



# ===========================================================================
# v1.4.5：端口光功率状态（文本指标，由收、发光功率算出）、光功率表按端口实体编号时经实体名对应到接口、
# 华为表里 -1（未插光模块）的读数不输出
# ===========================================================================
POWER_DIMS_DOWN = (("ip", DEVICE_IP), ("port_name", "GigabitEthernet1/0/2"))
RATE_KEYS = set([key for _n, _c, rate, util, _f in module().RATE_SPECS for key in (rate, util) if key])


class RouterOpticalStateTest(RouterRunMixin, unittest.TestCase):
    def optical_device(self, rx, tx):
        """H3C 样例，1/0/1（up）的光功率改成指定的原始读数（单位 0.01 dBm）；None 表示这张表里没有这个口。"""
        device = h3c_device()
        for oid, raw in ((H3C_RX, rx), (H3C_TX, tx)):
            table = {}
            if raw is not None:
                table["67"] = "Gauge32: %d" % raw
            device["tables"][oid] = table
        return device

    def test_optical_state_follows_optical_power(self):
        """端口光功率状态由同一行的收、发光功率算出；只对 link up 且有读数的端口输出。"""
        for rx, tx, expected in ((-1600, -1300, u"low_alarm"), (-1300, -200, u"low_warning"), (-520, -480, u"normal"),
                                 (320, -200, u"high_warning"), (600, -200, u"high_alarm"), (-1600, None, u"low_alarm"), (None, 600, u"high_alarm")):
            records, text, result = self.run_script(self.optical_device(rx, tx))
            self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
            table = values(records)
            self.assertEqual(table.get(("m_port_power_state", PORT_DIMS)), expected, (rx, tx))
            self.assertEqual(pick(table, "m_port_power_state"), [expected], (rx, tx))           # 只有一个端口有状态
            self.assertNotIn(("m_port_power_state", POWER_DIMS_DOWN), table)                     # 1/0/2 是 down 口
            self.assertNotIn("COLLECT_ERROR", text)
        # 没有光功率读数：没有光功率状态这项指标
        table = values(self.run_script(h3c_device("none"))[0])
        self.assertNotIn("m_port_power_state", [key for key, _dims in table])

    def test_optical_state_levels_and_reference(self):
        """分档边界；脚本内嵌的门限、分档函数与共用的参考定义 scripts/optical_state.py 一致。"""
        m = module()
        level = m.optical_level
        self.assertEqual([level(value) for value in (-40.0, -15.01, -15.0, -12.01, -12.0, 0.0, 3.0, 3.01, 5.0, 5.01)],
                         [u"low_alarm", u"low_alarm", u"low_warning", u"low_warning", u"normal", u"normal", u"normal",
                          u"high_warning", u"high_warning", u"high_alarm"])
        self.assertIsNone(level(None))
        state = m.optical_state
        self.assertIsNone(state(None, None))
        self.assertEqual(state(-15.0, None), u"low_warning")               # 只有一个方向有读数时按它算
        self.assertEqual(state(-13.0, -16.0), u"low_alarm")                # 过低比偏低严重
        self.assertEqual(state(-13.0, 3.5), u"low_warning")                # 偏低、偏高同为预警级，取先出现的方向（接收）
        reference = load_module("optical_state_reference", BASE / "scripts/optical_state.py")
        self.assertEqual((m.OPTICAL_LOW_ALARM, m.OPTICAL_LOW_WARNING, m.OPTICAL_HIGH_WARNING, m.OPTICAL_HIGH_ALARM),
                         (-15.0, -12.0, 3.0, 5.0))
        self.assertEqual(reference.THRESHOLDS, {"low_alarm": m.OPTICAL_LOW_ALARM, "low_warning": m.OPTICAL_LOW_WARNING,
                                                "high_warning": m.OPTICAL_HIGH_WARNING, "high_alarm": m.OPTICAL_HIGH_ALARM})
        self.assertEqual((reference.ORDER, reference.TEXT), (m.OPTICAL_STATE_ORDER, m.OPTICAL_STATE_TEXT))
        grid = [None] + [round(-45 + 0.25 * step, 2) for step in range(0, 241)]          # -45 到 +15，步长 0.25
        for rx in grid:
            self.assertEqual(level(rx), reference.level(rx), rx)
            for tx in grid[::8]:
                self.assertEqual(state(rx, tx), reference.state(rx, tx), (rx, tx))

    def test_entity_indexed_optical_table_is_mapped_by_port_name(self):
        """部分华为机型光功率表的索引是端口实体的索引（16850691 = 25GE1/0/2），与接口索引是两套编号：
        经「实体索引 → 实体名 → 接口名」对应到接口；实体名表只在有读数对不上接口索引时才多读一次。"""
        device = self.optical_device(None, None)
        device["tables"][H3C_RX] = {"16850691": "Gauge32: -182", "285347871": "Gauge32: -4000"}     # 后一个是 down 口
        device["tables"][H3C_TX] = {"16850691": "Gauge32: -250", "285347871": "Gauge32: -2215"}
        device["tables"][ENT_NAME]["16850691"] = 'STRING: "GigabitEthernet1/0/1"'
        device["tables"][ENT_NAME]["285347871"] = 'STRING: "GigabitEthernet1/0/2"'
        records, text, result = self.run_script(device, log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        table = values(records)
        self.assertEqual((self.port(table, "m_port_rx_power"), self.port(table, "m_port_tx_power"), self.port(table, "m_port_power_state")),
                         (-1.82, -2.5, u"normal"))
        self.assertNotIn(("m_port_rx_power", POWER_DIMS_DOWN), table)                         # 非 up 端口不输出
        self.assertEqual(len(self.calls("snmpwalk", ENT_NAME)), 3)                            # 设备级、风扇电源各一次 + 对应光功率一次
        self.assertIn(u"2 行光功率读数的表索引不是接口索引，经实体名对应到接口", text)
        # 表索引就是接口索引的设备：不多读实体名表
        self.run_script(h3c_device())
        self.assertEqual(len(self.calls("snmpwalk", ENT_NAME)), 2)
        # 实体名在接口表里找不到对应端口：读数不输出，并说明对不到几行
        device["tables"][ENT_NAME]["16850691"] = 'STRING: "XGigabitEthernet0/0/9"'
        device["tables"][ENT_NAME]["285347871"] = 'STRING: "XGigabitEthernet0/0/10"'
        records, text, _result = self.run_script(device, log_level="DEBUG")
        table = values(records)
        for key in ("m_port_rx_power", "m_port_tx_power", "m_port_power_state"):
            self.assertNotIn(key, [one for one, _dims in table], key)
        self.assertIn(u"2 行光功率读数对不到接口上", text)
        self.assertIn(u"光模块表有 2 行读数，但都对不到接口上", text)

    def test_huawei_minus_one_rows_are_not_optical_power(self):
        """华为光功率表里 -1 是「未插光模块 / 该端口不支持」：即使端口 link up 也不输出 -0.01 dBm，也不算状态。"""
        device = huawei_device()
        device["tables"][HW_RX] = {"67": "Gauge32: -1"}
        device["tables"][HW_TX] = {"67": "Gauge32: -1"}
        records, text, result = self.run_script(device, log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        table = values(records)
        for key in ("m_port_rx_power", "m_port_tx_power", "m_port_power_state"):
            self.assertNotIn(key, [one for one, _dims in table], key)
        self.assertNotIn("-0.01", text)
        self.assertIn(u"光功率表里 2 行读数是未插光模块的占位值，不输出", text)
        # 同一张表里有效的读数照常输出（发送方向仍只有 -1：按接收方向算状态）
        device["tables"][HW_RX]["67"] = "Gauge32: -520"
        table = values(self.run_script(device)[0])
        self.assertEqual((self.port(table, "m_port_rx_power"), self.port(table, "m_port_power_state")), (-5.2, u"normal"))

    def test_abnormal_optical_power_is_reported_in_debug(self):
        """有端口光功率不在正常范围：DEBUG 的 [DIAGNOSIS] 列出端口、档位、收发读数和处理建议；非 DEBUG 时 stdout 仍是纯 JSON。"""
        records, text, _result = self.run_script(self.optical_device(-1600, -1300), log_level="DEBUG")
        self.assertIn(u"[DIAGNOSIS] 1. [WARN] OPTICAL_ABNORMAL", text)
        self.assertIn(u"症状: 1 个 link up 的端口光功率不在正常范围：GigabitEthernet1/0/1（过低；收 -16.0、发 -13.0 dBm）", text)
        self.assertIn(u"门限：低于 -15 过低、低于 -12 偏低、高于 +3 偏高、高于 +5 过高，dBm", text)
        self.assertIn(u"清洁或更换光纤跳线和光模块", text)
        verdict = [line for line in text.splitlines() if line.startswith("[VERDICT]")]
        self.assertEqual(len(verdict), 3)
        self.assertIn(u"光功率状态：过低 1 个。", verdict[1])
        self.assertIn(u"光功率状态：1 个 link up 的端口有读数——过低 1 个", text)
        summary = [line for line in text.splitlines() if line.startswith(u"[SUMMARY] version=")][0]
        self.assertIn(u"problems=1", summary)                                  # H3C 样例指标全部输出，诊断只有光功率异常这一条
        entries = [line for line in text.splitlines() if line.startswith(u"[DIAGNOSIS] ") and (u"[WARN] " in line or u"[ERROR] " in line)]
        self.assertEqual(entries, [u"[DIAGNOSIS] 1. [WARN] OPTICAL_ABNORMAL"])
        plain, plain_text, result = self.run_script(self.optical_device(-1600, -1300))
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertEqual(strip_rates(plain, RATE_KEYS), strip_rates(records, RATE_KEYS))
        self.assertNotIn(u"OPTICAL_ABNORMAL", plain_text)
        # 都在正常范围时：结论行写各档端口数，诊断里没有光功率异常
        _records, text, _result = self.run_script(h3c_device(), log_level="DEBUG")
        self.assertIn(u"光功率状态：正常 1 个。", [line for line in text.splitlines() if line.startswith("[VERDICT]")][1])
        self.assertNotIn(u"OPTICAL_ABNORMAL", text)

    @unittest.skipUnless(PYTHON2, "未设置 KIT_TEST_PYTHON：跳过真实 Python 2.7 回放")
    def test_python2_replay_matches(self):
        """光功率状态、按端口名对应光功率表在真实 Python 2.7 下与 py3 输出一致。"""
        device = self.optical_device(None, None)
        device["tables"][H3C_RX] = {"16850691": "Gauge32: -182", "285347871": "Gauge32: -4000"}
        device["tables"][H3C_TX] = {"16850691": "Gauge32: -250", "285347871": "Gauge32: -2215"}
        device["tables"][ENT_NAME]["16850691"] = 'STRING: "GigabitEthernet1/0/1"'
        device["tables"][ENT_NAME]["285347871"] = 'STRING: "GigabitEthernet1/0/2"'
        py3, _text, _result = self.run_script(device, log_level="DEBUG", interpreter=sys.executable)
        py2, text, result = self.run_script(device, log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertIn(u"python=2.", text)
        self.assertEqual(strip_rates(py2, RATE_KEYS), strip_rates(py3, RATE_KEYS))
        self.assertEqual(values(py2)[("m_port_power_state", PORT_DIMS)], u"normal")



@unittest.skipUnless(PYTHON2, "未设置 KIT_TEST_PYTHON：跳过真实 Python 2.7 回放")
class RouterMonitorPython2ReplayTest(RouterRunMixin, unittest.TestCase):
    """同一套回放放到真实 Python 2.7 下跑：静态检查抓不到的文本编码问题在这里暴露。"""

    def test_python2_is_really_python2(self):
        self.assertTrue(PYTHON2 and sys.version_info[0] == 3)                   # 测试本身跑在 py3，被测脚本才用 py2

    def test_python2_h3c_collect_and_debug(self):
        records, text, result = self.run_script(h3c_device(), log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        self.assertTrue(text.startswith("COLLECT_ERROR:\n"))
        table = values(records)
        self.assertEqual(table[("ping_available", IP_DIMS)], 1.0)
        self.assertEqual(table[("m_uptime", IP_DIMS)], 86400.0)
        self.assertEqual(self.port(table, "m_port_rx_power"), -5.2)
        self.assertTrue(self.port(table, "m_port_in_utilization") > 0)
        traces = [line for line in text.splitlines() if line.startswith("[TRACE] ")]
        self.assertGreaterEqual(len(traces), 12)
        self.assertTrue(any(any(ord(ch) > 127 for ch in line) for line in traces))   # py2 下 TRACE 也是可读中文
        self.assertFalse(any("\\u" in line for line in traces))                          # 没有被 unicode_escape 二次转义
        for line in [item for item in text.splitlines() if item.startswith("[DEBUG] ")]:
            json.loads(line[len("[DEBUG] "):])
            self.assertNotIn('\\\\u', line)
        self.assertNotIn(COMMUNITY, text)

    def test_python2_plain_and_failure_paths(self):
        records, text, _result = self.run_script(h3c_device(), ping="loss")
        table = values(records)
        self.assertEqual(table[("ping_packet_loss_pct", IP_DIMS)], 33.0)
        self.assertEqual(table[("ping_rtt_avg_ms", IP_DIMS)], 0.485)
        records, text, _result = self.run_script(huawei_device())
        self.assertEqual(values(records)[("m_uptime", IP_DIMS)], 3153600.0)
        records, text, result = self.run_script(h3c_device(), mode="timeout")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(records[0]["vals"]["snmp_available"], 0.0)
        self.assertNotIn("COLLECT_ERROR", text)
        _records, text, result = self.run_script(h3c_device(), port="abc")
        self.assertEqual(result.returncode, 0)
        self.assertIn("[DIAGNOSIS]    处理: ", text)

    def test_python2_non_ascii_interface_name(self):
        """接口名带中文（UTF-8 字节）时 py2 不抛 UnicodeEncodeError，JSON 输出为 \\uXXXX。"""
        device = h3c_device()
        device["tables"][IF_NAME]["67"] = 'STRING: "GigabitEthernet1/0/1 中文"'
        device["tables"][DUPLEX]["67"] = "INTEGER: 3"
        records, text, result = self.run_script(device, sampleInterval=0)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("COLLECT_ERROR", text)
        names = [row["dims"].get("port_name") for row in records if "port_name" in row["dims"]]
        self.assertIn(u"GigabitEthernet1/0/1 中文", names)
        self.assertIn("\\u4e2d\\u6587", text)                                    # 默认 ensure_ascii


if __name__ == "__main__":
    unittest.main()
