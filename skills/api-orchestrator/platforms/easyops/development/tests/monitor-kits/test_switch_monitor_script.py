# -*- coding: utf-8 -*-
"""交换机监控（Python 实现）0.1.6 回归（采集脚本）：品牌判断、各品牌的设备级指标、通用接口指标、
端口link状态码与实际状态两个指标、接收与发送光功率状态两个指标、速率二次采样、批量遍历（snmpbulkwalk）
与自动回退、超时重传统计、光功率无效读数、H3C 光功率新旧 OID 二选一、SNMP 不可达、DEBUG 诊断协议、顶层错误输出。

全部离线：snmpget / snmpwalk / snmpbulkwalk 是 fixtures/router 下的回放桩（设备样例格式相同），不连接任何设备；
样例应答按 metricbeat 型「通用交换机监控」采集模板里的 OID 构造；另有两份真机样例在 fixtures/switch/
（华为 CloudEngine S5755-H、H3C S10506，见文末的真机用例）。

运行（任意目录）:
  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \\
      -s skills/api-orchestrator/platforms/easyops/development/tests/monitor-kits -p 'test_switch_monitor_*.py'
  可选：KIT_TEST_PYTHON=/path/to/pypy（真实 Python 2.7）把采集脚本放到 py2 下跑同一套回放；
  未设置时 py2 回放用例跳过而不是失败。
"""
import ast
import importlib.util
import re
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]          # .../platforms/easyops/development
REPO_ROOT = BASE.parents[4]
KIT = BASE / "monitor-kits/switch-monitoring"
SOURCE = KIT / "src/交换机监控.orig"
SOURCE_KIT = BASE / "monitor-kits/generic-switch-monitoring"
FIXTURES = BASE / "tests/monitor-kits/fixtures/router"
PY2CHECK = BASE / "scripts/py2check.py"
PYTHON2 = os.environ.get("KIT_TEST_PYTHON") or ""
VERSION = "0.1.6"
DEVICE_IP = "192.0.2.10"
COMMUNITY = "S3cr3tC0mm"
UNSET = object()                      # run_script 的 brand 默认值：不传品牌参数

# ---- OID（与脚本、metricbeat 型套件的采集模板一致）----
IF_NAME, IF_SPEED, IF_ADMIN, IF_OPER = "1.3.6.1.2.1.31.1.1.1.1", "1.3.6.1.2.1.31.1.1.1.15", "1.3.6.1.2.1.2.2.1.7", "1.3.6.1.2.1.2.2.1.8"
HC_IN, HC_OUT = "1.3.6.1.2.1.31.1.1.1.6", "1.3.6.1.2.1.31.1.1.1.10"
IN32, OUT32 = "1.3.6.1.2.1.2.2.1.10", "1.3.6.1.2.1.2.2.1.16"
IN_ERR, OUT_ERR, IN_DSC, OUT_DSC = "1.3.6.1.2.1.2.2.1.14", "1.3.6.1.2.1.2.2.1.20", "1.3.6.1.2.1.2.2.1.13", "1.3.6.1.2.1.2.2.1.19"
DUPLEX = "1.3.6.1.2.1.10.7.2.1.19"
ENT_NAME, ENT_CLASS = "1.3.6.1.2.1.47.1.1.1.1.7", "1.3.6.1.2.1.47.1.1.1.1.5"
SYSOBJID, SYSUPTIME, STP = "1.3.6.1.2.1.1.2.0", "1.3.6.1.2.1.1.3.0", "1.3.6.1.2.1.17.2.4.0"
H3C_B = "1.3.6.1.4.1.25506.2.6.1.1.1.1"
H3C_FAN, H3C_PWR = "1.3.6.1.4.1.25506.8.35.9.1.1.1.2", "1.3.6.1.4.1.25506.8.35.9.1.2.1.2"
H3C_RX, H3C_TX = "1.3.6.1.4.1.25506.2.70.1.1.1.9", "1.3.6.1.4.1.25506.2.70.1.1.1.12"
H3C_RX_OLD, H3C_TX_OLD = "1.3.6.1.4.1.2011.10.2.70.1.1.1.9", "1.3.6.1.4.1.2011.10.2.70.1.1.1.12"
HW_B = "1.3.6.1.4.1.2011.5.25.31.1.1.1.1"
HW_FAN, HW_PWR, HW_PRESENT = "1.3.6.1.4.1.2011.5.25.31.1.1.10.1.7", "1.3.6.1.4.1.2011.5.25.31.1.1.18.1.6", "1.3.6.1.4.1.2011.5.25.31.1.1.18.1.5"
HW_RX, HW_TX = "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.8", "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.9"
VRP_B = "1.3.6.1.4.1.56813.5.25.31.1.1.1.1"
VRP_FAN, VRP_PWR = "1.3.6.1.4.1.56813.5.25.31.1.1.10.1.7", "1.3.6.1.4.1.56813.5.25.31.1.1.18.1.6"
CISCO_CPU, CISCO_CPU_NAME = "1.3.6.1.4.1.9.9.109.1.1.1.1.8", "1.3.6.1.4.1.9.9.109.1.1.1.1.2"
CISCO_MEM_USED, CISCO_MEM_FREE, CISCO_MEM_NAME = "1.3.6.1.4.1.9.9.48.1.1.1.5", "1.3.6.1.4.1.9.9.48.1.1.1.6", "1.3.6.1.4.1.9.9.48.1.1.1.2"
CISCO_TEMP_DESCR, CISCO_TEMP_VAL, CISCO_TEMP_STATUS = "1.3.6.1.4.1.9.9.13.1.3.1.2", "1.3.6.1.4.1.9.9.13.1.3.1.3", "1.3.6.1.4.1.9.9.13.1.3.1.6"
CISCO_FAN_DESCR, CISCO_FAN_STATUS = "1.3.6.1.4.1.9.9.13.1.4.1.2", "1.3.6.1.4.1.9.9.13.1.4.1.3"
CISCO_PWR_DESCR, CISCO_PWR_STATUS = "1.3.6.1.4.1.9.9.13.1.5.1.2", "1.3.6.1.4.1.9.9.13.1.5.1.3"
RUIJIE_PWR, RUIJIE_PWR_NAME = "1.3.6.1.4.1.4881.1.1.10.2.1.1.18.1.2", "1.3.6.1.4.1.4881.1.1.10.2.1.1.18.1.3"
RUIJIE_FAN, RUIJIE_FAN_NAME = "1.3.6.1.4.1.4881.1.1.10.2.1.1.21.1.2", "1.3.6.1.4.1.4881.1.1.10.2.1.1.21.1.3"
RUIJIE_TEMP, RUIJIE_TEMP_NAME, RUIJIE_TEMP_HIGH = "1.3.6.1.4.1.4881.1.1.10.2.1.1.44.1.5", "1.3.6.1.4.1.4881.1.1.10.2.1.1.44.1.4", "1.3.6.1.4.1.4881.1.1.10.2.1.1.44.1.6"
RUIJIE_MEM, RUIJIE_CPU = "1.3.6.1.4.1.4881.1.1.10.2.35.1.1.1.3", "1.3.6.1.4.1.4881.1.1.10.2.36.1.1.1.0"
DC_PWR, DC_FAN, DC_TEMP, DC_CPU, DC_MEM = ("1.3.6.1.4.1.6339.100.1.7.1.2", "1.3.6.1.4.1.6339.100.1.12.1.3", "1.3.6.1.4.1.6339.100.1.11.9",
                                           "1.3.6.1.4.1.6339.100.1.11.10", "1.3.6.1.4.1.6339.100.1.11.11")
GIGAMON_PWR, GIGAMON_CPU, GIGAMON_MEM = "1.3.6.1.4.1.26866.2.16", "1.3.6.1.4.1.26866.2.13", "1.3.6.1.4.1.26866.2.17"

# 每次调用的计数增量：间隔 1 秒时 1000M 口入方向约 50%、出方向约 25%
STEPS = {HC_IN: 62500000, HC_OUT: 31250000, IN_ERR: 4, OUT_ERR: 2, IN_DSC: 1, OUT_DSC: 1, IN32: 12500000, OUT32: 6250000}
P = "snmp.netware."
RX_STATE = "device_ifrxpower_state"                          # 接收光功率状态（文本，0.1.5 起）
TX_STATE = "device_iftxpower_state"                          # 发送光功率状态（文本，0.1.5 起）
D_IF, D_CPU_N, D_CPU_I = "snmp.netware.device_ifname", "snmp.netware.cpu_name", "snmp.netware.cpu_index"
RATE_KEYS = ("device_ifhcinoctets_per", "device_ifhcoutoctets_per", "device_ifinerrors_per", "device_ifouterrors_per",
             "device_ifindiscards_per", "device_ifoutdiscards_per", "device_if_in_utilization", "device_if_out_utilization")


def load_module(name, path):
    sys.dont_write_bytecode = True
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def module():
    return load_module("switch_monitor_under_test", SOURCE)


def col(oid, kind, values):
    """一列表：{索引: 原始值串}；kind 是 snmpwalk 输出里的类型（INTEGER / Gauge32 / Counter32 …）。"""
    return {oid: dict((key, "%s: %s" % (kind, value)) for key, value in values.items())}


def make_device(sysdescr, tables, scalars=None, sysobjid=".1.3.6.1.4.1.99999"):
    """设备样例：tables 合并；默认带 sysObjectID / sysUpTime / STP 三个标量（scalars 里置 None 表示去掉）。"""
    merged = {}
    for item in tables:
        merged.update(item)
    base_scalars = {SYSOBJID: "OID: %s" % sysobjid, SYSUPTIME: "Timeticks: (3905183420) 451 days, 23:43:54.20", STP: "Counter32: 12"}
    for key, value in (scalars or {}).items():
        if value is None:
            del base_scalars[key]
        else:
            base_scalars[key] = value
    return {"sysDescr": sysdescr, "tables": merged, "scalars": base_scalars,
            "counter_step": dict((oid, STEPS[oid]) for oid in (HC_IN, HC_OUT, IN_ERR, OUT_ERR, IN_DSC, OUT_DSC, IN32, OUT32) if oid in merged)}


def port_tables(hc=True, optical=()):
    """接口表：4 个接口——67 up（光模块读数是正常范围的收 -5.2、发 -4.8 dBm）、68 down（光模块读数是无光时的底数）、
    69 Vlan（up，只有静态列）、70 LoopBack（7）。"""
    tables = [
        col(IF_NAME, "STRING", {"67": '"GigabitEthernet1/0/1"', "68": '"GigabitEthernet1/0/2"', "69": '"Vlan-interface1"', "70": '"LoopBack0"'}),
        col(IF_SPEED, "Gauge32", {"67": 1000, "68": 1000, "69": 1000000, "70": 0}),
        col(IF_ADMIN, "INTEGER", {"67": 1, "68": 1, "69": 1, "70": 1}),
        col(IF_OPER, "INTEGER", {"67": 1, "68": 2, "69": 1, "70": 7}),
        col(IN_ERR, "Counter32", {"67": 10, "68": 20}), col(OUT_ERR, "Counter32", {"67": 15, "68": 25}),
        col(IN_DSC, "Counter32", {"67": 3, "68": 4}), col(OUT_DSC, "Counter32", {"67": 5, "68": 6}),
        col(DUPLEX, "INTEGER", {"67": 3, "68": 2}),
    ]
    if hc:
        tables += [col(HC_IN, "Counter64", {"67": 1000000, "68": 2000000}), col(HC_OUT, "Counter64", {"67": 3000000, "68": 4000000})]
    else:
        tables += [col(IN32, "Counter32", {"67": 100000, "68": 200000}), col(OUT32, "Counter32", {"67": 300000, "68": 400000})]
    for rx, tx in optical:
        tables += [col(rx, "Gauge32", {"67": -520, "68": -3695}), col(tx, "Gauge32", {"67": -480, "68": -3695})]
    return tables


def h3c_device(optical="primary", **kwargs):
    """H3C（Comware）：两块板卡 + 机箱 + 一块名称含 Card 的板卡。optical：primary / legacy / both / none。"""
    tables = [
        col(ENT_NAME, "STRING", {"10": '"Board 0"', "11": '"Board 1"', "2": '"H3C S6520X-30QC-HI"', "12": '"Card 0"', "67": '"GigabitEthernet1/0/1"'}),
        col(ENT_CLASS, "INTEGER", {"10": 9, "11": 9, "2": 3, "12": 9, "67": 10}),
        col(H3C_B + ".6", "INTEGER", {"10": 12, "11": 5, "12": 4}), col(H3C_B + ".8", "INTEGER", {"10": 45, "11": 38, "12": 30}),
        col(H3C_B + ".12", "INTEGER", {"10": 48, "11": 65535, "12": 40}),
        col(H3C_FAN, "INTEGER", {"1": 1, "2": 1}), col(H3C_PWR, "INTEGER", {"1": 1, "2": 3}),
    ]
    pairs = {"primary": [(H3C_RX, H3C_TX)], "legacy": [(H3C_RX_OLD, H3C_TX_OLD)],
             "both": [(H3C_RX, H3C_TX), (H3C_RX_OLD, H3C_TX_OLD)]}.get(optical, [])
    return make_device("H3C Comware Platform Software, Software Version 7.1.070, Release 6126P20",
                       tables + port_tables(optical=pairs, **kwargs), sysobjid=".1.3.6.1.4.1.25506.1.1")


H3C_SYSDESCR = "H3C Comware Platform Software, Software Version 7.1.070, Release 6126P20"


def huawei_tables():
    """华为（VRP v5）的设备级表：风扇/电源索引为「实体.序号」；板卡 0 的温度为 0（无传感器占位）。"""
    return [
        col(ENT_NAME, "STRING", {"10": '"MPU Board 0"', "11": '"LPU Board 1"', "2": '"S6720-30C-EI-24S"'}),
        col(ENT_CLASS, "INTEGER", {"10": 9, "11": 9, "2": 3}),
        col(HW_B + ".5", "INTEGER", {"10": 8, "11": 3}), col(HW_B + ".7", "INTEGER", {"10": 51, "11": 40}),
        col(HW_B + ".11", "INTEGER", {"10": 0, "11": 52}), col(HW_B + ".12", "INTEGER", {"10": 75, "11": 75}),
        col(HW_FAN, "INTEGER", {"10.0": 2, "10.1": 2}), col(HW_PWR, "INTEGER", {"10.0": 1, "10.1": 1}),
        col(HW_PRESENT, "INTEGER", {"10.0": 1, "10.1": 2}),
    ]


def huawei_device(**kwargs):
    return make_device("Huawei Versatile Routing Platform Software\r\nVRP (R) software, Version 5.170 (S6720 V200R011C10SPC600)",
                       huawei_tables() + port_tables(optical=[(HW_RX, HW_TX)], **kwargs), sysobjid=".1.3.6.1.4.1.2011.2.23.96")


def vrp_device(**kwargs):
    """华为 VRP v8（CloudEngine）：OID 在 56813 企业树下，sysDescr 的版本号是 8。"""
    tables = [
        col(ENT_NAME, "STRING", {"10": '"MPU Board 0"', "11": '"LPU Board 1"'}),
        col(ENT_CLASS, "INTEGER", {"10": 9, "11": 9}),
        col(VRP_B + ".5", "INTEGER", {"10": 12, "11": 6}), col(VRP_B + ".7", "INTEGER", {"10": 44, "11": 37}),
        col(VRP_B + ".11", "INTEGER", {"10": 46, "11": 65535}), col(VRP_B + ".12", "INTEGER", {"10": 78, "11": 78}),
        col(VRP_FAN, "INTEGER", {"10.1": 1, "10.2": 1}), col(VRP_PWR, "INTEGER", {"10.1": 1}),
    ]
    return make_device("Huawei Versatile Routing Platform Software, Software Version V800R021C00SPC600 (CE6865EI)",
                       tables + port_tables(**kwargs), sysobjid=".1.3.6.1.4.1.56813.5.25.31")


def cisco_device(**kwargs):
    tables = [
        col(CISCO_CPU, "Gauge32", {"1": 9}), col(CISCO_CPU_NAME, "STRING", {"1": '"CPU of Router"'}),
        col(CISCO_MEM_USED, "Gauge32", {"1": 400, "2": 0}), col(CISCO_MEM_FREE, "Gauge32", {"1": 600, "2": 0}),
        col(CISCO_MEM_NAME, "STRING", {"1": '"Processor memory"', "2": '"I/O memory"'}),
        col(CISCO_TEMP_STATUS, "INTEGER", {"1": 1, "2": 1}), col(CISCO_TEMP_VAL, "Gauge32", {"1": 38, "2": 65535}),
        col(CISCO_TEMP_DESCR, "STRING", {"1": '"Temp 1"', "2": '"Temp 2"'}),
        col(CISCO_FAN_STATUS, "INTEGER", {"1": 1, "3": 2}), col(CISCO_FAN_DESCR, "STRING", {"1": '"Fan 1"'}),
        col(CISCO_PWR_STATUS, "INTEGER", {"1": 1, "2": 3}), col(CISCO_PWR_DESCR, "STRING", {"1": '"Power Supply 1"', "2": '"Power Supply 2"'}),
    ]
    return make_device("Cisco IOS Software, C2960X Software (C2960X-UNIVERSALK9-M), Version 15.2(7)E, RELEASE SOFTWARE (fc4)",
                       tables + port_tables(**kwargs), sysobjid=".1.3.6.1.4.1.9.1.1208")


def ruijie_device(**kwargs):
    tables = [
        col(RUIJIE_PWR, "INTEGER", {"1": 1}), col(RUIJIE_PWR_NAME, "STRING", {"1": '"M6500-1-PWR"'}),
        col(RUIJIE_FAN, "INTEGER", {"1": 1, "2": 3}), col(RUIJIE_FAN_NAME, "STRING", {"1": '"M6500-1-FAN"'}),
        col(RUIJIE_TEMP, "Gauge32", {"1.0.1": 41, "1.0.2": 65535}), col(RUIJIE_TEMP_HIGH, "Gauge32", {"1.0.1": 70}),
        col(RUIJIE_TEMP_NAME, "STRING", {"1.0.1": '"Temp Sensor 1"', "1.0.2": '"Temp Sensor 2"'}),
        col(RUIJIE_MEM, "Gauge32", {"1": 30}),
    ]
    return make_device("Ruijie 10G Routing Switch(S5750E-24C) Software, Version 11.4(1)B1, Release(1212)",
                       tables + port_tables(**kwargs), scalars={RUIJIE_CPU: "Gauge32: 10"}, sysobjid=".1.3.6.1.4.1.4881.1.1.56")


def dc_device(**kwargs):
    tables = [col(DC_PWR, "INTEGER", {"1": 1, "2": 2}), col(DC_FAN, "INTEGER", {"1": 1}), col(DC_TEMP, "Gauge32", {"1": 33, "2": 65535}),
              col(DC_CPU, "Gauge32", {"1": 5}), col(DC_MEM, "Gauge32", {"1": 20})]
    return make_device("Digital China Networks Switch Software, Version 7.0.3.5(R0012)", tables + port_tables(**kwargs))


def gigamon_device(**kwargs):
    scalars = {GIGAMON_CPU + ".0": 'STRING: "cpu load: 3.25%"', GIGAMON_MEM + ".0": 'STRING: "memory load: 20.11%"',
               GIGAMON_PWR + ".0": 'STRING: "[ps1: 1] [ps2: 2] [ps3: OK]"'}
    return make_device("GigaVUE HC2, GigaVUE-OS 4.5", port_tables(**kwargs), scalars=scalars)


def generic_device(**kwargs):
    return make_device("FooBar Switch Operating System 1.0", port_tables(**kwargs))


def values(records):
    """{(指标key, 排序后的维度tuple): 值}。"""
    table = {}
    for row in records:
        for key, value in row["vals"].items():
            table[(key, tuple(sorted(row["dims"].items())))] = value
    return table


def dims_of(dims):
    """{维度名: 值} → values() 用的排序后维度 tuple。"""
    return tuple(sorted(dims.items()))


def at(table, key, **dims):
    """按维度取值：at(table, P + "cpu_utilization", **{"snmp.netware.cpu_name": "Board 0"})。"""
    return table[(key, dims_of(dims))]


def port(name):
    """某个接口的维度 tuple。"""
    return dims_of({D_IF: name})


UP, DOWN = port("GigabitEthernet1/0/1"), port("GigabitEthernet1/0/2")


def pick(table, key):
    """某个指标的全部取值，数值按大小排序（字符串按字典序）。"""
    return sorted((value for (metric, _dims), value in table.items() if metric == key),
                  key=lambda value: (0, value) if isinstance(value, (int, float)) else (1, value))


def series(table, key, dim):
    """某个「名称类」维度的取值与指标值，按名称排序：[(名称, 值)]。"""
    return sorted((dict(dims)[dim], value) for (metric, dims), value in table.items() if metric == key)


def strip_rates(records):
    """去掉速率类指标后的记录（这类指标的数值随采样间隔浮动，不能跨两次运行逐位比较）。"""
    return [{"dims": row["dims"], "vals": dict((key, value) for key, value in row["vals"].items() if key.replace(P, "") not in RATE_KEYS)}
            for row in records]


class SwitchRunMixin(object):
    """每个用例一个仓库内临时目录：回放桩（snmpget / snmpwalk / snmpbulkwalk）、设备样例、调用记录都落在这里。"""

    STUBS = ("snmpget", "snmpwalk", "snmpbulkwalk")

    def setUp(self):
        root = REPO_ROOT / "tmp"
        root.mkdir(exist_ok=True)
        self.tmp = tempfile.mkdtemp(prefix="switch-test-", dir=str(root))
        self.bin = Path(self.tmp) / "bin"
        self.bin.mkdir()
        self.install_stubs()
        os.symlink(sys.executable, str(self.bin / "python3"))       # 桩脚本的解释器；PATH 里不放系统命令，保证用的是桩

    def install_stubs(self):
        for target in self.STUBS:
            shutil.copyfile(str(FIXTURES / "snmpstub.py"), str(self.bin / target))
            os.chmod(str(self.bin / target), 0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, device, brand=UNSET, mode="ok", empty="", log_level="ERROR", interpreter=None, bulk=True, stub=None, **params):
        """跑一次采集，返回 (records, stdout 文本, 进程结果)。DEBUG 模式下 records 取 METRICS: 之后。

        bulk=False：执行节点上没有 snmpbulkwalk 命令（跑之前把桩删掉，跑完再装回来）。
        stub：传给回放桩的额外环境变量（ROUTER_STUB_BULK_FAIL 等），用来模拟设备对 GetBulk 的各种异常、慢命令。
        """
        if device is not None:
            Path(self.tmp, "device.json").write_text(json.dumps(device), encoding="utf-8")
        for stale in ("calls.jsonl", "state.json"):                      # 每次运行从第 0 次计数开始，保证两次运行可比
            if os.path.exists(str(Path(self.tmp) / stale)):
                os.remove(str(Path(self.tmp) / stale))
        if not bulk:
            os.remove(str(self.bin / "snmpbulkwalk"))
        env = {"PATH": str(self.bin), "HOME": self.tmp, "TMPDIR": self.tmp, "PYTHONDONTWRITEBYTECODE": "1",
               "ROUTER_STUB_DEVICE": str(Path(self.tmp) / "device.json"), "ROUTER_STUB_MODE": mode,
               "ROUTER_STUB_EMPTY": empty, "ROUTER_STUB_CALLS": str(Path(self.tmp) / "calls.jsonl"),
               "ROUTER_STUB_STATE": str(Path(self.tmp) / "state.json"),
               "EASYOPS_COLLECTOR_ip": DEVICE_IP, "EASYOPS_COLLECTOR_port": "161", "EASYOPS_COLLECTOR_version": "2c",
               "EASYOPS_COLLECTOR_community": COMMUNITY, "EASYOPS_COLLECTOR_logLevel": log_level,
               "EASYOPS_COLLECTOR_sampleInterval": "1", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
        for key, value in (stub or {}).items():
            env["ROUTER_STUB_" + key] = str(value)
        for key, value in params.items():
            env["EASYOPS_COLLECTOR_" + key] = str(value)
        if brand is UNSET:
            env.pop("EASYOPS_COLLECTOR_brand", None)
        else:
            env["EASYOPS_COLLECTOR_brand"] = brand
        try:
            result = subprocess.run([interpreter or PYTHON2 or sys.executable, str(SOURCE)], env=env, capture_output=True, timeout=240)
        finally:
            if not bulk:
                self.install_stubs()
        text = result.stdout.decode("utf-8")
        try:
            records = json.loads(text.split("\nMETRICS:\n", 1)[1]) if log_level == "DEBUG" else json.loads(text)
        except ValueError:
            records = None                      # 顶层致命错误（COLLECT_ERROR 文本）时没有指标 JSON，由用例检查文本
        return records, text, result

    def calls(self, command=None, oid=None):
        path = Path(self.tmp) / "calls.jsonl"
        if not path.exists():                                           # 一条命令都没发（参数错误）时桩没有留下调用记录
            return []
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
        return [row for row in rows if (command is None or row["cmd"] == command) and (oid is None or row["oid"] == oid)]

    def walks(self, oid=None):
        """遍历类命令（snmpwalk 与 snmpbulkwalk 都算），按调用顺序。"""
        return [row for row in self.calls(None, oid) if row["cmd"] in ("snmpwalk", "snmpbulkwalk")]


# ===========================================================================
# 纯函数与静态检查
# ===========================================================================
class SwitchMonitorUnitTest(unittest.TestCase):
    def setUp(self):
        self.m = module()

    def test_version(self):
        result = subprocess.run([PYTHON2 or sys.executable, str(SOURCE), "--version"], capture_output=True)
        self.assertEqual((result.returncode, result.stdout.decode().strip()), (0, VERSION))
        self.assertEqual(self.m.VERSION, VERSION)

    def test_help_does_not_collect(self):
        for flag in ("--help", "-h"):
            result = subprocess.run([PYTHON2 or sys.executable, str(SOURCE), flag], capture_output=True)
            text = result.stdout.decode("utf-8")
            self.assertEqual(result.returncode, 0, result.stderr)
            for needle in (u"品牌", u"logLevel", u"sampleInterval", u"stdout 协议", u"snmp_available", u"device_ifoperstate"):
                self.assertIn(needle, text, flag)
            self.assertTrue(text.startswith(u"通用交换机 SNMP 监控采集脚本"), flag)   # 只打印模块说明
            self.assertNotIn("Traceback", text)

    def test_orig_and_runtime_are_identical(self):
        self.assertEqual((KIT / "src/交换机监控.py").read_bytes(), (KIT / "src/交换机监控.orig").read_bytes())

    def test_python2_static_check(self):
        result = subprocess.run([sys.executable, str(PY2CHECK), str(SOURCE)], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_no_forbidden_tokens(self):
        text = SOURCE.read_text(encoding="utf-8")
        for token in ("ensure_ascii=False", "from __future__", "debugLogPath", ".debug.log", "logging.FileHandler", "print("):
            self.assertNotIn(token, text, token)

    def test_no_duplicate_top_level_definitions(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        names = [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))]
        self.assertEqual(len(names), len(set(names)), names)

    def test_brand_from_param(self):
        decide = self.m.brand_from_param
        for raw, expected in (("Cisco", "Cisco"), ("cisco systems", "Cisco"), (u"思科", "Cisco"),
                              ("H3C", "H3C"), (u"华三", "H3C"), ("H3C&Huawei", "H3C"), (u"UNIS（紫光恒越）", "H3C"),
                              ("Ruijie", "Ruijie"), (u"锐捷", "Ruijie"), ("RG-S5750", "Ruijie"),
                              ("Digital China", "Digital China"), (u"神州数码", "Digital China"), ("DCN", "Digital China"),
                              ("Gigamon", "Gigamon"), ("Huawei", self.m.HUAWEI_FAMILY), (u"华为", self.m.HUAWEI_FAMILY),
                              ("VRP", self.m.HUAWEI_FAMILY)):
            self.assertEqual(decide(raw), expected, raw)
        for raw in ("", "  ", None, "null", "<nil>", "<no value>", "$.brand", "-", "D-Link", u"其它"):
            self.assertEqual(decide(raw), None, raw)

    def test_brand_from_sysdescr(self):
        decide = self.m.brand_from_sysdescr
        cases = [
            ("Cisco IOS Software, C2960X Software", None, "Cisco"),
            ("Cisco IOS XR Software", None, "Cisco"),
            (H3C_SYSDESCR, None, "H3C"),
            ("UNIS (R) S6800... Comware Software", None, "H3C"),
            ("Huawei Versatile Routing Platform Software, Software Version 5.170 (S6720)", None, "Huawei"),
            ("Huawei Versatile Routing Platform Software, Software Version 8.180", None, "VRP"),
            ("Huawei Versatile Routing Platform Software, Software Version V800R021", None, "VRP"),
            ("Huawei Versatile Routing Platform Software, Software Version V200R005", None, "Huawei"),
            ("Huawei Something", ".1.3.6.1.4.1.56813.5.25.31", "VRP"),          # 版本号认不出，按企业树判断为 v8
            ("Ruijie 10G Routing Switch Software", None, "Ruijie"),
            ("Digital China Networks Switch Software", None, "Digital China"),
            ("GigaVUE HC2, GigaVUE-OS 4.5", None, "Gigamon"),
            ("FooBar Switch Operating System", None, None),
        ]
        for descr, sysobjid, expected in cases:
            self.assertEqual(decide(descr, sysobjid), expected, descr)

    def test_resolve_brand_device_wins_over_param(self):
        resolve = self.m.resolve_brand
        # 设备认得出：以设备为准；参数与设备是不同厂商时给出提示
        brand, basis, hint = resolve(u"华为", H3C_SYSDESCR, ".1.3.6.1.4.1.25506.1.1")
        self.assertEqual(brand, "H3C")
        self.assertIn(u"对不上", hint)
        self.assertIn(u"品牌参数 华为 与设备对不上", basis)
        brand, basis, hint = resolve("h3c", H3C_SYSDESCR, "")
        self.assertEqual((brand, hint), ("H3C", ""))
        self.assertIn(u"与设备描述一致", basis)
        self.assertEqual(resolve("", H3C_SYSDESCR, "")[0::2], ("H3C", ""))
        self.assertEqual(resolve("D-Link", H3C_SYSDESCR, "")[0::2], ("H3C", ""))
        # 华为家族内部按设备细分新旧，不算对不上
        self.assertEqual(resolve("Huawei", "Huawei ... Version 8.180", "")[0::2], ("VRP", ""))
        self.assertEqual(resolve("VRP", "Huawei ... Version 5.170", "")[0::2], ("Huawei", ""))
        # 设备认不出：用任务参数
        brand, basis, hint = resolve(u"锐捷", "FooBar Switch", "")
        self.assertEqual((brand, hint), ("Ruijie", ""))
        self.assertIn(u"认不出", basis)
        self.assertEqual(resolve("cisco", "FooBar Switch", "")[0], "Cisco")
        self.assertEqual(resolve(u"华为", "FooBar Switch", "")[0], "Huawei")
        # 都认不出：通用分支
        brand, basis, hint = resolve("", "FooBar Switch", "")
        self.assertEqual((brand, hint), ("Generic", ""))
        self.assertIn(u"判断不出", basis)
        self.assertEqual(resolve(None, "", "")[0], "Generic")

    def test_normalize_security_level(self):
        level = self.m.normalize_security_level
        self.assertEqual(level("authPriv", True, True), "authPriv")
        self.assertEqual(level("AUTHPRIV", True, True), "authPriv")
        self.assertEqual(level("authNoPriv", True, False), "authNoPriv")
        self.assertEqual(level("noAuthNoPriv", True, True), "noAuthNoPriv")
        self.assertEqual(level("3", False, False), "authPriv")
        self.assertEqual(level("2", False, False), "authNoPriv")
        self.assertEqual(level("1", False, False), "noAuthNoPriv")
        # 留空或取不到值（null/<nil>）：按填写的密钥推导
        self.assertEqual(level("", True, True), "authPriv")
        self.assertEqual(level(None, True, False), "authNoPriv")
        self.assertEqual(level("null", False, False), "noAuthNoPriv")
        self.assertEqual(level("<nil>", False, False), "noAuthNoPriv")

    def test_oper_state_text(self):
        state = self.m.oper_state_text
        self.assertEqual([state(code) for code in (1, 2, 3, 4, 5, 6, 7)],
                         [u"up", u"down", u"testing", u"unknown", u"dormant", u"notPresent", u"lowerLayerDown"])
        self.assertEqual((state(9), state(0)), (u"other(9)", u"other(0)"))
        for bad in (None, "", "x", float("nan"), float("inf"), 1.5):
            self.assertEqual(state(bad), None, bad)

    def test_rate_and_utilization_math(self):
        self.assertEqual(self.m.compute_rate(100, 160, 10.0), (6.0, u""))
        self.assertEqual(self.m.compute_rate(160, 100, 10.0)[0], None)              # 回绕：不输出
        self.assertEqual(self.m.compute_rate(100, 160, 0)[0], None)
        self.assertEqual(self.m.compute_rate(100, None, 10.0)[0], None)
        self.assertAlmostEqual(self.m.compute_utilization(125000000.0, 1000)[0], 100.0)     # 125 MB/s 占满 1000M
        self.assertAlmostEqual(self.m.compute_utilization(12500000.0, 1000)[0], 10.0)
        self.assertEqual(self.m.compute_utilization(1.0, 0)[0], None)
        self.assertEqual(self.m.compute_utilization(None, 1000)[0], None)

    def test_numeric_key_and_temperature(self):
        key = self.m.numeric_key
        self.assertEqual(sorted(["10.2", "9", "10.10", "abc"], key=key), ["9", "10.2", "10.10", "abc"])
        valid = self.m.is_temperature
        self.assertTrue(valid(48) and valid(-5) and valid(0) and valid(65534))
        self.assertFalse(valid(65535) or valid(70000) or valid(None))
        self.assertFalse(valid(0, True))              # H3C/华为/VRP：0 也是无传感器占位
        self.assertTrue(valid(-5, True) and valid(1, True))

    def test_mask_argv_hides_credentials(self):
        masked = self.m.mask_argv(["snmpget", "-v", "3", "-u", "user", "-l", "authPriv", "-a", "MD5", "-A", "authkey",
                                   "-x", "DES", "-X", "privkey", "-n", "context", "10.0.0.1:161", "1.3.6.1.2.1.1.1.0"])
        self.assertEqual((masked[10], masked[14], masked[16]), (u"***", u"***", u"***"))   # -A / -X / -n 的下一个参数
        self.assertEqual(masked[4], u"user")                                           # 用户名、协议不遮蔽
        for secret in ("authkey", "privkey", "context"):
            self.assertNotIn(secret, masked)
        self.assertEqual(self.m.mask_argv(["snmpwalk", "-v", "2c", "-c", COMMUNITY, "10.0.0.1:161"])[4], u"***")

    def test_expected_metrics_match_definitions(self):
        m = self.m
        defined = set(row["key"] for row in json.loads((KIT / "origin_metric.json").read_text(encoding="utf-8")))
        union = set()
        for brand_name in m.BRAND_LABEL:
            expected = m.expected_metrics(brand_name)
            self.assertEqual(len(expected), len(set(expected)), brand_name)
            self.assertTrue(set(expected) <= defined, (brand_name, sorted(set(expected) - defined)))
            union |= set(expected)
        self.assertEqual(union, defined)                       # 每个已定义指标都有某个品牌会输出
        self.assertEqual(m.DEVICE_METRICS[m.BRAND_GENERIC], ())
        self.assertEqual(m.STRING_METRICS, (m.K_IF_OPER_STATE, m.K_IF_RX_POWER_STATE, m.K_IF_TX_POWER_STATE))
        # 文本指标：实际状态所有品牌都输出；接收、发送光功率状态只有带光功率的那两个品牌（H3C、华为）才输出
        self.assertEqual(len(m.expected_metrics("H3C")), 33)
        self.assertEqual(len(m.expected_metrics("Huawei")), 33)
        self.assertEqual(len(m.expected_metrics("Cisco")), 30)                    # 光功率及其状态只有 H3C、华为输出

    def test_failed_snmp_commands_are_summarized(self):
        """有 SNMP 命令返回非 0 且没有数据：进入 [DIAGNOSIS] 提示到 DEBUG 的 [OUTPUT] 里看，不当作失败。"""
        m = module()

        class FakeClient(object):
            command_count = 5
            failures = [{"cmd": "snmpwalk", "oid": "1.3.6.1.4.1.9.9.13.1.5.1.3", "rc": 1, "err": "No Such Object"}]
            bulk, bulk_off_reason = False, u""

            def get_detail(self, oid):
                return ('STRING: "Cisco IOS Software"', 0, u"")

            def walk(self, oid):
                return {}

            def stats(self):
                return {"commands": 5, "rows": 0, "requests": 0, "spent": 0.0, "waits": 0, "wait_seconds": 0.0,
                        "slow_commands": 0, "bulk_commands": 0, "walk_commands": 0, "errors": 1, "timeout": m.SNMP_TIMEOUT,
                        "bulk": self.bulk, "bulk_off_reason": self.bulk_off_reason}

        m.collect_ports = lambda *args, **kwargs: []                  # 接口表为空
        log, state = m.DebugLog("DEBUG"), {"ip": DEVICE_IP, "sample_seconds": 0}
        records = m.run_collection(FakeClient(), log, state, 0)
        self.assertEqual((state["snmp_ok"], state["brand"]), (True, "Cisco"))
        self.assertEqual(records, [{"dims": {"ip": DEVICE_IP}, "vals": {m.K_SNMP_AVAILABLE: 1.0}}])
        diagnosis = dict((item["code"], item) for item in log.problems)
        # 接口一步被替换掉了：除了命令失败的汇总，还应输出却没有输出的指标也要登记成诊断（0.1.3 起）
        self.assertEqual(sorted(diagnosis), ["METRICS_MISSING", "SNMP_COMMAND_FAILED"])
        self.assertIn(u"1 条 SNMP 命令返回非 0", diagnosis["SNMP_COMMAND_FAILED"]["symptom"])
        self.assertEqual((diagnosis["METRICS_MISSING"]["level"], diagnosis["SNMP_COMMAND_FAILED"]["level"]), ("WARN", "WARN"))
        self.assertIn(u"项没有输出：", diagnosis["METRICS_MISSING"]["symptom"])
        self.assertTrue(any(line.startswith(u"[DIAGNOSIS] ") and u"[WARN] SNMP_COMMAND_FAILED" in line for line in log.diagnosis_lines()))
        self.assertTrue(any(line.startswith(u"[DIAGNOSIS] ") and u"[WARN] METRICS_MISSING" in line for line in log.diagnosis_lines()))

    def test_device_oids_match_the_metricbeat_template(self):
        """脚本用到的每个 OID 都在 metricbeat 型套件的采集模板里；与模板不同的只有下面列出的几处，都是有意的。"""
        m = self.m
        template = (SOURCE_KIT / "config.template.yaml").read_text(encoding="utf-8")
        listed = set(re.findall(r"1\.3\.6\.1(?:\.\d+)+", template))
        used = set(getattr(m, name) for name in dir(m) if name.startswith("OID_"))
        for col_spec in m.ENTITY_COLUMNS.values():
            used |= set(value for value in col_spec.values() if isinstance(value, str))
        for group in (m.CISCO, m.RUIJIE, m.DC, m.GIGAMON):
            used |= set(group.values())
        deliberate = set([
            m.OID_SYSDESCR, m.OID_SYSOBJID,                 # 品牌判断用，模板里没有
            m.OID_IF_IN32, m.OID_IF_OUT32,                  # 64 位字节计数表的 32 位回退，模板里没有
            m.CISCO["temp_name"], m.CISCO["fan_name"], m.CISCO["power_name"],   # Cisco 名称取 ENVMON 的描述列（模板按 entPhysicalName 查表）
        ])
        self.assertEqual(used - listed, deliberate)
        # 模板里 walk 了但两个套件都没有做成指标的：华为/VRP 运行时长、华为/VRP 风扇转速、Gigamon 的 26866.2.14
        self.assertEqual(listed - used, set([
            "1.3.6.1.4.1.56813.5.25.31.1.1.1.1.10", "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.10", "1.3.6.1.4.1.26866.2.14",
            "1.3.6.1.4.1.2011.5.25.31.1.1.10.1.8", "1.3.6.1.4.1.56813.5.25.31.1.1.10.1.8",
        ]))


# ===========================================================================
# 整脚本回放：各品牌
# ===========================================================================
class SwitchReplayTest(SwitchRunMixin, unittest.TestCase):
    def test_h3c_device_metrics(self):
        """H3C：CPU/内存/温度按板卡输出（机箱与名称含 Card 的实体不取）；65535 的温度不输出；风扇/电源名为 FAN:n / POWER:n。"""
        records, text, result = self.run_script(h3c_device())
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""))
        table = values(records)
        self.assertEqual(at(table, P + "cpu_utilization", **{D_CPU_N: "Board 0", D_CPU_I: "10"}), 12.0)
        self.assertEqual(pick(table, P + "cpu_utilization"), [5.0, 12.0])                  # 机箱、Card 0 不取
        self.assertEqual(pick(table, P + "memory_utilization"), [38.0, 45.0])
        self.assertEqual(pick(table, P + "temperature_val"), [48.0])                       # Board 1 的 65535 是无传感器占位
        self.assertEqual(at(table, P + "temperature_val", **{"snmp.netware.temperature_name": "Board 0", "snmp.netware.temperature_index": "10"}), 48.0)
        self.assertEqual(series(table, P + "fan_status", "snmp.netware.fan_name"), [("FAN:1", 1.0), ("FAN:2", 1.0)])
        self.assertEqual(series(table, P + "power_status", "snmp.netware.power_name"), [("POWER:1", 1.0), ("POWER:2", 3.0)])
        for absent in ("temperature_high_threshold", "temperature_status", "power_present", "memory_used", "device_ifrxpower_legacy"):
            self.assertNotIn(P + absent, [key for key, _dims in table], absent)
        self.assertEqual(table[(P + "uptime", ())], 39051834.2)                             # Timeticks × 0.01
        self.assertEqual(table[(P + "stp_topchanges", ())], 12.0)
        self.assertEqual(table[("snmp_available", dims_of({"ip": DEVICE_IP}))], 1.0)

    def test_entity_filters_follow_the_metricbeat_template(self):
        """CPU 使用率为 0 的实体不取（它的内存、温度也不取）；没有实体类别列时不按类别过滤，名称表缺行时用序号占位。"""
        device = h3c_device("none")
        device["tables"][H3C_B + ".6"]["11"] = "INTEGER: 0"              # Board 1 CPU 为 0 → 整个实体不取
        del device["tables"][ENT_CLASS]["10"]                            # Board 0 没有类别 → 不过滤
        del device["tables"][ENT_NAME]["10"]                             # Board 0 没有名称 → 用序号占位
        table = values(self.run_script(device)[0])
        self.assertEqual(pick(table, P + "cpu_utilization"), [12.0])
        self.assertEqual(pick(table, P + "memory_utilization"), [45.0])
        self.assertEqual(pick(table, P + "temperature_val"), [48.0])
        self.assertEqual(at(table, P + "cpu_utilization", **{D_CPU_N: "Entity 10", D_CPU_I: "10"}), 12.0)

    def test_port_status_code_and_state_are_two_metrics(self):
        """端口link状态（状态码）与端口link实际状态（文本）按端口同行输出；全部接口都采，不过滤逻辑口。"""
        records, text, result = self.run_script(h3c_device())
        self.assertEqual(result.returncode, 0)
        table = values(records)
        self.assertEqual((table[(P + "device_ifoperstatus", UP)], table[(P + "device_ifoperstate", UP)]), (1.0, u"up"))
        self.assertEqual((table[(P + "device_ifoperstatus", DOWN)], table[(P + "device_ifoperstate", DOWN)]), (2.0, u"down"))
        self.assertEqual(table[(P + "device_ifoperstate", port("LoopBack0"))], u"lowerLayerDown")
        self.assertEqual(sorted(dict(dims)[D_IF] for (key, dims) in table if key == P + "device_ifoperstatus"),
                         ["GigabitEthernet1/0/1", "GigabitEthernet1/0/2", "LoopBack0", "Vlan-interface1"])
        self.assertEqual(set(dims for (key, dims) in table if key == P + "device_ifoperstate"),
                         set(dims for (key, dims) in table if key == P + "device_ifoperstatus"))
        self.assertEqual(table[(P + "device_ifspeed", UP)], 1000.0)
        self.assertEqual(table[(P + "device_ifadminstatus", UP)], 1.0)
        # 除三个文本指标（实际状态、接收光功率状态、发送光功率状态）外全部是数值；文本原样输出
        self.assertTrue(all(isinstance(value, float) for (key, _dims), value in table.items()
                            if key not in (P + "device_ifoperstate", P + "device_ifrxpower_state", P + "device_iftxpower_state")))
        self.assertIsInstance(table[(P + "device_ifrxpower_state", UP)], str)
        self.assertIsInstance(table[(P + "device_iftxpower_state", UP)], str)
        self.assertIn('"up"', text)

    def test_duplex_and_optical_only_for_link_up_ports(self):
        """接口双工状态与光功率只对 link up 的端口输出；没起来的端口读到的是无光时的底数（-36.95 dBm）。"""
        table = values(self.run_script(h3c_device())[0])
        for key in ("device_ifduplexstatus", "device_ifrxpower", "device_iftxpower", "device_ifrxpower_state", "device_iftxpower_state"):
            self.assertNotIn((P + key, DOWN), table, key)
        self.assertEqual((table[(P + "device_ifrxpower_state", UP)], table[(P + "device_iftxpower_state", UP)]), (u"normal", u"normal"))   # 收 -5.2、发 -4.8 dBm 都在正常范围
        self.assertEqual(table[(P + "device_ifduplexstatus", UP)], 3.0)
        self.assertEqual((table[(P + "device_ifrxpower", UP)], table[(P + "device_iftxpower", UP)]), (-5.2, -4.8))   # × 0.01，两位小数
        # down 口的其余指标照常
        for key in ("device_ifhcinoctets", "device_ifinerrors", "device_ifspeed", "device_ifhcinoctets_per"):
            self.assertIn((P + key, DOWN), table, key)

    def test_h3c_legacy_optical(self):
        """H3C 旧版本 OID 的光功率单独成指标；两组 OID 都有数据时都输出。"""
        for variant, expected in (("legacy", {"device_ifrxpower_legacy", "device_iftxpower_legacy"}),
                                  ("both", {"device_ifrxpower", "device_iftxpower", "device_ifrxpower_legacy", "device_iftxpower_legacy"})):
            table = values(self.run_script(h3c_device(variant))[0])
            self.assertEqual(set(key.replace(P, "") for (key, _dims) in table if key.replace(P, "").startswith("device_if") and "power" in key) - {"device_ifrxpower_state", "device_iftxpower_state"},
                             expected, variant)
            self.assertEqual((table[(P + "device_ifrxpower_state", UP)], table[(P + "device_iftxpower_state", UP)]), (u"normal", u"normal"))
            self.assertEqual(table[(P + "device_ifrxpower_legacy", UP)], -5.2)
        self.assertFalse([key for (key, _dims) in values(self.run_script(h3c_device("none"))[0]) if "rxpower" in key or "txpower" in key])

    def test_port_rates_from_two_samples(self):
        """速率类指标由一次采集内的两次采样计算：两次 walk 之间计数按步长增长，速率 ≈ 步长 ÷ 实际间隔。"""
        records, _text, _result = self.run_script(h3c_device("none"))
        table = values(records)
        walks = self.walks(HC_IN)
        self.assertEqual(len(walks), 2)                                   # 计数列读两次
        self.assertTrue(0.9 <= walks[1]["t"] - walks[0]["t"] <= 6.0)
        rate = table[(P + "device_ifhcinoctets_per", UP)]
        self.assertTrue(STEPS[HC_IN] / 6.0 < rate <= STEPS[HC_IN] / 0.9, rate)
        self.assertAlmostEqual(table[(P + "device_if_in_utilization", UP)], rate * 8 / 1e9 * 100, places=6)
        for key in RATE_KEYS:
            self.assertIn((P + key, UP), table, key)
            self.assertIn((P + key, DOWN), table, key)
        self.assertEqual(table[(P + "device_ifhcinoctets", UP)], 1000000.0)          # 累计值取第一次采样
        # 没有计数列的接口（Vlan、LoopBack）没有速率类指标
        for key in RATE_KEYS:
            self.assertNotIn((P + key, port("Vlan-interface1")), table, key)

    def test_rates_not_output_when_sample_interval_zero(self):
        records, _text, _result = self.run_script(h3c_device("none"), sampleInterval="0")
        table = values(records)
        for key in RATE_KEYS:
            self.assertNotIn(P + key, [k for k, _d in table], key)
        self.assertEqual(table[(P + "device_ifhcinoctets", UP)], 1000000.0)
        self.assertEqual(len(self.walks(HC_IN)), 1)   # 只读一次

    def test_32bit_counter_fallback(self):
        """64 位字节计数表没有数据时回退用 32 位计数表，指标名不变。"""
        records, _text, _result = self.run_script(h3c_device("none", hc=False))
        table = values(records)
        self.assertEqual((table[(P + "device_ifhcinoctets", UP)], table[(P + "device_ifhcoutoctets", UP)]), (100000.0, 300000.0))
        self.assertTrue(0 < table[(P + "device_ifhcinoctets_per", UP)] <= STEPS[IN32] / 0.9)
        walked = [row["oid"] for row in self.walks()]
        self.assertIn(IN32, walked)
        self.assertIn(HC_IN, walked)                                      # 先试 64 位表，没有数据才读 32 位表

    def test_huawei_device_metrics(self):
        """华为（VRP v5）：风扇/电源索引「实体.序号」拆成 index / name 两维；有温度高阈值与电源在位状态；温度 0 是占位值。"""
        table = values(self.run_script(huawei_device())[0])
        self.assertEqual(pick(table, P + "cpu_utilization"), [3.0, 8.0])
        self.assertEqual(pick(table, P + "temperature_val"), [52.0])                     # Board 0 的 0 是无传感器占位
        self.assertEqual(series(table, P + "temperature_high_threshold", "snmp.netware.temperature_name"), [("LPU Board 1", 75.0)])
        self.assertEqual(series(table, P + "fan_status", "snmp.netware.fan_name"), [("FAN:0", 2.0), ("FAN:1", 2.0)])
        self.assertEqual(at(table, P + "fan_status", **{"snmp.netware.fan_index": "10", "snmp.netware.fan_name": "FAN:1"}), 2.0)
        self.assertEqual(series(table, P + "power_present", "snmp.netware.power_name"), [("POWER:0", 1.0), ("POWER:1", 2.0)])
        self.assertEqual((table[(P + "device_ifrxpower", UP)], table[(P + "device_iftxpower", UP)]), (-5.2, -4.8))
        for absent in ("device_ifrxpower_legacy", "memory_used", "temperature_status"):
            self.assertNotIn(P + absent, [key for key, _dims in table], absent)

    def test_vrp_device_metrics(self):
        """华为 VRP v8：按 sysDescr 的版本号 8 识别，走 56813 企业树的 OID。"""
        records, text, result = self.run_script(vrp_device(), log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        self.assertIn(u"[VERDICT] 采集成功：设备 %s（SNMP 可达，品牌 华为（VRP v8）" % DEVICE_IP, text)
        table = values(records)
        self.assertEqual(pick(table, P + "cpu_utilization"), [6.0, 12.0])
        self.assertEqual(pick(table, P + "temperature_val"), [46.0])
        self.assertEqual(series(table, P + "temperature_high_threshold", "snmp.netware.temperature_name"), [("MPU Board 0", 78.0)])
        self.assertEqual(series(table, P + "power_status", "snmp.netware.power_name"), [("POWER:1", 1.0)])
        self.assertNotIn(P + "power_present", [key for key, _dims in table])

    def test_huawei_oid_tree_fallback(self):
        """判断成 VRP v8 但设备只认 v5 的 OID（或反过来）：自动改用另一代 OID，风扇、电源也按后者采集。"""
        v8_descr = "Huawei Versatile Routing Platform Software, Software Version V800R021C00SPC600 (CE6865EI)"
        v5_descr = "Huawei Versatile Routing Platform Software, Software Version 5.170 (S6720 V200R011C10SPC600)"
        device = make_device(v8_descr, huawei_tables() + port_tables())                    # 描述像 v8，数据在 2011 树下
        records, text, result = self.run_script(device, log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        self.assertIn(u"改用 华为（VRP v5 及更早） 的 OID 取到了数据", text)
        table = values(records)
        self.assertEqual(pick(table, P + "cpu_utilization"), [3.0, 8.0])
        self.assertEqual(series(table, P + "fan_status", "snmp.netware.fan_name"), [("FAN:0", 2.0), ("FAN:1", 2.0)])
        device = make_device(v5_descr, [vrp_device()["tables"]])                            # 描述像 v5，数据在 56813 树下
        records, text, _result = self.run_script(device, log_level="DEBUG")
        self.assertIn(u"改用 华为（VRP v8） 的 OID 取到了数据", text)
        self.assertEqual(pick(values(records), P + "cpu_utilization"), [6.0, 12.0])
        self.assertEqual(series(values(records), P + "fan_status", "snmp.netware.fan_name"), [("FAN:1", 1.0), ("FAN:2", 1.0)])

    def test_cisco_device_metrics(self):
        """Cisco：CPU 名取 cpmCPUTotalDescr；内存池输出已用/空闲/使用率；温度、风扇、电源名取 CISCO-ENVMON-MIB 的描述列。"""
        table = values(self.run_script(cisco_device())[0])
        self.assertEqual(at(table, P + "cpu_utilization", **{D_CPU_N: "CPU of Router"}), 9.0)
        self.assertEqual(series(table, P + "memory_used", "snmp.netware.memory_name"), [("I/O memory", 0.0), ("Processor memory", 400.0)])
        self.assertEqual(at(table, P + "memory_free", **{"snmp.netware.memory_name": "Processor memory"}), 600.0)
        self.assertEqual(at(table, P + "memory_utilization", **{"snmp.netware.memory_name": "Processor memory"}), 40.0)
        self.assertNotIn((P + "memory_utilization", dims_of({"snmp.netware.memory_name": "I/O memory"})), table)   # 已用+空闲=0 时不除
        self.assertEqual(series(table, P + "temperature_val", "snmp.netware.temperature_name"), [("Temp 1", 38.0)])
        self.assertEqual(series(table, P + "temperature_status", "snmp.netware.temperature_name"), [("Temp 1", 1.0), ("Temp 2", 1.0)])
        self.assertEqual(series(table, P + "fan_status", "snmp.netware.fan_name"), [("FAN:3", 2.0), ("Fan 1", 1.0)])   # 没有描述名的用序号
        self.assertEqual(series(table, P + "power_status", "snmp.netware.power_name"), [("Power Supply 1", 1.0), ("Power Supply 2", 3.0)])

    def test_ruijie_device_metrics(self):
        table = values(self.run_script(ruijie_device())[0])
        self.assertEqual(at(table, P + "cpu_utilization", **{D_CPU_N: "CPU"}), 10.0)
        self.assertEqual(at(table, P + "memory_utilization", **{"snmp.netware.memory_name": "Memory 1"}), 30.0)
        self.assertEqual(series(table, P + "temperature_val", "snmp.netware.temperature_name"), [("Temp Sensor 1", 41.0)])
        self.assertEqual(series(table, P + "temperature_high_threshold", "snmp.netware.temperature_name"), [("Temp Sensor 1", 70.0)])
        self.assertEqual(series(table, P + "power_status", "snmp.netware.power_name"), [("M6500-1-PWR", 1.0)])
        self.assertEqual(series(table, P + "fan_status", "snmp.netware.fan_name"), [("FAN:2", 3.0), ("M6500-1-FAN", 1.0)])

    def test_digital_china_device_metrics(self):
        table = values(self.run_script(dc_device())[0])
        self.assertEqual(series(table, P + "power_status", "snmp.netware.power_name"), [("POWER:1", 1.0), ("POWER:2", 2.0)])
        self.assertEqual(series(table, P + "fan_status", "snmp.netware.fan_name"), [("FAN:1", 1.0)])
        self.assertEqual(series(table, P + "temperature_val", "snmp.netware.temperature_name"), [("Sensor:1", 33.0)])
        self.assertEqual(at(table, P + "cpu_utilization", **{D_CPU_N: "CPU 1"}), 5.0)
        self.assertEqual(at(table, P + "memory_utilization", **{"snmp.netware.memory_name": "Memory 1"}), 20.0)

    def test_gigamon_device_metrics(self):
        """Gigamon 的 OID 返回文本，用正则取数；电源状态不是数字时不输出。"""
        table = values(self.run_script(gigamon_device())[0])
        self.assertEqual(at(table, P + "cpu_utilization", **{D_CPU_N: "CPU"}), 3.25)
        self.assertEqual(at(table, P + "memory_utilization", **{"snmp.netware.memory_name": "Memory"}), 20.11)
        self.assertEqual(series(table, P + "power_status", "snmp.netware.power_name"), [("ps1", 1.0), ("ps2", 2.0)])

    def test_generic_device_only_common_metrics(self):
        """认不出品牌：只输出 SNMP可达、运行时长、STP 与接口指标，没有设备级指标，也不报错。"""
        records, text, result = self.run_script(generic_device(), log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""))
        self.assertIn(u"[VERDICT] 采集成功：设备 %s（SNMP 可达，品牌 未识别（只采通用接口指标）" % DEVICE_IP, text)
        keys = set(key for row in records for key in row["vals"])
        self.assertEqual(keys, set(["snmp_available", P + "uptime", P + "stp_topchanges"] + [P + key for key in RATE_KEYS]) | set(
            P + key for key in ("device_ifspeed", "device_ifadminstatus", "device_ifoperstatus", "device_ifoperstate", "device_ifhcinoctets",
                                "device_ifhcoutoctets", "device_ifinerrors", "device_ifouterrors", "device_ifindiscards", "device_ifoutdiscards",
                                "device_ifduplexstatus")))
        self.assertIn(u"[SUMMARY] 未输出 0 项：应输出的 22 项指标全部输出", text)

    def test_non_ascii_interface_name(self):
        """接口名含中文：维度值原样输出（JSON 里转义成 \\uXXXX），不带 snmp 返回串的引号。"""
        device = generic_device()
        device["tables"][IF_NAME]["67"] = u'STRING: "GigabitEthernet1/0/中文"'
        records, text, result = self.run_script(device)
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""))
        self.assertEqual([row["dims"] for row in records if D_IF in row["dims"]][0], {D_IF: u"GigabitEthernet1/0/中文"})
        self.assertEqual(json.loads(text), records)
        self.assertIn(b'\\u4e2d\\u6587', result.stdout)                        # 默认 ensure_ascii：非 ASCII 转义输出

    def test_brand_param_mismatch_follows_the_device(self):
        """CMDB 品牌写错（H3C 设备填了“华为”）：以设备为准采到了 H3C 的指标，并在 DEBUG 里提醒核对品牌属性。"""
        records, text, result = self.run_script(h3c_device("none"), brand=u"华为", log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(pick(values(records), P + "cpu_utilization"), [5.0, 12.0])
        self.assertIn("[DIAGNOSIS] 1. [WARN] BRAND_MISMATCH", text)
        self.assertIn(u"品牌参数“华为”与设备描述对不上：sysDescr 更像 H3C（Comware）。已按设备描述采集", text)
        self.assertIn(u"改为 H3C", text)
        self.assertIn(u"品牌 H3C（Comware），按设备描述判断（品牌参数 华为 与设备对不上）", text)

    def test_snmp_unreachable_outputs_available_only(self):
        """SNMP 不可达（超时 / No Such Object）：纯 JSON，只有 snmp_available=0。"""
        for mode in ("timeout", "nosuch"):
            records, text, result = self.run_script(h3c_device(), mode=mode)
            self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), mode)
            self.assertEqual(records, [{"dims": {"ip": DEVICE_IP}, "vals": {"snmp_available": 0.0}}], mode)
            self.assertEqual(json.loads(text), records)                  # 非 DEBUG 模式 stdout 是纯 JSON
            self.assertEqual(len(self.calls()), 1)                       # 前置检查失败后不再往下采

    def test_snmp_command_missing(self):
        os.remove(str(self.bin / "snmpget"))
        records, text, result = self.run_script(h3c_device(), log_level="DEBUG")
        self.assertEqual((result.returncode, records), (0, [{"dims": {"ip": DEVICE_IP}, "vals": {"snmp_available": 0.0}}]))
        self.assertIn(u"[VERDICT] 采集失败：设备 %s SNMP 不可达（snmpget sysDescr 返回码 127" % DEVICE_IP, text)
        self.assertIn(u"[DIAGNOSIS]    处理: 在执行节点安装 net-snmp 工具", text)

    def test_empty_interface_table_is_reported(self):
        records, text, result = self.run_script(h3c_device("none"), empty=IF_NAME, log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        self.assertFalse([key for row in records for key in row["vals"] if key.startswith(P + "device_if")])
        self.assertIn("[DIAGNOSIS] 1. [WARN] IF_TABLE_EMPTY", text)
        self.assertTrue(any(line.startswith(u"[SUMMARY] 未输出 19 项（接口：没有可输出的接口（接口表为空））") for line in text.splitlines()))


# ===========================================================================
# DEBUG 诊断协议
# ===========================================================================
class SwitchDebugProtocolTest(SwitchRunMixin, unittest.TestCase):
    def test_debug_success_protocol(self):
        plain, _text, _result = self.run_script(h3c_device("both"))
        records, text, result = self.run_script(h3c_device("both"), log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        self.assertTrue(text.startswith("COLLECT_ERROR:\n"))
        verdict = [line for line in text.splitlines() if line.startswith("[VERDICT]")]
        self.assertEqual(len(verdict), 3)
        self.assertIn(u"采集成功", verdict[0])
        self.assertIn(DEVICE_IP, verdict[0])
        self.assertIn(u"品牌 H3C（Comware）", verdict[0])
        self.assertIn(u"设备/传感器 9 行；接口 4 个（发现 4 个）", verdict[1])
        self.assertIn(u"link up 2 个、非 up 2 个", verdict[1])
        self.assertIn(u"1 个非 up 端口的双工、4 个非 up 端口的光功率读数未输出", verdict[1])      # 两组光功率表 × 1 个 down 口
        self.assertIn(u"运行时长 39051834.2 秒；STP 累计拓扑变化 12.0；二次采样间隔 1 秒", verdict[2])
        # DEBUG 尾部 JSON 与非 DEBUG 输出一致（速率类指标随两次运行的采样间隔略有浮动，只比对其余指标）
        self.assertEqual(strip_rates(records), strip_rates(plain))
        self.assertIn("[DIAGNOSIS] 未发现问题。", text)
        traces = [line for line in text.splitlines() if line.startswith("[TRACE] ")]
        self.assertGreaterEqual(len(traces), 20)
        for needle in (u"参数：ip=", u"品牌分支", u"实体：", u"风扇", u"电源", u"运行时长", u"接口：发现 4 个", u"二次采样"):
            self.assertTrue(any(needle in line for line in traces), needle)
        self.assertFalse(any("\\u" in line for line in traces))         # TRACE 是可读中文，不是 \uXXXX
        # 每条 SNMP 命令都有一个 [OUTPUT] 块，块数与桩收到的调用数一致
        outputs = [line for line in text.splitlines() if line.startswith("[OUTPUT] <<< SNMP ")]
        self.assertEqual(len(outputs), len(self.calls()))
        self.assertTrue(any("| .%s.67 = " % IF_NAME in line for line in text.splitlines()))
        for line in [line for line in text.splitlines() if line.startswith("[DEBUG] ")]:
            json.loads(line[len("[DEBUG] "):])
        summary = [line for line in text.splitlines() if line.startswith("[SUMMARY]")]
        self.assertTrue(summary[0].startswith("[SUMMARY] version=%s " % VERSION))
        self.assertIn("brand=H3C snmp=ok ", summary[0])
        self.assertIn("metrics=33/33 missing=0 ", summary[0])
        self.assertIn(u"[SUMMARY] 未输出 0 项：应输出的 33 项指标全部输出", summary[1])

    def test_debug_explains_missing_metrics(self):
        """没输出的指标逐项给出原因：光模块表没有数据、sampleInterval=0。"""
        _records, text, result = self.run_script(huawei_device(), log_level="DEBUG")
        self.assertEqual(result.returncode, 0)
        self.assertIn(u"2 个非 up 端口的光功率读数未输出", text)
        device = huawei_device()
        for oid in (HW_RX, HW_TX):
            del device["tables"][oid]
        _records, text, _result = self.run_script(device, log_level="DEBUG")
        self.assertTrue(any(line.startswith(u"[SUMMARY] 未输出 4 项（光功率：link up 的端口在光模块表里没有数据")
                            and u"device_ifrxpower_state" in line and u"device_iftxpower_state" in line
                            for line in text.splitlines()),                                            # 接收、发送、接收状态、发送状态四项
                        text[-800:])
        _records, text, _result = self.run_script(huawei_device(), log_level="DEBUG", sampleInterval="0")
        self.assertTrue(any(line.startswith(u"[SUMMARY] 未输出 8 项（速率类：sampleInterval=0，未做二次采样）") for line in text.splitlines()))

    def test_debug_never_leaks_credentials(self):
        _records, text, result = self.run_script(h3c_device("none"), log_level="DEBUG", version="3", username="v3user",
                                                 auth_key="authkey123", auth_protocol="MD5", priv_key="privkey456", priv_protocol="DES",
                                                 context_name="ctx123", security_level="authPriv")
        self.assertEqual(result.returncode, 0)
        for secret in (COMMUNITY, "authkey123", "privkey456", "ctx123"):
            self.assertNotIn(secret, text, secret)
        config = [json.loads(line[len("[DEBUG] "):]) for line in text.splitlines()
                  if line.startswith("[DEBUG] ") and '"stage": "config"' in line]
        self.assertEqual(config[0]["community"], u"已配置（10 个字符，不显示）")      # 团体名 10 个字符：只报长度
        self.assertEqual(config[0]["auth_key"], u"已配置（10 个字符，不显示）")
        argv = self.calls("snmpget")[0]["argv"]
        self.assertEqual(argv[argv.index("-l") + 1], "authPriv")
        self.assertEqual((argv[argv.index("-A") + 1], argv[argv.index("-X") + 1], argv[argv.index("-n") + 1]), ("authkey123", "privkey456", "ctx123"))

    def test_debug_diagnosis_for_snmp_unreachable(self):
        for mode in ("timeout", "nosuch"):
            records, text, result = self.run_script(h3c_device(), mode=mode, log_level="DEBUG")
            self.assertEqual((result.returncode, records), (0, [{"dims": {"ip": DEVICE_IP}, "vals": {"snmp_available": 0.0}}]))
            block = text.split("\n[TRACE]", 1)[0]
            self.assertIn(u"[VERDICT] 采集失败：设备 %s SNMP 不可达" % DEVICE_IP, block)
            self.assertIn("[DIAGNOSIS] 1. [ERROR] SNMP_UNREACHABLE", block)
            self.assertIn(u"[DIAGNOSIS]    处理: ", block)
            self.assertLess(text.index("[VERDICT]"), text.index("[DIAGNOSIS]"))      # 结论在前、诊断其次
            self.assertTrue(any(line.startswith("[SUMMARY] 未输出 0 项") for line in text.splitlines()))

    def test_default_level_stays_pure_json(self):
        records, text, result = self.run_script(h3c_device())
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(text), records)
        self.assertNotIn("COLLECT_ERROR", text)
        self.assertNotIn("[TRACE]", text)

    def test_fatal_param_error(self):
        for params, needle in (({"port": "abc"}, u"任务参数 port 必须是整数"), ({"port": "70000"}, u"任务参数 port 必须在 1 到 65535 之间"),
                               ({"sampleInterval": "-1"}, u"任务参数 sampleInterval 必须在 0 到 300 之间")):
            records, text, result = self.run_script(h3c_device(), **params)
            self.assertEqual((result.returncode, records), (0, None), params)
            self.assertTrue(text.startswith("COLLECT_ERROR:\n"), params)
            self.assertIn("[ERROR] [main] collection aborted: ConfigError", text)
            self.assertIn(needle, text)
            self.assertIn(u"[DIAGNOSIS]    处理: ", text)
            self.assertEqual(len(self.calls()), 0)                       # 参数非法时不发任何 SNMP 命令

    def test_missing_ip_is_fatal(self):
        records, text, _result = self.run_script(None, ip="null")
        self.assertEqual(records, None)
        self.assertIn("[DIAGNOSIS] 1. [ERROR] FATAL", text)
        self.assertIn(u"[DIAGNOSIS]    症状: 参数配置错误：缺少有效的设备 IP（当前值“null”）", text)
        self.assertIn(u"[DIAGNOSIS]    处理: 检查采集任务的目标实例是否维护了 IP", text)
        self.assertIn("$.ip", text)

    def test_null_port_defaults_to_161(self):
        records, _text, _result = self.run_script(h3c_device("none"), port="<nil>")
        self.assertEqual(pick(values(records), P + "cpu_utilization"), [5.0, 12.0])
        self.assertTrue(all("192.0.2.10:161" in row["argv"] for row in self.calls()))

    def test_v3_security_level_from_keys(self):
        """只填认证密钥时安全级别是 authNoPriv（不带 -x/-X）；填了加密密钥是 authPriv；显式参数优先。"""
        base = dict(version="3", username="v3user", auth_key="authkey123", auth_protocol="MD5")
        self.run_script(h3c_device("none"), **base)
        argv = self.calls("snmpget")[0]["argv"]
        self.assertEqual(argv[argv.index("-l") + 1], "authNoPriv")
        self.assertNotIn("-x", argv)
        extra = dict(priv_key="privkey456", priv_protocol="DES")
        self.run_script(h3c_device("none"), **dict(base, **extra))
        argv = self.calls("snmpget")[0]["argv"]
        self.assertEqual(argv[argv.index("-l") + 1], "authPriv")
        self.assertEqual(argv[argv.index("-x") + 1], "DES")
        self.run_script(h3c_device("none"), security_level="noAuthNoPriv", username="v3user", version="3")
        argv = self.calls("snmpget")[0]["argv"]
        self.assertEqual((argv[argv.index("-l") + 1], "-A" in argv), ("noAuthNoPriv", False))


# ===========================================================================
# 真实 Python 2.7 回放
# ===========================================================================
class SwitchPython2ReplayTest(SwitchRunMixin, unittest.TestCase):
    def test_python2_is_really_python2(self):
        if not PYTHON2:
            self.skipTest("未设置 KIT_TEST_PYTHON，跳过真实 Python 2.7 回放")
        result = subprocess.run([PYTHON2, "-c", "import sys; print(sys.version_info[0])"], capture_output=True)
        self.assertEqual(result.stdout.decode().strip(), "2")

    def test_python2_h3c_collect_and_debug(self):
        if not PYTHON2:
            self.skipTest("未设置 KIT_TEST_PYTHON，跳过真实 Python 2.7 回放")
        py3 = self.run_script(h3c_device("both"))[0]
        records, text, result = self.run_script(h3c_device("both"), interpreter=PYTHON2)
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertEqual(strip_rates(records), strip_rates(py3))
        table = values(records)
        self.assertEqual((table[(P + "device_ifoperstatus", UP)], table[(P + "device_ifoperstate", UP)]), (1.0, u"up"))
        self.assertEqual(pick(table, P + "cpu_utilization"), [5.0, 12.0])
        debug, text, result = self.run_script(h3c_device("both"), interpreter=PYTHON2, log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertTrue(text.startswith(u"COLLECT_ERROR:\n[VERDICT] 采集成功：设备 %s" % DEVICE_IP), text[:200])
        for marker in ("[TRACE]", "[DIAGNOSIS]", "[OUTPUT] <<<", "[SUMMARY]", "METRICS:"):
            self.assertIn(marker, text)
        self.assertNotIn(COMMUNITY, text)
        self.assertEqual(strip_rates(debug), strip_rates(py3))
        for flag in ("--help", "-h", "--version"):
            helped = subprocess.run([PYTHON2, str(SOURCE), flag], capture_output=True, env={}, timeout=60)
            self.assertEqual(helped.returncode, 0, helped.stderr)
            self.assertTrue(helped.stdout)

    def test_python2_other_brands_and_failure_paths(self):
        if not PYTHON2:
            self.skipTest("未设置 KIT_TEST_PYTHON，跳过真实 Python 2.7 回放")
        for builder in (huawei_device, vrp_device, cisco_device, ruijie_device, dc_device, gigamon_device, generic_device):
            py3 = self.run_script(builder())[0]
            py2, text, result = self.run_script(builder(), interpreter=PYTHON2)
            self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), (builder.__name__, result.stderr))
            self.assertEqual(strip_rates(py2), strip_rates(py3), builder.__name__)
        py3 = self.run_script(h3c_device(), mode="timeout")[0]
        py2, text, result = self.run_script(h3c_device(), mode="timeout", interpreter=PYTHON2)
        self.assertEqual((result.returncode, py2), (0, py3))
        device = generic_device()
        device["tables"][IF_NAME]["67"] = u'STRING: "GigabitEthernet1/0/中文"'
        py2, text, result = self.run_script(device, interpreter=PYTHON2)
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        named = [row for row in py2 if D_IF in row["dims"]]
        self.assertEqual(named[0]["dims"], {D_IF: u"GigabitEthernet1/0/中文"})         # 非 ASCII 接口名不乱码
        self.assertNotIn(b"\\ufffd", result.stdout)


# ===========================================================================
# 真机样例：华为 CloudEngine S5755-H（云山 OS，VRP v5 一代的 OID 树）
# 样例来自 2026-12-17 用户提供的一台真机 DEBUG 日志（fixtures/switch/huawei_s5755h_vrp5.json）。
# 这台设备暴露了两个问题：光功率表的索引是端口实体的索引而不是接口索引（原来一行都对不上）；
# 双工、STP 用标准 OID 设备回 No Such Object（设备不支持，属预期，但要在诊断里说清楚）。
# ===========================================================================
S5755 = BASE / "tests/monitor-kits/fixtures/switch/huawei_s5755h_vrp5.json"
S5755_UP_25G = ("25GE1/0/2", "25GE1/0/3", "25GE1/0/4", "25GE2/0/2", "25GE2/0/3", "25GE2/0/4")
# 各端口的光功率（dBm），与设备原始读数（单位 0.01 dBm）逐个对应：25GE1/0/2 的表索引 16850691，接收 -182、发送 -250
S5755_POWER = {"25GE1/0/2": (-1.82, -2.5), "25GE1/0/3": (-2.74, -3.1), "25GE1/0/4": (-1.96, -2.92),
               "25GE2/0/2": (-3.48, -2.0), "25GE2/0/3": (-3.41, -1.82), "25GE2/0/4": (-3.04, -2.94)}


def s5755_device():
    return json.loads(S5755.read_text(encoding="utf-8"))


def s5755_ifindex(device, name):
    """接口名 → 接口索引（ifName 表的键）。这台设备的 ifName 不带引号（STRING: 100GE1/0/1），有的设备带引号。"""
    for index, raw in device["tables"][IF_NAME].items():
        if raw in ('STRING: %s' % name, 'STRING: "%s"' % name):
            return index
    raise AssertionError("样例里没有接口 %s" % name)

    def test_optical_state_levels(self):
        """光功率状态按各自的光功率所在区间分五档（门限对收、发相同）；接收、发送各算一个，互不影响。"""
        m = self.m
        level = m.optical_level
        self.assertEqual([level(value) for value in (-40.0, -15.01, -15.0, -12.01, -12.0, 0.0, 3.0, 3.01, 5.0, 5.01)],
                         [u"low_alarm", u"low_alarm", u"low_warning", u"low_warning", u"normal", u"normal", u"normal",
                          u"high_warning", u"high_warning", u"high_alarm"])
        self.assertIsNone(level(None))
        self.assertEqual(m.state_counts_text({}), u"")
        self.assertEqual(m.state_counts_text({"low_alarm": 1, "normal": 5}), u"正常 5 个、过低 1 个")      # 轻到重
        self.assertFalse(hasattr(m, "optical_state"))                      # 0.1.4 合在一起的状态函数已去掉：没有「取最差一档」
        self.assertEqual(set(m.OPTICAL_STATE_TEXT), set(m.OPTICAL_STATE_ORDER))
        for name in m.OPTICAL_STATE_ORDER:
            self.assertTrue(name.isascii() if hasattr(str, "isascii") else all(ord(char) < 128 for char in name), name)   # 取值是纯 ASCII，平台与 py2/py3 都稳妥


class SwitchRealDeviceReplayTest(SwitchRunMixin, unittest.TestCase):
    def test_optical_power_is_mapped_through_entity_names(self):
        """光功率表的索引是端口实体的索引（16850691 是 25GE1/0/2），与接口索引是两套编号：
        要经「实体索引 → 实体名 → 接口名」对应到接口，6 个 link up 的 25GE 口输出收、发光功率。"""
        records, _text, _result = self.run_script(s5755_device(), brand="HUAWEI")
        table = values(records)
        for name, (rx, tx) in sorted(S5755_POWER.items()):
            self.assertEqual((at(table, P + "device_ifrxpower", **{D_IF: name}), at(table, P + "device_iftxpower", **{D_IF: name})), (rx, tx), name)
        self.assertEqual((len(pick(table, P + "device_ifrxpower")), len(pick(table, P + "device_iftxpower"))), (6, 6))
        self.assertEqual(sorted(name for name, _value in series(table, P + "device_ifrxpower", D_IF)), sorted(S5755_UP_25G))   # 只有这 6 个 link up 的光口
        for key in (RX_STATE, TX_STATE):                                                                                 # 现网读数都在正常范围
            self.assertEqual(series(table, P + key, D_IF), [(name, u"normal") for name in sorted(S5755_UP_25G)])
        # 实体名表在采设备级指标时已经读过，对应光功率时复用，不多发命令（真机日志里这台设备一共 32 条命令）
        self.assertEqual((len(self.calls()), len(self.calls(oid=ENT_NAME))), (32, 1))

    def test_link_up_port_without_module_reports_no_optical_power(self):
        """华为光功率表里 -1 是「未插光模块 / 该端口不支持」：即使端口 link up 也不输出，不能变成 -0.01 dBm。"""
        device = s5755_device()
        name = "100GE1/0/1"
        device["tables"][IF_OPER][s5755_ifindex(device, name)] = "INTEGER: 1"
        entity = [index for index, raw in device["tables"][ENT_NAME].items() if raw.split(":", 1)[1].strip().strip('"') == name][0]
        self.assertEqual((device["tables"][HW_RX][entity], device["tables"][HW_TX][entity]), ("INTEGER: -1", "INTEGER: -1"))   # 前提：这个口的光功率读数是 -1
        records, _text, _result = self.run_script(device, brand="HUAWEI")
        table = values(records)
        self.assertEqual(at(table, P + "device_ifoperstatus", **{D_IF: name}), 1.0)
        self.assertNotIn((P + "device_ifrxpower", port(name)), table)
        self.assertNotIn((P + "device_iftxpower", port(name)), table)
        self.assertEqual(len(pick(table, P + "device_ifrxpower")), 6)                # 其余 6 个口不受影响

    def test_unsupported_columns_are_reported_as_missing(self):
        """双工、STP：设备回 No Such Object。应输出的 31 项里输出 29 项；DEBUG 的 [DIAGNOSIS] 逐项说明，不能写「未发现问题」。"""
        records, text, result = self.run_script(s5755_device(), brand="HUAWEI", log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertIsNotNone(records)
        emitted = set(key for row in records for key in row["vals"])
        self.assertEqual(len(emitted), 31)
        self.assertFalse(emitted & set([P + "device_ifduplexstatus", P + "stp_topchanges"]))
        self.assertIn(u"[SUMMARY] version=%s" % VERSION, text)
        self.assertIn(u"metrics=31/33 missing=2 problems=1", text)
        self.assertIn(u"[DIAGNOSIS] 1. [WARN] METRICS_MISSING", text)
        self.assertIn(u"应输出 33 项指标，有 2 项没有输出：%sdevice_ifduplexstatus、%sstp_topchanges" % (P, P), text)
        self.assertIn(u"缺 EtherLike-MIB dot3StatsDuplexStatus", text)
        self.assertIn(u"未输出 2 项：%sdevice_ifduplexstatus、%sstp_topchanges——原因见 [DIAGNOSIS] 与 [SUMMARY]" % (P, P), text)
        self.assertIn(u"经实体名对应到接口的 7 行，对不到接口的 0 行", text)
        self.assertIn(u"光功率表里 42 行读数是 -1", text)                          # 28 行里 22 行是 -1，收、发两张表
        self.assertIn(u"光功率状态：接收——正常 6 个；发送——正常 6 个", text)
        self.assertNotIn(u"OPTICAL_ABNORMAL", text)                              # 都在正常范围：不登记光功率异常
        self.assertNotIn(u"未发现问题", text)
        # 非 DEBUG：stdout 仍是纯 JSON，指标相同（设备不支持的指标为空属预期，不让任务失败）
        plain, plain_text, plain_result = self.run_script(s5755_device(), brand="HUAWEI")
        self.assertEqual((plain_result.returncode, plain_result.stderr.decode()), (0, ""), plain_result.stderr)
        self.assertEqual(strip_rates(plain), strip_rates(records))
        self.assertNotIn("\nMETRICS:\n", plain_text)

    def test_optical_rows_that_match_no_interface_are_reported(self):
        """光功率表有读数、但在实体名表里对不上任何接口（脚本还不认识的索引方式）：不输出，并在 DEBUG 里说明对不到几行。"""
        device = s5755_device()
        for index in device["tables"][HW_RX]:
            old_name = device["tables"][ENT_NAME][index].split(":", 1)[1].strip().strip('"')
            device["tables"][ENT_NAME][index] = u'STRING: %s-x' % old_name       # 实体名 25GE1/0/2 → 25GE1/0/2-x，与任何 ifName 都不同
        records, text, _result = self.run_script(device, brand="HUAWEI", log_level="DEBUG")
        table = values(records)
        self.assertEqual((len(pick(table, P + "device_ifrxpower")), len(pick(table, P + "device_iftxpower"))), (0, 0))
        self.assertIn(u"对不到接口的 7 行", text)
        self.assertIn(u"光模块表有 7 行读数，但都对不到接口上", text)
        self.assertIn(u"metrics=27/33 missing=6", text)


    def optical_device(self, rx, tx):
        """华为样例，67 口（up）的光功率改成指定的原始读数（单位 0.01 dBm）；None 表示这张表里没有这个口。"""
        device = huawei_device()
        for oid, raw in ((HW_RX, rx), (HW_TX, tx)):
            table = dict(device["tables"][oid])
            table.pop("67", None)
            if raw is not None:
                table["67"] = "Gauge32: %d" % raw
            device["tables"][oid] = table
        return device

    def test_optical_state_follows_optical_power(self):
        """接收、发送光功率状态各由同一行的接收、发送光功率算出，互不影响；只对 link up 且该方向有读数的端口输出。"""
        for rx, tx, rx_state, tx_state in ((-1600, -1300, u"low_alarm", u"low_warning"), (-1300, -200, u"low_warning", u"normal"),
                                          (-520, -480, u"normal", u"normal"), (320, -200, u"high_warning", u"normal"),
                                          (600, -200, u"high_alarm", u"normal"), (-1600, None, u"low_alarm", None), (None, 600, None, u"high_alarm")):
            table = values(self.run_script(self.optical_device(rx, tx))[0])
            self.assertEqual(table.get((P + RX_STATE, UP)), rx_state, (rx, tx))      # 没有读数的方向没有状态（get 返回 None）
            self.assertEqual(table.get((P + TX_STATE, UP)), tx_state, (rx, tx))
            for key in (RX_STATE, TX_STATE):
                self.assertNotIn((P + key, DOWN), table)                     # 68 口 link down：有读数也不输出状态
                self.assertEqual(table.get((P + key, dims_of({D_IF: "Vlan-interface1"}))), None)   # 没有光功率读数的端口不输出状态

    def test_optical_state_comes_from_legacy_oid_when_that_is_all_there_is(self):
        """H3C 旧版本 OID 的光功率同样算状态；新旧两组都有时以新的一组为准。"""
        device = h3c_device("legacy")
        device["tables"][H3C_RX_OLD] = col(H3C_RX_OLD, "Gauge32", {"67": -1300, "68": -3695})[H3C_RX_OLD]
        self.assertEqual(values(self.run_script(device)[0])[(P + RX_STATE, UP)], u"low_warning")
        self.assertEqual(values(self.run_script(device)[0])[(P + TX_STATE, UP)], u"normal")   # 旧版 OID 的发送光功率同样算状态
        device = h3c_device("both")
        device["tables"][H3C_RX] = col(H3C_RX, "Gauge32", {"67": -1700, "68": -3695})[H3C_RX]
        device["tables"][H3C_RX_OLD] = col(H3C_RX_OLD, "Gauge32", {"67": -500, "68": -3695})[H3C_RX_OLD]
        self.assertEqual(values(self.run_script(device)[0])[(P + RX_STATE, UP)], u"low_alarm")      # 以新的一组为准

    def test_abnormal_optical_power_is_reported_in_debug(self):
        """有端口光功率不在正常范围：DEBUG 的 [DIAGNOSIS] 列出端口、档位、收发读数和处理建议；非 DEBUG 时 stdout 仍是纯 JSON。"""
        records, text, _result = self.run_script(self.optical_device(-1600, -1300), log_level="DEBUG")
        self.assertIn(u"[DIAGNOSIS] 1. [WARN] OPTICAL_ABNORMAL", text)
        self.assertIn(u"症状: 2 项光功率读数不在正常范围：GigabitEthernet1/0/1接收过低（-16.0 dBm）；GigabitEthernet1/0/1发送偏低（-13.0 dBm）", text)
        self.assertIn(u"门限：低于 -15 过低、低于 -12 偏低、高于 +3 偏高、高于 +5 过高，dBm", text)
        self.assertIn(u"清洁或更换光纤跳线和光模块", text)
        self.assertIn(u"光功率状态：接收——过低 1 个；发送——偏低 1 个", text)
        self.assertIn(u"problems=1", [line for line in text.splitlines() if line.startswith(u"[SUMMARY] version=")][0])   # 只有光功率异常这一条
        entries = [line for line in text.splitlines() if line.startswith(u"[DIAGNOSIS] ") and (u"[WARN] " in line or u"[ERROR] " in line)]
        self.assertEqual(entries, [u"[DIAGNOSIS] 1. [WARN] OPTICAL_ABNORMAL"])                 # 诊断条目的标题行只有这一条
        plain, plain_text, result = self.run_script(self.optical_device(-1600, -1300))
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertEqual(strip_rates(plain), strip_rates(records))
        self.assertNotIn(u"OPTICAL_ABNORMAL", plain_text)

    def test_thresholds_in_alias_description_match_the_script(self):
        """两个状态的别名说明里的门限数字必须与脚本里的常量一致（说明由共用的 optical_state.py 生成）。"""
        m = module()
        alias = dict((row["name"], row) for row in json.loads((KIT / "alias_metric.json").read_text(encoding="utf-8")))
        for key, display in (("snmp_netware_device_ifrxpower_state", u"接口接收光功率状态"), ("snmp_netware_device_iftxpower_state", u"接口发送光功率状态")):
            self.assertEqual((alias[key]["dataType"], alias[key]["displayName"], [dim["originDimName"] for dim in alias[key]["dims"]]),
                             ("string", display, ["snmp.netware.device_ifname"]))
            for needle in (u"低于 %g dBm" % m.OPTICAL_LOW_WARNING, u"低于 %g dBm" % m.OPTICAL_LOW_ALARM,
                           u"高于 %+g dBm" % m.OPTICAL_HIGH_WARNING, u"高于 %+g dBm" % m.OPTICAL_HIGH_ALARM):
                self.assertIn(needle, alias[key]["description"], key)
        self.assertEqual((m.OPTICAL_LOW_ALARM, m.OPTICAL_LOW_WARNING, m.OPTICAL_HIGH_WARNING, m.OPTICAL_HIGH_ALARM), (-15.0, -12.0, 3.0, 5.0))

    def test_optical_state_matches_shared_reference(self):
        """交换机脚本内嵌的门限、分档函数与共用的参考定义 scripts/optical_state.py 一致——路由器监控的同一指标
        用的是这份参考定义，两个套件的光功率状态必须同义。"""
        m = module()
        reference = load_module("optical_state_reference", BASE / "scripts/optical_state.py")
        self.assertEqual(reference.THRESHOLDS, {"low_alarm": m.OPTICAL_LOW_ALARM, "low_warning": m.OPTICAL_LOW_WARNING,
                                                "high_warning": m.OPTICAL_HIGH_WARNING, "high_alarm": m.OPTICAL_HIGH_ALARM})
        self.assertEqual((reference.ORDER, reference.TEXT), (m.OPTICAL_STATE_ORDER, m.OPTICAL_STATE_TEXT))
        grid = [None] + [round(-45 + 0.25 * step, 2) for step in range(0, 241)]          # -45 到 +15，步长 0.25
        for rx in grid:
            self.assertEqual(m.optical_level(rx), reference.level(rx), rx)
            for tx in grid[::8]:
                self.assertEqual((m.optical_level(rx), m.optical_level(tx)), reference.states(rx, tx), (rx, tx))
        alias = dict((row["name"], row) for row in json.loads((KIT / "alias_metric.json").read_text(encoding="utf-8")))
        self.assertEqual(alias["snmp_netware_device_ifrxpower_state"]["description"], reference.description("rx", u"接口接收光功率"))
        self.assertEqual(alias["snmp_netware_device_iftxpower_state"]["description"], reference.description("tx", u"接口发送光功率"))

    @unittest.skipUnless(PYTHON2, "没有设置 KIT_TEST_PYTHON（真实 Python 2.7），跳过 py2 回放")
    def test_python2_replay_matches(self):
        device = s5755_device()
        py3, _text, _result = self.run_script(device, brand="HUAWEI", log_level="DEBUG")
        py2, text, result = self.run_script(device, brand="HUAWEI", log_level="DEBUG", interpreter=PYTHON2)
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertIn(u"python=2.", text)
        self.assertEqual(strip_rates(py2), strip_rates(py3))

    def test_index_helpers(self):
        """同一个实体索引，设备可能打印成一个整数，也可能按字节打印成点分形式。"""
        m = module()
        self.assertTrue(m.same_index("16850691", "1.1.31.3"))
        self.assertTrue(m.same_index("285347871", "17.2.16.31"))
        self.assertTrue(m.same_index("67108873", "4.0.0.9"))
        self.assertTrue(m.same_index("2", "2"))
        self.assertTrue(m.same_index("abc", "abc"))
        self.assertFalse(m.same_index("16850691", "16850692"))
        self.assertFalse(m.same_index("16850691", "1.1.31.4"))
        self.assertFalse(m.same_index("2", "1.0.0.2"))                           # 258 ≠ 2：不把小整数硬拼成 4 字节
        self.assertEqual((m.canonical_index("01.1.0.2"), m.canonical_index("0.0.2"), m.canonical_index("16850434")),
                         ("1.1.0.2", "2", "16850434"))

# ===========================================================================
# 0.1.6 批量遍历（snmpbulkwalk）与自动回退
# ===========================================================================
# H3C 分支第一张被遍历的表：CPU 使用率（真机日志里 4 个 snmpget 之后的第一条遍历命令）
FIRST_H3C_TABLE = H3C_B + ".6"


class SwitchBulkWalkTest(SwitchRunMixin, unittest.TestCase):
    def test_bulk_walk_is_the_default_and_results_are_unchanged(self):
        """v2c 默认用 snmpbulkwalk 遍历（一次请求取 10 行），snmpget 不变；指标与逐行 snmpwalk 的结果相同。"""
        device = h3c_device("primary")
        bulk, _text, result = self.run_script(device)
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertEqual(sorted(set(row["cmd"] for row in self.calls())), ["snmpbulkwalk", "snmpget"])
        self.assertEqual([row["cmd"] for row in self.walks(IF_NAME)], ["snmpbulkwalk"])     # 取到过数据后，没有数据的表不再复核
        argv = self.walks(H3C_RX)[0]["argv"]
        self.assertEqual((argv[argv.index("-Cr") + 1], argv[argv.index("-t") + 1], argv[argv.index("-r") + 1],
                          argv[argv.index("-v") + 1]), ("10", "6", "2", "2c"))              # 每次取 10 行；超时 6 秒没有改
        self.assertEqual(argv[-2:], [DEVICE_IP + ":161", H3C_RX])
        plain, _text2, _result = self.run_script(device, bulk=False)
        self.assertEqual(strip_rates(bulk), strip_rates(plain))

    def test_debug_output_masks_credentials_in_bulk_command(self):
        _records, text, _result = self.run_script(h3c_device("primary"), log_level="DEBUG")
        self.assertNotIn(COMMUNITY, text)
        self.assertIn(u"snmpbulkwalk -On -t 6 -r 2 -Cr 10 -v 2c -c *** %s %s" % (DEVICE_IP + ":161", H3C_RX), text)
        line = [one for one in text.splitlines() if one.startswith(u"[TRACE]") and u"command SNMP snmpbulkwalk " + H3C_RX in one][0]
        self.assertIn(u"返回码 0，耗时", line)
        self.assertIn(u"，2 行（约 1 次请求）", line)
        self.assertIn(u"批量遍历：v2c / v3 用 snmpbulkwalk（一次请求取 10 行），本次", text)
        self.assertIn(u"，没有超时重传", text)
        self.assertIn(u"snmp_waits=0", text)
        self.assertNotIn(u"其中约", [one for one in text.splitlines() if one.startswith(u"[VERDICT]")][2])

    def test_snmpv1_has_no_bulk_walk(self):
        """SNMPv1 没有 GetBulk：全部用 snmpwalk，结果相同。"""
        device = h3c_device("primary")
        reference = self.run_script(device)[0]
        records, text, _result = self.run_script(device, version="1", log_level="DEBUG")
        self.assertEqual(set(row["cmd"] for row in self.calls()), {"snmpget", "snmpwalk"})
        argv = self.walks(H3C_RX)[0]["argv"]
        self.assertEqual((argv[argv.index("-v") + 1], argv[argv.index("-t") + 1]), ("1", "6"))
        self.assertEqual(strip_rates(records), strip_rates(reference))
        self.assertIn(u"SNMPv1 没有 GetBulk，全部用 snmpwalk", text)
        self.assertNotIn(u"已停用", text)

    def test_missing_snmpbulkwalk_falls_back_to_snmpwalk(self):
        """执行节点没有 snmpbulkwalk 命令（net-snmp 工具包没装全）：自动改用 snmpwalk，结果相同，不算设备的问题。"""
        device = huawei_device()
        reference = self.run_script(device)[0]
        records, text, result = self.run_script(device, log_level="DEBUG", bulk=False)
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertEqual(strip_rates(records), strip_rates(reference))
        self.assertEqual(set(row["cmd"] for row in self.calls()), {"snmpget", "snmpwalk"})
        self.assertEqual(text.count(u"snmp command not found"), 1)                        # 第一次失败后余下的表不再尝试
        self.assertIn(u"批量遍历（snmpbulkwalk）已停用，改用 snmpwalk：执行节点没有 snmpbulkwalk 命令", text)
        self.assertNotIn(u"SNMP_COMMAND_FAILED", text)
        self.assertIn(u"[DIAGNOSIS] 未发现问题。", text)

    def test_bulk_timeout_falls_back_and_disables_bulk(self):
        """批量请求超时：这一张表立即用 snmpwalk 完整重取，余下的表都不再用批量；结果相同，不登记命令失败。"""
        device = h3c_device("primary")
        reference = self.run_script(device)[0]
        records, text, result = self.run_script(device, log_level="DEBUG", stub={"BULK_FAIL": H3C_RX})
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertEqual(strip_rates(records), strip_rates(reference))
        self.assertEqual([row["cmd"] for row in self.walks(H3C_RX)], ["snmpbulkwalk", "snmpwalk"])
        order = [row["cmd"] for row in self.calls()]
        after = order[len(order) - 1 - order[::-1].index("snmpbulkwalk") + 1:]
        self.assertEqual(set(after), {"snmpwalk"})                                         # 超时之后不再有批量请求
        self.assertIn(u"批量遍历（snmpbulkwalk）已停用，改用 snmpwalk：snmpbulkwalk 遍历 %s 失败（返回码 1："
                      u"Timeout: No Response from %s），设备可能不支持 GetBulk" % (H3C_RX, DEVICE_IP + ":161"), text)
        self.assertNotIn(u"SNMP_COMMAND_FAILED", text)
        self.assertIn(u"[DIAGNOSIS] 未发现问题。", text)

    def test_bulk_error_keeps_bulk_until_two_errors(self):
        """批量请求报错但不是超时：只把报错的那张表改用 snmpwalk，余下的表继续用批量；连续报错两次后停用批量。"""
        device = huawei_device()
        _records, text, _result = self.run_script(device, log_level="DEBUG", stub={"BULK_ERROR": HW_RX})
        self.assertEqual([row["cmd"] for row in self.walks(HW_RX)], ["snmpbulkwalk", "snmpwalk"])
        self.assertEqual([row["cmd"] for row in self.walks(HW_TX)], ["snmpbulkwalk"])      # 一次报错之后批量照常
        self.assertNotIn(u"已停用", text)
        _records, text, _result = self.run_script(device, log_level="DEBUG",
                                                  stub={"BULK_ERROR": "%s,%s" % (HW_RX, HW_TX)})
        rows = self.calls()                                                                   # 之前成功的批量遍历也在记录里
        last_bulk = len(rows) - 1 - [row["cmd"] for row in rows][::-1].index("snmpbulkwalk")
        self.assertEqual((rows[last_bulk]["oid"], [row["cmd"] for row in rows[last_bulk + 1:]]),
                         (HW_TX, ["snmpwalk"] * 13))                                     # 这张表回退 1 次 + 计数列两遍各 6 张
        self.assertEqual([row["cmd"] for row in self.walks(HC_IN)], ["snmpwalk", "snmpwalk"])
        self.assertIn(u"已停用，改用 snmpwalk：snmpbulkwalk 遍历 %s 失败" % HW_TX, text)

    def test_bulk_returning_no_data_is_cross_checked(self):
        """设备对 GetBulk 的支持有问题（批量取不到数据、逐行 snmpwalk 其实有）：第一张表就复核出来，之后停用批量，结果相同。"""
        device = h3c_device("primary")
        reference = self.run_script(device)[0]
        records, text, result = self.run_script(device, log_level="DEBUG", stub={"BULK_EMPTY": FIRST_H3C_TABLE})
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertEqual(strip_rates(records), strip_rates(reference))
        self.assertEqual([row["cmd"] for row in self.walks(FIRST_H3C_TABLE)], ["snmpbulkwalk", "snmpwalk"])
        self.assertEqual(len(self.calls("snmpbulkwalk")), 1)
        self.assertEqual(self.calls()[4]["oid"], FIRST_H3C_TABLE)                        # 4 个 snmpget 之后的第一张表
        self.assertIn(u"已停用，改用 snmpwalk：snmpbulkwalk 遍历 %s 没有取到数据，snmpwalk 有 3 行" % FIRST_H3C_TABLE, text)

    def test_device_without_the_first_table_only_cross_checks_once(self):
        """设备真的没有第一张表（批量、逐行都取不到数据）：复核一次就确认，之后取到数据的表不再逐张复核，批量照常。"""
        device = h3c_device("primary")
        del device["tables"][FIRST_H3C_TABLE]
        reference = self.run_script(device, bulk=False)[0]
        records, text, _result = self.run_script(device, log_level="DEBUG")
        self.assertEqual(strip_rates(records), strip_rates(reference))
        self.assertEqual([row["cmd"] for row in self.walks(FIRST_H3C_TABLE)], ["snmpbulkwalk", "snmpwalk"])
        self.assertEqual(len(self.calls("snmpwalk")), 1)
        self.assertEqual([row["cmd"] for row in self.walks(H3C_B + ".8")], ["snmpbulkwalk"])       # 下一张表取到数据，批量照常
        self.assertNotIn(u"已停用", text)

    @unittest.skipUnless(PYTHON2, "没有设置 KIT_TEST_PYTHON（真实 Python 2.7），跳过 py2 回放")
    def test_python2_bulk_walk_matches(self):
        device = h3c_device("primary")
        py3 = self.run_script(device)[0]
        py2, text, result = self.run_script(device, interpreter=PYTHON2, log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertIn(u"python=2.", text)
        self.assertEqual(set(row["cmd"] for row in self.calls()), {"snmpbulkwalk", "snmpget"})
        self.assertEqual(strip_rates(py2), strip_rates(py3))


# ===========================================================================
# 0.1.6 SNMP 统计与超时重传诊断
# ===========================================================================
# 2026-12-18 真机 H3C S10506 那次采集（脚本 0.1.5、逐行 snmpwalk）32 条命令的耗时，按日志里的顺序。
# 18 条命令的耗时是 6 秒的整数倍多——net-snmp 的请求等满 6 秒没有回应才重传，每丢一个请求白等 6 秒。
S10506_TIMING = (
    ("snmpget", "1.3.6.1.2.1.1.1.0", 0.08), ("snmpget", "1.3.6.1.2.1.1.2.0", 0.14), ("snmpget", "1.3.6.1.2.1.1.3.0", 0.14),
    ("snmpget", "1.3.6.1.2.1.17.2.4.0", 0.16),
    ("snmpwalk", "1.3.6.1.4.1.25506.2.6.1.1.1.1.6", 10.03), ("snmpwalk", "1.3.6.1.4.1.25506.2.6.1.1.1.1.8", 8.46),
    ("snmpwalk", "1.3.6.1.4.1.25506.2.6.1.1.1.1.12", 7.98), ("snmpwalk", "1.3.6.1.2.1.47.1.1.1.1.7", 1.90),
    ("snmpwalk", "1.3.6.1.2.1.47.1.1.1.1.5", 1.40), ("snmpwalk", "1.3.6.1.4.1.25506.8.35.9.1.1.1.2", 0.06),
    ("snmpwalk", "1.3.6.1.4.1.25506.8.35.9.1.2.1.2", 0.21), ("snmpwalk", "1.3.6.1.2.1.31.1.1.1.1", 1.29),
    ("snmpwalk", "1.3.6.1.2.1.31.1.1.1.15", 8.28), ("snmpwalk", "1.3.6.1.2.1.2.2.1.7", 0.80),
    ("snmpwalk", "1.3.6.1.2.1.2.2.1.8", 7.14), ("snmpwalk", "1.3.6.1.2.1.10.7.2.1.19", 1.02),
    ("snmpwalk", "1.3.6.1.4.1.25506.2.70.1.1.1.9", 6.33), ("snmpwalk", "1.3.6.1.4.1.25506.2.70.1.1.1.12", 0.79),
    ("snmpwalk", "1.3.6.1.4.1.2011.10.2.70.1.1.1.9", 0.04), ("snmpwalk", "1.3.6.1.4.1.2011.10.2.70.1.1.1.12", 0.04),
    ("snmpwalk", "1.3.6.1.2.1.31.1.1.1.6", 7.61), ("snmpwalk", "1.3.6.1.2.1.31.1.1.1.10", 12.05),
    ("snmpwalk", "1.3.6.1.2.1.2.2.1.14", 8.16), ("snmpwalk", "1.3.6.1.2.1.2.2.1.20", 14.08),
    ("snmpwalk", "1.3.6.1.2.1.2.2.1.13", 7.23), ("snmpwalk", "1.3.6.1.2.1.2.2.1.19", 7.19),
    ("snmpwalk", "1.3.6.1.2.1.31.1.1.1.6", 7.71), ("snmpwalk", "1.3.6.1.2.1.31.1.1.1.10", 13.14),
    ("snmpwalk", "1.3.6.1.2.1.2.2.1.14", 7.50), ("snmpwalk", "1.3.6.1.2.1.2.2.1.20", 7.75),
    ("snmpwalk", "1.3.6.1.2.1.2.2.1.13", 6.89), ("snmpwalk", "1.3.6.1.2.1.2.2.1.19", 6.99),
)


class SwitchSnmpStatsTest(SwitchRunMixin, unittest.TestCase):
    def test_waits_are_estimated_from_the_real_h3c_log(self):
        """用真机日志里 32 条命令的耗时验证估算：18 条命令慢、21 次超时重传、等待 126 秒；诊断排在最前面。"""
        m = module()
        device = s10506_device()
        client = m.SnmpClient(DEVICE_IP, "161", "2c", COMMUNITY)
        for binary, oid, spent in S10506_TIMING:
            rows = 1 if binary == "snmpget" else len(device["tables"].get(oid, {}))
            client.commands.append({"cmd": binary, "oid": oid, "rc": 0, "spent": spent, "rows": rows,
                                    "requests": m.command_requests(binary, rows), "waits": int(spent // 6)})
        stats = client.stats()
        self.assertEqual((stats["commands"], stats["slow_commands"], stats["waits"], stats["wait_seconds"]), (32, 18, 21, 126.0))
        self.assertAlmostEqual(stats["spent"], 162.59, places=1)
        diagnosis = m.snmp_delay_diagnosis(stats)
        self.assertEqual(diagnosis["level"], "WARN")
        self.assertEqual(diagnosis["symptom"],
                         u"SNMP 命令合计 162.6 秒，其中约 126 秒是在等设备回应：32 条命令里有 18 条的耗时是 6 秒的整数倍多，"
                         u"按耗时估算有 21 次请求没在 6 秒内得到回应（占 SNMP 耗时约 77%）")
        self.assertIn(u"建议不小于 300 秒", diagnosis["fix"])
        self.assertIn(u"snmpbulkwalk -v2c -c <团体名> -On -t 6 -r 2 -Cr10 <设备IP>:161 1.3.6.1.2.1.2.2.1.20", diagnosis["fix"])
        log = m.DebugLog("DEBUG")
        log.problem("OTHER", u"s", u"c", u"f", level="WARN")
        m.report_snmp(log, stats)
        self.assertEqual([item["code"] for item in log.problems], ["SNMP_RETRANSMIT", "OTHER"])
        self.assertTrue(log.diagnosis_lines()[0].startswith(u"[DIAGNOSIS] 1. [WARN] SNMP_RETRANSMIT"))
        self.assertIn(u"按耗时估算超时重传 21 次、等待约 126 秒", u"\n".join(log.render()))
        # 一次重传只是提醒（INFO）；没有重传不登记诊断
        self.assertEqual(m.snmp_delay_diagnosis(dict(stats, waits=1, wait_seconds=6.0, slow_commands=1))["level"], "INFO")
        self.assertIsNone(m.snmp_delay_diagnosis(dict(stats, waits=0, wait_seconds=0.0, slow_commands=0)))
        quiet = m.DebugLog("DEBUG")
        m.report_snmp(quiet, dict(stats, waits=0, wait_seconds=0.0, slow_commands=0))
        self.assertEqual(quiet.problems, [])
        # 请求数的估算：逐行遍历每行一次（外加判断表尾的一次），批量遍历每 10 行一次
        self.assertEqual((m.command_requests("snmpget", 1), m.command_requests("snmpwalk", 178),
                          m.command_requests("snmpbulkwalk", 178), m.command_requests("snmpbulkwalk", 0)), (1, 179, 18, 1))

    def test_slow_command_is_reported_in_debug(self):
        """一条命令耗时 6 秒多 = 等满一次 6 秒才重传：命令行、结论行、SUMMARY、诊断里都能看到（回放桩执行这条命令前先睡 6.4 秒）。"""
        records, text, result = self.run_script(h3c_device("primary"), log_level="DEBUG", stub={"SLEEP": "%s:6.4" % IF_SPEED})
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertEqual(len(records), len(self.run_script(h3c_device("primary"))[0]))          # 慢不影响输出
        verdict = [one for one in text.splitlines() if one.startswith(u"[VERDICT]")]
        self.assertIn(u"，其中约 6 秒在等设备回应（SNMP 请求超时重传，见 [DIAGNOSIS]）", verdict[2])
        self.assertIn(u"snmp_waits=1\n", text)          # 行尾，后面没有别的字段
        self.assertIn(u"[DIAGNOSIS] 1. [INFO] SNMP_RETRANSMIT", text)
        self.assertIn(u"按耗时估算超时重传 1 次、等待约 6 秒", text)
        line = [one for one in text.splitlines() if one.startswith(u"[TRACE]") and u"command SNMP snmpbulkwalk " + IF_SPEED in one][0]
        self.assertIn(u"其中约 6 秒在等超时重传", line)


# ===========================================================================
# 0.1.6 光功率无效读数、H3C 光功率新旧两组 OID 二选一
# ===========================================================================
class SwitchOpticalReadingTest(SwitchRunMixin, unittest.TestCase):
    def test_h3c_sentinel_and_impossible_readings_are_dropped(self):
        """H3C 的 2147483647 是「读数无效」的占位值；任何品牌下大到物理上不可能的读数也不输出。两种都不算光功率状态。"""
        device = h3c_device("primary")
        device["tables"][H3C_RX]["67"] = "INTEGER: 2147483647"               # H3C 已知的占位值
        device["tables"][H3C_TX]["68"] = "INTEGER: 99999999"                 # 物理上不可能（99 万 dBm）
        records, text, _result = self.run_script(device, log_level="DEBUG")
        table = values(records)
        self.assertNotIn((P + "device_ifrxpower", UP), table)                 # 原来会输出 21474836.47 dBm、状态「过高」
        self.assertNotIn((P + RX_STATE, UP), table)
        self.assertEqual((table[(P + "device_iftxpower", UP)], table[(P + TX_STATE, UP)]), (-4.8, u"normal"))
        self.assertNotIn(u"OPTICAL_ABNORMAL", text)                           # 67 口只剩正常的发送；68 口 link down，本来就不输出
        self.assertIn(u"光功率表里 2 行读数是无效值（99999999 ×1（物理上不可能的读数）、"
                      u"2147483647 ×1（32 位整数最大值，设备用它表示读数无效）），不输出", text)
        # 接收光功率整个没有了（唯一的 link up 光口的读数是占位值）：缺指标的原因里要说清楚是占位值被丢弃
        self.assertIn(u"metrics=30/33 missing=3", text)
        self.assertIn(u"；另外光模块表里有 2 行读数是占位值（99999999 ×1、2147483647 ×1），没有输出", text)
        self.assertNotIn(u"21474836", text.split("\nMETRICS:\n")[1])
        self.assertNotIn(u"999999", text.split("\nMETRICS:\n")[1])

    def test_impossible_reading_is_dropped_for_other_brands(self):
        device = huawei_device()
        device["tables"][HW_RX]["67"] = "INTEGER: 2147483647"
        records, text, _result = self.run_script(device, brand="HUAWEI", log_level="DEBUG")
        table = values(records)
        self.assertNotIn((P + "device_ifrxpower", UP), table)
        self.assertNotIn((P + RX_STATE, UP), table)
        self.assertIn(u"光功率表里 1 行读数是 2147483647（32 位整数最大值，设备用它表示读数无效），不输出", text)
        self.assertIn(u"；另外光模块表里有 1 行读数是占位值（2147483647 ×1），没有输出", text)
        m = module()
        self.assertTrue(m.optical_reading_valid("H3C", -1391))
        self.assertFalse(m.optical_reading_valid("H3C", 2147483647))
        self.assertFalse(m.optical_reading_valid("Huawei", -1))
        self.assertTrue(m.optical_reading_valid("H3C", -1))                   # -1 只是华为的占位值
        self.assertFalse(m.optical_reading_valid("Cisco", 2147483647))

    def test_h3c_optical_oid_sets_are_alternatives(self):
        """H3C 光功率新旧两组 OID 二选一：一组有数据时另一组不算缺指标（原来每台 H3C 都报一条 METRICS_MISSING）；两组都没有才报。"""
        _records, text, _result = self.run_script(h3c_device("primary"), log_level="DEBUG")
        self.assertIn(u"metrics=33/33 missing=0 problems=0", text)
        self.assertIn(u"应输出的 33 项指标全部输出", text)
        self.assertIn(u"H3C 光功率两组 OID：新版 4 行、旧版 0 行；只有新版有数据（旧版两项指标不输出，属预期）", text)
        _records, text, _result = self.run_script(h3c_device("legacy"), log_level="DEBUG")
        self.assertIn(u"metrics=33/33 missing=0", text)
        self.assertIn(u"新版 0 行、旧版 4 行；只有旧版有数据（新版两项指标不输出，属预期）", text)
        _records, text, _result = self.run_script(h3c_device("both"), log_level="DEBUG")
        self.assertIn(u"metrics=33/33 missing=0", text)
        self.assertIn(u"新版 4 行、旧版 4 行；两组都有数据，两组指标都输出（光功率状态按新版算）", text)
        records, text, _result = self.run_script(h3c_device("none"), log_level="DEBUG")
        self.assertEqual(len(records), len(self.run_script(h3c_device("primary"))[0]))               # 没有光功率读数不影响行数
        self.assertIn(u"metrics=27/33 missing=6", text)                         # 新旧两组的光功率 4 项 + 两个光功率状态
        self.assertIn(u"[DIAGNOSIS] 1. [WARN] METRICS_MISSING", text)
        self.assertIn(u"未输出 6 项（光功率：H3C 新旧两组 OID（1.3.6.1.4.1.25506.2.70.1.1.1.9 / .12 与 "
                      u"1.3.6.1.4.1.2011.10.2.70.1.1.1.9 / .12）里，link up 的端口都没有有效读数", text)
        self.assertIn(u"H3C 光功率两组 OID：新版 0 行、旧版 0 行；两组都没有数据", text)
        m = module()
        self.assertEqual(m.missing_metrics([m.K_IF_RX, m.K_IF_TX, m.K_IF_RX_OLD, m.K_IF_TX_OLD, m.K_CPU], set([m.K_IF_RX, m.K_CPU])),
                         [m.K_IF_TX, m.K_IF_TX_OLD])                            # 接收方向有新版，旧版不算缺；发送方向两组都没有
        self.assertEqual(m.missing_metrics([m.K_IF_RX, m.K_IF_RX_OLD], set([m.K_IF_RX_OLD])), [])


# ===========================================================================
# 真机用例：H3C S10506（Comware 7，IRF 虚拟化主设备）
# 样例来自 2026-12-18 用户提供的一台真机 DEBUG 日志（脚本 0.1.5、逐行 snmpwalk，一次采集 172.7 秒）。
# 这台设备暴露了三个问题：光功率表里的 2147483647 被当成 21474836.47 dBm（状态判成「过高」）；
# 旧版 OID 的光功率表没有数据，每台 H3C 都报一条 METRICS_MISSING；32 条命令里 18 条耗时是 6 秒的整数倍多。
# ===========================================================================
S10506 = BASE / "tests/monitor-kits/fixtures/switch/h3c_s10506_comware7.json"
S10506_BAD_READING_PORTS = ("Ten-GigabitEthernet1/0/0/43", "Ten-GigabitEthernet2/0/0/43")


def s10506_device():
    return json.loads(S10506.read_text(encoding="utf-8"))


class SwitchH3CRealDeviceReplayTest(SwitchRunMixin, unittest.TestCase):
    def test_invalid_power_reading_is_not_reported(self):
        """光功率表里 2147483647 是读数无效的占位值：不输出数值、不算状态，诊断里只剩真正偏低的那一个口。"""
        records, text, result = self.run_script(s10506_device(), log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        table = values(records)
        device = s10506_device()
        for name in S10506_BAD_READING_PORTS:
            dims = port(name)
            self.assertEqual(table[(P + "device_ifoperstatus", dims)], 1.0)                      # link up
            self.assertEqual([key for (key, one) in table if one == dims and "power" in key], [])
        low = port("Ten-GigabitEthernet1/0/0/14")
        self.assertEqual((table[(P + "device_ifrxpower", low)], table[(P + "device_iftxpower", low)]), (-5.03, -13.91))
        self.assertEqual((table[(P + RX_STATE, low)], table[(P + TX_STATE, low)]), (u"normal", u"low_warning"))
        self.assertEqual((len(pick(table, P + "device_ifrxpower")), len(pick(table, P + "device_iftxpower"))), (86, 86))
        self.assertEqual((min(pick(table, P + "device_ifrxpower")), max(pick(table, P + "device_ifrxpower"))), (-5.67, -1.9))
        self.assertEqual(pick(table, P + RX_STATE), [u"normal"] * 86)
        self.assertEqual(pick(table, P + TX_STATE), [u"low_warning"] + [u"normal"] * 85)
        self.assertLess(max(value for (_key, _dims), value in table.items() if isinstance(value, (int, float))), 1e15)
        self.assertIn(u"光功率表里 4 行读数是 2147483647（32 位整数最大值，设备用它表示读数无效），不输出", text)
        self.assertIn(u"[DIAGNOSIS] 1. [WARN] OPTICAL_ABNORMAL", text)
        self.assertIn(u"症状: 1 项光功率读数不在正常范围：Ten-GigabitEthernet1/0/0/14发送偏低（-13.91 dBm）", text)
        self.assertNotIn(u"21474836", text.split("\nMETRICS:\n")[1])
        self.assertEqual(len([key for (key, _dims) in table if key == P + "device_ifoperstate" and table[(key, _dims)] == u"up"]), 163)

    def test_legacy_oid_set_is_not_a_missing_metric(self):
        """这台设备只支持新版 OID：旧版两项不输出属预期，33 项指标全部输出，不再报 METRICS_MISSING。"""
        records, text, _result = self.run_script(s10506_device(), log_level="DEBUG")
        self.assertIn(u"metrics=33/33 missing=0 problems=1", text)
        self.assertIn(u"应输出的 33 项指标全部输出", text)
        self.assertNotIn(u"METRICS_MISSING", text)
        self.assertIn(u"H3C 光功率两组 OID：新版 188 行、旧版 0 行；只有新版有数据（旧版两项指标不输出，属预期）", text)
        self.assertEqual([key for (key, _dims) in values(records) if key.endswith("_legacy")], [])

    def test_real_h3c_collection_shape(self):
        """整轮回放：220 行指标、178 个接口（163 个 link up）、40 行设备/传感器、32 条命令全部走批量遍历，速率类指标有非零值。"""
        records, text, _result = self.run_script(s10506_device(), log_level="DEBUG")
        verdict = [one for one in text.splitlines() if one.startswith(u"[VERDICT]")]
        self.assertIn(u"品牌 H3C（Comware），按设备描述判断（任务参数 brand 为空）），输出 220 行指标。", verdict[0])
        self.assertIn(u"设备/传感器 40 行；接口 178 个（发现 178 个），其中 178 行输出速率类指标；link up 163 个、非 up 15 个。", verdict[1])
        self.assertEqual(sorted(set(row["cmd"] for row in self.calls())), ["snmpbulkwalk", "snmpget"])
        self.assertEqual((len(self.calls()), len(self.walks(HC_IN))), (32, 2))
        self.assertIn(u"snmp_commands=32 ", text)
        self.assertIn(u"，没有超时重传", text)
        self.assertIn(u"本次 28 条；逐行 snmpwalk 0 条", text)
        table = values(records)
        self.assertEqual(sum(1 for (key, _dims) in table if key == P + "device_ifhcinoctets_per"), 178)
        self.assertGreater(max(value for (key, _dims), value in table.items() if key == P + "device_ifhcinoctets_per"), 0)
        self.assertEqual(len([one for one in records if one["dims"].get(D_IF)]), 178)

    @unittest.skipUnless(PYTHON2, "没有设置 KIT_TEST_PYTHON（真实 Python 2.7），跳过 py2 回放")
    def test_python2_replay_matches(self):
        device = s10506_device()
        py3 = self.run_script(device)[0]
        py2, text, result = self.run_script(device, interpreter=PYTHON2, log_level="DEBUG")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""), result.stderr)
        self.assertIn(u"python=2.", text)
        self.assertEqual(set(row["cmd"] for row in self.calls()), {"snmpbulkwalk", "snmpget"})
        self.assertEqual(strip_rates(py2), strip_rates(py3))



if __name__ == "__main__":
    unittest.main()
