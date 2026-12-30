---
name: api-orchestrator
description: 通用 API 编排 skill——自然语言需求 → 跨系统调用编排。两个模式：onboarding（从 API 文档/抓包/源码/场景 生成 platforms 资料，接入新能力域）+ orchestration（用已有资料把需求编排成调用执行）。调度靠 LLM 读本 SKILL 的决策树，执行靠 bash 调 api-cli，领域知识靠 platforms/ 资料。当用户要做跨系统 API 串联/对接新系统/批量编排/流程开发与迭代时使用，即便没明说"编排"。
---

# api-orchestrator（通用 API 编排）

把自然语言需求翻译成跨系统调用编排。**通用**——不知道任何具体系统/格式，全靠 `platforms/` 资料驱动。

## 定位：与任意系统解耦（勿过拟合到单一系统）

- **api-orchestrator = 基于 api-cli 的「系统知识整理 + 自动化调度」层**：执行能力来自 api-cli（声明式清单→命令树），调度能力来自 LLM 读本 SKILL 决策树，领域知识来自 `platforms/`。
- **和 api-cli 一样，与任意系统解耦**：本 skill 自身（`SKILL.md` / `references/` / `scripts/`）**零系统知识**——不含任何具体系统的字段、鉴权、端口、副作用。所有系统特定内容只活在 `platforms/<deployment>/` 实例里（可替换）。
- **接入新系统 = 加 platforms 资料，不改 skill**：onboarding 产出的资料归位到 systems/objects/entities/flows（schema 见 `references/asset-schema.md`），skill 代码/文档不变。因此不会对任何单一系统过拟合。
- **结论**：换系统、换部署，只换 `platforms/`；skill 本体复用。

## 核心范式

- **调度器 = 你（LLM）**：读本 SKILL 的决策树，对每个需求推理分派。没有代码调度引擎。
- **执行 = bash 调 scripts/run.sh**：统一执行入口（读 manifest.sh 自动定位 binary，Go/Python 通用），每个系统是一份 api-cli 清单（spec）。
- **知识 = platforms/ 资料**：系统目录/实体映射/对象关系/流程模板/格式包，全部可替换。
- **公共开发知识优先读取**：涉及 EasyOps 套件、插件、脚本的开发、调试、打包、导入、升级或交付时，先读取 `platforms/<deployment>/development/docs/common/README.md` 及相关公共文档，再读取 `cmdb-kits/` 或 `monitor-kits/` 类型专属知识；不得只凭历史对话或临时文件复用经验。
- **公共知识维护规则**：一条经验若适用于两个及以上套件类型，归档到 `development/docs/common/`；仅适用于 CMDB 或监控的知识分别归档到对应目录；稳定 schema 放 `formats/`；成品包只放 `hub/`，Hub 禁止半成品、tests、缓存、构建材料和临时文件，但允许归档已经验证、可运行、可复用的完整脚本源码。仍在开发中的源码留在 `development/`；开发脚本完成验收后可复制/迁移到 `hub/scripts/`，可同时提供源码目录和 tar.gz/zip 包，并更新 `hub/INDEX.yaml`；后续修复必须先验证，再更新 Hub 成品版本。完成交付或修复后必须更新对应索引，避免公共规则只存在于某个套件目录。
- **知识一致性门禁**：更新平台知识前，先用关键词检索 skill、`platforms/<deployment>/`、格式规范、套件文档、测试和 Hub 索引，列出仍会被检索到的过期或相悖结论；除用户已明确确认的本次决策外，必须先向用户展示冲突并获得允许。用户确认清理后，同一提交内更新所有当前权威位置并运行回归；不得只追加新说法、不得留下多个当前口径，也不得把关键规则依赖 agent memory。版本历史只保留事实摘要，不得作为当前规则覆盖最新契约。
- **部署根（platforms/auth/env 归一）**：三者默认归一到 `$PWD/.api-orchestrator`——**随调用时 cwd 走**；想固定则在 shell rc 里 `export API_CLI_DEPLOYMENT_ROOT=/abs/path`。**部署根不存在则停下引导用户初始化，禁止读 skill 自带 platforms/demo（开发样例，非运行时数据）。** 部署根里按「系统 / 环境 / 用户」三个维度放配置（见下文专节），选哪个由 `scripts/run.sh` 统一解析；读取规则详见 orchestration.md「步骤 0」。

## 调度决策树（拿到需求先走这个）

```
需求进来
│
├─[0] 环境就绪检查（强制硬门禁，无 fallback）
│      先跑 scripts/run.sh env（用户点名了环境 / 用户就加前缀 API_CLI_ENV=<环境> / API_CLI_USER=<用户>）：
│        · 当前环境与用户、环境文件、凭证目录里有哪些凭证、可用环境
│        · exit 0 = 就绪（环境文件在）；exit 1 = 未就绪（点名了没配置的环境，或部署根没初始化）
│      ├─ 就绪 → 继续 [1]（用户没点名环境就用默认环境；回答里注明所用环境，写操作的确认里写明目标环境）
│      └─ 未就绪 → 停下，打印「需初始化部署根」+ 下面命令，问用户：
│            mkdir -p $PWD/.api-orchestrator/{platforms,auth.d,env.d}
│            # 新增环境 / 用户、各文件怎么写：references/onboarding.md「多环境 / 多用户」
│      禁止用 skill 自带 platforms/demo 兜底；禁止替用户换一个「差不多」的环境
│
├─[1] 是"接入新系统/加能力域"吗？
│      是 → onboarding 模式（见 references/onboarding.md）—— 从输入生成 platforms 资料
│      否 ↓
│
├─[2] 识别意图 + 复杂度——【读取纪律：先读 systems.yaml 的 capabilities 粗筛可达性 → 命中 verb 后按需读 spec/objects 段（grep+offset，禁 Read 全文）；详见 orchestration.md「读取纪律」】
│      · 读查询（单系统、单步）           → 直通挡
│      · 写操作（单系统、1-2 步）          → 确认挡
│      · 跨系统/多步/build/change/插件     → 规划挡
│      · 涉及开发/交付套件/脚本/工具成品 → 规划挡 + 开工前先查 hub 商店（见 references/hub.md）
│
└─[3] 按挡位走（详见 references/orchestration.md）
       · 直通挡：查 systems.yaml → 调 api-cli → 后处理 → 答
       · 确认挡：查资料 → (search) → 展示确认 → 写 → 答（建/改类补完结交付）
       · 规划挡：解析需求 → 查 entities/objects/flows → 生成 plan → 确认 → 分步执行 → 接线 → 校验 → (失败)回滚
       · 完结交付（建/改/开发类默认收尾）：前端验收 URL + 离线交付物（{类别}_{名称}_{版本}.{ext}，
         含导入说明）+ 导入方式提示 + tmp 双落盘（版本化副本 + .sha256，与 hub 包字节一致）
         ——见 references/hub.md「完结交付」；纯查询/删除不触发
```

### 步 0 详解：环境就绪门禁（防 LLM 猜环境拼凑）

环境未就绪时，**禁止三种降级行为**（实测踩坑）：
- ❌ 读 `systems.yaml` 的 `env:` 段当运行时值用——env: 段是变量契约（值已置空），端口事实在 `runtime.ports`。
- ❌ 用原 home 目录位置（`$HOME` 下的 `.api-cli/`）旧位置——已废弃，密钥/env 统一走部署根。
- ❌ 自行 `export EASYOPS_*=默认值` 凑数——IP/org/user 是部署时才知道的环境配置，不能猜。
- ❌ 点名的环境没配置，就换一个地址相近 / org 相同的环境顶上——问用户。
- ✅ 唯一正确动作：停下，打印缺失项 + 指向 `references/onboarding.md`「初始化部署根」「多环境 / 多用户」，问用户。

就绪语义（`scripts/run.sh env` 逐项给出，规则实现也在 run.sh）：
- **部署根在**：`$PWD/.api-orchestrator/` 必须存在。不存在 = 缺失，不许 fallback skill 自带 platforms/demo（那是开发样例，非运行时数据）。
- **环境文件在**：`env.d/<环境>.env`。这是硬门禁——run.sh 缺它直接停，不会带空地址、空租户去调接口。
- **凭证按实际有的用**：`auth.d/<环境>/<用户>/` 下有哪些 `*.yaml` 就有哪些凭证；清单里 `auth: <名>` 的接入面需要 `<名>.yaml`，
  没有就不可用（`auth: none` 的直连接入面不需要凭证）。要用的凭证不在 → 放凭证或问用户，不借别的环境 / 用户的。

## 多系统 / 多环境 / 多用户（配置都在部署根，不进 skill、不进 git）

| 维度 | 是什么 | 放哪 | 怎么选 |
|---|---|---|---|
| **系统** | 一类外部系统及其接入资料 | `platforms/<系统>/`（下文「资料」；早期文档里叫 deployment） | 调用时 `--spec $PLATFORMS_ROOT/<系统>/…`；变量名按系统加前缀 |
| **环境** | 各系统的一套目标实例（地址、租户） | `env.d/<环境>.env`（非密） | `API_CLI_ENV=<环境>`；不设 = 默认环境 |
| **用户** | 环境里的一个账号：凭证 + 可选的身份变量 | `auth.d/<环境>/<用户>/`；可选 `env.d/<环境>.users/<用户>.env` | `API_CLI_USER=<用户>`；不设 = `default` |

- **环境**：`API_CLI_ENV` > `API_CLI_DEPLOYMENT`（旧变量，同义） > `env.d/current`（默认环境指针） > `demo`。
  改默认环境：`scripts/run.sh env --use <环境>`（共用这个部署根的会话都会跟着切，切换前先跟用户确认）。
- **用户**：默认用户是名为 `default` 的目录。换身份（如换 `user` 头）= 建用户目录 + 覆盖文件，用 `API_CLI_USER` 选（比临时 env 文件省事，两种做法见 onboarding.md）。
- **不串环境**：选了非 demo 环境或点名了用户，凭证目录固定为 `auth.d/<环境>/<用户>`，不沿用别的目录。
- **兼容旧单环境布局**：环境名 `demo` 且 `auth.d/demo/<用户>/` 不存在时，凭证取 `auth.d/` 顶层。
- **目前只有 easyops 一个系统**；新增环境 / 用户 / 系统的做法见 `references/onboarding.md`「多环境 / 多用户」。

## 资料（platforms/，可替换）

查 `$PLATFORMS_ROOT/<系统>/…`（有哪些系统看 `scripts/run.sh env` 输出的「平台资料」行，按实际列出的目录名用，不要猜；PLATFORMS_ROOT 解析见 orchestration.md「步骤 0」）：
- `systems.yaml` — 接入的系统 + 各自 api-cli spec 路径 + 流程格式声明
- `entities.yaml` — 跨系统实体映射（字段锚 + 转换）
- `objects.yaml` — 对象关系 + 副作用规则
- `flows/` — 流程模板（build 用）
- `formats/<fmt>/` — 格式包（BPMN/插件 等，跨部署复用）

资料 schema 详见 `references/asset-schema.md`（通用约定，零系统知识——适用于任何外接系统）。

## 执行

统一执行入口 `scripts/run.sh`（读 manifest.sh 自动定位 binary，skill 不感知环境）：
```bash
scripts/run.sh --spec <spec-path> <resource> <verb> [args] [--print-curl|--dry-run]
# 例：scripts/run.sh --spec $PLATFORMS_ROOT/<系统>/<system>.yaml <resource> <verb> --print-curl
#     （PLATFORMS_ROOT 见 orchestration.md「步骤 0」；run.sh 已 export API_CLI_PLATFORMS_DIR）
# 选环境 / 用户：命令前加 API_CLI_ENV=<环境> / API_CLI_USER=<用户>（规则见上「多系统 / 多环境 / 多用户」）
#     例：API_CLI_ENV=172.30.0.232 scripts/run.sh --spec $PLATFORMS_ROOT/easyops/easyops-cmdb.yaml \
#           object_model list --q 主机 --endpoint openapi
# 子命令：scripts/run.sh env（核对环境）、env -h（全部用法）
```
`scripts/run.sh` 读 `manifest.sh` 获取 binary name，按序查找：① `bin/<name>`（预编译，零环境依赖）→ ② PATH → ③ go build（开发态）。通用模板，Go/Python skill 共用。

分发打包：`scripts/pack-go.sh --skill <name> --target <os/arch> [--dist]` 读 manifest 编译到 `bin/` + 可选打 tar.gz。**无 setup**——Go 预编译二进制随 skill 打包，不需要安装 runtime、不配 PATH、不要 go。

**安全调用**：读操作直接调；写操作先展示影响面（要建/改/删什么、在哪个环境），用户确认后执行。`--print-curl`/`--dry-run` 是排查工具（首次用某 verb / 请求报错时用），非常规步骤——真正的安全来自确认，不是预览 curl。

**调用姿势（防污染）**：`scripts/run.sh` 用**绝对路径**调，cwd 保持用户工作目录——勿 `cd` 进 skill 再用相对路径，否则临时产物会写进 skill 目录（见「关键纪律」状态持久化）。body 优先用 `--body '<json>'`（inline，api-cli UX 改造后支持，零落盘），其次进程替换 `--body-file <(printf '%s' '<json>')`，避免任何临时文件。

**api-cli UX 改造后行为要点**（2026-08-11，`worktree-api-cli-ux` 落地）。
当前 `bin/api-cli` 已是该版本（`go build` 自 `projects/api-cli`）——下列行为均已生效：
- **错误默认人类可读到 stderr**（`error: <code>: <msg>`）——`--q` 等未知 flag 不再静默，会清晰报错。`--format=json` 时错误输出 JSON。
- **分页 total 在 stderr**（`{"_meta":{"total":N}}`），stdout 仍是纯 NDJSON（读 stdout 的脚本不受影响；要 total 读 stderr）。⚠️ 空结果（total=0）时 stderr 无输出、stdout 也空——total 绑定首条 item，无 item 即不输出；此时 **exit 0 即代表 0 条**（错误走 exit≠0 且可读），计数配方见 `systems.yaml` 中声明了 `common_models` 的 system 段（`count_recipe`）。
- **`--all` 触顶 exit 4**（硬上限 10000 条/1000 页，结果可能不完整，stderr 有 warning）。
- **`--print-curl` 默认遮蔽 auth**（Cookie/Authorization 显示 `<redacted>`，加 `--reveal-auth` 显真值）；curl 现含 Host/Content-Type/query（完整可复现）。
- **`--help` 列 path/query/body 参数分类**（不再只列 global flag）。

## 模式与写保护（防 platforms 污染）

skill 两种模式，决定能否写 `platforms/`：

| 模式 | 触发 | platforms/ | 用途 |
|---|---|---|---|
| **orchestration**（默认）| `/api-orchestrator`（不带 onboarding）| **只读** | 自然语言 → 编排执行；非专业人员 |
| **onboarding** | `/api-orchestrator onboarding <input>` | **可写** | 接入/更新资料；开发者 |

**写保护纪律**：
- **orchestration 模式下 platforms/ 只读**：禁止 Write/Edit platforms 任何文件、禁止跑 onboarding 流程。只读 systems/objects/entities/flows 做编排，写只发生在远端系统 API（且写操作必确认）。
- **onboarding 模式才写 platforms**：且必须 ① 过输入门禁（契约/文档/源码 ≥1）、② 改完跑 lint（0 ERR）。详见 `references/onboarding.md`。
- **部署根位置明确化**：onboarding 写 platforms 前，先 echo 确认 `API_CLI_PLATFORMS_DIR` 解析到的**绝对路径**；部署根不存在则**停下打印路径问用户**（见 onboarding.md「首写门禁」），禁止隐式 mkdir 到意外 cwd。
- **分发加固**：`pack-go.sh --skill <name> --target <os/arch> --dist` 读 manifest 编译到 bin/ + 打 tar.gz → 随 skill 分发。零 setup——Go 预编译二进制随包走，不需要安装 runtime。onboarding 改 platforms 前先 `chmod -R u+w`，改完锁回。
- **hub 回流口径**：规划挡"开发交付场景"（产物为可导入/可部署成品）视为开发态延伸——交付时自动回流 `platforms/<dep>/hub/`（落文件 + 更新 INDEX.yaml + 立即 commit），不算违反 orchestration 只读纪律；纯查询编排仍禁写 hub。机制详见 `references/hub.md`。

## 关键纪律

- **不硬编码任何系统/格式**：所有"调什么/字段怎么接/怎么校验"查 platforms 资料。
- **写操作/复杂操作必确认**：展示 plan 或影响面，用户确认后执行。
- **状态持久化（tmp 落点纪律）**：复杂编排的中间产物跨 bash 步传递时——① **优先不落盘**：body 用进程替换喂 `--body-file <(printf '%s' '<json>')`，能用内联/stdin 就不写文件；② **必须落盘时**写到**项目根 `tmp/<task>/`**（即 `$PWD/tmp/`，对齐 AGENTS.md「skill 产物默认放 tmp/」；不存在则 mkdir，gitignore 已覆盖不入库）或 `mktemp -d`，**严禁写 skill 目录**——勿 `cd` 进 skill 再用相对 `tmp/`，那会把运行时垃圾写进分发物，且顶层 `.gitignore` 的 `tmp/` 会让 git 静默、污染隐形。**勿写部署根 `.api-orchestrator/`**——那里只放知识/密钥/配置，不放临时产物（2026-08-17 起 tmp 与部署根解耦）。
- **部署根内目录隔离**：`$PWD/.api-orchestrator/` 下只允许 3 类内容——`platforms/`（领域知识）、`auth.d/`（密钥）、`env.d/`（非密配置）。`auth.d/` 与 `env.d/` 内部按「环境 / 用户」分目录（见上「多系统 / 多环境 / 多用户」）。禁止交叉写入（如把密钥写进 platforms 或 env.d、把 tmp 产物写进 auth.d）；编排中间产物一律走项目根 `tmp/`，不进部署根。
- **失败回滚**：记录已执行步骤，失败时反向调 remove/delete。
- **platforms 只读（orchestration 模式）**：非 onboarding 不得 Write/Edit platforms 文件（防资料污染）；onboarding 改完必 lint。
- **onboarding 输入门禁**：契约 / API 文档 / 后端源码至少一个才开工；缺则停下问用户（详见 `references/onboarding.md` 步 1）。
- **产物用 lint 自检**：onboarding 或更新 platforms 后跑 `scripts/lint-platforms.py <deployment>`，**0 ERR 才合格**（校验 schema + 引用闭合；详见 onboarding.md 步 7）。
- **开发前查 hub、成品回流 hub**：涉及套件/脚本/工具开发的需求，规划挡开工前先读 `hub/INDEX.yaml` 查重（命中→复用/改造，未命中→开发后回流）；成品交付时落 `hub/<category>/` + 登记 INDEX（含 history 变更行）。详见 `references/hub.md`。
- **完结交付四件套（建/改/开发类默认收尾）**：① 前端验收 URL（systems.yaml `acceptance_urls` 模板填实际 id）② 离线交付物（中文三段式命名 `{类别}_{名称}_{版本}.{ext}`，包内附导入说明）③ 导入方式提示 ④ **tmp 双落盘**（`tmp/{类别}_{名称}_{版本}.{ext}` 版本化副本 + `.sha256`，用 `cp` 复制 hub 包并用 sha256 核对一致——hub 内是无版本名，tmp 是用户直达下载位，不可漏）。onboarding 录新域时必须提供 acceptance_urls + 导出说明（纯后端域可显式豁免），否则编排完结交不出。详见 `references/hub.md`「完结交付」+ `references/onboarding.md` 步 7。
