#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""生成「Oracle监控」套件：指标定义、plugin.yaml、告警条件积木和可导入 ZIP。

单一事实源：指标目录（METRICS）、参数（PARAMETERS）、告警规则（RULES）、Zabbix 映射
（ITEM_MAP / 规则的 zabbix 匹配串）全部写在本文件，产物全部由此生成——
指标三件套 JSON、plugin.yaml、告警条件积木引用的是同一份数据，不会各说各话。

  2. 告警条件积木：条件只在本脚本定义一次（alert_conditions() 的 55 条）。构建时经 development/scripts/alert_pieces.py 写到
     hub/alert-policy/conditions/告警条件_Oracle监控.txt（内容相同不写盘）；写出前由 scripts/alert_best_practice.py 按最佳实践整形：
     按值比较的条件按问题类型（可用性 / 状态 / 资源使用率 / 性能与容量 / 硬件状态 / 变更 / 日志与错误）各成一段「或」积木，
等级只用 warning / critical，触发与解除按类型统一，每段带事件信息、解除信息模板和处理建议；
     哪个指标进哪一段、比较器与阈值怎么调整，登记在 alert_best_practice.KIT_DESIGN。
     套件包里不再放 alertRule，也不再配套告警规则模板；
Zabbix 比对不再是 xlsx：python3 build_oracle_monitor_kit.py --check 做覆盖自检（监控项 / 触发器全部映射到规则、规则引用闭合），
逐条的对应关系看 RULES 里每条规则的 zabbix 匹配串与 note。

用法:
  python3 build_oracle_monitor_kit.py                 # 生成源目录定义 + 积木 + ZIP 与 sha256（落 tmp/oracle-monitoring-build/）
  python3 build_oracle_monitor_kit.py --skip-zip      # 只刷新源目录定义与积木，不打包
  python3 build_oracle_monitor_kit.py --check         # 只做 Zabbix 覆盖自检 + 校验开发目录与积木文件，不写任何文件
  python3 build_oracle_monitor_kit.py --install       # 全量生成，另把 ZIP 复制到 hub/monitor-kits/

退出码: 0=成功；1=Zabbix 覆盖自检失败（有监控项/触发器未被映射，或规则引用了不存在的指标）、校验失败或缺少文件；2=参数错误。
不连接任何环境；只写开发目录、输出目录、积木文件，--install 时另写 hub/monitor-kits/。
"""
import argparse
import hashlib
import json
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))      # 让构建脚本能 import 同目录的 alert_pieces、alert_status_and、dim_display_names
import alert_pieces  # noqa: E402
import alert_status_and  # noqa: E402
import dim_display_names  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[4]
KIT = ROOT / "monitor-kits/oracle-monitoring"
HUB = ROOT.parent / "hub/monitor-kits"
FACTS = ROOT / "tests/monitor-kits/fixtures/oracle/zabbix_facts.json"
VALIDATOR = ROOT / "scripts/validate_monitor_kit.py"

NAME = "Oracle监控"
VERSION = "0.1.7"
OBJECT_ID = "ORACLE@ONEMODEL"
SOURCE = "build_oracle_monitor_kit.py"
CATEGORY = "数据库"
SUPPORTED_PLATFORMS = ("Linux",)
ZIP_NAME = "监控套件_%s_%s.zip" % (NAME, VERSION)
DEFAULT_OUTPUT = REPO_ROOT / "tmp" / "oracle-monitoring-build"
PIECE_NAME = "Oracle监控-常规阈值"
PIECE_NOTES = [
    u"告警策略积木：%s（%s）" % (NAME, OBJECT_ID),
    u"来源：套件「%s」%s；由 development/scripts/%s 生成，不要手改——改条件请改构建脚本后重新构建。" % (NAME, VERSION, SOURCE),
    u"导入：平台工具「告警策略积木导入」，操作类型先选「预览」看计划、再选「导入」，把本文件内容整段粘贴到「积木文本」。",
    u"组合：导入后到「告警规则」编辑页 → 添加策略 → 绑定已有策略 → 按名称选择。",
    u"字段与写法：formats/alert-kit/alert-policy-pieces.yaml",
]
PIECE_DESCRIPTION = (
    "Oracle数据库默认告警；逐条对齐Zabbix导出的6个Oracle模板64条触发器：表空间90/95、分配占比90、"
    "ASM 90/95、会话/进程/数据文件使用率80%、PGA 90%、并发80%、锁会话20%、长锁>3、共享池<5%、"
    "可切换REDO<3、运行时长<10分钟、密码到期<7天、税务节点连接数200/3000与表空间剩余30GB/10GB、"
    "10类日志关键字；阈值类按3点窗口(采集间隔建议1分钟，比Zabbix的5分钟触发更早)。标记「补充」的为Zabbix之外的策略。"
)

# 维度：进程目标（监听名或实例名）四元组；数据库级指标追加 dbInstance；日志为主机级
BASE_DIMS = ("oracleInstanceId", "instanceName", "hostIp", "port")
DB_DIMS = BASE_DIMS + ("dbInstance",)
HOST_DIMS = ("oracleInstanceId", "hostIp")
LISTENER_INST_DIMS = BASE_DIMS + ("serviceName", "dbInstance")
DBNAME_DIMS = DB_DIMS + ("dbName",)
PDB_DIMS = DB_DIMS + ("pdbName",)
ARCHIVE_DIMS = DB_DIMS + ("destName",)
TBS_DIMS = DB_DIMS + ("tablespace",)
ASM_DIMS = DB_DIMS + ("diskGroup",)
NODE_DIMS = DB_DIMS + ("racNode",)

# ---------------------------------------------------------------------------
# 指标目录：(key, 中文名, 说明, 单位, 指标集, 维度)
# 前缀 Oracle-：内置「Oracle监控套件」在 ORACLE@ONEMODEL 下已有 89 个中文别名，
# (displayName, objectId) 唯一索引不允许重名，稳定前缀避免冲突。
# ---------------------------------------------------------------------------
METRICS = (
    # 采集状态
    ("oracle_collect_success", "Oracle-采集成功", "本轮数据库采集是否成功；1成功，0失败（预检失败或主查询未执行）", "", "采集状态", BASE_DIMS),
    ("oracle_ping", "Oracle-数据库连接状态", "sqlplus认证预检结果；1可连接，0不可连接（对应Zabbix oracle.ping）", "", "采集状态", BASE_DIMS),
    ("oracle_port_status", "Oracle-监听端口状态", "进程主端口TCP可达；1可达，0不可达（对应Zabbix net.tcp.service）", "", "采集状态", BASE_DIMS),
    ("oracle_process_port_total", "Oracle-进程端口总数", "进程processList.ports中的端口数量", "个", "采集状态", BASE_DIMS),
    ("oracle_process_port_reachable", "Oracle-进程端口可达数", "进程端口中TCP可达的数量", "个", "采集状态", BASE_DIMS),
    ("oracle_last_error_code", "Oracle-最近错误码", "最近一次连接失败的ORA错误码数值；0正常，-1配置缺失（未填监控账号或无法确定连接目标）", "", "采集状态", BASE_DIMS),
    ("oracle_db_instance_count", "Oracle-数据库实例数", "本进程目标本轮采集到的数据库实例数量", "个", "采集状态", BASE_DIMS),
    ("oracle_metric_error_count", "Oracle-查询失败段数", "本轮SQL查询失败的段数（多为视图权限缺失）；0正常", "段", "采集状态", BASE_DIMS),
    # 监听器
    ("oracle_listener_process_count", "Oracle-监听进程数", "本机匹配tnslsnr <监听名>的进程数（仅本地执行节点；远程或无法读取为-1）", "个", "监听器", BASE_DIMS),
    ("oracle_listener_status", "Oracle-监听器状态", "lsnrctl status结果；1运行，0未运行，-1不可获取", "", "监听器", BASE_DIMS),
    ("oracle_listener_uptime_seconds", "Oracle-监听器运行时长", "lsnrctl status中的监听器运行时长", "s", "监听器", BASE_DIMS),
    ("oracle_listener_service_count", "Oracle-注册服务数", "监听器已注册服务数", "个", "监听器", BASE_DIMS),
    ("oracle_listener_instance_total", "Oracle-注册实例数", "监听器已注册实例数", "个", "监听器", BASE_DIMS),
    ("oracle_listener_instance_ready", "Oracle-就绪实例数", "监听器注册状态为READY的实例数", "个", "监听器", BASE_DIMS),
    ("oracle_listener_instance_not_ready", "Oracle-非就绪实例数", "监听器注册状态非READY的实例数", "个", "监听器", BASE_DIMS),
    ("oracle_listener_instance_status", "Oracle-注册实例状态", "监听器上的实例注册状态；1 READY，0其他", "", "监听器", LISTENER_INST_DIMS),
    # 实例信息
    ("oracle_instance_status", "Oracle-实例状态", "实例状态；1 STARTED，2 MOUNTED，3 OPEN，4 OPEN MIGRATE，0未知", "", "实例信息", DB_DIMS),
    ("oracle_archiver_state", "Oracle-归档进程状态", "归档进程状态；1 STOPPED，2 STARTED，3 FAILED，0未知", "", "实例信息", DB_DIMS),
    ("oracle_instance_role", "Oracle-实例角色", "1 PRIMARY_INSTANCE，2 SECONDARY_INSTANCE，0未知", "", "实例信息", DB_DIMS),
    ("oracle_uptime", "Oracle-实例运行时长", "实例启动至今的秒数", "s", "实例信息", DB_DIMS),
    ("oracle_process_count", "Oracle-进程数", "v$process进程数", "个", "实例信息", DB_DIMS),
    ("oracle_datafiles_count", "Oracle-数据文件数", "v$datafile数据文件数", "个", "实例信息", DB_DIMS),
    ("oracle_redo_logs_available", "Oracle-可切换REDO日志数", "状态为INACTIVE/UNUSED、可切换的REDO日志数", "个", "实例信息", DB_DIMS),
    ("oracle_instance_name_sig", "Oracle-实例名签名", "v$instance.instance_name的数值签名；实例名变化时值变化", "", "实例信息", DB_DIMS),
    ("oracle_instance_host_sig", "Oracle-实例主机名签名", "v$instance.host_name的数值签名；主机名变化时值变化", "", "实例信息", DB_DIMS),
    ("oracle_version_sig", "Oracle-版本签名", "数据库版本字符串的数值签名；版本变化时值变化", "", "实例信息", DB_DIMS),
    # 系统参数
    ("oracle_session_limit", "Oracle-会话上限", "sessions初始化参数", "个", "系统参数", DB_DIMS),
    ("oracle_processes_limit", "Oracle-进程上限", "processes初始化参数", "个", "系统参数", DB_DIMS),
    ("oracle_db_files_limit", "Oracle-数据文件上限", "db_files初始化参数", "个", "系统参数", DB_DIMS),
    # 资源使用率（Zabbix 触发器表达式的比值，落为独立指标）
    ("oracle_sessions_usage_pct", "Oracle-会话使用率", "会话总数/会话上限*100", "%", "资源使用率", DB_DIMS),
    ("oracle_processes_usage_pct", "Oracle-进程使用率", "进程数/进程上限*100", "%", "资源使用率", DB_DIMS),
    ("oracle_datafiles_usage_pct", "Oracle-数据文件使用率", "数据文件数/数据文件上限*100", "%", "资源使用率", DB_DIMS),
    ("oracle_pga_usage_pct", "Oracle-PGA使用率", "PGA已用/PGA目标*100", "%", "资源使用率", DB_DIMS),
    # 会话
    ("oracle_session_active_user", "Oracle-活动用户会话数", "status=ACTIVE且type=USER的会话数", "个", "会话", DB_DIMS),
    ("oracle_session_inactive_user", "Oracle-非活动用户会话数", "status=INACTIVE且type=USER的会话数", "个", "会话", DB_DIMS),
    ("oracle_session_active_background", "Oracle-活动后台会话数", "status=ACTIVE且type非USER的后台会话数", "个", "会话", DB_DIMS),
    ("oracle_session_count", "Oracle-会话总数", "v$session会话总数（含后台）", "个", "会话", DB_DIMS),
    ("oracle_session_lock_rate", "Oracle-锁定会话率", "被阻塞会话数/会话总数*100", "%", "会话", DB_DIMS),
    ("oracle_session_concurrency_rate", "Oracle-并发等待率", "近15分钟ASH中Concurrency等待按CPU核数归一化的比率；需诊断包视图权限", "%", "会话", DB_DIMS),
    ("oracle_session_long_time_locked", "Oracle-长时间锁定会话数", "被阻塞且已等待超过lockMaxTime秒的会话数", "个", "会话", DB_DIMS),
    ("oracle_blocked_session_count", "Oracle-被阻塞会话数", "blocking_session非空的会话总数", "个", "会话", DB_DIMS),
    ("oracle_node_session_active", "Oracle-节点活动会话数", "gv$session按实例统计的ACTIVE会话数（RAC节点，racNode为实例号）", "个", "会话", NODE_DIMS),
    ("oracle_node_session_inactive", "Oracle-节点非活动会话数", "gv$session按实例统计的INACTIVE会话数（RAC节点，racNode为实例号）", "个", "会话", NODE_DIMS),
    # 系统指标（V$SYSMETRIC 60 秒组，指标名与 Zabbix 同名）
    ("oracle_active_parallel_sessions", "Oracle-活动并行会话数", "V$SYSMETRIC Active Parallel Sessions", "", "系统指标", DB_DIMS),
    ("oracle_active_serial_sessions", "Oracle-活动串行会话数", "V$SYSMETRIC Active Serial Sessions", "", "系统指标", DB_DIMS),
    ("oracle_active_sessions", "Oracle-平均活动会话数", "V$SYSMETRIC Average Active Sessions", "", "系统指标", DB_DIMS),
    ("oracle_buffer_cache_hit_ratio", "Oracle-缓冲区缓存命中率", "(逻辑读-物理读)/逻辑读", "%", "系统指标", DB_DIMS),
    ("oracle_cursor_cache_hit_ratio", "Oracle-游标缓存命中率", "游标缓存命中/软解析", "%", "系统指标", DB_DIMS),
    ("oracle_database_cpu_time_ratio", "Oracle-数据库CPU时间比", "数据库CPU时间/DB Time", "%", "系统指标", DB_DIMS),
    ("oracle_database_wait_time_ratio", "Oracle-数据库等待时间比", "等待时间/DB Time", "%", "系统指标", DB_DIMS),
    ("oracle_disk_sorts", "Oracle-每秒磁盘排序", "每秒落盘排序次数", "Rps", "系统指标", DB_DIMS),
    ("oracle_enqueue_timeouts_rate", "Oracle-每秒队列超时", "每秒enqueue超时次数", "Rps", "系统指标", DB_DIMS),
    ("oracle_gc_cr_block_received_rate", "Oracle-每秒全局缓存块接收", "每秒GC CR block接收数", "Rps", "系统指标", DB_DIMS),
    ("oracle_cache_blocks_corrupt", "Oracle-全局缓存损坏块数", "互联过程中发生损坏或校验失败的块数", "个", "系统指标", DB_DIMS),
    ("oracle_cache_blocks_lost", "Oracle-全局缓存丢失块数", "全局缓存丢失块数", "个", "系统指标", DB_DIMS),
    ("oracle_library_cache_hit_ratio", "Oracle-库缓存命中率", "Hits/Pins", "%", "系统指标", DB_DIMS),
    ("oracle_logons_rate", "Oracle-每秒登录次数", "每秒登录尝试次数", "Rps", "系统指标", DB_DIMS),
    ("oracle_long_table_scans_rate", "Oracle-每秒长表扫描", "每秒长表扫描次数", "Rps", "系统指标", DB_DIMS),
    ("oracle_memory_sorts_ratio", "Oracle-内存排序比", "内存排序占全部排序的比例", "%", "系统指标", DB_DIMS),
    ("oracle_physical_read_bytes_rate", "Oracle-每秒物理读字节", "每秒物理读字节数", "Bps", "系统指标", DB_DIMS),
    ("oracle_physical_reads_rate", "Oracle-每秒物理读次数", "每秒物理读次数", "Rps", "系统指标", DB_DIMS),
    ("oracle_physical_write_bytes_rate", "Oracle-每秒物理写字节", "每秒物理写字节数", "Bps", "系统指标", DB_DIMS),
    ("oracle_physical_writes_rate", "Oracle-每秒物理写次数", "每秒物理写次数", "Rps", "系统指标", DB_DIMS),
    ("oracle_rows_per_sort", "Oracle-每次排序行数", "全部排序的平均每次排序行数", "", "系统指标", DB_DIMS),
    ("oracle_service_response_time", "Oracle-SQL服务响应时间", "SQL服务响应时间", "s", "系统指标", DB_DIMS),
    ("oracle_shared_pool_free", "Oracle-共享池空闲率", "共享池空闲内存占比（口径同Zabbix：排除library cache等）", "%", "系统指标", DB_DIMS),
    ("oracle_temp_space_used", "Oracle-临时空间使用量", "临时空间使用量", "B", "系统指标", DB_DIMS),
    ("oracle_sorts_per_user_call", "Oracle-每用户调用排序数", "每次用户调用的排序次数", "", "系统指标", DB_DIMS),
    ("oracle_user_rollbacks_rate", "Oracle-每秒用户回滚", "每秒用户回滚次数", "Rps", "系统指标", DB_DIMS),
    # PGA
    ("oracle_total_pga_allocated", "Oracle-PGA已分配", "total PGA allocated", "B", "PGA", DB_DIMS),
    ("oracle_total_pga_used", "Oracle-PGA已使用", "total PGA inuse", "B", "PGA", DB_DIMS),
    ("oracle_total_pga_freeable", "Oracle-PGA可释放", "total freeable PGA memory", "B", "PGA", DB_DIMS),
    ("oracle_pga_target", "Oracle-PGA目标", "aggregate PGA target parameter", "B", "PGA", DB_DIMS),
    ("oracle_pga_global_bound", "Oracle-PGA全局内存上限", "global memory bound", "B", "PGA", DB_DIMS),
    # SGA
    ("oracle_sga_buffer_cache", "Oracle-SGA缓冲区缓存", "buffer cache", "B", "SGA", DB_DIMS),
    ("oracle_sga_fixed", "Oracle-SGA固定区", "fixed SGA", "B", "SGA", DB_DIMS),
    ("oracle_sga_java_pool", "Oracle-SGA Java池", "java pool", "B", "SGA", DB_DIMS),
    ("oracle_sga_large_pool", "Oracle-SGA大池", "large pool", "B", "SGA", DB_DIMS),
    ("oracle_sga_log_buffer", "Oracle-SGA日志缓冲", "log buffer", "B", "SGA", DB_DIMS),
    ("oracle_sga_shared_pool", "Oracle-SGA共享池", "shared pool（口径同Zabbix：不含library cache、dictionary cache、free memory、sql area）", "B", "SGA", DB_DIMS),
    # 快速恢复区
    ("oracle_fra_space_limit", "Oracle-快速恢复区空间上限", "v$recovery_file_dest.space_limit", "B", "快速恢复区", DB_DIMS),
    ("oracle_fra_space_used", "Oracle-快速恢复区已用空间", "v$recovery_file_dest.space_used", "B", "快速恢复区", DB_DIMS),
    ("oracle_fra_space_reclaimable", "Oracle-快速恢复区可回收空间", "v$recovery_file_dest.space_reclaimable", "B", "快速恢复区", DB_DIMS),
    ("oracle_fra_number_of_files", "Oracle-快速恢复区文件数", "v$recovery_file_dest.number_of_files", "个", "快速恢复区", DB_DIMS),
    ("oracle_fra_usable_pct", "Oracle-快速恢复区可用率", "100-(已用-可回收)/上限*100", "%", "快速恢复区", DB_DIMS),
    ("oracle_fra_restore_point", "Oracle-恢复点数", "v$restore_point数量", "个", "快速恢复区", DB_DIMS),
    # 数据库
    ("oracle_db_open_mode", "Oracle-数据库打开状态", "1 MOUNTED，2 READ WRITE，3 READ ONLY，4 READ ONLY WITH APPLY，5 MIGRATE，0未知", "", "数据库", DBNAME_DIMS),
    ("oracle_db_role", "Oracle-数据库角色", "1 SNAPSHOT STANDBY，2 LOGICAL STANDBY，3 PHYSICAL STANDBY，4 PRIMARY，5 FAR SYNC，0未知", "", "数据库", DBNAME_DIMS),
    ("oracle_db_force_logging", "Oracle-强制日志", "数据库是否开启强制日志；1是，0否", "", "数据库", DBNAME_DIMS),
    ("oracle_db_log_mode", "Oracle-日志模式", "0 NOARCHIVELOG，1 ARCHIVELOG，2 MANUAL，0未知", "", "数据库", DBNAME_DIMS),
    ("oracle_force_logging_off_in_archivelog", "Oracle-归档库未开强制日志", "归档模式下未开启强制日志；1是，0否（对应Zabbix复合触发器 force_logging=0 and log_mode=1）", "", "数据库", DBNAME_DIMS),
    # PDB
    ("oracle_pdb_open_mode", "Oracle-PDB打开状态", "可插拔数据库打开状态；编码同数据库打开状态", "", "PDB", PDB_DIMS),
    # 归档
    ("oracle_archivelog_log_status", "Oracle-归档目的状态", "归档目的地状态；3 VALID，2 DEFERRED，1 ERROR，0未知", "", "归档", ARCHIVE_DIMS),
    ("oracle_archivelog_log_sequence", "Oracle-归档日志序列号", "目的地最近一次归档的REDO日志序列号", "", "归档", ARCHIVE_DIMS),
    ("oracle_archivelog_error_flag", "Oracle-归档错误标志", "归档目的地存在错误文本；1是，0否（Zabbix为文本指标Error）", "", "归档", ARCHIVE_DIMS),
    # 表空间
    ("oracle_tbs_alloc_bytes", "Oracle-表空间已分配字节", "数据文件当前大小合计", "B", "表空间", TBS_DIMS),
    ("oracle_tbs_max_bytes", "Oracle-表空间最大字节", "数据文件可扩展上限合计", "B", "表空间", TBS_DIMS),
    ("oracle_tbs_free_bytes", "Oracle-表空间空闲字节", "已分配空间中的空闲字节", "B", "表空间", TBS_DIMS),
    ("oracle_tbs_used_bytes", "Oracle-表空间已用字节", "已分配减空闲", "B", "表空间", TBS_DIMS),
    ("oracle_tbs_used_file_pct", "Oracle-表空间使用率(按文件)", "已用字节/已分配字节*100", "%", "表空间", TBS_DIMS),
    ("oracle_tbs_used_pct", "Oracle-表空间分配占比", "已分配字节/最大字节*100", "%", "表空间", TBS_DIMS),
    ("oracle_tbs_status", "Oracle-表空间状态", "1 ONLINE，2 OFFLINE，3 READ ONLY，0未知", "", "表空间", TBS_DIMS),
    ("oracle_tbs_allow_free_bytes", "Oracle-表空间可扩展剩余字节", "最大字节-已用字节（税务模板EXTENT_FREE_BYTES口径）", "B", "表空间", TBS_DIMS),
    ("oracle_tbs_extent_alarm_level", "Oracle-表空间剩余空间告警级别", "已分配占比>90%且可扩展剩余<=30GB为1；>=90%且<=10GB为2；否则0", "", "表空间", TBS_DIMS),
    ("oracle_tbs_file_count", "Oracle-表空间文件数", "表空间数据文件/临时文件数量", "个", "表空间", TBS_DIMS),
    # ASM 磁盘组
    ("oracle_asm_total_size", "Oracle-ASM磁盘组总大小", "total_mb按冗余度折算后的可用容量", "B", "ASM磁盘组", ASM_DIMS),
    ("oracle_asm_free_size", "Oracle-ASM磁盘组空闲大小", "usable_file_mb", "B", "ASM磁盘组", ASM_DIMS),
    ("oracle_asm_used_pct", "Oracle-ASM磁盘组使用率", "100-usable_file_mb/(total_mb/冗余度)*100", "%", "ASM磁盘组", ASM_DIMS),
    ("oracle_asm_offline_disk_count", "Oracle-ASM磁盘组离线盘数", "v$asm_diskgroup.offline_disks", "个", "ASM磁盘组", ASM_DIMS),
    # 监控账号
    ("oracle_user_expire_password", "Oracle-监控账号密码剩余有效天数", "当前监控账号密码距过期的天数；不过期为999（对应Zabbix user.info/user_expire_password）", "天", "监控账号", DB_DIMS),
    # 日志关键字（主机级；仅本地执行节点可读日志时输出）
    ("oracle_log_crs_1607", "Oracle-日志CRS-1607命中数", "近logWindowMinutes分钟内CRS alert.log出现CRS-1607（节点被驱逐/脑裂）的条目数", "条", "日志关键字", HOST_DIMS),
    ("oracle_log_crs_1608", "Oracle-日志CRS-1608命中数", "近logWindowMinutes分钟内CRS alert.log出现CRS-1608（本节点被驱逐/脑裂）的条目数", "条", "日志关键字", HOST_DIMS),
    ("oracle_log_crs_1612", "Oracle-日志CRS-1612命中数", "近logWindowMinutes分钟内CRS alert.log出现CRS-1612（心跳丢失超50%/即将脑裂）的条目数", "条", "日志关键字", HOST_DIMS),
    ("oracle_log_crs_2412", "Oracle-日志CRS-2412命中数", "近logWindowMinutes分钟内CRS alert.log出现CRS-2412（节点时间与集群时间不一致）的条目数", "条", "日志关键字", HOST_DIMS),
    ("oracle_log_crs_5011", "Oracle-日志CRS-5011命中数", "近logWindowMinutes分钟内CRS alert.log出现CRS-5011（资源检测失败）的条目数", "条", "日志关键字", HOST_DIMS),
    ("oracle_log_crs_5504", "Oracle-日志CRS-5504命中数", "近logWindowMinutes分钟内CRS alert.log出现CRS-5504（节点DOWN）的条目数", "条", "日志关键字", HOST_DIMS),
    ("oracle_log_crs_7503", "Oracle-日志CRS-7503命中数", "近logWindowMinutes分钟内CRS alert.log出现CRS-7503（crsd检测到节点间通信问题）的条目数", "条", "日志关键字", HOST_DIMS),
    ("oracle_log_ora_27072", "Oracle-日志ORA-27072命中数", "近logWindowMinutes分钟内数据库alert日志出现ORA-27072（文件I/O错误/空间不足）的条目数", "条", "日志关键字", HOST_DIMS),
    ("oracle_log_rman_03002", "Oracle-日志RMAN-03002命中数", "近logWindowMinutes分钟内RMAN日志出现RMAN-03002（命令执行失败）的条目数", "条", "日志关键字", HOST_DIMS),
    ("oracle_log_rman_03009", "Oracle-日志RMAN-03009命中数", "近logWindowMinutes分钟内RMAN日志出现RMAN-03009（命令执行失败）的条目数", "条", "日志关键字", HOST_DIMS),
)
METRIC_KEYS = [row[0] for row in METRICS]

# ---------------------------------------------------------------------------
# 参数：(name, valueType, default, display, displayName, description, optional, use, isFromSecret, isEncrypt)
# ---------------------------------------------------------------------------
PARAMETERS = (
    ("instanceId", "string", "$.instanceId", False, "Oracle实例ID", "取ORACLE实例instanceId，用于指标维度", False, "collectParams", False, False),
    ("hostIp", "string", "$.ip", True, "数据库地址(监听IP)", "默认取实例ip，sqlplus连接该地址，可远程；监听不在主机IP上（VIP、SCAN IP等）时在此手动改成监听实际监听的地址", False, "collectParams", False, False),
    ("instanceIp", "string", "$.ip", False, "实例主机IP", "取实例ip；只用于判断执行节点是否数据库主机（决定是否执行lsnrctl、读进程和日志），不受连接地址修改影响", True, "collectParams", False, False),
    ("processList", "string", "$.processList", False, "进程结构", "取processList单元素dict JSON；从cmdline解析监听名或实例名、取user作为sqlplus执行用户、取ports作为端口", True, "collectParams", False, False),
    ("installPath", "string", "$.installPath", False, "安装路径", "取实例installPath；为空时按<installPath>/bin定位sqlplus/lsnrctl", True, "collectParams", False, False),
    ("sid", "string", "$.sid", False, "实例SID", "取实例sid属性；进程名解析不出实例名时作为连接目标", True, "collectParams", False, False),
    ("ports", "string", "$.ports", False, "监听端口列表", "取实例ports属性(JSON数组字符串)；进程端口为空时的端口回退来源", True, "collectParams", False, False),
    ("username", "string", "", True, "数据库监控账号", "Oracle监控账号，手填；需具备会话与本文档所列视图的只读权限", True, "collectParams", False, False),
    ("password", "string", "", True, "密码", "监控账号密码；推荐配合密钥实例(secretName)走密钥管理链路；密码经stdin传给sqlplus，不进命令行、日志和文件", True, "collectParams", True, True),
    ("secretName", "string", "", True, "密钥实例名称", "推荐填写：密钥管理中密钥实例名称，键名须为password、值为base64(明文密码)；平台从密钥管理取值并解码后注入", True, "collectorParams", False, False),
    ("serviceName", "string", "", True, "服务名", "手填后按SERVICE_NAME连接；为空时按SID连接（监听进程自动发现已注册实例，实例进程取进程名）", True, "collectParams", False, False),
    ("instanceName", "string", "", True, "实例名(覆盖)", "手填后强制以该实例名(SID)连接，并作为指标instanceName维度；为空时取进程名", True, "collectParams", False, False),
    ("port", "string", "", True, "端口(覆盖)", "手填后强制使用该端口；为空时依次取进程ports、实例ports、1521", True, "collectParams", False, False),
    ("runUser", "string", "", True, "执行用户(覆盖)", "手填后强制以该系统用户执行sqlplus/lsnrctl；为空时取进程运行用户", True, "collectParams", False, False),
    ("oracleHome", "string", "", True, "ORACLE_HOME(覆盖)", "手填后按<ORACLE_HOME>/bin定位sqlplus/lsnrctl；为空时依次按进程命令路径、installPath、环境变量、常见目录探测", True, "collectParams", False, False),
    ("collectDatabase", "string", "true", True, "采集数据库指标", "默认true；设为false只做监听/端口/进程检查，不连接数据库", True, "collectParams", False, False),
    ("lockMaxTime", "int", "600", True, "长锁判定秒数", "被阻塞会话等待超过该秒数计入长时间锁定会话；对应Zabbix宏 {$ORACLE.SESSION.LOCK.MAX.TIME}，范围1-86400", True, "collectParams", False, False),
    ("tablespaceFilter", "string", ".*", True, "表空间过滤正则", "仅采集名称匹配该正则的表空间；对应Zabbix宏 {$ORACLE.TABLESPACE.NAME.MATCHES}", True, "collectParams", False, False),
    ("tablespaceExclude", "string", "", True, "表空间排除正则", "排除名称匹配该正则的表空间；对应Zabbix宏 {$ORACLE.TABLESPACE.NAME.NOT_MATCHES}，为空不排除", True, "collectParams", False, False),
    ("dbNameExclude", "string", "PDB\\$SEED", True, "PDB排除正则", "排除名称匹配该正则的PDB；对应Zabbix宏 {$ORACLE.DBNAME.NOT_MATCHES}，为空不排除", True, "collectParams", False, False),
    ("logPaths", "string", "", True, "日志路径", "可选，每行一个glob；为空时自动探测ADR告警日志(*/diag/{crs,rdbms,asm})与/home/*/rman_*.log；仅本地执行节点有效", True, "collectParams", False, False),
    ("logWindowMinutes", "int", "10", True, "日志时间窗(分钟)", "统计近N分钟内的日志关键字命中；默认10覆盖Zabbix 5分钟采集+5分钟驻留，范围1-1440", True, "collectParams", False, False),
    ("preflightTimeout", "int", "5", True, "预检超时(秒)", "sqlplus认证预检超时；失败即跳过本轮全量采集，范围1-30", True, "collectParams", False, False),
    ("commandTimeout", "int", "30", True, "命令超时(秒)", "sqlplus主查询与lsnrctl超时，范围5-120", True, "collectParams", False, False),
    ("authBackoffSeconds", "int", "600", True, "认证失败退避(秒)", "同一目标认证失败(ORA-01017/28000等)后在该时间内不再重试登录，避免触发Oracle账号锁定；0关闭，范围0-86400", True, "collectParams", False, False),
    ("dedupeWindowSeconds", "int", "10", True, "同实例去重窗口(秒)", "同一数据库实例的多个进程组在该时间内只真实采集一次，其余复用结果；0关闭，范围0-60", True, "collectParams", False, False),
    ("localMode", "string", "auto", True, "本地模式判定", "auto按本机地址判断执行节点是否数据库主机；on/true强制本地(采集进程数与日志)；off/false强制远程", True, "collectParams", False, False),
    ("logLevel", "string", "ERROR", True, "日志级别", "默认ERROR成功时只输出指标JSON；DEBUG逐步打印每条命令(参数/stdin全文/返回码/耗时/原始输出)、每次解析与决策的依据、最终输出全量，并在末尾给出[DIAGNOSIS]症状/原因/处理建议，整体按COLLECT_ERROR:协议输出到stdout(前端任务输出整段可复制)，指标JSON保留在METRICS:之后；可选DEBUG/INFO/WARN/ERROR；任何级别都不含密码", True, "collectParams", False, False),
)

# ---------------------------------------------------------------------------
# 告警规则：metric, type, threshold, alertCount, recoverCount, detectWindow, levels
# zabbix = 触发器事实的 expr_normalized 子串（日志类另配 log_code 匹配描述）
# 窗口：Zabbix min/max(5m) → 5点窗口；last() → 单点。级别：信息→info，警告→warning，
# 一般严重/严重/灾难→critical（多条事实取最高）。
# ---------------------------------------------------------------------------
# 窗口：Zabbix min/max(5m) 的阈值类条件 → 3 点窗口；last() → 单点。
#   3 点是 Hub 既有模板（含平台导出底版）验证过的最大窗口：采集间隔 1 分钟时即「持续 3 分钟」，
#   比 Zabbix 的 5 分钟触发更早，阈值不变，不会少报。要与 Zabbix 的 5 分钟逐点对齐时把 WZ 改成 (5, 1, 5)
#   并同步模板级 F3/K3，但窗口 5 未经前端 Excel 导入验证。
WZ = (3, 1, 3)   # Zabbix min/max(5m) 阈值类：3 点窗口
W1 = (1, 1, 1)   # 单点


def threshold(metric, ctype, threshold_, window, levels, zabbix=(), note="", rid="", log_code=""):
    return {"metric": metric, "type": ctype, "threshold": threshold_, "alertCount": window[0],
            "recoverCount": window[1], "detectWindow": window[2], "levels": levels,
            "zabbix": list(zabbix), "note": note, "id": rid, "log_code": log_code}


def diff(metric, level, zabbix=(), note="", rid=""):
    return {"metric": metric, "type": "diff", "threshold": None, "alertCount": 1,
            "recoverCount": 0, "detectWindow": 1, "levels": [(level, None)],
            "zabbix": list(zabbix), "note": note, "id": rid, "log_code": ""}


LOG_CODES = (
    # (关键字, 指标key, 级别, 日志类别, 含义)  —— TEMP_PBC_DB_ORACLE_LOG 10 条 logrt 监控项逐条对应
    ("CRS-1607", "oracle_log_crs_1607", "critical", "crs", "节点被驱逐，脑裂"),
    ("CRS-1608", "oracle_log_crs_1608", "critical", "crs", "本节点被驱逐，脑裂"),
    ("CRS-1612", "oracle_log_crs_1612", "critical", "crs", "心跳包丢失超50%，即将脑裂"),
    ("CRS-2412", "oracle_log_crs_2412", "warning", "crs", "本地时间与集群时间不一致"),
    ("CRS-5011", "oracle_log_crs_5011", "critical", "crs", "检测资源失败"),
    ("CRS-5504", "oracle_log_crs_5504", "critical", "crs", "节点DOWN事件"),
    ("CRS-7503", "oracle_log_crs_7503", "warning", "crs", "crsd检测到节点间通信问题"),
    ("ORA-27072", "oracle_log_ora_27072", "critical", "db", "空间不足/文件I/O错误"),
    ("RMAN-03002", "oracle_log_rman_03002", "warning", "rman", "RMAN执行命令失败"),
    ("RMAN-03009", "oracle_log_rman_03009", "warning", "rman", "RMAN执行命令失败"),
)

RULES = (
    # ================= 可用性 =================
    threshold("oracle_ping", "equal", 0, W1, [("critical", 0)], ["oracle.ping.last()=0"],
              "数据库无法访问；PBC为严重、官方Agent2为灾难，取critical", "R01"),
    threshold("oracle_collect_success", "equal", 0, W1, [("critical", 0)], ["oracle.uptime.nodata"],
              "Zabbix「Failed to fetch info data」无数据触发器(官方Agent2信息/30分钟，官方ODBC警告/5分钟，税务灾难/5分钟)；"
              "平台条件无法按时长分档，以采集失败指标承载并取最高级别critical；连接失败另见R01", "R02"),
    threshold("oracle_port_status", "equal", 0, W1, [("critical", 0)], ["net.tcp.service.max(#3)=0"],
              "监听端口不可达；Zabbix为最近3次(30s间隔)均为0且监听进程在，模板取单点，灵敏度不低于Zabbix", "R03"),
    threshold("oracle_listener_process_count", "equal", 0, W1, [("critical", 0)], ["proc.num.max(#3)=0"],
              "LISTENER进程未运行；Zabbix为最近3次最大值为0，模板取单点；-1(不可获取)不触发", "R04"),
    threshold("oracle_uptime", "smaller_than", 600, W1, [("warning", 600)], ["oracle.uptime.last()<10m"],
              "实例重启(运行时长<10分钟)；PBC/官方为信息、税务为警告，取warning", "R05"),
    # ================= 阈值类（Zabbix min/max(5m) → 3点窗口）=================
    threshold("oracle_redo_logs_available", "smaller_than", 3, WZ, [("warning", 3)],
              ["oracle.redo_logs_available.max(5m) < 3", "oracle.redolog.info.max(5m) < 3"],
              "可切换REDO日志少于 {$ORACLE.REDO.MIN.WARN}=3", "R06"),
    threshold("oracle_session_lock_rate", "bigger_than", 20, WZ, [("warning", 20)], ["oracle.session_lock_rate.min(5m) > 20"],
              "锁定会话率超过 {$ORACLE.SESSIONS.LOCK.MAX.WARN}=20%", "R07"),
    threshold("oracle_session_long_time_locked", "bigger_than", 3, WZ, [("warning", 3)], ["oracle.session_long_time_locked.min(5m) > 3"],
              "长锁会话(等待>{$ORACLE.SESSION.LOCK.MAX.TIME}=600秒)超过 {$ORACLE.SESSION.LONG.LOCK.MAX.WARN}=3", "R08"),
    threshold("oracle_session_concurrency_rate", "bigger_than", 80, WZ, [("warning", 80)], ["oracle.session_concurrency_rate.min(5m) > 80"],
              "并发等待率超过 {$ORACLE.CONCURRENCY.MAX.WARN}=80%", "R09"),
    threshold("oracle_sessions_usage_pct", "bigger_than", 80, WZ, [("warning", 80)],
              ["oracle.session_count.min(5m) * 100 / oracle.session_limit.last() > 80"],
              "会话使用率超过 {$ORACLE.SESSIONS.MAX.WARN}=80%（Zabbix为两指标比值，套件落为独立指标）", "R10"),
    threshold("oracle_processes_usage_pct", "bigger_than", 80, WZ, [("warning", 80)],
              ["oracle.proc.stats.min(5m) * 100 / oracle.processes_limit.last() > 80",
               "oracle.processes_count.min(5m) * 100 / oracle.processes_limit.last() > 80"],
              "进程使用率超过 {$ORACLE.PROCESSES.MAX.WARN}=80%", "R11"),
    threshold("oracle_datafiles_usage_pct", "bigger_than", 80, WZ, [("warning", 80)],
              ["oracle.datafiles.stats.min(5m) * 100 / oracle.db_files_limit.last() > 80",
               "oracle.db_files_count.min(5m) * 100 / oracle.db_files_limit.last() > 80"],
              "数据文件使用率超过 {$ORACLE.DB.FILE.MAX.WARN}=80%", "R12"),
    threshold("oracle_pga_usage_pct", "bigger_than", 90, WZ, [("warning", 90)],
              ["oracle.total_pga_used.min(5m) * 100 / oracle.pga_target.last() > 90"],
              "PGA使用率超过 {$ORACLE.PGA.USE.MAX.WARN}=90%", "R13"),
    threshold("oracle_shared_pool_free", "smaller_than", 5, WZ, [("warning", 5)], ["oracle.shared_pool_free.max(5m)<5"],
              "共享池空闲率低于 {$ORACLE.SHARED.FREE.MIN.WARN}=5%", "R14"),
    threshold("oracle_user_expire_password", "smaller_than", 7, W1, [("warning", 7)],
              ["oracle.user.info.last()", "oracle.user_expire_password.last()"],
              "监控账号密码将过期：少于 {$ORACLE.EXPIRE.PASSWORD.MIN.WARN} 天（宏值被导出脱敏，取官方默认7）", "R15"),
    threshold("oracle_asm_used_pct", "bigger_than", 90, WZ, [("warning", 90), ("critical", 95)],
              ["oracle.asm_used_pct.min(5m)>90", "oracle.asm_used_pct.min(5m)>95"],
              "ASM磁盘组使用率：{$ORACLE.ASM.USED.PCT.MAX.WARN}=90 warning、{$ORACLE.ASM.USED.PCT.MAX.HIGH}=95 critical", "R16"),
    threshold("oracle_tbs_used_file_pct", "bigger_than", 90, WZ, [("warning", 90), ("critical", 95)],
              ["oracle.tbs_used_file_pct.min(5m)>90", "oracle.tbs_used_file_pct.min(5m)>95"],
              "表空间使用率(按文件)：{$ORACLE.TBS.USED.PCT.MAX.WARN}=90 warning、{$ORACLE.TBS.USED.PCT.MAX.HIGH}=95 critical", "R17"),
    threshold("oracle_tbs_used_pct", "bigger_than", 90, WZ, [("critical", 90)], ["oracle.tbs_used_pct.min(5m)>90"],
              "表空间分配占比：Zabbix在>90同时配警告(USED.PCT.MAX.WARN=90)和严重(UTIL.PCT.MAX.HIGH=90)，同阈值取最高级别critical", "R18"),
    threshold("oracle_tbs_extent_alarm_level", "bigger_than", 0, W1, [("warning", 1), ("critical", 2)],
              ["oracle.tbs_used_pct.last()>90 and", "oracle.tbs_used_pct.last()>=90 and"],
              "税务复合条件：分配占比>90且可扩展剩余<=30GB(警告)；>=90且<=10GB(严重)。Zabbix严重条件引用的宏名 {$EXTENT_WARN_FULL_FREE_BYTES} 未定义，按 {$EXTENT_FULL_FREE_BYTES}=10GiB 落地", "R19"),
    # ================= 状态类 =================
    threshold("oracle_tbs_status", "equal", 2, W1, [("warning", 2)], ["oracle.tbs_status.last()=2"], "表空间离线", "R20"),
    diff("oracle_tbs_status", "info", ["oracle.tbs_status.last(#1)<>oracle.tbs_status.last(#2)"], "表空间状态变化", "R21"),
    threshold("oracle_db_open_mode", "equal", 1, W1, [("warning", 1)], ["oracle.db_open_mode.last()=1"], "数据库处于MOUNT状态", "R22"),
    diff("oracle_db_open_mode", "info", ["oracle.db_open_mode.last(#1)<>oracle.db_open_mode.last(#2)"], "数据库打开状态变化", "R23"),
    threshold("oracle_pdb_open_mode", "equal", 1, W1, [("warning", 1)], ["oracle.pdb_open_mode.last()=1"], "PDB处于MOUNT状态", "R24"),
    diff("oracle_pdb_open_mode", "info", ["oracle.pdb_open_mode.last(#1)<>oracle.pdb_open_mode.last(#2)"], "PDB打开状态变化", "R25"),
    diff("oracle_db_role", "info", ["oracle.db_role.last(#1)<>oracle.db_role.last(#2)"], "数据库角色变化", "R26"),
    threshold("oracle_force_logging_off_in_archivelog", "equal", 1, W1, [("warning", 1)],
              ["oracle.db_force_logging.last() = 0 and oracle.db_log_mode.last() = 1"],
              "Zabbix复合条件 force_logging=0 且 log_mode=1，套件落为独立指标", "R27"),
    threshold("oracle_archivelog_log_status", "smaller_than", 2, W1, [("critical", 2)], ["oracle.archivelog_log_status.last()<2"],
              "日志归档无效(目的地非VALID/DEFERRED)；PBC一般严重、官方严重，取critical", "R28"),
    diff("oracle_instance_name_sig", "info", ["oracle.instance_name.last(#1)<>oracle.instance_name.last(#2)"],
         "实例名变化（Zabbix为字符项diff，套件以数值签名承载）", "R29"),
    diff("oracle_instance_host_sig", "info", ["oracle.instance_hostname.last(#1)<>oracle.instance_hostname.last(#2)"],
         "实例主机名变化（税务模板中该触发器为停用状态）", "R30"),
    diff("oracle_version_sig", "info", ["oracle.version.last(#1)<>oracle.version.last(#2)"], "版本变化", "R31"),
    threshold("oracle_node_session_active", "bigger_than", 200, W1, [("warning", 200)],
              ["oracle.session.active1.last()>200", "oracle.session.active2.last()>200"],
              "税务：节点活动连接数 > {$ORACLE.ACTIVE.CONNECT.WARN}=200（节点1/2落为racNode维度）", "R32"),
    threshold("oracle_node_session_inactive", "bigger_than", 2999, W1, [("warning", 2999)],
              ["oracle.session.inactive1.last()>=3000", "oracle.session.inactive2.last()>=3000"],
              "税务：节点不活动连接数 >= {$ORACLE.INACTIVE.CONNECT.WARN}=3000；平台无>=条件，计数为整数，用 >2999 等价表达", "R33"),
) + tuple(
    threshold(metric, "bigger_than", 0, W1, [(level, 0)], ["logrt.nodata(5m)=0"],
              "Zabbix logrt 监控项命中关键字即告警（%s：%s）" % (code, desc), "R%02d" % (34 + index), code)
    for index, (code, metric, level, _kind, desc) in enumerate(LOG_CODES)
) + (
    # ================= 补充策略（Zabbix 导出之外，生产上线前按业务调整）=================
    threshold("oracle_instance_status", "unequal", 3, W1, [("warning", 3)], [], "补充：实例非OPEN（STARTED/MOUNTED/MIGRATE）", "X01"),
    threshold("oracle_archiver_state", "equal", 3, W1, [("critical", 3)], [], "补充：归档进程FAILED", "X02"),
    threshold("oracle_fra_usable_pct", "smaller_than", 10, WZ, [("warning", 10), ("critical", 5)], [], "补充：快速恢复区可用率低于10%/5%（写满会导致数据库挂起）", "X03"),
    threshold("oracle_cache_blocks_lost", "bigger_than", 0, W1, [("warning", 0)], [], "补充：全局缓存丢失块", "X04"),
    threshold("oracle_cache_blocks_corrupt", "bigger_than", 0, W1, [("critical", 0)], [], "补充：全局缓存损坏块", "X05"),
    threshold("oracle_asm_offline_disk_count", "bigger_than", 0, W1, [("critical", 0)], [], "补充：ASM磁盘组存在离线盘", "X06"),
    threshold("oracle_blocked_session_count", "bigger_than", 0, (3, 1, 3), [("warning", 0)], [], "补充：被阻塞会话连续3点存在", "X07"),
    threshold("oracle_listener_status", "equal", 0, W1, [("critical", 0)], [], "补充：lsnrctl status 不可用/监听未运行；-1(不可获取)不触发", "X08"),
    threshold("oracle_listener_instance_status", "unequal", 1, W1, [("warning", 1)], [], "补充：监听器上实例注册状态非READY", "X09"),
    threshold("oracle_listener_instance_not_ready", "bigger_than", 0, (3, 1, 3), [("warning", 0)], [], "补充：监听器存在非就绪实例连续3点", "X10"),
    threshold("oracle_archivelog_error_flag", "bigger_than", 0, W1, [("warning", 0)], [], "补充：归档目的地存在错误文本", "X11"),
    threshold("oracle_metric_error_count", "bigger_than", 0, W1, [("info", 0)], [], "补充：存在查询失败的SQL段（多为视图权限缺失，见DEBUG日志）", "X12"),
)

# ---------------------------------------------------------------------------
# Zabbix 监控项 → 套件指标。未列入 SPECIAL 的 oracle.<suffix> 默认映射到 oracle_<suffix>。
# ---------------------------------------------------------------------------
_CONTAINERS = {
    "db.odbc.get": "官方ODBC模板的SQL主监控项（8个主项）；叶子指标逐行对应",
    "oracle.archive.info": "主监控项容器 → 归档目的地指标",
    "oracle.cdb.info": "主监控项容器 → 数据库指标",
    "oracle.diskgroups.stats": "主监控项容器 → ASM磁盘组指标",
    "oracle.fra.stats": "主监控项容器 → 快速恢复区指标",
    "oracle.instance.info": "主监控项容器 → 实例信息指标",
    "oracle.pdb.info": "主监控项容器 → PDB指标",
    "oracle.pga.stats": "主监控项容器 → PGA指标",
    "oracle.sessions.stats": "主监控项容器 → 会话指标",
    "oracle.sga.stats": "主监控项容器 → SGA指标",
    "oracle.sys.metrics": "主监控项容器 → V$SYSMETRIC 系统指标",
    "oracle.sys.params": "主监控项容器 → sessions/processes/db_files 上限",
    "oracle.ts.stats": "主监控项容器 → 表空间指标",
}
_LOG_KEYS = tuple(code[1] for code in LOG_CODES)
ITEM_SPECIAL = {
    "logrt": (_LOG_KEYS, "TEMP_PBC_DB_ORACLE_LOG 的 10 个 logrt 监控项，按关键字逐条对应；Zabbix为5分钟增量命中，套件为时间窗内命中条数"),
    "net.tcp.service": (("oracle_port_status",), "TCP端口探测"),
    "proc.num": (("oracle_listener_process_count",), "Zabbix匹配命令行 tnslsnr LISTENER；套件按监听名精确匹配，仅本地执行节点可取，远程为-1"),
    "oracle.datafiles.stats": (("oracle_datafiles_count",), "Agent2 模板的独立监控项 Datafiles count"),
    "oracle.db_files_count": (("oracle_datafiles_count",), "ODBC/税务模板的 DATAFILE::Count"),
    "oracle.proc.stats": (("oracle_process_count",), "Agent2 模板的独立监控项 Number of processes"),
    "oracle.processes_count": (("oracle_process_count",), "ODBC/税务模板的 PROC::Procnum"),
    "oracle.redolog.info": (("oracle_redo_logs_available",), "Agent2 模板的独立监控项"),
    "oracle.redo_logs_available": (("oracle_redo_logs_available",), "ODBC/税务模板的 REDO::Available"),
    "oracle.user.info": (("oracle_user_expire_password",), "Agent2 模板的独立监控项 User's expire password"),
    "oracle.user_expire_password": (("oracle_user_expire_password",), "ODBC/税务模板的 USER::Expire password"),
    "oracle.instance.role": (("oracle_instance_role",), "键名含点号的特例"),
    "oracle.instance_name": (("oracle_instance_name_sig",), "Zabbix为字符项；平台指标值须数值，以稳定数值签名承载（值变化=实例名变化）"),
    "oracle.instance_hostname": (("oracle_instance_host_sig",), "Zabbix为字符项；以数值签名承载"),
    "oracle.version": (("oracle_version_sig",), "Zabbix为字符项；以数值签名承载"),
    "oracle.archivelog_error": (("oracle_archivelog_error_flag",), "Zabbix为文本项 Error；以有无错误文本的标志承载"),
    "oracle.session.active1": (("oracle_node_session_active",), "税务节点1；套件以 racNode 维度承载全部节点"),
    "oracle.session.active2": (("oracle_node_session_active",), "税务节点2；套件以 racNode 维度承载全部节点"),
    "oracle.session.inactive1": (("oracle_node_session_inactive",), "税务节点1；套件以 racNode 维度承载全部节点"),
    "oracle.session.inactive2": (("oracle_node_session_inactive",), "税务节点2；套件以 racNode 维度承载全部节点"),
}

METRIC_SOURCE = {
    "采集状态": "sqlplus -S -L /nolog 认证预检；TCP端口探测",
    "监听器": "lsnrctl status <监听名>；/proc 进程扫描(本地)",
    "实例信息": "v$instance / v$database / v$process / v$datafile / v$log",
    "系统参数": "v$system_parameter",
    "资源使用率": "由实例/系统参数指标计算",
    "会话": "v$session / v$active_session_history / gv$session",
    "系统指标": "v$sysmetric (GROUP_ID=2)",
    "PGA": "v$pgastat",
    "SGA": "v$sgastat（聚合口径同Zabbix官方SQL）",
    "快速恢复区": "v$recovery_file_dest / v$restore_point",
    "数据库": "v$database",
    "PDB": "v$pdbs（12c及以上）",
    "归档": "v$archive_dest",
    "表空间": "dba_data_files / dba_tablespaces / dba_free_space / dba_temp_files / gv$sort_segment",
    "ASM磁盘组": "v$asm_diskgroup（需ASM访问权限）",
    "监控账号": "dba_users（当前会话账号）",
    "日志关键字": "ADR alert.log / rman_*.log 文件扫描（仅本地执行节点）",
}

MACROS = (
    ("{$ORACLE.TBS.USED.PCT.MAX.WARN}", "90", "表空间使用率(按文件)警告阈值%"),
    ("{$ORACLE.TBS.USED.PCT.MAX.HIGH}", "95", "表空间使用率(按文件)严重阈值%"),
    ("{$ORACLE.TBS.UTIL.PCT.MAX.WARN}", "80", "表空间分配占比警告阈值%；模板内无触发器引用"),
    ("{$ORACLE.TBS.UTIL.PCT.MAX.HIGH}", "90", "表空间分配占比严重阈值%"),
    ("{$ORACLE.ASM.USED.PCT.MAX.WARN}", "90", "ASM磁盘组使用率警告阈值%"),
    ("{$ORACLE.ASM.USED.PCT.MAX.HIGH}", "95", "ASM磁盘组使用率严重阈值%"),
    ("{$ORACLE.CONCURRENCY.MAX.WARN}", "80", "并发等待率阈值%"),
    ("{$ORACLE.PROCESSES.MAX.WARN}", "80", "进程使用率阈值%"),
    ("{$ORACLE.SESSIONS.MAX.WARN}", "80", "会话使用率阈值%"),
    ("{$ORACLE.DB.FILE.MAX.WARN}", "80", "数据文件使用率阈值%"),
    ("{$ORACLE.PGA.USE.MAX.WARN}", "90", "PGA使用率阈值%"),
    ("{$ORACLE.SESSIONS.LOCK.MAX.WARN}", "20", "锁定会话率阈值%"),
    ("{$ORACLE.SESSION.LONG.LOCK.MAX.WARN}", "3", "长锁会话数阈值"),
    ("{$ORACLE.SESSION.LOCK.MAX.TIME}", "600", "长锁判定秒数"),
    ("{$ORACLE.SHARED.FREE.MIN.WARN}", "5", "共享池空闲率下限%"),
    ("{$ORACLE.REDO.MIN.WARN}", "3", "可切换REDO日志数下限"),
    ("{$ORACLE.EXPIRE.PASSWORD.MIN.WARN}", "<导出脱敏>", "监控账号密码到期提醒天数；取官方默认7"),
    ("{$ORACLE.PORT}", "1521", "Oracle监听端口"),
    ("{$ORACLE.ACTIVE.CONNECT.WARN}", "200", "税务：节点活动连接数阈值"),
    ("{$ORACLE.INACTIVE.CONNECT.WARN}", "3000", "税务：节点不活动连接数阈值"),
    ("{$EXTENT_WARN_FREE_BYTES}", "32212254720", "税务：表空间可扩展剩余警告上限(30GiB)"),
    ("{$EXTENT_FULL_FREE_BYTES}", "10747904000", "税务：表空间可扩展剩余严重上限(10GiB)"),
    ("{$EXTENT_WARN_FULL_FREE_BYTES}", "未定义", "税务严重触发器引用的宏名，模板中不存在；按 {$EXTENT_FULL_FREE_BYTES} 落地"),
    ("{$ORACLE.TABLESPACE.NAME.MATCHES}", ".*", "表空间发现过滤正则"),
    ("{$ORACLE.TABLESPACE.NAME.NOT_MATCHES}", "CHANGE_IF_NEEDED", "表空间发现排除正则(占位值)"),
    ("{$ORACLE.DBNAME.NOT_MATCHES}", "PDB$SEED", "数据库发现排除正则"),
)

LEVEL_RANK = {"info": 0, "warning": 1, "critical": 2}
PRIORITY_LEVEL = {"信息": "info", "警告": "warning", "一般严重": "critical", "严重": "critical", "灾难": "critical"}


# ---------------------------------------------------------------------------
# 定义文件
# ---------------------------------------------------------------------------
def dim_rows(names):
    # 维度显示名取共用的对照表（按维度名查），表里没有登记的维度名直接报错，不写英文
    return [{"dimDisplayName": dim_display_names.dim_display_name(name), "dimName": name, "isArray": False,
             "originDimName": name} for name in names]


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_definitions():
    metric_sets = [{"name": name} for name in sorted({row[4] for row in METRICS})]
    origins, aliases = [], []
    for key, display, description, unit, metric_set, dims in METRICS:
        origins.append({
            "agentType": "easyops", "dataType": "double", "instanceId": "", "key": key,
            "labels": list(dims), "metricType": "gauge",
            "tagDefine": [{"name": name, "readOnly": False} for name in dims],
        })
        aliases.append({
            "agentType": "easyops", "dataType": "double", "description": description,
            "dims": dim_rows(dims), "displayName": display, "expression": "",
            "metricSet": [metric_set], "name": key, "objectId": OBJECT_ID,
            "originalMetrics": [key], "type": "normal", "unit": unit,
        })
    write_json(KIT / "metric_set.json", metric_sets)
    write_json(KIT / "origin_metric.json", origins)
    write_json(KIT / "alias_metric.json", aliases)
    write_json(KIT / "resource_discovery_define.json", [{
        "objectId": OBJECT_ID, "category": "平台资源.数据库", "type": "ARTIFACT_INST@ONEMODEL",
    }])


def render_param(row):
    name, value_type, default, display, display_name, description, optional, use, from_secret, encrypt = row
    rendered_default = str(default).lower() if value_type == "bool" else json.dumps(str(default), ensure_ascii=False)
    return (
        '  - {name: %s, valueType: %s, defaultValue: %s, display: %s, displayName: "%s", '
        'description: "%s", use: %s, optional: %s, isFromSecret: %s, isEncrypt: %s, extraArgs: null}' % (
            name, value_type, rendered_default, str(display).lower(), display_name, description,
            use, str(optional).lower(), str(from_secret).lower(), str(encrypt).lower())
    )


def plugin_yaml():
    lines = [
        "# Oracle监控 plugin.yaml：关联现网内置模型 ORACLE@ONEMODEL（不修改模型）。",
        "# 参数经 EASYOPS_COLLECTOR_<name> 注入；processList 由 collector_service 按进程展开，",
        "# 每个进程组拿到单 dict JSON，脚本据此得到监听名/实例名、sqlplus 执行用户与端口。",
        "# password 为 Secret 加密手填（isFromSecret+isEncrypt），必须配套 secretName 参数。",
        "# hostIp 是 sqlplus 的连接地址，任务里可见可改（监听在 VIP / SCAN IP 上时不等于主机 IP）；",
        "# instanceIp 取实例 ip，只用于判断执行节点是否数据库主机。",
        "type: simple-script",
        "name: %s" % NAME,
        'version: "%s"' % VERSION,
        "agentType: easyops",
        "samplerType: metric_sampler",
        "relateObjectId: %s" % OBJECT_ID,
        "scriptType: python",
        "category: %s" % CATEGORY,
        "protected: false",
        "memo: \"通过sqlplus连接Oracle数据库（支持远程），按CMDB实例processList的进程逐个发现监听名/实例名、执行用户和端口，"
        "采集监听器、实例、会话、系统指标、PGA/SGA、快速恢复区、表空间、ASM、归档与日志关键字指标；仅支持Linux执行节点；"
        "监听不在主机IP上（VIP、SCAN IP）时可在任务参数修改连接地址。"
        "密码经stdin传入不进命令行和日志；logLevel=DEBUG时逐步骤诊断按COLLECT_ERROR:协议输出到前端任务输出。\"",
        "noPackage: false",
        "command:",
        "  collect:",
        '    interpreter: ""',
        '    scriptPath: ["src", "oracle_monitor.py"]',
        "    type: python",
        '    user: ""',
        "paramDefine:",
    ]
    lines.extend(render_param(row) for row in PARAMETERS)
    lines.append("params: [%s]" % ", ".join(row[0] for row in PARAMETERS))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 告警条件 / 模板
# ---------------------------------------------------------------------------
def condition(rule):
    if rule["type"] == "diff":
        params = [{"key": "offset", "value": 0}, {"key": "window", "value": 8}]
        return {
            "threshold": [None, None], "alertCount": 1, "recoverCount": 0, "detectWindow": 1,
            "params": params, "metricName": rule["metric"], "mode": "static", "type": "diff",
            "comparators": [{
                "level": rule["levels"][0][0], "threshold": [None, None], "displayThreshold": [None, None],
                "displayUnit": "", "params": params, "tolerance": 0, "type": "diff",
            }],
        }
    return {
        "metricName": rule["metric"], "mode": "static", "type": rule["type"],
        "threshold": rule["threshold"], "alertCount": rule["alertCount"],
        "recoverCount": rule["recoverCount"], "detectWindow": rule["detectWindow"],
        "comparators": [{
            "level": level, "threshold": value, "displayThreshold": value,
            "tolerance": 0, "type": rule["type"],
        } for level, value in rule["levels"]],
    }


def alert_conditions():
    return [condition(rule) for rule in RULES]


def condition_strategy():
    """告警条件积木对应的条件策略（关系为或）。生效时间全周全天、告警收敛 60 分钟、不升级——与套件原有规则一致。"""
    return {
        "name": PIECE_NAME, "objectId": OBJECT_ID, "conditionType": "metricThreshold", "conditionsOperator": "or",
        "alertInterval": alert_status_and.ALERT_INTERVAL,
        "effectiveTime": json.loads(json.dumps(alert_status_and.EFFECTIVE_TIME)),
        "eventFilterQuery": json.loads(json.dumps(alert_status_and.EVENT_FILTER)),
        "upgradeCondition": {"enable": False},
        "description": PIECE_DESCRIPTION,
        "multiConditions": alert_conditions(),
    }


def write_alert_pieces():
    """写出积木文件 hub/alert-policy/conditions/告警条件_Oracle监控.txt（整体重写，内容相同不写盘）。返回 (路径, 是否改动)。"""
    piece = alert_pieces.condition_piece(condition_strategy(), kit=NAME, kit_version=VERSION, name=PIECE_NAME, source=SOURCE)
    return alert_pieces.write_pieces("condition", NAME, [piece], PIECE_NOTES)


def piece_path():
    return alert_pieces.piece_path("condition", NAME)


def sha256_of(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Zabbix 一一比对
# ---------------------------------------------------------------------------
def load_facts():
    return json.loads(FACTS.read_text(encoding="utf-8"))


def item_targets(zabbix_key):
    """返回 (套件指标key列表, 说明)；容器返回 ([], 说明)。"""
    if zabbix_key in _CONTAINERS:
        return [], _CONTAINERS[zabbix_key]
    if zabbix_key in ITEM_SPECIAL:
        return list(ITEM_SPECIAL[zabbix_key][0]), ITEM_SPECIAL[zabbix_key][1]
    suffix = zabbix_key.split(".", 1)[1] if "." in zabbix_key else ""
    candidate = "oracle_" + suffix
    if candidate in METRIC_KEYS:
        return [candidate], "同名指标"
    return [], ""


def fact_rules(fact, rules=RULES):
    """命中该触发器事实的规则：expr_normalized 含规则的 zabbix 子串；日志类按 log_code 匹配描述。"""
    hits = []
    for rule in rules:
        if rule["log_code"]:
            if any(rule["log_code"] in desc for desc in fact["descriptions"]):
                hits.append(rule)
        elif any(token in fact["expr_normalized"] for token in rule["zabbix"]):
            hits.append(rule)
    return hits


def check_coverage(facts):
    errors = []
    keys = set(METRIC_KEYS)
    ids = [rule["id"] for rule in RULES]
    if len(ids) != len(set(ids)):
        errors.append("规则ID重复: %s" % sorted(set(i for i in ids if ids.count(i) > 1)))
    for rule in RULES:
        if rule["metric"] not in keys:
            errors.append("%s 引用未定义指标 %s" % (rule["id"], rule["metric"]))
        if rule["zabbix"] or rule["log_code"]:
            matched = [fact for fact in facts["triggers"] if rule in fact_rules(fact)]
            if not matched:
                errors.append("%s 的 zabbix 匹配串未命中任何触发器事实: %s %s" % (rule["id"], rule["zabbix"], rule["log_code"]))
    for item in facts["items"]:
        targets, _note = item_targets(item["key"])
        missing = [key for key in targets if key not in keys]
        if missing:
            errors.append("监控项 %s 映射到未定义指标 %s" % (item["key"], missing))
        if not targets and item["key"] not in _CONTAINERS:
            errors.append("监控项 %s 未映射到套件指标" % item["key"])
    for index, fact in enumerate(facts["triggers"], 1):
        hits = fact_rules(fact)
        if not hits:
            errors.append("触发器 T%02d 未映射到告警规则: %s | %s" % (index, fact["priority"], fact["expr_normalized"]))
            continue
        need = LEVEL_RANK[PRIORITY_LEVEL[fact["priority"]]]
        best = max(LEVEL_RANK[level] for rule in hits for level, _value in rule["levels"])
        if best < need:
            errors.append("触发器 T%02d 级别 %s 高于映射规则级别: %s" % (index, fact["priority"], [r["id"] for r in hits]))
    return errors


def rule_text(rule):
    """一条规则的可读文本（--list-rules 输出用）：比较方式、阈值、各级别、窗口 / 命中 / 恢复。"""
    levels = "/".join("%s@%s" % (level, "" if value is None else value) for level, value in rule["levels"])
    if rule["type"] == "diff":
        return "diff(任意变化) %s recover=不自动恢复" % levels
    return "%s %s %s 连续%s点/窗口%s 恢复%s点" % (
        rule["type"], rule["threshold"], levels, rule["alertCount"], rule["detectWindow"], rule["recoverCount"])


def coverage_report(facts):
    """Zabbix 比对的文本版（取代原来的比对表 xlsx）：触发器事实 → 命中的规则；规则 → 命中的触发器序号；
    监控项 → 套件指标；各指标集的数据来源；Zabbix 宏默认值。"""
    lines = [u"== 触发器比对（%d 条）：序号 [级别] 说明 | 表达式(宏值解析) → 命中的规则" % len(facts["triggers"])]
    for index, fact in enumerate(facts["triggers"], 1):
        hits = fact_rules(fact)
        lines.append(u"T%02d [%s] %s | %s → %s" % (index, fact["priority"], " ; ".join(fact["descriptions"]), fact["expr_normalized"],
                                                 " ".join(rule["id"] for rule in hits) or u"（未映射）"))
    lines.append(u"")
    lines.append(u"== 告警规则（%d 条；Zabbix = 有触发器事实对应，补充 = Zabbix 之外）" % len(RULES))
    for rule in RULES:
        matched = [index for index, fact in enumerate(facts["triggers"], 1) if rule in fact_rules(fact)]
        origin = "Zabbix" if (rule["zabbix"] or rule["log_code"]) else "补充"
        lines.append(u"%s %s %s（%s；命中 T%s）" % (rule["id"], rule["metric"], rule_text(rule), origin, ",".join(map(str, matched)) or u"-"))
    lines.append(u"")
    lines.append(u"== 监控项比对（%d 个）" % len(facts["items"]))
    for item in facts["items"]:
        targets, note = item_targets(item["key"])
        lines.append(u"%s → %s%s" % (item["key"], "\n".join(targets) if targets else u"（容器，不落指标）",
                                   u"（%s）" % note if note else u""))
    lines.append(u"")
    lines.append(u"== 指标集数据来源")
    for metric_set, source in METRIC_SOURCE.items():
        lines.append(u"%s：%s" % (metric_set, source))
    lines.append(u"")
    lines.append(u"== Zabbix 宏默认值")
    for row in MACROS:
        lines.append(u"%s = %s（%s）" % row)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 打包
# ---------------------------------------------------------------------------
INCLUDE = [
    "plugin.yaml", "resource_discovery_define.json", "metric_set.json", "origin_metric.json",
    "alias_metric.json", "readme", "src/oracle_monitor.py", "src/oracle_monitor.orig",
]


def validate_sources():
    problems = []
    source = KIT / "src/oracle_monitor.py"
    orig = KIT / "src/oracle_monitor.orig"
    if not source.exists() or not orig.exists():
        return ["缺少 src/oracle_monitor.py 或 src/oracle_monitor.orig"]
    if source.read_bytes() != orig.read_bytes():
        problems.append(".py 与 .orig 必须逐字节一致")
    text = source.read_text(encoding="utf-8")
    if 'VERSION = "%s"' % VERSION not in text:
        problems.append("采集脚本 VERSION 与构建脚本 VERSION 不一致")
    readme = KIT / "readme"
    if not readme.exists():
        problems.append("缺少 readme")
    else:
        readme_text = readme.read_text(encoding="utf-8")
        for platform in SUPPORTED_PLATFORMS:
            if platform not in readme_text:
                problems.append("readme 未声明支持平台 %s" % platform)
        if VERSION not in readme_text:
            problems.append("readme 未写明版本 %s" % VERSION)
    names = [row[0] for row in PARAMETERS]
    if len(names) != len(set(names)):
        problems.append("参数名重复")
    for required in ("logLevel", "processList", "password", "secretName"):
        if required not in names:
            problems.append("缺少参数 %s" % required)
    for row in PARAMETERS:
        if str(row[2]).endswith(".join()"):
            problems.append("禁止 join 动态参数: %s" % row[0])
    return problems


def add_archive(archive, arcname, path=None):
    info = zipfile.ZipInfo(arcname, (1980, 1, 1, 0, 0, 0))
    info.flag_bits |= 0x800  # UTF-8 文件名标志：中文顶层目录按 UTF-8 解码
    if arcname.endswith("/"):
        info.external_attr = (stat.S_IFDIR | 0o755) << 16
        archive.writestr(info, b"")
        return
    info.external_attr = (stat.S_IFREG | 0o664) << 16
    archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_STORED)


def build_zip(target_dir):
    missing = [relative for relative in INCLUDE if not (KIT / relative).is_file()]
    if missing:
        raise SystemExit("缺少文件:\n  " + "\n  ".join(missing))
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / ZIP_NAME
    # 目录条目必须在文件之前：collector_plugin_service 导入器按 ZIP 顺序创建并校验路径
    with zipfile.ZipFile(target, "w") as archive:
        for directory in (NAME + "/", NAME + "/src/"):
            add_archive(archive, directory)
        for relative in INCLUDE:
            add_archive(archive, "%s/%s" % (NAME, relative), KIT / relative)
    (target_dir / (target.name + ".sha256")).write_text("%s  %s\n" % (sha256_of(target), target.name), encoding="utf-8")
    return target


def validate(target, cwd):
    """跑一次校验器。返回 (退出码, 完整输出)。校验器解压 ZIP 时会在当前目录建临时目录，所以指定 cwd 到产物目录。"""
    result = subprocess.run([sys.executable, str(VALIDATOR), str(target)], cwd=str(cwd),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    return result.returncode, (result.stdout + result.stderr).strip()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=u"生成「Oracle监控」套件：指标定义、plugin.yaml、告警条件积木（hub/alert-policy/conditions/）与可导入 ZIP",
        epilog=(
            u"示例:\n"
            u"  python3 build_oracle_monitor_kit.py --check                 # Zabbix 覆盖自检 + 校验开发目录与积木文件，不写文件\n"
            u"  python3 build_oracle_monitor_kit.py --compare               # 打印 Zabbix 触发器 ↔ 套件规则的逐条对应（文本，取代原来的比对表）\n"
            u"  python3 build_oracle_monitor_kit.py --skip-zip             # 刷新源目录定义与积木，不打包\n"
            u"  python3 build_oracle_monitor_kit.py                        # 全量生成，ZIP 与 sha256 落 tmp/oracle-monitoring-build/\n"
            u"  python3 build_oracle_monitor_kit.py --install              # 全量生成，另把 ZIP 复制到 hub/monitor-kits/\n"
            u"\n"
            u"产物: %s 与 .sha256；告警条件积木 hub/alert-policy/conditions/告警条件_Oracle监控.txt（写出前按最佳实践整形）\n"
            u"退出码: 0 成功; 1 覆盖自检/校验失败或缺少文件; 2 参数错误\n"
            u"安全: 不连接任何环境；只写开发目录、输出目录、积木文件，--install 时另写 hub/monitor-kits/" % (ZIP_NAME,)
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT), help=u"ZIP 与 .sha256 的输出目录（默认：仓库 tmp/oracle-monitoring-build）")
    parser.add_argument("--skip-zip", action="store_true", help=u"只生成源目录定义与积木，不打包")
    parser.add_argument("--install", action="store_true", help=u"打包后把 ZIP 复制到 hub/monitor-kits/（默认：不复制）")
    parser.add_argument("--compare", action="store_true", help=u"打印 Zabbix 触发器与套件规则的逐条对应（文本），不做别的")
    parser.add_argument("--check", action="store_true", help=u"只运行 Zabbix 覆盖自检并校验开发目录与积木文件，不写任何文件")
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    args = parser.parse_args(argv)

    if args.compare:
        print(coverage_report(load_facts()))
        return 0

    facts = load_facts()
    errors = check_coverage(facts)
    if not args.check:
        errors.extend(validate_sources())
    items_total = len(facts["items"])
    items_leaf = sum(1 for item in facts["items"] if item["key"] not in _CONTAINERS)
    print("Zabbix 监控项 %d 个（叶子 %d，容器 %d）；触发器事实 %d 条；套件指标 %d 个；告警规则 %d 条" % (
        items_total, items_leaf, items_total - items_leaf, len(facts["triggers"]), len(METRICS), len(RULES)))
    if errors:
        for error in errors:
            print("✗ %s" % error)
        return 1
    print("✓ Zabbix 监控项与触发器全部映射，规则引用闭合")
    if args.check:
        code, text = validate(KIT, ROOT)
        print(text)
        path = piece_path()
        if not path.is_file():
            print("缺少积木文件: %s（先运行构建脚本）" % path)
            return 1
        problems, warnings = alert_pieces.check([path])
        for warning in warnings:
            print(u"提醒：%s" % warning)
        for problem in problems:
            print(u"✗ %s" % problem)
        print((u"✓ " if not problems else u"✗ ") + u"积木 %s" % path)
        return 0 if code == 0 and not problems else 1

    write_definitions()
    (KIT / "plugin.yaml").write_text(plugin_yaml(), encoding="utf-8")
    (KIT / "package.conf.yaml").write_text('name: %s\nversion: "%s"\n' % (NAME, VERSION), encoding="utf-8")
    pieces_path, changed = write_alert_pieces()
    print("定义: %s" % KIT)
    print("告警: 积木 %s（%s）" % (pieces_path, "已更新" if changed else "内容未变"))
    code, text = validate(KIT, ROOT)
    print(text)
    if code != 0:
        return 1
    if args.skip_zip:
        return 0
    output_dir = Path(args.output_dir)
    package = build_zip(output_dir)
    print("产物: %s  %s" % (sha256_of(package), package))
    code, text = validate(package, output_dir)
    print(text)
    if code != 0:
        return 1
    if args.install:
        target = HUB / package.name
        if not HUB.is_dir():
            print("Hub 目录不存在: %s" % HUB, file=sys.stderr)
            return 1
        shutil.copyfile(str(package), str(target))
        same = sha256_of(target) == sha256_of(package)
        print("Hub: %s  %s" % (target, "（与构建产物逐字节一致）" if same else "（与构建产物不一致！）"))
        if not same:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
