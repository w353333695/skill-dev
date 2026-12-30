# onboarding.md —— 接入新系统 / 录入 platforms

> onboarding 的目标：把「系统资料」（契约/抓包/源码/场景）整理录入 **`$PLATFORMS_ROOT/<deployment>/`**（PLATFORMS_ROOT 解析见 orchestration.md「步骤 0」；符合 `asset-schema.md`），让 skill + platforms 能分发到**任意系统、任意 LLM**，读资料即能编排用户需求。**首次接入须先初始化部署根（见下「初始化部署根」）。**
>
> 本文件是 skill 本体，**零系统耦合**——流程通用；完整实战范例见 `platforms/demo/`（一个配置管理系统的 onboarding 产物，含全部坑）。

---

## 证据纪律（防臆测，最高优先——适用全程）

> 实战教训：itsm 表单 onboarding 时，把 `options.extraProps`（Go 端 `map[string]interface{}`）的字段内容、`displayCondition` 表达式语法**凭字段名/直觉臆测**写进 platforms，结果前端渲染崩、条件显示不生效，用户多次推回后才靠深挖 `testdata/definition.json` 纠正。根因不是检索深度，是没守下面三条——**onboarding 全程、所有步骤适用**。

1. **动态/透传字段的权威源是「真实样例」，不是 Go struct、更不是字段名**。
   - 凡字段在源码里是 `map[string]interface{}` / `interface{}` / `string`(JSON blob) 等弱类型（后端透传不解析），其【字段 schema】Go struct 看不到——权威源是：① 仓库 `testdata/` 的真实样例；② `get` 一个现成实例/记录捕获；③ 前端 designer 生成的产物。
   - 不许从字段名推断结构（反例：见 `foreignObjectId` 就猜填模型 id、见 `name` 就猜是默认显示字段——itsm 实测两者都错）。
   - 实操：派子代理时明确要求「扫 testdata 抽该字段每类型真实值」；没 testdata 就 get 现成实例；都没有→走规则 3。

2. **「前端解释型内容」的 e2e ≠ save 返回 200**。
   - 后端透传、前端解释的 blob（如 formDefinition / businessRules / 模板字符串 / 自定义 DSL），后端【不校验结构】——save/update 返回 code=0 只表「存下了」，**不代表前端能渲染/逻辑能跑**。把 API 200 当「配置正确」是假阳性。
   - 这类内容的正确性必须：① 前端渲染/执行验证（用户看或截图）；或 ② 从 designer / 现成实例捕获的【已知能跑】结构仿写。
   - 实操：e2e 报告对这类内容明确标「API 已落库，前端渲染待验证」，别默认成功。

3. **无证据不臆测——查不到就标 gap，不许编**。
   - 某字段/语法/枚举值查不到权威源时，写「未知—待捕获（建议 designer 配置后 get 回流）」，**不许**凭「看起来合理」编一个（反例：编 `field 含 value` 这种不存在的表达式语法）。
   - gap 标注也是有效产出——它告诉下一个 LLM/用户这里缺证据，比错误信息危害小得多。
   - 实操：写 platforms 时自检「这条有 file:line / 真实样例 / 实测证据吗？」没有就降级为 gap 标注，并记到对应文件的 constraints / api_behavior 里。

4. **platforms/ 知识必须自包含——不引用 platforms/ 以外的文件**。
   - `platforms/<deployment>/` 是唯一真相来源，换环境/换 LLM 只读这些文件。引用外部文件（尤其 `tmp/` 临时文件、`knowledge/modules/` 等）= 知识依赖了随时会删的东西，分发即断。
   - `source:` 字段（如 `data/sources/backend/.../*.go:line`）仅标**溯源**（这条知识从哪段源码归纳的），不是「详见此处获取知识」——知识必须**内联**在 platforms 文件里。
   - 发现自己写「详见 tmp/xxx.md」「参考 knowledge/modules/xxx」时 → **停**，把那个文件里的关键知识提取内联到 platforms 对应文件，然后删掉引用。
   - ⚠️**范围限定**：「内联」只针对**禁止依赖 platforms 外部文件**（tmp/knowledge/源码副本）。platforms **内部**文件之间**不**内联——遵守 asset-schema.md 设计原则④「单一真相源（文件间）」：同一规则全文只写在一处权威文件，其余用指针（如 `见 objects.yaml#X.side_effects`）。两者方向不同：对外拒绝指针（怕断），对内强制指针（防散落/防改漏）。
   - 实操：onboarding 完成时 grep `platforms/` 目录，确认零 `tmp/` 引用、零 `详见/参见/参考 + 外部路径`；`source:` 和 YAML 头注释里的 `data/` 路径是溯源 OK 的（不是知识依赖）。

---

## 探索完成度标尺（防「够用就行」，客观判据）

> 「探索够不够」不能靠 LLM 主观感觉——默认感觉偏「够了」。改用可枚举的**知识维度**，逐项扫过才算完。这是对「证据纪律」的操作化：证据纪律说「不许臆测」，本标尺说「什么叫探索完了」。
>
> ⚠️ **与技术栈 / 输入形态解耦**：onboarding 可接入任意平台，输入可能是契约（OpenAPI/EAML）、抓包、接口文档、或后端源码（Go/Java/Python…任意语言）。本标尺按「要接哪些知识」立维度，**不假设一定是 Go 后端或有源码**——每个维度的「证据来源」随输入形态选（下表只是举例）。

要接进 platforms 的知识无非四类，每类都要从「权威来源」拿到证据：

| 知识维度 | 有源码时的证据来源（举例，任意后端语言） | 无源码（契约/文档/抓包）时的证据来源 |
|---|---|---|
| ① 端点面 | 路由注册处（Web 框架路由，如 gin/echo 的 `.GET/.POST`、路由表） | 契约 path、接口文档、抓包（HAR/curl） |
| ② 字段结构 | 契约引用的 model/struct 定义（字段 + tag + 校验规则） | 契约 schema、在线 API schema、实测响应结构 |
| ③ 值域（enum/正则/默认） | 枚举全量源（fixtures/testdata/枚举接口/常量定义） | 契约 enum、文档取值表、实测枚举值 |
| ④ 行为/副作用 | 校验/业务逻辑（validator/service/中间件的运行时检查） | 文档行为说明、实测（e2e） |

**每个维度只允许三种状态**，探索汇报时逐项标注：

| 状态 | 含义 | 处置 |
|---|---|---|
| 已覆盖 | 有证据（file:line / 契约字段 / 文档 / 真实样例 / 实测） | 可直接进 platforms |
| gap | 查过、确实查不到 | 标「未知—待捕获」，是有效产出 |
| 漏查 | 还没查 | **不许进 platforms**——要么回炉查，要么改判 gap |

**核心禁令**：探索结束不许存在「既没覆盖、也没标 gap、也没列漏查」的静默项——那是「够用就行」的藏身处。把「漏查」误当「已确认」或「gap」，是臆测的根因。

> 有源码时四个维度全开；只有契约/文档时，①②③ 的证据退化到「契约/文档本身 + 实测补缺」——**契约/文档没写的就标 gap，别假设「有源码可查」去脑补一个来源**。

---

## 1. 输入启动包（引导用户按最佳实践提供）

onboarding 的速度和质量取决于输入完整度。**开工前按此清单核对，缺什么先问用户要什么**——不要在缺关键输入时硬猜。

### 必提供（缺一不开工）

| # | 输入 | 为什么需要 | 形式 |
|---|---|---|---|
| 1 | **API 真相来源**（至少一种）| 端点/method/请求/响应的权威定义 | OpenAPI/Swagger、EAML/契约 JSON、抓包（HAR/curl）、接口文档 URL |
| 2 | **鉴权凭证 + 用法** | 真调验证必备 | cookie/token/AK-SK；哪个 header 或 cookie 字段承载 |
| 3 | **有效账号（有写权限）** | 写路径 e2e 验证 | 管理员级账号标识 |
| 4 | **e2e 场景** | 编排覆盖的标尺 | 3-5 条自然语言「我想能做什么」（含查/建/改/删）|

### 强推荐（大幅提速提质，缺失会踩坑）

| # | 输入 | 为什么 |
|---|---|---|
| 5 | **后端源码位置** | 契约常不完整——源码补全缺失端点 + 拿到**权威结构体/校验规则**（契约里的字段类型常是弱描述）|
| 6 | **测试环境 / 隔离租户** | 写路径要落库验证，**绝不能动生产/系统自带数据**。要一个可写的测试空间（org/namespace/project）|
| 7 | **验收方式** | 确认编排结果可见（步 7 交付能力门禁的输入） | 前端 URL、校验命令、或查询语句 |

### 可选（增量更新 / 特殊约束）

| # | 输入 | 场景 |
|---|---|---|
| 8 | 已有 platforms 资料 | 更新而非新建（先读现状，按 schema 增量）|
| 9 | 特殊约束 | 多租户隔离、命名空间约定、权限模型、声明式语义（upsert？）|

> **输入引导话术**：用户若只甩一句「接入 X 系统」，用上表反问——尤其 1/2/3/6（API 来源、凭证、有效账号、测试空间）缺了就停下来问，别空跑。

---

## 2. onboarding 流程（7 步）

> **实战补充**：每步的操作清单、产物范例、踩坑 checklist 见 `references/onboarding-playbook.md`（从 collector_plugin_service 接入提炼，发起新模块接入时配合本文件用）。

对应 SKILL.md 决策树 [1]。每步产出可校验。

### 步 1：核对输入 + 门禁 + 识别系统形态
- **硬门禁（缺则停下问，不开工）**：API 真相来源——契约 / API 文档 / 后端源码，**至少一个**。三者皆无从知道端点/字段，直接拒跑，向用户索要。
- **软门禁（缺则 warn，能录资料但 e2e 闭环不了）**：凭证、有效账号、测试空间、e2e 场景。缺凭证/测试空间 → 可完成步 1-5（录资料），步 6（e2e 真调）做不了。
- **单一来源提醒**：只有契约/文档（无源码）时，warn「端点/副作用可能漏，有源码最佳」。
- 识别形态：契约格式（OpenAPI? EAML? 抓包?）、鉴权模型（cookie? token? AK/SK? 是否多租户?）、数据模型（CRUD? 声明式 upsert?）。

### 步 2：理解 API 面（契约 → 端点表）
- 从契约抽：每个端点的 method/path/请求体/响应。
- **关键意识：契约常不完整**。把场景需要、契约没有的端点列出来（典型：delete/get-detail），留到步 3 用源码补。
- **产出「契约对象/端点清单」**：这是步 3 结束后的逐项核对基准——对照它判断每个端点/字段是「已覆盖」「gap」「漏查」。清单本身也是步 4 写 api-cli 清单的骨架。

### 步 3：探源码补全 + 拿权威结构（若有源码）
- **补端点**：找路由注册（gin/echo/http router `.GET/.POST/...` 或路由表），补全契约缺的端点。
- **权威结构体**：找契约里引用的模型（如 `<ModelType>[]`）的 Go/源码定义——拿到**全部字段 + json tag + 校验 tag**（required/regex/enum），比契约的字段描述准。
- **校验/约束**：找 validator + service 层的运行时检查（重复、依赖、副作用）。
- **枚举/变量语法优先找集中源**：先找 `fixtures/`（如 notify_policy 的 `rawSetting` 全量枚举）、testdata、枚举接口（route.go 里的 `ListEnums`/`GetXxxEnums`）——这些是值空间的权威全量源，比 grep 字面量散点全。找不到再 grep validator 正则 + service switch case。
- 派 `Explore` 子代理大面积扫，要结论 + `file:line` 引证，别 dump 全文。
- ⚠️**这一步不可跳**：步 7 的 lint 门禁会校验每个 object 块有 `source:`（file:line / 枚举接口 / 契约）。跳了步 3 → 没 source → lint ERR → 产物不合格。不止步于契约描述 + 1~2 个样例值——那是「没查」不是「gap」，gap 是查过源码后仍无约束才标。
- ⚠️**load-bearing 真相别托付给 background agent**：本步的结论会被后续步骤依赖（写 spec/objects），用 inline bounded grep 查、查完立即内联进 platforms + commit——session 退出会 kill background agent，已提交到 platforms 的事实不丢。

#### 探索汇报硬约束（防 agent「够用就行」）

派 Explore 子代理时，要求它返回**三档结论 + 证据表**，禁止自由文本结论（自由文本里「推测」会被 LLM 当「实锤」采信）：

```yaml
findings:
  - claim: <结论句，一句一个>
    verdict: 实锤 | 推测 | 未查      # 强制三档，禁止只有「看起来对」的口气
    evidence: <file:line / 真实样例 / 实测，未查则留空>
uncovered:                            # 强制输出「我覆盖到了什么 / 没覆盖到什么」
  - <契约端点或字段，本 agent 没定位到的>
```

**采纳纪律（关键，否则三档白标）**：
- `实锤` → 可直接写进 platforms，但要保留 `evidence` 作为 `source`。
- `推测` → **禁止写进 platforms**。回炉再查（换搜索角度/读源码/实测），查不到改判 gap；查实了升级为实锤。
- `未查` → 列入 `uncovered`，汇总后统一判：要么回炉补查，要么显式标 gap。
- 多个 agent 结论冲突时，以「能给出 file:line / 实测」的那个为准；都无证据 → 标 gap，不投票选多数。

> 为什么非这样不可：LLM 默认倾向「搜到几处 → 觉得够了 → 采信」。三档表把「推测」从结论里剥出来，`uncovered` 把「没搜到」显式列出来——两者都不许静默溜进 platforms。

#### 漏查 vs gap 检查点（步 3 结束必过，防「漏查当 gap」）

对照步 2 的「契约对象/端点清单」+ 四个知识维度（端点面/字段结构/值域/行为副作用），逐项核对：

- 每个端点/字段/枚举值域，**都有权威证据了吗？**
- 没有的 → 分清楚是「**查过查不到**」（= gap，标「未知—待捕获」）还是「**还没查**」（= 漏查，回炉）。
- **漏查不许进产出**；只有 gap 才允许「标了不查」。
- 自检：四维度每一项的状态都在「已覆盖 / gap / 漏查」三态里显式落位，无「静默未提」项 → 才算探索完。

> 「够用就行」的本质就是把漏查静默当成了已确认；这个检查点逼它显式暴露。

### 步 4：写 api-cli 清单（`<system>.yaml`）
- 按 api-cli spec 格式（见 api-cli USAGE）：`service/endpoints` + `resources/<resource>/operations`。
- 写作纪律（踩过的坑，见 api-cli USAGE「清单编写要点」）：
  - **无 `$ref`**——body/response schema 全部**内联**；多 operation 共用结构只能重复。
  - **`required` 双义**——`params.required` 是 bool；schema 的 `required` 是 `[]string`（父列必填子字段名）。在 schema 属性上写 `required: true` 会解析报错。
  - **资源级 `path:` 一律留空 `""`，完整 path 只在 operation 级写**——api-cli 会把 resource.path 和 operation.path **拼接**，资源级非空 + 操作级写完整路径 = URL 双倍（实测 `/metric-groups/api/v1/inspection/.../metric-groups` → 404）。无论路由 disparate 还是统一，资源级都留空，统一在每 operation 写完整路径。修复/自查：`explain R V` 的 path 字段应只有一份完整路径；`R V --dry-run` 的 URL 不含重复段。
  - **每个 resource/operation 写 `description`**——它进 MCP tool description，决定 LLM 抉择准不准。
  - **`description` 里出现「冒号+空格」必须用块标量**（2026-12-23 接入权限中心时踩到）：报错原文（`…不匹配: [传入]…`）、`filters: '[{}]'` 这类示例、`key: value` 形式的说明都带「: 」，写在裸标量里会让**整份清单**解析失败——api-cli 报 `YAML 解析失败: … mapping values are not allowed in this context`，该系统全部命令不可用；lint 不带 `--api-cli` 时发现不了。写法：`description: |-` 后换行缩进。改完清单立刻用 `--help` 或 lint 的 `--api-cli` 复核。
  - **二进制（文件上传/下载）用声明式三字段，别写 `type: file`**（踩坑：`type:file` api-cli 不认 → 走 JSON decode 损坏字节，误判「不支持二进制」）：
    - 上传：operation `content_type: multipart-form-data` + `params.<name>: { in: formData, format: binary }` → CLI 自动生成 `--<name> @路径` flag（如 `--file @pkg.tar.gz`）
    - 下载：operation `response: { format: binary }` → CLI 用 `-o/--output <path>` 字节直写落盘
    - 范例见 `projects/api-cli/examples/binary.yaml`，完整说明 `projects/api-cli/docs/USAGE.md` §文件上传/下载。
  - **`pagination.page_in: body` 的「到底」判据是清单里的 `size`，不是请求体的 `page_size`**（2026-12-15 接入 alert_service 时实测；实现 `projects/api-cli/internal/paging/engine.go:151-160`）：分页器只递增 body 里的 `page`、不补默认值，本页条数 `< size` 即停。`size` 写 50 而调用方 `--body` 里传 `page_size: 1` 时，`--all` 取完第一页就**静默结束（exit 0、无告警）**。写法：`size: 1`（空页才停，请求体 `page_size` 取任意值都能拉全，代价是末尾多一次空页请求），并在 operation 的 `description` 里写明「body 必须带 `page: 1`」。验证翻页：`--all --body '{"page":1,"page_size":1,…}'` 的行数应等于 stderr 的 `_meta.total`。
- 验证：`scripts/run.sh --spec X --help`（resource/verb 渲染）+ `scripts/run.sh --spec X explain R V`（schema 透传）+ `scripts/run.sh --spec X R V --dry-run`（URL/body 构造）。**二进制额外自查**：上传端点 `--help` 应出现 `--file`（或声明的 formData flag）；下载端点 `--dry-run` 后真调，落盘文件 `file` 命令应认出真实类型（非 `data`/JSON）。

### 步 5：录入 platforms（按 asset-schema 归位）
知识分文件，**别堆 README**：

| 知识 | 归位 |
|---|---|
| 接入面/鉴权/端口/租户/用户/环境变量 | `systems.yaml`（endpoints + `runtime:` 段）|
| 对象结构/字段/关系/约束/**操作副作用**/**接口行为** | `objects.yaml`（`fields`/`relations`/`constraints`/`side_effects`/`api_behavior`）|
| 主键/关键字段格式 + 跨实体、跨 step 接力 | `entities.yaml`（`anchor`/`transitions`）|
| build/change 端到端步骤 | `flows/*.yaml`（`steps`/`dataflow`/`rollback`）|
| 命令树 + body schema | `<system>.yaml`（api-cli 清单）|
| 资料地图导航 | `README.md`（**只索引，不承载知识**）|

> 副作用规则（upsert、删除依赖、级联、分页格式、必填 query）是**真相来源核心**——这些最容易被契约漏掉、最值得记进 `objects.yaml.side_effects`。

> **值域断言纪律**：`enum` / `pattern` / `ref` / 非平凡 `default` 是**值空间断言**，最容易被字段名/直觉臆测（反例：`foreignObjectId` 猜填模型 id）。写这些时自问「这个值空间有 file:line / 真实样例 / 实测证据吗？」没有 → 降级标 gap，别凭「看起来合理」编。若某 field 的值域来源与 object 的 `source:` 不同（如枚举来自 fixture 文件、而 object 结构来自 struct），在该 field 上补 `source:` 覆盖 object 级（asset-schema 支持 field 级 source，覆盖而非重复）。

### 步 6：e2e 真调验证（阶梯式，踩坑即时回流）
1. **连通 + 鉴权**：一个只读 GET 真调。失败先查鉴权（凭证？额外 header？租户/用户？）。
2. **读路径**：list/detail/search 真调，确认返回结构（wrapper? 流式 NDJSON? 字段?）。
3. **写路径**（用户授权 + 测试空间）：预检 → 建 → 改 → 删（清理）。每个失败都回溯源码/问用户，**坑即时写进 objects.yaml/systems.yaml**。
- 读通了再写；写要在可丢弃的测试空间，全程可回滚。
- ⚠️ **e2e 必须全走 scripts/run.sh（api-cli），禁用 curl**。curl 绕过清单验证，等于没验证 manifest 能用——onboarding 的核心产出（api-cli 清单）未经 api-cli 自身验证，交付即断。正确做法：`scripts/run.sh --spec <spec> <resource> <verb> [args]`，每个 e2e 场景逐条走 api-cli 命令树。

### 步 7：交付 + 自检
- **跑 lint**：`scripts/lint-platforms.py <deployment>`——校验 platforms 符合 asset-schema + 引用闭合（spec 文件存在 / api 指向 resource / ref 指向 object / flows 的 op 在 spec verbs 里）+ **source 证据门禁**（每个有 `api:` 的 object 必须有非空 `source:`，防步 3 被跳）。**0 ERR 才算产物合格**；WARN 逐条确认是否可接受。可加 `--api-cli <bin>` 额外校验 spec 能被 api-cli 解析。
  - 参数口径（2026-12-23 两次传错后确认）：`--base` 给 **platforms 根目录**（脚本自己再拼部署名；给成 `…/platforms/<部署>` 会报「部署目录不存在」）；`--api-cli` 给仓库里的多平台二进制（如 `<skill>/bin/api-cli-linux-amd64`），`bin/api-cli` 是本机构建产物，新 worktree 里没有。
  - 在 worktree 里改时先取改动前的基线、改完比 ERR / WARN 集合，以「不新增」为准；复述规则类 WARN 的引号文字会抖，按「文件:行号」归一化后再比。
  - 往 `objects.yaml` / `entities.yaml` 这类既有大文件追加内容时，写盘前校验用「收集重复键、只对本次新增的报错」：一报错就停的严格加载器会被**文件里既有的重复键**卡住（这类遗留问题单独报告给用户，不在本次顺手改）；其余断言照常——既有条目逐项不变、新条目都带 `source:`、整体可解析。
- **成品回流 hub**：本次交付若产出可导入/可部署成品（套件包/脚本/工具），按 `references/hub.md` 回流流程落 `hub/<category>/` + 登记 INDEX.yaml（新商品 history 首行"初版入库"；命名中文三段式 `{类别}_{名称}_{版本}.{ext}`，包内附导入说明）。
- README 作资料地图索引（指向各文件）。
- e2e 场景逐条标注用哪个 resource.verb（覆盖标尺）。
- **交付能力门禁（acceptance_urls + 导出说明，二者必录）**：编排完结时要交付「前端验收 URL + 离线交付物 + 导入方式」等内容（第 4 项 tmp 双落盘是执行期动作，不依赖 onboarding 数据；见 `references/hub.md`「完结交付」），其数据来源在 onboarding 录入——因此每个新接入 system 段**必须**提供：
  1. `acceptance_urls`：前端 URL format 模板（含 `{objectId}`/`{instanceId}` 等占位符）——实测拿到的真实 URL 模板化，不许凭路径规律编。**确无前端页的域**（纯后端服务/插件运行时，如 sso-adapter provider）显式写 `acceptance_urls: none  # 原因：…`，不许静默缺失。
  2. **离线交付物导出说明**：该域产物怎么导出成可导入包（哪个 verb/端点导出、包格式、怎么导入回去）——记在 `runtime` 段（如 `export_recipe`）或对应 flow 的导出步骤。无导出端点的域说明手工打包方式（如实例 search 全量导 JSON）。**实例类数据域优先调研/接入 Excel 导出端点**（人类友好格式是交付默认，参照 `references/hub.md`「交付物格式」；EasyOps CMDB 即 `instance_excel.export`，调研源码 `export_excel` 模块补的 spec）——没有 Excel 端点才算 gap，注明「当前只能 JSON 导出」。
  缺任一项 → onboarding 不算完成（lint WARN 提示），因为后续编排完结交付必然交不出。
- 验收 URL / 校验命令记录在 systems.yaml。
- 提交；坑已回流 platforms（**不进记忆**——platforms 是唯一真相来源；本 skill 的所有知识落在 skill 本体，遵守 AGENTS.md §8 skill 自包含纪律）。

## 初始化部署根（首次配置，一次即可）

首次接入新项目/新部署，建部署根 + 三子目录骨架：

```bash
mkdir -p $PWD/.api-orchestrator/{platforms,auth.d,env.d}
```

（tmp 不在部署根——编排中间产物落项目根 `tmp/`，见 SKILL.md「tmp 落点纪律」。）

然后配第一个环境：一份**环境文件**（非密）+ 一个**凭证目录**（密钥），再设为默认：

```bash
ROOT=$PWD/.api-orchestrator
mkdir -p $ROOT/auth.d/<环境>/default          # <环境> 用 IP 或别名（如 172.30.0.232）；default 是默认用户
cat > $ROOT/env.d/<环境>.env <<'EOF'
# 变量名 = 各系统清单里引用的 ${VAR}（契约见 platforms/<系统>/systems.yaml 的 env 段），按系统加前缀
export <系统>_ORG=<租户>
export <系统>_USER=<用户名>
export <系统>_XXX_URL=http://<地址>:<端口>
EOF
# 凭证：清单里 auth: <名> 的接入面读 <凭证目录>/<名>.yaml（格式是 api-cli 的约定，不改；chmod 600）
#   → $ROOT/auth.d/<环境>/default/<名>.yaml
scripts/run.sh env --use <环境>               # 设为默认环境（写 env.d/current）
API_CLI_ENV=<环境> scripts/run.sh env         # 核对：exit 0 = 就绪；最后真调一个只读接口确认
```

- 环境文件只放业务变量：**不放路径变量**（`API_CLI_DEPLOYMENT_ROOT` 由 run.sh 从 $PWD 推导，自举会死循环），也**不放密钥**。
- 不要凭印象填地址 / 租户 / 用户：拿不准的项先不写，向用户要（清单要的变量没配时 `scripts/run.sh env --spec <清单>` 会列出来）。
- 旧单环境布局（`env.d/demo.env` + 凭证平铺在 `auth.d/` 顶层）继续可用：没有 `env.d/current` 时默认环境就是 `demo`。

## 多环境 / 多用户（部署根里可以并存多套，配置互不覆盖）

三个维度各自的落点（选法见 SKILL.md「多系统 / 多环境 / 多用户」；解析只实现在 `scripts/run.sh` 一处）：

| 维度 | 落点 | 说明 |
|---|---|---|
| 系统 | `platforms/<系统>/` | 接入资料；变量名按系统加前缀，各系统的变量写在同一份环境文件里 |
| 环境 | `env.d/<环境>.env` | 非密：地址、租户、默认用户名等；这个环境里有哪几个系统，就写哪几个系统的变量 |
| 用户 | `auth.d/<环境>/<用户>/<auth 名>.yaml` | 凭证；名为 `default` 的目录是默认用户 |
| | `env.d/<环境>.users/<用户>.env`（可选） | 该用户的非密覆盖，加载在环境文件之后 |

**新增环境**（以现有环境为模板）：

```bash
ROOT=$PWD/.api-orchestrator
cp $ROOT/env.d/<现有环境>.env $ROOT/env.d/<新环境>.env     # 改地址 / 租户 / 用户名，删掉新环境里没有的系统变量
mkdir -p $ROOT/auth.d/<新环境>/default                     # 凭证放这里：<auth 名>.yaml，chmod 600
API_CLI_ENV=<新环境> scripts/run.sh env --spec $ROOT/platforms/<系统>/<system>.yaml   # 看还缺哪些变量
API_CLI_ENV=<新环境> scripts/run.sh --spec <清单> <resource> <verb> …                # 真调一个只读接口确认
```

- 只写验证过的项；拿不准的向用户要。地址、org、用户都是部署时才知道的事实，不能从别的环境类推。
- 环境特有的限制写进环境文件的 `APIORCH_ENV_NOTES="…"`（普通变量，不用 export），`scripts/run.sh env` 会显示成「说明」，
  编排时据此调整调用——例如「只配了网关面，调用要带 `--endpoint openapi`」「某账号没有 X 模型的读权限」。
- 证书类的路径写 `$API_CLI_AUTH_D/…`（run.sh 先导出凭证目录再加载环境文件），这样换环境 / 用户时自动跟着走。

**新增用户**（同一环境换账号 / 换身份）：

```bash
mkdir -p $ROOT/auth.d/<环境>/<用户名>                      # 该用户的凭证：<auth 名>.yaml
cat > $ROOT/env.d/<环境>.users/<用户名>.env <<'EOF'         # 可选：身份类变量，覆盖环境文件里的同名值
export <系统>_USER=<用户名>
EOF
API_CLI_ENV=<环境> API_CLI_USER=<用户名> scripts/run.sh env
```

不点名用户时用 `default`；要让某个用户成为默认，把它的目录改名为 `default`。点名的用户目录不存在时，
凭证目录就指向那个不存在的目录（用到凭证时 api-cli 报「读取鉴权配置失败」），不会回退到别的用户的凭证。

**设默认环境**：`scripts/run.sh env --use <环境>`——共用这个部署根的会话都会跟着切，先跟用户确认。

**把旧布局的 `demo` 迁成具名环境**（别的会话 / 旧版 run.sh 还在读 `demo.env` 和顶层凭证时先别删它们）：
复制 `env.d/demo.env` 为 `env.d/<环境名>.env`，新建 `auth.d/<环境名>/default/`，把顶层**属于这个环境**的凭证文件和目录移进去
（别用 `mv auth.d/*`，顶层可能已有别的环境的目录），环境文件里写死的 `$API_CLI_DEPLOYMENT_ROOT/auth.d/…` 改成 `$API_CLI_AUTH_D/…`，
最后 `scripts/run.sh env --use <环境名>` 并用 `scripts/run.sh env` 核对。

**新增系统**（接第二类系统时）：onboarding 产物落 `platforms/<新系统>/`（独立的 README / systems / objects / entities）；
它的变量（带系统前缀）加进每个有这套系统的 `env.d/<环境>.env`，凭证放各 `auth.d/<环境>/<用户>/`。`scripts/run.sh` 不用改。
只有「同一条流程里要同时调同一系统的两个实例」时，才在一份环境文件里用不同变量名区分（`${X_ORG_A}` / `${X_ORG_B}`）。

**不经过 run.sh 的脚本**（直接调后端、起浏览器等）要取环境配置时，读 `scripts/run.sh env --exports` 给出的环境文件、
用户覆盖文件、凭证目录，不要自己拼 `env.d/…` 路径——否则用户选了环境 / 用户它不跟着走。run.sh 自己报错时照它的说法退出，
不要退回别的环境。EasyOps 开发工具的回归测试：`bash platforms/easyops/development/tests/tools/test_env_resolution.sh`。

## 首写门禁（onboarding 写 platforms 前置，强制）

onboarding 是唯一能写 platforms 的模式。**写 platforms 前**必须先验证部署根解析后的**绝对路径**已存在：

- 部署根存在 → 正常写 `$PLATFORMS_ROOT/<系统>/`
- 部署根**不存在** → **停下，打印解析后的绝对路径问用户确认**，禁止隐式 mkdir 到意外 cwd：

```bash
# onboarding 写入前自检
PLATFORMS_DIR="${API_CLI_PLATFORMS_DIR:-$PWD/.api-orchestrator/platforms}"
if [ ! -d "$PLATFORMS_DIR" ]; then
  echo "⚠️ 部署根 platforms 目录不存在: $PLATFORMS_DIR"
  echo "   初始化请运行: mkdir -p $PWD/.api-orchestrator/{platforms,auth.d,env.d}"
  echo "   确认在此 cwd ($PWD) 落地接入资料吗？请用户确认后再继续。"
  # 停下，不自动 mkdir
fi
```

---

## 3. 产物核对表（onboarding 完成应具备）

部署根 `$API_CLI_DEPLOYMENT_ROOT`（默认 `$PWD/.api-orchestrator`）下的内容（隔离，禁交叉写入）：
```
$API_CLI_DEPLOYMENT_ROOT/
├── platforms/<系统>/          ← 领域知识（onboarding 产物，本目录树聚焦此；早期文档里叫 deployment）
│   ├── README.md         索引（资料地图），无知识主体
│   ├── systems.yaml      接入：endpoints/auth/runtime(端口/租户/用户/env)/capabilities/acceptance
│   ├── objects.yaml      对象：fields/relations/constraints/side_effects/api_behavior
│   ├── entities.yaml     字段：anchor/transitions
│   ├── flows/*.yaml      流程：build/change 步骤序列
│   ├── <system>.yaml     api-cli 清单：resource/verb/body schema
│   └── formats/<fmt>/    （有跨部署格式才需要）
├── env.d/
│   ├── <环境>.env             ← 非密配置（run.sh 读；只放业务变量，不放路径变量和密钥）
│   ├── <环境>.users/<用户>.env ← 可选：某用户的非密覆盖
│   └── current                ← 默认环境指针（scripts/run.sh env --use 写）；没有它 = demo
└── auth.d/
    └── <环境>/<用户>/          ← 密钥（api-cli 按 auth 名读 <auth 名>.yaml，API_CLI_AUTH_D 指此；不入 git）
        └── default/           ← 默认用户
```
（旧单环境布局：`env.d/demo.env` + 凭证平铺在 `auth.d/` 顶层，仍然可用。多环境 / 多用户见上「多环境 / 多用户」。）
（编排中间产物不放部署根——落项目根 `tmp/<task>/`，见 SKILL.md「tmp 落点纪律」。）
自检：换个 LLM 只读这些文件，能否无坑接上系统、复现场景？能 → onboarding 合格。

---

## 4. 常见盲点（实战归纳，通用）

这些是契约/文档常漏、e2e 才暴露的坑——onboarding 时主动查，别等用户撞上：

1. **契约不完整**：常只覆盖部分端点（缺 delete/detail/batch）。→ 用源码路由表补。
2. **鉴权有隐藏要求**：cookie/token 之外，常还要**租户/用户 header**（多租户系统几乎必有）。契约不写，要 e2e + 源码（grep `Header.Get`）。缺了报「empty org/user」「unauthorized」。
3. **凭证 ≠ 全部**：光有 token 不够，还要**租户号 + 有效用户标识 + 测试空间**。这些要问用户。
4. **写操作有副作用约束**：删除可能依赖「先删子/关系」、导入可能是 upsert、有 protected 不可删。→ 源码 validator/service + e2e。
5. **系统自带数据绝不能动**：生产库、系统内置租户/命名空间。→ 要用户指测试空间，或查「查租户」接口找非系统空间。
6. **声明式 vs CRUD**：有的系统建/改走「声明式导入」（一次提交整体定义，upsert），不是逐字段 CRUD。→ 影响编排设计（建模型 = import 整体，不是 N 个 create-attr）。
7. **响应格式不定**：分页可能是流式 NDJSON（非 `{data:{list}}`）、单对象可能是 wrapper、必填 query（如 `fields`）。→ e2e 确认，记进 `objects.yaml.api_behavior`。
8. **默认值在配置中心**：默认租户/org/namespace 常在运行时配置（agollo/apollo/env），源码只看到 fallback。→ 实测扫描或问用户。

---

## 5. 需要用户进一步提供的输入（优化 onboarding）

onboarding 卡住或质量不足时，按缺失向用户要：

| 症状 | 向用户要 |
|---|---|
| 端点不全 / 字段类型弱 | 后端源码位置（或更全的契约）|
| 鉴权报 empty/unauthorized | 多租户 header 名 + 租户号 + 有效账号 |
| 不知在哪测写操作 | 可写测试空间（org/namespace/project）|
| 不知默认租户/命名空间 | 默认 org/namespace 值，或「查租户」接口 |
| 场景覆盖存疑 | 补充 e2e 场景 + 验收方式 |
| 副作用不明（删/改行为）| 确认级联/依赖/protected 规则 |

---

## 6. 完整实战范例

`platforms/demo/` 是一次完整 onboarding 的产物（一个配置管理系统），覆盖：契约解析、源码补全端点、权威结构体、声明式导入、多租户鉴权、e2e 读写全路径、副作用规则、流程模板。**遇到具体问题时，参照它对应文件怎么写的**。
