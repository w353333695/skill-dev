# -*- coding: utf-8 -*-
"""回放桩：替身 paramiko。不连接任何设备。

exec_command 按命令原文查环境变量 SVC_REPLAY_FILE 指定的 JSON 文件（{命令: {"stdout": ..., "stderr": ..., "exit": 码}}），
返回其中的 stdout / stderr / 退出码；没有登记的命令返回空输出、退出码 0（和设备上没有数据一样）。

兼容 Python 2.7 与 Python 3：read() 返回字节串，采集脚本会自己按 UTF-8 解码。
"""
import json
import os


class AutoAddPolicy(object):
    pass


class _Channel(object):
    def __init__(self, exit_code):
        self._exit_code = exit_code

    def recv_exit_status(self):
        return self._exit_code


class _Stream(object):
    def __init__(self, data, channel):
        self._data = data
        self.channel = channel

    def read(self):
        return self._data


def _records():
    path = os.environ.get("SVC_REPLAY_FILE")
    if not path:
        return {}
    with open(path, "rb") as handle:
        return json.loads(handle.read().decode("utf-8"))


class SSHClient(object):
    def set_missing_host_key_policy(self, policy):
        pass

    def connect(self, *args, **kwargs):
        pass

    def get_transport(self):
        return self

    def is_active(self):
        return True

    def set_keepalive(self, seconds):
        pass

    def close(self):
        pass

    def exec_command(self, command, timeout=None):
        record = _records().get(command, {})
        channel = _Channel(int(record.get("exit", 0)))
        empty = _Stream(b"", channel)
        return (empty,
                _Stream(record.get("stdout", "").encode("utf-8"), channel),
                _Stream(record.get("stderr", "").encode("utf-8"), channel))
