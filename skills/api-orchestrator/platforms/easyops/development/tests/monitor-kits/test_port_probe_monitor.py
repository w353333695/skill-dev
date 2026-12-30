# -*- coding: utf-8 -*-
"""应用服务端口拨测 1.1.1 回归：端口状态文本指标、连接结果翻译、参数错误、真实回环连接、
COLLECT_ERROR 输出协议、指标定义、源码规则、ZIP 结构，以及真实 Python 2.7 回放。

全部离线：只连自己的回环地址；超时、不可达、解析失败这些在回环上造不出来的场景用桩，
桩的返回值取自 2026-12-18 的实测（CPython 3.11.2 与 PyPy 2.7.18，Linux）：
  成功 0；被拒绝 ECONNREFUSED；超时不抛异常、connect_ex 直接返回 EWOULDBLOCK；
  域名解析失败 / 地址非法抛 gaierror（errno -2）。

运行（任意目录）:
  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \\
      -s skills/api-orchestrator/platforms/easyops/development/tests/monitor-kits -p 'test_port_probe_monitor.py'
  可选：KIT_TEST_PYTHON=/path/to/pypy（真实 Python 2.7）把采集脚本放到 py2 下跑同一套回放；
  未设置时 py2 回放用例跳过而不是失败。
"""
import contextlib
import errno
import importlib.util
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parents[2]          # .../platforms/easyops/development
REPO_ROOT = BASE.parents[4]
KIT = BASE / "monitor-kits/port-probe-monitoring"
SCRIPT_ORIG = KIT / "src/应用服务端口拨测.orig"
SCRIPT_PY = KIT / "src/应用服务端口拨测.py"
VALIDATOR = BASE / "scripts/validate_monitor_kit.py"
BUILD = BASE / "scripts/build_port_probe_monitor_kit.py"
HUB_ZIP = BASE.parent / "hub/monitor-kits/监控套件_应用服务端口拨测_1.1.1.zip"
PYTHON2 = os.environ.get("KIT_TEST_PYTHON") or ""
VERSION = "1.1.1"
KIT_NAME = "应用服务端口拨测"
DEVICE = "192.0.2.10"                                # RFC 5737 文档地址，只用来拼参数，不连接

OK, TIMEOUT, REFUSED = "正常", "连接超时", "连接被拒绝"
HOST_UNREACHABLE, NET_UNREACHABLE, RESET = "主机不可达", "网络不可达", "连接被重置"
DNS, INVALID = "域名解析失败", "参数错误"
VAL_KEYS = ("socket_detect_msg", "socket_detect_code", "socket_time_cost", "socket_port_state")

# 1.0.0 导出包里原有的三条指标定义（名称、显示名、类型都不许变——已有的看板和告警引用它们）
LEGACY_ALIASES = [
    ("socket_detect_code", "拨测响应代码", "double"),
    ("socket_detect_msg", "拨测响应信息", "string"),
    ("socket_time_cost", "拨测响应耗时", "double"),
]


def load_path(name, path):
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def module():
    """把采集脚本执行到一个独立命名空间里（不触发 __main__）。"""
    sys.dont_write_bytecode = True
    namespace = {"__name__": "port_probe_test"}
    exec(compile(SCRIPT_ORIG.read_bytes(), str(SCRIPT_ORIG), "exec"), namespace)
    return namespace


class FakeSocket(object):
    """socket.socket 的替身：记录超时时间和目标地址，按设定返回错误码或抛异常。"""

    def __init__(self, result=0, error=None, family=None):
        self.result, self.error, self.family = result, error, family
        self.timeout = self.address = self.closed = None

    def settimeout(self, value):
        self.timeout = value

    def connect_ex(self, address):
        self.address = address
        if self.error is not None:
            raise self.error
        return self.result

    def close(self):
        self.closed = True


def patched_socket(result=0, error=None):
    """替换 socket.socket，返回 (patcher, 替身)。"""
    fake = FakeSocket(result, error)
    seen = []

    def factory(family, kind):
        fake.family, fake.kind = family, kind
        seen.append(fake)
        return fake
    return mock.patch.object(socket, "socket", side_effect=factory), fake


def collect_with(result=0, error=None, **params):
    """用桩跑一次 collect()，返回 (数据点, 替身)。"""
    namespace = module()
    patcher, fake = patched_socket(result, error)
    values = {"ip": DEVICE, "port": "8080", "timeout": "1000"}
    values.update(params)
    with patcher, mock.patch.dict(os.environ, {"EASYOPS_COLLECTOR_" + key: value for key, value in values.items()},
                                  clear=True):
        return namespace["collect"](), fake


@contextlib.contextmanager
def listening_socket(address="127.0.0.1", family=socket.AF_INET):
    server = socket.socket(family, socket.SOCK_STREAM)
    server.bind((address, 0))
    server.listen(1)
    try:
        yield server.getsockname()[1]
    finally:
        server.close()


def refused_port():
    """取一个刚释放、没人监听的回环端口。"""
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    port = holder.getsockname()[1]
    holder.close()
    return port


def run_script(interpreter, **params):
    """把采集脚本当平台那样作为子进程运行（参数走环境变量）。"""
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
    env.update({"EASYOPS_COLLECTOR_" + key: str(value) for key, value in params.items()})
    return subprocess.run([interpreter, str(SCRIPT_PY)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=120)


def points(stdout_text):
    rows = json.loads(stdout_text)
    assert len(rows) == 1, rows
    return rows[0]


class StateRules(unittest.TestCase):
    def test_linux_error_codes_map_to_states(self):
        table = module()["STATE_BY_CODE"]
        expected = {
            TIMEOUT: ("EWOULDBLOCK", "EAGAIN", "EINPROGRESS", "ETIMEDOUT"),
            REFUSED: ("ECONNREFUSED",),
            HOST_UNREACHABLE: ("EHOSTUNREACH", "EHOSTDOWN"),
            NET_UNREACHABLE: ("ENETUNREACH", "ENETDOWN"),
            RESET: ("ECONNRESET", "ECONNABORTED", "ENETRESET"),
        }
        for state, names in expected.items():
            for name in names:
                self.assertEqual(table[getattr(errno, name)], state, name)

    def test_values_are_text_and_distinct(self):
        namespace = module()
        states = [namespace[name] for name in ("STATE_OK", "STATE_TIMEOUT", "STATE_REFUSED", "STATE_HOST_UNREACHABLE",
                                               "STATE_NET_UNREACHABLE", "STATE_RESET", "STATE_DNS", "STATE_INVALID")]
        self.assertEqual(len(set(states)), len(states))
        for state in states:
            self.assertIsInstance(state, str)
            self.assertTrue(state)

    def test_describe_returned_codes(self):
        describe = module()["describe"]
        self.assertEqual(describe(0, None, 0.5), {"code": 0, "message": "success", "state": OK, "cost": 0.5})
        for code in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EINPROGRESS, errno.ETIMEDOUT):
            self.assertEqual(describe(code, None, 1001.0),
                             {"code": code, "message": "timeout", "state": TIMEOUT, "cost": 1001.0}, code)
        refused = describe(errno.ECONNREFUSED, None, 0.2)
        self.assertEqual((refused["code"], refused["message"], refused["state"]), (errno.ECONNREFUSED, "fail", REFUSED))
        self.assertEqual(describe(errno.EHOSTUNREACH, None, 0)["state"], HOST_UNREACHABLE)
        self.assertEqual(describe(errno.ENETUNREACH, None, 0)["state"], NET_UNREACHABLE)
        self.assertEqual(describe(errno.ECONNRESET, None, 0)["state"], RESET)
        other = describe(9999, None, 0)
        self.assertEqual((other["code"], other["message"], other["state"]), (9999, "fail", "其他错误(9999)"))

    def test_describe_exceptions(self):
        describe = module()["describe"]
        dns = describe(None, socket.gaierror(-2, "Name or service not known"), 3.0)
        self.assertEqual((dns["code"], dns["state"]), (-1, DNS))
        self.assertIn("Name or service not known", dns["message"])
        timed_out = describe(None, socket.timeout("timed out"), 1001.0)
        self.assertEqual((timed_out["code"], timed_out["message"], timed_out["state"]), (-1, "timeout", TIMEOUT))
        unreachable = describe(None, socket.error(errno.ENETUNREACH, "Network is unreachable"), 0)
        self.assertEqual((unreachable["code"], unreachable["state"]), (-1, NET_UNREACHABLE))
        self.assertIn("Network is unreachable", unreachable["message"])
        unknown = describe(None, ValueError("bad address"), 0)
        self.assertEqual((unknown["code"], unknown["state"]), (-1, "其他错误(-1)"))
        self.assertEqual(unknown["message"], "bad address")

    def test_describe_error_with_number_keeps_number(self):
        namespace = module()
        error = RuntimeError(4321)                    # 有数字 errno 之类的属性但不属于系统错误
        error.errno = 4321
        self.assertEqual(namespace["describe"](None, error, 0)["state"], "其他错误(4321)")

    def test_read_params_rejects_unusable_values(self):
        read_params = module()["read_params"]
        cases = {
            ("", "80", "1000"): u"ip 没有取到值",
            ("$.ip", "80", "1000"): u"ip 没有取到值",
            (DEVICE, "", "1000"): u"port 没有取到值",
            (DEVICE, "$.port", "1000"): u"port 没有取到值",
            (DEVICE, "abc", "1000"): u"port「abc」不是整数",
            (DEVICE, "0", "1000"): u"port「0」不在 1-65535",
            (DEVICE, "65536", "1000"): u"port「65536」不在 1-65535",
            (DEVICE, "80", "abc"): u"timeout「abc」不是整数",
            (DEVICE, "80", "0"): u"timeout「0」必须大于 0",
            (DEVICE, "80", "-5"): u"timeout「-5」必须大于 0",
        }
        for (ip, port, timeout), fragment in cases.items():
            with mock.patch.dict(os.environ, {"EASYOPS_COLLECTOR_ip": ip, "EASYOPS_COLLECTOR_port": port,
                                              "EASYOPS_COLLECTOR_timeout": timeout}, clear=True):
                host, port_value, timeout_ms, problem = read_params()
            self.assertIsNotNone(problem, (ip, port, timeout))
            self.assertIn(fragment, problem, (ip, port, timeout))
            self.assertTrue(problem.startswith(u"参数错误"), problem)

    def test_read_params_accepts_values(self):
        read_params = module()["read_params"]
        cases = [((DEVICE, "8080", "1500"), (DEVICE, 8080, 1500)),
                 ((DEVICE, " 443 ", "2000"), (DEVICE, 443, 2000)),
                 ((DEVICE, "80", None), (DEVICE, 80, 1000)),          # 不传 timeout 用默认 1000
                 ((DEVICE, "80", "null"), (DEVICE, 80, 1000)),        # 空值写法按缺省处理
                 ((DEVICE, "80", "none"), (DEVICE, 80, 1000))]
        for (ip, port, timeout), expected in cases:
            env = {"EASYOPS_COLLECTOR_ip": ip}
            if port is not None:
                env["EASYOPS_COLLECTOR_port"] = port
            if timeout is not None:
                env["EASYOPS_COLLECTOR_timeout"] = timeout
            with mock.patch.dict(os.environ, env, clear=True):
                host, port_value, timeout_ms, problem = read_params()
            self.assertIsNone(problem, (port, timeout))
            self.assertEqual((host, port_value, timeout_ms), expected, (port, timeout))


class CollectWithStub(unittest.TestCase):
    def test_success_outputs_four_metrics_on_one_point(self):
        point, fake = collect_with(0)
        self.assertEqual(fake.address, (DEVICE, 8080))
        self.assertEqual(fake.family, socket.AF_INET)
        self.assertTrue(fake.closed)
        self.assertEqual(point["dims"], {"socket_addr": DEVICE + ":8080"})
        self.assertEqual(tuple(point["vals"]), VAL_KEYS)
        self.assertEqual(point["vals"]["socket_detect_msg"], "success")
        self.assertEqual(point["vals"]["socket_detect_code"], 0)
        self.assertEqual(point["vals"]["socket_port_state"], OK)
        self.assertIsInstance(point["vals"]["socket_time_cost"], float)
        texts = [key for key, value in point["vals"].items() if isinstance(value, str)]
        self.assertEqual(texts, ["socket_detect_msg", "socket_port_state"])

    def test_timeout_code_becomes_timeout_state(self):
        for code in (errno.EWOULDBLOCK, errno.EINPROGRESS):
            point, _ = collect_with(code)
            self.assertEqual(point["vals"]["socket_detect_msg"], "timeout", code)
            self.assertEqual(point["vals"]["socket_detect_code"], code)
            self.assertEqual(point["vals"]["socket_port_state"], TIMEOUT, code)

    def test_refused_and_unreachable(self):
        point, _ = collect_with(errno.ECONNREFUSED)
        self.assertEqual((point["vals"]["socket_detect_msg"], point["vals"]["socket_port_state"]), ("fail", REFUSED))
        for code, state in ((errno.EHOSTUNREACH, HOST_UNREACHABLE), (errno.ENETUNREACH, NET_UNREACHABLE),
                            (errno.ECONNRESET, RESET)):
            point, _ = collect_with(code)
            self.assertEqual((point["vals"]["socket_detect_msg"], point["vals"]["socket_port_state"]), ("fail", state), code)

    def test_dns_failure_exception(self):
        point, _ = collect_with(error=socket.gaierror(-2, "Name or service not known"))
        self.assertEqual(point["vals"]["socket_detect_code"], -1)
        self.assertEqual(point["vals"]["socket_port_state"], DNS)

    def test_timeout_exception(self):
        point, _ = collect_with(error=socket.timeout("timed out"))
        self.assertEqual((point["vals"]["socket_detect_msg"], point["vals"]["socket_port_state"]), ("timeout", TIMEOUT))

    def test_parameter_error_still_outputs_a_point(self):
        for key, (value, fragment) in {"port": ("abc", u"port「abc」不是整数"), "ip": ("$.ip", u"ip 没有取到值"),
                                       "timeout": ("0", u"timeout「0」必须大于 0")}.items():
            point, fake = collect_with(**{key: value})
            self.assertIsNone(fake.address, "参数错误时不应发起连接")
            self.assertEqual(point["vals"]["socket_detect_code"], -1)
            self.assertEqual(point["vals"]["socket_time_cost"], 0)
            self.assertEqual(point["vals"]["socket_port_state"], INVALID)
            self.assertIn(fragment, point["vals"]["socket_detect_msg"])
            self.assertEqual(tuple(point["vals"]), VAL_KEYS)

    def test_timeout_is_exact_milliseconds(self):
        _, fake = collect_with(timeout="40")
        self.assertAlmostEqual(fake.timeout, 0.04)      # 1.0.0 四舍五入到 0.1 秒，40 毫秒会变成 0（非阻塞）
        _, fake = collect_with(timeout="1234")
        self.assertAlmostEqual(fake.timeout, 1.234)
        _, fake = collect_with()                        # 不传 timeout 用默认 1000
        self.assertAlmostEqual(fake.timeout, 1.0)

    def test_ipv6_literal_uses_inet6(self):
        _, fake = collect_with(ip="2001:db8::1")
        self.assertEqual(fake.family, socket.AF_INET6)
        self.assertEqual(fake.address, ("2001:db8::1", 8080))

    def test_collect_error_protocol(self):
        namespace = module()

        def boom():
            raise RuntimeError("internal failure for test")
        namespace["read_params"] = boom
        stream = io.StringIO()
        with mock.patch.object(sys, "stdout", stream):
            code = namespace["main"]()
        out = stream.getvalue()
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("COLLECT_ERROR: [main] 端口拨测采集失败\n"), out)
        self.assertIn("RuntimeError: internal failure for test", out)
        self.assertIn("in boom", out)


def env_for(ip, port, timeout="2000"):
    return {"EASYOPS_COLLECTOR_ip": ip, "EASYOPS_COLLECTOR_port": str(port), "EASYOPS_COLLECTOR_timeout": str(timeout)}


def ipv6_listener():
    """在 ::1 上监听；本机没有 IPv6 时抛 socket.error，由用例跳过。"""
    server = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    server.bind(("::1", 0))
    server.listen(1)
    return server, server.getsockname()[1]


class RealLoopback(unittest.TestCase):
    """只连自己的回环地址。"""

    def test_success_then_refused(self):
        namespace = module()
        with listening_socket() as port:
            with mock.patch.dict(os.environ, env_for("127.0.0.1", port), clear=True):
                point = namespace["collect"]()
        self.assertEqual((point["vals"]["socket_detect_code"], point["vals"]["socket_detect_msg"],
                          point["vals"]["socket_port_state"]), (0, "success", OK))
        self.assertGreaterEqual(point["vals"]["socket_time_cost"], 0)

        for _ in range(5):                             # 刚释放的端口极小概率被别的进程占用，占用就换一个
            port = refused_port()
            with mock.patch.dict(os.environ, env_for("127.0.0.1", port), clear=True):
                point = namespace["collect"]()
            if point["vals"]["socket_detect_code"] != 0:
                break
        self.assertEqual((point["vals"]["socket_detect_code"], point["vals"]["socket_detect_msg"],
                          point["vals"]["socket_port_state"]), (errno.ECONNREFUSED, "fail", REFUSED))

    def test_ipv6_literal_and_hostname(self):
        """readme 声明支持 IPv6 地址拨测；主机名按 IPv4 解析。"""
        namespace = module()
        try:
            server, port = ipv6_listener()
        except socket.error as exc:
            self.skipTest("本机不能监听 ::1，IPv6 分支只有桩覆盖：%s" % exc)
        try:
            with mock.patch.dict(os.environ, env_for("::1", port), clear=True):
                point = namespace["collect"]()
            self.assertEqual((point["vals"]["socket_detect_code"], point["vals"]["socket_port_state"]), (0, OK))
            self.assertEqual(point["dims"], {"socket_addr": "::1:%d" % port})
        finally:
            server.close()
        with mock.patch.dict(os.environ, env_for("::1", port), clear=True):      # 监听已关：同一个地址应是被拒绝
            point = namespace["collect"]()
        self.assertEqual((point["vals"]["socket_detect_code"], point["vals"]["socket_port_state"]),
                         (errno.ECONNREFUSED, REFUSED))
        with listening_socket() as port, mock.patch.dict(os.environ, env_for("localhost", port), clear=True):
            point = namespace["collect"]()
        self.assertEqual((point["vals"]["socket_detect_code"], point["vals"]["socket_detect_msg"],
                          point["vals"]["socket_port_state"]), (0, "success", OK))
        self.assertEqual(point["dims"], {"socket_addr": "localhost:%d" % port})

    def test_script_as_process_prints_one_json_line(self):
        with listening_socket() as port:
            result = run_script(sys.executable, ip="127.0.0.1", port=port, timeout=2000)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(result.stdout.count(b"\n"), 1)
        point = points(result.stdout.decode("ascii"))
        self.assertEqual(point["vals"]["socket_port_state"], OK)
        self.assertEqual(tuple(point["vals"]), VAL_KEYS)

    def test_bad_parameter_as_process_does_not_crash(self):
        result = run_script(sys.executable, ip="127.0.0.1", port="not-a-port")
        self.assertEqual(result.returncode, 0, result.stderr)      # 1.0.0 在这里抛 ValueError 退出码 1，前端没有错误正文
        self.assertEqual(result.stderr, b"")
        point = points(result.stdout.decode("ascii"))
        self.assertEqual(point["vals"]["socket_port_state"], INVALID)
        self.assertEqual(point["dims"], {"socket_addr": "127.0.0.1:not-a-port"})
        self.assertTrue(all(ord(char) < 128 for char in result.stdout.decode("ascii")))   # 默认 ASCII 转义


@unittest.skipUnless(PYTHON2, "未设置 KIT_TEST_PYTHON：跳过真实 Python 2.7 回放")
class RealPython2(unittest.TestCase):
    """采集脚本放到真实 Python 2.7 解释器下跑。"""

    DRIVER = (
        "import json, sys\n"
        "ns = {'__name__': 'port_probe_driver'}\n"
        "exec(compile(open(sys.argv[1], 'rb').read(), sys.argv[1], 'exec'), ns)\n"
        "errno_mod = ns['errno']\n"
        "socket_mod = ns['socket']\n"
        "rows = [ns['describe'](code, None, 1.5) for code in (0, errno_mod.EWOULDBLOCK, errno_mod.EINPROGRESS, "
        "errno_mod.ECONNREFUSED, errno_mod.EHOSTUNREACH, errno_mod.ENETUNREACH, errno_mod.ECONNRESET, 9999)]\n"
        "rows.append(ns['describe'](None, socket_mod.gaierror(-2, 'Name or service not known'), 2.0))\n"
        "rows.append(ns['describe'](None, socket_mod.timeout('timed out'), 2.0))\n"
        "env = {'EASYOPS_COLLECTOR_ip': '192.0.2.10', 'EASYOPS_COLLECTOR_port': 'abc'}\n"
        "os_mod = ns['os']\n"
        "os_mod.environ.clear()\n"
        "os_mod.environ.update(env)\n"
        "rows.append(ns['read_params']())\n"
        "sys.stdout.write(json.dumps(rows))\n"
    )

    def run_python2(self, argv):
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([PYTHON2] + argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240)

    def test_describe_and_params_under_python2(self):
        result = self.run_python2(["-c", self.DRIVER, str(SCRIPT_PY)])
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout.decode("ascii"))
        states = [row["state"] for row in rows[:8]]
        self.assertEqual(states, [OK, TIMEOUT, TIMEOUT, REFUSED, HOST_UNREACHABLE, NET_UNREACHABLE, RESET, "其他错误(9999)"])
        self.assertEqual([row["code"] for row in rows[:8]], [0, 11, 115, 111, 113, 101, 104, 9999])
        self.assertEqual((rows[8]["state"], rows[9]["message"], rows[9]["state"]), (DNS, "timeout", TIMEOUT))
        self.assertEqual(rows[10][3], u"参数错误：port「abc」不是整数")

    def test_real_connect_under_python2(self):
        with listening_socket() as port:
            env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1",
                   "EASYOPS_COLLECTOR_ip": "127.0.0.1", "EASYOPS_COLLECTOR_port": str(port),
                   "EASYOPS_COLLECTOR_timeout": "2000"}
            result = subprocess.run([PYTHON2, str(SCRIPT_PY)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=240)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        point = points(result.stdout.decode("ascii"))
        self.assertEqual((point["vals"]["socket_detect_code"], point["vals"]["socket_port_state"]), (0, OK))
        self.assertTrue(all(ord(char) < 128 for char in result.stdout.decode("ascii")))

    def test_ipv6_and_hostname_under_python2(self):
        try:
            server, port = ipv6_listener()
        except socket.error as exc:
            self.skipTest("本机不能监听 ::1，IPv6 分支只有桩覆盖：%s" % exc)
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            env.update(env_for("::1", port))
            result = subprocess.run([PYTHON2, str(SCRIPT_PY)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=240)
        finally:
            server.close()
        self.assertEqual(result.returncode, 0, result.stderr)
        point = points(result.stdout.decode("ascii"))
        self.assertEqual((point["vals"]["socket_detect_code"], point["vals"]["socket_port_state"]), (0, OK))
        with listening_socket() as port:
            env.update(env_for("localhost", port))
            result = subprocess.run([PYTHON2, str(SCRIPT_PY)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=240)
        self.assertEqual(result.returncode, 0, result.stderr)
        point = points(result.stdout.decode("ascii"))
        self.assertEqual((point["vals"]["socket_detect_code"], point["vals"]["socket_port_state"]), (0, OK))

    def test_parameter_error_under_python2(self):
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1",
               "EASYOPS_COLLECTOR_ip": "127.0.0.1", "EASYOPS_COLLECTOR_port": "not-a-port"}
        result = subprocess.run([PYTHON2, str(SCRIPT_PY)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        point = points(result.stdout.decode("ascii"))
        self.assertEqual(point["vals"]["socket_port_state"], INVALID)
        self.assertIn(u"不是整数", point["vals"]["socket_detect_msg"])    # py2 下中文消息不炸、不被二次转义


class Definitions(unittest.TestCase):
    def setUp(self):
        self.origins = json.loads((KIT / "origin_metric.json").read_text(encoding="utf-8"))
        self.aliases = json.loads((KIT / "alias_metric.json").read_text(encoding="utf-8"))
        self.sets = json.loads((KIT / "metric_set.json").read_text(encoding="utf-8"))

    def test_legacy_metrics_unchanged(self):
        by_name = {row["name"]: row for row in self.aliases}
        for name, display, data_type in LEGACY_ALIASES:
            self.assertEqual((by_name[name]["displayName"], by_name[name]["dataType"]), (display, data_type), name)
        self.assertEqual([row["key"] for row in self.origins][:3],
                         ["socket_time_cost", "socket_detect_msg", "socket_detect_code"])

    def test_port_state_is_a_text_metric_next_to_the_code(self):
        self.assertEqual(len(self.origins), 4)
        self.assertEqual(len(self.aliases), 4)
        origin = {row["key"]: row for row in self.origins}["socket_port_state"]
        alias = {row["name"]: row for row in self.aliases}["socket_port_state"]
        code = {row["name"]: row for row in self.aliases}["socket_detect_code"]
        self.assertEqual((origin["dataType"], origin["metricType"], origin["instanceId"]), ("string", "gauge", ""))
        self.assertEqual(origin["agentType"], "easyops")
        self.assertEqual([tag["name"] for tag in origin["tagDefine"]], ["socket_addr"])
        self.assertEqual((alias["dataType"], alias["displayName"], alias["objectId"]), ("string", "端口状态", "SERVICE@ONEMODEL"))
        self.assertEqual((alias["type"], alias["expression"], alias["unit"]), ("normal", "", ""))
        self.assertEqual(alias["dims"], code["dims"])                    # 同维度 → 同行输出
        self.assertEqual(alias["metricSet"], code["metricSet"])
        self.assertEqual(alias["metricSet"], ["默认指标集"])
        self.assertEqual(alias["originalMetrics"], ["socket_port_state"])
        self.assertTrue(alias["description"])                            # 取值说明写在指标说明里
        for state in (OK, TIMEOUT, REFUSED, HOST_UNREACHABLE, NET_UNREACHABLE, RESET, DNS, INVALID):
            self.assertIn(state, alias["description"], state)

    def test_display_names_unique_and_references_closed(self):
        displays = [row["displayName"] for row in self.aliases]
        self.assertEqual(len(set(displays)), len(displays))
        keys = {row["key"] for row in self.origins}
        set_names = {row["name"] for row in self.sets}
        for row in self.aliases:
            self.assertTrue(set(row["originalMetrics"]) <= keys, row["name"])
            self.assertTrue(set(row["metricSet"]) <= set_names, row["name"])


class ScriptRules(unittest.TestCase):
    def test_py_is_a_copy_of_orig(self):
        self.assertTrue(SCRIPT_PY.exists(), "先运行 build_port_probe_monitor_kit.py --sync-only")
        self.assertEqual(SCRIPT_PY.read_bytes(), SCRIPT_ORIG.read_bytes())

    def test_banned_constructs_absent(self):
        text = SCRIPT_ORIG.read_text(encoding="utf-8")
        for token in ("ensure_ascii=False", "logging.FileHandler", "debugLogPath", ".debug.log"):
            self.assertNotIn(token, text, token)
        self.assertIsNone(__import__("re").search(r"(?m)^\s*from\s+__future__\s+import\b", text))

    def test_header_and_version(self):
        lines = SCRIPT_ORIG.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "#!/usr/local/easyops/python/bin/python")
        self.assertEqual(lines[1], "# -*- coding: utf-8 -*-")
        self.assertEqual(module()["VERSION"], VERSION)
        plugin = (KIT / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn("version: " + VERSION + "\n", plugin)
        self.assertIn("name: " + KIT_NAME + "\n", plugin)

    def test_plugin_definition(self):
        plugin = (KIT / "plugin.yaml").read_text(encoding="utf-8")
        for fragment in ("type: simple-script", "relateObjectId: SERVICE@ONEMODEL", "samplerType: metric_sampler",
                         "agentType: easyops", "defaultValue: $.ip", "defaultValue: $.port", 'defaultValue: "1000"',
                         "scriptType: python"):
            self.assertIn(fragment, plugin, fragment)
        self.assertIn("            - " + KIT_NAME + ".py", plugin)
        self.assertIn("    - ip\n    - port\n    - timeout\n", plugin)

    def test_readme_documents_every_state(self):
        text = (KIT / "readme").read_text(encoding="utf-8")
        for state in (OK, TIMEOUT, REFUSED, HOST_UNREACHABLE, NET_UNREACHABLE, RESET, DNS, INVALID, "其他错误(码)", "socket_port_state"):
            self.assertIn(state, text, state)


class Package(unittest.TestCase):
    """ZIP 结构：显式打包一次来验证，不依赖 Hub 里是否已安装。"""

    def setUp(self):
        os.makedirs(str(REPO_ROOT / "tmp"), exist_ok=True)
        self.workdir = Path(tempfile.mkdtemp(prefix="port-probe-package-", dir=str(REPO_ROOT / "tmp")))
        self.build = load_path("build_port_probe_monitor_kit", BUILD)
        self.build.sync_script()
        self.zip_path, missing = self.build.pack(self.workdir)
        self.assertEqual(missing, [])
        with zipfile.ZipFile(str(self.zip_path)) as archive:
            self.entries = archive.infolist()
            self.contents = {entry.filename: archive.read(entry.filename) for entry in self.entries if not entry.is_dir()}

    def tearDown(self):
        shutil.rmtree(str(self.workdir), ignore_errors=True)

    def test_layout_and_permissions(self):
        names = [entry.filename for entry in self.entries]
        self.assertEqual(names[:4], [KIT_NAME + "/", KIT_NAME + "/dashboard/",                 # 目录条目全部在文件之前；没有 alertRule/
                                     KIT_NAME + "/pic/", KIT_NAME + "/src/"])
        self.assertFalse([name for name in names if "alertRule" in name], names)                # 新流程的套件包不再随包带告警规则
        directories = {name for name in names if name.endswith("/")}
        for name in names:
            self.assertTrue(name.startswith(KIT_NAME + "/"), name)
            if not name.endswith("/"):
                parent = name.rsplit("/", 1)[0] + "/"
                self.assertIn(parent, directories, name)                              # 父目录有显式条目
        for entry in self.entries:
            mode = stat.S_IMODE(entry.external_attr >> 16)
            self.assertEqual(mode, 0o755 if entry.is_dir() else 0o664, entry.filename)
            self.assertEqual(entry.create_system, 3, entry.filename)
            self.assertTrue(entry.filename.isascii() or entry.flag_bits & 0x800, entry.filename)   # 中文名置 UTF-8 标志

    def test_file_list(self):
        expected = {"plugin.yaml", "package.conf.yaml", "origin_metric.json", "alias_metric.json", "metric_set.json",
                    "readme", "dashboard/概览.json", "src/" + KIT_NAME + ".py", "src/" + KIT_NAME + ".orig"}
        self.assertEqual({name[len(KIT_NAME) + 1:] for name in self.contents}, expected)
        for name in self.contents:                       # 不带模型文件、缓存、测试；模型文件会改写目标环境的 CMDB 模型
            self.assertNotIn("@ONEMODEL.json", name)
            self.assertNotIn("__pycache__", name)
            self.assertFalse(name.endswith((".pyc", ".sha256", ".part")), name)

    def test_contents_match_development_directory(self):
        for name, data in self.contents.items():
            self.assertEqual(data, (KIT / name[len(KIT_NAME) + 1:]).read_bytes(), name)
        self.assertEqual(self.contents[KIT_NAME + "/src/" + KIT_NAME + ".orig"],
                         self.contents[KIT_NAME + "/src/" + KIT_NAME + ".py"])

    def test_validator_passes_on_directory_and_zip(self):
        for target in (KIT, self.zip_path):
            result = subprocess.run([sys.executable, str(VALIDATOR), str(target)], cwd=str(self.workdir),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("(version=%s, metrics=4, metricSets=1)" % VERSION, result.stdout)

    def test_hub_package_matches_rebuild(self):
        """hub 里的成品是 2026-12-31 之前打的，多一个空的 alertRule/ 目录条目（新流程的套件包不再带）；除此之外与新构建逐条目相同。
        成品重新 --install 之后两者应逐字节一致。"""
        if not HUB_ZIP.exists():
            self.skipTest("Hub 里还没有 %s（运行 build_port_probe_monitor_kit.py --install）" % HUB_ZIP.name)
        with zipfile.ZipFile(str(HUB_ZIP)) as archive:
            hub = [(item.filename, archive.read(item.filename) if not item.filename.endswith("/") else b"")
                   for item in archive.infolist() if item.filename != KIT_NAME + "/alertRule/"]
        with zipfile.ZipFile(str(self.zip_path)) as archive:
            fresh = [(item.filename, archive.read(item.filename) if not item.filename.endswith("/") else b"") for item in archive.infolist()]
        self.assertEqual(hub, fresh)


if __name__ == "__main__":
    unittest.main()
