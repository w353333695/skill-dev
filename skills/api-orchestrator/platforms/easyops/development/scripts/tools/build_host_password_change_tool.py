#!/usr/bin/env python3
"""生成「主机密码修改」EasyOps 工具的创建请求体（POST /tools）。

用法:
  python3 build_tool_body.py [--version 1.0.0] [--vdesc "..."] > tool_body.json
脚本正文取自 development/scripts/tools/host_password_change.py；入参定义与脚本 docstring 保持一致。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, 'host_password_change.py')   # 工具源码与本构建脚本同目录


def inp(name, itype, label, memo, required=False, **extra):
    item = {
        'name': name, 'type': itype, 'label': label, 'memo': memo, 'required': required,
        'primitive': itype in ('string', 'enum', 'int'), 'multiple': False, 'hidden': False,
        'cascade': False, 'enum': [], 'regex': '', 'default': None, 'value': None,
    }
    item.update(extra)
    return item


def inputs():
    return [
        inp('@agents', 'cmdbInstances', '目标主机', '要修改密码的主机。一次只选一台：多台主机同时执行会互相覆盖密钥库里的写入，可能丢密码',
            True, cmdbObjectId='HOST', cmdbAttrId='ip', cmdbSelector='simple-select',
            cmdbOptionSetting={'displayFields': ['ip', 'hostname'], 'sortFields': ['ip'], 'sort': 'asc'}, multiple=True),
        inp('os_user', 'string', '系统用户 / 本地账户', '要修改密码的账户。Linux 填系统用户名（如 root），必须是本机 /etc/passwd 里的本地用户，且系统解析到的就是本机这条（接入了 LDAP/AD 的主机上认证源以 sss 开头也可以）；'
            'Windows 填本地账户名（如 Administrator），不能是域账户', True),
        inp('complexity', 'enum', '密码复杂度',
            '低=8 位 小写字母+数字；中=12 位 大小写字母+数字；高=16 位 大小写字母+数字+特殊字符。各档位均保证每类字符至少 1 个。'
            'Windows 主机若启用了密码复杂性策略，「低」档可能被系统拒绝（报告中会给出返回码），换中或高',
            True, default='高', enum=['低', '中', '高']),
        inp('password_length', 'string', '密码长度', '0=使用档位默认长度；指定时不得小于档位下限，上限 128', False,
            default='0', regex=r'^(0|[1-9][0-9]{0,2})$'),
        inp('secret_name', 'string', '密钥名称', '密钥管理里的密钥名。已存在则往里追加/替换本次的 key，不存在则新建',
            True, default='password', regex=r'^[\w.-]{1,255}$'),
        inp('key_template', 'string', '密钥 key 模板', '占位符 {ip}=主机 IP（点换成下划线）、{user}=账户名；结果只能含字母、数字、下划线、点、连字符（不能有空格或中文）',
            True, default='{ip}_{user}'),
        inp('action', 'enum', '动作', '预览=只做前置检查并报告将要做什么，不改密、不写密钥库；执行=真正修改（先写密钥库，再改主机密码）',
            True, default='执行', enum=['预览', '执行']),
        inp('cert_dir', 'string', '证书目录', '密钥服务 mTLS 客户端证书所在目录（须含 client 证书与私钥）。Linux 留空则按 EasyOps 默认安装路径自动探测；'
            'Windows 主机没有默认位置，需把证书放到受控目录（如 C:\\easyOps\\agent\\conf\\ssl）后在此指定', False, default=''),
        inp('secret_alias', 'string', '新建密钥的别名', '仅在密钥不存在、需要新建时使用', False, default='主机密码', hidden=True),
        inp('secret_description', 'string', '新建密钥的描述', '仅在密钥不存在、需要新建时使用', False,
            default='主机账号密码，由改密流程自动维护', hidden=True),
        inp('secret_category', 'string', '新建密钥的分类', '仅在密钥不存在、需要新建时使用', False, default='OS系统', hidden=True),
        inp('log_level', 'enum', '日志级别', '排障时改为 DEBUG 可看到与密钥服务的完整交互（密钥值已脱敏）', False,
            default='ERROR', enum=['ERROR', 'WARN', 'INFO', 'DEBUG'], hidden=True),
    ]


def build(version, vdesc):
    with open(SCRIPT, encoding='utf-8') as stream:
        content = stream.read()
    return {
        'name': '主机密码修改',
        'category': '基础工具',
        'memo': ('按密码复杂度生成随机密码，先写入 EasyOps 密钥管理、再修改目标主机上指定账户的密码，并校验与回读。'
                 '支持 Linux 与 Windows 主机（Windows 路径尚未在真机验证）。'
                 '动作默认「执行」；想先确认主机与密钥服务是否满足条件，把动作选成「预览」（只做前置检查，不改密）。'
                 '密码不出现在输出与日志中。'),
        'type': 'python',
        'content': content,
        'vName': version,
        'vDesc': vdesc,
        'defaultExecUser': 'root',
        'sandboxRun': False,          # 改密需要 root 与系统路径权限，沙箱以 nobody 运行不可行
        'timeout': 600,
        'forceShutdown': True,
        'listVisible': True,
        'disable': False,
        'inputs': inputs(),
        'outputDefs': [
            {'id': 'result', 'name': '结果'},
            {'id': 'summary', 'name': '汇总'},
            {'id': 'report', 'name': '报告'},
        ],
    }


def main():
    parser = argparse.ArgumentParser(description='生成「主机密码修改」工具的创建请求体')
    parser.add_argument('--version', default='1.0.5', help='版本名（默认 1.0.5，与脚本的 TOOL_VERSION 对应）')
    parser.add_argument('--vdesc', default='入参说明更正（不再要求以本地文件为首选认证源；目标主机一次只选一台）；交付改为可直接导入工具库的工具包',
                        help='版本说明')
    args = parser.parse_args()
    json.dump(build(args.version, args.vdesc), sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write('\n')


if __name__ == '__main__':
    main()
