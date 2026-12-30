#!/usr/bin/env bash
# e2e_host_password_change.sh —— 「主机密码修改」流程的端到端验证（在编排侧运行，平台调用全部经 scripts/run.sh 调 api-cli）。
#
# 用法:
#   bash skills/api-orchestrator/platforms/easyops/development/tests/tools/e2e_host_password_change.sh --host <目标主机IP> [选项]
#
# 选项:
#   --host <ip>            e2e 目标主机（必填；须是 CMDB HOST，agent 能下发命令）
#   --flow-id <32hex>      流程 ID；不填则按名称「主机密码修改」在平台上查找（默认）
#   --version <int>        流程版本时间戳；不填用流程当前版本（默认）
#   --run-cmd-id <32hex>   平台 run_cmd 工具的 toolId；不填则 tool.list 查找（默认）
#   --run-cmd-vid <32hex>  平台 run_cmd 的版本 ID；不填则同上（默认）
#   --complexity <档位>    密码复杂度 低/中/高（默认 中）
#   --keep                 结束后保留测试用户与 e2e 密钥（排障用；默认清理）
#   -h, --help             显示本说明
#
# 步骤:
#   0/5 环境检查：目标是 CMDB HOST；下发一条只读命令确认 agent 可用；run_cmd 与流程存在且流程输入齐全
#   1/5 用平台 run_cmd 在目标主机创建测试用户 e2e_pwd_<时间戳>
#   2/5 执行「主机密码修改」流程（动作=执行；密钥名用独立的 e2e_pwd_<时间戳>，不碰现网密钥）
#   3/5 从密钥管理确认该 key 已写入（只看能否取到与长度，不显示、不保留密码）
#   4/5 把同目录的 host_side_verify.sh 下发到目标主机：它自己从密钥管理取值，在本机做 shadow 反算并以测试用户登录
#   5/5 清理：删除测试用户与 e2e 密钥（失败时同样清理）
#
# 安全:
#   · 只在 --host 指定的主机上、只对脚本自己创建的测试用户操作，不修改任何既有用户。
#   · 密码不进命令行、下发的脚本与任何执行记录：一致性校验（步骤 4）由目标主机自己完成取值与校验。
#
# 判断 agent 能否下发以步骤 0 的实测为准：agent_admin 状态接口的 alive 字段并不可靠。
#
# 依赖: 部署根（$PWD/.api-orchestrator 或 $API_CLI_DEPLOYMENT_ROOT）已配置当前环境的环境文件（环境 / 用户按
#       scripts/run.sh 的规则选：API_CLI_ENV / API_CLI_USER / env.d/current，scripts/run.sh env 可核对）；
#       api-cli 二进制支持清单 endpoint.tls（2026-12-07 及之后版本，密钥管理走 mTLS）。
# 退出码: 0=全部通过；1=校验失败；2=环境或参数不满足（含 agent 无法下发）；3=平台调用失败
set -euo pipefail

HOST_IP=""; FLOW_ID=""; VERSION=""; RUNCMD_ID=""; RUNCMD_VID=""; COMPLEXITY="中"; KEEP=0
while [ $# -gt 0 ]; do
  case "$1" in
    --host) HOST_IP="$2"; shift 2;;
    --flow-id) FLOW_ID="$2"; shift 2;;
    --version) VERSION="$2"; shift 2;;
    --run-cmd-id) RUNCMD_ID="$2"; shift 2;;
    --run-cmd-vid) RUNCMD_VID="$2"; shift 2;;
    --complexity) COMPLEXITY="$2"; shift 2;;
    --keep) KEEP=1; shift;;
    -h|--help) sed -n '2,/^set -euo pipefail/p' "$0" | sed '$d'; exit 0;;
    *) echo "未知参数: $1（用 --help 看用法）" >&2; exit 2;;
  esac
done
[ -n "$HOST_IP" ] || { echo "必须用 --host 指定 e2e 目标主机（用 --help 看用法）" >&2; exit 2; }
case "$COMPLEXITY" in 低|中|高) ;; *) echo "--complexity 只支持 低/中/高" >&2; exit 2;; esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_ROOT="$(cd "$SCRIPT_DIR/../../../../.." && pwd)"       # tools→tests→development→easyops→platforms→api-orchestrator
RUN_SH="$SKILL_ROOT/scripts/run.sh"
VERIFY_SH="$SCRIPT_DIR/host_side_verify.sh"
for f in "$RUN_SH" "$VERIFY_SH"; do [ -f "$f" ] || { echo "找不到文件: $f" >&2; exit 2; }; done
export API_CLI_DEPLOYMENT_ROOT="${API_CLI_DEPLOYMENT_ROOT:-${PWD}/.api-orchestrator}"
export API_CLI_PLATFORMS_DIR="${API_CLI_PLATFORMS_DIR:-$SKILL_ROOT/platforms}"
# 环境文件、用户覆盖文件：与 run.sh 同一套解析（API_CLI_ENV / API_CLI_USER / env.d/current），不在这里拼路径
_ENV_EXPORTS="$(bash "$RUN_SH" env --exports)" || { echo "解析环境失败: $_ENV_EXPORTS" >&2; exit 2; }
ENV_FILE="$(printf '%s\n' "$_ENV_EXPORTS" | sed -n 's/^API_CLI_ENV_FILE=//p')"
USER_ENV_FILE="$(printf '%s\n' "$_ENV_EXPORTS" | sed -n 's/^API_CLI_USER_ENV_FILE=//p')"
[ -f "$ENV_FILE" ] || { echo "部署根缺少环境文件: $ENV_FILE（用 scripts/run.sh env 核对）" >&2; exit 2; }
set -a; . "$ENV_FILE"; [ -z "$USER_ENV_FILE" ] || . "$USER_ENV_FILE"; set +a   # 与 run.sh 同源加载非密环境变量（含用户覆盖）
SPEC_AUTO="$API_CLI_PLATFORMS_DIR/easyops/easyops-autoops.yaml"
SPEC_CMDB="$API_CLI_PLATFORMS_DIR/easyops/easyops-cmdb.yaml"
SPEC_SECRET="$API_CLI_PLATFORMS_DIR/easyops/easyops-secret-service.yaml"
for f in "$SPEC_AUTO" "$SPEC_CMDB" "$SPEC_SECRET"; do [ -f "$f" ] || { echo "找不到清单: $f" >&2; exit 2; }; done

TS="$(date +%m%d%H%M%S)"
TEST_USER="e2e_pwd_${TS}"                     # 须匹配 ^[a-z_][a-z0-9_-]{0,31}$
SECRET_NAME="e2e_pwd_${TS}"
# 临时文件默认放项目内的 tmp/（不往系统目录写）；需要放别处时自行设置 TMPDIR
if [ -n "${TMPDIR:-}" ]; then STATE_BASE="$TMPDIR"; else STATE_BASE="$(dirname "$API_CLI_DEPLOYMENT_ROOT")/tmp"; mkdir -p "$STATE_BASE"; fi
STATE_DIR="$(mktemp -d "$STATE_BASE/hpc-e2e.XXXXXX")"
CREATED_USER=0; WROTE_SECRET=0; IN_CLEANUP=0; SUMMARY=""

log()  { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
die()  { printf '✗ %s\n' "$1" >&2; exit "${2:-3}"; }

# api <spec> <args...>：经 run.sh 调 api-cli，stdout 为原始响应
api() { "$RUN_SH" --spec "$1" --insecure "${@:2}"; }
# api_json <spec> <args...>：响应存到 $STATE_DIR/resp.json，并断言业务 code=0
api_json() {
  local spec="$1"; shift
  api "$spec" "$@" > "$STATE_DIR/resp.json" 2> "$STATE_DIR/resp.err" || { cat "$STATE_DIR/resp.err" >&2; return 3; }
  python3 - "$STATE_DIR/resp.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding='utf-8'))
if d.get('code') not in (0, '0'):
    sys.stderr.write('平台返回错误: code=%s error=%s\n' % (d.get('code'), d.get('error')))
    sys.exit(1)
PY
}

# run_cmd_exec <shell 脚本>：在目标主机以 root 执行；成功时把 agentData.<ip>.msg 打到 stdout 并返回 0，
# 失败时原因打到 stderr 并返回非零（不 exit——清理阶段也要用它）
run_cmd_exec() {
  local body exec_id status i
  body=$(python3 - "$RUNCMD_ID" "$RUNCMD_VID" "$HOST_IP" "$1" <<'PY'
import json, sys
print(json.dumps({"toolId": sys.argv[1], "vId": sys.argv[2], "agents": [sys.argv[3]], "needNotify": "false",
                  "timeout": 180, "inputs": {"@agents": [sys.argv[3]], "cmd": sys.argv[4]}}, ensure_ascii=False))
PY
) || return 3
  api_json "$SPEC_AUTO" tool_execution run --yes --body "$body" || return 3
  exec_id=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['data']['execId'])" "$STATE_DIR/resp.json") || return 3
  for i in $(seq 1 60); do
    status=$(api "$SPEC_AUTO" tool_execution get_status "$exec_id" 2>/dev/null \
      | python3 -c "import sys,json; d=json.load(sys.stdin).get('data') or {}; print(d.get('totalStatus') or '')" 2>/dev/null || true)
    case "$status" in ''|run|running|pending|wait*|executing) sleep 3;; *) break;; esac
  done
  api_json "$SPEC_AUTO" tool_execution get_result "$exec_id" || return 3
  python3 - "$STATE_DIR/resp.json" "$HOST_IP" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding='utf-8')).get('data') or {}
item = (data.get('agentData') or {}).get(sys.argv[2]) or {}
msg = (item.get('msg') or '').rstrip()
if msg:
    print(msg)
if item.get('status') != 'success':
    sys.stderr.write('主机执行失败: status=%s agentError=%s exitStatus=%s（执行记录 %s）\n' % (
        item.get('status'), item.get('agentError'), item.get('exitStatus'), data.get('execId')))
    sys.exit(1)
PY
}
run_cmd() { run_cmd_exec "$@" || die "在目标主机执行命令失败（见上方原因）"; }

cleanup() {
  local rc=$?
  [ "$IN_CLEANUP" -eq 0 ] || return; IN_CLEANUP=1
  if [ "$rc" -ne 0 ]; then printf '\n!!! e2e 未通过（退出码 %s）%s\n' "$rc" "${SUMMARY:+ —— $SUMMARY}"; fi
  if [ "$CREATED_USER" -eq 0 ] && [ "$WROTE_SECRET" -eq 0 ]; then
    :                                                   # 还没来得及创建任何东西，无需清理
  elif [ "$KEEP" -eq 1 ]; then
    log "（--keep）保留现场：测试用户=$TEST_USER 密钥=$SECRET_NAME，验证完后请手动清理"
  else
    step "清理测试用户与 e2e 密钥"
    if [ "$CREATED_USER" -eq 1 ]; then
      if run_cmd_exec "userdel -r $TEST_USER 2>/dev/null; id -u $TEST_USER >/dev/null 2>&1 && echo USER_STILL_EXISTS || echo USER_REMOVED" 2>/dev/null | grep -q USER_REMOVED; then
        log "  测试用户 $TEST_USER 已删除"
      else
        log "  ⚠ 测试用户 $TEST_USER 未能确认删除，请在 $HOST_IP 上执行: userdel -r $TEST_USER" >&2
      fi
    fi
    if [ "$WROTE_SECRET" -eq 1 ]; then
      if api_json "$SPEC_SECRET" kv delete "$SECRET_NAME" --yes 2>/dev/null; then
        log "  e2e 密钥 $SECRET_NAME 已删除"
      else
        log "  ⚠ e2e 密钥 $SECRET_NAME 未能确认删除，请到密钥管理手动删除" >&2
      fi
    fi
  fi
  rm -rf "$STATE_DIR"
}
trap cleanup EXIT

# ---------------------------------------------------------------------------
step "0/5 环境检查"
api "$SPEC_CMDB" object_instance search HOST --body "{\"fields\":[\"instanceId\",\"ip\"],\"query\":{\"ip\":{\"\$eq\":\"$HOST_IP\"}},\"page\":1,\"page_size\":5,\"ignore_missing_field_error\":true}" \
  > "$STATE_DIR/host.jsonl" 2> /dev/null || die "查询 CMDB HOST 失败"
HOST_INSTANCE=$(python3 -c "
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
print(rows[0]['instanceId'] if rows else '')" "$STATE_DIR/host.jsonl")
[ -n "$HOST_INSTANCE" ] || die "CMDB 里没有 IP 为 $HOST_IP 的 HOST 实例" 2
log "  目标主机 $HOST_IP：CMDB HOST，instanceId=$HOST_INSTANCE"

if [ -z "$RUNCMD_ID" ] || [ -z "$RUNCMD_VID" ]; then
  api "$SPEC_AUTO" tool list --name run_cmd --page 1 --pageSize 5 > "$STATE_DIR/runcmd.jsonl" 2> /dev/null || die "查找 run_cmd 失败"
  RUNCMD_ID=$(python3 -c "
import json, sys
for l in open(sys.argv[1]):
    if l.strip() and json.loads(l).get('name') == 'run_cmd': print(json.loads(l)['toolId']); break" "$STATE_DIR/runcmd.jsonl")
  RUNCMD_VID=$(python3 -c "
import json, sys
for l in open(sys.argv[1]):
    if l.strip() and json.loads(l).get('name') == 'run_cmd': print(json.loads(l)['vId']); break" "$STATE_DIR/runcmd.jsonl")
fi
[ -n "$RUNCMD_ID" ] && [ -n "$RUNCMD_VID" ] || die "平台上找不到 run_cmd 工具" 2
log "  run_cmd：toolId=$RUNCMD_ID vId=$RUNCMD_VID"

# agent 能否下发以实测为准（agent_admin 状态接口的 alive 字段不可靠）
AGENT_MSG=$(run_cmd_exec "echo agent-ok; id -u; uname -s" 2>"$STATE_DIR/agent.err") || {
  SUMMARY="目标主机 agent 无法下发命令：$(head -c 300 "$STATE_DIR/agent.err")"
  die "$SUMMARY" 2
}
log "  agent 可下发：$(echo "$AGENT_MSG" | tr '\n' ' ')"

if [ -z "$FLOW_ID" ]; then
  api "$SPEC_AUTO" flow list --page 1 --pageSize 50 > "$STATE_DIR/flows.json" 2> /dev/null || die "查询流程列表失败"
  FLOW_ID=$(python3 -c "
import json, sys
d = json.load(open(sys.argv[1]))
for r in (d.get('data') or {}).get('list') or []:
    if r.get('name') == '主机密码修改': print(r['flowId']); break" "$STATE_DIR/flows.json")
fi
[ -n "$FLOW_ID" ] || die "平台上找不到名为「主机密码修改」的流程" 2
api_json "$SPEC_AUTO" flow get "$FLOW_ID" || die "读取流程失败: $FLOW_ID"
VERSION=${VERSION:-$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['data'].get('version') or '')" "$STATE_DIR/resp.json")}
python3 - "$STATE_DIR/resp.json" <<'PY' || die "流程定义与预期不符" 2
import json, sys
f = json.load(open(sys.argv[1], encoding='utf-8'))['data']
steps = f.get('stepList') or []
assert steps and steps[0].get('subtype') == 'tool', '流程第一个节点不是工具节点'
names = [x.get('name') for x in (f.get('flowInputs') or [])]
missing = [n for n in ('@agents', 'os_user', 'complexity', 'secret_name', 'action') if n not in names]
assert not missing, '流程缺少输入 %s' % missing
print('  流程「%s」flowId=%s version=%s，%d 个流程输入，工具 %s' % (
    f.get('name'), f.get('flowId'), f.get('version'), len(names), steps[0].get('toolId')))
PY
[ -n "$VERSION" ] || die "流程没有可用的版本" 2

# ---------------------------------------------------------------------------
step "1/5 在 $HOST_IP 上创建测试用户 $TEST_USER"
CREATED_USER=1
run_cmd "getent passwd $TEST_USER >/dev/null 2>&1 || useradd -m $TEST_USER; id $TEST_USER" | sed 's/^/  /'

step "2/5 执行流程（动作=执行，复杂度=$COMPLEXITY，密钥=$SECRET_NAME）"
WROTE_SECRET=1
BODY=$(python3 - "$FLOW_ID" "$VERSION" "$HOST_IP" "$HOST_INSTANCE" "$TEST_USER" "$COMPLEXITY" "$SECRET_NAME" <<'PY'
import json, sys
print(json.dumps({
    "flowId": sys.argv[1], "version": int(sys.argv[2]), "needNotify": False,
    "flowInputs": {"@agents": [{"_environment": "", "_object_id": "HOST", "instanceId": sys.argv[4], "ip": sys.argv[3]}],
                   "os_user": sys.argv[5], "complexity": sys.argv[6], "secret_name": sys.argv[7],
                   "action": "执行", "log_level": "INFO"}}, ensure_ascii=False))
PY
) || die "组装流程执行请求失败"
api_json "$SPEC_AUTO" flow_execution run --yes --body "$BODY" || die "流程执行请求失败"
TASK_ID=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['data']['taskId'])" "$STATE_DIR/resp.json")
log "  taskId=$TASK_ID"
STATUS=""
for i in $(seq 1 60); do
  STATUS=$(api "$SPEC_AUTO" flow_execution get_status "$TASK_ID" 2>/dev/null \
    | python3 -c "import sys,json; d=json.load(sys.stdin).get('data') or {}; print(d.get('totalStatus') or '')" 2>/dev/null || true)
  case "$STATUS" in ''|run|running|pending|wait*|executing) sleep 3;; *) break;; esac
done
api_json "$SPEC_AUTO" flow_execution get_result "$TASK_ID" || die "读取流程结果失败"
python3 - "$STATE_DIR/resp.json" > "$STATE_DIR/flow_out.txt" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding='utf-8')).get('data') or {}
out = data.get('standardOutputs') or {}
print('totalStatus=%s' % (data.get('totalStatus') or ''))
print('result=%s' % (out.get('result') or '(空)'))
print('summary=%s' % (out.get('summary') or '(空)'))
print('--- report ---')
print(out.get('report') or '(空)')
for s in data.get('stepList') or []:
    if s.get('error'):
        print('--- 步骤错误（execId=%s）---' % (s.get('execId') or ''))
        print(s['error'])
PY
sed 's/^/  /' "$STATE_DIR/flow_out.txt"
grep -q '^result=success' "$STATE_DIR/flow_out.txt" || { SUMMARY="流程未成功（totalStatus=$STATUS），详见上方 report/步骤错误"; die "$SUMMARY" 1; }
grep -q '结果=成功' "$STATE_DIR/flow_out.txt" || { SUMMARY="流程输出里没有「结果=成功」"; die "$SUMMARY" 1; }

step "3/5 确认密钥管理里已有该 key（不显示、不保留密码）"
KEY_NAME="${HOST_IP//./_}_${TEST_USER}"
api_json "$SPEC_SECRET" kv get_value "$SECRET_NAME" "$KEY_NAME" || { SUMMARY="密钥 $SECRET_NAME 里没有 key $KEY_NAME"; die "$SUMMARY" 1; }
KEY_NAME="$KEY_NAME" python3 - "$STATE_DIR/resp.json" "$COMPLEXITY" <<'PY' || { SUMMARY="取回的值不是合法 base64"; die "$SUMMARY" 1; }
import base64, json, os, sys
raw = base64.b64decode(json.load(open(sys.argv[1]))['data']['value'])          # 只用来确认可取到，不输出、不保留
length = {'低': 8, '中': 12, '高': 16}[sys.argv[2]]
print('  key=%s 已写入（密码长度 %d，档位默认长度 %d；值不显示、不保留）' % (os.environ['KEY_NAME'], len(raw), length))
PY

step "4/5 主机侧独立校验（目标主机自己从密钥管理取值 → shadow 反算 → 以测试用户登录本机）"
{ printf 'cat > /dev/shm/.hsv_$$.sh <<'"'"'HSV_EOF'"'"'\n'; cat "$VERIFY_SH"
  printf '\nHSV_EOF\nbash /dev/shm/.hsv_$$.sh %s %s %s; rc=$?; rm -f /dev/shm/.hsv_$$.sh; echo "校验脚本退出码=$rc（残留: $(ls /dev/shm/.hsv_* 2>/dev/null | wc -l)）"\n' "$SECRET_NAME" "$KEY_NAME" "$TEST_USER"
} > "$STATE_DIR/verify.sh"
VERIFY_OUT=$(run_cmd_exec "$(cat "$STATE_DIR/verify.sh")" 2>"$STATE_DIR/verify.err") || { SUMMARY="主机侧校验未通过：$(head -c 400 "$STATE_DIR/verify.err")"; die "$SUMMARY" 1; }
printf '%s\n' "$VERIFY_OUT" | sed 's/^/  /' | cut -c1-200
printf '%s\n' "$VERIFY_OUT" | grep -q '^RESULT=一致' || { SUMMARY="密钥管理里的密码与主机密码不一致，见上方校验输出"; die "$SUMMARY" 1; }

step "5/5 结论"
SUMMARY="e2e 通过：$HOST_IP / 用户 $TEST_USER / 复杂度 $COMPLEXITY；密钥 $SECRET_NAME 的 key $KEY_NAME 与主机密码一致（反算 + 登录均通过）"
log "$SUMMARY"
exit 0
