# -*- coding: utf-8 -*-
"""回放桩：替身 urllib2。不连接任何设备。兼容 Python 2.7 与 Python 3（Python 3 没有 urllib2，Python 2 下遮住标准库）。

- 环境变量 SVC_REPLAY_REST 指向 JSON 文件（{URL 路径: 响应对象}）时，urlopen 按 URL 路径返回对应的 JSON 响应，
  模拟 REST 通道可用；
- 没有设置时一律抛 IOError，模拟 REST 通道不可用，采集脚本回退到 SSH（替身 paramiko）。
"""
import json
import os


class HTTPError(Exception):
    def __init__(self, code, reason):
        Exception.__init__(self, "HTTP %s %s" % (code, reason))
        self.code = code
        self.reason = reason


class Request(object):
    def __init__(self, url, data=None, headers=None):
        self.url = url
        self.data = data
        self.headers = dict(headers or {})

    def add_header(self, key, value):
        self.headers[key] = value


class _Response(object):
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return self._payload


def _routes():
    path = os.environ.get("SVC_REPLAY_REST")
    if not path:
        return None
    with open(path, "rb") as handle:
        return json.loads(handle.read().decode("utf-8"))


def urlopen(request, *args, **kwargs):
    routes = _routes()
    if routes is None:
        raise IOError("replay: REST channel is disabled")
    url = getattr(request, "url", request)
    path = "/" + url.split("/", 3)[-1]           # https://host:port/rest/auth -> /rest/auth
    if path not in routes:
        raise IOError("replay: no route for %s" % path)
    return _Response(json.dumps(routes[path]).encode("utf-8"))
