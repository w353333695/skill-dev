#!/usr/bin/env python3
"""
run.sh 自测 —— 造一个临时 skill 目录（run.sh + manifest.sh + 假的 api-cli）和临时部署根，
验证「选环境 / 选用户」的每条规则：解析优先级、凭证目录不串环境、旧单环境布局兼容、env 子命令。
不连任何真实系统：假的 api-cli 只把 run.sh 解析出的环境 / 用户 / 路径 / 变量原样打印出来。
跑: python3 scripts/run.test.py
退出码: 0=全部通过；1=有失败（逐条列出）
临时目录建在仓库根的 .local/ 下（项目规则：不往工作目录外写文件），跑完删除。
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
# 被测的 run.sh；可用环境变量 RUN_SH_UNDER_TEST 指向一份改坏的副本，验证本测试真能抓到回归
RUN_SH = os.environ.get("RUN_SH_UNDER_TEST") or os.path.join(HERE, "run.sh")
MANIFEST = os.path.join(HERE, "..", "manifest.sh")
# scripts(0) → api-orchestrator(1) → skills(2) → 仓库根(3)
REPO_ROOT = os.path.normpath(os.path.join(HERE, *([".."] * 3)))

FAKE_API_CLI = r"""#!/usr/bin/env bash
# 假的 api-cli：把 run.sh 解析出的环境 / 用户 / 路径和几个业务变量原样打印出来，供测试断言。
echo "ARGS=$*"
for v in API_CLI_ENV API_CLI_USER API_CLI_ENV_FILE API_CLI_AUTH_D API_CLI_PLATFORMS_DIR API_CLI_DEPLOYMENT_ROOT \
         EASYOPS_ORG EASYOPS_USER EASYOPS_URL NOTES_MARK; do
  echo "$v=${!v:-}"
done
"""

SPEC = """
spec: api-cli/v1
service:
  name: demo-sys
  default_endpoint: backend
  endpoints:
    backend:
      base_url: ${EASYOPS_URL}
      auth: none
      headers:
        org: ${EASYOPS_ORG}
        user: ${EASYOPS_USER}
        x-extra: ${EASYOPS_MISSING}      # 故意引用一个环境文件里没有的变量
resources:
  widget:
    path: ""
    operations:
      list:
        method: GET
        path: /widgets
        description: "列表；正文模板支持 ${TEMPLATE_VAR}（说明文字里的占位符，不是环境变量）"
        params:
          q: { type: string, description: "过滤；可写 ${TEMPLATE_VAR_IN_DESC}" }
          limit: { type: integer }   # 行内注释里的 ${VAR_IN_COMMENT_INLINE} 不算
# 顶格的整行注释里提到的 ${VAR_IN_COMMENT_TOP} 也不算（真实清单的文件头注释就是这种）
"""

fails = []


def check(name, cond, detail=""):
    """记一条断言结果；不通过就收集起来，最后统一报告。"""
    if cond:
        print("  ok    %s" % name)
    else:
        print("  FAIL  %s  %s" % (name, detail))
        fails.append(name)


def write(path, content, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    if mode is not None:
        os.chmod(path, mode)


def run(args, env=None, cwd=None):
    """调临时 skill 里的 run.sh。环境变量从干净的状态出发（不继承外面的 API_CLI_* / EASYOPS_*）。"""
    clean = {k: v for k, v in os.environ.items()
             if not k.startswith("API_CLI_") and not k.startswith("EASYOPS_")}
    clean.update(env or {})
    p = subprocess.run(["bash", RUN_SH] + args, env=clean, cwd=cwd,
                       capture_output=True, text=True, timeout=30)
    return p.returncode, p.stdout, p.stderr


def cli(args, env=None, cwd=None):
    """跑一次假 api-cli，返回 (退出码, 输出字典)。输出里每行是 KEY=value。"""
    rc, out, err = run(["--spec", "s.yaml"] + args, env=env, cwd=cwd)
    got = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            got[k] = v
    return rc, got, err


def exports(env=None, cwd=None):
    """`run.sh env --exports` 的结果字典。"""
    rc, out, err = run(["env", "--exports"], env=env, cwd=cwd)
    got = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            got[k] = v
    return rc, got, err


def main():
    global RUN_SH  # 临时 skill 目录里的 run.sh 才是被测对象；跑完还原
    base = os.path.join(REPO_ROOT, ".local")
    os.makedirs(base, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="run-test-", dir=base)
    try:
        # ---------- 临时 skill：run.sh + manifest.sh + 假 api-cli ----------
        skill = os.path.join(tmp, "skill")
        os.makedirs(os.path.join(skill, "scripts"))
        shutil.copy(RUN_SH, os.path.join(skill, "scripts", "run.sh"))
        shutil.copy(MANIFEST, os.path.join(skill, "manifest.sh"))
        write(os.path.join(skill, "bin", "api-cli"), FAKE_API_CLI, 0o755)
        RUN_SH = os.path.join(skill, "scripts", "run.sh")

        # ---------- 临时部署根（按 $PWD/.api-orchestrator 解析，顺带测默认部署根） ----------
        work = os.path.join(tmp, "work")
        root = os.path.join(work, ".api-orchestrator")
        os.makedirs(work)
        write(os.path.join(work, "s.yaml"), SPEC)
        d = lambda *p: os.path.join(root, *p)  # noqa: E731

        # demo：旧单环境布局（env.d/demo.env + 凭证平铺在 auth.d/ 顶层）
        write(d("env.d", "demo.env"), """
            # demo 环境
            export EASYOPS_ORG=1
            export EASYOPS_USER=easyops
            export EASYOPS_URL=http://demo
            APIORCH_ENV_NOTES="demo 环境"
        """)
        write(d("auth.d", "easyops-cookie.yaml"), "provider: cookie\n")
        # a：新布局，两个用户（default、alice），alice 带一份非密覆盖
        write(d("env.d", "a.env"), """
            export EASYOPS_ORG=2
            export EASYOPS_USER=root
            export EASYOPS_URL=http://a
        """)
        write(d("auth.d", "a", "default", "easyops-openapi.yaml"), "provider: easyops-openapi\n")
        write(d("auth.d", "a", "alice", "easyops-cookie.yaml"), "provider: cookie\n")
        write(d("env.d", "a.users", "alice.env"), """
            export EASYOPS_USER=alice
            export NOTES_MARK=from-user-overlay
        """)
        # b：只有环境文件，没放凭证（未就绪）
        write(d("env.d", "b.env"), """
            export EASYOPS_ORG=3
            export EASYOPS_URL=http://b
            APIORCH_ENV_NOTES="b 的说明第一行
            b 的说明第二行"
        """)
        # platforms 下放一个「系统」目录，核对平台资料那一行
        write(d("platforms", "demo-sys", ".keep"), "")

        print("== 1. 默认环境 = 旧单环境布局（行为必须与改造前一致）")
        rc, g, err = cli(["widget", "list"], cwd=work)
        check("退出码 0", rc == 0, err)
        check("环境名 demo", g.get("API_CLI_ENV") == "demo", g)
        check("用户 default", g.get("API_CLI_USER") == "default", g)
        check("环境文件 = env.d/demo.env", g.get("API_CLI_ENV_FILE") == d("env.d", "demo.env"), g)
        check("凭证目录 = auth.d 顶层", g.get("API_CLI_AUTH_D") == d("auth.d"), g)
        check("平台资料目录", g.get("API_CLI_PLATFORMS_DIR") == d("platforms"), g)
        check("部署根", g.get("API_CLI_DEPLOYMENT_ROOT") == root, g)
        check("环境文件里的变量已加载", g.get("EASYOPS_ORG") == "1" and g.get("EASYOPS_URL") == "http://demo", g)
        rc2, g2, _ = cli(["widget", "list"], env={"EASYOPS_ORG": "99"}, cwd=work)
        check("环境文件覆盖 shell 里已有的同名变量", rc2 == 0 and g2.get("EASYOPS_ORG") == "1", g2)
        other = os.path.join(tmp, "elsewhere-auth")
        rc3, g3, _ = cli(["widget", "list"], env={"API_CLI_AUTH_D": other}, cwd=work)
        check("旧布局下外部 API_CLI_AUTH_D 仍然优先", rc3 == 0 and g3.get("API_CLI_AUTH_D") == other, g3)

        print("== 2. API_CLI_ENV 选环境：配置和凭证都跟着换，不串环境")
        rc, g, err = cli(["widget", "list"], env={"API_CLI_ENV": "a"}, cwd=work)
        check("退出码 0", rc == 0, err)
        check("环境名 a", g.get("API_CLI_ENV") == "a", g)
        check("环境文件 = env.d/a.env", g.get("API_CLI_ENV_FILE") == d("env.d", "a.env"), g)
        check("凭证目录 = auth.d/a/default", g.get("API_CLI_AUTH_D") == d("auth.d", "a", "default"), g)
        check("变量取自 a，不是 demo", g.get("EASYOPS_ORG") == "2" and g.get("EASYOPS_URL") == "http://a", g)
        rc, g, _ = cli(["widget", "list"], env={"API_CLI_ENV": "a", "API_CLI_AUTH_D": d("auth.d")}, cwd=work)
        check("选了非 demo 环境 → 不沿用外部 API_CLI_AUTH_D（防拿别的环境凭证）",
              g.get("API_CLI_AUTH_D") == d("auth.d", "a", "default"), g)
        rc, g, _ = cli(["widget", "list"], env={"API_CLI_DEPLOYMENT": "a"}, cwd=work)
        check("旧变量 API_CLI_DEPLOYMENT 仍然等价于选环境", g.get("API_CLI_ENV") == "a", g)

        print("== 3. API_CLI_USER 选用户：换凭证目录 + 加载该用户的覆盖文件")
        rc, g, err = cli(["widget", "list"], env={"API_CLI_ENV": "a", "API_CLI_USER": "alice"}, cwd=work)
        check("退出码 0", rc == 0, err)
        check("用户 alice", g.get("API_CLI_USER") == "alice", g)
        check("凭证目录 = auth.d/a/alice", g.get("API_CLI_AUTH_D") == d("auth.d", "a", "alice"), g)
        check("用户覆盖文件在环境文件之后加载（EASYOPS_USER 被换成 alice）",
              g.get("EASYOPS_USER") == "alice" and g.get("EASYOPS_ORG") == "2", g)
        check("用户覆盖文件里新增的变量也生效", g.get("NOTES_MARK") == "from-user-overlay", g)
        rc, g, _ = cli(["widget", "list"], env={"API_CLI_ENV": "a", "API_CLI_USER": "ghost"}, cwd=work)
        check("点名的用户没建凭证目录 → 指向它自己，不回退到 default 用户",
              g.get("API_CLI_AUTH_D") == d("auth.d", "a", "ghost") and g.get("EASYOPS_USER") == "root", g)
        rc, g, _ = cli(["widget", "list"], env={"API_CLI_USER": "alice"}, cwd=work)
        check("demo 环境点名用户 → 不回退到顶层的旧凭证",
              g.get("API_CLI_AUTH_D") == d("auth.d", "demo", "alice"), g)
        rc, g, _ = cli(["widget", "list"], env={"API_CLI_ENV": "a", "API_CLI_USER": "default"}, cwd=work)
        check("点名 default 用户 = 不点名", g.get("API_CLI_AUTH_D") == d("auth.d", "a", "default"), g)

        print("== 4. 环境不存在：立刻停，并列出可用环境")
        rc, g, err = cli(["widget", "list"], env={"API_CLI_ENV": "zzz"}, cwd=work)
        check("退出码 1", rc == 1, err)
        check("报错里有环境名和缺失的文件路径", "zzz" in err and d("env.d", "zzz.env") in err, err)
        check("报错里列出可用环境", "a" in err and "b" in err and "demo" in err, err)
        check("是 run.sh 自己提示后停下的，不是 source 失败时被 set -e 兜住",
              "新增环境:" in err and "No such file" not in err, err)
        rc, g, err = cli(["widget", "list"], env={"API_CLI_DEPLOYMENT": "zzz"}, cwd=work)
        check("旧变量点名不存在的环境同样停", rc == 1 and "zzz" in err, err)
        check("没有带上别的环境的变量去调接口（失败发生在加载之前）", g.get("EASYOPS_URL") is None, g)
        no_root = os.path.join(tmp, "no-root")            # 一个没有部署根的目录
        os.makedirs(no_root)
        rc, g, err = cli(["widget", "list"], cwd=no_root)
        check("部署根都没建：执行类调用 exit 1，并给出初始化命令",
              rc == 1 and "mkdir -p" in err and "No such file" not in err, err)
        rc, out, err = run(["env"], cwd=no_root)
        check("部署根都没建：env 报未就绪（exit 1）并给出初始化命令",
              rc == 1 and "mkdir -p" in out and "未就绪" in out, (rc, out, err))

        print("== 5. 显式指定：API_CLI_ENV_FILE 指环境文件、API_CLI_DEPLOYMENT_ROOT 指部署根（老用法保持不变）")
        rc, g, err = cli(["widget", "list"], env={"API_CLI_DEPLOYMENT_ROOT": root}, cwd=tmp)
        check("API_CLI_DEPLOYMENT_ROOT 指向部署根后，在别的目录调用结果相同",
              rc == 0 and g.get("API_CLI_ENV_FILE") == d("env.d", "demo.env")
              and g.get("API_CLI_AUTH_D") == d("auth.d") and g.get("EASYOPS_ORG") == "1", (g, err))
        alt = os.path.join(tmp, "alt.env")
        write(alt, "export EASYOPS_ORG=7\nexport EASYOPS_URL=http://alt\n")
        rc, g, err = cli(["widget", "list"], env={"API_CLI_ENV": "a", "API_CLI_ENV_FILE": alt}, cwd=work)
        check("用指定的文件", rc == 0 and g.get("API_CLI_ENV_FILE") == alt and g.get("EASYOPS_ORG") == "7", (g, err))
        check("环境名 / 凭证目录仍按 API_CLI_ENV 定", g.get("API_CLI_AUTH_D") == d("auth.d", "a", "default"), g)
        rc, g, err = cli(["widget", "list"], env={"API_CLI_ENV_FILE": os.path.join(tmp, "nope.env")}, cwd=work)
        check("指定的文件不存在 → exit 1 并点名 API_CLI_ENV_FILE", rc == 1 and "API_CLI_ENV_FILE" in err, err)

        print("== 6. env --use：设默认环境")
        rc, out, err = run(["env", "--use", "nope"], cwd=work)
        check("不存在的环境 → exit 1，不写指针", rc == 1 and not os.path.exists(d("env.d", "current")), (rc, err))
        rc, out, err = run(["env", "--use", "bad name"], cwd=work)
        check("非法环境名 → exit 2", rc == 2, (rc, err))
        rc, out, err = run(["env", "--use", "a"], cwd=work)
        check("设为默认 → exit 0", rc == 0, (rc, err))
        check("指针文件内容就是环境名", open(d("env.d", "current")).read().strip() == "a")
        rc, g, _ = cli(["widget", "list"], cwd=work)
        check("不点名环境时走默认环境 a", g.get("API_CLI_ENV") == "a" and g.get("EASYOPS_ORG") == "2", g)
        check("凭证目录跟着默认环境走", g.get("API_CLI_AUTH_D") == d("auth.d", "a", "default"), g)
        rc, g, _ = cli(["widget", "list"], env={"API_CLI_ENV": "demo"}, cwd=work)
        check("API_CLI_ENV 仍然优先于默认环境", g.get("API_CLI_ENV") == "demo" and g.get("EASYOPS_ORG") == "1", g)
        rc, out, err = run(["env", "--list"], cwd=work)
        check("--list 每行一个环境名", rc == 0 and sorted(out.split()) == ["a", "b", "demo"], out)
        os.remove(d("env.d", "current"))
        os.symlink(d("env.d", "b.env"), d("env.d", "current"))
        rc, g, _ = cli(["widget", "list"], cwd=work)
        check("指针做成符号链接（current → b.env）也认", g.get("API_CLI_ENV") == "b" and g.get("EASYOPS_ORG") == "3", g)
        os.remove(d("env.d", "current"))
        write(d("env.d", "current"), "not an env name!\n")
        rc, g, err = cli(["widget", "list"], cwd=work)
        check("指针内容不是环境名 → exit 2 并提示重写", rc == 2 and "env --use" in err, (rc, err))
        os.remove(d("env.d", "current"))

        print("== 7. env：报告、就绪判定、--exports、--spec")
        rc, out, err = run(["env", "-h"], cwd=work)
        check("env -h → exit 0，列出各用法", rc == 0 and "--use" in out and "--exports" in out, (rc, err))
        rc, out, err = run(["env", "--bogus"], cwd=work)
        check("不认识的参数 → exit 2", rc == 2, (rc, err))
        rc, out, err = run(["env"], cwd=work)
        check("默认环境就绪 → exit 0", rc == 0, (rc, err))
        check("报告含环境名、环境文件、凭证目录", "demo" in out and d("env.d", "demo.env") in out and d("auth.d") in out, out)
        check("报告列出凭证文件名", "easyops-cookie.yaml" in out, out)
        check("报告列出平台资料下的系统", "demo-sys" in out, out)
        check("报告列出环境说明", "demo 环境" in out, out)
        check("报告列出全部可用环境并标出默认", re.search(r"可用环境:.*demo（默认）", out) is not None and " a " in out + " ", out)
        rc, out, err = run(["env"], env={"API_CLI_ENV": "b"}, cwd=work)
        check("有环境文件但没放凭证 → 仍算就绪 exit 0，并标出没有凭证、哪类接入面不可用",
              rc == 0 and "⚠ 没有 *.yaml" in out and "auth: none" in out and "就绪  ✓" in out, (rc, out))
        check("多行说明按行显示", "b 的说明第一行" in out and "b 的说明第二行" in out, out)
        rc, g, _ = exports(env={"API_CLI_ENV": "a", "API_CLI_USER": "alice"}, cwd=work)
        check("--exports 输出七个键", rc == 0 and set(g) == {
            "API_CLI_ENV", "API_CLI_USER", "API_CLI_ENV_FILE", "API_CLI_AUTH_D",
            "API_CLI_USER_ENV_FILE", "API_CLI_PLATFORMS_DIR", "API_CLI_DEPLOYMENT_ROOT"}, g)
        check("--exports 的值与执行时一致",
              g.get("API_CLI_ENV") == "a" and g.get("API_CLI_USER") == "alice"
              and g.get("API_CLI_ENV_FILE") == d("env.d", "a.env")
              and g.get("API_CLI_AUTH_D") == d("auth.d", "a", "alice"), g)
        check("--exports：用户有覆盖文件时给出它的路径", g.get("API_CLI_USER_ENV_FILE") == d("env.d", "a.users", "alice.env"), g)
        rc, g, _ = exports(env={"API_CLI_ENV": "a"}, cwd=work)
        check("--exports：用户没有覆盖文件时该项为空", g.get("API_CLI_USER") == "default" and g.get("API_CLI_USER_ENV_FILE") == "", g)
        rc, out, err = run(["env", "--spec", "s.yaml"], env={"API_CLI_ENV": "a", "API_CLI_USER": "alice"}, cwd=work)
        check("--spec 列出清单引用但没配置的变量", rc == 0 and "EASYOPS_MISSING" in out, out)
        check("--spec 不把已配置的变量算进去", "EASYOPS_URL" not in out.split("清单引用")[1].splitlines()[0], out)
        check("--spec 不把 description 文字和注释里的占位符当成环境变量",
              rc == 0 and "TEMPLATE_VAR" not in out and "VAR_IN_COMMENT" not in out, out)
        rc, out, err = run(["env", "--spec", "nope.yaml"], cwd=work)
        check("--spec 文件不存在 → 报告里指出来", "清单不存在" in out, out)

        print("== 8. 真实的 run.sh")
        p = subprocess.run(["bash", "-n", RUN_SH], capture_output=True, text=True)
        check("bash -n 语法检查", p.returncode == 0, p.stderr)
        rc, out, err = run(["env", "-h"])
        check("真实 run.sh 的 env -h", rc == 0 and "--use" in out, (rc, err))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        RUN_SH = os.path.join(HERE, "run.sh")

    print()
    if fails:
        print("失败 %d 项：" % len(fails))
        for name in fails:
            print("  - " + name)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
