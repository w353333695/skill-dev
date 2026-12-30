#!/usr/bin/env python3
"""交付「主机密码修改」工具：从平台导出可直接导入工具库的工具包（.tool.tar.gz），并用平台的工具导入预检验证。

背景：工具导入页只认平台导出格式的工具包——压缩包里是一个以工具名命名的目录，内含
._easyPackageConfig.dat、config、script。带说明的交付包、流程包都不能当工具包上传
（会报「[130202]文件目录不存在: ._easyPackageConfig.dat file not exists」）。
本脚本直接取平台导出的原样内容，不自己拼。

用法:
  python3 build_host_password_change_tool_package.py --tool-id <32hex> --v-id <32hex> [--out-dir <目录>]

  --tool-id  工具 ID
  --v-id     要交付的版本 ID（32 位 hex）
  --out-dir  产物目录（默认：仓库根 tmp/host-password-change/tool-<版本名>）

产物:
  工具包_<工具名>_<版本名>.tool.tar.gz   平台导出的原样内容（只改文件名；导入只看内容）
  <工具名>_导入说明.md                   导入说明，源文件是同目录的 host_password_change.导入说明.md

平台调用经 scripts/run.sh（api-cli）取工具信息；导出是二进制、导入预检是 multipart，api-cli 不便处理，直连后端。
退出码: 0=导出成功且导入预检 code=0；1=导入预检未通过；2=平台调用失败或包内容与仓库源码不一致
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile

# 从本文件往上数：tools(0) → scripts(1) → development(2) → easyops(3) → platforms(4) → api-orchestrator(5，skill 根)
#              → skills(6) → 仓库根(7)
HERE = os.path.dirname(os.path.abspath(__file__))
def up(level):
    return os.path.normpath(os.path.join(HERE, *(['..'] * level)))
DEVELOPMENT, PLATFORMS, SKILL_ROOT, REPO_ROOT = up(2), up(4), up(5), up(7)
RUN_SH = os.path.join(SKILL_ROOT, 'scripts', 'run.sh')
AUTOOPS_SPEC = os.path.join(PLATFORMS, 'easyops', 'easyops-autoops.yaml')
SRC_TOOL = os.path.join(HERE, 'host_password_change.py')
SRC_NOTES = os.path.join(HERE, 'host_password_change.导入说明.md')
# 用本 skill 自己的清单（随代码一起更新），而不是部署根或别处可能过期的副本
os.environ.setdefault('API_CLI_PLATFORMS_DIR', PLATFORMS)
TOOL_MEMBERS = ('._easyPackageConfig.dat', 'config', 'script')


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
        sys.exit('[工具包] 找不到环境文件 %s（用 scripts/run.sh env 核对环境；部署根用 API_CLI_DEPLOYMENT_ROOT 指定）' % path)
    for path in files:
        if not os.path.isfile(path):
            continue
        for line in open(path, encoding='utf-8'):
            match = re.match(r'\s*(?:export\s+)?%s=(.*)$' % re.escape(key), line.strip())
            if match:
                return match.group(1).strip().strip('"').strip("'")
    return ''


def backend(method, path, body=None, content_type=None):
    """直连 tool_service 后端（HTTP，org/user/Host 请求头）。返回 (HTTP 状态码, 响应正文 bytes)。"""
    try:
        from urllib.parse import urlsplit
    except ImportError:                                       # Python 2
        from urlparse import urlsplit
    import http.client
    parts = urlsplit(env_value('EASYOPS_AUTOOPS_BACKEND_URL').rstrip('/'))
    headers = {'org': env_value('EASYOPS_ORG'), 'user': env_value('EASYOPS_USER'), 'Host': 'admin.easyops.local'}
    if content_type:
        headers['Content-Type'] = content_type
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=120)
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description='导出「主机密码修改」工具包并做导入预检')
    parser.add_argument('--tool-id', required=True, help='工具 ID（32 位 hex）')
    parser.add_argument('--v-id', required=True, help='要交付的版本 ID（32 位 hex）')
    parser.add_argument('--out-dir', help='产物目录（默认 仓库根 tmp/host-password-change/tool-<版本名>）')
    args = parser.parse_args()

    proc = subprocess.run([RUN_SH, '--spec', AUTOOPS_SPEC, 'tool', 'get', args.tool_id, '--vId', args.v_id, '--insecure'],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        tool = (json.loads(proc.stdout.decode('utf-8', 'replace')).get('data') or {})
    except ValueError:
        tool = {}
    if proc.returncode != 0 or not tool.get('vName'):
        sys.exit('[工具包] 读取工具失败: %s' % (proc.stderr or proc.stdout).decode('utf-8', 'replace')[:300])
    name, version = tool.get('name') or '', tool.get('vName')
    out_dir = args.out_dir or os.path.join(REPO_ROOT, 'tmp', 'host-password-change', 'tool-%s' % version)
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)

    # 1) 平台导出（原样内容）
    status, raw = backend('GET', '/tools/%s/export?versionId=%s' % (args.tool_id, args.v_id))
    if status != 200:
        sys.exit('[工具包] 导出失败：HTTP %s %s' % (status, raw[:200]))
    package_name = '工具包_%s_%s.tool.tar.gz' % (name, version)
    package_path = os.path.join(out_dir, package_name)
    with open(package_path, 'wb') as handle:
        handle.write(raw)

    # 2) 包内容核对：一个以工具名命名的目录、三个文件、脚本与仓库源码一致
    try:
        tar = tarfile.open(fileobj=io.BytesIO(raw))
    except tarfile.TarError as error:
        sys.exit('[工具包] 导出内容不是 tar 包：%s' % error)
    with tar:
        members = dict((m.name, m) for m in tar.getmembers() if m.isfile())
        expected = ['%s/%s' % (name, part) for part in TOOL_MEMBERS]
        if sorted(members) != sorted(expected):
            sys.exit('[工具包] 包结构不对（应为 %s）：%s' % (expected, sorted(members)))
        script = tar.extractfile(members['%s/script' % name]).read().decode('utf-8', 'replace')
        config = json.loads(tar.extractfile(members['%s/config' % name]).read().decode('utf-8', 'replace'))
    source = open(SRC_TOOL, encoding='utf-8').read()
    if script.rstrip('\n') != source.rstrip('\n'):
        sys.exit('[工具包] 包内脚本与仓库源码 host_password_change.py 不一致：先把最新源码发到平台再打包')
    source_version = re.search(r"TOOL_VERSION = '([^']+)'", source).group(1)
    if source_version != version:
        sys.exit('[工具包] 版本对不上：平台 %s / 源码 %s' % (version, source_version))

    # 3) 平台的工具导入预检（multipart，字段名 files）
    boundary = '----hpcToolPackageBoundary'
    body = ('--%s\r\nContent-Disposition: form-data; name="files"; filename="%s"\r\n'
            'Content-Type: application/gzip\r\n\r\n' % (boundary, package_name)).encode('utf-8') + raw
    body += ('\r\n--%s--\r\n' % boundary).encode('utf-8')
    status, raw_check = backend('POST', '/api/tool_service/v1/batch/import/pkg/check', body,
                                'multipart/form-data; boundary=%s' % boundary)
    try:
        check = json.loads(raw_check.decode('utf-8', 'replace'))
    except ValueError:
        check = {'code': status, 'error': raw_check[:200]}
    code = check.get('code')
    data = check.get('data') or {}
    config_tool = config.get('tool') if isinstance(config.get('tool'), dict) else config
    print('工具包: %s（%d 字节）' % (package_path, len(raw)))
    print('  工具「%s」%s（vId=%s）；包内 3 个文件，脚本与仓库源码一致（TOOL_VERSION=%s）' % (name, version, args.v_id, source_version))
    print('导入预检: code=%s %s' % (code, check.get('error') or ''))
    for item in data.get('tools') or []:
        print('  %s %s: importType=%s' % (item.get('name'), item.get('versionName'), item.get('importType')))
    for item in (data.get('libs') or []):
        print('  依赖库 %s: %s' % (item.get('name'), item.get('result')))

    # 4) 导入说明
    notes_path = os.path.join(out_dir, '%s_导入说明.md' % name)
    shutil.copyfile(SRC_NOTES, notes_path)
    print('导入说明: %s' % notes_path)
    print('sha256: %s  %s' % (hashlib.sha256(raw).hexdigest(), package_name))
    if code not in (0, '0'):
        print('导入预检未通过')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
