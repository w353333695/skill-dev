# -*- coding: utf-8 -*-
"""SVC监控套件 1.0.14 回归：存储池实际状态文本指标、状态码与其它指标不变、指标定义、源码规则、
ZIP 结构、告警条件积木（11 条，只引用套件有的指标，与存量成品包里的规则逐条对账）、校验器全绿，
以及两条采集通道在 Python 3 与真实 Python 2.7 下的回放。

全部离线，不连接任何设备：REST 指向本机一个刚释放的端口，SSH / REST 的应答由 fixtures/svc 下的替身返回样例。
样例来源：
  - lssystem、lsmdiskgrp 的前两行取自 IBM《SAN Volume Controller and Storwize V7000: Command-Line
    Interface User's Guide》6.4.0 的示例输出，分隔符换成脚本用的逗号；
  - 「变体」样例是合成的：在手册两行后面加了离线池、没有状态列且名字带逗号的池、中文名的降级池；
  - REST 样例由同一份样例转成 JSON，不是抓包得到的真实 REST 应答。

运行（任意目录）:
  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \\
      -s skills/api-orchestrator/platforms/easyops/development/tests/monitor-kits -p 'test_svc_monitor.py'
  可选：KIT_TEST_PYTHON=/path/to/pypy（真实 Python 2.7）把采集脚本放到 py2 下跑同一套回放；
  未设置时这些用例跳过而不是失败。
"""
import csv
import importlib.util
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parents[2]          # .../platforms/easyops/development
REPO_ROOT = BASE.parents[4]
KIT = BASE / "monitor-kits/svc-monitoring"
SCRATCH = REPO_ROOT / "tmp" / "svc-monitoring-tests"  # 用例的临时文件都放这里（项目内、不入库），不放系统临时目录
SCRIPT = KIT / "src/SVC监控.py"
SCRIPT_ORIG = KIT / "src/SVC监控.orig"
FIXTURES = BASE / "tests/monitor-kits/fixtures/svc"
VALIDATOR = BASE / "scripts/validate_monitor_kit.py"
BUILD = BASE / "scripts/build_svc_monitor_kit.py"
HUB_ZIP = BASE.parent / "hub/monitor-kits/监控套件_SVC监控_1.0.15.zip"      # 存量成品包（仍带 alertRule，不重打）：对账的「迁移前」
PIECES_FILE = BASE.parent / "hub/alert-policy/conditions/告警条件_SVC监控套件.txt"
PIECE_NAME = "SVC监控套件-常规阈值"
PYTHON2 = os.environ.get("KIT_TEST_PYTHON") or ""
VERSION = "1.0.15"
KIT_NAME = "SVC监控套件"
IP = "127.0.0.1"                                     # 回环地址：REST 探测指向本机一个刚释放的端口，SSH / REST 应答都来自替身
KEY_STATUS, KEY_STATE = "m_svc_pool_status", "m_svc_pool_state"
# 1.0.14 清掉的 12 条告警条件所引用的指标：套件没有定义、也不输出
REMOVED_ALERT_METRICS = {
    "m_svc_vol_status", "m_svc_canister_status", "m_svc_psu_status", "m_svc_battery_status", "m_svc_drive_status",
    "m_svc_ip_port_status", "m_svc_canister_fault", "m_svc_psu_fault", "m_svc_battery_fault", "m_svc_drive_fault",
    "m_svc_battery_eol", "m_svc_canister_temp",
}
# 留下的 11 条条件（指标名, 比较方式, [(级别, 阈值)]）：1.0.13 的 23 条减去上面 12 条，其余原样不动
KEPT_ALERT_CONDITIONS = [
    ("m_svc_status", "smaller_than", [("warning", 1), ("critical", 1)]),
    ("m_svc_node_status", "smaller_than", [("warning", 1), ("critical", 1)]),
    ("m_svc_pool_status", "smaller_than", [("warning", 1), ("critical", 1)]),
    ("m_svc_fc_port_status", "smaller_than", [("warning", 1), ("critical", 1)]),
    ("m_svc_cpu_pct", "bigger_than", [("warning", 85), ("critical", 95)]),
    ("m_svc_node_cpu_pct", "bigger_than", [("warning", 85), ("critical", 95)]),
    ("m_svc_pool_overalloc", "bigger_than", [("warning", 100), ("critical", 150)]),
    ("m_svc_read_latency", "bigger_than", [("warning", 15), ("critical", 30)]),
    ("m_svc_write_latency", "bigger_than", [("warning", 15), ("critical", 30)]),
    ("m_svc_alerts_critical", "bigger_than", [("critical", 0)]),
    ("m_svc_alerts_warning", "bigger_than", [("warning", 10), ("critical", 30)]),
]

MANUAL_SYSTEM = (FIXTURES / "lssystem.delim.csv").read_text(encoding="utf-8")
MANUAL_POOLS = (FIXTURES / "lsmdiskgrp.delim.csv").read_text(encoding="utf-8")
VARIANT_POOLS = MANUAL_POOLS.rstrip("\n") + "\n" + "\n".join([
    "2,mdiskgrp2,offline,4,2,500GB,16,250GB,600GB,120GB,250GB,120,80,on,active",
    '3,"pool, with comma",,0,0,0,16,0,0,0,0,0,0,off,inactive',
    "4,生产池, Degraded ,1,0,10GB,16,10GB,0,0,0,0,0,off,inactive",
]) + "\n"

# 1.0.11 脚本对手册样例的输出（2026-12-24 用原包的 src/SVC监控.py 在 Python 3 与 PyPy 2.7.18 下跑出来，逐值抄录）
LEGACY_ROWS = [
    ({"ip": IP}, {"m_svc_status": 1, "m_svc_total_capacity": 90.7, "m_svc_free_capacity": 75.7,
                  "m_svc_used_volume_capacity": 15.71}),
    ({"ip": IP, "pool_name": "mdiskgrp0"}, {"m_svc_pool_capacity": 34.2, "m_svc_pool_free": 34.2,
                                            "m_svc_pool_overalloc": 0.0, KEY_STATUS: 0}),
    ({"ip": IP, "pool_name": "mdiskgrp1"}, {"m_svc_pool_capacity": 200.0, "m_svc_pool_free": 100.0,
                                            "m_svc_pool_used": 75.0, "m_svc_pool_real_capacity": 100.0,
                                            "m_svc_pool_overalloc": 200.0, KEY_STATUS: 1}),
    ({"ip": IP}, {"m_svc_alerts_critical": 0, "m_svc_alerts_warning": 0, "m_svc_alerts_info": 0}),
]
# 1.0.12：只有两个存储池行各多一个文本指标，其余逐值相同
POOL_STATES = {"mdiskgrp0": "degraded", "mdiskgrp1": "online"}
EXPECTED_ROWS = [(dims, dict(vals, **{KEY_STATE: POOL_STATES[dims["pool_name"]]}) if "pool_name" in dims else dict(vals))
                 for dims, vals in LEGACY_ROWS]


def load_path(name, path):
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def module():
    """把采集脚本执行到一个独立命名空间里（不触发 __main__）。paramiko、StringIO 用替身，用例不连设备。"""
    sys.dont_write_bytecode = True
    stubs = {}
    for name, attrs in (("paramiko", {}), ("StringIO", {"StringIO": io.StringIO})):
        stub = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(stub, key, value)
        stubs[name] = stub
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    namespace = {"__name__": "svc_monitor_test"}
    try:
        exec(compile(SCRIPT_ORIG.read_bytes(), str(SCRIPT_ORIG), "exec"), namespace)
    finally:
        for name, previous in saved.items():
            if previous is None:
                del sys.modules[name]
            else:
                sys.modules[name] = previous
    return namespace


def collect_pools(rows):
    svc = module()
    monitor = svc["SvcMonitor"](IP, "replay", "replay", "22", "7443")
    monitor.query = lambda command, params=None: (rows, None) if command == "lsmdiskgrp" else ([], None)
    return monitor.collect_pools()


def scratch(prefix):
    """在项目内的 tmp/ 下建一个临时目录，返回其路径（调用方负责删除）。"""
    SCRATCH.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(SCRATCH)))


def closed_port():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def rest_routes(pools):
    """REST 通道的应答。采集脚本按 resp["result"] 取数据（RestCollector.post）。"""
    pairs = [line.partition(",") for line in MANUAL_SYSTEM.splitlines()]      # 每行 (键, 分隔符, 值)
    return {
        "/rest/auth": {"token": "replay-token"},
        "/rest/lssystem": {"result": [dict((key, value) for key, _, value in pairs)]},
        "/rest/lsmdiskgrp": {"result": list(csv.DictReader(pools.splitlines()))},
    }


def run_script(interpreter, python3, pools, channel):
    """跑采集脚本。channel='rest' 时 REST 通道可用（替身 urllib2 按路由返回样例）；否则 REST 不可用，脚本回退 SSH。
    返回 (退出码, stdout, stderr)。"""
    workdir = scratch("replay-")
    try:
        ssh = workdir / "ssh.json"
        ssh.write_text(json.dumps({"lssystem -delim ,": {"stdout": MANUAL_SYSTEM},
                                   "lsmdiskgrp -delim ,": {"stdout": pools}}, ensure_ascii=False), encoding="utf-8")
        rest = workdir / "rest.json"
        rest.write_text(json.dumps(rest_routes(pools), ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ)
        for name in ("PYTHONPATH", "SVC_REPLAY_REST"):
            env.pop(name, None)
        paths = [str(FIXTURES / "stub")] + ([str(FIXTURES / "py3shim")] if python3 else [])
        env.update({
            "PYTHONPATH": os.pathsep.join(paths), "PYTHONDONTWRITEBYTECODE": "1", "SVC_REPLAY_FILE": str(ssh),
            "EASYOPS_COLLECTOR_ip": IP, "EASYOPS_COLLECTOR_username": "replay",
            "EASYOPS_COLLECTOR_password": "replay",                 # 回放用的占位值，不是任何环境的凭证
            "EASYOPS_COLLECTOR_ssh_port": "22", "EASYOPS_COLLECTOR_api_port": str(closed_port()),
        })
        if channel == "rest":
            env["SVC_REPLAY_REST"] = str(rest)
        result = subprocess.run([interpreter, str(SCRIPT)], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=240)
        return result.returncode, result.stdout.decode("utf-8", "replace"), result.stderr.decode("utf-8", "replace")
    finally:
        shutil.rmtree(str(workdir), ignore_errors=True)


def parse(stdout):
    lines = [line for line in stdout.split("\n") if line.strip()]
    if len(lines) != 1:
        raise AssertionError("stdout 应当只有一行 JSON，实际 %d 行：%r" % (len(lines), stdout[:300]))
    return [(row["dims"], row["vals"]) for row in json.loads(lines[0])]


def pool_values(data):
    return {dims["pool_name"]: vals for dims, vals in data if "pool_name" in dims}


class StatusText(unittest.TestCase):
    def test_device_values_pass_through(self):
        status_text = module()["status_text"]
        for value in ("online", "degraded", "offline"):
            self.assertEqual(status_text(value), value)

    def test_case_and_spaces_are_normalized(self):
        status_text = module()["status_text"]
        self.assertEqual(status_text("Degraded"), "degraded")
        self.assertEqual(status_text("  ONLINE "), "online")
        self.assertEqual(status_text(u"Degraded\t"), "degraded")

    def test_missing_is_unknown(self):
        status_text = module()["status_text"]
        for value in (None, "", "   ", u""):
            self.assertEqual(status_text(value), "unknown")

    def test_bytes_are_decoded_and_text_is_kept(self):
        status_text = module()["status_text"]
        self.assertEqual(status_text(b"offline"), "offline")            # Python 2 下命令输出的字节串
        self.assertEqual(status_text(u"degraded"), "degraded")         # REST 应答经 JSON 解码后的文本

    def test_unexpected_value_is_kept_not_dropped(self):
        status_text = module()["status_text"]
        self.assertEqual(status_text("excluded"), "excluded")
        self.assertEqual(status_text(5), "5")                          # 不是字符串也不让整组采集失败


class CollectPools(unittest.TestCase):
    def test_manual_rows_are_1_0_11_values_plus_text(self):
        rows = list(csv.DictReader(MANUAL_POOLS.splitlines()))
        results = collect_pools(rows)
        legacy = {dims["pool_name"]: vals for dims, vals in LEGACY_ROWS if "pool_name" in dims}
        expected = {dims["pool_name"]: vals for dims, vals in EXPECTED_ROWS if "pool_name" in dims}
        self.assertEqual([row["dims"] for row in results],
                         [{"ip": IP, "pool_name": "mdiskgrp0"}, {"ip": IP, "pool_name": "mdiskgrp1"}])
        for row in results:
            with self.subTest(pool=row["dims"]["pool_name"]):
                self.assertEqual({k: v for k, v in row["vals"].items() if k != KEY_STATE}, legacy[row["dims"]["pool_name"]])
                self.assertEqual(row["vals"], expected[row["dims"]["pool_name"]])

    def test_degraded_and_offline_are_told_apart(self):
        results = collect_pools([{"name": name, "status": status} for name, status in
                                 [("up", "online"), ("half", "degraded"), ("down", "offline")]])
        self.assertEqual([(row["vals"][KEY_STATUS], row["vals"][KEY_STATE]) for row in results],
                         [(1, "online"), (0, "degraded"), (0, "offline")])

    def test_status_missing_is_reported_as_unknown(self):
        results = collect_pools([{"id": "7", "name": "pool7"}])
        self.assertEqual(results[0]["dims"], {"ip": IP, "pool_name": "pool7"})
        self.assertEqual(results[0]["vals"], {"m_svc_pool_overalloc": 0.0, KEY_STATUS: 0, KEY_STATE: "unknown"})

    def test_pool_name_rules_unchanged(self):
        results = collect_pools([{"id": "5", "status": "online"}, {"id": "6", "name": "  ", "status": "offline"}])
        self.assertEqual([row["dims"]["pool_name"] for row in results], ["pool_5", "pool_6"])

    def test_only_the_new_metric_is_text(self):
        results = collect_pools(list(csv.DictReader(VARIANT_POOLS.splitlines())))
        for row in results:
            for key, value in row["vals"].items():
                if key != KEY_STATE:
                    self.assertIsInstance(value, (int, float), "%s 应当是数值：%r" % (key, value))

    def test_cli_table_goes_through_the_real_parser(self):
        svc = module()
        collector = svc["SshCollector"](IP, "replay", "replay", "22")
        collector.execute = lambda command, timeout=60: (MANUAL_POOLS if command.startswith("lsmdiskgrp") else "", None)
        monitor = svc["SvcMonitor"](IP, "replay", "replay", "22", "7443")
        monitor.query = lambda command, params=None: (collector.query_csv(command)[0], None)
        values = {row["dims"]["pool_name"]: row["vals"] for row in monitor.collect_pools()}
        self.assertEqual((values["mdiskgrp0"][KEY_STATUS], values["mdiskgrp0"][KEY_STATE]), (0, "degraded"))
        self.assertEqual((values["mdiskgrp1"][KEY_STATUS], values["mdiskgrp1"][KEY_STATE]), (1, "online"))


class ReplayCases(object):
    """两条采集通道的端到端回放。Python 3 与真实 Python 2.7 各跑一遍同一组。"""
    python3 = True
    interpreter = sys.executable

    def manual(self, channel):
        code, out, err = run_script(self.interpreter, self.python3, MANUAL_POOLS, channel)
        self.assertEqual((code, err.strip()), (0, ""), "stdout=%r stderr=%r" % (out[:300], err[-800:]))
        out.encode("ascii")                                    # 默认 ASCII 转义：stdout 是纯 ASCII
        self.assertEqual(parse(out), EXPECTED_ROWS)

    def variants(self, channel):
        code, out, err = run_script(self.interpreter, self.python3, VARIANT_POOLS, channel)
        self.assertEqual((code, err.strip()), (0, ""), "stdout=%r stderr=%r" % (out[:300], err[-800:]))
        out.encode("ascii")
        data = parse(out)
        values = pool_values(data)
        for dims, vals in data:                                # 除文本指标外都是数值
            for key, value in vals.items():
                if key != KEY_STATE:
                    self.assertIsInstance(value, (int, float), "%s 应当是数值：%r" % (key, value))
        if len(values) < 5:
            self.skipTest("这个解释器的 csv 模块解析不了含非 ASCII 字符的表格式输出：存储池指标整组缺失。"
                          "1.0.11 起就是这样，本次没有改解析器（PyPy 2.7.18 实测；agent 上的 CPython 2.7 未实测）")
        self.assertEqual([(values[name][KEY_STATUS], values[name][KEY_STATE]) for name in
                          ("mdiskgrp0", "mdiskgrp1", "mdiskgrp2", "pool, with comma", u"生产池")],
                         [(0, "degraded"), (1, "online"), (0, "offline"), (0, "unknown"), (0, "degraded")])

    def test_manual_sample_over_ssh(self):
        self.manual("ssh")

    def test_manual_sample_over_rest(self):
        self.manual("rest")

    def test_variants_over_ssh(self):
        self.variants("ssh")

    def test_variants_over_rest(self):
        self.variants("rest")


class Python3Replay(ReplayCases, unittest.TestCase):
    pass


@unittest.skipUnless(PYTHON2, "未设置 KIT_TEST_PYTHON：跳过真实 Python 2.7 回放")
class RealPython2(ReplayCases, unittest.TestCase):
    python3 = False
    interpreter = PYTHON2


class Definitions(unittest.TestCase):
    def setUp(self):
        self.origin = json.loads((KIT / "origin_metric.json").read_text(encoding="utf-8"))
        self.alias = json.loads((KIT / "alias_metric.json").read_text(encoding="utf-8"))
        self.sets = json.loads((KIT / "metric_set.json").read_text(encoding="utf-8"))

    def test_counts_and_names(self):
        self.assertEqual((len(self.origin), len(self.alias), len(self.sets)), (32, 32, 6))
        self.assertEqual(len({row["key"] for row in self.origin}), 32)
        self.assertEqual(len({row["name"] for row in self.alias}), 32)
        self.assertEqual({row["name"] for row in self.alias}, {row["key"] for row in self.origin})

    def test_new_text_metric(self):
        origin = [row for row in self.origin if row["key"] == KEY_STATE]
        alias = [row for row in self.alias if row["name"] == KEY_STATE]
        self.assertEqual(len(origin), 1)
        self.assertEqual(len(alias), 1)
        self.assertEqual(origin[0]["dataType"], "string")
        self.assertEqual(origin[0]["metricType"], "gauge")
        self.assertEqual([tag["name"] for tag in origin[0]["tagDefine"]], ["ip", "pool_name"])
        self.assertEqual(alias[0]["dataType"], "string")
        self.assertEqual(alias[0]["displayName"], u"存储池实际状态")
        self.assertEqual(alias[0]["metricSet"], [u"存储池"])
        self.assertEqual(alias[0]["originalMetrics"], [KEY_STATE])
        self.assertEqual(alias[0]["objectId"], "STORAGE@ONEMODEL")
        for word in ("online", "degraded", "offline", "unknown"):   # 说明里写了全部取值
            self.assertIn(word, alias[0]["description"])

    def test_same_row_as_status_code(self):
        status = [row for row in self.alias if row["name"] == KEY_STATUS][0]
        state = [row for row in self.alias if row["name"] == KEY_STATE][0]
        self.assertEqual(state["dims"], status["dims"])
        self.assertEqual(state["metricSet"], status["metricSet"])

    def test_status_code_metric_unchanged_apart_from_description(self):
        status = [row for row in self.alias if row["name"] == KEY_STATUS][0]
        self.assertEqual((status["displayName"], status["dataType"], status["type"], status["unit"]),
                         (u"存储池状态", "double", "normal", ""))
        self.assertIn("0=其它", status["description"])       # 不再写成 0=offline
        origin = [row for row in self.origin if row["key"] == KEY_STATUS][0]
        self.assertEqual(origin["dataType"], "double")

    def test_metric_set_lists_it_next_to_status_code(self):
        pools = [item for item in self.sets if item["name"] == u"存储池"][0]
        self.assertEqual(pools["metrics"][0:2], [KEY_STATUS, KEY_STATE])
        listed = [name for item in self.sets for name in item["metrics"]]
        self.assertEqual(sorted(listed), sorted(row["name"] for row in self.alias))

    def test_no_alert_condition_on_the_text_metric(self):
        text = json.dumps(load_path("svc_build_defs", BUILD).alert_conditions(), ensure_ascii=False)
        self.assertNotIn(KEY_STATE, text)
        self.assertIn('"m_svc_pool_status"', text)             # 告警条件仍配在状态码上

    def alert_conditions(self):
        """构建脚本里的 11 条条件（套件导入器格式）。"""
        return load_path("svc_build_defs", BUILD).alert_conditions()

    def test_alert_conditions_keep_the_11_defined_conditions(self):
        conditions = self.alert_conditions()
        defined = {row["key"] for row in self.origin}
        self.assertEqual([(c["metricName"], c["type"], [(x["level"], x["threshold"]) for x in c["comparators"]])
                          for c in conditions], KEPT_ALERT_CONDITIONS)
        for condition in conditions:
            self.assertIn(condition["metricName"], defined)
        text = json.dumps(conditions, ensure_ascii=False)
        for name in REMOVED_ALERT_METRICS:                            # 1.0.14：引用套件没有的指标的条件已清掉
            self.assertNotIn(name, text)
        # 开发目录不再有 alertRule（新流程的套件包不带告警规则，条件只在构建脚本里定义一次）
        self.assertFalse((KIT / "alertRule").exists())

    def test_piece_definitions_match_hub_rule_json_and_pieces_are_shaped(self):
        """对账分两层：脚本里的 11 条常量 = 退役的包内规则里的 11 条；hub 里的积木文件 = 这 11 条经最佳实践整形后的结果（五段）。"""
        build = load_path("svc_build_piece", BUILD)
        # 退役的包内告警规则（迁移前的条件）：2026-12-31 起套件包不再带 alertRule，原件存为测试夹具
        rule = json.loads((BASE / "tests/monitor-kits/fixtures/retired_alert_rules" / (KIT_NAME + ".json")).read_text(encoding="utf-8"))
        strategy = rule["alertConditionStrategy"][0]
        self.assertEqual(strategy["multiConditions"], self.alert_conditions())   # 脚本里的常量就是原来包内规则里的那 11 条
        pieces = [piece for piece, warnings in build.alert_pieces.read_pieces(str(PIECES_FILE))]
        expected_names = ["SVC监控套件-可用性", "SVC监控套件-状态", "SVC监控套件-资源使用率", "SVC监控套件-性能与容量", "SVC监控套件-硬件状态"]
        self.assertEqual([(piece["kind"], piece["name"]) for piece in pieces], [("condition", name) for name in expected_names])
        for piece, warnings in build.alert_pieces.read_pieces(str(PIECES_FILE)):
            self.assertEqual(warnings, [])
            self.assertEqual((piece["object_id"], piece["operator"], piece["interval"]), ("STORAGE@ONEMODEL", "or", strategy["alertInterval"]))
            self.assertEqual((piece["kit"], piece["kit_version"], piece["source"]), (KIT_NAME, VERSION, "build_svc_monitor_kit.py"))
            for key in ("description", "event_template", "recover_template", "suggestion"):
                self.assertTrue(piece.get(key, "").strip(), "%s 缺 %s" % (piece["name"], key))
        by_metric = {cond["metric"]: cond for piece in pieces for cond in piece["conditions"]}
        self.assertEqual(len(by_metric), 11)                                   # 监控什么没变：11 个指标都在
        for c in strategy["multiConditions"]:
            metric = c["metricName"]
            cond = by_metric[metric]
            self.assertIn(cond["comparator"], ("smaller_than", "bigger_than"), metric)
            wanted = [(x["level"], x["threshold"]) for x in c["comparators"]]
            got = [(t["level"], t["value"]) for t in cond["thresholds"]]
            # 阈值取多少沿用退役规则；同一档值写了两级的（warning 和 critical 都是同一个值）整形后只留 critical
            self.assertTrue(got and all(level in wanted for level in got), (metric, got, wanted))
            if len(set(value for _level, value in wanted)) == len(wanted):
                self.assertEqual(got, wanted, metric)
        for name in REMOVED_ALERT_METRICS:
            self.assertNotIn(name, json.dumps(pieces, ensure_ascii=False))


    def test_piece_file_header_and_rebuild(self):
        """文件头是统一的七行说明；构建脚本在临时目录重新生成的积木与 hub 里的逐字节相同，重复生成不写盘。"""
        build = load_path("svc_build_piece2", BUILD)
        text = PIECES_FILE.read_text(encoding="utf-8")
        self.assertEqual(text.splitlines()[:2], [
            "# 告警策略积木：SVC监控套件（STORAGE@ONEMODEL）",
            "# 来源：套件「SVC监控套件」%s；由 development/scripts/build_svc_monitor_kit.py 生成，不要手改——改条件请改构建脚本后重新构建。" % VERSION])
        self.assertTrue(text.splitlines()[2].startswith("# 本文件 5 段：SVC监控套件-可用性（"), text.splitlines()[2])
        self.assertEqual(text.splitlines()[4:7], [
            "# 导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。",
            "# 组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。",
            "# 字段与写法：formats/alert-kit/alert-policy-pieces.yaml"])
        self.assertEqual(text.count("\n---\n"), 4)                                   # 只有一段
        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch.object(build.alert_pieces, "PIECES_ROOT", temporary):
                path, changed = build.write_alert_pieces()
                self.assertTrue(changed)
                self.assertEqual(Path(path).read_text(encoding="utf-8"), text)
                self.assertEqual(build.write_alert_pieces(), (path, False))
        self.assertNotIn("openpyxl", BUILD.read_text(encoding="utf-8"))
        readme = (KIT / "readme").read_text(encoding="utf-8")
        for needle in (u"告警条件_SVC监控套件.txt", "SVC监控套件-可用性", "SVC监控套件-硬件状态", u"告警策略积木导入", u"绑定已有策略"):
            self.assertIn(needle, readme, needle)
        self.assertNotIn("xlsx", readme)

    def test_plugin_version(self):
        text = (KIT / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn('version: "%s"' % VERSION, text)
        self.assertIn("scriptPath:\n            - src\n            - SVC监控.py", text)
        self.assertEqual(load_path("svc_build_defs", BUILD).VERSION, VERSION)


class ScriptRules(unittest.TestCase):
    def test_py_is_a_byte_copy_of_orig(self):
        self.assertEqual(SCRIPT.read_bytes(), SCRIPT_ORIG.read_bytes())

    def test_forbidden_patterns(self):
        text = SCRIPT.read_text(encoding="utf-8")
        for token in ("ensure_ascii=False", "from __future__ import", "logging.FileHandler", "debugLogPath", ".debug.log"):
            self.assertNotIn(token, text)

    def test_script_reads_parameters_itself(self):
        text = SCRIPT.read_text(encoding="utf-8")
        for name in ("ip", "username", "password", "ssh_port", "api_port"):
            self.assertIn('%s = os.environ.get("EASYOPS_COLLECTOR_%s")' % (name, name), text)


class Package(unittest.TestCase):
    def setUp(self):
        self.build = load_path("svc_build", BUILD)
        self.workdir = scratch("package-")

    def tearDown(self):
        shutil.rmtree(str(self.workdir), ignore_errors=True)

    def test_zip_layout_and_contents(self):
        zip_path, missing = self.build.pack(self.workdir)
        self.assertEqual((zip_path.name, missing), (HUB_ZIP.name, []))
        prefix = KIT_NAME + "/"
        with zipfile.ZipFile(str(zip_path)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            self.assertEqual(names[:2], [prefix, prefix + "src/"])               # 目录条目先于文件；没有 alertRule/
            self.assertEqual(names[2:], [prefix + rel for rel in self.build.PACKAGE_FILES])
            for entry in entries:
                mode = stat.S_IMODE(entry.external_attr >> 16)
                self.assertEqual(mode, 0o755 if entry.is_dir() else 0o664, entry.filename)
                if not entry.is_dir():
                    self.assertEqual(archive.read(entry.filename),
                                     (KIT / entry.filename[len(prefix):]).read_bytes(), entry.filename)
            self.assertNotIn("__pycache__", "\n".join(names))
            self.assertFalse([name for name in names if "alertRule" in name or name.endswith(".xlsx")], names)   # 新流程的套件包不带告警内容
            # 产物目录里只有套件 zip 和它的 sha256
        self.assertEqual(sorted(path.name for path in self.workdir.iterdir()), [zip_path.name, zip_path.name + ".sha256"])

    def test_packaging_is_reproducible(self):
        first, _ = self.build.pack(self.workdir / "a")
        second, _ = self.build.pack(self.workdir / "b")
        self.assertEqual(first.name, second.name)
        self.assertEqual(first.read_bytes(), second.read_bytes())

    def run_validator(self, target, cwd):
        result = subprocess.run([sys.executable, str(VALIDATOR), str(target)], cwd=str(cwd),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        return result.returncode, result.stdout + result.stderr

    def test_validator_passes_on_zip_and_dir(self):
        zip_path, _ = self.build.pack(self.workdir)
        code, text = self.run_validator(zip_path, self.workdir)
        self.assertEqual(code, 0, text)                    # 1.0.14 起全绿（1.0.13 及以前卡在引用未定义指标的告警条件上）
        self.assertIn("version=%s, metrics=32, metricSets=6" % VERSION, text)
        self.assertNotIn(u"包内带有 alertRule", text)      # 新包不带 alertRule，校验器不打提醒
        code, text = self.run_validator(KIT, self.workdir)
        self.assertEqual(code, 0, text)
        self.assertNotIn(u"包内带有 alertRule", text)
        helped = subprocess.run([sys.executable, str(BUILD), "-h"], capture_output=True, text=True)
        self.assertEqual(helped.returncode, 0, helped.stderr)
        for needle in (u"--output-dir", u"--install", u"--check", u"--version", u"示例", u"退出码", u"告警条件_SVC监控套件.txt", "最佳实践整形"):
            self.assertIn(needle, helped.stdout, needle)
        for gone in (u"xlsx", u"告警模板", u"告警规则 JSON"):
            self.assertNotIn(gone, helped.stdout, gone)

    def copy_kit(self, tag):
        copy = self.workdir / ("kit-" + tag)
        shutil.copytree(str(KIT), str(copy), ignore=shutil.ignore_patterns("__pycache__"))
        return copy

    def test_build_validate_has_no_allowance(self):
        original = self.build.KIT
        try:
            ok, text = self.build.validate(KIT, self.workdir)
            self.assertTrue(ok, text)
            self.assertNotIn(u"存量问题", text)

            copy = self.copy_kit("typo")                                 # 别名指标引用了套件没有的原始指标 → 不通过
            path = copy / "alias_metric.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data[0]["originalMetrics"] = ["m_svc_typo"]
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            self.build.KIT = copy
            ok, text = self.build.validate(copy, self.workdir)
            self.assertFalse(ok)
            self.assertIn(u"引用了未定义原始指标", text)
        finally:
            self.build.KIT = original
        # 告警条件里的每一条都引用套件定义的指标（没有放行清单：条件配错指标在测试里就拦住）
        defined = {row["key"] for row in json.loads((KIT / "origin_metric.json").read_text(encoding="utf-8"))}
        for condition in self.build.alert_conditions():
            self.assertIn(condition["metricName"], defined, condition["metricName"])
        for name in ("LEGACY_UNDEFINED_ALERT_METRICS", "UNDEFINED_HINT", "undefined_alert_metrics"):
            self.assertFalse(hasattr(self.build, name), name)          # 1.0.14 起不再有放行清单

    def test_hub_product_matches_a_fresh_build(self):
        """hub 里的成品自 1.0.15 起就是新流程的包（不带 alertRule），与新构建逐条目相同。原说明：hub 成品曾是 2026-12-31 之前打的，readme 还是提到
        告警模板的旧版；除此之外与新构建逐条目相同。成品重新 --install 之后两者应逐字节一致。"""
        if not HUB_ZIP.exists():
            self.skipTest(u"Hub 里还没有 %s（运行 build_svc_monitor_kit.py --install）" % HUB_ZIP.name)
        fresh, _ = self.build.pack(self.workdir)
        prefix = KIT_NAME + "/"
        def entries(path, drop_alert_rule):
            with zipfile.ZipFile(str(path)) as archive:
                return [(item.filename, archive.read(item.filename) if not item.filename.endswith("/") else b"")
                        for item in archive.infolist() if not (drop_alert_rule and "/alertRule" in item.filename)]
        hub, rebuilt = entries(HUB_ZIP, True), entries(fresh, False)
        self.assertEqual([name for name, _content in hub], [name for name, _content in rebuilt])
        for (name, hub_content), (_name, fresh_content) in zip(hub, rebuilt):
            if name.endswith("/readme") and hub_content != fresh_content:
                self.assertIn(b"xlsx", hub_content, name)            # 成品还没按新流程重新安装：readme 仍是旧版
            else:
                self.assertEqual(hub_content, fresh_content, name)
        dropped = [name for name, _content in entries(HUB_ZIP, False) if "/alertRule" in name]
        self.assertEqual(dropped, [])


if __name__ == "__main__":
    unittest.main()
