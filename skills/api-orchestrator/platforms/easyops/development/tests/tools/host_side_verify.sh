#!/usr/bin/env bash
# host_side_verify.sh —— 在目标主机上独立校验「密钥管理里存的密码」与「本机账户密码」是否一致。
#
# 通过 EasyOps 的 run_cmd 工具下发到目标主机、以 root 执行（run_tool 的用法见 e2e 脚本）。用法：
#   bash host_side_verify.sh <密钥名> <key 名> [系统用户]      # key 名省略时按 {ip 下划线}_{用户} 推导
# 或直接运行看帮助：bash host_side_verify.sh --help
#
# 校验是独立的：不复用「主机密码修改」工具的任何代码，自己用密钥服务的客户端证书去取值，再在本机验证。
#   ① 取值：用本机的 secret_service 客户端证书（mTLS）调密钥服务的单值接口，得到 base64 并解码——只在进程内存里
#   ② 反算：用取回的密码对本机 shadow 做反算
#   ③ 登录：用取回的密码以该用户身份 SSH 登录本机执行 whoami（走完整的认证栈，比反算更接近真实使用）
# 密码不会出现在这个脚本的正文、命令行参数、输出或执行记录里——脚本正文（也就是执行记录里能看到的东西）
# 不含密码，取值在进程内完成。输出只有各项校验的结论。
#
# 前提：目标主机上有密钥服务的客户端证书（自动探测常见位置，或用环境变量 HPC_CERT_DIR 指定目录），
#       并且密钥服务可达（默认按 127.0.0.1:8154，可用环境变量 HPC_SECRET_HOST 改）。
# 退出码：0=三项全部通过；1=有不一致；2=前提不满足（取不到值等）
set -u
NAME="${1:-}"; KEY="${2:-}"; USER_NAME="${3:-}"
case "$NAME" in ""|-h|--help) sed -n '2,/^set -u/p' "$0" | sed '$d'; exit 2;; esac
CERT_DIR="${HPC_CERT_DIR:-}"
SECRET_HOST="${HPC_SECRET_HOST:-127.0.0.1:8154}"
API_USER="${HPC_API_USER:-easyops}"
ORG="${HPC_ORG:-}"
if [ -z "$CERT_DIR" ]; then
  for d in /usr/local/easyops/secret_service/conf/ssl /usr/local/easyops/api_gateway/conf/ssl; do
    if [ -f "$d/client.cer" ] && [ -f "$d/client.key" ]; then CERT_DIR="$d"; break; fi
  done
fi
[ -n "$CERT_DIR" ] || { echo "RESULT=前提不满足：本机找不到密钥服务的客户端证书（可用 HPC_CERT_DIR 指定目录）"; exit 2; }
if [ -z "$ORG" ]; then
  ORG=$(/usr/local/easyops/python/bin/python -c "
import re
raw = open('/usr/local/easyops/agent/conf/conf.yaml').read()
m = re.search(r'(?m)^\s*client_id\s*:\s*[\"\']?([^#\s\"\']+)', raw)
print(m.group(1) if m else '')" 2>/dev/null)
fi
[ -n "$ORG" ] || { echo "RESULT=前提不满足：读不到 agent 配置里的 org（可用 HPC_ORG 指定）"; exit 2; }
if [ -z "$USER_NAME" ]; then
  USER_NAME=$(printf '%s' "$KEY" | sed -E 's/^[0-9]+(_[0-9]+)*_//')
fi
[ -n "$NAME" ] && [ -n "$KEY" ] || { echo "RESULT=前提不满足：需要 <密钥名> 与 <key 名> 两个参数"; exit 2; }

# 把参数交给 python；密码的取回与校验都在 python 进程内完成
NAME="$NAME" KEY="$KEY" USER_NAME="$USER_NAME" CERT_DIR="$CERT_DIR" SECRET_HOST="$SECRET_HOST" API_USER="$API_USER" ORG="$ORG" \
/usr/local/easyops/python/bin/python - <<'PY'
# -*- coding: utf-8 -*-
import os, sys, json, base64, subprocess, crypt, spwd, pty, select, time, re

def out(tag, text):
    sys.stdout.write(('%s=%s\n' % (tag, text)).encode('utf-8'))
    sys.stdout.flush()

name, key, user = os.environ['NAME'], os.environ['KEY'], os.environ['USER_NAME']
cert_dir, secret_host, api_user, org = (os.environ[k] for k in ('CERT_DIR', 'SECRET_HOST', 'API_USER', 'ORG'))

# ① 取值（curl 的输出直接进管道，不落盘）
cmd = ['curl', '-sk', '-m', '10', '--cert', cert_dir + '/client.cer', '--key', cert_dir + '/client.key',
       '-H', 'Host: admin.easyops.local', '-H', 'org: ' + org, '-H', 'user: ' + api_user, '-w', '\n%{http_code}',
       'https://%s/api/v1/secret_service/data/kv/%s/key/%s' % (secret_host, name, key)]
proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
raw, _ = proc.communicate()
body, _, status = raw.rpartition('\n')
if proc.returncode != 0 or status != '200':
    # 404 的两种含义：key 不存在（确定的不一致）／实例不存在（读延迟或无权限）
    try:
        err = json.loads(body).get('error', '')
    except Exception:
        err = body[:120]
    out('RESULT', u'前提不满足：取不到密钥值（HTTP %s，curl 退出码 %s）：%s' % (status, proc.returncode, err))
    sys.exit(2)
try:
    value_b64 = json.loads(body)['data']['value']
    password = base64.b64decode(value_b64)
except Exception as error:
    out('RESULT', u'前提不满足：密钥值不是合法的 base64（%s）' % error)
    sys.exit(2)
out(u'取值', u'已从密钥管理取回 %s/%s（密码长度 %d，值不显示）' % (name, key, len(password)))

# ② 反算 shadow
hash_text = None
try:
    entry = spwd.getspnam(user)
    hash_text = getattr(entry, 'sp_pwdp', None) or getattr(entry, 'sp_pwd', None)
except Exception:
    for line in open('/etc/shadow'):
        fields = line.rstrip('\n').split(':')
        if fields[0] == user:
            hash_text = fields[1]
            break
if not hash_text or '$' not in hash_text:
    out(u'反算', u'无法进行：读不到 %s 的 shadow 哈希' % user)
    rc = 1
else:
    salt = hash_text.rsplit('$', 1)[0] + '$'
    computed = crypt.crypt(password, salt)
    matched = (computed == hash_text)
    out(u'反算', u'MATCH（用密钥库里的密码反算与本机 shadow 一致）' if matched
        else u'DIFF（密钥库里的密码与本机 shadow 不一致）')
    rc = 0 if matched else 1

# ③ 真实登录：以该用户身份 SSH 登录本机。只尝试一次密码，不会累加失败次数。
def ssh_login(user, password, timeout=25):
    argv = ['ssh', '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null', '-o',
            'PreferredAuthentications=password,keyboard-interactive', '-o', 'PubkeyAuthentication=no', '-o',
            'NumberOfPasswordPrompts=1', '-o', 'ConnectTimeout=8', '-o', 'LogLevel=ERROR', '%s@127.0.0.1' % user, 'whoami']
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.execvp('ssh', argv)
        finally:
            os._exit(127)
    seen, sent, deadline = '', False, time.time() + timeout
    while time.time() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.5)
        if ready:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            seen += chunk
            if not sent and re.search(r'[Pp]assword:?\s*$', seen):
                os.write(fd, password + '\n')
                sent = True
        else:
            done, _ = os.waitpid(pid, os.WNOHANG)
            if done == pid:
                break
    try:
        os.close(fd)
    except OSError:
        pass
    try:
        _, status = os.waitpid(pid, 0)
    except OSError:
        status = 1
    return seen, status

seen, status = ssh_login(user, password)
logged_in = (status == 0 and re.search(r'(^|\n)%s(\r?\n|$)' % re.escape(user), seen) is not None)
tail = ' '.join(l.strip() for l in seen.strip().split('\n')[-2:] if l.strip() and 'password' not in l.lower())[:120]
out(u'登录', (u'OK（用密钥库里的密码以 %s 身份 SSH 登录本机成功，whoami=%s）' % (user, user)) if logged_in
    else (u'FAIL（SSH 登录未成功，退出码 %s：%s）' % (status, tail or u'无输出')))
if not logged_in:
    rc = 1
out('RESULT', u'一致：密钥管理中的密码与本机账户 %s 的密码一致' % user if rc == 0
    else u'不一致或未能确认：请查看上面各项')
sys.exit(rc)
PY
