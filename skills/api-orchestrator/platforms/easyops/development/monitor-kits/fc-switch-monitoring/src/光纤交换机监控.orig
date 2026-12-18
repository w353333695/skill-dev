#!/usr/local/easyops/python/bin/python
# -*- coding: utf-8 -*-
"""光纤交换机SNMP监控采集脚本

支持品牌自动探测和采集：
- Brocade/博科（SW-MIB）
- Cisco MDS（CISCO-FC-FE-MIB）
- 华为SNS（华为私有OID / Brocade OEM）
- 其他品牌回退 FCMGMT-MIB

1.0.18 起对齐 Zabbix 现网，另采集：ICMP Ping 可达性/丢包率/时延、SNMP 可达性、
传感器温度与风扇转速、IF-MIB 光纤通道接口的流量/错误/丢包/速率/状态，以及一次采集内
二次采样算出的带宽利用率与错误率。

1.0.20 取值规则：Brocade 分支的 SFP 接收/发送光功率只对在线端口输出——端口没起来时
模块发光关闭或无光，读到的是底数，不是有效值；传感器温度/转速不取 65535（无传感器占位值）。

1.0.21 运行状态拆成两个指标（状态码 + 实际状态文本，按端口同行输出，状态取不到时都不输出）：
- FC 端口 m_port_oper_status（状态，数值，沿用已有映射）+ m_port_oper_state（文本）：Brocade 为 online /
  offline / testing / faulty / unknown，Cisco MDS 为 up / down / testing / unknown …，华为与 FCMGMT 为
  ready / warning / failure / unused / unknown；
- IF-MIB 接口 m_if_oper_status（状态码）+ m_if_oper_state（文本，IF-MIB 枚举名）。
运行状态这两项文本指标的告警条件继续配在状态码上。

1.0.23 告警规则：一条规则三组条件策略——常规阈值（条件关系「或」，不含端口与接口的运行状态）、
FC 端口状态与 IF-MIB 接口状态（条件关系「且」：状态码发生变化 且 实际状态不等于正常值，
两个条件落在两个指标上）。采集逻辑与 1.0.21 相同。

1.0.24 SFP 光功率状态（文本，接收、发射各一个）：m_sfp_rxpower_state / m_sfp_txpower_state，由 Brocade 分支的
SFP 接收、发射光功率（原值单位 0.1 dBm）各算各的，分 normal 正常 / low_warning 偏低（预警）/ low_alarm 过低
（告警）/ high_warning 偏高（预警）/ high_alarm 过高（告警）五档。偏低线 -10 dBm、过底线 -15 dBm 与包内
「SFP 接收光功率」告警条件对齐。只在 Brocade 分支输出：Cisco MDS 分支光功率读数的单位没有验证，不算状态。
告警规则与 1.0.23 相同。

stdout 协议：
- 正常只输出纯 JSON 数组 [{dims, vals}]。
- SNMP 前置检查失败时仍输出纯 JSON（m_snmp_available=0 与 Ping 指标），平台据此产生告警。
- 其余顶层致命异常输出 COLLECT_ERROR: + 脱敏 traceback。
- logLevel=DEBUG 时按 COLLECT_ERROR: 协议把诊断输出到 stdout：[VERDICT] 结论、
  [DIAGNOSIS] 症状/原因/处理、[TRACE] 叙事、[OUTPUT] 命令原文、[SUMMARY] 未输出指标及原因，
  指标 JSON 保留在 METRICS: 之后。
任何级别都不输出凭证；不写文件日志；DEBUG 不写 stderr。退出码恒为 0（命令行参数错误为 2），
错误正文靠 stdout 展示。
"""
import argparse
import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from collections import namedtuple, OrderedDict

try:
    text_type = unicode
    string_types = (basestring,)
except NameError:
    text_type = str
    string_types = (str, bytes)

PY2 = sys.version_info[0] < 3
LOGGER = logging.getLogger("fc_snmp_monitor")
VERSION = "1.0.24"
LOG_LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "WARNING": 30, "ERROR": 40}


class ConfigError(ValueError):
    """任务参数非法：message 说明问题，fix 给出修改方案（进入 [DIAGNOSIS]）。"""

    def __init__(self, message, fix=""):
        ValueError.__init__(self, message)
        self.fix = fix


class SnmpUnavailable(RuntimeError):
    """SNMP 前置检查失败：本轮只输出 m_snmp_available=0 与 Ping 指标。"""


def to_text(value):
    if value is None:
        return u""
    if isinstance(value, text_type):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return text_type(value)


def safe_text(value):
    """bytes 按 UTF-8 解码；text 原样保留（py2 不对 unicode 做 str() 隐式 ASCII 编码）。"""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            try:
                return value.decode("gb18030")
            except (UnicodeDecodeError, LookupError):
                return value.decode("utf-8", "replace")
    if isinstance(value, text_type):
        return value
    if value is None:
        return u""
    if isinstance(value, BaseException) and value.args:
        # py2 的 str(异常) 对 unicode 中文消息会抛 UnicodeEncodeError，逐个参数转换
        return u" ".join(safe_text(item) for item in value.args)
    try:
        text = text_type(value)
    except Exception:
        try:
            return repr(value)
        except Exception:
            return u"<unprintable>"
    return safe_text(text) if isinstance(text, bytes) else text


def single_line(text):
    """压成单行文本并保留中文（给 UTF-8 输出用）；需要纯 ASCII 时用 ascii_line。"""
    return safe_text(text).replace("\r", "\\r").replace("\n", "\\n")


def ascii_line(text):
    """压成 ASCII 安全的单行文本（py2 中文保留为 \\uXXXX）。"""
    text = safe_text(text)
    if PY2 and isinstance(text, text_type):
        try:
            text.encode("ascii")
        except UnicodeEncodeError:
            text = text.encode("unicode_escape").decode("ascii", "replace")
    return text.replace("\r", "\\r").replace("\n", "\\n")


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
    if value is None or isinstance(value, (bool, int, float, text_type)):
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return dict((safe_text(key), _jsonable(item)) for key, item in value.items())
    return safe_text(value)


class DebugLog(object):
    """诊断日志：内存缓冲，采集结束后由 main() 统一输出到 stdout（不写文件、不写 stderr）。

    仅 logLevel=DEBUG 时输出；其他级别成功路径 stdout 保持纯 JSON。
    条目：trace（[TRACE] 中文叙事）、event（[DEBUG] 单行 JSON）、block（[OUTPUT] 原文块）、
    problem（[DIAGNOSIS] 症状/原因/处理建议）。"""

    def __init__(self, level_name="ERROR"):
        self.level = LOG_LEVELS.get((safe_text(level_name) or "ERROR").upper(), 40)
        self.enabled = self.level <= LOG_LEVELS["DEBUG"]
        self.entries = []
        self.problems = []

    def event(self, level, stage, note=None, **fields):
        """note 为面向人的叙事行（UTF-8 明文中文），输出成 [TRACE]；fields 输出成 [DEBUG] JSON 行。"""
        if not self.enabled or LOG_LEVELS.get(level, 40) < self.level:
            return
        if note:
            self.entries.append(("trace", time.strftime("%H:%M:%S"), safe_text(stage), safe_text(note)))
        entry = {"ts": time.strftime("%H:%M:%S"), "level": level, "stage": safe_text(stage)}
        for key in fields:
            entry[safe_text(key)] = _jsonable(fields[key])
        self.entries.append(("event", entry))

    def block(self, name, text):
        if not self.enabled:
            return
        self.entries.append(("block", safe_text(name), safe_text(text)))

    def command(self, name, argv, timeout, returncode, elapsed, stdout, stderr, timed_out=False, note=u""):
        """每条外部命令：叙事行 + [DEBUG] JSON + [OUTPUT] 原文块（argv/超时/返回码/耗时/stdout/stderr）。

        timeout 是进程期限（秒），note 说明这个期限怎么来的（例如「-r 0，零重试」）。"""
        if not self.enabled:
            return
        argv = [safe_text(item) for item in argv]
        state = u"超时被终止" if timed_out else u"返回码 %s" % returncode
        self.event("DEBUG", name,
                   note=u"执行 %s（进程期限 %s 秒，%s）%s，耗时 %.2f 秒" % (argv[0], timeout, note or u"-", state, elapsed),
                   argv=argv, timeout=timeout, returncode=returncode, elapsed=round(elapsed, 3), timed_out=timed_out)
        body = (u"argv: %s\n进程期限: %s 秒（%s）\n%s\n耗时: %.3f 秒\n--- stdout ---\n%s\n--- stderr ---\n%s"
                % (u" ".join(argv), timeout, note or u"-", state, elapsed, stdout, stderr))
        self.block(name, body)

    def traceback_event(self, level, stage, marker):
        """异常日志：函数标记 + format_exc()（只打 str(e) 无法定位到行）。"""
        self.event(level, stage, error=marker, traceback=ascii_line(traceback.format_exc()))

    def problem(self, code, symptom, cause, fix, level="ERROR"):
        """登记一条诊断：看到症状即可按处理建议修改。同一问题重复出现只累计次数。"""
        if not self.enabled:
            return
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
        ordered = sorted(self.problems, key=lambda item: -{"ERROR": 3, "WARN": 2, "INFO": 1}.get(item["level"], 0))
        for index, item in enumerate(ordered, 1):
            lines.append(u"[DIAGNOSIS] %d. [%s] %s%s" % (
                index, item["level"], item["code"],
                u"（本轮出现 %d 次）" % item["repeat"] if item.get("repeat", 1) > 1 else u""))
            lines.append(u"[DIAGNOSIS]    症状: %s" % item["symptom"])
            lines.append(u"[DIAGNOSIS]    原因: %s" % item["cause"])
            lines.append(u"[DIAGNOSIS]    处理: %s" % item["fix"])
        return lines


NULL_LOG = DebugLog("ERROR")


class DebugLogHandler(logging.Handler):
    """DEBUG 级别下把脚本内部日志并入 stdout 诊断协议，而不是写 stderr。"""

    def __init__(self, log):
        logging.Handler.__init__(self)
        self.log = log

    def emit(self, record):
        try:
            self.log.event(record.levelname, "log", note=safe_text(self.format(record)))
        except Exception:
            pass


def env_text(name, default=""):
    value = to_text(os.environ.get("EASYOPS_COLLECTOR_" + name, "")).strip()
    return default if value.lower() in ("", "null", "none", "undefined", "<nil>") else value


def redact(value, secrets=()):
    text = to_text(value)
    values = list(secrets)
    for name in ("community", "username", "auth_key", "priv_key"):
        values.append(env_text(name))
    for secret in sorted(set(to_text(item) for item in values if item), key=len, reverse=True):
        if len(secret) < 4:
            # 过短的凭证（如 1 个字符的团体名）只替换独立成词的出现；
            # 否则整段文本里的同一个字母都会变成星号，诊断输出没法读
            text = re.sub(r"(?<![0-9A-Za-z_])" + re.escape(secret) + r"(?![0-9A-Za-z_])", u"******", text)
        else:
            text = text.replace(secret, "******")
    return text


def public_argv(command):
    """日志用的命令行：凭证选项（-c/-A/-X/-u）的值替换为 ******。"""
    items = []
    hide = False
    for item in command:
        text = to_text(item)
        if hide:
            items.append(u"******")
            hide = False
            continue
        items.append(text)
        hide = text in ("-c", "-A", "-X", "-u")
    return items


class SafeFormatter(logging.Formatter):
    def format(self, record):
        return redact(logging.Formatter.format(self, record))


def setup_logging(log=None):
    level = env_text("logLevel", os.environ.get("EASYOPS_LOG_LEVEL", "ERROR")).upper()
    LOGGER.setLevel(getattr(logging, level, logging.ERROR))
    LOGGER.propagate = False
    for handler in list(LOGGER.handlers):
        LOGGER.removeHandler(handler)
    if log is not None and log.enabled:
        handler = DebugLogHandler(log)
    else:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(SafeFormatter("%(levelname)s %(message)s"))
    LOGGER.addHandler(handler)


def load_config():
    address = env_text("ip")
    if not address or address.startswith("$."):
        raise ValueError(u"[load_config] 缺少有效的设备IP，请检查 $.ip 映射")
    port_text = env_text("port", "161")
    if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise ValueError(u"[load_config] SNMP端口必须是1到65535的整数")
    config = dict(ip=address, port=int(port_text), version=env_text("version", "2c"),
                  community=env_text("community"), username=env_text("username"),
                  auth_key=env_text("auth_key"), auth_protocol=env_text("auth_protocol", "MD5"),
                  priv_key=env_text("priv_key"), priv_protocol=env_text("priv_protocol", "DES"),
                  context_name=env_text("context_name"), security_level=env_text("security_level"))
    if config["version"] == "2":
        config["version"] = "2c"
    if config["version"] not in ("1", "2c", "3"):
        raise ValueError(u"[load_config] SNMP版本必须是1、2c或3")
    if config["version"] in ("1", "2c") and (not config["community"] or config["community"].startswith("$.")):
        raise ValueError(u"[load_config] SNMP v1/v2c缺少团体名，请检查CMDB认证字段")
    if config["version"] == "3":
        if not config["username"] or config["username"].startswith("$."):
            raise ValueError(u"[load_config] SNMPv3缺少安全名")
        if config["priv_key"] and not config["auth_key"]:
            raise ValueError(u"[load_config] SNMPv3隐私认证要求同时配置认证密钥")
        level = config["security_level"] or ("authPriv" if config["priv_key"] else "authNoPriv" if config["auth_key"] else "noAuthNoPriv")
        if level not in ("noAuthNoPriv", "authNoPriv", "authPriv"):
            raise ValueError(u"[load_config] SNMPv3安全级别不合法")
        if level in ("authNoPriv", "authPriv") and not config["auth_key"]:
            raise ValueError(u"[load_config] SNMPv3缺少认证密钥")
        if level == "authPriv" and not config["priv_key"]:
            raise ValueError(u"[load_config] SNMPv3缺少隐私密钥")
        config["security_level"] = level
    return config


def int_param(name, default, low, high, label):
    """整数任务参数：留空取默认值；越界或非整数直接报错并给出改法。"""
    raw = env_text(name)
    if not raw:
        return default
    if re.match(r"^[0-9]+$", raw) is None or not low <= int(raw) <= high:
        raise ConfigError(
            u"[load_extra_config] %s必须是%d到%d的整数，当前为“%s”" % (name, low, high, raw),
            u"把采集任务参数 %s（%s）改为 %d~%d 之间的整数；留空则使用默认值 %d"
            % (name, label, low, high, default))
    return int(raw)


def load_extra_config():
    """1.0.18 新增任务参数：Ping 次数/超时、IF-MIB 二次采样间隔。"""
    return dict(
        ping_count=int_param("pingCount", 3, 1, 10, u"Ping次数"),
        ping_timeout=int_param("pingTimeout", 2, 1, 30, u"Ping单次超时秒数"),
        sample_interval=int_param("sampleInterval", 10, 0, 300, u"二次采样间隔秒数"))


def public_config(config, extra):
    """DEBUG 里可展示的参数：凭证类（团体名/用户名/密钥）一律不出现。"""
    return dict(ip=config["ip"], port=config["port"], version=config["version"],
                security_level=config["security_level"] or u"按密钥推导",
                auth_protocol=config["auth_protocol"] or u"-", priv_protocol=config["priv_protocol"] or u"-",
                context_name=config["context_name"] or u"-",
                pingCount=extra["ping_count"], pingTimeout=extra["ping_timeout"],
                sampleInterval=extra["sample_interval"])


def missing_value(value):
    text = to_text(value).strip().lower()
    return not text or text in ("null", "none") or any(marker in text for marker in (
        "no such", "nosuchobject", "nosuchinstance", "nosuchname", "end of mib", "no more variables"))


def _safe_float(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(to_text(value).strip().strip('"').strip("'"))
        return None if math.isnan(number) or math.isinf(number) else number
    except (ValueError, TypeError, OverflowError):
        return None


def safe_int(value):
    number = _safe_float(value)
    if number is None or number != int(number):
        LOGGER.warning(u"[safe_int] 跳过非整数指标值")
        return None
    return int(number)


def set_metric(values, name, value, divisor=1.0):
    number = _safe_float(value)
    if number is None:
        LOGGER.warning(u"[set_metric] 跳过不可用指标 %s", name)
        return
    values[name] = number / divisor


# 1.0.21：端口/接口的运行状态拆成两个指标——m_port_oper_status / m_if_oper_status 是状态码（数值，
# m_port_oper_status 沿用已有映射），m_port_oper_state / m_if_oper_state 是对应的实际状态文本。
K_PORT_OPER_STATE = "m_port_oper_state"
K_IF_OPER_STATE = "m_if_oper_state"
# 1.0.24：SFP 光功率状态（文本），接收、发射各一个，见 optical_level()。只在 Brocade 分支输出。
K_SFP_RX_POWER_STATE = "m_sfp_rxpower_state"
K_SFP_TX_POWER_STATE = "m_sfp_txpower_state"
# 套件里的全部文本指标（取值是字符串，不是数值）
STRING_METRICS = (K_PORT_OPER_STATE, K_IF_OPER_STATE, K_SFP_RX_POWER_STATE, K_SFP_TX_POWER_STATE)
# 1.0.24：SFP 光功率状态——按光功率所在的区间分档，接收、发射各算一个；档位名称沿用光模块数字诊断
# （SFF-8472 DOM）的叫法：预警（warning）提醒余量不足，告警（alarm）表示已经超出可用范围。
# 门限是通用值（dBm），不读取光模块自身的门限：偏低 -10、过低 -15 与包内「SFP 接收光功率」告警条件
# （原值 < -100 提示、< -150 严重，原值单位 0.1 dBm）对齐；偏高 +3、过高 +5 没有实测依据。
# 长距模块（LWL、ELWL）的接收灵敏度可能低于 -15 dBm，正常的接收读数也会被判成过低。
# 参考定义在开发目录 scripts/optical_state.py（FC_THRESHOLDS），测试核对两处一致。
SFP_POWER_SCALE = 0.1               # Brocade swSfpRxPower / swSfpTxPower 的原值单位是 0.1 dBm
OPTICAL_LOW_ALARM = -15.0
OPTICAL_LOW_WARNING = -10.0
OPTICAL_HIGH_WARNING = 3.0
OPTICAL_HIGH_ALARM = 5.0
OPTICAL_STATE_ORDER = ("normal", "low_warning", "low_alarm", "high_warning", "high_alarm")     # 叙述顺序：轻到重
OPTICAL_STATE_TEXT = {"normal": u"正常", "low_warning": u"偏低", "low_alarm": u"过低",
                      "high_warning": u"偏高", "high_alarm": u"过高"}


def optical_level(power):
    """光功率（dBm）→ 档位；没有读数（None）返回 None。等于门限归较高的那一档（等于 -15 是偏低，等于 -10 是正常）。"""
    if power is None:
        return None
    if power < OPTICAL_LOW_ALARM:
        return "low_alarm"
    if power < OPTICAL_LOW_WARNING:
        return "low_warning"
    if power > OPTICAL_HIGH_ALARM:
        return "high_alarm"
    if power > OPTICAL_HIGH_WARNING:
        return "high_warning"
    return "normal"


def state_counts_text(counts):
    """把 {档位: 端口数} 写成「正常 6 个、偏低 1 个」，按轻到重；没有读数返回空串。"""
    return u"、".join(u"%s %d 个" % (OPTICAL_STATE_TEXT[name], counts[name]) for name in OPTICAL_STATE_ORDER if counts.get(name))
# 各品牌分支的原始状态码 → 实际状态文本（MIB 里的枚举名）
IF_OPER_STATE_TEXT = {1: u"up", 2: u"down", 3: u"testing", 4: u"unknown", 5: u"dormant", 6: u"notPresent",
                      7: u"lowerLayerDown"}                                   # IF-MIB ifOperStatus（Cisco MDS、IF-MIB 接口）
SW_PORT_STATE_TEXT = {0: u"unknown", 1: u"online", 2: u"offline", 3: u"testing", 4: u"faulty"}   # SW-MIB swFCPortOpStatus（Brocade）
CONN_UNIT_PORT_STATE_TEXT = {1: u"unknown", 2: u"unused", 3: u"ready", 4: u"warning", 5: u"failure"}   # connUnitPortStatus（华为、FCMGMT）


def port_state_text(mapping, code):
    """状态码 → 实际状态文本（1.0.21）。

    mapping 是对应 MIB 的枚举表；标准之外的取值记 other(<码>)，状态码不是整数（None 等）时返回 None，
    调用方据此不输出实际状态——它与状态码成对输出。
    """
    if code is None or isinstance(code, bool):
        return None
    number = safe_int(code)
    if number is None:
        return None
    return mapping.get(number, u"other(%d)" % number)


def set_port_state(values, mapping, code, key=K_PORT_OPER_STATE):
    """有状态码才输出实际状态（写到 values[key]）；返回是否输出。"""
    state = port_state_text(mapping, code)
    if state is None:
        return False
    values[key] = state
    return True


Result = namedtuple('Result', ['success', 'data', 'error'])


def parse_snmp_value(value_str):
    """解析SNMP返回值，自动转换数据类型"""
    value_str = value_str.strip()
    if ':' in value_str:
        parts = value_str.split(':', 1)
        if len(parts) == 2:
            type_part = parts[0].strip().upper()
            value_part = parts[1].strip()
            if type_part in ['INTEGER', 'COUNTER32', 'COUNTER64', 'GAUGE32',
                             'TIMETICKS', 'IPADDRESS', 'COUNTER', 'GAUGE']:
                # Timeticks 形如 "(3905183420) 451 days, 23:43:54.20"，
                # 括号内为厘秒值（1/100 秒），需提取为整数，否则 int() 会失败
                if type_part == 'TIMETICKS' and '(' in value_part and ')' in value_part:
                    inside = value_part.split('(', 1)[1].split(')', 1)[0]
                    try:
                        return int(inside)
                    except ValueError:
                        pass
                try:
                    return int(value_part)
                except ValueError:
                    enum_value = re.search(r"\((-?\d+)\)$", value_part)
                    return int(enum_value.group(1)) if enum_value else value_part
            if type_part in ['STRING', 'OCTETSTR', 'OPAQUE', 'OBJECT IDENTIFIER', 'OID']:
                return value_part.strip('"')
            try:
                return int(value_part)
            except ValueError:
                try:
                    return float(value_part)
                except ValueError:
                    return value_part.strip('"')
    try:
        return int(value_str)
    except ValueError:
        try:
            return float(value_str)
        except ValueError:
            return value_str


class SNMPClient(object):
    """同一认证配置用于前置检查和正式采集，每条命令均设进程期限。"""

    def __init__(self, ip, port=161, version='2c', community='',
                 username=None, auth_key=None, auth_protocol='MD5',
                 priv_key=None, priv_protocol='DES', timeout=10, retries=0,
                 context_name='', security_level='', log=None):
        self.ip = ip
        self.port = int(port)
        self.version = version
        self.community = community
        self.username = username
        self.auth_key = auth_key
        self.auth_protocol = auth_protocol.upper() if auth_protocol else 'MD5'
        self.priv_key = priv_key
        self.priv_protocol = priv_protocol.upper() if priv_protocol else 'DES'
        self.timeout = timeout
        self.retries = retries
        self.context_name = context_name
        self.security_level = security_level
        self.log = log if log is not None else NULL_LOG

    def _build_auth_params(self):
        params = ['-t', to_text(self.timeout), '-r', to_text(self.retries)]
        if self.version in ('1', '2c'):
            return params + ['-v', self.version, '-c', self.community]
        level = self.security_level or ('authPriv' if self.priv_key else 'authNoPriv' if self.auth_key else 'noAuthNoPriv')
        params.extend(['-v', '3', '-u', self.username, '-l', level])
        if level in ('authNoPriv', 'authPriv'):
            params.extend(['-a', self.auth_protocol, '-A', self.auth_key])
        if level == 'authPriv':
            params.extend(['-x', self.priv_protocol, '-X', self.priv_key])
        if self.context_name:
            params.extend(['-n', self.context_name])
        return params

    def _execute(self, command, budget=None):
        process = None
        timer = None
        expired = threading.Event()
        secrets = (self.community, self.username, self.auth_key, self.priv_key)
        limit = self.timeout if budget is None else budget

        def stop_process():
            if process.poll() is None:
                expired.set()
                try:
                    process.kill()
                except OSError:
                    LOGGER.debug("[SNMPClient.stop_process] %s", redact(traceback.format_exc(), secrets))

        started = time.time()
        # net-snmp 的 -t 是单次请求超时、-r 是重试次数；本套件恒为 -r 0，进程期限就是单次请求超时
        note = u"net-snmp -t %s 秒 × (-r %s + 1) 次尝试" % (self.timeout, self.retries)
        try:
            args = [to_text(value) for value in command]
            if sys.version_info[0] < 3:
                args = [value.encode('utf-8') for value in args]
            process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            timer = threading.Timer(limit, stop_process)
            timer.daemon = True
            timer.start()
            stdout, stderr = process.communicate()
            output = to_text(stdout).strip()
            error = to_text(stderr).strip()
            error = '\n'.join(line for line in error.splitlines() if 'gmon.out' not in line and '_mcleanup' not in line)
            if expired.is_set():
                self.log.command("snmp", public_argv(command), limit, None, time.time() - started,
                                 redact(output, secrets), redact(error, secrets), timed_out=True, note=note)
                return Result(False, '', 'SNMP command timeout')
            safe_error = redact(error, secrets)
            self.log.command("snmp", public_argv(command), limit, process.returncode, time.time() - started,
                             redact(output, secrets), safe_error, note=note)
            return Result(process.returncode == 0, output, safe_error)
        except Exception:
            return Result(False, '', '[SNMPClient._execute] ' + redact(traceback.format_exc(), secrets))
        finally:
            if timer is not None:
                timer.cancel()
            if process is not None and process.poll() is None:
                try:
                    process.kill()
                    process.communicate()
                except OSError:
                    LOGGER.debug("[SNMPClient._execute.cleanup] %s", redact(traceback.format_exc(), secrets))

    def _target(self):
        host = to_text(self.ip)
        if ':' in host and not host.startswith('['):
            host = '[' + host + ']'
        return '%s:%s' % (host, self.port)

    def get(self, oid):
        command = ['snmpget', '-On'] + self._build_auth_params() + [self._target(), oid]
        result = self._execute(command)
        if result.success:
            for line in to_text(result.data).splitlines():
                if '=' in line:
                    value = line.split('=', 1)[1].strip()
                    if not missing_value(value):
                        return Result(True, parse_snmp_value(value), '')
            return Result(False, None, u'SNMP基础OID无有效数据')
        LOGGER.warning(u'[SNMPClient.get] oid=%s error=%s', oid, result.error)
        return Result(False, None, result.error or u'SNMP请求失败')

    def walk(self, oid):
        command = ['snmpwalk', '-On'] + self._build_auth_params() + [self._target(), oid]
        result = self._execute(command)
        data = OrderedDict()
        base = oid.lstrip('.')
        if not result.success:
            LOGGER.warning(u"[SNMPClient.walk] oid=%s error=%s", oid, result.error)
            return data
        for line in to_text(result.data).splitlines():
            if '=' not in line:
                continue
            oid_part, value_part = line.split('=', 1)
            oid_part = oid_part.strip().lstrip('.')
            value_part = value_part.strip()
            if missing_value(value_part) or not oid_part.startswith(base + '.'):
                continue
            suffix = oid_part[len(base) + 1:]
            if suffix:
                data[suffix] = parse_snmp_value(value_part)
        return data


# ============================================================================
# 品牌探测
# ============================================================================
VENDOR_BROCADE = 'brocade'
VENDOR_CISCO = 'cisco'
VENDOR_HUAWEI = 'huawei'
VENDOR_FCMGMT = 'fcmgmt'

# 企业OID前缀
ENTERPRISE_BROCADE = '1.3.6.1.4.1.1588'
ENTERPRISE_CISCO = '1.3.6.1.4.1.9'
ENTERPRISE_HUAWEI = '1.3.6.1.4.1.2011'

# DEBUG 叙事里用的品牌分支说明
VENDOR_DESCRIPTION = {
    VENDOR_BROCADE: u'Brocade（SW-MIB）',
    VENDOR_CISCO: u'Cisco MDS（CISCO-FC-FE-MIB）',
    VENDOR_HUAWEI: u'华为自研',
    VENDOR_FCMGMT: u'FCMGMT-MIB 标准回退',
}


def detect_vendor(snmp_client):
    """品牌探测：通过 sysObjectID 判断厂商

    :param snmp_client: SNMPClient 实例
    :return: 厂商标识字符串
    """
    result = snmp_client.get('1.3.6.1.2.1.1.2.0')
    if not result.success or result.data is None:
        return VENDOR_FCMGMT

    sys_obj_id = to_text(result.data)
    # 去除 OID 类型前缀（如 OID: ）
    if sys_obj_id.startswith('OID: '):
        sys_obj_id = sys_obj_id[5:]
    sys_obj_id = sys_obj_id.strip('.')

    if sys_obj_id == ENTERPRISE_BROCADE or sys_obj_id.startswith(ENTERPRISE_BROCADE + "."):
        return VENDOR_BROCADE
    elif sys_obj_id == ENTERPRISE_CISCO or sys_obj_id.startswith(ENTERPRISE_CISCO + "."):
        return VENDOR_CISCO
    elif sys_obj_id == ENTERPRISE_HUAWEI or sys_obj_id.startswith(ENTERPRISE_HUAWEI + "."):
        # 华为可能是OEM Brocade，尝试walk Brocade树
        test_result = snmp_client.get('1.3.6.1.4.1.1588.2.1.1.1.26.1.0')
        if test_result.success and test_result.data is not None:
            return VENDOR_BROCADE  # 华为OEM，使用Brocade OID
        return VENDOR_HUAWEI
    else:
        return VENDOR_FCMGMT


def monitor_log(monitor):
    """采集器里的诊断日志：有带 log 的 SNMPClient 时用它，测试里的 Mock/裸实例退回空日志。"""
    log = getattr(getattr(monitor, "snmp", None), "log", None)
    return log if isinstance(log, DebugLog) else NULL_LOG


# ============================================================================
# Brocade 采集器 (SW-MIB)
# ============================================================================
class BrocadeMonitor(object):
    """Brocade/博科光纤交换机采集器"""

    # Brocade SW-MIB OID 定义
    OID = {
        # 设备基础
        'cpu_usage': '1.3.6.1.4.1.1588.2.1.1.1.26.1.0',
        'mem_usage': '1.3.6.1.4.1.1588.2.1.1.1.26.6.0',
        'sys_uptime': '1.3.6.1.2.1.1.3.0',
        'oper_status': '1.3.6.1.4.1.1588.2.1.1.1.1.7.0',
        'domain_id': '1.3.6.1.4.1.1588.2.1.1.1.2.1.0',
        # FC端口表 (swFCPortTable) — 列索引由 _detect_fos_variant 动态设置
        'port_table': '1.3.6.1.4.1.1588.2.1.1.1.6.2.1',
        'port_name': 1,          # swFCPortIndex（swFCPortName 在 11，部分 FOS 不实现）
        'port_oper_status': 4,   # swFCPortOpStatus
        'port_phy_state': 3,     # swFCPortTxType
        'port_link_state': 6,    # swFCPortLinkState
        'port_no_tx_credits': 20,# swFCPortNoTxCredits
        # 以下列索引为默认值，_detect_fos_variant 会根据 FOS 版本自动调整
        'port_speed': 35,        # swFCPortSpeed（探测后设置）
        'port_login_count': 28,  # swFCPortNxPorts（探测后设置）
        'port_tx_words': 13,     # swFCPortTxWords（探测后设置）
        'port_rx_words': 14,     # swFCPortRxWords（探测后设置）
        'port_tx_frames': 15,    # swFCPortTxFrames（探测后设置）
        'port_rx_frames': 16,    # swFCPortRxFrames（探测后设置）
        'port_c3_discards': 19,  # swFCPortC3Discards（探测后设置）
        # 错误
        'port_crc_errors': 22,       # swFCPortRxCrcs
        'port_enc_in_errors': 21,    # swFCPortRxEncInFrs
        'port_enc_out_errors': 26,   # swFCPortRxEncOutFrs
        'port_trunc_frames': 23,     # swFCPortRxTruncs
        'port_too_long_frames': 24,  # swFCPortRxTooLongs
        'port_bad_eof': 25,          # swFCPortRxBadEofs
        # 传感器表 (swSensorTable)：1 swSensorIndex、2 swSensorType、3 swSensorStatus、
        # 4 swSensorValue、5 swSensorInfo —— 列号与 Zabbix「TEMP_PBC_FC_Brocade FC SNMP」
        # 模板及 6 台真机实测一致（1.0.17 及之前各小一位，取到的是索引/类型/状态）。
        # swSensorType：1=温度、2=风扇、3=电源；swSensorStatus：4=正常、2=故障、5=告警。
        'sensor_table': '1.3.6.1.4.1.1588.2.1.1.1.1.22.1',
        'sensor_type': 2,    # swSensorType (1=温度,2=风扇,3=电源)
        'sensor_status': 3,  # swSensorStatus
        'sensor_value': 4,   # swSensorValue
        # SFP表
        'sfp_table': '1.3.6.1.4.1.1588.2.1.1.1.28.1.1',
        'sfp_temperature': 1, # swSfpTemperature
        'sfp_voltage': 2,     # swSfpVoltage
        'sfp_rx_power': 4,    # swSfpRxPower
        'sfp_tx_power': 5,    # swSfpTxPower
    }

    # 端口运行状态映射
    PORT_STATUS_MAP = {
        0: 0,  # unknown -> 0
        1: 1,  # online -> 1
        2: 0,  # offline -> 0
        3: 2,  # testing -> 2
        4: 3,  # faulty -> 3
    }

    def __init__(self, snmp_client):
        self.snmp = snmp_client
        self.OID = self.OID.copy()
        # 1.0.20：{端口索引: 是否在线}，collect_port_status 采集后缓存，供 SFP 光功率按在线状态过滤
        self._port_online = None
        self._detect_fos_variant()

    def _detect_fos_variant(self):
        """探测 FOS 版本，自动适配 swFCPortTable 列索引

        FOS 6.x 布局:  TxWords=11, RxWords=12, TxFrames=13, RxFrames=14,
                       C3Discards=28, NxPorts=19, Speed=35
        FOS 7.x+ 布局: TxWords=13, RxWords=14, TxFrames=15, RxFrames=16,
                       C3Discards=19, NxPorts=28, Speed=12

        探测策略: 读取 col 11，如果返回值是数字 → FOS 6.x（TxWords 是 Counter32），
        如果不存在或返回值是字符串 → FOS 7.x+（col 11 是 swFCPortName）。
        """
        base = self.OID['port_table']
        # 探测 col 11：FOS 6.x → swFCPortTxWords (Counter32/数字)
        #           FOS 7.x+ → swFCPortName (DisplayString/字符串或无数据)
        test = self.snmp.walk(base + '.11')
        fos_6x = False
        if len(test) > 0:
            first_val = next(iter(test.values()))
            # Python 2: basestring 覆盖 str 和 unicode
            if isinstance(first_val, string_types):
                fos_6x = False  # 字符串 → port name → FOS 7.x+
            else:
                fos_6x = True   # 数字 → TxWords → FOS 6.x

        if fos_6x:
            self.OID.update({
                'port_tx_words': 11, 'port_rx_words': 12,
                'port_tx_frames': 13, 'port_rx_frames': 14,
                'port_c3_discards': 28, 'port_login_count': 19,
            })
        # 否则保持默认（FOS 7.x+ 布局）

        # 探测 port_speed：FOS 7.x+ 在 12，FOS 6.x 在 35
        for col in (12, 35):
            s = self.snmp.walk(base + '.' + to_text(col))
            if len(s) > 0:
                self.OID['port_speed'] = col
                break
        monitor_log(self).event(
            "DEBUG", "fos.variant",
            note=u"Brocade FOS 列布局探测：%s（TxWords 列 %d、Speed 列 %d）"
                 % (u"FOS 6.x" if fos_6x else u"FOS 7.x+", self.OID['port_tx_words'], self.OID['port_speed']),
            fos_6x=fos_6x, tx_words_col=self.OID['port_tx_words'], speed_col=self.OID['port_speed'])

    def collect_system(self, ip_addr):
        """采集设备基础指标"""
        vals = {}
        result = self.snmp.get(self.OID['cpu_usage'])
        if result.success and result.data is not None:
            set_metric(vals, 'm_cpu_usage', result.data)

        result = self.snmp.get(self.OID['mem_usage'])
        if result.success and result.data is not None:
            set_metric(vals, 'm_mem_usage', result.data)

        result = self.snmp.get(self.OID['sys_uptime'])
        if result.success and result.data is not None:
            # sysUpTime 单位为厘秒，转换为秒；解析异常时跳过避免中断整个采集
            try:
                set_metric(vals, 'm_sys_uptime', result.data, divisor=100.0)
            except (TypeError, ValueError):
                pass

        result = self.snmp.get(self.OID['oper_status'])
        if result.success and result.data is not None:
            status = safe_int(result.data)
            if status is not None:
                vals['m_oper_status'] = 1.0 if status == 1 else 0.0

        result = self.snmp.get(self.OID['domain_id'])
        if result.success and result.data is not None:
            set_metric(vals, 'm_domain_id', result.data)

        if not vals:
            return []
        return [{"dims": {"ip": ip_addr}, "vals": vals}]

    def _walk_port_column(self, col_index):
        """Walk 端口表的某一列"""
        base_oid = self.OID['port_table'] + '.' + to_text(col_index)
        return self.snmp.walk(base_oid)

    def collect_port_status(self, ip_addr):
        """采集FC端口状态指标"""
        names = self._walk_port_column(self.OID['port_name'])
        oper_statuses = self._walk_port_column(self.OID['port_oper_status'])
        phy_states = self._walk_port_column(self.OID['port_phy_state'])
        link_states = self._walk_port_column(self.OID['port_link_state'])
        speeds = self._walk_port_column(self.OID['port_speed'])
        logins = self._walk_port_column(self.OID['port_login_count'])

        results = []
        # 1.0.20：逐端口记下是否在线，供 SFP 光功率按「只输出在线端口」使用
        self._port_online = {}
        for idx in names:
            port_name = to_text(names.get(idx, idx))
            port_name = port_name.strip('"').strip()
            if not port_name:
                port_name = "Port_" + idx

            vals = {}
            raw_status = safe_int(oper_statuses.get(idx))
            self._port_online[idx] = raw_status is not None and self.PORT_STATUS_MAP.get(raw_status, 0) == 1
            if idx in oper_statuses:
                if raw_status is not None:
                    set_metric(vals, 'm_port_oper_status', self.PORT_STATUS_MAP.get(raw_status, 0))
                    # 1.0.21：状态之外再输出实际状态文本（online / offline / testing / faulty / unknown）
                    set_port_state(vals, SW_PORT_STATE_TEXT, raw_status)
            if idx in phy_states:
                set_metric(vals, 'm_port_phy_state', phy_states[idx])
            if idx in link_states:
                set_metric(vals, 'm_port_link_state', link_states[idx])
            if idx in speeds:
                set_metric(vals, 'm_port_speed', speeds[idx])
            if idx in logins:
                set_metric(vals, 'm_port_login_count', logins[idx])

            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": port_name},
                    "vals": vals
                })
        return results

    def collect_port_traffic(self, ip_addr):
        """采集FC端口流量指标"""
        names = self._walk_port_column(self.OID['port_name'])
        tx_words = self._walk_port_column(self.OID['port_tx_words'])
        rx_words = self._walk_port_column(self.OID['port_rx_words'])
        tx_frames = self._walk_port_column(self.OID['port_tx_frames'])
        rx_frames = self._walk_port_column(self.OID['port_rx_frames'])
        c3_discards = self._walk_port_column(self.OID['port_c3_discards'])
        no_tx_credits = self._walk_port_column(self.OID['port_no_tx_credits'])

        results = []
        for idx in names:
            port_name = to_text(names.get(idx, idx)).strip('"').strip() or "Port_" + idx
            vals = {}
            if idx in tx_words:
                set_metric(vals, 'm_port_tx_words', tx_words[idx])
            if idx in rx_words:
                set_metric(vals, 'm_port_rx_words', rx_words[idx])
            if idx in tx_frames:
                set_metric(vals, 'm_port_tx_frames', tx_frames[idx])
            if idx in rx_frames:
                set_metric(vals, 'm_port_rx_frames', rx_frames[idx])
            if idx in c3_discards:
                set_metric(vals, 'm_port_c3_discards', c3_discards[idx])
            if idx in no_tx_credits:
                set_metric(vals, 'm_port_no_tx_credits', no_tx_credits[idx])

            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": port_name},
                    "vals": vals
                })
        return results

    def collect_port_errors(self, ip_addr):
        """采集FC端口错误指标"""
        names = self._walk_port_column(self.OID['port_name'])
        crc_errors = self._walk_port_column(self.OID['port_crc_errors'])
        enc_in_errors = self._walk_port_column(self.OID['port_enc_in_errors'])
        enc_out_errors = self._walk_port_column(self.OID['port_enc_out_errors'])
        trunc_frames = self._walk_port_column(self.OID['port_trunc_frames'])
        too_long_frames = self._walk_port_column(self.OID['port_too_long_frames'])
        bad_eof = self._walk_port_column(self.OID['port_bad_eof'])

        results = []
        for idx in names:
            port_name = to_text(names.get(idx, idx)).strip('"').strip() or "Port_" + idx
            vals = {}
            if idx in crc_errors:
                set_metric(vals, 'm_port_crc_errors', crc_errors[idx])
            if idx in enc_in_errors:
                set_metric(vals, 'm_port_enc_in_errors', enc_in_errors[idx])
            if idx in enc_out_errors:
                set_metric(vals, 'm_port_enc_out_errors', enc_out_errors[idx])
            if idx in trunc_frames:
                set_metric(vals, 'm_port_trunc_frames', trunc_frames[idx])
            if idx in too_long_frames:
                set_metric(vals, 'm_port_too_long_frames', too_long_frames[idx])
            if idx in bad_eof:
                set_metric(vals, 'm_port_bad_eof', bad_eof[idx])

            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": port_name},
                    "vals": vals
                })
        return results

    def collect_sensors(self, ip_addr):
        """采集传感器指标（温度/风扇/电源）"""
        sensor_types = self.snmp.walk(self.OID['sensor_table'] + '.' + to_text(self.OID['sensor_type']))
        sensor_statuses = self.snmp.walk(self.OID['sensor_table'] + '.' + to_text(self.OID['sensor_status']))
        sensor_values = self.snmp.walk(self.OID['sensor_table'] + '.' + to_text(self.OID['sensor_value']))

        type_labels = {1: 'Temp', 2: 'Fan', 3: 'PS'}

        results = []
        counted = {}
        for idx in sensor_types:
            s_type = safe_int(sensor_types[idx])
            if s_type is None:
                continue
            label = type_labels.get(s_type, 'Sensor')
            sensor_name = "{0}_{1}".format(label, idx)
            counted[s_type] = counted.get(s_type, 0) + 1

            vals = {}
            value = _safe_float(sensor_values.get(idx)) if idx in sensor_values else None
            if value is not None:
                vals['m_sensor_value'] = value
                # 1.0.18：温度、风扇单独出指标，告警阈值只作用在同类传感器上
                # 1.0.20：65535 是「无传感器」的占位值，不进入温度/转速指标（会在阈值上误报）
                if s_type == 1:
                    if value != 65535:
                        vals['m_sensor_temperature'] = value
                elif s_type == 2:
                    if value != 65535:
                        vals['m_sensor_fan_speed'] = value
            if idx in sensor_statuses:
                v = _safe_float(sensor_statuses[idx])
                if v is not None:
                    vals['m_sensor_status'] = v

            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "sensor_name": sensor_name},
                    "vals": vals
                })
        monitor_log(self).event(
            "DEBUG", "sensor.brocade",
            note=u"Brocade 传感器：共 %d 个（温度 %d、风扇 %d、电源 %d、其它 %d），输出 %d 行"
                 % (len(counted), counted.get(1, 0), counted.get(2, 0), counted.get(3, 0),
                    len(counted) - counted.get(1, 0) - counted.get(2, 0) - counted.get(3, 0), len(results)),
            sensors=counted)
        return results

    def _port_online_map(self):
        """{端口索引: 是否在线}。collect_port_status 已采到就复用；该阶段没采到（抛了异常）时补走一次状态列。"""
        if self._port_online is None:
            self._port_online = {}
            for idx, raw in self._walk_port_column(self.OID['port_oper_status']).items():
                status = safe_int(raw)
                self._port_online[idx] = status is not None and self.PORT_STATUS_MAP.get(status, 0) == 1
        return self._port_online

    @staticmethod
    def _port_is_online(online, idx):
        """端口是否在线：True / False；端口状态表里找不到这个端口时返回 None（调用方按原样输出）。"""
        if idx in online:
            return online[idx]
        tail = idx.rsplit('.', 1)[-1]
        for key in online:
            if key.rsplit('.', 1)[-1] == tail:
                return online[key]
        return None

    def collect_sfp(self, ip_addr):
        """采集SFP光模块指标

        Brocade设备在端口未插光模块时返回字符串 "NA"，需跳过这些无效值。
        1.0.20 起，接收/发送光功率只对在线端口输出：端口没起来时模块发光关闭或无光，
        读到的是底数，不是有效值，会被「SFP 接收光功率 < -10 dBm」判成告警。
        温度和电压不受影响。
        1.0.24 起，接收、发射光功率状态（文本）各由同一行的光功率算出，原值单位 0.1 dBm，
        换算成 dBm 后按 optical_level() 分档；同样只对在线端口输出。
        """
        sfp_temps = self.snmp.walk(self.OID['sfp_table'] + '.' + to_text(self.OID['sfp_temperature']))
        sfp_voltages = self.snmp.walk(self.OID['sfp_table'] + '.' + to_text(self.OID['sfp_voltage']))
        sfp_rx_powers = self.snmp.walk(self.OID['sfp_table'] + '.' + to_text(self.OID['sfp_rx_power']))
        sfp_tx_powers = self.snmp.walk(self.OID['sfp_table'] + '.' + to_text(self.OID['sfp_tx_power']))

        # 获取端口名映射
        names = self._walk_port_column(self.OID['port_name'])
        online = self._port_online_map()

        results = []
        power_skipped = 0
        power_unknown = 0
        power_states = {u"接收": {}, u"发射": {}}
        abnormal = []
        for idx in sfp_temps:
            # SFP 索引格式为 <WWN(16字节)>.<portIndex>，取末段端口号匹配端口名
            port_idx = idx.rsplit('.', 1)[-1] if '.' in idx else idx
            port_name = to_text(names.get(port_idx, port_idx)).strip('"').strip() or "SFP_" + to_text(port_idx)
            vals = {}
            if idx in sfp_temps:
                v = _safe_float(sfp_temps[idx])
                if v is not None:
                    vals['m_sfp_temperature'] = v
            if idx in sfp_voltages:
                v = _safe_float(sfp_voltages[idx])
                if v is not None:
                    vals['m_sfp_voltage'] = v
            # None = 端口状态表里找不到这个端口：无法判断是否在线，按原样输出
            is_online = self._port_is_online(online, idx)
            rx_power = tx_power = None
            if idx in sfp_rx_powers and is_online is not False:
                v = _safe_float(sfp_rx_powers[idx])
                if v is not None:
                    vals['m_sfp_rx_power'] = v
                    rx_power = v
            if idx in sfp_tx_powers and is_online is not False:
                v = _safe_float(sfp_tx_powers[idx])
                if v is not None:
                    vals['m_sfp_tx_power'] = v
                    tx_power = v
            if idx in sfp_rx_powers or idx in sfp_tx_powers:
                if is_online is False:
                    power_skipped += 1
                elif is_online is None:
                    power_unknown += 1
            # 1.0.24：接收、发射光功率状态各算一个；哪个方向有读数就输出哪个方向的状态
            for direction, power, key in ((u"接收", rx_power, K_SFP_RX_POWER_STATE), (u"发射", tx_power, K_SFP_TX_POWER_STATE)):
                dbm = None if power is None else power * SFP_POWER_SCALE
                level = optical_level(dbm)
                if level is None:
                    continue
                vals[key] = level
                power_states[direction][level] = power_states[direction].get(level, 0) + 1
                if level != u"normal" and len(abnormal) < 8:
                    abnormal.append(u"%s%s%s（%g dBm）" % (port_name, direction, OPTICAL_STATE_TEXT[level], dbm))

            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": port_name},
                    "vals": vals
                })
        log = monitor_log(self)
        note = u"Brocade SFP：%d 行；收/发光功率只对在线端口输出，%d 个非在线端口的光功率读数未输出" % (len(results), power_skipped)
        if power_unknown:
            note += u"；%d 个端口在端口状态表里找不到，无法判断是否在线，光功率按原样输出" % power_unknown
        total_abnormal = 0
        if power_states[u"接收"] or power_states[u"发射"]:
            note += u"；光功率状态：接收——%s；发射——%s" % (
                state_counts_text(power_states[u"接收"]) or u"无读数",
                state_counts_text(power_states[u"发射"]) or u"无读数")
            total_abnormal = sum(number for counts in power_states.values() for name, number in counts.items() if name != u"normal")
            note_state(log, "sfp_power_states", dict((direction, dict(counts)) for direction, counts in power_states.items()))
        log.event("WARN" if total_abnormal else "DEBUG", "sfp.brocade", note=note, rows=len(results),
                  power_skipped_offline=power_skipped, power_port_unknown=power_unknown,
                  rx_states=dict(power_states[u"接收"]), tx_states=dict(power_states[u"发射"]))
        note_state(log, "sfp_power_skipped", power_skipped)
        if total_abnormal:
            log.problem("SFP_POWER_ABNORMAL",
                        u"%d 项 SFP 光功率读数不在正常范围：%s%s" % (
                            total_abnormal, u"；".join(abnormal), u"…" if total_abnormal > len(abnormal) else u""),
                        u"SFP 收、发光功率落在偏低 / 过低 / 偏高 / 过高区间（门限：低于 %g 过低、低于 %g 偏低、"
                        u"高于 %+g 偏高、高于 %+g 过高，dBm）"
                        % (OPTICAL_LOW_ALARM, OPTICAL_LOW_WARNING, OPTICAL_HIGH_WARNING, OPTICAL_HIGH_ALARM),
                        u"偏低、过低：清洁或更换光纤跳线和光模块，检查连接是否松动；接收功率低多为对端发送弱或线路衰减大，"
                        u"发射功率低多为本端光模块老化或故障；偏高、过高：核对光模块型号与对端是否匹配。"
                        u"长距模块的接收灵敏度可能低于 %g dBm，被判成过低时按实际型号看待" % OPTICAL_LOW_ALARM,
                        level="WARN")
        return results


# ============================================================================
# ENTITY-SENSOR-MIB 传感器（Cisco MDS / 华为 / FCMGMT 分支共用，RFC 3433）
# ============================================================================
ENT_SENSOR_TYPE_OID = '1.3.6.1.2.1.99.1.1.1.3'  # entPhySensorType
# entPhySensorStatus → Brocade swSensorStatus 取值空间（本套件 m_sensor_status 的统一口径：
# 4=正常、2=故障/严重、5=告警、1=未知）。告警规则按「=2 严重、≠4 提示」判断。
# 1.0.17 及之前映射为 {1:2, 2:4, 3:5, 4:6, 5:3}，是把 Brocade 状态值误当成 2=正常，
# 现网真机与 Zabbix 模板均证实 4 才是正常。
ENTITY_SENSOR_STATUS_MAP = {1: 4, 2: 1, 3: 5, 4: 2, 5: 2}
# EntitySensorDataType：8=celsius（温度）、10=rpm（转速）
ENTITY_SENSOR_TEMPERATURE_TYPE = 8
ENTITY_SENSOR_FAN_TYPE = 10


def entity_sensor_rows(snmp, names, ip_addr, label):
    """按 ENTITY-SENSOR-MIB 输出传感器行：值、状态，以及温度/风扇转速专项指标。"""
    sensor_values = snmp.walk('1.3.6.1.2.1.99.1.1.1.4')
    sensor_statuses = snmp.walk('1.3.6.1.2.1.99.1.1.1.5')
    sensor_types = snmp.walk(ENT_SENSOR_TYPE_OID)

    results = []
    temperature_count = fan_count = 0
    for idx in sensor_values:
        name = to_text(names.get(idx, idx)).strip('"').strip() or "Sensor_" + idx
        vals = {}
        value = _safe_float(sensor_values[idx])
        if value is not None:
            vals['m_sensor_value'] = value
            s_type = safe_int(sensor_types.get(idx))
            if s_type == ENTITY_SENSOR_TEMPERATURE_TYPE and value != 65535:   # 65535=无传感器占位值
                vals['m_sensor_temperature'] = value
                temperature_count += 1
            elif s_type == ENTITY_SENSOR_FAN_TYPE:
                vals['m_sensor_fan_speed'] = value
                fan_count += 1
        raw = safe_int(sensor_statuses.get(idx)) if idx in sensor_statuses else None
        if raw is not None:
            set_metric(vals, 'm_sensor_status', ENTITY_SENSOR_STATUS_MAP.get(raw, 1))
        if vals:
            results.append({
                "dims": {"ip": ip_addr, "sensor_name": name},
                "vals": vals
            })
    monitor_log_snmp(snmp).event(
        "DEBUG", "sensor.entity",
        note=u"%s 传感器（ENTITY-SENSOR-MIB）：输出 %d 行，其中温度 %d 个、风扇 %d 个"
             % (label, len(results), temperature_count, fan_count),
        rows=len(results), temperature=temperature_count, fan=fan_count)
    return results


def monitor_log_snmp(snmp):
    log = getattr(snmp, "log", None)
    return log if isinstance(log, DebugLog) else NULL_LOG


# ============================================================================
# Cisco MDS 采集器 (CISCO-FC-FE-MIB)
# ============================================================================
class CiscoMDSMonitor(object):
    """Cisco MDS 光纤交换机采集器"""

    OID = {
        # 设备基础
        'cpu_usage': '1.3.6.1.4.1.9.9.109.1.1.1.1.8',  # cpmCPUTotal5minRev（表，取第一个）
        'mem_pool_used': '1.3.6.1.4.1.9.9.221.1.1.1.1.18',  # ciscoMemoryPoolUsed
        'mem_pool_free': '1.3.6.1.4.1.9.9.221.1.1.1.1.20',  # ciscoMemoryPoolFree
        'sys_uptime': '1.3.6.1.2.1.1.3.0',
        'oper_status': '1.3.6.1.3.94.1.6.1.5',  # connUnitStatus（表）
        # FC端口 - 通过 ifTable + fcIfTable
        'if_table': '1.3.6.1.2.1.2.2.1',
        'if_desc': 2,           # ifDescr
        'if_oper_status': 8,    # ifOperStatus
        'if_speed': 5,          # ifSpeed
        # fcIfTable (CISCO-FC-FE-MIB)
        'fc_if_table': '1.3.6.1.4.1.9.9.289.1.1.2',
        'fc_if_wwn': '1.3.6.1.4.1.9.9.289.1.1.2.1.3',  # fcIfWwn
        'fc_if_port_mode': '1.3.6.1.4.1.9.9.289.1.1.2.1.5', # fcIfPortMode
        # FC 流量
        'fc_if_c3_in_octets': '1.3.6.1.4.1.9.9.289.1.2.3.1.1',  # fcIfC3InOctets
        'fc_if_c3_out_octets': '1.3.6.1.4.1.9.9.289.1.2.3.1.2', # fcIfC3OutOctets
        'fc_if_c3_discards': '1.3.6.1.4.1.9.9.289.1.2.3.1.5',   # fcIfC3Discards
        # FC 错误
        'fc_if_invalid_crcs': '1.3.6.1.4.1.9.9.289.1.2.1.1.6',   # fcIfInvalidCrcs
        'fc_if_link_failures': '1.3.6.1.4.1.9.9.289.1.2.1.1.1',  # fcIfLinkFailures
        'fc_if_sync_losses': '1.3.6.1.4.1.9.9.289.1.2.1.1.2',    # fcIfSyncLosses
        'fc_if_sig_losses': '1.3.6.1.4.1.9.9.289.1.2.1.1.3',     # fcIfSigLosses
        'fc_if_credit_loss': '1.3.6.1.4.1.9.9.289.1.2.1.1.37',   # fcIfCreditLoss
        'fc_if_fec_uncorrected': '1.3.6.1.4.1.9.9.289.1.2.1.1.43', # fcIfFECUncorrectedBlks
        # 传感器 - ENTITY-SENSOR-MIB
        'ent_phynum_table': '1.3.6.1.2.1.47.1.1.1.1',  # entPhysicalTable
        'ent_phy_name': 7,       # entPhysicalName
        'ent_phy_class': 5,      # entPhysicalClass
        'ent_sensor_value': '1.3.6.1.2.1.99.1.1.1.4',  # entPhySensorValue
        'ent_sensor_status': '1.3.6.1.2.1.99.1.1.1.5',  # entPhySensorStatus
        'ent_sensor_type': '1.3.6.1.2.1.99.1.1.1.3',    # entPhySensorType
    }

    def __init__(self, snmp_client):
        self.snmp = snmp_client

    def collect_system(self, ip_addr):
        """采集设备基础指标"""
        vals = {}

        # CPU - 取第一个实例
        cpu_data = self.snmp.walk(self.OID['cpu_usage'])
        if cpu_data:
            first_key = next(iter(cpu_data))
            set_metric(vals, 'm_cpu_usage', cpu_data[first_key])

        # 内存利用率
        mem_used = self.snmp.walk(self.OID['mem_pool_used'])
        mem_free = self.snmp.walk(self.OID['mem_pool_free'])
        if mem_used and mem_free:
            # 取第一个内存池
            first_key = next(iter(mem_used))
            used = _safe_float(mem_used[first_key])
            free = _safe_float(mem_free.get(first_key))
            total = used + free if used is not None and free is not None else 0
            if total > 0:
                vals['m_mem_usage'] = round(used / total * 100.0, 2)

        # sysUpTime
        result = self.snmp.get(self.OID['sys_uptime'])
        if result.success and result.data is not None:
            # sysUpTime 单位为厘秒，转换为秒；解析异常时跳过避免中断整个采集
            try:
                set_metric(vals, 'm_sys_uptime', result.data, divisor=100.0)
            except (TypeError, ValueError):
                pass

        # connUnitStatus
        status_data = self.snmp.walk(self.OID['oper_status'])
        if status_data:
            first_key = next(iter(status_data))
            status = safe_int(status_data[first_key])
            if status is not None:
                # 1=online, 2=offline, 3=testing, 4=faulty
                vals['m_oper_status'] = 1.0 if status == 1 else 0.0

        if not vals:
            return []
        return [{"dims": {"ip": ip_addr}, "vals": vals}]

    def _get_fc_port_index_map(self):
        """获取FC端口索引到名称的映射"""
        port_names = OrderedDict()
        # 通过 ifDescr 识别 FC 端口
        if_descs = self.snmp.walk(self.OID['if_table'] + '.' + to_text(self.OID['if_desc']))
        for idx, desc in if_descs.items():
            desc_str = to_text(desc).strip('"').strip()
            if desc_str and ('fc' in desc_str.lower() or 'fiber' in desc_str.lower()
                             or 'san' in desc_str.lower() or desc_str.startswith('fc')):
                port_names[idx] = desc_str

        # 如果没有匹配FC端口，取所有非管理口
        if not port_names:
            for idx, desc in if_descs.items():
                desc_str = to_text(desc).strip('"').strip()
                if desc_str and 'mgmt' not in desc_str.lower() and 'loop' not in desc_str.lower():
                    port_names[idx] = desc_str

        return port_names

    def collect_port_status(self, ip_addr):
        """采集FC端口状态指标"""
        port_names = self._get_fc_port_index_map()
        if_oper_statuses = self.snmp.walk(
            self.OID['if_table'] + '.' + to_text(self.OID['if_oper_status']))
        if_speeds = self.snmp.walk(
            self.OID['if_table'] + '.' + to_text(self.OID['if_speed']))
        fc_wwns = self.snmp.walk(self.OID['fc_if_wwn'])

        results = []
        for idx, name in port_names.items():
            vals = {}
            if idx in if_oper_statuses:
                raw_status = safe_int(if_oper_statuses[idx])
                if raw_status is not None:
                    # ifOperStatus: 1=up, 2=down, 3=testing
                    if raw_status == 1:
                        vals['m_port_oper_status'] = 1.0
                        vals['m_port_link_state'] = 1.0
                    elif raw_status == 2:
                        vals['m_port_oper_status'] = 0.0
                        vals['m_port_link_state'] = 0.0
                    elif raw_status == 3:
                        vals['m_port_oper_status'] = 2.0
                        vals['m_port_link_state'] = 0.0
                    else:
                        vals['m_port_oper_status'] = 0.0
                        vals['m_port_link_state'] = 0.0
                    # 1.0.21：状态之外再输出实际状态文本（up / down / testing / unknown …）
                    set_port_state(vals, IF_OPER_STATE_TEXT, raw_status)

            if idx in if_speeds:
                speed_bps = _safe_float(if_speeds[idx])
                if speed_bps is not None:
                    vals['m_port_speed'] = round(speed_bps / 1e9, 2)

            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": name},
                    "vals": vals
                })
        return results

    def collect_port_traffic(self, ip_addr):
        """采集FC端口流量指标"""
        port_names = self._get_fc_port_index_map()
        c3_in = self.snmp.walk(self.OID['fc_if_c3_in_octets'])
        c3_out = self.snmp.walk(self.OID['fc_if_c3_out_octets'])
        c3_discards = self.snmp.walk(self.OID['fc_if_c3_discards'])

        results = []
        for idx, name in port_names.items():
            vals = {}
            if idx in c3_out:
                set_metric(vals, 'm_port_tx_words', c3_out[idx])
            if idx in c3_in:
                set_metric(vals, 'm_port_rx_words', c3_in[idx])
            if idx in c3_discards:
                set_metric(vals, 'm_port_c3_discards', c3_discards[idx])
            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": name},
                    "vals": vals
                })
        return results

    def collect_port_errors(self, ip_addr):
        """采集FC端口错误指标"""
        port_names = self._get_fc_port_index_map()
        invalid_crcs = self.snmp.walk(self.OID['fc_if_invalid_crcs'])
        link_failures = self.snmp.walk(self.OID['fc_if_link_failures'])
        sync_losses = self.snmp.walk(self.OID['fc_if_sync_losses'])
        sig_losses = self.snmp.walk(self.OID['fc_if_sig_losses'])
        credit_loss = self.snmp.walk(self.OID['fc_if_credit_loss'])
        fec_uncorrected = self.snmp.walk(self.OID['fc_if_fec_uncorrected'])

        results = []
        for idx, name in port_names.items():
            vals = {}
            if idx in invalid_crcs:
                set_metric(vals, 'm_port_crc_errors', invalid_crcs[idx])
            if idx in link_failures:
                set_metric(vals, 'm_port_link_failures', link_failures[idx])
            if idx in sync_losses:
                set_metric(vals, 'm_port_sync_losses', sync_losses[idx])
            if idx in sig_losses:
                set_metric(vals, 'm_port_sig_losses', sig_losses[idx])
            if idx in credit_loss:
                set_metric(vals, 'm_port_credit_loss', credit_loss[idx])
            if idx in fec_uncorrected:
                set_metric(vals, 'm_port_fec_uncorrected', fec_uncorrected[idx])
            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": name},
                    "vals": vals
                })
        return results

    def collect_sensors(self, ip_addr):
        """采集传感器指标"""
        ent_phy_names = self.snmp.walk(
            self.OID['ent_phynum_table'] + '.' + to_text(self.OID['ent_phy_name']))
        return entity_sensor_rows(self.snmp, ent_phy_names, ip_addr, u"Cisco MDS")

    def collect_sfp(self, ip_addr):
        """采集SFP光模块指标（Cisco通过ENTITY-SENSOR-MIB间接获取）"""
        # Cisco 没有直接的SFP诊断OID，通过传感器表过滤光模块相关传感器
        ent_phy_names = self.snmp.walk(
            self.OID['ent_phynum_table'] + '.' + to_text(self.OID['ent_phy_name']))
        sensor_values = self.snmp.walk(self.OID['ent_sensor_value'])
        sensor_types = self.snmp.walk(self.OID['ent_sensor_type'])

        results = []
        for idx in sensor_values:
            phy_name = to_text(ent_phy_names.get(idx, idx)).strip('"').strip()
            # 过滤包含 SFP/Transceiver/Power/Temperature/Voltage 的传感器
            lower_name = phy_name.lower()
            if not any(k in lower_name for k in ['sfp', 'transceiver', 'xcvr', 'power', 'temp', 'volt']):
                continue
            vals = {}
            sensor_val = _safe_float(sensor_values[idx])
            if sensor_val is None:
                continue
            s_type = safe_int(sensor_types.get(idx, 0))
            if s_type is None:
                continue
            # EntitySensorDataType: 1=other, 2=unknown, 3=voltsAC, 4=voltsDC, 5=amperes,
            # 6=watts, 7=hertz, 8=celsius, 9=percentRH, 10=rpm, 11=cmm, 12=truthvalue
            if s_type == 8:  # celsius
                vals['m_sfp_temperature'] = sensor_val
            elif s_type in [3, 4]:  # volts
                vals['m_sfp_voltage'] = sensor_val
            elif 'tx' in lower_name or 'transmit' in lower_name:
                vals['m_sfp_tx_power'] = sensor_val
            elif 'rx' in lower_name or 'receive' in lower_name:
                vals['m_sfp_rx_power'] = sensor_val

            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": phy_name},
                    "vals": vals
                })
        return results


# ============================================================================
# 华为自研采集器
# ============================================================================
class HuaweiMonitor(object):
    """华为自研（非OEM）光纤交换机采集器"""

    OID = {
        # 设备基础（华为私有MIB）
        'cpu_usage': '1.3.6.1.4.1.2011.5.25.31.1.1.1.1.5',  # hwEntityCpuUsage（表）
        'mem_usage': '1.3.6.1.4.1.2011.5.25.31.1.1.1.1.7',   # hwEntityMemUsage（表）
        'sys_uptime': '1.3.6.1.2.1.1.3.0',
        # FC端口 - 尝试FCMGMT-MIB标准表
        'conn_unit_table': '1.3.6.1.3.94.1.6',
        'conn_unit_status': 5,
        'conn_unit_name': 3,
        # 端口表 (FCMGMT-MIB)
        'fc_port_table': '1.3.6.1.3.94.1.10.1',
        'fc_port_name': 6,
        'fc_port_oper_status': 7,
        'fc_port_phy_state': 8,
        'fc_port_tx_words': 12,
        'fc_port_rx_words': 13,
        'fc_port_tx_frames': 14,
        'fc_port_rx_frames': 15,
        'fc_port_speed': 11,
        # 传感器
        'ent_sensor_value': '1.3.6.1.2.1.99.1.1.1.4',
        'ent_sensor_status': '1.3.6.1.2.1.99.1.1.1.5',
        'ent_phy_name': '1.3.6.1.2.1.47.1.1.1.1.7',
    }

    def __init__(self, snmp_client):
        self.snmp = snmp_client

    def collect_system(self, ip_addr):
        """采集设备基础指标"""
        vals = {}

        cpu_data = self.snmp.walk(self.OID['cpu_usage'])
        if cpu_data:
            first_key = next(iter(cpu_data))
            set_metric(vals, 'm_cpu_usage', cpu_data[first_key])

        mem_data = self.snmp.walk(self.OID['mem_usage'])
        if mem_data:
            first_key = next(iter(mem_data))
            set_metric(vals, 'm_mem_usage', mem_data[first_key])

        result = self.snmp.get(self.OID['sys_uptime'])
        if result.success and result.data is not None:
            # sysUpTime 单位为厘秒，转换为秒；解析异常时跳过避免中断整个采集
            try:
                set_metric(vals, 'm_sys_uptime', result.data, divisor=100.0)
            except (TypeError, ValueError):
                pass

        if not vals:
            return []
        return [{"dims": {"ip": ip_addr}, "vals": vals}]

    def collect_port_status(self, ip_addr):
        """采集FC端口状态指标"""
        port_names = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_name']))
        port_statuses = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_oper_status']))
        port_phys = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_phy_state']))
        port_speeds = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_speed']))

        results = []
        for idx in port_names:
            name = to_text(port_names.get(idx, idx)).strip('"').strip() or "Port_" + idx
            vals = {}
            if idx in port_statuses:
                raw_status = safe_int(port_statuses[idx])
                if raw_status is not None:
                    # connUnitPortStatus: 1=unknown, 2=unused, 3=ready, 4=warning, 5=failure
                    if raw_status == 3:
                        vals['m_port_oper_status'] = 1.0
                    elif raw_status == 4:
                        vals['m_port_oper_status'] = 5.0  # warning
                    elif raw_status == 5:
                        vals['m_port_oper_status'] = 3.0  # faulty
                    else:
                        vals['m_port_oper_status'] = 0.0
                    # 1.0.21：状态之外再输出实际状态文本（ready / warning / failure / unused / unknown）
                    set_port_state(vals, CONN_UNIT_PORT_STATE_TEXT, raw_status)

            if idx in port_phys:
                set_metric(vals, 'm_port_phy_state', port_phys[idx])
            if idx in port_speeds:
                set_metric(vals, 'm_port_speed', port_speeds[idx])

            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": name},
                    "vals": vals
                })
        return results

    def collect_port_traffic(self, ip_addr):
        """采集FC端口流量指标"""
        port_names = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_name']))
        tx_words = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_tx_words']))
        rx_words = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_rx_words']))
        tx_frames = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_tx_frames']))
        rx_frames = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_rx_frames']))

        results = []
        for idx in port_names:
            name = to_text(port_names.get(idx, idx)).strip('"').strip() or "Port_" + idx
            vals = {}
            if idx in tx_words:
                set_metric(vals, 'm_port_tx_words', tx_words[idx])
            if idx in rx_words:
                set_metric(vals, 'm_port_rx_words', rx_words[idx])
            if idx in tx_frames:
                set_metric(vals, 'm_port_tx_frames', tx_frames[idx])
            if idx in rx_frames:
                set_metric(vals, 'm_port_rx_frames', rx_frames[idx])
            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": name},
                    "vals": vals
                })
        return results

    def collect_port_errors(self, ip_addr):
        """采集FC端口错误指标（华为FCMGMT-MIB无详细错误表）"""
        return []

    def collect_sensors(self, ip_addr):
        """采集传感器指标"""
        phy_names = self.snmp.walk(self.OID['ent_phy_name'])
        return entity_sensor_rows(self.snmp, phy_names, ip_addr, u"华为自研")

    def collect_sfp(self, ip_addr):
        """采集SFP光模块指标（华为无直接SFP诊断OID）"""
        return []


# ============================================================================
# FCMGMT-MIB 标准回退采集器
# ============================================================================
class FCMgmtMonitor(object):
    """FCMGMT-MIB (RFC 2837) 标准采集器，作为回退方案"""

    OID = {
        'sys_uptime': '1.3.6.1.2.1.1.3.0',
        'conn_unit_table': '1.3.6.1.3.94.1.6',
        'conn_unit_status': 5,
        'conn_unit_name': 3,
        # 端口表
        'fc_port_table': '1.3.6.1.3.94.1.10.1',
        'fc_port_name': 6,
        'fc_port_type': 5,
        'fc_port_oper_status': 7,
        'fc_port_tx_words': 12,
        'fc_port_rx_words': 13,
        'fc_port_tx_frames': 14,
        'fc_port_rx_frames': 15,
        'fc_port_speed': 11,
        # 传感器
        'ent_sensor_value': '1.3.6.1.2.1.99.1.1.1.4',
        'ent_sensor_status': '1.3.6.1.2.1.99.1.1.1.5',
        'ent_phy_name': '1.3.6.1.2.1.47.1.1.1.1.7',
    }

    def __init__(self, snmp_client):
        self.snmp = snmp_client

    def collect_system(self, ip_addr):
        """采集设备基础指标"""
        vals = {}
        result = self.snmp.get(self.OID['sys_uptime'])
        if result.success and result.data is not None:
            # sysUpTime 单位为厘秒，转换为秒；解析异常时跳过避免中断整个采集
            try:
                set_metric(vals, 'm_sys_uptime', result.data, divisor=100.0)
            except (TypeError, ValueError):
                pass

        status_data = self.snmp.walk(
            self.OID['conn_unit_table'] + '.' + to_text(self.OID['conn_unit_status']))
        if status_data:
            first_key = next(iter(status_data))
            status = safe_int(status_data[first_key])
            if status is not None:
                vals['m_oper_status'] = 1.0 if status == 1 else 0.0

        if not vals:
            return []
        return [{"dims": {"ip": ip_addr}, "vals": vals}]

    def collect_port_status(self, ip_addr):
        """采集FC端口状态指标"""
        port_names = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_name']))
        port_statuses = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_oper_status']))
        port_speeds = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_speed']))

        results = []
        for idx in port_names:
            name = to_text(port_names.get(idx, idx)).strip('"').strip() or "Port_" + idx
            vals = {}
            if idx in port_statuses:
                raw_status = safe_int(port_statuses[idx])
                if raw_status is not None:
                    if raw_status == 3:
                        vals['m_port_oper_status'] = 1.0
                    elif raw_status == 4:
                        vals['m_port_oper_status'] = 5.0
                    elif raw_status == 5:
                        vals['m_port_oper_status'] = 3.0
                    else:
                        vals['m_port_oper_status'] = 0.0
                    # 1.0.21：状态之外再输出实际状态文本（ready / warning / failure / unused / unknown）
                    set_port_state(vals, CONN_UNIT_PORT_STATE_TEXT, raw_status)
            if idx in port_speeds:
                set_metric(vals, 'm_port_speed', port_speeds[idx])
            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": name},
                    "vals": vals
                })
        return results

    def collect_port_traffic(self, ip_addr):
        """采集FC端口流量指标"""
        port_names = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_name']))
        tx_words = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_tx_words']))
        rx_words = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_rx_words']))
        tx_frames = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_tx_frames']))
        rx_frames = self.snmp.walk(self.OID['fc_port_table'] + '.' + to_text(self.OID['fc_port_rx_frames']))

        results = []
        for idx in port_names:
            name = to_text(port_names.get(idx, idx)).strip('"').strip() or "Port_" + idx
            vals = {}
            if idx in tx_words:
                set_metric(vals, 'm_port_tx_words', tx_words[idx])
            if idx in rx_words:
                set_metric(vals, 'm_port_rx_words', rx_words[idx])
            if idx in tx_frames:
                set_metric(vals, 'm_port_tx_frames', tx_frames[idx])
            if idx in rx_frames:
                set_metric(vals, 'm_port_rx_frames', rx_frames[idx])
            if vals:
                results.append({
                    "dims": {"ip": ip_addr, "port_name": name},
                    "vals": vals
                })
        return results

    def collect_port_errors(self, ip_addr):
        """FCMGMT-MIB无详细错误表"""
        return []

    def collect_sensors(self, ip_addr):
        """采集传感器指标"""
        phy_names = self.snmp.walk(self.OID['ent_phy_name'])
        return entity_sensor_rows(self.snmp, phy_names, ip_addr, u"FCMGMT 回退")

    def collect_sfp(self, ip_addr):
        """FCMGMT-MIB无SFP诊断表"""
        return []


# ============================================================================
# IF-MIB 接口指标（对齐 Zabbix「TEMP_PBC_FC_Brocade FC SNMP」的 net.if.discovery）
# ============================================================================
# 静态列：只走一次
IF_STATIC_OID = OrderedDict((
    ('name', '1.3.6.1.2.1.31.1.1.1.1'),        # ifName
    ('type', '1.3.6.1.2.1.2.2.1.3'),           # ifType
    ('admin', '1.3.6.1.2.1.2.2.1.7'),          # ifAdminStatus
    ('oper', '1.3.6.1.2.1.2.2.1.8'),           # ifOperStatus
    ('speed', '1.3.6.1.2.1.31.1.1.1.15'),      # ifHighSpeed（Mbps）
))
# 计数列：sampleInterval>0 时二次采样，差值算速率
IF_COUNTER_OID = OrderedDict((
    ('m_if_in_bytes', '1.3.6.1.2.1.31.1.1.1.6'),     # ifHCInOctets
    ('m_if_out_bytes', '1.3.6.1.2.1.31.1.1.1.10'),   # ifHCOutOctets
    ('m_if_in_errors', '1.3.6.1.2.1.2.2.1.14'),      # ifInErrors
    ('m_if_out_errors', '1.3.6.1.2.1.2.2.1.20'),     # ifOutErrors
    ('m_if_in_discards', '1.3.6.1.2.1.2.2.1.13'),    # ifInDiscards
    ('m_if_out_discards', '1.3.6.1.2.1.2.2.1.19'),   # ifOutDiscards
))
# Zabbix 发现规则过滤：ifType=56（fibreChannel）且 ifAdminStatus=1（up）
IF_TYPE_FIBRE_CHANNEL = 56
IF_ADMIN_UP = 1
IF_STAGE_LABEL = u"接口指标(IF-MIB)"


def collect_if_metrics(snmp_client, ip_addr, sample_interval=0, log=None):
    """采集 IF-MIB 光纤通道接口的流量/错误/丢包/速率/状态，以及带宽利用率与错误率。

    sample_interval>0：对计数列二次采样，速率 = Δ计数 / Δ秒；
    利用率 = (Δ字节 / Δ秒) × 8 ÷ (ifHighSpeed × 1e6) × 100。Δ秒≤0、计数回绕、速率≤0 时不输出速率类指标。
    """
    log = log if log is not None else monitor_log_snmp(snmp_client)
    static = OrderedDict((key, snmp_client.walk(oid)) for key, oid in IF_STATIC_OID.items())
    names = static['name']
    if not names:
        log.problem("IF_TABLE_EMPTY", u"IF-MIB 接口表没有数据：未输出 m_if_* 指标",
                    u"设备的 ifName（1.3.6.1.2.1.31.1.1.1.1）walk 无返回，可能是 SNMP 视图不含 IF-MIB 或设备不支持",
                    u"在执行节点执行 snmpwalk -v <版本> -c <团体名> udp:<ip>:<port> 1.3.6.1.2.1.31.1.1.1.1 确认有返回；"
                    u"设备不提供 IF-MIB 时 m_if_* 指标为空属预期，不影响其它指标", level="WARN")
        return []
    counters_first = OrderedDict((key, snmp_client.walk(oid)) for key, oid in IF_COUNTER_OID.items())
    first_time = time.time()
    counters_second = counters_first
    second_time = first_time
    if sample_interval > 0:
        log.event("DEBUG", "if.sample", note=u"IF-MIB 二次采样：等待 %d 秒后重新读取计数列" % sample_interval)
        time.sleep(sample_interval)
        counters_second = OrderedDict((key, snmp_client.walk(oid)) for key, oid in IF_COUNTER_OID.items())
        second_time = time.time()
    elapsed = second_time - first_time
    skipped_type = skipped_admin = 0
    results = []
    for idx, raw_name in names.items():
        if static['type'] and safe_int(static['type'].get(idx)) != IF_TYPE_FIBRE_CHANNEL:
            skipped_type += 1
            continue
        if static['admin'] and safe_int(static['admin'].get(idx)) != IF_ADMIN_UP:
            skipped_admin += 1
            continue
        if_name = to_text(raw_name).strip('"').strip() or ("if_" + idx)
        vals = OrderedDict()
        for key in IF_COUNTER_OID:
            if idx in counters_first[key]:
                set_metric(vals, key, counters_first[key][idx])
        speed = _safe_float(static['speed'].get(idx))
        if speed is not None:
            vals['m_if_speed'] = speed
        oper = safe_int(static['oper'].get(idx))
        if oper is not None:
            vals['m_if_oper_status'] = float(oper)
            # 1.0.21：状态码之外再输出实际状态文本（up / down / testing / unknown …）
            set_port_state(vals, IF_OPER_STATE_TEXT, oper, K_IF_OPER_STATE)
        if elapsed > 0:
            # 只对字节列（算利用率）和错误列（算错误率）求速率；丢包保持累计值，与指标定义一致
            for key in ('m_if_in_bytes', 'm_if_out_bytes', 'm_if_in_errors', 'm_if_out_errors'):
                if idx not in counters_first[key] or idx not in counters_second[key]:
                    continue
                rate = _counter_rate(_safe_float(counters_first[key][idx]), _safe_float(counters_second[key][idx]), elapsed)
                if rate is None:
                    continue
                if key == 'm_if_in_bytes':
                    target = 'm_if_in_utilization'
                elif key == 'm_if_out_bytes':
                    target = 'm_if_out_utilization'
                elif key == 'm_if_in_errors':
                    target = 'm_if_in_errors_rate'
                else:
                    target = 'm_if_out_errors_rate'
                if target.endswith('_utilization'):
                    if speed is not None and speed > 0:
                        vals[target] = rate * 8.0 / (speed * 1000000.0) * 100.0
                else:
                    vals[target] = rate
        if vals:
            results.append({"dims": {"ip": ip_addr, "if_name": if_name}, "vals": vals})
    log.event(
        "DEBUG", "if.metrics",
        note=u"IF-MIB：发现 %d 个接口，按 Zabbix 口径保留 ifType=56（光纤通道）且管理状态 up 的 %d 个"
             u"（跳过类型不符 %d 个、管理 Down %d 个），输出 %d 行，采样间隔 %.0f 秒"
             % (len(names), len(names) - skipped_type - skipped_admin, skipped_type, skipped_admin,
                len(results), elapsed),
        discovered=len(names), skipped_type=skipped_type, skipped_admin=skipped_admin, rows=len(results))
    if not results:
        log.problem("IF_NO_FIBRE_CHANNEL_PORT",
                    u"IF-MIB 有 %d 个接口，但没有 ifType=56（光纤通道）且管理状态 up 的接口：未输出 m_if_* 指标" % len(names),
                    u"设备只暴露管理以太网口，或光纤通道口在管理上是 Down 的；也可能设备不支持 ifHCInOctets/ifHighSpeed",
                    u"在执行节点执行 snmpwalk -v <版本> -c <团体名> udp:<ip>:<port> 1.3.6.1.2.1.2.2.1.3 查看 ifType，"
                    u"确认是否有取值 56 的接口；没有则 m_if_* 指标为空属预期，不影响其它指标", level="WARN")
    return results


def _counter_rate(first, second, elapsed):
    """Δ计数 / Δ秒；缺值、Δ秒≤0、计数回绕（Δ<0）返回 None，不补零。"""
    if first is None or second is None or elapsed <= 0:
        return None
    delta = second - first
    if delta < 0:
        return None
    return delta / elapsed


# ============================================================================
# 采集入口
# ============================================================================
VENDOR_MONITOR_MAP = {
    VENDOR_BROCADE: BrocadeMonitor,
    VENDOR_CISCO: CiscoMDSMonitor,
    VENDOR_HUAWEI: HuaweiMonitor,
    VENDOR_FCMGMT: FCMgmtMonitor,
}

STAGES = ('collect_system', 'collect_port_status', 'collect_port_traffic',
          'collect_port_errors', 'collect_sensors', 'collect_sfp')
STAGE_LABEL = {
    'collect_system': u"设备基础",
    'collect_port_status': u"FC端口状态",
    'collect_port_traffic': u"FC端口流量",
    'collect_port_errors': u"FC端口错误",
    'collect_sensors': u"传感器",
    'collect_sfp': u"SFP光模块",
}


VENDOR_LABEL = {
    VENDOR_BROCADE: 'Brocade',
    VENDOR_CISCO: 'Cisco',
    VENDOR_HUAWEI: 'Huawei',
    VENDOR_FCMGMT: 'FCMGMT',
}


def metric_counts(rows):
    counts = {}
    for row in rows:
        for key in row.get("vals", {}):
            counts[key] = counts.get(key, 0) + 1
    return counts


def note_state(log, key, value):
    """把阶段结果记进 DEBUG 结论用的 state（main 里挂在 log.state 上）；没有就不记。"""
    state = getattr(log, "state", None)
    if state is None:
        return
    if key == "failed_stage":
        state["failed_stages"].append(value)
    elif key == "stage_row":
        state["stage_rows"][value[0]] = value[1]
    else:
        state[key] = value


def preflight(snmp_client, log=None):
    """一次只读SNMP认证检查，预算3秒、零重试，失败不进入业务采集。"""
    log = log if log is not None else monitor_log_snmp(snmp_client)
    timeout, retries = snmp_client.timeout, snmp_client.retries
    snmp_client.timeout, snmp_client.retries = 3, 0
    try:
        result = snmp_client.get('1.3.6.1.2.1.1.1.0')
        if not result.success or missing_value(result.data):
            raise SnmpUnavailable(u'[preflight] SNMP检查失败: ' + safe_text(result.error or u'基础OID无有效数据'))
        log.event("DEBUG", "preflight", note=u"SNMP 前置检查通过：sysDescr 可读（超时 3 秒、零重试）", sys_descr=safe_text(result.data)[:80])
        LOGGER.debug(u'[preflight] SNMP认证检查通过')
    finally:
        snmp_client.timeout, snmp_client.retries = timeout, retries


def mark_snmp_available(records, ip_addr):
    """SNMP 可达：并入设备级记录；没有设备级记录时单独出一行。"""
    for record in records:
        if record.get("dims") == {"ip": ip_addr}:
            record.setdefault("vals", {})["m_snmp_available"] = 1.0
            return
    records.append({"dims": {"ip": ip_addr}, "vals": {"m_snmp_available": 1.0}})


def collect_all(snmp_client, ip_addr, sample_interval=0, log=None):
    """按阶段隔离可选采集异常，保留已采集结果；全空不伪报成功。

    sample_interval>0 时对 IF-MIB 计数列二次采样并计算速率类指标；默认 0 只输出累计值。
    前置检查失败抛 SnmpUnavailable，由 main() 输出 m_snmp_available=0 与 Ping 指标。
    """
    log = log if log is not None else monitor_log_snmp(snmp_client)
    preflight(snmp_client, log)
    vendor = detect_vendor(snmp_client)
    LOGGER.debug('[collect_all] vendor=%s', vendor)
    log.event("DEBUG", "vendor", vendor=vendor,
              note=u"品牌探测：sysObjectID 命中厂商 %s，使用 %s 分支" % (vendor, VENDOR_DESCRIPTION.get(vendor, vendor)))
    note_state(log, "vendor", vendor)
    note_state(log, "vendor_label", VENDOR_LABEL.get(vendor, vendor))
    monitor_cls = VENDOR_MONITOR_MAP.get(vendor, FCMgmtMonitor)
    monitor = monitor_cls(snmp_client)
    records = []
    errors = []
    for stage in STAGES:
        log.event("DEBUG", stage, note=u"阶段【%s】开始" % STAGE_LABEL[stage])
        try:
            current = getattr(monitor, stage)(ip_addr)
            records.extend(current)
            LOGGER.debug('[collect_all.%s] rows=%s', stage, len(current))
            log.event("DEBUG", stage, note=u"阶段【%s】完成：输出 %d 行，指标 %s"
                      % (STAGE_LABEL[stage], len(current), describe_counts(metric_counts(current))),
                      rows=len(current), metrics=metric_counts(current))
            note_state(log, "stage_row", (stage, len(current)))
        except Exception:
            error = '[collect_all.%s] %s' % (stage, redact(traceback.format_exc()))
            errors.append(error)
            LOGGER.warning('%s', error)
            log.traceback_event("ERROR", stage, "[collect_all.%s]" % stage)
            log.problem("STAGE_FAILED",
                        u"阶段【%s】抛出异常，该阶段指标本轮不输出" % STAGE_LABEL[stage],
                        u"脚本在该阶段遇到未预期的数据，位置见 [DEBUG] 行里的 traceback 末行",
                        u"其余阶段指标已正常输出；把本段 DEBUG 输出（含 traceback 与上方最近的 [OUTPUT] 命令原文）发给开发人员定位")
            note_state(log, "failed_stage", STAGE_LABEL[stage])
    log.event("DEBUG", "if_metrics", note=u"阶段【%s】开始" % IF_STAGE_LABEL)
    try:
        current = collect_if_metrics(snmp_client, ip_addr, sample_interval, log)
        records.extend(current)
        log.event("DEBUG", "if_metrics", note=u"阶段【%s】完成：输出 %d 行，指标 %s"
                  % (IF_STAGE_LABEL, len(current), describe_counts(metric_counts(current))),
                  rows=len(current), metrics=metric_counts(current))
        note_state(log, "stage_row", ("if_metrics", len(current)))
    except Exception:
        error = '[collect_all.if_metrics] %s' % redact(traceback.format_exc())
        errors.append(error)
        LOGGER.warning('%s', error)
        log.traceback_event("ERROR", "if_metrics", "[collect_all.if_metrics]")
        log.problem("STAGE_FAILED",
                    u"阶段【%s】抛出异常，该阶段指标本轮不输出" % IF_STAGE_LABEL,
                    u"脚本在该阶段遇到未预期的数据，位置见 [DEBUG] 行里的 traceback 末行",
                    u"其余阶段指标已正常输出；把本段 DEBUG 输出（含 traceback 与上方最近的 [OUTPUT] 命令原文）发给开发人员定位")
        note_state(log, "failed_stage", IF_STAGE_LABEL)
    if not records:
        raise RuntimeError(redact(u'[collect_all] 所有指标均无有效数据\n' + u'\n'.join(safe_text(item) for item in errors)))
    mark_snmp_available(records, ip_addr)
    return records


def describe_counts(counts):
    """把 {指标: 行数} 压成一行短叙事，例如 m_port_speed×24, m_port_oper_status×24。"""
    if not counts:
        return u"无"
    return u", ".join(u"%s×%d" % (safe_text(key), counts[key]) for key in sorted(counts))


# ============================================================================
# ICMP Ping（复用 Hub「主机Ping监控」0.1.0 的命令与解析；指标名保持一致）
# ============================================================================
PING_LOSS_PATTERN = re.compile(r"([0-9]+(?:\.[0-9]+)?)%\s*packet loss")
PING_RTT_PATTERN = re.compile(r"=\s*([0-9.]+)\s*/\s*([0-9.]+)\s*/\s*([0-9.]+)")


def find_ping_command():
    """只在 Agent 进程的 PATH 里找 ping；找不到就不做 Ping（不猜 /bin、/usr/bin）。"""
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        directory = to_text(directory).strip()
        if not directory:
            continue
        candidate = os.path.join(directory, "ping")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def parse_ping_output(text, returncode):
    """解析 Linux ping 输出：返回 (可达, 丢包率, 平均时延毫秒或 None)。"""
    loss_match = PING_LOSS_PATTERN.search(text)
    loss = float(loss_match.group(1)) if loss_match else (0.0 if returncode == 0 else 100.0)
    rtt = PING_RTT_PATTERN.search(text)
    average = float(rtt.group(2)) if rtt else None
    return (1.0 if returncode == 0 and loss < 100.0 else 0.0), loss, average


def run_ping(ip, count, timeout, log=None):
    """返回 (指标值字典, 状态)；状态：ok / down / missing / error。全部丢包时只出 ping_available=0。"""
    log = log if log is not None else NULL_LOG
    executable = find_ping_command()
    if not executable:
        log.problem("PING_COMMAND_MISSING",
                    u"执行节点的 PATH 里找不到 ping 命令，本轮不输出 Ping 指标",
                    u"Agent 进程的环境变量 PATH 中没有可执行的 ping（未安装 iputils，或 Agent 启动时没有继承 /bin、/usr/bin）",
                    u"在执行节点执行 which ping 确认；没有就安装 iputils（Linux），或把 ping 所在目录加入 Agent 进程的 PATH 后重启 Agent；"
                    u"SNMP 类指标不受影响", level="WARN")
        return {}, "missing"
    command = [executable, "-n", "-c", to_text(count), "-W", to_text(timeout), to_text(ip)]
    budget = count * timeout + 2
    # -W 是单个包的等待秒数；进程期限 = 包数 × 单包超时 + 2 秒
    ping_note = u"%s 个包 × -W %s 秒 + 2 秒" % (count, timeout)
    process = None
    expired = threading.Event()

    def stop_process():
        if process.poll() is None:
            expired.set()
            try:
                process.kill()
            except OSError:
                pass

    started = time.time()
    try:
        args = [to_text(value) for value in command]
        if sys.version_info[0] < 3:
            args = [value.encode('utf-8') for value in args]
        process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        timer = threading.Timer(budget, stop_process)
        timer.daemon = True
        timer.start()
        try:
            stdout, stderr = process.communicate()
        finally:
            timer.cancel()
        output = to_text(stdout).strip()
        error = to_text(stderr).strip()
        if expired.is_set():
            log.command("ping", command, budget, None, time.time() - started, output, error, timed_out=True,
                        note=ping_note)
            log.problem("PING_TIMEOUT", u"ping 进程 %d 秒内没有结束，已终止；按不可达处理" % budget,
                        u"执行节点到设备的 ICMP 长时间无响应或网络抖动",
                        u"在执行节点手动执行 %s 查看实际耗时；网络恢复后下一轮采集自动回到可达" % u" ".join(to_text(item) for item in command),
                        level="WARN")
            return {"ping_available": 0.0}, "down"
        log.command("ping", command, budget, process.returncode, time.time() - started, output, error, note=ping_note)
        available, loss, average = parse_ping_output(u"%s\n%s" % (output, error), process.returncode)
        if available == 1.0:
            values = {"ping_available": 1.0, "ping_packet_loss_pct": loss}
            if average is not None:
                values["ping_rtt_avg_ms"] = average
            log.event("DEBUG", "ping", note=u"Ping %s：发出 %d 个包，可达，丢包 %.1f%%，平均时延 %s ms"
                      % (ip, count, loss, u"%.3f" % average if average is not None else u"-"),
                      available=1.0, loss=loss, rtt_avg_ms=average, packets=count)
            return values, "ok"
        log.problem("PING_UNREACHABLE", u"Ping %s 不可达：丢包 %.0f%%（%d 个包，单次超时 %d 秒）" % (ip, loss, count, timeout),
                    u"执行节点到设备的 ICMP 不通：设备宕机/重启、管理网中断，或网络设备/防火墙未放行执行节点到设备的 ICMP",
                    u"在执行节点手动执行 %s，并结合 m_snmp_available 判断：SNMP 也不可达多为设备或管理网故障；"
                    u"SNMP 可达而 Ping 不通则是 ICMP 被策略拦截" % u" ".join(to_text(item) for item in command),
                    level="WARN")
        return {"ping_available": 0.0}, "down"
    except Exception:
        log.traceback_event("ERROR", "ping", "[run_ping]")
        log.problem("PING_COMMAND_FAILED", u"ping 命令启动失败，本轮不输出 Ping 指标",
                    u"执行节点的 ping 无法运行（权限不足、缺少系统库或被安全策略禁止原始套接字）",
                    u"在执行节点用运行 Agent 的同一用户手动执行 ping -c 3 <设备IP>；报权限错误时给 ping 加 setuid 或放行 ICMP；"
                    u"SNMP 类指标不受影响")
        return {}, "error"


# ============================================================================
# DEBUG 输出：VERDICT / DIAGNOSIS / SUMMARY
# ============================================================================
EXPECTED_METRICS = (
    "m_cpu_usage", "m_mem_usage", "m_sys_uptime", "m_oper_status", "m_domain_id",
    "m_snmp_available", "ping_available", "ping_packet_loss_pct", "ping_rtt_avg_ms",
    "m_port_oper_status", "m_port_oper_state", "m_port_phy_state", "m_port_link_state", "m_port_speed", "m_port_login_count",
    "m_port_tx_words", "m_port_rx_words", "m_port_tx_frames", "m_port_rx_frames",
    "m_port_c3_discards", "m_port_no_tx_credits",
    "m_port_crc_errors", "m_port_enc_in_errors", "m_port_enc_out_errors", "m_port_trunc_frames",
    "m_port_too_long_frames", "m_port_bad_eof", "m_port_link_failures", "m_port_sync_losses",
    "m_port_sig_losses", "m_port_credit_loss", "m_port_fec_uncorrected",
    "m_sensor_value", "m_sensor_status", "m_sensor_temperature", "m_sensor_fan_speed",
    "m_sfp_temperature", "m_sfp_voltage", "m_sfp_tx_power", "m_sfp_rx_power",
    "m_sfp_rxpower_state", "m_sfp_txpower_state",
    "m_if_in_bytes", "m_if_out_bytes", "m_if_in_errors", "m_if_out_errors",
    "m_if_in_discards", "m_if_out_discards", "m_if_speed", "m_if_oper_status", "m_if_oper_state",
    "m_if_in_utilization", "m_if_out_utilization", "m_if_in_errors_rate", "m_if_out_errors_rate",
)
CISCO_ONLY_METRICS = ("m_port_link_failures", "m_port_sync_losses", "m_port_sig_losses",
                      "m_port_credit_loss", "m_port_fec_uncorrected")
IF_RATE_METRICS = ("m_if_in_utilization", "m_if_out_utilization", "m_if_in_errors_rate", "m_if_out_errors_rate")
BROCADE_ONLY_METRICS = ("m_domain_id",)


def diagnose_snmp_unavailable(log, error, config):
    """SNMP 前置检查失败的原因与处理建议（按 net-snmp 的报错形态区分）。"""
    lowered = error.lower()
    if "timeout" in lowered:
        cause = (u"执行节点到设备 %s:%s 的 SNMP（UDP）没有响应：网络不通、设备未开 SNMP 或访问列表未放行执行节点；"
                 u"SNMPv3 认证参数错误时 net-snmp 也表现为超时" % (config["ip"], config["port"]))
    elif "no such" in lowered or u"无有效数据" in error or "end of mib" in lowered:
        cause = (u"设备有响应，但 sysDescr（1.3.6.1.2.1.1.1.0）取不到值：多为 SNMP 版本或团体名不匹配"
                 u"（例如用 v1 查只开了 v2c 的设备、只读团体名写错）")
    else:
        cause = u"snmpget 返回错误：%s" % safe_text(error)[:200]
    if config["version"] == "3":
        check = u"snmpget -v 3 -u <安全名> -l <安全级别> -A <认证密钥> -X <隐私密钥> udp:%s:%s 1.3.6.1.2.1.1.1.0" % (config["ip"], config["port"])
        fields = u"auth.snmpVersion=3、auth.securityName、auth.authKey/privKey 及认证/加密协议"
    else:
        check = u"snmpget -v %s -c <团体名> udp:%s:%s 1.3.6.1.2.1.1.1.0" % (config["version"], config["ip"], config["port"])
        fields = u"ip、snmpPort、auth.snmpVersion、auth.community"
    log.problem("SNMP_UNREACHABLE",
                u"SNMP 前置检查失败：%s" % safe_text(error),
                cause,
                u"先在执行节点执行 “%s”；能读到说明是任务参数问题，核对 CMDB 实例的 %s；"
                u"读不到则在设备侧确认 SNMP 已开启并允许执行节点地址，同时检查网络策略。本轮只输出了 Ping 指标"
                % (check, fields))


def verdict_lines(records, state, missing):
    """一眼结论：本轮成功还是失败、哪台设备、什么错、先改什么。放在 DEBUG 输出最前面。"""
    target = u"%s:%s" % (state.get("ip"), state.get("port"))
    ping_state = state.get("ping_state")
    ping_text = {
        "ok": u"Ping 可达（丢包 %s%%，平均时延 %s ms）" % (
            state.get("ping_loss"), state.get("ping_rtt") if state.get("ping_rtt") is not None else u"-"),
        "down": u"Ping 不可达（丢包 100%）",
        "missing": u"Ping 未执行（执行节点 PATH 中没有 ping 命令）",
        "error": u"Ping 未执行（ping 命令启动失败）",
    }.get(ping_state, u"Ping 未执行（采集在 Ping 之前已结束）")
    if ping_state == "down" and state.get("ping_loss") is not None:
        ping_text = u"Ping 不可达（丢包 %s%%）" % state.get("ping_loss")
    lines = []
    if state.get("snmp_ok") is False:
        lines.append(u"[VERDICT] 采集失败：设备 %s 的 SNMP 前置检查没通过（%s），本轮只输出 SNMP可达性=0 与 Ping 指标。"
                     % (target, state.get("snmp_error") or u"未知原因"))
        lines.append(u"[VERDICT] 下一步：按 [DIAGNOSIS] 第 1 条的处理建议核对设备地址、SNMP 端口与认证参数。%s。" % ping_text)
        return lines
    rows = state.get("stage_rows") or {}
    parts = []
    for stage in list(STAGES) + ["if_metrics"]:
        if stage in rows:
            parts.append(u"%s=%d行" % (STAGE_LABEL.get(stage, IF_STAGE_LABEL), rows[stage]))
    failed = state.get("failed_stages") or []
    head = (u"[VERDICT] 采集部分成功：设备 %s（品牌 %s）输出 %d 行指标，其中 %d 个阶段抛出异常（%s）。"
            % (target, state.get("vendor_label"), len(records), len(failed), u"、".join(failed))
            if failed else
            u"[VERDICT] 采集成功：设备 %s（品牌 %s）输出 %d 行指标。" % (target, state.get("vendor_label"), len(records)))
    lines.append(head)
    lines.append(u"[VERDICT] 阶段：%s。" % (u"；".join(parts) or u"无"))
    lines.append(u"[VERDICT] %s。" % ping_text)
    if missing:
        lines.append(u"[VERDICT] 未输出 %d 个指标，原因见 [SUMMARY]；需要关注的见 [DIAGNOSIS]。" % len(missing))
    if state.get("sfp_power_skipped"):
        lines.append(u"[VERDICT] SFP 收/发光功率只对在线端口输出：%d 个非在线端口的读数未输出（端口没起来时模块无光，"
                     u"读到的是底数，不是有效值）。" % state["sfp_power_skipped"])
    power_states = state.get("sfp_power_states") or {}
    parts = [u"%s——%s" % (direction, state_counts_text(power_states[direction]))
             for direction in (u"接收", u"发射") if power_states.get(direction)]
    if parts:
        lines.append(u"[VERDICT] SFP 光功率状态：%s。" % u"；".join(parts))
    return lines


def _missing_reason(key, state):
    """DEBUG 摘要里解释某个指标为什么没输出。"""
    ping_state = state.get("ping_state")
    if key in ("ping_packet_loss_pct", "ping_rtt_avg_ms"):
        if ping_state == "down":
            return u"Ping：全部丢包，按设计只输出 ping_available，避免与不可达告警重复"
        if ping_state == "missing":
            return u"Ping：执行节点 PATH 中没有 ping 命令"
        if ping_state == "error":
            return u"Ping：ping 命令启动失败"
        return u"Ping：平均时延解析不到（设备全部不回包或 ping 输出格式异常）"
    if key == "ping_available":
        return u"Ping：执行节点 PATH 中没有 ping 命令或 ping 无法执行" if ping_state in ("missing", "error") else u"Ping：采集在 Ping 之前已结束"
    if key == "m_snmp_available":
        return u"采集状态：采集在前置检查之前已失败"
    if key in IF_RATE_METRICS:
        if state.get("sample_interval") == 0:
            return u"接口速率类：sampleInterval=0，未做二次采样"
        return u"接口速率类：采样间隔内计数无有效增量、接口速率（ifHighSpeed）为 0 或接口未输出"
    if key.startswith("m_if_"):
        if key == K_IF_OPER_STATE:
            return u"IF-MIB：未发现 ifType=56（光纤通道）且管理状态 up 的接口，或接口运行状态取不到（实际状态与接口运行状态成对输出）"
        return u"IF-MIB：未发现 ifType=56（光纤通道）且管理状态 up 的接口，或设备不支持该 OID"
    if key in CISCO_ONLY_METRICS:
        return u"Cisco MDS 专属指标：当前品牌分支不输出"
    if key in BROCADE_ONLY_METRICS:
        return u"Brocade 专属指标：当前品牌分支不输出"
    if key == "m_sensor_temperature":
        return u"传感器：设备没有温度类传感器"
    if key == "m_sensor_fan_speed":
        return u"传感器：设备没有风扇类传感器"
    if key in ("m_sensor_value", "m_sensor_status"):
        return u"传感器：设备未提供传感器表"
    if key in (K_SFP_RX_POWER_STATE, K_SFP_TX_POWER_STATE):
        return (u"SFP 光功率状态：只在 Brocade 分支计算（Cisco MDS 分支光功率读数的单位没有验证，不算状态）；"
                u"Brocade 的非在线端口不输出，在线端口未插光模块时没有读数、也没有状态")
    if key in ("m_sfp_rx_power", "m_sfp_tx_power") and state.get("sfp_power_skipped"):
        return (u"SFP 光功率：只对在线端口输出；%d 个非在线端口有读数但未输出（端口没起来时模块无光，"
                u"读到的是底数）；在线端口未插光模块，或该品牌没有 SFP 诊断表" % state["sfp_power_skipped"])
    if key.startswith("m_sfp_"):
        return u"SFP：设备未提供 SFP 诊断 OID（端口未插光模块或该品牌无此表）"
    if key == K_PORT_OPER_STATE:
        return u"FC 端口：设备未提供端口运行状态 OID，或返回的状态码不是整数（实际状态与端口运行状态成对输出）"
    if key.startswith("m_port_"):
        return u"FC 端口：设备未提供该 OID 或当前品牌分支不实现"
    return u"设备基础：设备未提供该 OID"


def emit(records, log, state):
    """非 DEBUG：stdout 纯 JSON；DEBUG：COLLECT_ERROR: 协议 + METRICS: 尾部 JSON。"""
    emitted = set(key for row in records for key in row["vals"])
    missing = [key for key in EXPECTED_METRICS if key not in emitted]
    if log.enabled:
        # DEBUG 模式：故意按 COLLECT_ERROR: 协议输出，前端把 stdout 全文当错误正文直接展示。
        write_out("COLLECT_ERROR:\n")
        for line in verdict_lines(records, state, missing):
            write_out(line + "\n")
        for line in log.diagnosis_lines():
            write_out(line + "\n")
        for line in log.render():
            write_out(line + "\n")
        write_out(u"[SUMMARY] version=%s python=%s records=%d metrics=%d/%d missing=%d problems=%d elapsed=%ss\n" % (
            VERSION, safe_text(sys.version.split()[0]), len(records), len(emitted), len(EXPECTED_METRICS),
            len(missing), len(log.problems), state.get("elapsed")))
        groups = OrderedDict()
        for key in missing:
            groups.setdefault(_missing_reason(key, state), []).append(key)
        for reason in groups:
            write_out(u"[SUMMARY] 未输出 %d 项（%s）：%s\n" % (len(groups[reason]), reason, ", ".join(groups[reason])))
        write_out("METRICS:\n")
        write_out(json.dumps(records, ensure_ascii=True))
        write_out("\n")
    else:
        write_out(json.dumps(records, ensure_ascii=True, allow_nan=False))
        write_out("\n")
    sys.stdout.flush()


def fatal(log, state, exc, fix=None):
    """顶层致命错误：COLLECT_ERROR: + traceback + 已缓冲诊断 + 处理建议；退出码保持 0（前端才能看到正文）。"""
    try:
        write_out("COLLECT_ERROR:\n")
        # 日志纪律：函数标记 + 完整 traceback（只打 str(e) 无法定位到函数与行）
        # 异常摘要按 UTF-8 原样输出（py2 的 traceback 会把中文异常消息转义成 \uXXXX，这一行保证能读懂）
        write_out(u"[ERROR] [main] 采集中断: %s: %s\n" % (type(exc).__name__, redact(single_line(exc))))
        write_out(redact(traceback.format_exc()))
        if fix is None:
            if isinstance(exc, ConfigError):
                fix = exc.fix
            else:
                fix = (u"把 logLevel 设为 DEBUG 重新采集并把本段输出发给开发人员；常见原因：任务参数非法、执行节点缺少 net-snmp（snmpget/snmpwalk）"
                       u"或 Python 标准库权限、Agent 运行环境异常。逐条核对上方 traceback 最后一个 File 行对应的函数名")
        if isinstance(exc, ConfigError):
            symptom, cause = u"任务参数不合法：%s" % safe_text(exc), u"采集任务参数不满足约束"
        else:
            symptom, cause = u"采集脚本异常终止：%s: %s" % (type(exc).__name__, safe_text(exc)), u"脚本运行时错误，位置见 traceback 末行"
        log.problem("FATAL", symptom, cause, fix)
        if log.enabled:
            write_out(u"[VERDICT] 采集中断：设备 %s:%s 未能完成采集，本轮不输出指标。\n"
                      % (state.get("ip") or u"-", state.get("port") or u"-"))
            for line in log.diagnosis_lines():
                write_out(line + "\n")
            for line in log.render():
                write_out(line + "\n")
        sys.stdout.flush()
    except Exception:
        pass


class SafeArgumentParser(argparse.ArgumentParser):
    """帮助与版本信息写 stdout 时按 UTF-8 字节输出，兼容 Python 2 的 ASCII 终端。"""

    def _print_message(self, message, file=None):
        if not message:
            return
        target = sys.stdout if file is None else file
        if PY2 and isinstance(message, text_type):
            message = message.encode("utf-8")
        target.write(message)


def main(argv=None):
    parser = SafeArgumentParser(
        prog=safe_text(os.path.basename(sys.argv[0])),
        description=u'光纤交换机SNMP监控。参数由EASYOPS_COLLECTOR_*环境变量提供，凭证不写命令行。',
        epilog=u'示例：EASYOPS_COLLECTOR_ip=192.0.2.10 EASYOPS_COLLECTOR_port=161 python 光纤交换机监控.py\n'
              u'团体名/认证密钥通过环境变量注入。前置检查3秒、零重试，正式命令默认10秒。\n'
              u'成功stdout为JSON数组；SNMP前置检查失败时仍输出JSON（m_snmp_available=0 与 Ping 指标）；'
              u'其余失败stdout为COLLECT_ERROR和脱敏traceback，均退出0供平台展示。\n'
              u'新增任务参数：pingCount（默认3）、pingTimeout（默认2秒）、sampleInterval（默认10秒，0表示不算速率）。\n'
              u'命令行参数错误退出2；Ctrl+C可停止。logLevel默认ERROR，DEBUG按COLLECT_ERROR协议输出逐步骤诊断，指标在METRICS:之后。',
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--version', action='version', version=VERSION, help=u'显示套件版本并退出')
    arguments = sys.argv[1:] if argv is None else list(argv)
    if "--version" in arguments:
        # PyPy 2.7 自带的 argparse 把 --version 写到 stderr；这里统一写到 stdout，各解释器行为一致
        write_out(VERSION + "\n")
        return 0
    parser.parse_args(arguments)
    log = DebugLog(env_text("logLevel", os.environ.get("EASYOPS_LOG_LEVEL", "ERROR")))
    setup_logging(log)
    started = time.time()
    state = dict(ip=None, port=None, vendor=None, vendor_label=None, snmp_ok=None, snmp_error=u"",
                 stage_rows=OrderedDict(), failed_stages=[], ping_state=None, ping_loss=None, ping_rtt=None,
                 sample_interval=None, elapsed=None)
    log.state = state
    try:
        try:
            user = safe_text(os.environ.get("USER") or "-")
        except Exception:
            user = u"-"
        log.event("DEBUG", "run.start", note=u"开始采集：套件版本 %s，Python %s，进程用户 %s" % (VERSION, safe_text(sys.version.split()[0]), user),
                  version=VERSION, python=safe_text(sys.version.split()[0]), pid=os.getpid())
        config = load_config()
        extra = load_extra_config()
        state.update(ip=config["ip"], port=config["port"], sample_interval=extra["sample_interval"])
        log.event("DEBUG", "config", note=u"任务参数：%s" % describe_params(public_config(config, extra)), params=public_config(config, extra))
        client = SNMPClient(log=log, **config)
        records = []
        try:
            records = collect_all(client, config["ip"], sample_interval=extra["sample_interval"], log=log)
            state["snmp_ok"] = True
        except SnmpUnavailable as exc:
            state["snmp_ok"] = False
            state["snmp_error"] = redact(safe_text(exc))
            diagnose_snmp_unavailable(log, state["snmp_error"], config)
            records = [{"dims": {"ip": config["ip"]}, "vals": {"m_snmp_available": 0.0}}]
        ping_values, ping_state = run_ping(config["ip"], extra["ping_count"], extra["ping_timeout"], log)
        state["ping_state"] = ping_state
        state["ping_loss"] = ping_values.get("ping_packet_loss_pct")
        state["ping_rtt"] = ping_values.get("ping_rtt_avg_ms")
        if ping_values:
            records.append({"dims": {"ip": config["ip"]}, "vals": ping_values})
        state["elapsed"] = "%.1f" % (time.time() - started)
        emit(records, log, state)
    except SystemExit:
        raise
    except ConfigError as exc:
        fatal(log, state, exc, fix=exc.fix)
    except Exception as exc:
        fatal(log, state, exc)
    return 0


def describe_params(params):
    return u"，".join(u"%s=%s" % (safe_text(key), safe_text(value)) for key, value in sorted(params.items()))


if __name__ == '__main__':
    sys.exit(main())
