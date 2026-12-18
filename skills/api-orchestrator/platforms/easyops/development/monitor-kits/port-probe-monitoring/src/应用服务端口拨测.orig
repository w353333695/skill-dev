#!/usr/local/easyops/python/bin/python
# -*- coding: utf-8 -*-
"""应用服务端口拨测：从执行节点向「IP:端口」发起 TCP 连接，检测端口能否连通及响应时间。

参数由 EASYOPS_COLLECTOR_* 环境变量提供：ip（目标地址）、port（目标端口）、timeout（超时时间，毫秒，默认 1000）。
每次输出一个数据点，维度 socket_addr = "IP:端口"，四个指标同行输出：
  socket_detect_code  拨测响应代码：操作系统连接调用的返回值，0 表示连通，其余是错误码；抛异常时为 -1
  socket_detect_msg   拨测响应信息：success / timeout / fail；地址解析异常或参数错误时是说明文字
  socket_time_cost    拨测响应耗时（毫秒）
  socket_port_state   端口状态（文本），取值见 STATE_RULES 与 readme 的对照表

为什么要有「端口状态」：连接失败时系统只给一个数字，同一个原因在不同系统上数字还不一样——
2026-12-18 实测 CPython 3.11 与 PyPy 2.7.18：超时时 connect_ex 不抛异常，直接返回 EWOULDBLOCK，
1.0.0 的超时分支因此走不到，把超时当成普通的 fail，也就分不清是超时、被拒绝还是不可达。
本脚本把错误码归成几类中文状态，在视图里直接看出不通的原因。

输出协议：正常时 stdout 只有一行 JSON 数组；无法进入采集时输出 COLLECT_ERROR: 开头的诊断正文
（监控前端直接展示），退出码始终为 0。
兼容 Python 2.7（EasyOps 执行节点）与 Python 3：不依赖 __future__ 导入，除法显式转浮点，
中文字面量一律带 u 前缀，JSON 用默认的 ASCII 转义输出。
"""
import errno
import json
import os
import socket
import sys
import time
import traceback

VERSION = "1.1.0"
PY2 = sys.version_info[0] == 2
text_type = unicode if PY2 else str           # noqa: F821（py3 没有这个名字，条件表达式不会求值到它）
DEFAULT_TIMEOUT_MS = 1000

# 端口状态的取值。正常以外的每一类对应一种「不通的原因」；readme 里有每类的常见原因和排查建议。
STATE_OK = u"正常"
STATE_TIMEOUT = u"连接超时"
STATE_REFUSED = u"连接被拒绝"
STATE_HOST_UNREACHABLE = u"主机不可达"
STATE_NET_UNREACHABLE = u"网络不可达"
STATE_RESET = u"连接被重置"
STATE_DNS = u"域名解析失败"
STATE_INVALID = u"参数错误"
OTHER_STATE = u"其他错误(%s)"

# 错误码 → 端口状态。只写错误名，数值在运行时从当前系统的 errno / socket 模块取（Linux 的 errno 与
# Windows 的 WSAE* 都认），不在脚本里写死数字：同名错误在不同系统上数值不同。
#   超时：带超时的 connect_ex 在超时后返回 EWOULDBLOCK/EAGAIN（实测）或 EINPROGRESS，不抛 socket.timeout；
#         ETIMEDOUT 是内核重传超时，同样是「对方不应答」。
STATE_RULES = (
    (STATE_TIMEOUT, ("EWOULDBLOCK", "EAGAIN", "EINPROGRESS", "ETIMEDOUT", "WSAEWOULDBLOCK", "WSAETIMEDOUT")),
    (STATE_REFUSED, ("ECONNREFUSED", "WSAECONNREFUSED")),
    (STATE_HOST_UNREACHABLE, ("EHOSTUNREACH", "EHOSTDOWN", "WSAEHOSTUNREACH", "WSAEHOSTDOWN")),
    (STATE_NET_UNREACHABLE, ("ENETUNREACH", "ENETDOWN", "WSAENETUNREACH", "WSAENETDOWN")),
    (STATE_RESET, ("ECONNRESET", "ECONNABORTED", "ENETRESET", "WSAECONNRESET", "WSAECONNABORTED", "WSAENETRESET")),
)


def codes_named(names):
    """一组错误名在当前系统上对应的全部数值。"""
    found = set()
    for name in names:
        for module in (errno, socket):
            code = getattr(module, name, None)
            if isinstance(code, int):
                found.add(code)
    return frozenset(found)


STATE_BY_CODE = {}
for _state, _names in STATE_RULES:
    for _code in codes_named(_names):
        STATE_BY_CODE[_code] = _state
TIMEOUT_CODES = codes_named(STATE_RULES[0][1])


def to_text(value):
    """字节串按 UTF-8 解码成文本，文本原样返回（py2 不对 unicode 做 str() 隐式 ASCII 编码）。"""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except (UnicodeDecodeError, LookupError):
            return value.decode("utf-8", "replace")
    if isinstance(value, text_type):
        return value
    return text_type(value)


def error_text(error):
    """异常的可读文本。py2 的 str(异常) 遇到非 ASCII 消息会抛 UnicodeEncodeError，此时退回逐个参数转换。"""
    try:
        raw = str(error)
    except Exception:
        raw = u" ".join(to_text(item) for item in error.args) or error.__class__.__name__
    return to_text(raw)


def env(name, default):
    """读任务参数 EASYOPS_COLLECTOR_<name>；空值写法（null / none / undefined 等）按缺省处理。"""
    value = os.environ.get("EASYOPS_COLLECTOR_" + name)
    if value is None:
        return default
    value = to_text(value).strip()
    if value.lower() in ("", "null", "none", "undefined", "<nil>"):
        return default
    return value


def read_params():
    """读取并校验任务参数。

    返回 (host, port, timeout_ms, problem)。problem 为 None 时参数可用，此时 port 是整数；
    否则 problem 是给「拨测响应信息」的说明文字，port 可能还是原始文本（只用于维度展示）。
    动态参数没被平台替换时（值还是 $.ip / $.port）也算参数错误，不能拿去连接。
    """
    host = env("ip", u"")
    port = env("port", u"")
    timeout_text = env("timeout", u"1000")
    timeout_ms = DEFAULT_TIMEOUT_MS
    if host == "" or host.startswith("$."):
        return host, port, timeout_ms, u"参数错误：ip 没有取到值（%s），请在采集任务里填写目标 IP，或检查实例的 ip 属性" % (host or u"空")
    if port == "" or port.startswith("$."):
        return host, port, timeout_ms, u"参数错误：port 没有取到值（%s），请在采集任务里填写目标端口，或检查实例的 port 属性" % (port or u"空")
    try:
        port_number = int(port)
    except ValueError:
        return host, port, timeout_ms, u"参数错误：port「%s」不是整数" % port
    if not 0 < port_number <= 65535:
        return host, port, timeout_ms, u"参数错误：port「%s」不在 1-65535 范围内" % port
    try:
        timeout_ms = int(timeout_text)
    except ValueError:
        return host, port_number, timeout_ms, u"参数错误：timeout「%s」不是整数（单位毫秒）" % timeout_text
    if timeout_ms <= 0:
        return host, port_number, timeout_ms, u"参数错误：timeout「%s」必须大于 0（单位毫秒）" % timeout_text
    return host, port_number, timeout_ms, None


def probe(host, port, timeout_ms):
    """发起一次 TCP 连接，把结果翻译成指标。返回 {"code", "message", "state", "cost"}。

    地址里带冒号按 IPv6 处理，其余按 IPv4 或主机名处理（与 1.0.0 相同；主机名只解析 IPv4）。
    connect_ex 失败时多数情况返回错误码而不抛异常，所以返回值和异常两条路径都要翻译。
    """
    started = time.time()
    code, error, sock = None, None, None
    try:
        family = socket.AF_INET6 if u":" in host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        # 超时时间按毫秒精确换算。1.0.0 四舍五入到 0.1 秒，填 40 毫秒会变成 0（非阻塞），每次都判成失败。
        sock.settimeout(timeout_ms / 1000.0)
        code = sock.connect_ex((host, port))
    except Exception as exc:          # 地址解析失败、地址格式非法等：connect_ex 对这类输入是抛异常的
        error = exc
    finally:
        if sock is not None:
            try:
                sock.close()         # 释放套接字；关闭失败不影响已经拿到的连接结果
            except Exception:
                pass
    cost = round((time.time() - started) * 1000, 2)
    return describe(code, error, cost)


def describe(code, error, cost):
    """连接结果 → 拨测响应代码、拨测响应信息、端口状态。"""
    if error is not None:
        number = getattr(error, "errno", None)       # 系统错误码；不是整数（或没有）时按 -1 记
        if isinstance(error, socket.gaierror):
            state = STATE_DNS
        elif isinstance(error, socket.timeout):
            state = STATE_TIMEOUT
        elif isinstance(error, socket.error) and number in STATE_BY_CODE:
            state = STATE_BY_CODE[number]
        else:
            state = OTHER_STATE % (number if isinstance(number, int) else -1)
        message = u"timeout" if state == STATE_TIMEOUT else error_text(error)
        return {"code": -1, "message": message, "state": state, "cost": cost}
    if code == 0:
        return {"code": 0, "message": u"success", "state": STATE_OK, "cost": cost}
    state = STATE_BY_CODE.get(code)
    if state is None:
        return {"code": code, "message": u"fail", "state": OTHER_STATE % code, "cost": cost}
    message = u"timeout" if code in TIMEOUT_CODES else u"fail"
    return {"code": code, "message": message, "state": state, "cost": cost}


def collect():
    """一次采集：返回平台约定的数据点 {"dims": {...}, "vals": {...}}。参数错误也输出数据点，状态为「参数错误」。"""
    host, port, timeout_ms, problem = read_params()
    if problem is None:
        result = probe(host, port, timeout_ms)
    else:
        result = {"code": -1, "message": problem, "state": STATE_INVALID, "cost": 0}
    return {
        "dims": {"socket_addr": u"%s:%s" % (host, port)},
        "vals": {
            "socket_detect_msg": result["message"],
            "socket_detect_code": result["code"],
            "socket_time_cost": result["cost"],
            "socket_port_state": result["state"],
        },
    }


def write_out(text):
    """写 stdout：py2 写 UTF-8 字节串，py3 写 str。"""
    if PY2:
        text = text.encode("utf-8")
    sys.stdout.write(text)
    sys.stdout.flush()


def main():
    try:
        record = collect()
        line = json.dumps([record], ensure_ascii=True, allow_nan=False)
    except Exception:
        # 无法进入采集：按平台协议把错误正文写到 stdout，监控前端直接展示；不用非零退出码代替错误正文
        write_out(u"COLLECT_ERROR: [main] 端口拨测采集失败\n" + to_text(traceback.format_exc()) + u"\n")
    else:
        write_out(line + u"\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
