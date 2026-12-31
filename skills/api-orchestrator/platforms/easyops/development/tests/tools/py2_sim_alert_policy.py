#!/usr/bin/env python
# -*- coding: utf-8 -*-
u"""导入平台前的模拟运行（Python 2.7 / 3 都能跑）：按平台执行时的形态加载工具脚本——
入参（action / policies / object_id / overwrite）注入模块全局变量、提供 PutStr、没有命令行参数——直连目标环境走一遍
预览 → 导入 → 再预览 → 导出 → 错误文本 → 清理。对象名用 E2E_ 前缀，跑完删净。
用法：python3 development/tests/tools/py2_sim_alert_policy.py <工具脚本> <端到端脚本（取其中的积木文本）> [环境IP]
      用 PyPy 2.7（pypy）跑同一个命令就是在真实的 Python 2 下验证。放进口包前先在这里过一遍：平台上删不掉工具版本。
"""
import glob
import importlib
import io
import json
import os
import sys

TOOL_PATH, E2E_PATH = sys.argv[1], sys.argv[2]
sys.dont_write_bytecode = True      # 工具源码在 hub 里；Python 2 的 import 会在源码旁写同名 .pyc
ENV = sys.argv[3] if len(sys.argv) > 3 else '172.30.0.232'
os.environ['EASYOPS_ORG'], os.environ['EASYOPS_USER'] = '18832008', 'easyops'
if sys.version_info[0] == 2:
    import imp
    tool = imp.load_source('alert_policy_tool_sim', TOOL_PATH)
else:
    import importlib.util
    spec = importlib.util.spec_from_file_location('alert_policy_tool_sim', TOOL_PATH)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
# 端到端脚本是 Python 3 写的：这里不加载它，只把里面的积木文本取出来用
_e2e_source = io.open(E2E_PATH, encoding='utf-8').read()


class _E2E(object):
    PREFIX = u'E2E_'
    PIECES = _e2e_source.split(u"PIECES = u'''", 1)[1].split(u"'''", 1)[0]


e2e = _E2E()
for service, port in tool.PORTS.items():
    tool.BASE_URLS[service] = 'http://%s:%d' % (ENV, port)
tool.sys.argv = [TOOL_PATH]                 # 平台执行时没有命令行参数
OUTPUTS, FAILS, N = {}, [], [0]


def check(title, ok, detail=u''):
    N[0] += 1
    print((u'✓ ' if ok else u'✗ ') + title + (u'' if ok else u'：' + tool._text(detail)))
    if not ok:
        FAILS.append(title)


def run(label, **inputs):
    u"""模拟平台的一次执行：入参注入全局变量，调 main()，返回 (退出码, summary, report, exported)。"""
    for name in tool.PARAMS:
        tool.__dict__[name] = inputs.get(name, u'')
    OUTPUTS.clear()
    tool.__dict__['PutStr'] = lambda name, value: OUTPUTS.__setitem__(name, value)
    tool.WRITTEN[0] = 0
    code = tool.run_entry()          # 与平台执行、命令行走同一个入口
    summary = tool._text(OUTPUTS.get('summary', u''))
    report = tool._text(OUTPUTS.get('report', u''))
    exported = tool._text(OUTPUTS.get('exported', u''))
    print(u'   [%s] 退出码=%d  %s' % (label, code, summary))
    return code, summary, report, exported


def rows(kind):
    return [row for row in tool._search(tool.KINDS[kind]['model'], {}, tool.KINDS[kind]['fields'])
            if tool._text(row.get('name')).startswith(e2e.PREFIX)]


def clean():
    for row in rows('rule'):
        tool._http('event', 'DELETE', '/api/v1/alert-rule/alert-rule/' + row['instanceId'], None, 'DeleteAlertRule')
    for kind in ('notify', 'fill', 'condition', 'target'):
        for row in rows(kind):
            tool._http('event', 'DELETE', '/api/v1/alert-rule/general-delete/%s/%s' % (tool.KINDS[kind]['delete_type'], row['instanceId']), None, 'DeleteStrategy')
    for row in rows('notify_group'):
        tool._http('alert', 'DELETE', '/api/v1/notify_group_strategy/' + row['instanceId'])


def main():
    print(u'解释器：%s %s' % (sys.implementation.name if hasattr(sys, 'implementation') else 'CPython', sys.version.split()[0]))
    check(u'开始前平台上没有 E2E_ 开头的对象', sum([len(rows(kind)) for kind in tool.KINDS]) == 0)
    code, summary, _report, _ = run(u'预览', action=u'预览', policies=e2e.PIECES, overwrite=u'是')
    check(u'预览：7 个都是新建，退出码 0', code == 0 and u'将新建 7' in summary and u'错误 0' in summary, summary)
    code, summary, _report, _ = run(u'导入', action=u'导入', policies=e2e.PIECES, overwrite=u'是')
    check(u'导入：7 个新建，退出码 0', code == 0 and u'新建 7' in summary and u'不变 0' in summary, summary)
    code, summary, _report, _ = run(u'再预览', action=u'预览', policies=e2e.PIECES, overwrite=u'是')
    check(u'再预览：全部不变（幂等）', code == 0 and u'不变 7' in summary and u'更新 0' in summary, summary)
    code, summary, report, _ = run(u'预览（内容不同时保持现状）', action=u'预览', policies=e2e.PIECES.replace(u'info=0.6', u'info=0.5'), overwrite=u'否')
    check(u'overwrite=否：1 个保持现状，报告列出差异', code == 0 and u'保持现状 1' in summary and u'0.6 → 0.5' in report, summary)
    code, summary, _report, exported = run(u'导出（HOST）', action=u'导出', object_id=u'HOST')
    check(u'导出：含 E2E 的 7 个积木', code == 0 and exported.count(u'name: E2E_') == 7, exported[:300])
    if os.environ.get('ALERT_POLICY_SIM_EXPORT'):      # 要留档导出的文本时，用这个环境变量给出文件路径；默认不写任何文件
        io.open(os.environ['ALERT_POLICY_SIM_EXPORT'], 'w', encoding='utf-8').write(exported)
    blocks = [u'#==== ' + block for block in exported.split(u'#==== ')[1:] if u'name: E2E_' in block]
    code, summary, _report, _ = run(u'预览（导出的积木原样导回）', action=u'预览', policies=u''.join(blocks))
    check(u'导出的积木原样导回：全部不变', code == 0 and u'不变 7' in summary and u'更新 0' in summary, summary)
    code, summary, report, _ = run(u'预览（文本有错）', action=u'预览', policies=e2e.PIECES + u'\n---\ntype: condition\nname: 坏的\nobject_id: HOST\nconditions:\n  - metric: a\n    comparator: bigger\n    thresholds: [info=60]\n')
    check(u'文本有错：退出码 2，给出位置与改法', code == 2 and u'没有写入任何数据' in summary and u'取值不对' in report, summary)
    code, summary, _report, _ = run(u'导出（不存在的模型）', action=u'导出', object_id=u'NO_SUCH_MODEL_XYZ')
    check(u'导出没有数据的模型：退出码 0，汇总说明没有', code == 0 and u'没有' in summary, summary)
    before = sum([len(rows(kind)) for kind in tool.KINDS])
    clean()
    check(u'清理：平台上已没有 E2E_ 开头的对象（清理前 %d 个）' % before, before == 7 and sum([len(rows(kind)) for kind in tool.KINDS]) == 0)
    print(u'\n模拟平台执行%s：%d 项，失败 %d 个' % (u'通过' if not FAILS else u'未通过', N[0], len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    code = 1
    try:
        code = main()
    finally:
        if sum([len(rows(kind)) for kind in tool.KINDS]):
            clean()
    sys.exit(code)
