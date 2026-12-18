# -*- coding: utf-8 -*-
"""光纤交换机监控 1.0.24：SFP 光功率状态（文本，接收、发射各一个）离线回归。

覆盖：状态由 Brocade 分支 SFP 表的接收、发射光功率（原值单位 0.1 dBm）各算各的；只对在线端口输出；
FC 门限（偏低 -10、过低 -15 dBm）与包内「SFP 接收光功率」告警条件对齐；脚本内嵌的门限、分档函数与共用的
参考定义 scripts/optical_state.py（FC_THRESHOLDS）一致；指标定义文件里两项的定义、说明；
有读数不在正常范围时 DEBUG 的 [DIAGNOSIS] 与 [VERDICT]；构建脚本的指标同步是幂等的。全部离线，不连接任何设备。

运行（任意目录）:
  python3 -m unittest discover -s tests/monitor-kits -p 'test_fc_sfp_power_state.py'
"""
import importlib.util
import json
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve()
DEVELOPMENT = HERE.parents[2]
SOURCE = DEVELOPMENT / "monitor-kits/fc-switch-monitoring/src/光纤交换机监控.py"
KIT = SOURCE.parents[1]
REFERENCE = DEVELOPMENT / "scripts/optical_state.py"

SFP_TABLE = "1.3.6.1.4.1.1588.2.1.1.1.28.1.1"       # Brocade swSfpTable（SW-MIB）；列 OID = 表 OID + "." + 列号
RX, TX = "m_sfp_rxpower_state", "m_sfp_txpower_state"
TEXT_METRICS = {"m_port_oper_state", "m_if_oper_state", RX, TX}


def runtime():
    namespace = {"__name__": "fc_sfp_power_state_test"}
    exec(compile(SOURCE.read_bytes(), str(SOURCE), "exec"), namespace)
    return namespace


def load_reference():
    spec = importlib.util.spec_from_file_location("optical_state_reference", REFERENCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FCSfpPowerStateTests(unittest.TestCase):
    def setUp(self):
        self.module = runtime()

    def ordered(self, items):
        return self.module["OrderedDict"](items)

    def collect_sfp(self, rx, tx, online):
        """离线回放 BrocadeMonitor.collect_sfp。SFP 表三个端口（索引 <WWN>.1、.2、.3；桩里没有端口名列，
        端口名回落成索引的末段 1、2、3）；rx、tx 是 {端口索引: 原值}（单位 0.1 dBm，"NA" 表示这个方向没有读数）；
        online 是 {端口索引: 是否在线}。返回 (行, 日志)。"""
        monitor_class = self.module["BrocadeMonitor"]
        monitor = monitor_class.__new__(monitor_class)
        table = {
            SFP_TABLE + ".1": self.ordered([("10.00.50.6.1", 41), ("10.00.50.6.2", 42), ("10.00.50.6.3", 45)]),
            SFP_TABLE + ".4": self.ordered(rx),
            SFP_TABLE + ".5": self.ordered(tx),
        }
        log = self.module["DebugLog"]("DEBUG")
        log.state = {}
        monitor.snmp = mock.Mock()
        monitor.snmp.log = log
        monitor.snmp.walk.side_effect = lambda oid: table.get(oid, {})
        monitor._port_online = online                                  # collect_port_status 已经采到的端口在线表
        return monitor.collect_sfp("192.0.2.10"), log

    def rows_by_port(self, rows):
        return dict((row["dims"]["port_name"], row["vals"]) for row in rows)

    def test_state_follows_each_direction_of_power(self):
        """接收、发射光功率状态各由同一行的光功率算出（原值 ÷ 10 换算成 dBm），两个方向互不影响。"""
        # (接收原值, 发射原值, 期望接收状态, 期望发射状态)；原值单位 0.1 dBm
        for rx, tx, rx_state, tx_state in ((-32, -37, u"normal", u"normal"),        # -3.2、-3.7 dBm
                                           (-105, -37, u"low_warning", u"normal"),   # -10.5 dBm：偏低（与接收光功率告警的提示线对齐）
                                           (-155, -37, u"low_alarm", u"normal"),     # -15.5 dBm：过低（与严重线对齐）
                                           (-32, -160, u"normal", u"low_alarm"),
                                           (35, -37, u"high_warning", u"normal"),   # +3.5 dBm
                                           (35, 60, u"high_warning", u"high_alarm"),
                                           (-100, -37, u"normal", u"normal"),       # 等于 -10 dBm 归正常
                                           (-150, -150, u"low_warning", u"low_warning"),   # 等于 -15 dBm 归偏低
                                           ("NA", -37, None, u"normal"),           # 接收方向没有读数：只有发射状态
                                           (-32, "NA", u"normal", None)):
            rows, _log = self.collect_sfp({"10.00.50.6.1": rx}, {"10.00.50.6.1": tx}, {"1": True})
            vals = self.rows_by_port(rows)["1"]
            self.assertEqual(vals.get(RX), rx_state, (rx, tx))
            self.assertEqual(vals.get(TX), tx_state, (rx, tx))
            # 光功率数值本身不变：仍是原值（单位 0.1 dBm）
            self.assertEqual(vals.get("m_sfp_rx_power"), None if rx == "NA" else float(rx))
            self.assertEqual(vals.get("m_sfp_tx_power"), None if tx == "NA" else float(tx))

    def test_state_is_only_output_for_online_ports(self):
        """只对在线端口输出：不在线的端口即使读数很低也不输出光功率和状态（没起来时读到的不是有效值）；
        端口状态表里找不到的端口按原样输出（与光功率数值的范围一致）。"""
        rx = {"10.00.50.6.1": -155, "10.00.50.6.2": -37, "10.00.50.6.3": -155}
        tx = {"10.00.50.6.1": -155, "10.00.50.6.2": -37, "10.00.50.6.3": -155}
        rows, _log = self.collect_sfp(rx, tx, {"1": True, "3": False})       # 端口 2 不在状态表里
        by_port = self.rows_by_port(rows)
        self.assertEqual((by_port["1"][RX], by_port["1"][TX]), (u"low_alarm", u"low_alarm"))
        self.assertEqual((by_port["2"][RX], by_port["2"][TX]), (u"normal", u"normal"))
        self.assertEqual([key for key in by_port["3"] if "power" in key], [])
        self.assertEqual(by_port["3"], {"m_sfp_temperature": 45.0})

    def test_thresholds_follow_the_alert_rule_of_this_kit(self):
        """FC 门限：偏低 -10、过低 -15 dBm，与包内「SFP 接收光功率」告警条件（原值 -100 提示、-150 严重）对齐；
        高侧 +3 / +5 与以太网口相同。参考定义 scripts/optical_state.py 的 FC_THRESHOLDS 是同一组数字。"""
        m = self.module
        self.assertEqual((m["OPTICAL_LOW_ALARM"], m["OPTICAL_LOW_WARNING"], m["OPTICAL_HIGH_WARNING"], m["OPTICAL_HIGH_ALARM"]),
                         (-15.0, -10.0, 3.0, 5.0))
        self.assertEqual(m["SFP_POWER_SCALE"], 0.1)
        reference = load_reference()
        self.assertEqual(reference.FC_THRESHOLDS, {"low_alarm": m["OPTICAL_LOW_ALARM"], "low_warning": m["OPTICAL_LOW_WARNING"],
                                                  "high_warning": m["OPTICAL_HIGH_WARNING"], "high_alarm": m["OPTICAL_HIGH_ALARM"]})
        self.assertEqual((reference.ORDER, reference.TEXT), (m["OPTICAL_STATE_ORDER"], m["OPTICAL_STATE_TEXT"]))
        level = m["optical_level"]
        self.assertEqual([level(value) for value in (-40.0, -15.01, -15.0, -10.01, -10.0, 0.0, 3.0, 3.01, 5.0, 5.01)],
                         [u"low_alarm", u"low_alarm", u"low_warning", u"low_warning", u"normal", u"normal", u"normal",
                          u"high_warning", u"high_warning", u"high_alarm"])
        self.assertIsNone(level(None))
        self.assertEqual(m["state_counts_text"]({}), u"")
        self.assertEqual(m["state_counts_text"]({"low_alarm": 1, "normal": 5}), u"正常 5 个、过低 1 个")      # 轻到重
        grid = [None] + [round(-45 + 0.25 * step, 2) for step in range(0, 241)]          # -45 到 +15，步长 0.25
        for power in grid:
            self.assertEqual(level(power), reference.level(power, reference.FC_THRESHOLDS), power)
            # 以太网口的偏低线是 -12、光纤通道口是 -10：-12 到 -10 之间两组门限的档位不同（正常 / 偏低），其余区间相同
            if power is None or not (-12 <= power < -10):
                self.assertEqual(level(power), reference.level(power), power)

    def test_metric_definitions(self):
        """两项的指标定义紧跟在 m_sfp_rx_power 之后，维度、指标集与它相同；数据类型是文本；说明取自参考定义。"""
        origins = json.loads((KIT / "origin_metric.json").read_text(encoding="utf-8"))
        aliases = json.loads((KIT / "alias_metric.json").read_text(encoding="utf-8"))
        keys = [item["key"] for item in origins]
        at = keys.index("m_sfp_rx_power")
        self.assertEqual(keys[at + 1:at + 3], [RX, TX])
        self.assertEqual(keys, [item["name"] for item in aliases])                    # 两个文件逐项对齐
        reference = load_reference()
        origin = dict((item["key"], item) for item in origins)
        alias = dict((item["name"], item) for item in aliases)
        for key, display, direction, label, caveat in (
                (RX, u"接收光功率状态", "rx", u"接收光功率",
                 u"长距模块（LWL、ELWL）的接收灵敏度可能低于 -15 dBm，正常的接收读数也会被判成过低"),
                (TX, u"发射光功率状态", "tx", u"发射光功率",
                 u"偏高、过高的门限没有实测依据，被判成偏高、过高时按光模块规格书核对")):
            self.assertEqual((origin[key]["dataType"], origin[key]["labels"], origin[key]["tagDefine"]),
                             ("string", origin["m_sfp_rx_power"]["labels"], origin["m_sfp_rx_power"]["tagDefine"]))
            row = alias[key]
            self.assertEqual((row["dataType"], row["displayName"], row["originalMetrics"], row["type"], row["unit"]),
                             ("string", display, [key], "normal", ""))
            self.assertEqual((row["objectId"], row["metricSet"], row["dims"]),
                             (alias["m_sfp_rx_power"]["objectId"], alias["m_sfp_rx_power"]["metricSet"], alias["m_sfp_rx_power"]["dims"]))
            self.assertEqual(row["description"],
                             reference.description(direction, label, reference.FC_THRESHOLDS, scope=u"在线端口", caveat=caveat))
            kind = u"接收" if direction == "rx" else u"发送"
            for needle in (u"低于 -10 dBm", u"低于 -15 dBm", u"高于 +3 dBm", u"高于 +5 dBm", u"只对在线端口", u"有%s读数" % kind):
                self.assertIn(needle, row["description"], (key, needle))
            self.assertNotIn(u"百兆光模块", row["description"])                     # 那是以太网口的误判提示
            self.assertNotIn(u"link up", row["description"])
        self.assertEqual(set(self.module["STRING_METRICS"]), TEXT_METRICS)
        self.assertIn(RX, self.module["EXPECTED_METRICS"])
        self.assertIn(TX, self.module["EXPECTED_METRICS"])

    def test_abnormal_power_is_reported_in_debug(self):
        """有读数不在正常范围：DEBUG 的 [DIAGNOSIS] 列出端口、哪个方向、档位、换算后的读数和处理建议；
        [VERDICT] 写接收、发射各档各有几个端口；都在正常范围时不登记诊断。"""
        rows, log = self.collect_sfp({"10.00.50.6.1": -160, "10.00.50.6.3": -155}, {"10.00.50.6.1": -105, "10.00.50.6.3": -155},
                                     {"1": True, "3": False})
        self.assertEqual(len(rows), 3)
        self.assertEqual(log.state.get("sfp_power_states"), {u"接收": {"low_alarm": 1}, u"发射": {"low_warning": 1}})
        problems = log.problems
        self.assertEqual([item["code"] for item in problems], ["SFP_POWER_ABNORMAL"])
        self.assertEqual(problems[0]["level"], "WARN")
        self.assertEqual(problems[0]["symptom"],
                         u"2 项 SFP 光功率读数不在正常范围：1接收过低（-16 dBm）；1发射偏低（-10.5 dBm）")
        self.assertIn(u"低于 -15 过低、低于 -10 偏低、高于 +3 偏高、高于 +5 过高，dBm", problems[0]["cause"])
        self.assertIn(u"清洁或更换光纤跳线和光模块", problems[0]["fix"])
        self.assertIn(u"长距模块的接收灵敏度可能低于 -15 dBm", problems[0]["fix"])
        trace = [entry[3] for entry in log.entries if entry[0] == "trace" and entry[2] == "sfp.brocade"]
        self.assertEqual(len(trace), 1)
        self.assertIn(u"光功率状态：接收——过低 1 个；发射——偏低 1 个", trace[0])
        verdict = u"".join(self.module["verdict_lines"](rows, log.state, []))
        self.assertIn(u"[VERDICT] SFP 光功率状态：接收——过低 1 个；发射——偏低 1 个。", verdict)
        self.assertIn(u"[VERDICT] SFP 收/发光功率只对在线端口输出：1 个非在线端口的读数未输出", verdict)
        # 都在正常范围：没有诊断条目，结论行仍写各档的端口数
        _rows, log = self.collect_sfp({"10.00.50.6.1": -32}, {"10.00.50.6.1": -37}, {"1": True})
        self.assertEqual(log.problems, [])
        self.assertEqual(log.state.get("sfp_power_states"), {u"接收": {"normal": 1}, u"发射": {"normal": 1}})
        self.assertIn(u"[VERDICT] SFP 光功率状态：接收——正常 1 个；发射——正常 1 个。",
                      u"".join(self.module["verdict_lines"](_rows, log.state, [])))
        # 一个方向没有读数：结论行只写有读数的那个方向
        _rows, log = self.collect_sfp({"10.00.50.6.1": -32}, {}, {"1": True})
        verdict = [line for line in self.module["verdict_lines"](_rows, log.state, []) if u"光功率状态" in line]
        self.assertEqual(verdict, [u"[VERDICT] SFP 光功率状态：接收——正常 1 个。"])

    def test_missing_state_is_explained(self):
        """指标没有输出时 DEBUG 摘要里的原因：只在 Brocade 分支计算（Cisco MDS 分支光功率的单位没有验证）。"""
        reason = self.module["_missing_reason"]
        self.assertIn(u"只在 Brocade 分支计算", reason(RX, {}))
        self.assertIn(u"Cisco MDS 分支光功率读数的单位没有验证", reason(TX, {"sfp_power_skipped": 3}))
        self.assertIn(u"只对在线端口输出", reason("m_sfp_rx_power", {"sfp_power_skipped": 3}))   # 光功率数值的原因不变

    def test_build_script_writes_the_two_metrics_idempotently(self):
        """构建脚本的同步函数：重复运行不重复追加，指标定义文件的其它条目不变。"""
        spec = importlib.util.spec_from_file_location("build_fc_switch_monitor_kit", DEVELOPMENT / "scripts/build_fc_switch_monitor_kit.py")
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        self.assertEqual([item[0] for item in build.SFP_STATE_METRICS], [RX, TX])
        before = [(name, (KIT / name).read_text(encoding="utf-8")) for name in build.METRIC_FILES]
        self.assertEqual(build.sync_sfp_state_metrics(), (55, 55))
        for name, text in before:
            self.assertEqual((KIT / name).read_text(encoding="utf-8"), text, name)        # 已经是构建后的内容：再跑一遍逐字节不变


if __name__ == "__main__":
    unittest.main()
