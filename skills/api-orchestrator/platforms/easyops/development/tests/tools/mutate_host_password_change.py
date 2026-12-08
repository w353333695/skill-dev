#!/usr/bin/env python3
"""host_password_change.py 的变异测试：逐个注入已知缺陷，确认每个缺陷至少被一个单元测试抓住。

用法（任意目录）：
  python3 development/tests/tools/mutate_host_password_change.py
退出码 0=全部变异体被抓住；1=有变异体存活（说明对应行为没有被测试覆盖，需要补断言）或锚点失效。
变异体写到仓库内 tmp/host-password-change-tests/（可用环境变量 TMPDIR 改），跑完即删，不污染仓库。

清单里第 18 条就是 1.0.0 线上暴露的那个 bug（比较 nsswitch 库名时没去掉冒号）——它当时能溜出去，
是因为流程测试把整段账户检查换成了假实现；现在这条必须永远被抓住。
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
 # ---- 密钥库读写与回滚 ----
 ('写回改走全量更新端点（会清空其它 key）',
  "'%s/%s' % (SECRET_PATH_KV_DATA, name),\n                   body={'data': new_data}",
  "'%s/%s' % (SECRET_PATH_KV, name),\n                   body={'data': new_data}"),
 ('不合并原 data（丢掉其它 key）', 'new_data = dict(old_data)', 'new_data = {}'),
 ('去掉密钥库回读校验', 'if secret_read_value(secret_name, key_name, cert, key) != value_b64:', 'if False:'),
 ('日志不脱敏', 'def _redact(value, depth=0):', 'def _redact(value, depth=0):\n    return value'),
 ('状态不确定时也回滚', "if state == VERIFY_MISMATCH:", 'if False:'),
 ('改密失败不回滚密钥库',
  '    rollback = secret_rollback(secret_name, key_name, value_b64, old_value_b64, cert, key)\n    if rollback:',
  '    rollback = []\n    if rollback:'),
 ('密钥库写入/回读失败分支不回滚',
  "        rollback = secret_rollback(secret_name, key_name, value_b64, old_value_b64, cert, key)\n        note = u'；密钥库已恢复'",
  "        rollback = []\n        note = u'；密钥库已恢复'"),
 ('回滚时把旧值当成「原来没有这个 key」（去掉而不是恢复）',
  "    old_value_b64 = (existing.get('data') or {}).get(key_name) if existing is not None else None",
  '    old_value_b64 = None'),
 ('回滚不确认密钥确是本次新建的就删除',
  "    if old_value_b64 is None and data == {key_name: value_b64}:", "    if old_value_b64 is None:"),
 ('回滚时该 key 的当前值对不上也照样撤销', "    if data.get(key_name) != value_b64:\n", "    if False:\n"),
 ('回滚撤销时清空整条密钥的数据（抹掉别人的 key）', "        data.pop(key_name, None)", "        data = {}"),
 ('删除后不读回确认', "            left = secret_get(name, cert, key)\n            if left is not None:",
  "            left = None\n            if left is not None:"),
 ('撤销后不读回确认', "        after = secret_get(name, cert, key)\n        if after is None",
  "        after = None\n        if after is None"),
 ('spwd 只认 Python 3 的字段名（agent 的 2.7 上会报属性错误）',
  "            hash_text = getattr(entry, 'sp_pwdp', None) or getattr(entry, 'sp_pwd', None)",
  "            hash_text = getattr(entry, 'sp_pwdp', None)"),
 ('报告里复杂度一行多拼一个「位」',
  "                                    u'' if size == COMPLEXITY[level]['length']",
  "                                    u' 位' if size == COMPLEXITY[level]['length']"),
 ('密钥服务不可达不拦截',
  "            check(u'密钥服务', False, detail, _advice(detail))",
  '            pass'),
 # ---- 密钥名 / key ----
 ('密钥名与 key 放行非 ASCII', "KEY_RE = re.compile(r'^[0-9A-Za-z_.-]{1,255}$')",
  "KEY_RE = re.compile(r'^[\\w.-]{1,255}$')"),
 ('key 模板默认值改成不带用户', "key_template = _text(_input('key_template', '{ip}_{user}'))",
  "key_template = _text(_input('key_template', '{ip}'))"),
 # ---- 密码生成与校验 ----
 ('强校验不看哈希类型白名单', 'kind in CRYPT_VERIFIED_IDS', 'True'),
 ('salt 前缀漏掉 rounds 的 salt', "return hash_text.rsplit('$', 1)[0] + '$'",
  "'$'.join(hash_text.split('$')[:3]) + '$'"),
 ('不保证每类字符至少一个', "chars = [rnd.choice(pool) for pool in spec['classes']]", 'chars = []'),
 ('特殊字符集混入 shell 元字符', "SPECIAL = '!@#%^*()_+=-[]{}?.'", "SPECIAL = '!@#%^*()_+=-[]{}.?&;'"),
 ('不接受负数长度校验缺失', "if wanted < 0:\n        raise ValueError", "if False:\n        raise ValueError"),
 ('改密后不校验', "state, how, verify_detail = verify_change(user, password, old_hash)",
  "state, how, verify_detail = VERIFY_OK, u'x', u'x'"),
 ('预览也真执行', "if action == u'预览':", 'if False:'),
 ('非平台环境不输出结果', 'sys.stderr.write(line)', 'pass'),
 ('不拦无权限身份',
  "    check(u'执行身份', is_admin,",
  "    check(u'执行身份', True,"),
 # ---- Linux：认证方式检查（1.0.0 的线上 bug 就在这里）----
 ('【1.0.0 线上 bug】比较 nsswitch 库名时不去冒号',
  "if len(parts) >= 2 and parts[0].rstrip(':') == 'passwd':", "if len(parts) >= 2 and parts[0] == 'passwd':"),
 ('nsswitch 没有 passwd 行时不按默认处理', "            return list(default)\n    except IOError as error:",
  "            return None\n    except IOError as error:"),
 ('nsswitch 文件不存在时不按默认处理', "        if error.errno == errno.ENOENT:\n            return list(default)",
  "        if False:\n            return list(default)"),
 ('读不到 nsswitch 时不在报告里注明',
  "    source_text = u' '.join(sources) if sources else u'读不到 %s' % NSSWITCH_CONF",
  "    source_text = u' '.join(sources) if sources else u''"),
 ('不比对解析结果与本地条目（被集中认证同名账户覆盖也改）',
  '    if resolved_fields != local:\n',
  '    if False:\n'),
 ('nsswitch 动作项不过滤空串',
  "return [name for name in (item.split('[', 1)[0] for item in parts[1:]) if name]",
  "return [item.split('[', 1)[0] for item in parts[1:]]"),
 ('compat 被当成非本地认证源（会多出一条提示）',
  "LOCAL_FIRST_SOURCES = ('files', 'compat')",
  "LOCAL_FIRST_SOURCES = ('files',)"),
 ('不检查账户是否在 /etc/passwd',
  '    if local is None:\n',
  '    if local is None and resolved is None:\n'),
 ('系统不认识的账户也放行',
  '    except KeyError:\n        resolved = None',
  '    except KeyError:\n        pass'),
 ('不校验 Linux 用户名', "    if not USER_RE.match(user):\n", "    if False:\n"),
 ('流程里不做账户检查',
  '        notes = check_local_user(user)\n',
  '        notes = []\n'),
 ('shadow 文件解析取错字段', "                if fields[0] == user:\n                    return fields[1]",
  "                if fields[0] == user:\n                    return fields[3]"),
 ('chpasswd 没把密码写进 stdin', "proc.stdin.write(_bytes(user + ':' + password + '\\n'))",
  "proc.stdin.write(_bytes(user + ':\\n'))"),
 ('chpasswd 非零退出也当成功', "        if proc.returncode != 0:\n            return False, u'chpasswd 退出码",
  "        if False:\n            return False, u'chpasswd 退出码"),
 ('chpasswd 不等待结束', 'while proc.poll() is None:', 'while proc.poll() is None and False:'),
 # ---- Windows：分派与分支 ----
 ('权限判断不走 Windows 分支',
  "    if _is_windows():\n        return _win_is_admin()\n    return hasattr(os, 'geteuid') and os.geteuid() == 0",
  "    return hasattr(os, 'geteuid') and os.geteuid() == 0"),
 ('账户检查不走 Windows 分支',
  '    if _is_windows():\n        return check_local_user_windows(user)\n    return check_local_user_linux(user)',
  '    return check_local_user_linux(user)'),
 ('改密不走 Windows 分支',
  "    if _is_windows():\n        return change_password_windows(user, password)\n    return change_password_linux(user, password)",
  "    return change_password_linux(user, password)"),
 ('校验不走 Windows 分支',
  "    if _is_windows():\n        return verify_password_windows(user, password)\n    return verify_password(password, _shadow_entry(user), old_hash)",
  "    return verify_password(password, _shadow_entry(user), old_hash)"),
 ('Windows 上也去读 shadow', "    if _is_windows():\n        return None\n    return _shadow_entry(user)",
  "    return _shadow_entry(user)"),
 ('Windows 上也要求读得到 shadow',
  "    if windows:\n        checks.append((u'密码哈希', None, u'Windows 读不到密码哈希，改密后用登录验证'))",
  '    if False:\n        pass'),
 ('Windows 设密码失败也继续',
  "    if rc != 0:\n        return False, u'NetUserSetInfo 返回 %s：%s'", "    if False:\n        return False, u'NetUserSetInfo 返回 %s：%s'"),
 ('Windows 登录判定密码错也当成功', '    if code == WIN_LOGON_BAD_PASSWORD:', '    if False:'),
 ('Windows 账户状态错误不当成已设置', '    if code in WIN_LOGON_STATE_ERRORS:', '    if False:'),
 ('Windows 本地账户不存在也放行', '    if rc == 2221:', '    if False:'),
 ('Windows 账户查询失败也放行',
  "    if rc != 0:\n        raise ValueError(u'查询本地账户「%s」失败：NetUserGetInfo 返回",
  "    if False:\n        raise ValueError(u'查询本地账户「%s」失败：NetUserGetInfo 返回"),
 ('Windows 禁用状态不提示', 'if flags is not None and flags & WIN_UF_ACCOUNTDISABLE:', 'if False:'),
 ('Windows 账户名非法字符也放行', "    if WIN_USER_BAD_CHARS.search(user):\n", "    if False:\n"),
 ('Windows 账户名长度不限制', '    if not user or len(user) > 20:', '    if not user:'),
 ('Windows 以 $ 结尾的账户不拦', "    if user.endswith('$'):\n", "    if False:\n"),
 # ---- 1.0.3：前置检查未通过时的可观测性 ----
 ('失败时不把报告写进日志（退出码 1 却看不到原因）',
  r"        LOGGER.error(u'执行失败：%s\n%s', summary, report)", "        pass"),
 ('成功时也打失败日志（制造误报）',
  "    if result == u'failed':\n        # 失败时", "    if True:\n        # 失败时"),
 ('摘要第一行不带原因',
  "结果=未执行（前置检查未通过：%s）' % (ip, user, key_name, headline)",
  "结果=未执行（前置检查未通过）' % (ip, user, key_name)"),
 ('报告标题不带原因',
  "_report(u'主机密码修改【未执行】——前置检查未通过：%s' % headline, info, out)",
  "_report(u'主机密码修改【未执行】——前置检查未通过：', info, out)"),
 ('多项未通过时只报第一项',
  "        headline = u'；'.join(u'%s：%s' % (name, _short_reason(reason)) for name, reason, _ in problems)",
  "        headline = u'%s：%s' % (problems[0][0], _short_reason(problems[0][1]))"),
 ('未通过的检查不写建议',
  "                out.append(u'  建议：%s' % advice)", "                pass"),
 ('检查明细略过没检查的项',
  "            else:\n                out.append(u'- %s：%s' % (name, note))",
  '            else:\n                pass'),
 ('执行身份或账户未通过时仍去读密码哈希',
  "    elif problems:\n        checks.append((u'密码哈希', None, u'未检查（执行身份或账户检查未通过）'))",
  "    elif False:\n        pass"),
 ('证书找不到后仍去查密钥服务',
  "    if cert is None:\n        checks.append((u'密钥服务', None, u'未检查（客户端证书未找到）'))",
  "    if False:\n        pass"),
 ('证书找不到时不列出找过的目录',
  "% (u'、'.join(folders) if folders else u'（无）'))", "% u'')"),
 ('运行环境不写密钥服务地址与证书目录',
  "            u'密钥服务地址 %s；证书目录参数：%s' % (secret_base, params['cert_dir'] or u'（未指定，按默认位置自动探测）')",
  "            u'']"),
 ('账户检查通过时不带回解析依据与认证源',
  "    notes = [u'是本机本地账户（系统解析结果与 %s 一致，uid=%s；认证源 %s）' % (ETC_PASSWD, local[0], source_text)]",
  '    notes = []'),
 ('每项检查不打日志',
  "        LOGGER.info(u'[检查] %s：%s（%s）', name, u'通过' if ok else u'未通过', detail)", "        pass"),
 ('找不到证书的建议不出现',
  "    if u'找不到密钥服务的客户端证书' in detail:", "    if False:"),
 ('检查明细把未通过标成通过',
  "                out.append(u'✗ %s：未通过（原因与建议见上方）' % name)",
  "                out.append(u'✓ %s：%s' % (name, note))"),
 ('摘要里用未缩短的原因（第一行又长又难读）',
  "        headline = u'；'.join(u'%s：%s' % (name, _short_reason(reason)) for name, reason, _ in problems)",
  "        headline = u'；'.join(u'%s：%s' % (name, reason) for name, reason, _ in problems)"),
 ('认证源以 sss 开头时不在报告里注明',
  "    if sources and sources[0] not in LOCAL_FIRST_SOURCES:\n        notes.append(",
  "    if False:\n        notes.append("),
 ('读不了 /etc/passwd 也放行',
  "    except RuntimeError as error:\n        raise ValueError(u'%s，无法确认账户是否在本机，不处理' % _text(error))",
  "    except RuntimeError as error:\n        local = None"),
 ('系统查询账户出错时不拦',
  "    except Exception as error:\n        raise ValueError(u'系统查询用户「%s」出错",
  "    except Exception as error:\n        pass"),
 ('比对时只看 uid 与 gid，不看家目录与 shell',
  "    resolved_fields = (resolved[2], resolved[3], resolved[5], resolved[6])",
  "    resolved_fields = (resolved[2], resolved[3], resolved[5], resolved[5])"),
 ('摘要的短原因不截掉「——」之后的解释',
  "    text = _text(reason).strip().split(u'——', 1)[0].strip()",
  "    text = _text(reason).strip()"),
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
        reason = '' if proc.returncode != 0 else '（没有任何测试失败）'
        print('✗ 存活   [%02d] %s %s' % (i, name, reason)); survived.append(name)
        if proc.returncode != 0 and not bad:
            print(text[-600:])
shutil.rmtree(out_dir, ignore_errors=True)
print('\n变异体 %d 个，存活或失效 %d 个' % (len(MUTS), len(survived)))
sys.exit(1 if survived else 0)
