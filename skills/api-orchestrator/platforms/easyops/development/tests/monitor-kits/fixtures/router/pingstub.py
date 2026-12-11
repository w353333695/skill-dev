#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ping 回放桩（路由器监控离线测试用；不发送任何 ICMP）。

输出格式模仿 Linux iputils 的 ping。由环境变量 ROUTER_STUB_PING 选择场景：
  ok       3 发 3 收，0% 丢包，返回码 0
  loss     3 发 2 收，33% 丢包，返回码 1
  down     3 发 0 收，100% 丢包，返回码 1
  garbage  输出里没有丢包率（非 iputils 的 ping），返回码 2
  fail     参数不被支持，返回码 1
目标地址取命令行最后一个参数。
"""
import os
import sys


def main():
    target = sys.argv[-1]
    scene = os.environ.get("ROUTER_STUB_PING", "ok")
    out = sys.stdout
    if scene == "garbage":
        out.write("PING %s: 3 data bytes\nsomething odd\n" % target)
        return 2
    if scene == "fail":
        sys.stderr.write("ping: invalid option -- 'z'\n")
        return 1
    out.write("PING %s (%s) 56(84) bytes of data.\n" % (target, target))
    received = {"ok": 3, "loss": 2, "down": 0}[scene]
    times = ["0.45", "0.52", "0.48"]
    for seq in range(1, 4):
        if seq <= received:
            out.write("64 bytes from %s: icmp_seq=%d ttl=255 time=%s ms\n" % (target, seq, times[seq - 1]))
        else:
            out.write("Request timeout for icmp_seq %d\n" % seq)
    loss = {3: "0", 2: "33", 0: "100"}[received]
    out.write("\n--- %s ping statistics ---\n" % target)
    out.write("3 packets transmitted, %d received, %s%% packet loss, time 2004ms\n" % (received, loss))
    if received:
        avg = {"3": "0.483", "2": "0.485"}[str(received)]
        out.write("rtt min/avg/max/mdev = 0.450/%s/0.520/0.035 ms\n" % avg)
    return 0 if scene == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
