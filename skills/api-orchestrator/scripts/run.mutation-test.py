#!/usr/bin/env python3
"""
run.test.py 的变异自测 —— 把 run.sh 故意改坏几处，确认 run.test.py 每次都能抓到。
跑: python3 scripts/run.mutation-test.py
退出码: 0=每个变异都被抓到；1=有变异没被抓到（说明测试有漏洞）
"""
import os
import re
import subprocess
import sys
import tempfile
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
RUN_SH = os.path.join(HERE, "run.sh")
TEST = os.path.join(HERE, "run.test.py")
REPO_ROOT = os.path.normpath(os.path.join(HERE, *([".."] * 3)))

# (说明, 原文片段, 改坏后的片段)。原文片段必须在 run.sh 里恰好出现一次。
MUTATIONS = [
    ("凭证目录不分环境/用户：一律退回旧布局",
     '_AUTH="$_APIORCH_ROOT/auth.d/$_ENV/$_USER"\n    elif',
     '_AUTH="${API_CLI_AUTH_D:-$_APIORCH_ROOT/auth.d}"\n    elif'),
    ("点名了用户也退回 default 用户的凭证目录",
     'else\n        _AUTH="$_APIORCH_ROOT/auth.d/$_ENV/$_USER"  ',
     'else\n        _AUTH="$_APIORCH_ROOT/auth.d/$_ENV/default"  '),
    ("不加载用户覆盖文件",
     'if [ -f "$_USER_FILE" ]; then . "$_USER_FILE"; fi\nset +a\n\n# --- Go skill ---',
     'if [ -f "$_USER_FILE" ]; then :; fi\nset +a\n\n# --- Go skill ---'),
    ("环境文件不存在也往下执行",
     '    exit 1\nfi\nexport API_CLI_ENV=',
     '    true\nfi\nexport API_CLI_ENV='),
    ("环境文件里的值不覆盖 shell 里已有的同名变量",
     'set -a\n. "$_ENV_FILE"\nif [ -f "$_USER_FILE" ]; then . "$_USER_FILE"; fi\nset +a\n\n# --- Go skill ---',
     'EASYOPS_ORG_SAVED="${EASYOPS_ORG:-}"\nset -a\n. "$_ENV_FILE"\nif [ -f "$_USER_FILE" ]; then . "$_USER_FILE"; fi\nset +a\n'
     '[ -n "$EASYOPS_ORG_SAVED" ] && EASYOPS_ORG="$EASYOPS_ORG_SAVED"\n\n# --- Go skill ---'),
    ("API_CLI_ENV 不优先于默认环境指针",
     'if [ -n "${API_CLI_ENV:-}" ]; then\n        _ENV="$API_CLI_ENV"; _ENV_SRC="API_CLI_ENV"',
     'if [ -n "${API_CLI_ENV:-}" ] && [ ! -e "$_cur" ]; then\n        _ENV="$API_CLI_ENV"; _ENV_SRC="API_CLI_ENV"'),
    ("--use 不校验环境是否存在",
     'if [ ! -f "$_APIORCH_ROOT/env.d/$_ec_want.env" ]; then',
     'if [ -f "$_APIORCH_ROOT/env.d/$_ec_want.env.nonexistent" ]; then'),
    ("--spec 把 description 文字里的占位符也当成环境变量",
     """sed -e 's/^[[:space:]]*#.*$//' -e 's/[[:space:]]#.*$//' -e 's/description.*$//' "$_ec_spec" \\""",
     """sed -e 's/^[[:space:]]*#.*$//' -e 's/[[:space:]]#.*$//' "$_ec_spec" \\"""),
    ("--spec 把行内注释里的占位符也当成环境变量",
     """sed -e 's/^[[:space:]]*#.*$//' -e 's/[[:space:]]#.*$//' -e 's/description.*$//' "$_ec_spec" \\""",
     """sed -e 's/^[[:space:]]*#.*$//' -e 's/description.*$//' "$_ec_spec" \\"""),
    ("--spec 把整行注释里的占位符也当成环境变量",
     """sed -e 's/^[[:space:]]*#.*$//' -e 's/[[:space:]]#.*$//' -e 's/description.*$//' "$_ec_spec" \\""",
     """sed -e 's/[[:space:]]#.*$//' -e 's/description.*$//' "$_ec_spec" \\"""),
]


def main():
    src = open(RUN_SH, encoding="utf-8").read()
    base = os.path.join(REPO_ROOT, ".local")
    os.makedirs(base, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="run-mutation-", dir=base)
    missed = []
    try:
        for i, (desc, old, new) in enumerate(MUTATIONS):
            n = src.count(old)
            if n != 1:
                print("  跳过  %s（原文片段出现 %d 次，应恰好 1 次——run.sh 改过，变异清单要跟着更新）" % (desc, n))
                missed.append(desc)
                continue
            mutated = os.path.join(tmp, "run.%d.sh" % i)
            with open(mutated, "w", encoding="utf-8") as f:
                f.write(src.replace(old, new))
            env = dict(os.environ, RUN_SH_UNDER_TEST=mutated)
            p = subprocess.run([sys.executable, TEST], env=env, capture_output=True, text=True, timeout=120)
            failed = re.findall(r"^  FAIL  (.+?)  ", p.stdout, flags=re.M)
            if p.returncode == 1 and failed:
                print("  抓到  %s  ← %d 项失败，如：%s" % (desc, len(failed), failed[0]))
            else:
                print("  漏掉  %s  ← 测试没有报失败（exit=%d）" % (desc, p.returncode))
                missed.append(desc)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if missed:
        print("有 %d 个变异没被抓到" % len(missed))
        return 1
    print("全部变异都被抓到")
    return 0


if __name__ == "__main__":
    sys.exit(main())
