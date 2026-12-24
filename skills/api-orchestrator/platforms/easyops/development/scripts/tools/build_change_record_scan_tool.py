#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""打包「实例变更记录扫描」EasyOps 工具（.tool.tar.gz）。

把 Hub 归档的脚本源码（hub/scripts/EasyOps开发脚本合集/tools/change_record_scan.py，唯一的一份）
和工具配置打成平台可导入的工具包：

    实例变更记录扫描/
        ._easyPackageConfig.dat   包元信息（packageId = toolId，导入时的 upsert 锚点，生成后不可变）
        config                    工具配置（入参、输出、沙箱、超时、版本说明；vId 必须与 dat 里的 versionId 相同）
        script                    脚本正文（原样，逐字节）

用法：
    python3 build_change_record_scan_tool.py --out <输出目录> [--version 1.4.1] [--version-id <32位16进制>]

选项：
    --out 目录          输出目录（必填）。产物名：工具_实例变更记录扫描_<版本>.tool.tar.gz；验证后 cp 到 hub/tools/
    --version 版本号    工具版本名（config.vName），默认取 VERSION
    --version-id 标识   版本 ID（32 位 16 进制）。出新一版时必须换新值，并与包内 vId 同时换——
                        只换一处会撞平台上已有的版本，导入报 133039「工具导入时，存在冲突」。不填则用 VERSION_ID
    -h, --help          显示本说明并退出

改版流程：改 Hub 里的 change_record_scan.py（脚本里的 TOOL_VERSION 也要改）→ 把下面的 VERSION 与 VERSION_ID
换成新值 → 运行本脚本 → 导入预检 → 重新导入 → 线上脚本与包内脚本逐字节比对。
退出码：0 成功；1 参数或文件错误；2 打出来的包自检不通过。
"""
import argparse
import io
import json
import os
import re
import sys
import tarfile

TOOL_NAME = u'实例变更记录扫描'
VERSION = '1.4.1'
PACKAGE_ID = 'f332eb95816c392f321a37e5555241fa'                 # toolId = packageId，不可变
VERSION_ID = '25f4751886cd9c6560dc6ea96b5fe5a0'                 # 本版的版本 ID，改版时换新
CATEGORY = 'CMDB.变更管理'
MEMO = (u'扫描指定模型在时间范围内的实例变更（CMDB 变更历史）——属性的值变化、关联关系的增减、实例的新增和删除，'
        u'把每条变更连同负责人和「详情说明」写入「变更记录」模型；再查出所有未确认的记录，通知它们的负责人去确认；'
        u'并清理过期的记录（已确认、且变更时间在保留期之前，默认一年）。'
        u'「配置」留空时用默认配置：主机、静态IP、各种数据库中间件（新增删除，以及 agent 状态 / IP 状态 / 可达性扫描状态 / '
        u'监听端口 / 版本），负责人沿 CMDB 关系找。'
        u'默认预览，不写入、不发通知、不删除；选「执行」才写入、通知、清理。沙箱运行。')
V_DESC = [
    u'初版：按配置逐个「模型 × 属性」查询 CMDB 变更历史（GET /change/history，含子事件），负责人按「配置里属性下的 owner → '
    u'配置里模型的 owner → 总负责人」取第一个人，按变更记录URL 去重后写入「变更记录」模型（CHANGE_RECORD@ONEMODEL），'
    u'并给每位负责人发一条通知（附变更记录实例列表 URL）。动作：预览（默认）/ 执行。',
    u'1.0.1：报告里列出给每位负责人的通知主题与正文——预览时就能看到会发出什么，执行后能核对发出去的内容。功能不变。',
    u'1.1.0：① 扫描范围从「属性的值变化」扩到三类——attr 属性的值变化、relation 关联关系的增加和删除、instance 实例的新增和删除，'
    u'配置分 attr / relation / instance 三段写（参数说明里有各种情况的示例）；② 记录新增「详情说明」一列，用一句话说清变了什么'
    u'（如 agent状态"正常"变为"已卸载"、新建实例"xxx"、增加关联部署实例"xxx"），通知里也用它；③ 关系事件的重复记录按'
    u'「同一对实例的同一种事件不会相邻发生两次」合并；④ 配置里的属性、关系 ID 在模型上找不到时列进报告的问题。'
    u'⚠️模型要先导入 1.0.1（加了「详情说明」字段）。',
    u'1.1.1：「配置」入参的说明重排——平台把入参说明显示在输入框里，多行文本框默认只露出头两行，所以把三段的含义和'
    u'最简示例放到头两行，完整的写法和示例排在后面（拉高文本框可见）。功能与 1.1.0 相同。',
    u'1.2.0：① 通知改为——写入完后查出所有未确认的记录，按记录上的负责人发通知，通知里的链接打开后直接显示这个人'
    u'自己需要确认的记录（与我相关 + 是否确认=否）；每次执行都会提醒名下还有未确认记录的负责人。'
    u'② 新增清理：删除已确认、且变更时间早于保留期的记录；保留天数是新入参，默认 365 天（一年）。'
    u'③ 请求方法为 DELETE 等时显式指定（urllib 不带请求体时默认发 GET）。',
    u'1.3.0：模型这一级新增 owner_path——沿 CMDB 关系链路找实例的负责人，支持多条路径'
    u'（如数据库中间件的「部署主机.服务集.系统.负责人」）；每段可写边 ID、侧名或对端模型名。'
    u'负责人取值顺序：配置里各项的 owner → 实例负责人（owner_path）→ 模型的 owner → 总负责人。',
    u'1.4.0：① 「配置」留空时用默认配置——主机、静态IP、各种数据库中间件（新增删除、agent 状态 / IP 状态 / '
    u'可达性扫描状态 / 监听端口 / 版本），负责人沿 CMDB 关系找；② 配置支持 children_only：只扫某个模型的全部'
    u'直接子模型（exclude_children 排除），默认配置里的中间件按当前环境实际有的子模型展开；'
    u'③ 关注点很多时报告只列有变更的；属性找不到时列出相近的属性。',
    u'1.4.1：默认配置的开头两行改成一眼能看懂的摘要（执行表单上这个文本框默认只露出两行）；'
    u'工具描述写明「配置」留空时用默认配置。功能与 1.4.0 相同。',
]
# 「配置」入参的说明。平台上入参的说明显示在输入框里（占位文字）：多行文本框默认只露出头两行（54px 高），
# 用户把文本框拉高才能看到后面的内容（2026-12-24 在 192.168.110.24 的执行表单上实测）。入参有了默认值后，
# 文本框里是默认配置，这段说明只在用户清空文本框时显示。所以头两行放最要紧的：第一行说清「留空 = 默认配置」
# 和自己写时的要点，第二行给一个最简示例（⏎ 表示换行）；两行都要在 628px 内不折行。
CONFIG_MEMO = u'\n'.join([
    u'留空=默认配置（主机/静态IP/各种数据库中间件）。每项一个模型，三段按需写，拉高看示例',
    u'示例：- object_id: HOST ⏎ attr: ⏎ - id: _agentStatus ⏎ owner_path: 服务集.系统.负责人A',
    u'',
    u'完整写法（attr / relation / instance 三段按需写，至少写一段；name、owner 都可以不写）：',
    u'- object_id: HOST              # 模型 ID',
    u'  object_name: 主机             # 记录「模型」列显示的名称，可不写',
    u'  owner: 王五                    # 模型负责人（各项没写 owner 时用它）',
    u'  owner_path: 部署主机.服务集.系统.负责人   # 实例负责人：沿 CMDB 关系找到的人；可写多条，见示例 5',
    u'  children_only: true           # 只扫这个模型的全部直接子模型，见示例 6',
    u'  exclude_children: [模型ID]     # children_only 时其中不要的子模型',
    u'  attr:                          # ① 属性的值变了',
    u'    - id: _agentStatus           #    属性 ID',
    u'      name: Agent状态变化         #    记录「变更内容」列显示的名称，可不写（用属性的显示名）',
    u'      owner: 张三                 #    这一项的负责人，优先级最高',
    u'  relation:                      # ② 增加 / 删除了关联',
    u'    - id: artifactInsts          #    关系在本模型这一侧的边 ID；填整条关系的 ID 也行',
    u'  instance:                      # ③ 实例本身新增 / 删除',
    u'    - id: create                 #    create = 新增，delete = 删除',
    u'    - id: delete',
    u'',
    u'【示例 1】只关注属性的值变化',
    u'- object_id: HOST',
    u'  attr:',
    u'    - id: _agentStatus',
    u'      owner: 张三',
    u'',
    u'【示例 2】只关注关联关系的增加和删除',
    u'- object_id: HOST',
    u'  relation:',
    u'    - id: artifactInsts',
    u'      name: 部署实例变化',
    u'',
    u'【示例 3】只关注实例的新增和删除',
    u'- object_id: HOST',
    u'  instance:',
    u'    - id: create',
    u'    - id: delete',
    u'',
    u'【示例 4】一个模型三段都写，再加一个模型',
    u'- object_id: HOST',
    u'  object_name: 主机',
    u'  owner: 王五',
    u'  attr:',
    u'    - id: _agentStatus',
    u'  relation:',
    u'    - id: artifactInsts',
    u'  instance:',
    u'    - id: create',
    u'- object_id: APP_SYSTEM@ONEMODEL',
    u'  object_name: 应用系统',
    u'  attr:',
    u'    - id: status',
    u'      owner: 赵六',
    u'',
    u'【示例 5】沿关系链路找实例负责人（owner_path）——以数据库中间件为例',
    u'- object_id: CLICKHOUSE@ONEMODEL',
    u'  owner_path:',
    u'    - 部署主机.服务集.系统.负责人       # 部署实例 → 主机 → 服务集 → 系统 → 系统的负责人',
    u'    - 负责人                           # 上一条找不到人时，用部署实例自己的负责人',
    u'  attr:',
    u'    - id: version',
    u'',
    u'【示例 6】一组模型：某个模型的全部直接子模型（children_only）',
    u'- object_id: ARTIFACT_INST@ONEMODEL',
    u'  children_only: true',
    u'  exclude_children: [GENERAL_ARTIFACT_INSTANCE@ONEMODEL]    # 不要通用实例',
    u'  owner_path: 部署主机.服务集.系统.负责人A',
    u'  attr:',
    u'    - id: ports',
    u'    - id: version',
    u'  instance:',
    u'    - id: create',
    u'    - id: delete',
    u'',
    u'说明：',
    u'· 负责人依次取：配置里各项的 owner → 实例负责人（owner_path）→ 模型的 owner → 「总负责人」，取第一个人。',
    u'· owner_path 写在模型这一级，对这个模型的全部关注点生效；多条路径按顺序取第一条找得到人的。',
    u'· owner_path 每一段可以写边 ID、侧名（如 部署主机、服务集）或对端模型名（如 系统）；',
    u'  写「负责人」取平台标准的负责人关系。某一段匹配不到或有歧义时，报告的「问题」里会列出可用的关系。',
    u'· children_only 按当前环境实际有的子模型展开（每个环境装的中间件不一样）；展开结果在报告里有一行。',
    u'· 行尾可以写 # 注释；每一行都要换行写，不要写成一行（中括号）的形式（exclude_children 的中括号写法可以）。',
    u'· 关系的边 ID 在「模型管理 → 该模型 → 关系」里看，取本模型这一侧的。',
    u'· 更多说明和默认配置的全文见工具详情页的脚本说明（Script Info）。',
])

SCRIPT_SOURCE = os.path.join('..', '..', '..', 'hub', 'scripts', 'EasyOps开发脚本合集', 'tools',   # 相对本文件：Hub 归档的脚本源码
                        'change_record_scan.py')


def _default_config():
    u"""「配置」入参的默认值：取脚本里的 DEFAULT_CONFIG——脚本在这个入参留空时用的也是这一份，
    所以页面上显示的默认配置和脚本实际用的不会不一致。取不到时返回 None（打包自检会报出来）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, SCRIPT_SOURCE), 'rb') as stream:
        found = re.search(br'(?ms)^DEFAULT_CONFIG = u"""(.*?)^"""', stream.read())
    return found.group(1).decode('utf-8') if found else None


DEFAULT_CONFIG = _default_config()
TIMEOUT = 600


def inputs():
    u"""工具入参定义（ToolInput[]）。"""
    return [
        {'name': 'start_time', 'type': 'string', 'label': u'开始时间', 'memo': u'留空 = 结束时间的 7 天前。格式 2026-12-17 或 2026-12-17 10:00:00',
         'multiple': False, 'required': False, 'primitive': True, 'hidden': False, 'cascade': False, 'default': ''},
        {'name': 'end_time', 'type': 'string', 'label': u'结束时间', 'memo': u'留空 = 现在。只写日期时指当天 23:59:59',
         'multiple': False, 'required': False, 'primitive': True, 'hidden': False, 'cascade': False, 'default': ''},
        {'name': 'config', 'type': 'strings', 'label': u'配置', 'required': True, 'multiple': False, 'primitive': True, 'hidden': False, 'cascade': False,
         'default': DEFAULT_CONFIG,      # 留空时的默认配置（主机、静态IP、各种数据库中间件）；脚本里也有同一份
         'memo': CONFIG_MEMO},
        {'name': 'general_owner', 'type': 'cmdbInstances', 'label': u'总负责人', 'memo': u'可选。配置里的 owner 都匹配不到 CMDB 用户时，通知这里选的人（按选择顺序取第一个）',
         'cmdbAttrId': 'instanceId', 'cmdbObjectId': 'USER', 'multiple': True, 'required': False, 'primitive': False,
         'hidden': False, 'cascade': False, 'cmdbSelector': 'simple-select',
         'cmdbOptionSetting': {'displayFields': ['nickname', 'name'], 'sortFields': ['name'], 'sort': 'asc'}},
        {'name': 'notify_method', 'type': 'cmdbInstance', 'label': u'通知方式', 'memo': u'必填。通知管理里已启用的通知方式',
         'cmdbAttrId': 'name', 'cmdbObjectId': '_MSGSENDER_NOTIFY_CONFIG@EASYOPS', 'multiple': False, 'required': True, 'primitive': False,
         'hidden': False, 'cascade': False, 'cmdbSelector': 'simple-select',
         'cmdbOptionSetting': {'displayFields': ['name', 'description'], 'sortFields': ['name'], 'sort': 'asc'}},
        {'name': 'action', 'type': 'enum', 'label': u'动作', 'memo': u'预览=只列出会写入的变更、会通知谁、会清理哪些记录，不写不发不删除；执行=写入「变更记录」、按未确认记录通知负责人、删除过期记录',
         'multiple': False, 'required': False, 'primitive': True, 'hidden': False, 'cascade': False,
         'enum': [u'预览', u'执行'], 'default': u'预览'},
        {'name': 'retention_days', 'type': 'string', 'label': u'已确认记录保留天数',
         'memo': u'执行时清理：删除「变更时间」在这个天数之前、且「是否确认」为「是」的记录。留空 = 365 天（一年）',
         'multiple': False, 'required': False, 'primitive': True, 'hidden': False, 'cascade': False, 'default': '365'},
        {'name': 'log_level', 'type': 'enum', 'label': u'日志级别', 'memo': u'排障时改为 DEBUG：输出每次请求的地址、请求体和完整响应体（默认只输出错误）',
         'multiple': False, 'required': False, 'primitive': True, 'hidden': True, 'cascade': False,
         'enum': ['ERROR', 'WARN', 'INFO', 'DEBUG'], 'default': 'ERROR'},
    ]


def tool_config(version, version_id):
    u"""config 文件内容：ToolConfig 骨架 + ToolVersion 字段（缺字段导入能过但前端渲染异常，所以空值也给全）。"""
    return {
        'batchStrategy': None, 'blackList': [], 'containerSandbox': None, 'defaultAgents': [], 'defaultExecUser': '',
        'deleteAuthorizers': [], 'envLinux': None, 'envWindows': None, 'execPreAuth': None, 'execTimeWindowConfig': [],
        'execUser': '', 'executeAuthorizers': [], 'forceShutdown': False, 'functionType': '', 'inputs': inputs(),
        'level': 0, 'listVisible': True, 'lockAgents': '',
        'outputDefs': [{'id': 'summary', 'name': u'汇总'}, {'id': 'report', 'name': u'报告'}],
        'readAuthorizers': [], 'readExecutionResultAuthorizers': [], 'readOnly': False, 'rootExecuteAuthorizers': [],
        'rootModifyAuthorizers': [], 'sandboxRun': True, 'systemHide': False, 'tableDefs': [], 'tags': [],
        'templateType': '', 'timeout': TIMEOUT, 'toolLibs': [], 'type': 'python', 'updateAuthorizers': [],
        'vDesc': V_DESC, 'vId': version_id, 'vName': version, 'whiteList': [], 'windowsDefaultExecUser': 'System',
        'windowsOnlyActiveSession': False, 'windowsSession': False,
    }


def package_dat(version_id):
    u"""._easyPackageConfig.dat：包元信息。type 固定 "3"（平台导出写死的，与脚本语言无关）。"""
    return {'package': {'authUsers': None, 'cId': '1', 'category': CATEGORY, 'conf': None, 'disable': False, 'icon': '',
                        'installPath': None, 'memo': MEMO, 'name': TOOL_NAME, 'packageId': PACKAGE_ID, 'platform': 'linux',
                        'repoId': '1', 'source': 'none', 'style': '', 'type': '3'},
            'version': {'conf': '', 'memo': 'none', 'name': str(int(__import__('time').time())), 'packageId': PACKAGE_ID,
                        'sign': '', 'source': '', 'sourceType': '', 'versionId': version_id}}


def build(out_dir, version, version_id):
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, SCRIPT_SOURCE), 'rb') as stream:
        script = stream.read()
    members = [('._easyPackageConfig.dat', package_dat(version_id)), ('config', tool_config(version, version_id))]
    files = {'script': script}
    for name, data in members:
        files[name] = json.dumps(data, ensure_ascii=False, indent=4).encode('utf-8')
    # 自检：vId 与 versionId 必须相同；脚本前两行必须是 shebang 与编码声明（平台在它们后面注入变量）
    problems = []
    if json.loads(files['config'])['vId'] != json.loads(files['._easyPackageConfig.dat'])['version']['versionId']:
        problems.append(u'config.vId 与 dat.version.versionId 不相同，导入会报 133039')
    head = script.split(b'\n', 2)
    if not head[0].startswith(b'#!') or not re.search(br'coding[:=]\s*utf-?8', head[1]):
        problems.append(u'脚本前两行必须是 shebang 与 utf-8 编码声明')
    if not DEFAULT_CONFIG or u'children_only: true' not in DEFAULT_CONFIG or not DEFAULT_CONFIG.endswith(u'\n'):
        problems.append(u'取不到脚本里的 DEFAULT_CONFIG（「配置」的默认值），或它的内容不对')
    declared = re.search(br"(?m)^TOOL_VERSION = '([^']+)'", script)      # 包里的版本名必须等于脚本自己声明的版本
    if not declared or declared.group(1).decode('utf-8') != version:
        problems.append(u'包的版本名「%s」与脚本里声明的 TOOL_VERSION「%s」不一致（改了脚本忘了改版本号，或反过来）'
                        % (version, declared.group(1).decode('utf-8') if declared else u'<没找到>'))
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    target = os.path.join(out_dir, u'工具_%s_%s.tool.tar.gz' % (TOOL_NAME, version))
    with tarfile.open(target, 'w:gz', format=tarfile.GNU_FORMAT) as tar:
        for name in ('._easyPackageConfig.dat', 'config', 'script'):
            info = tarfile.TarInfo('%s/%s' % (TOOL_NAME, name))
            info.size, info.mode, info.mtime, info.uid, info.gid = len(files[name]), 0o666, 0, 0, 0
            info.uname = info.gname = ''
            tar.addfile(info, io.BytesIO(files[name]))
    return target, problems


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--out', required=True, help=u'输出目录')
    parser.add_argument('--version', default=VERSION, help=u'工具版本名（默认 %s）' % VERSION)
    parser.add_argument('--version-id', default=VERSION_ID, help=u'版本 ID，32 位 16 进制（默认取脚本里的 VERSION_ID）')
    args = parser.parse_args()
    if not re.match(r'^[0-9a-f]{32}$', args.version_id):
        print(u'--version-id 必须是 32 位 16 进制，当前：%s' % args.version_id)
        return 1
    target, problems = build(args.out, args.version, args.version_id)
    for item in problems:
        print(u'[不通过] %s' % item)
    print(u'已生成：%s（%d 字节）%s' % (target, os.path.getsize(target), u'' if not problems else u'——未通过自检，勿导入'))
    return 2 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
