#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""监控套件别名指标的维度显示名对照表（维度名 → 中文显示名）。

为什么要有这张表（2026-12-24 用户立规：指标、维度别名的显示名都要是中文）：
  - 平台的指标列表、告警里的维度名，直接显示别名指标定义里的 dims[].dimDisplayName；留空或写英文，
    使用者看到的就是 ip、pool_name 这样的原始字段名。
  - 别名指标按「名称 + 模型」全局存储、导入是覆盖式的：两个套件给同一个别名写出不同的维度显示名时，
    后激活的会覆盖先激活的。所以同一个维度名在所有套件里用同一个显示名，只在这里登记一次。

键是平台存储的维度名（dims[].dimName；个别套件 dims 里没有 dimName 时用原始标签 originDimName）。查表按 dimName 来，
不按 originDimName：有的套件 originDimName 是带点的原始标签（如 snmp.server.cpu_name），dimName 才是下划线形式。
套件之间共用维度名时
含义必须一致；某个套件里同一个名字含义不同，就给那个套件换一个维度名，不要在这里写两套译名。

谁在用：
  - 构建脚本（路由器、交换机、Oracle、IBM MQ、IPMI）生成别名指标定义时 import 本模块；
  - 静态维护 alias_metric.json 的套件用 translate_dim_display_names.py apply / rezip 改写；
  - validate_monitor_kit.py 阻断显示名不是中文的包；translate_dim_display_names.py check 在打包前列出漏翻的。

新增维度：先在这里登记中文显示名，再写采集逻辑。没登记的维度名，上面的工具都会直接报错，不会悄悄留空。

用法（只读查询）：
  python3 dim_display_names.py                 # 打印整张表
  python3 dim_display_names.py <维度名>...      # 查某几个维度名的显示名
"""
import re
import sys

_CJK = re.compile(u"[一-鿿]")

DIM_DISPLAY_NAMES = {
    # ---- 通用 ----
    "ip": "设备IP",                       # 被监控设备的 IP（网络设备、存储、服务器、主机）
    "hostIp": "主机IP",
    "port": "端口",
    "port_name": "端口名称",
    "node_name": "节点名称",
    "pool_name": "存储池名称",
    "installPath": "安装路径",
    "cmdline": "进程命令行",
    # ---- 采集器自带的资源维度（存储设备 SNMP、操作系统 SNMP）----
    "resourceIndex": "资源索引",
    "resourceName": "资源名称",
    "resourceType": "资源类型",
    "vendor": "厂商",
    "osType": "操作系统类型",
    # ---- Oracle 监控 ----
    "oracleInstanceId": "监控实例ID",     # CMDB 里 ORACLE@ONEMODEL 实例的 ID
    "instanceName": "实例名",             # 进程目标：监听器名或实例名
    "dbInstance": "数据库实例",
    "dbName": "数据库名",
    "pdbName": "PDB名",
    "serviceName": "服务名",
    "destName": "归档目标",
    "diskGroup": "磁盘组",
    "tablespace": "表空间",
    "racNode": "RAC节点",
    # ---- 主机部署实例监控 ----
    "deployInstanceId": "部署实例ID",
    "hostInstanceId": "主机实例ID",
    # ---- 物理服务器 Redfish 监控（2026-12-31 登记：1.0.18 的包是扁平布局，批量翻译时漏了）----
    "device_id": "设备ID",               # Redfish @odata.id 的最后一段（CPU、内存、风扇、电源、硬盘、逻辑卷各部件的标识）
    "device_type": "设备类型",
    "state": "运行状态",                 # Status.State
    "status_threshold": "状态阈值",       # 温度指标按状态档位（正常 / 警告 / 严重）输出时的档位
    # ---- 物理服务器 IPMI 监控 ----
    "bmc_ip": "BMC地址",
    "sensor_id": "传感器ID",
    "sensor_name": "传感器名称",
    "sensor_type": "传感器类型",
    # ---- IBM MQ 监控 ----
    "ibmmqInstanceId": "监控实例ID",
    "qmgrName": "队列管理器",
    "queueName": "队列名称",
    "channelName": "通道名称",
    "channelType": "通道类型",
    "listenerName": "监听器名称",
    "logSource": "日志来源",
    # ---- 应用服务端口拨测 ----
    "socket_addr": "拨测地址",             # IP:端口
    # ---- SNMP 网络设备（通用交换机、交换机、路由器共用的 snmp_netware_* 别名）----
    "snmp_netware_cpu_index": "CPU索引",
    "snmp_netware_cpu_name": "CPU名称",
    "snmp_netware_device_ifname": "接口名称",
    "snmp_netware_fan_index": "风扇索引",
    "snmp_netware_fan_name": "风扇名称",
    "snmp_netware_memory_index": "内存索引",
    "snmp_netware_memory_name": "内存名称",
    "snmp_netware_power_index": "电源索引",
    "snmp_netware_power_name": "电源名称",
    "snmp_netware_temperature_index": "温度传感器索引",
    "snmp_netware_temperature_name": "温度传感器名称",
    # ---- 物理服务器 SNMP 监控 ----
    "snmp_server_cpu_name": "CPU名称",
    "snmp_server_disk_name": "磁盘名称",
    "snmp_server_fan_name": "风扇名称",
    "snmp_server_interface_name": "接口名称",
    "snmp_server_memory_name": "内存名称",
    "snmp_server_optical_name": "光口名称",
    "snmp_server_power_name": "电源名称",
    "snmp_server_processor_name": "处理器名称",
    "snmp_server_temperature_name": "温度传感器名称",
}


def has_chinese(text):
    """显示名里有没有汉字。None / 空串 / 纯英文或数字都算没有。"""
    return bool(text) and bool(_CJK.search(text))


def dim_display_name(name):
    """维度名 → 中文显示名。没登记的抛 KeyError：先到 DIM_DISPLAY_NAMES 里登记，不要留空或写英文。"""
    return DIM_DISPLAY_NAMES[name]


def dim_key(dim):
    """维度定义 → 查表用的键：dimName 优先，没有再用 originDimName。"""
    return dim.get("dimName") or dim.get("originDimName")


def missing_display_names(dims):
    """一组维度定义里「显示名不是中文」的 (维度名, 现显示名)；dims 是 alias_metric.json 里某个指标的 dims 列表。"""
    result = []
    for dim in dims:
        if not isinstance(dim, dict):
            continue
        name = dim_key(dim)
        if not has_chinese(dim.get("dimDisplayName")):
            result.append((name, dim.get("dimDisplayName")))
    return result


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        width = max(len(name) for name in DIM_DISPLAY_NAMES)
        for name in sorted(DIM_DISPLAY_NAMES):
            print("%-*s  %s" % (width, name, DIM_DISPLAY_NAMES[name]))
        return 0
    failed = 0
    for name in argv:
        if name in DIM_DISPLAY_NAMES:
            print("%s  %s" % (name, DIM_DISPLAY_NAMES[name]))
        else:
            print("%s  （没有登记）" % name)
            failed = 1
    return failed


if __name__ == "__main__":
    sys.exit(main())
