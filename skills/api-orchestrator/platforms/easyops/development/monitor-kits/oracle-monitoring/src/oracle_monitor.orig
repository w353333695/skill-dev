#!/usr/local/easyops/python/bin/python
# -*- coding: utf-8 -*-
"""
Oracle 数据库监控采集脚本（simple-script / metric_sampler）

通过 sqlplus 连接 Oracle（本机或远端），按 CMDB 实例 processList 展开的每个进程组采集：
  1. 从进程 dict 得到监听名/实例名（cmdline）、sqlplus 执行用户（user）、端口（ports）；
  2. 监听器：TCP 端口探测、本机进程数、lsnrctl status（注册服务/实例）；
  3. 数据库：sqlplus 认证预检通过后，一次会话跑完全部 SQL，解析为实例/会话/系统指标/
     PGA/SGA/快速恢复区/数据库/PDB/归档/表空间/ASM/监控账号指标；
  4. 日志关键字：本机可读时扫描 CRS/数据库 alert 日志与 RMAN 日志的近 N 分钟命中数。

stdout 协议：正常只输出纯 JSON 数组 [{dims, vals}]；顶层致命异常输出 COLLECT_ERROR: +
traceback 并 exit 0；logLevel=DEBUG 时把逐步骤诊断（命令、stdin、返回码、耗时、原始输出、
解析依据）与 [DIAGNOSIS] 症状/原因/处理建议按 COLLECT_ERROR: 协议输出到 stdout，
指标 JSON 保留在 METRICS: 之后。任何级别都不输出密码；不写文件日志、不写 stderr。

参数经环境变量 EASYOPS_COLLECTOR_<name> 注入（平台按 paramDefine 注入）。Python 2.7/3 兼容。
"""
import argparse
import calendar
import glob
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
import zlib

VERSION = "0.1.6"
PY2 = sys.version_info[0] == 2
if PY2:
    text_type = unicode  # noqa: F821
    NUM_TYPES = (int, float, long)  # noqa: F821
    import pwd
    import tempfile
else:
    text_type = str
    NUM_TYPES = (int, float)
    try:
        import pwd
    except ImportError:
        pwd = None
    import tempfile

LOG_LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40}
US = "\x1f"            # 字段分隔符（unit separator），SQL 中用 CHR(31) 输出
DEFAULT_PORT = 1521
DEFAULT_NLS = "AMERICAN_AMERICA.AL32UTF8"

# 本脚本可输出的全部原始指标（与构建脚本 METRICS 一致；缺失项在 DEBUG 摘要中列出原因）
EXPECTED_METRICS = (
    "oracle_collect_success", "oracle_ping", "oracle_port_status", "oracle_process_port_total",
    "oracle_process_port_reachable", "oracle_last_error_code", "oracle_db_instance_count",
    "oracle_metric_error_count",
    "oracle_listener_process_count", "oracle_listener_status", "oracle_listener_uptime_seconds",
    "oracle_listener_service_count", "oracle_listener_instance_total", "oracle_listener_instance_ready",
    "oracle_listener_instance_not_ready", "oracle_listener_instance_status",
    "oracle_instance_status", "oracle_archiver_state", "oracle_instance_role", "oracle_uptime",
    "oracle_process_count", "oracle_datafiles_count", "oracle_redo_logs_available",
    "oracle_instance_name_sig", "oracle_instance_host_sig", "oracle_version_sig",
    "oracle_session_limit", "oracle_processes_limit", "oracle_db_files_limit",
    "oracle_sessions_usage_pct", "oracle_processes_usage_pct", "oracle_datafiles_usage_pct",
    "oracle_pga_usage_pct",
    "oracle_session_active_user", "oracle_session_inactive_user", "oracle_session_active_background",
    "oracle_session_count", "oracle_session_lock_rate", "oracle_session_concurrency_rate",
    "oracle_session_long_time_locked", "oracle_blocked_session_count",
    "oracle_node_session_active", "oracle_node_session_inactive",
    "oracle_active_parallel_sessions", "oracle_active_serial_sessions", "oracle_active_sessions",
    "oracle_buffer_cache_hit_ratio", "oracle_cursor_cache_hit_ratio", "oracle_database_cpu_time_ratio",
    "oracle_database_wait_time_ratio", "oracle_disk_sorts", "oracle_enqueue_timeouts_rate",
    "oracle_gc_cr_block_received_rate", "oracle_cache_blocks_corrupt", "oracle_cache_blocks_lost",
    "oracle_library_cache_hit_ratio", "oracle_logons_rate", "oracle_long_table_scans_rate",
    "oracle_memory_sorts_ratio", "oracle_physical_read_bytes_rate", "oracle_physical_reads_rate",
    "oracle_physical_write_bytes_rate", "oracle_physical_writes_rate", "oracle_rows_per_sort",
    "oracle_service_response_time", "oracle_shared_pool_free", "oracle_temp_space_used",
    "oracle_sorts_per_user_call", "oracle_user_rollbacks_rate",
    "oracle_total_pga_allocated", "oracle_total_pga_used", "oracle_total_pga_freeable",
    "oracle_pga_target", "oracle_pga_global_bound",
    "oracle_sga_buffer_cache", "oracle_sga_fixed", "oracle_sga_java_pool", "oracle_sga_large_pool",
    "oracle_sga_log_buffer", "oracle_sga_shared_pool",
    "oracle_fra_space_limit", "oracle_fra_space_used", "oracle_fra_space_reclaimable",
    "oracle_fra_number_of_files", "oracle_fra_usable_pct", "oracle_fra_restore_point",
    "oracle_db_open_mode", "oracle_db_role", "oracle_db_force_logging", "oracle_db_log_mode",
    "oracle_force_logging_off_in_archivelog",
    "oracle_pdb_open_mode",
    "oracle_archivelog_log_status", "oracle_archivelog_log_sequence", "oracle_archivelog_error_flag",
    "oracle_tbs_alloc_bytes", "oracle_tbs_max_bytes", "oracle_tbs_free_bytes", "oracle_tbs_used_bytes",
    "oracle_tbs_used_file_pct", "oracle_tbs_used_pct", "oracle_tbs_status",
    "oracle_tbs_allow_free_bytes", "oracle_tbs_extent_alarm_level", "oracle_tbs_file_count",
    "oracle_asm_total_size", "oracle_asm_free_size", "oracle_asm_used_pct", "oracle_asm_offline_disk_count",
    "oracle_user_expire_password",
    "oracle_log_crs_1607", "oracle_log_crs_1608", "oracle_log_crs_1612", "oracle_log_crs_2412",
    "oracle_log_crs_5011", "oracle_log_crs_5504", "oracle_log_crs_7503", "oracle_log_ora_27072",
    "oracle_log_rman_03002", "oracle_log_rman_03009",
)

# (关键字, 指标key, 日志类别)  —— Zabbix TEMP_PBC_DB_ORACLE_LOG 的 10 个 logrt 监控项
LOG_CODES = (
    ("CRS-1607", "oracle_log_crs_1607", "crs"),
    ("CRS-1608", "oracle_log_crs_1608", "crs"),
    ("CRS-1612", "oracle_log_crs_1612", "crs"),
    ("CRS-2412", "oracle_log_crs_2412", "crs"),
    ("CRS-5011", "oracle_log_crs_5011", "crs"),
    ("CRS-5504", "oracle_log_crs_5504", "crs"),
    ("CRS-7503", "oracle_log_crs_7503", "crs"),
    ("ORA-27072", "oracle_log_ora_27072", "db"),
    ("RMAN-03002", "oracle_log_rman_03002", "rman"),
    ("RMAN-03009", "oracle_log_rman_03009", "rman"),
)

# V$SYSMETRIC 指标名 -> 套件指标（与 Zabbix 官方模板的同名监控项一一对应）
SYS_METRIC_MAP = {
    "active parallel sessions": "oracle_active_parallel_sessions",
    "active serial sessions": "oracle_active_serial_sessions",
    "average active sessions": "oracle_active_sessions",
    "buffer cache hit ratio": "oracle_buffer_cache_hit_ratio",
    "cursor cache hit ratio": "oracle_cursor_cache_hit_ratio",
    "database cpu time ratio": "oracle_database_cpu_time_ratio",
    "database wait time ratio": "oracle_database_wait_time_ratio",
    "disk sort per sec": "oracle_disk_sorts",
    "enqueue timeouts per sec": "oracle_enqueue_timeouts_rate",
    "gc cr block received per second": "oracle_gc_cr_block_received_rate",
    "global cache blocks corrupted": "oracle_cache_blocks_corrupt",
    "global cache blocks lost": "oracle_cache_blocks_lost",
    "library cache hit ratio": "oracle_library_cache_hit_ratio",
    "logons per sec": "oracle_logons_rate",
    "long table scans per sec": "oracle_long_table_scans_rate",
    "memory sorts ratio": "oracle_memory_sorts_ratio",
    "physical read bytes per sec": "oracle_physical_read_bytes_rate",
    "physical reads per sec": "oracle_physical_reads_rate",
    "physical write bytes per sec": "oracle_physical_write_bytes_rate",
    "physical writes per sec": "oracle_physical_writes_rate",
    "rows per sort": "oracle_rows_per_sort",
    "sql service response time": "oracle_service_response_time",
    "shared pool free %": "oracle_shared_pool_free",
    "temp space used": "oracle_temp_space_used",
    "total sorts per user call": "oracle_sorts_per_user_call",
    "user rollbacks per sec": "oracle_user_rollbacks_rate",
}

# 每个 SQL 段依赖的视图：段查询失败时在诊断里直接给出授权语句
SECTION_VIEWS = {
    "instance": "v$instance", "sysmetric": "v$sysmetric", "sysparam": "v$system_parameter",
    "sessions": "v$session", "nodesessions": "gv$session", "concurrency": "v$active_session_history, v$osstat",
    "pga": "v$pgastat", "sga": "v$sgastat", "fra": "v$recovery_file_dest", "restorepoint": "v$restore_point",
    "proccount": "v$process", "datafilecount": "v$datafile", "redo": "v$log", "database": "v$database",
    "pdb": "v$pdbs", "archive": "v$archive_dest",
    "tablespace": "dba_data_files, dba_tablespaces, dba_free_space",
    "temptbs": "dba_temp_files, dba_tablespaces, v$temp_space_header",
    "temptbs_alt": "dba_temp_files, dba_tablespaces, gv$sort_segment, v$parameter",
    "asm": "v$asm_diskgroup", "userexpire": "dba_users",
}
# 表空间指标的数据来源（永久 + 临时表空间的两条等价查询，同名只算一次）
TABLESPACE_SECTIONS = ("tablespace", "temptbs", "temptbs_alt")
TEMP_TABLESPACE_SECTIONS = ("temptbs", "temptbs_alt")


class ConfigError(ValueError):
    """参数非法：message 说明问题，fix 给出修改方案（进入 [DIAGNOSIS]）。"""

    def __init__(self, message, fix=""):
        ValueError.__init__(self, message)
        self.fix = fix


# ---------------------------------------------------------------------------
# 文本与输出（py2 str=bytes、unicode 分离；py3 统一）
# ---------------------------------------------------------------------------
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


def ascii_line(text):
    """压成 ASCII 安全的单行文本（py2 用 unicode_escape 兜底，中文保留为 \\uXXXX）。"""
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


def get_param(name, default=""):
    """读注入参数：缺键/None/空串/null 字面量都落默认值（平台公约 get(key) or default）。
    返回统一为文本：py2 的环境变量是字节串，带中文的值参与字符串拼接会抛 UnicodeDecodeError。"""
    value = safe_text(os.environ.get("EASYOPS_COLLECTOR_" + name))
    if value is None or value.strip() == "":
        value = safe_text(default)
        return value if value is not None else ""
    value = value.strip()
    if value.lower() in ("null", "none", "undefined", "<nil>"):
        return default
    return value


def _jsonable(value):
    """转为可直接 json.dumps 的值：文本统一为 unicode（py2 的字节串先解码），不预先转义。
    py2 下若先做 unicode_escape 再交给 JSON，反斜杠会被二次转义成字面量 \\uXXXX。"""
    if isinstance(value, bytes):
        return safe_text(value)
    if value is None or isinstance(value, (bool, NUM_TYPES, text_type)):
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return dict((safe_text(key), _jsonable(item)) for key, item in value.items())
    return safe_text(value)


class DebugLog(object):
    """诊断日志：内存缓冲，采集结束后由 main() 统一输出到 stdout（不写文件、不写 stderr）。
    仅 logLevel=DEBUG 时输出；其他级别成功路径 stdout 保持纯 JSON。
    条目：event（单行 [DEBUG] JSON）、block（[OUTPUT] 原文块，行首加 "| "）、
    problem（[DIAGNOSIS] 症状/原因/处理建议）。"""

    def __init__(self, level_name="ERROR"):
        self.level = LOG_LEVELS.get((level_name or "ERROR").upper(), 40)
        self.enabled = self.level <= LOG_LEVELS["DEBUG"]
        self.entries = []
        self.problems = []

    def event(self, level, stage, note=None, **fields):
        """note 为面向人的叙事行（UTF-8 明文中文），输出成 [TRACE]；fields 输出成 [DEBUG] JSON 行。"""
        if not self.enabled or LOG_LEVELS.get(level, 40) < self.level:
            return
        if note:
            self.entries.append(("trace", time.strftime("%H:%M:%S"), stage, safe_text(note)))
        entry = {"ts": time.strftime("%H:%M:%S"), "level": level, "stage": stage}
        for key in fields:
            entry[key] = _jsonable(fields[key])
        self.entries.append(("event", entry))

    def block(self, name, text):
        if not self.enabled:
            return
        self.entries.append(("block", name, safe_text(text)))

    def traceback_event(self, level, stage, marker):
        """异常日志：函数标记 + format_exc()（只打 str(e) 无法定位到行）。"""
        self.event(level, stage, error=marker, traceback=ascii_line(traceback.format_exc()))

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
        ordered = sorted(self.problems, key=lambda item: -{"ERROR": 3, "WARN": 2, "INFO": 1}.get(item["level"], 0))
        for index, item in enumerate(ordered, 1):
            lines.append(u"[DIAGNOSIS] %d. [%s] %s%s" % (
                index, item["level"], item["code"], u"（本轮出现 %d 次）" % item["repeat"] if item.get("repeat", 1) > 1 else ""))
            lines.append(u"[DIAGNOSIS]    症状: %s" % item["symptom"])
            lines.append(u"[DIAGNOSIS]    原因: %s" % item["cause"])
            lines.append(u"[DIAGNOSIS]    处理: %s" % item["fix"])
        return lines


# ---------------------------------------------------------------------------
# 参数
# ---------------------------------------------------------------------------
def _flag_param(name, default):
    raw = safe_text(get_param(name, default) or "").strip().lower()
    if raw in ("1", "true", "yes", "on", u"是"):
        return True
    if raw in ("0", "false", "no", "off", "", u"否"):
        return False
    raise ConfigError(u"%s 只支持 true/false：%r" % (name, raw), u"把任务参数 %s 改为 true 或 false" % name)


def _int_param(name, default, low, high, fix):
    raw = get_param(name, default)
    try:
        value = int(str(raw).strip())
    except (ValueError, TypeError):
        raise ConfigError(u"%s 必须是整数，当前值 %r" % (name, raw), fix)
    if value < low or value > high:
        raise ConfigError(u"%s 超出范围 %s-%s，当前值 %s" % (name, low, high, value), fix)
    return value


def _regex_param(name, default, fix):
    pattern = get_param(name, default)
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ConfigError(u"%s 不是合法正则：%s（%s）" % (name, pattern, exc), fix)
    return pattern


def _exclude_regex_param(name, default, fix):
    """排除类正则：参数未注入时取默认值；注入为空表示使用者主动清空（不排除任何对象）。"""
    raw = os.environ.get("EASYOPS_COLLECTOR_" + name)
    if raw is None:
        raw = default
    pattern = safe_text(raw).strip()
    if pattern.lower() in ("null", "none", "undefined"):
        pattern = ""
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ConfigError(u"%s 不是合法正则：%s（%s）" % (name, pattern, exc), fix)
    return pattern


def config(log):
    """读取并校验注入参数。必填项缺失快速失败；密码只进入 cfg，不进任何日志。"""
    lock_default = u"把任务参数 lockMaxTime 改为 1-86400 的整数（Zabbix 默认 600）"
    # hostIp = sqlplus 的连接地址（任务里可见可改：监听在 VIP / SCAN IP 上时不等于主机 IP）
    # instanceIp = CMDB 实例的主机 IP，只用来判断执行节点是不是数据库主机；未注入时退回连接地址
    host_ip = get_param("hostIp")
    instance_ip = get_param("instanceIp") or host_ip
    cfg = {
        "instanceId": get_param("instanceId"),
        "hostIp": host_ip,
        "instanceIp": instance_ip,
        "processList": get_param("processList"),
        "installPath": get_param("installPath"),
        "sid": get_param("sid"),
        "portsRaw": get_param("ports"),
        "username": get_param("username"),
        "password": get_param("password"),
        "serviceName": get_param("serviceName"),
        "instanceName": get_param("instanceName"),
        "portRaw": get_param("port"),
        "runUser": get_param("runUser"),
        "oracleHome": get_param("oracleHome"),
        "logPaths": get_param("logPaths"),
        "localMode": (get_param("localMode", "auto") or "auto").strip().lower(),
        "collectDatabase": _flag_param("collectDatabase", "true"),
        "lockMaxTime": _int_param("lockMaxTime", 600, 1, 86400, lock_default),
        "preflightTimeout": _int_param(
            "preflightTimeout", 5, 1, 30, u"把任务参数 preflightTimeout 改为 1-30 的整数（默认 5 秒）"),
        "commandTimeout": _int_param(
            "commandTimeout", 30, 5, 120, u"把任务参数 commandTimeout 改为 5-120 的整数（默认 30 秒）"),
        "authBackoffSeconds": _int_param("authBackoffSeconds", 600, 0, 86400, u"把任务参数 authBackoffSeconds 改为 0-86400 的整数（0 表示关闭退避）"),
        "dedupeWindowSeconds": _int_param("dedupeWindowSeconds", 10, 0, 60, u"把任务参数 dedupeWindowSeconds 改为 0-60 的整数（0 表示关闭同实例去重）"),
        "logWindowMinutes": _int_param("logWindowMinutes", 10, 1, 1440, u"把任务参数 logWindowMinutes 改为 1-1440 的整数（默认 10 分钟）"),
        "tablespaceFilter": _regex_param("tablespaceFilter", ".*", u"把任务参数 tablespaceFilter 改为合法正则（默认 .* 表示全部表空间）"),
        "tablespaceExclude": _exclude_regex_param("tablespaceExclude", "", u"清空或修正任务参数 tablespaceExclude 的正则"),
        "dbNameExclude": _exclude_regex_param("dbNameExclude", "PDB\\$SEED", u"清空或修正任务参数 dbNameExclude 的正则（默认排除 PDB$SEED）"),
        "logLevel": (get_param("logLevel", "ERROR") or "ERROR").strip().upper(),
    }
    if cfg["logLevel"] not in LOG_LEVELS:
        raise ConfigError(u"logLevel 只支持 DEBUG/INFO/WARN/ERROR，当前值 %r" % cfg["logLevel"],
                          u"把任务参数 logLevel 改为 DEBUG（逐步骤诊断）、INFO、WARN 或 ERROR（默认静默）")
    if cfg["localMode"] not in ("auto", "on", "off", "true", "false", "local", "remote"):
        raise ConfigError(u"localMode 只支持 auto/on/off，当前值 %r" % cfg["localMode"], u"把任务参数 localMode 改为 auto（默认）、on 或 off")
    if cfg["portRaw"]:
        cfg["port"] = _int_param("port", 1521, 1, 65535, u"把任务参数 port 改为 1-65535 的整数，或清空以使用进程端口")
    else:
        cfg["port"] = 0
    if cfg["instanceId"].startswith("$.") or cfg["hostIp"].startswith("$.") or cfg["instanceIp"].startswith("$."):
        raise ConfigError(u"instanceId/hostIp 仍为 $. 动态路径占位，未取到真实值",
                          u"确认监控任务关联的 ORACLE@ONEMODEL 实例已填写 ip，且任务参数 defaultValue 指向模型已有属性")
    if cfg["password"] and '"' in cfg["password"]:
        log.problem("PASSWORD_QUOTE", u"密码包含双引号，sqlplus CONNECT 可能解析失败",
                    u"Oracle CONNECT 的双引号口令不支持内嵌双引号", u"为监控账号更换不含双引号的密码", "WARN")
    return cfg


def public_config(cfg):
    """可写入日志的参数快照（密码只给长度）。"""
    shown = dict(cfg)
    shown["password"] = "<len=%d>" % len(cfg["password"])
    shown.pop("processList", None)
    shown["processList_len"] = len(cfg["processList"])
    return shown


# ---------------------------------------------------------------------------
# 数值与签名
# ---------------------------------------------------------------------------
def to_number(value):
    """SQL 数值字段转 float；空/非法返回 None（不伪造 0）。"""
    if value is None:
        return None
    text = safe_text(value).strip()
    if not text or text.upper() in ("NULL", "N/A", "-"):
        return None
    if "," in text and "." not in text:
        text = text.replace(",", "")
    try:
        number = float(text)
    except ValueError:
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def signature(text):
    """字符串的稳定数值签名（CRC32）：平台指标值须数值，字符项以签名承载变化。"""
    return float(zlib.crc32(safe_text(text or "").encode("utf-8")) & 0xFFFFFFFF)


def pct(part, total):
    if part is None or total is None or total == 0:
        return None
    return round(part * 100.0 / total, 2)


def codes(mapping, raw, default=0.0):
    """文本状态转数值编码（大小写、空白不敏感）。"""
    key = re.sub(r"\s+", " ", safe_text(raw or "").strip().upper())
    if key in mapping:
        return float(mapping[key])
    return float(default)


OPEN_MODE_MAP = {"MOUNTED": 1, "READ WRITE": 2, "READ ONLY": 3, "READ ONLY WITH APPLY": 4, "MIGRATE": 5}
ROLE_MAP = {"SNAPSHOT STANDBY": 1, "LOGICAL STANDBY": 2, "PHYSICAL STANDBY": 3, "PRIMARY": 4, "FAR SYNC": 5}
LOG_MODE_MAP = {"NOARCHIVELOG": 0, "ARCHIVELOG": 1, "MANUAL": 2}
INSTANCE_STATUS_MAP = {"STARTED": 1, "MOUNTED": 2, "OPEN": 3, "OPEN MIGRATE": 4}
ARCHIVER_MAP = {"STOPPED": 1, "STARTED": 2, "FAILED": 3}
INSTANCE_ROLE_MAP = {"PRIMARY_INSTANCE": 1, "SECONDARY_INSTANCE": 2}
ARCHIVE_STATUS_MAP = {"VALID": 3, "DEFERRED": 2, "ERROR": 1}
TBS_STATUS_MAP = {"1": 1.0, "2": 2.0, "3": 3.0}


# ---------------------------------------------------------------------------
# processList 解析：每个进程组拿到单 dict JSON
# ---------------------------------------------------------------------------
def normalize_ports(value):
    """进程/实例端口归一为去重的数字字符串列表（契约里是字符串数组）。"""
    if isinstance(value, (bytes, text_type)):
        text = safe_text(value).strip()
        if not text:
            return []
        try:
            value = json.loads(text)
        except ValueError:
            value = [part for part in re.split(r"[,;\s]+", text) if part]
    if value is None:
        return []
    if isinstance(value, dict):
        value = value.get("values") or []
    if not isinstance(value, (list, tuple)):
        value = [value]
    result = []
    for item in value:
        text = safe_text(item).strip()
        if text.isdigit() and text not in result:
            result.append(text)
    return result


def process_items(raw, log):
    """processList -> dict 列表。collector_service 按元素展开时为单 dict；兼容数组和原生对象。"""
    if raw is None or raw == "" or raw == []:
        log.event("DEBUG", "process.parse", raw_len=0, result="empty")
        return []
    parsed = raw
    if isinstance(raw, (bytes, text_type)):
        text = safe_text(raw).strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except ValueError:
            log.problem("PROCESSLIST_JSON", u"processList 不是合法 JSON，无法识别 Oracle 进程",
                        u"平台注入的 processList 内容无法解析（前 200 字符：%s）" % ascii_line(text[:200]),
                        u"确认套件参数 processList 的 defaultValue 为 $.processList；若手动调试请传单进程 dict 的 JSON")
            return []
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, (list, tuple)):
        log.problem("PROCESSLIST_TYPE", u"processList 类型不支持：%s" % type(parsed).__name__,
                    u"platform 注入了非 dict/数组的值", u"确认 processList 参数为 $.processList")
        return []
    items = []
    for entry in parsed:
        if isinstance(entry, dict):
            items.append(entry)
    log.event("DEBUG", "process.parse", process_list=parsed, items=len(items))
    return items


SCAN_NAME_RE = re.compile(r"LISTENER_SCAN\d*", re.I)
ASM_NAME_RE = re.compile(r"(ASMNET\d*LSNR|LSNR_ASM)", re.I)
ORA_PROC_RE = re.compile(r"^ora_[a-z0-9]+_(?P<sid>.+)$", re.I)
ORACLE_PROC_RE = re.compile(r"^oracle(?P<sid>[A-Za-z0-9_+$#][A-Za-z0-9_+$#-]*)$", re.I)


def base_from_path(path):
    """从 cwd/日志路径推导 ORACLE_BASE：取 /crsdata、/diag、/admin 之前的部分。"""
    path = safe_text(path or "")
    for marker in ("/crsdata", "/diag/", "/admin/"):
        index = path.find(marker)
        if index > 0:
            return path[:index]
    return ""


def classify(item, log):
    """进程 dict -> 目标：kind ∈ listener / listener_scan / listener_asm / instance / other。"""
    cmdline = safe_text(item.get("cmdline") or "")
    pname = safe_text(item.get("pname") or "")
    tokens = cmdline.split()
    exe_text = (tokens[0] if tokens else pname).replace("\\", "/")
    exe = os.path.basename(exe_text).lower()
    cwd = safe_text(item.get("cwd") or "")
    home = ""
    if tokens and os.path.isabs(exe_text) and os.path.basename(os.path.dirname(exe_text)) == "bin":
        home = os.path.dirname(os.path.dirname(exe_text))
    target = {
        "kind": "other", "name": "", "sid": "", "exe": exe, "cmdline": cmdline, "pname": pname,
        "user": safe_text(item.get("user") or "").strip(), "ports": normalize_ports(item.get("ports")),
        "cwd": cwd, "home": home, "base": base_from_path(cwd), "why": "",
    }
    if exe.startswith("tnslsnr"):
        name = "LISTENER"
        if len(tokens) > 1 and not tokens[1].startswith("-"):
            name = tokens[1].strip().strip("'\"")
        target["name"] = name
        if SCAN_NAME_RE.search(name):
            target["kind"] = "listener_scan"
            target["why"] = u"tnslsnr 且监听名匹配 LISTENER_SCAN*：SCAN 监听器"
        elif ASM_NAME_RE.search(name):
            target["kind"] = "listener_asm"
            target["why"] = u"tnslsnr 且监听名匹配 ASMNET*LSNR*：ASM 监听器"
        else:
            target["kind"] = "listener"
            target["why"] = u"tnslsnr 且监听名为普通本地监听器"
        return target
    hit = ORA_PROC_RE.match(exe)
    if hit is None and exe.startswith("oracle"):
        hit = ORACLE_PROC_RE.match(exe)
    if hit is not None:
        target["sid"] = hit.group("sid")
        target["name"] = target["sid"]
        target["kind"] = "instance"
        target["why"] = u"进程名 %s 解析出实例名(SID)=%s" % (exe, target["sid"])
        return target
    if exe == "oracle":
        target["kind"] = "instance"
        target["why"] = u"进程名为 oracle 但命令行未带实例名，实例名回退到 sid/instanceName 参数"
        return target
    target["why"] = u"进程名 %s 不是 Oracle 进程（tnslsnr / ora_*_<SID> / oracle<SID>）" % exe
    return target


# ---------------------------------------------------------------------------
# 本机信息 / 网络探测
# ---------------------------------------------------------------------------
def current_user():
    if pwd is not None:
        try:
            return pwd.getpwuid(os.geteuid()).pw_name
        except KeyError:
            pass
    return str(os.geteuid())


def user_exists(name):
    if not name or pwd is None:
        return False
    try:
        pwd.getpwuid(pwd.getpwnam(name).pw_uid)
        return True
    except KeyError:
        return False


def outgoing_ip(host):
    """UDP connect 只设置默认对端、不发报文；返回访问 host 时选用的本机地址。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(1)
        sock.connect((host, 9))
        return sock.getsockname()[0]
    except (socket.error, OSError, ValueError):
        return ""
    finally:
        sock.close()


def is_local_host(host, cfg, log):
    """执行节点是否就是数据库主机。决定能否读 /proc、跑 lsnrctl、扫日志。"""
    mode = cfg["localMode"]
    addresses = []
    route_ip = ""
    if mode in ("on", "true", "local"):
        local = True
        why = u"localMode=%s 强制本地" % mode
    elif mode in ("off", "false", "remote"):
        local = False
        why = u"localMode=%s 强制远程" % mode
    else:
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM):
                if info[4][0] not in addresses:
                    addresses.append(info[4][0])
        except (socket.error, OSError, UnicodeError):
            pass
        route_ip = outgoing_ip(host)
        hostname = ""
        try:
            hostname = socket.gethostname()
        except (socket.error, OSError):
            pass
        local = host in addresses or (route_ip != "" and route_ip == host) or host in ("127.0.0.1", "localhost") or host == hostname
        why = (u"host=%s 本机地址=%s 路由源地址=%s hostname=%s" % (host, addresses, route_ip or "-", hostname or "-"))
    log.event("DEBUG", "local.check", note=u"执行节点%s数据库主机（%s）" % (u"就是" if local else u"不是", why),
              host=host, mode=mode, local=local, reason=why)
    return local


def tcp_reachable(host, port, timeout, log, stage="tcp.probe"):
    """TCP 连接探测；返回 (可达, 说明)。"""
    started = time.time()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    ok = False
    detail = ""
    try:
        sock.connect((host, port))
        ok = True
        detail = "connected"
    except socket.timeout:
        detail = "timeout after %ss" % timeout
    except socket.error as exc:
        detail = "%s: %s" % (type(exc).__name__, exc)
    finally:
        sock.close()
    log.event("DEBUG", stage, note=u"TCP 探测 %s:%s → %s（%s，%.2f 秒）" % (
        host, port, u"可达" if ok else u"不可达", detail, time.time() - started),
        host=host, port=port, timeout=timeout, reachable=ok, detail=detail,
        elapsed=round(time.time() - started, 3))
    return ok, detail


# ---------------------------------------------------------------------------
# 命令执行（Linux：su - <user> -c；超时杀进程组）
# ---------------------------------------------------------------------------
def shell_quote(value):
    return "'" + safe_text(value).replace("'", "'\\''") + "'"


def run_command(args, input_text, timeout, log, name, env=None, merge_stderr=False):
    """执行命令并记录全过程（argv、stdin 字节数、返回码、耗时、原始 stdout/stderr）。
    返回 (returncode, stdout, stderr, expired)，merge_stderr=True 时 stderr 并入 stdout（stderr 返回空串）。
    py2 的 communicate 无 timeout，用 Timer 杀进程组。"""
    stdin_bytes = None
    if input_text is not None:
        stdin_bytes = safe_text(input_text).encode("utf-8")
    popen_env = None
    if env:
        popen_env = dict(os.environ)
        popen_env.update(env)
    argv = [safe_text(part) for part in args]
    log.event("DEBUG", "command.start", note=u"执行 %s：%s（超时 %s 秒，stdin %s 字节）" % (
        name, u" ".join(shell_quote(part) for part in argv), timeout,
        len(stdin_bytes) if stdin_bytes is not None else 0),
        name=name, argv=argv, timeout=timeout,
        stdin_bytes=len(stdin_bytes) if stdin_bytes is not None else 0,
        env_keys=sorted(env.keys()) if env else [], env_values=env or {})
    popen_kwargs = {}
    if hasattr(os, "setsid"):
        popen_kwargs["preexec_fn"] = os.setsid
    started = time.time()
    try:
        process = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
            env=popen_env, **popen_kwargs)
    except (OSError, ValueError) as exc:
        log.event("ERROR", "command.spawn_failed", name=name, argv=argv, error="%s: %s" % (type(exc).__name__, exc))
        return 127, "", "%s: %s" % (type(exc).__name__, exc), False
    expired = [False]

    def stop():
        if process.poll() is None:
            expired[0] = True
            try:
                if hasattr(os, "killpg"):
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except OSError:
                pass

    timer = threading.Timer(float(timeout), stop)
    timer.daemon = True
    timer.start()
    try:
        out, err = process.communicate(stdin_bytes)
    finally:
        timer.cancel()
        if process.poll() is None:
            stop()
            try:
                out, err = process.communicate()
            except (OSError, ValueError):
                out, err = b"", b""
    stdout_text = safe_text(out)
    stderr_text = safe_text(err) if err else u""
    rc = process.returncode
    log.block(name + ".stdout", stdout_text)
    if stderr_text.strip():
        log.block(name + ".stderr", stderr_text)
    log.event("DEBUG", "command.done", note=u"完成 %s：返回码 %s，耗时 %.2f 秒，stdout %d 行 / stderr %d 行%s" % (
        name, rc, time.time() - started, len(stdout_text.splitlines()), len(stderr_text.splitlines()),
        u"（已超时并被终止）" if expired[0] else u""),
        name=name, returncode=rc, expired=expired[0],
        elapsed=round(time.time() - started, 3), stdout_lines=len(stdout_text.splitlines()),
        stderr_lines=len(stderr_text.splitlines()))
    return rc, stdout_text, stderr_text, expired[0]


def su_denied(stderr_text, stdout_text, rc):
    if rc == 0 or stdout_text.strip():
        return False
    return re.search(r"(^|\n)\s*su:|authentication failure|permission denied|must be run from a terminal", stderr_text, re.I) is not None


def run_as_user(args, run_user, env_map, input_text, timeout, log, name, merge_stderr=False):
    """以 run_user 身份执行（su - <user> -c）；用户不存在、Agent 无权 su 时回退当前用户直接执行。
    返回 (returncode, stdout, stderr, expired, mode)，mode ∈ su/direct。
    merge_stderr=True 只合并内层命令的 stderr（su 自己的报错仍单独返回，用于识别 su 被拒）。"""
    argv = list(args)
    use_su = bool(run_user) and run_user != current_user() and re.match(r"^[A-Za-z_][A-Za-z0-9._-]{0,31}$", run_user) is not None
    if use_su and not user_exists(run_user):
        log.event("DEBUG", "su.skip", user=run_user, reason="user does not exist on execution host")
        log.problem("RUN_USER_MISSING", u"进程运行用户 %s 在执行节点不存在，sqlplus/lsnrctl 改用 Agent 当前用户执行" % run_user,
                    u"远端监控场景（执行节点不是数据库主机）或实例 processList.user 填写有误",
                    u"远端监控：在执行节点为 Agent 用户安装 Oracle 客户端并保证 sqlplus 可用（或填 oracleHome 参数）；"
                    u"本地监控：核对 CMDB 实例 processList 的 user 是否为数据库主机上的真实系统用户", "WARN")
        use_su = False
    if use_su:
        command = " ".join(shell_quote(part) for part in ["env"] + ["%s=%s" % (key, value) for key, value in sorted(env_map.items())] + argv)
        if merge_stderr:
            command += " 2>&1"
        rc, out, err, expired = run_command(["su", "-", run_user, "-c", command], input_text, timeout, log, name + ".su")
        if not su_denied(err, out, rc):
            return rc, out, err, expired, "su"
        log.problem("SU_DENIED", u"su - %s 失败：%s" % (run_user, ascii_line(err.strip()[:200])),
                    u"Agent 进程用户 %s 无权切换到 %s（非 root），或 PAM 策略拒绝" % (current_user(), run_user),
                    u"本地监控请让 Agent 以 root 运行；或改填 runUser 参数为 Agent 可切换的用户；远端监控请在 Agent 用户下安装 Oracle 客户端",
                    "WARN")
    rc, out, err, expired = run_command(argv, input_text, timeout, log, name, env=env_map, merge_stderr=merge_stderr)
    return rc, out, err, expired, "direct"


# ---------------------------------------------------------------------------
# Oracle 工具定位：sqlplus / lsnrctl
# ---------------------------------------------------------------------------
TOOL_GLOBS = (
    "/usr/lib/oracle/*/client64/bin/%s", "/usr/lib/oracle/*/client/bin/%s",
    "/opt/oracle/instantclient*/%s", "/opt/oracle/instantclient_*/*/%s", "/home/*/instantclient*/%s",
    "/u01/app/oracle/product/*/*/bin/%s", "/u01/app/*/*/bin/%s", "/app/oracle/product/*/*/bin/%s",
    "/app/*/bin/%s", "/oracle/product/*/*/bin/%s", "/opt/oracle/product/*/*/bin/%s",
    "/usr/local/bin/%s", "/usr/bin/%s",
)


def tool_homes(target, cfg):
    homes = []
    for home in (cfg["oracleHome"], target.get("home", ""), cfg["installPath"], os.environ.get("ORACLE_HOME", "")):
        home = safe_text(home or "").strip()
        if home and not home.startswith("$.") and home not in homes:
            homes.append(home)
    return homes


def find_tool(tool, homes, log):
    """按 显式ORACLE_HOME → 进程命令路径推导的HOME → installPath → 环境变量 → PATH → 常见目录 定位工具。"""
    candidates = []
    for home in homes:
        home = home.rstrip("/") or "/"
        if os.path.basename(home) == "bin":
            candidates.append(os.path.join(home, tool))
        else:
            candidates.append(os.path.join(home, "bin", tool))
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if folder:
            candidates.append(os.path.join(folder, tool))
    for pattern in TOOL_GLOBS:
        candidates.extend(sorted(glob.glob(pattern % tool)))
    report = []
    seen = set()
    selected = ""
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        usable = os.path.isfile(path) and os.access(path, os.X_OK)
        report.append([path, usable])
        if usable and not selected:
            selected = path
    log.event("DEBUG", "tool.find", note=u"定位 %s：%s" % (tool, selected or u"未找到（共检查 %d 个候选）" % len(report)),
              tool=tool, homes=homes, candidates=report, selected=selected or None)
    return selected


def locate_tool(tool, target, cfg, log, run_user):
    """本机找不到时，再问目标用户的登录 shell（command -v），取其 PATH 中的工具。"""
    path = find_tool(tool, tool_homes(target, cfg), log)
    if path:
        return path
    if run_user and run_user != current_user() and user_exists(run_user):
        rc, out, err, _expired = run_command(
            ["su", "-", run_user, "-c", "command -v %s" % tool], "", 15, log, tool + ".locate")
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        if rc == 0 and lines and os.path.isabs(lines[-1]) and os.path.basename(lines[-1]) == tool:
            log.event("DEBUG", "tool.locate_via_user", tool=tool, user=run_user, path=lines[-1])
            return lines[-1]
        log.event("DEBUG", "tool.locate_via_user_failed", tool=tool, user=run_user, returncode=rc,
                  stdout=ascii_line(out[:200]), stderr=ascii_line(err[:200]))
    return ""


def tool_env(path):
    """sqlplus/lsnrctl 运行所需环境：固定美式英语消息（解析稳定）+ UTF-8；由工具路径推导 ORACLE_HOME。"""
    env_map = {"NLS_LANG": DEFAULT_NLS}
    parent = os.path.dirname(path)
    if os.path.basename(parent) == "bin":
        env_map["ORACLE_HOME"] = os.path.dirname(parent)
    return env_map


def effective_user(target, cfg, log):
    """sqlplus 执行用户：参数 runUser 覆盖 > 进程运行用户。"""
    run_user = cfg["runUser"] or target.get("user", "")
    source = u"runUser 参数" if cfg["runUser"] else (u"进程 processList.user" if run_user else u"未指定（Agent 当前用户）")
    log.event("DEBUG", "target.run_user", note=u"sqlplus/lsnrctl 执行用户：%s（来源：%s；Agent 当前用户 %s）" % (
        run_user or u"Agent 当前用户", source, current_user()),
        run_user=run_user or None, source=source, agent_user=current_user())
    return run_user


# ---------------------------------------------------------------------------
# sqlplus：连接串、预检、主查询
# ---------------------------------------------------------------------------
_NAME_RE = re.compile(r"^[A-Za-z0-9_.$#-]+$")
_HOST_RE = re.compile(r"^[A-Za-z0-9._:%-]+$")


def connect_string(username, password, host, port, service, sid, log):
    """构造内联 TNS 描述符连接串（不依赖 tnsnames.ora）。返回 (连接串, 口令脱敏的连接串)；
    入参非法返回 (None, None) 并登记诊断。"""
    if not username or _NAME_RE.match(username) is None:
        log.problem("USERNAME_INVALID", u"监控账号为空或含非法字符：%r" % username,
                    u"任务参数 username 未填写或包含 Oracle 账号不允许的字符",
                    u"在采集任务里填写 username（建议专用只读监控账号，如 zabbix_mon / oraclemonitor）")
        return None, None
    if not host or _HOST_RE.match(host) is None:
        log.problem("HOST_INVALID", u"连接地址（监听IP）为空或含非法字符：%r" % host,
                    u"实例 ip 属性为空或不是合法主机名/IP，或手填的连接地址不合法",
                    u"在 CMDB 的 ORACLE@ONEMODEL 实例上填写 ip，或在采集任务的「数据库地址(监听IP)」参数手填监听地址（主机 IP、VIP 或 SCAN IP）")
        return None, None
    raw = safe_text(service).strip()
    if raw.startswith("(") or raw.startswith("//"):
        endpoint = raw
    elif raw:
        if _NAME_RE.match(raw) is None:
            log.problem("SERVICE_INVALID", u"服务名含非法字符：%r" % raw,
                        u"serviceName 参数不是合法的 Oracle 服务名",
                        u"修正任务参数 serviceName（例如 assp）；也可直接给完整连接描述符或 //host:port/service")
            return None, None
        endpoint = "(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=%s)(PORT=%d))(CONNECT_DATA=(SERVICE_NAME=%s)))" % (host, port, raw)
    else:
        if not sid or _NAME_RE.match(sid) is None:
            log.problem("SID_INVALID", u"实例名(SID)为空或含非法字符：%r" % sid,
                        u"无法确定连接目标：进程名解析不出实例名、监听器未发现已注册实例，也未配置 serviceName/instanceName",
                        u"在采集任务填写 serviceName（按服务名连接）或 instanceName（按 SID 连接）")
            return None, None
        endpoint = "(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=%s)(PORT=%d))(CONNECT_DATA=(SID=%s)))" % (host, port, sid)
    connect = '%s/"%s"@%s' % (username, safe_text(password).replace('"', '""'), endpoint)
    return connect, '%s/"<redacted>"@%s' % (username, endpoint)


SQLPLUS_SETUP = (
    "WHENEVER SQLERROR CONTINUE\n"
    "WHENEVER OSERROR CONTINUE\n"
    "SET DEFINE OFF\n"
    "SET ECHO OFF FEEDBACK OFF HEADING OFF PAGESIZE 0 LINESIZE 32767 TRIMSPOOL ON TRIMOUT ON TAB OFF VERIFY OFF RECSEP OFF NEWPAGE NONE\n"
)


def preflight_sql(connect):
    """认证预检：CONNECT + 一条只读查询（必须以分号结束，否则 SQL*Plus 不执行、输出里就没有 PF_OK）。
    CONNECT 失败时 sqlplus -L 只尝试一次；WHENEVER SQLERROR CONTINUE 让脚本继续到 EXIT。"""
    return (
        SQLPLUS_SETUP + "CONNECT " + connect + "\n"
        "SELECT 'PF_OK' || CHR(31) || NVL(SYS_CONTEXT('USERENV', 'DB_NAME'), '-') || CHR(31) || NVL(SYS_CONTEXT('USERENV', 'INSTANCE_NAME'), '-') || CHR(31) || NVL(SYS_CONTEXT('USERENV', 'SERVICE_NAME'), '-')\n"
        "FROM dual;\n"
        "EXIT\n"
    )


def sql_section(name, statement):
    """一段 SQL 在 sqlplus 脚本里的文本：PROMPT 标记夹一条语句，语句结束符在这里统一追加。

    SQL*Plus 只在语句以分号（或独占一行的斜杠）结束时才执行；没有结束符的语句留在缓冲区，
    遇到下一条命令（PROMPT / EXIT / 下一条 SELECT）就被丢弃而且不报错——登录成功也会一个字都不输出。
    0.1.4 及以前全脚本没有结束符，真库上一条查询都没有执行过（0.1.5 修正）。"""
    return "PROMPT @@BEGIN %s\n%s\nPROMPT @@END %s\n" % (
        name, statement.strip().rstrip(";").strip() + ";", name)


# 每段一条语句，按执行顺序排列。一段失败（多为 ORA-00942 没授权）只丢这一段，不影响其他段。
# asm 放最后：数据库实例连不上本机 ASM 时这条语句可能长时间等待，超时被终止时只丢它后面的段。
# temptbs / temptbs_alt 是临时表空间的两条等价查询，一条有数据即可（见 drop_shadowed_fallback_errors）。
SQL_SECTIONS = (
    ("instance",
     "SELECT NVL(i.instance_name, '-') || CHR(31) || NVL(i.host_name, '-') || CHR(31) || NVL(i.version, '-') || "
     "CHR(31) || ROUND((SYSDATE - i.startup_time) * 86400) || CHR(31) || NVL(i.status, '-') || CHR(31) || NVL(i.archiver, "
     "'-') || CHR(31) || NVL(i.instance_role, '-') || CHR(31) || NVL(i.thread#, 0) || CHR(31) || NVL(i.instance_number, "
     "0)\n"
     "FROM v$instance i"
    ),
    ("sysmetric",
     "SELECT metric_name || CHR(31) || ROUND(value, 3)\n"
     "FROM v$sysmetric\n"
     "WHERE group_id = 2"
    ),
    ("sysparam",
     "SELECT name || CHR(31) || value\n"
     "FROM v$system_parameter\n"
     "WHERE name IN ('sessions', 'processes', 'db_files')"
    ),
    ("sessions",
     "SELECT 'total' || CHR(31) || COUNT(*) FROM v$session\n"
     "UNION ALL\n"
     "SELECT 'active_user' || CHR(31) || COUNT(*) FROM v$session WHERE status = 'ACTIVE' AND type = 'USER'\n"
     "UNION ALL\n"
     "SELECT 'inactive_user' || CHR(31) || COUNT(*) FROM v$session WHERE status = 'INACTIVE' AND type = 'USER'\n"
     "UNION ALL\n"
     "SELECT 'active_background' || CHR(31) || COUNT(*) FROM v$session WHERE status = 'ACTIVE' AND type <> "
     "'USER'\n"
     "UNION ALL\n"
     "SELECT 'locked' || CHR(31) || COUNT(*) FROM v$session WHERE blocking_session IS NOT NULL\n"
     "UNION ALL\n"
     "SELECT 'long_locked' || CHR(31) || COUNT(*) FROM v$session s\n"
     "WHERE s.blocking_session IS NOT NULL AND s.blocking_session_status = 'VALID' AND s.seconds_in_wait > "
     "__LOCK__"
    ),
    ("nodesessions",
     "SELECT inst_id || CHR(31) || NVL(status, '-') || CHR(31) || COUNT(*)\n"
     "FROM gv$session\n"
     "GROUP BY inst_id, status"
    ),
    ("concurrency",
     "SELECT 'concurrency_rate' || CHR(31) || NVL(ROUND(SUM(duty_act.cnt * 100 / num_cores.val)), 0)\n"
     "FROM (SELECT DECODE(session_state, 'ON CPU', 'CPU', wait_class) wait_class, ROUND(COUNT(*) / (60 * 15), "
     "1) cnt\n"
     "FROM v$active_session_history\n"
     "WHERE sample_time >= SYSDATE - 15 / 1440\n"
     "AND DECODE(session_state, 'ON CPU', 'CPU', wait_class) IN ('Concurrency')\n"
     "GROUP BY DECODE(session_state, 'ON CPU', 'CPU', wait_class)) duty_act,\n"
     "(SELECT SUM(value) val FROM v$osstat WHERE stat_name = 'NUM_CPU_CORES') num_cores"
    ),
    ("pga",
     "SELECT name || CHR(31) || value\n"
     "FROM v$pgastat\n"
     "WHERE name IN ('total PGA allocated', 'total PGA inuse', 'total freeable PGA memory', 'aggregate PGA target parameter', "
     "'global memory bound')"
    ),
    ("sga",
     "SELECT 'java_pool' || CHR(31) || SUM(bytes) FROM v$sgastat WHERE pool = 'java pool'\n"
     "UNION ALL\n"
     "SELECT 'large_pool' || CHR(31) || SUM(bytes) FROM v$sgastat WHERE pool = 'large pool'\n"
     "UNION ALL\n"
     "SELECT 'shared_pool' || CHR(31) || SUM(bytes) FROM v$sgastat\n"
     "WHERE pool = 'shared pool' AND name NOT IN ('library cache', 'dictionary cache', 'free memory', "
     "'sql area')\n"
     "UNION ALL\n"
     "SELECT 'log_buffer' || CHR(31) || bytes FROM v$sgastat WHERE pool IS NULL AND name = 'log_buffer'\n"
     "UNION ALL\n"
     "SELECT 'fixed_sga' || CHR(31) || bytes FROM v$sgastat WHERE pool IS NULL AND name = 'fixed_sga'\n"
     "UNION ALL\n"
     "SELECT 'buffer_cache' || CHR(31) || SUM(bytes) FROM v$sgastat\n"
     "WHERE pool IS NULL AND name IN ('buffer_cache', 'db_block_buffers')"
    ),
    ("fra",
     "SELECT NVL(TO_CHAR(space_limit), '0') || CHR(31) || NVL(TO_CHAR(space_used), '0') || CHR(31) || NVL(TO_CHAR(space_reclaimable), "
     "'0') || CHR(31) || NVL(TO_CHAR(number_of_files), '0') || CHR(31) || NVL(TO_CHAR(DECODE(space_limit, 0, 0, "
     "100 - (100 * (space_used - space_reclaimable) / space_limit))), '0')\n"
     "FROM v$recovery_file_dest"
    ),
    ("restorepoint",
     "SELECT 'restore_point' || CHR(31) || COUNT(*) FROM v$restore_point"
    ),
    ("proccount",
     "SELECT 'process' || CHR(31) || COUNT(*) FROM v$process"
    ),
    ("datafilecount",
     "SELECT 'datafile' || CHR(31) || COUNT(*) FROM v$datafile"
    ),
    ("redo",
     "SELECT 'redo_available' || CHR(31) || COUNT(*) FROM v$log WHERE status IN ('INACTIVE', 'UNUSED')"
    ),
    ("database",
     "SELECT NVL(name, '-') || CHR(31) || NVL(open_mode, '-') || CHR(31) || NVL(database_role, '-') || CHR(31) "
     "|| NVL(force_logging, '-') || CHR(31) || NVL(log_mode, '-')\n"
     "FROM v$database"
    ),
    ("pdb",
     "SELECT NVL(name, '-') || CHR(31) || NVL(open_mode, '-') FROM v$pdbs"
    ),
    ("archive",
     "SELECT d.dest_name || CHR(31) || d.status || CHR(31) || NVL(TO_CHAR(d.log_sequence), '-') || CHR(31) || "
     "NVL(SUBSTR(d.error, 1, 200), '-')\n"
     "FROM v$archive_dest d, v$database db\n"
     "WHERE d.status != 'INACTIVE' AND db.log_mode = 'ARCHIVELOG'"
    ),
    ("tablespace",
     "SELECT NVL(t.tablespace_name, '-') || CHR(31) || NVL(TO_CHAR(t.file_bytes), '0') || CHR(31) || NVL(TO_CHAR(t.max_bytes), "
     "'0') || CHR(31) || NVL(TO_CHAR(t.free_bytes), '0') || CHR(31) || NVL(TO_CHAR(t.status), '0') || CHR(31) "
     "|| NVL(TO_CHAR(t.file_count), '0')\n"
     "FROM (SELECT df.tablespace_name AS tablespace_name, NVL(SUM(df.bytes), 0) AS file_bytes, NVL(SUM(df.max_bytes), "
     "0) AS max_bytes, NVL(SUM(f.free), 0) AS free_bytes, DECODE(df.status, 'ONLINE', 1, 'OFFLINE', 2, 'READ ONLY', "
     "3, 0) AS status, COUNT(df.file_id) AS file_count\n"
     "FROM (SELECT ddf.file_id, dt.status, ddf.tablespace_name, TRUNC(ddf.bytes) AS bytes, TRUNC(GREATEST(ddf.bytes, "
     "ddf.maxbytes)) AS max_bytes\n"
     "FROM dba_data_files ddf, dba_tablespaces dt\n"
     "WHERE ddf.tablespace_name = dt.tablespace_name) df,\n"
     "(SELECT TRUNC(SUM(bytes)) AS free, file_id FROM dba_free_space GROUP BY file_id) f\n"
     "WHERE df.file_id = f.file_id (+)\n"
     "GROUP BY df.tablespace_name, df.status) t"
    ),
    ("temptbs",
     "SELECT NVL(t.tablespace_name, '-') || CHR(31) || NVL(TO_CHAR(t.file_bytes), '0') || CHR(31) || NVL(TO_CHAR(t.max_bytes), "
     "'0') || CHR(31) || NVL(TO_CHAR(t.free_bytes), '0') || CHR(31) || NVL(TO_CHAR(t.status), '0') || CHR(31) "
     "|| NVL(TO_CHAR(t.file_count), '0')\n"
     "FROM (SELECT y.name AS tablespace_name, NVL(SUM(y.bytes), 0) AS file_bytes, NVL(SUM(y.max_bytes), 0) AS "
     "max_bytes, NVL(MAX(NVL(y.free_bytes, 0)), 0) AS free_bytes, DECODE(y.tbs_status, 'ONLINE', 1, 'OFFLINE', "
     "2, 'READ ONLY', 3, 0) AS status, COUNT(*) AS file_count\n"
     "FROM (SELECT dtf.tablespace_name AS name, dt.status AS tbs_status, dtf.bytes AS bytes,\n"
     "(SELECT SUM(h.free_bytes) FROM v$temp_space_header h WHERE h.tablespace_name = dtf.tablespace_name) AS "
     "free_bytes,\n"
     "CASE WHEN dtf.maxbytes = 0 THEN dtf.bytes ELSE dtf.maxbytes END AS max_bytes\n"
     "FROM sys.dba_temp_files dtf, sys.dba_tablespaces dt\n"
     "WHERE dtf.tablespace_name = dt.tablespace_name) y\n"
     "GROUP BY y.name, y.tbs_status) t"
    ),
    ("temptbs_alt",
     "SELECT NVL(t.tablespace_name, '-') || CHR(31) || NVL(TO_CHAR(t.file_bytes), '0') || CHR(31) || NVL(TO_CHAR(t.max_bytes), "
     "'0') || CHR(31) || NVL(TO_CHAR(t.free_bytes), '0') || CHR(31) || NVL(TO_CHAR(t.status), '0') || CHR(31) "
     "|| NVL(TO_CHAR(t.file_count), '0')\n"
     "FROM (SELECT y.name AS tablespace_name, NVL(SUM(y.bytes), 0) AS file_bytes, NVL(SUM(y.max_bytes), 0) AS "
     "max_bytes, NVL(MAX(NVL(y.free_bytes, 0)), 0) AS free_bytes, DECODE(y.tbs_status, 'ONLINE', 1, 'OFFLINE', "
     "2, 'READ ONLY', 3, 0) AS status, COUNT(*) AS file_count\n"
     "FROM (SELECT dtf.tablespace_name AS name, dt.status AS tbs_status, dtf.bytes AS bytes,\n"
     "(SELECT (f.total_blocks - s.tot_used_blocks) * vp.value\n"
     "FROM (SELECT tablespace_name, SUM(used_blocks) tot_used_blocks FROM gv$sort_segment WHERE tablespace_name "
     "!= 'DUMMY' GROUP BY tablespace_name) s,\n"
     "(SELECT tablespace_name, SUM(blocks) total_blocks FROM dba_temp_files WHERE tablespace_name != 'DUMMY' GROUP "
     "BY tablespace_name) f,\n"
     "(SELECT value FROM v$parameter WHERE name = 'db_block_size') vp\n"
     "WHERE f.tablespace_name = s.tablespace_name AND f.tablespace_name = dtf.tablespace_name) AS free_bytes,\n"
     "CASE WHEN dtf.maxbytes = 0 THEN dtf.bytes ELSE dtf.maxbytes END AS max_bytes\n"
     "FROM sys.dba_temp_files dtf, sys.dba_tablespaces dt\n"
     "WHERE dtf.tablespace_name = dt.tablespace_name) y\n"
     "GROUP BY y.name, y.tbs_status) t"
    ),
    ("userexpire",
     "SELECT 'expire_days' || CHR(31) || ROUND(DECODE(SIGN(NVL(u.expiry_date, SYSDATE + 999) - SYSDATE), -1, 0, "
     "NVL(u.expiry_date, SYSDATE + 999) - SYSDATE))\n"
     "FROM dba_users u\n"
     "WHERE u.username = SYS_CONTEXT('USERENV', 'SESSION_USER')"
    ),
    ("asm",
     "SELECT NVL(name, '-') || CHR(31) || NVL(TO_CHAR(ROUND(total_mb / NVL(DECODE(type, 'NORMAL', 2, 'HIGH', 3, "
     "'EXTERN', 1), 1) * 1024 * 1024)), '0') || CHR(31) || NVL(TO_CHAR(ROUND(usable_file_mb * 1024 * 1024)), '0') "
     "|| CHR(31) || NVL(TO_CHAR(ROUND(100 - (usable_file_mb / (total_mb / NVL(DECODE(type, 'NORMAL', 2, 'HIGH', "
     "3, 'EXTERN', 1), 1))) * 100, 2)), '0') || CHR(31) || NVL(TO_CHAR(offline_disks), '0')\n"
     "FROM v$asm_diskgroup"
    ),
)

SQL_MAIN = (
    SQLPLUS_SETUP +
    "CONNECT __CONNECT__\n"
    "ALTER SESSION SET NLS_NUMERIC_CHARACTERS = '.,';\n" +
    "".join([sql_section(name, statement) for name, statement in SQL_SECTIONS]) +
    "EXIT\n"
)

def sqlplus_run(real_script, safe_script, target, cfg, log, name, timeout):
    """跑一次 sqlplus 会话：sqlplus -S -L /nolog，CONNECT 与 SQL 全部经 stdin 传入（口令不进命令行）。
    real_script 为真实脚本，safe_script 为口令脱敏版本，仅用于日志。
    stderr 并入 stdout（2>&1）：SQL*Plus 的报错可能走 stderr，合并后报错紧跟在出错的语句后面，才能归到具体的段。
    返回 dict(rc, out, err, expired, mode, path)；找不到 sqlplus 返回 None。"""
    run_user = effective_user(target, cfg, log)
    path = locate_tool("sqlplus", target, cfg, log, run_user)
    if not path:
        log.problem("SQLPLUS_NOT_FOUND", u"执行节点找不到 sqlplus，无法连接数据库",
                    u"按 ORACLE_HOME/进程命令路径/installPath/PATH/常见客户端目录均未找到 sqlplus",
                    u"本地监控：确认数据库或 Grid Infrastructure 已安装（ORACLE_HOME/bin/sqlplus）；"
                    u"远端监控：在执行节点安装 Oracle 19c Instant Client 并保证 Agent 用户可执行 sqlplus，或填写 oracleHome 参数")
        return None
    log.block(name + ".stdin", safe_script)
    rc, out, err, expired, mode = run_as_user(
        [path, "-S", "-L", "/nolog"], run_user, tool_env(path), real_script, timeout, log, name, merge_stderr=True)
    return {"rc": rc, "out": out, "err": err or "", "expired": expired, "mode": mode, "path": path}


# ---------------------------------------------------------------------------
# 输出解析
# ---------------------------------------------------------------------------
_ERROR_LINE_RE = re.compile(r"\b(ORA-\d+|SP2-\d+|PLS-\d+|TNS-\d+|PL/SQL):?\s*(.*)")
# SQL*Plus 报错报告的固定成分：出错语句行的回显（另由 script_lines 识别）、其下的星号、"ERROR at line N:" 等
_ERROR_CONTEXT_RE = re.compile(r"^\s*(ERROR at line|ERROR:|\*|Warning:|no rows selected)", re.I)


def script_lines(script):
    """脚本里 SQL 语句的各行（去首尾空白和结束符）。SQL*Plus 报错时会把出错的语句行回显在错误码上方，
    用它把这些回显行和真正的报错区分开。"""
    result = set()
    for line in script.split("\n"):
        text = line.strip()
        if not text or text.startswith("PROMPT "):
            continue
        result.add(text.rstrip(";").rstrip())
    return result


def parse_sections(text, log, echo_lines=None):
    """按 @@BEGIN/@@END 标记切分 sqlplus 输出，返回 (sections, 段外错误码列表)。
    数据行必含 CHR(31)；段内不含分隔符的行里，带 ORA/TNS/SP2 错误码的记入该段 errors。
    SQL*Plus 的报错报告形如「出错的语句行 / 星号 / ERROR at line N: / ORA-…」，前三行不单独记；
    一个段既没有错误码行、又出现了别的文本时才记 unparsed。数据字段里出现的 ORA 文本（如归档目的地错误）
    属于数据，不当作执行错误。"""
    echo_lines = echo_lines or set()
    sections = {}
    current = None
    stray = []
    stray_codes = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith("@@BEGIN "):
            current = line[len("@@BEGIN "):].strip()
            sections[current] = {"lines": [], "errors": [], "unparsed": [], "closed": False}
            continue
        if line.startswith("@@END "):
            if current in sections:
                sections[current]["closed"] = True     # 没等到 @@END 的段 = sqlplus 被终止时正在执行的那一段
            current = None
            continue
        if not line.strip():
            continue
        if current is None:
            stray.append(line)
            for code in re.findall(r"\b(?:SP2|ORA|PLS|TNS)-\d+", line):
                if code not in stray_codes:
                    stray_codes.append(code)
            continue
        if US in line:
            sections[current]["lines"].append(line)
            continue
        if line.strip().rstrip(";").rstrip() in echo_lines:
            continue
        hit = _ERROR_LINE_RE.search(line)
        if hit is not None:
            sections[current]["errors"].append("%s: %s" % (hit.group(1), hit.group(2).strip()[:200]))
            continue
        if _ERROR_CONTEXT_RE.match(line) is None:
            sections[current]["unparsed"].append("unparsed: " + line.strip()[:200])
    for sec in sections.values():
        if not sec["errors"]:
            sec["errors"] = sec["unparsed"]
    if stray:
        log.event("DEBUG", "sqlparse.stray_lines", count=len(stray), lines=[ascii_line(item) for item in stray[:40]])
    report = dict((name, {"rows": len(sec["lines"]), "errors": len(sec["errors"])}) for name, sec in sections.items())
    error_sections = [name for name in sections if sections[name]["errors"]]
    log.event("DEBUG", "sqlparse.sections", note=u"SQL 段解析：共 %d 段，%d 段有数据，%d 段报错%s" % (
        len(sections), sum(1 for name in sections if sections[name]["lines"]), len(error_sections),
        (u"（" + u"、".join(error_sections) + u"）") if error_sections else u""), sections=report, stray_codes=stray_codes)
    for name in sections:
        if sections[name]["errors"]:
            log.event("WARN", "sqlparse.section_errors", section=name, errors=sections[name]["errors"])
    return sections, stray_codes


def drop_shadowed_fallback_errors(errors, secs, log):
    """临时表空间有两条等价查询（temptbs / temptbs_alt），只要一条有数据，另一条的报错就不进诊断。"""
    with_data = [name for name in TEMP_TABLESPACE_SECTIONS if secs.get(name, {}).get("lines")]
    if not with_data:
        return errors
    kept, dropped = [], []
    for section, message in errors:
        if section in TEMP_TABLESPACE_SECTIONS:
            dropped.append("%s: %s" % (section, message))
        else:
            kept.append((section, message))
    if dropped:
        log.event("DEBUG", "db.temp_fallback", note=u"临时表空间：%s 有数据，另一条查询的报错不计入诊断（%s）" % (
            u"、".join(with_data), u"；".join(dropped)), used=with_data, dropped=dropped)
    return kept


def fields(line):
    return [safe_text(part).strip() for part in line.split(US)]


def _first_line(secs, name):
    sec = secs.get(name)
    if not sec or not sec["lines"]:
        return None
    return fields(sec["lines"][0])


def _kv(secs, name):
    """首列=键、其余列=值的段 -> {键: [值...]}。"""
    result = {}
    sec = secs.get(name)
    if not sec:
        return result
    for line in sec["lines"]:
        parts = fields(line)
        if len(parts) >= 2 and parts[0] not in result:
            result[parts[0]] = parts[1:]
    return result


def _put(vals, key, number):
    if number is not None:
        vals[key] = number


def build_db_rows(base_dims, target, dbt, secs, cfg, log):
    """SQL 段 -> 数据库指标行。返回 (rows, 错误列表[(段, 消息)], 统计)。"""
    rows = []
    errors = []
    stats = {"tables": {}, "filtered": {}}
    instance = _first_line(secs, "instance")
    db_instance = ""
    vals = {}
    if instance is not None and len(instance) >= 8:
        db_instance = instance[0] if instance[0] not in ("", "-") else ""
        _put(vals, "oracle_uptime", to_number(instance[3]))
        _put(vals, "oracle_instance_status", codes(INSTANCE_STATUS_MAP, instance[4]))
        _put(vals, "oracle_archiver_state", codes(ARCHIVER_MAP, instance[5]))
        _put(vals, "oracle_instance_role", codes(INSTANCE_ROLE_MAP, instance[6]))
        _put(vals, "oracle_instance_name_sig", signature(instance[0]))
        _put(vals, "oracle_instance_host_sig", signature(instance[1]))
        _put(vals, "oracle_version_sig", signature(instance[2]))
        if codes(INSTANCE_STATUS_MAP, instance[4]) == 0.0:
            log.event("WARN", "db.instance_status_unknown", raw=instance[4])
    else:
        db_instance = dbt["sid"] or ""
        log.event("WARN", "db.instance_section_missing", reason=u"v$instance 段无数据")
    dims = dict(base_dims)
    dims["dbInstance"] = db_instance or dbt["sid"] or dbt["service"] or "-"
    stats["dbInstance"] = dims["dbInstance"]

    for key, value in _kv(secs, "sysmetric").items():
        name = re.sub(r"\s+", " ", key.lower())
        if name in SYS_METRIC_MAP and value:
            _put(vals, SYS_METRIC_MAP[name], to_number(value[0]))
    params = {}
    for key, value in _kv(secs, "sysparam").items():
        if value:
            number = to_number(value[0])
            params[key.lower()] = number
            if key.lower() == "sessions":
                _put(vals, "oracle_session_limit", number)
            elif key.lower() == "processes":
                _put(vals, "oracle_processes_limit", number)
            elif key.lower() == "db_files":
                _put(vals, "oracle_db_files_limit", number)
    sessions = _kv(secs, "sessions")
    total = locked = None
    for key, value in sessions.items():
        number = to_number(value[0]) if value else None
        if key == "total":
            total = number
            _put(vals, "oracle_session_count", number)
        elif key == "active_user":
            _put(vals, "oracle_session_active_user", number)
        elif key == "inactive_user":
            _put(vals, "oracle_session_inactive_user", number)
        elif key == "active_background":
            _put(vals, "oracle_session_active_background", number)
        elif key == "locked":
            locked = number
            _put(vals, "oracle_blocked_session_count", number)
        elif key == "long_locked":
            _put(vals, "oracle_session_long_time_locked", number)
    if total is not None and locked is not None:
        _put(vals, "oracle_session_lock_rate", pct(locked, total))
    concurrency = _kv(secs, "concurrency").get("concurrency_rate")
    if concurrency:
        _put(vals, "oracle_session_concurrency_rate", to_number(concurrency[0]))

    pga_map = {
        "total pga allocated": "oracle_total_pga_allocated", "total pga inuse": "oracle_total_pga_used",
        "total freeable pga memory": "oracle_total_pga_freeable",
        "aggregate pga target parameter": "oracle_pga_target", "global memory bound": "oracle_pga_global_bound",
    }
    for key, value in _kv(secs, "pga").items():
        if key.lower() in pga_map and value:
            _put(vals, pga_map[key.lower()], to_number(value[0]))
    sga_map = {
        "java_pool": "oracle_sga_java_pool", "large_pool": "oracle_sga_large_pool", "shared_pool": "oracle_sga_shared_pool",
        "log_buffer": "oracle_sga_log_buffer", "fixed_sga": "oracle_sga_fixed", "buffer_cache": "oracle_sga_buffer_cache",
    }
    for key, value in _kv(secs, "sga").items():
        if key in sga_map and value:
            _put(vals, sga_map[key], to_number(value[0]))

    fra = _first_line(secs, "fra")
    if fra is not None and len(fra) >= 5:
        _put(vals, "oracle_fra_space_limit", to_number(fra[0]))
        _put(vals, "oracle_fra_space_used", to_number(fra[1]))
        _put(vals, "oracle_fra_space_reclaimable", to_number(fra[2]))
        _put(vals, "oracle_fra_number_of_files", to_number(fra[3]))
        _put(vals, "oracle_fra_usable_pct", to_number(fra[4]))
    restore = _kv(secs, "restorepoint").get("restore_point")
    if restore:
        _put(vals, "oracle_fra_restore_point", to_number(restore[0]))
    process_count = to_number(_kv(secs, "proccount").get("process", [None])[0])
    datafile_count = to_number(_kv(secs, "datafilecount").get("datafile", [None])[0])
    redo_count = to_number(_kv(secs, "redo").get("redo_available", [None])[0])
    _put(vals, "oracle_process_count", process_count)
    _put(vals, "oracle_datafiles_count", datafile_count)
    _put(vals, "oracle_redo_logs_available", redo_count)
    expire = _kv(secs, "userexpire").get("expire_days")
    if expire:
        _put(vals, "oracle_user_expire_password", to_number(expire[0]))
    if total is not None and vals.get("oracle_session_limit"):
        _put(vals, "oracle_sessions_usage_pct", pct(total, vals["oracle_session_limit"]))
    if process_count is not None and vals.get("oracle_processes_limit"):
        _put(vals, "oracle_processes_usage_pct", pct(process_count, vals["oracle_processes_limit"]))
    if datafile_count is not None and vals.get("oracle_db_files_limit"):
        _put(vals, "oracle_datafiles_usage_pct", pct(datafile_count, vals["oracle_db_files_limit"]))
    if vals.get("oracle_total_pga_used") is not None and vals.get("oracle_pga_target"):
        _put(vals, "oracle_pga_usage_pct", pct(vals["oracle_total_pga_used"], vals["oracle_pga_target"]))

    node_rows = {}
    for line in secs.get("nodesessions", {"lines": []})["lines"]:
        parts = fields(line)
        if len(parts) < 3:
            continue
        number = to_number(parts[2])
        status = parts[1].upper()
        metric = "oracle_node_session_active" if status == "ACTIVE" else "oracle_node_session_inactive" if status == "INACTIVE" else ""
        if metric and number is not None:
            node = node_rows.setdefault(parts[0], {"dims": dict(dims, racNode=parts[0]), "vals": {}})
            node["vals"][metric] = number
    for node in sorted(node_rows):
        rows.append(node_rows[node])
        stats["tables"]["nodesessions"] = stats["tables"].get("nodesessions", 0) + 1

    for line in secs.get("database", {"lines": []})["lines"]:
        parts = fields(line)
        if len(parts) < 5:
            continue
        open_mode = codes(OPEN_MODE_MAP, parts[1])
        log_mode = codes(LOG_MODE_MAP, parts[4])
        force_logging = 1.0 if parts[3].upper() == "YES" else 0.0 if parts[3].upper() == "NO" else None
        db_vals = {"oracle_db_open_mode": open_mode, "oracle_db_role": codes(ROLE_MAP, parts[2]), "oracle_db_log_mode": log_mode}
        if force_logging is not None:
            db_vals["oracle_db_force_logging"] = force_logging
            db_vals["oracle_force_logging_off_in_archivelog"] = 1.0 if (force_logging == 0.0 and log_mode == 1.0) else 0.0
        rows.append({"dims": dict(dims, dbName=parts[0]), "vals": db_vals})
        stats["tables"]["database"] = stats["tables"].get("database", 0) + 1

    for line in secs.get("pdb", {"lines": []})["lines"]:
        parts = fields(line)
        if len(parts) < 2:
            continue
        if cfg["dbNameExclude"] and re.search(cfg["dbNameExclude"], parts[0]) is not None:
            stats["filtered"]["pdb"] = stats["filtered"].get("pdb", 0) + 1
            continue
        rows.append({"dims": dict(dims, pdbName=parts[0]), "vals": {"oracle_pdb_open_mode": codes(OPEN_MODE_MAP, parts[1])}})
        stats["tables"]["pdb"] = stats["tables"].get("pdb", 0) + 1

    for line in secs.get("archive", {"lines": []})["lines"]:
        parts = fields(line)
        if len(parts) < 4:
            continue
        archive_vals = {"oracle_archivelog_log_status": codes(ARCHIVE_STATUS_MAP, parts[1]),
                        "oracle_archivelog_error_flag": 0.0 if parts[3] in ("", "-") else 1.0}
        _put(archive_vals, "oracle_archivelog_log_sequence", to_number(parts[2]))
        rows.append({"dims": dict(dims, destName=parts[0]), "vals": archive_vals})
        stats["tables"]["archive"] = stats["tables"].get("archive", 0) + 1

    gib = 1024.0 * 1024 * 1024
    seen = set()
    for section in TABLESPACE_SECTIONS:
        for line in secs.get(section, {"lines": []})["lines"]:
            parts = fields(line)
            if len(parts) < 6:
                continue
            name = parts[0]
            if name in seen:
                continue    # 临时表空间的两条查询都成功时，同名的只算一次
            if cfg["tablespaceFilter"] and re.search(cfg["tablespaceFilter"], name) is None:
                stats["filtered"]["tablespace"] = stats["filtered"].get("tablespace", 0) + 1
                continue
            if cfg["tablespaceExclude"] and re.search(cfg["tablespaceExclude"], name) is not None:
                stats["filtered"]["tablespace"] = stats["filtered"].get("tablespace", 0) + 1
                continue
            alloc = to_number(parts[1])
            max_bytes = to_number(parts[2])
            free_bytes = to_number(parts[3])
            status = to_number(parts[4])
            tbs_vals = {}
            _put(tbs_vals, "oracle_tbs_alloc_bytes", alloc)
            _put(tbs_vals, "oracle_tbs_max_bytes", max_bytes)
            _put(tbs_vals, "oracle_tbs_free_bytes", free_bytes)
            _put(tbs_vals, "oracle_tbs_status", TBS_STATUS_MAP.get(parts[4]))
            _put(tbs_vals, "oracle_tbs_file_count", to_number(parts[5]))
            used = None
            if alloc is not None and free_bytes is not None:
                used = alloc - free_bytes
                _put(tbs_vals, "oracle_tbs_used_bytes", used)
                _put(tbs_vals, "oracle_tbs_used_file_pct", pct(used, alloc))
            used_pct = pct(alloc, max_bytes)
            _put(tbs_vals, "oracle_tbs_used_pct", used_pct)
            if used_pct is not None and max_bytes is not None and used is not None:
                allow_free = max_bytes - used
                _put(tbs_vals, "oracle_tbs_allow_free_bytes", allow_free)
                if used_pct >= 90 and allow_free <= 10 * gib:
                    level = 2.0
                elif used_pct > 90 and allow_free <= 30 * gib:
                    level = 1.0
                else:
                    level = 0.0
                _put(tbs_vals, "oracle_tbs_extent_alarm_level", level)
            seen.add(name)
            rows.append({"dims": dict(dims, tablespace=name), "vals": tbs_vals})
            stats["tables"]["tablespace"] = stats["tables"].get("tablespace", 0) + 1

    for line in secs.get("asm", {"lines": []})["lines"]:
        parts = fields(line)
        if len(parts) < 5:
            continue
        asm_vals = {}
        _put(asm_vals, "oracle_asm_total_size", to_number(parts[1]))
        _put(asm_vals, "oracle_asm_free_size", to_number(parts[2]))
        _put(asm_vals, "oracle_asm_used_pct", to_number(parts[3]))
        _put(asm_vals, "oracle_asm_offline_disk_count", to_number(parts[4]))
        rows.append({"dims": dict(dims, diskGroup=parts[0]), "vals": asm_vals})
        stats["tables"]["asm"] = stats["tables"].get("asm", 0) + 1

    for name in sorted(secs):
        for message in secs[name]["errors"]:
            errors.append((name, message))
    if vals:
        rows.insert(0, {"dims": dict(dims), "vals": vals})
    log.event("DEBUG", "db.rows", note=u"实例 %s：实例级指标 %d 个，资源行 %d 行（%s）" % (
        dims["dbInstance"], len(vals), len(rows) - (1 if vals else 0),
        u"，".join(u"%s %d" % (name, number) for name, number in sorted(stats["tables"].items())) or u"无资源明细"),
        dbInstance=dims["dbInstance"], instance_metrics=len(vals), rows=len(rows),
              tables=stats["tables"], filtered=stats["filtered"], section_errors=[list(item) for item in errors])
    return rows, errors, stats


# ---------------------------------------------------------------------------
# 进程与监听器（仅本地执行节点）
# ---------------------------------------------------------------------------
_PROC_CACHE = {}


def proc_scan(log):
    """遍历一次 /proc：按监听名统计 tnslsnr 进程数，收集 ora_pmon_<SID>。同一轮内复用。"""
    if "scan" in _PROC_CACHE:
        return _PROC_CACHE["scan"]
    listeners = {}
    pmon = []
    scanned = 0
    unreadable = 0
    try:
        names = os.listdir("/proc")
    except OSError as exc:
        log.event("WARN", "proc.listdir_failed", error=str(exc))
        _PROC_CACHE["scan"] = (listeners, pmon)
        return _PROC_CACHE["scan"]
    for name in names:
        if not name.isdigit():
            continue
        try:
            handle = open("/proc/" + name + "/cmdline", "rb")
            try:
                raw = handle.read()
            finally:
                handle.close()
        except (IOError, OSError):
            unreadable += 1
            continue
        argv = [safe_text(part) for part in raw.split(b"\x00") if part]
        if not argv:
            continue
        scanned += 1
        exe = os.path.basename(argv[0].replace("\\", "/")).lower()
        if exe.startswith("tnslsnr"):
            listener_name = argv[1] if len(argv) > 1 and not argv[1].startswith("-") else "LISTENER"
            listeners[listener_name] = listeners.get(listener_name, 0) + 1
        elif exe.startswith("ora_pmon_"):
            pmon.append(exe[len("ora_pmon_"):])
    log.event("DEBUG", "proc.scan", scanned=scanned, unreadable=unreadable, listeners=listeners, pmon=pmon)
    _PROC_CACHE["scan"] = (listeners, pmon)
    return _PROC_CACHE["scan"]


LSNR_SERVICE_RE = re.compile(r'^Service\s+"([^"]*)"\s+has\s+(\d+)\s+instance', re.M)
LSNR_INSTANCE_RE = re.compile(r'^\s*Instance\s+"([^"]*)"\s*,\s*status\s+([A-Za-z]+)', re.M)
LSNR_TCP_RE = re.compile(r"\(PROTOCOL=tcps?\)\(HOST=[^)]*\)\(PORT=(\d+)\)", re.I)
LSNR_ENDPOINT_RE = re.compile(r"\(ADDRESS=\(PROTOCOL=tcp\)\(HOST=([^)]*)\)\(PORT=(\d+)\)\)", re.I)
LSNR_LOG_RE = re.compile(r"Listener Log File\s+(\S+)")


def parse_lsnrctl(text):
    """解析 lsnrctl status：运行状态、运行时长、TCP 端点（HOST/PORT）、监听日志路径、已注册服务与实例。"""
    info = {"up": "STATUS of the LISTENER" in text, "uptime": None, "tcp_ports": [], "endpoints": [], "log_base": "",
            "instances": [], "errors": sorted(set(re.findall(r"\bTNS-\d+", text)))}
    hit = re.search(r"Uptime\s+(.+)", text)
    if hit is not None:
        seconds = 0.0
        for hit_pair in re.finditer(r"(\d+)\s*([A-Za-z]+)", hit.group(1)):
            unit = hit_pair.group(2).lower()
            if unit.startswith("day"):
                seconds += int(hit_pair.group(1)) * 86400
            elif unit.startswith("hr"):
                seconds += int(hit_pair.group(1)) * 3600
            elif unit.startswith("min"):
                seconds += int(hit_pair.group(1)) * 60
            elif unit.startswith("sec"):
                seconds += int(hit_pair.group(1))
        info["uptime"] = seconds
    info["tcp_ports"] = sorted(set(int(port) for port in re.findall(LSNR_TCP_RE, text)))
    # 只取普通 TCP 端点（tcps 走钱包证书，不用于 SQL*Net 连接）；HOST 可能为空，表示监听本机全部地址
    info["endpoints"] = [[host.strip().strip('"'), port] for host, port in re.findall(LSNR_ENDPOINT_RE, text)]
    hit = re.search(LSNR_LOG_RE, text)
    if hit is not None:
        info["log_base"] = base_from_path(hit.group(1))
    service = ""
    for line in text.splitlines():
        hit_service = re.search(r'^Service\s+"([^"]*)"\s+has\s+(\d+)\s+instance', line)
        if hit_service is not None:
            service = hit_service.group(1)
            continue
        hit_instance = re.search(r'^\s*Instance\s+"([^"]*)"\s*,\s*status\s+([A-Za-z]+)', line)
        if hit_instance is not None:
            info["instances"].append((service, hit_instance.group(1), hit_instance.group(2).upper()))
    return info


def _same_host(left, right):
    return safe_text(left or "").strip().lower() == safe_text(right or "").strip().lower()


def listener_addresses(info, cfg, port, log):
    """监听器的探测与连接地址。返回 {"connect_host", "probe_hosts": {端口: [地址...]}, "why"}。

    监听器可能绑定在 VIP、SCAN 或私网地址上，不一定在实例主机 IP 上：优先用 lsnrctl status 报出的
    HOST:PORT；任务里手动指定过的连接地址最优先（探测和连接都用它）；取不到监听端点（远程模式、lsnrctl 不可用）时按连接地址。
    """
    host_ip = safe_text(cfg["hostIp"] or "").strip()
    instance_ip = safe_text(cfg["instanceIp"] or "").strip()
    result = {"connect_host": host_ip, "probe_hosts": {}, "why": u""}
    endpoints = [item for item in (info.get("endpoints") or []) if isinstance(item, (list, tuple)) and len(item) == 2]
    port_text = str(port)
    if not endpoints:
        result["why"] = u"未取到监听端点（远程模式或 lsnrctl 不可用），按连接地址 %s 探测和连接" % (host_ip or u"-")
        return result
    try:
        local_names = [instance_ip, socket.gethostname()]
    except (socket.error, OSError, UnicodeError):
        local_names = [instance_ip]
    overridden = bool(host_ip) and bool(instance_ip) and not _same_host(host_ip, instance_ip)
    any_ports = set()
    probe = {}
    for host, endpoint_port in endpoints:
        if not host:
            any_ports.add(endpoint_port)             # HOST 为空：监听本机全部地址
            continue
        if host.startswith("["):
            continue                                # IPv6 字面量：当前只做 IPv4 探测
        probe.setdefault(endpoint_port, [])
        if host not in probe[endpoint_port]:
            probe[endpoint_port].append(host)
    for endpoint_port in any_ports:
        probe.setdefault(endpoint_port, [])
        if host_ip and host_ip not in probe[endpoint_port]:
            probe[endpoint_port].insert(0, host_ip)
    result["probe_hosts"] = probe
    main_hosts = probe.get(port_text, [])
    on_local = any(_same_host(h, local_names[0]) for h in main_hosts)
    if not on_local and len(local_names) > 1:
        on_local = any(_same_host(h, local_names[1]) for h in main_hosts)
    endpoint_text = u"、".join(u"%s:%s" % (host, endpoint_port) for host, endpoint_port in endpoints if host) or u"全部本机地址"
    if overridden:
        # 手动指定后探测也按手动地址走：端口可达性反映的是真正用来连接的那个地址
        result["probe_hosts"] = {}
        result["why"] = u"任务里手动指定了连接地址 %s，探测和连接都用它（监听器实际监听 %s）" % (host_ip, endpoint_text)
    elif port_text in any_ports:
        result["why"] = u"监听器监听本机全部地址的端口 %s，按实例主机 IP %s 探测和连接" % (port_text, host_ip or instance_ip or u"-")
    elif on_local:
        result["why"] = u"监听器在实例主机 IP %s 上监听端口 %s，按该地址探测和连接" % (instance_ip or host_ip, port_text)
    elif main_hosts:
        result["connect_host"] = main_hosts[0]
        result["why"] = u"监听器只在 %s 上监听端口 %s（不是实例主机 IP %s），改用该地址探测和连接" % (
            u"、".join(main_hosts), port_text, instance_ip or u"-")
    else:
        result["why"] = u"lsnrctl 未报出端口 %s 的 TCP 端点（监听 %s），按连接地址 %s 探测和连接" % (
            port_text, endpoint_text, host_ip or u"-")
    return result


def listener_status(target, cfg, log, run_user):
    """lsnrctl status <监听名>（本地）。返回 info；不可用时 info["available"]=False。"""
    info = {"available": False, "up": False, "uptime": None, "tcp_ports": [], "log_base": "", "instances": [], "errors": []}
    path = locate_tool("lsnrctl", target, cfg, log, run_user)
    if not path:
        log.problem("LSNRCTL_NOT_FOUND", u"执行节点找不到 lsnrctl，无法读取监听器 %s 的注册信息" % target["name"],
                    u"按 ORACLE_HOME/进程命令路径/installPath/PATH/常见目录均未找到 lsnrctl",
                    u"本地监控确认 Grid Infrastructure 或数据库的 ORACLE_HOME/bin/lsnrctl 可被 Agent 访问；远端监控无法执行 lsnrctl，监听器指标以端口探测为准", "WARN")
        return info
    rc, out, err, expired, _mode = run_as_user(
        [path, "status", target["name"]], run_user, tool_env(path), None, cfg["commandTimeout"], log, "lsnrctl.status")
    info["available"] = True
    if expired:
        log.problem("LSNRCTL_TIMEOUT", u"lsnrctl status %s 超过 %s 秒未返回" % (target["name"], cfg["commandTimeout"]),
                    u"监听器无响应或 lsnrctl 被阻塞", u"在数据库主机上以 %s 用户手工执行 lsnrctl status %s 观察耗时；必要时调大 commandTimeout" % (run_user or current_user(), target["name"]))
        return info
    parsed = parse_lsnrctl(out + "\n" + err)
    info.update(parsed)
    info["returncode"] = rc
    log.event("DEBUG", "lsnrctl.parsed", note=u"监听器 %s：%s，运行 %s 秒，注册 %d 个服务 / %d 个实例%s" % (
        target["name"], u"运行中" if info["up"] else u"未运行", int(info["uptime"] or 0),
        len(set(item[0] for item in info["instances"])),
        len(info["instances"]), (u"，TNS 错误 " + u"、".join(info["errors"])) if info["errors"] else u""),
        listener=target["name"], returncode=rc, up=info["up"], uptime=info["uptime"],
              tcp_ports=info["tcp_ports"], log_base=info["log_base"], instances=info["instances"], tns_errors=info["errors"])
    if not info["up"]:
        log.problem("LISTENER_DOWN", u"lsnrctl status %s 未返回监听器状态（%s）" % (target["name"], ", ".join(info["errors"]) or u"无 TNS 错误码"),
                    u"监听器进程未运行或监听名/端口配置不符",
                    u"在数据库主机以 %s 用户执行 lsnrctl status %s 与 lsnrctl start %s；核对 CMDB 实例 processList 里的监听名" % (
                        run_user or current_user(), target["name"], target["name"]), "WARN")
    return info


def user_environment(run_user, log):
    """执行用户的登录环境里的 ORACLE_BASE / ORACLE_HOME / TNS_ADMIN（用于定位 ADR 日志）。"""
    keys = ("ORACLE_BASE", "ORACLE_HOME", "TNS_ADMIN")
    result = {}
    if run_user and run_user != current_user() and user_exists(run_user):
        script = "; ".join('echo "%s=$%s"' % (key, key) for key in keys)
        rc, out, _err, _expired = run_command(["su", "-", run_user, "-c", script], "", 15, log, "user_env")
        if rc == 0:
            for line in out.splitlines():
                name, _sep, value = line.strip().partition("=")
                if name in keys and value.strip():
                    result[name] = value.strip()
    for key in keys:
        if key not in result and os.environ.get(key):
            result[key] = os.environ[key]
    log.event("DEBUG", "user_env", user=run_user or current_user(), env=result)
    return result


# ---------------------------------------------------------------------------
# 去重 / 认证退避缓存：Agent 基目录（sampler 注入 EASYOPS_BASE_PATH）下的小 JSON，
# 无该变量时用系统临时目录；任何失败都只关闭缓存，不影响采集
# ---------------------------------------------------------------------------
STAMP_DIRNAME = "oracle_monitor_cache"


class Stamps(object):
    def __init__(self, log):
        self.enabled = False
        self.root = ""
        # 依次尝试 Agent 基目录、系统临时目录；建不出来或不可写就换下一个，全部失败只关闭缓存
        bases = []
        if os.environ.get("EASYOPS_BASE_PATH"):
            bases.append(os.environ["EASYOPS_BASE_PATH"])
        bases.append(tempfile.gettempdir())
        last_error = ""
        for base in bases:
            try:
                root = os.path.join(base, STAMP_DIRNAME)
                if not os.path.isdir(root):
                    os.mkdir(root, 0o700)
                if not os.access(root, os.W_OK):
                    raise OSError("cache dir not writable: %s" % root)
                self.root = root
                self.enabled = True
                break
            except (OSError, AttributeError) as exc:
                last_error = "%s: %s" % (type(exc).__name__, exc)
                log.event("WARN", "stamp.candidate_failed", base=base, error=last_error)
        if self.enabled:
            log.event("DEBUG", "stamp.ready", note=u"结果缓存目录：%s" % self.root, root=self.root)
        else:
            log.event("WARN", "stamp.disabled", note=u"结果缓存不可用（%s）：本轮不去重、不记认证退避" % last_error, error=last_error)

    def path(self, key):
        return os.path.join(self.root, hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")

    def get(self, key, window):
        """返回 (value, age_seconds)；缓存不可用、关闭或过期时返回 (None, None)。"""
        if not self.enabled or window <= 0:
            return None, None
        try:
            handle = open(self.path(key), "r")
            try:
                data = json.load(handle)
            finally:
                handle.close()
            age = time.time() - float(data.get("ts", 0))
        except (IOError, OSError, ValueError, TypeError, AttributeError):
            return None, None
        if 0 <= age <= window:
            return data.get("value"), round(age, 3)
        return None, round(age, 3) if age >= 0 else None

    def put(self, key, value, log):
        if not self.enabled:
            return
        target = self.path(key)
        temp_path = target + "." + str(os.getpid()) + ".tmp"
        try:
            handle = open(temp_path, "w")
            try:
                handle.write(json.dumps({"ts": time.time(), "value": value}))
            finally:
                handle.close()
            os.rename(temp_path, target)
        except (IOError, OSError, ValueError, TypeError) as exc:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            log.event("WARN", "stamp.write_failed", key=key, error="%s: %s" % (type(exc).__name__, exc))


# ---------------------------------------------------------------------------
# 连接错误 -> 诊断（症状 / 原因 / 处理）
# ---------------------------------------------------------------------------
ORA_HINTS = {
    "1017": (u"用户名或口令不正确（ORA-01017）",
             u"核对任务参数 username/password；修正后最多 authBackoffSeconds 秒自动恢复。连续失败会触发 Oracle FAILED_LOGIN_ATTEMPTS 锁定，套件已对认证失败退避"),
    "28000": (u"监控账号已被锁定（ORA-28000）",
              u"请 DBA 执行 ALTER USER <监控账号> ACCOUNT UNLOCK，核对密码后更新任务参数 password"),
    "28001": (u"监控账号密码已过期（ORA-28001）", u"请 DBA 重设监控账号密码，并更新任务参数 password"),
    "12170": (u"TCP 连接超时（ORA-12170）：执行节点到数据库 host:port 网络不通或被防火墙拦截",
              u"在执行节点执行 nc -vz <数据库IP> <端口> 或 telnet 检查连通性，放行到数据库监听端口的访问；远端监控确认实例 ip 填写正确"),
    "12541": (u"目标端口没有监听（ORA-12541 TNS:no listener）",
              u"在数据库主机执行 lsnrctl status 确认监听器已启动；核对进程 ports / port 参数是否为监听端口"),
    "12505": (u"监听器不认识该 SID（ORA-12505）",
              u"核对实例名：在采集任务填写 serviceName 按服务名连接，或在 lsnrctl status 中确认实例已注册"),
    "12514": (u"监听器不认识该服务名（ORA-12514）", u"核对任务参数 serviceName；用 lsnrctl status 查看已注册的服务名"),
    "12528": (u"监听器全部连接处理进程忙（ORA-12528）", u"数据库负载过高或专用服务器进程数达到上限，检查 processes 参数与当前会话数"),
    "1034": (u"Oracle 不可用（ORA-01034）：实例未启动或未挂载", u"检查数据库实例进程与告警日志；确认连接的是正确的 host/port"),
    "10135": (u"数据库处于 RESTRICTED SESSION 或正在关闭", u"以非受限会话账号连接，或等待数据库打开"),
    "12154": (u"连接标识符无法解析（ORA-12154）", u"本套件使用内联连接描述符，出现该错误请检查 host/serviceName/instanceName 参数中的特殊字符"),
    "01031": (u"权限不足（ORA-01031）", u"为监控账号授予 CREATE SESSION 及各只读视图的 SELECT 权限"),
}
AUTH_FAILURE_CODES = ("1017", "28000", "28001")

def qualified_view(view):
    """数据字典视图的授权写法：v$session -> sys.v_$session。"""
    if view.startswith("v$"):
        return "sys.v_$" + view[2:]
    if view.startswith("gv$"):
        return "sys.gv_$" + view[3:]
    return "sys." + view


def grant_statements(section, username):
    """某段依赖的视图对应的授权语句，可直接复制执行。"""
    return u"；".join(u"GRANT SELECT ON %s TO %s" % (qualified_view(view.strip()), username or u"<监控账号>")
                      for view in SECTION_VIEWS[section].split(",") if view.strip())


# 某段没授权时，在授权语句之外还要补充说明的段
SECTION_FIX = {
    "concurrency": u"v$active_session_history 属于诊断包(Diagnostics Pack)视图，生产库需先确认有该许可，无许可时不要授权，并发等待率不输出",
    "nodesessions": u"gv$session 是集群级视图，单实例库上授权后仍可能无数据，节点会话数不输出",
    "asm": u"这是从数据库实例查 ASM 磁盘组视图，除了授权还要求数据库实例能连上本机 ASM 实例；连不上时 ASM 指标不输出，不影响其他指标",
    "temptbs": u"临时表空间有两条等价查询，本段的 v$temp_space_header 或备用查询的 gv$sort_segment 授权任意一组即可",
    "temptbs_alt": u"临时表空间有两条等价查询，本段的 gv$sort_segment 或另一条查询的 v$temp_space_header 授权任意一组即可",
    "tablespace": u"永久表空间这一段依赖 dba_data_files / dba_tablespaces / dba_free_space 三个视图",
}


SYNTHETIC_CODES = {
    -1: ("CONFIG_MISSING", u"连接所需信息不完整（账号、主机、实例名/服务名未填写或不合法）"),
    -2: ("CONNECT_TIMEOUT", u"sqlplus 超过超时时间未返回"),
    -3: ("SQLPLUS_MISSING", u"执行节点找不到可用的 sqlplus"),
    -5: ("SQLPLUS_NO_OUTPUT", u"sqlplus 输出里既没有确认标记，也没有 ORA/TNS 错误码"),
}
SYNTHETIC_FIX = {
    -1: u"按上方 USERNAME_INVALID / HOST_INVALID / SID_INVALID / SERVICE_INVALID 诊断逐项补齐任务参数或实例属性",
    -2: u"在执行节点以同一用户手工计时 sqlplus 连接；必要时调大任务参数 preflightTimeout / commandTimeout",
    -3: u"确认执行节点已安装 Oracle 19c 客户端且 Agent 用户可执行 sqlplus（或填写 oracleHome 参数）",
    -5: u"查看 [OUTPUT] 中该命令的 stdout/stderr 原文。常见原因：sqlplus 被站点配置(glogin.sql / login.sql)干扰、"
        u"客户端版本过旧不支持部分 SET 选项、账号被限制会话、登录成功但查询语句没有以分号结束（见 stdin 原文）。把这段 DEBUG 输出发给开发人员",
}


def ora_code_text(code):
    """错误码的展示文本：正数为 ORA 码，负数为套件内部合成码。"""
    if code in SYNTHETIC_CODES:
        return SYNTHETIC_CODES[code][0]
    return "ORA-%05d" % code


def diagnose_connect_failure(code, log, stage_label):
    """连接失败 -> 登记诊断；返回 (原因, 处理)。"""
    key = str(code)
    if key in ORA_HINTS:
        cause, fix = ORA_HINTS[key]
        log.problem(ora_code_text(code), stage_label, cause, fix)
        return cause, fix
    if code in SYNTHETIC_CODES:
        if code != -1:  # -1 的具体缺项已由 connect_string 逐项登记
            cause = SYNTHETIC_CODES[code][1]
            log.problem(ora_code_text(code), u"%s：%s" % (stage_label, cause), cause, SYNTHETIC_FIX.get(code, u""))
        return SYNTHETIC_CODES[code][1], SYNTHETIC_FIX.get(code, u"")
    if code > 0:
        log.problem(ora_code_text(code), u"%s：数据库返回 %s" % (stage_label, ora_code_text(code)),
                    u"数据库返回错误码 %s" % ora_code_text(code),
                    u"在 MOS/Oracle 文档检索该错误码；[OUTPUT] 里 sqlplus 原始输出的错误正文给出了具体原因")
    return u"", u""


def extract_ora_code(text):
    hit = re.search(r"\bORA-(\d+)", text)
    if hit is not None:
        return int(hit.group(1))
    hit = re.search(r"\bTNS-(\d+)", text)
    if hit is not None:
        return int(hit.group(1))
    return 0


# ---------------------------------------------------------------------------
# 日志关键字扫描（仅本地）
# ---------------------------------------------------------------------------
TS_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?")
TS_CRS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})")
RMAN_TS_RE = re.compile(r"at (\d{1,2})/(\d{1,2})/(\d{4}) (\d{2}):(\d{2}):(\d{2})")


def _epoch(parts, offset_text=None):
    """本地时间元组 -> epoch；offset_text 非空时按带时区时间换算（UTC epoch）。"""
    stamp = tuple(int(part) for part in parts) + (0, 0, -1)
    try:
        if offset_text in (None, ""):
            return time.mktime(stamp)
        offset = offset_text.strip()
        seconds = calendar.timegm(stamp)
        if offset.upper() == "Z":
            return seconds
        sign = 1 if offset[0] == "+" else -1
        digits = re.sub(r"[^0-9]", "", offset)
        return seconds - sign * (int(digits[:2]) * 3600 + int(digits[2:4]) * 60)
    except (OverflowError, ValueError, TypeError):
        return None


def line_timestamp(line):
    """返回 (epoch, 偏移文本)；行首无时间戳返回 None。支持 ADR(ISO) 与 CRS(空格分隔) 两种格式。"""
    hit = TS_ISO_RE.search(line)
    if hit is not None:
        return _epoch(hit.group(1, 2, 3, 4, 5, 6), hit.group(7))
    hit = TS_CRS_RE.search(line)
    if hit is not None:
        return _epoch(hit.group(1, 2, 3, 4, 5, 6))
    return None


def scan_log_text(text, kind, window_start, log, label):
    """统计近 window_start 之后、含关键字的条目数。多行条目的后续行沿用上一条的时间戳。"""
    counts = dict((code, 0) for code, _metric, code_kind in LOG_CODES if code_kind == kind)
    current = None
    lines = 0
    hits = []
    unattributed = 0
    stale = 0
    for line in text.splitlines():
        lines += 1
        stamp = line_timestamp(line)
        if stamp is not None:
            current = stamp
        for code, _metric, code_kind in LOG_CODES:
            if code_kind != kind or code not in line:
                continue
            at = current
            if kind == "rman":
                hit = RMAN_TS_RE.search(line)
                if hit is not None:
                    at = _epoch((hit.group(3), hit.group(1), hit.group(2), hit.group(4), hit.group(5), hit.group(6)))
            if at is None:
                unattributed += 1
            elif at >= window_start:
                counts[code] += 1
                if len(hits) < 20:
                    hits.append(ascii_line(line[:240]))
            else:
                stale += 1
    log.event("DEBUG", "log.scan", file=label, kind=kind, lines=lines, counts=counts, stale_hits=stale,
              unattributed=unattributed, recent_samples=hits)
    return counts


LOG_GLOBS = {
    "crs": ("%s/diag/crs/*/crs/trace/alert.log",),
    "db": ("%s/diag/rdbms/*/*/trace/alert_*.log", "%s/diag/asm/*/*/trace/alert_*.log"),
}
RMAN_GLOBS = ("/home/*/rman_*.log", "/home/*/*/rman_*.log", "%s/rman_*.log")


def log_kind(path):
    name = os.path.basename(path).lower()
    low = path.lower()
    if name.startswith("rman_") or "/rman_" in low:
        return "rman"
    if "/crs/trace/" in low or name == "alert.log":
        return "crs"
    return "db"


def discover_log_files(target, cfg, log, listener_info, run_user):
    """返回 {类别: [文件...]}。显式 logPaths 优先；否则按 ORACLE_BASE 候选探测 ADR 告警日志与 RMAN 日志。"""
    files = {"crs": [], "db": [], "rman": []}
    explicit = [part for part in re.split(r"[\n;]+", cfg["logPaths"]) if part.strip()]
    patterns = []
    if explicit:
        patterns = [(part.strip(), None) for part in explicit]
    else:
        bases = []
        env = user_environment(run_user, log)
        candidates = [env.get("ORACLE_BASE", ""), listener_info.get("log_base", ""), target.get("base", "")]
        for home in tool_homes(target, cfg) + oratab_homes(log):
            if "/product/" in home:
                candidates.append(home.split("/product/", 1)[0])
            elif os.path.basename(home) == "grid":
                candidates.append(os.path.join(os.path.dirname(os.path.dirname(home)), "grid"))
        candidates.extend(["/u01/app/oracle", "/u01/app/grid", "/opt/oracle", "/app/oracle", "/oracle"])
        for base in candidates:
            base = base.rstrip("/")
            if base and os.path.isdir(base) and base not in bases:
                bases.append(base)
        log.event("DEBUG", "log.bases", bases=bases, candidates=[c for c in candidates if c])
        for base in bases:
            for kind in ("crs", "db"):
                for pattern in LOG_GLOBS[kind]:
                    patterns.append((pattern % base, kind))
            for pattern in RMAN_GLOBS:
                patterns.append((pattern % base if "%s" in pattern else pattern, "rman"))
        for pattern in RMAN_GLOBS[:2]:
            patterns.append((pattern, "rman"))
    for pattern, kind in patterns:
        for path in glob.glob(pattern):
            if not os.path.isfile(path):
                continue
            entry = (kind or log_kind(path), path)
            if path not in files[entry[0]]:
                files[entry[0]].append(path)
    report = dict((kind, list(paths)) for kind, paths in files.items())
    for kind in files:
        try:
            files[kind].sort(key=lambda path: os.path.getmtime(path), reverse=True)
        except OSError:
            pass
        files[kind] = files[kind][:12]
    log.event("DEBUG", "log.discover", explicit=bool(explicit), patterns=[pattern for pattern, _kind in patterns], found=report,
              used=dict((kind, list(paths)) for kind, paths in files.items()))
    return files


def oratab_homes(log):
    """/etc/oratab 中的 ORACLE_HOME 列表（数据库实例与 +ASM）。"""
    homes = []
    try:
        handle = open("/etc/oratab")
        try:
            lines = handle.read().splitlines()
        finally:
            handle.close()
    except (IOError, OSError):
        log.event("DEBUG", "oratab.missing", path="/etc/oratab")
        return homes
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        parts = line.split(":")
        home = parts[1].strip() if len(parts) > 1 else ""
        if home and os.path.isdir(home) and home not in homes:
            homes.append(home)
    log.event("DEBUG", "oratab.homes", homes=homes)
    return homes


def collect_logs(target, cfg, log, listener_info, run_user):
    """日志关键字指标（主机级维度 oracleInstanceId/hostIp）。"""
    files = discover_log_files(target, cfg, log, listener_info, run_user)
    total = sum(len(paths) for paths in files.values())
    if not total:
        log.problem("LOG_NOT_FOUND", u"未找到 CRS/数据库告警日志和 RMAN 日志，日志关键字指标未输出",
                    u"自动探测的 ORACLE_BASE 下没有 ADR 告警日志（或 Agent 用户无读取权限）",
                    u"在采集任务参数 logPaths 逐行填写日志 glob（如 /u01/app/grid/diag/crs/*/crs/trace/alert.log），并确认 Agent 用户可读", "INFO")
        return []
    window_start = time.time() - cfg["logWindowMinutes"] * 60
    counts = dict((code, 0) for code, _metric, _kind in LOG_CODES)
    for kind in ("crs", "db", "rman"):
        for path in files[kind]:
            try:
                size = os.path.getsize(path)
                handle = open(path, "rb")
                try:
                    if size > 262144:
                        handle.seek(size - 262144)
                    raw = handle.read()
                finally:
                    handle.close()
            except (IOError, OSError) as exc:
                log.event("WARN", "log.read_failed", file=path, error="%s: %s" % (type(exc).__name__, exc))
                log.problem("LOG_READ_DENIED", u"日志 %s 读取失败：%s" % (path, exc),
                            u"Agent 用户 %s 对该文件无读取权限" % current_user(),
                            u"为 Agent 运行用户授予日志读取权限（或加入相应 OS 组），或改用有权限的用户运行 Agent", "WARN")
                continue
            first_partial = size > 262144
            text = safe_text(raw)
            if first_partial and "\n" in text:
                text = text.split("\n", 1)[1]
            result = scan_log_text(text, log_kind(path), window_start, log, path)
            for code in result:
                counts[code] += result[code]
    return [{"dims": {"oracleInstanceId": cfg["instanceId"] or "-", "hostIp": cfg["hostIp"] or "-"},
             "vals": dict((metric, float(counts[code])) for code, metric, _kind in LOG_CODES)}]


# ---------------------------------------------------------------------------
# 目标采集
# ---------------------------------------------------------------------------
def choose_port(target, cfg, log):
    """端口：port 参数 > 进程 ports（1521 优先，否则最小）> 实例 ports > 1521。返回 (端口, 来源)。"""
    if cfg["port"]:
        return cfg["port"], u"port 参数覆盖"

    def pick(ports, source):
        if not ports:
            return None
        if "1521" in ports:
            return 1521, source + u"（含 1521，优先取 1521）"
        return int(min(ports, key=int)), source + u"（取最小监听端口）"

    for ports, source in ((target["ports"], u"进程 processList.ports"), (normalize_ports(cfg["portsRaw"]), u"实例 ports 属性")):
        picked = pick(ports, source)
        if picked is not None:
            return picked
    return DEFAULT_PORT, u"进程与实例均无端口，取默认 1521"


DB_LISTENER_SKIP_RE = re.compile(r"LISTENER_SCAN\d*|ASMNET\d*LSNR|LSNR_ASM", re.I)


def db_role(target, cfg):
    """本进程目标怎么参与数据库采集，返回 (mode, 说明)。
    own      自己连库：本地数据库监听器、实例进程，或显式配置了 serviceName / instanceName；
    fallback 自己是 ASM / SCAN 监听器，回退到本机上承担数据库实例的其他监听器；
    off      不参与数据库采集。"""
    kind = target["kind"]
    if not cfg["collectDatabase"]:
        return "off", u"collectDatabase=false"
    if kind.startswith("listener") and (cfg["serviceName"] or cfg["instanceName"]):
        return "own", u"显式配置了 serviceName/instanceName：按指定目标连接"
    if kind == "listener":
        return "own", u"本地监听器：采集其注册的数据库实例"
    if kind in ("listener_asm", "listener_scan"):
        return "fallback", u"自己不是数据库监听器，回退到本机承担数据库实例的监听器"
    if kind == "instance" and target["sid"].startswith("+"):
        return "off", u"ASM 实例进程，监控账号通常无 SYSASM 权限，不采集"
    if kind == "instance":
        return "own", u"实例进程"
    return "off", u"非数据库目标"


def registered_db_instances(info):
    """监听器上注册的非 ASM 实例：优先 READY 的；没有 READY 时返回其余状态的。"""
    entries = info.get("instances") or []

    def unique(names):
        result = []
        for name in names:
            if name not in result:
                result.append(name)
        return result

    ready = unique(inst for _svc, inst, status in entries if not inst.startswith("+") and status == "READY")
    others = unique(inst for _svc, inst, status in entries if not inst.startswith("+") and status != "READY")
    return ready or others


def discover_db_listeners(cfg, log, run_user):
    """本机上承担数据库实例的监听器：名字来自主机上的实际进程（排除 SCAN / ASM 监听器），逐个取 lsnrctl status。"""
    listeners, _pmon = proc_scan(log)
    names = sorted(name for name in listeners if not DB_LISTENER_SKIP_RE.search(name))
    found = []
    for name in names:
        info = listener_status({"name": name, "home": ""}, cfg, log, run_user)
        if registered_db_instances(info):
            found.append({"name": name, "info": info})
    summary = u"、".join(u"%s（注册实例 %s）" % (item["name"], u"、".join(registered_db_instances(item["info"]))) for item in found)
    log.event("DEBUG", "db.fallback", note=(u"本机承担数据库实例的监听器：%s" % (summary or u"未发现，本轮不采集数据库指标")),
              listeners=names, found=[{"name": item["name"], "instances": registered_db_instances(item["info"])} for item in found])
    return found


def resolve_db_targets(target, cfg, log, listener_info, local):
    """确定连接目标列表。顺序：serviceName > instanceName > (实例进程的 SID) > 模型 sid > 监听注册实例 > 本机 pmon。"""
    if cfg["serviceName"]:
        return [{"sid": "", "service": cfg["serviceName"], "why": u"serviceName 参数"}]
    if cfg["instanceName"]:
        return [{"sid": cfg["instanceName"], "service": "", "why": u"instanceName 参数"}]
    if target["kind"] == "instance" and target["sid"]:
        return [{"sid": target["sid"], "service": "", "why": u"进程名解析出的实例名 %s" % target["exe"]}]
    if cfg["sid"]:
        return [{"sid": cfg["sid"], "service": "", "why": u"实例 sid 属性"}]
    found = registered_db_instances(listener_info)
    why = u"lsnrctl status 注册实例" if found else u"lsnrctl status 未发现非 ASM 实例"
    if not found and local:
        _listeners, pmon = proc_scan(log)
        found = [sid for sid in pmon if not sid.startswith("+")]
        why = u"本机 ora_pmon_<SID> 进程" if found else u"lsnrctl status 未发现非 ASM 实例，本机也没有 ora_pmon_<SID> 进程"
    result = []
    for sid in found:
        if sid not in [item["sid"] for item in result]:
            result.append({"sid": sid, "service": "", "why": why})
    log.event("DEBUG", "db.resolve_targets", note=u"连接目标：%s（来源：%s）" % (
        u"、".join(item["service"] or item["sid"] for item in result) or u"未解析出", why),
        listener=target["name"], targets=result, why=why)
    return result


def dedupe_key(cfg, dbt):
    """同实例去重键：实例 ID + 实例主机 IP + SID/服务名 + 监控账号。
    不含监听器名、连接地址和端口——同一数据库实例不管由哪个监听器、哪一轮进程组采到，都算同一个目标。"""
    raw = "|".join([cfg["instanceId"] or "-", cfg["instanceIp"] or cfg["hostIp"] or "-",
                    "svc:" + dbt["service"] if dbt["service"] else "sid:" + dbt["sid"], cfg["username"]])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def collect_db(plan_dims, target, dbt, port, cfg, log, stamps, connect_host=None):
    """采集一个数据库实例（带同实例去重与认证退避）。connect_host 为 sqlplus 实际连接的地址。
    返回 (rows, status, status_dims)。先执行的进程组真正连库并把结果（成功或失败）写入缓存，
    同一轮里后续进程组复用，不会重复连库。"""
    status = {"oracle_db_instance_count": 0.0, "oracle_metric_error_count": 0.0}
    label = dbt["service"] or dbt["sid"]
    connect_host = connect_host or cfg["hostIp"]
    key = "db|" + dedupe_key(cfg, dbt)
    cached, age = stamps.get(key, cfg["dedupeWindowSeconds"])
    if cached is not None and age is not None:
        log.event("DEBUG", "db.dedupe_reuse", note=u"实例 %s 在 %.1f 秒前已由本实例的某一轮进程采集，本轮复用其 %d 行结果" % (
            label, age, len(cached.get("rows", []))), target=label, age=age, rows=len(cached.get("rows", [])))
        return list(cached.get("rows", [])), dict(cached.get("status", {})), dict(cached.get("dims") or plan_dims)
    blocked, blocked_age = stamps.get(key + "|authfail", cfg["authBackoffSeconds"])
    if blocked is not None and blocked_age is not None:
        log.event("DEBUG", "db.auth_backoff", note=u"实例 %s 处于认证失败退避期（%.0f 秒前失败 %s，退避 %s 秒），本轮不登录" % (
            label, blocked_age, ora_code_text(blocked), cfg["authBackoffSeconds"]),
            target=label, age=blocked_age, code=blocked)
        status.update({"oracle_ping": 0.0, "oracle_collect_success": 0.0, "oracle_last_error_code": float(blocked)})
        return [], status, plan_dims
    rows, status = _collect_db_once(plan_dims, target, dbt, port, cfg, log, stamps, connect_host, key)
    stamps.put(key, {"rows": rows, "status": dict(status), "dims": dict(plan_dims)}, log)
    return rows, status, plan_dims


def _collect_db_once(plan_dims, target, dbt, port, cfg, log, stamps, connect_host, key):
    """真正执行一次数据库采集：认证预检通过后跑主查询。"""
    status = {"oracle_db_instance_count": 0.0, "oracle_metric_error_count": 0.0}
    rows = []
    connect, safe_connect = connect_string(cfg["username"], cfg["password"], connect_host, port, dbt["service"], dbt["sid"], log)
    if connect is None:
        status.update({"oracle_ping": 0.0, "oracle_collect_success": 0.0, "oracle_last_error_code": -1.0})
        return rows, status
    label = dbt["service"] or dbt["sid"]
    log.event("DEBUG", "db.preflight", note=u"认证预检 %s（超时 %s 秒）" % (safe_connect, cfg["preflightTimeout"]),
              target=label, connect=safe_connect, host=connect_host, port=port)
    real = preflight_sql(connect)
    safe = preflight_sql(safe_connect)
    result = sqlplus_run(real, safe, target, cfg, log, "sqlplus.preflight." + label, cfg["preflightTimeout"])
    if result is None:
        status.update({"oracle_ping": 0.0, "oracle_collect_success": 0.0, "oracle_last_error_code": -3.0})
        return rows, status
    output = result["out"] + "\n" + result["err"]
    warnings = sorted(set(re.findall(r"\b(ORA-2800[2-9])", output)))
    for warning in warnings:
        log.problem(warning, u"登录成功但数据库返回 %s（密码宽限期/配置提示）" % warning,
                    u"账号密码即将过期或处于宽限期", u"尽快更新监控账号密码并同步修改任务参数 password", "INFO")
    if "PF_OK" + US not in result["out"]:
        code = -2 if result["expired"] else extract_ora_code(output) or -5
        diagnose_connect_failure(code, log, u"sqlplus 认证预检失败（%s）" % safe_connect)
        if str(code) in AUTH_FAILURE_CODES:
            stamps.put(key + "|authfail", code, log)
        status.update({"oracle_ping": 0.0, "oracle_collect_success": 0.0, "oracle_last_error_code": float(code)})
        return rows, status
    first_line = ""
    for line in result["out"].splitlines():
        if "PF_OK" + US in line:
            first_line = line
            break
    pre_fields = fields(first_line)
    log.event("DEBUG", "db.preflight_ok", note=u"预检通过：数据库 %s，实例 %s，服务 %s" % tuple(
        (pre_fields + ["-", "-", "-"])[1:4]),
        target=label, connect=safe_connect, db_name=pre_fields[1] if len(pre_fields) > 1 else None,
              instance=pre_fields[2] if len(pre_fields) > 2 else None, service=pre_fields[3] if len(pre_fields) > 3 else None,
              mode=result["mode"], sqlplus=result["path"])
    status["oracle_ping"] = 1.0

    real = SQL_MAIN.replace("__CONNECT__", connect).replace("__LOCK__", str(cfg["lockMaxTime"]))
    safe = SQL_MAIN.replace("__CONNECT__", safe_connect).replace("__LOCK__", str(cfg["lockMaxTime"]))
    result = sqlplus_run(real, safe, target, cfg, log, "sqlplus.main." + label, cfg["commandTimeout"])
    if result is None:
        status.update({"oracle_collect_success": 0.0, "oracle_last_error_code": -3.0})
        return rows, status
    secs, stray_errors = parse_sections(result["out"], log, script_lines(real))
    if result["expired"] and not secs.get("instance", {}).get("lines"):
        diagnose_connect_failure(-2, log, u"sqlplus 主查询超时")
        status.update({"oracle_collect_success": 0.0, "oracle_last_error_code": -2.0})
        return rows, status
    if not secs:
        log.problem("SQLPLUS_UNPARSEABLE", u"sqlplus 主查询输出中没有 @@BEGIN 标记段，无法解析指标",
                    u"sqlplus 输出异常（返回码 %s，片段：%s）" % (result["rc"], ascii_line((result["out"] + result["err"])[:300])),
                    u"把 logLevel 设为 DEBUG 查看 [OUTPUT] 里的 sqlplus 原始输出；常见原因：sqlplus 版本过旧不支持部分 SET 选项、账号权限不足、SQL*Plus 被站点配置(profile.glogin)干扰")
        status.update({"oracle_collect_success": 0.0, "oracle_last_error_code": -5.0})
        return rows, status
    for stray in stray_errors:
        grace = re.search(r"ORA-(2800[2-9])$", stray) is not None
        log.problem(stray, u"sqlplus 输出中出现 %s（不在任何 SQL 段内）" % stray,
                    u"SQL*Plus 命令/会话设置报错" if not grace else u"登录成功但数据库返回密码宽限期提示",
                    u"在 [OUTPUT] 中定位该错误的上一行；SP2-0264 等表示 sqlplus 客户端版本过旧，请使用 Oracle 19c 及以上客户端"
                    if not grace else u"尽快更新监控账号密码并同步修改任务参数 password", "INFO" if grace else "WARN")
    db_rows, errors, stats = build_db_rows(plan_dims, target, dbt, secs, cfg, log)
    errors = drop_shadowed_fallback_errors(errors, secs, log)
    if result["expired"]:
        hanging = [name for name, sec in secs.items() if not sec.get("closed")]
        returned = sum(1 for sec in secs.values() if sec["lines"])
        log.problem("SQLPLUS_TIMEOUT_PARTIAL",
                    u"sqlplus 主查询超过 %s 秒被终止：已返回的 %d 段照常出指标，卡在%s，它后面的段本次没有指标" % (
                        cfg["commandTimeout"], returned, (u" %s 段" % u"、".join(hanging)) if hanging else u"最后"),
                    u"某条查询长时间不返回（常见于数据库实例连不上 ASM 时查 v$asm_diskgroup，或视图上的锁等待）",
                    u"卡住的段依赖 %s；可调大任务参数 commandTimeout（上限 120 秒），或让 DBA 在数据库上手工执行这一段的查询看耗时" % (
                        u"、".join(SECTION_VIEWS.get(name, u"未知视图") for name in hanging) or u"见 [OUTPUT] sqlplus.main.%s 的 stdout" % label),
                    "WARN")
    for section, message in errors:
        fix = SECTION_FIX.get(section, u"")
        if SECTION_VIEWS.get(section) and re.search(r"\bORA-(00942|01031)\b", message) is not None:
            fix = u"请 DBA 执行：%s%s" % (grant_statements(section, cfg["username"]), (u"；" + fix) if fix else u"")
        elif not fix:
            fix = u"在 [OUTPUT] sqlplus.main 段中查看该段上方的 ORA 错误正文；多为视图权限或该环境不存在此视图"
        log.problem("%s_SECTION_ERROR" % section.upper(), u"SQL 段 %s 查询失败，对应指标未输出：%s" % (section, message),
                    u"段 %s 依赖 %s，当前账号无权限或视图不可用" % (section, SECTION_VIEWS.get(section, u"相关视图")), fix, "WARN")
    status["oracle_metric_error_count"] = float(len(errors))
    status["oracle_db_instance_count"] = 1.0 if db_rows else 0.0
    status["oracle_collect_success"] = 1.0
    status["oracle_last_error_code"] = 0.0
    log.event("DEBUG", "db.collect_done", note=u"实例 %s 采集成功：%d 行指标，%d 段查询失败" % (
        label, len(db_rows), int(status.get("oracle_metric_error_count", 0.0))), target=label, rows=len(db_rows), status=status)
    return db_rows, status


def collect_database(target, cfg, log, ctx, port, connect_host, listener_info, run_user):
    """本进程目标的数据库指标，返回 (rows, db_results)。rows 含数据库指标行和采集状态行。

    数据库指标不依赖进程列表里是否有本地监听器：自己就是数据库监听器（或配置了服务名 / 实例名、
    是实例进程）时用自己的信息连库；自己是 ASM / SCAN 监听器时，回退到本机上承担数据库实例的
    其他监听器。数据库指标行和状态行的维度按「承担该实例的监听器」记，不管由哪一轮进程组采到都一样。"""
    mode, why = db_role(target, cfg)
    log.event("DEBUG", "db.role", note=u"数据库指标：%s（%s）" % (u"采集" if mode != "off" else u"不采集", why),
              kind=target["kind"], mode=mode, reason=why)
    rows = []
    results = []
    if mode == "off":
        return rows, results
    own_dims = {"oracleInstanceId": cfg["instanceId"] or "-", "instanceName": target["name"] or "-",
                "hostIp": cfg["hostIp"] or "-", "port": str(port)}
    failed = {"oracle_ping": 0.0, "oracle_collect_success": 0.0, "oracle_last_error_code": -1.0,
              "oracle_db_instance_count": 0.0, "oracle_metric_error_count": 0.0}
    if not cfg["username"]:
        log.problem("USERNAME_MISSING", u"未填写数据库监控账号 username，未采集数据库指标",
                    u"任务参数 username/password 为空", u"在采集任务填写专用只读监控账号的 username 与 password（建议配合密钥实例 secretName）")
        if mode == "own":
            # 回退模式不在这里报失败：承担该实例的监听器那一轮会报，避免同一问题在多个监听器名下重复告警
            rows.append({"dims": own_dims, "vals": dict(failed)})
        return rows, results
    plans = []
    if mode == "own":
        targets = resolve_db_targets(target, cfg, log, listener_info, ctx["local"])
        if not targets:
            log.problem("DB_TARGET_UNRESOLVED", u"监听器 %s 上未发现可连接的数据库实例，未采集数据库指标" % target["name"],
                        u"监听器未注册非 ASM 实例（数据库实例未启动或未注册），也未配置 serviceName/instanceName",
                        u"在数据库主机执行 lsnrctl status %s 查看注册实例；或直接在采集任务填写 serviceName（如 assp）" % target["name"])
            rows.append({"dims": own_dims, "vals": dict(failed)})
            return rows, results
        plans.append({"listener": target["name"] or "-", "targets": targets, "port": port, "connect_host": connect_host})
    elif ctx["local"]:
        for item in discover_db_listeners(cfg, log, run_user):
            plan_port = choose_port({"ports": [str(number) for number in item["info"].get("tcp_ports") or []]}, cfg, log)[0]
            addresses = listener_addresses(item["info"], cfg, plan_port, log)
            targets = [{"sid": inst, "service": "", "why": u"本机监听器 %s 的注册实例" % item["name"]}
                       for inst in registered_db_instances(item["info"])]
            plans.append({"listener": item["name"], "port": plan_port, "connect_host": addresses["connect_host"], "targets": targets})
            log.event("DEBUG", "db.resolve_targets",
                      note=u"连接目标：%s（来源：本机监听器 %s 的注册实例，地址 %s:%s；%s）" % (
                          u"、".join(dbt["sid"] for dbt in targets), item["name"],
                          addresses["connect_host"] or u"-", plan_port, addresses["why"]),
                      listener=item["name"], targets=targets, why=addresses["why"])
            if not ctx.get("listener_log_base") and item["info"].get("log_base"):
                ctx["listener_log_base"] = item["info"]["log_base"]
    for plan in plans:
        plan_dims = {"oracleInstanceId": cfg["instanceId"] or "-", "instanceName": plan["listener"] or "-",
                     "hostIp": cfg["hostIp"] or "-", "port": str(plan["port"])}
        merged = {}
        status_dims = plan_dims
        for dbt in plan["targets"]:
            db_rows, db_status, status_dims = collect_db(plan_dims, target, dbt, plan["port"], cfg, log, ctx["stamps"], plan["connect_host"])
            rows.extend(db_rows)
            results.append({"target": dbt["service"] or dbt["sid"], "via": plan["listener"],
                           "ok": db_status.get("oracle_collect_success") == 1.0,
                           "code": db_status.get("oracle_last_error_code"), "rows": len(db_rows)})
            for metric in ("oracle_db_instance_count", "oracle_metric_error_count"):
                merged[metric] = merged.get(metric, 0.0) + db_status.get(metric, 0.0)
            for metric in ("oracle_ping", "oracle_collect_success"):
                value = db_status.get(metric)
                if value is not None:
                    merged[metric] = min(merged.get(metric, 1.0), value)
            code = db_status.get("oracle_last_error_code")
            if code is not None and (merged.get("oracle_last_error_code") in (None, 0.0)) and code != 0.0:
                merged["oracle_last_error_code"] = code
        if "oracle_collect_success" not in merged:
            # 一个连接目标都没解析出来：明确报失败，不输出"正常"状态
            merged.update(dict(failed))
        else:
            merged.setdefault("oracle_last_error_code", 0.0)
        rows.append({"dims": dict(status_dims), "vals": merged})
    return rows, results


def collect_target(target, cfg, log, ctx):
    """采集一个进程目标：监听器取 lsnrctl 与实际监听地址 -> 端口探测 -> 监听器指标 -> 数据库指标。"""
    port, port_source = choose_port(target, cfg, log)
    name = cfg["instanceName"] or target["name"] or cfg["sid"] or "-"
    base_dims = {"oracleInstanceId": cfg["instanceId"] or "-", "instanceName": name, "hostIp": cfg["hostIp"] or "-", "port": str(port)}
    is_listener = target["kind"].startswith("listener")
    manual_address = bool(cfg["hostIp"]) and cfg["hostIp"] != cfg["instanceIp"]
    begin_note = u"目标 %s（%s），端口 %s（%s）" % (name, KIND_LABEL.get(target["kind"], target["kind"]), port, port_source)
    if manual_address:
        begin_note += u"；任务指定的连接地址 %s" % cfg["hostIp"]
    log.event("DEBUG", "target.begin", note=begin_note, kind=target["kind"], name=name, exe=target["exe"],
              user=target["user"], process_ports=target["ports"], port=port, port_source=port_source,
              classify=target["why"], cmdline=target["cmdline"], cwd=target["cwd"], home=target["home"],
              base=target["base"], host_ip=cfg["hostIp"], instance_ip=cfg["instanceIp"])
    rows = []
    run_user = effective_user(target, cfg, log)
    local = ctx["local"]
    # 1) 监听器：先取 lsnrctl，拿到它实际监听的地址（可能不在实例主机 IP 上）
    listener_info = {"available": False, "up": False, "uptime": None, "tcp_ports": [], "endpoints": [],
                     "log_base": "", "instances": [], "errors": []}
    listener_count = None
    if is_listener and local:
        listeners, _pmon = proc_scan(log)
        listener_count = sum(number for listener_name, number in listeners.items()
                             if listener_name.lower() == target["name"].lower())
        listener_info = listener_status(target, cfg, log, run_user)
        if listener_info.get("log_base"):
            ctx["listener_log_base"] = listener_info["log_base"]
    addresses = {"connect_host": cfg["hostIp"], "probe_hosts": {}, "why": u""}
    if is_listener:
        addresses = listener_addresses(listener_info, cfg, port, log)
        log.event("DEBUG", "listener.address",
                  note=u"探测与连接地址 %s:%s（%s）" % (addresses["connect_host"] or u"-", port, addresses["why"]),
                  connect_host=addresses["connect_host"], port=port, probe_hosts=addresses["probe_hosts"],
                  endpoints=listener_info.get("endpoints"), manual_override=manual_address)
    connect_host = addresses["connect_host"] or cfg["hostIp"]
    # 2) TCP 探测：每个端口按监听器实际绑定的地址探测；端口不在监听端点里时按连接地址
    probe_ports = []
    for item in target["ports"][:6]:
        if item not in probe_ports:
            probe_ports.append(item)
    if str(port) not in probe_ports:
        probe_ports.append(str(port))
    reachable = 0
    main_ok = None
    main_detail = u""
    main_probe = None
    for item in probe_ports:
        hosts = [host for host in (addresses["probe_hosts"].get(item) or [connect_host]) if host]
        tried = []
        ok = False
        for host in hosts[:3]:
            ok, detail = tcp_reachable(host, int(item), 3, log, "tcp.probe")
            tried.append(u"%s:%s" % (host, item) if ok else u"%s:%s（%s）" % (host, item, detail))
            if ok:
                break
        if not tried:
            tried = [u"连接地址为空，未做端口探测"]
        reachable += 1 if ok else 0
        if int(item) == port:
            main_ok = ok
            main_detail = u"；".join(tried)
            main_probe = hosts or [connect_host]
    if main_ok is None:
        main_ok = False
        main_detail = u"未探测到主端口"
    tcp_vals = {"oracle_port_status": 1.0 if main_ok else 0.0, "oracle_process_port_total": float(len(probe_ports)),
                "oracle_process_port_reachable": float(reachable)}
    rows.append({"dims": dict(base_dims), "vals": tcp_vals})
    if not main_ok:
        probed = u"、".join(u"%s:%s" % (host, port) for host in (main_probe or [connect_host or u"-"]))
        log.problem("PORT_UNREACHABLE", u"监听地址 %s 的 TCP 端口不可达（%s）" % (probed, main_detail),
                    u"该地址上没有监听器监听此端口，或执行节点到该地址的网络不通/被防火墙拦截",
                    u"在数据库主机执行 lsnrctl status %s 查看 Listening Endpoints 里的 HOST/PORT，确认监听器绑定的地址；"
                    u"需要指定时改任务参数「数据库地址(监听IP)」；再在执行节点执行 nc -vz %s %s 检查连通性" % (
                        target["name"] if is_listener else u"<监听名>", (main_probe or [u"<监听地址>"])[0] or u"<监听地址>", port), "WARN")
    # 3) 监听器指标
    listener_vals = {}
    if is_listener:
        if local:
            listener_vals["oracle_listener_process_count"] = float(listener_count or 0)
            if listener_info.get("available"):
                listener_vals["oracle_listener_status"] = 1.0 if listener_info["up"] else 0.0
                if listener_info["uptime"] is not None:
                    listener_vals["oracle_listener_uptime_seconds"] = float(listener_info["uptime"])
                instances = listener_info["instances"]
                services = []
                for service, _inst, _status in instances:
                    if service not in services:
                        services.append(service)
                listener_vals["oracle_listener_service_count"] = float(len(services))
                listener_vals["oracle_listener_instance_total"] = float(len(instances))
                listener_vals["oracle_listener_instance_ready"] = float(sum(1 for item in instances if item[2] == "READY"))
                listener_vals["oracle_listener_instance_not_ready"] = float(sum(1 for item in instances if item[2] != "READY"))
                for service, inst, inst_status in instances:
                    rows.append({"dims": dict(base_dims, serviceName=service or "-", dbInstance=inst or "-"),
                                 "vals": {"oracle_listener_instance_status": 1.0 if inst_status == "READY" else 0.0}})
        else:
            listener_vals["oracle_listener_process_count"] = -1.0
            listener_vals["oracle_listener_status"] = 1.0 if main_ok else 0.0
            log.event("DEBUG", "listener.remote", name=target["name"], note=u"远端模式：以 TCP 端口探测代表监听器状态，进程数/注册信息/日志不可获取")
        if listener_vals:
            rows.append({"dims": dict(base_dims), "vals": listener_vals})
    listener_state = ""
    if is_listener:
        if not local:
            listener_state = "port-up" if main_ok else "port-down"
        elif listener_info.get("available"):
            listener_state = "up" if listener_info["up"] else "down"
        else:
            listener_state = "unknown"
    # 4) 数据库指标：用承担该实例的监听器的实际监听地址连接；多轮进程组之间去重
    db_rows, db_results = collect_database(target, cfg, log, ctx, port, connect_host, listener_info, run_user)
    rows.extend(db_rows)
    ctx["results"].append({"name": name, "kind": target["kind"], "port": port, "host": connect_host or "-",
                           "listener": listener_state,
                           "port_ok": main_ok, "db": db_results})
    ctx["db_failed"] = ctx["db_failed"] or bool([item for item in db_results if not item["ok"]])
    log.event("DEBUG", "target.finish", note=u"目标 %s 结束：输出 %d 行、%d 个指标" % (name, rows and len(rows) or 0, len(set(key for row in rows for key in row["vals"]))),
              name=name, rows=len(rows), metrics=sorted(set(key for row in rows for key in row["vals"])))
    if ctx.get("target") is None:
        ctx["target"] = target
    return rows


def collect(cfg, log):
    """入口：解析进程 -> 逐目标采集 -> 日志关键字（主机级）。非 Oracle 进程返回 []。"""
    started = time.time()
    stamps = Stamps(log)
    local = is_local_host(cfg["instanceIp"], cfg, log)
    ctx = {"local": local, "stamps": stamps, "listener_log_base": "", "target": None, "results": [], "db_failed": False}
    targets = []
    items = process_items(cfg["processList"], log)
    for item in items:
        target = classify(item, log)
        log.event("DEBUG", "target.classify", note=u"进程分类：%s（%s）" % (
            KIND_LABEL.get(target["kind"], u"非 Oracle 进程") if target["kind"] != "other" else u"非 Oracle 进程", target["why"]),
            kind=target["kind"], name=target["name"] or target["sid"], why=target["why"])
        if target["kind"] != "other":
            targets.append(target)
    if not items:
        log.event("DEBUG", "target.synthetic", reason=u"processList 为空（实例无进程或参数未注入），按参数构造目标")
        targets.append({"kind": "instance", "name": cfg["instanceName"] or cfg["sid"], "sid": cfg["instanceName"] or cfg["sid"], "exe": "",
                        "cmdline": "", "pname": "", "user": cfg["runUser"], "ports": normalize_ports(cfg["portsRaw"]), "cwd": "",
                        "home": "", "base": "", "why": u"processList 为空"})
    rows = []
    seen = set()
    for target in targets:
        signature_key = "%s|%s|%s" % (target["kind"], target["name"].lower(), ",".join(target["ports"]))
        if signature_key in seen:
            log.event("DEBUG", "target.duplicate_skipped", key=signature_key)
            continue
        seen.add(signature_key)
        rows.extend(collect_target(target, cfg, log, ctx))
    if not rows:
        log.event("DEBUG", "collect.no_oracle_process", items=len(items))
        log.results, log.db_failed = [], False
        return []
    if local:
        stamp_key = "log|%s|%s" % (cfg["instanceId"], cfg["instanceIp"])
        done, age = stamps.get(stamp_key, cfg["dedupeWindowSeconds"])
        if done is not None and age is not None:
            log.event("DEBUG", "log.scan_skipped", age=age, note=u"同实例其他进程组本轮已扫描日志")
        else:
            run_user = effective_user(ctx["target"] or {"user": ""}, cfg, log)
            listener_info = {"log_base": ctx["listener_log_base"]}
            rows.extend(collect_logs(ctx["target"] or {"base": ""}, cfg, log, listener_info, run_user))
            stamps.put(stamp_key, True, log)
    emitted = set(key for row in rows for key in row["vals"])
    missing = [key for key in EXPECTED_METRICS if key not in emitted]
    log.event("DEBUG", "collect.finish", note=u"本轮结束：%d 行指标，覆盖 %d / %d 个指标，未输出 %d 个" % (
        len(rows), len(emitted), len(EXPECTED_METRICS), len(missing)),
        elapsed=round(time.time() - started, 3), rows=len(rows), metrics=len(emitted),
        missing=sorted(missing), payload=rows)
    log.summary = {"local": local, "targets": len(targets), "rows": len(rows), "metrics": len(emitted),
                   "elapsed": round(time.time() - started, 3)}
    log.results, log.db_failed = ctx["results"], ctx["db_failed"]
    return rows


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
DEBUG_NOTICE = (u"[VERDICT] 当前为 DEBUG 诊断模式：输出不是纯 JSON，平台不会入库"
                  u"（前端会报 json unmarshal data failed: invalid character 'C'）；排查完请把任务参数 logLevel 改回 ERROR。")
KIND_LABEL = {"listener": u"本地监听器", "listener_asm": u"ASM 监听器", "listener_scan": u"SCAN 监听器", "instance": u"数据库实例进程"}
LISTENER_LABEL = {"up": u"监听器运行中", "down": u"监听器未运行", "unknown": u"监听器状态不可获取",
                  "port-up": u"监听端口可达", "port-down": u"监听端口不可达"}


def verdict_lines(results):
    """一眼结论：本轮成功还是失败、哪个目标、什么错、先改什么。放在 DEBUG 输出最前面。"""
    if not results:
        return [DEBUG_NOTICE, u"[VERDICT] 当前进程不是 Oracle 进程（tnslsnr / ora_*_<SID> / oracle<SID>），本轮不输出指标。"]
    instances = [item for result in results for item in result["db"]]
    failed = [item for item in instances if not item["ok"]]
    if not instances:
        head = u"[VERDICT] 采集完成：%d 个进程目标，只输出监听器/端口指标（未采集数据库）。" % len(results)
    elif failed:
        head = u"[VERDICT] 采集失败：%d 个进程目标、%d 个数据库实例中 %d 个失败。" % (len(results), len(instances), len(failed))
    else:
        head = u"[VERDICT] 采集成功：%d 个进程目标、%d 个数据库实例全部采集成功。" % (len(results), len(instances))
    lines = [DEBUG_NOTICE, head]
    for result in results:
        parts = [u"%s（%s，%s:%s）" % (result["name"], KIND_LABEL.get(result["kind"], result["kind"]),
                                      result.get("host") or "-", result["port"])]
        if result["listener"]:
            parts.append(LISTENER_LABEL[result["listener"]])
        if result["port_ok"] is False and result["listener"] not in ("port-up", "port-down"):
            parts.append(u"端口 TCP 不可达")
        for item in result["db"]:
            via = item.get("via") or result["name"]
            where = u"" if via == result["name"] else u"，经监听器 %s" % via
            if item["ok"]:
                parts.append(u"数据库实例 %s 采集成功（%d 行指标%s）" % (item["target"], item["rows"], where))
            else:
                parts.append(u"数据库实例 %s 采集失败（%s%s）" % (item["target"], ora_code_text(item["code"]), where))
        lines.append(u"[VERDICT] " + u"；".join(parts))
    return lines


STATUS_METRIC_PREFIXES = ("oracle_collect_success", "oracle_ping", "oracle_port_status", "oracle_process_port_",
                          "oracle_last_error_code", "oracle_db_instance_count", "oracle_metric_error_count")


def _missing_reason(key, db_failed=False):
    """DEBUG 摘要里解释某个指标为什么没输出。"""
    if key.startswith("oracle_log_"):
        return u"日志：非本地执行节点、未找到日志或本轮已由同实例其他进程组输出"
    if key.startswith("oracle_listener_"):
        return u"监听器：该目标不是监听进程，或远程模式不可获取"
    if key.startswith(STATUS_METRIC_PREFIXES):
        return u"采集状态：该目标不采集数据库指标"
    if db_failed:
        return u"数据库采集失败，见 [VERDICT]/[DIAGNOSIS]"
    if key.startswith("oracle_asm_"):
        return u"ASM：v$asm_diskgroup 无数据或无权限"
    if key.startswith("oracle_tbs_"):
        return u"表空间：dba_data_files / dba_free_space 等视图无数据、被过滤或无权限（临时表空间另需 v$temp_space_header 或 gv$sort_segment）"
    return u"数据库：对应视图无数据或该目标未采集数据库指标"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=u"Oracle 数据库监控采集（sqlplus 远程/本地，多实例），输出 metric_sampler JSON 数组",
        epilog=(
            u"示例:\n"
            "  EASYOPS_COLLECTOR_instanceId=i1 EASYOPS_COLLECTOR_hostIp=10.0.0.5 %(prog)s\n"
            "  EASYOPS_COLLECTOR_processList='{\"cmdline\":\"/u01/app/19.0.0/grid/bin/tnslsnr LISTENER -inherit\",\"user\":\"grid\",\"ports\":[\"1521\"]}' \\\n"
            "  EASYOPS_COLLECTOR_username=zabbix_mon EASYOPS_COLLECTOR_password='***' EASYOPS_COLLECTOR_serviceName=assp %(prog)s\n"
            u"  EASYOPS_COLLECTOR_logLevel=DEBUG ... %(prog)s    # 逐步骤诊断 + [DIAGNOSIS]，指标在 METRICS: 之后\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=VERSION)
    parser.parse_args(argv)
    log = None
    try:
        log = DebugLog(get_param("logLevel", "ERROR"))
        log.event("DEBUG", "run.start", version=VERSION, python=sys.version.split()[0], platform=sys.platform,
                  pid=os.getpid(), euid=os.geteuid(), agent_user=current_user(), host=socket.gethostname(),
                  argv=sys.argv[1:])
        cfg = config(log)
        log.event("DEBUG", "config", params=public_config(cfg))
        if log.enabled:
            # DEBUG 输出以 COLLECT_ERROR: 开头，平台按 JSON 解析必然失败、本轮指标不入库——必须让使用者一眼看到
            log.problem("DEBUG_MODE",
                        u"任务参数 logLevel=DEBUG：stdout 以 COLLECT_ERROR: 开头，平台解析指标失败"
                        u"（json unmarshal data failed: invalid character 'C'），本轮指标不会入库",
                        u"DEBUG 诊断输出不是纯 JSON 数组——这是为了让前端任务输出直接显示诊断内容",
                        u"排查完成后把任务参数 logLevel 改回 ERROR（默认值），指标才会正常入库", "INFO")
        records = collect(cfg, log)
        emitted = set(key for row in records for key in row["vals"])
        missing = [key for key in EXPECTED_METRICS if key not in emitted]
        if log.enabled:
            # DEBUG 模式：故意按 COLLECT_ERROR: 协议输出，前端把 stdout 全文当错误正文直接展示。
            write_out("COLLECT_ERROR:\n")
            for line in verdict_lines(getattr(log, "results", [])):
                write_out(line + "\n")
            for line in log.diagnosis_lines():
                write_out(line + "\n")
            for line in log.render():
                write_out(line + "\n")
            state = getattr(log, "summary", {})
            summary = (u"[SUMMARY] version=%s python=%s agent_user=%s local=%s targets=%s records=%d metrics=%d/%d missing=%d problems=%d elapsed=%ss" % (
                VERSION, sys.version.split()[0], current_user(), state.get("local"), state.get("targets"),
                len(records), len(emitted), len(EXPECTED_METRICS), len(missing), len(log.problems), state.get("elapsed")))
            write_out(summary + "\n")
            groups = {}
            for key in missing:
                groups.setdefault(_missing_reason(key, getattr(log, "db_failed", False)), []).append(key)
            for reason in sorted(groups):
                write_out(u"[SUMMARY] 未输出 %d 项（%s）：%s\n" % (len(groups[reason]), reason, ", ".join(groups[reason])))
            write_out("METRICS:\n")
            write_out(json.dumps(records, ensure_ascii=True))
            write_out("\n")
        else:
            write_out(json.dumps(records, ensure_ascii=True, allow_nan=False))
            write_out("\n")
        return 0
    except SystemExit:
        raise
    except ConfigError as exc:
        _fatal(log, exc, fix=exc.fix)
    except Exception as exc:
        _fatal(log, exc)
    return 0


def _fatal(log, exc, fix=None):
    """顶层致命错误：COLLECT_ERROR: + traceback + 已缓冲诊断 + 处理建议；退出码保持 0（前端才能看到正文）。"""
    try:
        write_out("COLLECT_ERROR:\n")
        # 日志纪律：函数标记 + 完整 traceback（只打 str(e) 无法定位到函数与行）
        write_out("[ERROR] [main] collection aborted: %s: %s\n" % (type(exc).__name__, ascii_line(exc)))
        write_out(traceback.format_exc())
        if log is not None:
            if fix is None:
                fix = (u"把 logLevel 设为 DEBUG 重新采集并把本段输出发给开发人员；常见原因：参数非法、执行节点缺少 Python 标准库权限、"
                       u"Agent 运行环境异常。逐条核对上方 traceback 最后一个 \"File\" 行对应的函数名")
            if isinstance(exc, ConfigError):
                symptom = u"参数配置错误：%s" % exc
                cause = u"采集任务参数不满足约束"
            else:
                symptom = u"采集脚本异常终止：%s: %s" % (type(exc).__name__, exc)
                cause = u"脚本运行时错误，位置见 traceback 末行"
            log.problem("FATAL", symptom, cause, fix)
            for line in verdict_lines(getattr(log, "results", [])) if getattr(log, "results", None) else []:
                write_out(line + "\n")
            for line in log.diagnosis_lines():
                write_out(line + "\n")
            for line in log.render():
                write_out(line + "\n")
        sys.stdout.flush()
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
