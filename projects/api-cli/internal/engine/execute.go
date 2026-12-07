package engine

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"api-cli/internal/auth"
	"api-cli/internal/output"
	"api-cli/internal/paging"
	"api-cli/internal/tree"
	"api-cli/pkg/adapter"
)

// Options 单次执行选项（来自全局/命令 flag）。
type Options struct {
	Format     string        // json|yaml|table（空 = json）
	DryRun     bool          // 不真发，打印请求预览
	PrintCurl  bool          // 不真发，打印等价 curl 命令
	Yes        bool          // 跳过写操作确认
	All        bool          // 分页：拉到尽头（受 paging.MaxItems 硬上限约束）
	Limit      int           // 分页：拉够 N 条就停（0 = 不限）
	BodyFile   string        // 请求 body JSON 文件路径（覆盖 body 参数；支持复杂/嵌套 body）
	BodyBytes  []byte        // 请求 body 字节（MCP _body marshal 后注入；优先级最高，覆盖 --body-file/body flag）
	Insecure   bool          // 跳过 TLS 证书校验（自签证书场景）
	Timeout    time.Duration // HTTP 超时（0 = 不限）；用 context.WithTimeout 包装 ctx，http.Do 尊重 deadline
	Out        io.Writer     // 输出目标（默认 os.Stdout；测试注入 bytes.Buffer）
	OutCloser  io.Closer     // 非空时调用方（cobracli RunE）在 Execute 后 Close（--output 指向文件场景）
	Err        io.Writer     // stderr（total / warning 输出；空则 engine 内部用 os.Stderr）
	Body       string        // inline JSON body（--body flag；优先级：Body > BodyFile > body 参数）
	RevealAuth bool          // print-curl 显示真实 auth 值（默认遮蔽 <redacted>）
	// mTLS 客户端证书（服务端要求客户端证书的场景）。非空即覆盖清单 endpoint.tls 的同名字段；
	// 清单未声明 tls 时也可以只靠这三个 flag 启用。证书与私钥必须成对，见 resolveTLS。
	ClientCert string // 客户端证书路径（PEM）；--cert
	ClientKey  string // 客户端私钥路径（PEM，未加密）；--key
	CACert     string // 校验服务端证书的 CA 路径（PEM，可选）；--cacert
}

// Engine 执行器。可被 cobracli/mcp 共用。
type Engine struct {
	tr         *tree.OperationTree
	hc         *http.Client // 默认安全 client
	insecureHC *http.Client // --insecure 时用（lazy，sync.Once）
	once       sync.Once

	tlsMu      sync.Mutex              // 保护 tlsClients（cobracli 单请求 / MCP 长驻并发都要安全）
	tlsClients map[string]*http.Client // mTLS client 缓存：key=cert\0key\0ca\0insecure（lazy，按需构建）
}

// New 构造执行器。
func New(tr *tree.OperationTree) *Engine {
	return &Engine{tr: tr, hc: &http.Client{}}
}

// tlsConfig 某端点本次请求生效的 mTLS 参数（resolveTLS 的产物）。
type tlsConfig struct {
	cert, key, ca string
}

// resolveTLS 求本端点生效的 mTLS 参数：全局 flag（opts.ClientCert/ClientKey/CACert）
// 逐项覆盖清单 endpoint.tls；两边都为空 = 本端点不做客户端证书认证，返回 (nil, nil)。
//
// 成对校验在此做，而不是等握手：证书与私钥只给其一时，现象是服务端握手被重置
// （curl exit 56 / Go "EOF"），极难定位——这里直接报参数错并说明缺哪一半。
// 清单声明了 tls 但 ${ENV} 未设置（展开为空）同样报错并提示设置环境变量，
// 防止"静默不带证书"把问题推迟到网络层。
func resolveTLS(ep *tree.Endpoint, opts Options) (*tlsConfig, error) {
	badTLS := func(msg string) error {
		return &output.APIError{Code: "tls_config", Message: msg, ExitCode: output.ExitParamError}
	}
	cert, key, ca := opts.ClientCert, opts.ClientKey, opts.CACert
	declared := ep != nil && ep.TLS != nil
	if declared {
		if cert == "" {
			cert = ep.TLS.ClientCert
		}
		if key == "" {
			key = ep.TLS.ClientKey
		}
		if ca == "" {
			ca = ep.TLS.CACert
		}
	}
	if cert == "" && key == "" {
		if ca == "" {
			if declared {
				return nil, badTLS(fmt.Sprintf(
					"endpoint %q 声明了 tls，但 client_cert/client_key 路径为空（清单里的 ${ENV} 未设置？）——请在环境里导出对应变量，或用 --cert/--key 指定", ep.Name))
			}
			return nil, nil
		}
		return nil, badTLS("只提供了 CA 证书（--cacert / tls.ca_cert），客户端证书与私钥须成对提供（--cert + --key）")
	}
	if cert == "" || key == "" {
		return nil, badTLS(fmt.Sprintf(
			"客户端证书与私钥必须成对提供：client_cert=%q client_key=%q（--cert 与 --key 要同时给）", cert, key))
	}
	return &tlsConfig{cert: cert, key: key, ca: ca}, nil
}

// tlsClient lazy 构建带客户端证书的 http.Client（mTLS 场景），按 (cert, key, ca, insecure) 缓存复用
// （MCP 长驻高频不重复读盘/握手配置）。加载失败（文件不存在、非 PEM、私钥不匹配）转参数错并带路径。
// insecure=true 时跳过服务端证书校验（内置证书常无 IP/SAN，IP 直连校验不过）；
// 此时 ca 不参与校验，仅在 insecure=false 时作为信任根（不给则用系统根）。
// ⚠️ 证书文件轮换后，同进程内的缓存 client 仍持旧证书——MCP 长驻进程需重启才生效。
func (e *Engine) tlsClient(cfg *tlsConfig, insecure bool) (*http.Client, error) {
	cacheKey := strings.Join([]string{cfg.cert, cfg.key, cfg.ca, strconv.FormatBool(insecure)}, "\x00")
	e.tlsMu.Lock()
	defer e.tlsMu.Unlock()
	if c, ok := e.tlsClients[cacheKey]; ok {
		return c, nil
	}
	pair, err := tls.LoadX509KeyPair(cfg.cert, cfg.key)
	if err != nil {
		return nil, &output.APIError{Code: "tls_cert", ExitCode: output.ExitParamError,
			Message: fmt.Sprintf("加载客户端证书失败 cert=%q key=%q: %v（仅支持 PEM 格式、私钥未加密）", cfg.cert, cfg.key, err)}
	}
	tc := &tls.Config{Certificates: []tls.Certificate{pair}, MinVersion: tls.VersionTLS12}
	if insecure {
		tc.InsecureSkipVerify = true //nolint:gosec // 用户显式 --insecure；服务端身份由客户端证书双向认证兜底
	} else if cfg.ca != "" {
		pem, err := os.ReadFile(cfg.ca)
		if err != nil {
			return nil, &output.APIError{Code: "tls_cert", ExitCode: output.ExitParamError,
				Message: fmt.Sprintf("读取 CA 证书失败 ca=%q: %v", cfg.ca, err)}
		}
		pool := x509.NewCertPool()
		if !pool.AppendCertsFromPEM(pem) {
			return nil, &output.APIError{Code: "tls_cert", ExitCode: output.ExitParamError,
				Message: fmt.Sprintf("CA 证书文件无可解析的 PEM 证书 ca=%q", cfg.ca)}
		}
		tc.RootCAs = pool
	}
	c := &http.Client{Transport: &http.Transport{TLSClientConfig: tc}}
	if e.tlsClients == nil {
		e.tlsClients = map[string]*http.Client{}
	}
	e.tlsClients[cacheKey] = c
	return c, nil
}

// insecureClient lazy 构造跳过 TLS 校验的 client（自签证书场景）。
// sync.Once 保证全局只创建一个，MCP 长驻高频也复用。
func (e *Engine) insecureClient() *http.Client {
	e.once.Do(func() {
		e.insecureHC = &http.Client{Transport: &http.Transport{
			TLSClientConfig: &tls.Config{InsecureSkipVerify: true},
		}}
	})
	return e.insecureHC
}

// Execute 执行一次操作。cobracli（Task 10）/mcp（Task 12）的唯一入口。
// 返回归一化错误（*output.APIError 携 ExitCode）；调用方用 output.ExitCode 取退出码。
//
// 流程：resolve → body-file 覆盖 → BodyBytes → dry-run/print-curl（先于写闸门）→ gateWrite → auth.Apply → 选 client → 分页 or 单次 → 错误归一化 → 输出。
func (e *Engine) Execute(ctx context.Context, ep *tree.Endpoint, r *tree.Resource, op *tree.Operation,
	pathVals, flags map[string]string, opts Options) error {
	if opts.Out == nil {
		return &output.APIError{Code: "engine_options", Message: "Options.Out 未设置", ExitCode: output.ExitParamError}
	}
	// --timeout：>0 时用 context.WithTimeout 包装 ctx，http.Do 尊重 ctx deadline。
	// 放在 Out 检查之后、resolve 之前：让超时也约束 auth.Apply 与后续 do（含分页迭代）。
	// 不用 http.Client.Timeout：那只覆盖单次 do 的读响应阶段，不覆盖 resolve/auth；
	// 且 client 是 Engine 共享字段，改其 Timeout 会污染其它请求。ctx deadline 是请求级隔离的正确手段。
	if opts.Timeout > 0 {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, opts.Timeout)
		defer cancel()
	}
	req, err := resolve(e.tr, ep, r, op, pathVals, flags)
	if err != nil {
		return &output.APIError{Code: "resolve", Message: err.Error(), ExitCode: output.ExitParamError}
	}

	// --body 与 --body-file 互斥（T5）。
	if opts.Body != "" && opts.BodyFile != "" {
		return &output.APIError{Code: "body_conflict", Message: "--body 与 --body-file 互斥", ExitCode: output.ExitParamError}
	}

	// --body inline（JSON）：覆盖 body 参数（不动 multipart CT）。
	if opts.Body != "" {
		req.Body = []byte(opts.Body)
		req.ContentType = ""
	}

	// body-file：覆盖 req.Body（支持复杂/嵌套 body，弥补单层 body 参数的不足）。
	// "-" 读 stdin（T5）。
	if opts.BodyFile != "" {
		var b []byte
		var err error
		if opts.BodyFile == "-" {
			b, err = io.ReadAll(os.Stdin)
		} else {
			b, err = os.ReadFile(opts.BodyFile)
		}
		if err != nil {
			return &output.APIError{Code: "body_file", Message: err.Error(), ExitCode: output.ExitParamError}
		}
		req.Body = b
		// 覆盖 body 时清 multipart Content-Type：避免 resolve 阶段（multipart verb）设置的
		// multipart/form-data Content-Type 配上一份非 multipart body，造成 silent mismatch。
		// do() 仅在 req.ContentType != "" 时才写 Header，故置空即生效。
		req.ContentType = ""
	}

	// BodyBytes（MCP _body）：最高优先级，覆盖 --body/--body-file 和 body 参数。
	// 用途：MCP tools/call 的 _body 是嵌套对象，单层 body flag（string map）marshal 不出来；
	// 由 mcp/server.go 提前 marshal 成字节，经此通道直传，绕过 resolve 的 flat 限制。
	if len(opts.BodyBytes) > 0 {
		req.Body = opts.BodyBytes
		// 同上：覆盖 body 时清 multipart Content-Type，避免 silent mismatch。
		req.ContentType = ""
	}

	// auth.Apply：endpoint.Auth 空 / "none" 时跳过；其余按名加载 provider。
	// 提前到 preview 之前（T6）：让 dry-run/print-curl 看到完整鉴权头。
	// DryRun guard：dry-run/print-curl 时传 DryRun=true，防 oauth2 等有状态 provider 刷新
	// （easyops cookie/openapi 无副作用，DryRun 对它们 no-op；oauth2 provider 留 TODO）。
	if ep.Auth != "" && ep.Auth != "none" {
		provider, err := auth.Load(ep.Auth)
		if err != nil {
			return &output.APIError{Code: "auth_load", Message: err.Error(), ExitCode: output.ExitAuthError}
		}
		ar, err := provider.Apply(ctx, &adapter.AuthRequest{
			Method: req.Method, URL: req.URL, Body: req.Body, Headers: req.Header, Query: req.Query,
			DryRun: opts.DryRun || opts.PrintCurl,
		})
		if err != nil {
			return &output.APIError{Code: "auth_apply", Message: err.Error(), ExitCode: output.ExitAuthError}
		}
		for k, v := range ar.Headers {
			req.Header[k] = v
		}
		for k, v := range ar.Query {
			req.Query[k] = v
		}
	}

	// mTLS 参数求解（纯字符串、不读盘）：放在 preview 之前——让 dry-run/print-curl 也能看到
	// 证书参数，且"证书私钥不成对 / 清单 ${ENV} 未设置"在发请求前就以参数错报出。
	tcfg, err := resolveTLS(ep, opts)
	if err != nil {
		return err
	}

	// dry-run / print-curl：渲染预览，不发请求（auth 已在上完成，curl 可见鉴权头）。
	if opts.DryRun || opts.PrintCurl {
		fmt.Fprintln(opts.Out, renderPreview(req, opts, tcfg))
		return nil
	}

	// 写操作闸门（create/update/delete 需 --yes 或 TTY 交互确认）。
	if err := gateWrite(op.Verb, opts); err != nil {
		return err
	}

	// 选 client：mTLS（清单 endpoint.tls 或 --cert+--key）优先——此处才读盘加载证书；
	// 其次 --insecure 用跳过 TLS 校验的（自签证书）；否则默认安全 client。
	hc := e.hc
	if tcfg != nil {
		if hc, err = e.tlsClient(tcfg, opts.Insecure); err != nil {
			return err
		}
	} else if opts.Insecure {
		hc = e.insecureClient()
	}

	// 分页 vs 单次。
	if op.Pagination != nil {
		return e.iterate(ctx, req, op, opts, hc)
	}
	return e.single(ctx, req, op, opts, hc)
}

// single 发一次请求，把响应 decode 后整体交给 output.Format。
// format=table 时用 responseHeaders(op) 抽 Response schema 的字段 description 作中文表头。
func (e *Engine) single(ctx context.Context, req *resolvedReq, op *tree.Operation, opts Options, hc *http.Client) error {
	body, status, err := e.do(ctx, req, hc)
	if err != nil {
		return err
	}
	if status >= 400 {
		return output.NormalizeAPIError(status, body)
	}
	// binary 响应：字节直写 opts.Out，不经 decodeLoose/Format。
	// 落盘与否由 opts.Out 指向决定（--output 时 cobracli globalOpts 已把 Out 指向文件）。
	if op.Response != nil && op.Response.Format == "binary" {
		return writeOutput(opts, body)
	}
	data := decodeLoose(body)
	if opts.Format == "table" {
		return output.FormatTable(opts.Out, data, responseHeaders(op))
	}
	return output.Format(opts.Out, opts.Format, data)
}

// responseHeaders 从 op.Response 抽 字段→description 映射（table 中文表头）。
// 响应若是 {data:{list:[{...}]}}，取 list 元素的 properties（这才是表格行对应的 schema）；
// 否则取 Response 顶层 properties。无 Response / 无 properties 返回空 map（退回用字段名）。
func responseHeaders(op *tree.Operation) map[string]string {
	h := map[string]string{}
	if op == nil || op.Response == nil || op.Response.Properties == nil {
		return h
	}
	target := op.Response
	if d := op.Response.Properties["data"]; d != nil && d.Properties != nil {
		if lst := d.Properties["list"]; lst != nil && lst.Items != nil {
			target = lst.Items
		}
	}
	if target.Properties == nil {
		return h
	}
	for k, v := range target.Properties {
		if v != nil && v.Description != "" {
			h[k] = v.Description
		}
	}
	return h
}

// iterate 走 paging.Iter 流式 NDJSON：每行一个 item.Raw（已是 JSON）。
// firstQuery = req.Query 作为翻页种子（cursor/offset 参数由 paging 引擎注入/递增）；
// firstBody = req.Body 用于 page-in-body（PageIn=body 时翻页改 body 副本的 page 号）。
//
// 错误反馈：paging.Iter 的 DoFunc（即下方 do）出错时，Iter 会发一个 Item{Err}
// 再 close channel。do 已把网络错误归一化成 *output.APIError{ExitNetTimeout}、
// 把 HTTP >= 400 归一化成 NormalizeAPIError；这里收到 it.Err 直接返回，
// 保证翻页中途失败时 Execute 返回非 nil err（exit 非 0），不让截断数据蒙混过关。
func (e *Engine) iterate(ctx context.Context, req *resolvedReq, op *tree.Operation, opts Options, hc *http.Client) error {
	first := copySS(req.Query)
	do := func(ctx context.Context, body []byte, q map[string]string) ([]byte, error) {
		r2 := *req
		r2.Query = q
		if len(body) > 0 {
			r2.Body = body // page-in-body 翻页改 body（bumpBodyPage 递增后的副本）
		}
		b, status, err := e.do(ctx, &r2, hc)
		if err != nil {
			return nil, err
		}
		if status >= 400 {
			return nil, output.NormalizeAPIError(status, b)
		}
		return b, nil
	}
	limit := opts.Limit
	if opts.All {
		limit = 0 // 0 = 不限，受 paging.Options.MaxItems 硬上限约束
	}
	items := paging.Iter(ctx, op.Pagination, do, req.Body, first, paging.Options{Limit: limit})
	// stderr：默认 os.Stderr；opts.Err 注入（测试用 bytes.Buffer 断言）。
	// total 经首条 item 携带，发出一次后置 totalEmitted=true（多页/重试不再重复）。
	errw := opts.Err
	if errw == nil {
		errw = os.Stderr
	}
	totalEmitted := false
	// format=table|yaml：缓冲全部 items（json.Unmarshal 成 map 收集），末尾整体 FormatTable/Format。
	// 取舍：缓冲换确定性表头/列对齐；json 默认仍走流式 NDJSON（大列表不爆内存）。
	if opts.Format == "table" || opts.Format == "yaml" {
		var collected []map[string]any
		for it := range items {
			if it.Err != nil {
				return handleItemErr(it, errw)
			}
			if !totalEmitted && it.Total != nil {
				fmt.Fprintf(errw, `{"_meta":{"total":%d}}`+"\n", *it.Total)
				totalEmitted = true
			}
			var m map[string]any
			if err := json.Unmarshal(it.Raw, &m); err == nil {
				collected = append(collected, m)
			}
		}
		if opts.Format == "table" {
			return output.FormatTable(opts.Out, collected, responseHeaders(op))
		}
		return output.Format(opts.Out, "yaml", collected)
	}
	// 默认 json：流式 NDJSON（每行一个 item.Raw，大列表不爆内存）
	for it := range items {
		if it.Err != nil {
			return handleItemErr(it, errw)
		}
		if !totalEmitted && it.Total != nil {
			fmt.Fprintf(errw, `{"_meta":{"total":%d}}`+"\n", *it.Total)
			totalEmitted = true
		}
		fmt.Fprintln(opts.Out, string(it.Raw))
	}
	return nil
}

// handleItemErr 归一化 paging.Item.Err 为 Execute 返回值。
//   - ErrCapped（触达 MaxItems/MaxPages 硬上限）：打 stderr warning + 返回
//     *output.APIError{ExitCode: ExitPagingOver(4)}。区别于真实错误：截断不是失败，
//     已收到的数据有效，但用户须知道结果可能不完整。
//   - *output.APIError（do 已归一化的 HTTP/net 错误）：原样返回，保留 exit code。
//   - 其他 error：兜底包一层 *output.APIError{ExitNetTimeout}，保证带 exit code。
func handleItemErr(it paging.Item, errw io.Writer) error {
	if errors.Is(it.Err, paging.ErrCapped) {
		fmt.Fprintln(errw, "warning: hit paging cap, results may be incomplete")
		return &output.APIError{Code: "paging_capped", Message: "hit paging cap", ExitCode: output.ExitPagingOver}
	}
	if _, ok := it.Err.(*output.APIError); ok {
		return it.Err
	}
	return &output.APIError{Code: "paging", Message: it.Err.Error(), ExitCode: output.ExitNetTimeout}
}

// do 发一次 HTTP 请求，返回 body + status。网络错误归一化成 ExitNetTimeout/ExitNet 类。
func (e *Engine) do(ctx context.Context, req *resolvedReq, hc *http.Client) ([]byte, int, error) {
	var bodyReader io.Reader
	if req.Body != nil {
		bodyReader = bytes.NewReader(req.Body)
	}
	httpReq, err := http.NewRequestWithContext(ctx, req.Method, req.URL, bodyReader)
	if err != nil {
		return nil, 0, &output.APIError{Code: "build_request", Message: err.Error(), ExitCode: output.ExitParamError}
	}
	// endpoint.Host 设了就覆盖 httpReq.Host（Go 的 Request.Host 优先于 Header["Host"]），
	// 用于 IP 直连 + 自定义 Host 的场景（如 EasyOps openapi 走 openapi.easyops-only.com）。
	if req.Host != "" {
		httpReq.Host = req.Host
	}
	for k, v := range req.Header {
		// Go 的 client 不会发 Header map 里的 Host（Request.Write 用 req.Host，忽略 Header["Host"]）；
		// 故 auth provider（如 easyops-openapi）回传的 host header 在此转写回 httpReq.Host，否则被静默丢弃。
		// auth host 覆盖 endpoint.Host：auth 是接入方案的权威声明。
		if strings.EqualFold(k, "host") {
			httpReq.Host = v
			continue
		}
		httpReq.Header.Set(k, v)
	}
	// Content-Type（multipart 含 boundary）：在 header 循环之后设置，确保 multipart 的 boundary
	// 不被 operation 级 header 参数意外覆盖；同时普通 JSON 请求若显式声明也走这里。
	if req.ContentType != "" {
		httpReq.Header.Set("Content-Type", req.ContentType)
	}
	q := httpReq.URL.Query()
	for k, v := range req.Query {
		q.Set(k, v)
	}
	httpReq.URL.RawQuery = q.Encode()

	resp, err := hc.Do(httpReq)
	if err != nil {
		return nil, 0, &output.APIError{Code: "net", Message: err.Error(), ExitCode: output.ExitNetTimeout}
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)
	return body, resp.StatusCode, nil
}

// renderPreview 渲染 dry-run / curl 预览。
// multipart body 含文件字节，直接 string(req.Body) 会刷屏；检测到 multipart 时省略 body。
// tcfg 非 nil（mTLS）时：curl 预览追加 --cert/--key（及未 --insecure 时的 --cacert），语义与 curl 同名
// 参数一致、可直接复现；只输出路径不读文件内容，私钥本体不进预览。
//
// 精确重建 `-F file=@<path>` 需把 flags 透传进 renderPreview（当前签名 `(req, opts)` 无 flags），
// 影响面大，本迭代取「省略 + 注释」，留 TODO。
func renderPreview(req *resolvedReq, opts Options, tcfg *tlsConfig) string {
	isMultipart := strings.HasPrefix(req.ContentType, "multipart/form-data")
	if opts.PrintCurl {
		curl := "curl -X " + req.Method + " '" + buildCurlURL(req) + "'"
		if req.Host != "" {
			curl += " -H 'Host: " + req.Host + "'"
		}
		if req.ContentType != "" && !isMultipart {
			curl += " -H 'Content-Type: " + req.ContentType + "'"
		}
		for k, v := range req.Header {
			if isAuthHeader(k) && !opts.RevealAuth {
				v = "<redacted>"
			}
			curl += " -H '" + k + ": " + v + "'"
		}
		if isMultipart {
			curl += "  # multipart body（含文件字节，省略；等价 -F file=@<path> -F <field>=<v>）"
		} else if req.Body != nil {
			curl += " -d '" + string(req.Body) + "'"
		}
		if opts.Insecure {
			curl += " --insecure"
		}
		if tcfg != nil {
			// --insecure 时 curl 忽略 --cacert，故不输出，保证预览与真实行为一致。
			curl += " --cert " + shellQuote(tcfg.cert) + " --key " + shellQuote(tcfg.key)
			if tcfg.ca != "" && !opts.Insecure {
				curl += " --cacert " + shellQuote(tcfg.ca)
			}
		}
		return curl
	}
	bodyRepr := fmt.Sprintf("%v", req.Body)
	if isMultipart {
		bodyRepr = "<multipart body omitted>"
	}
	out := fmt.Sprintf("DRY-RUN %s %s insecure=%v query=%v header=%v body=%s",
		req.Method, req.URL, opts.Insecure, req.Query, req.Header, bodyRepr)
	if tcfg != nil {
		out += fmt.Sprintf(" mtls=on client_cert=%q", tcfg.cert)
	}
	return out
}

// shellQuote 单引号包裹并转义内部单引号（POSIX shell 安全），用于 curl 预览里的文件路径。
func shellQuote(s string) string {
	return "'" + strings.ReplaceAll(s, "'", `'\''`) + "'"
}

// buildCurlURL 把 req.Query 拼进 URL（print-curl 显示用；真请求在 do() 拼）。
// 修 T6/③：原来 print-curl 的 URL 是裸 req.URL（无 query），让人误以为 query 没传。
func buildCurlURL(req *resolvedReq) string {
	u := req.URL
	if len(req.Query) > 0 {
		v := url.Values{}
		for k, val := range req.Query {
			v.Set(k, val)
		}
		sep := "?"
		if strings.Contains(u, "?") {
			sep = "&"
		}
		u += sep + v.Encode()
	}
	return u
}

// isAuthHeader 判断是否鉴权头（print-curl 遮蔽目标）：Cookie / Authorization。
func isAuthHeader(k string) bool {
	switch strings.ToLower(k) {
	case "cookie", "authorization":
		return true
	}
	return false
}

// copySS 浅拷贝 map[string]string。
func copySS(m map[string]string) map[string]string {
	out := make(map[string]string, len(m))
	for k, v := range m {
		out[k] = v
	}
	return out
}

// decodeLoose 宽松 decode：JSON 成功就用对象，失败原样当字符串（避免非 JSON 响应炸）。
func decodeLoose(b []byte) any {
	var v any
	if err := json.Unmarshal(b, &v); err != nil {
		return string(b)
	}
	return v
}

// writeOutput 把字节写到 opts.Out（仅此一处出口）。
// 落盘由 cobracli globalOpts 把 opts.Out 指向文件实现；engine 不持有文件句柄。
func writeOutput(opts Options, body []byte) error {
	_, err := opts.Out.Write(body)
	return err
}
