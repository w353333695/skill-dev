#!/usr/bin/env python3
"""构建「CMDB模型监控状态检查」工具的离线导入包（.tool.tar.gz）。

用法:
  python3 build_monitor_status_check_tool.py --version 1.2.3 [--version-id <32位hex>] [--output <包路径>]
  python3 build_monitor_status_check_tool.py --version 1.2.3 --check-only <包路径>    # 只自检已有包

产物（默认覆盖 Hub 成品）:
  hub/tools/CMDB模型监控状态检查.tool.tar.gz
      CMDB模型监控状态检查/._easyPackageConfig.dat   包元信息（packageId 即 toolId，升级时不变；version 每次新值）
      CMDB模型监控状态检查/config                      工具配置（以 1.1.19 线上导出的 config 为骨架）
      CMDB模型监控状态检查/script                      脚本正文，取自 Hub 合集里的 monitor_status_check.py

遵循的规则（platforms/easyops/objects.yaml 的 autoops_tool.api_behavior.package_format）:
  - packageId 即 toolId（upsert 锚点）：升级保持不变；
  - versionId 双写：config.vId 与 dat.version.versionId 必须同次换成同一个新的 32 位 hex，
    只换一处导入会报 133039「工具导入时，存在冲突」；
  - dat.version.name 是时间戳字符串，每次重打换新（版本排序线索），tar 成员时间戳与之一致；
  - 枚举入参：type=enum、enum 为纯字符串数组、primitive=true；非枚举入参不写 enum 键；
  - config 保留完整骨架字段（与 1.1.19 导出的 40 个键一致），缺字段前端渲染可能异常；
  - 包是 gzip 压缩的 tar（文件头 1f 8b）：平台导入时用 gzip 解压，未压缩的 tar 会被拒绝；
  - tar 成员属主 0/0、权限 0666、只含三个文件、不含 __pycache__，mtime 等于 dat.version.name；
  - 同一组 --version-id / --stamp 重建得到逐字节相同的包（gzip 头时间戳固定、不带原文件名）。

脚本正文末尾不带换行，与平台导出的包一致。

退出码: 0 成功；1 参数错误或自检失败。

教训（2026-12-08）：1.2.0 与 1.2.1 的包是用 tarfile.open(名字, 'w') 打的未压缩 tar，
文件名却是 .tar.gz，导入平台时报「解压文件失败: gzip: invalid header」；当时的自检用 tarfile 透明读取，
压缩与否都能读所以没发现。自检必须检查格式本身（文件头），不能只看「自己的库能不能读」。
"""
import argparse
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLATFORMS_DIR = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))   # tools → scripts → development → easyops
SOURCE = os.path.join(PLATFORMS_DIR, 'hub', 'scripts', 'EasyOps开发脚本合集', 'tools', 'monitor_status_check.py')
DEFAULT_OUTPUT = os.path.join(PLATFORMS_DIR, 'hub', 'tools', u'CMDB模型监控状态检查.tool.tar.gz')
TOOL_NAME = u'CMDB模型监控状态检查'
TOOL_ID = '0d0a4e02b4c60aaab64b1c8510d37423'          # 线上工具的 toolId（packageId），不可变
PREVIOUS_VERSION_ID = 'd7a89eccf278848fe0b545f889c16fe5'   # 1.1.19 的版本 ID，新包不得与之相同
MEMBERS = ['._easyPackageConfig.dat', 'config', 'script']

# 1.1.19 线上导出的包元信息原文（骨架）。package.memo 在构建时更新。
_DAT_BASELINE = (
    '{"package":{"authUsers":null,"cId":"1","category":"CMDB.监控","conf":null,"disable":false,"icon":"",'
    '"installPath":null,"memo":"PLACEHOLDER","name":"CMDB模型监控状态检查",'
    '"packageId":"0d0a4e02b4c60aaab64b1c8510d37423","platform":"linux","repoId":"1","source":"none",'
    '"style":"","type":"3"},"version":{"conf":"","memo":"none","name":"0",'
    '"packageId":"0d0a4e02b4c60aaab64b1c8510d37423","sign":"","source":"","sourceType":"","versionId":"0"}}'
)

# 1.1.19 线上导出的 config 原文（骨架）。inputs / outputDefs / timeout / vDesc / vId / vName 在构建时替换。
_CONFIG_BASELINE = (
    '{"batchStrategy":null,"blackList":[],"containerSandbox":null,"defaultAgents":[],"defaultExecUser":"",'
    '"deleteAuthorizers":[],"envLinux":null,"envWindows":null,"execPreAuth":null,"execTimeWindowConfig":[],'
    '"execUser":"","executeAuthorizers":[],"forceShutdown":false,"functionType":"","inputs":[],"level":0,'
    '"listVisible":true,"lockAgents":"","outputDefs":[],"readAuthorizers":[],'
    '"readExecutionResultAuthorizers":[],"readOnly":false,"rootExecuteAuthorizers":[],'
    '"rootModifyAuthorizers":[],"sandboxRun":true,"systemHide":false,"tableDefs":[],"tags":[],'
    '"templateType":"","timeout":600,"toolLibs":[],"type":"python","updateAuthorizers":[],'
    '"vDesc":"","vId":"","vName":"","whiteList":[],"windowsDefaultExecUser":"System",'
    '"windowsOnlyActiveSession":false,"windowsSession":false}'
)

PACKAGE_MEMO = (
    u'盘点环境内全部监控任务的配置并输出 Excel：监控了哪些资源类型、实例、指标，采集成功率，是否配置告警及告警阈值；'
    u'也可按选择的 CMDB 模型逐实例查看是否配置监控、所属任务、最近状态和报错（CSV）。只读，沙箱运行。')


def enum_input(name, label, memo, options, default, hidden=False):
    """枚举入参：enum 为纯字符串数组，primitive 必须为 true。"""
    return {'name': name, 'type': 'enum', 'memo': memo, 'label': label, 'multiple': False, 'required': False,
            'primitive': True, 'hidden': hidden, 'cascade': False, 'enum': list(options), 'default': default}


def inputs():
    """与脚本 docstring 的入参说明保持一致。"""
    return [
        {'name': 'cmdb_models', 'type': 'cmdbInstances',
         'memo': u'不选 = 全环境的监控任务（实例状态 CSV 覆盖这些任务的资源模型）；选择后只看这些模型，父模型自动包含子模型',
         'cmdbAttrId': 'instanceId', 'cmdbObjectId': 'CMDB_MODEL@EASYOPS', 'cascade': False, 'label': u'CMDB模型',
         'multiple': True, 'required': False, 'primitive': False,
         'cmdbOptionSetting': {'displayFields': ['objectName', 'objectId'], 'sortFields': ['objectName'], 'sort': 'asc'},
         'cmdbSelector': 'simple-select'},
        enum_input('report_mode', u'报告范围',
                   u'全部 = 监控任务盘点 Excel + 实例状态 CSV；仅任务盘点Excel；仅实例状态CSV（与 1.1.19 的输出相同）',
                   [u'全部', u'仅任务盘点Excel', u'仅实例状态CSV'], u'全部'),
        enum_input('metric_ingest_check', u'指标数据入库核查',
                   u'开启后按「资源模型×指标」查时序库在统计窗口内的数据点数。该查询在部分环境取不到数据，默认关闭',
                   [u'关闭', u'开启'], u'关闭'),
        enum_input('ingest_window_hours', u'入库核查统计窗口(小时)', u'仅在「指标数据入库核查」为开启时生效',
                   ['24', '168', '720'], '24'),
        {'name': 'output_dir', 'type': 'string', 'memo': u'Excel 与 CSV 的输出目录；留空写系统临时目录（沙箱为 /tmp）',
         'label': u'输出目录', 'multiple': False, 'required': False, 'primitive': True, 'hidden': False,
         'cascade': False, 'default': ''},
        enum_input('log_level', u'日志级别', u'排障时改为 DEBUG 可看到每阶段进出、计数与接口响应（参数值已脱敏）',
                   ['ERROR', 'WARN', 'INFO', 'DEBUG'], 'ERROR', hidden=True),
    ]


OUTPUT_DEFS = [{'id': 'xlsx_path', 'name': u'Excel文件绝对路径'},
               {'id': 'csv_path', 'name': u'CSV文件绝对路径'},
               {'id': 'summary', 'name': u'汇总统计'}]


def dumps(data):
    """与平台导出一致：紧凑单行、UTF-8、保留中文。"""
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def new_version_id(version, stamp):
    """版本 ID 惯例：md5(用途-时间戳)。"""
    return hashlib.md5(('monitor-status-check-%s-%s' % (version, stamp)).encode('utf-8')).hexdigest()


def build(version, vdesc, version_id=None, stamp=None):
    stamp = int(stamp if stamp is not None else time.time())
    version_id = version_id or new_version_id(version, stamp)
    with io.open(SOURCE, encoding='utf-8') as stream:
        script = stream.read().rstrip('\n')          # 平台导出的 script 末尾没有换行
    dat = json.loads(_DAT_BASELINE)
    dat['package']['memo'] = PACKAGE_MEMO
    dat['version']['name'] = str(stamp)
    dat['version']['versionId'] = version_id
    config = json.loads(_CONFIG_BASELINE)
    config['inputs'] = inputs()
    config['outputDefs'] = OUTPUT_DEFS
    config['timeout'] = 1800                # 全量盘点 + 入库核查比 1.1.19 耗时长
    config['vName'] = version
    config['vDesc'] = vdesc
    config['vId'] = version_id              # 与 dat.version.versionId 同值（versionId 双写律）
    members = [
        ('._easyPackageConfig.dat', dumps(dat).encode('utf-8')),
        ('config', dumps(config).encode('utf-8')),
        ('script', script.encode('utf-8')),
    ]
    return members, stamp


def write_package(path, members, stamp):
    """写包：先在内存里生成 tar（PAX 格式，与平台导出的包一致），再做 gzip 压缩。

    平台导入时用 gzip 解压，文件必须是真的 gzip 流（文件头 1f 8b）。
    tarfile.open(名字, 'w') 产出的是未压缩 tar，平台会报「解压文件失败: gzip: invalid header」
    ——2026-12-08 导入 1.2.1 时实测踩到，当时自检用 tarfile 透明读取，压缩与否都能读，没拦住。
    gzip 头的时间戳取 stamp、不带原文件名：同一组参数重建得到逐字节相同的包。
    """
    directory = os.path.dirname(path)
    if not os.path.isdir(directory):
        raise OSError(u'输出目录不存在：%s' % directory)
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode='w', format=tarfile.PAX_FORMAT) as archive:
        for name, data in members:
            info = tarfile.TarInfo('%s/%s' % (TOOL_NAME, name))
            info.size = len(data)
            info.mode = 0o666
            info.uid = info.gid = 0
            info.uname = info.gname = ''
            info.mtime = stamp
            archive.addfile(info, io.BytesIO(data))
    temporary = path + '.tmp'
    with io.open(temporary, 'wb') as output:
        with gzip.GzipFile(filename='', mode='wb', fileobj=output, compresslevel=9, mtime=stamp) as zipped:
            zipped.write(plain.getvalue())
    os.replace(temporary, path)


def check(path, version=None, script_path=SOURCE):
    """自检：gzip 格式、结构、版本双写、枚举写法、骨架完整性、脚本与 Hub 源码一致。返回问题列表（空=通过）。"""
    problems = []
    with io.open(path, 'rb') as stream:
        head = stream.read(2)
    if head != b'\x1f\x8b':
        problems.append(u'包不是 gzip 压缩格式（文件头 %s，应为 1f8b），平台导入会报「gzip: invalid header」' % head.hex())
        return problems
    with tarfile.open(path, 'r:gz') as archive:        # 显式按 gzip 读，不做格式自动识别
        infos = archive.getmembers()
        names = [info.name for info in infos]
        expected = ['%s/%s' % (TOOL_NAME, name) for name in MEMBERS]
        if names != expected:
            problems.append(u'成员不符：%s（期望 %s）' % (names, expected))
            return problems
        for info in infos:
            if not info.isfile() or info.mode != 0o666 or info.uid != 0 or info.gid != 0:
                problems.append(u'成员属性不符：%s type=%s mode=%o uid=%d gid=%d' % (
                    info.name, info.type, info.mode, info.uid, info.gid))
        read = lambda name: archive.extractfile('%s/%s' % (TOOL_NAME, name)).read()
        dat = json.loads(read('._easyPackageConfig.dat').decode('utf-8'))
        config = json.loads(read('config').decode('utf-8'))
        script = read('script')
    if not str(dat['version']['name']).isdigit():
        problems.append(u'dat.version.name 应为时间戳字符串')
    elif [info.mtime for info in infos] != [int(dat['version']['name'])] * len(infos):
        problems.append(u'tar 成员的 mtime 应等于 dat.version.name（与平台导出包一致），实际 %s' % [info.mtime for info in infos])
    if dat['package']['packageId'] != TOOL_ID or dat['version']['packageId'] != TOOL_ID:
        problems.append(u'packageId 与线上 toolId 不一致')
    if dat['package']['type'] != '3' or dat['package']['name'] != TOOL_NAME:
        problems.append(u'dat.package 的 type 或 name 不符')
    if not re.match(r'^[a-f0-9]{32}$', dat['version']['versionId']):
        problems.append(u'dat.version.versionId 不是 32 位小写 hex')
    if config['vId'] != dat['version']['versionId']:
        problems.append(u'versionId 双写不一致：config.vId=%s dat.version.versionId=%s' % (config['vId'], dat['version']['versionId']))
    if config['vId'] == PREVIOUS_VERSION_ID:
        problems.append(u'versionId 与 1.1.19 相同，导入会报 133039 冲突')
    if version and config['vName'] != version:
        problems.append(u'config.vName=%s，期望 %s' % (config['vName'], version))
    if config.get('type') != 'python' or config.get('sandboxRun') is not True:
        problems.append(u'config 的 type 应为 python 且 sandboxRun 为 true')
    baseline_keys = set(json.loads(_CONFIG_BASELINE).keys())
    if set(config.keys()) != baseline_keys:
        problems.append(u'config 骨架键与 1.1.19 不一致：多出 %s，缺少 %s' % (
            sorted(set(config.keys()) - baseline_keys), sorted(baseline_keys - set(config.keys()))))
    names = [item['name'] for item in config['inputs']]
    if len(names) != len(set(names)):
        problems.append(u'入参名重复：%s' % names)
    for item in config['inputs']:
        if item['type'] == 'enum':
            if not isinstance(item['enum'], list) or not all(isinstance(option, str) for option in item['enum']):
                problems.append(u'入参 %s：枚举入参的 enum 必须是字符串数组' % item['name'])
            if item.get('primitive') is not True:
                problems.append(u'入参 %s：枚举入参的 primitive 必须为 true' % item['name'])
            if item.get('default') not in item['enum']:
                problems.append(u'入参 %s：默认值不在枚举里' % item['name'])
        elif 'enum' in item:
            problems.append(u'入参 %s：非枚举入参不应带 enum 键' % item['name'])
        if item['type'].startswith('cmdbInstance') and item.get('primitive') is not False:
            problems.append(u'入参 %s：实例选择入参的 primitive 应为 false' % item['name'])
    if [item['id'] for item in config['outputDefs']] != ['xlsx_path', 'csv_path', 'summary']:
        problems.append(u'outputDefs 不符：%s' % config['outputDefs'])
    with io.open(script_path, encoding='utf-8') as stream:
        expected_script = stream.read().rstrip('\n').encode('utf-8')
    if script != expected_script:
        problems.append(u'script 与 Hub 源码不一致（%d 字节 vs %d 字节）' % (len(script), len(expected_script)))
    if script.endswith(b'\n'):
        problems.append(u'script 末尾不应带换行（与平台导出一致）')
    if b'__pycache__' in script or b'\r' in script:
        problems.append(u'script 含异常内容（缓存字样或 CRLF）')
    # 包里的版本名必须等于脚本自己声明的版本，避免改了源码忘了改 --version
    declared = re.search(r"^VERSION = u'([0-9][0-9A-Za-z._-]*)'", script.decode('utf-8'), re.M)
    if not declared:
        problems.append(u'script 里找不到 VERSION 声明')
    elif declared.group(1) != config['vName']:
        problems.append(u'script 的 VERSION=%s 与 config.vName=%s 不一致' % (declared.group(1), config['vName']))
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--version', default='1.2.3', help=u'版本名（写入 config.vName），默认 1.2.3，须与脚本里的 VERSION 一致')
    parser.add_argument('--vdesc', help=u'版本说明（写入 config.vDesc，前端版本列表里显示）')
    parser.add_argument('--version-id', help=u'32 位小写 hex 的版本 ID；不传则按 md5(用途-时间戳) 生成')
    parser.add_argument('--stamp', type=int, help=u'构建时间戳（dat.version.name 与 tar 成员时间）；不传取当前时间')
    parser.add_argument('--output', default=DEFAULT_OUTPUT, help=u'输出包路径，默认覆盖 Hub 成品')
    parser.add_argument('--check-only', action='store_true', help=u'不构建，只自检 --output 指定的已有包')
    options = parser.parse_args(argv)
    if options.version_id and not re.match(r'^[a-f0-9]{32}$', options.version_id):
        parser.error(u'--version-id 必须是 32 位小写 hex')
    if not options.check_only:
        vdesc = options.vdesc or (
            u'新增监控任务配置盘点：全部采集任务的资源类型/实例/指标/采集成功率/告警与阈值，输出 Excel'
            u'（「监控配置清单」页按 监控对象、任务、套件、指标、是否配置告警、告警阈值 逐行列出；'
            u'「排查诊断」页列出各服务地址、每个数据源读到的条数、失败原因与排查提示）；'
            u'cmdb_models 改为可选，report_mode 选择产出；参数脱敏加固（AK/SK 等不再写入报表）；'
            u'原实例状态 CSV 的列与判定逻辑不变')
        members, stamp = build(options.version, vdesc, options.version_id, options.stamp)
        write_package(options.output, members, stamp)
        print(u'已构建：%s' % options.output)
        print(u'  version=%s  versionId=%s  version.name=%s' % (options.version, json.loads(members[0][1].decode('utf-8'))['version']['versionId'], stamp))
    problems = check(options.output, options.version)
    for problem in problems:
        print(u'✗ %s' % problem)
    if problems:
        print(u'自检未通过：%d 个问题' % len(problems))
        return 1
    print(u'✓ 自检通过：%d 个成员、versionId 双写一致、枚举写法正确、骨架 40 个键齐全、script 与 Hub 源码一致、版本号与脚本一致' % len(MEMBERS))
    return 0


if __name__ == '__main__':
    sys.exit(main())
