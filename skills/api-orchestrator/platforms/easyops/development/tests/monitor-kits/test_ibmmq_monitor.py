# -*- coding: utf-8 -*-
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

import yaml

BASE = Path(__file__).resolve().parents[2]
KIT = BASE / "monitor-kits/ibmmq-monitoring"
SOURCE = KIT / "src/ibmmq_monitor.orig"
PACKAGE = BASE.parent / "hub/monitor-kits/监控套件_IBM_MQ监控_0.4.20.zip"      # 存量成品包（包内仍带旧 xlsx，不重打）
BUILD = BASE / "scripts/build_ibmmq_monitor_kit.py"
VALIDATOR = BASE / "scripts/validate_monitor_kit.py"
PIECES_FILE = BASE.parent / "hub/alert-policy/conditions/告警条件_IBM MQ监控.txt"
PIECE_NAME = "IBM MQ监控-常规阈值"
VERSION = "0.4.20"
NAME = "IBM MQ监控"
# 迁移前的告警条件（冻结自 0.4.19 的告警规则模板 xlsx 第 3 行 R 列，2026-12-31 退役）：
# (指标, 比较方式, 阈值, 命中个数, 恢复个数, 判断窗口, [(级别, 阈值)…])——积木里的 19 条必须与它逐条相同
EXPECTED_CONDITIONS = [
    ("ibmmq_collect_success", "equal", 0, 1, 1, 1, [("warning", 0), ("critical", 0)]),
    ("ibmmq_discovery_success", "equal", 0, 1, 1, 1, [("warning", 0)]),
    ("ibmmq_qmgr_status", "equal", 0, 1, 1, 1, [("warning", 0), ("critical", 0)]),
    ("ibmmq_sc_command_success", "equal", 0, 1, 1, 1, [("warning", 0)]),
    ("ibmmq_process_alive", "equal", 0, 3, 1, 3, [("critical", 0)]),
    ("ibmmq_listener_status", "equal", 0, 1, 1, 1, [("warning", 0), ("critical", 0)]),
    ("ibmmq_channel_health", "equal", 0, 3, 1, 3, [("warning", 0)]),
    ("ibmmq_channel_retrying_count", "bigger_than", 0, 3, 1, 3, [("warning", 0)]),
    ("ibmmq_queue_current_depth", "bigger_than", 1000, 3, 1, 3, [("warning", 1000), ("critical", 5000)]),
    ("ibmmq_queue_usage_percent", "bigger_than", 80, 3, 1, 3, [("warning", 80), ("critical", 90)]),
    ("ibmmq_transmission_queue_usage_percent", "bigger_than", 80, 3, 1, 3, [("warning", 80), ("critical", 90)]),
    ("ibmmq_dlq_current_depth", "bigger_than", 0, 2, 1, 2, [("critical", 0)]),
    ("ibmmq_queue_oldest_message_age_seconds", "bigger_than", 300, 3, 1, 3, [("warning", 300), ("critical", 900)]),
    ("ibmmq_log_amq9999_5m_count", "bigger_than", 0, 1, 1, 1, [("critical", 0)]),
    ("ibmmq_log_amq9526_5m_count", "bigger_than", 0, 1, 1, 1, [("critical", 0)]),
    ("ibmmq_log_amq7310_5m_count", "bigger_than", 0, 1, 1, 1, [("critical", 0)]),
    ("ibmmq_log_amq9506_5m_count", "bigger_than", 0, 1, 1, 1, [("critical", 0)]),
    ("ibmmq_log_amq9209_5m_count", "bigger_than", 0, 1, 1, 1, [("critical", 0)]),
    ("ibmmq_log_amq9202_5m_count", "bigger_than", 0, 1, 1, 1, [("critical", 0)]),
]
# 新包的条目：根目录、src/ 目录、9 个文件（没有 alertRule、没有 xlsx）
PACKAGE_ENTRIES = [NAME + "/", NAME + "/src/"] + [NAME + "/" + item for item in (
    "plugin.yaml", "package.conf.yaml", "readme", "resource_discovery_define.json", "metric_set.json",
    "origin_metric.json", "alias_metric.json", "src/ibmmq_monitor.py", "src/ibmmq_monitor.orig")]


def module():
    sys.dont_write_bytecode = True
    loader = SourceFileLoader("ibmmq_monitor", str(SOURCE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    result = importlib.util.module_from_spec(spec)
    loader.exec_module(result)
    return result


def build_module():
    sys.dont_write_bytecode = True
    loader = SourceFileLoader("build_ibmmq_monitor_kit_test", str(BUILD))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    result = importlib.util.module_from_spec(spec)
    loader.exec_module(result)
    return result


def piece_rows(piece):
    """规范积木里的条件 → 可比形态（与 EXPECTED_CONDITIONS 同构：命中个数, 恢复个数, 判断窗口）。"""
    return [(c["metric"], c["comparator"], c["thresholds"][0]["value"], c.get("count"), c.get("recover"), c.get("window"),
             [(t["level"], t["value"]) for t in c["thresholds"]]) for c in piece["conditions"]]


class IBMMQMonitorTest(unittest.TestCase):
    def setUp(self):
        self.m = module()
        self.settings = {
            "ibmmqInstanceId": "ibmmq-1", "hostIp": "192.168.1.10",
            "installPath": "/opt/mqm",
            "queueFilter": ".*", "includeSystemQueues": False, "processMonitor": False,
            "logLevel": "ERROR", "timeout": 1, "interval": 0,
        }

    def test_version(self):
        result = subprocess.run([sys.executable, str(SOURCE), "--version"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("0.4.20", result.stdout)

    def test_orig_and_runtime_are_identical(self):
        self.assertEqual(SOURCE.read_bytes(), (KIT / "src/ibmmq_monitor.py").read_bytes())

    def test_no_future_import(self):
        for path in (SOURCE, KIT / "src/ibmmq_monitor.py"):
            self.assertNotIn("from __future__ import", path.read_text(encoding="utf-8"))


    def test_windows_commands_and_process_metrics(self):
        with mock.patch.object(self.m, "is_windows", return_value=True):
            self.assertEqual(self.m.mq_command(r"C:\IBM\MQ\bin", "dspmq"), r"C:\IBM\MQ\bin\dspmq.exe")
            with mock.patch.object(self.m, "execute", return_value=(0, "COMMAND ACCEPTED")) as command_execute:
                self.m.run_mqsc(r"C:\IBM\MQ\bin", "QM1", self.settings)
            mqsc_input = command_execute.call_args[0][2]
            self.assertTrue(mqsc_input.endswith("\r\n"))
            self.assertTrue(command_execute.call_args[0][0][0].endswith("runmqsc.exe"))
            process_json = json.dumps([{
                "ProcessId": 101,
                "ExecutablePath": r"C:\Program Files\IBM\MQ\bin\runmqlsr.exe",
                "CommandLine": r"C:\Program Files\IBM\MQ\bin\runmqlsr.exe -m QM1 -t TCP -p 1414",
            }])
            perf_json = json.dumps([{
                "IDProcess": 101, "PercentProcessorTime": "3.5", "ThreadCount": "4",
                "HandleCount": "50", "WorkingSetPrivate": "1048576",
            }])
            def powershell(command, settings):
                return 0, process_json if "Win32_Process |" in command else perf_json
            with mock.patch.object(self.m, "run_powershell", side_effect=powershell):
                grouped = self.m.collect_processes("QM1", self.settings)
            self.assertEqual(len(grouped), 1)
            row = next(iter(grouped.values()))
            self.assertEqual(row["alive"], 1.0)
            self.assertEqual(row["count"], 1.0)
            self.assertEqual(row["cpu"], 3.5)
            self.assertEqual(row["memory"], 1048576.0)
            self.assertEqual(row["threads"], 4.0)
            self.assertEqual(row["fds"], 50.0)

    def test_process_list_extracts_qmgr_and_run_user(self):
        settings = dict(self.settings, processList=json.dumps([
            {"pname": "amqzmgr0", "cmdline": "/opt/mqm/bin/amqzmgr0 -m QM_001", "user": "mqm"},
            {"pname": "runmqlsr", "cmdline": "/opt/mqm/bin/runmqlsr -m QM_002 -t TCP -p 1414", "user": "mqm2"},
            {"cmdline": "/opt/mqm/bin/amqrrmfa -t1"},
        ]))
        targets = self.m.process_targets(settings)
        self.assertEqual(targets, [
            {"qmgrName": "QM_001", "runUser": "mqm"},
            {"qmgrName": "QM_002", "runUser": "mqm2"},
        ])

    def test_process_list_accepts_single_dict_json_from_collector_expansion(self):
        process_list = json.dumps({"pname": "amqzmgr0", "cmdline": "/opt/mqm/bin/amqzmgr0 -m QM_005", "user": "mqm"})
        self.assertEqual(
            self.m.process_targets(dict(self.settings, processList=process_list)),
            [{"qmgrName": "QM_005", "runUser": "mqm"}],
        )

    def test_single_process_param_group_preserves_user_and_outputs_metrics(self):
        settings = dict(
            self.settings,
            processList=json.dumps({
                "cmdline": "/opt/mqm/bin/runmqlsr -r -m QM_001 -t TCP -p 18086",
                "user": "mqm",
            }),
        )
        mqsc = "\n".join([
            "COMMAND ACCEPTED",
            "QMNAME(QM_001) DEADQ(SYSTEM.DEAD.LETTER.QUEUE)",
            "QNAME(APP.Q) CURDEPTH(1) MAXDEPTH(10) USAGE(NORMAL) GET(ENABLED) PUT(ENABLED)",
            "QUEUE(APP.Q) MSGAGE(2) IPPROCS(1) OPPROCS(1)",
            "CHANNEL(SENDER.CH) CHLTYPE(SDR) STATUS(RUNNING) MSGS(3) BYTSRCVD(4) BYTSSENT(5)",
            "LISTENER(TCP.1) PORT(18086) STATUS(RUNNING)",
        ])
        calls = []
        def execute(args, settings, input_text=None):
            calls.append(args)
            if args[0].endswith("dspmq"):
                return 0, "QMNAME(QM_001) STATUS(Running)"
            return 0, mqsc
        with mock.patch.object(self.m, "find_mq_bin", return_value="/opt/mqm/bin"), \
             mock.patch.object(self.m, "execute", side_effect=execute):
            rows = self.m.collect(settings)
        self.assertTrue(rows)
        self.assertEqual(calls[0], ["su", "-", "mqm", "-c", "'/opt/mqm/bin/dspmq' '-o' 'status'"])
        self.assertEqual(calls[1], ["su", "-", "mqm", "-c", "'/opt/mqm/bin/runmqsc' 'QM_001'"])
        emitted = {key for row in rows for key in row["vals"]}
        self.assertIn("ibmmq_qmgr_status", emitted)
        self.assertIn("ibmmq_channel_status", emitted)
        self.assertIn("ibmmq_listener_status", emitted)

    def test_joined_process_fields_extract_all_qmgrs(self):
        settings = dict(
            self.settings,
            processCmdlineList=json.dumps([
                "/opt/mqm/bin/amqzmgr0 -m QM_006",
                "/opt/mqm/bin/runmqlsr -m QM_007 -p 1414",
                "/opt/mqm/bin/amqzmgr0 -m QM_006",
            ]),
            processUserList=json.dumps(["mqm", "mqm"]),
        )
        self.assertEqual(self.m.process_targets(settings), [
            {"qmgrName": "QM_006", "runUser": "mqm"},
            {"qmgrName": "QM_007", "runUser": "mqm"},
        ])

    def test_collector_expansion_runs_one_param_group_per_qmgr(self):
        param_groups = [
            json.dumps({"cmdline": "/opt/mqm/bin/runmqlsr -m QM_001 -p 1414", "user": "mqm1"}),
            json.dumps({"cmdline": "/opt/mqm/bin/runmqlsr -m QM_002 -p 1415", "user": "mqm2"}),
        ]
        targets = []
        for process_list in param_groups:
            targets.extend(self.m.process_targets(dict(self.settings, processList=process_list)))
        self.assertEqual(targets, [
            {"qmgrName": "QM_001", "runUser": "mqm1"},
            {"qmgrName": "QM_002", "runUser": "mqm2"},
        ])

    def test_process_list_accepts_native_dict_list(self):
        native = [{"pname": "runmqlsr", "cmdline": "/opt/mqm/bin/runmqlsr -m QM_003", "user": "mqm3"}]
        self.assertEqual(
            self.m.process_targets(dict(self.settings, processList=native)),
            [{"qmgrName": "QM_003", "runUser": "mqm3"}],
        )

    def test_process_list_reuses_missing_user_from_later_process(self):
        process_list = [
            {"cmdline": "/opt/mqm/bin/amqzmgr0 -m QM_004"},
            {"cmdline": "/opt/mqm/bin/runmqlsr -m QM_004 -p 1414", "user": "mqm4"},
        ]
        self.assertEqual(
            self.m.process_targets(dict(self.settings, processList=process_list)),
            [{"qmgrName": "QM_004", "runUser": "mqm4"}],
        )

    def test_linux_mq_commands_execute_with_su(self):
        with mock.patch.object(self.m, "execute", return_value=(0, "COMMAND ACCEPTED")) as command_execute:
            self.m.run_mqsc("/opt/mqm/bin", "QM_001", self.settings, "mqm")
        self.assertEqual(
            command_execute.call_args[0][0],
            ["su", "-", "mqm", "-c", "'/opt/mqm/bin/runmqsc' 'QM_001'"],
        )
        with mock.patch.object(self.m, "execute", return_value=(0, "QMNAME(QM_001) STATUS(Running)")) as command_execute:
            self.m.discover_qmgrs("/opt/mqm/bin", self.settings, "mqm")
        self.assertEqual(
            command_execute.call_args[0][0],
            ["su", "-", "mqm", "-c", "'/opt/mqm/bin/dspmq' '-o' 'status'"],
        )

    def test_windows_mq_commands_do_not_use_su(self):
        with mock.patch.object(self.m, "is_windows", return_value=True), \
             mock.patch.object(self.m, "execute", return_value=(0, "COMMAND ACCEPTED")) as command_execute:
            self.m.run_mqsc(r"C:\IBM\MQ\bin", "QM_001", self.settings, "mqm")
        self.assertEqual(command_execute.call_args[0][0], [r"C:\IBM\MQ\bin\runmqsc.exe", "QM_001"])

    def test_invalid_run_user_falls_back_to_current_user(self):
        with mock.patch.object(self.m, "execute", return_value=(0, "COMMAND ACCEPTED")) as command_execute:
            self.m.run_mqsc("/opt/mqm/bin", "QM_001", self.settings, "bad;user")
        self.assertEqual(command_execute.call_args[0][0], ["/opt/mqm/bin/runmqsc", "QM_001"])

    def test_process_list_drives_per_qmgr_discovery(self):
        targets = [
            {"qmgrName": "QM_001", "runUser": "mqm1"},
            {"qmgrName": "QM_002", "runUser": "mqm2"},
        ]
        discovered = [
            [
                {"qmgrName": "QM_001", "status": "Running", "dspmqReturnCode": 0},
                {"qmgrName": "OTHER", "status": "Running", "dspmqReturnCode": 0},
            ],
            [{"qmgrName": "QM_002", "status": "Running", "dspmqReturnCode": 0}],
        ]
        def fake_discovery(_mq_bin, _settings, run_user=""):
            return discovered.pop(0), 0
        with mock.patch.object(self.m, "discover_qmgrs", side_effect=fake_discovery) as discovery:
            qmgrs, returncode = self.m.discover_process_qmgrs("/opt/mqm/bin", self.settings, targets)
        self.assertEqual(returncode, 0)
        self.assertEqual([row["qmgrName"] for row in qmgrs], ["QM_001", "QM_002"])
        self.assertEqual([row["runUser"] for row in qmgrs], ["mqm1", "mqm2"])
        self.assertEqual([call.args[2] for call in discovery.call_args_list], ["mqm1", "mqm2"])

    def test_ibm_mq_75_status_commands_avoid_redundant_keywords(self):
        self.assertEqual(
            self.m.CHANNEL_COMMAND,
            "DISPLAY CHSTATUS(*) CHLTYPE STATUS MSGS BYTSRCVD BYTSSENT",
        )
        self.assertEqual(self.m.LISTENER_COMMAND, "DISPLAY LSSTATUS(*) PORT STATUS")

    def test_mqsc_input_includes_zabbix_metric_sources(self):
        with mock.patch.object(self.m, "execute", return_value=(0, "COMMAND ACCEPTED")) as command_execute:
            self.m.run_mqsc("/opt/mqm/bin", "QM1", self.settings)
        mqsc_input = command_execute.call_args[0][2]
        self.assertIn("DISPLAY QMGR DEADQ", mqsc_input)
        self.assertIn("DISPLAY QLOCAL(*) CURDEPTH MAXDEPTH USAGE GET PUT", mqsc_input)
        self.assertIn("DISPLAY CHSTATUS(*) CHLTYPE STATUS MSGS BYTSRCVD BYTSSENT", mqsc_input)
        self.assertIn("DISPLAY LSSTATUS(*) PORT STATUS", mqsc_input)
        self.assertNotIn("DISPLAY CHSTATUS(*) CHANNEL ", mqsc_input)
        self.assertNotIn("DISPLAY LSSTATUS(*) LISTENER ", mqsc_input)

    def test_config_and_qmgr_discovery_do_not_use_manual_parameters(self):
        env = {
            "EASYOPS_COLLECTOR_instanceId": "i1",
            "EASYOPS_COLLECTOR_hostIp": "192.168.1.10",
            "EASYOPS_COLLECTOR_installPath": "/opt/mqm",
        }
        with mock.patch.dict(os.environ, env):
            settings = self.m.config()
        self.assertNotIn("qmgrName", settings)
        self.assertNotIn("mqBinPath", settings)
        self.assertEqual(settings["logLevel"], "ERROR")
        dspmq_output = "QMNAME(QM1) STATUS(Running)\nQMNAME(QM2) STATUS(Running)"
        with mock.patch.object(self.m, "execute", return_value=(0, dspmq_output)) as command_execute:
            qmgrs, returncode = self.m.discover_qmgrs("/opt/mqm/bin", settings)
        self.assertEqual(returncode, 0)
        self.assertEqual([row["qmgrName"] for row in qmgrs], ["QM1", "QM2"])
        self.assertEqual(command_execute.call_args[0][0], ["/opt/mqm/bin/dspmq", "-o", "status"])

    def test_log_level_validation_and_debug_output(self):
        env = {
            "EASYOPS_COLLECTOR_instanceId": "i1",
            "EASYOPS_COLLECTOR_logLevel": "DEBUG",
        }
        with mock.patch.dict(os.environ, env), self.assertLogs(self.m.LOGGER, level="DEBUG") as logs:
            settings = self.m.config()
        self.assertEqual(settings["logLevel"], "DEBUG")
        self.assertTrue(any("[config] version=0.4.20" in message for message in logs.output))
        with mock.patch.dict(os.environ, {"EASYOPS_COLLECTOR_logLevel": "VERBOSE"}):
            with self.assertRaises(ValueError):
                self.m.config()

    def test_debug_logs_mirror_to_stdout(self):
        import io
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(sys, "stdout", stdout), mock.patch.object(sys, "stderr", stderr):
            self.m.setup_logging("DEBUG")
            self.m.LOGGER.debug("[test] frontend-visible")
        self.assertIn("[test] frontend-visible", stdout.getvalue())
        self.assertIn("[test] frontend-visible", stderr.getvalue())
        self.m.LOGGER.handlers = []

    def test_debug_stdout_contains_logs_and_final_json(self):
        import io
        stdout = io.StringIO()
        stderr = io.StringIO()
        settings = dict(self.settings, logLevel="DEBUG")
        def collect_debug(_settings):
            self.m.LOGGER.debug("[frontend] diagnostic payload")
            return []
        with mock.patch.dict(os.environ, {"EASYOPS_COLLECTOR_logLevel": "DEBUG"}), \
             mock.patch.object(sys, "stdout", stdout), mock.patch.object(sys, "stderr", stderr), \
             mock.patch.object(self.m, "config", return_value=settings), \
             mock.patch.object(self.m, "collect", side_effect=collect_debug):
            result = self.m.main([])
        self.assertEqual(result, 0)
        self.assertIn("[frontend] diagnostic payload", stdout.getvalue())
        self.assertIn("[frontend] diagnostic payload", stderr.getvalue())
        self.assertTrue(stdout.getvalue().rstrip().endswith("[]"))
        self.m.LOGGER.handlers = []

    def test_collect_logs_missing_metric_summary(self):
        qmgrs = [{"qmgrName": "QM1", "status": "Running"}]
        with mock.patch.object(self.m, "find_mq_bin", return_value="/opt/mqm/bin"), \
             mock.patch.object(self.m, "discover_qmgrs", return_value=(qmgrs, 0)), \
             mock.patch.object(self.m, "collect_qmgr", return_value=[{"vals": {"ibmmq_qmgr_status": 1.0}}]), \
             self.assertLogs(self.m.LOGGER, level="ERROR") as logs:
            rows = self.m.collect(self.settings)
        self.assertTrue(rows)
        self.assertTrue(any("[collect] metric gaps count=" in message for message in logs.output))

    def test_debug_logs_cover_mqsc_parsing_and_filter_reasons(self):
        output = "\n".join([
            "QMNAME(QM1) DEADQ(SYSTEM.DEAD.LETTER.QUEUE)",
            "QNAME(APP.Q) CURDEPTH(1) MAXDEPTH(10) USAGE(NORMAL)",
            "QNAME(SYSTEM.ADMIN.Q) CURDEPTH(2) MAXDEPTH(10)",
            "CHANNEL(SDR.CH) CHLTYPE(SDR) STATUS(RUNNING) BYTSRCVD(1) BYTSSENT(2)",
            "LISTENER(TCP.1) PORT(1414) STATUS(RUNNING)",
        ])
        with self.assertLogs(self.m.LOGGER, level="DEBUG") as logs:
            queues, channels, listeners, dead_queue_name = self.m.parse_mqsc(output, self.settings)
        self.assertEqual(len(queues), 1)
        self.assertEqual(dead_queue_name, "SYSTEM.DEAD.LETTER.QUEUE")
        self.assertEqual(len(channels), 1)
        self.assertEqual(len(listeners), 1)
        text = "\n".join(logs.output)
        self.assertIn("[parse_mqsc] discovered queues=", text)
        self.assertIn("exclude queue=SYSTEM.ADMIN.Q reason=SYSTEM_PREFIX", text)
        self.assertIn("[parse_mqsc] select queue=APP.Q", text)

    def test_collect_auto_discovers_all_qmgrs(self):
        qmgrs = [
            {"qmgrName": "QM1", "status": "Running"},
            {"qmgrName": "QM2", "status": "Running"},
        ]
        with mock.patch.object(self.m, "find_mq_bin", return_value="/opt/mqm/bin"), \
             mock.patch.object(self.m, "discover_qmgrs", return_value=(qmgrs, 0)), \
             mock.patch.object(self.m, "collect_qmgr", side_effect=lambda qmgr, mq_bin, settings: [{"vals": {"ibmmq_qmgr_status": 1.0}}]), \
             self.assertLogs(self.m.LOGGER, level="ERROR"):
            rows = self.m.collect(self.settings)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[-1]["vals"]["ibmmq_qmgr_count"], 2.0)
        self.assertEqual(rows[-1]["vals"]["ibmmq_collect_success"], 1.0)

    def test_parse_mqsc(self):
        output = "\n".join([
            "   1 : DISPLAY QMGR DEADQ",
            "     QMNAME(QM1)                DEADQ(SYSTEM.DEAD.LETTER.QUEUE)",
            "   2 : DISPLAY QLOCAL(*) CURDEPTH MAXDEPTH USAGE GET PUT",
            "     QNAME(APP.Q)               CURDEPTH( 12) MAXDEPTH(100) USAGE(NORMAL) GET(ENABLED) PUT(ENABLED)",
            "     QNAME(XMIT.Q)              CURDEPTH( 3)  MAXDEPTH(10)  USAGE(XMITQ) GET(ENABLED) PUT(DISABLED)",
            "     QNAME(SYSTEM.DEAD.LETTER.QUEUE) CURDEPTH(1) MAXDEPTH(10) USAGE(NORMAL) GET(ENABLED) PUT(ENABLED)",
            "     QNAME(SYSTEM.ADMIN.Q)      CURDEPTH( 1)  MAXDEPTH(5000)",
            "   6 : DISPLAY QSTATUS(*)",
            "     QUEUE(APP.Q)               MSGAGE( 45)  IPPROCS(1) OPPROCS(2)",
            "   10 : DISPLAY CHSTATUS(*)",
            "     CHANNEL(SENDER.CH)         CHLTYPE(SDR) STATUS(RUNNING) MSGNO(10) BYTSRCVD(200) BYTSSENT(300)",
            "     CHANNEL(RECV.CH)           CHLTYPE(RCVR) STATUS(RETRYING)",
            "  14 : DISPLAY LSSTATUS(*)",
            "     LISTENER(TCP.LISTENER)     PORT(1414)   STATUS(RUNNING)",
        ])
        queues, channels, listeners, dead_queue_name = self.m.parse_mqsc(output, self.settings)
        self.assertEqual(dead_queue_name, "SYSTEM.DEAD.LETTER.QUEUE")
        self.assertEqual([row["queueName"] for row in queues], ["APP.Q", "SYSTEM.DEAD.LETTER.QUEUE", "XMIT.Q"])
        self.assertEqual(queues[0]["currentDepth"], 12.0)
        self.assertEqual(queues[0]["maxDepth"], 100.0)
        self.assertEqual(queues[0]["oldestMessageAge"], 45.0)
        self.assertTrue(queues[1]["isDeadQueue"])
        self.assertTrue(queues[2]["isTransmissionQueue"])
        self.assertEqual(len(channels), 2)
        self.assertEqual(self.m.normalize_status(channels[0]["status"]), 1.0)
        self.assertEqual(self.m.normalize_status(channels[1]["status"]), 0.0)
        self.assertEqual(channels[0]["bytesReceived"], 200.0)
        self.assertEqual(channels[0]["bytesSent"], 300.0)
        self.assertEqual(listeners[0]["port"], "1414")

    def test_python2_unicode_and_utf8_byte_text_matching(self):
        running = self.m.decode(u"正在运行".encode("utf-8"))
        self.assertTrue(self.m.contains_text(running, u"正在".encode("utf-8")))
        self.assertEqual(self.m.normalize_status(running), 1.0)
        success = self.m.decode("runmqsc ok\n".encode("ascii") + u"所有命令均无语法错误".encode("utf-8"))
        self.assertTrue(self.m.contains_text(success, u"所有命令".encode("utf-8")))

    def test_parse_mqsc_merges_wrapped_attribute_lines(self):
        output = "\r\n".join([
            "     1 : DISPLAY QMGR DEADQ",
            "AMQ8408I: 显示队列管理器的细节。",
            "   QMNAME(QM1)                          DEADQ(DLQ)",
            "     2 : DISPLAY QLOCAL(*) CURDEPTH MAXDEPTH USAGE GET PUT",
            "AMQ8409I: 显示队列细节。",
            "   QUEUE(APP.Q)                         TYPE(QLOCAL)",
            "   CURDEPTH(12)                         GET(ENABLED)",
            "   MAXDEPTH(100)                        PUT(ENABLED)",
            "   USAGE(NORMAL)",
            "     3 : DISPLAY QSTATUS(*) CURDEPTH MSGAGE IPPROCS OPPROCS",
            "AMQ8450I: 显示队列状态详细信息。",
            "   QUEUE(APP.Q)                         TYPE(QUEUE)",
            "   CURDEPTH(12)                         IPPROCS(1)",
            "   MSGAGE(45)                           OPPROCS(2)",
            "     4 : DISPLAY CHSTATUS(*) CHLTYPE STATUS MSGS BYTSRCVD BYTSSENT",
            "AMQ8646I: 显示通道状态详细信息。",
            "   CHANNEL(SENDER.CH)                   CHLTYPE(SDR)",
            "   STATUS(RUNNING)                      MSGS(3)",
            "   BYTSRCVD(9)                          BYTSSENT(11)",
        ])
        queues, channels, _, dead_queue_name = self.m.parse_mqsc(output, self.settings)
        self.assertEqual(dead_queue_name, "DLQ")
        self.assertEqual(queues[0]["currentDepth"], 12.0)
        self.assertEqual(queues[0]["maxDepth"], 100.0)
        self.assertEqual(queues[0]["oldestMessageAge"], 45.0)
        self.assertEqual(queues[0]["inputHandles"], 1.0)
        self.assertEqual(queues[0]["outputHandles"], 2.0)
        self.assertTrue(queues[0]["getEnabled"])
        self.assertTrue(queues[0]["putEnabled"])
        self.assertEqual(channels[0]["bytes"], 20.0)

    def test_collect_qmgr_accepts_localized_success_and_status(self):
        qmgr = {"qmgrName": "QM1", "status": "正在运行"}
        mqsc = "\r\n".join([
            "已读取 5 个 MQSC 命令。",
            "所有命令均无语法错误。",
            "已处理所有的有效 MQSC 命令。",
            "QMNAME(QM1) DEADQ(DLQ)",
            "QUEUE(APP.Q) TYPE(QLOCAL)",
            "CURDEPTH(20) GET(ENABLED)",
            "MAXDEPTH(100) PUT(ENABLED)",
            "USAGE(NORMAL)",
            "QUEUE(APP.Q) MSGAGE(301) IPPROCS(1) OPPROCS(2)",
            "CHANNEL(SDR.CH) CHLTYPE(SDR) STATUS(RUNNING) MSGS(3) BYTSRCVD(9) BYTSSENT(11)",
            "LISTENER(TCP.1) PORT(1414) STATUS(RUNNING)",
        ])
        def execute(args, settings, input_text=None):
            return 0, mqsc if args[0].endswith("runmqsc") else "QMNAME(QM1) STATUS(正在运行)"
        with mock.patch.object(self.m, "execute", side_effect=execute):
            rows = self.m.collect_qmgr(qmgr, "/opt/mqm/bin", self.settings)
        values = {}
        for row in rows:
            values.update(row["vals"])
        self.assertEqual(values["ibmmq_qmgr_status"], 1.0)
        self.assertEqual(values["ibmmq_sc_command_success"], 1.0)
        self.assertEqual(values["ibmmq_queue_max_depth_config"], 100.0)
        self.assertEqual(values["ibmmq_queue_oldest_message_age_seconds"], 301.0)
        self.assertEqual(values["ibmmq_channel_bytes"], 20.0)

    def test_collect_qmgr_outputs(self):
        qmgr = {"qmgrName": "QM1", "status": "Running"}
        mqsc = "\n".join([
            "COMMAND ACCEPTED",
            "QMNAME(QM1) DEADQ(SYSTEM.DEAD.LETTER.QUEUE)",
            "QNAME(APP.Q) CURDEPTH(20) MAXDEPTH(100) USAGE(NORMAL) GET(ENABLED) PUT(ENABLED)",
            "QNAME(XMIT.Q) CURDEPTH(9) MAXDEPTH(10) USAGE(XMITQ) GET(ENABLED) PUT(DISABLED)",
            "QNAME(SYSTEM.DEAD.LETTER.QUEUE) CURDEPTH(1) MAXDEPTH(10) GET(ENABLED) PUT(ENABLED)",
            "QUEUE(APP.Q) MSGAGE(301)",
            "CHANNEL(SDR.CH) CHLTYPE(SDR) STATUS(RUNNING) MSGS(3) BYTSRCVD(9) BYTSSENT(11)",
            "LISTENER(TCP.1) PORT(1414) STATUS(RUNNING)",
        ])
        calls = []
        def execute(args, settings, input_text=None):
            calls.append((args, input_text))
            return 0, mqsc if args[0].endswith("runmqsc") else "QMNAME(QM1) STATUS(Running)"
        with mock.patch.object(self.m, "execute", side_effect=execute):
            rows = self.m.collect_qmgr(qmgr, "/opt/mqm/bin", self.settings)
        self.assertTrue(rows)
        by_key = {}
        for row in rows:
            by_key.update(row["vals"])
        self.assertEqual(by_key["ibmmq_qmgr_status"], 1.0)
        self.assertEqual(by_key["ibmmq_collect_success"], 1.0)
        self.assertEqual(by_key["ibmmq_sc_command_success"], 1.0)
        queue_metrics = [value for row in rows for key, value in row["vals"].items() if key == "ibmmq_queue_current_depth"]
        usage_metrics = [value for row in rows for key, value in row["vals"].items() if key == "ibmmq_queue_usage_percent"]
        self.assertIn(20.0, queue_metrics)
        self.assertIn(20.0, usage_metrics)
        self.assertEqual(by_key["ibmmq_queue_get_enabled"], 1.0)
        self.assertEqual(by_key["ibmmq_transmission_queue_usage_percent"], 90.0)
        self.assertEqual(by_key["ibmmq_transmission_queue_put_enabled"], 0.0)
        self.assertEqual(by_key["ibmmq_dlq_configured"], 1.0)
        self.assertEqual(by_key["ibmmq_dlq_current_depth"], 1.0)
        self.assertEqual(by_key["ibmmq_channel_bytes_received"], 9.0)
        self.assertEqual(by_key["ibmmq_channel_bytes_sent"], 11.0)
        self.assertEqual(by_key["ibmmq_channel_status"], "RUNNING")
        self.assertEqual(by_key["ibmmq_listener_status"], 1.0)
        self.assertIn("DISPLAY QSTATUS", calls[0][1])

    def test_resource_discovery_and_no_model_override(self):
        discovery = json.loads((KIT / "resource_discovery_define.json").read_text())
        self.assertEqual(discovery[0]["objectId"], "IBMMQ@ONEMODEL")
        self.assertEqual(discovery[0]["type"], "ARTIFACT_INST@ONEMODEL")
        self.assertFalse((KIT / "IBMMQ@ONEMODEL.json").exists())

    def test_plugin_dynamic_params_satisfy_agent_string_contract(self):
        plugin = yaml.safe_load((KIT / "plugin.yaml").read_text())
        self.assertIn("processList", plugin["params"])
        for row in plugin["paramDefine"]:
            if row["defaultValue"].startswith("$."):
                self.assertIsInstance(row["defaultValue"], str)
                self.assertFalse(row["defaultValue"].endswith(".join()"))

    def test_definitions(self):
        plugin = yaml.safe_load((KIT / "plugin.yaml").read_text())
        origins = json.loads((KIT / "origin_metric.json").read_text())
        aliases = json.loads((KIT / "alias_metric.json").read_text())
        metric_sets = json.loads((KIT / "metric_set.json").read_text())
        self.assertEqual(plugin["name"], "IBM MQ监控")
        self.assertEqual(plugin["relateObjectId"], "IBMMQ@ONEMODEL")
        self.assertIn("Linux/Windows", plugin["memo"])
        self.assertEqual(plugin["version"], "0.4.20")
        self.assertNotIn("qmgrName", plugin["params"])
        self.assertNotIn("mqBinPath", plugin["params"])
        self.assertIn("processList", plugin["params"])
        self.assertNotIn("processCmdlineList", plugin["params"])
        self.assertNotIn("processUserList", plugin["params"])
        self.assertIn("logLevel", plugin["params"])
        self.assertNotIn("qmgrName", {row["name"] for row in plugin["paramDefine"]})
        self.assertNotIn("mqBinPath", {row["name"] for row in plugin["paramDefine"]})
        process_list = next(row for row in plugin["paramDefine"] if row["name"] == "processList")
        self.assertEqual(process_list["defaultValue"], "$.processList")
        self.assertEqual(process_list["valueType"], "string")
        self.assertFalse(any(row["defaultValue"].endswith(".join()") for row in plugin["paramDefine"]))
        log_level = next(row for row in plugin["paramDefine"] if row["name"] == "logLevel")
        self.assertEqual(log_level["defaultValue"], "ERROR")
        self.assertEqual(len(origins), 53)
        self.assertEqual(len(aliases), 53)
        self.assertEqual(len(metric_sets), 12)
        self.assertEqual(len({row["displayName"] for row in aliases}), 53)
        self.assertTrue(all(any("\u4e00" <= char <= "\u9fff" for char in row["displayName"]) for row in aliases))
        self.assertEqual({row["key"] for row in origins}, {row["name"] for row in aliases})
        self.assertTrue(all(isinstance(row, dict) and row.get("name") for row in metric_sets))
        origin_dimensions = {row["key"]: set(row["labels"]) for row in origins}
        for alias in aliases:
            self.assertEqual({row["dimName"] for row in alias["dims"]}, origin_dimensions[alias["originalMetrics"][0]])

    def test_alert_conditions_match_the_retired_template_and_pieces_are_shaped(self):
        """对账分两层：脚本里的 19 条定义 = 退役前的告警规则模板 xlsx（R3）里的 19 条（指标、比较方式、各档阈值、窗口 / 命中 / 恢复逐条相同）；
        hub 里的积木文件 = 这 19 条经最佳实践整形后的结果（按问题类型分成三段：可用性、性能与容量、日志与错误）。"""
        build = build_module()
        conditions = build.alert_conditions()
        self.assertEqual([(c["metricName"], c["type"], c["threshold"], c["alertCount"], c["recoverCount"], c["detectWindow"],
                         [(x["level"], x["threshold"]) for x in c["comparators"]]) for c in conditions],
                         [(m, t, v, n, r, w, lv) for m, t, v, n, r, w, lv in EXPECTED_CONDITIONS])
        pieces = [piece for piece, _warnings in build.alert_pieces.read_pieces(str(PIECES_FILE))]
        self.assertEqual([piece["name"] for piece in pieces],
                         ["IBM MQ监控-可用性", "IBM MQ监控-性能与容量", "IBM MQ监控-日志与错误"])
        self.assertEqual(sorted(cond["metric"] for piece in pieces for cond in piece["conditions"]), sorted(row[0] for row in EXPECTED_CONDITIONS))
        for _piece, warnings in build.alert_pieces.read_pieces(str(PIECES_FILE)):
            self.assertEqual(warnings, [])                                   # 导入工具对生成的模板没有任何提醒
            self.assertEqual((_piece["object_id"], _piece["operator"], _piece["interval"]), ("IBMMQ@ONEMODEL", "or", 60))
            self.assertEqual((_piece["kit"], _piece["kit_version"], _piece["source"]), (NAME, VERSION, "build_ibmmq_monitor_kit.py"))
            for key in ("description", "event_template", "recover_template", "suggestion"):
                self.assertTrue(_piece.get(key, "").strip(), "%s 缺 %s" % (_piece["name"], key))
        by_metric = {cond["metric"]: cond for piece in pieces for cond in piece["conditions"]}
        self.assertEqual([(t["level"], t["value"]) for t in by_metric["ibmmq_queue_usage_percent"]["thresholds"]], [("warning", 80), ("critical", 90)])
        self.assertEqual((by_metric["ibmmq_dlq_current_depth"]["count"], by_metric["ibmmq_dlq_current_depth"]["window"]), (1, 1))   # 整形后：死信队列有消息就报
        self.assertNotIn("ibmmq_queue_get_enabled", by_metric)
        # 每个条件引用的指标都是套件定义的别名
        names = {row["name"] for row in json.loads((KIT / "alias_metric.json").read_text())}
        for piece in pieces:
            for cond in piece["conditions"]:
                self.assertIn(cond["metric"], names, cond["metric"])

    def test_piece_file_header_and_rebuild(self):
        """文件头是统一的七行说明；构建脚本在临时目录重新生成的积木与 hub 里的逐字节相同，重复生成不写盘；开发目录不再有 xlsx。"""
        build = build_module()
        text = PIECES_FILE.read_text(encoding="utf-8")
        self.assertEqual(text.splitlines()[:2], [
            "# 告警策略积木：IBM MQ监控（IBMMQ@ONEMODEL）",
            "# 来源：套件「IBM MQ监控」%s；由 development/scripts/build_ibmmq_monitor_kit.py 生成，不要手改——改条件请改构建脚本后重新构建。" % VERSION])
        self.assertTrue(text.splitlines()[2].startswith("# 本文件 3 段：IBM MQ监控-可用性（"), text.splitlines()[2])
        self.assertEqual(text.splitlines()[4:7], [
            "# 导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。",
            "# 组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。",
            "# 字段与写法：formats/alert-kit/alert-policy-pieces.yaml"])
        self.assertEqual(text.count("\n---\n"), 2)                                   # 只有一段
        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch.object(build.alert_pieces, "PIECES_ROOT", temporary):
                path, changed = build.write_alert_pieces()
                self.assertTrue(changed)
                self.assertEqual(Path(path).read_text(encoding="utf-8"), text)
                self.assertEqual(build.write_alert_pieces(), (path, False))
        self.assertFalse(list(KIT.glob("*.xlsx")))
        self.assertFalse((KIT / "alertRule").exists())
        readme = (KIT / "readme").read_text(encoding="utf-8")
        for needle in (u"告警条件_IBM MQ监控.txt", "IBM MQ监控-可用性", "IBM MQ监控-日志与错误", u"告警策略积木导入", u"绑定已有策略"):
            self.assertIn(needle, readme, needle)
        self.assertNotIn("xlsx", readme)
        self.assertNotIn("openpyxl", BUILD.read_text(encoding="utf-8"))

    def test_fresh_build_has_no_alert_content_in_package(self):
        """新流程构建出的套件包：只有采集与指标定义，没有 alertRule、没有 xlsx；校验通过，不打「包内带有 alertRule」的提醒；
        产物目录里只有套件 zip 和它的 sha256。"""
        build = build_module()
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            copy = work / "ibmmq-monitoring"
            shutil.copytree(str(KIT), str(copy), ignore=shutil.ignore_patterns("__pycache__"))
            out = work / "out"
            with mock.patch.object(build, "KIT", copy):
                package = build.build_zip(out)
            with zipfile.ZipFile(str(package)) as archive:
                self.assertEqual(archive.namelist(), PACKAGE_ENTRIES)
                for item in archive.infolist():
                    mode = stat.S_IMODE(item.external_attr >> 16)
                    self.assertEqual(mode, 0o755 if item.is_dir() else 0o664)
                    self.assertNotIn("alertRule", item.filename)
                    self.assertFalse(item.filename.endswith(".xlsx"))
                self.assertEqual(archive.read(NAME + "/src/ibmmq_monitor.py"), archive.read(NAME + "/src/ibmmq_monitor.orig"))
            self.assertEqual(sorted(path.name for path in out.iterdir()), [package.name, package.name + ".sha256"])
            result = subprocess.run([sys.executable, str(VALIDATOR), str(package)], cwd=str(out), capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("alertRule", result.stdout)

    def test_build_script_help(self):
        result = subprocess.run([sys.executable, str(BUILD), "-h"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for needle in ("--output-dir", "--skip-zip", "--install", "--check", "--version", "示例", "退出码", "告警条件_IBM MQ监控.txt", "最佳实践整形"):
            self.assertIn(needle, result.stdout, needle)
        for gone in ("xlsx", "告警模板", "告警规则 JSON"):
            self.assertNotIn(gone, result.stdout, gone)

    def test_package(self):
        """hub 里的存量成品包（2026-12-31 之前打的，不重打）：结构、权限、指标类型。"""
        self.assertTrue(PACKAGE.is_file(), str(PACKAGE))
        with zipfile.ZipFile(PACKAGE) as package:
            self.assertEqual(package.namelist()[0], "IBM MQ监控/")
            for filename, key in (("origin_metric.json", "key"), ("alias_metric.json", "name")):
                definitions = json.loads(package.read("IBM MQ监控/" + filename))
                types = {row[key]: row["dataType"] for row in definitions}
                self.assertEqual(types["ibmmq_channel_status"], "string")
                self.assertEqual(types["ibmmq_channel_status_code"], "double")
            for item in package.infolist():
                mode = stat.S_IMODE(item.external_attr >> 16)
                self.assertEqual(mode, 0o755 if item.is_dir() else 0o664)
            self.assertIn("IBM MQ监控/src/ibmmq_monitor.orig", package.namelist())
            self.assertIn("IBM MQ监控/resource_discovery_define.json", package.namelist())
            self.assertNotIn("IBM MQ监控/IBMMQ@ONEMODEL.json", package.namelist())


if __name__ == "__main__":
    unittest.main()
