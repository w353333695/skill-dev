#!/usr/bin/env python3
"""构建「批量关闭告警」工具的离线导入包（.tool.tar.gz）。

用法:
  python3 build_batch_close_alerts_tool.py [--version 1.0.1] [--stamp 时间戳] [--version-id <32位hex>] [--output <包路径>]
  python3 build_batch_close_alerts_tool.py --version 1.0.1 --check-only [--output <包路径>]   # 只自检已有包，不构建
  python3 build_batch_close_alerts_tool.py --precheck [--precheck-only]                        # 用平台的导入预检接口核对

选项:
  --version       版本名（写入 config.vName），默认 1.0.1；须与脚本里的 TOOL_VERSION 一致
  --vdesc         版本说明（写入 config.vDesc，前端版本列表里显示）；不传用内置说明
  --version-id    32 位小写 hex 的版本 ID；不传则按 md5(用途-版本-时间戳) 生成
  --stamp         构建时间戳（dat.version.name 与 tar 成员时间）；不传取当前时间。
                  同一组 --version-id / --stamp 重建得到逐字节相同的包
  --output        输出包路径，默认 Hub 成品 hub/tools/工具_批量关闭告警_<版本>.tool.tar.gz
  --check-only    不构建，只自检 --output 指定的已有包
  --precheck      构建并自检后，把包提交到平台的工具导入预检接口核对（只检查，不导入）
  --precheck-only 不构建，只做平台导入预检
  -h, --help      显示本说明

产物（默认覆盖 Hub 成品）:
  hub/tools/工具_批量关闭告警_<版本>.tool.tar.gz
      批量关闭告警/._easyPackageConfig.dat   包元信息（packageId 即 toolId，升级时不变；version 每次新值）
      批量关闭告警/config                      工具配置（骨架取自平台导出的工具包）
      批量关闭告警/script                      脚本正文，取自 Hub 合集里的 batch_close_alerts.py

遵循的规则（platforms/easyops/objects.yaml 的 autoops_tool.api_behavior.package_format）:
  - packageId 即 toolId（upsert 锚点）：升级保持不变；
  - versionId 双写：config.vId 与 dat.version.versionId 必须同次换成同一个新的 32 位 hex，
    只换一处导入会报 133039「工具导入时，存在冲突」；
  - dat.version.name 是时间戳字符串，每次重打换新（版本排序线索），tar 成员时间戳与之一致；
  - 枚举入参：type=enum、enum 为纯字符串数组、primitive=true；非枚举入参不写 enum 键；
  - config 保留完整骨架字段，缺字段前端渲染可能异常；
  - 包是 gzip 压缩的 tar（文件头 1f 8b）：平台导入时用 gzip 解压，未压缩的 tar 会被拒绝；
  - tar 成员属主 0/0、权限 0666、只含三个文件、不含 __pycache__，mtime 等于 dat.version.name。

平台导入预检（--precheck）只调用 tool_service 的检查接口（POST /api/tool_service/v1/batch/import/pkg/check，
multipart，字段名 files），不执行导入；地址与 org/user 取自部署根 env.d/<dep>.env 的
EASYOPS_AUTOOPS_BACKEND_URL / EASYOPS_ORG / EASYOPS_USER。

退出码: 0 成功；1 参数错误、自检失败或平台预检未通过。

示例:
  # 构建并自检（默认版本 1.0.1，输出到 Hub）
  python3 build_batch_close_alerts_tool.py

  # 可复现构建：固定时间戳，重跑得到相同的包
  python3 build_batch_close_alerts_tool.py --stamp 1797298590

  # 构建到指定位置并用平台预检核对
  python3 build_batch_close_alerts_tool.py --output ../../../../../tmp/工具_批量关闭告警_1.0.1.tool.tar.gz --precheck
"""
import argparse
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import sys
import subprocess
import tarfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLATFORMS_DIR = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))   # tools → scripts → development → easyops
RUN_SH = os.path.normpath(os.path.join(PLATFORMS_DIR, '..', '..', 'scripts', 'run.sh'))   # easyops → platforms → skill 根
SOURCE = os.path.join(PLATFORMS_DIR, 'hub', 'scripts', 'EasyOps开发脚本合集', 'tools', 'batch_close_alerts.py')
HUB_TOOLS = os.path.join(PLATFORMS_DIR, 'hub', 'tools')
TOOL_NAME = u'批量关闭告警'
TOOL_ID = 'f9f425e675634876ad78a47202aa3f8c'          # 工具的 toolId（= packageId），首次导入后不可变
TOOL_CATEGORY = 'CMDB.监控'                           # 环境里已有的工具分类（与「CMDB模型监控状态检查」同组）
MEMBERS = ['._easyPackageConfig.dat', 'config', 'script']
DEFAULT_VERSION = '1.0.1'
SEARCH_PATH = '/api/v1/monitor_event/not_recover/_search'
RECOVER_PATH = '/api/v1/monitor_event/_recovered'
CHECK_PATH = '/api/tool_service/v1/batch/import/pkg/check'

# 包元信息骨架（字段与平台导出的工具包一致）。memo / version.name / version.versionId 在构建时填。
_DAT_BASELINE = (
    '{"package":{"authUsers":null,"cId":"1","category":"%s","conf":null,"disable":false,"icon":"",'
    '"installPath":null,"memo":"PLACEHOLDER","name":"%s",'
    '"packageId":"%s","platform":"linux","repoId":"1","source":"none",'
    '"style":"","type":"3"},"version":{"conf":"","memo":"none","name":"0",'
    '"packageId":"%s","sign":"","source":"","sourceType":"","versionId":"0"}}'
) % (TOOL_CATEGORY, TOOL_NAME, TOOL_ID, TOOL_ID)

# 工具配置骨架（取自平台导出的工具包，40 个键）。inputs / outputDefs / timeout / vDesc / vId / vName 在构建时替换。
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
    u'按告警来源/告警模型/告警指标筛选当前未恢复的告警并批量关闭（走告警恢复接口）；预览/执行双动作，'
    u'执行后回查确认；关闭不可撤销；沙箱运行。')
DEFAULT_VDESC = (
    u'有告警没能关成时，原因与完整报告同时写进脚本输出（此前只写进输出参数，执行详情里只看得到退出码）；'
    u'报告和汇总的第一行直接写结论；报告带运行环境（Python 版本、系统）。'
    u'功能不变：按 告警来源（默认 system）/ 告警模型 / 告警指标 筛选当前未恢复的告警，预览/执行，'
    u'执行时分批关闭并回查确认，执行要求至少指定告警模型或告警指标。')


def string_input(name, label, memo, default=''):
    """单行文本入参。"""
    return {'name': name, 'type': 'string', 'memo': memo, 'label': label, 'multiple': False, 'required': False,
            'primitive': True, 'hidden': False, 'cascade': False, 'default': default}


def lines_input(name, label, memo):
    """多行文本入参（每行一个值）。"""
    return {'name': name, 'type': 'strings', 'memo': memo, 'label': label, 'multiple': False, 'required': False,
            'primitive': True, 'hidden': False, 'cascade': False}


def enum_input(name, label, memo, options, default, hidden=False):
    """枚举入参：enum 为纯字符串数组，primitive 必须为 true。"""
    return {'name': name, 'type': 'enum', 'memo': memo, 'label': label, 'multiple': False, 'required': False,
            'primitive': True, 'hidden': hidden, 'cascade': False, 'enum': list(options), 'default': default}


def inputs():
    """与脚本 docstring 的入参说明保持一致。"""
    return [
        string_input('alert_source', u'告警来源',
                     u'告警的来源字段，默认 system（平台默认来源「统一数据告警」）；多个用逗号分隔。留空按 system 处理',
                     'system'),
        {'name': 'alert_model', 'type': 'cmdbInstance',
         'memo': u'可选。按模型筛选告警，精确匹配、不含子模型。留空 = 不限。「执行」时至少填写告警模型或告警指标之一',
         'cmdbAttrId': 'instanceId', 'cmdbObjectId': 'CMDB_MODEL@EASYOPS', 'cascade': False, 'label': u'告警模型',
         'multiple': False, 'required': False, 'primitive': False,
         'cmdbOptionSetting': {'displayFields': ['objectName', 'objectId'], 'sortFields': ['objectName'], 'sort': 'asc'},
         'cmdbSelector': 'simple-select'},
        lines_input('alert_metric', u'告警指标',
                    u'可选。指标 ID（如 system_cpu_total_norm_pct），每行一个；不是显示名。留空 = 不限。'
                    u'不知道填什么时先留空预览，清单里每条告警都列出指标 ID 和显示名'),
        enum_input('action', u'动作',
                   u'预览=只列出命中的告警，不关闭；执行=关闭命中的告警并回查确认。关闭不可撤销',
                   [u'预览', u'执行'], u'预览'),
        enum_input('log_level', u'日志级别',
                   u'排障时改为 DEBUG：输出每次请求的目标地址、请求体和完整响应体（默认只输出错误）',
                   ['ERROR', 'WARN', 'INFO', 'DEBUG'], 'ERROR', hidden=True),
    ]


OUTPUT_DEFS = [{'id': 'report', 'name': u'预览/执行报告'},
               {'id': 'summary', 'name': u'汇总'}]


def dumps(data):
    """与平台导出一致：紧凑单行、UTF-8、保留中文。"""
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def default_output(version):
    return os.path.join(HUB_TOOLS, u'工具_%s_%s.tool.tar.gz' % (TOOL_NAME, version))


def new_version_id(version, stamp):
    """版本 ID 惯例：md5(用途-版本-时间戳)。"""
    return hashlib.md5(('batch-close-alerts-%s-%s' % (version, stamp)).encode('utf-8')).hexdigest()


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
    config['timeout'] = 600                # 查询 + 分批关闭 + 最多 30 秒回查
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

    平台导入时用 gzip 解压，文件必须是真的 gzip 流（文件头 1f 8b）。tarfile.open(名字, 'w') 产出的是
    未压缩 tar，平台会报「解压文件失败: gzip: invalid header」——自检因此显式检查文件头。
    gzip 头的时间戳取 stamp、不带原文件名：同一组参数重建得到逐字节相同的包。
    """
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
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
    """自检：gzip 格式、结构、版本双写、枚举写法、骨架完整性、脚本与 Hub 源码一致、版本号一致。返回问题列表（空=通过）。"""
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
        problems.append(u'packageId 与 TOOL_ID 不一致（升级时 packageId 必须保持不变）')
    if dat['package']['type'] != '3' or dat['package']['name'] != TOOL_NAME:
        problems.append(u'dat.package 的 type 或 name 不符')
    if not re.match(r'^[a-f0-9]{32}$', dat['version']['versionId']):
        problems.append(u'dat.version.versionId 不是 32 位小写 hex')
    if config['vId'] != dat['version']['versionId']:
        problems.append(u'versionId 双写不一致：config.vId=%s dat.version.versionId=%s' % (config['vId'], dat['version']['versionId']))
    if version and config['vName'] != version:
        problems.append(u'config.vName=%s，期望 %s' % (config['vName'], version))
    if config.get('type') != 'python' or config.get('sandboxRun') is not True:
        problems.append(u'config 的 type 应为 python 且 sandboxRun 为 true（用户要求沙箱执行）')
    baseline_keys = set(json.loads(_CONFIG_BASELINE).keys())
    if set(config.keys()) != baseline_keys:
        problems.append(u'config 骨架键与基线不一致：多出 %s，缺少 %s' % (
            sorted(set(config.keys()) - baseline_keys), sorted(baseline_keys - set(config.keys()))))
    names = [item['name'] for item in config['inputs']]
    if names != ['alert_source', 'alert_model', 'alert_metric', 'action', 'log_level']:
        problems.append(u'入参不符：%s（用户要求的入参：告警来源/告警模型/告警指标/预览|执行）' % names)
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
    by_name = dict([(item['name'], item) for item in config['inputs']])
    if by_name['alert_source'].get('default') != 'system':
        problems.append(u'入参 alert_source 的默认值应为 system')
    if by_name['action'].get('enum') != [u'预览', u'执行'] or by_name['action'].get('default') != u'预览':
        problems.append(u'入参 action 应为 预览/执行 二选一，默认 预览')
    if [item['id'] for item in config['outputDefs']] != ['report', 'summary']:
        problems.append(u'outputDefs 不符：%s' % config['outputDefs'])
    with io.open(script_path, encoding='utf-8') as stream:
        expected_script = stream.read().rstrip('\n').encode('utf-8')
    if script != expected_script:
        problems.append(u'script 与 Hub 源码不一致（%d 字节 vs %d 字节）' % (len(script), len(expected_script)))
    if script.endswith(b'\n'):
        problems.append(u'script 末尾不应带换行（与平台导出一致）')
    if b'__pycache__' in script or b'\r' in script:
        problems.append(u'script 含异常内容（缓存字样或 CRLF）')
    for needle in (SEARCH_PATH.encode('utf-8'), RECOVER_PATH.encode('utf-8'), b'/next/'):
        if needle not in script:
            problems.append(u'script 里找不到 %s' % needle.decode('utf-8'))
    # 包里的版本名必须等于脚本自己声明的版本，避免改了源码忘了改 --version
    declared = re.search(r"^TOOL_VERSION = '([0-9][0-9A-Za-z._-]*)'", script.decode('utf-8'), re.M)
    if not declared:
        problems.append(u'script 里找不到 TOOL_VERSION 声明')
    elif declared.group(1) != config['vName']:
        problems.append(u'script 的 TOOL_VERSION=%s 与 config.vName=%s 不一致' % (declared.group(1), config['vName']))
    return problems


def env_files():
    """当前环境 / 用户的配置文件，用户覆盖文件在前（没有就不列）。解析规则只有一份，在 scripts/run.sh
    （API_CLI_ENV / API_CLI_USER / env.d/current）；run.sh 取不到时退回旧算法。"""
    try:
        out = subprocess.check_output(['bash', RUN_SH, 'env', '--exports'], stderr=subprocess.STDOUT)
    except subprocess.CalledProcessError as e:      # run.sh 自己报错了（如默认环境指针内容不对）：照它的说法退出，不退回别的环境
        sys.exit(u'[取环境配置] scripts/run.sh env --exports 失败：\n%s' % (e.output or b'').decode('utf-8', 'replace').strip())
    except OSError:                                 # 找不到 bash / run.sh：才退回旧算法
        root = os.environ.get('API_CLI_DEPLOYMENT_ROOT') or os.path.join(os.getcwd(), '.api-orchestrator')
        return [os.environ.get('API_CLI_ENV_FILE')
                or os.path.join(root, 'env.d', '%s.env' % os.environ.get('API_CLI_DEPLOYMENT', 'demo'))]
    env_file, user_file = '', ''
    for line in out.decode('utf-8').splitlines():
        if line.startswith('API_CLI_ENV_FILE='):
            env_file = line.split('=', 1)[1].strip()
        elif line.startswith('API_CLI_USER_ENV_FILE='):
            user_file = line.split('=', 1)[1].strip()
    return ([user_file] if user_file else []) + [env_file]


def env_value(key):
    """从当前环境 / 用户的配置文件里取一个非密配置项（地址、org、user）。用户覆盖文件优先于环境文件。"""
    files = env_files()
    path = files[-1]
    if not os.path.isfile(path):
        sys.exit(u'[导入预检] 找不到环境文件 %s（用 scripts/run.sh env 核对环境；部署根用 API_CLI_DEPLOYMENT_ROOT 指定）' % path)
    for path in files:
        if not os.path.isfile(path):
            continue
        for line in open(path, encoding='utf-8'):
            match = re.match(r'\s*(?:export\s+)?%s=(.*)$' % re.escape(key), line.strip())
            if match:
                return match.group(1).strip().strip('"').strip("'")
    return ''


def precheck(package_path):
    """平台的工具导入预检（只检查，不导入）。返回 (是否通过, 文本说明)。"""
    service = env_value('EASYOPS_AUTOOPS_BACKEND_URL')
    org, user = env_value('EASYOPS_ORG'), env_value('EASYOPS_USER')
    if not service or not org or not user:
        return False, u'环境文件缺少 EASYOPS_AUTOOPS_BACKEND_URL / EASYOPS_ORG / EASYOPS_USER'
    match = re.match(r'^(https?)://([^:/]++)(?::(\d+))?/?$', service)
    if not match:
        return False, u'EASYOPS_AUTOOPS_BACKEND_URL 不是合法地址：%s' % service
    with io.open(package_path, 'rb') as stream:
        raw = stream.read()
    boundary = '----batchCloseAlertsBoundary'
    body = ('--%s\r\nContent-Disposition: form-data; name="files"; filename="%s"\r\n'
            'Content-Type: application/gzip\r\n\r\n' % (boundary, os.path.basename(package_path))).encode('utf-8') + raw
    body += ('\r\n--%s--\r\n' % boundary).encode('utf-8')
    connection = (http.client.HTTPSConnection if match.group(1) == 'https' else http.client.HTTPConnection)(
        match.group(2), int(match.group(3) or 443), timeout=120)
    try:
        connection.request('POST', CHECK_PATH, body, {
            'Content-Type': 'multipart/form-data; boundary=%s' % boundary,
            'org': org, 'user': user, 'Host': 'admin.easyops.local'})
        response = connection.getresponse()
        status, payload = response.status, response.read()
    finally:
        connection.close()
    try:
        data = json.loads(payload.decode('utf-8', 'replace'))
    except ValueError:
        data = {}
    lines = [u'导入预检：HTTP %s code=%s %s' % (status, data.get('code'), data.get('error') or '')]
    result = data.get('data') or {}
    for item in result.get('tools') or []:
        lines.append(u'  工具 %s %s：importType=%s' % (item.get('name'), item.get('versionName'), item.get('importType')))
    for item in result.get('libs') or []:
        lines.append(u'  依赖库 %s：%s' % (item.get('name'), item.get('result')))
    return status == 200 and data.get('code') in (0, '0'), u'\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--version', default=DEFAULT_VERSION,
                        help=u'版本名（写入 config.vName），默认 %s，须与脚本里的 TOOL_VERSION 一致' % DEFAULT_VERSION)
    parser.add_argument('--vdesc', help=u'版本说明（写入 config.vDesc，前端版本列表里显示）')
    parser.add_argument('--version-id', help=u'32 位小写 hex 的版本 ID；不传则按 md5(用途-版本-时间戳) 生成')
    parser.add_argument('--stamp', type=int, help=u'构建时间戳（dat.version.name 与 tar 成员时间）；不传取当前时间')
    parser.add_argument('--output', help=u'输出包路径，默认 Hub 成品 hub/tools/工具_批量关闭告警_<版本>.tool.tar.gz')
    parser.add_argument('--check-only', action='store_true', help=u'不构建，只自检已有包')
    parser.add_argument('--precheck', action='store_true', help=u'构建并自检后，用平台的导入预检接口核对（只检查，不导入）')
    parser.add_argument('--precheck-only', action='store_true', help=u'不构建，只做平台导入预检')
    options = parser.parse_args(argv)
    if options.version_id and not re.match(r'^[a-f0-9]{32}$', options.version_id):
        parser.error(u'--version-id 必须是 32 位小写 hex')
    output = options.output or default_output(options.version)
    if not options.check_only and not options.precheck_only:
        members, stamp = build(options.version, options.vdesc or DEFAULT_VDESC, options.version_id, options.stamp)
        write_package(output, members, stamp)
        print(u'已构建：%s' % output)
        print(u'  version=%s  versionId=%s  version.name=%s' % (
            options.version, json.loads(members[0][1].decode('utf-8'))['version']['versionId'], stamp))
    problems = [] if options.precheck_only else check(output, options.version)
    for problem in problems:
        print(u'✗ %s' % problem)
    if problems:
        print(u'自检未通过：%d 个问题' % len(problems))
        return 1
    if not options.precheck_only:
        print(u'✓ 自检通过：%d 个成员、gzip 格式、versionId 双写一致、枚举写法正确、骨架 40 个键齐全、'
              u'script 与 Hub 源码一致、版本号与脚本一致' % len(MEMBERS))
    if options.precheck or options.precheck_only:
        passed, report = precheck(output)
        print(report)
        if not passed:
            print(u'平台的导入预检未通过')
            return 1
        print(u'✓ 平台的导入预检通过（未导入）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
