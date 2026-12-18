# 僵尸主机监控大屏 —— 源码与工作流

成品是 EasyOps 仪表盘 `_DASHBOARD` 实例，配置包在 `hub/other/仪表盘_僵尸主机监控_1.0.0.zip`，
索引见 `hub/INDEX.yaml` 的 `zombie-host-dashboard`。本目录是生成、校验、打包它的脚本，不是成品。

| 文件 | 作用 |
|---|---|
| `build_dashboard.py` | 生成配置：`dashboard.json`（创建接口的请求体）、`rules.json`（判定口径）。判定口径只在 `SIGNALS` 定义一处 |
| `test_expressions.js` | 用真实 HOST 数据 + 22 个构造用例执行配置里的全部表达式 |
| `verify_readback.py` | 平台上读回的实例与本地配置逐项比对 |
| `package.py` | 打离线交付包（配置 JSON + 导入说明 + 内容清单 + 判定口径） |

需要 Python 3 + PyYAML，Node.js 22+ 与 lodash（找不到时按 `scripts/tools/lodash_path.js` 的提示装）。

## 调整判定口径

1. 改 `build_dashboard.py`：信号的判定条件、权重在 `SIGNALS`，阈值是 `ZOMBIE_AT` / `SUSPECT_AT`。
   同步改 `test_expressions.js` 里用例的期望，以及 `package.py` 里写死的「现网试算数字」那段说明文字。
2. 重新生成并验证。在仓库根目录执行；`<build>` 是本次的工作目录，放项目内的 `tmp/` 下：

   ```bash
   D=skills/api-orchestrator/platforms/easyops/development/dashboards/zombie-host-dashboard
   mkdir -p <build>
   python3 $D/build_dashboard.py <build>
   ```

   `<HOST 全字段 ndjson>` 这样取，然后跑专项测试：

   ```bash
   skills/api-orchestrator/scripts/run.sh --spec $PLATFORMS_ROOT/easyops/easyops-cmdb.yaml \
     object_instance search HOST --all --format json \
     --body '{"fields":["*"],"page":1,"page_size":100}' > <build>/hosts.ndjson
   node $D/test_expressions.js <build>/dashboard.json <build>/hosts.ndjson
   ```

3. 回写平台（PUT 是全量覆盖，直接用生成的文件）并核对：

   ```bash
   S=skills/api-orchestrator/scripts/run.sh
   C=$PLATFORMS_ROOT/easyops/easyops-cmdb.yaml
   $S --spec $C dashboard update _DASHBOARD <instanceId> --body-file <build>/dashboard.json --yes
   $S --spec $C object_instance search _DASHBOARD --format json \
     --body '{"fields":["*"],"page":1,"page_size":5,"query":{"instanceId":"<instanceId>"}}' > <build>/readback.ndjson
   python3 $D/verify_readback.py <build>/dashboard.json <build>/readback.ndjson
   node skills/api-orchestrator/platforms/easyops/development/scripts/tools/eo_page_probe.js \
     "<前端地址>/next/dashboard/dashboard/v2/<instanceId>?_fullscreen_=true" <build>/shot.png --wait 14000
   ```

4. 重新打包并回流 Hub：先把版本号自增一个 patch，再
   `python3 $D/package.py <build> <输出目录> --version <版本>`，更新 `hub/other/` 与 `hub/INDEX.yaml`。

## 迁移到别的环境

配置不绑定环境（没有 instanceId、主机地址、用户），只依赖 HOST 模型的现有字段。
数据超过 3000 台的环境只统计前 3000 台（cmdb-list 单页上限）。导入方式见包内 `导入说明.md`。

## 建盘时确认的通用做法

暗黑大屏配方、构件行为、表达式引擎与真实页面自检，分别在
`formats/dashboard-kit/bigscreen.yaml`、`bricks-behavior.yaml`、`expression-and-verify.yaml`。
