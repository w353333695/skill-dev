#!/usr/bin/env python3
"""host_password_change.py 的变异测试：逐个注入已知缺陷，确认每个缺陷至少被一个单元测试抓住。

用法（任意目录）：
  python3 development/tests/tools/mutate_host_password_change.py
退出码 0=全部变异体被抓住；1=有变异体存活（说明对应行为没有被测试覆盖，需要补断言）。
变异体写到仓库内 tmp/host-password-change-tests/（可用环境变量 TMPDIR 改），跑完即删，不污染仓库。
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEVELOPMENT = os.path.normpath(os.path.join(HERE, '..', '..'))
SRC = os.path.join(DEVELOPMENT, 'scripts', 'tools', 'host_password_change.py')
TEST = os.path.join(HERE, 'test_host_password_change.py')
base = open(SRC, encoding='utf-8').read()
MUTS = [
 ('写回改走全量更新端点（会清空其它 key）',
  "'%s/%s' % (SECRET_PATH_KV_DATA, name),\n                   body={'data': new_data}",
  "'%s/%s' % (SECRET_PATH_KV, name),\n                   body={'data': new_data}"),
 ('不合并原 data（丢掉其它 key）', 'new_data = dict(old_data)', 'new_data = {}'),
 ('去掉密钥库回读校验', 'if secret_read_value(secret_name, key_name, cert, key) != value_b64:', 'if False:'),
 ('日志不脱敏', 'def _redact(value, depth=0):', 'def _redact(value, depth=0):\n    return value'),
 ('状态不确定时也回滚', "if state == VERIFY_MISMATCH:", 'if False:'),
 ('强校验不看哈希类型白名单', 'kind in CRYPT_VERIFIED_IDS', 'True'),
 ('salt 前缀漏掉 rounds 的 salt', "return hash_text.rsplit('$', 1)[0] + '$'", "'$'.join(hash_text.split('$')[:3]) + '$'"),
 ('非平台环境不输出结果', 'sys.stderr.write(line)', 'pass'),
 ('改密失败不回滚密钥库', '    rollback = secret_restore(secret_name, action_done, old_data, cert, key)\n    if rollback:', '    rollback = []\n    if rollback:'),
 ('预览也真执行', "if action == u'预览':", 'if False:'),
 ('不保证每类字符至少一个', "chars = [rnd.choice(pool) for pool in spec['classes']]", 'chars = []'),
 ('不拦非 root', 'if not is_root:\n        problems.append', 'if False:\n        problems.append'),
 ('改密后不校验 shadow', "state, how, verify_detail = verify_password(password, _shadow_entry(user), old_hash)",
  "state, how, verify_detail = VERIFY_OK, u'x', u'x'"),
 ('key 模板默认值改成不带用户', "key_template = _text(_input('key_template', '{ip}_{user}'))", "key_template = _text(_input('key_template', '{ip}'))"),
 ('密钥服务不可达不拦截', "problems.append(u'密钥服务检查失败：%s' % _text(error))", 'pass'),
 ('特殊字符集混入 shell 元字符', "SPECIAL = '!@#%^*()_+=-[]{}?.'", "SPECIAL = '!@#%^*()_+=-[]{}.?&;'"),
 ('工具直接调用不校验用户是否本地用户', 'check_local_user(user)\n    except ValueError', 'pass\n    except ValueError'),
 ('不接受负数长度校验缺失', "if wanted < 0:\n        raise ValueError", "if False:\n        raise ValueError"),
]
_base = os.environ.get('TMPDIR') or os.path.join(os.path.normpath(os.path.join(DEVELOPMENT, *['..'] * 5)), 'tmp', 'host-password-change-tests')   # development→easyops→platforms→api-orchestrator→skills→仓库根
try:
    os.makedirs(_base, exist_ok=True)
    out_dir = tempfile.mkdtemp(prefix='hpc-mutants-', dir=_base)
except OSError:
    out_dir = tempfile.mkdtemp(prefix='hpc-mutants-')
survived = []
for i, (name, old, new) in enumerate(MUTS):
    count = base.count(old)
    if count != 1:
        print('?? [%02d] %s —— 锚点匹配 %d 次（应为 1），变异未施加' % (i, name, count)); survived.append(name); continue
    path = '%s/m%02d.py' % (out_dir, i)
    open(path, 'w', encoding='utf-8').write(base.replace(old, new))
    env = dict(os.environ, HPC_TOOL_PATH=path)
    proc = subprocess.run([sys.executable, TEST], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    text = proc.stdout.decode('utf-8', 'replace')
    bad = re.findall(r'^(?:ERROR|FAIL): (\S+)', text, re.M)
    if proc.returncode != 0 and bad:
        print('✓ 被抓住 [%02d] %s —— %d 个用例失败，如 %s' % (i, name, len(bad), bad[0].split('.')[-1]))
    else:
        print('✗ 存活   [%02d] %s —— 没有任何测试失败' % (i, name)); survived.append(name)
shutil.rmtree(out_dir, ignore_errors=True)
print('\n变异体 %d 个，存活 %d 个' % (len(MUTS), len(survived)))
sys.exit(1 if survived else 0)
