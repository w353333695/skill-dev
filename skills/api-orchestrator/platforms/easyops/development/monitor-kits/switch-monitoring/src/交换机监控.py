#!/usr/local/easyops/python/bin/python
# -*- coding: utf-8 -*-
"""通用交换机 SNMP 监控采集脚本（品牌自适应；EasyOps metric_sampler，输出 JSON 数组）

支持品牌（按设备的 sysDescr 自动判断；认不出时用任务参数 brand）：
- Cisco          （CISCO-PROCESS-MIB / CISCO-ENVMON-MIB / CISCO-MEMORY-POOL-MIB）
- H3C            （HH3C-ENTITY-EXTENT-MIB；Comware OEM 品牌如 UNIS 同样适用）
- Huawei         （HUAWEI-ENTITY-EXTENT-MIB，VRP v5 及更早，企业树 2011）
- VRP            （华为 VRP v8，企业树 56813）
- Ruijie         （锐捷私有 MIB，企业树 4881）
- Digital China  （神州数码私有 MIB，企业树 6339）
- Gigamon        （企业树 26866）
- 其它品牌       只采通用接口指标、运行时长与 STP

指标与「通用交换机监控」（metricbeat 型）同名同定义，已有的告警规则和仪表盘不用改：
  设备级  snmp.netware.uptime / stp_topchanges / cpu_utilization / memory_utilization / memory_used /
          memory_free / temperature_val / temperature_status / temperature_high_threshold / fan_status /
          power_status / power_present
  接口级  snmp.netware.device_ifname 维度下的 ifspeed / ifadminstatus / ifoperstatus / ifhcinoctets /
          ifhcoutoctets / ifinerrors / ifouterrors / ifindiscards / ifoutdiscards 及每秒速率、带宽利用率、
          ifduplexstatus、ifrxpower / iftxpower（H3C 另有旧版本 OID 两组）
本版新增四项指标：
  snmp.netware.device_ifoperstate  端口link实际状态（文本：up / down / testing / unknown / dormant /
                                   notPresent / lowerLayerDown，标准之外的取值记 other(<码>)），与端口link状态
                                   （状态码）按端口同行输出
  snmp.netware.device_ifrxpower_state 接收光功率状态（文本：normal 正常 / low_warning 偏低 / low_alarm 过低 /
                                   high_warning 偏高 / high_alarm 过高）：按端口的接收光功率所在区间分档
  snmp.netware.device_iftxpower_state 发送光功率状态（文本，取值同上）：按端口的发送光功率所在区间分档
  snmp_available                   SNMP可达（维度 ip：1 可达，0 不可达）

取值规则：
  - 品牌：设备的 sysDescr 能认出品牌时以设备为准，CMDB 的品牌属性写错也能采到；认不出时用任务参数 brand。
    品牌参数与设备对不上时在 DEBUG 的 [DIAGNOSIS] 里提醒核对。华为新旧两代 OID 树（VRP v5 及更早 / v8）
    按判断出的那一代取不到时自动改用另一代。
  - 端口：采集设备的全部接口。接口双工状态与光功率只对 link up（ifOperStatus=1）的端口输出——没起来的端口
    双工未协商、光模块无光，读到的是底数，不是有效值。
  - H3C / Huawei / VRP 的 CPU、内存、温度只取「实体类别为板卡（entPhysicalClass=9）、实体名称不含 Card、
    CPU 使用率大于 0」的实体；温度不取 65535 和 0（无传感器占位值；负数是有效读数，保留）。
  - 速率类指标由一次采集内的两次采样计算（参数 sampleInterval，默认 10 秒；0 表示不做二次采样、不输出速率类
    指标）。计数器回绕、Δ秒≤0、端口速率为 0 时不输出，不补 0。
  - 64 位字节计数表没有数据时回退用 32 位计数表（部分设备不支持 64 位计数）。
  - 设备没有的部件不输出对应指标，不补 0。
  - 光功率（H3C、华为）：表索引是接口索引时直接对应；部分华为机型的表索引是端口实体的索引（entPhysicalIndex），
    经「实体索引 → 实体名 → 接口名」对应到接口。对不到接口的读数不输出，并在 DEBUG 里说明。
    没有有效读数的占位值不输出：华为是 -1，H3C 是 2147483647（32 位整数最大值）；原值大到物理上不可能的
    （|原值| ≥ 100 万，即 1 万 dBm）不分品牌一律不输出。
  - H3C 的光功率有新旧两组 OID，哪组有数据就输出哪组的指标（一台设备通常只支持其中一组）；两组都有数据时
    两组指标都输出，光功率状态按新版算。同一方向有一组输出了，另一组没有数据就不算缺指标。
  - SNMP 遍历：v2c / v3 用 snmpbulkwalk（GetBulk，一次请求取 10 行），请求数约是逐行 snmpwalk 的十分之一；
    执行节点没有这个命令、批量请求报错或超时、设备对 GetBulk 的支持有问题时自动改用 snmpwalk。SNMPv1 没有
    GetBulk，用 snmpwalk。每次请求等 6 秒没有回应就重传，最多试 3 次。

参数（环境变量 EASYOPS_COLLECTOR_*）：ip、port、version、community、username、auth_key、auth_protocol、
priv_key、priv_protocol、context_name、security_level、brand、logLevel（默认 ERROR）、
sampleInterval（默认 10 秒，0 关闭）。

stdout 协议：正常只输出纯 JSON 数组 [{dims, vals}]；SNMP 前置检查失败时输出 snmp_available=0（仍是纯 JSON，
供「SNMP 可达 = 0」告警使用）；无法进入采集的异常输出 COLLECT_ERROR: + traceback，退出码 0。
logLevel=DEBUG 时按 COLLECT_ERROR: 协议输出逐步诊断（[VERDICT] / [DIAGNOSIS] / [TRACE] / [OUTPUT] /
[SUMMARY]），指标 JSON 保留在 METRICS: 之后。任何级别都不输出团体名与认证密钥；不写文件日志（logging 模块的
少量日志进 stderr，采集器不读 stderr）。

问题怎么暴露出来：采集器只取 stdout。stdout 不是合法 JSON 时按采集失败处理，正文作为任务的错误信息——
但任务必须开启「上报采集状态」（状态指标 metric_status）平台才记录和显示采集成功/失败/无数据与错误信息；
没开启的任务这三项全是 0，脚本输出什么都不会显示，与 logLevel 无关。排查步骤：
  ① 设备 SNMP 不通 → 告警「SNMP 可达 = 0」（此时该设备其余指标为空）；
  ② 看原因 → 把任务参数 logLevel 改成 DEBUG 重新采集，任务显示失败，错误正文里有 [VERDICT] / [DIAGNOSIS]；
  ③ 处理完把 logLevel 改回 ERROR（DEBUG 输出不是纯 JSON，任务会一直显示失败，指标不入库）。
任务超时时间要大于「二次采样间隔（默认 10 秒）+ 设备 SNMP 读取时间」，建议不小于 300 秒；超时的表现是任务失败、
错误信息为 run timeout，不会有任何指标。设备 SNMP 忙或链路丢包时读取时间会很长：每次请求要白等 6 秒才重传。
一次采集慢时看 DEBUG：[TRACE] 的 snmp.stats 一行写命令数、请求数和按耗时估算的超时重传次数，等待明显时
[DIAGNOSIS] 里有一条 SNMP_RETRANSMIT 给出处理建议。

0.1.1 告警：套件自带 SWITCH@ONEMODEL 的告警规则（一条规则两组条件策略）和告警模板。端口状态这组是「且」条件：端口 link 状态码发生变化，且 端口 link 实际状态（文本）不等于 up。
0.1.2 告警：常规阈值补「SNMP 可达 = 0」一条（共 17 条），SNMP 不通时有告警。采集逻辑与 0.1.0 相同。
0.1.3 光功率：部分华为机型（如 CloudEngine S5755-H）的光功率表索引是端口实体的索引，不是接口索引，原来一行都对不上；现在对不上时经「实体索引 → 实体名 → 接口名」对应。华为光功率表里读数 -1（未插光模块、该端口不支持）不输出。应输出的指标没有全部输出时，DEBUG 的 [DIAGNOSIS] 会逐项列出（原来写「未发现问题」）。
0.1.5 光功率状态拆成接收、发送两个文本指标（snmp.netware.device_ifrxpower_state、snmp.netware.device_iftxpower_state）：
  各有读数时各算各的，互不影响。档位 normal 正常 / low_warning 偏低（预警）/ low_alarm 过低（告警）/ high_warning 偏高（预警）/
  high_alarm 过高（告警）。门限对两个方向相同（dBm）：低于 -15 过低，-15 到 -12 偏低，-12 到 +3 正常，
  +3 到 +5 偏高，高于 +5 过高；-15 与现网 Zabbix 的「光口收发光功率异常」同一口径。
  哪个方向有读数就输出哪个方向的状态，只对 link up 的端口输出；有读数落在非正常档时 DEBUG 的 [DIAGNOSIS] 会列出
  （[WARN] OPTICAL_ABNORMAL）。H3C 旧版 OID 的光功率同样算状态。
0.1.6 采集提速、SNMP 统计与两处修正（真机 H3C Comware 7 的日志驱动：一次采集 172.7 秒，32 条命令里 18 条耗时是 6 秒的整数倍多）：
  ① v2c / v3 改用 snmpbulkwalk 遍历（一次请求取 10 行）。原来逐行 snmpwalk 遍历大表时每秒向设备发一百多个请求，
     设备 SNMP 进程忙不过来或链路丢包，每丢一个请求就白等 6 秒再重传。请求数降到约十分之一，撞上超时的次数也随之减少。
     超时时间（6 秒）没有改。执行节点没有 snmpbulkwalk、批量请求报错或超时、设备对 GetBulk 的支持有问题时自动改用 snmpwalk。
  ② DEBUG 新增 SNMP 统计：[TRACE] 的 snmp.stats 一行、[SUMMARY] 的 snmp_rows / snmp_waits；等待明显时 [DIAGNOSIS] 里有
     一条 SNMP_RETRANSMIT（任务超时时间、是否有其它系统同时采集、执行节点的对比命令）。[VERDICT] 第三行写耗时里有
     多少是在等设备回应。
  ③ 光功率表里没有有效读数的占位值不输出：H3C 是 2147483647（原来被当成 21474836.47 dBm，状态判成「过高」），
     华为是 -1；原值大到物理上不可能的不分品牌一律不输出。
  ④ H3C 光功率新旧两组 OID 按二选一处理：一组有数据时另一组不再算「未输出」（原来每台 H3C 都会报一条 METRICS_MISSING）。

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
context_name = os.environ.get("EASYOPS_COLLECTOR_context_name")
security_level = os.environ.get("EASYOPS_COLLECTOR_security_level")
brand = os.environ.get("EASYOPS_COLLECTOR_brand")
log_level = os.environ.get("EASYOPS_COLLECTOR_logLevel")
sample_interval = os.environ.get("EASYOPS_COLLECTOR_sampleInterval")

import json
import logging
import re
import subprocess
import sys
import time
import traceback

VERSION = "0.1.6"
PY2 = sys.version_info[0] == 2
text_type = unicode if PY2 else str

# 日志级别：默认 ERROR（生产静默，只进 stderr）；逐步诊断走任务参数 logLevel=DEBUG 的 stdout 协议
LOG_LEVEL = (os.environ.get("EASYOPS_LOG_LEVEL") or os.environ.get("LOG_LEVEL") or "ERROR").upper()
logging.basicConfig(level=getattr(logging, LOG_LEVEL, logging.ERROR),
                    format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("switch_monitor")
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
# 诊断缓冲上限：防止超大设备（几千个接口）把 agent 内存写爆；触顶后 OUTPUT 块截断并明确标注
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

    def command(self, title, argv, code, spent, stdout_text, stderr_text, extra=None):
        """每条命令的输入与输出：argv（凭证已遮蔽）、返回码、耗时、stdout/stderr 原文。
        extra 接在叙事行「耗时」后面，写行数、请求数和估算的超时重传等待。"""
        self.event("DEBUG", "command",
                   note=u"%s 返回码 %s，耗时 %.2f 秒%s" % (title, code, spent, extra or u""),
                   argv=argv, rc=code, elapsed=round(spent, 3))
        body = [u"$ " + u" ".join(safe_text(item) for item in argv),
                u"$ 返回码 %s，耗时 %.2f 秒" % (code, spent),
                stdout_text if stdout_text != "" else u"(stdout 为空)",
                u"[stderr]",
                stderr_text if stderr_text != "" else u"(空)"]
        self.block(title, u"\n".join(body))

    def problem(self, code, symptom, cause, fix, level="ERROR", first=False):
        """登记一条诊断：看到症状即可按处理建议修改。同一问题重复出现只累计次数。
        first=True：排在同级诊断的最前面（采集结束后才汇总出来、又最该先看的那条）。"""
        symptom = safe_text(symptom)
        for item in self.problems:
            if item["code"] == code and item["symptom"] == symptom:
                item["repeat"] = item.get("repeat", 1) + 1
                return
        entry = {"level": level, "code": code, "symptom": symptom, "cause": safe_text(cause),
                 "fix": safe_text(fix), "repeat": 1}
        if first:
            self.problems.insert(0, entry)
        else:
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


# ============================================================================
# SNMP 客户端（系统 snmpget/snmpwalk 命令）
# ============================================================================
OID_SYSDESCR = "1.3.6.1.2.1.1.1.0"
OID_SYSOBJID = "1.3.6.1.2.1.1.2.0"
OID_SYSUPTIME = "1.3.6.1.2.1.1.3.0"
OID_STP_TOP_CHANGES = "1.3.6.1.2.1.17.2.4.0"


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
    """snmp 命令返回的「类型: 值」→ (数值 或 None, 文本)。Timeticks 取括号里的数值。"""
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


SECRET_OPTIONS = ("-c", "-A", "-X", "-n")   # net-snmp 的团体名/认证密钥/加密密钥/上下文参数，进日志一律遮蔽


def mask_argv(cmd):
    """命令行进诊断日志前遮蔽凭证：-c/-A/-X/-n 的下一个参数替换为 ***。"""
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


def normalize_security_level(raw, has_auth, has_priv):
    """SNMPv3 安全级别 → net-snmp 的 -l 取值；留空时按填写的密钥推导。"""
    text = safe_text(raw).strip().lower()
    if text in ("null", "none", "undefined", "<nil>", "<no value>"):
        text = ""
    # 先判 noAuthNoPriv：它的字面量里也含有 authNoPriv
    if "noauthnopriv" in text or text == "1":
        return "noAuthNoPriv"
    if "authpriv" in text or text == "3":
        return "authPriv"
    if "authnopriv" in text or text == "2":
        return "authNoPriv"
    if "auth" in text and "priv" in text:
        return "authPriv"
    if "auth" in text:
        return "authNoPriv"
    if has_auth and has_priv:
        return "authPriv"
    if has_auth:
        return "authNoPriv"
    return "noAuthNoPriv"


SNMP_TIMEOUT = 6               # 每次 SNMP 请求等多少秒没有回应就重传一次（net-snmp 的 -t）
SNMP_RETRIES = 2               # 重传次数（-r）：最多试 1 + 2 次
BULK_ROWS = 10                 # snmpbulkwalk 一次请求取多少行（net-snmp 的 -Cr，也是它的默认值）：
                               # 应答不到 1 KB、不会触发 IP 分片；请求数约是逐行 snmpwalk 的十分之一
BULK_MAX_ERRORS = 2            # snmpbulkwalk 报错几次后，本次采集余下的表都改用 snmpwalk


def command_requests(binary, rows):
    """一条命令大约发了多少次请求：snmpget 1 次；snmpwalk 每行一次（外加判断表尾的一次）；snmpbulkwalk 每 BULK_ROWS 行一次。"""
    if binary == "snmpget":
        return 1
    if binary == "snmpbulkwalk":
        return (rows + BULK_ROWS) // BULK_ROWS
    return rows + 1


def is_timeout_error(err, spent, timeout):
    """这条命令有没有等到超时：net-snmp 报 Timeout / No Response，或耗时已经达到一次超时等待。"""
    lowered = safe_text(err).lower()
    return u"timeout" in lowered or u"no response" in lowered or spent >= timeout


class SnmpClient(object):
    def __init__(self, ip, port, version, community, username=None, auth_key=None,
                 auth_protocol=None, priv_key=None, priv_protocol=None, context_name=None,
                 security_level=None, debug=None, timeout=None):
        self.debug = debug
        self.walk_times = {}      # 各 OID 最近一次遍历完成时刻（速率二次采样算 Δ秒）
        self.failures = []        # 返回非 0 且无数据的命令，供 [DIAGNOSIS] 汇总
        self.command_count = 0
        self.commands = []        # 每条命令一项：cmd、oid、rc、spent、rows、requests、waits（见 _exec）
        self.host = (ip or "127.0.0.1").strip()
        self.port = str(port or "161").strip()
        self.version = safe_text(version).strip().lower() or "2c"
        self.timeout = float(timeout) if timeout else float(SNMP_TIMEOUT)
        self.timeout_text = "%g" % self.timeout
        # SNMPv1 没有 GetBulk；版本号写成别的（如 v2c）时命令行按 2c 发，这里也按 2c 对待
        self.bulk = (self.version if self.version in ("1", "2c", "3") else "2c") != "1"
        self.bulk_trusted = False       # 批量遍历取到过数据没有（取到过之后，没有数据的表就是设备真的没有这张表）
        self.bulk_errors = 0
        self.bulk_off_reason = u""     # 批量遍历被停用的原因（空串 = 没停用）
        self.community = community or "public"
        self.username = username
        self.auth_key = auth_key
        self.auth_protocol = auth_key and auth_protocol or None
        self.priv_key = priv_key
        self.priv_protocol = priv_key and priv_protocol or None
        self.context_name = safe_text(context_name).strip()
        if self.context_name.lower() in ("null", "none", "undefined", "<nil>", "<no value>"):
            self.context_name = ""
        self.security_level = normalize_security_level(security_level, self.auth_key, self.priv_key)

    def _base_args(self, extra=()):
        """net-snmp 的命令行参数：选项 + 主机:端口。extra 是加在主机之前的附加选项。"""
        args = ["-On", "-t", self.timeout_text, "-r", str(SNMP_RETRIES)] + list(extra)
        if self.version == "3":
            args += ["-v", "3", "-u", self.username or "", "-l", self.security_level]
            if self.security_level in ("authNoPriv", "authPriv") and self.auth_protocol:
                args += ["-a", self.auth_protocol, "-A", self.auth_key or ""]
            if self.security_level == "authPriv" and self.priv_protocol:
                args += ["-x", self.priv_protocol, "-X", self.priv_key or ""]
            if self.context_name:
                args += ["-n", self.context_name]
        else:
            v = self.version if self.version in ("1", "2c") else "2c"
            args += ["-v", v, "-c", self.community]
        args.append(self.host + ":" + self.port)
        return args

    def _exec(self, binary, args, count_failure=True):
        """执行一条 net-snmp 命令，返回 (返回码, stdout, stderr)，并把这条命令记进 self.commands。
        count_failure=False：这次调用失败不计入 failures（批量遍历失败后会改用 snmpwalk 重取，不算设备的毛病）。"""
        cmd = [binary] + args
        oid = safe_text(args[-1]) if args else ""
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
        # 行数：遍历只数真正落在这一列里的行（键带索引）。设备没有这张表时 net-snmp 只回一行「No Such Object」，
        # 键是列 OID 本身，不算数据；回放桩的那一行键是 SNMPv2-SMI::enterprises.<OID>，同样不计。
        if binary == "snmpget":
            rows = 1 if "=" in out_text else 0
        else:
            rows = sum(1 for line in out_text.splitlines()
                       if "=" in line and line.split("=", 1)[0].strip().lstrip(".").startswith(oid + "."))
        # 按耗时估算超时重传的次数：请求等满 timeout 秒没有回应，net-snmp 才重传，所以一条命令的耗时 ≈ 正常耗时 + timeout × 次数
        waits = int(spent // self.timeout) if spent >= self.timeout else 0
        self.commands.append({"cmd": binary, "oid": oid, "rc": code, "spent": spent,
                              "rows": rows, "requests": command_requests(binary, rows), "waits": waits})
        if count_failure and code != 0 and out_text.strip() == "":
            self.failures.append({"cmd": binary, "oid": oid,
                                  "rc": code, "err": err_text.strip().splitlines()[0] if err_text.strip() else ""})
        if self.debug is not None:
            extra = u""
            if binary != "snmpget":
                extra += u"，%d 行（约 %d 次请求）" % (rows, command_requests(binary, rows))
            if waits:
                extra += u"，其中约 %d 秒在等超时重传" % (waits * self.timeout)
            self.debug.command(u"SNMP %s %s" % (binary, oid), mask_argv(cmd), code, spent, out_text, err_text, extra)
        return code, out_text, err_text

    def _finish_walk(self, oid, binary, result, code, err, out):
        self.walk_times[oid] = time.time()
        logger.debug("%s %s -> rc=%s rows=%s err=%s\nraw output:\n%s",
                     binary, oid, code, len(result), (err or "")[:80], out[:8000] if out else "(empty)")
        if code != 0 and not result:
            logger.error("%s %s failed rc=%s: %s", binary, oid, code, (err or "")[:200])
        return result

    def disable_bulk(self, reason):
        """停用批量遍历，本次采集余下的表都用 snmpwalk。"""
        if self.bulk:
            self.bulk = False
            self.bulk_off_reason = safe_text(reason)
            logger.warning("snmpbulkwalk disabled: %s", self.bulk_off_reason)

    def walk(self, oid, bulk=None):
        """遍历一列 → {完整 OID: 原始值串}。

        v2c / v3 优先用 snmpbulkwalk（GetBulk，一次请求取 BULK_ROWS 行）：设备要查的变量数不变，请求数约为逐行
        snmpwalk 的十分之一。逐行遍历时脚本每秒向设备发一百多个请求，设备 SNMP 进程忙不过来或链路丢包时，
        每丢一个请求就要白等 timeout 秒再重传。自动改用 snmpwalk 的情形：
          · 执行节点没有 snmpbulkwalk 命令；
          · 批量请求报错或超时（这一条命令立即用 snmpwalk 重取；命令不存在、超时或连续报错后余下的表都不再用批量）；
          · 还没取到过数据时遇到没有数据的表：用 snmpwalk 复核，发现设备其实有数据（设备对 GetBulk 的支持有问题）。
            批量遍历取到过数据之后，没有数据的表就是设备真的没有这张表，不再复核。
        bulk=False 强制用 snmpwalk。设备不支持 GetBulk 时结果与 snmpwalk 一样都是到第一个缺口为止。
        """
        if self.bulk and bulk is not False:
            code, out, err = self._exec("snmpbulkwalk", self._base_args(("-Cr", str(BULK_ROWS))) + [oid], count_failure=False)
            result = _parse_walk_output(out)
            rows = self.commands[-1]["rows"]
            if code == 0:
                if rows:
                    self.bulk_trusted = True
                if rows or self.bulk_trusted:
                    return self._finish_walk(oid, "snmpbulkwalk", result, code, err, out)
                # 还没取到过数据就遇到没有数据的表：分不清是设备没有这张表，还是设备不支持 GetBulk——用 snmpwalk 复核
                code2, out2, err2 = self._exec("snmpwalk", self._base_args() + [oid])
                result2 = _parse_walk_output(out2)
                if self.commands[-1]["rows"]:
                    self.disable_bulk(u"snmpbulkwalk 遍历 %s 没有取到数据，snmpwalk 有 %d 行" % (oid, self.commands[-1]["rows"]))
                    return self._finish_walk(oid, "snmpwalk", result2, code2, err2, out2)
                return self._finish_walk(oid, "snmpbulkwalk", result, code, err, out)
            # 批量请求报错或超时：这一条立即用 snmpwalk 完整重取；报错是「命令不存在」或超时、或已连续报错时，余下的表都不再用批量
            if code == 127 and err.strip() == "snmp command not found":
                self.disable_bulk(u"执行节点没有 snmpbulkwalk 命令（net-snmp 工具包没装全）")
            else:
                self.bulk_errors += 1
                if is_timeout_error(err, self.commands[-1]["spent"], self.timeout) or self.bulk_errors >= BULK_MAX_ERRORS:
                    self.disable_bulk(u"snmpbulkwalk 遍历 %s 失败（返回码 %s：%s），设备可能不支持 GetBulk" % (
                        oid, code, (err.strip().splitlines() or [u""])[0][:120]))
        code, out, err = self._exec("snmpwalk", self._base_args() + [oid])
        return self._finish_walk(oid, "snmpwalk", _parse_walk_output(out), code, err, out)

    def stats(self):
        """本次采集的 SNMP 统计（写进 DEBUG 的叙事与结论）。

        waits 是按耗时估算的超时重传次数：请求等满 timeout 秒没有回应 net-snmp 才重传，一条命令的耗时
        ≈ 正常耗时 + timeout × 次数，所以耗时每过一个 timeout 的整数倍就算一次。设备只是慢而没有丢包、
        且一条命令本身就超过 timeout 秒时会被多算，所以这是估算，以 [OUTPUT] 里每条命令的耗时为准。
        """
        total = {"commands": len(self.commands), "rows": 0, "requests": 0, "spent": 0.0, "waits": 0,
                 "wait_seconds": 0.0, "slow_commands": 0, "bulk_commands": 0, "walk_commands": 0, "errors": 0}
        for item in self.commands:
            total["rows"] += item["rows"]
            total["requests"] += item["requests"]
            total["spent"] += item["spent"]
            total["waits"] += item["waits"]
            total["wait_seconds"] += item["waits"] * self.timeout
            total["slow_commands"] += 1 if item["waits"] else 0
            total["bulk_commands"] += 1 if item["cmd"] == "snmpbulkwalk" else 0
            total["walk_commands"] += 1 if item["cmd"] == "snmpwalk" else 0
            total["errors"] += 1 if item["rc"] != 0 else 0
        total["wait_seconds"] = round(total["wait_seconds"], 1)
        total["timeout"] = self.timeout
        total["bulk"] = self.bulk
        total["bulk_off_reason"] = self.bulk_off_reason
        return total

    def get_detail(self, oid):
        """snmpget 并返回 (原始返回串, 返回码, stderr)，供前置检查判断成败与诊断。"""
        code, out, err = self._exec("snmpget", self._base_args() + [oid])
        m = _parse_walk_output(out)
        raw = ""
        for k in m:
            raw = m[k]
        return raw, code, err


def walk_numbers(client, oid):
    """walk 一列数值标量：{索引: 数值}。解析不出数值的行（No Such Object、字符串）丢弃。"""
    out = {}
    for full, raw in client.walk(oid).items():
        if not full.startswith(oid + "."):
            continue
        value, _text = _parse_value(raw)
        if value is not None:
            out[full[len(oid) + 1:]] = value
    return out


def walk_texts(client, oid):
    """walk 一列字符串：{索引: 文本}。空串丢弃。"""
    out = {}
    for full, raw in client.walk(oid).items():
        if not full.startswith(oid + "."):
            continue
        _value, text = _parse_value(raw)
        text = safe_text(text).strip()
        if text:
            out[full[len(oid) + 1:]] = text
    return out


def numeric_key(index):
    """OID 索引排序键：各段按数值比较，非数字段按文本排在后面（py2/py3 一致，不混比 int 与 str）。"""
    return [(0, int(part)) if part.isdigit() else (1, part) for part in safe_text(index).split(".")]


def scalar_number(client, oid):
    """snmpget 一个标量 → 数值 或 None。"""
    raw, _rc, _err = client.get_detail(oid)
    value, _text = _parse_value(raw)
    return float(value) if value is not None else None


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


# ============================================================================
# 指标上报协议：与「通用交换机监控」（metricbeat 型）同名同定义——别名指标按「名称 + 模型」全局存储，
# 同模型挂第二套同义指标会让激活互相覆盖；复用同名定义后已有告警规则、仪表盘不用改
# ============================================================================
P = "snmp.netware."
K_SNMP_AVAILABLE = "snmp_available"
D_IP = "ip"
K_UPTIME = P + "uptime"
K_STP = P + "stp_topchanges"
K_CPU = P + "cpu_utilization"
D_CPU_NAME = P + "cpu_name"
D_CPU_INDEX = P + "cpu_index"
K_MEM_UTIL = P + "memory_utilization"
K_MEM_USED = P + "memory_used"
K_MEM_FREE = P + "memory_free"
D_MEM_NAME = P + "memory_name"
D_MEM_INDEX = P + "memory_index"
K_TEMP_VAL = P + "temperature_val"
K_TEMP_STATUS = P + "temperature_status"
K_TEMP_HIGH = P + "temperature_high_threshold"
D_TEMP_NAME = P + "temperature_name"
D_TEMP_INDEX = P + "temperature_index"
K_FAN = P + "fan_status"
D_FAN_NAME = P + "fan_name"
D_FAN_INDEX = P + "fan_index"
K_PWR = P + "power_status"
K_PWR_PRESENT = P + "power_present"
D_PWR_NAME = P + "power_name"
D_PWR_INDEX = P + "power_index"
D_IFNAME = P + "device_ifname"
K_IF_SPEED = P + "device_ifspeed"
K_IF_ADMIN = P + "device_ifadminstatus"
K_IF_OPER = P + "device_ifoperstatus"
K_IF_OPER_STATE = P + "device_ifoperstate"
K_IF_RX_POWER_STATE = P + "device_ifrxpower_state"     # 接收光功率状态（文本，由接收光功率算出）
K_IF_TX_POWER_STATE = P + "device_iftxpower_state"     # 发送光功率状态（文本，由发送光功率算出）
K_IF_IN = P + "device_ifhcinoctets"
K_IF_OUT = P + "device_ifhcoutoctets"
K_IF_IN_PER = P + "device_ifhcinoctets_per"
K_IF_OUT_PER = P + "device_ifhcoutoctets_per"
K_IF_IN_ERR = P + "device_ifinerrors"
K_IF_OUT_ERR = P + "device_ifouterrors"
K_IF_IN_ERR_PER = P + "device_ifinerrors_per"
K_IF_OUT_ERR_PER = P + "device_ifouterrors_per"
K_IF_IN_DSC = P + "device_ifindiscards"
K_IF_OUT_DSC = P + "device_ifoutdiscards"
K_IF_IN_DSC_PER = P + "device_ifindiscards_per"
K_IF_OUT_DSC_PER = P + "device_ifoutdiscards_per"
K_IF_DUPLEX = P + "device_ifduplexstatus"
K_IF_IN_UTIL = P + "device_if_in_utilization"
K_IF_OUT_UTIL = P + "device_if_out_utilization"
K_IF_RX = P + "device_ifrxpower"
K_IF_TX = P + "device_iftxpower"
K_IF_RX_OLD = P + "device_ifrxpower_legacy"
K_IF_TX_OLD = P + "device_iftxpower_legacy"
# 端口link状态拆成两个指标：状态码（device_ifoperstatus，数值）与实际状态（device_ifoperstate，文本）
STRING_METRICS = (K_IF_OPER_STATE, K_IF_RX_POWER_STATE, K_IF_TX_POWER_STATE)
# IF-MIB ifOperStatus 状态码 → 实际状态文本（标准枚举名）；标准之外的取值记 other(<码>)
IF_OPER_STATE_TEXT = {1: u"up", 2: u"down", 3: u"testing", 4: u"unknown", 5: u"dormant", 6: u"notPresent",
                      7: u"lowerLayerDown"}

# IF-MIB / EtherLike-MIB 接口标准（全品牌通用；OID 与 metricbeat 型套件、Zabbix 模板一致）
OID_IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
OID_IF_HIGH_SPEED = "1.3.6.1.2.1.31.1.1.1.15"
OID_IF_ADMIN = "1.3.6.1.2.1.2.2.1.7"
OID_IF_OPER = "1.3.6.1.2.1.2.2.1.8"
OID_IF_HC_IN = "1.3.6.1.2.1.31.1.1.1.6"
OID_IF_HC_OUT = "1.3.6.1.2.1.31.1.1.1.10"
OID_IF_IN32 = "1.3.6.1.2.1.2.2.1.10"
OID_IF_OUT32 = "1.3.6.1.2.1.2.2.1.16"
OID_IF_IN_ERR = "1.3.6.1.2.1.2.2.1.14"
OID_IF_OUT_ERR = "1.3.6.1.2.1.2.2.1.20"
OID_IF_IN_DSC = "1.3.6.1.2.1.2.2.1.13"
OID_IF_OUT_DSC = "1.3.6.1.2.1.2.2.1.19"
OID_DUPLEX = "1.3.6.1.2.1.10.7.2.1.19"
OPTICAL_SCALE = 0.01           # 光功率原值单位 0.01 dBm
# 计数列：(64 位/首选表 OID, 回退表 OID 或 None, 累计指标, 每秒速率指标, 带宽利用率指标或 None)
COUNTER_SPECS = (
    (OID_IF_HC_IN, OID_IF_IN32, K_IF_IN, K_IF_IN_PER, K_IF_IN_UTIL),
    (OID_IF_HC_OUT, OID_IF_OUT32, K_IF_OUT, K_IF_OUT_PER, K_IF_OUT_UTIL),
    (OID_IF_IN_ERR, None, K_IF_IN_ERR, K_IF_IN_ERR_PER, None),
    (OID_IF_OUT_ERR, None, K_IF_OUT_ERR, K_IF_OUT_ERR_PER, None),
    (OID_IF_IN_DSC, None, K_IF_IN_DSC, K_IF_IN_DSC_PER, None),
    (OID_IF_OUT_DSC, None, K_IF_OUT_DSC, K_IF_OUT_DSC_PER, None),
)
RATE_METRICS = (K_IF_IN_PER, K_IF_OUT_PER, K_IF_IN_ERR_PER, K_IF_OUT_ERR_PER, K_IF_IN_DSC_PER, K_IF_OUT_DSC_PER,
                K_IF_IN_UTIL, K_IF_OUT_UTIL)
PORT_METRICS = (K_IF_SPEED, K_IF_ADMIN, K_IF_OPER, K_IF_OPER_STATE, K_IF_IN, K_IF_OUT, K_IF_IN_ERR, K_IF_OUT_ERR,
                K_IF_IN_DSC, K_IF_OUT_DSC, K_IF_DUPLEX) + RATE_METRICS
SCALAR_METRICS = (K_SNMP_AVAILABLE, K_UPTIME, K_STP)

# ---- 实体表（ENTITY-MIB）----
OID_ENT_CLASS = "1.3.6.1.2.1.47.1.1.1.1.5"      # entPhysicalClass（9 = module 板卡）
OID_ENT_NAME = "1.3.6.1.2.1.47.1.1.1.1.7"       # entPhysicalName
ENT_CLASS_MODULE = 9
# ---- 光模块 ----
OID_OPTICAL_RX_H3C = "1.3.6.1.4.1.25506.2.70.1.1.1.9"
OID_OPTICAL_TX_H3C = "1.3.6.1.4.1.25506.2.70.1.1.1.12"
OID_OPTICAL_RX_H3C_LEGACY = "1.3.6.1.4.1.2011.10.2.70.1.1.1.9"     # H3C 旧版本（Zabbix H3C_RX_TX_POWER_low_version）
OID_OPTICAL_TX_H3C_LEGACY = "1.3.6.1.4.1.2011.10.2.70.1.1.1.12"
OID_OPTICAL_RX_HUAWEI = "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.8"
OID_OPTICAL_TX_HUAWEI = "1.3.6.1.4.1.2011.5.25.31.1.1.3.1.9"

# ============================================================================
# 品牌：分支名与 metricbeat 型套件的品牌取值一致
# ============================================================================
BRAND_CISCO = "Cisco"
BRAND_VRP = "VRP"
BRAND_HUAWEI = "Huawei"
BRAND_H3C = "H3C"
BRAND_GIGAMON = "Gigamon"
BRAND_RUIJIE = "Ruijie"
BRAND_DC = "Digital China"
BRAND_GENERIC = "Generic"
HUAWEI_FAMILY = "Huawei*"            # 任务参数只写了华为/vrp：再按设备描述细分 Huawei 与 VRP
BRAND_LABEL = {
    BRAND_CISCO: u"Cisco", BRAND_H3C: u"H3C（Comware）", BRAND_HUAWEI: u"华为（VRP v5 及更早）",
    BRAND_VRP: u"华为（VRP v8）", BRAND_RUIJIE: u"锐捷", BRAND_DC: u"神州数码", BRAND_GIGAMON: u"Gigamon",
    BRAND_GENERIC: u"未识别（只采通用接口指标）",
}
# 同一厂商家族：品牌参数与设备描述属于不同家族时给出提示
BRAND_FAMILY = {
    BRAND_CISCO: "cisco", BRAND_H3C: "h3c", BRAND_HUAWEI: "huawei", BRAND_VRP: "huawei", BRAND_RUIJIE: "ruijie",
    BRAND_DC: "dc", BRAND_GIGAMON: "gigamon", BRAND_GENERIC: "", HUAWEI_FAMILY: "huawei",
}
# 华为 VRP v8（CloudEngine 等）的企业树；sysObjectID 落在这棵树下就是 VRP 分支
HUAWEI_V8_ENTERPRISE = "1.3.6.1.4.1.56813."


def is_blank_param(raw):
    """动态参数取不到值时平台会给空串或字面量 null / <nil> 等。"""
    text = safe_text(raw).strip().lower()
    return (not text) or text in ("null", "none", "undefined", "<nil>", "<no value>") or text.startswith("$.") or text == "-"


def brand_from_param(raw):
    """任务参数 brand → 分支名；只写了华为/vrp 时返回 HUAWEI_FAMILY；无法识别返回 None。"""
    if is_blank_param(raw):
        return None
    compact = re.sub(u"[\s_\-./]+", u"", safe_text(raw).strip().lower())
    if u"gigamon" in compact:
        return BRAND_GIGAMON
    if u"cisco" in compact or u"思科" in compact:
        return BRAND_CISCO
    if u"digitalchina" in compact or u"神州数码" in compact or compact in (u"dcn", u"dc"):
        return BRAND_DC
    if u"ruijie" in compact or u"锐捷" in compact or compact.startswith(u"rg"):      # 锐捷型号前缀 RG-
        return BRAND_RUIJIE
    if u"h3c" in compact or u"华三" in compact or u"comware" in compact or u"unis" in compact or u"紫光" in compact:
        return BRAND_H3C
    if u"huawei" in compact or u"华为" in compact or u"vrp" in compact:
        return HUAWEI_FAMILY
    return None


def looks_like_vrp_v8(sysdescr, sysobjid):
    """华为 VRP v8 的特征：sysDescr 里的主版本号是 8（如 Version 8.180、V800），或 sysObjectID 在 56813 企业树下。"""
    descr = safe_text(sysdescr).lower()
    if re.search(u"version\\s+v?8", descr) or u"cloudengine" in descr:
        return True
    return safe_text(sysobjid).strip().lstrip(".").startswith(HUAWEI_V8_ENTERPRISE)


def brand_from_sysdescr(sysdescr, sysobjid=None):
    """按 sysDescr 判断品牌；判断不出返回 None。"""
    d = (safe_text(sysdescr) or u"").lower()
    if u"gigamon" in d or u"gigavue" in d:
        return BRAND_GIGAMON
    if u"cisco" in d or u"ios" in d:
        return BRAND_CISCO
    if u"ruijie" in d or u"rgos" in d:
        return BRAND_RUIJIE
    if u"digital china" in d or u"digitalchina" in d:
        return BRAND_DC
    if u"h3c" in d or u"comware" in d or u"unis" in d:
        return BRAND_H3C
    if u"huawei" in d or u"vrp" in d:
        return BRAND_VRP if looks_like_vrp_v8(d, sysobjid) else BRAND_HUAWEI
    return None


def resolve_brand(brand_param, sysdescr, sysobjid=None):
    """决定走哪个品牌分支。返回 (分支, 判定依据, 提示)。

    设备描述能认出品牌时以设备为准：CMDB 的品牌属性经常写得不规范，写错了会按错的 OID 采，设备级指标全空。
    设备描述认不出时用任务参数；两者都不行时走通用分支（只采通用接口指标）。
    提示非空表示品牌参数与设备对不上，进入 [DIAGNOSIS] 提醒核对 CMDB 的品牌属性。
    """
    wanted = brand_from_param(brand_param)
    detected = brand_from_sysdescr(sysdescr, sysobjid)
    param_text = safe_text(brand_param).strip()
    hint = u""
    if detected is not None:
        if wanted is not None and BRAND_FAMILY.get(detected) != BRAND_FAMILY.get(wanted):
            hint = (u"品牌参数“%s”与设备描述对不上：sysDescr 更像 %s。已按设备描述采集；请把 CMDB 里该设备的品牌"
                    u"改为 %s，避免排查问题时被品牌参数误导" % (param_text, BRAND_LABEL[detected], detected))
            basis = u"按设备描述判断（品牌参数 %s 与设备对不上）" % param_text
        elif wanted is None:
            basis = u"按设备描述判断（任务参数 brand %s）" % (u"为空" if is_blank_param(brand_param) else u"“%s”无法识别" % param_text)
        elif wanted is HUAWEI_FAMILY and detected == BRAND_VRP:
            basis = u"按设备描述判断为 VRP v8（品牌参数 %s）" % param_text
        else:
            basis = u"品牌参数 %s，与设备描述一致" % param_text
        return detected, basis, hint
    if wanted is not None:
        if wanted is HUAWEI_FAMILY:
            return (BRAND_HUAWEI, u"品牌参数 %s；设备描述认不出新旧，先按 VRP v5 及更早的 OID 采集，取不到再试 v8 的 OID" % param_text, hint)
        return wanted, u"品牌参数 %s；设备描述认不出品牌" % param_text, hint
    detail = u"（sysDescr: %s）" % ascii_line(sysdescr)[:160] if safe_text(sysdescr).strip() else u"（sysDescr 为空）"
    return BRAND_GENERIC, u"品牌参数与设备描述都判断不出品牌" + detail, hint


# ============================================================================
# 设备级指标（按品牌分支，OID 与 metricbeat 型「通用交换机监控」的采集模板一致）
# ============================================================================
# 设备级 OID 全部写成完整的列 OID（不在代码里拼「表 OID + 列号」），与 metricbeat 型「通用交换机监控」
# 采集模板里的 OID 逐个对应；测试里会拿模板逐个核对。
# 实体型分支（H3C 与华为/VRP 的列号不同）；high / present 为 None 表示该品牌没有这一项
ENTITY_COLUMNS = {
    BRAND_H3C: {"cpu": "1.3.6.1.4.1.25506.2.6.1.1.1.1.6", "mem": "1.3.6.1.4.1.25506.2.6.1.1.1.1.8",
                "temp": "1.3.6.1.4.1.25506.2.6.1.1.1.1.12", "high": None,
                "fan": "1.3.6.1.4.1.25506.8.35.9.1.1.1.2", "power": "1.3.6.1.4.1.25506.8.35.9.1.2.1.2",
                "present": None, "split_index": False},
    BRAND_HUAWEI: {"cpu": "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.5", "mem": "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.7",
                   "temp": "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.11", "high": "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.12",
                   "fan": "1.3.6.1.4.1.2011.5.25.31.1.1.10.1.7", "power": "1.3.6.1.4.1.2011.5.25.31.1.1.18.1.6",
                   "present": "1.3.6.1.4.1.2011.5.25.31.1.1.18.1.5", "split_index": True},
    BRAND_VRP: {"cpu": "1.3.6.1.4.1.56813.5.25.31.1.1.1.1.5", "mem": "1.3.6.1.4.1.56813.5.25.31.1.1.1.1.7",
                "temp": "1.3.6.1.4.1.56813.5.25.31.1.1.1.1.11", "high": "1.3.6.1.4.1.56813.5.25.31.1.1.1.1.12",
                "fan": "1.3.6.1.4.1.56813.5.25.31.1.1.10.1.7", "power": "1.3.6.1.4.1.56813.5.25.31.1.1.18.1.6",
                "present": None, "split_index": True},
}
# Cisco（CISCO-PROCESS-MIB / CISCO-MEMORY-POOL-MIB / CISCO-ENVMON-MIB）
CISCO = {
    "cpu": "1.3.6.1.4.1.9.9.109.1.1.1.1.8", "cpu_name": "1.3.6.1.4.1.9.9.109.1.1.1.1.2",
    "mem_used": "1.3.6.1.4.1.9.9.48.1.1.1.5", "mem_free": "1.3.6.1.4.1.9.9.48.1.1.1.6",
    "mem_name": "1.3.6.1.4.1.9.9.48.1.1.1.2",
    "temp_status": "1.3.6.1.4.1.9.9.13.1.3.1.6", "temp_val": "1.3.6.1.4.1.9.9.13.1.3.1.3",
    "temp_name": "1.3.6.1.4.1.9.9.13.1.3.1.2",
    "fan_status": "1.3.6.1.4.1.9.9.13.1.4.1.3", "fan_name": "1.3.6.1.4.1.9.9.13.1.4.1.2",
    "power_status": "1.3.6.1.4.1.9.9.13.1.5.1.3", "power_name": "1.3.6.1.4.1.9.9.13.1.5.1.2",
}
# 锐捷
RUIJIE = {"power": "1.3.6.1.4.1.4881.1.1.10.2.1.1.18.1.2", "power_name": "1.3.6.1.4.1.4881.1.1.10.2.1.1.18.1.3",
          "fan": "1.3.6.1.4.1.4881.1.1.10.2.1.1.21.1.2", "fan_name": "1.3.6.1.4.1.4881.1.1.10.2.1.1.21.1.3",
          "temp": "1.3.6.1.4.1.4881.1.1.10.2.1.1.44.1.5", "temp_name": "1.3.6.1.4.1.4881.1.1.10.2.1.1.44.1.4",
          "temp_high": "1.3.6.1.4.1.4881.1.1.10.2.1.1.44.1.6",
          "mem": "1.3.6.1.4.1.4881.1.1.10.2.35.1.1.1.3", "cpu": "1.3.6.1.4.1.4881.1.1.10.2.36.1.1.1.0"}
# 神州数码
DC = {"power": "1.3.6.1.4.1.6339.100.1.7.1.2", "fan": "1.3.6.1.4.1.6339.100.1.12.1.3", "temp": "1.3.6.1.4.1.6339.100.1.11.9",
      "cpu": "1.3.6.1.4.1.6339.100.1.11.10", "mem": "1.3.6.1.4.1.6339.100.1.11.11"}
# Gigamon（返回的是文本，用正则取数；标量 OID，取值时加 .0）
GIGAMON = {"power": "1.3.6.1.4.1.26866.2.16", "cpu": "1.3.6.1.4.1.26866.2.13", "mem": "1.3.6.1.4.1.26866.2.17"}
GIGAMON_POWER_RE = re.compile(u"\\[(\\w+)\\s*:\\s*(\\w+)\\]")

TEMP_PLACEHOLDER = 65535          # 「该实体没有温度传感器」的占位值


def is_temperature(value, zero_is_placeholder=False):
    """温度读数是否有效：排除 65535（及更大的异常值）占位；负数是有效读数，保留。

    zero_is_placeholder：H3C / 华为 / VRP 的实体温度表里，没有传感器的实体回 0，也按占位值处理（真机实证，
    与路由器套件一致）；Cisco 环境监控表与锐捷、神州数码的温度表 0 是有效读数。
    """
    if value is None or value >= TEMP_PLACEHOLDER:
        return False
    return not (zero_is_placeholder and value == 0)


def optical_tables(brand_name):
    """该品牌的光功率表：[(指标, 表 OID)]；没有返回 ()。"""
    if brand_name == BRAND_H3C:
        return ((K_IF_RX, OID_OPTICAL_RX_H3C), (K_IF_TX, OID_OPTICAL_TX_H3C),
                (K_IF_RX_OLD, OID_OPTICAL_RX_H3C_LEGACY), (K_IF_TX_OLD, OID_OPTICAL_TX_H3C_LEGACY))
    if brand_name == BRAND_HUAWEI:
        return ((K_IF_RX, OID_OPTICAL_RX_HUAWEI), (K_IF_TX, OID_OPTICAL_TX_HUAWEI))
    return ()


def part_name(index, text, prefix):
    """风扇/电源名称：有描述名用描述名；没有就用「前缀:序号」（与 metricbeat 型套件的 FAN:%v / POWER:%v 一致）。"""
    text = safe_text(text).strip()
    if text:
        return text
    return u"%s:%s" % (prefix, index)


def _walk_entity_columns(client, col):
    """读一组实体型分支的 CPU、内存、温度三列，返回 ({索引: 值}, {索引: 值}, {索引: 值})。"""
    return (walk_numbers(client, col["cpu"]), walk_numbers(client, col["mem"]), walk_numbers(client, col["temp"]))


def collect_entity_brand(client, log, state, brand_name):
    """H3C / Huawei / VRP：CPU、内存、温度按实体（板卡）输出，另采风扇、电源。

    过滤与 metricbeat 型套件的采集模板一致：只保留「实体类别为板卡（9）、实体名称不含 Card、CPU 使用率大于 0」
    的实体。实体类别列取不到时不按类别过滤（否则整台设备的 CPU/内存/温度都为空），并在 DEBUG 里说明。
    """
    col = ENTITY_COLUMNS[brand_name]
    rows = []
    cpu, mem, temp = _walk_entity_columns(client, col)
    if brand_name in (BRAND_HUAWEI, BRAND_VRP) and not (cpu or mem or temp):
        # 华为新旧两代 OID 树不同（v5 及更早在 2011 下，v8 在 56813 下）：按判断出的那一代取不到，就试另一代
        other = BRAND_VRP if brand_name == BRAND_HUAWEI else BRAND_HUAWEI
        other_cpu, other_mem, other_temp = _walk_entity_columns(client, ENTITY_COLUMNS[other])
        if other_cpu or other_mem or other_temp:
            log.event("INFO", "entity",
                      note=u"按 %s 的 OID 取不到 CPU/内存/温度，改用 %s 的 OID 取到了数据：两代 OID 树自动回退，风扇、电源也按后者采集"
                      % (BRAND_LABEL[brand_name], BRAND_LABEL[other]))
            brand_name, col = other, ENTITY_COLUMNS[other]
            cpu, mem, temp = other_cpu, other_mem, other_temp
    high = walk_numbers(client, col["high"]) if col["high"] else {}
    names = walk_texts(client, OID_ENT_NAME)
    state["entity_names"] = names          # 光功率表按实体名对应接口时复用，见 optical_to_interfaces()
    classes = walk_numbers(client, OID_ENT_CLASS)
    kept, skipped = [], {"class": 0, "card": 0, "cpu": 0, "name": 0}
    indexes = sorted(set(cpu) | set(mem) | set(temp), key=numeric_key)
    for idx in indexes:
        name = names.get(idx)
        if idx in classes and classes[idx] != ENT_CLASS_MODULE:
            skipped["class"] += 1
            continue
        if name is not None and u"Card" in name:
            skipped["card"] += 1
            continue
        if cpu.get(idx) is None or cpu[idx] <= 0:
            skipped["cpu"] += 1
            continue
        if name is None:
            # 实体名称列里没有这个实体：metricbeat 型套件查不到名称会丢掉这一行；这里保留并用序号占位
            name = u"Entity %s" % idx
            skipped["name"] += 1
        kept.append(idx)
        rows.append({"dims": {D_CPU_NAME: name, D_CPU_INDEX: idx}, "vals": {K_CPU: cpu[idx]}})
        if idx in mem:
            rows.append({"dims": {D_MEM_NAME: name, D_MEM_INDEX: idx}, "vals": {K_MEM_UTIL: mem[idx]}})
        if is_temperature(temp.get(idx), True):
            values = {K_TEMP_VAL: temp[idx]}
            if idx in high:
                values[K_TEMP_HIGH] = high[idx]
            rows.append({"dims": {D_TEMP_NAME: name, D_TEMP_INDEX: idx}, "vals": values})
    log.event("DEBUG", "entity",
              note=(u"%s 实体：CPU/内存/温度表共 %d 个实体，保留 %d 个（按板卡类别、名称不含 Card、CPU 使用率大于 0 过滤："
                    u"类别不符 %d、名称含 Card %d、CPU 为 0 或取不到 %d%s），输出 %d 行"
                    % (BRAND_LABEL[brand_name], len(indexes), len(kept), skipped["class"], skipped["card"], skipped["cpu"],
                       u"、名称表缺行 %d" % skipped["name"] if skipped["name"] else u"", len(rows))),
              entities=len(indexes), kept=len(kept), skipped=dict((key, value) for key, value in skipped.items() if value))
    if indexes and not kept:
        log.problem("ENTITY_FILTERED", u"%s 设备有 %d 个实体的 CPU/内存/温度读数，但全部被过滤：没有输出 CPU、内存、温度指标" % (BRAND_LABEL[brand_name], len(indexes)),
                    u"实体类别不是板卡（entPhysicalClass≠9）、实体名称含 Card，或 CPU 使用率为 0",
                    u"把任务参数 logLevel 设为 DEBUG 查看「实体」一步的过滤计数；若设备把板卡标成了别的类别，需按该型号调整过滤条件",
                    level="WARN")
    if not classes and indexes:
        log.event("INFO", "entity", note=u"设备没有 entPhysicalClass（1.3.6.1.2.1.47.1.1.1.1.5）这一列，未按实体类别过滤")
    rows += collect_fan_power(client, log, col)
    state["entity_rows"] = len(rows)
    return rows


def collect_fan_power(client, log, col):
    """风扇、电源。索引带实体号时（华为/VRP：<实体>.<序号>）拆成 fan_index / power_index 两维。"""
    rows = []
    for label, oid, key, name_dim, index_dim, prefix in (
            (u"风扇", col["fan"], K_FAN, D_FAN_NAME, D_FAN_INDEX, u"FAN"),
            (u"电源", col["power"], K_PWR, D_PWR_NAME, D_PWR_INDEX, u"POWER")):
        values = walk_numbers(client, oid)
        for idx in sorted(values, key=numeric_key):
            dims = {}
            if col["split_index"]:
                parts = idx.rsplit(".", 1)
                if len(parts) == 2:
                    dims[index_dim], number = parts[0], parts[1]
                else:
                    dims[index_dim], number = idx, idx
                dims[name_dim] = u"%s:%s" % (prefix, number)
            else:
                dims[name_dim] = u"%s:%s" % (prefix, idx)
            rows.append({"dims": dims, "vals": {key: values[idx]}})
        log.event("DEBUG", "fanpower", note=u"%s %s 个（%s）" % (label, len(values), oid), count=len(values))
    present_oid = col.get("present")
    if present_oid:
        present = walk_numbers(client, present_oid)
        for idx in sorted(present, key=numeric_key):
            parts = idx.rsplit(".", 1)
            entity, number = (parts[0], parts[1]) if len(parts) == 2 else (idx, idx)
            rows.append({"dims": {D_PWR_INDEX: entity, D_PWR_NAME: u"POWER:%s" % number}, "vals": {K_PWR_PRESENT: present[idx]}})
        log.event("DEBUG", "fanpower", note=u"电源在位状态 %s 个（%s）" % (len(present), present_oid), count=len(present))
    return rows


def collect_cisco(client, log, state):
    """Cisco：CPU（cpmCPUTotal5minRev）、内存池（已用/空闲/使用率）、环境监控（温度值/状态、风扇、电源）。

    风扇/电源/温度的名称取 CISCO-ENVMON-MIB 自己的描述列（ciscoEnvMon*Descr）；描述列没有时退回实体名称表。
    metricbeat 型套件是按 entPhysicalName 查表，序号与实体索引对不上时会取到别的实体名。
    """
    rows = []
    cpu = walk_numbers(client, CISCO["cpu"])
    cpu_names = walk_texts(client, CISCO["cpu_name"])
    for idx in sorted(cpu, key=numeric_key):
        rows.append({"dims": {D_CPU_NAME: part_name(idx, cpu_names.get(idx), u"CPU")}, "vals": {K_CPU: cpu[idx]}})
    used = walk_numbers(client, CISCO["mem_used"])
    free = walk_numbers(client, CISCO["mem_free"])
    mem_names = walk_texts(client, CISCO["mem_name"])
    for idx in sorted(set(used) | set(free), key=numeric_key):
        values = {}
        if idx in used:
            values[K_MEM_USED] = used[idx]
        if idx in free:
            values[K_MEM_FREE] = free[idx]
        if idx in used and idx in free and (used[idx] + free[idx]) > 0:
            # 先转 float：py2 下两个整数相除是整除（400 / 1000 得 0）
            values[K_MEM_UTIL] = float(used[idx]) / (float(used[idx]) + float(free[idx])) * 100.0
        if values:
            rows.append({"dims": {D_MEM_NAME: part_name(idx, mem_names.get(idx), u"Memory")}, "vals": values})
    ent_names = walk_texts(client, OID_ENT_NAME)
    temp_val = walk_numbers(client, CISCO["temp_val"])
    temp_status = walk_numbers(client, CISCO["temp_status"])
    temp_names = walk_texts(client, CISCO["temp_name"])
    for idx in sorted(set(temp_val) | set(temp_status), key=numeric_key):
        values = {}
        if idx in temp_status:
            values[K_TEMP_STATUS] = temp_status[idx]
        if is_temperature(temp_val.get(idx)):
            values[K_TEMP_VAL] = temp_val[idx]
        if values:
            rows.append({"dims": {D_TEMP_NAME: part_name(idx, temp_names.get(idx) or ent_names.get(idx), u"Sensor")},
                         "vals": values})
    fan = walk_numbers(client, CISCO["fan_status"])
    fan_names = walk_texts(client, CISCO["fan_name"])
    for idx in sorted(fan, key=numeric_key):
        rows.append({"dims": {D_FAN_NAME: part_name(idx, fan_names.get(idx) or ent_names.get(idx), u"FAN")}, "vals": {K_FAN: fan[idx]}})
    power = walk_numbers(client, CISCO["power_status"])
    power_names = walk_texts(client, CISCO["power_name"])
    for idx in sorted(power, key=numeric_key):
        rows.append({"dims": {D_PWR_NAME: part_name(idx, power_names.get(idx) or ent_names.get(idx), u"POWER")}, "vals": {K_PWR: power[idx]}})
    log.event("DEBUG", "cisco",
              note=u"Cisco：CPU %d 个、内存池 %d 个、温度传感器 %d 个、风扇 %d 个、电源 %d 个，输出 %d 行"
              % (len(cpu), len(set(used) | set(free)), len(set(temp_val) | set(temp_status)), len(fan), len(power), len(rows)),
              cpu=len(cpu), memory=len(set(used) | set(free)), temperature=len(set(temp_val) | set(temp_status)), fan=len(fan), power=len(power))
    state["entity_rows"] = len(rows)
    return rows


def collect_ruijie(client, log, state):
    """锐捷：电源、风扇（带描述名）、温度（索引为 设备.保留.传感器 三段，带描述名与高阈值）、内存池、CPU（标量）。"""
    rows = []
    power = walk_numbers(client, RUIJIE["power"])
    power_names = walk_texts(client, RUIJIE["power_name"])
    for idx in sorted(power, key=numeric_key):
        rows.append({"dims": {D_PWR_NAME: part_name(idx, power_names.get(idx), u"POWER")}, "vals": {K_PWR: power[idx]}})
    fan = walk_numbers(client, RUIJIE["fan"])
    fan_names = walk_texts(client, RUIJIE["fan_name"])
    for idx in sorted(fan, key=numeric_key):
        rows.append({"dims": {D_FAN_NAME: part_name(idx, fan_names.get(idx), u"FAN")}, "vals": {K_FAN: fan[idx]}})
    temp = walk_numbers(client, RUIJIE["temp"])
    high = walk_numbers(client, RUIJIE["temp_high"])
    temp_names = walk_texts(client, RUIJIE["temp_name"])
    for idx in sorted(temp, key=numeric_key):
        if not is_temperature(temp[idx]):
            continue
        values = {K_TEMP_VAL: temp[idx]}
        if idx in high:
            values[K_TEMP_HIGH] = high[idx]
        rows.append({"dims": {D_TEMP_NAME: part_name(idx.rsplit(".", 1)[-1], temp_names.get(idx), u"Sensor")}, "vals": values})
    mem = walk_numbers(client, RUIJIE["mem"])
    for idx in sorted(mem, key=numeric_key):
        rows.append({"dims": {D_MEM_NAME: u"Memory %s" % idx}, "vals": {K_MEM_UTIL: mem[idx]}})
    cpu = scalar_number(client, RUIJIE["cpu"])
    if cpu is not None:
        rows.append({"dims": {D_CPU_NAME: u"CPU"}, "vals": {K_CPU: cpu}})
    log.event("DEBUG", "ruijie",
              note=u"锐捷：CPU %s、内存池 %d 个、温度传感器 %d 个、风扇 %d 个、电源 %d 个，输出 %d 行"
              % (cpu if cpu is not None else u"取不到", len(mem), len(temp), len(fan), len(power), len(rows)))
    state["entity_rows"] = len(rows)
    return rows


def collect_dc(client, log, state):
    """神州数码：设备没有描述名列，风扇/电源/传感器名称用「前缀:序号」。"""
    rows = []
    for label, oid, key, dim, prefix in ((u"电源", DC["power"], K_PWR, D_PWR_NAME, u"POWER"),
                                         (u"风扇", DC["fan"], K_FAN, D_FAN_NAME, u"FAN")):
        values = walk_numbers(client, oid)
        for idx in sorted(values, key=numeric_key):
            rows.append({"dims": {dim: u"%s:%s" % (prefix, idx)}, "vals": {key: values[idx]}})
        log.event("DEBUG", "dc", note=u"神州数码 %s %d 个（%s）" % (label, len(values), oid), count=len(values))
    temp = walk_numbers(client, DC["temp"])
    for idx in sorted(temp, key=numeric_key):
        if is_temperature(temp[idx]):
            rows.append({"dims": {D_TEMP_NAME: u"Sensor:%s" % idx}, "vals": {K_TEMP_VAL: temp[idx]}})
    cpu = walk_numbers(client, DC["cpu"])
    for idx in sorted(cpu, key=numeric_key):
        rows.append({"dims": {D_CPU_NAME: u"CPU %s" % idx}, "vals": {K_CPU: cpu[idx]}})
    mem = walk_numbers(client, DC["mem"])
    for idx in sorted(mem, key=numeric_key):
        rows.append({"dims": {D_MEM_NAME: u"Memory %s" % idx}, "vals": {K_MEM_UTIL: mem[idx]}})
    log.event("DEBUG", "dc", note=u"神州数码：CPU %d 个、内存 %d 个、温度传感器 %d 个，输出 %d 行" % (len(cpu), len(mem), len(temp), len(rows)))
    state["entity_rows"] = len(rows)
    return rows


def collect_gigamon(client, log, state):
    """Gigamon：OID 返回的是文本（如 “cpu load: 3.25%”“[ps1: 1]”），用正则取数。"""
    rows = []
    for label, oid, key, name_dim, name, pattern in (
            (u"CPU", GIGAMON["cpu"], K_CPU, D_CPU_NAME, u"CPU", u"cpu load:\\s*(\\d+(?:\\.\\d+)?)%"),
            (u"内存", GIGAMON["mem"], K_MEM_UTIL, D_MEM_NAME, u"Memory", u"memory load:\\s*(\\d+(?:\\.\\d+)?)%")):
        raw, _rc, _err = client.get_detail(oid + ".0")
        _value, text = _parse_value(raw)
        match = re.search(pattern, safe_text(text))
        if match:
            rows.append({"dims": {name_dim: name}, "vals": {key: float(match.group(1))}})
        else:
            log.event("INFO", "gigamon", note=u"Gigamon %s（%s）取不到或格式不符：%s" % (label, oid, ascii_line(text)[:120]))
    raw, _rc, _err = client.get_detail(GIGAMON["power"] + ".0")
    _value, text = _parse_value(raw)
    # 电源形如 [ps1: 1]：方括号里是「名称: 状态值」；状态值不是数字时不输出（无法判断含义）
    for name, word in GIGAMON_POWER_RE.findall(safe_text(text)):
        if re.match(u"^\\d+(?:\\.\\d+)?$", word):
            rows.append({"dims": {D_PWR_NAME: safe_text(name)}, "vals": {K_PWR: float(word)}})
    log.event("DEBUG", "gigamon", note=u"Gigamon：输出 %d 行（CPU、内存、电源的读数从文本里解析）" % len(rows), rows=len(rows))
    state["entity_rows"] = len(rows)
    return rows


def collect_device(client, log, state, brand_name):
    """设备级指标（CPU/内存/温度/风扇/电源）；未识别品牌没有设备级指标。"""
    if brand_name in ENTITY_COLUMNS:
        return collect_entity_brand(client, log, state, brand_name)
    if brand_name == BRAND_CISCO:
        return collect_cisco(client, log, state)
    if brand_name == BRAND_RUIJIE:
        return collect_ruijie(client, log, state)
    if brand_name == BRAND_DC:
        return collect_dc(client, log, state)
    if brand_name == BRAND_GIGAMON:
        return collect_gigamon(client, log, state)
    state["entity_rows"] = 0
    log.event("INFO", "device", note=u"品牌未识别：只采通用接口指标、运行时长与 STP，不采设备级指标")
    return []


# ============================================================================
# 通用：运行时长、STP、接口
# ============================================================================
def oper_state_text(code):
    """ifOperStatus 状态码 → 实际状态文本；状态码不是整数时返回 None。"""
    try:
        number = float(code)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")) or number != int(number):
        return None
    number = int(number)
    return IF_OPER_STATE_TEXT.get(number, u"other(%d)" % number)


def collect_scalars(client, log):
    """运行时长（sysUpTime，单位 0.01 秒 → 秒）与 STP 累计拓扑变化次数。返回 {指标: 值}。"""
    values = {}
    raw, _rc, _err = client.get_detail(OID_SYSUPTIME)
    ticks, _text = _parse_value(raw)
    if ticks is not None:
        values[K_UPTIME] = round(float(ticks) * 0.01, 2)
    raw, _rc, _err = client.get_detail(OID_STP_TOP_CHANGES)
    changes, _text = _parse_value(raw)
    if changes is not None:
        values[K_STP] = float(changes)
    log.event("DEBUG", "scalars",
              note=u"运行时长 %s 秒；STP 累计拓扑变化 %s" % (
                  values.get(K_UPTIME) if K_UPTIME in values else u"取不到",
                  values.get(K_STP) if K_STP in values else u"取不到（未启用 STP 或不支持 BRIDGE-MIB）"),
              uptime=values.get(K_UPTIME), stp_topchanges=values.get(K_STP))
    return values


# 光功率表里「没有有效读数」的占位值（原值单位 0.01 dBm），按品牌。
# 华为云山 OS 的 S5755-H 实测为 -1（未插光模块、该端口不支持）；H3C Comware 7 实测为 2147483647（32 位整数最大值，
# 设备用它表示读数无效——0.1.5 及之前把它当成 21474836.47 dBm 输出，光功率状态也跟着判成「过高」）。
OPTICAL_NO_READING = {BRAND_HUAWEI: (-1,), BRAND_H3C: (2147483647,)}
OPTICAL_NO_READING_TEXT = {-1: u"未插光模块或该端口不支持", 2147483647: u"32 位整数最大值，设备用它表示读数无效"}
OPTICAL_IMPOSSIBLE = 1000000        # |原值| ≥ 100 万即 1 万 dBm，物理上不可能：不分品牌一律当无效读数


def optical_reading_valid(brand_name, value):
    """光功率原值是不是有效读数：不是该品牌已知的占位值，也没有大到物理上不可能。"""
    if value in OPTICAL_NO_READING.get(brand_name, ()):
        return False
    try:
        return abs(float(value)) < OPTICAL_IMPOSSIBLE
    except (TypeError, ValueError):
        return False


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


def optical_readings(client, log, state):
    """读光功率表并去掉无效读数：[(指标, {表索引: 原始值}, 表 OID)]；没有光功率表的品牌返回 []。"""
    brand_name = state.get("brand")
    out, dropped = [], {}
    for key, oid in optical_tables(brand_name):
        table = walk_numbers(client, oid)
        for index in [one for one, value in table.items() if not optical_reading_valid(brand_name, value)]:
            value = table[index]
            dropped[value] = dropped.get(value, 0) + 1
            del table[index]
        out.append((key, table, oid))
    if dropped:
        def text(value):                 # 占位值的含义；不在已知清单里的一律是「物理上不可能的读数」
            return OPTICAL_NO_READING_TEXT.get(value, u"物理上不可能的读数")
        items = sorted(dropped)
        if len(items) == 1:
            note = u"光功率表里 %d 行读数是 %d（%s），不输出" % (dropped[items[0]], items[0], text(items[0]))
        else:
            note = u"光功率表里 %d 行读数是无效值（%s），不输出" % (
                sum(dropped.values()), u"、".join(u"%d ×%d（%s）" % (one, dropped[one], text(one)) for one in items))
        log.event("INFO", "optical.invalid", note=note, dropped=sum(dropped.values()))
    state["optical_dropped"] = dict(dropped)      # 供缺指标的原因说明用：有读数因为占位值被丢弃
    if brand_name == BRAND_H3C:
        # H3C 光功率有新旧两组 OID，同一方向设备只会支持其中一组：说明这次是哪种情况，免得把「另一组没数据」当成缺指标
        new_rows = sum(len(table) for key, table, _oid in out if key in (K_IF_RX, K_IF_TX))
        old_rows = sum(len(table) for key, table, _oid in out if key in (K_IF_RX_OLD, K_IF_TX_OLD))
        if new_rows and old_rows:
            verdict = u"两组都有数据，两组指标都输出（光功率状态按新版算）"
        elif new_rows:
            verdict = u"只有新版有数据（旧版两项指标不输出，属预期）"
        elif old_rows:
            verdict = u"只有旧版有数据（新版两项指标不输出，属预期）"
        else:
            verdict = u"两组都没有数据"
        log.event("DEBUG", "optical.oidset", note=u"H3C 光功率两组 OID：新版 %d 行、旧版 %d 行；%s" % (new_rows, old_rows, verdict),
                  new_rows=new_rows, old_rows=old_rows)
    return out


def optical_to_interfaces(client, state, if_names, readings):
    """光功率表的索引 → 接口索引（ifName 表的键）。返回 ({表索引: 接口索引}, 统计)。

    老设备的表索引就是接口索引。部分华为机型（CloudEngine S5755-H，云山 OS，2026-12-17 真机日志实证）的表索引是端口实体的
    索引（entPhysicalIndex），与接口索引是两套编号（如 25GE1/0/2 的表索引是 16850691、接口索引是个小整数），一行都对不上；
    这类设备经「实体索引 → 实体名（entPhysicalName）→ 接口名（ifName）」对应到接口。
    """
    stat = {"direct": 0, "entity": 0, "unmapped": 0, "examples": []}
    mapping, pending = {}, []
    for index in sorted(set(one for _key, table, _oid in readings for one in table), key=numeric_key):
        if index in if_names:
            mapping[index] = index
            stat["direct"] += 1
        else:
            pending.append(index)
    if pending:
        entity_names = state.get("entity_names")
        if entity_names is None:
            entity_names = walk_texts(client, OID_ENT_NAME)
            state["entity_names"] = entity_names
        by_name = {}
        for if_index, name in if_names.items():
            by_name.setdefault(name, []).append(if_index)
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


# 光功率状态：接收、发送各一个，按各自的光功率所在的区间分档，档位名称沿用光模块数字诊断（SFF-8472 DOM）
# 的叫法——预警（warning）提醒余量不足，告警（alarm）表示已经超出可用范围。
OPTICAL_LOW_ALARM = -15.0          # dBm：低于它为「过低」。与现网 Zabbix 触发器「光口收发光功率异常(<-15dBm)」、本套件原来的光功率告警条件同一口径
OPTICAL_LOW_WARNING = -12.0        # dBm：低于它为「偏低」。距告警线不足 3 dB——光功率余量的经验值
OPTICAL_HIGH_WARNING = 3.0         # dBm：高于它为「偏高」
OPTICAL_HIGH_ALARM = 5.0           # dBm：高于它为「过高」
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


def collect_ports(client, log, state, sample_seconds):
    """接口指标：采集设备的全部接口，每个接口一行（维度 device_ifname）。

    第一次采样读静态列与全部计数列；sample_seconds>0 时等待后把计数列再读一次，算每秒速率与带宽利用率。
    """
    names = walk_texts(client, OID_IF_NAME)
    if not names:
        log.problem("IF_TABLE_EMPTY", u"接口表没有数据：未输出接口指标",
                    u"设备的 ifName（1.3.6.1.2.1.31.1.1.1.1）walk 无返回，可能是 SNMP 视图不含 IF-MIB 或设备不支持",
                    u"在执行节点执行 snmpwalk -v <版本> -c <团体名> udp:<设备IP>:<端口> 1.3.6.1.2.1.31.1.1.1.1 确认有返回；设备不提供 IF-MIB 时接口指标为空属预期",
                    level="WARN")
        state["interface_total"] = state["interface_rows"] = 0
        return []
    speed = walk_numbers(client, OID_IF_HIGH_SPEED)
    admin = walk_numbers(client, OID_IF_ADMIN)
    oper = walk_numbers(client, OID_IF_OPER)
    duplex = walk_numbers(client, OID_DUPLEX)
    optical = optical_readings(client, log, state)
    optical_map, optical_stat = optical_to_interfaces(client, state, names, optical)
    optical_by_if = {}
    for index, target in optical_map.items():
        optical_by_if.setdefault(target, []).append(index)
    first, source = [], []
    for primary, fallback, _counter, _rate, _util in COUNTER_SPECS:
        values = walk_numbers(client, primary)
        used = primary
        if not values and fallback:
            values, used = walk_numbers(client, fallback), fallback
        first.append(values)
        source.append(used)
    first_time = dict((oid, client.walk_times.get(oid)) for oid in set(source))
    second, elapsed = [None] * len(COUNTER_SPECS), {}
    if sample_seconds > 0:
        log.event("DEBUG", "if.sample", note=u"接口计数二次采样：等待 %g 秒后重新读取 %d 列计数" % (sample_seconds, len(COUNTER_SPECS)))
        time.sleep(sample_seconds)
        for index, oid in enumerate(source):
            second[index] = walk_numbers(client, oid)
        for oid in set(source):
            started, finished = first_time.get(oid), client.walk_times.get(oid)
            if started is not None and finished is not None:
                elapsed[oid] = finished - started
    rows, link_up, rate_rows = [], 0, 0
    gate = {"up": 0, "not_up": 0, "duplex_skipped": 0, "optical_skipped": 0}
    optical_states, abnormal = {u"接收": {}, u"发送": {}}, []
    for idx in sorted(names, key=numeric_key):
        values = {}
        if idx in speed:
            values[K_IF_SPEED] = speed[idx]
        if idx in admin:
            values[K_IF_ADMIN] = admin[idx]
        is_up = False
        if idx in oper:
            values[K_IF_OPER] = oper[idx]
            text = oper_state_text(oper[idx])
            if text:
                values[K_IF_OPER_STATE] = text
            is_up = oper[idx] == 1.0
        if is_up:
            gate["up"] += 1
        elif idx in oper:
            gate["not_up"] += 1
        has_rate = False
        for index, (_primary, _fallback, counter, rate_key, util_key) in enumerate(COUNTER_SPECS):
            if idx not in first[index]:
                continue
            values[counter] = first[index][idx]
            if second[index] is None:
                continue
            seconds = elapsed.get(source[index])
            rate, _reason = compute_rate(first[index][idx], second[index].get(idx), seconds)
            if rate is None:
                continue
            values[rate_key] = rate
            has_rate = True
            if util_key:
                utilization, _reason = compute_utilization(rate, speed.get(idx))
                if utilization is not None:
                    values[util_key] = utilization
        rate_rows += 1 if has_rate else 0
        if is_up:
            if idx in duplex:
                values[K_IF_DUPLEX] = duplex[idx]
            for key, table, _oid in optical:
                for index in optical_by_if.get(idx, ()):
                    if index in table:
                        values[key] = round(table[index] * OPTICAL_SCALE, 2)   # 原值单位 0.01 dBm；保留两位小数，去掉浮点尾数
                        break
            # 光功率状态：接收、发送各算一个，按各自的光功率所在区间分档（新旧两组 OID 都看，各有读数时以新的一组为准）
            for direction, power, key in ((u"接收", values.get(K_IF_RX, values.get(K_IF_RX_OLD)), K_IF_RX_POWER_STATE),
                                          (u"发送", values.get(K_IF_TX, values.get(K_IF_TX_OLD)), K_IF_TX_POWER_STATE)):
                level = optical_level(power)
                if level is None:
                    continue
                values[key] = level
                optical_states[direction][level] = optical_states[direction].get(level, 0) + 1
                if level != u"normal" and len(abnormal) < 8:
                    abnormal.append(u"%s%s%s（%s dBm）" % (names[idx], direction, OPTICAL_STATE_TEXT[level], power))
        else:
            gate["duplex_skipped"] += 1 if idx in duplex else 0
            gate["optical_skipped"] += sum(1 for _key, table, _oid in optical for index in optical_by_if.get(idx, ()) if index in table)
        if values:
            rows.append({"dims": {D_IFNAME: names[idx]}, "vals": values})
    fallback_used = [used for index, used in enumerate(source) if used != COUNTER_SPECS[index][0] and first[index]]
    state["optical_stat"] = dict((key, value) for key, value in optical_stat.items() if key != "examples")
    state["optical_states"] = dict((direction, dict(counts)) for direction, counts in optical_states.items())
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
    if optical:
        log.event("WARN" if optical_stat["unmapped"] else "DEBUG", "optical.map",
                  note=(u"光功率表共 %d 行有效读数：表索引直接是接口索引的 %d 行，经实体名对应到接口的 %d 行，对不到接口的 %d 行%s"
                        % (sum(len(table) for _key, table, _oid in optical), optical_stat["direct"], optical_stat["entity"],
                           optical_stat["unmapped"], (u"（如 %s）" % u"、".join(optical_stat["examples"])) if optical_stat["unmapped"] else u"")),
                  direct=optical_stat["direct"], entity=optical_stat["entity"], unmapped=optical_stat["unmapped"],
                  examples=list(optical_stat["examples"]))
    log.event("DEBUG", "if.metrics",
              note=u"接口：发现 %d 个，输出 %d 行；link up %d 个、非 up %d 个；%d 行输出速率类指标；双工与光功率只对 link up 的端口输出："
              u"%d 个非 up 端口的双工、%d 个非 up 端口的光功率读数未输出（未协商/无光时的底数，不是有效值）%s"
              % (len(names), len(rows), gate["up"], gate["not_up"], rate_rows, gate["duplex_skipped"], gate["optical_skipped"],
                 (u"；64 位字节计数表无数据，已回退 32 位计数表：%s" % u", ".join(fallback_used)) if fallback_used else u""),
              discovered=len(names), rows=len(rows), link_up_ports=gate["up"], link_not_up_ports=gate["not_up"],
              rate_rows=rate_rows, duplex_skipped_not_up=gate["duplex_skipped"], optical_skipped_not_up=gate["optical_skipped"],
              counter_source=list(source), sample_seconds=sample_seconds, elapsed=dict((oid, round(value, 3)) for oid, value in elapsed.items()))
    state["interface_total"] = len(names)
    state["interface_rows"] = len(rows)
    state["rate_rows"] = rate_rows
    state["link_gate"] = dict(gate)
    state["counter_source"] = list(source)
    return rows


def collect_all(client, log, state, sample_seconds=0.0):
    """采集一轮，返回指标行列表。state 记录本轮的计数与判定，供 DEBUG 叙事和未输出原因使用。"""
    brand_name = state["brand"]
    rows = [{"dims": {D_IP: state["ip"]}, "vals": {K_SNMP_AVAILABLE: 1.0}}]
    scalars = collect_scalars(client, log)
    if scalars:
        rows.append({"dims": {}, "vals": scalars})
    rows += collect_device(client, log, state, brand_name)
    rows += collect_ports(client, log, state, sample_seconds)
    return rows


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

    例外：STRING_METRICS 里的文本指标（端口link实际状态、接收光功率状态、发送光功率状态）保留非空字符串，其余类型丢弃；没有维度值的维度不输出。
    """
    out = []
    for row in records:
        dims = dict((safe_text(key), safe_text(value)) for key, value in row["dims"].items() if safe_text(value) != "")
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
            out.append({"dims": dims, "vals": vals})
    return out


DEVICE_METRICS = {
    BRAND_CISCO: (K_CPU, K_MEM_USED, K_MEM_FREE, K_MEM_UTIL, K_TEMP_STATUS, K_TEMP_VAL, K_FAN, K_PWR),
    BRAND_H3C: (K_CPU, K_MEM_UTIL, K_TEMP_VAL, K_FAN, K_PWR, K_IF_RX, K_IF_TX, K_IF_RX_OLD, K_IF_TX_OLD, K_IF_RX_POWER_STATE, K_IF_TX_POWER_STATE),
    BRAND_HUAWEI: (K_CPU, K_MEM_UTIL, K_TEMP_VAL, K_TEMP_HIGH, K_FAN, K_PWR, K_PWR_PRESENT, K_IF_RX, K_IF_TX, K_IF_RX_POWER_STATE, K_IF_TX_POWER_STATE),
    BRAND_VRP: (K_CPU, K_MEM_UTIL, K_TEMP_VAL, K_TEMP_HIGH, K_FAN, K_PWR),
    BRAND_RUIJIE: (K_CPU, K_MEM_UTIL, K_TEMP_VAL, K_TEMP_HIGH, K_FAN, K_PWR),
    BRAND_DC: (K_CPU, K_MEM_UTIL, K_TEMP_VAL, K_FAN, K_PWR),
    BRAND_GIGAMON: (K_CPU, K_MEM_UTIL, K_PWR),
    BRAND_GENERIC: (),
}


def expected_metrics(brand_name):
    """应输出的指标清单：[SUMMARY] 据此说明每个未输出项的原因。"""
    return list(DEVICE_METRICS.get(brand_name, ())) + list(PORT_METRICS) + list(SCALAR_METRICS)


# H3C 光功率的新旧两组 OID，同一方向二选一：设备只会支持其中一组
OPTICAL_ALTERNATIVES = ((K_IF_RX, K_IF_RX_OLD), (K_IF_TX, K_IF_TX_OLD))


def missing_metrics(expected, emitted):
    """应输出却没有输出的指标。

    H3C 的光功率新旧两组 OID 是二选一的：同一方向有一组输出了，另一组就不算缺（设备支持新版时旧版两项必然没有
    数据，反之亦然）；两组都没有数据才计入未输出。"""
    missing = [key for key in expected if key not in emitted]
    for group in OPTICAL_ALTERNATIVES:
        if any(key in emitted for key in group):
            missing = [key for key in missing if key not in group]
    return missing


def snmp_delay_diagnosis(stats):
    """超时重传明显时的一条诊断 {level, symptom, cause, fix}；没有超时重传返回 None。"""
    waits = stats.get("waits") or 0
    if not waits:
        return None
    timeout = stats.get("timeout") or SNMP_TIMEOUT
    symptom = (u"SNMP 命令合计 %.1f 秒，其中约 %d 秒是在等设备回应：%d 条命令里有 %d 条的耗时是 %g 秒的整数倍多，"
               u"按耗时估算有 %d 次请求没在 %g 秒内得到回应（占 SNMP 耗时约 %.0f%%）"
               % (stats.get("spent", 0.0), stats["wait_seconds"], stats.get("commands", 0), stats.get("slow_commands", 0),
                  timeout, waits, timeout, 100.0 * stats["wait_seconds"] / stats.get("spent", 1.0)))
    cause = (u"请求等满 %g 秒没有回应，net-snmp 才重传：设备的 SNMP 进程忙不过来，或执行节点到设备的链路丢包。"
             u"同一台设备同时被多个系统采集（Zabbix、平台上的其它采集任务）时容易出现。"
             u"任务的超时时间小于一次采集的耗时时，平台上表现为 run timeout" % timeout)
    fix = (u"①任务的超时时间要大于一次采集的耗时，建议不小于 300 秒，采集间隔不小于 5 分钟；"
           u"②确认同一台设备没有被重复采集（平台上的采集任务、Zabbix），能停的停掉或错开时间；"
           u"③在执行节点单独计时一条命令，看脚本之外是否也慢：snmpbulkwalk -v2c -c <团体名> -On -t %g -r %d -Cr%d "
           u"<设备IP>:161 1.3.6.1.2.1.2.2.1.20" % (timeout, SNMP_RETRIES, BULK_ROWS))
    return {"level": "WARN" if waits >= 2 else "INFO", "symptom": symptom, "cause": cause, "fix": fix}


def report_snmp(log, stats):
    """DEBUG：批量遍历的状态，以及本次 SNMP 的命令数、请求数、按耗时估算的超时重传；等待明显时登记一条诊断。"""
    if stats["bulk_off_reason"]:
        log.event("INFO", "snmp.bulk", note=u"批量遍历（snmpbulkwalk）已停用，改用 snmpwalk：%s" % stats["bulk_off_reason"])
    elif stats["bulk"]:
        log.event("DEBUG", "snmp.bulk",
                  note=u"批量遍历：v2c / v3 用 snmpbulkwalk（一次请求取 %d 行），本次 %d 条；逐行 snmpwalk %d 条"
                       % (BULK_ROWS, stats["bulk_commands"], stats["walk_commands"]))
    else:
        log.event("DEBUG", "snmp.bulk", note=u"SNMPv1 没有 GetBulk，全部用 snmpwalk（本次 %d 条）" % stats["walk_commands"])
    note = (u"SNMP：命令 %d 条，应答 %d 行、约 %d 次请求，合计 %.1f 秒；%d 条命令的耗时超过 %g 秒"
            % (stats["commands"], stats["rows"], stats["requests"], stats["spent"], stats["slow_commands"], stats["timeout"]))
    if stats["waits"]:
        note += u"，按耗时估算超时重传 %d 次、等待约 %d 秒" % (stats["waits"], stats["wait_seconds"])
    else:
        note += u"，没有超时重传"
    log.event("WARN" if stats["waits"] >= 2 else "DEBUG", "snmp.stats", note=note, **stats)
    diagnosis = snmp_delay_diagnosis(stats)
    if diagnosis:
        # 排在诊断最前面：它决定这次采集要多久，其它条目（光功率异常、缺指标）都在它之后
        log.problem("SNMP_RETRANSMIT", diagnosis["symptom"], diagnosis["cause"], diagnosis["fix"],
                    level=diagnosis["level"], first=True)


def verdict_lines(state, records):
    """一眼结论：本轮成功还是失败、哪台设备、什么原因、先改什么。放在 DEBUG 输出最前面。"""
    ip_addr = safe_text(state.get("ip"))
    if not state.get("snmp_ok"):
        symptom = safe_text(state.get("pre_err") or u"").strip().splitlines()
        tail = (u"：%s" % symptom[0]) if symptom else u""
        return [u"[VERDICT] 采集失败：设备 %s SNMP 不可达（snmpget sysDescr 返回码 %s%s），本轮只输出 snmp_available=0；先按 [DIAGNOSIS] 第 1 条的处理步骤排查。" % (
            ip_addr, state.get("pre_rc"), tail)]
    brand_name = state.get("brand")
    head = u"[VERDICT] 采集成功：设备 %s（SNMP 可达，品牌 %s，%s），输出 %d 行指标。" % (
        ip_addr, BRAND_LABEL.get(brand_name, brand_name), state.get("brand_basis") or u"-", len(records))
    gate = state.get("link_gate") or {}
    second = (u"[VERDICT] 设备/传感器 %d 行；接口 %d 个（发现 %d 个），其中 %d 行输出速率类指标；link up %d 个、非 up %d 个。" % (
        state.get("entity_rows", 0), state.get("interface_rows", 0), state.get("interface_total", 0),
        state.get("rate_rows", 0), gate.get("up", 0), gate.get("not_up", 0)))
    if gate.get("duplex_skipped") or gate.get("optical_skipped"):
        second += (u" 双工与光功率只对 link up 的端口输出：%d 个非 up 端口的双工、%d 个非 up 端口的光功率读数未输出（没起来的端口读到的不是有效值）。" % (
            gate.get("duplex_skipped", 0), gate.get("optical_skipped", 0)))
    elapsed = state.get("elapsed")
    missing = state.get("missing") or []
    tail = (u"应输出的指标全部输出。" if not missing else
            u"未输出 %d 项：%s——原因见 [DIAGNOSIS] 与 [SUMMARY]。" % (len(missing), u"、".join(missing)))
    elapsed_text = (u"%.1f 秒" % elapsed) if elapsed is not None else u"-"
    snmp_stats = state.get("snmp_stats") or {}
    if snmp_stats.get("waits"):
        elapsed_text += u"，其中约 %d 秒在等设备回应（SNMP 请求超时重传，见 [DIAGNOSIS]）" % snmp_stats["wait_seconds"]
    third = u"[VERDICT] 运行时长 %s；STP 累计拓扑变化 %s；二次采样间隔 %g 秒；耗时 %s。%s" % (
        (u"%s 秒" % state["uptime"]) if state.get("uptime") is not None else u"取不到",
        state.get("stp") if state.get("stp") is not None else u"取不到",
        state.get("sample_seconds") or 0,
        elapsed_text, tail)
    return [head, second, third]


def _optical_missing_reason(key, state, brand_name, gate):
    """光功率指标没有输出的原因（不含占位值的说明，那部分由 _missing_reason 补上）。"""
    if brand_name not in (BRAND_H3C, BRAND_HUAWEI):
        return u"光功率：该品牌没有光功率 OID（只有 H3C、华为输出）"
    if not gate:
        return u"光功率：接口表没有数据"
    optical_stat = state.get("optical_stat") or {}
    if optical_stat.get("unmapped") and not (optical_stat.get("direct") or optical_stat.get("entity")):
        return (u"光功率：光模块表有 %d 行读数，但都对不到接口上（表索引既不是接口索引，在实体名表里也找不到能对应上的端口）——"
                u"该型号的索引方式脚本还不认识，把 [OUTPUT] 里光功率表与实体名表（1.3.6.1.2.1.47.1.1.1.1.7）的输出发给开发人员" % optical_stat["unmapped"])
    if gate.get("optical_skipped"):
        return (u"光功率：只对 link up 的端口输出；%d 个 link 非 up 的端口在光模块表里有读数但未输出"
                u"（无光时的底数，不是有效值），link up 的端口在表里没有数据（未插光模块、不是光口，或该型号用的是另一组 OID）" % gate["optical_skipped"])
    if brand_name == BRAND_H3C:
        return (u"光功率：H3C 新旧两组 OID（1.3.6.1.4.1.25506.2.70.1.1.1.9 / .12 与 1.3.6.1.4.1.2011.10.2.70.1.1.1.9 / .12）"
                u"里，link up 的端口都没有有效读数（电口、未插光模块，或这台设备用的是脚本没有的第三组 OID）")
    return u"光功率：link up 的端口在光模块表里没有数据（未插光模块、不是光口，或该型号用的是另一组 OID）"


def _missing_reason(key, state):
    """DEBUG 摘要里解释某个指标为什么没输出。"""
    if not state.get("snmp_ok"):
        return u"SNMP 不可达，本轮未进入业务采集，见 [VERDICT]/[DIAGNOSIS]"
    brand_name = state.get("brand")
    gate = state.get("link_gate") or {}
    if key in OPTICAL_KEYS or key in (K_IF_RX_POWER_STATE, K_IF_TX_POWER_STATE):
        reason = _optical_missing_reason(key, state, brand_name, gate)
        dropped = state.get("optical_dropped") or {}
        if dropped and not reason.startswith(u"光功率：该品牌"):
            # 有读数因为占位值被丢弃：说清楚，免得被当成「link up 的端口在表里没有数据」
            reason += (u"；另外光模块表里有 %d 行读数是占位值（%s），没有输出——缺的正是这些 link up 的端口时，"
                       u"说明模块读数无效，按实际型号看待"
                       % (sum(dropped.values()), u"、".join(u"%d ×%d" % (value, number) for value, number in sorted(dropped.items()))))
        return reason
    if key == K_IF_DUPLEX:
        if state.get("interface_rows") == 0:
            return u"接口：没有可输出的接口（接口表为空）"
        if gate.get("duplex_skipped"):
            return (u"双工状态：只对 link up 的端口输出；%d 个 link 非 up 的端口有读数但未输出"
                    u"（没起来的端口未协商，读数无意义），link up 的端口在设备上没有这一列" % gate["duplex_skipped"])
        return u"双工状态：只对 link up 的端口输出；link up 的端口在设备上没有这一列（缺 EtherLike-MIB dot3StatsDuplexStatus）"
    if key in RATE_METRICS:
        if not state.get("sample_seconds"):
            return u"速率类：sampleInterval=0，未做二次采样"
        if state.get("interface_rows") == 0:
            return u"接口：没有可输出的接口（接口表为空）"
        return u"速率类：二次采样窗口内无法计算（端口速率为 0、计数器回绕或采样间隔为 0），明细见 [TRACE] if.metrics"
    if key in PORT_METRICS and state.get("interface_rows") == 0:
        return u"接口：没有可输出的接口（接口表为空）"
    if key in PORT_METRICS:
        return u"接口：对应列在设备上无数据（IF-MIB / EtherLike-MIB 缺列）"
    if key == K_UPTIME:
        return u"设备：sysUpTime 取不到"
    if key == K_STP:
        return u"设备：stpTopChanges 取不到（未启用 STP 或不支持 BRIDGE-MIB）"
    if key == K_SNMP_AVAILABLE:
        return u"设备：采集在前置检查之前已结束"
    if key in DEVICE_METRICS.get(brand_name, ()):
        if state.get("entity_rows") == 0:
            return u"设备：该品牌分支的设备级 OID 在这台设备上都没有数据（型号或软件版本不匹配，或品牌参数不对）"
        return u"设备：该部件没有读数（没有这个部件，或读数是占位值如温度 65535，不输出）"
    return u"设备：该品牌分支不输出这项指标（品牌与指标不匹配，或为未识别品牌）"


OPTICAL_KEYS = (K_IF_RX, K_IF_TX, K_IF_RX_OLD, K_IF_TX_OLD)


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
        expected = expected_metrics(state.get("brand")) if state.get("snmp_ok") else [K_SNMP_AVAILABLE]
        missing = missing_metrics(expected, emitted)
        elapsed = state.get("elapsed")
        snmp_stats = state.get("snmp_stats") or {}
        write_out(u"[SUMMARY] version=%s python=%s ip=%s brand=%s snmp=%s records=%d metrics=%d/%d missing=%d problems=%d snmp_commands=%d elapsed=%s snmp_rows=%d snmp_waits=%d\n" % (
            VERSION, sys.version.split()[0], safe_text(state.get("ip")), state.get("brand"),
            u"ok" if state.get("snmp_ok") else u"unreachable", len(records), len(expected) - len(missing),
            len(expected), len(missing), len(log.problems), state.get("command_count") or 0,
            (u"%.1fs" % elapsed) if elapsed is not None else u"-",
            snmp_stats.get("rows", 0), snmp_stats.get("waits", 0)))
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
    if u"timeout" in low or u"no response" in low:
        return (symptom,
                u"设备没有应答 SNMP 请求：IP/端口不通、IP 或端口填错、团体名（v2c）或 v3 认证参数不对、设备 ACL 未放行执行节点",
                u"①核对采集任务的设备 IP、SNMP 端口（默认 161）、SNMP 版本；②核对团体名（v2c）或 v3 用户名/安全级别/认证协议/认证密钥/加密协议/加密密钥；③在执行节点手工执行 snmpget -v2c -c <团体名> <设备IP>:<端口> 1.3.6.1.2.1.1.1.0（v3 改用 -v3 -u <用户> -l <安全级别> -a <协议> -A <密钥> -x <协议> -X <密钥>），能返回 sysDescr 才说明参数正确；④仍超时则检查设备侧 SNMP 访问控制与中间防火墙是否放行 UDP 161")
    if any(marker in low for marker in (u"unknown user", u"unknown username", u"authentication failure", u"wrongauthentication",
                                        u"unsupported security level", u"privacy", u"not in time window", u"decryption error")):
        return (symptom,
                u"SNMPv3 认证失败：用户名、安全级别、认证/加密协议或密钥与设备配置不一致",
                u"在设备上核对 SNMPv3 用户的安全级别（noAuthNoPriv/authNoPriv/authPriv）、认证协议与加密协议，把任务参数 security_level/username/auth_protocol/auth_key/priv_protocol/priv_key 改成一致；然后按上一条处理第③步的 v3 命令手工验证")
    if any(marker in low for marker in _PRECHECK_ERRORS):
        return (symptom,
                u"设备应答了，但 sysDescr（1.3.6.1.2.1.1.1.0）取不到",
                u"在执行节点对设备手工执行 snmpget -v2c -c <团体名> <设备IP>:<端口> 1.3.6.1.2.1.1.1.0 查看返回；若为 No Such Object 说明设备 SNMP 代理异常或该视图被限制，检查设备 SNMP 视图配置")
    return (symptom,
            u"snmpget 执行失败，原始错误见上方 [OUTPUT] 的 stderr",
            u"按 [OUTPUT] 中 snmpget 命令的 stderr 提示处理；常见为参数非法或执行节点权限不足，可在执行节点用 [TRACE] 里显示的命令（凭证已遮蔽，需补回）手工复现")


def _int_param(raw, name, default, low, high, fix):
    text = safe_text(raw).strip()
    if is_blank_param(text):
        return default
    try:
        value = int(text)
    except ValueError:
        raise ConfigError(u"任务参数 %s 必须是整数，当前值“%s”" % (name, text), fix)
    if value < low or value > high:
        raise ConfigError(u"任务参数 %s 必须在 %d 到 %d 之间，当前值 %d" % (name, low, high, value), fix)
    return value


def build_config():
    """校验任务参数，返回 (设备IP, 端口, 二次采样间隔秒)。"""
    ip_addr = safe_text(ip).strip()
    if not ip_addr or ip_addr.lower() in ("null", "none", "undefined", "<nil>") or ip_addr.startswith("$."):
        raise ConfigError(u"缺少有效的设备 IP（当前值“%s”）" % ip_addr,
                          u"检查采集任务的目标实例是否维护了 IP；任务参数 ip 的动态取值应为 $.ip，或改成具体设备地址")
    port_num = _int_param(port, "port", 161, 1, 65535,
                          u"把任务参数 port 改成 1~65535 的整数（动态取值应为 $.snmpPort），留空则默认 161")
    sample_seconds = _int_param(sample_interval, "sampleInterval", 10, 0, 300,
                                u"把任务参数 sampleInterval 改成 0~300 的整数秒；0 表示不做二次采样、不输出速率类指标")
    return ip_addr, port_num, float(sample_seconds)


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

def run_collection(client, log, state, sample_seconds):
    """前置检查 → 品牌判定 → 采集，返回指标行列表。SNMP 不可达时只输出 snmp_available=0。"""
    raw, rc, err = client.get_detail(OID_SYSDESCR)
    if not precheck_ok(raw, rc):
        state.update({"snmp_ok": False, "pre_rc": rc, "pre_err": err, "brand": None})
        symptom, cause, fix = snmp_failure_diagnosis(raw, rc, err)
        log.problem("SNMP_UNREACHABLE", symptom, cause, fix)
        return [{"dims": {D_IP: state["ip"]}, "vals": {K_SNMP_AVAILABLE: 0.0}}]
    state["snmp_ok"] = True
    _value, sysdescr = _parse_value(raw)
    sysobjid_raw, _rc, _err = client.get_detail(OID_SYSOBJID)
    _value, sysobjid = _parse_value(sysobjid_raw)
    sysobjid_text = safe_text(sysobjid).strip()
    brand_name, basis, hint = resolve_brand(brand, sysdescr, sysobjid_text)
    state["brand"], state["brand_basis"] = brand_name, basis
    log.event("DEBUG", "brand",
              note=u"品牌分支 %s（%s）；sysDescr：%s" % (BRAND_LABEL.get(brand_name, brand_name), basis, ascii_line(sysdescr)[:200]),
              brand=brand_name, basis=basis, brand_param=safe_text(brand).strip(), sysObjectID=sysobjid_text)
    if hint:
        log.problem("BRAND_MISMATCH", hint,
                    u"CMDB 里该设备的品牌属性与实际设备不一致",
                    u"把 CMDB 里该设备的品牌改成与设备一致的取值；或把任务参数 brand 留空，让脚本按 sysDescr 自动判断",
                    level="WARN")
    log.event("DEBUG", "collect.start", note=u"开始采集：设备 %s（品牌 %s）" % (state["ip"], BRAND_LABEL.get(brand_name, brand_name)))
    records = collect_all(client, log, state, sample_seconds)
    # SNMP 统计：批量遍历用上了没有、发了多少请求、按耗时估算有多少次超时重传；等待明显时登记一条诊断（排在最前面）
    stats = client.stats()
    state["snmp_stats"] = stats
    report_snmp(log, stats)
    # 应输出的指标没有全部输出：登记成一条诊断（DEBUG 的 [DIAGNOSIS] 逐项说明原因），不能只写在 [SUMMARY] 里、上面却写「未发现问题」
    expected = expected_metrics(brand_name)
    emitted = set(key for row in records for key in row["vals"])
    missing = missing_metrics(expected, emitted)
    state["missing"] = missing
    if missing:
        groups = {}
        for key in missing:
            groups.setdefault(_missing_reason(key, state), []).append(key)
        log.problem("METRICS_MISSING",
                    u"应输出 %d 项指标，有 %d 项没有输出：%s" % (len(expected), len(missing), u"、".join(missing)),
                    u"；".join(u"%s（%s）" % (reason, u"、".join(names)) for reason, names in sorted(groups.items())),
                    u"逐项判断：设备没有这个部件、没启用对应功能、或不支持这个标准 OID 时属预期，不需要处理；"
                    u"接口指标缺失时先确认对应端口是否 link up（双工、光功率只对 link up 的端口输出）；"
                    u"光功率表有读数却对不到接口，或同一型号的设备用别的方式能取到时，把 logLevel 设为 DEBUG 重新采集，"
                    u"把 [DIAGNOSIS]、[SUMMARY] 和对应 [OUTPUT] 段发给开发人员",
                    level="WARN")
    for row in records:
        if K_UPTIME in row["vals"]:
            state["uptime"] = row["vals"][K_UPTIME]
        if K_STP in row["vals"]:
            state["stp"] = row["vals"][K_STP]
    if client.failures:
        log.problem("SNMP_COMMAND_FAILED", u"有 %d 条 SNMP 命令返回非 0 且没有数据" % len(client.failures),
                    u"设备不支持这些 OID（如没有光模块表的型号），或这些表被设备的 SNMP 视图限制",
                    u"把任务参数 logLevel 设为 DEBUG，在 [OUTPUT] 里查看返回非 0 的命令与 stderr；对应指标为空属预期时不需处理",
                    level="WARN")
    return records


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
        ip_addr, port_num, sample_seconds = build_config()
        log.event("DEBUG", "config",
                  note=u"参数：ip=%s，端口=%s，SNMP 版本=%s，品牌参数=%s，二次采样间隔=%g 秒，日志级别=%s" % (
                      ip_addr, port_num, safe_text(version).strip() or u"2c", safe_text(brand).strip() or u"（空）",
                      sample_seconds, safe_text(log_level).upper() or u"ERROR"),
                  ip=ip_addr, port=port_num, version=safe_text(version).strip() or u"2c", brand=safe_text(brand).strip(),
                  sampleInterval=sample_seconds,
                  community=(u"已配置（%d 个字符，不显示）" % len(safe_text(community))) if safe_text(community).strip() else u"未配置（按 public 尝试）",
                  auth_key=(u"已配置（%d 个字符，不显示）" % len(safe_text(auth_key))) if safe_text(auth_key).strip() else u"未配置",
                  priv_key=(u"已配置（%d 个字符，不显示）" % len(safe_text(priv_key))) if safe_text(priv_key).strip() else u"未配置")
        client = SnmpClient(
            ip=ip_addr, port=port_num, version=version, community=community,
            username=safe_text(username).strip() if not is_blank_param(username) else None,
            auth_key=safe_text(auth_key).strip() if not is_blank_param(auth_key) else None,
            auth_protocol=safe_text(auth_protocol).strip() if not is_blank_param(auth_protocol) else None,
            priv_key=safe_text(priv_key).strip() if not is_blank_param(priv_key) else None,
            priv_protocol=safe_text(priv_protocol).strip() if not is_blank_param(priv_protocol) else None,
            context_name=context_name,
            security_level=security_level,
            debug=log,
        )
        state = {"ip": ip_addr, "sample_seconds": sample_seconds, "elapsed": None, "uptime": None, "stp": None,
                 "entity_rows": 0, "interface_total": 0, "interface_rows": 0, "rate_rows": 0}
        records = run_collection(client, log, state, sample_seconds)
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
