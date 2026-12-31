#!/usr/bin/env python3
# -*- coding: utf-8 -*-
u"""平台真跑：在目标环境的 agent 沙箱（Python 2.7）里执行已导入的「告警策略积木导入」工具。

流程：预览（E2E_ 前缀的 7 个积木，含指标丰富与资源信息丰富各一个）→ 导入 → 再预览（应当全部不变）→ 导出（HOST）→ 文本有错（退出码 2，不写入）
→ 从开发机把 E2E_ 对象删干净并回读确认。
沙箱里的地址与组织号由工具自己从 agent 配置文件里取（这正是要验证的）；清理走开发机直连。

用法:
  python3 -B development/tests/tools/sandbox_run_alert_policy.py <toolId> <vId>
环境变量:
  E2E_ENV  目标环境名（传给 scripts/run.sh 的 API_CLI_ENV），默认 172.30.0.232
执行请求带 needNotify=false：不通知、不进平台执行历史。
退出码: 0 全部通过；1 有失败项（E2E_ 对象仍会清理）。
"""
import importlib.util
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL_ID, VID = sys.argv[1], sys.argv[2]
_argv = sys.argv
sys.argv = [_argv[0]]
try:
    _spec = importlib.util.spec_from_file_location('e2e_alert_policy', os.path.join(HERE, 'e2e_alert_policy.py'))
    e2e = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(e2e)
finally:
    sys.argv = _argv
ENV_NAME = os.environ.get('E2E_ENV', '172.30.0.232')
AUTOOPS = os.path.join(e2e.PLATFORMS, 'easyops-autoops.yaml')
RUN_SH = os.path.normpath(os.path.join(e2e.PLATFORMS, '..', '..', 'scripts', 'run.sh'))   # platforms/easyops → skill 根
ENV = dict(os.environ, API_CLI_ENV=ENV_NAME)
REPO = '/workspace'
FAILS, CHECKS = [], []


def check(title, ok, detail=None):
    CHECKS.append(title)
    print((u'  ✓ ' if ok else u'  ✗ ') + title + (u'' if ok else u'：' + str(detail)[:600]))
    if not ok:
        FAILS.append(title)


def acli(*args):
    return subprocess.run(['bash', RUN_SH, '--spec', AUTOOPS] + list(args), env=ENV, cwd=REPO, capture_output=True, text=True, timeout=300)


def run_tool(label, inputs, timeout=600):
    u"""沙箱执行一次，返回 (totalStatus, 退出码, 输出参数 dict)。"""
    body = {'toolId': TOOL_ID, 'vId': VID, 'inputs': inputs, 'needNotify': 'false'}
    p = acli('tool_execution', 'run', '--body', json.dumps(body, ensure_ascii=False))
    if p.returncode != 0:
        print(u'[%s] 下发失败：%s' % (label, (p.stderr or p.stdout)[:800]))
        return None, None, {}
    exec_id = json.loads(p.stdout)['data'].get('execId')
    print(u'[%s] 已下发 execId=%s' % (label, exec_id))
    started, status = time.time(), None
    while time.time() - started < timeout:                  # 终态看 data.totalStatus
        q = acli('tool_execution', 'get_status', exec_id)
        try:
            status = (json.loads(q.stdout).get('data') or {}).get('totalStatus')
        except ValueError:
            status = None
        if status in ('success', 'failed', 'cancel', 'cancelled', 'stopped', 'timeout'):
            break
        time.sleep(3)
    print(u'[%s] 状态 %s，等待 %.0f 秒' % (label, status, time.time() - started))
    r = acli('tool_execution', 'get_result', exec_id)
    try:
        data = json.loads(r.stdout).get('data') or {}
    except ValueError:
        print(u'[%s] 取结果失败：%s' % (label, (r.stderr or r.stdout)[:800]))
        return status, None, {}
    outputs, exit_status = {}, None
    for ip, item in (data.get('agentData') or {}).items():
        exit_status = item.get('exitStatus')
        print(u'[%s] 执行主机 %s：status=%s exitStatus=%s agentError=%r' % (label, ip, item.get('status'), exit_status, item.get('agentError')))
        outputs.update(item.get('outputs') or {})
        msg = (item.get('msg') or '').strip()
        if msg:
            print(u'----- 脚本输出 -----\n%s' % msg[:2500])
    for key in ('summary', 'report', 'exported'):
        if key in outputs:
            text = outputs[key] if isinstance(outputs[key], str) else json.dumps(outputs[key], ensure_ascii=False)
            shown = text if key == 'summary' else text[:1800]
            print(u'----- 输出参数 %s -----\n%s' % (key, shown))
    return status, exit_status, outputs


def main():
    tool = e2e.load_tool()
    for service, port in tool.PORTS.items():
        tool.BASE_URLS[service] = 'http://%s:%d' % (ENV_NAME, port)
    platform = e2e.E2E(ENV_NAME, '18832008', 'easyops')
    platform.tool = tool
    platform.KINDS = tool.KINDS
    check(u'开始前平台上没有 E2E_ 开头的对象', sum([len(platform.rows(kind)) for kind in tool.KINDS]) == 0)

    status, code, out = run_tool(u'沙箱预览', {'action': u'预览', 'policies': e2e.PIECES, 'object_id': u'', 'overwrite': u'是'})
    check(u'沙箱预览：执行成功、退出码 0', status == 'success' and code == 0, (status, code))
    check(u'沙箱预览：7 个都是新建', u'将新建 7' in out.get('summary', u'') and u'错误 0' in out.get('summary', u''), out.get('summary'))

    status, code, out = run_tool(u'沙箱导入', {'action': u'导入', 'policies': e2e.PIECES, 'object_id': u'', 'overwrite': u'是'})
    check(u'沙箱导入：执行成功、退出码 0', status == 'success' and code == 0, (status, code))
    check(u'沙箱导入：7 个新建', u'新建 7' in out.get('summary', u'') and u'不变 0' in out.get('summary', u''), out.get('summary'))

    status, code, out = run_tool(u'沙箱再预览', {'action': u'预览', 'policies': e2e.PIECES, 'object_id': u'', 'overwrite': u'是'})
    check(u'沙箱再预览：全部不变（幂等）', status == 'success' and u'不变 7' in out.get('summary', u'') and u'更新 0' in out.get('summary', u''), out.get('summary'))

    status, code, out = run_tool(u'沙箱导出', {'action': u'导出', 'policies': u'', 'object_id': u'HOST', 'overwrite': u'是'})
    check(u'沙箱导出（HOST）：执行成功', status == 'success' and code == 0, (status, code))
    check(u'沙箱导出：导出的积木里有 E2E 的 7 个', out.get('exported', u'').count(u'name: E2E_') == 7, out.get('summary'))

    status, code, out = run_tool(u'沙箱预览（文本有错）', {'action': u'预览', 'policies': e2e.PIECES + u'\n---\ntype: condition\nname: 坏的\nobject_id: HOST\nconditions:\n  - metric: a\n    comparator: bigger\n    thresholds: [info=60]\n', 'object_id': u'', 'overwrite': u'是'})
    check(u'沙箱预览（文本有错）：退出码 2，不写入，给出位置与改法', code == 2 and u'没有写入任何数据' in out.get('summary', u'') and u'取值不对' in out.get('report', u''), (status, code, out.get('summary')))

    platform.clean()
    check(u'清理后平台上没有 E2E_ 开头的对象', sum([len(platform.rows(kind)) for kind in tool.KINDS]) == 0)
    print(u'\n平台真跑%s：%d 项，失败 %d 个' % (u'通过' if not FAILS else u'未通过', len(CHECKS), len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    code = 1
    try:
        code = main()
    finally:
        # 任何一步失败都清理
        try:
            tool = e2e.load_tool()
            for service, port in tool.PORTS.items():
                tool.BASE_URLS[service] = 'http://%s:%d' % (ENV_NAME, port)
            platform = e2e.E2E(ENV_NAME, '18832008', 'easyops')
            platform.tool, platform.KINDS = tool, tool.KINDS
            if sum([len(platform.rows(kind)) for kind in tool.KINDS]):
                platform.clean()
                print(u'（收尾）E2E_ 对象已清理')
        except Exception as error:      # noqa: B902 - 收尾清理尽力而为
            print(u'（收尾）清理失败：%r' % error)
    sys.exit(code)
