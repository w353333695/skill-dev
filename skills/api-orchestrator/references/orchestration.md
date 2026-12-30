# 编排规则（三挡位）

skill 的调度分三挡位，按需求的意图 + 复杂度选挡。

## 读取纪律（所有挡位前置，强制）

调度靠 LLM 推理、**无代码引擎兜底**——platforms 读取须守此纪律，保证一致 + 省 token：

### 步骤 0：定位部署根、选环境、核对（所有读取前置，强制）

部署根不是固定路径，每次编排先求值（默认 `$PWD/.api-orchestrator`，随 cwd 走；想固定则 `export API_CLI_DEPLOYMENT_ROOT`）。
环境 / 用户的配置都在部署根里，**由 `scripts/run.sh` 统一解析——不自己拼路径、不手工 export 业务变量**：

```bash
scripts/run.sh env                                          # 默认环境 / 默认用户
API_CLI_ENV=<环境> API_CLI_USER=<用户> scripts/run.sh env   # 用户点名了环境 / 用户时
# 输出：环境与用户（从哪来）、环境文件、凭证目录里有哪些凭证、平台资料目录（有哪些系统）、
#       已加载的变量、环境说明、可用环境。exit 0 = 就绪（环境文件在），exit 1 = 未就绪。
# 之后每条调用都带同样的前缀：
API_CLI_ENV=<环境> scripts/run.sh --spec $PLATFORMS_ROOT/<系统>/<system>.yaml <resource> <verb> [参数]
```

- **环境**（`API_CLI_ENV` > `API_CLI_DEPLOYMENT`（旧变量） > `env.d/current`（默认环境指针） > `demo`）：
  用户说了环境名或 IP（「232 环境」「在 172.30.0.232 上」）→ 每条命令都带 `API_CLI_ENV=<环境>`；
  「可用环境」里没有 → 停下问用户，不替用别的环境。没说 → 默认环境。回答里注明所用环境，
  **写操作的确认里写明目标环境**。
- **用户**（`API_CLI_USER` > `default`）：凭证目录随环境 + 用户走（`auth.d/<环境>/<用户>/`）。
  用户要「以某某身份」调 → 用 `API_CLI_USER`（先得有该用户的目录，见 `references/onboarding.md`「多环境 / 多用户」）。
- **系统**：资料在 `$PLATFORMS_ROOT/<系统>/`，有哪些系统看 `env` 输出的「平台资料」行（当前只有 easyops）。
  `$API_CLI_PLATFORMS_DIR` 已由 run.sh 导出；后续所有 grep/Read 全用 `$PLATFORMS_ROOT/<系统>/...` 绝对路径。

解析规则（无 fallback）：部署根 / 环境文件缺失，或 `env` 报未就绪 → 停下，引导用户初始化
（SKILL.md 步 0 + `references/onboarding.md`「初始化部署根」「多环境 / 多用户」）。⚠️ 禁止读 skill 自带 platforms/demo 兜底。

**报错先看环境**（多环境下最常见的一类失败）：
- `unsupported protocol scheme ""` / `empty org` / `OrgUser not found`：本环境没配清单要用的变量。
  `API_CLI_ENV=<环境> scripts/run.sh env --spec <清单路径>` 会列出该清单引用了、但本环境没配置的变量；
  再看「说明」里该环境的已知限制（例如只配了网关面，调用要带 `--endpoint openapi`）。缺什么向用户要，不猜、不借别的环境的值。
- `读取鉴权配置 …/auth.d/<环境>/<用户>/<auth 名>.yaml 失败`：该环境 / 用户没放这类凭证——放凭证或问用户。

1. **粗筛（必读，第一步）**：读 `systems.yaml` 的 `systems.<system>.capabilities`（resource.verb → 一句话用途），判需求可达性、命中哪个系统哪个 verb。systems.yaml 不大，全量读（含 `runtime` 坑一并看，避免踩雷如 update body flat / run inputs map）。
2. **按需读详情（命中后，禁止全量）**：命中 resource.verb 后，按需读对应段：
   - **精准定位**：先 `grep -n "关键词" $PLATFORMS_ROOT/<系统>/objects.yaml`（PLATFORMS_ROOT 见上「步骤 0」）拿行号 → `Read --offset=<行号> limit=30` 取该段。一步命中，不读全文。
   - spec `<system>.yaml`：`grep -n "^\s*<verb>:" easyops-*.yaml` 定位 → Read 该 operation 段
   - `objects.yaml`：`grep -n "<对象名>:" objects.yaml` 定位 → Read 该对象的 fields + side_effects 段
   - `entities.yaml`：`grep -n "<field>" entities.yaml` → 取字段锚
   - `flows/<flow>.yaml`：需求匹配某 flow 的 `trigger` 时才读该 flow（单文件不大可全读）
3. **禁止**：跳过 capabilities 直接猜 verb；不读 `runtime` 坑就写操作；`Read` spec/objects 全文（数百行费 token）。

例外：onboarding 模式录资料时全量读写（非调度读取）；systems.yaml 全量（入口 + 不大 + runtime 必看）。

## 直通挡（简单读查询）

触发：读查询、单系统、单步（如"查下有多少主机""列出 X 的实例"）。

流程：
1. 先走「读取纪律·步骤 0」核对环境、求值 `$PLATFORMS_ROOT`。查 `$PLATFORMS_ROOT/<系统>/systems.yaml` → 找到目标系统的 spec + resource/verb。
2. 查 `entities.yaml`（如涉及跨字段）确认锚字段。
3. bash 调 api-cli：`api-cli --spec <spec> <resource> <verb> [args] [--format json]`（开发态用 `scripts/run.sh` 等价）。
4. 后处理（jq 数量/抽取字段/格式化）→ 答。

计数场景（"有几个/多少"）：默认读 stderr `_meta.total`（新版 binary），非空结果即输出；
  空结果（0 条）stderr 无 total——exit 0 即代表 0 条（错误走 exit≠0，可读）。
  若当前 system 在 `systems.yaml` 声明了 `common_models`（高频资源「自然语言→objectId」速查表），
  先按 `aliases` 匹配自然资源名直出 objectId，省 object_model.list 搜索；
  未声明或 alias 未命中再退回 object_model.list --q。body 最小化 `{fields:[instanceId],page_size:1}`。

无规划、无确认、一轮 bash。（纯查询无产物，不触发「完结交付」。）

## 确认挡（简单写操作）

触发：单系统写、1-2 步（如"删除 X 的主机""创建一个实例"）。

流程：
1. 查资料（systems + entities）。
2. （若按条件）先 search 拿目标列表。
3. **展示影响面给用户确认**（写闸门；写明目标环境——不是默认环境时要特别点出来）。
4. 确认后 bash 执行写（delete/create/update）。
5. 答；建/改类操作补「完结交付」（见下）——前端验收 URL +（如产物可交付）离线交付物 + 导入方式。

有确认门。

## 规划挡（复杂：跨系统/多步/build/change）

触发：跨系统、多步依赖、build（从 0 搭建）、change（局部增量改）、插件生命周期。

流程：
1. **解析需求** → 拆成要素（涉及哪些系统/对象/步骤）。
2. **hub 查重（涉及开发/交付成品时）** → 读 `hub/INDEX.yaml` 对 `scenario`+`name` 语义匹配；命中/近似命中 → 报告用户选向（复用/改造/重做）；未命中 → 正常开发。结论记入 plan.md。详见 `references/hub.md`。
3. **查资料** → entities（实体映射）+ objects（对象关系/副作用）+ flows（流程模板）+ formats（格式包）。
4. **生成 plan** → 步骤序列（DAG 或增量），含数据流（step1 输出 → step2 输入）+ 副作用。写 `$PWD/tmp/<task>/plan.md`。
5. **展示 plan → 用户确认**（复杂必确认）。
6. **分步执行** → bash 调 api-cli + 生成制品（BPMN/tar.gz）+ jq 数据流接线；中间产物写 `$PWD/tmp/<task>/state.json`。
7. **校验** → 查 objects/formats 校验一致性。
8. **失败回滚** → 按 state.json 反向调 remove/delete。
9. **完结交付（默认，不可跳）** → 四件套：① 前端验收 URL（systems.yaml `acceptance_urls` 模板
   填本次实际 id）；② 离线交付物（`{类别}_{名称}_{版本}.{ext}` 打包 + 导入说明，回流 hub）；
   ③ 导入方式提示（API curl / 前端路径）；④ tmp 双落盘（`tmp/{类别}_{名称}_{版本}.{ext}` 版本化
   副本 + `.sha256`，`cp` 复制 hub 包并核对哈希一致）。机制与豁免口径详见 `references/hub.md`「完结交付」。

多轮 bash，带状态，规划-执行分离。

## 数据流接线（规划挡的关键）

step 间传字段：bash 用 jq 抽上一步 api-cli 输出的字段，按 `entities.yaml` 的映射喂下一步。
```bash
host_id=$(api-cli ... search --format json | jq -r '.data.list[0].instanceId')
api-cli ... delete "$host_id"
```

## 确认门

- 读操作：直通，不确认。
- 写操作：展示影响面（在哪个环境、删哪些、改什么），确认。
- 复杂操作：展示 plan，确认。
- 危险操作（批量删/发布）：必须确认 + 可选 `--dry-run` 预览。
