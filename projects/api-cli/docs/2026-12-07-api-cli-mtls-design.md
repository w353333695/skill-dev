# api-cli mTLS（客户端证书）支持设计

| 项 | 值 |
|---|---|
| 日期 | 2026-12-07 |
| 状态 | 已实现（单测 + 真实服务端到端验证） |
| 项目 | `projects/api-cli/` |
| 基线 | main HEAD `19f32061`（分支 `feat/host-password-change`） |
| 前序 | MVP `2026-08-07-api-cli-design.md`、iter4 `2026-08-10-api-cli-iter4-design.md`（二进制上下传）、UX `2026-08-11-api-cli-ux-design.md` |
| 来源 | 接入 EasyOps `secret_service`（密钥管理，:8154）时暴露的能力缺口 |

---

## 1. 背景与目标

`secret_service` 是 HTTPS + **强制客户端证书**（Go `tls.Config.ClientAuth = RequireAndVerifyClientCert`）的服务。
api-cli 此前只有 `--insecure`（跳过服务端证书校验），无法出示客户端证书，表现为：

```
curl exit 56 / api-cli: net: EOF      ← 握手在 TLS 层被服务端重置，错误信息完全不指向根因
```

为了编排密钥管理 API（主机改密流程要把新密码写回密钥库），必须补齐 mTLS。

**目标**：api-cli 能对"要求客户端证书"的端点正常收发；证书路径不写进清单；存量清单与调用零变化。

## 2. 设计

### 2.1 声明位置：endpoint 级 `tls` 块（而非全局环境变量）

```yaml
service:
  endpoints:
    backend:
      base_url: ${EASYOPS_SECRET_SERVICE_URL}
      auth: none
      tls:
        client_cert: ${EASYOPS_SECRET_MTLS_CERT}   # 路径，${ENV} 占位
        client_key: ${EASYOPS_SECRET_MTLS_KEY}
        ca_cert: ${EASYOPS_SECRET_MTLS_CA}         # 可选
```

| 备选 | 结论 | 理由 |
|---|---|---|
| A. endpoint 级 `tls` 块 | **采用** | "哪个端点要 mTLS"是接入面知识，与 `auth`/`host`/`headers` 同级，天然属于清单；只对声明了的端点加载证书 |
| B. 仅全局环境变量 `API_CLI_CLIENT_CERT` | 否 | 所有请求（含普通 HTTPS 端点）都会带上同一张证书；证书文件缺失会让全部命令失败 |
| C. 全局 flag `--cert/--key/--cacert` | 作为覆盖手段保留 | 排障、临时换证书、清单没声明时直接启用 |

### 2.2 生效规则（`engine.resolveTLS`）

1. flag **逐项覆盖**清单：某项没给 flag 就回退清单值。
2. 两边都空 → 本端点不做 mTLS，走原 client 选择逻辑（`--insecure` / 默认）。
3. **证书与私钥必须成对**：只给其一直接报 `tls_config`（exit 1，`ExitParamError`），并说明缺哪一半——把"握手被重置"这种网络层现象提前为可读的参数错误。
4. **清单声明了 `tls` 但 `${ENV}` 未设置**（parse 期展开为空串）→ 同样报 `tls_config` 并点名 endpoint 与两种解决办法，防止静默不带证书。
5. 校验时机：`resolveTLS`（纯字符串）在 dry-run / print-curl **之前**，预览也能看到证书参数；读盘加载（`tlsClient`）只在真发请求前。

### 2.3 client 构建（`engine.tlsClient`）

- `tls.LoadX509KeyPair(cert, key)` → `Certificates`；`MinVersion = TLS 1.2`。
- `--insecure`：`InsecureSkipVerify = true`（内置证书常无 IP/SAN，IP 直连时主机名校验不过），`ca` 不参与。
- 未 `--insecure` 且给了 CA：CA 进 `RootCAs`；不给 CA 用系统根。
- 按 `(cert, key, ca, insecure)` 缓存 `*http.Client`（互斥锁保护 map），MCP 长驻不重复读盘。证书轮换后需重启 MCP 进程（已在文档注明）。
- 加载失败（不存在 / 非 PEM / 私钥不匹配 / CA 无可解析证书）统一归一化为 `tls_cert`（exit 1），消息带路径。

### 2.4 预览

- `--print-curl`：追加 `--cert '<path>' --key '<path>'`；未 `--insecure` 且有 CA 时追加 `--cacert '<path>'`（curl 在 `-k` 下忽略 cacert，故不输出，保证预览与真实行为一致）。路径经 `shellQuote` 转义。
- `--dry-run`：行尾追加 ` mtls=on client_cert="<path>"`。
- 只输出**路径**，私钥内容不进任何输出。

### 2.5 不做

- 不支持加密私钥、DER 格式（EasyOps 各组件 `conf/ssl/*.cer` 均为 PEM）。
- 不做 `--tls-server-name`（证书 subject 无可匹配的 CN/SAN，做了也无意义）。
- MCP 侧不加 flag（endpoint `tls` 自动生效；覆盖走修改环境变量）。

## 3. 改动清单

| 文件 | 改动 |
|---|---|
| `internal/spec/schema.go` | `yamlEndpoint.TLS` + `yamlTLS` |
| `internal/tree/types.go` | `Endpoint.TLS *EndpointTLS` |
| `internal/spec/parse.go` | `convertTLS`（`${ENV}` 展开，空值不在 parse 期阻断） |
| `internal/engine/execute.go` | `Options.ClientCert/ClientKey/CACert`、`resolveTLS`、`tlsClient`（缓存）、`renderPreview` 增 `tcfg` 参数、`shellQuote` |
| `internal/cobracli/flags.go` | 全局 flag `--cert/--key/--cacert` + `globalOpts` 映射 |
| `docs/USAGE.md` | 全局 flag 表、「mTLS（客户端证书）」小节、错误排查 4 行 |

## 4. 测试

- `internal/engine/tls_test.go`：`resolveTLS` 7 例（未声明/清单/flag 覆盖/仅 flag/ENV 缺失/不成对×4）；端到端用 `httptest` 起强制客户端证书的服务——无证书被拒、带证书成功、仅 flag 成功、`--cacert` 两条分支（无关 CA 失败 / 正确 CA 通过）；预览输出与私钥不泄露；`tlsClient` 缓存与 4 类加载错误。
- `internal/spec/parse_tls_test.go`：`tls` 块解析、未声明为 nil（存量清单零变化）、`${ENV}` 展开。
- `internal/cobracli/tls_test.go`：flag 注册/默认值/help 文案/`globalOpts` 映射。
- 真实服务：EasyOps `secret_service:8154`（见 api-orchestrator `platforms/easyops/easyops-secret-service.yaml` 的 e2e 记录）。
