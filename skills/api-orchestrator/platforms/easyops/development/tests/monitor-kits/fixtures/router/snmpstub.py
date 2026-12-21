#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""snmpget / snmpwalk / snmpbulkwalk 回放桩（路由器监控、交换机监控的离线测试用；不连接任何设备）。

按可执行文件名（argv[0]）区分 snmpget 与遍历类命令（snmpwalk、snmpbulkwalk 的输出格式相同），输出格式模仿
`snmpwalk -On`（数字 OID、前导点）。应答来自环境变量 ROUTER_STUB_DEVICE 指向的设备样例 JSON：
  {"sysDescr": "...",
   "tables":  {"<表OID>": {"<索引>": "<原始值，如 INTEGER: 1>"}},
   "scalars": {"<OID>": "<原始值>"},
   "counters": ["<计数表OID>"], "counter_step": {"<计数表OID>": 每次调用的增量}}

环境变量：
  ROUTER_STUB_DEVICE      设备样例 JSON 路径（必填）
  ROUTER_STUB_MODE        ok（默认）| timeout | nosuch     对所有命令生效
  ROUTER_STUB_EMPTY       逗号分隔的表 OID，walk 这些表时返回空
  ROUTER_STUB_CALLS       调用记录文件（JSONL：命令、参数、OID、时间戳），用于核对命令与采样间隔
  ROUTER_STUB_STATE       计数器调用序号的持久化文件：第 k 次 walk 的值 = 样例值 + 步长 × k
  ROUTER_STUB_SLEEP       逗号分隔的「OID:秒数」，执行这些 OID 前先睡一会儿（模拟慢命令、超时重传）
  ROUTER_STUB_BULK_FAIL   逗号分隔的表 OID，snmpbulkwalk 遍历这些表时报超时、返回码 1（模拟设备不应答 GetBulk）
  ROUTER_STUB_BULK_ERROR  逗号分隔的表 OID，snmpbulkwalk 遍历这些表时报错、返回码 1（不是超时）
  ROUTER_STUB_BULK_EMPTY  逗号分隔的表 OID，snmpbulkwalk 遍历这些表时返回空，snmpwalk 照常有数据（模拟 GetBulk 支持有问题）
"""
import json
import os
import sys
import time


def listed(key, oid):
    """OID 是否列在逗号分隔的环境变量里。"""
    return oid in [item.strip() for item in os.environ.get(key, "").split(",") if item.strip()]


def main():
    name = os.path.basename(sys.argv[0])
    args = sys.argv[1:]
    oid = args[-1].lstrip(".") if args else ""
    host = [item for item in args if ":" in item and not item.startswith("-")]
    host = host[-1] if host else "192.0.2.10:161"
    mode = os.environ.get("ROUTER_STUB_MODE", "ok")
    calls = os.environ.get("ROUTER_STUB_CALLS")
    if calls:
        with open(calls, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"cmd": name, "argv": args, "oid": oid, "t": time.time()}) + "\n")
    for item in [one for one in os.environ.get("ROUTER_STUB_SLEEP", "").split(",") if one.strip().startswith(oid + ":")]:
        time.sleep(float(item.strip().split(":")[1]))
    if mode == "timeout":
        sys.stderr.write("Timeout: No Response from %s\n" % host)
        return 1
    if mode == "nosuch":
        sys.stdout.write(".%s = No Such Object currently exists on this agent at this OID\n" % oid)
        return 0
    if name == "snmpbulkwalk":
        if listed("ROUTER_STUB_BULK_FAIL", oid):            # 设备不应答 GetBulk：net-snmp 重试用尽后报超时
            sys.stderr.write("Timeout: No Response from %s\n" % host)
            return 1
        if listed("ROUTER_STUB_BULK_ERROR", oid):           # 设备对 GetBulk 报错（不是超时）
            sys.stderr.write("%s: Error in packet\nReason: (genError) A general failure occurred\n" % name)
            return 1
        if listed("ROUTER_STUB_BULK_EMPTY", oid):           # GetBulk 拿到空结果，逐行 snmpwalk 其实有数据
            return 0
    with open(os.environ["ROUTER_STUB_DEVICE"], encoding="utf-8") as handle:
        device = json.load(handle)
    if oid == "1.3.6.1.2.1.1.1.0" and "sysDescr" in device:       # sysDescr：get / walk 都返回设备描述串
        sys.stdout.write(".%s = STRING: %s\n" % (oid, device["sysDescr"]))
        return 0
    tables = device.get("tables", {})
    if name == "snmpget":
        scalars = device.get("scalars", {})
        if oid in scalars:
            sys.stdout.write(".%s = %s\n" % (oid, scalars[oid]))
        else:
            sys.stdout.write(".%s = No Such Instance currently exists at this OID\n" % oid)
        return 0
    # snmpwalk / snmpbulkwalk
    if oid in [item.strip() for item in os.environ.get("ROUTER_STUB_EMPTY", "").split(",") if item.strip()]:
        return 0
    table = tables.get(oid)
    if table is None:
        sys.stdout.write("SNMPv2-SMI::enterprises.%s = No Such Object currently exists on this agent at this OID\n" % oid)
        return 0
    steps = device.get("counter_step", {})
    state_path = os.environ.get("ROUTER_STUB_STATE")
    state = {}
    if state_path and oid in steps and os.path.exists(state_path):
        with open(state_path, encoding="utf-8") as handle:
            state = json.load(handle)
    index = int(state.get(oid, 0))
    for key in sorted(table, key=lambda item: [int(part) for part in item.split(".")]):
        value = table[key]
        if oid in steps:
            value = value.split(":")[0].strip() + ": " + str(int(value.split(":")[1].strip()) + steps[oid] * index)
        sys.stdout.write(".%s.%s = %s\n" % (oid, key, value))
    if state_path and oid in steps:
        state[oid] = index + 1
        with open(state_path, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
    return 0


if __name__ == "__main__":
    sys.exit(main())
