#!/usr/bin/env python3
u"""构建「告警策略积木导入」工具的离线导入包（.tool.tar.gz）。

用法:
  python3 build_alert_policy_tool.py [--version <版本名>] [--version-id <32位hex>] [--stamp 时间戳] [--output <包路径>]
  python3 build_alert_policy_tool.py --check-only [--output <包路径>]     # 只自检已有包，不构建

选项:
  --version       版本名（写入 config.vName），不传 = 工具源码里的 TOOL_VERSION；两者必须一致
  --version-id    32 位小写 hex 的版本 ID；不传则按 md5(用途-版本-时间戳) 生成
  --stamp         构建时间戳（dat.version.name 与 tar 成员时间）；不传取当前时间。同一组 --version-id / --stamp 重建逐字节相同
  --output        输出包路径，默认 hub/tools/工具_告警策略积木导入_<版本>.tool.tar.gz
  --check-only    不构建，只自检 --output 指定的已有包
  -h, --help      显示本说明

产物:
  hub/tools/工具_告警策略积木导入_<版本>.tool.tar.gz
      告警策略积木导入/._easyPackageConfig.dat   包元信息（packageId 即 toolId，升级时不变）
      告警策略积木导入/config                      工具配置（骨架取自平台导出的工具包，40 个键）
      告警策略积木导入/script                      脚本正文，取自 Hub 合集里的 alert_policy_tool.py

入参（4 个，顺序固定）:
  action     操作类型            enum 预览 / 导入 / 导出，必填，默认 预览
  policies   积木文本            strings（多行文本），可空；预览、导入时必填
  object_id  资源模型 ID         string，默认空；导出时只导这个模型的积木
  overwrite  内容不同时是否更新   enum 是 / 否，必填，默认 是

遵循的规则（platforms/easyops/objects.yaml 的 autoops_tool.api_behavior.package_format）:
  - packageId 即 toolId（upsert 锚点）：升级保持不变；
  - versionId 双写：config.vId 与 dat.version.versionId 同值，每次重打换新的 32 位 hex；
  - dat.version.name 是时间戳字符串，tar 成员时间戳与之一致；
  - 枚举入参 type=enum、enum 为纯字符串数组、primitive=true；
  - 包是 gzip 压缩的 tar（文件头 1f 8b），tar 成员属主 0/0、权限 0666，只含三个文件。

退出码: 0 成功；1 自检失败或参数错误。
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
SOURCE = os.path.join(PLATFORMS_DIR, 'hub', 'scripts', 'EasyOps开发脚本合集', 'tools', 'alert_policy_tool.py')
HUB_TOOLS = os.path.join(PLATFORMS_DIR, 'hub', 'tools')
TOOL_NAME = u'告警策略积木导入'
TOOL_ID = hashlib.md5(b'alert-policy-pieces-import-tool').hexdigest()   # 工具的 toolId（= packageId），首次导入后不可变
TOOL_CATEGORY = 'CMDB.监控'               # 工具分类，与「批量关闭告警」「消息订阅通知」同组；分类不存在时平台会新建
MEMBERS = ['._easyPackageConfig.dat', 'config', 'script']


def source_version():
    u"""版本名以工具源码里的 TOOL_VERSION 为准（只在那里维护一份）。"""
    with io.open(SOURCE, encoding='utf-8') as stream:
        found = re.search(r"^TOOL_VERSION = '([^']+)'", stream.read(), re.M)
    if not found:
        raise SystemExit(u'工具源码里没有 TOOL_VERSION：%s' % SOURCE)
    return found.group(1)


DEFAULT_VERSION = source_version()
INPUT_NAMES = ['action', 'policies', 'object_id', 'overwrite']

# 包元信息骨架（字段与平台导出的工具包一致）。memo / version.name / version.versionId 在构建时填。
_DAT_BASELINE = (
    '{"package":{"authUsers":null,"cId":"1","category":"%s","conf":null,"disable":false,"icon":"",'
    '"installPath":null,"memo":"PLACEHOLDER","name":"%s","packageId":"%s","platform":"linux","repoId":"1",'
    '"source":"none","style":"","type":"3"},"version":{"conf":"","memo":"none","name":"0","packageId":"%s",'
    '"sign":"","source":"","sourceType":"","versionId":"0"}}'
) % (TOOL_CATEGORY, TOOL_NAME, TOOL_ID, TOOL_ID)

# 工具配置骨架（取自平台导出的工具包，40 个键）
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
    u'把告警策略积木文本导入平台：监控目标、告警条件、指标丰富 / 资源信息丰富、通知组、通知策略，'
    u'并可按名称把它们组合成告警规则。先选「预览」看每个积木会新建 / 不变 / 更新，再选「导入」；'
    u'按「模型 + 名称」去重，重复导入不会产生重复策略；不删除任何策略。沙箱运行。')
DEFAULT_VDESC = (
    u'1.0.5：「且」策略的结构与页面上配出来的一致（每个指标带 _id、条件项不带 type）；积木里没写指标单位时不再把平台上的单位算成差异'
    u'（原来每次导入都会多一次没有实际变化的「更新」）。'
    u'1.0.4：用积木新建的规则补上「适用资源对象」（= 模型 ID）。告警规则列表页按它筛选，1.0.3 及之前新建的规则这个字段是空的，'
    u'在列表页看不到（编辑页按 ID 能打开）；重新导入一次即可补上。'
    u'1.0.3：规则积木里写 enabled: true / false 现在生效了（原来写了不生效：新建的规则总是不启用、已启用的停不掉）；'
    u'告警条件积木不写事件模板 / 解除模板 / 处理建议时，更新已有策略不再把平台上的这三样清空（和生效时间一样保留平台现状）。'
    u'1.0.2：资源信息丰富积木（type: resource / 资源信息丰富）可以导入了——原来这类积木一导入就出错（内部类型名映射写错）；'
    u'帮助里的解除信息模板示例改成正确写法，并补了资源信息丰富的写法示例。'
    u'1.0.1：文本有错时「报告」指向出错的那一段（原来没有块头的一段会沿用上一段的标题）；去掉 Python 2 下的一条 UnicodeWarning。'
    u'1.0.0：积木文本直接粘贴（可粘多段，用 --- 分隔），不需要上传文件。预览不写数据；导入走事件中心与告警服务自己的接口，'
    u'新建的规则不启用；更新已有策略时只改积木写了的内容。阈值写指标自身单位的值。')


def enum_input(name, label, memo, options, default=None):
    u"""枚举入参：enum 为纯字符串数组，primitive 必须为 true。不给 default 就是必填且无默认值。"""
    item = {'name': name, 'type': 'enum', 'memo': memo, 'label': label, 'multiple': False, 'required': True,
            'primitive': True, 'hidden': False, 'cascade': False, 'enum': list(options)}
    if default is not None:
        item['default'] = default
    return item


def inputs():
    u"""与脚本 docstring 的入参说明保持一致（顺序固定）。"""
    return [
        enum_input('action', u'操作类型',
                   u'预览 = 只校验文本、查平台现状，列出每个积木会新建 / 不变 / 更新，不写任何数据；'
                   u'导入 = 按预览的结果写入；导出 = 把平台上已有的策略导出成积木文本（粘到「积木文本」里可以改完再导入）。'
                   u'文本有错或环境不通时不写入任何数据，执行结果显示为失败（退出码 2）——这是预期的，看「报告」里的位置与改法',
                   [u'预览', u'导入', u'导出'], u'预览'),
        {'name': 'policies', 'type': 'strings', 'label': u'积木文本',
         'memo': u'预览、导入时必填：把 hub/alert-policy 下积木文件的内容整段粘贴进来，可以粘多段（每段以 #==== 开头，用 --- 分隔）。'
                 u'写法与字段见 skill api-orchestrator 的 formats/alert-kit/alert-policy-pieces.yaml',
         'multiple': False, 'required': False, 'primitive': True, 'hidden': False, 'cascade': False, 'default': u''},
        {'name': 'object_id', 'type': 'string', 'label': u'资源模型 ID',
         'memo': u'只在「导出」时用：只导这个模型的积木（如 HOST）；留空 = 全部',
         'multiple': False, 'required': False, 'primitive': True, 'hidden': False, 'cascade': False, 'default': u''},
        enum_input('overwrite', u'内容不同时是否更新',
                   u'导入时平台上已有同名积木而内容不同：是 = 更新成文本里的内容；否 = 保持平台现状，只在报告里列出差异',
                   [u'是', u'否'], u'是'),
    ]


OUTPUT_DEFS = [{'id': 'summary', 'name': u'汇总'}, {'id': 'report', 'name': u'报告'}, {'id': 'exported', 'name': u'导出的积木文本'}]


def dumps(data):
    u"""与平台导出一致：紧凑单行、UTF-8、保留中文。"""
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def default_output(version):
    return os.path.join(HUB_TOOLS, u'工具_%s_%s.tool.tar.gz' % (TOOL_NAME, version))


def build(version, vdesc, version_id=None, stamp=None):
    stamp = int(stamp if stamp is not None else time.time())
    version_id = version_id or hashlib.md5(('alert-policy-pieces-import-%s-%s' % (version, stamp)).encode('utf-8')).hexdigest()
    with io.open(SOURCE, encoding='utf-8') as stream:
        script = stream.read().rstrip('\n')          # 平台导出的 script 末尾没有换行
    dat = json.loads(_DAT_BASELINE)
    dat['package']['memo'] = PACKAGE_MEMO
    dat['version']['name'] = str(stamp)
    dat['version']['versionId'] = version_id
    config = json.loads(_CONFIG_BASELINE)
    config['inputs'] = inputs()
    config['outputDefs'] = OUTPUT_DEFS
    config['timeout'] = 600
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
    u"""先在内存里生成 tar（PAX 格式），再做 gzip 压缩（平台导入时用 gzip 解压，未压缩的 tar 会被拒绝）。"""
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


def check(path, version=None):
    u"""自检：gzip 格式、结构、版本双写、入参定义、脚本与 Hub 源码一致、版本号一致。返回问题列表（空=通过）。"""
    problems = []
    with io.open(path, 'rb') as stream:
        head = stream.read(2)
    if head != b'\x1f\x8b':
        return [u'包不是 gzip 压缩格式（文件头 %s，应为 1f8b）' % head.hex()]
    with tarfile.open(path, 'r:gz') as archive:
        infos = archive.getmembers()
        names = [info.name for info in infos]
        expected = ['%s/%s' % (TOOL_NAME, name) for name in MEMBERS]
        if names != expected:
            return [u'成员不符：%s（期望 %s）' % (names, expected)]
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
        problems.append(u'tar 成员的 mtime 应等于 dat.version.name')
    if dat['package']['packageId'] != TOOL_ID or dat['version']['packageId'] != TOOL_ID:
        problems.append(u'packageId 与 TOOL_ID 不一致（升级时 packageId 必须保持不变）')
    if dat['package']['type'] != '3' or dat['package']['name'] != TOOL_NAME or dat['package']['category'] != TOOL_CATEGORY:
        problems.append(u'dat.package 的 type / name / category 不符')
    if not re.match(r'^[a-f0-9]{32}$', dat['version']['versionId']):
        problems.append(u'dat.version.versionId 不是 32 位小写 hex')
    if config['vId'] != dat['version']['versionId']:
        problems.append(u'versionId 双写不一致：config.vId=%s dat.version.versionId=%s' % (config['vId'], dat['version']['versionId']))
    if version and config['vName'] != version:
        problems.append(u'config.vName=%s，期望 %s' % (config['vName'], version))
    if config.get('type') != 'python' or config.get('sandboxRun') is not True:
        problems.append(u'config 的 type 应为 python 且 sandboxRun 为 true')
    if set(config.keys()) != set(json.loads(_CONFIG_BASELINE).keys()):
        problems.append(u'config 骨架键与基线不一致：多出 %s，缺少 %s' % (
            sorted(set(config.keys()) - set(json.loads(_CONFIG_BASELINE).keys())),
            sorted(set(json.loads(_CONFIG_BASELINE).keys()) - set(config.keys()))))
    if [item['name'] for item in config['inputs']] != INPUT_NAMES:
        problems.append(u'入参不符：%s（用户要求的入参：%s）' % ([item['name'] for item in config['inputs']], INPUT_NAMES))
    else:
        by_name = dict([(item['name'], item) for item in config['inputs']])
        for item in config['inputs']:
            if item['type'] == 'enum':
                if not isinstance(item['enum'], list) or not all(isinstance(option, str) for option in item['enum']):
                    problems.append(u'入参 %s：枚举入参的 enum 必须是字符串数组' % item['name'])
                if item.get('primitive') is not True:
                    problems.append(u'入参 %s：枚举入参的 primitive 必须为 true' % item['name'])
                if 'default' in item and item['default'] not in item['enum']:
                    problems.append(u'入参 %s：默认值不在枚举里' % item['name'])
            elif 'enum' in item:
                problems.append(u'入参 %s：非枚举入参不应带 enum 键' % item['name'])
        if (by_name['action'].get('enum'), by_name['action'].get('default')) != ([u'预览', u'导入', u'导出'], u'预览'):
            problems.append(u'入参 action 应为 预览/导入/导出 三选一，默认 预览')
        if (by_name['overwrite'].get('enum'), by_name['overwrite'].get('default')) != ([u'是', u'否'], u'是'):
            problems.append(u'入参 overwrite 应为 是/否 二选一，默认 是')
        if (by_name['policies'].get('type'), by_name['policies'].get('required'), by_name['policies'].get('primitive')) != ('strings', False, True):
            problems.append(u'入参 policies 应为多行文本（strings），可空')
        if (by_name['object_id'].get('type'), by_name['object_id'].get('default'), by_name['object_id'].get('required')) != ('string', u'', False):
            problems.append(u'入参 object_id 应为 string，默认空，可空')
    if [item['id'] for item in config['outputDefs']] != ['summary', 'report', 'exported']:
        problems.append(u'outputDefs 不符：%s' % config['outputDefs'])
    with io.open(SOURCE, encoding='utf-8') as stream:
        expected_script = stream.read().rstrip('\n').encode('utf-8')
    if script != expected_script:
        problems.append(u'script 与 Hub 源码不一致（%d 字节 vs %d 字节）' % (len(script), len(expected_script)))
    if b'\r' in script or b'__pycache__' in script:
        problems.append(u'script 含异常内容（CRLF 或缓存字样）')
    declared = re.search(r"^TOOL_VERSION = '([0-9][0-9A-Za-z._-]*)'", script.decode('utf-8'), re.M)
    if not declared:
        problems.append(u'script 里找不到 TOOL_VERSION 声明')
    elif declared.group(1) != config['vName']:
        problems.append(u'script 的 TOOL_VERSION=%s 与 config.vName=%s 不一致' % (declared.group(1), config['vName']))
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--version', default=DEFAULT_VERSION, help=u'版本名（写入 config.vName），默认 %s，须与脚本里的 TOOL_VERSION 一致' % DEFAULT_VERSION)
    parser.add_argument('--version-id', help=u'32 位小写 hex 的版本 ID；不传则按 md5(用途-版本-时间戳) 生成')
    parser.add_argument('--stamp', type=int, help=u'构建时间戳（dat.version.name 与 tar 成员时间）；不传取当前时间')
    parser.add_argument('--output', help=u'输出包路径，默认 hub/tools/工具_%s_<版本>.tool.tar.gz' % TOOL_NAME)
    parser.add_argument('--check-only', action='store_true', help=u'不构建，只自检已有包')
    options = parser.parse_args(argv)
    if options.version_id and not re.match(r'^[a-f0-9]{32}$', options.version_id):
        parser.error(u'--version-id 必须是 32 位小写 hex')
    output = options.output or default_output(options.version)
    stamp = None
    if not options.check_only:
        members, stamp = build(options.version, DEFAULT_VDESC, options.version_id, options.stamp)
        write_package(output, members, stamp)
        print(u'已构建：%s' % output)
        print(u'  version=%s  versionId=%s  version.name=%s  toolId=%s' % (
            options.version, json.loads(members[0][1].decode('utf-8'))['version']['versionId'], stamp, TOOL_ID))
    problems = check(output, options.version)
    for problem in problems:
        print(u'✗ %s' % problem)
    if problems:
        print(u'自检未通过：%d 个问题' % len(problems))
        return 1
    print(u'✓ 自检通过：%d 个成员、gzip 格式、versionId 双写一致、4 个入参定义正确、script 与 Hub 源码一致、版本号与脚本一致' % len(MEMBERS))
    return 0


if __name__ == '__main__':
    sys.exit(main())
