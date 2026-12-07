package engine

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"errors"
	"math/big"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"api-cli/internal/output"
	"api-cli/internal/spec"
	"api-cli/internal/tree"
)

// 本文件覆盖 mTLS（客户端证书）能力：
//   - resolveTLS：清单 endpoint.tls 与 --cert/--key/--cacert 的合并、成对校验、${ENV} 缺失报错
//   - tlsClient：按需加载证书、缓存复用、加载失败归一化
//   - 端到端：服务端强制客户端证书时，无证书失败 / 带证书成功 / --insecure 与 --cacert 两条校验分支
//   - 预览：print-curl 输出 --cert/--key（可直接复现），dry-run 标注 mtls=on

// testCerts 测试用 mTLS 材料（全部 PEM）。
type testCerts struct {
	certPEM, keyPEM, caPEM []byte
	caPool                 *x509.CertPool
}

// genTestCerts 现场生成「自签 CA + CA 签发的客户端证书」（ECDSA P-256，快）。
func genTestCerts(t *testing.T) testCerts {
	t.Helper()
	caKey, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	caTmpl := &x509.Certificate{
		SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: "api-cli-test-ca"},
		NotBefore: now.Add(-time.Hour), NotAfter: now.Add(time.Hour),
		IsCA: true, BasicConstraintsValid: true,
		KeyUsage: x509.KeyUsageCertSign | x509.KeyUsageDigitalSignature,
	}
	caDER, err := x509.CreateCertificate(rand.Reader, caTmpl, caTmpl, &caKey.PublicKey, caKey)
	if err != nil {
		t.Fatal(err)
	}
	caCert, err := x509.ParseCertificate(caDER)
	if err != nil {
		t.Fatal(err)
	}
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	tmpl := &x509.Certificate{
		SerialNumber: big.NewInt(2), Subject: pkix.Name{CommonName: "api-cli-test-client"},
		NotBefore: now.Add(-time.Hour), NotAfter: now.Add(time.Hour),
		KeyUsage:    x509.KeyUsageDigitalSignature,
		ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth},
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, caCert, &key.PublicKey, caKey)
	if err != nil {
		t.Fatal(err)
	}
	keyDER, err := x509.MarshalECPrivateKey(key)
	if err != nil {
		t.Fatal(err)
	}
	pool := x509.NewCertPool()
	pool.AddCert(caCert)
	return testCerts{
		certPEM: pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}),
		keyPEM:  pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: keyDER}),
		caPEM:   pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: caDER}),
		caPool:  pool,
	}
}

// write 落盘到临时目录，返回 (cert, key, ca) 三个路径。
func (c testCerts) write(t *testing.T) (cert, key, ca string) {
	t.Helper()
	dir := t.TempDir()
	write := func(name string, b []byte) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, b, 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	return write("client.cer", c.certPEM), write("client.key", c.keyPEM), write("ca.cer", c.caPEM)
}

// newMTLSServer 起一个强制客户端证书的 HTTPS 服务（复刻 secret_service 的
// RequireAndVerifyClientCert 行为）：无证书在 TLS 握手层失败，带 CA 签发的证书才到 handler。
func newMTLSServer(t *testing.T, tc testCerts) *httptest.Server {
	t.Helper()
	srv := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.TLS == nil || len(r.TLS.PeerCertificates) == 0 {
			http.Error(w, "no client cert", http.StatusForbidden)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Write([]byte(`{"code":0,"data":{"cn":"` + r.TLS.PeerCertificates[0].Subject.CommonName + `"}}`))
	}))
	srv.TLS = &tls.Config{ClientAuth: tls.RequireAndVerifyClientCert, ClientCAs: tc.caPool}
	srv.StartTLS()
	t.Cleanup(srv.Close)
	return srv
}

// newTLSTree 构造接指定服务端的最小 OperationTree。tlsBlock 为 endpoint 的 tls 声明原文（空串 = 不声明）。
func newTLSTree(t *testing.T, baseURL, tlsBlock string) *tree.OperationTree {
	t.Helper()
	raw := []byte(`
spec: api-cli/v1
service:
  name: mtls
  default_endpoint: backend
  endpoints:
    backend:
      base_url: REPLACEME
      auth: none
      path_prefix: ""
` + tlsBlock + `
resources:
  kv:
    path: ""
    operations:
      list: { method: GET, path: /kv, description: "列表" }
`)
	raw = bytes.ReplaceAll(raw, []byte("REPLACEME"), []byte(baseURL))
	tr, err := spec.Parse(raw)
	if err != nil {
		t.Fatal(err)
	}
	return tr
}

// runExec 便捷执行：list 操作，返回 stdout。
func runExec(t *testing.T, tr *tree.OperationTree, opts Options) (string, error) {
	t.Helper()
	e := New(tr)
	r := tr.Resources["kv"]
	ep, err := tr.SelectEndpoint("")
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	opts.Out = &out
	err = e.Execute(context.Background(), ep, r, r.Operations["list"],
		map[string]string{}, map[string]string{}, opts)
	return out.String(), err
}

// wantAPIError 断言 err 是 *output.APIError 且 code/exitCode 匹配。
func wantAPIError(t *testing.T, err error, code string, exit int) {
	t.Helper()
	var ae *output.APIError
	if !errors.As(err, &ae) {
		t.Fatalf("want *output.APIError, got %T: %v", err, err)
	}
	if ae.Code != code || ae.ExitCode != exit {
		t.Fatalf("want code=%s exit=%d, got code=%s exit=%d msg=%s", code, exit, ae.Code, ae.ExitCode, ae.Message)
	}
}

// ---------- resolveTLS ----------

func TestResolveTLSNone(t *testing.T) {
	// 清单未声明 + 无 flag → 不启用，不能因新增字段影响存量行为。
	cfg, err := resolveTLS(&tree.Endpoint{Name: "backend"}, Options{})
	if err != nil || cfg != nil {
		t.Fatalf("want (nil,nil), got (%+v, %v)", cfg, err)
	}
}

func TestResolveTLSFromSpec(t *testing.T) {
	ep := &tree.Endpoint{Name: "backend", TLS: &tree.EndpointTLS{ClientCert: "c.pem", ClientKey: "k.pem", CACert: "ca.pem"}}
	cfg, err := resolveTLS(ep, Options{})
	if err != nil {
		t.Fatal(err)
	}
	if cfg.cert != "c.pem" || cfg.key != "k.pem" || cfg.ca != "ca.pem" {
		t.Fatalf("spec tls 未生效: %+v", cfg)
	}
}

func TestResolveTLSFlagOverridesSpec(t *testing.T) {
	// flag 逐项覆盖清单：cert/key 换成别的证书，ca 不给则沿用清单值。
	ep := &tree.Endpoint{Name: "backend", TLS: &tree.EndpointTLS{ClientCert: "c.pem", ClientKey: "k.pem", CACert: "ca.pem"}}
	cfg, err := resolveTLS(ep, Options{ClientCert: "c2.pem", ClientKey: "k2.pem"})
	if err != nil {
		t.Fatal(err)
	}
	if cfg.cert != "c2.pem" || cfg.key != "k2.pem" || cfg.ca != "ca.pem" {
		t.Fatalf("flag 覆盖/回退不对: %+v", cfg)
	}
}

func TestResolveTLSFlagsWithoutSpec(t *testing.T) {
	// 清单没声明 tls，仅靠 flag 成对也能启用（排障/临时换证书场景）。
	cfg, err := resolveTLS(&tree.Endpoint{Name: "backend"}, Options{ClientCert: "c.pem", ClientKey: "k.pem"})
	if err != nil || cfg == nil || cfg.cert != "c.pem" || cfg.key != "k.pem" {
		t.Fatalf("want cfg from flags, got %+v err=%v", cfg, err)
	}
}

func TestResolveTLSSpecEnvUnset(t *testing.T) {
	// 清单声明了 tls，但 ${ENV} 未设置（parse 展开为空）→ 参数错 + 提示，不能静默不带证书。
	ep := &tree.Endpoint{Name: "backend", TLS: &tree.EndpointTLS{}}
	_, err := resolveTLS(ep, Options{})
	wantAPIError(t, err, "tls_config", output.ExitParamError)
	if !strings.Contains(err.Error(), "backend") || !strings.Contains(err.Error(), "--cert") {
		t.Fatalf("报错应点名 endpoint 与解决办法，got: %v", err)
	}
}

func TestResolveTLSUnpaired(t *testing.T) {
	spec := func(tls *tree.EndpointTLS) *tree.Endpoint { return &tree.Endpoint{Name: "b", TLS: tls} }
	cases := []struct {
		name string
		ep   *tree.Endpoint
		opts Options
	}{
		{"只有 cert（清单）", spec(&tree.EndpointTLS{ClientCert: "c.pem"}), Options{}},
		{"只有 key（清单）", spec(&tree.EndpointTLS{ClientKey: "k.pem"}), Options{}},
		{"只有 key（flag）", spec(nil), Options{ClientKey: "k.pem"}},
		{"只有 ca", spec(nil), Options{CACert: "ca.pem"}},
	}
	for _, c := range cases {
		_, err := resolveTLS(c.ep, c.opts)
		wantAPIError(t, err, "tls_config", output.ExitParamError)
		t.Logf("%s → %v", c.name, err)
	}
	// 对照：flag 只给 key、cert 回退清单值 → 仍成对，正常启用。
	cfg, err := resolveTLS(spec(&tree.EndpointTLS{ClientCert: "c.pem"}), Options{ClientKey: "k2.pem"})
	if err != nil || cfg == nil || cfg.cert != "c.pem" || cfg.key != "k2.pem" {
		t.Fatalf("回退清单后应成对启用，got %+v err=%v", cfg, err)
	}
}

// ---------- 端到端 ----------

func TestMTLSServerRejectsWithoutCert(t *testing.T) {
	tc := genTestCerts(t)
	srv := newMTLSServer(t, tc)
	// 不带客户端证书（--insecure 也一样：服务端在 TLS 握手层就拒绝）→ 网络错。
	for _, insecure := range []bool{false, true} {
		tr := newTLSTree(t, srv.URL, "")
		_, err := runExec(t, tr, Options{Format: "json", Insecure: insecure})
		wantAPIError(t, err, "net", output.ExitNetTimeout)
	}
}

func TestMTLSExecuteWithCertInsecure(t *testing.T) {
	tc := genTestCerts(t)
	cert, key, _ := tc.write(t)
	srv := newMTLSServer(t, tc)
	// 清单声明 + --insecure（内置证书常无 IP/SAN，IP 直连走这条）→ 成功。
	tr := newTLSTree(t, srv.URL, "      tls: { client_cert: '"+cert+"', client_key: '"+key+"' }")
	out, err := runExec(t, tr, Options{Format: "json", Insecure: true})
	if err != nil {
		t.Fatalf("mTLS 请求应成功: %v", err)
	}
	if !strings.Contains(out, "api-cli-test-client") {
		t.Fatalf("应拿到服务端回显的客户端证书 CN，got: %s", out)
	}
}

func TestMTLSExecuteFlagOnly(t *testing.T) {
	// 清单未声明 tls，仅 flag 成对 → 成功（排障路径）。
	tc := genTestCerts(t)
	cert, key, _ := tc.write(t)
	srv := newMTLSServer(t, tc)
	tr := newTLSTree(t, srv.URL, "")
	out, err := runExec(t, tr, Options{Format: "json", Insecure: true, ClientCert: cert, ClientKey: key})
	if err != nil {
		t.Fatalf("flag-only mTLS 应成功: %v", err)
	}
	if !strings.Contains(out, "api-cli-test-client") {
		t.Fatalf("应拿到客户端证书 CN，got: %s", out)
	}
}

func TestMTLSExecuteWithCACert(t *testing.T) {
	tc := genTestCerts(t)
	cert, key, _ := tc.write(t)
	srv := newMTLSServer(t, tc)
	tr := newTLSTree(t, srv.URL, "      tls: { client_cert: '"+cert+"', client_key: '"+key+"' }")

	// 不 --insecure 且不给 CA：服务端证书（httptest 自签）不在系统根 → 校验失败。
	_, err := runExec(t, tr, Options{Format: "json"})
	wantAPIError(t, err, "net", output.ExitNetTimeout)

	// 给「无关 CA」：仍失败——证明 --cacert 真的参与了校验，不是给了就过。
	_, _, otherCA := genTestCerts(t).write(t)
	_, err = runExec(t, tr, Options{Format: "json", CACert: otherCA})
	wantAPIError(t, err, "net", output.ExitNetTimeout)

	// 给「签发服务端证书的 CA」（这里即服务端自签证书本身）→ 通过。
	srvCertPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: srv.Certificate().Raw})
	srvCertPath := filepath.Join(t.TempDir(), "srv-ca.cer")
	if err := os.WriteFile(srvCertPath, srvCertPEM, 0o600); err != nil {
		t.Fatal(err)
	}
	out, err := runExec(t, tr, Options{Format: "json", CACert: srvCertPath})
	if err != nil {
		t.Fatalf("cacert 指向签发服务端证书的 CA 时应成功: %v", err)
	}
	if !strings.Contains(out, "api-cli-test-client") {
		t.Fatalf("应拿到客户端证书 CN，got: %s", out)
	}
}

// ---------- 预览 ----------

func TestMTLSCurlPreview(t *testing.T) {
	tc := genTestCerts(t)
	cert, key, ca := tc.write(t)
	srv := httptest.NewServer(http.NotFoundHandler()) // 预览不发请求，服务端内容无关
	t.Cleanup(srv.Close)
	tr := newTLSTree(t, srv.URL, "      tls: { client_cert: '"+cert+"', client_key: '"+key+"', ca_cert: '"+ca+"' }")
	run := func(opts Options) string {
		out, err := runExec(t, tr, opts)
		if err != nil {
			t.Fatal(err)
		}
		return out
	}

	// --insecure：输出 --cert/--key，不输出 --cacert（curl 在 -k 下忽略它，预览须与真实行为一致）。
	out := run(Options{Format: "json", PrintCurl: true, Insecure: true})
	for _, want := range []string{"--insecure", "--cert '" + cert + "'", "--key '" + key + "'"} {
		if !strings.Contains(out, want) {
			t.Fatalf("curl 预览应含 %q，got: %s", want, out)
		}
	}
	if strings.Contains(out, "--cacert") {
		t.Fatalf("--insecure 下不应输出 --cacert，got: %s", out)
	}

	// 校验模式：追加 --cacert，无 --insecure。
	out = run(Options{Format: "json", PrintCurl: true})
	if !strings.Contains(out, "--cacert '"+ca+"'") || strings.Contains(out, "--insecure") {
		t.Fatalf("校验模式应输出 --cacert 且无 --insecure，got: %s", out)
	}

	// dry-run：标注 mtls=on。
	out = run(Options{Format: "json", DryRun: true})
	if !strings.Contains(out, "mtls=on") {
		t.Fatalf("dry-run 应标注 mtls=on，got: %s", out)
	}

	// 只输出路径：私钥正文（PEM 去首尾行后的 base64 行）绝不进预览。
	keyLines := strings.Split(strings.TrimSpace(string(tc.keyPEM)), "\n")
	secretLine := strings.TrimSpace(keyLines[1])
	preview := run(Options{Format: "json", PrintCurl: true}) + run(Options{Format: "json", DryRun: true})
	if strings.Contains(preview, secretLine) {
		t.Fatalf("预览泄露私钥正文: %s", preview)
	}
}

// TestMTLSPreviewAbsentWithoutTLS 非 mTLS 端点的预览不出现证书字样（存量行为不变）。
// 用存量 fixture newTree（资源 inst / 操作 read，path 参数 id）跑，证明未声明 tls 的清单零变化。
func TestMTLSPreviewAbsentWithoutTLS(t *testing.T) {
	tr := newTree(t)
	e := New(tr)
	ep, err := tr.SelectEndpoint("")
	if err != nil {
		t.Fatal(err)
	}
	r := tr.Resources["inst"]
	run := func(opts Options) string {
		var buf bytes.Buffer
		opts.Out = &buf
		err := e.Execute(context.Background(), ep, r, r.Operations["read"],
			map[string]string{"id": "i-1"}, map[string]string{}, opts)
		if err != nil {
			t.Fatal(err)
		}
		return buf.String()
	}
	out := run(Options{Format: "json", PrintCurl: true})
	if strings.Contains(out, "mtls") || strings.Contains(out, "--cert") {
		t.Fatalf("非 mTLS 端点预览不应出现证书字样，got: %s", out)
	}
	out = run(Options{Format: "json", DryRun: true})
	if strings.Contains(out, "mtls=") {
		t.Fatalf("非 mTLS 端点 dry-run 不应出现 mtls= 标注，got: %s", out)
	}
}

func TestShellQuote(t *testing.T) {
	cases := map[string]string{
		"/a/b.pem":        "'/a/b.pem'",
		"/tmp/it's/c.cer": "'/tmp/it'\\''s/c.cer'",
		"":                "''",
		"$HOME/x y/z.key": "'$HOME/x y/z.key'",
	}
	for in, want := range cases {
		if got := shellQuote(in); got != want {
			t.Errorf("shellQuote(%q) = %q, want %q", in, got, want)
		}
	}
}

// ---------- tlsClient ----------

func TestTLSClientCacheAndErrors(t *testing.T) {
	tc := genTestCerts(t)
	cert, key, ca := tc.write(t)
	e := New(&tree.OperationTree{})

	c1, err := e.tlsClient(&tlsConfig{cert: cert, key: key}, true)
	if err != nil {
		t.Fatal(err)
	}
	c2, err := e.tlsClient(&tlsConfig{cert: cert, key: key}, true)
	if err != nil || c1 != c2 {
		t.Fatalf("同参数应复用同一 client（err=%v）", err)
	}
	c3, err := e.tlsClient(&tlsConfig{cert: cert, key: key, ca: ca}, true)
	if err != nil || c3 == c1 {
		t.Fatalf("不同参数应是不同 client（err=%v）", err)
	}
	if len(e.tlsClients) != 2 {
		t.Fatalf("缓存应恰有 2 项，got %d", len(e.tlsClients))
	}

	// 证书文件不存在 → 参数错 + 报错带路径。
	_, err = e.tlsClient(&tlsConfig{cert: "/no/such/cert.pem", key: key}, true)
	wantAPIError(t, err, "tls_cert", output.ExitParamError)
	if !strings.Contains(err.Error(), "/no/such/cert.pem") {
		t.Fatalf("报错应带证书路径，got: %v", err)
	}

	// 私钥与证书不匹配（换成另一套的 key）→ 加载失败。
	_, otherKey, _ := genTestCerts(t).write(t)
	_, err = e.tlsClient(&tlsConfig{cert: cert, key: otherKey}, true)
	wantAPIError(t, err, "tls_cert", output.ExitParamError)

	// CA 文件不含 PEM 证书 → 报错。
	badCA := filepath.Join(t.TempDir(), "bad-ca.cer")
	if err := os.WriteFile(badCA, []byte("not a pem"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err = e.tlsClient(&tlsConfig{cert: cert, key: key, ca: badCA}, false)
	wantAPIError(t, err, "tls_cert", output.ExitParamError)

	// CA 文件不存在 → 报错。
	_, err = e.tlsClient(&tlsConfig{cert: cert, key: key, ca: "/no/such/ca.cer"}, false)
	wantAPIError(t, err, "tls_cert", output.ExitParamError)
}
