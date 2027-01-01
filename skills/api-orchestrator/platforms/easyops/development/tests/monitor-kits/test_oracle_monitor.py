# -*- coding: utf-8 -*-
"""Oracle监控 套件回归：采集脚本回放、DEBUG 诊断协议、Oracle 19c 兼容门禁、
Zabbix 指标/触发器覆盖、定义文件与告警条件积木一致性、打包结构。

运行（在 development 目录或任意目录）:
  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \\
      -s skills/api-orchestrator/platforms/easyops/development/tests/monitor-kits -p 'test_oracle_monitor*.py'

全部离线：sqlplus/lsnrctl 为 fixtures/oracle 下的回放桩，不连接任何真实数据库；
测试临时目录建在仓库 tmp/ 下（TMPDIR 指向它），不写项目外文件。
"""
import ast
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

import yaml

BASE = Path(__file__).resolve().parents[2]          # .../platforms/easyops/development
REPO_ROOT = BASE.parents[4]
KIT = BASE / "monitor-kits/oracle-monitoring"
SOURCE = KIT / "src/oracle_monitor.orig"
FIXTURES = BASE / "tests/monitor-kits/fixtures/oracle"
BUILD = BASE / "scripts/build_oracle_monitor_kit.py"
VALIDATOR = BASE / "scripts/validate_monitor_kit.py"
PY2CHECK = BASE / "scripts/py2check.py"
PIECES_FILE = BASE.parent / "hub/alert-policy/conditions/告警条件_Oracle监控.txt"
PIECE_NAME = "Oracle监控-常规阈值"
# 可选：用真实的 Python 2.7 解释器跑回放（例如 PyPy）: ORACLE_TEST_PYTHON=/path/to/pypy
PYTHON2 = os.environ.get("ORACLE_TEST_PYTHON") or ""
DEBUG_NOTICE = (u"[VERDICT] 当前为 DEBUG 诊断模式：输出不是纯 JSON，平台不会入库"
                u"（前端会报 json unmarshal data failed: invalid character 'C'）；排查完请把任务参数 logLevel 改回 ERROR。")
VERSION = "0.1.7"
# 迁移前的告警条件（冻结自 0.1.6 的告警规则模板 xlsx 第 3 行 R 列，2026-12-31 退役）：
# (指标, 比较方式, 第一档阈值, 命中个数, 恢复个数, 判断窗口, [(级别, 阈值)…][, diff 参数])——积木里的 55 条必须与它逐条相同
EXPECTED_CONDITIONS = (
    ('oracle_ping', 'equal', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_collect_success', 'equal', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_port_status', 'equal', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_listener_process_count', 'equal', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_uptime', 'smaller_than', 600, 1, 1, 1, [('warning', 600)]),
    ('oracle_redo_logs_available', 'smaller_than', 3, 3, 1, 3, [('warning', 3)]),
    ('oracle_session_lock_rate', 'bigger_than', 20, 3, 1, 3, [('warning', 20)]),
    ('oracle_session_long_time_locked', 'bigger_than', 3, 3, 1, 3, [('warning', 3)]),
    ('oracle_session_concurrency_rate', 'bigger_than', 80, 3, 1, 3, [('warning', 80)]),
    ('oracle_sessions_usage_pct', 'bigger_than', 80, 3, 1, 3, [('warning', 80)]),
    ('oracle_processes_usage_pct', 'bigger_than', 80, 3, 1, 3, [('warning', 80)]),
    ('oracle_datafiles_usage_pct', 'bigger_than', 80, 3, 1, 3, [('warning', 80)]),
    ('oracle_pga_usage_pct', 'bigger_than', 90, 3, 1, 3, [('warning', 90)]),
    ('oracle_shared_pool_free', 'smaller_than', 5, 3, 1, 3, [('warning', 5)]),
    ('oracle_user_expire_password', 'smaller_than', 7, 1, 1, 1, [('warning', 7)]),
    ('oracle_asm_used_pct', 'bigger_than', 90, 3, 1, 3, [('warning', 90), ('critical', 95)]),
    ('oracle_tbs_used_file_pct', 'bigger_than', 90, 3, 1, 3, [('warning', 90), ('critical', 95)]),
    ('oracle_tbs_used_pct', 'bigger_than', 90, 3, 1, 3, [('critical', 90)]),
    ('oracle_tbs_extent_alarm_level', 'bigger_than', 1, 1, 1, 1, [('warning', 1), ('critical', 2)]),
    ('oracle_tbs_status', 'equal', 2, 1, 1, 1, [('warning', 2)]),
    ('oracle_tbs_status', 'diff', [None, None], 1, 0, 1, [('info', [None, None])], (('offset', 0), ('window', 8))),
    ('oracle_db_open_mode', 'equal', 1, 1, 1, 1, [('warning', 1)]),
    ('oracle_db_open_mode', 'diff', [None, None], 1, 0, 1, [('info', [None, None])], (('offset', 0), ('window', 8))),
    ('oracle_pdb_open_mode', 'equal', 1, 1, 1, 1, [('warning', 1)]),
    ('oracle_pdb_open_mode', 'diff', [None, None], 1, 0, 1, [('info', [None, None])], (('offset', 0), ('window', 8))),
    ('oracle_db_role', 'diff', [None, None], 1, 0, 1, [('info', [None, None])], (('offset', 0), ('window', 8))),
    ('oracle_force_logging_off_in_archivelog', 'equal', 1, 1, 1, 1, [('warning', 1)]),
    ('oracle_archivelog_log_status', 'smaller_than', 2, 1, 1, 1, [('critical', 2)]),
    ('oracle_instance_name_sig', 'diff', [None, None], 1, 0, 1, [('info', [None, None])], (('offset', 0), ('window', 8))),
    ('oracle_instance_host_sig', 'diff', [None, None], 1, 0, 1, [('info', [None, None])], (('offset', 0), ('window', 8))),
    ('oracle_version_sig', 'diff', [None, None], 1, 0, 1, [('info', [None, None])], (('offset', 0), ('window', 8))),
    ('oracle_node_session_active', 'bigger_than', 200, 1, 1, 1, [('warning', 200)]),
    ('oracle_node_session_inactive', 'bigger_than', 2999, 1, 1, 1, [('warning', 2999)]),
    ('oracle_log_crs_1607', 'bigger_than', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_log_crs_1608', 'bigger_than', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_log_crs_1612', 'bigger_than', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_log_crs_2412', 'bigger_than', 0, 1, 1, 1, [('warning', 0)]),
    ('oracle_log_crs_5011', 'bigger_than', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_log_crs_5504', 'bigger_than', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_log_crs_7503', 'bigger_than', 0, 1, 1, 1, [('warning', 0)]),
    ('oracle_log_ora_27072', 'bigger_than', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_log_rman_03002', 'bigger_than', 0, 1, 1, 1, [('warning', 0)]),
    ('oracle_log_rman_03009', 'bigger_than', 0, 1, 1, 1, [('warning', 0)]),
    ('oracle_instance_status', 'unequal', 3, 1, 1, 1, [('warning', 3)]),
    ('oracle_archiver_state', 'equal', 3, 1, 1, 1, [('critical', 3)]),
    ('oracle_fra_usable_pct', 'smaller_than', 10, 3, 1, 3, [('warning', 10), ('critical', 5)]),
    ('oracle_cache_blocks_lost', 'bigger_than', 0, 1, 1, 1, [('warning', 0)]),
    ('oracle_cache_blocks_corrupt', 'bigger_than', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_asm_offline_disk_count', 'bigger_than', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_blocked_session_count', 'bigger_than', 0, 3, 1, 3, [('warning', 0)]),
    ('oracle_listener_status', 'equal', 0, 1, 1, 1, [('critical', 0)]),
    ('oracle_listener_instance_status', 'unequal', 1, 1, 1, 1, [('warning', 1)]),
    ('oracle_listener_instance_not_ready', 'bigger_than', 0, 3, 1, 3, [('warning', 0)]),
    ('oracle_archivelog_error_flag', 'bigger_than', 0, 1, 1, 1, [('warning', 0)]),
    ('oracle_metric_error_count', 'bigger_than', 0, 1, 1, 1, [('info', 0)]),
)

# 参考实例 9.132.63.143 / 66252854df771 的真实进程形态（19c RAC 节点，grid 用户，三条监听）
REF_ASM = {"cmdline": "/u01/app/19.0.0/grid/bin/tnslsnr ASMNET1LSNR_ASM -no_crs_notify -inherit",
           "cwd": "/u01/app/grid/crsdata/db2/core", "pname": "tnslsnr", "ports": ["1525"], "user": "grid"}
REF_SCAN = {"cmdline": "/u01/app/19.0.0/grid/bin/tnslsnr LISTENER_SCAN1 -no_crs_notify -inherit",
            "cwd": "/u01/app/grid/crsdata/db2/core", "pname": "tnslsnr", "ports": ["23831", "1521"], "user": "grid"}
REF_LISTENER = {"cmdline": "/u01/app/19.0.0/grid/bin/tnslsnr LISTENER -no_crs_notify -inherit",
                "cwd": "/u01/app/grid/crsdata/db2/core", "pname": "tnslsnr", "ports": ["1521", "13413"], "user": "grid"}
PASSWORD = "P@ss&w0rd!x"


def load_module(name, path):
    sys.dont_write_bytecode = True
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def module():
    return load_module("oracle_monitor", SOURCE)


def build_module():
    return load_module("build_oracle_monitor_kit", BUILD)


class TempDirMixin(object):
    """每个用例一个仓库内临时目录（TMPDIR/缓存/日志夹具都落在这里）。"""

    def setUp(self):
        root = REPO_ROOT / "tmp"
        root.mkdir(exist_ok=True)
        self.tmp = tempfile.mkdtemp(prefix="oracle-test-", dir=str(root))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, process=None, stub=None, **params):
        env = {"PATH": os.environ.get("PATH", ""), "HOME": self.tmp, "TMPDIR": self.tmp,
               "PYTHONDONTWRITEBYTECODE": "1", "EASYOPS_COLLECTOR_logLevel": params.pop("log_level", "ERROR")}
        if process is not None:
            env["EASYOPS_COLLECTOR_processList"] = json.dumps(process) if isinstance(process, (dict, list)) else process
        for key, value in params.items():
            env["EASYOPS_COLLECTOR_" + key] = str(value)
        for key, value in (stub or {}).items():
            env["STUB_" + key] = str(value)
        return subprocess.run([PYTHON2 or sys.executable, str(SOURCE)], env=env, capture_output=True, timeout=180)

    def listener_run(self, name="LISTENER", process=None, stub=None, **params):
        """本地模式 + 回放桩的监听器进程采集，返回 (records, 完成结果)。
        DEBUG 模式下 records 由调用方从输出的 METRICS: 之后提取，这里返回 []。"""
        process = (dict(process) if isinstance(process, dict) else list(process)
                   if isinstance(process, list) else dict(REF_LISTENER))     # 一律用副本，不改模块级参考数据
        base = {"instanceId": "66252854df771", "hostIp": "127.0.0.1", "instanceIp": "127.0.0.1", "installPath": "/u01/app/19.0.0/grid",
                "username": "zabbix_mon", "password": PASSWORD, "oracleHome": FIXTURES / "home", "localMode": "on"}
        for key, value in base.items():
            params.setdefault(key, value)
        if name != "LISTENER":
            process["cmdline"] = "/u01/app/19.0.0/grid/bin/tnslsnr %s -no_crs_notify -inherit" % name
        merged_stub = {"PASSWORD": PASSWORD}
        merged_stub.update(stub or {})
        params.setdefault("logLevel", params.pop("log_level", "ERROR"))
        result = self.run_script(process, stub=merged_stub, **params)
        output = result.stdout.decode("utf-8")
        if params["logLevel"] == "DEBUG":                         # 指标 JSON 在 METRICS: 之后
            return json.loads(output.split("\nMETRICS:\n", 1)[1]), result
        return json.loads(output), result


def values(records):
    """{(指标key, 维度tuple): 值}。"""
    table = {}
    for row in records:
        for key, value in row["vals"].items():
            table[(key, tuple(sorted(row["dims"].items())))] = value
    return table


def pick(table, key):
    return [value for (metric, _dims), value in table.items() if metric == key]


# ===========================================================================
# 纯函数
# ===========================================================================
class OracleMonitorUnitTest(unittest.TestCase):
    def setUp(self):
        self.m = module()
        self.log = self.m.DebugLog("DEBUG")

    def test_version(self):
        result = subprocess.run([PYTHON2 or sys.executable, str(SOURCE), "--version"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn(VERSION, result.stdout + result.stderr)      # PyPy 2.7 的 argparse 把版本写到 stderr

    def test_no_duplicate_top_level_definitions(self):
        """补丁式修改容易留下重复定义（后者静默覆盖前者）：顶层函数/类/常量必须唯一。"""
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        functions = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
        constants = [target.id for node in tree.body if isinstance(node, ast.Assign)
                     for target in node.targets if isinstance(target, ast.Name)]
        self.assertEqual(len(functions), len(set(functions)))
        self.assertEqual(len(constants), len(set(constants)))
        self.assertEqual([node.name for node in tree.body if isinstance(node, ast.ClassDef)], ["ConfigError", "DebugLog", "Stamps"])

    def test_every_metric_has_a_missing_reason(self):
        for key in self.m.EXPECTED_METRICS:
            self.assertTrue(self.m._missing_reason(key, True), key)
            self.assertTrue(self.m._missing_reason(key, False), key)
        self.assertEqual(self.m._missing_reason("oracle_uptime", True), u"数据库采集失败，见 [VERDICT]/[DIAGNOSIS]")
        self.assertEqual(self.m._missing_reason("oracle_version_sig", True), u"数据库采集失败，见 [VERDICT]/[DIAGNOSIS]")
        self.assertNotEqual(self.m._missing_reason("oracle_uptime", True), self.m._missing_reason("oracle_log_crs_1607", True))
        self.assertNotEqual(self.m._missing_reason("oracle_uptime", True), self.m._missing_reason("oracle_collect_success", True))

    def test_orig_and_runtime_are_identical(self):
        self.assertEqual(SOURCE.read_bytes(), (KIT / "src/oracle_monitor.py").read_bytes())

    def test_python2_static_check(self):
        result = subprocess.run([sys.executable, str(PY2CHECK), str(SOURCE)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_expected_metrics_match_build_catalog(self):
        catalog = [row[0] for row in build_module().METRICS]
        self.assertEqual(sorted(self.m.EXPECTED_METRICS), sorted(catalog))
        self.assertEqual(len(catalog), len(set(catalog)))

    def test_classify_reference_processes(self):
        cases = [
            (REF_ASM, "listener_asm", "ASMNET1LSNR_ASM", ""),
            (REF_SCAN, "listener_scan", "LISTENER_SCAN1", ""),
            (REF_LISTENER, "listener", "LISTENER", ""),
            ({"pname": "ora_pmon_assp1", "cmdline": "ora_pmon_assp1", "user": "oracle", "ports": []}, "instance", "assp1", "assp1"),
            ({"pname": "ora_smon_+ASM2", "cmdline": "ora_smon_+ASM2", "user": "grid"}, "instance", "+asm2", "+asm2"),
            ({"pname": "oracle", "cmdline": "oracleASSP1 (LOCAL=NO)", "user": "oracle"}, "instance", "assp1", "assp1"),
            ({"pname": "oracle", "cmdline": "oracle", "user": "oracle"}, "instance", "", ""),
            ({"pname": "mysqld", "cmdline": "/usr/sbin/mysqld --daemonize", "user": "mysql"}, "other", "", ""),
            ({"pname": "ora_inventory", "cmdline": "ora_inventory", "user": "oracle"}, "other", "", ""),
        ]
        for item, kind, name, sid in cases:
            target = self.m.classify(item, self.log)
            self.assertEqual((target["kind"], target["name"], target["sid"]), (kind, name, sid), item)
        target = self.m.classify(REF_LISTENER, self.log)
        self.assertEqual(target["home"], "/u01/app/19.0.0/grid")
        self.assertEqual(target["base"], "/u01/app/grid")
        self.assertEqual(target["ports"], ["1521", "13413"])

    def test_choose_port(self):
        cfg = {"port": 0, "portsRaw": ""}
        self.assertEqual(self.m.choose_port({"ports": ["23831", "1521"]}, cfg, self.log), (1521, mock.ANY))
        self.assertEqual(self.m.choose_port({"ports": ["1525"]}, cfg, self.log)[0], 1525)
        self.assertEqual(self.m.choose_port({"ports": []}, {"port": 0, "portsRaw": '["12761","1521"]'}, self.log)[0], 1521)
        self.assertEqual(self.m.choose_port({"ports": []}, cfg, self.log)[0], 1521)
        self.assertEqual(self.m.choose_port({"ports": ["1525"]}, {"port": 1526, "portsRaw": ""}, self.log)[0], 1526)

    def test_connect_string_modes_and_redaction(self):
        connect, safe = self.m.connect_string("zabbix_mon", 'p"ss@x', "10.0.0.5", 1521, "", "assp1", self.log)
        self.assertEqual(connect, 'zabbix_mon/"p""ss@x"@(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=10.0.0.5)(PORT=1521))(CONNECT_DATA=(SID=assp1)))')
        self.assertEqual(safe, 'zabbix_mon/"<redacted>"@(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=10.0.0.5)(PORT=1521))(CONNECT_DATA=(SID=assp1)))')
        connect, _safe = self.m.connect_string("u", "p", "10.0.0.5", 1521, "assp", "", self.log)
        self.assertIn("(CONNECT_DATA=(SERVICE_NAME=assp))", connect)
        connect, _safe = self.m.connect_string("u", "p", "10.0.0.5", 1521, "(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=a)(PORT=1))(CONNECT_DATA=(SERVICE_NAME=b)))", "", self.log)
        self.assertTrue(connect.endswith("@(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=a)(PORT=1))(CONNECT_DATA=(SERVICE_NAME=b)))"))
        connect, _safe = self.m.connect_string("u", "p", "10.0.0.5", 1521, "//scan:1521/assp", "", self.log)
        self.assertTrue(connect.endswith("@//scan:1521/assp"))
        self.assertEqual(self.m.connect_string("", "p", "10.0.0.5", 1521, "", "assp1", self.log), (None, None))
        self.assertEqual(self.m.connect_string("u", "p", "10.0.0.5", 1521, "bad service", "", self.log), (None, None))
        self.assertEqual(self.m.connect_string("u", "p", "10.0.0.5", 1521, "", "", self.log), (None, None))
        self.assertEqual(self.m.connect_string("u", "p", 'h;rm -rf /', 1521, "", "assp1", self.log), (None, None))
        codes = [item["code"] for item in self.log.problems]
        self.assertEqual(codes, ["USERNAME_INVALID", "SERVICE_INVALID", "SID_INVALID", "HOST_INVALID"])
        for item in self.log.problems:
            self.assertTrue(item["fix"])

    def test_every_sql_statement_is_terminated(self):
        """SQL*Plus 只执行以分号（或独占一行的斜杠）结束的语句，没结束符的语句被静默丢弃。
        0.1.4 及以前全脚本没有结束符：登录成功也一个字都不输出（真机现象 SQLPLUS_NO_OUTPUT）。"""
        names = [name for name, _statement in self.m.SQL_SECTIONS]
        self.assertEqual(len(names), len(set(names)), "段名重复")
        for name, statement in self.m.SQL_SECTIONS:
            block = self.m.sql_section(name, statement + ";; \n")
            self.assertEqual(block, "PROMPT @@BEGIN %s\n%s;\nPROMPT @@END %s\n" % (name, statement.strip(), name))
            self.assertEqual(block.count("\n"), statement.strip().count("\n") + 3)
        main = self.m.SQL_MAIN
        self.assertEqual(len(main.split("\n")), len(main.splitlines()) + 1)     # 除 \n 外没有别的行分隔符
        self.assertEqual(len(re.findall(r"^PROMPT @@BEGIN ", main, re.M)), len(self.m.SQL_SECTIONS))
        self.assertEqual(len(re.findall(r"^PROMPT @@END ", main, re.M)), len(self.m.SQL_SECTIONS))
        terminated = [line for line in main.splitlines() if line.endswith(";") and not line.startswith(("SET ", "WHENEVER", "PROMPT"))]
        # 每条语句的最后一行以分号结束：21 段各 1 行 + ALTER SESSION
        self.assertEqual(len(terminated), len(self.m.SQL_SECTIONS) + 1)
        # asm 段排在最后：数据库实例连不上 ASM 时这条语句可能长时间等待
        self.assertEqual(names[-1], "asm")
        self.assertIn("temptbs", names) and self.assertIn("temptbs_alt", names)

    def test_preflight_query_text_is_unchanged(self):
        """预检查询的原文与 0.1.4 逐字相同、只多一个结束符。
        0.1.5 开发中一次补丁在 SELECT 和 FROM 之间误插入了一行重复的 NVL：桩不解析 SQL、主查询的语法检查又不含预检，
        全部测试都通过——所以预检原文在这里写死断言。"""
        lines = self.m.preflight_sql('u/"p"@x').splitlines()
        self.assertEqual(lines[5], "SELECT 'PF_OK' || CHR(31) || NVL(SYS_CONTEXT('USERENV', 'DB_NAME'), '-') || CHR(31) || "
                         "NVL(SYS_CONTEXT('USERENV', 'INSTANCE_NAME'), '-') || CHR(31) || NVL(SYS_CONTEXT('USERENV', 'SERVICE_NAME'), '-')")
        self.assertEqual(lines[6:], ["FROM dual;", "EXIT"])

    def test_every_statement_parses_with_sqlglot(self):
        """开发期可选：装有 sqlglot（pip install sqlglot，或把 PYTHONPATH 指向临时安装目录）时逐条解析全部语句，含预检查询；
        没装则跳过。语法解析只证明语句文本合法，不证明它会被执行（见上一个用例）。"""
        try:
            import sqlglot
        except (ImportError, SyntaxError):
            self.skipTest(u"sqlglot 未安装（仅影响语法解析这一项）")
        statements = [(name, sql) for name, sql in self.m.SQL_SECTIONS]
        statements.append(("preflight", " ".join(line.rstrip(";") for line in self.m.preflight_sql('u/"p"@x').splitlines()[5:7])))
        for name, sql in statements:
            parsed = sqlglot.parse(sql, read="oracle")
            self.assertEqual(len(parsed), 1, name)
            self.assertIsNotNone(parsed[0], name)
            self.assertNotEqual(type(parsed[0]).__name__, "Command", name)
        self.assertEqual(len(statements), len(self.m.SQL_SECTIONS) + 1)

    def test_replay_stub_refuses_to_execute_unterminated_sql(self):
        """桩必须照真实 SQL*Plus 的执行语义：没有结束符的语句不执行、不输出。
        把采集脚本每行末尾的分号去掉喂给桩，应当一个数据行都没有——否则桩会再次掩盖这类缺陷。"""
        stub = str(FIXTURES / "home" / "bin" / "sqlplus")
        script = self.m.SQL_MAIN.replace(
            "__CONNECT__", 'zabbix_mon/"%s"@(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=127.0.0.1)(PORT=1521))(CONNECT_DATA=(SID=assp1)))' % PASSWORD
        ).replace("__LOCK__", "600")

        def replay(text):
            env = dict(os.environ, STUB_PASSWORD=PASSWORD)
            result = subprocess.run([stub], input=text.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=env, timeout=60)
            return result.returncode, result.stdout.decode("utf-8"), result.stderr.decode("utf-8")

        rc, out, _err = replay(script)
        self.assertEqual(rc, 0)
        self.assertEqual(len(re.findall(r"^@@BEGIN ", out, re.M)), len(self.m.SQL_SECTIONS))
        sample = json.load(io.open(str(FIXTURES / "sqlplus" / "sections.json"), encoding="utf-8"))
        self.assertEqual(len([line for line in out.splitlines() if "\x1f" in line]), sum(len(rows) for rows in sample.values()),
                         "完整脚本应回放样本里的全部数据行")
        rc, out, _err = replay(script.replace(";\n", "\n"))
        self.assertEqual(rc, 0)
        self.assertEqual([line for line in out.splitlines() if "\x1f" in line], [], "没有结束符的语句不应该有任何输出")
        preflight = self.m.preflight_sql('zabbix_mon/"%s"@(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=127.0.0.1)(PORT=1521))(CONNECT_DATA=(SID=assp1)))' % PASSWORD)
        self.assertIn("PF_OK\x1f", replay(preflight)[1])
        self.assertNotIn("PF_OK", replay(preflight.replace("FROM dual;", "FROM dual"))[1])

    def test_parse_sections_tolerates_sqlplus_error_report(self):
        """真机上语句出错时 SQL*Plus 的报错报告：回显出错语句行 / 星号 / ERROR at line N: / ORA-…。"""
        parse = self.m.parse_sections
        script = "SELECT 'x' || CHR(31) || COUNT(*)\nFROM v$none;\n"
        echo = self.m.script_lines(script)
        report = "@@BEGIN demo\nFROM v$none\n        *\nERROR at line 2:\nORA-00942: table or view does not exist\n\n@@END demo\n"
        secs, stray = parse(report, self.log, echo)
        self.assertEqual(secs["demo"]["errors"], ["ORA-00942: table or view does not exist"])
        self.assertEqual((secs["demo"]["lines"], stray), ([], []))
        # 报错之后同一段里继续执行的语句，数据照常保留
        mixed = "@@BEGIN demo\nFROM v$none\n   *\nERROR at line 2:\nORA-00942: table or view does not exist\nok\x1f1\n@@END demo\n"
        secs, _stray = parse(mixed, self.log, echo)
        self.assertEqual((secs["demo"]["lines"], secs["demo"]["errors"]), (["ok\x1f1"], ["ORA-00942: table or view does not exist"]))
        # 没有错误码行的多余文本仍然要报出来；数据字段里的 ORA 文本是数据
        secs, _stray = parse("@@BEGIN demo\nsomething odd\nDEST\x1fVALID\x1f12\x1fORA-12541: TNS: no listener\n@@END demo\n", self.log, set())
        self.assertEqual(secs["demo"]["errors"], ["unparsed: something odd"])
        self.assertEqual(len(secs["demo"]["lines"]), 1)

    def test_drop_shadowed_fallback_errors(self):
        drop = self.m.drop_shadowed_fallback_errors
        errors = [("temptbs", "ORA-00942: a"), ("asm", "ORA-00942: b"), ("temptbs_alt", "ORA-00942: c")]
        self.assertEqual(drop(errors, {"temptbs": {"lines": ["x"]}, "temptbs_alt": {"lines": []}}, self.log),
                         [("asm", "ORA-00942: b")])
        self.assertEqual(drop(errors, {"temptbs": {"lines": []}, "temptbs_alt": {"lines": ["x"]}}, self.log),
                         [("asm", "ORA-00942: b")])
        self.assertEqual(drop(errors, {"temptbs": {"lines": []}, "temptbs_alt": {"lines": []}}, self.log), errors)
        self.assertEqual(drop([], {}, self.log), [])

    def test_sql_scripts_start_with_setup_and_connect(self):
        preflight = self.m.preflight_sql('u/"p"@(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=a)(PORT=1))(CONNECT_DATA=(SID=b)))')
        lines = preflight.splitlines()
        self.assertEqual(lines[0], "WHENEVER SQLERROR CONTINUE")
        self.assertEqual(lines[2], "SET DEFINE OFF")
        self.assertTrue(lines[4].startswith("CONNECT u/"))
        self.assertEqual(lines[-2], "FROM dual;")          # 查询必须以分号结束，否则 SQL*Plus 不执行
        self.assertIn("PF_OK", preflight)
        main_lines = self.m.SQL_MAIN.splitlines()
        self.assertEqual(main_lines[4], "CONNECT __CONNECT__")
        self.assertEqual(main_lines[5], "ALTER SESSION SET NLS_NUMERIC_CHARACTERS = '.,';")
        self.assertEqual(main_lines[-1], "EXIT")
        self.assertNotIn("__LOCK__", self.m.SQL_MAIN.replace("__LOCK__", "600"))
        # SQL*Plus 输入约束：语句中间不能有空行、行首不能是续行符
        for text in (preflight, self.m.SQL_MAIN):
            self.assertNotIn("\n\n", text)
            for line in text.splitlines():
                self.assertFalse(line.startswith("-"), line)

    def test_sql_sections_and_views_are_declared(self):
        sections = re.findall(r"^PROMPT @@BEGIN (\S+)$", self.m.SQL_MAIN, re.M)
        self.assertEqual(len(sections), len(set(sections)))
        self.assertEqual(sorted(sections), sorted(self.m.SECTION_VIEWS))
        for section in sections:
            self.assertIn("PROMPT @@END %s" % section, self.m.SQL_MAIN)

    def test_parse_lsnrctl(self):
        text = (FIXTURES / "lsnrctl/status_LISTENER.txt").read_text(encoding="utf-8")
        info = self.m.parse_lsnrctl(text)
        self.assertTrue(info["up"])
        self.assertEqual(info["uptime"], 93599)
        self.assertEqual(info["tcp_ports"], [1521, 5500])
        # 只取普通 TCP 端点（tcps 不用于 SQL*Net 连接）；HOST 原样保留
        self.assertEqual(info["endpoints"], [["9.132.63.142", "1521"]])
        self.assertEqual(info["log_base"], "/u01/app/grid")
        self.assertEqual(info["instances"][2], ("assp", "assp1", "READY"))
        self.assertEqual(len(info["instances"]), 4)
        self.assertEqual(self.m.parse_lsnrctl((FIXTURES / "lsnrctl/status_LISTENER_ANY.txt").read_text(encoding="utf-8"))["endpoints"],
                         [["", "1521"]])
        down = self.m.parse_lsnrctl((FIXTURES / "lsnrctl/down.txt").read_text(encoding="utf-8") % "NOPE")
        self.assertFalse(down["up"])
        self.assertEqual(down["errors"], ["TNS-00511", "TNS-12541", "TNS-12560"])

    def test_scan_log_text_window(self):
        now = time.time()

        def iso(age, offset="+08:00"):
            moment = time.gmtime(now - age + 8 * 3600)      # +08:00 墙钟 = UTC 时刻 + 8h
            return time.strftime("%Y-%m-%dT%H:%M:%S.123456", moment) + offset

        local = lambda age: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - age))
        crs = "\n".join([
            iso(3600 * 24) + " [CRSD(1)] CRS-1608: node eviction",       # 过期
            iso(120) + " [CRSD(1)] CRS-1607: node 2 evicted",            # 命中
            iso(60) + " [OHASD(2)] CRS-7503: communication",             # 命中
            "    CRS-5011: resource failed (同一多行条目的续行)",          # 续行沿用上一条时间 → 命中
        ])
        crs = "CRS-5504: node down without timestamp\n" + crs         # 任何时间戳之前 → 无归属，不计入
        counts = self.m.scan_log_text(crs, "crs", now - 600, self.log, "alert.log")
        self.assertEqual((counts["CRS-1608"], counts["CRS-1607"], counts["CRS-7503"], counts["CRS-5011"], counts["CRS-5504"]), (0, 1, 1, 1, 0))
        # CRS alert.log 的空格分隔本地时间格式（19c）：2026-12-11 10:00:00.123 [CRSD(pid)] CRS-xxxx
        crs_local = local(3 * 86400) + ".123 [CRSD(99)] CRS-1612: heartbeat lost\n" + local(45) + ".456 [CRSD(99)] CRS-2412: clock skew\n"
        counts = self.m.scan_log_text(crs_local, "crs", now - 600, self.log, "crs alert.log")
        self.assertEqual((counts["CRS-1612"], counts["CRS-2412"]), (0, 1))
        db = iso(30) + "\nErrors in file /u01/app/oracle/diag/rdbms/assp/assp1/trace/assp1_ora_123.trc:\nORA-27072: File I/O error\n"
        counts = self.m.scan_log_text(db, "db", now - 600, self.log, "alert_assp1.log")
        self.assertEqual(counts["ORA-27072"], 1)
        rman = "RMAN-03009: failure of backup command on ORA_DISK_1 channel at %s\nRMAN-03002: failure at %s\n" % (
            time.strftime("%m/%d/%Y %H:%M:%S", time.localtime(now - 300)),
            time.strftime("%m/%d/%Y %H:%M:%S", time.localtime(now - 3 * 86400)))
        counts = self.m.scan_log_text(rman, "rman", now - 600, self.log, "rman.log")
        self.assertEqual((counts["RMAN-03009"], counts["RMAN-03002"]), (1, 0))
        self.assertEqual(self.m.log_kind("/x/diag/crs/db1/crs/trace/alert.log"), "crs")
        self.assertEqual(self.m.log_kind("/x/diag/rdbms/assp/assp1/trace/alert_assp1.log"), "db")
        self.assertEqual(self.m.log_kind("/home/oracle/rman_20261210.log"), "rman")

    def test_listener_addresses(self):
        m = self.m
        log = m.DebugLog("DEBUG")
        cfg = {"hostIp": "10.0.0.5", "instanceIp": "10.0.0.5"}
        # 取不到监听端点（远程 / lsnrctl 不可用）：按连接地址
        result = m.listener_addresses({"endpoints": []}, cfg, 1521, log)
        self.assertEqual((result["connect_host"], result["probe_hosts"]), ("10.0.0.5", {}))
        self.assertIn(u"未取到监听端点", result["why"])
        # 监听在实例主机 IP 上：保持不变
        info = {"endpoints": [["10.0.0.5", "1521"], ["db1", "5500"]]}
        result = m.listener_addresses(info, cfg, 1521, log)
        self.assertEqual(result["connect_host"], "10.0.0.5")
        self.assertEqual(result["probe_hosts"], {"1521": ["10.0.0.5"], "5500": ["db1"]})
        self.assertIn(u"监听器在实例主机 IP", result["why"])
        # HOST 为空 = 监听本机全部地址：仍用实例主机 IP
        result = m.listener_addresses({"endpoints": [["", "1521"]]}, cfg, 1521, log)
        self.assertEqual((result["connect_host"], result["probe_hosts"]), ("10.0.0.5", {"1521": ["10.0.0.5"]}))
        self.assertIn(u"监听本机全部地址", result["why"])
        # 监听只绑在另一个地址（VIP / SCAN / 私网）：改用该地址；探测也按该地址
        info = {"endpoints": [["163.163.163.2", "1525"]]}
        result = m.listener_addresses(info, dict(cfg, hostIp="10.0.0.5"), 1525, log)
        self.assertEqual((result["connect_host"], result["probe_hosts"]), ("163.163.163.2", {"1525": ["163.163.163.2"]}))
        self.assertIn(u"不是实例主机 IP 10.0.0.5", result["why"])
        # 任务里手动指定的连接地址最优先
        result = m.listener_addresses(info, dict(cfg, hostIp="10.9.8.7"), 1525, log)
        self.assertEqual((result["connect_host"], result["probe_hosts"]), ("10.9.8.7", {}))      # 探测也按手动地址
        self.assertIn(u"手动指定了连接地址 10.9.8.7", result["why"])
        # 主端口不在端点里：按连接地址
        result = m.listener_addresses(info, cfg, 1521, log)
        self.assertEqual((result["connect_host"], result["probe_hosts"]), ("10.0.0.5", {"1525": ["163.163.163.2"]}))
        self.assertIn(u"未报出端口 1521", result["why"])
        # IPv6 字面量端点不参与 IPv4 探测；端点主机是本机主机名时视同本机
        result = m.listener_addresses({"endpoints": [["[::1]", "1521"], ["", "1521"]]}, cfg, 1521, log)
        self.assertEqual(result["probe_hosts"], {"1521": ["10.0.0.5"]})
        with mock.patch.object(m.socket, "gethostname", return_value="db2"):
            result = m.listener_addresses({"endpoints": [["DB2", "1521"]]}, cfg, 1521, log)
        self.assertEqual(result["connect_host"], "10.0.0.5")

    def test_stamps_roundtrip_and_expiry(self):
        with mock.patch.dict(os.environ, {"TMPDIR": self._tmp()}):
            stamps = self.m.Stamps(self.log)
            try:
                self.assertTrue(stamps.enabled)
                self.assertEqual(stamps.get("k", 10), (None, None))
                stamps.put("k", {"rows": [1]}, self.log)
                self.assertEqual(stamps.get("k", 10), ({"rows": [1]}, mock.ANY))
                self.assertEqual(stamps.get("k", 0), (None, None))
                with mock.patch.object(self.m.time, "time", return_value=time.time() + 100):
                    self.assertEqual(stamps.get("k", 10), (None, mock.ANY))
            finally:
                shutil.rmtree(stamps.root, ignore_errors=True)

    def _tmp(self):
        root = REPO_ROOT / "tmp"
        root.mkdir(exist_ok=True)
        return tempfile.mkdtemp(prefix="oracle-unit-", dir=str(root))

    def test_ora_hints_cover_common_codes(self):
        for code in ("1017", "28000", "12170", "12541", "12505", "12514"):
            self.assertIn(code, self.m.ORA_HINTS)
            self.assertTrue(all(self.m.ORA_HINTS[code]))
        self.assertEqual(self.m.ora_code_text(1017), "ORA-01017")
        self.assertEqual(self.m.ora_code_text(-2), "CONNECT_TIMEOUT")
        self.assertEqual(self.m.extract_ora_code("ERROR:\nORA-12541: TNS:no listener"), 12541)

    def test_su_runs_tool_as_process_user(self):
        m = self.m
        with mock.patch.object(m, "current_user", return_value="root"), \
                mock.patch.object(m, "user_exists", return_value=True), \
                mock.patch.object(m, "run_command", return_value=(0, "out", "", False)) as run:
            rc, out, err, expired, mode = m.run_as_user(["/h/bin/sqlplus", "-S", "-L", "/nolog"], "grid",
                                                        {"NLS_LANG": m.DEFAULT_NLS}, "stdin", 5, self.log, "x")
        self.assertEqual((rc, mode), (0, "su"))
        argv = run.call_args[0][0]
        self.assertEqual(argv[:3], ["su", "-", "grid"])
        command = argv[4]
        self.assertTrue(command.startswith("'env' 'NLS_LANG=AMERICAN_AMERICA.AL32UTF8' '/h/bin/sqlplus' '-S' '-L' '/nolog'"), command)
        self.assertEqual(run.call_args[0][1], "stdin")
        self.assertFalse(command.endswith("2>&1"), "非 sqlplus 调用不合并 stderr")
        with mock.patch.object(m, "current_user", return_value="root"), \
                mock.patch.object(m, "user_exists", return_value=True), \
                mock.patch.object(m, "run_command", return_value=(0, "out", "", False)) as run:
            m.run_as_user(["/h/bin/sqlplus", "-S", "-L", "/nolog"], "grid", {"NLS_LANG": m.DEFAULT_NLS}, "stdin", 5,
                          self.log, "x", merge_stderr=True)
        self.assertTrue(run.call_args[0][0][4].endswith("'/nolog' 2>&1"), run.call_args[0][0][4])
        with mock.patch.object(m, "current_user", return_value="easyops"), \
                mock.patch.object(m, "user_exists", return_value=False), \
                mock.patch.object(m, "run_command", return_value=(0, "out", "", False)) as run:
            m.run_as_user(["/h/bin/sqlplus"], "grid", {}, "stdin", 5, self.log, "x", merge_stderr=True)
        self.assertEqual(run.call_args[1].get("merge_stderr"), True)      # 直接执行：在 Popen 里合并
        self.assertEqual(run.call_args[0][0], ["/h/bin/sqlplus"])

    def test_su_denied_falls_back_to_agent_user(self):
        m = self.m
        with mock.patch.object(m, "current_user", return_value="easyops"), \
                mock.patch.object(m, "user_exists", return_value=True), \
                mock.patch.object(m, "run_command", side_effect=[(1, "", "su: Authentication failure", False), (0, "ok", "", False)]) as run:
            rc, out, _err, _expired, mode = m.run_as_user(["/h/bin/sqlplus"], "grid", {}, None, 5, self.log, "x")
        self.assertEqual((rc, out, mode), (0, "ok", "direct"))
        self.assertEqual(run.call_count, 2)
        self.assertEqual([item["code"] for item in self.log.problems], ["SU_DENIED"])


class Oracle19cCompatibilityTest(unittest.TestCase):
    """兼容基线 Oracle 19.0：SQL 引用的数据字典对象与列必须落在 19c 白名单内（白名单按 Oracle 19c 参考手册列 out）。"""

    VIEWS = {
        "v$instance": {"instance_name", "host_name", "version", "startup_time", "status", "archiver", "instance_role", "thread#", "instance_number"},
        "v$sysmetric": {"group_id", "metric_name", "value"},
        "v$system_parameter": {"name", "value"},
        "v$session": {"status", "type", "blocking_session", "blocking_session_status", "seconds_in_wait"},
        "gv$session": {"inst_id", "status"},
        "v$active_session_history": {"sample_time", "session_state", "wait_class"},
        "v$osstat": {"stat_name", "value"},
        "v$pgastat": {"name", "value"},
        "v$sgastat": {"pool", "name", "bytes"},
        "v$recovery_file_dest": {"space_limit", "space_used", "space_reclaimable", "number_of_files"},
        "v$restore_point": set(), "v$process": set(), "v$datafile": set(),
        "v$log": {"status"},
        "v$database": {"name", "open_mode", "database_role", "force_logging", "log_mode"},
        "v$pdbs": {"name", "open_mode"},
        "v$archive_dest": {"dest_name", "status", "log_sequence", "error"},
        "dba_data_files": {"file_id", "file_name", "tablespace_name", "bytes", "maxbytes"},
        "dba_tablespaces": {"tablespace_name", "contents", "status"},
        "dba_free_space": {"file_id", "bytes"},
        "dba_temp_files": {"tablespace_name", "status", "bytes", "blocks", "maxbytes"},
        "v$temp_space_header": {"tablespace_name", "free_bytes"},
        "gv$sort_segment": {"tablespace_name", "used_blocks"},
        "v$parameter": {"name", "value"},
        "v$asm_diskgroup": {"name", "total_mb", "usable_file_mb", "type", "offline_disks"},
        "dba_users": {"username", "expiry_date"},
    }

    def setUp(self):
        self.m = module()

    def section_texts(self):
        texts = {}
        for section in re.findall(r"^PROMPT @@BEGIN (\S+)$", self.m.SQL_MAIN, re.M):
            start = self.m.SQL_MAIN.index("PROMPT @@BEGIN %s\n" % section) + len("PROMPT @@BEGIN %s\n" % section)
            end = self.m.SQL_MAIN.index("PROMPT @@END %s" % section, start)
            texts[section] = self.m.SQL_MAIN[start:end]
        return texts

    def test_views_exist_in_19c(self):
        used = set(re.findall(r"\b((?:gv\$|v\$|dba_)[a-z_]+)", self.m.SQL_MAIN))
        self.assertEqual(used - set(self.VIEWS), set(), "SQL 引用了 19c 白名单之外的数据字典对象")
        self.assertEqual(used, set(self.VIEWS), "白名单里有 SQL 未使用的视图，请同步清理")

    def test_qualified_columns_exist_in_19c(self):
        checked = 0
        for section, text in self.section_texts().items():
            aliases = dict((alias, view) for view, alias in re.findall(r"\b((?:gv\$|v\$|dba_)[a-z_]+)\s+([a-z][a-z0-9_]*)\b", text))
            for alias, column in re.findall(r"\b([a-z][a-z0-9_]*)\.([a-z_#][a-z0-9_$#]*)", text):
                if alias in aliases:
                    self.assertIn(column, self.VIEWS[aliases[alias]], "%s: %s.%s 不在 19c 列清单" % (section, alias, column))
                    checked += 1
        self.assertGreater(checked, 30)

    def test_tablespace_query_keeps_official_zabbix_shape(self):
        texts = self.section_texts()
        for token in ("dba_free_space GROUP BY file_id", "f.file_id (+)", "GREATEST(ddf.bytes, ddf.maxbytes)"):
            self.assertIn(token, texts["tablespace"])
        # 临时表空间的备用查询保持官方 Zabbix by ODBC 模板的写法；主查询改用 v$temp_space_header（Agent 2 模板授权清单里的视图）
        for token in ("gv$sort_segment", "dba_temp_files", "name = 'db_block_size'", "CASE WHEN dtf.maxbytes = 0 THEN dtf.bytes ELSE dtf.maxbytes END"):
            self.assertIn(token, texts["temptbs_alt"])
        self.assertIn("SUM(h.free_bytes) FROM v$temp_space_header", texts["temptbs"])

    def test_sqlplus_setup_options_valid_for_19c(self):
        for line in self.m.SQLPLUS_SETUP.splitlines():
            if line.startswith("SET "):
                for option in line.split()[1::2]:
                    self.assertIn(option, {"ECHO", "FEEDBACK", "HEADING", "PAGESIZE", "LINESIZE", "TRIMSPOOL", "TRIMOUT",
                                           "TAB", "VERIFY", "RECSEP", "NEWPAGE", "DEFINE"})


# ===========================================================================
# 端到端回放
# ===========================================================================
class OracleMonitorReplayTest(TempDirMixin, unittest.TestCase):
    def test_local_listener_collects_listener_and_database_metrics(self):
        records, result = self.listener_run()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")
        self.assertTrue(result.stdout.decode("utf-8").strip().startswith("["))
        table = values(records)
        base = {"oracleInstanceId": "66252854df771", "instanceName": "LISTENER", "hostIp": "127.0.0.1", "port": "1521"}
        db = dict(base, dbInstance="assp1")
        self.assertEqual(pick(table, "oracle_collect_success"), [1.0])
        self.assertEqual(pick(table, "oracle_ping"), [1.0])
        self.assertEqual(pick(table, "oracle_last_error_code"), [0.0])
        self.assertEqual(pick(table, "oracle_db_instance_count"), [1.0])
        self.assertEqual(table[("oracle_instance_status", tuple(sorted(db.items())))], 3.0)
        self.assertEqual(table[("oracle_uptime", tuple(sorted(db.items())))], 3665493.0)
        self.assertEqual(table[("oracle_session_count", tuple(sorted(db.items())))], 252.0)
        self.assertEqual(table[("oracle_sessions_usage_pct", tuple(sorted(db.items())))], round(252 * 100.0 / 15488, 2))
        self.assertEqual(table[("oracle_processes_usage_pct", tuple(sorted(db.items())))], 5.0)
        self.assertEqual(table[("oracle_datafiles_usage_pct", tuple(sorted(db.items())))], 6.5)
        self.assertEqual(table[("oracle_pga_usage_pct", tuple(sorted(db.items())))], round(3011518464 * 100.0 / 40348155904, 2))
        self.assertEqual(table[("oracle_active_sessions", tuple(sorted(db.items())))], 0.025)
        self.assertEqual(table[("oracle_buffer_cache_hit_ratio", tuple(sorted(db.items())))], 100.0)
        self.assertEqual(table[("oracle_listener_status", tuple(sorted(base.items())))], 1.0)
        self.assertEqual(table[("oracle_listener_uptime_seconds", tuple(sorted(base.items())))], 93599.0)
        self.assertEqual(table[("oracle_listener_service_count", tuple(sorted(base.items())))], 4.0)
        self.assertEqual(table[("oracle_listener_instance_ready", tuple(sorted(base.items())))], 4.0)
        self.assertEqual(table[("oracle_port_status", tuple(sorted(base.items())))], 0.0)   # 127.0.0.1:1521 无监听
        keys = set(metric for metric, _dims in table)
        self.assertIn("oracle_db_open_mode", keys)
        self.assertIn("oracle_tbs_used_file_pct", keys)
        self.assertIn("oracle_asm_used_pct", keys)
        self.assertIn("oracle_user_expire_password", keys)
        self.assertNotIn("oracle_host_cpu_utilization", keys)      # 60 秒组里套件不使用的指标不输出
        emitted = set(keys)
        self.assertEqual(len(emitted), 110)
        self.assertFalse(emitted - set(module().EXPECTED_METRICS))
        self.assertFalse([key for key in emitted if key.startswith("oracle_log_")])

    def test_tablespace_percentages_and_alarm_levels(self):
        records, _result = self.listener_run()
        table = values(records)
        rows = {}
        for (metric, dims), value in table.items():
            if "tablespace" in dict(dims):
                rows.setdefault(dict(dims)["tablespace"], {})[metric] = value
        self.assertEqual(rows["SYSTEM"]["oracle_tbs_used_file_pct"], round((1073741824 - 304087040) * 100.0 / 1073741824, 2))
        self.assertEqual(rows["SYSTEM"]["oracle_tbs_used_pct"], round(1073741824 * 100.0 / 32212254720, 2))
        self.assertEqual(rows["ASSP2022"]["oracle_tbs_used_file_pct"], 97.5)
        self.assertEqual(rows["ASSP2021"]["oracle_tbs_extent_alarm_level"], 2.0)   # >90% 且剩余 10GiB
        self.assertEqual(rows["ASSP2024"]["oracle_tbs_extent_alarm_level"], 1.0)   # >90% 且剩余 20GiB
        self.assertEqual(rows["ASSP2023"]["oracle_tbs_extent_alarm_level"], 0.0)
        self.assertEqual(rows["OFFLINE_TS"]["oracle_tbs_status"], 2.0)
        self.assertEqual(rows["TEMP"]["oracle_tbs_file_count"], 1.0)
        for name, row in rows.items():
            for metric in ("oracle_tbs_alloc_bytes", "oracle_tbs_max_bytes", "oracle_tbs_free_bytes", "oracle_tbs_used_bytes",
                           "oracle_tbs_used_file_pct", "oracle_tbs_used_pct", "oracle_tbs_status",
                           "oracle_tbs_allow_free_bytes", "oracle_tbs_extent_alarm_level", "oracle_tbs_file_count"):
                self.assertIn(metric, row, "%s 缺 %s" % (name, metric))

    def test_section_error_report_is_attributed_to_its_section(self):
        """某段没授权：报错行（含回显的出错语句）归到这一段，诊断直接给出授权语句，其他段照常输出。"""
        records, result = self.listener_run(stub={"FAIL_SECTION": "asm,concurrency", "STDERR_SECTION": "asm"}, log_level="DEBUG")
        output = result.stdout.decode("utf-8")
        table = values(records)
        self.assertEqual(pick(table, "oracle_collect_success"), [1.0])
        self.assertEqual(pick(table, "oracle_metric_error_count"), [2.0])
        self.assertEqual(pick(table, "oracle_instance_status"), [3.0])
        self.assertFalse([key for key in set(metric for metric, _dims in table) if key.startswith("oracle_asm_")])
        self.assertFalse([key for key in set(metric for metric, _dims in table) if key == "oracle_session_concurrency_rate"])
        self.assertRegexpMatches(output, r"\[DIAGNOSIS\] \d+\. \[WARN\] ASM_SECTION_ERROR")
        self.assertIn("ORA-00942: table or view does not exist", output)
        self.assertIn(u"请 DBA 执行：GRANT SELECT ON sys.v_$asm_diskgroup TO zabbix_mon；", output)
        self.assertIn(u"GRANT SELECT ON sys.v_$active_session_history TO zabbix_mon；GRANT SELECT ON sys.v_$osstat TO zabbix_mon", output)
        self.assertNotIn("unparsed", output)
        self.assertRegexpMatches(output, r"SQL 段解析：共 %d 段，%d 段有数据，2 段报错（(?:concurrency、asm|asm、concurrency)）" % (
            len(module().SQL_SECTIONS), len(module().SQL_SECTIONS) - 2))

    def test_temp_tablespace_falls_back_to_alternative_query(self):
        # 主查询（v$temp_space_header）没授权：用备用查询的数据，这条报错不进诊断，TEMP 只算一次
        records, result = self.listener_run(stub={"FAIL_SECTION": "temptbs"}, log_level="DEBUG")
        output = result.stdout.decode("utf-8")
        table = values(records)
        temp = [value for (metric, dims), value in table.items()
                if metric == "oracle_tbs_file_count" and dict(dims)["tablespace"] == "TEMP"]
        self.assertEqual(temp, [1.0])
        self.assertEqual(pick(table, "oracle_metric_error_count"), [0.0])
        self.assertNotIn("TEMPTBS", output)
        self.assertIn("temptbs_alt 有数据，另一条查询的报错不计入诊断", output)
        self.assertEqual(len([1 for (metric, dims) in table if metric == "oracle_tbs_used_pct"]), 10)
        # 两条都没授权：两条报错都列出，临时表空间没有指标，永久表空间不受影响
        records, result = self.listener_run(instanceId="oracle-test-temptbs", stub={"FAIL_SECTION": "temptbs,temptbs_alt"})
        table = values(records)
        self.assertEqual(pick(table, "oracle_metric_error_count"), [2.0])
        self.assertFalse([1 for (metric, dims) in table if metric.startswith("oracle_tbs_") and dict(dims)["tablespace"] == "TEMP"])
        self.assertEqual(len([1 for (metric, dims) in table if metric == "oracle_tbs_used_pct"]), 9)
        self.assertEqual(pick(table, "oracle_collect_success"), [1.0])

    def test_main_query_timeout_keeps_sections_already_returned(self):
        """最后一段卡住：主查询被超时终止，但已返回的段照常出指标，并提示卡在哪一段。"""
        records, result = self.listener_run(stub={"HANG_SECTION": "asm"}, commandTimeout=5, log_level="DEBUG")
        output = result.stdout.decode("utf-8")
        table = values(records)
        self.assertEqual(pick(table, "oracle_collect_success"), [1.0])
        self.assertEqual(pick(table, "oracle_instance_status"), [3.0])
        self.assertFalse([key for key in set(metric for metric, _dims in table) if key.startswith("oracle_asm_")])
        self.assertRegexpMatches(output, r"\[DIAGNOSIS\] \d+\. \[WARN\] SQLPLUS_TIMEOUT_PARTIAL")
        self.assertIn(u"已返回的 %d 段照常出指标，卡在 asm 段，它后面的段本次没有指标" % (len(module().SQL_SECTIONS) - 1), output)
        self.assertIn(u"卡住的段依赖 v$asm_diskgroup", output)

    def test_tablespace_filters(self):
        records, _result = self.listener_run(tablespaceFilter="^ASSP", tablespaceExclude="ASSP2021|ASSP2022", dbNameExclude="")
        names = set(dict(dims)["tablespace"] for _metric, dims in values(records) if "tablespace" in dict(dims))
        self.assertEqual(names, {"ASSP2023", "ASSP2024"})
        pdbs = set(dict(dims)["pdbName"] for _metric, dims in values(records) if "pdbName" in dict(dims))
        self.assertEqual(pdbs, {"PDB$SEED", "ASSP_PDB"})

    def test_pdb_seed_excluded_by_default(self):
        records, _result = self.listener_run()
        pdbs = set(dict(dims)["pdbName"] for _metric, dims in values(records) if "pdbName" in dict(dims))
        self.assertEqual(pdbs, {"ASSP_PDB"})

    def test_archive_destination_metrics(self):
        records, _result = self.listener_run()
        table = values(records)
        dest = [dims for metric, dims in table if metric == "oracle_archivelog_error_flag" and table[(metric, dims)] == 1.0]
        self.assertEqual(dict(dest[0])["destName"], "LOG_ARCHIVE_DEST_2")
        self.assertEqual(table[("oracle_archivelog_log_status", dest[0])], 1.0)
        self.assertEqual(pick(table, "oracle_metric_error_count"), [0.0])   # 数据里的 ORA 文本不算执行错误

    def test_rac_node_sessions_merged_per_node(self):
        records, _result = self.listener_run()
        nodes = {}
        for row in records:
            if "racNode" in row["dims"]:
                nodes[row["dims"]["racNode"]] = row["vals"]
        self.assertEqual(nodes, {"1": {"oracle_node_session_active": 232.0, "oracle_node_session_inactive": 20.0},
                                 "2": {"oracle_node_session_active": 245.0, "oracle_node_session_inactive": 35.0}})

    def test_asm_and_scan_listeners_collect_listener_metrics_only(self):
        for process, name, port in ((REF_ASM, "ASMNET1LSNR_ASM", "1525"), (REF_SCAN, "LISTENER_SCAN1", "1521")):
            records, result = self.listener_run(name=name, process=process)
            self.assertEqual(result.returncode, 0)
            metrics = set(key for row in records for key in row["vals"])
            self.assertEqual(dict((row["dims"]["instanceName"], row["dims"]["port"]) for row in records), {name: port})
            self.assertFalse([key for key in metrics if key.startswith(("oracle_session", "oracle_tbs", "oracle_ping"))], metrics)
            self.assertIn("oracle_listener_status", metrics)
            self.assertIn("oracle_port_status", metrics)

    def test_scan_listener_collects_database_when_service_name_given(self):
        records, _result = self.listener_run(name="LISTENER_SCAN1", process=REF_SCAN, serviceName="assp")
        metrics = set(key for row in records for key in row["vals"])
        self.assertIn("oracle_collect_success", metrics)
        self.assertIn("oracle_tbs_used_pct", metrics)

    def test_listener_resolves_each_registered_database_instance(self):
        records, result = self.listener_run(name="LISTENER_MULTI", log_level="DEBUG")
        output = result.stdout.decode("utf-8")
        events = [json.loads(line[len("[DEBUG] "):]) for line in output.splitlines() if line.startswith("[DEBUG] ")]
        resolved = [item for item in events if item["stage"] == "db.resolve_targets"][0]
        self.assertEqual([item["sid"] for item in resolved["targets"]], ["assp1", "orcl2"])
        self.assertEqual(pick(values(records), "oracle_db_instance_count"), [2.0])

    def test_instance_process_uses_sid_from_process_name(self):
        process = {"pname": "ora_pmon_assp2", "cmdline": "ora_pmon_assp2", "user": "oracle", "ports": []}
        _records, result = self.listener_run(process=process, ports='["1521"]', log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        output = result.stdout.decode("utf-8")
        events = [json.loads(line[len("[DEBUG] "):]) for line in output.splitlines() if line.startswith("[DEBUG] ")]
        begin = [item for item in events if item["stage"] == "target.begin"][0]
        self.assertEqual((begin["name"], begin["port"], begin["port_source"]), ("assp2", 1521, mock.ANY))
        self.assertIn("(CONNECT_DATA=(SID=assp2))", output)          # 实例名取自进程名，端口回退到实例 ports
        preflight = [item for item in events if item["stage"] == "db.preflight_ok"][0]
        self.assertEqual(preflight["instance"], "assp2")

    def test_non_oracle_process_outputs_empty_array(self):
        result = self.run_script({"pname": "mysqld", "cmdline": "/usr/sbin/mysqld", "user": "mysql"}, username="u", password="p")
        self.assertEqual((result.returncode, result.stderr, result.stdout), (0, b"", b"[]\n"))
        result = self.run_script({"pname": "mysqld", "cmdline": "/usr/sbin/mysqld", "user": "mysql"}, log_level="DEBUG")
        self.assertEqual(result.stdout.decode("utf-8").splitlines()[:3],
                         ["COLLECT_ERROR:", DEBUG_NOTICE,
                          u"[VERDICT] 当前进程不是 Oracle 进程（tnslsnr / ora_*_<SID> / oracle<SID>），本轮不输出指标。"])

    def test_remote_mode_reports_port_and_marks_local_only_metrics_unavailable(self):
        records, result = self.listener_run(localMode="off", oracleHome=str(FIXTURES / "home"))
        self.assertEqual(result.returncode, 0)
        table = values(records)
        self.assertEqual(pick(table, "oracle_listener_process_count"), [-1.0])
        self.assertEqual(pick(table, "oracle_listener_status"), [0.0])     # 远端以 TCP 探测代表监听状态
        self.assertNotIn("oracle_listener_uptime_seconds", set(metric for metric, _d in table))
        self.assertEqual(pick(table, "oracle_collect_success"), [0.0])     # 远端拿不到 lsnrctl 注册实例，需 serviceName
        self.assertEqual(pick(table, "oracle_last_error_code"), [-1.0])
        records, _result = self.listener_run(localMode="off", serviceName="assp")
        self.assertEqual(pick(values(records), "oracle_collect_success"), [1.0])

    def test_port_reachable_when_socket_listens(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        port = str(server.getsockname()[1])
        try:
            process = dict(REF_LISTENER, ports=[port])
            records, _result = self.listener_run(process=process)
        finally:
            server.close()
        table = values(records)
        self.assertEqual(pick(table, "oracle_port_status"), [1.0])
        self.assertEqual(pick(table, "oracle_process_port_reachable"), [1.0])
        self.assertEqual({dict(dims)["port"] for metric, dims in table if metric == "oracle_port_status"}, {port})

    def test_port_override_and_instance_ports_fallback(self):
        records, _result = self.listener_run(port=2483)
        self.assertEqual({dict(dims)["port"] for metric, dims in values(records) if metric == "oracle_port_status"}, {"2483"})
        process = {"pname": "tnslsnr", "cmdline": "tnslsnr LISTENER", "user": "grid"}
        records, _result = self.listener_run(process=process, ports='["12761","1621"]')
        self.assertEqual({dict(dims)["port"] for metric, dims in values(records) if metric == "oracle_port_status"}, {"1621"})   # 取最小监听端口

    def test_auth_failure_sets_backoff_and_does_not_retry(self):
        counter = os.path.join(self.tmp, "counter.txt")
        stub = {"PASSWORD": "another-password", "COUNTER": counter}
        records, _result = self.listener_run(log_level="DEBUG", stub=stub)     # 第一次登录尝试即失败
        table = values(records)
        self.assertEqual(pick(table, "oracle_ping"), [0.0])
        self.assertEqual(pick(table, "oracle_collect_success"), [0.0])
        self.assertEqual(pick(table, "oracle_last_error_code"), [1017.0])
        self.assertNotIn("oracle_instance_status", set(metric for metric, _d in table))
        output = _result.stdout.decode("utf-8")
        self.assertIn(u"[VERDICT] 采集失败：1 个进程目标、1 个数据库实例中 1 个失败。", output)
        self.assertIn(u"数据库实例 assp1 采集失败（ORA-01017）", output)
        self.assertLess(output.index("[VERDICT] 采集失败"), output.index("[DIAGNOSIS] 1. [ERROR] ORA-01017"))
        self.assertLess(output.index("[DIAGNOSIS] 1. [ERROR] ORA-01017"), output.index("[DIAGNOSIS] 2. [WARN]"))   # 按严重度排序
        self.assertTrue(re.search(u"\\[SUMMARY\\] 未输出 \\d+ 项（数据库采集失败，见 \\[VERDICT\\]/\\[DIAGNOSIS\\]）：oracle_instance_status", output),
                        [line for line in output.splitlines() if line.startswith("[SUMMARY]")][:3])
        for attempt in range(2):   # 同一轮里后续进程复用失败结果，不再连库
            records, _result = self.listener_run(stub=stub, log_level="DEBUG" if attempt == 0 else "ERROR")
            if attempt == 0:
                self.assertIn("db.dedupe_reuse", _result.stdout.decode("utf-8"))
            self.assertEqual(pick(values(records), "oracle_last_error_code"), [1017.0])
        with io.open(counter, encoding="utf-8") as handle:
            self.assertEqual(handle.read().count("connect"), 1)
        records, _result = self.listener_run(stub=stub, log_level="DEBUG", dedupeWindowSeconds=0)
        self.assertIn("db.auth_backoff", _result.stdout.decode("utf-8"))   # 去重窗口之外仍受认证退避保护，不登录
        self.assertEqual(pick(values(records), "oracle_last_error_code"), [1017.0])
        with io.open(counter, encoding="utf-8") as handle:
            self.assertEqual(handle.read().count("connect"), 1)
        records, _result = self.listener_run(stub=stub, authBackoffSeconds=0, dedupeWindowSeconds=0)
        with io.open(counter, encoding="utf-8") as handle:
            self.assertEqual(handle.read().count("connect"), 2)   # 关闭退避和结果复用后立即重试

    def test_preflight_failure_skips_main_sql(self):
        counter = os.path.join(self.tmp, "counter.txt")
        for code, expected in (("12541", 12541.0), ("12505", 12505.0), ("28000", 28000.0)):
            records, _result = self.listener_run(stub={"ORA": code, "COUNTER": counter}, instanceId="i-" + code)
            table = values(records)
            self.assertEqual(pick(table, "oracle_last_error_code"), [expected])
            self.assertEqual(pick(table, "oracle_collect_success"), [0.0])
            self.assertEqual(pick(table, "oracle_db_instance_count"), [0.0])
        with io.open(counter, encoding="utf-8") as handle:
            self.assertEqual(handle.read().count("connect"), 3)   # 每轮只有预检一次登录

    def test_connect_timeout_is_bounded(self):
        started = time.time()
        records, _result = self.listener_run(stub={"SLEEP": "4"}, preflightTimeout=1, instanceId="timeout-case")
        self.assertLess(time.time() - started, 3.5)
        self.assertEqual(pick(values(records), "oracle_last_error_code"), [-2.0])

    def test_sqlplus_missing_reports_actionable_error(self):
        records, result = self.listener_run(oracleHome="/nonexistent/oracle/home", log_level="DEBUG", instanceId="no-sqlplus",
                                            serviceName="assp")
        output = result.stdout.decode("utf-8")
        self.assertEqual(pick(values(records), "oracle_last_error_code"), [-3.0])
        self.assertIn("[DIAGNOSIS]", output)
        self.assertIn("Oracle 19c Instant Client", output)
        self.assertIn("[DIAGNOSIS]    处理: 本地监控：确认数据库或 Grid Infrastructure 已安装", output)
        self.assertNotIn("sqlplus.preflight", output)            # 预检没有被执行

    def test_section_privilege_errors_are_isolated_with_grant_hint(self):
        records, result = self.listener_run(stub={"FAIL_SECTION": "asm,concurrency"}, log_level="DEBUG", instanceId="priv-case")
        output = result.stdout.decode("utf-8")
        table = values(records)
        self.assertEqual(pick(table, "oracle_collect_success"), [1.0])
        self.assertEqual(pick(table, "oracle_metric_error_count"), [2.0])
        self.assertIn("oracle_session_count", set(metric for metric, _d in table))
        self.assertNotIn("oracle_asm_used_pct", set(metric for metric, _d in table))
        self.assertIn("ASM_SECTION_ERROR", output)
        self.assertIn("CONCURRENCY_SECTION_ERROR", output)
        self.assertIn("GRANT SELECT ON sys.v_$active_session_history", output)

    def test_same_database_instance_deduplicated_across_process_groups(self):
        counter = os.path.join(self.tmp, "counter.txt")
        stub = {"COUNTER": counter}
        pmon = {"pname": "ora_pmon_assp1", "cmdline": "ora_pmon_assp1", "user": "oracle"}
        smon = {"pname": "ora_smon_assp1", "cmdline": "ora_smon_assp1", "user": "oracle"}
        first, _result = self.listener_run(process=pmon, stub=stub, localMode="off")
        second, _result = self.listener_run(process=smon, stub=stub, localMode="off")
        with io.open(counter, encoding="utf-8") as handle:
            self.assertEqual(handle.read().count("connect"), 2)    # 预检 + 主查询各一次，第二个进程组复用结果
        self.assertEqual(pick(values(first), "oracle_instance_status"), pick(values(second), "oracle_instance_status"))
        third, _result = self.listener_run(process=smon, stub=stub, localMode="off", dedupeWindowSeconds=0)
        with io.open(counter, encoding="utf-8") as handle:
            self.assertEqual(handle.read().count("connect"), 4)
        self.assertEqual(pick(values(third), "oracle_collect_success"), [1.0])

    def test_logs_scanned_once_per_instance_within_time_window(self):
        now = time.time()
        crs_dir = os.path.join(self.tmp, "grid", "diag", "crs", "db1", "crs", "trace")
        db_dir = os.path.join(self.tmp, "oracle", "diag", "rdbms", "assp", "assp1", "trace")
        home = os.path.join(self.tmp, "home", "oracle")
        for folder in (crs_dir, db_dir, home):
            os.makedirs(folder)
        stamp = lambda age: time.strftime("%Y-%m-%dT%H:%M:%S.000000+08:00", time.gmtime(now - age + 8 * 3600))
        io.open(os.path.join(crs_dir, "alert.log"), "w", encoding="utf-8").write(
            stamp(3 * 86400) + " [CRSD] CRS-1608: old eviction\n" + stamp(90) + " [CRSD] CRS-1607: recent eviction\n")
        io.open(os.path.join(db_dir, "alert_assp1.log"), "w", encoding="utf-8").write(
            stamp(60) + "\nORA-27072: File I/O error\n" + stamp(7200) + "\nORA-27072: old error\n")
        io.open(os.path.join(home, "rman_20261210.log"), "w", encoding="utf-8").write(
            "RMAN-03009: failure of backup command at %s\nRMAN-03002: failure at %s\n" % (
                time.strftime("%m/%d/%Y %H:%M:%S", time.localtime(now - 120)),
                time.strftime("%m/%d/%Y %H:%M:%S", time.localtime(now - 90000))))
        paths = "\n".join([os.path.join(crs_dir, "alert.log"), os.path.join(db_dir, "alert_*.log"), os.path.join(home, "rman_*.log")])
        first, _result = self.listener_run(logPaths=paths)
        second, _result = self.listener_run(name="ASMNET1LSNR_ASM", process=REF_ASM, logPaths=paths)
        logs = dict((metric, value) for (metric, _dims), value in values(first).items() if metric.startswith("oracle_log_"))
        self.assertEqual(len(logs), 10)
        self.assertEqual((logs["oracle_log_crs_1607"], logs["oracle_log_crs_1608"]), (1.0, 0.0))
        self.assertEqual(logs["oracle_log_ora_27072"], 1.0)
        self.assertEqual((logs["oracle_log_rman_03009"], logs["oracle_log_rman_03002"]), (1.0, 0.0))
        self.assertEqual(logs["oracle_log_crs_1612"], 0.0)
        log_rows = [row for row in first if any(key.startswith("oracle_log_") for key in row["vals"])]
        self.assertEqual(log_rows[0]["dims"], {"oracleInstanceId": "66252854df771", "hostIp": "127.0.0.1"})
        self.assertFalse([key for row in second for key in row["vals"] if key.startswith("oracle_log_")])
        records, _result = self.listener_run(logPaths=paths, localMode="off")
        self.assertFalse([key for row in records for key in row["vals"] if key.startswith("oracle_log_")])

    def test_listener_without_registered_database_reports_unresolved_target(self):
        # 本地监听器已停止（lsnrctl 报 TNS-12541）且未配置 serviceName：给出"未发现数据库实例"诊断与失败状态
        _records, result = self.listener_run(name="NOPE", log_level="DEBUG", instanceId="unresolved-case")
        output = result.stdout.decode("utf-8")
        self.assertIn("DB_TARGET_UNRESOLVED", output)
        self.assertIn("LISTENER_DOWN", output)
        records, result = self.listener_run(name="NOPE", instanceId="unresolved-case")
        table = values(records)
        self.assertEqual((pick(table, "oracle_collect_success"), pick(table, "oracle_last_error_code")), ([0.0], [-1.0]))
        self.assertEqual(pick(table, "oracle_listener_status"), [0.0])
        # 填 serviceName 后直接按服务名连接
        records, _result = self.listener_run(name="NOPE", instanceId="unresolved-case", serviceName="assp")
        self.assertEqual(pick(values(records), "oracle_collect_success"), [1.0])
        # 注册状态非 READY 的实例也会被采集，并计入非就绪数
        records, _result = self.listener_run(name="LISTENER_NOTREADY", instanceId="unresolved-case")
        self.assertEqual(pick(values(records), "oracle_listener_instance_not_ready"), [1.0])
        self.assertEqual(pick(values(records), "oracle_listener_instance_ready"), [0.0])
        self.assertEqual(pick(values(records), "oracle_collect_success"), [1.0])


class OracleMonitorExtraReplayTest(TempDirMixin, unittest.TestCase):
    def test_info_and_warn_levels_keep_stdout_pure_json(self):
        for level in ("INFO", "WARN"):
            _records, result = self.listener_run(log_level=level)
            self.assertTrue(result.stdout.decode("utf-8").strip().startswith("["), level)
            self.assertEqual(result.stderr, b"")

    def test_logs_auto_discovered_from_process_working_directory(self):
        now = time.time()
        base = os.path.join(self.tmp, "app", "grid")
        os.makedirs(os.path.join(base, "crsdata", "db1", "core"))
        trace = os.path.join(base, "diag", "crs", "db1", "crs", "trace")
        os.makedirs(trace)
        io.open(os.path.join(trace, "alert.log"), "w", encoding="utf-8").write(
            time.strftime("%Y-%m-%dT%H:%M:%S.000000+08:00", time.gmtime(now - 30 + 8 * 3600)) + " [CRSD] CRS-5504: node down\n")
        process = dict(REF_LISTENER, cwd=os.path.join(base, "crsdata", "db1", "core"))
        records, result = self.listener_run(process=process, log_level="DEBUG")
        table = values(records)
        self.assertEqual(pick(table, "oracle_log_crs_5504"), [1.0])
        self.assertEqual(pick(table, "oracle_log_crs_1607"), [0.0])
        self.assertIn('"log.discover"', result.stdout.decode("utf-8"))

    def test_process_list_with_mixed_processes(self):
        process = [{"pname": "mysqld", "cmdline": "/usr/sbin/mysqld", "user": "mysql"},
                   dict(REF_LISTENER, ports=["1521"])]
        records, result = self.listener_run(process=process)
        self.assertEqual(result.returncode, 0)
        self.assertEqual({row["dims"]["instanceName"] for row in records}, {"LISTENER"})
        self.assertIn("oracle_collect_success", set(key for row in records for key in row["vals"]))

    def test_collect_database_switch(self):
        records, _result = self.listener_run(collectDatabase="false")
        metrics = set(key for row in records for key in row["vals"])
        self.assertIn("oracle_listener_status", metrics)
        self.assertFalse([key for key in metrics if key in ("oracle_collect_success", "oracle_ping", "oracle_tbs_used_pct")])

    def test_connect_address_is_editable_and_local_check_uses_instance_ip(self):
        """监听不在主机 IP 上（VIP / SCAN IP）：把连接地址改成别的地址后，sqlplus 连该地址；
        执行节点是否数据库主机仍按实例主机 IP 判断，本机的 lsnrctl / 进程数 / 日志照常采集。"""
        _records, result = self.listener_run(process=dict(REF_LISTENER, ports=["1521"]), hostIp="127.0.0.3", localMode="auto",
                                             log_level="DEBUG")
        output = result.stdout.decode("utf-8")
        self.assertIn('CONNECT zabbix_mon/"<redacted>"@(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=127.0.0.3)(PORT=1521))(CONNECT_DATA=(SID=assp1)))', output)
        self.assertIn(u"；任务指定的连接地址 127.0.0.3", output)
        self.assertIn(u"任务里手动指定了连接地址 127.0.0.3，探测和连接都用它", output)
        self.assertIn(u"[VERDICT] LISTENER（本地监听器，127.0.0.3:1521）；监听器运行中", output)
        table = values(json.loads(output.split("\nMETRICS:\n", 1)[1]))
        self.assertEqual(pick(table, "oracle_collect_success"), [1.0])                    # sqlplus 连的是改后的地址
        self.assertEqual(pick(table, "oracle_listener_process_count"), [0.0])             # 本机模式才输出进程数
        self.assertEqual(sorted(set(dict(dims)["hostIp"] for metric, dims in table if metric == "oracle_port_status")), ["127.0.0.3"])
        events = [json.loads(line[len("[DEBUG] "):]) for line in output.splitlines() if line.startswith("[DEBUG] ")]
        self.assertTrue([item for item in events if item["stage"] == "lsnrctl.parsed"])
        # 旧任务没有注入 instanceIp：退回用连接地址判断，改成一个非本机地址后就按远程处理
        records, _result = self.listener_run(process=dict(REF_LISTENER, ports=["1521"]), hostIp="127.0.0.3", instanceIp="",
                                             localMode="auto")
        self.assertEqual(pick(values(records), "oracle_listener_process_count"), [-1.0])

    @staticmethod
    def _listen(address, port):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((address, port))
        server.listen(8)
        return server

    def test_listener_bound_to_another_address_is_probed_and_connected_there(self):
        """真实现场：监听器绑定在 VIP / 私网地址上，不在实例主机 IP 上。
        旧逻辑拿主机 IP 去探测会报「端口不可达」；现在按 lsnrctl 报出的地址探测和连接，指标维度的主机 IP 不变。"""
        server = self._listen("127.0.0.2", 1521)          # 监听器只绑在 127.0.0.2
        try:
            process = {"cmdline": "/u01/app/19.0.0/grid/bin/tnslsnr LISTENER_VIP -inherit", "pname": "tnslsnr",
                       "ports": ["1521"], "user": "grid"}
            records, result = self.listener_run(name="LISTENER_VIP", process=process, stub={"ENDPOINT_HOSTS": "keep"},
                                                log_level="DEBUG")
        finally:
            server.close()
        output = result.stdout.decode("utf-8")
        self.assertEqual(result.returncode, 0)
        table = values(records)
        self.assertEqual(pick(table, "oracle_port_status"), [1.0])                  # 主机 IP 127.0.0.1:1521 上没有监听，旧逻辑为 0
        self.assertEqual(pick(table, "oracle_process_port_reachable"), [1.0])
        self.assertNotIn("PORT_UNREACHABLE", output)
        self.assertIn(u"监听器只在 127.0.0.2 上监听端口 1521（不是实例主机 IP 127.0.0.1），改用该地址探测和连接", output)
        self.assertIn(u"[VERDICT] LISTENER_VIP（本地监听器，127.0.0.2:1521）；监听器运行中；数据库实例 assp1 采集成功", output)
        self.assertIn('(ADDRESS=(PROTOCOL=TCP)(HOST=127.0.0.2)(PORT=1521))(CONNECT_DATA=(SID=assp1))', output)
        self.assertEqual(sorted(set(dict(dims)["hostIp"] for _metric, dims in table)), ["127.0.0.1"])   # 维度仍记任务里的主机 IP
        # 同一个监听器，若手动指定了别的地址：仍按指定地址探测，探测不到如实报不可达
        _records, result = self.listener_run(name="LISTENER_VIP", process=process, stub={"ENDPOINT_HOSTS": "keep"},
                                             hostIp="127.0.0.3", log_level="DEBUG")
        output = result.stdout.decode("utf-8")
        self.assertIn(u"任务里手动指定了连接地址 127.0.0.3，探测和连接都用它", output)
        self.assertTrue(re.search(u"\\[DIAGNOSIS\\] \\d+\\. \\[WARN\\] PORT_UNREACHABLE$", output, re.M))
        self.assertIn(u"症状: 监听地址 127.0.0.3:1521 的 TCP 端口不可达", output)
        self.assertIn(u"执行 lsnrctl status LISTENER_VIP 查看 Listening Endpoints", output)

    def test_listener_on_all_addresses_keeps_instance_ip(self):
        """19c 默认 listener.ora 写法 HOST 为空（监听本机全部地址）：仍按实例主机 IP 探测和连接。"""
        server = self._listen("127.0.0.1", 1521)             # 监听全部地址 = 实例主机 IP 上也能连上
        try:
            process = {"cmdline": "/u01/app/19.0.0/grid/bin/tnslsnr LISTENER_ANY -inherit", "pname": "tnslsnr",
                       "ports": ["1521"], "user": "grid"}
            records, result = self.listener_run(name="LISTENER_ANY", process=process, stub={"ENDPOINT_HOSTS": "keep"},
                                                log_level="DEBUG")
        finally:
            server.close()
        output = result.stdout.decode("utf-8")
        self.assertIn(u"监听器监听本机全部地址的端口 1521，按实例主机 IP 127.0.0.1 探测和连接", output)
        self.assertIn("[VERDICT] LISTENER_ANY（本地监听器，127.0.0.1:1521）", output)
        self.assertEqual(pick(values(records), "oracle_port_status"), [1.0])
        self.assertNotIn("PORT_UNREACHABLE", output)

    @staticmethod
    def _fake_listener_process():
        """起一个命令行为 tnslsnr 的假进程（argv[0] 改名，不带监听名 → 默认 LISTENER），让采集脚本的 /proc 扫描能发现本地监听器。
        返回 (bash 进程, 清理函数)。"""
        holder = subprocess.Popen(["bash", "-c", "sleep 60 | exec -a tnslsnr cat"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

        def wait_ready():
            deadline = time.time() + 5
            while time.time() < deadline:
                for name in os.listdir("/proc"):
                    if not name.isdigit():
                        continue
                    try:
                        handle = open("/proc/" + name + "/cmdline", "rb")
                        try:
                            raw = handle.read()
                        finally:
                            handle.close()
                    except (IOError, OSError):
                        continue
                    if raw.split(b"\x00")[0] == b"tnslsnr":
                        return True
                time.sleep(0.1)
            return False

        def cleanup():
            try:
                os.killpg(holder.pid, signal.SIGKILL)
            except OSError:
                pass
            holder.wait()

        return wait_ready, cleanup

    def test_asm_listener_run_collects_database_end_to_end(self):
        """真机场景回放：进程列表第一个是 ASM 监听器，主机上有承担数据库实例的本地监听器 LISTENER。
        ASM 监听器那一轮就能采到数据库指标——平台 debug 只显示其中一轮时，看这一轮也能诊断数据库采集。"""
        wait_ready, cleanup = self._fake_listener_process()
        try:
            self.assertTrue(wait_ready(), "假监听进程没有起来")
            process = {"cmdline": "/u01/app/19.0.0/grid/bin/tnslsnr ASMNET1LSNR_ASM -no_crs_notify -inherit",
                       "pname": "tnslsnr", "ports": ["1525"], "user": "grid"}
            records, result = self.listener_run(process=process, log_level="DEBUG")
        finally:
            cleanup()
        output = result.stdout.decode("utf-8")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(output.splitlines()[2], u"[VERDICT] 采集成功：1 个进程目标、1 个数据库实例全部采集成功。")
        self.assertIn(u"[VERDICT] ASMNET1LSNR_ASM（ASM 监听器，127.0.0.1:1525）；监听器运行中；", output)
        self.assertIn(u"数据库实例 assp1 采集成功（19 行指标，经监听器 LISTENER）", output)
        self.assertIn(u"本机承担数据库实例的监听器：LISTENER（注册实例 assp1）", output)
        self.assertIn(u"连接目标：assp1（来源：本机监听器 LISTENER 的注册实例，地址 127.0.0.1:1521；", output)
        table = values(records)
        self.assertEqual(pick(table, "oracle_instance_status"), [3.0])
        self.assertEqual(pick(table, "oracle_collect_success"), [1.0])
        db_rows = [row for row in records if "dbInstance" in row["dims"] and "serviceName" not in row["dims"]]
        self.assertEqual(len(db_rows), 19)
        # 数据库指标按承担该实例的监听器记维度；ASM 监听器自己的监听器指标仍记在它自己名下
        self.assertEqual(sorted(set((row["dims"]["instanceName"], row["dims"]["port"]) for row in db_rows)), [("LISTENER", "1521")])
        own = [row for row in records if "oracle_listener_status" in row["vals"]]
        self.assertEqual([(row["dims"]["instanceName"], row["dims"]["port"]) for row in own], [("ASMNET1LSNR_ASM", "1525")])

    def test_run_user_override_is_used_for_tools(self):
        _records, result = self.listener_run(runUser="nobody-such-user", log_level="DEBUG")
        events = [json.loads(line[len("[DEBUG] "):]) for line in result.stdout.decode("utf-8").splitlines()
                  if line.startswith("[DEBUG] ")]
        source = [item for item in events if item["stage"] == "target.run_user"][0]
        self.assertEqual((source["run_user"], source["source"]), ("nobody-such-user", u"runUser 参数"))

    def test_instance_name_override_used_as_dimension_and_sid(self):
        _records, result = self.listener_run(name="ASMNET1LSNR_ASM", process=REF_ASM, instanceName="assp1", log_level="DEBUG")
        output = result.stdout.decode("utf-8")
        self.assertIn("(CONNECT_DATA=(SID=assp1))", output)
        begin = [json.loads(line[len("[DEBUG] "):]) for line in output.splitlines()
                 if line.startswith("[DEBUG] ") and '"target.begin"' in line][0]
        self.assertEqual(begin["name"], "assp1")      # instanceName 参数覆盖进程解析出的监听名


class OracleMonitorStampsTest(TempDirMixin, unittest.TestCase):
    def test_unusable_base_path_falls_back_to_temp_dir(self):
        m = module()
        temp = os.path.join(self.tmp, "tmpdir")
        os.mkdir(temp)
        with mock.patch.dict(os.environ, {"EASYOPS_BASE_PATH": os.path.join(self.tmp, "no-such-base")}), \
                mock.patch.object(m.tempfile, "gettempdir", return_value=temp):
            stamps = m.Stamps(m.DebugLog("DEBUG"))
        self.assertTrue(stamps.enabled)
        self.assertEqual(stamps.root, os.path.join(temp, m.STAMP_DIRNAME))
        stamps.put("k", {"rows": [1]}, m.DebugLog("DEBUG"))
        self.assertEqual(stamps.get("k", 10)[0], {"rows": [1]})

    def test_no_writable_directory_disables_cache_without_failing(self):
        m = module()
        log = m.DebugLog("DEBUG")
        readonly = os.path.join(self.tmp, "readonly")
        os.mkdir(readonly)
        os.chmod(readonly, 0o500)
        try:
            with mock.patch.dict(os.environ, {"EASYOPS_BASE_PATH": ""}), \
                    mock.patch.object(m.tempfile, "gettempdir", return_value=readonly):
                stamps = m.Stamps(log)
            self.assertFalse(stamps.enabled)
            stamps.put("k", {"rows": [1]}, log)                 # 关闭缓存后写入静默跳过，不抛异常
            self.assertEqual(stamps.get("k", 10), (None, None))
        finally:
            os.chmod(readonly, 0o700)
        stages = [entry[1]["stage"] for entry in log.entries if entry[0] == "event"]
        self.assertIn("stamp.candidate_failed", stages)
        self.assertIn("stamp.disabled", stages)


class OracleMonitorDbDiscoveryTest(TempDirMixin, unittest.TestCase):
    """数据库指标不依赖进程列表里是否有本地监听器：ASM / SCAN 监听器那一轮回退到本机承担数据库实例的监听器。"""

    def setUp(self):
        TempDirMixin.setUp(self)
        self.m = module()
        self.log = self.m.DebugLog("DEBUG")
        env = {
            "EASYOPS_COLLECTOR_instanceId": "inst-1", "EASYOPS_COLLECTOR_hostIp": "127.0.0.1",
            "EASYOPS_COLLECTOR_instanceIp": "127.0.0.1", "EASYOPS_COLLECTOR_installPath": "/u01/app/19.0.0/grid",
            "EASYOPS_COLLECTOR_username": "zabbix_mon", "EASYOPS_COLLECTOR_password": PASSWORD,
            "EASYOPS_COLLECTOR_oracleHome": str(FIXTURES / "home"), "EASYOPS_COLLECTOR_localMode": "on",
        }
        # Stamps 的缓存目录默认在系统临时目录；测试把它指到仓库 tmp 下
        with mock.patch.dict(os.environ, env), mock.patch.object(self.m.tempfile, "gettempdir", return_value=self.tmp):
            self.cfg = self.m.config(self.log)
            self.stamps = self.m.Stamps(self.log)
        self.ctx = {"local": True, "stamps": self.stamps, "listener_log_base": "", "target": None, "results": [], "db_failed": False}
        self.asm = self.m.classify(dict(REF_ASM), self.log)
        self.scan = self.m.classify(dict(REF_SCAN), self.log)
        self.listener = self.m.classify(dict(REF_LISTENER), self.log)
        # parse_lsnrctl 只解析内容；available=True 由 listener_status 执行成功后补上，这里直接给
        self.listener_info = dict(self.m.parse_lsnrctl((FIXTURES / "lsnrctl/status_LISTENER.txt").read_text(encoding="utf-8")), available=True)
        self.asm_info = dict(self.m.parse_lsnrctl((FIXTURES / "lsnrctl/status_ASMNET1LSNR_ASM.txt").read_text(encoding="utf-8")), available=True)
        self.empty_info = {"available": False, "up": False, "uptime": None, "tcp_ports": [], "endpoints": [],
                          "log_base": "", "instances": [], "errors": []}
        self.calls = []

    def status_by_name(self, target, cfg, log, run_user):
        if target["name"] == "LISTENER":
            return dict(self.listener_info)
        if target["name"] == "ASMNET1LSNR_ASM":
            return dict(self.asm_info)                      # ASM 监听器自己的 lsnrctl 是可用的，只是没注册数据库实例
        return dict(self.empty_info)

    def collect_ok(self, plan_dims, target, dbt, port, cfg, log, stamps, connect_host, key):
        self.calls.append((plan_dims["instanceName"], dbt["sid"], port, connect_host))
        status = {"oracle_ping": 1.0, "oracle_collect_success": 1.0, "oracle_last_error_code": 0.0,
                  "oracle_db_instance_count": 1.0, "oracle_metric_error_count": 0.0}
        return [{"dims": dict(plan_dims, dbInstance=dbt["sid"]), "vals": {"oracle_uptime": 3665493.0}}], status

    def collect_fail(self, plan_dims, target, dbt, port, cfg, log, stamps, connect_host, key):
        self.calls.append((plan_dims["instanceName"], dbt["sid"], port, connect_host))
        status = {"oracle_ping": 0.0, "oracle_collect_success": 0.0, "oracle_last_error_code": 1017.0,
                  "oracle_db_instance_count": 0.0, "oracle_metric_error_count": 0.0}
        return [], status

    @staticmethod
    def db_rows(rows):
        return [row for row in rows if "oracle_uptime" in row["vals"]]

    @staticmethod
    def status_rows(rows):
        return [row for row in rows if "oracle_collect_success" in row["vals"]]

    def test_db_role_modes(self):
        role = self.m.db_role
        self.assertEqual(role(self.listener, self.cfg)[0], "own")
        self.assertEqual(role(self.asm, self.cfg)[0], "fallback")
        self.assertEqual(role(self.scan, self.cfg)[0], "fallback")
        self.assertEqual(role(self.scan, dict(self.cfg, serviceName="assp"))[0], "own")
        self.assertEqual(role(self.m.classify({"pname": "ora_pmon_assp2", "cmdline": "ora_pmon_assp2", "user": "oracle"}, self.log), self.cfg)[0], "own")
        self.assertEqual(role(self.m.classify({"pname": "ora_pmon_+ASM2", "cmdline": "ora_pmon_+ASM2", "user": "grid"}, self.log), self.cfg)[0], "off")
        self.assertEqual(role(self.listener, dict(self.cfg, collectDatabase=False))[0], "off")
        self.assertEqual(self.m.registered_db_instances(self.listener_info), ["assp1"])      # 两个服务都注册了 assp1，只算一个

    def test_asm_listener_run_collects_database_via_local_db_listener_and_next_run_reuses(self):
        m = self.m
        with mock.patch.object(m, "proc_scan", return_value=({"LISTENER": 1, "ASMNET1LSNR_ASM": 1, "LISTENER_SCAN1": 1}, ["assp2"])), \
                mock.patch.object(m, "tcp_reachable", return_value=(True, "connected")), \
                mock.patch.object(m, "listener_status", side_effect=self.status_by_name), \
                mock.patch.object(m, "_collect_db_once", side_effect=self.collect_ok):
            rows_asm = m.collect_target(self.asm, self.cfg, self.log, self.ctx)
            rows_listener = m.collect_target(self.listener, self.cfg, self.log, self.ctx)
        # 三轮里只有最先执行的 ASM 监听器那一轮真正连库；连接目标是本机数据库监听器 LISTENER 的注册实例
        self.assertEqual(self.calls, [("LISTENER", "assp1", 1521, "9.132.63.142")])
        expected = {"oracleInstanceId": "inst-1", "instanceName": "LISTENER", "hostIp": "127.0.0.1", "port": "1521", "dbInstance": "assp1"}
        self.assertEqual([row["dims"] for row in self.db_rows(rows_asm)], [expected])
        self.assertEqual([row["dims"] for row in self.db_rows(rows_listener)], [expected])       # 后一轮复用，维度完全一样
        status_asm, status_listener = self.status_rows(rows_asm)[0], self.status_rows(rows_listener)[0]
        self.assertEqual((status_asm["dims"], status_listener["dims"]), (status_asm["dims"], status_listener["dims"]))
        self.assertEqual(status_asm["dims"]["instanceName"], "LISTENER")
        self.assertEqual((status_asm["vals"]["oracle_collect_success"], status_listener["vals"]["oracle_collect_success"]), (1.0, 1.0))
        # ASM 监听器自己的监听器指标仍在这一轮里，维度是它自己的名字和端口
        own = [row for row in rows_asm if "oracle_listener_status" in row["vals"]]
        self.assertEqual((own[0]["dims"]["instanceName"], own[0]["dims"]["port"]), ("ASMNET1LSNR_ASM", "1525"))
        self.assertEqual(self.ctx["results"][0]["db"], [{"target": "assp1", "via": "LISTENER", "ok": True, "code": 0.0, "rows": 1}])
        verdict = u"\n".join(m.verdict_lines(self.ctx["results"]))
        self.assertIn(u"数据库实例 assp1 采集成功（1 行指标，经监听器 LISTENER）", verdict)
        self.assertIn(u"[VERDICT] 采集成功：2 个进程目标、2 个数据库实例全部采集成功。", verdict)

    def test_scan_listener_run_reuses_result_of_first_run(self):
        m = self.m
        with mock.patch.object(m, "proc_scan", return_value=({"LISTENER": 1, "ASMNET1LSNR_ASM": 1, "LISTENER_SCAN1": 1}, ["assp2"])), \
                mock.patch.object(m, "tcp_reachable", return_value=(False, "refused")), \
                mock.patch.object(m, "listener_status", side_effect=self.status_by_name), \
                mock.patch.object(m, "_collect_db_once", side_effect=self.collect_ok):
            m.collect_target(self.scan, self.cfg, self.log, self.ctx)
            m.collect_target(self.asm, self.cfg, self.log, self.ctx)
            m.collect_target(self.listener, self.cfg, self.log, self.ctx)
        self.assertEqual(len(self.calls), 1)                                   # SCAN 轮先执行并连库，后两轮都复用

    def test_failure_is_recorded_once_and_reused_by_later_runs(self):
        m = self.m
        with mock.patch.object(m, "proc_scan", return_value=({"LISTENER": 1, "ASMNET1LSNR_ASM": 1}, ["assp2"])), \
                mock.patch.object(m, "tcp_reachable", return_value=(True, "connected")), \
                mock.patch.object(m, "listener_status", side_effect=self.status_by_name), \
                mock.patch.object(m, "_collect_db_once", side_effect=self.collect_fail):
            rows_asm = m.collect_target(self.asm, self.cfg, self.log, self.ctx)
            rows_listener = m.collect_target(self.listener, self.cfg, self.log, self.ctx)
        self.assertEqual(len(self.calls), 1)                                   # 同一轮里不重复尝试
        status_asm, status_listener = self.status_rows(rows_asm)[0], self.status_rows(rows_listener)[0]
        self.assertEqual(status_asm["vals"]["oracle_collect_success"], 0.0)
        self.assertEqual(status_asm["vals"]["oracle_last_error_code"], 1017.0)
        self.assertEqual(status_asm["dims"], status_listener["dims"])
        self.assertTrue(self.ctx["db_failed"])

    def test_no_local_database_listener_means_no_database_metrics_and_no_failure(self):
        m = self.m
        with mock.patch.object(m, "proc_scan", return_value=({"ASMNET1LSNR_ASM": 1, "LISTENER_SCAN1": 1}, ["+asm2"])), \
                mock.patch.object(m, "tcp_reachable", return_value=(False, "refused")), \
                mock.patch.object(m, "listener_status", side_effect=self.status_by_name), \
                mock.patch.object(m, "_collect_db_once", side_effect=self.collect_ok):
            rows = m.collect_target(self.asm, self.cfg, self.log, self.ctx)
        self.assertEqual((self.calls, self.status_rows(rows), self.db_rows(rows)), ([], [], []))
        self.assertFalse(self.ctx["db_failed"])
        self.assertTrue([entry for entry in self.log.entries if entry[0] == "event" and entry[1]["stage"] == "db.fallback"])

    def test_remote_asm_listener_never_collects_database(self):
        m = self.m
        self.ctx["local"] = False
        with mock.patch.object(m, "tcp_reachable", return_value=(False, "refused")), \
                mock.patch.object(m, "listener_status", side_effect=self.status_by_name), \
                mock.patch.object(m, "collect_db", self.collect_ok):
            rows = m.collect_target(self.asm, self.cfg, self.log, self.ctx)
        self.assertEqual((self.calls, self.status_rows(rows)), ([], []))
        self.assertEqual(self.ctx["results"][0]["listener"], "port-down")

    def test_dedupe_key_ignores_listener_name_address_and_port(self):
        key = self.m.dedupe_key
        self.assertEqual(key(self.cfg, {"sid": "assp2", "service": ""}), key(dict(self.cfg, hostIp="10.9.8.7", port=2483), {"sid": "assp2", "service": ""}))
        self.assertNotEqual(key(self.cfg, {"sid": "assp2", "service": ""}), key(self.cfg, {"sid": "assp1", "service": ""}))
        self.assertNotEqual(key(self.cfg, {"sid": "assp2", "service": ""}), key(self.cfg, {"sid": "", "service": "assp"}))


class OracleMonitorDebugProtocolTest(TempDirMixin, unittest.TestCase):
    def test_debug_outputs_every_step_raw_output_and_diagnosis(self):
        counter = os.path.join(self.tmp, "counter.txt")
        _records, result = self.listener_run(log_level="DEBUG", stub={"COUNTER": counter, "FAIL_SECTION": "pdb"},
                                             instanceId="debug-case", hostIp="127.0.0.1")
        output = result.stdout.decode("utf-8")
        self.assertEqual(result.stderr, b"")
        # 结论置顶：成功/失败、哪个目标、多少实例，第一眼就能看到
        db_rows = [row for row in json.loads(output.split("\nMETRICS:\n", 1)[1])
                   if "dbInstance" in row["dims"] and "serviceName" not in row["dims"]]
        self.assertEqual(output.splitlines()[:4], [
            "COLLECT_ERROR:",
            DEBUG_NOTICE,
            u"[VERDICT] 采集成功：1 个进程目标、1 个数据库实例全部采集成功。",
            u"[VERDICT] LISTENER（本地监听器，127.0.0.1:1521）；监听器运行中；端口 TCP 不可达；"
            u"数据库实例 assp1 采集成功（%d 行指标）" % len(db_rows)])
        self.assertIn("\nMETRICS:\n", output)
        head, payload = output.split("\nMETRICS:\n", 1)
        json.loads(payload)                                   # METRICS 之后的指标 JSON 可提取复验
        stages = [json.loads(line[len("[DEBUG] "):])["stage"] for line in head.splitlines() if line.startswith("[DEBUG] ")]
        for stage in ("run.start", "config", "process.parse", "target.classify", "target.begin", "tcp.probe", "tool.find",
                      "command.start", "command.done", "lsnrctl.parsed", "db.role", "db.resolve_targets", "db.preflight",
                      "db.preflight_ok", "sqlparse.sections", "db.rows", "db.collect_done", "target.finish", "collect.finish"):
            self.assertIn(stage, stages)
        # 每一步都有一行人读的明文叙事（py2 下 JSON 行里的中文只能是 \uXXXX 转义，靠 TRACE 行保证可读）
        trace = [line for line in head.splitlines() if line.startswith("[TRACE] ")]
        self.assertGreaterEqual(len(trace), 18)
        for expected in (u"执行节点就是数据库主机", u"TCP 探测 127.0.0.1:1521", u"sqlplus/lsnrctl 执行用户：grid（来源：进程 processList.user",
                         u"定位 lsnrctl：", u"定位 sqlplus：", u"监听器 LISTENER：运行中", u"连接目标：assp1", u"认证预检 zabbix_mon/\"<redacted>\"",
                         u"实例 assp1 采集成功", u"本轮结束："):
            self.assertTrue(any(expected in line for line in trace), expected)
        # [DEBUG] JSON 行可以逐行解析；中文字段值是真正的中文，不是被二次转义的字面量 \uXXXX（py2 回归）
        events = [json.loads(line[len("[DEBUG] "):]) for line in head.splitlines() if line.startswith("[DEBUG] ")]

        def texts(value):
            if isinstance(value, str):
                yield value
            elif isinstance(value, dict):
                for item in value.values():
                    for text in texts(item):
                        yield text
            elif isinstance(value, (list, tuple)):
                for item in value:
                    for text in texts(item):
                        yield text
        for event in events:
            for text in texts(event):
                self.assertNotIn("\\u", text, event["stage"])
        self.assertEqual([item for item in events if item["stage"] == "target.run_user"][0]["source"], u"进程 processList.user")
        for block in ("[OUTPUT] <<< lsnrctl.status.stdout", "[OUTPUT] <<< sqlplus.preflight.assp1.stdin",
                      "[OUTPUT] <<< sqlplus.main.assp1.stdin", "[OUTPUT] <<< sqlplus.main.assp1.stdout"):
            self.assertIn(block, head)
        # 命令输入输出原样可见
        self.assertIn("| CONNECT zabbix_mon/\"<redacted>\"@(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=127.0.0.1)(PORT=1521))(CONNECT_DATA=(SID=assp1)))", head)
        self.assertIn("| STATUS of the LISTENER", head)
        self.assertIn("| assp1\x1fdb1\x1f19.0.0.0.0", head)
        self.assertIn("AND s.seconds_in_wait > 600", head)       # lockMaxTime 已代入 SQL
        self.assertIn("[SUMMARY] version=%s" % VERSION, head)
        self.assertIn("未输出 10 项", head)
        # 诊断逐条给出 症状/原因/处理
        diagnosis = [line for line in head.splitlines() if line.startswith("[DIAGNOSIS]")]
        self.assertGreaterEqual(len([line for line in diagnosis if re.match(r"\[DIAGNOSIS\] \d+\.", line)]), 3)
        self.assertEqual(len([line for line in diagnosis if "症状:" in line]),
                         len([line for line in diagnosis if "原因:" in line]))
        self.assertGreaterEqual(len([line for line in diagnosis if "处理:" in line]), 2)
        # 每条诊断都有非空的处理建议；症状与原因不重复
        fixes = [line for line in diagnosis if "处理:" in line]
        self.assertTrue(fixes)
        self.assertTrue(all(len(line.split("处理: ", 1)[1].strip()) > 8 for line in fixes), fixes)
        symptoms = [line.split("症状: ", 1)[1] for line in diagnosis if "症状:" in line]
        causes = [line.split("原因: ", 1)[1] for line in diagnosis if "原因:" in line]
        self.assertEqual(len(symptoms), len(causes))
        # DEBUG 模式会让平台解析失败、指标不入库：结论第一行和诊断里都要明确提醒改回 ERROR
        self.assertTrue(re.search(u"\\[DIAGNOSIS\\] \\d+\\. \\[INFO\\] DEBUG_MODE$", head, re.M), [line for line in diagnosis][:6])
        self.assertIn(u"排查完成后把任务参数 logLevel 改回 ERROR（默认值），指标才会正常入库", head)
        for expected in ("PORT_UNREACHABLE", "PDB_SECTION_ERROR", "GRANT SELECT ON sys.v_$pdbs", "nc -vz 127.0.0.1",
                         u"症状: 监听地址 127.0.0.1:1521 的 TCP 端口不可达", u"执行 lsnrctl status LISTENER 查看 Listening Endpoints"):
            self.assertIn(expected, head)
        self.assertNotIn(PASSWORD, output)

    def test_error_level_keeps_stdout_pure_json_and_stderr_empty(self):
        _records, result = self.listener_run()
        text = result.stdout.decode("utf-8")
        self.assertTrue(text.strip().startswith("["))
        self.assertEqual(result.stderr, b"")
        self.assertNotIn("COLLECT_ERROR", text)
        self.assertNotIn("[DEBUG]", text)

    def test_password_never_appears_in_debug_output(self):
        process = dict(REF_LISTENER, cmdline="/u01/app/19.0.0/grid/bin/tnslsnr LISTENER -inherit")
        _records, result = self.listener_run(log_level="DEBUG", process=process, serviceName="assp",
                                             password='Qq!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~ z')
        output = (result.stdout + result.stderr).decode("utf-8", "replace")
        self.assertNotIn('Qq!"#$%&', output)
        self.assertIn("<redacted>", output)
        self.assertIn('"password": "<len=', output)

    def test_config_error_prints_traceback_and_fix(self):
        result = self.run_script(REF_LISTENER, commandTimeout="abc", log_level="DEBUG")
        output = result.stdout.decode("utf-8")
        self.assertEqual(result.returncode, 0)
        self.assertIn("COLLECT_ERROR:", output)
        self.assertIn("\nTraceback (most recent call last):\n", output)      # traceback 原样多行
        self.assertIn("line ", output.split("Traceback (most recent call last):")[1].splitlines()[1])
        self.assertIn("[ERROR] [main] collection aborted: ConfigError", output)   # 日志纪律：函数标记 + traceback
        self.assertIn("commandTimeout 必须是整数", output)
        self.assertIn("[DIAGNOSIS]    处理: 把任务参数 commandTimeout 改为 5-120", output)
        result = self.run_script(REF_LISTENER, logLevel="VERBOSE")
        self.assertIn("logLevel 只支持", result.stdout.decode("utf-8"))

    def test_fatal_exception_is_reported_with_traceback(self):
        m = module()
        written = []
        with mock.patch.object(m, "collect", side_effect=RuntimeError("boom")), \
                mock.patch.object(m, "write_out", side_effect=written.append):
            code = m.main([])
        self.assertEqual(code, 0)                              # 退出码保持 0，前端才能看到正文
        text = "".join(written)
        self.assertTrue(text.startswith("COLLECT_ERROR:\n"))
        self.assertIn("[ERROR] [main] collection aborted: RuntimeError: boom", text)
        self.assertIn("Traceback (most recent call last):", text)
        self.assertIn("RuntimeError: boom", text)
        self.assertIn("[DIAGNOSIS] 1. [ERROR] FATAL", text)
        self.assertIn("处理: 把 logLevel 设为 DEBUG", text)
        self.assertNotIn("METRICS:", text)

# ===========================================================================
# 定义文件 / 告警模板 / Zabbix 覆盖 / 打包
# ===========================================================================
class OracleKitDefinitionTest(TempDirMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = build_module()
        cls.facts = cls.build.load_facts()

    def test_definitions(self):
        origin = json.loads((KIT / "origin_metric.json").read_text(encoding="utf-8"))
        alias = json.loads((KIT / "alias_metric.json").read_text(encoding="utf-8"))
        sets = json.loads((KIT / "metric_set.json").read_text(encoding="utf-8"))
        self.assertEqual(len(origin), 120)
        self.assertEqual([row["key"] for row in origin], [row[0] for row in self.build.METRICS])
        self.assertEqual([row["name"] for row in alias], [row["key"] for row in origin])
        self.assertEqual(sorted(row["name"] for row in sets), sorted(set(row[4] for row in self.build.METRICS)))
        for row in origin:
            self.assertEqual((row["agentType"], row["dataType"], row["metricType"]), ("easyops", "double", "gauge"))
            self.assertEqual([tag["name"] for tag in row["tagDefine"]], row["labels"])
            self.assertIn("oracleInstanceId", row["labels"])
        labels = dict((row["key"], row["labels"]) for row in origin)
        for row in alias:
            self.assertEqual(row["objectId"], "ORACLE@ONEMODEL")
            self.assertTrue(row["displayName"].startswith("Oracle-"))
            self.assertEqual([dim["originDimName"] for dim in row["dims"]], labels[row["name"]])
            self.assertEqual(row["originalMetrics"], [row["name"]])
            self.assertEqual(len(row["metricSet"]), 1)
            self.assertTrue(row["description"] and row["unit"] is not None)
        displays = [row["displayName"] for row in alias]
        self.assertEqual(len(displays), len(set(displays)))
        built_in = {"表空间个数", "会话数", "PGA已使用空间", "启动状态", "服务响应时间", "表空间已使用率"}
        self.assertFalse(built_in & set(displays))       # 内置 Oracle监控套件 的别名不冲突

    def test_definitions_in_sync_with_build_script(self):
        """已提交的定义文件必须与构建脚本当前目录一致（防止改了目录忘了重新生成）。"""
        tmp = Path(self.tmp)
        with mock.patch.object(self.build, "KIT", tmp):
            self.build.write_definitions()
            self.build.KIT.joinpath("plugin.yaml").write_text(self.build.plugin_yaml(), encoding="utf-8")
        for name in ("metric_set.json", "origin_metric.json", "alias_metric.json", "resource_discovery_define.json", "plugin.yaml"):
            self.assertEqual((tmp / name).read_text(encoding="utf-8"), (KIT / name).read_text(encoding="utf-8"), name)

    def test_plugin_yaml(self):
        plugin = yaml.safe_load((KIT / "plugin.yaml").read_text(encoding="utf-8"))
        self.assertEqual((plugin["name"], plugin["version"], plugin["type"], plugin["agentType"]), ("Oracle监控", VERSION, "simple-script", "easyops"))
        self.assertEqual(plugin["relateObjectId"], "ORACLE@ONEMODEL")
        self.assertEqual(plugin["samplerType"], "metric_sampler")
        self.assertEqual(plugin["command"]["collect"]["scriptPath"], ["src", "oracle_monitor.py"])
        define = dict((row["name"], row) for row in plugin["paramDefine"])
        self.assertEqual(plugin["params"], [row[0] for row in self.build.PARAMETERS])
        self.assertEqual(set(define), set(plugin["params"]))
        self.assertEqual([name for name, row in define.items() if not row["optional"]], ["instanceId", "hostIp"])
        for name, row in define.items():
            if str(row["defaultValue"]).startswith("$."):
                self.assertFalse(row["isFromSecret"] or row["isEncrypt"], name)
                self.assertIn(name, {"instanceId", "hostIp", "instanceIp", "processList", "installPath", "sid", "ports"})
            self.assertFalse(str(row["defaultValue"]).endswith(".join()"), name)
        secret = define["password"]
        self.assertTrue(secret["isFromSecret"] and secret["isEncrypt"])
        self.assertEqual(define["secretName"]["use"], "collectorParams")
        self.assertEqual(define["logLevel"]["defaultValue"], "ERROR")
        for hidden in ("instanceId", "instanceIp", "processList", "installPath", "sid", "ports"):
            self.assertFalse(define[hidden]["display"])
        # 连接地址可见可改：监听不在主机 IP 上（VIP / SCAN IP）时手动修改；实例主机 IP 另取，用于本机判断
        self.assertEqual(define["hostIp"]["display"], True)
        self.assertEqual(define["hostIp"]["displayName"], u"数据库地址(监听IP)")
        self.assertEqual((define["hostIp"]["defaultValue"], define["instanceIp"]["defaultValue"]), ("$.ip", "$.ip"))

    def test_resource_discovery_and_readme(self):
        discovery = json.loads((KIT / "resource_discovery_define.json").read_text(encoding="utf-8"))
        self.assertEqual(discovery, [{"objectId": "ORACLE@ONEMODEL", "category": "平台资源.数据库", "type": "ARTIFACT_INST@ONEMODEL"}])
        readme = (KIT / "readme").read_text(encoding="utf-8")
        for text in ("Linux", "19.0", VERSION, "logLevel", "DEBUG", "[DIAGNOSIS]", "processList", "仅支持 Linux 执行节点", "尚未在真实 Oracle 19c",
                     "数据库地址(监听IP)"):
            self.assertIn(text, readme)

    def test_zabbix_items_and_triggers_fully_covered(self):
        errors = self.build.check_coverage(self.facts)
        self.assertEqual(errors, [])
        items = self.facts["items"]
        self.assertEqual(len(items), 108)
        self.assertEqual(sum(1 for item in items if item["key"] not in self.build._CONTAINERS), 95)
        self.assertEqual(len(self.facts["triggers"]), 64)
        mapped = set()
        for item in items:
            mapped.update(self.build.item_targets(item["key"])[0])
        extra = set(row[0] for row in self.build.METRICS) - mapped
        # Zabbix 之外的补充指标（22 个）
        self.assertEqual(extra, {
            "oracle_collect_success", "oracle_last_error_code", "oracle_db_instance_count", "oracle_metric_error_count",
            "oracle_process_port_total", "oracle_process_port_reachable",
            "oracle_listener_status", "oracle_listener_uptime_seconds", "oracle_listener_service_count",
            "oracle_listener_instance_total", "oracle_listener_instance_ready", "oracle_listener_instance_not_ready",
            "oracle_listener_instance_status",
            "oracle_sessions_usage_pct", "oracle_processes_usage_pct", "oracle_datafiles_usage_pct", "oracle_pga_usage_pct",
            "oracle_blocked_session_count", "oracle_force_logging_off_in_archivelog",
            "oracle_tbs_extent_alarm_level", "oracle_tbs_file_count", "oracle_asm_offline_disk_count"})

    def test_zabbix_thresholds_in_alert_template(self):
        rules = dict((rule["id"], rule) for rule in self.build.RULES)
        expectations = {
            "R06": ("oracle_redo_logs_available", "smaller_than", 3, 3, [("warning", 3)]),
            "R07": ("oracle_session_lock_rate", "bigger_than", 20, 3, [("warning", 20)]),
            "R08": ("oracle_session_long_time_locked", "bigger_than", 3, 3, [("warning", 3)]),
            "R09": ("oracle_session_concurrency_rate", "bigger_than", 80, 3, [("warning", 80)]),
            "R10": ("oracle_sessions_usage_pct", "bigger_than", 80, 3, [("warning", 80)]),
            "R11": ("oracle_processes_usage_pct", "bigger_than", 80, 3, [("warning", 80)]),
            "R12": ("oracle_datafiles_usage_pct", "bigger_than", 80, 3, [("warning", 80)]),
            "R13": ("oracle_pga_usage_pct", "bigger_than", 90, 3, [("warning", 90)]),
            "R14": ("oracle_shared_pool_free", "smaller_than", 5, 3, [("warning", 5)]),
            "R15": ("oracle_user_expire_password", "smaller_than", 7, 1, [("warning", 7)]),
            "R16": ("oracle_asm_used_pct", "bigger_than", 90, 3, [("warning", 90), ("critical", 95)]),
            "R17": ("oracle_tbs_used_file_pct", "bigger_than", 90, 3, [("warning", 90), ("critical", 95)]),
            "R18": ("oracle_tbs_used_pct", "bigger_than", 90, 3, [("critical", 90)]),
            "R19": ("oracle_tbs_extent_alarm_level", "bigger_than", 0, 1, [("warning", 1), ("critical", 2)]),
            "R05": ("oracle_uptime", "smaller_than", 600, 1, [("warning", 600)]),
            "R28": ("oracle_archivelog_log_status", "smaller_than", 2, 1, [("critical", 2)]),
            "R32": ("oracle_node_session_active", "bigger_than", 200, 1, [("warning", 200)]),
            "R33": ("oracle_node_session_inactive", "bigger_than", 2999, 1, [("warning", 2999)]),
            "R01": ("oracle_ping", "equal", 0, 1, [("critical", 0)]),
            "R04": ("oracle_listener_process_count", "equal", 0, 1, [("critical", 0)]),
        }
        for rid, (metric, ctype, threshold, window, levels) in expectations.items():
            rule = rules[rid]
            self.assertEqual((rule["metric"], rule["type"], rule["threshold"], rule["detectWindow"], rule["levels"]),
                             (metric, ctype, threshold, window, levels), rid)
        for rule in rules.values():
            for level, _value in rule["levels"]:
                self.assertIn(level, ("info", "warning", "critical"))
            if rule["type"] != "diff":
                self.assertEqual(rule["recoverCount"], 1)
        self.assertEqual(rules["R21"]["recoverCount"], 0)
        for code, metric, level, _kind, _desc in self.build.LOG_CODES:
            rule = [item for item in self.build.RULES if item["log_code"] == code][0]
            self.assertEqual((rule["metric"], rule["levels"]), (metric, [(level, 0)]))

    def test_alert_conditions_match_the_retired_template_and_pieces_are_shaped(self):
        """对账分两层：脚本里的 55 条定义 = 退役前的告警规则模板 xlsx（R3）里的 55 条；
        hub 里的积木文件 = 这 55 条经最佳实践整形后的结果（七段；不再告警的那一条「节点非活动会话数」除外）。"""
        pieces = [piece for piece, _warnings in self.build.alert_pieces.read_pieces(str(PIECES_FILE))]
        expected_names = ["Oracle监控-可用性", "Oracle监控-状态", "Oracle监控-资源使用率", "Oracle监控-性能与容量",
                         "Oracle监控-硬件状态", "Oracle监控-变更", "Oracle监控-日志与错误"]
        self.assertEqual([piece["name"] for piece in pieces], expected_names)
        rows = [(c["metric"], c["comparator"]) for piece in pieces for c in piece["conditions"]]
        # 监控什么：除了登记为「不再告警」的 oracle_node_session_inactive，退役模板里的条件都还在
        retired = [(row[0], row[1]) for row in EXPECTED_CONDITIONS if row[0] != "oracle_node_session_inactive"]
        # 旧模板里同一个指标写了两条的（表空间状态 / 数据库打开状态 / PDB 打开状态各一条 equal + 一条 diff），整形后各合并成一条
        seen, deduped = set(), []
        for row in retired:
            if row[0] not in seen or row[0] not in ("oracle_tbs_status", "oracle_db_open_mode", "oracle_pdb_open_mode"):
                deduped.append(row)
            seen.add(row[0])
        self.assertEqual(sorted(rows), sorted(deduped))
        self.assertEqual(len(rows), 51)
        for piece in pieces:
            self.assertEqual((piece["object_id"], piece["operator"], piece["interval"]), ("ORACLE@ONEMODEL", "or", 60))
            self.assertEqual((piece["kit"], piece["kit_version"], piece["source"]), ("Oracle监控", VERSION, "build_oracle_monitor_kit.py"))
            for cond in piece["conditions"]:
                for item in cond["thresholds"]:
                    self.assertIn(item["level"], ("warning", "critical"), cond["metric"])
                if cond["comparator"] not in ("diff", "diff_day") and cond["metric"] not in ("oracle_tbs_status", "oracle_db_open_mode", "oracle_pdb_open_mode"):
                    # 阈值取多少沿用退役模板：比较方式与各档阈值逐条相同（等级 info 并入 warning）
                    wanted = [(row[1], row[6]) for row in EXPECTED_CONDITIONS if row[0] == cond["metric"]][0]
                    levels = [(t["level"], t["value"]) for t in cond["thresholds"]]
                    if wanted[1] and wanted[1][0][0] == "info":
                        wanted = (wanted[0], [("warning", wanted[1][0][1])] + wanted[1][1:])
                    self.assertEqual((cond["comparator"], levels), wanted, cond["metric"])
        # 脚本里的定义（套件导入器格式）与退役模板逐条对应
        conditions = self.build.alert_conditions()
        self.assertEqual([(c["metricName"], c["type"], c["alertCount"], c["recoverCount"], c["detectWindow"],
                          [(x["level"], x["threshold"]) for x in c["comparators"]],
                          tuple(sorted((p["key"], p["value"]) for p in (c["comparators"][0].get("params") or []))))
                         for c in conditions],
                         [(m, t, n, r, w, lv, params) for m, t, _first, n, r, w, lv, params in [row if len(row) == 8 else row + ((),) for row in EXPECTED_CONDITIONS]])
        metric_keys = set(row["key"] for row in json.loads((KIT / "origin_metric.json").read_text(encoding="utf-8")))
        for item in conditions:
            self.assertIn(item["metricName"], metric_keys)
            self.assertTrue(1 <= item["alertCount"] <= item["detectWindow"] <= 3, item)

    def test_piece_file_header_and_rebuild(self):
        """文件头是统一的七行说明；构建脚本在临时目录重新生成的积木与 hub 里的逐字节相同，重复生成不写盘；开发目录不再有 xlsx。"""
        text = PIECES_FILE.read_text(encoding="utf-8")
        self.assertEqual(text.splitlines()[:2], [
            "# 告警策略积木：Oracle监控（ORACLE@ONEMODEL）",
            "# 来源：套件「Oracle监控」%s；由 development/scripts/build_oracle_monitor_kit.py 生成，不要手改——改条件请改构建脚本后重新构建。" % VERSION])
        self.assertTrue(text.splitlines()[2].startswith("# 本文件 7 段：Oracle监控-可用性（"), text.splitlines()[2])
        self.assertEqual(text.splitlines()[4:7], [
            "# 导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。",
            "# 组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。",
            "# 字段与写法：formats/alert-kit/alert-policy-pieces.yaml"])
        self.assertEqual(text.count("\n---\n"), 6)                                   # 只有一段
        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch.object(self.build.alert_pieces, "PIECES_ROOT", temporary):
                path, changed = self.build.write_alert_pieces()
                self.assertTrue(changed)
                self.assertEqual(Path(path).read_text(encoding="utf-8"), text)
                self.assertEqual(self.build.write_alert_pieces(), (path, False))
        self.assertFalse(list(KIT.glob("*.xlsx")))
        self.assertNotIn("openpyxl", BUILD.read_text(encoding="utf-8"))
        readme = (KIT / "readme").read_text(encoding="utf-8")
        for needle in (u"告警条件_Oracle监控.txt", "Oracle监控-可用性", "Oracle监控-日志与错误", u"告警策略积木导入", u"绑定已有策略"):
            self.assertIn(needle, readme, needle)
        for gone in ("xlsx", "Excel 导入"):
            self.assertNotIn(gone, readme, gone)

    def test_zabbix_compare_report_lists_every_trigger(self):
        """Zabbix 比对的文本版（--compare，取代原来的比对表 xlsx）：每条触发器都映射到规则；oracle.ping 灾难那条（T62）对应 R01。"""
        report = self.build.coverage_report(self.facts)
        lines = [line for line in report.splitlines() if re.match(r"^T\d+ ", line)]
        self.assertEqual(len(lines), 64)
        self.assertTrue(all(u"→" in line and u"（未映射）" not in line for line in lines), lines[:3])
        self.assertEqual([line.split()[0] for line in lines if "oracle.ping.last()=0" in line and u"[灾难]" in line], ["T62"])
        self.assertEqual([line.split("→ ")[1] for line in lines if "oracle.ping.last()=0" in line and u"[灾难]" in line], ["R01"])
        self.assertIn(u"== Zabbix 宏默认值", report)
        self.assertIn(u"{$ORACLE.TBS.USED.PCT.MAX.WARN} = 90", report)
        result = subprocess.run([sys.executable, str(BUILD), "--compare"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(u"== 触发器比对（64 条）", result.stdout)

    def test_package_structure(self):
        tmp = Path(self.tmp)
        package = self.build.build_zip(tmp)
        with zipfile.ZipFile(str(package)) as archive:
            names = archive.namelist()
            infos = archive.infolist()
        self.assertEqual(names[:2], ["Oracle监控/", "Oracle监控/src/"])
        self.assertEqual(sorted(names), sorted([
            "Oracle监控/", "Oracle监控/src/", "Oracle监控/plugin.yaml", "Oracle监控/resource_discovery_define.json",
            "Oracle监控/metric_set.json", "Oracle监控/origin_metric.json", "Oracle监控/alias_metric.json", "Oracle监控/readme",
            "Oracle监控/src/oracle_monitor.py", "Oracle监控/src/oracle_monitor.orig"]))
        for info in infos:
            mode = stat.S_IMODE(info.external_attr >> 16)
            self.assertEqual(mode, 0o755 if info.filename.endswith("/") else 0o664, info.filename)
            self.assertTrue(info.flag_bits & 0x800)                      # UTF-8 文件名标志
            self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
        with zipfile.ZipFile(str(package)) as archive:
            self.assertEqual(archive.read("Oracle监控/src/oracle_monitor.py"), archive.read("Oracle监控/src/oracle_monitor.orig"))
            plugin = yaml.safe_load(archive.read("Oracle监控/plugin.yaml").decode("utf-8"))
            self.assertEqual(plugin["name"], "Oracle监控")
        previous = os.getcwd()
        os.chdir(str(tmp))
        try:
            result = subprocess.run([sys.executable, str(VALIDATOR), str(package)], capture_output=True, text=True)
        finally:
            os.chdir(previous)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("目录校验通过", result.stdout)


if __name__ == "__main__":
    unittest.main()
