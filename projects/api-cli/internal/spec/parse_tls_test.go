package spec

import (
	"os"
	"testing"
)

// TestParseTLSBlock endpoint 级 tls 块解析：三个路径原样进 EndpointTLS。
func TestParseTLSBlock(t *testing.T) {
	tr, err := Parse([]byte(`
spec: api-cli/v1
service:
  name: s
  default_endpoint: backend
  endpoints:
    backend:
      base_url: https://x:8154
      auth: none
      tls: { client_cert: /p/c.pem, client_key: /p/k.pem, ca_cert: /p/ca.pem }
resources:
  r:
    operations:
      read: { method: GET, path: /r }
`))
	if err != nil {
		t.Fatal(err)
	}
	tls := tr.Service.Endpoints["backend"].TLS
	if tls == nil {
		t.Fatal("tls 块未解析（TLS == nil）")
	}
	if tls.ClientCert != "/p/c.pem" || tls.ClientKey != "/p/k.pem" || tls.CACert != "/p/ca.pem" {
		t.Fatalf("tls 字段解析不对: %+v", tls)
	}
}

// TestParseTLSAbsent 未声明 tls 块 → TLS == nil（engine 据此判定该端点不做 mTLS）。
// 用存量 testdata/cmdb.yaml 验证：没写 tls 的清单解析结果零变化。
func TestParseTLSAbsent(t *testing.T) {
	raw, err := os.ReadFile("testdata/cmdb.yaml")
	if err != nil {
		t.Fatal(err)
	}
	tr, err := Parse(raw)
	if err != nil {
		t.Fatal(err)
	}
	for name, ep := range tr.Service.Endpoints {
		if ep.TLS != nil {
			t.Fatalf("存量清单 endpoint %q 不应凭空出现 TLS: %+v", name, ep.TLS)
		}
	}
}

// TestParseTLSEnvExpand tls 三个路径支持 ${ENV} 占位；未设置的变量展开为空串
// （engine.resolveTLS 据此报"清单 ${ENV} 未设置"，不在 parse 期阻断——运行期可用 --cert/--key 覆盖）。
func TestParseTLSEnvExpand(t *testing.T) {
	t.Setenv("SPEC_TEST_TLS_CERT", "/auth.d/mtls/client.cer")
	t.Setenv("SPEC_TEST_TLS_KEY", "/auth.d/mtls/client.key")
	tr, err := Parse([]byte(`
spec: api-cli/v1
service:
  name: s
  default_endpoint: backend
  endpoints:
    backend:
      base_url: https://x:8154
      auth: none
      tls:
        client_cert: ${SPEC_TEST_TLS_CERT}
        client_key: ${SPEC_TEST_TLS_KEY}
        ca_cert: ${SPEC_TEST_TLS_CA_UNSET}
resources:
  r:
    operations:
      read: { method: GET, path: /r }
`))
	if err != nil {
		t.Fatal(err)
	}
	tls := tr.Service.Endpoints["backend"].TLS
	if tls == nil {
		t.Fatal("tls 块未解析")
	}
	if tls.ClientCert != "/auth.d/mtls/client.cer" || tls.ClientKey != "/auth.d/mtls/client.key" {
		t.Fatalf("${ENV} 未展开: %+v", tls)
	}
	if tls.CACert != "" {
		t.Fatalf("未设置的 ${ENV} 应展开为空串，got %q", tls.CACert)
	}
}
