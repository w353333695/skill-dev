#!/usr/local/easyops/python/bin/python
# -*- coding: utf-8 -*-
"""通用路由器 SNMP 监控采集脚本（品牌自适应；EasyOps metric_sampler，输出 JSON 数组）

支持品牌（sysDescr 自动探测，OID 复用自各品牌专属监控套件）：
- Cisco    （CISCO-PROCESS-MIB/CISCO-ENVMON-MIB/CISCO-MEMORY-POOL-MIB）
- H3C      （HH3C-OID-MIB；光模块收发光功率 25506.2.70.1.1.1，旧版本回退 2011.10.2.70.1.1.1）
- 华为     （HUAWEI-ENTITY-EXTENT-MIB；光模块收发光功率 2011.5.25.31.1.1.3.1）
- 迈普     （MAIPU-SMI 1.3.6.1.4.1.5651，CPU/内存私有标量；风扇/电源/温度无公开 OID）
- UNIS     （紫光恒越，Comware OEM——复用 H3C OID 体系）
- 其他品牌回退基础系统指标（DISMAN-EVENT + IF-MIB 通用接口指标）

统一指标（v1.1.0 完全复用品牌套件已注册的 netware 指标集，防同模型同义指标重复）：
  snmp.netware.cpu_utilization / memory_utilization / memory_used / memory_free
  fan_status / power_status / temperature_val / temperature_status
  维度：snmp.netware.*_name（cpu_name/memory_name/fan_name/power_name/temperature_name）

v1.4.0 补充（监控项与 OID 对齐 Zabbix 现网模板 Template_PBC_NET_H3C / 华为 VRP / Interfaces SNMP）：
  可达性（维度 ip）：ping_available / ping_packet_loss_pct / ping_rtt_avg_ms / snmp_available
  设备级（维度 ip）：m_uptime（运行时长，秒）/ m_stp_topchanges（累计拓扑变化次数）
  端口级（维度 ip + port_name，与已有 m_port_* 写在同一行）：
    m_port_speed_mbps（ifHighSpeed，Mbps）/ m_port_duplex_status（dot3StatsDuplexStatus）
    m_port_in_utilization / m_port_out_utilization（%）
    m_port_in_errors_rate / m_port_out_errors_rate / m_port_in_discards_rate / m_port_out_discards_rate（个/秒）
    m_port_rx_power / m_port_tx_power（dBm，仅 H3C、华为品牌输出）

v1.4.1 取值规则：m_port_duplex_status 与 m_port_rx_power / m_port_tx_power 只对 link up
（ifOperStatus=1）的端口输出。没起来的端口双工未协商、光模块发光关闭或无光，读到的是底数
（如 -36.95 dBm），不是有效值；Zabbix 的接口发现同样只认运行状态 up 的口。其余端口指标不变。

v1.4.2 端口运行状态拆成两个指标：m_port_oper_status 是状态码（数值，告警规则用的就是它），
m_port_oper_state 是对应的实际状态文本（up / down / testing / unknown / dormant / notPresent /
lowerLayerDown；标准之外的取值记 other(<码>)）。两者按端口同行输出，状态码取不到时都不输出。

v1.4.4 告警规则：一条规则两组条件策略——常规阈值（条件关系「或」，不含端口运行状态）和端口状态
（条件关系「且」：端口运行状态码发生变化 且 端口实际状态不等于 up，两个条件落在两个指标上）。采集逻辑与 v1.4.2 相同。

v1.4.6 光功率状态拆成接收、发送两个文本指标：m_port_rxpower_state（端口接收光功率状态）与
m_port_txpower_state（端口发送光功率状态），各由同一行的接收、发送光功率算出，两个方向互不影响。
档位 normal 正常 / low_warning 偏低（预警）/ low_alarm 过低（告警）/ high_warning 偏高（预警）/
high_alarm 过高（告警）。门限对收、发相同（dBm）：低于 -15 过低，-15 到 -12 偏低，-12 到 +3 正常，
+3 到 +5 偏高，高于 +5 过高；是通用值，不读取光模块自身的门限。哪个方向有读数就输出哪个方向的状态，
只对 link up 的端口输出。另有两处配套：光功率表的索引不是接口索引时（部分华为机型按端口实体编号），
经「实体索引 → 实体名 → 接口名」对应到接口；华为光功率表里读数 -1（未插光模块）的行不输出。

参数（环境变量 EASYOPS_COLLECTOR_*）：ip、port、version、community、username、auth_key、auth_protocol、
priv_key、priv_protocol；v1.4.0 新增 logLevel（默认 ERROR）、sampleInterval（默认 10 秒，0 表示不做
二次采样、不输出速率类指标）、pingCount（默认 3）、pingTimeout（默认 2 秒）。

stdout 协议：正常只输出纯 JSON 数组 [{dims, vals}]；SNMP 前置检查失败时输出 snmp_available=0 与 Ping
指标（仍是纯 JSON，供“SNMP 不可达”告警使用）；无法进入采集的异常输出 COLLECT_ERROR: + traceback，
退出码 0。logLevel=DEBUG 时按 COLLECT_ERROR: 协议输出逐步诊断（[VERDICT] / [DIAGNOSIS] / [TRACE] /
[OUTPUT] / [SUMMARY]），指标 JSON 保留在 METRICS: 之后。任何级别都不输出团体名与认证密钥；不写文件日志。

命令行：--version 输出版本号；-h/--help 输出本说明。两者都不采集。
"""
import os

ip = os.environ.get("EASYOPS_COLLECTOR_ip")
port = os.environ.get("EASYOPS_COLLECTOR_port")
version = os.environ.get("EASYOPS_COLLECTOR_version")
community = os.environ.get("EASYOPS_COLLECTOR_community")
username = os.environ.get("EASYOPS_COLLECTOR_username")
auth_key = os.environ.get("EASYOPS_COLLECTOR_auth_key")
auth_protocol = os.environ.get("EASYOPS_COLLECTOR_auth_protocol")
priv_key = os.environ.get("EASYOPS_COLLECTOR_priv_key")
priv_protocol = os.environ.get("EASYOPS_COLLECTOR_priv_protocol")
log_level = os.environ.get("EASYOPS_COLLECTOR_logLevel")
sample_interval = os.environ.get("EASYOPS_COLLECTOR_sampleInterval")
ping_count = os.environ.get("EASYOPS_COLLECTOR_pingCount")
ping_timeout = os.environ.get("EASYOPS_COLLECTOR_pingTimeout")

import subprocess
import json
import re
import logging
import sys
import threading
import time
import traceback

VERSION = "1.4.6"
PY2 = sys.version_info[0] == 2
text_type = unicode if PY2 else str

# 日志级别：默认 ERROR（生产静默）；调试用环境变量 EASYOPS_LOG_LEVEL=DEBUG（或 LOG_LEVEL）
# 打开 DEBUG 后输出：品牌探测依据/SNMP walk-get 明细/各表行数/过滤明细/最终指标——跨环境协同调试用
LOG_LEVEL = (os.environ.get("EASYOPS_LOG_LEVEL") or os.environ.get("LOG_LEVEL") or "ERROR").upper()
logging.basicConfig(level=getattr(logging, LOG_LEVEL, logging.ERROR),
                    format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("router_monitor")
logger.info("log level: %s", LOG_LEVEL)


# ============================================================================
# 文本与输出（py2 str=bytes、unicode 分离；py3 统一）
# ============================================================================
def safe_text(value):
    """bytes 按 UTF-8 解码；text 原样保留（py2 不对 unicode 做 str() 隐式 ASCII 编码）。"""
    if isinstance(value, bytes):
        for encoding in ("utf-8", "gb18030"):
            try:
                return value.decode(encoding)
            except (UnicodeDecodeError, LookupError):
                continue
        return value.decode("utf-8", "replace")
    if isinstance(value, text_type):
        return value
    if value is None:
        return ""
    if isinstance(value, BaseException) and value.args:
        # py2 的 str(异常) 对 unicode 中文消息会抛 UnicodeEncodeError，逐个参数转换
        return u" ".join(safe_text(item) for item in value.args)
    try:
        text = text_type(value)
    except Exception:
        try:
            return repr(value)
        except Exception:
            return "<unprintable>"
    return safe_text(text) if isinstance(text, bytes) else text


def write_out(text):
    """stdout 写入：py2 写 UTF-8 字节串，py3 写 str。"""
    text = safe_text(text)
    if PY2:
        if isinstance(text, text_type):
            text = text.encode("utf-8")
        sys.stdout.write(text)
    else:
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        sys.stdout.write(text)


def _jsonable(value):
    """转为可直接 json.dumps 的值：文本统一为 unicode（py2 的字节串先解码），不预先转义。"""
    if isinstance(value, bytes):
        return safe_text(value)
    if value is None or isinstance(value, (bool, text_type)):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return dict((safe_text(key), _jsonable(item)) for key, item in value.items())
    return safe_text(value)


class ConfigError(ValueError):
    """参数非法：message 说明问题，fix 给出修改方案（进入 [DIAGNOSIS]）。"""

    def __init__(self, message, fix=""):
        ValueError.__init__(self, message)
        self.fix = fix


LOG_LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40}
PROBLEM_ORDER = {"ERROR": 3, "WARN": 2, "INFO": 1}
# 诊断缓冲上限：防止超大设备把 agent 内存写爆；触顶后 OUTPUT 块截断并明确标注
DEBUG_MAX_BYTES = 16 * 1024 * 1024


class DebugLog(object):
    """诊断日志：内存缓冲，采集结束后由 main() 统一输出到 stdout（不写文件）。
    仅任务参数 logLevel=DEBUG 时启用；其他级别成功路径 stdout 保持纯 JSON。
    条目：trace（[TRACE] 中文叙事）、event（单行 [DEBUG] JSON）、block（[OUTPUT] 原文块，行首 "| "）、
    problem（[DIAGNOSIS] 症状/原因/处理）。"""

    def __init__(self, level_name="ERROR"):
        self.level = LOG_LEVELS.get((safe_text(level_name) or "ERROR").upper(), 40)
        self.enabled = self.level <= LOG_LEVELS["DEBUG"]
        self.entries = []
        self.problems = []
        self.size = 0

    def event(self, level, stage, note=None, **fields):
        """note 为面向人的叙事行（UTF-8 明文中文），输出成 [TRACE]；fields 输出成 [DEBUG] JSON 行。"""
        if not self.enabled or LOG_LEVELS.get(level, 40) < self.level:
            return
        stamp = time.strftime("%H:%M:%S")
        if note:
            self.entries.append(("trace", stamp, stage, safe_text(note)))
        entry = {"ts": stamp, "level": level, "stage": stage}
        for key in fields:
            entry[key] = _jsonable(fields[key])
        self.entries.append(("event", entry))

    def block(self, name, text):
        if not self.enabled:
            return
        text = safe_text(text)
        size = len(text.encode("utf-8"))
        if self.size + size > DEBUG_MAX_BYTES:
            text = text[:max(0, DEBUG_MAX_BYTES - self.size)] + u"\n（诊断缓冲超过 %d MB 上限，本块截断）" % (DEBUG_MAX_BYTES // (1024 * 1024))
            size = DEBUG_MAX_BYTES - self.size
        self.size += max(0, size)
        self.entries.append(("block", safe_text(name), text))

    def traceback_event(self, level, stage, marker):
        """异常日志：函数标记 + format_exc()（只打 str(e) 无法定位到行）。"""
        self.event(level, stage, error=marker, traceback=ascii_line(traceback.format_exc()))

    def command(self, title, argv, code, spent, stdout_text, stderr_text):
        """每条命令的输入与输出：argv（凭证已遮蔽）、返回码、耗时、stdout/stderr 原文。"""
        self.event("DEBUG", "command",
                   note=u"%s 返回码 %s，耗时 %.2f 秒" % (title, code, spent),
                   argv=argv, rc=code, elapsed=round(spent, 3))
        body = [u"$ " + u" ".join(safe_text(item) for item in argv),
                u"$ 返回码 %s，耗时 %.2f 秒" % (code, spent),
                stdout_text if stdout_text != "" else u"(stdout 为空)",
                u"[stderr]",
                stderr_text if stderr_text != "" else u"(空)"]
        self.block(title, u"\n".join(body))

    def problem(self, code, symptom, cause, fix, level="ERROR"):
        """登记一条诊断：看到症状即可按处理建议修改。同一问题重复出现只累计次数。"""
        symptom = safe_text(symptom)
        for item in self.problems:
            if item["code"] == code and item["symptom"] == symptom:
                item["repeat"] = item.get("repeat", 1) + 1
                return
        entry = {"level": level, "code": code, "symptom": symptom, "cause": safe_text(cause),
                 "fix": safe_text(fix), "repeat": 1}
        self.problems.append(entry)
        self.event("WARN" if level != "ERROR" else "ERROR", "problem",
                   note=u"[%s] %s：%s → 处理：%s" % (level, code, symptom, entry["fix"]),
                   code=code, symptom=symptom, cause=entry["cause"], fix=entry["fix"])

    def render(self):
        lines = []
        for entry in self.entries:
            if entry[0] == "event":
                lines.append("[DEBUG] " + json.dumps(entry[1], ensure_ascii=True))
            elif entry[0] == "trace":
                lines.append(u"[TRACE] %s %s %s" % (entry[1], entry[2], entry[3]))
            else:
                name, text = entry[1], entry[2]
                lines.append("[OUTPUT] <<< %s (%d bytes)" % (name, len(text.encode("utf-8"))))
                # 原文按 UTF-8 原样输出（中文可读）；不做 ASCII 转义
                for raw in text.replace("\r\n", "\n").split("\n"):
                    lines.append(u"| " + raw)
                lines.append("[OUTPUT] >>> %s" % name)
        return lines

    def diagnosis_lines(self):
        """按严重度排序（ERROR > WARN > INFO），同级保持出现顺序。"""
        if not self.problems:
            return [u"[DIAGNOSIS] 未发现问题。"]
        lines = []
        ordered = sorted(self.problems, key=lambda item: -PROBLEM_ORDER.get(item["level"], 0))
        for index, item in enumerate(ordered, 1):
            lines.append(u"[DIAGNOSIS] %d. [%s] %s%s" % (
                index, item["level"], item["code"], u"（本轮出现 %d 次）" % item["repeat"] if item.get("repeat", 1) > 1 else ""))
            lines.append(u"[DIAGNOSIS]    症状: %s" % item["symptom"])
            lines.append(u"[DIAGNOSIS]    原因: %s" % item["cause"])
            lines.append(u"[DIAGNOSIS]    处理: %s" % item["fix"])
        return lines


def ascii_line(text):
    """压成 ASCII 安全的单行文本（py2 用 unicode_escape 兜底，中文保留为 \\uXXXX）。"""
    text = safe_text(text)
    if PY2 and isinstance(text, text_type):
        try:
            text.encode("ascii")
        except UnicodeEncodeError:
            text = text.encode("unicode_escape").decode("ascii", "replace")
    return text.replace("\r", "\\r").replace("\n", "\\n")

OID_SYSDESCR = "1.3.6.1.2.1.1.1.0"
OID_SYSUPTIME = "1.3.6.1.2.1.1.3.0"
# IF-MIB 接口标准（全品牌通用）
OID_IF_ADMIN_STATUS = "1.3.6.1.2.1.2.2.1.7"
OID_IF_OPER_STATUS = "1.3.6.1.2.1.2.2.1.8"
OID_IF_IN_ERRORS = "1.3.6.1.2.1.2.2.1.14"
OID_IF_OUT_ERRORS = "1.3.6.1.2.1.2.2.1.20"
OID_IF_IN_DISCARDS = "1.3.6.1.2.1.2.2.1.13"
OID_IF_OUT_DISCARDS = "1.3.6.1.2.1.2.2.1.19"
OID_IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
OID_IF_IN_OCTETS = "1.3.6.1.2.1.31.1.1.1.6"     # ifHCInOctets（64 位）
OID_IF_OUT_OCTETS = "1.3.6.1.2.1.31.1.1.1.10"    # ifHCOutOctets（64 位）
OID_IF_IN_OCTETS_32 = "1.3.6.1.2.1.2.2.1.10"     # ifInOctets（32 位回退——部分设备无 HC 表）
OID_IF_OUT_OCTETS_32 = "1.3.6.1.2.1.2.2.1.16"    # ifOutOctets（32 位回退）
# ---- v1.4.0 新增（OID 与 Zabbix 现网模板一致）----
OID_SNMP_ENGINE_TIME = "1.3.6.1.6.3.10.2.1.3.0"     # snmpEngineTime（秒）——Zabbix system.uptime（H3C 模板）
OID_STP_TOP_CHANGES = "1.3.6.1.2.1.17.2.4.0"        # stpTopChanges（累计）——Zabbix stp.topchange
OID_IF_HIGHSPEED = "1.3.6.1.2.1.31.1.1.1.15"        # ifHighSpeed（Mbps）——Zabbix net.if.speed
OID_DUPLEX_STATUS = "1.3.6.1.2.1.10.7.2.1.19"       # dot3StatsDuplexStatus（1 未知/2 半双工/3 全双工）——Zabbix net.if.duplex
# 光模块收/发光功率（dBm = 原值 × 0.01；索引多数设备 = ifIndex，部分华为机型 = 端口实体的索引，见 _optical_index_map）
# ——Zabbix net.if.rx.power / net.if.tx.power；v1.4.6 的接收、发送光功率状态各由自己这一列算出
OPTICAL_POWER_SCALE = 0.01
OID_OPTICAL_RX_H3C = "1.3.6.1.4.1.25506.2.70.1.1.1.9"
OID_OPTICAL_TX_H3C = "1.3.6.1.4.1.25506.2.70.1.1.1.12"
OID_OPTICAL_RX_H3C_LEGACY = "1.3.6.1.4.1.2011.10.2.70.1.1.1.9"     # H3C 旧版本（Zabbix H3C_RX_TX_POWER_low_version）
OID_OPTICAL_TX_H3C_LEGACY = "1.3.6.1.4.1.2011.10.2.70.1.1.1.12"
OID_OPTICAL_RX_HUAWEI = "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.8"
OID_OPTICAL_TX_HUAWEI = "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.9"
OID_ENT_NAME = "1.3.6.1.2.1.47.1.1.1.1.7"   # entPhysicalName（实体名表）——光功率表按端口实体编号时靠它对应到接口

# ---- v1.4.6：光功率状态（文本），接收、发送各一个 ----
# 按收、发光功率所在的区间分档，档位名称沿用光模块数字诊断（SFF-8472 DOM）的叫法：预警提醒余量不足，告警表示已超出可用范围。
# 门限是通用值（dBm，对收、发相同）：-15 与现网 Zabbix 触发器「光口收发光功率异常(<-15dBm)」、本套件原来的光功率告警条件
# 同一口径；偏低档取距告警线 3 dB（光功率余量的经验值）；偏高、过高取 +3、+5，不把 25G、100G 多模模块的正常读数判成过高。
# 参考定义在开发目录 scripts/optical_state.py（测试核对两处一致）。
OPTICAL_LOW_ALARM = -15.0
OPTICAL_LOW_WARNING = -12.0
OPTICAL_HIGH_WARNING = 3.0
OPTICAL_HIGH_ALARM = 5.0
OPTICAL_STATE_TEXT = {u"normal": u"正常", u"low_warning": u"偏低", u"low_alarm": u"过低",
                      u"high_warning": u"偏高", u"high_alarm": u"过高"}
OPTICAL_STATE_ORDER = (u"normal", u"low_warning", u"low_alarm", u"high_warning", u"high_alarm")     # 叙述顺序：轻到重


def optical_level(power):
    """一个方向的光功率（dBm）→ 档位：normal / low_warning / low_alarm / high_warning / high_alarm；没有读数返回 None。"""
    if power is None:
        return None
    if power < OPTICAL_LOW_ALARM:
        return u"low_alarm"
    if power < OPTICAL_LOW_WARNING:
        return u"low_warning"
    if power > OPTICAL_HIGH_ALARM:
        return u"high_alarm"
    if power > OPTICAL_HIGH_WARNING:
        return u"high_warning"
    return u"normal"


def state_counts_text(counts):
    """把 {档位: 端口数} 写成「正常 6 个、偏低 1 个」，按轻到重；没有读数返回空串。"""
    return u"、".join(u"%s %d 个" % (OPTICAL_STATE_TEXT[name], counts[name]) for name in OPTICAL_STATE_ORDER if counts.get(name))


def numeric_index_key(index):
    """OID 索引排序键：各段按数值比较，非数字段按文本排在后面（py2/py3 一致，不混比 int 与 str）。"""
    return [(0, int(part)) if part.isdigit() else (1, part) for part in safe_text(index).split(".")]


def canonical_index(index):
    """表索引的规范形式：按点分段、每段去掉前导零、去掉开头的前导零段。不是数字索引时原样返回。"""
    parts = safe_text(index).split(".")
    try:
        numbers = [str(int(part)) for part in parts]
    except ValueError:
        return safe_text(index)
    while len(numbers) > 1 and numbers[0] == "0":
        numbers.pop(0)
    return ".".join(numbers)


def same_index(left, right):
    """两个表索引是不是同一个实体：点分形式相同；或者其中一个是另一个按 4 字节大端拼成的单个整数。

    同一个实体索引，设备可能打印成一个整数（16850434），也可能按字节打印成点分形式（1.1.30.2）。
    """
    one, other = canonical_index(left), canonical_index(right)
    if one == other:
        return True
    for single, dotted in ((one, other), (other, one)):
        digits = dotted.replace(".", "")
        if "." in single or not digits.isdigit():
            continue
        try:
            number = int(single)
        except ValueError:
            continue
        if number > 0xFFFFFFFF:
            continue
        packed = [(number >> shift) & 0xFF for shift in (24, 16, 8, 0)]
        while len(packed) > 1 and packed[0] == 0:
            packed.pop(0)
        if ".".join(str(part) for part in packed) == dotted:
            return True
    return False


def _table_value(table, index):
    """walk_table 结果里某个索引的数值；没有这一行或解析不出数值返回 None。"""
    if not table or index not in table:
        return None
    return _parse_value(list(table[index].values())[0])[0]

# 需要过滤的逻辑接口
FILTER_PATTERNS = ["Loopback", "InLoopBack", "NULL", "Vlan", "Management", "Mgmt", "Virtual-Template"]


# ============================================================================
# SNMP 客户端（系统 snmpwalk/snmpget 命令）
# ============================================================================
def _parse_walk_output(out):
    result = {}
    if not out:
        return result
    for line in out.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        parts = line.split("=", 1)
        oid_key = parts[0].strip().lstrip(".")
        raw = parts[1].strip()
        if oid_key.startswith("iso."):
            oid_key = "1." + oid_key[4:]
        result[oid_key] = raw
    return result


def _parse_value(raw):
    if raw is None:
        return None, u""
    raw = safe_text(raw).strip()
    if not raw:
        return None, u""
    if ":" in raw:
        typ, val = raw.split(":", 1)
        typ, val = typ.strip(), val.strip()
    else:
        typ, val = "", raw
    if typ in ("STRING", "OPAQUE"):
        return None, val.strip('"').strip()
    if typ == "Hex-STRING":
        try:
            return None, safe_text("".join(chr(int(x, 16)) for x in val.split())).strip()
        except ValueError:
            return None, val
    m = re.search(r"\((-?\d+(?:\.\d+)?)\)", val)
    if m:
        num = float(m.group(1))
        return (int(num) if num.is_integer() else num), val
    m = re.match(r"(-?\d+(?:\.\d+)?)", val)
    if m:
        num = float(m.group(1))
        return (int(num) if num.is_integer() else num), val
    return None, val


SECRET_OPTIONS = ("-c", "-A", "-X")   # net-snmp 的团体名/认证密钥/加密密钥参数，进日志一律遮蔽


def mask_argv(cmd):
    """命令行进诊断日志前遮蔽凭证：-c/-A/-X 的下一个参数替换为 ***。"""
    out, hide = [], False
    for item in cmd:
        if hide:
            out.append(u"***")
            hide = False
            continue
        out.append(safe_text(item))
        if safe_text(item) in SECRET_OPTIONS:
            hide = True
    return out


class SnmpClient(object):
    def __init__(self, ip, port, version, community, username=None, auth_key=None,
                 auth_protocol=None, priv_key=None, priv_protocol=None, debug=None):
        self.debug = debug
        self.walk_times = {}      # 各 OID 最近一次 snmpwalk 完成时刻（速率二次采样算 Δ秒）
        self.failures = []        # 返回非 0 且无数据的命令，供 [DIAGNOSIS] 汇总
        self.command_count = 0
        self.host = (ip or "127.0.0.1").strip()
        self.port = str(port or "161").strip()
        self.version = (version or "2c").strip().lower()
        self.community = community or "public"
        self.username = username
        self.auth_key = auth_key
        self.auth_protocol = auth_protocol
        self.priv_key = priv_key
        self.priv_protocol = priv_protocol

    def _base_args(self):
        args = ["-On", "-t", "6", "-r", "2"]
        if self.version == "3":
            args += ["-v", "3"]
            args += ["-u", self.username or "", "-l", "authPriv"]
            if self.auth_protocol:
                args += ["-a", self.auth_protocol, "-A", self.auth_key or ""]
            if self.priv_protocol:
                args += ["-x", self.priv_protocol, "-X", self.priv_key or ""]
        else:
            v = self.version if self.version in ("1", "2c") else "2c"
            args += ["-v", v, "-c", self.community]
        args.append(self.host + ":" + self.port)
        return args

    def _exec(self, binary, args):
        cmd = [binary] + args
        started = time.time()
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            out, err = p.communicate()
            code = p.returncode
            out_text = safe_text(out) if out else u""
            err_text = safe_text(err) if err else u""
        except OSError:
            code, out_text, err_text = 127, u"", u"snmp command not found"
        spent = time.time() - started
        self.command_count += 1
        if code != 0 and out_text.strip() == "":
            self.failures.append({"cmd": binary, "oid": safe_text(args[-1]) if args else "",
                                  "rc": code, "err": err_text.strip().splitlines()[0] if err_text.strip() else ""})
        if self.debug is not None:
            self.debug.command(u"SNMP %s %s" % (binary, safe_text(args[-1]) if args else ""),
                               mask_argv(cmd), code, spent, out_text, err_text)
        return code, out_text, err_text

    def walk(self, oid):
        code, out, err = self._exec("snmpwalk", self._base_args() + [oid])
        result = _parse_walk_output(out)
        self.walk_times[oid] = time.time()
        # 原始输出全量进 debug（跨环境调试：按原始行+解析结果定位；截断仅防超长）
        logger.debug("snmpwalk %s -> rc=%s rows=%s err=%s\nraw output:\n%s",
                     oid, code, len(result), (err or "")[:80], out[:8000] if out else "(empty)")
        if code != 0 and not result:
            logger.error("snmpwalk %s failed rc=%s: %s", oid, code, (err or "")[:200])
        return result

    def get_detail(self, oid):
        """snmpget 并返回 (原始返回串, 返回码, stderr)，供前置检查判断成败与诊断。"""
        code, out, err = self._exec("snmpget", self._base_args() + [oid])
        m = _parse_walk_output(out)
        raw = ""
        for k in m:
            raw = m[k]
        return raw, code, err

    def get(self, oid):
        code, out, err = self._exec("snmpget", self._base_args() + [oid])
        m = _parse_walk_output(out)
        logger.debug("snmpget %s -> rc=%s\nraw output:\n%s", oid, code, out[:2000] if out else "(empty)")
        for k in m:
            return m[k]
        return ""


def walk_table(client, table_oid):
    """walk 一张表，返回 {index: {suffix: value}}。
    索引=OID 尾部全段（复合索引如华为风扇 '13.1' 不截断——截尾段会跨实体撞键；
    单段索引如温度 '30' 行为不变）。"""
    rows = {}
    for full, raw in client.walk(table_oid).items():
        if full.startswith(table_oid + "."):
            suffix = full[len(table_oid) + 1:]
            rows.setdefault(suffix, {})[suffix] = raw
    return rows


def oper_state_text(code):
    """ifOperStatus 状态码 → 实际状态文本（v1.4.2）；状态码不是整数时返回 None。"""
    try:
        number = float(code)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")) or number != int(number):
        return None
    number = int(number)
    return IF_OPER_STATE_TEXT.get(number, u"other(%d)" % number)


def should_filter(ifname):
    if not ifname:
        return False
    for p in FILTER_PATTERNS:
        if p in ifname:
            return True
    return False


def safe_float(v, default=0.0):
    try:
        return float(v)
    except (ValueError, TypeError):
        return default


def compute_rate(value_a, value_b, seconds):
    """两次采样求每秒增量：返回 (速率, 跳过原因)。Δ秒<=0 或 Δ计数<0（回绕/重启）不输出、不补零。"""
    if value_a is None or value_b is None:
        return None, u"两次采样缺一次计数"
    if seconds is None or seconds <= 0:
        return None, u"两次采样间隔为 0"
    delta = float(value_b) - float(value_a)
    if delta < 0:
        return None, u"计数器回绕或设备重启（Δ计数为负）"
    return delta / float(seconds), u""


def compute_utilization(rate_bytes, speed_mbps):
    """带宽利用率(%) = 每秒字节 × 8 ÷ (ifHighSpeed × 1e6) × 100：返回 (利用率, 跳过原因)。"""
    if rate_bytes is None:
        return None, u"无流量速率"
    if speed_mbps is None or float(speed_mbps) <= 0:
        return None, u"端口速率为 0 或取不到"
    return (float(rate_bytes) * 8.0) / (float(speed_mbps) * 1000000.0) * 100.0, u""


def _count(bucket, key):
    bucket[key] = bucket.get(key, 0) + 1


# ============================================================================
# 品牌探测
# ============================================================================
VENDOR_CISCO = "cisco"
VENDOR_H3C = "h3c"
VENDOR_HUAWEI = "huawei"
VENDOR_MAIPU = "maipu"
VENDOR_UNIS = "unis"
VENDOR_GENERIC = "generic"


def detect_vendor(client, sysdescr_raw=None):
    """品牌探测。sysdescr_raw 已由前置检查取到时直接复用，避免重复 snmpget。"""
    if sysdescr_raw is None:
        sysdescr_raw = client.get(OID_SYSDESCR)
    _, sysdescr = _parse_value(sysdescr_raw)
    d = (sysdescr or u"").lower()
    logger.debug("sysDescr=%r", sysdescr)
    if "cisco" in d or "ios" in d:
        vendor = VENDOR_CISCO
    elif "huawei" in d or "vrp" in d:
        vendor = VENDOR_HUAWEI
    elif "unis" in d:
        # UNIS（紫光恒越）Comware OEM——须在 h3c/comware 之前判（UNIS sysDescr 含 comware）
        vendor = VENDOR_UNIS
    elif "h3c" in d or "comware" in d:
        vendor = VENDOR_H3C
    elif "maipu" in d or "mypower" in d or "isicos" in d:
        vendor = VENDOR_MAIPU
    else:
        vendor = VENDOR_GENERIC
    logger.info("detect vendor: %s (sysDescr=%r)", vendor, sysdescr)
    return vendor, sysdescr


# ============================================================================
# 品牌采集器
# ============================================================================
# ============================================================================
# 指标上报协议（v1.1.0）：完全复用品牌套件已注册指标（netware 指标集）
# key=snmp.netware.*，维度名=snmp.netware.*_name——防 ROUTER 模型挂多套同义指标
# ============================================================================
K_CPU = "snmp.netware.cpu_utilization"
D_CPU = "snmp.netware.cpu_name"
K_MEM_UTIL = "snmp.netware.memory_utilization"
K_MEM_USED = "snmp.netware.memory_used"
K_MEM_FREE = "snmp.netware.memory_free"
D_MEM = "snmp.netware.memory_name"
K_FAN = "snmp.netware.fan_status"
D_FAN = "snmp.netware.fan_name"
K_PWR = "snmp.netware.power_status"
D_PWR = "snmp.netware.power_name"
# 端口指标（IF-MIB 通用，全品牌一致；easyops 自有族）
K_PORT_ADMIN = "m_port_admin_status"
K_PORT_OPER = "m_port_oper_status"
K_PORT_IN_B = "m_port_in_bytes"
K_PORT_OUT_B = "m_port_out_bytes"
K_PORT_IN_ERR = "m_port_in_errors"
K_PORT_OUT_ERR = "m_port_out_errors"
K_PORT_IN_DSC = "m_port_in_discards"
K_PORT_OUT_DSC = "m_port_out_discards"
D_PORT = "port_name"
D_IP = "ip"
K_TEMP_V = "snmp.netware.temperature_val"
K_TEMP_S = "snmp.netware.temperature_status"
D_TEMP = "snmp.netware.temperature_name"
# ---- v1.4.0 新增指标（监控项与告警阈值对齐 Zabbix 现网模板）----
# 设备级标量（维度 ip）
K_SNMP_AVAILABLE = "snmp_available"
K_PING_AVAILABLE = "ping_available"
K_PING_LOSS = "ping_packet_loss_pct"
K_PING_RTT = "ping_rtt_avg_ms"
K_UPTIME = "m_uptime"
K_STP = "m_stp_topchanges"
# 端口级（维度 ip + port_name，与已有 m_port_* 同一行）
K_PORT_SPEED = "m_port_speed_mbps"
K_PORT_DUPLEX = "m_port_duplex_status"
K_PORT_IN_UTIL = "m_port_in_utilization"
K_PORT_OUT_UTIL = "m_port_out_utilization"
K_PORT_IN_ERR_RATE = "m_port_in_errors_rate"
K_PORT_OUT_ERR_RATE = "m_port_out_errors_rate"
K_PORT_IN_DSC_RATE = "m_port_in_discards_rate"
K_PORT_OUT_DSC_RATE = "m_port_out_discards_rate"
K_PORT_RX_POWER = "m_port_rx_power"
K_PORT_TX_POWER = "m_port_tx_power"
# ---- v1.4.2：端口运行状态拆成两个指标——状态码（m_port_oper_status，数值）与实际状态（m_port_oper_state，文本）----
K_PORT_OPER_STATE = "m_port_oper_state"
# ---- v1.4.6：光功率状态（文本）拆成接收、发送两个，各由同一行的光功率算出 ----
K_PORT_RX_POWER_STATE = "m_port_rxpower_state"
K_PORT_TX_POWER_STATE = "m_port_txpower_state"
STRING_METRICS = (K_PORT_OPER_STATE, K_PORT_RX_POWER_STATE, K_PORT_TX_POWER_STATE)
# IF-MIB ifOperStatus 状态码 → 实际状态文本（标准枚举名）；标准之外的取值记 other(<码>)
IF_OPER_STATE_TEXT = {1: u"up", 2: u"down", 3: u"testing", 4: u"unknown", 5: u"dormant", 6: u"notPresent",
                      7: u"lowerLayerDown"}
# 速率二次采样：(计数表名, 已有累计指标, 速率指标或 None, 利用率指标或 None, 采集时要用的 OID 或 None)
# 流量两行的 OID 留空，采集时按“64 位表有数据用 64 位表，否则用 32 位回退表”填入
RATE_SPECS = (
    ("in", K_PORT_IN_B, None, K_PORT_IN_UTIL, None),
    ("out", K_PORT_OUT_B, None, K_PORT_OUT_UTIL, None),
    ("inerr", K_PORT_IN_ERR, K_PORT_IN_ERR_RATE, None, OID_IF_IN_ERRORS),
    ("outerr", K_PORT_OUT_ERR, K_PORT_OUT_ERR_RATE, None, OID_IF_OUT_ERRORS),
    ("indsc", K_PORT_IN_DSC, K_PORT_IN_DSC_RATE, None, OID_IF_IN_DISCARDS),
    ("outdsc", K_PORT_OUT_DSC, K_PORT_OUT_DSC_RATE, None, OID_IF_OUT_DISCARDS),
)


class BaseMonitor(object):
    """基类：通用回退（无私有 OID 时无设备级指标；接口指标 IF-MIB 通用保留）"""

    def __init__(self, client):
        self.client = client
        # v1.4.0：供端口补充指标与速率二次采样复用（不改变已有指标的取值）
        self._if_names = {}
        self._if_rows = {}
        self.filtered_interfaces = []
        self.counter_oids = {}
        self.counter_times = {}
        self.optical_source = u""
        self.rate_skipped = {}
        # v1.4.6：光功率表索引 → 接口索引的对应统计、被丢掉的无效读数数、各光功率状态的端口数
        self.optical_stat = {}
        self.optical_dropped = 0
        self.optical_states = {}
        # v1.4.1：双工与光功率只对 link up 的端口输出，这里记各计数，供 DEBUG 叙事与摘要使用
        self.link_gate = {"up": 0, "not_up": 0, "duplex_skipped": 0, "optical_skipped": 0}

    def collect_system(self, ip_addr):
        return []

    def collect_fan_power(self, ip_addr):
        return [], [], []

    def collect_interfaces(self, ip_addr):
        results = []
        names = walk_table(self.client, OID_IF_NAME)
        admin = walk_table(self.client, OID_IF_ADMIN_STATUS)
        oper = walk_table(self.client, OID_IF_OPER_STATUS)
        in_oct = walk_table(self.client, OID_IF_IN_OCTETS)
        out_oct = walk_table(self.client, OID_IF_OUT_OCTETS)
        in_oid, out_oid = OID_IF_IN_OCTETS, OID_IF_OUT_OCTETS
        # 流量双轨：HC 表(64位) 空/缺行时回退 32 位 ifIn/ifOutOctets（部分 Comware/老设备无 HC 表）
        if not in_oct:
            in32 = walk_table(self.client, OID_IF_IN_OCTETS_32)
            if in32:
                logger.debug("in-octets fallback 32-bit: %d rows", len(in32))
                in_oct = in32
                in_oid = OID_IF_IN_OCTETS_32
        if not out_oct:
            out32 = walk_table(self.client, OID_IF_OUT_OCTETS_32)
            if out32:
                logger.debug("out-octets fallback 32-bit: %d rows", len(out32))
                out_oct = out32
                out_oid = OID_IF_OUT_OCTETS_32
        in_err = walk_table(self.client, OID_IF_IN_ERRORS)
        out_err = walk_table(self.client, OID_IF_OUT_ERRORS)
        in_dsc = walk_table(self.client, OID_IF_IN_DISCARDS)
        out_dsc = walk_table(self.client, OID_IF_OUT_DISCARDS)
        # v1.4.0：记下各计数表实际使用的 OID 与采样完成时刻，供速率二次采样算 Δ计数/Δ秒
        self._if_names = names
        self.counter_oids = {"in": in_oid, "out": out_oid, "inerr": OID_IF_IN_ERRORS, "outerr": OID_IF_OUT_ERRORS,
                             "indsc": OID_IF_IN_DISCARDS, "outdsc": OID_IF_OUT_DISCARDS}
        self.counter_times = dict((name, self.client.walk_times.get(oid)) for name, oid in self.counter_oids.items())
        tables = [("admin", admin), ("oper", oper), ("inoct", in_oct), ("outoct", out_oct),
                  ("inerr", in_err), ("outerr", out_err), ("indsc", in_dsc), ("outdsc", out_dsc)]
        for idx, cols in names.items():
            _, ifname = _parse_value(list(cols.values())[0])
            if should_filter(ifname):
                logger.debug("filter interface: %s", ifname)
                self.filtered_interfaces.append(safe_text(ifname))
                continue
            vals = {}
            a = admin.get(idx) and _parse_value(list(admin[idx].values())[0])[0]
            o = oper.get(idx) and _parse_value(list(oper[idx].values())[0])[0]
            if a is not None:
                vals[K_PORT_ADMIN] = float(a)
            if o is not None:
                vals[K_PORT_OPER] = float(o)
                # v1.4.2：状态码之外再输出实际状态文本（up / down / testing …）
                state_text = oper_state_text(o)
                if state_text:
                    vals[K_PORT_OPER_STATE] = state_text
            for key, tbl in ((K_PORT_IN_B, in_oct), (K_PORT_OUT_B, out_oct),
                             (K_PORT_IN_ERR, in_err), (K_PORT_OUT_ERR, out_err),
                             (K_PORT_IN_DSC, in_dsc), (K_PORT_OUT_DSC, out_dsc)):
                v = tbl.get(idx) and _parse_value(list(tbl[idx].values())[0])[0]
                if v is not None:
                    vals[key] = float(v)
            if vals:
                row = {"dims": {D_IP: ip_addr, D_PORT: ifname or ("if" + idx)}, "vals": vals}
                results.append(row)
                self._if_rows[idx] = row
        return results

    # ------------------------------------------------------------------
    # v1.4.0 新增：端口补充指标（单次采样）与速率类指标（二次采样）
    # ------------------------------------------------------------------
    # 光功率表里「未插光模块 / 该端口不支持」的读数（原值），这些行不输出；品牌子类按实测覆盖
    OPTICAL_NO_READING = ()

    def optical_pairs(self):
        """光模块收/发光功率候选 (接收 OID, 发送 OID, 来源说明)；基类无私有 OID，不采集。"""
        return ()

    def _drop_invalid_optical(self, table):
        """去掉光功率表里的无效读数（OPTICAL_NO_READING）。v1.4.6：华为云山 OS 的 S5755-H 实测未插光模块的端口回 -1。"""
        if not table or not self.OPTICAL_NO_READING:
            return table
        kept = {}
        for idx, cols in table.items():
            value = _table_value(table, idx)
            if value is not None and float(value) in self.OPTICAL_NO_READING:
                self.optical_dropped += 1
                continue
            kept[idx] = cols
        return kept

    def _optical_power(self, pairs):
        """依次尝试各组 (收, 发) OID，返回第一组有数据的表；全空返回 (None, None, "")。
        v1.4.6：先去掉无效读数，只剩无效读数的表不算「有数据」。"""
        for rx_oid, tx_oid, label in pairs:
            rx = self._drop_invalid_optical(walk_table(self.client, rx_oid))
            tx = self._drop_invalid_optical(walk_table(self.client, tx_oid))
            if rx or tx:
                return rx, tx, label
        return None, None, u""

    def _optical_index_map(self, rx, tx):
        """光功率表的索引 → 接口索引。返回 ({表索引: 接口索引}, 统计)。

        多数设备表索引就是接口索引。部分华为机型（CloudEngine S5755-H，云山 OS，2026-12-17 真机日志实证）的表索引是
        端口实体的索引（entPhysicalIndex），与接口索引是两套编号（如 25GE1/0/2 的表索引是 16850691、接口索引是个小整数），
        直接当接口索引用一行都对不上；这类设备经「实体索引 → 实体名（entPhysicalName）→ 接口名（ifName）」对应到接口。
        只有实体名类采集器（EntityBaseMonitor.entity_names）能做这一步对应。
        """
        stat = {"direct": 0, "entity": 0, "unmapped": 0, "examples": []}
        mapping, pending = {}, []
        indexes = sorted(set(list((rx or {}).keys()) + list((tx or {}).keys())), key=numeric_index_key)
        for index in indexes:
            if index in self._if_rows:
                mapping[index] = index
                stat["direct"] += 1
            else:
                pending.append(index)
        if pending and hasattr(self, "entity_names"):
            entity_names = self.entity_names()
            by_name = {}
            for if_index, row in self._if_rows.items():
                by_name.setdefault(row["dims"].get(D_PORT), []).append(if_index)
            for index in pending:
                entity = None
                for entity_index, name in entity_names.items():
                    if same_index(index, entity_index):
                        entity = name
                        break
                targets = by_name.get(entity) if entity else None
                if targets and len(targets) == 1:
                    mapping[index] = targets[0]
                    stat["entity"] += 1
                else:
                    stat["unmapped"] += 1
                    if len(stat["examples"]) < 5:
                        stat["examples"].append(u"%s（%s）" % (index, entity if entity else u"实体表里没有这个索引"))
        return mapping, stat

    def collect_interface_extra(self, ip_addr, log=None):
        """端口补充指标：端口速率(ifHighSpeed) 对所有端口输出；双工状态(dot3StatsDuplexStatus) 与光功率
        只对 link up（ifOperStatus=1）的端口输出（v1.4.1）——没起来的端口双工未协商、光模块发光关闭或
        无光，读到的是底数（如 -36.95 dBm），不是有效值；Zabbix 的接口发现同样只认运行状态 up 的口。
        返回 {接口索引: vals}，由 collect_all 合并进已有端口行。"""
        extra = {}
        if not self._if_rows:
            return extra
        speed = walk_table(self.client, OID_IF_HIGHSPEED)
        duplex = walk_table(self.client, OID_DUPLEX_STATUS)
        pairs = self.optical_pairs()
        rx = tx = None
        if pairs:
            rx, tx, self.optical_source = self._optical_power(pairs)
        gate = {"up": 0, "not_up": 0, "duplex_skipped": 0, "optical_skipped": 0}
        self.link_gate = gate
        # v1.4.6：光功率表的索引 → 接口索引（多数设备两者相同；部分华为机型的表索引是端口实体的索引，经实体名对应）
        optical_map, self.optical_stat = self._optical_index_map(rx, tx)
        optical_by_if = {}
        for index, target in optical_map.items():
            optical_by_if.setdefault(target, []).append(index)
        optical_states, abnormal = {u"接收": {}, u"发送": {}}, []
        for idx in self._if_rows:
            vals = {}
            v = speed.get(idx) and _parse_value(list(speed[idx].values())[0])[0]
            if v is not None:
                vals[K_PORT_SPEED] = safe_float(v)
            # v1.4.1：双工与光功率只对 link up 的端口输出；ifOperStatus 取不到也按非 up 处理
            oper = self._if_rows[idx]["vals"].get(K_PORT_OPER)
            link_up = oper is not None and float(oper) == 1.0
            gate["up" if link_up else "not_up"] += 1
            d = duplex.get(idx) and _parse_value(list(duplex[idx].values())[0])[0]
            if d is not None:
                if link_up:
                    vals[K_PORT_DUPLEX] = safe_float(d)
                else:
                    gate["duplex_skipped"] += 1
            if rx or tx:
                r = t = None
                for index in optical_by_if.get(idx, ()):
                    r = r if r is not None else _table_value(rx, index)
                    t = t if t is not None else _table_value(tx, index)
                if link_up:
                    rx_dbm = tx_dbm = None
                    if r is not None:
                        vals[K_PORT_RX_POWER] = rx_dbm = round(float(r) * OPTICAL_POWER_SCALE, 2)
                    if t is not None:
                        vals[K_PORT_TX_POWER] = tx_dbm = round(float(t) * OPTICAL_POWER_SCALE, 2)
                    # v1.4.6：接收、发送光功率状态各算一个，按各自的光功率所在区间分档
                    for direction, power, key in ((u"接收", rx_dbm, K_PORT_RX_POWER_STATE), (u"发送", tx_dbm, K_PORT_TX_POWER_STATE)):
                        level = optical_level(power)
                        if level is None:
                            continue
                        vals[key] = level
                        optical_states[direction][level] = optical_states[direction].get(level, 0) + 1
                        if level != u"normal" and len(abnormal) < 8:
                            abnormal.append(u"%s%s%s（%s dBm）" % (self._if_rows[idx]["dims"].get(D_PORT), direction, OPTICAL_STATE_TEXT[level], power))
                elif r is not None or t is not None:
                    gate["optical_skipped"] += 1
            if vals:
                extra[idx] = vals
        self.optical_states = optical_states
        if log is not None:
            note = u"端口补充指标：ifHighSpeed %d 行、dot3StatsDuplexStatus %d 行；link up %d 个、非 up %d 个" % (
                len(speed), len(duplex), gate["up"], gate["not_up"])
            if gate["duplex_skipped"] or gate["optical_skipped"]:
                note += u"；%d 个非 up 端口的双工、%d 个非 up 端口的光功率读数未输出（未协商/无光时的底数，不是有效值）" % (
                    gate["duplex_skipped"], gate["optical_skipped"])
            if pairs:
                if self.optical_source:
                    note += u"；光功率取自 %s（接收 %d 行、发送 %d 行）" % (self.optical_source, len(rx or {}), len(tx or {}))
                else:
                    note += u"；光功率候选 OID 全部无数据，本设备不输出光功率"
                if self.optical_dropped:
                    note += u"；光功率表里 %d 行读数是未插光模块的占位值，不输出" % self.optical_dropped
                if self.optical_stat.get("entity"):
                    note += u"；%d 行光功率读数的表索引不是接口索引，经实体名对应到接口" % self.optical_stat["entity"]
                if self.optical_stat.get("unmapped"):
                    note += u"；%d 行光功率读数对不到接口上" % self.optical_stat["unmapped"]
            log.event("DEBUG", "interface.extra", note=note, speed_rows=len(speed), duplex_rows=len(duplex),
                      optical_source=self.optical_source, optical_rx_rows=len(rx or {}), optical_tx_rows=len(tx or {}),
                      link_up_ports=gate["up"], link_not_up_ports=gate["not_up"],
                      duplex_skipped_not_up=gate["duplex_skipped"], optical_skipped_not_up=gate["optical_skipped"],
                      optical_dropped=self.optical_dropped, optical_map=dict((key, value) for key, value in self.optical_stat.items() if key != "examples"))
            # v1.4.6：接收、发送光功率状态各档的端口数；有端口不在正常范围时登记成一条诊断
            if optical_states[u"接收"] or optical_states[u"发送"]:
                total_abnormal = sum(number for counts in optical_states.values() for name, number in counts.items() if name != u"normal")
                log.event("WARN" if total_abnormal else "DEBUG", "optical.state",
                          note=u"光功率状态：接收——%s；发送——%s" % (state_counts_text(optical_states[u"接收"]) or u"无读数",
                                                           state_counts_text(optical_states[u"发送"]) or u"无读数"),
                          rx_states=dict(optical_states[u"接收"]), tx_states=dict(optical_states[u"发送"]))
                if total_abnormal:
                    log.problem("OPTICAL_ABNORMAL",
                                u"%d 项光功率读数不在正常范围：%s%s" % (total_abnormal, u"；".join(abnormal), u"…" if total_abnormal > len(abnormal) else u""),
                                u"收、发光功率落在偏低 / 过低 / 偏高 / 过高区间（门限：低于 %g 过低、低于 %g 偏低、高于 %+g 偏高、高于 %+g 过高，dBm）"
                                % (OPTICAL_LOW_ALARM, OPTICAL_LOW_WARNING, OPTICAL_HIGH_WARNING, OPTICAL_HIGH_ALARM),
                                u"偏低、过低：清洁或更换光纤跳线和光模块，检查法兰、连接是否松动；发送功率过低多为光模块故障，"
                                u"接收功率过低多为对端发送弱、线路衰减大或跳线污损；偏高、过高：核对光模块型号与对端是否匹配。"
                                u"百兆光模块的发光功率本身就低（约 -19 到 -14 dBm），被判成偏低、过低时按实际型号看待",
                                level="WARN")
        return extra

    def collect_interface_rates(self, ip_addr, log=None):
        """速率类指标（二次采样）：流量/错误/丢包的每秒增量与带宽利用率。
        调用方须在第一次采样后等待 sampleInterval 秒再调用；返回 {接口索引: vals}。"""
        rates = {}
        self.rate_skipped = {}
        if not self._if_rows or not self.counter_oids:
            return rates
        tables, times = {}, {}
        for name, _cum_key, _rate_key, _util_key, _fixed in RATE_SPECS:
            oid = self.counter_oids.get(name)
            if not oid:
                continue
            tables[name] = walk_table(self.client, oid)
            times[name] = self.client.walk_times.get(oid)
        for idx, row in self._if_rows.items():
            vals = {}
            speed = row["vals"].get(K_PORT_SPEED)
            for name, cum_key, rate_key, util_key, _fixed in RATE_SPECS:
                if name not in tables:
                    continue
                raw = tables[name].get(idx) and _parse_value(list(tables[name][idx].values())[0])[0]
                seconds = None
                if times.get(name) is not None and self.counter_times.get(name) is not None:
                    seconds = times[name] - self.counter_times[name]
                rate, reason = compute_rate(row["vals"].get(cum_key), raw, seconds)
                if rate is None:
                    _count(self.rate_skipped, reason)
                    continue
                if rate_key:
                    vals[rate_key] = round(rate, 2)
                if util_key:
                    util, reason = compute_utilization(rate, speed)
                    if util is None:
                        _count(self.rate_skipped, reason)
                    else:
                        vals[util_key] = round(util, 2)
            if vals:
                rates[idx] = vals
        if log is not None:
            gaps = u"、".join(u"%s Δ%.1f 秒" % (name, times[name] - self.counter_times[name])
                              for name in times
                              if times.get(name) is not None and self.counter_times.get(name) is not None) or u"无"
            skipped = u"；".join(u"%s ×%d" % (key, value) for key, value in sorted(self.rate_skipped.items())) or u"无"
            log.event("DEBUG", "interface.rates",
                      note=u"速率二次采样：%d 个端口输出速率类指标；采样间隔：%s；未输出原因：%s" % (len(rates), gaps, skipped),
                      ports=len(rates), skipped=self.rate_skipped)
        return rates

class CiscoMonitor(BaseMonitor):
    CPU = "1.3.6.1.4.1.9.9.109.1.1.1.1.8"
    MEM_NAME = "1.3.6.1.4.1.9.9.48.1.1.1.2"
    MEM_FREE = "1.3.6.1.4.1.9.9.48.1.1.1.6"
    MEM_USED = "1.3.6.1.4.1.9.9.48.1.1.1.5"
    TEMP_NAME = "1.3.6.1.4.1.9.9.13.1.3.1.2"
    TEMP_VAL = "1.3.6.1.4.1.9.9.13.1.3.1.3"
    TEMP_STATUS = "1.3.6.1.4.1.9.9.13.1.3.1.6"
    FAN_NAME = "1.3.6.1.4.1.9.9.13.1.4.1.2"
    FAN_STATUS = "1.3.6.1.4.1.9.9.13.1.4.1.3"
    PWR_NAME = "1.3.6.1.4.1.9.9.13.1.5.1.2"
    PWR_STATUS = "1.3.6.1.4.1.9.9.13.1.5.1.3"

    def collect_system(self, ip_addr):
        info = super(CiscoMonitor, self).collect_system(ip_addr)
        cpus = walk_table(self.client, self.CPU)
        for idx, cols in cpus.items():
            v, _ = _parse_value(list(cols.values())[0])
            if v is not None:
                info.append({"dims": {D_CPU: "cpu_%s" % idx}, "vals": {K_CPU: safe_float(v)}})
        # 内存池：每池一行，used/free/utilization 三指标，dim=池名（对齐品牌 memory_name）
        used = walk_table(self.client, self.MEM_USED)
        free = walk_table(self.client, self.MEM_FREE)
        names = walk_table(self.client, self.MEM_NAME)
        for idx, cols in used.items():
            u, _ = _parse_value(list(cols.values())[0])
            f = free.get(idx) and _parse_value(list(free[idx].values())[0])[0]
            nm = names.get(idx) and _parse_value(list(names[idx].values())[0])[1] or ("pool_" + idx)
            vals = {}
            if u is not None:
                vals[K_MEM_USED] = safe_float(u)
            if f is not None:
                vals[K_MEM_FREE] = safe_float(f)
            if u is not None and f is not None and (u + f) > 0:
                vals[K_MEM_UTIL] = round(float(u) / (float(u) + float(f)) * 100.0, 2)
            if vals:
                info.append({"dims": {D_MEM: nm}, "vals": vals})
        return info

    def collect_fan_power(self, ip_addr):
        fans, powers, temps = [], [], []
        fan_st = walk_table(self.client, self.FAN_STATUS)
        fan_nm = walk_table(self.client, self.FAN_NAME)
        for idx, cols in fan_st.items():
            v, _ = _parse_value(list(cols.values())[0])
            nm = fan_nm.get(idx) and _parse_value(list(fan_nm[idx].values())[0])[1] or ("fan_" + idx)
            fans.append({"dims": {D_FAN: nm}, "vals": {K_FAN: float(v) if v is not None else 0}})
        pwr_st = walk_table(self.client, self.PWR_STATUS)
        pwr_nm = walk_table(self.client, self.PWR_NAME)
        for idx, cols in pwr_st.items():
            v, _ = _parse_value(list(cols.values())[0])
            nm = pwr_nm.get(idx) and _parse_value(list(pwr_nm[idx].values())[0])[1] or ("power_" + idx)
            powers.append({"dims": {D_PWR: nm}, "vals": {K_PWR: float(v) if v is not None else 0}})
        tp_st = walk_table(self.client, self.TEMP_STATUS)
        tp_nm = walk_table(self.client, self.TEMP_NAME)
        tp_vl = walk_table(self.client, self.TEMP_VAL)
        for idx, cols in tp_st.items():
            v, _ = _parse_value(list(cols.values())[0])
            nm = tp_nm.get(idx) and _parse_value(list(tp_nm[idx].values())[0])[1] or ("temp_" + idx)
            tv = tp_vl.get(idx) and _parse_value(list(tp_vl[idx].values())[0])[0]
            vals = {K_TEMP_V: float(tv) if tv is not None else 0}
            if v is not None:
                vals[K_TEMP_S] = float(v)
            temps.append({"dims": {D_TEMP: nm}, "vals": vals})
        return fans, powers, temps


# ENTITY-SENSOR-MIB 标准温度表（私有 OID 无数据时兜底——UNIS Uniware 实测私有表 0 行）
OID_ENT_SENSOR_VALUE = "1.3.6.1.2.1.99.1.1.1.4"
OID_SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"   # sysObjectID——设备厂商注册树（私有 OID 全空时的诊断锚点）


class EntityBaseMonitor(BaseMonitor):
    """H3C/华为同构：ENTITY-MIB 索引 + 私有 OID 表"""

    CPU = ""
    MEM = ""
    TEMP = ""
    FAN = ""
    FAN_NAME = ""
    PWR = ""
    PWR_NAME = ""
    ENTITY_NAME = "1.3.6.1.2.1.47.1.1.1.1.7"
    _entity_names = None       # v1.4.6：实体名表缓存，见 entity_names()

    def entity_names(self):
        """实体名表 {实体索引: 名称}（entPhysicalName）。

        v1.4.6：光功率表按端口实体编号的设备要靠它把读数对应到接口。只在有光功率读数对不上接口索引时才读
        （见 BaseMonitor._optical_index_map），本轮最多读一次；设备级指标、风扇电源那两次读取保持原样。
        """
        if self._entity_names is None:
            names = {}
            for idx, cols in walk_table(self.client, self.ENTITY_NAME).items():
                name = _parse_value(list(cols.values())[0])[1]
                if name:
                    names[idx] = name
            self._entity_names = names
        return self._entity_names

    def collect_system(self, ip_addr):
        info = super(EntityBaseMonitor, self).collect_system(ip_addr)
        names = walk_table(self.client, self.ENTITY_NAME)
        cpus = walk_table(self.client, self.CPU)
        mems = walk_table(self.client, self.MEM)
        temps = walk_table(self.client, self.TEMP)
        logger.debug("entity names=%d cpus=%d mems=%d temps=%d", len(names), len(cpus), len(mems), len(temps))
        # 温度兜底：私有温度表空时走 ENTITY-SENSOR-MIB 标准表（UNIS Uniware 实测私有表 0 行）
        # 私有 OID 全空 → 企业树探测（sysObjectID 定位厂商注册树 + walk 产品树输出 OID 地图；
        # UNIS=清华紫光 10519 无公开 MIB，实测 hh3c 25506.2.6 与 99 表全 0 行——需实地摸树）
        if not temps and not cpus and not mems:
            sysoid = self.client.get(OID_SYS_OBJECT_ID)
            logger.warning("all private OIDs empty, sysObjectID=%r (vendor tree hint for next-step MIB)", sysoid)
            # sysObjectID 形如 OID: .1.3.6.1.4.1.10519.256.1.2.21 → 企业树=1.3.6.1.4.1.<ent>（10519）
            m = re.match(r"^(?:OID:\s*)?\.?(1\.3\.6\.1\.4\.1\.\d+)", (sysoid or "").strip())
            if m:
                prod_tree = m.group(1)   # 1.3.6.1.4.1.10519（企业整树，产品线自然展开）
                probe = self.client.walk(prod_tree)
                logger.warning("enterprise tree probe %s -> %d oids; sample:\n%s", prod_tree, len(probe),
                               "\n".join("%s = %s" % (k, v) for k, v in sorted(probe.items())[:200]))
                # 疑似性能/温度值过滤视图（排除接口大表；数值 5-95 的标量疑似温度/CPU/内存——跨环境定位 MIB）
                _sus = []
                for k, v in sorted(probe.items()):
                    if any(seg in k for seg in (".119.", "IfTable", "ifTable")):
                        continue
                    try:
                        num = float(str(v).split(":")[-1].strip())
                    except ValueError:
                        continue
                    if 5 <= num <= 95:
                        _sus.append("%s = %s" % (k, v))
                logger.warning("suspect perf/temp values (%d):\n%s", len(_sus), "\n".join(_sus[:100]))
        if not temps:
            sensor_vals = walk_table(self.client, OID_ENT_SENSOR_VALUE)
            for idx, cols in sensor_vals.items():
                v = _parse_value(list(cols.values())[0])[0]
                if v is not None:
                    temps[idx] = {list(cols.keys())[0]: "INTEGER: %s" % str(v)}
            logger.debug("temperature fallback ENTITY-SENSOR-MIB: %d sensors", len(temps))
        # 重名传感器去重：同名加实体 idx 后缀（H3C 多板卡同名 "Temperature Sensor" 实测）
        seen_names = {}
        # 逐实体输出（多主控/板卡各有 CPU/内存/温度）：dim=实体名（entPhysicalName），
        # 温度哨兵：65535=H3C/Comware 无传感器；0=华为/UNIS 无传感器占位（机房设备 0℃ 不现实）
        for idx, cols in names.items():
            nm = _parse_value(list(cols.values())[0])[1] or ("entity_" + idx)
            c = cpus.get(idx) and _parse_value(list(cpus[idx].values())[0])[0]
            m_ = mems.get(idx) and _parse_value(list(mems[idx].values())[0])[0]
            t = temps.get(idx) and _parse_value(list(temps[idx].values())[0])[0]
            if c:
                info.append({"dims": {D_CPU: nm}, "vals": {K_CPU: safe_float(c)}})
            if m_:
                info.append({"dims": {D_MEM: nm}, "vals": {K_MEM_UTIL: safe_float(m_)}})
            if t is not None and t not in (65535, 0):
                uniq = nm if seen_names.get(nm) is None else "%s #%s" % (nm, idx)
                seen_names[nm] = idx
                info.append({"dims": {D_TEMP: uniq}, "vals": {K_TEMP_V: safe_float(t)}})
            logger.debug("entity idx=%s name=%r cpu=%r mem=%r temp=%r", idx, nm, c, m_, t)
        # 99 表兜底的传感器可能不在 ENTITY name 表里——用 sensor idx 补
        known_idx = set(names.keys())
        for idx, cols in temps.items():
            if idx in known_idx:
                continue
            v = _parse_value(list(cols.values())[0])[0]
            if v is not None and v not in (65535, 0):
                info.append({"dims": {D_TEMP: "sensor_%s" % idx}, "vals": {K_TEMP_V: safe_float(v)}})
        return info
    def collect_fan_power(self, ip_addr):
        fans, powers = [], []
        # ENTITY 表真名池（华为 fan/power 名表实测 0 行，但 ENTITY 表有 'FAN slot 13'/'POWER 1'）
        ent_names = {}
        for idx, cols in walk_table(self.client, self.ENTITY_NAME).items():
            nm = _parse_value(list(cols.values())[0])[1]
            if nm:
                ent_names[nm] = idx
        def _resolve_name(kind, idx):
            """风扇/电源名：状态表索引首段=槽位号（华为 fan 13.1/power 1.0 实测）→
            先与 ENTITY 名模糊匹配（含 'FAN slot N'/'POWER N'），匹配不上用槽位格式。"""
            slot = str(idx).split(".")[0]
            for nm in ent_names:
                up = nm.upper()
                if kind == "FAN" and "FAN" in up and slot in nm.split():
                    return nm
                if kind == "PWR" and "POWER" in up and slot in nm.split():
                    return nm
            return "%s slot %s" % ("FAN" if kind == "FAN" else "POWER", slot)
        fan_st = walk_table(self.client, self.FAN)
        fan_nm = walk_table(self.client, self.FAN_NAME) if self.FAN_NAME else {}
        for idx, cols in fan_st.items():
            v, _ = _parse_value(list(cols.values())[0])
            nm = (fan_nm.get(idx) and _parse_value(list(fan_nm[idx].values())[0])[1]) or _resolve_name("FAN", idx)
            fans.append({"dims": {D_FAN: nm}, "vals": {K_FAN: float(v) if v is not None else 0}})
        pwr_st = walk_table(self.client, self.PWR)
        pwr_nm = walk_table(self.client, self.PWR_NAME) if self.PWR_NAME else {}
        for idx, cols in pwr_st.items():
            v, _ = _parse_value(list(cols.values())[0])
            nm = (pwr_nm.get(idx) and _parse_value(list(pwr_nm[idx].values())[0])[1]) or _resolve_name("PWR", idx)
            powers.append({"dims": {D_PWR: nm}, "vals": {K_PWR: float(v) if v is not None else 0}})
        return fans, powers, []


class H3CMonitor(EntityBaseMonitor):
    CPU = "1.3.6.1.4.1.25506.2.6.1.1.1.1.6"
    MEM = "1.3.6.1.4.1.25506.2.6.1.1.1.1.8"
    TEMP = "1.3.6.1.4.1.25506.2.6.1.1.1.1.12"
    FAN = "1.3.6.1.4.1.25506.8.35.9.1.1.1.2"
    PWR = "1.3.6.1.4.1.25506.8.35.9.1.2.1.2"

    def optical_pairs(self):
        # 先取现行 OID，整表无数据再取旧版本 OID（Zabbix 模板 H3C_RX_TX_POWER / H3C_RX_TX_POWER_low_version）
        return ((OID_OPTICAL_RX_H3C, OID_OPTICAL_TX_H3C, u"H3C 25506.2.70.1.1.1"),
                (OID_OPTICAL_RX_H3C_LEGACY, OID_OPTICAL_TX_H3C_LEGACY, u"H3C 旧版 2011.10.2.70.1.1.1"))


class HuaweiMonitor(EntityBaseMonitor):
    # 光功率表里未插光模块、该端口不支持的端口回 -1（云山 OS 的 CloudEngine S5755-H 实测），不是有效功率
    OPTICAL_NO_READING = (-1,)
    CPU = "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.5"
    MEM = "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.7"
    TEMP = "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.11"
    FAN = "1.3.6.1.4.1.2011.5.25.31.1.1.10.1.7"
    FAN_NAME = "1.3.6.1.4.1.2011.5.25.31.1.1.10.1.8"
    PWR = "1.3.6.1.4.1.2011.5.25.31.1.1.18.1.6"
    PWR_NAME = "1.3.6.1.4.1.2011.5.25.31.1.1.18.1.9"

    def optical_pairs(self):
        # Zabbix 模板 TEMP_PBC_PHY_Huawei_Switch_RX_TX_POWER
        return ((OID_OPTICAL_RX_HUAWEI, OID_OPTICAL_TX_HUAWEI, u"华为 2011.5.25.31.1.1.3.1"),)


class MaipuMonitor(BaseMonitor):
    """迈普（Maipu，MyPower OS）——CPU/内存为私有标量 OID（1.3.6.1.4.1.5651）
    风扇/电源/温度无公开 OID（如现场 MIB 有补充走 FAN/PWR 常量即可）；接口指标 IF-MIB 通用。"""

    CPU = "1.3.6.1.4.1.5651.3.20.1.1.3.5.1.10"    # CPU 当前使用率（表单行 .1）
    MEM_UTIL = "1.3.6.1.4.1.5651.3.20.1.1.1.9.0"  # 内存使用率（标量 .0）
    MEM_FREE = "1.3.6.1.4.1.5651.3.20.1.1.1.1.0"  # 空闲内存
    MEM_USED = "1.3.6.1.4.1.5651.3.20.1.1.1.5.0"  # 已用内存
    MEM_TOTAL = "1.3.6.1.4.1.5651.3.20.1.1.1.8.0" # 总内存

    def collect_system(self, ip_addr):
        info = super(MaipuMonitor, self).collect_system(ip_addr)
        # CPU：表形态（.1 结尾索引行），walk 兜底 GET 不到的场景
        cpu_v = None
        cpus = walk_table(self.client, self.CPU.rsplit(".", 1)[0])
        for idx, cols in cpus.items():
            v, _ = _parse_value(list(cols.values())[0])
            if v is not None:
                cpu_v = max(cpu_v or 0, safe_float(v))
        if cpu_v is None:
            v, _ = _parse_value(self.client.get(self.CPU + ".1"))
            if v is not None:
                cpu_v = safe_float(v)
        if cpu_v is not None:
            info.append({"dims": {D_CPU: "cpu"}, "vals": {K_CPU: cpu_v}})
        # 内存：标量 GET；使用率缺失时用 used/total 计算
        mem_v, _ = _parse_value(self.client.get(self.MEM_UTIL))
        if mem_v is None:
            u, _ = _parse_value(self.client.get(self.MEM_USED))
            t, _ = _parse_value(self.client.get(self.MEM_TOTAL))
            if u is not None and t is not None and t > 0:
                mem_v = round(float(u) / float(t) * 100.0, 2)
        if mem_v is not None:
            info.append({"dims": {D_MEM: "memory"}, "vals": {K_MEM_UTIL: mem_v}})
        return info


class UnisMonitor(EntityBaseMonitor):
    """UNIS（清华紫光 10519，Uniware=Comware OEM）——私有树布局假设为 hh3c 镜像
    （25506.2.6.1.1.1.1.x → 10519.256.2.6.1.1.1.1.x，字典序原因探测 sample 未覆盖到 .6 子树，
    待真机验证）+ 备选温度 256.2.13.1.3（实测 Gauge32: 30 疑似温度）。"""

    CPU = "1.3.6.1.4.1.10519.256.2.6.1.1.1.1.6"
    MEM = "1.3.6.1.4.1.10519.256.2.6.1.1.1.1.8"
    TEMP = "1.3.6.1.4.1.10519.256.2.6.1.1.1.1.12"
    TEMP_ALT = "1.3.6.1.4.1.10519.256.2.13.1.3"   # 备选温度（.13.1.3.<实体idx>，实测 .0=30）
    # 风扇/电源：hh3c FAN-MIB 镜像候选（25506.8.35 → 10519.256.8.35，映射规则同 CPU 表 25506.2→10519.256.2）
    FAN = "1.3.6.1.4.1.10519.256.8.35.9.1.1.1.2"
    PWR = "1.3.6.1.4.1.10519.256.8.35.9.1.2.1.2"

    def collect_fan_power(self, ip_addr):
        fans, powers, temps = super(UnisMonitor, self).collect_fan_power(ip_addr)
        if not fans and not powers:
            # 镜像候选全空 → 输出实体扩展表整表列地图（定位风扇/电源真实列，下轮日志定位）
            ext = self.client.walk("1.3.6.1.4.1.10519.256.2.6.1.1.1.1")
            logger.warning("UNIS fan/power mirror empty; entity-ext table map (%d oids):\n%s", len(ext),
                           "\n".join("%s = %s" % (k, v) for k, v in sorted(ext.items())[:60]))
        return fans, powers, temps

    def collect_system(self, ip_addr):
        info = super(UnisMonitor, self).collect_system(ip_addr)
        # 主树无温度时试备选
        if not any(K_TEMP_V in r["vals"] for r in info):
            alt = walk_table(self.client, self.TEMP_ALT)
            for idx, cols in alt.items():
                v, _ = _parse_value(list(cols.values())[0])
                if v is not None and v not in (65535, 0) and 0 < v < 200:
                    info.append({"dims": {D_TEMP: "sensor_%s" % idx}, "vals": {K_TEMP_V: safe_float(v)}})
                    logger.debug("UNIS alt temperature idx=%s val=%s", idx, v)
        return info


VENDOR_MAP = {
    VENDOR_CISCO: CiscoMonitor,
    VENDOR_H3C: H3CMonitor,
    VENDOR_HUAWEI: HuaweiMonitor,
    VENDOR_MAIPU: MaipuMonitor,
    VENDOR_UNIS: UnisMonitor,
    VENDOR_GENERIC: BaseMonitor,
}


# ============================================================================
# v1.4.0 采集编排：前置检查 → 设备/传感器 → 端口 → 补充指标 → 速率二次采样 → 可达性
# ============================================================================
VENDOR_LABEL = {VENDOR_CISCO: u"Cisco", VENDOR_H3C: u"H3C", VENDOR_HUAWEI: u"华为", VENDOR_MAIPU: u"迈普",
                VENDOR_UNIS: u"UNIS", VENDOR_GENERIC: u"通用回退"}
OPTICAL_VENDORS = (VENDOR_H3C, VENDOR_HUAWEI)
# 应输出的指标清单：[SUMMARY] 据此说明每个未输出项的原因
DEVICE_METRICS = {
    VENDOR_CISCO: (K_CPU, K_MEM_UTIL, K_MEM_USED, K_MEM_FREE, K_TEMP_V, K_TEMP_S, K_FAN, K_PWR),
    VENDOR_H3C: (K_CPU, K_MEM_UTIL, K_TEMP_V, K_FAN, K_PWR),
    VENDOR_HUAWEI: (K_CPU, K_MEM_UTIL, K_TEMP_V, K_FAN, K_PWR),
    VENDOR_MAIPU: (K_CPU, K_MEM_UTIL),
    VENDOR_UNIS: (K_CPU, K_MEM_UTIL, K_TEMP_V, K_FAN, K_PWR),
    VENDOR_GENERIC: (),
}
PORT_METRICS = (K_PORT_ADMIN, K_PORT_OPER, K_PORT_OPER_STATE, K_PORT_IN_B, K_PORT_OUT_B, K_PORT_IN_ERR, K_PORT_OUT_ERR,
                K_PORT_IN_DSC, K_PORT_OUT_DSC, K_PORT_SPEED, K_PORT_DUPLEX, K_PORT_IN_UTIL, K_PORT_OUT_UTIL,
                K_PORT_IN_ERR_RATE, K_PORT_OUT_ERR_RATE, K_PORT_IN_DSC_RATE, K_PORT_OUT_DSC_RATE)
OPTICAL_METRICS = (K_PORT_RX_POWER, K_PORT_TX_POWER, K_PORT_RX_POWER_STATE, K_PORT_TX_POWER_STATE)      # v1.4.6：光功率状态随光功率一起
SCALAR_METRICS = (K_SNMP_AVAILABLE, K_UPTIME, K_STP)
PING_METRICS = (K_PING_AVAILABLE, K_PING_LOSS, K_PING_RTT)


def expected_metrics(vendor):
    expected = list(DEVICE_METRICS.get(vendor, ())) + list(PORT_METRICS)
    if vendor in OPTICAL_VENDORS:
        expected += list(OPTICAL_METRICS)
    return expected + list(SCALAR_METRICS) + list(PING_METRICS)


_PRECHECK_ERRORS = ("no such object", "no such instance", "end of mib", "no more variables", "endofmibview")


def precheck_ok(raw, rc):
    """sysDescr 取到非空文本、且不是 No Such Object 等失败返回 → SNMP 可达。"""
    if rc != 0 or not safe_text(raw).strip():
        return False
    _value, text = _parse_value(raw)
    low = safe_text(text).lower()
    return bool(low) and not any(marker in low for marker in _PRECHECK_ERRORS)


def snmp_failure_diagnosis(raw, rc, err):
    """SNMP 前置检查失败 → (症状, 原因, 处理)。处理建议要能照着做。"""
    text = safe_text(err).strip().splitlines()
    detail = text[0] if text else safe_text(raw).strip()[:120]
    symptom = u"设备 SNMP 不可达：snmpget sysDescr 返回码 %s%s" % (rc, u"（%s）" % detail if detail else u"")
    if rc == 127:
        return (symptom,
                u"执行节点缺少 net-snmp 命令（snmpget/snmpwalk）",
                u"在执行节点安装 net-snmp 工具：RHEL/CentOS 执行 yum install -y net-snmp-utils，Debian/Ubuntu 执行 apt-get install -y snmp；装完在节点上执行 snmpget -v2c -c public 127.0.0.1 1.3.6.1.2.1.1.1.0 确认命令可用")
    low = (safe_text(err) + u" " + safe_text(raw)).lower()
    if "timeout" in low or "no response" in low:
        return (symptom,
                u"设备没有应答 SNMP 请求：IP/端口不通、IP 或端口填错、团体名（v2c）或 v3 认证参数不对、设备 ACL 未放行执行节点",
                u"①核对采集任务的设备 IP、SNMP 端口（默认 161）、SNMP 版本；②核对团体名（v2c）或 v3 用户名/认证协议/认证密钥/加密协议/加密密钥；③在执行节点手工执行 snmpget -v2c -c <团体名> <设备IP>:<端口> 1.3.6.1.2.1.1.1.0（v3 改用 -v3 -u <用户> -l authPriv -a <协议> -A <密钥> -x <协议> -X <密钥>），能返回 sysDescr 才说明参数正确；④仍超时则检查设备侧 SNMP 访问控制与中间防火墙是否放行 UDP 161")
    if any(marker in low for marker in ("unknown user", "unknown username", "authentication failure", "wrongauthentication",
                                        "unsupported security level", "privacy", "not in time window", "decryption error")):
        return (symptom,
                u"SNMPv3 认证失败：用户名、认证/加密协议或密钥与设备配置不一致",
                u"在设备上核对 SNMPv3 用户的安全级别（noAuthNoPriv/authNoPriv/authPriv）、认证协议与加密协议，把任务参数 username/auth_protocol/auth_key/priv_protocol/priv_key 改成一致；然后按上一条处理第③步的 v3 命令手工验证")
    if any(marker in low for marker in _PRECHECK_ERRORS):
        return (symptom,
                u"设备应答了，但 sysDescr（1.3.6.1.2.1.1.1.0）取不到",
                u"在执行节点对设备手工执行 snmpget -v2c -c <团体名> <设备IP>:<端口> 1.3.6.1.2.1.1.1.0 查看返回；若为 No Such Object 说明设备 SNMP 代理异常或该视图被限制，检查设备 SNMP 视图配置")
    return (symptom,
            u"snmpget 执行失败，原始错误见上方 [OUTPUT] 的 stderr",
            u"按 [OUTPUT] 中 snmpget 命令的 stderr 提示处理；常见为参数非法或执行节点权限不足，可在执行节点用 [TRACE] 里显示的命令（凭证已遮蔽，需补回）手工复现")


def parse_ping_output(text, returncode):
    """解析 iputils/busybox 的 ping 输出：返回 (丢包率%, 平均往返时延 ms)；解析不到为 None。"""
    loss_match = re.search(r"([0-9]+(?:\.[0-9]+)?)%\s*packet loss", text)
    loss = float(loss_match.group(1)) if loss_match else (0.0 if returncode == 0 else None)
    rtt = re.search(r"=\s*([0-9.]+)\s*/\s*([0-9.]+)\s*/\s*([0-9.]+)", text)
    return loss, (float(rtt.group(2)) if rtt else None)


class PingProbe(object):
    """ICMP 可达性：命令与解析沿用「主机Ping监控」（ping -n -c N -W T <ip>）。
    start() 立即返回（与 SNMP 采集并行），finish() 取结果。
    至少收到 1 个回应记 ping_available=1（与 Zabbix icmpping 一致）；全部丢包只给 ping_available=0。"""

    def __init__(self, ip_addr, count, timeout, debug=None):
        self.ip_addr = safe_text(ip_addr)
        self.count = count
        self.timeout = timeout
        self.debug = debug
        self.process = None
        self.timer = None
        self.expired = [False]
        self.error = u""
        self.command = ["ping", "-n", "-c", str(count), "-W", str(timeout), self.ip_addr]

    def _kill(self):
        if self.process is not None and self.process.poll() is None:
            self.expired[0] = True
            try:
                self.process.kill()
            except OSError:
                pass

    def start(self):
        try:
            env = dict(os.environ)
            env["LC_ALL"] = "C"      # 固定英文输出，避免本地化后丢包率/时延解析不到
            self.process = subprocess.Popen(self.command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        except (OSError, ValueError) as exc:
            self.error = u"无法启动 ping 命令：%s" % safe_text(exc)
            self.process = None
            return False
        self.timer = threading.Timer(self.count * self.timeout + 2, self._kill)
        self.timer.daemon = True
        self.timer.start()
        if self.debug is not None:
            self.debug.event("DEBUG", "ping.start",
                             note=u"已启动 Ping（与 SNMP 采集并行执行）：%s" % u" ".join(safe_text(item) for item in self.command),
                             argv=self.command)
        return True

    def finish(self):
        """返回 (指标值字典, 一句话状态)；Ping 无法执行时返回 ({}, 说明)。"""
        if self.process is None:
            note = self.error or u"ping 未启动"
            if self.debug is not None:
                self.debug.problem("PING_UNAVAILABLE", u"执行节点无法执行 ping 命令，本轮不输出 Ping 指标",
                                   u"执行节点未安装 ping，或 Agent 运行用户没有执行 ping 的权限",
                                   u"在执行节点确认 ping 命令存在（which ping）并用 Agent 运行用户手工执行 ping -c 3 <设备IP>；容器化执行节点需放开 ICMP 套接字权限。不需要 Ping 时可忽略，其余指标不受影响",
                                   level="WARN")
            return {}, note
        started = time.time()
        try:
            out, err = self.process.communicate()
            self.timer.cancel()
            rc = self.process.returncode
        except Exception:
            if self.debug is not None:
                self.debug.traceback_event("ERROR", "ping.finish", "[PingProbe.finish]")
            return {}, u"读取 ping 输出失败"
        out_text = safe_text(out) if out else u""
        err_text = safe_text(err) if err else u""
        if self.debug is not None:
            self.debug.command(u"PING %s" % self.ip_addr, [safe_text(item) for item in self.command],
                               rc, time.time() - started, out_text, err_text)
        if self.expired[0]:
            if self.debug is not None:
                self.debug.problem("PING_TIMEOUT", u"Ping 超过 %d 秒未结束，已终止" % (self.count * self.timeout + 2),
                                   u"设备不回应 ICMP，或执行节点 ping 命令行为异常",
                                   u"在执行节点手工执行 ping -c 3 -W 2 <设备IP> 看是否卡住；设备不回应即按 Ping 不可达处理", level="WARN")
            return {K_PING_AVAILABLE: 0.0}, u"Ping 超时未结束"
        loss, average = parse_ping_output(out_text + u"\n" + err_text, rc)
        if loss is None:
            if self.debug is not None:
                self.debug.problem("PING_UNPARSEABLE", u"ping 输出里没有丢包率，返回码 %s，本轮不输出 Ping 指标" % rc,
                                   u"执行节点的 ping 不是 iputils/busybox 版本，或参数不被支持",
                                   u"在执行节点手工执行 %s 查看输出格式，把结果发给开发人员适配" % u" ".join(safe_text(item) for item in self.command),
                                   level="WARN")
            return {}, u"ping 输出无法解析（返回码 %s）" % rc
        if loss >= 100.0:
            if self.debug is not None:
                self.debug.problem("PING_DOWN", u"Ping 全部丢包：执行节点到 %s 的 ICMP 不通" % self.ip_addr,
                                   u"设备宕机或重启中、设备禁用了 ICMP 应答、或执行节点到设备没有路由",
                                   u"在执行节点手工执行 ping -c 3 -W 2 %s 确认；若设备在线且 SNMP 正常，说明只是 ICMP 被禁用，可忽略 Ping 告警或在设备上放开 ICMP" % self.ip_addr,
                                   level="WARN")
            return {K_PING_AVAILABLE: 0.0}, u"Ping 全部丢包"
        values = {K_PING_AVAILABLE: 1.0, K_PING_LOSS: loss}
        if average is not None:
            values[K_PING_RTT] = round(average, 3)
        return values, u"Ping 可达（丢包 %g%%，平均时延 %s ms）" % (loss, (u"%.3f" % average) if average is not None else u"-")


def merge_vals(row, vals):
    """把补充指标并入已有端口行（同一维度 {ip, port_name} 只保留一行，避免同维度多行）。"""
    row["vals"].update(vals)


def collect_uptime(client, log=None):
    """运行时长（秒）：先取 snmpEngineTime，取不到再取 sysUpTime × 0.01。返回 (秒 或 None, 来源)。"""
    raw, rc, _err = client.get_detail(OID_SNMP_ENGINE_TIME)
    value, _ = _parse_value(raw)
    if value is not None:
        if log is not None:
            log.event("DEBUG", "uptime", note=u"运行时长取自 snmpEngineTime：%s 秒" % value, value=value, source=u"snmpEngineTime")
        return float(value), u"snmpEngineTime"
    raw, rc, _err = client.get_detail(OID_SYSUPTIME)
    value, _ = _parse_value(raw)
    if value is not None:
        seconds = round(float(value) * 0.01, 2)
        if log is not None:
            log.event("DEBUG", "uptime", note=u"snmpEngineTime 取不到，运行时长改取 sysUpTime：%s 秒" % seconds, value=seconds, source=u"sysUpTime")
        return seconds, u"sysUpTime"
    if log is not None:
        log.event("DEBUG", "uptime", note=u"snmpEngineTime 与 sysUpTime 都取不到，本轮不输出运行时长")
    return None, u""


def collect_stp(client, log=None):
    """STP 累计拓扑变化次数（stpTopChanges）；设备不支持时返回 None。"""
    raw, rc, _err = client.get_detail(OID_STP_TOP_CHANGES)
    value, _ = _parse_value(raw)
    if log is not None:
        log.event("DEBUG", "stp", note=(u"STP 累计拓扑变化次数：%s" % value) if value is not None else u"stpTopChanges 取不到（设备未启用 STP 或不支持 BRIDGE-MIB），本轮不输出", value=value)
    return float(value) if value is not None else None


def collect_all(client, ip_addr, log=None, probe=None, sample_seconds=0.0):
    """采集一轮，返回 (指标行列表, 本轮状态)。
    log：DebugLog（非 DEBUG 模式不记录）；probe：已启动的 PingProbe 或 None；
    sample_seconds>0：第一次采样后等待该秒数再对 6 张计数表二次采样，计算速率类指标。"""
    state = {"ip": ip_addr, "snmp_ok": False, "pre_rc": None, "pre_err": u"", "vendor": VENDOR_GENERIC,
             "sysdescr": u"", "monitor": u"", "interface_total": 0, "interface_filtered": 0,
             "device_rows": 0, "sensor_rows": 0, "interface_rows": 0, "speed_rows": 0, "rate_rows": 0,
             "optical_rows": 0, "uptime": None, "uptime_source": u"", "stp": None,
             "ping": {}, "ping_note": u"", "sample_seconds": sample_seconds}
    if log is not None:
        log.event("DEBUG", "snmp.precheck", note=u"前置检查：读取 sysDescr（%s），判断 SNMP 是否可达" % OID_SYSDESCR,
                  ip=ip_addr, port=client.port, version=client.version)
    pre_raw, pre_rc, pre_err = client.get_detail(OID_SYSDESCR)
    vendor, sysdescr = detect_vendor(client, pre_raw)
    snmp_ok = precheck_ok(pre_raw, pre_rc)
    state.update({"snmp_ok": snmp_ok, "pre_rc": pre_rc, "pre_err": pre_err, "vendor": vendor, "sysdescr": sysdescr})
    if log is not None:
        log.event("DEBUG", "snmp.precheck",
                  note=u"前置检查结果：SNMP %s；品牌探测 → %s（sysDescr=%s）" % (
                      u"可达" if snmp_ok else u"不可达", VENDOR_LABEL.get(vendor, vendor), safe_text(sysdescr)[:120]),
                  vendor=vendor, rc=pre_rc, snmp_ok=snmp_ok)
    info = []
    if snmp_ok:
        monitor = VENDOR_MAP.get(vendor, BaseMonitor)(client)
        logger.debug("monitor class: %s", type(monitor).__name__)
        info.extend(monitor.collect_system(ip_addr))
        logger.debug("system rows=%d", len(info))
        state["device_rows"] = len(info)
        fans, powers, temps = monitor.collect_fan_power(ip_addr)
        logger.debug("fan=%d power=%d temp=%d rows", len(fans), len(powers), len(temps))
        info.extend(fans)
        info.extend(powers)
        info.extend(temps)
        state["sensor_rows"] = len(fans) + len(powers) + len(temps)
        # 端口指标（IF-MIB 通用，m_port_* 自有族，已注册 origin/alias）
        interfaces = monitor.collect_interfaces(ip_addr)
        logger.debug("interface rows=%d", len(interfaces))
        info.extend(interfaces)
        state["monitor"] = type(monitor).__name__
        state["interface_total"] = len(monitor._if_names)
        state["interface_filtered"] = len(monitor.filtered_interfaces)
        state["interface_rows"] = len(interfaces)
        if log is not None:
            log.event("DEBUG", "collect", note=u"设备/传感器指标 %d 行；端口：发现 %d 个，按规则过滤 %d 个，输出 %d 个" % (
                state["device_rows"] + state["sensor_rows"], state["interface_total"], state["interface_filtered"], state["interface_rows"]))
            if monitor.filtered_interfaces:
                log.event("DEBUG", "collect", note=u"被过滤的逻辑接口（前 10 个）：%s" % u"、".join(monitor.filtered_interfaces[:10]),
                          filtered=monitor.filtered_interfaces[:50])
        # ---- v1.4.0：端口补充指标（速率、双工、光功率）并入已有端口行 ----
        extra = monitor.collect_interface_extra(ip_addr, log)
        state["optical_source"] = monitor.optical_source
        # v1.4.1：双工与光功率只对 link up 的端口输出，记下各计数供 [VERDICT]/[SUMMARY] 解释未输出原因
        state["link_gate"] = dict(monitor.link_gate)
        state["optical_stat"] = dict((key, value) for key, value in monitor.optical_stat.items() if key != "examples")
        state["optical_states"] = dict(monitor.optical_states)
        for idx in list(extra.keys()):
            merge_vals(monitor._if_rows[idx], extra[idx])
            if K_PORT_SPEED in extra[idx]:
                state["speed_rows"] += 1
            if K_PORT_RX_POWER in extra[idx] or K_PORT_TX_POWER in extra[idx]:
                state["optical_rows"] += 1
        uptime, uptime_source = collect_uptime(client, log)
        state["uptime"], state["uptime_source"] = uptime, uptime_source
        state["stp"] = collect_stp(client, log)
        if sample_seconds > 0:
            if log is not None:
                log.event("DEBUG", "sample.wait", note=u"等待 %g 秒后对流量/错误/丢包 6 张计数表做二次采样" % sample_seconds, seconds=sample_seconds)
            time.sleep(sample_seconds)
            rates = monitor.collect_interface_rates(ip_addr, log)
            for idx in list(rates.keys()):
                merge_vals(monitor._if_rows[idx], rates[idx])
            state["rate_rows"] = len(rates)
            state["rate_skipped"] = dict(monitor.rate_skipped)
        elif log is not None:
            log.event("DEBUG", "sample.skip", note=u"sampleInterval=0：不做二次采样，不输出带宽利用率与每秒错误/丢包")
        if log is not None:
            if state["interface_total"] == 0:
                log.problem("IF_TABLE_EMPTY", u"ifName 表（%s）0 行，未输出任何端口指标" % OID_IF_NAME,
                            u"设备 IF-MIB 不可读，或 SNMP 视图未包含接口表",
                            u"在执行节点执行 snmpwalk -v2c -c <团体名> <设备IP> 1.3.6.1.2.1.31.1.1.1.1 看是否有接口名；有输出则是视图/权限问题，需在设备上放开 IF-MIB", level="WARN")
            elif state["interface_rows"] == 0:
                log.problem("IF_ALL_FILTERED", u"发现的 %d 个接口全部被过滤（逻辑口：Loopback/Vlan/NULL 等），未输出端口指标" % state["interface_total"],
                            u"设备只有逻辑接口，或物理口名称命中了过滤关键字",
                            u"核对 [TRACE] 列出的被过滤接口名；若物理口被误过滤，把接口名发给开发人员调整过滤规则", level="WARN")
            if client.failures:
                first = client.failures[0]
                log.problem("SNMP_CMD_FAILED", u"%d 条 SNMP 命令返回非 0 且无数据（如 %s %s 返回码 %s：%s）" % (
                    len(client.failures), first["cmd"], first["oid"], first["rc"], first["err"]),
                    u"设备响应慢或部分 OID 不可达（单次超时 6 秒、重试 2 次），该命令对应的指标本轮为空",
                    u"在 [OUTPUT] 中找到对应命令看 stderr；为 Timeout 说明该表读取超时，检查设备负载与网络，或适当加大采集周期；相关指标本轮不输出、不补零", level="WARN")
    elif log is not None:
        symptom, cause, fix = snmp_failure_diagnosis(pre_raw, pre_rc, pre_err)
        log.problem("SNMP_UNREACHABLE", symptom, cause, fix)
    # 可达性与设备级标量：同一维度 {ip} 合成一行
    scalar = {K_SNMP_AVAILABLE: 1.0 if snmp_ok else 0.0}
    if snmp_ok:
        if state["uptime"] is not None:
            scalar[K_UPTIME] = state["uptime"]
        if state["stp"] is not None:
            scalar[K_STP] = state["stp"]
    if probe is not None:
        ping_values, ping_note = probe.finish()
        scalar.update(ping_values)
        state["ping"], state["ping_note"] = ping_values, ping_note
    else:
        state["ping_note"] = u"Ping 未启用"
    info.append({"dims": {D_IP: ip_addr}, "vals": scalar})
    logger.debug("collect_all total=%d rows: %s", len(info), json.dumps(info))
    return info, state


# ============================================================================
# 输出、诊断与入口
# ============================================================================
def _finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def sanitize_records(records):
    """指标值统一为有限浮点数：NaN/Inf/非数值直接丢弃，保证 JSON 可被平台解析。

    例外（v1.4.2）：STRING_METRICS 里的文本指标（端口实际状态、v1.4.6 起还有接收与发送光功率状态）保留非空字符串，其余类型丢弃。
    """
    out = []
    for row in records:
        vals = {}
        for key, value in row["vals"].items():
            if key in STRING_METRICS:
                if isinstance(value, text_type) and value.strip():
                    vals[key] = value
                continue
            number = _finite(value)
            if number is not None:
                vals[key] = number
        if vals:
            out.append({"dims": row["dims"], "vals": vals})
    return out


def _ping_text(state):
    ping = state.get("ping") or {}
    if not ping:
        return u"Ping 未执行（%s）" % (state.get("ping_note") or u"未知原因")
    if ping.get(K_PING_AVAILABLE, 0.0) < 1.0:
        return u"Ping 全部丢包"
    return state.get("ping_note") or u"Ping 可达"


def verdict_lines(state, records):
    """一眼结论：本轮成功还是失败、哪台设备、什么原因、先改什么。放在 DEBUG 输出最前面。"""
    ip_addr = safe_text(state.get("ip"))
    if not state.get("snmp_ok"):
        symptom = state.get("pre_err") or u""
        detail = safe_text(symptom).strip().splitlines()
        tail = (u"：%s" % detail[0]) if detail else u""
        return [u"[VERDICT] 采集失败：设备 %s SNMP 不可达（snmpget sysDescr 返回码 %s%s），本轮只输出 Ping 与 SNMP 可达性指标；先按 [DIAGNOSIS] 第 1 条的处理步骤排查。" % (
            ip_addr, state.get("pre_rc"), tail)]
    vendor = state.get("vendor")
    elapsed = state.get("elapsed")
    ping = state.get("ping") or {}
    if ping.get(K_PING_AVAILABLE, 1.0) < 1.0:
        head = u"[VERDICT] 采集完成但有异常：设备 %s（SNMP 可达，品牌 %s，采集器 %s）Ping 全部丢包，先看 [DIAGNOSIS] 里的 Ping 条目；其余指标输出 %d 行。" % (
            ip_addr, VENDOR_LABEL.get(vendor, vendor), state.get("monitor") or u"-", len(records))
    else:
        head = u"[VERDICT] 采集成功：设备 %s（SNMP 可达，品牌 %s，采集器 %s），输出 %d 行指标。" % (
            ip_addr, VENDOR_LABEL.get(vendor, vendor), state.get("monitor") or u"-", len(records))
    second = (u"[VERDICT] 设备/传感器 %d 行；端口 %d 个（发现 %d 个、过滤 %d 个），其中 %d 个输出速率、%d 个输出光功率；%s。" % (
        state.get("device_rows", 0) + state.get("sensor_rows", 0), state.get("interface_rows", 0),
        state.get("interface_total", 0), state.get("interface_filtered", 0), state.get("rate_rows", 0),
        state.get("optical_rows", 0), _ping_text(state)))
    optical_states = state.get("optical_states") or {}
    parts = [u"%s——%s" % (direction, state_counts_text(optical_states[direction])) for direction in (u"接收", u"发送") if optical_states.get(direction)]
    if parts:
        second += u" 光功率状态：%s。" % u"；".join(parts)
    gate = state.get("link_gate") or {}
    if gate.get("duplex_skipped") or gate.get("optical_skipped"):
        second += (u" 双工与光功率只对 link up 的端口输出：link up %d 个、非 up %d 个，%d 个非 up 端口的双工、%d 个非 up 端口的光功率读数未输出。" % (
            gate.get("up", 0), gate.get("not_up", 0), gate.get("duplex_skipped", 0), gate.get("optical_skipped", 0)))
    uptime = state.get("uptime")
    third = u"[VERDICT] 运行时长 %s；STP 累计拓扑变化 %s；二次采样间隔 %g 秒；耗时 %s。未输出项及原因见 [SUMMARY]。" % (
        (u"%s 秒（来源 %s）" % (uptime, state.get("uptime_source"))) if uptime is not None else u"取不到",
        state.get("stp") if state.get("stp") is not None else u"取不到",
        state.get("sample_seconds") or 0,
        (u"%.1f 秒" % elapsed) if elapsed is not None else u"-")
    return [head, second, third]


def _missing_reason(key, state):
    """DEBUG 摘要里解释某个指标为什么没输出。"""
    if not state.get("snmp_ok"):
        return u"SNMP 不可达，本轮未进入业务采集，见 [VERDICT]/[DIAGNOSIS]"
    if key == K_PING_AVAILABLE:
        return state.get("ping_note") or u"执行节点无法执行 ping，见 [DIAGNOSIS]"
    if key in (K_PING_LOSS, K_PING_RTT):
        return u"Ping 全部丢包：按设计只报 Ping 不可达，不输出丢包率与时延"
    if key == K_UPTIME:
        return u"设备：snmpEngineTime 与 sysUpTime 都取不到"
    if key == K_STP:
        return u"设备：stpTopChanges 取不到（未启用 STP 或不支持 BRIDGE-MIB）"
    gate = state.get("link_gate") or {}
    if key in OPTICAL_METRICS:
        optical_stat = state.get("optical_stat") or {}
        if optical_stat.get("unmapped") and not (optical_stat.get("direct") or optical_stat.get("entity")):
            return (u"光功率：光模块表有 %d 行读数，但都对不到接口上（表索引既不是接口索引，在实体名表里也找不到能对应上的端口）"
                    u"——该型号的索引方式脚本还不认识，把 [OUTPUT] 里光功率表与实体名表（%s）的输出发给开发人员"
                    % (optical_stat["unmapped"], OID_ENT_NAME))
        if not state.get("optical_source"):
            return u"光功率：光模块候选 OID 全部无数据（设备未插光模块或型号不支持）"
        if gate.get("optical_skipped"):
            return (u"光功率：只对 link up 的端口输出；%d 个 link 非 up 的端口在光模块表里有读数但未输出"
                    u"（无光时的底数，不是有效值），link up 的端口在表里没有数据（未插光模块或不是光口）" % gate["optical_skipped"])
        return u"光功率：只对 link up 的端口输出；未输出的端口 link 非 up，或在光模块表里没有数据（未插光模块或不是光口）"
    if key == K_PORT_DUPLEX:
        if gate.get("duplex_skipped"):
            return (u"双工状态：只对 link up 的端口输出；%d 个 link 非 up 的端口有读数但未输出"
                    u"（没起来的端口未协商，读数无意义），link up 的端口在设备上没有这一列" % gate["duplex_skipped"])
        return u"双工状态：只对 link up 的端口输出；未输出的端口 link 非 up，或设备缺 EtherLike-MIB dot3StatsDuplexStatus 列"
    if key in (K_PORT_IN_UTIL, K_PORT_OUT_UTIL, K_PORT_IN_ERR_RATE, K_PORT_OUT_ERR_RATE, K_PORT_IN_DSC_RATE, K_PORT_OUT_DSC_RATE):
        if not state.get("sample_seconds"):
            return u"速率类：sampleInterval=0，未做二次采样"
        if state.get("interface_rows") == 0:
            return u"端口：没有可输出的端口（接口表为空或全部被过滤）"
        return u"速率类：二次采样窗口内无法计算（端口速率为 0、计数器回绕或采样间隔为 0），明细见 [TRACE] interface.rates"
    if key in PORT_METRICS and state.get("interface_rows") == 0:
        return u"端口：没有可输出的端口（接口表为空或全部被过滤）"
    if key in PORT_METRICS:
        return u"端口：对应列在设备上无数据（IF-MIB / EtherLike-MIB 缺列）"
    if key in (K_TEMP_V, K_TEMP_S):
        return u"温度：该品牌无私有温度 OID 或设备无温度传感器（65535/0 为无传感器占位，不输出）"
    return u"设备：该品牌无私有 OID 或设备无对应部件（无数据不补零）"


def emit(records, log, state):
    """非 DEBUG：stdout 纯 JSON；DEBUG：COLLECT_ERROR: 协议 + 诊断 + METRICS: 尾部 JSON。"""
    if log is not None and log.enabled:
        # DEBUG 模式：故意按 COLLECT_ERROR: 协议输出，前端把 stdout 全文当错误正文直接展示。
        write_out("COLLECT_ERROR:\n")
        for line in verdict_lines(state, records):
            write_out(line + "\n")
        for line in log.diagnosis_lines():
            write_out(line + "\n")
        for line in log.render():
            write_out(line + "\n")
        emitted = set(key for row in records for key in row["vals"])
        expected = expected_metrics(state.get("vendor"))
        missing = [key for key in expected if key not in emitted]
        elapsed = state.get("elapsed")
        write_out(u"[SUMMARY] version=%s python=%s ip=%s vendor=%s snmp=%s records=%d metrics=%d/%d missing=%d problems=%d snmp_commands=%d elapsed=%s\n" % (
            VERSION, sys.version.split()[0], safe_text(state.get("ip")), state.get("vendor"),
            u"ok" if state.get("snmp_ok") else u"unreachable", len(records), len(emitted & set(expected)),
            len(expected), len(missing), len(log.problems), state.get("command_count") or 0,
            (u"%.1fs" % elapsed) if elapsed is not None else u"-"))
        groups = {}
        for key in missing:
            groups.setdefault(_missing_reason(key, state), []).append(key)
        if not missing:
            write_out(u"[SUMMARY] 未输出 0 项：应输出的 %d 项指标全部输出（个别端口没有某项属正常，如电口没有光功率）。\n" % len(expected))
        for reason in sorted(groups):
            write_out(u"[SUMMARY] 未输出 %d 项（%s）：%s\n" % (len(groups[reason]), reason, u", ".join(groups[reason])))
        write_out("METRICS:\n")
        write_out(json.dumps(records, ensure_ascii=True, allow_nan=False))
        write_out("\n")
    else:
        write_out(json.dumps(records, ensure_ascii=True, allow_nan=False))
        write_out("\n")


def _int_param(raw, name, default, low, high, fix):
    text = safe_text(raw).strip()
    if text == "" or text.lower() in ("null", "none", "undefined", "<nil>"):
        return default
    try:
        value = int(text)
    except ValueError:
        raise ConfigError(u"任务参数 %s 必须是整数，当前值“%s”" % (name, text), fix)
    if value < low or value > high:
        raise ConfigError(u"任务参数 %s 必须在 %d 到 %d 之间，当前值 %d" % (name, low, high, value), fix)
    return value


def build_config():
    """校验任务参数，返回 (设备IP, 端口, 二次采样间隔秒, Ping 次数, Ping 单次超时秒)。"""
    ip_addr = safe_text(ip).strip()
    if not ip_addr or ip_addr.lower() in ("null", "none", "undefined", "<nil>") or ip_addr.startswith("$."):
        raise ConfigError(u"缺少有效的设备 IP（当前值“%s”）" % ip_addr,
                          u"检查采集任务的目标实例是否维护了 IP；任务参数 ip 的动态取值应为 $.ip，或改成具体设备地址")
    port_num = _int_param(port, "port", 161, 1, 65535,
                          u"把任务参数 port 改成 1~65535 的整数（动态取值应为 $.snmpPort），留空则默认 161")
    sample_seconds = _int_param(sample_interval, "sampleInterval", 10, 0, 300,
                                u"把任务参数 sampleInterval 改成 0~300 的整数秒；0 表示不做二次采样、不输出速率类指标")
    ping_times = _int_param(ping_count, "pingCount", 3, 1, 10, u"把任务参数 pingCount 改成 1~10 的整数")
    ping_wait = _int_param(ping_timeout, "pingTimeout", 2, 1, 30, u"把任务参数 pingTimeout 改成 1~30 的整数秒")
    return ip_addr, port_num, float(sample_seconds), ping_times, ping_wait


def _fatal(log, exc, fix=None):
    """顶层致命错误：COLLECT_ERROR: + traceback + 已缓冲诊断 + 处理建议；退出码保持 0（前端才能看到正文）。"""
    try:
        write_out("COLLECT_ERROR:\n")
        # 日志纪律：函数标记 + 完整 traceback（只打 str(e) 无法定位到函数与行）
        write_out("[ERROR] [main] collection aborted: %s: %s\n" % (type(exc).__name__, ascii_line(exc)))
        write_out(traceback.format_exc())
        if log is not None:
            if fix is None:
                fix = (u"把任务参数 logLevel 设为 DEBUG 重新采集并把本段输出发给开发人员；常见原因：参数非法、"
                       u"执行节点缺少 net-snmp 或 Python 标准库权限、Agent 运行环境异常。逐条核对上方 traceback 最后一个 \"File\" 行对应的函数名")
            if isinstance(exc, ConfigError):
                symptom = u"参数配置错误：%s" % safe_text(exc)
                cause = u"采集任务参数不满足约束"
            else:
                symptom = u"采集脚本异常终止：%s: %s" % (type(exc).__name__, safe_text(exc))
                cause = u"脚本运行时错误，位置见 traceback 末行"
            log.problem("FATAL", symptom, cause, fix)
            for line in log.diagnosis_lines():
                write_out(line + "\n")
            if log.enabled:
                for line in log.render():
                    write_out(line + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if "--version" in args:
        write_out(VERSION + "\n")
        return 0
    if "-h" in args or "--help" in args:
        write_out(safe_text(__doc__).strip() + "\n")
        return 0
    log = None
    started = time.time()
    try:
        log = DebugLog(log_level)
        log.event("DEBUG", "run.start", version=VERSION, python=sys.version.split()[0], platform=sys.platform, pid=os.getpid())
        ip_addr, port_num, sample_seconds, ping_times, ping_wait = build_config()
        log.event("DEBUG", "config",
                  note=u"参数：ip=%s，端口=%s，SNMP 版本=%s，二次采样间隔=%g 秒，Ping %d 次（单次超时 %d 秒），日志级别=%s" % (
                      ip_addr, port_num, safe_text(version) or u"2c", sample_seconds, ping_times, ping_wait,
                      safe_text(log_level).upper() or u"ERROR"),
                  ip=ip_addr, port=port_num, version=safe_text(version) or u"2c", sampleInterval=sample_seconds,
                  pingCount=ping_times, pingTimeout=ping_wait,
                  community=(u"已配置（%d 个字符，不显示）" % len(safe_text(community))) if community else u"未配置（按 public 尝试）",
                  auth_key=(u"已配置（%d 个字符，不显示）" % len(safe_text(auth_key))) if auth_key else u"未配置",
                  priv_key=(u"已配置（%d 个字符，不显示）" % len(safe_text(priv_key))) if priv_key else u"未配置")
        client = SnmpClient(
            ip=ip_addr, port=port_num, version=version, community=community,
            username=username if username else None, auth_key=auth_key if auth_key else None,
            auth_protocol=auth_protocol if auth_protocol else None,
            priv_key=priv_key if priv_key else None, priv_protocol=priv_protocol if priv_protocol else None,
            debug=log,
        )
        probe = PingProbe(ip_addr, ping_times, ping_wait, log)
        probe.start()
        records, state = collect_all(client, ip_addr, log=log, probe=probe, sample_seconds=sample_seconds)
        state["elapsed"] = time.time() - started
        state["command_count"] = client.command_count
        emit(sanitize_records(records), log, state)
    except SystemExit:
        raise
    except ConfigError as exc:
        _fatal(log, exc, fix=exc.fix)
    except Exception as exc:
        _fatal(log, exc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
