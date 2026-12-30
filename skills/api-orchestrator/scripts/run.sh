#!/usr/bin/env bash
# run.sh —— 通用 skill CLI 执行入口（Go / Python 均适用），同时负责选「环境 / 用户」并加载它们的配置。
#
# 用法:
#   [API_CLI_ENV=<环境>] [API_CLI_USER=<用户>] scripts/run.sh --spec <清单路径> <resource> <verb> [参数...]
# 例:   API_CLI_ENV=172.30.0.232 scripts/run.sh --spec $PLATFORMS_ROOT/easyops/easyops-cmdb.yaml \
#           object_model list --q 主机 --endpoint openapi
#        （PLATFORMS_ROOT 见 orchestration.md「步骤 0」；run.sh 自动 export API_CLI_PLATFORMS_DIR）
#   scripts/run.sh env                 查看 + 核对当前环境（环境文件在 = 就绪 exit 0，否则 exit 1）
#   scripts/run.sh env --list          只输出环境名（每行一个）
#   scripts/run.sh env --exports       输出解析结果 KEY=VALUE（给脚本读，见 env -h）
#   scripts/run.sh env --use <环境>    把 <环境> 设为默认环境（写 env.d/current）
#   scripts/run.sh env --spec <清单>   额外列出：清单引用了、但当前环境没配置的变量
#   scripts/run.sh env -h              env 子命令的完整说明
#
# 环境 / 用户怎么选（目录约定见 references/orchestration.md「步骤 0」）:
#   环境: API_CLI_ENV > API_CLI_DEPLOYMENT（旧变量，同义） > env.d/current（默认环境指针） > demo
#   用户: API_CLI_USER > default
#   部署根 $API_CLI_DEPLOYMENT_ROOT（默认 $PWD/.api-orchestrator）下的落点:
#     环境 = env.d/<环境>.env                     非密：地址、租户、各系统的变量（按系统加前缀）
#     用户 = auth.d/<环境>/<用户>/                 凭证：api-cli 按清单里的 auth 名读 <凭证目录>/<auth 名>.yaml
#          + env.d/<环境>.users/<用户>.env         可选：该用户的非密覆盖（如换 user 头），加载在环境文件之后
#   兼容旧单环境布局: 环境名 demo 且 auth.d/demo/<用户>/ 不存在 → 凭证目录用 auth.d/ 顶层。
#
# 所有路径相对 run.sh 自身定位，skill 换位置不影响。
# 自动读 manifest.sh 判断 Go/Python，查找顺序：
#   Go:   bin/<name> → bin/<name>-<os>-<arch> → PATH → go build
#   Py:   PATH(vendor whl 装后) → uv run --project projects/<name>
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# --- 读 manifest.sh ---
# shellcheck disable=SC1091
source "$SKILL_DIR/manifest.sh" 2>/dev/null || {
    echo "run.sh: 找不到 manifest.sh（$SKILL_DIR/manifest.sh）" >&2; exit 1; }

# --- 部署根解析（platforms/auth/env 三者归一到 $API_CLI_DEPLOYMENT_ROOT）---
# 默认随调用方 cwd 项目走（$PWD/.api-orchestrator）；想固定则 shell rc 里 export API_CLI_DEPLOYMENT_ROOT。
# ⚠️ 调用方已设的路径变量（API_CLI_DEPLOYMENT_ROOT / API_CLI_ENV_FILE / API_CLI_PLATFORMS_DIR）优先；
#   env.d/*.env 里只放业务变量，不放路径变量（不自举）。
#   例外：选了非 demo 环境或点名了用户时，凭证目录固定为 auth.d/<环境>/<用户>，不沿用外部的
#   API_CLI_AUTH_D——防止拿别的环境的凭证去打这个环境。
_APIORCH_ROOT="${API_CLI_DEPLOYMENT_ROOT:-$PWD/.api-orchestrator}"
: "${API_CLI_DEPLOYMENT_ROOT:=$_APIORCH_ROOT}"
: "${API_CLI_PLATFORMS_DIR:=$_APIORCH_ROOT/platforms}"
_APIORCH_ROOT="$API_CLI_DEPLOYMENT_ROOT"
export API_CLI_DEPLOYMENT_ROOT API_CLI_PLATFORMS_DIR

# --- 环境 / 用户解析用的辅助函数 ---
_apiorch_env_list() {
    # 部署根里的全部环境名（env.d/<环境>.env 的文件名），每行一个；一个都没有则无输出
    local _f
    for _f in "$_APIORCH_ROOT"/env.d/*.env; do
        [ -e "$_f" ] && basename "$_f" .env
    done
    return 0
}

_apiorch_env_var_names() {
    # $@ = 环境文件们 → 每行一个「被赋值的变量名」（export X= / X= 行），保持出现顺序并去重；不存在的文件跳过
    local _f
    for _f in "$@"; do
        [ -f "$_f" ] || continue
        grep -oE '^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*=' "$_f" 2>/dev/null \
            | sed -E 's/^[[:space:]]*(export[[:space:]]+)?//; s/=$//'
    done | awk '!seen[$0]++'
    return 0
}

_apiorch_resolve() {
    # 只算路径、不读环境文件。产出全局变量：
    #   _ENV _ENV_SRC _ENV_DEFAULT（环境名 / 它从哪来 / 默认环境名）
    #   _USER（用户名）、_ENV_FILE（环境文件）、_USER_FILE（用户覆盖文件）、_AUTH（凭证目录）
    declare -g _ENV="" _ENV_SRC="" _ENV_DEFAULT=demo _USER="" _ENV_FILE="" _USER_FILE="" _AUTH=""
    local _cur="$_APIORCH_ROOT/env.d/current"
    if [ -L "$_cur" ]; then
        # 指针做成符号链接也认：env.d/current → env.d/<环境>.env
        _ENV_DEFAULT="$(basename "$(readlink -f "$_cur")" .env)"
    elif [ -s "$_cur" ]; then
        _ENV_DEFAULT="$(head -n 1 "$_cur" 2>/dev/null | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' || true)"
    fi
    [ -n "$_ENV_DEFAULT" ] || _ENV_DEFAULT=demo
    case "$_ENV_DEFAULT" in
        *[!A-Za-z0-9._-]*|[!A-Za-z0-9]*)
            echo "run.sh: 默认环境指针 $_cur 的内容不是环境名（读到「$_ENV_DEFAULT」）；用 scripts/run.sh env --use <环境名> 重写" >&2
            exit 2 ;;
    esac
    if [ -n "${API_CLI_ENV:-}" ]; then
        _ENV="$API_CLI_ENV"; _ENV_SRC="API_CLI_ENV"
    elif [ -n "${API_CLI_DEPLOYMENT:-}" ]; then
        _ENV="$API_CLI_DEPLOYMENT"; _ENV_SRC="API_CLI_DEPLOYMENT"
    elif [ -e "$_cur" ]; then
        _ENV="$_ENV_DEFAULT"; _ENV_SRC="env.d/current"
    else
        _ENV=demo; _ENV_SRC="默认"
    fi
    _USER="${API_CLI_USER:-default}"
    _ENV_FILE="${API_CLI_ENV_FILE:-$_APIORCH_ROOT/env.d/$_ENV.env}"
    _USER_FILE="$_APIORCH_ROOT/env.d/$_ENV.users/$_USER.env"
    if [ -d "$_APIORCH_ROOT/auth.d/$_ENV/$_USER" ]; then
        _AUTH="$_APIORCH_ROOT/auth.d/$_ENV/$_USER"
    elif [ "$_ENV" = demo ] && [ "$_USER" = default ]; then
        _AUTH="${API_CLI_AUTH_D:-$_APIORCH_ROOT/auth.d}"          # 旧单环境布局：凭证平铺在 auth.d/ 顶层
    else
        _AUTH="$_APIORCH_ROOT/auth.d/$_ENV/$_USER"                # 还没建：不回退到别的环境/用户，用到时 api-cli 报读取失败
    fi
}

_APIORCH_ENV_HELP="$(cat <<'EOF'
run.sh env —— 查看 / 核对当前环境，管理默认环境

用法:
  scripts/run.sh env                                  查看 + 核对当前环境（就绪 exit 0，未就绪 exit 1）
  API_CLI_ENV=<环境> API_CLI_USER=<用户> scripts/run.sh env
                                                      核对指定的环境 / 用户（不改默认值）
  scripts/run.sh env --list                           只输出环境名，每行一个
  scripts/run.sh env --exports                        输出解析结果（KEY=VALUE，每行一个）:
                                                        API_CLI_ENV        环境名
                                                        API_CLI_USER       用户名
                                                        API_CLI_ENV_FILE   环境文件绝对路径
                                                        API_CLI_AUTH_D     凭证目录绝对路径
                                                        API_CLI_USER_ENV_FILE  用户覆盖文件（没有则为空；有则存在，
                                                                           加载在环境文件之后、覆盖同名变量）
                                                        API_CLI_PLATFORMS_DIR / API_CLI_DEPLOYMENT_ROOT
  scripts/run.sh env --use <环境>                     把 <环境> 设为默认环境（写 <部署根>/env.d/current）
  scripts/run.sh env --spec <清单路径>                额外列出：清单引用了、但当前环境没配置的变量
                                                      （只算 base_url / 请求头 / 证书路径这些配置位置上的 ${VAR}；
                                                       行内注释和 description 文字里的 ${…} 不算）
  scripts/run.sh env -h                               本说明

不走 run.sh 的脚本（直接调后端、起浏览器等）要取环境配置时，读 --exports 的这几个值，不要自己拼
env.d 路径——解析规则只实现在本脚本一处。

选择规则（优先级从高到低）:
  环境: API_CLI_ENV > API_CLI_DEPLOYMENT（旧变量，同义） > env.d/current > demo
  用户: API_CLI_USER > default
  调用方显式设了 API_CLI_ENV_FILE 时环境文件用它；环境名、凭证目录仍按上面的规则定。
  环境文件里的值总是覆盖 shell 里已有的同名变量；要换个别变量，用 API_CLI_ENV_FILE 指一份临时文件，
  或给用户建 env.d/<环境>.users/<用户>.env 后用 API_CLI_USER 选它。

就绪 = 环境文件存在（exit 0）。凭证按凭证目录里实际有的用：清单里 auth: <名> 的接入面需要
<凭证目录>/<名>.yaml，没有就不可用（auth: none 的接入面不需要凭证），报告里用 ✓ / ⚠ 标出。
退出码: 0 = 就绪 / 命令成功；1 = 环境文件不存在，或 --use 的环境不存在；2 = 参数错误。
EOF
)"

_apiorch_env_cmd() {
    # env 子命令。调用处已关掉 errexit：这里的失败靠返回码表达。
    local _ec_mode=report _ec_want="" _ec_spec="" _ec_n="" _ec_names="" _ec_list=""
    local _ec_creds="" _ec_missing="" _ec_src=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --list)    _ec_mode=list ;;
            --exports) _ec_mode=exports ;;
            --use)     [ $# -ge 2 ] || { echo "run.sh env: --use 后面要跟环境名" >&2; return 2; }
                       _ec_want="$2"; shift ;;
            --spec)    [ $# -ge 2 ] || { echo "run.sh env: --spec 后面要跟清单路径" >&2; return 2; }
                       _ec_spec="$2"; shift ;;
            -h|--help) _ec_mode=help ;;
            *) echo "run.sh env: 不认识的参数「$1」（用 env -h 看用法）" >&2; return 2 ;;
        esac
        shift
    done
    if [ "$_ec_mode" = help ]; then printf '%s\n' "$_APIORCH_ENV_HELP"; return 0; fi

    # ---- --use：改默认环境 ----
    if [ -n "$_ec_want" ]; then
        case "$_ec_want" in
            [!A-Za-z0-9]*|*[!A-Za-z0-9._-]*)
                echo "run.sh env: 环境名只能用字母、数字和 . _ -，且以字母或数字开头（收到「$_ec_want」）" >&2
                return 2 ;;
        esac
        if [ ! -f "$_APIORCH_ROOT/env.d/$_ec_want.env" ]; then
            echo "run.sh env: 环境「$_ec_want」不存在（缺 $_APIORCH_ROOT/env.d/$_ec_want.env）；可用环境：$(_apiorch_env_list | tr '\n' ' ')" >&2
            return 1
        fi
        printf '%s\n' "$_ec_want" > "$_APIORCH_ROOT/env.d/current" \
            || { echo "run.sh env: 写入 $_APIORCH_ROOT/env.d/current 失败" >&2; return 1; }
        echo "默认环境已设为「$_ec_want」（写入 $_APIORCH_ROOT/env.d/current）。共用这个部署根的会话都会跟着切换。"
        return 0
    fi

    _apiorch_resolve
    case "$_ec_mode" in
        list) _apiorch_env_list; return 0 ;;
        exports)
            printf 'API_CLI_ENV=%s\nAPI_CLI_USER=%s\nAPI_CLI_ENV_FILE=%s\nAPI_CLI_AUTH_D=%s\n' \
                "$_ENV" "$_USER" "$_ENV_FILE" "$_AUTH"
            # 用户覆盖文件：有才给路径，没有给空（读它的脚本按「存在才加载」处理）
            _ec_n=""
            [ -f "$_USER_FILE" ] && _ec_n="$_USER_FILE"
            printf 'API_CLI_USER_ENV_FILE=%s\n' "$_ec_n"
            printf 'API_CLI_PLATFORMS_DIR=%s\nAPI_CLI_DEPLOYMENT_ROOT=%s\n' "$API_CLI_PLATFORMS_DIR" "$_APIORCH_ROOT"
            return 0 ;;
    esac

    # ---- 报告：加载环境文件（缺文件不中断，照样把缺的东西列出来）----
    if [ -f "$_ENV_FILE" ]; then
        set -a; . "$_ENV_FILE"
        if [ -f "$_USER_FILE" ]; then . "$_USER_FILE"; fi
        set +a
    fi
    _ec_src="$_ENV_SRC"
    if [ -n "${API_CLI_ENV_FILE:-}" ]; then _ec_src="$_ec_src；环境文件由 API_CLI_ENV_FILE 指定"; fi
    echo "环境: $_ENV（来源: $_ec_src；默认环境: $_ENV_DEFAULT）"
    if [ -n "${API_CLI_USER:-}" ]; then echo "用户: $_USER（API_CLI_USER 指定）"; else echo "用户: $_USER（未指定 → default）"; fi

    if [ -f "$_ENV_FILE" ]; then
        echo "环境文件: $_ENV_FILE  ✓"
    else
        echo "环境文件: $_ENV_FILE  ✗ 不存在（环境「$_ENV」还没配置：复制一份 env.d/*.env 改地址/租户，或用 API_CLI_ENV 换环境）"
    fi
    _ec_creds=""
    if [ -d "$_AUTH" ]; then
        for _ec_n in "$_AUTH"/*.yaml; do
            [ -e "$_ec_n" ] && _ec_creds="$_ec_creds $(basename "$_ec_n")"
        done
    fi
    if [ -n "$_ec_creds" ]; then
        echo "凭证目录: $_AUTH  ✓$_ec_creds"
    else
        echo "凭证目录: $_AUTH  ⚠ 没有 *.yaml：清单里 auth: <名> 的接入面都不可用（auth: none 的直连接入面不受影响）"
    fi
    _ec_list=""
    if [ -d "$API_CLI_PLATFORMS_DIR" ]; then
        for _ec_n in "$API_CLI_PLATFORMS_DIR"/*/; do
            [ -d "$_ec_n" ] && _ec_list="$_ec_list $(basename "$_ec_n")"
        done
    fi
    echo "平台资料: $API_CLI_PLATFORMS_DIR（系统:${_ec_list:- 无}）"

    echo "变量（环境文件 + 用户覆盖）:"
    _ec_names="$(_apiorch_env_var_names "$_ENV_FILE" "$_USER_FILE")"
    if [ -n "$_ec_names" ]; then
        while IFS= read -r _ec_n; do
            [ -n "$_ec_n" ] || continue
            [ "$_ec_n" = APIORCH_ENV_NOTES ] && continue          # 环境说明单独成段，见下
            printf '  %s=%s\n' "$_ec_n" "${!_ec_n:-}"
        done <<< "$_ec_names"
    else
        echo "  （无）"
    fi
    if [ -n "${APIORCH_ENV_NOTES:-}" ]; then
        echo "说明:"
        printf '%s\n' "$APIORCH_ENV_NOTES" | sed 's/^/  /'
    fi

    if [ -n "$_ec_spec" ]; then
        if [ -f "$_ec_spec" ]; then
            _ec_missing=""
            # 只认配置位置上的 ${VAR}：先去掉整行注释和行内注释，再从 description 起截掉——
            # 说明文字里的 ${…}（如通知模板变量 ${process_instance_id}）不是环境变量。
            for _ec_n in $(sed -e 's/^[[:space:]]*#.*$//' -e 's/[[:space:]]#.*$//' -e 's/description.*$//' "$_ec_spec" \
                           | grep -oE '\$\{[A-Za-z_][A-Za-z0-9_]*\}' | tr -d '${}' | sort -u); do
                [ -n "${!_ec_n:-}" ] || _ec_missing="$_ec_missing $_ec_n"
            done
            if [ -n "$_ec_missing" ]; then
                echo "清单引用、但本环境没配置的变量（用到时带空值，表现为空地址 / empty org 等）:$_ec_missing"
            else
                echo "清单引用的变量在本环境全部已配置  ✓"
            fi
        else
            echo "清单不存在: $_ec_spec（相对路径按当前目录解析）"
        fi
    fi

    _ec_list=""
    while IFS= read -r _ec_n; do
        [ -n "$_ec_n" ] || continue
        if [ "$_ec_n" = "$_ENV_DEFAULT" ]; then _ec_list="$_ec_list  $_ec_n（默认）"; else _ec_list="$_ec_list  $_ec_n"; fi
    done < <(_apiorch_env_list)
    echo "可用环境:${_ec_list:- （无）}"
    if [ -z "$_ec_list" ]; then
        echo "初始化: mkdir -p $_APIORCH_ROOT/{platforms,auth.d,env.d}（见 references/onboarding.md「初始化部署根」）"
    fi
    if [ -f "$_ENV_FILE" ]; then
        echo "就绪  ✓（指定环境: API_CLI_ENV=<环境>；设为默认: scripts/run.sh env --use <环境>）"
        return 0
    fi
    echo "未就绪  ✗（环境「$_ENV」没有环境文件；新增环境的做法见 references/onboarding.md「多环境 / 多用户」）"
    return 1
}

# --- env 子命令：不往下走 CLI 执行 ---
if [ "${1:-}" = env ]; then
    shift
    set +e
    _apiorch_env_cmd "$@"
    exit $?
fi

# --- 选环境 / 用户，加载环境文件（密钥不在这里：api-cli 按 $API_CLI_AUTH_D 自己读）---
# 约定：env.d/<环境>.env 放 org/user/endpoint 等非密值，初始化一次后 run.sh 自动加载。
#   ⚠️ 环境文件里的值【总是覆盖】shell 里已有的同名变量（set -a 导出）——`EASYOPS_USER=x scripts/run.sh …`
#   这种写法不生效。要换个别变量：用 API_CLI_ENV_FILE 指一份临时文件，或走「用户」机制（API_CLI_USER）。
#   环境文件不存在即停：不许带着空地址/空租户去调接口，也不许回退到别的环境。
_apiorch_resolve
if [ ! -f "$_ENV_FILE" ]; then
    if [ -n "${API_CLI_ENV_FILE:-}" ]; then
        echo "run.sh: API_CLI_ENV_FILE 指向的文件不存在: $_ENV_FILE" >&2
    else
        echo "run.sh: 环境「$_ENV」不存在：没有环境文件 $_ENV_FILE（环境名来自 $_ENV_SRC）" >&2
    fi
    _APIORCH_LIST="$(_apiorch_env_list | tr '\n' ' ')"
    if [ -n "$_APIORCH_LIST" ]; then
        echo "        可用环境: ${_APIORCH_LIST% }（默认: $_ENV_DEFAULT）" >&2
    else
        echo "        部署根 $_APIORCH_ROOT 下还没有任何环境: 先初始化 mkdir -p $_APIORCH_ROOT/{platforms,auth.d,env.d}" >&2
    fi
    echo "        新增环境: 复制一份 env.d/*.env 改地址/租户，凭证放 auth.d/<环境>/<用户>/（见 references/onboarding.md「多环境」）" >&2
    echo "        核对: scripts/run.sh env" >&2
    exit 1
fi
export API_CLI_ENV="$_ENV" API_CLI_USER="$_USER" API_CLI_ENV_FILE="$_ENV_FILE" API_CLI_AUTH_D="$_AUTH"
set -a
. "$_ENV_FILE"
if [ -f "$_USER_FILE" ]; then . "$_USER_FILE"; fi
set +a

# --- Go skill ---
if [ "${#GOLANG_PROJECTS[@]}" -gt 0 ]; then
    BIN_NAME="${GOLANG_PROJECTS[0]}"

    # ① 预编译单平台（分发态首选）
    if [ -x "$SKILL_DIR/bin/$BIN_NAME" ]; then
        exec "$SKILL_DIR/bin/$BIN_NAME" "$@"
    fi
    # ② 兼容多平台打包
    OS="$(uname -s | tr '[:upper:]' '[:lower:]')"
    ARCH="$(uname -m)"
    case "$ARCH" in x86_64|amd64) ARCH=amd64;; aarch64|arm64) ARCH=arm64;; esac
    if [ -x "$SKILL_DIR/bin/$BIN_NAME-$OS-$ARCH" ]; then
        exec "$SKILL_DIR/bin/$BIN_NAME-$OS-$ARCH" "$@"
    fi
    # ③ PATH
    if command -v "$BIN_NAME" >/dev/null 2>&1; then
        exec "$BIN_NAME" "$@"
    fi
    # ④ 开发态 go build（从 SCRIPT_DIR 往上找 projects/<name>）
    _DEV_ROOT="$SCRIPT_DIR"
    for _ in 1 2 3 4 5; do
        if [ -d "$_DEV_ROOT/projects/$BIN_NAME" ]; then
            export PATH="$PATH:$HOME/.local/go-parent/go/bin"
            BIN="$_DEV_ROOT/tmp/.$SKILL_NAME/$BIN_NAME"
            mkdir -p "$(dirname "$BIN")"
            ( cd "$_DEV_ROOT/projects/$BIN_NAME" && go build -ldflags "-s -w" -o "$BIN" ./cmd/"$BIN_NAME" )
            exec "$BIN" "$@"
        fi
        _DEV_ROOT="$(dirname "$_DEV_ROOT")"
    done

    echo "run.sh: 找不到 $BIN_NAME（bin/ / PATH / go build 均未命中）" >&2
    exit 1
fi

# --- Python skill ---
if [ "${#PROJECTS[@]}" -gt 0 ]; then
    ENTRY="${PROJECTS[0]}"
    PROJ_NAME="${ENTRY%%=*}"
    CLI_NAME="${ENTRY#*=}"

    # ① PATH（分发态——用户手动装过）
    if command -v "$CLI_NAME" >/dev/null 2>&1; then
        exec "$CLI_NAME" "$@"
    fi
    # ② 开发态 uv run
    _DEV_ROOT="$SCRIPT_DIR"
    for _ in 1 2 3 4 5; do
        if [ -d "$_DEV_ROOT/projects/$PROJ_NAME" ]; then
            exec uv run --project "$_DEV_ROOT/projects/$PROJ_NAME" "$CLI_NAME" "$@"
        fi
        _DEV_ROOT="$(dirname "$_DEV_ROOT")"
    done

    echo "run.sh: 找不到 $CLI_NAME（PATH / uv run 均未命中）" >&2
    exit 1
fi

echo "run.sh: manifest.sh 未声明 PROJECTS 或 GOLANG_PROJECTS" >&2
exit 1
