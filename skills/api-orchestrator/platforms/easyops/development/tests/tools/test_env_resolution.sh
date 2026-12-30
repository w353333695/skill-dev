#!/usr/bin/env bash
# test_env_resolution.sh —— 回归：不走 scripts/run.sh 的几个开发 / 测试脚本，取环境配置时必须与 run.sh 同一套解析。
#
# 背景：api-orchestrator 支持多环境 / 多用户（API_CLI_ENV / API_CLI_USER / env.d/current，凭证目录随环境 + 用户走），
#       解析规则只实现在 scripts/run.sh。直接调后端、直接读 cookie 的脚本不经过 run.sh，
#       靠 `scripts/run.sh env --exports` 拿同一份解析结果；这里防止它们被改回「自己拼 env.d/demo.env、auth.d/ 顶层」。
#
# 被测对象（取配置的那一小段，不跑它们的主体）:
#   scripts/tools/build_host_password_change_tool_package.py   env_value()
#   scripts/tools/build_batch_close_alerts_tool.py             env_value()
#   scripts/tools/build_event_notify_tool.py                   env_value()
#   scripts/tools/eo_brick_props.py                            default_cookie()
#   scripts/tools/eo_page_probe.js                             defaultCookieFile()
#   tests/tools/e2e_host_password_change.sh                    「_ENV_EXPORTS=」到加载环境变量那几行
#
# 用法:
#   bash tests/tools/test_env_resolution.sh [-h|--help]
#   临时部署根建在仓库根的 .local/ 下（项目规则：不往工作目录外写文件），跑完删除；
#   用的是假凭证和不可达的地址，不连任何真实系统、不起浏览器。
# 退出码: 0=全部通过；1=有失败项（逐条列出）；2=被测脚本里抽不到要测的那段（脚本结构变了，本测试要跟着改）
#
# 从 development/ 目录跑:
#   PYTHONDONTWRITEBYTECODE=1 bash tests/tools/test_env_resolution.sh
set -uo pipefail

case "${1:-}" in
  -h|--help) sed -n '2,/^set -uo pipefail/p' "$0" | sed '$d'; exit 0 ;;
  "") ;;
  *) echo "不认识的参数: $1（用 -h 看用法）" >&2; exit 2 ;;
esac

# tests/tools(本文件) → tests → development → easyops → platforms → api-orchestrator(skill 根) → skills → 仓库根
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
up() { local p="$HERE"; for _ in $(seq "$1"); do p="$(dirname "$p")"; done; echo "$p"; }
DEVELOPMENT="$(up 2)"; SKILL_ROOT="$(up 5)"; REPO_ROOT="$(up 7)"
TOOLS="$DEVELOPMENT/scripts/tools"
E2E="$HERE/e2e_host_password_change.sh"
RUN_SH="$SKILL_ROOT/scripts/run.sh"

T="$(mktemp -d "$REPO_ROOT/.local/env-resolution-test.XXXXXX" 2>/dev/null)" || {
  echo "建不了临时目录 $REPO_ROOT/.local/（先 mkdir -p 它）" >&2; exit 2; }
trap 'rm -rf "$T"' EXIT
ROOT="$T/.api-orchestrator"

# ---------- 临时部署根：demo 用旧单环境布局，a 用新布局且有第二个用户 ----------
mkdir -p "$ROOT/env.d/demo.users" "$ROOT/env.d/a.users" "$ROOT/auth.d/a/default" "$ROOT/auth.d/a/alice"
printf 'export EASYOPS_ORG=1\nexport EASYOPS_USER=root\nexport EASYOPS_AUTOOPS_BACKEND_URL=http://demo:8181\n' > "$ROOT/env.d/demo.env"
printf 'export EASYOPS_ORG=2\nexport EASYOPS_USER=admin\nexport EASYOPS_AUTOOPS_BACKEND_URL=http://a:8181\n' > "$ROOT/env.d/a.env"
printf 'export EASYOPS_USER=alice\n' > "$ROOT/env.d/a.users/alice.env"
printf 'cookie: PHPSID=demo\n' > "$ROOT/auth.d/easyops-cookie.yaml"            # 旧单环境布局：凭证在顶层
printf 'cookie: PHPSID=a-alice\n' > "$ROOT/auth.d/a/alice/easyops-cookie.yaml"
printf 'provider: easyops-openapi\n' > "$ROOT/auth.d/a/default/easyops-openapi.yaml"

# 不继承调用方可能设着的这几个变量，免得串进被测脚本
unset API_CLI_ENV API_CLI_USER API_CLI_AUTH_D API_CLI_ENV_FILE API_CLI_DEPLOYMENT API_CLI_PLATFORMS_DIR || true
export API_CLI_DEPLOYMENT_ROOT="$ROOT"

fails=0
check() {  # $1=说明 $2=实际 $3=期望
  if [ "$2" = "$3" ]; then echo "  ok    $1"
  else echo "  FAIL  $1  实际=[$2] 期望=[$3]"; fails=$((fails + 1)); fi
}

# ---------- 三个构建工具：env_value() ----------
py_value() {  # $1=工具文件名 $2=键 → env_value 的结果（它 sys.exit 时拿到的是退出信息）
  python3 -B -c '
import importlib.util, sys
spec = importlib.util.spec_from_file_location("tool_under_test", sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
print(m.env_value(sys.argv[2]))
' "$TOOLS/$1" "$2" 2>&1
}
py_values() {  # $1=工具文件名 → "org/user/地址"
  echo "$(py_value "$1" EASYOPS_ORG)/$(py_value "$1" EASYOPS_USER)/$(py_value "$1" EASYOPS_AUTOOPS_BACKEND_URL)"
}
for tool in build_host_password_change_tool_package.py build_batch_close_alerts_tool.py build_event_notify_tool.py; do
  echo "== $tool"
  check "默认环境（旧布局）"                  "$(py_values "$tool")"                                     "1/root/http://demo:8181"
  check "API_CLI_ENV=a"                       "$(API_CLI_ENV=a py_values "$tool")"                       "2/admin/http://a:8181"
  check "API_CLI_ENV=a API_CLI_USER=alice（用户覆盖只换 user）" "$(API_CLI_ENV=a API_CLI_USER=alice py_values "$tool")" "2/alice/http://a:8181"
done

# ---------- eo_brick_props.py：default_cookie() ----------
brick() {  # 默认凭证文件（相对部署根）及其中的 cookie 行
  python3 -B -c '
import importlib.util, sys
spec = importlib.util.spec_from_file_location("tool_under_test", sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
p = m.default_cookie()
print(p[len(sys.argv[2]):] + " => " + str(m.cookie_header(p)))
' "$TOOLS/eo_brick_props.py" "$ROOT" 2>&1
}
echo "== eo_brick_props.py"
check "默认环境（旧布局）：顶层凭证"          "$(brick)"                                                 "/auth.d/easyops-cookie.yaml => PHPSID=demo"
check "API_CLI_ENV=a：a 的 default 用户没有 cookie" "$(API_CLI_ENV=a brick)"                           "/auth.d/a/default/easyops-cookie.yaml => None"
check "API_CLI_ENV=a API_CLI_USER=alice"      "$(API_CLI_ENV=a API_CLI_USER=alice brick)"               "/auth.d/a/alice/easyops-cookie.yaml => PHPSID=a-alice"
check "API_CLI_AUTH_D 设了就直接用"           "$(API_CLI_AUTH_D="$ROOT/auth.d/a/alice" brick)"          "/auth.d/a/alice/easyops-cookie.yaml => PHPSID=a-alice"

# ---------- eo_page_probe.js：defaultCookieFile() ----------
echo "== eo_page_probe.js（只求值默认凭证文件的解析，不起浏览器）"
if command -v node >/dev/null 2>&1; then
  probe() {  # 把脚本里「const ROOT = …」到「const COOKIE_FILE = …」之前的源码原样取出来求值
    node -e '
      const fs = require("fs");
      const src = fs.readFileSync(process.argv[1], "utf8");
      const a = src.indexOf("const ROOT ="), b = src.indexOf("const COOKIE_FILE =");
      if (a < 0 || b < a) { console.error("抽不到 defaultCookieFile 那段源码"); process.exit(2); }
      const f = new Function("__dirname", "require", src.slice(a, b) + "\nreturn defaultCookieFile();");
      console.log(f(process.argv[2], require).slice(process.argv[3].length));
    ' "$TOOLS/eo_page_probe.js" "$TOOLS" "$ROOT" 2>&1
  }
  check "默认环境（旧布局）"                  "$(probe)"                                                 "/auth.d/easyops-cookie.yaml"
  check "API_CLI_ENV=a API_CLI_USER=alice"    "$(API_CLI_ENV=a API_CLI_USER=alice probe)"                "/auth.d/a/alice/easyops-cookie.yaml"
  check "API_CLI_AUTH_D 设了就直接用"         "$(API_CLI_AUTH_D="$ROOT/auth.d/a/alice" probe)"           "/auth.d/a/alice/easyops-cookie.yaml"
else
  echo "  跳过（没有 node）"
fi

# ---------- e2e_host_password_change.sh：环境解析那几行 ----------
echo "== e2e_host_password_change.sh（取脚本里真实的几行来跑）"
SNIPPET="$(sed -n '/^_ENV_EXPORTS=/,/^set -a; \. "\$ENV_FILE"/p' "$E2E")"
if [ -z "$SNIPPET" ]; then
  echo "  抽不到「_ENV_EXPORTS=」到「set -a; . "$ENV_FILE"」这一段——脚本结构变了，本测试要跟着改" >&2
  exit 2
fi
e2e() {  # 在临时目录里执行那几行原文，再打印解析结果（路径都相对部署根）
  ( cd "$T" && RUN_SH="$RUN_SH" bash -c '
      set -euo pipefail
      export API_CLI_DEPLOYMENT_ROOT="${API_CLI_DEPLOYMENT_ROOT:-$PWD/.api-orchestrator}"
      '"$SNIPPET"'
      echo "file=$ENV_FILE user=$USER_ENV_FILE vals=$EASYOPS_ORG/$EASYOPS_USER/$EASYOPS_AUTOOPS_BACKEND_URL" | sed "s#$API_CLI_DEPLOYMENT_ROOT##g"
    ' 2>&1 )
}
check "默认环境（旧布局）"                    "$(e2e)"                                                   "file=/env.d/demo.env user= vals=1/root/http://demo:8181"
check "API_CLI_ENV=a API_CLI_USER=alice"      "$(API_CLI_ENV=a API_CLI_USER=alice e2e)"                  "file=/env.d/a.env user=/env.d/a.users/alice.env vals=2/alice/http://a:8181"
"$RUN_SH" env --use a > /dev/null
check "默认环境指针指向 a 后，不点名也走 a"    "$(e2e | sed 's/ user=.*//')"                              "file=/env.d/a.env"
rm -f "$ROOT/env.d/current"

# ---------- run.sh 自己报错时（默认环境指针内容不对），谁都不许退回别的环境 ----------
echo "== run.sh 报错时不退回别的环境（默认环境指针内容不是环境名）"
printf 'not an env name!\n' > "$ROOT/env.d/current"
bad_run_sh() {  # $@ → 把输出和退出码并成一行，只看关键信息
  local out rc
  out="$("$@" 2>&1)"; rc=$?
  echo "rc=$rc $(printf '%s' "$out" | grep -c 'env --use') $(printf '%s' "$out" | grep -c -E '取环境配置.*失败|解析环境失败')"
}
check "构建工具：非零退出并带上 run.sh 的提示"  "$(bad_run_sh py_value build_batch_close_alerts_tool.py EASYOPS_ORG)"  "rc=1 1 1"
check "eo_brick_props：非零退出并带上 run.sh 的提示" "$(bad_run_sh brick)"                                   "rc=1 1 1"
check "e2e 脚本：exit 2 并带上 run.sh 的提示"   "$(bad_run_sh e2e)"                                        "rc=2 1 1"
if command -v node >/dev/null 2>&1; then
  check "eo_page_probe：exit 1 并带上 run.sh 的提示" "$(bad_run_sh probe)"                                 "rc=1 1 1"
fi
rm -f "$ROOT/env.d/current"

echo
if [ "$fails" -eq 0 ]; then echo "全部通过"; exit 0; fi
echo "失败 $fails 项"
exit 1
