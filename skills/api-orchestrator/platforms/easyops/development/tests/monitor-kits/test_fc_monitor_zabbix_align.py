# -*- coding: utf-8 -*-
"""光纤交换机监控 1.0.24（对齐 Zabbix）离线回归。

覆盖：Brocade 传感器列号修正、ENTITY-SENSOR 状态换算、IF-MIB 接口指标与二次采样、
Ping、SNMP 可达性、新增任务参数、告警条件积木（三段：常规阈值「或」= 原有 + 传感器替换 + 新增；端口状态、接口状态「且」；
与 hub 存量成品包里的 alertRule JSON 逐条对账）、SFP 光功率只对在线端口输出、
端口/接口运行状态拆成状态码与实际状态两个指标，以及 DEBUG 诊断协议。
不连网络、不连设备：snmpget/snmpwalk/ping 用 /bin/sh 桩替代，样例取值按 Zabbix
「TEMP_PBC_FC_Brocade FC SNMP」模板的 OID 与 6 台真机导出时点的最新值形态构造
（传感器状态全为 4，温度 27~58℃、风扇 7670~13775rpm，CPU 3~14%、内存 28~41%）。

用真实 Python 2.7 回放：KIT_TEST_PYTHON=/path/to/pypy python3 -m unittest ...
"""
import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import yaml

HERE = Path(__file__).resolve()
DEVELOPMENT = HERE.parents[2]
SOURCE = DEVELOPMENT / "monitor-kits/fc-switch-monitoring/src/光纤交换机监控.py"
KIT = SOURCE.parents[1]
# 主机Ping监控的包内规则 JSON：用来核对 Ping 可达性条件同构。它随 alertRule 退役后可能已不存在，那时只跳过这一项比较
PING_RULE = DEVELOPMENT / "monitor-kits/ping-monitoring/alertRule/主机Ping监控.json"
PLUGIN_VERSION = "1.0.25"
PY2CHECK = DEVELOPMENT / "scripts/py2check.py"

SENSOR_TABLE = "1.3.6.1.4.1.1588.2.1.1.1.1.22.1"
FC_PORT_TABLE = "1.3.6.1.4.1.1588.2.1.1.1.6.2.1"
COMMUNITY = "public-secret-123"


def runtime():
    namespace = {"__name__": "fc_monitor_align_test"}
    exec(compile(SOURCE.read_bytes(), str(SOURCE), "exec"), namespace)
    return namespace


def scratch_dir(prefix):
    """临时目录放在仓库根的 tmp/（已 gitignore）下；拿不到仓库根时退回系统临时目录。"""
    root = HERE.parents[7]
    base = root / "tmp" / "fc-monitor-test"
    if (root / "skills").is_dir():
        base.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))
    return Path(tempfile.mkdtemp(prefix=prefix))


SH_SNMPGET = r'''#!/bin/sh
# 假 snmpget：最后一个参数是 OID，按 Brocade 6520 的返回形态输出
for a in "$@"; do OID="$a"; done
if [ -n "$FC_SHIM_SNMP_DOWN" ]; then
  echo "Timeout: No Response from 192.0.2.10:161" >&2
  exit 1
fi
case "$OID" in
  1.3.6.1.2.1.1.1.0) echo '.1.3.6.1.2.1.1.1.0 = STRING: "Brocade 6520 Fabric"' ;;
  1.3.6.1.2.1.1.2.0) echo '.1.3.6.1.2.1.1.2.0 = OID: .1.3.6.1.4.1.1588.2.1.1' ;;
  1.3.6.1.4.1.1588.2.1.1.1.26.1.0) echo '.1.3.6.1.4.1.1588.2.1.1.1.26.1.0 = Gauge32: 13' ;;
  1.3.6.1.4.1.1588.2.1.1.1.26.6.0) echo '.1.3.6.1.4.1.1588.2.1.1.1.26.6.0 = Gauge32: 33' ;;
  1.3.6.1.2.1.1.3.0) echo '.1.3.6.1.2.1.1.3.0 = Timeticks: (3905183420) 451 days, 23:43:54.20' ;;
  1.3.6.1.4.1.1588.2.1.1.1.1.7.0) echo '.1.3.6.1.4.1.1588.2.1.1.1.1.7.0 = INTEGER: 1' ;;
  1.3.6.1.4.1.1588.2.1.1.1.2.1.0) echo '.1.3.6.1.4.1.1588.2.1.1.1.2.1.0 = INTEGER: 97' ;;
  *) echo "No Such Object available on this agent at this OID" >&2; exit 2 ;;
esac
'''

SH_SNMPWALK = r'''#!/bin/sh
# 假 snmpwalk：最后一个参数是 OID；计数列每读一次自增，模拟两次采样之间流量在涨
for a in "$@"; do OID="$a"; done
STATE="${FC_SHIM_STATE:-/dev/null}"
col() {
  base="$1"; type="$2"; shift 2
  i=1
  for v in "$@"; do
    if [ "$v" = "NA" ]; then echo ".$base.$i = STRING: NA"; else echo ".$base.$i = $type: $v"; fi
    i=$((i + 1))
  done
}
counted() {
  base="$1"; type="$2"; step="$3"
  i=1
  while [ $i -le 3 ]; do
    { read n < "$STATE"; } 2>/dev/null || n=0; n=$((n + 1)); echo "$n" > "$STATE"
    echo ".$base.$i = $type: $((n * step + i))"
    i=$((i + 1))
  done
}
P=1.3.6.1.4.1.1588.2.1.1.1.6.2.1
S=%s
F=1.3.6.1.4.1.1588.2.1.1.1.28.1.1
I=1.3.6.1.2.1.31.1.1.1.1
T=1.3.6.1.2.1.2.2.1
case "$OID" in
  "$P".1) col "$P.1" INTEGER 1 2 3 ;;
  "$P".3) col "$P.3" INTEGER 11 11 11 ;;
  "$P".4) col "$P.4" INTEGER 1 1 2 ;;
  "$P".6) col "$P.6" INTEGER 4 4 1 ;;
  "$P".12) col "$P.12" INTEGER 16000 16000 8000 ;;
  "$P".28) col "$P.28" INTEGER 1 1 0 ;;
  "$P".13) counted "$P.13" Counter32 1000000 ;;
  "$P".14) counted "$P.14" Counter32 2000000 ;;
  "$P".15) counted "$P.15" Counter32 300 ;;
  "$P".16) counted "$P.16" Counter32 400 ;;
  "$P".19) col "$P.19" Counter32 0 0 0 ;;
  "$P".20) col "$P.20" Gauge32 0 0 0 ;;
  "$P".22) col "$P.22" Counter32 0 0 3 ;;
  "$P".21) col "$P.21" Counter32 0 NA 1 ;;
  "$P".26) col "$P.26" Counter32 0 0 0 ;;
  "$P".23) col "$P.23" Counter32 0 0 0 ;;
  "$P".24) col "$P.24" Counter32 0 0 0 ;;
  "$P".25) col "$P.25" Counter32 0 0 0 ;;
  "$S".1) echo ".$S.1.67 = INTEGER: 67"; echo ".$S.1.74 = INTEGER: 74"; echo ".$S.1.81 = INTEGER: 81" ;;
  "$S".2) echo ".$S.2.67 = INTEGER: 1"; echo ".$S.2.74 = INTEGER: 2"; echo ".$S.2.81 = INTEGER: 3" ;;
  "$S".3) echo ".$S.3.67 = INTEGER: 4"; echo ".$S.3.74 = INTEGER: 4"; echo ".$S.3.81 = INTEGER: 4" ;;
  "$S".4) echo ".$S.4.67 = INTEGER: 37"; echo ".$S.4.74 = INTEGER: 8141"; echo ".$S.4.81 = INTEGER: 0" ;;
  "$S".5) echo ".$S.5.67 = STRING: SLOT 0 TEMP 1"; echo ".$S.5.74 = STRING: SLOT 0 FAN 1"; echo ".$S.5.81 = STRING: SLOT 0 PS 1" ;;
  "$F".1) echo ".$F.1.16.1 = Gauge32: 41"; echo ".$F.1.16.2 = STRING: NA"; echo ".$F.1.16.3 = Gauge32: 45" ;;
  "$F".2) echo ".$F.2.16.1 = Gauge32: 3300" ;;
  "$F".4) echo ".$F.4.16.1 = Gauge32: -32"; echo ".$F.4.16.3 = Gauge32: -3695" ;;
  "$F".5) echo ".$F.5.16.1 = Gauge32: -37"; echo ".$F.5.16.3 = Gauge32: -3695" ;;
  "$I") col "$I" STRING 0/0 FC_port_0/4 FC_port_8 ;;
  "$T".3) col "$T.3" INTEGER 6 56 56 ;;
  "$T".7) col "$T.7" INTEGER 1 1 2 ;;
  "$T".8) col "$T.8" INTEGER 1 1 2 ;;
  1.3.6.1.2.1.31.1.1.1.15) col 1.3.6.1.2.1.31.1.1.1.15 Gauge32 1000 16000 16000 ;;
  1.3.6.1.2.1.31.1.1.1.6) counted 1.3.6.1.2.1.31.1.1.1.6 Counter64 12500000 ;;
  1.3.6.1.2.1.31.1.1.1.10) counted 1.3.6.1.2.1.31.1.1.1.10 Counter64 25000000 ;;
  "$T".14) counted "$T.14" Counter32 5 ;;
  "$T".20) col "$T.20" Counter32 0 0 0 ;;
  "$T".13) col "$T.13" Counter32 0 0 0 ;;
  "$T".19) col "$T.19" Counter32 0 0 0 ;;
  *) exit 0 ;;
esac
''' % SENSOR_TABLE

SH_PING = r'''#!/bin/sh
# 假 ping：Linux iputils 的输出形态
echo "PING 192.0.2.10 (192.0.2.10) 56(84) bytes of data."
if [ "$FC_SHIM_PING" = "down" ]; then
  echo "--- 192.0.2.10 ping statistics ---"
  echo "3 packets transmitted, 0 received, 100% packet loss, time 2015ms"
  exit 1
fi
echo "64 bytes from 192.0.2.10: icmp_seq=1 ttl=61 time=0.31 ms"
echo "64 bytes from 192.0.2.10: icmp_seq=2 ttl=61 time=0.29 ms"
echo "64 bytes from 192.0.2.10: icmp_seq=3 ttl=61 time=0.33 ms"
echo "--- 192.0.2.10 ping statistics ---"
echo "3 packets transmitted, 3 received, 0% packet loss, time 2004ms"
echo "rtt min/avg/max/mdev = 0.291/0.310/0.331/0.017 ms"
'''


def write_script(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class FCMonitorZabbixAlignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = scratch_dir("align-")
        cls.full_shims = cls.scratch / "bin"
        cls.snmp_only_shims = cls.scratch / "bin-noping"
        cls.full_shims.mkdir()
        cls.snmp_only_shims.mkdir()
        for directory in (cls.full_shims, cls.snmp_only_shims):
            write_script(directory / "snmpget", SH_SNMPGET)
            write_script(directory / "snmpwalk", SH_SNMPWALK)
        write_script(cls.full_shims / "ping", SH_PING)

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(str(cls.scratch), ignore_errors=True)

    def setUp(self):
        self.module = runtime()

    # ---------------------------------------------------------------- 单元
    def ordered(self, items):
        return self.module["OrderedDict"](items)

    def test_brocade_sensor_columns_follow_zabbix_template(self):
        oid = self.module["BrocadeMonitor"].OID
        self.assertEqual(oid["sensor_table"], SENSOR_TABLE)
        # Zabbix 模板：类型 .2、状态 .3、数值 .4（.1 是索引，.5 是描述）
        self.assertEqual((oid["sensor_type"], oid["sensor_status"], oid["sensor_value"]), (2, 3, 4))

    def test_brocade_sensors_output_real_status_value_temperature_and_fan_speed(self):
        monitor_class = self.module["BrocadeMonitor"]
        monitor = monitor_class.__new__(monitor_class)
        table = {
            SENSOR_TABLE + ".2": self.ordered([("67", 1), ("74", 2), ("81", 3)]),
            SENSOR_TABLE + ".3": self.ordered([("67", 4), ("74", 4), ("81", 4)]),
            SENSOR_TABLE + ".4": self.ordered([("67", 37), ("74", 8141), ("81", 0)]),
        }
        monitor.snmp = mock.Mock()
        monitor.snmp.walk.side_effect = lambda oid: table.get(oid, {})
        rows = monitor.collect_sensors("192.0.2.10")
        by_name = dict((row["dims"]["sensor_name"], row["vals"]) for row in rows)
        self.assertEqual(sorted(by_name), ["Fan_74", "PS_81", "Temp_67"])
        # 真机形态：健康传感器状态值是 4（不再是旧列号取到的类型码）
        self.assertEqual(by_name["Temp_67"], {"m_sensor_value": 37.0, "m_sensor_status": 4.0, "m_sensor_temperature": 37.0})
        self.assertEqual(by_name["Fan_74"], {"m_sensor_value": 8141.0, "m_sensor_status": 4.0, "m_sensor_fan_speed": 8141.0})
        self.assertEqual(by_name["PS_81"], {"m_sensor_value": 0.0, "m_sensor_status": 4.0})
        # 只走 Zabbix 模板用到的三列：类型 .2、状态 .3、数值 .4
        self.assertEqual(sorted(call[0][0] for call in monitor.snmp.walk.call_args_list),
                         sorted([SENSOR_TABLE + ".2", SENSOR_TABLE + ".3", SENSOR_TABLE + ".4"]))

    def test_sensor_placeholder_65535_is_not_reported_as_temperature(self):
        """1.0.20：65535 是「无传感器」占位值，不进入温度/转速指标（Brocade 与 ENTITY-SENSOR 两个分支）。"""
        monitor_class = self.module["BrocadeMonitor"]
        monitor = monitor_class.__new__(monitor_class)
        table = {
            SENSOR_TABLE + ".2": self.ordered([("67", 1), ("74", 2)]),
            SENSOR_TABLE + ".3": self.ordered([("67", 4), ("74", 4)]),
            SENSOR_TABLE + ".4": self.ordered([("67", 65535), ("74", 65535)]),
        }
        monitor.snmp = mock.Mock()
        monitor.snmp.walk.side_effect = lambda oid: table.get(oid, {})
        by_name = dict((row["dims"]["sensor_name"], row["vals"]) for row in monitor.collect_sensors("192.0.2.10"))
        self.assertEqual(by_name["Temp_67"], {"m_sensor_value": 65535.0, "m_sensor_status": 4.0})
        self.assertEqual(by_name["Fan_74"], {"m_sensor_value": 65535.0, "m_sensor_status": 4.0})
        snmp = mock.Mock()
        entity = {
            "1.3.6.1.2.1.99.1.1.1.4": self.ordered([("1", 65535)]),
            "1.3.6.1.2.1.99.1.1.1.5": self.ordered([("1", 1)]),
            "1.3.6.1.2.1.99.1.1.1.3": self.ordered([("1", 8)]),
        }
        snmp.walk.side_effect = lambda oid: entity.get(oid, {})
        rows = self.module["entity_sensor_rows"](snmp, self.ordered([("1", "Temp 1")]), "192.0.2.10", u"测试")
        self.assertEqual(rows[0]["vals"], {"m_sensor_value": 65535.0, "m_sensor_status": 4.0})

    def test_standard_branches_normalize_sensor_status_to_brocade_codes(self):
        for name in ["CiscoMDSMonitor", "HuaweiMonitor", "FCMgmtMonitor"]:
            with self.subTest(brand=name):
                monitor_class = self.module[name]
                monitor = monitor_class.__new__(monitor_class)
                if name == "CiscoMDSMonitor":
                    name_oid = monitor.OID["ent_phynum_table"] + ".7"
                else:
                    name_oid = monitor.OID["ent_phy_name"]
                table = {
                    name_oid: self.ordered([("1", "温度传感器"), ("2", "Fan 1"), ("3", "Power Supply")]),
                    "1.3.6.1.2.1.99.1.1.1.4": self.ordered([("1", 38), ("2", 9000), ("3", 12)]),
                    # entPhySensorStatus：1=ok、3=nonCritical、4=critical
                    "1.3.6.1.2.1.99.1.1.1.5": self.ordered([("1", 1), ("2", 3), ("3", 4)]),
                    # entPhySensorType：8=celsius、10=rpm、5=amperes
                    "1.3.6.1.2.1.99.1.1.1.3": self.ordered([("1", 8), ("2", 10), ("3", 5)]),
                }
                monitor.snmp = mock.Mock()
                monitor.snmp.walk.side_effect = lambda oid: table.get(oid, {})
                rows = monitor.collect_sensors("192.0.2.10")
                values = dict((row["dims"]["sensor_name"], row["vals"]) for row in rows)
                self.assertEqual(values["温度传感器"], {"m_sensor_value": 38.0, "m_sensor_status": 4.0, "m_sensor_temperature": 38.0})
                self.assertEqual(values["Fan 1"], {"m_sensor_value": 9000.0, "m_sensor_status": 5.0, "m_sensor_fan_speed": 9000.0})
                self.assertEqual(values["Power Supply"], {"m_sensor_value": 12.0, "m_sensor_status": 2.0})
        self.assertEqual(self.module["ENTITY_SENSOR_STATUS_MAP"], {1: 4, 2: 1, 3: 5, 4: 2, 5: 2})

    def test_port_state_text_mapping(self):
        """1.0.21：状态码 → 实际状态文本。按各 MIB 的枚举名；标准之外的取值记 other(<码>)；非整数不产出。"""
        m = self.module
        state = m["port_state_text"]
        self.assertEqual([state(m["SW_PORT_STATE_TEXT"], code) for code in (0, 1, 2, 3, 4)],
                         [u"unknown", u"online", u"offline", u"testing", u"faulty"])
        self.assertEqual([state(m["IF_OPER_STATE_TEXT"], code) for code in range(1, 8)],
                         [u"up", u"down", u"testing", u"unknown", u"dormant", u"notPresent", u"lowerLayerDown"])
        self.assertEqual([state(m["CONN_UNIT_PORT_STATE_TEXT"], code) for code in range(1, 6)],
                         [u"unknown", u"unused", u"ready", u"warning", u"failure"])
        # 标准之外的取值：原样带上状态码，不猜含义
        self.assertEqual((state(m["SW_PORT_STATE_TEXT"], 9), state(m["SW_PORT_STATE_TEXT"], -1), state(m["IF_OPER_STATE_TEXT"], 0)),
                         (u"other(9)", u"other(-1)", u"other(0)"))
        for bad in (None, True, 1.5, "x", float("nan")):
            self.assertEqual(state(m["SW_PORT_STATE_TEXT"], bad), None, bad)
        self.assertEqual(state(m["SW_PORT_STATE_TEXT"], "2"), u"offline")             # 设备返回的文本形态数字也认
        # 写入行：有状态码才有实际状态
        values = m["OrderedDict"]()
        self.assertEqual((m["set_port_state"](values, m["SW_PORT_STATE_TEXT"], 1), dict(values)), (True, {"m_port_oper_state": u"online"}))
        values = m["OrderedDict"]()
        self.assertEqual((m["set_port_state"](values, m["IF_OPER_STATE_TEXT"], None, m["K_IF_OPER_STATE"]), dict(values)), (False, {}))
        self.assertEqual(m["K_PORT_OPER_STATE"], "m_port_oper_state")
        self.assertEqual(m["K_IF_OPER_STATE"], "m_if_oper_state")

    def test_port_state_follows_each_vendor_mib(self):
        """1.0.21：Cisco MDS、华为、FCMGMT 三个分支按自己的 MIB 枚举输出实际状态，与已有的状态数值同行。"""
        m = self.module
        to_text, ordered = m["to_text"], self.ordered
        # Cisco MDS：ifOperStatus 1 up / 2 down / 3 testing / 7 lowerLayerDown
        cisco = m["CiscoMDSMonitor"].__new__(m["CiscoMDSMonitor"])
        cisco.snmp = mock.Mock()
        cisco_oid = m["CiscoMDSMonitor"].OID
        cisco_table = {
            cisco_oid["if_table"] + "." + to_text(cisco_oid["if_desc"]): ordered([("1", "mgmt0"), ("2", "fc1/1"), ("3", "fc1/2"), ("4", "fc1/3"), ("5", "fc1/4")]),
            cisco_oid["if_table"] + "." + to_text(cisco_oid["if_oper_status"]): ordered([("1", 1), ("2", 1), ("3", 2), ("4", 3), ("5", 7)]),
        }
        cisco.snmp.walk.side_effect = lambda oid: cisco_table.get(oid, m["OrderedDict"]())
        self.assertEqual([(row["dims"]["port_name"], row["vals"]["m_port_oper_status"], row["vals"]["m_port_oper_state"])
                          for row in cisco.collect_port_status("192.0.2.10")],
                         [("fc1/1", 1.0, u"up"), ("fc1/2", 0.0, u"down"), ("fc1/3", 2.0, u"testing"), ("fc1/4", 0.0, u"lowerLayerDown")])
        # 华为 / FCMGMT：connUnitPortStatus 1 unknown / 2 unused / 3 ready / 4 warning / 5 failure
        for name in ["HuaweiMonitor", "FCMgmtMonitor"]:
            with self.subTest(brand=name):
                monitor_class = m[name]
                monitor = monitor_class.__new__(monitor_class)
                monitor.snmp = mock.Mock()
                oid = monitor_class.OID
                base = oid["fc_port_table"]
                table = {
                    base + "." + to_text(oid["fc_port_name"]): ordered([("%d" % i, "FC1/%d" % i) for i in range(1, 7)]),
                    base + "." + to_text(oid["fc_port_oper_status"]): ordered(
                        [("1", 1), ("2", 2), ("3", 3), ("4", 4), ("5", 5), ("6", 9)]),
                }
                monitor.snmp.walk.side_effect = lambda walked, table=table: table.get(walked, m["OrderedDict"]())
                self.assertEqual([(row["dims"]["port_name"], row["vals"]["m_port_oper_status"], row["vals"]["m_port_oper_state"])
                                  for row in monitor.collect_port_status("192.0.2.10")],
                                 [("FC1/1", 0.0, u"unknown"), ("FC1/2", 0.0, u"unused"), ("FC1/3", 1.0, u"ready"),
                                  ("FC1/4", 5.0, u"warning"), ("FC1/5", 3.0, u"failure"), ("FC1/6", 0.0, u"other(9)")])
        # 状态列整列取不到（设备不支持该 OID）：状态与实际状态都不输出，不会只出一半
        for name in ["HuaweiMonitor", "FCMgmtMonitor"]:
            monitor_class = m[name]
            monitor = monitor_class.__new__(monitor_class)
            monitor.snmp = mock.Mock()
            oid = monitor_class.OID
            base = oid["fc_port_table"]
            table = {base + "." + to_text(oid["fc_port_name"]): ordered([("1", "FC1/1")]),
                     base + "." + to_text(oid["fc_port_speed"]): ordered([("1", 8000)])}
            monitor.snmp.walk.side_effect = lambda walked, table=table: table.get(walked, m["OrderedDict"]())
            rows = monitor.collect_port_status("192.0.2.10")
            self.assertEqual((len(rows), set(rows[0]["vals"])), (1, {"m_port_speed"}), name)
        # DEBUG 摘要里未输出原因指向端口状态
        self.assertIn("成对输出", m["_missing_reason"]("m_port_oper_state", {}))
        self.assertIn("IF-MIB", m["_missing_reason"]("m_if_oper_state", {}))

    def if_client(self):
        client = mock.Mock()
        table = self.ordered([
            ("1.3.6.1.2.1.31.1.1.1.1", self.ordered([("1", "0/0"), ("2", "FC port 0/4"), ("3", "FC port 8"), ("4", "FC port 9")])),
            ("1.3.6.1.2.1.2.2.1.3", self.ordered([("1", 6), ("2", 56), ("3", 56), ("4", 56)])),
            ("1.3.6.1.2.1.2.2.1.7", self.ordered([("1", 1), ("2", 1), ("3", 2), ("4", 1)])),
            ("1.3.6.1.2.1.2.2.1.8", self.ordered([("1", 1), ("2", 1), ("3", 2), ("4", 2)])),
            ("1.3.6.1.2.1.31.1.1.1.15", self.ordered([("1", 1000), ("2", 16000), ("3", 16000), ("4", 16000)])),
            ("1.3.6.1.2.1.31.1.1.1.6", self.ordered([("1", 10), ("2", 1000), ("3", 10), ("4", 500)])),
            ("1.3.6.1.2.1.31.1.1.1.10", self.ordered([("1", 20), ("2", 2000), ("3", 20), ("4", 500)])),
            ("1.3.6.1.2.1.2.2.1.14", self.ordered([("1", 0), ("2", 5), ("3", 0), ("4", 7)])),
            ("1.3.6.1.2.1.2.2.1.20", self.ordered([("1", 0), ("2", 7), ("3", 0), ("4", 7)])),
            ("1.3.6.1.2.1.2.2.1.13", self.ordered([("1", 0), ("2", 3), ("3", 0), ("4", 0)])),
            ("1.3.6.1.2.1.2.2.1.19", self.ordered([("1", 0), ("2", 4), ("3", 0), ("4", 0)])),
        ])
        client.walk.side_effect = lambda oid: table.get(oid, self.module["OrderedDict"]())
        return client

    def test_if_metrics_use_zabbix_oids_and_discovery_filter(self):
        client = self.if_client()
        rows = self.module["collect_if_metrics"](client, "192.0.2.10", 0)
        # Zabbix 发现过滤：ifType=56 且 ifAdminStatus=1 → 管理以太网口(类型 6)与管理 Down 的口都不采
        self.assertEqual([row["dims"] for row in rows],
                         [{"ip": "192.0.2.10", "if_name": "FC port 0/4"}, {"ip": "192.0.2.10", "if_name": "FC port 9"}])
        self.assertEqual(rows[0]["vals"], self.ordered([
            ("m_if_in_bytes", 1000.0), ("m_if_out_bytes", 2000.0), ("m_if_in_errors", 5.0), ("m_if_out_errors", 7.0),
            ("m_if_in_discards", 3.0), ("m_if_out_discards", 4.0), ("m_if_speed", 16000.0), ("m_if_oper_status", 1.0),
            ("m_if_oper_state", u"up")]))                    # 1.0.21：状态码之后紧跟实际状态文本
        self.assertEqual((rows[1]["vals"]["m_if_oper_status"], rows[1]["vals"]["m_if_oper_state"]), (2.0, u"down"))
        self.assertEqual(sorted(call[0][0] for call in client.walk.call_args_list), sorted([
            "1.3.6.1.2.1.31.1.1.1.1", "1.3.6.1.2.1.2.2.1.3", "1.3.6.1.2.1.2.2.1.7", "1.3.6.1.2.1.2.2.1.8",
            "1.3.6.1.2.1.31.1.1.1.15", "1.3.6.1.2.1.31.1.1.1.6", "1.3.6.1.2.1.31.1.1.1.10",
            "1.3.6.1.2.1.2.2.1.14", "1.3.6.1.2.1.2.2.1.20", "1.3.6.1.2.1.2.2.1.13", "1.3.6.1.2.1.2.2.1.19"]))

    def two_sample_rows(self, client, later, clocks):
        """第二次采样改用 later 里的计数，时钟固定，等待不真睡。"""
        first = client.walk.side_effect
        state = {"second": False}

        def side_effect(oid):
            if state["second"]:
                return later.get(oid, self.module["OrderedDict"]())
            return first(oid)

        client.walk.side_effect = side_effect
        clock = mock.Mock(wraps=time)
        clock.time.side_effect = list(clocks)
        clock.sleep.side_effect = lambda seconds: state.__setitem__("second", True)
        with mock.patch.dict(self.module, {"time": clock}):
            rows = self.module["collect_if_metrics"](client, "192.0.2.10", clocks[1] - clocks[0])
        clock.sleep.assert_called_once_with(clocks[1] - clocks[0])
        return rows

    def test_if_rates_come_from_two_samples(self):
        client = self.if_client()
        later = self.ordered([("1.3.6.1.2.1.31.1.1.1.6", self.ordered([("2", 3000)])),
                              ("1.3.6.1.2.1.2.2.1.14", self.ordered([("2", 25)])),
                              ("1.3.6.1.2.1.31.1.1.1.10", self.ordered([("2", 4000)])),
                              ("1.3.6.1.2.1.2.2.1.20", self.ordered([("2", 7)])),
                              ("1.3.6.1.2.1.2.2.1.13", self.ordered([("2", 3)])),
                              ("1.3.6.1.2.1.2.2.1.19", self.ordered([("2", 4)]))])
        rows = self.two_sample_rows(client, later, (1000.0, 1010.0))
        values = dict((row["dims"]["if_name"], row["vals"]) for row in rows)
        port, idle = values["FC port 0/4"], values["FC port 9"]
        self.assertAlmostEqual(port["m_if_in_utilization"], (2000.0 / 10) * 8 / (16000 * 1e6) * 100)
        self.assertAlmostEqual(port["m_if_out_utilization"], (2000.0 / 10) * 8 / (16000 * 1e6) * 100)
        self.assertEqual((port["m_if_in_errors_rate"], port["m_if_out_errors_rate"]), (2.0, 0.0))
        self.assertEqual((port["m_if_in_bytes"], port["m_if_in_discards"]), (1000.0, 3.0))
        # 第二个口第二次采样没有字节计数：不输出速率类指标，也不补零
        for metric in ["m_if_in_utilization", "m_if_out_utilization", "m_if_in_errors_rate", "m_if_out_errors_rate"]:
            self.assertNotIn(metric, idle)

    def test_if_rates_are_not_faked_on_wrap_or_zero_speed(self):
        client = self.if_client()
        later = self.ordered([("1.3.6.1.2.1.31.1.1.1.6", self.ordered([("2", 10)])),        # 计数回绕
                              ("1.3.6.1.2.1.31.1.1.1.10", self.ordered([("2", 2000)])),      # 没有增量
                              ("1.3.6.1.2.1.2.2.1.14", self.ordered([("2", 6)])),
                              ("1.3.6.1.2.1.2.2.1.20", self.ordered([("2", 7)])),
                              ("1.3.6.1.2.1.2.2.1.13", self.ordered([("2", 3)])),
                              ("1.3.6.1.2.1.2.2.1.19", self.ordered([("2", 4)]))])
        rows = self.two_sample_rows(client, later, (1000.0, 1010.0))
        port = dict((row["dims"]["if_name"], row["vals"]) for row in rows)["FC port 0/4"]
        self.assertNotIn("m_if_in_utilization", port)
        self.assertEqual(port["m_if_out_utilization"], 0.0)
        self.assertEqual(port["m_if_in_errors_rate"], 0.1)

    def environment(self, **changes):
        environment = {"EASYOPS_COLLECTOR_ip": "192.0.2.10", "EASYOPS_COLLECTOR_community": COMMUNITY}
        environment.update({"EASYOPS_COLLECTOR_" + key: value for key, value in changes.items()})
        return environment

    def test_new_task_parameters_defaults_and_validation(self):
        with mock.patch.dict(os.environ, self.environment(), clear=True):
            self.assertEqual(self.module["load_extra_config"](), {"ping_count": 3, "ping_timeout": 2, "sample_interval": 10})
            self.assertEqual(self.module["load_extra_config"](), {"ping_count": 3, "ping_timeout": 2, "sample_interval": 10})
        with mock.patch.dict(os.environ, self.environment(pingCount="5", pingTimeout="1", sampleInterval="0"), clear=True):
            self.assertEqual(self.module["load_extra_config"](), {"ping_count": 5, "ping_timeout": 1, "sample_interval": 0})
        for name, value in [("pingCount", "0"), ("pingCount", "11"), ("pingTimeout", "31"), ("sampleInterval", "301"),
                            ("sampleInterval", "abc"), ("pingCount", "３"), ("sampleInterval", "-1"), ("pingCount", "1.5")]:
            with self.subTest(param=name, value=value), mock.patch.dict(os.environ, self.environment(**{name: value}), clear=True):
                with self.assertRaises(self.module["ConfigError"]) as raised:
                    self.module["load_extra_config"]()
                self.assertIn(name, str(raised.exception))
                self.assertIn(name, raised.exception.fix)

    def test_ping_states(self):
        log = self.module["DebugLog"]("DEBUG")
        reachable = "PING 192.0.2.10\n3 packets transmitted, 3 received, 0% packet loss, time 2004ms\nrtt min/avg/max/mdev = 0.291/0.310/0.331/0.017 ms"
        self.assertEqual(self.module["parse_ping_output"](reachable, 0), (1.0, 0.0, 0.31))
        self.assertEqual(self.module["parse_ping_output"]("3 packets transmitted, 0 received, 100% packet loss", 1), (0.0, 100.0, None))
        with mock.patch.dict(os.environ, {"PATH": str(self.full_shims)}, clear=True):
            values, state = self.module["run_ping"]("192.0.2.10", 3, 2, log)
            self.assertEqual((values, state), ({"ping_available": 1.0, "ping_packet_loss_pct": 0.0, "ping_rtt_avg_ms": 0.31}, "ok"))
        with mock.patch.dict(os.environ, {"PATH": str(self.full_shims), "FC_SHIM_PING": "down"}, clear=True):
            # 全部丢包只出 ping_available=0
            self.assertEqual(self.module["run_ping"]("192.0.2.10", 3, 2, log), ({"ping_available": 0.0}, "down"))
        for path in ["", str(self.snmp_only_shims), "/nonexistent"]:
            with self.subTest(path=path), mock.patch.dict(os.environ, {"PATH": path}, clear=True):
                self.assertEqual(self.module["run_ping"]("192.0.2.10", 3, 2, log), ({}, "missing"))
        self.assertTrue(any(item["code"] == "PING_COMMAND_MISSING" for item in log.problems))

    def test_redaction_keeps_text_readable_with_short_credentials(self):
        redact = self.module["redact"]
        with mock.patch.dict(os.environ, self.environment(community="c", auth_key="k3y"), clear=True):
            # 1~3 个字符的凭证只替换独立成词的出现：不被同一个字母打散，也不泄露
            # 函数名里的 c、k3ys 里的 k3y 都保留；独立出现的 c（含 -c 的参数值位置）和 k3y 被替换
            self.assertEqual(redact(u"load_extra_config abc c -c k3y k3ys"), u"load_extra_config abc ****** -****** ****** k3ys")
        with mock.patch.dict(os.environ, self.environment(community="public-secret"), clear=True):
            # 4 个字符及以上的凭证照旧全部替换
            self.assertEqual(redact(u"x public-secret y PUBLIC-SECRET"), u"x ****** y PUBLIC-SECRET")

    def test_snmp_unavailable_outputs_json_with_zero_and_ping(self):
        output = io.StringIO()
        environment = self.environment(logLevel="ERROR")
        environment["PATH"] = str(self.full_shims)
        timeout = self.module["Result"](False, b"", "Timeout: No Response from 192.0.2.10:161")
        with mock.patch.dict(os.environ, environment, clear=True), contextlib.redirect_stdout(output):
            with mock.patch.object(self.module["SNMPClient"], "_execute", return_value=timeout):
                self.assertEqual(self.module["main"]([]), 0)
        text = output.getvalue()
        self.assertNotIn("COLLECT_ERROR", text)
        records = json.loads(text)
        self.assertEqual(records[0], {"dims": {"ip": "192.0.2.10"}, "vals": {"m_snmp_available": 0.0}})
        self.assertEqual(records[1]["dims"], {"ip": "192.0.2.10"})
        self.assertEqual(records[1]["vals"]["ping_available"], 1.0)
        self.assertEqual(len(records), 2)

    def test_snmp_available_is_merged_into_device_row(self):
        client = mock.Mock(timeout=10, retries=0)
        client.get.return_value = self.module["Result"](True, "FC device", "")
        monitor = mock.Mock()
        for stage in ["collect_system", "collect_port_status", "collect_port_traffic", "collect_port_errors", "collect_sensors", "collect_sfp"]:
            getattr(monitor, stage).return_value = []
        monitor.collect_system.return_value = [{"dims": {"ip": "192.0.2.10"}, "vals": {"m_cpu_usage": 10.0}}]
        mapping = {"detect_vendor": lambda unused: "brocade", "VENDOR_MONITOR_MAP": {"brocade": lambda unused: monitor},
                   "collect_if_metrics": lambda *args: []}
        with mock.patch.dict(self.module, mapping):
            records = self.module["collect_all"](client, "192.0.2.10")
            # 行数不变，SNMP 可达性并入设备级记录
            self.assertEqual((len(records), records[0]["vals"]["m_snmp_available"]), (1, 1.0))
            monitor.collect_system.return_value = [{"dims": {"ip": "192.0.2.10", "port_name": "FC1"}, "vals": {"m_port_speed": 8.0}}]
            records = self.module["collect_all"](client, "192.0.2.10")
            self.assertEqual(records[-1], {"dims": {"ip": "192.0.2.10"}, "vals": {"m_snmp_available": 1.0}})

    # ---------------------------------------------------------------- 端到端
    def run_script(self, interpreter=None, shims="full", extra=None, **params):
        environment = {"PATH": str(self.full_shims if shims == "full" else self.snmp_only_shims),
                       "EASYOPS_COLLECTOR_ip": "192.0.2.10", "EASYOPS_COLLECTOR_community": COMMUNITY,
                       "EASYOPS_COLLECTOR_sampleInterval": "1",
                       "FC_SHIM_STATE": str(self.scratch / ("state-" + str(time.time()))),
                       "PYTHONDONTWRITEBYTECODE": "1"}
        environment.update(extra or {})
        for key, value in params.items():
            environment["EASYOPS_COLLECTOR_" + key] = value
        return subprocess.run([interpreter or sys.executable, str(SOURCE)], capture_output=True, env=environment, timeout=120)

    @staticmethod
    def by_dims(records, **dims):
        for record in records:
            if all(record["dims"].get(key) == value for key, value in dims.items()):
                return record["vals"]
        return None

    def test_end_to_end_brocade_with_shim_commands(self):
        result = self.run_script()
        self.assertEqual((result.returncode, result.stderr), (0, b""), result.stderr)
        records = json.loads(result.stdout.decode("utf-8"))
        device = self.by_dims(records, ip="192.0.2.10")
        self.assertEqual(device, {"m_cpu_usage": 13.0, "m_mem_usage": 33.0, "m_sys_uptime": 39051834.2,
                                  "m_oper_status": 1.0, "m_domain_id": 97.0, "m_snmp_available": 1.0})
        ping = [record["vals"] for record in records if "ping_available" in record["vals"]]
        self.assertEqual(ping, [{"ping_available": 1.0, "ping_packet_loss_pct": 0.0, "ping_rtt_avg_ms": 0.31}])
        sensors = dict((record["dims"]["sensor_name"], record["vals"]) for record in records if "sensor_name" in record["dims"])
        self.assertEqual(sensors["Temp_67"]["m_sensor_temperature"], 37.0)
        self.assertEqual(sensors["Fan_74"]["m_sensor_fan_speed"], 8141.0)
        self.assertEqual(set(values["m_sensor_status"] for values in sensors.values()), {4.0})
        interfaces = dict((record["dims"]["if_name"], record["vals"]) for record in records if "if_name" in record["dims"])
        # 管理以太网口（ifType=6）和管理 Down 的 FC port 8 都被过滤掉
        self.assertEqual(sorted(interfaces), ["FC_port_0/4"])
        port = interfaces["FC_port_0/4"]
        self.assertEqual((port["m_if_speed"], port["m_if_oper_status"], port["m_if_out_errors_rate"]), (16000.0, 1.0, 0.0))
        # 桩的入口错误计数每次 walk 加 5，两次采样差 45 个，间隔约 1 秒
        self.assertTrue(40.0 < port["m_if_in_errors_rate"] < 46.0, port["m_if_in_errors_rate"])
        # 两次采样字节差 112500000，间隔约 1 秒 ≈ 0.9 Gbit/s，占 16 Gbit/s 端口约 5.5%
        self.assertTrue(5.0 < port["m_if_in_utilization"] < 6.0, port["m_if_in_utilization"])
        # 已有指标照旧
        self.assertEqual(sorted((r["dims"]["port_name"], r["vals"]["m_port_crc_errors"]) for r in records if "m_port_crc_errors" in r["vals"]),
                         [("1", 0.0), ("2", 0.0), ("3", 3.0)])
        self.assertEqual(self.value_at(records, "m_sfp_rx_power"), ({"ip": "192.0.2.10", "port_name": "1"}, -32.0))
        # 1.0.20：端口 3 不在线（桩里 swFCPortOpStatus=2），它的 SFP 读数是端口没起来时的底数——
        # 温度照常输出，收/发光功率不输出（否则会被「SFP 接收光功率 < -10 dBm」判成告警）
        sfp_rows = [row["vals"] for row in records if row["dims"].get("port_name") == "3" and "m_sfp_temperature" in row["vals"]]
        self.assertEqual(sfp_rows, [{"m_sfp_temperature": 45.0}])
        self.assertEqual([row["vals"].get("m_sfp_rx_power") for row in records if row["dims"].get("port_name") == "3" and "m_sfp_temperature" in row["vals"]], [None])
        self.assertEqual(self.value_at(records, "m_port_oper_status"), ({"ip": "192.0.2.10", "port_name": "1"}, 1.0))
        origin_keys = set(item["key"] for item in json.loads((KIT / "origin_metric.json").read_text(encoding="utf-8")))
        self.assertEqual(set(key for record in records for key in record["vals"]) - origin_keys, set())
        # 1.0.21：端口运行状态（数值）与端口实际状态（文本）按端口成对输出；桩里端口 1、2 在线、端口 3 离线
        self.assertEqual([(r["dims"]["port_name"], r["vals"]["m_port_oper_status"], r["vals"]["m_port_oper_state"])
                          for r in records if "m_port_oper_status" in r["vals"]],
                         [("1", 1.0, u"online"), ("2", 1.0, u"online"), ("3", 0.0, u"offline")])
        self.assertEqual(port["m_if_oper_state"], u"up")
        # 全部输出里只有这四项是文本（1.0.21 两项实际状态、1.0.24 两个 SFP 光功率状态），其余仍是数值
        # 桩里端口 1 在线，SFP 接收 -32、发射 -37（原值，0.1 dBm）= -3.2、-3.7 dBm，两个方向都是正常
        self.assertEqual(set(key for record in records for key, value in record["vals"].items() if not isinstance(value, float)),
                         {"m_port_oper_state", "m_if_oper_state", "m_sfp_rxpower_state", "m_sfp_txpower_state"})
        # SFP 行与端口状态行的维度相同（设备IP + 端口名称），要按「端口名 + 含 SFP 温度」找，不能取同维度的第一条记录
        sfp = [row["vals"] for row in records if row["dims"].get("port_name") == "1" and "m_sfp_temperature" in row["vals"]]
        self.assertEqual([(vals.get("m_sfp_rxpower_state"), vals.get("m_sfp_txpower_state")) for vals in sfp], [(u"normal", u"normal")])
        # 端口 3 不在线：没有光功率，也没有光功率状态
        self.assertEqual([key for vals in sfp_rows for key in vals if "power" in key], [])
        self.assertIn(b'"online"', result.stdout)             # 文本原样输出
        self.assertIn(b'"offline"', result.stdout)

    def test_sfp_power_only_for_online_ports(self):
        """1.0.20：SFP 收/发光功率只对在线端口输出；温度不受影响；DEBUG 说明有多少非在线端口的读数未输出。"""
        # 端口在线判断：同一索引直查；SFP 索引带 WWN 前缀时按末段端口号匹配；状态表里找不到返回 None
        is_online = self.module["BrocadeMonitor"]._port_is_online
        self.assertEqual((is_online({"1": True, "10.00.50.6": False}, "1"), is_online({"wwn.1": True}, "10.00.50.1"),
                         is_online({"1": True}, "9")), (True, True, None))
        result = self.run_script(logLevel="DEBUG")
        text = result.stdout.decode("utf-8")
        self.assertEqual((result.returncode, result.stderr), (0, b""), result.stderr)
        # 桩里端口 3 不在线、SFP 读数是无光时的底数：功率不输出，但 DEBUG 把这件事说清楚
        self.assertIn("[VERDICT] SFP 收/发光功率只对在线端口输出：1 个非在线端口的读数未输出", text)
        trace = [line for line in text.splitlines() if line.startswith("[TRACE]") and "Brocade SFP" in line]
        self.assertEqual(len(trace), 1, trace)
        self.assertIn("1 个非在线端口的光功率读数未输出", trace[0])
        debug = [json.loads(line[len("[DEBUG] "):]) for line in text.splitlines()
                 if line.startswith("[DEBUG] ") and '"sfp.brocade"' in line]
        self.assertEqual(len(debug), 1)
        self.assertEqual((debug[0]["power_skipped_offline"], debug[0]["power_port_unknown"]), (1, 0))
        # 1.0.24：接收、发射光功率状态只对在线端口输出——端口 1 两个方向都是正常，端口 3（不在线）没有状态
        self.assertIn("光功率状态：接收——正常 1 个；发射——正常 1 个", trace[0])
        self.assertIn("[VERDICT] SFP 光功率状态：接收——正常 1 个；发射——正常 1 个。", text)
        self.assertEqual((debug[0]["rx_states"], debug[0]["tx_states"]), ({"normal": 1}, {"normal": 1}))
        self.assertNotIn("SFP_POWER_ABNORMAL", text)

    def test_debug_output_follows_protocol_and_hides_credentials(self):
        result = self.run_script(logLevel="DEBUG")
        text = result.stdout.decode("utf-8")
        self.assertEqual((result.returncode, result.stderr), (0, b""), result.stderr)
        self.assertTrue(text.startswith("COLLECT_ERROR:\n[VERDICT] 采集成功：设备 192.0.2.10:161（品牌 Brocade）"), text[:200])
        verdict = [line for line in text.splitlines() if line.startswith("[VERDICT]")]
        self.assertTrue(any("接口指标(IF-MIB)=1行" in line and "传感器=3行" in line for line in verdict), verdict)
        self.assertTrue(any(line == "[VERDICT] Ping 可达（丢包 0.0%，平均时延 0.31 ms）。" for line in verdict), verdict)
        self.assertEqual([line for line in text.splitlines() if line.startswith("[DIAGNOSIS]")],
                         ["[DIAGNOSIS] 未发现问题。"])
        traces = [line for line in text.splitlines() if line.startswith("[TRACE]")]
        for fragment in ["阶段【FC端口状态】完成：输出 3 行", "品牌探测", "IF-MIB：发现 3 个接口", "Brocade 传感器：共 3 个", "Ping 192.0.2.10"]:
            self.assertTrue(any(fragment in line for line in traces), fragment)
        for line in [line for line in text.splitlines() if line.startswith("[DEBUG] ")]:
            json.loads(line[len("[DEBUG] "):])
        self.assertIn("[OUTPUT] <<< snmp (", text)
        self.assertIn("argv: snmpget -On -t 3 -r 0 -v 2c -c ****** 192.0.2.10:161 1.3.6.1.2.1.1.1.0", text)
        self.assertIn("[OUTPUT] <<< ping (", text)
        self.assertIn("| 3 packets transmitted, 3 received, 0% packet loss", text)
        self.assertIn(".1.3.6.1.4.1.1588.2.1.1.1.1.22.1.3.67 = INTEGER: 4", text)
        summary = [line for line in text.splitlines() if line.startswith("[SUMMARY]")]
        self.assertTrue(any("metrics=" in line and "missing=" in line for line in summary), summary)
        self.assertTrue(any("未输出" in line and "m_port_link_failures" in line for line in summary), summary)
        self.assertNotIn(COMMUNITY, text)
        head, _, tail = text.partition("METRICS:\n")
        records = json.loads(tail)
        self.assertEqual(self.by_dims(records, ip="192.0.2.10")["m_snmp_available"], 1.0)
        self.assertEqual(head.count("COLLECT_ERROR:"), 1)

    def test_debug_output_diagnoses_snmp_unreachable(self):
        result = self.run_script(logLevel="DEBUG", extra={"FC_SHIM_SNMP_DOWN": "1"})
        text = result.stdout.decode("utf-8")
        self.assertTrue(text.startswith("COLLECT_ERROR:\n[VERDICT] 采集失败：设备 192.0.2.10:161 的 SNMP 前置检查没通过"), text[:200])
        lines = text.splitlines()
        self.assertIn("[DIAGNOSIS] 1. [ERROR] SNMP_UNREACHABLE", lines)
        self.assertTrue(any(line.startswith("[DIAGNOSIS]    症状: SNMP 前置检查失败：") for line in lines), lines)
        self.assertTrue(any(line.startswith("[DIAGNOSIS]    原因: ") and "没有响应" in line for line in lines))
        self.assertTrue(any(line.startswith("[DIAGNOSIS]    处理: ") and "snmpget -v 2c -c <团体名> udp:192.0.2.10:161 1.3.6.1.2.1.1.1.0" in line for line in lines))
        self.assertIn("| Timeout: No Response from 192.0.2.10:161", lines)
        records = json.loads(text.partition("METRICS:\n")[2])
        self.assertEqual(records[0]["vals"], {"m_snmp_available": 0.0})
        self.assertEqual(records[1]["vals"]["ping_available"], 1.0)

    def test_ping_unreachable_and_missing_ping_command(self):
        result = self.run_script(extra={"FC_SHIM_PING": "down"})
        records = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual([record["vals"] for record in records if "ping_available" in record["vals"]], [{"ping_available": 0.0}])
        result = self.run_script(shims="snmp-only", sampleInterval="0")
        records = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual([record["vals"] for record in records if "ping_available" in record["vals"]], [])
        port = self.by_dims(records, if_name="FC_port_0/4")
        # sampleInterval=0：不做二次采样，速率类指标不输出，累计值照常输出
        self.assertNotIn("m_if_in_utilization", port)
        self.assertIn("m_if_in_bytes", port)
        debug = self.run_script(shims="snmp-only", logLevel="DEBUG", sampleInterval="0")
        lines = debug.stdout.decode("utf-8").splitlines()
        self.assertIn("[DIAGNOSIS] 1. [WARN] PING_COMMAND_MISSING", lines)
        self.assertTrue(any(line.startswith("[DIAGNOSIS]    症状: 执行节点的 PATH 里找不到 ping 命令") for line in lines))
        self.assertTrue(any(line.startswith("[DIAGNOSIS]    原因: ") for line in lines))
        self.assertTrue(any(line.startswith("[DIAGNOSIS]    处理: ") and "which ping" in line for line in lines))
        self.assertTrue(any("接口速率类：sampleInterval=0" in line for line in lines if line.startswith("[SUMMARY]")))
        self.assertTrue(any(line.startswith("[VERDICT] Ping 未执行（执行节点 PATH 中没有 ping 命令）") for line in lines))

    def test_replay_with_real_python2(self):
        interpreter = os.environ.get("KIT_TEST_PYTHON")
        if not interpreter:
            self.skipTest("未设置 KIT_TEST_PYTHON，跳过真实 Python 2.7 回放")
        py3 = self.run_script()
        py2 = self.run_script(interpreter=interpreter)
        self.assertEqual((py2.returncode, py2.stderr), (0, b""), py2.stderr)
        expected = json.loads(py3.stdout.decode("utf-8"))
        actual = json.loads(py2.stdout.decode("utf-8"))
        self.assertEqual([(record["dims"], sorted(record["vals"])) for record in actual],
                         [(record["dims"], sorted(record["vals"])) for record in expected])
        for key in ["m_sys_uptime", "m_sensor_temperature", "m_sensor_fan_speed", "m_sensor_status", "m_if_speed",
                    "m_if_oper_status", "m_if_oper_state", "m_port_oper_status", "m_port_oper_state", "ping_available",
                    "ping_packet_loss_pct", "ping_rtt_avg_ms", "m_snmp_available",
                    "m_port_crc_errors", "m_sfp_rx_power", "m_sensor_value", "m_port_speed"]:
            self.assertEqual(self.value_at(actual, key), self.value_at(expected, key), key)
        # 速率类指标取决于两次采样的实际间隔，只断言量级一致
        py2_util = self.by_dims(actual, if_name="FC_port_0/4")["m_if_in_utilization"]
        py3_util = self.by_dims(expected, if_name="FC_port_0/4")["m_if_in_utilization"]
        self.assertTrue(0.5 * py3_util < py2_util < 1.5 * py3_util, (py2_util, py3_util))
        debug = self.run_script(interpreter=interpreter, logLevel="DEBUG")
        text = debug.stdout.decode("utf-8")
        self.assertEqual((debug.returncode, debug.stderr), (0, b""), debug.stderr)
        self.assertTrue(text.startswith("COLLECT_ERROR:\n[VERDICT] 采集成功：设备 192.0.2.10:161（品牌 Brocade）"), text[:300])
        for marker in ["[TRACE]", "[DIAGNOSIS]", "[OUTPUT] <<<", "--- stdout ---", "[SUMMARY]", "METRICS:"]:
            self.assertIn(marker, text)
        self.assertIn("| 3 packets transmitted, 3 received, 0% packet loss", text)
        self.assertNotIn(COMMUNITY, text)
        json.loads(text.partition("METRICS:\n")[2])
        for flag in ["--help", "-h", "--version"]:
            helped = subprocess.run([interpreter, str(SOURCE), flag], capture_output=True, env={}, timeout=60)
            self.assertEqual(helped.returncode, 0, helped.stderr)
            self.assertTrue(helped.stdout)

    @staticmethod
    def value_at(records, key):
        """第一条含该指标的记录 → (维度, 值)。"""
        for record in records:
            if key in record["vals"]:
                return record["dims"], record["vals"][key]
        return None, None

    # ---------------------------------------------------------------- 定义与告警
    def test_metric_definitions_match_script_and_zabbix_oids(self):
        origins = json.loads((KIT / "origin_metric.json").read_text(encoding="utf-8"))
        aliases = json.loads((KIT / "alias_metric.json").read_text(encoding="utf-8"))
        sets = json.loads((KIT / "metric_set.json").read_text(encoding="utf-8"))
        self.assertEqual((len(origins), len(aliases), len(sets)), (55, 55, 8))
        self.assertEqual(set(item["key"] for item in origins), set(self.module["EXPECTED_METRICS"]))
        self.assertEqual(set(item["name"] for item in aliases), set(item["key"] for item in origins))
        # 1.0.21 两项实际状态、1.0.24 两项 SFP 光功率状态是文本（dataType=string），其余都是数值；文本指标没有告警条件
        self.assertEqual(set(item["key"] for item in origins if item["dataType"] == "string"), set(self.module["STRING_METRICS"]))
        self.assertEqual(set(item["name"] for item in aliases if item["dataType"] == "string"), set(self.module["STRING_METRICS"]))
        self.assertEqual(set(self.module["STRING_METRICS"]),
                         {"m_port_oper_state", "m_if_oper_state", "m_sfp_rxpower_state", "m_sfp_txpower_state"})
        self.assertIn({"name": "可达性指标"}, sets)
        self.assertIn({"name": "接口指标(IF-MIB)"}, sets)
        declared = dict((item["key"], set(tag["name"] for tag in item["tagDefine"])) for item in origins)
        origins_by_key = dict((item["key"], item) for item in origins)
        self.assertEqual(declared["ping_available"], {"ip"})
        self.assertEqual(declared["m_sensor_temperature"], {"ip", "sensor_name"})
        self.assertEqual(declared["m_if_in_utilization"], {"ip", "if_name"})
        static = set(self.module["IF_STATIC_OID"].values()) | set(self.module["IF_COUNTER_OID"].values())
        self.assertEqual(static, {"1.3.6.1.2.1.31.1.1.1.1", "1.3.6.1.2.1.2.2.1.3", "1.3.6.1.2.1.2.2.1.7",
                                  "1.3.6.1.2.1.2.2.1.8", "1.3.6.1.2.1.31.1.1.1.15", "1.3.6.1.2.1.31.1.1.1.6",
                                  "1.3.6.1.2.1.31.1.1.1.10", "1.3.6.1.2.1.2.2.1.14", "1.3.6.1.2.1.2.2.1.20",
                                  "1.3.6.1.2.1.2.2.1.13", "1.3.6.1.2.1.2.2.1.19"})
        # 同名别名同定义：三个 Ping 别名的显示名与 Hub「主机Ping监控」同名别名完全一致，单位、维度按编排方确认的口径
        host_ping = dict((item["name"], item) for item in json.loads((DEVELOPMENT / "monitor-kits/ping-monitoring/alias_metric.json").read_text(encoding="utf-8")))
        alias_by_name = dict((item["name"], item) for item in aliases)
        for name, display, unit in (("ping_available", "Ping可达", ""), ("ping_packet_loss_pct", "Ping丢包率", "percent"),
                                    ("ping_rtt_avg_ms", "平均往返时延", "ms")):
            self.assertEqual((alias_by_name[name]["displayName"], alias_by_name[name]["unit"],
                              [(d["dimName"], d["originDimName"]) for d in alias_by_name[name]["dims"]]),
                             (display, unit, [("ip", "ip")]), name)
            self.assertEqual(alias_by_name[name]["displayName"], host_ping[name]["displayName"], name)
            self.assertEqual((declared[name], origins_by_key[name]["labels"], origins_by_key[name]["unit"]),
                             ({"ip"}, ["ip"], unit), name)
        self.assertEqual(alias_by_name["ping_rtt_avg_ms"]["displayName"], "平均往返时延")
        counter_keys = set(item["key"] for item in origins if item["metricType"] == "counter")
        self.assertTrue({"m_if_in_bytes", "m_if_out_bytes", "m_if_in_errors", "m_if_out_errors"} <= counter_keys)

    # ---------------------------------------------------------------- 告警条件积木（与存量成品包里的规则对账）
    def load_rule(self):
        """退役的包内告警规则 JSON（迁移前的条件）。2026-12-31 起套件包不再带 alertRule，原件存为测试夹具。"""
        return json.loads((DEVELOPMENT / "tests/monitor-kits/fixtures/retired_alert_rules/光纤交换机监控.json").read_text(encoding="utf-8"))

    @staticmethod
    def or_rows(multi):
        """套件导入器格式的「或」条件 → 可比形态：(指标, 比较器, 各档(级别, 阈值), 窗口, 命中, 恢复, diff 参数)。"""
        return [(c["metricName"], c["type"], tuple((x["level"], x["threshold"]) for x in c["comparators"]), c["detectWindow"],
                 c["alertCount"], c["recoverCount"], tuple(sorted((p["key"], p["value"]) for p in (c["comparators"][0].get("params") or []))))
                for c in multi]

    @staticmethod
    def piece_or_rows(piece):
        return [(c["metric"], c["comparator"], tuple((t["level"], t["value"]) for t in c["thresholds"]), c.get("window"),
                 c.get("count"), c.get("recover"), tuple(sorted((c.get("params") or {}).items()))) for c in piece["conditions"]]

    def build_module(self):
        sys.path.insert(0, str(DEVELOPMENT / "scripts"))
        try:
            import build_fc_switch_monitor_kit as build
            import alert_pieces
        finally:
            sys.path.pop(0)
        return build, alert_pieces

    def read_pieces(self):
        _build, alert_pieces = self.build_module()
        return alert_pieces.read_pieces(str(DEVELOPMENT.parent / "hub/alert-policy/conditions/告警条件_光纤交换机监控.txt"))

    def test_regular_alert_rule_keeps_existing_replaces_sensor_and_appends_zabbix_thresholds(self):
        """常规阈值这组条件（关系「或」）：已有条件原样保留、传感器状态替换、Zabbix 新增追加；不含两条运行状态条件。
        条件只在构建脚本里定义一次（EXISTING_CONDITIONS 常量 + replacement_conditions() + new_conditions()），
        写进积木「光纤交换机监控-常规阈值」；与存量成品包里的规则逐条相同。

        1.0.23 起一条规则三组条件策略：常规阈值（或）在前，端口状态、接口状态（且）在后。
        """
        build, _alert_pieces = self.build_module()
        rule = self.load_rule()
        self.assertEqual([item["conditionsOperator"] for item in rule["alertConditionStrategy"]], ["or", "and", "and"])
        conditions = build.alert_conditions()
        strategy = rule["alertConditionStrategy"][0]
        self.assertEqual(strategy["conditionsOperator"], "or")
        # 已有条件原样保留，位置不变：CPU、内存、设备运行状态，以及后面的 SFP 两条（常量 = 底版里留下的那 5 条）
        self.assertEqual(len(build.EXISTING_CONDITIONS), 5)
        self.assertEqual(conditions[:3], list(build.EXISTING_CONDITIONS)[:3])
        self.assertEqual(conditions[5:7], list(build.EXISTING_CONDITIONS)[3:])
        self.assertNotEqual(conditions[3], conditions[4])
        for metric in ("m_port_oper_status", "m_if_oper_status"):
            self.assertFalse([c for c in conditions if c["metricName"] == metric], metric)
        # 传感器状态：原「≠2 严重」换成 Zabbix 口径「=2 严重」「≠4 提示」
        self.assertEqual((conditions[3]["metricName"], conditions[3]["type"], [(c["level"], c["threshold"]) for c in conditions[3]["comparators"]]),
                         ("m_sensor_status", "equal", [("critical", 2)]))
        self.assertEqual((conditions[4]["metricName"], conditions[4]["type"], [(c["level"], c["threshold"]) for c in conditions[4]["comparators"]]),
                         ("m_sensor_status", "unequal", [("warning", 4)]))
        for condition in conditions:
            # 与 1.0.17 同一格式：没有顶层 threshold，阈值只在 comparators 里
            self.assertEqual(sorted(condition), ["alertCount", "alertDims", "comparators", "detectWindow", "metricName", "mode", "recoverCount", "type"])
        new = conditions[7:]
        self.assertEqual(len(conditions), 19)
        expected = {
            "ping_available": ("equal", 0, [("critical", 0)], 3, 3, 0),
            "ping_packet_loss_pct": ("bigger_than", 20, [("warning", 20)], 3, 3, 1),
            "ping_rtt_avg_ms": ("bigger_than", 800, [("warning", 800)], 3, 3, 1),
            "m_snmp_available": ("equal", 0, [("warning", 0)], 3, 3, 1),
            "m_sys_uptime": ("smaller_than", 600, [("warning", 600)], 3, 3, 1),
            "m_if_in_utilization": ("bigger_than", 90, [("warning", 90)], 3, 3, 1),
            "m_if_out_utilization": ("bigger_than", 90, [("warning", 90)], 3, 3, 1),
            "m_if_in_errors_rate": ("bigger_than", 2, [("warning", 2)], 3, 3, 1),
            "m_if_out_errors_rate": ("bigger_than", 2, [("warning", 2)], 3, 3, 1),
        }
        temperature = [condition for condition in new if condition["metricName"] == "m_sensor_temperature"]
        self.assertEqual([(condition["type"], [(c["level"], c["threshold"]) for c in condition["comparators"]]) for condition in temperature],
                         [("bigger_than", [("warning", 65), ("critical", 75)]), ("smaller_than", [("warning", 5)])])
        # 接口速率为「值变化即报」（Zabbix：ifHighSpeed 下降）；接口运行状态走「且」条件组
        changed = [condition for condition in new if condition["metricName"] == "m_if_speed"][0]
        self.assertEqual((changed["type"], changed["alertCount"], changed["detectWindow"], changed["recoverCount"], changed["alertDims"],
                          [(c["level"], c["params"], c["threshold"], c["displayThreshold"], c["displayUnit"], c["tolerance"])
                           for c in changed["comparators"]]),
                         ("diff", 1, 1, 0, [],
                          [("warning", [{"key": "offset", "value": 0}, {"key": "window", "value": 8}],
                            [None, None], [None, None], "", 0)]))
        self.assertNotIn("threshold", changed)
        self.assertEqual([condition["metricName"] for condition in new],
                         ["ping_available", "ping_packet_loss_pct", "ping_rtt_avg_ms", "m_snmp_available", "m_sys_uptime",
                          "m_sensor_temperature", "m_sensor_temperature", "m_if_in_utilization",
                          "m_if_out_utilization", "m_if_in_errors_rate", "m_if_out_errors_rate", "m_if_speed"])
        for metric, (ctype, threshold, levels, alert_count, window, recover) in expected.items():
            condition = [item for item in new if item["metricName"] == metric][0]
            self.assertEqual((condition["type"], [(c["level"], c["threshold"]) for c in condition["comparators"]],
                              condition["alertCount"], condition["detectWindow"], condition["recoverCount"]),
                             (ctype, levels, alert_count, window, recover), metric)
            self.assertTrue(all(c["type"] == ctype for c in condition["comparators"]), metric)
        origins = set(item["key"] for item in json.loads((KIT / "origin_metric.json").read_text(encoding="utf-8")))
        for condition in conditions:
            self.assertIn(condition["metricName"], origins)
        # 新增与替换的条件只用平台已验证的 warning/critical
        self.assertTrue(set(comparator["level"] for condition in conditions[3:] for comparator in condition["comparators"]) <= {"warning", "critical"})
        # Ping 可达性与 Hub「主机Ping监控」已验证契约同构（主机Ping监控的包内规则 JSON 还在时才比；它随 alertRule 退役后由别的套件负责）
        if PING_RULE.exists():
            ping_available = json.loads(PING_RULE.read_text(encoding="utf-8"))["alertConditionStrategy"][0]["multiConditions"][0]
            self.assertEqual(new[0], ping_available)
        # 对账：脚本生成的条件 = 存量成品包规则 JSON 第一组策略的 19 条；积木「光纤交换机监控-常规阈值」读回来也逐条相同
        self.assertEqual(conditions, strategy["multiConditions"])
        pieces = self.read_pieces()
        # 积木写出前按最佳实践整形，文件里已经没有「常规阈值」这一段：对账用构建脚本的条件定义
        regular = build.condition_pieces()[0]
        self.assertEqual(self.piece_or_rows(regular), self.or_rows(strategy["multiConditions"]))
        self.assertEqual((regular["operator"], regular["interval"], regular.get("effective_time"), regular["object_id"]),
                         ("or", strategy["alertInterval"], "all", "FIBERCHANNEL_SWITCH@ONEMODEL"))

    def test_status_strategies_are_and_of_change_and_not_normal(self):
        """1.0.23：端口状态、接口状态各一组「且」条件——状态码指标发生变化（突增突降）且 实际状态指标（文本）不等于正常值。

        两个条件落在两个指标上：平台「且」条件组对同一个指标只保留一个条件（2026-12-16 用户实证）。
        积木「光纤交换机监控-FC端口状态」「光纤交换机监控-接口状态」与存量成品包规则 JSON 的两组「且」策略逐条相同。
        """
        build, _alert_pieces = self.build_module()
        rule = self.load_rule()
        regular = rule["alertConditionStrategy"][0]
        alias = dict((row["name"], row) for row in json.loads((KIT / "alias_metric.json").read_text(encoding="utf-8")))
        # (状态码指标, 实际状态指标, 正常值, 级别, 积木名称)
        expected = [("m_port_oper_status", "m_port_oper_state", "online", "critical", u"光纤交换机监控-FC端口状态"),
                    ("m_if_oper_status", "m_if_oper_state", "up", "warning", u"光纤交换机监控-接口状态")]
        pieces = self.read_pieces()
        by_name = dict((piece["name"], piece) for piece, _warnings in pieces)
        for (item, strategy), (code, state, normal, level, name) in zip(build.status_strategies(), expected):
            self.assertEqual(item[:4], (code, state, normal, (level,)))
            self.assertEqual(item[4], name)
            self.assertEqual((strategy["name"], strategy["conditionsOperator"], strategy["conditionType"], strategy["objectId"]),
                             (name, "and", "metricThreshold", "FIBERCHANNEL_SWITCH@ONEMODEL"))
            self.assertEqual((strategy["alertCount"], strategy["detectWindow"], strategy["recoverCount"]), (1, 1, 0))
            self.assertEqual(strategy["upgradeCondition"], {"enable": False})
            self.assertEqual((strategy["effectiveTime"], strategy["alertInterval"]), (regular["effectiveTime"], regular["alertInterval"]))
            # 主指标是两个：状态码 + 实际状态，只列指标不带比较器；显示名、维度取自别名指标定义
            main = strategy["multiConditions"]
            self.assertEqual([row["metricName"] for row in main], [code, state])
            for row in main:
                self.assertNotIn("comparators", row)
                self.assertEqual((row["metricDisplayName"], row["dims"], row["alertDims"], row["mode"]),
                                 (alias[row["metricName"]]["displayName"], alias[row["metricName"]]["dims"], [], "static"))
            self.assertEqual(alias[state]["dataType"], "string")
            self.assertEqual(alias[code]["dataType"], "double")
            # AND 条件：状态码指标突增突降，实际状态指标不等于正常值；同一组里指标不重复
            self.assertEqual([group["level"] for group in strategy["andConditions"]], [level])
            metrics = strategy["andConditions"][0]["metrics"]
            self.assertEqual([(one["name"], one["comparator"], one["threshold"]) for one in metrics],
                             [(code, "diff", [None, None]), (state, "unequal", normal)])
            self.assertEqual(len(set(one["name"] for one in metrics)), 2)
            self.assertFalse([one for one in metrics if one["name"] == code and one["comparator"] == "unequal"])   # 状态码指标上不再有「不等于 1」
            # 积木侧：策略级 1 点命中 1 点触发、不自动恢复；条件 = (指标, 比较器, (等级, 阈值))
            piece = by_name[name]
            self.assertEqual((piece["operator"], piece["window"], piece["count"], piece["recover"]), ("and", 1, 1, 0))
            self.assertEqual([(c["metric"], c["comparator"], [(t["level"], t["value"]) for t in c["thresholds"]]) for c in piece["conditions"]],
                             [(code, "diff", [(level, [None, None])]), (state, "unequal", [(level, normal)])])
            self.assertEqual((piece["object_id"], piece["kit"], piece["kit_version"], piece["source"]),
                             ("FIBERCHANNEL_SWITCH@ONEMODEL", "光纤交换机监控", PLUGIN_VERSION, "build_fc_switch_monitor_kit.py"))
        # 开发目录不再有 alertRule（新流程的套件包不带告警规则），也没有告警模板底版
        self.assertFalse((KIT / "alertRule").exists())
        self.assertFalse((KIT / "build-support").exists())
        self.assertFalse(list(KIT.rglob("*.xlsx")))
        # 对账：存量成品包规则 JSON 的两组「且」策略
        for old, (code, state, normal, level, name) in zip(rule["alertConditionStrategy"][1:], expected):
            old_rows = sorted((g["level"], m["name"], m["comparator"], m["threshold"]) for g in old["andConditions"] for m in g["metrics"])
            piece_rows = sorted((t["level"], c["metric"], c["comparator"], t["value"])
                                for c in by_name[name]["conditions"] for t in c["thresholds"])
            self.assertEqual(piece_rows, old_rows)
            self.assertEqual((old["detectWindow"], old["alertCount"], old["recoverCount"]), (1, 1, 0))
            self.assertEqual([m["metricName"] for m in old["multiConditions"]], [c["metric"] for c in by_name[name]["conditions"]])

    def test_piece_file_is_generated_by_build_script(self):
        """hub 里的积木文件 = 构建脚本在临时目录重新生成的那份（七段：五段「或」+ 两段「且」；文件头七行说明；能解析、无提醒）；重复生成不写盘。"""
        build, alert_pieces = self.build_module()
        path = DEVELOPMENT.parent / "hub/alert-policy/conditions/告警条件_光纤交换机监控.txt"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.splitlines()[:2], [
            "# 告警策略积木：光纤交换机监控（FIBERCHANNEL_SWITCH@ONEMODEL）",
            "# 来源：套件「光纤交换机监控」%s；由 development/scripts/build_fc_switch_monitor_kit.py 生成，不要手改——改条件请改构建脚本后重新构建。" % PLUGIN_VERSION])
        self.assertTrue(text.splitlines()[2].startswith("# 本文件 7 段：光纤交换机监控-可用性（"), text.splitlines()[2])
        self.assertEqual(text.splitlines()[4:7], [
            "# 导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。",
            "# 组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。",
            "# 字段与写法：formats/alert-kit/alert-policy-pieces.yaml"])
        self.assertEqual(text.count("\n---\n"), 6)                                 # 七段
        pieces = self.read_pieces()
        self.assertEqual([piece["name"] for piece, _warnings in pieces],
                         ["光纤交换机监控-可用性", "光纤交换机监控-资源使用率", "光纤交换机监控-性能与容量", "光纤交换机监控-硬件状态",
                          "光纤交换机监控-变更", "光纤交换机监控-FC端口状态", "光纤交换机监控-接口状态"])
        self.assertEqual([len(piece["conditions"]) for piece, _warnings in pieces], [4, 4, 5, 5, 1, 2, 2])
        self.assertEqual([warnings for _piece, warnings in pieces], [[]] * 7)
        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch.object(alert_pieces, "PIECES_ROOT", temporary):
                written, changed = build.write_alert_pieces()
                self.assertTrue(changed)
                self.assertEqual(Path(written).read_text(encoding="utf-8"), text)
                self.assertEqual(build.write_alert_pieces(), (written, False))
        self.assertEqual([piece["name"] for piece in build.condition_pieces()],
                         [u"光纤交换机监控-常规阈值", u"光纤交换机监控-FC端口状态", u"光纤交换机监控-接口状态"])

    def test_package_new_params_declared_and_source_is_py2_safe(self):
        plugin = yaml.safe_load((KIT / "plugin.yaml").read_text(encoding="utf-8"))
        self.assertEqual(plugin["version"], PLUGIN_VERSION)
        params = dict((item["name"], item) for item in plugin["paramDefine"])
        for name, default in [("pingCount", "3"), ("pingTimeout", "2"), ("sampleInterval", "10")]:
            self.assertIn(name, plugin["params"])
            self.assertEqual((params[name]["defaultValue"], params[name]["valueType"], params[name]["display"]),
                             (default, "int", True))
            self.assertFalse(params[name]["isFromSecret"] or params[name]["isEncrypt"])
        self.assertEqual((KIT / "src/光纤交换机监控.py").read_bytes(), (KIT / "src/光纤交换机监控.orig").read_bytes())
        checked = subprocess.run([sys.executable, str(PY2CHECK), str(SOURCE)], capture_output=True, text=True, timeout=120)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

