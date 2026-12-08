#!/usr/bin/env python3
"""生成「主机密码修改」EasyOps 流程的创建请求体（POST /flows）。

用法:
  python3 build_host_password_change_flow.py --tool-id <32hex> --v-id <32hex> [--name 主机密码修改] [--version 1.0.0]
      > flow_body.json

流程只有一个工具节点（「主机密码修改」工具）。节点输入全部声明为 flowInput 映射，流程输入（flowInputs）
由平台在创建时从工具的入参定义自动推导（类型/默认值/枚举/CMDB 选择器都取自工具定义），请求体里不传。
节点结构与坐标沿用已验证可导入、可在前端正常渲染的范本（hub/flow 的「文件自动分发、安装、校验」）：
根节点 _x=288.6 / _dx=-188.6 用于避让画布的开始节点，不要归零。
执行请求（POST /flows/execution）的 flowInputs 直接用这些名字作键，执行目标用 "@agents"。
"""
import argparse
import json
import sys

# 节点输入 → 流程页面上的显示标签与顺序。每个节点输入都带 aliasName，且【aliasName = 工具入参名】：
#   ① 流程输入名由 aliasName 推导（flow_convert.go assembleFlowInputs：aliasName 非空时流程输入名取它）；
#   ② 节点执行取值是按 aliasName 到流程输入里找（types/flow/convert.go convertWorkflowStepInput：
#      flow.input[aliasName]）——不设 aliasName 会取到空，执行报「agents字段类型错误, 数据:<nil>」
#      （2026-12-08 实测踩坑）；
#   ③ 主机输入的 aliasName 必须是 "@agents"：执行入口只按 flowInputs["@agents"] 解析执行目标，
#      并对名为 "@agents" 的流程输入有专门处理分支（flow_execution.go internalRunFlow/getFlowExecuteInputs）。
# hub/flow 的范本流程把主机起名 agents，那是因为它的工具入参名本来就是 agents（旧式写法），
# 不能照搬到 @agents 型工具上（2026-12-08 实测：起别名 agents 后流程输入名不再是 @agents）。
ALIASES = [
    ('@agents', '@agents', '目标主机'),
    ('os_user', 'os_user', '系统用户 / 账户'),
    ('complexity', 'complexity', '密码复杂度'),
    ('password_length', 'password_length', '密码长度'),
    ('secret_name', 'secret_name', '密钥名称'),
    ('key_template', 'key_template', '密钥 key 模板'),
    ('action', 'action', '动作'),
    ('cert_dir', 'cert_dir', '证书目录'),
    ('secret_alias', 'secret_alias', '新建密钥的别名'),
    ('secret_description', 'secret_description', '新建密钥的描述'),
    ('secret_category', 'secret_category', '新建密钥的分类'),
    ('log_level', 'log_level', '日志级别'),
]
OUTPUTS = [('result', '结果'), ('summary', '汇总'), ('report', '报告')]
DESCRIPTION = (
    '选择目标主机与账户，按指定的密码复杂度生成随机密码：先把新密码写入密钥管理（密钥 data 的 key 按'
    '「密钥 key 模板」生成，默认 {ip}_{user}），再修改主机上的账户密码并校验。多台主机各自独立密码、互不影响。'
    '支持 Linux 与 Windows 主机（Windows 需用「证书目录」指定密钥服务客户端证书，且该路径尚未在真机验证）。'
    '动作默认「执行」；想先确认主机、证书与密钥服务是否满足条件，把动作选成「预览」（只做前置检查，不改密）。'
    '密码不会出现在执行结果与日志里，需要密码时到密钥管理中取。'
)


def build(tool_id, v_id, name, version, tool_inputs, vdesc='初版：单工具节点，输入由工具入参推导'):
    known = [item['name'] for item in tool_inputs]
    missing = [key for key, _, _ in ALIASES if key not in known]
    if missing:
        raise SystemExit('工具入参里缺少 %s —— ALIASES 与工具入参定义不一致，先核对工具版本' % missing)
    inputs = {}
    for order, (key, alias, label) in enumerate(ALIASES, start=1):
        if alias != key:
            raise SystemExit('aliasName 必须等于工具入参名（%s ≠ %s）' % (alias, key))
        inputs[key] = {'aliasLabel': label, 'aliasName': alias, 'mappingType': 'flowInput', 'order': order}
    step = {
        'stepId': 1,
        'stepName': '修改主机密码',
        'type': 'task',
        'subtype': 'tool',
        'toolId': tool_id,
        'vId': v_id,
        'execUser': 'root',
        'failureExit': True,
        'root': True,
        'action': '',
        'actions': [],
        'approvers': [],
        'approverNotifyMethods': None,
        'executeInputs': None,
        'haStep': False,
        'httpStepDefs': None,
        'informCondition': [],
        'informMethods': None,
        'informUserGroups': [],
        'informUsers': [],
        'mailToApprovers': False,
        'parent_type': '',
        'parents': [],
        'reExec': False,
        'reParent': None,
        'redoTimes': 0,
        'refs': [],
        'retryStrategy': None,
        'showInputDefs': [],
        'showOutputDefs': [],
        'tags': [],
        'when': [],
        'styles': {'width': 180},
        '_x': 288.6, '_y': 403.5, '_dx': -188.6, '_dy': 0,
        'inputs': inputs,
        'outputs': dict((key, {'aliasId': key, 'aliasName': label, 'asFlowOutputColumns': True})
                        for key, label in OUTPUTS),
    }
    return {
        'name': name,
        'type': '默认',
        'category': 'flow',
        'memo': '按密码复杂度生成随机密码，先写入密钥管理再修改主机账户密码；支持多主机（各自独立密码）与 Linux/Windows。',
        'metadata': {'description': DESCRIPTION},
        'tags': ['主机密码', '改密', '密钥管理'],
        'vName': version,
        'vDesc': vdesc,
        'stepList': [step],
    }


def main():
    parser = argparse.ArgumentParser(description='生成「主机密码修改」流程的创建请求体')
    parser.add_argument('--tool-id', required=True, help='工具 ID（32 位 hex）')
    parser.add_argument('--v-id', required=True, help='工具版本 ID（32 位 hex）')
    parser.add_argument('--tool-json', help='平台 tool get 的响应文件；用于核对入参名。不给则跳过核对')
    parser.add_argument('--name', default='主机密码修改')
    parser.add_argument('--version', default='1.0.2', help='流程版本名（默认 1.0.2，与所用工具的版本对应）')
    parser.add_argument('--vdesc', default='工具升到 1.0.2：回滚加固（只撤销本次这一个 key，删除前确认确是本次新建的密钥）；兼容 Windows 主机',
                        help='流程版本说明')
    parser.add_argument('--flow-id', help='更新已有流程时传：把它写进 body.flowId（flow.update 要求 body 带 flowId 且与路径一致）')
    args = parser.parse_args()
    tool_inputs = []
    if args.tool_json:
        with open(args.tool_json, encoding='utf-8') as stream:
            tool_inputs = (json.load(stream).get('data') or {}).get('inputs') or []
    body = build(args.tool_id, args.v_id, args.name, args.version,
                 tool_inputs or [{'name': key} for key, _, _ in ALIASES], args.vdesc)
    if args.flow_id:
        body = dict([('flowId', args.flow_id)] + list(body.items()))
    json.dump(body, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write('\n')


if __name__ == '__main__':
    main()
