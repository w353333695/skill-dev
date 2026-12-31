#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""告警积木的最佳实践设计口径：把「监控什么、阈值多少」整形成合规的告警条件积木，并生成各模型的资源信息丰富积木。

告警条件积木（套件级）
----------------------
各构建脚本、迁移脚本只负责提供指标条件（指标、比较器、阈值）；写文件前统一经过本模块整形
（alert_pieces.write_pieces 对 kind=condition 自动调用 shape_conditions），所以谁也写不出不合规的结构：

  · 按问题类型分组，一组一段积木（不把所有条件塞进一条）：可用性 / 状态 / 资源使用率 / 性能与容量 /
    硬件状态 / 变更（diff）/ 流量突变（diff）/ 日志与错误。模板里带出这组条件涉及的关键维度（端口、存储池、表空间……），
    告警内容里能直接看到是哪个端口、哪个池。
  · 等级只用 warning / critical（info 并入 warning、emergency 并入 critical；几档阈值相同的只留最高一档）。
  · 触发与解除（判断窗口 / 命中个数 / 解除个数）按类型统一，告警收敛 60 分钟：
        可用性、状态、日志与错误    1 点触发、恢复即解除（1/1/1）
        资源使用率、性能与容量      连续 3 点触发、1 点解除（3/3/1）
        硬件状态、变更              1 点触发、不自动解除（1/1/0）——状态抖动不等于修好，须人工确认关闭
      硬件状态里的温度、光功率这类数值阈值仍按 3/3/1。
  · 每段都写事件信息模板、解除信息模板、处理建议；模板按类型取（阈值类 / diff 类），多维度指标带出关键维度——
    每个维度单独用 {% if %} 判断，指标有这个维度才显示「（端口 值,值）」；「且」策略按指标显示名取同组指标的值。
  · 旧模板里的坏写法在这里改掉：可用性指标用 diff（一开始就不通反而不报、恢复倒报一条）改成按值判断；
    同一指标在一个组里写两条的合并；没有实际意义的条件直接去掉（KIT_DESIGN 里登记为 None）。

每个指标进哪一组、要不要改比较器或阈值，在 KIT_DESIGN 里逐套件登记（登记过的以表为准，没登记的走自动分类，
show 子命令会把自动分类的指标标出来，便于补登记）；每组的处理建议在 KIT_SUGGESTIONS 里。
设计依据与平台事实见 development/docs/alert-policy/README.md「三、告警条件」。

资源信息丰富积木（模型级）
--------------------------
ENRICH_DESIGN 按模型登记取值路径（关系 ID 以 172.30.0.232 的模型详情为准，2026-12-31 核对）：
  · 设备类（基础硬件设备的子模型）：机房 rack.idc.name、机柜 rack.name、起始 U 位 startU、占用 U 数 occupiedU；
  · 部署实例类（部署实例的子模型）：所属系统 host.serviceSets.system.name、部署主机 host.hostname；
  · 云平台账号：所属数据中心 dataCenter.name。
主机已有的「主机-操作系统与所属系统」是手写文件，不在这里生成。

规则积木（模型级，2026-12-31 用户决定「组合」）
------------------------------------------------
RULE_NAMES 给每个有套件级告警条件的模型登记一个规则名；write-rules 读 hub/alert-policy 里现有的积木，按模型归并，
每个模型生成一段规则积木（rules/告警规则_<规则名>.txt）：
  · 引用这个模型下各套件的全部告警条件（套件级）和全部资源信息丰富；有监控范围、通知策略的模型（目前只有主机）也带上；
  · 规则默认不启用（enabled: false）：核对策略与阈值、建好采集任务后再启用；
  · 手写的模型级条件（主机的 System 三组）和手写的规则积木（主机基础资源告警）不在这里管。
套件的积木变了（多一段、改名）就重新跑 write-rules；--check 核对 hub 里的规则积木与按现有积木生成的结果是否一致。

命令行：
    python3 alert_best_practice.py show [套件名 …]         读 hub/alert-policy/conditions 现有的条件，打印整形后的分组结果
    python3 alert_best_practice.py write-enrich [--check]  按 ENRICH_DESIGN 生成 / 核对 hub/alert-policy/enrich/资源信息丰富_<模型ID>.txt
    python3 alert_best_practice.py list-enrich             列出登记的资源信息丰富积木
    python3 alert_best_practice.py write-rules [--check]  按模型生成 / 核对规则积木（rules/告警规则_<规则名>.txt）
    -h, --help                                            显示本说明
退出码：0 成功（--check 表示与登记 / 现有积木一致）；1 不一致或生成失败；2 参数错误。
不连接任何环境；只写 hub/alert-policy/enrich/ 与 hub/alert-policy/rules/ 下自己生成的文件。
"""
from __future__ import print_function

import argparse
import json
import os
import sys
import zipfile
from collections import OrderedDict

HERE = os.path.dirname(os.path.abspath(__file__))
PLATFORMS_DIR = os.path.abspath(os.path.join(HERE, '..', '..'))
HUB_KITS = os.path.join(PLATFORMS_DIR, 'hub', 'monitor-kits')

INTERVAL = 60                 # 告警收敛（分钟）：这段时间内相同告警不再发
THRESHOLD = (3, 3, 1)         # 连续 3 点命中触发、连续 1 点不命中解除
INSTANT = (1, 1, 1)           # 1 点触发、恢复即解除
MANUAL = (1, 1, 0)            # 1 点触发、不自动解除（人工确认关闭）

# 事件信息模板。阈值类是 232 上真实告警验证过的写法。「或」策略解除时方向词自动取反（大于 → 不大于）。
# diff 类的变量来自源码（metricthreshold.go:318-352）。
# 带维度：同一段里的指标维度可以不同（CPU 没有端口维度，端口带宽利用率有），所以每个关键维度单独用 {% if %} 判断——
# 指标有这个维度才显示「（端口 值,值）」，没有就什么都不出。232 上用通知调试实测（2026-12-31）：维度不存在时渲染为空、不留空格；
# 「维度存在时」的那一半调试接口造不出数据（这些指标在调试里维度是空的），没有在真实告警里验证过。
def dim_expr(dim_names):
    u"""模板里取关键维度的片段：每个维度一个条件块 {% if alertDims|mvalue:'维度' %}（维度名 值,值）{% endif %}，紧跟在指标名后面。"""
    titles = dict(PRIMARY_DIMS)
    return u"".join(u"{%% if alertDims|mvalue:'%s' %%}（%s {{alertDims|mvalue:'%s'|join:','}}）{%% endif %%}" % (name, titles.get(name, name), name)
                    for name in dim_names)


def templates(kind, dim_names):
    u"""(事件信息模板, 解除信息模板)。kind 是 compare（按值比较）或 diff（突增突降）；dim_names 是这组条件涉及的关键维度。
    「或」策略解除时方向词自动取反（大于 → 不大于），所以解除模板沿用同一段文字再加「，已恢复」。"""
    lead = u"{{metricName}}" + (dim_expr(dim_names) if dim_names else u"")
    if kind == u"diff":
        return (lead + u" 当前 {{metricValue}}，{{metricDirection}} 平均值 {{metricAverageValue}}，变化率 {{diffRate}} 超过 {{diffRateThreshold}}",
                lead + u" 当前 {{metricValue}}，变化率已回落到阈值以内")
    base = lead + u" 当前值 {{metricValue}}，{{metricDirection}} 阈值 {{metricThreshold}}"
    return base, base + u"，已恢复"


TIMING_TEXT = {
    INSTANT: u'1 个采集点命中即告警，恢复后自动解除',
    THRESHOLD: u'连续 3 个采集点命中才告警，回落 1 个采集点后自动解除',
    MANUAL: u'1 个采集点命中即告警，不自动解除，处理后须人工确认关闭',
}

# 组：顺序即输出顺序。kind 决定模板（compare 按值比较 / diff 突增突降），timing 是组内条件的默认触发与解除口径。
GROUPS = OrderedDict([
    (u'可用性', dict(timing=INSTANT, kind=u'compare', desc=u'可达、采集成功、进程与服务在线、重启', suggestion=(
        u'1. 确认对象本身是否在线：登录设备或服务，查看进程、端口是否正常\n'
        u'2. 检查网络与认证：采集机到对象的连通性、采集参数（地址、账号、SNMP）是否有效\n'
        u'3. 对象恢复后告警自动解除；长期不通的，到 CMDB 核对实例地址与采集参数'))),
    (u'状态', dict(timing=INSTANT, kind=u'compare', desc=u'组件与配置状态', suggestion=(
        u'1. 登录对象查看对应组件的状态与日志\n'
        u'2. 先确认是否处于变更窗口内（维护、切换、重启都会让状态短时异常）\n'
        u'3. 处理完成后核对状态恢复正常，告警自动解除'))),
    (u'资源使用率', dict(timing=THRESHOLD, kind=u'compare', desc=u'CPU、内存、磁盘、空间等使用率', suggestion=(
        u'1. 登录对象查看哪些资源占用最高\n'
        u'2. 清理不再需要的文件、连接或会话，或评估扩容\n'
        u'3. 回落到阈值以内 1 个采集点后告警自动解除'))),
    (u'性能与容量', dict(timing=THRESHOLD, kind=u'compare', desc=u'延迟、队列深度、连接数、丢包、错误与光功率', suggestion=(
        u'1. 查看指标趋势，确认是突发还是持续超限\n'
        u'2. 找出占用最多的对象（连接、会话、队列、端口）\n'
        u'3. 持续超限时评估优化或扩容；回落后告警自动解除'))),
    (u'硬件状态', dict(timing=MANUAL, kind=u'compare', desc=u'风扇、电源、磁盘、传感器等部件状态', suggestion=(
        u'1. 登录设备管理口查看对应部件的状态与日志\n'
        u'2. 部件状态告警不自动解除：更换或修复后人工确认关闭\n'
        u'3. 多个部件同时异常时，优先排查供电与散热'))),
    (u'变更', dict(timing=MANUAL, kind=u'diff', desc=u'状态或角色发生变化', suggestion=(
        u'1. 核对是否有人为变更（变更单、操作记录）\n'
        u'2. 非预期的变更按故障处理\n'
        u'3. 确认后人工关闭告警（变更类告警不自动解除）'))),
    (u'流量突变', dict(timing=INSTANT, kind=u'diff', desc=u'流量、连接、请求速率突增突降', suggestion=(
        u'1. 查看趋势，确认是否有活动、攻击或后端异常\n'
        u'2. 关联查看后端节点健康状态与服务日志\n'
        u'3. 回落后告警自动解除'))),
    (u'日志与错误', dict(timing=INSTANT, kind=u'compare', desc=u'日志里的错误命中数、错误标志', suggestion=(
        u'1. 登录对象查看对应时间段的日志与错误码说明\n'
        u'2. 按错误码处理（空间、权限、连接、配置）\n'
        u'3. 错误不再出现后告警自动解除'))),
])

# 关键维度（按先后顺序匹配指标的维度名）。同组里关键维度不同的条件拆成不同的积木，模板里带出这个维度的值。
# 设备自身的 ip、各类实例 ID、安装路径不算关键维度。
PRIMARY_DIMS = [
    (u'snmp_netware_device_ifname', u'端口'), (u'port_name', u'端口'), (u'if_name', u'端口'), (u'fc_port_name', u'FC端口'),
    (u'tablespace', u'表空间'), (u'diskGroup', u'磁盘组'), (u'pdbName', u'PDB'), (u'dbName', u'数据库'),
    (u'destName', u'归档目的'), (u'racNode', u'RAC节点'), (u'serviceName', u'服务'),
    (u'queueName', u'队列'), (u'listenerName', u'监听器'), (u'channelName', u'通道'), (u'cmdline', u'进程'),
    (u'qmgrName', u'队列管理器'), (u'pool_name', u'存储池'), (u'node_name', u'节点'),
    (u'vs_name', u'虚拟服务'), (u'link_name', u'链路'), (u'sensor_name', u'传感器'),
    (u'snmp_netware_temperature_name', u'温度传感器'), (u'snmp_netware_fan_name', u'风扇'), (u'snmp_netware_power_name', u'电源'),
    (u'snmp_server_disk_name', u'磁盘'), (u'device_name', u'设备'),
    (u'snmp_server_temperature_name', u'温度传感器'),
    (u'vm', u'虚拟机'), (u'host', u'宿主机'), (u'datastore', u'数据存储'), (u'resourceName', u'资源'),
]

# 各套件的条件登记：指标 → 进哪个组。写法：
#   u'组名'                          比较器、阈值照旧（只做等级规范化），触发与解除取组的默认口径
#   (u'组名', 比较器或 None, {等级: 值} 或 None, (窗口, 命中, 解除) 或 None)
#                                   逐项改：比较器 None = 照旧；字典 None = 阈值照旧；最后一个省略 = 组的默认口径
#   None                             不再告警（旧模板里没有实际意义的条件）
# 没登记的指标走自动分类（auto_group）。
KIT_DESIGN = {
    u'BCS监控': {
        u'status': (u'可用性', u'unequal', {u'critical': 1}),               # 1=正常，0=异常
        u'm_memory_usage_pct': u'资源使用率',
        u'm_mem_fragmentation_ratio': u'性能与容量', u'm_hit_rate': u'性能与容量', u'm_blocked_clients': u'性能与容量',
        u'm_uptime_in_seconds': (u'可用性', u'smaller_than', {u'warning': 600}),   # 运行时间过短 = 刚重启
    },
    u'BWS监控': {
        u'mon_status': (u'可用性', u'unequal', {u'critical': 1}),           # 1=正常，0=异常
        u'mon_error_msg': (u'可用性', u'not_empty', {u'warning': None}),    # 文本指标：有错误信息就告警
        u'mon_active_connections': u'性能与容量', u'mon_server_request_msec': u'性能与容量',
        u'mon_upstream_request_msec': u'性能与容量', u'mon_upstream_response_msec': u'性能与容量',
    },
    u'IBM MQ监控': {
        u'ibmmq_collect_success': u'可用性', u'ibmmq_discovery_success': u'可用性', u'ibmmq_qmgr_status': u'可用性',
        u'ibmmq_sc_command_success': u'可用性', u'ibmmq_process_alive': u'可用性', u'ibmmq_listener_status': u'可用性',
        u'ibmmq_channel_health': u'可用性',
        u'ibmmq_queue_current_depth': u'性能与容量', u'ibmmq_queue_usage_percent': u'性能与容量',
        u'ibmmq_transmission_queue_usage_percent': u'性能与容量', u'ibmmq_queue_oldest_message_age_seconds': u'性能与容量',
        u'ibmmq_channel_retrying_count': (u'性能与容量', None, None, INSTANT),
        u'ibmmq_dlq_current_depth': (u'性能与容量', None, None, INSTANT),
        u'ibmmq_log_amq9999_5m_count': u'日志与错误', u'ibmmq_log_amq9526_5m_count': u'日志与错误',
        u'ibmmq_log_amq7310_5m_count': u'日志与错误', u'ibmmq_log_amq9506_5m_count': u'日志与错误',
        u'ibmmq_log_amq9209_5m_count': u'日志与错误', u'ibmmq_log_amq9202_5m_count': u'日志与错误',
    },
    u'Oracle监控': {
        u'oracle_ping': u'可用性', u'oracle_collect_success': u'可用性', u'oracle_port_status': u'可用性',
        u'oracle_listener_process_count': u'可用性', u'oracle_listener_status': u'可用性',
        u'oracle_listener_instance_status': u'可用性', u'oracle_instance_status': u'可用性',
        u'oracle_uptime': (u'可用性', None, None, INSTANT),                 # 运行时长很短 = 实例刚重启
        u'oracle_metric_error_count': (u'可用性', None, None, INSTANT),     # 查询失败的段数
        u'oracle_user_expire_password': (u'可用性', None, None, INSTANT),   # 监控账号密码快过期，采集随时会断
        u'oracle_sessions_usage_pct': u'资源使用率', u'oracle_processes_usage_pct': u'资源使用率',
        u'oracle_datafiles_usage_pct': u'资源使用率', u'oracle_pga_usage_pct': u'资源使用率',
        u'oracle_shared_pool_free': u'资源使用率', u'oracle_fra_usable_pct': u'资源使用率',
        u'oracle_asm_used_pct': u'资源使用率', u'oracle_tbs_used_file_pct': u'资源使用率', u'oracle_tbs_used_pct': u'资源使用率',
        u'oracle_redo_logs_available': u'性能与容量', u'oracle_session_lock_rate': u'性能与容量',
        u'oracle_session_long_time_locked': u'性能与容量', u'oracle_session_concurrency_rate': u'性能与容量',
        u'oracle_node_session_active': (u'性能与容量', None, None, INSTANT),
        u'oracle_blocked_session_count': (u'性能与容量', None, None, INSTANT),
        u'oracle_listener_instance_not_ready': (u'性能与容量', None, None, INSTANT),
        u'oracle_node_session_inactive': None,                             # 旧模板阈值 2999 是 Zabbix 模板里的占位值，没有实际意义
        u'oracle_tbs_status': (u'状态', u'equal', {u'critical': 2}),        # 2 = OFFLINE；旧模板同组里还写了一条 diff，合并成这一条
        u'oracle_db_open_mode': (u'状态', u'equal', {u'warning': 1}),       # 1 = MOUNTED
        u'oracle_pdb_open_mode': (u'状态', u'equal', {u'warning': 1}),
        u'oracle_force_logging_off_in_archivelog': u'状态',                # 归档库没开强制日志
        u'oracle_tbs_extent_alarm_level': u'状态',
        u'oracle_archivelog_log_status': u'状态', u'oracle_archivelog_error_flag': u'状态',
        u'oracle_archiver_state': u'状态',                                 # 3 = FAILED
        u'oracle_cache_blocks_lost': u'状态', u'oracle_cache_blocks_corrupt': u'状态',
        u'oracle_asm_offline_disk_count': u'硬件状态',
        u'oracle_db_role': u'变更', u'oracle_instance_name_sig': u'变更',
        u'oracle_instance_host_sig': u'变更', u'oracle_version_sig': u'变更',
        u'oracle_log_crs_1607': u'日志与错误', u'oracle_log_crs_1608': u'日志与错误', u'oracle_log_crs_1612': u'日志与错误',
        u'oracle_log_crs_2412': u'日志与错误', u'oracle_log_crs_5011': u'日志与错误', u'oracle_log_crs_5504': u'日志与错误',
        u'oracle_log_crs_7503': u'日志与错误', u'oracle_log_ora_27072': u'日志与错误',
        u'oracle_log_rman_03002': u'日志与错误', u'oracle_log_rman_03009': u'日志与错误',
    },
    u'SVC监控套件': {
        u'm_svc_status': u'可用性', u'm_svc_node_status': u'可用性', u'm_svc_pool_status': u'可用性',
        u'm_svc_cpu_pct': u'资源使用率', u'm_svc_node_cpu_pct': u'资源使用率', u'm_svc_pool_overalloc': u'资源使用率',
        u'm_svc_read_latency': u'性能与容量', u'm_svc_write_latency': u'性能与容量',
        u'm_svc_alerts_critical': u'状态', u'm_svc_alerts_warning': u'状态',     # 设备自己上报的告警数
        u'm_svc_fc_port_status': u'硬件状态',
    },
    u'vCenter监控': {
        u'vcenter_available': u'可用性', u'vcenter_collect_complete': u'可用性', u'vcenter_datastore_accessible': u'可用性',
        u'vcenter_host_connection_state': u'可用性', u'vcenter_host_uptime_seconds': (u'可用性', None, None, INSTANT),
        u'vcenter_cluster_status': u'状态', u'vcenter_host_overall_status': u'状态',
        u'vcenter_host_power_state': u'状态', u'vcenter_vm_tools_status': u'状态',
        u'vcenter_datastore_usage_pct': u'资源使用率', u'vcenter_host_cpu_usage_pct': u'资源使用率',
        u'vcenter_host_mem_usage_pct': u'资源使用率', u'vcenter_host_mem_ballooned_pct': u'资源使用率',
        u'vcenter_datastore_read_latency_ms': u'性能与容量', u'vcenter_datastore_write_latency_ms': u'性能与容量',
        u'vcenter_vm_power_state': u'变更',
    },
    u'主机Ping监控': {
        u'ping_available': (u'可用性', u'equal', {u'critical': 0}, INSTANT),   # 旧模板连续 3 点不可达才报，要等 15 分钟
        u'ping_packet_loss_pct': u'性能与容量',
    },
    u'主机部署实例监控': {
        u'deploy_instance_process_alive': u'可用性', u'deploy_instance_port_listen': u'可用性',
        u'deploy_instance_config_valid': u'可用性', u'deploy_instance_collect_success': u'可用性',
        u'deploy_instance_process_cpu_percent': u'资源使用率', u'deploy_instance_process_memory_percent': u'资源使用率',
        u'deploy_instance_process_fd_usage_percent': u'资源使用率',
        u'deploy_instance_zombie_process_count': (u'性能与容量', None, None, INSTANT),
    },
    u'交换机监控': {
        u'snmp_available': (u'可用性', None, {u'critical': 0}, INSTANT),       # SNMP 不通时其余指标都采不到
        u'snmp_netware_uptime': (u'可用性', None, None, INSTANT),
        u'snmp_netware_cpu_utilization': u'资源使用率', u'snmp_netware_memory_utilization': u'资源使用率',
        u'snmp_netware_device_if_in_utilization': u'资源使用率', u'snmp_netware_device_if_out_utilization': u'资源使用率',
        u'snmp_netware_device_ifinerrors_per': u'性能与容量', u'snmp_netware_device_ifouterrors_per': u'性能与容量',
        u'snmp_netware_device_ifrxpower': u'性能与容量', u'snmp_netware_device_iftxpower': u'性能与容量',
        u'snmp_netware_device_ifrxpower_legacy': u'性能与容量', u'snmp_netware_device_iftxpower_legacy': u'性能与容量',
        u'snmp_netware_temperature_val': (u'硬件状态', None, None, THRESHOLD),
        u'snmp_netware_device_ifduplexstatus': u'硬件状态',                 # 2 = 半双工
        u'snmp_netware_fan_status': u'变更', u'snmp_netware_power_status': u'变更',
        u'snmp_netware_device_ifspeed': u'变更',
    },
    u'光纤交换机监控': {
        u'ping_available': (u'可用性', None, {u'critical': 0}, INSTANT),
        u'm_snmp_available': (u'可用性', None, {u'critical': 0}, INSTANT),
        u'm_oper_status': u'可用性', u'm_sys_uptime': (u'可用性', None, None, INSTANT),
        u'm_cpu_usage': u'资源使用率', u'm_mem_usage': u'资源使用率',
        u'm_if_in_utilization': u'资源使用率', u'm_if_out_utilization': u'资源使用率',
        u'ping_packet_loss_pct': u'性能与容量', u'ping_rtt_avg_ms': u'性能与容量',
        u'm_if_in_errors_rate': u'性能与容量', u'm_if_out_errors_rate': u'性能与容量', u'm_sfp_rx_power': u'性能与容量',
        # 传感器状态 2=ok 3=fault 4=absent 5=warning 6=critical。旧模板写的是「等于 2 就告警」「不等于 4 就告警」：
        # 正常也被报、不在位也算正常。改成 大于 4（5 警告、6 严重）分两档，故障（3）另加一条严重（见 EXTRA_CONDITIONS）。
        u'm_sensor_status': (u'硬件状态', u'bigger_than', {u'warning': 4, u'critical': 5}),
        u'm_sfp_temperature': (u'硬件状态', None, None, THRESHOLD),
        u'm_sensor_temperature': (u'硬件状态', None, None, THRESHOLD),
        u'm_if_speed': u'变更',
    },
    u'存储设备SNMP监控-存储模型': {
        u'storage_snmp_available': (u'可用性', u'equal', {u'critical': 0}, INSTANT),
        u'storage_used_percent': u'资源使用率',
        u'storage_failed_disk_count': u'硬件状态',
        u'storage_status': u'变更',
    },
    u'操作系统SNMP监控': {
        u'os_snmp_available': (u'可用性', u'equal', {u'critical': 0}, INSTANT),
        u'os_cpu_util': u'资源使用率', u'os_mem_pused': u'资源使用率', u'os_fs_pused': u'资源使用率',
        u'os_if_oper_status': u'变更',
    },
    u'深信服AD负载均衡器监控': {
        u'm_device_status': (u'可用性', None, {u'critical': 1}, INSTANT),
        u'm_sys_uptime': (u'可用性', None, {u'warning': 3600}, INSTANT),       # 运行时长不足 1 小时 = 设备刚重启
        u'm_cpu_usage': u'资源使用率', u'm_mem_usage': u'资源使用率', u'm_disk_usage': u'资源使用率',
        u'm_conns': u'性能与容量', u'm_vs_conn_max': u'性能与容量', u'm_pool_conn_cur': u'性能与容量', u'm_node_conn_cur': u'性能与容量',
        u'm_vs_health': (u'状态', None, {u'critical': 1}), u'm_vs_health_node': (u'状态', None, {u'critical': 1}),
        u'm_pool_health': (u'状态', None, {u'critical': 1}), u'm_node_health': (u'状态', None, {u'warning': 1}),   # 单个节点离线
        u'm_link_status': (u'状态', None, {u'critical': 1}), u'm_if_oper_status': (u'状态', None, {u'warning': 1}),   # 单个网口 down
        u'm_vs_status': (u'变更', u'diff', {u'warning': [None, None]}),     # 虚拟服务被启用 / 禁用是变更，不是故障
        u'm_vs_conn_cur': u'流量突变', u'm_vs_conn_new': u'流量突变', u'm_vs_bit_in': u'流量突变', u'm_vs_bit_out': u'流量突变',
        u'm_vs_up_tput': u'流量突变', u'm_vs_down_tput': u'流量突变', u'm_vs_req_rate': u'流量突变',
    },
    u'物理服务器IPMI监控': {
        # 旧模板五条都是 diff（值变化即报）：会话一开始就不可用反而不报。可用性改成按值判断。
        u'physical_ipmi_available': (u'可用性', u'equal', {u'critical': 0}, INSTANT),
        u'physical_ipmi_sensor_available': (u'可用性', u'equal', {u'warning': 0}, INSTANT),
        u'physical_ipmi_collect_complete': (u'可用性', u'equal', {u'warning': 0}, INSTANT),
        u'physical_ipmi_sensor_health': (u'硬件状态', u'unequal', {u'critical': 0}),   # 健康位掩码非 0 = 有传感器异常
        u'physical_ipmi_power_on': u'变更',                                       # 开机 / 关机
    },
    u'物理服务器Redfish监控套件': {
        u'cpu_status': (u'硬件状态', u'unequal', {u'critical': 0}), u'mem_status': (u'硬件状态', u'unequal', {u'critical': 0}),
        u'fan_status': (u'硬件状态', u'unequal', {u'critical': 0}), u'psu_status': (u'硬件状态', u'unequal', {u'critical': 0}),
        u'disk_status': (u'硬件状态', u'unequal', {u'critical': 0}),
        u'pcie_status': (u'硬件状态', u'unequal', {u'critical': 0}),
        u'temperatures_status': (u'硬件状态', u'bigger_than', {u'warning': 1, u'critical': 2}),   # 1 正常 / 2 警告 / 3 严重
    },
    u'物理服务器SNMP监控': {
        u'snmp_server_cpu_utilization': u'资源使用率', u'snmp_server_memory_utilization': u'资源使用率',
        u'snmp_server_disk_utilization': u'资源使用率',
        u'snmp_server_temperature_value': (u'硬件状态', None, None, THRESHOLD),
    },
    u'路由器监控': {
        u'ping_available': (u'可用性', None, {u'critical': 0}, INSTANT),
        u'snmp_available': (u'可用性', None, {u'critical': 0}, INSTANT),
        u'm_uptime': (u'可用性', None, None, INSTANT),
        u'snmp_netware_cpu_utilization': u'资源使用率', u'snmp_netware_memory_utilization': u'资源使用率',
        u'm_port_in_utilization': u'资源使用率', u'm_port_out_utilization': u'资源使用率',
        u'ping_packet_loss_pct': u'性能与容量', u'ping_rtt_avg_ms': u'性能与容量',
        u'm_port_in_errors_rate': u'性能与容量', u'm_port_out_errors_rate': u'性能与容量',
        u'm_port_rx_power': u'性能与容量', u'm_port_tx_power': u'性能与容量',
        u'snmp_netware_temperature_val': (u'硬件状态', None, None, THRESHOLD),
        u'm_port_duplex_status': u'硬件状态',                            # 2 = 半双工
        u'snmp_netware_fan_status': u'变更', u'snmp_netware_power_status': u'变更',
    },
}
# 旧模板里缺的条件：[(套件, 指标, 组, 比较器, {等级: 值}, (窗口, 命中, 解除) 或 None)]
EXTRA_CONDITIONS = [
    (u'光纤交换机监控', u'm_sensor_status', u'硬件状态', u'equal', {u'critical': 3}, None),   # 3 = fault
]

# 各套件各组的处理建议（没登记的组用 GROUPS 里的通用建议）
KIT_SUGGESTIONS = {
    u'路由器监控': {
        u'可用性': u'1. 从采集机 ping 设备管理 IP，确认网络是否可达\n'
                    u'2. 用 snmpwalk 带实例上的 SNMP 参数测试；不通时核对 CMDB 实例的 IP 与 SNMP 认证配置\n'
                    u'3. 运行时长不足 10 分钟说明设备刚重启：登录设备查看重启原因（display version / show version）',
        u'资源使用率': u'1. 登录设备查看资源占用（华为 / H3C：display cpu-usage、display memory-usage；Cisco：show processes cpu、show processes memory）\n'
                        u'2. 持续偏高时排查环路、广播风暴和异常进程\n'
                        u'3. 端口带宽利用率高时确认业务流量，必要时扩容或限速',
        u'性能与容量': u'1. 光功率偏低或错误包增多：登录设备查看端口详情（display interface / show interface），清洁或更换光模块、光纤\n'
                        u'2. 丢包与时延偏高：检查链路质量和上联端口\n'
                        u'3. 处理后观察指标回落',
        u'硬件状态': u'1. 登录设备查看温度与端口双工状态（display environment、display interface）\n'
                      u'2. 温度偏高时检查机房环境和风扇；端口半双工时核对两端速率双工配置\n'
                      u'3. 半双工告警不自动解除，处理后人工关闭',
        u'变更': u'1. 风扇、电源状态变化：登录设备查看部件状态和告警日志（display device、display alarm、display logbuffer）\n'
                  u'2. 核对是否有人为操作\n'
                  u'3. 确认后人工关闭告警',
    },
    u'光纤交换机监控': {
        u'可用性': u'1. 从采集机 ping 交换机管理 IP，并用 snmpwalk 测试 SNMP\n'
                    u'2. 运行状态不是 online 时登录交换机查看（switchshow）\n'
                    u'3. 运行时间不足 10 分钟说明交换机刚重启，查看日志（errdump、raslog）',
        u'资源使用率': u'1. 登录交换机查看 CPU、内存和端口利用率（cpushow、memshow、portperfshow）\n'
                        u'2. 持续偏高时排查广播、环路和异常端口流量\n'
                        u'3. 必要时限速或调整链路',
        u'性能与容量': u'1. 端口错误增多或光功率异常：查看端口统计（portstatsshow）和 SFP 信息（sfpshow），清洁或更换光模块、光纤\n'
                        u'2. 丢包与时延偏高时检查链路质量\n'
                        u'3. 处理后观察指标回落',
        u'硬件状态': u'1. 登录交换机查看传感器状态与温度（sensordump、tempshow）\n'
                      u'2. 温度偏高时检查机房环境和风扇\n'
                      u'3. 传感器状态告警不自动解除，处理后人工关闭',
        u'变更': u'1. 接口速率变化：登录交换机查看端口状态和日志（portshow、errdump）\n'
                  u'2. 核对是否有人为调整\n'
                  u'3. 确认后人工关闭告警',
    },
    u'Oracle监控': {
        u'可用性': u'1. 在执行节点用 sqlplus 以监控账号连接数据库，确认账号密码和连接串有效\n'
                    u'2. 用 lsnrctl status 查看监听器和实例注册状态（应为 READY）\n'
                    u'3. 实例不是 OPEN 时联系 DBA；运行时长很短说明实例刚重启，查看告警日志',
        u'资源使用率': u'1. 查看表空间、ASM 磁盘组、数据文件和快速恢复区的使用率，清理或扩容（resize 数据文件、加盘）\n'
                        u'2. 会话、进程、PGA 偏高：查询 v$session 找出高占用会话\n'
                        u'3. 共享池空闲率偏低时评估调整 SGA',
        u'性能与容量': u'1. 锁和阻塞：查询 v$session、v$lock 找出阻塞源头，必要时联系应用侧\n'
                        u'2. 可切换 REDO 日志不足：检查归档目录空间和归档进程\n'
                        u'3. 持续超限时优化 SQL 或扩容',
        u'状态': u'1. 表空间、数据库、PDB 不在正常打开状态，或归档出错：联系 DBA 按状态处理（联机、启动归档进程、清理归档空间）\n'
                  u'2. 全局缓存丢失、损坏块增加时检查互联网络和存储，必要时联系原厂\n'
                  u'3. 状态恢复后告警自动解除',
        u'硬件状态': u'1. ASM 磁盘组有离线盘：检查存储和链路，联系存储或系统管理员\n'
                      u'2. 修复后人工确认关闭告警',
        u'变更': u'1. 角色、实例名、主机名或版本变化：核对是否做过主备切换、迁移或升级\n'
                  u'2. 非预期的变化按故障处理\n'
                  u'3. 确认后人工关闭告警',
        u'日志与错误': u'1. 查看数据库告警日志和 CRS、RMAN 日志中对应错误码的上下文\n'
                        u'2. 按错误码处理（归档空间、权限、备份失败等）\n'
                        u'3. 错误不再出现后告警自动解除',
    },
    u'IBM MQ监控': {
        u'可用性': u'1. 在执行节点运行 dspmq 查看队列管理器状态\n'
                    u'2. 用 runmqsc 查看监听器（DISPLAY LSSTATUS）和通道（DISPLAY CHSTATUS）\n'
                    u'3. 进程不存在时确认队列管理器是否被人为停止',
        u'性能与容量': u'1. 用 runmqsc 执行 DISPLAY QSTATUS 查看队列深度和最老消息年龄\n'
                        u'2. 死信队列有消息时浏览消息头确认来源，转存后清理\n'
                        u'3. 持续积压时检查消费端是否正常',
        u'日志与错误': u'1. 查看队列管理器错误日志（AMQERR01 / AMQERR02）里对应错误码的上下文\n'
                        u'2. 按错误码处理（证书、连接数上限、权限、队列管理器未启动等）\n'
                        u'3. 错误不再出现后告警自动解除',
    },
    u'SVC监控套件': {
        u'可用性': u'1. 确认能否登录 SVC 管理界面或 SSH\n'
                    u'2. 用 lssystem、lsnode 查看集群和节点状态\n'
                    u'3. 节点或存储池离线时检查节点硬件和存储连接',
        u'资源使用率': u'1. 用 lsnode、lsmdiskgrp 查看 CPU 和存储池超分配情况\n'
                        u'2. 超分配过高时控制新建卷或扩容\n'
                        u'3. 持续偏高时评估扩容',
        u'性能与容量': u'1. 查看读写延迟趋势，确认是否有突发 IO\n'
                        u'2. 用 lsmdisk、lsdisk 检查后端存储和复制状态\n'
                        u'3. 持续偏高时评估扩容或调整卷分布',
        u'状态': u'1. 在 SVC 管理界面的事件日志里查看设备上报的告警\n'
                  u'2. 按事件建议处理；警告数量持续增长时重点排查\n'
                  u'3. 告警数回落后自动解除',
        u'硬件状态': u'1. FC 端口离线：检查光纤、光模块和对端交换机端口\n'
                      u'2. 修复后人工确认关闭告警',
    },
    u'vCenter监控': {
        u'可用性': u'1. 用 vSphere Client 确认能登录 vCenter\n'
                    u'2. 宿主机连接异常时检查宿主机网络和管理代理（hostd、vpxa）\n'
                    u'3. 宿主机运行时长很短说明刚重启，查看宿主机和 vCenter 的事件',
        u'资源使用率': u'1. 在 vSphere Client 查看数据存储和宿主机的容量与使用率\n'
                        u'2. 清理快照、无用虚拟机或磁盘，或扩容\n'
                        u'3. 气球内存偏高说明宿主机内存不足，评估扩容或迁移虚拟机',
        u'性能与容量': u'1. 数据存储读写延迟偏高：检查后端存储负载和链路\n'
                        u'2. 找出 IO 量大的虚拟机，必要时迁移或限制\n'
                        u'3. 回落后告警自动解除',
        u'状态': u'1. 在 vSphere Client 查看集群、宿主机的总体状态和触发的告警\n'
                  u'2. 虚拟机 Tools 未运行时安装或启动 VMware Tools\n'
                  u'3. 状态恢复后告警自动解除',
        u'变更': u'1. 虚拟机电源状态变化：核对是否有人为开关机或 vSphere 里的定时任务\n'
                  u'2. 非预期的关机按故障处理\n'
                  u'3. 确认后人工关闭告警',
    },
    u'主机Ping监控': {
        u'可用性': u'1. 从采集机 ping 目标主机，再确认业务端口、SSH 是否能通\n'
                    u'2. 检查目标主机的网络、防火墙和主机本身是否宕机\n'
                    u'3. 恢复后告警自动解除',
        u'性能与容量': u'1. 持续 ping 目标主机看丢包率和时延\n'
                        u'2. 丢包偏高时检查网络链路和中间设备\n'
                        u'3. 回落后告警自动解除',
    },
    u'主机部署实例监控': {
        u'可用性': u'1. 登录主机查看进程是否存在、端口是否监听（ps、ss -lnt）\n'
                    u'2. 进程不在时查看应用日志并重启\n'
                    u'3. 目标配置无效或采集失败时，核对部署实例的配置和监控参数',
        u'资源使用率': u'1. 登录主机查看进程的 CPU、内存和句柄占用（top、ps、ls /proc/<pid>/fd）\n'
                        u'2. 句柄占用高时检查是否有连接或文件泄漏\n'
                        u'3. 回落后告警自动解除',
        u'性能与容量': u'1. 查看僵尸进程的父进程（ps -o ppid= -p <pid>）\n'
                        u'2. 重启或通知应用方修复\n'
                        u'3. 清理后告警自动解除',
    },
    u'存储设备SNMP监控-存储模型': {
        u'可用性': u'1. 从采集机 ping 存储管理地址，并用 snmpwalk 测试 SNMP\n'
                    u'2. 核对 CMDB 实例的 IP 和 SNMP 参数\n'
                    u'3. 恢复后告警自动解除',
        u'资源使用率': u'1. 登录存储管理界面查看各资源（卷、池）的使用率\n'
                        u'2. 清理快照或无用的卷，或扩容\n'
                        u'3. 回落后告警自动解除',
        u'硬件状态': u'1. 登录存储管理界面查看故障磁盘和告警\n'
                      u'2. 更换故障盘并确认重建完成\n'
                      u'3. 修复后人工确认关闭告警',
        u'变更': u'1. 存储状态变化：登录存储管理界面查看事件日志\n'
                  u'2. 核对是否有人为操作\n'
                  u'3. 确认后人工关闭告警',
    },
    u'操作系统SNMP监控': {
        u'可用性': u'1. 从采集机 ping 主机，并用 snmpwalk 测试 SNMP\n'
                    u'2. 核对 CMDB 主机的 SNMP 参数\n'
                    u'3. 恢复后告警自动解除',
        u'资源使用率': u'1. 登录主机查看 CPU、内存和分区使用情况（top、free、df -h）\n'
                        u'2. 清理空间或评估扩容\n'
                        u'3. 回落后告警自动解除',
        u'变更': u'1. 网卡运行状态变化：登录主机查看网卡和链路（ip link、dmesg）\n'
                  u'2. 核对是否有人为操作\n'
                  u'3. 确认后人工关闭告警',
    },
    u'深信服AD负载均衡器监控': {
        u'可用性': u'1. 登录 AD 管理界面确认设备状态\n'
                    u'2. 设备异常时检查双机状态和链路\n'
                    u'3. 运行时长不足 1 小时说明设备刚重启，查看系统日志',
        u'资源使用率': u'1. 在 AD 管理界面查看系统资源和并发连接数\n'
                        u'2. 连接数偏高时查看各虚拟服务和节点池的连接分布\n'
                        u'3. 必要时扩容或优化会话超时',
        u'性能与容量': u'1. 查看连接数趋势，确认是否有突发访问\n'
                        u'2. 检查后端节点健康状态和会话保持配置\n'
                        u'3. 回落后告警自动解除',
        u'状态': u'1. 在 AD 管理界面查看虚拟服务、节点池、节点和链路的健康状态\n'
                  u'2. 后端节点离线时检查节点服务和网络\n'
                  u'3. 状态恢复后告警自动解除',
        u'变更': u'1. 虚拟服务被启用或禁用：核对是否有人为操作\n'
                  u'2. 非预期的变更按故障处理\n'
                  u'3. 确认后人工关闭告警',
        u'流量突变': u'1. 查看虚拟服务的流量和请求趋势，确认是否有活动、攻击或后端异常\n'
                      u'2. 关联查看节点池健康状态和后端服务日志\n'
                      u'3. 回落后告警自动解除',
    },
    u'物理服务器IPMI监控': {
        u'可用性': u'1. 从执行节点用 ipmitool -H <BMC地址> -U <用户> -P <密码> sdr elist 测试 BMC 会话\n'
                    u'2. 核对 CMDB 实例的 bmc_ip、IPMI 用户名密码\n'
                    u'3. 恢复后告警自动解除',
        u'硬件状态': u'1. 用 ipmitool sdr elist 查看各传感器的状态和读数\n'
                      u'2. 传感器异常不自动解除：更换或修复后人工确认关闭\n'
                      u'3. 多个传感器同时异常时优先排查供电与散热',
        u'变更': u'1. 服务器开机或关机：核对是否有人为操作\n'
                  u'2. 非预期的关机按故障处理\n'
                  u'3. 确认后人工关闭告警',
    },
    u'物理服务器Redfish监控套件': {
        u'硬件状态': u'1. 登录 BMC 管理界面查看 CPU、内存、风扇、电源、磁盘、PCIe 设备和温度传感器的状态\n'
                      u'2. 硬件状态告警不自动解除：更换或修复后人工确认关闭\n'
                      u'3. 多个部件同时异常时优先排查供电与散热',
    },
    u'物理服务器SNMP监控': {
        u'资源使用率': u'1. 登录服务器带外管理界面查看资源使用情况\n'
                        u'2. 确认是否有异常任务占用资源\n'
                        u'3. 回落后告警自动解除',
        u'硬件状态': u'1. 查看服务器温度和散热（风扇、机房环境）\n'
                      u'2. 温度回落后告警自动解除；风扇或电源有问题的更换后人工确认\n'
                      u'3. 机房环境异常时联系机房处理',
    },
    u'BCS监控': {
        u'可用性': u'1. 登录主机查看 BCS 实例进程是否存在\n'
                    u'2. 查看实例日志里的报错\n'
                    u'3. 运行时间不足 10 分钟说明实例刚重启，查看重启原因',
        u'资源使用率': u'1. 在 BCS 控制台查看内存使用和缓存命中情况\n'
                        u'2. 内存持续偏高时评估扩容或调整缓存配置\n'
                        u'3. 回落后告警自动解除',
        u'性能与容量': u'1. 查看阻塞客户端和内存碎片的趋势\n'
                        u'2. 缓存命中率偏低时检查缓存配置和访问模式\n'
                        u'3. 必要时重启实例或联系应用方',
    },
    u'BWS监控': {
        u'可用性': u'1. 登录主机查看 BWS 实例进程是否存在\n'
                    u'2. 查看实例日志里的报错信息\n'
                    u'3. 处理后告警自动解除',
        u'性能与容量': u'1. 在 BWS 控制台查看并发连接数和请求耗时\n'
                        u'2. 耗时偏高的虚拟主机或上游，检查后端服务是否响应慢\n'
                        u'3. 必要时扩容或优化后端',
    },
}
KIT_SUGGESTIONS[u'交换机监控'] = KIT_SUGGESTIONS[u'路由器监控']
# 「且」组（状态码变化 且 实际状态不等于正常值）的处理建议，按积木名结尾匹配
AND_SUGGESTIONS = {
    (u'端口状态', u'接口状态'): (
        u'1. 登录设备查看端口实际状态和最近日志（display interface / show interfaces、display logbuffer）\n'
        u'2. 核对线缆、对端端口和配置是否有人为变更\n'
        u'3. 端口恢复后告警不自动解除，确认业务正常后人工关闭'),
}

# 资源信息丰富积木（模型级）：模型 → (积木名, [(维度 ID, 取值路径, 显示名)])
# 关系 ID 以 172.30.0.232 的模型详情为准（2026-12-31 核对）：设备类的 rack → 机柜，机柜.idc → 机房；
# 部署实例类的 host → 主机，主机.serviceSets → 服务集，服务集.system → 应用系统。
DEVICE_FIELDS = [
    (u'idcName', u'rack.idc.name', u'机房'),
    (u'rackName', u'rack.name', u'机柜'),
    (u'startU', u'startU', u'起始U位'),
    (u'occupiedU', u'occupiedU', u'占用U数'),
]
INSTANCE_FIELDS = [
    (u'systemName', u'host.serviceSets.system.name', u'所属系统'),
    (u'hostName', u'host.hostname', u'部署主机'),
]
ENRICH_DESIGN = OrderedDict([
    (u'SWITCH@ONEMODEL', (u'交换机-机房机柜与U位', DEVICE_FIELDS)),
    (u'ROUTER@ONEMODEL', (u'路由器-机房机柜与U位', DEVICE_FIELDS)),
    (u'FIBERCHANNEL_SWITCH@ONEMODEL', (u'光纤交换机-机房机柜与U位', DEVICE_FIELDS)),
    (u'PHYSICAL_SERVER@ONEMODEL', (u'物理服务器-机房机柜与U位', DEVICE_FIELDS)),
    (u'STORAGE@ONEMODEL', (u'存储设备-机房机柜与U位', DEVICE_FIELDS)),
    (u'LOADBALANCER@ONEMODEL', (u'负载均衡器-机房机柜与U位', DEVICE_FIELDS)),
    (u'IBMMQ@ONEMODEL', (u'IBMMQ实例-所属系统与部署主机', INSTANCE_FIELDS)),
    (u'ORACLE@ONEMODEL', (u'Oracle实例-所属系统与部署主机', INSTANCE_FIELDS)),
    (u'BCS@ONEMODEL', (u'BES CACHE SERVER实例-所属系统与部署主机', INSTANCE_FIELDS)),
    (u'BWS@ONEMODEL', (u'BES WEB SERVER实例-所属系统与部署主机', INSTANCE_FIELDS)),
    (u'CLOUD_PROVIDER@ONEMODEL', (u'云平台账号-所属数据中心', [(u'dataCenterName', u'dataCenter.name', u'数据中心')])),
])

# 没登记的指标自动分组时按关键字找组
_AUTO_RULES = [
    (u'可用性', (u'available', u'_alive', u'collect_success', u'collect_complete', u'_reachable', u'discovery_success', u'command_success')),
    (u'日志与错误', (u'_log_', u'_logs_', u'error_count', u'_error_flag')),
    (u'资源使用率', (u'usage', u'_pct', u'util', u'percent', u'使用率', u'占用率', u'利用率')),
]


class DesignError(Exception):
    pass


# ---------------------------------------------------------------- 读指标定义、定关键维度

def kit_metrics(kit):
    u"""套件名 → hub 成品包 alias_metric.json 里的指标定义 {指标名: 定义}（取维度用）。找不到包时返回 {}。"""
    if not os.path.isdir(HUB_KITS):
        return {}
    for fn in sorted(os.listdir(HUB_KITS)):
        if not fn.endswith('.zip'):
            continue
        try:
            archive = zipfile.ZipFile(os.path.join(HUB_KITS, fn))
            names = archive.namelist()
        except (IOError, OSError, zipfile.BadZipFile):
            continue
        plugin = [n for n in names if n == "plugin.yaml" or (n.count("/") == 1 and n.endswith("/plugin.yaml"))]
        alias = [n for n in names if n == "alias_metric.json" or (n.count("/") == 1 and n.endswith("/alias_metric.json"))]
        if not plugin or not alias:
            continue
        declared = None
        for line in archive.read(plugin[0]).decode("utf-8").split("\n"):
            if line.startswith("name:"):
                declared = line.split(":", 1)[1].strip().strip("'\"")
        if declared != kit:
            continue
        return dict((row.get("name"), row) for row in json.loads(archive.read(alias[0]).decode("utf-8")) if isinstance(row, dict))
    return {}


def primary_dim(dims):
    u"""指标的关键维度 → (维度名, 中文标题)；没有关键维度返回 None。按 PRIMARY_DIMS 的先后顺序匹配。"""
    names = [dim.get("dimName") for dim in dims or [] if isinstance(dim, dict)]
    for name, title in PRIMARY_DIMS:
        if name in names:
            return name, title
    return None


# ---------------------------------------------------------------- 等级规范化、自动分组

def normalize_levels(comparator, thresholds):
    u"""阈值等级 → 只留 warning / critical：info 并入 warning、emergency 并入 critical；几档阈值相同的只留最高一档；
    没写值的等级去掉（文本指标 not_empty / is_empty 例外，它们本来就不写阈值）。"""
    empty_ok = comparator in (u'not_empty', u'is_empty')
    values = OrderedDict()
    for item in thresholds:
        level, value = item.get(u'level'), item.get(u'value')
        if not empty_ok and value is None:
            continue
        if level == u'info':
            values.setdefault(u'warning', value)
        elif level == u'emergency':
            values.setdefault(u'critical', value)
        else:
            values[level] = value
    if u'critical' in values and u'warning' in values and json.dumps(values[u'warning']) == json.dumps(values[u'critical']):
        del values[u'warning']
    if not values:
        if not empty_ok:
            raise DesignError(u'阈值都没有写值')
        values[u'warning'] = None
    return [OrderedDict([(u'level', level), (u'value', value)]) for level, value in values.items()]


def info_timing(group):
    u"""组的默认触发与解除口径 (窗口, 命中, 解除)。"""
    return GROUPS[group][u'timing']


def auto_group(metric, display, comparator):
    u"""没登记的指标自动分组：diff → 变更；再按指标名、显示名里的关键字找；都不中归「性能与容量」。"""
    if comparator in (u'diff', u'diff_day'):
        return u'变更'
    text = u'%s %s' % (metric, display or u'')
    for group, keys in _AUTO_RULES:
        if any(key in text for key in keys):
            return group
    return u'性能与容量'


# ---------------------------------------------------------------- 积木文本

def _block(key, text):
    u"""多行文本写成「|」块（导入工具的受限 YAML 写法）。"""
    lines = text.rstrip(u"\n").split(u"\n")
    return u'%s: |\n%s' % (key, u"\n".join(u"  " + line for line in lines))


def _thresholds_text(thresholds):
    parts = []
    for item in thresholds:
        value = item.get(u'value')
        if value is None:
            parts.append(item[u'level'])
        elif isinstance(value, list):
            parts.append(u'%s=[%s]' % (item[u'level'], u", ".join(u"null" if v is None else json.dumps(v) for v in value)))
        else:
            parts.append(u'%s=%s' % (item[u'level'], json.dumps(value)))
    return u"[%s]" % u", ".join(parts)


def _condition_text(cond, operator):
    rows = [u"  - metric: %s" % cond[u'metric'], u"    comparator: %s" % cond[u'comparator'],
            u"    thresholds: %s" % _thresholds_text(cond[u'thresholds'])]
    if operator == u'or':
        rows += [u"    window: %d" % cond[u'window'], u"    count: %d" % cond[u'count'], u"    recover: %d" % cond[u'recover']]
    if cond.get(u'params'):
        rows.append(u"    params:")
        rows += [u"      %s: %s" % (key, json.dumps(value)) for key, value in cond[u'params'].items()]
    if cond.get(u'unit'):
        rows.append(u"    unit: %s" % cond[u'unit'])
    return u"\n".join(rows)


def _parse(text, where):
    u"""积木文本 → 规范积木（走导入工具的解析与校验）；有任何提醒都算设计错误，生成阶段就拦住。"""
    import alert_pieces
    pieces = []
    for index, title, line0, doc in alert_pieces.load_tool().parse_text(text):
        piece, warnings = alert_pieces.load_tool().normalize_piece(index, title, line0, doc)
        if warnings:
            raise DesignError(u'%s：%s' % (where, u'；'.join(warnings)))
        pieces.append(alert_pieces.order_piece(piece))
    return pieces


# ---------------------------------------------------------------- 整形

def shape_conditions(pieces, metrics=None):
    u"""一个套件的条件积木（各生成脚本的原始输出）→ 按最佳实践整形后的积木列表（规范积木，已过导入工具的校验）。
    「且」策略原样保留（缺处理建议的补上）；「或」策略里的条件打散后重新分组。"""
    if not pieces:
        return []
    import alert_pieces
    kit = pieces[0][u'kit']
    object_id = pieces[0][u'object_id'] or u''
    kit_version = next((p.get(u'kit_version') for p in pieces if p.get(u'kit_version')), None)
    source = next((p.get(u'source') for p in pieces if p.get(u'source')), None)
    design = KIT_DESIGN.get(kit)
    if design is None:
        raise DesignError(u'套件「%s」没有在 alert_best_practice.KIT_DESIGN 里登记设计' % kit)
    if metrics is None:
        metrics = kit_metrics(kit)
    items, kept, seen = [], [], set()
    for piece in pieces:
        if piece[u'operator'] == u'and':
            kept.append(OrderedDict(piece))
            continue
        for raw in piece[u'conditions']:
            cond = OrderedDict(raw)
            metric, display = cond[u'metric'], (metrics.get(cond[u'metric']) or {}).get(u'displayName')
            timing = None
            if metric in design:
                spec = design[metric]
                if spec is None:
                    continue
                group = spec if isinstance(spec, str) else spec[0]
                if not isinstance(spec, str):
                    if spec[1]:
                        cond[u'comparator'] = spec[1]
                    if len(spec) > 2 and spec[2] is not None:
                        cond[u'thresholds'] = [OrderedDict([(u'level', level), (u'value', value)]) for level, value in spec[2].items()]
                    if len(spec) > 3:
                        timing = spec[3]
            else:
                group = auto_group(metric, display, cond[u'comparator'])
            cond[u'thresholds'] = normalize_levels(cond[u'comparator'], cond[u'thresholds'])
            if group not in GROUPS:
                raise DesignError(u'%s：%s 登记的组「%s」不存在（只能是：%s）' % (kit, metric, group, u' / '.join(GROUPS)))
            timing = timing or info_timing(group)
            # 旧模板里同一个指标在一个组里写了两条、按登记改写后变得一样的，只留一条
            signature = (group, metric, cond[u'comparator'], json.dumps(cond[u'thresholds']), timing)
            if signature in seen:
                continue
            seen.add(signature)
            items.append(dict(group=group, timing=timing, cond=cond, key=primary_dim((metrics.get(metric) or {}).get(u'dims'))))
    for extra_kit, metric, group, comparator, levels, timing in EXTRA_CONDITIONS:
        if extra_kit != kit:
            continue
        base = next((item for item in items if item[u'cond'][u'metric'] == metric), None)
        cond = OrderedDict([(u'metric', metric), (u'comparator', comparator),
                            (u'thresholds', [OrderedDict([(u'level', level), (u'value', value)]) for level, value in levels.items()])])
        for key in (u'params', u'unit'):
            if base is not None and base[u'cond'].get(key):
                cond[key] = base[u'cond'][key]
        items.append(dict(group=group, timing=timing, cond=cond, key=base[u'key'] if base else None))
    buckets = OrderedDict()
    for item in items:
        buckets.setdefault(item[u'group'], []).append(item)
    texts = []
    for group in GROUPS:
        if group not in buckets:
            continue
        members, info = buckets[group], GROUPS[group]
        # 这一组条件涉及的关键维度（去重，按 PRIMARY_DIMS 的先后）；模板里逐个列出，哪个指标有哪个维度就显示哪个
        dim_names = []
        for item in members:
            if item[u'key'] and item[u'key'][0] not in dim_names:
                dim_names.append(item[u'key'][0])
        dim_names.sort(key=lambda name: [n for n, _ in PRIMARY_DIMS].index(name))
        dim_titles = [title for name, title in PRIMARY_DIMS if name in dim_names]
        conditions = []
        for item in members:
            cond = OrderedDict([(u'metric', item[u'cond'][u'metric']), (u'comparator', item[u'cond'][u'comparator']),
                                (u'thresholds', item[u'cond'][u'thresholds'])])
            cond[u'window'], cond[u'count'], cond[u'recover'] = item[u'timing'] or info[u'timing']
            for extra in (u'params', u'unit'):
                if item[u'cond'].get(extra):
                    cond[extra] = item[u'cond'][extra]
            conditions.append(cond)
        timings = sorted(set((c[u'window'], c[u'count'], c[u'recover']) for c in conditions))
        name = u'%s-%s' % (kit, group)
        event, recover = templates(info[u'kind'], dim_names)
        if len(timings) == 1:
            timing_text = TIMING_TEXT[timings[0]]
        else:                                   # 同一组里口径不同（如硬件状态里的温度按阈值、部件状态不自动解除）：逐个口径写清各有几个条件
            timing_text = u'；'.join(u'%d 个条件%s' % (sum(1 for c in conditions if (c[u'window'], c[u'count'], c[u'recover']) == t), TIMING_TEXT[t])
                                   for t in timings)
        description = u'%s——%s。%s。' % (group, info[u'desc'], timing_text)
        if dim_titles:
            description += u'事件信息里带出%s的值（指标有这个维度时才显示）。' % u'、'.join(dim_titles)
        description += u'告警收敛 %d 分钟。' % INTERVAL
        rows = [u"type: condition", u"name: %s" % name, u"object_id: %s" % object_id, u"kit: %s" % kit]
        if kit_version:
            rows.append(u'kit_version: "%s"' % kit_version)
        if source:
            rows.append(u"source: %s" % source)
        rows.append(_block(u"description", description))
        rows += [u"operator: or", u"interval: %d" % INTERVAL]
        rows.append(_block(u"event_template", event))
        rows.append(_block(u"recover_template", recover))
        rows.append(_block(u"suggestion", (KIT_SUGGESTIONS.get(kit) or {}).get(group) or info[u'suggestion']))
        rows.append(u"conditions:")
        rows += [_condition_text(cond, u"or") for cond in conditions]
        texts.append(u"\n".join(rows))
    shaped = _parse(u"\n\n---\n\n".join(texts), kit) if texts else []
    for piece in kept:
        if not piece.get(u'suggestion'):
            for suffixes, text in AND_SUGGESTIONS.items():
                if any(piece[u'name'].endswith(suffix) for suffix in suffixes):
                    piece[u'suggestion'] = text
        if not piece.get(u'event_template'):                  # 「且」也带事件 / 解除信息（原来没写的补上；写了的不动）
            made = and_templates(piece, metrics)
            if made:
                piece[u'event_template'], piece[u'recover_template'] = made
    return shaped + kept


def and_templates(piece, metrics):
    u"""「且」策略的 (事件信息模板, 解除信息模板)；有指标的显示名取不到时返回 None（宁可不写，也不写一个取不到值的模板）。
    「且」的渲染上下文里只有 metrics（按指标显示名取的 map），写法是 232 上真实告警验证过的 {{ metrics|mvalue:'显示名'|mvalue:'value' }}。
    文本型指标（实际状态）排在最前，其余按条件顺序；解除信息不引用阈值（「且」解除时阈值为空）。"""
    rows = []
    for cond in piece[u'conditions']:
        meta = metrics.get(cond[u'metric']) or {}
        if not meta.get(u'displayName') or u"'" in meta[u'displayName']:
            return None
        rows.append(((meta.get(u'dataType') or u'') == u'string', meta[u'displayName']))
    rows.sort(key=lambda row: not row[0])                     # sorted 是稳定排序：同类型之间保持条件顺序
    text = u'，'.join(u"%s {{ metrics|mvalue:'%s'|mvalue:'value' }}" % (title, title) for _is_text, title in rows)
    return text, text


def condition_notes(pieces):
    u"""整形后各段的清单（给生成脚本写文件头用）。"""
    rows = []
    for piece in pieces:
        if piece[u'operator'] != u'or':
            rows.append(u'%s（且，%d 个条件）' % (piece[u'name'], len(piece[u'conditions'])))
            continue
        timings = sorted(set((c[u'window'], c[u'count'], c[u'recover']) for c in piece[u'conditions']))
        rows.append(u'%s（或，%d 个条件，%s）' % (piece[u'name'], len(piece[u'conditions']), u" / ".join(u"%d/%d/%d" % t for t in timings)))
    return rows


def timing_label(window, count, recover):
    u"""(窗口, 命中, 解除) → 口径的名字，写文件头用。"""
    return {INSTANT: u'1 点触发、恢复即解除', THRESHOLD: u'连续 3 点触发、1 点解除', MANUAL: u'1 点触发、不自动解除'}.get(
        (window, count, recover), u'%s/%s/%s' % (window, count, recover))


# ---------------------------------------------------------------- 资源信息丰富

def enrich_text(model_id, name, fields):
    u"""一段资源信息丰富积木 + 文件头的全文（与 hub 里其它积木文件同一种写法）。"""
    import alert_pieces
    tool = alert_pieces.load_tool()
    rows = [u"type: resource", u"name: %s" % name, u"object_id: %s" % model_id,
            _block(u"description", u'给%s的告警带出：%s' % (model_id.split("@")[0], u"、".join(label for _, _, label in fields))),
            u"fields:"]
    rows += [u"  - id: %s\n    path: %s\n    label: %s" % (i, path, label) for i, path, label in fields]
    piece = _parse(u"\n".join(rows), u'资源信息丰富 %s' % name)[0]
    notes = [
        u'告警策略积木：%s（%s）' % (name, model_id),
        u'来源：development/scripts/alert_best_practice.py 的 ENRICH_DESIGN 生成（2026-12-31 用户定的口径：设备类带出机房、机柜、U 位；其它尽量往系统上靠）。不要手改本文件。',
        u'作用：给这个模型的每条告警带出下列维度，告警详情里直接可见，通知内容模板里用 {{alertDims|mvalue:\'<维度ID>\'|join:\',\'}} 取。',
    ]
    notes += [u'  · %-14s %s（取值路径 %s）' % (i, label, path) for i, path, label in fields]
    notes.append(
        u'依据：关系 ID 以 172.30.0.232 的模型详情为准（2026-12-31 核对）。设备类都是「基础硬件设备」的子模型：入边 rack（所属机柜）→ 机柜.idc（所属机房），'
        u'起始 U 位 startU、占用 U 数 occupiedU 是实例自己的属性；部署实例类的出边 host（部署主机）→ 主机.serviceSets → 服务集.system。换环境导入前读一次目标环境的模型详情核对关系 ID。')
    notes.append(
        u'验证：只有「主机.服务集.系统.名称」这一条路径在 232 上真实告警里取到过值（hub/alert-policy/README.md 的验证记录）；'
        u'其余路径是按关系定义写的，232 上没有这些模型的实例，没有真实触发过。')
    notes += [
        u'导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。',
        u'组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。',
        u'字段与写法：formats/alert-kit/alert-policy-pieces.yaml',
    ]
    return alert_pieces.render_file([piece], notes)


def write_enrich(check_only=False):
    import alert_pieces
    folder, failed, written = os.path.join(alert_pieces.PIECES_ROOT, u'enrich'), 0, []
    if not os.path.isdir(folder):
        os.makedirs(folder)
    for model_id, (name, fields) in ENRICH_DESIGN.items():
        content, path = enrich_text(model_id, name, fields), os.path.join(folder, u'资源信息丰富_%s.txt' % model_id)
        if os.path.isfile(path) and alert_pieces._read(path) == content:
            print(u'= %s（%s）：内容相同' % (name, model_id))
        elif check_only:
            print(u'✗ %s（%s）：与登记的设计不一致（跑 write-enrich 重新生成）' % (name, model_id))
            failed += 1
        else:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content)
            written.append(path)
            print(u'✓ %s（%s）：已写出 %s' % (name, model_id, os.path.relpath(path, alert_pieces.PIECES_ROOT)))
    return 1 if failed else 0


# ---------------------------------------------------------------- 规则积木（把一个模型下的积木组合成一条规则）

# 规则名全局唯一（不分模型）、不超过 36 个字符。每个有套件级告警条件的模型一段规则积木。
# 主机另有一条手写的「主机基础资源告警」（rules/告警规则_主机基础资源告警.txt：System 默认采集任务的三组条件，232 上真实触发验证过、启用中）；
# 这里的「主机套件监控告警」只组合三个套件的条件，两条规则的条件互不重叠。
RULE_NAMES = OrderedDict([
    (u'ROUTER@ONEMODEL', u'路由器监控告警'),
    (u'SWITCH@ONEMODEL', u'交换机监控告警'),
    (u'FIBERCHANNEL_SWITCH@ONEMODEL', u'光纤交换机监控告警'),
    (u'LOADBALANCER@ONEMODEL', u'负载均衡器监控告警'),
    (u'PHYSICAL_SERVER@ONEMODEL', u'物理服务器监控告警'),
    (u'STORAGE@ONEMODEL', u'存储设备监控告警'),
    (u'IBMMQ@ONEMODEL', u'IBMMQ实例监控告警'),
    (u'ORACLE@ONEMODEL', u'Oracle实例监控告警'),
    (u'BCS@ONEMODEL', u'BES CACHE SERVER实例告警'),
    (u'BWS@ONEMODEL', u'BES WEB SERVER实例告警'),
    (u'CLOUD_PROVIDER@ONEMODEL', u'云平台账号监控告警'),
    (u'HOST', u'主机套件监控告警'),
])
MODEL_TITLES = {
    u'ROUTER@ONEMODEL': u'路由器', u'SWITCH@ONEMODEL': u'交换机', u'FIBERCHANNEL_SWITCH@ONEMODEL': u'光纤交换机',
    u'LOADBALANCER@ONEMODEL': u'负载均衡器', u'PHYSICAL_SERVER@ONEMODEL': u'物理服务器', u'STORAGE@ONEMODEL': u'存储设备',
    u'IBMMQ@ONEMODEL': u'IBMMQ实例', u'ORACLE@ONEMODEL': u'Oracle实例', u'BCS@ONEMODEL': u'BES CACHE SERVER实例',
    u'BWS@ONEMODEL': u'BES WEB SERVER实例', u'CLOUD_PROVIDER@ONEMODEL': u'云平台账号', u'HOST': u'主机',
}
# 一个模型上有多个采集套件、一台设备只能由其中一个套件采集的模型：规则里两套条件都带上，另一套件指标上的条件不会触发。
SHARED_MODELS = {
    u'SWITCH@ONEMODEL': u'metricbeat 型的「通用交换机监控」与 Python 型的「交换机监控」（规则里的条件是 Python 型的指标）',
    u'STORAGE@ONEMODEL': u'「SVC监控套件」与「存储设备SNMP监控-存储模型」',
    u'PHYSICAL_SERVER@ONEMODEL': u'「物理服务器IPMI监控」「物理服务器Redfish监控套件」「物理服务器SNMP监控」',
    u'HOST': u'主机上的采集任务不止一个；这条规则的条件是「主机Ping监控」「主机部署实例监控」「操作系统SNMP监控」的指标',
}
RULE_PRIORITY = 100             # 与手写的「主机基础资源告警」相同


def rule_design(root=None):
    u"""读 hub/alert-policy 里现有的积木，按模型归并 → [(规则积木, 文件头说明行)]。
    一个模型一段规则积木：引用这个模型下各套件的全部告警条件、全部资源信息丰富。监控范围与通知策略沿用这个模型上手写的规则积木所用的
    （模型级的积木本来就是给这个模型的规则共用的；模型上没有手写规则时用模型下全部的）。
    已经被手写的规则积木引用的条件不再组合进来（主机的 System 三组属于「主机基础资源告警」）——同一段条件不挂在两条规则上。规则默认不启用。"""
    import alert_pieces
    root = root or alert_pieces.PIECES_ROOT
    by_model, hand_rules = OrderedDict(), []
    for path in alert_pieces.iter_files(root):
        for piece, _warnings in alert_pieces.read_pieces(path):
            if piece[u'kind'] == u'rule':                      # 本模块生成的规则积木不参与「已经被谁引用」的判断
                if piece[u'name'] not in RULE_NAMES.values():
                    hand_rules.append(piece)
            else:
                by_model.setdefault(piece[u'object_id'], []).append(piece)

    def joined(rules, key):
        names = []
        for rule in rules:
            for name in (rule.get(key) or []):
                if name not in names:
                    names.append(name)
        return names

    rules = []
    for model_id, name in RULE_NAMES.items():
        pieces = by_model.get(model_id, [])
        own_rules = [r for r in hand_rules if r[u'object_id'] == model_id]
        taken = set(n for r in hand_rules for n in (r.get(u'conditions') or []))
        conditions = [p for p in pieces if p[u'kind'] == u'condition' and p.get(u'kit') and p[u'name'] not in taken]
        if not conditions:
            raise DesignError(u'模型 %s 下没有可以组合的套件级告警条件积木' % model_id)
        enrich = [p for p in pieces if p[u'kind'] == u'fill' and p.get(u'type') == u'resource']
        if own_rules:
            targets = [p for p in pieces if p[u'kind'] == u'target' and p[u'name'] in joined(own_rules, u'targets')]
            notifies = [p for p in pieces if p[u'kind'] == u'notify' and p[u'name'] in joined(own_rules, u'notifies')]
        else:
            targets = [p for p in pieces if p[u'kind'] == u'target']
            notifies = [p for p in pieces if p[u'kind'] == u'notify']
        kits = []
        for p in conditions:
            if p[u'kit'] not in kits:
                kits.append(p[u'kit'])
        labels = []
        for p in enrich:
            for field in p[u'fields']:
                if field[u'label'] not in labels:
                    labels.append(field[u'label'])
        description = u'%s 的告警条件（%d 段）' % (u'、'.join(kits), len(conditions))
        if labels:
            description += u'；告警带出%s' % u'、'.join(labels)
        if notifies:
            description += u'；通知策略：%s' % u'、'.join(p[u'name'] for p in notifies)
        piece = OrderedDict([(u'kind', u'rule'), (u'type', u'rule'), (u'name', name), (u'object_id', model_id),
                             (u'description', description), (u'priority', RULE_PRIORITY), (u'enabled', False)])
        if targets:
            piece[u'targets'] = [p[u'name'] for p in targets]
        piece[u'conditions'] = [p[u'name'] for p in conditions]
        if enrich:
            piece[u'enrich'] = [p[u'name'] for p in enrich]
        if notifies:
            piece[u'notifies'] = [p[u'name'] for p in notifies]
        rules.append((alert_pieces.order_piece(piece), rule_notes(piece, kits, labels, conditions, enrich, targets, notifies, own_rules)))
    return rules


def rule_notes(piece, kits, labels, conditions, enrich, targets, notifies, own_rules=()):
    u"""规则积木文件的说明注释（每一行一条，render_file 会在前面加「# 」）。"""
    model_id = piece[u'object_id']
    lines = [
        u'告警策略积木：%s（%s）的告警规则' % (MODEL_TITLES[model_id], model_id),
        u'来源：由 development/scripts/alert_best_practice.py 的 write-rules 生成（把这个模型下各套件的积木组合成一条规则），不要手改本文件——'
        u'这个模型下套件的积木变了就重新生成。',
        u'「%s」= %d 段告警条件%s%s：' % (piece[u'name'], len(conditions), (u' + %d 段告警丰富' % len(enrich)) if enrich else u"",
                                      (u' + 监控范围' if targets else u"") + (u' + 通知策略' if notifies else u"")),
        u'  · 告警条件   %s' % u'；'.join(p[u'name'] for p in conditions),
    ]
    if enrich:
        lines.append(u'  · 告警丰富   %s（%s）' % (u'、'.join(p[u'name'] for p in enrich), u'、'.join(labels)))
    if targets:
        lines.append(u'  · 监控范围   %s' % u'、'.join(u'%s（%s）' % (p[u'name'], {u'all': u'全部实例', u'search': u'按条件筛选', u'constant': u'指定实例'}.get(p.get(u'scope'), p.get(u'scope'))) for p in targets))
    if notifies:
        lines.append(u'  · 通知策略   %s' % u'、'.join(p[u'name'] for p in notifies))
    lines.append(u'  条件都来自套件级积木（%s），各自的事件信息、解除信息、处理建议、触发与解除口径见那些文件。' % u'、'.join(kits))
    if own_rules:
        lines.append(u'这个模型上手写的规则积木（%s）已经引用的条件不在这条规则里，同一段条件不挂在两条规则上；监控范围与通知策略沿用它所用的。'
                     % u'、'.join(r[u'name'] for r in own_rules))
    lines.append(u'优先级 %d：同一个实例同一个指标有多条告警策略时，高优先级覆盖低优先级。这个模型上还有别的规则带着相同指标的条件策略时，'
                 u'只启用其中一条，或者想清楚由哪条覆盖（formats/alert-kit/alert-policy-pieces.yaml 的 compose.principle）。' % RULE_PRIORITY)
    if model_id == u'HOST':
        lines.append(u'主机另有一条手写的「主机基础资源告警」（System 默认采集任务的 CPU、内存、文件系统三组条件），与本规则的条件互不重叠。')
    if not targets:
        lines.append(u'这个模型没有监控范围积木：规则对该模型的全部实例生效。')
    if not notifies:
        lines.append(u'这个模型没有通知策略积木：规则启用后只产生告警、不发通知；要通知，先在 notify/ 下加通知策略积木，再重新生成本文件。')
    if model_id in SHARED_MODELS:
        lines.append(u'这个模型上有多个采集套件：%s。规则里把各套件的条件都带上了，一台设备只由其中一个套件采集，别的套件指标上的条件不会触发。' % SHARED_MODELS[model_id])
    lines.append(u'导入后规则默认不启用（enabled: false）：核对策略与阈值、建好采集任务之后，在「告警规则」列表里启用。'
                 u'用积木改已启用的规则时，不写 enabled 就保持启用状态。')
    lines.append(u'导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」。本文件引用的积木要先导入（或平台上已有同名策略），'
                 u'也可以把它们与本文件拼在一段文本里一起导入（规则段放在最后）。')
    lines.append(u'字段与写法：formats/alert-kit/alert-policy-pieces.yaml')
    return lines


def write_rules(check_only=False):
    u"""按 rule_design 生成 / 核对 hub/alert-policy/rules/ 下的规则积木（一个规则一个文件）。手写的规则积木不在这里管。"""
    import alert_pieces
    failed, written = 0, []
    for piece, notes in rule_design():
        text = alert_pieces.render_file([piece], notes)
        parsed = alert_pieces.read_text(text)                     # 先用导入工具解析一遍：写出去的必须能导入、没有提醒
        if len(parsed) != 1 or parsed[0][1]:
            raise DesignError(u'规则积木「%s」生成后通不过导入工具的检查：%s' % (piece[u'name'], parsed[0][1] if parsed else u"解析不出积木"))
        path = alert_pieces.piece_path(u'rule', piece[u'name'])
        if os.path.isfile(path) and alert_pieces._read(path) == text:
            print(u'= %s（%s）：内容相同' % (piece[u'name'], piece[u'object_id']))
        elif check_only:
            print(u'✗ %s（%s）：与按现有积木生成的结果不一致（跑 write-rules 重新生成）' % (piece[u'name'], piece[u'object_id']))
            failed += 1
        else:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            written.append(path)
            print(u'✓ %s（%s）：%d 段告警条件，已写出 %s' % (piece[u'name'], piece[u'object_id'], len(piece[u'conditions']),
                                                    os.path.relpath(path, alert_pieces.PIECES_ROOT)))
    print(u'%s %d 段规则积木：内容相同 %d，%s %d' % (u'核对' if check_only else u'生成', len(RULE_NAMES),
                                               len(RULE_NAMES) - failed - len(written), u'不一致' if check_only else u'新写出', failed if check_only else len(written)))
    return 1 if failed else 0


# ---------------------------------------------------------------- 命令行

def show(kits):
    import alert_pieces
    root, unknown = os.path.join(alert_pieces.PIECES_ROOT, u'conditions'), []
    for fn in sorted(os.listdir(root)):
        kit = fn[len(u"告警条件_"): -len(".txt")]
        if (kits and kit not in kits) or kit not in KIT_DESIGN:
            continue
        original = [piece for piece, _ in alert_pieces.read_pieces(os.path.join(root, fn))]
        shaped = shape_conditions(original)
        print(u'## %s（%s）：原来 %d 段 %d 个条件 → %d 段 %d 个条件' % (
            kit, original[0][u'object_id'], len(original), sum(len(p[u'conditions']) for p in original),
            len(shaped), sum(len(p[u'conditions']) for p in shaped)))
        for piece in shaped:
            print(u'   %s' % piece[u'name'])
            for cond in piece[u'conditions']:
                timing = u'%s/%s/%s' % (cond.get(u'window', u'-'), cond.get(u'count', u'-'), cond.get(u'recover', u'-'))
                if piece[u'operator'] == u'or' and cond[u'metric'] not in KIT_DESIGN[kit]:
                    unknown.append(u'%s / %s → %s' % (kit, cond[u'metric'], piece[u'name']))
                print(u'      %-52s %-12s %-26s %s' % (cond[u'metric'], cond[u'comparator'], _thresholds_text(cond[u'thresholds']), timing))
    if unknown:
        print(u'\n没在 KIT_DESIGN 里登记、走了自动分组的条件（请补登记）：')
        for row in unknown:
            print(u'   %s' % row)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=u"告警积木的最佳实践设计口径（详细说明见 -h）")
    sub = parser.add_subparsers(dest=u"command")
    one = sub.add_parser(u"show", help=u"读 hub 里现有的条件积木，打印整形后的分组结果")
    one.add_argument(u"kits", nargs=u"*", help=u"套件名（不给 = 全部）")
    two = sub.add_parser(u"write-enrich", help=u"按 ENRICH_DESIGN 生成 / 核对资源信息丰富积木")
    two.add_argument(u"--check", action=u"store_true", help=u"只核对，不写文件")
    sub.add_parser(u"list-enrich", help=u"列出登记的资源信息丰富积木")
    three = sub.add_parser(u"write-rules", help=u"按模型生成 / 核对规则积木（把这个模型下各套件的告警条件、告警丰富组合成一条规则）")
    three.add_argument(u"--check", action=u"store_true", help=u"只核对，不写文件")
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    if args.command == u"show":
        return show(args.kits)
    if args.command == u"write-enrich":
        return write_enrich(args.check)
    if args.command == u"write-rules":
        return write_rules(args.check)
    for model_id, (name, fields) in ENRICH_DESIGN.items():
        print(u'%s\t%s\t%s' % (model_id, name, u"、".join(label for _, _, label in fields)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
