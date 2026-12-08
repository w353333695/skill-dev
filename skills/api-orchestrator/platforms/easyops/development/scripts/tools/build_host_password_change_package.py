#!/usr/bin/env python3
"""组装「主机密码修改」的离线交付包：可导入的流程包 + 带导入说明与源码的交付包（都是 tar.gz）。

为什么需要它：平台的「导出流程」会去取依赖工具的最新【生产】版本，工具只有开发版时导出报 500
（「获取工具最新版本异常」）。本脚本按流程节点引用的具体版本取工具包，再与平台回读的流程定义组装，
包结构与平台自己导出的一致（V1/V2 双兼容），最后调平台的导入预检确认包可被解析。

用法:
  python3 build_host_password_change_package.py --flow-id <32hex> --pkg-version 1.0.3 [--out-dir <目录>]

  --flow-id      流程 ID（取流程当前版本的定义与节点引用的工具版本）
  --pkg-version  交付版本号（也是文件名里的版本，如 1.0.3）
  --out-dir      产物目录（默认：仓库根 tmp/host-password-change/deliver-<版本>）

产物:
  流程包_主机密码修改_<版本>.flow.tar.gz   根目录四件套：._easyPackageConfig.dat（V1 用）、
                                           _easyops_flow_info.json、_easyops_tar_meta.json、tool_batch_export.tar.gz（V2 用）
  主机密码修改_<版本>.tar.gz               交付包：导入说明 + 上面的流程包 + 工具源码 + 校验/e2e 脚本 + 流程与工具定义
                                           （给人看的，不能当流程包导入；tar 用 PAX 格式，中文文件名在 Linux 与
                                           Windows 解压工具里都不乱码）

平台调用全部经 scripts/run.sh（api-cli）；导入预检是 multipart，api-cli 不支持，直连后端。
⚠️哈希与重新打包：流程包【不可复现】——里面的工具包是平台每次现导的，带着导出时间
（内层文件的时间戳与 ._easyPackageConfig.dat 每次都不同），所以每运行一次本脚本，流程包与交付包的 sha256 都会变。
交付包本身是确定性生成的（固定属主与时间戳、gzip 头不带时间），流程包相同它就相同。
因此：sha256 文件要跟着【实际交付的那一次】产物走；要核对完整性就拿已交付的文件算，不要重新打包再比。

退出码: 0=组装完成且导入预检 code=0；1=导入预检未通过；2=平台调用失败或参数/环境不满足
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import gzip
import tarfile

# 从本文件往上数：tools(0) → scripts(1) → development(2) → easyops(3) → platforms(4) → api-orchestrator(5，skill 根)
#              → skills(6) → 仓库根(7)
HERE = os.path.dirname(os.path.abspath(__file__))
def up(level):
    return os.path.normpath(os.path.join(HERE, *(['..'] * level)))
DEVELOPMENT, PLATFORMS, SKILL_ROOT, REPO_ROOT = up(2), up(4), up(5), up(7)
RUN_SH = os.path.join(SKILL_ROOT, 'scripts', 'run.sh')
AUTOOPS_SPEC = os.path.join(PLATFORMS, 'easyops', 'easyops-autoops.yaml')
# 用本 skill 自己的清单（随代码一起更新），而不是部署根或别处可能过期的副本
os.environ.setdefault('API_CLI_PLATFORMS_DIR', PLATFORMS)
SRC_TOOL = os.path.join(HERE, 'host_password_change.py')
SRC_VERIFY = os.path.join(DEVELOPMENT, 'tests', 'tools', 'host_side_verify.sh')
SRC_E2E = os.path.join(DEVELOPMENT, 'tests', 'tools', 'e2e_host_password_change.sh')
SRC_NOTES = os.path.join(HERE, 'host_password_change.导入说明.md')
TOOL_SOURCE_VERSION = re.search(r"TOOL_VERSION = '([^']+)'", open(SRC_TOOL, encoding='utf-8').read()).group(1)


def api(args, body=None):
    """经 run.sh 调 api-cli；返回 (退出码, 标准输出, 错误输出)。"""
    cmd = [RUN_SH, '--spec', AUTOOPS_SPEC] + args + ['--insecure']
    if body is not None:
        cmd += ['--yes', '--body', json.dumps(body, ensure_ascii=False)]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return proc.returncode, proc.stdout.decode('utf-8', 'replace'), proc.stderr.decode('utf-8', 'replace')


def api_json(args, body=None, what='', binary=False):
    """调接口并校验业务码；binary=True 表示响应已由 --output 落盘、标准输出为空（如工具包导出）。"""
    rc, out, err = api(args, body)
    if rc != 0:
        sys.exit('[交付包] %s失败: %s' % (what, (err or out).strip()[:300]))
    if binary:
        return {}
    try:
        parsed = json.loads(out)
    except ValueError:
        sys.exit('[交付包] %s返回的不是 JSON: %s' % (what, out[:200]))
    if parsed.get('code') not in (0, '0'):
        sys.exit('[交付包] %s平台返回错误: code=%s error=%s' % (what, parsed.get('code'), parsed.get('error')))
    return parsed.get('data')


def env_value(key):
    """从部署根的环境文件里取一个非密配置项（地址、org、user）。"""
    root = os.environ.get('API_CLI_DEPLOYMENT_ROOT') or os.path.join(os.getcwd(), '.api-orchestrator')
    path = os.path.join(root, 'env.d', '%s.env' % os.environ.get('API_CLI_DEPLOYMENT', 'demo'))
    if not os.path.isfile(path):
        sys.exit('[交付包] 找不到环境文件 %s（先设置 API_CLI_DEPLOYMENT_ROOT）' % path)
    for line in open(path, encoding='utf-8'):
        match = re.match(r'\s*(?:export\s+)?%s=(.*)$' % re.escape(key), line.strip())
        if match:
            return match.group(1).strip().strip('"').strip("'")
    return ''


def import_check(package_path):
    """调平台导入预检（POST /flows/import/check，multipart：只有 file 一个表单项；org/user/Host 走请求头）。
    返回 (code, data)。在源环境里预检时，工具显示 versionExist、流程显示 verNameConflict 都是正常的
    （对象本来就在这个平台上）；到新环境导入会显示为新建。"""
    try:
        from urllib.parse import urlsplit
    except ImportError:                                       # Python 2
        from urlparse import urlsplit
    import http.client
    base = env_value('EASYOPS_AUTOOPS_BACKEND_URL').rstrip('/')
    parts = urlsplit(base)
    boundary = '----hpcPackageBoundary'
    body = ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
            'Content-Type: application/gzip\r\n\r\n' % (boundary, os.path.basename(package_path))).encode('utf-8')
    with open(package_path, 'rb') as stream:
        body += stream.read()
    body += ('\r\n--%s--\r\n' % boundary).encode('utf-8')
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=60)
    try:
        conn.request('POST', '/flows/import/check', body=body, headers={
            'org': env_value('EASYOPS_ORG'), 'user': env_value('EASYOPS_USER'), 'Host': 'admin.easyops.local',
            'Content-Type': 'multipart/form-data; boundary=%s' % boundary})
        raw = conn.getresponse().read()
    finally:
        conn.close()
    result = json.loads(raw.decode('utf-8'))
    return result.get('code'), result.get('data') or {}


def main():
    parser = argparse.ArgumentParser(description='组装「主机密码修改」流程的离线交付包')
    parser.add_argument('--flow-id', required=True, help='流程 ID（32 位 hex）')
    parser.add_argument('--pkg-version', required=True, help='交付版本号，如 1.0.3')
    parser.add_argument('--out-dir', help='产物目录（默认 仓库根 tmp/host-password-change/deliver-<版本>）')
    args = parser.parse_args()

    repo_tmp = os.path.join(REPO_ROOT, 'tmp', 'host-password-change')
    out_dir = args.out_dir or os.path.join(repo_tmp, 'deliver-%s' % args.pkg_version)
    for path in (out_dir, os.path.join(out_dir, 'pkg')):
        if not os.path.isdir(path):
            os.makedirs(path)

    # 1) 流程定义（当前版本）——与节点引用的工具版本
    flow = api_json(['flow', 'get', args.flow_id], what='读取流程')
    steps = flow.get('stepList') or []
    if not steps or flow.get('vName') != args.pkg_version:
        sys.exit('[交付包] 流程当前版本是 %s（期望 %s），或没有节点' % (flow.get('vName'), args.pkg_version))
    used = {}
    for step in steps:
        if step.get('toolId') and step.get('vId'):
            used[(step['toolId'], step['vId'])] = None
    if len(used) != 1:
        sys.exit('[交付包] 本脚本只处理单工具节点的流程；该流程引用了 %d 个工具版本' % len(used))
    (tool_id, tool_vid), = used.keys()
    tool = api_json(['tool', 'get', tool_id, '--vId', tool_vid], what='读取工具') or {}
    if tool.get('vName') != TOOL_SOURCE_VERSION or args.pkg_version != TOOL_SOURCE_VERSION:
        sys.exit('[交付包] 版本对不上：流程 %s / 平台工具 %s / 源码 %s' % (args.pkg_version, tool.get('vName'), TOOL_SOURCE_VERSION))
    info_text = json.dumps(flow, ensure_ascii=False, indent=2)
    tar_meta = {'tools': {'%s_%s' % (tool_id, tool_vid): {
        'toolId': tool_id, 'name': tool.get('name') or '', 'versionId': tool_vid, 'versionName': tool.get('vName') or ''}},
        'flows': {}}

    # 2) 工具包（按指定版本批量导出）
    tool_tar = os.path.join(out_dir, 'pkg', 'tool_batch_export.tar.gz')
    api_json(['tool_package', 'batch_export', '--output', tool_tar], {'exportList': [{'toolId': tool_id, 'versionId': tool_vid}]},
             what='导出工具包', binary=True)
    if not os.path.isfile(tool_tar) or not tarfile.is_tarfile(tool_tar):
        sys.exit('[交付包] 工具包没有落盘或不是 tar.gz: %s' % tool_tar)
    with tarfile.open(tool_tar) as tar:
        members = tar.getnames()
    if not any(m.startswith('%s_%s/' % (tool_id, tool_vid)) for m in members):
        sys.exit('[交付包] 工具包里没有目录 %s_%s' % (tool_id, tool_vid))

    # 3) 组装流程包：四件套放压缩包根目录（平台 V2 导入只认根目录；V1 只读 dat）
    pkg_name = '流程包_主机密码修改_%s.flow.tar.gz' % args.pkg_version
    pkg_path = os.path.join(out_dir, pkg_name)
    files = [('._easyPackageConfig.dat', info_text), ('_easyops_flow_info.json', info_text),
             ('_easyops_tar_meta.json', json.dumps(tar_meta, ensure_ascii=False, indent=2))]
    with tarfile.open(pkg_path, 'w:gz', format=tarfile.GNU_FORMAT) as tar:
        for name, text in files:
            data = text.encode('utf-8')
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            info.uid = info.gid = 0
            info.uname = info.gname = ''
            tar.addfile(info, io.BytesIO(data))
        with open(tool_tar, 'rb') as stream:
            member = tar.gettarinfo(tool_tar, arcname='tool_batch_export.tar.gz')
            member.uid = member.gid = 0
            member.uname = member.gname = ''
            member.mode, member.mtime = 0o644, 0
            tar.addfile(member, stream)
    with tarfile.open(pkg_path) as tar:
        names = sorted(tar.getnames())
    if names != sorted(['._easyPackageConfig.dat', '_easyops_flow_info.json', '_easyops_tar_meta.json', 'tool_batch_export.tar.gz']):
        sys.exit('[交付包] 流程包根目录内容不对: %s' % names)

    # 4) 平台导入预检
    code, data = import_check(pkg_path)
    tools, flows = data.get('tools') or [], data.get('flows') or []
    print('流程包: %s（%d 字节）' % (pkg_path, os.path.getsize(pkg_path)))
    print('  流程「%s」%s，工具「%s」%s（vId=%s）' % (flow.get('name'), flow.get('vName'), tool.get('name'), tool.get('vName'), tool_vid))
    print('导入预检: code=%s' % code)
    for item in tools:
        print('  工具 %s %s: importType=%s result=%s' % (item.get('name'), item.get('versionName'), item.get('importType'), item.get('result')))
    for item in flows:
        print('  流程 %s %s: flowType=%s importType=%s result=%s' % (
            item.get('name'), item.get('versionName'), item.get('flowType'), item.get('importType'), item.get('result')))

    # 5) 交付包（tar.gz）：导入说明 + 流程包 + 源码 + 定义
    bundle_name = '主机密码修改_%s.tar.gz' % args.pkg_version
    bundle_path = os.path.join(out_dir, bundle_name)
    members = [('导入说明.md', open(SRC_NOTES, encoding='utf-8').read().encode('utf-8'), 0o644),
               (pkg_name, open(pkg_path, 'rb').read(), 0o644),
               ('src/host_password_change.py', open(SRC_TOOL, 'rb').read(), 0o755),
               ('src/host_side_verify.sh', open(SRC_VERIFY, 'rb').read(), 0o755),
               ('src/e2e_host_password_change.sh', open(SRC_E2E, 'rb').read(), 0o755),
               ('definition/flow.json', info_text.encode('utf-8'), 0o644),
               ('definition/tool.json', json.dumps(tool, ensure_ascii=False, indent=2).encode('utf-8'), 0o644)]
    top = '主机密码修改_%s' % args.pkg_version
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w', format=tarfile.PAX_FORMAT) as tar:
        for name, data, mode in members:
            info = tarfile.TarInfo('%s/%s' % (top, name))
            info.size, info.mode, info.mtime = len(data), mode, 0
            info.uid = info.gid = 0
            info.uname = info.gname = ''
            tar.addfile(info, io.BytesIO(data))
    with open(bundle_path, 'wb') as handle:
        with gzip.GzipFile(filename='', mode='wb', fileobj=handle, mtime=0) as gz:   # gzip 头不写文件名与时间
            gz.write(raw.getvalue())
    with tarfile.open(bundle_path) as tar:
        names = tar.getnames()
    if names != ['%s/%s' % (top, name) for name, _, _ in members]:
        sys.exit('[交付包] 交付包内容不对: %s' % names)
    print('交付包: %s（%d 字节）' % (bundle_path, os.path.getsize(bundle_path)))
    if code not in (0, '0'):
        print('导入预检未通过')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
